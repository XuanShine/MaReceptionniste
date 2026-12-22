"""Parcours de facturation : sélection des éléments, aperçu, émission, consultation et avoir."""

from collections.abc import Callable
from dataclasses import replace
from functools import partial
from uuid import uuid4

from fastapi.responses import PlainTextResponse, RedirectResponse, Response
from nicegui import app, context, ui

from ma_receptionniste.auth import lire_session
from ma_receptionniste.cache_redis import lire_apercu_pdf, stocker_apercu_pdf
from ma_receptionniste.chiffrement import est_staging
from ma_receptionniste.email_hotel import (
    CompteEmailIndisponible,
    ErreurEmailHotel,
    EtatMessagerieHotel,
    email_redirection_staging,
    etat_messagerie_hotel,
)
from ma_receptionniste.facturation import (
    LIBELLES_REGIME_TVA,
    MESSAGE_SOLDE_NEGATIF_REGLEMENT,
    ApercuPerime,
    DestinataireFacture,
    ElementsAFacturer,
    EmissionImpossible,
    PdfIndisponible,
    SelectionFacture,
    annuler_facture_par_avoir,
    destinataire_depuis_saisie,
    elements_a_facturer,
    email_du_sejour,
    emettre_facture,
    enregistrer_identite,
    format_euros,
    lire_facture,
    lire_facture_par_uuid,
    lire_identite,
    lister_factures,
    numero_sans_archive,
    preparer_apercu,
)
from ma_receptionniste.facturation_email import (
    BrouillonIndisponible,
    ContenuEmailDocument,
    envoyer_document_par_email,
    preparer_brouillon,
    preparer_contenu_email_document,
)
from ma_receptionniste.facturation_pdf import (
    archiver_devis,
    generer_pdf,
    generer_pdf_apercu,
    lire_devis,
    lire_devis_par_uuid,
    lire_pdf_devis,
)
from ma_receptionniste.models import Devis, RegimeTVA, StatutCompteEmail, TypeDocument, TypeFacture
from ma_receptionniste.page_erreur import reponse_introuvable
from ma_receptionniste.tenant import contexte_hotel, hotel_id_courant, run_io


def _pdf(facture_uuid: str):
    """Sert le PDF d'une facture déjà émise de l'hôtel courant."""
    etat = lire_session()
    if etat is None or etat.hotel_id is None:
        return RedirectResponse("/login", status_code=303)
    with contexte_hotel(etat.hotel_id):
        facture = lire_facture_par_uuid(facture_uuid)
        if facture is None:
            return reponse_introuvable("Facture introuvable")
        try:
            archive = generer_pdf(facture.id)
        except PdfIndisponible as erreur:
            if str(erreur) == "Facture introuvable":
                return reponse_introuvable(str(erreur))
            return PlainTextResponse(str(erreur), status_code=503)
        return Response(
            archive.contenu,
            media_type="application/pdf",
            headers={"Content-Disposition": f'inline; filename="{archive.nom}"'},
        )


def _pdf_devis(devis_uuid: str) -> Response:
    etat = lire_session()
    if etat is None or etat.hotel_id is None:
        return RedirectResponse("/login", status_code=303)
    with contexte_hotel(etat.hotel_id):
        devis = lire_devis_par_uuid(devis_uuid)
        if devis is None:
            return reponse_introuvable("Devis introuvable")
        try:
            contenu = lire_pdf_devis(devis)
        except PdfIndisponible as erreur:
            return PlainTextResponse(str(erreur), status_code=503)
        return Response(
            contenu,
            media_type="application/pdf",
            headers={"Content-Disposition": f'inline; filename="{devis.nom_pdf}"'},
        )


def _pdf_apercu(token: str) -> Response:
    etat = lire_session()
    if etat is None or etat.hotel_id is None:
        return RedirectResponse("/login", status_code=303)
    contenu = lire_apercu_pdf(token, user_id=etat.user_id, hotel_id=etat.hotel_id)
    if contenu is None:
        return reponse_introuvable("Aperçu PDF expiré ou introuvable")
    return Response(
        contenu,
        media_type="application/pdf",
        headers={"Cache-Control": "no-store", "Content-Disposition": 'inline; filename="apercu.pdf"'},
    )


def enregistrer_routes_pdf() -> None:
    """Rétablit aussi les routes si NiceGUI les a vidées entre deux tests."""
    chemins = {getattr(route, "path", None) for route in app.routes}
    for chemin, obtenir_pdf in (
        ("/factures/apercu/{token}.pdf", _pdf_apercu),
        ("/factures/{facture_uuid}.pdf", _pdf),
        ("/devis/{devis_uuid}.pdf", _pdf_devis),
    ):
        if chemin not in chemins:
            app.add_api_route(chemin, obtenir_pdf, methods=["GET"])


enregistrer_routes_pdf()


