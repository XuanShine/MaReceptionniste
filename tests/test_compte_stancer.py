"""Tests du compte Stancer plateforme, de l'identité vendeur, des CGV, de l'UI admin et de la RLS abonnement."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest
from nicegui import ui
from nicegui.testing import User
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from ma_receptionniste import administration, compte_stancer, db
from ma_receptionniste.administration import AccesSuperAdminRefuse, ErreurAdministration, creer_hotel_avec_admin
from ma_receptionniste.auth import register_user
from ma_receptionniste.compte_stancer import (
    VERSION_CGV,
    EtatCompteStancer,
    Vendeur,
    compte_courant,
    enregistrer_cle_stancer,
    enregistrer_vendeur,
    etat_compte_stancer,
    lire_vendeur,
    mode_courant,
    ouvrir_client_stancer,
    souscription_ouverte,
    texte_cgv,
)
from ma_receptionniste.db import get_session, get_session_globale
from ma_receptionniste.models import (
    Abonnement,
    ConfigurationAbonnementPlateforme,
    ModeEnvironnementPaiement,
    PaiementAbonnement,
    StatutAbonnement,
    StatutPaiementAbonnement,
    TypePaiementAbonnement,
)
from ma_receptionniste.stancer import CleStancerRefusee, IdentiteStancer, mode_de_cle
from ma_receptionniste.tenant import contexte_hotel

_MDP_SUPER = "SuperAdminStancer2026!"
_MDP_HOTEL = "HotelAdminStancer2026!"
_CLE_TEST_1 = "stest_11111111111111111111111111"
_CLE_TEST_2 = "stest_22222222222222222222222222"
_CLE_PROD_1 = "sprod_11111111111111111111111111"


def _el(user: User, marque: str):
    [trouve] = user.find(marker=marque).elements
    return trouve


def _creer_super_admin(email: str = "super@stancer-admin.fr") -> db.User:
    with get_session_globale() as session:
        compte = register_user(
            session,
            email,
            "Super Admin",
            _MDP_SUPER,
            est_super_admin=True,
            rattacher_hotel=False,
        )
        session.commit()
        session.refresh(compte)
        session.expunge(compte)
        return compte


async def _connecter_super_admin(user: User, email: str) -> None:
    await user.open("/login")
    user.find("Email").type(email)
    user.find("Mot de passe").type(_MDP_SUPER)
    user.find("Se connecter").click()
    await user.should_see("Administration de la plateforme", retries=30)


def _vendeur_complet() -> Vendeur:
    return Vendeur(
        denomination="Ma Réceptionniste",
        forme_juridique="SAS",
        capital="10 000 €",
        adresse="10 rue de la Paix\n75001 Paris",
        siren="123 456 789",
        immatriculation="RCS Paris B 123 456 789",
        numero_tva="FR12123456789",
        email="contact@mareceptionniste.fr",
        telephone="01 23 45 67 89",
    )


class _FauxClientStancer:
    def __init__(self, cle: str, reponses: dict[str, IdentiteStancer | Exception]) -> None:
        self._mode = mode_de_cle(cle)
        self._cle = cle
        self._reponses = reponses

    def __enter__(self) -> _FauxClientStancer:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def ping(self) -> IdentiteStancer:
        resultat = self._reponses.get(self._cle)
        if resultat is None:
            raise CleStancerRefusee("Clé Stancer refusée : Invalid token")
        if isinstance(resultat, Exception):
            raise resultat
        return resultat


def _patcher_stancer(
    monkeypatch: pytest.MonkeyPatch,
    reponses: dict[str, IdentiteStancer | Exception],
) -> None:
    monkeypatch.setattr(compte_stancer, "ClientStancer", lambda cle: _FauxClientStancer(cle, reponses))


def test_droits_et_mot_de_passe_super_admin(hotel_defaut_id: int, monkeypatch: pytest.MonkeyPatch) -> None:
    super_admin = _creer_super_admin()
    with get_session(hotel_defaut_id) as session:
        admin_hotel = register_user(
            session, "admin@stancer.fr", "Admin", _MDP_HOTEL, hotel_id=hotel_defaut_id, est_admin=True
        )
        employe = register_user(
            session, "emp@stancer.fr", "Employé", _MDP_HOTEL, hotel_id=hotel_defaut_id, est_admin=False
        )
        session.commit()
        session.refresh(admin_hotel)
        session.refresh(employe)
        session.expunge(admin_hotel)
        session.expunge(employe)

    for compte in (None, employe, admin_hotel):
        monkeypatch.setattr(administration, "current_user", lambda u=compte: u)
        with pytest.raises(AccesSuperAdminRefuse):
            etat_compte_stancer()
        with pytest.raises(AccesSuperAdminRefuse):
            enregistrer_cle_stancer(_CLE_TEST_1, mot_de_passe_super_admin=_MDP_SUPER)
        with pytest.raises(AccesSuperAdminRefuse):
            compte_stancer.tester_cle_stancer()
        with pytest.raises(AccesSuperAdminRefuse):
            enregistrer_vendeur(_vendeur_complet(), mot_de_passe_super_admin=_MDP_SUPER)

    monkeypatch.setattr(administration, "current_user", lambda: super_admin)
    assert etat_compte_stancer() == EtatCompteStancer(
        enregistree=False, mode=None, modifie_le=None, vendeur=Vendeur()
    )

    with pytest.raises(ErreurAdministration, match="mot de passe"):
        enregistrer_cle_stancer(_CLE_TEST_1, mot_de_passe_super_admin="mauvais")
    with pytest.raises(ErreurAdministration, match="mot de passe"):
        enregistrer_vendeur(_vendeur_complet(), mot_de_passe_super_admin="mauvais")


def test_cle_chiffree_refusee_mode_incoherent_et_lecture_sans_droits(monkeypatch: pytest.MonkeyPatch) -> None:
    super_admin = _creer_super_admin()
    monkeypatch.setattr(administration, "current_user", lambda: super_admin)

    reponses: dict[str, IdentiteStancer | Exception] = {
        _CLE_TEST_1: IdentiteStancer(mode=ModeEnvironnementPaiement.test, compte="acct_1"),
        _CLE_TEST_2: IdentiteStancer(mode=ModeEnvironnementPaiement.production, compte="acct_1"),
    }
    _patcher_stancer(monkeypatch, reponses)

    # Clé refusée par Stancer -> non enregistrée
    with pytest.raises(ErreurAdministration, match="refusée"):
        enregistrer_cle_stancer("stest_inconnue_1234567890", mot_de_passe_super_admin=_MDP_SUPER)
    assert mode_courant() is None
    assert souscription_ouverte() is False

    # Mode renvoyé par ping incohérent avec le préfixe -> non enregistrée
    with pytest.raises(ErreurAdministration, match="ne correspond pas au préfixe"):
        enregistrer_cle_stancer(_CLE_TEST_2, mot_de_passe_super_admin=_MDP_SUPER)
    assert mode_courant() is None

    # Enregistrement réussi -> chiffrée en base, une seule ligne id=1
    etat = enregistrer_cle_stancer(f"  {_CLE_TEST_1}  ", mot_de_passe_super_admin=_MDP_SUPER)
    assert etat.enregistree is True
    assert etat.mode == ModeEnvironnementPaiement.test
    assert etat.modifie_le is not None
    assert etat.souscription_ouverte is False

    with get_session_globale() as session:
        lignes = session.exec(select(ConfigurationAbonnementPlateforme)).all()
        assert len(lignes) == 1
        assert lignes[0].id == 1
        assert lignes[0].cle_stancer_chiffree is not None
        assert _CLE_TEST_1 not in lignes[0].cle_stancer_chiffree
        assert lignes[0].compte_stancer == "acct_1"

    assert compte_stancer.tester_cle_stancer() == IdentiteStancer(
        mode=ModeEnvironnementPaiement.test, compte="acct_1"
    )

    # Fonctions sans contrôle super-admin
    monkeypatch.setattr(administration, "current_user", lambda: None)
    assert mode_courant() == ModeEnvironnementPaiement.test
    assert compte_courant() == (ModeEnvironnementPaiement.test, "acct_1")
    assert souscription_ouverte() is False
    with ouvrir_client_stancer() as client:
        assert client.ping().compte == "acct_1"

    # Clé corrompue -> ErreurAdministration
    with get_session_globale() as session:
        config = session.get(ConfigurationAbonnementPlateforme, 1)
        assert config is not None
        config.cle_stancer_chiffree = "corrompue"
        session.add(config)
        session.commit()
    with pytest.raises(ErreurAdministration, match="illisible"):
        ouvrir_client_stancer()


def test_refus_remplacement_cle_avec_abonnement_en_cours(
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    super_admin = _creer_super_admin()
    monkeypatch.setattr(administration, "current_user", lambda: super_admin)

    reponses: dict[str, IdentiteStancer | Exception] = {
        _CLE_TEST_1: IdentiteStancer(mode=ModeEnvironnementPaiement.test, compte="acct_1"),
        _CLE_TEST_2: IdentiteStancer(mode=ModeEnvironnementPaiement.test, compte="acct_1"),
        "stest_autre_compte_1234567890": IdentiteStancer(mode=ModeEnvironnementPaiement.test, compte="acct_2"),
        _CLE_PROD_1: IdentiteStancer(mode=ModeEnvironnementPaiement.production, compte="acct_1"),
    }
    _patcher_stancer(monkeypatch, reponses)

    enregistrer_cle_stancer(_CLE_TEST_1, mot_de_passe_super_admin=_MDP_SUPER)

    with contexte_hotel(hotel_defaut_id), get_session(hotel_defaut_id) as session:
        session.add(
            Abonnement(
                hotel_id=hotel_defaut_id,
                statut=StatutAbonnement.actif,
                mode=ModeEnvironnementPaiement.test,
                cgv_version=VERSION_CGV,
                cgv_acceptees_le=datetime.now(UTC),
            )
        )
        session.commit()

    # Même mode et même compte (rotation de clé) -> autorisé
    enregistrer_cle_stancer(_CLE_TEST_2, mot_de_passe_super_admin=_MDP_SUPER)

    # Compte différent -> refusé
    with pytest.raises(
        ErreurAdministration,
        match="Des abonnements en cours utilisent la clé actuelle : cette clé ne permettrait plus de les débiter.",
    ):
        enregistrer_cle_stancer("stest_autre_compte_1234567890", mot_de_passe_super_admin=_MDP_SUPER)

    # Mode différent -> refusé
    with pytest.raises(
        ErreurAdministration,
        match="Des abonnements en cours utilisent la clé actuelle : cette clé ne permettrait plus de les débiter.",
    ):
        enregistrer_cle_stancer(_CLE_PROD_1, mot_de_passe_super_admin=_MDP_SUPER)

    # Une fois résilié -> changement de compte autorisé
    with contexte_hotel(hotel_defaut_id), get_session(hotel_defaut_id) as session:
        abo = session.get(Abonnement, hotel_defaut_id)
        assert abo is not None
        abo.statut = StatutAbonnement.resilie
        session.add(abo)
        session.commit()

    etat = enregistrer_cle_stancer("stest_autre_compte_1234567890", mot_de_passe_super_admin=_MDP_SUPER)
    assert etat.enregistree is True


def test_refus_remplacement_cle_avec_paiement_ou_remboursement_en_cours(
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    super_admin = _creer_super_admin()
    monkeypatch.setattr(administration, "current_user", lambda: super_admin)

    reponses: dict[str, IdentiteStancer | Exception] = {
        _CLE_TEST_1: IdentiteStancer(mode=ModeEnvironnementPaiement.test, compte="acct_1"),
        _CLE_TEST_2: IdentiteStancer(mode=ModeEnvironnementPaiement.test, compte="acct_1"),
        "stest_autre_compte_1234567890": IdentiteStancer(mode=ModeEnvironnementPaiement.test, compte="acct_2"),
        _CLE_PROD_1: IdentiteStancer(mode=ModeEnvironnementPaiement.production, compte="acct_1"),
    }
    _patcher_stancer(monkeypatch, reponses)

    enregistrer_cle_stancer(_CLE_TEST_1, mot_de_passe_super_admin=_MDP_SUPER)
    assert compte_courant() == (ModeEnvironnementPaiement.test, "acct_1")

    # Même sans abonnement actif (résilié), un paiement en_cours du compte actuel bloque le changement de clé
    with contexte_hotel(hotel_defaut_id), get_session(hotel_defaut_id) as session:
        session.add(
            Abonnement(
                hotel_id=hotel_defaut_id,
                statut=StatutAbonnement.resilie,
                mode=ModeEnvironnementPaiement.test,
                compte_stancer="acct_1",
                cgv_version=VERSION_CGV,
                cgv_acceptees_le=datetime.now(UTC),
            )
        )
        paiement_en_cours = PaiementAbonnement(
            hotel_id=hotel_defaut_id,
            type_paiement=TypePaiementAbonnement.mensualite,
            statut=StatutPaiementAbonnement.en_cours,
            mode=ModeEnvironnementPaiement.test,
            compte_stancer="acct_1",
            periode_debut=date(2027, 1, 1),
            periode_fin=date(2027, 1, 31),
            nb_chambres=5,
            montant_ht_centimes=2000,
            taux_tva_pour_mille=200,
            montant_tva_centimes=400,
            montant_ttc_centimes=2400,
        )
        session.add(paiement_en_cours)
        session.commit()
        paiement_id = paiement_en_cours.id

    # Rotation sur le même compte -> autorisée
    enregistrer_cle_stancer(_CLE_TEST_2, mot_de_passe_super_admin=_MDP_SUPER)

    # Changement de compte ou de mode -> refusé
    with pytest.raises(ErreurAdministration, match="paiements ou remboursements en cours"):
        enregistrer_cle_stancer("stest_autre_compte_1234567890", mot_de_passe_super_admin=_MDP_SUPER)
    with pytest.raises(ErreurAdministration, match="paiements ou remboursements en cours"):
        enregistrer_cle_stancer(_CLE_PROD_1, mot_de_passe_super_admin=_MDP_SUPER)

    # Une fois payé, ajout d'un remboursement demandé non terminé -> bloque aussi
    with contexte_hotel(hotel_defaut_id), get_session(hotel_defaut_id) as session:
        p = session.get(PaiementAbonnement, paiement_id)
        assert p is not None
        p.statut = StatutPaiementAbonnement.paye
        session.add(p)
        remb = PaiementAbonnement(
            hotel_id=hotel_defaut_id,
            type_paiement=TypePaiementAbonnement.installation,
            statut=StatutPaiementAbonnement.paye,
            mode=ModeEnvironnementPaiement.test,
            compte_stancer="acct_1",
            montant_ht_centimes=5000,
            taux_tva_pour_mille=200,
            montant_tva_centimes=1000,
            montant_ttc_centimes=6000,
            remboursement_demande_le=datetime.now(UTC),
            rembourse_le=None,
        )
        session.add(remb)
        session.commit()
        remb_id = remb.id

    with pytest.raises(ErreurAdministration, match="paiements ou remboursements en cours"):
        enregistrer_cle_stancer("stest_autre_compte_1234567890", mot_de_passe_super_admin=_MDP_SUPER)

    # Une fois le remboursement terminé -> changement autorisé
    with contexte_hotel(hotel_defaut_id), get_session(hotel_defaut_id) as session:
        r = session.get(PaiementAbonnement, remb_id)
        assert r is not None
        r.statut = StatutPaiementAbonnement.rembourse
        r.rembourse_le = datetime.now(UTC)
        session.add(r)
        session.commit()

    etat = enregistrer_cle_stancer("stest_autre_compte_1234567890", mot_de_passe_super_admin=_MDP_SUPER)
    assert etat.enregistree is True
    assert compte_courant() == (ModeEnvironnementPaiement.test, "acct_2")


def test_vendeur_validation_texte_cgv_et_souscription_ouverte(monkeypatch: pytest.MonkeyPatch) -> None:
    super_admin = _creer_super_admin()
    monkeypatch.setattr(administration, "current_user", lambda: super_admin)
    _patcher_stancer(
        monkeypatch,
        {_CLE_TEST_1: IdentiteStancer(mode=ModeEnvironnementPaiement.test, compte="acct_1")},
    )

    complet = _vendeur_complet()

    # Champs obligatoires manquants
    for champ in ("denomination", "adresse", "siren", "numero_tva", "email"):
        incomplet = Vendeur(**{**complet.__dict__, champ: "   "})
        with pytest.raises(ErreurAdministration, match="obligatoire"):
            enregistrer_vendeur(incomplet, mot_de_passe_super_admin=_MDP_SUPER)

    # SIREN invalide
    for mauvais_siren in ("12345", "1234567890", "12345678A"):
        with pytest.raises(ErreurAdministration, match="9 chiffres"):
            enregistrer_vendeur(
                Vendeur(**{**complet.__dict__, "siren": mauvais_siren}),
                mot_de_passe_super_admin=_MDP_SUPER,
            )

    # E-mail invalide
    with pytest.raises(ErreurAdministration, match="e-mail"):
        enregistrer_vendeur(
            Vendeur(**{**complet.__dict__, "email": "pas-un-email"}),
            mot_de_passe_super_admin=_MDP_SUPER,
        )

    # Enregistrement avec caractères Markdown/HTML dangereux -> échappés dans texte_cgv
    vendeur_piege = Vendeur(
        denomination="  **Ma Réceptionniste** <script>alert(1)</script> {version} ",
        forme_juridique="SAS",
        capital="10 000 €",
        adresse="10 rue [test](https://evil.fr)\n75001 Paris",
        siren="123 456 789",
        immatriculation="RCS Paris",
        numero_tva="FR12123456789",
        email="Contact@MaReceptionniste.fr",
        telephone="01 23 45 67 89",
    )
    etat = enregistrer_vendeur(vendeur_piege, mot_de_passe_super_admin=_MDP_SUPER)
    assert etat.vendeur.complet is True
    assert etat.vendeur.siren == "123456789"
    assert etat.vendeur.email == "contact@mareceptionniste.fr"
    assert souscription_ouverte() is False

    # Après ajout de la clé -> souscription ouverte
    enregistrer_cle_stancer(_CLE_TEST_1, mot_de_passe_super_admin=_MDP_SUPER)
    assert souscription_ouverte() is True
    assert lire_vendeur().siren == "123456789"

    # En production sans SMTP -> souscription fermée ; avec SMTP_HOST -> ouverte
    monkeypatch.setenv("APP_ENV", "prod")
    monkeypatch.delenv("SMTP_HOST", raising=False)
    assert souscription_ouverte() is False
    monkeypatch.setenv("SMTP_HOST", "smtp.example.com")
    assert souscription_ouverte() is True

    cgv = texte_cgv()
    assert VERSION_CGV in cgv
    assert "{version}" not in cgv
    assert "{identite}" not in cgv
    assert "<script>" not in cgv
    assert "&lt;script&gt;" in cgv
    assert r"\*\*Ma Réceptionniste\*\*" in cgv
    assert r"\[test\]\(https://evil.fr\)" in cgv
    assert "SIREN : 123456789" in cgv
    assert "contact@mareceptionniste.fr" in cgv


@pytest.mark.usefixtures("notify_realiste")
async def test_ui_super_admin_compte_stancer_et_vendeur(
    user: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _creer_super_admin("super@ui-stancer.fr")
    _patcher_stancer(
        monkeypatch,
        {_CLE_TEST_1: IdentiteStancer(mode=ModeEnvironnementPaiement.test, compte="acct_ui")},
    )
    await _connecter_super_admin(user, "super@ui-stancer.fr")

    await user.should_see(marker="compte-stancer", retries=30)
    with user.scope(marker="compte-stancer"):
        await user.should_see("Compte Stancer")
        await user.should_see("Aucune clé")
        await user.should_see("Vendeur à compléter")
        await user.should_see(
            "Les hôtels pourront s'abonner quand la clé et les informations du vendeur seront enregistrées."
        )
        await user.should_see("Enregistrer la clé")
        await user.should_see("Informations du vendeur")
        await user.should_see("Voir les CGV")
        await user.should_not_see(marker="tester-cle-stancer")
        await user.should_not_see(marker="stancer-emails-absents")

    # Dialogue clé Stancer : mauvais mot de passe puis succès
    user.find(marker="modifier-cle-stancer").click()
    await user.should_see("Enregistrer la clé Stancer", retries=30)
    assert _el(user, "cle-stancer")._props.get("autocomplete") == "off"

    user.find(marker="cle-stancer").type(_CLE_TEST_1)
    user.find(marker="cle-stancer-mdp").type("mauvais-mdp")
    user.find(marker="cle-stancer-valider").click()
    await user.should_see("Votre mot de passe est incorrect.", retries=30)
    assert _el(user, "cle-stancer-mdp").value == ""

    user.find(marker="cle-stancer-mdp").type(_MDP_SUPER)
    user.find(marker="cle-stancer-valider").click()
    await user.should_see("Clé Stancer enregistrée.", retries=30)
    await user.should_not_see("Enregistrer la clé Stancer", retries=30)

    with user.scope(marker="compte-stancer"):
        await user.should_see("Mode test", retries=30)
        await user.should_see("Enregistrée le ")
        await user.should_see("Remplacer la clé")
        await user.should_see(marker="tester-cle-stancer")

    # Tester la clé
    user.find(marker="tester-cle-stancer").click()
    await user.should_see("Clé valide (mode test, compte acct_ui).", retries=30)

    # Dialogue vendeur : erreur SIREN puis succès
    user.find(marker="modifier-vendeur").click()
    await user.should_see(marker="vendeur-denomination", retries=30)
    user.find(marker="vendeur-denomination").type("Ma Réceptionniste")
    user.find(marker="vendeur-forme").type("SAS")
    user.find(marker="vendeur-capital").type("10 000 €")
    user.find(marker="vendeur-adresse").type("10 rue de la Paix, 75001 Paris")
    user.find(marker="vendeur-siren").type("12345")
    user.find(marker="vendeur-immatriculation").type("RCS Paris")
    user.find(marker="vendeur-tva").type("FR12123456789")
    user.find(marker="vendeur-email").type("contact@mareceptionniste.fr")
    user.find(marker="vendeur-telephone").type("01 23 45 67 89")
    user.find(marker="vendeur-mdp").type(_MDP_SUPER)
    user.find(marker="vendeur-valider").click()
    await user.should_see("Le numéro SIREN doit contenir exactement 9 chiffres.", retries=30)
    assert _el(user, "vendeur-mdp").value == ""

    _el(user, "vendeur-siren").set_value("123 456 789")
    user.find(marker="vendeur-mdp").type(_MDP_SUPER)
    user.find(marker="vendeur-valider").click()
    await user.should_see("Informations du vendeur enregistrées.", retries=30)

    with user.scope(marker="compte-stancer"):
        await user.should_see("Vendeur complet", retries=30)
        await user.should_not_see(
            "Les hôtels pourront s'abonner quand la clé et les informations du vendeur seront enregistrées."
        )
        await user.should_not_see(marker="stancer-emails-absents")

    # Serveur sans SMTP -> avertissement dédié visible, sans le message clé/vendeur
    monkeypatch.setattr(compte_stancer, "envoi_emails_possible", lambda: False)
    await user.open("/admin/hotels")
    await user.should_see(marker="compte-stancer", retries=30)
    with user.scope(marker="compte-stancer"):
        await user.should_see(marker="stancer-emails-absents", retries=30)
        await user.should_see(
            "Les abonnements restent fermés tant que l'envoi d'e-mails n'est pas configuré sur le serveur."
        )
        await user.should_not_see(
            "Les hôtels pourront s'abonner quand la clé et les informations du vendeur seront enregistrées."
        )


async def test_page_publique_cgv_sans_connexion_et_connecte(
    user: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Sans connexion, vendeur incomplet
    await user.open("/cgv")
    await user.should_see(
        "Les conditions générales de vente seront publiées à l'ouverture des abonnements.",
        retries=30,
    )
    await user.should_not_see("Champ d'application")
    await user.should_not_see(kind=ui.button)

    # Enregistrement du vendeur
    super_admin = _creer_super_admin("super@cgv.fr")
    monkeypatch.setattr(administration, "current_user", lambda: super_admin)
    enregistrer_vendeur(_vendeur_complet(), mot_de_passe_super_admin=_MDP_SUPER)

    # Sans connexion, vendeur complet
    await user.open("/cgv")
    await user.should_see("Conditions générales de vente", retries=30)
    await user.should_see(VERSION_CGV)
    await user.should_see("FR12123456789")
    await user.should_not_see(
        "Les conditions générales de vente seront publiées à l'ouverture des abonnements."
    )
    await user.should_not_see(kind=ui.button)

    # Connecté : toujours lisible sans redirection
    await _connecter_super_admin(user, "super@cgv.fr")
    await user.open("/cgv")
    await user.should_see("Conditions générales de vente", retries=30)
    await user.should_see("FR12123456789")


def test_rls_abonnement_paiements_et_index_partiel_mensualite(hotel_defaut_id: int) -> None:
    creation_b = creer_hotel_avec_admin(
        nom="Hôtel Sud",
        slug="hotel-sud",
        admin_email="patron@hotel-sud.fr",
        admin_nom="Patron Sud",
        admin_mot_de_passe=_MDP_HOTEL,
        verifier_droits=False,
    )
    hotel_a = hotel_defaut_id
    hotel_b = creation_b.hotel.id
    assert hotel_b is not None and hotel_b != hotel_a

    maintenant = datetime.now(UTC)
    debut_jan = date(2027, 1, 1)
    fin_jan = date(2027, 1, 31)

    with contexte_hotel(hotel_a), get_session(hotel_a) as session_a:
        session_a.add(
            Abonnement(
                hotel_id=hotel_a,
                statut=StatutAbonnement.actif,
                mode=ModeEnvironnementPaiement.test,
                cgv_version=VERSION_CGV,
                cgv_acceptees_le=maintenant,
            )
        )
        session_a.add(
            PaiementAbonnement(
                hotel_id=hotel_a,
                type_paiement=TypePaiementAbonnement.mensualite,
                statut=StatutPaiementAbonnement.paye,
                mode=ModeEnvironnementPaiement.test,
                periode_debut=debut_jan,
                periode_fin=fin_jan,
                nb_chambres=10,
                montant_ht_centimes=4000,
                taux_tva_pour_mille=200,
                montant_tva_centimes=800,
                montant_ttc_centimes=4800,
            )
        )
        # Deux paiements de type carte sans restriction de période
        for _ in range(2):
            session_a.add(
                PaiementAbonnement(
                    hotel_id=hotel_a,
                    type_paiement=TypePaiementAbonnement.carte,
                    statut=StatutPaiementAbonnement.paye,
                    mode=ModeEnvironnementPaiement.test,
                    periode_debut=debut_jan,
                    montant_ht_centimes=0,
                    taux_tva_pour_mille=200,
                    montant_tva_centimes=0,
                    montant_ttc_centimes=0,
                )
            )
        session_a.commit()

    # Doublon mensualité sur la même période pour le même hôtel -> refusé par l'index partiel
    with contexte_hotel(hotel_a), get_session(hotel_a) as session_a:
        session_a.add(
            PaiementAbonnement(
                hotel_id=hotel_a,
                type_paiement=TypePaiementAbonnement.mensualite,
                statut=StatutPaiementAbonnement.prepare,
                mode=ModeEnvironnementPaiement.test,
                periode_debut=debut_jan,
                periode_fin=fin_jan,
                nb_chambres=10,
                montant_ht_centimes=4000,
                taux_tva_pour_mille=200,
                montant_tva_centimes=800,
                montant_ttc_centimes=4800,
            )
        )
        with pytest.raises(IntegrityError):
            session_a.commit()
        session_a.rollback()

    # Même période sur un autre hôtel -> autorisé, et isolation RLS stricte
    with contexte_hotel(hotel_b), get_session(hotel_b) as session_b:
        assert session_b.exec(select(Abonnement)).all() == []
        assert session_b.exec(select(PaiementAbonnement)).all() == []
        session_b.add(
            Abonnement(
                hotel_id=hotel_b,
                statut=StatutAbonnement.essai,
                mode=ModeEnvironnementPaiement.test,
                cgv_version=VERSION_CGV,
                cgv_acceptees_le=maintenant,
            )
        )
        session_b.add(
            PaiementAbonnement(
                hotel_id=hotel_b,
                type_paiement=TypePaiementAbonnement.mensualite,
                statut=StatutPaiementAbonnement.prepare,
                mode=ModeEnvironnementPaiement.test,
                periode_debut=debut_jan,
                periode_fin=fin_jan,
                nb_chambres=5,
                montant_ht_centimes=2000,
                taux_tva_pour_mille=200,
                montant_tva_centimes=400,
                montant_ttc_centimes=2400,
            )
        )
        session_b.commit()
        assert len(session_b.exec(select(Abonnement)).all()) == 1
        assert len(session_b.exec(select(PaiementAbonnement)).all()) == 1

    # Vérifie que la table globale configuration_abonnement_plateforme refuse id != 1
    with Session(db.engine) as session:
        with pytest.raises(IntegrityError):
            session.execute(text("INSERT INTO configuration_abonnement_plateforme (id) VALUES (2)"))
            session.commit()
        session.rollback()
