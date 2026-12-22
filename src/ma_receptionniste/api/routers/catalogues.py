"""Endpoints des catalogues : produits, taxes de séjour, étiquettes et modes de paiement."""

from __future__ import annotations

from dataclasses import asdict
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response
from fastapi.encoders import jsonable_encoder

from ma_receptionniste.api.dependances import exiger_scope
from ma_receptionniste.api.erreurs import ErreurApi
from ma_receptionniste.api.schemas import (
    ActifIn,
    EtiquetteIn,
    ModePaiementCreationIn,
    ModePaiementMajIn,
    ProduitIn,
    TaxeSejourIn,
    TaxeSejourMajIn,
)
from ma_receptionniste.api_cles import ContexteAuthApi, ScopeApi
from ma_receptionniste.categories_comptables import lister_categories_comptables
from ma_receptionniste.consultations import lister_produits
from ma_receptionniste.etiquettes import (
    creer_etiquette,
    lister_etiquettes,
    modifier_etiquette,
    supprimer_etiquette,
)
from ma_receptionniste.modes_paiement import (
    definir_mode_paiement_actif,
    enregistrer_mode_paiement,
    lister_modes_paiement,
)
from ma_receptionniste.saisie import creer_produit, definir_produit_actif, modifier_produit
from ma_receptionniste.sejours import INCHANGE
from ma_receptionniste.taxes_sejour import (
    INCHANGE as INCHANGE_TAXE_SEJOUR,
)
from ma_receptionniste.taxes_sejour import (
    creer_taxe_sejour,
    definir_taxe_sejour_active,
    estimer_taxe_sejour,
    lister_taxes_sejour,
    modifier_taxe_sejour,
    supprimer_taxe_sejour,
)

router = APIRouter(tags=["Catalogues & Référentiels"])


def _produit_dict(produit) -> dict:
    return {
        "id": produit.id,
        "nom": produit.nom,
        "prix_unitaire_centimes": produit.prix_unitaire_centimes,
        "taux_tva_pour_mille": produit.taux_tva_pour_mille,
        "actif": bool(produit.actif),
        "recurrent": bool(produit.recurrent),
        "wubook_addon_id": produit.wubook_addon_id,
        "wubook_quantite_par_jour": bool(produit.wubook_quantite_par_jour),
        "categorie": produit.categorie.value if hasattr(produit.categorie, "value") else produit.categorie,
        "categorie_comptable_id": produit.categorie_comptable_id,
    }


def _mode_dict(mode) -> dict:
    return {
        "code": mode.code,
        "libelle": mode.libelle,
        "actif": bool(mode.actif),
        "ota": bool(mode.ota),
    }


# --- Produits ---


@router.get("/produits")
def lister_produits_api(
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.produits_read, anonyme_ok=True))],
    actifs_seulement: Annotated[bool, Query()] = False,
) -> list[dict]:
    """Liste les produits du catalogue (prix en centimes, TVA en pour-mille).

    Scope requis : `produits:read`.
    """
    return [_produit_dict(p) for p in lister_produits(actifs_seulement=actifs_seulement)]


@router.get("/categories-comptables")
def lister_categories_comptables_api(
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.produits_read, anonyme_ok=True))],
) -> list[dict]:
    """Liste les catégories comptables et leur taux de TVA, commun à tous leurs produits.

    Scope requis : `produits:read`.
    """
    return [asdict(categorie) for categorie in lister_categories_comptables()]


@router.post("/produits", status_code=201)
def creer_produit_api(
    corps: ProduitIn,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.produits_write))],
) -> dict:
    """Crée un produit facturable (prix unitaire positif, nul ou négatif en centimes, taux de TVA en pour-mille).

    Scope requis : `produits:write`.
    """
    produit_id = creer_produit(
        corps.nom,
        corps.prix_unitaire_centimes,
        taux_tva_pour_mille=corps.taux_tva_pour_mille,
        recurrent=corps.recurrent,
        wubook_addon_id=corps.wubook_addon_id,
        wubook_quantite_par_jour=corps.wubook_quantite_par_jour,
        categorie=corps.categorie,
        categorie_comptable_id=corps.categorie_comptable_id,
    )
    return _produit_dict(next(p for p in lister_produits() if p.id == produit_id))


