"""Moteur métier des liens de paiement, pré-autorisations, remboursements et webhooks PSP."""

from __future__ import annotations

import hashlib
import logging
import secrets
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from ma_receptionniste.auth import adhesion_utilisateur, current_user
from ma_receptionniste.cache_redis import verrou_distribue
from ma_receptionniste.chiffrement import dechiffrer_secret, est_staging
from ma_receptionniste.db import get_session, get_session_globale
from ma_receptionniste.envoi_email import ErreurConfigurationEmail, url_publique_application
from ma_receptionniste.erreurs_pg import est_violation_unicite
from ma_receptionniste.facturation import format_euros
from ma_receptionniste.models import (
    LIBELLES_MODES_PAR_DEFAUT,
    Client,
    ConfigurationPaiement,
    DemandeRemboursement,
    EvenementWebhookPaiement,
    FournisseurPaiement,
    Historique,
    Hotel,
    IdentiteFacturation,
    LienPaiement,
    ModeEnvironnementPaiement,
    ModePaiement,
    NotificationPaiement,
    Reglement,
    Reservation,
    RoleNotificationPaiement,
    RouteLienPaiement,
    Sejour,
    SourceRemboursement,
    StatutDemandeRemboursement,
    StatutLienPaiement,
    StatutWebhookPaiement,
    TypeNotificationPaiement,
    TypeOperationPaiement,
    User,
)
from ma_receptionniste.paiements.base import (
    AccesPaiementAdminRefuse,
    ConfigurationPaiementInvalide,
    DetailRemboursementWebhook,
    ErreurPaiement,
    OperationPSPImpossible,
    RequeteSessionPaiement,
    SignatureWebhookInvalide,
    TypeEvenementPSP,
    obtenir_adaptateur,
)
from ma_receptionniste.paiements.configurations import charger_identifiants_psp
from ma_receptionniste.tenant import exiger_hotel_id

_LOGGER = logging.getLogger(__name__)

MONTANT_MAX_LIEN_CENTIMES = 100_000_000
DUREE_VALIDITE_DEFAUT_HEURES = 72
DUREE_VALIDITE_MAX_HEURES = 365 * 24
_LONGUEUR_MAX_MOTIF_LIEN = 255
_LONGUEUR_MAX_DESCRIPTION = 1000
_LONGUEUR_MAX_MOTIF_REMBOURSEMENT = 500
_LONGUEUR_MAX_ERREUR = 500

_STATUTS_PAYABLES = frozenset(
    {
        StatutLienPaiement.en_attente,
        StatutLienPaiement.en_cours,
        StatutLienPaiement.echoue,
    }
)
_STATUTS_REMBOURSABLES = frozenset(
    {
        StatutLienPaiement.paye,
        StatutLienPaiement.partiellement_rembourse,
    }
)
_STATUTS_DEMANDE_BLOQUANTS = frozenset(
    {
        StatutDemandeRemboursement.en_attente_validation,
        StatutDemandeRemboursement.en_cours,
    }
)
_STATUTS_REFUND_WEBHOOK_VALIDES = frozenset({"", "succeeded", "pending"})

_ABONNES_NOTIFICATIONS: list[Callable[[int, NotificationPaiement], None]] = []


@dataclass(frozen=True)
class ResumeDemandeRemboursement:
    id: int
    uuid: str
    lien_paiement_id: int
    reservation_id: int
    montant_centimes: int
    motif: str
    source: SourceRemboursement
    statut: StatutDemandeRemboursement
    propose_par_user_id: int | None
    propose_par_nom: str | None
    propose_le: datetime
    valide_par_user_id: int | None
    valide_par_nom: str | None
    valide_le: datetime | None
    commentaire_validation: str | None
    psp_refund_id: str | None
    reglement_id: int | None
    derniere_erreur: str | None


@dataclass(frozen=True)
class ResumeLienPaiement:
    id: int
    uuid: str
    reservation_id: int
    configuration_paiement_id: int
    configuration_nom: str
    mode_environnement: ModeEnvironnementPaiement
    fournisseur: FournisseurPaiement
    jeton_public: str
    url_publique: str
    type_operation: TypeOperationPaiement
    statut: StatutLienPaiement
    montant_demande_centimes: int
    montant_encaisse_centimes: int
    montant_rembourse_centimes: int
    montant_remboursable_centimes: int
    devise: str
    motif: str
    description_client: str | None
    expire_le: datetime
    psp_session_id: str | None
    psp_payment_intent_id: str | None
    psp_charge_id: str | None
    psp_capture_expire_le: datetime | None
    reglement_id: int | None
    cree_par_nom: str | None
    cree_le: datetime
    ouvert_le: datetime | None
    dernier_envoi_le: datetime | None
    nb_envois: int
    dernier_destinataire_email: str | None
    autorise_le: datetime | None
    paye_le: datetime | None
    annule_le: datetime | None
    derniere_erreur: str | None
    demandes_remboursement: tuple[ResumeDemandeRemboursement, ...] = ()


@dataclass(frozen=True)
class ContextePublicLienPaiement:
    jeton_public: str
    nom_hotel: str
    est_test: bool
    fournisseur: FournisseurPaiement
    type_operation: TypeOperationPaiement
    statut: StatutLienPaiement
    montant_demande_centimes: int
    montant_encaisse_centimes: int
    devise: str
    motif: str
    description_client: str | None
    periode_sejour: str | None
    expire_le: datetime
    est_payable: bool
    derniere_erreur: str | None = None


def enregistrer_ecoute_notification_paiement(callback: Callable[[int, NotificationPaiement], None]) -> None:
    """Enregistre un abonné appelé après commit lors de la création d'une notification de paiement."""
    if callback not in _ABONNES_NOTIFICATIONS:
        _ABONNES_NOTIFICATIONS.append(callback)


def _detacher_notifications(session: Session, notifications: list[NotificationPaiement]) -> None:
    """Hydrate puis détache les notifications après commit pour publication hors session."""
    for notif in notifications:
        session.refresh(notif)
        session.expunge(notif)


def _publier_notifications(hotel_id: int, notifications: list[NotificationPaiement]) -> None:
    if not notifications or not _ABONNES_NOTIFICATIONS:
        return
    for notif in notifications:
        for callback in list(_ABONNES_NOTIFICATIONS):
            with suppress(Exception):
                callback(hotel_id, notif)


def _norm_dt(valeur: datetime | None) -> datetime | None:
    if valeur is None:
        return None
    if valeur.tzinfo is None:
        return valeur.replace(tzinfo=UTC)
    return valeur.astimezone(UTC)


def _tronquer(texte: str | None, limite: int = _LONGUEUR_MAX_ERREUR) -> str:
    propre = " ".join((texte or "").splitlines()).strip()
    if len(propre) <= limite:
        return propre
    return propre[: limite - 1] + "…"


def _norm_fournisseur(valeur: FournisseurPaiement | str) -> FournisseurPaiement:
    return valeur if isinstance(valeur, FournisseurPaiement) else FournisseurPaiement(valeur)


def _norm_mode_env(valeur: ModeEnvironnementPaiement | str) -> ModeEnvironnementPaiement:
    return valeur if isinstance(valeur, ModeEnvironnementPaiement) else ModeEnvironnementPaiement(valeur)


def _norm_type_operation(valeur: TypeOperationPaiement | str) -> TypeOperationPaiement:
    try:
        return valeur if isinstance(valeur, TypeOperationPaiement) else TypeOperationPaiement(valeur)
    except ValueError as erreur:
        raise ErreurPaiement(f"Type d’opération invalide : {valeur}") from erreur


def _norm_statut_lien(valeur: StatutLienPaiement | str) -> StatutLienPaiement:
    return valeur if isinstance(valeur, StatutLienPaiement) else StatutLienPaiement(valeur)


def _norm_statut_demande(valeur: StatutDemandeRemboursement | str) -> StatutDemandeRemboursement:
    return valeur if isinstance(valeur, StatutDemandeRemboursement) else StatutDemandeRemboursement(valeur)


def _norm_source_remb(valeur: SourceRemboursement | str) -> SourceRemboursement:
    return valeur if isinstance(valeur, SourceRemboursement) else SourceRemboursement(valeur)


def _norm_statut_webhook(valeur: StatutWebhookPaiement | str) -> StatutWebhookPaiement:
    return valeur if isinstance(valeur, StatutWebhookPaiement) else StatutWebhookPaiement(valeur)


def hash_jeton_public(jeton_public: str) -> str:
    """Retourne l'empreinte SHA-256 hexadécimale d'un jeton public de lien de paiement."""
    return hashlib.sha256(jeton_public.encode("utf-8")).hexdigest()


def construire_url_publique_lien(jeton_public: str) -> str:
    """Construit l'URL publique du lien de paiement (fallback relatif si l'URL de base n'est pas configurée)."""
    try:
        base = url_publique_application()
    except ErreurConfigurationEmail:
        return f"/p/{jeton_public}"
    return f"{base}/p/{jeton_public}"


def _construire_urls_retour_psp(jeton_public: str) -> tuple[str, str]:
    base = url_publique_application()
    url_succes = f"{base}/p/{jeton_public}/retour?session_id={{CHECKOUT_SESSION_ID}}"
    url_annulation = f"{base}/p/{jeton_public}/annule"
    return url_succes, url_annulation


def resoudre_hotel_par_jeton(jeton_public: str) -> int | None:
    """Résout hotel_id depuis la table globale de routage public si l'hôtel est actif."""
    propre = (jeton_public or "").strip()
    if not propre or len(propre) > 128:
        return None
    jeton_hash = hash_jeton_public(propre)
    with get_session_globale() as session_g:
        ligne = session_g.exec(
            select(RouteLienPaiement.hotel_id)
            .join(Hotel, Hotel.id == RouteLienPaiement.hotel_id)
            .where(RouteLienPaiement.jeton_hash == jeton_hash, Hotel.actif.is_(True))
        ).first()
        return int(ligne) if ligne is not None else None


