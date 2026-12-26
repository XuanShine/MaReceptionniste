from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import socket
import time
from datetime import date, timedelta
from email import message_from_bytes, policy

import httpx
import pytest
from nicegui import ui
from nicegui.testing import User
from nicegui.testing.user_notify import UserNotify
from sqlmodel import Session, select

from ma_receptionniste import db, email_hotel
from ma_receptionniste.auth import logout_user, register_user
from ma_receptionniste.chiffrement import chiffrer_secret
from ma_receptionniste.consultations import fiche_sejour
from ma_receptionniste.facturation import format_euros
from ma_receptionniste.models import (
    CompteEmail,
    ConfigurationPaiement,
    DemandeRemboursement,
    FournisseurEmail,
    FournisseurPaiement,
    Historique,
    Hotel,
    LienPaiement,
    ModeEnvironnementPaiement,
    Reglement,
    StatutCompteEmail,
    StatutDemandeRemboursement,
    StatutLienPaiement,
    TypeModeleEmailPaiement,
    TypeOperationPaiement,
)
from ma_receptionniste.paiements import (
    creer_configuration_paiement,
    creer_lien_paiement,
    lister_liens_paiement_reservation,
    stripe_psp,
    traiter_webhook_psp,
)
from ma_receptionniste.saisie import (
    ajouter_sejour,
    creer_chambre,
    creer_client,
    creer_reservation,
    creer_type_chambre,
)
from ma_receptionniste.tenant import contexte_hotel
from tests.conftest import url_reservation

_MDP = "PaiementsUi2026!"
_CLE_TEST_1 = "sk_test_51UI000000000000000000000001111"
_CLE_TEST_2 = "sk_test_51UIALT00000000000000000002222"
_WH_SECRET = "whsec_ui_secret_1234567890abcdef"


class _FauxSMTP:
    def __init__(self, messages: list[object]) -> None:
        self._messages = messages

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
        self._messages.append(message)


def _dns_public(host: str, port: int, *args, **kwargs):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]


def _signer_stripe(payload_brut: bytes, secret: str = _WH_SECRET) -> str:
    horodatage = int(time.time())
    charge = f"{horodatage}.".encode() + payload_brut
    sig = hmac.new(secret.encode("utf-8"), charge, hashlib.sha256).hexdigest()
    return f"t={horodatage},v1={sig}"


def _par_marque(user: User, marque: str):
    return next(iter(user.find(marker=marque).elements))


@pytest.fixture
def notify_realiste(monkeypatch: pytest.MonkeyPatch) -> None:
    """Force ui.notify à évaluer ui.context.client comme dans un vrai navigateur.

    Le simulateur NiceGUI remplace ui.notify par UserNotify sans accéder au contexte
    de la page, ce qui masquait les erreurs après suppression d'un dialogue.
    """
    original = UserNotify.__call__

    def appel_avec_contexte(self: UserNotify, *args, **kwargs) -> None:
        _ = ui.context.client
        original(self, *args, **kwargs)

    monkeypatch.setattr(UserNotify, "__call__", appel_avec_contexte)


async def _attendre_fin_actualisation(user: User, reservation_id: int) -> None:
    """Attend la dernière étape du rafraîchissement, sinon la fiche lit encore la base que le test suivant vide."""
    with db.get_session(1) as session:
        nombre = len(session.exec(select(Historique).where(Historique.reservation_id == reservation_id)).all())
    for _ in range(50):
        if _par_marque(user, "compteur-modifications").text == str(nombre):
            return
        await asyncio.sleep(0.1)
    pytest.fail(f"La fiche n'affiche pas les {nombre} modifications attendues.")


async def _connecter(user: User, base, email: str, nom: str, *, est_admin: bool) -> None:
    with Session(base) as session:
        register_user(session, email, nom, _MDP, est_admin=est_admin)
        session.commit()
    await user.open("/login")
    user.find("Email").type(email)
    user.find("Mot de passe").type(_MDP)
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)


