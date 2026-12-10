from io import StringIO
from pathlib import Path

from alembic.config import Config
from sqlalchemy import Engine, text

from alembic import command
from tests.conftest import TEST_DATABASE_MIGRATION_URL

_RACINE = Path(__file__).resolve().parents[1]


def _alembic_config(stdout: StringIO | None = None) -> Config:
    chemin = str(_RACINE / "alembic.ini")
    cfg = Config(chemin, stdout=stdout) if stdout is not None else Config(chemin)
    cfg.set_main_option("sqlalchemy.url", TEST_DATABASE_MIGRATION_URL)
    return cfg


def test_alembic_aucune_derive_modele(migrator_engine: Engine) -> None:
    del migrator_engine
    command.check(_alembic_config())


def test_alembic_cycle_downgrade_et_upgrade(migrator_engine: Engine) -> None:
    cfg = _alembic_config()
    try:
        command.downgrade(cfg, "base")
        with migrator_engine.connect() as conn:
            tables = {
                row[0]
                for row in conn.execute(
                    text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
                )
            }
        assert tables - {"alembic_version"} == set()

        command.upgrade(cfg, "head")
        command.check(cfg)

        with migrator_engine.connect() as conn:
            rls_tables = {
                row[0]
                for row in conn.execute(
                    text(
                        "SELECT relname FROM pg_class c "
                        "JOIN pg_namespace n ON n.oid = c.relnamespace "
                        "WHERE n.nspname = 'public' AND c.relkind = 'r' "
                        "AND c.relrowsecurity AND c.relforcerowsecurity"
                    )
                )
            }
            policies = conn.execute(
                text("SELECT COUNT(*) FROM pg_policies WHERE schemaname = 'public' AND policyname = 'isolation_hotel'")
            ).scalar_one()
        assert len(rls_tables) == 30
        assert policies == 30
    finally:
        command.upgrade(cfg, "head")
