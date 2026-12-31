"""Tests UI de la page « Plans tarifaires » dans les Paramètres."""

from datetime import date, timedelta

import pytest
import sqlalchemy as sa
from faux_wubook import AGENCES, DOUBLE_BALCON, DOUBLE_CLASSIQUE, NON_REMBOURSABLE, PARITE, FauxWubook, Refus
from nicegui import ui
from nicegui.testing import User
from test_tarifs import chambre_locale, plan_local
from test_tarifs_ui import attendre, element

from ma_receptionniste.administration import definir_liaison_wubook
from ma_receptionniste.auth import register_user
from ma_receptionniste.db import get_session
from ma_receptionniste.facturation import aujourd_hui_hotel
from ma_receptionniste.models import Hotel, LiaisonWubook, TypePlanTarifaire
from ma_receptionniste.tarifs import StatutPlan, lister_plans, modifier_plan, modifier_prix
from ma_receptionniste.tarifs_wubook import comparer, lire_wubook

CHEMIN = "/parametres/plans-tarifaires"
CHEMIN_TARIFS = "/tarifs"

pytestmark = pytest.mark.usefixtures("notify_realiste")


@pytest.fixture
def jour() -> date:
    return aujourd_hui_hotel()


@pytest.fixture
def tarifs(faux_wubook: FauxWubook, monkeypatch: pytest.MonkeyPatch) -> FauxWubook:
    """Tarifs déjà téléchargés une fois, sur une instance autorisée à écrire sur WuBook."""
    monkeypatch.setenv("APP_ENV", "prod")
    lire_wubook()
    return faux_wubook


async def ouvrir_plans_tarifaires(user: User, attendu: str = "Plans tarifaires") -> None:
    with get_session() as session:
        register_user(session, "plans@hotel-panorama.fr", "Camille", "panorama-plans")
    await user.open("/login")
    user.find("Email").type("plans@hotel-panorama.fr")
    user.find("Mot de passe").type("panorama-plans")
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)
    await user.open(CHEMIN)
    await user.should_see(attendu, retries=50)


# Premiers pas et liaison


async def test_hotel_non_relie_a_wubook(user: User, base) -> None:
    await ouvrir_plans_tarifaires(user, "L'hôtel n'est pas encore relié au Channel Manager.")
    await user.should_see("Renseigner le code établissement et la clé API")
    assert not element(user, "lire-wubook").enabled
    assert not element(user, "synchroniser").enabled
    await user.should_not_see(marker="nouveau-plan")


async def test_hotel_sans_liaison(user: User, hotel_defaut_id: int) -> None:
    definir_liaison_wubook(hotel_defaut_id, LiaisonWubook.aucune, verifier_droits=False)
    await ouvrir_plans_tarifaires(user, "L'hôtel n'est pas relié au Channel Manager.")
    await user.should_not_see("Renseigner le code établissement et la clé API")
    await user.should_not_see("Télécharger depuis le Channel Manager")
    await user.should_not_see(marker="lire-wubook")
    await user.should_not_see(marker="nouveau-plan")


async def test_premier_telechargement_et_parite_sans_bouton(user: User, faux_wubook: FauxWubook) -> None:
    await ouvrir_plans_tarifaires(
        user, "Téléchargez les chambres et les plans tarifaires du Channel Manager pour les gérer ici."
    )
    assert faux_wubook.appels == []
    assert not element(user, "synchroniser").enabled

    user.find(marker="lire-wubook").click()
    await user.should_see(
        "Lu sur le Channel Manager : 2 chambres réelles, 2 chambres virtuelles et 3 plans tarifaires",
        retries=50,
    )
    await user.should_see("Identique au Channel Manager", retries=30)
    assert not element(user, "synchroniser").enabled

    # Lien vers la page Tarifs dans la phrase explicative.
    liens_tarifs = [
        lien
        for lien in user.find(ui.link).elements
        if lien.props.get("href") == CHEMIN_TARIFS and lien.text == "Tarifs"
    ]
    assert liens_tarifs

    # Tous les plans sont affichés dans l'ordre de lister_plans().
    plans = lister_plans()
    assert [plan.nom for plan in plans] == ["Parité Channel Manager", "Non remboursable", "Agences"]
    for plan in plans:
        await user.should_see(marker=f"plan-{plan.id}")

    parite_id, non_remb_id, agences_id = (plan.id for plan in plans)
    with user.scope(marker=f"plan-{parite_id}"):
        await user.should_see("Parité Channel Manager")
        await user.should_see("ID 0")
        await user.should_see("Journalier")
    # Parité sans bouton modifier, supprimer ou restaurer.
    for marque in (f"modifier-plan-{parite_id}", f"supprimer-plan-{parite_id}", f"restaurer-plan-{parite_id}"):
        await user.should_not_see(marker=marque)

    with user.scope(marker=f"plan-{non_remb_id}"):
        await user.should_see("Non remboursable")
        await user.should_see("ID 11")
        await user.should_see("Virtuel")
        await user.should_see("Parité Channel Manager -10\u00a0%")
        await user.should_see(marker=f"modifier-plan-{non_remb_id}")
        await user.should_see(marker=f"supprimer-plan-{non_remb_id}")

    with user.scope(marker=f"plan-{agences_id}"):
        await user.should_see("Agences")
        await user.should_see("ID 12")
        await user.should_see("Journalier")
        await user.should_see(marker=f"modifier-plan-{agences_id}")
        await user.should_see(marker=f"supprimer-plan-{agences_id}")


