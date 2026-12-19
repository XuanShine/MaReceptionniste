"""compte email imap

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-19 06:10:00.000000

"""

import sqlalchemy as sa
import sqlmodel.sql.sqltypes

from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column("compte_email", sa.Column("imap_host", sa.String(length=255), nullable=True))
    op.add_column("compte_email", sa.Column("imap_port", sa.Integer(), nullable=True))
    op.add_column("compte_email", sa.Column("imap_security", sa.String(length=16), nullable=True))
    op.add_column("compte_email", sa.Column("imap_user", sa.String(length=254), nullable=True))
    op.add_column(
        "compte_email",
        sa.Column("imap_password_chiffre", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
    )

    op.execute(
        """
        UPDATE compte_email
        SET
            imap_host = CASE preset_smtp
                WHEN 'gmail' THEN 'imap.gmail.com'
                WHEN 'ovh' THEN 'ssl0.ovh.net'
                WHEN 'infomaniak' THEN 'mail.infomaniak.com'
                WHEN 'ionos' THEN 'imap.ionos.fr'
                WHEN 'gandi' THEN 'mail.gandi.net'
                WHEN 'orange' THEN 'imap.orange.fr'
                WHEN 'free' THEN 'imap.free.fr'
                WHEN 'sfr' THEN 'imap.sfr.fr'
            END,
            imap_port = 993,
            imap_security = 'ssl'
        WHERE fournisseur = 'smtp'
          AND imap_host IS NULL
          AND preset_smtp IN ('gmail', 'ovh', 'infomaniak', 'ionos', 'gandi', 'orange', 'free', 'sfr')
        """
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("compte_email", "imap_password_chiffre")
    op.drop_column("compte_email", "imap_user")
    op.drop_column("compte_email", "imap_security")
    op.drop_column("compte_email", "imap_port")
    op.drop_column("compte_email", "imap_host")
