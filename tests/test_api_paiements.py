from __future__ import annotations

import hashlib
import hmac
import json
import socket
import time
from datetime import date

import httpx
import pytest
from nicegui.testing import User as NiceguiUser
from sqlmodel import Session, select

from ma_receptionniste import api_cles, db, email_hotel
from ma_receptionniste.administration import creer_hotel_avec_admin
from ma_receptionniste.api_cles import (
    ScopeApi,
    creer_cle_api,
    definir_api_active,
    lister_journal_api,
)
from ma_receptionniste.auth import register_user
from ma_receptionniste.chiffrement import chiffrer_secret
from ma_receptionniste.consultations import uuid_reservation
from ma_receptionniste.models import (
    CompteEmail,
    FournisseurEmail,
    FournisseurPaiement,
    Historique,
    Hotel,
    ModeEnvironnementPaiement,
    NotificationPaiement,
    RoleNotificationPaiement,
    StatutCompteEmail,
    TypeNotificationPaiement,
    User,
)
from ma_receptionniste.paiements import configurations as cfg_mod
from ma_receptionniste.paiements import (
    creer_configuration_paiement,
    creer_lien_paiement,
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

_MDP = "ApiPaiements2026!"
_CLE_STRIPE_A = "sk_test_51APIPAIEMENTA000000000000001234"
_CLE_STRIPE_B = "sk_test_51APIPAIEMENTB000000000000005678"
_WH_SECRET = "whsec_api_paiements_1234567890abcdef"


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


def _patch_smtp(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    messages: list[object] = []

    def dns_public(host: str, port: int, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    monkeypatch.setattr(email_hotel.socket, "getaddrinfo", dns_public)
    monkeypatch.setattr(
        email_hotel.smtplib,
        "SMTP_SSL",
        lambda host, port, timeout=None, context=None: _FauxSMTP(messages),
    )
    monkeypatch.setattr(
        email_hotel.smtplib,
        "SMTP",
        lambda host, port, timeout=None: _FauxSMTP(messages),
    )
    return messages


def _connecter_smtp_hotel(hotel_id: int, adresse: str = "reception@hotel-panorama.fr") -> None:
    with db.get_session(hotel_id) as session:
        session.add(
            CompteEmail(
                hotel_id=hotel_id,
                fournisseur=FournisseurEmail.smtp,
                statut=StatutCompteEmail.actif,
                adresse_email=adresse,
                nom_expediteur="Hôtel Panorama",
                smtp_host="smtp.example.org",
                smtp_port=465,
                smtp_security="ssl",
                smtp_user=adresse,
                smtp_password_chiffre=chiffrer_secret("mot-de-passe-smtp"),
            )
        )
        session.commit()


def _signer_stripe(payload_brut: bytes, secret: str = _WH_SECRET) -> str:
    ts = int(time.time())
    sig = hmac.new(secret.encode("utf-8"), f"{ts}.".encode() + payload_brut, hashlib.sha256).hexdigest()
    return f"t={ts},v1={sig}"


def _preparer_hotel_stripe_et_resa(
    base,
    hotel_id: int,
    monkeypatch: pytest.MonkeyPatch,
    *,
    suffixe: str = "a",
    cle_secrete: str = _CLE_STRIPE_A,
    admin_existant: User | None = None,
) -> tuple[User, str, str, int, str]:
    """Configure Stripe Test et une réservation avec séjour."""
    if admin_existant is None:
        with Session(base) as session:
            admin = register_user(
                session,
                f"admin-api-p-{suffixe}@example.com",
                f"Admin API {suffixe}",
                _MDP,
                hotel_id=hotel_id,
                est_admin=True,
            )
            session.expunge(admin)
    else:
        admin = admin_existant

    monkeypatch.setenv("APP_PUBLIC_URL", "https://reception.hotel-panorama.fr")
    monkeypatch.setattr(cfg_mod, "current_user", lambda: admin)
    with contexte_hotel(hotel_id):
        cfg = creer_configuration_paiement(
            fournisseur=FournisseurPaiement.stripe,
            nom=f"Stripe API {suffixe}",
            mode_environnement=ModeEnvironnementPaiement.test,
            mode_paiement_code="carte",
            cle_secrete=cle_secrete,
            webhook_secret=_WH_SECRET,
            tester_connexion=False,
        )
        type_id = creer_type_chambre(f"Suite API {suffixe}")
        chambre_id = creer_chambre(f"40{suffixe}", 1, type_chambre_id=type_id)
        client_id = creer_client(f"Client API {suffixe}", email="client@example.com")
        res_id = creer_reservation(client_id)
        ajouter_sejour(res_id, chambre_id, date(2026, 12, 24), date(2026, 12, 26), prix_nuit_centimes=11000)
        res_uuid = uuid_reservation(res_id)
        assert res_uuid is not None

    with db.get_session_globale() as session_g:
        hotel = session_g.get(Hotel, hotel_id)
        assert hotel is not None
        hotel_uuid = hotel.uuid
    return admin, hotel_uuid, cfg.uuid, res_id, res_uuid


def _creer_cle(
    admin: User,
    hotel_id: int,
    monkeypatch: pytest.MonkeyPatch,
    nom: str,
    scopes: list[str],
    *,
    activer_api: bool = True,
) -> tuple[int, dict[str, str]]:
    monkeypatch.setattr(api_cles, "current_user", lambda: admin)
    with contexte_hotel(hotel_id):
        if activer_api:
            definir_api_active(True, mot_de_passe_admin=_MDP)
        creation = creer_cle_api(nom, scopes, mot_de_passe_admin=_MDP)
    return creation.cle.id, {"Authorization": f"Bearer {creation.secret}"}


async def test_api_paiements_scopes_configurations_publiques_et_isolation(
    user: NiceguiUser,
    base,
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin_a, _, _, _, res_a_uuid = _preparer_hotel_stripe_et_resa(
        base, hotel_defaut_id, monkeypatch, suffixe="a", cle_secrete=_CLE_STRIPE_A
    )
    hotel_b = creer_hotel_avec_admin(
        nom="Hôtel Paiements Isolation B",
        slug="hotel-paiements-iso-b",
        admin_email="admin.paiements.iso.b@example.com",
        admin_nom="Admin Iso B",
        admin_mot_de_passe=_MDP,
        verifier_droits=False,
    )
    hotel_b_id = hotel_b.hotel.id
    assert hotel_b_id is not None
    _, _, _, res_b_id, res_b_uuid = _preparer_hotel_stripe_et_resa(
        base,
        hotel_b_id,
        monkeypatch,
        suffixe="b",
        cle_secrete=_CLE_STRIPE_B,
        admin_existant=hotel_b.admin,
    )
    with contexte_hotel(hotel_b_id):
        lien_b = creer_lien_paiement(res_b_id, montant_centimes=8000, motif="Acompte B")

    # Clé sans scope paiement -> 403 scope_insuffisant.
    _, hdr_hotel = _creer_cle(admin_a, hotel_defaut_id, monkeypatch, "Clé Hotel", [ScopeApi.hotel_read.value])
    r_refus_read = await user.http_client.get("/api/v1/paiements/configurations", headers=hdr_hotel)
    assert r_refus_read.status_code == 403
    assert r_refus_read.json()["code"] == "scope_insuffisant"
    r_refus_write = await user.http_client.post(
        f"/api/v1/reservations/{res_a_uuid}/paiements/liens",
        headers=hdr_hotel,
        json={"montant_centimes": 5000, "motif": "Refusé"},
    )
    assert r_refus_write.status_code == 403
    assert r_refus_write.json()["code"] == "scope_insuffisant"

    # Clé en lecture seule -> configurations sans secret, écriture refusée.
    _, hdr_read = _creer_cle(
        admin_a,
        hotel_defaut_id,
        monkeypatch,
        "Clé Read",
        [ScopeApi.paiements_read.value],
        activer_api=False,
    )
    r_cfgs = await user.http_client.get("/api/v1/paiements/configurations", headers=hdr_read)
    assert r_cfgs.status_code == 200
    items = r_cfgs.json()
    assert len(items) == 1
    cfg_pub = items[0]
    assert set(cfg_pub.keys()) == {
        "id",
        "uuid",
        "fournisseur",
        "nom",
        "mode_environnement",
        "par_defaut",
        "mode_paiement_code",
    }
    assert "cle_secrete" not in cfg_pub
    assert "cle_secrete_apercu" not in cfg_pub
    assert "webhook_secret" not in cfg_pub
    assert _CLE_STRIPE_A not in r_cfgs.text
    assert _WH_SECRET not in r_cfgs.text

    r_write_refuse = await user.http_client.post(
        f"/api/v1/reservations/{res_a_uuid}/paiements/liens",
        headers=hdr_read,
        json={"montant_centimes": 5000, "motif": "Lecture seule"},
    )
    assert r_write_refuse.status_code == 403
    assert r_write_refuse.json()["code"] == "scope_insuffisant"

    # Isolation multi-tenant stricte -> 404 sur les ressources de l'hôtel B.
    _, hdr_rw = _creer_cle(
        admin_a,
        hotel_defaut_id,
        monkeypatch,
        "Clé RW A",
        [ScopeApi.paiements_read.value, ScopeApi.paiements_write.value],
        activer_api=False,
    )
    assert (
        await user.http_client.get(f"/api/v1/reservations/{res_b_uuid}/paiements/liens", headers=hdr_rw)
    ).status_code == 404
    assert (await user.http_client.get(f"/api/v1/paiements/liens/{lien_b.uuid}", headers=hdr_rw)).status_code == 404
    assert (
        await user.http_client.post(f"/api/v1/paiements/liens/{lien_b.uuid}/annuler", headers=hdr_rw)
    ).status_code == 404
    assert (
        await user.http_client.get(f"/api/v1/paiements/liens/{lien_b.uuid}/qrcode", headers=hdr_rw)
    ).status_code == 404
    assert (
        await user.http_client.post(
            f"/api/v1/paiements/liens/{lien_b.uuid}/remboursements",
            headers=hdr_rw,
            json={"montant_centimes": 1000, "motif": "Cross-tenant"},
        )
    ).status_code == 404

    # extra="forbid" -> 422 validation_invalide.
    r_extra = await user.http_client.post(
        f"/api/v1/reservations/{res_a_uuid}/paiements/liens",
        headers=hdr_rw,
        json={"montant_centimes": 5000, "motif": "OK", "champ_inconnu": True},
    )
    assert r_extra.status_code == 422
    assert r_extra.json()["code"] == "validation_invalide"


async def test_api_paiements_cycle_lien_email_qrcode_annulation_et_audit(
    user: NiceguiUser,
    base,
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin, _, _, res_id, res_uuid = _preparer_hotel_stripe_et_resa(
        base, hotel_defaut_id, monkeypatch, suffixe="cyc"
    )
    cle_id, hdr = _creer_cle(
        admin,
        hotel_defaut_id,
        monkeypatch,
        "API Paiements",
        [ScopeApi.paiements_read.value, ScopeApi.paiements_write.value],
    )

    # Création lien + lecture liste + détail UUID.
    r_create = await user.http_client.post(
        f"/api/v1/reservations/{res_uuid}/paiements/liens",
        headers=hdr,
        json={
            "montant_centimes": 12000,
            "motif": "Acompte séjour API",
            "description_client": "2 nuits",
        },
    )
    assert r_create.status_code == 201
    lien = r_create.json()
    lien_uuid = lien["uuid"]
    assert lien["statut"] == "en_attente"
    assert lien["montant_demande_centimes"] == 12000

    r_list = await user.http_client.get(f"/api/v1/reservations/{res_uuid}/paiements/liens", headers=hdr)
    assert r_list.status_code == 200
    assert [item["uuid"] for item in r_list.json()] == [lien_uuid]

    r_get = await user.http_client.get(f"/api/v1/paiements/liens/{lien_uuid}", headers=hdr)
    assert r_get.status_code == 200
    assert r_get.json()["uuid"] == lien_uuid

    # QR Code SVG valide + validation borne scale.
    r_qr = await user.http_client.get(f"/api/v1/paiements/liens/{lien_uuid}/qrcode?scale=6", headers=hdr)
    assert r_qr.status_code == 200
    assert r_qr.headers["content-type"].startswith("image/svg+xml")
    assert "inline" in r_qr.headers.get("content-disposition", "")
    assert "<svg" in r_qr.text
    assert (
        await user.http_client.get(f"/api/v1/paiements/liens/{lien_uuid}/qrcode?scale=99", headers=hdr)
    ).status_code == 422

    # Envoi e-mail sans compte SMTP -> 503 messagerie_indisponible.
    r_no_smtp = await user.http_client.post(
        f"/api/v1/paiements/liens/{lien_uuid}/envoyer-email",
        headers=hdr,
    )
    assert r_no_smtp.status_code == 503
    assert r_no_smtp.json()["code"] == "messagerie_indisponible"

    # Envoi e-mail puis relance via SMTP factice.
    messages = _patch_smtp(monkeypatch)
    _connecter_smtp_hotel(hotel_defaut_id)

    r_mail1 = await user.http_client.post(
        f"/api/v1/paiements/liens/{lien_uuid}/envoyer-email",
        headers=hdr,
        json={},
    )
    assert r_mail1.status_code == 200
    d1 = r_mail1.json()
    assert d1["lien_uuid"] == lien_uuid
    assert d1["destinataire"] == "client@example.com"
    assert d1["nb_envois"] == 1
    assert d1["redirige_staging"] is False
    assert d1["destinataires_effectifs"] == ["client@example.com"]

    r_mail2 = await user.http_client.post(
        f"/api/v1/paiements/liens/{lien_uuid}/envoyer-email",
        headers=hdr,
        json={"type_modele": "relance_paiement"},
    )
    assert r_mail2.status_code == 200
    assert r_mail2.json()["type_modele"] == "relance_paiement"
    assert r_mail2.json()["nb_envois"] == 2
    assert len(messages) == 2

    # Annulation -> doublon refusé en 409 -> envoi sur lien annulé refusé en 409.
    r_cancel = await user.http_client.post(f"/api/v1/paiements/liens/{lien_uuid}/annuler", headers=hdr)
    assert r_cancel.status_code == 200
    assert r_cancel.json()["statut"] == "annule"

    r_cancel2 = await user.http_client.post(f"/api/v1/paiements/liens/{lien_uuid}/annuler", headers=hdr)
    assert r_cancel2.status_code == 409
    assert r_cancel2.json()["code"] == "paiement_invalide"

    r_mail_annule = await user.http_client.post(
        f"/api/v1/paiements/liens/{lien_uuid}/envoyer-email",
        headers=hdr,
    )
    assert r_mail_annule.status_code == 409
    assert r_mail_annule.json()["code"] == "paiement_invalide"

    # Traçabilité Historique.auteur_api + journal_api.
    with db.get_session(hotel_defaut_id) as session:
        histo = session.exec(select(Historique).where(Historique.reservation_id == res_id)).all()
        entrees_api = [h for h in histo if h.cle_api_id == cle_id]
        assert len(entrees_api) >= 3
        assert all(h.auteur_api == "API Paiements" for h in entrees_api)

    with contexte_hotel(hotel_defaut_id):
        journal = lister_journal_api(cle_api_id=cle_id)
        assert journal.total >= 9


async def test_api_paiements_preautorisation_capture_liberation_et_verrou_reglement(
    user: NiceguiUser,
    base,
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin, hotel_uuid, config_uuid, _, res_uuid = _preparer_hotel_stripe_et_resa(
        base, hotel_defaut_id, monkeypatch, suffixe="pre"
    )
    _, hdr = _creer_cle(
        admin,
        hotel_defaut_id,
        monkeypatch,
        "API Cautions",
        [
            ScopeApi.paiements_read.value,
            ScopeApi.paiements_write.value,
            ScopeApi.reglements_write.value,
        ],
    )

    # Création de 2 cautions.
    r_cap_create = await user.http_client.post(
        f"/api/v1/reservations/{res_uuid}/paiements/liens",
        headers=hdr,
        json={"montant_centimes": 20000, "motif": "Caution capture", "type_operation": "preautorisation"},
    )
    r_lib_create = await user.http_client.post(
        f"/api/v1/reservations/{res_uuid}/paiements/liens",
        headers=hdr,
        json={"montant_centimes": 15000, "motif": "Caution libération", "type_operation": "preautorisation"},
    )
    assert r_cap_create.status_code == 201
    assert r_lib_create.status_code == 201
    lien_cap_uuid = r_cap_create.json()["uuid"]
    lien_lib_uuid = r_lib_create.json()["uuid"]

    # Autorisation via webhooks Stripe.
    for l_uuid, pi_id, montant in (
        (lien_cap_uuid, "pi_api_cap_1", 20000),
        (lien_lib_uuid, "pi_api_lib_1", 15000),
    ):
        payload = json.dumps(
            {
                "id": f"evt_auth_{pi_id}",
                "type": "payment_intent.amount_capturable_updated",
                "data": {
                    "object": {
                        "id": pi_id,
                        "amount_capturable": montant,
                        "currency": "eur",
                        "metadata": {"lien_uuid": l_uuid},
                    }
                },
            }
        ).encode("utf-8")
        traiter_webhook_psp("stripe", hotel_uuid, config_uuid, payload, {"Stripe-Signature": _signer_stripe(payload)})

    def faux_stripe(methode, url, data=None, headers=None, **kwargs):
        if url.endswith("/pi_api_cap_1/capture"):
            return httpx.Response(
                200,
                json={
                    "id": "pi_api_cap_1",
                    "latest_charge": "ch_api_cap_1",
                    "amount_received": int(data["amount_to_capture"]),
                    "status": "succeeded",
                },
            )
        if url.endswith("/pi_api_lib_1/cancel"):
            return httpx.Response(200, json={"id": "pi_api_lib_1", "status": "canceled"})
        return httpx.Response(404, json={})

    monkeypatch.setattr(stripe_psp.httpx, "request", faux_stripe)

    # Capture partielle -> règlement créé et verrouillé.
    r_cap = await user.http_client.post(
        f"/api/v1/paiements/liens/{lien_cap_uuid}/capturer",
        headers=hdr,
        json={"montant_centimes": 7500},
    )
    assert r_cap.status_code == 200
    cap_json = r_cap.json()
    assert cap_json["statut"] == "paye"
    assert cap_json["montant_encaisse_centimes"] == 7500
    reglement_id = cap_json["reglement_id"]
    assert reglement_id is not None

    r_patch_reg = await user.http_client.patch(
        f"/api/v1/reservations/{res_uuid}/reglements/{reglement_id}",
        headers=hdr,
        json={"mode": "especes", "montant_centimes": 1000, "jour": "2026-12-24"},
    )
    assert r_patch_reg.status_code in {400, 409}
    assert r_patch_reg.json()["code"] == "reglement_invalide"

    r_del_reg = await user.http_client.delete(
        f"/api/v1/reservations/{res_uuid}/reglements/{reglement_id}",
        headers=hdr,
    )
    assert r_del_reg.status_code in {400, 409}
    assert r_del_reg.json()["code"] == "reglement_invalide"

    # Libération sans règlement + refus de capture ultérieure.
    r_lib = await user.http_client.post(f"/api/v1/paiements/liens/{lien_lib_uuid}/liberer", headers=hdr)
    assert r_lib.status_code == 200
    assert r_lib.json()["statut"] == "libere"
    assert r_lib.json()["reglement_id"] is None

    r_recap = await user.http_client.post(f"/api/v1/paiements/liens/{lien_lib_uuid}/capturer", headers=hdr)
    assert r_recap.status_code == 409
    assert r_recap.json()["code"] == "paiement_invalide"


async def test_api_paiements_remboursement_maker_checker_et_confirmation_email(
    user: NiceguiUser,
    base,
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin, hotel_uuid, config_uuid, res_id, res_uuid = _preparer_hotel_stripe_et_resa(
        base, hotel_defaut_id, monkeypatch, suffixe="rem"
    )
    cle_id, hdr = _creer_cle(
        admin,
        hotel_defaut_id,
        monkeypatch,
        "API Remboursements",
        [ScopeApi.paiements_read.value, ScopeApi.paiements_write.value],
    )
    messages = _patch_smtp(monkeypatch)
    _connecter_smtp_hotel(hotel_defaut_id)

    r_create = await user.http_client.post(
        f"/api/v1/reservations/{res_uuid}/paiements/liens",
        headers=hdr,
        json={"montant_centimes": 15000, "motif": "Séjour Noël"},
    )
    assert r_create.status_code == 201
    lien_id = r_create.json()["id"]
    lien_uuid = r_create.json()["uuid"]

    # Premier envoi du lien -> nb_envois = 1.
    r_envoi = await user.http_client.post(f"/api/v1/paiements/liens/{lien_uuid}/envoyer-email", headers=hdr)
    assert r_envoi.status_code == 200
    assert r_envoi.json()["nb_envois"] == 1

    # Paiement confirmé par webhook Stripe.
    payload = json.dumps(
        {
            "id": "evt_api_remb_paid_1",
            "type": "payment_intent.succeeded",
            "data": {
                "object": {
                    "id": "pi_api_remb_1",
                    "latest_charge": "ch_api_remb_1",
                    "amount_received": 15000,
                    "currency": "eur",
                    "metadata": {"lien_uuid": lien_uuid},
                }
            },
        }
    ).encode("utf-8")
    traiter_webhook_psp("stripe", hotel_uuid, config_uuid, payload, {"Stripe-Signature": _signer_stripe(payload)})

    # Montant supérieur au solde -> 409 paiement_invalide.
    r_trop = await user.http_client.post(
        f"/api/v1/paiements/liens/{lien_uuid}/remboursements",
        headers=hdr,
        json={"montant_centimes": 20000, "motif": "Trop élevé"},
    )
    assert r_trop.status_code == 409
    assert r_trop.json()["code"] == "paiement_invalide"

    # Proposition valide -> toujours en_attente_validation (maker-checker strict).
    r_prop = await user.http_client.post(
        f"/api/v1/paiements/liens/{lien_uuid}/remboursements",
        headers=hdr,
        json={"montant_centimes": 5000, "motif": "Geste commercial"},
    )
    assert r_prop.status_code == 201
    demande = r_prop.json()
    assert demande["statut"] == "en_attente_validation"
    assert demande["montant_centimes"] == 5000
    assert demande["propose_par_user_id"] is None
    assert demande["valide_par_user_id"] is None
    assert demande["psp_refund_id"] is None

    # Notification admin + Historique API.
    with db.get_session(hotel_defaut_id) as session:
        notifs = session.exec(
            select(NotificationPaiement).where(
                NotificationPaiement.lien_paiement_id == lien_id,
                NotificationPaiement.type_notification == TypeNotificationPaiement.remboursement_a_valider,
                NotificationPaiement.destinataire_role == RoleNotificationPaiement.admin,
            )
        ).all()
        assert len(notifs) == 1
        histo = session.exec(
            select(Historique).where(Historique.reservation_id == res_id, Historique.cle_api_id == cle_id)
        ).all()
        assert any("remboursement" in h.description.casefold() for h in histo)

    # Détail du lien expose la demande et déduit le montant réservé du solde remboursable.
    r_detail = await user.http_client.get(f"/api/v1/paiements/liens/{lien_uuid}", headers=hdr)
    assert r_detail.status_code == 200
    detail = r_detail.json()
    assert detail["montant_remboursable_centimes"] == 10000
    assert len(detail["demandes_remboursement"]) == 1
    assert detail["demandes_remboursement"][0]["statut"] == "en_attente_validation"

    # E-mail de confirmation de paiement sans incrémenter nb_envois.
    r_conf = await user.http_client.post(
        f"/api/v1/paiements/liens/{lien_uuid}/envoyer-email",
        headers=hdr,
        json={"type_modele": "confirmation_paiement"},
    )
    assert r_conf.status_code == 200
    conf = r_conf.json()
    assert conf["type_modele"] == "confirmation_paiement"
    assert conf["nb_envois"] == 1
    assert len(messages) >= 2
