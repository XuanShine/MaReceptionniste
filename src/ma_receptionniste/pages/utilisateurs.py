from collections.abc import Awaitable, Callable
from typing import Any

from fastapi.responses import HTMLResponse
from nicegui import ui

from ma_receptionniste.comptes import (
    AccesUtilisateursRefuse,
    CompteUtilisateur,
    ErreurCompte,
    creer_compte,
    definir_compte_actif,
    lister_comptes,
    modifier_email,
    modifier_pin,
    promouvoir_administrateur,
    reinitialiser_mot_de_passe_par_admin,
)
from ma_receptionniste.envoi_email import smtp_est_configure
from ma_receptionniste.page_erreur import reponse_acces_refuse
from ma_receptionniste.pages.layout import CHEMIN_UTILISATEURS, afficher_lien_reinitialisation, badge, page
from ma_receptionniste.reinitialisation_mdp import ResultatEmissionReinitialisation
from ma_receptionniste.tenant import run_io

_CARTE_DIALOGUE = "w-[28rem] max-w-full p-4 sm:p-5 gap-4"


@ui.page(CHEMIN_UTILISATEURS)
async def utilisateurs() -> HTMLResponse | None:
    try:
        comptes = await run_io(lister_comptes) or []
    except AccesUtilisateursRefuse as erreur:
        return reponse_acces_refuse(str(erreur))

    async def actualiser() -> None:
        try:
            nouveaux = await run_io(lister_comptes) or []
        except AccesUtilisateursRefuse:
            ui.navigate.to("/login")
            return
        liste.refresh(nouveaux)

    @ui.refreshable
    def liste(comptes: list[CompteUtilisateur]) -> None:
        with ui.card().props("flat bordered").classes(
            "w-full max-w-full min-w-0 rounded-lg p-0 gap-0 divide-y divide-slate-100 overflow-hidden"
        ):
            for compte in comptes:
                with (
                    ui.row()
                    .classes("w-full items-center justify-between gap-3 px-3 sm:px-4 py-3 flex-wrap")
                    .mark(f"utilisateur-{compte.id}")
                ):
                    with ui.row().classes("items-center gap-3 flex-1 min-w-[min(14rem,100%)] flex-wrap"):
                        with ui.column().classes("flex-1 gap-0 min-w-[min(12rem,100%)]"):
                            ui.label(compte.nom).classes("font-semibold [overflow-wrap:anywhere]")
                            ui.label(compte.email).classes("text-sm text-ardoise break-all")
                        with ui.row().classes("items-center gap-1.5 flex-wrap"):
                            badge("Administrateur" if compte.est_admin else "Personnel", "ardoise")
                            badge("Actif" if compte.actif else "Inactif", "positive" if compte.actif else "ardoise")
                            badge("PIN configuré" if compte.pin_configure else "Sans PIN", "ardoise")
                    with ui.row().classes("items-center gap-1 flex-wrap ml-auto"):
                        if compte.email_modifiable:
                            ui.button(
                                "Modifier l'email",
                                on_click=lambda compte=compte: _modifier_email(compte, actualiser),
                            ).props("flat dense")
                        ui.button(
                            "Modifier le PIN" if compte.pin_configure else "Définir un PIN",
                            on_click=lambda compte=compte: _modifier_pin(compte, actualiser),
                        ).props("flat dense")
                        if compte.actif and not compte.est_super_admin:
                            ui.button(
                                "Réinitialiser le mot de passe",
                                on_click=lambda compte=compte: _reinitialiser_mdp(compte, actualiser),
                            ).props("flat dense").mark(f"reinitialiser-mdp-{compte.id}")
                        if compte.actif and not compte.est_admin:
                            ui.button(
                                "Promouvoir administrateur",
                                on_click=lambda compte=compte: _promouvoir_admin(compte, actualiser),
                            ).props("flat dense").mark(f"promouvoir-admin-{compte.id}")
                        ui.button(
                            "Désactiver" if compte.actif else "Réactiver",
                            on_click=lambda compte=compte: _changer_etat(compte, actualiser),
                        ).props("flat dense")

    with page(CHEMIN_UTILISATEURS, "Utilisateurs", responsive=True):
        ui.button("Créer un compte", icon="person_add", on_click=lambda: _creer(actualiser)).classes(
            "w-full sm:w-auto self-start"
        )
        liste(comptes)
    return None