def _resoudre_hotel_par_uuid(hotel_uuid: str) -> int | None:
    propre = (hotel_uuid or "").strip()
    if not propre:
        return None
    with get_session_globale() as session_g:
        ligne = session_g.exec(
            select(Hotel.id).where(Hotel.uuid == propre, Hotel.actif.is_(True))
        ).first()
        return int(ligne) if ligne is not None else None


def _utilisateur_courant_id_optionnel() -> int | None:
    try:
        user = current_user()
    except RuntimeError:
        return None
    return user.id if user is not None and user.actif else None


def _utilisateur_est_admin(user_id: int | None, hotel_id: int) -> bool:
    if user_id is None:
        return False
    with get_session_globale() as session_g:
        user = session_g.get(User, user_id)
        if user is None or not user.actif:
            return False
    adhesion = adhesion_utilisateur(user_id, hotel_id)
    return adhesion is not None and adhesion.actif and adhesion.est_admin


def _resoudre_admin_validation(user_id: int | None, hotel_id: int) -> int:
    cible_id = _utilisateur_courant_id_optionnel() if user_id is None else user_id
    if not _utilisateur_est_admin(cible_id, hotel_id):
        raise AccesPaiementAdminRefuse()
    assert cible_id is not None
    return cible_id


def _statut_effectif(lien: LienPaiement, maintenant: datetime | None = None) -> StatutLienPaiement:
    statut = _norm_statut_lien(lien.statut)
    instant = maintenant or datetime.now(UTC)
    expire_le = _norm_dt(lien.expire_le)
    if statut in _STATUTS_PAYABLES and expire_le is not None and expire_le <= instant:
        return StatutLienPaiement.expire
    return statut


def _libelle_mode_paiement(session: Session, hotel_id: int, code: str) -> str:
    mode = session.get(ModePaiement, (hotel_id, code))
    if mode is not None:
        return mode.libelle
    return LIBELLES_MODES_PAR_DEFAUT.get(code, code)


def _enregistrer_reglement_et_historique(
    session: Session,
    *,
    reservation_id: int,
    mode_code: str,
    montant_centimes: int,
    user_id: int | None,
    description: str,
) -> Reglement:
    maintenant = datetime.now(UTC)
    reglement = Reglement(
        reservation_id=reservation_id,
        mode=mode_code,
        montant_centimes=montant_centimes,
        date=maintenant,
    )
    session.add(reglement)
    session.flush()
    session.add(
        Historique(
            reservation_id=reservation_id,
            user_id=user_id,
            description=description,
            date=maintenant,
        )
    )
    session.flush()
    return reglement


def _creer_notification(
    session: Session,
    *,
    type_notification: TypeNotificationPaiement,
    destinataire_role: RoleNotificationPaiement,
    titre: str,
    message: str,
    reservation_id: int | None = None,
    lien_paiement_id: int | None = None,
    demande_remboursement_id: int | None = None,
    montant_centimes: int | None = None,
) -> NotificationPaiement:
    notif = NotificationPaiement(
        type_notification=type_notification,
        destinataire_role=destinataire_role,
        reservation_id=reservation_id,
        lien_paiement_id=lien_paiement_id,
        demande_remboursement_id=demande_remboursement_id,
        titre=_tronquer(titre, 160),
        message=_tronquer(message, 500),
        montant_centimes=montant_centimes,
        cree_le=datetime.now(UTC),
    )
    session.add(notif)
    session.flush()
    return notif


def _montant_demandes_bloquantes(session: Session, lien_id: int) -> int:
    demandes = session.exec(
        select(DemandeRemboursement.montant_centimes, DemandeRemboursement.statut).where(
            DemandeRemboursement.lien_paiement_id == lien_id
        )
    ).all()
    return sum(
        int(montant)
        for montant, statut in demandes
        if _norm_statut_demande(statut) in _STATUTS_DEMANDE_BLOQUANTS
    )


def _montant_disponible_remboursement(session: Session, lien: LienPaiement) -> int:
    if lien.id is None:
        return 0
    bloques = _montant_demandes_bloquantes(session, lien.id)
    return max(int(lien.montant_encaisse_centimes) - int(lien.montant_rembourse_centimes) - bloques, 0)


def _charger_noms_utilisateurs(user_ids: set[int]) -> dict[int, str]:
    if not user_ids:
        return {}
    with get_session_globale() as session_g:
        return {
            int(uid): nom
            for uid, nom in session_g.exec(select(User.id, User.nom).where(User.id.in_(user_ids))).all()
            if uid is not None
        }


def _construire_resumes_demandes(
    demandes: list[DemandeRemboursement],
    noms_users: dict[int, str],
) -> list[ResumeDemandeRemboursement]:
    resultat: list[ResumeDemandeRemboursement] = []
    for d in demandes:
        assert d.id is not None
        resultat.append(
            ResumeDemandeRemboursement(
                id=d.id,
                uuid=d.uuid,
                lien_paiement_id=d.lien_paiement_id,
                reservation_id=d.reservation_id,
                montant_centimes=d.montant_centimes,
                motif=d.motif,
                source=_norm_source_remb(d.source),
                statut=_norm_statut_demande(d.statut),
                propose_par_user_id=d.propose_par_user_id,
                propose_par_nom=noms_users.get(d.propose_par_user_id) if d.propose_par_user_id is not None else None,
                propose_le=_norm_dt(d.propose_le) or datetime.now(UTC),
                valide_par_user_id=d.valide_par_user_id,
                valide_par_nom=noms_users.get(d.valide_par_user_id) if d.valide_par_user_id is not None else None,
                valide_le=_norm_dt(d.valide_le),
                commentaire_validation=d.commentaire_validation,
                psp_refund_id=d.psp_refund_id,
                reglement_id=d.reglement_id,
                derniere_erreur=d.derniere_erreur,
            )
        )
    return resultat


def _construire_resumes_liens(session: Session, liens: list[LienPaiement]) -> list[ResumeLienPaiement]:
    if not liens:
        return []
    lien_ids = [lien.id for lien in liens if lien.id is not None]
    cfg_ids = {lien.configuration_paiement_id for lien in liens}
    configs = {
        cfg.id: cfg
        for cfg in session.exec(select(ConfigurationPaiement).where(ConfigurationPaiement.id.in_(cfg_ids))).all()
        if cfg.id is not None
    }
    demandes_toutes = list(
        session.exec(
            select(DemandeRemboursement)
            .where(DemandeRemboursement.lien_paiement_id.in_(lien_ids))
            .order_by(DemandeRemboursement.propose_le.desc(), DemandeRemboursement.id.desc())
        ).all()
    )
    user_ids: set[int] = set()
    for lien in liens:
        if lien.cree_par_user_id is not None:
            user_ids.add(lien.cree_par_user_id)
    for d in demandes_toutes:
        if d.propose_par_user_id is not None:
            user_ids.add(d.propose_par_user_id)
        if d.valide_par_user_id is not None:
            user_ids.add(d.valide_par_user_id)
    noms_users = _charger_noms_utilisateurs(user_ids)

    demandes_par_lien: dict[int, list[ResumeDemandeRemboursement]] = {}
    for resume_d in _construire_resumes_demandes(demandes_toutes, noms_users):
        demandes_par_lien.setdefault(resume_d.lien_paiement_id, []).append(resume_d)

    maintenant = datetime.now(UTC)
    resumes: list[ResumeLienPaiement] = []
    for lien in liens:
        assert lien.id is not None
        cfg = configs.get(lien.configuration_paiement_id)
        demandes_lien = demandes_par_lien.get(lien.id, [])
        bloques = sum(d.montant_centimes for d in demandes_lien if d.statut in _STATUTS_DEMANDE_BLOQUANTS)
        remboursable = max(int(lien.montant_encaisse_centimes) - int(lien.montant_rembourse_centimes) - bloques, 0)
        resumes.append(
            ResumeLienPaiement(
                id=lien.id,
                uuid=lien.uuid,
                reservation_id=lien.reservation_id,
                configuration_paiement_id=lien.configuration_paiement_id,
                configuration_nom=cfg.nom if cfg is not None else "Configuration supprimée",
                mode_environnement=(
                    _norm_mode_env(cfg.mode_environnement)
                    if cfg is not None
                    else ModeEnvironnementPaiement.test
                ),
                fournisseur=_norm_fournisseur(lien.fournisseur),
                jeton_public=lien.jeton_public,
                url_publique=construire_url_publique_lien(lien.jeton_public),
                type_operation=_norm_type_operation(lien.type_operation),
                statut=_statut_effectif(lien, maintenant),
                montant_demande_centimes=lien.montant_demande_centimes,
                montant_encaisse_centimes=lien.montant_encaisse_centimes,
                montant_rembourse_centimes=lien.montant_rembourse_centimes,
                montant_remboursable_centimes=remboursable,
                devise=lien.devise,
                motif=lien.motif,
                description_client=lien.description_client,
                expire_le=_norm_dt(lien.expire_le) or maintenant,
                psp_session_id=lien.psp_session_id,
                psp_payment_intent_id=lien.psp_payment_intent_id,
                psp_charge_id=lien.psp_charge_id,
                psp_capture_expire_le=_norm_dt(lien.psp_capture_expire_le),
                reglement_id=lien.reglement_id,
                cree_par_nom=noms_users.get(lien.cree_par_user_id) if lien.cree_par_user_id is not None else None,
                cree_le=_norm_dt(lien.cree_le) or maintenant,
                ouvert_le=_norm_dt(lien.ouvert_le),
                dernier_envoi_le=_norm_dt(lien.dernier_envoi_le),
                nb_envois=lien.nb_envois,
                dernier_destinataire_email=lien.dernier_destinataire_email,
                autorise_le=_norm_dt(lien.autorise_le),
                paye_le=_norm_dt(lien.paye_le),
                annule_le=_norm_dt(lien.annule_le),
                derniere_erreur=lien.derniere_erreur,
                demandes_remboursement=tuple(demandes_lien),
            )
        )
    return resumes


def _verifier_garde_fou_staging_config(config: ConfigurationPaiement) -> None:
    if est_staging() and _norm_mode_env(config.mode_environnement) == ModeEnvironnementPaiement.production:
        raise ConfigurationPaiementInvalide(
            "Le mode Production est interdit en environnement de pré-production (staging)."
        )


