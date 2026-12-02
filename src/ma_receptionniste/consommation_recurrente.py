"""Consommations prises certains jours seulement, notées en YAML dans ``notes_internes``.

Aucune base ici : la fiche affiche, ``saisie.py`` écrit. Une note qu'on ne sait pas lire
lève ``NoteIllisible`` et ne doit jamais être réécrite.
"""

from __future__ import annotations

import copy
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from typing import TYPE_CHECKING

import yaml

if TYPE_CHECKING:
    from ma_receptionniste.models import Consommation

# La clé de chambre dans la note. Le nom affiché remet un espace : « Chambre 12 ».
PREFIXE_CHAMBRE = "Chambre_"
CLE_SUIVI = "Dates par ligne de consommation"
CLE_CHAMBRES = "Chambres par ligne de consommation"


class NoteIllisible(ValueError):
    """Le YAML de la note interne est invalide ou n'a pas la forme attendue."""


def cle_chambre(chambre: str) -> str:
    return f"{PREFIXE_CHAMBRE}{chambre}"


def lire(note: str | None) -> dict:
    """Vide ou blanc donne ``{}``. Un YAML invalide ou mal formé lève ``NoteIllisible``."""
    if note is None or not note.strip():
        return {}
    try:
        charge = yaml.safe_load(note)
    except yaml.YAMLError as erreur:
        raise NoteIllisible("La note interne n'est pas un YAML lisible") from erreur
    if charge is None:
        return {}
    if not isinstance(charge, dict):
        raise NoteIllisible("La note interne n'est pas un YAML lisible")
    return _canonique(charge)


def ecrire(donnees: dict) -> str:
    """YAML stable : clés triées, dates ISO non quotées. Rien à noter donne une chaîne vide."""
    propre = _canonique(copy.deepcopy(donnees or {}))
    if not propre:
        return ""
    # PyYAML lit 2026-11-11 comme une date. On les garde : le dump reste non quoté, dans l'ordre.
    return yaml.safe_dump(propre, allow_unicode=True, sort_keys=True, default_flow_style=False, width=4096)


def jours_du_sejour(sejour: object) -> list[date]:
    """Dates du séjour, du jour d'arrivée inclus au jour du départ exclu."""
    debut = _champ(sejour, "date_debut")
    fin = _champ(sejour, "date_fin")
    return [debut + timedelta(days=ecart) for ecart in range((fin - debut).days)]


def chambres_du_sejour(sejours: Iterable) -> dict[int, str]:
    chambres = {}
    for sejour in sorted(sejours, key=lambda ligne: _champ(ligne, "date_debut")):
        identifiant = _champ(sejour, "chambre_id")
        if identifiant is not None:
            chambres.setdefault(identifiant, sejour["chambre_nom"] if isinstance(sejour, dict) else sejour.chambre.nom)
    return chambres


def jours_par_chambre(sejours: Iterable) -> dict[str, set[date]]:
    chambres: dict[str, set[date]] = {}
    for sejour in sorted(sejours, key=lambda ligne: _champ(ligne, "date_debut")):
        if isinstance(sejour, dict):
            if sejour["chambre_id"] is None:
                continue
            nom = sejour["chambre_nom"]
        else:
            nom = sejour.chambre.nom
        chambres.setdefault(cle_chambre(nom), set()).update(jours_du_sejour(sejour))
    return chambres


