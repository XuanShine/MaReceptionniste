from collections.abc import Iterator
from contextlib import contextmanager

from nicegui import run, ui

from ma_receptionniste.auth import (
    CHEMIN_VERROUILLAGE,
    adresse_auth,
    authenticate,
    current_user,
    generation_navigateur,
    lire_session,
    login_user,
    logout_user,
    safe_redirect,
)
from ma_receptionniste.db import get_session
from ma_receptionniste.models import User
from ma_receptionniste.pages.composants.releve import Releve


def _connecter(email: str, password: str) -> User | None:
    with get_session() as session:
        return authenticate(session, email, password)


@contextmanager
def _carte(titre: str, page: str) -> Iterator[None]:
    ui.page_title(f"{page} · Ma Réceptionniste")
    ui.query("body").classes("bg-fond")
    with ui.column().classes("absolute-center items-center gap-6 w-[24rem]"):
        with ui.column().classes("items-center gap-0"):
            ui.label("Hôtel Panorama").classes("text-2xl font-semibold text-primary")
            ui.label("Ma Réceptionniste").classes("text-sm text-ardoise tracking-wide")
        with ui.card().props("flat bordered").classes("w-full p-6 gap-4 rounded-xl"):
            ui.label(titre).classes("text-base font-semibold")
            yield


@ui.page("/login")
async def login(redirect_to: str = "/") -> None:
    redirect_to = safe_redirect(redirect_to)
    etat = lire_session()
    if etat is not None and current_user(ignorer_echeance=True) is not None:
        cible = adresse_auth(CHEMIN_VERROUILLAGE, redirect_to) if etat.verrouillee else redirect_to
        ui.navigate.to(cible)
        return
    if etat is not None:
        logout_user()

    en_cours = False

    async def connexion() -> None:
        nonlocal en_cours
        if en_cours or lire_session() is not None:
            return
        generation = generation_navigateur()
        en_cours = True
        try:
            compte = await run.io_bound(_connecter, email.value or "", password.value or "")
            if generation_navigateur() != generation:
                return
            if compte is None:
                ui.notify("Email ou mot de passe incorrect", type="negative")
                return
            login_user(compte)
            ui.navigate.to(redirect_to)
        finally:
            en_cours = False

    with _carte("Connexion", "Connexion"):
        email = ui.input("Email").props("type=email autofocus").classes("w-full").on("keydown.enter", connexion)
        password = (
            ui.input("Mot de passe", password=True, password_toggle_button=True)
            .classes("w-full")
            .on("keydown.enter", connexion)
        )
        ui.button("Se connecter", on_click=connexion).classes("w-full")


@ui.page(CHEMIN_VERROUILLAGE)
def page_verrouillee(redirect_to: str = "/") -> None:
    cible = safe_redirect(redirect_to)
    if cible.split("?", 1)[0] in {"/login", CHEMIN_VERROUILLAGE}:
        cible = "/"
    etat = lire_session()
    if etat is None or current_user(ignorer_echeance=True) is None:
        logout_user()
        ui.navigate.to(adresse_auth("/login", cible))
    elif etat.verrouillee:
        ui.page_title("Session verrouillée · Ma Réceptionniste")
        Releve(etat, destination=cible).ouvrir()
    else:
        ui.navigate.to(cible)
