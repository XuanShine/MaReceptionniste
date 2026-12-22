from datetime import timedelta

from nicegui import ui
from nicegui.testing import User

from ma_receptionniste.auth import register_user
from ma_receptionniste.db import get_session
from ma_receptionniste.facturation import aujourd_hui_hotel
from ma_receptionniste.models import TypeTache
from ma_receptionniste.taches import creer_tache, lister_taches, taches_du_jour


async def _ouvrir_dashboard(user: User) -> None:
    with get_session() as session:
        register_user(session, "taches@hotel-panorama.fr", "Camille", "panorama-taches")
    await user.open("/login")
    user.find("Email").type("taches@hotel-panorama.fr")
    user.find("Mot de passe").type("panorama-taches")
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)
    await user.open("/dashboard")
    await user.should_see("À faire", retries=20)


def _element(user: User, marque: str):
    [element] = user.find(marker=marque).elements
    return element


async def test_ajouter_puis_cocher_une_ponctuelle_et_une_reguliere(user: User, base) -> None:
    await _ouvrir_dashboard(user)
    await user.should_see("Aucune tâche pour cette journée.")

    user.find(marker="ajouter-tache").click()
    await user.should_see("Nouvelle tâche")
    await user.should_not_see("Jours concernés")
    user.find(marker="enregistrer-tache").click()
    await user.should_see("Renseignez la tâche à faire")
    user.find(marker="tache-libelle").type("Appeler le plombier")
    user.find(marker="enregistrer-tache").click()
    await user.should_see("Tâche ajoutée")
    await user.should_see("0/1")

    user.find(marker="ajouter-tache").click()
    _element(user, "tache-type").set_value(TypeTache.reguliere.value)
    await user.should_see("Jours concernés")
    user.find(marker="tache-libelle").type("Fermer la caisse")
    user.find(marker="enregistrer-tache").click()
    await user.should_see("0/2")

    reguliere, ponctuelle = lister_taches()
    assert (reguliere["libelle"], reguliere["jours_semaine"]) == ("Fermer la caisse", list(range(7)))
    assert (ponctuelle["libelle"], ponctuelle["type_tache"]) == ("Appeler le plombier", TypeTache.ponctuelle)

    # Deux clics à la suite : aucun n'est perdu.
    user.find(marker=f"tache-{reguliere['id']}").click()
    user.find(marker=f"tache-{ponctuelle['id']}").click()
    await user.should_see("2/2", retries=20)
    await user.should_see("Fait par Camille")
    assert taches_du_jour()["nb_faites"] == 2

    user.find(marker=f"tache-{ponctuelle['id']}").click()
    await user.should_see("1/2", retries=20)
    assert taches_du_jour()["nb_faites"] == 1


async def test_retard_gestion_modification_et_suppression(user: User, base) -> None:
    aujourd_hui = aujourd_hui_hotel()
    retard = creer_tache(
        "Relancer le fournisseur", type_tache=TypeTache.ponctuelle, date_debut=aujourd_hui - timedelta(days=2)
    )
    reguliere = creer_tache(
        "Sortir les poubelles",
        type_tache=TypeTache.reguliere,
        date_debut=aujourd_hui,
        jours_semaine=[(aujourd_hui.weekday() + 1) % 7],
    )
    await _ouvrir_dashboard(user)
    from ma_receptionniste.pages.composants.taches import libelle_jours

    assert libelle_jours([0, 1, 2, 3, 4, 5, 6]) == "Tous les jours"
    assert libelle_jours([0, 1, 2, 3, 4]) == "Du lundi au vendredi"
    assert libelle_jours([0, 3]) == "Lundi, jeudi"

    await user.should_see("En retard")
    await user.should_not_see("Sortir les poubelles")

    # Le lendemain, la régulière apparaît sans pouvoir être cochée d'avance.
    user.find(marker="jour-demain").click()
    await user.should_see("Sortir les poubelles", retries=20)
    case = _element(user, f"tache-{reguliere}")
    assert isinstance(case, ui.checkbox) and not case.enabled
    user.find(marker="jour-aujourdhui").click()
    await user.should_see("Relancer le fournisseur", retries=20)

    user.find(marker="gerer-taches").click()
    await user.should_see(marker=f"modifier-tache-{reguliere}", retries=20)
    user.find(marker=f"modifier-tache-{reguliere}").click()
    await user.should_see("Modifier la tâche")
    assert _element(user, "tache-libelle").value == "Sortir les poubelles"
    assert not _element(user, "tache-type").enabled
    for jour in range(7):
        _element(user, f"tache-jour-{jour}").set_value(True)
    user.find(marker="enregistrer-tache").click()
    await user.should_see("Tâche modifiée")
    await user.should_see("0/2", retries=20)

    user.find(marker=f"supprimer-tache-{retard}").click()
    await user.should_see("Supprimer la tâche ?")
    user.find(marker="confirmer-suppression-tache").click()
    await user.should_see("Tâche supprimée")
    await user.should_see("0/1", retries=20)
    assert [tache["id"] for tache in lister_taches()] == [reguliere]
