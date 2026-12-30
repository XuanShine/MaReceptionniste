"""Compte adhérent WuBook par hôtel."""

import sqlalchemy as sa
import sqlmodel.sql.sqltypes

from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("hotel", sa.Column("wubook_acode", sqlmodel.sql.sqltypes.AutoString(), nullable=True))
    op.add_column(
        "hotel",
        sa.Column("wubook_mot_de_passe_chiffre", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("hotel", "wubook_mot_de_passe_chiffre")
    op.drop_column("hotel", "wubook_acode")
