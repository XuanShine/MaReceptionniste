"""Composant NiceGUI « Paiements en ligne & liens » dans l'onglet Règlements de la fiche séjour.

Après la suppression d'un dialogue, la suite s'exécute dans le contexte de la page (`with client_page`),
car celui du bouton disparaît avec le dialogue.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from functools import partial
from zoneinfo import ZoneInfo

from nicegui import context, ui

from ma_receptionniste.chiffrement import est_staging
from ma_receptionniste.email_hotel import (
    CompteEmailIndisponible,
    ErreurEmailHotel,
    EtatMessagerieHotel,
    email_redirection_staging,
    etat_messagerie_hotel,
)
from ma_receptionniste.facturation import format_euros
from ma_receptionniste.models import (
    ModeEnvironnementPaiement,
    SourceRemboursement,
    StatutDemandeRemboursement,
    StatutLienPaiement,
    TypeModeleEmailPaiement,
    TypeOperationPaiement,
)
from ma_receptionniste.pages.layout import CHEMIN_PAIEMENTS, badge
from ma_receptionniste.paiements import (
    ErreurPaiement,
    ResumeConfigurationPublique,
    ResumeDemandeRemboursement,
    ResumeLienPaiement,
    annuler_demande_remboursement,
    annuler_lien_paiement,
    capturer_preautorisation,
    creer_lien_paiement,
    demander_remboursement,
    envoyer_confirmation_paiement_par_email,
    envoyer_lien_paiement_par_email,
    generer_qrcode_lien_svg,
    liberer_preautorisation,
    lister_configurations_actives,
    lister_liens_paiement_reservation,
    preparer_brouillon_email_paiement,
    preparer_contenu_email_paiement,
    refuser_demande_remboursement,
    valider_demande_remboursement,
)
from ma_receptionniste.tenant import run_io

_CARTE_DIALOGUE = "w-[34rem] max-w-[95vw] max-h-[90vh] overflow-y-auto p-4 sm:p-5 gap-3"
_CARTE_DIALOGUE_PARTAGE = "w-[40rem] max-w-[96vw] max-h-[90vh] overflow-y-auto p-4 sm:p-5 gap-4"

_MOTIF_DEFAUT_ENCAISSEMENT = "Règlement du séjour"
_MOTIF_DEFAUT_CAUTION = "Caution / empreinte bancaire"

_OPTIONS_VALIDITE = {
    "24": "24 h",
    "48": "48 h",
    "72": "72 h",
    "168": "7 jours",
    "personnalisee": "Personnalisée",
}

_STATUTS_PAYABLES = frozenset(
    {
        StatutLienPaiement.en_attente,
        StatutLienPaiement.en_cours,
        StatutLienPaiement.echoue,
    }
)
_STATUTS_REMBOURSABLES = frozenset(
    {
        StatutLienPaiement.paye,
        StatutLienPaiement.partiellement_rembourse,
    }
)
_STATUTS_CONFIRMES_EMAIL = frozenset(
    {
        StatutLienPaiement.paye,
        StatutLienPaiement.partiellement_rembourse,
        StatutLienPaiement.rembourse,
    }
)

_BADGES_STATUT_LIEN: dict[StatutLienPaiement, tuple[str, str]] = {
    StatutLienPaiement.en_attente: ("En attente", "warning"),
    StatutLienPaiement.en_cours: ("En cours", "primary"),
    StatutLienPaiement.autorise: ("Caution autorisée", "primary"),
    StatutLienPaiement.paye: ("Payé", "positive"),
    StatutLienPaiement.partiellement_rembourse: ("Partiellement remboursé", "warning"),
    StatutLienPaiement.rembourse: ("Remboursé", "ardoise"),
    StatutLienPaiement.libere: ("Caution libérée", "ardoise"),
    StatutLienPaiement.echoue: ("Échoué", "negative"),
    StatutLienPaiement.expire: ("Expiré", "ardoise"),
    StatutLienPaiement.annule: ("Annulé", "ardoise"),
    StatutLienPaiement.conteste: ("Contesté", "negative"),
}

_BADGES_STATUT_DEMANDE: dict[StatutDemandeRemboursement, tuple[str, str]] = {
    StatutDemandeRemboursement.en_attente_validation: ("En attente de validation", "warning"),
    StatutDemandeRemboursement.en_cours: ("En cours", "primary"),
    StatutDemandeRemboursement.executee: ("Exécutée", "positive"),
    StatutDemandeRemboursement.refusee: ("Refusée", "ardoise"),
    StatutDemandeRemboursement.annulee: ("Annulée", "ardoise"),
    StatutDemandeRemboursement.echouee: ("Échouée", "negative"),
}


def _formater_dt(dt: datetime | None, tz: ZoneInfo) -> str:
    if dt is None:
        return "—"
    ref = dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt
    return ref.astimezone(tz).strftime("%d/%m/%Y %H:%M")


def _euros_en_centimes(valeur: object) -> int | None:
    if valeur is None or valeur == "":
        return None
    brut = str(valeur).strip().replace("\u00a0", "").replace(" ", "").replace(",", ".")
    if not brut:
        return None
    try:
        dec = Decimal(brut)
    except InvalidOperation:
        return None
    if not dec.is_finite():
        return None
    return int((dec * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _parser_cc(brut: str | None) -> list[str]:
    return [morceau.strip() for morceau in (brut or "").replace(";", ",").split(",") if morceau.strip()]


def _calculer_expiration_personnalisee(jour_texte: str | None, heure_texte: str | None, tz: ZoneInfo) -> datetime:
    propre_jour = (jour_texte or "").strip()
    if not propre_jour:
        raise ErreurPaiement("Renseignez la date d’expiration personnalisée.")
    try:
        jour = date.fromisoformat(propre_jour)
    except ValueError as erreur:
        raise ErreurPaiement("Date d’expiration invalide (format attendu : AAAA-MM-JJ).") from erreur
    propre_heure = (heure_texte or "18:00").strip() or "18:00"
    try:
        heure = time.fromisoformat(propre_heure)
    except ValueError as erreur:
        raise ErreurPaiement("Heure d’expiration invalide (format attendu : HH:MM).") from erreur
    return datetime.combine(jour, heure, tzinfo=tz).astimezone(UTC)


def _cible_staging_optionnelle() -> str | None:
    if not est_staging():
        return None
    try:
        return email_redirection_staging()
    except CompteEmailIndisponible:
        return None


def _bandeau_staging_email(cible_staging: str | None) -> None:
    if not est_staging():
        return
    texte = (
        f"Environnement de test : cet e-mail sera redirigé vers l’administrateur ({cible_staging})."
        if cible_staging
        else "Environnement de test : cet e-mail sera redirigé vers un administrateur actif."
    )
    with ui.row().classes(
        "w-full items-start gap-2 rounded-lg bg-amber-50 border border-amber-200 "
        "px-3 py-2 text-amber-900 text-xs"
    ):
        ui.icon("science", size="1rem").classes("mt-0.5 shrink-0")
        ui.label(texte).classes("flex-1 [overflow-wrap:anywhere]")


def charger_etat_paiements_en_ligne(
    reservation_id: int,
) -> tuple[
    list[ResumeConfigurationPublique],
    list[ResumeLienPaiement],
    EtatMessagerieHotel,
    str | None,
]:
    """Charge en un seul appel synchrone (via run_io) l'état initial du bloc paiements en ligne."""
    return (
        lister_configurations_actives(),
        lister_liens_paiement_reservation(reservation_id),
        etat_messagerie_hotel(),
        _cible_staging_optionnelle(),
    )


