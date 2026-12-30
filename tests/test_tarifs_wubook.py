from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta

import pytest
import sqlalchemy as sa
from faux_wubook import (
    AGENCES,
    DOUBLE_BALCON,
    DOUBLE_CLASSIQUE,
    JETON,
    LCODE,
    NON_REMBOURSABLE,
    PARITE,
    SINGLE_BALCON,
    SINGLE_CLASSIQUE,
    FauxWubook,
    Refus,
    _chambre,
)
from sqlmodel import select
from test_tarifs import cellule, chambre_locale, plan_local

from ma_receptionniste.db import get_session, get_session_globale
from ma_receptionniste.facturation import aujourd_hui_hotel
from ma_receptionniste.models import ChambreTarif, Hotel, PlanTarifaire, PrixJournalier
from ma_receptionniste.tarifs import (
    Origine,
    StatutPlan,
    SuiviChambre,
    TarifInvalide,
    Variation,
    charger_grille,
    creer_plan_journalier,
    creer_plan_virtuel,
    definir_variations,
    lister_plans,
    modifier_plan,
    modifier_prix,
    supprimer_plan,
    variations_chambres,
)
from ma_receptionniste.tarifs_wubook import (
    Comparaison,
    DifferencesPerimees,
    SynchronisationImpossible,
    comparer,
    envoyer,
    lire_wubook,
    telecharger,
    verification_necessaire,
)
from ma_receptionniste.wubook import enregistrer_config_wubook_hotel


@pytest.fixture
def jour() -> date:
    return aujourd_hui_hotel()


@pytest.fixture
def tarifs(faux_wubook: FauxWubook, monkeypatch: pytest.MonkeyPatch) -> FauxWubook:
    """Tarifs déjà téléchargés une fois, sur une instance autorisée à écrire sur WuBook."""
    monkeypatch.setenv("APP_ENV", "prod")
    lire_wubook()
    faux_wubook.appels.clear()
    return faux_wubook


def modifier(plan: int, chambre: int, debut: date, saisie: str, *, jours: int = 1) -> None:
    modifier_prix(plan_local(plan), [chambre_locale(chambre)], debut, debut + timedelta(days=jours - 1), saisie)


def resume(comparaison: Comparaison) -> list[tuple]:
    return [(groupe.origine, groupe.plan, groupe.objet, groupe.nb) for groupe in comparaison.groupes()]


def objets(comparaison: Comparaison, voulus: Iterable[str]) -> Comparaison:
    return comparaison.restreindre({groupe.cle for groupe in comparaison.groupes() if groupe.objet in voulus})


# Lecture


def test_premiere_lecture(faux_wubook, jour) -> None:
    assert not verification_necessaire()
    lecture = lire_wubook()
    assert (lecture.nb_chambres_reelles, lecture.nb_chambres_virtuelles) == (2, 2)
    # Le plan virtuel n'a pas de prix propre : 2 plans journaliers × 4 chambres × 10 jours.
    assert (lecture.nb_plans, lecture.nb_prix) == (3, 80)
    assert faux_wubook.methodes_appelees() == [
        "fetch_rooms",
        "get_pricing_plans",
        "fetch_plan_prices",
        "fetch_plan_prices",
    ]
    with get_session() as session:
        noms = session.exec(select(ChambreTarif.nom).order_by(ChambreTarif.position)).all()
        plan_parite = session.exec(select(PlanTarifaire).where(PlanTarifaire.wubook_id == PARITE)).one()
    # Chaque chambre virtuelle se range derrière sa chambre réelle.
    assert noms == ["Double Classique", "Single Classique", "Double Balcon", "Single Balcon"]
    assert plan_parite.nom == "Parité Channel Manager"
    comparaison = comparer()
    assert len(comparaison) == 0
    assert datetime.now(UTC) - comparaison.lue_le < timedelta(minutes=1)
    assert not verification_necessaire()


def test_la_verification_automatique_attend_une_demi_heure(tarifs) -> None:
    for minutes, attendu in ((29, False), (31, True)):
        with get_session() as session:
            lue_le = datetime.now(UTC) - timedelta(minutes=minutes)
            session.execute(sa.update(Hotel).values(wubook_tarifs_lus_le=lue_le))
            session.commit()
        assert verification_necessaire() is attendu


