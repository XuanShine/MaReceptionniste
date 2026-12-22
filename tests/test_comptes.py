from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from functools import partial

import pytest
from nicegui.testing import User as UtilisateurNiceGUI
from sqlmodel import Session, select

from ma_receptionniste import comptes
from ma_receptionniste.auth import (
    adhesion_utilisateur,
    authenticate,
    hotels_actifs_utilisateur,
    logout_user,
    register_user,
    verify_password,
)
from ma_receptionniste.comptes import (
    AccesUtilisateursRefuse,
    ErreurCompte,
    IdentifiantsInvalides,
    TentativesBloquees,
    creer_compte,
    definir_compte_actif,
    lister_comptes,
    modifier_email,
    modifier_pin,
    promouvoir_administrateur,
    verifier_releve,
)
from ma_receptionniste.models import Historique, User, UtilisateurHotel
from ma_receptionniste.page_erreur import reponse_acces_refuse
from ma_receptionniste.tenant import contexte_hotel, hotel_id_courant

_MOT_DE_PASSE = "mot-de-passe-de-test"
_CHEMIN = "/parametres/utilisateurs"


def _ajouter(base, nom: str, *, administrateur: bool = False) -> User:
    with Session(base) as session:
        return register_user(session, f"{nom.lower()}@example.test", nom, _MOT_DE_PASSE, est_admin=administrateur)


@pytest.fixture
def administrateur(base, monkeypatch: pytest.MonkeyPatch) -> User:
    admin = _ajouter(base, "Admin", administrateur=True)
    monkeypatch.setattr(comptes, "current_user", lambda: admin)
    return admin


def test_un_ancien_compte_garde_son_mot_de_passe(base, monkeypatch: pytest.MonkeyPatch) -> None:
    user = _ajouter(base, "Réception", administrateur=False)
    monkeypatch.delenv("PIN_SECRET", raising=False)

    compte = verifier_releve("navigateur", user.id, _MOT_DE_PASSE)
    adhesion = adhesion_utilisateur(compte.id, hotel_id_courant())

    assert (compte.nom, compte.actif, adhesion.est_admin, adhesion.code_pin_hash) == ("Réception", True, False, None)
    with Session(base) as session:
        assert authenticate(session, user.email, _MOT_DE_PASSE).id == user.id


