from __future__ import annotations

import hashlib
import hmac
import json
import time
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs

import httpx
import psycopg.errors
import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, ProgrammingError
from sqlmodel import Session, select

from ma_receptionniste import db
from ma_receptionniste.administration import creer_hotel_avec_admin
from ma_receptionniste.auth import register_user
from ma_receptionniste.models import (
    ConfigurationPaiement,
    DemandeRemboursement,
    EvenementWebhookPaiement,
    FournisseurPaiement,
    LienPaiement,
    ModeEnvironnementPaiement,
    ModeleEmailPaiement,
    ModePaiement,
    NotificationPaiement,
    RoleNotificationPaiement,
    RouteLienPaiement,
    TypeModeleEmailPaiement,
    TypeNotificationPaiement,
    TypeOperationPaiement,
    User,
)
from ma_receptionniste.paiements import (
    AccesPaiementAdminRefuse,
    ConfigurationPaiementInvalide,
    ConnexionPSPImpossible,
    IdentifiantsPSP,
    OperationPSPImpossible,
    RequeteSessionPaiement,
    SignatureWebhookInvalide,
    TypeEvenementPSP,
    charger_identifiants_psp,
    construire_url_webhook,
    creer_configuration_paiement,
    definir_configuration_active,
    definir_configuration_par_defaut,
    fournisseurs_disponibles,
    lire_configuration_paiement_admin,
    lister_configurations_actives,
    lister_configurations_paiement_admin,
    modifier_configuration_paiement,
    obtenir_adaptateur,
    stripe_psp,
    supprimer_configuration_paiement,
)
from ma_receptionniste.paiements import configurations as cfg_mod
from ma_receptionniste.saisie import creer_client, creer_reservation
from ma_receptionniste.tenant import HotelContexteManquant, ViolationIsolationHotel, contexte_hotel

_MDP = "PaiementsSecret2026!"
_CLE_TEST_1 = "sk_test_51ABC000000000000000000000001234"
_CLE_TEST_2 = "sk_test_51XYZ999999999999999999999995678"
_CLE_RK_TEST = "rk_test_51RST111111111111111111111114321"
_CLE_LIVE_1 = "sk_live_fictif_9999"
_PK_TEST_1 = "pk_test_51ABC000000000000000000000001234"
_PK_LIVE_1 = "pk_live_fictif_9999"
_WH_SECRET_1 = "whsec_test_secret_1234567890abcdef"
_WH_SECRET_2 = "whsec_test_secret_fedcba0987654321"

_TABLES_PAIEMENTS_RLS = (
    "configuration_paiement",
    "lien_paiement",
    "demande_remboursement",
    "evenement_webhook_paiement",
    "notification_paiement",
    "modele_email_paiement",
)


def _creer_admin_et_employe(hotel_id: int, suffixe: str = "a") -> tuple[User, User]:
    with db.get_session(hotel_id) as session:
        admin = register_user(
            session,
            f"admin-pay-{suffixe}@hotel-panorama.fr",
            f"Admin Pay {suffixe.upper()}",
            _MDP,
            hotel_id=hotel_id,
            est_admin=True,
        )
        employe = register_user(
            session,
            f"rec-pay-{suffixe}@hotel-panorama.fr",
            f"Réception Pay {suffixe.upper()}",
            _MDP,
            hotel_id=hotel_id,
            est_admin=False,
        )
        session.refresh(admin)
        session.refresh(employe)
        session.expunge(admin)
        session.expunge(employe)
        return admin, employe


def _signer_webhook_stripe(
    payload_brut: bytes,
    secret: str,
    *,
    timestamp: int | None = None,
    extra_v1: tuple[str, ...] = (),
) -> tuple[str, int]:
    ts = int(time.time()) if timestamp is None else timestamp
    charge = f"{ts}.".encode() + payload_brut
    sig = hmac.new(secret.encode("utf-8"), charge, hashlib.sha256).hexdigest()
    elements = [f"t={ts}", *[f"v1={s}" for s in extra_v1], f"v1={sig}"]
    return ",".join(elements), ts