def test_une_lecture_n_ecrase_pas_les_prix_d_ici(tarifs, jour) -> None:
    demain = jour + timedelta(days=1)
    modifier(PARITE, DOUBLE_CLASSIQUE, jour, "95")
    modifier(PARITE, DOUBLE_BALCON, jour, "110")
    tarifs.prix[PARITE, DOUBLE_BALCON, jour] = 105.0
    tarifs.prix[PARITE, SINGLE_BALCON, demain] = 90.0
    lire_wubook()

    assert resume(comparer()) == [
        (Origine.ici, "Parité Channel Manager", "Double Classique", 1),
        (Origine.deux, "Parité Channel Manager", "Double Balcon", 1),
        (Origine.wubook, "Parité Channel Manager", "Single Balcon", 1),
    ]
    assert cellule(plan_local(PARITE), DOUBLE_BALCON, jour).prix == 11000
    assert cellule(plan_local(PARITE), SINGLE_BALCON, demain).prix == 9200
    assert cellule(plan_local(PARITE), SINGLE_BALCON, demain).prix_wubook == 9000


def test_les_valeurs_redevenues_egales_ne_different_plus(tarifs, jour) -> None:
    modifier(PARITE, DOUBLE_CLASSIQUE, jour, "95")
    tarifs.prix[PARITE, DOUBLE_CLASSIQUE, jour] = 95.0
    lire_wubook()
    assert len(comparer()) == 0
    # L'égalité retrouvée sert de nouvelle référence.
    modifier(PARITE, DOUBLE_CLASSIQUE, jour, "99")
    assert resume(comparer()) == [(Origine.ici, "Parité Channel Manager", "Double Classique", 1)]


def test_ce_qui_est_nouveau_sur_wubook_est_adopte_sans_difference(tarifs, jour) -> None:
    tarifs.chambres[1005] = _chambre(1005, "Familiale", "FAM", 140.0)
    tarifs.plans[20] = {"id": 20, "name": "Séminaires", "daily": 1}
    tarifs.plans[21] = {"id": 21, "name": "Séminaires -5", "daily": 0, "vpid": 20, "variation": 5, "variation_type": -2}
    enregistrer_config_wubook_hotel(lcode=str(LCODE), sync_horizon_jours=12)
    lire_wubook()

    assert len(comparer()) == 0
    assert cellule(plan_local(PARITE), 1005, jour + timedelta(days=11)).prix == 14000
    assert cellule(plan_local(21), 1005, jour).prix == 13500


def test_ce_qui_disparait_de_wubook(tarifs, jour) -> None:
    parite = plan_local(PARITE)
    double, single = chambre_locale(DOUBLE_CLASSIQUE), chambre_locale(SINGLE_CLASSIQUE)
    definir_variations(parite, {single: SuiviChambre(double, Variation(-800))})
    del tarifs.chambres[DOUBLE_CLASSIQUE]
    tarifs.chambres[SINGLE_CLASSIQUE]["subroom"] = 0
    lire_wubook()

    # La chambre qui suivait la chambre disparue garde ses prix et redevient indépendante.
    assert variations_chambres(parite) == {}
    assert cellule(parite, SINGLE_CLASSIQUE, jour).prix == 7700
    assert len(charger_grille(parite, jour, jour).colonnes) == 3
    assert len(comparer()) == 0


def test_une_liste_de_chambres_vide_ne_modifie_rien(tarifs, jour) -> None:
    tarifs.chambres.clear()
    with pytest.raises(SynchronisationImpossible, match="aucune chambre"):
        lire_wubook()
    assert cellule(plan_local(PARITE), DOUBLE_CLASSIQUE, jour).prix == 8500


def test_lecture_impossible_sans_identifiants(base) -> None:
    with pytest.raises(SynchronisationImpossible, match="code établissement"):
        lire_wubook()


def test_les_tarifs_d_un_hotel_restent_invisibles_des_autres(tarifs, base) -> None:
    with get_session_globale() as session:
        autre = Hotel(slug="hotel-voisin", nom="Hôtel Voisin")
        session.add(autre)
        session.commit()
        autre_id = autre.id
    with get_session(autre_id) as session:
        for table in (ChambreTarif, PlanTarifaire, PrixJournalier):
            assert session.exec(select(table)).all() == []


# Envoi


