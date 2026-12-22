"""Chambres non vendables (hors statistiques, disponibilités et envois WuBook)."""

import sqlalchemy as sa

from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("chambre", sa.Column("non_vendable", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    op.drop_column("chambre", "non_vendable")
