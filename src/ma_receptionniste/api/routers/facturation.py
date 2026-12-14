"""Endpoints de facturation, d'avoirs, de devis et de génération PDF."""

from __future__ import annotations

from dataclasses import asdict
from datetime import date
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Body, Depends, Header, Query, Response
from fastapi.encoders import jsonable_encoder

from ma_receptionniste.api.dependances import ParametresPagination, exiger_scope, paginer
from ma_receptionniste.api.erreurs import ErreurApi
from ma_receptionniste.api.schemas import (
    ApercuFactureIn,
    DestinataireFactureIn,
    EmissionAvoirIn,
    EmissionFactureIn,
    SelectionFactureIn,
)
from ma_receptionniste.api_cles import ContexteAuthApi, ScopeApi
from ma_receptionniste.consultations import (
    id_reservation_par_uuid,
    lister_documents_facturation,
    uuid_reservation,
)
from ma_receptionniste.facturation import (
    DestinataireFacture,
    SelectionFacture,
    annuler_facture_par_avoir,
    destinataire_de_sejour,
    elements_a_facturer,
    emettre_facture,
    lire_facture,
    lire_facture_par_cle_idempotence,
    lire_facture_par_uuid,
    lister_factures,
    preparer_apercu,
)
from ma_receptionniste.facturation_pdf import (
    archiver_devis,
    generer_pdf,
    lire_devis_par_uuid,
    lire_pdf_devis,
)
from ma_receptionniste.models import TypeDocument, TypeFacture

router = APIRouter(tags=["Facturation & Devis"])


def _exiger_reservation_id(reservation_uuid: str) -> int:
    res_id = id_reservation_par_uuid(reservation_uuid)
    if res_id is None:
        raise ErreurApi(404, "introuvable", "Réservation introuvable.")
    return res_id


def _exiger_cle_idempotence(header_key: str | None, body_key: str | None) -> UUID:
    h_propre = (header_key or "").strip() or None
    b_propre = (body_key or "").strip() or None
    if h_propre and b_propre and h_propre != b_propre:
        raise ErreurApi(
            400,
            "cle_idempotence_incoherente",
            "L'en-tête Idempotency-Key et cle_idempotence diffèrent.",
        )
    brut = h_propre or b_propre
    if not brut:
        raise ErreurApi(
            400,
            "cle_idempotence_requise",
            "Fournissez un UUID dans l'en-tête Idempotency-Key ou dans cle_idempotence.",
        )
    try:
        return UUID(brut)
    except ValueError as erreur:
        raise ErreurApi(400, "cle_idempotence_invalide", "La clé d'idempotence doit être un UUID valide.") from erreur


def _resoudre_destinataire(res_id: int, dest_in: DestinataireFactureIn | None) -> DestinataireFacture:
    if dest_in is None:
        return destinataire_de_sejour(res_id)
    return DestinataireFacture(
        type=dest_in.type,
        nom=dest_in.nom,
        adresse=dest_in.adresse,
        adresse_facturation=dest_in.adresse_facturation,
        siren=dest_in.siren,
        numero_tva=dest_in.numero_tva,
        reference_commande=dest_in.reference_commande,
        email=dest_in.email,
    )


def _resoudre_selection(sel_in: SelectionFactureIn | None) -> SelectionFacture | None:
    if sel_in is None:
        return None
    return SelectionFacture(
        sejour_ids=tuple(sel_in.sejour_ids),
        taxe_sejour_ids=tuple(sel_in.taxe_sejour_ids),
        consommation_ids=tuple(sel_in.consommation_ids),
        reglement_ids=tuple(sel_in.reglement_ids),
    )


def _resoudre_remplace_id(remplace_uuid: str | None) -> int | None:
    if not remplace_uuid:
        return None
    facture = lire_facture_par_uuid(remplace_uuid)
    if facture is None:
        raise ErreurApi(404, "introuvable", "La facture à remplacer est introuvable.")
    return facture.id


def _devis_dict(devis) -> dict:
    return {
        "id": devis.id,
        "uuid": devis.uuid,
        "reservation_id": devis.reservation_id,
        "reservation_uuid": uuid_reservation(devis.reservation_id),
        "numero": devis.numero,
        "date_emission": devis.date_emission,
        "destinataire_nom": devis.destinataire_nom,
        "total_a_payer_centimes": devis.total_a_payer_centimes,
    }