# Gestion locale des plans


async def test_creer_modifier_supprimer_et_restaurer_un_plan(user: User, tarifs: FauxWubook) -> None:
    await ouvrir_plans_tarifaires(user, "Parité Channel Manager")

    # Création virtuelle (avec validation puis succès).
    user.find(marker="nouveau-plan").click()
    user.find(marker="plan-nom").type("Agences")
    user.find(marker="plan-variation").type("-15 %")
    user.find(marker="valider-tarifs").click()
    await user.should_see("Un plan s'appelle déjà « Agences »", retries=30)
    element(user, "plan-nom").set_value("Long séjour")
    user.find(marker="valider-tarifs").click()
    await user.should_see("Plan créé ici. Synchronisez pour le créer sur le Channel Manager.", retries=30)
    await user.should_see("Long séjour", retries=30)
    await user.should_see("Parité Channel Manager -15\u00a0%")
    await user.should_see("À créer sur le Channel Manager")

    # Création journalière puis suppression immédiate (jamais envoyé).
    user.find(marker="nouveau-plan").click()
    user.find(marker="plan-nom").type("Groupes")
    element(user, "plan-type").set_value(TypePlanTarifaire.journalier.value)
    await user.should_not_see(marker="plan-variation")
    element(user, "plan-source").set_value(plan_local(AGENCES))
    user.find(marker="valider-tarifs").click()
    await user.should_not_see(marker="dialogue-plan", retries=30)
    await attendre(lambda: any(plan.nom == "Groupes" for plan in lister_plans()))
    groupes_id = next(plan.id for plan in lister_plans() if plan.nom == "Groupes")
    await user.should_see(marker=f"plan-{groupes_id}", retries=30)
    user.find(marker=f"supprimer-plan-{groupes_id}").click()
    await user.should_see("Le plan n'a jamais été envoyé au Channel Manager")
    user.find(marker="valider-tarifs").click()
    await user.should_see("Plan supprimé", retries=30)
    await user.should_not_see(marker=f"plan-{groupes_id}", retries=30)

    # Modification d'un plan virtuel existant.
    nr_id = plan_local(NON_REMBOURSABLE)
    user.find(marker=f"modifier-plan-{nr_id}").click()
    assert element(user, "plan-variation").value == "-10\u00a0%"
    element(user, "plan-nom").set_value("Non remb.")
    element(user, "plan-variation").set_value("-12 %")
    user.find(marker="valider-tarifs").click()
    await user.should_see("Plan modifié", retries=30)
    with user.scope(marker=f"plan-{nr_id}"):
        await user.should_see("Non remb.", retries=30)
        await user.should_see("Parité Channel Manager -12\u00a0%")
        await user.should_see("Modifié")

    # Suppression d'un plan déjà sur WuBook -> marqué à supprimer, bouton Restaurer.
    user.find(marker=f"supprimer-plan-{nr_id}").click()
    user.find(marker="valider-tarifs").click()
    await user.should_see("Le plan sera supprimé du Channel Manager à la synchronisation", retries=30)
    await user.should_see("À supprimer du Channel Manager", retries=30)
    await user.should_see(marker=f"restaurer-plan-{nr_id}")
    await user.should_not_see(marker=f"modifier-plan-{nr_id}")
    await user.should_not_see(marker=f"supprimer-plan-{nr_id}")

    # Restauration.
    user.find(marker=f"restaurer-plan-{nr_id}").click()
    await user.should_see("Plan restauré", retries=30)
    await user.should_see(marker=f"modifier-plan-{nr_id}", retries=30)
    await user.should_see(marker=f"supprimer-plan-{nr_id}")
    await user.should_not_see(marker=f"restaurer-plan-{nr_id}")
    statuts = {plan.nom: plan.statut for plan in lister_plans()}
    assert statuts == {
        "Parité Channel Manager": StatutPlan.synchronise,
        "Long séjour": StatutPlan.a_creer,
        "Non remb.": StatutPlan.modifie,
        "Agences": StatutPlan.synchronise,
    }


# Synchronisation


async def test_lecture_ancienne_refaite_a_l_ouverture(user: User, tarifs: FauxWubook) -> None:
    with get_session() as session:
        session.execute(sa.update(Hotel).values(wubook_tarifs_lus_le=sa.func.now() - timedelta(hours=1)))
        session.commit()
    tarifs.plans[AGENCES]["name"] = "Agences Web"
    await ouvrir_plans_tarifaires(user, "Parité Channel Manager")
    await user.should_see("1 plan tarifaire diffère du Channel Manager", retries=50)
    await user.should_see("Synchroniser (1)", retries=30)


