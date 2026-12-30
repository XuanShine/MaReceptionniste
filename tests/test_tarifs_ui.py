import asyncio
import contextlib
from collections.abc import Callable
from datetime import date, timedelta

import pytest
import sqlalchemy as sa
from faux_wubook import (
    AGENCES,
    DOUBLE_BALCON,
    DOUBLE_CLASSIQUE,
    NON_REMBOURSABLE,
    PARITE,
    SINGLE_BALCON,
    SINGLE_CLASSIQUE,
    FauxWubook,
    Refus,
)
from nicegui import ui
from nicegui.testing import User
from test_tarifs import cellule, chambre_locale, plan_local

from ma_receptionniste.auth import register_user
from ma_receptionniste.db import get_session
from ma_receptionniste.facturation import aujourd_hui_hotel
from ma_receptionniste.models import Hotel, TypePlanTarifaire
from ma_receptionniste.tarifs import (
    StatutPlan,
    SuiviChambre,
    Variation,
    definir_variations,
    lister_plans,
    modifier_prix,
    variations_chambres,
)
from ma_receptionniste.tarifs_wubook import comparer, lire_wubook
from ma_receptionniste.wubook import enregistrer_config_wubook_hotel


@pytest.fixture
def jour() -> date:
    return aujourd_hui_hotel()


@pytest.fixture
def tarifs(faux_wubook: FauxWubook, monkeypatch: pytest.MonkeyPatch) -> FauxWubook:
    """Tarifs déjà téléchargés une fois, sur une instance autorisée à écrire sur WuBook."""
    monkeypatch.setenv("APP_ENV", "prod")
    lire_wubook()
    return faux_wubook


async def ouvrir_tarifs(user: User, attendu: str = "Plan journalier : un prix par chambre et par jour.") -> None:
    with get_session() as session:
        register_user(session, "tarifs@hotel-panorama.fr", "Camille", "panorama-tarifs")
    await user.open("/login")
    user.find("Email").type("tarifs@hotel-panorama.fr")
    user.find("Mot de passe").type("panorama-tarifs")
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)
    await user.open("/tarifs")
    await user.should_see(attendu, retries=50)


async def attendre(condition: Callable[[], object]) -> None:
    """Un élément encore absent de l'écran compte comme un état pas encore atteint."""
    for _ in range(150):
        with contextlib.suppress(AssertionError):
            if condition():
                return
        await asyncio.sleep(0.02)
    raise AssertionError("L'écran n'a pas atteint l'état attendu")


def element(user: User, marque: str):
    [trouve] = user.find(marker=marque).elements
    return trouve


def grille(user: User) -> ui.aggrid:
    return element(user, "grille-tarifs")


def entetes(user: User) -> list[list[str]]:
    colonnes = grille(user).options["columnDefs"][1:]
    return [
        [texte for texte, _ in colonne["headerComponentParams"]["innerHeaderComponentParams"]["lignes"]]
        for colonne in colonnes
    ]


def affiche(user: User, chambre: int, jour: date) -> tuple[str, str | None, list[str]]:
    """Prix, écart et classes d'une case."""
    champ = f"chambre_{chambre_locale(chambre)}"
    [ligne] = [ligne for ligne in grille(user).options["rowData"] if ligne["id"] == jour.isoformat()]
    return ligne[champ], ligne.get(f"{champ}_ecart"), ligne.get(f"{champ}_classes", [])


def saisir(user: User, chambre: int, jour: date, texte: str) -> None:
    [ligne] = [ligne for ligne in grille(user).options["rowData"] if ligne["id"] == jour.isoformat()]
    champ = f"chambre_{chambre_locale(chambre)}"
    arguments = {"colId": champ, "rowId": ligne["id"], "newValue": texte, "data": {**ligne, champ: texte}}
    user.find(marker="grille-tarifs").trigger("cellValueChanged", arguments)


def case_ecart(user: User, origine: str, chambre: int, plan: int = PARITE) -> ui.checkbox:
    return element(user, f"ecart-{origine}:{plan_local(plan)}:{chambre_locale(chambre)}")


def differences() -> list[tuple[str, str]]:
    return [(groupe.origine, groupe.objet) for groupe in comparer().groupes()]


# Premiers pas


async def test_hotel_non_relie_a_wubook(user: User, base) -> None:
    await ouvrir_tarifs(user, "L'hôtel n'est pas encore relié au Channel Manager.")
    assert not element(user, "lire-wubook").enabled
    assert not element(user, "synchroniser").enabled
    await user.should_not_see(marker="grille-tarifs")


