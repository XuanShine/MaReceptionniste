from datetime import date, timedelta

import pytest
from faux_wubook import (
    AGENCES,
    DOUBLE_BALCON,
    DOUBLE_CLASSIQUE,
    NON_REMBOURSABLE,
    PARITE,
    SINGLE_BALCON,
    SINGLE_CLASSIQUE,
    FauxWubook,
)
from sqlmodel import select

from ma_receptionniste.db import get_session
from ma_receptionniste.facturation import aujourd_hui_hotel
from ma_receptionniste.models import ChambreTarif, PlanTarifaire, TypePlanTarifaire
from ma_receptionniste.tarifs import (
    CelluleTarif,
    Origine,
    StatutPlan,
    SuiviChambre,
    TarifInvalide,
    Variation,
    charger_grille,
    creer_plan_journalier,
    creer_plan_virtuel,
    deduire_variation,
    definir_variations,
    lire_saisie,
    lire_variation,
    lister_plans,
    modifier_plan,
    modifier_prix,
    ordre_de_calcul,
    proposer_prix_source,
    restaurer_plan,
    suggerer_variation,
    supprimer_plan,
    variations_chambres,
)
from ma_receptionniste.tarifs_wubook import lire_wubook


def plan_local(wubook_id: int) -> int:
    with get_session() as session:
        return session.exec(select(PlanTarifaire.id).where(PlanTarifaire.wubook_id == wubook_id)).one()


def chambre_locale(wubook_id: int) -> int:
    with get_session() as session:
        return session.exec(select(ChambreTarif.id).where(ChambreTarif.wubook_id == wubook_id)).one()


def cellule(plan_id: int, chambre_wubook: int, jour: date) -> CelluleTarif:
    [(_, cellules)] = charger_grille(plan_id, jour, jour).lignes
    return cellules[chambre_locale(chambre_wubook)]


@pytest.fixture
def tarifs(faux_wubook: FauxWubook) -> FauxWubook:
    """Tarifs téléchargés une première fois : 85 et 100 € pour les doubles, 77 et 92 € pour les singles."""
    lire_wubook()
    return faux_wubook


# Saisies et variations


@pytest.mark.parametrize(
    ("texte", "attendu"),
    [
        ("95", 9500),
        (" 95,5 € ", 9550),
        ("95.05", 9505),
        ("1\u202f250", 125000),
        ("+10", Variation(1000)),
        ("-5,50€", Variation(-550)),
        ("−8", Variation(-800)),
        ("+ 10 %", Variation(1000, True)),
        ("-12,5%", Variation(-1250, True)),
    ],
)
def test_lire_saisie(texte: str, attendu: int | Variation) -> None:
    assert lire_saisie(texte) == attendu


@pytest.mark.parametrize("texte", ["", None, "abc", "95,123", "10%", "0", "0,50", "-100 %", "+-3", "123456"])
def test_saisie_refusee(texte: str | None) -> None:
    with pytest.raises(TarifInvalide):
        lire_saisie(texte)


def test_lire_variation_accepte_une_hausse_sans_signe() -> None:
    assert lire_variation("8") == Variation(800)
    assert lire_variation("10 %") == Variation(1000, True)
    assert lire_variation(str(Variation(-1250, True))) == Variation(-1250, True)
    assert [str(Variation(800)), str(Variation(-850)), str(Variation(-1000, True))] == [
        "+8\u00a0€",
        "-8,50\u00a0€",
        "-10\u00a0%",
    ]


def test_appliquer_et_retirer_une_variation() -> None:
    assert Variation(-800).appliquer(8500) == 7700
    # 85,05 € − 10 % = 76,545 € : arrondi au centime supérieur, comme un montant de facture.
    assert Variation(-1000, True).appliquer(8505) == 7655
    assert Variation(-20000).appliquer(8500) == 0
    for variation in (Variation(-800), Variation(1250), Variation(-1000, True), Variation(500, True)):
        assert variation.retirer(variation.appliquer(8500)) == 8500


