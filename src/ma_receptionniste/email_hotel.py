"""Connexion et envoi d'e-mails métier par établissement (Microsoft OAuth / Graph et SMTP)."""

from __future__ import annotations

import base64
import hashlib
import html
import imaplib
import ipaddress
import json
import logging
import os
import re
import secrets
import smtplib
import socket
import ssl
import time
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email import policy
from email.errors import HeaderParseError
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import formatdate, getaddresses, make_msgid
from typing import Any
from urllib.parse import urlencode

import httpx
from sqlmodel import select

from ma_receptionniste import cache_redis
from ma_receptionniste.auth import (
    CHEMIN_OAUTH_MICROSOFT_CALLBACK,
    adhesion_utilisateur,
    current_user,
)
from ma_receptionniste.chiffrement import (
    ErreurChiffrement,
    chiffrer_secret,
    dechiffrer_secret,
    est_deploiement_serveur,
    est_staging,
)
from ma_receptionniste.db import get_session, get_session_globale
from ma_receptionniste.envoi_email import ErreurConfigurationEmail, url_publique_application
from ma_receptionniste.models import (
    CompteEmail,
    FournisseurEmail,
    Hotel,
    StatutCompteEmail,
    User,
    UtilisateurHotel,
)
from ma_receptionniste.tenant import exiger_hotel_id

_LOGGER = logging.getLogger(__name__)

URL_GOOGLE_SECURITE = "https://myaccount.google.com/security"
URL_GOOGLE_APP_PASSWORDS = "https://myaccount.google.com/apppasswords"
URL_GRAPH_ME = "https://graph.microsoft.com/v1.0/me"
URL_GRAPH_SEND_MAIL = "https://graph.microsoft.com/v1.0/me/sendMail"
URL_GRAPH_MESSAGES = "https://graph.microsoft.com/v1.0/me/messages"

SCOPES_MICROSOFT_OAUTH = (
    "offline_access openid profile email "
    "https://graph.microsoft.com/User.Read "
    "https://graph.microsoft.com/Mail.Send "
    "https://graph.microsoft.com/Mail.Read"
)
TAILLE_MAX_PIECE_JOINTE_GRAPH = 3 * 1024 * 1024
_SECURITES_SMTP_AUTORISEES = frozenset({"ssl", "starttls"})
_SECURITES_IMAP_AUTORISEES = frozenset({"ssl", "starttls"})
_HOTES_IMAP_AUTO_SENT = frozenset(
    {
        "imap.gmail.com",
        "imap.googlemail.com",
        "outlook.office365.com",
        "imap-mail.outlook.com",
    }
)
_TTL_STATE_OAUTH_SECONDES = 600
_MARGE_RAFRAICHISSEMENT_TOKEN_SECONDES = 120
_DEFAUT_RATE_LIMIT_PAR_HEURE = 100
_TIMEOUT_HTTP_SECONDES = 15.0
_TIMEOUT_SMTP_SECONDES = 15
_TIMEOUT_IMAP_SECONDES = 15
_LONGUEUR_MAX_ERREUR = 500


@dataclass(frozen=True)
class PresetSMTP:
    code: str
    libelle: str
    host: str
    port: int
    security: str
    aide: str
    imap_host: str = ""
    imap_port: int = 993
    imap_security: str = "ssl"


PRESET_GMAIL = PresetSMTP(
    code="gmail",
    libelle="Gmail / Google Workspace",
    host="smtp.gmail.com",
    port=465,
    security="ssl",
    aide="Utilisez un mot de passe d’application Google à 16 caractères (nécessite la validation en deux étapes).",
    imap_host="imap.gmail.com",
    imap_port=993,
    imap_security="ssl",
)

PRESETS_SMTP_AUTRES: tuple[PresetSMTP, ...] = (
    PresetSMTP(
        code="ovh",
        libelle="OVHcloud",
        host="ssl0.ovh.net",
        port=465,
        security="ssl",
        aide="Serveur SMTP sécurisé OVHcloud (SSL/TLS sur le port 465).",
        imap_host="ssl0.ovh.net",
        imap_port=993,
        imap_security="ssl",
    ),
    PresetSMTP(
        code="infomaniak",
        libelle="Infomaniak",
        host="mail.infomaniak.com",
        port=465,
        security="ssl",
        aide="Utilisez l’adresse e-mail complète comme identifiant.",
        imap_host="mail.infomaniak.com",
        imap_port=993,
        imap_security="ssl",
    ),
    PresetSMTP(
        code="ionos",
        libelle="IONOS",
        host="smtp.ionos.fr",
        port=587,
        security="starttls",
        aide="Utilisez l’adresse e-mail IONOS complète comme identifiant.",
        imap_host="imap.ionos.fr",
        imap_port=993,
        imap_security="ssl",
    ),
    PresetSMTP(
        code="gandi",
        libelle="Gandi",
        host="mail.gandi.net",
        port=465,
        security="ssl",
        aide="Utilisez votre adresse Gandi Mail complète.",
        imap_host="mail.gandi.net",
        imap_port=993,
        imap_security="ssl",
    ),
    PresetSMTP(
        code="orange",
        libelle="Orange",
        host="smtp.orange.fr",
        port=465,
        security="ssl",
        aide="Utilisez votre adresse Orange complète et un mot de passe d’application si activé.",
        imap_host="imap.orange.fr",
        imap_port=993,
        imap_security="ssl",
    ),
    PresetSMTP(
        code="free",
        libelle="Free",
        host="smtp.free.fr",
        port=465,
        security="ssl",
        aide="Utilisez votre identifiant Free et votre mot de passe de messagerie.",
        imap_host="imap.free.fr",
        imap_port=993,
        imap_security="ssl",
    ),
    PresetSMTP(
        code="sfr",
        libelle="SFR",
        host="smtp.sfr.fr",
        port=465,
        security="ssl",
        aide="Utilisez votre adresse SFR complète.",
        imap_host="imap.sfr.fr",
        imap_port=993,
        imap_security="ssl",
    ),
    PresetSMTP(
        code="brevo",
        libelle="Brevo",
        host="smtp-relay.brevo.com",
        port=587,
        security="starttls",
        aide="Utilisez votre identifiant SMTP Brevo et votre clé SMTP.",
    ),
    PresetSMTP(
        code="autre",
        libelle="Autre serveur SMTP",
        host="",
        port=587,
        security="starttls",
        aide="Saisissez les paramètres SMTP fournis par votre hébergeur de messagerie.",
    ),
)

PRESETS_SMTP_PAR_CODE: dict[str, PresetSMTP] = {
    PRESET_GMAIL.code: PRESET_GMAIL,
    **{preset.code: preset for preset in PRESETS_SMTP_AUTRES},
}


class AccesEmailAdminRefuse(PermissionError):
    """Accès réservé à l'administrateur actif de l'établissement."""

    def __init__(self, message: str = "Accès réservé à l’administrateur de l’établissement.") -> None:
        super().__init__(message)


class ErreurEmailHotel(ValueError):
    """Erreur métier générique sur le compte e-mail d'un hôtel."""


class ConfigurationEmailHotelInvalide(ErreurEmailHotel):
    """Paramètres SMTP, OAuth ou adresse e-mail invalides."""


class ConnexionEmailHotelImpossible(ErreurEmailHotel):
    """Échec de connexion ou d'échange auprès du fournisseur de messagerie."""

    def __init__(self, message: str, *, code: str = "echoue") -> None:
        super().__init__(message)
        self.code = code


class CompteEmailIndisponible(ErreurEmailHotel):
    """Aucun compte e-mail actif ou aucun destinataire de redirection staging."""


class AuthentificationEmailHotelExpiree(ErreurEmailHotel):
    """Identifiants SMTP ou jetons OAuth révoqués ou expirés."""


class QuotaEmailHotelDepasse(ErreurEmailHotel):
    """Limite horaire d'envoi dépassée pour l'établissement."""


@dataclass(frozen=True)
class ConfigOAuthMicrosoft:
    client_id: str
    client_secret: str
    tenant: str
    redirect_uri: str


@dataclass(frozen=True)
class EtatMessagerieHotel:
    connecte: bool
    actif: bool
    statut: StatutCompteEmail | None
    fournisseur: FournisseurEmail | None
    preset_smtp: str | None
    adresse_email: str | None
    nom_expediteur: str | None
    lecture_disponible: bool = False
    raison_lecture_indisponible: str | None = None


@dataclass(frozen=True)
class ResumeCompteEmail:
    fournisseur: FournisseurEmail
    preset_smtp: str | None
    statut: StatutCompteEmail
    adresse_email: str
    nom_expediteur: str | None
    adresse_reponse: str | None
    smtp_host: str | None
    smtp_port: int | None
    smtp_security: str | None
    smtp_user: str | None
    smtp_password_configure: bool
    oauth_connecte: bool
    oauth_expire_le: datetime | None
    connecte_par_nom: str | None
    connecte_le: datetime
    modifie_le: datetime
    dernier_test_le: datetime | None
    dernier_envoi_le: datetime | None
    derniere_erreur: str | None
    imap_host: str | None = None
    imap_port: int | None = None
    imap_security: str | None = None
    imap_user: str | None = None
    imap_password_configure: bool = False
    lecture_disponible: bool = False
    raison_lecture_indisponible: str | None = None


@dataclass(frozen=True)
class PieceJointeEmail:
    nom: str
    contenu: bytes
    type_mime: str = "application/octet-stream"


@dataclass(frozen=True)
class ResultatEnvoiEmailHotel:
    destinataires_effectifs: tuple[str, ...]
    redirige_staging: bool
    destinataires_originaux: tuple[str, ...]