async def test_premier_telechargement(user: User, faux_wubook, jour) -> None:
    await ouvrir_tarifs(user, "Téléchargez les chambres et les plans tarifaires du Channel Manager")
    # Rien n'est lu sans que l'utilisateur le demande.
    assert faux_wubook.appels == []
    assert not element(user, "synchroniser").enabled

    user.find(marker="lire-wubook").click()
    await user.should_see(
        "Lu sur le Channel Manager : 2 chambres réelles, 2 chambres virtuelles et 3 plans tarifaires",
        retries=50,
    )
    await user.should_see("Identique au Channel Manager", retries=30)
    assert not element(user, "synchroniser").enabled
    for nom in ("Parité Channel Manager", "Non remboursable", "-10\u00a0%", "Agences"):
        await user.should_see(nom)
    assert entetes(user) == [
        ["Double Classique", "ID 1001"],
        ["Single Classique", "ID 1003 · virtuelle"],
        ["Double Balcon", "ID 1002"],
        ["Single Balcon", "ID 1004 · virtuelle"],
    ]
    assert len(grille(user).options["rowData"]) == 10
    assert affiche(user, DOUBLE_CLASSIQUE, jour) == ("85", None, [])


async def test_wubook_injoignable(user: User, tarifs) -> None:
    def refuser(methode: str) -> None:
        raise Refus(-1, "Authentication Failed")

    tarifs.avant_appel = refuser
    await ouvrir_tarifs(user)
    user.find(marker="lire-wubook").click()
    await user.should_see(marker="erreur-wubook", retries=50)
    # Les tarifs déjà téléchargés restent utilisables.
    assert element(user, "lire-wubook").enabled
    assert len(grille(user).options["rowData"]) == 10


async def test_une_erreur_inattendue_est_expliquee(user: User, tarifs, jour, caplog: pytest.LogCaptureFixture) -> None:
    await ouvrir_tarifs(user)
    # Un prix aberrant, trop grand pour la base.
    tarifs.prix[PARITE, DOUBLE_BALCON, jour] = 99_999_999.0
    user.find(marker="lire-wubook").click()
    await user.should_see("Vos tarifs sont intacts.", retries=50)
    assert element(user, "lire-wubook").enabled
    assert affiche(user, DOUBLE_BALCON, jour) == ("100", None, [])

    saisir(user, DOUBLE_CLASSIQUE, jour, "95")
    await user.should_see("Synchroniser (1)", retries=30)
    user.find(marker="synchroniser").click()
    await user.should_see("Modifié ici (1)", retries=30)
    user.find(marker="synchro-envoyer-ici").click()
    await user.should_see("Vérifiez les différences qui restent.", retries=80)
    assert element(user, "synchro-envoyer-ici").enabled
    assert tarifs.prix_du(PARITE, DOUBLE_CLASSIQUE, jour) == 85

    # Le détail technique est dans le journal, pas à l'écran.
    assert [erreur.name.rpartition(".")[2] for erreur in caplog.records if erreur.levelname == "ERROR"] == [
        "tarifs",
        "synchro_tarifs",
    ]
    caplog.clear()


async def test_une_lecture_ancienne_est_refaite_a_l_ouverture(user: User, tarifs, jour) -> None:
    with get_session() as session:
        session.execute(sa.update(Hotel).values(wubook_tarifs_lus_le=sa.func.now() - timedelta(hours=1)))
        session.commit()
    tarifs.prix[PARITE, DOUBLE_CLASSIQUE, jour] = 88.0
    await ouvrir_tarifs(user)
    await user.should_see("1 prix diffère du Channel Manager", retries=50)
    assert affiche(user, DOUBLE_CLASSIQUE, jour) == ("85", None, ["tarif-wubook"])


# Prix


