from __future__ import annotations

from collections.abc import Callable

from fastapi.responses import HTMLResponse
from nicegui import ui

from ma_receptionniste.abonnements import ResumeAbonnement, resumer_abonnements
from ma_receptionniste.administration import (
    AccesSuperAdminRefuse,
    ErreurAdministration,
    MembreHotelAdmin,
    ResultatCreationHotel,
    ResumeHotelAdmin,
    creer_hotel_avec_admin,
    definir_hotel_actif,
    definir_hotel_template,
    initialiser_hotel_template,
    lister_hotels_admin,
    lister_membres_hotel_admin,
    ouvrir_hotel_template_super_admin,
    reinitialiser_mot_de_passe_par_super_admin,
    slugifier_hotel,
)
from ma_receptionniste.auth import (
    CHEMIN_ADMIN_HOTELS,
    CHEMIN_CHOIX_HOTEL,
    current_user,
    est_super_admin_courant,
    hotels_actifs_utilisateur,
    logout_user,
    selectionner_hotel,
)
from ma_receptionniste.compte_stancer import EtatCompteStancer, Vendeur, etat_compte_stancer
from ma_receptionniste.comptes_wubook import (
    EtatCleAdministrateur,
    enregistrer_cle_administrateur,
    etat_cle_administrateur,
    lister_comptes_wubook,
)
from ma_receptionniste.envoi_email import smtp_est_configure
from ma_receptionniste.models import (
    ActivationChannelManager,
    LiaisonWubook,
    ModeEnvironnementPaiement,
    StatutAbonnement,
)
from ma_receptionniste.page_erreur import reponse_acces_refuse
from ma_receptionniste.pages.composants.abonnement_admin import ouvrir_abonnement_admin
from ma_receptionniste.pages.composants.compte_stancer import afficher_carte_compte_stancer
from ma_receptionniste.pages.composants.liaison_wubook import ouvrir_liaison_wubook
from ma_receptionniste.pages.composants.logo import logo_marque
from ma_receptionniste.pages.layout import (
    afficher_lien_reinitialisation,
    badge,
    bandeau_staging,
    prefixe_titre_staging,
)
from ma_receptionniste.pages.theme import date_heure
from ma_receptionniste.tenant import run_io

_CARTE_DIALOGUE = "w-[36rem] max-w-[94vw] p-4 sm:p-5 gap-4"

_BADGES_LIAISON_WUBOOK: dict[LiaisonWubook, tuple[str, str]] = {
    LiaisonWubook.aucune: ("Sans Channel Manager", "ardoise"),
    LiaisonWubook.cle_api: ("Channel Manager : clé API", "positive"),
    LiaisonWubook.compte_adherent: ("Channel Manager : compte adhérent", "positive"),
}

_BADGES_RESUME_ABONNEMENT: dict[StatutAbonnement, tuple[str, str]] = {
    StatutAbonnement.en_attente_carte: ("En attente de carte", "ardoise"),
    StatutAbonnement.essai: ("Essai", "primary"),
    StatutAbonnement.actif: ("Abonné", "positive"),
    StatutAbonnement.impaye: ("Paiement refusé", "negative"),
    StatutAbonnement.resilie: ("Résilié", "ardoise"),
}


