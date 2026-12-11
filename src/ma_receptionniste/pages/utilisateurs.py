from collections.abc import Awaitable, Callable

from fastapi.responses import PlainTextResponse
from nicegui import ui

from ma_receptionniste.comptes import (
    AccesUtilisateursRefuse,
    CompteUtilisateur,
    ErreurCompte,
    creer_compte,
    definir_compte_actif,
    lister_comptes,
    modifier_pin,
)
from ma_receptionniste.pages.layout import CHEMIN_UTILISATEURS, badge, page
from ma_receptionniste.tenant import run_io

_CARTE_DIALOGUE = "w-[28rem] max-w-full p-5 gap-4"


@ui.page(CHEMIN_UTILISATEURS)
async def utilisateurs() -> PlainTextResponse | None:
    try:
        comptes = await run_io(lister_comptes) or []
    except AccesUtilisateursRefuse as erreur:
        return PlainTextResponse(str(erreur), status_code=403)

    async def actualiser() -> None:
        try:
            nouveaux = await run_io(lister_comptes) or []
        except AccesUtilisateursRefuse:
            ui.navigate.to("/login")
            return
        liste.refresh(nouveaux)

    @ui.refreshable
    def liste(comptes: list[CompteUtilisateur]) -> None:
        with ui.card().props("flat bordered").classes("w-full p-0 gap-0 divide-y divide-slate-100"):
            for compte in comptes:
                with ui.row().classes("w-full items-center gap-3 px-4 py-3").mark(f"utilisateur-{compte.id}"):
                    with ui.column().classes("flex-1 gap-0 min-w-[12rem]"):
                        ui.label(compte.nom).classes("font-semibold")
                        ui.label(compte.email).classes("text-sm text-ardoise break-all")
                    badge("Administrateur" if compte.est_admin else "Personnel", "ardoise")
                    badge("Actif" if compte.actif else "Inactif", "positive" if compte.actif else "ardoise")
                    badge("PIN configuré" if compte.pin_configure else "Sans PIN", "ardoise")
                    ui.button(
                        "Modifier le PIN" if compte.pin_configure else "Définir un PIN",
                        on_click=lambda compte=compte: _modifier_pin(compte, actualiser),
                    ).props("flat")
                    ui.button(
                        "Désactiver" if compte.actif else "Réactiver",
                        on_click=lambda compte=compte: _changer_etat(compte, actualiser),
                    ).props("flat")

    with page(CHEMIN_UTILISATEURS, "Utilisateurs"):
        ui.button("Créer un compte", icon="person_add", on_click=lambda: _creer(actualiser))
        liste(comptes)
    return None


def _confirmer(
    dialogue: ui.dialog,
    libelle: str,
    operation: Callable[[str], None],
    actualiser: Callable[[], Awaitable[None]],
    succes: str,
) -> None:
    mot_de_passe = ui.input("Votre mot de passe complet", password=True).props("autocomplete=current-password")
    mot_de_passe.classes("w-full")

    async def valider() -> None:
        client = dialogue.client
        try:
            await run_io(operation, mot_de_passe.value or "")
        except ErreurCompte as erreur:
            mot_de_passe.value = ""
            ui.notify(str(erreur), type="negative")
            return
        with client:
            dialogue.delete()
            ui.notify(succes, type="positive")
            await actualiser()

    mot_de_passe.on("keydown.enter", valider)
    with ui.row().classes("w-full justify-end gap-2"):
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
