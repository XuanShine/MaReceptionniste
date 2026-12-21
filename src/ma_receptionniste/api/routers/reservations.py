"""Endpoints de gestion des réservations, séjours, étiquettes, taxes de séjour et consommations."""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response
from fastapi.encoders import jsonable_encoder

from ma_receptionniste.analyses.communs import en_local
from ma_receptionniste.api.dependances import ParametresPagination, exiger_scope, paginer
from ma_receptionniste.api.erreurs import ErreurApi
from ma_receptionniste.api.schemas import (
    AnnulationIn,
    ArriveeIn,
    ConsommationChambreIn,
    ConsommationCreationIn,
    ConsommationDateIn,
    ConsommationPatchIn,
    DelogementIn,
    NoteReservationIn,
    ReservationCreationIn,
    ReservationPatchIn,
    SejourCreationIn,
    SejourPatchIn,
    TaxeSejourSejourCreationIn,
    TaxeSejourSejourPatchIn,
)
from ma_receptionniste.api_cles import ContexteAuthApi, ScopeApi
from ma_receptionniste.consultations import (
    fiche_sejour,
    fiche_sejour_par_uuid,
    id_reservation_par_uuid,
    lister_reservations,
    lister_reservations_client,
    lister_reservations_du_jour,
)
from ma_receptionniste.db import get_session
from ma_receptionniste.etiquettes import ajouter_etiquette_sejour, retirer_etiquette_sejour
from ma_receptionniste.facturation import fuseau_hotel
from ma_receptionniste.models import Consommation, Sejour, SejourTaxeSejour, StatutReservation
from ma_receptionniste.saisie import (
    FicheInvalide,
    ProduitInvalide,
    ajouter_consommation,
    ajouter_consommation_produit,
    ajouter_note,
    ajouter_sejour,
    annuler_reservation,
    creer_reservation_complete,
    declarer_no_show,
    definir_arrivee_sejour,
    delier_client,
    deloger_sejours,
    enregistrer_fiche,
    modifier_chambre_consommation,
    modifier_consommation,
    modifier_dates_consommation,
    modifier_sejour,
    reprendre_reservation,
    supprimer_consommation,
    supprimer_sejour,
    verifier_delogements,
)
from ma_receptionniste.sejours import INCHANGE
from ma_receptionniste.taxes_sejour import (
    INCHANGE as INCHANGE_TAXE_SEJOUR,
)
from ma_receptionniste.taxes_sejour import (
    ajouter_taxe_sejour_au_sejour,
    modifier_taxe_sejour_du_sejour,
    resynchroniser_taxes_sejour,
    supprimer_taxe_sejour_du_sejour,
)

router = APIRouter(tags=["Réservations, Séjours & Consommations"])


def _exiger_reservation_id(reservation_uuid: str) -> int:
    res_id = id_reservation_par_uuid(reservation_uuid)
    if res_id is None:
        raise ErreurApi(404, "introuvable", "Réservation introuvable.")
    return res_id


def _lire_sejour_verifie(reservation_id: int, sejour_id: int) -> dict:
    with get_session() as session:
        sejour = session.get(Sejour, sejour_id)
        if sejour is None or sejour.reservation_id != reservation_id:
            raise ErreurApi(404, "introuvable", "Ce séjour est introuvable pour cette réservation.")
        return {
            "id": sejour.id,
            "chambre_id": sejour.chambre_id,
            "date_debut": sejour.date_debut,
            "date_fin": sejour.date_fin,
            "adultes": sejour.adultes,
            "enfants": sejour.enfants,
            "prix_nuit_centimes": sejour.prix_nuit_centimes,
            "montant_total_centimes": sejour.montant_total_centimes,
            "nom_client": sejour.nom_client,
            "type_chambre_id": sejour.type_chambre_id,
        }


def _lire_instant_consommation_verifiee(reservation_id: int, consommation_id: int) -> datetime:
    with get_session() as session:
        conso = session.get(Consommation, consommation_id)
        if conso is None or conso.reservation_id != reservation_id:
            raise ErreurApi(404, "introuvable", "Cette consommation est introuvable pour cette réservation.")
        return conso.date


