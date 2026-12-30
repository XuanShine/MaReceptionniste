"""Renomme le plan de parité en « Parité Channel Manager »."""

from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None


def _renommer_parite(ancien: str, nouveau: str) -> None:
    op.execute(
        f"""
        UPDATE plan_tarifaire
        SET nom = '{nouveau}'
        WHERE wubook_id = 0 AND nom = '{ancien}'
        """
    )
    op.execute(
        f"""
        UPDATE plan_tarifaire
        SET etat_wubook = jsonb_set(etat_wubook, '{{nom}}', to_jsonb('{nouveau}'::text), false)
        WHERE wubook_id = 0 AND etat_wubook->>'nom' = '{ancien}'
        """
    )
    op.execute(
        f"""
        UPDATE plan_tarifaire
        SET etat_reference = jsonb_set(etat_reference, '{{nom}}', to_jsonb('{nouveau}'::text), false)
        WHERE wubook_id = 0 AND etat_reference->>'nom' = '{ancien}'
        """
    )


def upgrade() -> None:
    _renommer_parite("Parité WuBook", "Parité Channel Manager")


def downgrade() -> None:
    _renommer_parite("Parité Channel Manager", "Parité WuBook")
