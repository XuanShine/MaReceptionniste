"""Logique métier et sécurité de la réinitialisation de mot de passe."""

from __future__ import annotations

import hashlib
import logging
import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from time import time

from sqlalchemy import delete, text
from sqlmodel import Session, select

from ma_receptionniste.auth import MIN_PASSWORD_LENGTH, hash_password, normalize_email
from ma_receptionniste.cache_redis import (
    TentativesBloquees,
    enregistrer_echec_tentatives,
    est_bloque_tentatives,
    publier_desactivation_compte,
    reinitialiser_tentatives,
)
from ma_receptionniste.db import get_session_globale
from ma_receptionniste.envoi_email import (
    ErreurConfigurationEmail,
    ErreurEnvoiEmail,
    construire_url_reinitialisation,
    envoyer_email_confirmation_changement,
    envoyer_email_reinitialisation,
    smtp_est_configure,
)
from ma_receptionniste.models import Hotel, ReinitialisationMotDePasse, User, UtilisateurHotel

_LOGGER = logging.getLogger(__name__)

DUREE_JETON_DEMANDE_SECONDES = 30 * 60
DUREE_JETON_ADMIN_SECONDES = 60 * 60
MAX_PASSWORD_LENGTH = 256
DUREE_RETENTION_PURGE_JOURS = 7

_FENETRE_RATE_LIMIT_SECONDES = 15 * 60
_LIMITE_DEMANDE_IP = 5
_LIMITE_DEMANDE_EMAIL = 3
_LIMITE_VALIDATION_IP = 10
_MESSAGE_BLOCAGE_15_MIN = "Trop de tentatives. Patientez jusqu’à quinze minutes avant de réessayer."
_MOTIF_EMAIL = re.compile(r"[^\s@]+@[^\s@]+\.[^\s@]+")


class ErreurReinitialisation(ValueError):
    """Erreur métier lors de la demande ou validation d'une réinitialisation."""


class JetonReinitialisationInvalide(ErreurReinitialisation):
    def __init__(
        self,
        message: str = "Ce lien de réinitialisation est invalide, a déjà été utilisé ou a expiré.",
    ) -> None:
        super().__init__(message)


class MotDePasseInvalide(ErreurReinitialisation):
    pass


@dataclass(frozen=True)
class InfoJetonReinitialisation:
    user_id: int
    email: str
    nom: str
    expire_le: datetime


@dataclass(frozen=True)
class ResultatEmissionReinitialisation:
    user_id: int
    email: str
    nom: str
    lien: str
    expire_le: datetime
    duree_minutes: int
    email_envoye: bool


def hacher_jeton(jeton: str) -> str:
    return hashlib.sha256(jeton.encode("utf-8")).hexdigest()


def _utc(horodatage: datetime) -> datetime:
    if horodatage.tzinfo is None:
        return horodatage.replace(tzinfo=UTC)
    return horodatage.astimezone(UTC)


def _valider_format_email(email: str) -> str:
    propre = normalize_email(email or "")
    if not propre or len(propre) > 254 or any(c in propre for c in ("\r", "\n")) or not _MOTIF_EMAIL.fullmatch(propre):
        raise ErreurReinitialisation("L'adresse email est invalide.")
    return propre


def valider_nouveau_mot_de_passe(nouveau_mdp: str, confirmation: str | None = None) -> str:
    if not isinstance(nouveau_mdp, str) or len(nouveau_mdp) < MIN_PASSWORD_LENGTH:
        raise MotDePasseInvalide(f"Le mot de passe doit contenir au moins {MIN_PASSWORD_LENGTH} caractères.")
    if len(nouveau_mdp) > MAX_PASSWORD_LENGTH:
        raise MotDePasseInvalide(f"Le mot de passe ne doit pas dépasser {MAX_PASSWORD_LENGTH} caractères.")
    if confirmation is not None and nouveau_mdp != confirmation:
        raise MotDePasseInvalide("Les mots de passe ne correspondent pas.")
    return nouveau_mdp


def _cle_demande_ip(client_ip: str) -> str:
    empreinte = hashlib.sha256((client_ip or "inconnu").encode("utf-8")).hexdigest()
    return f"mdp_reset:req:ip:{empreinte}"