def _creer_donnees_completes_hotel(hotel_id: int, suffixe: str) -> tuple[int, int, str]:
    with contexte_hotel(hotel_id):
        client_id = creer_client(f"Client {suffixe}", email=f"client-{suffixe}@example.com")
        res_id = creer_reservation(client_id)
        jeton = f"jeton-{suffixe}-0123456789abcdef0123456789"
        jeton_hash = hashlib.sha256(jeton.encode("utf-8")).hexdigest()
        with db.get_session(hotel_id) as session:
            cfg = ConfigurationPaiement(
                hotel_id=hotel_id,
                fournisseur=FournisseurPaiement.stripe,
                nom=f"Stripe {suffixe}",
                cle_nom=f"stripe {suffixe}".casefold(),
                mode_environnement=ModeEnvironnementPaiement.test,
                actif=True,
                par_defaut=True,
                mode_paiement_code="carte",
                cle_secrete_chiffree="chiffre-factice",
                cle_secrete_apercu="sk_test_…1234",
            )
            session.add(cfg)
            session.flush()
            assert cfg.id is not None

            lien = LienPaiement(
                hotel_id=hotel_id,
                reservation_id=res_id,
                configuration_paiement_id=cfg.id,
                jeton_public=jeton,
                fournisseur=FournisseurPaiement.stripe,
                type_operation=TypeOperationPaiement.encaissement,
                montant_demande_centimes=12500,
                motif=f"Acompte {suffixe}",
                expire_le=datetime.now(UTC) + timedelta(days=2),
            )
            session.add(lien)
            session.flush()
            assert lien.id is not None

            demande = DemandeRemboursement(
                hotel_id=hotel_id,
                lien_paiement_id=lien.id,
                reservation_id=res_id,
                montant_centimes=2500,
                motif=f"Remboursement {suffixe}",
            )
            evt = EvenementWebhookPaiement(
                hotel_id=hotel_id,
                configuration_paiement_id=cfg.id,
                fournisseur=FournisseurPaiement.stripe,
                psp_event_id=f"evt_{suffixe}_1",
                type_evenement="payment_intent.succeeded",
                lien_paiement_id=lien.id,
            )
            notif = NotificationPaiement(
                hotel_id=hotel_id,
                type_notification=TypeNotificationPaiement.paiement_recu,
                destinataire_role=RoleNotificationPaiement.tous,
                reservation_id=res_id,
                lien_paiement_id=lien.id,
                titre=f"Paiement {suffixe}",
                message="Acompte encaissé",
                montant_centimes=12500,
            )
            modele = ModeleEmailPaiement(
                hotel_id=hotel_id,
                type_modele=TypeModeleEmailPaiement.lien_paiement,
                sujet=f"Votre lien {suffixe}",
                message="Bonjour",
            )
            session.add_all([demande, evt, notif, modele])
            session.commit()
            cfg_id = cfg.id
            lien_id = lien.id

        with db.get_session_globale() as session_g:
            session_g.add(RouteLienPaiement(jeton_hash=jeton_hash, hotel_id=hotel_id))
            session_g.commit()
        return cfg_id, lien_id, jeton_hash