@ui.page(CHEMIN_ADMIN_HOTELS)
async def console_admin_hotels() -> HTMLResponse | None:
    if not est_super_admin_courant():
        return reponse_acces_refuse("Accès réservé au super-administrateur.")
    utilisateur = current_user()
    if utilisateur is None or utilisateur.id is None:
        return reponse_acces_refuse("Accès réservé au super-administrateur.")

    try:
        hotels = await run_io(lister_hotels_admin) or []
        resumes_abos = await run_io(resumer_abonnements) or {}
        etat_cle = await run_io(etat_cle_administrateur)
        etat_stancer = await run_io(etat_compte_stancer)
    except AccesSuperAdminRefuse as erreur:
        return reponse_acces_refuse(str(erreur))
    if etat_cle is None:
        etat_cle = EtatCleAdministrateur(enregistree=False, modifie_le=None)
    if etat_stancer is None:
        etat_stancer = EtatCompteStancer(enregistree=False, mode=None, modifie_le=None, vendeur=Vendeur())

    mes_hotels = await run_io(hotels_actifs_utilisateur, utilisateur.id) or []

    async def actualiser() -> None:
        try:
            nouveaux = await run_io(lister_hotels_admin) or []
            nouveaux_abos = await run_io(resumer_abonnements) or {}
        except AccesSuperAdminRefuse:
            ui.navigate.to("/login")
            return
        liste_hotels.refresh(nouveaux, nouveaux_abos)

    async def actualiser_cle() -> None:
        try:
            nouvel_etat = await run_io(etat_cle_administrateur)
        except AccesSuperAdminRefuse:
            ui.navigate.to("/login")
            return
        if nouvel_etat is not None:
            carte_cle_administrateur.refresh(nouvel_etat)

    async def actualiser_stancer() -> None:
        try:
            nouvel_etat = await run_io(etat_compte_stancer)
        except AccesSuperAdminRefuse:
            ui.navigate.to("/login")
            return
        if nouvel_etat is not None:
            carte_stancer.refresh(nouvel_etat)

    async def init_template() -> None:
        try:
            hotel = await run_io(initialiser_hotel_template, utilisateur.id, copier_storage=True)
        except ErreurAdministration as erreur:
            ui.notify(str(erreur), type="negative")
            return
        if hotel is not None:
            ui.notify(f"Hôtel modèle prêt : {hotel.nom}", type="positive")
        await actualiser()

    async def ouvrir_modele(hotel_id: int) -> None:
        try:
            hotel = await run_io(ouvrir_hotel_template_super_admin, hotel_id, selectionner_session=False)
        except ErreurAdministration as erreur:
            ui.notify(str(erreur), type="negative")
            return
        if hotel is not None:
            selectionner_hotel(hotel)
            ui.navigate.to("/")

    def deconnecter() -> None:
        logout_user()
        ui.navigate.to("/login")

    @ui.refreshable
    def carte_cle_administrateur(etat: EtatCleAdministrateur) -> None:
        with (
            ui.card()
            .props("flat bordered")
            .classes("w-full max-w-full min-w-0 p-3 sm:p-4 gap-3")
            .mark("compte-administrateur-wubook")
        ):
            with ui.row().classes("w-full items-center justify-between gap-3 flex-wrap"):
                with ui.column().classes("gap-0.5 flex-1 min-w-0"):
                    with ui.row().classes("items-center gap-2 flex-wrap"):
                        ui.label("Compte administrateur Channel Manager").classes("text-base font-semibold")
                        badge(
                            "Clé enregistrée" if etat.enregistree else "Aucune clé",
                            "positive" if etat.enregistree else "ardoise",
                        )
                    if etat.enregistree and etat.modifie_le is not None:
                        ui.label(f"Enregistrée le {date_heure(etat.modifie_le)}").classes("text-xs text-ardoise")
                with ui.row().classes("items-center gap-2 flex-wrap"):
                    if etat.enregistree:
                        bouton_tester = (
                            ui.button("Tester la clé", icon="verified")
                            .props("outline no-caps")
                            .mark("tester-cle-administrateur")
                        )

                        async def tester_cle() -> None:
                            client = bouton_tester.client
                            bouton_tester.props("loading")
                            try:
                                comptes = await run_io(lister_comptes_wubook)
                            except ErreurAdministration as erreur:
                                with client:
                                    ui.notify(str(erreur), type="negative")
                                return
                            finally:
                                if not bouton_tester.is_deleted:
                                    bouton_tester.props(remove="loading")
                            if comptes is None:
                                return
                            nb = len(comptes)
                            if nb == 0:
                                message = "Clé valide : aucun compte pour l'instant."
                            elif nb == 1:
                                message = "Clé valide : 1 compte."
                            else:
                                message = f"Clé valide : {nb} comptes."
                            with client:
                                ui.notify(message, type="positive")

                        bouton_tester.on_click(tester_cle)

                    ui.button(
                        "Remplacer la clé" if etat.enregistree else "Enregistrer la clé",
                        icon="key",
                        on_click=lambda e=etat: _ouvrir_dialogue_cle_administrateur(e.enregistree, actualiser_cle),
                    ).props("outline no-caps").mark("modifier-cle-administrateur")

    @ui.refreshable
    def carte_stancer(etat: EtatCompteStancer) -> None:
        afficher_carte_compte_stancer(etat, actualiser_stancer)

    @ui.refreshable
    def liste_hotels(items: list[ResumeHotelAdmin], abos: dict[int, ResumeAbonnement]) -> None:
        with ui.column().classes("w-full gap-3"):
            if not items:
                with ui.card().props("flat bordered").classes("w-full p-6 items-center gap-2 text-ardoise"):
                    ui.label("Aucun hôtel enregistré pour le moment.").classes("text-sm")
                    ui.label(
                        "Initialisez l'hôtel modèle ou créez votre premier établissement ci-dessus."
                    ).classes("text-xs")
                return
            for h in items:
                abo = abos.get(h.id)
                with (
                    ui.card()
                    .props("flat bordered")
                    .classes("w-full max-w-full min-w-0 p-3 sm:p-4 gap-3")
                    .mark(f"hotel-admin-{h.slug}")
                ):
                    with ui.row().classes("w-full items-center justify-between gap-3 flex-wrap"):
                        with ui.column().classes("gap-0.5 flex-1 min-w-0"):
                            with ui.row().classes("items-center gap-2 flex-wrap"):
                                ui.label(h.nom).classes("text-base font-semibold [overflow-wrap:anywhere]")
                                if h.est_template:
                                    badge("Modèle (template)", "primary")
                                badge("Actif" if h.actif else "Inactif", "positive" if h.actif else "ardoise")
                                if h.api_active:
                                    badge("API active", "positive")
                                badge(*_BADGES_LIAISON_WUBOOK[h.liaison_wubook])
                                if abo is not None:
                                    libelle_abo, couleur_abo = _BADGES_RESUME_ABONNEMENT[abo.statut]
                                    if abo.mode == ModeEnvironnementPaiement.test:
                                        libelle_abo = f"{libelle_abo} · test"
                                    badge(libelle_abo, couleur_abo)
                                    if abo.activation == ActivationChannelManager.a_verifier:
                                        badge("Channel Manager à vérifier", "warning")
                                    if abo.installation_a_faire:
                                        badge("Installation à faire", "warning")
                            ui.label(
                                f"slug: {h.slug} · {h.nb_utilisateurs} compte(s) · "
                                f"{h.timezone} · {h.devise} · taxe {h.taxe_sejour_centimes / 100:.2f} €"
                            ).classes("text-xs text-ardoise [overflow-wrap:anywhere]")
                        with ui.row().classes("items-center gap-2 flex-wrap"):
                            if h.est_template and h.actif:
                                ui.button(
                                    "Ouvrir le modèle",
                                    icon="open_in_new",
                                    on_click=lambda hid=h.id: ouvrir_modele(hid),
                                ).props("outline no-caps").mark(f"ouvrir-modele-{h.slug}")
                            if abo is not None:
                                ui.button(
                                    "Abonnement",
                                    icon="workspace_premium",
                                    on_click=lambda hotel=h: ouvrir_abonnement_admin(hotel),
                                ).props("flat no-caps").mark(f"abonnement-{h.slug}")
                            ui.button(
                                "Membres",
                                icon="group",
                                on_click=lambda hotel=h: _afficher_membres(hotel),
                            ).props("flat no-caps").mark(f"membres-{h.slug}")
                            ui.button(
                                "Channel Manager",
                                icon="sync_alt",
                                on_click=lambda hotel=h: ouvrir_liaison_wubook(hotel, actualiser),
                            ).props("flat no-caps").mark(f"wubook-{h.slug}")
                            ui.button(
                                "Retirer modèle" if h.est_template else "Définir modèle",
                                on_click=lambda hotel=h: _confirmer_action_hotel(
                                    (
                                        "Retirer le statut modèle de "
                                        if hotel.est_template
                                        else "Définir comme modèle "
                                    )
                                    + hotel.nom,
                                    lambda mdp, hotel=hotel: definir_hotel_template(
                                        hotel.id, not hotel.est_template, mot_de_passe_super_admin=mdp
                                    ),
                                    actualiser,
                                    "Statut modèle mis à jour",
                                ),
                            ).props("flat no-caps").mark(f"toggle-template-{h.slug}")
                            ui.button(
                                "Désactiver" if h.actif else "Réactiver",
                                color="negative" if h.actif else "positive",
                                on_click=lambda hotel=h: _confirmer_action_hotel(
                                    f"{'Désactiver' if hotel.actif else 'Réactiver'} {hotel.nom}",
                                    lambda mdp, hotel=hotel: definir_hotel_actif(
                                        hotel.id, not hotel.actif, mot_de_passe_super_admin=mdp
                                    ),
                                    actualiser,
                                    "État de l'hôtel mis à jour",
                                ),
                            ).props("flat no-caps").mark(f"toggle-actif-{h.slug}")

    ui.page_title(f"{prefixe_titre_staging()}Administration plateforme · Ma Réceptionniste")
    ui.query("body").classes("bg-fond")
    ui.query(".nicegui-content").classes("page-admin-hotels")
    with ui.column().classes("w-full max-w-[1200px] mx-auto px-2 sm:px-6 py-3 sm:py-6 gap-4 sm:gap-5 min-w-0"):
        bandeau_staging()
        with ui.row().classes("w-full items-center justify-between gap-3 flex-wrap"):
            with ui.row().classes("items-center gap-3 min-w-0"):
                logo_marque(40).mark("logo-admin")
                with ui.column().classes("gap-0 min-w-0"):
                    ui.label("Administration de la plateforme").classes("text-xl sm:text-2xl font-semibold")
                    ui.label(f"Super-administrateur : {utilisateur.nom} ({utilisateur.email})").classes(
                        "text-sm text-ardoise break-all"
                    )
            with ui.row().classes("items-center gap-2 flex-wrap"):
                if mes_hotels:
                    ui.button(
                        "Choisir un hôtel",
                        icon="apartment",
                        on_click=lambda: ui.navigate.to(CHEMIN_CHOIX_HOTEL),
                    ).props("outline no-caps")
                ui.button("Se déconnecter", icon="logout", on_click=deconnecter).props("flat no-caps")

        with ui.row().classes("w-full items-center gap-3 flex-wrap"):
            ui.button(
                "Créer un hôtel",
                icon="add_business",
                on_click=lambda: _ouvrir_dialogue_creation(actualiser),
            ).props("no-caps").mark("btn-creer-hotel")
            ui.button(
                "Initialiser l'hôtel modèle",
                icon="auto_awesome",
                on_click=init_template,
            ).props("outline no-caps").mark("btn-init-template")

        carte_cle_administrateur(etat_cle)
        carte_stancer(etat_stancer)
        liste_hotels(hotels, resumes_abos)
    return None


