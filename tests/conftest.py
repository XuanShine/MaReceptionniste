import atexit
import base64
import hashlib
import os
import re
import shutil
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic.config import Config
from faux_wubook import JETON, LCODE, FauxWubook, servir
from handling_rooms import HandlingRooms
from nicegui import Client, ui
from nicegui.testing import User
from nicegui.testing.user_notify import UserNotify
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import IllegalStateChangeError
from sqlalchemy.orm import close_all_sessions
from sqlmodel import SQLModel

from alembic import command

TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL",
    "postgresql+psycopg://app_runtime:dev-runtime@127.0.0.1:5432/ma_receptionniste_test",
)
TEST_DATABASE_MIGRATION_URL = os.environ.get(
    "TEST_DATABASE_MIGRATION_URL",
    "postgresql+psycopg://app_migrator:dev-migrator@127.0.0.1:5432/ma_receptionniste_test",
)

# db.py lit DATABASE_URL à l'import : la suite de tests cible la base PostgreSQL dédiée.
_DOSSIER = tempfile.mkdtemp(prefix="ma-receptionniste-tests-")
atexit.register(shutil.rmtree, _DOSSIER, ignore_errors=True)
os.environ["DATABASE_URL"] = TEST_DATABASE_URL
os.environ["DATABASE_MIGRATION_URL"] = TEST_DATABASE_MIGRATION_URL
os.environ["FACTURES_DIR"] = f"{_DOSSIER}/factures"
os.environ["APP_ENV"] = "test"
os.environ["WUBOOK_SYNC_AUTO"] = "0"
os.environ["PIN_SECRET"] = "test-pin-secret-pour-la-suite-de-tests-64-caracteres-minimum-0123456"
os.environ["STORAGE_SECRET"] = "test-storage-secret-pour-la-suite-de-tests-64-caracteres-minimum-0123"
_TEST_ENCRYPTION_KEY = base64.urlsafe_b64encode(hashlib.sha256(b"ma-receptionniste-tests-key").digest()).decode("ascii")
os.environ["DATA_ENCRYPTION_KEY"] = _TEST_ENCRYPTION_KEY
for _cle_externe in (
    "S3_ENDPOINT_URL",
    "REDIS_URL",
    "NICEGUI_REDIS_URL",
    "GOTENBERG_URL",
    "SMTP_HOST",
    "SMTP_PORT",
    "SMTP_SECURITY",
    "SMTP_USER",
    "SMTP_PASSWORD",
    "SMTP_FROM",
    "SMTP_TIMEOUT",
    "MICROSOFT_OAUTH_CLIENT_ID",
    "MICROSOFT_OAUTH_CLIENT_SECRET",
    "MICROSOFT_OAUTH_TENANT",
    "EMAIL_AUTORISER_SMTP_LOCAL",
    "EMAIL_RATE_LIMIT_PAR_HEURE",
    "WHATSAPP_AUTORISER_ENVOI_HORS_PROD",
    "WHATSAPP_RATE_LIMIT_PAR_MINUTE",
    "APP_PUBLIC_URL",
    "APP_DOMAIN",
):
    os.environ.pop(_cle_externe, None)

from ma_receptionniste import db, stockage, wired  # noqa: E402
from ma_receptionniste.cache_redis import reinitialiser_cache_tests  # noqa: E402
from ma_receptionniste.consultations import uuid_reservation  # noqa: E402
from ma_receptionniste.disponibilites_wubook import reinitialiser_etat_sync_disponibilites  # noqa: E402
from ma_receptionniste.facturation import aujourd_hui_hotel  # noqa: E402
from ma_receptionniste.models import Hotel, LiaisonWubook  # noqa: E402
from ma_receptionniste.tarifs_wubook import reinitialiser_etat_sync_tarifs  # noqa: E402
from ma_receptionniste.tenant import contexte_hotel  # noqa: E402
from ma_receptionniste.wubook import enregistrer_config_wubook_hotel  # noqa: E402

_RACINE = Path(__file__).resolve().parents[1]


def url_reservation(reservation_id: int) -> str:
    reservation_uuid = uuid_reservation(reservation_id)
    assert reservation_uuid is not None, f"Réservation introuvable pour UUID : {reservation_id}"
    return f"/reservations/{reservation_uuid}"


def _fermer_sessions_proprement() -> None:
    for _ in range(10):
        try:
            close_all_sessions()
            return
        except IllegalStateChangeError:
            time.sleep(0.05)
    close_all_sessions()


def _vider_tables_postgres(migrator_engine: Engine) -> None:
    _fermer_sessions_proprement()
    tables = ", ".join(sorted(SQLModel.metadata.tables.keys()))
    with migrator_engine.begin() as connexion:
        connexion.execute(text("SET LOCAL lock_timeout = '5s'"))
        connexion.execute(text(f"TRUNCATE TABLE {tables} RESTART IDENTITY CASCADE"))