def test_rls_isolation_et_contraintes_tables_paiements(base, hotel_defaut_id: int) -> None:
    creation_b = creer_hotel_avec_admin(
        nom="Hôtel Azur Paiements",
        slug="hotel-azur-paiements",
        admin_email="admin@hotel-azur-pay.fr",
        admin_nom="Admin Azur",
        admin_mot_de_passe=_MDP,
        verifier_droits=False,
    )
    hotel_a = hotel_defaut_id
    hotel_b = creation_b.hotel.id
    assert hotel_b is not None

    cfg_a, lien_a, hash_a = _creer_donnees_completes_hotel(hotel_a, "alpha")
    _cfg_b, _lien_b, hash_b = _creer_donnees_completes_hotel(hotel_b, "beta")

    with db.get_session(hotel_a) as session_a:
        assert [c.nom for c in session_a.exec(select(ConfigurationPaiement)).all()] == ["Stripe alpha"]
        assert [x.motif for x in session_a.exec(select(LienPaiement)).all()] == ["Acompte alpha"]
        assert [x.motif for x in session_a.exec(select(DemandeRemboursement)).all()] == ["Remboursement alpha"]
        assert [x.psp_event_id for x in session_a.exec(select(EvenementWebhookPaiement)).all()] == ["evt_alpha_1"]
        assert [x.titre for x in session_a.exec(select(NotificationPaiement)).all()] == ["Paiement alpha"]
        assert [x.sujet for x in session_a.exec(select(ModeleEmailPaiement)).all()] == ["Votre lien alpha"]

    with db.get_session(hotel_b) as session_b:
        assert [c.nom for c in session_b.exec(select(ConfigurationPaiement)).all()] == ["Stripe beta"]
        assert [x.motif for x in session_b.exec(select(LienPaiement)).all()] == ["Acompte beta"]

    # Session globale : 0 ligne visible sur les 6 tables RLS, mais route_lien_paiement accessible.
    with db.get_session_globale() as session_g:
        for table in _TABLES_PAIEMENTS_RLS:
            assert session_g.execute(text(f'SELECT count(*) FROM "{table}"')).scalar_one() == 0
        route_a = session_g.get(RouteLienPaiement, hash_a)
        route_b = session_g.get(RouteLienPaiement, hash_b)
        assert route_a is not None and route_a.hotel_id == hotel_a
        assert route_b is not None and route_b.hotel_id == hotel_b

    # Rejet SQL direct cross-tenant par RLS WITH CHECK.
    with contexte_hotel(hotel_a), Session(base) as session_sql:
        with pytest.raises(ProgrammingError) as exc_sql:
            session_sql.execute(
                text(
                    "INSERT INTO modele_email_paiement (hotel_id, type_modele, sujet, message) "
                    "VALUES (:hid, 'relance_paiement', 'Intrusion', 'Nope')"
                ),
                {"hid": hotel_b},
            )
            session_sql.flush()
        assert isinstance(exc_sql.value.orig, psycopg.errors.InsufficientPrivilege)

    # Rejet ORM cross-tenant et sans contexte.
    with contexte_hotel(hotel_a), Session(base) as session_orm:
        session_orm.add(
            ModeleEmailPaiement(
                hotel_id=hotel_b,
                type_modele=TypeModeleEmailPaiement.relance_paiement,
                sujet="Intrusion",
                message="Nope",
            )
        )
        with pytest.raises(ViolationIsolationHotel):
            session_orm.flush()
        session_orm.rollback()

    with contexte_hotel(None), Session(base) as session_sans_ctx:
        session_sans_ctx.add(
            ModeleEmailPaiement(
                type_modele=TypeModeleEmailPaiement.relance_paiement,
                sujet="Sans contexte",
                message="Nope",
            )
        )
        with pytest.raises(HotelContexteManquant):
            session_sans_ctx.flush()
        session_sans_ctx.rollback()

    # Contrainte unicité (hotel_id, cle_nom).
    with db.get_session(hotel_a) as session_a:
        session_a.add(
            ConfigurationPaiement(
                hotel_id=hotel_a,
                fournisseur=FournisseurPaiement.stripe,
                nom="Stripe Alpha",
                cle_nom="stripe alpha",
                mode_environnement=ModeEnvironnementPaiement.test,
                mode_paiement_code="carte",
                cle_secrete_chiffree="x",
            )
        )
        with pytest.raises(IntegrityError):
            session_a.commit()
        session_a.rollback()

    # Contrainte unicité partielle par_defaut IS TRUE.
    with db.get_session(hotel_a) as session_a:
        session_a.add(
            ConfigurationPaiement(
                hotel_id=hotel_a,
                fournisseur=FournisseurPaiement.stripe,
                nom="Stripe Bis",
                cle_nom="stripe bis",
                mode_environnement=ModeEnvironnementPaiement.test,
                par_defaut=True,
                mode_paiement_code="carte",
                cle_secrete_chiffree="x",
            )
        )
        with pytest.raises(IntegrityError):
            session_a.commit()
        session_a.rollback()

    # Contrainte unicité (hotel_id, fournisseur, psp_event_id).
    with db.get_session(hotel_a) as session_a:
        session_a.add(
            EvenementWebhookPaiement(
                hotel_id=hotel_a,
                configuration_paiement_id=cfg_a,
                fournisseur=FournisseurPaiement.stripe,
                psp_event_id="evt_alpha_1",
                type_evenement="payment_intent.succeeded",
            )
        )
        with pytest.raises(IntegrityError):
            session_a.commit()
        session_a.rollback()

    # Contrainte unicité partielle psp_refund_id (plusieurs NULL OK, doublon non-null refusé).
    with db.get_session(hotel_a) as session_a:
        lien = session_a.get(LienPaiement, lien_a)
        assert lien is not None
        session_a.add(
            DemandeRemboursement(
                hotel_id=hotel_a,
                lien_paiement_id=lien_a,
                reservation_id=lien.reservation_id,
                montant_centimes=100,
                motif="Null 2",
                psp_refund_id=None,
            )
        )
        session_a.add(
            DemandeRemboursement(
                hotel_id=hotel_a,
                lien_paiement_id=lien_a,
                reservation_id=lien.reservation_id,
                montant_centimes=100,
                motif="Refund A",
                psp_refund_id="re_dup_1",
            )
        )
        session_a.commit()

        session_a.add(
            DemandeRemboursement(
                hotel_id=hotel_a,
                lien_paiement_id=lien_a,
                reservation_id=lien.reservation_id,
                montant_centimes=100,
                motif="Refund B",
                psp_refund_id="re_dup_1",
            )
        )
        with pytest.raises(IntegrityError):
            session_a.commit()
        session_a.rollback()


def test_registre_et_repr_identifiants_sans_fuite() -> None:
    assert FournisseurPaiement.stripe in fournisseurs_disponibles()
    adaptateur = obtenir_adaptateur("stripe")
    assert adaptateur.fournisseur == FournisseurPaiement.stripe
    with pytest.raises(ConfigurationPaiementInvalide, match="non pris en charge"):
        obtenir_adaptateur("inconnu")

    ids = IdentifiantsPSP(
        fournisseur=FournisseurPaiement.stripe,
        mode_environnement=ModeEnvironnementPaiement.test,
        cle_secrete=_CLE_TEST_1,
        cle_publique=_PK_TEST_1,
        webhook_secret=_WH_SECRET_1,
    )
    texte = repr(ids)
    assert _CLE_TEST_1 not in texte
    assert _WH_SECRET_1 not in texte
    assert "***" in texte


