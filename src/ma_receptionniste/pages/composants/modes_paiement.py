from collections.abc import Callable

from nicegui import ui

from ma_receptionniste.models import ModePaiement
from ma_receptionniste.modes_paiement import (
    ModePaiementInvalide,
    definir_mode_paiement_actif,
    enregistrer_mode_paiement,
    lister_modes_paiement,
)
from ma_receptionniste.pages.layout import badge
from ma_receptionniste.tenant import run_io


async def carte_modes_paiement() -> None:
    mode_edite: str | None = None
    ecriture = False

    async def enregistrer() -> None:
        valeur_libelle, valeur_ota = libelle.value or "", ota.value
        await appliquer(
            lambda: enregistrer_mode_paiement(valeur_libelle, code=mode_edite, ota=valeur_ota),
            "Mode de paiement ajouté" if mode_edite is None else "Mode de paiement modifié",
            fermer_dialogue=True,
        )

    async def appliquer(action: Callable[[], None], message: str, *, fermer_dialogue: bool = False) -> None:
        nonlocal ecriture
        if ecriture:
            return
        ecriture = True
        bouton_enregistrer.disable()
        bouton_annuler.disable()
        try:
            await run_io(action)
            if fermer_dialogue:
                dialogue.close()
            await tableau.refresh()
            ui.notify(message, type="positive")
        except ModePaiementInvalide as erreur:
            ui.notify(str(erreur), type="warning")
        finally:
            ecriture = False
            bouton_enregistrer.enable()
            bouton_annuler.enable()

    def ouvrir(mode: ModePaiement | None = None) -> None:
        nonlocal mode_edite
        if ecriture:
            return
        mode_edite = mode.code if mode else None
        titre.set_text("Modifier le mode de paiement" if mode else "Ajouter un mode de paiement")
        libelle.set_value(mode.libelle if mode else "")
        ota.set_value(mode.ota if mode else False)
        dialogue.open()

    @ui.refreshable
    async def tableau() -> None:
        modes = await run_io(lister_modes_paiement)
        with ui.column().classes("w-full gap-0 divide-y divide-slate-100 border-t border-slate-100"):
            for mode in modes:
                ligne(mode)

    def ligne(mode: ModePaiement) -> None:
        async def basculer() -> None:
            await appliquer(
                lambda: definir_mode_paiement_actif(mode.code, not mode.actif),
                "Mode de paiement désactivé" if mode.actif else "Mode de paiement réactivé",
            )

        with ui.row().classes("w-full items-center justify-between gap-2 py-2 flex-wrap").mark(
            f"mode-paiement-{mode.code}"
        ):
            with ui.row().classes("items-center gap-2 min-w-0 flex-1 flex-wrap"):
                ui.label(mode.libelle).classes("text-sm [overflow-wrap:anywhere]")
                if mode.actif:
                    badge("Actif", "positive")
                else:
                    badge("Inactif", "ardoise")
                if mode.ota:
                    badge("OTA", "ardoise")
            with ui.row().classes("items-center gap-1 flex-wrap ml-auto"):
                ui.button("Modifier", on_click=lambda: ouvrir(mode)).props("flat dense")
                ui.button("Désactiver" if mode.actif else "Réactiver", on_click=basculer).props(
                    "flat dense color=ardoise"
                )

    with ui.dialog().props("persistent") as dialogue, ui.card().classes("w-[24rem] max-w-full p-4 sm:p-5 gap-3"):
        titre = ui.label().classes("text-lg font-semibold")
        libelle = ui.input("Libellé").props("autofocus").classes("w-full").on("keydown.enter", enregistrer)
        ota = ui.checkbox("OTA").mark("champ-mode-paiement-ota")
        with ui.row().classes("w-full justify-end gap-2 flex-wrap"):
            bouton_annuler = ui.button("Annuler", on_click=dialogue.close).props("flat")
            bouton_enregistrer = ui.button("Enregistrer", on_click=enregistrer).mark("enregistrer-mode-paiement")

    with ui.card().props("flat bordered").classes("w-full max-w-full min-w-0 rounded-lg px-3 sm:px-4 py-3 gap-2"):
        with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
            ui.label("Modes de paiement").classes("text-sm font-semibold")
            ui.button("Ajouter un mode de paiement", icon="add", on_click=lambda: ouvrir()).props("dense unelevated")
        await tableau()
