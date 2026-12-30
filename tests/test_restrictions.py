from datetime import date, timedelta

import pytest
from faux_wubook import (
    BOOKING,
    DOUBLE_CLASSIQUE,
    SEMAINE,
    SINGLE_BALCON,
    STANDARD,
    FauxWubook,
)
from sqlmodel import select

from ma_receptionniste.db import get_session
from ma_receptionniste.facturation import aujourd_hui_hotel
from ma_receptionniste.models import (
    ChambreTarif,
    PlanRestriction,
    Restrictions,
    TypePlanRestriction,
)
from ma_receptionniste.restrictions import (
    NOM_STANDARD,
    CelluleRestriction,
    Origine,
    RestrictionInvalide,
    StatutPlan,
    charger_calendrier,
    creer_plan_restriction,
    decrire,
    lister_plans_restriction,
    modifier_plan_restriction,
    modifier_restrictions,
    restaurer_plan_restriction,
    resumer,
    supprimer_plan_restriction,
)
from ma_receptionniste.restrictions_wubook import lire_restrictions


def plan_local(wubook_id: int) -> int:
    with get_session() as session:
        return session.exec(select(PlanRestriction.id).where(PlanRestriction.wubook_id == wubook_id)).one()


def chambre_locale(wubook_id: int) -> int:
    with get_session() as session:
        return session.exec(select(ChambreTarif.id).where(ChambreTarif.wubook_id == wubook_id)).one()


def cellule(plan_id: int, chambre_wubook: int, jour: date) -> CelluleRestriction:
    [(_, cellules)] = charger_calendrier(plan_id, jour, jour).lignes
    return cellules[chambre_locale(chambre_wubook)]


@pytest.fixture
def restrictions(faux_wubook: FauxWubook) -> FauxWubook:
    """Restrictions lues une première fois : Standard, Booking (journalier) et Semaine (fixe, min 7)."""
    lire_restrictions()
    return faux_wubook


# Valeurs, JSON et libellés


def test_restrictions_json_et_booleen() -> None:
    vide = Restrictions()
    assert not vide
    assert vide.vers_json() == {}
    assert Restrictions.depuis_json(None) == vide
    assert Restrictions.depuis_json({}) == vide

    complet = Restrictions(
        sejour_mini=2,
        sejour_mini_arrivee=3,
        sejour_maxi=7,
        sejour_maxi_arrivee=5,
        ferme=True,
        ferme_arrivee=True,
        ferme_depart=True,
    )
    assert bool(complet) is True
    assert complet.vers_json() == {
        "sejour_mini": 2,
        "sejour_mini_arrivee": 3,
        "sejour_maxi": 7,
        "sejour_maxi_arrivee": 5,
        "ferme": True,
        "ferme_arrivee": True,
        "ferme_depart": True,
    }
    assert Restrictions.depuis_json(complet.vers_json()) == complet


def test_resumer_et_decrire() -> None:
    assert resumer(Restrictions()) == ""
    assert decrire(Restrictions()) == "Aucune restriction"

    un = Restrictions(sejour_mini=1, sejour_mini_arrivee=1, sejour_maxi=1, sejour_maxi_arrivee=1)
    assert resumer(un) == "min 1 · min 1 arr. · max 1 · max 1 arr."
    assert decrire(un) == (
        "Séjour minimum : 1 nuit, Séjour minimum à l'arrivée : 1 nuit, "
        "Séjour maximum : 1 nuit, Séjour maximum à l'arrivée : 1 nuit"
    )

    tout = Restrictions(
        sejour_mini=2,
        sejour_mini_arrivee=3,
        sejour_maxi=5,
        sejour_maxi_arrivee=4,
        ferme=True,
        ferme_arrivee=True,
        ferme_depart=True,
    )
    assert resumer(tout) == "Fermé · min 2 · min 3 arr. · max 5 · max 4 arr. · pas d'arrivée · pas de départ"
    assert decrire(tout) == (
        "Fermé à la vente, Séjour minimum : 2 nuits, Séjour minimum à l'arrivée : 3 nuits, "
        "Séjour maximum : 5 nuits, Séjour maximum à l'arrivée : 4 nuits, "
        "Arrivée interdite, Départ interdit"
    )


