"""Restrictions de vente par jour et plans de restrictions, gérés ici puis comparés à WuBook.

Un plan journalier porte des restrictions par chambre et par jour (dont le plan standard, identifiant 0). Un plan fixe
applique les mêmes règles tous les jours.

Les échanges avec le serveur sont dans `restrictions_wubook`.
"""

from collections.abc import Collection, Mapping
from dataclasses import dataclass, field, replace
from datetime import date, timedelta

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlmodel import Session, select

from ma_receptionniste.db import get_session
from ma_receptionniste.models import (
    PlanRestriction,
    RestrictionJournaliere,
    Restrictions,
    TypePlanRestriction,
)
from ma_receptionniste.tarifs import (
    LONGUEUR_NOM_PLAN,
    Origine,
    StatutPlan,
    chambres_tarifs,
    origine_ecart,
    periode_tarifs,
)
from ma_receptionniste.wired import PLAN_STANDARD

NOM_STANDARD = "Restrictions standard"
NUITS_MAXI = 365

_CHAMPS_NUITS = frozenset({"sejour_mini", "sejour_mini_arrivee", "sejour_maxi", "sejour_maxi_arrivee"})
_CHAMPS_BOOLEENS = frozenset({"ferme", "ferme_arrivee", "ferme_depart"})
_TOUS_LES_CHAMPS = _CHAMPS_NUITS | _CHAMPS_BOOLEENS


class RestrictionInvalide(ValueError):
    """La saisie ou l'action demandée sur une restriction ou un plan de restrictions est refusée."""


# Libellés


def _nuits(nombre: int) -> str:
    return f"{nombre} nuit" if nombre == 1 else f"{nombre} nuits"


def resumer(r: Restrictions) -> str:
    """Texte court d'une case du calendrier, vide si aucune restriction n'est posée."""
    morceaux: list[str] = []
    if r.ferme:
        morceaux.append("Fermé")
    if r.sejour_mini:
        morceaux.append(f"min {r.sejour_mini}")
    if r.sejour_mini_arrivee:
        morceaux.append(f"min {r.sejour_mini_arrivee} arr.")
    if r.sejour_maxi:
        morceaux.append(f"max {r.sejour_maxi}")
    if r.sejour_maxi_arrivee:
        morceaux.append(f"max {r.sejour_maxi_arrivee} arr.")
    if r.ferme_arrivee:
        morceaux.append("pas d'arrivée")
    if r.ferme_depart:
        morceaux.append("pas de départ")
    return " · ".join(morceaux)


def decrire(r: Restrictions) -> str:
    """Texte complet d'un jeu de restrictions, lisible dans un écran de comparaison."""
    morceaux: list[str] = []
    if r.ferme:
        morceaux.append("Fermé à la vente")
    if r.sejour_mini:
        morceaux.append(f"Séjour minimum : {_nuits(r.sejour_mini)}")
    if r.sejour_mini_arrivee:
        morceaux.append(f"Séjour minimum à l'arrivée : {_nuits(r.sejour_mini_arrivee)}")
    if r.sejour_maxi:
        morceaux.append(f"Séjour maximum : {_nuits(r.sejour_maxi)}")
    if r.sejour_maxi_arrivee:
        morceaux.append(f"Séjour maximum à l'arrivée : {_nuits(r.sejour_maxi_arrivee)}")
    if r.ferme_arrivee:
        morceaux.append("Arrivée interdite")
    if r.ferme_depart:
        morceaux.append("Départ interdit")
    return ", ".join(morceaux) if morceaux else "Aucune restriction"


# Validation et accès aux données


def _exiger_nuits(valeur: object) -> int:
    if isinstance(valeur, bool) or not isinstance(valeur, int) or not 0 <= valeur <= NUITS_MAXI:
        raise RestrictionInvalide(f"Un nombre de nuits doit être compris entre 0 et {NUITS_MAXI}")
    return valeur


