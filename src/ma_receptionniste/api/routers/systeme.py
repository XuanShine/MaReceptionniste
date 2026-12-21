"""Endpoints système et paramètres de l'établissement."""

from __future__ import annotations

from dataclasses import asdict
from typing import Annotated

from fastapi import APIRouter, Depends

from ma_receptionniste.api.dependances import exiger_cle_api, exiger_scope
from ma_receptionniste.api.erreurs import ErreurApi
from ma_receptionniste.api.schemas import (
    CouleurImportanceIn,
    CouleurImportanceOut,
    HotelDetailOut,
    IdentiteFacturationSchema,
    MoiOut,
    ReglagesPlanningSchema,
)
from ma_receptionniste.api_cles import ContexteAuthApi, ScopeApi
from ma_receptionniste.db import get_session_globale
from ma_receptionniste.evenements import lister_couleurs_importance, modifier_importance
from ma_receptionniste.facturation import (
    IdentiteFacturation,
    enregistrer_identite,
    lire_identite,
    lire_taxe_sejour_hotel,
)
from ma_receptionniste.models import Hotel, ImportanceEvenement, ReglagesPlanning
from ma_receptionniste.reglages_planning import enregistrer_reglages_planning, lire_reglages_planning

router = APIRouter(tags=["Système & Hôtel"])


@router.get("/moi", response_model=MoiOut)
def lire_moi(auth: Annotated[ContexteAuthApi, Depends(exiger_cle_api)]) -> dict:
    """Retourne les informations d'identité de l'établissement et de la clé API courante.

    Authentification par clé API active requise (aucun scope spécifique).
    """
    return {
        "hotel": {
            "uuid": auth.hotel_uuid,
            "slug": auth.hotel_slug,
            "nom": auth.hotel_nom,
            "timezone": auth.hotel_timezone,
            "devise": auth.hotel_devise,
        },
        "cle": {
            "uuid": auth.cle_uuid,
            "nom": auth.cle_nom,
            "prefixe": auth.cle_prefixe,
            "scopes": sorted(auth.scopes),
            "expire_le": auth.expire_le,
            "anonymisee": auth.anonymisee,
        },
    }


@router.get("/hotel", response_model=HotelDetailOut)
def lire_hotel(auth: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.hotel_read, anonyme_ok=True))]) -> dict:
    """Retourne la fiche complète de l'établissement et la taxe de séjour par défaut.

    Scope requis : `hotel:read`.
    """
    with get_session_globale() as session:
        hotel = session.get(Hotel, auth.hotel_id)
        if hotel is None:
            raise ErreurApi(404, "introuvable", "Établissement introuvable.")
        taxe = lire_taxe_sejour_hotel()
        return {
            "uuid": hotel.uuid,
            "slug": hotel.slug,
            "nom": hotel.nom,
            "actif": bool(hotel.actif),
            "api_active": bool(hotel.api_active),
            "timezone": hotel.timezone,
            "devise": hotel.devise,
            "taxe_sejour_centimes": taxe,
        }


@router.get("/hotel/identite-facturation", response_model=IdentiteFacturationSchema)
def lire_identite_facturation(_: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.hotel_read))]) -> dict:
    """Lit l'identité juridique et de facturation de l'établissement.

    Scope requis : `hotel:read`.
    """
    return asdict(lire_identite())


@router.put("/hotel/identite-facturation", response_model=IdentiteFacturationSchema)
def maj_identite_facturation(
    corps: IdentiteFacturationSchema,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.hotel_write))],
) -> dict:
    """Met à jour l'identité juridique et de facturation utilisée sur les factures et devis.

    Scope requis : `hotel:write`.
    """
    enregistrer_identite(IdentiteFacturation(**corps.model_dump()))
    return asdict(lire_identite())


@router.get("/hotel/reglages-planning", response_model=ReglagesPlanningSchema)
def lire_reglages_planning_api(_: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.hotel_read))]) -> dict:
    """Lit les réglages d'affichage du planning de l'établissement.

    Scope requis : `hotel:read`.
    """
    return lire_reglages_planning().model_dump()


@router.put("/hotel/reglages-planning", response_model=ReglagesPlanningSchema)
def maj_reglages_planning_api(
    corps: ReglagesPlanningSchema,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.hotel_write))],
) -> dict:
    """Enregistre les réglages d'affichage du planning de l'établissement.

    Scope requis : `hotel:write`.
    """
    reglages = ReglagesPlanning.model_validate(corps.model_dump())
    enregistrer_reglages_planning(reglages)
    return lire_reglages_planning().model_dump()


@router.get("/hotel/couleurs-importance", response_model=list[CouleurImportanceOut])
def lire_couleurs_importance_api(
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.hotel_read))],
) -> list[dict]:
    """Liste les couleurs et libellés des niveaux d'importance des événements.

    Scope requis : `hotel:read`.
    """
    return lister_couleurs_importance()


@router.put("/hotel/couleurs-importance/{code}", response_model=CouleurImportanceOut)
def maj_couleur_importance_api(
    code: ImportanceEvenement,
    corps: CouleurImportanceIn,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.hotel_write))],
) -> dict:
    """Met à jour la couleur hexadécimale (et optionnellement le libellé) d'un niveau d'importance.

    Scope requis : `hotel:write`.
    """
    modifier_importance(code, corps.couleur, libelle=corps.libelle)
    toutes = lister_couleurs_importance()
    return next(item for item in toutes if item["code"] == code)
