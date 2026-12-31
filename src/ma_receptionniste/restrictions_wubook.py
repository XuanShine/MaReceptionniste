"""Restrictions partagées avec WuBook : lecture du serveur, comparaison, envoi et téléchargement des différences.

Une lecture n'écrase jamais une valeur d'ici : elle adopte ce qui est nouveau sur WuBook et note l'état du serveur à
côté de chaque valeur. Les différences se lisent ensuite en base, sans appel réseau, et l'utilisateur décide du sens.
"""

from collections import Counter, defaultdict
from collections.abc import Collection, Iterator, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Session, select

from ma_receptionniste.db import get_session
from ma_receptionniste.models import (
    ChambreTarif,
    Hotel,
    LiaisonWubook,
    PlanRestriction,
    RestrictionJournaliere,
    Restrictions,
    TypePlanRestriction,
)
from ma_receptionniste.restrictions import (
    NOM_STANDARD,
    LigneRestriction,
    MatriceRestrictions,
    Origine,
    chambres_tarifs,
    decrire,
    etat_plan_restriction,
    origine_champ_plan_restriction,
    origine_ecart,
    periode_tarifs,
)
from ma_receptionniste.tarifs_wubook import MAX_JOURS_PAR_CHAMBRE, GroupeEcarts, PeriodeEcart
from ma_receptionniste.tenant import exiger_hotel_id
from ma_receptionniste.types_wubook import (
    DELAI_VERIFICATION,
    DifferencesPerimees,
    SynchronisationImpossible,
    client_wubook,
    enregistrer_chambres,
    message_envoi_interdit,
)
from ma_receptionniste.wired import PLAN_STANDARD, ChambreWired, ClientWired, PlanRestrictionWired

MAX_CELLULES_PAR_LECTURE = 6_000
MAX_CELLULES_PAR_APPEL = 15_000


class NatureEcartRestriction(StrEnum):
    creation = "creation"
    suppression = "suppression"
    disparition = "disparition"
    nom = "nom"
    regles = "regles"


@dataclass(frozen=True, slots=True)
class EcartPlanRestriction:
    plan_id: int
    nature: NatureEcartRestriction
    origine: Origine
    ici: str
    wubook: str


@dataclass(frozen=True, slots=True)
class EcartRestriction:
    plan_id: int
    chambre_id: int
    jour: date
    origine: Origine
    ici: Restrictions
    wubook: Restrictions | None


@dataclass(frozen=True, slots=True)
class ComparaisonRestrictions:
    plans: tuple[EcartPlanRestriction, ...]
    cellules: tuple[EcartRestriction, ...]
    noms_plans: dict[int, str]
    noms_chambres: dict[int, str]
    lue_le: datetime | None

    def __len__(self) -> int:
        return len(self.plans) + len(self.cellules)

    def groupes(self) -> list[GroupeEcarts]:
        groupes = [
            GroupeEcarts(
                cle=_cle(ecart),
                origine=ecart.origine,
                plan=self.noms_plans[ecart.plan_id],
                objet=_LIBELLES_NATURE[ecart.nature],
                nb=1,
                periodes=(PeriodeEcart("", ecart.wubook, ecart.ici),),
            )
            for ecart in self.plans
        ]
        par_cle: dict[str, list[EcartRestriction]] = defaultdict(list)
        for ecart in self.cellules:
            par_cle[_cle(ecart)].append(ecart)
        groupes += [
            GroupeEcarts(
                cle=cle,
                origine=ecarts[0].origine,
                plan=self.noms_plans[ecarts[0].plan_id],
                objet=self.noms_chambres[ecarts[0].chambre_id],
                nb=len(ecarts),
                periodes=_regrouper_jours(ecarts),
            )
            for cle, ecarts in par_cle.items()
        ]
        return groupes

    def restreindre(self, cles: Collection[str]) -> "ComparaisonRestrictions":
        return replace(
            self,
            plans=tuple(ecart for ecart in self.plans if _cle(ecart) in cles),
            cellules=tuple(ecart for ecart in self.cellules if _cle(ecart) in cles),
        )


@dataclass(frozen=True, slots=True)
class ResultatLectureRestrictions:
    nb_plans: int


@dataclass(frozen=True, slots=True)
class ResultatEnvoiRestrictions:
    nb_plans: int
    nb_cellules: int
    # Cases, noms ou règles envoyés que WuBook n'a pas gardés, constatés à la relecture.
    nb_non_retenus: int


