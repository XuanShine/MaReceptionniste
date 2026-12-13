from __future__ import annotations

import logging
import re
import smtplib
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlparse

import pytest
from nicegui import ui
from nicegui.testing import User as NiceguiUser
from sqlmodel import Session, select

from ma_receptionniste import administration, auth, comptes, db, envoi_email, reinitialisation_mdp
from ma_receptionniste.administration import (
    AccesSuperAdminRefuse,
    ErreurAdministration,
    creer_hotel_avec_admin,
    reinitialiser_mot_de_passe_par_super_admin,
)
from ma_receptionniste.auth import (
    CHEMIN_ADMIN_HOTELS,
    CHEMIN_MOT_DE_PASSE_OUBLIE,
    CHEMIN_REINITIALISER_MOT_DE_PASSE,
    authenticate,
    register_user,
)
from ma_receptionniste.cache_redis import TentativesBloquees
from ma_receptionniste.comptes import (
    AccesUtilisateursRefuse,
    ErreurCompte,
    modifier_email,
    reinitialiser_mot_de_passe_par_admin,
    verifier_blocage_login,
)
from ma_receptionniste.envoi_email import (
    ErreurConfigurationEmail,
    ErreurEnvoiEmail,
    construire_url_reinitialisation,
    envoyer_email,
    envoyer_email_reinitialisation,
    smtp_est_configure,
    url_publique_application,
    valider_configuration_smtp,
)
from ma_receptionniste.models import ReinitialisationMotDePasse, User, UtilisateurHotel
from ma_receptionniste.reinitialisation_mdp import (
    JetonReinitialisationInvalide,
    MotDePasseInvalide,
    consommer_reinitialisation_mot_de_passe,
    creer_reinitialisation_utilisateur,
    demander_reinitialisation_mot_de_passe,
    forcer_mot_de_passe_utilisateur,
    hacher_jeton,
    verifier_jeton_reinitialisation,
)
from ma_receptionniste.tenant import contexte_hotel

_MDP_INITIAL = "MotDePasseInitial2026!"
_NOUVEAU_MDP = "NouveauMotDePasse2026!"
_MDP_ADMIN = "AdminMotDePasse2026!"


def _extraire_jeton(lien: str) -> str:
    valeurs = parse_qs(urlparse(lien).query).get("token")
    assert valeurs and len(valeurs) == 1
    return valeurs[0]


def _creer_utilisateur(
    base,
    email: str,
    nom: str,
    *,
    est_admin: bool = False,
    est_super_admin: bool = False,
    rattacher_hotel: bool = True,
    actif: bool = True,
) -> User:
    with Session(base) as session:
        user = register_user(
            session,
            email,
            nom,
            _MDP_INITIAL,
            est_admin=est_admin,
            est_super_admin=est_super_admin,
            rattacher_hotel=rattacher_hotel,
        )
        if not actif:
            user.actif = False
            session.add(user)
            session.commit()
            session.refresh(user)
        session.expunge(user)
        return user


# --- Service SMTP & URL publique ---


def test_url_publique_et_validation_smtp(monkeypatch: pytest.MonkeyPatch) -> None:
    assert smtp_est_configure() is False
    assert valider_configuration_smtp() is None
    assert url_publique_application() == "http://127.0.0.1:8080"
    assert construire_url_reinitialisation("abc") == "http://127.0.0.1:8080/reinitialiser-mot-de-passe?token=abc"

    monkeypatch.setenv("APP_DOMAIN", "hotelbonjour.hotelgrasse.fr")
    assert url_publique_application() == "https://hotelbonjour.hotelgrasse.fr"

    monkeypatch.setenv("APP_PUBLIC_URL", "https://custom.hotel.fr/")
    assert url_publique_application() == "https://custom.hotel.fr"

    monkeypatch.setenv("APP_ENV", "prod")
    monkeypatch.setenv("APP_PUBLIC_URL", "http://hotel.fr")
    with pytest.raises(ErreurConfigurationEmail, match="https://"):
        url_publique_application()

    monkeypatch.delenv("APP_PUBLIC_URL")
    monkeypatch.delenv("APP_DOMAIN")
    with pytest.raises(ErreurConfigurationEmail, match="APP_PUBLIC_URL ou APP_DOMAIN"):
        url_publique_application()

    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("SMTP_HOST", "smtp.example.com")
    with pytest.raises(ErreurConfigurationEmail, match="SMTP_FROM"):
        valider_configuration_smtp()

    monkeypatch.setenv("SMTP_FROM", "Ma Réceptionniste <noreply@example.com>")
    monkeypatch.setenv("SMTP_PORT", "99999")
    with pytest.raises(ErreurConfigurationEmail, match="SMTP_PORT"):
        valider_configuration_smtp()

    monkeypatch.setenv("SMTP_PORT", "587")
    monkeypatch.setenv("SMTP_USER", "compte")
    monkeypatch.delenv("SMTP_PASSWORD", raising=False)
    with pytest.raises(ErreurConfigurationEmail, match="SMTP_USER et SMTP_PASSWORD"):
        valider_configuration_smtp()

    monkeypatch.setenv("SMTP_PASSWORD", "secret")
    monkeypatch.setenv("SMTP_TIMEOUT", "0")
    with pytest.raises(ErreurConfigurationEmail, match="SMTP_TIMEOUT"):
        valider_configuration_smtp()

    monkeypatch.setenv("SMTP_TIMEOUT", "15")
    cfg = valider_configuration_smtp()
    assert cfg is not None
    assert (cfg.host, cfg.port, cfg.security, cfg.user) == ("smtp.example.com", 587, "starttls", "compte")


