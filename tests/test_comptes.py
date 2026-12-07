from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from functools import partial

import pytest
from nicegui.testing import User as UtilisateurNiceGUI
from sqlmodel import Session, create_engine, select

from ma_receptionniste import comptes, db
from ma_receptionniste.auth import authenticate, hash_password, register_user, verify_password
from ma_receptionniste.comptes import (
    AccesUtilisateursRefuse,
    ErreurCompte,
    IdentifiantsInvalides,
    TentativesBloquees,
    creer_compte,
    definir_compte_actif,
    lister_comptes,
    modifier_pin,
    verifier_releve,
)
from ma_receptionniste.models import Historique, User

_MOT_DE_PASSE = "mot-de-passe-de-test"
_CHEMIN = "/parametres/utilisateurs"


def _ajouter(base, nom: str, *, administrateur: bool = False) -> User:
    with Session(base) as session:
        compte = register_user(session, f"{nom.lower()}@example.test", nom, _MOT_DE_PASSE)
        if administrateur:
            compte.est_admin = True
            session.commit()
            session.refresh(compte)
        return compte


@pytest.fixture
def administrateur(base, monkeypatch: pytest.MonkeyPatch) -> User:
    admin = _ajouter(base, "Admin", administrateur=True)
    monkeypatch.setattr(comptes, "current_user", lambda: admin)
    return admin


