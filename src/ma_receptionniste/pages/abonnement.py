"""Page d'abonnement de l'hôtel (/abonnement) et routes PDF des factures/avoirs."""

from __future__ import annotations

from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from nicegui import app, context, ui

from ma_receptionniste.abonnements import (
    MENSUALITES_POUR_REMBOURSEMENT,
    PRIX_CHAMBRE_HT_CENTIMES,
    PRIX_INSTALLATION_HT_CENTIMES,
    TAUX_TVA_POUR_MILLE,
    AccesAbonnementRefuse,
    Coordonnees,
    ErreurAbonnement,
    LignePaiement,
    VueAbonnement,
    _aujourd_hui_paris,
    _calculer_montants,
    _mois_suivant,
    a_un_abonnement,
    actualiser_abonnement,
    generer_facture,
    generer_facture_admin,
    lire_abonnement,
    proposer_coordonnees,
    reprendre,
    resilier,
    souscrire,
)
from ma_receptionniste.administration import AccesSuperAdminRefuse, ErreurAdministration
from ma_receptionniste.auth import (
    CHEMIN_CGV,
    est_admin_hotel_courant,
    hotel_courant_info,
    lire_session,
)
from ma_receptionniste.facturation import PdfIndisponible, format_euros
from ma_receptionniste.models import (
    ActivationChannelManager,
    LiaisonWubook,
    ModeEnvironnementPaiement,
    StatutAbonnement,
    StatutPaiementAbonnement,
    TypePaiementAbonnement,
)
from ma_receptionniste.page_erreur import reponse_acces_refuse, reponse_introuvable
from ma_receptionniste.pages.layout import CHEMIN_ABONNEMENT, badge, page
from ma_receptionniste.pages.theme import date_courte
from ma_receptionniste.stancer import ErreurStancer
from ma_receptionniste.tenant import contexte_hotel, run_io

_INTERVALLE_CONFIRMATION_SECONDES = 3.0
_MAX_ESSAIS_CONFIRMATION = 10
_CARTE_DIALOGUE = "w-[32rem] max-w-[94vw] max-h-[90dvh] overflow-y-auto p-4 sm:p-5 gap-4"

BADGES_STATUT_ABONNEMENT: dict[StatutAbonnement, tuple[str, str]] = {
    StatutAbonnement.en_attente_carte: ("En attente de carte", "ardoise"),
    StatutAbonnement.essai: ("Essai gratuit", "primary"),
    StatutAbonnement.actif: ("Actif", "positive"),
    StatutAbonnement.impaye: ("Paiement refusé", "negative"),
    StatutAbonnement.resilie: ("Résilié", "ardoise"),
}

BADGES_STATUT_PAIEMENT: dict[StatutPaiementAbonnement, tuple[str, str]] = {
    StatutPaiementAbonnement.prepare: ("En attente", "warning"),
    StatutPaiementAbonnement.en_cours: ("En cours", "warning"),
    StatutPaiementAbonnement.paye: ("Payé", "positive"),
    StatutPaiementAbonnement.refuse: ("Refusé", "negative"),
    StatutPaiementAbonnement.annule: ("Annulé", "ardoise"),
    StatutPaiementAbonnement.rembourse: ("Remboursé", "ardoise"),
}


def _euros_entiers(centimes: int) -> str:
    if centimes % 100 == 0:
        return f"{centimes // 100}\u00a0€"
    return format_euros(centimes)


def libelle_carte(derniers_chiffres: str | None, expiration: str | None) -> str:
    if derniers_chiffres:
        if expiration:
            return f"•••• {derniers_chiffres}, expire {expiration}"
        return f"•••• {derniers_chiffres}"
    return "Carte enregistrée"


def afficher_tableau_paiements(
    paiements: tuple[LignePaiement, ...],
    *,
    prefixe_pdf: str,
) -> None:
    """Affiche les paiements d'abonnement (tableau dès md, cartes empilées sur mobile)."""
    if not paiements:
        ui.label("Aucun paiement pour le moment.").classes("text-sm text-ardoise")
        return

    with ui.column().classes("w-full gap-0 min-w-0"):
        with ui.element("div").classes(
            "max-md:hidden grid w-full grid-cols-[6.5rem_minmax(0,1fr)_7.5rem_7.5rem_9.5rem] "
            "gap-3 px-3 py-2 text-xs font-semibold text-ardoise bg-slate-50 border-b border-slate-200 rounded-t"
        ):
            ui.label("Date")
            ui.label("Libellé")
            ui.label("Montant TTC").classes("text-right")
            ui.label("Statut")
            ui.label("Documents").classes("text-right")

        with ui.column().classes("w-full gap-2 md:gap-0 min-w-0"):
            for ligne in paiements:
                with ui.element("div").classes(
                    "w-full min-w-0 grid grid-cols-1 md:grid-cols-[6.5rem_minmax(0,1fr)_7.5rem_7.5rem_9.5rem] "
                    "gap-x-3 gap-y-1.5 items-center p-3 md:px-3 md:py-2.5 "
                    "max-md:rounded-lg max-md:border max-md:border-slate-200 max-md:bg-white "
                    "md:border-b md:border-slate-100"
                ):
                    ui.label(date_courte(ligne.date)).classes("text-sm text-ardoise tabular-nums")
                    ui.label(ligne.libelle).classes(
                        "text-sm font-medium text-slate-900 [overflow-wrap:anywhere] min-w-0"
                    )
                    ui.label(format_euros(ligne.montant_ttc_centimes)).classes(
                        "text-sm font-semibold tabular-nums md:text-right"
                    )
                    with ui.row().classes("items-center"):
                        badge(*BADGES_STATUT_PAIEMENT[ligne.statut])
                    with ui.row().classes("items-center gap-3 flex-wrap md:justify-end"):
                        if ligne.numero_facture:
                            ui.link(
                                "Facture",
                                f"{prefixe_pdf}/factures/{ligne.uuid}.pdf",
                                new_tab=True,
                            ).classes(
                                "text-sm text-primary font-medium no-underline hover:underline"
                            ).mark(f"lien-facture-{ligne.uuid}")
                        if ligne.numero_avoir:
                            ui.link(
                                "Avoir",
                                f"{prefixe_pdf}/avoirs/{ligne.uuid}.pdf",
                                new_tab=True,
                            ).classes(
                                "text-sm text-primary font-medium no-underline hover:underline"
                            ).mark(f"lien-avoir-{ligne.uuid}")
                        if not ligne.numero_facture and not ligne.numero_avoir:
                            ui.label("—").classes("text-sm text-ardoise max-md:hidden")