def bouton_devis(sejour_id: int | None, *, actif: bool, avant=None) -> None:
    async def produire() -> None:
        if sejour_id is None or not bouton.enabled:
            return
        bouton.disable()
        try:
            if avant is not None:
                await avant()
            devis = await run_io(archiver_devis, sejour_id)
        except EmissionImpossible as erreur:
            ui.notify(str(erreur), type="warning")
        else:
            await _contenu_devis(devis)
        finally:
            bouton.enable()

    bouton = ui.button("Devis", icon="description", on_click=produire).props("outline").set_enabled(actif)


async def afficher_devis(devis_id: int) -> None:
    devis = await run_io(lire_devis, devis_id)
    if devis is None:
        ui.notify("Devis introuvable", type="warning")
        return
    await _contenu_devis(devis)


async def _contenu_devis(devis: Devis) -> None:
    email = await run_io(email_du_sejour, devis.reservation_id)
    etat_email = await run_io(etat_messagerie_hotel)
    user_id = app.storage.user.get("user_id")
    source_pdf = f"/devis/{devis.uuid}.pdf"
    with context.client.layout, ui.dialog() as dialogue, ui.card().classes("w-full max-w-3xl gap-3 p-4 sm:p-5"):
        ui.label(f"Devis n° {devis.numero}").classes("text-lg font-semibold")
        _afficher_pdf(ui.column().classes("w-full"), source_pdf, marker="pdf-devis")
        _actions_document(
            TypeDocument.devis,
            devis.id,
            source_pdf,
            email,
            etat_email=etat_email,
            user_id=user_id,
        )
        with ui.row().classes("w-full justify-end gap-2 flex-wrap"):
            ui.button(
                "Télécharger le PDF",
                icon="download",
                on_click=lambda: ui.download.from_url(source_pdf, filename=devis.nom_pdf),
            ).props("outline").mark("telecharger-devis")
            ui.button("Fermer", on_click=dialogue.delete).props("flat")
    dialogue.open()


async def carte_identite_hotel() -> None:
    """Carte « Informations de facturation de l'hôtel » sur la page Paramètres.

    L'enregistrement accepte une fiche incomplète. L'émission d'une facture,
    elle, refuse tant qu'une mention obligatoire manque.
    """
    identite = await run_io(lire_identite)

    async def enregistrer() -> None:
        try:
            await run_io(
                enregistrer_identite,
                replace(
                    identite,
                    denomination=nom.value,
                    adresse_siege=adresse.value,
                    siret=siret.value,
                    regime_tva=RegimeTVA(regime.value) if regime.value else None,
                    informations_supplementaires=complements.value or "",
                ),
            )
        except EmissionImpossible as erreur:
            ui.notify(str(erreur), type="warning")
            return
        ui.notify("Informations de facturation enregistrées", type="positive")

    with ui.card().props("flat bordered").classes("w-full max-w-full min-w-0 rounded-lg px-3 sm:px-4 py-3 gap-3"):
        ui.label("Informations de facturation de l'hôtel").classes("text-sm font-semibold")
        ui.label("Le nom, l'adresse, le SIRET et le régime de TVA sont requis pour émettre une facture.").classes(
            "text-sm text-ardoise"
        )
        with ui.element("div").classes("w-full grid grid-cols-1 sm:grid-cols-2 gap-3"):
            nom = ui.input("Nom", value=identite.nom).classes("w-full min-w-0 sm:col-span-2").mark("nom-hotel")
            adresse = (
                ui.textarea("Adresse", value=identite.adresse)
                .props("rows=3")
                .classes("w-full min-w-0 sm:col-span-2")
                .mark("adresse-hotel")
            )
            siret = ui.input("SIRET", value=identite.siret or "").classes("w-full min-w-0").mark("siret-hotel")
            regime = (
                ui.select(
                    {cle.value: libelle for cle, libelle in LIBELLES_REGIME_TVA.items()},
                    label="Régime de TVA",
                    value=identite.regime_tva.value if identite.regime_tva is not None else None,
                    clearable=True,
                )
                .classes("w-full min-w-0")
                .mark("regime-tva")
            )
            complements = (
                ui.textarea("Informations Supplémentaires", value=identite.complements)
                .props("rows=3")
                .classes("w-full min-w-0 sm:col-span-2")
                .mark("informations-supplementaires-hotel")
            )
        ui.button("Enregistrer les informations de facturation", on_click=enregistrer).classes(
            "w-full sm:w-auto self-start"
        ).mark("enregistrer-identite")


async def ouvrir_facturation(sejour_id: int, *, user_id: int | None, apres) -> None:
    """Point d'entrée du bouton Facturer sur la fiche séjour.

    Vérifie d'abord l'absence d'archive manquante sur un ancien séjour, puis ouvre
    la sélection des éléments restant à facturer.
    """
    heritage = await run_io(numero_sans_archive, sejour_id)
    if heritage is not None:
        _dialogue_sans_archive(heritage.numero, heritage.date_facture)
        return
    await ouvrir_dialogue_facturation(sejour_id, user_id=user_id, apres=apres)


