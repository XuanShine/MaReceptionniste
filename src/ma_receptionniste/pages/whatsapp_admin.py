"""Page d'administration de la connexion WhatsApp (Dualhook / Meta Cloud API) par hôtel."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi.responses import HTMLResponse
from nicegui import ui

from ma_receptionniste.auth import hotel_courant_info
from ma_receptionniste.models import FournisseurWhatsApp, StatutConfigurationWhatsApp
from ma_receptionniste.page_erreur import reponse_acces_refuse
from ma_receptionniste.pages.composants.whatsapp_outils import gerer_reponses
from ma_receptionniste.pages.layout import CHEMIN_WHATSAPP, CHEMIN_WHATSAPP_ADMIN, badge, page
from ma_receptionniste.tenant import run_io
from ma_receptionniste.whatsapp import (
    URL_API_DUALHOOK_DEFAUT,
    URL_API_META_CLOUD_DEFAUT,
    AccesWhatsAppAdminRefuse,
    ErreurWhatsApp,
    ResumeConfigurationWhatsApp,
    definir_statut_configuration_whatsapp,
    enregistrer_configuration_whatsapp,
    formater_numero_affiche,
    lire_configuration_whatsapp_admin,
    regenerer_token_webhook_whatsapp,
    supprimer_configuration_whatsapp,
    tester_configuration_whatsapp,
)

_STATUT_BADGES: dict[StatutConfigurationWhatsApp, tuple[str, str]] = {
    StatutConfigurationWhatsApp.actif: ("Connecté", "positive"),
    StatutConfigurationWhatsApp.inactif: ("Inactif", "warning"),
    StatutConfigurationWhatsApp.erreur: ("Erreur", "negative"),
}

_LIBELLES_FOURNISSEUR = {
    FournisseurWhatsApp.dualhook.value: "Dualhook (Coexistence)",
    FournisseurWhatsApp.meta_cloud.value: "Meta Cloud API directe",
}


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


def _charger_initial() -> tuple[ResumeConfigurationWhatsApp | None, ZoneInfo]:
    config = lire_configuration_whatsapp_admin()
    return config, _fuseau_hotel()


@ui.page(CHEMIN_WHATSAPP_ADMIN)
async def whatsapp_admin_page() -> HTMLResponse | None:
    try:
        config_init, tz = await run_io(_charger_initial)  # type: ignore[misc]
    except AccesWhatsAppAdminRefuse as erreur:
        return reponse_acces_refuse(str(erreur))

    etat: dict[str, ResumeConfigurationWhatsApp | None] = {"config": config_init}

    async def recharger() -> None:
        try:
            etat["config"] = await run_io(lire_configuration_whatsapp_admin)
            vue_principale.refresh()
        except ErreurWhatsApp as erreur:
            ui.notify(str(erreur), type="negative")

    async def copier_texte(valeur: str, libelle: str) -> None:
        if not valeur:
            return
        ui.clipboard.write(valeur)
        ui.notify(f"{libelle} copié dans le presse-papiers.", type="positive")

    async def confirmer_regeneration_webhook() -> None:
        with (
            ui.dialog() as dlg,
            ui.card().classes("w-[28rem] max-w-[95vw] p-5 gap-3"),
        ):
            ui.label("Régénérer l’URL de webhook ?").classes("text-base font-semibold")
            ui.label(
                "L’ancienne URL cessera immédiatement de recevoir les messages Meta. "
                "Vous devrez mettre à jour la nouvelle URL dans le tableau de bord Dualhook."
            ).classes("text-sm text-ardoise")
            with ui.row().classes("w-full justify-end gap-2"):
                ui.button("Annuler", on_click=dlg.close).props("flat")

                async def valider() -> None:
                    dlg.close()
                    try:
                        etat["config"] = await run_io(regenerer_token_webhook_whatsapp)
                        vue_principale.refresh()
                        ui.notify("Nouvelle URL de webhook générée.", type="positive")
                    except ErreurWhatsApp as erreur:
                        ui.notify(str(erreur), type="negative")

                ui.button("Régénérer", color="warning", on_click=valider).mark("btn-confirmer-regen-webhook")
        dlg.open()

    async def confirmer_suppression() -> None:
        with (
            ui.dialog() as dlg,
            ui.card().classes("w-[28rem] max-w-[95vw] p-5 gap-3"),
        ):
            ui.label("Déconnecter WhatsApp ?").classes("text-base font-semibold")
            ui.label(
                "La configuration et la route webhook seront supprimées pour cet hôtel. "
                "L’historique des conversations déjà reçues est conservé."
            ).classes("text-sm text-ardoise")
            with ui.row().classes("w-full justify-end gap-2"):
                ui.button("Annuler", on_click=dlg.close).props("flat")

                async def valider() -> None:
                    dlg.close()
                    try:
                        await run_io(supprimer_configuration_whatsapp)
                        etat["config"] = None
                        vue_principale.refresh()
                        ui.notify("Connexion WhatsApp supprimée.", type="positive")
                    except ErreurWhatsApp as erreur:
                        ui.notify(str(erreur), type="negative")

                ui.button("Déconnecter", color="negative", on_click=valider).mark("btn-confirmer-suppr-wa")
        dlg.open()

    @ui.refreshable
    def vue_principale() -> None:
        cfg = etat["config"]
        with ui.column().classes("w-full max-w-4xl gap-4"):
            with ui.card().classes("w-full p-4 sm:p-5 gap-3"):
                with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                    with ui.row().classes("items-center gap-2 flex-wrap"):
                        ui.icon("forum", size="1.5rem").classes("text-primary")
                        ui.label("Connexion WhatsApp").classes("text-lg font-semibold")
                        if cfg is not None:
                            libelle_statut, couleur_statut = _STATUT_BADGES.get(
                                cfg.statut, ("Inactif", "warning")
                            )
                            badge(libelle_statut, couleur_statut)
                            if cfg.coexistence_active:
                                badge("Coexistence", "primary")
                            if cfg.qualite_numero:
                                couleur_q = (
                                    "positive"
                                    if cfg.qualite_numero.upper() == "GREEN"
                                    else ("warning" if cfg.qualite_numero.upper() == "YELLOW" else "negative")
                                )
                                badge(f"Qualité : {cfg.qualite_numero}", couleur_q)
                        else:
                            badge("Non configuré", "info")
                    if cfg is not None:
                        ui.link("Ouvrir la boîte WhatsApp", CHEMIN_WHATSAPP).classes(
                            "text-sm text-primary font-medium no-underline hover:underline"
                        )

                if cfg is not None:
                    with ui.grid(columns=2).classes("w-full gap-2 text-sm sm:grid-cols-4"):
                        with ui.column().classes("gap-0"):
                            ui.label("Numéro").classes("text-xs text-ardoise")
                            ui.label(cfg.numero_affiche or formater_numero_affiche(None)).classes("font-medium")
                        with ui.column().classes("gap-0"):
                            ui.label("Nom vérifié").classes("text-xs text-ardoise")
                            ui.label(cfg.nom_verifie or "—").classes("font-medium")
                        with ui.column().classes("gap-0"):
                            ui.label("Dernier test").classes("text-xs text-ardoise")
                            ui.label(_formater_dt(cfg.dernier_test_le, tz)).classes("tabular-nums")
                        with ui.column().classes("gap-0"):
                            ui.label("Dernier webhook").classes("text-xs text-ardoise")
                            ui.label(_formater_dt(cfg.dernier_webhook_le, tz)).classes("tabular-nums")
                    if cfg.derniere_erreur:
                        with ui.row().classes(
                            "w-full items-start gap-2 rounded-lg bg-red-50 border border-red-200 "
                            "p-3 text-sm text-red-800"
                        ):
                            ui.icon("error_outline", size="1.1rem").classes("mt-0.5 shrink-0")
                            ui.label(cfg.derniere_erreur).classes("[overflow-wrap:anywhere]")

                    with ui.row().classes("w-full gap-2 flex-wrap pt-1"):
                        async def tester() -> None:
                            try:
                                etat["config"] = await run_io(tester_configuration_whatsapp)
                                vue_principale.refresh()
                                ui.notify("Connexion WhatsApp validée avec succès.", type="positive")
                            except ErreurWhatsApp as erreur:
                                await recharger()
                                ui.notify(str(erreur), type="negative")

                        ui.button("Tester la connexion", icon="wifi_tethering", on_click=tester).props(
                            "outline color=primary"
                        ).mark("btn-tester-wa")

                        est_actif = cfg.statut == StatutConfigurationWhatsApp.actif

                        async def basculer_actif() -> None:
                            try:
                                etat["config"] = await run_io(definir_statut_configuration_whatsapp, not est_actif)
                                vue_principale.refresh()
                                ui.notify(
                                    "Connexion WhatsApp désactivée." if est_actif else "Connexion WhatsApp activée.",
                                    type="positive",
                                )
                            except ErreurWhatsApp as erreur:
                                ui.notify(str(erreur), type="negative")

                        ui.button(
                            "Désactiver" if est_actif else "Activer",
                            icon="pause_circle" if est_actif else "play_circle",
                            on_click=basculer_actif,
                        ).props("flat color=warning" if est_actif else "flat color=positive").mark("btn-basculer-wa")

                        ui.button(
                            "Déconnecter",
                            icon="link_off",
                            on_click=confirmer_suppression,
                        ).props("flat color=negative").mark("btn-supprimer-wa")

            with ui.card().classes("w-full p-4 sm:p-5 gap-3"):
                ui.label("Identifiants API").classes("text-base font-semibold")

                fournisseur_sel = (
                    ui.select(
                        options=_LIBELLES_FOURNISSEUR,
                        value=cfg.fournisseur.value if cfg else FournisseurWhatsApp.dualhook.value,
                        label="Fournisseur",
                    )
                    .classes("w-full")
                    .mark("wa-fournisseur")
                )

                base_url_inp = (
                    ui.input(
                        "URL API",
                        value=cfg.base_url_api if cfg else URL_API_DUALHOOK_DEFAUT,
                    )
                    .classes("w-full")
                    .mark("wa-base-url")
                )

                app_secret_conteneur = ui.column().classes("w-full gap-1")

                def maj_affichage_fournisseur(_evt=None) -> None:
                    f = fournisseur_sel.value
                    if f == FournisseurWhatsApp.meta_cloud.value and base_url_inp.value == URL_API_DUALHOOK_DEFAUT:
                        base_url_inp.set_value(URL_API_META_CLOUD_DEFAUT)
                    elif f == FournisseurWhatsApp.dualhook.value and base_url_inp.value == URL_API_META_CLOUD_DEFAUT:
                        base_url_inp.set_value(URL_API_DUALHOOK_DEFAUT)
                    app_secret_conteneur.set_visibility(
                        f == FournisseurWhatsApp.meta_cloud.value or bool(cfg and cfg.app_secret_configure)
                    )

                fournisseur_sel.on_value_change(maj_affichage_fournisseur)

                with ui.grid(columns=1).classes("w-full gap-3 sm:grid-cols-2"):
                    phone_inp = (
                        ui.input(
                            "Phone Number ID",
                            value=cfg.phone_number_id if cfg else "",
                            placeholder="ex. 106540352242922",
                        )
                        .classes("w-full")
                        .mark("wa-phone-id")
                    )
                    waba_inp = (
                        ui.input(
                            "WABA ID",
                            value=(cfg.waba_id or "") if cfg else "",
                            placeholder="ex. 102290129340398",
                        )
                        .classes("w-full")
                        .mark("wa-waba-id")
                    )

                cle_hint = (
                    f"Clé enregistrée : {cfg.cle_api_apercu} (laisser vide pour conserver)"
                    if cfg and cfg.cle_api_apercu
                    else "Clé dh_live_... générée dans Dualhook → Connection → Overview"
                )
                cle_inp = (
                    ui.input(
                        "Clé API",
                        password=True,
                        password_toggle_button=True,
                        placeholder="dh_live_..." if not (cfg and cfg.cle_api_apercu) else "••••••••••••",
                    )
                    .classes("w-full")
                    .props(f'hint="{cle_hint}"')
                    .mark("wa-cle-api")
                )

                verify_inp = (
                    ui.input(
                        "Verify Token (challenge GET Meta)",
                        value=cfg.verify_token if cfg else "",
                        placeholder="Généré automatiquement si laissé vide",
                    )
                    .classes("w-full")
                    .mark("wa-verify-token")
                )

                with app_secret_conteneur:
                    secret_hint = (
                        "App Secret enregistré (laisser vide pour conserver)"
                        if cfg and cfg.app_secret_configure
                        else "Optionnel. Requis uniquement en mode Meta Cloud API directe."
                    )
                    app_secret_inp = (
                        ui.input(
                            "App Secret Meta (HMAC X-Hub-Signature-256)",
                            password=True,
                            password_toggle_button=True,
                        )
                        .classes("w-full")
                        .props(f'hint="{secret_hint}"')
                        .mark("wa-app-secret")
                    )

                maj_affichage_fournisseur()

                coex_chk = (
                    ui.checkbox(
                        "Mode Coexistence (application WhatsApp Business active sur le téléphone)",
                        value=cfg.coexistence_active if cfg else True,
                    )
                    .mark("wa-coexistence")
                )

                async def enregistrer() -> None:
                    try:
                        nouveau = await run_io(
                            enregistrer_configuration_whatsapp,
                            fournisseur=str(fournisseur_sel.value or FournisseurWhatsApp.dualhook.value),
                            phone_number_id=phone_inp.value or "",
                            waba_id=(waba_inp.value or "").strip() or None,
                            base_url_api=base_url_inp.value or None,
                            cle_api=(cle_inp.value or "").strip() or None,
                            verify_token=(verify_inp.value or "").strip() or None,
                            app_secret=(app_secret_inp.value or "").strip() or None,
                            coexistence_active=bool(coex_chk.value),
                        )
                        etat["config"] = nouveau
                        vue_principale.refresh()
                        ui.notify("Configuration WhatsApp enregistrée.", type="positive")
                    except ErreurWhatsApp as erreur:
                        ui.notify(str(erreur), type="negative")

                with ui.row().classes("w-full justify-end pt-1"):
                    ui.button("Enregistrer", icon="save", color="primary", on_click=enregistrer).mark(
                        "btn-enregistrer-wa"
                    )

            if cfg is not None:
                with ui.card().classes("w-full p-4 sm:p-5 gap-3").mark("encart-webhook-dualhook"):
                    ui.label("Configuration dans Dualhook").classes("text-base font-semibold")
                    ui.label(
                        "Renseignez l’URL webhook ci-dessous (limite Meta : 200 caractères) et le Verify Token "
                        "dans le paramétrage Webhook Override de votre connexion Dualhook. "
                        "Abonnez-vous aux champs messages et smb_message_echoes."
                    ).classes("text-sm text-ardoise")

                    with ui.row().classes("w-full items-center gap-2 no-wrap"):
                        ui.input("URL Webhook", value=cfg.url_webhook).props("readonly").classes(
                            "flex-1"
                        ).mark("wa-url-webhook")
                        ui.button(
                            "Copier",
                            icon="content_copy",
                            on_click=lambda: copier_texte(cfg.url_webhook, "URL Webhook"),
                        ).props("outline color=primary").mark("btn-copier-webhook")

                    with ui.row().classes("w-full items-center gap-2 no-wrap"):
                        ui.input("Verify Token", value=cfg.verify_token).props("readonly").classes("flex-1")
                        ui.button(
                            "Copier",
                            icon="content_copy",
                            on_click=lambda: copier_texte(cfg.verify_token, "Verify Token"),
                        ).props("outline color=primary")

                    with ui.row().classes(
                        "w-full items-start gap-2 rounded-lg bg-amber-50 border border-amber-200 p-3 "
                        "text-xs text-amber-900"
                    ):
                        ui.icon("info", size="1rem").classes("mt-0.5 shrink-0")
                        ui.label(
                            "Rappel Coexistence Meta : ouvrez l’application WhatsApp Business sur le téléphone "
                            "principal au moins une fois tous les 14 jours afin de maintenir la synchronisation active."
                        )

                    with ui.row().classes("w-full justify-end"):
                        ui.button(
                            "Régénérer l’URL",
                            icon="refresh",
                            on_click=confirmer_regeneration_webhook,
                        ).props("flat color=warning").mark("btn-regen-webhook")

    with page(CHEMIN_WHATSAPP_ADMIN, "Paramètres WhatsApp"):
        vue_principale()
        ui.button("Réponses rapides", icon="bolt", on_click=gerer_reponses).props("outline").mark("wa-gerer-rapides")
    return None
