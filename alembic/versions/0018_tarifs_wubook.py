"""Tarifs synchronisés avec WuBook : chambres, plans tarifaires, prix par jour et variations entre chambres."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None

_HOTEL_ID_DEFAULT = sa.text("(NULLIF(current_setting('app.current_hotel_id'::text, true), ''::text))::integer")
_TABLES_RLS = ("chambre_tarif", "plan_tarifaire", "prix_journalier", "variation_chambre")


def _hotel_id(table: str) -> tuple[sa.Column, sa.ForeignKeyConstraint]:
    return (
        sa.Column("hotel_id", sa.Integer(), server_default=_HOTEL_ID_DEFAULT, nullable=False),
        sa.ForeignKeyConstraint(
            ["hotel_id"], ["hotel.id"], name=op.f(f"fk_{table}_hotel_id_hotel"), ondelete="RESTRICT"
        ),
    )


def upgrade() -> None:
    op.add_column("hotel", sa.Column("wubook_tarifs_lus_le", sa.DateTime(timezone=True), nullable=True))

    op.create_table(
        "chambre_tarif",
        sa.Column("id", sa.Integer(), nullable=False),
        *_hotel_id("chambre_tarif"),
        sa.Column("wubook_id", sa.Integer(), nullable=False),
        sa.Column("nom", sa.String(), nullable=False),
        sa.Column("parent_wubook_id", sa.Integer(), nullable=True),
        sa.Column("ancrage_wubook_id", sa.Integer(), nullable=True),
        sa.Column("prix_mini_centimes", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("prix_maxi_centimes", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("position", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_chambre_tarif")),
        sa.UniqueConstraint("hotel_id", "wubook_id", name="uq_chambre_tarif_hotel_wubook_id"),
    )
    op.create_index(op.f("ix_chambre_tarif_hotel_id"), "chambre_tarif", ["hotel_id"], unique=False)

    op.create_table(
        "plan_tarifaire",
        sa.Column("id", sa.Integer(), nullable=False),
        *_hotel_id("plan_tarifaire"),
        sa.Column("wubook_id", sa.Integer(), nullable=True),
        sa.Column("nom", sa.String(), nullable=False),
        sa.Column("type_plan", sa.String(), nullable=False),
        sa.Column("parent_id", sa.Integer(), nullable=True),
        sa.Column("variation", sa.Integer(), nullable=True),
        sa.Column("variation_pourcent", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("a_supprimer", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("etat_reference", JSONB(none_as_null=True), nullable=True),
        sa.Column("etat_wubook", JSONB(none_as_null=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["parent_id"],
            ["plan_tarifaire.id"],
            name=op.f("fk_plan_tarifaire_parent_id_plan_tarifaire"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_plan_tarifaire")),
        sa.UniqueConstraint("hotel_id", "wubook_id", name="uq_plan_tarifaire_hotel_wubook_id"),
    )
    op.create_index(op.f("ix_plan_tarifaire_hotel_id"), "plan_tarifaire", ["hotel_id"], unique=False)
    op.create_index(op.f("ix_plan_tarifaire_parent_id"), "plan_tarifaire", ["parent_id"], unique=False)

    op.create_table(
        "prix_journalier",
        sa.Column("plan_id", sa.Integer(), nullable=False),
        sa.Column("chambre_id", sa.Integer(), nullable=False),
        sa.Column("jour", sa.Date(), nullable=False),
        *_hotel_id("prix_journalier"),
        sa.Column("prix_centimes", sa.Integer(), nullable=False),
        sa.Column("prix_reference_centimes", sa.Integer(), nullable=True),
        sa.Column("prix_wubook_centimes", sa.Integer(), nullable=True),
        sa.Column("exception", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.ForeignKeyConstraint(
            ["plan_id"],
            ["plan_tarifaire.id"],
            name=op.f("fk_prix_journalier_plan_id_plan_tarifaire"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["chambre_id"],
            ["chambre_tarif.id"],
            name=op.f("fk_prix_journalier_chambre_id_chambre_tarif"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("plan_id", "chambre_id", "jour", name=op.f("pk_prix_journalier")),
    )
    op.create_index(op.f("ix_prix_journalier_hotel_id"), "prix_journalier", ["hotel_id"], unique=False)
    op.create_index(op.f("ix_prix_journalier_chambre_id"), "prix_journalier", ["chambre_id"], unique=False)

    op.create_table(
        "variation_chambre",
        sa.Column("plan_id", sa.Integer(), nullable=False),
        sa.Column("chambre_id", sa.Integer(), nullable=False),
        *_hotel_id("variation_chambre"),
        sa.Column("reference_id", sa.Integer(), nullable=False),
        sa.Column("variation", sa.Integer(), nullable=False),
        sa.Column("variation_pourcent", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.ForeignKeyConstraint(
            ["plan_id"],
            ["plan_tarifaire.id"],
            name=op.f("fk_variation_chambre_plan_id_plan_tarifaire"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["chambre_id"],
            ["chambre_tarif.id"],
            name=op.f("fk_variation_chambre_chambre_id_chambre_tarif"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["reference_id"],
            ["chambre_tarif.id"],
            name=op.f("fk_variation_chambre_reference_id_chambre_tarif"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("plan_id", "chambre_id", name=op.f("pk_variation_chambre")),
    )
    op.create_index(op.f("ix_variation_chambre_hotel_id"), "variation_chambre", ["hotel_id"], unique=False)
    op.create_index(op.f("ix_variation_chambre_chambre_id"), "variation_chambre", ["chambre_id"], unique=False)
    op.create_index(op.f("ix_variation_chambre_reference_id"), "variation_chambre", ["reference_id"], unique=False)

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
                    ON TABLE chambre_tarif, plan_tarifaire, prix_journalier, variation_chambre TO app_runtime;
                GRANT USAGE, SELECT ON SEQUENCE chambre_tarif_id_seq, plan_tarifaire_id_seq TO app_runtime;
            END IF;
        END
        $$;
        """
    )


def downgrade() -> None:
    op.drop_table("variation_chambre")
    op.drop_table("prix_journalier")
    op.drop_table("plan_tarifaire")
    op.drop_table("chambre_tarif")
    op.drop_column("hotel", "wubook_tarifs_lus_le")