def _selectionner_configuration_active(
    session: Session,
    hotel_id: int,
    configuration_paiement_id: int | None,
) -> ConfigurationPaiement:
    if configuration_paiement_id is not None:
        config = session.get(ConfigurationPaiement, configuration_paiement_id)
        if config is None:
            raise ConfigurationPaiementInvalide("Configuration de paiement introuvable.")
        if not config.actif:
            raise ConfigurationPaiementInvalide("La configuration de paiement sélectionnée est désactivée.")
        _verifier_garde_fou_staging_config(config)
        return config

    config = session.exec(
        select(ConfigurationPaiement)
        .where(
            ConfigurationPaiement.hotel_id == hotel_id,
            ConfigurationPaiement.actif.is_(True),
        )
        .order_by(ConfigurationPaiement.par_defaut.desc(), ConfigurationPaiement.id.asc())
    ).first()
    if config is None:
        raise ConfigurationPaiementInvalide("Aucun prestataire de paiement actif n’est configuré pour cet hôtel.")
    _verifier_garde_fou_staging_config(config)
    return config


def _valider_expiration(expire_le: datetime | None, duree_validite_heures: int, maintenant: datetime) -> datetime:
    if expire_le is not None:
        cible = _norm_dt(expire_le)
        assert cible is not None
        if cible <= maintenant:
            raise ErreurPaiement("La date d’expiration doit être postérieure à maintenant.")
        if cible > maintenant + timedelta(hours=DUREE_VALIDITE_MAX_HEURES):
            raise ErreurPaiement("La durée de validité d’un lien ne peut pas dépasser un an.")
        return cible
    if not (1 <= int(duree_validite_heures) <= DUREE_VALIDITE_MAX_HEURES):
        raise ErreurPaiement(
            f"La durée de validité doit être comprise entre 1 et {DUREE_VALIDITE_MAX_HEURES} heures."
        )
    return maintenant + timedelta(hours=int(duree_validite_heures))


def creer_lien_paiement(
    reservation_id: int,
    *,
    montant_centimes: int,
    motif: str,
    type_operation: TypeOperationPaiement | str = TypeOperationPaiement.encaissement,
    configuration_paiement_id: int | None = None,
    expire_le: datetime | None = None,
    duree_validite_heures: int = DUREE_VALIDITE_DEFAUT_HEURES,
    description_client: str | None = None,
    user_id: int | None = None,
    hotel_id: int | None = None,
) -> ResumeLienPaiement:
    """Crée un lien de paiement rattaché à une réservation et sa route publique globale."""
    hid = exiger_hotel_id() if hotel_id is None else int(hotel_id)
    if isinstance(montant_centimes, bool) or not isinstance(montant_centimes, int) or montant_centimes <= 0:
        raise ErreurPaiement("Le montant du lien doit être strictement positif.")
    if montant_centimes > MONTANT_MAX_LIEN_CENTIMES:
        raise ErreurPaiement("Le montant du lien dépasse le plafond autorisé.")

    motif_propre = " ".join((motif or "").splitlines()).strip()
    if not motif_propre:
        raise ErreurPaiement("Le motif du paiement est obligatoire.")
    if len(motif_propre) > _LONGUEUR_MAX_MOTIF_LIEN:
        raise ErreurPaiement(f"Le motif ne peut pas dépasser {_LONGUEUR_MAX_MOTIF_LIEN} caractères.")

    desc_propre = (description_client or "").strip() or None
    if desc_propre is not None and len(desc_propre) > _LONGUEUR_MAX_DESCRIPTION:
        raise ErreurPaiement(f"La description client ne peut pas dépasser {_LONGUEUR_MAX_DESCRIPTION} caractères.")

    type_op = _norm_type_operation(type_operation)
    maintenant = datetime.now(UTC)
    date_exp = _valider_expiration(expire_le, duree_validite_heures, maintenant)

    with get_session_globale() as session_g:
        hotel = session_g.get(Hotel, hid)
        devise = (hotel.devise if hotel is not None and hotel.devise else "EUR").upper()

    jeton_public = secrets.token_urlsafe(18)
    jeton_hash = hash_jeton_public(jeton_public)
    libelle_op = "de caution (pré-autorisation)" if type_op == TypeOperationPaiement.preautorisation else "de paiement"

    with get_session(hid) as session:
        reservation = session.get(Reservation, reservation_id)
        if reservation is None:
            raise ErreurPaiement("Réservation introuvable.")
        config = _selectionner_configuration_active(session, hid, configuration_paiement_id)
        assert config.id is not None

        lien = LienPaiement(
            hotel_id=hid,
            reservation_id=reservation_id,
            configuration_paiement_id=config.id,
            jeton_public=jeton_public,
            fournisseur=_norm_fournisseur(config.fournisseur),
            type_operation=type_op,
            statut=StatutLienPaiement.en_attente,
            montant_demande_centimes=montant_centimes,
            devise=devise,
            motif=motif_propre,
            description_client=desc_propre,
            expire_le=date_exp,
            cree_par_user_id=user_id,
            cree_le=maintenant,
        )
        session.add(lien)
        session.flush()
        session.add(
            Historique(
                reservation_id=reservation_id,
                user_id=user_id,
                description=f"Lien {libelle_op} créé : {format_euros(montant_centimes)} — {motif_propre}",
                date=maintenant,
            )
        )
        session.commit()
        session.refresh(lien)
        lien_id = lien.id

    try:
        with get_session_globale() as session_g:
            session_g.add(RouteLienPaiement(jeton_hash=jeton_hash, hotel_id=hid, cree_le=maintenant))
            session_g.commit()
    except Exception:
        with get_session(hid) as session:
            a_supprimer = session.get(LienPaiement, lien_id)
            if a_supprimer is not None:
                session.delete(a_supprimer)
                session.commit()
        raise

    with get_session(hid) as session:
        lien_recharge = session.get(LienPaiement, lien_id)
        assert lien_recharge is not None
        return _construire_resumes_liens(session, [lien_recharge])[0]


def lister_liens_paiement_reservation(
    reservation_id: int,
    *,
    hotel_id: int | None = None,
) -> list[ResumeLienPaiement]:
    hid = exiger_hotel_id() if hotel_id is None else int(hotel_id)
    with get_session(hid) as session:
        liens = list(
            session.exec(
                select(LienPaiement)
                .where(LienPaiement.reservation_id == reservation_id)
                .order_by(LienPaiement.cree_le.desc(), LienPaiement.id.desc())
            ).all()
        )
        return _construire_resumes_liens(session, liens)


def lire_lien_paiement(lien_id: int, *, hotel_id: int | None = None) -> ResumeLienPaiement | None:
    hid = exiger_hotel_id() if hotel_id is None else int(hotel_id)
    with get_session(hid) as session:
        lien = session.get(LienPaiement, lien_id)
        if lien is None:
            return None
        return _construire_resumes_liens(session, [lien])[0]


def lire_lien_paiement_par_uuid(lien_uuid: str, *, hotel_id: int | None = None) -> ResumeLienPaiement | None:
    hid = exiger_hotel_id() if hotel_id is None else int(hotel_id)
    with get_session(hid) as session:
        lien = session.exec(select(LienPaiement).where(LienPaiement.uuid == lien_uuid)).first()
        if lien is None:
            return None
        return _construire_resumes_liens(session, [lien])[0]


def annuler_lien_paiement(
    lien_id: int,
    *,
    user_id: int | None = None,
    hotel_id: int | None = None,
) -> ResumeLienPaiement:
    hid = exiger_hotel_id() if hotel_id is None else int(hotel_id)
    maintenant = datetime.now(UTC)
    with get_session(hid) as session:
        lien = session.exec(select(LienPaiement).where(LienPaiement.id == lien_id).with_for_update()).first()
        if lien is None:
            raise ErreurPaiement("Lien de paiement introuvable.")
        statut = _statut_effectif(lien, maintenant)
        if statut == StatutLienPaiement.expire:
            lien.statut = StatutLienPaiement.expire
            session.add(lien)
            session.commit()
            raise ErreurPaiement("Ce lien de paiement est déjà expiré.")
        if statut not in _STATUTS_PAYABLES:
            raise ErreurPaiement("Seul un lien en attente, en cours ou échoué peut être annulé.")
        lien.statut = StatutLienPaiement.annule
        lien.annule_le = maintenant
        session.add(lien)
        session.add(
            Historique(
                reservation_id=lien.reservation_id,
                user_id=user_id,
                description=f"Lien de paiement annulé : {format_euros(lien.montant_demande_centimes)} — {lien.motif}",
                date=maintenant,
            )
        )
        session.commit()
        session.refresh(lien)
        return _construire_resumes_liens(session, [lien])[0]


def _periode_sejour_formatee(session: Session, reservation_id: int) -> str | None:
    sejours = session.exec(
        select(Sejour.date_debut, Sejour.date_fin).where(Sejour.reservation_id == reservation_id)
    ).all()
    if not sejours:
        return None
    debut = min(s[0] for s in sejours)
    fin = max(s[1] for s in sejours)
    return f"{debut:%d/%m/%Y} – {fin:%d/%m/%Y}"


