"""Endpoints chambres, types de chambres, chambres virtuelles et occupations."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response

from ma_receptionniste.api.dependances import ParametresPagination, exiger_scope, paginer
from ma_receptionniste.api.erreurs import ErreurApi
from ma_receptionniste.api.schemas import (
    ChambreCreationIn,
    ChambrePatchIn,
    ChambreVirtuelleIn,
    ChambreVirtuelleMajIn,
    EtatChambreIn,
    OccupationChambreIn,
    OrdreChambresIn,
    ResultatLectureTypesWubookOut,
    TypeChambreIn,
)
from ma_receptionniste.api_cles import ContexteAuthApi, ScopeApi
from ma_receptionniste.consultations import ecran_parametres, lister_chambres
from ma_receptionniste.db import get_session
from ma_receptionniste.models import EtatChambre
from ma_receptionniste.photos_types import lire_photo
from ma_receptionniste.saisie import (
    attribuer_chambres_virtuelles,
    attribuer_occupation_chambre,
    attribuer_type_chambre,
    creer_chambre,
    creer_chambre_virtuelle,
    creer_occupation_chambre,
    creer_type_chambre,
    definir_chambre_non_vendable,
    definir_etat_chambre,
    enregistrer_chambre_virtuelle,
    enregistrer_type_chambre,
    modifier_etage_chambre,
    modifier_occupation_chambre,
    reordonner_chambres,
    supprimer_chambre_virtuelle,
    supprimer_occupation_chambre,
    supprimer_type_chambre,
)
from ma_receptionniste.tarifs import chambres_tarifs
from ma_receptionniste.types_wubook import comparer_types, lire_types_wubook

router = APIRouter(tags=["Chambres & Structure"])


def _trouver_chambre(chambre_id: int) -> dict:
    for chambre in ecran_parametres()["chambres"]:
        if chambre["id"] == chambre_id:
            return chambre
    raise ErreurApi(404, "introuvable", "Cette chambre est introuvable.")


def _liste_virtuelles() -> list[dict]:
    ecran = ecran_parametres()
    resultat = []
    for type_ in ecran["types"]:
        for virtuelle in type_["virtuelles"]:
            resultat.append(
                {
                    **virtuelle,
                    "type_chambre_id": type_["id"],
                    "type_chambre": type_["libelle"],
                }
            )
    resultat.sort(key=lambda v: (v["nom_raccourci"].casefold(), v["id"]))
    return resultat


@router.get("/chambres")
def lister_chambres_api(
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.chambres_read, anonyme_ok=True))],
    pagination: Annotated[ParametresPagination, Depends()],
    etage: Annotated[int | None, Query()] = None,
    type_chambre_id: Annotated[int | None, Query()] = None,
    etat: Annotated[EtatChambre | None, Query()] = None,
) -> dict:
    """Liste les chambres physiques avec filtres (`etage`, `type_chambre_id`, `etat`) et pagination.

    Scope requis : `chambres:read`.
    """
    chambres = ecran_parametres()["chambres"]
    if etage is not None:
        chambres = [c for c in chambres if c["etage"] == etage]
    if type_chambre_id is not None:
        chambres = [c for c in chambres if c["type_chambre_id"] == type_chambre_id]
    if etat is not None:
        chambres = [c for c in chambres if c["etat"] == etat.value]
    return paginer(chambres, limit=pagination.limit, offset=pagination.offset)


@router.put("/chambres/ordre")
def reordonner_chambres_api(
    corps: OrdreChambresIn,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.chambres_write))],
) -> list[dict]:
    """Définit l'ordre complet d'affichage des chambres physiques (tous les IDs attendus).

    Scope requis : `chambres:write`.
    """
    ordre_actuel = tuple(c["id"] for c in lister_chambres())
    reordonner_chambres(corps.ordre, ordre_actuel)
    return ecran_parametres()["chambres"]


@router.get("/chambres/{chambre_id}")
def lire_chambre_api(
    chambre_id: int,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.chambres_read, anonyme_ok=True))],
) -> dict:
    """Retourne le détail d'une chambre physique (type, occupation, chambres virtuelles, état ménage).

    Scope requis : `chambres:read`.
    """
    return _trouver_chambre(chambre_id)


@router.post("/chambres", status_code=201)
def creer_chambre_api(
    corps: ChambreCreationIn,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.chambres_write))],
) -> dict:
    """Crée une nouvelle chambre physique et ses rattachements éventuels.

    Scope requis : `chambres:write`.
    """
    chambre_id = creer_chambre(
        corps.nom,
        corps.position,
        type_chambre_id=corps.type_chambre_id,
        occupation_chambre_id=corps.occupation_chambre_id,
        etage=corps.etage,
        chambres_virtuelles_ids=corps.chambres_virtuelles_ids,
        non_vendable=corps.non_vendable,
    )
    return _trouver_chambre(chambre_id)


@router.patch("/chambres/{chambre_id}")
def modifier_chambre_api(
    chambre_id: int,
    corps: ChambrePatchIn,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.chambres_write))],
) -> dict:
    """Modifie partiellement une chambre (`etage`, type, occupation, virtuelles, `non_vendable` ou état ménage).

    Scope requis : `chambres:write`.
    """
    _trouver_chambre(chambre_id)
    champs = corps.model_fields_set
    if "etage" in champs:
        if corps.etage is None:
            raise ErreurApi(400, "catalogue_invalide", "L'étage doit être un nombre entier.")
        modifier_etage_chambre(chambre_id, corps.etage)
    if "type_chambre_id" in champs:
        attribuer_type_chambre(chambre_id, corps.type_chambre_id)
    if "occupation_chambre_id" in champs:
        attribuer_occupation_chambre(chambre_id, corps.occupation_chambre_id)
    if "chambres_virtuelles_ids" in champs:
        attribuer_chambres_virtuelles(chambre_id, corps.chambres_virtuelles_ids or [])
    if "non_vendable" in champs:
        if corps.non_vendable is None:
            raise ErreurApi(400, "catalogue_invalide", "`non_vendable` doit être vrai ou faux.")
        definir_chambre_non_vendable(chambre_id, corps.non_vendable)
    if "etat" in champs:
        if corps.etat is None:
            raise ErreurApi(400, "catalogue_invalide", "L'état de chambre ne peut pas être vide.")
        definir_etat_chambre(chambre_id, corps.etat)
    return _trouver_chambre(chambre_id)


@router.patch("/chambres/{chambre_id}/etat")
def definir_etat_chambre_api(
    chambre_id: int,
    corps: EtatChambreIn,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.chambres_write))],
) -> dict:
    """Met à jour l'état ménage d'une chambre (`pret` ou `non_pret`).

    Scope requis : `chambres:write`.
    """
    etat = definir_etat_chambre(chambre_id, corps.etat)
    if etat is None:
        raise ErreurApi(404, "introuvable", "Cette chambre est introuvable.")
    return _trouver_chambre(chambre_id)


# --- Types de chambre ---

_CHAMPS_OPTIONS_TYPE = ("capacite", "prix_maxi", "nature")
_CHAMPS_OPTIONS_VIRTUELLE = (
    "nom",
    "capacite",
    "enfants",
    "baisse_disponibilite",
    "prix_maxi",
    "channel_manager_uniquement",
)


@router.get("/types-chambre")
def lister_types_chambre_api(
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.chambres_read, anonyme_ok=True))],
) -> list[dict]:
    """Liste les types de chambres avec leurs options, leur état `a_supprimer`, leurs `photos` et leurs virtuelles.

    Scope requis : `chambres:read`.
    """
    return ecran_parametres()["types"]


@router.post("/types-chambre", status_code=201)
def creer_type_chambre_api(
    corps: TypeChambreIn,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.chambres_write))],
) -> dict:
    """Crée un type de chambre (`prix_defaut`, `prix_mini` et `prix_maxi` exprimés en euros).

    Scope requis : `chambres:write`.
    """
    type_id = creer_type_chambre(
        corps.libelle,
        nom_raccourci=corps.nom_raccourci,
        prix_defaut=corps.prix_defaut,
        prix_mini=corps.prix_mini,
        channel_manager_uniquement=corps.channel_manager_uniquement,
        description=corps.description,
        capacite=corps.capacite,
        prix_maxi=corps.prix_maxi,
        nature=corps.nature,
    )
    return next(t for t in ecran_parametres()["types"] if t["id"] == type_id)


@router.get(
    "/types-chambre/photos/{photo_uuid}",
    response_class=Response,
    responses={
        200: {
            "description": "Contenu binaire de la photo du type de chambre.",
            "content": {
                "image/jpeg": {},
                "image/png": {},
                "image/webp": {},
            },
        }
    },
)
def lire_photo_type_chambre_api(
    photo_uuid: str,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.chambres_read, anonyme_ok=True))],
) -> Response:
    """Retourne le contenu binaire d'une photo d'un type de chambre (`image/jpeg`, `image/png` ou `image/webp`).

    Scope requis : `chambres:read`.
    """
    resultat = lire_photo(photo_uuid)
    if resultat is None:
        raise ErreurApi(404, "introuvable", "Cette photo est introuvable.")
    contenu, type_mime = resultat
    return Response(
        content=contenu,
        media_type=type_mime,
        headers={
            "Cache-Control": "private, max-age=86400",
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": "inline",
        },
    )


@router.post("/types-chambre/wubook/lire", response_model=ResultatLectureTypesWubookOut)
def lire_types_wubook_api(
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.chambres_write))],
) -> ResultatLectureTypesWubookOut:
    """Relit les types et les chambres virtuelles sur le Channel Manager sans écraser les valeurs locales.

    Scope requis : `chambres:write`.
    """
    lire_types_wubook()
    with get_session() as session:
        chambres = chambres_tarifs(session)
        comparaison = comparer_types(session)
    nb_virtuelles = sum(chambre.parent_wubook_id is not None for chambre in chambres)
    return ResultatLectureTypesWubookOut(
        nb_types=len(chambres) - nb_virtuelles,
        nb_chambres_virtuelles=nb_virtuelles,
        lue_le=comparaison.lue_le,
        nb_ecarts=len(comparaison),
    )


@router.put("/types-chambre/{type_id}")
def modifier_type_chambre_api(
    type_id: int,
    corps: TypeChambreIn,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.chambres_write))],
) -> dict:
    """Met à jour un type de chambre (`prix_defaut`, `prix_mini` et `prix_maxi` en euros).

    Scope requis : `chambres:write`.
    """
    options = {champ: getattr(corps, champ) for champ in _CHAMPS_OPTIONS_TYPE if champ in corps.model_fields_set}
    enregistrer_type_chambre(
        type_id,
        corps.libelle,
        corps.nom_raccourci,
        corps.prix_defaut,
        corps.prix_mini,
        corps.channel_manager_uniquement,
        description=corps.description,
        **options,
    )
    return next(t for t in ecran_parametres()["types"] if t["id"] == type_id)


@router.delete("/types-chambre/{type_id}", status_code=204)
def supprimer_type_chambre_api(
    type_id: int,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.chambres_write))],
) -> Response:
    """Supprime un type de chambre s'il n'est plus utilisé (retourne `204 No Content`).

    Un type connu du Channel Manager est seulement marqué « à supprimer » (`a_supprimer`), puis supprimé ici et sur
    le Channel Manager à la prochaine synchronisation faite depuis l'écran.

    Scope requis : `chambres:write`.
    """
    supprimer_type_chambre(type_id)
    return Response(status_code=204)


# --- Chambres virtuelles ---


@router.get("/chambres-virtuelles")
def lister_chambres_virtuelles_api(
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.chambres_read, anonyme_ok=True))],
) -> list[dict]:
    """Liste toutes les chambres virtuelles avec leurs options et leur état `a_supprimer`.

    Scope requis : `chambres:read`.
    """
    return _liste_virtuelles()


@router.post("/chambres-virtuelles", status_code=201)
def creer_chambre_virtuelle_api(
    corps: ChambreVirtuelleIn,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.chambres_write))],
) -> dict:
    """Crée une chambre virtuelle rattachée à un type (`prix_defaut`, `prix_mini` et `prix_maxi` en euros).

    Scope requis : `chambres:write`.
    """
    virtuelle_id = creer_chambre_virtuelle(
        corps.type_chambre_id,
        corps.nom_raccourci,
        corps.prix_defaut,
        corps.prix_mini,
        description=corps.description,
        nom=corps.nom,
        capacite=corps.capacite,
        enfants=corps.enfants,
        baisse_disponibilite=corps.baisse_disponibilite,
        prix_maxi=corps.prix_maxi,
        channel_manager_uniquement=corps.channel_manager_uniquement,
    )
    return next(v for v in _liste_virtuelles() if v["id"] == virtuelle_id)


@router.put("/chambres-virtuelles/{virtuelle_id}")
def modifier_chambre_virtuelle_api(
    virtuelle_id: int,
    corps: ChambreVirtuelleMajIn,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.chambres_write))],
) -> dict:
    """Met à jour une chambre virtuelle existante.

    Scope requis : `chambres:write`.
    """
    options = {champ: getattr(corps, champ) for champ in _CHAMPS_OPTIONS_VIRTUELLE if champ in corps.model_fields_set}
    enregistrer_chambre_virtuelle(
        virtuelle_id,
        corps.nom_raccourci,
        corps.prix_defaut,
        corps.prix_mini,
        description=corps.description,
        **options,
    )
    return next(v for v in _liste_virtuelles() if v["id"] == virtuelle_id)


@router.delete("/chambres-virtuelles/{virtuelle_id}", status_code=204)
def supprimer_chambre_virtuelle_api(
    virtuelle_id: int,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.chambres_write))],
) -> Response:
    """Supprime une chambre virtuelle (retourne `204 No Content`).

    Une chambre virtuelle connue du Channel Manager est seulement marquée « à supprimer » (`a_supprimer`), puis
    supprimée ici et sur le Channel Manager à la prochaine synchronisation faite depuis l'écran.

    Scope requis : `chambres:write`.
    """
    supprimer_chambre_virtuelle(virtuelle_id)
    return Response(status_code=204)


# --- Occupations ---


@router.get("/occupations")
def lister_occupations_api(
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.chambres_read, anonyme_ok=True))],
) -> list[dict]:
    """Liste les configurations d'occupation (capacité et type de lits).

    Scope requis : `chambres:read`.
    """
    return ecran_parametres()["occupations"]


@router.post("/occupations", status_code=201)
def creer_occupation_api(
    corps: OccupationChambreIn,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.chambres_write))],
) -> dict:
    """Crée une configuration d'occupation (`nombre_personnes >= 1`, `type_lits`).

    Scope requis : `chambres:write`.
    """
    occupation_id = creer_occupation_chambre(corps.nombre_personnes, corps.type_lits)
    return next(o for o in ecran_parametres()["occupations"] if o["id"] == occupation_id)


@router.put("/occupations/{occupation_id}")
def modifier_occupation_api(
    occupation_id: int,
    corps: OccupationChambreIn,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.chambres_write))],
) -> dict:
    """Met à jour une configuration d'occupation existante.

    Scope requis : `chambres:write`.
    """
    modifier_occupation_chambre(occupation_id, corps.nombre_personnes, corps.type_lits)
    return next(o for o in ecran_parametres()["occupations"] if o["id"] == occupation_id)


@router.delete("/occupations/{occupation_id}", status_code=204)
def supprimer_occupation_api(
    occupation_id: int,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.chambres_write))],
) -> Response:
    """Supprime une configuration d'occupation (retourne `204 No Content`).

    Scope requis : `chambres:write`.
    """
    supprimer_occupation_chambre(occupation_id)
    return Response(status_code=204)
