"""Sous-application FastAPI de l'API REST v1, montée sous /api/v1."""

from __future__ import annotations

import logging
from contextlib import suppress
from time import perf_counter

from fastapi import FastAPI, Request
from nicegui import app
from starlette.concurrency import run_in_threadpool

from ma_receptionniste.api.erreurs import enregistrer_gestionnaires_erreurs
from ma_receptionniste.api.routers import tous_les_routeurs
from ma_receptionniste.api.schemas import ErreurApiOut
from ma_receptionniste.api_cles import enregistrer_appel_journal_api

_LOGGER = logging.getLogger(__name__)
_CHEMINS_DOCS = ("/api/v1/docs", "/api/v1/redoc", "/api/v1/openapi.json")

TAGS_OPENAPI: list[dict[str, str]] = [
    {
        "name": "Système & Hôtel",
        "description": (
            "Identité de la clé courante (`/moi`), fiche établissement, identité juridique de facturation, "
            "réglages du planning et couleurs des événements."
        ),
    },
    {
        "name": "Chambres & Structure",
        "description": (
            "Chambres physiques, état ménage (`pret` / `non_pret`), ordre d'affichage, "
            "types de chambres, chambres virtuelles et occupations."
        ),
    },
    {
        "name": "Disponibilités & Planning",
        "description": "Matrice de disponibilités par chambre et par type, vue planning et résumé du jour.",
    },
    {
        "name": "Tarifs",
        "description": (
            "Chambres tarifaires, plans tarifaires, lecture et écriture des prix (cellule par cellule ou par plage) "
            "avec synchronisation asynchrone vers le Channel Manager."
        ),
    },
    {
        "name": "Clients",
        "description": "Consultation, recherche, création et modification partielle des fiches clients.",
    },
    {
        "name": "Événements",
        "description": "Événements du planning et blocages temporaires de chambres à la vente.",
    },
    {
        "name": "Catalogues & Référentiels",
        "description": "Catalogue produits, taxes de séjour et estimation, étiquettes et modes de paiement.",
    },
    {
        "name": "Dashboard",
        "description": "Indicateurs d'exploitation du jour (mouvements, caisse, activité) et pilotage.",
    },
    {
        "name": "Réservations, Séjours & Consommations",
        "description": (
            "Cycle complet des réservations : création atomique, séjours, check-in, délogement, notes, "
            "étiquettes, taxes de séjour par séjour et consommations."
        ),
    },
    {
        "name": "Réservations Internet (Channel Manager)",
        "description": (
            "Lecture de la file d'attente Channel Manager (liste paginée, détail par `rcode`, consolidation par date "
            "dédoublonnée avec la BDD PMS), sans appel réseau sortant ni exposition de données bancaires/VCC."
        ),
    },
    {
        "name": "Règlements",
        "description": (
            "Relevé des encaissements d'une période (`/encaissements`), encaissements, modifications et "
            "suppressions des règlements rattachés aux réservations."
        ),
    },
    {
        "name": "Paiements en ligne",
        "description": (
            "Prestataires actifs (sans secret), liens de paiement, cautions (capture/libération), "
            "envois par e-mail, QR codes SVG et propositions de remboursement soumises à validation admin."
        ),
    },
    {
        "name": "Facturation & Devis",
        "description": (
            "Éléments facturables, aperçus, émission idempotente de factures et d'avoirs, "
            "devis archivés et génération PDF."
        ),
    },
]