async def _afficher_membres(hotel: ResumeHotelAdmin) -> None:
    try:
        membres = await run_io(lister_membres_hotel_admin, hotel.id) or []
    except ErreurAdministration as erreur:
        ui.notify(str(erreur), type="negative")
        return

    with ui.dialog() as dialogue, ui.card().classes(_CARTE_DIALOGUE):
        ui.label(f"Comptes de {hotel.nom}").classes("text-lg font-semibold")
        if not membres:
            ui.label("Aucun compte rattaché à cet hôtel.").classes("text-sm text-ardoise")
        else:
            with ui.column().classes("w-full gap-2 max-h-[50dvh] overflow-y-auto"):
                for m in membres:
                    with ui.row().classes(
                        "w-full items-center justify-between gap-2 py-1.5 flex-wrap border-b border-slate-100"
                    ):
                        with ui.column().classes("gap-0 flex-1 min-w-0"):
                            ui.label(m.nom).classes("text-sm font-semibold [overflow-wrap:anywhere]")
                            ui.label(m.email).classes("text-xs text-ardoise break-all")
                        with ui.row().classes("items-center gap-1 flex-wrap"):
                            badge("Hôtelier admin" if m.est_admin else "Employé", "ardoise")
                            badge("Actif" if m.actif else "Inactif", "positive" if m.actif else "ardoise")
                            if m.actif:
                                ui.button(
                                    "Réinitialiser MDP",
                                    on_click=lambda membre=m: _ouvrir_dialogue_reinitialisation_super_admin(membre),
                                ).props("flat dense no-caps").mark(f"admin-reset-mdp-{m.user_id}")
        with ui.row().classes("w-full justify-end gap-2 flex-wrap"):
            ui.button("Fermer", on_click=dialogue.delete).props("flat no-caps")
    dialogue.open()


