"""analyses pilotage compset et otb

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-18 23:20:00.000000

"""

import sqlalchemy as sa

from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

_HOTEL_ID_DEFAULT = sa.text("(NULLIF(current_setting('app.current_hotel_id'::text, true), ''::text))::integer")
_NOUVELLES_TABLES = (
    "commission_canal",
    "objectif_mensuel",
    "concurrent_hotel",
    "releve_tarif_concurrent",
    "snapshot_otb",
)


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column("produit", sa.Column("categorie", sa.String(), nullable=True))

    op.create_table(
        "commission_canal",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("hotel_id", sa.Integer(), server_default=_HOTEL_ID_DEFAULT, nullable=False),
        sa.Column("partenaire", sa.String(length=120), nullable=False),
        sa.Column("cle_partenaire", sa.String(length=120), nullable=False),
        sa.Column("taux_pour_mille", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.ForeignKeyConstraint(
            ["hotel_id"],
            ["hotel.id"],
            name=op.f("fk_commission_canal_hotel_id_hotel"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_commission_canal")),
        sa.UniqueConstraint("hotel_id", "cle_partenaire", name="uq_commission_canal_hotel_cle"),
    )
    op.create_index(op.f("ix_commission_canal_hotel_id"), "commission_canal", ["hotel_id"], unique=False)

    op.create_table(
        "objectif_mensuel",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("hotel_id", sa.Integer(), server_default=_HOTEL_ID_DEFAULT, nullable=False),
        sa.Column("annee", sa.Integer(), nullable=False),
        sa.Column("mois", sa.Integer(), nullable=False),
        sa.Column("ca_hebergement_centimes", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("ca_total_centimes", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("taux_occupation_cible_dixiemes", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("adr_cible_centimes", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.ForeignKeyConstraint(
            ["hotel_id"],
            ["hotel.id"],
            name=op.f("fk_objectif_mensuel_hotel_id_hotel"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_objectif_mensuel")),
        sa.UniqueConstraint("hotel_id", "annee", "mois", name="uq_objectif_mensuel_hotel_annee_mois"),
    )
    op.create_index(op.f("ix_objectif_mensuel_hotel_id"), "objectif_mensuel", ["hotel_id"], unique=False)

    op.create_table(
        "concurrent_hotel",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("hotel_id", sa.Integer(), server_default=_HOTEL_ID_DEFAULT, nullable=False),
        sa.Column("nom", sa.String(length=120), nullable=False),
        sa.Column("cle_nom", sa.String(length=120), nullable=False),
        sa.Column("etoiles", sa.Integer(), nullable=True),
        sa.Column("distance_km_dixiemes", sa.Integer(), nullable=True),
        sa.Column("url_reference", sa.String(length=500), nullable=True),
        sa.Column("actif", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.ForeignKeyConstraint(
            ["hotel_id"],
            ["hotel.id"],
            name=op.f("fk_concurrent_hotel_hotel_id_hotel"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_concurrent_hotel")),
        sa.UniqueConstraint("hotel_id", "cle_nom", name="uq_concurrent_hotel_hotel_cle_nom"),
    )
    op.create_index(op.f("ix_concurrent_hotel_hotel_id"), "concurrent_hotel", ["hotel_id"], unique=False)

    op.create_table(
        "releve_tarif_concurrent",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("hotel_id", sa.Integer(), server_default=_HOTEL_ID_DEFAULT, nullable=False),
        sa.Column("concurrent_id", sa.Integer(), nullable=False),
        sa.Column("date_sejour", sa.Date(), nullable=False),
        sa.Column("date_releve", sa.Date(), nullable=False),
        sa.Column("type_chambre", sa.String(length=120), server_default=sa.text("'Standard'"), nullable=False),
        sa.Column("prix_centimes", sa.Integer(), nullable=True),
        sa.Column("complet", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("remboursable", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("source", sa.String(length=60), server_default=sa.text("'Manuel'"), nullable=False),
        sa.ForeignKeyConstraint(
            ["concurrent_id"],
            ["concurrent_hotel.id"],
            name=op.f("fk_releve_tarif_concurrent_concurrent_id_concurrent_hotel"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id"],
            ["hotel.id"],
            name=op.f("fk_releve_tarif_concurrent_hotel_id_hotel"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_releve_tarif_concurrent")),
        sa.UniqueConstraint(
            "hotel_id",
            "concurrent_id",
            "date_sejour",
            "date_releve",
            "type_chambre",
            "remboursable",
            name="uq_releve_tarif_concurrent_cle",
        ),
    )
    op.create_index(
        op.f("ix_releve_tarif_concurrent_concurrent_id"),
        "releve_tarif_concurrent",
        ["concurrent_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_releve_tarif_concurrent_date_releve"),
        "releve_tarif_concurrent",
        ["date_releve"],
        unique=False,
    )
    op.create_index(
        op.f("ix_releve_tarif_concurrent_date_sejour"),
        "releve_tarif_concurrent",
        ["date_sejour"],
        unique=False,
    )
    op.create_index(
        op.f("ix_releve_tarif_concurrent_hotel_id"),
        "releve_tarif_concurrent",
        ["hotel_id"],
        unique=False,
    )
    op.create_index(
        "ix_releve_tarif_hotel_date_sejour",
        "releve_tarif_concurrent",
        ["hotel_id", "date_sejour", "date_releve"],
        unique=False,
    )

    op.create_table(
        "snapshot_otb",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("hotel_id", sa.Integer(), server_default=_HOTEL_ID_DEFAULT, nullable=False),
        sa.Column("date_snapshot", sa.Date(), nullable=False),
        sa.Column("date_sejour", sa.Date(), nullable=False),
        sa.Column("nuits_vendables", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("nuits_confirmees", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("nuits_options", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("ca_hebergement_centimes", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("ca_options_centimes", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.ForeignKeyConstraint(
            ["hotel_id"],
            ["hotel.id"],
            name=op.f("fk_snapshot_otb_hotel_id_hotel"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_snapshot_otb")),
        sa.UniqueConstraint("hotel_id", "date_snapshot", "date_sejour", name="uq_snapshot_otb_hotel_dates"),
    )
    op.create_index(op.f("ix_snapshot_otb_date_sejour"), "snapshot_otb", ["date_sejour"], unique=False)
    op.create_index(op.f("ix_snapshot_otb_date_snapshot"), "snapshot_otb", ["date_snapshot"], unique=False)
    op.create_index(op.f("ix_snapshot_otb_hotel_id"), "snapshot_otb", ["hotel_id"], unique=False)
    op.create_index(
        "ix_snapshot_otb_hotel_snapshot_sejour",
        "snapshot_otb",
        ["hotel_id", "date_snapshot", "date_sejour"],
        unique=False,
    )

    for table in _NOUVELLES_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(f"""
            CREATE POLICY isolation_hotel ON {table}
            FOR ALL TO PUBLIC
            USING (hotel_id = NULLIF(current_setting('app.current_hotel_id', true), '')::integer)
            WITH CHECK (hotel_id = NULLIF(current_setting('app.current_hotel_id', true), '')::integer)
        """)

    tables_sql = ", ".join(_NOUVELLES_TABLES)
    sequences_sql = ", ".join(f"{table}_id_seq" for table in _NOUVELLES_TABLES)
    op.execute(
        f"""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_runtime') THEN
                GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE {tables_sql} TO app_runtime;
                GRANT USAGE, SELECT ON SEQUENCE {sequences_sql} TO app_runtime;
            END IF;
        END
        $$;
        """
    )


def downgrade() -> None:
    """Downgrade schema."""
    for table in reversed(_NOUVELLES_TABLES):
        op.execute(f"DROP POLICY IF EXISTS isolation_hotel ON {table}")
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")

    op.drop_index("ix_snapshot_otb_hotel_snapshot_sejour", table_name="snapshot_otb")
    op.drop_index(op.f("ix_snapshot_otb_hotel_id"), table_name="snapshot_otb")
    op.drop_index(op.f("ix_snapshot_otb_date_snapshot"), table_name="snapshot_otb")
    op.drop_index(op.f("ix_snapshot_otb_date_sejour"), table_name="snapshot_otb")
    op.drop_table("snapshot_otb")

    op.drop_index("ix_releve_tarif_hotel_date_sejour", table_name="releve_tarif_concurrent")
    op.drop_index(op.f("ix_releve_tarif_concurrent_hotel_id"), table_name="releve_tarif_concurrent")
    op.drop_index(op.f("ix_releve_tarif_concurrent_date_sejour"), table_name="releve_tarif_concurrent")
    op.drop_index(op.f("ix_releve_tarif_concurrent_date_releve"), table_name="releve_tarif_concurrent")
    op.drop_index(op.f("ix_releve_tarif_concurrent_concurrent_id"), table_name="releve_tarif_concurrent")
    op.drop_table("releve_tarif_concurrent")

    op.drop_index(op.f("ix_concurrent_hotel_hotel_id"), table_name="concurrent_hotel")
    op.drop_table("concurrent_hotel")

    op.drop_index(op.f("ix_objectif_mensuel_hotel_id"), table_name="objectif_mensuel")
    op.drop_table("objectif_mensuel")

    op.drop_index(op.f("ix_commission_canal_hotel_id"), table_name="commission_canal")
    op.drop_table("commission_canal")

    op.drop_column("produit", "categorie")