async def test_saisir_puis_envoyer_un_prix(user: User, tarifs, jour) -> None:
    await ouvrir_tarifs(user)
    demain = jour + timedelta(days=1)
    saisir(user, DOUBLE_CLASSIQUE, demain, "+10")
    await user.should_see("Synchroniser (1)", retries=30)
    assert affiche(user, DOUBLE_CLASSIQUE, demain) == ("95", None, ["tarif-ici"])
    assert tarifs.prix_du(PARITE, DOUBLE_CLASSIQUE, demain) == 85

    saisir(user, DOUBLE_CLASSIQUE, jour, "abc")
    await user.should_see("Saisissez un prix (95 ou 95,50) ou une variation (+10, -5 %)", retries=30)
    assert affiche(user, DOUBLE_CLASSIQUE, jour)[0] == "85"

    user.find(marker="synchroniser").click()
    await user.should_see("1 prix diffère du Channel Manager.", retries=30)
    await user.should_see("Parité Channel Manager · Double Classique · 1 nuit")
    await user.should_see(f"{demain:%d/%m/%Y}")
    await user.should_see("Channel Manager : 85 €")
    await user.should_see("Ici : 95 €")
    user.find(marker="synchro-envoyer-ici").click()
    await user.should_see("Changements envoyés au Channel Manager et vérifiés", retries=80)
    await user.should_not_see(marker="dialogue-synchro", retries=30)
    assert tarifs.prix_du(PARITE, DOUBLE_CLASSIQUE, demain) == 95
    assert affiche(user, DOUBLE_CLASSIQUE, demain) == ("95", None, [])
    assert not element(user, "synchroniser").enabled


async def test_saisies_rapprochees(user: User, tarifs, jour) -> None:
    await ouvrir_tarifs(user)
    for texte in ("91", "92", "93", "94"):
        saisir(user, DOUBLE_CLASSIQUE, jour, texte)
    saisir(user, DOUBLE_BALCON, jour, "111")
    # L'onglet change avant la fin des enregistrements : les prix restent dans le plan où ils ont été tapés.
    user.find(marker=f"onglet-{plan_local(AGENCES)}").click()
    await user.should_see("Synchroniser (2)", retries=50)
    assert element(user, "plan-courant").text == "Agences"
    assert affiche(user, DOUBLE_CLASSIQUE, jour) == ("85", None, [])
    assert cellule(plan_local(PARITE), DOUBLE_CLASSIQUE, jour).prix == 9400
    assert cellule(plan_local(PARITE), DOUBLE_BALCON, jour).prix == 11100


async def test_synchroniser_juste_apres_une_saisie(user: User, tarifs, jour) -> None:
    modifier_prix(plan_local(PARITE), [chambre_locale(DOUBLE_CLASSIQUE)], jour, jour, "95")
    await ouvrir_tarifs(user)
    saisir(user, DOUBLE_BALCON, jour, "111")
    user.find(marker="synchroniser").click()
    user.find(marker="synchroniser").click()
    # Le prix à peine tapé est compris, et un double clic n'ouvre qu'un dialogue.
    await user.should_see("2 prix diffèrent du Channel Manager.", retries=50)
    await user.should_see("Synchroniser (2)", retries=30)
    assert len(user.find(marker="dialogue-synchro").elements) == 1


async def test_une_saisie_ne_remplace_aucun_bouton(user: User, tarifs, jour) -> None:
    """Elle s'enregistre pendant l'appui sur le bouton suivant : un bouton recréé à ce moment-là perdrait le clic."""
    await ouvrir_tarifs(user)
    agences = f"onglet-{plan_local(AGENCES)}"
    marques = ("lire-wubook", "synchroniser", agences, "nouveau-plan", "saisie-groupee", "variations-chambres")
    avant = [element(user, marque) for marque in marques]
    saisir(user, DOUBLE_CLASSIQUE, jour, "95")
    await user.should_see("Synchroniser (1)", retries=30)
    assert [element(user, marque) for marque in marques] == avant
    user.find(marker=agences).click()
    await attendre(lambda: element(user, "plan-courant").text == "Agences")
    assert [element(user, marque) for marque in marques] == avant


async def test_les_onglets_comptent_leurs_differences(user: User, tarifs, jour) -> None:
    enregistrer_config_wubook_hotel(lcode="123456", sync_horizon_jours=30)
    lire_wubook()
    toutes = (DOUBLE_CLASSIQUE, DOUBLE_BALCON, SINGLE_CLASSIQUE, SINGLE_BALCON)
    chambres = [chambre_locale(chambre) for chambre in toutes]
    modifier_prix(plan_local(AGENCES), chambres, jour, jour + timedelta(days=29), "+5")
    await ouvrir_tarifs(user)
    parite, agences = (f"ecarts-{plan_local(plan)}" for plan in (PARITE, AGENCES))
    assert element(user, agences).text == "99+"
    await user.should_not_see(marker=parite)
    saisir(user, DOUBLE_CLASSIQUE, jour, "95")
    await user.should_see(marker=parite, retries=30)
    assert element(user, parite).text == "1"


