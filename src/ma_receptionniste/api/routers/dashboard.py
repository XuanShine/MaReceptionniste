"""Endpoints de lecture des tableaux de bord exploitation et pilotage."""

from __future__ import annotations

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from fastapi.encoders import jsonable_encoder

from ma_receptionniste.api.dependances import exiger_scope
from ma_receptionniste.api.schemas import PeriodePilotage
from ma_receptionniste.api_cles import ContexteAuthApi, ScopeApi
from ma_receptionniste.dashboard import charger_dashboard_exploitation, charger_dashboard_pilotage

router = APIRouter(tags=["Dashboard"])


@router.get("/dashboard/exploitation")
def lire_dashboard_exploitation_api(
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.dashboard_read))],
    jour: Annotated[date | None, Query(description="Jour d'exploitation cible (YYYY-MM-DD).")] = None,
) -> dict:
    """Retourne les indicateurs, mouvements, alertes, état ménage, caisse et activité récente d'un jour.

    Scope requis : `dashboard:read`.
    """
    return jsonable_encoder(charger_dashboard_exploitation(jour))


@router.get("/dashboard/pilotage")
def lire_dashboard_pilotage_api(
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.dashboard_read))],
    periode: Annotated[PeriodePilotage, Query()] = "mois_en_cours",
) -> dict:
    """Retourne les indicateurs de pilotage (occupation, RevPAR, ADR, canaux, types de chambres, encaissements).

    Scope requis : `dashboard:read`.
    """
    return jsonable_encoder(charger_dashboard_pilotage(periode))
