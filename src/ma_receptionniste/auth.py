import hashlib
import hmac
import secrets
from dataclasses import dataclass
from time import time
from urllib.parse import urlencode

from fastapi import Request
from fastapi.responses import PlainTextResponse, RedirectResponse
from nicegui import Client, app
from sqlmodel import Session, select
from starlette.middleware.base import BaseHTTPMiddleware

from ma_receptionniste.db import get_session
from ma_receptionniste.models import User

CHEMIN_VERROUILLAGE = "/session/verrouillee"
PUBLIC_ROUTES = {"/login", CHEMIN_VERROUILLAGE}
MIN_PASSWORD_LENGTH = 4
DUREE_SESSION = 30 * 60

_SCRYPT_N, _SCRYPT_R, _SCRYPT_P = 2**14, 8, 1


class EmailDejaUtilise(ValueError):
    pass


@dataclass(frozen=True)
class SessionReception:
    user_id: int
    generation: str
    echeance: float

    @property
    def verrouillee(self) -> bool:
        return time() >= self.echeance


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P)
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${salt.hex()}${digest.hex()}"


def verify_password(password: str, password_hash: str) -> bool:
    try:
        algo, n, r, p, salt, digest = password_hash.split("$")
    except ValueError:
        return False
    if algo != "scrypt":
        return False
    candidate = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p))
    return hmac.compare_digest(candidate, bytes.fromhex(digest))


def normalize_email(email: str) -> str:
    return email.strip().lower()


def register_user(session: Session, email: str, nom: str, password: str) -> User:
    email = normalize_email(email)
    if session.exec(select(User).where(User.email == email)).first():
        raise EmailDejaUtilise(email)
    user = User(email=email, nom=nom.strip(), password_hash=hash_password(password))
    session.add(user)
    session.commit()
    session.refresh(user)
    return user


def authenticate(session: Session, email: str, password: str) -> User | None:
    user = session.exec(select(User).where(User.email == normalize_email(email))).first()
    if user is None or not user.actif or not verify_password(password, user.password_hash):
        return None
    return user


def login_user(user: User) -> None:
    _ouvrir_session(user, secrets.token_urlsafe(16))


def _ouvrir_session(user: User, generation: str) -> None:
    if app.storage.user.get("user_id") != user.id:
        app.storage.user.pop("reservation_ouverte", None)
    app.storage.user.update(
        user_id=user.id, nom=user.nom, generation_session=generation, echeance_session=time() + DUREE_SESSION
    )


def lire_session() -> SessionReception | None:
    stockage = app.storage.user
    user_id = stockage.get("user_id")
    generation = stockage.get("generation_session")
    echeance = stockage.get("echeance_session")
    if isinstance(user_id, int) and isinstance(generation, str) and isinstance(echeance, int | float):
        return SessionReception(user_id, generation, echeance)
    return None


def generation_navigateur() -> str | None:
    return app.storage.user.get("generation_session")


def confirmer_releve(avant: SessionReception, user: User) -> bool:
    if lire_session() != avant:
        return False
    generation = avant.generation if avant.user_id == user.id else secrets.token_urlsafe(16)
    _ouvrir_session(user, generation)
    return True


def logout_user() -> None:
    stockage = app.storage.user
    if "user_id" in stockage:
        stockage.clear()
        stockage["generation_session"] = secrets.token_urlsafe(16)


def current_user(*, ignorer_echeance: bool = False) -> User | None:
    etat = lire_session()
    if etat is None or (not ignorer_echeance and etat.verrouillee):
        return None
    with get_session() as session:
        user = session.get(User, etat.user_id)
        return user if user is not None and user.actif else None


def safe_redirect(target: str | None) -> str:
    if (
        not target
        or not target.startswith("/")
        or target.startswith("//")
        or "\\" in target
        or any(ord(caractere) < 32 for caractere in target)
    ):
        return "/"
    return target


def adresse_auth(chemin: str, cible: str) -> str:
    return f"{chemin}?{urlencode({'redirect_to': safe_redirect(cible)})}"


def cible_locale(request: Request) -> str:
    chemin = request.url.path
    return f"{chemin}?{request.url.query}" if request.url.query else chemin


def autoriser_page(request: Request, etat: SessionReception) -> bool:
    montage = getattr(request.state, "session_reception", None)
    return montage is not None and montage.generation == etat.generation and not etat.verrouillee


class AuthMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        client_upload = None
        if path.startswith("/_nicegui/client/"):
            client_upload = path.removeprefix("/_nicegui/client/").split("/", 1)[0]
        elif path in PUBLIC_ROUTES or path.startswith(("/_nicegui/", "/_nicegui_ws/")):
            return await call_next(request)

        etat = lire_session()
        if client_upload is not None:
            client = Client.instances.get(client_upload)
            if (
                etat is None
                or client is None
                or client.request.session["id"] != request.session["id"]
                or not autoriser_page(client.request, etat)
                or current_user() is None
            ):
                return PlainTextResponse("Session indisponible", status_code=403)
        elif etat is None or current_user(ignorer_echeance=True) is None:
            logout_user()
            return RedirectResponse(adresse_auth("/login", cible_locale(request)))
        elif etat.verrouillee:
            return RedirectResponse(adresse_auth(CHEMIN_VERROUILLAGE, cible_locale(request)))

        request.state.session_reception = etat
        return await call_next(request)