async def test_saisie_groupee(user: User, tarifs, jour) -> None:
    definir_variations(
        plan_local(PARITE),
        {chambre_locale(SINGLE_CLASSIQUE): SuiviChambre(chambre_locale(DOUBLE_CLASSIQUE), Variation(-800))},
    )
    await ouvrir_tarifs(user)
    user.find(marker="saisie-groupee").click()
    # Les chambres qui en suivent une autre ne sont pas choisies d'office : elles se recalculent.
    assert set(element(user, "groupe-chambres").value) == {
        chambre_locale(chambre) for chambre in (DOUBLE_CLASSIQUE, DOUBLE_BALCON, SINGLE_BALCON)
    }
    element(user, "groupe-chambres").set_value([chambre_locale(DOUBLE_CLASSIQUE)])
    element(user, "groupe-au").set_value((jour + timedelta(days=6)).isoformat())
    for numero in range(7):
        element(user, f"groupe-jour-{numero}").set_value(numero == jour.weekday())
    user.find(marker="valider-tarifs").click()
    await user.should_see("Saisissez un prix", retries=30)
    user.find(marker="groupe-saisie").type("+4,50")
    element(user, "groupe-arrondir").set_value(True)
    user.find(marker="valider-tarifs").click()
    await user.should_see("2 prix modifiés", retries=30)
    await user.should_not_see(marker="dialogue-saisie-groupee")
    await attendre(lambda: affiche(user, DOUBLE_CLASSIQUE, jour)[0] == "90")
    assert affiche(user, SINGLE_CLASSIQUE, jour) == ("82", "-8", ["tarif-ici"])
    assert affiche(user, DOUBLE_CLASSIQUE, jour + timedelta(days=1))[0] == "85"


async def test_variations_entre_chambres(user: User, tarifs, jour) -> None:
    await ouvrir_tarifs(user)
    user.find(marker="variations-chambres").click()
    await user.should_see(marker="dialogue-variations", retries=30)
    element(user, f"variation-reference-{SINGLE_CLASSIQUE}").set_value(chambre_locale(DOUBLE_CLASSIQUE))
    # L'écart déjà constaté est proposé : enregistrer ne change alors aucun prix.
    await attendre(lambda: element(user, f"variation-valeur-{SINGLE_CLASSIQUE}").value == "-8\u00a0€")
    user.find(marker="valider-tarifs").click()
    await user.should_see("Variations enregistrées. Aucun prix modifié", retries=30)
    await attendre(lambda: affiche(user, SINGLE_CLASSIQUE, jour) == ("77", "-8", []))
    assert entetes(user)[1] == ["Single Classique", "ID 1003 · virtuelle", "= Double Classique -8\u00a0€"]
    assert variations_chambres(plan_local(AGENCES)) == {}

    # Un prix saisi à la main fait exception, puis une case vidée revient à la variation.
    saisir(user, SINGLE_CLASSIQUE, jour, "70")
    await attendre(lambda: affiche(user, SINGLE_CLASSIQUE, jour) == ("70", "-15", ["tarif-ici", "tarif-exception"]))
    saisir(user, SINGLE_CLASSIQUE, jour, "")
    await attendre(lambda: affiche(user, SINGLE_CLASSIQUE, jour) == ("77", "-8", []))


async def test_chambre_calculee_par_wubook(user: User, faux_wubook, jour) -> None:
    faux_wubook.ancrer(DOUBLE_BALCON, DOUBLE_CLASSIQUE, 15)
    lire_wubook()
    await ouvrir_tarifs(user)
    colonnes = {colonne["field"]: colonne for colonne in grille(user).options["columnDefs"]}
    assert not colonnes[f"chambre_{chambre_locale(DOUBLE_BALCON)}"]["editable"]
    assert entetes(user)[2] == ["Double Balcon", "ID 1002", "= Double Classique +15\u00a0€"]
    saisir(user, DOUBLE_CLASSIQUE, jour, "95")
    # WuBook ne la recalculera qu'après l'envoi : le prix affiché est une estimation.
    await attendre(lambda: affiche(user, DOUBLE_BALCON, jour) == ("110", "+15", ["tarif-ici", "tarif-estime"]))
    user.find(marker="variations-chambres").click()
    await user.should_see("Suit Double Classique +15\u00a0€, réglé sur le Channel Manager", retries=30)