def _tronquer_erreur(message: str) -> str:
    propre = " ".join((message or "").splitlines()).strip()
    if len(propre) <= _LONGUEUR_MAX_ERREUR:
        return propre
    return propre[: _LONGUEUR_MAX_ERREUR - 1] + "…"


def _normaliser_datetime_utc(valeur: datetime | None) -> datetime | None:
    if valeur is None:
        return None
    if valeur.tzinfo is None:
        return valeur.replace(tzinfo=UTC)
    return valeur.astimezone(UTC)


def _limite_envoi_par_heure() -> int:
    brut = (os.environ.get("EMAIL_RATE_LIMIT_PAR_HEURE") or "").strip()
    if not brut:
        return _DEFAUT_RATE_LIMIT_PAR_HEURE
    try:
        valeur = int(brut)
    except ValueError:
        return _DEFAUT_RATE_LIMIT_PAR_HEURE
    return valeur if valeur > 0 else _DEFAUT_RATE_LIMIT_PAR_HEURE


def _exiger_admin_hotel() -> tuple[User, int]:
    user = current_user()
    if user is None or user.id is None or not user.actif:
        raise AccesEmailAdminRefuse()
    hid = exiger_hotel_id()
    adhesion = adhesion_utilisateur(user.id, hid)
    if adhesion is None or not adhesion.actif or not adhesion.est_admin:
        raise AccesEmailAdminRefuse()
    return user, hid


def _parser_email_strict(brut: str | None, libelle: str = "L’adresse e-mail") -> Address:
    propre = (brut or "").strip()
    if not propre or any(car in propre for car in ("\r", "\n")) or any(ord(car) < 32 for car in propre):
        raise ConfigurationEmailHotelInvalide(f"{libelle} est invalide.")
    if "," in propre or ";" in propre:
        raise ConfigurationEmailHotelInvalide(f"{libelle} doit contenir une seule adresse.")
    adresses = getaddresses([propre])
    if len(adresses) != 1:
        raise ConfigurationEmailHotelInvalide(f"{libelle} est invalide.")
    nom_affiche, addr_spec = adresses[0]
    if not addr_spec or any(car.isspace() for car in addr_spec):
        raise ConfigurationEmailHotelInvalide(f"{libelle} est invalide.")
    try:
        adresse = Address(display_name=nom_affiche.strip(), addr_spec=addr_spec)
    except (HeaderParseError, ValueError) as erreur:
        raise ConfigurationEmailHotelInvalide(f"{libelle} est invalide.") from erreur
    if not adresse.username or "." not in adresse.domain:
        raise ConfigurationEmailHotelInvalide(f"{libelle} est invalide.")
    return adresse


def _nettoyer_nom_expediteur(brut: str | None) -> str | None:
    propre = " ".join((brut or "").splitlines()).strip()
    if not propre:
        return None
    if len(propre) > 150:
        raise ConfigurationEmailHotelInvalide("Le nom d’expéditeur ne peut pas dépasser 150 caractères.")
    return propre


def _nettoyer_sujet(sujet: str) -> str:
    propre = " ".join((sujet or "").splitlines()).strip()
    if not propre:
        raise ConfigurationEmailHotelInvalide("L’objet de l’e-mail est obligatoire.")
    return propre


def _normaliser_liste_destinataires(
    brut: str | Sequence[str],
    libelle: str,
    *,
    obligatoire: bool,
) -> tuple[Address, ...]:
    elements = [brut] if isinstance(brut, str) else list(brut)
    resultat: list[Address] = []
    for item in elements:
        if not item or not str(item).strip():
            continue
        resultat.append(_parser_email_strict(str(item), libelle))
    if obligatoire and not resultat:
        raise ConfigurationEmailHotelInvalide("Renseignez au moins un destinataire valide.")
    return tuple(resultat)


def _ip_non_publique(valeur: str) -> bool:
    ip = ipaddress.ip_address(valeur)
    cible = ip.ipv4_mapped if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None else ip
    return bool(
        not cible.is_global
        or cible.is_private
        or cible.is_loopback
        or cible.is_link_local
        or cible.is_multicast
        or cible.is_reserved
        or cible.is_unspecified
    )


def valider_hote_reseau(host: str, port: int, *, libelle: str = "SMTP") -> None:
    """Valide un nom d'hôte SMTP/IMAP et bloque les adresses internes/privées (anti-SSRF)."""
    hote = (host or "").strip()
    if not hote or any(car.isspace() for car in hote) or any(ord(car) < 32 for car in hote):
        raise ConfigurationEmailHotelInvalide(f"Le serveur {libelle} est invalide.")
    if not (1 <= port <= 65535):
        raise ConfigurationEmailHotelInvalide(f"Le port {libelle} doit être compris entre 1 et 65535.")

    autoriser_local = (
        not est_deploiement_serveur() and (os.environ.get("EMAIL_AUTORISER_SMTP_LOCAL") or "").strip() == "1"
    )
    hote_min = hote.lower().rstrip(".")
    if not autoriser_local and (
        hote_min == "localhost"
        or hote_min.endswith(".localhost")
        or hote_min.endswith(".local")
        or hote_min.endswith(".internal")
    ):
        raise ConfigurationEmailHotelInvalide(f"Ce serveur {libelle} n’est pas autorisé (adresse locale ou interne).")

    try:
        ip_directe = ipaddress.ip_address(hote.strip("[]"))
    except ValueError:
        ip_directe = None
    if ip_directe is not None:
        if not autoriser_local and _ip_non_publique(str(ip_directe)):
            raise ConfigurationEmailHotelInvalide(
                f"Ce serveur {libelle} n’est pas autorisé (adresse IP privée ou locale)."
            )
        return

    try:
        infos = socket.getaddrinfo(hote, port, type=socket.SOCK_STREAM)
    except OSError as erreur:
        raise ConnexionEmailHotelImpossible(f"Impossible de résoudre le serveur {libelle} « {hote} ».") from erreur
    if not infos:
        raise ConnexionEmailHotelImpossible(f"Impossible de résoudre le serveur {libelle} « {hote} ».")

    if autoriser_local:
        return

    for info in infos:
        adresse_ip = str(info[4][0]).split("%", 1)[0]
        try:
            interdite = _ip_non_publique(adresse_ip)
        except ValueError:
            interdite = True
        if interdite:
            raise ConfigurationEmailHotelInvalide(
                f"Ce serveur {libelle} n’est pas autorisé (résolution vers une adresse IP privée ou locale)."
            )


def valider_hote_smtp_reseau(host: str, port: int) -> None:
    """Valide le nom d'hôte SMTP et bloque les adresses internes/privées (anti-SSRF)."""
    valider_hote_reseau(host, port, libelle="SMTP")


def valider_hote_imap_reseau(host: str, port: int) -> None:
    """Valide le nom d'hôte IMAP et bloque les adresses internes/privées (anti-SSRF)."""
    valider_hote_reseau(host, port, libelle="IMAP")


def valider_configuration_microsoft_oauth() -> ConfigOAuthMicrosoft | None:
    """Valide la configuration OAuth Microsoft côté serveur, ou retourne None si absente."""
    client_id = (os.environ.get("MICROSOFT_OAUTH_CLIENT_ID") or "").strip()
    client_secret = (os.environ.get("MICROSOFT_OAUTH_CLIENT_SECRET") or "").strip()
    if not client_id and not client_secret:
        return None
    if not client_id or not client_secret:
        raise ConfigurationEmailHotelInvalide(
            "MICROSOFT_OAUTH_CLIENT_ID et MICROSOFT_OAUTH_CLIENT_SECRET doivent être définis ensemble."
        )
    tenant = (os.environ.get("MICROSOFT_OAUTH_TENANT") or "").strip() or "common"
    if "/" in tenant or "\\" in tenant or any(car.isspace() for car in tenant) or any(ord(c) < 32 for c in tenant):
        raise ConfigurationEmailHotelInvalide("MICROSOFT_OAUTH_TENANT est invalide.")
    try:
        base = url_publique_application()
    except ErreurConfigurationEmail as erreur:
        raise ConfigurationEmailHotelInvalide(str(erreur)) from erreur
    return ConfigOAuthMicrosoft(
        client_id=client_id,
        client_secret=client_secret,
        tenant=tenant,
        redirect_uri=f"{base}{CHEMIN_OAUTH_MICROSOFT_CALLBACK}",
    )


def microsoft_oauth_est_configure() -> bool:
    try:
        return valider_configuration_microsoft_oauth() is not None
    except ConfigurationEmailHotelInvalide:
        return False


def _resoudre_email_admin_staging(hotel_id: int, connecte_par_user_id: int | None) -> str:
    """Retourne l'adresse e-mail de l'administrateur actif cible pour la redirection en staging."""
    with get_session_globale() as session:
        lignes = list(
            session.exec(
                select(User.id, User.email)
                .join(UtilisateurHotel, UtilisateurHotel.user_id == User.id)
                .where(
                    UtilisateurHotel.hotel_id == hotel_id,
                    UtilisateurHotel.est_admin.is_(True),
                    UtilisateurHotel.actif.is_(True),
                    User.actif.is_(True),
                )
                .order_by(UtilisateurHotel.cree_le.asc(), User.id.asc())
            ).all()
        )
    admins = {int(uid): str(email).strip() for uid, email in lignes if uid is not None and (email or "").strip()}
    if not admins:
        raise CompteEmailIndisponible(
            "Aucun administrateur actif avec une adresse e-mail n’est disponible pour la redirection de test."
        )

    try:
        courant = current_user()
    except RuntimeError:
        courant = None
    if courant is not None and courant.id in admins:
        return admins[courant.id]
    if connecte_par_user_id is not None and connecte_par_user_id in admins:
        return admins[connecte_par_user_id]
    return next(iter(admins.values()))


