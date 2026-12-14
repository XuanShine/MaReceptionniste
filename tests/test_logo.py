from __future__ import annotations

from xml.etree import ElementTree

from nicegui.testing import User
from sqlmodel import Session

from ma_receptionniste.auth import CHEMIN_ADMIN_HOTELS, register_user

ASSETS_ATTENDUS = (
    "logo-icone.svg",
    "favicon.svg",
    "logo-monochrome.svg",
    "logo-clair.svg",
    "logo-sombre.svg",
)


def test_assets_svg_presents_et_valides(user: User) -> None:
    from ma_receptionniste.pages.composants.logo import (
        DOSSIER_ASSETS,
        FAVICON_SVG,
        chemin_asset,
        lire_svg_asset,
        svg_icone,
    )

    assert DOSSIER_ASSETS.is_dir()
    assert FAVICON_SVG.startswith("<svg")

    for nom in ASSETS_ATTENDUS:
        fichier = chemin_asset(nom)
        assert fichier.is_file(), f"Asset manquant : {fichier}"
        contenu = lire_svg_asset(nom)
        assert contenu.startswith("<svg")
        racine = ElementTree.fromstring(contenu)
        assert racine.tag == "{http://www.w3.org/2000/svg}svg"

    icone = svg_icone(42)
    assert 'width="42"' in icone
    assert 'height="42"' in icone
    assert 'aria-hidden="true"' in icone
    assert "Ma Réceptionniste" not in icone


async def test_logo_auth_et_favicon_public(user: User) -> None:
    reponse = await user.http_client.get("/favicon.ico", follow_redirects=False)
    assert reponse.status_code == 200
    assert reponse.headers["content-type"].startswith("image/svg+xml")
    assert "#1f4e5f" in reponse.text
    assert "#dfb063" in reponse.text

    await user.open("/login")
    await user.should_see(marker="logo-auth")
    logo_auth = next(iter(user.find(marker="logo-auth").elements))
    assert 'width="52"' in logo_auth.content
    assert "#1f4e5f" in logo_auth.content


async def test_logo_menu_ouvert_et_reduit(user: User, base) -> None:
    with Session(base) as session:
        register_user(session, "logo-menu@hotel-panorama.fr", "Réception", "panorama-logo-test")

    await user.open("/login")
    user.find("Email").type("logo-menu@hotel-panorama.fr")
    user.find("Mot de passe").type("panorama-logo-test")
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)

    await user.should_see(marker="logo-menu")
    await user.should_see("Ma Réceptionniste")
    logo_menu = next(iter(user.find(marker="logo-menu").elements))
    assert 'width="34"' in logo_menu.content

    user.find(marker="reduire-menu").click()
    await user.should_see(marker="logo-menu")
    await user.should_not_see("Ma Réceptionniste")


async def test_logo_admin_hotels(user: User, base) -> None:
    with Session(base) as session:
        register_user(
            session,
            "superadmin-logo@hotel-panorama.fr",
            "Super Admin",
            "SuperAdminLogo2026!",
            est_super_admin=True,
            rattacher_hotel=False,
        )

    await user.open("/login")
    user.find("Email").type("superadmin-logo@hotel-panorama.fr")
    user.find("Mot de passe").type("SuperAdminLogo2026!")
    user.find("Se connecter").click()
    await user.should_see("Administration de la plateforme", retries=30)

    await user.open(CHEMIN_ADMIN_HOTELS)
    await user.should_see(marker="logo-admin")
    logo_admin = next(iter(user.find(marker="logo-admin").elements))
    assert 'width="40"' in logo_admin.content
