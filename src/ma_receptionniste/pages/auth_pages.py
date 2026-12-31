from collections.abc import Iterator
from contextlib import contextmanager

from nicegui import ui

from ma_receptionniste.auth import (
    CHEMIN_ADMIN_HOTELS,
    CHEMIN_CHOIX_HOTEL,
    CHEMIN_CONFIRMER_INSCRIPTION,
    CHEMIN_INSCRIPTION,
    CHEMIN_MOT_DE_PASSE_OUBLIE,
    CHEMIN_REINITIALISER_MOT_DE_PASSE,
    CHEMIN_VERROUILLAGE,
    MIN_PASSWORD_LENGTH,
    adresse_auth,
    authenticate,
    current_user,
    est_super_admin_courant,
    generation_navigateur,
    hotels_actifs_utilisateur,
    lire_session,
    login_user,
    logout_user,
    safe_redirect,
    selectionner_hotel,
)
from ma_receptionniste.chiffrement import est_deploiement_serveur
from ma_receptionniste.comptes import (
    TentativesBloquees,
    enregistrer_echec_login,
    reinitialiser_echecs_login,
    verifier_blocage_login,
)
from ma_receptionniste.db import get_session_globale
from ma_receptionniste.envoi_email import smtp_est_configure
from ma_receptionniste.models import Hotel, User
from ma_receptionniste.pages.composants.logo import logo_marque
from ma_receptionniste.pages.composants.releve import Releve
from ma_receptionniste.pages.layout import bandeau_staging, prefixe_titre_staging
from ma_receptionniste.reinitialisation_mdp import (
    ErreurReinitialisation,
    JetonReinitialisationInvalide,
    MotDePasseInvalide,
    consommer_reinitialisation_mot_de_passe,
    demander_reinitialisation_mot_de_passe,
    verifier_jeton_reinitialisation,
)
from ma_receptionniste.tenant import contexte_hotel, run_io

_CHEMINS_AUTH_EXCLUS_REDIRECT = {
    "/login",
    CHEMIN_VERROUILLAGE,
    CHEMIN_CHOIX_HOTEL,
    CHEMIN_MOT_DE_PASSE_OUBLIE,
    CHEMIN_REINITIALISER_MOT_DE_PASSE,
    CHEMIN_INSCRIPTION,
    CHEMIN_CONFIRMER_INSCRIPTION,
}


def _connecter(email: str, password: str) -> User | None:
    with get_session_globale() as session:
        user = authenticate(session, email, password)
        if user is not None:
            session.expunge(user)
        return user


def client_ip_courant() -> str:
    try:
        requete = ui.context.client.request
    except RuntimeError:
        return "inconnu"
    if requete.client and requete.client.host:
        return requete.client.host
    transmis = requete.headers.get("x-forwarded-for", "")
    if transmis:
        return transmis.split(",")[-1].strip() or "inconnu"
    return "inconnu"


@contextmanager
def carte_auth(titre: str, page: str) -> Iterator[None]:
    ui.page_title(f"{prefixe_titre_staging()}{page} · Ma Réceptionniste")
    ui.query("body").classes("bg-fond")
    ui.query(".nicegui-content").classes("p-0")
    with ui.column().classes("w-full min-h-[100dvh] items-center justify-center px-4 py-6"):
        with ui.column().classes("items-center gap-5 sm:gap-6 w-full max-w-[26rem]"):
            bandeau_staging()
            with ui.column().classes("items-center gap-2 text-center"):
                logo_marque(52).mark("logo-auth")
                with ui.column().classes("items-center gap-0 text-center"):
                    ui.label("Ma Réceptionniste").classes("text-2xl font-semibold text-primary")
                    ui.label("Gestion hôtelière").classes("text-sm text-ardoise tracking-wide")
            with ui.card().props("flat bordered").classes("w-full p-4 sm:p-6 gap-4 rounded-xl"):
                ui.label(titre).classes("text-base font-semibold")
                yield


def _cible_apres_auth(redirect_to: str, *, exclure_choix_hotel: bool = True) -> str:
    cible = safe_redirect(redirect_to)
    exclus = (
        _CHEMINS_AUTH_EXCLUS_REDIRECT
        if exclure_choix_hotel
        else _CHEMINS_AUTH_EXCLUS_REDIRECT - {CHEMIN_CHOIX_HOTEL}
    )
    if cible.split("?", 1)[0] in exclus:
        return "/"
    return cible


