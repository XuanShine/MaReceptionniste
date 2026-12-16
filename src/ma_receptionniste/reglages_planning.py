from sqlalchemy.dialects.postgresql import insert
from sqlmodel import Session

from ma_receptionniste.db import get_session
from ma_receptionniste.models import ParametresPlanning, ReglagesPlanning, ZoomPlanning
from ma_receptionniste.tenant import exiger_hotel_id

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


def lire_reglages_planning_en_session(session: Session, hotel_id: int | None = None) -> ReglagesPlanning:
    cible = exiger_hotel_id() if hotel_id is None else int(hotel_id)
    ligne = session.get(ParametresPlanning, cible)
    return ReglagesPlanning.model_validate(ligne) if ligne is not None else ReglagesPlanning()


def lire_reglages_planning() -> ReglagesPlanning:
    hotel_id = exiger_hotel_id()
    with get_session(hotel_id) as session:
        return lire_reglages_planning_en_session(session, hotel_id)


def enregistrer_reglages_planning(reglages: ReglagesPlanning) -> None:
    hotel_id = exiger_hotel_id()
    valeurs = reglages.model_dump(mode="json")
    table = ParametresPlanning.__table__
    with get_session(hotel_id) as session:
        session.execute(
            insert(table)
            .values(hotel_id=hotel_id, **valeurs)
            .on_conflict_do_update(index_elements=[table.c.hotel_id], set_=valeurs)
        )
        session.commit()
