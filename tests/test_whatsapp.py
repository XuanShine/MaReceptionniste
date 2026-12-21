from __future__ import annotations

import hashlib
import hmac
import json
from datetime import UTC, datetime, timedelta
from urllib.parse import urlparse
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from ma_receptionniste import cache_redis, db, facturation_pdf
from ma_receptionniste.auth import register_user
from ma_receptionniste.db import get_session, get_session_globale
from ma_receptionniste.facturation import destinataire_de_sejour, emettre_facture, preparer_apercu
from ma_receptionniste.facturation_pdf import archiver_devis, generer_pdf
from ma_receptionniste.models import (
    ConfigurationPaiement,
    ConversationWhatsApp,
    DirectionMessageWhatsApp,
    FournisseurPaiement,
    FournisseurWhatsApp,
    Hotel,
    IdentiteFacturation,
    LienPaiement,
    MessageWhatsApp,
    ModeEnvironnementPaiement,
    RegimeTVA,
    StatutConfigurationWhatsApp,
    StatutLienPaiement,
    StatutLivraisonWhatsApp,
    TypeOperationPaiement,
)
from ma_receptionniste.saisie import (
    ajouter_sejour,
    creer_chambre,
    creer_client,
    creer_reservation,
    creer_type_chambre,
)
from ma_receptionniste.tenant import contexte_hotel
from ma_receptionniste.whatsapp import (
    ClientDualhookWhatsApp,
    ConfigurationWhatsAppInvalide,
    EnvoiWhatsAppBloqueHorsProd,
    ErreurWhatsApp,
    Fenetre24hExpiree,
    SignatureWebhookWhatsAppInvalide,
    definir_statut_configuration_whatsapp,
    enregistrer_configuration_whatsapp,
    envoyer_document_reservation_whatsapp,
    envoyer_lien_paiement_whatsapp,
    envoyer_message_template,
    envoyer_message_texte,
    fenetre_24h_ouverte,
    formater_numero_affiche,
    lire_media_message,
    lire_messages_conversation,
    lister_conversations,
    normaliser_wa_id,
    regenerer_token_webhook_whatsapp,
    telecharger_et_stocker_media_message,
    traiter_webhook_whatsapp,
)
from ma_receptionniste.whatsapp import configurations as wa_cfg
from ma_receptionniste.whatsapp.routes_publiques import (
    challenge_webhook_whatsapp,
    recevoir_webhook_whatsapp,
)
from ma_receptionniste.whatsapp.webhook_parser import parser_webhook_whatsapp, verifier_signature_meta

_MDP = "WhatsAppTest2026!"
_PHONE_ID = "106540352242922"
_WABA_ID = "102290129340398"
_CLE_DH = "dh_live_secret_test_key_123456"


def _connecter_admin(base, email: str = "admin-wa@hotel-panorama.fr") -> int:
    with Session(base) as session:
        user = register_user(session, email, "Admin WA", _MDP, est_admin=True)
        session.commit()
        user_id = user.id
    assert user_id is not None
    return user_id


def _preparer_facturation(hotel_id: int) -> None:
    with get_session(hotel_id) as session:
        identite = session.exec(select(IdentiteFacturation)).one()
        identite.nom_commercial = "Hôtel Panorama"
        identite.denomination = "Hôtel Panorama SAS"
        identite.adresse_siege = "10 rue de la Gare, 06130 Grasse"
        identite.siren = "123456789"
        identite.siret = "12345678900015"
        identite.regime_tva = RegimeTVA.assujetti
        identite.taux_hebergement_pour_mille = 100
        session.commit()


