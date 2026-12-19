from __future__ import annotations

import socket
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from nicegui.testing import User
from sqlmodel import Session

from ma_receptionniste import email_hotel
from ma_receptionniste.auth import CHEMIN_OAUTH_MICROSOFT_CALLBACK, register_user
from ma_receptionniste.email_hotel import (
    SCOPES_MICROSOFT_OAUTH,
    URL_GOOGLE_APP_PASSWORDS,
    URL_GOOGLE_SECURITE,
    URL_GRAPH_ME,
)

_MDP = "AdminEmailUi2026!"


class _FauxSMTP:
    def __init__(self, *args, **kwargs) -> None:
        self.messages: list[object] = []

    def __enter__(self) -> _FauxSMTP:
        return self

    def __exit__(self, *args) -> None:
        return None

    def ehlo(self) -> None:
        return None

    def starttls(self, *, context=None) -> None:
        return None

    def login(self, user: str, password: str) -> None:
        return None

    def send_message(self, message) -> None:
        self.messages.append(message)


class _FauxIMAP:
    def __init__(self, *args, **kwargs) -> None:
        self.logins: list[tuple[str, str]] = []

    def starttls(self, *, ssl_context=None) -> None:
        return None

    def login(self, user: str, password: str) -> tuple[str, list[bytes]]:
        self.logins.append((user, password))
        return "OK", [b"Logged in"]

    def noop(self) -> tuple[str, list[bytes]]:
        return "OK", [b"NOOP completed"]

    def logout(self) -> tuple[str, list[bytes]]:
        return "BYE", [b"Logging out"]


def _dns_public(host: str, port: int, *args, **kwargs):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]


async def _connecter(user: User, base, email: str, nom: str, *, est_admin: bool) -> None:
    with Session(base) as session:
        register_user(session, email, nom, _MDP, est_admin=est_admin)
        session.commit()
    await user.open("/login")
    user.find("Email").type(email)
    user.find("Mot de passe").type(_MDP)
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)


def _par_marque(user: User, marque: str):
    return next(iter(user.find(marker=marque).elements))


async def test_acces_email_admin_et_callback_interdits_aux_non_admins(user: User, base) -> None:
    await _connecter(user, base, "employe.mail@hotel-panorama.fr", "Employé", est_admin=False)
    assert (await user.http_client.get("/parametres/email")).status_code == 403
    rep_cb = await user.http_client.get(
        f"{CHEMIN_OAUTH_MICROSOFT_CALLBACK}?code=abc&state=xyz",
        follow_redirects=False,
    )
    assert rep_cb.status_code == 403
    assert rep_cb.headers.get("Cache-Control") == "no-store"
    assert rep_cb.headers.get("Referrer-Policy") == "no-referrer"