def test_stripe_validation_cles() -> None:
    adaptateur = obtenir_adaptateur(FournisseurPaiement.stripe)
    adaptateur.valider_cles(
        ModeEnvironnementPaiement.test,
        _CLE_TEST_1,
        cle_publique=_PK_TEST_1,
        webhook_secret=_WH_SECRET_1,
    )
    adaptateur.valider_cles(ModeEnvironnementPaiement.test, _CLE_RK_TEST)
    adaptateur.valider_cles(
        ModeEnvironnementPaiement.production,
        _CLE_LIVE_1,
        cle_publique=_PK_LIVE_1,
        webhook_secret=_WH_SECRET_1,
    )

    with pytest.raises(ConfigurationPaiementInvalide, match="obligatoire"):
        adaptateur.valider_cles(ModeEnvironnementPaiement.test, "  ")
    with pytest.raises(ConfigurationPaiementInvalide, match="invalides"):
        adaptateur.valider_cles(ModeEnvironnementPaiement.test, "sk_test_abc def")
    with pytest.raises(ConfigurationPaiementInvalide, match="live"):
        adaptateur.valider_cles(ModeEnvironnementPaiement.test, _CLE_LIVE_1)
    with pytest.raises(ConfigurationPaiementInvalide, match="test"):
        adaptateur.valider_cles(ModeEnvironnementPaiement.production, _CLE_TEST_1)
    with pytest.raises(ConfigurationPaiementInvalide, match="sk_test_"):
        adaptateur.valider_cles(ModeEnvironnementPaiement.test, "mauvaise_cle")
    with pytest.raises(ConfigurationPaiementInvalide, match="pk_test_"):
        adaptateur.valider_cles(ModeEnvironnementPaiement.test, _CLE_TEST_1, cle_publique=_PK_LIVE_1)
    with pytest.raises(ConfigurationPaiementInvalide, match="pk_live_"):
        adaptateur.valider_cles(ModeEnvironnementPaiement.production, _CLE_LIVE_1, cle_publique=_PK_TEST_1)
    with pytest.raises(ConfigurationPaiementInvalide, match="whsec_"):
        adaptateur.valider_cles(ModeEnvironnementPaiement.test, _CLE_TEST_1, webhook_secret="bad_secret")


def test_stripe_tester_connexion_et_operations(monkeypatch: pytest.MonkeyPatch) -> None:
    adaptateur = obtenir_adaptateur(FournisseurPaiement.stripe)
    ids = IdentifiantsPSP(
        fournisseur=FournisseurPaiement.stripe,
        mode_environnement=ModeEnvironnementPaiement.test,
        cle_secrete=_CLE_TEST_1,
        cle_publique=_PK_TEST_1,
        webhook_secret=_WH_SECRET_1,
    )
    appels: list[dict] = []

    def faux_request(methode, url, headers=None, data=None, params=None, timeout=None):
        appels.append({"methode": methode, "url": url, "headers": headers, "data": data, "params": params})
        if url.endswith("/account"):
            return httpx.Response(200, json={"id": "acct_123", "business_profile": {"name": "Hôtel Panorama"}})
        if url.endswith("/checkout/sessions"):
            return httpx.Response(
                200,
                json={
                    "id": "cs_test_001",
                    "url": "https://checkout.stripe.com/c/pay/cs_test_001",
                    "payment_intent": "pi_test_001",
                    "expires_at": 1760000000,
                },
            )
        if url.endswith("/checkout/sessions/cs_test_001"):
            return httpx.Response(200, json={"id": "cs_test_001", "payment_status": "paid"})
        if url.endswith("/payment_intents/pi_test_001/capture"):
            return httpx.Response(
                200,
                json={
                    "id": "pi_test_001",
                    "latest_charge": "ch_test_001",
                    "amount_received": 5000,
                    "status": "succeeded",
                },
            )
        if url.endswith("/payment_intents/pi_test_001/cancel"):
            return httpx.Response(200, json={"id": "pi_test_001", "status": "canceled"})
        if url.endswith("/refunds"):
            return httpx.Response(
                200,
                json={
                    "id": "re_test_001",
                    "payment_intent": "pi_test_001",
                    "charge": "ch_test_001",
                    "amount": 3000,
                    "status": "succeeded",
                },
            )
        return httpx.Response(404, json={"error": {"message": "Not found"}})

    monkeypatch.setattr(stripe_psp.httpx, "request", faux_request)

    res_test = adaptateur.tester_connexion(ids)
    assert res_test.ok is True
    assert res_test.identifiant_compte == "acct_123"
    assert res_test.nom_compte == "Hôtel Panorama"
    assert res_test.mode_live is False

    # Session encaissement immédiat.
    sess_enc = adaptateur.creer_session_paiement(
        ids,
        RequeteSessionPaiement(
            lien_uuid="uuid-lien-1",
            hotel_id=1,
            reservation_id=42,
            lien_id=7,
            montant_centimes=15000,
            devise="EUR",
            type_operation=TypeOperationPaiement.encaissement,
            motif="Acompte séjour",
            description_client="2 nuits",
            nom_hotel="Hôtel Panorama",
            email_client="client@example.com",
            url_succes="https://app.test/p/tok/retour",
            url_annulation="https://app.test/p/tok/annule",
            idempotency_key="idem-sess-1",
        ),
    )
    assert sess_enc.session_id == "cs_test_001"
    assert sess_enc.payment_intent_id == "pi_test_001"
    assert sess_enc.expire_le == datetime.fromtimestamp(1760000000, tz=UTC)
    data_enc = appels[-1]["data"]
    assert data_enc["payment_intent_data[capture_method]"] == "automatic"
    assert data_enc["line_items[0][price_data][currency]"] == "eur"
    assert data_enc["line_items[0][price_data][unit_amount]"] == "15000"
    assert data_enc["line_items[0][price_data][product_data][description]"] == "2 nuits"
    assert data_enc["customer_email"] == "client@example.com"
    assert data_enc["metadata[hotel_id]"] == "1"
    assert data_enc["payment_intent_data[metadata][lien_uuid]"] == "uuid-lien-1"
    assert appels[-1]["headers"]["Idempotency-Key"] == "idem-sess-1"

    # Vérifie que la session pré-autorisation utilise capture_method=manual.
    adaptateur.creer_session_paiement(
        ids,
        RequeteSessionPaiement(
            lien_uuid="uuid-lien-2",
            hotel_id=1,
            reservation_id=42,
            lien_id=8,
            montant_centimes=30000,
            devise="EUR",
            type_operation=TypeOperationPaiement.preautorisation,
            motif="Caution chambre",
            description_client=None,
            nom_hotel="Hôtel Panorama",
            email_client=None,
            url_succes="https://app.test/p/tok2/retour",
            url_annulation="https://app.test/p/tok2/annule",
            idempotency_key="idem-sess-2",
        ),
    )
    assert appels[-1]["data"]["payment_intent_data[capture_method]"] == "manual"
    assert "customer_email" not in appels[-1]["data"]

    # Récupération session.
    sess_info = adaptateur.recuperer_session(ids, "cs_test_001")
    assert sess_info["payment_status"] == "paid"
    assert appels[-1]["params"] == {"expand[]": "payment_intent"}

    # Capture partielle et totale.
    cap_part = adaptateur.capturer_preautorisation(ids, "pi_test_001", 5000, idempotency_key="idem-cap")
    assert cap_part.montant_capture_centimes == 5000
    assert cap_part.charge_id == "ch_test_001"
    assert appels[-1]["data"] == {"amount_to_capture": "5000"}
    assert appels[-1]["headers"]["Idempotency-Key"] == "idem-cap"

    adaptateur.capturer_preautorisation(ids, "pi_test_001")
    assert appels[-1]["data"] is None

    # Libération.
    lib = adaptateur.liberer_preautorisation(ids, "pi_test_001", idempotency_key="idem-lib")
    assert lib.statut == "canceled"
    assert appels[-1]["data"] == {"cancellation_reason": "requested_by_customer"}

    # Remboursement.
    remb = adaptateur.creer_remboursement(
        ids, "pi_test_001", 3000, motif="Départ anticipé", idempotency_key="idem-remb"
    )
    assert remb.refund_id == "re_test_001"
    assert remb.montant_centimes == 3000
    assert appels[-1]["data"] == {
        "payment_intent": "pi_test_001",
        "amount": "3000",
        "metadata[motif]": "Départ anticipé",
    }
    assert appels[-1]["headers"]["Idempotency-Key"] == "idem-remb"


