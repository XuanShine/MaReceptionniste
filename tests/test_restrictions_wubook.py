from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta

import pytest
import sqlalchemy as sa
from faux_wubook import (
    BOOKING,
    DOUBLE_BALCON,
    DOUBLE_CLASSIQUE,
    JETON,
    LCODE,
    SEMAINE,
    SINGLE_BALCON,
    SINGLE_CLASSIQUE,
    STANDARD,
    FauxWubook,
    Refus,
    _chambre,
)
from sqlmodel import select
from test_restrictions import cellule, chambre_locale, plan_local

from ma_receptionniste import restrictions_wubook
from ma_receptionniste.db import get_session, get_session_globale
from ma_receptionniste.facturation import aujourd_hui_hotel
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
    Origine,
    StatutPlan,
    charger_calendrier,
    creer_plan_restriction,
    lister_plans_restriction,
    modifier_plan_restriction,
    modifier_restrictions,
    supprimer_plan_restriction,
)
from ma_receptionniste.restrictions_wubook import (
    ComparaisonRestrictions,
    DifferencesPerimees,
    SynchronisationImpossible,
    comparer_restrictions,
    envoyer_restrictions,
    lire_restrictions,
    telecharger_restrictions,
    verification_restrictions_necessaire,
)
from ma_receptionniste.tenant import contexte_hotel, exiger_hotel_id
from ma_receptionniste.wubook import enregistrer_config_wubook_hotel


@pytest.fixture
def jour() -> date:
    return aujourd_hui_hotel()


@pytest.fixture
def restrictions(faux_wubook: FauxWubook, monkeypatch: pytest.MonkeyPatch) -> FauxWubook:
    """Restrictions déjà lues une fois, sur une instance autorisée à écrire sur WuBook."""
    monkeypatch.setenv("APP_ENV", "prod")
    lire_restrictions()
    faux_wubook.appels.clear()
    return faux_wubook


def modifier(plan: int, chambre: int, debut: date, changements: dict[str, int | bool], *, jours: int = 1) -> None:
    modifier_restrictions(
        plan_local(plan), [chambre_locale(chambre)], debut, debut + timedelta(days=jours - 1), changements
    )


def resume(comparaison: ComparaisonRestrictions) -> list[tuple]:
    return [(groupe.origine, groupe.plan, groupe.objet, groupe.nb) for groupe in comparaison.groupes()]


def objets(comparaison: ComparaisonRestrictions, voulus: Iterable[str]) -> ComparaisonRestrictions:
    return comparaison.restreindre({groupe.cle for groupe in comparaison.groupes() if groupe.objet in voulus})


# Lecture


def test_premiere_lecture(faux_wubook, jour) -> None:
    assert not verification_restrictions_necessaire()
    faux_wubook.restrictions[STANDARD, DOUBLE_CLASSIQUE, jour] = {"min_stay": 2, "closed_departure": 1}
    faux_wubook.restrictions[BOOKING, DOUBLE_BALCON, jour] = {"closed": 1}

    lecture = lire_restrictions()
    assert lecture.nb_plans == 3
    assert faux_wubook.methodes_appelees() == [
        "fetch_rooms",
        "rplan_rplans",
        "fetch_rooms_values",
        "rplan_get_rplan_values",
    ]
    with get_session() as session:
        noms = session.exec(select(ChambreTarif.nom).order_by(ChambreTarif.position)).all()
        standard = session.exec(select(PlanRestriction).where(PlanRestriction.wubook_id == STANDARD)).one()
    assert noms == ["Double Classique", "Single Classique", "Double Balcon", "Single Balcon"]
    assert standard.nom == NOM_STANDARD
    assert cellule(plan_local(STANDARD), DOUBLE_CLASSIQUE, jour).valeurs == Restrictions(
        sejour_mini=2, ferme_depart=True
    )
    assert cellule(plan_local(BOOKING), DOUBLE_BALCON, jour).valeurs == Restrictions(ferme=True)
    comparaison = comparer_restrictions()
    assert len(comparaison) == 0
    assert datetime.now(UTC) - comparaison.lue_le < timedelta(minutes=1)
    assert not verification_restrictions_necessaire()


