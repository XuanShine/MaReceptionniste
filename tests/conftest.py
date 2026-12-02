import atexit
import os
import re
import shutil
import tempfile

import pytest
from nicegui.testing import User
from sqlalchemy import event
from sqlalchemy.pool import StaticPool
from sqlmodel import create_engine

# db.py lit DATABASE_URL à l'import : les tests ne doivent jamais ouvrir ma_receptionniste.db.
_DOSSIER = tempfile.mkdtemp(prefix="ma-receptionniste-tests-")
atexit.register(shutil.rmtree, _DOSSIER, ignore_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{_DOSSIER}/app.db"
os.environ["FACTURES_DIR"] = f"{_DOSSIER}/factures"
os.environ["APP_ENV"] = "test"
os.environ["WUBOOK_SYNC_AUTO"] = "0"

from ma_receptionniste import db  # noqa: E402
from ma_receptionniste.disponibilites_wubook import reinitialiser_etat_sync_disponibilites  # noqa: E402


@pytest.fixture
def position_planning() -> dict[str, object]:
    return {}


@pytest.fixture
def user(user: User, position_planning: dict[str, object]) -> User:
    lecture_position = re.compile(r"window\.__planning\?\.lirePosition\(\)")
    user.javascript_rules[lecture_position] = lambda _: position_planning or None
    return user


@pytest.fixture
def base(monkeypatch: pytest.MonkeyPatch):
    """Base en mémoire derrière get_session(), pour appeler saisie et consultations comme le font les pages."""
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)

    @event.listens_for(engine, "connect")
    def _activer_cles_etrangeres(dbapi_connection, _):
        dbapi_connection.execute("PRAGMA foreign_keys=ON")

    db.create_db_and_tables(engine)
    monkeypatch.setattr(db, "engine", engine)
    monkeypatch.setenv("FACTURES_DIR", tempfile.mkdtemp(dir=_DOSSIER))
    reinitialiser_etat_sync_disponibilites()
    return engine