async def test_changer_de_dates(user: User, tarifs, jour) -> None:
    await ouvrir_tarifs(user)
    champ = element(user, "tarifs-debut")
    # Date incomplète pendant la frappe : rien ne se passe avant de quitter le champ.
    champ.set_value("0002-01-01")
    await user.should_not_see("Les prix sont gérés du")
    user.find(marker="tarifs-debut").trigger("blur")
    await user.should_see("Les prix sont gérés du")
    assert champ.value == jour.isoformat()

    debut = jour + timedelta(days=4)
    champ.set_value(debut.isoformat())
    await attendre(lambda: [ligne["id"] for ligne in grille(user).options["rowData"]][:1] == [debut.isoformat()])
    assert len(grille(user).options["rowData"]) == 6


# Plans tarifaires


async def test_plan_virtuel(user: User, tarifs, jour) -> None:
    await ouvrir_tarifs(user)
    user.find(marker=f"onglet-{plan_local(NON_REMBOURSABLE)}").click()
    await user.should_see("Plan virtuel, calculé :", retries=30)
    await attendre(lambda: affiche(user, DOUBLE_CLASSIQUE, jour) == ("76,50", "-8,50", []))
    await user.should_not_see(marker="saisie-groupee")

    # Son prix se modifie dans le plan d'origine, après confirmation.
    saisir(user, DOUBLE_CLASSIQUE, jour, "90")
    await user.should_see("Modifier le prix dans « Parité Channel Manager » ?", retries=30)
    await user.should_see("passe de 85 € à 100 € dans Parité Channel Manager")
    user.find(marker="annuler-tarifs").click()
    await user.should_not_see(marker="dialogue-prix-virtuel")
    assert len(comparer()) == 0

    saisir(user, DOUBLE_CLASSIQUE, jour, "90")
    await user.should_see(marker="dialogue-prix-virtuel", retries=30)
    user.find(marker="valider-tarifs").click()
    await user.should_see("Prix modifié dans Parité Channel Manager", retries=30)
    await attendre(lambda: affiche(user, DOUBLE_CLASSIQUE, jour) == ("90", "-10", ["tarif-ici"]))
    assert cellule(plan_local(PARITE), DOUBLE_CLASSIQUE, jour).prix == 10000

    user.find(marker="ouvrir-plan-origine").click()
    await attendre(lambda: affiche(user, DOUBLE_CLASSIQUE, jour) == ("100", None, ["tarif-ici"]))
    await user.should_see(marker="saisie-groupee")


async def test_ancien_plan_intensif(user: User, faux_wubook) -> None:
    faux_wubook.plans[13] = {"id": 13, "name": "Ancien plan", "daily": 0}
    lire_wubook()
    await ouvrir_tarifs(user)
    await user.should_see(marker="grille-tarifs")
    user.find(marker=f"onglet-{plan_local(13)}").click()
    await user.should_see("le Channel Manager ne permet plus de lire ni de modifier ses prix jour par jour", retries=30)
    for marque in ("grille-tarifs", "tarifs-debut", "saisie-groupee"):
        await user.should_not_see(marker=marque)
    user.find(marker=f"onglet-{plan_local(PARITE)}").click()
    await user.should_see(marker="grille-tarifs", retries=30)
    await user.should_see(marker="saisie-groupee")


