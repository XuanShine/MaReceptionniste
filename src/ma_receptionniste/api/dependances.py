"""Dépendances d'authentification Bearer, scopes, rate-limit et pagination de l'API."""

from __future__ import annotations

import hashlib
import os
from collections.abc import AsyncIterator, Callable, Iterator, Sequence
from contextlib import ExitStack, contextmanager
from datetime import date
from time import time
from typing import Annotated

from fastapi import Depends, Query, Request
from fastapi.concurrency import contextmanager_in_threadpool
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from starlette.concurrency import run_in_threadpool

from ma_receptionniste.api.erreurs import ErreurApi
from ma_receptionniste.api_cles import ContexteAuthApi, ScopeApi, authentifier_jeton_api
from ma_receptionniste.cache_redis import (
    consommer_quota_fenetre,
    enregistrer_echec_tentatives,
    est_bloque_tentatives,
    verrou_distribue,
)
from ma_receptionniste.tenant import ActeurApi, contexte_acteur_api, contexte_hotel

_LIMITE_ECHECS_AUTH_IP = 20
_DUREE_BLOCAGE_AUTH_IP = 5 * 60

SECURITE_BEARER = HTTPBearer(
    auto_error=False,
    description="Clé API générée par l'administrateur de l'hôtel dans Paramètres → API.",
)


def _rate_limit_par_minute() -> int:
    brut = (os.environ.get("API_RATE_LIMIT_PAR_MINUTE") or "120").strip()
    try:
        return max(int(brut), 1)
    except ValueError:
        return 120


@contextmanager
def _place_api(auth: ContexteAuthApi) -> Iterator[None]:
    try:
        limite = max(1, int(os.environ.get("API_MAX_REQUETES_SIMULTANEES", "2")))
    except ValueError:
        limite = 2
    with ExitStack() as pile:
        for index in range(limite):
            cle = f"api:simultane:{auth.hotel_id}:{auth.cle_id}:{index}"
            try:
                pile.enter_context(verrou_distribue(cle, ttl_secondes=600, attente_max=0))
            except TimeoutError:
                continue
            yield
            return
        raise ErreurApi(
            429,
            "trop_de_requetes_simultanees",
            "Trop de requêtes simultanées pour cette clé API.",
            headers={"Retry-After": "1"},
        )


def _cle_auth_ip(request: Request) -> str:
    ip = (request.client.host if request.client else "") or "inconnu"
    return f"api:auth:ip:{hashlib.sha256(ip.encode('utf-8')).hexdigest()}"


async def exiger_cle_api(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(SECURITE_BEARER)],
) -> AsyncIterator[ContexteAuthApi]:
    cle_ip = _cle_auth_ip(request)
    maintenant = time()
    if est_bloque_tentatives([cle_ip], limite=_LIMITE_ECHECS_AUTH_IP, maintenant=maintenant):
        raise ErreurApi(
            429,
            "trop_de_tentatives",
            "Trop de tentatives d'authentification invalides. Réessayez plus tard.",
            headers={"Retry-After": str(_DUREE_BLOCAGE_AUTH_IP)},
        )

    if credentials is None or credentials.scheme.lower() != "bearer" or not credentials.credentials.strip():
        raise ErreurApi(
            401,
            "authentification_requise",
            "En-tête Authorization: Bearer <cle_api> requis.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    auth = await run_in_threadpool(authentifier_jeton_api, credentials.credentials)
    if auth is None:
        enregistrer_echec_tentatives([cle_ip], duree_blocage=_DUREE_BLOCAGE_AUTH_IP, maintenant=maintenant)
        raise ErreurApi(
            401,
            "cle_api_invalide",
            "Clé API invalide, suspendue, expirée ou révoquée.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    request.state.api_auth = auth

    if not auth.api_active:
        raise ErreurApi(
            403,
            "api_desactivee",
            "L'API est désactivée pour cet établissement.",
        )

    limite = _rate_limit_par_minute()
    autorise, restant, reset_epoch = consommer_quota_fenetre(
        f"api:rl:{auth.hotel_id}:{auth.cle_id}",
        limite=limite,
        fenetre_secondes=60,
        maintenant=maintenant,
    )
    request.state.api_rate_limit = (limite, restant, reset_epoch)
    if not autorise:
        delai = max(reset_epoch - int(maintenant), 1)
        raise ErreurApi(
            429,
            "limite_requetes_atteinte",
            "Limite de requêtes par minute dépassée.",
            headers={"Retry-After": str(delai)},
        )

    acteur = ActeurApi(cle_api_id=auth.cle_id, nom=auth.cle_nom, prefixe=auth.cle_prefixe)
    async with contextmanager_in_threadpool(_place_api(auth)):
        with contexte_hotel(auth.hotel_id), contexte_acteur_api(acteur):
            yield auth


def exiger_scope(scope: ScopeApi, *, anonyme_ok: bool = False) -> Callable[[ContexteAuthApi], ContexteAuthApi]:
    """Construit une dépendance FastAPI vérifiant la présence d'un scope sur la clé authentifiée.

    Une clé anonymisée n'accède qu'aux routes marquées ``anonyme_ok`` : celles qui n'exposent aucune
    donnée personnelle, ou qui masquent les noms pour elle. Toute autre route (fiches, clients,
    écritures…) lui est refusée par défaut.
    """

    def _verifier(auth: Annotated[ContexteAuthApi, Depends(exiger_cle_api)]) -> ContexteAuthApi:
        if scope.value not in auth.scopes:
            raise ErreurApi(
                403,
                "scope_insuffisant",
                f"Permission requise manquante : {scope.value}",
            )
        if auth.anonymisee and not anonyme_ok:
            raise ErreurApi(
                403,
                "cle_anonymisee",
                "Cette clé est anonymisée : cette route expose des données personnelles et lui est refusée.",
            )
        return auth

    return _verifier


class ParametresPagination:
    def __init__(
        self,
        limit: Annotated[
            int,
            Query(ge=1, le=200, description="Nombre maximal d'éléments retournés (1 à 200)."),
        ] = 50,
        offset: Annotated[
            int,
            Query(ge=0, description="Décalage de départ pour la pagination."),
        ] = 0,
    ) -> None:
        self.limit = limit
        self.offset = offset


def paginer[T](items: Sequence[T], *, limit: int, offset: int) -> dict[str, object]:
    total = len(items)
    tranche = list(items[offset : offset + limit])
    return {
        "items": tranche,
        "total": total,
        "limit": limit,
        "offset": offset,
    }


FENETRE_MAX_JOURS = 366


def verifier_periode(du: date, au: date) -> None:
    """Refuse une période inversée ou plus longue que la fenêtre maximale de l'API."""
    if au < du:
        raise ErreurApi(422, "periode_invalide", "La date `au` doit être postérieure ou égale à `du`.")
    if (au - du).days + 1 > FENETRE_MAX_JOURS:
        raise ErreurApi(422, "periode_trop_longue", f"La période ne peut pas dépasser {FENETRE_MAX_JOURS} jours.")