def _configurer_wa(
    monkeypatch: pytest.MonkeyPatch,
    base,
    hotel_id: int,
    *,
    fournisseur: FournisseurWhatsApp = FournisseurWhatsApp.dualhook,
    app_secret: str | None = None,
    activer: bool = True,
):
    from nicegui import app as ng_app

    user_id = _connecter_admin(base)
    monkeypatch.setattr(
        wa_cfg,
        "current_user",
        lambda: Session(base).get(__import__("ma_receptionniste.models", fromlist=["User"]).User, user_id),
    )
    del ng_app
    with contexte_hotel(hotel_id):
        resume = enregistrer_configuration_whatsapp(
            fournisseur=fournisseur,
            phone_number_id=_PHONE_ID,
            waba_id=_WABA_ID,
            cle_api=_CLE_DH,
            verify_token="verify-tok-test-123",
            app_secret=app_secret,
            coexistence_active=True,
        )
        if activer:
            resume = definir_statut_configuration_whatsapp(True)
    token_url = resume.url_webhook.rsplit("/", 1)[-1]
    return user_id, resume, token_url


def test_normalisation_telephones_et_fenetre_24h() -> None:
    assert normaliser_wa_id("06 12 34 56 78") == "33612345678"
    assert normaliser_wa_id("+33 (0)6.12.34.56.78") == "33612345678"
    assert normaliser_wa_id("0033612345678") == "33612345678"
    assert normaliser_wa_id("+44 7700 900077") == "447700900077"
    assert normaliser_wa_id("123") is None
    assert formater_numero_affiche("33612345678") == "+33 6 12 34 56 78"

    maintenant = datetime.now(UTC)
    assert fenetre_24h_ouverte(maintenant - timedelta(hours=23, minutes=59), maintenant=maintenant) is True
    assert fenetre_24h_ouverte(maintenant - timedelta(hours=24, minutes=1), maintenant=maintenant) is False
    assert fenetre_24h_ouverte(None, maintenant=maintenant) is False