@router.get("/documents-facturation")
def lister_documents_facturation_api(
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.factures_read))],
    pagination: Annotated[ParametresPagination, Depends()],
    type_document: Annotated[TypeDocument | None, Query()] = None,
    date_debut: Annotated[date | None, Query()] = None,
    date_fin: Annotated[date | None, Query()] = None,
) -> dict:
    """Liste les factures, avoirs et devis émis avec filtrage optionnel et pagination.

    Scope requis : `factures:read`.
    """
    docs = lister_documents_facturation()
    if type_document is not None:
        docs = [d for d in docs if d.type == type_document]
    if date_debut is not None:
        docs = [d for d in docs if d.date_emission is not None and d.date_emission >= date_debut]
    if date_fin is not None:
        docs = [d for d in docs if d.date_emission is not None and d.date_emission <= date_fin]
    serialises = [asdict(d) for d in docs]
    return jsonable_encoder(paginer(serialises, limit=pagination.limit, offset=pagination.offset))


@router.get("/reservations/{reservation_uuid}/elements-facturables")
def lire_elements_facturables_api(
    reservation_uuid: str,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.factures_read))],
) -> dict:
    """Liste les séjours, consommations, taxes de séjour et règlements encore facturables sur la réservation.

    Scope requis : `factures:read`.
    """
    res_id = _exiger_reservation_id(reservation_uuid)
    return jsonable_encoder(asdict(elements_a_facturer(res_id)))


@router.get("/reservations/{reservation_uuid}/factures")
def lister_factures_reservation_api(
    reservation_uuid: str,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.factures_read))],
) -> list[dict]:
    """Liste toutes les factures et avoirs émis pour une réservation.

    Scope requis : `factures:read`.
    """
    res_id = _exiger_reservation_id(reservation_uuid)
    return jsonable_encoder([asdict(f) for f in lister_factures(res_id)])


@router.post("/reservations/{reservation_uuid}/factures/apercu")
def preparer_apercu_facture_api(
    reservation_uuid: str,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.factures_read))],
    corps: Annotated[ApercuFactureIn | None, Body()] = None,
) -> dict:
    """Calcule un aperçu de facture sans attribuer de numéro légal (pour vérification avant émission).

    Scope requis : `factures:read`.
    """
    corps = corps or ApercuFactureIn()
    res_id = _exiger_reservation_id(reservation_uuid)
    apercu = preparer_apercu(
        res_id,
        _resoudre_destinataire(res_id, corps.destinataire),
        selection=_resoudre_selection(corps.selection),
        remplace_id=_resoudre_remplace_id(corps.remplace_facture_uuid),
    )
    return jsonable_encoder(asdict(apercu))


def _verifier_rejeu_idempotent(cle_uuid: UUID, concordant) -> dict | None:
    existante = lire_facture_par_cle_idempotence(cle_uuid)
    if existante is None:
        return None
    if not concordant(existante):
        raise ErreurApi(
            409,
            "cle_idempotence_conflit",
            "Cette clé d'idempotence a déjà été utilisée pour un autre document.",
        )
    return jsonable_encoder(asdict(existante))


@router.post("/reservations/{reservation_uuid}/factures", status_code=201)
def emettre_facture_api(
    reservation_uuid: str,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.factures_write))],
    corps: Annotated[EmissionFactureIn | None, Body()] = None,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> dict:
    """Émet définitivement une facture numérotée.

    Exige un UUID v4 dans `Idempotency-Key` (ou dans `cle_idempotence`).
    Un rejeu avec la même clé sur la même facture retourne la facture existante ;
    sa réutilisation sur un autre document retourne `409 Conflict` (`cle_idempotence_conflit`).
    Scope requis : `factures:write`.
    """
    corps = corps or EmissionFactureIn()
    cle_uuid = _exiger_cle_idempotence(idempotency_key, corps.cle_idempotence)
    res_id = _exiger_reservation_id(reservation_uuid)
    remplace_id = _resoudre_remplace_id(corps.remplace_facture_uuid)
    rejeu = _verifier_rejeu_idempotent(
        cle_uuid,
        lambda existante: (
            existante.sejour_id == res_id
            and existante.type_facture == TypeFacture.facture
            and existante.remplace_id == remplace_id
        ),
    )
    if rejeu is not None:
        return rejeu
    apercu = preparer_apercu(
        res_id,
        _resoudre_destinataire(res_id, corps.destinataire),
        selection=_resoudre_selection(corps.selection),
        remplace_id=remplace_id,
    )
    facture = emettre_facture(apercu, cle_uuid, user_id=None)
    return jsonable_encoder(asdict(facture))