async def ouvrir_dialogue_facturation(
    sejour_id: int,
    *,
    remplace_id: int | None = None,
    user_id: int | None = None,
    apres=None,
) -> None:
    """Charge les éléments facturables de la réservation et ouvre la fenêtre de sélection."""
    try:
        elements = await run_io(elements_a_facturer, sejour_id)
    except EmissionImpossible as erreur:
        ui.notify(str(erreur), type="warning")
        return
    if elements is None:
        return
    if not elements.a_elements_facturables:
        ui.notify("Tous les éléments de la réservation sont déjà facturés", type="info")
        return
    _dialogue_selection_facturation(sejour_id, elements, remplace_id, user_id, apres)


async def afficher_facture(facture_id: int, *, apres=None) -> None:
    """Charge une facture émise (ou un avoir) et ouvre sa fenêtre de consultation."""
    facture = await run_io(lire_facture, facture_id)
    if facture is None:
        ui.notify("Facture introuvable", type="warning")
        return
    try:
        await run_io(generer_pdf, facture_id)
        erreur_pdf = None
    except PdfIndisponible as erreur:
        if str(erreur) == "Facture introuvable":
            ui.notify(str(erreur), type="warning")
            return
        erreur_pdf = str(erreur)
    historique = await run_io(lister_factures, facture.sejour_id)
    email = facture.destinataire.email or await run_io(email_du_sejour, facture.sejour_id)
    etat_email = await run_io(etat_messagerie_hotel)
    user_id = app.storage.user.get("user_id")
    page = context.client

    with page.layout:
        _contenu_facture(facture, historique, email, user_id, apres, erreur_pdf, etat_email=etat_email)


def _contenu_facture(
    facture,
    historique,
    email: str,
    user_id: int | None,
    apres,
    erreur_pdf: str | None,
    *,
    etat_email: EtatMessagerieHotel | None = None,
) -> None:
    """Fenêtre de consultation d'une facture émise ou d'un avoir."""
    est_avoir = facture.type_facture is TypeFacture.avoir
    type_document = TypeDocument.avoir if est_avoir else TypeDocument.facture
    titre = f"Avoir n° {facture.numero}" if est_avoir else f"Facture n° {facture.numero}"

    with ui.dialog().props("persistent") as dialogue, ui.card().classes("w-full max-w-3xl gap-3 p-4 sm:p-5"):
        with ui.row().classes("items-center gap-2 flex-wrap"):
            ui.label(titre).classes("text-lg font-semibold")
            if facture.est_annulee:
                ui.badge("Annulée", color="negative")
            elif est_avoir:
                ui.badge("Avoir", color="ardoise-soft", text_color="ardoise")
        if est_avoir and facture.annule_facture_numero is not None:
            quand = f" du {facture.annule_facture_date:%d/%m/%Y}" if facture.annule_facture_date else ""
            ui.label(f"Annule la facture n° {facture.annule_facture_numero}{quand}").classes("text-sm text-ardoise")
        with ui.row().classes("w-full gap-2 flex-wrap"):
            for version in historique:
                prefixe = "Avoir n° " if version.type_facture is TypeFacture.avoir else "n° "
                ui.button(
                    f"{prefixe}{version.numero}",
                    on_click=partial(_rouvrir, dialogue, version.id, apres),
                ).props("outline dense" if version.id != facture.id else "dense")
        colonne = ui.column().classes("w-full")
        if erreur_pdf:
            ui.label(f"{titre} enregistré(e). {erreur_pdf}").classes("text-sm")
            ui.button(
                "Produire le PDF",
                on_click=lambda: _reessayer_pdf(colonne, facture.id, facture.uuid),
            ).props("outline").mark("reessayer-pdf")
        else:
            _afficher_pdf(colonne, f"/factures/{facture.uuid}.pdf")
        if facture.est_annulee:
            ui.label("Cette facture a été annulée par un avoir.").classes("text-sm text-ardoise")
        elif not est_avoir and not facture.courante:
            ui.label("Cette version est conservée.").classes("text-sm text-ardoise")
        _actions_document(
            type_document,
            facture.id,
            f"/factures/{facture.uuid}.pdf",
            email,
            etat_email=etat_email,
            user_id=user_id,
            apres=apres,
        )
        with ui.row().classes("w-full justify-end gap-2 flex-wrap"):
            if not est_avoir and not facture.est_annulee and facture.courante:
                ui.button(
                    "Annuler (avoir)",
                    icon="cancel",
                    on_click=lambda: _ouvrir_annulation_depuis_consultation(
                        dialogue, facture.id, facture.numero, user_id, apres
                    ),
                ).props("outline color=negative").mark("annuler-facture-avoir")
            ui.button("Fermer", on_click=dialogue.delete).props("flat")
    dialogue.open()