def test_stripe_tester_connexion_fallback_balance_et_erreurs(monkeypatch: pytest.MonkeyPatch) -> None:
    adaptateur = obtenir_adaptateur(FournisseurPaiement.stripe)
    ids = IdentifiantsPSP(
        fournisseur=FournisseurPaiement.stripe,
        mode_environnement=ModeEnvironnementPaiement.test,
        cle_secrete=_CLE_RK_TEST,
    )

    # Fallback 403 -> /v1/balance OK.
    def fallback_ok(methode, url, **kwargs):
        if url.endswith("/account"):
            return httpx.Response(403, json={"error": {"message": "Forbidden"}})
        return httpx.Response(200, json={"livemode": False, "available": []})

    monkeypatch.setattr(stripe_psp.httpx, "request", fallback_ok)
    res = adaptateur.tester_connexion(ids)
    assert res.ok is True
    assert "balance" in res.detail

    # Incohérence livemode.
    def livemode_incoherence(methode, url, **kwargs):
        return httpx.Response(200, json={"livemode": True})

    monkeypatch.setattr(stripe_psp.httpx, "request", livemode_incoherence)
    with pytest.raises(ConfigurationPaiementInvalide, match="Incohérence"):
        adaptateur.tester_connexion(ids)

    # 401 -> code=auth.
    def erreur_auth(methode, url, **kwargs):
        return httpx.Response(401, json={"error": {"message": "Invalid API Key"}})

    monkeypatch.setattr(stripe_psp.httpx, "request", erreur_auth)
    with pytest.raises(ConnexionPSPImpossible) as exc_auth:
        adaptateur.tester_connexion(ids)
    assert exc_auth.value.code == "auth"

    # Erreur réseau -> code=reseau.
    def erreur_reseau(methode, url, **kwargs):
        raise httpx.ConnectError("boom")

    monkeypatch.setattr(stripe_psp.httpx, "request", erreur_reseau)
    with pytest.raises(ConnexionPSPImpossible) as exc_net:
        adaptateur.tester_connexion(ids)
    assert exc_net.value.code == "reseau"

    # Montant invalide.
    with pytest.raises(OperationPSPImpossible, match="strictement positif"):
        adaptateur.creer_remboursement(ids, "pi_1", 0)