def _cle_demande_email(email: str) -> str:
    empreinte = hashlib.sha256(normalize_email(email).encode("utf-8")).hexdigest()
    return f"mdp_reset:req:email:{empreinte}"


def _cle_validation_ip(client_ip: str) -> str:
    empreinte = hashlib.sha256((client_ip or "inconnu").encode("utf-8")).hexdigest()
    return f"mdp_reset:val:ip:{empreinte}"


def _cles_login_a_reinitialiser(email: str, client_ip: str | None = None) -> list[str]:
    cles = [f"login:email:{hashlib.sha256(normalize_email(email).encode()).hexdigest()}"]
    if client_ip:
        cles.append(f"login:client:{hashlib.sha256(client_ip.encode()).hexdigest()}")
    return cles


def _utilisateur_eligible(session: Session, user: User) -> bool:
    if not user.actif or user.id is None:
        return False
    if user.est_super_admin:
        return True
    adhesion_active = session.exec(
        select(UtilisateurHotel.hotel_id)
        .join(Hotel, Hotel.id == UtilisateurHotel.hotel_id)
        .where(
            UtilisateurHotel.user_id == user.id,
            UtilisateurHotel.actif.is_(True),
            Hotel.actif.is_(True),
        )
    ).first()
    return adhesion_active is not None


def _revoquer_jetons_actifs(
    session: Session, user_id: int, maintenant: datetime, *, sauf_id: int | None = None
) -> None:
    requete = select(ReinitialisationMotDePasse).where(
        ReinitialisationMotDePasse.user_id == user_id,
        ReinitialisationMotDePasse.utilise_le.is_(None),
        ReinitialisationMotDePasse.revoque_le.is_(None),
    )
    if sauf_id is not None:
        requete = requete.where(ReinitialisationMotDePasse.id != sauf_id)
    for ligne in session.exec(requete).all():
        ligne.revoque_le = maintenant


def revoquer_jetons_reinitialisation(session: Session, user_id: int) -> None:
    """Révoque en session tous les jetons de réinitialisation actifs d'un utilisateur."""
    _revoquer_jetons_actifs(session, user_id, datetime.now(UTC))


def _emettre_jeton_en_session(
    session: Session,
    user_id: int,
    *,
    initie_par_user_id: int | None,
    origine: str,
    duree_secondes: int,
) -> tuple[ReinitialisationMotDePasse, str, datetime]:
    session.execute(text("SELECT id FROM utilisateur WHERE id = :uid FOR UPDATE"), {"uid": user_id})
    maintenant = datetime.now(UTC)
    _revoquer_jetons_actifs(session, user_id, maintenant)

    seuil_purge = maintenant - timedelta(days=DUREE_RETENTION_PURGE_JOURS)
    session.execute(delete(ReinitialisationMotDePasse).where(ReinitialisationMotDePasse.expire_le < seuil_purge))

    jeton = secrets.token_urlsafe(32)
    expire_le = maintenant + timedelta(seconds=duree_secondes)
    entree = ReinitialisationMotDePasse(
        user_id=user_id,
        token_hash=hacher_jeton(jeton),
        cree_le=maintenant,
        expire_le=expire_le,
        initie_par_user_id=initie_par_user_id,
        origine=origine,
    )
    session.add(entree)
    lien = construire_url_reinitialisation(jeton)
    return entree, lien, expire_le


def demander_reinitialisation_mot_de_passe(email: str, client_ip: str) -> None:
    """Enregistre une demande autonome et envoie le lien si le compte est actif."""
    adresse = _valider_format_email(email)
    maintenant = time()
    cle_ip = _cle_demande_ip(client_ip)
    cle_email = _cle_demande_email(adresse)

    if est_bloque_tentatives([cle_ip], limite=_LIMITE_DEMANDE_IP, maintenant=maintenant):
        raise TentativesBloquees(_MESSAGE_BLOCAGE_15_MIN)

    enregistrer_echec_tentatives([cle_ip], duree_blocage=_FENETRE_RATE_LIMIT_SECONDES, maintenant=maintenant)

    if est_bloque_tentatives([cle_email], limite=_LIMITE_DEMANDE_EMAIL, maintenant=maintenant):
        return

    enregistrer_echec_tentatives([cle_email], duree_blocage=_FENETRE_RATE_LIMIT_SECONDES, maintenant=maintenant)

    lien: str | None = None
    nom_destinataire = ""
    with get_session_globale() as session:
        user = session.exec(select(User).where(User.email == adresse)).first()
        if user is not None and user.id is not None and _utilisateur_eligible(session, user):
            _, lien, _ = _emettre_jeton_en_session(
                session,
                user.id,
                initie_par_user_id=user.id,
                origine="demande_utilisateur",
                duree_secondes=DUREE_JETON_DEMANDE_SECONDES,
            )
            nom_destinataire = user.nom
            session.commit()

    if lien is not None:
        try:
            envoyer_email_reinitialisation(
                adresse,
                nom_destinataire,
                lien,
                DUREE_JETON_DEMANDE_SECONDES // 60,
            )
        except (ErreurEnvoiEmail, ErreurConfigurationEmail):
            _LOGGER.exception("Échec de l'envoi de l'e-mail de réinitialisation pour %s", adresse)