def destination_apres_login(user: User, hotels: list[Hotel], redirect_to: str) -> str:
    cible = _cible_apres_auth(redirect_to)
    if user.est_super_admin and (cible.startswith("/admin") or not hotels):
        return cible if cible.startswith("/admin") else CHEMIN_ADMIN_HOTELS
    if len(hotels) > 1:
        return adresse_auth(CHEMIN_CHOIX_HOTEL, cible)
    return cible


async def rediriger_si_connecte(redirect_to: str = "/") -> bool:
    etat = lire_session()
    user_courant = current_user(ignorer_echeance=True) if etat is not None else None
    if etat is not None and user_courant is not None:
        if etat.verrouillee:
            ui.navigate.to(adresse_auth(CHEMIN_VERROUILLAGE, redirect_to))
        else:
            hotels = await run_io(hotels_actifs_utilisateur, user_courant.id) if user_courant.id is not None else []
            ui.navigate.to(destination_apres_login(user_courant, hotels or [], redirect_to))
        return True
    if etat is not None:
        logout_user()
    return False


@ui.page("/login")
async def login(redirect_to: str = "/") -> None:
    redirect_to = safe_redirect(redirect_to)
    etat = lire_session()
    user_courant = current_user(ignorer_echeance=True) if etat is not None else None
    if etat is not None and user_courant is not None:
        if etat.verrouillee:
            ui.navigate.to(adresse_auth(CHEMIN_VERROUILLAGE, redirect_to))
        else:
            hotels = hotels_actifs_utilisateur(user_courant.id) if user_courant.id is not None else []
            ui.navigate.to(destination_apres_login(user_courant, hotels, redirect_to))
        return
    if etat is not None:
        logout_user()

    en_cours = False

    async def connexion() -> None:
        nonlocal en_cours
        if en_cours or lire_session() is not None:
            return
        generation = generation_navigateur()
        adresse_email = email.value or ""
        mot_de_passe = password.value or ""
        client_ip = client_ip_courant()
        en_cours = True
        try:
            try:
                await run_io(verifier_blocage_login, client_ip, adresse_email)
            except TentativesBloquees as erreur:
                ui.notify(str(erreur), type="negative")
                return

            compte = await run_io(_connecter, adresse_email, mot_de_passe)
            if generation_navigateur() != generation:
                return
            if compte is None:
                await run_io(enregistrer_echec_login, client_ip, adresse_email)
                ui.notify("Email ou mot de passe incorrect", type="negative")
                return

            await run_io(reinitialiser_echecs_login, client_ip, adresse_email)
            hotels = await run_io(hotels_actifs_utilisateur, compte.id) if compte.id is not None else []
            if not hotels and not compte.est_super_admin:
                ui.notify("Aucun hôtel actif associé à ce compte.", type="warning")
                return

            login_user(compte)
            ui.navigate.to(destination_apres_login(compte, hotels or [], redirect_to))
        finally:
            en_cours = False

    with carte_auth("Connexion", "Connexion"):
        email = ui.input("Email").props("type=email autofocus").classes("w-full").on("keydown.enter", connexion)
        password = (
            ui.input("Mot de passe", password=True, password_toggle_button=True)
            .classes("w-full")
            .on("keydown.enter", connexion)
        )
        ui.button("Se connecter", on_click=connexion).classes("w-full")
        with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
            ui.link("S'inscrire", CHEMIN_INSCRIPTION).classes(
                "text-xs text-primary no-underline hover:underline"
            ).mark("lien-inscription")
            ui.link("J'ai oublié mon mot de passe", CHEMIN_MOT_DE_PASSE_OUBLIE).classes(
                "text-xs text-primary no-underline hover:underline"
            ).mark("lien-mot-de-passe-oublie")


