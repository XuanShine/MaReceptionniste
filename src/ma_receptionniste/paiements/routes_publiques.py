"""Routes HTTP publiques pour le parcours client (/p/<jeton>) et les webhooks PSP."""

from __future__ import annotations

import html
import logging
import time
from urllib.parse import quote

from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from nicegui import app
from starlette.concurrency import run_in_threadpool

from ma_receptionniste.cache_redis import consommer_quota_fenetre
from ma_receptionniste.facturation import format_euros
from ma_receptionniste.models import StatutLienPaiement, TypeOperationPaiement
from ma_receptionniste.paiements.base import (
    ConfigurationPaiementInvalide,
    ErreurPaiement,
    SignatureWebhookInvalide,
)
from ma_receptionniste.paiements.service import (
    ContextePublicLienPaiement,
    demarrer_session_paiement_publique,
    lire_contexte_public_lien,
    reconcilier_retour_public,
    resoudre_hotel_par_jeton,
    traiter_webhook_psp,
)

_LOGGER = logging.getLogger(__name__)
_LIMITE_REQUETES_PUBLIC_PAR_MINUTE = 60

_CHEMIN_PUBLIC_LIEN = "/p/{jeton}"
_CHEMIN_PUBLIC_PAYER = "/p/{jeton}/payer"
_CHEMIN_PUBLIC_RETOUR = "/p/{jeton}/retour"
_CHEMIN_PUBLIC_ANNULE = "/p/{jeton}/annule"
_CHEMIN_WEBHOOK = "/webhooks/paiements/{fournisseur}/{hotel_uuid}/{config_uuid}"

_CSS_PAGE_PUBLIQUE = """
:root { color-scheme: light; }
* { box-sizing: border-box; }
body {
  margin: 0;
  min-height: 100vh;
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
  background: #f1f5f9;
  color: #0f172a;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px 16px;
}
.carte {
  width: 100%;
  max-width: 460px;
  background: #ffffff;
  border: 1px solid #e2e8f0;
  border-radius: 14px;
  padding: 28px 24px;
  box-shadow: 0 10px 25px -10px rgba(15, 23, 42, 0.12);
}
.entete { display: flex; align-items: center; justify-content: space-between; gap: 12px; margin-bottom: 18px; }
.hotel { font-size: 1.15rem; font-weight: 700; margin: 0; }
.badge-test {
  font-size: 0.72rem; font-weight: 700; text-transform: uppercase; letter-spacing: 0.04em;
  background: #fef3c7; color: #92400e; border: 1px solid #fcd34d; padding: 3px 8px; border-radius: 999px;
}
.badge-statut {
  display: inline-block; font-size: 0.78rem; font-weight: 600; padding: 4px 10px;
  border-radius: 999px; margin-bottom: 12px;
}
.ok { background: #dcfce7; color: #166534; }
.info { background: #dbeafe; color: #1e40af; }
.warn { background: #fef3c7; color: #92400e; }
.err { background: #fee2e2; color: #991b1b; }
.neutre { background: #e2e8f0; color: #334155; }
.montant {
  font-size: 2rem; font-weight: 800; letter-spacing: -0.02em;
  margin: 8px 0 4px; font-variant-numeric: tabular-nums;
}
.motif { font-size: 1rem; font-weight: 600; color: #1e293b; margin: 14px 0 6px; }
.texte { font-size: 0.92rem; line-height: 1.5; color: #475569; margin: 0 0 12px; }
.details {
  border-top: 1px solid #e2e8f0; border-bottom: 1px solid #e2e8f0;
  padding: 12px 0; margin: 16px 0; display: grid; gap: 8px; font-size: 0.88rem;
}
.ligne { display: flex; justify-content: space-between; gap: 12px; }
.cle { color: #64748b; }
.val { color: #0f172a; font-weight: 600; text-align: right; }
.encart {
  background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 10px;
  padding: 12px; font-size: 0.86rem; line-height: 1.45; color: #334155; margin-bottom: 16px;
}
.btn {
  display: inline-flex; width: 100%; align-items: center; justify-content: center;
  padding: 13px 16px; border: 0; border-radius: 10px; font-size: 0.96rem; font-weight: 700;
  background: #1d4ed8; color: #ffffff; cursor: pointer; text-decoration: none;
}
.btn:hover { background: #1e40af; }
.pied { margin-top: 16px; font-size: 0.78rem; color: #64748b; text-align: center; }
"""