def _confirmer(
    dialogue: ui.dialog,
    libelle: str,
    operation: Callable[[str], Any],
    actualiser: Callable[[], Awaitable[None]],
    succes: str,
    *,
    apres_succes: Callable[[Any], None] | None = None,
) -> None:
    mot_de_passe = ui.input("Votre mot de passe complet", password=True).props("autocomplete=current-password")
    mot_de_passe.classes("w-full")

    async def valider() -> None:
        client = dialogue.client
        try:
            resultat = await run_io(operation, mot_de_passe.value or "")
        except ErreurCompte as erreur:
            mot_de_passe.value = ""
            ui.notify(str(erreur), type="negative")
            return
        with client:
            dialogue.delete()
            if apres_succes is not None:
                apres_succes(resultat)
            else:
                ui.notify(succes, type="positive")
            await actualiser()

    mot_de_passe.on("keydown.enter", valider)
    with ui.row().classes("w-full justify-end gap-2 flex-wrap"):
        ui.button("Annuler", on_click=dialogue.delete).props("flat")
        ui.button(libelle, on_click=valider).mark("confirmer-operation-compte")


def _creer(actualiser: Callable[[], Awaitable[None]]) -> None:
    with ui.dialog().props("persistent") as dialogue, ui.card().classes(_CARTE_DIALOGUE):
        ui.label("Créer un compte").classes("text-base font-semibold")
        nom = ui.input("Nom").props("autofocus").classes("w-full")
        email = ui.input("Email").props("type=email").classes("w-full")
        mot_de_passe = ui.input("Mot de passe du nouveau compte", password=True)
        mot_de_passe.props("autocomplete=new-password").classes("w-full")
        confirmation = ui.input("Confirmer le mot de passe du nouveau compte", password=True)
        confirmation.props("autocomplete=new-password").classes("w-full")
        pin = ui.input("Code PIN (facultatif)", password=True).props("inputmode=numeric").classes("w-full")

        def creer(secret: str) -> None:
            if mot_de_passe.value != confirmation.value:
                raise ErreurCompte("Les mots de passe du nouveau compte ne correspondent pas.")
            creer_compte(email.value, nom.value, mot_de_passe.value, pin.value, mot_de_passe_admin=secret)

        _confirmer(dialogue, "Créer", creer, actualiser, "Compte créé.")
    dialogue.open()


def _modifier_email(compte: CompteUtilisateur, actualiser: Callable[[], Awaitable[None]]) -> None:
    with ui.dialog().props("persistent") as dialogue, ui.card().classes(_CARTE_DIALOGUE):
        ui.label(f"Email de {compte.nom}").classes("text-base font-semibold [overflow-wrap:anywhere]")
        email = (
            ui.input("Nouvel email", value=compte.email)
            .props("type=email autofocus autocomplete=email")
            .classes("w-full")
        )

        def modifier(secret: str) -> None:
            modifier_email(compte.id, email.value or "", mot_de_passe_admin=secret)

        _confirmer(dialogue, "Enregistrer", modifier, actualiser, "Email mis à jour.")
    dialogue.open()


def _modifier_pin(compte: CompteUtilisateur, actualiser: Callable[[], Awaitable[None]]) -> None:
    with ui.dialog().props("persistent") as dialogue, ui.card().classes(_CARTE_DIALOGUE):
        ui.label(f"Code PIN de {compte.nom}").classes("text-base font-semibold")
        libelle = "Nouveau code PIN (vide pour le retirer)" if compte.pin_configure else "Code PIN à quatre chiffres"
        pin = ui.input(libelle, password=True).props("inputmode=numeric autofocus").classes("w-full")

        def modifier(secret: str) -> None:
            code = None if compte.pin_configure and not pin.value else pin.value
            modifier_pin(compte.id, code, mot_de_passe_admin=secret)

        _confirmer(dialogue, "Enregistrer", modifier, actualiser, "Code PIN mis à jour.")
    dialogue.open()


