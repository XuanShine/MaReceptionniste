"""Tests UI de la page « Restrictions » dans les Paramètres."""

from datetime import UTC, date, datetime, timedelta

import pytest
import sqlalchemy as sa
from faux_wubook import (
    BOOKING,
    DOUBLE_BALCON,
    DOUBLE_CLASSIQUE,
    SEMAINE,
    SINGLE_BALCON,
    SINGLE_CLASSIQUE,
    STANDARD,
    FauxWubook,
    Refus,
)
from nicegui import ui
from nicegui.testing import User
from test_restrictions import cellule, chambre_locale, plan_local
from test_tarifs_ui import attendre, element

from ma_receptionniste.administration import definir_liaison_wubook
from ma_receptionniste.auth import register_user
from ma_receptionniste.db import get_session
from ma_receptionniste.facturation import aujourd_hui_hotel
from ma_receptionniste.models import Hotel, LiaisonWubook, PlanRestriction, Restrictions, TypePlanRestriction
from ma_receptionniste.restrictions import StatutPlan, lister_plans_restriction, modifier_restrictions
from ma_receptionniste.restrictions_wubook import comparer_restrictions, lire_restrictions
from ma_receptionniste.wubook import enregistrer_config_wubook_hotel

CHEMIN = "/parametres/restrictions"

pytestmark = pytest.mark.usefixtures("notify_realiste")


@pytest.fixture
def jour() -> date:
    return aujourd_hui_hotel()


@pytest.fixture
def restrictions(faux_wubook: FauxWubook, monkeypatch: pytest.MonkeyPatch) -> FauxWubook:
    """Restrictions déjà téléchargées une fois, sur une instance autorisée à écrire sur WuBook."""
    monkeypatch.setenv("APP_ENV", "prod")
    lire_restrictions()
    return faux_wubook


async def ouvrir_restrictions(user: User, attendu: str = "Restrictions par défaut, au jour le jour.") -> None:
    with get_session() as session:
        register_user(session, "restrictions@hotel-panorama.fr", "Camille", "panorama-restr")
    await user.open("/login")
    user.find("Email").type("restrictions@hotel-panorama.fr")
    user.find("Mot de passe").type("panorama-restr")
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)
    await user.open(CHEMIN)
    await user.should_see(attendu, retries=50)


def calendrier(user: User) -> ui.aggrid:
    return element(user, "calendrier-restrictions")


def entetes(user: User) -> list[list[str]]:
    colonnes = calendrier(user).options["columnDefs"][1:]
    return [
        [texte for texte, _ in colonne["headerComponentParams"]["innerHeaderComponentParams"]["lignes"]]
        for colonne in colonnes
    ]


def affiche(user: User, chambre: int, jour: date) -> tuple[str, list[str], str]:
    """Résumé, classes et infobulle d'une case du calendrier."""
    champ = f"chambre_{chambre_locale(chambre)}"
    [ligne] = [ligne for ligne in calendrier(user).options["rowData"] if ligne["id"] == jour.isoformat()]
    return ligne[champ], ligne.get(f"{champ}_classes", []), ligne.get(f"{champ}_info", "")


def cliquer_case(user: User, chambre: int | None, jour: date) -> None:
    [ligne] = [ligne for ligne in calendrier(user).options["rowData"] if ligne["id"] == jour.isoformat()]
    champ = "jour" if chambre is None else f"chambre_{chambre_locale(chambre)}"
    user.find(marker="calendrier-restrictions").trigger(
        "cellClicked", {"colId": champ, "rowId": ligne["id"], "data": ligne}
    )


def differences() -> list[tuple[str, str]]:
    return [(groupe.origine, groupe.objet) for groupe in comparer_restrictions().groupes()]


# Premiers pas et liaison


async def test_hotel_non_relie_a_wubook(user: User, base) -> None:
    await ouvrir_restrictions(user, "L'hôtel n'est pas encore relié au Channel Manager.")
    await user.should_see("Renseigner le code établissement et la clé API")
    assert not element(user, "lire-wubook").enabled
    assert not element(user, "synchroniser").enabled
    await user.should_not_see(marker="calendrier-restrictions")


