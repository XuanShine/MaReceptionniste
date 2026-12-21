"""Routes HTTP publiques pour les webhooks WhatsApp et route protégée des médias."""

from __future__ import annotations

import logging
import time
from urllib.parse import quote

from fastapi import BackgroundTasks, Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from nicegui import app
from starlette.concurrency import run_in_threadpool

from ma_receptionniste.auth import lire_session
from ma_receptionniste.cache_redis import consommer_quota_fenetre
from ma_receptionniste.tenant import contexte_hotel
from ma_receptionniste.whatsapp.base import (
    MIMES_MEDIA_AFFICHAGE_INLINE,
    ConfigurationWhatsAppInvalide,
    ErreurWhatsApp,
    SignatureWebhookWhatsAppInvalide,
)
from ma_receptionniste.whatsapp.configurations import PREFIXE_ROUTE_WEBHOOK_WHATSAPP
from ma_receptionniste.whatsapp.service import (
    lire_media_message,
    telecharger_et_stocker_media_message,
    traiter_webhook_whatsapp,
    verifier_challenge_webhook,
)

_LOGGER = logging.getLogger(__name__)
_CHEMIN_WEBHOOK = f"{PREFIXE_ROUTE_WEBHOOK_WHATSAPP}{{token}}"
_CHEMIN_MEDIA = "/whatsapp/medias/{message_id}"
_TAILLE_MAX_WEBHOOK_OCTETS = 5 * 1024 * 1024  # 5 Mo (chunks history Coexistence)
_LIMITE_WEBHOOK_PAR_MINUTE = 180


def _ip_client(request: Request) -> str:
    if request.client is not None and request.client.host:
        return request.client.host
    return "inconnue"


def _verifier_rate_limit(request: Request) -> JSONResponse | None:
    autorise, _, reset_epoch = consommer_quota_fenetre(
        f"whatsapp_webhook:{_ip_client(request)}",
        limite=_LIMITE_WEBHOOK_PAR_MINUTE,
        fenetre_secondes=60,
    )
    if autorise:
        return None
    retry_after = max(int(reset_epoch - time.time()), 1)
    return JSONResponse(
        {"detail": "Trop de requêtes webhook."},
        status_code=429,
        headers={"Retry-After": str(retry_after)},
    )


async def challenge_webhook_whatsapp(token: str, request: Request) -> Response:
    limite = _verifier_rate_limit(request)
    if limite is not None:
        return limite
    mode = request.query_params.get("hub.mode")
    verify_token = request.query_params.get("hub.verify_token")
    challenge = request.query_params.get("hub.challenge")
    try:
        reponse_challenge = await run_in_threadpool(
            verifier_challenge_webhook,
            token,
            mode,
            verify_token,
            challenge,
        )
    except ConfigurationWhatsAppInvalide:
        return JSONResponse({"detail": "Webhook introuvable."}, status_code=404)
    except SignatureWebhookWhatsAppInvalide:
        return JSONResponse({"detail": "Vérification webhook refusée."}, status_code=403)
    return PlainTextResponse(reponse_challenge, status_code=200)


async def recevoir_webhook_whatsapp(
    token: str,
    request: Request,
    background_tasks: BackgroundTasks,
) -> JSONResponse:
    limite = _verifier_rate_limit(request)
    if limite is not None:
        return limite

    content_length = request.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > _TAILLE_MAX_WEBHOOK_OCTETS:
                return JSONResponse({"detail": "Corps webhook trop volumineux."}, status_code=413)
        except ValueError:
            pass

    payload_brut = await request.body()
    if len(payload_brut) > _TAILLE_MAX_WEBHOOK_OCTETS:
        return JSONResponse({"detail": "Corps webhook trop volumineux."}, status_code=413)

    headers = dict(request.headers)
    try:
        resultat, medias_a_telecharger = await run_in_threadpool(
            traiter_webhook_whatsapp,
            token,
            payload_brut,
            headers,
        )
    except ConfigurationWhatsAppInvalide:
        return JSONResponse({"detail": "Webhook introuvable."}, status_code=404)
    except SignatureWebhookWhatsAppInvalide as erreur:
        statut = erreur.status_code if erreur.status_code in (400, 401, 403) else 403
        return JSONResponse({"detail": str(erreur)}, status_code=statut)
    except ErreurWhatsApp as erreur:
        return JSONResponse({"detail": str(erreur)}, status_code=400)
    except Exception:
        _LOGGER.exception("Erreur interne lors du traitement d’un webhook WhatsApp")
        return JSONResponse({"detail": "Erreur interne lors du traitement du webhook."}, status_code=500)

    for hotel_id, message_id, media_id in medias_a_telecharger:
        background_tasks.add_task(telecharger_et_stocker_media_message, hotel_id, message_id, media_id)

    return JSONResponse(resultat, status_code=200)


async def telecharger_media_prive(message_id: int) -> Response:
    session = lire_session()
    if session is None or session.verrouillee or session.hotel_id is None:
        return JSONResponse({"detail": "Authentification requise."}, status_code=401)
    try:
        with contexte_hotel(session.hotel_id):
            contenu, mime_type, nom_fichier = await run_in_threadpool(lire_media_message, message_id)
    except ErreurWhatsApp as erreur:
        return JSONResponse({"detail": str(erreur)}, status_code=404)

    mime_propre = (mime_type or "application/octet-stream").split(";", 1)[0].strip().lower()
    disposition = "inline" if mime_propre in MIMES_MEDIA_AFFICHAGE_INLINE else "attachment"
    nom_sur = quote(nom_fichier.replace("\r", "").replace("\n", ""), safe="._-")
    return Response(
        content=contenu,
        media_type=mime_propre,
        headers={
            "Cache-Control": "private, max-age=300",
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": f"{disposition}; filename*=UTF-8''{nom_sur}",
        },
    )


def enregistrer_routes_whatsapp() -> None:
    """Enregistre de manière idempotente les routes webhook et média WhatsApp."""
    chemins_methodes = {
        (getattr(route, "path", None), tuple(sorted(getattr(route, "methods", ()) or ())))
        for route in app.routes
    }
    if (_CHEMIN_WEBHOOK, ("GET",)) not in chemins_methodes:
        app.add_api_route(_CHEMIN_WEBHOOK, challenge_webhook_whatsapp, methods=["GET"])
    if (_CHEMIN_WEBHOOK, ("POST",)) not in chemins_methodes:
        app.add_api_route(_CHEMIN_WEBHOOK, recevoir_webhook_whatsapp, methods=["POST"])
    if (_CHEMIN_MEDIA, ("GET",)) not in chemins_methodes:
        app.add_api_route(_CHEMIN_MEDIA, telecharger_media_prive, methods=["GET"])
