from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from types import MappingProxyType
from typing import Any

from sqlmodel import Session, select

from ma_receptionniste.models import (
    STATUTS_INACTIFS,
    Chambre,
    Evenement,
    EvenementChambre,
    Reservation,
    Sejour,
    StatutReservation,
    TypeChambre,
)

INCHANGE = object()


class SejourInvalide(ValueError):
    """La saisie ou le délogement d'un séjour est invalide."""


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
    ancienne_chambre_id: int
    ancienne_chambre_nom: str
    nouvelle_chambre_nom: str
    date_debut: date
    date_fin: date
    ancienne_type_chambre_id: int | None = None
    nouvelle_type_chambre_id: int | None = None
    est_actif: bool = True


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


def chambre_libre(
    session: Session,
    chambre_id: int,
    date_debut: date,
    date_fin: date,
    *,
    reservation_exclue_id: int | None = None,
) -> bool:
    occupations = (
        select(Sejour.id)
        .join(Reservation, Reservation.id == Sejour.reservation_id)
        .where(Sejour.chambre_id == chambre_id)
        .where(Reservation.statut.notin_(STATUTS_INACTIFS))
        .where(Sejour.date_debut < date_fin)
        .where(Sejour.date_fin > date_debut)
    )
    if reservation_exclue_id is not None:
        occupations = occupations.where(Sejour.reservation_id != reservation_exclue_id)
    if session.exec(occupations.limit(1)).first() is not None:
        return False
    blocage = session.exec(
        select(Evenement.id)
        .outerjoin(
            EvenementChambre,
            (EvenementChambre.evenement_id == Evenement.id) & (EvenementChambre.chambre_id == chambre_id),
        )
        .where(Evenement.bloquer_reservations.is_(True))
        .where(Evenement.date_debut < date_fin)
        .where(Evenement.date_fin >= date_debut)
        .where(Evenement.toutes_chambres.is_(True) | EvenementChambre.chambre_id.is_not(None))
        .limit(1)
    ).first()
    return blocage is None


def _resoudre_delogements(
    session: Session,
    deplacements: Mapping[int, int],
) -> tuple[tuple[Sejour, Chambre, Chambre, bool], ...]:
    if not deplacements:
        return ()

    lignes = session.exec(
        select(Sejour, Reservation.statut)
        .join(Reservation, Reservation.id == Sejour.reservation_id)
        .where(Sejour.id.in_(deplacements.keys()))
    ).all()
    if len(lignes) != len(deplacements):
        raise SejourInvalide("Séjour introuvable")
    statut_par_sejour: dict[int, StatutReservation] = {}
    for sejour, statut in lignes:
        if sejour.facture_id is not None:
            raise SejourInvalide("Ce séjour est déjà facturé. Annulez la facture par un avoir avant de le déloger.")
        statut_par_sejour[sejour.id] = StatutReservation(str(statut))

    chambre_ids = {sejour.chambre_id for sejour, _ in lignes} | set(deplacements.values())
    chambres_par_id = {
        chambre.id: chambre for chambre in session.exec(select(Chambre).where(Chambre.id.in_(chambre_ids)))
    }
    if any(cible_id not in chambres_par_id for cible_id in deplacements.values()):
        raise SejourInvalide("Chambre introuvable")

    effectifs = [
        (
            sejour,
            chambres_par_id[sejour.chambre_id],
            chambres_par_id[deplacements[sejour.id]],
            statut_par_sejour[sejour.id] not in STATUTS_INACTIFS,
        )
        for sejour, _ in lignes
        if sejour.chambre_id != deplacements[sejour.id]
    ]
    effectifs.sort(key=lambda item: (item[0].date_debut, item[0].id))
    return tuple(effectifs)


def _en_changement(sejour: Sejour, ancienne: Chambre, nouvelle: Chambre, est_actif: bool) -> ChangementChambre:
    return ChangementChambre(
        sejour_id=sejour.id,
        reservation_id=sejour.reservation_id,
        ancienne_chambre_id=ancienne.id,
        ancienne_chambre_nom=ancienne.nom,
        nouvelle_chambre_nom=nouvelle.nom,
        date_debut=sejour.date_debut,
        date_fin=sejour.date_fin,
        ancienne_type_chambre_id=ancienne.type_chambre_id,
        nouvelle_type_chambre_id=nouvelle.type_chambre_id,
        est_actif=est_actif,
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
    for sejour, _ancienne, nouvelle, _est_actif in resolus:
        sejour.chambre_id = nouvelle.id
        session.add(sejour)
    return tuple(_en_changement(*item) for item in resolus)


def verifier_dates_sejour(date_debut: date, date_fin: date) -> None:
    if date_fin <= date_debut:
        raise SejourInvalide("Le départ doit être après l'arrivée")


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
    montant_total_centimes: Any = INCHANGE,
    type_chambre_id: Any = INCHANGE,
    sejour_id: int | None = None,
) -> Sejour:
    verifier_dates_sejour(date_debut, date_fin)
    if any(valeur is not INCHANGE and valeur < 0 for valeur in (adultes, enfants, prix_nuit_centimes)):
        raise SejourInvalide("Les occupants et le prix ne peuvent pas être négatifs")
    if montant_total_centimes is not INCHANGE and montant_total_centimes is not None and montant_total_centimes < 0:
        raise SejourInvalide("Le montant total ne peut pas être négatif")

    chambre = session.get(Chambre, chambre_id)
    if chambre is None:
        raise SejourInvalide("Chambre introuvable")
    if type_chambre_id is INCHANGE and sejour_id is None:
        type_chambre_id = chambre.type_chambre_id
    elif type_chambre_id is not INCHANGE and type_chambre_id is not None:
        if session.get(TypeChambre, type_chambre_id) is None:
            raise SejourInvalide("Type de chambre introuvable")

    facultatifs = {
        "nom_client": nom_client,
        "adultes": adultes,
        "enfants": enfants,
        "prix_nuit_centimes": prix_nuit_centimes,
        "montant_total_centimes": montant_total_centimes,
        "type_chambre_id": type_chambre_id,
    }
    champs = {
        "reservation_id": reservation_id,
        "chambre_id": chambre_id,
        "date_debut": date_debut,
        "date_fin": date_fin,
        **{nom: valeur for nom, valeur in facultatifs.items() if valeur is not INCHANGE},
    }

    if sejour_id is None:
        sejour = Sejour(**champs)
        session.add(sejour)
        return sejour

    sejour = session.get(Sejour, sejour_id)
    if sejour is None:
        raise SejourInvalide("Séjour introuvable")
    for nom, valeur in champs.items():
        setattr(sejour, nom, valeur)
    session.add(sejour)
    return sejour
