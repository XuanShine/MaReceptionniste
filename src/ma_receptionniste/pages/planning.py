from asyncio import Lock
from collections import defaultdict
from collections.abc import Callable, Mapping
from datetime import date, timedelta
from html import escape
from itertools import pairwise

from nicegui import app, events, ui

from ma_receptionniste.consultations import (
    ETAT_LABEL,
    STATUT_SEJOUR,
    charger_planning,
    nom_planning,
    options_types_chambre,
    repartir_sous_lignes,
)
from ma_receptionniste.facturation import centimes, format_euros
from ma_receptionniste.models import EtatChambre, HauteurPlanning, ReglagesPlanning, StatutReservation
from ma_receptionniste.pages.evenements import formater_periode_incluse
from ma_receptionniste.pages.layout import (
    CHEMIN_GESTION_CHAMBRES,
    commande_affichage_menu,
    etat_vide,
    fermer_reservation,
    nouvelle_reservation,
    page,
)
from ma_receptionniste.pages.theme import JOURS, MOIS, couleur_texte_lisible, date_courte, date_heure
from ma_receptionniste.reglages_planning import ZOOMS, lire_reglages_planning
from ma_receptionniste.saisie import basculer_etat, deloger_sejours, verifier_delogements
from ma_receptionniste.sejours import BrouillonDelogement, SejourInvalide
from ma_receptionniste.tenant import run_io

_LARGEUR_CHAMBRE_PX = 208
_LARGEUR_CHAMBRE_REDUITE_PX = 48
_CLE_COLONNE_CHAMBRE_REDUITE = "planning_colonne_chambre_reduite"
_EnteteChambre = tuple[ui.row, ui.element, ui.label, ui.label | None]


def _colonne_chambre_reduite() -> bool:
    return bool(app.storage.user.get(_CLE_COLONNE_CHAMBRE_REDUITE, False))


def _largeur_colonne_chambre(reduite: bool) -> int:
    return _LARGEUR_CHAMBRE_REDUITE_PX if reduite else _LARGEUR_CHAMBRE_PX


def _texte_reduction_chambre(reduite: bool) -> str:
    return "Agrandir la colonne Chambre" if reduite else "Réduire la colonne Chambre"

_PALETTE_TYPES = (
    ("#dbeafe", "#1d4ed8"),
    ("#dcfce7", "#15803d"),
    ("#fef3c7", "#b45309"),
    ("#fce7f3", "#be185d"),
    ("#ede9fe", "#6d28d9"),
    ("#ccfbf1", "#0f766e"),
    ("#ffedd5", "#c2410c"),
    ("#e0f2fe", "#0369a1"),
)

_PALETTE_PRODUITS_RECURRENTS = (
    ("#ede9fe", "#6d28d9"),
    ("#ccfbf1", "#0f766e"),
    ("#ffedd5", "#c2410c"),
    ("#fce7f3", "#be185d"),
    ("#e0f2fe", "#0369a1"),
    ("#ecfccb", "#3f6212"),
    ("#fae8ff", "#a21caf"),
    ("#fef3c7", "#b45309"),
)
_COULEUR_PRODUIT_ZERO = ("#f1f5f9", "#94a3b8")


def _couleurs_types(types_chambre: Mapping[int, str]) -> dict[int, tuple[str, str]]:
    ids_types = sorted(types_chambre, key=types_chambre.__getitem__)
    couleurs = dict(zip(ids_types, _PALETTE_TYPES, strict=False))
    for i, type_id in enumerate(ids_types[len(_PALETTE_TYPES) :]):
        teinte = (i * 137.508) % 360  # Le pas de l'angle d'or espace les teintes successives.
        couleurs[type_id] = (f"hsl({teinte:.3f}, 72%, 90%)", f"hsl({teinte:.3f}, 75%, 29%)")
    return couleurs


def _couleurs_produits_recurrents(produits: list[str]) -> dict[str, tuple[str, str]]:
    noms = sorted(produits, key=str.casefold)
    couleurs = dict(zip(noms, _PALETTE_PRODUITS_RECURRENTS, strict=False))
    for i, nom in enumerate(noms[len(_PALETTE_PRODUITS_RECURRENTS) :]):
        teinte = (i * 137.508) % 360
        couleurs[nom] = (f"hsl({teinte:.3f}, 72%, 90%)", f"hsl({teinte:.3f}, 75%, 29%)")
    return couleurs


_HAUTEURS_LIGNE_PX = {
    HauteurPlanning.compacte: 34,
    HauteurPlanning.normale: 40,
    HauteurPlanning.large: 52,
}

_MARGE_GAUCHE_RECENTRAGE = 7
_MARGE_DROITE_RECENTRAGE = 45
_PAS_EXTENSION = 30
_SEUIL_BORD_JOURS = 4
_PAS_FLECHES_JOURS = 2