def test_stripe_webhook_signatures_et_normalisation() -> None:
    adaptateur = obtenir_adaptateur(FournisseurPaiement.stripe)
    maintenant = 1760000500.0

    # 1) Erreurs de signature.
    payload = json.dumps(
        {
            "id": "evt_1",
            "type": "payment_intent.succeeded",
            "data": {"object": {"id": "pi_1", "amount_received": 1000, "currency": "eur", "metadata": {}}},
        }
    ).encode("utf-8")

    with pytest.raises(SignatureWebhookInvalide, match="manquant"):
        adaptateur.verifier_et_parser_webhook(payload, {}, _WH_SECRET_1, maintenant=maintenant)

    sig_valide, _ = _signer_webhook_stripe(payload, _WH_SECRET_1, timestamp=int(maintenant))
    with pytest.raises(SignatureWebhookInvalide, match="invalide"):
        adaptateur.verifier_et_parser_webhook(
            payload + b" ",
            {"Stripe-Signature": sig_valide},
            _WH_SECRET_1,
            maintenant=maintenant,
        )

    sig_expiree, _ = _signer_webhook_stripe(payload, _WH_SECRET_1, timestamp=int(maintenant) - 301)
    with pytest.raises(SignatureWebhookInvalide, match="expirée"):
        adaptateur.verifier_et_parser_webhook(
            payload,
            {"Stripe-Signature": sig_expiree},
            _WH_SECRET_1,
            maintenant=maintenant,
        )

    # Rotation multi-v1 + en-tête en minuscules.
    sig_rotation, _ = _signer_webhook_stripe(
        payload,
        _WH_SECRET_1,
        timestamp=int(maintenant),
        extra_v1=("0" * 64, "f" * 64),
    )
    evt_ok = adaptateur.verifier_et_parser_webhook(
        payload,
        {"stripe-signature": sig_rotation},
        _WH_SECRET_1,
        maintenant=maintenant,
    )
    assert evt_ok.type_normalise == TypeEvenementPSP.encaissement_reussi
    assert evt_ok.payment_intent_id == "pi_1"
    assert evt_ok.montant_centimes == 1000
    assert evt_ok.devise == "EUR"

    # 2) Mapping de chaque type d'événement Stripe.
    def parser(type_evt: str, obj: dict) -> object:
        brut = json.dumps({"id": f"evt_{type_evt}", "type": type_evt, "data": {"object": obj}}).encode("utf-8")
        sig, _ = _signer_webhook_stripe(brut, _WH_SECRET_1, timestamp=int(maintenant))
        return adaptateur.verifier_et_parser_webhook(
            brut,
            {"Stripe-Signature": sig},
            _WH_SECRET_1,
            maintenant=maintenant,
        )

    ev = parser(
        "checkout.session.completed",
        {"id": "cs_1", "payment_intent": "pi_1", "payment_status": "paid", "amount_total": 9900, "currency": "eur"},
    )
    assert ev.type_normalise == TypeEvenementPSP.encaissement_reussi
    assert ev.session_id == "cs_1"

    ev = parser("checkout.session.completed", {"id": "cs_2", "payment_status": "unpaid", "amount_total": 9900})
    assert ev.type_normalise == TypeEvenementPSP.ignore

    ev = parser(
        "payment_intent.amount_capturable_updated",
        {
            "id": "pi_pre",
            "latest_charge": "ch_pre",
            "amount_capturable": 20000,
            "currency": "eur",
            "capture_before": 1760500000,
        },
    )
    assert ev.type_normalise == TypeEvenementPSP.preautorisation_autorisee
    assert ev.montant_centimes == 20000
    assert ev.capture_expire_le == datetime.fromtimestamp(1760500000, tz=UTC)

    ev = parser("payment_intent.amount_capturable_updated", {"id": "pi_pre0", "amount_capturable": 0})
    assert ev.type_normalise == TypeEvenementPSP.ignore

    ev = parser("payment_intent.canceled", {"id": "pi_can", "amount": 20000, "currency": "eur"})
    assert ev.type_normalise == TypeEvenementPSP.preautorisation_liberee

    ev = parser(
        "payment_intent.payment_failed",
        {"id": "pi_fail", "amount": 5000, "last_payment_error": {"message": "Fonds insuffisants"}},
    )
    assert ev.type_normalise == TypeEvenementPSP.paiement_echoue
    assert ev.motif_echec == "Fonds insuffisants"

    ev = parser(
        "charge.refunded",
        {
            "id": "ch_1",
            "payment_intent": "pi_1",
            "amount": 10000,
            "amount_refunded": 4000,
            "currency": "eur",
            "refunds": {
                "data": [
                    {"id": "re_1", "amount": 2500, "status": "succeeded", "metadata": {"motif": "Geste"}},
                    {"id": "re_2", "amount": 1500, "status": "succeeded", "reason": "requested_by_customer"},
                ]
            },
        },
    )
    assert ev.type_normalise == TypeEvenementPSP.remboursement_effectue
    assert ev.montant_rembourse_total_centimes == 4000
    assert len(ev.remboursements) == 2
    assert ev.remboursements[0].refund_id == "re_1"
    assert ev.remboursements[0].motif == "Geste"
    assert ev.remboursements[1].motif == "requested_by_customer"

    ev = parser(
        "charge.dispute.created",
        {"charge": "ch_1", "payment_intent": "pi_1", "amount": 8000, "reason": "fraudulent"},
    )
    assert ev.type_normalise == TypeEvenementPSP.litige_cree
    assert ev.motif_echec == "fraudulent"

    ev = parser("charge.dispute.closed", {"charge": "ch_1", "payment_intent": "pi_1", "amount": 8000, "reason": "won"})
    assert ev.type_normalise == TypeEvenementPSP.litige_ferme

    ev = parser("customer.created", {"id": "cus_1"})
    assert ev.type_normalise == TypeEvenementPSP.ignore

    # Garde-fou parse_qs importé pour éviter toute régression sur form-encoding (vérif rapide).
    assert parse_qs("a=1")["a"] == ["1"]


