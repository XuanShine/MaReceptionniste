import pytest
from nicegui import ui
from nicegui.testing import User
from sqlmodel import Session

from ma_receptionniste.auth import logout_user, register_user
from ma_receptionniste.version import VERSION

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


async def _ouvrir(
    user: User,
    base,
    *,
    email: str = EMAIL,
    nom: str = "Réception",
    est_admin: bool = False,
) -> None:
    with Session(base) as session:
        register_user(session, email, nom, MOT_DE_PASSE, est_admin=est_admin)
    await user.open("/login")
    user.find("Email").type(email)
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
    assert _labels_visibles(user, f"v{VERSION}")

    user.find(marker="reduire-menu").click()
    tiroir = _tiroir(user)
    assert tiroir.value is True
    assert tiroir.props.get("mini") is True
    assert "menu-reduit" in tiroir.classes
    await user.should_see("Agrandir le menu")
    await user.should_not_see("Données")
    await user.should_not_see("Hôtel Panorama")
    await user.should_not_see("Ma Réceptionniste")
    assert not _labels_visibles(user, f"v{VERSION}")
    assert not _labels_visibles(user, "Clients")
    await user.should_see("Clients")
    hrefs = {lien.props.get("href") for lien in user.find(ui.link).elements}
    assert "/evenements" in hrefs
    assert "/recettes" not in hrefs
    assert "/clients" in hrefs
    assert "/parametres/chambres" in hrefs
    assert "/parametres/plans-tarifaires" in hrefs
    assert "/parametres/restrictions" in hrefs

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
    await user.should_see("ENVIRONNEMENT DE TEST — Channel Manager désactivé")

    user.find("Email").type(EMAIL)
    user.find("Mot de passe").type(MOT_DE_PASSE)
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)

    await user.should_see(marker="bandeau-staging-menu")
    assert _labels_visibles(user, "ENVIRONNEMENT DE TEST")

    user.find(marker="reduire-menu").click()
    await user.should_see(marker="bandeau-staging-menu")
    assert not _labels_visibles(user, "ENVIRONNEMENT DE TEST")


