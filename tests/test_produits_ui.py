import asyncio
from contextlib import nullcontext
from importlib import import_module
from types import SimpleNamespace

from nicegui import ui
from nicegui.testing import User

from ma_receptionniste.auth import EmailDejaUtilise, register_user
from ma_receptionniste.categories_comptables import lister_categories_comptables
from ma_receptionniste.consultations import lister_produits
from ma_receptionniste.db import get_session
from ma_receptionniste.saisie import creer_produit
from ma_receptionniste.wubook import enregistrer_config_wubook_hotel

EMAIL = "produits-ui@hotel-panorama.fr"
MOT_DE_PASSE = "panorama-produits"


def _champ(user: User, marker: str):
    return next(iter(user.find(marker=marker).elements))


async def _ouvrir(user: User) -> None:
    with get_session() as session:
        try:
            register_user(session, EMAIL, "Réception", MOT_DE_PASSE)
        except EmailDejaUtilise:
            pass
    await user.open("/login")
    user.find("Email").type(EMAIL)
    user.find("Mot de passe").type(MOT_DE_PASSE)
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)


async def test_le_menu_ouvre_la_page_produits(user: User) -> None:
    await _ouvrir(user)
    assert any(lien.props.get("href") == "/produits" for lien in user.find(ui.link).elements)
    await user.open("/produits")
    await user.should_see("Nouveau produit", retries=20)
    await user.should_see("Rechercher un produit…")


async def test_lister_les_supplements_wubook_et_leurs_ids(user: User, monkeypatch) -> None:
    enregistrer_config_wubook_hotel(lcode="123456", token="token-test")

    def fetch_opportunities(token, lcode):
        assert (token, lcode) == ("token-test", 123456)
        return [
            0,
            [
                {"oid": 42, "name": "Petit-déjeuner", "extra": 1, "active": 0},
                {"oid": 12, "name": "Remise", "extra": 0, "active": 1},
                {"oid": 24, "name": "Parking", "extra": 1, "active": 1},
            ],
        ]

    serveur = SimpleNamespace(fetch_opportunities=fetch_opportunities)
    module_wubook = import_module("ma_receptionniste.wubook")
    monkeypatch.setattr(module_wubook, "Wubook", lambda: SimpleNamespace(server=nullcontext(serveur)))

    await _ouvrir(user)
    await user.open("/produits")
    user.find("Lister ID produit Channel Manager").click()
    dialogue = _champ(user, "dialogue-supplements-wubook")
    async with asyncio.timeout(2):
        while not dialogue.value:
            await asyncio.sleep(0.02)
    assert _champ(user, "supplements-wubook").rows == [
        {"id": 24, "nom": "Parking"},
        {"id": 42, "nom": "Petit-déjeuner"},
    ]


async def test_creer_rechercher_modifier_et_desactiver_un_produit(user: User) -> None:
    await _ouvrir(user)
    await user.open("/produits")
    user.find(marker="creer-produit").click()
    await user.should_see("Le nom est obligatoire")

    _champ(user, "nom-produit").set_value("Pomme page")
    _champ(user, "prix-produit").set_value(2.5)
    _champ(user, "tva-produit").set_value(55)
    user.find(marker="creer-produit").click()
    await user.should_see("Produit ajouté")
    pomme = next(produit.id for produit in lister_produits() if produit.nom == "Pomme page")
    assert next(produit for produit in lister_produits() if produit.id == pomme).taux_tva_pour_mille == 55
    await user.should_see(f"nom-produit-{pomme}")
    await user.should_see("5,5")
    await user.should_see("2,50")

    _champ(user, "nom-produit").set_value("Pomme page")
    _champ(user, "prix-produit").set_value(1)
    user.find(marker="creer-produit").click()
    await user.should_see("Ce produit existe déjà")

    poire = creer_produit("Poire page", 180)
    await user.open("/produits")
    _champ(user, "recherche-produit").set_value("poire")
    await user.should_see(f"nom-produit-{poire}")
    await user.should_not_see(f"nom-produit-{pomme}")

    _champ(user, "recherche-produit").set_value("")
    await user.should_see(f"nom-produit-{pomme}")
    user.find(marker=f"modifier-produit-{pomme}").click()
    assert _champ(user, "nom-edition").value == "Pomme page"
    assert _champ(user, "tva-edition").value == 55
    _champ(user, "nom-edition").set_value("Compote page")
    _champ(user, "prix-edition").set_value(4)
    _champ(user, "tva-edition").set_value(200)
    user.find(marker="enregistrer-produit").click()
    await user.should_see("Produit modifié")
    await user.should_see("Compote page")
    await user.should_see("20")
    modifie = next(produit for produit in lister_produits() if produit.id == pomme)
    assert (modifie.prix_unitaire_centimes, modifie.taux_tva_pour_mille) == (400, 200)

    with user.scope(marker=f"ligne-produit-{pomme}"):
        user.find("Désactiver").click()
    await user.should_see("Produit désactivé")
    with user.scope(marker=f"ligne-produit-{pomme}"):
        await user.should_see("Inactif")
        await user.should_see("Réactiver")
    assert next(produit for produit in lister_produits() if produit.id == pomme).actif is False

    with user.scope(marker=f"ligne-produit-{pomme}"):
        user.find("Réactiver").click()
    await user.should_see("Produit réactivé")
    assert next(produit for produit in lister_produits() if produit.id == pomme).actif is True