def test_envoyer_les_prix_modifies(tarifs, jour) -> None:
    modifier(PARITE, DOUBLE_CLASSIQUE, jour, "95", jours=3)
    modifier(PARITE, DOUBLE_BALCON, jour, "110,50")
    modifier(AGENCES, DOUBLE_BALCON, jour, "90")
    resultat = envoyer(comparer())

    assert (resultat.nb_prix, resultat.nb_plans, resultat.nb_non_retenus) == (5, 0, 0)
    assert [tarifs.prix_du(PARITE, DOUBLE_CLASSIQUE, jour + timedelta(days=n)) for n in range(4)] == [95, 95, 95, 85]
    assert tarifs.prix_du(PARITE, DOUBLE_BALCON, jour) == 110.5
    assert tarifs.prix_du(AGENCES, DOUBLE_BALCON, jour) == 90
    # Un appel par plan suffit : les deux chambres de la parité commencent le même jour.
    assert tarifs.methodes_appelees().count("update_plan_prices") == 2
    assert len(comparer()) == 0


def test_envoyer_une_partie_des_differences(tarifs, jour) -> None:
    modifier(PARITE, DOUBLE_CLASSIQUE, jour, "95")
    modifier(PARITE, DOUBLE_BALCON, jour, "110")
    envoyer(objets(comparer(), {"Double Classique"}))
    assert tarifs.prix_du(PARITE, DOUBLE_CLASSIQUE, jour) == 95
    assert tarifs.prix_du(PARITE, DOUBLE_BALCON, jour) == 100
    assert resume(comparer()) == [(Origine.ici, "Parité Channel Manager", "Double Balcon", 1)]


def test_les_jours_intermediaires_gardent_le_prix_de_wubook(tarifs, jour) -> None:
    tarifs.prix[PARITE, DOUBLE_CLASSIQUE, jour + timedelta(days=1)] = 87.0
    modifier(PARITE, DOUBLE_CLASSIQUE, jour, "95")
    modifier(PARITE, DOUBLE_CLASSIQUE, jour + timedelta(days=2), "96")
    lire_wubook()
    choix = comparer()
    envoyer(choix.restreindre({g.cle for g in choix.groupes() if g.origine == Origine.ici}))

    [envoi] = [appel for appel in tarifs.appels if appel[0] == "update_plan_prices"]
    assert envoi[3] == {str(DOUBLE_CLASSIQUE): [95.0, 87.0, 96.0]}
    assert resume(comparer()) == [(Origine.wubook, "Parité Channel Manager", "Double Classique", 1)]


def test_un_long_trou_separe_les_envois(faux_wubook, jour, monkeypatch) -> None:
    monkeypatch.setenv("APP_ENV", "prod")
    enregistrer_config_wubook_hotel(lcode=str(LCODE), sync_horizon_jours=60)
    lire_wubook()
    modifier(PARITE, DOUBLE_CLASSIQUE, jour, "95")
    modifier(PARITE, DOUBLE_CLASSIQUE, jour + timedelta(days=15), "95")
    modifier(PARITE, DOUBLE_CLASSIQUE, jour + timedelta(days=31), "95")
    envoyer(comparer())
    envois = [appel for appel in faux_wubook.appels if appel[0] == "update_plan_prices"]
    assert [(appel[2], len(appel[3][str(DOUBLE_CLASSIQUE)])) for appel in envois] == [
        (f"{jour:%d/%m/%Y}", 16),
        (f"{jour + timedelta(days=31):%d/%m/%Y}", 1),
    ]
    assert len(comparer()) == 0


def test_envoi_interdit_hors_production(tarifs, jour, monkeypatch) -> None:
    modifier(PARITE, DOUBLE_CLASSIQUE, jour, "95")
    monkeypatch.setenv("APP_ENV", "test")
    with pytest.raises(SynchronisationImpossible, match="APP_ENV=prod"):
        envoyer(comparer())
    assert tarifs.appels == []