@router.put("/produits/{produit_id}")
def modifier_produit_api(
    produit_id: int,
    corps: ProduitIn,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.produits_write))],
) -> dict:
    """Met à jour un produit existant du catalogue.

    Scope requis : `produits:write`.
    """
    modifier_produit(
        produit_id,
        corps.nom,
        corps.prix_unitaire_centimes,
        taux_tva_pour_mille=corps.taux_tva_pour_mille,
        recurrent=corps.recurrent,
        wubook_addon_id=corps.wubook_addon_id if "wubook_addon_id" in corps.model_fields_set else INCHANGE,
        wubook_quantite_par_jour=corps.wubook_quantite_par_jour,
        categorie=corps.categorie if "categorie" in corps.model_fields_set else INCHANGE,
        categorie_comptable_id=(
            corps.categorie_comptable_id if "categorie_comptable_id" in corps.model_fields_set else INCHANGE
        ),
    )
    return _produit_dict(next(p for p in lister_produits() if p.id == produit_id))


@router.patch("/produits/{produit_id}/actif")
def definir_produit_actif_api(
    produit_id: int,
    corps: ActifIn,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.produits_write))],
) -> dict:
    """Active ou désactive un produit sans le supprimer des factures historiques.

    Scope requis : `produits:write`.
    """
    definir_produit_actif(produit_id, corps.actif)
    return _produit_dict(next(p for p in lister_produits() if p.id == produit_id))


# --- Taxes de séjour ---


@router.get("/taxes-sejour")
def lister_taxes_sejour_api(
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.taxes_sejour_read, anonyme_ok=True))],
    actives_seulement: Annotated[bool, Query()] = False,
) -> list[dict]:
    """Liste les règles de taxes de séjour configurées pour l'établissement.

    Scope requis : `taxes_sejour:read`.
    """
    return jsonable_encoder(lister_taxes_sejour(actives_seulement=actives_seulement))


@router.get("/taxes-sejour/estimation")
def estimer_taxe_sejour_api(
    date_debut: Annotated[date, Query()],
    date_fin: Annotated[date, Query()],
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.taxes_sejour_read, anonyme_ok=True))],
    adultes: Annotated[int, Query(ge=0)] = 1,
    enfants: Annotated[int, Query(ge=0)] = 0,
) -> dict:
    """Estime la taxe de séjour (en centimes) selon les taxes par défaut actives sur `[date_debut, date_fin)`.

    Scope requis : `taxes_sejour:read`.
    """
    if date_fin <= date_debut:
        raise ErreurApi(400, "periode_invalide", "date_fin doit être strictement postérieure à date_debut.")
    return {"taxe_sejour_centimes": estimer_taxe_sejour(date_debut, date_fin, adultes, enfants)}


@router.post("/taxes-sejour", status_code=201)
def creer_taxe_sejour_api(
    corps: TaxeSejourIn,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.taxes_sejour_write))],
) -> dict:
    """Crée une règle de taxe de séjour (`date_debut_validite` et `date_fin_validite` inclusives).

    Scope requis : `taxes_sejour:write`.
    """
    taxe_id = creer_taxe_sejour(
        corps.nom,
        corps.prix_unitaire_centimes,
        mode_calcul=corps.mode_calcul,
        date_debut_validite=corps.date_debut_validite,
        date_fin_validite=corps.date_fin_validite,
        par_defaut=corps.par_defaut,
        actif=corps.actif,
        wubook_addon_id=corps.wubook_addon_id,
    )
    taxe = next(t for t in lister_taxes_sejour() if t["id"] == taxe_id)
    return jsonable_encoder(taxe)


@router.put("/taxes-sejour/{taxe_id}")
def modifier_taxe_sejour_api(
    taxe_id: int,
    corps: TaxeSejourMajIn,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.taxes_sejour_write))],
) -> dict:
    """Met à jour une règle de taxe de séjour du catalogue.

    Scope requis : `taxes_sejour:write`.
    """
    champs = corps.model_fields_set
    modifier_taxe_sejour(
        taxe_id,
        corps.nom,
        corps.prix_unitaire_centimes,
        mode_calcul=corps.mode_calcul,
        date_debut_validite=corps.date_debut_validite if "date_debut_validite" in champs else INCHANGE_TAXE_SEJOUR,
        date_fin_validite=corps.date_fin_validite if "date_fin_validite" in champs else INCHANGE_TAXE_SEJOUR,
        par_defaut=corps.par_defaut,
        wubook_addon_id=corps.wubook_addon_id if "wubook_addon_id" in champs else INCHANGE_TAXE_SEJOUR,
    )
    taxe = next(t for t in lister_taxes_sejour() if t["id"] == taxe_id)
    return jsonable_encoder(taxe)


