"""Tâches à cocher par la réception : ponctuelles (une date) ou régulières (jours de la semaine)."""

from collections.abc import Iterable
from datetime import date, datetime

import sqlalchemy as sa
from sqlmodel import Session, select

from ma_receptionniste.db import get_session
from ma_receptionniste.facturation import aujourd_hui_hotel, fuseau_hotel
from ma_receptionniste.models import RealisationTache, TacheReception, TypeTache, User

LONGUEUR_LIBELLE_TACHE = 200


class TacheInvalide(ValueError):
    """La saisie ou l'action demandée sur une tâche est refusée."""


def _exiger_saisie(
    type_tache: TypeTache, libelle: str, date_debut: date | None, jours_semaine: Iterable[int]
) -> tuple[str, date, list[int]]:
    propre = " ".join((libelle or "").split())
    if not propre:
        raise TacheInvalide("Renseignez la tâche à faire")
    if len(propre) > LONGUEUR_LIBELLE_TACHE:
        raise TacheInvalide(f"La tâche ne peut pas dépasser {LONGUEUR_LIBELLE_TACHE} caractères")
    if not isinstance(date_debut, date) or isinstance(date_debut, datetime):
        raise TacheInvalide("Renseignez une date valide")
    if type_tache == TypeTache.ponctuelle:
        return propre, date_debut, []
    jours = sorted(set(jours_semaine))
    if not jours:
        raise TacheInvalide("Choisissez au moins un jour de la semaine")
    if any(jour not in range(7) for jour in jours):
        raise TacheInvalide("Un jour de la semaine est invalide")
    return propre, date_debut, jours


def _exiger_tache(session: Session, tache_id: int, *, verrouiller: bool = False) -> TacheReception:
    requete = select(TacheReception).where(TacheReception.id == tache_id)
    if verrouiller:
        requete = requete.with_for_update()
    tache = session.exec(requete).first()
    if tache is None:
        raise TacheInvalide("Cette tâche n'existe plus")
    return tache


def creer_tache(
    libelle: str, *, type_tache: TypeTache | str, date_debut: date | None, jours_semaine: Iterable[int] = ()
) -> int:
    try:
        type_tache = TypeTache(str(type_tache))
    except ValueError as erreur:
        raise TacheInvalide("Le type de tâche est invalide") from erreur
    propre, debut, jours = _exiger_saisie(type_tache, libelle, date_debut, jours_semaine)
    with get_session() as session:
        tache = TacheReception(libelle=propre, type_tache=type_tache, date_debut=debut, jours_semaine=jours)
        session.add(tache)
        session.commit()
        assert tache.id is not None
        return tache.id


def modifier_tache(
    tache_id: int, *, libelle: str, date_debut: date | None, jours_semaine: Iterable[int] = ()
) -> None:
    with get_session() as session:
        tache = _exiger_tache(session, tache_id)
        tache.libelle, tache.date_debut, tache.jours_semaine = _exiger_saisie(
            TypeTache(tache.type_tache), libelle, date_debut, jours_semaine
        )
        session.commit()


def supprimer_tache(tache_id: int) -> None:
    with get_session() as session:
        session.delete(_exiger_tache(session, tache_id))
        session.commit()


def marquer_tache(
    tache_id: int, jour: date, user_id: int | None, *, faite: bool, aujourd_hui: date | None = None
) -> None:
    """Coche ou décoche une tâche. L'état demandé est explicite : deux clics simultanés ne s'annulent pas."""
    with get_session() as session:
        aujourd_hui = aujourd_hui or aujourd_hui_hotel(session)
        # Le verrou garantit une seule réalisation par tâche ponctuelle, quel que soit le jour affiché.
        tache = _exiger_tache(session, tache_id, verrouiller=True)
        realisations = select(RealisationTache).where(RealisationTache.tache_id == tache_id)
        if tache.type_tache == TypeTache.ponctuelle:
            jour = aujourd_hui
        else:
            if faite and jour > aujourd_hui:
                raise TacheInvalide("Une tâche régulière ne se coche pas à l'avance")
            realisations = realisations.where(RealisationTache.jour == jour)
        existante = session.exec(realisations).first()
        if faite and existante is None:
            session.add(RealisationTache(tache_id=tache_id, jour=jour, user_id=user_id))
        elif not faite and existante is not None:
            session.delete(existante)
        session.commit()


