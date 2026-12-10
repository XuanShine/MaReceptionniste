import base64
import hashlib
import os

from cryptography.fernet import Fernet, InvalidToken

_ENVIRONNEMENTS_PROD = {"prod", "production"}
_CLE_DEV_FALLBACK = base64.urlsafe_b64encode(hashlib.sha256(b"ma-receptionniste-dev-encryption-key").digest())


class ErreurChiffrement(ValueError):
    """Erreur de configuration ou de déchiffrement des secrets en base."""


def est_production() -> bool:
    return (os.environ.get("APP_ENV") or "").strip().lower() in _ENVIRONNEMENTS_PROD


def _obtenir_fernet() -> Fernet:
    brut = (os.environ.get("DATA_ENCRYPTION_KEY") or "").strip()
    if not brut:
        if est_production():
            raise RuntimeError("DATA_ENCRYPTION_KEY doit être configurée en production.")
        return Fernet(_CLE_DEV_FALLBACK)
    try:
        return Fernet(brut.encode("ascii"))
    except (ValueError, UnicodeEncodeError) as erreur:
        raise RuntimeError(
            "DATA_ENCRYPTION_KEY doit être une clé Fernet valide (32 octets encodés en base64 url-safe)."
        ) from erreur


def valider_cle_chiffrement() -> None:
    _obtenir_fernet()


def chiffrer_secret(valeur: str) -> str:
    if not valeur:
        return ""
    return _obtenir_fernet().encrypt(valeur.encode("utf-8")).decode("ascii")


def dechiffrer_secret(jeton: str) -> str:
    if not jeton:
        return ""
    try:
        return _obtenir_fernet().decrypt(jeton.encode("ascii")).decode("utf-8")
    except (InvalidToken, UnicodeEncodeError, UnicodeDecodeError) as erreur:
        raise ErreurChiffrement("Impossible de déchiffrer le secret enregistré.") from erreur
