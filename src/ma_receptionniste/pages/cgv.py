"""Page publique des conditions générales de vente de l'abonnement."""

from __future__ import annotations

from nicegui import ui

from ma_receptionniste.auth import CHEMIN_CGV
from ma_receptionniste.compte_stancer import lire_vendeur, texte_cgv
from ma_receptionniste.pages.composants.logo import logo_marque
from ma_receptionniste.pages.layout import bandeau_staging, prefixe_titre_staging
from ma_receptionniste.tenant import run_io


@ui.page(CHEMIN_CGV)
async def page_cgv() -> None:
    vendeur = await run_io(lire_vendeur)
    contenu = await run_io(texte_cgv) if vendeur is not None and vendeur.complet else None

    ui.page_title(f"{prefixe_titre_staging()}Conditions générales de vente · Ma Réceptionniste")
    ui.query("body").classes("bg-fond")
    with ui.column().classes("w-full max-w-[800px] mx-auto px-4 sm:px-6 py-6 sm:py-8 gap-5 min-w-0"):
        bandeau_staging()
        with ui.row().classes("items-center gap-3"):
            logo_marque(40).mark("logo-cgv")
            ui.label("Ma Réceptionniste").classes("text-xl font-semibold text-primary")
        with ui.card().props("flat bordered").classes("w-full p-5 sm:p-8 gap-4 rounded-xl"):
            if contenu is None:
                ui.label(
                    "Les conditions générales de vente seront publiées à l'ouverture des abonnements."
                ).classes("text-sm text-ardoise")
            else:
                ui.markdown(contenu).classes(
                    "w-full [&_h1]:!text-2xl [&_h1]:!font-semibold [&_h2]:!text-lg [&_h2]:!font-semibold"
                )