def confirmer_annulation_facture(
    facture_id: int,
    *,
    numero: int,
    user_id: int | None,
    apres=None,
) -> None:
    """Demande confirmation puis émet la facture d'avoir annulant la facture cible."""
    etat = {"en_cours": False}
    cle = uuid4()
    page = context.client

    async def confirmer() -> None:
        if etat["en_cours"]:
            return
        etat["en_cours"] = True
        bouton.disable()
        try:
            avoir = await run_io(partial(annuler_facture_par_avoir, facture_id, cle, user_id=user_id))
        except PdfIndisponible as erreur:
            ui.notify(str(erreur), type="warning")
            dialogue.delete()
            if apres is not None:
                await apres()
            return
        except EmissionImpossible as erreur:
            ui.notify(str(erreur), type="warning")
            bouton.enable()
            etat["en_cours"] = False
            return
        dialogue.delete()
        if apres is not None:
            await apres()
        ui.notify(f"Avoir n° {avoir.numero} émis", type="positive")
        with page.layout:
            await afficher_facture(avoir.id, apres=apres)

    with (
        page.layout,
        ui.dialog().props("persistent").mark("dialogue-confirmer-avoir") as dialogue,
        ui.card().classes("w-[28rem] max-w-full gap-3 p-4 sm:p-5"),
    ):
        ui.label(f"Annuler la facture n° {numero} ?").classes("text-base font-semibold")
        ui.label(
            f"Une facture d'avoir sera émise pour annuler la facture n° {numero}. "
            "Les prestations et règlements liés redeviendront disponibles pour une nouvelle facturation."
        ).classes("text-sm text-ardoise")
        with ui.row().classes("w-full justify-end gap-2 flex-wrap"):
            ui.button("Retour", on_click=dialogue.delete).props("flat color=ardoise").mark("retour-annuler-facture")
            bouton = (
                ui.button("Annuler la facture (avoir)", on_click=confirmer)
                .props("color=negative")
                .mark("confirmer-annuler-facture")
            )
    dialogue.open()


def _ouvrir_annulation_depuis_consultation(dialogue, facture_id: int, numero: int, user_id: int | None, apres) -> None:
    dialogue.delete()
    confirmer_annulation_facture(facture_id, numero=numero, user_id=user_id, apres=apres)


def _libelle_sejour(item: dict) -> str:
    return f"{item['chambre_nom']} · {item['date_debut']:%d/%m/%Y} → {item['date_fin']:%d/%m/%Y} ({item['nuits']} n.)"


def _libelle_consommation(item: dict) -> str:
    prefixe = f"{item['date']:%d/%m/%Y} · " if item.get("date") else ""
    return f"{prefixe}{item['libelle']} × {item['quantite']}"


def _libelle_taxe(item: dict) -> str:
    return f"{item['chambre_nom']} · {item['libelle']}"


def _libelle_reglement(item: dict) -> str:
    prefixe = f"{item['date']:%d/%m/%Y} · " if item.get("date") else ""
    return f"{prefixe}{item['libelle_mode']}"


def _ajouter_section_selection(
    titre: str,
    cle_tout: str,
    items: tuple[dict, ...],
    prefixe_marker: str,
    libelle_item: Callable[[dict], str],
    coches: dict[int, bool],
    apres_changement: Callable[[], None],
) -> None:
    if not items:
        return
    synchro = {"active": False}
    cases: list[ui.checkbox] = []

    def sur_tout(evenement) -> None:
        if synchro["active"]:
            return
        synchro["active"] = True
        try:
            valeur = bool(evenement.value)
            for item, case in zip(items, cases, strict=True):
                coches[item["id"]] = valeur
                case.value = valeur
        finally:
            synchro["active"] = False
        apres_changement()

    def sur_item(item_id: int, evenement) -> None:
        if synchro["active"]:
            return
        coches[item_id] = bool(evenement.value)
        synchro["active"] = True
        try:
            case_tout.value = all(coches.values())
        finally:
            synchro["active"] = False
        apres_changement()

    with ui.column().classes("w-full gap-1 border rounded-lg px-3 py-2"):
        with ui.row().classes("w-full items-center justify-between"):
            ui.label(titre).classes("text-sm font-semibold")
            case_tout = ui.checkbox("Tout", value=True).props("dense").on_value_change(sur_tout).mark(cle_tout)
        for item in items:
            item_id = item["id"]
            coches[item_id] = True
            with ui.row().classes("w-full items-center justify-between gap-2"):
                case = (
                    ui.checkbox(libelle_item(item), value=True)
                    .props("dense")
                    .classes("flex-1")
                    .on_value_change(partial(sur_item, item_id))
                    .mark(f"{prefixe_marker}-{item_id}")
                )
                cases.append(case)
                ui.label(format_euros(item["montant_centimes"])).classes("text-sm tabular-nums text-ardoise")


