import asyncio
from datetime import date, timedelta

from nicegui import ui
from nicegui.testing import User
from sqlmodel import Session

from ma_receptionniste.auth import register_user
from ma_receptionniste.consultations import fiche_sejour
from ma_receptionniste.etiquettes import ajouter_etiquette_sejour, creer_etiquette, lister_etiquettes
from ma_receptionniste.models import Sejour
from ma_receptionniste.saisie import ajouter_sejour, creer_chambre, creer_client, creer_reservation, creer_type_chambre
from tests.conftest import url_reservation

EMAIL = "etiquettes-ui@hotel-panorama.fr"
MOT_DE_PASSE = "panorama-etiquettes"
CHEMIN_ETIQUETTES = "/parametres/etiquettes"


def _champ(user: User, marker: str):
    return next(iter(user.find(marker=marker).elements))


async def _ouvrir(user: User, base) -> int:
    with Session(base) as session:
        compte = register_user(session, EMAIL, "Réception", MOT_DE_PASSE)
        user_id = compte.id
    await user.open("/login")
    user.find("Email").type(EMAIL)
    user.find("Mot de passe").type(MOT_DE_PASSE)
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)
    return user_id


async def test_parametres_etiquettes_crud_et_suppression_avec_confirmation(user: User, base) -> None:
    await _ouvrir(user, base)
    hrefs = {lien.props.get("href") for lien in user.find(ui.link).elements}
    assert CHEMIN_ETIQUETTES in hrefs
    await user.should_see("Étiquettes")

    await user.open(CHEMIN_ETIQUETTES)
    await user.should_see("Nouvelle étiquette", retries=20)
    await user.should_see("Aucune étiquette. Créez la première avec le formulaire ci-dessus.")

    user.find(marker="creer-etiquette").click()
    await user.should_see("Le nom de l'étiquette est obligatoire")

    _champ(user, "nom-nouvelle-etiquette").set_value("VIP")
    _champ(user, "couleur-nouvelle-etiquette").set_value("#f59e0b")
    user.find(marker="creer-etiquette").click()
    await user.should_see("Étiquette ajoutée")

    etiquettes = lister_etiquettes()
    assert len(etiquettes) == 1
    etiquette_id = etiquettes[0]["id"]
    await user.should_see(marker=f"ligne-etiquette-{etiquette_id}")
    await user.should_see("#f59e0b")
    await user.should_see("Aucun séjour")

    user.find(marker=f"modifier-etiquette-{etiquette_id}").click()
    with user.scope(kind=ui.dialog, marker="dialogue-modifier-etiquette") as dialogue:
        assert dialogue.value
        _champ(user, "nom-edition-etiquette").set_value("VIP Prioritaire")
        _champ(user, "couleur-edition-etiquette").set_value("#1d4ed8")
        user.find(marker="enregistrer-edition-etiquette").click()
    await user.should_see("Étiquette modifiée")
    await user.should_see("VIP Prioritaire")
    await user.should_see("#1d4ed8")

    chambre = creer_chambre("101", 1)
    reservation = creer_reservation(creer_client("Client VIP"))
    jour = date.today()
    sejour_id = ajouter_sejour(reservation, chambre, jour, jour + timedelta(days=2))
    ajouter_etiquette_sejour(sejour_id, etiquette_id)

    await user.open(CHEMIN_ETIQUETTES)
    await user.should_see("1 séjour", retries=20)

    user.find(marker=f"supprimer-etiquette-{etiquette_id}").click()
    with user.scope(kind=ui.dialog, marker="confirmation-suppression-etiquette") as dialogue:
        assert dialogue.value
        await user.should_see("Supprimer l'étiquette « VIP Prioritaire » ?")
        await user.should_see("Elle sera retirée de 1 séjour. Les séjours ne seront pas supprimés.")
        user.find(marker="confirmer-suppression-etiquette").click()
    await user.should_see("Étiquette supprimée")
    assert lister_etiquettes() == []
    with Session(base) as session:
        assert session.get(Sejour, sejour_id) is not None