async def test_creer_modifier_supprimer_et_restaurer_un_plan(user: User, tarifs, jour) -> None:
    await ouvrir_tarifs(user)
    user.find(marker="nouveau-plan").click()
    user.find(marker="plan-nom").type("Agences")
    user.find(marker="plan-variation").type("-15 %")
    user.find(marker="valider-tarifs").click()
    await user.should_see("Un plan s'appelle déjà « Agences »", retries=30)
    element(user, "plan-nom").set_value("Long séjour")
    user.find(marker="valider-tarifs").click()
    await user.should_see("À créer sur le Channel Manager", retries=30)
    assert affiche(user, DOUBLE_CLASSIQUE, jour)[:2] == ("72,25", "-12,75")

    user.find(marker="nouveau-plan").click()
    user.find(marker="plan-nom").type("Groupes")
    element(user, "plan-type").set_value(TypePlanTarifaire.journalier.value)
    await user.should_not_see(marker="plan-variation")
    element(user, "plan-source").set_value(plan_local(AGENCES))
    user.find(marker="valider-tarifs").click()
    await attendre(lambda: element(user, "plan-courant").text == "Groupes")
    # Jamais envoyé, il disparaît tout de suite.
    user.find(marker="supprimer-plan").click()
    await user.should_see("Le plan n'a jamais été envoyé au Channel Manager")
    user.find(marker="valider-tarifs").click()
    await user.should_see("Plan supprimé", retries=30)

    user.find(marker=f"onglet-{plan_local(NON_REMBOURSABLE)}").click()
    await attendre(lambda: element(user, "plan-courant").text == "Non remboursable")
    user.find(marker="modifier-plan").click()
    assert element(user, "plan-variation").value == "-10\u00a0%"
    element(user, "plan-variation").set_value("-12 %")
    user.find(marker="valider-tarifs").click()
    await user.should_see("Plan modifié", retries=30)
    await attendre(lambda: affiche(user, DOUBLE_CLASSIQUE, jour) == ("74,80", "-10,20", ["tarif-ici"]))

    user.find(marker="supprimer-plan").click()
    user.find(marker="valider-tarifs").click()
    await user.should_see("Le plan sera supprimé du Channel Manager à la synchronisation", retries=30)
    user.find(marker=f"onglet-{plan_local(NON_REMBOURSABLE)}").click()
    await user.should_see("À supprimer du Channel Manager", retries=30)
    user.find(marker="restaurer-plan").click()
    await user.should_see("Plan restauré", retries=30)
    statuts = {plan.nom: plan.statut for plan in lister_plans()}
    assert statuts == {
        "Parité Channel Manager": StatutPlan.synchronise,
        "Long séjour": StatutPlan.a_creer,
        "Non remboursable": StatutPlan.modifie,
        "Agences": StatutPlan.synchronise,
    }

    user.find(marker="synchroniser").click()
    await user.should_see("2 plans tarifaires diffèrent du Channel Manager.", retries=30)
    user.find(marker="synchro-envoyer-ici").click()
    await user.should_see("Changements envoyés au Channel Manager et vérifiés", retries=80)
    await user.should_not_see(marker="dialogue-synchro", retries=30)
    envoyes = {plan["name"]: (plan.get("vpid"), plan.get("variation")) for plan in tarifs.plans.values()}
    assert envoyes["Long séjour"] == (PARITE, 15)
    assert envoyes["Non remboursable"] == (PARITE, 12)


# Synchronisation


async def test_chaque_origine_se_regle_a_part(user: User, tarifs, jour) -> None:
    parite = plan_local(PARITE)
    modifier_prix(parite, [chambre_locale(DOUBLE_CLASSIQUE)], jour, jour, "95")
    modifier_prix(parite, [chambre_locale(DOUBLE_BALCON)], jour, jour, "111")
    tarifs.prix[PARITE, DOUBLE_BALCON, jour] = 105.0
    tarifs.prix[PARITE, SINGLE_BALCON, jour] = 90.0
    lire_wubook()
    await ouvrir_tarifs(user)

    user.find(marker="synchroniser").click()
    for titre in ("Modifié ici (1)", "Modifié sur le Channel Manager (1)", "Modifié des deux côtés (1)"):
        await user.should_see(titre, retries=30)
    user.find(marker="synchro-envoyer-ici").click()
    # Le dialogue reste ouvert sur ce qu'il reste à régler, et l'envoi n'a rien écrasé d'autre sur WuBook.
    await user.should_not_see("Modifié ici (1)", retries=80)
    assert differences() == [("deux", "Double Balcon"), ("wubook", "Single Balcon")]
    assert tarifs.prix_du(PARITE, DOUBLE_CLASSIQUE, jour) == 95
    assert tarifs.prix_du(PARITE, SINGLE_BALCON, jour) == 90

    user.find(marker="synchro-telecharger-wubook").click()
    await user.should_not_see("Modifié sur le Channel Manager (1)", retries=80)
    assert cellule(parite, SINGLE_BALCON, jour).prix == 9000
    user.find(marker="synchro-envoyer-deux").click()
    await user.should_not_see(marker="dialogue-synchro", retries=80)
    assert tarifs.prix_du(PARITE, DOUBLE_BALCON, jour) == 111
    assert len(comparer()) == 0