def _dialogue_selection_facturation(
    sejour_id: int,
    elements: ElementsAFacturer,
    remplace_id: int | None,
    user_id: int | None,
    apres,
) -> None:
    """Deux fenêtres : sélection du destinataire/lignes à facturer, puis aperçu sans écriture."""
    etat: dict = {"apercu": None, "cle": None, "en_cours": False}
    page = context.client
    coches_sejours: dict[int, bool] = {}
    coches_consos: dict[int, bool] = {}
    coches_taxes: dict[int, bool] = {}
    coches_reglements: dict[int, bool] = {}

    def _somme_selection(items: tuple[dict, ...], coches: dict[int, bool]) -> int:
        return sum(item["montant_centimes"] for item in items if coches.get(item["id"], False))

    def _calculer_selection() -> tuple[int, int, int, bool]:
        prestations = (
            _somme_selection(elements.sejours, coches_sejours)
            + _somme_selection(elements.consommations, coches_consos)
            + _somme_selection(elements.taxes_sejour, coches_taxes)
        )
        reglements = _somme_selection(elements.reglements, coches_reglements)
        solde = prestations - reglements
        solde_negatif_avec_reglement = any(coches_reglements.values()) and solde < 0
        return prestations, reglements, solde, solde_negatif_avec_reglement

    def _texte_resume(prestations: int, reglements: int, solde: int) -> str:
        return (
            f"Prestations : {format_euros(prestations)} · "
            f"Règlements : {format_euros(reglements)} · "
            f"Net à payer : {format_euros(solde)}"
        )

    def actualiser_resume() -> None:
        prestations, reglements, solde, solde_negatif_avec_reglement = _calculer_selection()
        resume.set_text(_texte_resume(prestations, reglements, solde))
        alerte_solde_negatif.set_visibility(solde_negatif_avec_reglement)
        bouton_apercu.set_enabled(not etat["en_cours"] and not solde_negatif_avec_reglement)

    with (
        page.layout,
        ui.dialog().props("persistent").mark("dialogue-selection-facturation") as dialogue_nom,
        ui.card().classes("w-full max-w-2xl gap-3"),
    ):
        ui.label("Facturation client").classes("text-lg font-semibold")
        champ_nom = (
            ui.textarea("Nom et adresse de facturation", value=elements.destinataire_texte_defaut)
            .props("rows=3")
            .classes("w-full")
            .mark("nom-facture")
        )
        champ_email = (
            ui.input("Email", value=elements.email_defaut)
            .props("type=email")
            .classes("w-full")
            .mark("email-facture-saisie")
        )
        with ui.column().classes("w-full gap-2 max-h-80 overflow-y-auto"):
            _ajouter_section_selection(
                "Séjours",
                "sel-tout-sejours",
                elements.sejours,
                "sel-sejour",
                _libelle_sejour,
                coches_sejours,
                actualiser_resume,
            )
            _ajouter_section_selection(
                "Consommations",
                "sel-tout-consos",
                elements.consommations,
                "sel-conso",
                _libelle_consommation,
                coches_consos,
                actualiser_resume,
            )
            _ajouter_section_selection(
                "Taxes de séjour",
                "sel-tout-taxes",
                elements.taxes_sejour,
                "sel-taxe",
                _libelle_taxe,
                coches_taxes,
                actualiser_resume,
            )
            _ajouter_section_selection(
                "Règlements",
                "sel-tout-reglements",
                elements.reglements,
                "sel-reglement",
                _libelle_reglement,
                coches_reglements,
                actualiser_resume,
            )
        resume = ui.label("").classes("text-sm font-medium text-ardoise").mark("resume-selection-facture")
        with (
            ui.row()
            .classes(
                "w-full items-start gap-2 rounded-lg bg-amber-50 border border-amber-200 "
                "px-3 py-2 text-amber-900 text-sm"
            )
            .mark("alerte-solde-negatif-facture") as alerte_solde_negatif
        ):
            ui.icon("info", size="1.1rem").classes("mt-0.5 shrink-0")
            ui.label(MESSAGE_SOLDE_NEGATIF_REGLEMENT).classes("flex-1")
        with ui.row().classes("w-full justify-end"):
            ui.button("Retour", on_click=lambda: _fermer_saisie(dialogue_nom, dialogue_apercu)).props("flat").mark(
                "retour-nom"
            )
            bouton_apercu = ui.button("Aperçu", on_click=lambda: vers_apercu()).mark("apercu-facture")
        actualiser_resume()

    with (
        page.layout,
        ui.dialog().props("persistent").mark("dialogue-apercu") as dialogue_apercu,
        ui.card().classes("w-full max-w-3xl gap-3"),
    ):
        colonne = ui.column().classes("w-full max-h-96 overflow-y-auto")
        with ui.row().classes("w-full justify-end"):
            ui.button("Retour", on_click=lambda: _retour(dialogue_apercu, dialogue_nom)).props("flat").mark(
                "retour-apercu"
            )
            ui.button("Enregistrer", on_click=lambda: enregistrer()).mark("enregistrer-facture")

    def _destinataire() -> DestinataireFacture:
        return destinataire_depuis_saisie(
            champ_nom.value or "",
            champ_email.value or "",
            base=elements.destinataire,
        )

    def _selection() -> SelectionFacture:
        return SelectionFacture(
            sejour_ids=tuple(item["id"] for item in elements.sejours if coches_sejours.get(item["id"], False)),
            taxe_sejour_ids=tuple(item["id"] for item in elements.taxes_sejour if coches_taxes.get(item["id"], False)),
            consommation_ids=tuple(
                item["id"] for item in elements.consommations if coches_consos.get(item["id"], False)
            ),
            reglement_ids=tuple(item["id"] for item in elements.reglements if coches_reglements.get(item["id"], False)),
        )

    async def vers_apercu() -> None:
        """Produit le PDF d'aperçu et l'affiche. Aucune facture n'est enregistrée."""
        if etat["en_cours"]:
            return
        if _calculer_selection()[3]:
            ui.notify(MESSAGE_SOLDE_NEGATIF_REGLEMENT, type="warning")
            return
        etat["en_cours"] = True
        bouton_apercu.disable()
        try:
            apercu = await run_io(
                partial(
                    preparer_apercu,
                    sejour_id,
                    _destinataire(),
                    selection=_selection(),
                    remplace_id=remplace_id,
                )
            )
            pdf = await run_io(generer_pdf_apercu, apercu)
        except EmissionImpossible as erreur:
            ui.notify(str(erreur), type="warning")
            return
        finally:
            etat["en_cours"] = False
            bouton_apercu.enable()
            actualiser_resume()
        if pdf is None:
            return
        etat_session = lire_session()
        uid = user_id if user_id is not None else (etat_session.user_id if etat_session else 0)
        hid = hotel_id_courant()
        if hid is None and etat_session is not None:
            hid = etat_session.hotel_id
        if hid is None:
            ui.notify("Aucun hôtel actif pour afficher l'aperçu PDF.", type="warning")
            return
        token = await run_io(stocker_apercu_pdf, pdf, user_id=uid, hotel_id=hid)
        if not token:
            return
        etat["apercu"] = apercu
        etat["cle"] = uuid4()
        _afficher_pdf(colonne, f"/factures/apercu/{token}.pdf")
        dialogue_nom.close()
        dialogue_apercu.open()

    async def enregistrer() -> None:
        """Émet la facture de l'aperçu affiché, puis ouvre sa consultation.

        Un second clic pendant l'émission est ignoré. Si le PDF échoue après
        l'enregistrement, la facture existe déjà et la consultation s'ouvre quand même.
        """
        if etat["en_cours"] or etat["apercu"] is None:
            return
        etat["en_cours"] = True
        try:
            facture = await run_io(partial(emettre_facture, etat["apercu"], etat["cle"], user_id=user_id))
        except ApercuPerime as erreur:
            ui.notify(str(erreur), type="warning")
            return
        except PdfIndisponible as erreur:
            ui.notify(str(erreur), type="warning")
            historique = await run_io(lister_factures, sejour_id)
            derniere = max(historique, key=lambda item: item.id, default=None)
            dialogue_apercu.close()
            if apres is not None:
                await apres()
            if derniere is not None:
                with page.layout:
                    _fermer_saisie(dialogue_nom, dialogue_apercu)
                    await afficher_facture(derniere.id, apres=apres)
            return
        except EmissionImpossible as erreur:
            ui.notify(str(erreur), type="warning")
            return
        finally:
            etat["en_cours"] = False
        dialogue_apercu.close()
        if apres is not None:
            await apres()
        with page.layout:
            _fermer_saisie(dialogue_nom, dialogue_apercu)
            await afficher_facture(facture.id, apres=apres)

    dialogue_nom.open()