def monter_bloc_paiements_en_ligne(
    *,
    reservation_id: int,
    obtenir_solde_centimes: Callable[[], int],
    obtenir_email_client: Callable[[], str],
    est_admin: bool,
    user_id: int | None,
    fuseau: ZoneInfo,
    apres_changement_reglements: Callable[[], Awaitable[None]],
    apres_changement_historique: Callable[[], Awaitable[None]],
    donnees_initiales: tuple[
        list[ResumeConfigurationPublique],
        list[ResumeLienPaiement],
        EtatMessagerieHotel,
        str | None,
    ],
) -> Callable[[], Awaitable[None]]:
    """Monte la section « Paiements en ligne & liens » sous la saisie manuelle des règlements."""
    client_page = context.client
    configs_init, liens_init, etat_email_init, cible_staging_init = donnees_initiales
    etat_ui: dict = {
        "configs": configs_init,
        "liens": liens_init,
        "etat_email": etat_email_init,
        "cible_staging": cible_staging_init,
    }

    async def actualiser(*, reglements: bool = False, historique: bool = False) -> None:
        configs, liens, etat_email, cible_staging = await run_io(  # type: ignore[misc]
            charger_etat_paiements_en_ligne,
            reservation_id,
        )
        etat_ui["configs"] = configs
        etat_ui["liens"] = liens
        etat_ui["etat_email"] = etat_email
        etat_ui["cible_staging"] = cible_staging
        section.refresh()
        if reglements:
            await apres_changement_reglements()
        elif historique:
            await apres_changement_historique()

    async def ouvrir_partage(lien: ResumeLienPaiement) -> None:
        try:
            qr = await run_io(partial(generer_qrcode_lien_svg, lien.id, scale=6))
            contenu = await run_io(partial(preparer_contenu_email_paiement, lien.id, email_facultatif=True))
        except ErreurPaiement as erreur:
            ui.notify(str(erreur), type="warning")
            return
        _dialogue_partage_lien(
            client_page,
            lien,
            qr.data_uri,
            qr.svg,
            contenu,
            etat_ui["etat_email"],
            etat_ui["cible_staging"],
            user_id=user_id,
            apres_envoi=lambda: actualiser(historique=True),
        )

    async def ouvrir_confirmation_email(lien: ResumeLienPaiement) -> None:
        try:
            contenu = await run_io(
                partial(
                    preparer_contenu_email_paiement,
                    lien.id,
                    type_modele=TypeModeleEmailPaiement.confirmation_paiement,
                    email_facultatif=True,
                )
            )
        except ErreurPaiement as erreur:
            ui.notify(str(erreur), type="warning")
            return
        _dialogue_confirmation_email(
            client_page,
            lien,
            contenu,
            etat_ui["etat_email"],
            etat_ui["cible_staging"],
            user_id=user_id,
            apres_envoi=lambda: actualiser(historique=True),
        )

    def ouvrir_creation() -> None:
        _dialogue_creer_lien(
            client_page,
            reservation_id=reservation_id,
            configs=etat_ui["configs"],
            solde_centimes=obtenir_solde_centimes(),
            email_client=obtenir_email_client(),
            etat_email=etat_ui["etat_email"],
            fuseau=fuseau,
            user_id=user_id,
            apres_creation=lambda: actualiser(historique=True),
            ouvrir_partage=ouvrir_partage,
        )

    def _demander_confirmation(
        *,
        titre: str,
        message: str,
        libelle_action: str,
        couleur: str,
        marque_confirmer: str,
        action: Callable[[], object],
        message_succes: str,
        maj_reglements: bool = False,
    ) -> None:
        with client_page.layout, ui.dialog().props("persistent") as dialogue, ui.card().classes(_CARTE_DIALOGUE):
            ui.label(titre).classes("text-base font-semibold")
            ui.label(message).classes("text-sm text-ardoise [overflow-wrap:anywhere]")
            erreur_lbl = ui.label("").classes("text-sm text-negative hidden [overflow-wrap:anywhere]")

            async def confirmer() -> None:
                erreur_lbl.classes(add="hidden")
                bouton.disable()
                try:
                    await run_io(action)
                except ErreurPaiement as erreur:
                    erreur_lbl.set_text(str(erreur))
                    erreur_lbl.classes(remove="hidden")
                    bouton.enable()
                    return
                with client_page:
                    dialogue.delete()
                    ui.notify(message_succes, type="positive")
                    await actualiser(reglements=maj_reglements, historique=not maj_reglements)

            with ui.row().classes("w-full justify-end gap-2 flex-wrap"):
                ui.button("Retour", on_click=dialogue.delete).props("flat")
                bouton = ui.button(libelle_action, on_click=confirmer).props(f"color={couleur}").mark(marque_confirmer)
        dialogue.open()

    @ui.refreshable
    def section() -> None:
        configs: list[ResumeConfigurationPublique] = etat_ui["configs"]
        liens: list[ResumeLienPaiement] = etat_ui["liens"]
        with (
            ui.column()
            .classes("w-full gap-3 px-4 py-4 border-t border-slate-200 bg-slate-50/50")
            .mark("bloc-paiements-en-ligne")
        ):
            with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                with ui.row().classes("items-center gap-2"):
                    ui.icon("credit_card", size="1.2rem").classes("text-primary")
                    ui.label("Paiements en ligne & liens").classes("text-sm font-semibold text-slate-900")
                if configs:
                    ui.button(
                        "Créer un lien de paiement",
                        icon="add_link",
                        on_click=ouvrir_creation,
                    ).props("outline dense color=primary").mark("btn-creer-lien-paiement")

            if not configs:
                with (
                    ui.row()
                    .classes("w-full items-center gap-2 text-sm text-ardoise flex-wrap")
                    .mark("message-aucun-psp")
                ):
                    ui.label("Aucun prestataire de paiement actif n’est configuré pour cet établissement.")
                    if est_admin:
                        ui.link("Configurer un prestataire", CHEMIN_PAIEMENTS).classes(
                            "text-primary font-medium no-underline hover:underline"
                        ).mark("lien-configurer-psp")

            if not liens:
                if configs:
                    ui.label("Aucun lien de paiement créé pour cette réservation.").classes("text-sm text-ardoise")
                return

            with ui.column().classes("w-full gap-3").mark("liste-liens-paiement"):
                for lien in liens:
                    _rendre_carte_lien(
                        lien,
                        est_admin=est_admin,
                        user_id=user_id,
                        fuseau=fuseau,
                        sur_partager=lambda item=lien: ouvrir_partage(item),
                        sur_annuler=lambda item=lien: _demander_confirmation(
                            titre="Annuler ce lien de paiement ?",
                            message=(
                                f"Le lien « {item.motif} » ({format_euros(item.montant_demande_centimes)}) "
                                "ne pourra plus être utilisé par le client."
                            ),
                            libelle_action="Annuler le lien",
                            couleur="negative",
                            marque_confirmer="btn-confirmer-annuler-lien",
                            action=partial(annuler_lien_paiement, item.id, user_id=user_id),
                            message_succes="Lien de paiement annulé.",
                        ),
                        sur_capturer=lambda item=lien: _dialogue_capturer_preautorisation(
                            client_page,
                            item,
                            user_id=user_id,
                            apres_capture=lambda: actualiser(reglements=True),
                        ),
                        sur_liberer=lambda item=lien: _demander_confirmation(
                            titre="Libérer cette caution ?",
                            message=(
                                f"L’empreinte bancaire de {format_euros(item.montant_demande_centimes)} "
                                "sera libérée sans débit."
                            ),
                            libelle_action="Libérer la caution",
                            couleur="warning",
                            marque_confirmer="btn-confirmer-liberer-lien",
                            action=partial(liberer_preautorisation, item.id, user_id=user_id),
                            message_succes="Caution libérée.",
                        ),
                        sur_rembourser=lambda item=lien: _dialogue_remboursement(
                            client_page,
                            item,
                            est_admin=est_admin,
                            user_id=user_id,
                            apres_action=lambda executee: actualiser(
                                reglements=executee,
                                historique=not executee,
                            ),
                        ),
                        sur_confirmation_email=lambda item=lien: ouvrir_confirmation_email(item),
                        sur_valider_demande=lambda dem: _dialogue_decision_remboursement(
                            client_page,
                            dem,
                            valider=True,
                            user_id=user_id,
                            apres_decision=lambda: actualiser(reglements=True),
                        ),
                        sur_refuser_demande=lambda dem: _dialogue_decision_remboursement(
                            client_page,
                            dem,
                            valider=False,
                            user_id=user_id,
                            apres_decision=lambda: actualiser(historique=True),
                        ),
                        sur_annuler_demande=lambda dem: _demander_confirmation(
                            titre="Annuler cette demande de remboursement ?",
                            message=f"La demande de {format_euros(dem.montant_centimes)} sera annulée.",
                            libelle_action="Annuler la demande",
                            couleur="negative",
                            marque_confirmer="btn-confirmer-annuler-remb",
                            action=partial(annuler_demande_remboursement, dem.id, user_id=user_id),
                            message_succes="Demande de remboursement annulée.",
                        ),
                    )

    section()

    async def rafraichir_externe() -> None:
        await actualiser(reglements=True)

    return rafraichir_externe


