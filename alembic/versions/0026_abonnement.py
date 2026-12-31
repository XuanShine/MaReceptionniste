"""Socle de l'abonnement des hôtels à la plateforme (Stancer)."""

import sqlalchemy as sa
import sqlmodel.sql.sqltypes
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None

_HOTEL_ID_DEFAULT = sa.text("(NULLIF(current_setting('app.current_hotel_id'::text, true), ''::text))::integer")
_TABLES_RLS = ("abonnement", "paiement_abonnement")


def upgrade() -> None:
    op.create_table(
        "configuration_abonnement_plateforme",
        sa.Column("id", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("cle_stancer_chiffree", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("mode_stancer", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("compte_stancer", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("cle_modifiee_le", sa.DateTime(timezone=True), nullable=True),
        sa.Column("denomination", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("forme_juridique", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("capital", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("adresse", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("siren", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("immatriculation", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("numero_tva", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("email", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("telephone", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("dernier_numero_production", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("dernier_numero_test", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "modifie_le",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.CheckConstraint("id = 1", name=op.f("ck_configuration_abonnement_plateforme_ligne_unique")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_configuration_abonnement_plateforme")),
    )

    op.create_table(
        "abonnement",
        sa.Column("hotel_id", sa.Integer(), server_default=_HOTEL_ID_DEFAULT, nullable=False),
        sa.Column("statut", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("mode", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("compte_stancer", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("client_stancer_id", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("carte_stancer_id", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("carte_derniers_chiffres", sa.String(length=4), nullable=True),
        sa.Column("carte_expiration", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("coordonnees", JSONB(), server_default=sa.text("'{}'"), nullable=False),
        sa.Column("cgv_version", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("cgv_acceptees_le", sa.DateTime(timezone=True), nullable=False),
        sa.Column("cgv_acceptees_par_user_id", sa.Integer(), nullable=True),
        sa.Column("essai_debute_le", sa.Date(), nullable=True),
        sa.Column("essai_fin_le", sa.Date(), nullable=True),
        sa.Column("jour_echeance", sa.Integer(), nullable=True),
        sa.Column("prochain_debit_le", sa.Date(), nullable=True),
        sa.Column("rappel_essai_envoye_le", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resilie_le", sa.DateTime(timezone=True), nullable=True),
        sa.Column("fin_service_le", sa.Date(), nullable=True),
        sa.Column(
            "activation",
            sqlmodel.sql.sqltypes.AutoString(),
            server_default=sa.text("'a_faire'"),
            nullable=False,
        ),
        sa.Column("activation_message", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("activation_le", sa.DateTime(timezone=True), nullable=True),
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
            ["cgv_acceptees_par_user_id"],
            ["utilisateur.id"],
            name=op.f("fk_abonnement_cgv_acceptees_par_user_id_utilisateur"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id"],
            ["hotel.id"],
            name=op.f("fk_abonnement_hotel_id_hotel"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("hotel_id", name=op.f("pk_abonnement")),
    )

    op.create_table(
        "paiement_abonnement",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("hotel_id", sa.Integer(), server_default=_HOTEL_ID_DEFAULT, nullable=False),
        sa.Column("uuid", sa.String(length=36), nullable=False),
        sa.Column("type_paiement", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("statut", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("mode", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("compte_stancer", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("periode_debut", sa.Date(), nullable=True),
        sa.Column("periode_fin", sa.Date(), nullable=True),
        sa.Column("nb_chambres", sa.Integer(), nullable=True),
        sa.Column("montant_ht_centimes", sa.Integer(), nullable=False),
        sa.Column("taux_tva_pour_mille", sa.Integer(), nullable=False),
        sa.Column("montant_tva_centimes", sa.Integer(), nullable=False),
        sa.Column("montant_ttc_centimes", sa.Integer(), nullable=False),
        sa.Column("intent_stancer_id", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("url_paiement", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("code_reponse", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("message", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column(
            "cree_le",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column("paye_le", sa.DateTime(timezone=True), nullable=True),
        sa.Column("remboursement_demande_le", sa.DateTime(timezone=True), nullable=True),
        sa.Column("remboursement_stancer_id", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("rembourse_le", sa.DateTime(timezone=True), nullable=True),
        sa.Column("numero_facture", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("numero_avoir", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("donnees_facture", JSONB(none_as_null=True), nullable=True),
        sa.Column("pdf_facture_chemin", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("pdf_facture_empreinte", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("pdf_avoir_chemin", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("pdf_avoir_empreinte", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.ForeignKeyConstraint(
            ["hotel_id"],
            ["hotel.id"],
            name=op.f("fk_paiement_abonnement_hotel_id_hotel"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_paiement_abonnement")),
        sa.UniqueConstraint("intent_stancer_id", name=op.f("uq_paiement_abonnement_intent_stancer_id")),
        sa.UniqueConstraint("numero_avoir", name=op.f("uq_paiement_abonnement_numero_avoir")),
        sa.UniqueConstraint("numero_facture", name=op.f("uq_paiement_abonnement_numero_facture")),
    )
    op.create_index(op.f("ix_paiement_abonnement_hotel_id"), "paiement_abonnement", ["hotel_id"], unique=False)
    op.create_index(op.f("ix_paiement_abonnement_uuid"), "paiement_abonnement", ["uuid"], unique=True)
    op.create_index(
        "uq_paiement_abonnement_mensualite",
        "paiement_abonnement",
        ["hotel_id", "periode_debut"],
        unique=True,
        postgresql_where=sa.text("type_paiement = 'mensualite'"),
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
                    configuration_abonnement_plateforme,
                    abonnement,
                    paiement_abonnement
                TO app_runtime;
                GRANT USAGE, SELECT ON SEQUENCE paiement_abonnement_id_seq TO app_runtime;
            END IF;
        END
        $$;
        """
    )


def downgrade() -> None:
    op.drop_index("uq_paiement_abonnement_mensualite", table_name="paiement_abonnement")
    op.drop_index(op.f("ix_paiement_abonnement_uuid"), table_name="paiement_abonnement")
    op.drop_index(op.f("ix_paiement_abonnement_hotel_id"), table_name="paiement_abonnement")
    op.drop_table("paiement_abonnement")
    op.drop_table("abonnement")
    op.drop_table("configuration_abonnement_plateforme")