def _fermer_saisie(dialogue_nom, dialogue_apercu) -> None:
    """Ferme la saisie et l'aperçu, et retire les deux fenêtres de la page."""
    dialogue_apercu.delete()
    dialogue_nom.delete()


def _retour(dialogue_apercu, dialogue_nom) -> None:
    """Revient de l'aperçu vers la saisie. Le nom tapé est conservé."""
    dialogue_apercu.close()
    dialogue_nom.open()


def _afficher_pdf(conteneur: ui.column, source: str, *, marker: str = "pdf-facture") -> None:
    """Affiche le PDF dans le dialogue. ``source`` est l'URL archivée ou une URI data locale."""
    conteneur.clear()
    with conteneur:
        (
            ui.element("iframe")
            .props(f'src="{source}"')
            .classes("w-full")
            .style("height: min(28rem, 55dvh); border: 0")
            .mark(marker)
        )


async def _reessayer_pdf(conteneur: ui.column, facture_id: int, facture_uuid: str | None = None) -> None:
    """Produit à nouveau le PDF d'une facture déjà émise. N'émet pas une autre facture."""
    try:
        archive = await run_io(generer_pdf, facture_id)
    except PdfIndisponible as erreur:
        ui.notify(str(erreur), type="warning")
        return
    cible_uuid = facture_uuid
    if not cible_uuid:
        facture = await run_io(lire_facture, facture_id)
        cible_uuid = facture.uuid if facture is not None else str(facture_id)
    del archive
    _afficher_pdf(conteneur, f"/factures/{cible_uuid}.pdf")
    ui.notify("PDF produit", type="positive")