def test_envoyer_email_mode_dev_prod_et_smtp_mocks(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(envoi_email._LOGGER, "disabled", False)
    with caplog.at_level(logging.WARNING, logger=envoi_email.__name__):
        envoye = envoyer_email_reinitialisation(
            "alice@example.com",
            "Alice",
            "http://127.0.0.1:8080/reinitialiser-mot-de-passe?token=xyz",
            30,
        )
    assert envoye is False
    assert "http://127.0.0.1:8080/reinitialiser-mot-de-passe?token=xyz" in caplog.text

    monkeypatch.setenv("APP_ENV", "prod")
    with pytest.raises(ErreurEnvoiEmail, match="SMTP n'est pas configuré"):
        envoyer_email("alice@example.com", "Test", "Corps")

    appels: list[dict[str, object]] = []

    class FauxSMTP:
        def __init__(self, host: str, port: int, timeout: int) -> None:
            self.enregistrement: dict[str, object] = {"mode": "smtp", "host": host, "port": port, "timeout": timeout}
            appels.append(self.enregistrement)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def ehlo(self) -> None:
            self.enregistrement["ehlo"] = int(self.enregistrement.get("ehlo", 0)) + 1

        def starttls(self, context=None) -> None:
            self.enregistrement["starttls"] = context is not None

        def login(self, user: str, password: str) -> None:
            self.enregistrement["login"] = (user, password)

        def send_message(self, message) -> None:
            self.enregistrement["message"] = message

    class FauxSMTPSSL(FauxSMTP):
        def __init__(self, host: str, port: int, timeout: int, context=None) -> None:
            super().__init__(host, port, timeout)
            self.enregistrement["mode"] = "ssl"
            self.enregistrement["ssl_context"] = context is not None

    monkeypatch.setattr(envoi_email.smtplib, "SMTP", FauxSMTP)
    monkeypatch.setattr(envoi_email.smtplib, "SMTP_SSL", FauxSMTPSSL)
    monkeypatch.setenv("APP_ENV", "staging")
    monkeypatch.setenv("APP_DOMAIN", "staging.hotel.fr")
    monkeypatch.setenv("SMTP_HOST", "smtp-relay.brevo.com")
    monkeypatch.setenv("SMTP_PORT", "587")
    monkeypatch.setenv("SMTP_SECURITY", "starttls")
    monkeypatch.setenv("SMTP_USER", "brevo-user")
    monkeypatch.setenv("SMTP_PASSWORD", "brevo-secret")
    monkeypatch.setenv("SMTP_FROM", "noreply@hotel.fr")

    ok = envoyer_email_reinitialisation(
        "alice@example.com",
        "Alice <script>alert(1)</script>",
        "https://staging.hotel.fr/reinitialiser-mot-de-passe?token=tok123",
        30,
    )
    assert ok is True
    assert len(appels) == 1
    envoi = appels[0]
    assert envoi["mode"] == "smtp"
    assert envoi["starttls"] is True
    assert envoi["login"] == ("brevo-user", "brevo-secret")
    msg = envoi["message"]
    assert msg["Subject"].startswith("[TEST] ")
    assert msg["Auto-Submitted"] == "auto-generated"
    assert msg["X-Auto-Response-Suppress"] == "All"
    contenu_html = msg.get_body(preferencelist=("html",)).get_content()
    assert "<script>" not in contenu_html
    assert "&lt;script&gt;" in contenu_html
    assert "Environnement de test" in contenu_html

    monkeypatch.setenv("SMTP_PORT", "465")
    monkeypatch.setenv("SMTP_SECURITY", "ssl")
    assert envoyer_email("alice@example.com", "Test SSL", "Bonjour") is True
    assert appels[1]["mode"] == "ssl"
    assert appels[1]["ssl_context"] is True

    def echec_smtp(*args, **kwargs):
        raise smtplib.SMTPAuthenticationError(535, b"Auth failed")

    monkeypatch.setattr(envoi_email.smtplib, "SMTP_SSL", echec_smtp)
    with pytest.raises(ErreurEnvoiEmail, match="Impossible d'envoyer"):
        envoyer_email("alice@example.com", "Test Erreur", "Bonjour")


# --- Logique métier, sécurité et concurrence ---


def test_cycle_complet_et_securite_jeton(base, monkeypatch: pytest.MonkeyPatch) -> None:
    alice = _creer_utilisateur(base, "alice@example.com", "Alice")
    liens: list[str] = []
    confirmations: list[str] = []
    monkeypatch.setattr(
        reinitialisation_mdp,
        "envoyer_email_reinitialisation",
        lambda dest, nom, lien, duree: liens.append(lien) or True,
    )
    monkeypatch.setattr(
        reinitialisation_mdp,
        "envoyer_email_confirmation_changement",
        lambda dest, nom: confirmations.append(dest) or True,
    )
    monkeypatch.setenv("SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("SMTP_FROM", "noreply@example.com")

    demander_reinitialisation_mot_de_passe("  ALICE@Example.com ", "10.0.0.1")
    assert len(liens) == 1
    jeton_1 = _extraire_jeton(liens[0])

    with db.get_session_globale() as session:
        ligne = session.exec(select(ReinitialisationMotDePasse)).one()
        assert ligne.token_hash == hacher_jeton(jeton_1)
        assert jeton_1 not in ligne.token_hash
        assert ligne.utilise_le is None
        assert ligne.revoque_le is None

    # Vérification en lecture seule (tolère les scanners d'e-mails sans consommer le jeton).
    info_1 = verifier_jeton_reinitialisation(jeton_1, "10.0.0.2")
    info_2 = verifier_jeton_reinitialisation(jeton_1, "10.0.0.2")
    assert info_1.user_id == alice.id
    assert info_2.email == "alice@example.com"

    # Une seconde demande révoque le premier jeton et purge les vieux jetons > 7 j.
    with db.get_session_globale() as session:
        vieux = ReinitialisationMotDePasse(
            user_id=alice.id,
            token_hash=hacher_jeton("tres-vieux-jeton"),
            cree_le=datetime.now(UTC) - timedelta(days=10),
            expire_le=datetime.now(UTC) - timedelta(days=8),
        )
        session.add(vieux)
        session.commit()

    demander_reinitialisation_mot_de_passe("alice@example.com", "10.0.0.1")
    assert len(liens) == 2
    jeton_2 = _extraire_jeton(liens[1])
    assert jeton_2 != jeton_1

    with pytest.raises(JetonReinitialisationInvalide):
        verifier_jeton_reinitialisation(jeton_1, "10.0.0.2")

    with db.get_session_globale() as session:
        assert (
            session.exec(
                select(ReinitialisationMotDePasse).where(
                    ReinitialisationMotDePasse.token_hash == hacher_jeton("tres-vieux-jeton")
                )
            ).first()
            is None
        )

    # Validation mot de passe invalide ne consomme pas jeton_2.
    with pytest.raises(MotDePasseInvalide):
        consommer_reinitialisation_mot_de_passe(jeton_2, "court", "court", "10.0.0.2")
    with pytest.raises(MotDePasseInvalide):
        consommer_reinitialisation_mot_de_passe(jeton_2, "a" * 257, "a" * 257, "10.0.0.2")
    with pytest.raises(MotDePasseInvalide):
        consommer_reinitialisation_mot_de_passe(jeton_2, _NOUVEAU_MDP, "different123", "10.0.0.2")

    # Simuler un blocage de login préalable sur IP/email avant réinitialisation.
    for _ in range(5):
        comptes.enregistrer_echec_login("10.0.0.2", "alice@example.com")
    with pytest.raises(TentativesBloquees):
        verifier_blocage_login("10.0.0.2", "alice@example.com")

    maj = consommer_reinitialisation_mot_de_passe(jeton_2, _NOUVEAU_MDP, _NOUVEAU_MDP, "10.0.0.2")
    assert maj.version_session == 1
    assert confirmations == ["alice@example.com"]

    # Blocage login réinitialisé, nouveau mot de passe accepté, ancien refusé.
    verifier_blocage_login("10.0.0.2", "alice@example.com")
    with Session(base) as session:
        assert authenticate(session, "alice@example.com", _NOUVEAU_MDP).id == alice.id
        assert authenticate(session, "alice@example.com", _MDP_INITIAL) is None

    # Réutilisation impossible.
    with pytest.raises(JetonReinitialisationInvalide):
        consommer_reinitialisation_mot_de_passe(jeton_2, "AutreMotDePasse2026!", "AutreMotDePasse2026!", "10.0.0.2")


def test_jeton_expire_et_concurrence_atomique(base) -> None:
    alice = _creer_utilisateur(base, "alice@example.com", "Alice")
    with db.get_session_globale() as session:
        session.add(
            ReinitialisationMotDePasse(
                user_id=alice.id,
                token_hash=hacher_jeton("jeton-expire"),
                expire_le=datetime.now(UTC) - timedelta(seconds=1),
            )
        )
        session.commit()

    with pytest.raises(JetonReinitialisationInvalide):
        verifier_jeton_reinitialisation("jeton-expire", "10.0.0.1")
    with pytest.raises(JetonReinitialisationInvalide):
        consommer_reinitialisation_mot_de_passe("jeton-expire", _NOUVEAU_MDP, _NOUVEAU_MDP, "10.0.0.1")

    emission = creer_reinitialisation_utilisateur(
        alice.id,
        initie_par_user_id=None,
        origine="cli",
        envoyer_email=False,
    )
    jeton = _extraire_jeton(emission.lien)

    def tenter(index: int) -> str:
        try:
            consommer_reinitialisation_mot_de_passe(
                jeton, f"MotDePasse{index}!", f"MotDePasse{index}!", f"10.0.1.{index}"
            )
            return "ok"
        except JetonReinitialisationInvalide:
            return "invalide"

    with ThreadPoolExecutor(max_workers=6) as pool:
        resultats = list(pool.map(tenter, range(6)))

    assert resultats.count("ok") == 1
    assert resultats.count("invalide") == 5


def test_anti_enumeration_et_rate_limiting(base, monkeypatch: pytest.MonkeyPatch) -> None:
    _creer_utilisateur(base, "inactif@example.com", "Inactif", actif=False)
    _creer_utilisateur(base, "sanshotel@example.com", "SansHotel", rattacher_hotel=False)
    super_admin = _creer_utilisateur(base, "super@example.com", "Super", est_super_admin=True, rattacher_hotel=False)
    actif = _creer_utilisateur(base, "actif@example.com", "Actif")

    appels: list[str] = []
    monkeypatch.setattr(
        reinitialisation_mdp,
        "envoyer_email_reinitialisation",
        lambda dest, nom, lien, duree: appels.append(dest) or True,
    )

    # Comptes inexistants, inactifs ou sans hôtel actif -> aucune fuite, aucun jeton créé.
    for email in ("inconnu@example.com", "inactif@example.com", "sanshotel@example.com"):
        demander_reinitialisation_mot_de_passe(email, "10.0.2.1")
    assert appels == []
    with db.get_session_globale() as session:
        assert session.exec(select(ReinitialisationMotDePasse)).all() == []

    # Super-admin sans hôtel est éligible.
    demander_reinitialisation_mot_de_passe(super_admin.email, "10.0.2.2")
    assert appels == ["super@example.com"]

    # Rate-limit e-mail (3/15 min) : la 4e demande depuis une autre IP est silencieuse sans créer de jeton.
    for idx in range(3):
        demander_reinitialisation_mot_de_passe(actif.email, f"10.0.3.{idx}")
    assert appels.count("actif@example.com") == 3
    demander_reinitialisation_mot_de_passe(actif.email, "10.0.3.99")
    assert appels.count("actif@example.com") == 3

    # Rate-limit IP demande (5/15 min).
    for idx in range(5):
        demander_reinitialisation_mot_de_passe(f"autre{idx}@example.com", "10.0.4.1")
    with pytest.raises(TentativesBloquees):
        demander_reinitialisation_mot_de_passe("autre5@example.com", "10.0.4.1")

    # Rate-limit IP validation jeton (10/15 min).
    for _ in range(10):
        with pytest.raises(JetonReinitialisationInvalide):
            verifier_jeton_reinitialisation("faux-jeton", "10.0.5.1")
    with pytest.raises(TentativesBloquees):
        verifier_jeton_reinitialisation("faux-jeton", "10.0.5.1")


def test_garde_fous_admin_hotel_et_super_admin(base, hotel_defaut_id: int, monkeypatch: pytest.MonkeyPatch) -> None:
    admin = _creer_utilisateur(base, "admin@hotel.test", "Admin", est_admin=True)
    employe_mono = _creer_utilisateur(base, "mono@hotel.test", "Mono")
    employe_multi = _creer_utilisateur(base, "multi@hotel.test", "Multi")
    super_membre = _creer_utilisateur(base, "supermembre@hotel.test", "SuperMembre", est_super_admin=True)

    autre_hotel = creer_hotel_avec_admin(
        nom="Autre Hôtel",
        slug="autre-hotel",
        admin_email="patron@autre.test",
        admin_nom="Patron",
        admin_mot_de_passe=_MDP_ADMIN,
        verifier_droits=False,
    )
    with db.get_session_globale() as session:
        session.add(
            UtilisateurHotel(user_id=employe_multi.id, hotel_id=autre_hotel.hotel.id, est_admin=False, actif=True)
        )
        session.commit()

    monkeypatch.setattr(comptes, "current_user", lambda: employe_mono)
    with contexte_hotel(hotel_defaut_id):
        with pytest.raises(AccesUtilisateursRefuse):
            reinitialiser_mot_de_passe_par_admin(employe_mono.id, envoyer_email=False, mot_de_passe_admin=_MDP_INITIAL)

    monkeypatch.setattr(comptes, "current_user", lambda: admin)
    with contexte_hotel(hotel_defaut_id):
        with pytest.raises(ErreurCompte, match="mot de passe"):
            reinitialiser_mot_de_passe_par_admin(employe_mono.id, envoyer_email=False, mot_de_passe_admin="mauvais")

        with pytest.raises(ErreurCompte, match="super-administrateur"):
            reinitialiser_mot_de_passe_par_admin(super_membre.id, envoyer_email=False, mot_de_passe_admin=_MDP_INITIAL)

        with pytest.raises(ErreurCompte, match="plusieurs hôtels"):
            reinitialiser_mot_de_passe_par_admin(employe_multi.id, envoyer_email=False, mot_de_passe_admin=_MDP_INITIAL)

        # Pour un compte multi-hôtels en mode e-mail, le lien n'est jamais exposé en retour.
        monkeypatch.setattr(
            reinitialisation_mdp,
            "envoyer_email_reinitialisation",
            lambda dest, nom, lien, duree: True,
        )
        res_multi = reinitialiser_mot_de_passe_par_admin(
            employe_multi.id, envoyer_email=True, mot_de_passe_admin=_MDP_INITIAL
        )
        assert res_multi.email_envoye is True
        assert res_multi.lien == ""

        # En cas d'échec SMTP, le jeton émis doit être révoqué.
        monkeypatch.setattr(
            reinitialisation_mdp,
            "envoyer_email_reinitialisation",
            lambda dest, nom, lien, duree: (_ for _ in ()).throw(ErreurEnvoiEmail("SMTP KO")),
        )
        with pytest.raises(ErreurCompte, match="SMTP KO"):
            reinitialiser_mot_de_passe_par_admin(employe_mono.id, envoyer_email=True, mot_de_passe_admin=_MDP_INITIAL)
        with db.get_session_globale() as session:
            jetons = session.exec(
                select(ReinitialisationMotDePasse).where(ReinitialisationMotDePasse.user_id == employe_mono.id)
            ).all()
            assert all(j.revoque_le is not None for j in jetons)

    # Super-admin requis pour reinitialiser_mot_de_passe_par_super_admin.
    monkeypatch.setattr(administration, "current_user", lambda: admin)
    with pytest.raises(AccesSuperAdminRefuse):
        reinitialiser_mot_de_passe_par_super_admin(
            employe_multi.id, envoyer_email=False, mot_de_passe_super_admin=_MDP_INITIAL
        )

    monkeypatch.setattr(administration, "current_user", lambda: super_membre)
    with pytest.raises(ErreurAdministration, match="mot de passe"):
        reinitialiser_mot_de_passe_par_super_admin(
            employe_multi.id, envoyer_email=False, mot_de_passe_super_admin="mauvais"
        )
    res_super = reinitialiser_mot_de_passe_par_super_admin(
        employe_multi.id, envoyer_email=False, mot_de_passe_super_admin=_MDP_INITIAL
    )
    assert res_super.lien.startswith("http://127.0.0.1:8080/reinitialiser-mot-de-passe?token=")

    # Le changement d'email d'un compte révoque ses jetons de réinitialisation actifs.
    monkeypatch.setattr(comptes, "current_user", lambda: admin)
    with contexte_hotel(hotel_defaut_id):
        res_avant_modif = reinitialiser_mot_de_passe_par_admin(
            employe_mono.id, envoyer_email=False, mot_de_passe_admin=_MDP_INITIAL
        )
        jeton_avant_modif = _extraire_jeton(res_avant_modif.lien)
        assert verifier_jeton_reinitialisation(jeton_avant_modif, "127.0.0.1").user_id == employe_mono.id
        modifier_email(employe_mono.id, "mono.nouveau@hotel.test", mot_de_passe_admin=_MDP_INITIAL)
        with pytest.raises(JetonReinitialisationInvalide):
            verifier_jeton_reinitialisation(jeton_avant_modif, "127.0.0.1")


# --- Tests UI NiceGUI (parcours publics, révocation sessions, en-têtes HTTP, admin) ---


async def test_parcours_ui_mot_de_passe_oublie_et_revocation_sessions(
    user: NiceguiUser, base, monkeypatch: pytest.MonkeyPatch
) -> None:
    alice = _creer_utilisateur(base, "alice@example.com", "Alice")
    liens_recus: list[str] = []
    monkeypatch.setattr(
        reinitialisation_mdp,
        "envoyer_email_reinitialisation",
        lambda dest, nom, lien, duree: liens_recus.append(lien) or True,
    )

    # 1. Alice ouvre une session active sur /dashboard.
    maintenant = 1000.0
    monkeypatch.setattr(auth, "time", lambda: maintenant)
    await user.open("/login")
    user.find("Email").type("alice@example.com")
    user.find("Mot de passe").type(_MDP_INITIAL)
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=20)
    assert (await user.http_client.get("/dashboard")).status_code == 200

    # Simuler un autre poste / navigateur où le mot de passe est réinitialisé.
    emission = creer_reinitialisation_utilisateur(
        alice.id,
        initie_par_user_id=alice.id,
        origine="demande_utilisateur",
        envoyer_email=False,
    )
    jeton_direct = _extraire_jeton(emission.lien)
    consommer_reinitialisation_mot_de_passe(jeton_direct, "TempPass2026!", "TempPass2026!", "127.0.0.9")

    # La session HTTP préexistante sur le premier poste est immédiatement rejetée (307 -> /login).
    rep = await user.http_client.get("/dashboard")
    assert rep.status_code == 307
    assert rep.headers["location"].startswith("/login?")

    # Même après verrouillage sur échéance, une session dont version_session a changé est invalide.
    with user.client:
        auth.logout_user()
    await user.open("/login")
    user.find("Email").type("alice@example.com")
    user.find("Mot de passe").type("TempPass2026!")
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=20)
    maintenant += 1805.0
    rep_verr = await user.http_client.get("/dashboard")
    assert rep_verr.headers["location"].startswith("/session/verrouillee?")
    forcer_mot_de_passe_utilisateur("alice@example.com", _MDP_INITIAL)
    # page_verrouillee redirige vers /login car current_user(ignorer_echeance=True) rejette version_session.
    await user.open("/session/verrouillee")
    await user.should_see("Connexion", retries=20)

    # 2. Parcours UI complet : /login -> lien Mot de passe oublié -> formulaire -> e-mail -> reset -> reconnexion.
    await user.open("/login")
    user.find(marker="lien-mot-de-passe-oublie").click()
    await user.should_see("Mot de passe oublié", retries=20)
    user.find("Email").type("alice@example.com")
    user.find(marker="btn-envoyer-reinitialisation").click()
    await user.should_see("Si un compte actif correspond à cette adresse", retries=20)
    assert len(liens_recus) == 1

    chemin_reset = urlparse(liens_recus[0]).path + "?" + urlparse(liens_recus[0]).query
    await user.open(chemin_reset)
    await user.should_see("Compte : alice@example.com", retries=20)
    user.find("Nouveau mot de passe").type(_NOUVEAU_MDP)
    user.find("Confirmer le mot de passe").type(_NOUVEAU_MDP)
    user.find(marker="btn-valider-reinitialisation").click()
    await user.should_see("Votre mot de passe a été enregistré", retries=20)

    user.find(marker="btn-retour-connexion").click()
    await user.should_see("Connexion", retries=20)
    user.find("Email").type("alice@example.com")
    user.find("Mot de passe").type(_NOUVEAU_MDP)
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=20)


