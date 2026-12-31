"""Logique métier et sécurité de l'inscription publique d'un nouvel établissement."""

from __future__ import annotations

import hashlib
import logging
import secrets
import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from time import time

from sqlalchemy import delete
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlmodel import Session, select

from ma_receptionniste.administration import ErreurAdministration, creer_hotel_avec_admin, slugifier_hotel
from ma_receptionniste.auth import CHEMIN_MOT_DE_PASSE_OUBLIE, hash_password, normalize_email
from ma_receptionniste.cache_redis import (
    TentativesBloquees,
    enregistrer_echec_tentatives,
    est_bloque_tentatives,
    verrou_distribue,
)
from ma_receptionniste.chiffrement import est_deploiement_serveur
from ma_receptionniste.db import get_session_globale
from ma_receptionniste.envoi_email import (
    ErreurConfigurationEmail,
    ErreurEnvoiEmail,
    construire_url_inscription,
    envoyer_email_compte_existant,
    envoyer_email_inscription,
    smtp_est_configure,
    url_publique_application,
)
from ma_receptionniste.models import Hotel, InscriptionEnAttente, User
from ma_receptionniste.reinitialisation_mdp import (
    MAX_PASSWORD_LENGTH,
    ErreurReinitialisation,
    MotDePasseInvalide,
    hacher_jeton,
    valider_format_email,
    valider_nouveau_mot_de_passe,
)

__all__ = [
    "DUREE_JETON_INSCRIPTION_SECONDES",
    "ErreurInscription",
    "InfoInscription",
    "JetonInscriptionInvalide",
    "MAX_PASSWORD_LENGTH",
    "confirmer_inscription",
    "demander_inscription",
    "inscription_ouverte",
    "verifier_inscription",
]

_LOGGER = logging.getLogger(__name__)

DUREE_JETON_INSCRIPTION_SECONDES = 24 * 3600

_LONGUEUR_MAX_CHAMP = 120
_FENETRE_RATE_LIMIT_SECONDES = 15 * 60
_LIMITE_DEMANDE_IP = 5
_LIMITE_DEMANDE_EMAIL = 3
_LIMITE_VALIDATION_IP = 10
_MESSAGE_BLOCAGE_15_MIN = "Trop de tentatives. Patientez jusqu’à quinze minutes avant de réessayer."


class ErreurInscription(ValueError):
    """Erreur métier lors de la demande ou de la confirmation d'une inscription."""


class JetonInscriptionInvalide(ErreurInscription):
    def __init__(
        self,
        message: str = "Ce lien d'inscription est invalide, a déjà été utilisé ou a expiré.",
    ) -> None:
        super().__init__(message)


@dataclass(frozen=True)
class InfoInscription:
    email: str
    nom: str
    nom_hotel: str


def inscription_ouverte() -> bool:
    """Retourne Faux uniquement sur serveur (prod/staging) lorsque SMTP n'est pas configuré."""
    return not (est_deploiement_serveur() and not smtp_est_configure())


def _utc(horodatage: datetime) -> datetime:
    if horodatage.tzinfo is None:
        return horodatage.replace(tzinfo=UTC)
    return horodatage.astimezone(UTC)


def _valider_texte(valeur: str, *, libelle: str) -> str:
    if not isinstance(valeur, str):
        raise ErreurInscription(f"{libelle} est obligatoire.")
    if any(ord(c) < 32 or ord(c) == 127 or unicodedata.category(c) in {"Cc", "Zl", "Zp"} for c in valeur):
        raise ErreurInscription(f"{libelle} contient des caractères non autorisés.")
    propre = valeur.strip()
    if not propre:
        raise ErreurInscription(f"{libelle} est obligatoire.")
    if len(propre) > _LONGUEUR_MAX_CHAMP:
        raise ErreurInscription(f"{libelle} ne doit pas dépasser {_LONGUEUR_MAX_CHAMP} caractères.")
    return propre


def _cle_demande_ip(client_ip: str) -> str:
    empreinte = hashlib.sha256((client_ip or "inconnu").encode("utf-8")).hexdigest()
    return f"inscription:req:ip:{empreinte}"


def _cle_demande_email(email: str) -> str:
    empreinte = hashlib.sha256(normalize_email(email).encode("utf-8")).hexdigest()
    return f"inscription:req:email:{empreinte}"


def _cle_validation_ip(client_ip: str) -> str:
    empreinte = hashlib.sha256((client_ip or "inconnu").encode("utf-8")).hexdigest()
    return f"inscription:val:ip:{empreinte}"


