"""Carte « À faire » du dashboard : tâches régulières et ponctuelles de la réception."""

from collections.abc import Callable
from datetime import date

from nicegui import context, ui

from ma_receptionniste.models import TypeTache
from ma_receptionniste.pages.layout import etat_vide
from ma_receptionniste.pages.theme import JOURS, date_courte
from ma_receptionniste.taches import (
    LONGUEUR_LIBELLE_TACHE,
    TacheInvalide,
    creer_tache,
    lister_taches,
    marquer_tache,
    modifier_tache,
    supprimer_tache,
    taches_du_jour,
)
from ma_receptionniste.tenant import run_io

_TOUS_LES_JOURS = list(range(7))


def libelle_jours(jours: list[int]) -> str:
    if jours == _TOUS_LES_JOURS:
        return "Tous les jours"
    if jours == _TOUS_LES_JOURS[:5]:
        return "Du lundi au vendredi"
    return ", ".join(JOURS[jour] for jour in jours).capitalize()


def _detail_tache(tache: dict, jour: date) -> str:
    if tache["faite"]:
        fait_le = tache["fait_le"]
        quand = f"à {fait_le:%H:%M}" if fait_le.date() == jour else f"le {fait_le:%d/%m à %H:%M}"
        return f"Fait par {tache['fait_par']} {quand}" if tache["fait_par"] else f"Fait {quand}"
    if tache["en_retard"]:
        return f"En retard · prévue le {date_courte(tache['date_debut'])}"
    return ""