def _verifier_ligne_taxe_sejour(reservation_id: int, sejour_id: int, ligne_id: int) -> None:
    _lire_sejour_verifie(reservation_id, sejour_id)
    with get_session() as session:
        ligne = session.get(SejourTaxeSejour, ligne_id)
        if ligne is None or ligne.sejour_id != sejour_id:
            raise ErreurApi(404, "introuvable", "Cette ligne de taxe de séjour est introuvable pour ce séjour.")


# --- Réservations ---


@router.get("/reservations")
def lister_reservations_api(
    auth: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.reservations_read, anonyme_ok=True))],
    pagination: Annotated[ParametresPagination, Depends()],
    statut: Annotated[StatutReservation | None, Query()] = None,
    client_id: Annotated[int | None, Query()] = None,
    rcode: Annotated[int | None, Query(description="Filtre exact sur le code réservation WuBook (`rcode`).")] = None,
    partenaire: Annotated[str | None, Query()] = None,
    date_debut: Annotated[date | None, Query()] = None,
    date_fin: Annotated[date | None, Query()] = None,
    jour: Annotated[date | None, Query()] = None,
    reservee_du: Annotated[
        date | None,
        Query(description="Réservations enregistrées à partir de ce jour inclus (heure de l'hôtel)."),
    ] = None,
    reservee_au: Annotated[
        date | None,
        Query(description="Réservations enregistrées jusqu'à ce jour inclus (heure de l'hôtel)."),
    ] = None,
) -> dict:
    """Liste les réservations avec filtres optionnels et pagination.

    Filtres de séjour : `date_debut`, `date_fin`, `jour`. Filtres de date de réservation (jour où la
    réservation a été enregistrée, bornes incluses) : `reservee_du`, `reservee_au`. Autres filtres :
    `statut`, `client_id`, `rcode`, `partenaire`.

    Chaque élément expose `rcode` (entier ou `null`) pour le rapprochement avec WuBook, la date de
    réservation (`date_creation` horodatée, `date_reservation` au jour de l'hôtel), la date
    d'annulation (`annulee_le`), le montant déjà encaissé (`encaisse_centimes`) et le détail du prix :
    `hebergement_centimes` (chambre brute), `remises_centimes` (≤ 0), `hebergement_net_centimes`
    (chambre seule remises déduites), `taxe_sejour_centimes` et `consommations_centimes` (hors remises).

    Avec une clé anonymisée, `client` vaut `null` et le filtre `client_id` est refusé.
    Scope requis : `reservations:read`.
    """
    if auth.anonymisee and client_id is not None:
        raise ErreurApi(403, "cle_anonymisee", "Le filtre client_id est refusé à une clé anonymisée.")
    if reservee_du is not None and reservee_au is not None and reservee_au < reservee_du:
        raise ErreurApi(422, "periode_invalide", "reservee_au doit être postérieure ou égale à reservee_du.")
    if jour is not None:
        lignes = lister_reservations_du_jour(jour)
        if client_id is not None:
            uuids_client = {item["uuid"] for item in lister_reservations_client(client_id)}
            lignes = [item for item in lignes if item["uuid"] in uuids_client]
    elif client_id is not None:
        lignes = lister_reservations_client(client_id)
    else:
        lignes = lister_reservations()

    if statut is not None:
        lignes = [item for item in lignes if item["statut"] == statut]
    if rcode is not None:
        lignes = [item for item in lignes if item.get("rcode") == rcode]
    if partenaire is not None and partenaire.strip():
        cible = partenaire.strip().casefold()
        lignes = [item for item in lignes if (item.get("partenaire") or "").strip().casefold() == cible]
    if date_debut is not None:
        lignes = [item for item in lignes if item["date_fin"] is not None and item["date_fin"] > date_debut]
    if date_fin is not None:
        lignes = [item for item in lignes if item["date_debut"] is not None and item["date_debut"] < date_fin]

    tz = fuseau_hotel()
    lignes = [
        {
            **item,
            "date_reservation": en_local(item["date_creation"], tz).date(),
            **({"client": None} if auth.anonymisee else {}),
        }
        for item in lignes
    ]
    if reservee_du is not None:
        lignes = [item for item in lignes if item["date_reservation"] >= reservee_du]
    if reservee_au is not None:
        lignes = [item for item in lignes if item["date_reservation"] <= reservee_au]

    return jsonable_encoder(paginer(lignes, limit=pagination.limit, offset=pagination.offset))