# Modification des restrictions journalières


def test_modifier_une_restriction(restrictions) -> None:
    standard, demain = plan_local(STANDARD), aujourd_hui_hotel() + timedelta(days=1)
    double = chambre_locale(DOUBLE_CLASSIQUE)

    assert modifier_restrictions(standard, [double], demain, demain, {"sejour_mini": 2, "ferme_arrivee": True}) == 1
    modifiee = cellule(standard, DOUBLE_CLASSIQUE, demain)
    assert modifiee.valeurs == Restrictions(sejour_mini=2, ferme_arrivee=True)
    assert modifiee.wubook == Restrictions()
    assert modifiee.origine == Origine.ici
    assert cellule(standard, DOUBLE_CLASSIQUE, demain + timedelta(days=1)).valeurs == Restrictions()

    # Ne change que les champs donnés.
    assert modifier_restrictions(standard, [double], demain, demain, {"sejour_maxi": 5}) == 1
    assert cellule(standard, DOUBLE_CLASSIQUE, demain).valeurs == Restrictions(
        sejour_mini=2, sejour_maxi=5, ferme_arrivee=True
    )

    # Revenir aux valeurs WuBook fait disparaître l'écart.
    assert (
        modifier_restrictions(
            standard, [double], demain, demain, {"sejour_mini": 0, "sejour_maxi": 0, "ferme_arrivee": False}
        )
        == 1
    )
    assert cellule(standard, DOUBLE_CLASSIQUE, demain).origine is None
    # Réappliquer la même valeur ne change aucune case.
    assert modifier_restrictions(standard, [double], demain, demain, {"sejour_mini": 0}) == 0


def test_modifier_plusieurs_restrictions_et_jours_semaine(restrictions) -> None:
    booking, debut = plan_local(BOOKING), aujourd_hui_hotel()
    chambres = [chambre_locale(DOUBLE_CLASSIQUE), chambre_locale(SINGLE_BALCON)]
    fin = debut + timedelta(days=9)
    week_ends = [jour for jour in (debut + timedelta(days=n) for n in range(10)) if jour.weekday() >= 5]

    nb = modifier_restrictions(booking, chambres, debut, fin, {"sejour_mini": 2}, jours_semaine=[5, 6])
    assert nb == 2 * len(week_ends)
    calendrier = charger_calendrier(booking, debut, fin)
    assert [c.nom for c in calendrier.colonnes] == [
        "Double Classique",
        "Single Classique",
        "Double Balcon",
        "Single Balcon",
    ]
    assert calendrier.colonnes[1].chambre_reelle == "Double Classique"
    for jour, cellules in calendrier.lignes:
        attendu = Restrictions(sejour_mini=2) if jour in week_ends else Restrictions()
        assert cellules[chambres[0]].valeurs == attendu
        assert cellules[chambres[1]].valeurs == attendu
        # Toutes les chambres ont une case chaque jour.
        assert len(cellules) == 4


