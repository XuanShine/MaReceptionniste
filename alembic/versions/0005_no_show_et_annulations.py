"""no show et annulations

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-14 22:45:00.000000

"""

import sqlalchemy as sa

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column("reservation", sa.Column("annulee_le", sa.DateTime(timezone=True), nullable=True))
    op.add_column("reservation", sa.Column("motif_annulation", sa.String(), nullable=True))
    op.add_column(
        "annulation_internet_traitee",
        sa.Column("confirmee", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("annulation_internet_traitee", "confirmee")
    op.drop_column("reservation", "motif_annulation")
    op.drop_column("reservation", "annulee_le")
