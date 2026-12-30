from asyncio import Lock
from collections.abc import Mapping
from datetime import date, timedelta
from html import escape

from fastapi.responses import JSONResponse, Response
from nicegui import app, events, ui

from ma_receptionniste.auth import lire_session
from ma_receptionniste.consultations import (
    ETAT_LABEL,
    STATUT_SEJOUR,
    charger_consommations_recurrentes_planning,
    charger_infobulle_chambre,
    charger_infobulle_sejour,
    charger_planning_grille,
    charger_planning_initial,
    nom_planning,
)
from ma_receptionniste.facturation import centimes, format_euros, prix_nuit_depuis_montant
from ma_receptionniste.models import EtatChambre, ReglagesPlanning, StatutReservation
from ma_receptionniste.pages.composants.planning_vue import (
    PlanningGrille,
    construire_props_grille,
    largeur_colonne_chambre,
    texte_infobulle_evenement,
)
from ma_receptionniste.pages.layout import (
    CHEMIN_GESTION_CHAMBRES,
    commande_affichage_menu,
    etat_vide,
    fermer_reservation,
    nouvelle_reservation,
    page,
)
from ma_receptionniste.pages.theme import couleur_texte_lisible, date_courte, date_heure
from ma_receptionniste.reglages_planning import ZOOMS
from ma_receptionniste.saisie import basculer_etat, deloger_sejours, verifier_delogements
from ma_receptionniste.sejours import BrouillonDelogement, SejourInvalide
from ma_receptionniste.tenant import contexte_hotel, run_io

_CLE_COLONNE_CHAMBRE_REDUITE = "planning_colonne_chambre_reduite"


