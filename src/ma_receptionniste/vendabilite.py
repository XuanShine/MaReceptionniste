"""Chambres non vendables : réservables à la main, mais hors statistiques, disponibilités et envois WuBook."""

from __future__ import annotations

from collections.abc import Iterable

import sqlalchemy as sa
from sqlalchemy.orm import aliased
from sqlmodel import Session, select

from ma_receptionniste.models import Chambre, Consommation, Reservation, Sejour


def _ids_non_vendables():
    return select(Chambre.id).where(Chambre.non_vendable.is_(True))


def chambres_non_vendables(session: Session) -> set[int]:
    return set(session.exec(_ids_non_vendables()).all())


def sejour_vendable():
    """Condition SQL : le séjour occupe une chambre vendable."""
    return Sejour.chambre_id.notin_(_ids_non_vendables())


def reservation_vendable(reservation_id=Reservation.id):
    """Condition SQL : faux si tous les séjours de la réservation sont sur des chambres non vendables."""

    def a_un_sejour(non_vendable: bool):
        sejour, chambre = aliased(Sejour), aliased(Chambre)
        return (
            select(sejour.id)
            .join(chambre, chambre.id == sejour.chambre_id)
            .where(sejour.reservation_id == reservation_id)
            .where(chambre.non_vendable.is_(non_vendable))
            .exists()
        )

    return sa.or_(a_un_sejour(False), ~a_un_sejour(True))


def consommation_vendable():
    """Condition SQL : suit la chambre de la consommation, ou à défaut sa réservation."""
    return sa.or_(
        Consommation.chambre_id.notin_(_ids_non_vendables()),
        sa.and_(Consommation.chambre_id.is_(None), reservation_vendable(Consommation.reservation_id)),
    )


def sejours_vendables(sejours: Iterable[Sejour], non_vendables: set[int]) -> list[Sejour]:
    return [sejour for sejour in sejours if sejour.chambre_id not in non_vendables]