async def test_fiche_reservation_gere_les_etiquettes_du_sejour(user: User, base) -> None:
    await _ouvrir(user, base)
    tag_vip = creer_etiquette("VIP", "#f59e0b")
    tag_calme = creer_etiquette("Chambre calme", "#10b981")

    chambre_1 = creer_chambre("201", 1)
    chambre_2 = creer_chambre("202", 2)
    reservation_id = creer_reservation(creer_client("Bernard"))
    jour = date.today()
    sejour_1 = ajouter_sejour(reservation_id, chambre_1, jour, jour + timedelta(days=2))
    sejour_2 = ajouter_sejour(reservation_id, chambre_2, jour, jour + timedelta(days=2))

    await user.open(url_reservation(reservation_id))
    await user.should_see("Séjours (2)", retries=20)

    bouton_etiq = _champ(user, f"etiquettes-sejour-{sejour_1}")
    bouton_suppr = _champ(user, f"supprimer-sejour-{sejour_1}")
    td_actions = bouton_etiq.parent_slot.parent
    assert td_actions is bouton_suppr.parent_slot.parent
    boutons = [el for el in td_actions.default_slot.children if isinstance(el, ui.button)]
    assert boutons.index(bouton_etiq) == boutons.index(bouton_suppr) - 1
    assert any(listener.type == "click.stop" for listener in td_actions._event_listeners.values())

    user.find(marker=f"etiquettes-sejour-{sejour_1}").click()
    await user.should_see("Étiquettes · chambre 201", retries=20)
    await user.should_not_see("Ligne de séjour")
    with user.scope(kind=ui.dialog, marker="dialogue-etiquettes-sejour") as dialogue:
        assert dialogue.value
        await user.should_see("Aucune étiquette sur ce séjour.")
        user.find(marker=f"ajouter-etiquette-sejour-{tag_vip}").click()
        await user.should_see(marker=f"retirer-etiquette-sejour-{tag_vip}")
        user.find(marker=f"ajouter-etiquette-sejour-{tag_calme}").click()
        await user.should_see(marker=f"retirer-etiquette-sejour-{tag_calme}")
        await user.should_see("Toutes les étiquettes disponibles sont déjà attribuées.")
        user.find("Fermer").click()
        assert not dialogue.value

    await user.should_see(kind=ui.tooltip, content="Étiquettes : Chambre calme, VIP")
    badges = [el for el in _champ(user, f"etiquettes-sejour-{sejour_1}").descendants() if isinstance(el, ui.badge)]
    assert len(badges) == 1
    assert badges[0].text == "2"

    assert [e["id"] for e in fiche_sejour(reservation_id)["lignes"][0]["etiquettes"]] == [tag_calme, tag_vip]
    assert fiche_sejour(reservation_id)["lignes"][1]["etiquettes"] == []

    user.find(marker=f"etiquettes-sejour-{sejour_1}").click()
    with user.scope(kind=ui.dialog, marker="dialogue-etiquettes-sejour"):
        user.find(marker=f"retirer-etiquette-sejour-{tag_vip}").click()
        await user.should_not_see(marker=f"retirer-etiquette-sejour-{tag_vip}", retries=20)
        await user.should_see(marker=f"ajouter-etiquette-sejour-{tag_vip}", retries=20)
        user.find("Fermer").click()

    await user.open(url_reservation(reservation_id))
    await user.should_see("Séjours (2)", retries=20)
    assert [e["id"] for e in fiche_sejour(reservation_id)["lignes"][0]["etiquettes"]] == [tag_calme]
    assert [e["id"] for e in fiche_sejour(reservation_id)["lignes"][1]["etiquettes"]] == []
    assert any(
        "Étiquette « VIP » retirée du séjour" in entree["description"]
        for entree in fiche_sejour(reservation_id)["historique"]
    )
    assert sejour_2 is not None