_LIBELLES_NATURE = {
    NatureEcartRestriction.creation: "Nouveau plan",
    NatureEcartRestriction.suppression: "Plan supprimé ici",
    NatureEcartRestriction.disparition: "Plan supprimé sur le Channel Manager",
    NatureEcartRestriction.nom: "Nom du plan",
    NatureEcartRestriction.regles: "Règles du plan",
}

_NATURES_A_CREER = (NatureEcartRestriction.creation, NatureEcartRestriction.disparition)


def _cle(ecart: EcartPlanRestriction | EcartRestriction) -> str:
    objet = ecart.nature if isinstance(ecart, EcartPlanRestriction) else ecart.chambre_id
    return f"{ecart.origine}:{ecart.plan_id}:{objet}"


def _regrouper_jours(ecarts: list[EcartRestriction]) -> tuple[PeriodeEcart, ...]:
    periodes: list[list[EcartRestriction]] = []
    for ecart in sorted(ecarts, key=lambda ecart: ecart.jour):
        precedent = periodes[-1][-1] if periodes else None
        if (
            precedent is not None
            and (precedent.ici, precedent.wubook) == (ecart.ici, ecart.wubook)
            and ecart.jour - precedent.jour == timedelta(days=1)
        ):
            periodes[-1].append(ecart)
        else:
            periodes.append([ecart])
    return tuple(
        PeriodeEcart(
            f"{jours[0].jour:%d/%m/%Y}" + (f" au {jours[-1].jour:%d/%m/%Y}" if len(jours) > 1 else ""),
            "—" if jours[0].wubook is None else decrire(jours[0].wubook),
            decrire(jours[0].ici),
        )
        for jours in periodes
    )


# Comparaison


def _decrire_etat_plan(etat: dict) -> str:
    if etat["regles"] is None:
        return "Plan journalier et ses restrictions"
    return decrire(Restrictions.depuis_json(etat["regles"]))


def _comparer_plan(plan: PlanRestriction) -> Iterator[EcartPlanRestriction]:
    def ecart(nature: NatureEcartRestriction, origine: Origine, *, wubook: str, ici: str) -> EcartPlanRestriction:
        return EcartPlanRestriction(plan.id, nature, origine, ici=ici, wubook=wubook)

    if plan.wubook_id is None:
        yield ecart(
            NatureEcartRestriction.creation,
            Origine.ici,
            wubook="Absent",
            ici=_decrire_etat_plan(etat_plan_restriction(plan)),
        )
    elif plan.etat_wubook is None:
        yield ecart(
            NatureEcartRestriction.disparition,
            Origine.wubook,
            wubook="Supprimé",
            ici=_decrire_etat_plan(etat_plan_restriction(plan)),
        )
    elif plan.a_supprimer:
        yield ecart(
            NatureEcartRestriction.suppression,
            Origine.ici,
            wubook=_decrire_etat_plan(plan.etat_wubook),
            ici="Supprimé",
        )
    else:
        if origine := origine_champ_plan_restriction(plan, "nom"):
            yield ecart(NatureEcartRestriction.nom, origine, wubook=plan.etat_wubook["nom"], ici=plan.nom)
        if origine := origine_champ_plan_restriction(plan, "regles"):
            etat = etat_plan_restriction(plan)
            yield ecart(
                NatureEcartRestriction.regles,
                origine,
                wubook=_decrire_etat_plan(plan.etat_wubook),
                ici=_decrire_etat_plan(etat),
            )