def _colonne_chambre_reduite() -> bool:
    return bool(app.storage.user.get(_CLE_COLONNE_CHAMBRE_REDUITE, False))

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
.nicegui-column:has(> .planning-carte) {
  width: 100%;
  min-width: 0;
}
.planning-carte {
  width: 100%;
  min-width: 0;
  padding: 0;
  overflow: hidden;
}
[data-planning-scroll="1"] {
  width: 100%;
  min-width: 0;
  overflow-x: auto;
  overflow-y: auto;
  max-height: calc(100vh - 5.5rem);
}
[data-planning-scroll="1"] > .planning-grille-interne {
  display: grid;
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
.planning-infobulle-flottante {
  position: fixed;
  z-index: 6000;
  pointer-events: none;
  opacity: 0;
  visibility: hidden;
  transition: opacity 0.12s ease;
}
.planning-infobulle-flottante.planning-infobulle-visible {
  opacity: 1;
  visibility: visible;
}
.planning-infobulle-texte {
  background-color: #1e293b;
  color: #f8fafc;
  border-radius: 0.375rem;
  padding: 0.375rem 0.625rem;
  font-size: 12px;
  line-height: 1.4;
  white-space: pre-line;
  max-width: 24rem;
  box-shadow: 0 10px 25px -5px rgba(15, 23, 42, 0.25);
}
"""


def _fenetre_autour(centre: date) -> tuple[date, date]:
    return centre - timedelta(days=_MARGE_GAUCHE_RECENTRAGE), centre + timedelta(days=_MARGE_DROITE_RECENTRAGE)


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


async def _infobulle_sejour_http(
    sejour_id: int,
    chambre_id: int | None = None,
    deloge: bool = False,
    produit: str | None = None,
    jour: date | None = None,
) -> Response:
    etat = lire_session()
    if etat is None or etat.hotel_id is None:
        return JSONResponse({"detail": "Non autorisé"}, status_code=401, headers={"Cache-Control": "no-store"})
    if sejour_id <= 0 or (chambre_id is not None and chambre_id <= 0):
        return JSONResponse({"detail": "Séjour introuvable"}, status_code=404, headers={"Cache-Control": "no-store"})
    produit_nom = produit if produit else None
    with contexte_hotel(etat.hotel_id):
        resultat = await run_io(
            charger_infobulle_sejour,
            sejour_id,
            chambre_affichee_id=chambre_id,
            deloge=deloge,
            produit_recurrent=produit_nom,
            jour_produit=jour,
        )
    if resultat is None:
        return JSONResponse({"detail": "Séjour introuvable"}, status_code=404, headers={"Cache-Control": "no-store"})
    reglages, detail = resultat
    if not reglages.infobulles_actives:
        return JSONResponse({"html": ""}, headers={"Cache-Control": "no-store"})
    if detail is None:
        return JSONResponse({"detail": "Séjour introuvable"}, status_code=404, headers={"Cache-Control": "no-store"})
    sejour = detail["sejour"]
    chambre = detail["chambre"]
    nom = nom_planning(sejour["nom"], sejour["statut"], arrive=bool(sejour.get("arrive")))
    jour_produit_info = detail["jour_produit"]
    couleur_produit = None
    if jour_produit_info is not None:
        palette_produits = _couleurs_produits_recurrents(detail["produits_recurrents"])
        couleur_produit = palette_produits.get(jour_produit_info[1])
    corps = _html_infobulle_sejour(
        sejour,
        chambre,
        nom=nom,
        reglages=reglages,
        evenements_recouverts=detail["evenements"],
        jour_produit=jour_produit_info,
        couleur_produit=couleur_produit,
    )
    return JSONResponse(
        {"html": f'<div class="column w-full gap-1.5">{corps}</div>'},
        headers={"Cache-Control": "no-store"},
    )


async def _infobulle_chambre_http(chambre_id: int) -> Response:
    etat = lire_session()
    if etat is None or etat.hotel_id is None:
        return JSONResponse({"detail": "Non autorisé"}, status_code=401, headers={"Cache-Control": "no-store"})
    if chambre_id <= 0:
        return JSONResponse({"detail": "Chambre introuvable"}, status_code=404, headers={"Cache-Control": "no-store"})
    with contexte_hotel(etat.hotel_id):
        resultat = await run_io(charger_infobulle_chambre, chambre_id)
    if resultat is None:
        return JSONResponse({"detail": "Chambre introuvable"}, status_code=404, headers={"Cache-Control": "no-store"})
    reglages, chambre = resultat
    if not reglages.infobulles_actives or not reglages.infobulle_chambre_en_tete:
        return JSONResponse({"html": ""}, headers={"Cache-Control": "no-store"})
    if chambre is None:
        return JSONResponse({"detail": "Chambre introuvable"}, status_code=404, headers={"Cache-Control": "no-store"})
    corps = _html_infobulle_chambre(chambre, EtatChambre(chambre["etat"]))
    return JSONResponse(
        {"html": f'<div class="column w-full gap-1">{corps}</div>'},
        headers={"Cache-Control": "no-store"},
    )


def enregistrer_routes_planning() -> None:
    """Rétablit les routes d'infobulles du planning si NiceGUI les a vidées entre deux tests."""
    chemins = {getattr(route, "path", None) for route in app.routes}
    for chemin, handler in (
        ("/_planning/infobulle/sejour/{sejour_id}", _infobulle_sejour_http),
        ("/_planning/infobulle/chambre/{chambre_id}", _infobulle_chambre_http),
    ):
        if chemin not in chemins:
            app.add_api_route(chemin, handler, methods=["GET"])


enregistrer_routes_planning()


@ui.page("/")
async def planning() -> None:
    aujourd_hui = date.today()
    initial = await run_io(charger_planning_initial, aujourd_hui, inclure_inactifs=False, fenetre_rapide=True)
    if initial is None or ui.context.client.is_deleted:
        return
    reglages, debut_rapide, fin_rapide, data_initiale = initial
    debut_initial = aujourd_hui - timedelta(days=reglages.jours_avant)
    fin_initiale = aujourd_hui + timedelta(days=reglages.jours_apres + 1)
    ancre_initiale = aujourd_hui - timedelta(days=min(reglages.jours_precedents, reglages.jours_avant))
    debut_fenetre, fin_fenetre, jour_ancre = debut_rapide, fin_rapide, ancre_initiale
    chargement_complet_en_attente = debut_fenetre > debut_initial or fin_fenetre < fin_initiale
    offset_px = 0
    scroll_top: int | float = 0
    ancre_seq = 0
    version_navigation = 0
    zoom: str = reglages.zoom
    brouillon: BrouillonDelogement | None = None
    produit_recurrent: str | None = None
    afficher_inactifs: bool = False
    sauvegarde_en_cours = False
    extension_en_cours = False
    colonne_reduite = _colonne_chambre_reduite()
    origines_visibles: dict[int, int] = {}
    chambres_visibles: set[int] = set()
    grille_vue: PlanningGrille | None = None
    cache_fenetre: tuple[date, date, bool] | None = (debut_fenetre, fin_fenetre, False)
    cache_donnees: dict | None = data_initiale
    cache_produits_charges = False
    etats_chambres_recents: dict[int, tuple[str, str]] = {}
    verrous_chambres: dict[int, Lock] = {}

    produits_barre: list[str] = []
    palette_produits_barre: dict[str, tuple[str, str]] = {}
    couleur_produit_barre: tuple[str, str] | None = None
    types_legende: dict[int, str] = {}
    palette_legende: dict[int, tuple[str, str]] = {}

    def _fusionner_produits_recurrents(
        sejours: list[dict],
        conso_par_res: dict[int, dict[int, dict[str, dict[date, int]]]],
    ) -> None:
        for sejour in sejours:
            produits_chambre = conso_par_res.get(sejour["reservation_id"], {}).get(sejour["chambre_id"], {})
            recurrents_sejour: dict[str, dict[date, int]] = {}
            for produit_nom, jours_produit in produits_chambre.items():
                par_jour = {jour: qte for jour in sejour["nuits"] if (qte := jours_produit.get(jour, 0)) > 0}
                if par_jour:
                    recurrents_sejour[produit_nom] = par_jour
            sejour["produits_recurrents"] = recurrents_sejour

    async def _charger_donnees(*, besoin_conso: bool) -> dict | None:
        nonlocal cache_fenetre, cache_donnees, cache_produits_charges
        cle_courante = (debut_fenetre, fin_fenetre, afficher_inactifs)
        if cache_fenetre == cle_courante and cache_donnees is not None:
            data = cache_donnees
            if besoin_conso and not cache_produits_charges:
                reservation_ids = [sejour["reservation_id"] for sejour in data["sejours"]]
                conso_par_res = await run_io(
                    charger_consommations_recurrentes_planning,
                    debut_fenetre,
                    fin_fenetre,
                    reservation_ids,
                )
                if conso_par_res is None or ui.context.client.is_deleted:
                    return None
                _fusionner_produits_recurrents(data["sejours"], conso_par_res)
                if cache_donnees is data:
                    cache_produits_charges = True
            return data
        data = await run_io(
            charger_planning_grille,
            debut_fenetre,
            fin_fenetre,
            inclure_inactifs=afficher_inactifs,
            avec_reglement=reglages.afficher_reglement,
            avec_consommations=besoin_conso,
        )
        if data is None or ui.context.client.is_deleted:
            return None
        cache_fenetre = cle_courante
        cache_donnees = data
        cache_produits_charges = besoin_conso
        return data

    def _preparer_props_et_etat(data: dict, *, saut_ancre: bool = False) -> dict:
        nonlocal origines_visibles, chambres_visibles, produit_recurrent, ancre_seq
        nonlocal produits_barre, palette_produits_barre, couleur_produit_barre, types_legende, palette_legende
        produits_recurrents: list[str] = data.get("produits_recurrents", [])
        if produit_recurrent is not None and produit_recurrent not in produits_recurrents:
            produit_recurrent = None
        produit_affiche = produit_recurrent
        palette_produits = _couleurs_produits_recurrents(produits_recurrents)
        couleur_produit_actif = palette_produits.get(produit_affiche) if produit_affiche is not None else None
        brouillon_affiche = brouillon
        mode_delogement = brouillon_affiche is not None
        types_chambre = data.get("types_chambre", {}) if mode_delogement else {}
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

        palette = _couleurs_types(types_chambre)
        if palette:
            types_visibles = {
                ligne["type_chambre_id"] for lignes in (data["chambres"], sejours_affiches) for ligne in lignes
            }
            palette = {type_id: couleurs for type_id, couleurs in palette.items() if type_id in types_visibles}

        produits_barre = produits_recurrents
        palette_produits_barre = palette_produits
        couleur_produit_barre = couleur_produit_actif
        types_legende = types_chambre
        palette_legende = palette

        if saut_ancre:
            ancre_seq += 1

        nb_jours = (fin_fenetre - debut_fenetre).days
        jours = [debut_fenetre + timedelta(days=offset) for offset in range(nb_jours)]
        _, col_px = ZOOMS[zoom]
        ancre_index = max(0, min(nb_jours - 1, (jour_ancre - debut_fenetre).days))
        return construire_props_grille(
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
            ancre_seq=ancre_seq,
            mode_delogement=mode_delogement,
            palette=palette,
            produit_recurrent=produit_affiche,
            couleur_produit=couleur_produit_actif,
            colonne_chambre_reduite=colonne_reduite,
        )

    async def _appliquer_etat_grille(data: dict, *, saut_ancre: bool = False, maj_barre: bool = True) -> None:
        props = _preparer_props_et_etat(data, saut_ancre=saut_ancre)
        if maj_barre:
            barre_outils.refresh()
        if grille_vue is not None and not grille_vue.is_deleted:
            grille_vue.appliquer_props(props)

    async def _rafraichir(*, saut_ancre: bool = False, maj_barre: bool = True) -> None:
        data = await _charger_donnees(besoin_conso=(produit_recurrent is not None))
        if data is None or ui.context.client.is_deleted:
            return
        await _appliquer_etat_grille(data, saut_ancre=saut_ancre, maj_barre=maj_barre)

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
        nonlocal jour_ancre, offset_px, version_navigation, chargement_complet_en_attente
        version_navigation += 1
        jour_ancre = jour_ancre + timedelta(days=delta)
        offset_px = 0
        if _etendre_si_proche_bord(jour_ancre, ZOOMS[zoom][0]):
            chargement_complet_en_attente = False
            await _rafraichir(saut_ancre=True, maj_barre=(brouillon is not None))
            return
        ancre_index = max(0, (jour_ancre - debut_fenetre).days)
        if grille_vue is not None and not grille_vue.is_deleted:
            grille_vue.scroller_vers(ancre_index, 0, smooth=True)

    async def aller_a_date(valeur: object) -> None:
        nonlocal debut_fenetre, fin_fenetre, jour_ancre, offset_px, version_navigation, chargement_complet_en_attente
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
        version_navigation += 1
        jour_ancre = cible - timedelta(days=1)
        offset_px = 0
        if not (
            debut_fenetre + timedelta(days=_SEUIL_BORD_JOURS)
            <= jour_ancre
            <= fin_fenetre - timedelta(days=ZOOMS[zoom][0] + _SEUIL_BORD_JOURS)
        ):
            debut_fenetre, fin_fenetre = _fenetre_autour(cible)
            chargement_complet_en_attente = False
            await _rafraichir(saut_ancre=True, maj_barre=(brouillon is not None))
            return
        ancre_index = max(0, (jour_ancre - debut_fenetre).days)
        if grille_vue is not None and not grille_vue.is_deleted:
            grille_vue.scroller_vers(ancre_index, 0, smooth=True)

    async def aller_aujourd_hui() -> None:
        nonlocal debut_fenetre, fin_fenetre, jour_ancre, offset_px, version_navigation, chargement_complet_en_attente
        version_navigation += 1
        jour_ancre = ancre_initiale
        offset_px = 0
        if debut_fenetre == debut_initial and fin_fenetre == fin_initiale and grille_vue is not None:
            ancre_index = max(0, (jour_ancre - debut_fenetre).days)
            grille_vue.scroller_vers(ancre_index, 0, smooth=True)
            return
        debut_fenetre, fin_fenetre = debut_initial, fin_initiale
        chargement_complet_en_attente = False
        await _rafraichir(saut_ancre=True, maj_barre=(brouillon is not None))

    async def changer_zoom(evenement: events.ValueChangeEventArguments) -> None:
        nonlocal zoom, offset_px, version_navigation, chargement_complet_en_attente
        nouveau = evenement.value
        if not isinstance(nouveau, str) or nouveau not in ZOOMS or nouveau == zoom:
            return
        zoom = nouveau
        offset_px = 0
        if _etendre_si_proche_bord(jour_ancre, ZOOMS[zoom][0]) or grille_vue is None:
            version_navigation += 1
            chargement_complet_en_attente = False
            await _rafraichir(saut_ancre=True, maj_barre=False)
            return
        nb_jours = (fin_fenetre - debut_fenetre).days
        ancre_index = max(0, min(nb_jours - 1, (jour_ancre - debut_fenetre).days))
        _, col_px = ZOOMS[zoom]
        grille_vue.maj_zoom(col_px, ancre_index)

    async def sur_position(evenement: events.GenericEventArguments) -> None:
        nonlocal jour_ancre, offset_px, extension_en_cours, version_navigation, chargement_complet_en_attente
        position = _parser_position(evenement.args)
        if position is None:
            return
        ancre_index, nouvel_offset, nb_visibles_client = position
        nb_jours = (fin_fenetre - debut_fenetre).days
        index_borne = min(ancre_index, max(0, nb_jours - 1))
        jour_ancre = debut_fenetre + timedelta(days=index_borne)
        offset_px = nouvel_offset
        if grille_vue is not None and not grille_vue.is_deleted:
            grille_vue._props["ancre_index"] = index_borne
            grille_vue._props["ancre_offset"] = offset_px
        if extension_en_cours:
            return
        nb_visibles = nb_visibles_client or ZOOMS[zoom][0]
        if _etendre_si_proche_bord(jour_ancre, nb_visibles):
            extension_en_cours = True
            version_navigation += 1
            chargement_complet_en_attente = False
            try:
                await _rafraichir(saut_ancre=False, maj_barre=(brouillon is not None))
            finally:
                extension_en_cours = False

    async def sur_basculer_etat(evenement: events.GenericEventArguments) -> None:
        if not isinstance(evenement.args, Mapping):
            return
        chambre_id = evenement.args.get("chambre_id")
        if isinstance(chambre_id, bool) or not isinstance(chambre_id, int) or chambre_id <= 0:
            return
        verrou = verrous_chambres.setdefault(chambre_id, Lock())
        async with verrou:
            etat = await run_io(basculer_etat, chambre_id)
            if etat is None or ui.context.client.is_deleted:
                return
            libelle_etat = ETAT_LABEL[etat]
            etats_chambres_recents[chambre_id] = (etat.value, libelle_etat)
            if cache_donnees is not None:
                for ch in cache_donnees.get("chambres", ()):
                    if ch["id"] == chambre_id:
                        ch["etat"] = etat.value
                        ch["etat_label"] = libelle_etat
                        break
            if grille_vue is not None and not grille_vue.is_deleted:
                grille_vue.maj_etat_chambre(chambre_id, etat.value, libelle_etat)

    def sur_basculer_colonne(evenement: events.GenericEventArguments) -> None:
        nonlocal colonne_reduite
        if not isinstance(evenement.args, Mapping) or "reduite" not in evenement.args:
            return
        reduite = bool(evenement.args["reduite"])
        colonne_reduite = reduite
        app.storage.user[_CLE_COLONNE_CHAMBRE_REDUITE] = reduite
        if grille_vue is not None and not grille_vue.is_deleted:
            grille_vue.maj_colonne_reduite(reduite, largeur_colonne_chambre(reduite))

    def sur_ouvrir_reservation(evenement: events.GenericEventArguments) -> None:
        if brouillon is not None or not isinstance(evenement.args, Mapping):
            return
        reservation_uuid = evenement.args.get("reservation_uuid")
        if isinstance(reservation_uuid, str) and reservation_uuid:
            ui.navigate.to(f"/reservations/{reservation_uuid}")

    async def basculer_delogement() -> None:
        nonlocal brouillon, sauvegarde_en_cours, produit_recurrent, version_navigation
        nonlocal cache_fenetre, cache_donnees, cache_produits_charges
        if sauvegarde_en_cours:
            return
        version_navigation += 1
        if brouillon is None:
            fermer_reservation()
            produit_recurrent = None
            brouillon = BrouillonDelogement()
            await _rafraichir(saut_ancre=False, maj_barre=True)
            return
        if brouillon.est_vide:
            brouillon = None
            await _rafraichir(saut_ancre=False, maj_barre=True)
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
        cache_fenetre = None
        cache_donnees = None
        cache_produits_charges = False
        if deplaces == 1:
            ui.notify("1 séjour délogé", type="positive")
        elif deplaces > 1:
            ui.notify(f"{deplaces} séjours délogés", type="positive")
        await _rafraichir(saut_ancre=False, maj_barre=True)

    async def annuler_delogement() -> None:
        nonlocal brouillon, version_navigation
        if brouillon is None or sauvegarde_en_cours:
            return
        version_navigation += 1
        brouillon = None
        await _rafraichir(saut_ancre=False, maj_barre=True)

    async def selectionner_produit_recurrent(nom: str | None) -> None:
        nonlocal produit_recurrent
        if produit_recurrent == nom:
            return
        produit_recurrent = nom
        await _rafraichir(saut_ancre=False, maj_barre=True)

    async def basculer_inactifs() -> None:
        nonlocal afficher_inactifs, version_navigation
        version_navigation += 1
        afficher_inactifs = not afficher_inactifs
        await _rafraichir(saut_ancre=False, maj_barre=True)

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
        await _rafraichir(saut_ancre=False, maj_barre=True)

    @ui.refreshable
    def barre_outils() -> None:
        brouillon_affiche = brouillon
        produit_affiche = produit_recurrent
        produits_recurrents = produits_barre
        palette_produits = palette_produits_barre
        couleur_produit_actif = couleur_produit_barre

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
                {cle: f"{nb}j" for cle, (nb, _) in ZOOMS.items()},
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
        if palette_legende:
            with ui.row().classes("w-full items-center gap-3 flex-wrap").mark("legende-types-planning"):
                for type_id, (fond, texte) in palette_legende.items():
                    with ui.row().classes("items-center gap-1 no-wrap"):
                        ui.element("div").classes("w-3 h-3 rounded-sm").style(
                            f"background-color: {fond}; border: 2px solid {texte};"
                        )
                        ui.label(types_legende[type_id]).classes("text-xs text-ardoise")

    with page("/", "Planning", afficher_entete=False, pleine_largeur=True, menu_masquable=True):
        props_initiaux = _preparer_props_et_etat(data_initiale, saut_ancre=False)
        barre_outils()
        with ui.card().props("flat bordered").classes("planning-carte w-full p-0 overflow-hidden rounded-lg"):
            if not data_initiale["chambres"]:
                etat_vide(
                    "bed",
                    "Aucune chambre n'est encore configurée.",
                    "Ajouter une chambre",
                    CHEMIN_GESTION_CHAMBRES,
                )
            else:
                grille_vue = PlanningGrille(props_initiaux)
                grille_vue.on("planningposition", sur_position)
                grille_vue.on("drop", sur_depot)
                grille_vue.on("basculer_etat", sur_basculer_etat)
                grille_vue.on("basculer_colonne", sur_basculer_colonne)
                grille_vue.on("ouvrir_reservation", sur_ouvrir_reservation)

        if grille_vue is None or ui.context.client.is_deleted:
            return
        try:
            position = _parser_position_memorisee(await ui.run_javascript("window.__planning?.lirePosition() ?? null"))
        except TimeoutError:
            position = None
        if ui.context.client.is_deleted:
            return

        if position is not None:
            jour, fraction, haut = position
            _, col_px = ZOOMS[zoom]
            nouvel_offset = min(col_px - 1, round(fraction * col_px))
            if (
                debut_initial <= jour < fin_initiale
                and debut_fenetre == debut_initial
                and fin_fenetre == fin_initiale
                and jour == jour_ancre
                and nouvel_offset == offset_px
                and haut == scroll_top
            ):
                return
            nav_avant = version_navigation
            inactifs_avant = afficher_inactifs
            cible_debut, cible_fin = (
                (debut_initial, fin_initiale) if debut_initial <= jour < fin_initiale else _fenetre_autour(jour)
            )
            if (cible_debut, cible_fin) != (debut_fenetre, fin_fenetre):
                data_etendue = await run_io(
                    charger_planning_grille,
                    cible_debut,
                    cible_fin,
                    inclure_inactifs=inactifs_avant,
                    avec_reglement=reglages.afficher_reglement,
                    avec_consommations=False,
                )
                if (
                    data_etendue is None
                    or ui.context.client.is_deleted
                    or version_navigation != nav_avant
                    or afficher_inactifs != inactifs_avant
                    or brouillon is not None
                    or produit_recurrent is not None
                ):
                    return
                debut_fenetre, fin_fenetre = cible_debut, cible_fin
                if etats_chambres_recents:
                    for ch in data_etendue.get("chambres", ()):
                        etat_recent = etats_chambres_recents.get(ch["id"])
                        if etat_recent is not None:
                            ch["etat"], ch["etat_label"] = etat_recent
                cache_fenetre = (debut_fenetre, fin_fenetre, inactifs_avant)
                cache_donnees = data_etendue
                cache_produits_charges = False
                chargement_complet_en_attente = False
                jour_ancre = jour
                offset_px = nouvel_offset
                scroll_top = haut
                await _appliquer_etat_grille(data_etendue, saut_ancre=True, maj_barre=False)
                return
            jour_ancre = jour
            offset_px = nouvel_offset
            scroll_top = haut
            ancre_seq += 1
            grille_vue._props["ancre_index"] = max(0, (jour_ancre - debut_fenetre).days)
            grille_vue._props["ancre_offset"] = offset_px
            grille_vue._props["scroll_top"] = scroll_top
            grille_vue._props["ancre_seq"] = ancre_seq
            grille_vue.update()
            return

        if chargement_complet_en_attente:
            nav_avant = version_navigation
            inactifs_avant = afficher_inactifs
            conso_avant = produit_recurrent is not None
            data_complete = await run_io(
                charger_planning_grille,
                debut_initial,
                fin_initiale,
                inclure_inactifs=inactifs_avant,
                avec_reglement=reglages.afficher_reglement,
                avec_consommations=conso_avant,
            )
            if (
                data_complete is None
                or ui.context.client.is_deleted
                or version_navigation != nav_avant
                or afficher_inactifs != inactifs_avant
                or brouillon is not None
                or (produit_recurrent is not None) != conso_avant
            ):
                return
            produits_avant = list(produits_barre)
            debut_fenetre, fin_fenetre = debut_initial, fin_initiale
            if etats_chambres_recents:
                for ch in data_complete.get("chambres", ()):
                    etat_recent = etats_chambres_recents.get(ch["id"])
                    if etat_recent is not None:
                        ch["etat"], ch["etat_label"] = etat_recent
            cache_fenetre = (debut_fenetre, fin_fenetre, inactifs_avant)
            cache_donnees = data_complete
            cache_produits_charges = conso_avant
            chargement_complet_en_attente = False
            maj_barre = list(data_complete.get("produits_recurrents", [])) != produits_avant
            await _appliquer_etat_grille(data_complete, saut_ancre=False, maj_barre=maj_barre)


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
        montant_sejour = sejour.get("montant_sejour_centimes", montant_forfait)
        nb_nuits = sejour.get("nb_nuits")
        if nb_nuits is None and sejour.get("date_debut") and sejour.get("date_fin"):
            nb_nuits = (sejour["date_fin"] - sejour["date_debut"]).days
        libelle_forfait = f"Séjour : {format_euros(montant_sejour)} (forfait)"
        if nb_nuits and nb_nuits > 0:
            prix_nuit_approx = prix_nuit_depuis_montant(montant_sejour, nb_nuits)
            libelle_forfait += f" · ≈\u00a0{format_euros(prix_nuit_approx)}/nuit"
        morceaux.append(_ligne_html(libelle_forfait, "text-ardoise"))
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
                f"{_ligne_html(texte_infobulle_evenement(ev), 'text-slate-700 min-w-0')}</div>"
            )
    return "".join(morceaux)