def _rendre_carte_lien(
    lien: ResumeLienPaiement,
    *,
    est_admin: bool,
    user_id: int | None,
    fuseau: ZoneInfo,
    sur_partager: Callable[[], Awaitable[None]],
    sur_annuler: Callable[[], None],
    sur_capturer: Callable[[], None],
    sur_liberer: Callable[[], None],
    sur_rembourser: Callable[[], None],
    sur_confirmation_email: Callable[[], Awaitable[None]],
    sur_valider_demande: Callable[[ResumeDemandeRemboursement], None],
    sur_refuser_demande: Callable[[ResumeDemandeRemboursement], None],
    sur_annuler_demande: Callable[[ResumeDemandeRemboursement], None],
) -> None:
    statut = StatutLienPaiement(str(lien.statut))
    type_op = TypeOperationPaiement(str(lien.type_operation))
    mode_env = ModeEnvironnementPaiement(str(lien.mode_environnement))
    libelle_statut, couleur_statut = _BADGES_STATUT_LIEN.get(statut, (statut.value, "ardoise"))
    libelle_type = "Caution" if type_op == TypeOperationPaiement.preautorisation else "Encaissement"

    with (
        ui.card()
        .props("flat bordered")
        .classes("w-full min-w-0 bg-white rounded-lg p-3 gap-2")
        .mark(f"carte-lien-paiement-{lien.id}")
    ):
        with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
            with ui.row().classes("items-center gap-2 flex-wrap min-w-0"):
                badge(libelle_type, "primary" if type_op == TypeOperationPaiement.preautorisation else "ardoise")
                with ui.element("span").mark(f"statut-lien-paiement-{lien.id}"):
                    badge(libelle_statut, couleur_statut)
                ui.label(lien.configuration_nom).classes("text-xs font-medium text-ardoise")
                if mode_env == ModeEnvironnementPaiement.test:
                    badge("Test", "warning")
            ui.label(format_euros(lien.montant_demande_centimes)).classes(
                "text-base font-semibold tabular-nums text-slate-900"
            )

        with ui.column().classes("w-full gap-0.5"):
            ui.label(lien.motif).classes("text-sm font-medium text-slate-800 [overflow-wrap:anywhere]")
            if lien.description_client:
                ui.label(lien.description_client).classes("text-xs text-ardoise [overflow-wrap:anywhere]")

        details: list[str] = [f"Créé le {_formater_dt(lien.cree_le, fuseau)}"]
        if lien.cree_par_nom:
            details.append(f"par {lien.cree_par_nom}")
        if statut == StatutLienPaiement.autorise and lien.psp_capture_expire_le:
            details.append(f"À capturer avant le {_formater_dt(lien.psp_capture_expire_le, fuseau)}")
        elif statut in _STATUTS_PAYABLES:
            details.append(f"Expire le {_formater_dt(lien.expire_le, fuseau)}")
        if lien.nb_envois > 0:
            details.append(f"Envoyé {lien.nb_envois}×")
        if lien.ouvert_le is not None:
            details.append(f"Ouvert le {_formater_dt(lien.ouvert_le, fuseau)}")
        ui.label(" · ".join(details)).classes("text-xs text-ardoise [overflow-wrap:anywhere]")

        if lien.montant_encaisse_centimes > 0 or lien.montant_rembourse_centimes > 0:
            resume_montants = [f"Encaissé : {format_euros(lien.montant_encaisse_centimes)}"]
            if lien.montant_rembourse_centimes > 0:
                resume_montants.append(f"Remboursé : {format_euros(lien.montant_rembourse_centimes)}")
            if statut in _STATUTS_REMBOURSABLES:
                resume_montants.append(f"Remboursable : {format_euros(lien.montant_remboursable_centimes)}")
            ui.label(" · ".join(resume_montants)).classes("text-xs font-medium text-slate-700 tabular-nums")

        if lien.derniere_erreur:
            with ui.row().classes(
                "w-full items-start gap-2 rounded bg-red-50 border border-red-200 px-2.5 py-1.5 text-red-900 text-xs"
            ):
                ui.icon("error_outline", size="1rem").classes("mt-0.5 shrink-0")
                ui.label(lien.derniere_erreur).classes("flex-1 [overflow-wrap:anywhere]")

        with ui.row().classes("w-full items-center gap-2 flex-wrap pt-1"):
            if statut in _STATUTS_PAYABLES:
                ui.button("Partager / Envoyer", icon="share", on_click=sur_partager).props(
                    "outline dense color=primary"
                ).mark(f"btn-partager-lien-{lien.id}")
                ui.button("Annuler", icon="cancel", on_click=sur_annuler).props(
                    "flat dense color=negative"
                ).mark(f"btn-annuler-lien-{lien.id}")
            elif statut == StatutLienPaiement.autorise:
                ui.button("Capturer", icon="payments", on_click=sur_capturer).props(
                    "dense color=primary"
                ).mark(f"btn-capturer-lien-{lien.id}")
                ui.button("Libérer la caution", icon="lock_open", on_click=sur_liberer).props(
                    "outline dense color=warning"
                ).mark(f"btn-liberer-lien-{lien.id}")
            elif statut in _STATUTS_CONFIRMES_EMAIL:
                if statut in _STATUTS_REMBOURSABLES and lien.montant_remboursable_centimes > 0:
                    libelle_remb = "Rembourser" if est_admin else "Proposer un remboursement"
                    ui.button(libelle_remb, icon="undo", on_click=sur_rembourser).props(
                        "outline dense color=warning"
                    ).mark(f"btn-rembourser-lien-{lien.id}")
                ui.button("Confirmation e-mail", icon="mark_email_read", on_click=sur_confirmation_email).props(
                    "flat dense"
                ).mark(f"btn-confirmation-email-lien-{lien.id}")

        if lien.demandes_remboursement:
            with ui.column().classes("w-full gap-1.5 pt-2 border-t border-slate-100"):
                ui.label("Remboursements").classes("text-xs font-semibold text-ardoise")
                for demande in lien.demandes_remboursement:
                    _rendre_ligne_demande(
                        demande,
                        est_admin=est_admin,
                        user_id=user_id,
                        fuseau=fuseau,
                        sur_valider=lambda d=demande: sur_valider_demande(d),
                        sur_refuser=lambda d=demande: sur_refuser_demande(d),
                        sur_annuler=lambda d=demande: sur_annuler_demande(d),
                    )


