from datetime import date

from nicegui import ui

from ma_receptionniste.consultations import lister_chambres, options_chambres
from ma_receptionniste.evenements import (
    EvenementInvalide,
    creer_evenement,
    lister_couleurs_importance,
    lister_evenements,
    modifier_evenement,
    modifier_importance,
    supprimer_evenement,
)
from ma_receptionniste.models import LIBELLES_IMPORTANCE, ImportanceEvenement
from ma_receptionniste.pages.layout import CHEMIN_EVENEMENTS, CHEMIN_GESTION_CHAMBRES, badge, etat_vide, page
from ma_receptionniste.pages.theme import couleur_texte_lisible, date_courte
from ma_receptionniste.tenant import run_io


def formater_periode_incluse(debut: date, fin: date) -> str:
    if debut == fin:
        return f"Le {date_courte(debut)}"
    return f"Du {date_courte(debut)} au {date_courte(fin)}"


def libelle_chambres_evenement(evenement: dict) -> str:
    if evenement["toutes_chambres"]:
        return "Toutes les chambres"
    return ", ".join(evenement["chambres_noms"]) or "—"


def _parser_date(valeur: str | None) -> date | None:
    try:
        return date.fromisoformat((valeur or "").strip())
    except ValueError:
        return None


def _ids_chambres_choisies(valeur: object) -> list[int]:
    if not isinstance(valeur, (list, tuple, set)):
        return []
    resultat: list[int] = []
    for item in valeur:
        if isinstance(item, bool):
            continue
        if isinstance(item, int):
            resultat.append(item)
        elif isinstance(item, str) and item.isdigit():
            resultat.append(int(item))
    return resultat


