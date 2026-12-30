"""Endpoints de lecture et d'écriture des tarifs avec synchronisation asynchrone WuBook."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlmodel import select

from ma_receptionniste.api.dependances import exiger_scope, verifier_periode
from ma_receptionniste.api.erreurs import ErreurApi
from ma_receptionniste.api.schemas import (
    CelluleTarifOut,
    ChambreTarifOut,
    ColonneTarifOut,
    EtatSyncTarifsOut,
    GrilleTarifsOut,
    JourTarifsOut,
    MajPrixCellulesIn,
    MajPrixPlageIn,
    PlansTarifairesOut,
    PlanTarifaireOut,
    ResultatEnvoiAutoTarifsOut,
    ResultatLectureTarifsWubookOut,
    ResultatMajPrixOut,
)
from ma_receptionniste.api_cles import ContexteAuthApi, ScopeApi
from ma_receptionniste.db import get_session
from ma_receptionniste.models import Hotel, TypePlanTarifaire
from ma_receptionniste.tarifs import (
    CelluleModification,
    PlanAffiche,
    StatutPlan,
    TarifInvalide,
    chambres_tarifs,
    charger_grille,
    lister_plans,
    modifier_prix_cellules,
    modifier_prix_plage,
    periode_tarifs,
)
from ma_receptionniste.tarifs_wubook import (
    ResultatPlanificationTarifs,
    comparer,
    etat_sync_tarifs,
    lire_wubook,
    signaler_modification_tarifs,
)
from ma_receptionniste.tenant import exiger_hotel_id

router = APIRouter(tags=["Tarifs"])


def _plan_vers_out(plan: PlanAffiche) -> PlanTarifaireOut:
    return PlanTarifaireOut(
        id=plan.id,
        wubook_id=plan.wubook_id,
        nom=plan.nom,
        type_plan=plan.type_plan,
        modifiable=plan.type_plan == TypePlanTarifaire.journalier and plan.statut != StatutPlan.a_supprimer,
        parent_id=plan.parent_id,
        parent_nom=plan.parent_nom,
        variation_valeur=plan.variation.valeur if plan.variation is not None else None,
        variation_pourcent=plan.variation.pourcent if plan.variation is not None else False,
        variation_libelle=str(plan.variation) if plan.variation is not None else None,
        statut=plan.statut,
    )


def _resultat_maj(plan_id: int, nb_prix_modifies: int, planif: ResultatPlanificationTarifs) -> ResultatMajPrixOut:
    return ResultatMajPrixOut(
        plan_id=plan_id,
        nb_prix_modifies=nb_prix_modifies,
        nb_cellules_planifiees=planif.nb_cellules_planifiees,
        wubook_envoye=False,
        wubook_planifie=planif.planifie,
        wubook_statut=planif.statut,
        prochain_envoi_le=planif.prochain_envoi_le,
    )


@router.get("/tarifs/chambres", response_model=list[ChambreTarifOut])
def lister_chambres_tarifs_api(
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.tarifs_read, anonyme_ok=True))],
) -> list[ChambreTarifOut]:
    """Liste les chambres réelles et virtuelles utilisées dans la grille des tarifs.

    Lecture strictement locale (aucun appel réseau vers le Channel Manager). Scope requis : `tarifs:read`.
    """
    with get_session() as session:
        chambres = chambres_tarifs(session)
    return [
        ChambreTarifOut(
            id=chambre.id,
            wubook_id=chambre.wubook_id,
            nom=chambre.nom,
            parent_wubook_id=chambre.parent_wubook_id,
            est_virtuelle=chambre.parent_wubook_id is not None,
            ancrage_wubook_id=chambre.ancrage_wubook_id,
            modifiable=chambre.ancrage_wubook_id is None,
            prix_mini_centimes=chambre.prix_mini_centimes,
            prix_maxi_centimes=chambre.prix_maxi_centimes,
            position=chambre.position,
        )
        for chambre in chambres
    ]


@router.get("/tarifs/plans", response_model=PlansTarifairesOut)
def lister_plans_tarifaires_api(
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.tarifs_read, anonyme_ok=True))],
) -> PlansTarifairesOut:
    """Liste les plans tarifaires, la période gérée et la date de dernière lecture Channel Manager.

    Lecture strictement locale (aucun appel réseau vers le Channel Manager). Scope requis : `tarifs:read`.
    """
    with get_session() as session:
        plans = lister_plans(session)
        periode_debut, periode_fin = periode_tarifs(session)
        lue_le = session.exec(select(Hotel.wubook_tarifs_lus_le).where(Hotel.id == exiger_hotel_id())).one()
    return PlansTarifairesOut(
        periode_debut=periode_debut,
        periode_fin=periode_fin,
        wubook_tarifs_lus_le=lue_le,
        plans=[_plan_vers_out(plan) for plan in plans],
    )


@router.get("/tarifs/plans/{plan_id}/prix", response_model=GrilleTarifsOut)
def lire_grille_tarifs_api(
    plan_id: int,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.tarifs_read, anonyme_ok=True))],
    du: Annotated[date | None, Query(description="Premier jour inclus (défaut : début de période gérée).")] = None,
    au: Annotated[
        date | None,
        Query(description="Dernier jour inclus (défaut : `du + 30 jours`, borné à l'horizon)."),
    ] = None,
    chambre_ids: Annotated[
        list[int] | None,
        Query(description="Filtre optionnel sur les identifiants locaux de chambres tarifaires."),
    ] = None,
) -> GrilleTarifsOut:
    """Retourne les prix par jour et par chambre d'un plan tarifaire journalier ou virtuel.

    Période maximale : 366 jours inclusifs. Les plans virtuels retournent les prix calculés depuis leur plan
    parent. Scope requis : `tarifs:read`.
    """
    with get_session() as session:
        plans = lister_plans(session)
        periode_debut, periode_fin = periode_tarifs(session)
        lue_le = session.exec(select(Hotel.wubook_tarifs_lus_le).where(Hotel.id == exiger_hotel_id())).one()
    plan = next((p for p in plans if p.id == plan_id), None)
    if plan is None:
        raise TarifInvalide("Ce plan tarifaire n'existe plus")
    if plan.type_plan == TypePlanTarifaire.intensif:
        raise TarifInvalide("Les prix d'un ancien plan intensif ne peuvent pas être lus jour par jour")

    debut = du or periode_debut
    fin = au or min(debut + timedelta(days=30), periode_fin)
    verifier_periode(debut, fin)

    grille = charger_grille(plan_id, debut, fin)
    wubook_par_chambre = {col.chambre_id: col.wubook_id for col in grille.colonnes}
    if chambre_ids is not None:
        inconnues = [cid for cid in chambre_ids if cid not in wubook_par_chambre]
        if inconnues:
            raise ErreurApi(404, "introuvable", f"Chambre tarifaire introuvable : {inconnues[0]}.")
        filtre_chambres = set(chambre_ids)
        colonnes = [col for col in grille.colonnes if col.chambre_id in filtre_chambres]
    else:
        filtre_chambres = set(wubook_par_chambre)
        colonnes = grille.colonnes

    return GrilleTarifsOut(
        plan=_plan_vers_out(plan),
        du=debut,
        au=fin,
        periode_debut=periode_debut,
        periode_fin=periode_fin,
        wubook_tarifs_lus_le=lue_le,
        chambres=[
            ColonneTarifOut(
                chambre_id=col.chambre_id,
                wubook_id=col.wubook_id,
                nom=col.nom,
                chambre_reelle=col.chambre_reelle,
                suit=col.suit,
                variation_valeur=col.variation.valeur if col.variation is not None else None,
                variation_pourcent=col.variation.pourcent if col.variation is not None else False,
                ancree=col.ancree,
                modifiable=not col.ancree,
            )
            for col in colonnes
        ],
        jours=[
            JourTarifsOut(
                jour=jour,
                prix=[
                    CelluleTarifOut(
                        chambre_id=chambre_id,
                        wubook_id=wubook_par_chambre[chambre_id],
                        prix_centimes=cellule.prix,
                        prix_wubook_centimes=cellule.prix_wubook,
                        ecart_centimes=cellule.ecart,
                        origine_ecart=cellule.origine,
                        exception=cellule.exception,
                        estimation=cellule.estimation,
                        hors_limites=cellule.hors_limites,
                    )
                    for col in colonnes
                    if (chambre_id := col.chambre_id) in filtre_chambres and chambre_id in cellules
                    for cellule in (cellules[chambre_id],)
                ],
            )
            for jour, cellules in grille.lignes
        ],
    )


@router.put("/tarifs/plans/{plan_id}/prix", response_model=ResultatMajPrixOut)
def maj_prix_cellules_api(
    plan_id: int,
    corps: MajPrixCellulesIn,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.tarifs_write))],
) -> ResultatMajPrixOut:
    """Met à jour des prix cellule par cellule et planifie l'envoi asynchrone vers le Channel Manager.

    Les chambres dérivées par variation locale sont recalculées et planifiées automatiquement. Hors production
    (`APP_ENV != prod`), les prix sont enregistrés en base locale sans envoi vers le Channel Manager.
    Scope requis : `tarifs:write`.
    """
    resultat = modifier_prix_cellules(
        plan_id,
        [
            CelluleModification(
                chambre_id=mod.chambre_id,
                jour=mod.jour,
                prix_centimes=mod.prix_centimes,
                saisie=mod.saisie,
            )
            for mod in corps.modifications
        ],
        arrondir=corps.arrondir,
    )
    planif = signaler_modification_tarifs(plan_id, resultat.cellules_a_synchroniser)
    return _resultat_maj(plan_id, resultat.nb_prix_modifies, planif)


@router.patch("/tarifs/plans/{plan_id}/prix/plage", response_model=ResultatMajPrixOut)
def maj_prix_plage_api(
    plan_id: int,
    corps: MajPrixPlageIn,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.tarifs_write))],
) -> ResultatMajPrixOut:
    """Applique un prix ou une variation sur une plage de dates et des chambres tarifaires.

    Les changements sont enregistrés en base locale puis planifiés dans la file asynchrone Channel Manager
    (en production). Scope requis : `tarifs:write`.
    """
    resultat = modifier_prix_plage(
        plan_id,
        corps.chambre_ids,
        corps.du,
        corps.au,
        saisie=corps.saisie,
        prix_centimes=corps.prix_centimes,
        jours_semaine=corps.jours_semaine if corps.jours_semaine is not None else range(7),
        arrondir=corps.arrondir,
    )
    planif = signaler_modification_tarifs(plan_id, resultat.cellules_a_synchroniser)
    return _resultat_maj(plan_id, resultat.nb_prix_modifies, planif)


@router.get("/tarifs/sync-wubook", response_model=EtatSyncTarifsOut)
def lire_etat_sync_tarifs_api(
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.tarifs_read, anonyme_ok=True))],
) -> EtatSyncTarifsOut:
    """Retourne l'état de la file asynchrone et les compteurs d'écarts tarifs avec le Channel Manager.

    Lecture strictement locale (aucun appel réseau vers le Channel Manager). Scope requis : `tarifs:read`.
    """
    etat = etat_sync_tarifs()
    comparaison = comparer()
    dernier = (
        ResultatEnvoiAutoTarifsOut(
            nb_plans=etat.dernier_resultat.nb_plans,
            nb_prix=etat.dernier_resultat.nb_prix,
            nb_non_retenus=etat.dernier_resultat.nb_non_retenus,
            envoye_le=etat.dernier_resultat.envoye_le,
        )
        if etat.dernier_resultat is not None
        else None
    )
    return EtatSyncTarifsOut(
        environnement=etat.environnement,
        upload_autorise=etat.upload_autorise,
        auto_active=etat.auto_active,
        wubook_tarifs_lus_le=comparaison.lue_le,
        nb_ecarts_plans=len(comparaison.plans),
        nb_ecarts_prix=len(comparaison.prix),
        nb_cellules_en_attente=etat.nb_cellules_en_attente,
        plans_en_attente=list(etat.plans_en_attente),
        prochain_envoi_le=etat.prochain_envoi_le,
        dernier_envoi_le=etat.dernier_envoi_le,
        dernier_resultat=dernier,
        derniere_erreur=etat.derniere_erreur,
    )


@router.post("/tarifs/wubook/lire", response_model=ResultatLectureTarifsWubookOut)
def lire_tarifs_wubook_api(
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.tarifs_write))],
) -> ResultatLectureTarifsWubookOut:
    """Relit les chambres, plans tarifaires et prix depuis le Channel Manager sans écraser les modifications locales.

    Met à jour la référence distante et les écarts détectés. Scope requis : `tarifs:write`.
    """
    lecture = lire_wubook()
    comparaison = comparer()
    return ResultatLectureTarifsWubookOut(
        nb_chambres_reelles=lecture.nb_chambres_reelles,
        nb_chambres_virtuelles=lecture.nb_chambres_virtuelles,
        nb_plans=lecture.nb_plans,
        nb_prix=lecture.nb_prix,
        lue_le=comparaison.lue_le,
        nb_ecarts_plans=len(comparaison.plans),
        nb_ecarts_prix=len(comparaison.prix),
    )
