from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from cryptography.fernet import Fernet
from nicegui.testing import User as NiceguiUser

import ma_receptionniste
from ma_receptionniste import cache_redis, facturation_odt
from ma_receptionniste.cache_redis import (
    arreter_ecoute_redis,
    demarrer_ecoute_redis,
    enregistrer_echec_tentatives,
    enregistrer_ecoute_desactivation,
    est_bloque_tentatives,
    lire_apercu_pdf,
    publier_desactivation_compte,
    reinitialiser_cache_tests,
    reinitialiser_tentatives,
    sante_redis,
    stocker_apercu_pdf,
    verrou_distribue,
)
from ma_receptionniste.facturation import PdfIndisponible
from ma_receptionniste.facturation_odt import convertir_pdf, sante_gotenberg
from ma_receptionniste.facturation_pdf import modele_odt_origine
from ma_receptionniste.models import TypeDocument
from ma_receptionniste.stockage import ErreurStockage, StockageS3, obtenir_stockage

_S3_ENDPOINT = "http://127.0.0.1:3900"
_S3_BUCKET = "ma-receptionniste"
_S3_KEY = "GK000000000000000000000001"
_S3_SECRET = "0000000000000000000000000000000000000000000000000000000000000001"
_S3_REGION = "garage"
_GOTENBERG_URL = "http://127.0.0.1:3000"
_REDIS_URL_TEST = "redis://:dev-redis@127.0.0.1:6379/1"


def test_garage_s3_ecriture_lecture_existence_suppression() -> None:
    s3 = StockageS3(
        endpoint_url=_S3_ENDPOINT,
        bucket=_S3_BUCKET,
        access_key_id=_S3_KEY,
        secret_access_key=_S3_SECRET,
        region=_S3_REGION,
    )
    assert s3.sante() is True

    cle = f"tests/integration/{uuid4().hex}/facture.pdf"
    payload = b"%PDF-1.4\n%Garage-S3-Test\n%%EOF"
    try:
        assert s3.existe(cle) is False
        assert s3.lire(cle) is None

        s3.ecrire(cle, payload, content_type="application/pdf")
        assert s3.existe(cle) is True
        assert s3.lire(cle) == payload

        s3.supprimer(cle)
        assert s3.existe(cle) is False
        assert s3.lire(cle) is None
    finally:
        s3.supprimer(cle)