@dataclass
class SuiviConsommations:
    note: dict
    lignes: dict[int, Consommation]
    dates: dict[int, dict[str, list[date]]]
    chambres: dict[int, str]

    @classmethod
    def charger(
        cls, note: dict, consommations: Iterable[Consommation], chambres: dict[int, str]
    ) -> SuiviConsommations:
        note = copy.deepcopy(note)
        lignes = {ligne.id: ligne for ligne in consommations if ligne.id is not None}
        dates = note.pop(CLE_SUIVI, {})
        anciens_totaux = note.get("Consommation", {})
        # Retire le cumul précédent des couples déjà suivis pour isoler les anciennes notes.
        for identifiant, dates_par_chambre in dates.items():
            ligne = lignes.get(identifiant)
            if ligne is not None:
                for chambre in dates_par_chambre:
                    anciens_totaux.get(chambre, {}).pop(ligne.libelle, None)
        return cls(note, lignes, dates, chambres)

    def reprendre_anciennes_dates(self, produits_recurrents: set[str]) -> None:
        premieres_lignes = {}
        for identifiant, ligne in sorted(self.lignes.items()):
            if ligne.libelle in produits_recurrents:
                premieres_lignes.setdefault(ligne.libelle, identifiant)
        for chambre, produits in self.note.get("Consommation", {}).items():
            for produit in produits.keys() & premieres_lignes.keys():
                self.dates.setdefault(premieres_lignes[produit], {})[chambre] = sorted(produits.pop(produit))

    def selectionner_chambre(self, identifiant: int, chambre: str | None, jours: dict[str, set[date]]) -> None:
        if chambre is not None and (cle := cle_chambre(chambre)) in jours:
            self.dates.setdefault(identifiant, {}).setdefault(cle, sorted(jours[cle]))

    def recalculer_quantite(self, ligne: Consommation, jours: dict[str, set[date]]) -> bool:
        if ligne.quantite_par_jour is None:
            return False
        chambres = self.dates.get(ligne.id, {})
        cases = sum(len(jours.get(chambre, set()).intersection(dates)) for chambre, dates in chambres.items())
        total = ligne.quantite_par_jour * cases
        modifie = total != ligne.quantite
        ligne.quantite = total
        return modifie

    def totaux_consommation(self) -> dict[str, dict[str, dict[date, int]]]:
        totaux = copy.deepcopy(self.note.get("Consommation", {}))
        for identifiant, chambres in self.dates.items():
            ligne = self.lignes.get(identifiant)
            if ligne is None:
                continue
            par_jour = ligne.quantite_par_jour if ligne.quantite_par_jour is not None else ligne.quantite
            for chambre, jours in chambres.items():
                quantites = totaux.setdefault(chambre, {}).setdefault(ligne.libelle, {})
                for jour in jours:
                    quantites[jour] = quantites.get(jour, 0) + par_jour
        return totaux

    def yaml(self) -> str:
        resultat = copy.deepcopy(self.note)
        totaux = self.totaux_consommation()
        if totaux:
            resultat["Consommation"] = totaux
        else:
            resultat.pop("Consommation", None)
        if self.dates:
            resultat[CLE_SUIVI] = self.dates
        resultat.pop(CLE_CHAMBRES, None)
        affectations = {
            identifiant: {"Produit": ligne.libelle, "Chambre": cle_chambre(self.chambres[ligne.chambre_id])}
            for identifiant, ligne in self.lignes.items()
            if ligne.chambre_id in self.chambres
        }
        if affectations:
            resultat[CLE_CHAMBRES] = affectations
        return ecrire(resultat)


def _nom_chambre_sejour(sejour: object, noms_chambres: Mapping[int, str] | None) -> tuple[int | None, str | None]:
    identifiant = _champ(sejour, "chambre_id")
    if identifiant is None:
        return None, None
    if noms_chambres is not None:
        return identifiant, noms_chambres.get(identifiant)
    if isinstance(sejour, dict):
        return identifiant, sejour["chambre_nom"]
    return identifiant, sejour.chambre.nom