def test_client_dualhook_v25_et_erreurs_structurees() -> None:
    requetes: list[httpx.Request] = []
    appels_tpl = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        requetes.append(request)
        assert "appsecret_proof" not in str(request.url)
        assert request.headers["authorization"] == f"Bearer {_CLE_DH}"
        if request.url.path == f"/v25.0/{_PHONE_ID}" and request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "id": _PHONE_ID,
                    "display_phone_number": "+33 4 93 00 00 00",
                    "verified_name": "Hôtel Panorama",
                    "quality_rating": "GREEN",
                    "status": "CONNECTED",
                    "is_on_biz_app": True,
                },
            )
        if request.url.path == f"/v25.0/{_PHONE_ID}/messages":
            body = json.loads(request.content.decode("utf-8"))
            assert body["messaging_product"] == "whatsapp"
            return httpx.Response(200, json={"messages": [{"id": "wamid.out.1"}]})
        if request.url.path == f"/v25.0/{_PHONE_ID}/media":
            return httpx.Response(200, json={"id": "media-up-1"})
        if request.url.path == "/v25.0/media-in-1":
            return httpx.Response(
                200,
                json={
                    "id": "media-in-1",
                    "url": "https://api.dualhook.com/v25.0/media-in-1/content",
                    "mime_type": "image/jpeg",
                    "file_size": 4,
                    "sha256": "abc",
                },
            )
        if request.url.path == "/v25.0/media-in-1/content":
            return httpx.Response(200, content=b"\xff\xd8\xff\xe0", headers={"content-type": "image/jpeg"})
        if request.url.path == f"/v25.0/{_WABA_ID}/message_templates":
            appels_tpl["n"] += 1
            if appels_tpl["n"] == 1:
                return httpx.Response(
                    200,
                    json={
                        "data": [
                            {
                                "id": "t1",
                                "name": "bienvenue",
                                "language": "fr",
                                "status": "APPROVED",
                                "components": [{"type": "BODY", "text": "Bonjour {{1}}, chambre {{2}} prête."}],
                            }
                        ],
                        "paging": {
                            "cursors": {"after": "CUR_1"},
                            "next": "https://evil-or-raw-graph.example/next",
                        },
                    },
                )
            assert request.url.params.get("after") == "CUR_1"
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "t2",
                            "name": "rappel",
                            "language": "fr",
                            "status": "APPROVED",
                            "components": [{"type": "BODY", "text": "À bientôt !"}],
                        }
                    ],
                    "paging": {"cursors": {}},
                },
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    client = ClientDualhookWhatsApp(phone_number_id=_PHONE_ID, cle_api=_CLE_DH, transport=transport)

    info = client.lire_sante_numero()
    assert info.verified_name == "Hôtel Panorama"
    assert info.is_on_biz_app is True

    assert client.envoyer_texte("33612345678", "Bonjour") == "wamid.out.1"
    assert client.envoyer_texte("FR.123456", "Bonjour BSUID", est_bsuid=True) == "wamid.out.1"
    media_id = client.uploader_media(b"%PDF-1.4", "application/pdf", "facture.pdf")
    assert media_id == "media-up-1"
    assert client.envoyer_media("33612345678", "document", media_id, nom_fichier="facture.pdf") == "wamid.out.1"

    media = client.telecharger_media("media-in-1")
    assert media.contenu == b"\xff\xd8\xff\xe0"
    assert media.mime_type == "image/jpeg"

    templates = client.lister_templates_approuves(_WABA_ID)
    assert [t.nom for t in templates] == ["bienvenue", "rappel"]
    assert templates[0].nb_variables_corps == 2
    assert all(urlparse(str(r.url)).hostname == "api.dualhook.com" for r in requetes)

    # Erreur Dualhook structurée connection_not_routable
    err_transport = httpx.MockTransport(
        lambda req: httpx.Response(
            403,
            headers={"X-Dualhook-Request-Id": "req-xyz-123"},
            json={
                "error": {
                    "code": "connection_not_routable",
                    "reason": "billing_unpaid",
                    "message": "The subscription does not currently permit API routing.",
                }
            },
        )
    )
    err_client = ClientDualhookWhatsApp(phone_number_id=_PHONE_ID, cle_api=_CLE_DH, transport=err_transport)
    with pytest.raises(ErreurWhatsApp) as exc:
        err_client.envoyer_texte("33612345678", "Test")
    assert exc.value.code == "connection_not_routable"
    assert exc.value.raison == "billing_unpaid"
    assert exc.value.request_id == "req-xyz-123"
    assert "paiement" in str(exc.value).lower()


def test_parseur_webhook_coexistence_echo_edit_revoke_et_gestion() -> None:
    payload = {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": _WABA_ID,
                "changes": [
                    {
                        "field": "smb_message_echoes",
                        "value": {
                            "messaging_product": "whatsapp",
                            "metadata": {"phone_number_id": _PHONE_ID},
                            "contacts": [{"wa_id": "33612345678", "user_id": "FR.999"}],
                            "message_echoes": [
                                {
                                    "id": "wamid.echo.1",
                                    "to": "33612345678",
                                    "timestamp": "1739321024",
                                    "type": "text",
                                    "text": {"body": "Réponse téléphone"},
                                },
                                {
                                    "type": "edit",
                                    "timestamp": "1739321030",
                                    "edit": {
                                        "original_message_id": "wamid.echo.1",
                                        "message": {"type": "text", "text": {"body": "Réponse corrigée"}},
                                    },
                                },
                                {
                                    "type": "revoke",
                                    "timestamp": "1739321040",
                                    "revoke": {"original_message_id": "wamid.echo.2"},
                                },
                            ],
                        },
                    },
                    {
                        "field": "message_template_status_update",
                        "value": {"event": "APPROVED", "message_template_name": "bienvenue"},
                    },
                    {
                        "field": "champ_inconnu_futur",
                        "value": {"foo": "bar"},
                    },
                ],
            }
        ],
    }
    res = parser_webhook_whatsapp(payload, expected_waba_id=_WABA_ID, expected_phone_number_id=_PHONE_ID)
    assert len(res.messages) == 1
    assert res.messages[0].direction == "sortant_telephone"
    assert res.messages[0].wa_id == "33612345678"
    assert len(res.editions) == 1
    assert res.editions[0].nouveau_texte == "Réponse corrigée"
    assert len(res.suppressions) == 1
    assert res.suppressions[0].original_wamid == "wamid.echo.2"
    assert len(res.evenements_gestion) == 1
    assert res.evenements_gestion[0].field == "message_template_status_update"
    assert "champ_inconnu_futur" in res.champs_ignores

    # Rejet mismatch WABA / phone_number_id
    with pytest.raises(SignatureWebhookWhatsAppInvalide):
        parser_webhook_whatsapp(payload, expected_waba_id="999999", expected_phone_number_id=_PHONE_ID)

    # HMAC Meta Cloud direct
    corps = b'{"hello":"world"}'
    sig = "sha256=" + hmac.new(b"mon-secret", corps, hashlib.sha256).hexdigest()
    assert verifier_signature_meta(corps, sig, "mon-secret") is True
    assert verifier_signature_meta(corps, sig, "autre-secret") is False