def test_gotenberg_conversion_live_et_erreurs_reseau(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GOTENBERG_URL", _GOTENBERG_URL)
    assert sante_gotenberg() is True

    modele = modele_odt_origine(TypeDocument.facture)
    pdf_genere = convertir_pdf(modele, tmp_path / "live")
    assert pdf_genere.exists()
    contenu = pdf_genere.read_bytes()
    assert contenu.startswith(b"%PDF-")

    def simuler_timeout(*args, **kwargs):
        raise httpx.TimeoutException("Délai dépassé Gotenberg")

    monkeypatch.setattr(facturation_odt.httpx, "post", simuler_timeout)
    with pytest.raises(PdfIndisponible, match="délai"):
        convertir_pdf(modele, tmp_path / "timeout")

    def simuler_erreur_500(*args, **kwargs):
        return httpx.Response(500, content=b"Erreur interne")

    monkeypatch.setattr(facturation_odt.httpx, "post", simuler_erreur_500)
    with pytest.raises(PdfIndisponible, match="échoué"):
        convertir_pdf(modele, tmp_path / "erreur500")


async def test_redis_live_verrou_ratelimit_apercu_et_pubsub(monkeypatch: pytest.MonkeyPatch) -> None:
    prefixe = f"mrtest:{uuid4().hex}:"
    monkeypatch.setenv("REDIS_URL", _REDIS_URL_TEST)
    monkeypatch.setenv("REDIS_KEY_PREFIX", prefixe)

    recus: list[tuple[int | None, int]] = []
    recu_autre_instance = asyncio.Event()
    boucle = asyncio.get_running_loop()

    def sur_desactivation(hotel_id: int | None, user_id: int) -> None:
        recus.append((hotel_id, user_id))
        if hotel_id == 2 and user_id == 84:
            boucle.call_soon_threadsafe(recu_autre_instance.set)

    try:
        assert sante_redis() is True

        # 1. Verrou distribué sous contention entre deux threads.
        verrou_pris = threading.Event()
        liberer_verrou = threading.Event()
        erreurs_t1: list[BaseException] = []

        def tache_detenteur() -> None:
            try:
                with verrou_distribue("facture:res:1", ttl_secondes=5, attente_max=2.0):
                    verrou_pris.set()
                    liberer_verrou.wait(timeout=3.0)
            except BaseException as exc:  # pragma: no cover
                erreurs_t1.append(exc)

        thread = threading.Thread(target=tache_detenteur, daemon=True)
        thread.start()
        assert verrou_pris.wait(timeout=2.0)

        with pytest.raises(TimeoutError):
            with verrou_distribue("facture:res:1", ttl_secondes=5, attente_max=0.15):
                pass

        liberer_verrou.set()
        thread.join(timeout=2.0)
        assert not erreurs_t1
        with verrou_distribue("facture:res:1", ttl_secondes=5, attente_max=1.0):
            pass

        # 2. Limitation de tentatives (rate limit).
        cles_rl = ["ip:127.0.0.1", "compte:test"]
        reinitialiser_tentatives(cles_rl)
        assert est_bloque_tentatives(cles_rl, limite=3) is False
        for _ in range(3):
            enregistrer_echec_tentatives(cles_rl, duree_blocage=30.0)
        assert est_bloque_tentatives(cles_rl, limite=3) is True
        reinitialiser_tentatives(cles_rl)
        assert est_bloque_tentatives(cles_rl, limite=3) is False

        # 3. Token d'aperçu PDF lié à (user_id, hotel_id) + expiration TTL.
        payload = b"%PDF-1.4\n%apercu-redis\n%%EOF"
        token = stocker_apercu_pdf(payload, user_id=10, hotel_id=1, ttl_secondes=1)
        assert lire_apercu_pdf(token, user_id=99, hotel_id=1) is None
        assert lire_apercu_pdf(token, user_id=10, hotel_id=2) is None
        assert lire_apercu_pdf(token, user_id=10, hotel_id=1) == payload
        await asyncio.sleep(1.25)
        assert lire_apercu_pdf(token, user_id=10, hotel_id=1) is None

        # 4. Pub/Sub désactivation compte (locale + message d'une autre instance Redis).
        enregistrer_ecoute_desactivation(sur_desactivation)
        demarrer_ecoute_redis()
        await asyncio.sleep(0.2)

        publier_desactivation_compte(1, 42)
        assert (1, 42) in recus

        client_sync = cache_redis._client_texte()
        assert client_sync is not None
        client_sync.publish(
            f"{prefixe}comptes:desactive",
            json.dumps({"instance": "autre-worker", "hotel_id": 2, "user_id": 84}),
        )
        await asyncio.wait_for(recu_autre_instance.wait(), timeout=3.0)
        assert (2, 84) in recus
    finally:
        if sur_desactivation in cache_redis._ABONNES_DESACTIVATION:
            cache_redis._ABONNES_DESACTIVATION.remove(sur_desactivation)
        await arreter_ecoute_redis()
        reinitialiser_cache_tests()


async def test_sondes_healthz_et_readyz(user: NiceguiUser, monkeypatch: pytest.MonkeyPatch) -> None:
    rep_healthz = await user.http_client.get("/healthz")
    assert rep_healthz.status_code == 200
    assert rep_healthz.json() == {"status": "ok"}

    # Sonde /readyz contre les vrais services Docker de dev (PG, Redis, Garage S3, Gotenberg),
    # puis avec Gotenberg indisponible -> 503 degraded.
    monkeypatch.setenv("REDIS_URL", _REDIS_URL_TEST)
    monkeypatch.setenv("GOTENBERG_URL", _GOTENBERG_URL)
    monkeypatch.setenv("S3_ENDPOINT_URL", _S3_ENDPOINT)
    monkeypatch.setenv("S3_BUCKET", _S3_BUCKET)
    monkeypatch.setenv("S3_ACCESS_KEY_ID", _S3_KEY)
    monkeypatch.setenv("S3_SECRET_ACCESS_KEY", _S3_SECRET)
    monkeypatch.setenv("S3_REGION", _S3_REGION)
    try:
        rep_live = await user.http_client.get("/readyz")
        assert rep_live.status_code == 200
        donnees_live = rep_live.json()
        assert donnees_live["status"] == "ok"
        assert donnees_live["services"] == {"postgres": True, "redis": True, "s3": True, "gotenberg": True}

        monkeypatch.setenv("GOTENBERG_URL", "http://127.0.0.1:1")
        rep_degrade = await user.http_client.get("/readyz")
        assert rep_degrade.status_code == 503
        assert rep_degrade.json() == {
            "status": "degraded",
            "services": {"postgres": True, "redis": True, "s3": True, "gotenberg": False},
        }
    finally:
        reinitialiser_cache_tests()


def test_valider_configuration_production(monkeypatch: pytest.MonkeyPatch) -> None:
    # Hors prod/staging, aucune exception.
    monkeypatch.setenv("APP_ENV", "test")
    ma_receptionniste.valider_configuration_production()

    # En prod et staging avec secrets par défaut / variables manquantes -> RuntimeError.
    for env in ("prod", "staging"):
        monkeypatch.setenv("APP_ENV", env)
        monkeypatch.setenv("STORAGE_SECRET", "dev-secret-a-changer-en-production")
        monkeypatch.setenv("PIN_SECRET", "court")
        monkeypatch.delenv("DATA_ENCRYPTION_KEY", raising=False)
        monkeypatch.delenv("REDIS_URL", raising=False)
        monkeypatch.delenv("S3_ENDPOINT_URL", raising=False)
        with pytest.raises(RuntimeError, match="Configuration de production invalide"):
            ma_receptionniste.valider_configuration_production()

    # En staging, STORAGE_SECRET et PIN_SECRET identiques -> refusé.
    monkeypatch.setenv("APP_ENV", "staging")
    secret_commun = "c" * 48
    monkeypatch.setenv("STORAGE_SECRET", secret_commun)
    monkeypatch.setenv("PIN_SECRET", secret_commun)
    monkeypatch.setenv("DATA_ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://app_runtime:secret@postgres:5432/ma_receptionniste")
    monkeypatch.setenv("REDIS_URL", _REDIS_URL_TEST)
    monkeypatch.setenv("S3_ENDPOINT_URL", _S3_ENDPOINT)
    monkeypatch.setenv("S3_BUCKET", _S3_BUCKET)
    monkeypatch.setenv("S3_ACCESS_KEY_ID", _S3_KEY)
    monkeypatch.setenv("S3_SECRET_ACCESS_KEY", _S3_SECRET)
    with pytest.raises(RuntimeError, match="STORAGE_SECRET et PIN_SECRET doivent être différents"):
        ma_receptionniste.valider_configuration_production()

    # En prod et staging avec toutes les variables conformes -> OK (SMTP optionnel).
    monkeypatch.setenv("STORAGE_SECRET", "a" * 48)
    monkeypatch.setenv("PIN_SECRET", "b" * 48)
    for env in ("prod", "staging"):
        monkeypatch.setenv("APP_ENV", env)
        ma_receptionniste.valider_configuration_production()

    # Si SMTP_HOST est défini en prod/staging, la configuration SMTP doit être valide et sécurisée.
    monkeypatch.setenv("APP_ENV", "prod")
    monkeypatch.setenv("SMTP_HOST", "smtp.example.com")
    monkeypatch.delenv("SMTP_FROM", raising=False)
    with pytest.raises(RuntimeError, match="SMTP_FROM"):
        ma_receptionniste.valider_configuration_production()

    monkeypatch.setenv("SMTP_FROM", "ne-pas-repondre@example.com")
    monkeypatch.setenv("APP_DOMAIN", "hotelbonjour.hotelgrasse.fr")
    monkeypatch.setenv("SMTP_SECURITY", "none")
    with pytest.raises(RuntimeError, match="SMTP_SECURITY=none est interdit"):
        ma_receptionniste.valider_configuration_production()

    monkeypatch.setenv("SMTP_SECURITY", "starttls")
    monkeypatch.setenv("SMTP_USER", "user@example.com")
    monkeypatch.setenv("SMTP_PASSWORD", "secret-smtp")
    ma_receptionniste.valider_configuration_production()

    # MICROSOFT_OAUTH_CLIENT_ID sans MICROSOFT_OAUTH_CLIENT_SECRET -> refusé.
    monkeypatch.setenv("MICROSOFT_OAUTH_CLIENT_ID", "ms-client-id")
    monkeypatch.delenv("MICROSOFT_OAUTH_CLIENT_SECRET", raising=False)
    with pytest.raises(RuntimeError, match="MICROSOFT_OAUTH_CLIENT_SECRET"):
        ma_receptionniste.valider_configuration_production()

    monkeypatch.setenv("MICROSOFT_OAUTH_CLIENT_SECRET", "ms-client-secret")
    ma_receptionniste.valider_configuration_production()

    # En staging, S3 est obligatoire (pas de repli sur disque local).
    monkeypatch.setenv("APP_ENV", "staging")
    monkeypatch.delenv("S3_ENDPOINT_URL", raising=False)
    with pytest.raises(ErreurStockage, match="S3_ENDPOINT_URL est obligatoire"):
        obtenir_stockage()


async def test_entete_robots_noindex_hors_production(user: NiceguiUser, monkeypatch: pytest.MonkeyPatch) -> None:
    for env in ("test", "staging"):
        monkeypatch.setenv("APP_ENV", env)
        rep = await user.http_client.get("/login")
        assert rep.status_code == 200
        assert rep.headers.get("X-Robots-Tag") == "noindex, nofollow"

    monkeypatch.setenv("APP_ENV", "prod")
    rep_prod = await user.http_client.get("/login")
    assert rep_prod.status_code == 200
    assert "x-robots-tag" not in rep_prod.headers
