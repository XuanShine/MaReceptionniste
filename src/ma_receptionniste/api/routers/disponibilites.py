"""Endpoints de lecture des disponibilités, du planning et du résumé du jour."""

from __future__ import annotations

from dataclasses import asdict
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from fastapi.encoders import jsonable_encoder

from ma_receptionniste.api.dependances import exiger_scope
from ma_receptionniste.api.erreurs import ErreurApi
from ma_receptionniste.api_cles import ContexteAuthApi, ScopeApi
from ma_receptionniste.consultations import charger_planning, charger_resume
from ma_receptionniste.disponibilites import disponibilites_par_type, matrice_disponibilites

router = APIRouter(tags=["Disponibilités & Planning"])

_MAX_JOURS_FENETRE = 366


def _valider_fenetre(date_debut: date, date_fin: date) -> None:
    if date_fin <= date_debut:
        raise ErreurApi(400, "periode_invalide", "date_fin doit être strictement postérieure à date_debut.")
    if (date_fin - date_debut).days > _MAX_JOURS_FENETRE:
        raise ErreurApi(400, "periode_trop_longue", f"La fenêtre ne peut pas dépasser {_MAX_JOURS_FENETRE} jours.")


@router.get("/disponibilites")
def lire_disponibilites_api(
    date_debut: Annotated[date, Query(description="Premier jour inclus (YYYY-MM-DD).")],
    date_fin: Annotated[date, Query(description="Dernier jour exclu (YYYY-MM-DD).")],
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.disponibilites_read))],
) -> dict:
    """Retourne les disponibilités par chambre et agrégées par type de chambre sur `[date_debut, date_fin)`.

    Les chambres non vendables sont exclues.

    Fenêtre maximale : 366 jours. Scope requis : `disponibilites:read`.
    """
    _valider_fenetre(date_debut, date_fin)
    matrice = matrice_disponibilites(date_debut, date_fin)
    par_type = disponibilites_par_type(matrice)
    return jsonable_encoder(
        {
            "dates": matrice["dates"],
            "types": matrice["types"],
            "chambres": matrice["chambres"],
            "par_chambre": matrice["valeurs"],
            "par_type": par_type["valeurs"],
        }
    )


@router.get("/planning")
def lire_planning_api(
    date_debut: Annotated[date, Query(description="Premier jour inclus (YYYY-MM-DD).")],
    date_fin: Annotated[date, Query(description="Dernier jour exclu (YYYY-MM-DD).")],
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.disponibilites_read))],
) -> dict:
    """Retourne la grille complète du planning (chambres, séjours, événements, couleurs) sur `[date_debut, date_fin)`.

    Fenêtre maximale : 366 jours. Scope requis : `disponibilites:read`.
    """
    _valider_fenetre(date_debut, date_fin)
    return jsonable_encoder(charger_planning(date_debut, date_fin))


@router.get("/resume-jour")
def lire_resume_jour_api(
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.disponibilites_read))],
) -> dict:
    """Retourne les indicateurs du jour (`arrivees`, `departs`, `en_maison`, `chambres_non_pretes`).

    Scope requis : `disponibilites:read`.
    """
    return asdict(charger_resume())
