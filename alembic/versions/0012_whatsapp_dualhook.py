"""whatsapp dualhook

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-21 01:45:00.000000

"""

import sqlalchemy as sa
import sqlmodel.sql.sqltypes

from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None

_HOTEL_ID_DEFAULT = sa.text("(NULLIF(current_setting('app.current_hotel_id'::text, true), ''::text))::integer")
_TABLES_RLS = (
    "configuration_whatsapp",
    "conversation_whatsapp",
    "message_whatsapp",
)


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "route_webhook_whatsapp",
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("hotel_id", sa.Integer(), nullable=False),
        sa.Column("configuration_whatsapp_id", sa.Integer(), nullable=False),
        sa.Column(
            "cree_le",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id"],
            ["hotel.id"],
            name=op.f("fk_route_webhook_whatsapp_hotel_id_hotel"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("token_hash", name=op.f("pk_route_webhook_whatsapp")),
    )
    op.create_index(
        op.f("ix_route_webhook_whatsapp_configuration_whatsapp_id"),
        "route_webhook_whatsapp",
        ["configuration_whatsapp_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_route_webhook_whatsapp_hotel_id"),
        "route_webhook_whatsapp",
        ["hotel_id"],
        unique=False,
    )

    op.create_table(
        "configuration_whatsapp",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("hotel_id", sa.Integer(), server_default=_HOTEL_ID_DEFAULT, nullable=False),
        sa.Column("uuid", sa.String(length=36), nullable=False),
        sa.Column(
            "fournisseur",
            sqlmodel.sql.sqltypes.AutoString(),
            server_default=sa.text("'dualhook'"),
            nullable=False,
        ),
        sa.Column(
            "statut",
            sqlmodel.sql.sqltypes.AutoString(),
            server_default=sa.text("'inactif'"),
            nullable=False,
        ),
        sa.Column("coexistence_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("phone_number_id", sa.String(length=64), nullable=False),
        sa.Column("waba_id", sa.String(length=64), nullable=True),
        sa.Column("numero_affiche", sa.String(length=32), nullable=True),
        sa.Column("nom_verifie", sa.String(length=150), nullable=True),
        sa.Column(
            "base_url_api",
            sa.String(length=255),
            server_default=sa.text("'https://api.dualhook.com/v25.0'"),
            nullable=False,
        ),
        sa.Column("cle_api_chiffree", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("cle_api_apercu", sa.String(length=32), nullable=True),
        sa.Column("verify_token_chiffre", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("webhook_token_chiffre", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("app_secret_chiffre", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("connecte_par_user_id", sa.Integer(), nullable=True),
        sa.Column(
            "cree_le",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "modifie_le",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column("dernier_test_le", sa.DateTime(timezone=True), nullable=True),
        sa.Column("dernier_webhook_le", sa.DateTime(timezone=True), nullable=True),
        sa.Column("dernier_envoi_le", sa.DateTime(timezone=True), nullable=True),
        sa.Column("qualite_numero", sa.String(length=32), nullable=True),
        sa.Column("derniere_erreur", sa.String(length=500), nullable=True),
        sa.ForeignKeyConstraint(
            ["connecte_par_user_id"],
            ["utilisateur.id"],
            name=op.f("fk_configuration_whatsapp_connecte_par_user_id_utilisateur"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id"],
            ["hotel.id"],
            name=op.f("fk_configuration_whatsapp_hotel_id_hotel"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_configuration_whatsapp")),
        sa.UniqueConstraint("hotel_id", name="uq_configuration_whatsapp_hotel"),
    )
    op.create_index(
        op.f("ix_configuration_whatsapp_hotel_id"),
        "configuration_whatsapp",
        ["hotel_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_configuration_whatsapp_uuid"),
        "configuration_whatsapp",
        ["uuid"],
        unique=True,
    )

    op.create_table(
        "conversation_whatsapp",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("hotel_id", sa.Integer(), server_default=_HOTEL_ID_DEFAULT, nullable=False),
        sa.Column("wa_id", sa.String(length=32), nullable=True),
        sa.Column("bsuid", sa.String(length=128), nullable=True),
        sa.Column("cle_contact", sa.String(length=128), nullable=False),
        sa.Column("nom_profil_whatsapp", sa.String(length=150), nullable=True),
        sa.Column("client_id", sa.Integer(), nullable=True),
        sa.Column("reservation_id", sa.Integer(), nullable=True),
        sa.Column("dernier_message_le", sa.DateTime(timezone=True), nullable=True),
        sa.Column("dernier_message_client_le", sa.DateTime(timezone=True), nullable=True),
        sa.Column("dernier_apercu", sa.String(length=300), nullable=True),
        sa.Column("nb_non_lus", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("archivee", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column(
            "cree_le",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "modifie_le",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["client_id"],
            ["client.id"],
            name=op.f("fk_conversation_whatsapp_client_id_client"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id"],
            ["hotel.id"],
            name=op.f("fk_conversation_whatsapp_hotel_id_hotel"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["reservation_id"],
            ["reservation.id"],
            name=op.f("fk_conversation_whatsapp_reservation_id_reservation"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_conversation_whatsapp")),
        sa.UniqueConstraint("hotel_id", "cle_contact", name="uq_conversation_whatsapp_hotel_contact"),
    )
    op.create_index(
        op.f("ix_conversation_whatsapp_client_id"),
        "conversation_whatsapp",
        ["client_id"],
        unique=False,
    )
    op.create_index(
        "ix_conversation_whatsapp_hotel_dernier",
        "conversation_whatsapp",
        ["hotel_id", "dernier_message_le"],
        unique=False,
    )
    op.create_index(
        op.f("ix_conversation_whatsapp_hotel_id"),
        "conversation_whatsapp",
        ["hotel_id"],
        unique=False,
    )
    op.create_index(
        "ix_conversation_whatsapp_hotel_wa_id",
        "conversation_whatsapp",
        ["hotel_id", "wa_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_conversation_whatsapp_reservation_id"),
        "conversation_whatsapp",
        ["reservation_id"],
        unique=False,
    )

    op.create_table(
        "message_whatsapp",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("hotel_id", sa.Integer(), server_default=_HOTEL_ID_DEFAULT, nullable=False),
        sa.Column("conversation_id", sa.Integer(), nullable=False),
        sa.Column("wamid", sa.String(length=255), nullable=False),
        sa.Column("direction", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("type_message", sa.String(length=32), nullable=False),
        sa.Column("corps_texte", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("template_nom", sa.String(length=150), nullable=True),
        sa.Column("reply_to_wamid", sa.String(length=255), nullable=True),
        sa.Column("media_id_meta", sa.String(length=128), nullable=True),
        sa.Column("media_cle_s3", sa.String(length=500), nullable=True),
        sa.Column("media_mime", sa.String(length=120), nullable=True),
        sa.Column("media_nom", sa.String(length=255), nullable=True),
        sa.Column("media_taille", sa.Integer(), nullable=True),
        sa.Column(
            "statut_livraison",
            sqlmodel.sql.sqltypes.AutoString(),
            server_default=sa.text("'recu'"),
            nullable=False,
        ),
        sa.Column("erreur_code", sa.String(length=64), nullable=True),
        sa.Column("erreur_detail", sa.String(length=500), nullable=True),
        sa.Column("modifie", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("supprime", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("horodate_whatsapp", sa.DateTime(timezone=True), nullable=False),
        sa.Column("envoye_par_user_id", sa.Integer(), nullable=True),
        sa.Column(
            "cree_le",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["conversation_id"],
            ["conversation_whatsapp.id"],
            name=op.f("fk_message_whatsapp_conversation_id_conversation_whatsapp"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["envoye_par_user_id"],
            ["utilisateur.id"],
            name=op.f("fk_message_whatsapp_envoye_par_user_id_utilisateur"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id"],
            ["hotel.id"],
            name=op.f("fk_message_whatsapp_hotel_id_hotel"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_message_whatsapp")),
        sa.UniqueConstraint("hotel_id", "wamid", name="uq_message_whatsapp_hotel_wamid"),
    )
    op.create_index(
        op.f("ix_message_whatsapp_conversation_id"),
        "message_whatsapp",
        ["conversation_id"],
        unique=False,
    )
    op.create_index(
        "ix_message_whatsapp_hotel_conv_horodate",
        "message_whatsapp",
        ["hotel_id", "conversation_id", "horodate_whatsapp"],
        unique=False,
    )
    op.create_index(
        op.f("ix_message_whatsapp_hotel_id"),
        "message_whatsapp",
        ["hotel_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_message_whatsapp_horodate_whatsapp"),
        "message_whatsapp",
        ["horodate_whatsapp"],
        unique=False,
    )

    for table in _TABLES_RLS:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(f"""
            CREATE POLICY isolation_hotel ON {table}
            FOR ALL TO PUBLIC
            USING (hotel_id = NULLIF(current_setting('app.current_hotel_id', true), '')::integer)
            WITH CHECK (hotel_id = NULLIF(current_setting('app.current_hotel_id', true), '')::integer)
        """)

    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_runtime') THEN
                GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE
                    route_webhook_whatsapp,
                    configuration_whatsapp,
                    conversation_whatsapp,
                    message_whatsapp
                TO app_runtime;
                GRANT USAGE, SELECT ON SEQUENCE
                    configuration_whatsapp_id_seq,
                    conversation_whatsapp_id_seq,
                    message_whatsapp_id_seq
                TO app_runtime;
            END IF;
        END
        $$;
        """
    )


def downgrade() -> None:
    """Downgrade schema."""
    for table in reversed(_TABLES_RLS):
        op.execute(f"DROP POLICY IF EXISTS isolation_hotel ON {table}")
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")

    op.drop_table("message_whatsapp")
    op.drop_table("conversation_whatsapp")
    op.drop_table("configuration_whatsapp")
    op.drop_table("route_webhook_whatsapp")
