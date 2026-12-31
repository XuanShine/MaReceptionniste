import hashlib
import hmac
import secrets
from dataclasses import dataclass
from time import time
from urllib.parse import urlencode

from fastapi import Request
from fastapi.responses import PlainTextResponse, RedirectResponse
from nicegui import Client, app, run
from sqlmodel import Session, select
from starlette.middleware.base import BaseHTTPMiddleware

from ma_receptionniste.cache_redis import doit_rafraichir_ttl_session_nicegui, rafraichir_ttl_session_nicegui
from ma_receptionniste.chiffrement import est_production
from ma_receptionniste.db import get_session_globale
from ma_receptionniste.models import Hotel, LiaisonWubook, User, UtilisateurHotel
from ma_receptionniste.page_erreur import reponse_acces_refuse
from ma_receptionniste.tenant import contexte_hotel, hotel_id_courant

CHEMIN_VERROUILLAGE = "/session/verrouillee"
CHEMIN_CHOIX_HOTEL = "/choisir-hotel"
CHEMIN_ADMIN_HOTELS = "/admin/hotels"
CHEMIN_MOT_DE_PASSE_OUBLIE = "/mot-de-passe-oublie"
CHEMIN_REINITIALISER_MOT_DE_PASSE = "/reinitialiser-mot-de-passe"
CHEMIN_INSCRIPTION = "/inscription"
CHEMIN_CONFIRMER_INSCRIPTION = "/inscription/confirmer"
CHEMIN_CGV = "/cgv"
CHEMIN_OAUTH_MICROSOFT_CALLBACK = "/parametres/email/oauth/microsoft/callback"
PREFIXE_PAIEMENT_PUBLIC = "/p/"
PREFIXE_WEBHOOK_PAIEMENT = "/webhooks/paiements/"
PREFIXE_WEBHOOK_WHATSAPP = "/webhooks/wa/"
PUBLIC_ROUTES = {
    "/login",
    CHEMIN_VERROUILLAGE,
    CHEMIN_MOT_DE_PASSE_OUBLIE,
    CHEMIN_REINITIALISER_MOT_DE_PASSE,
    CHEMIN_INSCRIPTION,
    CHEMIN_CONFIRMER_INSCRIPTION,
    CHEMIN_CGV,
    "/favicon.ico",
    "/healthz",
    "/readyz",
}
MIN_PASSWORD_LENGTH = 8
DUREE_SESSION = 30 * 60

_SCRYPT_N, _SCRYPT_R, _SCRYPT_P = 2**14, 8, 1


class EmailDejaUtilise(ValueError):
    pass


@dataclass(frozen=True)
class SessionReception:
    user_id: int
    hotel_id: int | None
    generation: str
    echeance: float
    version_session: int = 0

    @property
    def verrouillee(self) -> bool:
        return time() >= self.echeance


@dataclass(frozen=True)
class ContexteRequeteAuth:
    user: User
    hotel: Hotel | None
    est_admin_hotel: bool
    nb_hotels_actifs: int
    menu_abonnement: bool = False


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


_HASH_FACTICE = hash_password("mot-de-passe-factice-protection-timing")


def normalize_email(email: str) -> str:
    return email.strip().lower()


def register_user(
    session: Session,
    email: str,
    nom: str,
    password: str,
    *,
    hotel_id: int | None = None,
    est_admin: bool = False,
    est_super_admin: bool = False,
    rattacher_hotel: bool = True,
) -> User:
    email = normalize_email(email)
    if session.exec(select(User).where(User.email == email)).first():
        raise EmailDejaUtilise(email)
    user = User(
        email=email,
        nom=nom.strip(),
        password_hash=hash_password(password),
        est_super_admin=est_super_admin,
    )
    session.add(user)
    session.flush()
    if rattacher_hotel:
        cible_hotel_id = hotel_id if hotel_id is not None else hotel_id_courant()
        if cible_hotel_id is not None:
            session.add(
                UtilisateurHotel(
                    user_id=user.id,
                    hotel_id=cible_hotel_id,
                    est_admin=est_admin,
                    actif=True,
                )
            )
    session.commit()
    session.refresh(user)
    return user


