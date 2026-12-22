"""Endpoints de lecture des tableaux de bord exploitation et pilotage."""

from __future__ import annotations

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from fastapi.encoders import jsonable_encoder

from ma_receptionniste.api.dependances import exiger_scope, verifier_periode
from ma_receptionniste.api.erreurs import ErreurApi
from ma_receptionniste.api.schemas import PeriodePilotage
from ma_receptionniste.api_cles import ContexteAuthApi, ScopeApi
from ma_receptionniste.dashboard import charger_dashboard_exploitation, charger_dashboard_pilotage
from ma_receptionniste.metriques import COUT_PETIT_DEJEUNER_CENTIMES, compter_petits_dejeuners

router = APIRouter(tags=["Dashboard"])


@router.get("/dashboard/exploitation")
def lire_dashboard_exploitation_api(
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.dashboard_read))],
    jour: Annotated[date | None, Query(description="Jour d'exploitation cible (YYYY-MM-DD).")] = None,
) -> dict:
    """Retourne les indicateurs, mouvements, alertes, état ménage, caisse et activité récente d'un jour.

    Scope requis : `dashboard:read`. Refusé aux clés anonymisées (noms des clients).
    """
    return jsonable_encoder(charger_dashboard_exploitation(jour))


@router.get("/dashboard/pilotage")
def lire_dashboard_pilotage_api(
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.dashboard_read, anonyme_ok=True))],
    periode: Annotated[PeriodePilotage, Query()] = "mois_en_cours",
    du: Annotated[date | None, Query(description="Début de période libre, inclus (avec `au`).")] = None,
    au: Annotated[date | None, Query(description="Fin de période libre, incluse (avec `du`).")] = None,
) -> dict:
    """Retourne les indicateurs de pilotage (occupation, RevPAR, ADR, canaux, types de chambres, encaissements).

    Période : une des périodes toutes faites (`periode`), ou une période libre avec `du` et `au`
    (bornes incluses, 366 jours au plus), comparée à la période de même durée qui la précède. Dans ce
    cas `periode` vaut `personnalisee` dans la réponse. Hors `annee_en_cours`, `serie` donne le détail
    jour par jour (`jour`, chambres à vendre `nuits_vendables`, `nuits_occupees`, `taux_occupation`,
    `ca_hebergement_centimes`) ; `nb_chambres` donne le nombre de chambres vendables de l'hôtel.

    Scope requis : `dashboard:read`.
    """
    if (du is None) != (au is None):
        raise ErreurApi(422, "periode_invalide", "Donnez à la fois `du` et `au` pour une période libre.")
    if du is not None and au is not None:
        verifier_periode(du, au)
        return jsonable_encoder(charger_dashboard_pilotage(du=du, au=au))
    if periode == "personnalisee":
        raise ErreurApi(422, "periode_invalide", "La période `personnalisee` exige `du` et `au`.")
    return jsonable_encoder(charger_dashboard_pilotage(periode))


@router.get("/dashboard/petits-dejeuners")
def lire_petits_dejeuners_api(
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.dashboard_read, anonyme_ok=True))],
    du: Annotated[date, Query(description="Premier jour, inclus.")],
    au: Annotated[date, Query(description="Dernier jour, inclus.")],
    cout_unitaire_centimes: Annotated[
        int, Query(ge=0, description="Coût de revient d'un petit-déjeuner, en centimes.")
    ] = COUT_PETIT_DEJEUNER_CENTIMES,
) -> dict:
    """Nombre de petits-déjeuners servis par jour sur `[du, au]` et leur coût de revient.

    Sont comptés les produits de la catégorie « Petit-déjeuner » du catalogue (ou dont le libellé
    contient « petit-déjeuner »), hors réservations annulées et no-show. Chaque jour de la période
    figure dans `par_jour`, même à zéro.

    Scope requis : `dashboard:read`.
    """
    verifier_periode(du, au)
    return jsonable_encoder(compter_petits_dejeuners(du, au, cout_unitaire_centimes=cout_unitaire_centimes))
