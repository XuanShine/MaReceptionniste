"""Compte administrateur WuBook de la plateforme."""

import sqlalchemy as sa
import sqlmodel.sql.sqltypes

from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "configuration_wubook_plateforme",
        sa.Column("id", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("cle_chiffree", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column(
            "modifie_le",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.CheckConstraint("id = 1", name=op.f("ck_configuration_wubook_plateforme_ligne_unique")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_configuration_wubook_plateforme")),
    )
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_runtime') THEN
                GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE
                    configuration_wubook_plateforme
                TO app_runtime;
            END IF;
        END
        $$;
        """
    )


def downgrade() -> None:
    op.drop_table("configuration_wubook_plateforme")