def _rendre_ligne_demande(
    demande: ResumeDemandeRemboursement,
    *,
    est_admin: bool,
    user_id: int | None,
    fuseau: ZoneInfo,
    sur_valider: Callable[[], None],
    sur_refuser: Callable[[], None],
    sur_annuler: Callable[[], None],
) -> None:
    statut = StatutDemandeRemboursement(str(demande.statut))
    source = SourceRemboursement(str(demande.source))
    libelle_statut, couleur_statut = _BADGES_STATUT_DEMANDE.get(statut, (statut.value, "ardoise"))
    libelle_source = "Externe" if source == SourceRemboursement.externe_psp else "Application"

    with (
        ui.column()
        .classes("w-full rounded bg-slate-50 border border-slate-200 px-2.5 py-2 gap-1")
        .mark(f"ligne-demande-remb-{demande.id}")
    ):
        with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
            with ui.row().classes("items-center gap-2 flex-wrap min-w-0"):
                ui.label(f"-{format_euros(demande.montant_centimes)}").classes(
                    "text-sm font-semibold tabular-nums text-slate-900"
                )
                badge(libelle_statut, couleur_statut)
                badge(libelle_source, "ardoise")
            ui.label(demande.motif).classes("text-xs text-slate-700 [overflow-wrap:anywhere]")

        meta = [f"Demandé le {_formater_dt(demande.propose_le, fuseau)}"]
        if demande.propose_par_nom:
            meta.append(f"par {demande.propose_par_nom}")
        if demande.valide_le is not None:
            meta.append(f"Traité le {_formater_dt(demande.valide_le, fuseau)}")
            if demande.valide_par_nom:
                meta.append(f"par {demande.valide_par_nom}")
        ui.label(" · ".join(meta)).classes("text-xs text-ardoise")
        if demande.commentaire_validation:
            ui.label(f"Commentaire : {demande.commentaire_validation}").classes(
                "text-xs text-slate-600 [overflow-wrap:anywhere]"
            )
        if demande.derniere_erreur:
            ui.label(demande.derniere_erreur).classes("text-xs text-negative [overflow-wrap:anywhere]")

        peut_valider = est_admin and statut in {
            StatutDemandeRemboursement.en_attente_validation,
            StatutDemandeRemboursement.echouee,
        }
        peut_refuser = est_admin and statut == StatutDemandeRemboursement.en_attente_validation
        peut_annuler = statut == StatutDemandeRemboursement.en_attente_validation and (
            est_admin or (user_id is not None and demande.propose_par_user_id == user_id)
        )
        if peut_valider or peut_refuser or peut_annuler:
            with ui.row().classes("w-full items-center gap-2 flex-wrap pt-0.5"):
                if peut_valider:
                    ui.button("Valider et rembourser", icon="check", on_click=sur_valider).props(
                        "dense color=positive"
                    ).mark(f"btn-valider-remb-{demande.id}")
                if peut_refuser:
                    ui.button("Refuser", icon="close", on_click=sur_refuser).props(
                        "outline dense color=negative"
                    ).mark(f"btn-refuser-remb-{demande.id}")
                if peut_annuler:
                    ui.button("Annuler", on_click=sur_annuler).props("flat dense color=ardoise").mark(
                        f"btn-annuler-remb-{demande.id}"
                    )