def _valider_regles_plan_fixe(regles: Restrictions, *, maxi_arrivee_existant: int = 0) -> None:
    for champ in _CHAMPS_NUITS:
        _exiger_nuits(getattr(regles, champ))
    if regles.sejour_maxi_arrivee and regles.sejour_maxi_arrivee != maxi_arrivee_existant:
        raise RestrictionInvalide("Le Channel Manager ne garde pas le séjour maximum à l'arrivée dans un plan fixe")
    if (0 < regles.sejour_maxi < regles.sejour_mini) or (0 < regles.sejour_maxi_arrivee < regles.sejour_mini_arrivee):
        raise RestrictionInvalide("Séjour maximum plus court que le séjour minimum")


def exiger_plan_restriction(session: Session, plan_id: int, *, verrouiller: bool = True) -> PlanRestriction:
    """Le verrou fait passer les écritures d'un même plan l'une après l'autre."""
    requete = select(PlanRestriction).where(PlanRestriction.id == plan_id)
    plan = session.exec(requete.with_for_update() if verrouiller else requete).first()
    if plan is None:
        raise RestrictionInvalide("Ce plan de restrictions n'existe plus")
    return plan


@dataclass(slots=True)
class LigneRestriction:
    valeurs: Restrictions = field(default_factory=Restrictions)
    reference: Restrictions | None = None
    wubook: Restrictions | None = None


class MatriceRestrictions:
    """Restrictions d'un plan journalier sur une période : modifiées en mémoire, puis écrites en une fois."""

    def __init__(self, session: Session, plan_id: int, debut: date, fin: date) -> None:
        self._session = session
        self.plan_id = plan_id
        self.jours = [debut + timedelta(days=ecart) for ecart in range((fin - debut).days + 1)]
        table = RestrictionJournaliere
        if debut <= fin:
            self.lignes: dict[tuple[int, date], LigneRestriction] = {
                (chambre_id, jour): LigneRestriction(
                    Restrictions.depuis_json(valeurs),
                    None if reference is None else Restrictions.depuis_json(reference),
                    None if wubook is None else Restrictions.depuis_json(wubook),
                )
                for chambre_id, jour, valeurs, reference, wubook in session.execute(
                    sa.select(
                        table.chambre_id,
                        table.jour,
                        table.valeurs,
                        table.valeurs_reference,
                        table.valeurs_wubook,
                    ).where(table.plan_id == plan_id, table.jour >= debut, table.jour <= fin)
                )
            }
        else:
            self.lignes = {}
        self._initiales = {cle: replace(ligne) for cle, ligne in self.lignes.items()}

    def enregistrer(self) -> int:
        """Écrit les lignes modifiées et renvoie le nombre de cases dont `valeurs` a changé."""
        nb_modifies = 0
        lignes_a_ecrire = []
        for (chambre_id, jour), ligne in self.lignes.items():
            if ligne.valeurs == ligne.wubook:
                ligne.reference = ligne.wubook
            initiale = self._initiales.get((chambre_id, jour))
            if ligne == initiale:
                continue
            precedentes = initiale.valeurs if initiale is not None else Restrictions()
            if ligne.valeurs != precedentes:
                nb_modifies += 1
            lignes_a_ecrire.append(
                {
                    "plan_id": self.plan_id,
                    "chambre_id": chambre_id,
                    "jour": jour,
                    "valeurs": ligne.valeurs.vers_json(),
                    "valeurs_reference": None if ligne.reference is None else ligne.reference.vers_json(),
                    "valeurs_wubook": None if ligne.wubook is None else ligne.wubook.vers_json(),
                }
            )
        if lignes_a_ecrire:
            ajout = insert(RestrictionJournaliere.__table__)
            cles = ("plan_id", "chambre_id", "jour")
            remplacement = {colonne: ajout.excluded[colonne] for colonne in lignes_a_ecrire[0] if colonne not in cles}
            self._session.execute(ajout.on_conflict_do_update(index_elements=cles, set_=remplacement), lignes_a_ecrire)
        return nb_modifies