def test_deduire_variation() -> None:
    assert deduire_variation([(8500, 7700), (12000, 11200)]) == Variation(-800)
    assert deduire_variation([(8500, 7650), (12000, 10800), (8333, 7500)]) == Variation(-1000, True)
    assert deduire_variation([(8500, 7700), (12000, 9000)]) is None
    assert deduire_variation([]) is None


def test_ordre_de_calcul() -> None:
    assert ordre_de_calcul({3: 2, 2: 1, 5: 1}) == [2, 3, 5]
    with pytest.raises(TarifInvalide, match="en boucle"):
        ordre_de_calcul({1: 2, 2: 3, 3: 1})


# Modification des prix


def test_modifier_un_prix(tarifs) -> None:
    parite, demain = plan_local(PARITE), aujourd_hui_hotel() + timedelta(days=1)
    double = chambre_locale(DOUBLE_CLASSIQUE)

    assert modifier_prix(parite, [double], demain, demain, "95") == 1
    modifiee = cellule(parite, DOUBLE_CLASSIQUE, demain)
    assert (modifiee.prix, modifiee.prix_wubook, modifiee.origine) == (9500, 8500, Origine.ici)
    assert cellule(parite, DOUBLE_CLASSIQUE, demain + timedelta(days=1)).prix == 8500

    # Une variation part du prix actuel.
    modifier_prix(parite, [double], demain, demain, "+10 %")
    assert cellule(parite, DOUBLE_CLASSIQUE, demain).prix == 10450
    modifier_prix(parite, [double], demain, demain, "85")
    assert cellule(parite, DOUBLE_CLASSIQUE, demain).origine is None


def test_modifier_plusieurs_prix(tarifs) -> None:
    parite, debut = plan_local(PARITE), aujourd_hui_hotel()
    chambres = [chambre_locale(DOUBLE_CLASSIQUE), chambre_locale(SINGLE_BALCON)]
    fin = debut + timedelta(days=9)
    week_ends = [jour for jour in (debut + timedelta(days=n) for n in range(10)) if jour.weekday() >= 5]

    nb = modifier_prix(parite, chambres, debut, fin, "+7 %", jours_semaine=[5, 6], arrondir=True)
    assert nb == 2 * len(week_ends)
    for jour, cellules in charger_grille(parite, debut, fin).lignes:
        attendus = (9100, 9800) if jour in week_ends else (8500, 9200)
        assert (cellules[chambres[0]].prix, cellules[chambres[1]].prix) == attendus


def test_modifications_refusees(tarifs) -> None:
    parite, jour = plan_local(PARITE), aujourd_hui_hotel()
    double = chambre_locale(DOUBLE_CLASSIQUE)
    for debut, fin in ((jour - timedelta(days=1), jour), (jour, jour + timedelta(days=10))):
        with pytest.raises(TarifInvalide, match="Les prix se modifient du"):
            modifier_prix(parite, [double], debut, fin, "95")
    with pytest.raises(TarifInvalide, match="doit suivre"):
        modifier_prix(parite, [double], jour + timedelta(days=2), jour + timedelta(days=1), "95")
    with pytest.raises(TarifInvalide, match="Saisissez un prix"):
        modifier_prix(parite, [double], jour, jour, "")
    with pytest.raises(TarifInvalide, match="Double Classique, le"):
        modifier_prix(parite, [double], jour, jour, "-90")
    with pytest.raises(TarifInvalide, match="jour par jour"):
        modifier_prix(plan_local(NON_REMBOURSABLE), [double], jour, jour, "95")
    assert cellule(parite, DOUBLE_CLASSIQUE, jour).prix == 8500


# Variations entre chambres


