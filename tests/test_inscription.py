from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlparse

import pytest
from nicegui import ui
from nicegui.testing import User as NiceguiUser
from sqlmodel import Session, select

from ma_receptionniste import db, envoi_email, inscription
from ma_receptionniste.administration import ErreurAdministration, creer_hotel_avec_admin
from ma_receptionniste.auth import (
    CHEMIN_CONFIRMER_INSCRIPTION,
    CHEMIN_INSCRIPTION,
    authenticate,
    hash_password,
    register_user,
)
from ma_receptionniste.cache_redis import TentativesBloquees
from ma_receptionniste.envoi_email import (
    ErreurConfigurationEmail,
    ErreurEnvoiEmail,
    construire_url_inscription,
    envoyer_email_compte_existant,
    envoyer_email_inscription,
)
from ma_receptionniste.inscription import (
    DUREE_JETON_INSCRIPTION_SECONDES,
    ErreurInscription,
    JetonInscriptionInvalide,
    confirmer_inscription,
    demander_inscription,
    inscription_ouverte,
    verifier_inscription,
)
from ma_receptionniste.models import Hotel, InscriptionEnAttente, LiaisonWubook, User, UtilisateurHotel
from ma_receptionniste.reinitialisation_mdp import MAX_PASSWORD_LENGTH, hacher_jeton

_MDP = "MotDePasseValide2026!"


def _extraire_jeton(lien: str) -> str:
    valeurs = parse_qs(urlparse(lien).query).get("token")
    assert valeurs and len(valeurs) == 1
    return valeurs[0]


# --- Administration : creer_hotel_avec_admin avec mot de passe ou hash ---


def test_creer_hotel_avec_admin_secrets_et_hash(base) -> None:
    _ = base
    with pytest.raises(ErreurAdministration):
        creer_hotel_avec_admin(
            nom="Sans Secret",
            slug="sans-secret",
            admin_email="sans@example.com",
            admin_nom="Sans",
            verifier_droits=False,
        )

    with pytest.raises(ErreurAdministration):
        creer_hotel_avec_admin(
            nom="Deux Secrets",
            slug="deux-secrets",
            admin_email="deux@example.com",
            admin_nom="Deux",
            admin_mot_de_passe=_MDP,
            admin_password_hash=hash_password(_MDP),
            verifier_droits=False,
        )

    with pytest.raises(ErreurAdministration):
        creer_hotel_avec_admin(
            nom="Hash Vide",
            slug="hash-vide",
            admin_email="vide@example.com",
            admin_nom="Vide",
            admin_password_hash="   ",
            verifier_droits=False,
        )

    empreinte = hash_password(_MDP)
    resultat = creer_hotel_avec_admin(
        nom="Hôtel Hash",
        slug="hotel-hash",
        admin_email="  HASH@Example.com ",
        admin_nom="  Jeanne  ",
        admin_password_hash=empreinte,
        verifier_droits=False,
    )
    assert resultat.admin.email == "hash@example.com"
    assert resultat.admin.nom == "Jeanne"
    assert resultat.admin.password_hash == empreinte
    with db.get_session_globale() as session:
        assert authenticate(session, "hash@example.com", _MDP).id == resultat.admin.id


# --- E-mails d'inscription et échappement HTML ---