@router.patch("/taxes-sejour/{taxe_id}/actif")
def definir_taxe_sejour_active_api(
    taxe_id: int,
    corps: ActifIn,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.taxes_sejour_write))],
) -> dict:
    """Active ou désactive une règle de taxe de séjour du catalogue.

    Scope requis : `taxes_sejour:write`.
    """
    definir_taxe_sejour_active(taxe_id, corps.actif)
    taxe = next(t for t in lister_taxes_sejour() if t["id"] == taxe_id)
    return jsonable_encoder(taxe)


@router.delete("/taxes-sejour/{taxe_id}", status_code=204)
def supprimer_taxe_sejour_api(
    taxe_id: int,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.taxes_sejour_write))],
) -> Response:
    """Supprime une règle de taxe de séjour (retourne `204 No Content`).

    Scope requis : `taxes_sejour:write`.
    """
    supprimer_taxe_sejour(taxe_id)
    return Response(status_code=204)


# --- Étiquettes ---


@router.get("/etiquettes")
def lister_etiquettes_api(
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.referentiels_read, anonyme_ok=True))],
) -> list[dict]:
    """Liste les étiquettes disponibles pour qualifier les séjours.

    Scope requis : `referentiels:read`.
    """
    return lister_etiquettes()


@router.post("/etiquettes", status_code=201)
def creer_etiquette_api(
    corps: EtiquetteIn,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.referentiels_write))],
) -> dict:
    """Crée une nouvelle étiquette de séjour (`nom`, `couleur` hexadécimale).

    Scope requis : `referentiels:write`.
    """
    etiquette_id = creer_etiquette(corps.nom, corps.couleur)
    return next(e for e in lister_etiquettes() if e["id"] == etiquette_id)


@router.put("/etiquettes/{etiquette_id}")
def modifier_etiquette_api(
    etiquette_id: int,
    corps: EtiquetteIn,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.referentiels_write))],
) -> dict:
    """Met à jour le libellé et la couleur d'une étiquette existante.

    Scope requis : `referentiels:write`.
    """
    modifier_etiquette(etiquette_id, corps.nom, corps.couleur)
    return next(e for e in lister_etiquettes() if e["id"] == etiquette_id)


@router.delete("/etiquettes/{etiquette_id}", status_code=204)
def supprimer_etiquette_api(
    etiquette_id: int,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.referentiels_write))],
) -> Response:
    """Supprime une étiquette du catalogue et ses associations aux séjours (retourne `204 No Content`).

    Scope requis : `referentiels:write`.
    """
    supprimer_etiquette(etiquette_id)
    return Response(status_code=204)


# --- Modes de paiement ---


@router.get("/modes-paiement")
def lister_modes_paiement_api(
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.referentiels_read, anonyme_ok=True))],
) -> list[dict]:
    """Liste les modes de paiement configurés (code, libellé, actif, OTA).

    Scope requis : `referentiels:read`.
    """
    return [_mode_dict(m) for m in lister_modes_paiement()]


@router.post("/modes-paiement", status_code=201)
def creer_mode_paiement_api(
    corps: ModePaiementCreationIn,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.referentiels_write))],
) -> dict:
    """Crée un mode de paiement personnalisé (génère automatiquement son `code`).

    Scope requis : `referentiels:write`.
    """
    enregistrer_mode_paiement(corps.libelle, ota=corps.ota)
    cle = " ".join(corps.libelle.split()).casefold()
    mode = next(m for m in lister_modes_paiement() if m.cle_libelle == cle)
    return _mode_dict(mode)


@router.put("/modes-paiement/{code}")
def modifier_mode_paiement_api(
    code: str,
    corps: ModePaiementMajIn,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.referentiels_write))],
) -> dict:
    """Met à jour le libellé (et optionnellement le drapeau `ota`) d'un mode de paiement.

    Scope requis : `referentiels:write`.
    """
    enregistrer_mode_paiement(corps.libelle, code=code, ota=corps.ota)
    mode = next(m for m in lister_modes_paiement() if m.code == code)
    return _mode_dict(mode)


@router.patch("/modes-paiement/{code}/actif")
def definir_mode_paiement_actif_api(
    code: str,
    corps: ActifIn,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.referentiels_write))],
) -> dict:
    """Active ou désactive un mode de paiement existant.

    Scope requis : `referentiels:write`.
    """
    definir_mode_paiement_actif(code, corps.actif)
    mode = next(m for m in lister_modes_paiement() if m.code == code)
    return _mode_dict(mode)
