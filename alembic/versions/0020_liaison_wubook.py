"""Liaison WuBook choisie par hôtel."""

import sqlalchemy as sa

from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "hotel",
        sa.Column("wubook_liaison", sa.String(), server_default=sa.text("'aucune'"), nullable=False),
    )
    op.execute(
        """
        UPDATE hotel
        SET wubook_liaison = 'cle_api'
        WHERE NULLIF(BTRIM(wubook_lcode), '') IS NOT NULL
           OR NULLIF(BTRIM(wubook_token_chiffre), '') IS NOT NULL
        """
    )


def downgrade() -> None:
    op.drop_column("hotel", "wubook_liaison")
