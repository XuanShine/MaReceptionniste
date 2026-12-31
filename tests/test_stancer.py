"""Tests unitaires du client HTTP Stancer v2."""

from __future__ import annotations

import base64
import json
from typing import Any

import httpx
import pytest

from ma_receptionniste.models import ModeEnvironnementPaiement
from ma_receptionniste.stancer import (
    URL_API_STANCER,
    CarteStancer,
    CleStancerRefusee,
    ClientStancer,
    DoublonStancer,
    ErreurStancer,
    IdentiteStancer,
    IntentStancer,
    PaiementStancer,
    RefusStancer,
    RemboursementStancer,
    StancerInjoignable,
    mode_de_cle,
)

_CLE_TEST = "stest_0123456789abcdefABCDEF012345"
_CLE_PROD = "sprod_0123456789abcdefABCDEF012345"
_CUST_ID = "cust_1234567890abcdefABCDEF12"
_CARD_ID = "card_1234567890abcdefABCDEF12"
_PI_ID = "pi_1234567890abcdefABCDEF12"


def _transport(handler) -> httpx.MockTransport:
    return httpx.MockTransport(handler)


def _decoder_basic_auth(requete: httpx.Request) -> tuple[str, str]:
    entete = requete.headers.get("Authorization", "")
    assert entete.startswith("Basic ")
    brut = base64.b64decode(entete.removeprefix("Basic ")).decode("utf-8")
    utilisateur, mot_de_passe = brut.split(":", 1)
    return utilisateur, mot_de_passe


def test_mode_de_cle_valides_et_invalides() -> None:
    assert mode_de_cle(_CLE_TEST) == ModeEnvironnementPaiement.test
    assert mode_de_cle(_CLE_PROD) == ModeEnvironnementPaiement.production

    for cle_publique in ("ptest_abc123", "pprod_abc123"):
        with pytest.raises(ErreurStancer, match="Saisissez la clé secrète, pas la clé publique."):
            mode_de_cle(cle_publique)

    for mauvaise in ("", "sk_test_abc", "stest_", "sprod_", "autre"):
        with pytest.raises(ErreurStancer, match="doit commencer par stest_ ou sprod_"):
            mode_de_cle(mauvaise)

    for caracteres in (" stest_abc", "stest_abc ", "stest_a b", "stest_a\nb", "stest_a\x00b"):
        with pytest.raises(ErreurStancer, match="caractères invalides"):
            mode_de_cle(caracteres)


def test_garde_fou_cle_reelle_hors_production(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "test")
    with pytest.raises(ErreurStancer, match="Une clé Stancer réelle n'est utilisable qu'en production."):
        ClientStancer(_CLE_PROD)

    monkeypatch.setenv("APP_ENV", "staging")
    with pytest.raises(ErreurStancer, match="Une clé Stancer réelle n'est utilisable qu'en production."):
        ClientStancer(_CLE_PROD)

    monkeypatch.setenv("APP_ENV", "prod")
    with ClientStancer(_CLE_PROD, transport=_transport(lambda req: httpx.Response(200, json={}))) as client:
        assert repr(client) == "ClientStancer(mode='production')"
        assert _CLE_PROD not in repr(client)


def test_ping_et_auth_basic() -> None:
    appels: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        appels.append(req)
        return httpx.Response(
            200,
            json={"mode": "test", "company": "comp_123", "account": "acct_456"},
        )

    with ClientStancer(_CLE_TEST, transport=_transport(handler)) as client:
        assert _CLE_TEST not in repr(client)
        assert client._http.follow_redirects is False
        assert client._http.timeout.read == 20.0
        identite = client.ping()

    assert identite == IdentiteStancer(mode=ModeEnvironnementPaiement.test, compte="acct_456")
    assert len(appels) == 1
    assert str(appels[0].url) == f"{URL_API_STANCER}/ping"
    assert appels[0].method == "GET"
    assert _decoder_basic_auth(appels[0]) == (_CLE_TEST, "")