def taches_du_jour(jour: date | None = None, *, aujourd_hui: date | None = None) -> dict:
    """Tâches à afficher pour un jour. Les ponctuelles en retard sont reportées sur aujourd'hui."""
    with get_session() as session:
        aujourd_hui = aujourd_hui or aujourd_hui_hotel(session)
        jour = jour or aujourd_hui
        fuseau = fuseau_hotel(session)

        def ligne(tache: TacheReception, realisation: RealisationTache | None, auteur: str | None) -> dict:
            ponctuelle = tache.type_tache == TypeTache.ponctuelle
            return {
                "id": tache.id,
                "libelle": tache.libelle,
                "date_debut": tache.date_debut,
                "faite": realisation is not None,
                "fait_le": realisation.fait_le.astimezone(fuseau) if realisation is not None else None,
                "fait_par": auteur,
                "en_retard": ponctuelle and realisation is None and tache.date_debut < aujourd_hui,
                "cochable": ponctuelle or jour <= aujourd_hui,
            }

        regulieres = [
            ligne(tache, realisation, auteur)
            for tache, realisation, auteur in session.exec(
                select(TacheReception, RealisationTache, User.nom)
                .outerjoin(
                    RealisationTache,
                    sa.and_(RealisationTache.tache_id == TacheReception.id, RealisationTache.jour == jour),
                )
                .outerjoin(User, User.id == RealisationTache.user_id)
                .where(TacheReception.type_tache == TypeTache.reguliere)
                .order_by(TacheReception.id)
            )
            # Une tâche déjà cochée reste visible même si ses jours ont changé depuis.
            if realisation is not None or (tache.date_debut <= jour and jour.weekday() in tache.jours_semaine)
        ]

        visibles = [TacheReception.date_debut == jour, RealisationTache.jour == jour]
        if jour == aujourd_hui:
            visibles.append(sa.and_(RealisationTache.id.is_(None), TacheReception.date_debut < jour))
        ponctuelles = [
            ligne(*resultat)
            for resultat in session.exec(
                select(TacheReception, RealisationTache, User.nom)
                .outerjoin(RealisationTache, RealisationTache.tache_id == TacheReception.id)
                .outerjoin(User, User.id == RealisationTache.user_id)
                .where(TacheReception.type_tache == TypeTache.ponctuelle)
                .where(sa.or_(*visibles))
                .order_by(TacheReception.date_debut, TacheReception.id)
            )
        ]

    toutes = regulieres + ponctuelles
    return {
        "jour": jour,
        "regulieres": regulieres,
        "ponctuelles": ponctuelles,
        "nb_faites": sum(tache["faite"] for tache in toutes),
        "nb_total": len(toutes),
    }


def lister_taches() -> list[dict]:
    """Toutes les régulières, puis les ponctuelles qui restent à faire."""
    with get_session() as session:
        taches = session.exec(
            select(TacheReception)
            .where(
                sa.or_(
                    TacheReception.type_tache == TypeTache.reguliere,
                    ~sa.exists().where(RealisationTache.tache_id == TacheReception.id),
                )
            )
            .order_by(TacheReception.type_tache.desc(), TacheReception.date_debut, TacheReception.id)
        ).all()
        return [
            {
                "id": tache.id,
                "libelle": tache.libelle,
                "type_tache": TypeTache(tache.type_tache),
                "date_debut": tache.date_debut,
                "jours_semaine": list(tache.jours_semaine),
            }
            for tache in taches
        ]