def verifier_jeton_reinitialisation(jeton: str, client_ip: str) -> InfoJetonReinitialisation:
    """Valide un jeton en lecture seule (sans le consommer) pour tolérer les scanners d'e-mails."""
    maintenant = time()
    cle_ip = _cle_validation_ip(client_ip)
    if est_bloque_tentatives([cle_ip], limite=_LIMITE_VALIDATION_IP, maintenant=maintenant):
        raise TentativesBloquees(_MESSAGE_BLOCAGE_15_MIN)

    jeton_propre = (jeton or "").strip()
    if not jeton_propre or len(jeton_propre) > 256:
        enregistrer_echec_tentatives([cle_ip], duree_blocage=_FENETRE_RATE_LIMIT_SECONDES, maintenant=maintenant)
        raise JetonReinitialisationInvalide()

    empreinte = hacher_jeton(jeton_propre)
    with get_session_globale() as session:
        ligne = session.exec(
            select(ReinitialisationMotDePasse, User)
            .join(User, User.id == ReinitialisationMotDePasse.user_id)
            .where(ReinitialisationMotDePasse.token_hash == empreinte)
        ).first()
        if ligne is None:
            enregistrer_echec_tentatives([cle_ip], duree_blocage=_FENETRE_RATE_LIMIT_SECONDES, maintenant=maintenant)
            raise JetonReinitialisationInvalide()
        entree, user = ligne
        maintenant_dt = datetime.now(UTC)
        if (
            entree.utilise_le is not None
            or entree.revoque_le is not None
            or _utc(entree.expire_le) <= maintenant_dt
            or user.id is None
            or not _utilisateur_eligible(session, user)
        ):
            enregistrer_echec_tentatives([cle_ip], duree_blocage=_FENETRE_RATE_LIMIT_SECONDES, maintenant=maintenant)
            raise JetonReinitialisationInvalide()
        return InfoJetonReinitialisation(
            user_id=user.id,
            email=user.email,
            nom=user.nom,
            expire_le=_utc(entree.expire_le),
        )