def test_une_chambre_suit_une_autre(tarifs) -> None:
    parite, jour = plan_local(PARITE), aujourd_hui_hotel()
    double, single = chambre_locale(DOUBLE_CLASSIQUE), chambre_locale(SINGLE_CLASSIQUE)
    assert suggerer_variation(parite, single, double) == Variation(-800)

    # La variation constatée ne change aucun prix.
    assert definir_variations(parite, {single: SuiviChambre(double, Variation(-800))}) == 0
    modifier_prix(parite, [double], jour, jour, "95")
    suivie = cellule(parite, SINGLE_CLASSIQUE, jour)
    assert (suivie.prix, suivie.ecart, suivie.exception) == (8700, -800, False)

    colonne = next(c for c in charger_grille(parite, jour, jour).colonnes if c.chambre_id == single)
    assert (colonne.suit, colonne.variation, colonne.chambre_reelle) == (
        "Double Classique",
        Variation(-800),
        "Double Classique",
    )


def test_un_jour_peut_faire_exception_a_la_variation(tarifs) -> None:
    parite, jour = plan_local(PARITE), aujourd_hui_hotel()
    double, single = chambre_locale(DOUBLE_CLASSIQUE), chambre_locale(SINGLE_CLASSIQUE)
    definir_variations(parite, {single: SuiviChambre(double, Variation(-800))})

    # Sur une chambre qui en suit une autre, « -5 » se lit par rapport à cette autre chambre.
    modifier_prix(parite, [single], jour, jour, "-5")
    exception = cellule(parite, SINGLE_CLASSIQUE, jour)
    assert (exception.prix, exception.ecart, exception.exception) == (8000, -500, True)
    modifier_prix(parite, [double], jour, jour, "100")
    assert cellule(parite, SINGLE_CLASSIQUE, jour).prix == 8000

    modifier_prix(parite, [single], jour, jour, "")
    retablie = cellule(parite, SINGLE_CLASSIQUE, jour)
    assert (retablie.prix, retablie.exception) == (9200, False)
    # Saisir le prix que donne déjà la variation ne crée pas d'exception.
    modifier_prix(parite, [single], jour, jour, "92")
    assert not cellule(parite, SINGLE_CLASSIQUE, jour).exception


def test_variations_en_chaine_et_saisie_groupee(tarifs) -> None:
    parite, jour = plan_local(PARITE), aujourd_hui_hotel()
    double, single = chambre_locale(DOUBLE_CLASSIQUE), chambre_locale(SINGLE_CLASSIQUE)
    double_balcon, single_balcon = chambre_locale(DOUBLE_BALCON), chambre_locale(SINGLE_BALCON)
    definir_variations(
        parite,
        {
            single_balcon: SuiviChambre(single, Variation(1500)),
            single: SuiviChambre(double, Variation(-1000, True)),
            double_balcon: SuiviChambre(double, Variation(1500)),
        },
    )
    prix = [cellule(parite, chambre, jour).prix for chambre in (SINGLE_CLASSIQUE, SINGLE_BALCON, DOUBLE_BALCON)]
    assert prix == [7650, 9150, 10000]

    # La chambre de référence est modifiée avant celles qui la suivent, même au milieu de la chaîne.
    modifier_prix(parite, [single_balcon, double], jour, jour, "+20")
    assert cellule(parite, DOUBLE_CLASSIQUE, jour).prix == 10500
    assert cellule(parite, SINGLE_CLASSIQUE, jour).prix == 9450
    assert cellule(parite, SINGLE_BALCON, jour).prix == 11450


def test_variations_refusees(tarifs) -> None:
    parite, jour = plan_local(PARITE), aujourd_hui_hotel()
    double, single = chambre_locale(DOUBLE_CLASSIQUE), chambre_locale(SINGLE_CLASSIQUE)
    with pytest.raises(TarifInvalide, match="en boucle"):
        definir_variations(
            parite, {single: SuiviChambre(double, Variation(-800)), double: SuiviChambre(single, Variation(800))}
        )
    with pytest.raises(TarifInvalide, match="Single Classique passerait à 0"):
        definir_variations(parite, {single: SuiviChambre(double, Variation(-9000))})
    assert variations_chambres(parite) == {}

    definir_variations(parite, {single: SuiviChambre(double, Variation(-800))})
    with pytest.raises(TarifInvalide, match="Single Classique passerait à 0"):
        modifier_prix(parite, [double], jour, jour, "8")
    assert cellule(parite, DOUBLE_CLASSIQUE, jour).prix == 8500