@router.get("/factures/{facture_uuid}")
def lire_facture_api(
    facture_uuid: str,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.factures_read))],
) -> dict:
    """Retourne le détail complet d'une facture ou d'un avoir (lignes, ventilations TVA, statut d'annulation).

    Scope requis : `factures:read`.
    """
    facture = lire_facture_par_uuid(facture_uuid)
    if facture is None:
        raise ErreurApi(404, "introuvable", "Facture introuvable.")
    complete = lire_facture(facture.id)
    assert complete is not None
    return jsonable_encoder(asdict(complete))


@router.get("/factures/{facture_uuid}/pdf")
def telecharger_pdf_facture_api(
    facture_uuid: str,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.factures_read))],
) -> Response:
    """Retourne le PDF (`application/pdf`) archivé (ou généré) de la facture ou de l'avoir.

    Scope requis : `factures:read`.
    """
    facture = lire_facture_par_uuid(facture_uuid)
    if facture is None:
        raise ErreurApi(404, "introuvable", "Facture introuvable.")
    archive = generer_pdf(facture.id)
    return Response(
        archive.contenu,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{archive.nom}"'},
    )


@router.post("/factures/{facture_uuid}/avoir", status_code=201)
def emettre_avoir_api(
    facture_uuid: str,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.factures_write))],
    corps: Annotated[EmissionAvoirIn | None, Body()] = None,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> dict:
    """Émet un avoir annulant intégralement une facture active et libérant ses prestations.

    Exige un UUID v4 dans `Idempotency-Key` (ou dans `cle_idempotence`).
    Scope requis : `factures:write`.
    """
    corps = corps or EmissionAvoirIn()
    cle_uuid = _exiger_cle_idempotence(idempotency_key, corps.cle_idempotence)
    facture = lire_facture_par_uuid(facture_uuid)
    if facture is None:
        raise ErreurApi(404, "introuvable", "Facture introuvable.")
    rejeu = _verifier_rejeu_idempotent(
        cle_uuid,
        lambda existante: existante.type_facture == TypeFacture.avoir and existante.annule_facture_id == facture.id,
    )
    if rejeu is not None:
        return rejeu
    avoir = annuler_facture_par_avoir(facture.id, cle_uuid, user_id=None)
    return jsonable_encoder(asdict(avoir))


@router.post("/reservations/{reservation_uuid}/devis", status_code=201)
def archiver_devis_api(
    reservation_uuid: str,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.factures_write))],
) -> dict:
    """Génère et archive un devis daté avec son PDF pour la réservation.

    Scope requis : `factures:write`.
    """
    res_id = _exiger_reservation_id(reservation_uuid)
    devis = archiver_devis(res_id)
    return jsonable_encoder(_devis_dict(devis))


@router.get("/devis/{devis_uuid}")
def lire_devis_api(
    devis_uuid: str,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.factures_read))],
) -> dict:
    """Retourne les métadonnées d'un devis archivé.

    Scope requis : `factures:read`.
    """
    devis = lire_devis_par_uuid(devis_uuid)
    if devis is None:
        raise ErreurApi(404, "introuvable", "Devis introuvable.")
    return jsonable_encoder(_devis_dict(devis))


@router.get("/devis/{devis_uuid}/pdf")
def telecharger_pdf_devis_api(
    devis_uuid: str,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.factures_read))],
) -> Response:
    """Retourne le fichier binaire PDF (`application/pdf`) d'un devis archivé.

    Scope requis : `factures:read`.
    """
    devis = lire_devis_par_uuid(devis_uuid)
    if devis is None:
        raise ErreurApi(404, "introuvable", "Devis introuvable.")
    contenu = lire_pdf_devis(devis)
    return Response(
        contenu,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{devis.nom_pdf}"'},
    )