@ui.page(CHEMIN_EVENEMENTS)
async def evenements_page() -> None:
    aujourd_hui = date.today()
    chambres_catalogue = await run_io(lister_chambres) or []
    choix_chambres = options_chambres(chambres_catalogue)
    liste_evenements = await run_io(lister_evenements) or []
    couleurs_importance = await run_io(lister_couleurs_importance) or []
    recherche_texte = ""
    ecriture = False
    evenement_edite: int | None = None
    synchronisation_edition = False

    def options_importance() -> dict[str, str]:
        return {imp.value: libelle for imp, libelle in LIBELLES_IMPORTANCE.items()} | {
            item["code"].value: item["libelle"] for item in couleurs_importance
        }

    def correspondants() -> list[dict]:
        requete = " ".join(recherche_texte.casefold().split())
        if not requete:
            return list(liste_evenements)
        resultat = []
        for ev in liste_evenements:
            cible = " ".join(
                (
                    ev["note"],
                    ev["importance_label"],
                    libelle_chambres_evenement(ev),
                    formater_periode_incluse(ev["date_debut"], ev["date_fin"]),
                )
            ).casefold()
            if requete in cible:
                resultat.append(ev)
        return resultat

    def phrase_compteur(nombre: int) -> str:
        if nombre == 0:
            return "Aucun événement"
        if nombre == 1:
            return "1 événement"
        return f"{nombre} événements"

    def pastille_importance(libelle: str, couleur: str) -> None:
        texte = couleur_texte_lisible(couleur)
        ui.label(libelle).classes("px-2.5 py-0.5 rounded text-xs font-semibold [overflow-wrap:anywhere]").style(
            f"background-color: {couleur}; color: {texte};"
        )

    @ui.refreshable
    def tableau_evenements() -> None:
        lignes = correspondants()
        compteur.set_text(phrase_compteur(len(lignes)))
        if not lignes:
            message = (
                "Aucun événement enregistré. Créez-en un avec le formulaire ci-dessus."
                if not liste_evenements
                else "Aucun événement ne correspond à la recherche."
            )
            etat_vide("event_note" if not liste_evenements else "search_off", message)
            return
        with ui.element("div").classes("w-full border-b border-slate-200 evenements-entete"):
            for titre in ("Période (incluse)", "Chambres", "Importance", "Occupation", "Note", ""):
                ui.label(titre).classes("text-xs font-semibold text-ardoise")
        for ev in lignes:
            _ligne_evenement(ev)

    def _ligne_evenement(ev: dict) -> None:
        def modifier_celui_ci(ev: dict = ev) -> None:
            ouvrir_edition(ev)

        async def supprimer_celui_ci(ev: dict = ev) -> None:
            await retirer(ev["id"])

        with (
            ui.element("div")
            .classes("w-full border-b border-slate-100 text-sm evenements-ligne")
            .mark(f"ligne-evenement-{ev['id']}")
        ):
            ui.label(formater_periode_incluse(ev["date_debut"], ev["date_fin"])).classes(
                "ev-cell-periode tabular-nums"
            ).mark(f"periode-evenement-{ev['id']}")
            ui.label(libelle_chambres_evenement(ev)).classes("ev-cell-chambres [overflow-wrap:anywhere]").mark(
                f"chambres-evenement-{ev['id']}"
            )
            with ui.element("div").classes("ev-cell-importance").mark(f"importance-evenement-{ev['id']}"):
                pastille_importance(ev["importance_label"], ev["couleur"])
            with ui.element("div").classes("ev-cell-occupation").mark(f"occupation-evenement-{ev['id']}"):
                if ev["bloquer_reservations"]:
                    badge("Bloquée", "negative")
                else:
                    badge("Libre", "ardoise")
            ui.label(ev["note"] or "—").classes("ev-cell-note [overflow-wrap:anywhere]").mark(
                f"note-evenement-{ev['id']}"
            )
            with ui.element("div").classes("ev-cell-actions"):
                ui.button("Modifier", on_click=modifier_celui_ci).props("flat dense color=primary").mark(
                    f"modifier-evenement-{ev['id']}"
                )
                ui.button("Supprimer", on_click=supprimer_celui_ci).props("flat dense color=negative").mark(
                    f"supprimer-evenement-{ev['id']}"
                )

    @ui.refreshable
    def panneau_importances() -> None:
        with ui.column().classes("w-full gap-0 divide-y divide-slate-100 border-t border-slate-200"):
            for item in couleurs_importance:
                _ligne_importance(item)

    def _ligne_importance(item: dict) -> None:
        code = item["code"].value
        libelle = item["libelle"]
        couleur_actuelle = item["couleur"]
        couleur_defaut = item["couleur_defaut"]

        with ui.element("div").classes("w-full evenements-ligne-importance").mark(f"ligne-importance-{code}"):
            with ui.row().classes("items-center gap-3 no-wrap min-w-0 evenements-importance-identite"):
                apercu = (
                    ui.element("div")
                    .classes("w-8 h-8 rounded-md border border-slate-300 shrink-0")
                    .style(f"background-color: {couleur_actuelle};")
                    .mark(f"apercu-importance-{code}")
                )
                champ_libelle = (
                    ui.input("Nom", value=libelle)
                    .props("dense outlined")
                    .classes("evenements-importance-nom")
                    .mark(f"nom-importance-{code}")
                )

            with ui.row().classes("items-center gap-2 evenements-importance-controles"):
                champ_couleur = (
                    ui.color_input("Couleur", value=couleur_actuelle)
                    .props("dense outlined")
                    .classes("evenements-importance-couleur")
                    .mark(f"couleur-importance-{code}")
                )

                def maj_apercu(evenement, apercu=apercu) -> None:
                    valeur = (evenement.value or "").strip()
                    if len(valeur) == 7 and valeur.startswith("#"):
                        apercu.style(f"background-color: {valeur};")

                champ_couleur.on_value_change(maj_apercu)

                async def sauver_importance() -> None:
                    await appliquer_importance(code, champ_couleur.value or "", libelle=champ_libelle.value or "")

                async def retablir_defaut() -> None:
                    await appliquer_importance(code, couleur_defaut)

                ui.button("Enregistrer", on_click=sauver_importance).props("dense").classes("shrink-0").mark(
                    f"enregistrer-couleur-{code}"
                )
                bouton_defaut = (
                    ui.button("Couleur par défaut", on_click=retablir_defaut)
                    .props("flat dense color=ardoise")
                    .classes("shrink-0")
                    .mark(f"defaut-couleur-{code}")
                )
                if couleur_actuelle == couleur_defaut:
                    bouton_defaut.disable()

    async def recharger_tout() -> None:
        nonlocal liste_evenements, couleurs_importance
        lus_ev = await run_io(lister_evenements)
        lus_coul = await run_io(lister_couleurs_importance)
        if lus_ev is not None:
            liste_evenements = lus_ev
        if lus_coul is not None:
            couleurs_importance = lus_coul
        options = options_importance()
        importance.set_options(options)
        importance_edition.set_options(options)
        await tableau_evenements.refresh()
        await panneau_importances.refresh()

    async def appliquer_importance(code: str, couleur: str, *, libelle: str | None = None) -> None:
        nonlocal ecriture
        if ecriture:
            return
        ecriture = True
        try:
            modifie = await run_io(modifier_importance, code, couleur, libelle=libelle)
        except EvenementInvalide as erreur:
            ui.notify(str(erreur), type="warning")
        else:
            await recharger_tout()
            if modifie:
                message = (
                    "Couleur par défaut rétablie"
                    if libelle is None
                    else f"Importance « {libelle.strip()} » enregistrée"
                )
                ui.notify(message, type="positive")
        finally:
            ecriture = False

    async def filtrer(evenement) -> None:
        nonlocal recherche_texte
        recherche_texte = evenement.value or ""
        await tableau_evenements.refresh()

    def ouvrir_edition(ev: dict) -> None:
        nonlocal evenement_edite, synchronisation_edition
        evenement_edite = ev["id"]
        synchronisation_edition = True
        try:
            debut_edition.set_value(ev["date_debut"].isoformat())
            fin_edition.set_value(ev["date_fin"].isoformat())
            importance_edition.set_value(ev["importance"].value)
            toutes_edition.set_value(ev["toutes_chambres"])
            chambres_edition.set_value([cid for cid in ev["chambres_ids"] if cid in choix_chambres])
            chambres_edition.set_enabled(not ev["toutes_chambres"])
            bloquer_edition.set_value(ev["bloquer_reservations"])
            note_edition.set_value(ev["note"])
        finally:
            synchronisation_edition = False
        dialogue.open()

    async def ajouter() -> None:
        nonlocal ecriture
        if ecriture:
            return
        debut = _parser_date(date_debut.value)
        fin = _parser_date(date_fin.value)
        if debut is None or fin is None:
            ui.notify("Renseignez deux dates valides", type="warning")
            return
        ecriture = True
        bouton_creer.disable()
        try:
            await run_io(
                creer_evenement,
                date_debut=debut,
                date_fin=fin,
                importance=importance.value or ImportanceEvenement.bloquant.value,
                note=note.value or "",
                bloquer_reservations=bool(bloquer.value),
                chambres_ids=_ids_chambres_choisies(chambres.value),
                toutes_chambres=bool(toutes_chambres.value),
            )
        except EvenementInvalide as erreur:
            ui.notify(str(erreur), type="warning")
        else:
            note.set_value("")
            chambres.set_value([])
            toutes_chambres.set_value(False)
            chambres.set_enabled(True)
            await recharger_tout()
            ui.notify("Événement ajouté", type="positive")
        finally:
            ecriture = False
            bouton_creer.enable()

    async def enregistrer_edition() -> None:
        nonlocal ecriture
        if ecriture or evenement_edite is None:
            return
        debut = _parser_date(debut_edition.value)
        fin = _parser_date(fin_edition.value)
        if debut is None or fin is None:
            ui.notify("Renseignez deux dates valides", type="warning")
            return
        ecriture = True
        bouton_enregistrer.disable()
        try:
            modifie = await run_io(
                modifier_evenement,
                evenement_edite,
                date_debut=debut,
                date_fin=fin,
                importance=importance_edition.value or ImportanceEvenement.bloquant.value,
                note=note_edition.value or "",
                bloquer_reservations=bool(bloquer_edition.value),
                chambres_ids=_ids_chambres_choisies(chambres_edition.value),
                toutes_chambres=bool(toutes_edition.value),
            )
        except EvenementInvalide as erreur:
            ui.notify(str(erreur), type="warning")
        else:
            dialogue.close()
            await recharger_tout()
            if modifie:
                ui.notify("Événement modifié", type="positive")
        finally:
            ecriture = False
            bouton_enregistrer.enable()

    async def retirer(evenement_id: int) -> None:
        nonlocal ecriture
        if ecriture:
            return
        ecriture = True
        try:
            await run_io(supprimer_evenement, evenement_id)
        except EvenementInvalide as erreur:
            await recharger_tout()
            ui.notify(str(erreur), type="warning")
        else:
            await recharger_tout()
            ui.notify("Événement supprimé", type="positive")
        finally:
            ecriture = False

    with page(CHEMIN_EVENEMENTS, "Événement"):
        ui.query(".nicegui-content").classes("page-evenements")
        with ui.dialog() as dialogue, ui.card().classes("w-[32rem] max-w-full gap-3 p-4 sm:p-5"):
            ui.label("Modifier l'événement").classes("text-base font-semibold")
            with ui.element("div").classes("w-full grid grid-cols-1 sm:grid-cols-2 gap-3"):
                debut_edition = ui.input("Date de début").props("type=date").classes("w-full").mark("debut-edition")
                fin_edition = (
                    ui.input("Date de fin (incluse)").props("type=date").classes("w-full").mark("fin-edition")
                )
            importance_edition = (
                ui.select(options_importance(), label="Importance").classes("w-full").mark("importance-edition")
            )
            toutes_edition = ui.checkbox("Toutes les chambres").mark("toutes-chambres-edition")
            chambres_edition = (
                ui.select(choix_chambres, label="Chambres", multiple=True, value=[])
                .props("use-chips")
                .classes("w-full")
                .mark("chambres-edition")
            )
            bloquer_edition = ui.checkbox("Bloquer les réservations").mark("bloquer-edition")
            note_edition = ui.input("Note").classes("w-full").mark("note-edition")

            def _sur_importance_edition(e) -> None:
                if not synchronisation_edition:
                    bloquer_edition.set_value(e.value == ImportanceEvenement.bloquant.value)

            def _sur_toutes_edition(e) -> None:
                chambres_edition.set_enabled(not bool(e.value))

            importance_edition.on_value_change(_sur_importance_edition)
            toutes_edition.on_value_change(_sur_toutes_edition)

            with ui.row().classes("w-full justify-end gap-2 pt-2 flex-wrap"):
                ui.button("Annuler", on_click=dialogue.close).props("flat color=ardoise")
                bouton_enregistrer = ui.button("Enregistrer", on_click=enregistrer_edition).mark(
                    "enregistrer-evenement"
                )

        with ui.column().classes("w-full gap-4 min-w-0 evenements-conteneur"):
            with (
                ui.card()
                .props("flat bordered")
                .classes("w-full max-w-full rounded-lg px-3 sm:px-4 py-3 gap-3 min-w-0 overflow-hidden")
            ):
                ui.label("Nouvel événement").classes("text-sm font-semibold")
                if not choix_chambres:
                    with ui.row().classes("items-center gap-2 text-sm text-ardoise flex-wrap"):
                        ui.icon("info", size="1.1rem")
                        ui.label("Aucune chambre n'est encore configurée.")
                        ui.link("Ajouter une chambre", CHEMIN_GESTION_CHAMBRES).classes(
                            "text-primary font-medium no-underline hover:underline"
                        )
                with ui.element("div").classes("w-full evenements-form-champs"):
                    date_debut = (
                        ui.input("Date de début", value=aujourd_hui.isoformat())
                        .props("type=date")
                        .classes("w-full min-w-0")
                        .mark("evenement-debut")
                    )
                    date_fin = (
                        ui.input("Date de fin (incluse)", value=aujourd_hui.isoformat())
                        .props("type=date")
                        .classes("w-full min-w-0")
                        .mark("evenement-fin")
                    )
                    importance = (
                        ui.select(
                            options_importance(),
                            label="Importance",
                            value=ImportanceEvenement.bloquant.value,
                        )
                        .classes("w-full min-w-0")
                        .mark("evenement-importance")
                    )
                    chambres = (
                        ui.select(choix_chambres, label="Chambres", multiple=True, value=[])
                        .props("use-chips")
                        .classes("w-full min-w-0")
                        .mark("evenement-chambres")
                    )
                with ui.row().classes("w-full items-center gap-x-4 gap-y-1 flex-wrap"):
                    toutes_chambres = ui.checkbox("Toutes les chambres", value=False).mark("evenement-toutes-chambres")
                    bloquer = ui.checkbox("Bloquer les réservations", value=True).mark("evenement-bloquer")
                with ui.element("div").classes("w-full evenements-form-action"):
                    note = (
                        ui.input("Note", placeholder="Motif ou information affichée au survol sur le planning…")
                        .classes("w-full min-w-0 flex-1")
                        .mark("evenement-note")
                    )
                    bouton_creer = (
                        ui.button("Ajouter l'événement", icon="add", on_click=ajouter)
                        .classes("evenements-bouton-creer shrink-0")
                        .mark("creer-evenement")
                    )

                def _ajuster_fin(e) -> None:
                    d1 = _parser_date(e.value)
                    d2 = _parser_date(date_fin.value)
                    if d1 is not None and (d2 is None or d2 < d1):
                        date_fin.set_value(d1.isoformat())

                def _sur_importance_creation(e) -> None:
                    bloquer.set_value(e.value == ImportanceEvenement.bloquant.value)

                def _sur_toutes_creation(e) -> None:
                    chambres.set_enabled(not bool(e.value))

                date_debut.on_value_change(_ajuster_fin)
                importance.on_value_change(_sur_importance_creation)
                toutes_chambres.on_value_change(_sur_toutes_creation)

            with (
                ui.card()
                .props("flat bordered")
                .classes("w-full max-w-full rounded-lg p-0 gap-0 min-w-0 overflow-hidden")
            ):
                with ui.row().classes(
                    "w-full items-center justify-between gap-3 px-3 sm:px-4 py-3 border-b border-slate-200 flex-wrap"
                ):
                    compteur = ui.label().classes("text-sm text-ardoise")
                    recherche = (
                        ui.input(placeholder="Rechercher un événement…")
                        .props("clearable")
                        .classes("w-full sm:w-80 md:w-96 max-w-full")
                        .on_value_change(filtrer)
                        .mark("recherche-evenement")
                    )
                    with recherche.add_slot("prepend"):
                        ui.icon("search", size="1.1rem")
                tableau_evenements()

            with (
                ui.card()
                .props("flat bordered")
                .classes("w-full max-w-full rounded-lg p-0 gap-0 min-w-0 overflow-hidden")
            ):
                with ui.column().classes("w-full px-3 sm:px-4 py-3 gap-0.5"):
                    ui.label("Gestion de l'importance").classes("text-sm font-semibold")
                    ui.label("Personnalisez le nom et la couleur de chaque niveau.").classes("text-xs text-ardoise")
                panneau_importances()