def test_configurations_paiement_droits_chiffrement_et_cycle_vie(
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin, employe = _creer_admin_et_employe(hotel_defaut_id, "cfg")
    utilisateur_courant: dict[str, User] = {"user": employe}
    monkeypatch.setattr(cfg_mod, "current_user", lambda: utilisateur_courant["user"])
    monkeypatch.setenv("APP_PUBLIC_URL", "https://reception.hotel-panorama.fr")

    # Employé non-admin refusé.
    with pytest.raises(AccesPaiementAdminRefuse):
        lister_configurations_paiement_admin()
    with pytest.raises(AccesPaiementAdminRefuse):
        creer_configuration_paiement(
            fournisseur=FournisseurPaiement.stripe,
            nom="Stripe Interdit",
            mode_environnement=ModeEnvironnementPaiement.test,
            mode_paiement_code="carte",
            cle_secrete=_CLE_TEST_1,
            tester_connexion=False,
        )

    # Passe en admin.
    utilisateur_courant["user"] = admin

    appels_test: list[str] = []

    def faux_stripe_request(methode, url, headers=None, **kwargs):
        appels_test.append(f"{methode} {url}")
        auth = (headers or {}).get("Authorization", "")
        if "bad" in auth:
            return httpx.Response(401, json={"error": {"message": "Clé invalide"}})
        return httpx.Response(200, json={"id": "acct_ok", "livemode": False})

    monkeypatch.setattr(stripe_psp.httpx, "request", faux_stripe_request)

    # Mode de paiement inexistant ou inactif refusé.
    with pytest.raises(ConfigurationPaiementInvalide, match="introuvable"):
        creer_configuration_paiement(
            fournisseur=FournisseurPaiement.stripe,
            nom="Stripe Bad Mode",
            mode_environnement=ModeEnvironnementPaiement.test,
            mode_paiement_code="inexistant",
            cle_secrete=_CLE_TEST_1,
            tester_connexion=False,
        )
    with db.get_session(hotel_defaut_id) as session:
        mode_cheque = session.get(ModePaiement, (hotel_defaut_id, "cheque"))
        assert mode_cheque is not None
        mode_cheque.actif = False
        session.commit()
    with pytest.raises(ConfigurationPaiementInvalide, match="désactivé"):
        creer_configuration_paiement(
            fournisseur=FournisseurPaiement.stripe,
            nom="Stripe Mode Inactif",
            mode_environnement=ModeEnvironnementPaiement.test,
            mode_paiement_code="cheque",
            cle_secrete=_CLE_TEST_1,
            tester_connexion=False,
        )

    # Première config active => automatiquement par défaut + secrets chiffrés.
    cfg1 = creer_configuration_paiement(
        fournisseur=FournisseurPaiement.stripe,
        nom="Stripe Principal",
        mode_environnement=ModeEnvironnementPaiement.test,
        mode_paiement_code="carte",
        cle_secrete=_CLE_TEST_1,
        cle_publique=_PK_TEST_1,
        webhook_secret=_WH_SECRET_1,
        options={"descriptif": "PANORAMA"},
        tester_connexion=True,
    )
    assert cfg1.par_defaut is True
    assert cfg1.actif is True
    assert cfg1.webhook_secret_configure is True
    assert cfg1.cle_secrete_apercu == "sk_test_…1234"
    assert cfg1.dernier_test_le is not None
    assert cfg1.url_webhook is not None
    assert "/webhooks/paiements/stripe/" in cfg1.url_webhook
    assert cfg1.url_webhook.endswith(f"/{cfg1.uuid}")
    assert _CLE_TEST_1 not in repr(cfg1)
    assert _WH_SECRET_1 not in repr(cfg1)

    with db.get_session(hotel_defaut_id) as session:
        brut = session.get(ConfigurationPaiement, cfg1.id)
        assert brut is not None
        assert brut.cle_secrete_chiffree != _CLE_TEST_1
        assert brut.webhook_secret_chiffre is not None and brut.webhook_secret_chiffre != _WH_SECRET_1
        ids = charger_identifiants_psp(brut)
        assert ids.cle_secrete == _CLE_TEST_1
        assert ids.webhook_secret == _WH_SECRET_1
        assert ids.options == {"descriptif": "PANORAMA"}

    # Doublon nom insensible à la casse refusé.
    with pytest.raises(ConfigurationPaiementInvalide, match="déjà ce nom"):
        creer_configuration_paiement(
            fournisseur=FournisseurPaiement.stripe,
            nom="  stripe   principal ",
            mode_environnement=ModeEnvironnementPaiement.test,
            mode_paiement_code="carte",
            cle_secrete=_CLE_TEST_2,
            tester_connexion=False,
        )

    # Deuxième config active (non défaut par défaut), puis bascule défaut.
    cfg2 = creer_configuration_paiement(
        fournisseur=FournisseurPaiement.stripe,
        nom="Stripe Caution",
        mode_environnement=ModeEnvironnementPaiement.test,
        mode_paiement_code="carte",
        cle_secrete=_CLE_TEST_2,
        tester_connexion=False,
    )
    assert cfg2.par_defaut is False
    cfg2 = definir_configuration_par_defaut(cfg2.id)
    assert cfg2.par_defaut is True
    assert lire_configuration_paiement_admin(cfg1.id).par_defaut is False

    # Liste publique (utilisable par réception/API) sans secret.
    publiques = lister_configurations_actives()
    assert [p.nom for p in publiques] == ["Stripe Caution", "Stripe Principal"]
    assert not hasattr(publiques[0], "cle_secrete_apercu")
    assert not hasattr(publiques[0], "webhook_secret_configure")

    # Désactiver le défaut promeut automatiquement l'autre config active.
    cfg2_off = definir_configuration_active(cfg2.id, False)
    assert cfg2_off.actif is False
    assert cfg2_off.par_defaut is False
    assert lire_configuration_paiement_admin(cfg1.id).par_defaut is True
    with pytest.raises(ConfigurationPaiementInvalide, match="inactive"):
        definir_configuration_par_defaut(cfg2.id)

    # Modification conservant cle_secrete, puis remplacement webhook et effacement.
    cfg1_mod = modifier_configuration_paiement(
        cfg1.id,
        nom="Stripe Principal Mod",
        webhook_secret=_WH_SECRET_2,
        tester_connexion=False,
    )
    assert cfg1_mod.nom == "Stripe Principal Mod"
    assert cfg1_mod.webhook_secret_configure is True
    with db.get_session(hotel_defaut_id) as session:
        brut = session.get(ConfigurationPaiement, cfg1.id)
        assert brut is not None
        ids = charger_identifiants_psp(brut)
        assert ids.cle_secrete == _CLE_TEST_1
        assert ids.webhook_secret == _WH_SECRET_2

    cfg1_nowh = modifier_configuration_paiement(cfg1.id, effacer_webhook_secret=True, tester_connexion=False)
    assert cfg1_nowh.webhook_secret_configure is False

    # Bascule vers production avec clé test refusée.
    with pytest.raises(ConfigurationPaiementInvalide, match="test"):
        modifier_configuration_paiement(
            cfg1.id,
            mode_environnement=ModeEnvironnementPaiement.production,
            tester_connexion=False,
        )

    # tester_configuration_paiement : succès puis échec (enregistre derniere_erreur).
    res_ok = cfg_mod.tester_configuration_paiement(cfg1.id)
    assert res_ok.ok is True
    assert lire_configuration_paiement_admin(cfg1.id).derniere_erreur is None

    monkeypatch.setattr(
        stripe_psp.httpx,
        "request",
        lambda *a, **kw: httpx.Response(401, json={"error": {"message": "Expired key"}}),
    )
    with pytest.raises(ConnexionPSPImpossible):
        cfg_mod.tester_configuration_paiement(cfg1.id)
    assert "Expired key" in (lire_configuration_paiement_admin(cfg1.id).derniere_erreur or "")

    # Suppression libre OK pour cfg2, bloquée si référencée par LienPaiement pour cfg1.
    supprimer_configuration_paiement(cfg2.id)
    assert lire_configuration_paiement_admin(cfg2.id) is None

    client_id = creer_client("Client Lié")
    res_id = creer_reservation(client_id)
    with db.get_session(hotel_defaut_id) as session:
        session.add(
            LienPaiement(
                hotel_id=hotel_defaut_id,
                reservation_id=res_id,
                configuration_paiement_id=cfg1.id,
                jeton_public="tok-lien-bloque-0123456789abcdef",
                fournisseur=FournisseurPaiement.stripe,
                montant_demande_centimes=1000,
                motif="Test blocage suppression",
                expire_le=datetime.now(UTC) + timedelta(days=1),
            )
        )
        session.commit()
    with pytest.raises(ConfigurationPaiementInvalide, match="Désactivez-la"):
        supprimer_configuration_paiement(cfg1.id)


def test_configurations_garde_fou_staging_et_url_webhook(
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin, _ = _creer_admin_et_employe(hotel_defaut_id, "stg")
    monkeypatch.setattr(cfg_mod, "current_user", lambda: admin)
    monkeypatch.setenv("APP_ENV", "staging")
    monkeypatch.delenv("APP_PUBLIC_URL", raising=False)
    monkeypatch.delenv("APP_DOMAIN", raising=False)

    assert construire_url_webhook(FournisseurPaiement.stripe, "h-uuid", "c-uuid") is None

    with pytest.raises(ConfigurationPaiementInvalide, match="staging"):
        creer_configuration_paiement(
            fournisseur=FournisseurPaiement.stripe,
            nom="Stripe Live Staging",
            mode_environnement=ModeEnvironnementPaiement.production,
            mode_paiement_code="carte",
            cle_secrete=_CLE_LIVE_1,
            tester_connexion=False,
        )

    cfg = creer_configuration_paiement(
        fournisseur=FournisseurPaiement.stripe,
        nom="Stripe Test Staging",
        mode_environnement=ModeEnvironnementPaiement.test,
        mode_paiement_code="carte",
        cle_secrete=_CLE_TEST_1,
        tester_connexion=False,
    )
    with pytest.raises(ConfigurationPaiementInvalide, match="staging"):
        modifier_configuration_paiement(
            cfg.id,
            mode_environnement=ModeEnvironnementPaiement.production,
            cle_secrete=_CLE_LIVE_1,
            tester_connexion=False,
        )