def _choisir_slug_libre(session: Session, nom_hotel: str) -> str:
    base = slugifier_hotel(nom_hotel) or "hotel"
    candidat = base[:80].rstrip("-") or "hotel"
    if session.exec(select(Hotel.id).where(Hotel.slug == candidat)).first() is None:
        return candidat
    numero = 2
    while True:
        suffixe = f"-{numero}"
        racine = base[: 80 - len(suffixe)].rstrip("-") or "hotel"
        candidat = f"{racine}{suffixe}"
        if session.exec(select(Hotel.id).where(Hotel.slug == candidat)).first() is None:
            return candidat
        numero += 1


def demander_inscription(
    *,
    nom_hotel: str,
    nom: str,
    email: str,
    mot_de_passe: str,
    confirmation: str,
    client_ip: str,
) -> None:
    """Enregistre une demande d'inscription en attente et envoie l'e-mail correspondant."""
    nom_hotel_propre = _valider_texte(nom_hotel, libelle="Le nom de l'hôtel")
    nom_propre = _valider_texte(nom, libelle="Le nom")
    try:
        adresse = valider_format_email(email)
    except ErreurReinitialisation as erreur:
        raise ErreurInscription(str(erreur)) from erreur
    try:
        valider_nouveau_mot_de_passe(mot_de_passe, confirmation)
    except MotDePasseInvalide as erreur:
        raise ErreurInscription(str(erreur)) from erreur

    maintenant_ts = time()
    cle_ip = _cle_demande_ip(client_ip)
    cle_email = _cle_demande_email(adresse)

    if est_bloque_tentatives([cle_ip], limite=_LIMITE_DEMANDE_IP, maintenant=maintenant_ts):
        raise TentativesBloquees(_MESSAGE_BLOCAGE_15_MIN)

    enregistrer_echec_tentatives([cle_ip], duree_blocage=_FENETRE_RATE_LIMIT_SECONDES, maintenant=maintenant_ts)

    if est_bloque_tentatives([cle_email], limite=_LIMITE_DEMANDE_EMAIL, maintenant=maintenant_ts):
        return

    enregistrer_echec_tentatives([cle_email], duree_blocage=_FENETRE_RATE_LIMIT_SECONDES, maintenant=maintenant_ts)

    # Hacher le mot de passe avant toute lecture d'existence d'e-mail pour éviter un canal auxiliaire temporel.
    password_hash = hash_password(mot_de_passe)

    maintenant_dt = datetime.now(UTC)
    compte_existant_nom: str | None = None
    jeton: str | None = None

    with get_session_globale() as session:
        session.execute(delete(InscriptionEnAttente).where(InscriptionEnAttente.expire_le <= maintenant_dt))
        utilisateur = session.exec(select(User).where(User.email == adresse)).first()
        if utilisateur is not None:
            compte_existant_nom = utilisateur.nom
            session.commit()
        else:
            jeton = secrets.token_urlsafe(32)
            token_hash = hacher_jeton(jeton)
            expire_le = maintenant_dt + timedelta(seconds=DUREE_JETON_INSCRIPTION_SECONDES)
            stmt = (
                pg_insert(InscriptionEnAttente)
                .values(
                    email=adresse,
                    nom=nom_propre,
                    nom_hotel=nom_hotel_propre,
                    password_hash=password_hash,
                    token_hash=token_hash,
                    cree_le=maintenant_dt,
                    expire_le=expire_le,
                )
                .on_conflict_do_update(
                    index_elements=[InscriptionEnAttente.email],
                    set_={
                        "nom": nom_propre,
                        "nom_hotel": nom_hotel_propre,
                        "password_hash": password_hash,
                        "token_hash": token_hash,
                        "cree_le": maintenant_dt,
                        "expire_le": expire_le,
                    },
                )
            )
            session.execute(stmt)
            session.commit()

    try:
        if compte_existant_nom is not None:
            base = url_publique_application()
            envoyer_email_compte_existant(
                adresse,
                compte_existant_nom,
                f"{base}/login",
                f"{base}{CHEMIN_MOT_DE_PASSE_OUBLIE}",
            )
        else:
            assert jeton is not None
            lien = construire_url_inscription(jeton)
            envoyer_email_inscription(
                adresse,
                nom_propre,
                nom_hotel_propre,
                lien,
                DUREE_JETON_INSCRIPTION_SECONDES // 3600,
            )
    except (ErreurEnvoiEmail, ErreurConfigurationEmail) as erreur:
        _LOGGER.exception("Échec de l'envoi de l'e-mail d'inscription pour %s", adresse)
        raise ErreurInscription("L'e-mail n'a pas pu être envoyé. Réessayez dans quelques minutes.") from erreur