def test_retirer_une_variation_garde_les_prix(tarifs) -> None:
    parite, jour = plan_local(PARITE), aujourd_hui_hotel()
    double, single = chambre_locale(DOUBLE_CLASSIQUE), chambre_locale(SINGLE_CLASSIQUE)
    definir_variations(parite, {single: SuiviChambre(double, Variation(-2000))})
    modifier_prix(parite, [single], jour, jour, "70")
    assert definir_variations(parite, {}) == 0
    assert variations_chambres(parite) == {}
    prix = [cellules[single].prix for _, cellules in charger_grille(parite, jour, jour + timedelta(days=1)).lignes]
    assert prix == [7000, 6500]
    assert not cellule(parite, SINGLE_CLASSIQUE, jour).exception


def test_appliquer_les_variations_a_tous_les_plans(tarifs) -> None:
    parite, agences, jour = plan_local(PARITE), plan_local(AGENCES), aujourd_hui_hotel()
    double, single = chambre_locale(DOUBLE_CLASSIQUE), chambre_locale(SINGLE_CLASSIQUE)
    definir_variations(parite, {single: SuiviChambre(double, Variation(-1000))}, tous_les_plans=True)
    assert variations_chambres(agences) == {single: SuiviChambre(double, Variation(-1000))}
    assert cellule(agences, SINGLE_CLASSIQUE, jour).prix == 7500


# Plans tarifaires


def test_plan_virtuel_calcule_ses_prix(tarifs) -> None:
    parite, virtuel, jour = plan_local(PARITE), plan_local(NON_REMBOURSABLE), aujourd_hui_hotel()
    calculee = cellule(virtuel, DOUBLE_CLASSIQUE, jour)
    assert (calculee.prix, calculee.ecart, calculee.origine) == (7650, -850, None)

    modifier_prix(parite, [chambre_locale(DOUBLE_CLASSIQUE)], jour, jour, "95")
    calculee = cellule(virtuel, DOUBLE_CLASSIQUE, jour)
    assert (calculee.prix, calculee.prix_wubook, calculee.origine) == (8550, 7650, Origine.ici)

    modifier_plan(virtuel, variation=Variation(-500))
    calculee = cellule(virtuel, DOUBLE_BALCON, jour)
    assert (calculee.prix, calculee.ecart, calculee.prix_wubook, calculee.origine) == (9500, -500, 9000, Origine.ici)


def test_saisir_un_prix_dans_un_plan_virtuel_propose_celui_du_plan_d_origine(tarifs) -> None:
    virtuel, jour = plan_local(NON_REMBOURSABLE), aujourd_hui_hotel()
    double = chambre_locale(DOUBLE_CLASSIQUE)
    proposition = proposer_prix_source(virtuel, double, jour, "90")
    assert (proposition.plan_id, proposition.plan_nom) == (plan_local(PARITE), "Parité Channel Manager")
    assert (proposition.prix_actuel, proposition.prix_propose) == (8500, 10000)
    # « +10 » part du prix affiché dans le plan virtuel : 76,50 €.
    assert proposer_prix_source(virtuel, double, jour, "+4,50").prix_voulu == 8100
    assert proposer_prix_source(virtuel, double, jour, "+4,50").prix_propose == 9000
    assert cellule(virtuel, DOUBLE_CLASSIQUE, jour).prix == 7650


