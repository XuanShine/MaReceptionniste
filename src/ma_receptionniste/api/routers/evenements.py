"""Endpoints de gestion des événements et blocages du planning."""

from __future__ import annotations

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response
from fastapi.encoders import jsonable_encoder

from ma_receptionniste.api.dependances import ParametresPagination, exiger_scope, paginer
from ma_receptionniste.api.schemas import EvenementIn
from ma_receptionniste.api_cles import ContexteAuthApi, ScopeApi
from ma_receptionniste.evenements import (
    creer_evenement,
    lister_evenements,
    modifier_evenement,
    supprimer_evenement,
)
from ma_receptionniste.models import ImportanceEvenement

router = APIRouter(tags=["Événements"])


@router.get("/evenements")
def lister_evenements_api(
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.evenements_read))],
    pagination: Annotated[ParametresPagination, Depends()],
    date_debut: Annotated[date | None, Query()] = None,
    date_fin: Annotated[date | None, Query()] = None,
    importance: Annotated[ImportanceEvenement | None, Query()] = None,
    bloquer_reservations: Annotated[bool | None, Query()] = None,
) -> dict:
    """Liste les événements du planning avec filtrage optionnel et pagination.

    Scope requis : `evenements:read`.
    """
    evenements = lister_evenements()
    if date_debut is not None:
        evenements = [ev for ev in evenements if ev["date_fin"] >= date_debut]
    if date_fin is not None:
        evenements = [ev for ev in evenements if ev["date_debut"] <= date_fin]
    if importance is not None:
        evenements = [ev for ev in evenements if ev["importance"] == importance]
    if bloquer_reservations is not None:
        evenements = [ev for ev in evenements if ev["bloquer_reservations"] is bloquer_reservations]
    return jsonable_encoder(paginer(evenements, limit=pagination.limit, offset=pagination.offset))


@router.post("/evenements", status_code=201)
def creer_evenement_api(
    corps: EvenementIn,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.evenements_write))],
) -> dict:
    """Crée un nouvel événement (ou un blocage de chambres si `bloquer_reservations=true`).

    `date_debut` et `date_fin` sont inclusives. Scope requis : `evenements:write`.
    """
    evenement_id = creer_evenement(
        date_debut=corps.date_debut,
        date_fin=corps.date_fin,
        importance=corps.importance,
        note=corps.note,
        bloquer_reservations=corps.bloquer_reservations,
        chambres_ids=corps.chambres_ids,
        toutes_chambres=corps.toutes_chambres,
    )
    ev = next(item for item in lister_evenements() if item["id"] == evenement_id)
    return jsonable_encoder(ev)


@router.put("/evenements/{evenement_id}")
def modifier_evenement_api(
    evenement_id: int,
    corps: EvenementIn,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.evenements_write))],
) -> dict:
    """Met à jour intégralement un événement existant.

    Scope requis : `evenements:write`.
    """
    modifier_evenement(
        evenement_id,
        date_debut=corps.date_debut,
        date_fin=corps.date_fin,
        importance=corps.importance,
        note=corps.note,
        bloquer_reservations=corps.bloquer_reservations,
        chambres_ids=corps.chambres_ids,
        toutes_chambres=corps.toutes_chambres,
    )
    ev = next(item for item in lister_evenements() if item["id"] == evenement_id)
    return jsonable_encoder(ev)


@router.delete("/evenements/{evenement_id}", status_code=204)
def supprimer_evenement_api(
    evenement_id: int,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.evenements_write))],
) -> Response:
    """Supprime définitivement un événement (retourne `204 No Content`).

    Scope requis : `evenements:write`.
    """
    supprimer_evenement(evenement_id)
    return Response(status_code=204)