def test_rien_n_est_envoye_si_wubook_a_change_entre_temps(tarifs, jour) -> None:
    modifier(PARITE, DOUBLE_CLASSIQUE, jour, "95")
    vues = comparer()
    tarifs.prix[PARITE, DOUBLE_CLASSIQUE, jour] = 120.0
    with pytest.raises(DifferencesPerimees):
        envoyer(vues)
    assert tarifs.prix_du(PARITE, DOUBLE_CLASSIQUE, jour) == 120
    assert resume(comparer()) == [(Origine.deux, "Parité Channel Manager", "Double Classique", 1)]
    # Les différences à jour, elles, peuvent partir.
    envoyer(comparer())
    assert tarifs.prix_du(PARITE, DOUBLE_CLASSIQUE, jour) == 95


def test_un_envoi_interrompu_garde_ce_qui_est_passe(tarifs, jour) -> None:
    modifier(PARITE, DOUBLE_CLASSIQUE, jour, "95")
    modifier(AGENCES, DOUBLE_CLASSIQUE, jour, "70")

    def panne_au_deuxieme_envoi(methode: str) -> None:
        if tarifs.methodes_appelees().count("update_plan_prices") == 2 and methode == "update_plan_prices":
            raise Refus(-21, "too many concurrent calls for the same property")

    tarifs.avant_appel = panne_au_deuxieme_envoi
    with pytest.raises(SynchronisationImpossible, match="too many concurrent calls"):
        envoyer(comparer())
    assert tarifs.prix_du(PARITE, DOUBLE_CLASSIQUE, jour) == 95
    assert resume(comparer()) == [(Origine.ici, "Agences", "Double Classique", 1)]


def test_un_prix_modifie_pendant_l_envoi_reste_a_envoyer(tarifs, jour) -> None:
    modifier(PARITE, DOUBLE_CLASSIQUE, jour, "95")
    choix = comparer()

    def saisie_simultanee(methode: str) -> None:
        if methode == "update_plan_prices":
            from ma_receptionniste.tenant import contexte_hotel

            with contexte_hotel(hotel_id):
                modifier(PARITE, DOUBLE_CLASSIQUE, jour, "99")

    from ma_receptionniste.tenant import exiger_hotel_id

    hotel_id = exiger_hotel_id()
    tarifs.avant_appel = saisie_simultanee
    envoyer(choix)
    assert tarifs.prix_du(PARITE, DOUBLE_CLASSIQUE, jour) == 95
    assert cellule(plan_local(PARITE), DOUBLE_CLASSIQUE, jour).prix == 9900
    assert resume(comparer()) == [(Origine.ici, "Parité Channel Manager", "Double Classique", 1)]


def test_les_prix_non_retenus_par_wubook_sont_signales(tarifs, jour) -> None:
    modifier(PARITE, DOUBLE_CLASSIQUE, jour, "60")
    modifier(PARITE, DOUBLE_BALCON, jour, "110")
    prix_du = tarifs.prix_du
    tarifs.prix_du = lambda plan, chambre, le: max(prix_du(plan, chambre, le), 70.0)
    resultat = envoyer(comparer())
    assert (resultat.nb_prix, resultat.nb_non_retenus) == (2, 1)
    assert resume(comparer()) == [(Origine.wubook, "Parité Channel Manager", "Double Classique", 1)]
    assert cellule(plan_local(PARITE), DOUBLE_CLASSIQUE, jour).prix_wubook == 7000


# Téléchargement des différences


def test_telecharger_remplace_les_valeurs_d_ici(tarifs, jour) -> None:
    modifier(PARITE, DOUBLE_CLASSIQUE, jour, "95")
    tarifs.prix[PARITE, DOUBLE_BALCON, jour] = 105.0
    lire_wubook()
    telecharger(comparer())
    assert cellule(plan_local(PARITE), DOUBLE_CLASSIQUE, jour).prix == 8500
    assert cellule(plan_local(PARITE), DOUBLE_BALCON, jour).prix == 10500
    assert len(comparer()) == 0
    assert "update_plan_prices" not in tarifs.methodes_appelees()


def test_telecharger_refuse_des_differences_perimees(tarifs, jour) -> None:
    modifier(PARITE, DOUBLE_CLASSIQUE, jour, "95")
    vues = comparer()
    modifier(PARITE, DOUBLE_CLASSIQUE, jour, "99")
    with pytest.raises(DifferencesPerimees):
        telecharger(vues)
    assert cellule(plan_local(PARITE), DOUBLE_CLASSIQUE, jour).prix == 9900