def test_emails_inscription_echappement_html_et_staging(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    assert construire_url_inscription("tok123") == "http://127.0.0.1:8080/inscription/confirmer?token=tok123"

    monkeypatch.setattr(envoi_email._LOGGER, "disabled", False)
    with caplog.at_level(logging.WARNING, logger=envoi_email.__name__):
        envoye = envoyer_email_inscription(
            "gerant@example.com",
            "Alice",
            "Hôtel Soleil",
            "http://127.0.0.1:8080/inscription/confirmer?token=devtok",
            24,
        )
    assert envoye is False
    assert "http://127.0.0.1:8080/inscription/confirmer?token=devtok" in caplog.text

    messages = []

    class FauxSMTP:
        def __init__(self, host: str, port: int, timeout: int) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def ehlo(self) -> None:
            pass

        def starttls(self, context=None) -> None:
            pass

        def login(self, user: str, password: str) -> None:
            pass

        def send_message(self, message) -> None:
            messages.append(message)

    monkeypatch.setattr(envoi_email.smtplib, "SMTP", FauxSMTP)
    monkeypatch.setenv("APP_ENV", "staging")
    monkeypatch.setenv("APP_DOMAIN", "staging.hotel.fr")
    monkeypatch.setenv("SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("SMTP_PORT", "587")
    monkeypatch.setenv("SMTP_SECURITY", "starttls")
    monkeypatch.setenv("SMTP_FROM", "noreply@hotel.fr")

    ok = envoyer_email_inscription(
        "gerant@example.com",
        "Alice <b>Admin</b>",
        'Hôtel <script>alert("xss")</script> & Spa',
        "https://staging.hotel.fr/inscription/confirmer?token=abc",
        24,
    )
    assert ok is True
    msg = messages[-1]
    assert msg["Subject"] == "[TEST] Confirmez votre inscription — Ma Réceptionniste"
    html_part = msg.get_body(preferencelist=("html",)).get_content()
    txt_part = msg.get_body(preferencelist=("plain",)).get_content()
    assert "<script>" not in html_part
    assert "&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt; &amp; Spa" in html_part
    assert "<b>Admin</b>" not in html_part
    assert "&lt;b&gt;Admin&lt;/b&gt;" in html_part
    assert "Confirmer mon inscription" in html_part
    mention_ignore = "Si vous n'êtes pas à l'origine de cette demande, ignorez ce message : aucun compte ne sera créé."
    assert mention_ignore in txt_part
    assert mention_ignore in html_part
    assert "Environnement de test" in html_part

    ok2 = envoyer_email_compte_existant(
        "gerant@example.com",
        "Alice <i>Existant</i>",
        "https://staging.hotel.fr/login",
        "https://staging.hotel.fr/mot-de-passe-oublie",
    )
    assert ok2 is True
    msg2 = messages[-1]
    assert msg2["Subject"] == "[TEST] Vous avez déjà un compte — Ma Réceptionniste"
    html_part2 = msg2.get_body(preferencelist=("html",)).get_content()
    assert "<i>Existant</i>" not in html_part2
    assert "https://staging.hotel.fr/login" in html_part2
    assert "https://staging.hotel.fr/mot-de-passe-oublie" in html_part2


# --- Logique métier : validations, anti-énumération, rate-limit, jetons, concurrence, slugs ---


def test_validations_ne_consomment_pas_limite(base, monkeypatch: pytest.MonkeyPatch) -> None:
    _ = base
    envoyes: list[str] = []
    monkeypatch.setattr(
        inscription,
        "envoyer_email_inscription",
        lambda dest, nom, nom_hotel, lien, duree: envoyes.append(lien) or True,
    )

    cas_invalides = [
        {"nom_hotel": "   ", "nom": "Alice", "email": "a@example.com"},
        {"nom_hotel": "H" * 121, "nom": "Alice", "email": "a@example.com"},
        {"nom_hotel": "Hôtel\nInjection", "nom": "Alice", "email": "a@example.com"},
        {"nom_hotel": "Hôtel\x00Null", "nom": "Alice", "email": "a@example.com"},
        {"nom_hotel": "Hôtel", "nom": "", "email": "a@example.com"},
        {"nom_hotel": "Hôtel", "nom": "A" * 121, "email": "a@example.com"},
        {"nom_hotel": "Hôtel", "nom": "Alice\r\n", "email": "a@example.com"},
        {"nom_hotel": "Hôtel", "nom": "Alice", "email": "invalide"},
    ]

    for cas in cas_invalides:
        with pytest.raises(ErreurInscription):
            demander_inscription(**cas, client_ip="10.10.0.1")

    # Après 8 saisies invalides sur la même IP, une demande valide passe toujours (la limite IP est de 5).
    demander_inscription(
        nom_hotel="Hôtel Valide",
        nom="Alice",
        email="alice@example.com",
        client_ip="10.10.0.1",
    )
    assert len(envoyes) == 1


def test_mot_de_passe_choisi_a_la_confirmation(base, monkeypatch: pytest.MonkeyPatch) -> None:
    _ = base
    assert "password_hash" not in InscriptionEnAttente.__table__.columns

    liens: list[str] = []
    monkeypatch.setattr(
        inscription,
        "envoyer_email_inscription",
        lambda dest, nom, nom_hotel, lien, duree: liens.append(lien) or True,
    )

    demander_inscription(
        nom_hotel="Hôtel Mot De Passe",
        nom="Lucie Moreau",
        email="lucie@hotel-mdp.fr",
        client_ip="10.15.0.1",
    )
    assert len(liens) == 1
    jeton = _extraire_jeton(liens[0])

    cas_mdp_invalides = [
        ("court", "court"),
        ("x" * (MAX_PASSWORD_LENGTH + 1), "x" * (MAX_PASSWORD_LENGTH + 1)),
        (_MDP, "Different2026!"),
    ]
    # 12 essais invalides (> limite IP de 10) depuis la même IP : jamais TentativesBloquees.
    for _ in range(4):
        for mdp, conf in cas_mdp_invalides:
            with pytest.raises(ErreurInscription) as exc_info:
                confirmer_inscription(jeton, mdp, conf, "10.15.0.2")
            assert not isinstance(exc_info.value, JetonInscriptionInvalide)

    with db.get_session_globale() as session:
        assert (
            session.exec(select(InscriptionEnAttente).where(InscriptionEnAttente.email == "lucie@hotel-mdp.fr")).first()
            is not None
        )
        assert session.exec(select(User).where(User.email == "lucie@hotel-mdp.fr")).first() is None
        assert session.exec(select(Hotel).where(Hotel.nom == "Hôtel Mot De Passe")).first() is None

    info = confirmer_inscription(jeton, _MDP, _MDP, "10.15.0.2")
    assert info.email == "lucie@hotel-mdp.fr"
    with db.get_session_globale() as session:
        assert authenticate(session, "lucie@hotel-mdp.fr", _MDP) is not None


def test_email_existant_et_echec_envoi_identique(base, monkeypatch: pytest.MonkeyPatch) -> None:
    with Session(base) as session:
        register_user(session, "deja@example.com", "Déjà Inscrit", _MDP)

    inscriptions_envoyees: list[str] = []
    existants_envoyes: list[tuple[str, str, str, str]] = []
    monkeypatch.setattr(
        inscription,
        "envoyer_email_inscription",
        lambda dest, nom, nom_hotel, lien, duree: inscriptions_envoyees.append(dest) or True,
    )
    monkeypatch.setattr(
        inscription,
        "envoyer_email_compte_existant",
        lambda dest, nom, lien_co, lien_mdp: existants_envoyes.append((dest, nom, lien_co, lien_mdp)) or True,
    )

    retour_existant = demander_inscription(
        nom_hotel="Hôtel Doublon",
        nom="Autre Nom",
        email="DEJA@Example.com",
        client_ip="10.20.0.1",
    )
    retour_nouveau = demander_inscription(
        nom_hotel="Hôtel Neuf",
        nom="Nouveau",
        email="neuf@example.com",
        client_ip="10.20.0.2",
    )
    assert retour_existant is None
    assert retour_nouveau is None
    assert inscriptions_envoyees == ["neuf@example.com"]
    assert len(existants_envoyes) == 1
    assert existants_envoyes[0][0] == "deja@example.com"
    assert existants_envoyes[0][1] == "Déjà Inscrit"
    assert existants_envoyes[0][2].endswith("/login")
    assert existants_envoyes[0][3].endswith("/mot-de-passe-oublie")

    with db.get_session_globale() as session:
        lignes = session.exec(select(InscriptionEnAttente)).all()
        assert [ligne.email for ligne in lignes] == ["neuf@example.com"]

    # Échec d'envoi (ErreurEnvoiEmail et ErreurConfigurationEmail) -> même ErreurInscription dans les deux cas.
    for exc_cls in (ErreurEnvoiEmail, ErreurConfigurationEmail):
        monkeypatch.setattr(
            inscription,
            "envoyer_email_inscription",
            lambda *args, _cls=exc_cls: (_ for _ in ()).throw(_cls("panne")),
        )
        monkeypatch.setattr(
            inscription,
            "envoyer_email_compte_existant",
            lambda *args, _cls=exc_cls: (_ for _ in ()).throw(_cls("panne")),
        )
        with pytest.raises(ErreurInscription) as err_existant:
            demander_inscription(
                nom_hotel="Hôtel A",
                nom="Alice",
                email="deja@example.com",
                client_ip=f"10.21.0.{exc_cls.__name__}",
            )
        with pytest.raises(ErreurInscription) as err_nouveau:
            demander_inscription(
                nom_hotel="Hôtel B",
                nom="Bob",
                email=f"nouveau-{exc_cls.__name__.lower()}@example.com",
                client_ip=f"10.22.0.{exc_cls.__name__}",
            )
        assert str(err_existant.value) == str(err_nouveau.value)
        assert "L'e-mail n'a pas pu être envoyé" in str(err_nouveau.value)


def test_limites_ip_email_et_validation(base, monkeypatch: pytest.MonkeyPatch) -> None:
    _ = base
    envoyes: list[str] = []
    monkeypatch.setattr(
        inscription,
        "envoyer_email_inscription",
        lambda dest, nom, nom_hotel, lien, duree: envoyes.append(dest) or True,
    )

    # Limite e-mail : 3 demandes en 15 min ; la 4e depuis une autre IP retourne silencieusement.
    for idx in range(3):
        demander_inscription(
            nom_hotel="Hôtel Limite",
            nom="Alice",
            email="limite@example.com",
            client_ip=f"10.30.0.{idx}",
        )
    assert envoyes.count("limite@example.com") == 3
    demander_inscription(
        nom_hotel="Hôtel Limite",
        nom="Alice",
        email="limite@example.com",
        client_ip="10.30.0.99",
    )
    assert envoyes.count("limite@example.com") == 3

    # Limite IP sur demande : 5 en 15 min ; la 6e lève TentativesBloquees.
    for idx in range(5):
        demander_inscription(
            nom_hotel=f"Hôtel {idx}",
            nom="Alice",
            email=f"ip-{idx}@example.com",
            client_ip="10.31.0.1",
        )
    with pytest.raises(TentativesBloquees):
        demander_inscription(
            nom_hotel="Hôtel 6",
            nom="Alice",
            email="ip-6@example.com",
            client_ip="10.31.0.1",
        )

    # Limite IP sur validation jeton : 10 essais invalides -> TentativesBloquees.
    for _ in range(10):
        with pytest.raises(JetonInscriptionInvalide):
            verifier_inscription("jeton-inconnu", "10.32.0.1")
    with pytest.raises(TentativesBloquees):
        verifier_inscription("jeton-inconnu", "10.32.0.1")


def test_remplacement_lien_jetons_invalides_et_confirmation_complete(base, monkeypatch: pytest.MonkeyPatch) -> None:
    _ = base
    liens: list[str] = []
    monkeypatch.setattr(
        inscription,
        "envoyer_email_inscription",
        lambda dest, nom, nom_hotel, lien, duree: liens.append(lien) or True,
    )

    # Une ligne expirée en base doit être purgée à la prochaine demande.
    with db.get_session_globale() as session:
        session.add(
            InscriptionEnAttente(
                email="expire@example.com",
                nom="Ancien",
                nom_hotel="Ancien Hôtel",
                token_hash=hacher_jeton("jeton-expire"),
                expire_le=datetime.now(UTC) - timedelta(seconds=5),
            )
        )
        session.commit()

    with pytest.raises(JetonInscriptionInvalide):
        verifier_inscription("jeton-expire", "10.40.0.1")
    with pytest.raises(JetonInscriptionInvalide):
        confirmer_inscription("jeton-expire", _MDP, _MDP, "10.40.0.1")

    demander_inscription(
        nom_hotel="Hôtel des Oliviers",
        nom="Claire Martin",
        email="claire@oliviers.fr",
        client_ip="10.40.0.2",
    )
    jeton_1 = _extraire_jeton(liens[0])

    # La ligne expirée a été purgée.
    with db.get_session_globale() as session:
        assert (
            session.exec(select(InscriptionEnAttente).where(InscriptionEnAttente.email == "expire@example.com")).first()
            is None
        )

    # Seconde demande sur le même e-mail invalide le premier lien.
    demander_inscription(
        nom_hotel="Hôtel des Oliviers Nouveau",
        nom="Claire Martin",
        email="claire@oliviers.fr",
        client_ip="10.40.0.2",
    )
    jeton_2 = _extraire_jeton(liens[1])
    assert jeton_2 != jeton_1

    with pytest.raises(JetonInscriptionInvalide):
        verifier_inscription(jeton_1, "10.40.0.3")
    with pytest.raises(JetonInscriptionInvalide):
        verifier_inscription("jeton-inconnu", "10.40.0.3")

    info = verifier_inscription(jeton_2, "10.40.0.3")
    assert info.email == "claire@oliviers.fr"
    assert info.nom == "Claire Martin"
    assert info.nom_hotel == "Hôtel des Oliviers Nouveau"

    # Confirmation crée l'hôtel, l'administrateur et l'adhésion, puis supprime la ligne en attente.
    info_conf = confirmer_inscription(jeton_2, _MDP, _MDP, "10.40.0.3")
    assert info_conf == info

    with db.get_session_globale() as session:
        assert session.exec(select(InscriptionEnAttente)).all() == []
        hotel = session.exec(select(Hotel).where(Hotel.nom == "Hôtel des Oliviers Nouveau")).one()
        assert hotel.actif is True
        assert hotel.est_template is False
        assert hotel.wubook_liaison == LiaisonWubook.aucune
        assert hotel.slug == "hotel-des-oliviers-nouveau"

        admin = authenticate(session, "claire@oliviers.fr", _MDP)
        assert admin is not None
        assert admin.actif is True
        assert admin.est_super_admin is False

        adhesion = session.get(UtilisateurHotel, (admin.id, hotel.id))
        assert adhesion is not None
        assert adhesion.actif is True
        assert adhesion.est_admin is True

    # Jeton déjà utilisé refusé.
    with pytest.raises(JetonInscriptionInvalide):
        confirmer_inscription(jeton_2, _MDP, _MDP, "10.40.0.3")


def test_confirmation_compte_cree_entre_temps_et_verrou_timeout(base, monkeypatch: pytest.MonkeyPatch) -> None:
    liens: list[str] = []
    monkeypatch.setattr(
        inscription,
        "envoyer_email_inscription",
        lambda dest, nom, nom_hotel, lien, duree: liens.append(lien) or True,
    )

    demander_inscription(
        nom_hotel="Hôtel Race",
        nom="Marc",
        email="marc@example.com",
        client_ip="10.45.0.1",
    )
    jeton = _extraire_jeton(liens[0])

    @contextmanager
    def verrou_timeout(*args, **kwargs):
        raise TimeoutError("verrou occupé")
        yield

    with monkeypatch.context() as mp:
        mp.setattr(inscription, "verrou_distribue", verrou_timeout)
        with pytest.raises(ErreurInscription, match="Réessayez"):
            confirmer_inscription(jeton, _MDP, _MDP, "10.45.0.2")

    # Entre-temps un compte avec le même e-mail est créé.
    with Session(base) as session:
        register_user(session, "marc@example.com", "Marc Existant", _MDP)

    with pytest.raises(ErreurInscription, match="Un compte existe déjà avec cette adresse. Connectez-vous."):
        confirmer_inscription(jeton, _MDP, _MDP, "10.45.0.2")

    with db.get_session_globale() as session:
        assert session.exec(select(InscriptionEnAttente)).all() == []


def test_concurrence_deux_confirmations_simultanees(base, monkeypatch: pytest.MonkeyPatch) -> None:
    _ = base
    liens: list[str] = []
    monkeypatch.setattr(
        inscription,
        "envoyer_email_inscription",
        lambda dest, nom, nom_hotel, lien, duree: liens.append(lien) or True,
    )

    # Deux demandes simultanées sur le même e-mail ne doivent pas planter (upsert atomique).
    def demander(idx: int) -> None:
        demander_inscription(
            nom_hotel="Hôtel Concurrence",
            nom=f"Gérant {idx}",
            email="concurrent@example.com",
            client_ip=f"10.50.0.{idx}",
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(demander, range(2)))

    with db.get_session_globale() as session:
        en_attente = session.exec(
            select(InscriptionEnAttente).where(InscriptionEnAttente.email == "concurrent@example.com")
        ).one()
        jeton_gagnant = next(
            _extraire_jeton(lien) for lien in liens if hacher_jeton(_extraire_jeton(lien)) == en_attente.token_hash
        )

    def confirmer(idx: int) -> str:
        try:
            confirmer_inscription(jeton_gagnant, _MDP, _MDP, f"10.51.0.{idx}")
            return "ok"
        except JetonInscriptionInvalide:
            return "invalide"

    with ThreadPoolExecutor(max_workers=4) as pool:
        resultats = list(pool.map(confirmer, range(4)))

    assert resultats.count("ok") == 1
    assert resultats.count("invalide") == 3

    with db.get_session_globale() as session:
        hotels = session.exec(select(Hotel).where(Hotel.nom == "Hôtel Concurrence")).all()
        assert len(hotels) == 1
        assert session.exec(select(InscriptionEnAttente)).all() == []


def test_generation_slugs_pris_vide_et_tres_long(base, monkeypatch: pytest.MonkeyPatch) -> None:
    _ = base
    liens: list[str] = []
    monkeypatch.setattr(
        inscription,
        "envoyer_email_inscription",
        lambda dest, nom, nom_hotel, lien, duree: liens.append(lien) or True,
    )

    def inscrire_et_confirmer(nom_hotel: str, email: str, ip: str) -> str:
        avant = len(liens)
        demander_inscription(
            nom_hotel=nom_hotel,
            nom="Gérant",
            email=email,
            client_ip=ip,
        )
        assert len(liens) == avant + 1
        confirmer_inscription(_extraire_jeton(liens[-1]), _MDP, _MDP, ip)
        with db.get_session_globale() as session:
            user = session.exec(select(User).where(User.email == email)).one()
            adh = session.exec(select(UtilisateurHotel).where(UtilisateurHotel.user_id == user.id)).one()
            hotel = session.get(Hotel, adh.hotel_id)
            assert hotel is not None
            return hotel.slug

    # Slug déjà pris par Hôtel Panorama (fixture par défaut) -> -2 puis -3.
    assert inscrire_et_confirmer("Hôtel Panorama", "p2@example.com", "10.60.0.1") == "hotel-panorama-2"
    assert inscrire_et_confirmer("Hôtel Panorama", "p3@example.com", "10.60.0.2") == "hotel-panorama-3"

    # Nom sans caractère alphanumérique -> "hotel" puis "hotel-2".
    assert inscrire_et_confirmer("!!! ***", "v1@example.com", "10.60.0.3") == "hotel"
    assert inscrire_et_confirmer("???", "v2@example.com", "10.60.0.4") == "hotel-2"

    # Nom très long (> 80 chars) avec collision -> <= 80 caractères suffixe compris.
    nom_long = "Grand Hôtel International " + ("a" * 80)
    slug_1 = inscrire_et_confirmer(nom_long, "l1@example.com", "10.60.0.5")
    slug_2 = inscrire_et_confirmer(nom_long, "l2@example.com", "10.60.0.6")
    assert len(slug_1) == 80
    assert len(slug_2) <= 80
    assert slug_2.endswith("-2")
    assert slug_1 != slug_2


# --- Tests UI NiceGUI, GET scanner-safe, en-têtes HTTP, prod sans SMTP ---


async def test_parcours_ui_employe(user: NiceguiUser, base) -> None:
    _ = base
    await user.open("/login")
    user.find(marker="lien-inscription").click()
    await user.should_see("Créer un compte", retries=20)
    await user.should_see("Je gère la réception d'un hôtel", retries=20)
    await user.should_see("Je suis employé", retries=20)

    user.find(marker="choix-employe").click()
    await user.should_see("Veuillez contacter votre manager pour avoir vos accès.", retries=20)

    user.find("Retour").click()
    await user.should_see("Je gère la réception d'un hôtel", retries=20)


async def test_parcours_ui_gerant_complet_et_get_sans_creation(
    user: NiceguiUser, base, monkeypatch: pytest.MonkeyPatch, notify_realiste
) -> None:
    _ = (base, notify_realiste)
    liens_recus: list[str] = []
    monkeypatch.setattr(
        inscription,
        "envoyer_email_inscription",
        lambda dest, nom, nom_hotel, lien, duree: liens_recus.append(lien) or True,
    )

    await user.open(CHEMIN_INSCRIPTION)
    await user.should_see("Créer un compte", retries=20)
    user.find(marker="choix-gerant").click()
    await user.should_see("Nom de l'hôtel", retries=20)
    await user.should_not_see(marker="inscription-mdp")

    # Soumission de la demande sans mot de passe.
    user.find(marker="inscription-hotel").type("Hôtel du Parc")
    user.find(marker="inscription-nom").type("Sophie Laurent")
    user.find(marker="inscription-email").type("sophie@hotel-parc.fr")
    user.find(marker="btn-inscription").click()
    await user.should_see(
        "Un e-mail vient de vous être envoyé. Ouvrez le lien qu'il contient pour terminer votre inscription. "
        "Il est valable 24 heures.",
        retries=20,
    )
    assert len(liens_recus) == 1

    # Un simple GET (scanner d'e-mail ou ouverture initiale) ne crée ni hôtel ni compte.
    url_parse = urlparse(liens_recus[0])
    chemin_confirmation = f"{url_parse.path}?{url_parse.query}"
    rep_get = await user.http_client.get(chemin_confirmation)
    assert rep_get.status_code == 200
    with db.get_session_globale() as session:
        assert session.exec(select(Hotel).where(Hotel.nom == "Hôtel du Parc")).first() is None
        assert session.exec(select(User).where(User.email == "sophie@hotel-parc.fr")).first() is None
        assert (
            session.exec(
                select(InscriptionEnAttente).where(InscriptionEnAttente.email == "sophie@hotel-parc.fr")
            ).first()
            is not None
        )

    # Ouverture dans NiceGUI : vérifie les informations affichées sans encore créer l'hôtel.
    await user.open(chemin_confirmation)
    await user.should_see("Hôtel du Parc", retries=20)
    await user.should_see("Sophie Laurent", retries=20)
    await user.should_see("sophie@hotel-parc.fr", retries=20)
    with db.get_session_globale() as session:
        assert session.exec(select(Hotel).where(Hotel.nom == "Hôtel du Parc")).first() is None

    # Saisie d'une confirmation différente -> notification, saisie conservée et rien de créé.
    user.find(marker="inscription-mdp").type(_MDP)
    user.find(marker="inscription-confirmation").type("MauvaiseConfirmation!")
    user.find(marker="btn-confirmer-inscription").click()
    await user.should_see("Les mots de passe ne correspondent pas.", retries=20)
    with db.get_session_globale() as session:
        assert session.exec(select(Hotel).where(Hotel.nom == "Hôtel du Parc")).first() is None
        assert session.exec(select(User).where(User.email == "sophie@hotel-parc.fr")).first() is None

    champ_mdp = next(iter(user.find(marker="inscription-mdp").elements))
    assert isinstance(champ_mdp, ui.input)
    assert champ_mdp.value == _MDP

    # Correction de la confirmation et clic sur le bouton -> création effective, sans connexion automatique.
    champ_conf = next(iter(user.find(marker="inscription-confirmation").elements))
    assert isinstance(champ_conf, ui.input)
    champ_conf.set_value(_MDP)
    user.find(marker="btn-confirmer-inscription").click()
    await user.should_see("Votre hôtel est créé.", retries=20)

    # Vérifier qu'il n'y a pas de connexion automatique : /dashboard redirige vers /login.
    rep_dash = await user.http_client.get("/dashboard")
    assert rep_dash.status_code == 307
    assert rep_dash.headers["location"].startswith("/login?")

    # Connexion manuelle avec les nouveaux identifiants jusqu'au planning.
    user.find(marker="btn-se-connecter-inscription").click()
    await user.should_see("Connexion", retries=20)
    user.find("Email").type("sophie@hotel-parc.fr")
    user.find("Mot de passe").type(_MDP)
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=20)
    await user.should_see("Hôtel du Parc", retries=20)


async def test_ui_lien_invalide_entetes_et_prod_sans_smtp(
    user: NiceguiUser, base, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = base
    assert DUREE_JETON_INSCRIPTION_SECONDES == 24 * 3600
    assert inscription_ouverte() is True

    await user.open(f"{CHEMIN_CONFIRMER_INSCRIPTION}?token=inexistant")
    await user.should_see("invalide", retries=20)
    await user.should_see("Recommencer l'inscription", retries=20)

    # En production sans SMTP : en-têtes stricts sur /inscription/confirmer et /inscription fermé.
    monkeypatch.setenv("APP_ENV", "prod")
    assert inscription_ouverte() is False

    rep = await user.http_client.get(f"{CHEMIN_CONFIRMER_INSCRIPTION}?token=x")
    assert rep.status_code == 200
    assert rep.headers.get("Cache-Control") == "no-store"
    assert rep.headers.get("Referrer-Policy") == "no-referrer"
    assert rep.headers.get("X-Robots-Tag") == "noindex, nofollow"

    await user.open(CHEMIN_INSCRIPTION)
    await user.should_see("Les inscriptions ne sont pas ouvertes pour le moment.", retries=20)
    await user.should_not_see("Je gère la réception d'un hôtel")

    # Avec SMTP configuré en production : inscriptions ouvertes.
    monkeypatch.setenv("SMTP_HOST", "smtp.example.com")
    assert inscription_ouverte() is True
