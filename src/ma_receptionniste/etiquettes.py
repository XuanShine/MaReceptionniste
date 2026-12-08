import re
from collections.abc import Iterable
from datetime import UTC, datetime

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, func, select

from ma_receptionniste.db import get_session
from ma_receptionniste.models import Chambre, Etiquette, Historique, Sejour, SejourEtiquette

COULEUR_ETIQUETTE_PAR_DEFAUT = "#3b82f6"
_MOTIF_COULEUR_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")


class EtiquetteInvalide(ValueError):
    """Une étiquette ou son association à un séjour est refusée."""


def _exiger_nom(nom: str | None) -> str:
    propre = " ".join((nom or "").split())
    if not propre:
        raise EtiquetteInvalide("Le nom de l'étiquette est obligatoire")
    return propre


def _exiger_couleur(couleur: str | None) -> str:
    propre = (couleur or "").strip().lower()
    if not _MOTIF_COULEUR_HEX.match(propre):
        raise EtiquetteInvalide("La couleur doit être au format #RRGGBB")
    return propre


def _nom_existe(session: Session, nom: str, exclure_id: int | None = None) -> bool:
    cible = nom.casefold()
    requete = select(Etiquette.id, Etiquette.nom)
    if exclure_id is not None:
        requete = requete.where(Etiquette.id != exclure_id)
    return any(existant.casefold() == cible for _, existant in session.exec(requete))


def _commit_unique(session: Session) -> None:
    try:
        session.commit()
    except IntegrityError as erreur:
        session.rollback()
        if getattr(erreur.orig, "sqlite_errorname", None) in (
            "SQLITE_CONSTRAINT_UNIQUE",
            "SQLITE_CONSTRAINT_PRIMARYKEY",
        ):
            raise EtiquetteInvalide("Cette étiquette existe déjà") from erreur
        raise


def etiquettes_triees(etiquettes: Iterable[Etiquette]) -> list[dict]:
    triees = sorted(etiquettes, key=lambda etiquette: (etiquette.nom.casefold(), etiquette.id or 0))
    return [
        {
            "id": etiquette.id,
            "nom": etiquette.nom,
            "couleur": etiquette.couleur,
        }
        for etiquette in triees
    ]


def lister_etiquettes() -> list[dict]:
    with get_session() as session:
        lignes = session.exec(
            select(Etiquette, func.count(SejourEtiquette.sejour_id))
            .outerjoin(SejourEtiquette, SejourEtiquette.etiquette_id == Etiquette.id)
            .group_by(Etiquette.id)
        ).all()
        resultat = [
            {
                "id": etiquette.id,
                "nom": etiquette.nom,
                "couleur": etiquette.couleur,
                "nb_sejours": int(nb_sejours),
            }
            for etiquette, nb_sejours in lignes
        ]
    resultat.sort(key=lambda item: (item["nom"].casefold(), item["id"] or 0))
    return resultat


def creer_etiquette(nom: str, couleur: str) -> int:
    nom_propre = _exiger_nom(nom)
    couleur_propre = _exiger_couleur(couleur)
    with get_session() as session:
        if _nom_existe(session, nom_propre):
            raise EtiquetteInvalide("Cette étiquette existe déjà")
        etiquette = Etiquette(nom=nom_propre, couleur=couleur_propre)
        session.add(etiquette)
        _commit_unique(session)
        assert etiquette.id is not None
        return etiquette.id


def modifier_etiquette(etiquette_id: int, nom: str, couleur: str) -> bool:
    nom_propre = _exiger_nom(nom)
    couleur_propre = _exiger_couleur(couleur)
    with get_session() as session:
        etiquette = session.get(Etiquette, etiquette_id)
        if etiquette is None:
            raise EtiquetteInvalide("Cette étiquette est introuvable")
        if etiquette.nom == nom_propre and etiquette.couleur.lower() == couleur_propre:
            return False
        if (
            etiquette.nom.casefold() != nom_propre.casefold()
            and _nom_existe(session, nom_propre, exclure_id=etiquette_id)
        ):
            raise EtiquetteInvalide("Cette étiquette existe déjà")
        etiquette.nom = nom_propre
        etiquette.couleur = couleur_propre
        session.add(etiquette)
        _commit_unique(session)
        return True


def supprimer_etiquette(etiquette_id: int) -> None:
    with get_session() as session:
        etiquette = session.get(Etiquette, etiquette_id)
        if etiquette is None:
            raise EtiquetteInvalide("Cette étiquette est introuvable")
        session.delete(etiquette)
        session.commit()


def _journaliser_etiquette(
    session: Session,
    sejour: Sejour,
    user_id: int | None,
    action: str,
    nom_etiquette: str,
) -> None:
    chambre = session.get(Chambre, sejour.chambre_id)
    nom_chambre = chambre.nom if chambre is not None else str(sejour.chambre_id)
    session.add(
        Historique(
            reservation_id=sejour.reservation_id,
            user_id=user_id,
            description=f"Étiquette « {nom_etiquette} » {action} (chambre {nom_chambre})",
            date=datetime.now(UTC),
        )
    )


def ajouter_etiquette_sejour(sejour_id: int, etiquette_id: int, user_id: int | None = None) -> bool:
    with get_session() as session:
        sejour = session.get(Sejour, sejour_id)
        if sejour is None:
            raise EtiquetteInvalide("Ce séjour est introuvable")
        etiquette = session.get(Etiquette, etiquette_id)
        if etiquette is None:
            raise EtiquetteInvalide("Cette étiquette est introuvable")
        if session.get(SejourEtiquette, (sejour_id, etiquette_id)) is not None:
            return False
        session.add(SejourEtiquette(sejour_id=sejour_id, etiquette_id=etiquette_id))
        _journaliser_etiquette(session, sejour, user_id, "ajoutée au séjour", etiquette.nom)
        session.commit()
        return True


def retirer_etiquette_sejour(sejour_id: int, etiquette_id: int, user_id: int | None = None) -> bool:
    with get_session() as session:
        sejour = session.get(Sejour, sejour_id)
        if sejour is None:
            raise EtiquetteInvalide("Ce séjour est introuvable")
        lien = session.get(SejourEtiquette, (sejour_id, etiquette_id))
        if lien is None:
            return False
        etiquette = session.get(Etiquette, etiquette_id)
        nom_etiquette = etiquette.nom if etiquette is not None else str(etiquette_id)
        session.delete(lien)
        _journaliser_etiquette(session, sejour, user_id, "retirée du séjour", nom_etiquette)
        session.commit()
        return True


def appliquer_etiquettes_sejour_en_session(
    session: Session,
    sejour: Sejour,
    etiquettes_ids: Iterable[int],
) -> None:
    ids = [
        identifiant
        for identifiant in dict.fromkeys(etiquettes_ids)
        if not isinstance(identifiant, bool) and isinstance(identifiant, int) and identifiant > 0
    ]
    if not ids:
        sejour.etiquettes = []
        return
    etiquettes = list(session.exec(select(Etiquette).where(Etiquette.id.in_(ids))).all())
    sejour.etiquettes = etiquettes
