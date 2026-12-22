"""Page d'administration du compte e-mail métier par établissement (/parametres/email)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from fastapi.responses import HTMLResponse, RedirectResponse
from nicegui import app, ui

from ma_receptionniste.auth import CHEMIN_OAUTH_MICROSOFT_CALLBACK, current_user, hotel_courant_info, lire_session
from ma_receptionniste.chiffrement import est_staging
from ma_receptionniste.email_hotel import (
    PRESET_GMAIL,
    PRESETS_SMTP_AUTRES,
    PRESETS_SMTP_PAR_CODE,
    URL_GOOGLE_APP_PASSWORDS,
    URL_GOOGLE_SECURITE,
    AccesEmailAdminRefuse,
    CompteEmailIndisponible,
    ConfigurationEmailHotelInvalide,
    ConnexionEmailHotelImpossible,
    ErreurEmailHotel,
    ResumeCompteEmail,
    deconnecter_compte_email,
    definir_compte_email_actif,
    email_redirection_staging,
    envoyer_email_test,
    finaliser_oauth_microsoft,
    initier_oauth_microsoft,
    lire_compte_email_admin,
    microsoft_oauth_est_configure,
    modifier_options_compte_email,
    tester_et_enregistrer_compte_smtp,
)
from ma_receptionniste.models import FournisseurEmail, StatutCompteEmail
from ma_receptionniste.page_erreur import reponse_acces_refuse
from ma_receptionniste.pages.layout import CHEMIN_EMAIL, badge, page
from ma_receptionniste.tenant import contexte_hotel, run_io

_CARTE_DIALOGUE = "w-[32rem] max-w-[95vw] max-h-[90vh] overflow-y-auto p-4 sm:p-5 gap-4"

_STATUT_BADGES: dict[StatutCompteEmail, tuple[str, str]] = {
    StatutCompteEmail.actif: ("Connecté", "positive"),
    StatutCompteEmail.desactive: ("Désactivé", "warning"),
    StatutCompteEmail.erreur_auth: ("Reconnexion requise", "negative"),
}

_MESSAGES_OAUTH_STATUT: dict[str, tuple[str, str]] = {
    "microsoft_ok": ("Compte Outlook / Microsoft 365 connecté avec succès.", "positive"),
}

_MESSAGES_OAUTH_ERREUR: dict[str, tuple[str, str]] = {
    "annule": ("La connexion Microsoft a été annulée.", "warning"),
    "etat_invalide": ("La session de connexion Microsoft a expiré ou est invalide. Réessayez.", "warning"),
    "non_configure": ("La connexion Outlook / Microsoft 365 n’est pas configurée sur ce serveur.", "warning"),
    "echoue": ("Impossible de finaliser la connexion Microsoft. Veuillez réessayer.", "negative"),
}

_CODES_ERREUR_OAUTH_AUTORISES = frozenset(_MESSAGES_OAUTH_ERREUR)


def _fuseau_hotel() -> ZoneInfo:
    hotel = hotel_courant_info()
    try:
        return ZoneInfo(hotel.timezone if hotel is not None else "Europe/Paris")
    except Exception:
        return ZoneInfo("Europe/Paris")


def _formater_dt(dt: datetime | None, tz: ZoneInfo) -> str:
    if dt is None:
        return "—"
    return dt.astimezone(tz).strftime("%d/%m/%Y %H:%M")


def _libelle_fournisseur(compte: ResumeCompteEmail) -> str:
    if compte.fournisseur == FournisseurEmail.microsoft_oauth:
        return "Outlook / Microsoft 365 (OAuth 2.0)"
    if compte.preset_smtp == PRESET_GMAIL.code:
        return "Gmail / Google Workspace (Mot de passe d’application)"
    if compte.preset_smtp and compte.preset_smtp in PRESETS_SMTP_PAR_CODE:
        return f"SMTP · {PRESETS_SMTP_PAR_CODE[compte.preset_smtp].libelle}"
    return "Serveur SMTP"


def _redirection_email(params: dict[str, str]) -> RedirectResponse:
    cible = f"{CHEMIN_EMAIL}?{urlencode(params)}" if params else CHEMIN_EMAIL
    reponse = RedirectResponse(cible, status_code=303)
    reponse.headers["Cache-Control"] = "no-store"
    reponse.headers["Referrer-Policy"] = "no-referrer"
    return reponse


def callback_oauth_microsoft(code: str = "", state: str = "", error: str = ""):
    etat = lire_session()
    if etat is None:
        return RedirectResponse("/login", status_code=303)
    if etat.hotel_id is None:
        return RedirectResponse("/choisir-hotel", status_code=303)
    with contexte_hotel(etat.hotel_id):
        try:
            finaliser_oauth_microsoft(
                code=code or None,
                state=state or None,
                erreur=error or None,
            )
        except AccesEmailAdminRefuse as exc:
            reponse = reponse_acces_refuse(str(exc))
            reponse.headers["Cache-Control"] = "no-store"
            reponse.headers["Referrer-Policy"] = "no-referrer"
            return reponse
        except ConfigurationEmailHotelInvalide:
            return _redirection_email({"oauth_erreur": "non_configure"})
        except ConnexionEmailHotelImpossible as exc:
            code_err = exc.code if exc.code in _CODES_ERREUR_OAUTH_AUTORISES else "echoue"
            return _redirection_email({"oauth_erreur": code_err})
        except ErreurEmailHotel:
            return _redirection_email({"oauth_erreur": "echoue"})
    return _redirection_email({"oauth_statut": "microsoft_ok"})


def enregistrer_routes_email() -> None:
    """Enregistre la route de callback OAuth Microsoft de manière idempotente."""
    chemins = {getattr(route, "path", None) for route in app.routes}
    if CHEMIN_OAUTH_MICROSOFT_CALLBACK not in chemins:
        app.add_api_route(CHEMIN_OAUTH_MICROSOFT_CALLBACK, callback_oauth_microsoft, methods=["GET"])


enregistrer_routes_email()


def _charger_donnees_initiales() -> tuple[ResumeCompteEmail | None, ZoneInfo, str, str | None]:
    compte = lire_compte_email_admin()
    tz = _fuseau_hotel()
    user = current_user()
    email_admin = user.email if user is not None else ""
    try:
        cible_staging = email_redirection_staging()
    except CompteEmailIndisponible:
        cible_staging = None
    return compte, tz, email_admin, cible_staging


@ui.page(CHEMIN_EMAIL)
async def messagerie_admin(oauth_statut: str = "", oauth_erreur: str = "") -> HTMLResponse | None:
    try:
        compte_init, tz, email_admin, cible_staging = await run_io(_charger_donnees_initiales)  # type: ignore[misc]
    except AccesEmailAdminRefuse as erreur:
        return reponse_acces_refuse(str(erreur))

    ms_configure = microsoft_oauth_est_configure()
    etat_ui: dict[str, ResumeCompteEmail | None] = {"compte": compte_init}

    async def actualiser() -> None:
        try:
            nouveau = await run_io(lire_compte_email_admin)
        except AccesEmailAdminRefuse:
            ui.navigate.to("/login")
            return
        etat_ui["compte"] = nouveau
        vue_statut.refresh(nouveau)

    async def lancer_oauth_microsoft() -> None:
        try:
            url = await run_io(initier_oauth_microsoft)
        except (AccesEmailAdminRefuse, ErreurEmailHotel) as erreur:
            ui.notify(str(erreur), type="warning")
            return
        if url:
            ui.navigate.to(url)

    async def basculer_actif(compte: ResumeCompteEmail) -> None:
        cible = compte.statut != StatutCompteEmail.actif
        try:
            await run_io(definir_compte_email_actif, cible)
        except AccesEmailAdminRefuse as erreur:
            ui.notify(str(erreur), type="negative")
            return
        except ErreurEmailHotel as erreur:
            ui.notify(str(erreur), type="warning")
            return
        ui.notify(
            "Compte e-mail réactivé." if cible else "Compte e-mail désactivé temporairement.",
            type="positive",
        )
        await actualiser()

    def ouvrir_reconnexion(compte: ResumeCompteEmail) -> None:
        if compte.fournisseur == FournisseurEmail.microsoft_oauth:
            ui.timer(0, lancer_oauth_microsoft, once=True)
        elif compte.preset_smtp == PRESET_GMAIL.code:
            _dialogue_gmail(compte, actualiser)
        else:
            _dialogue_smtp_autre(compte, actualiser)

    @ui.refreshable
    def vue_statut(compte: ResumeCompteEmail | None) -> None:
        with (
            ui.card()
            .props("flat bordered")
            .classes("w-full max-w-full min-w-0 rounded-lg px-3 sm:px-4 py-3 sm:py-4 gap-3")
            .mark("carte-statut-email")
        ):
            with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                ui.label("Compte d’envoi de l’établissement").classes("text-base font-semibold")
                if compte is None:
                    badge("Non configuré", "ardoise")
                else:
                    libelle_badge, couleur_badge = _STATUT_BADGES.get(compte.statut, ("Inconnu", "ardoise"))
                    badge(libelle_badge, couleur_badge)

            if compte is None:
                ui.label(
                    "Aucun compte e-mail n’est encore connecté pour cet établissement. "
                    "Choisissez une méthode ci-dessous pour activer l’envoi direct des courriers "
                    "pour toute l’équipe."
                ).classes("text-sm text-ardoise")
                return

            with ui.element("div").classes("w-full grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3 text-sm"):
                _champ_resume("Fournisseur", _libelle_fournisseur(compte))
                _champ_resume("Adresse e-mail", compte.adresse_email)
                _champ_resume("Nom d’expéditeur", compte.nom_expediteur or "—")
                _champ_resume("Adresse de réponse (Reply-To)", compte.adresse_reponse or "—")
                if compte.fournisseur == FournisseurEmail.smtp:
                    securite_txt = "SSL/TLS" if compte.smtp_security == "ssl" else "STARTTLS"
                    _champ_resume("Serveur SMTP", f"{compte.smtp_host}:{compte.smtp_port} ({securite_txt})")
                    if compte.imap_host and compte.imap_port:
                        sec_imap = "SSL/TLS" if compte.imap_security == "ssl" else "STARTTLS"
                        libelle_lecture = f"IMAP · {compte.imap_host}:{compte.imap_port} ({sec_imap})"
                    else:
                        libelle_lecture = "Non configurée (envoi seul)"
                else:
                    libelle_lecture = (
                        "Microsoft Graph (Mail.Read)"
                        if compte.lecture_disponible
                        else "Non autorisée (reconnectez le compte Microsoft)"
                    )
                _champ_resume("Lecture des échanges", libelle_lecture)
                _champ_resume(
                    "Connecté le",
                    _formater_dt(compte.connecte_le, tz)
                    + (f" par {compte.connecte_par_nom}" if compte.connecte_par_nom else ""),
                )
                _champ_resume("Dernier test réussi", _formater_dt(compte.dernier_test_le, tz))
                _champ_resume("Dernier envoi", _formater_dt(compte.dernier_envoi_le, tz))

            if (
                compte.fournisseur == FournisseurEmail.microsoft_oauth
                and compte.statut == StatutCompteEmail.actif
                and compte.raison_lecture_indisponible == "scope_lecture_manquant"
            ):
                with (
                    ui.row()
                    .classes(
                        "w-full items-start gap-2 rounded-lg bg-amber-50 border border-amber-200 "
                        "px-3 py-2 text-amber-900 text-sm"
                    )
                    .mark("alerte-scope-lecture-email")
                ):
                    ui.icon("info_outline", size="1.1rem").classes("mt-0.5 shrink-0")
                    ui.label(
                        "Reconnectez ce compte Microsoft pour autoriser la lecture des échanges (Mail.Read) "
                        "dans les fiches de réservation."
                    ).classes("flex-1 [overflow-wrap:anywhere]")

            if compte.derniere_erreur:
                with (
                    ui.row()
                    .classes(
                        "w-full items-start gap-2 rounded-lg bg-red-50 border border-red-200 "
                        "px-3 py-2 text-red-900 text-sm"
                    )
                    .mark("alerte-erreur-email")
                ):
                    ui.icon("error_outline", size="1.1rem").classes("mt-0.5 shrink-0")
                    ui.label(compte.derniere_erreur).classes("flex-1 [overflow-wrap:anywhere]")

            with ui.row().classes("w-full items-center gap-2 flex-wrap pt-1"):
                bouton_test = ui.button(
                    "Envoyer un e-mail de test",
                    icon="send",
                    on_click=lambda: _dialogue_test_email(email_admin, actualiser),
                ).mark("btn-tester-email")
                if compte.statut != StatutCompteEmail.actif:
                    bouton_test.disable()
                ui.button(
                    "Options d’expéditeur",
                    icon="edit",
                    on_click=lambda c=compte: _dialogue_options_email(c, actualiser),
                ).props("outline").mark("btn-options-email")
                if compte.statut != StatutCompteEmail.erreur_auth:
                    libelle_bascule = "Désactiver" if compte.statut == StatutCompteEmail.actif else "Réactiver"
                    ui.button(
                        libelle_bascule,
                        icon="pause_circle" if compte.statut == StatutCompteEmail.actif else "play_circle",
                        on_click=lambda c=compte: basculer_actif(c),
                    ).props("flat").mark("btn-basculer-email")
                ui.button(
                    "Reconnecter" if compte.statut == StatutCompteEmail.erreur_auth else "Modifier",
                    icon="refresh" if compte.statut == StatutCompteEmail.erreur_auth else "settings",
                    on_click=lambda c=compte: ouvrir_reconnexion(c),
                ).props("flat").mark("btn-modifier-email")
                ui.button(
                    "Déconnecter",
                    icon="link_off",
                    on_click=lambda c=compte: _dialogue_deconnecter(c, actualiser),
                ).props("flat color=negative").mark("btn-deconnecter-email")

    with page(CHEMIN_EMAIL, "Compte e-mail", responsive=True):
        if oauth_statut in _MESSAGES_OAUTH_STATUT:
            msg, ton = _MESSAGES_OAUTH_STATUT[oauth_statut]
            ui.notify(msg, type=ton)
        elif oauth_erreur in _MESSAGES_OAUTH_ERREUR:
            msg, ton = _MESSAGES_OAUTH_ERREUR[oauth_erreur]
            ui.notify(msg, type=ton)

        with ui.column().classes("w-full gap-4 min-w-0"):
            if est_staging():
                texte_cible = (
                    f"tous les e-mails sortants sont redirigés vers l’administrateur ({cible_staging})."
                    if cible_staging
                    else "les e-mails sortants sont redirigés vers un administrateur actif."
                )
                with (
                    ui.row()
                    .classes(
                        "w-full items-start gap-2 rounded-lg bg-amber-50 border border-amber-200 "
                        "px-3 py-2 text-amber-900 text-sm"
                    )
                    .mark("bandeau-staging-email")
                ):
                    ui.icon("science", size="1.15rem").classes("mt-0.5 shrink-0")
                    ui.label(f"Environnement de test : {texte_cible}").classes("flex-1 [overflow-wrap:anywhere]")

            vue_statut(compte_init)

            ui.label("Connecter ou changer de compte").classes("text-base font-semibold pt-1")
            with ui.element("div").classes("w-full grid grid-cols-1 lg:grid-cols-3 gap-4 items-stretch"):
                # Carte 1 : Outlook / Microsoft 365
                with (
                    ui.card()
                    .props("flat bordered")
                    .classes("w-full min-w-0 rounded-lg p-4 gap-3 flex flex-col justify-between")
                    .mark("carte-connexion-microsoft")
                ):
                    with ui.column().classes("w-full gap-2"):
                        with ui.row().classes("items-center justify-between gap-2 w-full flex-wrap"):
                            with ui.row().classes("items-center gap-2"):
                                ui.icon("mark_email_read", size="1.4rem").classes("text-primary")
                                ui.label("Outlook / Microsoft 365").classes("text-sm font-semibold")
                            badge("OAuth 2.0", "primary")
                        ui.label(
                            "Connexion sécurisée en un clic pour Outlook.com, Hotmail et Microsoft 365. "
                            "Les messages envoyés apparaissent automatiquement dans votre dossier Éléments envoyés."
                        ).classes("text-sm text-ardoise")
                        if not ms_configure:
                            ui.label(
                                "Non configuré sur ce serveur (définissez MICROSOFT_OAUTH_CLIENT_ID et "
                                "MICROSOFT_OAUTH_CLIENT_SECRET)."
                            ).classes("text-xs text-warning")
                    btn_ms = (
                        ui.button(
                            "Se connecter avec Microsoft",
                            icon="login",
                            on_click=lancer_oauth_microsoft,
                        )
                        .classes("w-full")
                        .mark("btn-connecter-microsoft")
                    )
                    if not ms_configure:
                        btn_ms.disable()

                # Carte 2 : Gmail / Google Workspace (Voie Rapide + assistant visuel 3 étapes)
                with (
                    ui.card()
                    .props("flat bordered")
                    .classes("w-full min-w-0 rounded-lg p-4 gap-3 flex flex-col justify-between")
                    .mark("carte-connexion-gmail")
                ):
                    with ui.column().classes("w-full gap-2.5"):
                        with ui.row().classes("items-center justify-between gap-2 w-full flex-wrap"):
                            with ui.row().classes("items-center gap-2"):
                                ui.icon("mail", size="1.4rem").classes("text-primary")
                                ui.label("Gmail / Google Workspace").classes("text-sm font-semibold")
                            badge("Guide rapide", "positive")
                        ui.label(
                            "Connexion gratuite sans validation externe grâce à un mot de passe "
                            "d’application Google à 16 caractères."
                        ).classes("text-sm text-ardoise")
                        with ui.column().classes("w-full gap-2 text-xs text-slate-700").mark("assistant-gmail"):
                            _etape_visuelle(
                                1,
                                "Activez la validation en deux étapes sur votre compte Google.",
                                "Ouvrir la sécurité Google",
                                URL_GOOGLE_SECURITE,
                                "lien-google-securite",
                            )
                            _etape_visuelle(
                                2,
                                "Créez un mot de passe d’application (ex. « Ma Réceptionniste »).",
                                "Générer un mot de passe d’application",
                                URL_GOOGLE_APP_PASSWORDS,
                                "lien-google-app-passwords",
                            )
                            _etape_visuelle(
                                3,
                                "Renseignez votre adresse Gmail et ce code à 16 caractères ci-dessous.",
                            )
                    ui.button(
                        "Configurer Gmail",
                        icon="settings",
                        on_click=lambda: _dialogue_gmail(
                            etat_ui["compte"]
                            if etat_ui["compte"] is not None and etat_ui["compte"].preset_smtp == PRESET_GMAIL.code
                            else None,
                            actualiser,
                        ),
                    ).classes("w-full").mark("btn-configurer-gmail")

                # Carte 3 : Autre fournisseur (SMTP)
                with (
                    ui.card()
                    .props("flat bordered")
                    .classes("w-full min-w-0 rounded-lg p-4 gap-3 flex flex-col justify-between")
                    .mark("carte-connexion-smtp")
                ):
                    with ui.column().classes("w-full gap-2"):
                        with ui.row().classes("items-center justify-between gap-2 w-full flex-wrap"):
                            with ui.row().classes("items-center gap-2"):
                                ui.icon("dns", size="1.4rem").classes("text-primary")
                                ui.label("Autre fournisseur (SMTP)").classes("text-sm font-semibold")
                            badge("Universel", "ardoise")
                        ui.label(
                            "Préréglages prêts à l’emploi pour OVHcloud, Infomaniak, IONOS, Gandi, "
                            "Orange, Free, SFR, Brevo ou tout autre serveur SMTP sécurisé (SSL/TLS ou STARTTLS)."
                        ).classes("text-sm text-ardoise")
                        ui.label("Un test de connexion est effectué automatiquement avant toute sauvegarde.").classes(
                            "text-xs text-ardoise"
                        )
                    ui.button(
                        "Configurer en SMTP",
                        icon="settings",
                        on_click=lambda: _dialogue_smtp_autre(
                            etat_ui["compte"]
                            if etat_ui["compte"] is not None
                            and etat_ui["compte"].fournisseur == FournisseurEmail.smtp
                            and etat_ui["compte"].preset_smtp != PRESET_GMAIL.code
                            else None,
                            actualiser,
                        ),
                    ).props("outline").classes("w-full").mark("btn-configurer-smtp")


def _champ_resume(titre: str, valeur: str) -> None:
    with ui.column().classes("gap-0 min-w-0"):
        ui.label(titre).classes("text-xs text-ardoise")
        ui.label(valeur).classes("font-medium [overflow-wrap:anywhere]")


def _etape_visuelle(
    numero: int,
    texte: str,
    libelle_lien: str | None = None,
    url_lien: str | None = None,
    marque_lien: str | None = None,
) -> None:
    with ui.row().classes("w-full items-start gap-2 no-wrap"):
        ui.label(str(numero)).classes(
            "w-5 h-5 rounded-full bg-primary-soft text-primary font-semibold text-xs "
            "flex items-center justify-center shrink-0 mt-0.5"
        )
        with ui.column().classes("gap-0.5 flex-1 min-w-0"):
            ui.label(texte).classes("leading-snug [overflow-wrap:anywhere]")
            if libelle_lien and url_lien:
                lien = ui.link(libelle_lien, url_lien, new_tab=True).classes(
                    "text-primary font-medium no-underline hover:underline [overflow-wrap:anywhere]"
                )
                if marque_lien:
                    lien.mark(marque_lien)


def _dialogue_gmail(
    existant: ResumeCompteEmail | None,
    apres: Callable[[], Awaitable[None]],
) -> None:
    with ui.dialog().props("persistent") as dialogue, ui.card().classes(_CARTE_DIALOGUE):
        ui.label("Configurer Gmail / Google Workspace").classes("text-base font-semibold")
        ui.label(PRESET_GMAIL.aide).classes("text-sm text-ardoise")
        with ui.row().classes("gap-3 text-xs flex-wrap"):
            ui.link("1. Sécurité Google", URL_GOOGLE_SECURITE, new_tab=True).classes(
                "text-primary font-medium no-underline hover:underline"
            )
            ui.link("2. Mots de passe d’application", URL_GOOGLE_APP_PASSWORDS, new_tab=True).classes(
                "text-primary font-medium no-underline hover:underline"
            )
        adresse = (
            ui.input("Adresse Gmail", value=existant.adresse_email if existant else "")
            .props("type=email outlined dense")
            .classes("w-full")
            .mark("gmail-adresse")
        )
        libelle_mdp = (
            "Nouveau mot de passe d’application (laisser vide pour conserver)"
            if existant and existant.smtp_password_configure
            else "Mot de passe d’application Google (16 caractères)"
        )
        mdp = (
            ui.input(libelle_mdp, password=True, password_toggle_button=True)
            .props("outlined dense autocomplete=new-password")
            .classes("w-full")
            .mark("gmail-mot-de-passe")
        )
        nom_exp = (
            ui.input("Nom d’expéditeur affiché (optionnel)", value=existant.nom_expediteur or "" if existant else "")
            .props("outlined dense")
            .classes("w-full")
            .mark("gmail-nom-expediteur")
        )
        reply_to = (
            ui.input(
                "Adresse de réponse Reply-To (optionnel)", value=existant.adresse_reponse or "" if existant else ""
            )
            .props("type=email outlined dense")
            .classes("w-full")
            .mark("gmail-reply-to")
        )
        activer_imap = (
            ui.checkbox(
                "Activer la lecture des échanges (IMAP)",
                value=bool(existant.imap_host) if existant else True,
            )
            .mark("gmail-activer-imap")
        )
        message_erreur = ui.label("").classes("text-sm text-negative hidden [overflow-wrap:anywhere]")

        async def valider() -> None:
            message_erreur.classes(add="hidden")
            bouton.disable()
            try:
                await run_io(
                    tester_et_enregistrer_compte_smtp,
                    adresse_email=adresse.value or "",
                    mot_de_passe=mdp.value or None,
                    preset_smtp=PRESET_GMAIL.code,
                    nom_expediteur=nom_exp.value,
                    adresse_reponse=reply_to.value,
                    activer_imap=bool(activer_imap.value),
                    tester_imap=bool(activer_imap.value),
                )
            except (AccesEmailAdminRefuse, ErreurEmailHotel) as erreur:
                message_erreur.set_text(str(erreur))
                message_erreur.classes(remove="hidden")
                bouton.enable()
                return
            dialogue.delete()
            ui.notify("Compte Gmail vérifié et connecté.", type="positive")
            await apres()

        with ui.row().classes("w-full justify-end gap-2 flex-wrap"):
            ui.button("Annuler", on_click=dialogue.delete).props("flat")
            bouton = ui.button("Tester et connecter", on_click=valider).mark("btn-valider-gmail")
    dialogue.open()


def _dialogue_smtp_autre(
    existant: ResumeCompteEmail | None,
    apres: Callable[[], Awaitable[None]],
) -> None:
    preset_initial = (
        existant.preset_smtp
        if existant and existant.preset_smtp in PRESETS_SMTP_PAR_CODE and existant.preset_smtp != PRESET_GMAIL.code
        else "ovh"
    )
    info_initiale = PRESETS_SMTP_PAR_CODE[preset_initial]
    options_presets = {preset.code: preset.libelle for preset in PRESETS_SMTP_AUTRES}

    with ui.dialog().props("persistent") as dialogue, ui.card().classes(_CARTE_DIALOGUE):
        ui.label("Configurer un compte SMTP").classes("text-base font-semibold")
        selecteur_preset = (
            ui.select(options_presets, label="Fournisseur", value=preset_initial)
            .props("outlined dense")
            .classes("w-full")
            .mark("smtp-preset")
        )
        aide = ui.label(info_initiale.aide).classes("text-xs text-ardoise")
        adresse = (
            ui.input("Adresse e-mail", value=existant.adresse_email if existant else "")
            .props("type=email outlined dense")
            .classes("w-full")
            .mark("smtp-adresse")
        )
        with ui.element("div").classes("w-full grid grid-cols-1 sm:grid-cols-3 gap-3"):
            host = (
                ui.input(
                    "Serveur SMTP",
                    value=existant.smtp_host or info_initiale.host if existant else info_initiale.host,
                )
                .props("outlined dense")
                .classes("w-full sm:col-span-2")
                .mark("smtp-host")
            )
            port = (
                ui.number(
                    "Port",
                    value=existant.smtp_port or info_initiale.port if existant else info_initiale.port,
                    min=1,
                    max=65535,
                    precision=0,
                    step=1,
                )
                .props("outlined dense")
                .classes("w-full")
                .mark("smtp-port")
            )
        securite = (
            ui.select(
                {"ssl": "SSL/TLS (recommandé, port 465)", "starttls": "STARTTLS (port 587)"},
                label="Chiffrement",
                value=existant.smtp_security or info_initiale.security if existant else info_initiale.security,
            )
            .props("outlined dense")
            .classes("w-full")
            .mark("smtp-security")
        )
        identifiant = (
            ui.input(
                "Identifiant SMTP (par défaut : l’adresse e-mail)",
                value=existant.smtp_user or "" if existant else "",
            )
            .props("outlined dense")
            .classes("w-full")
            .mark("smtp-user")
        )
        libelle_mdp = (
            "Nouveau mot de passe (laisser vide pour conserver)"
            if existant and existant.smtp_password_configure
            else "Mot de passe SMTP"
        )
        mdp = (
            ui.input(libelle_mdp, password=True, password_toggle_button=True)
            .props("outlined dense autocomplete=new-password")
            .classes("w-full")
            .mark("smtp-mot-de-passe")
        )
        nom_exp = (
            ui.input("Nom d’expéditeur affiché (optionnel)", value=existant.nom_expediteur or "" if existant else "")
            .props("outlined dense")
            .classes("w-full")
            .mark("smtp-nom-expediteur")
        )
        reply_to = (
            ui.input(
                "Adresse de réponse Reply-To (optionnel)", value=existant.adresse_reponse or "" if existant else ""
            )
            .props("type=email outlined dense")
            .classes("w-full")
            .mark("smtp-reply-to")
        )
        ui.separator()
        imap_active_init = bool(existant.imap_host) if existant else bool(info_initiale.imap_host)
        activer_imap = (
            ui.checkbox("Activer la lecture des échanges (IMAP)", value=imap_active_init)
            .mark("smtp-activer-imap")
        )
        with ui.column().classes("w-full gap-2") as section_imap:
            with ui.element("div").classes("w-full grid grid-cols-1 sm:grid-cols-3 gap-3"):
                imap_host = (
                    ui.input(
                        "Serveur IMAP",
                        value=existant.imap_host or info_initiale.imap_host if existant else info_initiale.imap_host,
                    )
                    .props("outlined dense")
                    .classes("w-full sm:col-span-2")
                    .mark("imap-host")
                )
                imap_port = (
                    ui.number(
                        "Port IMAP",
                        value=existant.imap_port or info_initiale.imap_port if existant else info_initiale.imap_port,
                        min=1,
                        max=65535,
                        precision=0,
                        step=1,
                    )
                    .props("outlined dense")
                    .classes("w-full")
                    .mark("imap-port")
                )
            imap_securite = (
                ui.select(
                    {"ssl": "SSL/TLS (recommandé, port 993)", "starttls": "STARTTLS (port 143)"},
                    label="Chiffrement IMAP",
                    value=(
                        existant.imap_security or info_initiale.imap_security
                        if existant
                        else info_initiale.imap_security
                    ),
                )
                .props("outlined dense")
                .classes("w-full")
                .mark("imap-security")
            )
            imap_user = (
                ui.input(
                    "Identifiant IMAP (optionnel — par défaut : identifiant SMTP)",
                    value=existant.imap_user or "" if existant else "",
                )
                .props("outlined dense")
                .classes("w-full")
                .mark("imap-user")
            )
            libelle_imap_mdp = (
                "Nouveau mot de passe IMAP (optionnel — laisser vide pour conserver)"
                if existant and existant.imap_password_configure
                else "Mot de passe IMAP (optionnel — par défaut : mot de passe SMTP)"
            )
            imap_mdp = (
                ui.input(libelle_imap_mdp, password=True, password_toggle_button=True)
                .props("outlined dense autocomplete=new-password")
                .classes("w-full")
                .mark("imap-mot-de-passe")
            )
        section_imap.set_visibility(imap_active_init)
        activer_imap.on_value_change(lambda e: section_imap.set_visibility(bool(e.value)))

        message_erreur = ui.label("").classes("text-sm text-negative hidden [overflow-wrap:anywhere]")

        def appliquer_preset(e) -> None:
            code = str(e.value or "autre")
            preset = PRESETS_SMTP_PAR_CODE.get(code)
            if preset is None:
                return
            aide.set_text(preset.aide)
            if preset.host:
                host.set_value(preset.host)
            else:
                host.set_value("")
            port.set_value(preset.port)
            securite.set_value(preset.security)
            if preset.imap_host:
                activer_imap.set_value(True)
                imap_host.set_value(preset.imap_host)
                imap_port.set_value(preset.imap_port)
                imap_securite.set_value(preset.imap_security)
                section_imap.set_visibility(True)
            else:
                activer_imap.set_value(False)
                imap_host.set_value("")
                imap_port.set_value(preset.imap_port)
                imap_securite.set_value(preset.imap_security)
                section_imap.set_visibility(False)

        selecteur_preset.on_value_change(appliquer_preset)

        async def valider() -> None:
            message_erreur.classes(add="hidden")
            bouton.disable()
            try:
                port_val = int(port.value) if port.value is not None else None
            except (TypeError, ValueError):
                port_val = None
            try:
                imap_port_val = int(imap_port.value) if imap_port.value is not None else None
            except (TypeError, ValueError):
                imap_port_val = None
            imap_actif = bool(activer_imap.value)
            try:
                await run_io(
                    tester_et_enregistrer_compte_smtp,
                    adresse_email=adresse.value or "",
                    mot_de_passe=mdp.value or None,
                    host=host.value,
                    port=port_val,
                    security=securite.value,
                    smtp_user=identifiant.value,
                    preset_smtp=str(selecteur_preset.value or "autre"),
                    nom_expediteur=nom_exp.value,
                    adresse_reponse=reply_to.value,
                    activer_imap=imap_actif,
                    imap_host=imap_host.value if imap_actif else None,
                    imap_port=imap_port_val if imap_actif else None,
                    imap_security=imap_securite.value if imap_actif else None,
                    imap_user=imap_user.value if imap_actif else None,
                    imap_mot_de_passe=imap_mdp.value or None if imap_actif else None,
                    tester_imap=imap_actif,
                )
            except (AccesEmailAdminRefuse, ErreurEmailHotel) as erreur:
                message_erreur.set_text(str(erreur))
                message_erreur.classes(remove="hidden")
                bouton.enable()
                return
            dialogue.delete()
            ui.notify("Compte SMTP vérifié et connecté.", type="positive")
            await apres()

        with ui.row().classes("w-full justify-end gap-2 flex-wrap"):
            ui.button("Annuler", on_click=dialogue.delete).props("flat")
            bouton = ui.button("Tester et connecter", on_click=valider).mark("btn-valider-smtp")
    dialogue.open()


def _dialogue_options_email(
    compte: ResumeCompteEmail,
    apres: Callable[[], Awaitable[None]],
) -> None:
    with ui.dialog().props("persistent") as dialogue, ui.card().classes(_CARTE_DIALOGUE):
        ui.label("Options d’expéditeur").classes("text-base font-semibold")
        nom_exp = (
            ui.input("Nom d’expéditeur affiché", value=compte.nom_expediteur or "")
            .props("outlined dense")
            .classes("w-full")
            .mark("options-nom-expediteur")
        )
        reply_to = (
            ui.input("Adresse de réponse (Reply-To)", value=compte.adresse_reponse or "")
            .props("type=email outlined dense")
            .classes("w-full")
            .mark("options-reply-to")
        )
        message_erreur = ui.label("").classes("text-sm text-negative hidden [overflow-wrap:anywhere]")

        async def enregistrer() -> None:
            message_erreur.classes(add="hidden")
            try:
                await run_io(
                    modifier_options_compte_email,
                    nom_expediteur=nom_exp.value,
                    adresse_reponse=reply_to.value,
                )
            except (AccesEmailAdminRefuse, ErreurEmailHotel) as erreur:
                message_erreur.set_text(str(erreur))
                message_erreur.classes(remove="hidden")
                return
            dialogue.delete()
            ui.notify("Options d’expéditeur enregistrées.", type="positive")
            await apres()

        with ui.row().classes("w-full justify-end gap-2 flex-wrap"):
            ui.button("Annuler", on_click=dialogue.delete).props("flat")
            ui.button("Enregistrer", on_click=enregistrer).mark("btn-valider-options-email")
    dialogue.open()


def _dialogue_test_email(
    email_defaut: str,
    apres: Callable[[], Awaitable[None]],
) -> None:
    with ui.dialog().props("persistent") as dialogue, ui.card().classes(_CARTE_DIALOGUE):
        ui.label("Envoyer un e-mail de test").classes("text-base font-semibold")
        dest = (
            ui.input("Destinataire", value=email_defaut)
            .props("type=email outlined dense")
            .classes("w-full")
            .mark("test-email-destinataire")
        )
        message_erreur = ui.label("").classes("text-sm text-negative hidden [overflow-wrap:anywhere]")

        async def envoyer() -> None:
            message_erreur.classes(add="hidden")
            bouton.disable()
            try:
                resultat = await run_io(envoyer_email_test, dest.value or None)
            except (AccesEmailAdminRefuse, ErreurEmailHotel) as erreur:
                message_erreur.set_text(str(erreur))
                message_erreur.classes(remove="hidden")
                bouton.enable()
                await apres()
                return
            dialogue.delete()
            if resultat is not None and resultat.redirige_staging:
                cibles = ", ".join(resultat.destinataires_effectifs)
                ui.notify(f"E-mail de test envoyé (redirigé vers {cibles} en pré-production).", type="positive")
            else:
                ui.notify("E-mail de test envoyé avec succès.", type="positive")
            await apres()

        with ui.row().classes("w-full justify-end gap-2 flex-wrap"):
            ui.button("Annuler", on_click=dialogue.delete).props("flat")
            bouton = ui.button("Envoyer", icon="send", on_click=envoyer).mark("btn-valider-test-email")
    dialogue.open()


def _dialogue_deconnecter(
    compte: ResumeCompteEmail,
    apres: Callable[[], Awaitable[None]],
) -> None:
    with ui.dialog().props("persistent") as dialogue, ui.card().classes(_CARTE_DIALOGUE):
        ui.label("Déconnecter le compte e-mail ?").classes("text-base font-semibold")
        ui.label(
            f"Le compte « {compte.adresse_email} » et ses identifiants chiffrés seront supprimés de cet établissement."
        ).classes("text-sm text-ardoise [overflow-wrap:anywhere]")

        async def confirmer() -> None:
            try:
                await run_io(deconnecter_compte_email)
            except AccesEmailAdminRefuse as erreur:
                ui.notify(str(erreur), type="negative")
                return
            dialogue.delete()
            ui.notify("Compte e-mail déconnecté.", type="positive")
            await apres()

        with ui.row().classes("w-full justify-end gap-2 flex-wrap"):
            ui.button("Annuler", on_click=dialogue.delete).props("flat")
            ui.button("Déconnecter", on_click=confirmer).props("color=negative").mark("btn-confirmer-deconnexion-email")
    dialogue.open()