# Modification des restrictions journalières


def modifier_restrictions(
    plan_id: int,
    chambres: Collection[int],
    debut: date,
    fin: date,
    changements: Mapping[str, int | bool],
    *,
    jours_semaine: Collection[int] = range(7),
) -> int:
    """Applique les champs donnés à des chambres et à des jours (fin incluse), renvoie le nombre de cases changées."""
    if not changements:
        raise RestrictionInvalide("Choisissez au moins une restriction à modifier")
    propres: dict[str, int | bool] = {}
    for champ, valeur in changements.items():
        if champ not in _TOUS_LES_CHAMPS:
            raise RestrictionInvalide(f"Restriction inconnue : {champ}")
        if champ in _CHAMPS_NUITS:
            propres[champ] = _exiger_nuits(valeur)
        else:
            if not isinstance(valeur, bool):
                raise RestrictionInvalide(f"Valeur invalide pour {champ}")
            propres[champ] = valeur

    verifier_sejour = "sejour_mini" in propres or "sejour_maxi" in propres
    verifier_arrivee = "sejour_mini_arrivee" in propres or "sejour_maxi_arrivee" in propres

    with get_session() as session:
        plan = exiger_plan_restriction(session, plan_id)
        if TypePlanRestriction(plan.type_plan) != TypePlanRestriction.journalier:
            raise RestrictionInvalide("Les règles de ce plan sont les mêmes tous les jours")
        if plan.a_supprimer:
            raise RestrictionInvalide("Ce plan de restrictions est marqué à supprimer")
        premier, dernier = periode_tarifs(session)
        if debut < premier or fin > dernier:
            raise RestrictionInvalide(f"Les restrictions se modifient du {premier:%d/%m/%Y} au {dernier:%d/%m/%Y}")
        if fin < debut:
            raise RestrictionInvalide("La date de fin doit suivre la date de début")
        connues = {chambre.id: chambre for chambre in chambres_tarifs(session)}
        for chambre_id in chambres:
            if chambre_id not in connues:
                raise RestrictionInvalide("Cette chambre n'existe plus sur le Channel Manager")

        matrice = MatriceRestrictions(session, plan_id, debut, fin)
        for chambre_id in chambres:
            nom_chambre = connues[chambre_id].nom
            for jour in matrice.jours:
                if jour.weekday() not in jours_semaine:
                    continue
                ligne = matrice.lignes.get((chambre_id, jour))
                base = ligne.valeurs if ligne is not None else Restrictions()
                nouvelle = replace(base, **propres)  # type: ignore[arg-type]
                if (verifier_sejour and 0 < nouvelle.sejour_maxi < nouvelle.sejour_mini) or (
                    verifier_arrivee and 0 < nouvelle.sejour_maxi_arrivee < nouvelle.sejour_mini_arrivee
                ):
                    raise RestrictionInvalide(
                        f"Séjour maximum plus court que le séjour minimum : {nom_chambre}, le {jour:%d/%m/%Y}"
                    )
                if ligne is None:
                    if nouvelle != base:
                        matrice.lignes[chambre_id, jour] = LigneRestriction(nouvelle)
                else:
                    ligne.valeurs = nouvelle

        nb_modifies = matrice.enregistrer()
        session.commit()
        return nb_modifies


# Plans de restrictions


def _exiger_nom_plan(session: Session, nom: str | None, *, sauf: int | None = None) -> str:
    propre = " ".join((nom or "").split())
    if not propre:
        raise RestrictionInvalide("Donnez un nom au plan de restrictions")
    if len(propre) > LONGUEUR_NOM_PLAN:
        raise RestrictionInvalide(f"Le nom ne peut pas dépasser {LONGUEUR_NOM_PLAN} caractères")
    autres = session.exec(
        select(PlanRestriction.nom).where(PlanRestriction.id != (sauf or 0), PlanRestriction.a_supprimer == sa.false())
    )
    if propre.casefold() in {autre.casefold() for autre in autres}:
        raise RestrictionInvalide(f"Un plan s'appelle déjà « {propre} »")
    return propre


