"""Endpoints de gestion des paiements en ligne, liens, cautions et remboursements."""

from __future__ import annotations

from dataclasses import asdict
from typing import Annotated

from fastapi import APIRouter, Body, Depends, Query, Response
from fastapi.encoders import jsonable_encoder

from ma_receptionniste.api.dependances import exiger_scope
from ma_receptionniste.api.erreurs import ErreurApi
from ma_receptionniste.api.schemas import (
    LienPaiementCreationIn,
    LienPaiementEnvoiEmailIn,
    PreautorisationCaptureIn,
    RemboursementPropositionIn,
)
from ma_receptionniste.api_cles import ContexteAuthApi, ScopeApi
from ma_receptionniste.consultations import id_reservation_par_uuid
from ma_receptionniste.models import TypeModeleEmailPaiement
from ma_receptionniste.paiements import (
    ResumeLienPaiement,
    annuler_lien_paiement,
    capturer_preautorisation,
    creer_lien_paiement,
    demander_remboursement,
    envoyer_confirmation_paiement_par_email,
    envoyer_lien_paiement_par_email,
    generer_qrcode_lien_svg,
    liberer_preautorisation,
    lire_lien_paiement_par_uuid,
    lister_configurations_actives,
    lister_liens_paiement_reservation,
)

router = APIRouter(tags=["Paiements en ligne"])


def _exiger_reservation_id(reservation_uuid: str) -> int:
    res_id = id_reservation_par_uuid(reservation_uuid)
    if res_id is None:
        raise ErreurApi(404, "introuvable", "Réservation introuvable.")
    return res_id


def _exiger_lien(lien_uuid: str) -> ResumeLienPaiement:
    lien = lire_lien_paiement_par_uuid(lien_uuid)
    if lien is None:
        raise ErreurApi(404, "introuvable", "Lien de paiement introuvable.")
    return lien


@router.get("/paiements/configurations")
def lister_configurations_paiement_api(
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.paiements_read))],
) -> list[dict]:
    """Liste les prestataires de paiement actifs de l'établissement (sans secret).

    Retourne uniquement les métadonnées publiques (`ResumeConfigurationPublique`), sans clé secrète,
    aperçu de clé ni secret de webhook.
    Scope requis : `paiements:read`.
    """
    return jsonable_encoder([asdict(cfg) for cfg in lister_configurations_actives()])


@router.get("/reservations/{reservation_uuid}/paiements/liens")
def lister_liens_paiement_reservation_api(
    reservation_uuid: str,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.paiements_read))],
) -> list[dict]:
    """Liste les liens de paiement et cautions rattachés à une réservation.

    Scope requis : `paiements:read`.
    """
    res_id = _exiger_reservation_id(reservation_uuid)
    return jsonable_encoder([asdict(lien) for lien in lister_liens_paiement_reservation(res_id)])


@router.post("/reservations/{reservation_uuid}/paiements/liens", status_code=201)
def creer_lien_paiement_api(
    reservation_uuid: str,
    corps: LienPaiementCreationIn,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.paiements_write))],
) -> dict:
    """Crée un lien de paiement ou une pré-autorisation (caution) rattaché à une réservation.

    Le montant est exprimé en centimes entiers strictement positifs.
    Scope requis : `paiements:write`.
    """
    res_id = _exiger_reservation_id(reservation_uuid)
    lien = creer_lien_paiement(
        res_id,
        montant_centimes=corps.montant_centimes,
        motif=corps.motif,
        type_operation=corps.type_operation,
        configuration_paiement_id=corps.configuration_paiement_id,
        expire_le=corps.expire_le,
        duree_validite_heures=corps.duree_validite_heures,
        description_client=corps.description_client,
        user_id=None,
    )
    return jsonable_encoder(asdict(lien))


@router.get("/paiements/liens/{lien_uuid}")
def lire_lien_paiement_api(
    lien_uuid: str,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.paiements_read))],
) -> dict:
    """Retourne le détail d'un lien de paiement et ses demandes de remboursement.

    Scope requis : `paiements:read`.
    """
    lien = _exiger_lien(lien_uuid)
    return jsonable_encoder(asdict(lien))


@router.post("/paiements/liens/{lien_uuid}/annuler")
def annuler_lien_paiement_api(
    lien_uuid: str,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.paiements_write))],
) -> dict:
    """Annule un lien de paiement encore payable.

    Scope requis : `paiements:write`.
    """
    lien = _exiger_lien(lien_uuid)
    annule = annuler_lien_paiement(lien.id, user_id=None)
    return jsonable_encoder(asdict(annule))