@router.post("/reservations", status_code=201)
def creer_reservation_api(
    corps: ReservationCreationIn,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.reservations_write))],
) -> dict:
    """Crée atomiquement une réservation avec ses informations de fiche et ses séjours initiaux.

    En cas d'erreur sur l'un des séjours (chambre indisponible, dates invalides), aucune réservation n'est créée.
    Scope requis : `reservations:write`.
    """
    champs_fiche = corps.model_dump(exclude={"client_id", "sejours"}, exclude_unset=True)
    sejours_payload = []
    for sej in corps.sejours:
        d = sej.model_dump(exclude={"type_chambre_id"})
        d["type_chambre_id"] = sej.type_chambre_id if "type_chambre_id" in sej.model_fields_set else INCHANGE
        sejours_payload.append(d)

    res_id = creer_reservation_complete(
        client_id=corps.client_id,
        champs_fiche=champs_fiche,
        sejours=sejours_payload,
        user_id=None,
    )
    fiche = fiche_sejour(res_id)
    assert fiche is not None
    return jsonable_encoder(fiche)


@router.get("/reservations/{reservation_uuid}")
def lire_reservation_api(
    reservation_uuid: str,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.reservations_read))],
) -> dict:
    """Retourne la fiche séjour complète d'une réservation (lignes, consommations, règlements, taxes, historique).

    Scope requis : `reservations:read`.
    """
    fiche = fiche_sejour_par_uuid(reservation_uuid)
    if fiche is None:
        raise ErreurApi(404, "introuvable", "Réservation introuvable.")
    return jsonable_encoder(fiche)


@router.patch("/reservations/{reservation_uuid}")
def modifier_reservation_api(
    reservation_uuid: str,
    corps: ReservationPatchIn,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.reservations_write))],
) -> dict:
    """Met à jour partiellement les champs de la fiche réservation (et du client lié si fourni).

    Scope requis : `reservations:write`.
    """
    res_id = _exiger_reservation_id(reservation_uuid)
    champs = corps.model_fields_set
    if "client_id" in champs and corps.client_id is None:
        delier_client(res_id, None)
    valeurs = corps.model_dump(exclude={"client_id"}, exclude_unset=True)
    client_cible = corps.client_id if "client_id" in champs else None
    enregistrer_fiche(res_id, None, valeurs, client_id=client_cible)
    fiche = fiche_sejour(res_id)
    assert fiche is not None
    return jsonable_encoder(fiche)


@router.delete("/reservations/{reservation_uuid}/client")
def delier_client_reservation_api(
    reservation_uuid: str,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.reservations_write))],
) -> dict:
    """Délie le client rattaché à la réservation tout en conservant le nom d'occupant.

    Scope requis : `reservations:write`.
    """
    res_id = _exiger_reservation_id(reservation_uuid)
    delier_client(res_id, None)
    fiche = fiche_sejour(res_id)
    assert fiche is not None
    return jsonable_encoder(fiche)


@router.post("/reservations/{reservation_uuid}/annuler")
def annuler_reservation_api(
    reservation_uuid: str,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.reservations_write))],
    corps: AnnulationIn | None = None,
) -> dict:
    """Passe la réservation au statut `annulee` et libère ses chambres.

    Scope requis : `reservations:write`.
    """
    res_id = _exiger_reservation_id(reservation_uuid)
    annuler_reservation(res_id, None, motif=corps.motif if corps is not None else None)
    fiche = fiche_sejour(res_id)
    assert fiche is not None
    return jsonable_encoder(fiche)


@router.post("/reservations/{reservation_uuid}/no-show")
def no_show_reservation_api(
    reservation_uuid: str,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.reservations_write))],
    corps: AnnulationIn | None = None,
) -> dict:
    """Passe la réservation au statut `no_show` et libère ses chambres.

    Scope requis : `reservations:write`.
    """
    res_id = _exiger_reservation_id(reservation_uuid)
    declarer_no_show(res_id, None, motif=corps.motif if corps is not None else None)
    fiche = fiche_sejour(res_id)
    assert fiche is not None
    return jsonable_encoder(fiche)


@router.post("/reservations/{reservation_uuid}/reprendre")
def reprendre_reservation_api(
    reservation_uuid: str,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.reservations_write))],
) -> dict:
    """Réactive une réservation annulée ou en no-show en repassant son statut à `confirmee`.

    Scope requis : `reservations:write`.
    """
    res_id = _exiger_reservation_id(reservation_uuid)
    reprendre_reservation(res_id, None)
    fiche = fiche_sejour(res_id)
    assert fiche is not None
    return jsonable_encoder(fiche)