def creer_plan_restriction(
    nom: str,
    type_plan: TypePlanRestriction,
    *,
    regles: Restrictions | None = None,
) -> int:
    """Crée ici un plan de restrictions, journalier ou fixe. WuBook ne le connaît qu'après l'envoi."""
    type_plan = TypePlanRestriction(type_plan)
    if type_plan == TypePlanRestriction.journalier:
        if regles is not None:
            raise RestrictionInvalide("Seul un plan fixe a des règles")
        regles_json = None
    else:
        regles_propres = regles if regles is not None else Restrictions()
        _valider_regles_plan_fixe(regles_propres)
        regles_json = regles_propres.vers_json()

    with get_session() as session:
        plan = PlanRestriction(
            nom=_exiger_nom_plan(session, nom),
            type_plan=type_plan,
            regles=regles_json,
        )
        session.add(plan)
        session.commit()
        return plan.id


def modifier_plan_restriction(
    plan_id: int,
    *,
    nom: str | None = None,
    regles: Restrictions | None = None,
) -> None:
    with get_session() as session:
        plan = exiger_plan_restriction(session, plan_id)
        if nom is not None and nom != plan.nom:
            if plan.wubook_id == PLAN_STANDARD:
                raise RestrictionInvalide("Les restrictions standard ne se renomment pas")
            plan.nom = _exiger_nom_plan(session, nom, sauf=plan.id)
        if regles is not None:
            if TypePlanRestriction(plan.type_plan) != TypePlanRestriction.fixe:
                raise RestrictionInvalide("Seul un plan fixe a des règles")
            existantes = Restrictions.depuis_json(plan.regles)
            _valider_regles_plan_fixe(regles, maxi_arrivee_existant=existantes.sejour_maxi_arrivee)
            plan.regles = regles.vers_json()
        session.commit()


def supprimer_plan_restriction(plan_id: int) -> bool:
    """Supprime le plan ici. S'il existe sur WuBook, il attend l'envoi : la fonction renvoie alors False."""
    with get_session() as session:
        plan = exiger_plan_restriction(session, plan_id)
        if plan.wubook_id == PLAN_STANDARD:
            raise RestrictionInvalide("Les restrictions standard ne se suppriment pas")
        immediat = plan.etat_wubook is None
        if immediat:
            session.delete(plan)
        else:
            plan.a_supprimer = True
        session.commit()
        return immediat


def restaurer_plan_restriction(plan_id: int) -> None:
    with get_session() as session:
        plan = exiger_plan_restriction(session, plan_id)
        plan.a_supprimer = False
        session.commit()


# Affichage


@dataclass(frozen=True, slots=True)
class PlanRestrictionAffiche:
    id: int
    wubook_id: int | None
    nom: str
    type_plan: TypePlanRestriction
    regles: Restrictions | None
    statut: StatutPlan


def etat_plan_restriction(plan: PlanRestriction) -> dict:
    """Ce qui se compare avec WuBook, sous la forme enregistrée dans `etat_wubook` et `etat_reference`."""
    est_fixe = TypePlanRestriction(plan.type_plan) == TypePlanRestriction.fixe
    return {
        "nom": plan.nom,
        "regles": Restrictions.depuis_json(plan.regles).vers_json() if est_fixe else None,
    }


def origine_champ_plan_restriction(plan: PlanRestriction, champ: str) -> Origine | None:
    """Origine de la différence sur le nom ou les règles d'un plan présent des deux côtés."""
    if plan.etat_wubook is None:
        return None
    return origine_ecart(
        etat_plan_restriction(plan)[champ],
        (plan.etat_reference or {}).get(champ),
        plan.etat_wubook[champ],
    )


