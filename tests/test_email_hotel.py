from __future__ import annotations

import base64
import json
import smtplib
import socket
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlparse

import httpx
import psycopg.errors
import pytest
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError
from sqlmodel import Session

from ma_receptionniste import db, email_hotel
from ma_receptionniste.administration import creer_hotel_avec_admin
from ma_receptionniste.auth import register_user
from ma_receptionniste.email_hotel import (
    SCOPES_MICROSOFT_OAUTH,
    URL_GRAPH_ME,
    URL_GRAPH_SEND_MAIL,
    AccesEmailAdminRefuse,
    AuthentificationEmailHotelExpiree,
    CompteEmailIndisponible,
    ConfigurationEmailHotelInvalide,
    ConnexionEmailHotelImpossible,
    PieceJointeEmail,
    QuotaEmailHotelDepasse,
    deconnecter_compte_email,
    definir_compte_email_actif,
    email_redirection_staging,
    envoyer_email_hotel,
    envoyer_email_test,
    etat_messagerie_hotel,
    finaliser_oauth_microsoft,
    initier_oauth_microsoft,
    lire_compte_email_admin,
    messagerie_hotel_disponible,
    modifier_options_compte_email,
    valider_hote_smtp_reseau,
)
from ma_receptionniste.models import CompteEmail, FournisseurEmail, StatutCompteEmail, User
from ma_receptionniste.tenant import contexte_hotel

_MDP = "EmailHotelSecret2026!"


class _FauxSMTP:
    def __init__(self, instances: list[_FauxSMTP], *, mode: str, auth_error: bool = False) -> None:
        self.mode = mode
        self.auth_error = auth_error
        self.host = ""
        self.port = 0
        self.starttls_appele = False
        self.login_args: tuple[str, str] | None = None
        self.messages: list[object] = []
        instances.append(self)

    def __enter__(self) -> _FauxSMTP:
        return self

    def __exit__(self, *args) -> None:
        return None

    def ehlo(self) -> None:
        return None

    def starttls(self, *, context=None) -> None:
        assert context is not None
        self.starttls_appele = True

    def login(self, user: str, password: str) -> None:
        if self.auth_error:
            raise smtplib.SMTPAuthenticationError(535, b"5.7.8 Username and Password not accepted")
        self.login_args = (user, password)

    def send_message(self, message) -> None:
        self.messages.append(message)


def _dns_public(host: str, port: int, *args, **kwargs):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]


def _patch_smtp(
    monkeypatch: pytest.MonkeyPatch,
    *,
    auth_error: bool = False,
) -> list[_FauxSMTP]:
    instances: list[_FauxSMTP] = []

    def creer_ssl(host, port, timeout=None, context=None):
        client = _FauxSMTP(instances, mode="ssl", auth_error=auth_error)
        client.host = host
        client.port = port
        return client

    def creer_smtp(host, port, timeout=None):
        client = _FauxSMTP(instances, mode="starttls", auth_error=auth_error)
        client.host = host
        client.port = port
        return client

    monkeypatch.setattr(email_hotel.socket, "getaddrinfo", _dns_public)
    monkeypatch.setattr(email_hotel.smtplib, "SMTP_SSL", creer_ssl)
    monkeypatch.setattr(email_hotel.smtplib, "SMTP", creer_smtp)
    return instances


def _creer_admin_et_employe(hotel_id: int, suffixe: str = "a") -> tuple[User, User]:
    with db.get_session(hotel_id) as session:
        admin = register_user(
            session,
            f"admin-{suffixe}@hotel-panorama.fr",
            f"Admin {suffixe.upper()}",
            _MDP,
            hotel_id=hotel_id,
            est_admin=True,
        )
        employe = register_user(
            session,
            f"reception-{suffixe}@hotel-panorama.fr",
            f"Réception {suffixe.upper()}",
            _MDP,
            hotel_id=hotel_id,
            est_admin=False,
        )
        session.refresh(admin)
        session.refresh(employe)
        session.expunge(admin)
        session.expunge(employe)
        return admin, employe


def _jwt_factice(claims: dict) -> str:
    entete = base64.urlsafe_b64encode(b'{"alg":"none"}').rstrip(b"=").decode("ascii")
    corps = base64.urlsafe_b64encode(json.dumps(claims).encode("utf-8")).rstrip(b"=").decode("ascii")
    return f"{entete}.{corps}.sig"