def authenticate(session: Session, email: str, password: str) -> User | None:
    user = session.exec(select(User).where(User.email == normalize_email(email))).first()
    if user is None:
        verify_password(password, _HASH_FACTICE)
        return None
    if not user.actif or not verify_password(password, user.password_hash):
        return None
    return user


def hotels_actifs_utilisateur(user_id: int) -> list[Hotel]:
    with get_session_globale() as session:
        hotels = list(
            session.exec(
                select(Hotel)
                .join(UtilisateurHotel, UtilisateurHotel.hotel_id == Hotel.id)
                .where(
                    UtilisateurHotel.user_id == user_id,
                    UtilisateurHotel.actif.is_(True),
                    Hotel.actif.is_(True),
                )
                .order_by(Hotel.est_template.asc(), Hotel.nom.asc(), Hotel.id.asc())
            ).all()
        )
        for hotel in hotels:
            session.expunge(hotel)
        return hotels


def adhesion_utilisateur(user_id: int, hotel_id: int) -> UtilisateurHotel | None:
    with get_session_globale() as session:
        adhesion = session.get(UtilisateurHotel, (user_id, hotel_id))
        if adhesion is None or not adhesion.actif:
            return None
        session.expunge(adhesion)
        return adhesion


def hotel_courant_info() -> Hotel | None:
    hid = hotel_id_courant()
    if hid is None:
        try:
            etat = lire_session()
            hid = etat.hotel_id if etat is not None else None
        except RuntimeError:
            hid = None
    if hid is None:
        return None
    with get_session_globale() as session:
        hotel = session.get(Hotel, hid)
        if hotel is not None:
            session.expunge(hotel)
        return hotel


def login_user(user: User, *, hotel: Hotel | None = None) -> None:
    cible = hotel
    if cible is None and user.id is not None:
        actifs = hotels_actifs_utilisateur(user.id)
        if len(actifs) == 1:
            cible = actifs[0]
    _ouvrir_session(user, cible, secrets.token_urlsafe(16))


def selectionner_hotel(hotel: Hotel) -> None:
    stockage = app.storage.user
    if stockage.get("user_id") is None:
        return
    if stockage.get("hotel_id") != hotel.id:
        stockage.pop("reservation_ouverte", None)
    stockage.update(
        hotel_id=hotel.id,
        hotel_uuid=hotel.uuid,
        hotel_nom=hotel.nom,
        generation_session=secrets.token_urlsafe(16),
        echeance_session=time() + DUREE_SESSION,
    )


def _ouvrir_session(user: User, hotel: Hotel | None, generation: str) -> None:
    if app.storage.user.get("user_id") != user.id or app.storage.user.get("hotel_id") != (hotel.id if hotel else None):
        app.storage.user.pop("reservation_ouverte", None)
    app.storage.user.update(
        user_id=user.id,
        nom=user.nom,
        hotel_id=hotel.id if hotel is not None else None,
        hotel_uuid=hotel.uuid if hotel is not None else None,
        hotel_nom=hotel.nom if hotel is not None else None,
        generation_session=generation,
        echeance_session=time() + DUREE_SESSION,
        version_session=user.version_session,
    )


def lire_session() -> SessionReception | None:
    stockage = app.storage.user
    user_id = stockage.get("user_id")
    hotel_id = stockage.get("hotel_id")
    generation = stockage.get("generation_session")
    echeance = stockage.get("echeance_session")
    version_session = stockage.get("version_session", 0)
    hotel_valide = hotel_id is None or (isinstance(hotel_id, int) and not isinstance(hotel_id, bool))
    if (
        isinstance(user_id, int)
        and not isinstance(user_id, bool)
        and hotel_valide
        and isinstance(generation, str)
        and isinstance(echeance, int | float)
        and isinstance(version_session, int)
        and not isinstance(version_session, bool)
    ):
        return SessionReception(user_id, hotel_id, generation, echeance, version_session)
    return None


def generation_navigateur() -> str | None:
    return app.storage.user.get("generation_session")