def _est_pdf_introuvable(erreur: PdfIndisponible) -> bool:
    texte = str(erreur).casefold()
    return "introuvable" in texte or "aucune facture" in texte or "aucun avoir" in texte


def _reponse_pdf(archive) -> Response:
    return Response(
        archive.contenu,
        media_type="application/pdf",
        headers={
            "Cache-Control": "private, no-store",
            "Content-Disposition": f'inline; filename="{archive.nom}"',
        },
    )


def _pdf_abonnement_hotel(paiement_uuid: str, *, avoir: bool) -> Response:
    etat = lire_session()
    if etat is None or etat.hotel_id is None:
        return RedirectResponse("/login", status_code=303)
    with contexte_hotel(etat.hotel_id):
        try:
            archive = generer_facture(paiement_uuid, avoir=avoir)
        except AccesAbonnementRefuse as erreur:
            return reponse_acces_refuse(str(erreur))
        except PdfIndisponible as erreur:
            if _est_pdf_introuvable(erreur):
                return reponse_introuvable(str(erreur))
            return PlainTextResponse(str(erreur), status_code=503)
        return _reponse_pdf(archive)


def _pdf_facture_abonnement(paiement_uuid: str) -> Response:
    return _pdf_abonnement_hotel(paiement_uuid, avoir=False)


def _pdf_avoir_abonnement(paiement_uuid: str) -> Response:
    return _pdf_abonnement_hotel(paiement_uuid, avoir=True)


def _pdf_abonnement_admin(hotel_id: int, paiement_uuid: str, *, avoir: bool) -> Response:
    etat = lire_session()
    if etat is None:
        return RedirectResponse("/login", status_code=303)
    try:
        archive = generer_facture_admin(hotel_id, paiement_uuid, avoir=avoir)
    except AccesSuperAdminRefuse as erreur:
        return reponse_acces_refuse(str(erreur))
    except PdfIndisponible as erreur:
        if _est_pdf_introuvable(erreur):
            return reponse_introuvable(str(erreur))
        return PlainTextResponse(str(erreur), status_code=503)
    return _reponse_pdf(archive)


def _pdf_facture_abonnement_admin(hotel_id: int, paiement_uuid: str) -> Response:
    return _pdf_abonnement_admin(hotel_id, paiement_uuid, avoir=False)


def _pdf_avoir_abonnement_admin(hotel_id: int, paiement_uuid: str) -> Response:
    return _pdf_abonnement_admin(hotel_id, paiement_uuid, avoir=True)


def enregistrer_routes_pdf_abonnement() -> None:
    """Enregistre les routes PDF d'abonnement (réenregistrables après vidage du routeur)."""
    chemins = {getattr(route, "path", None) for route in app.routes}
    for chemin, handler in (
        ("/abonnement/factures/{paiement_uuid}.pdf", _pdf_facture_abonnement),
        ("/abonnement/avoirs/{paiement_uuid}.pdf", _pdf_avoir_abonnement),
        ("/admin/hotels/{hotel_id}/abonnement/factures/{paiement_uuid}.pdf", _pdf_facture_abonnement_admin),
        ("/admin/hotels/{hotel_id}/abonnement/avoirs/{paiement_uuid}.pdf", _pdf_avoir_abonnement_admin),
    ):
        if chemin not in chemins:
            app.add_api_route(chemin, handler, methods=["GET"])


enregistrer_routes_pdf_abonnement()


