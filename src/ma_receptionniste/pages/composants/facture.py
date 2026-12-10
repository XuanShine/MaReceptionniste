"""Parcours de facturation : saisie, aperçu, émission, consultation."""

from dataclasses import replace
from functools import partial
from uuid import uuid4

from fastapi.responses import PlainTextResponse, RedirectResponse, Response
from nicegui import app, context, ui

from ma_receptionniste.auth import lire_session
from ma_receptionniste.cache_redis import lire_apercu_pdf, stocker_apercu_pdf
from ma_receptionniste.facturation import (
    LIBELLES_REGIME_TVA,
    ApercuPerime,
    DestinataireFacture,
    EmissionImpossible,
    PdfIndisponible,
    destinataire_de_sejour,
    email_du_sejour,
    emettre_facture,
    enregistrer_identite,
    lire_facture,
    lire_facture_par_uuid,
    lire_identite,
    lister_factures,
    numero_sans_archive,
    obtenir_facture_courante,
    preparer_apercu,
)
from ma_receptionniste.facturation_email import BrouillonIndisponible, preparer_brouillon
from ma_receptionniste.facturation_pdf import (
    archiver_devis,
    generer_pdf,
    generer_pdf_apercu,
    lire_devis,
    lire_devis_par_uuid,
    lire_pdf_devis,
)
from ma_receptionniste.models import Devis, RegimeTVA, TypeDocument
from ma_receptionniste.tenant import contexte_hotel, hotel_id_courant, run_io


def _pdf(facture_uuid: str):
    """Sert le PDF d'une facture déjà émise de l'hôtel courant."""
    etat = lire_session()
    if etat is None or etat.hotel_id is None:
        return RedirectResponse("/login", status_code=303)
    with contexte_hotel(etat.hotel_id):
        facture = lire_facture_par_uuid(facture_uuid)
        if facture is None:
            return PlainTextResponse("Facture introuvable", status_code=404)
        try:
            archive = generer_pdf(facture.id)
        except PdfIndisponible as erreur:
            code = 404 if str(erreur) == "Facture introuvable" else 503
            return PlainTextResponse(str(erreur), status_code=code)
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
            return PlainTextResponse("Devis introuvable", status_code=404)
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
        return PlainTextResponse("Aperçu PDF expiré ou introuvable", status_code=404)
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
    source_pdf = f"/devis/{devis.uuid}.pdf"
    with context.client.layout, ui.dialog() as dialogue, ui.card().classes("w-full max-w-3xl gap-3"):
        ui.label(f"Devis n° {devis.numero}").classes("text-lg font-semibold")
        _afficher_pdf(ui.column().classes("w-full"), source_pdf, marker="pdf-devis")
        _actions_document(TypeDocument.devis, devis.id, source_pdf, email)
        with ui.row().classes("w-full justify-end"):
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

    with ui.card().props("flat bordered").classes("w-full rounded-lg px-4 py-3 gap-3"):
        ui.label("Informations de facturation de l'hôtel").classes("text-sm font-semibold")
        ui.label("Le nom, l'adresse, le SIRET et le régime de TVA sont requis pour émettre une facture.").classes(
            "text-sm text-ardoise"
        )
        with ui.grid(columns=2).classes("w-full gap-3"):
            nom = ui.input("Nom", value=identite.nom).classes("col-span-2").mark("nom-hotel")
            adresse = (
                ui.textarea("Adresse", value=identite.adresse)
                .props("rows=3")
                .classes("col-span-2")
                .mark("adresse-hotel")
            )
            siret = ui.input("SIRET", value=identite.siret or "").mark("siret-hotel")
            regime = ui.select(
                {cle.value: libelle for cle, libelle in LIBELLES_REGIME_TVA.items()},
                label="Régime de TVA",
                value=identite.regime_tva.value if identite.regime_tva is not None else None,
                clearable=True,
            ).mark("regime-tva")
            complements = (
                ui.textarea("Informations Supplémentaires", value=identite.complements)
                .props("rows=3")
                .classes("col-span-2")
                .mark("informations-supplementaires-hotel")
            )
        ui.button("Enregistrer les informations de facturation", on_click=enregistrer).mark("enregistrer-identite")