def _dialogue_creer_lien(
    client_page,
    *,
    reservation_id: int,
    configs: list[ResumeConfigurationPublique],
    solde_centimes: int,
    email_client: str,
    etat_email: EtatMessagerieHotel,
    fuseau: ZoneInfo,
    user_id: int | None,
    apres_creation: Callable[[], Awaitable[None]],
    ouvrir_partage: Callable[[ResumeLienPaiement], Awaitable[None]],
) -> None:
    defaut_cfg = next((c for c in configs if c.par_defaut), configs[0])
    options_psp = {
        str(c.id): (
            f"{c.nom} (Test)"
            if ModeEnvironnementPaiement(str(c.mode_environnement)) == ModeEnvironnementPaiement.test
            else f"{c.nom} (Prod)"
        )
        for c in configs
    }
    montant_initial = round(solde_centimes / 100, 2) if solde_centimes > 0 else None
    email_propre = (email_client or "").strip()
    peut_envoyer_direct = bool(etat_email.actif and email_propre)

    with client_page.layout, ui.dialog().props("persistent") as dialogue, ui.card().classes(_CARTE_DIALOGUE):
        ui.label("Créer un lien de paiement").classes("text-base font-semibold")

        sel_psp = (
            ui.select(options_psp, label="Prestataire de paiement", value=str(defaut_cfg.id))
            .props("outlined dense")
            .classes("w-full")
            .mark("creer-lien-psp")
        )
        sel_psp.set_visibility(len(configs) > 1)

        sel_type = (
            ui.select(
                {
                    TypeOperationPaiement.encaissement.value: "Encaissement immédiat",
                    TypeOperationPaiement.preautorisation.value: "Empreinte bancaire (caution)",
                },
                label="Type d’opération",
                value=TypeOperationPaiement.encaissement.value,
            )
            .props("outlined dense")
            .classes("w-full")
            .mark("creer-lien-type")
        )
        champ_montant = (
            ui.number("Montant (€)", value=montant_initial, min=0.01, step=0.01, format="%.2f")
            .props("outlined dense")
            .classes("w-full")
            .mark("creer-lien-montant")
        )
        champ_motif = (
            ui.input("Motif", value=_MOTIF_DEFAUT_ENCAISSEMENT)
            .props("outlined dense")
            .classes("w-full")
            .mark("creer-lien-motif")
        )
        champ_desc = (
            ui.textarea("Description client (optionnel)")
            .props("outlined dense rows=2")
            .classes("w-full")
            .mark("creer-lien-description")
        )
        sel_validite = (
            ui.select(_OPTIONS_VALIDITE, label="Validité du lien", value="72")
            .props("outlined dense")
            .classes("w-full")
            .mark("creer-lien-validite")
        )
        date_defaut = (datetime.now(fuseau) + timedelta(days=3)).date().isoformat()
        with ui.element("div").classes("w-full grid grid-cols-1 sm:grid-cols-2 gap-3") as bloc_date_perso:
            champ_date_exp = (
                ui.input("Date limite (AAAA-MM-JJ)", value=date_defaut)
                .props("outlined dense type=date")
                .classes("w-full")
                .mark("creer-lien-date-exp")
            )
            champ_heure_exp = (
                ui.input("Heure limite (HH:MM)", value="18:00")
                .props("outlined dense type=time")
                .classes("w-full")
                .mark("creer-lien-heure-exp")
            )
        bloc_date_perso.set_visibility(False)

        case_envoi_immediat = (
            ui.checkbox(
                f"Envoyer par e-mail immédiatement à {email_propre}",
                value=False,
            )
            .mark("creer-lien-envoyer-immediatement")
        )
        case_envoi_immediat.set_visibility(peut_envoyer_direct)

        erreur_lbl = ui.label("").classes("text-sm text-negative hidden [overflow-wrap:anywhere]")

        def maj_type(evenement) -> None:
            est_caution = evenement.value == TypeOperationPaiement.preautorisation.value
            actuel = (champ_motif.value or "").strip()
            if actuel in ("", _MOTIF_DEFAUT_ENCAISSEMENT, _MOTIF_DEFAUT_CAUTION):
                champ_motif.set_value(_MOTIF_DEFAUT_CAUTION if est_caution else _MOTIF_DEFAUT_ENCAISSEMENT)

        sel_type.on_value_change(maj_type)
        sel_validite.on_value_change(lambda e: bloc_date_perso.set_visibility(e.value == "personnalisee"))

        async def valider() -> None:
            erreur_lbl.classes(add="hidden")
            montant_c = _euros_en_centimes(champ_montant.value)
            if montant_c is None or montant_c <= 0:
                erreur_lbl.set_text("Renseignez un montant strictement positif.")
                erreur_lbl.classes(remove="hidden")
                return
            expire_le: datetime | None = None
            duree_heures = 72
            if sel_validite.value == "personnalisee":
                try:
                    expire_le = _calculer_expiration_personnalisee(
                        champ_date_exp.value,
                        champ_heure_exp.value,
                        fuseau,
                    )
                except ErreurPaiement as erreur:
                    erreur_lbl.set_text(str(erreur))
                    erreur_lbl.classes(remove="hidden")
                    return
            else:
                duree_heures = int(sel_validite.value or "72")

            config_id = int(sel_psp.value) if sel_psp.value else defaut_cfg.id
            bouton.disable()
            try:
                lien = await run_io(
                    partial(
                        creer_lien_paiement,
                        reservation_id,
                        montant_centimes=montant_c,
                        motif=champ_motif.value or "",
                        type_operation=str(sel_type.value or TypeOperationPaiement.encaissement.value),
                        configuration_paiement_id=config_id,
                        expire_le=expire_le,
                        duree_validite_heures=duree_heures,
                        description_client=champ_desc.value or None,
                        user_id=user_id,
                    )
                )
            except ErreurPaiement as erreur:
                erreur_lbl.set_text(str(erreur))
                erreur_lbl.classes(remove="hidden")
                bouton.enable()
                return

            with client_page:
                dialogue.delete()
                if peut_envoyer_direct and case_envoi_immediat.value:
                    try:
                        res = await run_io(
                            partial(
                                envoyer_lien_paiement_par_email,
                                lien.id,
                                email=email_propre,
                                user_id=user_id,
                            )
                        )
                    except (ErreurPaiement, ErreurEmailHotel) as erreur:
                        ui.notify(f"Lien créé, mais e-mail non envoyé : {erreur}", type="warning")
                        await apres_creation()
                        await ouvrir_partage(lien)
                        return
                    if res.resultat_envoi.redirige_staging:
                        cibles = ", ".join(res.resultat_envoi.destinataires_effectifs)
                        ui.notify(f"Lien créé et envoyé (redirigé vers {cibles} en test).", type="positive")
                    else:
                        ui.notify(f"Lien créé et envoyé par e-mail à {res.destinataire}.", type="positive")
                    await apres_creation()
                else:
                    ui.notify("Lien de paiement créé.", type="positive")
                    await apres_creation()
                    await ouvrir_partage(lien)

        with ui.row().classes("w-full justify-end gap-2 flex-wrap"):
            ui.button("Annuler", on_click=dialogue.delete).props("flat")
            bouton = ui.button("Créer le lien", icon="add_link", on_click=valider).mark("btn-valider-creer-lien")
    dialogue.open()