def _dialogue_envoi_email(
    type_document: TypeDocument,
    document_id: int,
    contenu: ContenuEmailDocument,
    etat_email: EtatMessagerieHotel,
    cible_staging: str | None,
    *,
    user_id: int | None = None,
    apres=None,
) -> None:
    suffixe = type_document.name
    libelle_doc = type_document.value
    with (
        context.client.layout,
        ui.dialog().props("persistent").mark(f"dialogue-envoi-email-{suffixe}") as dialogue,
        ui.card().classes("w-[36rem] max-w-[95vw] max-h-[90vh] overflow-y-auto gap-3 p-4 sm:p-5"),
    ):
        ui.label(f"Envoyer {libelle_doc.lower()} n° {contenu.numero} par e-mail").classes("text-base font-semibold")
        ui.label(f"Expéditeur : {etat_email.adresse_email}").classes("text-xs text-ardoise")
        if est_staging():
            texte_staging = (
                f"Environnement de test : cet e-mail sera redirigé vers l’administrateur ({cible_staging})."
                if cible_staging
                else "Environnement de test : cet e-mail sera redirigé vers un administrateur actif."
            )
            with ui.row().classes(
                "w-full items-start gap-2 rounded-lg bg-amber-50 border border-amber-200 "
                "px-3 py-2 text-amber-900 text-xs"
            ):
                ui.icon("science", size="1rem").classes("mt-0.5 shrink-0")
                ui.label(texte_staging).classes("flex-1 [overflow-wrap:anywhere]")
        champ_dest = (
            ui.input("Destinataire", value=contenu.destinataire)
            .props("type=email outlined dense")
            .classes("w-full")
            .mark(f"envoi-destinataire-{suffixe}")
        )
        champ_cc = (
            ui.input("Copie (Cc, optionnel — adresses séparées par des virgules)")
            .props("outlined dense")
            .classes("w-full")
            .mark(f"envoi-cc-{suffixe}")
        )
        champ_sujet = (
            ui.input("Objet", value=contenu.sujet)
            .props("outlined dense")
            .classes("w-full")
            .mark(f"envoi-sujet-{suffixe}")
        )
        champ_message = (
            ui.textarea("Message", value=contenu.message)
            .props("rows=7 outlined")
            .classes("w-full")
            .mark(f"envoi-message-{suffixe}")
        )
        with ui.row().classes("items-center gap-1.5 text-xs text-ardoise"):
            ui.icon("attach_file", size="1rem")
            ui.label(f"Pièce jointe : {contenu.nom_pdf}")
        message_erreur = ui.label("").classes("text-sm text-negative hidden [overflow-wrap:anywhere]")

        async def confirmer() -> None:
            message_erreur.classes(add="hidden")
            bouton_envoyer.disable()
            liste_cc = [
                morceau.strip() for morceau in (champ_cc.value or "").replace(";", ",").split(",") if morceau.strip()
            ]
            try:
                resultat = await run_io(
                    partial(
                        envoyer_document_par_email,
                        type_document,
                        document_id,
                        champ_dest.value or "",
                        sujet=champ_sujet.value or "",
                        message=champ_message.value or "",
                        cc=liste_cc,
                        user_id=user_id,
                    )
                )
            except (BrouillonIndisponible, PdfIndisponible, ErreurEmailHotel) as erreur:
                message_erreur.set_text(str(erreur))
                message_erreur.classes(remove="hidden")
                bouton_envoyer.enable()
                return
            dialogue.delete()
            if resultat.resultat_envoi.redirige_staging:
                cibles = ", ".join(resultat.resultat_envoi.destinataires_effectifs)
                ui.notify(
                    f"{libelle_doc} n° {resultat.numero} envoyé (redirigé vers {cibles} en test).",
                    type="positive",
                )
            else:
                ui.notify(
                    f"{libelle_doc} n° {resultat.numero} envoyé par e-mail à {resultat.destinataire}.",
                    type="positive",
                )
            if apres is not None:
                await apres()

        with ui.row().classes("w-full justify-end gap-2 flex-wrap"):
            ui.button("Annuler", on_click=dialogue.delete).props("flat")
            bouton_envoyer = ui.button("Envoyer", icon="send", on_click=confirmer).mark(f"confirmer-envoi-{suffixe}")
    dialogue.open()