async def ouvrir_facturation(sejour_id: int, *, user_id: int | None, apres) -> None:
    """Point d'entrée du bouton Facturer sur la fiche séjour.

    Une facture courante ouvre sa consultation. Un ancien numéro sans PDF
    ouvre un message. Sinon le formulaire de saisie s'ouvre.
    ``sejour_id`` est l'identifiant de la réservation. ``apres`` recharge la fiche.
    """
    courante = await run_io(obtenir_facture_courante, sejour_id)
    if courante is not None:
        await afficher_facture(courante.id, apres=apres)
        return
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
    """Ouvre le formulaire « Facturation client », puis l'aperçu.

    Le champ est prérempli par la facturation du séjour, sinon par le nom de
    l'occupant. ``remplace_id`` indique la facture qu'une validation remplacera.
    """
    try:
        suggestion = await run_io(destinataire_de_sejour, sejour_id)
    except EmissionImpossible as erreur:
        ui.notify(str(erreur), type="warning")
        return
    _dialogues(sejour_id, suggestion, remplace_id, user_id, apres)


async def afficher_facture(facture_id: int, *, apres=None) -> None:
    """Charge une facture émise et ouvre sa fenêtre de consultation."""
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
    email = await run_io(email_du_sejour, facture.sejour_id)
    user_id = app.storage.user.get("user_id")
    page = context.client

    with page.layout:
        _contenu_facture(facture, historique, email, user_id, apres, erreur_pdf)


def _contenu_facture(facture, historique, email: str, user_id: int | None, apres, erreur_pdf: str | None) -> None:
    """Fenêtre de consultation d'une facture émise."""
    with ui.dialog().props("persistent") as dialogue, ui.card().classes("w-full max-w-3xl gap-3"):
        ui.label(f"Facture n° {facture.numero}").classes("text-lg font-semibold")
        with ui.row().classes("w-full gap-2 flex-wrap"):
            for version in historique:
                ui.button(
                    f"n° {version.numero}",
                    on_click=partial(_rouvrir, dialogue, version.id, apres),
                ).props("outline dense" if version.id != facture.id else "dense")
        colonne = ui.column().classes("w-full")
        if erreur_pdf:
            ui.label(f"La facture n° {facture.numero} est enregistrée. {erreur_pdf}").classes("text-sm")
            ui.button(
                "Produire le PDF",
                on_click=lambda: _reessayer_pdf(colonne, facture.id, facture.uuid),
            ).props("outline").mark("reessayer-pdf")
        else:
            _afficher_pdf(colonne, f"/factures/{facture.uuid}.pdf")
        if not facture.courante:
            ui.label("Cette version est conservée.").classes("text-sm text-ardoise")
        _actions_document(TypeDocument.facture, facture.id, f"/factures/{facture.uuid}.pdf", email)
        with ui.row().classes("w-full justify-end"):
            if facture.courante:
                ui.button(
                    "Annule et remplace",
                    on_click=lambda: _remplacer(dialogue, facture.sejour_id, facture.id, user_id, apres),
                ).props("outline").mark("annule-remplace")
            ui.button("Fermer", on_click=dialogue.delete).props("flat")
    dialogue.open()


def _dialogues(
    sejour_id: int,
    suggestion: DestinataireFacture,
    remplace_id: int | None,
    user_id: int | None,
    apres,
) -> None:
    """Deux fenêtres. La saisie du nom, puis l'aperçu qui n'écrit encore rien.

    Les deux dialogues sont posés sur la page, pas dans la zone qui se
    reconstruit. Le rechargement de la fiche ne les détruit donc pas.
    """
    saisie = {"nom": suggestion.nom}
    etat: dict = {"apercu": None, "cle": None, "en_cours": False}
    page = context.client
    champs: dict = {}

    with page.layout, ui.dialog().props("persistent") as dialogue_nom, ui.card().classes("w-full max-w-lg gap-3"):
        champs["nom"] = ui.input("Facturation client").bind_value(saisie, "nom").classes("w-full").mark("nom-facture")
        with ui.row().classes("w-full justify-end"):
            ui.button("Retour", on_click=lambda: _fermer_saisie(dialogue_nom, dialogue_apercu)).props("flat").mark(
                "retour-nom"
            )
            bouton_apercu = ui.button("Aperçu", on_click=lambda: vers_apercu()).mark("apercu-facture")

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
        """Reprend le nom saisi. L'adresse et le type viennent de la fiche client."""
        return DestinataireFacture(
            type=suggestion.type,
            nom=saisie["nom"] or "",
            adresse=suggestion.adresse,
            adresse_facturation=suggestion.adresse_facturation,
            siren=suggestion.siren,
            numero_tva=suggestion.numero_tva,
            reference_commande=suggestion.reference_commande,
        )

    async def vers_apercu() -> None:
        """Produit le PDF d'aperçu et l'affiche. Aucune facture n'est enregistrée."""
        if etat["en_cours"]:
            return
        etat["en_cours"] = True
        bouton_apercu.disable()
        for cle, element in champs.items():
            saisie[cle] = element.value
        try:
            apercu = await run_io(
                partial(preparer_apercu, sejour_id, _destinataire(), remplace_id=remplace_id)
            )
            pdf = await run_io(generer_pdf_apercu, apercu)
        except EmissionImpossible as erreur:
            ui.notify(str(erreur), type="warning")
            return
        finally:
            etat["en_cours"] = False
            bouton_apercu.enable()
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
            courante = await run_io(obtenir_facture_courante, sejour_id)
            dialogue_apercu.close()
            if apres is not None:
                await apres()
            if courante is not None:
                with page.layout:
                    _fermer_saisie(dialogue_nom, dialogue_apercu)
                    await afficher_facture(courante.id, apres=apres)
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
            .style("height: 28rem; border: 0")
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