def _dialogue_partage_lien(
    client_page,
    lien: ResumeLienPaiement,
    qr_data_uri: str,
    qr_svg: str,
    contenu,
    etat_email: EtatMessagerieHotel,
    cible_staging: str | None,
    *,
    user_id: int | None,
    apres_envoi: Callable[[], Awaitable[None]],
) -> None:
    est_relance = lien.nb_envois > 0
    libelle_envoi = "Relancer par e-mail" if est_relance else "Envoyer par e-mail"

    with client_page.layout, ui.dialog().props("persistent") as dialogue, ui.card().classes(_CARTE_DIALOGUE_PARTAGE):
        ui.label("Partager le lien de paiement").classes("text-base font-semibold")
        ui.label(f"{lien.motif} · {format_euros(lien.montant_demande_centimes)}").classes("text-sm text-ardoise")

        with ui.row().classes("w-full items-center gap-2 no-wrap"):
            champ_url = (
                ui.input("Lien public", value=lien.url_publique)
                .props("readonly outlined dense")
                .classes("flex-1 font-mono text-xs")
                .mark("partage-url-lien")
            )

            async def copier_url() -> None:
                await ui.clipboard.write(champ_url.value or lien.url_publique)
                ui.notify("Lien copié dans le presse-papiers.", type="positive")

            ui.button("Copier le lien", icon="content_copy", on_click=copier_url).props("outline dense no-caps").mark(
                "btn-copier-url-lien"
            )

        with ui.row().classes("w-full items-center gap-4 flex-wrap bg-slate-50 border border-slate-200 rounded-lg p-3"):
            ui.element("img").props(f'src="{qr_data_uri}" alt="QR code de paiement"').classes(
                "w-36 h-36 rounded border border-slate-200 bg-white p-1 shrink-0"
            ).mark("qr-code-lien")
            with ui.column().classes("gap-2 flex-1 min-w-[12rem]"):
                ui.label("QR code pour scan au comptoir").classes("text-sm font-semibold")
                ui.label("Le client peut scanner ce code avec son téléphone pour ouvrir la page sécurisée.").classes(
                    "text-xs text-ardoise"
                )
                ui.button(
                    "Télécharger le QR (.svg)",
                    icon="download",
                    on_click=lambda: ui.download.content(
                        qr_svg.encode("utf-8"),
                        filename=f"qr-paiement-{lien.uuid[:8]}.svg",
                        media_type="image/svg+xml",
                    ),
                ).props("outline dense no-caps").mark("btn-telecharger-qr-svg")

        ui.separator()
        _bandeau_staging_email(cible_staging)
        if not etat_email.actif:
            ui.label(
                "Aucun compte e-mail actif : vous pouvez copier le lien, "
                "afficher le QR code ou télécharger le brouillon .eml."
            ).classes("text-xs text-ardoise")

        champ_dest = (
            ui.input("Destinataire", value=contenu.destinataire)
            .props("type=email outlined dense")
            .classes("w-full")
            .mark("partage-email-dest")
        )
        champ_cc = (
            ui.input("Copie (Cc, optionnel)")
            .props("outlined dense")
            .classes("w-full")
            .mark("partage-email-cc")
        )
        champ_sujet = (
            ui.input("Objet", value=contenu.sujet)
            .props("outlined dense")
            .classes("w-full")
            .mark("partage-email-sujet")
        )
        champ_message = (
            ui.textarea("Message", value=contenu.texte)
            .props("rows=6 outlined dense")
            .classes("w-full")
            .mark("partage-email-message")
        )
        erreur_lbl = ui.label("").classes("text-sm text-negative hidden [overflow-wrap:anywhere]")

        async def telecharger_eml() -> None:
            erreur_lbl.classes(add="hidden")
            try:
                nom_eml, brut_eml = await run_io(
                    partial(
                        preparer_brouillon_email_paiement,
                        lien.id,
                        email=champ_dest.value or "",
                        sujet=champ_sujet.value or "",
                        message=champ_message.value or "",
                        type_modele=contenu.type_modele,
                    )
                )
            except ErreurPaiement as erreur:
                erreur_lbl.set_text(str(erreur))
                erreur_lbl.classes(remove="hidden")
                return
            ui.download.content(brut_eml, filename=nom_eml, media_type="message/rfc822")
            ui.notify("Brouillon .eml téléchargé.", type="positive")

        async def envoyer_email() -> None:
            erreur_lbl.classes(add="hidden")
            bouton_envoi.disable()
            try:
                res = await run_io(
                    partial(
                        envoyer_lien_paiement_par_email,
                        lien.id,
                        email=champ_dest.value or "",
                        sujet=champ_sujet.value or "",
                        message=champ_message.value or "",
                        cc=_parser_cc(champ_cc.value),
                        type_modele=contenu.type_modele,
                        user_id=user_id,
                    )
                )
            except (ErreurPaiement, ErreurEmailHotel) as erreur:
                erreur_lbl.set_text(str(erreur))
                erreur_lbl.classes(remove="hidden")
                bouton_envoi.enable()
                return
            with client_page:
                dialogue.delete()
                if res.resultat_envoi.redirige_staging:
                    cibles = ", ".join(res.resultat_envoi.destinataires_effectifs)
                    ui.notify(f"E-mail envoyé (redirigé vers {cibles} en test).", type="positive")
                else:
                    action_txt = "Relance envoyée" if est_relance else "Lien envoyé"
                    ui.notify(f"{action_txt} par e-mail à {res.destinataire}.", type="positive")
                await apres_envoi()

        with ui.row().classes("w-full justify-end gap-2 flex-wrap"):
            ui.button("Fermer", on_click=dialogue.delete).props("flat")
            ui.button("Télécharger le brouillon (.eml)", icon="drafts", on_click=telecharger_eml).props(
                "outline no-caps"
            ).mark("btn-telecharger-eml-lien")
            if etat_email.actif:
                bouton_envoi = ui.button(libelle_envoi, icon="send", on_click=envoyer_email).props("no-caps").mark(
                    "btn-envoyer-email-lien"
                )
    dialogue.open()