def test_le_pin_est_distinct_du_mot_de_passe_et_peut_etre_retire(
    base, administrateur: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PIN_SECRET", "cle-de-test")
    creer_compte("  ACCUEIL@example.test ", " Accueil ", _MOT_DE_PASSE, "0042", mot_de_passe_admin=_MOT_DE_PASSE)
    compte = next(compte for compte in lister_comptes() if compte.nom == "Accueil")
    assert (compte.email, compte.actif, compte.est_admin, compte.pin_configure) == (
        "accueil@example.test",
        True,
        False,
        True,
    )
    assert verifier_releve("navigateur", compte.id, "0042").id == compte.id
    with pytest.raises(IdentifiantsInvalides):
        verifier_releve("navigateur", compte.id, _MOT_DE_PASSE)
    with Session(base) as session:
        connecte = authenticate(session, compte.email, _MOT_DE_PASSE)
        assert connecte.id == compte.id
        adhesion = adhesion_utilisateur(connecte.id, hotel_id_courant())
        assert not verify_password("0042", adhesion.code_pin_hash)

    modifier_pin(compte.id, "0012", mot_de_passe_admin=_MOT_DE_PASSE)
    with pytest.raises(IdentifiantsInvalides):
        verifier_releve("navigateur", compte.id, "0042")
    assert verifier_releve("navigateur", compte.id, "0012").id == compte.id
    monkeypatch.setenv("PIN_SECRET", "autre-cle-de-test")
    with pytest.raises(IdentifiantsInvalides):
        verifier_releve("navigateur", compte.id, "0012")
    modifier_pin(compte.id, None, mot_de_passe_admin=_MOT_DE_PASSE)
    assert verifier_releve("navigateur", compte.id, _MOT_DE_PASSE).id == compte.id


def test_un_pin_invalide_ou_sans_secret_ne_cree_pas_de_compte(
    base, administrateur: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PIN_SECRET", "cle-de-test")
    for code in ("123", "12345", "１２３４", "٠١٢٣", "1234 "):
        with pytest.raises(ErreurCompte):
            creer_compte("accueil@example.test", "Accueil", _MOT_DE_PASSE, code, mot_de_passe_admin=_MOT_DE_PASSE)
        assert [compte.id for compte in lister_comptes()] == [administrateur.id]

    monkeypatch.delenv("PIN_SECRET")
    with pytest.raises(ErreurCompte, match="PIN_SECRET"):
        creer_compte("accueil@example.test", "Accueil", _MOT_DE_PASSE, "0042", mot_de_passe_admin=_MOT_DE_PASSE)
    creer_compte("accueil@example.test", "Accueil", _MOT_DE_PASSE, "", mot_de_passe_admin=_MOT_DE_PASSE)
    compte = next(compte for compte in lister_comptes() if compte.nom == "Accueil")
    assert verifier_releve("navigateur", compte.id, _MOT_DE_PASSE).id == compte.id
    with pytest.raises(ErreurCompte, match="PIN_SECRET"):
        modifier_pin(compte.id, "0042", mot_de_passe_admin=_MOT_DE_PASSE)
    assert verifier_releve("navigateur", compte.id, _MOT_DE_PASSE).id == compte.id


def test_le_blocage_du_compte_survit_au_changement_de_navigateur_sans_bloquer_la_connexion(
    base, monkeypatch: pytest.MonkeyPatch
) -> None:
    compte = _ajouter(base, "Accueil")
    autre = _ajouter(base, "Autre")
    maintenant = 1_000.0
    monkeypatch.setattr(comptes, "time", lambda: maintenant)

    for numero in range(5):
        with pytest.raises(IdentifiantsInvalides):
            verifier_releve(f"navigateur-{numero}", compte.id, "incorrect")
    with pytest.raises(TentativesBloquees):
        verifier_releve("nouveau-navigateur", compte.id, _MOT_DE_PASSE)
    assert verifier_releve("nouveau-navigateur", autre.id, _MOT_DE_PASSE).id == autre.id
    with Session(base) as session:
        assert authenticate(session, compte.email, _MOT_DE_PASSE).id == compte.id

    maintenant += 299
    with pytest.raises(TentativesBloquees):
        verifier_releve("nouveau-navigateur", compte.id, _MOT_DE_PASSE)
    maintenant += 1
    assert verifier_releve("nouveau-navigateur", compte.id, _MOT_DE_PASSE).id == compte.id


def test_le_blocage_du_navigateur_survit_au_changement_de_compte(base) -> None:
    accueil = _ajouter(base, "Accueil")
    etages = _ajouter(base, "Etages")
    caisse = _ajouter(base, "Caisse")
    for compte in (accueil, etages, accueil, etages, accueil):
        with pytest.raises(IdentifiantsInvalides):
            verifier_releve("meme-navigateur", compte.id, "incorrect")
        if compte is etages:
            assert verifier_releve("meme-navigateur", etages.id, _MOT_DE_PASSE).id == etages.id

    with pytest.raises(TentativesBloquees):
        verifier_releve("meme-navigateur", caisse.id, _MOT_DE_PASSE)
    assert verifier_releve("autre-navigateur", caisse.id, _MOT_DE_PASSE).id == caisse.id


def test_les_echecs_simultanes_sont_comptes_et_persistent(base, hotel_defaut_id: int) -> None:
    compte = _ajouter(base, "Accueil")

    def tenter(numero: int) -> type[Exception]:
        with contexte_hotel(hotel_defaut_id):
            with pytest.raises((IdentifiantsInvalides, TentativesBloquees)) as erreur:
                verifier_releve(f"navigateur-{numero}", compte.id, "incorrect")
            return erreur.type

    with ThreadPoolExecutor(max_workers=8) as pool:
        resultats = list(pool.map(tenter, range(8)))

    assert resultats.count(IdentifiantsInvalides) == 5
    assert resultats.count(TentativesBloquees) == 3
    with pytest.raises(TentativesBloquees):
        verifier_releve("apres-redemarrage", compte.id, _MOT_DE_PASSE)


def test_les_mutations_exigent_le_role_actif_et_le_mot_de_passe_complet(
    base, administrateur: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PIN_SECRET", "cle-de-test")
    compte = _ajouter(base, "Accueil")
    modifier_pin(administrateur.id, "0042", mot_de_passe_admin=_MOT_DE_PASSE)
    operations = (
        partial(creer_compte, "caisse@example.test", "Caisse", _MOT_DE_PASSE, ""),
        partial(modifier_email, compte.id, "nouvel.accueil@example.test"),
        partial(modifier_pin, compte.id, "0012"),
        partial(definir_compte_actif, compte.id, False),
        partial(promouvoir_administrateur, compte.id),
    )
    for operation in operations:
        with pytest.raises(ErreurCompte, match="mot de passe"):
            operation(mot_de_passe_admin="0042")
    assert {(c.nom, c.email, c.actif, c.pin_configure, c.est_admin) for c in lister_comptes()} == {
        ("Admin", "admin@example.test", True, True, True),
        ("Accueil", "accueil@example.test", True, False, False),
    }

    monkeypatch.setattr(comptes, "current_user", lambda: compte)
    with pytest.raises(AccesUtilisateursRefuse):
        lister_comptes()
    for operation in operations:
        with pytest.raises(AccesUtilisateursRefuse):
            operation(mot_de_passe_admin=_MOT_DE_PASSE)

    monkeypatch.setattr(comptes, "current_user", lambda: administrateur)
    with Session(base) as session:
        admin_en_base = session.get(User, administrateur.id)
        admin_en_base.actif = False
        session.commit()
    for operation in operations:
        with pytest.raises(AccesUtilisateursRefuse):
            operation(mot_de_passe_admin=_MOT_DE_PASSE)


def test_admin_peut_promouvoir_un_utilisateur_actif(
    base, administrateur: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    accueil = _ajouter(base, "Accueil")
    caisse = _ajouter(base, "Caisse")

    promouvoir_administrateur(accueil.id, mot_de_passe_admin=_MOT_DE_PASSE)
    assert next(c for c in lister_comptes() if c.id == accueil.id).est_admin is True
    assert adhesion_utilisateur(accueil.id, hotel_id_courant()).est_admin is True
    with Session(base) as session:
        assert session.get(User, accueil.id).est_super_admin is False

    promouvoir_administrateur(accueil.id, mot_de_passe_admin=_MOT_DE_PASSE)
    monkeypatch.setattr(comptes, "current_user", lambda: accueil)
    assert {c.id for c in lister_comptes() if c.est_admin} == {administrateur.id, accueil.id}
    promouvoir_administrateur(caisse.id, mot_de_passe_admin=_MOT_DE_PASSE)
    definir_compte_actif(administrateur.id, False, mot_de_passe_admin=_MOT_DE_PASSE)
    assert {c.id for c in lister_comptes() if c.actif and c.est_admin} == {accueil.id, caisse.id}


def test_promouvoir_refuse_compte_inactif_ou_inexistant(base, administrateur: User) -> None:
    hotel_id = hotel_id_courant()
    accueil = _ajouter(base, "Accueil")
    definir_compte_actif(accueil.id, False, mot_de_passe_admin=_MOT_DE_PASSE)
    with pytest.raises(ErreurCompte, match="inactif"):
        promouvoir_administrateur(accueil.id, mot_de_passe_admin=_MOT_DE_PASSE)
    with Session(base) as session:
        assert session.get(UtilisateurHotel, (accueil.id, hotel_id)).est_admin is False

    inactif_global = _ajouter(base, "GlobalInactif")
    with Session(base) as session:
        session.get(User, inactif_global.id).actif = False
        session.commit()
    with pytest.raises(ErreurCompte, match="inactif"):
        promouvoir_administrateur(inactif_global.id, mot_de_passe_admin=_MOT_DE_PASSE)
    with Session(base) as session:
        adhesion = session.get(UtilisateurHotel, (inactif_global.id, hotel_id))
        assert adhesion.actif is True
        assert adhesion.est_admin is False

    with pytest.raises(ErreurCompte, match="n'existe plus"):
        promouvoir_administrateur(999_999, mot_de_passe_admin=_MOT_DE_PASSE)


def test_desactiver_preserve_l_auteur_et_le_dernier_admin(base, administrateur: User) -> None:
    compte = _ajouter(base, "Accueil")
    with Session(base) as session:
        session.add(Historique(user_id=compte.id, description="Action de test", date=datetime.now(UTC)))
        session.commit()

    definir_compte_actif(compte.id, False, mot_de_passe_admin=_MOT_DE_PASSE)
    with pytest.raises(IdentifiantsInvalides):
        verifier_releve("navigateur", compte.id, _MOT_DE_PASSE)
    with Session(base) as session:
        assert authenticate(session, compte.email, _MOT_DE_PASSE) is not None
        assert adhesion_utilisateur(compte.id, hotel_id_courant()) is None
        assert hotels_actifs_utilisateur(compte.id) == []
        assert session.exec(select(Historique)).one().user.nom == "Accueil"
    with pytest.raises(ErreurCompte, match="rester actif"):
        definir_compte_actif(administrateur.id, False, mot_de_passe_admin=_MOT_DE_PASSE)
    definir_compte_actif(compte.id, True, mot_de_passe_admin=_MOT_DE_PASSE)
    assert verifier_releve("navigateur", compte.id, _MOT_DE_PASSE).id == compte.id


def test_admin_peut_changer_l_email_d_un_utilisateur_et_son_propre_email(
    base, administrateur: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PIN_SECRET", "cle-de-test")
    compte = _ajouter(base, "Accueil")
    modifier_pin(compte.id, "0042", mot_de_passe_admin=_MOT_DE_PASSE)
    with Session(base) as session:
        session.add(Historique(user_id=compte.id, description="Action conservée", date=datetime.now(UTC)))
        session.commit()

    modifier_email(compte.id, "  Nouvel.Accueil@Example.Test ", mot_de_passe_admin=_MOT_DE_PASSE)
    assert next(c for c in lister_comptes() if c.id == compte.id).email == "nouvel.accueil@example.test"
    with Session(base) as session:
        assert authenticate(session, "accueil@example.test", _MOT_DE_PASSE) is None
        assert authenticate(session, "nouvel.accueil@example.test", _MOT_DE_PASSE).id == compte.id
        historique = session.exec(select(Historique)).one()
        assert historique.user_id == compte.id
        assert historique.user.email == "nouvel.accueil@example.test"
    assert verifier_releve("navigateur", compte.id, "0042").id == compte.id

    # Resoumettre le même email normalisé ne lève pas d'erreur de doublon.
    modifier_email(compte.id, "  NOUVEL.ACCUEIL@example.test  ", mot_de_passe_admin=_MOT_DE_PASSE)

    # Un compte désactivé dans l'établissement garde un email modifiable.
    definir_compte_actif(compte.id, False, mot_de_passe_admin=_MOT_DE_PASSE)
    modifier_email(compte.id, "accueil.inactif@example.test", mot_de_passe_admin=_MOT_DE_PASSE)
    assert next(c for c in lister_comptes() if c.id == compte.id).email == "accueil.inactif@example.test"

    # L'administrateur peut aussi modifier son propre email.
    modifier_email(administrateur.id, "  Patron@Example.Test ", mot_de_passe_admin=_MOT_DE_PASSE)
    assert next(c for c in lister_comptes() if c.id == administrateur.id).email == "patron@example.test"
    with Session(base) as session:
        assert authenticate(session, "patron@example.test", _MOT_DE_PASSE).id == administrateur.id


def test_modifier_email_valide_format_unicite_et_existence(base, administrateur: User) -> None:
    compte = _ajouter(base, "Accueil")
    autre = _ajouter(base, "Caisse")

    for email_invalide in ("", "   ", "sans-arobase", "@example.test", "nom@", "a b@example.test", "a@@example.test"):
        with pytest.raises(ErreurCompte, match="invalide"):
            modifier_email(compte.id, email_invalide, mot_de_passe_admin=_MOT_DE_PASSE)

    with pytest.raises(ErreurCompte, match="existe déjà"):
        modifier_email(compte.id, f"  {autre.email.upper()} ", mot_de_passe_admin=_MOT_DE_PASSE)

    with Session(base) as session:
        assert session.get(User, compte.id).email == "accueil@example.test"

    with pytest.raises(ErreurCompte, match="n'existe plus"):
        modifier_email(999_999, "libre@example.test", mot_de_passe_admin=_MOT_DE_PASSE)


async def test_page_admin_cree_et_desactive_un_compte(
    user: UtilisateurNiceGUI, base, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin = _ajouter(base, "Admin", administrateur=True)
    monkeypatch.setenv("PIN_SECRET", "cle-de-test")
    await user.open(f"/login?redirect_to={_CHEMIN}")
    user.find("Email").type(admin.email)
    user.find("Mot de passe").type(_MOT_DE_PASSE)
    user.find("Se connecter").click()
    await user.should_see("Créer un compte")
    user.find("Créer un compte").click()
    user.find("Nom").type("Accueil")
    user.find("Email").type("accueil@example.test")
    user.find("Mot de passe du nouveau compte").type(_MOT_DE_PASSE)
    user.find("Confirmer le mot de passe du nouveau compte").type(_MOT_DE_PASSE)
    user.find("Code PIN (facultatif)").type("0042")
    user.find("Votre mot de passe complet").type(_MOT_DE_PASSE)
    user.find(marker="confirmer-operation-compte").click()
    await user.should_see("Compte créé.")
    await user.should_see("PIN configuré")

    with Session(base) as session:
        accueil = session.exec(select(User).where(User.email == "accueil@example.test")).one()
    with user.scope(marker=f"utilisateur-{accueil.id}"):
        user.find("Désactiver").click()
    user.find("Votre mot de passe complet").type(_MOT_DE_PASSE)
    user.find(marker="confirmer-operation-compte").click()
    await user.should_see("Compte désactivé.")
    await user.should_see("Réactiver")
    with user.scope(marker=f"utilisateur-{accueil.id}"):
        await user.should_see("Réactiver")


async def test_page_admin_promeut_un_utilisateur_comme_administrateur(user: UtilisateurNiceGUI, base) -> None:
    admin = _ajouter(base, "Admin", administrateur=True)
    accueil = _ajouter(base, "Accueil")
    ancien = _ajouter(base, "Ancien")
    hotel_id = hotel_id_courant()
    with Session(base) as session:
        session.get(UtilisateurHotel, (ancien.id, hotel_id)).actif = False
        session.commit()

    await user.open(f"/login?redirect_to={_CHEMIN}")
    user.find("Email").type(admin.email)
    user.find("Mot de passe").type(_MOT_DE_PASSE)
    user.find("Se connecter").click()
    await user.should_see(accueil.email, retries=30)
    with user.scope(marker=f"utilisateur-{admin.id}"):
        await user.should_not_see("Promouvoir administrateur")
    with user.scope(marker=f"utilisateur-{ancien.id}"):
        await user.should_not_see("Promouvoir administrateur")
    with user.scope(marker=f"utilisateur-{accueil.id}"):
        await user.should_see("Personnel")
        await user.should_see("Promouvoir administrateur")
        user.find(marker=f"promouvoir-admin-{accueil.id}").click()
    await user.should_see(f"Promouvoir {accueil.nom} administrateur")
    user.find("Votre mot de passe complet").type("incorrect")
    user.find(marker="confirmer-operation-compte").click()
    await user.should_see("Votre mot de passe est incorrect.")
    with Session(base) as session:
        assert session.get(UtilisateurHotel, (accueil.id, hotel_id)).est_admin is False

    user.find("Votre mot de passe complet").type(_MOT_DE_PASSE)
    user.find(marker="confirmer-operation-compte").click()
    await user.should_see("Compte promu administrateur.")
    await user.should_not_see(marker=f"promouvoir-admin-{accueil.id}")
    with user.scope(marker=f"utilisateur-{accueil.id}"):
        await user.should_see("Administrateur")
        await user.should_not_see("Promouvoir administrateur")

    with user.client:
        releve = user.client.storage.get("releve")
        if releve is not None:
            releve.deconnecter()
        else:
            logout_user()
    await user.open(f"/login?redirect_to={_CHEMIN}")
    user.find("Email").type(accueil.email)
    user.find("Mot de passe").type(_MOT_DE_PASSE)
    user.find("Se connecter").click()
    await user.should_see("Créer un compte", retries=30)


async def test_page_admin_modifie_l_email_d_un_compte(user: UtilisateurNiceGUI, base) -> None:
    admin = _ajouter(base, "Admin", administrateur=True)
    accueil = _ajouter(base, "Accueil")
    await user.open(f"/login?redirect_to={_CHEMIN}")
    user.find("Email").type(admin.email)
    user.find("Mot de passe").type(_MOT_DE_PASSE)
    user.find("Se connecter").click()
    await user.should_see(accueil.email)

    with user.scope(marker=f"utilisateur-{accueil.id}"):
        user.find("Modifier l'email").click()
    user.find("Nouvel email").clear().type(admin.email)
    user.find("Votre mot de passe complet").type(_MOT_DE_PASSE)
    user.find(marker="confirmer-operation-compte").click()
    await user.should_see("Un compte existe déjà avec cet email.")

    user.find("Nouvel email").clear().type("nouvel.accueil@example.test")
    user.find("Votre mot de passe complet").type(_MOT_DE_PASSE)
    user.find(marker="confirmer-operation-compte").click()
    await user.should_see("Email mis à jour.")
    with user.scope(marker=f"utilisateur-{accueil.id}"):
        await user.should_see("nouvel.accueil@example.test")

    with Session(base) as session:
        assert session.get(User, accueil.id).email == "nouvel.accueil@example.test"
        assert authenticate(session, accueil.email, _MOT_DE_PASSE) is None
        assert authenticate(session, "nouvel.accueil@example.test", _MOT_DE_PASSE).id == accueil.id


async def test_page_utilisateurs_est_interdite_au_personnel(user: UtilisateurNiceGUI, base) -> None:
    accueil = _ajouter(base, "Accueil")
    await user.open("/login")
    user.find("Email").type(accueil.email)
    user.find("Mot de passe").type(_MOT_DE_PASSE)
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)
    reponse = await user.http_client.get(_CHEMIN)
    assert reponse.status_code == 403
    assert reponse.headers["content-type"].startswith("text/html")
    assert "Accès refusé" in reponse.text
    assert "demandez à un administrateur" in reponse.text
    assert 'id="retour" href="/"' in reponse.text
    assert "window.location.replace" in reponse.text

    # Adresse inconnue : même présentation pour la navigation, comportement d'origine sinon.
    navigation = {"accept": "text/html"}
    inconnue = await user.http_client.get("/page-inconnue", headers=navigation)
    assert inconnue.status_code == 404
    assert "Cette page n’existe pas." in inconnue.text
    assert 'id="retour" href="/"' in inconnue.text
    facture = await user.http_client.get("/factures/inconnue.pdf", headers=navigation)
    assert facture.status_code == 404
    assert "Facture introuvable" in facture.text
    assert 'id="retour"' in facture.text
    public = await user.http_client.get("/p/lien/inconnu", headers=navigation)
    assert public.status_code == 404
    assert 'id="retour"' not in public.text


def test_page_erreur_echappe_le_message() -> None:
    page = reponse_acces_refuse("<script>alert(1)</script>").body.decode()
    assert "<script>alert(1)" not in page
    assert "&lt;script&gt;alert(1)" in page