def _actions_document(type_document: TypeDocument, document_id: int, source_pdf: str, email: str) -> None:
    async def creer_brouillon() -> None:
        if not bouton.enabled:
            return
        bouton.disable()
        try:
            nom, brouillon = await run_io(preparer_brouillon, type_document, document_id, champ.value or "")
        except (BrouillonIndisponible, PdfIndisponible) as erreur:
            ui.notify(str(erreur), type="warning")
        else:
            ui.download.content(brouillon, filename=nom, media_type="message/rfc822")
            ui.notify("Ouvrez le brouillon .eml depuis les téléchargements du navigateur.", type="positive")
        finally:
            bouton.enable()

    suffixe = type_document.name
    with ui.row().classes("w-full items-end gap-2"):
        ui.button("Imprimer", icon="print", on_click=lambda: ui.navigate.to(source_pdf, new_tab=True)).mark(
            f"imprimer-{suffixe}"
        )
        champ = ui.input("Email", value=email).props("type=email").classes("flex-1").mark(f"email-{suffixe}")
        bouton = ui.button("Envoyer par email", on_click=creer_brouillon).mark(f"envoyer-{suffixe}")
        bouton.tooltip("Préparer un brouillon avec le PDF en pièce jointe")


async def _remplacer(dialogue, sejour_id: int, facture_id: int, user_id: int | None, apres) -> None:
    """Vérifie que le remplacement est possible, puis rouvre le formulaire de saisie.

    La facture d'origine reste en place. Une nouvelle n'existe qu'après Enregistrer.
    """
    page = context.client
    facture = await run_io(lire_facture, facture_id)
    if facture is None:
        return
    try:
        await run_io(partial(preparer_apercu, sejour_id, facture.destinataire, remplace_id=facture_id))
    except EmissionImpossible as erreur:
        ui.notify(str(erreur), type="warning")
        return
    with page.layout:
        await ouvrir_dialogue_facturation(sejour_id, remplace_id=facture_id, user_id=user_id, apres=apres)
    dialogue.delete()


async def _rouvrir(dialogue, facture_id: int, apres) -> None:
    """Affiche une autre version de l'historique et retire la fenêtre précédente."""
    page = context.client
    with page.layout:
        await afficher_facture(facture_id, apres=apres)
    dialogue.delete()


def _dialogue_sans_archive(numero: int, jour) -> None:
    """Ancien numéro de facture sans PDF. Le remplacement est impossible."""
    with context.client.layout, ui.dialog() as dialogue, ui.card().classes("max-w-xl gap-3"):
        ui.label(f"Facture n° {numero}").classes("text-lg font-semibold")
        quand = f" du {jour:%d/%m/%Y}" if jour else ""
        ui.label(
            f"La facture n° {numero}{quand} n'a pas de PDF archivé. "
            "Annule et remplace n'est pas disponible sans cette archive."
        ).classes("text-sm")
        with ui.row().classes("w-full justify-end"):
            ui.button("Fermer", on_click=dialogue.delete).props("flat")
    dialogue.open()