def test_webhook_idempotence_statuts_monotones_media_et_rls(
    monkeypatch: pytest.MonkeyPatch,
    base,
    hotel_defaut_id: int,
) -> None:
    _, _, token_url = _configurer_wa(monkeypatch, base, hotel_defaut_id)

    # Crée un client et une réservation pour tester le rapprochement auto
    with contexte_hotel(hotel_defaut_id):
        type_id = creer_type_chambre("Double")
        ch_id = creer_chambre("101", 1, type_chambre_id=type_id)
        cid = creer_client("Camille Laurent", telephone="06 12 34 56 78")
        rid = creer_reservation(cid)
        ajouter_sejour(rid, ch_id, datetime.now(UTC).date(), datetime.now(UTC).date() + timedelta(days=2))

    # Mini app FastAPI pour tester challenge GET, 403, 404 et 413
    mini_app = FastAPI()
    mini_app.add_api_route("/webhooks/wa/{token}", challenge_webhook_whatsapp, methods=["GET"])
    mini_app.add_api_route("/webhooks/wa/{token}", recevoir_webhook_whatsapp, methods=["POST"])
    tc = TestClient(mini_app)

    r_ok = tc.get(
        f"/webhooks/wa/{token_url}",
        params={"hub.mode": "subscribe", "hub.verify_token": "verify-tok-test-123", "hub.challenge": "987654"},
    )
    assert r_ok.status_code == 200
    assert r_ok.text == "987654"

    r_bad = tc.get(
        f"/webhooks/wa/{token_url}",
        params={"hub.mode": "subscribe", "hub.verify_token": "mauvais", "hub.challenge": "987654"},
    )
    assert r_bad.status_code == 403
    assert tc.get("/webhooks/wa/token-inconnu-assez-long-123456").status_code == 404

    payload_in = {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": _WABA_ID,
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "messaging_product": "whatsapp",
                            "metadata": {"phone_number_id": _PHONE_ID},
                            "contacts": [{"wa_id": "33612345678", "profile": {"name": "Camille"}}],
                            "messages": [
                                {
                                    "id": "wamid.in.1",
                                    "from": "33612345678",
                                    "timestamp": str(int(datetime.now(UTC).timestamp())),
                                    "type": "image",
                                    "image": {"id": "media-in-99", "mime_type": "image/jpeg", "caption": "Ma carte"},
                                }
                            ],
                        },
                    }
                ],
            }
        ],
    }
    raw = json.dumps(payload_in).encode("utf-8")
    _, jobs = traiter_webhook_whatsapp(token_url, raw, {})
    assert len(jobs) == 1

    # Rejeu identique : idempotent, pas de doublon ni incrément non lu
    _, jobs_dup = traiter_webhook_whatsapp(token_url, raw, {})
    assert jobs_dup == []

    with contexte_hotel(hotel_defaut_id):
        convs = lister_conversations()
        assert len(convs) == 1
        assert convs[0].client_id == cid
        assert convs[0].reservation_id == rid
        assert convs[0].nb_non_lus == 1
        msgs = lire_messages_conversation(convs[0].id)
        assert len(msgs) == 1
        assert msgs[0].corps_texte == "Ma carte"

    # Téléchargement média mocké vers StockageLocal
    media_transport = httpx.MockTransport(
        lambda req: (
            httpx.Response(
                200,
                json={
                    "id": "media-in-99",
                    "url": "https://api.dualhook.com/v25.0/media-in-99/content",
                    "mime_type": "image/jpeg",
                    "file_size": 4,
                },
            )
            if req.url.path == "/v25.0/media-in-99"
            else httpx.Response(200, content=b"\xff\xd8\xff\xe0", headers={"content-type": "image/jpeg"})
        )
    )
    h_id, m_id, med_id = jobs[0]
    assert telecharger_et_stocker_media_message(h_id, m_id, med_id, transport=media_transport) is True
    with contexte_hotel(hotel_defaut_id):
        contenu, mime, _ = lire_media_message(m_id)
        assert contenu == b"\xff\xd8\xff\xe0"
        assert mime == "image/jpeg"

    # History ne doit pas incrémenter nb_non_lus
    payload_hist = {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": _WABA_ID,
                "changes": [
                    {
                        "field": "history",
                        "value": {
                            "metadata": {"phone_number_id": _PHONE_ID},
                            "history": [
                                {
                                    "threads": [
                                        {
                                            "messages": [
                                                {
                                                    "id": "wamid.hist.1",
                                                    "from": "33612345678",
                                                    "timestamp": str(
                                                        int((datetime.now(UTC) - timedelta(days=5)).timestamp())
                                                    ),
                                                    "type": "text",
                                                    "text": {"body": "Ancien message"},
                                                }
                                            ]
                                        }
                                    ]
                                }
                            ],
                        },
                    }
                ],
            }
        ],
    }
    traiter_webhook_whatsapp(token_url, json.dumps(payload_hist).encode("utf-8"), {})
    with contexte_hotel(hotel_defaut_id):
        assert lister_conversations()[0].nb_non_lus == 1

    # Transitions de statut monotones (lu -> distribue ignoré)
    statut_lu = {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": _WABA_ID,
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "metadata": {"phone_number_id": _PHONE_ID},
                            "statuses": [{"id": "wamid.in.1", "status": "read", "timestamp": "1739321000"}],
                        },
                    }
                ],
            }
        ],
    }
    statut_deliv = {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": _WABA_ID,
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "metadata": {"phone_number_id": _PHONE_ID},
                            "statuses": [{"id": "wamid.in.1", "status": "delivered", "timestamp": "1739321001"}],
                        },
                    }
                ],
            }
        ],
    }
    traiter_webhook_whatsapp(token_url, json.dumps(statut_lu).encode("utf-8"), {})
    traiter_webhook_whatsapp(token_url, json.dumps(statut_deliv).encode("utf-8"), {})
    with contexte_hotel(hotel_defaut_id):
        with get_session(hotel_defaut_id) as session:
            msg_db = session.exec(select(MessageWhatsApp).where(MessageWhatsApp.wamid == "wamid.in.1")).one()
            assert msg_db.statut_livraison == StatutLivraisonWhatsApp.lu

    # Payload > 5 Mo rejeté en 413
    r_413 = tc.post(f"/webhooks/wa/{token_url}", content=b"x" * (5 * 1024 * 1024 + 10))
    assert r_413.status_code == 413

    # Isolation RLS stricte entre deux hôtels
    with get_session_globale() as session:
        hotel_b = Hotel(slug="hotel-sud", nom="Hôtel Sud", actif=True)
        session.add(hotel_b)
        session.commit()
        hotel_b_id = hotel_b.id
    with contexte_hotel(hotel_b_id):
        with get_session(hotel_b_id) as session:
            db.initialiser_donnees_hotel(session, hotel_b_id)
            session.commit()
        assert lister_conversations() == []
        with pytest.raises(ErreurWhatsApp):
            lire_media_message(m_id)

    # Rotation du token webhook : l'ancien ne répond plus
    with contexte_hotel(hotel_defaut_id):
        nouveau_resume = regenerer_token_webhook_whatsapp()
        nouveau_token = nouveau_resume.url_webhook.rsplit("/", 1)[-1]
        assert nouveau_token != token_url
    assert tc.get(f"/webhooks/wa/{token_url}").status_code == 404
    r_new = tc.get(
        f"/webhooks/wa/{nouveau_token}",
        params={"hub.mode": "subscribe", "hub.verify_token": "verify-tok-test-123", "hub.challenge": "ok2"},
    )
    assert r_new.status_code == 200
    assert r_new.text == "ok2"