def test_la_verification_automatique_attend_une_demi_heure(restrictions) -> None:
    for minutes, attendu in ((29, False), (31, True)):
        with get_session() as session:
            lue_le = datetime.now(UTC) - timedelta(minutes=minutes)
            session.execute(sa.update(Hotel).values(wubook_restrictions_lues_le=lue_le))
            session.commit()
        assert verification_restrictions_necessaire() is attendu


def test_sans_liaison_comparaison_vide_et_pas_de_verification(restrictions, jour) -> None:
    modifier(STANDARD, DOUBLE_CLASSIQUE, jour, {"ferme": True})
    with get_session() as session:
        session.execute(
            sa.update(Hotel).values(
                wubook_liaison=LiaisonWubook.aucune,
                wubook_restrictions_lues_le=datetime.now(UTC) - timedelta(hours=2),
            )
        )
        session.commit()
    assert len(comparer_restrictions()) == 0
    assert not verification_restrictions_necessaire()


def test_une_lecture_n_ecrase_pas_les_restrictions_d_ici(restrictions, jour) -> None:
    demain = jour + timedelta(days=1)
    modifier(STANDARD, DOUBLE_CLASSIQUE, jour, {"sejour_mini": 2})
    modifier(STANDARD, DOUBLE_BALCON, jour, {"sejour_mini": 3})
    restrictions.restrictions[STANDARD, DOUBLE_BALCON, jour] = {"min_stay": 4}
    restrictions.restrictions[STANDARD, SINGLE_BALCON, demain] = {"closed": 1}
    lire_restrictions()

    assert resume(comparer_restrictions()) == [
        (Origine.ici, NOM_STANDARD, "Double Classique", 1),
        (Origine.deux, NOM_STANDARD, "Double Balcon", 1),
        (Origine.wubook, NOM_STANDARD, "Single Balcon", 1),
    ]
    assert cellule(plan_local(STANDARD), DOUBLE_BALCON, jour).valeurs == Restrictions(sejour_mini=3)
    assert cellule(plan_local(STANDARD), SINGLE_BALCON, demain).valeurs == Restrictions()
    assert cellule(plan_local(STANDARD), SINGLE_BALCON, demain).wubook == Restrictions(ferme=True)


def test_les_valeurs_redevenues_egales_ne_different_plus(restrictions, jour) -> None:
    modifier(STANDARD, DOUBLE_CLASSIQUE, jour, {"sejour_mini": 2})
    restrictions.restrictions[STANDARD, DOUBLE_CLASSIQUE, jour] = {"min_stay": 2}
    lire_restrictions()
    assert len(comparer_restrictions()) == 0
    modifier(STANDARD, DOUBLE_CLASSIQUE, jour, {"sejour_mini": 3})
    assert resume(comparer_restrictions()) == [(Origine.ici, NOM_STANDARD, "Double Classique", 1)]


def test_nouveau_jour_chambre_et_plan_adoptes_sans_difference(restrictions, jour) -> None:
    restrictions.chambres[1005] = _chambre(1005, "Familiale", "FAM", 140.0)
    restrictions.plans_restrictions[30] = {"id": 30, "name": "Hiver"}
    restrictions.restrictions[STANDARD, 1005, jour + timedelta(days=11)] = {"min_stay": 4}
    restrictions.restrictions[30, DOUBLE_CLASSIQUE, jour] = {"closed_arrival": 1}
    enregistrer_config_wubook_hotel(lcode=str(LCODE), sync_horizon_jours=12)
    lire_restrictions()

    assert len(comparer_restrictions()) == 0
    assert cellule(plan_local(STANDARD), 1005, jour + timedelta(days=11)).valeurs == Restrictions(sejour_mini=4)
    assert cellule(plan_local(30), DOUBLE_CLASSIQUE, jour).valeurs == Restrictions(ferme_arrivee=True)


def test_chambre_disparue_de_wubook(restrictions, jour) -> None:
    del restrictions.chambres[DOUBLE_CLASSIQUE]
    restrictions.chambres[SINGLE_CLASSIQUE]["subroom"] = 0
    lire_restrictions()
    assert len(charger_calendrier(plan_local(STANDARD), jour, jour).colonnes) == 3
    assert len(comparer_restrictions()) == 0


