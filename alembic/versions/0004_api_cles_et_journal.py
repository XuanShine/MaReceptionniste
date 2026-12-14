"""api cles et journal

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-13 22:00:00.000000

"""

import sqlalchemy as sa

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

_HOTEL_ID_DEFAULT = sa.text("(NULLIF(current_setting('app.current_hotel_id'::text, true), ''::text))::integer")


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "hotel",
        sa.Column("api_active", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )

    op.create_table(
        "cle_api",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("hotel_id", sa.Integer(), server_default=_HOTEL_ID_DEFAULT, nullable=False),
        sa.Column("uuid", sa.String(length=36), nullable=False),
        sa.Column("nom", sa.String(length=120), nullable=False),
        sa.Column("description", sa.String(length=500), nullable=True),
        sa.Column("prefixe", sa.String(length=32), nullable=False),
        sa.Column("hash_cle", sa.String(length=64), nullable=False),
        sa.Column("scopes_json", sa.String(), server_default=sa.text("'[]'"), nullable=False),
        sa.Column("active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("cree_par_user_id", sa.Integer(), nullable=True),
        sa.Column(
            "cree_le",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column("expire_le", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoquee_le", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoquee_par_user_id", sa.Integer(), nullable=True),
        sa.Column("derniere_utilisation_le", sa.DateTime(timezone=True), nullable=True),
        sa.Column("derniere_ip", sa.String(length=64), nullable=True),
        sa.ForeignKeyConstraint(
            ["cree_par_user_id"],
            ["utilisateur.id"],
            name=op.f("fk_cle_api_cree_par_user_id_utilisateur"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id"],
            ["hotel.id"],
            name=op.f("fk_cle_api_hotel_id_hotel"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["revoquee_par_user_id"],
            ["utilisateur.id"],
            name=op.f("fk_cle_api_revoquee_par_user_id_utilisateur"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_cle_api")),
        sa.UniqueConstraint("hotel_id", "hash_cle", name="uq_cle_api_hotel_hash_cle"),
    )
    op.create_index(op.f("ix_cle_api_hotel_id"), "cle_api", ["hotel_id"], unique=False)
    op.create_index(op.f("ix_cle_api_uuid"), "cle_api", ["uuid"], unique=True)

    op.create_table(
        "journal_api",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("hotel_id", sa.Integer(), server_default=_HOTEL_ID_DEFAULT, nullable=False),
        sa.Column("cle_api_id", sa.Integer(), nullable=True),
        sa.Column("cle_api_nom", sa.String(length=120), nullable=False),
        sa.Column("cle_api_prefixe", sa.String(length=32), nullable=True),
        sa.Column("methode", sa.String(length=10), nullable=False),
        sa.Column("chemin", sa.String(length=255), nullable=False),
        sa.Column("statut_http", sa.Integer(), nullable=False),
        sa.Column("duree_ms", sa.Integer(), nullable=False),
        sa.Column("ip_client", sa.String(length=64), nullable=True),
        sa.Column("code_erreur", sa.String(length=64), nullable=True),
        sa.Column(
            "cree_le",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["cle_api_id"],
            ["cle_api.id"],
            name=op.f("fk_journal_api_cle_api_id_cle_api"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id"],
            ["hotel.id"],
            name=op.f("fk_journal_api_hotel_id_hotel"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_journal_api")),
    )
    op.create_index(op.f("ix_journal_api_cle_api_id"), "journal_api", ["cle_api_id"], unique=False)
    op.create_index(op.f("ix_journal_api_cree_le"), "journal_api", ["cree_le"], unique=False)
    op.create_index("ix_journal_api_hotel_cree_le", "journal_api", ["hotel_id", "cree_le"], unique=False)
    op.create_index(op.f("ix_journal_api_hotel_id"), "journal_api", ["hotel_id"], unique=False)

    op.add_column("historique", sa.Column("cle_api_id", sa.Integer(), nullable=True))
    op.add_column("historique", sa.Column("auteur_api", sa.String(length=120), nullable=True))
    op.create_index(op.f("ix_historique_cle_api_id"), "historique", ["cle_api_id"], unique=False)
    op.create_foreign_key(
        op.f("fk_historique_cle_api_id_cle_api"),
        "historique",
        "cle_api",
        ["cle_api_id"],
        ["id"],
        ondelete="SET NULL",
    )

    for table in ("cle_api", "journal_api"):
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
                GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE cle_api, journal_api TO app_runtime;
                GRANT USAGE, SELECT ON SEQUENCE cle_api_id_seq, journal_api_id_seq TO app_runtime;
            END IF;
        END
        $$;
        """
    )


def downgrade() -> None:
    """Downgrade schema."""
    for table in ("journal_api", "cle_api"):
        op.execute(f"DROP POLICY IF EXISTS isolation_hotel ON {table}")
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")

    op.drop_constraint(op.f("fk_historique_cle_api_id_cle_api"), "historique", type_="foreignkey")
    op.drop_index(op.f("ix_historique_cle_api_id"), table_name="historique")
    op.drop_column("historique", "auteur_api")
    op.drop_column("historique", "cle_api_id")

    op.drop_index(op.f("ix_journal_api_hotel_id"), table_name="journal_api")
    op.drop_index("ix_journal_api_hotel_cree_le", table_name="journal_api")
    op.drop_index(op.f("ix_journal_api_cree_le"), table_name="journal_api")
    op.drop_index(op.f("ix_journal_api_cle_api_id"), table_name="journal_api")
    op.drop_table("journal_api")

    op.drop_index(op.f("ix_cle_api_uuid"), table_name="cle_api")
    op.drop_index(op.f("ix_cle_api_hotel_id"), table_name="cle_api")
    op.drop_table("cle_api")

    op.drop_column("hotel", "api_active")