def _verifier_acces_abonnement() -> str | None:
    """Retourne un message 403 si l'accès à /abonnement est refusé, sinon None."""
    if not est_admin_hotel_courant():
        return "Accès réservé aux administrateurs de l'hôtel."
    hotel = hotel_courant_info()
    if hotel is None or hotel.id is None:
        return "Accès réservé aux administrateurs de l'hôtel."
    if hotel.est_template:
        return "Cet hôtel n'a pas besoin d'abonnement."
    if hotel.wubook_liaison != LiaisonWubook.aucune and not a_un_abonnement(hotel.id):
        return "Cet hôtel n'a pas besoin d'abonnement."
    return None


def _charger_etat_abonnement(*, actualiser: bool = True) -> tuple[VueAbonnement, Coordonnees | None]:
    if actualiser:
        try:
            vue = actualiser_abonnement()
        except (ErreurStancer, ErreurAbonnement, ErreurAdministration, TimeoutError):
            vue = lire_abonnement()
    else:
        vue = lire_abonnement()
    coordonnees: Coordonnees | None = None
    if vue.statut in (None, StatutAbonnement.en_attente_carte) and vue.ouverte:
        try:
            coordonnees = proposer_coordonnees()
        except (ErreurAbonnement, ErreurAdministration):
            coordonnees = Coordonnees()
    return vue, coordonnees


def _texte_channel_manager_hotel(vue: VueAbonnement) -> tuple[str, str]:
    if vue.activation == ActivationChannelManager.active:
        return ("Activé", "positive")
    if vue.mode == ModeEnvironnementPaiement.test:
        return ("Mode test : aucun compte Channel Manager n'est créé.", "warning")
    if vue.activation in (ActivationChannelManager.a_faire, ActivationChannelManager.en_cours):
        return ("Activation en cours", "primary")
    return ("Activation en cours de vérification par notre équipe", "warning")


@ui.page(CHEMIN_ABONNEMENT)
async def page_abonnement() -> HTMLResponse | None:
    motif_refus = await run_io(_verifier_acces_abonnement)
    if motif_refus is not None:
        return reponse_acces_refuse(motif_refus)

    client_page = context.client
    etat: dict = {
        "vue": None,
        "coordonnees": None,
        "essais_confirmation": 0,
        "attente_epuisee": False,
        "minuteur": None,
    }

    def arreter_minuteur() -> None:
        minuteur = etat.get("minuteur")
        if minuteur is not None:
            minuteur.deactivate()
            etat["minuteur"] = None

    def configurer_suivi_confirmation(vue: VueAbonnement) -> None:
        arreter_minuteur()
        if vue.statut not in (StatutAbonnement.en_attente_carte, StatutAbonnement.impaye):
            etat["essais_confirmation"] = 0
            etat["attente_epuisee"] = False
            return

        statut_initial = vue.statut
        nb_refuses_initial = sum(1 for p in vue.paiements if p.statut == StatutPaiementAbonnement.refuse)
        etat["essais_confirmation"] = 0
        etat["attente_epuisee"] = False

        async def verifier_confirmation() -> None:
            if client_page.is_deleted:
                arreter_minuteur()
                return
            try:
                nouvelle_vue = await run_io(actualiser_abonnement)
            except AccesAbonnementRefuse:
                arreter_minuteur()
                if not client_page.is_deleted:
                    with client_page:
                        ui.navigate.to("/login")
                return
            except (ErreurStancer, ErreurAbonnement, ErreurAdministration, TimeoutError):
                nouvelle_vue = None

            if client_page.is_deleted:
                arreter_minuteur()
                return

            if nouvelle_vue is not None:
                nb_refuses_apres = sum(1 for p in nouvelle_vue.paiements if p.statut == StatutPaiementAbonnement.refuse)
                if nouvelle_vue.statut != statut_initial or nb_refuses_apres != nb_refuses_initial:
                    arreter_minuteur()
                    etat["vue"] = nouvelle_vue
                    etat["attente_epuisee"] = False
                    if nouvelle_vue.statut in (None, StatutAbonnement.en_attente_carte) and nouvelle_vue.ouverte:
                        try:
                            etat["coordonnees"] = await run_io(proposer_coordonnees)
                        except (ErreurAbonnement, ErreurAdministration):
                            etat["coordonnees"] = Coordonnees()
                    with client_page:
                        contenu.refresh()
                    return

            etat["essais_confirmation"] += 1
            if etat["essais_confirmation"] >= _MAX_ESSAIS_CONFIRMATION:
                arreter_minuteur()
                etat["attente_epuisee"] = True
                if not client_page.is_deleted:
                    with client_page:
                        bandeau_attente.refresh()

        with client_page:
            etat["minuteur"] = ui.timer(
                _INTERVALLE_CONFIRMATION_SECONDES,
                verifier_confirmation,
                immediate=False,
            )

    async def recharger(*, actualiser: bool = True) -> None:
        arreter_minuteur()
        try:
            resultat = await run_io(_charger_etat_abonnement, actualiser=actualiser)
        except AccesAbonnementRefuse:
            if not client_page.is_deleted:
                with client_page:
                    ui.navigate.to("/login")
            return
        if resultat is None or client_page.is_deleted:
            return
        vue, coordonnees = resultat
        etat["vue"] = vue
        etat["coordonnees"] = coordonnees
        etat["attente_epuisee"] = False
        with client_page:
            contenu.refresh()
            configurer_suivi_confirmation(vue)

    @ui.refreshable
    def bandeau_attente() -> None:
        vue: VueAbonnement | None = etat["vue"]
        if vue is None or vue.statut != StatutAbonnement.en_attente_carte:
            return
        if etat["attente_epuisee"]:
            with (
                ui.row()
                .classes(
                    "w-full items-center justify-between gap-3 flex-wrap rounded-lg "
                    "bg-amber-50 border border-amber-300 px-4 py-3 text-amber-900"
                )
                .mark("attente-confirmation-stancer")
            ):
                with ui.row().classes("items-center gap-2 flex-1 min-w-0"):
                    ui.icon("schedule", size="1.2rem").classes("shrink-0")
                    ui.label(
                        "Votre carte n'est pas encore confirmée. Si vous l'avez validée, cliquez sur Actualiser. "
                        "Sinon, recommencez ci-dessous."
                    ).classes("text-sm [overflow-wrap:anywhere]")
                ui.button(
                    "Actualiser",
                    icon="refresh",
                    on_click=lambda: recharger(actualiser=True),
                ).props("outline dense no-caps").mark("actualiser-abonnement")
        else:
            with (
                ui.row()
                .classes(
                    "w-full items-center gap-2 rounded-lg bg-slate-50 border border-slate-200 "
                    "px-4 py-2.5 text-sm text-ardoise"
                )
                .mark("verification-confirmation-stancer")
            ):
                ui.spinner(size="sm", color="primary")
                ui.label("Vérification de la confirmation de Stancer en cours…").classes("[overflow-wrap:anywhere]")

    @ui.refreshable
    def contenu() -> None:
        vue: VueAbonnement | None = etat["vue"]
        if vue is None:
            with (
                ui.card()
                .props("flat bordered")
                .classes("w-full rounded-lg py-10 px-4 items-center justify-center gap-3")
                .mark("chargement-abonnement")
            ):
                ui.spinner(size="lg", color="primary")
                ui.label("Chargement de votre abonnement…").classes("text-sm text-ardoise")
            return

        if vue.statut in (None, StatutAbonnement.en_attente_carte):
            bandeau_attente()
            _afficher_souscription(vue, etat["coordonnees"] or Coordonnees(), client_page)
        else:
            _afficher_abonnement_actif(vue, client_page, recharger)

    with page(CHEMIN_ABONNEMENT, "Abonnement", responsive=True):
        with ui.column().classes("w-full gap-4 min-w-0"):
            contenu()

    ui.timer(0, lambda: recharger(actualiser=True), once=True)
    return None