def quantites_par_chambre_et_jour(
    note_brute: str | None,
    consommations: Iterable[Consommation],
    sejours: Iterable,
    noms_chambres: Mapping[int, str] | None = None,
) -> dict[str, dict[str, dict[date, int]]]:
    """Quantités par chambre (``Chambre_<nom>``), produit et jour pour une réservation.

    Combine le suivi par ligne, les consommations récurrentes non encore initialisées
    et les anciennes notes ``Consommation``. Une note illisible donne ``{}``.
    """
    try:
        note = lire(note_brute)
    except NoteIllisible:
        return {}
    chambres: dict[int, str] = {}
    jours: dict[str, set[date]] = {}
    for sejour in sorted(sejours, key=lambda ligne: _champ(ligne, "date_debut")):
        chambre_id, nom = _nom_chambre_sejour(sejour, noms_chambres)
        if chambre_id is None or nom is None:
            continue
        chambres.setdefault(chambre_id, nom)
        jours.setdefault(cle_chambre(nom), set()).update(jours_du_sejour(sejour))
    suivi = SuiviConsommations.charger(note, consommations, chambres)
    recurrents_par_jour = {
        ligne.libelle for ligne in suivi.lignes.values() if ligne.quantite_par_jour is not None
    }
    if recurrents_par_jour and any(suivi.note.get("Consommation", {}).values()):
        suivi.reprendre_anciennes_dates(recurrents_par_jour)
    for identifiant, ligne in suivi.lignes.items():
        if ligne.quantite_par_jour is not None and identifiant not in suivi.dates:
            nom = chambres.get(ligne.chambre_id, next(iter(chambres.values()), None))
            suivi.selectionner_chambre(identifiant, nom, jours)
    return suivi.totaux_consommation()


def _champ(sejour: object, nom: str) -> date:
    if isinstance(sejour, dict):
        return sejour[nom]
    return getattr(sejour, nom)


def _canonique(charge: dict) -> dict:
    resultat: dict = {}
    for cle, valeur in charge.items():
        if not isinstance(cle, str):
            raise NoteIllisible("La note interne n'est pas un YAML lisible")
        if cle == "Consommation":
            resultat[cle] = _canonique_consommation(valeur)
        elif cle == CLE_SUIVI:
            resultat[cle] = _canonique_suivi(valeur)
        else:
            resultat[cle] = valeur
    return _nettoyer(resultat)


def _canonique_consommation(valeur: object) -> dict:
    if valeur is None:
        return {}
    if not isinstance(valeur, dict):
        raise NoteIllisible("La note interne n'est pas un YAML lisible")
    chambres: dict = {}
    for cle, produits in valeur.items():
        if not isinstance(cle, str) or not isinstance(produits, dict):
            raise NoteIllisible("La note interne n'est pas un YAML lisible")
        propres: dict = {}
        for produit, jours in produits.items():
            if not isinstance(produit, str) or not isinstance(jours, dict):
                raise NoteIllisible("La note interne n'est pas un YAML lisible")
            propres[produit] = {_comme_date(jour): _comme_nombre(nombre) for jour, nombre in jours.items()}
        chambres[cle] = propres
    return chambres


def _canonique_suivi(valeur: object) -> dict[int, dict[str, list[date]]]:
    if not isinstance(valeur, dict):
        raise NoteIllisible("Le suivi des consommations est illisible")
    suivi = {}
    for identifiant, chambres in valeur.items():
        if type(identifiant) is not int or identifiant < 1 or not isinstance(chambres, dict):
            raise NoteIllisible("Le suivi des consommations est illisible")
        dates = {}
        for chambre, jours in chambres.items():
            if not isinstance(chambre, str) or not isinstance(jours, list):
                raise NoteIllisible("Le suivi des consommations est illisible")
            dates[chambre] = sorted({_comme_date(jour) for jour in jours})
        suivi[identifiant] = dates
    return suivi


def _comme_date(valeur: object) -> date:
    if type(valeur) is date:
        return valeur
    if isinstance(valeur, str):
        try:
            return date.fromisoformat(valeur)
        except ValueError:
            raise NoteIllisible("La note interne n'est pas un YAML lisible") from None
    raise NoteIllisible("La note interne n'est pas un YAML lisible")


def _comme_nombre(valeur: object) -> int:
    if isinstance(valeur, bool) or not isinstance(valeur, int):
        raise NoteIllisible("La note interne n'est pas un YAML lisible")
    return valeur


def _nettoyer(donnees: dict) -> dict:
    conso = donnees.get("Consommation")
    if isinstance(conso, dict):
        chambres = {}
        for cle, produits in conso.items():
            if not isinstance(produits, dict):
                continue
            propres = {produit: jours for produit, jours in produits.items() if isinstance(jours, dict)}
            if propres:
                chambres[cle] = propres
        if chambres:
            donnees["Consommation"] = chambres
        else:
            donnees.pop("Consommation", None)
    return donnees