def lire_contexte_public_lien(
    jeton_public: str,
    *,
    marquer_ouvert: bool = True,
) -> ContextePublicLienPaiement | None:
    """Charge la vue publique minimale d'un lien (zéro donnée personnelle client)."""
    hotel_id = resoudre_hotel_par_jeton(jeton_public)
    if hotel_id is None:
        return None
    maintenant = datetime.now(UTC)

    with get_session_globale() as session_g:
        hotel = session_g.get(Hotel, hotel_id)
        nom_hotel_fallback = hotel.nom if hotel is not None else "Établissement"

    with get_session(hotel_id) as session:
        lien = session.exec(select(LienPaiement).where(LienPaiement.jeton_public == jeton_public)).first()
        if lien is None:
            return None
        config = session.get(ConfigurationPaiement, lien.configuration_paiement_id)
        identite = session.get(IdentiteFacturation, hotel_id)
        nom_hotel = (
            identite.nom_commercial.strip()
            if identite is not None and identite.nom_commercial and identite.nom_commercial.strip()
            else nom_hotel_fallback
        )
        periode = _periode_sejour_formatee(session, lien.reservation_id)
        statut = _statut_effectif(lien, maintenant)
        modifie = False
        if statut == StatutLienPaiement.expire and _norm_statut_lien(lien.statut) != StatutLienPaiement.expire:
            lien.statut = StatutLienPaiement.expire
            modifie = True
        config_active = bool(config is not None and config.actif)
        est_payable = statut in _STATUTS_PAYABLES and config_active
        if marquer_ouvert and est_payable and lien.ouvert_le is None:
            lien.ouvert_le = maintenant
            modifie = True
        if modifie:
            session.add(lien)
            session.commit()

        est_test = (
            _norm_mode_env(config.mode_environnement) == ModeEnvironnementPaiement.test
            if config is not None
            else False
        )
        return ContextePublicLienPaiement(
            jeton_public=lien.jeton_public,
            nom_hotel=nom_hotel,
            est_test=est_test,
            fournisseur=_norm_fournisseur(lien.fournisseur),
            type_operation=_norm_type_operation(lien.type_operation),
            statut=statut,
            montant_demande_centimes=lien.montant_demande_centimes,
            montant_encaisse_centimes=lien.montant_encaisse_centimes,
            devise=lien.devise,
            motif=lien.motif,
            description_client=lien.description_client,
            periode_sejour=periode,
            expire_le=_norm_dt(lien.expire_le) or maintenant,
            est_payable=est_payable,
            derniere_erreur=lien.derniere_erreur if statut == StatutLienPaiement.echoue else None,
        )


def demarrer_session_paiement_publique(jeton_public: str) -> str:
    """Crée une session Checkout PSP à la volée sous verrou distribué et retourne son URL."""
    hotel_id = resoudre_hotel_par_jeton(jeton_public)
    if hotel_id is None:
        raise ErreurPaiement("Lien de paiement introuvable.")

    cle_verrou = f"paiement:session:{hotel_id}:{hash_jeton_public(jeton_public)[:16]}"
    with verrou_distribue(cle_verrou, ttl_secondes=30, attente_max=10.0):
        maintenant = datetime.now(UTC)
        with get_session_globale() as session_g:
            hotel = session_g.get(Hotel, hotel_id)
            nom_hotel_fallback = hotel.nom if hotel is not None else "Établissement"

        with get_session(hotel_id) as session:
            lien = session.exec(
                select(LienPaiement).where(LienPaiement.jeton_public == jeton_public).with_for_update()
            ).first()
            if lien is None:
                raise ErreurPaiement("Lien de paiement introuvable.")
            statut = _statut_effectif(lien, maintenant)
            if statut == StatutLienPaiement.expire:
                lien.statut = StatutLienPaiement.expire
                session.add(lien)
                session.commit()
                raise ErreurPaiement("Ce lien de paiement a expiré.")
            if statut not in _STATUTS_PAYABLES:
                raise ErreurPaiement("Ce lien de paiement n’est plus payable.")

            config = session.get(ConfigurationPaiement, lien.configuration_paiement_id)
            if config is None or not config.actif:
                raise ConfigurationPaiementInvalide("Le prestataire de paiement associé n’est plus actif.")
            _verifier_garde_fou_staging_config(config)

            reservation = session.get(Reservation, lien.reservation_id)
            email_client: str | None = None
            if reservation is not None:
                if reservation.email_occupant and reservation.email_occupant.strip():
                    email_client = reservation.email_occupant.strip()
                elif reservation.client_id is not None:
                    client = session.get(Client, reservation.client_id)
                    if client is not None and client.email and client.email.strip():
                        email_client = client.email.strip()

            identite = session.get(IdentiteFacturation, hotel_id)
            nom_hotel = (
                identite.nom_commercial.strip()
                if identite is not None and identite.nom_commercial and identite.nom_commercial.strip()
                else nom_hotel_fallback
            )
            fournisseur = _norm_fournisseur(config.fournisseur)
            identifiants = charger_identifiants_psp(config)
            assert lien.id is not None
            url_succes, url_annulation = _construire_urls_retour_psp(jeton_public)
            requete = RequeteSessionPaiement(
                lien_uuid=lien.uuid,
                hotel_id=hotel_id,
                reservation_id=lien.reservation_id,
                lien_id=lien.id,
                montant_centimes=lien.montant_demande_centimes,
                devise=lien.devise,
                type_operation=_norm_type_operation(lien.type_operation),
                motif=lien.motif,
                description_client=lien.description_client,
                nom_hotel=nom_hotel,
                email_client=email_client,
                url_succes=url_succes,
                url_annulation=url_annulation,
                idempotency_key=f"sess-{lien.uuid}-{uuid4().hex[:12]}",
            )
            lien_id = lien.id

        adaptateur = obtenir_adaptateur(fournisseur)
        session_psp = adaptateur.creer_session_paiement(identifiants, requete)

        with get_session(hotel_id) as session:
            lien = session.exec(select(LienPaiement).where(LienPaiement.id == lien_id).with_for_update()).first()
            if lien is None:
                raise ErreurPaiement("Lien de paiement introuvable.")
            statut_apres = _statut_effectif(lien, datetime.now(UTC))
            if statut_apres not in _STATUTS_PAYABLES:
                raise ErreurPaiement("Ce lien de paiement a changé d’état pendant le lancement.")
            lien.psp_session_id = session_psp.session_id
            if session_psp.payment_intent_id:
                lien.psp_payment_intent_id = session_psp.payment_intent_id
            lien.statut = StatutLienPaiement.en_cours
            if lien.ouvert_le is None:
                lien.ouvert_le = datetime.now(UTC)
            lien.derniere_erreur = None
            session.add(lien)
            session.commit()

        return session_psp.url_redirection


def _confirmer_encaissement_en_session(
    session: Session,
    hotel_id: int,
    lien: LienPaiement,
    config: ConfigurationPaiement | None,
    *,
    montant_centimes: int | None,
    payment_intent_id: str | None = None,
    charge_id: str | None = None,
    user_id: int | None = None,
    source_libelle: str = "en ligne",
    emettre_notification: bool = True,
) -> tuple[list[NotificationPaiement], bool]:
    notifications: list[NotificationPaiement] = []
    maintenant = datetime.now(UTC)
    if payment_intent_id and not lien.psp_payment_intent_id:
        lien.psp_payment_intent_id = payment_intent_id
    if charge_id:
        lien.psp_charge_id = charge_id

    statut_actuel = _norm_statut_lien(lien.statut)
    if lien.reglement_id is not None:
        if statut_actuel in _STATUTS_PAYABLES or statut_actuel == StatutLienPaiement.autorise:
            lien.statut = StatutLienPaiement.paye
            if lien.paye_le is None:
                lien.paye_le = maintenant
            lien.derniere_erreur = None
            session.add(lien)
        return notifications, False

    montant_final = (
        int(montant_centimes)
        if montant_centimes and montant_centimes > 0
        else lien.montant_demande_centimes
    )
    mode_code = config.mode_paiement_code if config is not None else "carte"
    libelle_mode = _libelle_mode_paiement(session, hotel_id, mode_code)
    reglement = _enregistrer_reglement_et_historique(
        session,
        reservation_id=lien.reservation_id,
        mode_code=mode_code,
        montant_centimes=montant_final,
        user_id=user_id,
        description=(
            f"Paiement {source_libelle} reçu ({libelle_mode}) : {format_euros(montant_final)} — {lien.motif}"
        ),
    )
    lien.reglement_id = reglement.id
    lien.montant_encaisse_centimes = montant_final
    lien.statut = StatutLienPaiement.paye
    lien.paye_le = maintenant
    lien.derniere_erreur = None
    session.add(lien)

    if emettre_notification:
        notifications.append(
            _creer_notification(
                session,
                type_notification=TypeNotificationPaiement.paiement_recu,
                destinataire_role=RoleNotificationPaiement.tous,
                titre="Paiement en ligne reçu",
                message=f"{format_euros(montant_final)} — {lien.motif}",
                reservation_id=lien.reservation_id,
                lien_paiement_id=lien.id,
                montant_centimes=montant_final,
            )
        )
    return notifications, True


def _confirmer_preautorisation_en_session(
    session: Session,
    lien: LienPaiement,
    *,
    payment_intent_id: str | None = None,
    charge_id: str | None = None,
    capture_expire_le: datetime | None = None,
) -> list[NotificationPaiement]:
    notifications: list[NotificationPaiement] = []
    maintenant = datetime.now(UTC)
    if payment_intent_id and not lien.psp_payment_intent_id:
        lien.psp_payment_intent_id = payment_intent_id
    if charge_id:
        lien.psp_charge_id = charge_id
    if capture_expire_le is not None:
        lien.psp_capture_expire_le = capture_expire_le

    statut_actuel = _norm_statut_lien(lien.statut)
    if statut_actuel not in _STATUTS_PAYABLES:
        session.add(lien)
        return notifications

    lien.statut = StatutLienPaiement.autorise
    lien.autorise_le = maintenant
    lien.derniere_erreur = None
    session.add(lien)
    session.add(
        Historique(
            reservation_id=lien.reservation_id,
            user_id=None,
            description=(
                f"Caution pré-autorisée (non débitée) : {format_euros(lien.montant_demande_centimes)} — {lien.motif}"
            ),
            date=maintenant,
        )
    )
    notifications.append(
        _creer_notification(
            session,
            type_notification=TypeNotificationPaiement.preautorisation_recue,
            destinataire_role=RoleNotificationPaiement.tous,
            titre="Caution pré-autorisée",
            message=f"{format_euros(lien.montant_demande_centimes)} — {lien.motif}",
            reservation_id=lien.reservation_id,
            lien_paiement_id=lien.id,
            montant_centimes=lien.montant_demande_centimes,
        )
    )
    return notifications