def test_une_liste_de_chambres_vide_ne_modifie_rien(restrictions, jour) -> None:
    modifier(STANDARD, DOUBLE_CLASSIQUE, jour, {"ferme": True})
    restrictions.chambres.clear()
    with pytest.raises(SynchronisationImpossible, match="aucune chambre"):
        lire_restrictions()
    assert cellule(plan_local(STANDARD), DOUBLE_CLASSIQUE, jour).valeurs == Restrictions(ferme=True)


def test_lecture_impossible_sans_identifiants(base) -> None:
    with pytest.raises(SynchronisationImpossible, match="code établissement"):
        lire_restrictions()


def test_isolation_entre_deux_hotels(restrictions, base) -> None:
    with get_session_globale() as session:
        autre = Hotel(slug="hotel-voisin-restr", nom="Hôtel Voisin")
        session.add(autre)
        session.commit()
        autre_id = autre.id
    with get_session(autre_id) as session:
        for table in (PlanRestriction, RestrictionJournaliere):
            assert session.exec(select(table)).all() == []


# Envoi et regroupement des périodes


def test_ecriture_et_relecture_plan_standard_et_journalier(restrictions, jour) -> None:
    modifier(STANDARD, DOUBLE_CLASSIQUE, jour, {"sejour_mini": 2, "ferme_depart": True}, jours=3)
    modifier(STANDARD, DOUBLE_BALCON, jour, {"ferme": True})
    modifier(BOOKING, DOUBLE_BALCON, jour, {"sejour_maxi": 5, "ferme_arrivee": True})

    comparaison = comparer_restrictions()
    [groupe_dc] = [g for g in comparaison.groupes() if g.objet == "Double Classique"]
    assert len(groupe_dc.periodes) == 1
    assert groupe_dc.periodes[0].libelle == f"{jour:%d/%m/%Y} au {jour + timedelta(days=2):%d/%m/%Y}"
    assert groupe_dc.periodes[0].wubook == "Aucune restriction"
    assert groupe_dc.periodes[0].ici == "Séjour minimum : 2 nuits, Départ interdit"

    resultat = envoyer_restrictions(comparaison)
    assert (resultat.nb_plans, resultat.nb_cellules, resultat.nb_non_retenus) == (0, 5, 0)
    for decalage in range(3):
        lu = restrictions.restriction_du(STANDARD, DOUBLE_CLASSIQUE, jour + timedelta(days=decalage))
        assert (lu["min_stay"], lu["closed_departure"]) == (2, 1)
    assert restrictions.restriction_du(STANDARD, DOUBLE_CLASSIQUE, jour + timedelta(days=3))["min_stay"] == 0
    assert restrictions.restriction_du(STANDARD, DOUBLE_BALCON, jour)["closed"] == 1
    assert restrictions.restriction_du(BOOKING, DOUBLE_BALCON, jour)["max_stay"] == 5
    assert restrictions.restriction_du(BOOKING, DOUBLE_BALCON, jour)["closed_arrival"] == 1
    assert len(comparer_restrictions()) == 0


def test_envoyer_une_partie_des_differences(restrictions, jour) -> None:
    modifier(STANDARD, DOUBLE_CLASSIQUE, jour, {"ferme": True})
    modifier(STANDARD, DOUBLE_BALCON, jour, {"sejour_mini": 3})
    envoyer_restrictions(objets(comparer_restrictions(), {"Double Classique"}))

    assert restrictions.restriction_du(STANDARD, DOUBLE_CLASSIQUE, jour)["closed"] == 1
    assert restrictions.restriction_du(STANDARD, DOUBLE_BALCON, jour)["min_stay"] == 0
    assert resume(comparer_restrictions()) == [(Origine.ici, NOM_STANDARD, "Double Balcon", 1)]


def test_envoi_interdit_hors_production(restrictions, jour, monkeypatch) -> None:
    modifier(STANDARD, DOUBLE_CLASSIQUE, jour, {"ferme": True})
    monkeypatch.setenv("APP_ENV", "test")
    with pytest.raises(SynchronisationImpossible, match="APP_ENV=prod"):
        envoyer_restrictions(comparer_restrictions())
    assert restrictions.appels == []


