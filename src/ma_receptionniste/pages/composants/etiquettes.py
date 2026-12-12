import re

from nicegui import ui

from ma_receptionniste.etiquettes import (
    COULEUR_ETIQUETTE_PAR_DEFAUT,
    EtiquetteInvalide,
    creer_etiquette,
    lister_etiquettes,
    modifier_etiquette,
    supprimer_etiquette,
)
from ma_receptionniste.pages.layout import etat_vide
from ma_receptionniste.pages.theme import couleur_texte_lisible
from ma_receptionniste.tenant import run_io

_MOTIF_COULEUR = re.compile(r"^#[0-9a-fA-F]{6}$")


def _libelle_nb_sejours(nombre: int) -> str:
    if nombre == 0:
        return "Aucun séjour"
    if nombre == 1:
        return "1 séjour"
    return f"{nombre} séjours"


def _phrase_compteur(nombre: int) -> str:
    if nombre == 0:
        return "Aucune étiquette"
    if nombre == 1:
        return "1 étiquette"
    return f"{nombre} étiquettes"


def _maj_pastille(etiquette: ui.label, nom: str | None, couleur: str | None, *, defaut_nom: str = "Aperçu") -> None:
    texte = " ".join((nom or "").split()) or defaut_nom
    etiquette.set_text(texte)
    propre = (couleur or "").strip()
    if _MOTIF_COULEUR.match(propre):
        etiquette.style(f"background-color: {propre}; color: {couleur_texte_lisible(propre)};")