def test_une_chambre_qui_en_suit_une_autre_reste_coherente(tarifs, jour) -> None:
    parite = plan_local(PARITE)
    double, single = chambre_locale(DOUBLE_CLASSIQUE), chambre_locale(SINGLE_CLASSIQUE)
    definir_variations(parite, {single: SuiviChambre(double, Variation(-800))})
    demain = jour + timedelta(days=1)

    # Le double change sur WuBook : le télécharger recalcule le single, qui reste à envoyer.
    tarifs.prix[PARITE, DOUBLE_CLASSIQUE, jour] = 110.0
    # Le single change sur WuBook : le télécharger crée une exception ce jour-là.
    tarifs.prix[PARITE, SINGLE_CLASSIQUE, demain] = 70.0
    lire_wubook()
    telecharger(comparer())
    assert cellule(parite, SINGLE_CLASSIQUE, jour).prix == 10200
    exception = cellule(parite, SINGLE_CLASSIQUE, demain)
    assert (exception.prix, exception.exception) == (7000, True)
    assert resume(comparer()) == [(Origine.ici, "Parité Channel Manager", "Single Classique", 1)]

    envoyer(comparer())
    assert tarifs.prix_du(PARITE, SINGLE_CLASSIQUE, jour) == 102
    assert len(comparer()) == 0


def test_les_nouveaux_jours_suivent_la_variation(tarifs, jour) -> None:
    parite = plan_local(PARITE)
    double, single = chambre_locale(DOUBLE_CLASSIQUE), chambre_locale(SINGLE_CLASSIQUE)
    definir_variations(parite, {single: SuiviChambre(double, Variation(-1000))})
    envoyer(comparer())
    enregistrer_config_wubook_hotel(lcode=str(LCODE), sync_horizon_jours=11)
    lire_wubook()
    assert cellule(parite, SINGLE_CLASSIQUE, jour + timedelta(days=10)).prix == 7500
    assert resume(comparer()) == [(Origine.ici, "Parité Channel Manager", "Single Classique", 1)]


def test_une_variation_impossible_sur_un_prix_de_wubook_devient_une_exception(tarifs, jour) -> None:
    parite = plan_local(PARITE)
    double, single = chambre_locale(DOUBLE_CLASSIQUE), chambre_locale(SINGLE_CLASSIQUE)
    definir_variations(parite, {single: SuiviChambre(double, Variation(-800))})
    tarifs.prix[PARITE, DOUBLE_CLASSIQUE, jour] = 5.0
    lire_wubook()
    telecharger(comparer())
    gardee = cellule(parite, SINGLE_CLASSIQUE, jour)
    assert (gardee.prix, gardee.exception) == (7700, True)


# Chambres dont WuBook calcule lui-même le prix


def test_chambre_ancree_sur_wubook(tarifs, jour) -> None:
    parite = plan_local(PARITE)
    double, single = chambre_locale(DOUBLE_CLASSIQUE), chambre_locale(SINGLE_CLASSIQUE)
    definir_variations(parite, {single: SuiviChambre(double, Variation(-500))})
    tarifs.ancrer(SINGLE_CLASSIQUE, DOUBLE_CLASSIQUE, -8)
    tarifs.prix[PARITE, DOUBLE_CLASSIQUE, jour + timedelta(days=1)] = 120.0
    lire_wubook()
    telecharger(comparer())

    # L'ancrage remplace la variation définie ici, et l'écart est retrouvé dans les prix.
    assert variations_chambres(parite) == {}
    colonne = next(c for c in charger_grille(parite, jour, jour).colonnes if c.chambre_id == single)
    assert (colonne.ancree, colonne.suit, colonne.variation) == (True, "Double Classique", Variation(-800))
    with pytest.raises(TarifInvalide, match="Le Channel Manager calcule lui-même le prix de Single Classique"):
        modifier_prix(parite, [single], jour, jour, "80")
    with pytest.raises(TarifInvalide, match="Le Channel Manager calcule lui-même le prix de Single Classique"):
        definir_variations(parite, {single: SuiviChambre(double, Variation(-500))})

    # Tant que le double n'est pas envoyé, le prix du single est estimé et ne compte pas comme une différence.
    modifier(PARITE, DOUBLE_CLASSIQUE, jour, "95")
    estimee = cellule(parite, SINGLE_CLASSIQUE, jour)
    assert (estimee.prix, estimee.prix_wubook, estimee.estimation) == (8700, 7700, True)
    assert resume(comparer()) == [(Origine.ici, "Parité Channel Manager", "Double Classique", 1)]
    envoyer(comparer())
    calculee = cellule(parite, SINGLE_CLASSIQUE, jour)
    assert (calculee.prix, calculee.estimation, calculee.origine) == (8700, False, None)
    assert all(str(SINGLE_CLASSIQUE) not in a[3] for a in tarifs.appels if a[0] == "update_plan_prices")