def test_rien_n_est_envoye_si_wubook_a_change_entre_temps(restrictions, jour) -> None:
    modifier(STANDARD, DOUBLE_CLASSIQUE, jour, {"sejour_mini": 2})
    vues = comparer_restrictions()
    restrictions.restrictions[STANDARD, DOUBLE_CLASSIQUE, jour] = {"min_stay": 5}
    with pytest.raises(DifferencesPerimees):
        envoyer_restrictions(vues)
    assert restrictions.restriction_du(STANDARD, DOUBLE_CLASSIQUE, jour)["min_stay"] == 5
    assert resume(comparer_restrictions()) == [(Origine.deux, NOM_STANDARD, "Double Classique", 1)]

    envoyer_restrictions(comparer_restrictions())
    assert restrictions.restriction_du(STANDARD, DOUBLE_CLASSIQUE, jour)["min_stay"] == 2


def test_un_envoi_interrompu_garde_ce_qui_est_passe(restrictions, jour) -> None:
    modifier(STANDARD, DOUBLE_CLASSIQUE, jour, {"ferme": True})
    modifier(BOOKING, DOUBLE_CLASSIQUE, jour, {"sejour_mini": 2})

    def panne_au_deuxieme_envoi(methode: str) -> None:
        if (
            methode == "rplan_update_rplan_values"
            and restrictions.methodes_appelees().count("rplan_update_rplan_values") == 2
        ):
            raise Refus(-21, "too many concurrent calls for the same property")

    restrictions.avant_appel = panne_au_deuxieme_envoi
    with pytest.raises(SynchronisationImpossible, match="too many concurrent calls"):
        envoyer_restrictions(comparer_restrictions())
    assert restrictions.restriction_du(STANDARD, DOUBLE_CLASSIQUE, jour)["closed"] == 1
    assert resume(comparer_restrictions()) == [(Origine.ici, "Booking", "Double Classique", 1)]


def test_modification_pendant_l_envoi_reste_a_envoyer(restrictions, jour) -> None:
    modifier(STANDARD, DOUBLE_CLASSIQUE, jour, {"sejour_mini": 2})
    choix = comparer_restrictions()
    hotel_id = exiger_hotel_id()

    def saisie_simultanee(methode: str) -> None:
        if methode == "rplan_update_rplan_values":
            with contexte_hotel(hotel_id):
                modifier(STANDARD, DOUBLE_CLASSIQUE, jour, {"sejour_mini": 4})

    restrictions.avant_appel = saisie_simultanee
    resultat = envoyer_restrictions(choix)
    assert resultat.nb_non_retenus == 0
    assert restrictions.restriction_du(STANDARD, DOUBLE_CLASSIQUE, jour)["min_stay"] == 2
    assert cellule(plan_local(STANDARD), DOUBLE_CLASSIQUE, jour).valeurs == Restrictions(sejour_mini=4)
    assert resume(comparer_restrictions()) == [(Origine.ici, NOM_STANDARD, "Double Classique", 1)]


def test_cases_non_retenues_par_wubook_signalees(restrictions, jour) -> None:
    modifier(STANDARD, DOUBLE_CLASSIQUE, jour, {"sejour_mini": 2})
    modifier(STANDARD, DOUBLE_BALCON, jour, {"ferme": True})
    original = restrictions._api_rplan_update_rplan_values

    def ignorer_double_classique(rpid: int, dfrom: str, values: dict) -> str:
        sans_dc = {k: v for k, v in values.items() if int(k) != DOUBLE_CLASSIQUE}
        return original(rpid, dfrom, sans_dc)

    restrictions._api_rplan_update_rplan_values = ignorer_double_classique
    resultat = envoyer_restrictions(comparer_restrictions())
    assert (resultat.nb_cellules, resultat.nb_non_retenus) == (2, 1)
    assert resume(comparer_restrictions()) == [(Origine.wubook, NOM_STANDARD, "Double Classique", 1)]


# Téléchargement