async def carte_etiquettes() -> None:
    etiquettes = await run_io(lister_etiquettes) or []
    etiquette_editee: int | None = None
    etiquette_a_supprimer: dict | None = None
    ecriture = False

    async def recharger() -> None:
        nonlocal etiquettes
        etiquettes = await run_io(lister_etiquettes) or []
        liste.refresh()

    async def creer() -> None:
        nonlocal ecriture
        if ecriture:
            return
        ecriture = True
        bouton_creer.disable()
        try:
            await run_io(creer_etiquette, nom_nouvelle.value or "", couleur_nouvelle.value or "")
        except EtiquetteInvalide as erreur:
            ui.notify(str(erreur), type="warning")
        else:
            nom_nouvelle.set_value("")
            couleur_nouvelle.set_value(COULEUR_ETIQUETTE_PAR_DEFAUT)
            await recharger()
            ui.notify("Étiquette ajoutée", type="positive")
        finally:
            ecriture = False
            bouton_creer.enable()

    def ouvrir_edition(item: dict) -> None:
        nonlocal etiquette_editee
        if ecriture:
            return
        etiquette_editee = item["id"]
        nom_edition.set_value(item["nom"])
        couleur_edition.set_value(item["couleur"])
        _maj_pastille(apercu_edition, item["nom"], item["couleur"])
        dialogue_edition.open()

    async def enregistrer_edition() -> None:
        nonlocal ecriture
        if ecriture or etiquette_editee is None:
            return
        ecriture = True
        bouton_enregistrer_edition.disable()
        bouton_annuler_edition.disable()
        try:
            modifie = await run_io(
                modifier_etiquette,
                etiquette_editee,
                nom_edition.value or "",
                couleur_edition.value or "",
            )
        except EtiquetteInvalide as erreur:
            ui.notify(str(erreur), type="warning")
        else:
            dialogue_edition.close()
            await recharger()
            if modifie:
                ui.notify("Étiquette modifiée", type="positive")
        finally:
            ecriture = False
            bouton_enregistrer_edition.enable()
            bouton_annuler_edition.enable()

    def demander_suppression(item: dict) -> None:
        nonlocal etiquette_a_supprimer
        if ecriture:
            return
        etiquette_a_supprimer = item
        titre_suppression.set_text(f"Supprimer l'étiquette « {item['nom']} » ?")
        if item["nb_sejours"] > 0:
            message_suppression.set_text(
                f"Elle sera retirée de {_libelle_nb_sejours(item['nb_sejours'])}. "
                "Les séjours ne seront pas supprimés."
            )
        else:
            message_suppression.set_text("Cette étiquette n'est associée à aucun séjour.")
        dialogue_suppression.open()

    async def confirmer_suppression() -> None:
        nonlocal ecriture, etiquette_a_supprimer
        if ecriture or etiquette_a_supprimer is None:
            return
        cible_id = etiquette_a_supprimer["id"]
        ecriture = True
        bouton_confirmer_suppression.disable()
        bouton_annuler_suppression.disable()
        try:
            await run_io(supprimer_etiquette, cible_id)
        except EtiquetteInvalide as erreur:
            dialogue_suppression.close()
            etiquette_a_supprimer = None
            await recharger()
            ui.notify(str(erreur), type="warning")
        else:
            dialogue_suppression.close()
            etiquette_a_supprimer = None
            await recharger()
            ui.notify("Étiquette supprimée", type="positive")
        finally:
            ecriture = False
            bouton_confirmer_suppression.enable()
            bouton_annuler_suppression.enable()

    @ui.refreshable
    def liste() -> None:
        compteur.set_text(_phrase_compteur(len(etiquettes)))
        if not etiquettes:
            etat_vide("label", "Aucune étiquette. Créez la première avec le formulaire ci-dessus.")
            return
        with ui.column().classes("w-full gap-0 divide-y divide-slate-100 border-t border-slate-200"):
            for item in etiquettes:
                couleur = item["couleur"]
                with (
                    ui.row()
                    .classes("w-full items-center justify-between gap-3 px-3 sm:px-4 py-3 flex-wrap")
                    .mark(f"ligne-etiquette-{item['id']}")
                ):
                    with ui.row().classes("items-center gap-3 min-w-0 flex-1 flex-wrap"):
                        ui.label(item["nom"]).classes(
                            "px-2.5 py-0.5 rounded text-xs font-semibold [overflow-wrap:anywhere]"
                        ).style(f"background-color: {couleur}; color: {couleur_texte_lisible(couleur)};")
                        ui.label(couleur).classes("text-xs font-mono text-ardoise")
                        ui.label(_libelle_nb_sejours(item["nb_sejours"])).classes("text-xs text-ardoise")
                    with ui.row().classes("items-center gap-1 flex-wrap ml-auto"):
                        ui.button("Modifier", on_click=lambda item=item: ouvrir_edition(item)).props(
                            "flat dense color=primary"
                        ).mark(f"modifier-etiquette-{item['id']}")
                        ui.button("Supprimer", on_click=lambda item=item: demander_suppression(item)).props(
                            "flat dense color=negative"
                        ).mark(f"supprimer-etiquette-{item['id']}")

    with ui.dialog().props("persistent").mark("dialogue-modifier-etiquette") as dialogue_edition:
        with ui.card().classes("w-[28rem] max-w-full gap-3 p-4 sm:p-5"):
            ui.label("Modifier l'étiquette").classes("text-base font-semibold")
            nom_edition = (
                ui.input("Nom")
                .classes("w-full")
                .on("keydown.enter", enregistrer_edition)
                .mark("nom-edition-etiquette")
            )
            with ui.row().classes("w-full items-center gap-3 flex-wrap"):
                couleur_edition = (
                    ui.color_input("Couleur", value=COULEUR_ETIQUETTE_PAR_DEFAUT)
                    .props("dense outlined")
                    .classes("w-full sm:w-44")
                    .mark("couleur-edition-etiquette")
                )
                apercu_edition = ui.label("Aperçu").classes(
                    "px-2.5 py-0.5 rounded text-xs font-semibold [overflow-wrap:anywhere]"
                )
            nom_edition.on_value_change(
                lambda _: _maj_pastille(apercu_edition, nom_edition.value, couleur_edition.value)
            )
            couleur_edition.on_value_change(
                lambda _: _maj_pastille(apercu_edition, nom_edition.value, couleur_edition.value)
            )
            with ui.row().classes("w-full justify-end gap-2 pt-2 flex-wrap"):
                bouton_annuler_edition = ui.button("Annuler", on_click=dialogue_edition.close).props(
                    "flat color=ardoise"
                )
                bouton_enregistrer_edition = ui.button("Enregistrer", on_click=enregistrer_edition).mark(
                    "enregistrer-edition-etiquette"
                )

    with ui.dialog().props("persistent").mark("confirmation-suppression-etiquette") as dialogue_suppression:
        with ui.card().classes("w-[28rem] max-w-full gap-3 p-4 sm:p-5"):
            titre_suppression = ui.label().classes("text-base font-semibold")
            message_suppression = ui.label().classes("text-sm text-ardoise")
            with ui.row().classes("w-full justify-end gap-2 pt-2 flex-wrap"):
                bouton_annuler_suppression = ui.button("Annuler", on_click=dialogue_suppression.close).props(
                    "flat color=ardoise"
                )
                bouton_confirmer_suppression = ui.button("Supprimer", on_click=confirmer_suppression).props(
                    "color=negative"
                ).mark("confirmer-suppression-etiquette")

    with ui.column().classes("w-full gap-4 min-w-0 etiquettes-conteneur"):
        with (
            ui.card()
            .props("flat bordered")
            .classes("w-full max-w-full min-w-0 rounded-lg px-3 sm:px-4 py-3 gap-3 overflow-hidden")
        ):
            ui.label("Nouvelle étiquette").classes("text-sm font-semibold")
            with ui.element("div").classes("w-full etiquettes-form"):
                nom_nouvelle = (
                    ui.input("Nom", placeholder="Ex. VIP, Groupe, Lit bébé…")
                    .classes("w-full min-w-0")
                    .on("keydown.enter", creer)
                    .mark("nom-nouvelle-etiquette")
                )
                couleur_nouvelle = (
                    ui.color_input("Couleur", value=COULEUR_ETIQUETTE_PAR_DEFAUT)
                    .props("dense outlined")
                    .classes("w-full min-w-0")
                    .mark("couleur-nouvelle-etiquette")
                )
                apercu_nouvelle = ui.label("Aperçu").classes(
                    "px-2.5 py-1 rounded text-xs font-semibold [overflow-wrap:anywhere] self-center justify-self-start"
                ).mark("apercu-nouvelle-etiquette")
                _maj_pastille(apercu_nouvelle, "", COULEUR_ETIQUETTE_PAR_DEFAUT)
                nom_nouvelle.on_value_change(
                    lambda _: _maj_pastille(apercu_nouvelle, nom_nouvelle.value, couleur_nouvelle.value)
                )
                couleur_nouvelle.on_value_change(
                    lambda _: _maj_pastille(apercu_nouvelle, nom_nouvelle.value, couleur_nouvelle.value)
                )
                bouton_creer = (
                    ui.button("Ajouter l'étiquette", icon="add", on_click=creer)
                    .classes("etiquettes-bouton-creer shrink-0")
                    .mark("creer-etiquette")
                )

        with (
            ui.card()
            .props("flat bordered")
            .classes("w-full max-w-full min-w-0 rounded-lg p-0 gap-0 overflow-hidden")
        ):
            with ui.row().classes("w-full items-center justify-between gap-2 px-3 sm:px-4 py-3 flex-wrap"):
                ui.label("Étiquettes configurées").classes("text-sm font-semibold")
                compteur = ui.label().classes("text-sm text-ardoise")
            liste()
