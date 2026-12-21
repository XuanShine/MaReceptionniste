"""Interface abstraite et registre des prestataires de paiement (PSP)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any, Protocol

from ma_receptionniste.models import (
    FournisseurPaiement,
    ModeEnvironnementPaiement,
    TypeOperationPaiement,
)


class AccesPaiementAdminRefuse(PermissionError):
    """Accès réservé à l'administrateur actif de l'établissement."""

    def __init__(self, message: str = "Accès réservé à l’administrateur de l’établissement.") -> None:
        super().__init__(message)


class ErreurPaiement(ValueError):
    """Erreur métier générique liée aux paiements en ligne."""


class ConfigurationPaiementInvalide(ErreurPaiement):
    """Paramètres ou clés PSP invalides ou incohérents."""


class ConnexionPSPImpossible(ErreurPaiement):
    """Échec de connexion ou d'authentification auprès du PSP."""

    def __init__(self, message: str, *, code: str = "echoue") -> None:
        super().__init__(message)
        self.code = code


class SignatureWebhookInvalide(ErreurPaiement):
    """Signature ou horodatage de webhook PSP invalide."""


class OperationPSPImpossible(ErreurPaiement):
    """Opération de paiement, capture, libération ou remboursement refusée par le PSP."""

    def __init__(self, message: str, *, code: str = "echoue") -> None:
        super().__init__(message)
        self.code = code


class TypeEvenementPSP(StrEnum):
    encaissement_reussi = "encaissement_reussi"
    preautorisation_autorisee = "preautorisation_autorisee"
    preautorisation_liberee = "preautorisation_liberee"
    paiement_echoue = "paiement_echoue"
    remboursement_effectue = "remboursement_effectue"
    litige_cree = "litige_cree"
    litige_ferme = "litige_ferme"
    ignore = "ignore"


@dataclass(frozen=True)
class IdentifiantsPSP:
    fournisseur: FournisseurPaiement
    mode_environnement: ModeEnvironnementPaiement
    cle_secrete: str
    cle_publique: str | None = None
    webhook_secret: str | None = None
    options: dict[str, Any] = field(default_factory=dict)

    def __repr__(self) -> str:
        secrete = "***" if self.cle_secrete else ""
        webhook = "***" if self.webhook_secret else None
        return (
            f"IdentifiantsPSP(fournisseur={self.fournisseur!r}, "
            f"mode_environnement={self.mode_environnement!r}, "
            f"cle_secrete={secrete!r}, "
            f"cle_publique={self.cle_publique!r}, "
            f"webhook_secret={webhook!r}, "
            f"options={self.options!r})"
        )


@dataclass(frozen=True)
class ResultatTestConnexionPSP:
    ok: bool
    identifiant_compte: str | None
    nom_compte: str | None
    mode_live: bool
    detail: str


@dataclass(frozen=True)
class RequeteSessionPaiement:
    lien_uuid: str
    hotel_id: int
    reservation_id: int
    lien_id: int
    montant_centimes: int
    devise: str
    type_operation: TypeOperationPaiement
    motif: str
    description_client: str | None
    nom_hotel: str
    email_client: str | None
    url_succes: str
    url_annulation: str
    idempotency_key: str


@dataclass(frozen=True)
class SessionPaiementPSP:
    session_id: str
    url_redirection: str
    payment_intent_id: str | None = None
    expire_le: datetime | None = None


@dataclass(frozen=True)
class ResultatCapturePSP:
    payment_intent_id: str
    charge_id: str | None
    montant_capture_centimes: int
    statut: str


@dataclass(frozen=True)
class ResultatLiberationPSP:
    payment_intent_id: str
    statut: str


@dataclass(frozen=True)
class ResultatRemboursementPSP:
    refund_id: str
    payment_intent_id: str | None
    charge_id: str | None
    montant_centimes: int
    statut: str


@dataclass(frozen=True)
class DetailRemboursementWebhook:
    refund_id: str
    montant_centimes: int
    statut: str
    motif: str | None = None


@dataclass(frozen=True)
class EvenementPSPNormalise:
    psp_event_id: str
    type_brut: str
    type_normalise: TypeEvenementPSP
    session_id: str | None = None
    payment_intent_id: str | None = None
    charge_id: str | None = None
    montant_centimes: int | None = None
    montant_rembourse_total_centimes: int | None = None
    devise: str | None = None
    capture_expire_le: datetime | None = None
    metadata: dict[str, str] = field(default_factory=dict)
    motif_echec: str | None = None
    remboursements: tuple[DetailRemboursementWebhook, ...] = ()


class AdaptateurPSP(Protocol):
    fournisseur: FournisseurPaiement

    def valider_cles(
        self,
        mode_environnement: ModeEnvironnementPaiement,
        cle_secrete: str,
        *,
        cle_publique: str | None = None,
        webhook_secret: str | None = None,
    ) -> None: ...

    def tester_connexion(self, identifiants: IdentifiantsPSP) -> ResultatTestConnexionPSP: ...

    def creer_session_paiement(
        self,
        identifiants: IdentifiantsPSP,
        requete: RequeteSessionPaiement,
    ) -> SessionPaiementPSP: ...

    def recuperer_session(self, identifiants: IdentifiantsPSP, session_id: str) -> dict[str, Any]: ...

    def capturer_preautorisation(
        self,
        identifiants: IdentifiantsPSP,
        payment_intent_id: str,
        montant_centimes: int | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> ResultatCapturePSP: ...

    def liberer_preautorisation(
        self,
        identifiants: IdentifiantsPSP,
        payment_intent_id: str,
        *,
        idempotency_key: str | None = None,
    ) -> ResultatLiberationPSP: ...

    def creer_remboursement(
        self,
        identifiants: IdentifiantsPSP,
        payment_intent_id: str,
        montant_centimes: int,
        *,
        motif: str | None = None,
        idempotency_key: str | None = None,
    ) -> ResultatRemboursementPSP: ...

    def verifier_et_parser_webhook(
        self,
        payload_brut: bytes,
        headers: Mapping[str, str],
        webhook_secret: str,
        *,
        tolerance_secondes: int = 300,
        maintenant: float | None = None,
    ) -> EvenementPSPNormalise: ...


_REGISTRE_ADAPTATEURS: dict[FournisseurPaiement, AdaptateurPSP] = {}


def enregistrer_adaptateur(adaptateur: AdaptateurPSP) -> None:
    """Enregistre un adaptateur PSP par fournisseur."""
    _REGISTRE_ADAPTATEURS[adaptateur.fournisseur] = adaptateur


def obtenir_adaptateur(fournisseur: FournisseurPaiement | str) -> AdaptateurPSP:
    """Retourne l'adaptateur enregistré pour un fournisseur donné."""
    try:
        cle = fournisseur if isinstance(fournisseur, FournisseurPaiement) else FournisseurPaiement(fournisseur)
    except ValueError as erreur:
        raise ConfigurationPaiementInvalide(f"Fournisseur de paiement non pris en charge : {fournisseur}") from erreur
    adaptateur = _REGISTRE_ADAPTATEURS.get(cle)
    if adaptateur is None:
        raise ConfigurationPaiementInvalide(f"Aucun adaptateur disponible pour le fournisseur : {cle.value}")
    return adaptateur


def fournisseurs_disponibles() -> tuple[FournisseurPaiement, ...]:
    """Liste les fournisseurs PSP actuellement enregistrés."""
    return tuple(_REGISTRE_ADAPTATEURS.keys())