def email_redirection_staging(hotel_id: int | None = None) -> str | None:
    """Retourne l'adresse e-mail cible en pré-production, ou None hors staging."""
    if not est_staging():
        return None
    hid = exiger_hotel_id() if hotel_id is None else int(hotel_id)
    connecte_par: int | None = None
    with get_session(hid) as session:
        compte = session.get(CompteEmail, hid)
        if compte is not None:
            connecte_par = compte.connecte_par_user_id
    return _resoudre_email_admin_staging(hid, connecte_par)


def compte_a_scope_lecture_microsoft(compte: CompteEmail) -> bool:
    """Indique si les scopes OAuth Microsoft consentis incluent Mail.Read."""
    scopes = (compte.oauth_scopes or "").lower().split()
    return any(scope == "mail.read" or scope.endswith("/mail.read") for scope in scopes)


def _etat_lecture_compte(compte: CompteEmail | None) -> tuple[bool, str | None]:
    if compte is None:
        return False, "non_connecte"
    if compte.statut == StatutCompteEmail.desactive:
        return False, "desactive"
    if compte.statut == StatutCompteEmail.erreur_auth:
        return False, "erreur_auth"
    if compte.fournisseur == FournisseurEmail.microsoft_oauth:
        return (True, None) if compte_a_scope_lecture_microsoft(compte) else (False, "scope_lecture_manquant")
    if compte.fournisseur == FournisseurEmail.smtp:
        imap_ok = (
            bool((compte.imap_host or "").strip())
            and compte.imap_port is not None
            and 1 <= int(compte.imap_port) <= 65535
            and (compte.imap_security or "").strip().lower() in _SECURITES_IMAP_AUTORISEES
        )
        return (True, None) if imap_ok else (False, "imap_non_configure")
    return False, "non_connecte"


def _construire_resume(compte: CompteEmail) -> ResumeCompteEmail:
    connecte_par_nom: str | None = None
    if compte.connecte_par_user_id is not None:
        with get_session_globale() as session_g:
            auteur = session_g.get(User, compte.connecte_par_user_id)
            if auteur is not None:
                connecte_par_nom = auteur.nom
    lecture_ok, raison_lecture = _etat_lecture_compte(compte)
    return ResumeCompteEmail(
        fournisseur=compte.fournisseur,
        preset_smtp=compte.preset_smtp,
        statut=compte.statut,
        adresse_email=compte.adresse_email,
        nom_expediteur=compte.nom_expediteur,
        adresse_reponse=compte.adresse_reponse,
        smtp_host=compte.smtp_host,
        smtp_port=compte.smtp_port,
        smtp_security=compte.smtp_security,
        smtp_user=compte.smtp_user,
        smtp_password_configure=bool((compte.smtp_password_chiffre or "").strip()),
        oauth_connecte=bool((compte.oauth_refresh_token_chiffre or "").strip()),
        oauth_expire_le=_normaliser_datetime_utc(compte.oauth_expire_le),
        connecte_par_nom=connecte_par_nom,
        connecte_le=_normaliser_datetime_utc(compte.connecte_le) or datetime.now(UTC),
        modifie_le=_normaliser_datetime_utc(compte.modifie_le) or datetime.now(UTC),
        dernier_test_le=_normaliser_datetime_utc(compte.dernier_test_le),
        dernier_envoi_le=_normaliser_datetime_utc(compte.dernier_envoi_le),
        derniere_erreur=compte.derniere_erreur,
        imap_host=compte.imap_host,
        imap_port=compte.imap_port,
        imap_security=compte.imap_security,
        imap_user=compte.imap_user,
        imap_password_configure=bool((compte.imap_password_chiffre or "").strip()),
        lecture_disponible=lecture_ok,
        raison_lecture_indisponible=raison_lecture,
    )


def _nom_hotel(hotel_id: int) -> str:
    with get_session_globale() as session_g:
        hotel = session_g.get(Hotel, hotel_id)
        return (hotel.nom or "").strip() if hotel is not None else ""


def etat_messagerie_hotel(hotel_id: int | None = None) -> EtatMessagerieHotel:
    """Retourne l'état public de la messagerie de l'hôtel courant (sans aucun secret)."""
    hid = exiger_hotel_id() if hotel_id is None else int(hotel_id)
    with get_session(hid) as session:
        compte = session.get(CompteEmail, hid)
        if compte is None:
            return EtatMessagerieHotel(
                connecte=False,
                actif=False,
                statut=None,
                fournisseur=None,
                preset_smtp=None,
                adresse_email=None,
                nom_expediteur=None,
                lecture_disponible=False,
                raison_lecture_indisponible="non_connecte",
            )
        lecture_ok, raison_lecture = _etat_lecture_compte(compte)
        return EtatMessagerieHotel(
            connecte=True,
            actif=compte.statut == StatutCompteEmail.actif,
            statut=compte.statut,
            fournisseur=compte.fournisseur,
            preset_smtp=compte.preset_smtp,
            adresse_email=compte.adresse_email,
            nom_expediteur=compte.nom_expediteur,
            lecture_disponible=lecture_ok,
            raison_lecture_indisponible=raison_lecture,
        )


def messagerie_hotel_disponible(hotel_id: int | None = None) -> bool:
    return etat_messagerie_hotel(hotel_id).actif


def lire_compte_email_admin() -> ResumeCompteEmail | None:
    _, hid = _exiger_admin_hotel()
    with get_session(hid) as session:
        compte = session.get(CompteEmail, hid)
        if compte is None:
            return None
        session.expunge(compte)
    return _construire_resume(compte)


_PORTS_RECEPTION_MAIL = frozenset({110, 143, 993, 995})


def _formater_erreur_smtp(erreur: Exception, port: int, *, fallback: str) -> str:
    texte = str(erreur).lower()
    if port in _PORTS_RECEPTION_MAIL or any(mot in texte for mot in ("imap", "dovecot", "pop3")):
        return (
            "Le serveur a répondu en IMAP/POP3 (réception) au lieu de SMTP (envoi). "
            "Utilisez le port SMTP d’envoi : 465 (SSL/TLS) ou 587 (STARTTLS)."
        )
    return f"{fallback} : {erreur}"


def _message_erreur_auth_smtp(preset_smtp: str | None) -> str:
    if preset_smtp == PRESET_GMAIL.code:
        return (
            "Authentification Gmail refusée. Vérifiez que la validation en deux étapes est activée "
            "et saisissez un mot de passe d’application Google à 16 caractères (pas votre mot de passe habituel)."
        )
    return "Authentification SMTP refusée. Vérifiez votre identifiant et votre mot de passe."


def tester_connexion_smtp(
    *,
    host: str,
    port: int,
    security: str,
    user: str,
    password: str,
    timeout: int = _TIMEOUT_SMTP_SECONDES,
    preset_smtp: str | None = None,
) -> None:
    """Vérifie la connexion et l'authentification SMTP sans envoyer d'e-mail."""
    securite = (security or "").strip().lower()
    if securite not in _SECURITES_SMTP_AUTORISEES:
        raise ConfigurationEmailHotelInvalide("Le chiffrement SMTP doit être SSL/TLS ou STARTTLS.")
    if not (user or "").strip() or not password:
        raise ConfigurationEmailHotelInvalide("Renseignez l’identifiant et le mot de passe SMTP.")
    valider_hote_smtp_reseau(host, port)

    contexte_tls = ssl.create_default_context()
    try:
        if securite == "ssl":
            with smtplib.SMTP_SSL(host, port, timeout=timeout, context=contexte_tls) as client:
                client.ehlo()
                client.login(user, password)
        else:
            with smtplib.SMTP(host, port, timeout=timeout) as client:
                client.ehlo()
                client.starttls(context=contexte_tls)
                client.ehlo()
                client.login(user, password)
    except smtplib.SMTPAuthenticationError as erreur:
        raise ConnexionEmailHotelImpossible(_message_erreur_auth_smtp(preset_smtp), code="auth") from erreur
    except (OSError, smtplib.SMTPException) as erreur:
        raise ConnexionEmailHotelImpossible(
            _formater_erreur_smtp(erreur, port, fallback="Impossible de joindre le serveur SMTP")
        ) from erreur


_REGEX_LIST_IMAP = re.compile(r'^\((?P<flags>[^)]*)\)\s+(?P<delim>"(?:\\.|[^"])*"|NIL)\s+(?P<name>.*)$')
_NOMS_DOSSIER_SENT = frozenset(
    {
        "sent",
        "inbox.sent",
        "sent items",
        "sent messages",
        "envoyes",
        "elements envoyes",
        "messages envoyes",
        "[gmail]/sent mail",
        "[gmail]/messages envoyes",
    }
)


def decoder_utf7_imap(nom: str) -> str:
    """Décode un nom de dossier IMAP encodé en Modified UTF-7 (RFC 3501 §5.1.3)."""
    if "&" not in nom:
        return nom
    resultat: list[str] = []
    i = 0
    longueur = len(nom)
    while i < longueur:
        car = nom[i]
        if car != "&":
            resultat.append(car)
            i += 1
            continue
        fin = nom.find("-", i + 1)
        if fin == -1:
            resultat.append(nom[i:])
            break
        segment = nom[i + 1 : fin]
        if not segment:
            resultat.append("&")
        else:
            b64 = segment.replace(",", "/")
            b64 += "=" * (-len(b64) % 4)
            try:
                resultat.append(base64.b64decode(b64.encode("ascii")).decode("utf-16-be"))
            except (ValueError, UnicodeDecodeError):
                resultat.append(nom[i : fin + 1])
        i = fin + 1
    return "".join(resultat)


