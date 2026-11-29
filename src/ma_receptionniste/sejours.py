from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date
from types import MappingProxyType
from typing import Any

from sqlmodel import Session, select

from ma_receptionniste.models import Chambre, Reservation, Sejour, StatutReservation, TypeChambre

INCHANGE = object()


class SejourInvalide(ValueError):
    """date_fin n'est pas strictement après date_debut."""


class ChambreOccupee(ValueError):
    """Un séjour non annulé occupe déjà cette chambre sur ces nuits."""


@dataclass(frozen=True)
class DeplacementEnAttente:
    chambre_origine_id: int
    chambre_cible_id: int

    def __post_init__(self) -> None:
        if self.chambre_origine_id == self.chambre_cible_id:
            raise ValueError("La chambre cible doit différer de la chambre d'origine")


@dataclass(frozen=True)
class ChangementChambre:
    sejour_id: int
    reservation_id: int
    ancienne_chambre_nom: str
    nouvelle_chambre_nom: str
    date_debut: date
    date_fin: date


@dataclass(frozen=True)
class BrouillonDelogement:
    _entries: Mapping[int, DeplacementEnAttente] = field(default_factory=lambda: MappingProxyType({}))

    @property
    def deplacements(self) -> dict[int, int]:
        return {sejour_id: dep.chambre_cible_id for sejour_id, dep in self._entries.items()}

    @property
    def est_vide(self) -> bool:
        return not self._entries

    @property
    def nombre_modifications(self) -> int:
        return len(self._entries)

    def chambre_de(self, sejour_id: int, chambre_base_id: int) -> int:
        deplacement = self._entries.get(sejour_id)
        return deplacement.chambre_cible_id if deplacement is not None else chambre_base_id

    def est_deplace(self, sejour_id: int) -> bool:
        return sejour_id in self._entries

    def deplacer(
        self,
        *,
        sejour_id: int,
        chambre_cible_id: int,
        chambre_origine_id: int,
    ) -> "BrouillonDelogement":
        existant = self._entries.get(sejour_id)
        origine = existant.chambre_origine_id if existant is not None else chambre_origine_id
        courante = existant.chambre_cible_id if existant is not None else origine
        if chambre_cible_id == courante:
            return self
        suivantes = dict(self._entries)
        if chambre_cible_id == origine:
            suivantes.pop(sejour_id, None)
        else:
            suivantes[sejour_id] = DeplacementEnAttente(
                chambre_origine_id=origine,
                chambre_cible_id=chambre_cible_id,
            )
        return BrouillonDelogement(_entries=MappingProxyType(suivantes))


def periodes_se_chevauchent(debut_a: date, fin_a: date, debut_b: date, fin_b: date) -> bool:
    # date_fin est le matin du départ : les périodes [debut, fin) se touchent sans se croiser.
    return debut_a < fin_b and debut_b < fin_a


def _requete_occupations(
    chambre_id: int,
    date_debut: date,
    date_fin: date,
    ignorer_sejour_ids: Iterable[int] = (),
):
    statement = (
        select(Sejour)
        .join(Reservation, Reservation.id == Sejour.reservation_id)
        .where(Sejour.chambre_id == chambre_id)
        .where(Reservation.statut != StatutReservation.annulee)
        .where(Sejour.date_debut < date_fin)
        .where(Sejour.date_fin > date_debut)
    )
    ids = tuple(ignorer_sejour_ids)
    if ids:
        statement = statement.where(Sejour.id.notin_(ids))
    return statement


def chambre_libre(
    session: Session,
    chambre_id: int,
    date_debut: date,
    date_fin: date,
    ignorer_sejour_id: int | None = None,
) -> bool:
    ignores = (ignorer_sejour_id,) if ignorer_sejour_id is not None else ()
    return session.exec(_requete_occupations(chambre_id, date_debut, date_fin, ignores)).first() is None