# Plans tarifaires


def test_envoyer_de_nouveaux_plans(tarifs, jour) -> None:
    ete = creer_plan_journalier("Été", copier_de=plan_local(PARITE))
    creer_plan_virtuel("Été flexible", parent_id=ete, variation=Variation(1500, True))
    modifier_prix(ete, [chambre_locale(DOUBLE_CLASSIQUE)], jour, jour, "150")
    comparaison = comparer()
    assert resume(comparaison) == [
        (Origine.ici, "Été", "Nouveau plan", 1),
        (Origine.ici, "Été flexible", "Nouveau plan", 1),
    ]
    assert comparaison.groupes()[1].periodes[0].ici == "Été +15\u00a0%"

    resultat = envoyer(comparaison)
    assert (resultat.nb_plans, resultat.nb_prix) == (2, 40)
    noms = {plan["name"]: plan for plan in tarifs.plans.values()}
    assert noms["Été"]["daily"] == 1
    assert (noms["Été flexible"]["vpid"], noms["Été flexible"]["variation"]) == (noms["Été"]["id"], 15)
    assert tarifs.prix_du(noms["Été"]["id"], DOUBLE_CLASSIQUE, jour) == 150
    assert len(comparer()) == 0
    assert {plan.statut for plan in lister_plans()} == {StatutPlan.synchronise}


def test_un_plan_virtuel_part_avec_son_parent(tarifs) -> None:
    ete = creer_plan_journalier("Été", copier_de=plan_local(PARITE))
    creer_plan_virtuel("Été flexible", parent_id=ete, variation=Variation(1500, True))
    comparaison = comparer()
    seul = comparaison.restreindre({comparaison.groupes()[1].cle})
    with pytest.raises(SynchronisationImpossible, match="« Été flexible » dépend de « Été »"):
        envoyer(seul)
    assert len(tarifs.plans) == 3


def test_modifier_nom_et_variation(tarifs, jour) -> None:
    virtuel, agences = plan_local(NON_REMBOURSABLE), plan_local(AGENCES)
    modifier_plan(virtuel, nom="Non annulable", variation=Variation(-1500, True))
    tarifs.plans[AGENCES]["name"] = "Agences de voyage"
    tarifs.plans[NON_REMBOURSABLE]["variation"] = 12
    lire_wubook()
    comparaison = comparer()
    assert resume(comparaison) == [
        (Origine.ici, "Non annulable", "Nom du plan", 1),
        (Origine.deux, "Non annulable", "Variation du plan", 1),
        (Origine.wubook, "Agences", "Nom du plan", 1),
    ]
    [ecart] = comparaison.groupes()[1].periodes
    assert (ecart.wubook, ecart.ici) == ("Parité Channel Manager -12\u00a0%", "Parité Channel Manager -15\u00a0%")

    telecharger(comparaison.restreindre({comparaison.groupes()[2].cle}))
    assert next(plan.nom for plan in lister_plans() if plan.id == agences) == "Agences de voyage"
    envoyer(comparer())
    plan = tarifs.plans[NON_REMBOURSABLE]
    assert (plan["name"], plan["variation"], plan["variation_type"]) == ("Non annulable", 15, -1)
    assert len(comparer()) == 0


def test_telecharger_la_variation_d_un_plan(tarifs) -> None:
    virtuel = plan_local(NON_REMBOURSABLE)
    modifier_plan(virtuel, nom="Non annulable", variation=Variation(-1500, True))
    telecharger(objets(comparer(), {"Variation du plan"}))
    plan = next(plan for plan in lister_plans() if plan.id == virtuel)
    assert (plan.nom, plan.variation) == ("Non annulable", Variation(-1000, True))
    assert resume(comparer()) == [(Origine.ici, "Non annulable", "Nom du plan", 1)]


