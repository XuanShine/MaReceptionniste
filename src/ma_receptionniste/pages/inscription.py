from __future__ import annotations

from nicegui import ui

from ma_receptionniste.auth import (
    CHEMIN_CONFIRMER_INSCRIPTION,
    CHEMIN_INSCRIPTION,
    MIN_PASSWORD_LENGTH,
    lire_session,
)
from ma_receptionniste.cache_redis import TentativesBloquees
from ma_receptionniste.envoi_email import smtp_est_configure
from ma_receptionniste.inscription import (
    ErreurInscription,
    JetonInscriptionInvalide,
    confirmer_inscription,
    demander_inscription,
    inscription_ouverte,
    verifier_inscription,
)
from ma_receptionniste.pages.auth_pages import carte_auth, client_ip_courant, rediriger_si_connecte
from ma_receptionniste.tenant import run_io


@ui.page(CHEMIN_INSCRIPTION)
async def page_inscription() -> None:
    if await rediriger_si_connecte("/"):
        return

    with carte_auth("Créer un compte", "Inscription"):
        if not inscription_ouverte():
            ui.label("Les inscriptions ne sont pas ouvertes pour le moment.").classes("text-sm text-ardoise")
            ui.button("Retour à la connexion", on_click=lambda: ui.navigate.to("/login")).props(
                "outline no-caps"
            ).classes("w-full")
            return

        conteneur = ui.column().classes("w-full gap-4")

        def afficher_confirmation() -> None:
            conteneur.clear()
            with conteneur:
                ui.label(
                    "Un e-mail vient de vous être envoyé. Ouvrez le lien qu'il contient pour terminer "
                    "votre inscription. Il est valable 24 heures."
                ).classes("text-sm text-slate-700")
                if not smtp_est_configure():
                    ui.label(
                        "Mode développement : sans serveur SMTP configuré, le lien figure dans les journaux du serveur."
                    ).classes("text-xs text-ardoise")
                ui.button("Retour à la connexion", on_click=lambda: ui.navigate.to("/login")).props(
                    "outline no-caps"
                ).classes("w-full")

        def afficher_employe() -> None:
            conteneur.clear()
            with conteneur:
                ui.label("Veuillez contacter votre manager pour avoir vos accès.").classes("text-sm text-slate-700")
                ui.button("Retour", icon="arrow_back", on_click=afficher_choix).props("outline no-caps").classes(
                    "w-full"
                )
                ui.link("Retour à la connexion", "/login").classes(
                    "text-xs text-primary no-underline hover:underline self-center"
                )

        def afficher_formulaire_gerant() -> None:
            conteneur.clear()
            en_cours = False

            async def envoyer() -> None:
                nonlocal en_cours
                if en_cours or lire_session() is not None:
                    return
                en_cours = True
                bouton.disable()
                try:
                    await run_io(
                        demander_inscription,
                        nom_hotel=champ_hotel.value or "",
                        nom=champ_nom.value or "",
                        email=champ_email.value or "",
                        client_ip=client_ip_courant(),
                    )
                except TentativesBloquees as erreur:
                    ui.notify(str(erreur), type="negative")
                    return
                except ErreurInscription as erreur:
                    ui.notify(str(erreur), type="warning")
                    return
                else:
                    afficher_confirmation()
                finally:
                    en_cours = False
                    if not bouton.is_deleted:
                        bouton.enable()

            with conteneur:
                champ_hotel = (
                    ui.input("Nom de l'hôtel")
                    .props("autofocus autocomplete=organization")
                    .classes("w-full")
                    .on("keydown.enter", envoyer)
                    .mark("inscription-hotel")
                )
                champ_nom = (
                    ui.input("Votre nom")
                    .props("autocomplete=name")
                    .classes("w-full")
                    .on("keydown.enter", envoyer)
                    .mark("inscription-nom")
                )
                champ_email = (
                    ui.input("Email")
                    .props("type=email autocomplete=email")
                    .classes("w-full")
                    .on("keydown.enter", envoyer)
                    .mark("inscription-email")
                )
                bouton = (
                    ui.button("Créer mon compte", on_click=envoyer)
                    .props("no-caps")
                    .classes("w-full")
                    .mark("btn-inscription")
                )
                ui.button("Retour", icon="arrow_back", on_click=afficher_choix).props("flat no-caps").classes("w-full")

        def afficher_choix() -> None:
            conteneur.clear()
            with conteneur:
                ui.label("Choisissez votre situation pour continuer.").classes("text-sm text-ardoise")
                ui.button(
                    "Je gère la réception d'un hôtel",
                    icon="hotel",
                    on_click=afficher_formulaire_gerant,
                ).props("no-caps").classes("w-full py-3").mark("choix-gerant")
                ui.button(
                    "Je suis employé",
                    icon="badge",
                    on_click=afficher_employe,
                ).props("outline no-caps").classes("w-full py-3").mark("choix-employe")
                ui.link("Retour à la connexion", "/login").classes(
                    "text-xs text-primary no-underline hover:underline self-center"
                )

        afficher_choix()