@pytest.fixture(scope="session", autouse=True)
def migrator_engine() -> Iterator[Engine]:
    cfg = Config(str(_RACINE / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", TEST_DATABASE_MIGRATION_URL)
    command.upgrade(cfg, "head")
    moteur = create_engine(TEST_DATABASE_MIGRATION_URL, pool_pre_ping=True)
    try:
        yield moteur
    finally:
        moteur.dispose()
        db.engine.dispose()


@pytest.fixture(autouse=True)
def _environnement_test(monkeypatch: pytest.MonkeyPatch, migrator_engine: Engine) -> Iterator[int]:
    for cle in (
        "S3_ENDPOINT_URL",
        "REDIS_URL",
        "NICEGUI_REDIS_URL",
        "GOTENBERG_URL",
        "SMTP_HOST",
        "SMTP_PORT",
        "SMTP_SECURITY",
        "SMTP_USER",
        "SMTP_PASSWORD",
        "SMTP_FROM",
        "SMTP_TIMEOUT",
        "MICROSOFT_OAUTH_CLIENT_ID",
        "MICROSOFT_OAUTH_CLIENT_SECRET",
        "MICROSOFT_OAUTH_TENANT",
        "EMAIL_AUTORISER_SMTP_LOCAL",
        "EMAIL_RATE_LIMIT_PAR_HEURE",
        "APP_PUBLIC_URL",
        "APP_DOMAIN",
    ):
        monkeypatch.delenv(cle, raising=False)
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("WUBOOK_SYNC_AUTO", "0")
    monkeypatch.setenv("PIN_SECRET", os.environ["PIN_SECRET"])
    monkeypatch.setenv("STORAGE_SECRET", os.environ["STORAGE_SECRET"])
    monkeypatch.setenv("DATA_ENCRYPTION_KEY", _TEST_ENCRYPTION_KEY)
    monkeypatch.setenv("FACTURES_DIR", tempfile.mkdtemp(dir=_DOSSIER))
    monkeypatch.setattr(HandlingRooms, "fetch_rooms", lambda self: [])

    stockage._S3_CACHE = None
    reinitialiser_cache_tests()
    reinitialiser_etat_sync_disponibilites()
    reinitialiser_etat_sync_tarifs()
    _vider_tables_postgres(migrator_engine)

    with db.get_session_globale() as session:
        hotel = Hotel(
            slug="hotel-panorama",
            nom="Hôtel Panorama",
            actif=True,
            wubook_liaison=LiaisonWubook.cle_api,
        )
        session.add(hotel)
        session.commit()
        hotel_id = hotel.id

    try:
        with contexte_hotel(hotel_id):
            with db.get_session(hotel_id) as session:
                db.initialiser_donnees_hotel(session, hotel_id)
                session.commit()
            yield hotel_id
    finally:
        _fermer_sessions_proprement()


@pytest.fixture
def hotel_defaut_id(_environnement_test: int) -> int:
    return _environnement_test


@pytest.fixture
def base(_environnement_test: int) -> Engine:
    """Moteur PostgreSQL applicatif (app_runtime sous RLS) prêt avec Hôtel Panorama actif."""
    return db.engine


@pytest.fixture
def faux_wubook(base: Engine, monkeypatch: pytest.MonkeyPatch) -> Iterator[FauxWubook]:
    """Serveur WuBook simulé, auquel l'hôtel est relié avec un horizon de dix jours."""
    enregistrer_config_wubook_hotel(lcode=str(LCODE), token=JETON, sync_horizon_jours=10)
    faux = FauxWubook(aujourd_hui_hotel())
    with servir(faux) as url:
        monkeypatch.setattr(wired, "URL_WIRED", url)
        yield faux


@pytest.fixture
def position_planning() -> dict[str, object]:
    return {}


@pytest.fixture
def user(user: User, position_planning: dict[str, object]) -> User:
    lecture_position = re.compile(r"window\.__planning\?\.lirePosition\(\)")
    user.javascript_rules[lecture_position] = lambda _: position_planning or None
    ouvrir_origine = user.open

    async def ouvrir_en_remplacant_onglet(path: str, *, clear_forward_history: bool = True) -> Client:
        ancien_client = user.client
        if ancien_client is not None and not ancien_client.is_deleted and ancien_client.id in Client.instances:
            ancien_client.delete()
        return await ouvrir_origine(path, clear_forward_history=clear_forward_history)

    user.open = ouvrir_en_remplacant_onglet  # type: ignore[method-assign]
    return user


@pytest.fixture
def notify_realiste(monkeypatch: pytest.MonkeyPatch) -> None:
    """Force ui.notify à évaluer ui.context.client comme dans un vrai navigateur.

    Le simulateur NiceGUI remplace ui.notify par UserNotify sans accéder au contexte
    de la page, ce qui masquait les erreurs après suppression d'un dialogue.
    """
    original = UserNotify.__call__

    def appel_avec_contexte(self: UserNotify, *args, **kwargs) -> None:
        _ = ui.context.client
        original(self, *args, **kwargs)

    monkeypatch.setattr(UserNotify, "__call__", appel_avec_contexte)
