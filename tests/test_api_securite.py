from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from nicegui.testing import User as NiceguiUser
from sqlmodel import Session

from ma_receptionniste import api_cles
from ma_receptionniste.administration import creer_hotel_avec_admin
from ma_receptionniste.api import creer_app_api
from ma_receptionniste.api_cles import (
    PREREGLAGES_SCOPES,
    ScopeApi,
    creer_cle_api,
    definir_api_active,
    definir_cle_api_active,
    lister_journal_api,
    revoquer_cle_api,
)
from ma_receptionniste.auth import register_user
from ma_receptionniste.db import get_session
from ma_receptionniste.models import CleApi
from ma_receptionniste.tenant import contexte_hotel

_MDP = "SecuriteApi2026!"


def _preparer_admin_et_api(
    base,
    hotel_id: int,
    monkeypatch: pytest.MonkeyPatch,
    *,
    email: str = "admin.sec@hotel-panorama.fr",
    scopes: list[str] | None = None,
    api_active: bool = True,
):
    with Session(base) as session:
        admin = register_user(session, email, "Admin Sec", _MDP, hotel_id=hotel_id, est_admin=True)
        session.expunge(admin)
    monkeypatch.setattr(api_cles, "current_user", lambda: admin)
    with contexte_hotel(hotel_id):
        if api_active:
            definir_api_active(True, mot_de_passe_admin=_MDP)
        creation = creer_cle_api(
            "Client Externe",
            scopes or [ScopeApi.hotel_read.value],
            mot_de_passe_admin=_MDP,
        )
    return admin, creation


async def test_openapi_et_swagger_accessibles(user: NiceguiUser) -> None:
    docs = await user.http_client.get("/api/v1/docs")
    assert docs.status_code == 200
    assert "SwaggerUIBundle" in docs.text

    redoc = await user.http_client.get("/api/v1/redoc")
    assert redoc.status_code == 200

    schema = await user.http_client.get("/api/v1/openapi.json")
    assert schema.status_code == 200
    donnees = schema.json()
    assert "/moi" in donnees["paths"]
    assert "/login" not in donnees["paths"]
    assert "HTTPBearer" in donnees["components"]["securitySchemes"]


