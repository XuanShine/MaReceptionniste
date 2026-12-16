"""index dates planning

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-16 09:30:00.000000

"""

from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_index(
        "ix_evenement_hotel_date_fin_debut",
        "evenement",
        ["hotel_id", "date_fin", "date_debut"],
        unique=False,
    )
    op.create_index(
        "ix_sejour_hotel_date_fin_debut",
        "sejour",
        ["hotel_id", "date_fin", "date_debut"],
        unique=False,
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("ix_sejour_hotel_date_fin_debut", table_name="sejour")
    op.drop_index("ix_evenement_hotel_date_fin_debut", table_name="evenement")