def _actions_document(
    type_document: TypeDocument,
    document_id: int,
    source_pdf: str,
    email: str,
    *,
    etat_email: EtatMessagerieHotel | None = None,
    user_id: int | None = None,
    apres=None,
) -> None:
    envoi_direct = etat_email is not None and etat_email.actif

    async def creer_brouillon() -> None:
        if not bouton_brouillon.enabled:
            return
        bouton_brouillon.disable()
        try:
            nom, brouillon = await run_io(preparer_brouillon, type_document, document_id, champ.value or "")
        except (BrouillonIndisponible, PdfIndisponible) as erreur:
            ui.notify(str(erreur), type="warning")
        else:
            ui.download.content(brouillon, filename=nom, media_type="message/rfc822")
            ui.notify("Ouvrez le brouillon .eml depuis les téléchargements du navigateur.", type="positive")
        finally:
            bouton_brouillon.enable()

    async def ouvrir_envoi_direct() -> None:
        assert etat_email is not None
        if not bouton_direct.enabled:
            return
        bouton_direct.disable()
        try:
            contenu = await run_io(preparer_contenu_email_document, type_document, document_id, champ.value or "")
            cible_staging: str | None = None
            if est_staging():
                try:
                    cible_staging = await run_io(email_redirection_staging)
                except CompteEmailIndisponible:
                    cible_staging = None
        except (BrouillonIndisponible, PdfIndisponible) as erreur:
            ui.notify(str(erreur), type="warning")
        else:
            _dialogue_envoi_email(
                type_document,
                document_id,
                contenu,
                etat_email,
                cible_staging,
                user_id=user_id,
                apres=apres,
            )
        finally:
            bouton_direct.enable()

    suffixe = type_document.name
    with ui.column().classes("w-full gap-1"):
        with ui.row().classes("w-full items-end gap-2 flex-wrap"):
            ui.button("Imprimer", icon="print", on_click=lambda: ui.navigate.to(source_pdf, new_tab=True)).mark(
                f"imprimer-{suffixe}"
            )
            champ = (
                ui.input("Email", value=email)
                .props("type=email")
                .classes("flex-1 min-w-[12rem]")
                .mark(f"email-{suffixe}")
            )
            if envoi_direct:
                bouton_direct = ui.button("Envoyer par email", icon="send", on_click=ouvrir_envoi_direct).mark(
                    f"envoyer-{suffixe}"
                )
                bouton_direct.tooltip(f"Envoyer directement via {etat_email.adresse_email}")
                bouton_brouillon = (
                    ui.button("Brouillon .eml", icon="drafts", on_click=creer_brouillon)
                    .props("flat dense")
                    .mark(f"brouillon-{suffixe}")
                )
                bouton_brouillon.tooltip("Télécharger un brouillon .eml avec le PDF en pièce jointe")
            else:
                bouton_brouillon = ui.button("Envoyer par email", on_click=creer_brouillon).mark(f"envoyer-{suffixe}")
                bouton_brouillon.tooltip("Préparer un brouillon avec le PDF en pièce jointe")
        if envoi_direct:
            ui.label(f"Envoi direct via {etat_email.adresse_email}").classes("text-xs text-ardoise")
        elif etat_email is not None and etat_email.connecte:
            etat_txt = (
                "désactivé"
                if etat_email.statut == StatutCompteEmail.desactive
                else "à reconnecter"
            )
            ui.label(f"Compte e-mail {etat_txt} : téléchargement d’un brouillon .eml utilisé.").classes(
                "text-xs text-warning"
            )


async def _rouvrir(dialogue, facture_id: int, apres) -> None:
    """Affiche une autre version de l'historique et retire la fenêtre précédente."""
    page = context.client
    with page.layout:
        await afficher_facture(facture_id, apres=apres)
    dialogue.delete()


def _dialogue_sans_archive(numero: int, jour) -> None:
    """Ancien numéro de facture sans PDF. Aucune nouvelle facturation n'est possible."""
    with context.client.layout, ui.dialog() as dialogue, ui.card().classes("w-full max-w-xl gap-3 p-4 sm:p-5"):
        ui.label(f"Facture n° {numero}").classes("text-lg font-semibold")
        quand = f" du {jour:%d/%m/%Y}" if jour else ""
        ui.label(
            f"La facture n° {numero}{quand} n'a pas de PDF archivé. "
            "La facturation par sélection n'est pas disponible sans cette archive."
        ).classes("text-sm")
        with ui.row().classes("w-full justify-end gap-2 flex-wrap"):
            ui.button("Fermer", on_click=dialogue.delete).props("flat")
    dialogue.open()
