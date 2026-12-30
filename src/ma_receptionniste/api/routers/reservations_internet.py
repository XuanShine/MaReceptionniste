"""Endpoints de lecture de la file d'attente WuBook (Réservations Internet)."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from ma_receptionniste.api.dependances import ParametresPagination, exiger_scope, paginer
from ma_receptionniste.api.erreurs import ErreurApi
from ma_receptionniste.api.schemas import (
    ConsolidationWubookOut,
    FiltreStatutFileInternet,
    PageReservationsInternetOut,
    ReservationInternetDetailOut,
)
from ma_receptionniste.api_cles import ContexteAuthApi, ScopeApi
from ma_receptionniste.facturation import aujourd_hui_hotel
from ma_receptionniste.reservations_internet import (
    StatutFileReservationInternet,
    StatutReservationInternet,
    consolider_file_reservations_internet,
    lire_dossier_reservation_internet,
    lister_file_reservations_internet,
)

router = APIRouter(tags=["Réservations Internet (Channel Manager)"])

_MAX_JOURS_FENETRE = 366


def _valider_fenetre(date_debut: date, date_fin: date) -> None:
    if date_fin <= date_debut:
        raise ErreurApi(400, "periode_invalide", "date_fin doit être strictement postérieure à date_debut.")
    if (date_fin - date_debut).days > _MAX_JOURS_FENETRE:
        raise ErreurApi(400, "periode_trop_longue", f"La fenêtre ne peut pas dépasser {_MAX_JOURS_FENETRE} jours.")


@router.get("/reservations-internet", response_model=PageReservationsInternetOut)
def lister_reservations_internet_api(
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.reservations_read))],
    pagination: Annotated[ParametresPagination, Depends()],
    rcode: Annotated[
        int | None,
        Query(description="Filtre exact sur le code réservation Channel Manager (`rcode`)."),
    ] = None,
    categorie: Annotated[
        StatutReservationInternet | None,
        Query(description="Catégorie Channel Manager : `nouvelle`, `modification` ou `annulation`."),
    ] = None,
    statut_file: Annotated[
        FiltreStatutFileInternet,
        Query(description="Statut en file : `en_attente`, `ignoree`, `traitee` ou `tous`."),
    ] = FiltreStatutFileInternet.en_attente,
    partenaire: Annotated[
        str | None,
        Query(description="Filtre exact insensible à la casse sur le partenaire/canal."),
    ] = None,
    date_debut: Annotated[
        date | None,
        Query(description="Début de fenêtre de séjour inclusive (`[date_debut, date_fin)`)."),
    ] = None,
    date_fin: Annotated[
        date | None,
        Query(description="Fin de fenêtre de séjour exclusive (`[date_debut, date_fin)`)."),
    ] = None,
    deja_integree: Annotated[
        bool | None,
        Query(description="Filtre selon la présence du `rcode` dans la base PMS."),
    ] = None,
    inclure_passees: Annotated[
        bool,
        Query(description="Inclut les arrivées antérieures à la veille de l'hôtel."),
    ] = False,
) -> dict:
    """Liste paginée des dossiers de la file d'attente Channel Manager (Réservations Internet).

    Lecture strictement locale (aucun appel réseau sortant vers le Channel Manager) et sans donnée bancaire/VCC.
    Scope requis : `reservations:read`.
    """
    if date_debut is not None and date_fin is not None and date_fin <= date_debut:
        raise ErreurApi(400, "periode_invalide", "date_fin doit être strictement postérieure à date_debut.")
    filtre_statut = (
        None if statut_file is FiltreStatutFileInternet.tous else StatutFileReservationInternet(statut_file.value)
    )
    items, telecharge_le = lister_file_reservations_internet(
        rcode=rcode,
        categorie=categorie,
        statut_file=filtre_statut,
        partenaire=partenaire,
        date_debut=date_debut,
        date_fin=date_fin,
        deja_integree=deja_integree,
        inclure_passees=inclure_passees,
    )
    return {
        **paginer(items, limit=pagination.limit, offset=pagination.offset),
        "telecharge_le": telecharge_le,
        "cache_present": telecharge_le is not None,
    }


@router.get("/reservations-internet/consolidation", response_model=ConsolidationWubookOut)
def consolider_reservations_internet_api(
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.reservations_read))],
    date_debut: Annotated[
        date | None,
        Query(description="Premier jour inclus de la fenêtre (`YYYY-MM-DD`, défaut : aujourd'hui hôtel)."),
    ] = None,
    date_fin: Annotated[
        date | None,
        Query(description="Dernier jour exclu de la fenêtre (`YYYY-MM-DD`, défaut : `date_debut + 30 jours`)."),
    ] = None,
    jours_avec_activite_seulement: Annotated[
        bool,
        Query(description="Ne retourne dans `par_date` que les nuits comportant au moins un dossier actif."),
    ] = False,
) -> dict:
    """Consolide la file d'attente Channel Manager active par date avec dédoublonnage par `rcode` contre la BDD PMS.

    Fenêtre maximale : 366 jours (`[date_debut, date_fin)`). Scope requis : `reservations:read`.
    """
    debut = date_debut or aujourd_hui_hotel()
    fin = date_fin or (debut + timedelta(days=30))
    _valider_fenetre(debut, fin)
    return consolider_file_reservations_internet(
        debut,
        fin,
        jours_avec_activite_seulement=jours_avec_activite_seulement,
    )


@router.get("/reservations-internet/{rcode}", response_model=ReservationInternetDetailOut)
def lire_reservation_internet_api(
    rcode: int,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.reservations_read))],
) -> dict:
    """Retourne le détail complet d'un dossier Channel Manager de la file d'attente par son `rcode`.

    Aucune donnée de carte bancaire, VCC ou token Channel Manager n'est exposée. Scope requis : `reservations:read`.
    """
    dossier = lire_dossier_reservation_internet(rcode)
    if dossier is None:
        raise ErreurApi(404, "introuvable", "Dossier Channel Manager introuvable dans la file d'attente.")
    return dossier