async def test_la_case_recurrent_est_enregistree(user: User) -> None:
    await _ouvrir(user)
    await user.open("/produits")
    await user.should_see("Récurrent")
    _champ(user, "nom-produit").set_value("Brunch page")
    _champ(user, "prix-produit").set_value(9)
    _champ(user, "recurrent-produit").set_value(True)
    _champ(user, "wubook-produit").set_value("25344")
    _champ(user, "wubook-par-jour-produit").set_value(True)
    user.find(marker="creer-produit").click()
    await user.should_see("Produit ajouté")

    brunch = next(produit for produit in lister_produits() if produit.nom == "Brunch page")
    assert brunch.recurrent is True
    assert brunch.wubook_addon_id == 25344
    assert brunch.wubook_quantite_par_jour is True
    await user.should_see(f"recurrent-etat-{brunch.id}")
    assert _champ(user, f"recurrent-etat-{brunch.id}").text == "Oui"
    assert _champ(user, f"wubook-addon-id-{brunch.id}").text == "25344"
    assert _champ(user, f"wubook-par-jour-{brunch.id}").text == "Oui"

    user.find(marker=f"modifier-produit-{brunch.id}").click()
    assert _champ(user, "recurrent-edition").value is True
    assert _champ(user, "wubook-edition").value == "25344"
    assert _champ(user, "wubook-par-jour-edition").value is True
    _champ(user, "recurrent-edition").set_value(False)
    _champ(user, "wubook-edition").set_value("")
    _champ(user, "wubook-par-jour-edition").set_value(False)
    user.find(marker="enregistrer-produit").click()
    await user.should_see("Produit modifié")
    assert next(produit for produit in lister_produits() if produit.id == brunch.id).recurrent is False
    assert next(produit for produit in lister_produits() if produit.id == brunch.id).wubook_addon_id is None
    assert _champ(user, f"wubook-par-jour-{brunch.id}").text == "—"
    assert _champ(user, f"recurrent-etat-{brunch.id}").text == "—"


async def test_creer_et_modifier_un_produit_a_prix_negatif(user: User) -> None:
    await _ouvrir(user)
    await user.open("/produits")

    champ_prix = _champ(user, "prix-produit")
    assert "min" not in champ_prix._props

    _champ(user, "nom-produit").set_value("Remise fidélité UI")
    champ_prix.set_value(-12.5)
    user.find(marker="creer-produit").click()
    await user.should_see("Produit ajouté")

    remise = next(produit for produit in lister_produits() if produit.nom == "Remise fidélité UI")
    assert remise.prix_unitaire_centimes == -1250
    await user.should_see("-12,50")

    user.find(marker=f"modifier-produit-{remise.id}").click()
    champ_edition = _champ(user, "prix-edition")
    assert "min" not in champ_edition._props
    assert champ_edition.value == -12.5
    champ_edition.set_value(-18.75)
    user.find(marker="enregistrer-produit").click()
    await user.should_see("Produit modifié")

    modifie = next(produit for produit in lister_produits() if produit.id == remise.id)
    assert modifie.prix_unitaire_centimes == -1875
    await user.should_see("-18,75")


async def test_la_categorie_comptable_impose_son_taux_au_produit(user: User) -> None:
    await _ouvrir(user)
    await user.open("/produits")
    user.find(marker="ouvrir-categories").click()
    await user.should_see("Aucune catégorie comptable", retries=10)
    _champ(user, "nom-categorie").set_value("Bar page")
    _champ(user, "tva-categorie").set_value(200)
    user.find(marker="creer-categorie").click()
    await user.should_see("Catégorie ajoutée", retries=10)
    categorie = next(c for c in lister_categories_comptables() if c.nom == "Bar page")

    _champ(user, "nom-produit").set_value("Vin page")
    _champ(user, "prix-produit").set_value(6)
    _champ(user, "comptable-produit").set_value(categorie.id)
    assert _champ(user, "tva-produit").value == 200
    assert _champ(user, "tva-produit").enabled is False
    user.find(marker="creer-produit").click()
    await user.should_see("Produit ajouté", retries=10)
    assert _champ(user, "tva-produit").enabled is True
    vin = next(p for p in lister_produits() if p.nom == "Vin page")
    assert (vin.categorie_comptable_id, vin.taux_tva_pour_mille) == (categorie.id, 200)

    _champ(user, f"tva-categorie-{categorie.id}").set_value(100)
    user.find(marker=f"enregistrer-categorie-{categorie.id}").click()
    await user.should_see("Catégorie modifiée", retries=10)
    assert next(p for p in lister_produits() if p.id == vin.id).taux_tva_pour_mille == 100

    user.find(marker=f"modifier-produit-{vin.id}").click()
    assert _champ(user, "comptable-edition").value == categorie.id
    assert _champ(user, "tva-edition").value == 100
    assert _champ(user, "tva-edition").enabled is False
    _champ(user, "comptable-edition").set_value(0)
    assert _champ(user, "tva-edition").enabled is True
    user.find(marker="enregistrer-produit").click()
    await user.should_see("Produit modifié", retries=10)
    assert next(p for p in lister_produits() if p.id == vin.id).categorie_comptable_id is None
