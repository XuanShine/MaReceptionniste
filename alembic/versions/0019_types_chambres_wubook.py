"""Types de chambres, chambres virtuelles, photos et synchronisation WuBook."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None

_HOTEL_ID_DEFAULT = sa.text("(NULLIF(current_setting('app.current_hotel_id'::text, true), ''::text))::integer")


def _hotel_id(table: str) -> tuple[sa.Column, sa.ForeignKeyConstraint]:
    return (
        sa.Column("hotel_id", sa.Integer(), server_default=_HOTEL_ID_DEFAULT, nullable=False),
        sa.ForeignKeyConstraint(
            ["hotel_id"], ["hotel.id"], name=op.f(f"fk_{table}_hotel_id_hotel"), ondelete="RESTRICT"
        ),
    )


def upgrade() -> None:
    op.add_column("hotel", sa.Column("wubook_chambres_lues_le", sa.DateTime(timezone=True), nullable=True))

    op.add_column("type_chambre", sa.Column("capacite", sa.Integer(), nullable=True))
    op.add_column("type_chambre", sa.Column("prix_maxi", sa.Float(), nullable=True))
    op.add_column("type_chambre", sa.Column("nature", sa.String(), nullable=True))
    op.add_column(
        "type_chambre",
        sa.Column("a_supprimer", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.add_column("type_chambre", sa.Column("etat_reference", JSONB(none_as_null=True), nullable=True))

    op.add_column("chambre_virtuelle", sa.Column("nom", sa.String(), nullable=True))
    op.add_column("chambre_virtuelle", sa.Column("capacite", sa.Integer(), nullable=True))
    op.add_column("chambre_virtuelle", sa.Column("enfants", sa.Integer(), nullable=True))
    op.add_column("chambre_virtuelle", sa.Column("baisse_disponibilite", sa.Integer(), nullable=True))
    op.add_column("chambre_virtuelle", sa.Column("prix_maxi", sa.Float(), nullable=True))
    op.add_column("chambre_virtuelle", sa.Column("channel_manager_uniquement", sa.Boolean(), nullable=True))
    op.add_column(
        "chambre_virtuelle",
        sa.Column("a_supprimer", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.add_column("chambre_virtuelle", sa.Column("etat_reference", JSONB(none_as_null=True), nullable=True))

    op.add_column("chambre_tarif", sa.Column("definition", JSONB(none_as_null=True), nullable=True))

    op.create_table(
        "photo_type_chambre",
        sa.Column("id", sa.Integer(), nullable=False),
        *_hotel_id("photo_type_chambre"),
        sa.Column("uuid", sa.String(length=36), nullable=False),
        sa.Column("type_chambre_id", sa.Integer(), nullable=False),
        sa.Column("position", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("cle_stockage", sa.String(), nullable=False),
        sa.Column("nom_fichier", sa.String(), nullable=False),
        sa.Column("type_mime", sa.String(), nullable=False),
        sa.Column("taille_octets", sa.Integer(), nullable=False),
        sa.Column(
            "cree_le",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["type_chambre_id"],
            ["type_chambre.id"],
            name=op.f("fk_photo_type_chambre_type_chambre_id_type_chambre"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_photo_type_chambre")),
    )
    op.create_index(op.f("ix_photo_type_chambre_hotel_id"), "photo_type_chambre", ["hotel_id"], unique=False)
    op.create_index(op.f("ix_photo_type_chambre_uuid"), "photo_type_chambre", ["uuid"], unique=True)
    op.create_index(
        op.f("ix_photo_type_chambre_type_chambre_id"), "photo_type_chambre", ["type_chambre_id"], unique=False
    )

    op.execute("ALTER TABLE photo_type_chambre ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE photo_type_chambre FORCE ROW LEVEL SECURITY")
    op.execute(
        """
        CREATE POLICY isolation_hotel ON photo_type_chambre
        FOR ALL TO PUBLIC
        USING (hotel_id = NULLIF(current_setting('app.current_hotel_id', true), '')::integer)
        WITH CHECK (hotel_id = NULLIF(current_setting('app.current_hotel_id', true), '')::integer)
        """
    )

    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_runtime') THEN
                GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE photo_type_chambre TO app_runtime;
                GRANT USAGE, SELECT ON SEQUENCE photo_type_chambre_id_seq TO app_runtime;
            END IF;
        END
        $$;
        """
    )


def downgrade() -> None:
    op.drop_table("photo_type_chambre")
    op.drop_column("chambre_tarif", "definition")

    op.drop_column("chambre_virtuelle", "etat_reference")
    op.drop_column("chambre_virtuelle", "a_supprimer")
    op.drop_column("chambre_virtuelle", "channel_manager_uniquement")
    op.drop_column("chambre_virtuelle", "prix_maxi")
    op.drop_column("chambre_virtuelle", "baisse_disponibilite")
    op.drop_column("chambre_virtuelle", "enfants")
    op.drop_column("chambre_virtuelle", "capacite")
    op.drop_column("chambre_virtuelle", "nom")

    op.drop_column("type_chambre", "etat_reference")
    op.drop_column("type_chambre", "a_supprimer")
    op.drop_column("type_chambre", "nature")
    op.drop_column("type_chambre", "prix_maxi")
    op.drop_column("type_chambre", "capacite")

    op.drop_column("hotel", "wubook_chambres_lues_le")