def test_ping_mode_live_en_production(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "prod")
    transport = _transport(lambda req: httpx.Response(200, json={"mode": "live", "account": "acct_live"}))
    with ClientStancer(_CLE_PROD, transport=transport) as client:
        assert client.ping() == IdentiteStancer(mode=ModeEnvironnementPaiement.production, compte="acct_live")


def test_creer_client_et_creer_page_paiement_montant_zero() -> None:
    corps_recus: list[tuple[str, str, dict[str, Any]]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        payload = json.loads(req.content.decode("utf-8"))
        corps_recus.append((req.method, req.url.path, payload))
        if req.url.path.endswith("/customers/"):
            return httpx.Response(200, json={"id": _CUST_ID})
        return httpx.Response(
            200,
            json={
                "id": _PI_ID,
                "status": "require_payment_method",
                "url": "https://payment.stancer.com/pi_test",
                "card": None,
                "payment": None,
                "amount": 0,
                "unique_id": payload["unique_id"],
            },
        )

    with ClientStancer(_CLE_TEST, transport=_transport(handler)) as client:
        cust = client.creer_client("  Hôtel Panorama  ", "  contact@hotel.fr  ")
        intent = client.creer_page_paiement(
            montant_centimes=0,
            client_id=cust,
            unique_id="abo-carte-1",
            description="Enregistrement carte",
            url_retour="https://app.exemple.fr/abonnement/retour",
        )

    assert cust == _CUST_ID
    assert intent == IntentStancer(
        id=_PI_ID,
        statut="require_payment_method",
        montant_centimes=0,
        url="https://payment.stancer.com/pi_test",
        carte_id=None,
        paiement_id=None,
    )
    assert corps_recus[0] == ("POST", "/v2/customers/", {"name": "Hôtel Panorama", "email": "contact@hotel.fr"})
    assert corps_recus[1] == (
        "POST",
        "/v2/payment_intents/",
        {
            "amount": 0,
            "currency": "eur",
            "customer": _CUST_ID,
            "unique_id": "abo-carte-1",
            "description": "Enregistrement carte",
            "return_url": "https://app.exemple.fr/abonnement/retour",
            "methods_allowed": ["card"],
            "threeds": "required",
            "capture": True,
        },
    )


def test_debiter_carte_reussi_et_refuse_puis_lecture_paiements() -> None:
    appels: list[tuple[str, str, dict[str, Any] | None]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        payload = json.loads(req.content.decode("utf-8")) if req.content else None
        appels.append((req.method, req.url.path, payload))
        if req.method == "POST" and req.url.path.endswith("/payment_intents/"):
            if payload["unique_id"] == "ok-1":
                return httpx.Response(
                    200,
                    json={
                        "id": _PI_ID,
                        "status": "captured",
                        "amount": 4800,
                        "url": None,
                        "card": _CARD_ID,
                        "payment": "paym_0001",
                    },
                )
            return httpx.Response(
                200,
                json={
                    "id": _PI_ID,
                    "status": "require_authentication",
                    "amount": 4800,
                    "url": "https://payment.stancer.com/retry",
                    "card": _CARD_ID,
                    "payment": None,
                },
            )
        if req.url.path.endswith(f"/payment_intents/{_PI_ID}/payments"):
            return httpx.Response(
                200,
                json={
                    "payments": [
                        {"id": "paym_0001", "status": "refused", "response": "51"},
                        {"id": "paym_0002", "status": "to_capture", "response": "00"},
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                "id": _PI_ID,
                "status": "captured",
                "amount": 4800,
                "url": "https://payment.stancer.com/retry",
                "card": _CARD_ID,
                "payment": "paym_0002",
            },
        )

    with ClientStancer(_CLE_TEST, transport=_transport(handler)) as client:
        reussi = client.debiter_carte(
            montant_centimes=4800,
            client_id=_CUST_ID,
            carte_id=_CARD_ID,
            unique_id="ok-1",
            description="Mensualité janvier",
        )
        refuse = client.debiter_carte(
            montant_centimes=4800,
            client_id=_CUST_ID,
            carte_id=_CARD_ID,
            unique_id="ko-1",
            description="Mensualité février",
            url_retour="https://app.example/abonnement",
        )
        paiements = client.lire_paiements(_PI_ID)
        relu = client.lire_intent(_PI_ID)

    assert reussi.statut == "captured"
    assert reussi.paiement_id == "paym_0001"
    assert refuse.statut == "require_authentication"
    assert refuse.url == "https://payment.stancer.com/retry"
    assert appels[0][2]["threeds"] == "none"
    assert appels[0][2]["methods_allowed"] == ["card"]
    assert "return_url" not in appels[0][2]
    assert appels[1][2]["return_url"] == "https://app.example/abonnement"
    assert paiements == [
        PaiementStancer(id="paym_0001", statut="refused", code_reponse="51"),
        PaiementStancer(id="paym_0002", statut="to_capture", code_reponse="00"),
    ]
    assert relu.paiement_id == "paym_0002"


def test_annuler_rembourser_lire_remboursements_et_lire_carte() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "DELETE" and req.url.path == f"/v2/payment_intents/{_PI_ID}":
            return httpx.Response(200, json={"id": _PI_ID, "status": "canceled", "amount": 5000})
        if req.method == "POST" and req.url.path == f"/v2/payment_intents/{_PI_ID}/refund":
            payload = json.loads(req.content.decode("utf-8"))
            return httpx.Response(
                200,
                json={"id": "refd_0001", "amount": payload["amount"], "status": "payment_canceled"},
            )
        if req.method == "GET" and req.url.path == f"/v2/payment_intents/{_PI_ID}/refunds":
            return httpx.Response(
                200,
                json={"refunds": [{"id": "refd_0001", "amount": 6000, "status": "payment_canceled"}]},
            )
        if req.method == "GET" and req.url.path == f"/v2/cards/{_CARD_ID}":
            return httpx.Response(
                200,
                json={"id": _CARD_ID, "last4": "4242", "exp_month": 12, "exp_year": 2030, "brand": "visa"},
            )
        raise AssertionError(f"Requête inattendue : {req.method} {req.url}")

    with ClientStancer(_CLE_TEST, transport=_transport(handler)) as client:
        annule = client.annuler_intent(_PI_ID)
        remb = client.rembourser(_PI_ID, 6000)
        rembs = client.lire_remboursements(_PI_ID)
        carte = client.lire_carte(_CARD_ID)

    assert annule.statut == "canceled"
    assert remb == RemboursementStancer(id="refd_0001", montant_centimes=6000, statut="payment_canceled")
    assert rembs == [remb]
    assert carte == CarteStancer(id=_CARD_ID, derniers_chiffres="4242", mois=12, annee=2030)


def test_erreurs_stancer_et_absence_cle_dans_messages() -> None:
    # 401 -> CleStancerRefusee, sans la clé
    with ClientStancer(
        _CLE_TEST,
        transport=_transport(lambda req: httpx.Response(401, json={"error": f"Invalid token {_CLE_TEST}"})),
    ) as client:
        with pytest.raises(CleStancerRefusee) as err_401:
            client.ping()
        assert _CLE_TEST not in str(err_401.value)

    # 403 -> CleStancerRefusee
    with ClientStancer(
        _CLE_TEST,
        transport=_transport(lambda req: httpx.Response(403, json={"error": "Forbidden"})),
    ) as client:
        with pytest.raises(CleStancerRefusee):
            client.ping()

    # 409 duplicate unique_id -> DoublonStancer avec intent_id
    corps_doublon = {
        "error": {
            "message": {
                "error": "Payment intent already exists, duplicate unique_id",
                "unique_id": "dup-1",
                "id": _PI_ID,
            }
        }
    }
    with ClientStancer(_CLE_TEST, transport=_transport(lambda req: httpx.Response(409, json=corps_doublon))) as client:
        with pytest.raises(DoublonStancer) as err_dup:
            client.creer_page_paiement(
                montant_centimes=0,
                client_id=_CUST_ID,
                unique_id="dup-1",
                description="test",
                url_retour="https://exemple.fr",
            )
        assert err_dup.value.intent_id == _PI_ID

    # 409 non-editable sur DELETE -> RefusStancer(409)
    with ClientStancer(
        _CLE_TEST,
        transport=_transport(lambda req: httpx.Response(409, json={"error": f"{_PI_ID} is no more editable"})),
    ) as client:
        with pytest.raises(RefusStancer) as err_409:
            client.annuler_intent(_PI_ID)
        assert err_409.value.code_http == 409

    # 409 second remboursement -> RefusStancer(409)
    with ClientStancer(
        _CLE_TEST,
        transport=_transport(lambda req: httpx.Response(409, json={"error": "Payment was not honored"})),
    ) as client:
        with pytest.raises(RefusStancer) as err_remb:
            client.rembourser(_PI_ID, 5000)
        assert err_remb.value.code_http == 409

    # 404 carte inconnue -> RefusStancer(404)
    with ClientStancer(
        _CLE_TEST,
        transport=_transport(lambda req: httpx.Response(404, json={"error": f"Card `{_CARD_ID}` not found"})),
    ) as client:
        with pytest.raises(RefusStancer) as err_404:
            client.lire_carte(_CARD_ID)
        assert err_404.value.code_http == 404

    # 500, 429, 302 -> StancerInjoignable
    for statut in (500, 503, 429, 302):
        with ClientStancer(_CLE_TEST, transport=_transport(lambda req, s=statut: httpx.Response(s))) as client:
            with pytest.raises(StancerInjoignable):
                client.ping()

    # Erreur réseau / délai contenant la clé -> StancerInjoignable sans fuite
    def panne_reseau(req: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout(f"timeout avec {_CLE_TEST}", request=req)

    with ClientStancer(_CLE_TEST, transport=_transport(panne_reseau)) as client:
        with pytest.raises(StancerInjoignable) as err_net:
            client.ping()
        assert _CLE_TEST not in str(err_net.value)

    # 200 corps illisible ou incomplet -> StancerInjoignable
    with ClientStancer(_CLE_TEST, transport=_transport(lambda req: httpx.Response(200, text="pas du json"))) as client:
        with pytest.raises(StancerInjoignable):
            client.ping()

    with ClientStancer(
        _CLE_TEST,
        transport=_transport(lambda req: httpx.Response(200, json={"mode": "test"})),
    ) as client:
        with pytest.raises(StancerInjoignable):
            client.ping()


def test_validation_format_identifiants_avant_appel_http() -> None:
    def interdit(req: httpx.Request) -> httpx.Response:
        raise AssertionError("Aucun appel HTTP ne doit être fait avec un identifiant invalide.")

    with ClientStancer(_CLE_TEST, transport=_transport(interdit)) as client:
        for mauvais_pi in ("pi_court", "card_1234567890abcdefABCDEF12", "pi_../etc/passwd", ""):
            with pytest.raises(ErreurStancer):
                client.lire_intent(mauvais_pi)
            with pytest.raises(ErreurStancer):
                client.lire_paiements(mauvais_pi)
            with pytest.raises(ErreurStancer):
                client.annuler_intent(mauvais_pi)
            with pytest.raises(ErreurStancer):
                client.rembourser(mauvais_pi, 100)
            with pytest.raises(ErreurStancer):
                client.lire_remboursements(mauvais_pi)

        for mauvaise_carte in ("card_court", "pi_1234567890abcdefABCDEF12", "card_1234567890abcdefABCDEF12/x"):
            with pytest.raises(ErreurStancer):
                client.lire_carte(mauvaise_carte)

        with pytest.raises(ErreurStancer):
            client.creer_page_paiement(
                montant_centimes=-1,
                client_id=_CUST_ID,
                unique_id="u1",
                description="d",
                url_retour="https://exemple.fr",
            )
        with pytest.raises(ErreurStancer):
            client.debiter_carte(
                montant_centimes=0,
                client_id=_CUST_ID,
                carte_id=_CARD_ID,
                unique_id="u1",
                description="d",
            )
