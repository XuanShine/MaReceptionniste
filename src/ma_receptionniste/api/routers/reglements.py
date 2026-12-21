"""Endpoints de gestion des règlements rattachés aux réservations."""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response
from fastapi.encoders import jsonable_encoder

from ma_receptionniste.api.dependances import ParametresPagination, exiger_scope, paginer, verifier_periode
from ma_receptionniste.api.erreurs import ErreurApi
from ma_receptionniste.api.schemas import ReglementCreationIn, ReglementPatchIn
from ma_receptionniste.api_cles import ContexteAuthApi, ScopeApi
from ma_receptionniste.consultations import fiche_sejour, id_reservation_par_uuid
from ma_receptionniste.db import get_session
from ma_receptionniste.metriques import lister_encaissements
from ma_receptionniste.models import Reglement
from ma_receptionniste.saisie import ajouter_reglement, modifier_reglement, supprimer_reglement

router = APIRouter(tags=["Règlements"])


def _exiger_reservation_id(reservation_uuid: str) -> int:
    res_id = id_reservation_par_uuid(reservation_uuid)
    if res_id is None:
        raise ErreurApi(404, "introuvable", "Réservation introuvable.")
    return res_id


def _lire_instant_reglement_verifie(reservation_id: int, reglement_id: int) -> datetime:
    with get_session() as session:
        reglement = session.get(Reglement, reglement_id)
        if reglement is None or reglement.reservation_id != reservation_id:
            raise ErreurApi(404, "introuvable", "Ce règlement est introuvable pour cette réservation.")
        return reglement.date


@router.get("/encaissements")
def lister_encaissements_api(
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.reglements_read, anonyme_ok=True))],
    pagination: Annotated[ParametresPagination, Depends()],
    du: Annotated[date, Query(description="Premier jour d'encaissement, inclus (heure de l'hôtel).")],
    au: Annotated[date, Query(description="Dernier jour d'encaissement, inclus (heure de l'hôtel).")],
    mode: Annotated[str | None, Query(description="Code d'un mode de paiement (voir `/modes-paiement`).")] = None,
) -> dict:
    """Liste tous les encaissements d'une période, toutes réservations confondues, du plus ancien au plus récent.

    Chaque élément donne `date` (horodatée), `jour` (jour de l'hôtel), `montant_centimes` (négatif pour un
    remboursement), `mode` et `mode_libelle` (Stripe, TPE, Stancer, OTA… tels que configurés), `ota`, et la
    réservation (`reservation_uuid`, `rcode`, `partenaire`), sans nom de client. `total_centimes`, `nb` et
    `par_mode` portent sur toute la période, pas seulement sur la page. Période : 366 jours au plus.

    Scope requis : `reglements:read`.
    """
    verifier_periode(du, au)
    releve = lister_encaissements(du, au, mode=mode)
    page = paginer(releve.pop("items"), limit=pagination.limit, offset=pagination.offset)
    return jsonable_encoder({**page, **releve})


@router.get("/reservations/{reservation_uuid}/reglements")
def lister_reglements_api(
    reservation_uuid: str,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.reglements_read))],
) -> list[dict]:
    """Liste tous les règlements enregistrés sur une réservation.

    Scope requis : `reglements:read`.
    """
    res_id = _exiger_reservation_id(reservation_uuid)
    fiche = fiche_sejour(res_id)
    assert fiche is not None
    return jsonable_encoder(fiche["reglements"])


@router.post("/reservations/{reservation_uuid}/reglements", status_code=201)
def ajouter_reglement_api(
    reservation_uuid: str,
    corps: ReglementCreationIn,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.reglements_write))],
) -> dict:
    """Enregistre un règlement (montant positif ou négatif en centimes) sur la réservation.

    Scope requis : `reglements:write`.
    """
    res_id = _exiger_reservation_id(reservation_uuid)
    reglement_id = ajouter_reglement(res_id, corps.mode, corps.montant_centimes, user_id=None)
    fiche = fiche_sejour(res_id)
    assert fiche is not None
    return jsonable_encoder(next(r for r in fiche["reglements"] if r["id"] == reglement_id))


@router.patch("/reservations/{reservation_uuid}/reglements/{reglement_id}")
def modifier_reglement_api(
    reservation_uuid: str,
    reglement_id: int,
    corps: ReglementPatchIn,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.reglements_write))],
) -> dict:
    """Modifie le mode, le montant (en centimes) ou la date d'un règlement non facturé.

    Scope requis : `reglements:write`.
    """
    res_id = _exiger_reservation_id(reservation_uuid)
    _lire_instant_reglement_verifie(res_id, reglement_id)
    modifier_reglement(reglement_id, corps.mode, corps.montant_centimes, corps.jour, user_id=None)
    fiche = fiche_sejour(res_id)
    assert fiche is not None
    return jsonable_encoder(next(r for r in fiche["reglements"] if r["id"] == reglement_id))


@router.delete("/reservations/{reservation_uuid}/reglements/{reglement_id}", status_code=204)
def supprimer_reglement_api(
    reservation_uuid: str,
    reglement_id: int,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.reglements_write))],
) -> Response:
    """Supprime un règlement non facturé (retourne `204 No Content`).

    Scope requis : `reglements:write`.
    """
    res_id = _exiger_reservation_id(reservation_uuid)
    date_reglement = _lire_instant_reglement_verifie(res_id, reglement_id)
    supprimer_reglement(res_id, reglement_id, date_reglement, user_id=None)
    return Response(status_code=204)