async def test_hotel_sans_liaison_sans_donnees(user: User, hotel_defaut_id: int) -> None:
    definir_liaison_wubook(hotel_defaut_id, LiaisonWubook.aucune, verifier_droits=False)
    await ouvrir_restrictions(user, "L'hôtel n'est pas relié au Channel Manager.")
    await user.should_not_see("Renseigner le code établissement et la clé API")
    await user.should_not_see("Télécharger depuis le Channel Manager")
    await user.should_not_see(marker="lire-wubook")
    await user.should_not_see(marker="calendrier-restrictions")


async def test_hotel_sans_liaison_avec_plans_deja_lus(
    user: User, restrictions: FauxWubook, hotel_defaut_id: int, jour: date
) -> None:
    with get_session() as session:
        session.execute(
            sa.update(Hotel)
            .where(Hotel.id == hotel_defaut_id)
            .values(wubook_restrictions_lues_le=datetime.now(UTC) - timedelta(hours=2))
        )
        session.commit()
    definir_liaison_wubook(hotel_defaut_id, LiaisonWubook.aucune, verifier_droits=False)
    restrictions.appels.clear()

    await ouvrir_restrictions(user)
    await user.should_not_see(marker="lire-wubook")
    await user.should_see(marker="calendrier-restrictions")
    await user.should_see(marker="saisie-restrictions")
    assert restrictions.appels == []

    # Les modifications locales continuent de fonctionner sans liaison.
    cliquer_case(user, DOUBLE_CLASSIQUE, jour)
    await user.should_see(marker="dialogue-saisie-restrictions", retries=30)
    element(user, "restriction-sejour_mini").set_value(2)
    user.find(marker="valider-tarifs").click()
    await user.should_see("1 jour modifié", retries=30)
    await attendre(lambda: affiche(user, DOUBLE_CLASSIQUE, jour)[0] == "min 2")
    assert restrictions.appels == []


async def test_premier_telechargement_et_plan_standard_sans_boutons(
    user: User, faux_wubook: FauxWubook, jour: date
) -> None:
    await ouvrir_restrictions(user, "Téléchargez les restrictions du Channel Manager pour les gérer ici.")
    assert faux_wubook.appels == []
    assert not element(user, "synchroniser").enabled

    user.find(marker="lire-wubook").click()
    await user.should_see("Lu sur le Channel Manager : 3 plans de restrictions", retries=50)
    await user.should_see("Identique au Channel Manager", retries=30)
    assert not element(user, "synchroniser").enabled

    plans = lister_plans_restriction()
    assert [plan.nom for plan in plans] == ["Restrictions standard", "Booking", "Semaine"]
    for nom in ("Restrictions standard", "Booking", "Semaine"):
        await user.should_see(nom)

    # Plan standard : aucun bouton modifier, supprimer ou restaurer.
    await user.should_see("Restrictions par défaut, au jour le jour.")
    for marque in ("modifier-plan-restriction", "supprimer-plan-restriction", "restaurer-plan-restriction"):
        await user.should_not_see(marker=marque)

    assert entetes(user) == [
        ["Double Classique", "ID 1001"],
        ["Single Classique", "ID 1003 · virtuelle"],
        ["Double Balcon", "ID 1002"],
        ["Single Balcon", "ID 1004 · virtuelle"],
    ]
    assert all(col["minWidth"] == 130 for col in calendrier(user).options["columnDefs"][1:])
    assert len(calendrier(user).options["rowData"]) == 10
    assert affiche(user, DOUBLE_CLASSIQUE, jour) == ("", [], "Aucune restriction")
    await user.should_see(
        "min 2 : séjour minimum de 2 nuits. arr. : seulement pour les arrivées de ce jour. "
        "Cliquez une case pour la modifier."
    )


async def test_wubook_injoignable(user: User, restrictions: FauxWubook) -> None:
    def refuser(methode: str) -> None:
        raise Refus(-1, "Authentication Failed")

    restrictions.avant_appel = refuser
    await ouvrir_restrictions(user)
    user.find(marker="lire-wubook").click()
    await user.should_see(marker="erreur-wubook", retries=50)
    assert element(user, "lire-wubook").enabled
    assert len(calendrier(user).options["rowData"]) == 10