async def test_rejets_authentification_et_autorisation(
    user: NiceguiUser,
    base,
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin, creation = _preparer_admin_et_api(
        base,
        hotel_defaut_id,
        monkeypatch,
        scopes=[ScopeApi.hotel_read.value],
        api_active=False,
    )

    # Sans en-tête Authorization
    r_sans = await user.http_client.get("/api/v1/moi")
    assert r_sans.status_code == 401
    assert r_sans.json()["code"] == "authentification_requise"
    assert r_sans.headers.get("www-authenticate") == "Bearer"

    # Jeton invalide -> 401 uniforme
    r_invalide = await user.http_client.get("/api/v1/moi", headers={"Authorization": "Bearer mr_mauvais"})
    assert r_invalide.status_code == 401
    assert r_invalide.json()["code"] == "cle_api_invalide"

    # Clé valide mais API désactivée sur l'hôtel -> 403 api_desactivee + journalisé
    headers = {"Authorization": f"Bearer {creation.secret}"}
    r_coupee = await user.http_client.get("/api/v1/moi", headers=headers)
    assert r_coupee.status_code == 403
    assert r_coupee.json()["code"] == "api_desactivee"

    # Activation de l'API -> /moi OK, /hotel OK, mais écriture sans scope -> 403 scope_insuffisant
    monkeypatch.setattr(api_cles, "current_user", lambda: admin)
    with contexte_hotel(hotel_defaut_id):
        definir_api_active(True, mot_de_passe_admin=_MDP)

    r_moi = await user.http_client.get("/api/v1/moi", headers=headers)
    assert r_moi.status_code == 200
    assert r_moi.json()["cle"]["nom"] == "Client Externe"
    assert r_moi.headers.get("cache-control") == "no-store"
    assert "x-ratelimit-limit" in r_moi.headers

    r_ecriture = await user.http_client.put(
        "/api/v1/hotel/couleurs-importance/bloquant",
        headers=headers,
        json={"couleur": "#112233"},
    )
    assert r_ecriture.status_code == 403
    assert r_ecriture.json()["code"] == "scope_insuffisant"

    # Clé suspendue -> 401
    with contexte_hotel(hotel_defaut_id):
        definir_cle_api_active(creation.cle.id, False, mot_de_passe_admin=_MDP)
    assert (await user.http_client.get("/api/v1/moi", headers=headers)).status_code == 401

    # Clé réactivée puis expirée -> 401
    with contexte_hotel(hotel_defaut_id):
        definir_cle_api_active(creation.cle.id, True, mot_de_passe_admin=_MDP)
        with get_session(hotel_defaut_id) as session:
            cle = session.get(CleApi, creation.cle.id)
            assert cle is not None
            cle.expire_le = datetime.now(UTC) - timedelta(seconds=10)
            session.add(cle)
            session.commit()
    assert (await user.http_client.get("/api/v1/moi", headers=headers)).status_code == 401

    # Clé révoquée -> 401
    with contexte_hotel(hotel_defaut_id):
        with get_session(hotel_defaut_id) as session:
            cle = session.get(CleApi, creation.cle.id)
            assert cle is not None
            cle.expire_le = None
            session.add(cle)
            session.commit()
        revoquer_cle_api(creation.cle.id, mot_de_passe_admin=_MDP)
    assert (await user.http_client.get("/api/v1/moi", headers=headers)).status_code == 401

    # Vérifier que le journal contient les appels résolus (403 coupée, 200 moi, 403 scope)
    with contexte_hotel(hotel_defaut_id):
        journal = lister_journal_api()
        assert journal.total == 3
        codes = [(e.statut_http, e.code_erreur) for e in journal.items]
        assert (403, "api_desactivee") in codes
        assert (200, None) in codes
        assert (403, "scope_insuffisant") in codes


async def test_rate_limit_par_cle_et_brute_force_ip(
    user: NiceguiUser,
    base,
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, creation = _preparer_admin_et_api(base, hotel_defaut_id, monkeypatch)
    headers = {"Authorization": f"Bearer {creation.secret}"}

    monkeypatch.setenv("API_RATE_LIMIT_PAR_MINUTE", "2")
    assert (await user.http_client.get("/api/v1/moi", headers=headers)).status_code == 200
    r2 = await user.http_client.get("/api/v1/moi", headers=headers)
    assert r2.status_code == 200
    assert r2.headers["X-RateLimit-Remaining"] == "0"

    r3 = await user.http_client.get("/api/v1/moi", headers=headers)
    assert r3.status_code == 429
    assert r3.json()["code"] == "limite_requetes_atteinte"
    assert int(r3.headers["Retry-After"]) >= 1

    # Après 20 échecs d'authentification, l'IP est temporairement bloquée (429)
    for _ in range(20):
        res = await user.http_client.get("/api/v1/moi", headers={"Authorization": "Bearer faux"})
        assert res.status_code == 401
    bloque = await user.http_client.get("/api/v1/moi", headers=headers)
    assert bloque.status_code == 429
    assert bloque.json()["code"] == "trop_de_tentatives"


async def test_isolation_http_entre_hotels(
    user: NiceguiUser,
    base,
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, creation_a = _preparer_admin_et_api(
        base,
        hotel_defaut_id,
        monkeypatch,
        scopes=[ScopeApi.hotel_read.value, ScopeApi.hotel_write.value],
    )
    hotel_b = creer_hotel_avec_admin(
        nom="Hôtel Isolation B",
        slug="hotel-isolation-b",
        admin_email="admin.iso.b@example.com",
        admin_nom="Admin Iso B",
        admin_mot_de_passe=_MDP,
        verifier_droits=False,
    )
    hotel_b_id = hotel_b.hotel.id
    assert hotel_b_id is not None
    monkeypatch.setattr(api_cles, "current_user", lambda: hotel_b.admin)
    with contexte_hotel(hotel_b_id):
        definir_api_active(True, mot_de_passe_admin=_MDP)
        creation_b = creer_cle_api("Clé B", [ScopeApi.hotel_read.value], mot_de_passe_admin=_MDP)

    # Modifier la couleur de A via la clé A
    r_put = await user.http_client.put(
        "/api/v1/hotel/couleurs-importance/bloquant",
        headers={"Authorization": f"Bearer {creation_a.secret}"},
        json={"couleur": "#123456"},
    )
    assert r_put.status_code == 200

    # Lire avec la clé B : l'hôtel B garde sa couleur par défaut et son identité propre
    r_b_hotel = await user.http_client.get(
        "/api/v1/hotel",
        headers={"Authorization": f"Bearer {creation_b.secret}"},
    )
    assert r_b_hotel.status_code == 200
    assert r_b_hotel.json()["slug"] == "hotel-isolation-b"

    r_b_couleurs = await user.http_client.get(
        "/api/v1/hotel/couleurs-importance",
        headers={"Authorization": f"Bearer {creation_b.secret}"},
    )
    assert r_b_couleurs.status_code == 200
    bloquant_b = next(c for c in r_b_couleurs.json() if c["code"] == "bloquant")
    assert bloquant_b["couleur"] != "#123456"


def test_documentation_openapi_et_markdown_completes() -> None:
    spec = creer_app_api().openapi()
    tags_declares = {tag["name"]: tag.get("description", "") for tag in spec.get("tags", [])}
    assert tags_declares
    assert all(desc.strip() for desc in tags_declares.values())

    doc_md = Path("docs/api.md").read_text(encoding="utf-8")
    methodes_http = ("get", "post", "put", "patch", "delete")

    nb_operations = 0
    for chemin, methodes in spec["paths"].items():
        for methode in methodes_http:
            if methode not in methodes:
                continue
            nb_operations += 1
            op = methodes[methode]
            assert op.get("summary", "").strip(), f"Résumé manquant pour {methode.upper()} {chemin}"
            assert op.get("description", "").strip(), f"Description manquante pour {methode.upper()} {chemin}"
            tags_op = op.get("tags", [])
            assert tags_op and set(tags_op) <= tags_declares.keys()
            motif_tableau = f"| `{methode.upper()}` | `/api/v1{chemin}` |"
            assert motif_tableau in doc_md, f"Route absente de docs/api.md : {motif_tableau}"

    assert nb_operations == 112
    for scope in ScopeApi:
        assert f"`{scope.value}`" in doc_md, f"Scope absent de docs/api.md : {scope.value}"
    for prereglage in PREREGLAGES_SCOPES:
        assert f"`{prereglage}`" in doc_md, f"Préréglage absent de docs/api.md : {prereglage}"


@pytest.mark.parametrize("limite", [1, 2])
async def test_concurrence_par_cle(base, hotel_defaut_id: int, monkeypatch: pytest.MonkeyPatch, limite: int) -> None:
    import asyncio

    from fastapi import Depends
    from httpx import ASGITransport, AsyncClient

    from ma_receptionniste.api.dependances import exiger_cle_api

    _, cle = _preparer_admin_et_api(base, hotel_defaut_id, monkeypatch)
    autre = creer_cle_api("Autre", [ScopeApi.hotel_read.value], mot_de_passe_admin=_MDP)
    if limite == 2:
        monkeypatch.delenv("API_MAX_REQUETES_SIMULTANEES", raising=False)
    else:
        monkeypatch.setenv("API_MAX_REQUETES_SIMULTANEES", str(limite))
    api = creer_app_api()
    debut, fin = asyncio.Queue(), asyncio.Event()

    @api.get("/attente", dependencies=[Depends(exiger_cle_api)])
    async def attendre():
        debut.put_nowait(True)
        await fin.wait()

    headers = {"Authorization": f"Bearer {cle.secret}"}
    async with AsyncClient(transport=ASGITransport(app=api), base_url="http://test") as client:
        appels = [asyncio.create_task(client.get("/attente", headers=headers)) for _ in range(limite)]
        try:
            for _ in range(limite):
                await asyncio.wait_for(debut.get(), 5)
            refus = await client.get("/moi", headers=headers)
            assert refus.status_code == 429
            assert refus.json()["code"] == "trop_de_requetes_simultanees"
            assert int(refus.headers["Retry-After"]) >= 1
            assert (await client.get("/moi", headers={"Authorization": f"Bearer {autre.secret}"})).status_code == 200
        finally:
            fin.set()
            await asyncio.gather(*appels)
        assert (await client.get("/reservations", headers=headers)).status_code == 403
        assert (await client.get("/moi", headers=headers)).status_code == 200