def _activer_compte_email_smtp(hotel_id: int) -> None:
    with db.get_session(hotel_id) as session:
        session.add(
            CompteEmail(
                hotel_id=hotel_id,
                fournisseur=FournisseurEmail.smtp,
                statut=StatutCompteEmail.actif,
                adresse_email="reception@hotel-panorama.fr",
                nom_expediteur="Hôtel Panorama",
                smtp_host="smtp.example.com",
                smtp_port=587,
                smtp_security="starttls",
                smtp_user="reception@hotel-panorama.fr",
                smtp_password_chiffre=chiffrer_secret("mot-de-passe-smtp"),
            )
        )
        session.commit()


def _installer_faux_stripe(monkeypatch: pytest.MonkeyPatch, appels: list[tuple[str, str, dict | None]]) -> None:
    compteur = {"refund": 0}

    def faux_request(method: str, url: str, headers=None, params=None, data=None, timeout=None):
        appels.append((method, url, data))
        if method == "GET" and url.endswith("/account"):
            return httpx.Response(
                200,
                json={
                    "id": "acct_ui_test",
                    "livemode": False,
                    "settings": {"dashboard": {"display_name": "Hôtel Panorama Test"}},
                },
            )
        if method == "POST" and url.endswith("/capture"):
            pi_id = url.split("/payment_intents/")[1].split("/capture")[0]
            montant = int(data["amount_to_capture"]) if data and "amount_to_capture" in data else 10000
            return httpx.Response(
                200,
                json={
                    "id": pi_id,
                    "latest_charge": "ch_capture_ui",
                    "amount_received": montant,
                    "status": "succeeded",
                },
            )
        if method == "POST" and url.endswith("/cancel"):
            pi_id = url.split("/payment_intents/")[1].split("/cancel")[0]
            return httpx.Response(200, json={"id": pi_id, "status": "canceled"})
        if method == "POST" and url.endswith("/refunds"):
            compteur["refund"] += 1
            return httpx.Response(
                200,
                json={
                    "id": f"re_ui_{compteur['refund']}",
                    "payment_intent": data["payment_intent"],
                    "charge": "ch_ui_refund",
                    "amount": int(data["amount"]),
                    "status": "succeeded",
                },
            )
        raise AssertionError(f"Appel Stripe inattendu : {method} {url}")

    monkeypatch.setattr(stripe_psp.httpx, "request", faux_request)


def _hotel_panorama() -> tuple[int, str]:
    with db.get_session_globale() as session:
        hotel = session.exec(select(Hotel).where(Hotel.slug == "hotel-panorama")).one()
        assert hotel.id is not None
        return hotel.id, hotel.uuid


def _preparer_sejour(
    hotel_id: int,
    *,
    email_client: str | None = "client.ui@example.com",
    suffixe: str = "1",
) -> tuple[int, int]:
    with contexte_hotel(hotel_id):
        type_ch = creer_type_chambre(f"Double UI {suffixe}")
        chambre_id = creer_chambre(f"501-{hotel_id}-{suffixe}", 1, type_chambre_id=type_ch)
        client_id = creer_client(f"Alice UI {suffixe}", email=email_client)
        res_id = creer_reservation(client_id)
        debut = date.today() + timedelta(days=5)
        ajouter_sejour(res_id, chambre_id, debut, debut + timedelta(days=2), prix_nuit_centimes=12000)
        return res_id, client_id