def test_telecharger_remplace_les_valeurs_d_ici(restrictions, jour) -> None:
    modifier(STANDARD, DOUBLE_CLASSIQUE, jour, {"ferme": True})
    restrictions.restrictions[STANDARD, DOUBLE_BALCON, jour] = {"min_stay": 3}
    lire_restrictions()
    telecharger_restrictions(comparer_restrictions())

    assert cellule(plan_local(STANDARD), DOUBLE_CLASSIQUE, jour).valeurs == Restrictions()
    assert cellule(plan_local(STANDARD), DOUBLE_BALCON, jour).valeurs == Restrictions(sejour_mini=3)
    assert len(comparer_restrictions()) == 0
    assert "rplan_update_rplan_values" not in restrictions.methodes_appelees()


def test_telecharger_refuse_des_differences_perimees(restrictions, jour) -> None:
    modifier(STANDARD, DOUBLE_CLASSIQUE, jour, {"sejour_mini": 2})
    vues = comparer_restrictions()
    modifier(STANDARD, DOUBLE_CLASSIQUE, jour, {"sejour_mini": 3})
    with pytest.raises(DifferencesPerimees):
        telecharger_restrictions(vues)
    assert cellule(plan_local(STANDARD), DOUBLE_CLASSIQUE, jour).valeurs == Restrictions(sejour_mini=3)


# Plans de restrictions : création, modification, suppression, disparition


def test_envoyer_nouveaux_plans_journalier_et_fixe(restrictions, jour) -> None:
    ete = creer_plan_restriction("Été", TypePlanRestriction.journalier)
    modifier_restrictions(ete, [chambre_locale(DOUBLE_CLASSIQUE)], jour, jour, {"sejour_mini": 3})
    creer_plan_restriction(
        "Long séjour", TypePlanRestriction.fixe, regles=Restrictions(sejour_mini=5, ferme_arrivee=True)
    )

    comparaison = comparer_restrictions()
    assert resume(comparaison) == [
        (Origine.ici, "Été", "Nouveau plan", 1),
        (Origine.ici, "Long séjour", "Nouveau plan", 1),
    ]
    assert comparaison.groupes()[1].periodes[0].ici == "Séjour minimum : 5 nuits, Arrivée interdite"

    resultat = envoyer_restrictions(comparaison)
    assert (resultat.nb_plans, resultat.nb_cellules, resultat.nb_non_retenus) == (2, 1, 0)
    noms = {plan["name"]: plan for plan in restrictions.plans_restrictions.values()}
    assert "rules" not in noms["Été"]
    assert restrictions.restriction_du(noms["Été"]["id"], DOUBLE_CLASSIQUE, jour)["min_stay"] == 3
    assert noms["Long séjour"]["rules"]["min_stay"] == 5
    assert noms["Long séjour"]["rules"]["closed_arrival"] == 1
    assert len(comparer_restrictions()) == 0
    assert {p.statut for p in lister_plans_restriction()} == {StatutPlan.synchronise}


def test_coupure_entre_creation_plan_fixe_et_envoi_regles(restrictions) -> None:
    creer_plan_restriction("Mini 4", TypePlanRestriction.fixe, regles=Restrictions(sejour_mini=4))

    def couper_sur_regles(methode: str) -> None:
        if methode == "rplan_update_rplan_rules":
            raise Refus(-7, "Internal Error")

    restrictions.avant_appel = couper_sur_regles
    with pytest.raises(SynchronisationImpossible, match="Internal Error"):
        envoyer_restrictions(comparer_restrictions())

    # Le plan existe sur WuBook avec des règles vides : seule la différence « Règles du plan » reste.
    assert resume(comparer_restrictions()) == [(Origine.ici, "Mini 4", "Règles du plan", 1)]
    restrictions.avant_appel = lambda _: None
    resultat = envoyer_restrictions(comparer_restrictions())
    assert (resultat.nb_plans, resultat.nb_non_retenus) == (1, 0)
    [cree] = [p for p in restrictions.plans_restrictions.values() if p["name"] == "Mini 4"]
    assert cree["rules"]["min_stay"] == 4
    assert len(comparer_restrictions()) == 0