def reconcilier_retour_public(
    jeton_public: str,
    session_id: str | None = None,
) -> ContextePublicLienPaiement | None:
    """Réconcilie de façon best-effort et idempotente le retour client depuis le PSP."""
    hotel_id = resoudre_hotel_par_jeton(jeton_public)
    if hotel_id is None:
        return None

    session_a_verifier: str | None = None
    fournisseur: FournisseurPaiement | None = None
    identifiants = None
    lien_id: int | None = None

    with get_session(hotel_id) as session:
        lien = session.exec(select(LienPaiement).where(LienPaiement.jeton_public == jeton_public)).first()
        if lien is None:
            return None
        statut = _statut_effectif(lien)
        if statut in _STATUTS_PAYABLES and lien.psp_session_id:
            if session_id and session_id != lien.psp_session_id:
                session_a_verifier = None
            else:
                config = session.get(ConfigurationPaiement, lien.configuration_paiement_id)
                if config is not None and config.actif:
                    with suppress(Exception):
                        fournisseur = _norm_fournisseur(config.fournisseur)
                        identifiants = charger_identifiants_psp(config)
                        session_a_verifier = lien.psp_session_id
                        lien_id = lien.id

    if session_a_verifier and fournisseur is not None and identifiants is not None and lien_id is not None:
        try:
            adaptateur = obtenir_adaptateur(fournisseur)
            donnees = adaptateur.recuperer_session(identifiants, session_a_verifier)
        except Exception:
            _LOGGER.warning("Réconciliation retour PSP impossible pour lien_id=%s", lien_id, exc_info=True)
            donnees = None

        if isinstance(donnees, dict):
            pi_obj = donnees.get("payment_intent")
            pi_id = pi_obj.get("id") if isinstance(pi_obj, dict) else pi_obj
            pi_statut = str(pi_obj.get("status") or "").lower() if isinstance(pi_obj, dict) else ""
            charge_id = pi_obj.get("latest_charge") if isinstance(pi_obj, dict) else None
            if isinstance(charge_id, dict):
                charge_id = charge_id.get("id")
            payment_status = str(donnees.get("payment_status") or "").lower()
            amount_total = donnees.get("amount_total")
            amount_capturable = pi_obj.get("amount_capturable") if isinstance(pi_obj, dict) else None

            notifications: list[NotificationPaiement] = []
            encaissement_cree = False
            with get_session(hotel_id) as session:
                lien = session.exec(select(LienPaiement).where(LienPaiement.id == lien_id).with_for_update()).first()
                if lien is not None:
                    config = session.get(ConfigurationPaiement, lien.configuration_paiement_id)
                    if payment_status == "paid" or pi_statut == "succeeded":
                        notifications, encaissement_cree = _confirmer_encaissement_en_session(
                            session,
                            hotel_id,
                            lien,
                            config,
                            montant_centimes=amount_total if isinstance(amount_total, int) else None,
                            payment_intent_id=pi_id if isinstance(pi_id, str) else None,
                            charge_id=charge_id if isinstance(charge_id, str) else None,
                        )
                        session.commit()
                        _detacher_notifications(session, notifications)
                    elif (
                        pi_statut == "requires_capture"
                        and isinstance(amount_capturable, int)
                        and amount_capturable > 0
                    ):
                        notifications = _confirmer_preautorisation_en_session(
                            session,
                            lien,
                            payment_intent_id=pi_id if isinstance(pi_id, str) else None,
                            charge_id=charge_id if isinstance(charge_id, str) else None,
                        )
                        session.commit()
                        _detacher_notifications(session, notifications)
            _publier_notifications(hotel_id, notifications)
            if encaissement_cree:
                from ma_receptionniste.paiements.partage import tenter_envoi_confirmation_paiement_auto

                tenter_envoi_confirmation_paiement_auto(hotel_id, lien_id)

    return lire_contexte_public_lien(jeton_public, marquer_ouvert=False)


def _retrouver_lien_webhook(
    session: Session,
    *,
    metadata: Mapping[str, str],
    session_id: str | None,
    payment_intent_id: str | None,
    charge_id: str | None,
) -> LienPaiement | None:
    lien_uuid = (metadata.get("lien_uuid") or "").strip()
    if lien_uuid:
        lien = session.exec(select(LienPaiement).where(LienPaiement.uuid == lien_uuid).with_for_update()).first()
        if lien is not None:
            return lien
    if session_id:
        lien = session.exec(
            select(LienPaiement).where(LienPaiement.psp_session_id == session_id).with_for_update()
        ).first()
        if lien is not None:
            return lien
    if payment_intent_id:
        lien = session.exec(
            select(LienPaiement).where(LienPaiement.psp_payment_intent_id == payment_intent_id).with_for_update()
        ).first()
        if lien is not None:
            return lien
    if charge_id:
        lien = session.exec(
            select(LienPaiement).where(LienPaiement.psp_charge_id == charge_id).with_for_update()
        ).first()
        if lien is not None:
            return lien
    return None


def _recalculer_etat_remboursement_lien(session: Session, lien: LienPaiement) -> None:
    if lien.id is None:
        return
    demandes = session.exec(
        select(DemandeRemboursement.montant_centimes, DemandeRemboursement.statut).where(
            DemandeRemboursement.lien_paiement_id == lien.id
        )
    ).all()
    total_rembourse = sum(
        int(montant)
        for montant, statut in demandes
        if _norm_statut_demande(statut) == StatutDemandeRemboursement.executee
    )
    lien.montant_rembourse_centimes = total_rembourse
    if _norm_statut_lien(lien.statut) != StatutLienPaiement.conteste and total_rembourse > 0:
        if lien.montant_encaisse_centimes > 0 and total_rembourse >= lien.montant_encaisse_centimes:
            lien.statut = StatutLienPaiement.rembourse
        else:
            lien.statut = StatutLienPaiement.partiellement_rembourse
    session.add(lien)


def _appliquer_remboursements_webhook(
    session: Session,
    hotel_id: int,
    lien: LienPaiement,
    config: ConfigurationPaiement,
    *,
    psp_event_id: str,
    details: tuple[DetailRemboursementWebhook, ...],
    montant_rembourse_total_centimes: int | None,
) -> tuple[list[NotificationPaiement], str]:
    notifications: list[NotificationPaiement] = []
    maintenant = datetime.now(UTC)
    libelle_mode = _libelle_mode_paiement(session, hotel_id, config.mode_paiement_code)
    nb_nouveaux = 0

    entrees = list(details)
    if not entrees and montant_rembourse_total_centimes is not None:
        deja_execute = int(lien.montant_rembourse_centimes)
        delta = int(montant_rembourse_total_centimes) - deja_execute
        if delta > 0:
            entrees = [
                DetailRemboursementWebhook(
                    refund_id=f"evt:{psp_event_id}",
                    montant_centimes=delta,
                    statut="succeeded",
                    motif="Remboursement externe synchronisé",
                )
            ]

    for item in entrees:
        if (item.statut or "").strip().lower() not in _STATUTS_REFUND_WEBHOOK_VALIDES:
            continue
        if item.montant_centimes <= 0:
            continue
        existante = session.exec(
            select(DemandeRemboursement)
            .where(DemandeRemboursement.psp_refund_id == item.refund_id)
            .with_for_update()
        ).first()
        if existante is not None:
            if _norm_statut_demande(existante.statut) == StatutDemandeRemboursement.executee:
                continue
            existante.statut = StatutDemandeRemboursement.executee
            existante.valide_le = existante.valide_le or maintenant
            if existante.reglement_id is None:
                reglement = _enregistrer_reglement_et_historique(
                    session,
                    reservation_id=lien.reservation_id,
                    mode_code=config.mode_paiement_code,
                    montant_centimes=-item.montant_centimes,
                    user_id=existante.valide_par_user_id,
                    description=(
                        f"Remboursement en ligne exécuté ({libelle_mode}) : "
                        f"{format_euros(-item.montant_centimes)} — {existante.motif}"
                    ),
                )
                existante.reglement_id = reglement.id
            session.add(existante)
            nb_nouveaux += 1
            continue

        motif_externe = _tronquer(
            item.motif or "Remboursement effectué depuis le prestataire",
            _LONGUEUR_MAX_MOTIF_REMBOURSEMENT,
        )
        reglement = _enregistrer_reglement_et_historique(
            session,
            reservation_id=lien.reservation_id,
            mode_code=config.mode_paiement_code,
            montant_centimes=-item.montant_centimes,
            user_id=None,
            description=(
                f"Remboursement externe synchronisé ({libelle_mode}) : "
                f"{format_euros(-item.montant_centimes)} — {motif_externe}"
            ),
        )
        demande = DemandeRemboursement(
            hotel_id=hotel_id,
            lien_paiement_id=lien.id,
            reservation_id=lien.reservation_id,
            montant_centimes=item.montant_centimes,
            motif=motif_externe,
            source=SourceRemboursement.externe_psp,
            statut=StatutDemandeRemboursement.executee,
            propose_le=maintenant,
            valide_le=maintenant,
            psp_refund_id=item.refund_id,
            reglement_id=reglement.id,
        )
        session.add(demande)
        session.flush()
        notifications.append(
            _creer_notification(
                session,
                type_notification=TypeNotificationPaiement.remboursement_externe,
                destinataire_role=RoleNotificationPaiement.tous,
                titre="Remboursement externe détecté",
                message=f"{format_euros(item.montant_centimes)} — {motif_externe}",
                reservation_id=lien.reservation_id,
                lien_paiement_id=lien.id,
                demande_remboursement_id=demande.id,
                montant_centimes=item.montant_centimes,
            )
        )
        nb_nouveaux += 1

    _recalculer_etat_remboursement_lien(session, lien)
    resume = (
        f"{nb_nouveaux} remboursement(s) synchronisé(s)"
        if nb_nouveaux
        else "Remboursement déjà enregistré"
    )
    return notifications, resume