def comparer_restrictions(session: Session | None = None) -> ComparaisonRestrictions:
    """Différences entre les restrictions d'ici et la dernière lecture de WuBook, sur les jours à venir."""
    if session is None:
        with get_session() as nouvelle:
            return comparer_restrictions(nouvelle)
    plans = session.exec(select(PlanRestriction).order_by(PlanRestriction.id)).all()
    noms_plans = {plan.id: plan.nom for plan in plans}
    noms_chambres = {chambre.id: chambre.nom for chambre in chambres_tarifs(session)}
    liaison, lue_le = session.exec(
        select(Hotel.wubook_liaison, Hotel.wubook_restrictions_lues_le).where(Hotel.id == exiger_hotel_id())
    ).one()
    if LiaisonWubook(liaison) == LiaisonWubook.aucune:
        return ComparaisonRestrictions(
            plans=(), cellules=(), noms_plans=noms_plans, noms_chambres=noms_chambres, lue_le=None
        )
    debut, fin = periode_tarifs(session)
    compares = [plan.id for plan in plans if plan.etat_wubook is not None and not plan.a_supprimer]
    lignes = session.execute(
        sa.select(
            RestrictionJournaliere.plan_id,
            RestrictionJournaliere.chambre_id,
            RestrictionJournaliere.jour,
            RestrictionJournaliere.valeurs,
            RestrictionJournaliere.valeurs_reference,
            RestrictionJournaliere.valeurs_wubook,
        )
        .join(ChambreTarif, ChambreTarif.id == RestrictionJournaliere.chambre_id)
        .where(
            RestrictionJournaliere.plan_id.in_(compares),
            RestrictionJournaliere.jour >= debut,
            RestrictionJournaliere.jour <= fin,
            RestrictionJournaliere.valeurs.is_distinct_from(
                sa.func.coalesce(RestrictionJournaliere.valeurs_wubook, sa.text("'{}'::jsonb"))
            ),
        )
        .order_by(RestrictionJournaliere.plan_id, ChambreTarif.position, RestrictionJournaliere.jour)
    )
    cellules: list[EcartRestriction] = []
    for plan_id, chambre_id, jour, ici_brut, reference_brut, wubook_brut in lignes:
        ici = Restrictions.depuis_json(ici_brut)
        reference = None if reference_brut is None else Restrictions.depuis_json(reference_brut)
        wubook = None if wubook_brut is None else Restrictions.depuis_json(wubook_brut)
        origine = origine_ecart(ici, reference, Restrictions() if wubook is None else wubook)
        cellules.append(EcartRestriction(plan_id, chambre_id, jour, origine, ici, wubook))
    return ComparaisonRestrictions(
        plans=tuple(ecart for plan in plans for ecart in _comparer_plan(plan)),
        cellules=tuple(cellules),
        noms_plans=noms_plans,
        noms_chambres=noms_chambres,
        lue_le=lue_le,
    )


# Lecture de WuBook


@dataclass(frozen=True, slots=True)
class _LectureRestrictions:
    debut: date
    fin: date
    chambres: list[ChambreWired]
    plans: list[PlanRestrictionWired]
    valeurs: dict[int, dict[int, list[Restrictions]]]