@ui.page(CHEMIN_CONFIRMER_INSCRIPTION)
async def page_confirmer_inscription(token: str = "") -> None:
    ui.run_javascript(f"window.history.replaceState(null, '', '{CHEMIN_CONFIRMER_INSCRIPTION}')")
    client_ip = client_ip_courant()

    def afficher_lien_invalide(conteneur: ui.column, message: str) -> None:
        conteneur.clear()
        with conteneur:
            ui.label(message).classes("text-sm text-negative")
            ui.button(
                "Recommencer l'inscription",
                on_click=lambda: ui.navigate.to(CHEMIN_INSCRIPTION),
            ).props("no-caps").classes("w-full")
            ui.link("Retour à la connexion", "/login").classes(
                "text-xs text-primary no-underline hover:underline self-center"
            )

    with carte_auth("Confirmer votre inscription", "Confirmation d'inscription"):
        conteneur = ui.column().classes("w-full gap-4")
        try:
            info = await run_io(verifier_inscription, token, client_ip)
        except TentativesBloquees as erreur:
            with conteneur:
                ui.label(str(erreur)).classes("text-sm text-negative")
                ui.link("Retour à la connexion", "/login").classes(
                    "text-xs text-primary no-underline hover:underline self-center"
                )
            return
        except JetonInscriptionInvalide as erreur:
            afficher_lien_invalide(conteneur, str(erreur))
            return

        if info is None:
            afficher_lien_invalide(
                conteneur,
                "Ce lien d'inscription est invalide, a déjà été utilisé ou a expiré.",
            )
            return

        en_cours = False

        async def confirmer() -> None:
            nonlocal en_cours
            if en_cours:
                return
            en_cours = True
            bouton.disable()
            try:
                await run_io(
                    confirmer_inscription,
                    token,
                    champ_mdp.value or "",
                    champ_confirmation.value or "",
                    client_ip,
                )
            except TentativesBloquees as erreur:
                ui.notify(str(erreur), type="negative")
                return
            except JetonInscriptionInvalide as erreur:
                afficher_lien_invalide(conteneur, str(erreur))
                return
            except ErreurInscription as erreur:
                ui.notify(str(erreur), type="warning")
                return
            finally:
                en_cours = False
                if not bouton.is_deleted:
                    bouton.enable()

            conteneur.clear()
            with conteneur:
                ui.label("Votre hôtel est créé.").classes("text-sm text-positive font-medium")
                ui.button("Se connecter", on_click=lambda: ui.navigate.to("/login")).props("no-caps").classes(
                    "w-full"
                ).mark("btn-se-connecter-inscription")

        with conteneur:
            ui.label(
                "Vérifiez vos informations puis choisissez votre mot de passe pour créer votre établissement et votre "
                "compte."
            ).classes("text-sm text-ardoise")
            with ui.column().classes("w-full gap-1 rounded-lg bg-slate-50 p-3 text-sm"):
                ui.label(f"Hôtel : {info.nom_hotel}").classes("font-medium [overflow-wrap:anywhere]")
                ui.label(f"Nom : {info.nom}").classes("text-slate-700 [overflow-wrap:anywhere]")
                ui.label(f"Email : {info.email}").classes("text-ardoise break-all")
            champ_mdp = (
                ui.input("Mot de passe", password=True, password_toggle_button=True)
                .props("autofocus autocomplete=new-password")
                .classes("w-full")
                .on("keydown.enter", confirmer)
                .mark("inscription-mdp")
            )
            champ_confirmation = (
                ui.input("Confirmer le mot de passe", password=True, password_toggle_button=True)
                .props("autocomplete=new-password")
                .classes("w-full")
                .on("keydown.enter", confirmer)
                .mark("inscription-confirmation")
            )
            ui.label(f"Au moins {MIN_PASSWORD_LENGTH} caractères.").classes("text-xs text-ardoise")
            bouton = (
                ui.button("Créer mon hôtel", on_click=confirmer)
                .props("no-caps")
                .classes("w-full")
                .mark("btn-confirmer-inscription")
            )
            ui.link("Retour à la connexion", "/login").classes(
                "text-xs text-primary no-underline hover:underline self-center"
            )