def _afficher_souscription(vue: VueAbonnement, coords: Coordonnees, client_page) -> None:
    install_ht, _, install_ttc = _calculer_montants(PRIX_INSTALLATION_HT_CENTIMES, TAUX_TVA_POUR_MILLE)
    auj = _aujourd_hui_paris()
    premier_debit = _mois_suivant(auj, auj.day)

    # 1. Carte offre
    with (
        ui.card()
        .props("flat bordered")
        .classes("w-full max-w-full min-w-0 rounded-lg p-4 sm:p-5 gap-3")
        .mark("offre-abonnement")
    ):
        with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
            ui.label("1 mois d'essai gratuit, sans engagement").classes(
                "text-lg font-semibold text-primary [overflow-wrap:anywhere]"
            )
            if vue.mode == ModeEnvironnementPaiement.test:
                badge("Mode test", "warning")

        ui.label(f"Ensuite {_euros_entiers(PRIX_CHAMBRE_HT_CENTIMES)} HT par chambre et par mois").classes(
            "text-sm font-medium text-slate-700"
        )

        with ui.column().classes("w-full gap-1.5 pt-1"):
            with ui.row().classes("items-center gap-2 flex-wrap"):
                ui.icon("check_circle", size="1.1rem").classes("text-positive shrink-0")
                ui.label("Channel Manager").classes("text-sm text-slate-800")
            with ui.row().classes("items-center gap-2 flex-wrap"):
                ui.icon("schedule", size="1.1rem").classes("text-ardoise shrink-0")
                ui.label("Moteur de réservation").classes("text-sm text-slate-700")
                badge("Bientôt disponible", "ardoise")
            with ui.row().classes("items-center gap-2 flex-wrap"):
                ui.icon("schedule", size="1.1rem").classes("text-ardoise shrink-0")
                ui.label("Site web").classes("text-sm text-slate-700")
                badge("Bientôt disponible", "ardoise")

        with ui.element("div").classes(
            "w-full rounded-lg bg-slate-50 border border-slate-200 px-3.5 py-2.5 text-sm"
        ):
            if vue.nb_chambres > 0:
                mot_chambre = "chambre" if vue.nb_chambres == 1 else "chambres"
                ui.label(
                    f"Votre hôtel : {vue.nb_chambres} {mot_chambre}, "
                    f"soit {format_euros(vue.mensualite_ht_centimes)} HT par mois "
                    f"({format_euros(vue.mensualite_ttc_centimes)} TTC)"
                ).classes("font-medium text-slate-800 [overflow-wrap:anywhere]")
            else:
                ui.label("Ajoutez vos chambres dans Gestion des chambres pour voir le montant.").classes(
                    "text-ardoise [overflow-wrap:anywhere]"
                )

    # 2. Abonnement fermé -> aucun formulaire
    if not vue.ouverte:
        with ui.card().props("flat bordered").classes("w-full max-w-full min-w-0 rounded-lg p-4 sm:p-5"):
            ui.label("L'abonnement en ligne n'est pas encore ouvert.").classes("text-sm text-ardoise")
        if vue.paiements:
            _carte_paiements(vue.paiements, prefixe_pdf="/abonnement")
        return

    # 3. Formulaire en trois groupes
    with (
        ui.card()
        .props("flat bordered")
        .classes("w-full max-w-full min-w-0 rounded-lg p-4 sm:p-5 gap-5")
        .mark("formulaire-abonnement")
    ):
        ui.label("Vos coordonnées").classes("text-base font-semibold")

        # Groupe Société
        with ui.column().classes("w-full gap-2 min-w-0"):
            ui.label("Société").classes("text-sm font-semibold text-primary")
            with ui.element("div").classes("w-full grid grid-cols-1 sm:grid-cols-2 gap-3"):
                champ_raison = (
                    ui.input("Raison sociale *", value=coords.raison_sociale)
                    .classes("w-full min-w-0")
                    .mark("abo-raison-sociale")
                )
                champ_siren = (
                    ui.input("SIREN (9 chiffres) *", value=coords.siren)
                    .classes("w-full min-w-0")
                    .mark("abo-siren")
                )
                champ_tva = (
                    ui.input("Numéro de TVA (facultatif)", value=coords.numero_tva)
                    .classes("w-full min-w-0")
                    .mark("abo-numero-tva")
                )
                with ui.column().classes("w-full gap-1 min-w-0"):
                    champ_adresse_fact = (
                        ui.input(
                            "Adresse de facturation (facultatif)",
                            value=coords.adresse_facturation,
                        )
                        .classes("w-full min-w-0")
                        .mark("abo-adresse-facturation")
                    )
                    ui.label("Si différente de l'adresse de l'hôtel").classes("text-xs text-ardoise")

        ui.separator()

        # Groupe Hôtel
        with ui.column().classes("w-full gap-2 min-w-0"):
            ui.label("Hôtel").classes("text-sm font-semibold text-primary")
            with ui.element("div").classes("w-full grid grid-cols-1 sm:grid-cols-2 gap-3"):
                champ_etab_nom = (
                    ui.input("Nom *", value=coords.etablissement_nom)
                    .classes("w-full min-w-0")
                    .mark("abo-etab-nom")
                )
                champ_adresse = (
                    ui.input("Adresse *", value=coords.adresse)
                    .classes("w-full min-w-0")
                    .mark("abo-etab-adresse")
                )
                champ_cp = (
                    ui.input("Code postal *", value=coords.code_postal)
                    .classes("w-full min-w-0")
                    .mark("abo-etab-cp")
                )
                champ_ville = (
                    ui.input("Ville *", value=coords.ville)
                    .classes("w-full min-w-0")
                    .mark("abo-etab-ville")
                )
                champ_tel = (
                    ui.input("Téléphone *", value=coords.telephone)
                    .classes("w-full min-w-0")
                    .mark("abo-etab-telephone")
                )
                with ui.column().classes("w-full gap-1 min-w-0"):
                    champ_site = (
                        ui.input("Site web *", value=coords.site)
                        .classes("w-full min-w-0")
                        .mark("abo-etab-site")
                    )
                    ui.label("Sans site, indiquez une page où l'on trouve votre hôtel.").classes(
                        "text-xs text-ardoise"
                    )
                champ_email = (
                    ui.input("E-mail *", value=coords.email)
                    .props("type=email")
                    .classes("w-full min-w-0")
                    .mark("abo-etab-email")
                )

        ui.separator()

        # Groupe Responsable
        with ui.column().classes("w-full gap-2 min-w-0"):
            ui.label("Responsable").classes("text-sm font-semibold text-primary")
            with ui.element("div").classes("w-full grid grid-cols-1 sm:grid-cols-2 gap-3"):
                champ_prenom = (
                    ui.input("Prénom *", value=coords.prenom)
                    .classes("w-full min-w-0")
                    .mark("abo-resp-prenom")
                )
                champ_nom = (
                    ui.input("Nom *", value=coords.nom)
                    .classes("w-full min-w-0")
                    .mark("abo-resp-nom")
                )
                champ_tel_resp = (
                    ui.input("Téléphone *", value=coords.telephone_responsable)
                    .classes("w-full min-w-0")
                    .mark("abo-resp-telephone")
                )
                champ_email_resp = (
                    ui.input("E-mail *", value=coords.email_responsable)
                    .props("type=email")
                    .classes("w-full min-w-0")
                    .mark("abo-resp-email")
                )

        ui.separator()

        # 4. Option installation
        case_installation = ui.checkbox(
            f"Installation et migration de mes données : {_euros_entiers(install_ht)} HT "
            f"({_euros_entiers(install_ttc)} TTC), remboursés après {MENSUALITES_POUR_REMBOURSEMENT} mois "
            "d'abonnement payés",
            value=False,
        ).mark("option-installation")

        # 5. Case CGV avec lien externe qui ne coche pas la case
        with ui.row().classes("w-full items-center gap-2 flex-wrap"):
            case_cgv = ui.checkbox("J'accepte les conditions générales de vente", value=False).mark("accepter-cgv")
            ui.link("Lire les CGV", CHEMIN_CGV, new_tab=True).classes(
                "text-sm text-primary font-medium no-underline hover:underline"
            ).mark("lien-cgv")

        # 6. Récapitulatif dynamique
        with (
            ui.column()
            .classes("w-full gap-1 rounded-lg bg-slate-50 border border-slate-200 px-3.5 py-3 text-sm")
            .mark("recapitulatif-abonnement")
        ):
            lbl_aujourdhui = ui.label("").classes("font-semibold text-slate-900 [overflow-wrap:anywhere]")
            ui.label(
                f"Premier débit le {date_courte(premier_debit)} : "
                f"{format_euros(vue.mensualite_ttc_centimes)} TTC, selon le nombre de chambres ce jour-là"
            ).classes("text-slate-700 [overflow-wrap:anywhere]")

        def maj_recap() -> None:
            if case_installation.value:
                lbl_aujourdhui.set_text(f"Aujourd'hui : {format_euros(install_ttc)} TTC")
            else:
                lbl_aujourdhui.set_text(f"Aujourd'hui : {format_euros(0)}")

        case_installation.on_value_change(lambda _: maj_recap())
        maj_recap()

        # 7. Action + erreur + aide
        en_cours = False

        async def lancer_souscription() -> None:
            nonlocal en_cours
            if en_cours or bouton_souscrire.is_deleted:
                return
            en_cours = True
            erreur_lbl.set_text("")
            erreur_lbl.set_visibility(False)
            bouton_souscrire.disable()
            bouton_souscrire.props("loading")

            saisie = Coordonnees(
                raison_sociale=champ_raison.value or "",
                siren=champ_siren.value or "",
                numero_tva=champ_tva.value or "",
                adresse_facturation=champ_adresse_fact.value or "",
                etablissement_nom=champ_etab_nom.value or "",
                adresse=champ_adresse.value or "",
                code_postal=champ_cp.value or "",
                ville=champ_ville.value or "",
                telephone=champ_tel.value or "",
                site=champ_site.value or "",
                email=champ_email.value or "",
                prenom=champ_prenom.value or "",
                nom=champ_nom.value or "",
                telephone_responsable=champ_tel_resp.value or "",
                email_responsable=champ_email_resp.value or "",
            )
            try:
                url = await run_io(
                    souscrire,
                    saisie,
                    installation=bool(case_installation.value),
                    cgv_acceptees=bool(case_cgv.value),
                )
            except AccesAbonnementRefuse:
                en_cours = False
                if not client_page.is_deleted:
                    with client_page:
                        ui.navigate.to("/login")
                return
            except (ErreurAbonnement, ErreurAdministration, ErreurStancer) as erreur:
                en_cours = False
                if not client_page.is_deleted:
                    with client_page:
                        if not erreur_lbl.is_deleted:
                            erreur_lbl.set_text(str(erreur))
                            erreur_lbl.set_visibility(True)
                        if not bouton_souscrire.is_deleted:
                            bouton_souscrire.props(remove="loading")
                            bouton_souscrire.enable()
                return

            if url and not client_page.is_deleted:
                with client_page:
                    ui.navigate.to(url)
            else:
                en_cours = False
                if not client_page.is_deleted and not bouton_souscrire.is_deleted:
                    with client_page:
                        bouton_souscrire.props(remove="loading")
                        bouton_souscrire.enable()

        with ui.column().classes("w-full gap-2 items-start"):
            bouton_souscrire = (
                ui.button("Commencer l'essai gratuit", on_click=lancer_souscription)
                .props("no-caps")
                .classes("w-full sm:w-auto")
                .mark("commencer-essai")
            )
            erreur_lbl = (
                ui.label("")
                .classes("text-sm text-negative [overflow-wrap:anywhere]")
                .mark("erreur-abonnement")
            )
            erreur_lbl.set_visibility(False)
            ui.label("Vous enregistrez votre carte sur la page sécurisée de Stancer.").classes(
                "text-xs text-ardoise [overflow-wrap:anywhere]"
            )

    if vue.paiements:
        _carte_paiements(vue.paiements, prefixe_pdf="/abonnement")


