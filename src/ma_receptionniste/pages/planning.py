from collections.abc import Callable, Mapping
from datetime import date, timedelta

from nicegui import app, events, run, ui

from ma_receptionniste.consultations import STATUT_SEJOUR, charger_planning, nom_planning, segments
from ma_receptionniste.pages.layout import CHEMIN_PARAMETRES, etat_vide, fermer_reservation, page
from ma_receptionniste.pages.theme import JOURS, MOIS, date_courte
from ma_receptionniste.saisie import basculer_etat, deloger_sejours, verifier_delogements
from ma_receptionniste.sejours import BrouillonDelogement, ChambreOccupee, SejourInvalide

GRILLE = "grid-template-columns: 13rem repeat(7, minmax(7.5rem, 1fr)); min-width: 65.5rem;"

_CSS_DELOGEMENT = """
.delogement-cible {
  background-color: #f7efe3 !important;
  box-shadow: inset 0 1px 0 0 var(--q-accent, #c08a3e), inset 0 -1px 0 0 var(--q-accent, #c08a3e);
}
"""

_JS_DRAGSTART = """(e) => {
  const carte = e.target.closest('[data-sejour-id]');
  if (!carte) return;
  const id = carte.dataset.sejourId;
  e.currentTarget.dataset.dragSejourId = id;
  if (e.dataTransfer) {
    e.dataTransfer.setData('text/plain', id);
    e.dataTransfer.effectAllowed = 'move';
  }
  carte.classList.add('opacity-40');
}"""

_JS_DRAGOVER = """(e) => {
  const grille = e.currentTarget;
  if (!grille.dataset.dragSejourId) return;
  const cellule = e.target.closest('[data-chambre-id]');
  if (!cellule) return;
  const cible = cellule.dataset.chambreId;
  if (!/^\\d+$/.test(cible)) return;
  e.preventDefault();
  if (e.dataTransfer) e.dataTransfer.dropEffect = 'move';
  if (grille.dataset.dragChambreId === cible) return;
  grille.querySelectorAll('.delogement-cible').forEach((el) => el.classList.remove('delogement-cible'));
  grille.querySelectorAll(`[data-chambre-id="${cible}"]`).forEach((el) => el.classList.add('delogement-cible'));
  grille.dataset.dragChambreId = cible;
}"""

_JS_DRAGLEAVE = """(e) => {
  const grille = e.currentTarget;
  if (e.relatedTarget && grille.contains(e.relatedTarget)) return;
  grille.querySelectorAll('.delogement-cible').forEach((el) => el.classList.remove('delogement-cible'));
  delete grille.dataset.dragChambreId;
}"""

_JS_DRAGEND = """(e) => {
  const grille = e.currentTarget;
  grille.querySelectorAll('.delogement-cible').forEach((el) => el.classList.remove('delogement-cible'));
  grille.querySelectorAll('[data-sejour-id].opacity-40').forEach((el) => el.classList.remove('opacity-40'));
  delete grille.dataset.dragSejourId;
  delete grille.dataset.dragChambreId;
}"""

_JS_DROP = """(e) => {
  const grille = e.currentTarget;
  const brut = (e.dataTransfer?.getData('text/plain') || grille.dataset.dragSejourId || '').trim();
  const cellule = e.target.closest('[data-chambre-id]');
  grille.querySelectorAll('.delogement-cible').forEach((el) => el.classList.remove('delogement-cible'));
  grille.querySelectorAll('[data-sejour-id].opacity-40').forEach((el) => el.classList.remove('opacity-40'));
  delete grille.dataset.dragSejourId;
  delete grille.dataset.dragChambreId;
  if (!cellule || !brut) return;
  e.preventDefault();
  const sejourId = Number(brut);
  const chambreId = Number(cellule.dataset.chambreId);
  if (Number.isInteger(sejourId) && sejourId > 0 && Number.isInteger(chambreId) && chambreId > 0) {
    emit({ sejour_id: sejourId, chambre_id: chambreId });
  }
}"""


def _lundi(jour: date) -> date:
    return jour - timedelta(days=jour.weekday())


