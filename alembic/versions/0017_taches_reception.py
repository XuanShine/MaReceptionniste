"""Tâches de la réception, ponctuelles ou régulières."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None

_HOTEL_ID_DEFAULT = sa.text("(NULLIF(current_setting('app.current_hotel_id'::text, true), ''::text))::integer")
_TABLES_RLS = ("tache_reception", "realisation_tache")


def upgrade() -> None:
    op.create_table(
        "tache_reception",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("hotel_id", sa.Integer(), server_default=_HOTEL_ID_DEFAULT, nullable=False),
        sa.Column("libelle", sa.String(length=200), nullable=False),
        sa.Column("type_tache", sa.String(), nullable=False),
        sa.Column("date_debut", sa.Date(), nullable=False),
        sa.Column("jours_semaine", JSONB(), server_default=sa.text("'[]'"), nullable=False),
        sa.Column("cree_le", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.ForeignKeyConstraint(
            ["hotel_id"], ["hotel.id"], name=op.f("fk_tache_reception_hotel_id_hotel"), ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tache_reception")),
    )
    op.create_index(op.f("ix_tache_reception_hotel_id"), "tache_reception", ["hotel_id"], unique=False)

    op.create_table(
        "realisation_tache",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("hotel_id", sa.Integer(), server_default=_HOTEL_ID_DEFAULT, nullable=False),
        sa.Column("tache_id", sa.Integer(), nullable=False),
        sa.Column("jour", sa.Date(), nullable=False),
        sa.Column("fait_le", sa.DateTime(timezone=True), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(
            ["hotel_id"], ["hotel.id"], name=op.f("fk_realisation_tache_hotel_id_hotel"), ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["tache_id"],
            ["tache_reception.id"],
            name=op.f("fk_realisation_tache_tache_id_tache_reception"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["utilisateur.id"], name=op.f("fk_realisation_tache_user_id_utilisateur"), ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_realisation_tache")),
        sa.UniqueConstraint("tache_id", "jour", name="uq_realisation_tache_tache_jour"),
    )
    op.create_index(op.f("ix_realisation_tache_hotel_id"), "realisation_tache", ["hotel_id"], unique=False)
    op.create_index(op.f("ix_realisation_tache_jour"), "realisation_tache", ["jour"], unique=False)

    for table in _TABLES_RLS:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(f"""
            CREATE POLICY isolation_hotel ON {table}
            FOR ALL TO PUBLIC
            USING (hotel_id = NULLIF(current_setting('app.current_hotel_id', true), '')::integer)
            WITH CHECK (hotel_id = NULLIF(current_setting('app.current_hotel_id', true), '')::integer)
        """)

    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_runtime') THEN
                GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE tache_reception, realisation_tache TO app_runtime;
                GRANT USAGE, SELECT ON SEQUENCE tache_reception_id_seq, realisation_tache_id_seq TO app_runtime;
            END IF;
        END
        $$;
        """
    )


def downgrade() -> None:
    op.drop_table("realisation_tache")
    op.drop_table("tache_reception")
