"""inscription en attente

Revision ID: 0025
Revises: 0023
Create Date: 2026-12-30 07:15:00.000000

"""

import sqlalchemy as sa

from alembic import op

# La révision 0024 est volontairement sautée : elle est réservée par une autre branche non encore fusionnée.
revision = "0025"
down_revision = "0023"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "inscription_en_attente",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("email", sa.String(length=254), nullable=False),
        sa.Column("nom", sa.String(), nullable=False),
        sa.Column("nom_hotel", sa.String(), nullable=False),
        sa.Column("password_hash", sa.String(), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column(
            "cree_le",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column("expire_le", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_inscription_en_attente")),
    )
    op.create_index(
        op.f("ix_inscription_en_attente_email"),
        "inscription_en_attente",
        ["email"],
        unique=True,
    )
    op.create_index(
        op.f("ix_inscription_en_attente_expire_le"),
        "inscription_en_attente",
        ["expire_le"],
        unique=False,
    )
    op.create_index(
        op.f("ix_inscription_en_attente_token_hash"),
        "inscription_en_attente",
        ["token_hash"],
        unique=True,
    )
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_runtime') THEN
                GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE inscription_en_attente TO app_runtime;
                GRANT USAGE, SELECT ON SEQUENCE inscription_en_attente_id_seq TO app_runtime;
            END IF;
        END
        $$;
        """
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f("ix_inscription_en_attente_token_hash"), table_name="inscription_en_attente")
    op.drop_index(op.f("ix_inscription_en_attente_expire_le"), table_name="inscription_en_attente")
    op.drop_index(op.f("ix_inscription_en_attente_email"), table_name="inscription_en_attente")
    op.drop_table("inscription_en_attente")