def _changer_etat(compte: CompteUtilisateur, actualiser: Callable[[], Awaitable[None]]) -> None:
    action = "Désactiver" if compte.actif else "Réactiver"
    succes = "Compte désactivé." if compte.actif else "Compte réactivé."
    with ui.dialog().props("persistent") as dialogue, ui.card().classes(_CARTE_DIALOGUE):
        ui.label(f"{action} le compte de {compte.nom}").classes("text-base font-semibold")

        def changer(secret: str) -> None:
            definir_compte_actif(compte.id, not compte.actif, mot_de_passe_admin=secret)

        _confirmer(dialogue, action, changer, actualiser, succes)
    dialogue.open()


def _promouvoir_admin(compte: CompteUtilisateur, actualiser: Callable[[], Awaitable[None]]) -> None:
    with ui.dialog().props("persistent") as dialogue, ui.card().classes(_CARTE_DIALOGUE):
        ui.label(f"Promouvoir {compte.nom} administrateur").classes(
            "text-base font-semibold [overflow-wrap:anywhere]"
        )
        ui.label(
            "Ce compte aura accès à la gestion des utilisateurs et aux paramètres réservés aux administrateurs "
            "de cet établissement."
        ).classes("text-sm text-ardoise")

        def promouvoir(secret: str) -> None:
            promouvoir_administrateur(compte.id, mot_de_passe_admin=secret)

        _confirmer(dialogue, "Promouvoir", promouvoir, actualiser, "Compte promu administrateur.")
    dialogue.open()


def _reinitialiser_mdp(compte: CompteUtilisateur, actualiser: Callable[[], Awaitable[None]]) -> None:
    smtp_actif = smtp_est_configure()
    with ui.dialog().props("persistent") as dialogue, ui.card().classes(_CARTE_DIALOGUE):
        ui.label(f"Réinitialiser le mot de passe de {compte.nom}").classes("text-base font-semibold")
        ui.label(compte.email).classes("text-xs text-ardoise break-all")

        if not smtp_actif and compte.multi_hotels:
            ui.label(
                "Ce compte appartient à plusieurs établissements et aucun serveur SMTP n'est configuré. "
                "Contactez un super-administrateur pour réinitialiser ce mot de passe."
            ).classes("text-sm text-ardoise")
            with ui.row().classes("w-full justify-end"):
                ui.button("Fermer", on_click=dialogue.delete).props("flat no-caps")
            dialogue.open()
            return

        selecteur_mode: ui.radio | None = None
        if smtp_actif and not compte.multi_hotels:
            selecteur_mode = ui.radio(
                {
                    "email": "Envoyer le lien par e-mail",
                    "lien": "Générer un lien temporaire à copier",
                },
                value="email",
            ).classes("w-full")
        elif smtp_actif:
            ui.label(
                "Ce compte appartient à plusieurs établissements : seul l'envoi d'un lien par e-mail est autorisé."
            ).classes("text-sm text-ardoise")
        else:
            ui.label(
                "Générez un lien temporaire (valable 60 minutes, à usage unique) à transmettre à cet utilisateur."
            ).classes("text-sm text-ardoise")

        def executer(secret: str) -> ResultatEmissionReinitialisation:
            envoyer_par_email = smtp_actif if selecteur_mode is None else selecteur_mode.value == "email"
            return reinitialiser_mot_de_passe_par_admin(
                compte.id,
                envoyer_email=envoyer_par_email,
                mot_de_passe_admin=secret,
            )

        def sur_succes(resultat: ResultatEmissionReinitialisation | None) -> None:
            if resultat is None:
                return
            if resultat.email_envoye:
                ui.notify(f"E-mail de réinitialisation envoyé à {resultat.email}.", type="positive")
            elif resultat.lien:
                afficher_lien_reinitialisation(resultat)
            else:
                ui.notify("Demande enregistrée.", type="positive")

        if not smtp_actif:
            libelle = "Générer le lien"
        elif compte.multi_hotels:
            libelle = "Envoyer"
        else:
            libelle = "Confirmer"

        _confirmer(dialogue, libelle, executer, actualiser, "", apres_succes=sur_succes)
    dialogue.open()