def _periode(lundi: date) -> str:
    dimanche = lundi + timedelta(days=6)
    debut = f"{lundi.day} {MOIS[lundi.month - 1]}" if lundi.month != dimanche.month else str(lundi.day)
    return f"Du {debut} au {dimanche.day} {MOIS[dimanche.month - 1]} {dimanche.year}"


def _parser_depot(brut: object) -> tuple[int, int] | None:
    if not isinstance(brut, Mapping):
        return None
    sejour_id = brut.get("sejour_id")
    chambre_id = brut.get("chambre_id")
    if isinstance(sejour_id, bool) or not isinstance(sejour_id, int) or sejour_id <= 0:
        return None
    if isinstance(chambre_id, bool) or not isinstance(chambre_id, int) or chambre_id <= 0:
        return None
    return sejour_id, chambre_id


@ui.page("/")
async def planning() -> None:
    ui.add_css(_CSS_DELOGEMENT, shared=False)
    aujourd_hui = date.today()
    lundi = _lundi(aujourd_hui)
    brouillon: BrouillonDelogement | None = None
    sauvegarde_en_cours = False
    origines_visibles: dict[int, int] = {}
    chambres_visibles: set[int] = set()

    async def aller_a(nouveau_lundi: date) -> None:
        nonlocal lundi
        lundi = nouveau_lundi
        await contenu.refresh()

    async def basculer(chambre_id: int) -> None:
        await run.io_bound(basculer_etat, chambre_id)
        await contenu.refresh()

    async def basculer_delogement() -> None:
        nonlocal brouillon, sauvegarde_en_cours
        if sauvegarde_en_cours:
            return
        if brouillon is None:
            fermer_reservation()
            brouillon = BrouillonDelogement()
            await contenu.refresh()
            return
        if brouillon.est_vide:
            brouillon = None
            await contenu.refresh()
            return
        sauvegarde_en_cours = True
        try:
            deplaces = await run.io_bound(deloger_sejours, brouillon.deplacements, app.storage.user.get("user_id"))
        except (ChambreOccupee, SejourInvalide) as erreur:
            ui.notify(str(erreur), type="negative")
            return
        finally:
            sauvegarde_en_cours = False
        brouillon = None
        if deplaces == 1:
            ui.notify("1 séjour délogé", type="positive")
        elif deplaces > 1:
            ui.notify(f"{deplaces} séjours délogés", type="positive")
        await contenu.refresh()

    async def annuler_delogement() -> None:
        nonlocal brouillon
        if brouillon is None or sauvegarde_en_cours:
            return
        brouillon = None
        await contenu.refresh()

    async def sur_depot(evenement: events.GenericEventArguments) -> None:
        nonlocal brouillon
        if brouillon is None or sauvegarde_en_cours:
            return
        depot = _parser_depot(evenement.args)
        if depot is None:
            return
        sejour_id, chambre_cible_id = depot
        if sejour_id not in origines_visibles or chambre_cible_id not in chambres_visibles:
            return
        candidat = brouillon.deplacer(
            sejour_id=sejour_id,
            chambre_cible_id=chambre_cible_id,
            chambre_origine_id=origines_visibles[sejour_id],
        )
        if candidat is brouillon:
            return
        brouillon_initial = brouillon
        if not candidat.est_vide:
            try:
                await run.io_bound(verifier_delogements, candidat.deplacements)
            except (ChambreOccupee, SejourInvalide) as erreur:
                ui.notify(str(erreur), type="warning")
                return
        if brouillon is not brouillon_initial or sauvegarde_en_cours:
            return
        brouillon = candidat
        await contenu.refresh()

    @ui.refreshable
    async def contenu() -> None:
        nonlocal origines_visibles, chambres_visibles
        jours = [lundi + timedelta(days=offset) for offset in range(7)]
        data = await run.io_bound(charger_planning, lundi, lundi + timedelta(days=7))
        origines_visibles = {sejour["id"]: sejour["chambre_id"] for sejour in data["sejours"]}
        chambres_visibles = {chambre["id"] for chambre in data["chambres"]}
        mode_delogement = brouillon is not None
        if brouillon is None:
            sejours_affiches = data["sejours"]
        else:
            sejours_affiches = [
                {
                    **sejour,
                    "chambre_id": brouillon.chambre_de(sejour["id"], sejour["chambre_id"]),
                    "deloge": brouillon.est_deplace(sejour["id"]),
                }
                for sejour in data["sejours"]
            ]

        with ui.row().classes("w-full items-center gap-2"):
            ui.button(icon="chevron_left", on_click=lambda: aller_a(lundi - timedelta(days=7))).props(
                "outline dense color=ardoise"
            ).tooltip("Semaine précédente")
            ui.button("Aujourd'hui", on_click=lambda: aller_a(_lundi(aujourd_hui))).props("outline color=ardoise")
            ui.button(icon="chevron_right", on_click=lambda: aller_a(lundi + timedelta(days=7))).props(
                "outline dense color=ardoise"
            ).tooltip("Semaine suivante")
            ui.label(_periode(lundi)).classes("text-base font-medium ml-2")
            if mode_delogement:
                with (
                    ui.button("Délogement : ON", icon="swap_vert", on_click=basculer_delogement)
                    .props("color=accent")
                    .classes("ml-2")
                ):
                    if brouillon.nombre_modifications:
                        ui.badge(str(brouillon.nombre_modifications)).props("color=white text-color=accent").classes(
                            "ml-2 font-semibold"
                        )
                ui.button("Annuler", on_click=annuler_delogement).props("outline color=ardoise")
            else:
                ui.button("Délogement : OFF", icon="swap_vert", on_click=basculer_delogement).props(
                    "outline color=ardoise"
                ).classes("ml-2")
            ui.space()
            for statut in STATUT_SEJOUR.values():
                if statut.couleur == "negative":
                    continue
                with ui.row().classes("items-center gap-1.5 text-xs text-ardoise"):
                    ui.element("div").classes(f"w-2.5 h-2.5 rounded-sm bg-{statut.couleur}")
                    ui.label(statut.libelle)
        with ui.card().props("flat bordered").classes("w-full p-0 overflow-hidden rounded-lg"):
            if not data["chambres"]:
                etat_vide("bed", "Aucune chambre n'est encore configurée.", "Ajouter une chambre", CHEMIN_PARAMETRES)
                return
            _grille(
                jours,
                aujourd_hui,
                data["chambres"],
                sejours_affiches,
                basculer,
                mode_delogement=mode_delogement,
                sur_depot=sur_depot,
            )

    with page("/", "Planning"):
        await contenu()


