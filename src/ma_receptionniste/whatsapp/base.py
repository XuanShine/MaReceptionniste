"""Types, exceptions et utilitaires purs pour l'intégration WhatsApp."""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime, timedelta

URL_API_DUALHOOK_DEFAUT = "https://api.dualhook.com/v25.0"
URL_API_META_CLOUD_DEFAUT = "https://graph.facebook.com/v25.0"

TAILLE_MAX_MEDIA_OCTETS = 16 * 1024 * 1024  # 16 Mo
DUREE_FENETRE_24H = timedelta(hours=24)

MIMES_MEDIA_ENVOI_AUTORISES = frozenset(
    {
        "application/pdf",
        "image/jpeg",
        "image/png",
        "image/webp",
    }
)

MIMES_MEDIA_AFFICHAGE_INLINE = frozenset(
    {
        "application/pdf",
        "image/jpeg",
        "image/png",
        "image/webp",
    }
)

EXTENSIONS_PAR_MIME: dict[str, str] = {
    "application/pdf": ".pdf",
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "audio/ogg": ".ogg",
    "audio/mpeg": ".mp3",
    "audio/mp4": ".m4a",
    "audio/aac": ".aac",
    "audio/amr": ".amr",
    "video/mp4": ".mp4",
    "video/3gpp": ".3gp",
}

_REGEX_CARACTERES_TEL = re.compile(r"[^\d+]")
_REGEX_CHIFFRES = re.compile(r"\D+")


class ErreurWhatsApp(RuntimeError):
    """Erreur de base du module WhatsApp."""

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        raison: str | None = None,
        request_id: str | None = None,
        status_code: int | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.raison = raison
        self.request_id = request_id
        self.status_code = status_code


class ConfigurationWhatsAppInvalide(ErreurWhatsApp):
    """Configuration WhatsApp absente, invalide ou non routable."""


class AccesWhatsAppAdminRefuse(ErreurWhatsApp):
    """Accès réservé aux administrateurs de l'établissement."""

    def __init__(self, message: str = "Action réservée aux administrateurs de l’établissement.") -> None:
        super().__init__(message)


class SignatureWebhookWhatsAppInvalide(ErreurWhatsApp):
    """Webhook WhatsApp non autorisé, signature invalide ou identité incohérente."""


class Fenetre24hExpiree(ErreurWhatsApp):
    """Envoi de message libre interdit hors de la fenêtre client de 24 heures."""

    def __init__(
        self,
        message: str = (
            "La fenêtre de 24 heures est expirée. Utilisez un modèle WhatsApp approuvé "
            "pour relancer la conversation."
        ),
    ) -> None:
        super().__init__(message)


class EnvoiWhatsAppBloqueHorsProd(ErreurWhatsApp):
    """Envoi WhatsApp réel bloqué hors environnement de production."""

    def __init__(
        self,
        message: str = (
            "L’envoi réel de messages WhatsApp est désactivé hors production "
            "(définissez WHATSAPP_AUTORISER_ENVOI_HORS_PROD=1 pour tester)."
        ),
    ) -> None:
        super().__init__(message)


class QuotaWhatsAppDepasse(ErreurWhatsApp):
    """Quota d'envois WhatsApp dépassé pour l'établissement."""

    def __init__(self, message: str = "Limite d’envois WhatsApp atteinte. Patientez un instant.") -> None:
        super().__init__(message)


def normaliser_wa_id(numero: str | None, indicatif_defaut: str = "33") -> str | None:
    """Normalise un numéro de téléphone en wa_id Meta (chiffres E.164 sans '+')."""
    if not numero:
        return None
    nettoye = _REGEX_CARACTERES_TEL.sub("", str(numero).strip())
    if not nettoye:
        return None

    if nettoye.startswith("+"):
        chiffres = _REGEX_CHIFFRES.sub("", nettoye[1:])
    elif nettoye.startswith("00"):
        chiffres = _REGEX_CHIFFRES.sub("", nettoye[2:])
    else:
        chiffres = _REGEX_CHIFFRES.sub("", nettoye)
        if indicatif_defaut == "33" and len(chiffres) == 10 and chiffres.startswith("0"):
            chiffres = f"33{chiffres[1:]}"
        elif chiffres.startswith("0") and indicatif_defaut:
            chiffres = f"{_REGEX_CHIFFRES.sub('', indicatif_defaut)}{chiffres[1:]}"

    # Gère le zéro national souvent saisi après +33, ex. "+33 (0)6 12 34 56 78".
    if indicatif_defaut == "33" and len(chiffres) == 12 and chiffres.startswith("330"):
        chiffres = f"33{chiffres[3:]}"

    if not chiffres or chiffres.startswith("0"):
        return None
    if len(chiffres) < 8 or len(chiffres) > 15:
        return None
    return chiffres


def formater_numero_affiche(wa_id: str | None) -> str:
    """Formate un wa_id (ex. '33612345678') pour l'affichage humain ('+33 6 12 34 56 78')."""
    if not wa_id:
        return "—"
    chiffres = _REGEX_CHIFFRES.sub("", wa_id)
    if not chiffres:
        return wa_id
    if chiffres.startswith("33") and len(chiffres) == 11:
        national = chiffres[2:]
        return (
            f"+33 {national[0]} {national[1:3]} {national[3:5]} "
            f"{national[5:7]} {national[7:9]}"
        )
    return f"+{chiffres}"


def hash_token_webhook(token: str) -> str:
    """Calcule l'empreinte SHA-256 hexadécimale d'un jeton d'URL webhook."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _en_utc(valeur: datetime) -> datetime:
    if valeur.tzinfo is None:
        return valeur.replace(tzinfo=UTC)
    return valeur.astimezone(UTC)


def expiration_fenetre_24h(dernier_message_client_le: datetime | None) -> datetime | None:
    """Retourne l'instant UTC de fermeture de la fenêtre de 24 h Meta, ou None."""
    if dernier_message_client_le is None:
        return None
    return _en_utc(dernier_message_client_le) + DUREE_FENETRE_24H


def fenetre_24h_ouverte(
    dernier_message_client_le: datetime | None,
    maintenant: datetime | None = None,
) -> bool:
    """Indique si la fenêtre client Meta de 24 heures autorise un message libre."""
    expiration = expiration_fenetre_24h(dernier_message_client_le)
    if expiration is None:
        return False
    ref = _en_utc(maintenant) if maintenant is not None else datetime.now(UTC)
    return ref < expiration