@router.post("/reservations/{reservation_uuid}/notes", status_code=201)
def ajouter_note_historique_api(
    reservation_uuid: str,
    corps: NoteReservationIn,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.reservations_write))],
) -> dict:
    """Ajoute une note manuelle dans l'historique de la réservation (tracée `API · <nom_cle>`).

    Scope requis : `reservations:write`.
    """
    res_id = _exiger_reservation_id(reservation_uuid)
    if not corps.description.strip():
        raise FicheInvalide("La note ne peut pas être vide.")
    ajouter_note(res_id, None, corps.description)
    fiche = fiche_sejour(res_id)
    assert fiche is not None
    return jsonable_encoder(fiche["historique"][0])


# --- Séjours ---


@router.post("/reservations/{reservation_uuid}/sejours", status_code=201)
def ajouter_sejour_api(
    reservation_uuid: str,
    corps: SejourCreationIn,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.reservations_write))],
) -> dict:
    """Ajoute une ligne de séjour (chambre + dates `[date_debut, date_fin)` + tarif) à la réservation.

    Scope requis : `reservations:write`.
    """
    res_id = _exiger_reservation_id(reservation_uuid)
    sejour_id = ajouter_sejour(
        res_id,
        corps.chambre_id,
        corps.date_debut,
        corps.date_fin,
        nom_client=corps.nom_client,
        adultes=corps.adultes,
        enfants=corps.enfants,
        prix_nuit_centimes=corps.prix_nuit_centimes,
        user_id=None,
        type_chambre_id=corps.type_chambre_id if "type_chambre_id" in corps.model_fields_set else INCHANGE,
        arrive=corps.arrive,
    )
    fiche = fiche_sejour(res_id)
    assert fiche is not None
    return jsonable_encoder(next(s for s in fiche["lignes"] if s["id"] == sejour_id))


@router.patch("/reservations/{reservation_uuid}/sejours/{sejour_id}")
def modifier_sejour_api(
    reservation_uuid: str,
    sejour_id: int,
    corps: SejourPatchIn,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.reservations_write))],
) -> dict:
    """Modifie partiellement un séjour existant (chambre, dates, occupants, tarif nuit ou total).

    Scope requis : `reservations:write`.
    """
    res_id = _exiger_reservation_id(reservation_uuid)
    actuel = _lire_sejour_verifie(res_id, sejour_id)
    champs = corps.model_fields_set

    if "prix_nuit_centimes" in champs and corps.prix_nuit_centimes is None:
        raise FicheInvalide("prix_nuit_centimes ne peut pas être nul.")
    if "adultes" in champs and corps.adultes is None:
        raise FicheInvalide("adultes ne peut pas être nul.")
    if "enfants" in champs and corps.enfants is None:
        raise FicheInvalide("enfants ne peut pas être nul.")
    if "chambre_id" in champs and corps.chambre_id is None:
        raise FicheInvalide("chambre_id ne peut pas être nul.")
    if "date_debut" in champs and corps.date_debut is None:
        raise FicheInvalide("date_debut ne peut pas être nul.")
    if "date_fin" in champs and corps.date_fin is None:
        raise FicheInvalide("date_fin ne peut pas être nul.")

    modifier_sejour(
        sejour_id,
        corps.chambre_id if "chambre_id" in champs else actuel["chambre_id"],
        corps.date_debut if "date_debut" in champs else actuel["date_debut"],
        corps.date_fin if "date_fin" in champs else actuel["date_fin"],
        corps.adultes if "adultes" in champs else actuel["adultes"],
        corps.enfants if "enfants" in champs else actuel["enfants"],
        corps.prix_nuit_centimes if "prix_nuit_centimes" in champs else actuel["prix_nuit_centimes"],
        corps.nom_client if "nom_client" in champs else actuel["nom_client"],
        user_id=None,
        type_chambre_id=corps.type_chambre_id if "type_chambre_id" in champs else INCHANGE,
        montant_total_centimes=corps.montant_total_centimes if "montant_total_centimes" in champs else INCHANGE,
    )
    fiche = fiche_sejour(res_id)
    assert fiche is not None
    return jsonable_encoder(next(s for s in fiche["lignes"] if s["id"] == sejour_id))


