"""paiements clients

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-20 19:16:00.000000

"""

import sqlalchemy as sa
import sqlmodel.sql.sqltypes

from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None

_HOTEL_ID_DEFAULT = sa.text("(NULLIF(current_setting('app.current_hotel_id'::text, true), ''::text))::integer")
_TABLES_RLS = (
    "configuration_paiement",
    "lien_paiement",
    "demande_remboursement",
    "evenement_webhook_paiement",
    "notification_paiement",
    "modele_email_paiement",
)


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "route_lien_paiement",
        sa.Column("jeton_hash", sa.String(length=64), nullable=False),
        sa.Column("hotel_id", sa.Integer(), nullable=False),
        sa.Column(
            "cree_le",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id"],
            ["hotel.id"],
            name=op.f("fk_route_lien_paiement_hotel_id_hotel"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("jeton_hash", name=op.f("pk_route_lien_paiement")),
    )
    op.create_index(op.f("ix_route_lien_paiement_hotel_id"), "route_lien_paiement", ["hotel_id"], unique=False)

    op.create_table(
        "configuration_paiement",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("hotel_id", sa.Integer(), server_default=_HOTEL_ID_DEFAULT, nullable=False),
        sa.Column("uuid", sa.String(length=36), nullable=False),
        sa.Column("fournisseur", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("nom", sa.String(length=120), nullable=False),
        sa.Column("cle_nom", sa.String(length=120), nullable=False),
        sa.Column(
            "mode_environnement",
            sqlmodel.sql.sqltypes.AutoString(),
            server_default=sa.text("'test'"),
            nullable=False,
        ),
        sa.Column("actif", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("par_defaut", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("mode_paiement_code", sa.String(length=64), nullable=False),
        sa.Column("cle_publique", sa.String(length=255), nullable=True),
        sa.Column("cle_secrete_chiffree", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("cle_secrete_apercu", sa.String(length=32), nullable=True),
        sa.Column("webhook_secret_chiffre", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column(
            "options_json",
            sqlmodel.sql.sqltypes.AutoString(),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.Column("cree_par_user_id", sa.Integer(), nullable=True),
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
        sa.Column("derniere_erreur", sa.String(length=500), nullable=True),
        sa.ForeignKeyConstraint(
            ["cree_par_user_id"],
            ["utilisateur.id"],
            name=op.f("fk_configuration_paiement_cree_par_user_id_utilisateur"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id"],
            ["hotel.id"],
            name=op.f("fk_configuration_paiement_hotel_id_hotel"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_configuration_paiement")),
        sa.UniqueConstraint("hotel_id", "cle_nom", name="uq_configuration_paiement_hotel_cle_nom"),
    )
    op.create_index(op.f("ix_configuration_paiement_hotel_id"), "configuration_paiement", ["hotel_id"], unique=False)
    op.create_index(op.f("ix_configuration_paiement_uuid"), "configuration_paiement", ["uuid"], unique=True)
    op.create_index(
        "uq_configuration_paiement_hotel_par_defaut",
        "configuration_paiement",
        ["hotel_id"],
        unique=True,
        postgresql_where=sa.text("par_defaut IS TRUE"),
    )

    op.create_table(
        "lien_paiement",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("hotel_id", sa.Integer(), server_default=_HOTEL_ID_DEFAULT, nullable=False),
        sa.Column("uuid", sa.String(length=36), nullable=False),
        sa.Column("reservation_id", sa.Integer(), nullable=False),
        sa.Column("configuration_paiement_id", sa.Integer(), nullable=False),
        sa.Column("jeton_public", sa.String(length=64), nullable=False),
        sa.Column("fournisseur", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column(
            "type_operation",
            sqlmodel.sql.sqltypes.AutoString(),
            server_default=sa.text("'encaissement'"),
            nullable=False,
        ),
        sa.Column(
            "statut",
            sqlmodel.sql.sqltypes.AutoString(),
            server_default=sa.text("'en_attente'"),
            nullable=False,
        ),
        sa.Column("montant_demande_centimes", sa.Integer(), nullable=False),
        sa.Column("montant_encaisse_centimes", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("montant_rembourse_centimes", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("devise", sa.String(length=3), server_default=sa.text("'EUR'"), nullable=False),
        sa.Column("motif", sa.String(length=255), nullable=False),
        sa.Column("description_client", sa.String(length=1000), nullable=True),
        sa.Column("expire_le", sa.DateTime(timezone=True), nullable=False),
        sa.Column("psp_session_id", sa.String(length=255), nullable=True),
        sa.Column("psp_payment_intent_id", sa.String(length=255), nullable=True),
        sa.Column("psp_charge_id", sa.String(length=255), nullable=True),
        sa.Column("psp_capture_expire_le", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reglement_id", sa.Integer(), nullable=True),
        sa.Column("cree_par_user_id", sa.Integer(), nullable=True),
        sa.Column(
            "cree_le",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column("ouvert_le", sa.DateTime(timezone=True), nullable=True),
        sa.Column("dernier_envoi_le", sa.DateTime(timezone=True), nullable=True),
        sa.Column("nb_envois", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("dernier_destinataire_email", sa.String(length=254), nullable=True),
        sa.Column("autorise_le", sa.DateTime(timezone=True), nullable=True),
        sa.Column("paye_le", sa.DateTime(timezone=True), nullable=True),
        sa.Column("annule_le", sa.DateTime(timezone=True), nullable=True),
        sa.Column("derniere_erreur", sa.String(length=500), nullable=True),
        sa.ForeignKeyConstraint(
            ["configuration_paiement_id"],
            ["configuration_paiement.id"],
            name=op.f("fk_lien_paiement_configuration_paiement_id_configuration_paiement"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["cree_par_user_id"],
            ["utilisateur.id"],
            name=op.f("fk_lien_paiement_cree_par_user_id_utilisateur"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id"],
            ["hotel.id"],
            name=op.f("fk_lien_paiement_hotel_id_hotel"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["reglement_id"],
            ["reglement.id"],
            name=op.f("fk_lien_paiement_reglement_id_reglement"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["reservation_id"],
            ["reservation.id"],
            name=op.f("fk_lien_paiement_reservation_id_reservation"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_lien_paiement")),
    )
    op.create_index(
        op.f("ix_lien_paiement_configuration_paiement_id"),
        "lien_paiement",
        ["configuration_paiement_id"],
        unique=False,
    )
    op.create_index(op.f("ix_lien_paiement_expire_le"), "lien_paiement", ["expire_le"], unique=False)
    op.create_index(op.f("ix_lien_paiement_hotel_id"), "lien_paiement", ["hotel_id"], unique=False)
    op.create_index(
        "ix_lien_paiement_hotel_psp_pi",
        "lien_paiement",
        ["hotel_id", "psp_payment_intent_id"],
        unique=False,
    )
    op.create_index(
        "ix_lien_paiement_hotel_psp_session",
        "lien_paiement",
        ["hotel_id", "psp_session_id"],
        unique=False,
    )
    op.create_index(
        "ix_lien_paiement_hotel_reservation",
        "lien_paiement",
        ["hotel_id", "reservation_id"],
        unique=False,
    )
    op.create_index("ix_lien_paiement_hotel_statut", "lien_paiement", ["hotel_id", "statut"], unique=False)
    op.create_index(op.f("ix_lien_paiement_jeton_public"), "lien_paiement", ["jeton_public"], unique=True)
    op.create_index(op.f("ix_lien_paiement_reglement_id"), "lien_paiement", ["reglement_id"], unique=False)
    op.create_index(op.f("ix_lien_paiement_reservation_id"), "lien_paiement", ["reservation_id"], unique=False)
    op.create_index(op.f("ix_lien_paiement_uuid"), "lien_paiement", ["uuid"], unique=True)

    op.create_table(
        "demande_remboursement",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("hotel_id", sa.Integer(), server_default=_HOTEL_ID_DEFAULT, nullable=False),
        sa.Column("uuid", sa.String(length=36), nullable=False),
        sa.Column("lien_paiement_id", sa.Integer(), nullable=False),
        sa.Column("reservation_id", sa.Integer(), nullable=False),
        sa.Column("montant_centimes", sa.Integer(), nullable=False),
        sa.Column("motif", sa.String(length=500), nullable=False),
        sa.Column(
            "source",
            sqlmodel.sql.sqltypes.AutoString(),
            server_default=sa.text("'application'"),
            nullable=False,
        ),
        sa.Column(
            "statut",
            sqlmodel.sql.sqltypes.AutoString(),
            server_default=sa.text("'en_attente_validation'"),
            nullable=False,
        ),
        sa.Column("propose_par_user_id", sa.Integer(), nullable=True),
        sa.Column(
            "propose_le",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column("valide_par_user_id", sa.Integer(), nullable=True),
        sa.Column("valide_le", sa.DateTime(timezone=True), nullable=True),
        sa.Column("commentaire_validation", sa.String(length=500), nullable=True),
        sa.Column("psp_refund_id", sa.String(length=255), nullable=True),
        sa.Column("reglement_id", sa.Integer(), nullable=True),
        sa.Column("derniere_erreur", sa.String(length=500), nullable=True),
        sa.ForeignKeyConstraint(
            ["hotel_id"],
            ["hotel.id"],
            name=op.f("fk_demande_remboursement_hotel_id_hotel"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["lien_paiement_id"],
            ["lien_paiement.id"],
            name=op.f("fk_demande_remboursement_lien_paiement_id_lien_paiement"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["propose_par_user_id"],
            ["utilisateur.id"],
            name=op.f("fk_demande_remboursement_propose_par_user_id_utilisateur"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["reglement_id"],
            ["reglement.id"],
            name=op.f("fk_demande_remboursement_reglement_id_reglement"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["reservation_id"],
            ["reservation.id"],
            name=op.f("fk_demande_remboursement_reservation_id_reservation"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["valide_par_user_id"],
            ["utilisateur.id"],
            name=op.f("fk_demande_remboursement_valide_par_user_id_utilisateur"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_demande_remboursement")),
    )
    op.create_index(op.f("ix_demande_remboursement_hotel_id"), "demande_remboursement", ["hotel_id"], unique=False)
    op.create_index(
        "ix_demande_remboursement_hotel_statut",
        "demande_remboursement",
        ["hotel_id", "statut"],
        unique=False,
    )
    op.create_index(
        op.f("ix_demande_remboursement_lien_paiement_id"),
        "demande_remboursement",
        ["lien_paiement_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_demande_remboursement_reglement_id"),
        "demande_remboursement",
        ["reglement_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_demande_remboursement_reservation_id"),
        "demande_remboursement",
        ["reservation_id"],
        unique=False,
    )
    op.create_index(op.f("ix_demande_remboursement_uuid"), "demande_remboursement", ["uuid"], unique=True)
    op.create_index(
        "uq_demande_remboursement_hotel_psp_refund_id",
        "demande_remboursement",
        ["hotel_id", "psp_refund_id"],
        unique=True,
        postgresql_where=sa.text("psp_refund_id IS NOT NULL"),
    )

    op.create_table(
        "evenement_webhook_paiement",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("hotel_id", sa.Integer(), server_default=_HOTEL_ID_DEFAULT, nullable=False),
        sa.Column("configuration_paiement_id", sa.Integer(), nullable=True),
        sa.Column("fournisseur", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("psp_event_id", sa.String(length=255), nullable=False),
        sa.Column("type_evenement", sa.String(length=120), nullable=False),
        sa.Column(
            "statut_traitement",
            sqlmodel.sql.sqltypes.AutoString(),
            server_default=sa.text("'recu'"),
            nullable=False,
        ),
        sa.Column("lien_paiement_id", sa.Integer(), nullable=True),
        sa.Column("resume", sa.String(length=500), nullable=True),
        sa.Column(
            "recu_le",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column("traite_le", sa.DateTime(timezone=True), nullable=True),
        sa.Column("erreur", sa.String(length=500), nullable=True),
        sa.ForeignKeyConstraint(
            ["configuration_paiement_id"],
            ["configuration_paiement.id"],
            name=op.f("fk_evenement_webhook_paiement_configuration_paiement_id_configuration_paiement"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id"],
            ["hotel.id"],
            name=op.f("fk_evenement_webhook_paiement_hotel_id_hotel"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["lien_paiement_id"],
            ["lien_paiement.id"],
            name=op.f("fk_evenement_webhook_paiement_lien_paiement_id_lien_paiement"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_evenement_webhook_paiement")),
        sa.UniqueConstraint(
            "hotel_id",
            "fournisseur",
            "psp_event_id",
            name="uq_webhook_paiement_hotel_fournisseur_event",
        ),
    )
    op.create_index(
        op.f("ix_evenement_webhook_paiement_configuration_paiement_id"),
        "evenement_webhook_paiement",
        ["configuration_paiement_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_evenement_webhook_paiement_hotel_id"),
        "evenement_webhook_paiement",
        ["hotel_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_evenement_webhook_paiement_lien_paiement_id"),
        "evenement_webhook_paiement",
        ["lien_paiement_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_evenement_webhook_paiement_recu_le"),
        "evenement_webhook_paiement",
        ["recu_le"],
        unique=False,
    )

    op.create_table(
        "notification_paiement",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("hotel_id", sa.Integer(), server_default=_HOTEL_ID_DEFAULT, nullable=False),
        sa.Column("uuid", sa.String(length=36), nullable=False),
        sa.Column("type_notification", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column(
            "destinataire_role",
            sqlmodel.sql.sqltypes.AutoString(),
            server_default=sa.text("'tous'"),
            nullable=False,
        ),
        sa.Column("reservation_id", sa.Integer(), nullable=True),
        sa.Column("lien_paiement_id", sa.Integer(), nullable=True),
        sa.Column("demande_remboursement_id", sa.Integer(), nullable=True),
        sa.Column("titre", sa.String(length=160), nullable=False),
        sa.Column("message", sa.String(length=500), nullable=False),
        sa.Column("montant_centimes", sa.Integer(), nullable=True),
        sa.Column(
            "cree_le",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column("lue_le", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lue_par_user_id", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(
            ["demande_remboursement_id"],
            ["demande_remboursement.id"],
            name=op.f("fk_notification_paiement_demande_remboursement_id_demande_remboursement"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id"],
            ["hotel.id"],
            name=op.f("fk_notification_paiement_hotel_id_hotel"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["lien_paiement_id"],
            ["lien_paiement.id"],
            name=op.f("fk_notification_paiement_lien_paiement_id_lien_paiement"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["lue_par_user_id"],
            ["utilisateur.id"],
            name=op.f("fk_notification_paiement_lue_par_user_id_utilisateur"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["reservation_id"],
            ["reservation.id"],
            name=op.f("fk_notification_paiement_reservation_id_reservation"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_notification_paiement")),
    )
    op.create_index(
        op.f("ix_notification_paiement_demande_remboursement_id"),
        "notification_paiement",
        ["demande_remboursement_id"],
        unique=False,
    )
    op.create_index(
        "ix_notification_paiement_hotel_cree_le",
        "notification_paiement",
        ["hotel_id", "cree_le"],
        unique=False,
    )
    op.create_index(op.f("ix_notification_paiement_hotel_id"), "notification_paiement", ["hotel_id"], unique=False)
    op.create_index(
        "ix_notification_paiement_hotel_lue_le",
        "notification_paiement",
        ["hotel_id", "lue_le"],
        unique=False,
    )
    op.create_index(
        op.f("ix_notification_paiement_lien_paiement_id"),
        "notification_paiement",
        ["lien_paiement_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_notification_paiement_reservation_id"),
        "notification_paiement",
        ["reservation_id"],
        unique=False,
    )
    op.create_index(op.f("ix_notification_paiement_uuid"), "notification_paiement", ["uuid"], unique=True)

    op.create_table(
        "modele_email_paiement",
        sa.Column("hotel_id", sa.Integer(), server_default=_HOTEL_ID_DEFAULT, nullable=False),
        sa.Column("type_modele", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("sujet", sa.String(length=255), nullable=False),
        sa.Column("message", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.ForeignKeyConstraint(
            ["hotel_id"],
            ["hotel.id"],
            name=op.f("fk_modele_email_paiement_hotel_id_hotel"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("hotel_id", "type_modele", name=op.f("pk_modele_email_paiement")),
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
                    route_lien_paiement,
                    configuration_paiement,
                    lien_paiement,
                    demande_remboursement,
                    evenement_webhook_paiement,
                    notification_paiement,
                    modele_email_paiement
                TO app_runtime;
                GRANT USAGE, SELECT ON SEQUENCE
                    configuration_paiement_id_seq,
                    lien_paiement_id_seq,
                    demande_remboursement_id_seq,
                    evenement_webhook_paiement_id_seq,
                    notification_paiement_id_seq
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

    op.drop_table("modele_email_paiement")
    op.drop_table("notification_paiement")
    op.drop_table("evenement_webhook_paiement")
    op.drop_table("demande_remboursement")
    op.drop_table("lien_paiement")
    op.drop_table("configuration_paiement")
    op.drop_table("route_lien_paiement")