def _statut_plan_restriction(plan: PlanRestriction) -> StatutPlan:
    if plan.wubook_id is None:
        return StatutPlan.a_creer
    if plan.etat_wubook is None:
        return StatutPlan.absent
    if plan.a_supprimer:
        return StatutPlan.a_supprimer
    return StatutPlan.synchronise if plan.etat_wubook == etat_plan_restriction(plan) else StatutPlan.modifie


def lister_plans_restriction(session: Session | None = None) -> list[PlanRestrictionAffiche]:
    """Plans dans l'ordre d'affichage : standard, puis journaliers, puis fixes, par nom."""
    if session is None:
        with get_session() as nouvelle:
            return lister_plans_restriction(nouvelle)
    plans = list(session.exec(select(PlanRestriction)))
    plans.sort(
        key=lambda plan: (
            plan.wubook_id != PLAN_STANDARD,
            TypePlanRestriction(plan.type_plan) == TypePlanRestriction.fixe,
            plan.nom.casefold(),
            plan.id,
        )
    )
    return [
        PlanRestrictionAffiche(
            id=plan.id,
            wubook_id=plan.wubook_id,
            nom=plan.nom,
            type_plan=TypePlanRestriction(plan.type_plan),
            regles=(
                Restrictions.depuis_json(plan.regles)
                if TypePlanRestriction(plan.type_plan) == TypePlanRestriction.fixe
                else None
            ),
            statut=_statut_plan_restriction(plan),
        )
        for plan in plans
    ]


@dataclass(frozen=True, slots=True)
class ColonneRestriction:
    chambre_id: int
    wubook_id: int
    nom: str
    chambre_reelle: str | None


@dataclass(frozen=True, slots=True)
class CelluleRestriction:
    valeurs: Restrictions
    origine: Origine | None = None
    wubook: Restrictions | None = None


@dataclass(frozen=True, slots=True)
class CalendrierRestrictions:
    colonnes: list[ColonneRestriction]
    lignes: list[tuple[date, dict[int, CelluleRestriction]]]


def charger_calendrier(plan_id: int, debut: date, fin: date) -> CalendrierRestrictions:
    """Restrictions de toutes les chambres du plan, de `debut` à `fin` inclus, dans la limite de la période gérée."""
    with get_session() as session:
        plan = exiger_plan_restriction(session, plan_id, verrouiller=False)
        chambres = chambres_tarifs(session)
        premier, dernier = periode_tarifs(session)
        debut, fin = max(debut, premier), min(fin, dernier)
        par_wubook_id = {chambre.wubook_id: chambre for chambre in chambres}
        colonnes = [
            ColonneRestriction(
                chambre_id=chambre.id,
                wubook_id=chambre.wubook_id,
                nom=chambre.nom,
                chambre_reelle=(
                    par_wubook_id[chambre.parent_wubook_id].nom if chambre.parent_wubook_id in par_wubook_id else None
                ),
            )
            for chambre in chambres
        ]
        matrice = MatriceRestrictions(session, plan.id, debut, fin)
        sur_wubook = plan.etat_wubook is not None
        lignes: list[tuple[date, dict[int, CelluleRestriction]]] = []
        for jour in matrice.jours:
            cellules: dict[int, CelluleRestriction] = {}
            for chambre in chambres:
                ligne = matrice.lignes.get((chambre.id, jour))
                valeurs = ligne.valeurs if ligne is not None else Restrictions()
                wubook = ligne.wubook if (ligne is not None and sur_wubook) else None
                reference = ligne.reference if ligne is not None else None
                if not sur_wubook:
                    origine = None
                else:
                    wubook_effectif = Restrictions() if wubook is None else wubook
                    origine = origine_ecart(valeurs, reference, wubook_effectif)
                cellules[chambre.id] = CelluleRestriction(valeurs=valeurs, origine=origine, wubook=wubook)
            lignes.append((jour, cellules))
        return CalendrierRestrictions(colonnes, lignes)