async def test_prix_modifie_ici_n_apparait_pas_dans_les_differences(user: User, tarifs: FauxWubook, jour: date) -> None:
    modifier_prix(plan_local(PARITE), [chambre_locale(DOUBLE_CLASSIQUE)], jour, jour, "95")
    assert len(comparer()) == 1
    assert len(comparer().plans_seuls()) == 0

    await ouvrir_plans_tarifaires(user, "Identique au Channel Manager")
    assert not element(user, "synchroniser").enabled


async def test_envoi_nouveau_plan_journalier_avec_ses_prix(user: User, tarifs: FauxWubook, jour: date) -> None:
    prix_attendu = tarifs.prix_du(AGENCES, DOUBLE_CLASSIQUE, jour)
    await ouvrir_plans_tarifaires(user, "Parité Channel Manager")

    user.find(marker="nouveau-plan").click()
    user.find(marker="plan-nom").type("Groupes")
    element(user, "plan-type").set_value(TypePlanTarifaire.journalier.value)
    element(user, "plan-source").set_value(plan_local(AGENCES))
    user.find(marker="valider-tarifs").click()
    await user.should_see("Synchroniser (1)", retries=30)

    user.find(marker="synchroniser").click()
    await user.should_see("1 plan tarifaire diffère du Channel Manager.", retries=30)
    await user.should_see("Groupes · Nouveau plan")
    user.find(marker="synchro-envoyer-ici").click()
    await user.should_see("Changements envoyés au Channel Manager et vérifiés", retries=80)
    await user.should_not_see(marker="dialogue-synchro", retries=30)
    await user.should_see("Identique au Channel Manager", retries=30)

    [nouveau_wubook_id] = [plan_id for plan_id, plan in tarifs.plans.items() if plan["name"] == "Groupes"]
    assert tarifs.prix_du(nouveau_wubook_id, DOUBLE_CLASSIQUE, jour) == prix_attendu


async def test_telechargement_nom_change_sur_le_serveur(user: User, tarifs: FauxWubook) -> None:
    tarifs.plans[AGENCES]["name"] = "Agences Pro"
    await ouvrir_plans_tarifaires(user, "Parité Channel Manager")

    user.find(marker="lire-wubook").click()
    await user.should_see("1 plan tarifaire diffère du Channel Manager", retries=50)
    user.find(marker="synchroniser").click()
    await user.should_see("Modifié sur le Channel Manager (1)", retries=30)
    await user.should_see("Channel Manager : Agences Pro")
    user.find(marker="synchro-telecharger-wubook").click()
    await user.should_see("Valeurs du Channel Manager reprises", retries=50)
    await user.should_not_see(marker="dialogue-synchro", retries=30)
    await user.should_see("Agences Pro", retries=30)
    await user.should_see("Identique au Channel Manager", retries=30)


async def test_hors_production_envoi_impossible(user: User, faux_wubook: FauxWubook) -> None:
    lire_wubook()
    modifier_plan(plan_local(AGENCES), nom="Agences Local")
    await ouvrir_plans_tarifaires(user, "Agences Local")

    user.find(marker="synchroniser").click()
    await user.should_see(marker="synchro-envoi-interdit", retries=30)
    assert not element(user, "synchro-envoyer-ici").enabled
    user.find(marker="synchro-telecharger-ici").click()
    await user.should_see("Valeurs du Channel Manager reprises", retries=50)
    await user.should_not_see(marker="dialogue-synchro", retries=30)
    await attendre(lambda: any(plan.nom == "Agences" for plan in lister_plans()))
    await user.should_see("Agences", retries=30)


async def test_erreur_de_lecture_affichee(
    user: User, tarifs: FauxWubook, jour: date, caplog: pytest.LogCaptureFixture
) -> None:
    def refuser(methode: str) -> None:
        raise Refus(-1, "Authentication Failed")

    tarifs.avant_appel = refuser
    await ouvrir_plans_tarifaires(user, "Parité Channel Manager")
    user.find(marker="lire-wubook").click()
    await user.should_see(marker="erreur-wubook", retries=50)
    assert element(user, "lire-wubook").enabled
    await user.should_see("Parité Channel Manager")

    tarifs.avant_appel = lambda methode: None
    # Un prix aberrant, trop grand pour la base, déclenche une erreur inattendue.
    tarifs.prix[PARITE, DOUBLE_BALCON, jour] = 99_999_999.0
    user.find(marker="lire-wubook").click()
    await user.should_see("Vos plans tarifaires sont intacts.", retries=50)
    assert element(user, "lire-wubook").enabled
    assert [erreur.name.rpartition(".")[2] for erreur in caplog.records if erreur.levelname == "ERROR"] == [
        "carte_synchro"
    ]
    caplog.clear()