def test_supprimer_des_plans_sur_wubook(tarifs) -> None:
    flexible = creer_plan_virtuel("Agences flexible", parent_id=plan_local(AGENCES), variation=Variation(500))
    envoyer(comparer())
    supprimer_plan(flexible)
    supprimer_plan(plan_local(AGENCES))
    comparaison = comparer()
    assert [groupe.objet for groupe in comparaison.groupes()] == ["Plan supprimé ici", "Plan supprimé ici"]
    parent_seul = comparaison.restreindre({groupe.cle for groupe in comparaison.groupes() if groupe.plan == "Agences"})
    with pytest.raises(SynchronisationImpossible, match="supprimez les deux ensemble"):
        envoyer(parent_seul)

    # Télécharger annule la suppression ; envoyer la confirme, le plan dérivé d'abord.
    telecharger(comparaison)
    assert len(comparer()) == 0
    supprimer_plan(flexible)
    supprimer_plan(plan_local(AGENCES))
    envoyer(comparer())
    assert set(tarifs.plans) == {PARITE, NON_REMBOURSABLE}
    assert [plan.nom for plan in lister_plans()] == ["Parité Channel Manager", "Non remboursable"]


def test_plan_supprime_sur_wubook(tarifs, jour) -> None:
    modifier(AGENCES, DOUBLE_CLASSIQUE, jour, "70")
    del tarifs.plans[AGENCES], tarifs.plans[NON_REMBOURSABLE]
    lire_wubook()
    assert resume(comparer()) == [
        (Origine.wubook, "Non remboursable", "Plan supprimé sur le Channel Manager", 1),
        (Origine.wubook, "Agences", "Plan supprimé sur le Channel Manager", 1),
    ]
    telecharger(comparer().restreindre({g.cle for g in comparer().groupes() if g.plan == "Non remboursable"}))
    assert [plan.nom for plan in lister_plans()] == ["Parité Channel Manager", "Agences"]

    # Envoyer le recrée avec ses prix, sous un nouvel identifiant.
    envoyer(comparer())
    [recree] = [plan for plan in tarifs.plans.values() if plan["name"] == "Agences"]
    assert tarifs.prix_du(recree["id"], DOUBLE_CLASSIQUE, jour) == 70
    assert tarifs.prix_du(recree["id"], DOUBLE_BALCON, jour) == 100
    assert len(comparer()) == 0


def test_abandonner_un_plan_cree_ici(tarifs) -> None:
    ete = creer_plan_journalier("Été", copier_de=plan_local(PARITE))
    creer_plan_virtuel("Été flexible", parent_id=ete, variation=Variation(1500, True))
    telecharger(comparer())
    assert len(lister_plans()) == 3
    assert len(comparer()) == 0


def test_un_plan_cree_malgre_une_coupure_n_est_pas_double(tarifs) -> None:
    creer_plan_journalier("Été", copier_de=plan_local(PARITE))
    creer = tarifs._api_add_pricing_plan

    def creer_puis_couper(nom: str) -> int:
        creer(nom)
        raise Refus(-7, "Internal Error")

    tarifs._api_add_pricing_plan = creer_puis_couper
    with pytest.raises(SynchronisationImpossible, match="Internal Error"):
        envoyer(comparer())
    tarifs._api_add_pricing_plan = creer
    lire_wubook()
    assert [plan.nom for plan in lister_plans()].count("Été") == 1
    envoyer(comparer())
    assert [plan["name"] for plan in tarifs.plans.values()].count("Été") == 1
    assert len(comparer()) == 0


def test_un_plan_intensif_est_affiche_sans_prix(tarifs, jour) -> None:
    tarifs.plans[13] = {"id": 13, "name": "Ancien", "daily": 0}
    lire_wubook()
    assert [plan.nom for plan in lister_plans()][-1] == "Ancien"
    assert charger_grille(plan_local(13), jour, jour).lignes == [(jour, {})]
    assert len(comparer()) == 0


def test_le_token_reste_hors_des_messages(tarifs) -> None:
    def panne(methode: str) -> None:
        raise Refus(-20, f"Flooding for {JETON}")

    tarifs.avant_appel = panne
    with pytest.raises(SynchronisationImpossible) as refus:
        lire_wubook()
    assert JETON not in str(refus.value)