def _resoudre_delogements(
    session: Session,
    deplacements: Mapping[int, int],
) -> tuple[tuple[Sejour, Chambre, Chambre], ...]:
    if not deplacements:
        return ()

    lignes = session.exec(
        select(Sejour, Reservation.statut)
        .join(Reservation, Reservation.id == Sejour.reservation_id)
        .where(Sejour.id.in_(deplacements.keys()))
    ).all()
    if len(lignes) != len(deplacements):
        raise SejourInvalide("Séjour introuvable")
    for _sejour, statut in lignes:
        if StatutReservation(str(statut)) == StatutReservation.annulee:
            raise SejourInvalide("Un séjour annulé ne peut pas être délogé")

    chambre_ids = {sejour.chambre_id for sejour, _ in lignes} | set(deplacements.values())
    chambres_par_id = {
        chambre.id: chambre for chambre in session.exec(select(Chambre).where(Chambre.id.in_(chambre_ids)))
    }
    if any(cible_id not in chambres_par_id for cible_id in deplacements.values()):
        raise SejourInvalide("Chambre introuvable")

    effectifs = [
        (sejour, chambres_par_id[sejour.chambre_id], chambres_par_id[deplacements[sejour.id]])
        for sejour, _ in lignes
        if sejour.chambre_id != deplacements[sejour.id]
    ]
    if not effectifs:
        return ()

    ids_sejours_sortants = {sejour.id for sejour, _, _ in effectifs}
    par_cible: dict[int, list[tuple[Sejour, Chambre, Chambre]]] = {}
    for item in effectifs:
        par_cible.setdefault(item[2].id, []).append(item)

    for cible_id, groupe in par_cible.items():
        nom_cible = groupe[0][2].nom
        entrants = sorted((sejour for sejour, _, _ in groupe), key=lambda s: (s.date_debut, s.date_fin, s.id))
        for index, premier in enumerate(entrants):
            for suivant in entrants[index + 1 :]:
                if periodes_se_chevauchent(premier.date_debut, premier.date_fin, suivant.date_debut, suivant.date_fin):
                    raise ChambreOccupee(f"La chambre {nom_cible} est déjà occupée sur cette période")

        existants = session.exec(
            _requete_occupations(
                cible_id,
                min(s.date_debut for s in entrants),
                max(s.date_fin for s in entrants),
                ignorer_sejour_ids=ids_sejours_sortants,
            )
        ).all()
        for entrant in entrants:
            for existant in existants:
                if periodes_se_chevauchent(
                    entrant.date_debut, entrant.date_fin, existant.date_debut, existant.date_fin
                ):
                    raise ChambreOccupee(f"La chambre {nom_cible} est déjà occupée sur cette période")

    effectifs.sort(key=lambda item: (item[0].date_debut, item[0].id))
    return tuple(effectifs)


def _en_changement(sejour: Sejour, ancienne: Chambre, nouvelle: Chambre) -> ChangementChambre:
    return ChangementChambre(
        sejour_id=sejour.id,
        reservation_id=sejour.reservation_id,
        ancienne_chambre_nom=ancienne.nom,
        nouvelle_chambre_nom=nouvelle.nom,
        date_debut=sejour.date_debut,
        date_fin=sejour.date_fin,
    )


def verifier_delogements_en_session(
    session: Session,
    deplacements: Mapping[int, int],
) -> tuple[ChangementChambre, ...]:
    return tuple(_en_changement(*item) for item in _resoudre_delogements(session, deplacements))


def appliquer_delogements(
    session: Session,
    deplacements: Mapping[int, int],
) -> tuple[ChangementChambre, ...]:
    resolus = _resoudre_delogements(session, deplacements)
    for sejour, _ancienne, nouvelle in resolus:
        sejour.chambre_id = nouvelle.id
        session.add(sejour)
    return tuple(_en_changement(*item) for item in resolus)


def enregistrer_sejour(
    session: Session,
    *,
    reservation_id: int,
    chambre_id: int,
    date_debut: date,
    date_fin: date,
    nom_client: Any = INCHANGE,
    adultes: Any = INCHANGE,
    enfants: Any = INCHANGE,
    prix_nuit_centimes: Any = INCHANGE,
    type_chambre_id: Any = INCHANGE,
    ignorer_sejour_id: int | None = None,
) -> Sejour:
    if date_fin <= date_debut:
        raise SejourInvalide("Le départ doit être après l'arrivée")
    if any(valeur is not INCHANGE and valeur < 0 for valeur in (adultes, enfants, prix_nuit_centimes)):
        raise SejourInvalide("Les occupants et le prix ne peuvent pas être négatifs")
    if not chambre_libre(session, chambre_id, date_debut, date_fin, ignorer_sejour_id):
        raise ChambreOccupee("La chambre est déjà occupée sur cette période")

    if type_chambre_id is INCHANGE and ignorer_sejour_id is None:
        chambre = session.get(Chambre, chambre_id)
        if chambre is None:
            raise SejourInvalide("Chambre introuvable")
        type_chambre_id = chambre.type_chambre_id
    elif type_chambre_id is not INCHANGE and type_chambre_id is not None:
        if session.get(TypeChambre, type_chambre_id) is None:
            raise SejourInvalide("Type de chambre introuvable")

    facultatifs = {
        "nom_client": nom_client,
        "adultes": adultes,
        "enfants": enfants,
        "prix_nuit_centimes": prix_nuit_centimes,
        "type_chambre_id": type_chambre_id,
    }
    champs = {
        "reservation_id": reservation_id,
        "chambre_id": chambre_id,
        "date_debut": date_debut,
        "date_fin": date_fin,
        **{nom: valeur for nom, valeur in facultatifs.items() if valeur is not INCHANGE},
    }

    if ignorer_sejour_id is None:
        sejour = Sejour(**champs)
        session.add(sejour)
        return sejour

    sejour = session.get(Sejour, ignorer_sejour_id)
    if sejour is None:
        raise SejourInvalide("Séjour introuvable")
    for nom, valeur in champs.items():
        setattr(sejour, nom, valeur)
    session.add(sejour)
    return sejour
