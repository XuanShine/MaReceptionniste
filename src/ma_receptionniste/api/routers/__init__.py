"""Routeurs de l'API REST v1."""

from __future__ import annotations

from fastapi import APIRouter

from ma_receptionniste.api.routers.catalogues import router as catalogues_router
from ma_receptionniste.api.routers.chambres import router as chambres_router
from ma_receptionniste.api.routers.clients import router as clients_router
from ma_receptionniste.api.routers.dashboard import router as dashboard_router
from ma_receptionniste.api.routers.disponibilites import router as disponibilites_router
from ma_receptionniste.api.routers.evenements import router as evenements_router
from ma_receptionniste.api.routers.facturation import router as facturation_router
from ma_receptionniste.api.routers.paiements import router as paiements_router
from ma_receptionniste.api.routers.reglements import router as reglements_router
from ma_receptionniste.api.routers.reservations import router as reservations_router
from ma_receptionniste.api.routers.reservations_internet import router as reservations_internet_router
from ma_receptionniste.api.routers.systeme import router as systeme_router
from ma_receptionniste.api.routers.tarifs import router as tarifs_router


def tous_les_routeurs() -> tuple[APIRouter, ...]:
    return (
        systeme_router,
        chambres_router,
        disponibilites_router,
        tarifs_router,
        clients_router,
        evenements_router,
        catalogues_router,
        dashboard_router,
        reservations_router,
        reservations_internet_router,
        reglements_router,
        paiements_router,
        facturation_router,
    )
