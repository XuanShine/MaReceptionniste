from sqlalchemy.dialects.sqlite import insert

from ma_receptionniste.db import get_session
from ma_receptionniste.models import ParametresPlanning, ReglagesPlanning, ZoomPlanning

_ID_ETABLISSEMENT = 1
ZOOMS: dict[str, tuple[int, int]] = {
    ZoomPlanning.large: (7, 144),
    ZoomPlanning.normal: (14, 88),
    ZoomPlanning.compact: (30, 48),
}
DELAIS_INFOBULLE: dict[int, str] = {
    0: "Instantané (0 ms)",
    200: "Rapide (200 ms)",
    400: "Normal (400 ms)",
    700: "Lent (700 ms)",
}


def lire_reglages_planning() -> ReglagesPlanning:
    with get_session() as session:
        ligne = session.get(ParametresPlanning, _ID_ETABLISSEMENT)
        return ReglagesPlanning.model_validate(ligne) if ligne is not None else ReglagesPlanning()


def enregistrer_reglages_planning(reglages: ReglagesPlanning) -> None:
    valeurs = reglages.model_dump(mode="json")
    table = ParametresPlanning.__table__
    with get_session() as session:
        session.execute(
            insert(table)
            .values(id=_ID_ETABLISSEMENT, **valeurs)
            .on_conflict_do_update(index_elements=[table.c.id], set_=valeurs)
        )
        session.commit()