def traiter_webhook_psp(
    fournisseur: FournisseurPaiement | str,
    hotel_uuid: str,
    config_uuid: str,
    payload_brut: bytes,
    headers: Mapping[str, str],
    *,
    maintenant: float | None = None,
) -> dict[str, Any]:
    """Vérifie la signature, assure l'idempotence et applique un événement webhook PSP sous RLS."""
    try:
        fournisseur_norm = _norm_fournisseur(fournisseur)
    except ValueError as erreur:
        raise ConfigurationPaiementInvalide(f"Fournisseur de paiement non pris en charge : {fournisseur}") from erreur
    adaptateur = obtenir_adaptateur(fournisseur_norm)

    hotel_id = _resoudre_hotel_par_uuid(hotel_uuid)
    if hotel_id is None:
        raise ConfigurationPaiementInvalide("Établissement introuvable.")

    with get_session(hotel_id) as session:
        config = session.exec(
            select(ConfigurationPaiement).where(
                ConfigurationPaiement.uuid == config_uuid,
                ConfigurationPaiement.fournisseur == fournisseur_norm.value,
            )
        ).first()
        if config is None:
            raise ConfigurationPaiementInvalide("Configuration de paiement introuvable.")
        if not config.webhook_secret_chiffre:
            raise SignatureWebhookInvalide("Secret webhook non configuré pour cette configuration.")
        webhook_secret = dechiffrer_secret(config.webhook_secret_chiffre)
        config_id = config.id
        assert config_id is not None

    evt = adaptateur.verifier_et_parser_webhook(
        payload_brut,
        headers,
        webhook_secret,
        maintenant=maintenant,
    )

    instant = datetime.now(UTC)
    evt_db_id: int | None = None
    with get_session(hotel_id) as session:
        nouveau_evt = EvenementWebhookPaiement(
            hotel_id=hotel_id,
            configuration_paiement_id=config_id,
            fournisseur=fournisseur_norm,
            psp_event_id=evt.psp_event_id,
            type_evenement=evt.type_brut,
            statut_traitement=StatutWebhookPaiement.recu,
            recu_le=instant,
        )
        session.add(nouveau_evt)
        try:
            session.commit()
            evt_db_id = nouveau_evt.id
        except IntegrityError as erreur:
            session.rollback()
            if not est_violation_unicite(erreur):
                raise
            existant = session.exec(
                select(EvenementWebhookPaiement).where(
                    EvenementWebhookPaiement.fournisseur == fournisseur_norm.value,
                    EvenementWebhookPaiement.psp_event_id == evt.psp_event_id,
                )
            ).first()
            if existant is None:
                raise
            statut_existant = _norm_statut_webhook(existant.statut_traitement)
            if statut_existant in {StatutWebhookPaiement.traite, StatutWebhookPaiement.ignore}:
                return {"statut": "deja_traite", "event_id": evt.psp_event_id}
            evt_db_id = existant.id

    notifications: list[NotificationPaiement] = []
    encaissement_cree = False
    lien_confirme_id: int | None = None
    try:
        with get_session(hotel_id) as session:
            config = session.get(ConfigurationPaiement, config_id)
            evt_db = session.get(EvenementWebhookPaiement, evt_db_id)
            assert evt_db is not None
            if config is not None:
                config.dernier_webhook_le = instant
                session.add(config)

            lien = _retrouver_lien_webhook(
                session,
                metadata=evt.metadata,
                session_id=evt.session_id,
                payment_intent_id=evt.payment_intent_id,
                charge_id=evt.charge_id,
            )
            if lien is None or evt.type_normalise == TypeEvenementPSP.ignore:
                evt_db.statut_traitement = StatutWebhookPaiement.ignore
                evt_db.traite_le = instant
                evt_db.lien_paiement_id = lien.id if lien is not None else None
                evt_db.resume = "Lien introuvable" if lien is None else f"Événement ignoré ({evt.type_brut})"
                session.add(evt_db)
                session.commit()
                return {"statut": "ignore", "event_id": evt.psp_event_id}

            assert config is not None
            resume = evt.type_brut
            if evt.type_normalise == TypeEvenementPSP.encaissement_reussi:
                notifications, encaissement_cree = _confirmer_encaissement_en_session(
                    session,
                    hotel_id,
                    lien,
                    config,
                    montant_centimes=evt.montant_centimes,
                    payment_intent_id=evt.payment_intent_id,
                    charge_id=evt.charge_id,
                )
                if encaissement_cree:
                    lien_confirme_id = lien.id
                resume = f"Encaissement confirmé ({format_euros(lien.montant_encaisse_centimes)})"
            elif evt.type_normalise == TypeEvenementPSP.preautorisation_autorisee:
                notifications = _confirmer_preautorisation_en_session(
                    session,
                    lien,
                    payment_intent_id=evt.payment_intent_id,
                    charge_id=evt.charge_id,
                    capture_expire_le=evt.capture_expire_le,
                )
                resume = "Pré-autorisation confirmée"
            elif evt.type_normalise == TypeEvenementPSP.preautorisation_liberee:
                statut_lien = _norm_statut_lien(lien.statut)
                type_op = _norm_type_operation(lien.type_operation)
                if type_op == TypeOperationPaiement.preautorisation and statut_lien in {
                    StatutLienPaiement.autorise,
                    StatutLienPaiement.en_cours,
                }:
                    lien.statut = StatutLienPaiement.libere
                    session.add(lien)
                    session.add(
                        Historique(
                            reservation_id=lien.reservation_id,
                            user_id=None,
                            description=(
                                f"Caution libérée : {format_euros(lien.montant_demande_centimes)} — {lien.motif}"
                            ),
                            date=instant,
                        )
                    )
                    resume = "Pré-autorisation libérée"
                else:
                    resume = "Annulation ignorée (état non éligible)"
            elif evt.type_normalise == TypeEvenementPSP.paiement_echoue:
                statut_lien = _norm_statut_lien(lien.statut)
                if statut_lien in {StatutLienPaiement.en_attente, StatutLienPaiement.en_cours}:
                    lien.statut = StatutLienPaiement.echoue
                    lien.derniere_erreur = _tronquer(evt.motif_echec or "Paiement refusé")
                    session.add(lien)
                    session.add(
                        Historique(
                            reservation_id=lien.reservation_id,
                            user_id=None,
                            description=f"Échec du paiement en ligne : {lien.motif} ({lien.derniere_erreur})",
                            date=instant,
                        )
                    )
                    notifications.append(
                        _creer_notification(
                            session,
                            type_notification=TypeNotificationPaiement.echec_paiement,
                            destinataire_role=RoleNotificationPaiement.tous,
                            titre="Échec de paiement en ligne",
                            message=f"{lien.motif} — {lien.derniere_erreur}",
                            reservation_id=lien.reservation_id,
                            lien_paiement_id=lien.id,
                            montant_centimes=lien.montant_demande_centimes,
                        )
                    )
                    resume = "Échec de paiement enregistré"
                else:
                    resume = "Échec ignoré (lien déjà traité)"
            elif evt.type_normalise == TypeEvenementPSP.remboursement_effectue:
                notifications, resume = _appliquer_remboursements_webhook(
                    session,
                    hotel_id,
                    lien,
                    config,
                    psp_event_id=evt.psp_event_id,
                    details=evt.remboursements,
                    montant_rembourse_total_centimes=evt.montant_rembourse_total_centimes,
                )
            elif evt.type_normalise == TypeEvenementPSP.litige_cree:
                lien.statut = StatutLienPaiement.conteste
                lien.derniere_erreur = _tronquer(evt.motif_echec or "Litige ouvert chez le prestataire")
                session.add(lien)
                session.add(
                    Historique(
                        reservation_id=lien.reservation_id,
                        user_id=None,
                        description=f"Litige (chargeback) ouvert : {lien.motif} ({lien.derniere_erreur})",
                        date=instant,
                    )
                )
                notifications.append(
                    _creer_notification(
                        session,
                        type_notification=TypeNotificationPaiement.litige_ouvert,
                        destinataire_role=RoleNotificationPaiement.tous,
                        titre="Litige bancaire ouvert",
                        message=(
                            f"{format_euros(evt.montant_centimes or lien.montant_encaisse_centimes)} — {lien.motif}"
                        ),
                        reservation_id=lien.reservation_id,
                        lien_paiement_id=lien.id,
                        montant_centimes=evt.montant_centimes or lien.montant_encaisse_centimes,
                    )
                )
                resume = "Litige ouvert"
            elif evt.type_normalise == TypeEvenementPSP.litige_ferme:
                detail_statut = evt.motif_echec or "clôturé"
                session.add(
                    Historique(
                        reservation_id=lien.reservation_id,
                        user_id=None,
                        description=f"Litige bancaire clôturé ({detail_statut}) : {lien.motif}",
                        date=instant,
                    )
                )
                resume = f"Litige clôturé ({detail_statut})"

            evt_db.statut_traitement = StatutWebhookPaiement.traite
            evt_db.traite_le = instant
            evt_db.lien_paiement_id = lien.id
            evt_db.resume = _tronquer(resume)
            evt_db.erreur = None
            session.add(evt_db)
            session.commit()
            _detacher_notifications(session, notifications)
    except Exception as erreur:
        with get_session(hotel_id) as session:
            evt_db = session.get(EvenementWebhookPaiement, evt_db_id)
            if evt_db is not None:
                evt_db.statut_traitement = StatutWebhookPaiement.erreur
                evt_db.erreur = _tronquer(str(erreur))
                evt_db.traite_le = datetime.now(UTC)
                session.add(evt_db)
                session.commit()
        raise

    _publier_notifications(hotel_id, notifications)
    if encaissement_cree and lien_confirme_id is not None:
        from ma_receptionniste.paiements.partage import tenter_envoi_confirmation_paiement_auto

        tenter_envoi_confirmation_paiement_auto(hotel_id, lien_confirme_id)
    return {"statut": "traite", "event_id": evt.psp_event_id, "type": evt.type_normalise.value}