async def test_planning_affiche_couleurs_et_lignes_multiples_etiquettes(user: User, base) -> None:
    await _ouvrir(user, base)
    jour = date.today()
    fin = jour + timedelta(days=2)

    type_double = creer_type_chambre("Double")
    c101 = creer_chambre("101", 1, type_chambre_id=type_double)
    c102 = creer_chambre("102", 2, type_chambre_id=type_double)
    c103 = creer_chambre("103", 3, type_chambre_id=type_double)
    c104 = creer_chambre("104", 4, type_chambre_id=type_double)

    tag_ambre = creer_etiquette("Ambre", "#f59e0b")
    tag_bleu_clair = creer_etiquette("A-Clair", "#93c5fd")
    tag_rose = creer_etiquette("B-Rose", "#fda4af")
    tag_bleu_fonce = creer_etiquette("C-Foncé", "#1d4ed8")
    tag_jaune = creer_etiquette("D-Jaune", "#fde047")

    s0 = ajouter_sejour(creer_reservation(creer_client("Zero")), c101, jour, fin)
    s1 = ajouter_sejour(creer_reservation(creer_client("Un")), c102, jour, fin)
    s2 = ajouter_sejour(creer_reservation(creer_client("Deux")), c103, jour, fin)
    s3 = ajouter_sejour(creer_reservation(creer_client("Mixte")), c104, jour, fin)

    ajouter_etiquette_sejour(s1, tag_ambre)
    ajouter_etiquette_sejour(s2, tag_rose)
    ajouter_etiquette_sejour(s2, tag_bleu_clair)
    ajouter_etiquette_sejour(s3, tag_jaune)
    ajouter_etiquette_sejour(s3, tag_bleu_fonce)

    def _cartes_sejours() -> dict[int, ui.element]:
        grille = next(iter(user.find(marker="grille-planning").elements))
        return {
            int(el.props["data-sejour-id"]): el
            for el in grille.descendants()
            if "data-sejour-id" in el.props
        }

    await user.open("/")
    await user.should_see("📁 Mixte", retries=20)
    cartes = _cartes_sejours()

    # 0 étiquette : style statut par classes conservé.
    assert cartes[s0].style.get("background-color") is None
    assert any(c.startswith("bg-") for c in cartes[s0].classes)

    # 1 étiquette : fond de couleur unique, contraste lisible, pas de dégradé.
    assert cartes[s1].style.get("background-color") == "#f59e0b"
    assert cartes[s1].style.get("color") == "#0f172a"
    assert "background-image" not in cartes[s1].style
    assert not any(c.startswith(("bg-", "text-")) for c in cartes[s1].classes)

    # 2 étiquettes claires : 2 lignes horizontales égales via linear-gradient, pas de pillule blanche sur le texte.
    assert (
        cartes[s2].style.get("background-image")
        == "linear-gradient(to bottom, #93c5fd 0.0000% 50.0000%, #fda4af 50.0000% 100.0000%)"
    )
    assert cartes[s2].style.get("color") == "#0f172a"
    colonne_s2 = cartes[s2].default_slot.children[1]
    assert colonne_s2.style.get("background-color") is None

    # 2 étiquettes de luminances opposées : linear-gradient + fond semi-opaque sur le bloc texte.
    assert (
        cartes[s3].style.get("background-image")
        == "linear-gradient(to bottom, #1d4ed8 0.0000% 50.0000%, #fde047 50.0000% 100.0000%)"
    )
    colonne_s3 = cartes[s3].default_slot.children[1]
    assert colonne_s3.style.get("background-color") == "rgba(255, 255, 255, 0.86)"

    resp_s2 = await user.http_client.get(f"/_planning/infobulle/sejour/{s2}")
    assert resp_s2.status_code == 200
    html_s2 = resp_s2.json()["html"]
    assert "A-Clair" in html_s2
    assert "B-Rose" in html_s2
    resp_s3 = await user.http_client.get(f"/_planning/infobulle/sejour/{s3}")
    assert resp_s3.status_code == 200
    html_s3 = resp_s3.json()["html"]
    assert "C-Foncé" in html_s3
    assert "D-Jaune" in html_s3

    # En mode Délogement, les couleurs de type de chambre restent prioritaires.
    user.find("Délogement : OFF").click()
    await user.should_see("Délogement : ON")
    for _ in range(20):
        cartes_delog = _cartes_sejours()
        if "background-image" not in cartes_delog[s2].style:
            break
        await asyncio.sleep(0.05)
    assert "background-image" not in cartes_delog[s2].style
    assert cartes_delog[s2].style.get("background-color") == cartes_delog[s0].style.get("background-color")