def _grille(
    jours: list[date],
    aujourd_hui: date,
    chambres: list[dict],
    sejours: list[dict],
    basculer: Callable[[int], object],
    *,
    mode_delogement: bool,
    sur_depot: Callable[[events.GenericEventArguments], object],
) -> None:
    with ui.element("div").classes("w-full overflow-x-auto"):
        grille = ui.element("div").classes("grid text-sm").style(GRILLE).mark("grille-planning")
        if mode_delogement:
            grille.on("dragstart", handler=None, js_handler=_JS_DRAGSTART)
            grille.on("dragover", handler=None, js_handler=_JS_DRAGOVER)
            grille.on("dragleave", handler=None, js_handler=_JS_DRAGLEAVE)
            grille.on("dragend", handler=None, js_handler=_JS_DRAGEND)
            grille.on("drop", handler=sur_depot, args=["sejour_id", "chambre_id"], js_handler=_JS_DROP)
        with grille:
            with ui.element("div").classes(
                "sticky left-0 z-20 bg-white border-b border-r border-slate-200 px-3 flex items-end pb-1.5"
            ):
                ui.label("Chambre").classes("text-xs font-semibold text-ardoise")
            for jour in jours:
                _entete_jour(jour, aujourd_hui)
            for chambre in chambres:
                _ligne(chambre, jours, aujourd_hui, sejours, basculer, mode_delogement=mode_delogement)


def _fond(jour: date, aujourd_hui: date) -> str:
    if jour == aujourd_hui:
        return "bg-primary-pale"
    return "bg-slate-50" if jour.weekday() >= 5 else ""


def _entete_jour(jour: date, aujourd_hui: date) -> None:
    couleur = "text-primary" if jour == aujourd_hui else "text-ardoise"
    with ui.column().classes(
        f"{_fond(jour, aujourd_hui)} border-b border-r border-slate-200 items-center gap-0 py-1.5"
    ):
        ui.label(JOURS[jour.weekday()][:3] + ".").classes(f"text-[11px] uppercase tracking-wide {couleur}")
        ui.label(str(jour.day)).classes(f"text-base font-semibold tabular-nums leading-tight {couleur}")