def _lire_valeurs(
    client: ClientWired,
    plan_wubook_id: int,
    debut: date,
    fin: date,
    chambres_wubook: Sequence[int],
) -> dict[int, list[Restrictions]]:
    valeurs: dict[int, list[Restrictions]] = defaultdict(list)
    pas = max(MAX_CELLULES_PAR_LECTURE // max(len(chambres_wubook), 1), 1)
    while debut <= fin:
        dernier = min(debut + timedelta(days=pas - 1), fin)
        if plan_wubook_id == PLAN_STANDARD:
            tranche = client.fetch_rooms_values(debut, dernier, chambres_wubook)
        else:
            tranche = client.rplan_get_rplan_values(plan_wubook_id, debut, dernier)
        for chambre, jours in tranche.items():
            valeurs[chambre] += jours
        debut = dernier + timedelta(days=1)
    return valeurs


def _lire(client: ClientWired) -> _LectureRestrictions:
    with get_session() as session:
        debut, fin = periode_tarifs(session)
    chambres = client.fetch_rooms()
    if not chambres:
        raise SynchronisationImpossible("Le Channel Manager n'a renvoyé aucune chambre. Rien n'a été modifié.")
    plans = client.rplan_rplans()
    if all(plan.id != PLAN_STANDARD for plan in plans):
        plans.insert(0, PlanRestrictionWired(PLAN_STANDARD, NOM_STANDARD, TypePlanRestriction.journalier))
    ids_chambres = [chambre.id for chambre in chambres]
    valeurs = {
        plan.id: _lire_valeurs(client, plan.id, debut, fin, ids_chambres)
        for plan in plans
        if plan.type_plan == TypePlanRestriction.journalier
    }
    return _LectureRestrictions(debut, fin, chambres, plans, valeurs)


def _enregistrer_plans(session: Session, lus: list[PlanRestrictionWired]) -> dict[int, PlanRestriction]:
    locaux = session.exec(select(PlanRestriction).order_by(PlanRestriction.id).with_for_update()).all()
    connus = {plan.wubook_id: plan for plan in locaux if plan.wubook_id is not None}
    # Un envoi interrompu a pu créer le plan sur WuBook sans que son identifiant nous parvienne.
    a_creer = {
        (plan.nom.casefold(), TypePlanRestriction(plan.type_plan)): plan for plan in locaux if plan.wubook_id is None
    }
    plans: dict[int, PlanRestriction] = {}
    for lu in lus:
        nom = NOM_STANDARD if lu.id == PLAN_STANDARD else lu.nom
        regles = None if lu.type_plan == TypePlanRestriction.journalier else (lu.regles or Restrictions()).vers_json()
        plan = connus.pop(lu.id, None)
        if plan is None:
            plan = a_creer.pop((nom.casefold(), lu.type_plan), None)
        if plan is None:
            plan = PlanRestriction(nom=nom, type_plan=lu.type_plan, regles=regles)
            session.add(plan)
        plan.wubook_id = lu.id
        plan.type_plan = lu.type_plan
        if (plan.regles is None) != (regles is None):
            plan.regles = regles
        plan.etat_wubook = {"nom": nom, "regles": regles}
        ici = etat_plan_restriction(plan)
        reference = plan.etat_reference or {}
        plan.etat_reference = {
            champ: valeur if valeur == ici[champ] else reference.get(champ)
            for champ, valeur in plan.etat_wubook.items()
        }
        plans[lu.id] = plan
    session.flush()
    for disparu in connus.values():
        if disparu.wubook_id == PLAN_STANDARD:
            continue
        disparu.etat_wubook = None
        if disparu.a_supprimer:
            session.delete(disparu)
    session.flush()
    return plans


def _enregistrer_restrictions(
    session: Session,
    plan_id: int,
    debut: date,
    fin: date,
    valeurs: dict[int, list[Restrictions]],
    chambres: Collection[ChambreTarif],
) -> None:
    matrice = MatriceRestrictions(session, plan_id, debut, fin)
    for chambre in chambres:
        for jour, wubook in zip(matrice.jours, valeurs.get(chambre.wubook_id, ()), strict=False):
            ligne = matrice.lignes.get((chambre.id, jour))
            if ligne is None:
                matrice.lignes[chambre.id, jour] = LigneRestriction(wubook, wubook, wubook)
            else:
                ligne.wubook = wubook
    matrice.enregistrer()


def _enregistrer(lecture: _LectureRestrictions) -> None:
    with get_session() as session:
        chambres = enregistrer_chambres(session, lecture.chambres)
        plans = _enregistrer_plans(session, lecture.plans)
        for plan_wubook_id, valeurs in lecture.valeurs.items():
            plan_id = plans[plan_wubook_id].id
            _enregistrer_restrictions(session, plan_id, lecture.debut, lecture.fin, valeurs, chambres.values())
        session.execute(
            sa.update(Hotel).where(Hotel.id == exiger_hotel_id()).values(wubook_restrictions_lues_le=datetime.now(UTC))
        )
        session.commit()


def verification_restrictions_necessaire() -> bool:
    """Vrai si les restrictions ont déjà été téléchargées, mais que la dernière lecture de WuBook est ancienne."""
    with get_session() as session:
        liaison, lue_le = session.exec(
            select(Hotel.wubook_liaison, Hotel.wubook_restrictions_lues_le).where(Hotel.id == exiger_hotel_id())
        ).one()
    if LiaisonWubook(liaison) == LiaisonWubook.aucune:
        return False
    return lue_le is not None and datetime.now(UTC) - lue_le > DELAI_VERIFICATION


def lire_restrictions() -> ResultatLectureRestrictions:
    """Lit les chambres, les plans de restrictions et leurs valeurs. Garde les modifications d'ici."""
    with client_wubook() as client:
        lecture = _lire(client)
        _enregistrer(lecture)
    return ResultatLectureRestrictions(nb_plans=len(lecture.plans))


# Application des différences choisies


def _exiger_a_jour(session: Session, choix: ComparaisonRestrictions) -> None:
    actuelle = comparer_restrictions(session)
    if not (set(choix.plans) <= set(actuelle.plans) and set(choix.cellules) <= set(actuelle.cellules)):
        raise DifferencesPerimees(
            "Des restrictions ont changé entre-temps. Rien n'a été fait : relisez les différences."
        )


def _cellules_par_plan(choix: ComparaisonRestrictions) -> dict[int, list[EcartRestriction]]:
    par_plan: dict[int, list[EcartRestriction]] = defaultdict(list)
    for ecart in choix.cellules:
        par_plan[ecart.plan_id].append(ecart)
    return par_plan


def telecharger_restrictions(choix: ComparaisonRestrictions) -> None:
    """Remplace les valeurs d'ici par celles de WuBook pour les différences choisies, telles qu'elles sont affichées."""
    with get_session() as session:
        plans = {
            plan.id: plan
            for plan in session.exec(select(PlanRestriction).order_by(PlanRestriction.id).with_for_update())
        }
        _exiger_a_jour(session, choix)
        debut, fin = periode_tarifs(session)
        for plan_id, ecarts in _cellules_par_plan(choix).items():
            matrice = MatriceRestrictions(session, plan_id, debut, fin)
            for ecart in ecarts:
                ligne = matrice.lignes[ecart.chambre_id, ecart.jour]
                ligne.valeurs = Restrictions() if ecart.wubook is None else ecart.wubook
            matrice.enregistrer()
        for ecart in choix.plans:
            plan = plans[ecart.plan_id]
            match ecart.nature:
                case NatureEcartRestriction.creation | NatureEcartRestriction.disparition:
                    session.execute(sa.delete(PlanRestriction).where(PlanRestriction.id == plan.id))
                    continue
                case NatureEcartRestriction.suppression:
                    plan.a_supprimer = False
                    continue
                case NatureEcartRestriction.nom:
                    plan.nom = plan.etat_wubook["nom"]
                case NatureEcartRestriction.regles:
                    brut = plan.etat_wubook["regles"]
                    plan.regles = None if brut is None else dict(brut)
            plan.etat_reference = {**(plan.etat_reference or {}), ecart.nature: plan.etat_wubook[ecart.nature]}
        session.commit()


def envoyer_restrictions(choix: ComparaisonRestrictions) -> ResultatEnvoiRestrictions:
    """Écrit sur WuBook les différences choisies, puis relit les valeurs envoyées pour vérifier.

    WuBook est relu juste avant : s'il ne correspond plus à ce que l'utilisateur a vu, rien n'est envoyé. Chaque appel
    réussi est enregistré aussitôt, donc un envoi interrompu laisse seulement les différences qui restent.
    """
    if (interdit := message_envoi_interdit()) is not None:
        raise SynchronisationImpossible(interdit)
    with client_wubook() as client:
        _enregistrer(_lire(client))
        with get_session() as session:
            _exiger_a_jour(session, choix)
            a_envoyer = _cellules_a_envoyer(session, choix)
        envoyes_plans: dict[tuple[int, str], Any] = {}
        for ecart in choix.plans:
            if ecart.nature in (NatureEcartRestriction.nom, NatureEcartRestriction.regles):
                valeur = _envoyer_modification_plan(client, ecart)
                envoyes_plans[ecart.plan_id, str(ecart.nature)] = valeur
        envoyes_plans.update(_creer_plans(client, choix))
        nb_cellules = sum(_envoyer_cellules(client, plan_id, cellules) for plan_id, cellules in a_envoyer.items())
        _supprimer_plans(client, choix)
        nb_non_retenus = _verifier_envoi(client, a_envoyer, envoyes_plans)
    return ResultatEnvoiRestrictions(nb_plans=len(choix.plans), nb_cellules=nb_cellules, nb_non_retenus=nb_non_retenus)


def _cellules_a_envoyer(session: Session, choix: ComparaisonRestrictions) -> dict[int, set[tuple[int, date]]]:
    """Cases à écrire dans chaque plan : les cases choisies, et les cases non vides des journaliers créés."""
    a_envoyer = {
        plan_id: {(ecart.chambre_id, ecart.jour) for ecart in ecarts}
        for plan_id, ecarts in _cellules_par_plan(choix).items()
    }
    periode = periode_tarifs(session)
    for ecart in choix.plans:
        if ecart.nature in _NATURES_A_CREER:
            plan = session.get_one(PlanRestriction, ecart.plan_id)
            if TypePlanRestriction(plan.type_plan) == TypePlanRestriction.journalier:
                lignes = MatriceRestrictions(session, ecart.plan_id, *periode).lignes
                cellules = {cle for cle, ligne in lignes.items() if ligne.valeurs}
                if cellules:
                    a_envoyer[ecart.plan_id] = cellules

    jours_par_chambre = Counter(chambre_id for cellules in a_envoyer.values() for chambre_id, _ in cellules)
    if max(jours_par_chambre.values(), default=0) > MAX_JOURS_PAR_CHAMBRE:
        raise SynchronisationImpossible(
            "Trop de restrictions pour un seul envoi : cochez moins de plans à la fois, "
            "à quelques minutes d'intervalle."
        )
    return a_envoyer


def _envoyer_modification_plan(client: ClientWired, ecart: EcartPlanRestriction) -> Any:
    with get_session() as session:
        plan = session.get_one(PlanRestriction, ecart.plan_id)
        if ecart.nature == NatureEcartRestriction.nom:
            client.rplan_rename_rplan(plan.wubook_id, plan.nom)
        else:
            client.rplan_update_rplan_rules(plan.wubook_id, Restrictions.depuis_json(plan.regles))
        valeur = etat_plan_restriction(plan)[ecart.nature]
        envoye = {str(ecart.nature): valeur}
        plan.etat_wubook = {**plan.etat_wubook, **envoye}
        plan.etat_reference = {**(plan.etat_reference or {}), **envoye}
        session.commit()
        return valeur


def _creer_plans(client: ClientWired, choix: ComparaisonRestrictions) -> dict[tuple[int, str], Any]:
    ids = [ecart.plan_id for ecart in choix.plans if ecart.nature in _NATURES_A_CREER]
    if not ids:
        return {}
    envoyes: dict[tuple[int, str], Any] = {}
    with get_session() as session:
        plans = session.exec(
            select(PlanRestriction).where(PlanRestriction.id.in_(ids)).order_by(PlanRestriction.id)
        ).all()
        for plan in plans:
            est_fixe = TypePlanRestriction(plan.type_plan) == TypePlanRestriction.fixe
            plan.wubook_id = client.rplan_add_rplan(plan.nom, fixe=est_fixe)
            etat_initial = {"nom": plan.nom, "regles": {} if est_fixe else None}
            plan.etat_wubook = dict(etat_initial)
            plan.etat_reference = dict(etat_initial)
            session.execute(
                sa.update(RestrictionJournaliere)
                .where(RestrictionJournaliere.plan_id == plan.id)
                .values(valeurs_wubook=None, valeurs_reference=None)
            )
            session.commit()
            envoyes[plan.id, "nom"] = plan.nom
            if est_fixe:
                regles = Restrictions.depuis_json(plan.regles)
                envoyes[plan.id, "regles"] = {}
                if regles:
                    client.rplan_update_rplan_rules(plan.wubook_id, regles)
                    regles_json = regles.vers_json()
                    plan.etat_wubook = {**plan.etat_wubook, "regles": regles_json}
                    plan.etat_reference = {**(plan.etat_reference or {}), "regles": regles_json}
                    session.commit()
                    envoyes[plan.id, "regles"] = regles_json
    return envoyes


def _envoyer_cellules(client: ClientWired, plan_id: int, cellules: set[tuple[int, date]]) -> int:
    """Écrit les cases choisies d'un plan, découpées en tranches d'au plus `MAX_CELLULES_PAR_APPEL` cases."""
    if not cellules:
        return 0
    debut_total = min(jour for _, jour in cellules)
    fin_total = max(jour for _, jour in cellules)
    with get_session() as session:
        plan_wubook_id = session.get_one(PlanRestriction, plan_id).wubook_id
        wubook_ids = {chambre.id: chambre.wubook_id for chambre in chambres_tarifs(session)}
        lignes = MatriceRestrictions(session, plan_id, debut_total, fin_total).lignes

    chambres_envoi = sorted({chambre_id for chambre_id, _ in cellules})
    pas = max(MAX_CELLULES_PAR_APPEL // len(chambres_envoi), 1)
    curseur = debut_total
    while curseur <= fin_total:
        limite = min(curseur + timedelta(days=pas - 1), fin_total)
        cellules_tranche = {cle for cle in cellules if curseur <= cle[1] <= limite}
        curseur = limite + timedelta(days=1)
        if not cellules_tranche:
            continue
        premier = min(jour for _, jour in cellules_tranche)
        dernier = max(jour for _, jour in cellules_tranche)
        jours = [premier + timedelta(days=ecart) for ecart in range((dernier - premier).days + 1)]
        chambres_tranche = sorted({chambre_id for chambre_id, _ in cellules_tranche})
        envoi: dict[int, list[Restrictions | None]] = {}
        envoyees: dict[tuple[int, date], Restrictions] = {}
        for chambre_id in chambres_tranche:
            suite: list[Restrictions | None] = []
            for jour in jours:
                if (chambre_id, jour) in cellules_tranche:
                    valeur = lignes[chambre_id, jour].valeurs if (chambre_id, jour) in lignes else Restrictions()
                    suite.append(valeur)
                    envoyees[chambre_id, jour] = valeur
                else:
                    suite.append(None)
            envoi[wubook_ids[chambre_id]] = suite
        client.rplan_update_rplan_values(plan_wubook_id, premier, envoi)
        _noter_envoi(plan_id, envoyees)
    return len(cellules)


def _noter_envoi(plan_id: int, valeurs: dict[tuple[int, date], Restrictions]) -> None:
    """Note ce que WuBook vient d'accepter. `valeurs` (peut-être modifiée pendant l'appel) n'est pas touchée."""
    table = RestrictionJournaliere.__table__
    requete = (
        sa.update(table)
        .where(
            table.c.plan_id == plan_id,
            table.c.chambre_id == sa.bindparam("chambre"),
            table.c.jour == sa.bindparam("date"),
        )
        .values(
            valeurs_wubook=sa.bindparam("envoye", type_=JSONB),
            valeurs_reference=sa.bindparam("envoye", type_=JSONB),
        )
    )
    with get_session() as session:
        session.execute(
            requete,
            [
                {"chambre": chambre_id, "date": jour, "envoye": valeur.vers_json()}
                for (chambre_id, jour), valeur in valeurs.items()
            ],
        )
        session.commit()


def _supprimer_plans(client: ClientWired, choix: ComparaisonRestrictions) -> None:
    ids = [ecart.plan_id for ecart in choix.plans if ecart.nature == NatureEcartRestriction.suppression]
    if not ids:
        return
    with get_session() as session:
        plans = session.exec(
            select(PlanRestriction).where(PlanRestriction.id.in_(ids)).order_by(PlanRestriction.id)
        ).all()
        for plan in plans:
            client.rplan_del_rplan(plan.wubook_id)
            session.delete(plan)
            session.commit()


def _verifier_envoi(
    client: ClientWired,
    envoyes_cellules: dict[int, set[tuple[int, date]]],
    envoyes_plans: dict[tuple[int, str], Any],
) -> int:
    """Relit les cases et plans envoyés et compte ce que WuBook n'a pas gardé."""
    nb_non_retenus = 0
    for plan_id, cellules in envoyes_cellules.items():
        if not cellules:
            continue
        min_jour = min(jour for _, jour in cellules)
        max_jour = max(jour for _, jour in cellules)
        with get_session() as session:
            chambres = chambres_tarifs(session)
            plan_wubook_id = session.get_one(PlanRestriction, plan_id).wubook_id
        valeurs = _lire_valeurs(client, plan_wubook_id, min_jour, max_jour, [chambre.wubook_id for chambre in chambres])
        with get_session() as session:
            session.exec(select(PlanRestriction).where(PlanRestriction.id == plan_id).with_for_update()).one()
            avant = MatriceRestrictions(session, plan_id, min_jour, max_jour).lignes
            envoye = {cle: avant[cle].wubook for cle in cellules if cle in avant}
            _enregistrer_restrictions(session, plan_id, min_jour, max_jour, valeurs, chambres)
            apres = MatriceRestrictions(session, plan_id, min_jour, max_jour).lignes
            nb_non_retenus += sum(apres[cle].wubook != valeur for cle, valeur in envoye.items())
            session.commit()

    if envoyes_plans:
        lus = client.rplan_rplans()
        with get_session() as session:
            _enregistrer_plans(session, lus)
            for (plan_id, champ), attendu in envoyes_plans.items():
                plan = session.get(PlanRestriction, plan_id)
                if plan is None or plan.etat_wubook is None or plan.etat_wubook.get(champ) != attendu:
                    nb_non_retenus += 1
            session.commit()
    return nb_non_retenus