def _page_html(titre: str, corps: str, *, meta_refresh_secondes: int | None = None) -> str:
    refresh = (
        f'<meta http-equiv="refresh" content="{int(meta_refresh_secondes)}">'
        if meta_refresh_secondes is not None
        else ""
    )
    return (
        "<!DOCTYPE html>"
        '<html lang="fr"><head>'
        '<meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta name="robots" content="noindex, nofollow">'
        f"{refresh}"
        f"<title>{html.escape(titre)}</title>"
        f"<style>{_CSS_PAGE_PUBLIQUE}</style>"
        f"</head><body><main class=\"carte\">{corps}</main></body></html>"
    )


def _ip_client(request: Request) -> str:
    if request.client is not None and request.client.host:
        return request.client.host
    return "inconnue"


def _verifier_rate_limit(request: Request) -> HTMLResponse | None:
    autorise, _, reset_epoch = consommer_quota_fenetre(
        f"paiement_public:{_ip_client(request)}",
        limite=_LIMITE_REQUETES_PUBLIC_PAR_MINUTE,
        fenetre_secondes=60,
    )
    if autorise:
        return None
    retry_after = max(int(reset_epoch - time.time()), 1)
    corps = (
        '<h1 class="hotel">Trop de requêtes</h1>'
        '<p class="texte">Veuillez patienter quelques instants avant de réessayer.</p>'
    )
    return HTMLResponse(
        _page_html("Trop de requêtes", corps),
        status_code=429,
        headers={"Retry-After": str(retry_after)},
    )


def _reponse_introuvable() -> HTMLResponse:
    corps = (
        '<span class="badge-statut neutre">Lien invalide</span>'
        '<h1 class="hotel">Lien de paiement introuvable</h1>'
        '<p class="texte">Ce lien n’existe pas ou n’est plus disponible. '
        "Contactez l’établissement pour obtenir un nouveau lien.</p>"
    )
    return HTMLResponse(_page_html("Lien introuvable", corps), status_code=404)


def _entete_hotel(ctx: ContextePublicLienPaiement) -> str:
    badge_test = '<span class="badge-test">Mode test</span>' if ctx.est_test else ""
    return f'<div class="entete"><h1 class="hotel">{html.escape(ctx.nom_hotel)}</h1>{badge_test}</div>'


def _bloc_details(ctx: ContextePublicLienPaiement) -> str:
    lignes: list[str] = []
    if ctx.periode_sejour:
        lignes.append(
            f'<div class="ligne"><span class="cle">Séjour</span>'
            f'<span class="val">{html.escape(ctx.periode_sejour)}</span></div>'
        )
    libelle_type = (
        "Empreinte bancaire (caution)"
        if ctx.type_operation == TypeOperationPaiement.preautorisation
        else "Paiement"
    )
    lignes.append(
        f'<div class="ligne"><span class="cle">Type</span><span class="val">{html.escape(libelle_type)}</span></div>'
    )
    lignes.append(
        f'<div class="ligne"><span class="cle">Date limite</span>'
        f'<span class="val">{ctx.expire_le.strftime("%d/%m/%Y %H:%M UTC")}</span></div>'
    )
    return f'<div class="details">{"".join(lignes)}</div>'