async def test_entree_utilisateurs_en_bas_du_menu_pour_les_administrateurs(user: User, base) -> None:
    await _ouvrir(user, base)
    await user.should_not_see(marker="menu-bas")
    hrefs_employe = {lien.props.get("href") for lien in user.find(ui.link).elements}
    assert "/recettes" not in hrefs_employe
    await user.should_not_see("Analyse")
    assert "/parametres/utilisateurs" not in hrefs_employe
    assert "/parametres/email" not in hrefs_employe
    assert "/parametres/paiements" not in hrefs_employe
    assert "/parametres/api" not in hrefs_employe

    with user.client:
        logout_user()
    await _ouvrir(user, base, email="admin-menu@hotel-panorama.fr", nom="Jean Admin", est_admin=True)

    menu_bas = next(iter(user.find(marker="menu-bas").elements))
    assert menu_bas.visible
    groupe_analyse = next(
        el
        for el in menu_bas.descendants()
        if isinstance(el, ui.expansion) and el.props.get("label") == "Analyse"
    )
    lien_recettes = next(
        el for el in groupe_analyse.descendants() if isinstance(el, ui.link) and el.props.get("href") == "/recettes"
    )
    assert any(isinstance(el, ui.label) and el.text == "Recettes" for el in lien_recettes.descendants())
    hrefs_analyse = {el.props.get("href") for el in groupe_analyse.descendants() if isinstance(el, ui.link)}
    assert hrefs_analyse == {
        "/analyse/pilotage",
        "/analyse/previsions",
        "/analyse/statistiques",
        "/recettes",
        "/analyse/tresorerie",
        "/analyse/veille-tarifaire",
    }
    descendants_menu_bas = set(menu_bas.descendants())
    hrefs_hors_bas = {
        lien.props.get("href") for lien in user.find(ui.link).elements if lien not in descendants_menu_bas
    }
    assert "/recettes" not in hrefs_hors_bas
    lien_utilisateurs = next(
        el
        for el in menu_bas.descendants()
        if isinstance(el, ui.link) and el.props.get("href") == "/parametres/utilisateurs"
    )
    assert any(isinstance(el, ui.label) and el.text == "Utilisateurs" for el in lien_utilisateurs.descendants())
    assert _labels_visibles(user, "Utilisateurs")
    lien_email = next(
        el for el in menu_bas.descendants() if isinstance(el, ui.link) and el.props.get("href") == "/parametres/email"
    )
    assert any(isinstance(el, ui.label) and el.text == "Compte e-mail" for el in lien_email.descendants())
    assert _labels_visibles(user, "Compte e-mail")
    lien_paiements = next(
        el
        for el in menu_bas.descendants()
        if isinstance(el, ui.link) and el.props.get("href") == "/parametres/paiements"
    )
    assert any(isinstance(el, ui.label) and el.text == "Paiements en ligne" for el in lien_paiements.descendants())
    assert _labels_visibles(user, "Paiements en ligne")
    lien_api = next(
        el for el in menu_bas.descendants() if isinstance(el, ui.link) and el.props.get("href") == "/parametres/api"
    )
    assert any(isinstance(el, ui.label) and el.text == "API" for el in lien_api.descendants())
    assert _labels_visibles(user, "API")

    groupe_parametres = next(el for el in user.find(ui.expansion).elements if el.props.get("label") == "Paramètres")
    liens_parametres = [el.props.get("href") for el in groupe_parametres.descendants() if isinstance(el, ui.link)]
    hrefs_parametres = set(liens_parametres)
    assert "/parametres/chambres" in hrefs_parametres
    assert "/parametres/plans-tarifaires" in hrefs_parametres
    assert "/parametres/restrictions" in hrefs_parametres
    assert liens_parametres.index("/parametres/plans-tarifaires") == liens_parametres.index("/parametres/chambres") + 1
    assert (
        liens_parametres.index("/parametres/restrictions") == liens_parametres.index("/parametres/plans-tarifaires") + 1
    )
    assert "/recettes" not in hrefs_parametres
    assert "/parametres/utilisateurs" not in hrefs_parametres
    assert "/parametres/email" not in hrefs_parametres
    assert "/parametres/paiements" not in hrefs_parametres
    assert "/parametres/api" not in hrefs_parametres

    # Les entrées du haut et du bas défilent ensemble : celles du bas ne peuvent pas masquer « Réservations Internet ».
    defilement = next(iter(user.find(marker="menu-defilement").elements))
    assert "overflow-y-auto" in defilement.classes
    haut, _, bas = defilement.default_slot.children
    assert bas is menu_bas
    assert "/reservations-internet" in {el.props.get("href") for el in haut.descendants() if isinstance(el, ui.link)}
    assert all("overflow-y-auto" not in bloc.classes for bloc in (haut, bas))

    enfants_tiroir = list(_tiroir(user).default_slot.children)
    idx_defilement = enfants_tiroir.index(defilement)
    utilisateur_actif = next(iter(user.find(marker="utilisateur-actif").elements))
    idx_pied = next(i for i, enfant in enumerate(enfants_tiroir) if utilisateur_actif in enfant.descendants())
    assert idx_pied == idx_defilement + 1

    user.find(marker="reduire-menu").click()
    menu_bas = next(iter(user.find(marker="menu-bas").elements))
    assert menu_bas.visible
    await user.should_not_see("Analyse")
    lien_recettes_reduit = next(
        el for el in menu_bas.descendants() if isinstance(el, ui.link) and el.props.get("href") == "/recettes"
    )
    assert any(
        isinstance(el, ui.tooltip)
        and el.text == "Recettes"
        and el.props.get("target") == f"#{lien_recettes_reduit.html_id}"
        for el in menu_bas.descendants()
    )
    lien_reduit = next(
        el
        for el in menu_bas.descendants()
        if isinstance(el, ui.link) and el.props.get("href") == "/parametres/utilisateurs"
    )
    assert not _labels_visibles(user, "Utilisateurs")
    await user.should_see("Utilisateurs")
    assert any(
        isinstance(el, ui.tooltip)
        and el.text == "Utilisateurs"
        and el.props.get("target") == f"#{lien_reduit.html_id}"
        for el in menu_bas.descendants()
    )
    lien_email_reduit = next(
        el for el in menu_bas.descendants() if isinstance(el, ui.link) and el.props.get("href") == "/parametres/email"
    )
    assert not _labels_visibles(user, "Compte e-mail")
    await user.should_see("Compte e-mail")
    assert any(
        isinstance(el, ui.tooltip)
        and el.text == "Compte e-mail"
        and el.props.get("target") == f"#{lien_email_reduit.html_id}"
        for el in menu_bas.descendants()
    )
    lien_paiements_reduit = next(
        el
        for el in menu_bas.descendants()
        if isinstance(el, ui.link) and el.props.get("href") == "/parametres/paiements"
    )
    assert not _labels_visibles(user, "Paiements en ligne")
    await user.should_see("Paiements en ligne")
    assert any(
        isinstance(el, ui.tooltip)
        and el.text == "Paiements en ligne"
        and el.props.get("target") == f"#{lien_paiements_reduit.html_id}"
        for el in menu_bas.descendants()
    )

    user.find(marker="reduire-menu").click()
    await user.open("/recettes")
    await user.should_see("Détail des recettes", retries=20)
    menu_bas = next(iter(user.find(marker="menu-bas").elements))
    groupe_analyse = next(
        el
        for el in menu_bas.descendants()
        if isinstance(el, ui.expansion) and el.props.get("label") == "Analyse"
    )
    assert "menu-groupe-actif" in groupe_analyse.classes
    lien_recettes_actif = next(
        el for el in groupe_analyse.descendants() if isinstance(el, ui.link) and el.props.get("href") == "/recettes"
    )
    assert "bg-primary-soft" in lien_recettes_actif.classes
    assert "text-primary" in lien_recettes_actif.classes
    groupe_parametres = next(el for el in user.find(ui.expansion).elements if el.props.get("label") == "Paramètres")
    assert "menu-groupe-actif" not in groupe_parametres.classes

    await user.open("/parametres/utilisateurs")
    await user.should_see("Créer un compte", retries=20)
    menu_bas = next(iter(user.find(marker="menu-bas").elements))
    lien_actif = next(
        el
        for el in menu_bas.descendants()
        if isinstance(el, ui.link) and el.props.get("href") == "/parametres/utilisateurs"
    )
    assert "bg-primary-soft" in lien_actif.classes
    assert "text-primary" in lien_actif.classes
    groupe_parametres = next(el for el in user.find(ui.expansion).elements if el.props.get("label") == "Paramètres")
    assert "menu-groupe-actif" not in groupe_parametres.classes