def _carte_paiements(paiements: tuple[LignePaiement, ...], *, prefixe_pdf: str) -> None:
    with (
        ui.card()
        .props("flat bordered")
        .classes("w-full max-w-full min-w-0 rounded-lg p-4 sm:p-5 gap-3")
        .mark("paiements-abonnement")
    ):
        ui.label("Paiements et factures").classes("text-base font-semibold")
        afficher_tableau_paiements(paiements, prefixe_pdf=prefixe_pdf)


def _afficher_abonnement_actif(vue: VueAbonnement, client_page, recharger) -> None:
    assert vue.statut is not None
    auj = _aujourd_hui_paris()

    # 3. Bandeau paiement refusé en haut
    refuses = [p for p in vue.paiements if p.statut == StatutPaiementAbonnement.refuse]
    if refuses or vue.statut == StatutAbonnement.impaye:
        with (
            ui.column()
            .classes(
                "w-full gap-2 rounded-lg bg-red-50 border border-red-200 px-4 py-3 text-red-900"
            )
            .mark("bandeau-paiement-refuse")
        ):
            with ui.row().classes("items-center gap-2"):
                ui.icon("error_outline", size="1.2rem").classes("shrink-0 text-negative")
                ui.label("Un paiement de votre abonnement a été refusé.").classes("text-sm font-semibold")
            for p in refuses:
                with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap pt-1"):
                    ui.label(f"{p.libelle} — {format_euros(p.montant_ttc_centimes)} TTC").classes(
                        "text-sm [overflow-wrap:anywhere]"
                    )
                    if p.url_paiement and p.url_paiement.startswith("https://"):
                        ui.link("Payer maintenant", p.url_paiement, new_tab=False).classes(
                            "inline-flex items-center px-3 py-1.5 rounded bg-negative text-white "
                            "text-sm font-medium no-underline hover:opacity-90"
                        ).mark("payer-maintenant")

    # 1. Carte état
    with (
        ui.card()
        .props("flat bordered")
        .classes("w-full max-w-full min-w-0 rounded-lg p-4 sm:p-5 gap-4")
        .mark("etat-abonnement")
    ):
        with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
            with ui.row().classes("items-center gap-2 flex-wrap"):
                ui.label("Votre abonnement").classes("text-base font-semibold")
                badge(*BADGES_STATUT_ABONNEMENT[vue.statut])
                if vue.mode == ModeEnvironnementPaiement.test:
                    badge("Mode test", "warning")

        with ui.column().classes("w-full gap-1.5 text-sm text-slate-800"):
            if vue.statut == StatutAbonnement.essai and vue.essai_fin_le is not None:
                ui.label(f"Essai gratuit jusqu'au {date_courte(vue.essai_fin_le)}").classes("font-medium text-primary")

            if vue.statut == StatutAbonnement.resilie:
                if vue.fin_service_le is not None:
                    if auj >= vue.fin_service_le:
                        ui.label(f"Votre abonnement s'est arrêté le {date_courte(vue.fin_service_le)}.").classes(
                            "font-medium text-slate-700"
                        )
                    else:
                        ui.label(f"Votre abonnement s'arrête le {date_courte(vue.fin_service_le)}.").classes(
                            "font-medium text-slate-700"
                        )
            elif vue.prochain_debit_le is not None:
                mot_chambre = "chambre" if vue.nb_chambres == 1 else "chambres"
                ui.label(
                    f"Prochain débit le {date_courte(vue.prochain_debit_le)} : "
                    f"{format_euros(vue.mensualite_ttc_centimes)} TTC estimés "
                    f"({vue.nb_chambres} {mot_chambre})"
                ).classes("[overflow-wrap:anywhere]")

            with ui.row().classes("items-center gap-2 flex-wrap text-ardoise"):
                ui.icon("credit_card", size="1.05rem").classes("shrink-0")
                ui.label(libelle_carte(vue.carte_derniers_chiffres, vue.carte_expiration))

        # 2. Channel Manager
        ui.separator()
        cm_texte, cm_couleur = _texte_channel_manager_hotel(vue)
        with ui.row().classes("w-full items-center gap-2 flex-wrap").mark("etat-channel-manager"):
            ui.label("Channel Manager :").classes("text-sm font-medium text-slate-700")
            badge(cm_texte, cm_couleur)

        # 6. Installation
        if vue.installation_remboursee:
            ligne_install = next(
                (
                    p
                    for p in vue.paiements
                    if p.type_paiement == TypePaiementAbonnement.installation
                    and p.statut == StatutPaiementAbonnement.rembourse
                ),
                None,
            )
            date_remb = ligne_install.rembourse_le if ligne_install is not None else None
            texte_install = (
                f"Installation remboursée le {date_courte(date_remb)}."
                if date_remb is not None
                else "Installation remboursée."
            )
            ui.label(texte_install).classes("text-sm text-positive font-medium").mark("etat-installation")
        elif vue.installation_demandee:
            ui.label(
                f"Installation : notre équipe vous contactera. Les {_euros_entiers(PRIX_INSTALLATION_HT_CENTIMES)} HT "
                f"vous seront remboursés après {MENSUALITES_POUR_REMBOURSEMENT} mois d'abonnement payés."
            ).classes("text-sm text-slate-700 [overflow-wrap:anywhere]").mark("etat-installation")

        # 5. Actions Résilier / Reprendre
        with ui.row().classes("w-full items-center justify-end gap-2 flex-wrap pt-1"):
            if vue.statut == StatutAbonnement.resilie:
                ui.button(
                    "Reprendre l'abonnement",
                    icon="replay",
                    on_click=lambda v=vue: _ouvrir_dialogue_reprise(client_page, v, recharger),
                ).props("no-caps").mark("reprendre-abonnement")
            else:
                ui.button(
                    "Résilier l'abonnement",
                    icon="cancel",
                    on_click=lambda v=vue: _ouvrir_dialogue_resiliation(client_page, v, recharger),
                ).props("outline color=negative no-caps").mark("resilier-abonnement")

    # 4. Tableau des paiements
    _carte_paiements(vue.paiements, prefixe_pdf="/abonnement")