def _normaliser_nom_dossier_imap(nom: str) -> str:
    decode = decoder_utf7_imap(nom)
    sans_accents = "".join(
        car for car in unicodedata.normalize("NFKD", decode) if not unicodedata.combining(car)
    )
    return " ".join(sans_accents.replace("\\", "/").lower().split())


def citer_dossier_imap(nom: str) -> str:
    """Valide et entoure un nom de dossier IMAP de guillemets échappés."""
    if not nom or any(ord(car) < 32 for car in nom):
        raise ConfigurationEmailHotelInvalide("Nom de dossier IMAP invalide.")
    echappe = nom.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{echappe}"'


def parser_ligne_list_imap(ligne: bytes | str | tuple[bytes, bytes]) -> tuple[frozenset[str], str, str] | None:
    """Extrait (flags_lower, delimiteur, nom_brut) d'une ligne de réponse IMAP LIST."""
    if isinstance(ligne, tuple):
        if len(ligne) < 2:
            return None
        entete = ligne[0].decode("latin-1", errors="ignore") if isinstance(ligne[0], bytes) else str(ligne[0])
        nom_literal = ligne[1].decode("latin-1", errors="ignore") if isinstance(ligne[1], bytes) else str(ligne[1])
        correspondance = _REGEX_LIST_IMAP.match(entete.strip())
        if correspondance is None:
            return None
        flags = frozenset(flag.lower() for flag in correspondance.group("flags").split() if flag)
        delim = correspondance.group("delim")
        if delim == "NIL":
            delim = ""
        elif delim.startswith('"') and delim.endswith('"'):
            delim = delim[1:-1].replace('\\"', '"').replace("\\\\", "\\")
        return flags, delim, nom_literal

    texte = ligne.decode("latin-1", errors="ignore") if isinstance(ligne, bytes) else str(ligne)
    correspondance = _REGEX_LIST_IMAP.match(texte.strip())
    if correspondance is None:
        return None
    flags = frozenset(flag.lower() for flag in correspondance.group("flags").split() if flag)
    delim = correspondance.group("delim")
    if delim == "NIL":
        delim = ""
    elif delim.startswith('"') and delim.endswith('"'):
        delim = delim[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    nom_brut = correspondance.group("name").strip()
    if nom_brut.startswith('"') and nom_brut.endswith('"') and len(nom_brut) >= 2:
        nom_brut = nom_brut[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    if not nom_brut:
        return None
    return flags, delim, nom_brut


def trouver_dossier_sent_imap(client: imaplib.IMAP4) -> str | None:
    """Identifie le dossier des messages envoyés (flag RFC 6154 \\Sent puis noms usuels FR/EN)."""
    statut, lignes = client.list('""', "*")
    if statut != "OK" or not lignes:
        return None
    candidats_nom: list[str] = []
    for ligne in lignes:
        if not ligne:
            continue
        parse = parser_ligne_list_imap(ligne)
        if parse is None:
            continue
        flags, _, nom_brut = parse
        if "\\noselect" in flags or "\\drafts" in flags or "\\trash" in flags or "\\junk" in flags:
            continue
        if "\\sent" in flags:
            return nom_brut
        nom_norm = _normaliser_nom_dossier_imap(nom_brut)
        if "boite d'envoi" in nom_norm or nom_norm == "outbox":
            continue
        if nom_norm in _NOMS_DOSSIER_SENT:
            candidats_nom.append(nom_brut)
    return candidats_nom[0] if candidats_nom else None


def _message_erreur_auth_imap(preset_smtp: str | None) -> str:
    if preset_smtp == PRESET_GMAIL.code:
        return (
            "Authentification IMAP Gmail refusée. Vérifiez que l’accès IMAP est activé "
            "et utilisez un mot de passe d’application Google à 16 caractères."
        )
    return "Authentification IMAP refusée. Vérifiez votre identifiant et votre mot de passe IMAP."


def _fermer_imap_silencieux(client: imaplib.IMAP4 | None) -> None:
    if client is None:
        return
    try:
        client.logout()
    except Exception:
        pass


def ouvrir_client_imap(
    *,
    host: str,
    port: int,
    security: str,
    user: str,
    password: str,
    timeout: int = _TIMEOUT_IMAP_SECONDES,
    preset_smtp: str | None = None,
) -> imaplib.IMAP4:
    """Ouvre et authentifie une connexion IMAP sécurisée (SSL/TLS ou STARTTLS)."""
    securite = (security or "").strip().lower()
    if securite not in _SECURITES_IMAP_AUTORISEES:
        raise ConfigurationEmailHotelInvalide("Le chiffrement IMAP doit être SSL/TLS ou STARTTLS.")
    if not (user or "").strip() or not password:
        raise ConfigurationEmailHotelInvalide("Renseignez l’identifiant et le mot de passe IMAP.")
    valider_hote_imap_reseau(host, port)

    contexte_tls = ssl.create_default_context()
    client: imaplib.IMAP4 | None = None
    try:
        if securite == "ssl":
            client = imaplib.IMAP4_SSL(host, port, timeout=timeout, ssl_context=contexte_tls)
        else:
            client = imaplib.IMAP4(host, port, timeout=timeout)
            client.starttls(ssl_context=contexte_tls)
        client.login(user, password)
        return client
    except imaplib.IMAP4.error as erreur:
        _fermer_imap_silencieux(client)
        texte = str(erreur).lower()
        if any(mot in texte for mot in ("auth", "login", "credential", "password", "invalid", "failed")):
            raise ConnexionEmailHotelImpossible(_message_erreur_auth_imap(preset_smtp), code="auth") from erreur
        raise ConnexionEmailHotelImpossible(f"Impossible d’accéder au serveur IMAP : {erreur}") from erreur
    except (OSError, ssl.SSLError) as erreur:
        _fermer_imap_silencieux(client)
        raise ConnexionEmailHotelImpossible(f"Impossible de joindre le serveur IMAP : {erreur}") from erreur


def tester_connexion_imap(
    *,
    host: str,
    port: int,
    security: str,
    user: str,
    password: str,
    timeout: int = _TIMEOUT_IMAP_SECONDES,
    preset_smtp: str | None = None,
) -> None:
    """Vérifie la connexion et l'authentification IMAP sans modifier la boîte mail."""
    client = ouvrir_client_imap(
        host=host,
        port=port,
        security=security,
        user=user,
        password=password,
        timeout=timeout,
        preset_smtp=preset_smtp,
    )
    try:
        client.noop()
    finally:
        _fermer_imap_silencieux(client)


def tester_et_enregistrer_compte_smtp(
    *,
    adresse_email: str,
    mot_de_passe: str | None,
    host: str | None = None,
    port: int | None = None,
    security: str | None = None,
    smtp_user: str | None = None,
    preset_smtp: str = "autre",
    nom_expediteur: str | None = None,
    adresse_reponse: str | None = None,
    activer_imap: bool | None = None,
    imap_host: str | None = None,
    imap_port: int | None = None,
    imap_security: str | None = None,
    imap_user: str | None = None,
    imap_mot_de_passe: str | None = None,
    tester_imap: bool = False,
) -> ResumeCompteEmail:
    """Valide, teste puis enregistre un compte SMTP (et IMAP optionnel) pour l'établissement."""
    admin, hid = _exiger_admin_hotel()
    email_addr = _parser_email_strict(adresse_email, "L’adresse e-mail").addr_spec
    code_preset = (preset_smtp or "autre").strip().lower()
    if code_preset not in PRESETS_SMTP_PAR_CODE:
        raise ConfigurationEmailHotelInvalide("Fournisseur SMTP inconnu.")
    preset = PRESETS_SMTP_PAR_CODE[code_preset]

    reply_to = (
        _parser_email_strict(adresse_reponse, "L’adresse de réponse").addr_spec
        if (adresse_reponse or "").strip()
        else None
    )
    nom_exp = _nettoyer_nom_expediteur(nom_expediteur)

    if code_preset == PRESET_GMAIL.code:
        host_final = PRESET_GMAIL.host
        port_final = PRESET_GMAIL.port
        security_final = PRESET_GMAIL.security
        user_final = (smtp_user or "").strip() or email_addr
        mdp_nettoye = "".join((mot_de_passe or "").split())
        if mdp_nettoye and len(mdp_nettoye) < 8:
            raise ConfigurationEmailHotelInvalide(
                "Le mot de passe d’application Google doit contenir au moins 8 caractères (16 caractères attendus)."
            )
    else:
        host_final = (host or "").strip() or preset.host
        if not host_final:
            raise ConfigurationEmailHotelInvalide("Saisissez l’adresse du serveur SMTP.")
        if port is None:
            port_final = preset.port
        else:
            try:
                port_final = int(port)
            except (TypeError, ValueError) as erreur:
                raise ConfigurationEmailHotelInvalide("Le port SMTP doit être un nombre entier.") from erreur
        if not (1 <= port_final <= 65535):
            raise ConfigurationEmailHotelInvalide("Le port SMTP doit être compris entre 1 et 65535.")
        security_final = (security or "").strip().lower() or preset.security
        if security_final not in _SECURITES_SMTP_AUTORISEES:
            raise ConfigurationEmailHotelInvalide("Le chiffrement SMTP doit être SSL/TLS ou STARTTLS.")
        user_final = (smtp_user or "").strip() or email_addr
        mdp_nettoye = mot_de_passe or ""

    with get_session(hid) as session:
        existant = session.get(CompteEmail, hid)
        mdp_existant_chiffre = (
            existant.smtp_password_chiffre
            if existant is not None and existant.fournisseur == FournisseurEmail.smtp
            else None
        )
        imap_mdp_existant_chiffre = (
            existant.imap_password_chiffre
            if existant is not None and existant.fournisseur == FournisseurEmail.smtp
            else None
        )
        nom_existant = existant.nom_expediteur if existant is not None else None

    if mdp_nettoye:
        password_test = mdp_nettoye
    elif mdp_existant_chiffre:
        try:
            password_test = dechiffrer_secret(mdp_existant_chiffre)
        except ErreurChiffrement as erreur:
            raise ConfigurationEmailHotelInvalide(
                "Le mot de passe enregistré est illisible. Saisissez-le à nouveau."
            ) from erreur
    else:
        raise ConfigurationEmailHotelInvalide(
            "Saisissez le mot de passe d’application Google."
            if code_preset == PRESET_GMAIL.code
            else "Saisissez le mot de passe SMTP."
        )

    imap_host_final: str | None = None
    imap_port_final: int | None = None
    imap_security_final: str | None = None
    imap_user_final: str | None = None
    imap_password_chiffre_final: str | None = None
    imap_password_test: str | None = None

    imap_desactive_explicite = activer_imap is False or (
        code_preset != PRESET_GMAIL.code
        and activer_imap is None
        and imap_host is not None
        and not imap_host.strip()
    )
    if not imap_desactive_explicite:
        if code_preset == PRESET_GMAIL.code:
            imap_host_final = PRESET_GMAIL.imap_host
            imap_port_final = PRESET_GMAIL.imap_port
            imap_security_final = PRESET_GMAIL.imap_security
            imap_user_final = None
            imap_password_chiffre_final = None
            imap_password_test = password_test
        else:
            candidat_imap = (imap_host or "").strip() or preset.imap_host
            if activer_imap is True and not candidat_imap:
                raise ConfigurationEmailHotelInvalide("Saisissez l’adresse du serveur IMAP.")
            if candidat_imap:
                imap_host_final = candidat_imap
                if imap_port is None:
                    imap_port_final = preset.imap_port
                else:
                    try:
                        imap_port_final = int(imap_port)
                    except (TypeError, ValueError) as erreur:
                        raise ConfigurationEmailHotelInvalide("Le port IMAP doit être un nombre entier.") from erreur
                if not (1 <= imap_port_final <= 65535):
                    raise ConfigurationEmailHotelInvalide("Le port IMAP doit être compris entre 1 et 65535.")
                imap_security_final = (imap_security or "").strip().lower() or preset.imap_security
                if imap_security_final not in _SECURITES_IMAP_AUTORISEES:
                    raise ConfigurationEmailHotelInvalide("Le chiffrement IMAP doit être SSL/TLS ou STARTTLS.")
                imap_user_final = (imap_user or "").strip() or None
                imap_mdp_saisi = imap_mot_de_passe or ""
                if imap_mdp_saisi:
                    imap_password_test = imap_mdp_saisi
                    imap_password_chiffre_final = chiffrer_secret(imap_mdp_saisi)
                elif imap_user_final and imap_user_final != user_final and imap_mdp_existant_chiffre:
                    try:
                        imap_password_test = dechiffrer_secret(imap_mdp_existant_chiffre)
                    except ErreurChiffrement as erreur:
                        raise ConfigurationEmailHotelInvalide(
                            "Le mot de passe IMAP enregistré est illisible. Saisissez-le à nouveau."
                        ) from erreur
                    imap_password_chiffre_final = imap_mdp_existant_chiffre
                else:
                    imap_password_test = password_test
                    imap_password_chiffre_final = None

    tester_connexion_smtp(
        host=host_final,
        port=port_final,
        security=security_final,
        user=user_final,
        password=password_test,
        preset_smtp=code_preset,
    )

    if imap_host_final and imap_port_final is not None and imap_security_final is not None:
        if tester_imap:
            tester_connexion_imap(
                host=imap_host_final,
                port=imap_port_final,
                security=imap_security_final,
                user=imap_user_final or user_final,
                password=imap_password_test or password_test,
                preset_smtp=code_preset,
            )
        elif imap_host is not None and imap_host.strip():
            valider_hote_imap_reseau(imap_host_final, imap_port_final)

    maintenant = datetime.now(UTC)
    nom_exp_final = nom_exp if nom_expediteur is not None else (nom_existant or _nom_hotel(hid) or None)
    if nom_exp_final is None and nom_expediteur is None:
        nom_exp_final = _nom_hotel(hid) or None
    password_chiffre = chiffrer_secret(password_test)

    with get_session(hid) as session:
        compte = session.get(CompteEmail, hid)
        if compte is None:
            compte = CompteEmail(
                hotel_id=hid,
                fournisseur=FournisseurEmail.smtp,
                preset_smtp=code_preset,
                statut=StatutCompteEmail.actif,
                adresse_email=email_addr,
                nom_expediteur=nom_exp_final,
                adresse_reponse=reply_to,
                smtp_host=host_final,
                smtp_port=port_final,
                smtp_security=security_final,
                smtp_user=user_final,
                smtp_password_chiffre=password_chiffre,
                imap_host=imap_host_final,
                imap_port=imap_port_final,
                imap_security=imap_security_final,
                imap_user=imap_user_final,
                imap_password_chiffre=imap_password_chiffre_final,
                oauth_subject=None,
                oauth_scopes=None,
                oauth_access_token_chiffre=None,
                oauth_refresh_token_chiffre=None,
                oauth_expire_le=None,
                connecte_par_user_id=admin.id,
                connecte_le=maintenant,
                modifie_le=maintenant,
                dernier_test_le=maintenant,
                derniere_erreur=None,
            )
            session.add(compte)
        else:
            compte.fournisseur = FournisseurEmail.smtp
            compte.preset_smtp = code_preset
            compte.statut = StatutCompteEmail.actif
            compte.adresse_email = email_addr
            if nom_expediteur is not None:
                compte.nom_expediteur = nom_exp
            elif not compte.nom_expediteur:
                compte.nom_expediteur = _nom_hotel(hid) or None
            compte.adresse_reponse = reply_to
            compte.smtp_host = host_final
            compte.smtp_port = port_final
            compte.smtp_security = security_final
            compte.smtp_user = user_final
            compte.smtp_password_chiffre = password_chiffre
            compte.imap_host = imap_host_final
            compte.imap_port = imap_port_final
            compte.imap_security = imap_security_final
            compte.imap_user = imap_user_final
            compte.imap_password_chiffre = imap_password_chiffre_final
            compte.oauth_subject = None
            compte.oauth_scopes = None
            compte.oauth_access_token_chiffre = None
            compte.oauth_refresh_token_chiffre = None
            compte.oauth_expire_le = None
            compte.connecte_par_user_id = admin.id
            compte.modifie_le = maintenant
            compte.dernier_test_le = maintenant
            compte.derniere_erreur = None
            session.add(compte)
        session.commit()
        session.refresh(compte)
        session.expunge(compte)
    cache_redis.incrementer_version_echanges_email(hid)
    return _construire_resume(compte)


def _decoder_claims_jwt_non_verifies(jeton: str | None) -> dict[str, Any]:
    if not jeton or jeton.count(".") != 2:
        return {}
    segment = jeton.split(".")[1]
    rembourrage = "=" * (-len(segment) % 4)
    try:
        brut = base64.urlsafe_b64decode((segment + rembourrage).encode("ascii"))
        donnees = json.loads(brut.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return {}
    return donnees if isinstance(donnees, dict) else {}


def initier_oauth_microsoft() -> str:
    """Crée l'état PKCE en Redis et retourne l'URL d'autorisation Microsoft Entra ID."""
    admin, hid = _exiger_admin_hotel()
    config = valider_configuration_microsoft_oauth()
    if config is None:
        raise ConfigurationEmailHotelInvalide(
            "La connexion Outlook / Microsoft 365 n’est pas configurée sur le serveur."
        )

    state = secrets.token_urlsafe(32)
    code_verifier = secrets.token_urlsafe(64)
    code_challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(code_verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    )
    cache_redis.ecrire_json(
        f"oauth:email:ms:{state}",
        {
            "hotel_id": hid,
            "user_id": admin.id,
            "fournisseur": FournisseurEmail.microsoft_oauth.value,
            "code_verifier": code_verifier,
        },
        ttl_secondes=_TTL_STATE_OAUTH_SECONDES,
    )
    params = {
        "client_id": config.client_id,
        "response_type": "code",
        "redirect_uri": config.redirect_uri,
        "response_mode": "query",
        "scope": SCOPES_MICROSOFT_OAUTH,
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
        "prompt": "select_account",
    }
    return f"https://login.microsoftonline.com/{config.tenant}/oauth2/v2.0/authorize?{urlencode(params)}"


def finaliser_oauth_microsoft(
    *,
    code: str | None,
    state: str | None,
    erreur: str | None = None,
) -> ResumeCompteEmail:
    """Consomme l'état PKCE, échange le code Microsoft et enregistre les jetons chiffrés."""
    admin, hid = _exiger_admin_hotel()
    config = valider_configuration_microsoft_oauth()
    if config is None:
        raise ConnexionEmailHotelImpossible(
            "La connexion Microsoft n’est pas configurée sur le serveur.", code="non_configure"
        )

    state_propre = (state or "").strip()
    if not state_propre:
        raise ConnexionEmailHotelImpossible("État OAuth manquant ou invalide.", code="etat_invalide")

    cle_state = f"oauth:email:ms:{state_propre}"
    donnees_state = cache_redis.lire_json(cle_state)
    cache_redis.supprimer_cle(cle_state)

    if not isinstance(donnees_state, dict):
        raise ConnexionEmailHotelImpossible("La session de connexion Microsoft a expiré.", code="etat_invalide")
    if (
        donnees_state.get("hotel_id") != hid
        or donnees_state.get("user_id") != admin.id
        or donnees_state.get("fournisseur") != FournisseurEmail.microsoft_oauth.value
    ):
        raise ConnexionEmailHotelImpossible("État OAuth non concordant.", code="etat_invalide")

    if (erreur or "").strip():
        if erreur.strip() == "access_denied":
            raise ConnexionEmailHotelImpossible("Autorisation Microsoft annulée.", code="annule")
        raise ConnexionEmailHotelImpossible("Microsoft a refusé la connexion.", code="echoue")

    code_propre = (code or "").strip()
    code_verifier = str(donnees_state.get("code_verifier") or "").strip()
    if not code_propre or not code_verifier:
        raise ConnexionEmailHotelImpossible("Code d’autorisation Microsoft manquant.", code="etat_invalide")

    url_token = f"https://login.microsoftonline.com/{config.tenant}/oauth2/v2.0/token"
    try:
        rep_token = httpx.post(
            url_token,
            data={
                "client_id": config.client_id,
                "client_secret": config.client_secret,
                "grant_type": "authorization_code",
                "code": code_propre,
                "redirect_uri": config.redirect_uri,
                "code_verifier": code_verifier,
                "scope": SCOPES_MICROSOFT_OAUTH,
            },
            timeout=_TIMEOUT_HTTP_SECONDES,
        )
    except httpx.HTTPError as exc:
        raise ConnexionEmailHotelImpossible("Impossible de contacter Microsoft pour finaliser la connexion.") from exc

    if rep_token.status_code != 200:
        raise ConnexionEmailHotelImpossible("Échec de l’échange du code Microsoft.")

    try:
        jetons = rep_token.json()
    except ValueError as exc:
        raise ConnexionEmailHotelImpossible("Réponse Microsoft invalide.") from exc

    access_token = str(jetons.get("access_token") or "").strip()
    refresh_token = str(jetons.get("refresh_token") or "").strip()
    if not access_token or not refresh_token:
        raise ConnexionEmailHotelImpossible("Jetons Microsoft incomplets (refresh_token absent).")
    try:
        expires_in = int(jetons.get("expires_in") or 3600)
    except (TypeError, ValueError):
        expires_in = 3600
    scopes_recus = str(jetons.get("scope") or SCOPES_MICROSOFT_OAUTH).strip()

    try:
        rep_me = httpx.get(
            URL_GRAPH_ME,
            params={"$select": "id,mail,userPrincipalName,displayName"},
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=_TIMEOUT_HTTP_SECONDES,
        )
    except httpx.HTTPError as exc:
        raise ConnexionEmailHotelImpossible("Impossible de lire le profil Microsoft Graph.") from exc

    if rep_me.status_code != 200:
        raise ConnexionEmailHotelImpossible("Impossible de récupérer l’adresse e-mail du compte Microsoft.")

    try:
        profil = rep_me.json()
    except ValueError as exc:
        raise ConnexionEmailHotelImpossible("Profil Microsoft Graph illisible.") from exc

    claims_id = _decoder_claims_jwt_non_verifies(jetons.get("id_token"))
    candidat_email = (
        str(profil.get("mail") or "").strip()
        or str(profil.get("userPrincipalName") or "").strip()
        or str(claims_id.get("email") or "").strip()
        or str(claims_id.get("preferred_username") or "").strip()
    )
    adresse_email = _parser_email_strict(candidat_email, "L’adresse Microsoft").addr_spec
    oauth_subject = str(profil.get("id") or claims_id.get("sub") or "").strip() or None
    nom_profil = _nettoyer_nom_expediteur(str(profil.get("displayName") or ""))

    maintenant = datetime.now(UTC)
    expire_le = maintenant + timedelta(seconds=max(expires_in, 60))
    access_chiffre = chiffrer_secret(access_token)
    refresh_chiffre = chiffrer_secret(refresh_token)
    nom_hotel_defaut = _nom_hotel(hid) or nom_profil

    with get_session(hid) as session:
        compte = session.get(CompteEmail, hid)
        if compte is None:
            compte = CompteEmail(
                hotel_id=hid,
                fournisseur=FournisseurEmail.microsoft_oauth,
                preset_smtp=None,
                statut=StatutCompteEmail.actif,
                adresse_email=adresse_email,
                nom_expediteur=nom_hotel_defaut,
                adresse_reponse=None,
                smtp_host=None,
                smtp_port=None,
                smtp_security=None,
                smtp_user=None,
                smtp_password_chiffre=None,
                imap_host=None,
                imap_port=None,
                imap_security=None,
                imap_user=None,
                imap_password_chiffre=None,
                oauth_subject=oauth_subject,
                oauth_scopes=scopes_recus,
                oauth_access_token_chiffre=access_chiffre,
                oauth_refresh_token_chiffre=refresh_chiffre,
                oauth_expire_le=expire_le,
                connecte_par_user_id=admin.id,
                connecte_le=maintenant,
                modifie_le=maintenant,
                dernier_test_le=maintenant,
                derniere_erreur=None,
            )
            session.add(compte)
        else:
            compte.fournisseur = FournisseurEmail.microsoft_oauth
            compte.preset_smtp = None
            compte.statut = StatutCompteEmail.actif
            compte.adresse_email = adresse_email
            if not compte.nom_expediteur:
                compte.nom_expediteur = nom_hotel_defaut
            compte.smtp_host = None
            compte.smtp_port = None
            compte.smtp_security = None
            compte.smtp_user = None
            compte.smtp_password_chiffre = None
            compte.imap_host = None
            compte.imap_port = None
            compte.imap_security = None
            compte.imap_user = None
            compte.imap_password_chiffre = None
            compte.oauth_subject = oauth_subject
            compte.oauth_scopes = scopes_recus
            compte.oauth_access_token_chiffre = access_chiffre
            compte.oauth_refresh_token_chiffre = refresh_chiffre
            compte.oauth_expire_le = expire_le
            compte.connecte_par_user_id = admin.id
            compte.modifie_le = maintenant
            compte.dernier_test_le = maintenant
            compte.derniere_erreur = None
            session.add(compte)
        session.commit()
        session.refresh(compte)
        session.expunge(compte)
    cache_redis.incrementer_version_echanges_email(hid)
    return _construire_resume(compte)


def _marquer_erreur_auth(hotel_id: int, message: str) -> None:
    maintenant = datetime.now(UTC)
    with get_session(hotel_id) as session:
        compte = session.get(CompteEmail, hotel_id)
        if compte is None:
            return
        compte.statut = StatutCompteEmail.erreur_auth
        compte.derniere_erreur = _tronquer_erreur(message)
        compte.modifie_le = maintenant
        session.add(compte)
        session.commit()


def _rafraichir_token_microsoft(hotel_id: int, *, forcer: bool = False) -> str:
    """Retourne un access_token Microsoft valide, en le renouvelant sous verrou distribué si besoin."""
    with cache_redis.verrou_distribue(f"email:oauth-refresh:{hotel_id}", ttl_secondes=30, attente_max=10.0):
        with get_session(hotel_id) as session:
            compte = session.get(CompteEmail, hotel_id)
            if compte is None or compte.fournisseur != FournisseurEmail.microsoft_oauth:
                raise CompteEmailIndisponible("Aucun compte Microsoft connecté pour cet établissement.")
            access_chiffre = compte.oauth_access_token_chiffre or ""
            refresh_chiffre = compte.oauth_refresh_token_chiffre or ""
            expire_le = _normaliser_datetime_utc(compte.oauth_expire_le)
            oauth_scopes = (compte.oauth_scopes or "").strip() or SCOPES_MICROSOFT_OAUTH

        maintenant = datetime.now(UTC)
        if (
            not forcer
            and access_chiffre
            and expire_le is not None
            and expire_le > maintenant + timedelta(seconds=_MARGE_RAFRAICHISSEMENT_TOKEN_SECONDES)
        ):
            try:
                return dechiffrer_secret(access_chiffre)
            except ErreurChiffrement:
                pass

        if not refresh_chiffre:
            msg = "Jeton de renouvellement Microsoft manquant. Reconnectez le compte."
            _marquer_erreur_auth(hotel_id, msg)
            raise AuthentificationEmailHotelExpiree(msg)

        try:
            refresh_token = dechiffrer_secret(refresh_chiffre)
        except ErreurChiffrement as erreur:
            msg = "Les jetons Microsoft enregistrés sont illisibles. Reconnectez le compte."
            _marquer_erreur_auth(hotel_id, msg)
            raise AuthentificationEmailHotelExpiree(msg) from erreur

        config = valider_configuration_microsoft_oauth()
        if config is None:
            raise ConfigurationEmailHotelInvalide(
                "La connexion Outlook / Microsoft 365 n’est pas configurée sur le serveur."
            )

        url_token = f"https://login.microsoftonline.com/{config.tenant}/oauth2/v2.0/token"
        try:
            reponse = httpx.post(
                url_token,
                data={
                    "client_id": config.client_id,
                    "client_secret": config.client_secret,
                    "grant_type": "refresh_token",
                    "refresh_token": refresh_token,
                    "scope": oauth_scopes,
                },
                timeout=_TIMEOUT_HTTP_SECONDES,
            )
        except httpx.HTTPError as erreur:
            raise ConnexionEmailHotelImpossible("Impossible de joindre Microsoft pour renouveler le jeton.") from erreur

        if reponse.status_code in (400, 401):
            code_erreur = ""
            try:
                code_erreur = str(reponse.json().get("error") or "")
            except ValueError:
                pass
            msg = (
                "L’autorisation Microsoft a expiré ou a été révoquée. Reconnectez le compte."
                if code_erreur in {"", "invalid_grant", "invalid_token", "interaction_required"}
                else f"Renouvellement Microsoft refusé ({code_erreur}). Reconnectez le compte."
            )
            _marquer_erreur_auth(hotel_id, msg)
            raise AuthentificationEmailHotelExpiree(msg)

        if reponse.status_code != 200:
            raise ConnexionEmailHotelImpossible(
                f"Erreur temporaire Microsoft lors du renouvellement (HTTP {reponse.status_code})."
            )

        try:
            donnees = reponse.json()
        except ValueError as erreur:
            raise ConnexionEmailHotelImpossible("Réponse Microsoft invalide lors du renouvellement.") from erreur

        nouvel_access = str(donnees.get("access_token") or "").strip()
        if not nouvel_access:
            raise ConnexionEmailHotelImpossible("Jeton d’accès absent de la réponse Microsoft.")
        nouveau_refresh = str(donnees.get("refresh_token") or "").strip() or refresh_token
        try:
            expires_in = int(donnees.get("expires_in") or 3600)
        except (TypeError, ValueError):
            expires_in = 3600
        nouvelle_echeance = datetime.now(UTC) + timedelta(seconds=max(expires_in, 60))

        with get_session(hotel_id) as session:
            compte = session.get(CompteEmail, hotel_id)
            if compte is None:
                raise CompteEmailIndisponible("Le compte Microsoft a été déconnecté.")
            compte.oauth_access_token_chiffre = chiffrer_secret(nouvel_access)
            compte.oauth_refresh_token_chiffre = chiffrer_secret(nouveau_refresh)
            compte.oauth_expire_le = nouvelle_echeance
            compte.modifie_le = datetime.now(UTC)
            session.add(compte)
            session.commit()
        return nouvel_access


def modifier_options_compte_email(
    *,
    nom_expediteur: str | None,
    adresse_reponse: str | None,
) -> ResumeCompteEmail:
    _, hid = _exiger_admin_hotel()
    nom_propre = _nettoyer_nom_expediteur(nom_expediteur)
    reply_to = (
        _parser_email_strict(adresse_reponse, "L’adresse de réponse").addr_spec
        if (adresse_reponse or "").strip()
        else None
    )
    with get_session(hid) as session:
        compte = session.get(CompteEmail, hid)
        if compte is None:
            raise CompteEmailIndisponible("Aucun compte e-mail n’est connecté.")
        compte.nom_expediteur = nom_propre
        compte.adresse_reponse = reply_to
        compte.modifie_le = datetime.now(UTC)
        session.add(compte)
        session.commit()
        session.refresh(compte)
        session.expunge(compte)
    return _construire_resume(compte)


def definir_compte_email_actif(actif: bool) -> ResumeCompteEmail:
    _, hid = _exiger_admin_hotel()
    with get_session(hid) as session:
        compte = session.get(CompteEmail, hid)
        if compte is None:
            raise CompteEmailIndisponible("Aucun compte e-mail n’est connecté.")
        if actif and compte.statut == StatutCompteEmail.erreur_auth:
            raise AuthentificationEmailHotelExpiree(
                "La reconnexion du compte e-mail est requise avant de pouvoir le réactiver."
            )
        compte.statut = StatutCompteEmail.actif if actif else StatutCompteEmail.desactive
        compte.modifie_le = datetime.now(UTC)
        session.add(compte)
        session.commit()
        session.refresh(compte)
        session.expunge(compte)
    cache_redis.incrementer_version_echanges_email(hid)
    return _construire_resume(compte)


def deconnecter_compte_email() -> None:
    _, hid = _exiger_admin_hotel()
    with get_session(hid) as session:
        compte = session.get(CompteEmail, hid)
        if compte is not None:
            session.delete(compte)
            session.commit()
    cache_redis.incrementer_version_echanges_email(hid)


def _preparer_contenu_staging(
    sujet: str,
    texte: str,
    contenu_html: str | None,
    destinataires_originaux: tuple[str, ...],
    cc_originaux: tuple[str, ...],
) -> tuple[str, str, str | None]:
    sujet_final = sujet if sujet.startswith("[TEST] ") else f"[TEST] {sujet}"
    liste_to = ", ".join(destinataires_originaux)
    liste_cc = ", ".join(cc_originaux)
    mention_cc_txt = f"\nCopie (Cc) initiale : {liste_cc}" if liste_cc else ""
    bandeau_txt = (
        "[ENVIRONNEMENT DE TEST — Redirection vers l’administrateur]\n"
        f"Destinataire(s) initial(aux) : {liste_to}{mention_cc_txt}\n"
        "---\n\n"
    )
    texte_final = bandeau_txt + texte
    html_final = contenu_html
    if contenu_html is not None:
        mention_cc_html = f"<br>Copie (Cc) initiale : {html.escape(liste_cc)}" if liste_cc else ""
        bandeau_html = (
            '<div style="padding:10px 12px;margin-bottom:14px;background:#fef3c7;color:#92400e;'
            'border:1px solid #fcd34d;border-radius:6px;font-size:13px;">'
            "<strong>Environnement de test</strong> — E-mail redirigé vers l’administrateur.<br>"
            f"Destinataire(s) initial(aux) : {html.escape(liste_to)}{mention_cc_html}"
            "</div>"
        )
        html_final = bandeau_html + contenu_html
    return sujet_final, texte_final, html_final


def _envoyer_via_smtp(
    compte: CompteEmail,
    hotel_id: int,
    *,
    destinataires: tuple[Address, ...],
    cc: tuple[Address, ...],
    reply_to: Address | None,
    sujet: str,
    texte: str,
    contenu_html: str | None,
    pieces_jointes: Sequence[PieceJointeEmail],
) -> None:
    host = (compte.smtp_host or "").strip()
    port = int(compte.smtp_port or 0)
    securite = (compte.smtp_security or "").strip().lower()
    user = (compte.smtp_user or "").strip() or compte.adresse_email
    if not host or not (1 <= port <= 65535) or securite not in _SECURITES_SMTP_AUTORISEES:
        raise ConfigurationEmailHotelInvalide("La configuration SMTP de l’établissement est incomplète.")

    try:
        password = dechiffrer_secret(compte.smtp_password_chiffre or "")
    except ErreurChiffrement as erreur:
        msg = "Le mot de passe SMTP enregistré est illisible. Saisissez-le à nouveau."
        _marquer_erreur_auth(hotel_id, msg)
        raise AuthentificationEmailHotelExpiree(msg) from erreur
    if not password:
        msg = "Mot de passe SMTP manquant. Reconnectez le compte."
        _marquer_erreur_auth(hotel_id, msg)
        raise AuthentificationEmailHotelExpiree(msg)

    valider_hote_smtp_reseau(host, port)

    expediteur = Address(display_name=(compte.nom_expediteur or "").strip(), addr_spec=compte.adresse_email)
    message = EmailMessage(policy=policy.SMTP)
    message["From"] = expediteur
    message["To"] = ", ".join(str(addr) for addr in destinataires)
    if cc:
        message["Cc"] = ", ".join(str(addr) for addr in cc)
    if reply_to is not None:
        message["Reply-To"] = reply_to
    message["Subject"] = sujet
    message["Date"] = formatdate(localtime=True)
    message["Message-ID"] = make_msgid(domain=expediteur.domain)
    message.set_content(texte)
    if contenu_html is not None:
        message.add_alternative(contenu_html, subtype="html")
    for pj in pieces_jointes:
        maintype, subtype = pj.type_mime.split("/", 1) if "/" in pj.type_mime else ("application", "octet-stream")
        message.add_attachment(pj.contenu, maintype=maintype, subtype=subtype, filename=pj.nom)

    contexte_tls = ssl.create_default_context()
    try:
        if securite == "ssl":
            with smtplib.SMTP_SSL(host, port, timeout=_TIMEOUT_SMTP_SECONDES, context=contexte_tls) as client:
                client.ehlo()
                client.login(user, password)
                client.send_message(message)
        else:
            with smtplib.SMTP(host, port, timeout=_TIMEOUT_SMTP_SECONDES) as client:
                client.ehlo()
                client.starttls(context=contexte_tls)
                client.ehlo()
                client.login(user, password)
                client.send_message(message)
    except smtplib.SMTPAuthenticationError as erreur:
        msg = _message_erreur_auth_smtp(compte.preset_smtp)
        _marquer_erreur_auth(hotel_id, msg)
        raise AuthentificationEmailHotelExpiree(msg) from erreur
    except (OSError, smtplib.SMTPException) as erreur:
        raise ConnexionEmailHotelImpossible(
            _formater_erreur_smtp(erreur, port, fallback="Impossible d’envoyer l’e-mail via SMTP")
        ) from erreur

    _copier_dans_envoyes_imap(compte, message)


def _copier_dans_envoyes_imap(compte: CompteEmail, message: EmailMessage) -> bool:
    """Copie un e-mail envoyé en SMTP dans le dossier \\Sent via IMAP (best-effort, non bloquant)."""
    imap_host = (compte.imap_host or "").strip()
    if not imap_host:
        return False
    if compte.preset_smtp == PRESET_GMAIL.code or imap_host.lower() in _HOTES_IMAP_AUTO_SENT:
        return False

    imap_port = int(compte.imap_port or 993)
    imap_security = (compte.imap_security or "ssl").strip().lower()
    imap_user = (compte.imap_user or "").strip() or (compte.smtp_user or "").strip() or compte.adresse_email
    secret_chiffre = compte.imap_password_chiffre or compte.smtp_password_chiffre or ""
    if not secret_chiffre:
        return False

    client: imaplib.IMAP4 | None = None
    try:
        password = dechiffrer_secret(secret_chiffre)
        if not password:
            return False
        client = ouvrir_client_imap(
            host=imap_host,
            port=imap_port,
            security=imap_security,
            user=imap_user,
            password=password,
            preset_smtp=compte.preset_smtp,
        )
        dossier_sent = trouver_dossier_sent_imap(client)
        if not dossier_sent:
            _LOGGER.warning("Dossier IMAP \\Sent introuvable pour l’hôtel %s (%s)", compte.hotel_id, imap_host)
            return False
        statut, _ = client.append(
            citer_dossier_imap(dossier_sent),
            r"(\Seen)",
            imaplib.Time2Internaldate(time.time()),
            message.as_bytes(),
        )
        if statut != "OK":
            _LOGGER.warning(
                "Échec IMAP APPEND dans %s pour l’hôtel %s (statut=%s)", dossier_sent, compte.hotel_id, statut
            )
            return False
        return True
    except Exception as erreur:
        _LOGGER.warning(
            "Impossible de copier l’e-mail envoyé dans IMAP \\Sent pour l’hôtel %s : %s",
            compte.hotel_id,
            erreur,
        )
        return False
    finally:
        _fermer_imap_silencieux(client)


def _envoyer_via_microsoft_graph(
    hotel_id: int,
    *,
    destinataires: tuple[Address, ...],
    cc: tuple[Address, ...],
    reply_to: Address | None,
    sujet: str,
    texte: str,
    contenu_html: str | None,
    pieces_jointes: Sequence[PieceJointeEmail],
) -> None:
    for pj in pieces_jointes:
        if len(pj.contenu) > TAILLE_MAX_PIECE_JOINTE_GRAPH:
            raise ErreurEmailHotel(f"La pièce jointe « {pj.nom} » dépasse la limite de 3 Mo de Microsoft Graph.")

    message: dict[str, Any] = {
        "subject": sujet,
        "body": {
            "contentType": "HTML" if contenu_html is not None else "Text",
            "content": contenu_html if contenu_html is not None else texte,
        },
        "toRecipients": [{"emailAddress": {"address": addr.addr_spec}} for addr in destinataires],
    }
    if cc:
        message["ccRecipients"] = [{"emailAddress": {"address": addr.addr_spec}} for addr in cc]
    if reply_to is not None:
        message["replyTo"] = [{"emailAddress": {"address": reply_to.addr_spec}}]
    if pieces_jointes:
        message["attachments"] = [
            {
                "@odata.type": "#microsoft.graph.fileAttachment",
                "name": pj.nom,
                "contentType": pj.type_mime,
                "contentBytes": base64.b64encode(pj.contenu).decode("ascii"),
            }
            for pj in pieces_jointes
        ]
    charge = {"message": message, "saveToSentItems": True}

    for tentative in range(2):
        jeton = _rafraichir_token_microsoft(hotel_id, forcer=tentative > 0)
        try:
            reponse = httpx.post(
                URL_GRAPH_SEND_MAIL,
                json=charge,
                headers={"Authorization": f"Bearer {jeton}"},
                timeout=_TIMEOUT_HTTP_SECONDES,
            )
        except httpx.HTTPError as erreur:
            raise ConnexionEmailHotelImpossible(
                f"Impossible d’envoyer l’e-mail via Microsoft Graph : {erreur}"
            ) from erreur

        if reponse.status_code in (200, 202, 204):
            return
        if reponse.status_code == 401 and tentative == 0:
            continue
        if reponse.status_code in (401, 403):
            msg = "Autorisation d’envoi Microsoft refusée ou révoquée. Reconnectez le compte."
            _marquer_erreur_auth(hotel_id, msg)
            raise AuthentificationEmailHotelExpiree(msg)
        raise ConnexionEmailHotelImpossible(f"Échec de l’envoi via Microsoft Graph (HTTP {reponse.status_code}).")


def envoyer_email_hotel(
    destinataire: str | Sequence[str],
    sujet: str,
    texte: str,
    contenu_html: str | None = None,
    *,
    cc: Sequence[str] = (),
    pieces_jointes: Sequence[PieceJointeEmail] = (),
    adresse_reponse: str | None = None,
    hotel_id: int | None = None,
) -> ResultatEnvoiEmailHotel:
    """Envoie un e-mail métier via le compte connecté de l'hôtel courant."""
    hid = exiger_hotel_id() if hotel_id is None else int(hotel_id)
    dest_addrs = _normaliser_liste_destinataires(destinataire, "L’adresse du destinataire", obligatoire=True)
    cc_addrs = _normaliser_liste_destinataires(cc, "L’adresse en copie (Cc)", obligatoire=False)
    sujet_propre = _nettoyer_sujet(sujet)

    with get_session(hid) as session:
        compte = session.get(CompteEmail, hid)
        if compte is None:
            raise CompteEmailIndisponible("Aucun compte e-mail n’est connecté pour cet établissement.")
        if compte.statut == StatutCompteEmail.desactive:
            raise CompteEmailIndisponible("Le compte e-mail de l’établissement est actuellement désactivé.")
        if compte.statut == StatutCompteEmail.erreur_auth:
            raise AuthentificationEmailHotelExpiree(
                "Le compte e-mail nécessite une reconnexion avant de pouvoir envoyer des messages."
            )
        session.expunge(compte)

    reply_to_brut = (adresse_reponse or "").strip() or (compte.adresse_reponse or "").strip()
    reply_to_addr = _parser_email_strict(reply_to_brut, "L’adresse de réponse") if reply_to_brut else None

    autorise, _, _ = cache_redis.consommer_quota_fenetre(
        f"email:envoi:{hid}",
        limite=_limite_envoi_par_heure(),
        fenetre_secondes=3600,
    )
    if not autorise:
        raise QuotaEmailHotelDepasse(
            "La limite horaire d’envoi d’e-mails de l’établissement est atteinte. Réessayez plus tard."
        )

    originaux_to = tuple(addr.addr_spec for addr in dest_addrs)
    originaux_cc = tuple(addr.addr_spec for addr in cc_addrs)
    redirige = False
    texte_final = texte
    html_final = contenu_html
    dest_effectifs = dest_addrs
    cc_effectifs = cc_addrs

    if est_staging():
        cible_staging = _resoudre_email_admin_staging(hid, compte.connecte_par_user_id)
        dest_effectifs = (_parser_email_strict(cible_staging, "L’adresse administrateur de test"),)
        cc_effectifs = ()
        sujet_propre, texte_final, html_final = _preparer_contenu_staging(
            sujet_propre, texte, contenu_html, originaux_to, originaux_cc
        )
        redirige = True

    if compte.fournisseur == FournisseurEmail.smtp:
        _envoyer_via_smtp(
            compte,
            hid,
            destinataires=dest_effectifs,
            cc=cc_effectifs,
            reply_to=reply_to_addr,
            sujet=sujet_propre,
            texte=texte_final,
            contenu_html=html_final,
            pieces_jointes=pieces_jointes,
        )
    elif compte.fournisseur == FournisseurEmail.microsoft_oauth:
        _envoyer_via_microsoft_graph(
            hid,
            destinataires=dest_effectifs,
            cc=cc_effectifs,
            reply_to=reply_to_addr,
            sujet=sujet_propre,
            texte=texte_final,
            contenu_html=html_final,
            pieces_jointes=pieces_jointes,
        )
    else:
        raise ConfigurationEmailHotelInvalide("Fournisseur de messagerie non pris en charge.")

    maintenant = datetime.now(UTC)
    with get_session(hid) as session:
        courant = session.get(CompteEmail, hid)
        if courant is not None:
            courant.dernier_envoi_le = maintenant
            courant.derniere_erreur = None
            session.add(courant)
            session.commit()

    cache_redis.incrementer_version_echanges_email(hid)
    return ResultatEnvoiEmailHotel(
        destinataires_effectifs=tuple(addr.addr_spec for addr in dest_effectifs),
        redirige_staging=redirige,
        destinataires_originaux=originaux_to,
    )


def envoyer_email_test(destinataire: str | None = None) -> ResultatEnvoiEmailHotel:
    """Envoie un e-mail de vérification depuis le compte connecté de l'établissement."""
    admin, hid = _exiger_admin_hotel()
    cible = (destinataire or "").strip() or admin.email
    nom_hotel = _nom_hotel(hid) or "Votre établissement"
    sujet = f"Test d’envoi — {nom_hotel}"
    texte = (
        f"Bonjour,\n\n"
        f"Cet e-mail confirme que le compte de messagerie de « {nom_hotel} » "
        "est correctement connecté dans Ma Réceptionniste.\n\n"
        "Les fonctionnalités d’envoi d’e-mails sont prêtes à être utilisées.\n"
    )
    nom_echappe = html.escape(nom_hotel)
    contenu_html = (
        '<!DOCTYPE html><html lang="fr"><body style="font-family:sans-serif;color:#1e293b;line-height:1.5;">'
        "<p>Bonjour,</p>"
        f"<p>Cet e-mail confirme que le compte de messagerie de <strong>{nom_echappe}</strong> "
        "est correctement connecté dans <strong>Ma Réceptionniste</strong>.</p>"
        "<p>Les fonctionnalités d’envoi d’e-mails sont prêtes à être utilisées.</p>"
        "</body></html>"
    )
    resultat = envoyer_email_hotel(cible, sujet, texte, contenu_html, hotel_id=hid)
    maintenant = datetime.now(UTC)
    with get_session(hid) as session:
        compte = session.get(CompteEmail, hid)
        if compte is not None:
            compte.dernier_test_le = maintenant
            compte.derniere_erreur = None
            session.add(compte)
            session.commit()
    return resultat