@ui.page(CHEMIN_MOT_DE_PASSE_OUBLIE)
async def mot_de_passe_oublie() -> None:
    if await rediriger_si_connecte("/"):
        return

    with carte_auth("Mot de passe oublié", "Mot de passe oublié"):
        if est_deploiement_serveur() and not smtp_est_configure():
            ui.label(
                "L'envoi automatique d'e-mails n'est pas activé sur ce serveur. "
                "Contactez un administrateur de votre établissement pour réinitialiser votre mot de passe."
            ).classes("text-sm text-ardoise")
            ui.button("Retour à la connexion", on_click=lambda: ui.navigate.to("/login")).props(
                "outline no-caps"
            ).classes("w-full")
            return

        en_cours = False
        conteneur = ui.column().classes("w-full gap-4")

        def afficher_confirmation() -> None:
            conteneur.clear()
            with conteneur:
                ui.label(
                    "Si un compte actif correspond à cette adresse, un e-mail contenant un lien "
                    "de réinitialisation vient d'être envoyé."
                ).classes("text-sm text-slate-700")
                if not smtp_est_configure():
                    ui.label(
                        "Mode développement : sans serveur SMTP configuré, "
                        "le lien figure dans les journaux du serveur."
                    ).classes("text-xs text-ardoise")
                ui.button("Retour à la connexion", on_click=lambda: ui.navigate.to("/login")).props(
                    "outline no-caps"
                ).classes("w-full")

        async def envoyer() -> None:
            nonlocal en_cours
            if en_cours or lire_session() is not None:
                return
            adresse = email.value or ""
            en_cours = True
            bouton.disable()
            try:
                await run_io(demander_reinitialisation_mot_de_passe, adresse, client_ip_courant())
            except TentativesBloquees as erreur:
                ui.notify(str(erreur), type="negative")
                return
            except ErreurReinitialisation as erreur:
                ui.notify(str(erreur), type="warning")
                return
            else:
                afficher_confirmation()
            finally:
                en_cours = False
                if not bouton.is_deleted:
                    bouton.enable()

        with conteneur:
            ui.label(
                "Saisissez votre adresse email. Si un compte actif y est associé, vous recevrez "
                "un lien temporaire pour définir un nouveau mot de passe."
            ).classes("text-sm text-ardoise")
            email = (
                ui.input("Email")
                .props("type=email autofocus autocomplete=email")
                .classes("w-full")
                .on("keydown.enter", envoyer)
            )
            bouton = (
                ui.button("Envoyer le lien de réinitialisation", on_click=envoyer)
                .props("no-caps")
                .classes("w-full")
                .mark("btn-envoyer-reinitialisation")
            )
            ui.link("Retour à la connexion", "/login").classes(
                "text-xs text-primary no-underline hover:underline self-center"
            )


@ui.page(CHEMIN_REINITIALISER_MOT_DE_PASSE)
async def reinitialiser_mot_de_passe(token: str = "") -> None:
    ui.run_javascript(f"window.history.replaceState(null, '', '{CHEMIN_REINITIALISER_MOT_DE_PASSE}')")
    client_ip = client_ip_courant()

    def afficher_lien_invalide(conteneur: ui.column, message: str) -> None:
        conteneur.clear()
        with conteneur:
            ui.label(message).classes("text-sm text-negative")
            ui.button(
                "Demander un nouveau lien",
                on_click=lambda: ui.navigate.to(CHEMIN_MOT_DE_PASSE_OUBLIE),
            ).props("no-caps").classes("w-full")
            ui.link("Retour à la connexion", "/login").classes(
                "text-xs text-primary no-underline hover:underline self-center"
            )

    with carte_auth("Définir un nouveau mot de passe", "Réinitialisation du mot de passe"):
        conteneur = ui.column().classes("w-full gap-4")
        try:
            info = await run_io(verifier_jeton_reinitialisation, token, client_ip)
        except TentativesBloquees as erreur:
            with conteneur:
                ui.label(str(erreur)).classes("text-sm text-negative")
                ui.link("Retour à la connexion", "/login").classes(
                    "text-xs text-primary no-underline hover:underline self-center"
                )
            return
        except JetonReinitialisationInvalide as erreur:
            afficher_lien_invalide(conteneur, str(erreur))
            return

        if info is None:
            afficher_lien_invalide(conteneur, "Ce lien de réinitialisation est invalide ou a expiré.")
            return

        en_cours = False

        async def valider() -> None:
            nonlocal en_cours
            if en_cours:
                return
            en_cours = True
            bouton.disable()
            try:
                utilisateur = await run_io(
                    consommer_reinitialisation_mot_de_passe,
                    token,
                    nouveau_mdp.value or "",
                    confirmation.value or "",
                    client_ip,
                )
            except TentativesBloquees as erreur:
                ui.notify(str(erreur), type="negative")
                return
            except MotDePasseInvalide as erreur:
                ui.notify(str(erreur), type="warning")
                return
            except JetonReinitialisationInvalide as erreur:
                afficher_lien_invalide(conteneur, str(erreur))
                return
            finally:
                en_cours = False
                if not bouton.is_deleted:
                    bouton.enable()

            etat_courant = lire_session()
            if etat_courant is not None and utilisateur is not None and etat_courant.user_id == utilisateur.id:
                logout_user()

            conteneur.clear()
            with conteneur:
                ui.label(
                    "Votre mot de passe a été enregistré. Toutes vos sessions précédentes ont été fermées."
                ).classes("text-sm text-positive")
                ui.button("Se connecter", on_click=lambda: ui.navigate.to("/login")).props("no-caps").classes(
                    "w-full"
                ).mark("btn-retour-connexion")

        with conteneur:
            ui.label(f"Compte : {info.email}").classes("text-sm text-ardoise break-all")
            nouveau_mdp = (
                ui.input("Nouveau mot de passe", password=True, password_toggle_button=True)
                .props("autofocus autocomplete=new-password")
                .classes("w-full")
                .on("keydown.enter", valider)
            )
            confirmation = (
                ui.input("Confirmer le mot de passe", password=True, password_toggle_button=True)
                .props("autocomplete=new-password")
                .classes("w-full")
                .on("keydown.enter", valider)
            )
            ui.label(f"Au moins {MIN_PASSWORD_LENGTH} caractères.").classes("text-xs text-ardoise")
            bouton = (
                ui.button("Enregistrer le nouveau mot de passe", on_click=valider)
                .props("no-caps")
                .classes("w-full")
                .mark("btn-valider-reinitialisation")
            )