def creer_panneau_taches(etat: dict, aujourd_hui: date, user_id: int | None) -> Callable[[dict], None]:
    """Crée les dialogues, puis renvoie la fonction qui affiche la carte pour les tâches données.

    Les dialogues vivent hors de la vue rafraîchissable du dashboard : une actualisation ne les ferme pas.
    """
    donnees: dict = {"jour": aujourd_hui, "regulieres": [], "ponctuelles": [], "nb_faites": 0, "nb_total": 0}
    catalogue: list[dict] = []
    tache_editee: dict | None = None
    tache_a_supprimer: dict | None = None
    enregistrement_en_cours = False
    client_page = context.client

    async def recharger() -> None:
        nonlocal donnees, catalogue
        jour = etat["jour"]
        lues = await run_io(taches_du_jour, jour)
        toutes = await run_io(lister_taches) if dialogue_gestion.value else None
        if toutes is not None:
            catalogue = toutes
            liste_gestion.refresh()
        if lues is not None and etat["jour"] == jour:
            donnees = lues
            carte.refresh()

    async def ecrire(operation: Callable, *args, message: str | None = None, **kwargs) -> bool:
        """Lance une écriture, affiche son résultat, puis relit les tâches."""
        reussie = True
        # La ligne cochée peut être reconstruite pendant l'écriture : on s'appuie sur la page, pas sur elle.
        with client_page:
            try:
                await run_io(operation, *args, **kwargs)
            except TacheInvalide as erreur:
                reussie = False
                ui.notify(str(erreur), type="warning")
            else:
                if message:
                    ui.notify(message, type="positive")
            await recharger()
        return reussie

    # Création et modification
    def ouvrir_formulaire(tache: dict | None = None) -> None:
        nonlocal tache_editee
        tache_editee = tache
        titre_formulaire.set_text("Modifier la tâche" if tache else "Nouvelle tâche")
        champ_libelle.set_value(tache["libelle"] if tache else "")
        champ_type.set_value((tache["type_tache"] if tache else TypeTache.ponctuelle).value)
        champ_type.set_enabled(tache is None)
        champ_date.set_value((tache["date_debut"] if tache else max(etat["jour"], aujourd_hui)).isoformat())
        jours = tache["jours_semaine"] if tache and tache["jours_semaine"] else _TOUS_LES_JOURS
        for jour, case in enumerate(cases_jours):
            case.set_value(jour in jours)
        dialogue_formulaire.open()

    async def enregistrer() -> None:
        nonlocal enregistrement_en_cours
        if enregistrement_en_cours:
            return
        try:
            debut = date.fromisoformat(champ_date.value or "")
        except ValueError:
            ui.notify("Renseignez une date valide", type="warning")
            return
        champs = {
            "libelle": champ_libelle.value or "",
            "date_debut": debut,
            "jours_semaine": [jour for jour, case in enumerate(cases_jours) if case.value],
        }
        enregistrement_en_cours = True
        try:
            if tache_editee is None:
                reussie = await ecrire(creer_tache, type_tache=champ_type.value, message="Tâche ajoutée", **champs)
            else:
                reussie = await ecrire(modifier_tache, tache_editee["id"], message="Tâche modifiée", **champs)
        finally:
            enregistrement_en_cours = False
        if reussie:
            dialogue_formulaire.close()

    def _adapter_formulaire() -> None:
        reguliere = champ_type.value == TypeTache.reguliere.value
        champ_date.props(f'label="{"À partir du" if reguliere else "À faire le"}"')
        bloc_jours.set_visibility(reguliere)

    # Gestion et suppression
    async def ouvrir_gestion() -> None:
        nonlocal catalogue
        catalogue = await run_io(lister_taches) or []
        liste_gestion.refresh()
        dialogue_gestion.open()

    def demander_suppression(tache: dict) -> None:
        nonlocal tache_a_supprimer
        tache_a_supprimer = tache
        message_suppression.set_text(
            f"« {tache['libelle']} » et l'historique de ses jours cochés seront supprimés."
            if tache["type_tache"] == TypeTache.reguliere
            else f"« {tache['libelle']} » sera supprimée."
        )
        dialogue_suppression.open()

    async def confirmer_suppression() -> None:
        dialogue_suppression.close()
        if tache_a_supprimer is not None:
            await ecrire(supprimer_tache, tache_a_supprimer["id"], message="Tâche supprimée")

    @ui.refreshable
    def liste_gestion() -> None:
        if not catalogue:
            etat_vide("checklist", "Aucune tâche enregistrée.")
            return
        for type_tache, titre in ((TypeTache.reguliere, "Régulières"), (TypeTache.ponctuelle, "Ponctuelles à faire")):
            taches = [tache for tache in catalogue if tache["type_tache"] == type_tache]
            if not taches:
                continue
            ui.label(titre).classes("text-xs font-semibold text-ardoise pt-2")
            with ui.column().classes("w-full gap-0 divide-y divide-slate-100"):
                for tache in taches:
                    with ui.row().classes("w-full items-center gap-1 py-1.5 no-wrap"):
                        with ui.column().classes("gap-0 min-w-0 flex-1"):
                            ui.label(tache["libelle"]).classes("text-sm text-slate-800 [overflow-wrap:anywhere]")
                            quand = (
                                libelle_jours(tache["jours_semaine"])
                                if type_tache == TypeTache.reguliere
                                else f"Le {date_courte(tache['date_debut'])}"
                            )
                            ui.label(quand).classes("text-xs text-ardoise")
                        ui.button(icon="edit", on_click=lambda t=tache: ouvrir_formulaire(t)).props(
                            'flat round dense size=sm color=ardoise aria-label="Modifier"'
                        ).mark(f"modifier-tache-{tache['id']}")
                        ui.button(icon="delete", on_click=lambda t=tache: demander_suppression(t)).props(
                            'flat round dense size=sm color=negative aria-label="Supprimer"'
                        ).mark(f"supprimer-tache-{tache['id']}")

    with (
        ui.dialog().mark("dialogue-gestion-taches") as dialogue_gestion,
        ui.card().classes("w-[32rem] max-w-full gap-2 p-4 sm:p-5"),
    ):
        ui.label("Gérer les tâches").classes("text-base font-semibold")
        with ui.column().classes("w-full gap-1 max-h-[60vh] overflow-y-auto flex-nowrap"):
            liste_gestion()
        with ui.row().classes("w-full justify-end gap-2 mt-2 flex-wrap"):
            ui.button("Fermer", on_click=dialogue_gestion.close).props("flat color=ardoise")
            ui.button("Nouvelle tâche", icon="add", on_click=lambda: ouvrir_formulaire())

    with (
        ui.dialog().mark("dialogue-tache") as dialogue_formulaire,
        ui.card().classes("w-[28rem] max-w-full gap-3 p-4 sm:p-5"),
    ):
        titre_formulaire = ui.label("Nouvelle tâche").classes("text-base font-semibold")
        champ_libelle = (
            ui.input("Tâche")
            .props(f"autofocus maxlength={LONGUEUR_LIBELLE_TACHE}")
            .classes("w-full")
            .mark("tache-libelle")
            .on("keydown.enter", enregistrer)
        )
        champ_type = (
            ui.toggle(
                {TypeTache.ponctuelle.value: "Ponctuelle", TypeTache.reguliere.value: "Régulière"},
                value=TypeTache.ponctuelle.value,
                on_change=_adapter_formulaire,
            )
            .props("no-caps")
            .mark("tache-type")
        )
        with ui.column().classes("w-full gap-1") as bloc_jours:
            ui.label("Jours concernés").classes("text-xs font-medium text-ardoise")
            with ui.row().classes("w-full gap-x-3 gap-y-1 flex-wrap"):
                cases_jours = [
                    ui.checkbox(nom.capitalize(), value=True).props("dense").mark(f"tache-jour-{jour}")
                    for jour, nom in enumerate(JOURS)
                ]
        champ_date = ui.input("À faire le").props("type=date").classes("w-full").mark("tache-date")
        _adapter_formulaire()
        with ui.row().classes("w-full justify-end gap-2 mt-2 flex-wrap"):
            ui.button("Annuler", on_click=dialogue_formulaire.close).props("flat color=ardoise")
            ui.button("Enregistrer", on_click=enregistrer).mark("enregistrer-tache")

    with (
        ui.dialog().mark("dialogue-suppression-tache") as dialogue_suppression,
        ui.card().classes("w-[28rem] max-w-full gap-3 p-4 sm:p-5"),
    ):
        ui.label("Supprimer la tâche ?").classes("text-base font-semibold")
        message_suppression = ui.label("").classes("text-sm text-slate-700 [overflow-wrap:anywhere]")
        with ui.row().classes("w-full justify-end gap-2 mt-2 flex-wrap"):
            ui.button("Annuler", on_click=dialogue_suppression.close).props("flat color=ardoise")
            ui.button("Supprimer", color="negative", on_click=confirmer_suppression).mark("confirmer-suppression-tache")

    def _ligne(tache: dict, jour: date) -> None:
        async def basculer(evenement) -> None:
            await ecrire(marquer_tache, tache["id"], jour, user_id, faite=bool(evenement.value))

        with ui.column().classes("w-full gap-0 px-3 sm:px-4 py-1.5"):
            case = (
                ui.checkbox(tache["libelle"], value=tache["faite"], on_change=basculer)
                .props("dense")
                .classes("w-full text-sm [overflow-wrap:anywhere]")
                .classes("text-ardoise line-through" if tache["faite"] else "text-slate-800")
                .mark(f"tache-{tache['id']}")
            )
            case.set_enabled(tache["cochable"])
            detail = _detail_tache(tache, jour)
            if detail:
                ui.label(detail).classes(
                    f"text-xs pl-7 {'text-negative font-medium' if tache['en_retard'] else 'text-ardoise'}"
                )

    @ui.refreshable
    def carte() -> None:
        with (
            ui.card()
            .props("flat bordered")
            .classes("w-full max-w-full rounded-lg p-0 gap-0 min-w-0 overflow-hidden")
            .mark("carte-taches")
        ):
            with ui.row().classes(
                "w-full items-center justify-between gap-2 px-3 sm:px-4 py-3 border-b border-slate-200 flex-wrap"
            ):
                with ui.row().classes("items-center gap-2 no-wrap"):
                    ui.label("À faire").classes("font-medium")
                    if donnees["nb_total"]:
                        couleur = "positive" if donnees["nb_faites"] == donnees["nb_total"] else "primary"
                        ui.badge(f"{donnees['nb_faites']}/{donnees['nb_total']}").props(
                            f"color={couleur}-soft text-color={couleur}"
                        ).classes("px-2 py-0.5 font-semibold tabular-nums").mark("compteur-taches")
                with ui.row().classes("items-center gap-1 no-wrap"):
                    ui.button("Gérer", on_click=ouvrir_gestion).props("flat dense no-caps").classes("text-xs").mark(
                        "gerer-taches"
                    )
                    ui.button("Ajouter", icon="add", on_click=lambda: ouvrir_formulaire()).props(
                        "flat dense no-caps"
                    ).classes("text-xs").mark("ajouter-tache")
            if not donnees["nb_total"]:
                etat_vide("checklist", "Aucune tâche pour cette journée.")
                return
            with ui.column().classes("w-full gap-0 py-2"):
                for titre, taches in (("Régulières", donnees["regulieres"]), ("Ponctuelles", donnees["ponctuelles"])):
                    if not taches:
                        continue
                    ui.label(titre).classes("text-xs font-semibold text-ardoise px-3 sm:px-4 pt-1.5")
                    for tache in taches:
                        _ligne(tache, donnees["jour"])

    def afficher(taches: dict) -> None:
        nonlocal donnees
        donnees = taches
        carte()

    return afficher
