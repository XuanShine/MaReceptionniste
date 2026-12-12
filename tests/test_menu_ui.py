import pytest
from nicegui import ui
from nicegui.testing import User
from sqlmodel import Session

from ma_receptionniste.auth import register_user

EMAIL = "menu@hotel-panorama.fr"
MOT_DE_PASSE = "panorama-menu"


def _tiroir(user: User) -> ui.left_drawer:
    return next(iter(user.find(ui.left_drawer).elements))


def _labels_visibles(user: User, texte: str) -> list[ui.label]:
    return [
        element
        for element in user.client.elements.values()
        if isinstance(element, ui.label)
        and element.text == texte
        and element.visible
        and all(ancetre.visible for ancetre in element.ancestors())
    ]


async def _ouvrir(user: User, base) -> None:
    with Session(base) as session:
        register_user(session, EMAIL, "Réception", MOT_DE_PASSE)
    await user.open("/login")
    user.find("Email").type(EMAIL)
    user.find("Mot de passe").type(MOT_DE_PASSE)
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)


async def test_afficher_cacher_et_reduire_le_menu(user: User, base) -> None:
    await _ouvrir(user, base)

    tiroir = _tiroir(user)
    assert tiroir.value is True
    assert "mini" not in tiroir.props
    await user.should_see(marker="afficher-menu")
    await user.should_see("Masquer le menu")
    await user.should_see("Réduire le menu")
    await user.should_see("Données")
    await user.should_see("Hôtel Panorama")
    assert _labels_visibles(user, "Clients")

    user.find(marker="reduire-menu").click()
    tiroir = _tiroir(user)
    assert tiroir.value is True
    assert tiroir.props.get("mini") is True
    assert "menu-reduit" in tiroir.classes
    await user.should_see("Agrandir le menu")
    await user.should_not_see("Données")
    await user.should_not_see("Hôtel Panorama")
    await user.should_not_see("Ma Réceptionniste")
    assert not _labels_visibles(user, "Clients")
    await user.should_see("Clients")
    hrefs = {lien.props.get("href") for lien in user.find(ui.link).elements}
    assert "/evenements" in hrefs
    assert "/clients" in hrefs
    assert "/parametres/chambres" in hrefs

    await user.open("/dashboard")
    tiroir = _tiroir(user)
    assert tiroir.value is True
    assert tiroir.props.get("mini") is True
    await user.should_see("Masquer le menu")
    await user.should_not_see("Données")

    user.find(marker="afficher-menu").click()
    assert _tiroir(user).value is False
    assert next(iter(user.find(marker="afficher-menu").elements)).props.get("icon") == "menu"
    await user.should_see("Afficher le menu")

    await user.open("/clients")
    assert _tiroir(user).value is False
    assert "mini" not in _tiroir(user).props

    await user.open("/")
    assert _tiroir(user).value is False
    assert "mini" not in _tiroir(user).props
    await user.should_see("Afficher le menu")

    user.find(marker="afficher-menu").click()
    tiroir = _tiroir(user)
    assert tiroir.value is True
    assert tiroir.props.get("mini") is True
    await user.should_not_see("Données")
    await user.should_see("Masquer le menu")

    user.find(marker="reduire-menu").click()
    tiroir = _tiroir(user)
    assert tiroir.value is True
    assert "mini" not in tiroir.props
    await user.should_see("Données")
    await user.should_see("Hôtel Panorama")
    assert _labels_visibles(user, "Clients")


async def test_bandeau_staging_visible_en_preproduction(user: User, base, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "staging")
    with Session(base) as session:
        register_user(session, EMAIL, "Réception", MOT_DE_PASSE)
    await user.open("/login")
    await user.should_see(marker="bandeau-staging")
    await user.should_see("ENVIRONNEMENT DE TEST — WuBook désactivé")

    user.find("Email").type(EMAIL)
    user.find("Mot de passe").type(MOT_DE_PASSE)
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)

    await user.should_see(marker="bandeau-staging-menu")
    assert _labels_visibles(user, "ENVIRONNEMENT DE TEST")

    user.find(marker="reduire-menu").click()
    await user.should_see(marker="bandeau-staging-menu")
    assert not _labels_visibles(user, "ENVIRONNEMENT DE TEST")