def test_modifications_refusees(restrictions) -> None:
    standard, jour = plan_local(STANDARD), aujourd_hui_hotel()
    double = chambre_locale(DOUBLE_CLASSIQUE)

    for debut, fin in ((jour - timedelta(days=1), jour), (jour, jour + timedelta(days=10))):
        with pytest.raises(RestrictionInvalide, match="Les restrictions se modifient du"):
            modifier_restrictions(standard, [double], debut, fin, {"ferme": True})

    with pytest.raises(RestrictionInvalide, match="doit suivre"):
        modifier_restrictions(standard, [double], jour + timedelta(days=2), jour + timedelta(days=1), {"ferme": True})

    with pytest.raises(RestrictionInvalide, match="les mêmes tous les jours"):
        modifier_restrictions(plan_local(SEMAINE), [double], jour, jour, {"ferme": True})

    booking = plan_local(BOOKING)
    supprimer_plan_restriction(booking)
    with pytest.raises(RestrictionInvalide, match="marqué à supprimer"):
        modifier_restrictions(booking, [double], jour, jour, {"ferme": True})
    restaurer_plan_restriction(booking)

    with pytest.raises(RestrictionInvalide, match="chambre n'existe plus"):
        modifier_restrictions(standard, [999_999], jour, jour, {"ferme": True})

    with pytest.raises(RestrictionInvalide, match="au moins une restriction"):
        modifier_restrictions(standard, [double], jour, jour, {})

    with pytest.raises(RestrictionInvalide, match="inconnue"):
        modifier_restrictions(standard, [double], jour, jour, {"inexistant": 1})

    for mauvais in (-1, 366, True):
        with pytest.raises(RestrictionInvalide, match="entre 0 et 365"):
            modifier_restrictions(standard, [double], jour, jour, {"sejour_mini": mauvais})

    with pytest.raises(RestrictionInvalide, match=f"Double Classique, le {jour:%d/%m/%Y}"):
        modifier_restrictions(standard, [double], jour, jour, {"sejour_mini": 5, "sejour_maxi": 3})

    with pytest.raises(RestrictionInvalide, match=f"Double Classique, le {jour:%d/%m/%Y}"):
        modifier_restrictions(standard, [double], jour, jour, {"sejour_mini_arrivee": 4, "sejour_maxi_arrivee": 2})

    # Cohérence vérifiée contre la valeur déjà posée.
    modifier_restrictions(standard, [double], jour, jour, {"sejour_mini": 4})
    with pytest.raises(RestrictionInvalide, match="plus court que le séjour minimum"):
        modifier_restrictions(standard, [double], jour, jour, {"sejour_maxi": 2})
    assert cellule(standard, DOUBLE_CLASSIQUE, jour).valeurs == Restrictions(sejour_mini=4)


def test_case_sans_ligne_part_de_vide_et_calendrier_sans_wubook(restrictions) -> None:
    jour = aujourd_hui_hotel()
    double = chambre_locale(DOUBLE_CLASSIQUE)
    nouveau = creer_plan_restriction("Été", TypePlanRestriction.journalier)

    # Aucune ligne en base : poser ferme=False ne crée pas de changement.
    assert modifier_restrictions(nouveau, [double], jour, jour, {"ferme": False}) == 0
    assert modifier_restrictions(nouveau, [double], jour, jour, {"ferme": True}) == 1
    case = cellule(nouveau, DOUBLE_CLASSIQUE, jour)
    assert case.valeurs == Restrictions(ferme=True)
    # Le plan n'existe pas sur WuBook : pas d'origine.
    assert case.origine is None
    assert case.wubook is None


# Plans de restrictions


def test_ordre_et_statut_des_plans(restrictions) -> None:
    booking, semaine = plan_local(BOOKING), plan_local(SEMAINE)
    assert [(p.nom, p.type_plan, p.regles, p.statut) for p in lister_plans_restriction()] == [
        (NOM_STANDARD, TypePlanRestriction.journalier, None, StatutPlan.synchronise),
        ("Booking", TypePlanRestriction.journalier, None, StatutPlan.synchronise),
        ("Semaine", TypePlanRestriction.fixe, Restrictions(sejour_mini=7), StatutPlan.synchronise),
    ]

    creer_plan_restriction("Agences", TypePlanRestriction.journalier)
    creer_plan_restriction("Automne", TypePlanRestriction.fixe, regles=Restrictions(sejour_mini=3))
    modifier_plan_restriction(booking, nom="Booking.com")
    modifier_plan_restriction(semaine, regles=Restrictions(sejour_mini=5, ferme_arrivee=True))

    assert [(p.nom, p.type_plan, p.statut) for p in lister_plans_restriction()] == [
        (NOM_STANDARD, TypePlanRestriction.journalier, StatutPlan.synchronise),
        ("Agences", TypePlanRestriction.journalier, StatutPlan.a_creer),
        ("Booking.com", TypePlanRestriction.journalier, StatutPlan.modifie),
        ("Automne", TypePlanRestriction.fixe, StatutPlan.a_creer),
        ("Semaine", TypePlanRestriction.fixe, StatutPlan.modifie),
    ]


