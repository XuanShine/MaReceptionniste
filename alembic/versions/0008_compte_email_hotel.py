"""compte email hotel

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-19 03:30:00.000000

"""

import sqlalchemy as sa
import sqlmodel.sql.sqltypes

from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

_HOTEL_ID_DEFAULT = sa.text("(NULLIF(current_setting('app.current_hotel_id'::text, true), ''::text))::integer")


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "compte_email",
        sa.Column("hotel_id", sa.Integer(), server_default=_HOTEL_ID_DEFAULT, nullable=False),
        sa.Column("fournisseur", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("preset_smtp", sa.String(length=32), nullable=True),
        sa.Column(
            "statut",
            sqlmodel.sql.sqltypes.AutoString(),
            server_default=sa.text("'actif'"),
            nullable=False,
        ),
        sa.Column("adresse_email", sa.String(length=254), nullable=False),
        sa.Column("nom_expediteur", sa.String(length=150), nullable=True),
        sa.Column("adresse_reponse", sa.String(length=254), nullable=True),
        sa.Column("smtp_host", sa.String(length=255), nullable=True),
        sa.Column("smtp_port", sa.Integer(), nullable=True),
        sa.Column("smtp_security", sa.String(length=16), nullable=True),
        sa.Column("smtp_user", sa.String(length=254), nullable=True),
        sa.Column("smtp_password_chiffre", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("oauth_subject", sa.String(length=255), nullable=True),
        sa.Column("oauth_scopes", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("oauth_access_token_chiffre", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("oauth_refresh_token_chiffre", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("oauth_expire_le", sa.DateTime(timezone=True), nullable=True),
        sa.Column("connecte_par_user_id", sa.Integer(), nullable=True),
        sa.Column(
            "connecte_le",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "modifie_le",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column("dernier_test_le", sa.DateTime(timezone=True), nullable=True),
        sa.Column("dernier_envoi_le", sa.DateTime(timezone=True), nullable=True),
        sa.Column("derniere_erreur", sa.String(length=500), nullable=True),
        sa.ForeignKeyConstraint(
            ["connecte_par_user_id"],
            ["utilisateur.id"],
            name=op.f("fk_compte_email_connecte_par_user_id_utilisateur"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id"],
            ["hotel.id"],
            name=op.f("fk_compte_email_hotel_id_hotel"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("hotel_id", name=op.f("pk_compte_email")),
    )

    op.execute("ALTER TABLE compte_email ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE compte_email FORCE ROW LEVEL SECURITY")
    op.execute("""
        CREATE POLICY isolation_hotel ON compte_email
        FOR ALL TO PUBLIC
        USING (hotel_id = NULLIF(current_setting('app.current_hotel_id', true), '')::integer)
        WITH CHECK (hotel_id = NULLIF(current_setting('app.current_hotel_id', true), '')::integer)
    """)

    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_runtime') THEN
                GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE compte_email TO app_runtime;
            END IF;
        END
        $$;
        """
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.execute("DROP POLICY IF EXISTS isolation_hotel ON compte_email")
    op.execute("ALTER TABLE compte_email NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE compte_email DISABLE ROW LEVEL SECURITY")
    op.drop_table("compte_email")