def _ouvrir_dialogue_reinitialisation_super_admin(membre: MembreHotelAdmin) -> None:
    smtp_actif = smtp_est_configure()
    with ui.dialog().props("persistent") as dialogue, ui.card().classes(_CARTE_DIALOGUE):
        ui.label(f"Réinitialiser le mot de passe de {membre.nom}").classes("text-lg font-semibold")
        ui.label(membre.email).classes("text-xs text-ardoise break-all")

        selecteur_mode: ui.radio | None = None
        if smtp_actif:
            selecteur_mode = ui.radio(
                {
                    "email": "Envoyer le lien par e-mail",
                    "lien": "Générer un lien temporaire à copier",
                },
                value="email",
            ).classes("w-full")
        else:
            ui.label(
                "Générez un lien temporaire (valable 60 minutes, à usage unique) à transmettre à cet utilisateur."
            ).classes("text-sm text-ardoise")

        mot_de_passe = (
            ui.input("Votre mot de passe super-admin", password=True)
            .props("autocomplete=current-password")
            .classes("w-full")
            .mark("admin-reset-mdp-confirm")
        )

        async def valider() -> None:
            client = dialogue.client
            envoyer_par_email = False if selecteur_mode is None else selecteur_mode.value == "email"
            try:
                resultat = await run_io(
                    reinitialiser_mot_de_passe_par_super_admin,
                    membre.user_id,
                    envoyer_email=envoyer_par_email,
                    mot_de_passe_super_admin=mot_de_passe.value or "",
                )
            except ErreurAdministration as erreur:
                mot_de_passe.value = ""
                ui.notify(str(erreur), type="negative")
                return
            if resultat is None:
                return
            with client:
                dialogue.delete()
                if resultat.email_envoye:
                    ui.notify(f"E-mail de réinitialisation envoyé à {resultat.email}.", type="positive")
                else:
                    afficher_lien_reinitialisation(resultat)

        mot_de_passe.on("keydown.enter", valider)
        with ui.row().classes("w-full justify-end gap-2 flex-wrap"):
            ui.button("Annuler", on_click=dialogue.delete).props("flat no-caps")
            ui.button("Confirmer", on_click=valider).props("no-caps").mark("admin-reset-mdp-valider")
    dialogue.open()


