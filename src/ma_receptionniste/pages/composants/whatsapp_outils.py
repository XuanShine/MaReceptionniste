"""Commandes WhatsApp partagées entre les écrans de la réception."""

import asyncio

from nicegui import ui

from ma_receptionniste.cache_redis import desinscrire_ecoute_whatsapp, enregistrer_ecoute_whatsapp
from ma_receptionniste.tenant import contexte_hotel, run_io
from ma_receptionniste.whatsapp import ErreurWhatsApp, compter_non_lus_hotel
from ma_receptionniste.whatsapp.configurations import enregistrer_reponses_rapides, lire_reponses_rapides


def pastille_non_lus(hotel_id: int, reduit: bool) -> None:
    client = ui.context.client
    boucle = asyncio.get_running_loop()
    pastille = ui.badge("", color="negative").props("rounded").mark("wa-non-lus")
    pastille.classes("absolute top-0 right-0" if reduit else "ml-auto")
    pastille.set_visibility(False)

    async def actualiser() -> None:
        with contexte_hotel(hotel_id):
            total = await run_io(compter_non_lus_hotel)
        if not client.is_deleted and total is not None:
            pastille.set_text(str(total))
            pastille.set_visibility(total > 0)

    def planifier() -> None:
        if not client.is_deleted:
            with client:
                ui.timer(0, actualiser, once=True)

    def evenement(hid: int, _conversation: int | None, _type: str) -> None:
        if hid == hotel_id and not client.is_deleted:
            boucle.call_soon_threadsafe(planifier)

    enregistrer_ecoute_whatsapp(evenement)
    client.on_delete(lambda: desinscrire_ecoute_whatsapp(evenement))
    client.on_connect(actualiser)


def bouton_reponses(saisie: ui.textarea) -> None:
    async def choisir() -> None:
        reponses = await run_io(lire_reponses_rapides)
        if not reponses:
            ui.notify("Aucune réponse rapide dans les paramètres WhatsApp de cet hôtel.")
            return
        with ui.dialog() as dlg, ui.card().classes("w-96 max-w-full"):
            ui.label("Réponses rapides").classes("font-semibold")

            def inserer(texte: str) -> None:
                saisie.set_value("\n".join(filter(None, [saisie.value, texte])))
                dlg.delete()

            for titre, texte in reponses.items():
                ui.button(titre, on_click=lambda t=texte: inserer(t)).props("flat no-caps").classes("w-full")
                ui.label(texte).classes("text-xs whitespace-pre-wrap break-words")
            ui.button("Annuler", on_click=dlg.delete).props("flat")
        dlg.open()

    ui.button(icon="bolt", on_click=choisir).props("flat dense").tooltip("Réponses rapides").mark("wa-rapides")


async def gerer_reponses() -> None:
    reponses = await run_io(lire_reponses_rapides) or {}
    champs = []
    with ui.dialog() as dlg, ui.card().classes("w-[34rem] max-w-full"):
        ui.label("Réponses rapides de l’hôtel").classes("font-semibold")
        ui.label("La réception peut modifier le texte avant l’envoi pendant la fenêtre de 24 h.")
        zone = ui.column().classes("w-full")

        def ajouter(titre: str = "", texte: str = "") -> None:
            with zone, ui.column().classes("w-full gap-1") as bloc:
                with ui.row().classes("w-full items-center no-wrap"):
                    nom = ui.input("Titre", value=titre).props("maxlength=80").classes("flex-1")

                    def retirer() -> None:
                        champs.remove((nom, corps))
                        bloc.delete()

                    ui.button(icon="delete", on_click=retirer).props("flat").tooltip("Supprimer cette réponse")
                corps = (
                    ui.textarea("Réponse", value=texte)
                    .mark("wa-texte-rapide")
                    .props("autogrow maxlength=4096")
                    .classes("w-full")
                )
                champs.append((nom, corps))

        for titre, texte in reponses.items():
            ajouter(titre, texte)
        if not reponses:
            ajouter()

        async def valider() -> None:
            valeurs = {(nom.value or "").strip(): corps.value or "" for nom, corps in champs}
            if len(valeurs) != len(champs):
                ui.notify("Utilisez des titres différents.", type="warning")
                return
            try:
                await run_io(enregistrer_reponses_rapides, valeurs)
            except ErreurWhatsApp as erreur:
                ui.notify(str(erreur), type="warning")
                return
            dlg.delete()
            ui.notify("Réponses rapides enregistrées.", type="positive")

        ui.button("Ajouter une réponse", icon="add", on_click=lambda: ajouter()).props("flat")
        with ui.row():
            ui.button("Annuler", on_click=dlg.delete).props("flat")
            ui.button("Enregistrer les réponses", on_click=valider)
    dlg.open()
