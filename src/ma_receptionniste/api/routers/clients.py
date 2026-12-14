"""Endpoints de gestion des clients."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from fastapi.encoders import jsonable_encoder

from ma_receptionniste.api.dependances import ParametresPagination, exiger_scope, paginer
from ma_receptionniste.api.erreurs import ErreurApi
from ma_receptionniste.api.schemas import ClientCreationIn, ClientPatchIn
from ma_receptionniste.api_cles import ContexteAuthApi, ScopeApi
from ma_receptionniste.consultations import (
    lire_client,
    lister_clients,
    lister_reservations_client,
    rechercher_clients,
)
from ma_receptionniste.saisie import FicheInvalide, creer_client, modifier_client
from ma_receptionniste.sejours import INCHANGE

router = APIRouter(tags=["Clients"])


@router.get("/clients")
def lister_clients_api(
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.clients_read))],
    pagination: Annotated[ParametresPagination, Depends()],
    q: Annotated[str | None, Query(description="Recherche par nom, téléphone ou email.")] = None,
    telephone: Annotated[str | None, Query()] = None,
    email: Annotated[str | None, Query()] = None,
) -> dict:
    """Liste ou recherche les fiches clients de l'établissement avec pagination.

    Scope requis : `clients:read`.
    """
    texte = (q or "").strip()
    tel_propre = (telephone or "").strip() or None
    email_propre = (email or "").strip() or None
    if texte:
        clients = rechercher_clients(texte, telephone=tel_propre, email=email_propre)
    elif tel_propre or email_propre:
        cible = tel_propre or email_propre or ""
        clients = rechercher_clients(cible, telephone=tel_propre, email=email_propre)
    else:
        clients = lister_clients()
    return paginer(clients, limit=pagination.limit, offset=pagination.offset)


@router.get("/clients/{client_id}")
def lire_client_api(
    client_id: int,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.clients_read))],
    inclure_reservations: Annotated[bool, Query()] = False,
) -> dict:
    """Retourne le détail d'un client et, si `inclure_reservations=true`, ses réservations.

    Scope requis : `clients:read`.
    """
    client = lire_client(client_id)
    if client is None:
        raise ErreurApi(404, "introuvable", "Ce client est introuvable.")
    if inclure_reservations:
        return jsonable_encoder({**client, "reservations": lister_reservations_client(client_id)})
    return client


@router.post("/clients", status_code=201)
def creer_client_api(
    corps: ClientCreationIn,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.clients_write))],
) -> dict:
    """Crée une nouvelle fiche client (`nom` obligatoire non vide).

    Scope requis : `clients:write`.
    """
    if not corps.nom.strip():
        raise FicheInvalide("Le nom du client est obligatoire")
    client_id = creer_client(
        corps.nom,
        email=corps.email,
        telephone=corps.telephone,
        adresse=corps.adresse,
        notes=corps.notes,
        pays=corps.pays,
    )
    client = lire_client(client_id)
    assert client is not None
    return client


@router.patch("/clients/{client_id}")
def modifier_client_api(
    client_id: int,
    corps: ClientPatchIn,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.clients_write))],
) -> dict:
    """Modifie partiellement les coordonnées ou notes d'une fiche client existante.

    Scope requis : `clients:write`.
    """
    champs = corps.model_fields_set
    modifier_client(
        client_id,
        nom=corps.nom if "nom" in champs else INCHANGE,
        email=corps.email if "email" in champs else INCHANGE,
        telephone=corps.telephone if "telephone" in champs else INCHANGE,
        adresse=corps.adresse if "adresse" in champs else INCHANGE,
        notes=corps.notes if "notes" in champs else INCHANGE,
        pays=corps.pays if "pays" in champs else INCHANGE,
    )
    client = lire_client(client_id)
    assert client is not None
    return client