def _ouvrir_dialogue_cle_administrateur(
    deja_enregistree: bool,
    actualiser: Callable[[], object],
) -> None:
    titre = (
        "Remplacer la clé du compte administrateur Channel Manager"
        if deja_enregistree
        else "Enregistrer la clé du compte administrateur Channel Manager"
    )
    with ui.dialog().props("persistent") as dialogue, ui.card().classes(_CARTE_DIALOGUE):
        ui.label(titre).classes("text-lg font-semibold")
        cle_api = (
            ui.input("Clé API du compte administrateur", password=True)
            .props("autocomplete=off")
            .classes("w-full")
            .mark("cle-administrateur")
        )
        mot_de_passe = (
            ui.input("Votre mot de passe super-admin", password=True)
            .props("autocomplete=current-password")
            .classes("w-full")
            .mark("cle-administrateur-mdp")
        )

        async def valider() -> None:
            client = dialogue.client
            try:
                await run_io(
                    enregistrer_cle_administrateur,
                    cle_api.value or "",
                    mot_de_passe_super_admin=mot_de_passe.value or "",
                )
            except ErreurAdministration as erreur:
                if not client.is_deleted:
                    with client:
                        if not mot_de_passe.is_deleted:
                            mot_de_passe.value = ""
                        ui.notify(str(erreur), type="negative")
                return
            if client.is_deleted:
                return
            with client:
                res = actualiser()
                if hasattr(res, "__await__"):
                    await res
                if not dialogue.is_deleted:
                    dialogue.delete()
                if not client.is_deleted:
                    ui.notify("Clé du compte administrateur Channel Manager enregistrée.", type="positive")

        mot_de_passe.on("keydown.enter", valider)
        with ui.row().classes("w-full justify-end gap-2 flex-wrap"):
            ui.button("Annuler", on_click=dialogue.delete).props("flat no-caps")
            ui.button("Enregistrer", on_click=valider).props("no-caps").mark("cle-administrateur-valider")
    dialogue.open()