@router.delete("/reservations/{reservation_uuid}/sejours/{sejour_id}", status_code=204)
def supprimer_sejour_api(
    reservation_uuid: str,
    sejour_id: int,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.reservations_write))],
) -> Response:
    """Supprime un séjour non facturé de la réservation (retourne `204 No Content`).

    Scope requis : `reservations:write`.
    """
    res_id = _exiger_reservation_id(reservation_uuid)
    _lire_sejour_verifie(res_id, sejour_id)
    supprimer_sejour(sejour_id, user_id=None)
    return Response(status_code=204)


@router.patch("/reservations/{reservation_uuid}/sejours/{sejour_id}/arrivee")
def definir_arrivee_sejour_api(
    reservation_uuid: str,
    sejour_id: int,
    corps: ArriveeIn,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.reservations_write))],
) -> dict:
    """Enregistre le check-in (`arrive=true`, passe la chambre à `non_pret`) ou annule l'arrivée.

    Scope requis : `reservations:write`.
    """
    res_id = _exiger_reservation_id(reservation_uuid)
    _lire_sejour_verifie(res_id, sejour_id)
    definir_arrivee_sejour(sejour_id, corps.arrive)
    fiche = fiche_sejour(res_id)
    assert fiche is not None
    return jsonable_encoder(next(s for s in fiche["lignes"] if s["id"] == sejour_id))


@router.post("/sejours/deloger")
def deloger_sejours_api(
    corps: DelogementIn,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.reservations_write))],
) -> dict:
    """Déloge atomiquement un ou plusieurs séjours (`{sejour_id: nouvelle_chambre_id}`).

    Passez `verifier_seulement=true` pour simuler sans déplacer. Scope requis : `reservations:write`.
    """
    if corps.verifier_seulement:
        verifier_delogements(corps.deplacements)
        return {"verifier_seulement": True, "deplacements_valides": True, "nb_deplaces": 0}
    nb = deloger_sejours(corps.deplacements, user_id=None)
    return {"verifier_seulement": False, "deplacements_valides": True, "nb_deplaces": nb}


# --- Étiquettes sur séjour ---


@router.put("/reservations/{reservation_uuid}/sejours/{sejour_id}/etiquettes/{etiquette_id}")
def ajouter_etiquette_sejour_api(
    reservation_uuid: str,
    sejour_id: int,
    etiquette_id: int,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.reservations_write))],
) -> dict:
    """Associe une étiquette du catalogue à un séjour.

    Scope requis : `reservations:write`.
    """
    res_id = _exiger_reservation_id(reservation_uuid)
    _lire_sejour_verifie(res_id, sejour_id)
    ajouter_etiquette_sejour(sejour_id, etiquette_id, user_id=None)
    fiche = fiche_sejour(res_id)
    assert fiche is not None
    return jsonable_encoder(next(s for s in fiche["lignes"] if s["id"] == sejour_id))


@router.delete("/reservations/{reservation_uuid}/sejours/{sejour_id}/etiquettes/{etiquette_id}", status_code=204)
def retirer_etiquette_sejour_api(
    reservation_uuid: str,
    sejour_id: int,
    etiquette_id: int,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.reservations_write))],
) -> Response:
    """Retire une étiquette associée à un séjour (retourne `204 No Content`).

    Scope requis : `reservations:write`.
    """
    res_id = _exiger_reservation_id(reservation_uuid)
    _lire_sejour_verifie(res_id, sejour_id)
    retirer_etiquette_sejour(sejour_id, etiquette_id, user_id=None)
    return Response(status_code=204)


# --- Taxes de séjour sur séjour ---


