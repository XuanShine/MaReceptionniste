"""Catégories comptables des produits, avec un taux de TVA commun à toute la catégorie."""

import sqlalchemy as sa
import sqlmodel.sql.sqltypes

from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None

_HOTEL_ID_DEFAULT = sa.text("(NULLIF(current_setting('app.current_hotel_id'::text, true), ''::text))::integer")


def upgrade() -> None:
    op.create_table(
        "categorie_comptable",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("hotel_id", sa.Integer(), server_default=_HOTEL_ID_DEFAULT, nullable=False),
        sa.Column("nom", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("taux_tva_pour_mille", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["hotel_id"], ["hotel.id"], name=op.f("fk_categorie_comptable_hotel_id_hotel"), ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_categorie_comptable")),
        sa.UniqueConstraint("hotel_id", "nom", name="uq_categorie_comptable_hotel_nom"),
        sa.UniqueConstraint("hotel_id", "id", "taux_tva_pour_mille", name="uq_categorie_comptable_hotel_id_taux"),
    )
    op.create_index(op.f("ix_categorie_comptable_hotel_id"), "categorie_comptable", ["hotel_id"], unique=False)
    op.execute("ALTER TABLE categorie_comptable ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE categorie_comptable FORCE ROW LEVEL SECURITY")
    op.execute("""
        CREATE POLICY isolation_hotel ON categorie_comptable
        USING (hotel_id = NULLIF(current_setting('app.current_hotel_id', true), '')::integer)
        WITH CHECK (hotel_id = NULLIF(current_setting('app.current_hotel_id', true), '')::integer)
    """)

    op.add_column("produit", sa.Column("categorie_comptable_id", sa.Integer(), nullable=True))
    op.create_index(op.f("ix_produit_categorie_comptable_id"), "produit", ["categorie_comptable_id"], unique=False)
    op.create_foreign_key(
        "fk_produit_categorie_comptable_taux",
        "produit",
        "categorie_comptable",
        ["hotel_id", "categorie_comptable_id", "taux_tva_pour_mille"],
        ["hotel_id", "id", "taux_tva_pour_mille"],
        onupdate="CASCADE",
        ondelete="RESTRICT",
    )


def downgrade() -> None:
    op.drop_constraint("fk_produit_categorie_comptable_taux", "produit", type_="foreignkey")
    op.drop_index(op.f("ix_produit_categorie_comptable_id"), table_name="produit")
    op.drop_column("produit", "categorie_comptable_id")
    op.drop_table("categorie_comptable")