def test_regle_non_retenue_signalee(restrictions) -> None:
    semaine = plan_local(SEMAINE)
    modifier_plan_restriction(semaine, regles=Restrictions(sejour_mini=10))
    # Le serveur répond « Ok » mais ne modifie pas la règle.
    restrictions._api_rplan_update_rplan_rules = lambda rpid, rules: "Ok"

    resultat = envoyer_restrictions(comparer_restrictions())
    assert (resultat.nb_plans, resultat.nb_non_retenus) == (1, 1)
    assert resume(comparer_restrictions()) == [(Origine.wubook, "Semaine", "Règles du plan", 1)]


def test_renommage_non_retenu_si_plan_disparait_pendant_envoi(restrictions) -> None:
    booking = plan_local(BOOKING)
    modifier_plan_restriction(booking, nom="Booking.com")

    def supprimer_avant_renommage(methode: str) -> None:
        if methode == "rplan_rename_rplan":
            restrictions.plans_restrictions.pop(BOOKING, None)

    restrictions.avant_appel = supprimer_avant_renommage
    resultat = envoyer_restrictions(comparer_restrictions())
    assert (resultat.nb_plans, resultat.nb_non_retenus) == (1, 1)
    assert resume(comparer_restrictions()) == [
        (Origine.wubook, "Booking.com", "Plan supprimé sur le Channel Manager", 1)
    ]


def test_modifier_nom_et_regles(restrictions) -> None:
    semaine, booking = plan_local(SEMAINE), plan_local(BOOKING)
    modifier_plan_restriction(semaine, nom="Séjour 5 nuits", regles=Restrictions(sejour_mini=5))
    restrictions.plans_restrictions[BOOKING]["name"] = "Booking OTA"
    restrictions.plans_restrictions[SEMAINE]["rules"]["min_stay"] = 6
    lire_restrictions()

    comparaison = comparer_restrictions()
    assert resume(comparaison) == [
        (Origine.ici, "Séjour 5 nuits", "Nom du plan", 1),
        (Origine.deux, "Séjour 5 nuits", "Règles du plan", 1),
        (Origine.wubook, "Booking", "Nom du plan", 1),
    ]
    [ecart] = comparaison.groupes()[1].periodes
    assert (ecart.wubook, ecart.ici) == ("Séjour minimum : 6 nuits", "Séjour minimum : 5 nuits")

    telecharger_restrictions(comparaison.restreindre({comparaison.groupes()[2].cle}))
    assert next(p.nom for p in lister_plans_restriction() if p.id == booking) == "Booking OTA"

    resultat = envoyer_restrictions(comparer_restrictions())
    assert (resultat.nb_plans, resultat.nb_non_retenus) == (2, 0)
    assert restrictions.plans_restrictions[SEMAINE]["name"] == "Séjour 5 nuits"
    assert restrictions.plans_restrictions[SEMAINE]["rules"]["min_stay"] == 5
    assert len(comparer_restrictions()) == 0


def test_supprimer_et_disparition_de_plans(restrictions, jour) -> None:
    booking, semaine = plan_local(BOOKING), plan_local(SEMAINE)
    supprimer_plan_restriction(booking)
    comparaison = comparer_restrictions()
    assert [g.objet for g in comparaison.groupes()] == ["Plan supprimé ici"]

    # Télécharger annule la suppression ; envoyer supprime sur WuBook.
    telecharger_restrictions(comparaison)
    assert len(comparer_restrictions()) == 0
    supprimer_plan_restriction(booking)
    envoyer_restrictions(comparer_restrictions())
    assert BOOKING not in restrictions.plans_restrictions
    assert [p.nom for p in lister_plans_restriction()] == [NOM_STANDARD, "Semaine"]

    # Plan disparu sur WuBook : envoyer le recrée avec ses règles.
    del restrictions.plans_restrictions[SEMAINE]
    lire_restrictions()
    assert resume(comparer_restrictions()) == [(Origine.wubook, "Semaine", "Plan supprimé sur le Channel Manager", 1)]
    envoyer_restrictions(comparer_restrictions())
    [recree] = [p for p in restrictions.plans_restrictions.values() if p["name"] == "Semaine"]
    assert recree["rules"]["min_stay"] == 7
    assert next(p for p in lister_plans_restriction() if p.id == semaine).statut == StatutPlan.synchronise
    assert len(comparer_restrictions()) == 0