def test_un_ancien_compte_garde_son_mot_de_passe(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    moteur = create_engine(f"sqlite:///{tmp_path / 'ancien.db'}")
    with moteur.begin() as connexion:
        connexion.exec_driver_sql(
            "CREATE TABLE user (id INTEGER PRIMARY KEY, email VARCHAR NOT NULL, "
            "nom VARCHAR NOT NULL, password_hash VARCHAR NOT NULL, cree_le DATETIME NOT NULL)"
        )
        connexion.exec_driver_sql(
            "INSERT INTO user VALUES (1, ?, 'Réception', ?, '2026-01-01 10:00:00')",
            ("reception@example.test", hash_password(_MOT_DE_PASSE)),
        )
    db.create_db_and_tables(moteur)
    db.create_db_and_tables(moteur)
    monkeypatch.setattr(db, "engine", moteur)
    monkeypatch.delenv("STORAGE_SECRET", raising=False)

    compte = verifier_releve("navigateur", 1, _MOT_DE_PASSE)

    assert (compte.nom, compte.actif, compte.est_admin, compte.code_pin_hash) == ("Réception", True, False, None)
    with Session(moteur) as session:
        assert authenticate(session, "reception@example.test", _MOT_DE_PASSE).id == 1


def test_le_pin_est_distinct_du_mot_de_passe_et_peut_etre_retire(
    base, administrateur: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("STORAGE_SECRET", "cle-de-test")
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
        assert not verify_password("0042", connecte.code_pin_hash)

    modifier_pin(compte.id, "0012", mot_de_passe_admin=_MOT_DE_PASSE)
    with pytest.raises(IdentifiantsInvalides):
        verifier_releve("navigateur", compte.id, "0042")
    assert verifier_releve("navigateur", compte.id, "0012").id == compte.id
    monkeypatch.setenv("STORAGE_SECRET", "autre-cle-de-test")
    with pytest.raises(IdentifiantsInvalides):
        verifier_releve("navigateur", compte.id, "0012")
    modifier_pin(compte.id, None, mot_de_passe_admin=_MOT_DE_PASSE)
    assert verifier_releve("navigateur", compte.id, _MOT_DE_PASSE).id == compte.id


def test_un_pin_invalide_ou_sans_secret_ne_cree_pas_de_compte(
    base, administrateur: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("STORAGE_SECRET", "cle-de-test")
    for code in ("123", "12345", "１２３４", "٠١٢٣", "1234 "):
        with pytest.raises(ErreurCompte):
            creer_compte("accueil@example.test", "Accueil", _MOT_DE_PASSE, code, mot_de_passe_admin=_MOT_DE_PASSE)
        assert [compte.id for compte in lister_comptes()] == [administrateur.id]

    monkeypatch.delenv("STORAGE_SECRET")
    with pytest.raises(ErreurCompte, match="STORAGE_SECRET"):
        creer_compte("accueil@example.test", "Accueil", _MOT_DE_PASSE, "0042", mot_de_passe_admin=_MOT_DE_PASSE)
    creer_compte("accueil@example.test", "Accueil", _MOT_DE_PASSE, "", mot_de_passe_admin=_MOT_DE_PASSE)
    compte = next(compte for compte in lister_comptes() if compte.nom == "Accueil")
    assert verifier_releve("navigateur", compte.id, _MOT_DE_PASSE).id == compte.id
    with pytest.raises(ErreurCompte, match="STORAGE_SECRET"):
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


def test_les_echecs_simultanes_sont_comptes_et_persistent(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    url = f"sqlite:///{tmp_path / 'concurrence.db'}"
    moteur = create_engine(url)
    db.create_db_and_tables(moteur)
    monkeypatch.setattr(db, "engine", moteur)
    compte = _ajouter(moteur, "Accueil")

    def tenter(numero: int) -> type[Exception]:
        with pytest.raises((IdentifiantsInvalides, TentativesBloquees)) as erreur:
            verifier_releve(f"navigateur-{numero}", compte.id, "incorrect")
        return erreur.type

    with ThreadPoolExecutor(max_workers=8) as pool:
        resultats = list(pool.map(tenter, range(8)))

    assert resultats.count(IdentifiantsInvalides) == 5
    assert resultats.count(TentativesBloquees) == 3
    moteur.dispose()
    monkeypatch.setattr(db, "engine", create_engine(url))
    with pytest.raises(TentativesBloquees):
        verifier_releve("apres-redemarrage", compte.id, _MOT_DE_PASSE)


def test_les_mutations_exigent_le_role_actif_et_le_mot_de_passe_complet(
    base, administrateur: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("STORAGE_SECRET", "cle-de-test")
    compte = _ajouter(base, "Accueil")
    modifier_pin(administrateur.id, "0042", mot_de_passe_admin=_MOT_DE_PASSE)
    operations = (
        partial(creer_compte, "caisse@example.test", "Caisse", _MOT_DE_PASSE, ""),
        partial(modifier_pin, compte.id, "0012"),
        partial(definir_compte_actif, compte.id, False),
    )
    for operation in operations:
        with pytest.raises(ErreurCompte, match="mot de passe"):
            operation(mot_de_passe_admin="0042")
    assert {(c.nom, c.actif, c.pin_configure) for c in lister_comptes()} == {
        ("Admin", True, True),
        ("Accueil", True, False),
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


def test_desactiver_preserve_l_auteur_et_le_dernier_admin(base, administrateur: User) -> None:
    compte = _ajouter(base, "Accueil")
    with Session(base) as session:
        session.add(Historique(user_id=compte.id, description="Action de test", date=datetime.now(UTC)))
        session.commit()

    definir_compte_actif(compte.id, False, mot_de_passe_admin=_MOT_DE_PASSE)
    with pytest.raises(IdentifiantsInvalides):
        verifier_releve("navigateur", compte.id, _MOT_DE_PASSE)
    with Session(base) as session:
        assert authenticate(session, compte.email, _MOT_DE_PASSE) is None
        assert session.exec(select(Historique)).one().user.nom == "Accueil"
    with pytest.raises(ErreurCompte, match="rester actif"):
        definir_compte_actif(administrateur.id, False, mot_de_passe_admin=_MOT_DE_PASSE)
    definir_compte_actif(compte.id, True, mot_de_passe_admin=_MOT_DE_PASSE)
    assert verifier_releve("navigateur", compte.id, _MOT_DE_PASSE).id == compte.id


async def test_page_admin_cree_et_desactive_un_compte(
    user: UtilisateurNiceGUI, base, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin = _ajouter(base, "Admin", administrateur=True)
    monkeypatch.setenv("STORAGE_SECRET", "cle-de-test")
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


async def test_page_utilisateurs_est_interdite_au_personnel(user: UtilisateurNiceGUI, base) -> None:
    accueil = _ajouter(base, "Accueil")
    await user.open("/login")
    user.find("Email").type(accueil.email)
    user.find("Mot de passe").type(_MOT_DE_PASSE)
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)
    reponse = await user.http_client.get(_CHEMIN)
    assert reponse.status_code == 403
