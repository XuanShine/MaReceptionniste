"""Pages d'erreur HTML autonomes : message, explication et redirection automatique.

Module indépendant de ``pages`` afin de rester utilisable depuis le middleware d'authentification.
"""

import html
from functools import cache
from pathlib import Path

from fastapi import Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import HTMLResponse, Response
from nicegui import app
from starlette.exceptions import HTTPException

DELAI_REDIRECTION = 8

_INFO_ACCES_REFUSE = (
    "Votre compte ne dispose pas des droits nécessaires pour cette page. "
    "Si vous devez y accéder, demandez à un administrateur de modifier vos droits."
)
_INFO_INTROUVABLE = "L’adresse est peut-être erronée, ou l’élément a été supprimé ou n’est plus disponible."

_CSS = """
* { box-sizing: border-box; }
body {
  margin: 0; min-height: 100vh; min-height: 100dvh; padding: 24px 16px;
  display: flex; align-items: center; justify-content: center;
  background: #f5f7f9; color: #1e293b; font: 14px/1.5 "Inter", "Segoe UI", system-ui, sans-serif;
}
main {
  width: 100%; max-width: 28rem; padding: 28px 24px; text-align: center;
  background: #fff; border: 1px solid #e2e8f0; border-radius: 12px;
}
h1 { margin: 12px 0 8px; font-size: 1.3rem; }
p { margin: 0 0 12px; }
.message { font-weight: 600; color: #c53030; }
.info, .redirection { color: #64748b; }
a {
  display: inline-block; margin-bottom: 14px; padding: 10px 18px; border-radius: 6px;
  background: #1f4e5f; color: #fff; font-weight: 600; text-decoration: none;
}
a:focus-visible { outline: 3px solid #c08a3e; outline-offset: 2px; }
.redirection { margin: 0; font-size: 0.85rem; }
"""

# Pas de redirection dans une iframe (aperçu PDF) ; ``replace`` évite de piéger le bouton Retour.
_SCRIPT = """
if (window.top === window.self) {
  const lien = document.getElementById("retour");
  const compteur = document.getElementById("compteur");
  const fin = Date.now() + Number(compteur.textContent) * 1000;
  const minuterie = setInterval(() => {
    const reste = Math.max(0, Math.ceil((fin - Date.now()) / 1000));
    compteur.textContent = reste;
    if (reste === 0) { clearInterval(minuterie); window.location.replace(lien.href); }
  }, 250);
} else {
  document.getElementById("redirection").hidden = true;
}
"""


@cache
def _logo() -> str:
    svg = (Path(__file__).resolve().parent / "assets" / "logo-icone.svg").read_text(encoding="utf-8").strip()
    return svg.replace("<svg ", '<svg width="52" height="52" aria-hidden="true" ', 1)


def _page(titre: str, message: str, information: str, status_code: int, cible: str, libelle: str) -> HTMLResponse:
    url = html.escape(cible)
    contenu = f"""<!DOCTYPE html>
<html lang="fr"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<noscript><meta http-equiv="refresh" content="{DELAI_REDIRECTION};url={url}"></noscript>
<title>{html.escape(titre)} · Ma Réceptionniste</title>
<style>{_CSS}</style>
</head><body><main>
{_logo()}
<h1>{html.escape(titre)}</h1>
<p class="message" role="alert">{html.escape(message)}</p>
<p class="info">{html.escape(information)}</p>
<a id="retour" href="{url}" target="_top">{html.escape(libelle)}</a>
<p class="redirection" id="redirection">Redirection automatique dans
<span id="compteur">{DELAI_REDIRECTION}</span> s.</p>
</main><script>{_SCRIPT}</script></body></html>"""
    return HTMLResponse(contenu, status_code=status_code, headers={"Cache-Control": "no-store"})


def reponse_acces_refuse(message: str) -> HTMLResponse:
    """403 : droits insuffisants, puis retour à l'accueil."""
    return _page("Accès refusé", message, _INFO_ACCES_REFUSE, 403, "/", "Retour à l’accueil")


def reponse_introuvable(
    message: str = "Cette page n’existe pas.", *, cible: str = "/", libelle: str = "Retour à l’accueil"
) -> HTMLResponse:
    """404 : adresse ou document invalide, puis retour à ``cible`` (chemin local)."""
    return _page("Page introuvable", message, _INFO_INTROUVABLE, 404, cible, libelle)


def enregistrer_page_introuvable() -> None:
    """Remplace la page 404 de NiceGUI pour la navigation ; le reste garde le comportement d'origine."""
    precedent = app.exception_handlers.get(404)
    if getattr(precedent, "page_introuvable", False):
        return

    async def gerer_404(request: Request, exception: Exception) -> Response:
        # Un client qui paie via un lien public n'a pas à être envoyé vers l'accueil de la réception.
        navigation = (
            request.method == "GET"
            and "text/html" in request.headers.get("accept", "")
            and not request.url.path.startswith(("/_nicegui", "/p/"))
        )
        endpoint = request.scope.get("endpoint")
        if navigation and (endpoint is None or endpoint is app):
            return reponse_introuvable()
        if precedent is not None:
            return await precedent(request, exception)
        assert isinstance(exception, HTTPException)
        return await http_exception_handler(request, exception)

    gerer_404.page_introuvable = True  # type: ignore[attr-defined]
    app.add_exception_handler(404, gerer_404)