_DESCRIPTION_OPENAPI = """\
API REST multi-tenant de **Ma Réceptionniste** montée sous `/api/v1`.

### Paramétrage & sécurité
- **Activation par établissement** : désactivée par défaut ; activée/désactivée par
  l'administrateur dans **Paramètres → API** (`/parametres/api`).
- **Authentification** : en-tête `Authorization: Bearer mr_<hotel_uuid_32hex>_<id_public_8hex>_<secret>`.
- **Permissions granulaires** : 26 scopes en lecture/écriture par domaine vérifiés sur chaque route.
- **Isolation multi-tenant** : chaque clé est liée à un unique hôtel sous PostgreSQL Row-Level Security (RLS).
- **Clés anonymisées** : une clé marquée « anonymisée » (bots marketing) ne voit aucun nom de client.
  Elle n'accède qu'aux routes sans données personnelles (liste des réservations avec `client` à `null`,
  `/encaissements`, `/dashboard/pilotage`, `/dashboard/petits-dejeuners`, catalogues et structure) ;
  les autres lui répondent `403` avec le code `cle_anonymisee`.

### Conventions & comportements transverses
- **Limitation de débit** : par défaut `120` requêtes/minute/clé (`API_RATE_LIMIT_PAR_MINUTE`) avec
  en-têtes `X-RateLimit-Limit`, `X-RateLimit-Remaining`, `X-RateLimit-Reset` (et `Retry-After` en `429`).
  Après 20 échecs d'authentification sur une même IP, l'IP est temporairement bloquée (5 minutes).
- **Pagination** : les listes paginées acceptent `limit` (1 à 200, défaut `50`) et `offset` (défaut `0`)
  et retournent `{"items": [...], "total": int, "limit": int, "offset": int}`.
- **Montants & taux** : montants opérationnels en **centimes entiers** (sauf `prix_defaut` et `prix_mini`
  des types de chambres/virtuelles en euros), taux de TVA en **pour-mille** (`100` = 10 %, `200` = 20 %).
- **Dates & intervalles** : format ISO 8601 (`YYYY-MM-DD`). Les séjours, disponibilités et le planning
  utilisent `[date_debut, date_fin)` (`date_fin` exclue ; fenêtre max `366` jours). Les événements et la
  validité des taxes de séjour utilisent des bornes inclusives.
- **Idempotence** : `POST /reservations/{reservation_uuid}/factures` et `POST /factures/{facture_uuid}/avoir`
  exigent un UUID v4 dans `Idempotency-Key` (ou dans `cle_idempotence`).
- **Erreurs** : format JSON uniforme `{"detail": "...", "code": "..."}` (`+ "erreurs"` en `422`).
"""


def creer_app_api() -> FastAPI:
    """Construit l'application FastAPI autonome pour /api/v1."""
    api_app = FastAPI(
        title="Ma Réceptionniste — API",
        version="1.0.0",
        description=_DESCRIPTION_OPENAPI,
        openapi_tags=TAGS_OPENAPI,
        responses={
            401: {
                "model": ErreurApiOut,
                "description": "Clé API absente, invalide, suspendue, expirée ou révoquée.",
            },
            403: {
                "model": ErreurApiOut,
                "description": "API désactivée pour l'établissement ou scope insuffisant.",
            },
            429: {
                "model": ErreurApiOut,
                "description": "Limite de requêtes par minute dépassée ou IP temporairement bloquée.",
            },
        },
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_url="/openapi.json",
    )

    enregistrer_gestionnaires_erreurs(api_app)

    @api_app.middleware("http")
    async def _journaliser_requete_api(request: Request, call_next):
        debut = perf_counter()
        reponse = await call_next(request)
        duree_ms = int((perf_counter() - debut) * 1000)

        rate_limit = getattr(request.state, "api_rate_limit", None)
        if rate_limit is not None:
            limite, restant, reset_epoch = rate_limit
            reponse.headers["X-RateLimit-Limit"] = str(limite)
            reponse.headers["X-RateLimit-Remaining"] = str(restant)
            reponse.headers["X-RateLimit-Reset"] = str(reset_epoch)

        chemin = request.url.path
        if not chemin.startswith(_CHEMINS_DOCS):
            reponse.headers.setdefault("Cache-Control", "no-store")

        auth = getattr(request.state, "api_auth", None)
        if auth is not None:
            ip_client = request.client.host if request.client else None
            code_erreur = getattr(request.state, "api_error_code", None)
            with suppress(Exception):
                await run_in_threadpool(
                    enregistrer_appel_journal_api,
                    auth.hotel_id,
                    auth.cle_id,
                    auth.cle_nom,
                    auth.cle_prefixe,
                    methode=request.method,
                    chemin=chemin,
                    statut_http=reponse.status_code,
                    duree_ms=duree_ms,
                    ip_client=ip_client,
                    code_erreur=code_erreur,
                )
        return reponse

    for routeur in tous_les_routeurs():
        api_app.include_router(routeur)

    return api_app


def enregistrer_routes_api() -> None:
    """Monte l'API v1 sur /api/v1 de manière idempotente (notamment après reset NiceGUI)."""
    chemins = {getattr(route, "path", None) for route in app.routes}
    if "/api/v1" not in chemins:
        app.mount("/api/v1", creer_app_api())