def _confirmer_action_hotel(
    titre: str,
    operation: Callable[[str], None],
    actualiser: Callable[[], object],
    succes: str,
) -> None:
    with ui.dialog() as dialogue, ui.card().classes(_CARTE_DIALOGUE):
        ui.label(titre).classes("text-lg font-semibold")
        mot_de_passe = ui.input("Votre mot de passe super-admin", password=True).classes("w-full")

        async def valider() -> None:
            try:
                await run_io(operation, mot_de_passe.value or "")
            except ErreurAdministration as erreur:
                ui.notify(str(erreur), type="negative")
                return
            dialogue.delete()
            ui.notify(succes, type="positive")
            res = actualiser()
            if hasattr(res, "__await__"):
                await res

        with ui.row().classes("w-full justify-end gap-2 flex-wrap"):
            ui.button("Annuler", on_click=dialogue.delete).props("flat no-caps")
            ui.button("Confirmer", on_click=valider).props("no-caps")
    dialogue.open()


async def _ouvrir_dialogue_creation(actualiser: Callable[[], object]) -> None:
    hotels = await run_io(lister_hotels_admin) or []
    templates = [h for h in hotels if h.est_template]
    options_modele: dict[int | str, str] = {"": "Aucun (hôtel vierge)"}
    for h in templates:
        options_modele[h.id] = f"{h.nom} (modèle · {h.slug})"
    for h in hotels:
        if not h.est_template:
            options_modele[h.id] = f"{h.nom} ({h.slug})"
    modele_par_defaut: int | str = templates[0].id if templates else ""

    with ui.dialog() as dialogue, ui.card().classes(_CARTE_DIALOGUE):
        ui.label("Créer un établissement isolé").classes("text-lg font-semibold")
        slug_personnalise = False

        nom = ui.input("Nom de l'hôtel").classes("w-full").mark("admin-nom-hotel")
        slug = ui.input("Identifiant URL (slug)").classes("w-full").mark("admin-slug-hotel")

        def sur_nom_change(evenement) -> None:
            if not slug_personnalise:
                slug.set_value(slugifier_hotel(evenement.value or ""))

        def sur_slug_change(evenement) -> None:
            nonlocal slug_personnalise
            brut = (evenement.value or "").strip()
            slug_personnalise = bool(brut and brut != slugifier_hotel(nom.value or ""))

        nom.on_value_change(sur_nom_change)
        slug.on_value_change(sur_slug_change)

        with ui.element("div").classes("w-full grid grid-cols-1 sm:grid-cols-12 gap-2"):
            timezone = ui.input("Fuseau horaire", value="Europe/Paris").classes("w-full min-w-0 sm:col-span-6")
            devise = ui.input("Devise", value="EUR").classes("w-full min-w-0 sm:col-span-2")
            taxe_euros = (
                ui.number("Taxe séjour (€)", value=2.0, min=0, step=0.1, format="%.2f")
                .classes("w-full min-w-0 sm:col-span-4")
            )

        ui.separator()
        ui.label("Compte hôtelier administrateur").classes("text-sm font-semibold")
        admin_nom = ui.input("Nom complet de l'hôtelier").classes("w-full").mark("admin-hotelier-nom")
        admin_email = ui.input("Email de l'hôtelier").props("type=email").classes("w-full").mark("admin-hotelier-email")
        admin_mdp = ui.input("Mot de passe initial de l'hôtelier", password=True).classes("w-full").mark(
            "admin-hotelier-mdp"
        )

        ui.separator()
        modele = ui.select(options_modele, value=modele_par_defaut, label="Modèle à cloner").classes("w-full")
        with ui.column().classes("w-full gap-1") as bloc_clonage:
            copier_catalogue = ui.checkbox("Copier chambres, produits, étiquettes et événements", value=True)
            copier_reservations = ui.checkbox(
                "Copier clients et réservations d'exemple (dates décalées)", value=True
            )
            copier_utilisateurs = ui.checkbox("Copier les employés du modèle", value=True)
            mdp_employes = ui.input(
                "Mot de passe commun des employés copiés (optionnel, aléatoire si vide)",
                password=True,
            ).classes("w-full")

        est_template = ui.checkbox("Marquer ce nouvel hôtel comme modèle (template)", value=False)
        mdp_super_admin = ui.input("Votre mot de passe super-admin", password=True).classes("w-full").mark(
            "admin-confirm-mdp"
        )

        def maj_visibilite_clonage() -> None:
            bloc_clonage.set_visibility(isinstance(modele.value, int))

        modele.on_value_change(lambda _: maj_visibilite_clonage())
        maj_visibilite_clonage()

        async def creer() -> None:
            template_id = modele.value if isinstance(modele.value, int) else None
            taxe_centimes = max(0, round(float(taxe_euros.value or 0) * 100))
            mdp_emp = (mdp_employes.value or "").strip() or None
            try:
                resultat = await run_io(
                    creer_hotel_avec_admin,
                    nom=nom.value or "",
                    slug=slug.value or "",
                    admin_email=admin_email.value or "",
                    admin_nom=admin_nom.value or "",
                    admin_mot_de_passe=admin_mdp.value or "",
                    timezone=timezone.value or "Europe/Paris",
                    devise=devise.value or "EUR",
                    taxe_sejour_centimes=taxe_centimes,
                    template_hotel_id=template_id,
                    copier_catalogue=bool(copier_catalogue.value),
                    copier_reservations=bool(copier_reservations.value and copier_catalogue.value),
                    copier_utilisateurs=bool(copier_utilisateurs.value),
                    mot_de_passe_employes=mdp_emp,
                    est_template=bool(est_template.value),
                    mot_de_passe_super_admin=mdp_super_admin.value or "",
                )
            except ErreurAdministration as erreur:
                ui.notify(str(erreur), type="negative")
                return
            parent_slot = dialogue.parent_slot
            dialogue.delete()
            ui.notify(f"Hôtel « {resultat.hotel.nom} » créé.", type="positive")
            res = actualiser()
            if hasattr(res, "__await__"):
                await res
            if parent_slot is not None:
                with parent_slot:
                    _afficher_identifiants_crees(resultat)
            else:
                _afficher_identifiants_crees(resultat)

        with ui.row().classes("w-full justify-end gap-2 flex-wrap"):
            ui.button("Annuler", on_click=dialogue.delete).props("flat no-caps")
            ui.button("Créer l'hôtel", on_click=creer).props("no-caps").mark("admin-valider-creation")

    dialogue.open()


def _afficher_identifiants_crees(resultat: ResultatCreationHotel) -> None:
    with ui.dialog() as dialogue, ui.card().classes(_CARTE_DIALOGUE):
        ui.label(f"Établissement prêt : {resultat.hotel.nom}").classes("text-lg font-semibold [overflow-wrap:anywhere]")
        ui.label(f"Slug : {resultat.hotel.slug} · UUID : {resultat.hotel.uuid}").classes(
            "text-xs text-ardoise break-all"
        )
        ui.label(
            f"Compte hôtelier admin : {resultat.admin.nom} — {resultat.admin.email}"
        ).classes("text-sm font-medium [overflow-wrap:anywhere]")
        if resultat.employes_crees:
            ui.label("Employés copiés (notez ces mots de passe initiaux) :").classes("text-sm font-semibold pt-2")
            with ui.column().classes("w-full gap-1 max-h-[35dvh] overflow-y-auto"):
                for emp in resultat.employes_crees:
                    ui.label(f"• {emp.nom} : {emp.email} / {emp.mot_de_passe}").classes("text-xs font-mono break-all")
        with ui.row().classes("w-full justify-end"):
            ui.button("Fermer", on_click=dialogue.delete).props("no-caps")
    dialogue.open()
