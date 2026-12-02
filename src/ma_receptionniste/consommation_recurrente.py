"""Dates servies par ligne de consommation et quantités journalières du planning."""

from collections.abc import Iterable
from datetime import date, timedelta

from ma_receptionniste.models import Consommation, ConsommationDate, Sejour


def _champ(sejour: Sejour | dict, nom: str):
    return sejour[nom] if isinstance(sejour, dict) else getattr(sejour, nom)


def jours_du_sejour(sejour: Sejour | dict) -> list[date]:
    debut = _champ(sejour, "date_debut")
    fin = _champ(sejour, "date_fin")
    return [debut + timedelta(days=ecart) for ecart in range((fin - debut).days)]


def chambres_du_sejour(sejours: Iterable[Sejour | dict]) -> dict[int, str]:
    chambres = {}
    for sejour in sorted(sejours, key=lambda ligne: _champ(ligne, "date_debut")):
        identifiant = _champ(sejour, "chambre_id")
        if identifiant is not None:
            chambres.setdefault(identifiant, sejour["chambre_nom"] if isinstance(sejour, dict) else sejour.chambre.nom)
    return chambres


def jours_par_chambre(sejours: Iterable[Sejour | dict]) -> dict[int, set[date]]:
    jours = {}
    for sejour in sejours:
        chambre_id = _champ(sejour, "chambre_id")
        if chambre_id is not None:
            jours.setdefault(chambre_id, set()).update(jours_du_sejour(sejour))
    return jours


def definir_dates(ligne: Consommation, jours: set[date]) -> None:
    existantes = {selection.date for selection in ligne.dates}
    ligne.dates[:] = [selection for selection in ligne.dates if selection.date in jours]
    ligne.dates.extend(ConsommationDate(date=jour) for jour in sorted(jours - existantes))
    ligne.quantite = ligne.quantite_par_jour * len(jours)


def quantites_par_chambre_et_jour(consommations: Iterable[Consommation]) -> dict[int, dict[str, dict[date, int]]]:
    totaux = {}
    for ligne in consommations:
        if ligne.quantite_par_jour is not None and ligne.chambre_id is not None:
            jours = totaux.setdefault(ligne.chambre_id, {}).setdefault(ligne.libelle, {})
            for selection in ligne.dates:
                jours[selection.date] = jours.get(selection.date, 0) + ligne.quantite_par_jour
    return totaux
