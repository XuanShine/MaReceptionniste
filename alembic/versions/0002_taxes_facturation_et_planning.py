"""taxes facturation et planning

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-10 20:32:58.026456

"""

import sqlalchemy as sa

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "taxe_sejour",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column(
            "hotel_id",
            sa.Integer(),
            server_default=sa.text("(NULLIF(current_setting('app.current_hotel_id'::text, true), ''::text))::integer"),
            nullable=False,
        ),
        sa.Column("nom", sa.String(), nullable=False),
        sa.Column("prix_unitaire_centimes", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("mode_calcul", sa.String(), server_default=sa.text("'par_adulte_et_nuit'"), nullable=False),
        sa.Column("date_debut_validite", sa.Date(), nullable=True),
        sa.Column("date_fin_validite", sa.Date(), nullable=True),
        sa.Column("par_defaut", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("actif", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("wubook_addon_id", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(
            ["hotel_id"], ["hotel.id"], name=op.f("fk_taxe_sejour_hotel_id_hotel"), ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_taxe_sejour")),
        sa.UniqueConstraint("hotel_id", "nom", name="uq_taxe_sejour_hotel_nom"),
    )
    op.create_index(op.f("ix_taxe_sejour_hotel_id"), "taxe_sejour", ["hotel_id"], unique=False)
    op.create_index("uq_taxe_sejour_hotel_wubook_addon_id", "taxe_sejour", ["hotel_id", "wubook_addon_id"], unique=True)
    op.create_table(
        "sejour_taxe_sejour",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column(
            "hotel_id",
            sa.Integer(),
            server_default=sa.text("(NULLIF(current_setting('app.current_hotel_id'::text, true), ''::text))::integer"),
            nullable=False,
        ),
        sa.Column("sejour_id", sa.Integer(), nullable=False),
        sa.Column("taxe_sejour_id", sa.Integer(), nullable=True),
        sa.Column("libelle", sa.String(), nullable=False),
        sa.Column("prix_unitaire_centimes", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("mode_calcul", sa.String(), server_default=sa.text("'par_adulte_et_nuit'"), nullable=False),
        sa.Column("quantite_par_nuit", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("quantite", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("statut_collecte", sa.String(), server_default=sa.text("'a_collecter'"), nullable=False),
        sa.Column("motif_exoneration", sa.String(), nullable=True),
        sa.Column("synchronisee", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("facture_id", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(
            ["facture_id"], ["facture.id"], name=op.f("fk_sejour_taxe_sejour_facture_id_facture"), ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id"], ["hotel.id"], name=op.f("fk_sejour_taxe_sejour_hotel_id_hotel"), ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["sejour_id"], ["sejour.id"], name=op.f("fk_sejour_taxe_sejour_sejour_id_sejour"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["taxe_sejour_id"],
            ["taxe_sejour.id"],
            name=op.f("fk_sejour_taxe_sejour_taxe_sejour_id_taxe_sejour"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sejour_taxe_sejour")),
    )
    op.create_index(op.f("ix_sejour_taxe_sejour_facture_id"), "sejour_taxe_sejour", ["facture_id"], unique=False)
    op.create_index(op.f("ix_sejour_taxe_sejour_hotel_id"), "sejour_taxe_sejour", ["hotel_id"], unique=False)
    op.create_index(op.f("ix_sejour_taxe_sejour_sejour_id"), "sejour_taxe_sejour", ["sejour_id"], unique=False)
    op.create_index(
        op.f("ix_sejour_taxe_sejour_taxe_sejour_id"), "sejour_taxe_sejour", ["taxe_sejour_id"], unique=False
    )
    op.create_table(
        "sejour_taxe_sejour_date",
        sa.Column(
            "hotel_id",
            sa.Integer(),
            server_default=sa.text("(NULLIF(current_setting('app.current_hotel_id'::text, true), ''::text))::integer"),
            nullable=False,
        ),
        sa.Column("sejour_taxe_sejour_id", sa.Integer(), nullable=False),
        sa.Column("date", sa.Date(), nullable=False),
        sa.ForeignKeyConstraint(
            ["hotel_id"], ["hotel.id"], name=op.f("fk_sejour_taxe_sejour_date_hotel_id_hotel"), ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["sejour_taxe_sejour_id"],
            ["sejour_taxe_sejour.id"],
            name=op.f("fk_sejour_taxe_sejour_date_sejour_taxe_sejour_id_sejour_taxe_sejour"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("sejour_taxe_sejour_id", "date", name=op.f("pk_sejour_taxe_sejour_date")),
    )
    op.create_index(op.f("ix_sejour_taxe_sejour_date_hotel_id"), "sejour_taxe_sejour_date", ["hotel_id"], unique=False)
    op.add_column("consommation", sa.Column("facture_id", sa.Integer(), nullable=True))
    op.create_index(op.f("ix_consommation_facture_id"), "consommation", ["facture_id"], unique=False)
    op.create_foreign_key(
        op.f("fk_consommation_facture_id_facture"),
        "consommation",
        "facture",
        ["facture_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.add_column(
        "facture", sa.Column("type_facture", sa.String(), server_default=sa.text("'facture'"), nullable=False)
    )
    op.add_column("facture", sa.Column("annule_facture_id", sa.Integer(), nullable=True))
    op.add_column("facture", sa.Column("annule_facture_numero", sa.Integer(), nullable=True))
    op.add_column("facture", sa.Column("annule_facture_date", sa.Date(), nullable=True))
    op.add_column("facture", sa.Column("destinataire_email", sa.String(), nullable=True))
    op.add_column("facture", sa.Column("sejour_reference", sa.String(), nullable=True))
    op.add_column("facture", sa.Column("sejour_periode", sa.String(), nullable=True))
    op.drop_index(op.f("uq_facture_hotel_courante"), table_name="facture", postgresql_where=sa.text("courante IS TRUE"))
    op.create_index(
        "uq_facture_hotel_annule_facture",
        "facture",
        ["hotel_id", "annule_facture_id"],
        unique=True,
        postgresql_where=sa.text("annule_facture_id IS NOT NULL"),
    )
    op.create_foreign_key(
        op.f("fk_facture_annule_facture_id_facture"),
        "facture",
        "facture",
        ["annule_facture_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.add_column("ligne_facture", sa.Column("sejour_id", sa.Integer(), nullable=True))
    op.add_column("ligne_facture", sa.Column("sejour_taxe_sejour_id", sa.Integer(), nullable=True))
    op.add_column("ligne_facture", sa.Column("consommation_id", sa.Integer(), nullable=True))
    op.create_index(op.f("ix_ligne_facture_consommation_id"), "ligne_facture", ["consommation_id"], unique=False)
    op.create_index(op.f("ix_ligne_facture_sejour_id"), "ligne_facture", ["sejour_id"], unique=False)
    op.create_index(
        op.f("ix_ligne_facture_sejour_taxe_sejour_id"), "ligne_facture", ["sejour_taxe_sejour_id"], unique=False
    )
    op.create_foreign_key(
        op.f("fk_ligne_facture_consommation_id_consommation"),
        "ligne_facture",
        "consommation",
        ["consommation_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(
        op.f("fk_ligne_facture_sejour_id_sejour"), "ligne_facture", "sejour", ["sejour_id"], ["id"], ondelete="SET NULL"
    )
    op.create_foreign_key(
        op.f("fk_ligne_facture_sejour_taxe_sejour_id_sejour_taxe_sejour"),
        "ligne_facture",
        "sejour_taxe_sejour",
        ["sejour_taxe_sejour_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.add_column(
        "parametres_planning",
        sa.Column("infobulles_actives", sa.Boolean(), server_default=sa.text("true"), nullable=False),
    )
    op.add_column(
        "parametres_planning",
        sa.Column("infobulle_delai_ms", sa.Integer(), server_default=sa.text("400"), nullable=False),
    )
    op.add_column(
        "parametres_planning",
        sa.Column("infobulle_chambre_en_tete", sa.Boolean(), server_default=sa.text("true"), nullable=False),
    )
    op.add_column(
        "parametres_planning",
        sa.Column("infobulle_occupation", sa.Boolean(), server_default=sa.text("true"), nullable=False),
    )
    op.add_column(
        "parametres_planning",
        sa.Column("infobulle_chambre_groupe", sa.Boolean(), server_default=sa.text("true"), nullable=False),
    )
    op.add_column(
        "parametres_planning",
        sa.Column("infobulle_horaires", sa.Boolean(), server_default=sa.text("true"), nullable=False),
    )
    op.add_column(
        "parametres_planning",
        sa.Column("infobulle_partenaire", sa.Boolean(), server_default=sa.text("true"), nullable=False),
    )
    op.add_column(
        "parametres_planning",
        sa.Column("infobulle_reglement", sa.Boolean(), server_default=sa.text("true"), nullable=False),
    )
    op.add_column(
        "parametres_planning",
        sa.Column("infobulle_etiquettes", sa.Boolean(), server_default=sa.text("true"), nullable=False),
    )
    op.add_column(
        "parametres_planning",
        sa.Column("infobulle_consommations", sa.Boolean(), server_default=sa.text("true"), nullable=False),
    )
    op.add_column(
        "parametres_planning",
        sa.Column("infobulle_notes", sa.Boolean(), server_default=sa.text("true"), nullable=False),
    )
    op.add_column(
        "parametres_planning",
        sa.Column("infobulle_notes_internes", sa.Boolean(), server_default=sa.text("true"), nullable=False),
    )
    op.add_column(
        "parametres_planning",
        sa.Column("infobulle_evenements", sa.Boolean(), server_default=sa.text("true"), nullable=False),
    )
    op.add_column(
        "parametres_planning",
        sa.Column("infobulle_coordonnees", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.add_column(
        "parametres_planning",
        sa.Column("infobulle_notes_client_facturation", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.add_column("reglement", sa.Column("facture_id", sa.Integer(), nullable=True))
    op.create_index(op.f("ix_reglement_facture_id"), "reglement", ["facture_id"], unique=False)
    op.create_foreign_key(
        op.f("fk_reglement_facture_id_facture"), "reglement", "facture", ["facture_id"], ["id"], ondelete="RESTRICT"
    )
    op.add_column("reglement_facture", sa.Column("reglement_id", sa.Integer(), nullable=True))
    op.create_index(op.f("ix_reglement_facture_reglement_id"), "reglement_facture", ["reglement_id"], unique=False)
    op.create_foreign_key(
        op.f("fk_reglement_facture_reglement_id_reglement"),
        "reglement_facture",
        "reglement",
        ["reglement_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.add_column("reservation", sa.Column("heure_check_in", sa.String(), nullable=True))
    op.add_column("reservation", sa.Column("heure_check_out", sa.String(), nullable=True))
    op.add_column("sejour", sa.Column("facture_id", sa.Integer(), nullable=True))
    op.create_index(op.f("ix_sejour_facture_id"), "sejour", ["facture_id"], unique=False)
    op.create_foreign_key(
        op.f("fk_sejour_facture_id_facture"), "sejour", "facture", ["facture_id"], ["id"], ondelete="RESTRICT"
    )

    for table in ("taxe_sejour", "sejour_taxe_sejour", "sejour_taxe_sejour_date"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(f"""
            CREATE POLICY isolation_hotel ON {table}
            USING (hotel_id = NULLIF(current_setting('app.current_hotel_id', true), '')::integer)
            WITH CHECK (hotel_id = NULLIF(current_setting('app.current_hotel_id', true), '')::integer)
        """)

    # En 0001 une facture courante couvrait toute la réservation.
    for table in ("sejour", "consommation", "reglement"):
        op.execute(f"""
            UPDATE {table} AS ligne SET facture_id = f.id
            FROM facture AS f
            WHERE f.courante AND f.reservation_id = ligne.reservation_id AND f.hotel_id = ligne.hotel_id
        """)
    op.execute("""
        INSERT INTO taxe_sejour (hotel_id, nom, prix_unitaire_centimes, par_defaut)
        SELECT id, 'Taxe de séjour', taxe_sejour_centimes, true FROM hotel
    """)
    op.execute("""
        INSERT INTO sejour_taxe_sejour (
            hotel_id, sejour_id, taxe_sejour_id, libelle, prix_unitaire_centimes,
            quantite_par_nuit, quantite, facture_id
        )
        SELECT s.hotel_id, s.id, t.id, t.nom, t.prix_unitaire_centimes,
               CASE WHEN s.date_fin > s.date_debut THEN greatest(s.adultes, 0) ELSE 0 END,
               greatest(s.adultes, 0) * greatest(s.date_fin - s.date_debut, 0), s.facture_id
        FROM sejour AS s JOIN taxe_sejour AS t ON t.hotel_id = s.hotel_id
    """)
    op.execute("""
        INSERT INTO sejour_taxe_sejour_date (hotel_id, sejour_taxe_sejour_id, date)
        SELECT s.hotel_id, l.id, s.date_debut + nuit
        FROM sejour_taxe_sejour AS l JOIN sejour AS s ON s.id = l.sejour_id AND s.hotel_id = l.hotel_id
        CROSS JOIN LATERAL generate_series(0, s.date_fin - s.date_debut - 1) AS nuit
    """)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint(op.f("fk_sejour_facture_id_facture"), "sejour", type_="foreignkey")
    op.drop_index(op.f("ix_sejour_facture_id"), table_name="sejour")
    op.drop_column("sejour", "facture_id")
    op.drop_column("reservation", "heure_check_out")
    op.drop_column("reservation", "heure_check_in")
    op.drop_constraint(op.f("fk_reglement_facture_reglement_id_reglement"), "reglement_facture", type_="foreignkey")
    op.drop_index(op.f("ix_reglement_facture_reglement_id"), table_name="reglement_facture")
    op.drop_column("reglement_facture", "reglement_id")
    op.drop_constraint(op.f("fk_reglement_facture_id_facture"), "reglement", type_="foreignkey")
    op.drop_index(op.f("ix_reglement_facture_id"), table_name="reglement")
    op.drop_column("reglement", "facture_id")
    op.drop_column("parametres_planning", "infobulle_notes_client_facturation")
    op.drop_column("parametres_planning", "infobulle_coordonnees")
    op.drop_column("parametres_planning", "infobulle_evenements")
    op.drop_column("parametres_planning", "infobulle_notes_internes")
    op.drop_column("parametres_planning", "infobulle_notes")
    op.drop_column("parametres_planning", "infobulle_consommations")
    op.drop_column("parametres_planning", "infobulle_etiquettes")
    op.drop_column("parametres_planning", "infobulle_reglement")
    op.drop_column("parametres_planning", "infobulle_partenaire")
    op.drop_column("parametres_planning", "infobulle_horaires")
    op.drop_column("parametres_planning", "infobulle_chambre_groupe")
    op.drop_column("parametres_planning", "infobulle_occupation")
    op.drop_column("parametres_planning", "infobulle_chambre_en_tete")
    op.drop_column("parametres_planning", "infobulle_delai_ms")
    op.drop_column("parametres_planning", "infobulles_actives")
    op.drop_constraint(
        op.f("fk_ligne_facture_sejour_taxe_sejour_id_sejour_taxe_sejour"), "ligne_facture", type_="foreignkey"
    )
    op.drop_constraint(op.f("fk_ligne_facture_sejour_id_sejour"), "ligne_facture", type_="foreignkey")
    op.drop_constraint(op.f("fk_ligne_facture_consommation_id_consommation"), "ligne_facture", type_="foreignkey")
    op.drop_index(op.f("ix_ligne_facture_sejour_taxe_sejour_id"), table_name="ligne_facture")
    op.drop_index(op.f("ix_ligne_facture_sejour_id"), table_name="ligne_facture")
    op.drop_index(op.f("ix_ligne_facture_consommation_id"), table_name="ligne_facture")
    op.drop_column("ligne_facture", "consommation_id")
    op.drop_column("ligne_facture", "sejour_taxe_sejour_id")
    op.drop_column("ligne_facture", "sejour_id")
    op.drop_constraint(op.f("fk_facture_annule_facture_id_facture"), "facture", type_="foreignkey")
    op.drop_index(
        "uq_facture_hotel_annule_facture",
        table_name="facture",
        postgresql_where=sa.text("annule_facture_id IS NOT NULL"),
    )
    op.create_index(
        op.f("uq_facture_hotel_courante"),
        "facture",
        ["hotel_id", "reservation_id"],
        unique=True,
        postgresql_where=sa.text("courante IS TRUE"),
    )
    op.drop_column("facture", "sejour_periode")
    op.drop_column("facture", "sejour_reference")
    op.drop_column("facture", "destinataire_email")
    op.drop_column("facture", "annule_facture_date")
    op.drop_column("facture", "annule_facture_numero")
    op.drop_column("facture", "annule_facture_id")
    op.drop_column("facture", "type_facture")
    op.drop_constraint(op.f("fk_consommation_facture_id_facture"), "consommation", type_="foreignkey")
    op.drop_index(op.f("ix_consommation_facture_id"), table_name="consommation")
    op.drop_column("consommation", "facture_id")
    op.drop_index(op.f("ix_sejour_taxe_sejour_date_hotel_id"), table_name="sejour_taxe_sejour_date")
    op.drop_table("sejour_taxe_sejour_date")
    op.drop_index(op.f("ix_sejour_taxe_sejour_taxe_sejour_id"), table_name="sejour_taxe_sejour")
    op.drop_index(op.f("ix_sejour_taxe_sejour_sejour_id"), table_name="sejour_taxe_sejour")
    op.drop_index(op.f("ix_sejour_taxe_sejour_hotel_id"), table_name="sejour_taxe_sejour")
    op.drop_index(op.f("ix_sejour_taxe_sejour_facture_id"), table_name="sejour_taxe_sejour")
    op.drop_table("sejour_taxe_sejour")
    op.drop_index("uq_taxe_sejour_hotel_wubook_addon_id", table_name="taxe_sejour")
    op.drop_index(op.f("ix_taxe_sejour_hotel_id"), table_name="taxe_sejour")
    op.drop_table("taxe_sejour")
