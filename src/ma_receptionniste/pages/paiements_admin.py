"""Page d'administration des paiements clients multi-PSP (/parametres/paiements)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from functools import partial
from zoneinfo import ZoneInfo

from fastapi.responses import HTMLResponse
from nicegui import context, ui

from ma_receptionniste.auth import hotel_courant_info
from ma_receptionniste.chiffrement import est_staging
from ma_receptionniste.email_hotel import CompteEmailIndisponible, email_redirection_staging
from ma_receptionniste.models import (
    FournisseurPaiement,
    ModeEnvironnementPaiement,
    ModePaiement,
    TypeModeleEmailPaiement,
)
from ma_receptionniste.modes_paiement import lister_modes_paiement
from ma_receptionniste.page_erreur import reponse_acces_refuse
from ma_receptionniste.pages.layout import CHEMIN_PAIEMENTS, badge, etat_vide, page
from ma_receptionniste.paiements import (
    VARIABLES_EMAIL_PAIEMENT,
    AccesPaiementAdminRefuse,
    ErreurPaiement,
    ModeleEmailPaiementContenu,
    ResumeConfigurationPaiement,
    creer_configuration_paiement,
    definir_configuration_active,
    definir_configuration_par_defaut,
    enregistrer_modele_email_paiement,
    fournisseurs_disponibles,
    lister_configurations_paiement_admin,
    lister_modeles_email_paiement,
    modifier_configuration_paiement,
    reinitialiser_modele_email_paiement,
    supprimer_configuration_paiement,
    tester_configuration_paiement,
)
from ma_receptionniste.tenant import run_io

_CARTE_DIALOGUE = "w-[34rem] max-w-[95vw] max-h-[90vh] overflow-y-auto p-4 sm:p-5 gap-3"

_LIBELLES_FOURNISSEURS: dict[FournisseurPaiement, str] = {
    FournisseurPaiement.stripe: "Stripe",
}

_LIBELLES_MODELES: dict[TypeModeleEmailPaiement, str] = {
    TypeModeleEmailPaiement.lien_paiement: "Lien de paiement",
    TypeModeleEmailPaiement.preautorisation: "Empreinte bancaire / caution",
    TypeModeleEmailPaiement.relance_paiement: "Relance de paiement",
    TypeModeleEmailPaiement.confirmation_paiement: "Confirmation de paiement",
}

_EVENEMENTS_STRIPE: tuple[str, ...] = (
    "checkout.session.completed",
    "payment_intent.succeeded",
    "payment_intent.amount_capturable_updated",
    "payment_intent.canceled",
    "payment_intent.payment_failed",
    "charge.refunded",
    "charge.dispute.created",
    "charge.dispute.closed",
)


def _fuseau_hotel() -> ZoneInfo:
    hotel = hotel_courant_info()
    try:
        return ZoneInfo(hotel.timezone if hotel is not None else "Europe/Paris")
    except Exception:
        return ZoneInfo("Europe/Paris")


def _formater_dt(dt: datetime | None, tz: ZoneInfo) -> str:
    if dt is None:
        return "—"
    ref = dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt
    return ref.astimezone(tz).strftime("%d/%m/%Y %H:%M")


def _libelle_fournisseur(fournisseur: FournisseurPaiement | str) -> str:
    try:
        cle = fournisseur if isinstance(fournisseur, FournisseurPaiement) else FournisseurPaiement(str(fournisseur))
    except ValueError:
        return str(fournisseur).capitalize()
    return _LIBELLES_FOURNISSEURS.get(cle, cle.value.capitalize())


def _champ_resume(titre: str, valeur: str) -> None:
    with ui.column().classes("gap-0 min-w-0"):
        ui.label(titre).classes("text-xs text-ardoise")
        ui.label(valeur).classes("font-medium [overflow-wrap:anywhere]")


def _charger_donnees_initiales() -> tuple[
    list[ResumeConfigurationPaiement],
    list[ModeleEmailPaiementContenu],
    list[ModePaiement],
    ZoneInfo,
    str | None,
]:
    configs = lister_configurations_paiement_admin()
    modeles = lister_modeles_email_paiement()
    modes = lister_modes_paiement()
    tz = _fuseau_hotel()
    cible_staging: str | None = None
    if est_staging():
        try:
            cible_staging = email_redirection_staging()
        except CompteEmailIndisponible:
            cible_staging = None
    return configs, modeles, modes, tz, cible_staging


@ui.page(CHEMIN_PAIEMENTS)
async def paiements_admin() -> HTMLResponse | None:
    try:
        configs_init, modeles_init, modes_init, tz, cible_staging = await run_io(_charger_donnees_initiales)  # type: ignore[misc]
    except AccesPaiementAdminRefuse as erreur:
        return reponse_acces_refuse(str(erreur))

    client_page = context.client
    etat_ui: dict = {"configs": configs_init, "modes": modes_init}

    async def actualiser_configs() -> None:
        try:
            nouvelles = await run_io(lister_configurations_paiement_admin) or []
            nouveaux_modes = await run_io(lister_modes_paiement) or []
        except AccesPaiementAdminRefuse:
            ui.navigate.to("/login")
            return
        etat_ui["configs"] = nouvelles
        etat_ui["modes"] = nouveaux_modes
        vue_configurations.refresh(nouvelles)

    async def tester_config(cfg: ResumeConfigurationPaiement) -> None:
        try:
            resultat = await run_io(tester_configuration_paiement, cfg.id)
        except (AccesPaiementAdminRefuse, ErreurPaiement) as erreur:
            ui.notify(str(erreur), type="negative")
            await actualiser_configs()
            return
        resume = resultat.detail if resultat and resultat.detail else "Connexion réussie."
        ui.notify(resume, type="positive")
        await actualiser_configs()

    async def basculer_active(cfg: ResumeConfigurationPaiement) -> None:
        cible = not cfg.actif
        try:
            await run_io(definir_configuration_active, cfg.id, cible)
        except (AccesPaiementAdminRefuse, ErreurPaiement) as erreur:
            ui.notify(str(erreur), type="warning")
            return
        ui.notify("Prestataire activé." if cible else "Prestataire désactivé.", type="positive")
        await actualiser_configs()

    async def definir_defaut(cfg: ResumeConfigurationPaiement) -> None:
        try:
            await run_io(definir_configuration_par_defaut, cfg.id)
        except (AccesPaiementAdminRefuse, ErreurPaiement) as erreur:
            ui.notify(str(erreur), type="warning")
            return
        ui.notify(f"« {cfg.nom} » est désormais le prestataire par défaut.", type="positive")
        await actualiser_configs()

    @ui.refreshable
    def vue_configurations(configs: list[ResumeConfigurationPaiement]) -> None:
        if not configs:
            with ui.card().props("flat bordered").classes("w-full rounded-lg p-4"):
                etat_vide("credit_card", "Aucun prestataire de paiement configuré pour cet établissement.")
            return

        with ui.column().classes("w-full gap-3"):
            for cfg in configs:
                mode_env = ModeEnvironnementPaiement(str(cfg.mode_environnement))
                est_test = mode_env == ModeEnvironnementPaiement.test
                with (
                    ui.card()
                    .props("flat bordered")
                    .classes("w-full max-w-full min-w-0 rounded-lg px-3 sm:px-4 py-3 sm:py-4 gap-3")
                    .mark(f"carte-psp-{cfg.id}")
                ):
                    with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                        with ui.row().classes("items-center gap-2 flex-wrap min-w-0"):
                            ui.label(cfg.nom).classes("text-base font-semibold [overflow-wrap:anywhere]")
                            badge(_libelle_fournisseur(cfg.fournisseur), "ardoise")
                            badge("Actif" if cfg.actif else "Inactif", "positive" if cfg.actif else "warning")
                            badge("Test" if est_test else "Production", "warning" if est_test else "primary")
                            if cfg.par_defaut:
                                badge("Par défaut", "primary")

                    with ui.element("div").classes(
                        "w-full grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3 text-sm"
                    ):
                        _champ_resume("Mode de paiement comptable", cfg.mode_paiement_libelle)
                        _champ_resume("Clé secrète", cfg.cle_secrete_apercu or "—")
                        _champ_resume("Clé publique", cfg.cle_publique or "—")
                        _champ_resume(
                            "Signature webhook",
                            "Configurée" if cfg.webhook_secret_configure else "Non configurée",
                        )
                        _champ_resume("Dernier test", _formater_dt(cfg.dernier_test_le, tz))
                        _champ_resume("Dernier webhook reçu", _formater_dt(cfg.dernier_webhook_le, tz))

                    if cfg.derniere_erreur:
                        with (
                            ui.row()
                            .classes(
                                "w-full items-start gap-2 rounded-lg bg-red-50 border border-red-200 "
                                "px-3 py-2 text-red-900 text-sm"
                            )
                            .mark(f"alerte-erreur-psp-{cfg.id}")
                        ):
                            ui.icon("error_outline", size="1.1rem").classes("mt-0.5 shrink-0")
                            ui.label(cfg.derniere_erreur).classes("flex-1 [overflow-wrap:anywhere]")

                    with ui.row().classes("w-full items-center gap-2 flex-wrap pt-1"):
                        ui.button(
                            "Tester la connexion",
                            icon="wifi_tethering",
                            on_click=lambda c=cfg: tester_config(c),
                        ).props("outline dense").mark(f"btn-tester-psp-{cfg.id}")
                        ui.button(
                            "Webhook",
                            icon="webhook",
                            on_click=lambda c=cfg: _dialogue_webhook(client_page, c),
                        ).props("outline dense").mark(f"btn-webhook-psp-{cfg.id}")
                        ui.button(
                            "Modifier",
                            icon="edit",
                            on_click=lambda c=cfg: _dialogue_config_psp(
                                client_page,
                                existant=c,
                                modes=etat_ui["modes"],
                                apres=actualiser_configs,
                            ),
                        ).props("flat dense").mark(f"btn-modifier-psp-{cfg.id}")
                        if cfg.actif and not cfg.par_defaut:
                            ui.button(
                                "Définir par défaut",
                                icon="star",
                                on_click=lambda c=cfg: definir_defaut(c),
                            ).props("flat dense").mark(f"btn-defaut-psp-{cfg.id}")
                        ui.button(
                            "Désactiver" if cfg.actif else "Réactiver",
                            icon="pause_circle" if cfg.actif else "play_circle",
                            on_click=lambda c=cfg: basculer_active(c),
                        ).props("flat dense").mark(f"btn-basculer-psp-{cfg.id}")
                        ui.button(
                            "Supprimer",
                            icon="delete",
                            on_click=lambda c=cfg: _dialogue_supprimer_psp(client_page, c, actualiser_configs),
                        ).props("flat dense color=negative").mark(f"btn-supprimer-psp-{cfg.id}")

    with page(CHEMIN_PAIEMENTS, "Paiements en ligne", responsive=True):
        with ui.column().classes("w-full gap-5 min-w-0"):
            if est_staging():
                texte_email = (
                    f"les e-mails sortants sont redirigés vers l’administrateur ({cible_staging})."
                    if cible_staging
                    else "les e-mails sortants sont redirigés vers un administrateur actif."
                )
                with (
                    ui.row()
                    .classes(
                        "w-full items-start gap-2 rounded-lg bg-amber-50 border border-amber-200 "
                        "px-3 py-2 text-amber-900 text-sm"
                    )
                    .mark("bandeau-staging-paiements")
                ):
                    ui.icon("science", size="1.15rem").classes("mt-0.5 shrink-0")
                    ui.label(
                        f"Environnement de test : le mode Production est bloqué en pré-production et {texte_email}"
                    ).classes("flex-1 [overflow-wrap:anywhere]")

            with ui.column().classes("w-full gap-3 min-w-0"):
                with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                    with ui.column().classes("gap-0.5 min-w-0"):
                        ui.label("Prestataires de paiement").classes("text-base font-semibold")
                        ui.label(
                            "Configurez un ou plusieurs comptes Stripe par établissement pour encaisser "
                            "les règlements et gérer les cautions."
                        ).classes("text-sm text-ardoise")
                    ui.button(
                        "Ajouter un prestataire",
                        icon="add",
                        on_click=lambda: _dialogue_config_psp(
                            client_page,
                            existant=None,
                            modes=etat_ui["modes"],
                            apres=actualiser_configs,
                        ),
                    ).mark("btn-ajouter-psp")

                vue_configurations(configs_init)

            ui.separator()

            with ui.column().classes("w-full gap-3 min-w-0"):
                with ui.column().classes("gap-0.5"):
                    ui.label("Modèles d’e-mails de paiement").classes("text-base font-semibold")
                    ui.label(
                        "Personnalisez l’objet et le message utilisés pour les liens de paiement, "
                        "les empreintes bancaires (caution), les relances et les confirmations."
                    ).classes("text-sm text-ardoise")

                with ui.element("div").classes("w-full grid grid-cols-1 lg:grid-cols-2 gap-4 items-stretch"):
                    for modele in modeles_init:
                        _carte_modele_paiement(modele)

                with (
                    ui.card()
                    .props("flat bordered")
                    .classes("w-full max-w-full min-w-0 rounded-lg px-3 sm:px-4 py-3 gap-2")
                ):
                    ui.label("Variables disponibles").classes("text-sm font-semibold")
                    ui.label("Insérez ces variables dans l’objet ou le message.").classes("text-sm text-ardoise")
                    for variable, libelle in VARIABLES_EMAIL_PAIEMENT.items():
                        with ui.row().classes("w-full items-baseline gap-x-2 gap-y-0.5 text-sm flex-wrap"):
                            ui.label(f"{{{{ {variable} }}}}").classes("font-mono break-all")
                            ui.label(libelle).classes("text-ardoise [overflow-wrap:anywhere]")


def _dialogue_webhook(client_page, cfg: ResumeConfigurationPaiement) -> None:
    with client_page.layout, ui.dialog() as dialogue, ui.card().classes(_CARTE_DIALOGUE):
        ui.label(f"Webhook — {cfg.nom}").classes("text-base font-semibold")
        ui.label(
            "Configurez cette URL dans votre tableau de bord Stripe pour recevoir automatiquement "
            "les confirmations de paiement, captures, remboursements et litiges."
        ).classes("text-sm text-ardoise")

        if cfg.url_webhook:
            with ui.row().classes("w-full items-center gap-2 no-wrap"):
                champ_url = (
                    ui.input("URL du webhook", value=cfg.url_webhook)
                    .props("readonly outlined dense")
                    .classes("flex-1 font-mono text-xs")
                    .mark("champ-url-webhook-psp")
                )

                async def copier_url() -> None:
                    await ui.clipboard.write(champ_url.value or cfg.url_webhook or "")
                    ui.notify("URL du webhook copiée.", type="positive")

                ui.button("Copier l’URL", icon="content_copy", on_click=copier_url).props(
                    "outline dense no-caps"
                ).mark("btn-copier-webhook-psp")
        else:
            ui.label(
                "L’URL publique de l’application (APP_PUBLIC_URL) n’est pas configurée sur ce serveur."
            ).classes("text-sm text-warning")

        ui.label(
            "Secret de signature : configuré."
            if cfg.webhook_secret_configure
            else "Secret de signature : non configuré (ajoutez whsec_… en modifiant ce prestataire)."
        ).classes("text-xs text-ardoise")

        with ui.column().classes("w-full gap-1"):
            ui.label("Événements Stripe à activer").classes("text-xs font-semibold text-slate-700")
            for evt in _EVENEMENTS_STRIPE:
                ui.label(evt).classes("text-xs font-mono text-slate-700")

        with ui.row().classes("w-full justify-end"):
            ui.button("Fermer", on_click=dialogue.delete).props("flat")
    dialogue.open()


def _dialogue_supprimer_psp(
    client_page,
    cfg: ResumeConfigurationPaiement,
    apres: Callable[[], Awaitable[None]],
) -> None:
    with client_page.layout, ui.dialog().props("persistent") as dialogue, ui.card().classes(_CARTE_DIALOGUE):
        ui.label(f"Supprimer « {cfg.nom} » ?").classes("text-base font-semibold")
        ui.label(
            "Cette action supprime définitivement cette configuration de prestataire. "
            "Si elle est déjà utilisée par des liens de paiement, vous devrez la désactiver à la place."
        ).classes("text-sm text-ardoise")
        erreur_lbl = ui.label("").classes("text-sm text-negative hidden [overflow-wrap:anywhere]")

        async def confirmer() -> None:
            erreur_lbl.classes(add="hidden")
            bouton.disable()
            try:
                await run_io(supprimer_configuration_paiement, cfg.id)
            except (AccesPaiementAdminRefuse, ErreurPaiement) as erreur:
                erreur_lbl.set_text(str(erreur))
                erreur_lbl.classes(remove="hidden")
                bouton.enable()
                return
            dialogue.delete()
            ui.notify("Prestataire supprimé.", type="positive")
            await apres()

        with ui.row().classes("w-full justify-end gap-2 flex-wrap"):
            ui.button("Annuler", on_click=dialogue.delete).props("flat")
            bouton = ui.button("Supprimer", on_click=confirmer).props("color=negative").mark(
                "btn-confirmer-suppression-psp"
            )
    dialogue.open()


def _dialogue_config_psp(
    client_page,
    *,
    existant: ResumeConfigurationPaiement | None,
    modes: list[ModePaiement],
    apres: Callable[[], Awaitable[None]],
) -> None:
    en_edition = existant is not None
    staging = est_staging()
    modes_actifs = {m.code: m.libelle for m in modes if m.actif}
    if existant is not None and existant.mode_paiement_code not in modes_actifs:
        modes_actifs[existant.mode_paiement_code] = existant.mode_paiement_libelle
    mode_defaut = (
        existant.mode_paiement_code
        if existant is not None
        else ("carte" if "carte" in modes_actifs else next(iter(modes_actifs), None))
    )

    fournisseurs = fournisseurs_disponibles() or (FournisseurPaiement.stripe,)
    options_fournisseurs = {f.value: _libelle_fournisseur(f) for f in fournisseurs}
    fournisseur_init = (
        FournisseurPaiement(str(existant.fournisseur)).value
        if existant is not None
        else fournisseurs[0].value
    )
    mode_env_init = (
        ModeEnvironnementPaiement.test.value
        if staging
        else (
            ModeEnvironnementPaiement(str(existant.mode_environnement)).value
            if existant is not None
            else ModeEnvironnementPaiement.test.value
        )
    )

    with client_page.layout, ui.dialog().props("persistent") as dialogue, ui.card().classes(_CARTE_DIALOGUE):
        ui.label("Modifier le prestataire" if en_edition else "Ajouter un prestataire").classes(
            "text-base font-semibold"
        )

        sel_fournisseur = (
            ui.select(options_fournisseurs, label="Fournisseur", value=fournisseur_init)
            .props("outlined dense")
            .classes("w-full")
            .mark("psp-fournisseur")
        )
        if en_edition:
            sel_fournisseur.disable()

        champ_nom = (
            ui.input("Nom", value=existant.nom if existant is not None else "")
            .props("outlined dense")
            .classes("w-full")
            .mark("psp-nom")
        )

        sel_mode_env = (
            ui.select(
                {
                    ModeEnvironnementPaiement.test.value: "Test",
                    ModeEnvironnementPaiement.production.value: "Production",
                },
                label="Environnement",
                value=mode_env_init,
            )
            .props("outlined dense")
            .classes("w-full")
            .mark("psp-mode-env")
        )
        if staging:
            sel_mode_env.disable()
            ui.label("En pré-production (staging), seul le mode Test est autorisé.").classes("text-xs text-warning")

        sel_mode_paiement = (
            ui.select(modes_actifs, label="Mode de paiement comptable", value=mode_defaut)
            .props("outlined dense")
            .classes("w-full")
            .mark("psp-mode-paiement")
        )

        libelle_sk = (
            "Nouvelle clé secrète (laisser vide pour conserver l’actuelle)"
            if en_edition
            else "Clé secrète API (sk_test_… ou sk_live_…)"
        )
        champ_sk = (
            ui.input(libelle_sk, password=True, password_toggle_button=True)
            .props("outlined dense autocomplete=new-password")
            .classes("w-full")
            .mark("psp-cle-secrete")
        )
        champ_pk = (
            ui.input(
                "Clé publique (optionnel)",
                value=existant.cle_publique or "" if existant is not None else "",
            )
            .props("outlined dense")
            .classes("w-full")
            .mark("psp-cle-publique")
        )
        libelle_wh = (
            "Nouveau secret webhook (laisser vide pour conserver)"
            if en_edition and existant is not None and existant.webhook_secret_configure
            else "Secret de signature webhook whsec_… (optionnel)"
        )
        champ_wh = (
            ui.input(libelle_wh, password=True, password_toggle_button=True)
            .props("outlined dense autocomplete=new-password")
            .classes("w-full")
            .mark("psp-webhook-secret")
        )
        case_effacer_wh: ui.checkbox | None = None
        if en_edition and existant is not None and existant.webhook_secret_configure:
            case_effacer_wh = ui.checkbox("Effacer le secret webhook", value=False).mark("psp-effacer-webhook")

        case_tester = ui.checkbox("Tester la connexion avant enregistrement", value=True).mark("psp-tester-connexion")
        case_defaut: ui.checkbox | None = None
        if not en_edition:
            case_defaut = ui.checkbox("Définir par défaut", value=False).mark("psp-par-defaut")

        erreur_lbl = ui.label("").classes("text-sm text-negative hidden [overflow-wrap:anywhere]")

        async def valider() -> None:
            erreur_lbl.classes(add="hidden")
            mode_paiement_code = str(sel_mode_paiement.value or "").strip()
            if not mode_paiement_code:
                erreur_lbl.set_text("Sélectionnez un mode de paiement comptable actif.")
                erreur_lbl.classes(remove="hidden")
                return
            mode_env_val = (
                ModeEnvironnementPaiement.test.value
                if staging
                else str(sel_mode_env.value or ModeEnvironnementPaiement.test.value)
            )
            bouton.disable()
            try:
                if en_edition and existant is not None:
                    await run_io(
                        partial(
                            modifier_configuration_paiement,
                            existant.id,
                            nom=champ_nom.value or "",
                            mode_environnement=mode_env_val,
                            mode_paiement_code=mode_paiement_code,
                            cle_secrete=champ_sk.value or None,
                            cle_publique=champ_pk.value or "",
                            webhook_secret=champ_wh.value or None,
                            effacer_webhook_secret=bool(case_effacer_wh.value) if case_effacer_wh else False,
                            tester_connexion=bool(case_tester.value),
                        )
                    )
                else:
                    await run_io(
                        partial(
                            creer_configuration_paiement,
                            fournisseur=str(sel_fournisseur.value or FournisseurPaiement.stripe.value),
                            nom=champ_nom.value or "",
                            mode_environnement=mode_env_val,
                            mode_paiement_code=mode_paiement_code,
                            cle_secrete=champ_sk.value or "",
                            cle_publique=champ_pk.value or None,
                            webhook_secret=champ_wh.value or None,
                            actif=True,
                            par_defaut=bool(case_defaut.value) if case_defaut else False,
                            tester_connexion=bool(case_tester.value),
                        )
                    )
            except (AccesPaiementAdminRefuse, ErreurPaiement) as erreur:
                erreur_lbl.set_text(str(erreur))
                erreur_lbl.classes(remove="hidden")
                bouton.enable()
                return
            dialogue.delete()
            ui.notify("Prestataire mis à jour." if en_edition else "Prestataire ajouté.", type="positive")
            await apres()

        with ui.row().classes("w-full justify-end gap-2 flex-wrap"):
            ui.button("Annuler", on_click=dialogue.delete).props("flat")
            bouton = ui.button("Enregistrer", on_click=valider).mark("btn-valider-psp")
    dialogue.open()


def _carte_modele_paiement(modele_initial: ModeleEmailPaiementContenu) -> None:
    type_m = TypeModeleEmailPaiement(str(modele_initial.type_modele))
    titre = _LIBELLES_MODELES.get(type_m, type_m.value)
    etat = {"personnalise": modele_initial.personnalise}

    def maj_badge() -> None:
        conteneur_badge.clear()
        with conteneur_badge:
            badge(
                "Personnalisé" if etat["personnalise"] else "Par défaut",
                "primary" if etat["personnalise"] else "ardoise",
            )
        btn_reset.set_visibility(bool(etat["personnalise"]))

    async def enregistrer() -> None:
        btn_save.disable()
        try:
            resultat = await run_io(
                enregistrer_modele_email_paiement,
                type_m,
                champ_sujet.value or "",
                champ_message.value or "",
            )
        except (AccesPaiementAdminRefuse, ErreurPaiement) as erreur:
            ui.notify(str(erreur), type="warning")
            return
        finally:
            btn_save.enable()
        champ_sujet.set_value(resultat.sujet)
        champ_message.set_value(resultat.message)
        etat["personnalise"] = resultat.personnalise
        maj_badge()
        ui.notify(f"Modèle « {titre} » enregistré.", type="positive")

    async def reinitialiser() -> None:
        btn_reset.disable()
        try:
            resultat = await run_io(reinitialiser_modele_email_paiement, type_m)
        except (AccesPaiementAdminRefuse, ErreurPaiement) as erreur:
            ui.notify(str(erreur), type="warning")
            return
        finally:
            btn_reset.enable()
        champ_sujet.set_value(resultat.sujet)
        champ_message.set_value(resultat.message)
        etat["personnalise"] = resultat.personnalise
        maj_badge()
        ui.notify(f"Modèle « {titre} » réinitialisé par défaut.", type="positive")

    with (
        ui.card()
        .props("flat bordered")
        .classes("w-full max-w-full min-w-0 rounded-lg px-3 sm:px-4 py-3 gap-3")
        .mark(f"carte-modele-paiement-{type_m.value}")
    ):
        with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
            ui.label(titre).classes("text-sm font-semibold")
            conteneur_badge = ui.element("span").mark(f"badge-modele-paiement-{type_m.value}")
        champ_sujet = (
            ui.input("Objet", value=modele_initial.sujet)
            .props("outlined dense")
            .classes("w-full")
            .mark(f"modele-paiement-sujet-{type_m.value}")
        )
        champ_message = (
            ui.textarea("Message", value=modele_initial.message)
            .props("rows=7 outlined dense")
            .classes("w-full")
            .mark(f"modele-paiement-message-{type_m.value}")
        )
        with ui.row().classes("w-full items-center gap-2 flex-wrap"):
            btn_save = ui.button("Enregistrer", icon="save", on_click=enregistrer).props("dense").mark(
                f"btn-enregistrer-modele-{type_m.value}"
            )
            btn_reset = ui.button(
                "Réinitialiser par défaut",
                icon="restart_alt",
                on_click=reinitialiser,
            ).props("flat dense").mark(f"btn-reinitialiser-modele-{type_m.value}")
        maj_badge()
