from __future__ import annotations

import hashlib
import hmac
import json
import time
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
from nicegui.testing import User as NiceguiUser
from sqlmodel import select

from ma_receptionniste import db
from ma_receptionniste.administration import creer_hotel_avec_admin
from ma_receptionniste.auth import register_user
from ma_receptionniste.facturation import format_euros
from ma_receptionniste.models import (
    DemandeRemboursement,
    EvenementWebhookPaiement,
    FournisseurPaiement,
    Historique,
    Hotel,
    LienPaiement,
    ModeEnvironnementPaiement,
    NotificationPaiement,
    Reglement,
    RoleNotificationPaiement,
    RouteLienPaiement,
    SourceRemboursement,
    StatutDemandeRemboursement,
    StatutLienPaiement,
    TypeNotificationPaiement,
    TypeOperationPaiement,
    User,
)
from ma_receptionniste.paiements import (
    AccesPaiementAdminRefuse,
    ConfigurationPaiementInvalide,
    ErreurPaiement,
    OperationPSPImpossible,
    annuler_demande_remboursement,
    annuler_lien_paiement,
    capturer_preautorisation,
    creer_configuration_paiement,
    creer_lien_paiement,
    demander_remboursement,
    enregistrer_ecoute_notification_paiement,
    hash_jeton_public,
    liberer_preautorisation,
    lire_lien_paiement,
    lire_lien_paiement_par_uuid,
    lister_demandes_remboursement_en_attente,
    lister_liens_paiement_reservation,
    refuser_demande_remboursement,
    resoudre_hotel_par_jeton,
    routes_publiques,
    service,
    stripe_psp,
    traiter_webhook_psp,
    valider_demande_remboursement,
)
from ma_receptionniste.paiements import configurations as cfg_mod
from ma_receptionniste.saisie import (
    ReglementInvalide,
    ajouter_reglement,
    ajouter_sejour,
    creer_chambre,
    creer_client,
    creer_reservation,
    creer_type_chambre,
    modifier_reglement,
    supprimer_reglement,
)
from ma_receptionniste.tenant import contexte_hotel

_MDP = "PaiementsPhase2!2026"
_CLE_TEST = "sk_test_51PHASE200000000000000000001234"
_CLE_TEST_2 = "sk_test_51PHASE2ALT00000000000000005678"
_WH_SECRET = "whsec_phase2_secret_1234567890abcdef"


def _signer_stripe(payload_brut: bytes, secret: str = _WH_SECRET, *, ts: int | None = None) -> str:
    horodatage = int(time.time()) if ts is None else ts
    charge = f"{horodatage}.".encode() + payload_brut
    sig = hmac.new(secret.encode("utf-8"), charge, hashlib.sha256).hexdigest()
    return f"t={horodatage},v1={sig}"


def _creer_utilisateurs(hotel_id: int, suffixe: str = "a") -> tuple[User, User, User]:
    with db.get_session(hotel_id) as session:
        admin = register_user(
            session,
            f"admin-p2-{suffixe}@hotel-panorama.fr",
            f"Admin P2 {suffixe}",
            _MDP,
            hotel_id=hotel_id,
            est_admin=True,
        )
        rec1 = register_user(
            session,
            f"rec1-p2-{suffixe}@hotel-panorama.fr",
            f"Réception 1 {suffixe}",
            _MDP,
            hotel_id=hotel_id,
            est_admin=False,
        )
        rec2 = register_user(
            session,
            f"rec2-p2-{suffixe}@hotel-panorama.fr",
            f"Réception 2 {suffixe}",
            _MDP,
            hotel_id=hotel_id,
            est_admin=False,
        )
        for u in (admin, rec1, rec2):
            session.refresh(u)
            session.expunge(u)
        return admin, rec1, rec2


def _configurer_hotel_stripe(
    hotel_id: int,
    admin: User,
    monkeypatch: pytest.MonkeyPatch,
    *,
    nom: str = "Stripe Test",
    webhook_secret: str = _WH_SECRET,
) -> tuple[str, int, str]:
    """Crée une config Stripe Test active et retourne (hotel_uuid, config_id, config_uuid)."""
    monkeypatch.setattr(cfg_mod, "current_user", lambda: admin)
    monkeypatch.setenv("APP_PUBLIC_URL", "https://reception.hotel-panorama.fr")
    with contexte_hotel(hotel_id):
        cfg = creer_configuration_paiement(
            fournisseur=FournisseurPaiement.stripe,
            nom=nom,
            mode_environnement=ModeEnvironnementPaiement.test,
            mode_paiement_code="carte",
            cle_secrete=_CLE_TEST,
            webhook_secret=webhook_secret,
            tester_connexion=False,
        )
    with db.get_session_globale() as session_g:
        hotel = session_g.get(Hotel, hotel_id)
        assert hotel is not None
        hotel_uuid = hotel.uuid
    return hotel_uuid, cfg.id, cfg.uuid