def capturer_preautorisation(
    lien_id: int,
    *,
    montant_centimes: int | None = None,
    user_id: int | None = None,
    hotel_id: int | None = None,
) -> ResumeLienPaiement:
    """Capture tout ou partie d'une pré-autorisation (caution) et crée le règlement correspondant."""
    hid = exiger_hotel_id() if hotel_id is None else int(hotel_id)
    with verrou_distribue(f"paiement:lien:{hid}:{lien_id}", ttl_secondes=30, attente_max=10.0):
        with get_session(hid) as session:
            lien = session.exec(select(LienPaiement).where(LienPaiement.id == lien_id).with_for_update()).first()
            if lien is None:
                raise ErreurPaiement("Lien de paiement introuvable.")
            if _norm_type_operation(lien.type_operation) != TypeOperationPaiement.preautorisation:
                raise ErreurPaiement("Ce lien n’est pas une pré-autorisation.")
            if _norm_statut_lien(lien.statut) != StatutLienPaiement.autorise:
                raise ErreurPaiement("Seule une pré-autorisation au statut autorisé peut être capturée.")
            if not lien.psp_payment_intent_id:
                raise ErreurPaiement("Référence PSP manquante pour capturer cette caution.")
            cible = lien.montant_demande_centimes if montant_centimes is None else int(montant_centimes)
            if cible <= 0 or cible > lien.montant_demande_centimes:
                raise ErreurPaiement("Le montant à capturer doit être compris entre 0,01 € et le montant autorisé.")
            config = session.get(ConfigurationPaiement, lien.configuration_paiement_id)
            if config is None:
                raise ConfigurationPaiementInvalide("Configuration de paiement introuvable.")
            identifiants = charger_identifiants_psp(config)
            fournisseur = _norm_fournisseur(config.fournisseur)
            pi_id = lien.psp_payment_intent_id
            lien_uuid = lien.uuid

        adaptateur = obtenir_adaptateur(fournisseur)
        resultat = adaptateur.capturer_preautorisation(
            identifiants,
            pi_id,
            montant_centimes=cible,
            idempotency_key=f"capture-{lien_uuid}-{cible}",
        )

        with get_session(hid) as session:
            lien = session.exec(select(LienPaiement).where(LienPaiement.id == lien_id).with_for_update()).first()
            if lien is None:
                raise ErreurPaiement("Lien de paiement introuvable.")
            config = session.get(ConfigurationPaiement, lien.configuration_paiement_id)
            notifications, encaissement_cree = _confirmer_encaissement_en_session(
                session,
                hid,
                lien,
                config,
                montant_centimes=resultat.montant_capture_centimes,
                payment_intent_id=resultat.payment_intent_id,
                charge_id=resultat.charge_id,
                user_id=user_id,
                source_libelle="capturé (caution)",
                emettre_notification=False,
            )
            session.commit()
            _detacher_notifications(session, notifications)
            session.refresh(lien)
            resume = _construire_resumes_liens(session, [lien])[0]
        _publier_notifications(hid, notifications)
        if encaissement_cree:
            from ma_receptionniste.paiements.partage import tenter_envoi_confirmation_paiement_auto

            tenter_envoi_confirmation_paiement_auto(hid, lien_id)
        return resume


def liberer_preautorisation(
    lien_id: int,
    *,
    user_id: int | None = None,
    hotel_id: int | None = None,
) -> ResumeLienPaiement:
    """Libère une pré-autorisation (caution) sans créer de règlement comptable."""
    hid = exiger_hotel_id() if hotel_id is None else int(hotel_id)
    with verrou_distribue(f"paiement:lien:{hid}:{lien_id}", ttl_secondes=30, attente_max=10.0):
        with get_session(hid) as session:
            lien = session.exec(select(LienPaiement).where(LienPaiement.id == lien_id).with_for_update()).first()
            if lien is None:
                raise ErreurPaiement("Lien de paiement introuvable.")
            if _norm_type_operation(lien.type_operation) != TypeOperationPaiement.preautorisation:
                raise ErreurPaiement("Ce lien n’est pas une pré-autorisation.")
            if _norm_statut_lien(lien.statut) != StatutLienPaiement.autorise:
                raise ErreurPaiement("Seule une pré-autorisation au statut autorisé peut être libérée.")
            if not lien.psp_payment_intent_id:
                raise ErreurPaiement("Référence PSP manquante pour libérer cette caution.")
            config = session.get(ConfigurationPaiement, lien.configuration_paiement_id)
            if config is None:
                raise ConfigurationPaiementInvalide("Configuration de paiement introuvable.")
            identifiants = charger_identifiants_psp(config)
            fournisseur = _norm_fournisseur(config.fournisseur)
            pi_id = lien.psp_payment_intent_id
            lien_uuid = lien.uuid

        adaptateur = obtenir_adaptateur(fournisseur)
        adaptateur.liberer_preautorisation(identifiants, pi_id, idempotency_key=f"liberer-{lien_uuid}")

        maintenant = datetime.now(UTC)
        with get_session(hid) as session:
            lien = session.exec(select(LienPaiement).where(LienPaiement.id == lien_id).with_for_update()).first()
            if lien is None:
                raise ErreurPaiement("Lien de paiement introuvable.")
            lien.statut = StatutLienPaiement.libere
            session.add(lien)
            session.add(
                Historique(
                    reservation_id=lien.reservation_id,
                    user_id=user_id,
                    description=f"Caution libérée : {format_euros(lien.montant_demande_centimes)} — {lien.motif}",
                    date=maintenant,
                )
            )
            session.commit()
            session.refresh(lien)
            return _construire_resumes_liens(session, [lien])[0]


def _charger_resume_demande(session: Session, demande: DemandeRemboursement) -> ResumeDemandeRemboursement:
    user_ids: set[int] = set()
    if demande.propose_par_user_id is not None:
        user_ids.add(demande.propose_par_user_id)
    if demande.valide_par_user_id is not None:
        user_ids.add(demande.valide_par_user_id)
    noms = _charger_noms_utilisateurs(user_ids)
    return _construire_resumes_demandes([demande], noms)[0]


def _executer_demande_remboursement(
    hid: int,
    demande_id: int,
    *,
    admin_user_id: int,
    commentaire: str | None = None,
) -> ResumeDemandeRemboursement:
    commentaire_propre = _tronquer(commentaire, _LONGUEUR_MAX_MOTIF_REMBOURSEMENT) if commentaire else None
    maintenant = datetime.now(UTC)
    with verrou_distribue(f"paiement:remb:{hid}:{demande_id}", ttl_secondes=30, attente_max=10.0):
        with get_session(hid) as session:
            demande = session.exec(
                select(DemandeRemboursement).where(DemandeRemboursement.id == demande_id).with_for_update()
            ).first()
            if demande is None:
                raise ErreurPaiement("Demande de remboursement introuvable.")
            statut_demande = _norm_statut_demande(demande.statut)
            if statut_demande not in {
                StatutDemandeRemboursement.en_attente_validation,
                StatutDemandeRemboursement.echouee,
            }:
                raise ErreurPaiement("Cette demande de remboursement ne peut plus être exécutée.")
            lien = session.exec(
                select(LienPaiement).where(LienPaiement.id == demande.lien_paiement_id).with_for_update()
            ).first()
            if lien is None:
                raise ErreurPaiement("Lien de paiement associé introuvable.")
            if _norm_statut_lien(lien.statut) not in _STATUTS_REMBOURSABLES or not lien.psp_payment_intent_id:
                raise ErreurPaiement("Ce paiement n’est plus remboursable en ligne.")

            # Vérifie que le cumul (remboursé + autres demandes en attente/en cours) ne dépasse pas l'encaissé.
            autres_demandes = session.exec(
                select(DemandeRemboursement.montant_centimes, DemandeRemboursement.statut).where(
                    DemandeRemboursement.lien_paiement_id == lien.id,
                    DemandeRemboursement.id != demande.id,
                )
            ).all()
            autres_bloques = sum(
                int(m) for m, st in autres_demandes if _norm_statut_demande(st) in _STATUTS_DEMANDE_BLOQUANTS
            )
            disponible = max(
                int(lien.montant_encaisse_centimes) - int(lien.montant_rembourse_centimes) - autres_bloques,
                0,
            )
            if demande.montant_centimes > disponible:
                raise ErreurPaiement(
                    f"Montant supérieur au solde remboursable disponible ({format_euros(disponible)})."
                )

            config = session.get(ConfigurationPaiement, lien.configuration_paiement_id)
            if config is None:
                raise ConfigurationPaiementInvalide("Configuration de paiement introuvable.")
            identifiants = charger_identifiants_psp(config)
            fournisseur = _norm_fournisseur(config.fournisseur)
            pi_id = lien.psp_payment_intent_id
            montant_remb = demande.montant_centimes
            motif_remb = demande.motif
            demande_uuid = demande.uuid

            demande.statut = StatutDemandeRemboursement.en_cours
            demande.valide_par_user_id = admin_user_id
            demande.valide_le = maintenant
            if commentaire_propre is not None:
                demande.commentaire_validation = commentaire_propre
            demande.derniere_erreur = None
            session.add(demande)
            session.commit()

        adaptateur = obtenir_adaptateur(fournisseur)
        try:
            resultat = adaptateur.creer_remboursement(
                identifiants,
                pi_id,
                montant_remb,
                motif=motif_remb,
                idempotency_key=f"refund-{demande_uuid}",
            )
        except Exception as erreur:
            with get_session(hid) as session:
                demande = session.exec(
                    select(DemandeRemboursement).where(DemandeRemboursement.id == demande_id).with_for_update()
                ).first()
                if demande is not None:
                    demande.statut = StatutDemandeRemboursement.echouee
                    demande.derniere_erreur = _tronquer(str(erreur))
                    session.add(demande)
                    session.commit()
            if isinstance(erreur, OperationPSPImpossible):
                raise
            raise OperationPSPImpossible(_tronquer(str(erreur))) from erreur

        notifications: list[NotificationPaiement] = []
        with get_session(hid) as session:
            demande = session.exec(
                select(DemandeRemboursement).where(DemandeRemboursement.id == demande_id).with_for_update()
            ).first()
            assert demande is not None
            lien = session.exec(
                select(LienPaiement).where(LienPaiement.id == demande.lien_paiement_id).with_for_update()
            ).first()
            assert lien is not None
            config = session.get(ConfigurationPaiement, lien.configuration_paiement_id)
            mode_code = config.mode_paiement_code if config is not None else "carte"
            libelle_mode = _libelle_mode_paiement(session, hid, mode_code)

            demande.statut = StatutDemandeRemboursement.executee
            demande.psp_refund_id = resultat.refund_id
            demande.derniere_erreur = None
            if demande.reglement_id is None:
                reglement = _enregistrer_reglement_et_historique(
                    session,
                    reservation_id=lien.reservation_id,
                    mode_code=mode_code,
                    montant_centimes=-montant_remb,
                    user_id=admin_user_id,
                    description=(
                        f"Remboursement en ligne exécuté ({libelle_mode}) : "
                        f"{format_euros(-montant_remb)} — {demande.motif}"
                    ),
                )
                demande.reglement_id = reglement.id
            session.add(demande)
            session.flush()
            _recalculer_etat_remboursement_lien(session, lien)
            notifications.append(
                _creer_notification(
                    session,
                    type_notification=TypeNotificationPaiement.remboursement_execute,
                    destinataire_role=RoleNotificationPaiement.tous,
                    titre="Remboursement exécuté",
                    message=f"{format_euros(montant_remb)} — {demande.motif}",
                    reservation_id=lien.reservation_id,
                    lien_paiement_id=lien.id,
                    demande_remboursement_id=demande.id,
                    montant_centimes=montant_remb,
                )
            )
            session.commit()
            _detacher_notifications(session, notifications)
            session.refresh(demande)
            resume = _charger_resume_demande(session, demande)

        _publier_notifications(hid, notifications)
        return resume