def test_supprimer_et_restaurer_un_plan(restrictions) -> None:
    standard, booking = plan_local(STANDARD), plan_local(BOOKING)
    with pytest.raises(RestrictionInvalide, match="ne se suppriment pas"):
        supprimer_plan_restriction(standard)

    nouveau = creer_plan_restriction("Éphémère", TypePlanRestriction.fixe)
    assert supprimer_plan_restriction(nouveau) is True
    assert supprimer_plan_restriction(booking) is False
    assert next(p for p in lister_plans_restriction() if p.id == booking).statut == StatutPlan.a_supprimer

    restaurer_plan_restriction(booking)
    assert next(p for p in lister_plans_restriction() if p.id == booking).statut == StatutPlan.synchronise


def test_noms_et_regles_de_plans_refuses(restrictions) -> None:
    standard, booking, semaine = plan_local(STANDARD), plan_local(BOOKING), plan_local(SEMAINE)
    for nom, message in (("  ", "Donnez un nom"), ("booking", "s'appelle déjà"), ("x" * 101, "100 caractères")):
        with pytest.raises(RestrictionInvalide, match=message):
            creer_plan_restriction(nom, TypePlanRestriction.journalier)

    with pytest.raises(RestrictionInvalide, match="ne se renomment pas"):
        modifier_plan_restriction(standard, nom="Autre")

    with pytest.raises(RestrictionInvalide, match="Seul un plan fixe"):
        creer_plan_restriction("Faux journalier", TypePlanRestriction.journalier, regles=Restrictions(sejour_mini=2))
    with pytest.raises(RestrictionInvalide, match="Seul un plan fixe"):
        modifier_plan_restriction(booking, regles=Restrictions(sejour_mini=2))

    with pytest.raises(RestrictionInvalide, match="séjour maximum à l'arrivée"):
        creer_plan_restriction("Fixe refusé", TypePlanRestriction.fixe, regles=Restrictions(sejour_maxi_arrivee=5))
    with pytest.raises(RestrictionInvalide, match="séjour maximum à l'arrivée"):
        modifier_plan_restriction(semaine, regles=Restrictions(sejour_mini=7, sejour_maxi_arrivee=10))
    with pytest.raises(RestrictionInvalide, match="plus court que le séjour minimum"):
        creer_plan_restriction(
            "Incohérent", TypePlanRestriction.fixe, regles=Restrictions(sejour_mini=5, sejour_maxi=2)
        )
    with pytest.raises(RestrictionInvalide, match="entre 0 et 365"):
        creer_plan_restriction("Trop long", TypePlanRestriction.fixe, regles=Restrictions(sejour_mini=400))

    # Exception : sejour_maxi_arrivee identique à la valeur déjà enregistrée est accepté.
    with get_session() as session:
        plan = session.get_one(PlanRestriction, semaine)
        plan.regles = Restrictions(sejour_mini=7, sejour_maxi_arrivee=10).vers_json()
        session.commit()
    modifier_plan_restriction(semaine, regles=Restrictions(sejour_mini=5, sejour_maxi_arrivee=10))
    assert next(p for p in lister_plans_restriction() if p.id == semaine).regles == Restrictions(
        sejour_mini=5, sejour_maxi_arrivee=10
    )
    # Mais le changer pour une autre valeur non nulle reste refusé.
    with pytest.raises(RestrictionInvalide, match="séjour maximum à l'arrivée"):
        modifier_plan_restriction(semaine, regles=Restrictions(sejour_mini=5, sejour_maxi_arrivee=12))