@router.post("/reservations/{reservation_uuid}/sejours/{sejour_id}/taxes-sejour", status_code=201)
def ajouter_taxe_sejour_sejour_api(
    reservation_uuid: str,
    sejour_id: int,
    corps: TaxeSejourSejourCreationIn,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.reservations_write))],
) -> dict:
    """Ajoute une ligne de taxe de séjour sur un séjour (collecte, OTA ou exonération).

    Scope requis : `reservations:write`.
    """
    res_id = _exiger_reservation_id(reservation_uuid)
    _lire_sejour_verifie(res_id, sejour_id)
    ligne_id = ajouter_taxe_sejour_au_sejour(
        sejour_id,
        corps.taxe_sejour_id,
        statut_collecte=corps.statut_collecte,
        motif_exoneration=corps.motif_exoneration,
        prix_unitaire_centimes=corps.prix_unitaire_centimes,
        quantite_par_nuit=corps.quantite_par_nuit,
        quantite=corps.quantite,
        dates=corps.dates,
        user_id=None,
    )
    fiche = fiche_sejour(res_id)
    assert fiche is not None
    sej = next(s for s in fiche["lignes"] if s["id"] == sejour_id)
    return jsonable_encoder(next(t for t in sej["taxes_sejour"] if t["id"] == ligne_id))


@router.patch("/reservations/{reservation_uuid}/sejours/{sejour_id}/taxes-sejour/{ligne_id}")
def modifier_taxe_sejour_sejour_api(
    reservation_uuid: str,
    sejour_id: int,
    ligne_id: int,
    corps: TaxeSejourSejourPatchIn,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.reservations_write))],
) -> dict:
    """Modifie une ligne de taxe de séjour non facturée (tarif, quantité, dates, statut de collecte ou exonération).

    Scope requis : `reservations:write`.
    """
    res_id = _exiger_reservation_id(reservation_uuid)
    _verifier_ligne_taxe_sejour(res_id, sejour_id, ligne_id)
    champs = corps.model_fields_set
    modifier_taxe_sejour_du_sejour(
        ligne_id,
        prix_unitaire_centimes=(
            corps.prix_unitaire_centimes if "prix_unitaire_centimes" in champs else INCHANGE_TAXE_SEJOUR
        ),
        quantite_par_nuit=corps.quantite_par_nuit if "quantite_par_nuit" in champs else INCHANGE_TAXE_SEJOUR,
        quantite=corps.quantite if "quantite" in champs else INCHANGE_TAXE_SEJOUR,
        dates=corps.dates if "dates" in champs else INCHANGE_TAXE_SEJOUR,
        statut_collecte=corps.statut_collecte if "statut_collecte" in champs else INCHANGE_TAXE_SEJOUR,
        motif_exoneration=corps.motif_exoneration if "motif_exoneration" in champs else INCHANGE_TAXE_SEJOUR,
        libelle=corps.libelle if "libelle" in champs else INCHANGE_TAXE_SEJOUR,
        user_id=None,
    )
    fiche = fiche_sejour(res_id)
    assert fiche is not None
    sej = next(s for s in fiche["lignes"] if s["id"] == sejour_id)
    return jsonable_encoder(next(t for t in sej["taxes_sejour"] if t["id"] == ligne_id))


@router.delete("/reservations/{reservation_uuid}/sejours/{sejour_id}/taxes-sejour/{ligne_id}", status_code=204)
def supprimer_taxe_sejour_sejour_api(
    reservation_uuid: str,
    sejour_id: int,
    ligne_id: int,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.reservations_write))],
) -> Response:
    """Supprime une ligne de taxe de séjour non facturée (retourne `204 No Content`).

    Scope requis : `reservations:write`.
    """
    res_id = _exiger_reservation_id(reservation_uuid)
    _verifier_ligne_taxe_sejour(res_id, sejour_id, ligne_id)
    supprimer_taxe_sejour_du_sejour(ligne_id, user_id=None)
    return Response(status_code=204)


@router.post("/reservations/{reservation_uuid}/sejours/{sejour_id}/taxes-sejour/resynchroniser")
def resynchroniser_taxes_sejour_sejour_api(
    reservation_uuid: str,
    sejour_id: int,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.reservations_write))],
) -> dict:
    """Recalcule les taxes de séjour par défaut applicables au séjour selon ses dates et adultes.

    Scope requis : `reservations:write`.
    """
    res_id = _exiger_reservation_id(reservation_uuid)
    _lire_sejour_verifie(res_id, sejour_id)
    resynchroniser_taxes_sejour(sejour_id, user_id=None)
    fiche = fiche_sejour(res_id)
    assert fiche is not None
    return jsonable_encoder(next(s for s in fiche["lignes"] if s["id"] == sejour_id))


# --- Consommations ---