def _ouvrir_dialogue_resiliation(client_page, vue: VueAbonnement, recharger) -> None:
    with (
        client_page.layout,
        ui.dialog().props("persistent").mark("dialogue-resiliation") as dialogue,
        ui.card().classes(_CARTE_DIALOGUE),
    ):
        ui.label("Résilier l'abonnement ?").classes("text-base font-semibold")
        if vue.prochain_debit_le is not None:
            message = (
                f"Aucun nouveau débit ne sera fait. Votre abonnement reste actif jusqu'au "
                f"{date_courte(vue.prochain_debit_le)}."
            )
        else:
            message = "Aucun nouveau débit ne sera fait."
        ui.label(message).classes("text-sm text-slate-700 [overflow-wrap:anywhere]")
        erreur_lbl = ui.label("").classes("text-sm text-negative [overflow-wrap:anywhere]")
        erreur_lbl.set_visibility(False)

        async def confirmer() -> None:
            client = dialogue.client
            erreur_lbl.set_visibility(False)
            bouton_resilier.disable()
            bouton_resilier.props("loading")
            try:
                await run_io(resilier)
            except (ErreurAbonnement, ErreurAdministration) as erreur:
                if not client.is_deleted:
                    with client:
                        if not erreur_lbl.is_deleted:
                            erreur_lbl.set_text(str(erreur))
                            erreur_lbl.set_visibility(True)
                        if not bouton_resilier.is_deleted:
                            bouton_resilier.props(remove="loading")
                            bouton_resilier.enable()
                return
            if client.is_deleted:
                return
            if not dialogue.is_deleted:
                dialogue.delete()
            if not client.is_deleted:
                with client:
                    ui.notify("Votre abonnement a été résilié.", type="positive")
                    await recharger(actualiser=False)

        with ui.row().classes("w-full justify-end gap-2 flex-wrap"):
            ui.button("Garder mon abonnement", on_click=dialogue.delete).props("flat no-caps").mark(
                "garder-abonnement"
            )
            bouton_resilier = (
                ui.button("Résilier", on_click=confirmer).props("color=negative no-caps").mark("confirmer-resiliation")
            )
    dialogue.open()