def _dialogue_confirmation_email(
    client_page,
    lien: ResumeLienPaiement,
    contenu,
    etat_email: EtatMessagerieHotel,
    cible_staging: str | None,
    *,
    user_id: int | None,
    apres_envoi: Callable[[], Awaitable[None]],
) -> None:
    with client_page.layout, ui.dialog().props("persistent") as dialogue, ui.card().classes(_CARTE_DIALOGUE_PARTAGE):
        ui.label("Confirmation de paiement par e-mail").classes("text-base font-semibold")
        _bandeau_staging_email(cible_staging)
        champ_dest = (
            ui.input("Destinataire", value=contenu.destinataire)
            .props("type=email outlined dense")
            .classes("w-full")
            .mark("confirm-email-dest")
        )
        champ_cc = (
            ui.input("Copie (Cc, optionnel)")
            .props("outlined dense")
            .classes("w-full")
            .mark("confirm-email-cc")
        )
        champ_sujet = (
            ui.input("Objet", value=contenu.sujet)
            .props("outlined dense")
            .classes("w-full")
            .mark("confirm-email-sujet")
        )
        champ_message = (
            ui.textarea("Message", value=contenu.texte)
            .props("rows=6 outlined dense")
            .classes("w-full")
            .mark("confirm-email-message")
        )
        erreur_lbl = ui.label("").classes("text-sm text-negative hidden [overflow-wrap:anywhere]")

        async def telecharger_eml() -> None:
            erreur_lbl.classes(add="hidden")
            try:
                nom_eml, brut_eml = await run_io(
                    partial(
                        preparer_brouillon_email_paiement,
                        lien.id,
                        email=champ_dest.value or "",
                        sujet=champ_sujet.value or "",
                        message=champ_message.value or "",
                        type_modele=TypeModeleEmailPaiement.confirmation_paiement,
                    )
                )
            except ErreurPaiement as erreur:
                erreur_lbl.set_text(str(erreur))
                erreur_lbl.classes(remove="hidden")
                return
            ui.download.content(brut_eml, filename=nom_eml, media_type="message/rfc822")
            ui.notify("Brouillon .eml de confirmation téléchargé.", type="positive")

        async def envoyer() -> None:
            erreur_lbl.classes(add="hidden")
            bouton_envoi.disable()
            try:
                res = await run_io(
                    partial(
                        envoyer_confirmation_paiement_par_email,
                        lien.id,
                        email=champ_dest.value or "",
                        sujet=champ_sujet.value or "",
                        message=champ_message.value or "",
                        cc=_parser_cc(champ_cc.value),
                        user_id=user_id,
                    )
                )
            except (ErreurPaiement, ErreurEmailHotel) as erreur:
                erreur_lbl.set_text(str(erreur))
                erreur_lbl.classes(remove="hidden")
                bouton_envoi.enable()
                return
            with client_page:
                dialogue.delete()
                if res.resultat_envoi.redirige_staging:
                    cibles = ", ".join(res.resultat_envoi.destinataires_effectifs)
                    ui.notify(f"Confirmation envoyée (redirigée vers {cibles} en test).", type="positive")
                else:
                    ui.notify(f"Confirmation envoyée par e-mail à {res.destinataire}.", type="positive")
                await apres_envoi()

        with ui.row().classes("w-full justify-end gap-2 flex-wrap"):
            ui.button("Fermer", on_click=dialogue.delete).props("flat")
            ui.button("Télécharger le brouillon (.eml)", icon="drafts", on_click=telecharger_eml).props(
                "outline no-caps"
            ).mark("btn-telecharger-eml-confirmation")
            if etat_email.actif:
                bouton_envoi = ui.button("Envoyer la confirmation", icon="send", on_click=envoyer).props(
                    "no-caps"
                ).mark("btn-envoyer-confirmation-email")
    dialogue.open()


def _dialogue_capturer_preautorisation(
    client_page,
    lien: ResumeLienPaiement,
    *,
    user_id: int | None,
    apres_capture: Callable[[], Awaitable[None]],
) -> None:
    max_euros = round(lien.montant_demande_centimes / 100, 2)
    with client_page.layout, ui.dialog().props("persistent") as dialogue, ui.card().classes(_CARTE_DIALOGUE):
        ui.label("Capturer la caution").classes("text-base font-semibold")
        ui.label(
            f"Montant autorisé : {format_euros(lien.montant_demande_centimes)}. "
            "Vous pouvez capturer tout ou partie de la caution."
        ).classes("text-sm text-ardoise")
        champ_montant = (
            ui.number("Montant à capturer (€)", value=max_euros, min=0.01, max=max_euros, step=0.01, format="%.2f")
            .props("outlined dense")
            .classes("w-full")
            .mark("capture-montant-lien")
        )
        erreur_lbl = ui.label("").classes("text-sm text-negative hidden [overflow-wrap:anywhere]")

        async def confirmer() -> None:
            erreur_lbl.classes(add="hidden")
            montant_c = _euros_en_centimes(champ_montant.value)
            if montant_c is None or montant_c <= 0 or montant_c > lien.montant_demande_centimes:
                erreur_lbl.set_text(
                    f"Renseignez un montant compris entre 0,01 € et {format_euros(lien.montant_demande_centimes)}."
                )
                erreur_lbl.classes(remove="hidden")
                return
            bouton.disable()
            try:
                await run_io(
                    partial(
                        capturer_preautorisation,
                        lien.id,
                        montant_centimes=montant_c,
                        user_id=user_id,
                    )
                )
            except ErreurPaiement as erreur:
                erreur_lbl.set_text(str(erreur))
                erreur_lbl.classes(remove="hidden")
                bouton.enable()
                return
            with client_page:
                dialogue.delete()
                ui.notify("Caution capturée et règlement enregistré.", type="positive")
                await apres_capture()

        with ui.row().classes("w-full justify-end gap-2 flex-wrap"):
            ui.button("Annuler", on_click=dialogue.delete).props("flat")
            bouton = ui.button("Capturer", icon="payments", on_click=confirmer).mark("btn-confirmer-capture-lien")
    dialogue.open()


