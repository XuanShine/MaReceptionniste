from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from itertools import pairwise
from typing import Any

from nicegui import ui

from ma_receptionniste.consultations import STATUT_SEJOUR, nom_planning, repartir_sous_lignes
from ma_receptionniste.models import HauteurPlanning, ReglagesPlanning, StatutReservation
from ma_receptionniste.pages.evenements import formater_periode_incluse
from ma_receptionniste.pages.theme import JOURS, MOIS, couleur_texte_lisible

LARGEUR_CHAMBRE_PX = 208
LARGEUR_CHAMBRE_REDUITE_PX = 48
HAUTEURS_LIGNE_PX = {
    HauteurPlanning.compacte: 34,
    HauteurPlanning.normale: 40,
    HauteurPlanning.large: 52,
}


def largeur_colonne_chambre(reduite: bool) -> int:
    return LARGEUR_CHAMBRE_REDUITE_PX if reduite else LARGEUR_CHAMBRE_PX


def texte_infobulle_evenement(evenement: dict) -> str:
    periode = formater_periode_incluse(evenement["date_debut"], evenement["date_fin"])
    blocage = "Réservations bloquées" if evenement["bloquer_reservations"] else None
    return " · ".join(filter(None, (evenement["importance_label"], periode, blocage, evenement["note"])))


def _texte_infobulle_evenements(evenements: list[dict]) -> str:
    return "\n".join(texte_infobulle_evenement(ev) for ev in evenements)


def _groupes_mois(jours: list[date]) -> list[dict[str, Any]]:
    groupes: list[dict[str, Any]] = []
    courant: tuple[int, int] | None = None
    compte = 0
    for jour in jours:
        cle = (jour.year, jour.month)
        if cle != courant:
            if courant is not None:
                groupes.append({"libelle": f"{MOIS[courant[1] - 1].capitalize()} {courant[0]}", "nb_jours": compte})
            courant = cle
            compte = 1
        else:
            compte += 1
    if courant is not None:
        groupes.append({"libelle": f"{MOIS[courant[1] - 1].capitalize()} {courant[0]}", "nb_jours": compte})
    return groupes


def _segments_evenements_chambre(
    jours: list[date],
    evenements_chambre: list[dict],
) -> tuple[list[dict[str, Any]], set[date]]:
    if not evenements_chambre or not jours:
        return [], set()
    par_jour: dict[date, list[dict]] = defaultdict(list)
    for ev in evenements_chambre:
        for jour in ev["jours"]:
            par_jour[jour].append(ev)
    for liste in par_jour.values():
        liste.sort(key=lambda ev: (ev["rang"], ev["id"]))

    segments: list[dict[str, Any]] = []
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
    return segments, set(par_jour.keys())


def _style_etiquettes_props(
    etiquettes: list[dict],
) -> tuple[str | None, str | None, str | None, str | None, bool]:
    if not etiquettes:
        return None, None, None, None, False
    couleurs = [etiquette["couleur"] for etiquette in etiquettes]
    textes = {couleur_texte_lisible(couleur) for couleur in couleurs}
    if len(couleurs) == 1:
        return couleurs[0], None, next(iter(textes)), "rgba(0, 0, 0, 0.22)", False
    total = len(couleurs)
    stops = ", ".join(
        f"{couleur} {i * 100 / total:.4f}% {(i + 1) * 100 / total:.4f}%"
        for i, couleur in enumerate(couleurs)
    )
    mixte = len(textes) > 1
    couleur_texte = "#0f172a" if mixte else next(iter(textes))
    return (
        couleurs[0],
        f"linear-gradient(to bottom, {stops})",
        couleur_texte,
        "rgba(0, 0, 0, 0.25)",
        mixte,
    )