async def test_une_erreur_inattendue_est_expliquee(
    user: User,
    restrictions: FauxWubook,
    jour: date,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from ma_receptionniste import restrictions_wubook

    await ouvrir_restrictions(user)

    def panne_interne(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(restrictions_wubook, "_enregistrer", panne_interne)
    user.find(marker="lire-wubook").click()
    await user.should_see("Vos restrictions sont intactes.", retries=50)
    assert element(user, "lire-wubook").enabled

    modifier_restrictions(plan_local(STANDARD), [chambre_locale(DOUBLE_CLASSIQUE)], jour, jour, {"ferme": True})
    await user.open(CHEMIN)
    await user.should_see("Synchroniser (1)", retries=50)
    user.find(marker="synchroniser").click()
    await user.should_see("Modifié ici (1)", retries=30)
    user.find(marker="synchro-envoyer-ici").click()
    await user.should_see("Vérifiez les différences qui restent.", retries=80)
    assert element(user, "synchro-envoyer-ici").enabled
    assert restrictions.restriction_du(STANDARD, DOUBLE_CLASSIQUE, jour)["closed"] == 0

    assert [erreur.name.rpartition(".")[2] for erreur in caplog.records if erreur.levelname == "ERROR"] == [
        "carte_synchro",
        "synchro_tarifs",
    ]
    caplog.clear()


async def test_une_lecture_ancienne_est_refaite_a_l_ouverture(user: User, restrictions: FauxWubook, jour: date) -> None:
    with get_session() as session:
        session.execute(sa.update(Hotel).values(wubook_restrictions_lues_le=sa.func.now() - timedelta(hours=1)))
        session.commit()
    restrictions.restrictions[STANDARD, DOUBLE_CLASSIQUE, jour] = {"min_stay": 3}
    await ouvrir_restrictions(user)
    await user.should_see("1 jour diffère du Channel Manager", retries=50)
    assert affiche(user, DOUBLE_CLASSIQUE, jour) == (
        "",
        ["tarif-wubook"],
        "Aucune restriction. Sur le Channel Manager : Séjour minimum : 3 nuits",
    )


# Saisie du calendrier


async def test_clic_case_puis_enregistrement_et_envoi(user: User, restrictions: FauxWubook, jour: date) -> None:
    await ouvrir_restrictions(user)
    demain = jour + timedelta(days=1)

    # Cliquer la colonne Date ne fait rien.
    cliquer_case(user, None, demain)
    await user.should_not_see(marker="dialogue-saisie-restrictions")

    # Cliquer une case ouvre le dialogue pré-rempli.
    cliquer_case(user, DOUBLE_CLASSIQUE, demain)
    await user.should_see(marker="dialogue-saisie-restrictions", retries=30)
    assert element(user, "restrictions-du").value == demain.isoformat()
    assert element(user, "restrictions-au").value == demain.isoformat()
    assert element(user, "restrictions-chambres").value == [chambre_locale(DOUBLE_CLASSIQUE)]
    assert element(user, "restriction-sejour_mini").value == 0
    assert element(user, "restriction-ferme").value is False

    # Un nombre non entier est refusé et laisse le dialogue ouvert.
    element(user, "restriction-sejour_mini").set_value(2.5)
    user.find(marker="valider-tarifs").click()
    await user.should_see("Indiquez un nombre entier de nuits", retries=30)
    await user.should_see(marker="dialogue-saisie-restrictions")

    # Enregistrement valide.
    element(user, "restriction-sejour_mini").set_value(2)
    element(user, "restriction-ferme").set_value(True)
    user.find(marker="valider-tarifs").click()
    await user.should_see("1 jour modifié", retries=30)
    await user.should_not_see(marker="dialogue-saisie-restrictions", retries=30)
    await user.should_see("Synchroniser (1)", retries=30)
    assert affiche(user, DOUBLE_CLASSIQUE, demain) == (
        "Fermé · min 2",
        ["tarif-ici", "restriction-fermee"],
        "Fermé à la vente, Séjour minimum : 2 nuits. Sur le Channel Manager : Aucune restriction",
    )
    assert restrictions.restriction_du(STANDARD, DOUBLE_CLASSIQUE, demain)["closed"] == 0

    # Envoi vers le Channel Manager.
    user.find(marker="synchroniser").click()
    await user.should_see("1 jour diffère du Channel Manager.", retries=30)
    await user.should_see("Restrictions standard · Double Classique · 1 nuit")
    await user.should_see("Channel Manager : Aucune restriction")
    await user.should_see("Ici : Fermé à la vente, Séjour minimum : 2 nuits")
    user.find(marker="synchro-envoyer-ici").click()
    await user.should_see("Changements envoyés au Channel Manager et vérifiés", retries=80)
    await user.should_not_see(marker="dialogue-synchro", retries=30)
    lu = restrictions.restriction_du(STANDARD, DOUBLE_CLASSIQUE, demain)
    assert (lu["closed"], lu["min_stay"]) == (1, 2)
    assert affiche(user, DOUBLE_CLASSIQUE, demain) == (
        "Fermé · min 2",
        ["restriction-fermee"],
        "Fermé à la vente, Séjour minimum : 2 nuits",
    )
    assert not element(user, "synchroniser").enabled


async def test_saisie_plusieurs_jours_avec_ne_pas_changer(user: User, restrictions: FauxWubook, jour: date) -> None:
    modifier_restrictions(plan_local(STANDARD), [chambre_locale(DOUBLE_CLASSIQUE)], jour, jour, {"sejour_mini": 2})
    await ouvrir_restrictions(user)

    user.find(marker="saisie-restrictions").click()
    await user.should_see(marker="dialogue-saisie-restrictions", retries=30)
    assert set(element(user, "restrictions-chambres").value) == {
        chambre_locale(c) for c in (DOUBLE_CLASSIQUE, DOUBLE_BALCON, SINGLE_CLASSIQUE, SINGLE_BALCON)
    }
    assert element(user, "restriction-sejour_mini").value is None
    assert element(user, "restriction-ferme").value is None
    assert element(user, "restriction-ferme_arrivee").value is None
    assert element(user, "restriction-ferme_depart").value is None

    # Rien de rempli : refusé et le dialogue reste ouvert.
    user.find(marker="valider-tarifs").click()
    await user.should_see("Choisissez au moins une restriction à modifier", retries=30)
    await user.should_see(marker="dialogue-saisie-restrictions")

    # On change seulement l'arrivée sur 3 jours pour Double Classique : le séjour mini du jour 0 reste intact.
    element(user, "restrictions-chambres").set_value([chambre_locale(DOUBLE_CLASSIQUE)])
    element(user, "restrictions-au").set_value((jour + timedelta(days=2)).isoformat())
    element(user, "restriction-ferme_arrivee").set_value(True)
    user.find(marker="valider-tarifs").click()
    await user.should_see("3 jours modifiés", retries=30)
    await user.should_not_see(marker="dialogue-saisie-restrictions", retries=30)

    await attendre(lambda: affiche(user, DOUBLE_CLASSIQUE, jour)[0] == "min 2 · pas d'arrivée")
    assert cellule(plan_local(STANDARD), DOUBLE_CLASSIQUE, jour).valeurs == Restrictions(
        sejour_mini=2, ferme_arrivee=True
    )
    assert cellule(plan_local(STANDARD), DOUBLE_CLASSIQUE, jour + timedelta(days=1)).valeurs == Restrictions(
        ferme_arrivee=True
    )
    assert cellule(plan_local(STANDARD), DOUBLE_BALCON, jour).valeurs == Restrictions()


async def test_changer_de_dates(user: User, restrictions: FauxWubook, jour: date) -> None:
    await ouvrir_restrictions(user)
    champ = element(user, "restrictions-debut")
    champ.set_value("0002-01-01")
    await user.should_not_see("Les restrictions sont gérées du")
    user.find(marker="restrictions-debut").trigger("blur")
    await user.should_see("Les restrictions sont gérées du", retries=30)
    assert champ.value == jour.isoformat()

    debut = jour + timedelta(days=4)
    champ.set_value(debut.isoformat())
    await attendre(lambda: [ligne["id"] for ligne in calendrier(user).options["rowData"]][:1] == [debut.isoformat()])
    assert len(calendrier(user).options["rowData"]) == 6


# Plans de restrictions : fixe, création, modification, suppression, restauration


async def test_plan_fixe(user: User, restrictions: FauxWubook) -> None:
    semaine = plan_local(SEMAINE)
    await ouvrir_restrictions(user)

    user.find(marker=f"onglet-{semaine}").click()
    await user.should_see("Les mêmes règles tous les jours et pour toutes les chambres.", retries=30)
    await user.should_see("Séjour minimum : 7 nuits", retries=30)
    await user.should_not_see(marker="calendrier-restrictions")
    await user.should_not_see(marker="saisie-restrictions")

    user.find(marker="modifier-regles-plan-fixe").click()
    await user.should_see(marker="dialogue-plan-restriction", retries=30)
    # Sans séjour maximum à l'arrivée existant, le champ est absent pour un plan fixe.
    await user.should_not_see(marker="restriction-sejour_maxi_arrivee")
    element(user, "restriction-sejour_mini").set_value(5)
    element(user, "restriction-ferme_arrivee").set_value(True)
    user.find(marker="valider-tarifs").click()
    await user.should_see("Plan modifié", retries=30)
    await user.should_see("Séjour minimum : 5 nuits, Arrivée interdite", retries=30)

    user.find(marker="synchroniser").click()
    await user.should_see("1 plan de restrictions diffère du Channel Manager.", retries=30)
    user.find(marker="synchro-envoyer-ici").click()
    await user.should_see("Changements envoyés au Channel Manager et vérifiés", retries=80)
    assert restrictions.plans_restrictions[SEMAINE]["rules"]["min_stay"] == 5
    assert restrictions.plans_restrictions[SEMAINE]["rules"]["closed_arrival"] == 1

    # Si un plan fixe porte déjà un séjour maximum à l'arrivée, le champ apparaît et sa modification reste refusée.
    with get_session() as session:
        plan = session.get_one(PlanRestriction, semaine)
        plan.regles = Restrictions(sejour_mini=5, sejour_maxi_arrivee=10).vers_json()
        session.commit()
    await user.open(CHEMIN)
    await user.should_see(marker=f"onglet-{semaine}", retries=50)
    user.find(marker=f"onglet-{semaine}").click()
    await user.should_see("Séjour maximum à l'arrivée : 10 nuits", retries=30)
    user.find(marker="modifier-regles-plan-fixe").click()
    await user.should_see(marker="restriction-sejour_maxi_arrivee", retries=30)
    assert element(user, "restriction-sejour_maxi_arrivee").value == 10
    element(user, "restriction-sejour_maxi_arrivee").set_value(12)
    user.find(marker="valider-tarifs").click()
    await user.should_see("Le Channel Manager ne garde pas le séjour maximum à l'arrivée dans un plan fixe", retries=30)
    await user.should_see(marker="dialogue-plan-restriction")


async def test_creer_modifier_supprimer_et_restaurer_un_plan(user: User, restrictions: FauxWubook, jour: date) -> None:
    await ouvrir_restrictions(user)

    # Création d'un plan journalier avec contrôle de doublon.
    user.find(marker="nouveau-plan-restriction").click()
    await user.should_see("Une valeur par chambre et par jour, dans un calendrier.", retries=30)
    user.find(marker="plan-nom").type("Booking")
    user.find(marker="valider-tarifs").click()
    await user.should_see("Un plan s'appelle déjà « Booking »", retries=30)
    await user.should_see(marker="dialogue-plan-restriction")
    element(user, "plan-nom").set_value("Été")
    user.find(marker="valider-tarifs").click()
    await user.should_see("Plan créé ici. Synchronisez pour le créer sur le Channel Manager.", retries=30)
    await user.should_see("À créer sur le Channel Manager", retries=30)
    await user.should_see("Une valeur par chambre et par jour.")

    # Suppression immédiate d'un plan jamais envoyé.
    user.find(marker="supprimer-plan-restriction").click()
    await user.should_see(
        "Le plan n'a jamais été envoyé au Channel Manager : il disparaît tout de suite, avec ses restrictions.",
        retries=30,
    )
    user.find(marker="valider-tarifs").click()
    await user.should_see("Plan supprimé", retries=30)

    # Création d'un plan fixe.
    user.find(marker="nouveau-plan-restriction").click()
    user.find(marker="plan-nom").type("Mini 3")
    element(user, "plan-type").set_value(TypePlanRestriction.fixe.value)
    await user.should_see("Les mêmes règles tous les jours et pour toutes les chambres.", retries=30)
    await user.should_not_see(marker="restriction-sejour_maxi_arrivee")
    element(user, "restriction-sejour_mini").set_value(3)
    user.find(marker="valider-tarifs").click()
    await user.should_see("Séjour minimum : 3 nuits", retries=30)

    # Modification et suppression d'un plan journalier existant sur le Channel Manager.
    booking = plan_local(BOOKING)
    user.find(marker=f"onglet-{booking}").click()
    await attendre(lambda: element(user, "plan-courant").text == "Booking")
    user.find(marker="modifier-plan-restriction").click()
    element(user, "plan-nom").set_value("Booking.com")
    user.find(marker="valider-tarifs").click()
    await user.should_see("Plan modifié", retries=30)

    user.find(marker="supprimer-plan-restriction").click()
    user.find(marker="valider-tarifs").click()
    await user.should_see("Le plan sera supprimé du Channel Manager à la synchronisation", retries=30)
    user.find(marker=f"onglet-{booking}").click()
    await user.should_see("À supprimer du Channel Manager", retries=30)
    # Un plan à supprimer grise le bouton et n'ouvre rien au clic sur une case.
    assert not element(user, "saisie-restrictions").enabled
    cliquer_case(user, DOUBLE_CLASSIQUE, jour)
    await user.should_not_see(marker="dialogue-saisie-restrictions")

    # Restauration.
    user.find(marker="restaurer-plan-restriction").click()
    await user.should_see("Plan restauré", retries=30)
    assert element(user, "saisie-restrictions").enabled
    statuts = {plan.nom: plan.statut for plan in lister_plans_restriction()}
    assert statuts == {
        "Restrictions standard": StatutPlan.synchronise,
        "Booking.com": StatutPlan.modifie,
        "Mini 3": StatutPlan.a_creer,
        "Semaine": StatutPlan.synchronise,
    }

    # Synchronisation des plans créés et modifiés.
    user.find(marker="synchroniser").click()
    await user.should_see("2 plans de restrictions diffèrent du Channel Manager.", retries=30)
    user.find(marker="synchro-envoyer-ici").click()
    await user.should_see("Changements envoyés au Channel Manager et vérifiés", retries=80)
    await user.should_not_see(marker="dialogue-synchro", retries=30)
    noms = {plan["name"]: plan for plan in restrictions.plans_restrictions.values()}
    assert "Booking.com" in noms
    assert noms["Mini 3"]["rules"]["min_stay"] == 3


# Synchronisation et stabilité de l'écran


async def test_chaque_origine_se_regle_a_part(user: User, restrictions: FauxWubook, jour: date) -> None:
    standard = plan_local(STANDARD)
    modifier_restrictions(standard, [chambre_locale(DOUBLE_CLASSIQUE)], jour, jour, {"sejour_mini": 2})
    modifier_restrictions(standard, [chambre_locale(DOUBLE_BALCON)], jour, jour, {"sejour_mini": 3})
    restrictions.restrictions[STANDARD, DOUBLE_BALCON, jour] = {"min_stay": 4}
    restrictions.restrictions[STANDARD, SINGLE_BALCON, jour] = {"closed": 1}
    lire_restrictions()
    await ouvrir_restrictions(user)

    user.find(marker="synchroniser").click()
    for titre in ("Modifié ici (1)", "Modifié sur le Channel Manager (1)", "Modifié des deux côtés (1)"):
        await user.should_see(titre, retries=30)
    user.find(marker="synchro-envoyer-ici").click()
    await user.should_not_see("Modifié ici (1)", retries=80)
    assert differences() == [("deux", "Double Balcon"), ("wubook", "Single Balcon")]
    assert restrictions.restriction_du(STANDARD, DOUBLE_CLASSIQUE, jour)["min_stay"] == 2

    user.find(marker="synchro-telecharger-wubook").click()
    await user.should_not_see("Modifié sur le Channel Manager (1)", retries=80)
    assert cellule(standard, SINGLE_BALCON, jour).valeurs == Restrictions(ferme=True)

    user.find(marker="synchro-envoyer-deux").click()
    await user.should_not_see(marker="dialogue-synchro", retries=80)
    assert restrictions.restriction_du(STANDARD, DOUBLE_BALCON, jour)["min_stay"] == 3
    assert len(comparer_restrictions()) == 0


async def test_changement_non_retenu_affiche_un_avertissement(user: User, restrictions: FauxWubook, jour: date) -> None:
    modifier_restrictions(plan_local(STANDARD), [chambre_locale(DOUBLE_CLASSIQUE)], jour, jour, {"sejour_mini": 2})
    restrictions._api_rplan_update_rplan_values = lambda rpid, dfrom, values: "Ok"  # type: ignore[assignment]
    await ouvrir_restrictions(user)

    user.find(marker="synchroniser").click()
    await user.should_see("Modifié ici (1)", retries=30)
    user.find(marker="synchro-envoyer-ici").click()
    await user.should_see(
        "Le Channel Manager n'a pas gardé 1 changement envoyé. Sa valeur est affichée ci-dessous.",
        retries=80,
    )


async def test_hors_production_seul_le_telechargement_est_possible(
    user: User, faux_wubook: FauxWubook, jour: date
) -> None:
    lire_restrictions()
    modifier_restrictions(plan_local(STANDARD), [chambre_locale(DOUBLE_CLASSIQUE)], jour, jour, {"ferme": True})
    await ouvrir_restrictions(user)

    user.find(marker="synchroniser").click()
    await user.should_see(marker="synchro-envoi-interdit", retries=30)
    assert not element(user, "synchro-envoyer-ici").enabled
    user.find(marker="synchro-telecharger-ici").click()
    await user.should_see("Valeurs du Channel Manager reprises", retries=50)
    await user.should_not_see(marker="dialogue-synchro", retries=30)
    assert affiche(user, DOUBLE_CLASSIQUE, jour) == ("", [], "Aucune restriction")


async def test_onglets_comptent_ecarts_et_modification_garde_les_composants(
    user: User, restrictions: FauxWubook, jour: date
) -> None:
    enregistrer_config_wubook_hotel(lcode="123456", sync_horizon_jours=30)
    lire_restrictions()
    toutes = [chambre_locale(c) for c in (DOUBLE_CLASSIQUE, DOUBLE_BALCON, SINGLE_CLASSIQUE, SINGLE_BALCON)]
    modifier_restrictions(plan_local(BOOKING), toutes, jour, jour + timedelta(days=29), {"sejour_mini": 2})
    await ouvrir_restrictions(user)

    standard_badge = f"ecarts-{plan_local(STANDARD)}"
    booking_badge = f"ecarts-{plan_local(BOOKING)}"
    assert element(user, booking_badge).text == "99+"
    await user.should_not_see(marker=standard_badge)

    marques = (
        "lire-wubook",
        "synchroniser",
        "calendrier-restrictions",
        "restrictions-debut",
        "saisie-restrictions",
        f"onglet-{plan_local(BOOKING)}",
    )
    avant = [element(user, marque) for marque in marques]

    cliquer_case(user, DOUBLE_CLASSIQUE, jour)
    await user.should_see(marker="dialogue-saisie-restrictions", retries=30)
    element(user, "restriction-sejour_mini").set_value(2)
    user.find(marker="valider-tarifs").click()
    await user.should_see(marker=standard_badge, retries=30)
    assert element(user, standard_badge).text == "1"
    # Ni le tableau ni les commandes n'ont été recréés : la position de défilement est conservée.
    assert [element(user, marque) for marque in marques] == avant