def consommer_reinitialisation_mot_de_passe(
    jeton: str,
    nouveau_mdp: str,
    confirmation: str,
    client_ip: str,
) -> User:
    """Valide le jeton de façon atomique, met à jour le mot de passe et révoque toutes les sessions."""
    maintenant = time()
    cle_ip = _cle_validation_ip(client_ip)
    if est_bloque_tentatives([cle_ip], limite=_LIMITE_VALIDATION_IP, maintenant=maintenant):
        raise TentativesBloquees(_MESSAGE_BLOCAGE_15_MIN)

    valider_nouveau_mot_de_passe(nouveau_mdp, confirmation)

    jeton_propre = (jeton or "").strip()
    if not jeton_propre or len(jeton_propre) > 256:
        enregistrer_echec_tentatives([cle_ip], duree_blocage=_FENETRE_RATE_LIMIT_SECONDES, maintenant=maintenant)
        raise JetonReinitialisationInvalide()

    empreinte = hacher_jeton(jeton_propre)
    with get_session_globale() as session:
        entree = session.exec(
            select(ReinitialisationMotDePasse)
            .where(ReinitialisationMotDePasse.token_hash == empreinte)
            .with_for_update()
        ).first()
        if entree is None:
            enregistrer_echec_tentatives([cle_ip], duree_blocage=_FENETRE_RATE_LIMIT_SECONDES, maintenant=maintenant)
            raise JetonReinitialisationInvalide()

        user = session.exec(select(User).where(User.id == entree.user_id).with_for_update()).first()
        maintenant_dt = datetime.now(UTC)
        if (
            user is None
            or user.id is None
            or entree.utilise_le is not None
            or entree.revoque_le is not None
            or _utc(entree.expire_le) <= maintenant_dt
            or not _utilisateur_eligible(session, user)
        ):
            enregistrer_echec_tentatives([cle_ip], duree_blocage=_FENETRE_RATE_LIMIT_SECONDES, maintenant=maintenant)
            raise JetonReinitialisationInvalide()

        user.password_hash = hash_password(nouveau_mdp)
        user.version_session = (user.version_session or 0) + 1
        entree.utilise_le = maintenant_dt
        _revoquer_jetons_actifs(session, user.id, maintenant_dt, sauf_id=entree.id)
        session.commit()
        session.refresh(user)
        session.expunge(user)

    reinitialiser_tentatives(_cles_login_a_reinitialiser(user.email, client_ip))
    assert user.id is not None
    publier_desactivation_compte(None, user.id)

    if smtp_est_configure():
        try:
            envoyer_email_confirmation_changement(user.email, user.nom)
        except (ErreurEnvoiEmail, ErreurConfigurationEmail):
            _LOGGER.exception("Échec de l'envoi de la confirmation de changement de mot de passe pour user=%s", user.id)

    return user


def creer_reinitialisation_utilisateur(
    user_id: int,
    *,
    initie_par_user_id: int | None,
    origine: str,
    envoyer_email: bool,
    duree_secondes: int = DUREE_JETON_ADMIN_SECONDES,
) -> ResultatEmissionReinitialisation:
    """Émet un lien temporaire pour un utilisateur (et l'envoie par SMTP si demandé)."""
    with get_session_globale() as session:
        user = session.exec(select(User).where(User.id == user_id).with_for_update()).first()
        if user is None or user.id is None or not _utilisateur_eligible(session, user):
            raise ErreurReinitialisation("Ce compte est introuvable ou n'a aucun accès actif.")
        entree, lien, expire_le = _emettre_jeton_en_session(
            session,
            user.id,
            initie_par_user_id=initie_par_user_id,
            origine=origine,
            duree_secondes=duree_secondes,
        )
        session.flush()
        entree_id = entree.id
        email = user.email
        nom = user.nom
        session.commit()

    duree_minutes = duree_secondes // 60
    email_envoye = False
    if envoyer_email:
        try:
            email_envoye = envoyer_email_reinitialisation(email, nom, lien, duree_minutes)
        except (ErreurEnvoiEmail, ErreurConfigurationEmail):
            if entree_id is not None:
                with get_session_globale() as session:
                    cible = session.get(ReinitialisationMotDePasse, entree_id)
                    if cible is not None and cible.revoque_le is None and cible.utilise_le is None:
                        cible.revoque_le = datetime.now(UTC)
                        session.commit()
            raise

    return ResultatEmissionReinitialisation(
        user_id=user_id,
        email=email,
        nom=nom,
        lien=lien,
        expire_le=expire_le,
        duree_minutes=duree_minutes,
        email_envoye=email_envoye,
    )


def forcer_mot_de_passe_utilisateur(email: str, nouveau_mdp: str) -> User:
    """Définit immédiatement un nouveau mot de passe (usage CLI) et révoque sessions et jetons."""
    adresse = _valider_format_email(email)
    valider_nouveau_mot_de_passe(nouveau_mdp)

    with get_session_globale() as session:
        user = session.exec(select(User).where(User.email == adresse).with_for_update()).first()
        if user is None or user.id is None or not user.actif:
            raise ErreurReinitialisation("Aucun compte actif ne correspond à cet email.")
        user.password_hash = hash_password(nouveau_mdp)
        user.version_session = (user.version_session or 0) + 1
        _revoquer_jetons_actifs(session, user.id, datetime.now(UTC))
        session.commit()
        session.refresh(user)
        session.expunge(user)

    reinitialiser_tentatives(_cles_login_a_reinitialiser(user.email))
    assert user.id is not None
    publier_desactivation_compte(None, user.id)
    return user
