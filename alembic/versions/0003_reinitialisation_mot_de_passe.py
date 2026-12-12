"""reinitialisation mot de passe

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-13 00:05:00.000000

"""

import sqlalchemy as sa

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "utilisateur",
        sa.Column("version_session", sa.Integer(), server_default=sa.text("0"), nullable=False),
    )
    op.create_table(
        "reinitialisation_mot_de_passe",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column(
            "cree_le",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column("expire_le", sa.DateTime(timezone=True), nullable=False),
        sa.Column("utilise_le", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoque_le", sa.DateTime(timezone=True), nullable=True),
        sa.Column("initie_par_user_id", sa.Integer(), nullable=True),
        sa.Column(
            "origine",
            sa.String(length=32),
            server_default=sa.text("'demande_utilisateur'"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["initie_par_user_id"],
            ["utilisateur.id"],
            name=op.f("fk_reinitialisation_mot_de_passe_initie_par_user_id_utilisateur"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["utilisateur.id"],
            name=op.f("fk_reinitialisation_mot_de_passe_user_id_utilisateur"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_reinitialisation_mot_de_passe")),
    )
    op.create_index(
        op.f("ix_reinitialisation_mot_de_passe_expire_le"),
        "reinitialisation_mot_de_passe",
        ["expire_le"],
        unique=False,
    )
    op.create_index(
        op.f("ix_reinitialisation_mot_de_passe_token_hash"),
        "reinitialisation_mot_de_passe",
        ["token_hash"],
        unique=True,
    )
    op.create_index(
        op.f("ix_reinitialisation_mot_de_passe_user_id"),
        "reinitialisation_mot_de_passe",
        ["user_id"],
        unique=False,
    )
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_runtime') THEN
                GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE reinitialisation_mot_de_passe TO app_runtime;
                GRANT USAGE, SELECT ON SEQUENCE reinitialisation_mot_de_passe_id_seq TO app_runtime;
            END IF;
        END
        $$;
        """
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f("ix_reinitialisation_mot_de_passe_user_id"), table_name="reinitialisation_mot_de_passe")
    op.drop_index(op.f("ix_reinitialisation_mot_de_passe_token_hash"), table_name="reinitialisation_mot_de_passe")
    op.drop_index(op.f("ix_reinitialisation_mot_de_passe_expire_le"), table_name="reinitialisation_mot_de_passe")
    op.drop_table("reinitialisation_mot_de_passe")
    op.drop_column("utilisateur", "version_session")