def demander_remboursement(
    lien_id: int,
    *,
    montant_centimes: int,
    motif: str,
    user_id: int | None = None,
    forcer_attente_validation: bool = False,
    hotel_id: int | None = None,
) -> ResumeDemandeRemboursement:
    """Propose un remboursement (en attente validation admin) ou l'exécute directement pour un admin."""
    hid = exiger_hotel_id() if hotel_id is None else int(hotel_id)
    if isinstance(montant_centimes, bool) or not isinstance(montant_centimes, int) or montant_centimes <= 0:
        raise ErreurPaiement("Le montant du remboursement doit être strictement positif.")
    motif_propre = " ".join((motif or "").splitlines()).strip()
    if not motif_propre:
        raise ErreurPaiement("Le motif du remboursement est obligatoire.")
    if len(motif_propre) > _LONGUEUR_MAX_MOTIF_REMBOURSEMENT:
        raise ErreurPaiement(
            f"Le motif du remboursement ne peut pas dépasser {_LONGUEUR_MAX_MOTIF_REMBOURSEMENT} caractères."
        )

    est_execution_directe = (
        user_id is not None and not forcer_attente_validation and _utilisateur_est_admin(user_id, hid)
    )
    maintenant = datetime.now(UTC)
    notifications: list[NotificationPaiement] = []

    with get_session(hid) as session:
        lien = session.exec(select(LienPaiement).where(LienPaiement.id == lien_id).with_for_update()).first()
        if lien is None:
            raise ErreurPaiement("Lien de paiement introuvable.")
        if _norm_statut_lien(lien.statut) not in _STATUTS_REMBOURSABLES or not lien.psp_payment_intent_id:
            raise ErreurPaiement("Ce paiement n’est pas remboursable en ligne.")
        disponible = _montant_disponible_remboursement(session, lien)
        if montant_centimes > disponible:
            raise ErreurPaiement(
                f"Montant supérieur au solde remboursable disponible ({format_euros(disponible)})."
            )

        demande = DemandeRemboursement(
            hotel_id=hid,
            lien_paiement_id=lien.id,
            reservation_id=lien.reservation_id,
            montant_centimes=montant_centimes,
            motif=motif_propre,
            source=SourceRemboursement.application,
            statut=StatutDemandeRemboursement.en_attente_validation,
            propose_par_user_id=user_id,
            propose_le=maintenant,
        )
        session.add(demande)
        session.flush()
        if not est_execution_directe:
            session.add(
                Historique(
                    reservation_id=lien.reservation_id,
                    user_id=user_id,
                    description=(
                        f"Remboursement proposé (en attente validation admin) : "
                        f"{format_euros(montant_centimes)} — {motif_propre}"
                    ),
                    date=maintenant,
                )
            )
            notifications.append(
                _creer_notification(
                    session,
                    type_notification=TypeNotificationPaiement.remboursement_a_valider,
                    destinataire_role=RoleNotificationPaiement.admin,
                    titre="Remboursement à valider",
                    message=f"{format_euros(montant_centimes)} — {motif_propre}",
                    reservation_id=lien.reservation_id,
                    lien_paiement_id=lien.id,
                    demande_remboursement_id=demande.id,
                    montant_centimes=montant_centimes,
                )
            )
        session.commit()
        _detacher_notifications(session, notifications)
        session.refresh(demande)
        assert demande.id is not None
        demande_id = demande.id
        resume = _charger_resume_demande(session, demande)

    if est_execution_directe:
        assert user_id is not None
        return _executer_demande_remboursement(hid, demande_id, admin_user_id=user_id)

    _publier_notifications(hid, notifications)
    return resume


def valider_demande_remboursement(
    demande_id: int,
    *,
    commentaire: str | None = None,
    user_id: int | None = None,
    hotel_id: int | None = None,
) -> ResumeDemandeRemboursement:
    """Valide et exécute une demande de remboursement en attente (réservé admin)."""
    hid = exiger_hotel_id() if hotel_id is None else int(hotel_id)
    admin_id = _resoudre_admin_validation(user_id, hid)
    return _executer_demande_remboursement(hid, demande_id, admin_user_id=admin_id, commentaire=commentaire)


def refuser_demande_remboursement(
    demande_id: int,
    *,
    commentaire: str | None = None,
    user_id: int | None = None,
    hotel_id: int | None = None,
) -> ResumeDemandeRemboursement:
    """Refuse une demande de remboursement en attente (réservé admin)."""
    hid = exiger_hotel_id() if hotel_id is None else int(hotel_id)
    admin_id = _resoudre_admin_validation(user_id, hid)
    commentaire_propre = _tronquer(commentaire, _LONGUEUR_MAX_MOTIF_REMBOURSEMENT) if commentaire else None
    maintenant = datetime.now(UTC)
    with get_session(hid) as session:
        demande = session.exec(
            select(DemandeRemboursement).where(DemandeRemboursement.id == demande_id).with_for_update()
        ).first()
        if demande is None:
            raise ErreurPaiement("Demande de remboursement introuvable.")
        if _norm_statut_demande(demande.statut) != StatutDemandeRemboursement.en_attente_validation:
            raise ErreurPaiement("Seule une demande en attente de validation peut être refusée.")
        demande.statut = StatutDemandeRemboursement.refusee
        demande.valide_par_user_id = admin_id
        demande.valide_le = maintenant
        demande.commentaire_validation = commentaire_propre
        session.add(demande)
        detail = f" ({commentaire_propre})" if commentaire_propre else ""
        session.add(
            Historique(
                reservation_id=demande.reservation_id,
                user_id=admin_id,
                description=(
                    f"Demande de remboursement refusée : "
                    f"{format_euros(demande.montant_centimes)} — {demande.motif}{detail}"
                ),
                date=maintenant,
            )
        )
        session.commit()
        session.refresh(demande)
        return _charger_resume_demande(session, demande)


def annuler_demande_remboursement(
    demande_id: int,
    *,
    user_id: int | None = None,
    hotel_id: int | None = None,
) -> ResumeDemandeRemboursement:
    """Annule une demande en attente (autorisé pour le proposeur ou un administrateur)."""
    hid = exiger_hotel_id() if hotel_id is None else int(hotel_id)
    acteur_id = _utilisateur_courant_id_optionnel() if user_id is None else user_id
    if acteur_id is None:
        raise AccesPaiementAdminRefuse("Utilisateur authentifié requis pour annuler cette demande.")
    maintenant = datetime.now(UTC)
    with get_session(hid) as session:
        demande = session.exec(
            select(DemandeRemboursement).where(DemandeRemboursement.id == demande_id).with_for_update()
        ).first()
        if demande is None:
            raise ErreurPaiement("Demande de remboursement introuvable.")
        if _norm_statut_demande(demande.statut) != StatutDemandeRemboursement.en_attente_validation:
            raise ErreurPaiement("Seule une demande en attente de validation peut être annulée.")
        if demande.propose_par_user_id != acteur_id and not _utilisateur_est_admin(acteur_id, hid):
            raise AccesPaiementAdminRefuse("Seul l’auteur de la demande ou un administrateur peut l’annuler.")
        demande.statut = StatutDemandeRemboursement.annulee
        session.add(demande)
        session.add(
            Historique(
                reservation_id=demande.reservation_id,
                user_id=acteur_id,
                description=(
                    f"Demande de remboursement annulée : {format_euros(demande.montant_centimes)} — {demande.motif}"
                ),
                date=maintenant,
            )
        )
        session.commit()
        session.refresh(demande)
        return _charger_resume_demande(session, demande)


def lister_demandes_remboursement_en_attente(
    *,
    hotel_id: int | None = None,
) -> list[ResumeDemandeRemboursement]:
    hid = exiger_hotel_id() if hotel_id is None else int(hotel_id)
    with get_session(hid) as session:
        demandes = list(
            session.exec(
                select(DemandeRemboursement)
                .where(DemandeRemboursement.statut == StatutDemandeRemboursement.en_attente_validation.value)
                .order_by(DemandeRemboursement.propose_le.asc(), DemandeRemboursement.id.asc())
            ).all()
        )
        user_ids: set[int] = set()
        for d in demandes:
            if d.propose_par_user_id is not None:
                user_ids.add(d.propose_par_user_id)
            if d.valide_par_user_id is not None:
                user_ids.add(d.valide_par_user_id)
        noms = _charger_noms_utilisateurs(user_ids)
        return _construire_resumes_demandes(demandes, noms)