@router.post("/paiements/liens/{lien_uuid}/envoyer-email")
def envoyer_email_lien_paiement_api(
    lien_uuid: str,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.paiements_write))],
    corps: Annotated[LienPaiementEnvoiEmailIn | None, Body()] = None,
) -> dict:
    """Envoie ou relance un lien de paiement ou une confirmation de paiement par e-mail.

    Si `type_modele` vaut `confirmation_paiement`, envoie le reçu de confirmation sans incrémenter `nb_envois`.
    Scope requis : `paiements:write`.
    """
    corps = corps or LienPaiementEnvoiEmailIn()
    lien = _exiger_lien(lien_uuid)
    if corps.type_modele == TypeModeleEmailPaiement.confirmation_paiement:
        res = envoyer_confirmation_paiement_par_email(
            lien.id,
            email=corps.email,
            sujet=corps.sujet,
            message=corps.message,
            cc=corps.cc,
            user_id=None,
        )
    else:
        res = envoyer_lien_paiement_par_email(
            lien.id,
            email=corps.email,
            sujet=corps.sujet,
            message=corps.message,
            cc=corps.cc,
            type_modele=corps.type_modele,
            user_id=None,
        )
    return jsonable_encoder(
        {
            "lien_uuid": lien.uuid,
            "type_modele": res.type_modele,
            "destinataire": res.destinataire,
            "sujet": res.sujet,
            "nb_envois": res.nb_envois,
            "redirige_staging": res.resultat_envoi.redirige_staging,
            "destinataires_effectifs": list(res.resultat_envoi.destinataires_effectifs),
        }
    )


@router.get("/paiements/liens/{lien_uuid}/qrcode")
def telecharger_qrcode_lien_paiement_api(
    lien_uuid: str,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.paiements_read))],
    scale: Annotated[int, Query(ge=1, le=20, description="Facteur d'échelle du SVG (1 à 20).")] = 5,
) -> Response:
    """Retourne le QR code SVG (`image/svg+xml`) d'un lien de paiement.

    Scope requis : `paiements:read`.
    """
    lien = _exiger_lien(lien_uuid)
    qr = generer_qrcode_lien_svg(lien.id, scale=scale)
    return Response(
        qr.svg.encode("utf-8"),
        media_type="image/svg+xml",
        headers={"Content-Disposition": f'inline; filename="qrcode-paiement-{lien.uuid[:8]}.svg"'},
    )


@router.post("/paiements/liens/{lien_uuid}/capturer")
def capturer_preautorisation_api(
    lien_uuid: str,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.paiements_write))],
    corps: Annotated[PreautorisationCaptureIn | None, Body()] = None,
) -> dict:
    """Capture tout ou partie d'une pré-autorisation (caution) autorisée et crée le règlement.

    Scope requis : `paiements:write`.
    """
    corps = corps or PreautorisationCaptureIn()
    lien = _exiger_lien(lien_uuid)
    capture = capturer_preautorisation(lien.id, montant_centimes=corps.montant_centimes, user_id=None)
    return jsonable_encoder(asdict(capture))


@router.post("/paiements/liens/{lien_uuid}/liberer")
def liberer_preautorisation_api(
    lien_uuid: str,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.paiements_write))],
) -> dict:
    """Libère une pré-autorisation (caution) autorisée sans créer de règlement comptable.

    Scope requis : `paiements:write`.
    """
    lien = _exiger_lien(lien_uuid)
    libere = liberer_preautorisation(lien.id, user_id=None)
    return jsonable_encoder(asdict(libere))


@router.post("/paiements/liens/{lien_uuid}/remboursements", status_code=201)
def proposer_remboursement_api(
    lien_uuid: str,
    corps: RemboursementPropositionIn,
    _: Annotated[ContexteAuthApi, Depends(exiger_scope(ScopeApi.paiements_write))],
) -> dict:
    """Propose un remboursement soumis à validation administrateur (`en_attente_validation`).

    Aucun remboursement n'est exécuté directement via l'API : la demande reste en attente
    de validation par un administrateur actif de l'établissement.
    Scope requis : `paiements:write`.
    """
    lien = _exiger_lien(lien_uuid)
    demande = demander_remboursement(
        lien.id,
        montant_centimes=corps.montant_centimes,
        motif=corps.motif,
        user_id=None,
        forcer_attente_validation=True,
    )
    return jsonable_encoder(asdict(demande))