def test_envois_garde_fou_fenetre_24h_template_paiement_et_pdf(
    monkeypatch: pytest.MonkeyPatch,
    base,
    hotel_defaut_id: int,
) -> None:
    user_id, _, _ = _configurer_wa(monkeypatch, base, hotel_defaut_id)

    compteur = {"n": 0}

    def transport_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/media"):
            return httpx.Response(200, json={"id": "media-out-42"})
        compteur["n"] += 1
        return httpx.Response(200, json={"messages": [{"id": f"wamid.out.{compteur['n']}"}]})

    transport = httpx.MockTransport(transport_handler)

    with contexte_hotel(hotel_defaut_id):
        _preparer_facturation(hotel_defaut_id)
        type_id = creer_type_chambre("Suite")
        ch_id = creer_chambre("201", 2, type_chambre_id=type_id)
        cid = creer_client("Lucie Martin", telephone="06 99 88 77 66", email="lucie@example.com")
        rid = creer_reservation(cid)
        ajouter_sejour(
            rid,
            ch_id,
            datetime.now(UTC).date(),
            datetime.now(UTC).date() + timedelta(days=2),
            prix_nuit_centimes=12000,
        )

        # Hors prod sans WHATSAPP_AUTORISER_ENVOI_HORS_PROD=1 -> bloqué
        with pytest.raises(EnvoiWhatsAppBloqueHorsProd):
            envoyer_message_texte("33699887766", "Test bloqué", user_id=user_id, transport=transport)

        monkeypatch.setenv("WHATSAPP_AUTORISER_ENVOI_HORS_PROD", "1")

        # Conversation sans message client -> fenêtre 24h expirée
        with pytest.raises(Fenetre24hExpiree):
            envoyer_message_texte("33699887766", "Bonjour", user_id=user_id, transport=transport)

        # Template autorisé même hors fenêtre 24h
        msg_tpl = envoyer_message_template(
            "33699887766",
            "bienvenue",
            "fr",
            ["Lucie"],
            apercu_texte="Bonjour Lucie",
            user_id=user_id,
            reservation_id=rid,
            transport=transport,
        )
        assert msg_tpl.type_message == "template"

        # Simule un message client récent -> fenêtre 24h ouverte
        with get_session(hotel_defaut_id) as session:
            conv = session.exec(select(ConversationWhatsApp)).one()
            conv.dernier_message_client_le = datetime.now(UTC) - timedelta(hours=1)
            session.add(conv)
            session.commit()
            conv_id = conv.id

        # Lien de paiement actif -> envoi OK
        with get_session(hotel_defaut_id) as session:
            cfg_p = ConfigurationPaiement(
                hotel_id=hotel_defaut_id,
                fournisseur=FournisseurPaiement.stripe,
                nom="Stripe Test",
                cle_nom="stripe test",
                mode_environnement=ModeEnvironnementPaiement.test,
                actif=True,
                par_defaut=True,
                mode_paiement_code="carte",
                cle_secrete_chiffree="dummy",
            )
            session.add(cfg_p)
            session.flush()
            lien = LienPaiement(
                hotel_id=hotel_defaut_id,
                reservation_id=rid,
                configuration_paiement_id=cfg_p.id,
                jeton_public=f"tok_{uuid4().hex}",
                fournisseur=FournisseurPaiement.stripe,
                type_operation=TypeOperationPaiement.encaissement,
                statut=StatutLienPaiement.en_attente,
                montant_demande_centimes=24000,
                motif="Acompte séjour",
                expire_le=datetime.now(UTC) + timedelta(days=3),
            )
            session.add(lien)
            session.commit()
            lien_id = lien.id

        msg_paiement = envoyer_lien_paiement_whatsapp(
            rid,
            lien_id,
            conv_id,
            user_id=user_id,
            transport=transport,
        )
        assert msg_paiement.direction == DirectionMessageWhatsApp.sortant_pms
        assert "240,00" in (msg_paiement.corps_texte or "")
        assert "/p/tok_" in (msg_paiement.corps_texte or "")

        # Facture PDF -> mock rendu LibreOffice pour test rapide
        monkeypatch.setattr(
            facturation_pdf,
            "_rendre_pdf",
            lambda *args, **kwargs: b"%PDF-1.4 fake pdf",
        )
        apercu = preparer_apercu(rid, destinataire_de_sejour(rid))
        facture = emettre_facture(apercu, uuid4(), user_id=user_id)
        generer_pdf(facture.id)
        devis = archiver_devis(rid)

        msg_pdf = envoyer_document_reservation_whatsapp(
            rid,
            "facture",
            facture.id,
            conv_id,
            user_id=user_id,
            transport=transport,
        )
        assert msg_pdf.type_message == "document"
        assert msg_pdf.media_disponible is True

        msg_devis = envoyer_document_reservation_whatsapp(
            rid,
            "devis",
            devis.id,
            conv_id,
            user_id=user_id,
            transport=transport,
        )
        assert msg_devis.type_message == "document"

        # Vérifie test_configuration_whatsapp avec MockTransport
        sante_transport = httpx.MockTransport(
            lambda req: httpx.Response(
                200,
                json={
                    "id": _PHONE_ID,
                    "display_phone_number": "+33 4 93 11 22 33",
                    "verified_name": "Panorama",
                    "quality_rating": "GREEN",
                    "is_on_biz_app": True,
                },
            )
        )
        res_test = wa_cfg.tester_configuration_whatsapp(transport=sante_transport)
        assert res_test.statut == StatutConfigurationWhatsApp.actif
        assert res_test.numero_affiche == "+33 4 93 11 22 33"

    # Vérifie le garde-fou > 200 caractères sur URL webhook
    monkeypatch.setenv("APP_PUBLIC_URL", "https://" + "a" * 180 + ".example.com")
    with pytest.raises(ConfigurationWhatsAppInvalide):
        with contexte_hotel(hotel_defaut_id):
            regenerer_token_webhook_whatsapp()


def test_pubsub_whatsapp_entre_instances() -> None:
    recus = []

    def recevoir(hotel_id: int, conversation_id: int | None, type_evt: str) -> None:
        recus.append((hotel_id, conversation_id, type_evt))

    cache_redis.enregistrer_ecoute_whatsapp(recevoir)
    try:
        for instance in (cache_redis._INSTANCE_ID, "autre-worker"):
            cache_redis._traiter_message_pubsub(
                "mr:whatsapp:evenement",
                json.dumps({"instance": instance, "hotel_id": 7, "conversation_id": 42, "type_evt": "message"}),
                canal_comptes="mr:comptes:desactive",
                canal_paiements="mr:paiements:evenement",
                canal_whatsapp="mr:whatsapp:evenement",
            )
        assert recus == [(7, 42, "message")]
    finally:
        cache_redis.desinscrire_ecoute_whatsapp(recevoir)