def _rendre_page_lien(ctx: ContextePublicLienPaiement) -> HTMLResponse:
    entete = _entete_hotel(ctx)
    montant = format_euros(ctx.montant_demande_centimes)
    motif = html.escape(ctx.motif)
    description_html = (
        f'<p class="texte">{html.escape(ctx.description_client)}</p>'
        if ctx.description_client
        else ""
    )
    details = _bloc_details(ctx)

    if ctx.est_payable:
        alerte_echec = ""
        if ctx.statut == StatutLienPaiement.echoue:
            msg = html.escape(ctx.derniere_erreur or "La tentative précédente n’a pas abouti.")
            alerte_echec = f'<div class="encart"><strong>Tentative précédente échouée :</strong> {msg}</div>'
        encart_caution = ""
        if ctx.type_operation == TypeOperationPaiement.preautorisation:
            encart_caution = (
                '<div class="encart">'
                "<strong>Empreinte bancaire / caution :</strong> aucun débit immédiat n’est effectué. "
                "Le montant est temporairement autorisé sur votre carte en garantie."
                "</div>"
            )
        libelle_bouton = (
            "Enregistrer ma caution"
            if ctx.type_operation == TypeOperationPaiement.preautorisation
            else "Procéder au paiement sécurisé"
        )
        action = f"/p/{quote(ctx.jeton_public, safe='')}/payer"
        corps = (
            f"{entete}"
            f'<div class="montant">{html.escape(montant)}</div>'
            f'<div class="motif">{motif}</div>'
            f"{description_html}"
            f"{details}"
            f"{alerte_echec}"
            f"{encart_caution}"
            f'<form method="post" action="{html.escape(action, quote=True)}">'
            f'<button class="btn" type="submit">{html.escape(libelle_bouton)}</button>'
            "</form>"
            '<div class="pied">Paiement sécurisé traité par notre prestataire bancaire agréé.</div>'
        )
        return HTMLResponse(_page_html(f"Paiement — {ctx.nom_hotel}", corps), status_code=200)

    statut_libelles: dict[StatutLienPaiement, tuple[str, str, str]] = {
        StatutLienPaiement.paye: (
            "ok",
            "Paiement reçu",
            "Merci, ce paiement a déjà été confirmé. Aucune nouvelle action n’est nécessaire.",
        ),
        StatutLienPaiement.partiellement_rembourse: (
            "ok",
            "Paiement réglé",
            "Ce paiement a déjà été enregistré (avec un remboursement partiel).",
        ),
        StatutLienPaiement.rembourse: (
            "neutre",
            "Remboursé",
            "Ce paiement a été intégralement remboursé.",
        ),
        StatutLienPaiement.autorise: (
            "info",
            "Caution enregistrée",
            "Votre empreinte bancaire (caution) a bien été autorisée sans débit immédiat.",
        ),
        StatutLienPaiement.libere: (
            "neutre",
            "Caution libérée",
            "Cette empreinte bancaire a été libérée par l’établissement.",
        ),
        StatutLienPaiement.expire: (
            "warn",
            "Lien expiré",
            "La date de validité de ce lien est dépassée. Veuillez contacter l’établissement.",
        ),
        StatutLienPaiement.annule: (
            "neutre",
            "Lien annulé",
            "Ce lien de paiement a été annulé par l’établissement.",
        ),
        StatutLienPaiement.conteste: (
            "err",
            "En cours de vérification",
            "Ce paiement fait l’objet d’une vérification. Contactez l’établissement pour plus d’informations.",
        ),
    }
    classe, etiquette, texte = statut_libelles.get(
        ctx.statut,
        (
            "neutre",
            "Indisponible",
            "Ce lien n’est actuellement plus payable. Contactez l’établissement.",
        ),
    )
    corps = (
        f"{entete}"
        f'<span class="badge-statut {classe}">{html.escape(etiquette)}</span>'
        f'<div class="montant">{html.escape(montant)}</div>'
        f'<div class="motif">{motif}</div>'
        f'<p class="texte">{html.escape(texte)}</p>'
        f"{details}"
    )
    return HTMLResponse(_page_html(f"{etiquette} — {ctx.nom_hotel}", corps), status_code=200)


async def page_publique_lien(jeton: str, request: Request) -> HTMLResponse:
    limite = _verifier_rate_limit(request)
    if limite is not None:
        return limite
    ctx = await run_in_threadpool(lire_contexte_public_lien, jeton, marquer_ouvert=True)
    if ctx is None:
        return _reponse_introuvable()
    return _rendre_page_lien(ctx)


async def action_payer_lien(jeton: str, request: Request):
    limite = _verifier_rate_limit(request)
    if limite is not None:
        return limite
    hotel_id = await run_in_threadpool(resoudre_hotel_par_jeton, jeton)
    if hotel_id is None:
        return _reponse_introuvable()
    try:
        url_redirection = await run_in_threadpool(demarrer_session_paiement_publique, jeton)
    except ErreurPaiement:
        return RedirectResponse(f"/p/{quote(jeton, safe='')}", status_code=303)
    return RedirectResponse(url_redirection, status_code=303)