def test_rls_isolation_compte_email_entre_hotels(
    base,
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_smtp(monkeypatch)
    admin_a, _ = _creer_admin_et_employe(hotel_defaut_id, "rlsa")
    creation_b = creer_hotel_avec_admin(
        nom="Hôtel Azur Email",
        slug="hotel-azur-email",
        admin_email="admin@hotel-azur-email.fr",
        admin_nom="Admin Azur",
        admin_mot_de_passe=_MDP,
        verifier_droits=False,
    )
    hotel_b = creation_b.hotel.id
    assert hotel_b is not None

    monkeypatch.setattr(email_hotel, "current_user", lambda: admin_a)
    with contexte_hotel(hotel_defaut_id):
        email_hotel.tester_et_enregistrer_compte_smtp(
            adresse_email="bonjour@hotel-panorama.fr",
            mot_de_passe="abcd efgh ijkl mnop",
            preset_smtp="gmail",
        )

    # Hôtel B ne voit pas le compte d'Hôtel A.
    with contexte_hotel(hotel_b):
        assert etat_messagerie_hotel().connecte is False
        assert messagerie_hotel_disponible() is False

    # Tentative SQL directe d'insertion cross-tenant bloquée par RLS WITH CHECK.
    with contexte_hotel(hotel_b), Session(base) as session_sql:
        with pytest.raises(ProgrammingError) as exc:
            session_sql.execute(
                text(
                    "INSERT INTO compte_email (hotel_id, fournisseur, statut, adresse_email) "
                    "VALUES (:hid, 'smtp', 'actif', 'pirate@example.com')"
                ),
                {"hid": hotel_defaut_id},
            )
            session_sql.flush()
        assert isinstance(exc.value.orig, psycopg.errors.InsufficientPrivilege)

    # En session globale sans app.current_hotel_id, RLS masque la ligne.
    with db.get_session_globale() as session_g:
        assert session_g.execute(text("SELECT count(*) FROM compte_email")).scalar_one() == 0


def test_gmail_voie_rapide_chiffrement_et_permissions(
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    instances = _patch_smtp(monkeypatch)
    admin, employe = _creer_admin_et_employe(hotel_defaut_id, "gm")

    # Un non-admin ne peut pas configurer ni lire les détails admin.
    monkeypatch.setattr(email_hotel, "current_user", lambda: employe)
    with contexte_hotel(hotel_defaut_id):
        with pytest.raises(AccesEmailAdminRefuse):
            email_hotel.tester_et_enregistrer_compte_smtp(
                adresse_email="hotel@gmail.com",
                mot_de_passe="abcd efgh ijkl mnop",
                preset_smtp="gmail",
            )
        with pytest.raises(AccesEmailAdminRefuse):
            lire_compte_email_admin()

    # L'admin connecte Gmail avec espaces dans le mot de passe d'application.
    monkeypatch.setattr(email_hotel, "current_user", lambda: admin)
    with contexte_hotel(hotel_defaut_id):
        resume = email_hotel.tester_et_enregistrer_compte_smtp(
            adresse_email="hotel@gmail.com",
            mot_de_passe="abcd efgh ijkl mnop",
            preset_smtp="gmail",
            nom_expediteur="Hôtel Panorama",
            adresse_reponse="contact@hotel-panorama.fr",
        )
        assert resume.fournisseur == FournisseurEmail.smtp
        assert resume.preset_smtp == "gmail"
        assert resume.smtp_host == "smtp.gmail.com"
        assert resume.smtp_port == 465
        assert resume.smtp_security == "ssl"
        assert resume.smtp_password_configure is True
        assert resume.statut == StatutCompteEmail.actif
        assert instances[-1].login_args == ("hotel@gmail.com", "abcdefghijklmnop")

        # Secret chiffré en base (non stocké en clair).
        with db.get_session(hotel_defaut_id) as session:
            brut = session.get(CompteEmail, hotel_defaut_id)
            assert brut is not None
            assert brut.smtp_password_chiffre is not None
            assert "abcdefghijklmnop" not in brut.smtp_password_chiffre
            assert "abcd efgh" not in brut.smtp_password_chiffre

        # Le résumé n'expose aucun secret.
        assert "abcdefghijklmnop" not in repr(resume)

    # Un réceptionniste peut consulter l'état public et envoyer un e-mail métier.
    monkeypatch.setattr(email_hotel, "current_user", lambda: employe)
    with contexte_hotel(hotel_defaut_id):
        etat = etat_messagerie_hotel()
        assert etat.connecte is True and etat.actif is True
        assert etat.adresse_email == "hotel@gmail.com"
        assert messagerie_hotel_disponible() is True

        resultat = envoyer_email_hotel(
            "client@example.com",
            "Confirmation",
            "Bonjour client",
            pieces_jointes=[PieceJointeEmail("facture.pdf", b"%PDF-1.4", "application/pdf")],
        )
        assert resultat.destinataires_effectifs == ("client@example.com",)
        assert resultat.redirige_staging is False
        msg = instances[-1].messages[-1]
        assert msg["To"] == "client@example.com"
        assert msg["Reply-To"] == "contact@hotel-panorama.fr"
        assert any(part.get_filename() == "facture.pdf" for part in msg.walk())

        # Mais il ne peut pas désactiver ni déconnecter le compte.
        with pytest.raises(AccesEmailAdminRefuse):
            definir_compte_email_actif(False)
        with pytest.raises(AccesEmailAdminRefuse):
            deconnecter_compte_email()


def test_gmail_erreur_auth_message_pedagogique_et_ne_sauve_pas(
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_smtp(monkeypatch, auth_error=True)
    admin, _ = _creer_admin_et_employe(hotel_defaut_id, "gmerr")
    monkeypatch.setattr(email_hotel, "current_user", lambda: admin)
    with contexte_hotel(hotel_defaut_id):
        with pytest.raises(ConnexionEmailHotelImpossible, match="mot de passe d’application Google"):
            email_hotel.tester_et_enregistrer_compte_smtp(
                adresse_email="hotel@gmail.com",
                mot_de_passe="mauvais-mot-de-passe",
                preset_smtp="gmail",
            )
        assert lire_compte_email_admin() is None


def test_smtp_autre_presets_conservation_mdp_et_securite(
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    instances = _patch_smtp(monkeypatch)
    admin, _ = _creer_admin_et_employe(hotel_defaut_id, "smtp")
    monkeypatch.setattr(email_hotel, "current_user", lambda: admin)
    with contexte_hotel(hotel_defaut_id):
        # Chiffrement none interdit.
        with pytest.raises(ConfigurationEmailHotelInvalide, match="SSL/TLS ou STARTTLS"):
            email_hotel.tester_et_enregistrer_compte_smtp(
                adresse_email="resa@hotel.fr",
                mot_de_passe="SecretSmtp1!",
                host="smtp.hotel.fr",
                port=25,
                security="none",
                preset_smtp="autre",
            )

        # Connexion Brevo (STARTTLS 587).
        res = email_hotel.tester_et_enregistrer_compte_smtp(
            adresse_email="resa@hotel.fr",
            mot_de_passe="cle-brevo-123",
            smtp_user="login-brevo",
            preset_smtp="brevo",
        )
        assert res.smtp_host == "smtp-relay.brevo.com"
        assert res.smtp_port == 587
        assert res.smtp_security == "starttls"
        assert instances[-1].starttls_appele is True

        # Mise à jour vers OVH en laissant le mot de passe vide -> conserve le mot de passe existant.
        res2 = email_hotel.tester_et_enregistrer_compte_smtp(
            adresse_email="resa@hotel.fr",
            mot_de_passe="",
            smtp_user="resa@hotel.fr",
            preset_smtp="ovh",
        )
        assert res2.smtp_host == "ssl0.ovh.net"
        assert res2.smtp_port == 465
        assert res2.smtp_security == "ssl"
        assert instances[-1].login_args == ("resa@hotel.fr", "cle-brevo-123")

        # Options expéditeur + désactivation / réactivation + déconnexion.
        res3 = modifier_options_compte_email(nom_expediteur="Réception Azur", adresse_reponse="rep@hotel.fr")
        assert res3.nom_expediteur == "Réception Azur"
        assert res3.adresse_reponse == "rep@hotel.fr"

        res4 = definir_compte_email_actif(False)
        assert res4.statut == StatutCompteEmail.desactive
        with pytest.raises(CompteEmailIndisponible, match="désactivé"):
            envoyer_email_hotel("client@example.com", "Test", "Corps")

        res5 = definir_compte_email_actif(True)
        assert res5.statut == StatutCompteEmail.actif

        deconnecter_compte_email()
        assert lire_compte_email_admin() is None


@pytest.mark.parametrize(
    "hote",
    [
        "localhost",
        "sub.localhost",
        "postgres.internal",
        "service.local",
        "127.0.0.1",
        "10.0.0.1",
        "172.16.0.5",
        "192.168.1.10",
        "169.254.169.254",
        "::1",
        "::ffff:127.0.0.1",
    ],
)
def test_ssrf_protection_bloque_adresses_internes(hote: str) -> None:
    with pytest.raises(ConfigurationEmailHotelInvalide):
        valider_hote_smtp_reseau(hote, 587)


def test_ssrf_bloque_dns_resolvant_vers_ip_privee(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        email_hotel.socket,
        "getaddrinfo",
        lambda host, port, type=0: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("172.18.0.4", port))],
    )
    with pytest.raises(ConfigurationEmailHotelInvalide, match="privée ou locale"):
        valider_hote_smtp_reseau("smtp.piege.example.com", 587)


def test_microsoft_oauth_pkce_graph_refresh_et_erreur_auth(
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MICROSOFT_OAUTH_CLIENT_ID", "ms-client-id")
    monkeypatch.setenv("MICROSOFT_OAUTH_CLIENT_SECRET", "ms-client-secret")
    monkeypatch.setenv("APP_PUBLIC_URL", "https://app.example.com")

    admin, employe = _creer_admin_et_employe(hotel_defaut_id, "ms")
    creation_b = creer_hotel_avec_admin(
        nom="Autre Hôtel MS",
        slug="autre-hotel-ms",
        admin_email="admin-b@autre-hotel-ms.fr",
        admin_nom="Admin B",
        admin_mot_de_passe=_MDP,
        verifier_droits=False,
    )
    hotel_b = creation_b.hotel.id
    assert hotel_b is not None

    # 1. Initiation OAuth Microsoft (PKCE S256 + state).
    monkeypatch.setattr(email_hotel, "current_user", lambda: admin)
    with contexte_hotel(hotel_defaut_id):
        url_auth = initier_oauth_microsoft()
    parsed = urlparse(url_auth)
    assert parsed.netloc == "login.microsoftonline.com"
    assert "/common/oauth2/v2.0/authorize" in parsed.path
    qs = parse_qs(parsed.query)
    state = qs["state"][0]
    assert qs["code_challenge_method"] == ["S256"]
    assert qs["scope"] == [SCOPES_MICROSOFT_OAUTH]
    assert qs["redirect_uri"] == ["https://app.example.com/parametres/email/oauth/microsoft/callback"]

    # 2. Rejet state invalide, puis mauvais hôtel (ne consomme qu'une fois).
    with contexte_hotel(hotel_defaut_id):
        with pytest.raises(ConnexionEmailHotelImpossible) as exc_bad:
            finaliser_oauth_microsoft(code="abc", state="inexistant")
        assert exc_bad.value.code == "etat_invalide"

    # Rejeu d'un state access_denied.
    with contexte_hotel(hotel_defaut_id):
        with pytest.raises(ConnexionEmailHotelImpossible) as exc_annule:
            finaliser_oauth_microsoft(code=None, state=state, erreur="access_denied")
        assert exc_annule.value.code == "annule"
        # Le state est consommé : une deuxième tentative échoue en etat_invalide.
        with pytest.raises(ConnexionEmailHotelImpossible) as exc_replay:
            finaliser_oauth_microsoft(code="code-ok", state=state)
        assert exc_replay.value.code == "etat_invalide"

    # Nouveau state refusé sur un autre hôtel.
    with contexte_hotel(hotel_defaut_id):
        state_hotel_a = parse_qs(urlparse(initier_oauth_microsoft()).query)["state"][0]
    monkeypatch.setattr(email_hotel, "current_user", lambda: creation_b.admin)
    with contexte_hotel(hotel_b):
        with pytest.raises(ConnexionEmailHotelImpossible) as exc_cross:
            finaliser_oauth_microsoft(code="code-ok", state=state_hotel_a)
        assert exc_cross.value.code == "etat_invalide"

    # 3. Flux complet nominal (fallback id_token quand mail/userPrincipalName vides).
    monkeypatch.setattr(email_hotel, "current_user", lambda: admin)
    with contexte_hotel(hotel_defaut_id):
        state_ok = parse_qs(urlparse(initier_oauth_microsoft()).query)["state"][0]

    appels_http: list[tuple[str, str, dict]] = []
    etat_graph = {"statut_envoi": 202, "statut_refresh": 200, "compteur_401": 0}

    def faux_post(url, data=None, json=None, headers=None, timeout=None):
        appels_http.append(("POST", url, {"data": data, "json": json, "headers": headers}))
        if "/oauth2/v2.0/token" in url:
            if data["grant_type"] == "authorization_code":
                return httpx.Response(
                    200,
                    json={
                        "access_token": "tok-access-1",
                        "refresh_token": "tok-refresh-1",
                        "expires_in": 3600,
                        "scope": SCOPES_MICROSOFT_OAUTH,
                        "id_token": _jwt_factice({"email": "reception@outlook-hotel.fr", "sub": "sub-123"}),
                    },
                )
            if etat_graph["statut_refresh"] != 200:
                return httpx.Response(400, json={"error": "invalid_grant"})
            return httpx.Response(
                200,
                json={
                    "access_token": "tok-access-2",
                    "expires_in": 3600,
                },
            )
        if url == URL_GRAPH_SEND_MAIL:
            if etat_graph["compteur_401"] > 0:
                etat_graph["compteur_401"] -= 1
                return httpx.Response(401, json={"error": {"code": "InvalidAuthenticationToken"}})
            return httpx.Response(etat_graph["statut_envoi"])
        raise AssertionError(f"POST inattendu : {url}")

    def faux_get(url, params=None, headers=None, timeout=None):
        appels_http.append(("GET", url, {"params": params, "headers": headers}))
        assert url == URL_GRAPH_ME
        return httpx.Response(200, json={"id": "oid-42", "mail": None, "userPrincipalName": ""})

    monkeypatch.setattr(email_hotel.httpx, "post", faux_post)
    monkeypatch.setattr(email_hotel.httpx, "get", faux_get)

    with contexte_hotel(hotel_defaut_id):
        resume = finaliser_oauth_microsoft(code="code-valide", state=state_ok)
        assert resume.fournisseur == FournisseurEmail.microsoft_oauth
        assert resume.adresse_email == "reception@outlook-hotel.fr"
        assert resume.oauth_connecte is True
        assert resume.statut == StatutCompteEmail.actif

        # Secrets chiffrés en base.
        with db.get_session(hotel_defaut_id) as session:
            brut = session.get(CompteEmail, hotel_defaut_id)
            assert brut is not None
            assert "tok-access-1" not in (brut.oauth_access_token_chiffre or "")
            assert "tok-refresh-1" not in (brut.oauth_refresh_token_chiffre or "")

        # Envoi Graph avec pièce jointe et Reply-To (par un réceptionniste).
        monkeypatch.setattr(email_hotel, "current_user", lambda: employe)
        envoyer_email_hotel(
            "client@example.com",
            "Votre devis",
            "Texte simple",
            "<p>HTML</p>",
            pieces_jointes=[PieceJointeEmail("devis.pdf", b"%PDF-1.4", "application/pdf")],
            adresse_reponse="reply@hotel.fr",
        )
        dernier_post = next(p for p in reversed(appels_http) if p[1] == URL_GRAPH_SEND_MAIL)
        payload = dernier_post[2]["json"]
        assert payload["saveToSentItems"] is True
        assert payload["message"]["replyTo"] == [{"emailAddress": {"address": "reply@hotel.fr"}}]
        pj = payload["message"]["attachments"][0]
        assert pj["name"] == "devis.pdf"
        assert base64.b64decode(pj["contentBytes"]) == b"%PDF-1.4"

        # 4. Token expiré -> refresh automatique conservant l'ancien refresh_token.
        with db.get_session(hotel_defaut_id) as session:
            brut = session.get(CompteEmail, hotel_defaut_id)
            assert brut is not None
            brut.oauth_expire_le = datetime.now(UTC) - timedelta(seconds=60)
            session.add(brut)
            session.commit()

        envoyer_email_hotel("client@example.com", "Apres refresh", "Corps")
        assert any(
            p[0] == "POST" and "/oauth2/v2.0/token" in p[1] and p[2]["data"]["grant_type"] == "refresh_token"
            for p in appels_http
        )
        dernier_graph = next(p for p in reversed(appels_http) if p[1] == URL_GRAPH_SEND_MAIL)
        assert dernier_graph[2]["headers"]["Authorization"] == "Bearer tok-access-2"

        # 5. Retry unique sur 401.
        etat_graph["compteur_401"] = 1
        envoyer_email_hotel("client@example.com", "Apres 401", "Corps")
        assert etat_graph["compteur_401"] == 0

        # 6. Refresh en invalid_grant -> statut erreur_auth + blocage réactivation.
        etat_graph["compteur_401"] = 1
        etat_graph["statut_refresh"] = 400
        with pytest.raises(AuthentificationEmailHotelExpiree, match="expiré ou a été révoquée"):
            envoyer_email_hotel("client@example.com", "Echec refresh", "Corps")

        monkeypatch.setattr(email_hotel, "current_user", lambda: admin)
        resume_err = lire_compte_email_admin()
        assert resume_err is not None and resume_err.statut == StatutCompteEmail.erreur_auth
        assert resume_err.derniere_erreur is not None
        with pytest.raises(AuthentificationEmailHotelExpiree, match="reconnexion"):
            definir_compte_email_actif(True)


def test_staging_redirige_vers_admin_et_quota_horaire(
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    instances = _patch_smtp(monkeypatch)
    admin, employe = _creer_admin_et_employe(hotel_defaut_id, "stg")
    monkeypatch.setattr(email_hotel, "current_user", lambda: admin)
    with contexte_hotel(hotel_defaut_id):
        email_hotel.tester_et_enregistrer_compte_smtp(
            adresse_email="bonjour@hotel-panorama.fr",
            mot_de_passe="abcd efgh ijkl mnop",
            preset_smtp="gmail",
        )

    # En staging, un e-mail déclenché par un réceptionniste part vers l'admin, Cc vidé, bandeau + [TEST].
    monkeypatch.setenv("APP_ENV", "staging")
    monkeypatch.setenv("EMAIL_RATE_LIMIT_PAR_HEURE", "2")
    monkeypatch.setattr(email_hotel, "current_user", lambda: employe)
    with contexte_hotel(hotel_defaut_id):
        assert email_redirection_staging() == admin.email
        res = envoyer_email_hotel(
            "vrai-client@example.com",
            "Confirmation séjour",
            "Bonjour vrai client",
            "<p>Bonjour vrai client</p>",
            cc=["copie@example.com"],
        )
        assert res.redirige_staging is True
        assert res.destinataires_effectifs == (admin.email,)
        assert res.destinataires_originaux == ("vrai-client@example.com",)

        msg = instances[-1].messages[-1]
        assert msg["To"] == admin.email
        assert msg["Cc"] is None
        assert msg["Subject"] == "[TEST] Confirmation séjour"
        brut = msg.as_string()
        assert "vrai-client@example.com" in brut
        assert "copie@example.com" in brut

        # Envoi test par l'admin : passe aussi par la redirection staging.
        monkeypatch.setattr(email_hotel, "current_user", lambda: admin)
        res_test = envoyer_email_test("externe@example.com")
        assert res_test.redirige_staging is True
        assert res_test.destinataires_effectifs == (admin.email,)

        # 3e envoi dans la même heure -> quota dépassé.
        with pytest.raises(QuotaEmailHotelDepasse):
            envoyer_email_hotel("autre@example.com", "Trop", "Corps")


@pytest.mark.parametrize(
    ("port", "erreur_brute"),
    [
        (
            993,
            smtplib.SMTPConnectError(
                -1,
                b"[CAPABILITY IMAP4rev1 SASL-IR LOGIN-REFERRALS ID ENABLE IDLE LITERAL+ "
                b"AUTH=PLAIN AUTH=LOGIN] Dovecot on host 115 ready",
            ),
        ),
        (143, smtplib.SMTPConnectError(-1, b"OK [CAPABILITY IMAP4rev1] ready")),
        (465, smtplib.SMTPConnectError(-1, b"Dovecot IMAP4rev1 ready")),
    ],
)
def test_erreur_imap_dovecot_affiche_message_pedagogique(
    monkeypatch: pytest.MonkeyPatch,
    port: int,
    erreur_brute: smtplib.SMTPException,
) -> None:
    def lever_connect(*args, **kwargs):
        raise erreur_brute

    monkeypatch.setattr(email_hotel.socket, "getaddrinfo", _dns_public)
    monkeypatch.setattr(email_hotel.smtplib, "SMTP_SSL", lever_connect)
    monkeypatch.setattr(email_hotel.smtplib, "SMTP", lever_connect)

    securite = "ssl" if port in (465, 993) else "starttls"
    with pytest.raises(ConnexionEmailHotelImpossible, match="IMAP/POP3.*465.*587"):
        email_hotel.tester_connexion_smtp(
            host="mail.example.com",
            port=port,
            security=securite,
            user="contact@example.com",
            password="secret",
        )