async def test_admin_paiements_acces_multi_psp_webhook_staging_et_modeles(
    user: User,
    base,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    appels: list[tuple[str, str, dict | None]] = []
    _installer_faux_stripe(monkeypatch, appels)
    monkeypatch.setenv("APP_ENV", "staging")
    monkeypatch.setenv("APP_PUBLIC_URL", "https://staging.hotel-panorama.fr")

    # 1. Refus 403 pour un réceptionniste non-admin.
    await _connecter(user, base, "rec.psp@hotel-panorama.fr", "Réception", est_admin=False)
    assert (await user.http_client.get("/parametres/paiements")).status_code == 403

    with user.client:
        logout_user()

    # 2. Admin accède à /parametres/paiements avec bandeau staging.
    await _connecter(user, base, "admin.psp@hotel-panorama.fr", "Admin PSP", est_admin=True)
    await user.open("/parametres/paiements")
    await user.should_see("Prestataires de paiement", retries=20)
    await user.should_see(marker="bandeau-staging-paiements")
    await user.should_see("Aucun prestataire de paiement configuré pour cet établissement.")

    # 3. Ajout du 1er prestataire Stripe (mode bloqué sur Test en staging).
    user.find(marker="btn-ajouter-psp").click()
    await user.should_see("Ajouter un prestataire", retries=15)
    assert _par_marque(user, "psp-mode-env").value == ModeEnvironnementPaiement.test.value
    assert _par_marque(user, "psp-mode-env").enabled is False
    _par_marque(user, "psp-nom").set_value("Stripe Principal")
    _par_marque(user, "psp-cle-secrete").set_value(_CLE_TEST_1)
    _par_marque(user, "psp-cle-publique").set_value("pk_test_ui_123456")
    _par_marque(user, "psp-webhook-secret").set_value(_WH_SECRET)
    user.find(marker="btn-valider-psp").click()

    await user.should_see("Prestataire ajouté.", retries=15)
    await user.should_see("Stripe Principal")
    await user.should_see("Par défaut")
    await user.should_see("sk_test_…1111")
    # Aucun secret en clair exposé dans le DOM.
    await user.should_not_see(_CLE_TEST_1)
    await user.should_not_see(_WH_SECRET)

    with db.get_session(1) as session:
        cfg1 = session.exec(select(ConfigurationPaiement).where(ConfigurationPaiement.nom == "Stripe Principal")).one()
        cfg1_id = cfg1.id
    assert cfg1_id is not None

    # 4. Test de connexion + dialogue webhook (URL et événements Stripe).
    user.find(marker=f"btn-tester-psp-{cfg1_id}").click()
    await user.should_see("Compte Stripe connecté (Hôtel Panorama Test).", retries=15)

    user.find(marker=f"btn-webhook-psp-{cfg1_id}").click()
    await user.should_see("Webhook — Stripe Principal", retries=15)
    assert "/webhooks/paiements/stripe/" in (_par_marque(user, "champ-url-webhook-psp").value or "")
    await user.should_see("checkout.session.completed")
    await user.should_see("charge.dispute.closed")
    user.find("Fermer").click()

    # 5. Ajout d'un 2e prestataire, modification, bascule par défaut, désactivation et suppression.
    user.find(marker="btn-ajouter-psp").click()
    await user.should_see("Ajouter un prestataire", retries=15)
    _par_marque(user, "psp-nom").set_value("Stripe Secondaire")
    _par_marque(user, "psp-cle-secrete").set_value(_CLE_TEST_2)
    user.find(marker="btn-valider-psp").click()
    await user.should_not_see(marker="btn-valider-psp", retries=15)
    await user.should_see("Stripe Secondaire", retries=15)

    with db.get_session(1) as session:
        cfg2 = session.exec(select(ConfigurationPaiement).where(ConfigurationPaiement.nom == "Stripe Secondaire")).one()
        cfg2_id = cfg2.id
    assert cfg2_id is not None

    user.find(marker=f"btn-modifier-psp-{cfg2_id}").click()
    await user.should_see("Modifier le prestataire", retries=15)
    _par_marque(user, "psp-nom").set_value("Stripe Cautions")
    user.find(marker="btn-valider-psp").click()
    await user.should_not_see(marker="btn-valider-psp", retries=15)
    await user.should_see("Prestataire mis à jour.", retries=15)
    await user.should_see("Stripe Cautions", retries=15)

    user.find(marker=f"btn-defaut-psp-{cfg2_id}").click()
    await user.should_see("« Stripe Cautions » est désormais le prestataire par défaut.", retries=15)

    user.find(marker=f"btn-basculer-psp-{cfg2_id}").click()
    await user.should_see("Prestataire désactivé.", retries=15)

    user.find(marker=f"btn-supprimer-psp-{cfg2_id}").click()
    await user.should_see("Supprimer « Stripe Cautions » ?", retries=15)
    user.find(marker="btn-confirmer-suppression-psp").click()
    await user.should_see("Prestataire supprimé.", retries=15)
    await user.should_not_see(marker=f"carte-psp-{cfg2_id}")

    # 6. Personnalisation, erreur variable inconnue et réinitialisation des 4 modèles d'e-mails.
    for type_m in TypeModeleEmailPaiement:
        await user.should_see(marker=f"carte-modele-paiement-{type_m.value}")

    champ_sujet = _par_marque(user, "modele-paiement-sujet-lien_paiement")
    champ_sujet.set_value("Lien invalide {{ inconnue }}")
    user.find(marker="btn-enregistrer-modele-lien_paiement").click()
    await user.should_see("Variable inconnue", retries=15)

    champ_sujet.set_value("Paiement sécurisé pour {{ nom_client }} ({{ montant }})")
    _par_marque(user, "modele-paiement-message-lien_paiement").set_value(
        "Bonjour {{ nom_client }}, réglez ici : {{ lien_paiement }}"
    )
    user.find(marker="btn-enregistrer-modele-lien_paiement").click()
    await user.should_see("Modèle « Lien de paiement » enregistré.", retries=15)

    user.find(marker="btn-reinitialiser-modele-lien_paiement").click()
    await user.should_see("Modèle « Lien de paiement » réinitialisé par défaut.", retries=15)


@pytest.mark.usefixtures("notify_realiste")
async def test_fiche_creation_partage_qr_eml_email_sans_email_et_annulation(
    user: User,
    base,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    appels: list[tuple[str, str, dict | None]] = []
    messages_smtp: list[object] = []
    _installer_faux_stripe(monkeypatch, appels)
    monkeypatch.setenv("APP_PUBLIC_URL", "https://resa.hotel-panorama.fr")
    monkeypatch.setattr(email_hotel.socket, "getaddrinfo", _dns_public)
    monkeypatch.setattr(email_hotel.smtplib, "SMTP", lambda *a, **kw: _FauxSMTP(messages_smtp))
    monkeypatch.setattr(email_hotel.smtplib, "SMTP_SSL", lambda *a, **kw: _FauxSMTP(messages_smtp))

    await _connecter(user, base, "admin.fiche.pay@hotel-panorama.fr", "Admin Fiche", est_admin=True)
    with contexte_hotel(1):
        with user.client:
            creer_configuration_paiement(
                fournisseur=FournisseurPaiement.stripe,
                nom="Stripe Hôtel",
                mode_environnement=ModeEnvironnementPaiement.test,
                mode_paiement_code="carte",
                cle_secrete=_CLE_TEST_1,
                webhook_secret=_WH_SECRET,
                tester_connexion=False,
            )
        _activer_compte_email_smtp(1)
        res_id, _ = _preparer_sejour(1, email_client="client.ui@example.com", suffixe="avec-mail")
        res_sans_email, _ = _preparer_sejour(1, email_client=None, suffixe="sans-mail")

    # 1. Fiche avec email : création lien d'encaissement pré-rempli au solde (séjour + taxe de séjour).
    with contexte_hotel(1):
        fiche_init = fiche_sejour(res_id)
        assert fiche_init is not None
        solde_attendu = round(fiche_init["totaux"].solde / 100, 2)
    await user.open(url_reservation(res_id))
    await user.should_see("Paiements en ligne & liens", retries=20)
    user.find(marker="btn-creer-lien-paiement").click()
    await user.should_see("Créer un lien de paiement", retries=15)
    assert _par_marque(user, "creer-lien-montant").value == solde_attendu
    user.find(marker="btn-valider-creer-lien").click()

    # Dialogue Partager ouvert automatiquement après création.
    await user.should_see("Partager le lien de paiement", retries=15)
    await user.should_see("Lien de paiement créé.", retries=15)
    with contexte_hotel(1):
        [lien] = lister_liens_paiement_reservation(res_id)
    await user.should_see(marker=f"btn-partager-lien-{lien.id}", retries=15)
    await user.should_see(marker="qr-code-lien")
    url_pub = _par_marque(user, "partage-url-lien").value or ""
    assert url_pub.startswith("https://resa.hotel-panorama.fr/p/")
    assert _par_marque(user, "partage-email-dest").value == "client.ui@example.com"
    assert "data:image/svg+xml;base64," in (_par_marque(user, "qr-code-lien").props.get("src") or "")

    # Téléchargement QR SVG.
    user.find(marker="btn-telecharger-qr-svg").click()
    dl_qr = await user.download.next(timeout=5)
    assert dl_qr.status_code == 200
    assert b"<svg" in dl_qr.content

    # Téléchargement brouillon .eml.
    user.find(marker="btn-telecharger-eml-lien").click()
    dl_eml = await user.download.next(timeout=5)
    assert dl_eml.status_code == 200
    msg_eml = message_from_bytes(dl_eml.content, policy=policy.default)
    assert msg_eml["X-Unsent"] == "1"
    assert msg_eml["To"] == "client.ui@example.com"

    # Envoi direct par e-mail.
    user.find(marker="btn-envoyer-email-lien").click()
    await user.should_see("Lien envoyé par e-mail à client.ui@example.com.", retries=15)
    assert len(messages_smtp) == 1
    await user.should_see("Envoyé 1×", retries=15)

    with contexte_hotel(1):
        [lien] = lister_liens_paiement_reservation(res_id)
        assert lien.nb_envois == 1

    # Réouverture -> bouton devient « Relancer par e-mail ».
    user.find(marker=f"btn-partager-lien-{lien.id}").click()
    await user.should_see("Relancer par e-mail", retries=15)
    user.find(marker="btn-envoyer-email-lien").click()
    await user.should_see("Relance envoyée par e-mail à client.ui@example.com.", retries=15)
    assert len(messages_smtp) == 2

    # Annulation du lien.
    user.find(marker=f"btn-annuler-lien-{lien.id}").click()
    await user.should_see("Annuler ce lien de paiement ?", retries=15)
    user.find(marker="btn-confirmer-annuler-lien").click()
    await user.should_see("Lien de paiement annulé.", retries=15)
    await user.should_see("Annulé", retries=15)

    # 2. Fiche sans e-mail client : création puis ouverture du dialogue Partager sans erreur.
    await user.open(url_reservation(res_sans_email))
    await user.should_see("Paiements en ligne & liens", retries=20)
    user.find(marker="btn-creer-lien-paiement").click()
    await user.should_see("Créer un lien de paiement", retries=15)
    user.find(marker="btn-valider-creer-lien").click()
    await user.should_see("Partager le lien de paiement", retries=15)
    assert (_par_marque(user, "partage-email-dest").value or "") == ""
    await user.should_see(marker="qr-code-lien")


@pytest.mark.usefixtures("notify_realiste")
async def test_fiche_creation_avec_envoi_immediat_actualise_la_liste(
    user: User,
    base,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    appels: list[tuple[str, str, dict | None]] = []
    messages_smtp: list[object] = []
    _installer_faux_stripe(monkeypatch, appels)
    monkeypatch.setenv("APP_PUBLIC_URL", "https://resa.hotel-panorama.fr")
    monkeypatch.setattr(email_hotel.socket, "getaddrinfo", _dns_public)
    monkeypatch.setattr(email_hotel.smtplib, "SMTP", lambda *a, **kw: _FauxSMTP(messages_smtp))
    monkeypatch.setattr(email_hotel.smtplib, "SMTP_SSL", lambda *a, **kw: _FauxSMTP(messages_smtp))

    await _connecter(user, base, "admin.envoi.immediat@hotel-panorama.fr", "Admin Envoi", est_admin=True)
    with contexte_hotel(1):
        with user.client:
            creer_configuration_paiement(
                fournisseur=FournisseurPaiement.stripe,
                nom="Stripe Hôtel",
                mode_environnement=ModeEnvironnementPaiement.test,
                mode_paiement_code="carte",
                cle_secrete=_CLE_TEST_1,
                webhook_secret=_WH_SECRET,
                tester_connexion=False,
            )
        _activer_compte_email_smtp(1)
        res_id, _ = _preparer_sejour(1, email_client="client.ui@example.com", suffixe="envoi-immediat")

    await user.open(url_reservation(res_id))
    await user.should_see("Paiements en ligne & liens", retries=20)
    user.find(marker="btn-creer-lien-paiement").click()
    await user.should_see("Créer un lien de paiement", retries=15)
    _par_marque(user, "creer-lien-envoyer-immediatement").set_value(True)
    user.find(marker="btn-valider-creer-lien").click()

    await user.should_see("Lien créé et envoyé par e-mail à client.ui@example.com.", retries=15)
    assert len(messages_smtp) == 1
    with contexte_hotel(1):
        [lien] = lister_liens_paiement_reservation(res_id)
    await user.should_see(marker=f"btn-partager-lien-{lien.id}", retries=15)
    await user.should_see("Envoyé 1×", retries=15)
    await _attendre_fin_actualisation(user, res_id)


@pytest.mark.usefixtures("notify_realiste")
async def test_fiche_caution_capture_liberation_et_verrouillage_reglement_en_ligne(
    user: User,
    base,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    appels: list[tuple[str, str, dict | None]] = []
    _installer_faux_stripe(monkeypatch, appels)
    monkeypatch.setenv("APP_PUBLIC_URL", "https://resa.hotel-panorama.fr")

    await _connecter(user, base, "admin.caution@hotel-panorama.fr", "Admin Caution", est_admin=True)
    hotel_id, hotel_uuid = _hotel_panorama()
    with contexte_hotel(hotel_id):
        with user.client:
            cfg = creer_configuration_paiement(
                fournisseur=FournisseurPaiement.stripe,
                nom="Stripe Caution",
                mode_environnement=ModeEnvironnementPaiement.test,
                mode_paiement_code="carte",
                cle_secrete=_CLE_TEST_1,
                webhook_secret=_WH_SECRET,
                tester_connexion=False,
            )
            res_id, _ = _preparer_sejour(hotel_id, suffixe="caution")
            caution_1 = creer_lien_paiement(
                res_id,
                montant_centimes=20000,
                motif="Caution mini-bar",
                type_operation=TypeOperationPaiement.preautorisation,
                configuration_paiement_id=cfg.id,
            )
            caution_2 = creer_lien_paiement(
                res_id,
                montant_centimes=15000,
                motif="Caution clé",
                type_operation=TypeOperationPaiement.preautorisation,
                configuration_paiement_id=cfg.id,
            )
        # Marquer les deux cautions comme autorisées via webhook signé.
        for idx, c_lien in enumerate((caution_1, caution_2), start=1):
            payload = json.dumps(
                {
                    "id": f"evt_auth_{idx}",
                    "type": "payment_intent.amount_capturable_updated",
                    "data": {
                        "object": {
                            "id": f"pi_caution_{idx}",
                            "amount": c_lien.montant_demande_centimes,
                            "amount_capturable": c_lien.montant_demande_centimes,
                            "currency": "eur",
                            "metadata": {"lien_uuid": c_lien.uuid},
                        }
                    },
                }
            ).encode("utf-8")
            traiter_webhook_psp(
                FournisseurPaiement.stripe,
                hotel_uuid,
                cfg.uuid,
                payload,
                {"Stripe-Signature": _signer_stripe(payload)},
            )

    await user.open(url_reservation(res_id))
    await user.should_see("Caution autorisée", retries=20)

    # Capture partielle de caution_1 (100 € sur 200 €).
    user.find(marker=f"btn-capturer-lien-{caution_1.id}").click()
    await user.should_see("Capturer la caution", retries=15)
    _par_marque(user, "capture-montant-lien").set_value(100.0)
    user.find(marker="btn-confirmer-capture-lien").click()
    await user.should_see("Caution capturée et règlement enregistré.", retries=15)

    with contexte_hotel(1):
        fiche = fiche_sejour(res_id)
        assert fiche is not None
        assert len(fiche["reglements"]) == 1
        regl = fiche["reglements"][0]
        assert regl["en_ligne"] is True
        assert regl["montant_centimes"] == 10000
        regl_id = regl["id"]

    # Ligne règlement verrouillée : badge "En ligne" + icône cadenas, pas de bouton supprimer.
    await user.should_see(marker=f"badge-reglement-en-ligne-{regl_id}", retries=15)
    await user.should_see(marker=f"verrou-reglement-{regl_id}")
    await user.should_not_see(marker=f"supprimer-reglement-{regl_id}")
    textes_ui = " ".join(
        el.text for el in user.client.elements.values() if hasattr(el, "text") and isinstance(el.text, str)
    )
    assert format_euros(fiche["totaux"].solde) in textes_ui

    # Libération de caution_2.
    user.find(marker=f"btn-liberer-lien-{caution_2.id}").click()
    await user.should_see("Libérer cette caution ?", retries=15)
    user.find(marker="btn-confirmer-liberer-lien").click()
    await user.should_see("Caution libérée.", retries=15)


@pytest.mark.usefixtures("notify_realiste")
async def test_fiche_remboursement_maker_checker_direct_et_confirmation_email(
    user: User,
    base,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    appels: list[tuple[str, str, dict | None]] = []
    messages_smtp: list[object] = []
    _installer_faux_stripe(monkeypatch, appels)
    monkeypatch.setenv("APP_PUBLIC_URL", "https://resa.hotel-panorama.fr")
    monkeypatch.setattr(email_hotel.socket, "getaddrinfo", _dns_public)
    monkeypatch.setattr(email_hotel.smtplib, "SMTP", lambda *a, **kw: _FauxSMTP(messages_smtp))
    monkeypatch.setattr(email_hotel.smtplib, "SMTP_SSL", lambda *a, **kw: _FauxSMTP(messages_smtp))

    await _connecter(user, base, "admin.remb@hotel-panorama.fr", "Admin Remb", est_admin=True)
    hotel_id, hotel_uuid = _hotel_panorama()
    with contexte_hotel(hotel_id):
        with user.client:
            cfg = creer_configuration_paiement(
                fournisseur=FournisseurPaiement.stripe,
                nom="Stripe Remb",
                mode_environnement=ModeEnvironnementPaiement.test,
                mode_paiement_code="carte",
                cle_secrete=_CLE_TEST_1,
                webhook_secret=_WH_SECRET,
                tester_connexion=False,
            )
            res_id, _ = _preparer_sejour(hotel_id, email_client="alice.remb@example.com", suffixe="remb")
            lien = creer_lien_paiement(
                res_id,
                montant_centimes=20000,
                motif="Séjour prépayé",
                type_operation=TypeOperationPaiement.encaissement,
                configuration_paiement_id=cfg.id,
            )
        _activer_compte_email_smtp(hotel_id)
        payload = json.dumps(
            {
                "id": "evt_paid_ui_remb",
                "type": "payment_intent.succeeded",
                "data": {
                    "object": {
                        "id": "pi_paid_ui_remb",
                        "latest_charge": "ch_paid_ui_remb",
                        "amount_received": 20000,
                        "currency": "eur",
                        "metadata": {"lien_uuid": lien.uuid},
                    }
                },
            }
        ).encode("utf-8")
        traiter_webhook_psp(
            FournisseurPaiement.stripe,
            hotel_uuid,
            cfg.uuid,
            payload,
            {"Stripe-Signature": _signer_stripe(payload)},
        )

    messages_smtp.clear()
    with user.client:
        logout_user()

    # 1. Réceptionniste propose deux remboursements (30 € à refuser, 40 € à valider).
    await _connecter(user, base, "rec.remb@hotel-panorama.fr", "Réception Remb", est_admin=False)
    await user.open(url_reservation(res_id))
    await user.should_see("Proposer un remboursement", retries=20)

    for montant, motif in ((30.0, "Geste commercial 1"), (40.0, "Départ anticipé")):
        user.find(marker=f"btn-rembourser-lien-{lien.id}").click()
        await user.should_see(marker="btn-confirmer-demande-remb", retries=15)
        _par_marque(user, "remb-montant").set_value(montant)
        _par_marque(user, "remb-motif").set_value(motif)
        user.find(marker="btn-confirmer-demande-remb").click()
        await user.should_not_see(marker="btn-confirmer-demande-remb", retries=15)

    with db.get_session(1) as session:
        demandes = list(
            session.exec(
                select(DemandeRemboursement)
                .where(DemandeRemboursement.lien_paiement_id == lien.id)
                .order_by(DemandeRemboursement.id.asc())
            ).all()
        )
        assert len(demandes) == 2
        dem_refus_id, dem_valide_id = demandes[0].id, demandes[1].id
        assert demandes[0].statut == StatutDemandeRemboursement.en_attente_validation
    assert dem_refus_id is not None and dem_valide_id is not None

    # Réceptionniste ne voit pas les boutons Valider / Refuser.
    await user.should_not_see(marker=f"btn-valider-remb-{dem_valide_id}")
    await user.should_not_see(marker=f"btn-refuser-remb-{dem_refus_id}")

    with user.client:
        logout_user()

    # 2. Admin refuse la 1re demande et valide la 2e.
    await user.open("/login")
    user.find("Email").type("admin.remb@hotel-panorama.fr")
    user.find("Mot de passe").type(_MDP)
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)

    await user.open(url_reservation(res_id))
    await user.should_see(marker=f"btn-refuser-remb-{dem_refus_id}", retries=20)
    user.find(marker=f"btn-refuser-remb-{dem_refus_id}").click()
    await user.should_see("Refuser la demande de remboursement ?", retries=15)
    _par_marque(user, "commentaire-refus-remb").set_value("Non justifié")
    user.find(marker="btn-confirmer-refus-remb").click()
    await user.should_see("Demande de remboursement refusée.", retries=15)

    user.find(marker=f"btn-valider-remb-{dem_valide_id}").click()
    await user.should_see("Valider et rembourser ?", retries=15)
    _par_marque(user, "commentaire-validation-remb").set_value("Approuvé")
    user.find(marker="btn-confirmer-valider-remb").click()
    await user.should_see("Remboursement validé et exécuté.", retries=15)

    # 3. Admin exécute un remboursement direct de 20 €.
    user.find(marker=f"btn-rembourser-lien-{lien.id}").click()
    await user.should_see("Rembourser le paiement", retries=15)
    _par_marque(user, "remb-montant").set_value(20.0)
    _par_marque(user, "remb-motif").set_value("Erreur facturation")
    user.find(marker="btn-confirmer-demande-remb").click()
    await user.should_see("Remboursement exécuté et règlement enregistré.", retries=15)

    with db.get_session(1) as session:
        lien_db = session.get(LienPaiement, lien.id)
        assert lien_db is not None
        assert lien_db.statut == StatutLienPaiement.partiellement_rembourse
        assert lien_db.montant_rembourse_centimes == 6000
        regs = list(
            session.exec(
                select(Reglement)
                .where(Reglement.reservation_id == res_id)
                .order_by(Reglement.id.asc())
            ).all()
        )
        assert [r.montant_centimes for r in regs] == [20000, -4000, -2000]
        regl_neg_id = regs[-1].id
    assert regl_neg_id is not None
    await user.should_see(marker=f"badge-reglement-en-ligne-{regl_neg_id}", retries=15)

    # 4. Dialogue Confirmation e-mail : brouillon .eml + envoi direct.
    user.find(marker=f"btn-confirmation-email-lien-{lien.id}").click()
    await user.should_see("Confirmation de paiement par e-mail", retries=15)
    user.find(marker="btn-telecharger-eml-confirmation").click()
    dl_conf = await user.download.next(timeout=5)
    assert dl_conf.status_code == 200
    msg_conf = message_from_bytes(dl_conf.content, policy=policy.default)
    assert msg_conf["X-Unsent"] == "1"
    assert msg_conf["To"] == "alice.remb@example.com"
    assert "Confirmation de paiement" in (msg_conf["Subject"] or "")

    user.find(marker="btn-envoyer-confirmation-email").click()
    await user.should_see("Confirmation envoyée par e-mail à alice.remb@example.com.", retries=15)
    assert len(messages_smtp) == 1
    await _attendre_fin_actualisation(user, res_id)