@ui.page(CHEMIN_CHOIX_HOTEL)
async def choisir_hotel(redirect_to: str = "/") -> None:
    cible = _cible_apres_auth(redirect_to)
    etat = lire_session()
    user = current_user() if etat is not None else None
    if etat is None or user is None or user.id is None:
        logout_user()
        ui.navigate.to(adresse_auth("/login", cible))
        return

    hotels = await run_io(hotels_actifs_utilisateur, user.id) or []
    if not hotels:
        if user.est_super_admin:
            ui.navigate.to(CHEMIN_ADMIN_HOTELS)
            return
        logout_user()
        ui.navigate.to("/login")
        return

    def ouvrir(hotel: Hotel) -> None:
        selectionner_hotel(hotel)
        ui.navigate.to(cible)

    def deconnexion() -> None:
        logout_user()
        ui.navigate.to("/login")

    with carte_auth("Choisir un établissement", "Établissement"):
        ui.label(f"Connecté en tant que {user.nom}").classes("text-sm text-ardoise [overflow-wrap:anywhere]")
        with ui.column().classes("w-full gap-2 max-h-[45dvh] overflow-y-auto"):
            for hotel in hotels:
                libelle = f"{hotel.nom} (modèle)" if hotel.est_template else hotel.nom
                ui.button(libelle, icon="apartment", on_click=lambda h=hotel: ouvrir(h)).props(
                    "outline no-caps align=left"
                ).classes("w-full").mark(f"choisir-hotel-{hotel.slug}")
        with ui.row().classes("w-full items-center justify-between gap-2 pt-2 flex-wrap"):
            if est_super_admin_courant():
                ui.button(
                    "Console admin",
                    icon="admin_panel_settings",
                    on_click=lambda: ui.navigate.to(CHEMIN_ADMIN_HOTELS),
                ).props("flat no-caps")
            else:
                ui.space()
            ui.button("Se déconnecter", icon="logout", on_click=deconnexion).props("flat no-caps")


@ui.page(CHEMIN_VERROUILLAGE)
def page_verrouillee(redirect_to: str = "/") -> None:
    cible = _cible_apres_auth(redirect_to, exclure_choix_hotel=False)
    etat = lire_session()
    if etat is None or current_user(ignorer_echeance=True) is None or etat.hotel_id is None:
        logout_user()
        ui.navigate.to(adresse_auth("/login", cible))
    elif etat.verrouillee:
        with contexte_hotel(etat.hotel_id):
            ui.page_title("Session verrouillée · Ma Réceptionniste")
            Releve(etat, destination=cible).ouvrir()
    else:
        ui.navigate.to(cible)