def construire_props_grille(
    jours: list[date],
    aujourd_hui: date,
    chambres: list[dict],
    sejours: list[dict],
    evenements: Sequence[dict] = (),
    *,
    reglages: ReglagesPlanning,
    col_px: int,
    ancre_index: int,
    offset_px: int,
    scroll_top: int | float,
    ancre_seq: int,
    mode_delogement: bool,
    palette: Mapping[int, tuple[str, str]],
    produit_recurrent: str | None = None,
    couleur_produit: tuple[str, str] | None = None,
    colonne_chambre_reduite: bool = False,
) -> dict[str, Any]:
    largeur = largeur_colonne_chambre(colonne_chambre_reduite)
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

    debut = jours[0]
    fin_incluse = jours[-1] + timedelta(days=1)
    mode_produit = produit_recurrent is not None and couleur_produit is not None

    chambres_props: list[dict[str, Any]] = []
    sejours_props: list[dict[str, Any]] = []
    ligne_grille = 3

    for chambre in chambres:
        cid = chambre["id"]
        sous_lignes = repartir_sous_lignes(sejours_par_chambre[cid])
        ev_chambre = [*evenements_toutes, *evenements_par_chambre[cid]]
        segments_ev, jours_evenements = _segments_evenements_chambre(jours, ev_chambre)
        couleurs_chambre = palette.get(chambre["type_chambre_id"])
        chambres_props.append(
            {
                "id": cid,
                "nom": chambre["nom"],
                "type_chambre": chambre["type_chambre"],
                "etat": chambre["etat"],
                "etat_label": chambre["etat_label"],
                "fond": couleurs_chambre[0] if couleurs_chambre else None,
                "texte": couleurs_chambre[1] if couleurs_chambre else None,
                "row_start": ligne_grille,
                "row_span": len(sous_lignes),
                "sous_lignes": list(range(ligne_grille, ligne_grille + len(sous_lignes))),
                "evenements": segments_ev,
            }
        )
        for rang, sous_ligne in enumerate(sous_lignes, start=ligne_grille):
            jonctions_debut = {
                suivant["date_debut"]
                for precedent, suivant in pairwise(sous_ligne)
                if precedent["reservation_id"] == suivant["reservation_id"]
                and precedent["date_fin"] == suivant["date_debut"]
            }
            for sejour in sous_ligne:
                nuits = sejour["nuits"]
                colonne = (nuits[0] - debut).days + 2
                sur_evenement = bool(jours_evenements) and any(nuit in jours_evenements for nuit in nuits)
                est_fantome = bool(sejour.get("inactif"))
                statut_sejour = StatutReservation(str(sejour["statut"]))
                affichage = STATUT_SEJOUR[statut_sejour]
                nom = nom_planning(sejour["nom"], statut_sejour, arrive=bool(sejour.get("arrive")))

                couleurs_type = palette.get(sejour["type_chambre_id"])
                fond: str | None = None
                fond_image: str | None = None
                texte: str | None = None
                barre_fond: str | None = None
                fond_texte_mixte = False
                etiquettes_count = 0

                if not mode_produit and not est_fantome:
                    if couleurs_type is not None:
                        fond, texte = couleurs_type
                        barre_fond = texte
                    else:
                        etiquettes = sejour.get("etiquettes", [])
                        if etiquettes:
                            fond, fond_image, texte, barre_fond, fond_texte_mixte = _style_etiquettes_props(etiquettes)
                            etiquettes_count = len(etiquettes)

                nuits_cases: list[dict[str, Any]] | None = None
                if mode_produit and produit_recurrent is not None:
                    quantites_jour = sejour.get("produits_recurrents", {}).get(produit_recurrent, {})
                    nuits_cases = [{"jour": nuit.isoformat(), "qte": quantites_jour.get(nuit, 0)} for nuit in nuits]

                joint_gauche = sejour["date_debut"] in jonctions_debut
                joint_droite = sejour["date_fin"] in jonctions_debut
                sejours_props.append(
                    {
                        "id": sejour["id"],
                        "chambre_id": cid,
                        "reservation_uuid": sejour["reservation_uuid"],
                        "row": rang,
                        "col": colonne,
                        "span": len(nuits),
                        "nom": nom,
                        "partenaire": sejour["partenaire"] if reglages.afficher_partenaire else None,
                        "inactif": est_fantome,
                        "statut": statut_sejour.value,
                        "statut_libelle": affichage.libelle,
                        "couleur_statut": affichage.couleur,
                        "reglee": bool(sejour["reservation_reglee"]),
                        "deloge": bool(sejour.get("deloge")),
                        "joint_gauche": joint_gauche,
                        "joint_droite": joint_droite,
                        "arrondi_gauche": not (joint_gauche or sejour["date_debut"] < debut),
                        "arrondi_droite": not (joint_droite or sejour["date_fin"] > fin_incluse),
                        "sur_evenement": sur_evenement,
                        "fond": fond,
                        "texte": texte,
                        "fond_image": fond_image,
                        "barre_fond": barre_fond,
                        "fond_texte_mixte": fond_texte_mixte,
                        "etiquettes_count": etiquettes_count,
                        "nuits_cases": nuits_cases,
                    }
                )
        ligne_grille += len(sous_lignes)

    hauteur_val = str(reglages.hauteur.value if hasattr(reglages.hauteur, "value") else reglages.hauteur)
    return {
        "debut": debut.isoformat(),
        "debut_weekday": debut.weekday(),
        "nb_jours": len(jours),
        "aujourdhui": aujourd_hui.isoformat(),
        "jours": [
            {
                "iso": jour.isoformat(),
                "jour_court": f"{JOURS[jour.weekday()][:3]}.",
                "numero": str(jour.day),
                "auj": jour == aujourd_hui,
                "we": jour.weekday() >= 5,
            }
            for jour in jours
        ],
        "groupes_mois": _groupes_mois(jours),
        "chambres": chambres_props,
        "sejours": sejours_props,
        "col_px": col_px,
        "largeur_chambre": largeur,
        "colonne_reduite": bool(colonne_chambre_reduite),
        "ancre_index": ancre_index,
        "ancre_offset": offset_px,
        "scroll_top": scroll_top,
        "ancre_seq": ancre_seq,
        "mode_delogement": bool(mode_delogement),
        "produit_recurrent": produit_recurrent,
        "couleur_produit": list(couleur_produit) if couleur_produit is not None else None,
        "reglages": {
            "hauteur": hauteur_val,
            "hauteur_px": HAUTEURS_LIGNE_PX[reglages.hauteur],
            "surligner_week_ends": bool(reglages.surligner_week_ends),
            "afficher_reglement": bool(reglages.afficher_reglement),
            "afficher_partenaire": bool(reglages.afficher_partenaire),
            "infobulles_actives": bool(reglages.infobulles_actives),
            "infobulle_delai_ms": int(reglages.infobulle_delai_ms),
            "infobulle_chambre_en_tete": bool(reglages.infobulle_chambre_en_tete),
        },
    }


