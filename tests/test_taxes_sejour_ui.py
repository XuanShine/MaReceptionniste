"""Tests UI NiceGUI de la gestion des taxes de séjour (Paramètres et Fiche séjour)."""

from datetime import date, timedelta

from nicegui import ui
from nicegui.testing import User

from ma_receptionniste.auth import register_user
from ma_receptionniste.consultations import fiche_sejour
from ma_receptionniste.db import get_session
from ma_receptionniste.models import ModeCalculTaxeSejour, StatutCollecteTaxe
from ma_receptionniste.saisie import ajouter_sejour, creer_chambre, creer_client, creer_reservation
from ma_receptionniste.taxes_sejour import creer_taxe_sejour, lister_taxes_sejour
from tests.conftest import url_reservation

EMAIL = "taxes-ui@hotel-panorama.fr"
MOT_DE_PASSE = "panorama-taxes"


def _champ(user: User, marker: str):
    return next(iter(user.find(marker=marker).elements))


async def _connecter(user: User) -> None:
    with get_session() as session:
        register_user(session, EMAIL, "Réception", MOT_DE_PASSE)
    await user.open("/login")
    user.find("Email").type(EMAIL)
    user.find("Mot de passe").type(MOT_DE_PASSE)
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)


async def test_ui_parametres_taxes_sejour(base, user: User) -> None:
    await _connecter(user)
    await user.open("/parametres/taxe-sejour")
    await user.should_see("Taxes de séjour configurées")
    await user.should_see("Taxe de séjour")
    await user.should_see("par adulte et par nuit")

    defaut_id = lister_taxes_sejour()[0]["id"]
    user.find(marker=f"modifier-taxe-sejour-{defaut_id}").click()
    _champ(user, "fin-edition-taxe-sejour").set_value("2026-12-31")
    user.find(marker="enregistrer-edition-taxe-sejour").click()
    await user.should_see("Taxe de séjour modifiée")

    _champ(user, "nom-nouvelle-taxe-sejour").set_value("Taxe 2027")
    _champ(user, "prix-nouvelle-taxe-sejour").set_value(3.2)
    _champ(user, "mode-nouvelle-taxe-sejour").set_value(ModeCalculTaxeSejour.par_personne_et_nuit.value)
    _champ(user, "debut-nouvelle-taxe-sejour").set_value("2027-01-01")
    _champ(user, "defaut-nouvelle-taxe-sejour").set_value(True)
    user.find(marker="creer-taxe-sejour").click()
    await user.should_see("Taxe de séjour ajoutée")
    await user.should_see("Taxe 2027")
    await user.should_see("par personne et par nuit")

    t2027 = next(t for t in lister_taxes_sejour() if t["nom"] == "Taxe 2027")
    user.find(marker=f"actif-taxe-sejour-{t2027['id']}").click()
    await user.should_see("Taxe de séjour désactivée")
    assert next(t for t in lister_taxes_sejour() if t["id"] == t2027["id"])["actif"] is False

    user.find(marker=f"supprimer-taxe-sejour-{t2027['id']}").click()
    user.find(marker="confirmer-suppression-taxe-sejour").click()
    await user.should_see("Taxe de séjour supprimée")
    assert all(t["nom"] != "Taxe 2027" for t in lister_taxes_sejour())


async def test_ui_fiche_dialogue_taxes_sejour(base, user: User) -> None:
    sup_id = creer_taxe_sejour("Taxe additionnelle", 150, mode_calcul=ModeCalculTaxeSejour.forfait_sejour)
    ch_id = creer_chambre("101", 1)
    res_id = creer_reservation(creer_client("Bernard"))
    debut = date.today()
    sejour_id = ajouter_sejour(
        res_id, ch_id, debut, debut + timedelta(days=2), adultes=1, enfants=0, prix_nuit_centimes=10000
    )

    await _connecter(user)
    await user.open(url_reservation(res_id))
    await user.should_see("204,00")

    user.find(marker=f"taxes-sejour-{sejour_id}").click()
    await user.should_see("Taxes de séjour · chambre 101")

    tid = fiche_sejour(res_id)["lignes"][0]["taxes_sejour"][0]["id"]
    _champ(user, f"statut-taxe-fiche-{tid}").set_value(StatutCollecteTaxe.exoneree.value)
    _champ(user, f"motif-taxe-fiche-{tid}").set_value("Déplacement professionnel")
    user.find(marker=f"enregistrer-taxe-fiche-{tid}").click()
    await user.should_see(kind=ui.badge, content="Exonérée")
    assert fiche_sejour(res_id)["totaux"].taxe_sejour == 0
    assert fiche_sejour(res_id)["totaux"].total == 20000

    # Ajouter la taxe additionnelle
    _champ(user, "select-ajout-taxe-sejour").set_value(sup_id)
    user.find(marker="ajouter-taxe-fiche").click()
    await user.should_see("Taxe de séjour ajoutée")
    await user.should_see("201,50")
    assert fiche_sejour(res_id)["totaux"].taxe_sejour == 150

    # Passer la première ligne en collectée OTA
    _champ(user, f"statut-taxe-fiche-{tid}").set_value(StatutCollecteTaxe.collectee_ota.value)
    user.find(marker=f"enregistrer-taxe-fiche-{tid}").click()
    await user.should_see(kind=ui.badge, content="OTA")
    assert fiche_sejour(res_id)["lignes"][0]["taxes_sejour"][0]["statut_collecte"] is StatutCollecteTaxe.collectee_ota

    # Recalculer par défaut -> rétablit la taxe par défaut à 4,00 €
    user.find(marker="resynchroniser-taxes-sejour").click()
    await user.should_see("Taxe de séjour recalculée")
    await user.should_see("204,00")
    assert fiche_sejour(res_id)["totaux"].taxe_sejour == 400
    assert fiche_sejour(res_id)["totaux"].total == 20400