def _creer_reservation_avec_sejour(hotel_id: int, suffixe: str = "1") -> int:
    with contexte_hotel(hotel_id):
        type_id = creer_type_chambre(f"Double {suffixe}")
        chambre_id = creer_chambre(f"20{suffixe}", 1, type_chambre_id=type_id)
        client_id = creer_client(
            f"Marie Secrète {suffixe}",
            email=f"marie.secrete.{suffixe}@example.com",
            telephone="0612345678",
        )
        res_id = creer_reservation(client_id)
        ajouter_sejour(res_id, chambre_id, date(2026, 12, 24), date(2026, 12, 26), prix_nuit_centimes=12000)
        return res_id


def test_creation_lecture_annulation_et_expiration_liens(
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin, rec1, _ = _creer_utilisateurs(hotel_defaut_id, "crud")
    _configurer_hotel_stripe(hotel_defaut_id, admin, monkeypatch, nom="Stripe Défaut")
    with contexte_hotel(hotel_defaut_id):
        cfg2 = creer_configuration_paiement(
            fournisseur=FournisseurPaiement.stripe,
            nom="Stripe Caution",
            mode_environnement=ModeEnvironnementPaiement.test,
            mode_paiement_code="carte",
            cle_secrete=_CLE_TEST_2,
            tester_connexion=False,
        )
    res_id = _creer_reservation_avec_sejour(hotel_defaut_id, "1")

    # Validations.
    with pytest.raises(ErreurPaiement, match="strictement positif"):
        creer_lien_paiement(res_id, montant_centimes=0, motif="Acompte", user_id=rec1.id)
    with pytest.raises(ErreurPaiement, match="obligatoire"):
        creer_lien_paiement(res_id, montant_centimes=5000, motif="   ", user_id=rec1.id)
    with pytest.raises(ErreurPaiement, match="postérieure"):
        creer_lien_paiement(
            res_id,
            montant_centimes=5000,
            motif="Passé",
            expire_le=datetime.now(UTC) - timedelta(minutes=5),
            user_id=rec1.id,
        )
    with pytest.raises(ErreurPaiement, match="introuvable"):
        creer_lien_paiement(999999, montant_centimes=5000, motif="Absent", user_id=rec1.id)

    # Création encaissement (config par défaut) et caution (config explicite).
    notifs_recues: list[tuple[int, str]] = []
    enregistrer_ecoute_notification_paiement(lambda hid, n: notifs_recues.append((hid, n.titre)))

    lien_enc = creer_lien_paiement(
        res_id,
        montant_centimes=12000,
        motif="Acompte séjour",
        description_client="2 nuits Noël",
        user_id=rec1.id,
    )
    assert lien_enc.configuration_nom == "Stripe Défaut"
    assert lien_enc.type_operation == TypeOperationPaiement.encaissement
    assert lien_enc.statut == StatutLienPaiement.en_attente
    assert lien_enc.url_publique == f"https://reception.hotel-panorama.fr/p/{lien_enc.jeton_public}"
    assert resoudre_hotel_par_jeton(lien_enc.jeton_public) == hotel_defaut_id

    lien_caution = creer_lien_paiement(
        res_id,
        montant_centimes=30000,
        motif="Caution chambre",
        type_operation=TypeOperationPaiement.preautorisation,
        configuration_paiement_id=cfg2.id,
        user_id=rec1.id,
    )
    assert lien_caution.configuration_nom == "Stripe Caution"
    assert lien_caution.type_operation == TypeOperationPaiement.preautorisation

    # Route globale présente.
    with db.get_session_globale() as session_g:
        route = session_g.get(RouteLienPaiement, hash_jeton_public(lien_enc.jeton_public))
        assert route is not None and route.hotel_id == hotel_defaut_id

    # Lecture par ID, UUID et liste.
    assert lire_lien_paiement(lien_enc.id).uuid == lien_enc.uuid
    assert lire_lien_paiement_par_uuid(lien_enc.uuid).id == lien_enc.id
    assert len(lister_liens_paiement_reservation(res_id)) == 2

    # Historique tracé.
    with db.get_session(hotel_defaut_id) as session:
        historique = session.exec(select(Historique).where(Historique.reservation_id == res_id)).all()
        assert any("Lien de paiement créé" in h.description for h in historique)
        assert any("de caution" in h.description for h in historique)

    # Annulation OK puis double annulation refusée.
    annule = annuler_lien_paiement(lien_enc.id, user_id=rec1.id)
    assert annule.statut == StatutLienPaiement.annule
    assert annule.annule_le is not None
    with pytest.raises(ErreurPaiement, match="Seul un lien en attente"):
        annuler_lien_paiement(lien_enc.id, user_id=rec1.id)

    # Expiration paresseuse.
    with db.get_session(hotel_defaut_id) as session:
        brut = session.get(LienPaiement, lien_caution.id)
        assert brut is not None
        brut.expire_le = datetime.now(UTC) - timedelta(seconds=10)
        session.commit()
    assert lire_lien_paiement(lien_caution.id).statut == StatutLienPaiement.expire
    with pytest.raises(ErreurPaiement, match="expiré"):
        annuler_lien_paiement(lien_caution.id, user_id=rec1.id)


async def test_parcours_public_http_et_reconciliation_idempotente(
    user: NiceguiUser,
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin, rec1, _ = _creer_utilisateurs(hotel_defaut_id, "http")
    hotel_uuid, _, config_uuid = _configurer_hotel_stripe(hotel_defaut_id, admin, monkeypatch)
    res_id = _creer_reservation_avec_sejour(hotel_defaut_id, "2")
    lien = creer_lien_paiement(
        res_id,
        montant_centimes=15000,
        motif="Acompte Noël",
        description_client="2 nuits",
        user_id=rec1.id,
    )

    # 1) Jeton inconnu -> 404 + en-têtes de sécurité.
    r404 = await user.http_client.get("/p/jeton-inexistant-xyz")
    assert r404.status_code == 404
    assert r404.headers.get("cache-control") == "no-store"
    assert r404.headers.get("referrer-policy") == "no-referrer"
    assert "noindex" in (r404.headers.get("x-robots-tag") or "")

    # 2) Page récapitulatif accessible sans auth et sans donnée sensible client.
    r_page = await user.http_client.get(f"/p/{lien.jeton_public}")
    assert r_page.status_code == 200
    assert "no-store" in (r_page.headers.get("cache-control") or "")
    assert "Acompte Noël" in r_page.text
    assert format_euros(15000) in r_page.text
    assert "24/12/2026 – 26/12/2026" in r_page.text
    assert "Mode test" in r_page.text
    assert "marie.secrete" not in r_page.text.lower()
    assert "0612345678" not in r_page.text
    assert "Marie Secrète" not in r_page.text
    assert lire_lien_paiement(lien.id).ouvert_le is not None

    # 3) Mock Stripe Checkout création + récupération session payée.
    appels_stripe: list[str] = []

    def faux_stripe(methode, url, data=None, params=None, **kwargs):
        appels_stripe.append(f"{methode} {url}")
        if methode == "POST" and url.endswith("/checkout/sessions"):
            return httpx.Response(
                200,
                json={
                    "id": "cs_test_pub_1",
                    "url": "https://checkout.stripe.com/c/pay/cs_test_pub_1",
                    "payment_intent": "pi_test_pub_1",
                },
            )
        if methode == "GET" and url.endswith("/checkout/sessions/cs_test_pub_1"):
            return httpx.Response(
                200,
                json={
                    "id": "cs_test_pub_1",
                    "payment_status": "paid",
                    "amount_total": 15000,
                    "payment_intent": {
                        "id": "pi_test_pub_1",
                        "status": "succeeded",
                        "latest_charge": "ch_test_pub_1",
                    },
                },
            )
        return httpx.Response(404, json={"error": {"message": "Not found"}})

    monkeypatch.setattr(stripe_psp.httpx, "request", faux_stripe)

    r_payer = await user.http_client.post(f"/p/{lien.jeton_public}/payer", follow_redirects=False)
    assert r_payer.status_code == 303
    assert r_payer.headers["location"] == "https://checkout.stripe.com/c/pay/cs_test_pub_1"
    lien_en_cours = lire_lien_paiement(lien.id)
    assert lien_en_cours.statut == StatutLienPaiement.en_cours
    assert lien_en_cours.psp_session_id == "cs_test_pub_1"

    # 4) Page annule.
    r_annule = await user.http_client.get(f"/p/{lien.jeton_public}/annule")
    assert r_annule.status_code == 200
    assert "Paiement interrompu" in r_annule.text
    assert f"/p/{lien.jeton_public}" in r_annule.text

    # 5) Retour client avec session_id réconcilie avant le webhook.
    r_retour = await user.http_client.get(f"/p/{lien.jeton_public}/retour?session_id=cs_test_pub_1")
    assert r_retour.status_code == 200
    assert "Paiement confirmé" in r_retour.text
    lien_paye = lire_lien_paiement(lien.id)
    assert lien_paye.statut == StatutLienPaiement.paye
    assert lien_paye.montant_encaisse_centimes == 15000
    assert lien_paye.reglement_id is not None

    # 6) Webhook ultérieur checkout.session.completed ne crée pas de doublon de règlement.
    payload = json.dumps(
        {
            "id": "evt_after_retour_1",
            "type": "checkout.session.completed",
            "data": {
                "object": {
                    "id": "cs_test_pub_1",
                    "payment_intent": "pi_test_pub_1",
                    "payment_status": "paid",
                    "amount_total": 15000,
                    "currency": "eur",
                    "metadata": {"lien_uuid": lien.uuid},
                }
            },
        }
    ).encode("utf-8")
    r_wh = await user.http_client.post(
        f"/webhooks/paiements/stripe/{hotel_uuid}/{config_uuid}",
        content=payload,
        headers={"Stripe-Signature": _signer_stripe(payload)},
    )
    assert r_wh.status_code == 200
    with db.get_session(hotel_defaut_id) as session:
        reglements = session.exec(select(Reglement).where(Reglement.reservation_id == res_id)).all()
        assert len(reglements) == 1
        assert reglements[0].montant_centimes == 15000

    # 7) POST /payer sur un lien déjà payé redirige vers /p/{jeton}.
    r_repay = await user.http_client.post(f"/p/{lien.jeton_public}/payer", follow_redirects=False)
    assert r_repay.status_code == 303
    assert r_repay.headers["location"] == f"/p/{lien.jeton_public}"

    # 8) Rate-limit IP -> 429 avec Retry-After.
    monkeypatch.setattr(routes_publiques, "_LIMITE_REQUETES_PUBLIC_PAR_MINUTE", 2)
    r_q1 = await user.http_client.get(f"/p/{lien.jeton_public}")
    r_q2 = await user.http_client.get(f"/p/{lien.jeton_public}")
    r_q3 = await user.http_client.get(f"/p/{lien.jeton_public}")
    assert r_q1.status_code == 200 or r_q1.status_code == 429
    assert r_q3.status_code == 429
    assert "retry-after" in r_q3.headers
    del r_q2


async def test_webhooks_stripe_idempotence_preauth_et_echec(
    user: NiceguiUser,
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin, rec1, _ = _creer_utilisateurs(hotel_defaut_id, "wh")
    hotel_uuid, _, config_uuid = _configurer_hotel_stripe(hotel_defaut_id, admin, monkeypatch)
    res_id = _creer_reservation_avec_sejour(hotel_defaut_id, "3")
    lien_enc = creer_lien_paiement(res_id, montant_centimes=8000, motif="Solde", user_id=rec1.id)
    lien_pre = creer_lien_paiement(
        res_id,
        montant_centimes=25000,
        motif="Caution",
        type_operation=TypeOperationPaiement.preautorisation,
        user_id=rec1.id,
    )

    url_wh = f"/webhooks/paiements/stripe/{hotel_uuid}/{config_uuid}"

    # Signature invalide -> 400.
    r_bad_sig = await user.http_client.post(url_wh, content=b"{}", headers={"Stripe-Signature": "t=1,v1=bad"})
    assert r_bad_sig.status_code == 400

    # Hôtel / config inconnu -> 404.
    r_404 = await user.http_client.post(
        f"/webhooks/paiements/stripe/inconnu/{config_uuid}",
        content=b"{}",
        headers={"Stripe-Signature": "t=1,v1=bad"},
    )
    assert r_404.status_code == 404

    # Échec paiement -> statut echoue + notification, lien toujours réessayable.
    payload_fail = json.dumps(
        {
            "id": "evt_fail_1",
            "type": "payment_intent.payment_failed",
            "data": {
                "object": {
                    "id": "pi_enc_1",
                    "amount": 8000,
                    "currency": "eur",
                    "metadata": {"lien_uuid": lien_enc.uuid},
                    "last_payment_error": {"message": "Carte refusée"},
                }
            },
        }
    ).encode("utf-8")
    r_fail = await user.http_client.post(
        url_wh, content=payload_fail, headers={"Stripe-Signature": _signer_stripe(payload_fail)}
    )
    assert r_fail.status_code == 200
    assert lire_lien_paiement(lien_enc.id).statut == StatutLienPaiement.echoue
    assert lire_lien_paiement(lien_enc.id).derniere_erreur == "Carte refusée"

    # Encaissement réussi + rejeu même event + payment_intent.succeeded -> 1 seul règlement.
    payload_ok = json.dumps(
        {
            "id": "evt_ok_1",
            "type": "checkout.session.completed",
            "data": {
                "object": {
                    "id": "cs_enc_1",
                    "payment_intent": "pi_enc_1",
                    "payment_status": "paid",
                    "amount_total": 8000,
                    "currency": "eur",
                    "metadata": {"lien_uuid": lien_enc.uuid},
                }
            },
        }
    ).encode("utf-8")
    sig_ok = _signer_stripe(payload_ok)
    r1 = await user.http_client.post(url_wh, content=payload_ok, headers={"Stripe-Signature": sig_ok})
    r2 = await user.http_client.post(url_wh, content=payload_ok, headers={"Stripe-Signature": sig_ok})
    assert r1.status_code == 200 and r1.json()["statut"] == "traite"
    assert r2.status_code == 200 and r2.json()["statut"] == "deja_traite"

    payload_pi = json.dumps(
        {
            "id": "evt_pi_1",
            "type": "payment_intent.succeeded",
            "data": {
                "object": {
                    "id": "pi_enc_1",
                    "latest_charge": "ch_enc_1",
                    "amount_received": 8000,
                    "currency": "eur",
                    "metadata": {"lien_uuid": lien_enc.uuid},
                }
            },
        }
    ).encode("utf-8")
    r3 = await user.http_client.post(
        url_wh, content=payload_pi, headers={"Stripe-Signature": _signer_stripe(payload_pi)}
    )
    assert r3.status_code == 200

    # Pré-autorisation -> autorise + 0 règlement.
    payload_pre = json.dumps(
        {
            "id": "evt_pre_1",
            "type": "payment_intent.amount_capturable_updated",
            "data": {
                "object": {
                    "id": "pi_pre_1",
                    "latest_charge": "ch_pre_1",
                    "amount_capturable": 25000,
                    "currency": "eur",
                    "capture_before": 1768000000,
                    "metadata": {"lien_uuid": lien_pre.uuid},
                }
            },
        }
    ).encode("utf-8")
    r_pre = await user.http_client.post(
        url_wh, content=payload_pre, headers={"Stripe-Signature": _signer_stripe(payload_pre)}
    )
    assert r_pre.status_code == 200
    pre_maj = lire_lien_paiement(lien_pre.id)
    assert pre_maj.statut == StatutLienPaiement.autorise
    assert pre_maj.reglement_id is None
    assert pre_maj.psp_capture_expire_le == datetime.fromtimestamp(1768000000, tz=UTC)

    with db.get_session(hotel_defaut_id) as session:
        reglements = session.exec(select(Reglement).where(Reglement.reservation_id == res_id)).all()
        assert len(reglements) == 1
        assert reglements[0].montant_centimes == 8000
        notifs = session.exec(select(NotificationPaiement)).all()
        types = {n.type_notification for n in notifs}
        assert TypeNotificationPaiement.echec_paiement.value in types
        assert TypeNotificationPaiement.paiement_recu.value in types
        assert TypeNotificationPaiement.preautorisation_recue.value in types


def test_capture_et_liberation_preautorisation_par_receptionniste(
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin, rec1, _ = _creer_utilisateurs(hotel_defaut_id, "cap")
    hotel_uuid, _, config_uuid = _configurer_hotel_stripe(hotel_defaut_id, admin, monkeypatch)
    res_id = _creer_reservation_avec_sejour(hotel_defaut_id, "4")

    lien_cap = creer_lien_paiement(
        res_id,
        montant_centimes=20000,
        motif="Caution capture",
        type_operation=TypeOperationPaiement.preautorisation,
        user_id=rec1.id,
    )
    lien_lib = creer_lien_paiement(
        res_id,
        montant_centimes=15000,
        motif="Caution libération",
        type_operation=TypeOperationPaiement.preautorisation,
        user_id=rec1.id,
    )

    for lien_uuid, pi_id, montant in (
        (lien_cap.uuid, "pi_cap_1", 20000),
        (lien_lib.uuid, "pi_lib_1", 15000),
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
                        "metadata": {"lien_uuid": lien_uuid},
                    }
                },
            }
        ).encode("utf-8")
        traiter_webhook_psp(
            "stripe", hotel_uuid, config_uuid, payload, {"Stripe-Signature": _signer_stripe(payload)}
        )

    def faux_stripe(methode, url, data=None, headers=None, **kwargs):
        if url.endswith("/pi_cap_1/capture"):
            return httpx.Response(
                200,
                json={
                    "id": "pi_cap_1",
                    "latest_charge": "ch_cap_1",
                    "amount_received": int(data["amount_to_capture"]),
                    "status": "succeeded",
                },
            )
        if url.endswith("/pi_lib_1/cancel"):
            return httpx.Response(200, json={"id": "pi_lib_1", "status": "canceled"})
        return httpx.Response(404, json={})

    monkeypatch.setattr(stripe_psp.httpx, "request", faux_stripe)

    # Capture partielle par réceptionniste -> 1 règlement de 7500 centimes.
    cap = capturer_preautorisation(lien_cap.id, montant_centimes=7500, user_id=rec1.id)
    assert cap.statut == StatutLienPaiement.paye
    assert cap.montant_encaisse_centimes == 7500
    assert cap.reglement_id is not None

    # Webhook succeeded ultérieur ne crée pas de second règlement.
    payload_succ = json.dumps(
        {
            "id": "evt_succ_after_cap",
            "type": "payment_intent.succeeded",
            "data": {
                "object": {
                    "id": "pi_cap_1",
                    "latest_charge": "ch_cap_1",
                    "amount_received": 7500,
                    "currency": "eur",
                    "metadata": {"lien_uuid": lien_cap.uuid},
                }
            },
        }
    ).encode("utf-8")
    traiter_webhook_psp(
        "stripe", hotel_uuid, config_uuid, payload_succ, {"Stripe-Signature": _signer_stripe(payload_succ)}
    )

    # Libération par réceptionniste -> statut libere, 0 règlement.
    lib = liberer_preautorisation(lien_lib.id, user_id=rec1.id)
    assert lib.statut == StatutLienPaiement.libere
    assert lib.reglement_id is None

    with db.get_session(hotel_defaut_id) as session:
        reglements = session.exec(select(Reglement).where(Reglement.reservation_id == res_id)).all()
        assert len(reglements) == 1
        assert reglements[0].montant_centimes == 7500


def test_remboursements_maker_checker_et_erreurs_psp(
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin, rec1, rec2 = _creer_utilisateurs(hotel_defaut_id, "remb")
    hotel_uuid, _, config_uuid = _configurer_hotel_stripe(hotel_defaut_id, admin, monkeypatch)
    res_id = _creer_reservation_avec_sejour(hotel_defaut_id, "5")
    lien = creer_lien_paiement(res_id, montant_centimes=10000, motif="Séjour complet", user_id=rec1.id)

    payload_ok = json.dumps(
        {
            "id": "evt_remb_pay",
            "type": "payment_intent.succeeded",
            "data": {
                "object": {
                    "id": "pi_remb_1",
                    "latest_charge": "ch_remb_1",
                    "amount_received": 10000,
                    "currency": "eur",
                    "metadata": {"lien_uuid": lien.uuid},
                }
            },
        }
    ).encode("utf-8")
    traiter_webhook_psp(
        "stripe", hotel_uuid, config_uuid, payload_ok, {"Stripe-Signature": _signer_stripe(payload_ok)}
    )

    appels_refund: list[dict] = []
    forcer_erreur = {"actif": False}

    def faux_stripe(methode, url, data=None, headers=None, **kwargs):
        if url.endswith("/refunds"):
            appels_refund.append({"data": data, "idem": headers.get("Idempotency-Key")})
            if forcer_erreur["actif"]:
                return httpx.Response(500, json={"error": {"message": "Erreur temporaire Stripe"}})
            idx = len(appels_refund)
            return httpx.Response(
                200,
                json={
                    "id": f"re_test_{idx}",
                    "payment_intent": data["payment_intent"],
                    "charge": "ch_remb_1",
                    "amount": int(data["amount"]),
                    "status": "succeeded",
                },
            )
        return httpx.Response(404, json={})

    monkeypatch.setattr(stripe_psp.httpx, "request", faux_stripe)

    # 1) Proposition par réceptionniste -> en attente, 0 appel Stripe, 0 règlement, notif admin.
    d1 = demander_remboursement(lien.id, montant_centimes=4000, motif="Geste commercial", user_id=rec1.id)
    assert d1.statut == StatutDemandeRemboursement.en_attente_validation
    assert appels_refund == []
    assert lire_lien_paiement(lien.id).montant_remboursable_centimes == 6000
    assert len(lister_demandes_remboursement_en_attente()) == 1
    with db.get_session(hotel_defaut_id) as session:
        notif_admin = session.exec(
            select(NotificationPaiement).where(
                NotificationPaiement.type_notification == TypeNotificationPaiement.remboursement_a_valider.value
            )
        ).first()
        assert notif_admin is not None
        assert notif_admin.destinataire_role == RoleNotificationPaiement.admin.value

    # 2) Cumul supérieur au disponible bloqué.
    with pytest.raises(ErreurPaiement, match="solde remboursable"):
        demander_remboursement(lien.id, montant_centimes=7000, motif="Trop", user_id=rec1.id)

    # 3) Réceptionniste bloqué sur validation/refus ; rec2 bloqué sur annulation de d1.
    with pytest.raises(AccesPaiementAdminRefuse):
        valider_demande_remboursement(d1.id, user_id=rec1.id)
    with pytest.raises(AccesPaiementAdminRefuse):
        refuser_demande_remboursement(d1.id, user_id=rec1.id)
    with pytest.raises(AccesPaiementAdminRefuse):
        annuler_demande_remboursement(d1.id, user_id=rec2.id)

    # 4) Refus par admin libère le disponible.
    d_ref = demander_remboursement(lien.id, montant_centimes=3000, motif="Doublon", user_id=rec1.id)
    d_ref_maj = refuser_demande_remboursement(d_ref.id, commentaire="Non justifié", user_id=admin.id)
    assert d_ref_maj.statut == StatutDemandeRemboursement.refusee
    assert lire_lien_paiement(lien.id).montant_remboursable_centimes == 6000

    # 5) Annulation par le proposeur OK.
    d_ann = demander_remboursement(lien.id, montant_centimes=1000, motif="Erreur saisie", user_id=rec1.id)
    assert annuler_demande_remboursement(d_ann.id, user_id=rec1.id).statut == StatutDemandeRemboursement.annulee

    # 6) Validation avec échec PSP -> statut echouee, puis réessai réussi.
    forcer_erreur["actif"] = True
    with pytest.raises(OperationPSPImpossible, match="temporaire"):
        valider_demande_remboursement(d1.id, user_id=admin.id)
    with db.get_session(hotel_defaut_id) as session:
        d1_err = session.get(DemandeRemboursement, d1.id)
        assert d1_err is not None and d1_err.statut == StatutDemandeRemboursement.echouee.value

    forcer_erreur["actif"] = False
    d1_ok = valider_demande_remboursement(d1.id, commentaire="Validé", user_id=admin.id)
    assert d1_ok.statut == StatutDemandeRemboursement.executee
    assert d1_ok.reglement_id is not None
    assert appels_refund[-1]["idem"] == f"refund-{d1.uuid}"
    lien_part = lire_lien_paiement(lien.id)
    assert lien_part.statut == StatutLienPaiement.partiellement_rembourse
    assert lien_part.montant_rembourse_centimes == 4000

    # 7) Webhook charge.refunded portant le même refund_id est idempotent.
    payload_wh_r = json.dumps(
        {
            "id": "evt_wh_same_refund",
            "type": "charge.refunded",
            "data": {
                "object": {
                    "id": "ch_remb_1",
                    "payment_intent": "pi_remb_1",
                    "amount": 10000,
                    "amount_refunded": 4000,
                    "currency": "eur",
                    "refunds": {
                        "data": [{"id": d1_ok.psp_refund_id, "amount": 4000, "status": "succeeded"}]
                    },
                }
            },
        }
    ).encode("utf-8")
    traiter_webhook_psp(
        "stripe", hotel_uuid, config_uuid, payload_wh_r, {"Stripe-Signature": _signer_stripe(payload_wh_r)}
    )
    assert lire_lien_paiement(lien.id).montant_rembourse_centimes == 4000

    # 8) Admin avec forcer_attente_validation=True reste en attente.
    d_force = demander_remboursement(
        lien.id,
        montant_centimes=2000,
        motif="Contrôle manuel",
        user_id=admin.id,
        forcer_attente_validation=True,
    )
    assert d_force.statut == StatutDemandeRemboursement.en_attente_validation
    annuler_demande_remboursement(d_force.id, user_id=admin.id)

    # 9) Exécution directe par admin du solde -> lien passe à rembourse.
    d_direct = demander_remboursement(lien.id, montant_centimes=6000, motif="Annulation totale", user_id=admin.id)
    assert d_direct.statut == StatutDemandeRemboursement.executee
    lien_remb = lire_lien_paiement(lien.id)
    assert lien_remb.statut == StatutLienPaiement.rembourse
    assert lien_remb.montant_rembourse_centimes == 10000
    assert lien_remb.montant_remboursable_centimes == 0

    with db.get_session(hotel_defaut_id) as session:
        reglements = session.exec(
            select(Reglement).where(Reglement.reservation_id == res_id).order_by(Reglement.id)
        ).all()
        assert [r.montant_centimes for r in reglements] == [10000, -4000, -6000]


def test_remboursement_externe_litiges_et_verrouillage_reglements(
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin, rec1, _ = _creer_utilisateurs(hotel_defaut_id, "ext")
    hotel_uuid, _, config_uuid = _configurer_hotel_stripe(hotel_defaut_id, admin, monkeypatch)
    res_id = _creer_reservation_avec_sejour(hotel_defaut_id, "6")
    lien = creer_lien_paiement(res_id, montant_centimes=9000, motif="Nuitée", user_id=rec1.id)

    # Encaissement initial.
    p_pay = json.dumps(
        {
            "id": "evt_ext_pay",
            "type": "payment_intent.succeeded",
            "data": {
                "object": {
                    "id": "pi_ext_1",
                    "latest_charge": "ch_ext_1",
                    "amount_received": 9000,
                    "currency": "eur",
                    "metadata": {"lien_uuid": lien.uuid},
                }
            },
        }
    ).encode("utf-8")
    traiter_webhook_psp("stripe", hotel_uuid, config_uuid, p_pay, {"Stripe-Signature": _signer_stripe(p_pay)})

    # Remboursement externe depuis le dashboard Stripe (rejeu idempotent).
    p_ref = json.dumps(
        {
            "id": "evt_ext_ref_1",
            "type": "charge.refunded",
            "data": {
                "object": {
                    "id": "ch_ext_1",
                    "payment_intent": "pi_ext_1",
                    "amount": 9000,
                    "amount_refunded": 3000,
                    "currency": "eur",
                    "refunds": {
                        "data": [
                            {
                                "id": "re_ext_dash_1",
                                "amount": 3000,
                                "status": "succeeded",
                                "reason": "requested_by_customer",
                            }
                        ]
                    },
                }
            },
        }
    ).encode("utf-8")
    traiter_webhook_psp("stripe", hotel_uuid, config_uuid, p_ref, {"Stripe-Signature": _signer_stripe(p_ref)})
    p_ref_2 = p_ref.replace(b"evt_ext_ref_1", b"evt_ext_ref_2")
    traiter_webhook_psp("stripe", hotel_uuid, config_uuid, p_ref_2, {"Stripe-Signature": _signer_stripe(p_ref_2)})

    lien_maj = lire_lien_paiement(lien.id)
    assert lien_maj.statut == StatutLienPaiement.partiellement_rembourse
    assert lien_maj.montant_rembourse_centimes == 3000
    assert len(lien_maj.demandes_remboursement) == 1
    demande_ext = lien_maj.demandes_remboursement[0]
    assert demande_ext.source == SourceRemboursement.externe_psp
    assert demande_ext.reglement_id is not None

    # Verrouillage saisie.py sur règlement encaissé ET règlement remboursé.
    assert lien_maj.reglement_id is not None
    with db.get_session(hotel_defaut_id) as session:
        regl_enc = session.get(Reglement, lien_maj.reglement_id)
        regl_remb = session.get(Reglement, demande_ext.reglement_id)
        assert regl_enc is not None and regl_remb is not None
        date_enc = regl_enc.date
        date_remb = regl_remb.date

    with pytest.raises(ReglementInvalide, match="paiement en ligne"):
        modifier_reglement(lien_maj.reglement_id, "especes", 5000, date.today(), user_id=admin.id)
    with pytest.raises(ReglementInvalide, match="paiement en ligne"):
        supprimer_reglement(res_id, lien_maj.reglement_id, date_enc, user_id=admin.id)
    with pytest.raises(ReglementInvalide, match="remboursement en ligne"):
        modifier_reglement(demande_ext.reglement_id, "especes", -1000, date.today(), user_id=admin.id)
    with pytest.raises(ReglementInvalide, match="remboursement en ligne"):
        supprimer_reglement(res_id, demande_ext.reglement_id, date_remb, user_id=admin.id)

    # Un règlement manuel reste modifiable et supprimable normalement.
    regl_manuel_id = ajouter_reglement(res_id, "especes", 2000, user_id=rec1.id)
    assert modifier_reglement(regl_manuel_id, "especes", 2500, date.today(), user_id=rec1.id) is True
    with db.get_session(hotel_defaut_id) as session:
        regl_man = session.get(Reglement, regl_manuel_id)
        assert regl_man is not None
        date_man = regl_man.date
    supprimer_reglement(res_id, regl_manuel_id, date_man, user_id=rec1.id)

    # Litige ouvert puis clôturé.
    p_disp_open = json.dumps(
        {
            "id": "evt_disp_1",
            "type": "charge.dispute.created",
            "data": {
                "object": {
                    "charge": "ch_ext_1",
                    "payment_intent": "pi_ext_1",
                    "amount": 6000,
                    "reason": "fraudulent",
                }
            },
        }
    ).encode("utf-8")
    traiter_webhook_psp(
        "stripe", hotel_uuid, config_uuid, p_disp_open, {"Stripe-Signature": _signer_stripe(p_disp_open)}
    )
    assert lire_lien_paiement(lien.id).statut == StatutLienPaiement.conteste

    p_disp_close = json.dumps(
        {
            "id": "evt_disp_2",
            "type": "charge.dispute.closed",
            "data": {
                "object": {
                    "charge": "ch_ext_1",
                    "payment_intent": "pi_ext_1",
                    "amount": 6000,
                    "reason": "won",
                }
            },
        }
    ).encode("utf-8")
    traiter_webhook_psp(
        "stripe", hotel_uuid, config_uuid, p_disp_close, {"Stripe-Signature": _signer_stripe(p_disp_close)}
    )
    with db.get_session(hotel_defaut_id) as session:
        hist = session.exec(select(Historique).where(Historique.reservation_id == res_id)).all()
        assert any("Litige (chargeback) ouvert" in h.description for h in hist)
        assert any("Litige bancaire clôturé" in h.description for h in hist)
        notifs = session.exec(select(NotificationPaiement)).all()
        types = {n.type_notification for n in notifs}
        assert TypeNotificationPaiement.remboursement_externe.value in types
        assert TypeNotificationPaiement.litige_ouvert.value in types
        evts = session.exec(select(EvenementWebhookPaiement)).all()
        assert len(evts) == 5


def test_isolation_cross_tenant_webhooks_et_liens(
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin_a, rec_a, _ = _creer_utilisateurs(hotel_defaut_id, "isoa")
    _hotel_a_uuid, _, config_a_uuid = _configurer_hotel_stripe(hotel_defaut_id, admin_a, monkeypatch)
    res_a = _creer_reservation_avec_sejour(hotel_defaut_id, "7")
    lien_a = creer_lien_paiement(res_a, montant_centimes=5000, motif="Lien A", user_id=rec_a.id)

    creation_b = creer_hotel_avec_admin(
        nom="Hôtel B Paiements",
        slug="hotel-b-paiements",
        admin_email="admin-b-p2@example.com",
        admin_nom="Admin B",
        admin_mot_de_passe=_MDP,
        verifier_droits=False,
    )
    hotel_b = creation_b.hotel.id
    assert hotel_b is not None

    # Webhook utilisant hotel_b.uuid + config_a_uuid -> rejeté (404 / ConfigurationPaiementInvalide).
    with pytest.raises(ConfigurationPaiementInvalide, match="introuvable"):
        traiter_webhook_psp(
            "stripe",
            creation_b.hotel.uuid,
            config_a_uuid,
            b"{}",
            {"Stripe-Signature": "t=1,v1=abc"},
        )

    # Depuis hotel_b, impossible de lire ou annuler lien_a.
    with contexte_hotel(hotel_b):
        assert lire_lien_paiement(lien_a.id) is None
        with pytest.raises(ErreurPaiement, match="introuvable"):
            annuler_lien_paiement(lien_a.id, user_id=creation_b.admin.id)

    # Supprimer warning variable inutilisée sur service si besoin.
    assert service.hash_jeton_public(lien_a.jeton_public) == hash_jeton_public(lien_a.jeton_public)