_CSS_PLANNING = """
.entete-jour-aujourdhui {
  background-color: var(--q-negative, #c53030);
  background-image: linear-gradient(135deg, var(--q-negative, #c53030) 15%, var(--q-ardoise, #64748b) 100%);
}
.hauteur-ligne-planning {
  height: var(--planning-hauteur-ligne);
}
.cellule-sejour-planning {
  padding-block: var(--planning-marge-sejour, 4px);
}
.fond-ligne-planning {
  --planning-fond-aujourdhui: var(--q-primary-pale, #f3f8f9);
  background-image:
    linear-gradient(to left, var(--color-slate-200, #e2e8f0) 1px, transparent 1px),
    linear-gradient(var(--planning-fond-aujourdhui), var(--planning-fond-aujourdhui)),
    linear-gradient(to right, var(--planning-fond-week-end, var(--color-slate-50, #f8fafc))
      0 calc(2 * var(--planning-largeur-jour)),
      transparent calc(2 * var(--planning-largeur-jour)));
  background-size:
    var(--planning-largeur-jour) 100%, var(--planning-largeur-jour) 100%,
    calc(7 * var(--planning-largeur-jour)) 100%;
  background-position: left top, var(--planning-aujourdhui) top, var(--planning-samedi) top;
  background-repeat: repeat-x, no-repeat, repeat-x;
}
.fond-ligne-planning.delogement-cible {
  --planning-fond-week-end: transparent;
  --planning-fond-aujourdhui: transparent;
}
.case-evenement-planning.delogement-cible {
  background-image: none;
}
.case-evenement-planning {
  background-image: linear-gradient(to left, rgba(148, 163, 184, 0.35) 1px, transparent 1px);
  background-size: var(--planning-largeur-jour) 100%;
  background-position: left top;
  background-repeat: repeat-x;
}
.case-evenement-planning.case-evenement-bloquee {
  background-image:
    linear-gradient(to left, rgba(148, 163, 184, 0.4) 1px, transparent 1px),
    repeating-linear-gradient(-45deg, rgba(15, 23, 42, 0.09) 0 5px, transparent 5px 11px);
  background-size: var(--planning-largeur-jour) 100%, auto;
  background-position: left top, left top;
  background-repeat: repeat-x, repeat;
}
.delogement-cible {
  background-color: #f7efe3 !important;
  box-shadow: inset 0 1px 0 0 var(--q-accent, #c08a3e), inset 0 -1px 0 0 var(--q-accent, #c08a3e);
}
[data-planning-scroll="1"][data-delogement="0"] {
  cursor: grab;
}
[data-planning-scroll="1"].planning-pan-actif,
[data-planning-scroll="1"].planning-pan-actif * {
  cursor: grabbing !important;
  user-select: none !important;
}
.infobulle-planning-carte {
  background-color: #ffffff !important;
  color: #1e293b !important;
  border: 1px solid #cbd5e1;
  border-radius: 0.5rem;
  box-shadow: 0 10px 25px -5px rgba(15, 23, 42, 0.18), 0 4px 10px -4px rgba(15, 23, 42, 0.1);
  padding: 0.625rem 0.75rem !important;
  font-size: 12px !important;
  line-height: 1.4;
  width: max-content;
  min-width: 15rem;
  max-width: 22rem;
  white-space: normal;
}
.planning-sticky-apres-chambre {
  left: var(--planning-largeur-chambre, 208px);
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

_JS_PLANNING = """
(() => {
  const LARGEUR_CHAMBRE_DEFAUT = 208;
  const SEUIL_BORD_JOURS = 4;
  const CLE_POSITION = 'ma-receptionniste.planning.position';
  let grilleInitialisee = null;
  let positionCourante = null;

  function largeurChambre(el) {
    return Number(el.dataset.largeurChambre) || LARGEUR_CHAMBRE_DEFAUT;
  }

  function ajouterJours(isoDebut, delta) {
    const [a, m, j] = isoDebut.split('-').map(Number);
    return new Date(Date.UTC(a, m - 1, j + delta));
  }

  function positionVisible(el) {
    const colPx = Number(el.dataset.colPx) || 88;
    const gauche = Math.max(0, el.scrollLeft);
    const index = Math.floor(gauche / colPx);
    return {
      jour: ajouterJours(el.dataset.debut, index).toISOString().slice(0, 10),
      fraction: (gauche - index * colPx) / colPx,
      haut: Math.max(0, el.scrollTop),
    };
  }

  function lirePosition() {
    try {
      if (performance.getEntriesByType('navigation')[0]?.type !== 'reload') {
        sessionStorage.removeItem(CLE_POSITION);
        return null;
      }
      return JSON.parse(sessionStorage.getItem(CLE_POSITION));
    } catch {
      return null;
    }
  }

  window.addEventListener('pagehide', () => {
    const position = grilleInitialisee?.isConnected ? positionVisible(grilleInitialisee) : positionCourante;
    if (!position) return;
    try {
      sessionStorage.setItem(CLE_POSITION, JSON.stringify(position));
    } catch {
      // Le stockage peut être bloqué par le navigateur.
    }
  });

  function emettrePosition(el) {
    const colPx = Number(el.dataset.colPx) || 88;
    const nbJours = Number(el.dataset.nbJours) || 1;
    const ancreIndex = Math.max(0, Math.min(nbJours - 1, Math.floor(el.scrollLeft / colPx)));
    const offsetPx = Math.max(0, Math.round(el.scrollLeft - ancreIndex * colPx));
    const largeurGrille = Math.max(colPx, el.clientWidth - largeurChambre(el));
    const nbVisibles = Math.max(1, Math.round(largeurGrille / colPx));
    el.dispatchEvent(new CustomEvent('planningposition', {
      detail: { ancre_index: ancreIndex, offset_px: offsetPx, nb_visibles: nbVisibles },
    }));
  }

  function bind(el) {
    let timer = null;
    let panActif = false;
    let panDeplace = false;
    let departX = 0;
    let departScroll = 0;

    el.addEventListener('scroll', () => {
      if (!el.isConnected) return;
      positionCourante = positionVisible(el);
      if (Number(el.dataset.ignoreScrollUntil || 0) > Date.now()) return;
      const colPx = Number(el.dataset.colPx) || 88;
      const nbJours = Number(el.dataset.nbJours) || 1;
      const debutIdx = Math.floor(el.scrollLeft / colPx);
      const nbVisibles = Math.max(1, Math.round(Math.max(colPx, el.clientWidth - largeurChambre(el)) / colPx));
      const presDuBord = debutIdx < SEUIL_BORD_JOURS || (debutIdx + nbVisibles) > (nbJours - SEUIL_BORD_JOURS);
      clearTimeout(timer);
      timer = setTimeout(() => {
        if (el.isConnected) emettrePosition(el);
      }, presDuBord ? 40 : 120);
    }, { passive: true });

    el.addEventListener('wheel', (e) => {
      if (e.ctrlKey) return;
      const defilerHorizontalement = e.deltaY !== 0 && e.deltaX === 0
        && (e.shiftKey || el.scrollHeight <= el.clientHeight + 2);
      const delta = defilerHorizontalement ? e.deltaY : e.deltaX;
      if (!delta) return;
      if ((delta < 0 && el.scrollLeft <= 0)
        || (delta > 0 && el.scrollLeft + el.clientWidth >= el.scrollWidth - 1)) {
        e.preventDefault();
        clearTimeout(timer);
        timer = setTimeout(() => {
          if (el.isConnected) emettrePosition(el);
        }, 40);
      } else if (defilerHorizontalement) {
        e.preventDefault();
        el.scrollLeft += delta;
      }
    }, { passive: false });

    el.addEventListener('mousedown', (e) => {
      if (e.button !== 0 || el.dataset.delogement !== '0') return;
      if (e.target.closest('[data-sejour-id], button, a, input, [role="button"], .cursor-pointer')) return;
      panActif = true;
      panDeplace = false;
      departX = e.clientX;
      departScroll = el.scrollLeft;
    });

    window.addEventListener('mousemove', (e) => {
      if (!panActif) return;
      const dx = e.clientX - departX;
      if (Math.abs(dx) > 4) {
        panDeplace = true;
        el.classList.add('planning-pan-actif');
      }
      if (panDeplace) el.scrollLeft = departScroll - dx;
    });

    window.addEventListener('mouseup', () => {
      if (!panActif) return;
      panActif = false;
      el.classList.remove('planning-pan-actif');
      if (panDeplace) setTimeout(() => { panDeplace = false; }, 50);
    });

    el.addEventListener('click', (e) => {
      if (panDeplace) {
        e.preventDefault();
        e.stopPropagation();
        panDeplace = false;
      }
    }, true);
  }

  function scrollToDayIndex(index, offsetPx, smooth) {
    const el = document.querySelector('[data-planning-scroll="1"]');
    if (!el) return;
    const colPx = Number(el.dataset.colPx) || 88;
    const cible = Math.max(0, index * colPx + (offsetPx || 0));
    el.dataset.ignoreScrollUntil = String(Date.now() + (smooth ? 450 : 120));
    el.scrollTo({ left: cible, behavior: smooth ? 'smooth' : 'auto' });
  }

  function syncAll() {
    const el = document.querySelector('[data-planning-scroll="1"]');
    if (!el || el === grilleInitialisee) return;
    grilleInitialisee = el;
    bind(el);
    const index = Number(el.dataset.ancreIndex || 0);
    const offsetPx = Number(el.dataset.ancreOffset || 0);
    const colPx = Number(el.dataset.colPx) || 88;
    el.dataset.ignoreScrollUntil = String(Date.now() + 120);
    el.scrollLeft = Math.max(0, index * colPx + offsetPx);
    el.scrollTop = positionCourante?.haut ?? Number(el.dataset.scrollTop || 0);
    positionCourante = positionVisible(el);
  }

  window.__planning = { lirePosition, syncAll, scrollToDayIndex };
})();
"""


def _fenetre_autour(centre: date) -> tuple[date, date]:
    return centre - timedelta(days=_MARGE_GAUCHE_RECENTRAGE), centre + timedelta(days=_MARGE_DROITE_RECENTRAGE)


def _groupes_mois(jours: list[date]) -> list[tuple[str, int]]:
    groupes: list[tuple[str, int]] = []
    courant: tuple[int, int] | None = None
    compte = 0
    for jour in jours:
        cle = (jour.year, jour.month)
        if cle != courant:
            if courant is not None:
                groupes.append((f"{MOIS[courant[1] - 1].capitalize()} {courant[0]}", compte))
            courant = cle
            compte = 1
        else:
            compte += 1
    if courant is not None:
        groupes.append((f"{MOIS[courant[1] - 1].capitalize()} {courant[0]}", compte))
    return groupes


def _style_grille(
    jours: list[date],
    aujourd_hui: date,
    col_px: int,
    largeur_chambre: int = _LARGEUR_CHAMBRE_PX,
) -> str:
    nb_jours = len(jours)
    largeur = largeur_chambre + nb_jours * col_px
    return (
        f"grid-template-columns: {largeur_chambre}px repeat({nb_jours}, {col_px}px); width: {largeur}px; "
        f"--planning-largeur-chambre: {largeur_chambre}px; "
        f"--planning-largeur-jour: {col_px}px; "
        f"--planning-aujourdhui: {(aujourd_hui - jours[0]).days * col_px}px; "
        f"--planning-samedi: {(5 - jours[0].weekday()) * col_px}px;"
    )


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


def _parser_position(brut: object) -> tuple[int, int, int | None] | None:
    if not isinstance(brut, Mapping):
        return None
    ancre_index = brut.get("ancre_index")
    offset_px = brut.get("offset_px", 0)
    nb_visibles = brut.get("nb_visibles")
    if isinstance(ancre_index, bool) or not isinstance(ancre_index, int) or ancre_index < 0:
        return None
    if isinstance(offset_px, bool) or not isinstance(offset_px, (int, float)) or offset_px < 0:
        return None
    if nb_visibles is not None and (
        isinstance(nb_visibles, bool) or not isinstance(nb_visibles, int) or nb_visibles <= 0
    ):
        return None
    return ancre_index, int(round(offset_px)), nb_visibles


def _parser_position_memorisee(brut: object) -> tuple[date, int | float, int | float] | None:
    if not isinstance(brut, Mapping):
        return None
    jour_iso = brut.get("jour")
    fraction = brut.get("fraction")
    haut = brut.get("haut")
    if not isinstance(jour_iso, str):
        return None
    if isinstance(fraction, bool) or not isinstance(fraction, (int, float)) or not 0 <= fraction < 1:
        return None
    if isinstance(haut, bool) or not isinstance(haut, (int, float)) or not 0 <= haut < float("inf"):
        return None
    try:
        jour = date.fromisoformat(jour_iso)
    except ValueError:
        return None
    premier_jour = date.min + timedelta(days=_MARGE_GAUCHE_RECENTRAGE)
    dernier_jour = date.max - timedelta(days=_MARGE_DROITE_RECENTRAGE)
    if not premier_jour <= jour <= dernier_jour:
        return None
    return jour, fraction, haut


@ui.page("/")
async def planning() -> None:
    ui.add_css(_CSS_PLANNING, shared=False)
    ui.add_body_html(f"<script>{_JS_PLANNING}</script>")
    aujourd_hui = date.today()
    reglages = await run_io(lire_reglages_planning)
    debut_initial = aujourd_hui - timedelta(days=reglages.jours_avant)
    fin_initiale = aujourd_hui + timedelta(days=reglages.jours_apres + 1)
    ancre_initiale = aujourd_hui - timedelta(days=min(reglages.jours_precedents, reglages.jours_avant))
    debut_fenetre, fin_fenetre, jour_ancre = debut_initial, fin_initiale, ancre_initiale
    offset_px = 0
    scroll_top: int | float = 0
    zoom: str = reglages.zoom
    brouillon: BrouillonDelogement | None = None
    produit_recurrent: str | None = None
    afficher_inactifs: bool = False
    sauvegarde_en_cours = False
    extension_en_cours = False
    origines_visibles: dict[int, int] = {}
    chambres_visibles: set[int] = set()
    scroll_zone: ui.element | None = None

    def _etendre_si_proche_bord(ancre: date, nb_visibles: int) -> bool:
        nonlocal debut_fenetre, fin_fenetre
        modifie = False
        if ancre - debut_fenetre < timedelta(days=_SEUIL_BORD_JOURS):
            debut_fenetre = min(debut_fenetre - timedelta(days=_PAS_EXTENSION), ancre - timedelta(days=_PAS_EXTENSION))
            modifie = True
        if fin_fenetre - (ancre + timedelta(days=nb_visibles)) < timedelta(days=_SEUIL_BORD_JOURS):
            fin_fenetre = max(
                fin_fenetre + timedelta(days=_PAS_EXTENSION),
                ancre + timedelta(days=nb_visibles + _PAS_EXTENSION),
            )
            modifie = True
        return modifie

    async def decaler_jours(delta: int) -> None:
        nonlocal jour_ancre, offset_px
        nouvelle_ancre = jour_ancre + timedelta(days=delta)
        jour_ancre = nouvelle_ancre
        offset_px = 0
        if _etendre_si_proche_bord(nouvelle_ancre, ZOOMS[zoom][0]):
            await contenu.refresh()
            return
        ancre_index = (jour_ancre - debut_fenetre).days
        if scroll_zone is not None:
            scroll_zone.props(f'data-ancre-index="{ancre_index}" data-ancre-offset="0"')
        ui.run_javascript(f"window.__planning?.scrollToDayIndex({ancre_index}, 0, true)")

    async def aller_a_date(valeur: object) -> None:
        nonlocal debut_fenetre, fin_fenetre, jour_ancre, offset_px
        if isinstance(valeur, date):
            cible = valeur
        elif isinstance(valeur, str) and valeur:
            try:
                cible = date.fromisoformat(valeur)
            except ValueError:
                return
        else:
            return
        if cible == aujourd_hui:
            await aller_aujourd_hui()
            return
        jour_ancre = cible - timedelta(days=1)
        offset_px = 0
        if not (
            debut_fenetre + timedelta(days=_SEUIL_BORD_JOURS)
            <= jour_ancre
            <= fin_fenetre - timedelta(days=ZOOMS[zoom][0] + _SEUIL_BORD_JOURS)
        ):
            debut_fenetre, fin_fenetre = _fenetre_autour(cible)
            await contenu.refresh()
            return
        ancre_index = max(0, (jour_ancre - debut_fenetre).days)
        if scroll_zone is not None:
            scroll_zone.props(f'data-ancre-index="{ancre_index}" data-ancre-offset="0"')
        ui.run_javascript(f"window.__planning?.scrollToDayIndex({ancre_index}, 0, true)")

    async def aller_aujourd_hui() -> None:
        nonlocal debut_fenetre, fin_fenetre, jour_ancre, offset_px
        debut_fenetre, fin_fenetre, jour_ancre = debut_initial, fin_initiale, ancre_initiale
        offset_px = 0
        await contenu.refresh()

    async def changer_zoom(evenement: events.ValueChangeEventArguments) -> None:
        nonlocal zoom, offset_px
        nouveau = evenement.value
        if not isinstance(nouveau, str) or nouveau not in ZOOMS or nouveau == zoom:
            return
        zoom = nouveau
        offset_px = 0
        await contenu.refresh()

    async def sur_position(evenement: events.GenericEventArguments) -> None:
        nonlocal jour_ancre, offset_px, extension_en_cours
        position = _parser_position(evenement.args)
        if position is None:
            return
        ancre_index, nouvel_offset, nb_visibles_client = position
        nb_jours = (fin_fenetre - debut_fenetre).days
        index_borne = min(ancre_index, max(0, nb_jours - 1))
        jour_ancre = debut_fenetre + timedelta(days=index_borne)
        offset_px = nouvel_offset
        if scroll_zone is not None:
            scroll_zone.props(f'data-ancre-index="{index_borne}" data-ancre-offset="{offset_px}"')
        if extension_en_cours:
            return
        nb_visibles = nb_visibles_client or ZOOMS[zoom][0]
        if _etendre_si_proche_bord(jour_ancre, nb_visibles):
            extension_en_cours = True
            try:
                await contenu.refresh()
            finally:
                extension_en_cours = False

    async def basculer_delogement() -> None:
        nonlocal brouillon, sauvegarde_en_cours, produit_recurrent
        if sauvegarde_en_cours:
            return
        if brouillon is None:
            fermer_reservation()
            produit_recurrent = None
            brouillon = BrouillonDelogement()
            await contenu.refresh()
            return
        if brouillon.est_vide:
            brouillon = None
            await contenu.refresh()
            return
        sauvegarde_en_cours = True
        try:
            deplaces = await run_io(deloger_sejours, brouillon.deplacements, app.storage.user.get("user_id"))
        except SejourInvalide as erreur:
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

    async def selectionner_produit_recurrent(nom: str | None) -> None:
        nonlocal produit_recurrent
        if produit_recurrent == nom:
            return
        produit_recurrent = nom
        await contenu.refresh()

    async def basculer_inactifs() -> None:
        nonlocal afficher_inactifs
        afficher_inactifs = not afficher_inactifs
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
                await run_io(verifier_delogements, candidat.deplacements)
            except SejourInvalide as erreur:
                ui.notify(str(erreur), type="warning")
                return
        if brouillon is not brouillon_initial or sauvegarde_en_cours:
            return
        brouillon = candidat
        await contenu.refresh()

    def definir_colonne_chambre_reduite(reduite: bool) -> None:
        app.storage.user[_CLE_COLONNE_CHAMBRE_REDUITE] = reduite

    @ui.refreshable
    async def contenu() -> None:
        nonlocal origines_visibles, chambres_visibles, scroll_zone, produit_recurrent
        nb_jours = (fin_fenetre - debut_fenetre).days
        jours = [debut_fenetre + timedelta(days=offset) for offset in range(nb_jours)]
        data = await run_io(charger_planning, debut_fenetre, fin_fenetre, inclure_inactifs=afficher_inactifs)
        if data is None or ui.context.client.is_deleted:
            return
        produits_recurrents: list[str] = data.get("produits_recurrents", [])
        if produit_recurrent is not None and produit_recurrent not in produits_recurrents:
            produit_recurrent = None
        produit_affiche = produit_recurrent
        palette_produits = _couleurs_produits_recurrents(produits_recurrents)
        couleur_produit_actif = palette_produits.get(produit_affiche) if produit_affiche is not None else None
        brouillon_affiche = brouillon
        mode_delogement = brouillon_affiche is not None
        types_chambre = await run_io(options_types_chambre) if mode_delogement else {}
        origines_visibles = {sejour["id"]: sejour["chambre_id"] for sejour in data["sejours"]}
        chambres_visibles = {chambre["id"] for chambre in data["chambres"]}
        if brouillon_affiche is None:
            sejours_affiches = data["sejours"]
        else:
            sejours_affiches = [
                {
                    **sejour,
                    "chambre_id": brouillon_affiche.chambre_de(sejour["id"], sejour["chambre_id"]),
                    "deloge": brouillon_affiche.est_deplace(sejour["id"]),
                }
                for sejour in data["sejours"]
            ]
        if produit_affiche is not None:
            sejours_affiches = [sejour for sejour in sejours_affiches if not sejour.get("inactif")]

        _, col_px = ZOOMS[zoom]
        ancre_index = max(0, min(nb_jours - 1, (jour_ancre - debut_fenetre).days))

        with ui.row().classes("w-full items-center gap-2 flex-wrap"):
            commande_affichage_menu()
            ui.button(
                icon="chevron_left",
                on_click=lambda: decaler_jours(-_PAS_FLECHES_JOURS),
            ).props("outline dense color=ardoise").tooltip("Glisser de 2 jours vers le passé").mark(
                "planning-precedent"
            )
            ui.button("Aujourd'hui", on_click=aller_aujourd_hui).props("outline color=ardoise")
            ui.button(
                icon="chevron_right",
                on_click=lambda: decaler_jours(_PAS_FLECHES_JOURS),
            ).props("outline dense color=ardoise").tooltip("Glisser de 2 jours vers le futur").mark("planning-suivant")
            with (
                ui.button(icon="calendar_month")
                .props("outline dense color=ardoise")
                .tooltip("Aller à une date")
                .mark("aller-date-planning")
            ):
                with ui.menu() as menu_date:

                    async def _sur_choix_date(e: events.ValueChangeEventArguments) -> None:
                        menu_date.close()
                        await aller_a_date(e.value)

                    ui.date(value=jour_ancre.isoformat(), on_change=_sur_choix_date).mark("calendrier-planning")
            ui.toggle(
                {cle: f"{jours}j" for cle, (jours, _) in ZOOMS.items()},
                value=zoom,
                on_change=changer_zoom,
            ).props("dense outline no-caps toggle-color=primary color=white text-color=ardoise").classes("ml-2").mark(
                "zoom-planning"
            )
            if brouillon_affiche is not None:
                with (
                    ui.button("Délogement : ON", icon="swap_vert", on_click=basculer_delogement)
                    .props("color=accent")
                    .classes("ml-2")
                ):
                    if brouillon_affiche.nombre_modifications:
                        ui.badge(str(brouillon_affiche.nombre_modifications)).props(
                            "color=white text-color=accent"
                        ).classes("ml-2 font-semibold")
                ui.button("Annuler", on_click=annuler_delogement).props("outline color=ardoise")
            else:
                ui.button("Délogement : OFF", icon="swap_vert", on_click=basculer_delogement).props(
                    "outline color=ardoise"
                ).classes("ml-2")
            libelle_produits = (
                f"Produits récurrents : {produit_affiche}" if produit_affiche is not None else "Produits récurrents"
            )
            bouton_produits = ui.button(libelle_produits, icon="repeat").mark("produits-recurrents-planning")
            if couleur_produit_actif is not None:
                fond_actif, texte_actif = couleur_produit_actif
                bouton_produits.props("outline icon-right=arrow_drop_down").style(
                    f"background-color: {fond_actif} !important; color: {texte_actif} !important;"
                )
            else:
                bouton_produits.props("outline color=ardoise icon-right=arrow_drop_down")
            with bouton_produits:
                with ui.menu().mark("menu-produits-recurrents"):
                    if not produits_recurrents:
                        with ui.menu_item(auto_close=True).props("dense disable"):
                            ui.item_section("Aucun produit récurrent").classes("text-xs text-ardoise")
                    else:
                        with (
                            ui.menu_item(
                                on_click=lambda: selectionner_produit_recurrent(None),
                                auto_close=True,
                            )
                            .props(f'dense{" active" if produit_affiche is None else ""}')
                            .mark("option-produit-recurrent-aucun")
                        ):
                            with ui.item_section().props("avatar").classes("min-w-0 pr-2"):
                                ui.icon(
                                    "radio_button_checked" if produit_affiche is None else "radio_button_unchecked",
                                    size="18px",
                                ).classes("text-primary" if produit_affiche is None else "text-ardoise")
                            ui.item_section("Aucun").classes("text-sm whitespace-nowrap")
                        ui.separator()
                        for index, nom_produit in enumerate(produits_recurrents):
                            est_selectionne = nom_produit == produit_affiche
                            _, texte_produit = palette_produits[nom_produit]
                            item = (
                                ui.menu_item(
                                    on_click=lambda n=nom_produit: selectionner_produit_recurrent(n),
                                    auto_close=True,
                                )
                                .props(f'dense{" active" if est_selectionne else ""}')
                                .mark("option-produit-recurrent", f"option-produit-recurrent-{index}")
                            )
                            item.props["data-produit-recurrent"] = nom_produit
                            with item:
                                with ui.item_section().props("avatar").classes("min-w-0 pr-2"):
                                    ui.icon(
                                        "radio_button_checked" if est_selectionne else "radio_button_unchecked",
                                        size="18px",
                                    ).style(f"color: {texte_produit};")
                                with ui.item_section():
                                    with ui.row().classes("items-center gap-2 no-wrap"):
                                        ui.element("span").classes("w-2.5 h-2.5 rounded-full shrink-0").style(
                                            f"background-color: {texte_produit};"
                                        )
                                        ui.label(nom_produit).classes("text-sm whitespace-nowrap")
            if produit_affiche is not None:
                (
                    ui.button(icon="close", on_click=lambda: selectionner_produit_recurrent(None))
                    .props("outline dense color=ardoise")
                    .tooltip("Afficher le planning normal")
                    .mark("effacer-produit-recurrent")
                )
            (
                ui.button(
                    "Annulées / No-show",
                    icon="visibility" if afficher_inactifs else "visibility_off",
                    on_click=basculer_inactifs,
                )
                .props(
                    f'{"color=secondary" if afficher_inactifs else "outline color=ardoise"} '
                    f'aria-pressed="{"true" if afficher_inactifs else "false"}"'
                )
                .tooltip("Afficher les réservations annulées et no-show en mode fantôme")
                .mark("toggle-annulees-planning")
            )
            ui.space()
            ui.button("Nouvelle réservation", icon="add", on_click=nouvelle_reservation)
        palette = _couleurs_types(types_chambre)
        if palette:
            types_visibles = {
                ligne["type_chambre_id"] for lignes in (data["chambres"], sejours_affiches) for ligne in lignes
            }
            palette = {type_id: couleurs for type_id, couleurs in palette.items() if type_id in types_visibles}
        if palette:
            with ui.row().classes("w-full items-center gap-3 flex-wrap").mark("legende-types-planning"):
                for type_id, (fond, texte) in palette.items():
                    with ui.row().classes("items-center gap-1 no-wrap"):
                        ui.element("div").classes("w-3 h-3 rounded-sm").style(
                            f"background-color: {fond}; border: 2px solid {texte};"
                        )
                        ui.label(types_chambre[type_id]).classes("text-xs text-ardoise")
        with ui.card().props("flat bordered").classes("w-full p-0 overflow-hidden rounded-lg"):
            if not data["chambres"]:
                scroll_zone = None
                etat_vide(
                    "bed",
                    "Aucune chambre n'est encore configurée.",
                    "Ajouter une chambre",
                    CHEMIN_GESTION_CHAMBRES,
                )
                return
            scroll_zone = _grille(
                jours,
                aujourd_hui,
                data["chambres"],
                sejours_affiches,
                data.get("evenements", ()),
                reglages=reglages,
                col_px=col_px,
                ancre_index=ancre_index,
                offset_px=offset_px,
                scroll_top=scroll_top,
                mode_delogement=mode_delogement,
                sur_depot=sur_depot,
                sur_position=sur_position,
                palette=palette,
                produit_recurrent=produit_affiche,
                couleur_produit=couleur_produit_actif,
                colonne_chambre_reduite=_colonne_chambre_reduite(),
                sur_colonne_chambre_reduite=definir_colonne_chambre_reduite,
            )
            ui.run_javascript("requestAnimationFrame(() => window.__planning?.syncAll())")

    with page("/", "Planning", afficher_entete=False, pleine_largeur=True, menu_masquable=True):
        # La grille est dans la première réponse. Lire la position avant bloquerait l'affichage
        # sur un aller-retour navigateur, y compris quand rien n'est mémorisé.
        await contenu()
        if ui.context.client.is_deleted:
            return
        try:
            position = _parser_position_memorisee(await ui.run_javascript("window.__planning?.lirePosition() ?? null"))
        except TimeoutError:
            position = None
        if ui.context.client.is_deleted or position is None:
            return
        jour, fraction, haut = position
        _, col_px = ZOOMS[zoom]
        nouvel_offset = min(col_px - 1, round(fraction * col_px))
        if (
            debut_fenetre <= jour < fin_fenetre
            and jour == jour_ancre
            and nouvel_offset == offset_px
            and haut == scroll_top
        ):
            return
        jour_ancre = jour
        offset_px = nouvel_offset
        scroll_top = haut
        if not debut_fenetre <= jour_ancre < fin_fenetre:
            debut_fenetre, fin_fenetre = _fenetre_autour(jour_ancre)
            await contenu.refresh()
        if scroll_zone is None or ui.context.client.is_deleted:
            return
        ancre_index = max(0, (jour_ancre - debut_fenetre).days)
        scroll_zone.props(
            f'data-ancre-index="{ancre_index}" data-ancre-offset="{offset_px}" data-scroll-top="{scroll_top}"'
        )
        # Appliquer la position après la synchronisation de la grille, même si elle vient d'être reconstruite.
        ui.run_javascript(
            "requestAnimationFrame(() => {"
            f" window.__planning?.scrollToDayIndex({ancre_index}, {offset_px}, false);"
            " const el = document.querySelector('[data-planning-scroll=\"1\"]');"
            f" if (el) el.scrollTop = {scroll_top};"
            "})"
        )


def _texte_infobulle_evenement(evenement: dict) -> str:
    periode = formater_periode_incluse(evenement["date_debut"], evenement["date_fin"])
    blocage = "Réservations bloquées" if evenement["bloquer_reservations"] else None
    return " · ".join(filter(None, (evenement["importance_label"], periode, blocage, evenement["note"])))


def _texte_infobulle_evenements(evenements: list[dict]) -> str:
    return "\n".join(_texte_infobulle_evenement(ev) for ev in evenements)


def _tronquer_texte(texte: str, limite: int = 160) -> str:
    propre = " ".join(texte.split())
    if len(propre) <= limite:
        return propre
    coupe = propre[: limite - 1].rstrip()
    if " " in coupe:
        coupe = coupe.rsplit(" ", 1)[0] or coupe
    return f"{coupe}…"


def _libelle_nuits(n: int) -> str:
    return "1 nuit" if n == 1 else f"{n} nuits"


def _libelle_occupation(adultes: int, enfants: int) -> str:
    morceaux = [f"{adultes} adulte{'s' if adultes > 1 else ''}"]
    if enfants > 0:
        morceaux.append(f"{enfants} enfant{'s' if enfants > 1 else ''}")
    return ", ".join(morceaux)


def _libelle_etage(etage: int) -> str:
    if etage == 0:
        return "RDC"
    if etage < 0:
        return f"Sous-sol {abs(etage)}"
    return f"Étage {etage}"


def _formater_produit_recurrent(item: dict) -> str:
    libelle = item["libelle"]
    qte_jour = item["quantite_par_jour"]
    nb_jours = item["nb_jours"]
    nb_nuits = item["nb_nuits_sejour"]
    if qte_jour is not None and nb_jours == nb_nuits:
        return f"{libelle} ({qte_jour}/j)"
    if qte_jour is not None:
        return f"{libelle} ({qte_jour}/j · {nb_jours} j)"
    return f"{libelle} ({item['total']} sur {nb_jours} j)"


def _formater_extras(ponctuelles: list[dict]) -> str:
    if len(ponctuelles) <= 2:
        return ", ".join(
            f"{item['libelle']} ×{item['quantite']} ({format_euros(item['montant_centimes'])})" for item in ponctuelles
        )
    premiers = ", ".join(item["libelle"] for item in ponctuelles[:2])
    reste = len(ponctuelles) - 2
    total = sum(item["montant_centimes"] for item in ponctuelles)
    return f"{premiers} + {reste} autre{'s' if reste > 1 else ''} ({format_euros(total)})"


def _texte_html(valeur: object) -> str:
    return escape(str(valeur), quote=False)


def _attr_html(valeur: object) -> str:
    return escape(str(valeur), quote=True)


def _ligne_html(texte: str, classes: str) -> str:
    return f'<div class="{classes}">{_texte_html(texte)}</div>'


def _separateur_infobulle() -> str:
    return '<div class="w-full h-px bg-slate-200"></div>'


def _html_infobulle_chambre(chambre: dict, etat: EtatChambre) -> str:
    classe_etat = "bg-positive-soft text-positive" if etat == EtatChambre.pret else "bg-warning-soft text-warning"
    nom_chambre = _texte_html(f"Chambre {chambre['nom']}")
    morceaux = [
        '<div class="row w-full items-center justify-between gap-2 no-wrap">'
        f'<div class="text-[13px] font-semibold text-slate-900">{nom_chambre}</div>'
        f'<div class="px-1.5 py-0.5 rounded text-[11px] font-medium shrink-0 {classe_etat}">'
        f"{_texte_html(ETAT_LABEL[etat])}</div></div>"
    ]
    etage = _libelle_etage(chambre.get("etage", 0))
    type_chambre = chambre.get("type_chambre")
    morceaux.append(_ligne_html(f"{etage} · {type_chambre}" if type_chambre else etage, "text-ardoise"))
    description = (chambre.get("type_description") or "").strip()
    if description:
        morceaux.append(_ligne_html(_tronquer_texte(description), "text-slate-700"))
    prix_defaut = chambre.get("type_prix_defaut")
    if prix_defaut is not None and prix_defaut > 0:
        morceaux.append(_ligne_html(f"Tarif par défaut : {format_euros(centimes(prix_defaut))}/nuit", "text-slate-700"))
    personnes = chambre.get("occupation_personnes")
    lits = (chambre.get("occupation_lits") or "").strip()
    if personnes is not None or lits:
        morceaux_occ = []
        if personnes is not None:
            morceaux_occ.append(f"{personnes} pers.")
        if lits:
            morceaux_occ.append(lits)
        morceaux.append(_ligne_html(f"Capacité : {' · '.join(morceaux_occ)}", "text-slate-700"))
    virtuelles = chambre.get("chambres_virtuelles") or []
    if virtuelles:
        morceaux.append(_ligne_html(f"Chambres virtuelles : {', '.join(virtuelles)}", "text-slate-700"))
    return "".join(morceaux)


def _infobulle_chambre(cible: ui.element, chambre: dict, reglages: ReglagesPlanning) -> Callable[[EtatChambre], None]:
    tooltip = (
        ui.tooltip()
        .classes("infobulle-planning-carte")
        .props('anchor="center right" self="center left"')
        .mark("infobulle-chambre", f"infobulle-chambre-{chambre['id']}")
    )
    tooltip.props["target"] = f"#{cible.html_id}"
    tooltip.props["delay"] = reglages.infobulle_delai_ms
    with tooltip:
        corps = ui.html(sanitize=False).classes("column w-full gap-1")

    def maj_etat(etat: EtatChambre) -> None:
        corps.set_content(_html_infobulle_chambre(chambre, etat))

    maj_etat(EtatChambre(chambre["etat"]))
    return maj_etat


def _html_bandeau_produit(
    jour_produit: tuple[date, str, int],
    couleur_produit: tuple[str, str] | None,
) -> str:
    nuit, libelle_produit, quantite = jour_produit
    if quantite > 0 and couleur_produit is not None:
        fond, texte = couleur_produit
        bordure = texte
    else:
        fond, texte = _COULEUR_PRODUIT_ZERO
        bordure = "#cbd5e1"
    return (
        f'<div class="w-full rounded px-2 py-1 flex items-center justify-between gap-2 font-semibold" '
        f'style="background-color: {_attr_html(fond)}; color: {_attr_html(texte)}; '
        f'border: 1px solid {_attr_html(bordure)};">'
        f"<span>{_texte_html(f'{date_courte(nuit)} · {libelle_produit} : {quantite}')}</span></div>"
        f"{_separateur_infobulle()}"
    )


def _html_entete_infobulle(sejour: dict, nom: str) -> str:
    statut = sejour["statut"]
    affichage_statut = STATUT_SEJOUR[statut]
    badges = ""
    if sejour.get("nb_sejours_reservation", 1) > 1 and statut in (
        StatutReservation.confirmee,
        StatutReservation.en_cours,
    ):
        etat_arrivee = "Arrivé" if sejour.get("arrive") else "Attendu"
        classe_arrivee = "bg-primary-soft text-primary" if sejour.get("arrive") else "bg-slate-100 text-ardoise"
        badges += (
            f'<div class="{classe_arrivee} px-1.5 py-0.5 rounded text-[11px] font-medium">'
            f"{_texte_html(etat_arrivee)}</div>"
        )
    badges += (
        f'<div class="bg-{affichage_statut.couleur}-soft text-{affichage_statut.couleur} '
        f'px-1.5 py-0.5 rounded text-[11px] font-medium">{_texte_html(affichage_statut.libelle)}</div>'
    )
    nb_nuits = sejour.get("nb_nuits") or (sejour["date_fin"] - sejour["date_debut"]).days
    periode = f"{date_courte(sejour['date_debut'])} → {date_courte(sejour['date_fin'])} ({_libelle_nuits(nb_nuits)})"
    details_inactif = ""
    if sejour.get("inactif"):
        annulee_le = sejour.get("annulee_le")
        motif = sejour.get("motif_annulation")
        morceaux_inactif = []
        if annulee_le is not None:
            morceaux_inactif.append(f"{affichage_statut.libelle} le {date_heure(annulee_le)}")
        if motif:
            morceaux_inactif.append(f"Motif : {motif}")
        if morceaux_inactif:
            details_inactif = _ligne_html(
                " · ".join(morceaux_inactif),
                f"text-{affichage_statut.couleur} font-medium",
            )
    return (
        '<div class="row w-full items-start justify-between gap-2 no-wrap">'
        '<div class="text-[13px] font-semibold text-slate-900 leading-snug min-w-0 break-words">'
        f"{_texte_html(nom)}</div>"
        f'<div class="row items-center gap-1 shrink-0 no-wrap">{badges}</div></div>'
        f"{_ligne_html(periode, 'text-ardoise')}"
        f"{details_inactif}"
    )


def _html_details_infobulle(sejour: dict, chambre: dict, reglages: ReglagesPlanning) -> str:
    lignes: list[str] = []
    if reglages.infobulle_chambre_groupe:
        chambre_type = chambre.get("type_chambre")
        ligne_chambre = f"Ch. {chambre['nom']} ({chambre_type})" if chambre_type else f"Ch. {chambre['nom']}"
        lignes.append(_ligne_html(ligne_chambre, "text-slate-700"))
        type_reserve = sejour.get("type_chambre")
        if type_reserve and type_reserve != chambre_type:
            lignes.append(_ligne_html(f"Type réservé : {type_reserve}", "text-warning font-medium"))
        chambres_res = sejour.get("chambres_reservation") or []
        if len(chambres_res) > 1:
            lignes.append(
                _ligne_html(
                    f"Groupe · {len(chambres_res)} chambres ({', '.join(chambres_res)})",
                    "text-slate-700",
                )
            )
        if sejour.get("deloge"):
            lignes.append(_ligne_html("Délogement en cours", "text-accent font-medium"))
    if reglages.infobulle_occupation:
        lignes.append(
            _ligne_html(_libelle_occupation(sejour.get("adultes", 1), sejour.get("enfants", 0)), "text-slate-700")
        )
    if reglages.infobulle_horaires:
        h_in = sejour.get("heure_check_in")
        h_out = sejour.get("heure_check_out")
        if h_in or h_out:
            horaires = " · ".join(
                filter(None, (f"Check-in {h_in}" if h_in else None, f"Check-out {h_out}" if h_out else None))
            )
            lignes.append(_ligne_html(horaires, "text-slate-700"))
    if reglages.infobulle_partenaire:
        partenaire = (sejour.get("partenaire") or "").strip() or None
        num_part = sejour.get("numero_reservation_partenaire")
        rcode = sejour.get("rcode")
        ref = f"Réf. {num_part}" if num_part else (f"WuBook #{rcode}" if rcode is not None else None)
        ligne_partenaire = " · ".join(filter(None, (partenaire, ref)))
        if ligne_partenaire:
            lignes.append(_ligne_html(ligne_partenaire, "text-slate-700"))
    if reglages.infobulle_coordonnees:
        client_nom = sejour.get("client_nom") or ""
        if client_nom and client_nom != sejour.get("nom"):
            lignes.append(_ligne_html(f"Titulaire : {client_nom}", "text-slate-700"))
        contact = " · ".join(filter(None, (sejour.get("telephone"), sejour.get("email"), sejour.get("pays"))))
        if contact:
            lignes.append(_ligne_html(contact, "text-slate-700 break-words"))
    if not lignes:
        return ""
    return f'<div class="column w-full gap-0.5 text-[11.5px]">{"".join(lignes)}</div>'


def _html_reglement_infobulle(sejour: dict) -> str:
    solde = sejour.get("solde_centimes", 0 if sejour.get("reservation_reglee") else 1)
    total = sejour.get("total_centimes", 0)
    regle = sejour.get("regle_centimes", 0)
    if solde > 0:
        libelle = f"Reste à régler : {format_euros(solde)}"
        classe_solde = "text-negative font-semibold"
        classe_pastille = "bg-negative"
    elif solde < 0:
        libelle = f"Réservation réglée · Trop-perçu : {format_euros(-solde)}"
        classe_solde = "text-positive font-semibold"
        classe_pastille = "bg-positive"
    else:
        libelle = "Réservation réglée"
        classe_solde = "text-positive font-semibold"
        classe_pastille = "bg-positive"
    morceaux = [
        _separateur_infobulle(),
        '<div class="row w-full items-center gap-1.5 no-wrap">'
        f'<span class="w-2 h-2 rounded-full shrink-0 {classe_pastille}"></span>'
        f"{_ligne_html(libelle, classe_solde)}</div>",
    ]
    if total > 0 or regle > 0:
        morceaux.append(_ligne_html(f"Total {format_euros(total)} · Réglé {format_euros(regle)}", "text-ardoise"))
    montant_forfait = sejour.get("montant_total_sejour_centimes")
    prix_nuit = sejour.get("prix_nuit_centimes", 0)
    if montant_forfait is not None:
        morceaux.append(
            _ligne_html(
                f"Séjour : {format_euros(sejour.get('montant_sejour_centimes', 0))} (forfait)",
                "text-ardoise",
            )
        )
    elif prix_nuit > 0:
        morceaux.append(_ligne_html(f"Chambre : {format_euros(prix_nuit)}/nuit", "text-ardoise"))
    return "".join(morceaux)


def _html_notes_infobulle(sejour: dict, reglages: ReglagesPlanning) -> str:
    note_resa = sejour.get("notes") if reglages.infobulle_notes else None
    note_interne = sejour.get("notes_internes") if reglages.infobulle_notes_internes else None
    afficher_client_fact = reglages.infobulle_notes_client_facturation
    if not (note_resa or note_interne or afficher_client_fact):
        return ""
    morceaux = [_separateur_infobulle()]
    if note_resa:
        morceaux.append(_ligne_html(f"Notes : {_tronquer_texte(note_resa)}", "text-slate-700 break-words"))
    if note_interne:
        morceaux.append(
            '<div class="w-full rounded px-2 py-1 bg-amber-50/70 border border-amber-200/80 text-slate-800">'
            f"{_ligne_html(f'Notes internes : {_tronquer_texte(note_interne)}', 'break-words')}</div>"
        )
    if afficher_client_fact:
        note_client = sejour.get("notes_client")
        facturation = sejour.get("facturation")
        numeros_factures = sejour.get("numeros_factures") or []
        if note_client:
            morceaux.append(_ligne_html(f"Notes client : {_tronquer_texte(note_client)}", "text-slate-700 break-words"))
        if facturation:
            morceaux.append(_ligne_html(f"Facturation : {_tronquer_texte(facturation)}", "text-slate-700 break-words"))
        if len(numeros_factures) == 1:
            etat_facture = f"Facture n° {numeros_factures[0]}"
        elif len(numeros_factures) > 1:
            etat_facture = f"Factures n° {', '.join(str(n) for n in numeros_factures)}"
        else:
            etat_facture = "Non facturée"
        morceaux.append(_ligne_html(etat_facture, "text-ardoise"))
    return "".join(morceaux)


def _html_infobulle_sejour(
    sejour: dict,
    chambre: dict,
    *,
    nom: str,
    reglages: ReglagesPlanning,
    evenements_recouverts: list[dict] | None = None,
    jour_produit: tuple[date, str, int] | None = None,
    couleur_produit: tuple[str, str] | None = None,
) -> str:
    morceaux: list[str] = []
    if jour_produit is not None:
        morceaux.append(_html_bandeau_produit(jour_produit, couleur_produit))
    morceaux.append(_html_entete_infobulle(sejour, nom))
    if (
        reglages.infobulle_chambre_groupe
        or reglages.infobulle_occupation
        or reglages.infobulle_horaires
        or reglages.infobulle_partenaire
        or reglages.infobulle_coordonnees
    ):
        morceaux.append(_html_details_infobulle(sejour, chambre, reglages))
    if reglages.infobulle_reglement:
        morceaux.append(_html_reglement_infobulle(sejour))
    if reglages.infobulle_consommations:
        resume_recurrents = sejour.get("resume_produits_recurrents") or []
        ponctuelles = sejour.get("consommations_ponctuelles") or []
        if resume_recurrents or ponctuelles:
            morceaux.append(_separateur_infobulle())
            if resume_recurrents:
                texte_recurrents = ", ".join(_formater_produit_recurrent(item) for item in resume_recurrents)
                morceaux.append(_ligne_html(f"Produits : {texte_recurrents}", "text-slate-700"))
            if ponctuelles:
                morceaux.append(_ligne_html(f"Extras : {_formater_extras(ponctuelles)}", "text-slate-700"))
    if reglages.infobulle_etiquettes:
        etiquettes = sejour.get("etiquettes") or []
        if etiquettes:
            pastilles = []
            for etiquette in etiquettes:
                couleur_fond = etiquette["couleur"]
                pastilles.append(
                    '<div class="px-1.5 py-0.5 rounded text-[11px] font-medium leading-tight" '
                    f'style="background-color: {_attr_html(couleur_fond)}; '
                    f'color: {_attr_html(couleur_texte_lisible(couleur_fond))};">'
                    f"{_texte_html(etiquette['nom'])}</div>"
                )
            morceaux.append(f'<div class="row w-full items-center gap-1 flex-wrap">{"".join(pastilles)}</div>')
    morceaux.append(_html_notes_infobulle(sejour, reglages))
    if reglages.infobulle_evenements and evenements_recouverts:
        morceaux.append(_separateur_infobulle())
        for ev in evenements_recouverts:
            morceaux.append(
                '<div class="row w-full items-start gap-1.5 no-wrap">'
                '<span class="w-2.5 h-2.5 rounded-sm shrink-0 mt-0.5 border border-slate-300" '
                f'style="background-color: {_attr_html(ev["couleur"])};"></span>'
                f"{_ligne_html(_texte_infobulle_evenement(ev), 'text-slate-700 min-w-0')}</div>"
            )
    return "".join(morceaux)


def _infobulle_sejour(
    cible: ui.element,
    sejour: dict,
    chambre: dict,
    *,
    nom: str,
    reglages: ReglagesPlanning,
    evenements_recouverts: list[dict] | None = None,
    jour_produit: tuple[date, str, int] | None = None,
    couleur_produit: tuple[str, str] | None = None,
) -> None:
    if not reglages.infobulles_actives:
        return
    if jour_produit is not None:
        marqueurs = ("infobulle-sejour", f"infobulle-produit-{sejour['id']}-{jour_produit[0].isoformat()}")
    else:
        marqueurs = ("infobulle-sejour", f"infobulle-sejour-{sejour['id']}")
    tooltip = ui.tooltip().classes("infobulle-planning-carte").mark(*marqueurs)
    tooltip.props["target"] = f"#{cible.html_id}"
    tooltip.props["delay"] = reglages.infobulle_delai_ms
    with tooltip:
        ui.html(
            _html_infobulle_sejour(
                sejour,
                chambre,
                nom=nom,
                reglages=reglages,
                evenements_recouverts=evenements_recouverts,
                jour_produit=jour_produit,
                couleur_produit=couleur_produit,
            ),
            sanitize=False,
        ).classes("column w-full gap-1.5")


def _segments_evenements_chambre(
    jours: list[date],
    evenements_chambre: list[dict],
) -> tuple[list[dict], dict[date, list[dict]]]:
    if not evenements_chambre or not jours:
        return [], {}
    par_jour: dict[date, list[dict]] = defaultdict(list)
    for ev in evenements_chambre:
        for jour in ev["jours"]:
            par_jour[jour].append(ev)
    for liste in par_jour.values():
        liste.sort(key=lambda ev: (ev["rang"], ev["id"]))

    segments: list[dict] = []
    debut_idx: int | None = None
    cle_courante: tuple[int, ...] | None = None
    actifs_courants: list[dict] = []

    for idx, jour in enumerate(jours):
        actifs = par_jour.get(jour, [])
        cle = tuple(ev["id"] for ev in actifs) if actifs else None
        if cle != cle_courante:
            if cle_courante is not None and debut_idx is not None:
                segments.append(
                    {
                        "colonne": debut_idx + 2,
                        "nb_jours": idx - debut_idx,
                        "couleur": actifs_courants[0]["couleur"],
                        "bloque": any(ev["bloquer_reservations"] for ev in actifs_courants),
                        "infobulle": _texte_infobulle_evenements(actifs_courants),
                    }
                )
            debut_idx = idx if cle is not None else None
            cle_courante = cle
            actifs_courants = actifs

    if cle_courante is not None and debut_idx is not None:
        segments.append(
            {
                "colonne": debut_idx + 2,
                "nb_jours": len(jours) - debut_idx,
                "couleur": actifs_courants[0]["couleur"],
                "bloque": any(ev["bloquer_reservations"] for ev in actifs_courants),
                "infobulle": _texte_infobulle_evenements(actifs_courants),
            }
        )
    return segments, par_jour


def _grille(
    jours: list[date],
    aujourd_hui: date,
    chambres: list[dict],
    sejours: list[dict],
    evenements: tuple[dict, ...] | list[dict] = (),
    *,
    reglages: ReglagesPlanning,
    col_px: int,
    ancre_index: int,
    offset_px: int,
    scroll_top: int | float,
    mode_delogement: bool,
    sur_depot: Callable[[events.GenericEventArguments], object],
    sur_position: Callable[[events.GenericEventArguments], object],
    palette: Mapping[int, tuple[str, str]],
    produit_recurrent: str | None = None,
    couleur_produit: tuple[str, str] | None = None,
    colonne_chambre_reduite: bool = False,
    sur_colonne_chambre_reduite: Callable[[bool], None] | None = None,
) -> ui.element:
    etat_colonne_reduite = colonne_chambre_reduite
    largeur_chambre = _largeur_colonne_chambre(etat_colonne_reduite)
    sejours_par_chambre: dict[int, list[dict]] = defaultdict(list)
    for sejour in sejours:
        if sejour["nuits"]:
            sejours_par_chambre[sejour["chambre_id"]].append(sejour)

    evenements_toutes: list[dict] = []
    evenements_par_chambre: dict[int, list[dict]] = defaultdict(list)
    for ev in evenements:
        if not ev.get("jours"):
            continue
        if ev["toutes_chambres"]:
            evenements_toutes.append(ev)
        else:
            for cid in ev["chambres_ids"]:
                evenements_par_chambre[cid].append(ev)

    scroll_zone = (
        ui.element("div")
        .classes("w-full overflow-x-auto overflow-y-auto max-h-[calc(100vh-5.5rem)]")
        .props(
            f'data-planning-scroll="1" '
            f'data-debut="{jours[0].isoformat()}" '
            f'data-nb-jours="{len(jours)}" '
            f'data-col-px="{col_px}" '
            f'data-largeur-chambre="{largeur_chambre}" '
            f'data-chambre-reduite="{"1" if etat_colonne_reduite else "0"}" '
            f'data-ancre-index="{ancre_index}" '
            f'data-ancre-offset="{offset_px}" '
            f'data-scroll-top="{scroll_top}" '
            f'data-delogement="{"1" if mode_delogement else "0"}"'
        )
        .mark("conteneur-planning")
    )
    scroll_zone.on(
        "planningposition",
        handler=sur_position,
        args=["ancre_index", "offset_px", "nb_visibles"],
        js_handler="(e) => emit(e.detail || e)",
    )
    with scroll_zone:
        grille = (
            ui.element("div")
            .classes("grid text-sm")
            .style(_style_grille(jours, aujourd_hui, col_px, largeur_chambre))
            .mark("grille-planning")
        )
        conteneur_infobulles = ui.element("div").mark("infobulles-planning")
        grille.style(f"--planning-hauteur-ligne: {_HAUTEURS_LIGNE_PX[reglages.hauteur]}px;")
        if reglages.hauteur == HauteurPlanning.compacte:
            grille.style("--planning-marge-sejour: 1px;")
        if not reglages.surligner_week_ends:
            grille.style("--planning-fond-week-end: transparent;")
        if mode_delogement:
            grille.on("dragstart", handler=None, js_handler=_JS_DRAGSTART)
            grille.on("dragover", handler=None, js_handler=_JS_DRAGOVER)
            grille.on("dragleave", handler=None, js_handler=_JS_DRAGLEAVE)
            grille.on("dragend", handler=None, js_handler=_JS_DRAGEND)
            grille.on("drop", handler=sur_depot, args=["sejour_id", "chambre_id"], js_handler=_JS_DROP)
        with grille:
            entete_colonne = (
                ui.element("div")
                .classes(
                    "sticky top-0 left-0 z-30 bg-white border-b border-r border-slate-200 flex items-center "
                    "overflow-hidden"
                )
                .style("grid-column: 1; grid-row: 1 / span 2;")
                .mark("entete-colonne-chambre")
            )
            with entete_colonne:
                label_entete = ui.label("Chambre").classes("text-xs font-semibold text-ardoise truncate")
                texte_reduction = _texte_reduction_chambre(etat_colonne_reduite)
                bouton_reduire = (
                    ui.button(
                        icon="keyboard_double_arrow_right" if etat_colonne_reduite else "keyboard_double_arrow_left",
                        on_click=lambda: basculer_colonne_chambre(),
                    )
                    .props("flat round dense color=ardoise")
                    .classes("shrink-0")
                    .mark("reduire-colonne-chambre")
                )
                bouton_reduire.props["aria-label"] = texte_reduction
                with bouton_reduire:
                    info_reduire = ui.tooltip(texte_reduction)
            for mois_libelle, nb_jours_mois in _groupes_mois(jours):
                with (
                    ui.element("div")
                    .classes("sticky top-0 z-20 bg-white border-b border-r border-slate-200 h-6 flex items-center")
                    .style(f"grid-column: span {nb_jours_mois} / span {nb_jours_mois}; grid-row: 1;")
                ):
                    ui.label(mois_libelle).classes(
                        "sticky planning-sticky-apres-chambre px-2 text-xs font-semibold "
                        "text-ardoise whitespace-nowrap"
                    )
            for jour in jours:
                _entete_jour(jour, aujourd_hui, reglages.surligner_week_ends)
            entetes_chambres: list[_EnteteChambre] = []
            ligne_grille = 3
            for chambre in chambres:
                sous_lignes = repartir_sous_lignes(sejours_par_chambre[chambre["id"]])
                ev_chambre = [*evenements_toutes, *evenements_par_chambre[chambre["id"]]]
                entetes_chambres.append(
                    _ligne(
                        chambre,
                        jours,
                        sous_lignes,
                        ev_chambre,
                        ligne_grille=ligne_grille,
                        reglages=reglages,
                        mode_delogement=mode_delogement,
                        palette=palette,
                        conteneur_infobulles=conteneur_infobulles,
                        produit_recurrent=produit_recurrent,
                        couleur_produit=couleur_produit,
                    )
                )
                ligne_grille += len(sous_lignes)

            def appliquer_colonne_chambre(reduite: bool) -> None:
                largeur = _largeur_colonne_chambre(reduite)
                scroll_zone.props(
                    f'data-largeur-chambre="{largeur}" data-chambre-reduite="{"1" if reduite else "0"}"'
                )
                grille.style(_style_grille(jours, aujourd_hui, col_px, largeur))
                if reduite:
                    entete_colonne.classes(add="px-1 justify-center gap-0", remove="px-3 justify-between gap-1")
                else:
                    entete_colonne.classes(add="px-3 justify-between gap-1", remove="px-1 justify-center gap-0")
                label_entete.set_visibility(not reduite)
                texte = _texte_reduction_chambre(reduite)
                bouton_reduire.set_icon("keyboard_double_arrow_right" if reduite else "keyboard_double_arrow_left")
                bouton_reduire.props["aria-label"] = texte
                info_reduire.set_text(texte)
                for entete_chambre, bouton_pastille, label_nom, label_type in entetes_chambres:
                    if reduite:
                        entete_chambre.classes(add="px-1 gap-0 justify-center", remove="px-3 gap-2")
                        label_nom.classes(add="w-full text-center truncate")
                    else:
                        entete_chambre.classes(add="px-3 gap-2", remove="px-1 gap-0 justify-center")
                        label_nom.classes(remove="w-full text-center truncate")
                    bouton_pastille.set_visibility(not reduite)
                    if label_type is not None:
                        label_type.set_visibility(not reduite)

            def basculer_colonne_chambre() -> None:
                nonlocal etat_colonne_reduite
                if scroll_zone.is_deleted or grille.is_deleted:
                    return
                etat_colonne_reduite = not etat_colonne_reduite
                if sur_colonne_chambre_reduite is not None:
                    sur_colonne_chambre_reduite(etat_colonne_reduite)
                appliquer_colonne_chambre(etat_colonne_reduite)

            appliquer_colonne_chambre(etat_colonne_reduite)
    return scroll_zone


def _entete_jour(jour: date, aujourd_hui: date, surligner_week_ends: bool) -> None:
    est_aujourdhui = jour == aujourd_hui
    couleur = "text-white" if est_aujourdhui else "text-ardoise"
    poids_jour = " font-semibold" if est_aujourdhui else ""
    if est_aujourdhui:
        fond = "entete-jour-aujourdhui"
    else:
        fond = "bg-slate-50" if surligner_week_ends and jour.weekday() >= 5 else "bg-white"
    with (
        ui.row()
        .classes(
            f"sticky top-6 z-20 {fond} border-b border-r border-slate-200 items-center justify-center gap-1 no-wrap h-7"
        )
        .style("grid-row: 2;")
    ):
        ui.label(JOURS[jour.weekday()][:3] + ".").classes(
            f"text-[10px] uppercase tracking-wide leading-none{poids_jour} {couleur}"
        )
        ui.label(str(jour.day)).classes(f"text-xs font-semibold tabular-nums leading-none {couleur}")


def _pastille_etat(
    chambre_id: int,
    etat_initial: EtatChambre,
    *,
    sur_changement_etat: Callable[[EtatChambre], None] | None = None,
) -> ui.element:
    with (
        ui.element("button")
        .props("type=button")
        .classes("w-5 h-5 flex items-center justify-center rounded-full hover:bg-slate-100 cursor-pointer")
        .mark("pastille-etat-chambre") as bouton
    ):
        pastille = ui.element("div").classes("w-2.5 h-2.5 rounded-full")
        infobulle = ui.tooltip()

    def afficher(etat: EtatChambre) -> None:
        couleur = "bg-positive" if etat == EtatChambre.pret else "bg-warning"
        pastille.classes(add=couleur, remove="bg-positive bg-warning")
        infobulle.set_text(f"{ETAT_LABEL[etat]} · cliquer pour basculer")
        if sur_changement_etat is not None:
            sur_changement_etat(etat)

    verrou = Lock()

    async def basculer() -> None:
        async with verrou:
            etat = await run_io(basculer_etat, chambre_id)
            if etat is not None and not bouton.is_deleted:
                afficher(etat)

    afficher(etat_initial)
    bouton.on("click", basculer)
    return bouton


def _ligne(
    chambre: dict,
    jours: list[date],
    sous_lignes: list[list[dict]],
    evenements_chambre: list[dict] = (),
    *,
    ligne_grille: int,
    reglages: ReglagesPlanning,
    mode_delogement: bool,
    palette: Mapping[int, tuple[str, str]],
    conteneur_infobulles: ui.element,
    produit_recurrent: str | None = None,
    couleur_produit: tuple[str, str] | None = None,
) -> _EnteteChambre:
    segments_ev, ev_par_jour = _segments_evenements_chambre(jours, list(evenements_chambre))
    couleurs_chambre = palette.get(chambre["type_chambre_id"])
    entete = (
        ui.row()
        .classes("sticky left-0 z-10 border-b border-r border-slate-200 items-center no-wrap overflow-hidden")
        .style(f"grid-column: 1; grid-row: {ligne_grille} / span {len(sous_lignes)};")
        .props(f'data-chambre-id="{chambre["id"]}"')
    )
    if couleurs_chambre is None:
        entete.classes("bg-white")
    else:
        fond, texte = couleurs_chambre
        entete.style(f"background-color: {fond}; color: {texte};")
    maj_infobulle: Callable[[EtatChambre], None] | None = None
    if reglages.infobulle_chambre_en_tete:
        with conteneur_infobulles:
            maj_infobulle = _infobulle_chambre(entete, chambre, reglages)
    with entete:
        bouton_pastille = _pastille_etat(
            chambre["id"], EtatChambre(chambre["etat"]), sur_changement_etat=maj_infobulle
        )
        label_nom = ui.label(chambre["nom"]).classes("font-semibold tabular-nums")
        label_type = (
            ui.label(chambre["type_chambre"]).classes("text-xs text-ardoise truncate")
            if chambre["type_chambre"]
            else None
        )
    for rang, sejours in enumerate(sous_lignes, start=ligne_grille):
        fond_ligne = (
            ui.element("div")
            .classes("fond-ligne-planning hauteur-ligne-planning border-b border-slate-200")
            .style(f"grid-row: {rang}; grid-column: 2 / span {len(jours)};")
        )
        if mode_delogement:
            fond_ligne.props(f'data-chambre-id="{chambre["id"]}"')
        for segment in segments_ev:
            classes_ev = "case-evenement-planning hauteur-ligne-planning border-b border-slate-200"
            if segment["bloque"]:
                classes_ev += " case-evenement-bloquee"
            case_ev = (
                ui.element("div")
                .classes(classes_ev)
                .style(
                    f"grid-row: {rang}; grid-column: {segment['colonne']} / span {segment['nb_jours']}; "
                    f"background-color: {segment['couleur']};"
                )
                .props(
                    f'data-evenement-chambre="{chambre["id"]}" '
                    f'data-evenement-bloque="{"1" if segment["bloque"] else "0"}"'
                )
                .mark(f"case-evenement-{chambre['id']}")
            )
            if mode_delogement:
                case_ev.props(f'data-chambre-id="{chambre["id"]}"')
            with case_ev:
                ui.tooltip(segment["infobulle"]).classes("whitespace-pre-line")
        jonctions = {
            suivant["date_debut"]
            for precedent, suivant in pairwise(sejours)
            if precedent["reservation_id"] == suivant["reservation_id"]
            and precedent["date_fin"] == suivant["date_debut"]
        }
        for sejour in sejours:
            nuits = sejour["nuits"]
            colonne = (nuits[0] - jours[0]).days + 2
            ev_recouverts: list[dict] = []
            ids_vus: set[int] = set()
            for nuit in nuits:
                for ev in ev_par_jour.get(nuit, ()):
                    if ev["id"] not in ids_vus:
                        ids_vus.add(ev["id"])
                        ev_recouverts.append(ev)
            ev_recouverts.sort(key=lambda ev: (ev["rang"], ev["id"]))
            _bloc(
                sejour,
                jours,
                placement=f"grid-row: {rang}; grid-column: {colonne} / span {len(nuits)};",
                chambre=chambre,
                reglages=reglages,
                mode_delogement=mode_delogement,
                conteneur_infobulles=conteneur_infobulles,
                couleurs=palette.get(sejour["type_chambre_id"]),
                evenements_recouverts=ev_recouverts,
                produit_recurrent=produit_recurrent,
                couleur_produit=couleur_produit,
                joint_a_gauche=sejour["date_debut"] in jonctions,
                joint_a_droite=sejour["date_fin"] in jonctions,
            )
    return entete, bouton_pastille, label_nom, label_type


def _bloc_produit_recurrent(
    sejour: dict,
    *,
    placement: str,
    chambre: dict,
    mode_delogement: bool,
    reglages: ReglagesPlanning,
    conteneur_infobulles: ui.element,
    produit_recurrent: str,
    couleur_produit: tuple[str, str],
    evenements_recouverts: list[dict] | None = None,
) -> None:
    chambre_id = chambre["id"]
    nuits = sejour["nuits"]
    nom = nom_planning(sejour["nom"], sejour["statut"], arrive=bool(sejour.get("arrive")))
    quantites_jour = sejour.get("produits_recurrents", {}).get(produit_recurrent, {})
    fond_cellule = "bg-transparent" if evenements_recouverts else "bg-white"
    cellule = (
        ui.element("div").classes(f"hauteur-ligne-planning {fond_cellule} border-b border-slate-200").style(placement)
    )
    if mode_delogement:
        cellule.props(f'data-chambre-id="{chambre_id}"')
    with cellule:
        curseur = "cursor-grab active:cursor-grabbing" if mode_delogement else "cursor-pointer"
        surbrillance = "ring-2 ring-accent" if sejour.get("deloge") else ""
        carte = (
            ui.element("div")
            .props(f'data-sejour-id="{sejour["id"]}"')
            .classes(f"h-full w-full grid {curseur} {surbrillance}")
            .style(f"grid-template-columns: repeat({len(nuits)}, minmax(0, 1fr));")
        )
        carte.props["data-produit-recurrent"] = produit_recurrent
        if mode_delogement:
            carte.props('draggable="true"')
        else:
            carte.on(
                "click",
                lambda reservation_uuid=sejour["reservation_uuid"]: ui.navigate.to(
                    f"/reservations/{reservation_uuid}"
                ),
            )
        with carte:
            fond_actif, texte_actif = couleur_produit
            fond_zero, texte_zero = _COULEUR_PRODUIT_ZERO
            nb_nuits = len(nuits)
            for idx, nuit in enumerate(nuits):
                quantite = quantites_jour.get(nuit, 0)
                if nb_nuits == 1:
                    marge = "p-1"
                elif idx == 0:
                    marge = "py-1 pl-1 pr-0.5"
                elif idx == nb_nuits - 1:
                    marge = "py-1 pl-0.5 pr-1"
                else:
                    marge = "py-1 px-0.5"
                with ui.element("div").classes(f"h-full border-r border-slate-200 {marge} flex items-stretch"):
                    if quantite > 0:
                        style_case = (
                            f"background-color: {fond_actif}; color: {texte_actif}; "
                            f"border: 1px solid {texte_actif};"
                        )
                        classe_nombre = "text-sm font-bold tabular-nums leading-none"
                    else:
                        style_case = (
                            f"background-color: {fond_zero}; color: {texte_zero}; "
                            "border: 1px solid #cbd5e1;"
                        )
                        classe_nombre = "text-xs font-medium tabular-nums leading-none"
                    case = (
                        ui.element("div")
                        .classes(
                            "w-full h-full rounded-md flex items-center justify-center "
                            "transition-shadow hover:shadow-sm"
                        )
                        .style(style_case)
                        .mark(f"case-produit-{sejour['id']}-{nuit.isoformat()}")
                    )
                    case.props["data-sejour-jour"] = nuit.isoformat()
                    case.props["data-produit-quantite"] = str(quantite)
                    with case:
                        ui.label(str(quantite)).classes(classe_nombre)
                    ev_nuit = [ev for ev in evenements_recouverts or () if nuit in ev["jours"]]
                    with conteneur_infobulles:
                        _infobulle_sejour(
                            case,
                            sejour,
                            chambre,
                            nom=nom,
                            reglages=reglages,
                            evenements_recouverts=ev_nuit,
                            jour_produit=(nuit, produit_recurrent, quantite),
                            couleur_produit=couleur_produit,
                        )


def _style_etiquettes(etiquettes: list[dict]) -> tuple[str, str, bool] | None:
    if not etiquettes:
        return None
    couleurs = [etiquette["couleur"] for etiquette in etiquettes]
    textes = {couleur_texte_lisible(couleur) for couleur in couleurs}
    if len(couleurs) == 1:
        return (
            f"background-color: {couleurs[0]}; color: {next(iter(textes))};",
            "background-color: rgba(0, 0, 0, 0.22);",
            False,
        )
    total = len(couleurs)
    stops = ", ".join(
        f"{couleur} {i * 100 / total:.4f}% {(i + 1) * 100 / total:.4f}%"
        for i, couleur in enumerate(couleurs)
    )
    mixte = len(textes) > 1
    couleur_texte = "#0f172a" if mixte else next(iter(textes))
    return (
        f"background-color: {couleurs[0]}; background-image: linear-gradient(to bottom, {stops}); "
        f"color: {couleur_texte};",
        "background-color: rgba(0, 0, 0, 0.25);",
        mixte,
    )


def _bloc(
    sejour: dict,
    jours: list[date],
    *,
    placement: str,
    chambre: dict,
    reglages: ReglagesPlanning,
    mode_delogement: bool,
    conteneur_infobulles: ui.element,
    couleurs: tuple[str, str] | None = None,
    evenements_recouverts: list[dict] | None = None,
    produit_recurrent: str | None = None,
    couleur_produit: tuple[str, str] | None = None,
    joint_a_gauche: bool = False,
    joint_a_droite: bool = False,
) -> None:
    if produit_recurrent is not None and couleur_produit is not None:
        _bloc_produit_recurrent(
            sejour,
            placement=placement,
            chambre=chambre,
            mode_delogement=mode_delogement,
            reglages=reglages,
            conteneur_infobulles=conteneur_infobulles,
            produit_recurrent=produit_recurrent,
            couleur_produit=couleur_produit,
            evenements_recouverts=evenements_recouverts,
        )
        return
    chambre_id = chambre["id"]
    nom = nom_planning(sejour["nom"], sejour["statut"], arrive=bool(sejour.get("arrive")))
    reglee = sejour["reservation_reglee"]
    couleur_reglement = "bg-positive" if reglee else "bg-negative"
    libelle_reglement = "Réservation réglée" if reglee else "Reste à régler"
    arrondi = ("rounded-l-none" if joint_a_gauche or sejour["date_debut"] < jours[0] else "") + (
        " rounded-r-none" if joint_a_droite or sejour["date_fin"] > jours[-1] + timedelta(days=1) else ""
    )
    fond_cellule = "bg-transparent" if evenements_recouverts else "bg-white"
    cellule = (
        ui.element("div")
        .classes(f"hauteur-ligne-planning cellule-sejour-planning {fond_cellule} border-b border-slate-200")
        .style(placement)
    )
    if not joint_a_gauche:
        cellule.classes("pl-1")
    if not joint_a_droite:
        cellule.classes("pr-1 border-r")
    if mode_delogement:
        cellule.props(f'data-chambre-id="{chambre_id}"')
    with cellule:
        curseur = "cursor-grab active:cursor-grabbing" if mode_delogement else "cursor-pointer"
        surbrillance = "ring-2 ring-accent" if sejour.get("deloge") else ""
        carte = (
            ui.element("div")
            .props(f'data-sejour-id="{sejour["id"]}"')
            .classes(
                "h-full rounded-md flex items-stretch overflow-clip "
                f"{curseur} transition-shadow hover:shadow-md {arrondi} {surbrillance}"
            )
        )
        if mode_delogement:
            carte.props('draggable="true"')
        else:
            carte.on(
                "click",
                lambda reservation_uuid=sejour["reservation_uuid"]: ui.navigate.to(
                    f"/reservations/{reservation_uuid}"
                ),
            )
        with carte:
            largeur_barre = "w-px" if joint_a_gauche else "w-1"
            barre = ui.element("div").classes(f"{largeur_barre} shrink-0")
            est_fantome = bool(sejour.get("inactif"))
            statut_sejour = sejour["statut"]
            couleur_statut = STATUT_SEJOUR[statut_sejour].couleur
            etiquettes = sejour.get("etiquettes", [])
            style_etiquettes = (
                _style_etiquettes(etiquettes)
                if (not est_fantome and not mode_delogement and couleurs is None)
                else None
            )
            fond_texte_mixte = False
            if est_fantome:
                classe_fantome = (
                    "carte-sejour-fantome-annulee"
                    if statut_sejour == StatutReservation.annulee
                    else "carte-sejour-fantome-no-show"
                )
                carte.classes(f"carte-sejour-fantome {classe_fantome}")
                carte.props(f'data-sejour-fantome="1" data-statut="{statut_sejour.value}"')
                barre.classes(f"bg-{couleur_statut} opacity-60")
            elif couleurs is not None:
                fond, texte = couleurs
                carte.style(f"background-color: {fond}; color: {texte};")
                barre.style(f"background-color: {texte};")
            elif style_etiquettes is not None:
                style_carte, style_barre, fond_texte_mixte = style_etiquettes
                carte.style(style_carte)
                carte.props(f'data-etiquettes-count="{len(etiquettes)}"')
                barre.style(style_barre)
            else:
                carte.classes(f"bg-{couleur_statut}-soft text-{couleur_statut}")
                barre.classes(f"bg-{couleur_statut}")
            if mode_delogement:
                ui.icon("drag_indicator", size="14px").classes("self-center opacity-50 ml-1 shrink-0")
            colonne_texte = ui.column().classes(
                "gap-0 px-1 justify-center min-w-0 max-w-full overflow-hidden sticky planning-sticky-apres-chambre"
            )
            if fond_texte_mixte:
                colonne_texte.classes("rounded px-1.5 my-0.5 self-center").style(
                    "background-color: rgba(255, 255, 255, 0.86); color: #0f172a;"
                )
            with colonne_texte:
                with ui.row().classes("w-full items-center gap-1 no-wrap"):
                    if reglages.afficher_reglement:
                        (
                            ui.element("span")
                            .classes(f"w-2 h-2 shrink-0 rounded-full {couleur_reglement}")
                            .props(f'role="img" aria-label="{libelle_reglement}"')
                            .mark("pastille-reglement")
                        )
                    classe_nom = "carte-sejour-fantome-nom" if est_fantome else ""
                    ui.label(nom).classes(f"min-w-0 text-[13px] font-semibold leading-tight truncate {classe_nom}")
                    if est_fantome:
                        ui.label(STATUT_SEJOUR[statut_sejour].libelle).classes(
                            f"text-[10px] font-semibold px-1 rounded leading-tight shrink-0 "
                            f"bg-{couleur_statut}-soft text-{couleur_statut}"
                        )
                partenaire = sejour["partenaire"] if reglages.afficher_partenaire else None
                if partenaire:
                    ui.label(partenaire).classes("text-[11px] leading-tight opacity-75 truncate").mark(
                        "partenaire-bloc-sejour"
                    )
        with conteneur_infobulles:
            _infobulle_sejour(
                carte,
                sejour,
                chambre,
                nom=nom,
                reglages=reglages,
                evenements_recouverts=evenements_recouverts,
            )