def _ligne(
    chambre: dict,
    jours: list[date],
    aujourd_hui: date,
    sejours: list[dict],
    basculer: Callable[[int], object],
    *,
    mode_delogement: bool,
) -> None:
    prete = chambre["etat"] == "pret"
    entete = ui.row().classes(
        "sticky left-0 z-10 bg-white border-b border-r border-slate-200 px-3 h-10 items-center gap-2 no-wrap"
    )
    if mode_delogement:
        entete.props(f'data-chambre-id="{chambre["id"]}"')
    with entete:
        with (
            ui.element("button")
            .classes("w-5 h-5 flex items-center justify-center rounded-full hover:bg-slate-100 cursor-pointer")
            .on("click", lambda chambre_id=chambre["id"]: basculer(chambre_id))
        ):
            ui.element("div").classes("w-2.5 h-2.5 rounded-full " + ("bg-positive" if prete else "bg-warning"))
            ui.tooltip(f"{chambre['etat_label']} · cliquer pour basculer")
        ui.label(chambre["nom"]).classes("font-semibold tabular-nums")
        if chambre["type_chambre"]:
            ui.label(chambre["type_chambre"]).classes("text-xs text-ardoise truncate")
    lignes = [sejour for sejour in sejours if sejour["chambre_id"] == chambre["id"]]
    position = 0
    for bloc in segments(jours, lignes):
        jour = jours[position]
        position += bloc["longueur"]
        sejour = bloc["sejour"]
        if sejour is None:
            case = ui.element("div").classes(f"h-10 border-b border-r border-slate-200 {_fond(jour, aujourd_hui)}")
            if mode_delogement:
                case.props(f'data-chambre-id="{chambre["id"]}"')
            continue
        _bloc(sejour, bloc["longueur"], jours, chambre_id=chambre["id"], mode_delogement=mode_delogement)


def _bloc(
    sejour: dict,
    longueur: int,
    jours: list[date],
    *,
    chambre_id: int,
    mode_delogement: bool,
) -> None:
    couleur = STATUT_SEJOUR[sejour["statut"]].couleur
    nom = nom_planning(sejour["nom"], sejour["statut"])
    arrondi = ("rounded-l-none" if sejour["date_debut"] < jours[0] else "") + (
        " rounded-r-none" if sejour["date_fin"] > jours[-1] + timedelta(days=1) else ""
    )
    cellule = ui.element("div").classes(f"col-span-{longueur} h-10 border-b border-r border-slate-200 p-1")
    if mode_delogement:
        cellule.props(f'data-chambre-id="{chambre_id}"')
    with cellule:
        curseur = "cursor-grab active:cursor-grabbing" if mode_delogement else "cursor-pointer"
        surbrillance = "ring-2 ring-accent" if sejour.get("deloge") else ""
        carte = ui.element("div").classes(
            f"h-full rounded-md bg-{couleur}-soft text-{couleur} flex items-stretch overflow-hidden "
            f"{curseur} transition-shadow hover:shadow-md {arrondi} {surbrillance}"
        )
        if mode_delogement:
            carte.props(f'draggable="true" data-sejour-id="{sejour["id"]}"')
        else:
            carte.on(
                "click",
                lambda reservation_id=sejour["reservation_id"]: ui.navigate.to(f"/reservations/{reservation_id}"),
            )
        with carte:
            ui.element("div").classes(f"w-1 shrink-0 bg-{couleur}")
            if mode_delogement:
                ui.icon("drag_indicator", size="14px").classes("self-center opacity-50 ml-1 shrink-0")
            with ui.column().classes("gap-0 px-2 justify-center min-w-0"):
                ui.label(nom).classes("text-[13px] font-semibold leading-tight truncate")
                if sejour["partenaire"]:
                    ui.label(sejour["partenaire"]).classes("text-[11px] leading-tight opacity-75 truncate")
            periode = f"{date_courte(sejour['date_debut'])} → {date_courte(sejour['date_fin'])}"
            ui.tooltip(" · ".join(filter(None, (nom, sejour["partenaire"], periode))))
