"""wubook plan tarifaire sur hotel

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-20 22:50:00.000000

"""

import sqlalchemy as sa

from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "hotel",
        sa.Column("wubook_plan_tarifaire_id", sa.Integer(), server_default=sa.text("0"), nullable=False),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("hotel", "wubook_plan_tarifaire_id")