async def page_retour_paiement(jeton: str, request: Request, session_id: str = "") -> HTMLResponse:
    limite = _verifier_rate_limit(request)
    if limite is not None:
        return limite
    ctx = await run_in_threadpool(reconcilier_retour_public, jeton, session_id or None)
    if ctx is None:
        return _reponse_introuvable()

    entete = _entete_hotel(ctx)
    montant = html.escape(format_euros(ctx.montant_demande_centimes))
    motif = html.escape(ctx.motif)

    if ctx.statut == StatutLienPaiement.paye:
        corps = (
            f"{entete}"
            '<span class="badge-statut ok">Paiement confirmé</span>'
            f'<div class="montant">{montant}</div>'
            f'<div class="motif">{motif}</div>'
            '<p class="texte">Merci ! Votre paiement a bien été enregistré par l’établissement.</p>'
        )
        return HTMLResponse(_page_html(f"Paiement confirmé — {ctx.nom_hotel}", corps), status_code=200)

    if ctx.statut == StatutLienPaiement.autorise:
        corps = (
            f"{entete}"
            '<span class="badge-statut info">Caution enregistrée</span>'
            f'<div class="montant">{montant}</div>'
            f'<div class="motif">{motif}</div>'
            '<p class="texte">Merci ! Votre empreinte bancaire (caution) '
            "a bien été enregistrée sans débit immédiat.</p>"
        )
        return HTMLResponse(_page_html(f"Caution enregistrée — {ctx.nom_hotel}", corps), status_code=200)

    if ctx.statut == StatutLienPaiement.en_cours:
        corps = (
            f"{entete}"
            '<span class="badge-statut info">Confirmation en cours</span>'
            f'<div class="montant">{montant}</div>'
            f'<div class="motif">{motif}</div>'
            '<p class="texte">Nous finalisons la confirmation auprès de votre banque. '
            "Cette page va s’actualiser automatiquement.</p>"
        )
        return HTMLResponse(
            _page_html(f"Confirmation en cours — {ctx.nom_hotel}", corps, meta_refresh_secondes=3),
            status_code=200,
        )

    return _rendre_page_lien(ctx)


async def page_annule_paiement(jeton: str, request: Request) -> HTMLResponse:
    limite = _verifier_rate_limit(request)
    if limite is not None:
        return limite
    ctx = await run_in_threadpool(lire_contexte_public_lien, jeton, marquer_ouvert=False)
    if ctx is None:
        return _reponse_introuvable()
    entete = _entete_hotel(ctx)
    lien_retour = html.escape(quote(ctx.jeton_public, safe=""), quote=True)
    bouton_reprise = (
        f'<a class="btn" href="/p/{lien_retour}">Revenir au lien de paiement</a>'
        if ctx.est_payable
        else ""
    )
    corps = (
        f"{entete}"
        '<span class="badge-statut warn">Paiement interrompu</span>'
        f'<div class="motif">{html.escape(ctx.motif)}</div>'
        '<p class="texte">Aucun paiement n’a été validé lors de cette tentative.</p>'
        f"{bouton_reprise}"
    )
    return HTMLResponse(_page_html(f"Paiement annulé — {ctx.nom_hotel}", corps), status_code=200)


async def webhook_paiement_psp(
    fournisseur: str,
    hotel_uuid: str,
    config_uuid: str,
    request: Request,
) -> JSONResponse:
    payload_brut = await request.body()
    headers = dict(request.headers)
    try:
        resultat = await run_in_threadpool(
            traiter_webhook_psp,
            fournisseur,
            hotel_uuid,
            config_uuid,
            payload_brut,
            headers,
        )
    except SignatureWebhookInvalide as erreur:
        return JSONResponse({"detail": str(erreur)}, status_code=400)
    except ConfigurationPaiementInvalide as erreur:
        return JSONResponse({"detail": str(erreur)}, status_code=404)
    except Exception:
        _LOGGER.exception(
            "Erreur interne lors du traitement du webhook paiement (%s / %s / %s)",
            fournisseur,
            hotel_uuid,
            config_uuid,
        )
        return JSONResponse({"detail": "Erreur interne lors du traitement du webhook."}, status_code=500)
    return JSONResponse(resultat, status_code=200)


def enregistrer_routes_paiements_publiques() -> None:
    """Enregistre de manière idempotente les routes publiques de paiement et de webhooks."""
    chemins = {getattr(route, "path", None) for route in app.routes}
    if _CHEMIN_PUBLIC_LIEN not in chemins:
        app.add_api_route(_CHEMIN_PUBLIC_LIEN, page_publique_lien, methods=["GET"])
    if _CHEMIN_PUBLIC_PAYER not in chemins:
        app.add_api_route(_CHEMIN_PUBLIC_PAYER, action_payer_lien, methods=["POST"])
    if _CHEMIN_PUBLIC_RETOUR not in chemins:
        app.add_api_route(_CHEMIN_PUBLIC_RETOUR, page_retour_paiement, methods=["GET"])
    if _CHEMIN_PUBLIC_ANNULE not in chemins:
        app.add_api_route(_CHEMIN_PUBLIC_ANNULE, page_annule_paiement, methods=["GET"])
    if _CHEMIN_WEBHOOK not in chemins:
        app.add_api_route(_CHEMIN_WEBHOOK, webhook_paiement_psp, methods=["POST"])