def _ouvrir_dialogue_reprise(client_page, vue: VueAbonnement, recharger) -> None:
    auj = _aujourd_hui_paris()
    fin_passee = vue.fin_service_le is None or auj >= vue.fin_service_le

    with (
        client_page.layout,
        ui.dialog().props("persistent").mark("dialogue-reprise") as dialogue,
        ui.card().classes(_CARTE_DIALOGUE),
    ):
        ui.label("Reprendre l'abonnement").classes("text-base font-semibold")
        if fin_passee:
            ui.label(
                f"Votre carte sera débitée aujourd'hui de {format_euros(vue.mensualite_ttc_centimes)} TTC."
            ).classes("text-sm font-medium text-amber-900 rounded-lg bg-amber-50 border border-amber-300 px-3 py-2")
        else:
            ui.label(
                f"Votre abonnement reprendra sans nouveau débit avant le {date_courte(vue.fin_service_le)}."
            ).classes("text-sm text-slate-700 [overflow-wrap:anywhere]")

        with ui.row().classes("w-full items-center gap-2 flex-wrap"):
            case_cgv = ui.checkbox("J'accepte les conditions générales de vente", value=False).mark(
                "accepter-cgv-reprise"
            )
            ui.link("Lire les CGV", CHEMIN_CGV, new_tab=True).classes(
                "text-sm text-primary font-medium no-underline hover:underline"
            )

        erreur_lbl = ui.label("").classes("text-sm text-negative [overflow-wrap:anywhere]").mark("erreur-reprise")
        erreur_lbl.set_visibility(False)

        async def confirmer() -> None:
            client = dialogue.client
            erreur_lbl.set_visibility(False)
            bouton_confirmer.disable()
            bouton_confirmer.props("loading")
            try:
                await run_io(reprendre, cgv_acceptees=bool(case_cgv.value))
            except (ErreurAbonnement, ErreurAdministration, ErreurStancer) as erreur:
                if not client.is_deleted:
                    with client:
                        if not erreur_lbl.is_deleted:
                            erreur_lbl.set_text(str(erreur))
                            erreur_lbl.set_visibility(True)
                        if not bouton_confirmer.is_deleted:
                            bouton_confirmer.props(remove="loading")
                            bouton_confirmer.enable()
                return
            if client.is_deleted:
                return
            if not dialogue.is_deleted:
                dialogue.delete()
            if not client.is_deleted:
                with client:
                    ui.notify("Votre abonnement a été repris.", type="positive")
                    await recharger(actualiser=False)

        with ui.row().classes("w-full justify-end gap-2 flex-wrap"):
            ui.button("Annuler", on_click=dialogue.delete).props("flat no-caps")
            bouton_confirmer = (
                ui.button("Reprendre", on_click=confirmer).props("no-caps").mark("confirmer-reprise")
            )
    dialogue.open()