async def test_ui_jeton_invalide_entetes_et_prod_sans_smtp(
    user: NiceguiUser, base, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = base
    await user.open(f"{CHEMIN_REINITIALISER_MOT_DE_PASSE}?token=jeton-inexistant")
    await user.should_see("invalide", retries=20)
    await user.should_see("Demander un nouveau lien")

    # En-têtes de sécurité même en APP_ENV=prod.
    monkeypatch.setenv("APP_ENV", "prod")
    for chemin in (CHEMIN_MOT_DE_PASSE_OUBLIE, f"{CHEMIN_REINITIALISER_MOT_DE_PASSE}?token=x"):
        rep = await user.http_client.get(chemin)
        assert rep.status_code == 200
        assert rep.headers.get("Cache-Control") == "no-store"
        assert rep.headers.get("Referrer-Policy") == "no-referrer"
        assert rep.headers.get("X-Robots-Tag") == "noindex, nofollow"

    # En prod sans SMTP_HOST : /mot-de-passe-oublie affiche le message administrateur sans formulaire.
    await user.open(CHEMIN_MOT_DE_PASSE_OUBLIE)
    await user.should_see("Contactez un administrateur", retries=20)
    await user.should_not_see("Envoyer le lien de réinitialisation")


async def test_ui_admin_hotel_et_super_admin_reinitialisation(
    user: NiceguiUser, base, hotel_defaut_id: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin = _creer_utilisateur(base, "admin@hotel.test", "Admin", est_admin=True)
    employe = _creer_utilisateur(base, "employe@hotel.test", "Employé")
    multi = _creer_utilisateur(base, "multi@hotel.test", "Multi")
    super_admin = _creer_utilisateur(base, "super@hotel.test", "Super", est_super_admin=True, rattacher_hotel=False)

    autre = creer_hotel_avec_admin(
        nom="Hôtel Deux",
        slug="hotel-deux",
        admin_email="patron2@hotel.test",
        admin_nom="Patron 2",
        admin_mot_de_passe=_MDP_ADMIN,
        verifier_droits=False,
    )
    with db.get_session_globale() as session:
        session.add(UtilisateurHotel(user_id=multi.id, hotel_id=autre.hotel.id, est_admin=False, actif=True))
        session.commit()

    # Admin hôtel génère un lien temporaire pour l'employé mono-hôtel.
    await user.open("/login?redirect_to=/parametres/utilisateurs")
    user.find("Email").type(admin.email)
    user.find("Mot de passe").type(_MDP_INITIAL)
    user.find("Se connecter").click()
    await user.should_see("Créer un compte", retries=20)

    user.find(marker=f"reinitialiser-mdp-{employe.id}").click()
    await user.should_see(f"Réinitialiser le mot de passe de {employe.nom}", retries=20)
    user.find("Votre mot de passe complet").type(_MDP_INITIAL)
    user.find(marker="confirmer-operation-compte").click()
    await user.should_see("Lien de réinitialisation généré", retries=20)

    champ_lien = next(iter(user.find(marker="lien-reinitialisation-genere").elements))
    assert isinstance(champ_lien, ui.input)
    lien_genere = champ_lien.value
    assert "/reinitialiser-mot-de-passe?token=" in lien_genere

    # Multi-hôtels sans SMTP -> message informatif sans bouton de génération de lien.
    user.find("Fermer").click()
    user.find(marker=f"reinitialiser-mdp-{multi.id}").click()
    await user.should_see("aucun serveur SMTP n'est configuré", retries=20)
    user.find("Fermer").click()

    # Déconnexion puis connexion super-admin sur /admin/hotels -> Membres -> Réinitialiser MDP.
    with user.client:
        auth.logout_user()
    await user.open(f"/login?redirect_to={CHEMIN_ADMIN_HOTELS}")
    user.find("Email").type(super_admin.email)
    user.find("Mot de passe").type(_MDP_INITIAL)
    user.find("Se connecter").click()
    await user.should_see("Administration de la plateforme", retries=20)

    user.find(marker="membres-hotel-panorama").click()
    await user.should_see(multi.email, retries=20)
    user.find(marker=f"admin-reset-mdp-{multi.id}").click()
    await user.should_see(f"Réinitialiser le mot de passe de {multi.nom}", retries=20)
    user.find(marker="admin-reset-mdp-confirm").type(_MDP_INITIAL)
    user.find(marker="admin-reset-mdp-valider").click()
    await user.should_see("Lien de réinitialisation généré", retries=20)

    # Le lien généré par l'employé fonctionne pour réinitialiser son mot de passe.
    with user.client:
        auth.logout_user()
    jeton_employe = _extraire_jeton(lien_genere)
    consommer_reinitialisation_mot_de_passe(jeton_employe, _NOUVEAU_MDP, _NOUVEAU_MDP, "127.0.0.1")
    with Session(base) as session:
        assert authenticate(session, employe.email, _NOUVEAU_MDP).id == employe.id


# --- CLI de secours ---


def test_cli_reinitialiser_mot_de_passe(
    base, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    alice = _creer_utilisateur(base, "cli@example.com", "CLI User")

    # 1. Mode --lien
    monkeypatch.setattr(sys, "argv", ["comptes", "reinitialiser-mot-de-passe", "cli@example.com", "--lien"])
    comptes.main()
    sortie_lien = capsys.readouterr().out
    match = re.search(r"http://127\.0\.0\.1:8080/reinitialiser-mot-de-passe\?token=[^\s]+", sortie_lien)
    assert match is not None
    jeton_cli = _extraire_jeton(match.group(0))
    assert verifier_jeton_reinitialisation(jeton_cli, "127.0.0.1").user_id == alice.id

    # 2. Mode --envoyer-email
    envoyes: list[str] = []
    monkeypatch.setattr(
        reinitialisation_mdp,
        "envoyer_email_reinitialisation",
        lambda dest, nom, lien, duree: envoyes.append(dest) or True,
    )
    monkeypatch.setattr(sys, "argv", ["comptes", "reinitialiser-mot-de-passe", "cli@example.com", "--envoyer-email"])
    comptes.main()
    sortie_email = capsys.readouterr().out
    assert "E-mail de réinitialisation envoyé à cli@example.com" in sortie_email
    assert envoyes == ["cli@example.com"]

    # Le jeton précédent a été révoqué par le nouveau.
    with pytest.raises(JetonReinitialisationInvalide):
        verifier_jeton_reinitialisation(jeton_cli, "127.0.0.1")

    # 3. Mode direct (interactif) : change le mot de passe, incrémente version_session et révoque les jetons.
    monkeypatch.setattr(comptes, "getpass", lambda _invite: _NOUVEAU_MDP)
    monkeypatch.setattr(sys, "argv", ["comptes", "reinitialiser-mot-de-passe", "cli@example.com"])
    comptes.main()
    sortie_direct = capsys.readouterr().out
    assert "Mot de passe mis à jour pour cli@example.com" in sortie_direct

    with Session(base) as session:
        user_maj = authenticate(session, "cli@example.com", _NOUVEAU_MDP)
        assert user_maj is not None
        assert user_maj.version_session == 1
        jetons_actifs = session.exec(
            select(ReinitialisationMotDePasse).where(
                ReinitialisationMotDePasse.user_id == alice.id,
                ReinitialisationMotDePasse.revoque_le.is_(None),
                ReinitialisationMotDePasse.utilise_le.is_(None),
            )
        ).all()
        assert jetons_actifs == []