def confirmer_releve(avant: SessionReception, user: User) -> bool:
    actuelle = lire_session()
    if actuelle != avant or avant.hotel_id is None:
        return False
    generation = avant.generation if avant.user_id == user.id else secrets.token_urlsafe(16)
    hotel = None
    with get_session_globale() as session:
        hotel = session.get(Hotel, avant.hotel_id)
        if hotel is not None:
            session.expunge(hotel)
    _ouvrir_session(user, hotel, generation)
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
    with get_session_globale() as session:
        user = session.get(User, etat.user_id)
        if user is None or not user.actif or user.version_session != etat.version_session:
            return None
        session.expunge(user)
        return user


def est_admin_hotel_courant() -> bool:
    user = current_user()
    if user is None or user.id is None or not user.actif:
        return False
    hid = hotel_id_courant()
    if hid is None:
        etat = lire_session()
        hid = etat.hotel_id if etat is not None else None
    if hid is None:
        return False
    adhesion = adhesion_utilisateur(user.id, hid)
    return adhesion is not None and adhesion.actif and adhesion.est_admin


def est_super_admin_courant() -> bool:
    user = current_user()
    return bool(user is not None and user.actif and user.est_super_admin)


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
    return (
        montage is not None
        and montage.generation == etat.generation
        and montage.hotel_id == etat.hotel_id
        and not etat.verrouillee
    )


def _verifier_hotel_actif(user_id: int, hotel_id: int) -> Hotel | None:
    with get_session_globale() as session:
        hotel = session.get(Hotel, hotel_id)
        adhesion = session.get(UtilisateurHotel, (user_id, hotel_id))
        if hotel is None or not hotel.actif or adhesion is None or not adhesion.actif:
            return None
        session.expunge(hotel)
        return hotel


def _charger_auth_requete(
    user_id: int, version_session: int
) -> tuple[User | None, list[tuple[Hotel, UtilisateurHotel]]]:
    """Charge l'utilisateur et ses adhésions actives en une seule session DB."""
    with get_session_globale() as session:
        user = session.get(User, user_id)
        if user is None or not user.actif or user.version_session != version_session:
            return None, []
        paires = list(
            session.exec(
                select(Hotel, UtilisateurHotel)
                .join(UtilisateurHotel, UtilisateurHotel.hotel_id == Hotel.id)
                .where(
                    UtilisateurHotel.user_id == user_id,
                    UtilisateurHotel.actif.is_(True),
                    Hotel.actif.is_(True),
                )
                .order_by(Hotel.est_template.asc(), Hotel.nom.asc(), Hotel.id.asc())
            ).all()
        )
        session.expunge_all()
        return user, paires


class AuthMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        reponse = await self._dispatch_interne(request, call_next)
        if not est_production():
            reponse.headers.setdefault("X-Robots-Tag", "noindex, nofollow")
        if request.url.path in {
            CHEMIN_MOT_DE_PASSE_OUBLIE,
            CHEMIN_REINITIALISER_MOT_DE_PASSE,
            CHEMIN_CONFIRMER_INSCRIPTION,
            CHEMIN_OAUTH_MICROSOFT_CALLBACK,
        } or request.url.path.startswith(
            (PREFIXE_PAIEMENT_PUBLIC, PREFIXE_WEBHOOK_PAIEMENT, PREFIXE_WEBHOOK_WHATSAPP)
        ):
            reponse.headers["Cache-Control"] = "no-store"
            reponse.headers["Referrer-Policy"] = "no-referrer"
            reponse.headers["X-Robots-Tag"] = "noindex, nofollow"
        return reponse

    async def _dispatch_interne(self, request: Request, call_next):
        path = request.url.path
        client_upload = None
        if path.startswith("/_nicegui/client/"):
            client_upload = path.removeprefix("/_nicegui/client/").split("/", 1)[0]
        elif (
            path in PUBLIC_ROUTES
            or path.startswith(
                (
                    "/_nicegui/",
                    "/_nicegui_ws/",
                    PREFIXE_PAIEMENT_PUBLIC,
                    PREFIXE_WEBHOOK_PAIEMENT,
                    PREFIXE_WEBHOOK_WHATSAPP,
                )
            )
            or path == "/api/v1"
            or path.startswith("/api/v1/")
        ):
            return await call_next(request)

        session_id = request.session.get("id")
        if isinstance(session_id, str) and session_id and doit_rafraichir_ttl_session_nicegui(session_id):
            await run.io_bound(rafraichir_ttl_session_nicegui, session_id)

        etat = lire_session()
        if client_upload is not None:
            client = Client.instances.get(client_upload)
            user = current_user() if etat is not None else None
            if (
                etat is None
                or client is None
                or client.request.session.get("id") != request.session.get("id")
                or not autoriser_page(client.request, etat)
                or user is None
            ):
                return PlainTextResponse("Session indisponible", status_code=403)
            chemin_client = client.request.url.path
            if chemin_client.startswith("/admin/"):
                if not user.est_super_admin:
                    return PlainTextResponse("Session indisponible", status_code=403)
                return await call_next(request)
            if etat.hotel_id is None or _verifier_hotel_actif(user.id, etat.hotel_id) is None:
                return PlainTextResponse("Session indisponible", status_code=403)
            with contexte_hotel(etat.hotel_id):
                return await call_next(request)

        if etat is None:
            return RedirectResponse(adresse_auth("/login", cible_locale(request)))

        user, paires = await run.io_bound(_charger_auth_requete, etat.user_id, etat.version_session)
        if user is None:
            logout_user()
            return RedirectResponse(adresse_auth("/login", cible_locale(request)))

        if etat.verrouillee:
            return RedirectResponse(adresse_auth(CHEMIN_VERROUILLAGE, cible_locale(request)))

        if path == CHEMIN_ADMIN_HOTELS or path.startswith("/admin/"):
            if not user.est_super_admin:
                return reponse_acces_refuse("Accès réservé au super-administrateur.")
            request.state.session_reception = etat
            request.state.auth_context = ContexteRequeteAuth(
                user=user,
                hotel=None,
                est_admin_hotel=False,
                nb_hotels_actifs=len(paires),
            )
            with contexte_hotel(None):
                return await call_next(request)

        if path == CHEMIN_CHOIX_HOTEL:
            request.state.session_reception = etat
            request.state.auth_context = ContexteRequeteAuth(
                user=user,
                hotel=None,
                est_admin_hotel=False,
                nb_hotels_actifs=len(paires),
            )
            with contexte_hotel(None):
                return await call_next(request)

        par_hotel_id = {h.id: (h, adh) for h, adh in paires if h.id is not None}
        hotel: Hotel | None = None
        adhesion: UtilisateurHotel | None = None
        if etat.hotel_id is not None:
            paire = par_hotel_id.get(etat.hotel_id)
            if paire is not None:
                hotel, adhesion = paire
            else:
                app.storage.user.update(
                    hotel_id=None,
                    hotel_uuid=None,
                    hotel_nom=None,
                    generation_session=secrets.token_urlsafe(16),
                )
                etat = lire_session()

        if hotel is None:
            if len(paires) == 1:
                hotel, adhesion = paires[0]
                selectionner_hotel(hotel)
                etat = lire_session()
            elif len(paires) > 1:
                return RedirectResponse(adresse_auth(CHEMIN_CHOIX_HOTEL, cible_locale(request)))
            elif user.est_super_admin:
                return RedirectResponse(CHEMIN_ADMIN_HOTELS)
            else:
                logout_user()
                return RedirectResponse(adresse_auth("/login", cible_locale(request)))

        if app.storage.user.get("hotel_nom") != hotel.nom or app.storage.user.get("hotel_uuid") != hotel.uuid:
            app.storage.user.update(hotel_nom=hotel.nom, hotel_uuid=hotel.uuid)

        assert etat is not None and etat.hotel_id == hotel.id
        est_admin_hotel = bool(adhesion is not None and adhesion.est_admin)
        menu_abonnement = False
        if est_admin_hotel and not hotel.est_template and hotel.id is not None:
            if hotel.wubook_liaison == LiaisonWubook.aucune:
                menu_abonnement = True
            else:
                from ma_receptionniste.abonnements import a_un_abonnement

                menu_abonnement = await run.io_bound(a_un_abonnement, hotel.id)
        request.state.session_reception = etat
        request.state.auth_context = ContexteRequeteAuth(
            user=user,
            hotel=hotel,
            est_admin_hotel=est_admin_hotel,
            nb_hotels_actifs=len(paires),
            menu_abonnement=menu_abonnement,
        )
        with contexte_hotel(hotel.id):
            return await call_next(request)