async def test_parcours_gmail_options_desactivation_et_deconnexion(
    user: User,
    base,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(email_hotel.socket, "getaddrinfo", _dns_public)
    monkeypatch.setattr(email_hotel.smtplib, "SMTP_SSL", _FauxSMTP)
    monkeypatch.setattr(email_hotel.smtplib, "SMTP", _FauxSMTP)
    monkeypatch.setattr(email_hotel.imaplib, "IMAP4_SSL", _FauxIMAP)
    monkeypatch.setattr(email_hotel.imaplib, "IMAP4", _FauxIMAP)

    await _connecter(user, base, "admin.mail@hotel-panorama.fr", "Admin Mail", est_admin=True)
    await user.open("/parametres/email")
    await user.should_see("Compte d’envoi de l’établissement", retries=20)
    await user.should_see("Non configuré")
    await user.should_see("Outlook / Microsoft 365")
    await user.should_see("Gmail / Google Workspace")
    await user.should_see("Autre fournisseur (SMTP)")

    # Assistant visuel 3 étapes et liens Google directs.
    assert _par_marque(user, "lien-google-securite").props.get("href") == URL_GOOGLE_SECURITE
    assert _par_marque(user, "lien-google-app-passwords").props.get("href") == URL_GOOGLE_APP_PASSWORDS
    # Sans variables MICROSOFT_OAUTH_*, le bouton Microsoft est désactivé.
    assert _par_marque(user, "btn-connecter-microsoft").enabled is False

    # Configurer Gmail Voie Rapide.
    user.find(marker="btn-configurer-gmail").click()
    await user.should_see("Configurer Gmail / Google Workspace", retries=15)
    _par_marque(user, "gmail-adresse").set_value("hotel.demo@gmail.com")
    _par_marque(user, "gmail-mot-de-passe").set_value("abcd efgh ijkl mnop")
    _par_marque(user, "gmail-nom-expediteur").set_value("Hôtel Panorama")
    _par_marque(user, "gmail-reply-to").set_value("contact@hotel-panorama.fr")
    user.find(marker="btn-valider-gmail").click()

    await user.should_see("Compte Gmail vérifié et connecté.", retries=15)
    await user.should_see("Connecté")
    await user.should_see("hotel.demo@gmail.com")
    await user.should_see("contact@hotel-panorama.fr")
    await user.should_see("IMAP · imap.gmail.com:993 (SSL/TLS)")

    # Envoi de test.
    user.find(marker="btn-tester-email").click()
    await user.should_see("Envoyer un e-mail de test", retries=15)
    assert _par_marque(user, "test-email-destinataire").value == "admin.mail@hotel-panorama.fr"
    user.find(marker="btn-valider-test-email").click()
    await user.should_see("E-mail de test envoyé avec succès.", retries=15)

    # Options d'expéditeur.
    user.find(marker="btn-options-email").click()
    await user.should_see("Options d’expéditeur", retries=15)
    _par_marque(user, "options-nom-expediteur").set_value("Réception Panorama")
    user.find(marker="btn-valider-options-email").click()
    await user.should_see("Réception Panorama", retries=15)

    # Désactivation puis réactivation.
    user.find(marker="btn-basculer-email").click()
    await user.should_see("Désactivé", retries=15)
    user.find(marker="btn-basculer-email").click()
    await user.should_see("Connecté", retries=15)

    # Déconnexion avec confirmation.
    user.find(marker="btn-deconnecter-email").click()
    await user.should_see("Déconnecter le compte e-mail ?", retries=15)
    user.find(marker="btn-confirmer-deconnexion-email").click()
    await user.should_see("Non configuré", retries=15)


async def test_smtp_autre_preset_preremplit_champs(
    user: User,
    base,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(email_hotel.socket, "getaddrinfo", _dns_public)
    monkeypatch.setattr(email_hotel.smtplib, "SMTP_SSL", _FauxSMTP)
    monkeypatch.setattr(email_hotel.smtplib, "SMTP", _FauxSMTP)
    monkeypatch.setattr(email_hotel.imaplib, "IMAP4_SSL", _FauxIMAP)
    monkeypatch.setattr(email_hotel.imaplib, "IMAP4", _FauxIMAP)

    await _connecter(user, base, "admin.smtp@hotel-panorama.fr", "Admin SMTP", est_admin=True)
    await user.open("/parametres/email")
    user.find(marker="btn-configurer-smtp").click()
    await user.should_see("Configurer un compte SMTP", retries=15)
    assert _par_marque(user, "smtp-host").value == "ssl0.ovh.net"
    assert _par_marque(user, "smtp-port").value == 465
    assert _par_marque(user, "smtp-security").value == "ssl"
    assert _par_marque(user, "smtp-activer-imap").value is True
    assert _par_marque(user, "imap-host").value == "ssl0.ovh.net"
    assert _par_marque(user, "imap-port").value == 993
    assert _par_marque(user, "imap-security").value == "ssl"

    _par_marque(user, "smtp-preset").set_value("brevo")
    assert _par_marque(user, "smtp-host").value == "smtp-relay.brevo.com"
    assert _par_marque(user, "smtp-port").value == 587
    assert _par_marque(user, "smtp-security").value == "starttls"
    assert _par_marque(user, "smtp-activer-imap").value is False
    await user.should_not_see(marker="imap-host")

    _par_marque(user, "smtp-adresse").set_value("resa@hotel-panorama.fr")
    _par_marque(user, "smtp-mot-de-passe").set_value("cle-brevo-ui")
    user.find(marker="btn-valider-smtp").click()
    await user.should_see("Compte SMTP vérifié et connecté.", retries=15)
    await user.should_see("SMTP · Brevo")
    await user.should_see("resa@hotel-panorama.fr")
    await user.should_see("Non configurée (envoi seul)")

    # Activer un IMAP personnalisé sur le compte Brevo existant.
    user.find(marker="btn-modifier-email").click()
    await user.should_see("Configurer un compte SMTP", retries=15)
    _par_marque(user, "smtp-activer-imap").set_value(True)
    assert _par_marque(user, "imap-host").value == ""
    _par_marque(user, "imap-host").set_value("imap.mon-hebergeur.fr")
    _par_marque(user, "imap-port").set_value(993)
    _par_marque(user, "imap-user").set_value("boite@hotel-panorama.fr")
    _par_marque(user, "imap-mot-de-passe").set_value("secret-imap")
    user.find(marker="btn-valider-smtp").click()
    await user.should_see("IMAP · imap.mon-hebergeur.fr:993 (SSL/TLS)", retries=15)


async def test_callback_oauth_microsoft_et_bandeau_staging(
    user: User,
    base,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("APP_ENV", "staging")
    monkeypatch.setenv("APP_PUBLIC_URL", "https://staging.example.com")
    monkeypatch.setenv("MICROSOFT_OAUTH_CLIENT_ID", "ms-ui-client")
    monkeypatch.setenv("MICROSOFT_OAUTH_CLIENT_SECRET", "ms-ui-secret")

    def faux_post(url, data=None, json=None, headers=None, timeout=None):
        assert "/oauth2/v2.0/token" in url
        return httpx.Response(
            200,
            json={
                "access_token": "tok-ui-access",
                "refresh_token": "tok-ui-refresh",
                "expires_in": 3600,
                "scope": SCOPES_MICROSOFT_OAUTH,
            },
        )

    def faux_get(url, params=None, headers=None, timeout=None):
        assert url == URL_GRAPH_ME
        return httpx.Response(200, json={"id": "oid-ui", "mail": "accueil@hotel-m365.fr", "displayName": "Accueil"})

    monkeypatch.setattr(email_hotel.httpx, "post", faux_post)
    monkeypatch.setattr(email_hotel.httpx, "get", faux_get)

    await _connecter(user, base, "admin.ms@hotel-panorama.fr", "Admin MS", est_admin=True)
    await user.open("/parametres/email")
    await user.should_see(marker="bandeau-staging-email", retries=20)
    await user.should_see("admin.ms@hotel-panorama.fr")
    assert _par_marque(user, "btn-connecter-microsoft").enabled is True

    # Initier via le service puis appeler le callback HTTP réel avec la session utilisateur.
    from ma_receptionniste.auth import hotel_id_courant
    from ma_receptionniste.tenant import contexte_hotel

    with user.client:
        hid = hotel_id_courant()
        if hid is None:
            from ma_receptionniste.auth import lire_session

            etat_sess = lire_session()
            assert etat_sess is not None and etat_sess.hotel_id is not None
            hid = etat_sess.hotel_id
        with contexte_hotel(hid):
            url_oauth = email_hotel.initier_oauth_microsoft()
    state = parse_qs(urlparse(url_oauth).query)["state"][0]

    rep = await user.http_client.get(
        f"{CHEMIN_OAUTH_MICROSOFT_CALLBACK}?code=code-ui&state={state}",
        follow_redirects=False,
    )
    assert rep.status_code == 303
    assert rep.headers.get("location") == "/parametres/email?oauth_statut=microsoft_ok"
    assert rep.headers.get("Cache-Control") == "no-store"
    assert rep.headers.get("Referrer-Policy") == "no-referrer"

    await user.open("/parametres/email?oauth_statut=microsoft_ok")
    await user.should_see("Compte Outlook / Microsoft 365 connecté avec succès.", retries=20)
    await user.should_see("accueil@hotel-m365.fr")
    await user.should_see("Outlook / Microsoft 365 (OAuth 2.0)")