def test_ordre_et_statut_des_plans(tarifs) -> None:
    parite, agences = plan_local(PARITE), plan_local(AGENCES)
    assert [(plan.nom, plan.parent_nom, plan.statut) for plan in lister_plans()] == [
        ("Parité Channel Manager", None, StatutPlan.synchronise),
        ("Non remboursable", "Parité Channel Manager", StatutPlan.synchronise),
        ("Agences", None, StatutPlan.synchronise),
    ]
    creer_plan_virtuel("Agences flexible", parent_id=agences, variation=Variation(500))
    creer_plan_journalier("Été", copier_de=parite)
    modifier_plan(agences, nom="Agences de voyage")
    assert [(plan.nom, plan.statut) for plan in lister_plans()] == [
        ("Parité Channel Manager", StatutPlan.synchronise),
        ("Non remboursable", StatutPlan.synchronise),
        ("Agences de voyage", StatutPlan.modifie),
        ("Agences flexible", StatutPlan.a_creer),
        ("Été", StatutPlan.a_creer),
    ]


def test_un_nouveau_plan_copie_prix_et_variations(tarifs) -> None:
    parite, jour = plan_local(PARITE), aujourd_hui_hotel()
    double, single = chambre_locale(DOUBLE_CLASSIQUE), chambre_locale(SINGLE_CLASSIQUE)
    definir_variations(parite, {single: SuiviChambre(double, Variation(-800))})
    modifier_prix(parite, [double], jour, jour, "95")

    ete = creer_plan_journalier("Été", copier_de=parite)
    assert variations_chambres(ete) == variations_chambres(parite)
    assert cellule(ete, SINGLE_CLASSIQUE, jour).prix == 8700
    # Tant que le plan n'est pas envoyé, aucune cellule n'est comparée à WuBook.
    assert cellule(ete, DOUBLE_CLASSIQUE, jour).origine is None
    modifier_prix(ete, [double], jour, jour, "120")
    assert cellule(parite, DOUBLE_CLASSIQUE, jour).prix == 9500


def test_supprimer_et_restaurer_un_plan(tarifs) -> None:
    parite, virtuel, agences = plan_local(PARITE), plan_local(NON_REMBOURSABLE), plan_local(AGENCES)
    with pytest.raises(TarifInvalide, match="ne se supprime pas"):
        supprimer_plan(parite)

    nouveau = creer_plan_virtuel("Agences flexible", parent_id=agences, variation=Variation(500))
    with pytest.raises(TarifInvalide, match="Agences flexible"):
        supprimer_plan(agences)
    # Un plan que WuBook ne connaît pas disparaît tout de suite, les autres attendent l'envoi.
    assert supprimer_plan(nouveau) is True
    assert supprimer_plan(agences) is False
    assert supprimer_plan(virtuel) is False
    assert [plan.statut for plan in lister_plans()] == [
        StatutPlan.synchronise,
        StatutPlan.a_supprimer,
        StatutPlan.a_supprimer,
    ]
    with pytest.raises(TarifInvalide, match="ne convient pas"):
        creer_plan_virtuel("Autre", parent_id=agences, variation=Variation(500))
    restaurer_plan(agences)
    assert lister_plans()[2].statut == StatutPlan.synchronise


def test_noms_et_types_de_plans_refuses(tarifs) -> None:
    parite, virtuel = plan_local(PARITE), plan_local(NON_REMBOURSABLE)
    for nom, message in (("  ", "Donnez un nom"), ("agences", "s'appelle déjà"), ("x" * 101, "100 caractères")):
        with pytest.raises(TarifInvalide, match=message):
            creer_plan_journalier(nom, copier_de=parite)
    with pytest.raises(TarifInvalide, match="ne se renomme pas"):
        modifier_plan(parite, nom="Prix publics")
    with pytest.raises(TarifInvalide, match="Seul un plan virtuel"):
        modifier_plan(parite, variation=Variation(500))
    with pytest.raises(TarifInvalide, match="ne convient pas"):
        creer_plan_virtuel("Dérivé d'un dérivé", parent_id=virtuel, variation=Variation(500))
    assert {plan.type_plan for plan in lister_plans()} == {TypePlanTarifaire.journalier, TypePlanTarifaire.virtuel}