async def test_entete_fiche_affiche_et_synchronise_les_etiquettes_des_sejours(user: User, base) -> None:
    await _ouvrir(user, base)
    tag_vip = creer_etiquette("VIP", "#f59e0b")
    tag_calme = creer_etiquette("Chambre calme", "#10b981")

    chambre_1 = creer_chambre("301", 1)
    chambre_2 = creer_chambre("302", 2)
    reservation_id = creer_reservation(creer_client("Lefevre"))
    jour = date.today()
    sejour_1 = ajouter_sejour(reservation_id, chambre_1, jour, jour + timedelta(days=2))
    sejour_2 = ajouter_sejour(reservation_id, chambre_2, jour, jour + timedelta(days=2))

    await user.open(url_reservation(reservation_id))
    await user.should_see("Séjours (2)", retries=20)
    await user.should_not_see(marker="etiquettes-entete-reservation")

    # Ajout sur le premier séjour : les étiquettes apparaissent en en-tête à côté du nom/statut.
    user.find(marker=f"etiquettes-sejour-{sejour_1}").click()
    await user.should_see("Étiquettes · chambre 301", retries=20)
    with user.scope(kind=ui.dialog, marker="dialogue-etiquettes-sejour"):
        user.find(marker=f"ajouter-etiquette-sejour-{tag_vip}").click()
        await user.should_see(marker=f"retirer-etiquette-sejour-{tag_vip}")
        user.find(marker=f"ajouter-etiquette-sejour-{tag_calme}").click()
        await user.should_see(marker=f"retirer-etiquette-sejour-{tag_calme}")
        user.find("Fermer").click()

    # Ajout de VIP également sur le deuxième séjour : dédupliquée dans l'en-tête, chambres groupées.
    user.find(marker=f"etiquettes-sejour-{sejour_2}").click()
    await user.should_see("Étiquettes · chambre 302", retries=20)
    with user.scope(kind=ui.dialog, marker="dialogue-etiquettes-sejour"):
        user.find(marker=f"ajouter-etiquette-sejour-{tag_vip}").click()
        await user.should_see(marker=f"retirer-etiquette-sejour-{tag_vip}")
        user.find("Fermer").click()

    conteneur = _champ(user, "etiquettes-entete-reservation")
    titre = _champ(user, "titre-reservation")
    select_statut = _champ(user, "statut-reservation")
    ligne_entete = titre.parent_slot.parent
    assert conteneur.parent_slot.parent is ligne_entete
    assert ligne_entete in list(select_statut.ancestors())
    assert conteneur.visible is True
    pastilles = [el for el in conteneur.default_slot.children if isinstance(el, ui.label)]
    assert [el.text for el in pastilles] == ["Chambre calme", "VIP"]
    pastille_calme = _champ(user, f"etiquette-entete-{tag_calme}")
    pastille_vip = _champ(user, f"etiquette-entete-{tag_vip}")
    assert pastille_calme.style.get("background-color") == "#10b981"
    assert pastille_calme.style.get("color") == "#ffffff"
    assert pastille_vip.style.get("background-color") == "#f59e0b"
    assert pastille_vip.style.get("color") == "#0f172a"
    await user.should_see(kind=ui.tooltip, content="Chambre 301")
    await user.should_see(kind=ui.tooltip, content="Chambres 301, 302")

    # Retrait de Chambre calme sur le séjour 1 -> disparaît immédiatement de l'en-tête.
    user.find(marker=f"etiquettes-sejour-{sejour_1}").click()
    await user.should_see("Étiquettes · chambre 301", retries=20)
    with user.scope(kind=ui.dialog, marker="dialogue-etiquettes-sejour"):
        user.find(marker=f"retirer-etiquette-sejour-{tag_calme}").click()
        await user.should_not_see(marker=f"retirer-etiquette-sejour-{tag_calme}", retries=20)
        user.find("Fermer").click()

    await user.should_not_see(marker=f"etiquette-entete-{tag_calme}")
    await user.should_see(marker=f"etiquette-entete-{tag_vip}")

    # Suppression du séjour 2 -> VIP reste présente car encore sur séjour 1, infobulle mise à jour.
    user.find(marker=f"supprimer-sejour-{sejour_2}").click()
    with user.scope(kind=ui.dialog, marker="confirmation-suppression-sejour"):
        user.find(kind=ui.button, content="Supprimer").click()
    await user.should_see("Séjour supprimé", retries=20)
    await user.should_see(marker=f"etiquette-entete-{tag_vip}")
    with user.scope(marker="etiquettes-entete-reservation"):
        await user.should_see(kind=ui.tooltip, content="Chambre 301")
        await user.should_not_see(kind=ui.tooltip, content="Chambres 301, 302")

    # Rechargement de la page -> VIP est toujours visible dans l'en-tête.
    await user.open(url_reservation(reservation_id))
    await user.should_see(marker=f"etiquette-entete-{tag_vip}", retries=20)
    assert _champ(user, "etiquettes-entete-reservation").visible is True

    # Retrait de la dernière étiquette -> le conteneur en en-tête se masque.
    user.find(marker=f"etiquettes-sejour-{sejour_1}").click()
    await user.should_see("Étiquettes · chambre 301", retries=20)
    with user.scope(kind=ui.dialog, marker="dialogue-etiquettes-sejour"):
        user.find(marker=f"retirer-etiquette-sejour-{tag_vip}").click()
        await user.should_not_see(marker=f"retirer-etiquette-sejour-{tag_vip}", retries=20)
        user.find("Fermer").click()

    await user.should_not_see(marker=f"etiquette-entete-{tag_vip}")
    await user.should_not_see(marker="etiquettes-entete-reservation")