@router.post("/reservations/{reservation_uuid}/consommations", status_code=201)
def ajouter_consommation_api(
    reservation_uuid: str,
    corps: ConsommationCreationIn,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.reservations_write))],
) -> dict:
    """Ajoute une consommation (catalogue via `produit_id`, ou libre via `libelle` + `prix_unitaire_centimes`).

    Scope requis : `reservations:write`.
    """
    res_id = _exiger_reservation_id(reservation_uuid)
    if corps.produit_id is not None:
        conso_id = ajouter_consommation_produit(
            res_id,
            corps.produit_id,
            quantite=corps.quantite,
            prix_unitaire_centimes=corps.prix_unitaire_centimes,
            user_id=None,
        )
    else:
        libelle = (corps.libelle or "").strip()
        if not libelle or corps.prix_unitaire_centimes is None:
            raise ProduitInvalide("Fournissez soit produit_id, soit libelle et prix_unitaire_centimes.")
        conso_id = ajouter_consommation(
            res_id,
            libelle,
            corps.quantite,
            corps.prix_unitaire_centimes,
            user_id=None,
        )
    fiche = fiche_sejour(res_id)
    assert fiche is not None
    return jsonable_encoder(next(c for c in fiche["consommations"] if c["id"] == conso_id))


@router.patch("/reservations/{reservation_uuid}/consommations/{consommation_id}")
def modifier_consommation_api(
    reservation_uuid: str,
    consommation_id: int,
    corps: ConsommationPatchIn,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.reservations_write))],
) -> dict:
    """Modifie la quantité, le prix unitaire (en centimes) ou la date d'une consommation non facturée.

    Scope requis : `reservations:write`.
    """
    res_id = _exiger_reservation_id(reservation_uuid)
    _lire_instant_consommation_verifiee(res_id, consommation_id)
    modifier_consommation(
        consommation_id,
        corps.quantite,
        corps.prix_unitaire_centimes,
        corps.jour,
        user_id=None,
        quantite_par_jour=corps.quantite_par_jour,
    )
    fiche = fiche_sejour(res_id)
    assert fiche is not None
    return jsonable_encoder(next(c for c in fiche["consommations"] if c["id"] == consommation_id))


@router.delete("/reservations/{reservation_uuid}/consommations/{consommation_id}", status_code=204)
def supprimer_consommation_api(
    reservation_uuid: str,
    consommation_id: int,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.reservations_write))],
) -> Response:
    """Supprime une consommation non facturée (retourne `204 No Content`).

    Scope requis : `reservations:write`.
    """
    res_id = _exiger_reservation_id(reservation_uuid)
    date_conso = _lire_instant_consommation_verifiee(res_id, consommation_id)
    supprimer_consommation(res_id, consommation_id, date_conso, user_id=None)
    return Response(status_code=204)


@router.patch("/reservations/{reservation_uuid}/consommations/{consommation_id}/dates")
def modifier_dates_consommation_api(
    reservation_uuid: str,
    consommation_id: int,
    corps: ConsommationDateIn,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.reservations_write))],
) -> dict:
    """Coche ou décoche une nuit/chambre sur une consommation récurrente (recalcule sa quantité).

    Scope requis : `reservations:write`.
    """
    res_id = _exiger_reservation_id(reservation_uuid)
    _lire_instant_consommation_verifiee(res_id, consommation_id)
    modifier_dates_consommation(
        res_id,
        consommation_id,
        corps.chambre_id,
        None,
        jour=corps.jour,
        coche=corps.coche,
    )
    fiche = fiche_sejour(res_id)
    assert fiche is not None
    return jsonable_encoder(next(c for c in fiche["consommations"] if c["id"] == consommation_id))


@router.patch("/reservations/{reservation_uuid}/consommations/{consommation_id}/chambre")
def modifier_chambre_consommation_api(
    reservation_uuid: str,
    consommation_id: int,
    corps: ConsommationChambreIn,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.reservations_write))],
) -> dict:
    """Réaffecte une consommation récurrente à une autre chambre du séjour.

    Scope requis : `reservations:write`.
    """
    res_id = _exiger_reservation_id(reservation_uuid)
    _lire_instant_consommation_verifiee(res_id, consommation_id)
    modifier_chambre_consommation(res_id, consommation_id, corps.chambre_id, user_id=None)
    fiche = fiche_sejour(res_id)
    assert fiche is not None
    return jsonable_encoder(next(c for c in fiche["consommations"] if c["id"] == consommation_id))