def test_abandonner_un_plan_cree_ici(restrictions) -> None:
    creer_plan_restriction("Été", TypePlanRestriction.journalier)
    telecharger_restrictions(comparer_restrictions())
    assert len(lister_plans_restriction()) == 3
    assert len(comparer_restrictions()) == 0


def test_plan_cree_malgre_coupure_n_est_pas_double(restrictions) -> None:
    creer_plan_restriction("Été", TypePlanRestriction.journalier)
    creer = restrictions._api_rplan_add_rplan

    def creer_puis_couper(nom: str, compact: int) -> int:
        creer(nom, compact)
        raise Refus(-7, "Internal Error")

    restrictions._api_rplan_add_rplan = creer_puis_couper
    with pytest.raises(SynchronisationImpossible, match="Internal Error"):
        envoyer_restrictions(comparer_restrictions())
    restrictions._api_rplan_add_rplan = creer

    lire_restrictions()
    assert [p.nom for p in lister_plans_restriction()].count("Été") == 1
    assert len(comparer_restrictions()) == 0


# Découpage et garde-fous


def test_decoupage_lectures_et_envois_et_limite_jours(restrictions, jour, monkeypatch) -> None:
    # 4 chambres × 10 jours = 40 cases ; à 12 cases/lecture → pas = 3 jours → 4 appels par plan journalier.
    monkeypatch.setattr(restrictions_wubook, "MAX_CELLULES_PAR_LECTURE", 12)
    restrictions.appels.clear()
    lire_restrictions()
    assert restrictions.methodes_appelees().count("fetch_rooms_values") == 4
    assert restrictions.methodes_appelees().count("rplan_get_rplan_values") == 4

    # Envoi sur 2 chambres, jours 0, 1, 2 et jour 9 (trou vide au milieu) avec MAX_CELLULES_PAR_APPEL = 4.
    monkeypatch.setattr(restrictions_wubook, "MAX_CELLULES_PAR_APPEL", 4)
    modifier(STANDARD, DOUBLE_CLASSIQUE, jour, {"sejour_mini": 2}, jours=3)
    modifier(STANDARD, DOUBLE_BALCON, jour + timedelta(days=9), {"ferme": True})
    restrictions.appels.clear()
    resultat = envoyer_restrictions(comparer_restrictions())
    assert (resultat.nb_cellules, resultat.nb_non_retenus) == (4, 0)

    envois = [appel for appel in restrictions.appels if appel[0] == "rplan_update_rplan_values"]
    # Tranches : [j0..j1] (DC seule), [j2] (DC seule), [j3..j8] sautées car vides, [j9] (DB seule).
    assert len(envois) == 3
    for _, _, _, struct in envois:
        assert struct
        assert len(struct) * len(next(iter(struct.values()))) <= 4
    assert str(DOUBLE_BALCON) not in envois[0][3]
    assert str(DOUBLE_CLASSIQUE) not in envois[-1][3]
    assert restrictions.restriction_du(STANDARD, DOUBLE_CLASSIQUE, jour + timedelta(days=2))["min_stay"] == 2
    assert restrictions.restriction_du(STANDARD, DOUBLE_BALCON, jour + timedelta(days=9))["closed"] == 1
    assert len(comparer_restrictions()) == 0

    # Refus avant tout envoi si une chambre dépasse MAX_JOURS_PAR_CHAMBRE.
    monkeypatch.setattr(restrictions_wubook, "MAX_JOURS_PAR_CHAMBRE", 2)
    modifier(STANDARD, DOUBLE_CLASSIQUE, jour, {"sejour_mini": 5}, jours=3)
    restrictions.appels.clear()
    with pytest.raises(SynchronisationImpossible, match="Trop de restrictions pour un seul envoi"):
        envoyer_restrictions(comparer_restrictions())
    assert "rplan_update_rplan_values" not in restrictions.methodes_appelees()


def test_le_token_reste_hors_des_messages(restrictions) -> None:
    def panne(methode: str) -> None:
        raise Refus(-20, f"Flooding for {JETON}")

    restrictions.avant_appel = panne
    with pytest.raises(SynchronisationImpossible) as refus:
        lire_restrictions()
    assert JETON not in str(refus.value)