def _dialogue_remboursement(
    client_page,
    lien: ResumeLienPaiement,
    *,
    est_admin: bool,
    user_id: int | None,
    apres_action: Callable[[bool], Awaitable[None]],
) -> None:
    max_euros = round(lien.montant_remboursable_centimes / 100, 2)
    titre = "Rembourser le paiement" if est_admin else "Proposer un remboursement"
    libelle_bouton = "Rembourser" if est_admin else "Envoyer la demande"
    with client_page.layout, ui.dialog().props("persistent") as dialogue, ui.card().classes(_CARTE_DIALOGUE):
        ui.label(titre).classes("text-base font-semibold")
        ui.label(f"Disponible pour remboursement : {format_euros(lien.montant_remboursable_centimes)}").classes(
            "text-sm text-ardoise"
        )
        champ_montant = (
            ui.number("Montant à rembourser (€)", value=max_euros, min=0.01, max=max_euros, step=0.01, format="%.2f")
            .props("outlined dense")
            .classes("w-full")
            .mark("remb-montant")
        )
        champ_motif = (
            ui.textarea("Motif du remboursement (obligatoire)")
            .props("outlined dense rows=3")
            .classes("w-full")
            .mark("remb-motif")
        )
        erreur_lbl = ui.label("").classes("text-sm text-negative hidden [overflow-wrap:anywhere]")

        async def confirmer() -> None:
            erreur_lbl.classes(add="hidden")
            montant_c = _euros_en_centimes(champ_montant.value)
            if montant_c is None or montant_c <= 0 or montant_c > lien.montant_remboursable_centimes:
                erreur_lbl.set_text(
                    f"Renseignez un montant compris entre 0,01 € et {format_euros(lien.montant_remboursable_centimes)}."
                )
                erreur_lbl.classes(remove="hidden")
                return
            motif_propre = (champ_motif.value or "").strip()
            if not motif_propre:
                erreur_lbl.set_text("Le motif du remboursement est obligatoire.")
                erreur_lbl.classes(remove="hidden")
                return
            bouton.disable()
            try:
                demande = await run_io(
                    partial(
                        demander_remboursement,
                        lien.id,
                        montant_centimes=montant_c,
                        motif=motif_propre,
                        user_id=user_id,
                    )
                )
            except ErreurPaiement as erreur:
                erreur_lbl.set_text(str(erreur))
                erreur_lbl.classes(remove="hidden")
                bouton.enable()
                return
            with client_page:
                dialogue.delete()
                executee = StatutDemandeRemboursement(str(demande.statut)) == StatutDemandeRemboursement.executee
                if executee:
                    ui.notify("Remboursement exécuté et règlement enregistré.", type="positive")
                else:
                    ui.notify("Demande de remboursement soumise pour validation.", type="positive")
                await apres_action(executee)

        with ui.row().classes("w-full justify-end gap-2 flex-wrap"):
            ui.button("Annuler", on_click=dialogue.delete).props("flat")
            bouton = ui.button(libelle_bouton, on_click=confirmer).props("color=warning").mark(
                "btn-confirmer-demande-remb"
            )
    dialogue.open()


def _dialogue_decision_remboursement(
    client_page,
    demande: ResumeDemandeRemboursement,
    *,
    valider: bool,
    user_id: int | None,
    apres_decision: Callable[[], Awaitable[None]],
) -> None:
    titre = "Valider et rembourser ?" if valider else "Refuser la demande de remboursement ?"
    marque_comm = "commentaire-validation-remb" if valider else "commentaire-refus-remb"
    marque_btn = "btn-confirmer-valider-remb" if valider else "btn-confirmer-refus-remb"
    libelle_comm = "Commentaire (optionnel)" if valider else "Motif du refus (optionnel)"
    libelle_btn = "Valider et rembourser" if valider else "Refuser"
    couleur = "positive" if valider else "negative"

    with client_page.layout, ui.dialog().props("persistent") as dialogue, ui.card().classes(_CARTE_DIALOGUE):
        ui.label(titre).classes("text-base font-semibold")
        ui.label(f"Montant : {format_euros(demande.montant_centimes)} — Motif : {demande.motif}").classes(
            "text-sm text-ardoise [overflow-wrap:anywhere]"
        )
        champ_comm = (
            ui.textarea(libelle_comm)
            .props("outlined dense rows=2")
            .classes("w-full")
            .mark(marque_comm)
        )
        erreur_lbl = ui.label("").classes("text-sm text-negative hidden [overflow-wrap:anywhere]")

        async def confirmer() -> None:
            erreur_lbl.classes(add="hidden")
            bouton.disable()
            fonction = valider_demande_remboursement if valider else refuser_demande_remboursement
            try:
                await run_io(
                    partial(
                        fonction,
                        demande.id,
                        commentaire=(champ_comm.value or "").strip() or None,
                        user_id=user_id,
                    )
                )
            except ErreurPaiement as erreur:
                erreur_lbl.set_text(str(erreur))
                erreur_lbl.classes(remove="hidden")
                bouton.enable()
                return
            with client_page:
                dialogue.delete()
                ui.notify(
                    "Remboursement validé et exécuté." if valider else "Demande de remboursement refusée.",
                    type="positive",
                )
                await apres_decision()

        with ui.row().classes("w-full justify-end gap-2 flex-wrap"):
            ui.button("Annuler", on_click=dialogue.delete).props("flat")
            bouton = ui.button(libelle_btn, on_click=confirmer).props(f"color={couleur}").mark(marque_btn)
    dialogue.open()
