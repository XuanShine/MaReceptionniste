"""Restrictions synchronisées avec WuBook : plans de restrictions et restrictions journalières."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None

_HOTEL_ID_DEFAULT = sa.text("(NULLIF(current_setting('app.current_hotel_id'::text, true), ''::text))::integer")
_TABLES_RLS = ("plan_restriction", "restriction_journaliere")


def _hotel_id(table: str) -> tuple[sa.Column, sa.ForeignKeyConstraint]:
    return (
        sa.Column("hotel_id", sa.Integer(), server_default=_HOTEL_ID_DEFAULT, nullable=False),
        sa.ForeignKeyConstraint(
            ["hotel_id"], ["hotel.id"], name=op.f(f"fk_{table}_hotel_id_hotel"), ondelete="RESTRICT"
        ),
    )


def upgrade() -> None:
    op.add_column("hotel", sa.Column("wubook_restrictions_lues_le", sa.DateTime(timezone=True), nullable=True))

    op.create_table(
        "plan_restriction",
        sa.Column("id", sa.Integer(), nullable=False),
        *_hotel_id("plan_restriction"),
        sa.Column("wubook_id", sa.Integer(), nullable=True),
        sa.Column("nom", sa.String(), nullable=False),
        sa.Column("type_plan", sa.String(), nullable=False),
        sa.Column("regles", JSONB(none_as_null=True), nullable=True),
        sa.Column("a_supprimer", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("etat_reference", JSONB(none_as_null=True), nullable=True),
        sa.Column("etat_wubook", JSONB(none_as_null=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_plan_restriction")),
        sa.UniqueConstraint("hotel_id", "wubook_id", name="uq_plan_restriction_hotel_wubook_id"),
    )
    op.create_index(op.f("ix_plan_restriction_hotel_id"), "plan_restriction", ["hotel_id"], unique=False)

    op.create_table(
        "restriction_journaliere",
        sa.Column("plan_id", sa.Integer(), nullable=False),
        sa.Column("chambre_id", sa.Integer(), nullable=False),
        sa.Column("jour", sa.Date(), nullable=False),
        *_hotel_id("restriction_journaliere"),
        sa.Column("valeurs", JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("valeurs_reference", JSONB(none_as_null=True), nullable=True),
        sa.Column("valeurs_wubook", JSONB(none_as_null=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["plan_id"],
            ["plan_restriction.id"],
            name=op.f("fk_restriction_journaliere_plan_id_plan_restriction"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["chambre_id"],
            ["chambre_tarif.id"],
            name=op.f("fk_restriction_journaliere_chambre_id_chambre_tarif"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("plan_id", "chambre_id", "jour", name=op.f("pk_restriction_journaliere")),
    )
    op.create_index(op.f("ix_restriction_journaliere_hotel_id"), "restriction_journaliere", ["hotel_id"], unique=False)
    op.create_index(
        op.f("ix_restriction_journaliere_chambre_id"), "restriction_journaliere", ["chambre_id"], unique=False
    )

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
                GRANT SELECT, INSERT, UPDATE, DELETE
                    ON TABLE plan_restriction, restriction_journaliere TO app_runtime;
                GRANT USAGE, SELECT ON SEQUENCE plan_restriction_id_seq TO app_runtime;
            END IF;
        END
        $$;
        """
    )


def downgrade() -> None:
    op.drop_table("restriction_journaliere")
    op.drop_table("plan_restriction")
    op.drop_column("hotel", "wubook_restrictions_lues_le")