async def test_ce_qui_est_decoche_le_reste_apres_un_echec(user: User, tarifs, jour) -> None:
    for chambre in (DOUBLE_CLASSIQUE, DOUBLE_BALCON):
        modifier_prix(plan_local(PARITE), [chambre_locale(chambre)], jour, jour, "95")
    await ouvrir_tarifs(user)
    user.find(marker="synchroniser").click()
    await user.should_see("Modifié ici (2)", retries=30)

    # La case du haut coche ou décoche tout, et suit celles du dessous.
    toutes = element(user, "origine-ici")
    user.find(marker="origine-ici").click()
    assert not case_ecart(user, "ici", DOUBLE_BALCON).value
    assert not element(user, "synchro-envoyer-ici").enabled
    user.find(marker="origine-ici").click()
    assert case_ecart(user, "ici", DOUBLE_BALCON).value
    case_ecart(user, "ici", DOUBLE_BALCON).set_value(False)
    assert not toutes.value
    assert case_ecart(user, "ici", DOUBLE_CLASSIQUE).value
    await user.should_see("Modifié ici (1 sur 2)")

    def panne(methode: str) -> None:
        if methode == "update_plan_prices":
            raise Refus(-100, "Too many requests")

    tarifs.avant_appel = panne
    user.find(marker="synchro-envoyer-ici").click()
    await user.should_see(marker="synchro-alerte", retries=80)
    await user.should_see("Modifié ici (1 sur 2)")
    assert not case_ecart(user, "ici", DOUBLE_BALCON).value

    tarifs.avant_appel = lambda methode: None
    user.find(marker="synchro-envoyer-ici").click()
    await user.should_see("Modifié ici (0 sur 1)", retries=80)
    assert tarifs.prix_du(PARITE, DOUBLE_CLASSIQUE, jour) == 95
    assert tarifs.prix_du(PARITE, DOUBLE_BALCON, jour) == 100


async def test_des_differences_perimees_sont_reaffichees(user: User, tarifs, jour) -> None:
    modifier_prix(plan_local(PARITE), [chambre_locale(DOUBLE_CLASSIQUE)], jour, jour, "95")
    await ouvrir_tarifs(user)
    user.find(marker="synchroniser").click()
    await user.should_see("Modifié ici (1)", retries=30)
    tarifs.prix[PARITE, DOUBLE_CLASSIQUE, jour] = 91.0
    user.find(marker="synchro-envoyer-ici").click()
    await user.should_see("Des tarifs ont changé entre-temps.", retries=80)
    await user.should_see("Modifié des deux côtés (1)")
    await user.should_see("Channel Manager : 91 €")
    assert tarifs.prix_du(PARITE, DOUBLE_CLASSIQUE, jour) == 91


async def test_hors_production_seul_le_telechargement_est_possible(user: User, faux_wubook, jour) -> None:
    lire_wubook()
    modifier_prix(plan_local(PARITE), [chambre_locale(DOUBLE_CLASSIQUE)], jour, jour, "95")
    await ouvrir_tarifs(user)
    user.find(marker="synchroniser").click()
    await user.should_see(marker="synchro-envoi-interdit", retries=30)
    assert not element(user, "synchro-envoyer-ici").enabled
    user.find(marker="synchro-telecharger-ici").click()
    await user.should_see("Valeurs du Channel Manager reprises", retries=50)
    await user.should_not_see(marker="dialogue-synchro", retries=30)
    assert affiche(user, DOUBLE_CLASSIQUE, jour) == ("85", None, [])


async def test_les_tarifs_d_un_autre_horizon_restent_a_jour(user: User, tarifs, jour) -> None:
    """L'horizon de l'hôtel peut changer dans les paramètres : le tableau suit après une nouvelle lecture."""
    enregistrer_config_wubook_hotel(lcode="123456", sync_horizon_jours=20)
    await ouvrir_tarifs(user)
    assert len(grille(user).options["rowData"]) == 20
    assert f"chambre_{chambre_locale(DOUBLE_CLASSIQUE)}" not in grille(user).options["rowData"][-1]
    user.find(marker="lire-wubook").click()
    await user.should_see("Lu sur le Channel Manager", retries=50)
    dernier_jour = jour + timedelta(days=19)
    await attendre(lambda: f"chambre_{chambre_locale(DOUBLE_CLASSIQUE)}" in grille(user).options["rowData"][-1])
    assert affiche(user, DOUBLE_CLASSIQUE, dernier_jour)[0] == "85"