def verifier_inscription(jeton: str, client_ip: str) -> InfoInscription:
    """Valide un jeton d'inscription en lecture seule (sans créer l'hôtel ni consommer le jeton)."""
    maintenant = time()
    cle_ip = _cle_validation_ip(client_ip)
    if est_bloque_tentatives([cle_ip], limite=_LIMITE_VALIDATION_IP, maintenant=maintenant):
        raise TentativesBloquees(_MESSAGE_BLOCAGE_15_MIN)

    jeton_propre = (jeton or "").strip()
    if not jeton_propre or len(jeton_propre) > 256:
        enregistrer_echec_tentatives([cle_ip], duree_blocage=_FENETRE_RATE_LIMIT_SECONDES, maintenant=maintenant)
        raise JetonInscriptionInvalide()

    empreinte = hacher_jeton(jeton_propre)
    with get_session_globale() as session:
        entree = session.exec(select(InscriptionEnAttente).where(InscriptionEnAttente.token_hash == empreinte)).first()
        if entree is None or _utc(entree.expire_le) <= datetime.now(UTC):
            enregistrer_echec_tentatives([cle_ip], duree_blocage=_FENETRE_RATE_LIMIT_SECONDES, maintenant=maintenant)
            raise JetonInscriptionInvalide()
        return InfoInscription(
            email=entree.email,
            nom=entree.nom,
            nom_hotel=entree.nom_hotel,
        )


def confirmer_inscription(jeton: str, client_ip: str) -> InfoInscription:
    """Confirme définitivement l'inscription, crée l'hôtel et son administrateur, puis supprime l'attente."""
    maintenant = time()
    cle_ip = _cle_validation_ip(client_ip)
    if est_bloque_tentatives([cle_ip], limite=_LIMITE_VALIDATION_IP, maintenant=maintenant):
        raise TentativesBloquees(_MESSAGE_BLOCAGE_15_MIN)

    jeton_propre = (jeton or "").strip()
    if not jeton_propre or len(jeton_propre) > 256:
        enregistrer_echec_tentatives([cle_ip], duree_blocage=_FENETRE_RATE_LIMIT_SECONDES, maintenant=maintenant)
        raise JetonInscriptionInvalide()

    empreinte = hacher_jeton(jeton_propre)
    try:
        with verrou_distribue("inscription:creation", ttl_secondes=60, attente_max=15.0):
            with get_session_globale() as session:
                entree = session.exec(
                    select(InscriptionEnAttente).where(InscriptionEnAttente.token_hash == empreinte).with_for_update()
                ).first()
                if entree is None:
                    enregistrer_echec_tentatives(
                        [cle_ip], duree_blocage=_FENETRE_RATE_LIMIT_SECONDES, maintenant=maintenant
                    )
                    raise JetonInscriptionInvalide()
                if _utc(entree.expire_le) <= datetime.now(UTC):
                    session.delete(entree)
                    session.commit()
                    enregistrer_echec_tentatives(
                        [cle_ip], duree_blocage=_FENETRE_RATE_LIMIT_SECONDES, maintenant=maintenant
                    )
                    raise JetonInscriptionInvalide()
                if session.exec(select(User.id).where(User.email == entree.email)).first() is not None:
                    session.delete(entree)
                    session.commit()
                    raise ErreurInscription("Un compte existe déjà avec cette adresse. Connectez-vous.")

                slug = _choisir_slug_libre(session, entree.nom_hotel)
                info = InfoInscription(
                    email=entree.email,
                    nom=entree.nom,
                    nom_hotel=entree.nom_hotel,
                )
                try:
                    creer_hotel_avec_admin(
                        nom=entree.nom_hotel,
                        slug=slug,
                        admin_email=entree.email,
                        admin_nom=entree.nom,
                        admin_password_hash=entree.password_hash,
                        verifier_droits=False,
                    )
                except ErreurAdministration as erreur:
                    raise ErreurInscription(str(erreur)) from erreur

                session.delete(entree)
                session.commit()
                return info
    except TimeoutError as erreur:
        raise ErreurInscription(
            "La création de l'établissement est momentanément indisponible. Réessayez dans un instant."
        ) from erreur