class PlanningGrille(
    ui.element,
    component="planning_grille.js",
    dependencies=["planning_entete_chambre.js", "planning_sejour.js", "planning_infobulle.js"],
):
    """Composant Vue 3 de la grille planning."""

    def __init__(self, props: dict[str, Any]) -> None:
        super().__init__()
        self.mark("conteneur-planning", "grille-planning")
        self._synchroniser_props(props)

    def _synchroniser_styles_racine(self) -> None:
        reglages = self._props.get("reglages") or {}
        self._style["--planning-largeur-jour"] = f"{self._props.get('col_px', 88)}px"
        self._style["--planning-largeur-chambre"] = f"{self._props.get('largeur_chambre', LARGEUR_CHAMBRE_PX)}px"
        self._style["--planning-hauteur-ligne"] = f"{reglages.get('hauteur_px', 40)}px"
        if reglages.get("hauteur") == "compacte":
            self._style["--planning-marge-sejour"] = "1px"
        else:
            self._style.pop("--planning-marge-sejour", None)
        if not reglages.get("surligner_week_ends", True):
            self._style["--planning-fond-week-end"] = "transparent"
        else:
            self._style.pop("--planning-fond-week-end", None)

    def _synchroniser_props(self, props: dict[str, Any]) -> None:
        self._props.update(props)
        self._synchroniser_styles_racine()

    def appliquer_props(self, props: dict[str, Any]) -> None:
        self._synchroniser_props(props)
        self.update()

    def maj_etat_chambre(self, chambre_id: int, etat: str, etat_label: str) -> None:
        chambres = self._props.get("chambres", [])
        modifie = False
        for chambre in chambres:
            if chambre["id"] == chambre_id:
                chambre["etat"] = etat
                chambre["etat_label"] = etat_label
                modifie = True
                break
        if modifie:
            self.update()
            self.run_method("invaliderInfobulleChambre", chambre_id)

    def maj_zoom(self, col_px: int, ancre_index: int) -> None:
        self._props["col_px"] = col_px
        self._props["ancre_index"] = ancre_index
        self._props["ancre_offset"] = 0
        self._synchroniser_styles_racine()
        self.update()

    def maj_colonne_reduite(self, reduite: bool, largeur_chambre: int) -> None:
        self._props["colonne_reduite"] = bool(reduite)
        self._props["largeur_chambre"] = largeur_chambre
        self._synchroniser_styles_racine()
        self.update()

    def scroller_vers(self, ancre_index: int, offset_px: int = 0, *, smooth: bool = True) -> None:
        self._props["ancre_index"] = ancre_index
        self._props["ancre_offset"] = offset_px
        self.update()
        self.run_method("scrollToDayIndex", ancre_index, offset_px, smooth)

    def _displayed_contents(self, *, only_visible: bool) -> list[Any]:
        del only_visible
        contenus: list[Any] = []
        colonne_reduite = bool(self._props.get("colonne_reduite", False))
        if not colonne_reduite:
            contenus.append("Chambre")
        for groupe in self._props.get("groupes_mois", ()):
            contenus.append(groupe["libelle"])
        for jour in self._props.get("jours", ()):
            contenus.append(jour["jour_court"])
            contenus.append(jour["numero"])
        for chambre in self._props.get("chambres", ()):
            contenus.append(chambre["nom"])
            if not colonne_reduite and chambre.get("type_chambre"):
                contenus.append(chambre["type_chambre"])
        reglages = self._props.get("reglages") or {}
        afficher_partenaire = bool(reglages.get("afficher_partenaire", True))
        produit_actif = (
            self._props.get("produit_recurrent") is not None
            and self._props.get("couleur_produit") is not None
        )
        for sejour in self._props.get("sejours", ()):
            if produit_actif:
                for case in sejour.get("nuits_cases") or ():
                    contenus.append(str(case["qte"]))
            else:
                contenus.append(sejour["nom"])
                if sejour.get("inactif"):
                    contenus.append(sejour["statut_libelle"])
                if afficher_partenaire and sejour.get("partenaire"):
                    contenus.append(sejour["partenaire"])
        return contenus
