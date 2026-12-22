"""Composants UI et contrôles d'accès communs aux pages d'Analyse (réservées aux administrateurs)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date

from fastapi.responses import HTMLResponse, RedirectResponse, Response
from nicegui import ui

from ma_receptionniste.auth import est_admin_hotel_courant, lire_session
from ma_receptionniste.page_erreur import reponse_acces_refuse
from ma_receptionniste.tenant import contexte_hotel, run_io

MSG_ACCES_REFUSE = "Accès réservé aux administrateurs actifs."
MIME_CSV = "text/csv; charset=utf-8"


def format_pourcent(valeur: float) -> str:
    return f"{valeur:.1f}\u00a0%".replace(".", ",")


def parser_bornes_dates(debut: str | None, fin: str | None) -> tuple[date | None, date | None]:
    if not debut and not fin:
        return None, None
    if not debut or not fin:
        raise ValueError("Indiquez les dates de début et de fin.")
    try:
        d_debut = date.fromisoformat(str(debut).strip())
        d_fin = date.fromisoformat(str(fin).strip())
    except ValueError as erreur:
        raise ValueError("Format de date invalide (AAAA-MM-JJ attendu).") from erreur
    if d_debut > d_fin:
        raise ValueError("La date de début doit être antérieure ou égale à la date de fin.")
    return d_debut, d_fin


async def verifier_admin_page() -> HTMLResponse | None:
    if not await run_io(est_admin_hotel_courant):
        return reponse_acces_refuse(MSG_ACCES_REFUSE)
    return None


def executer_route_admin(callback: Callable[[], Response]) -> Response:
    etat = lire_session()
    if etat is None or etat.hotel_id is None:
        return RedirectResponse("/login", status_code=303)
    with contexte_hotel(etat.hotel_id):
        if not est_admin_hotel_courant():
            return reponse_acces_refuse(MSG_ACCES_REFUSE)
        return callback()


def badge_delta(texte: str, valeur: float | int) -> None:
    if valeur > 0:
        couleur = "positive"
        prefixe = "" if texte.startswith("+") else "+"
    elif valeur < 0:
        couleur, prefixe = "negative", ""
    else:
        couleur, prefixe = "ardoise", ""
    ui.badge(f"{prefixe}{texte}").props(f"color={couleur}-soft text-color={couleur}").classes(
        "px-2 py-0.5 text-[11px] font-semibold tabular-nums"
    )


def etat_chargement(texte: str = "Chargement des données…") -> None:
    with ui.card().props("flat bordered").classes("w-full rounded-lg py-12 px-4 items-center justify-center gap-3"):
        ui.spinner(size="lg", color="primary")
        ui.label(texte).classes("text-sm text-ardoise")


def etat_erreur_analyse(message: str, on_retry: Callable) -> None:
    with ui.card().props("flat bordered").classes("w-full rounded-lg py-10 px-4 items-center justify-center gap-3"):
        ui.icon("error_outline", size="2.2rem").classes("text-negative")
        ui.label(message).classes("text-sm text-slate-700 text-center")
        ui.button("Réessayer", icon="refresh", on_click=on_retry).props("outline color=primary")


def carte_kpi_analyse(
    libelle: str,
    valeur: str,
    sous_texte: str,
    icone: str,
    couleur: str = "primary",
    *,
    delta_texte: str | None = None,
    delta_valeur: float | int = 0,
    marque: str | None = None,
) -> None:
    carte = ui.card().props("flat bordered").classes("p-3 sm:p-3.5 rounded-lg gap-1.5 min-w-0 w-full")
    if marque:
        carte.mark(marque)
    with carte:
        with ui.row().classes("w-full items-center justify-between gap-1.5 flex-wrap"):
            with ui.row().classes("items-center gap-1.5 min-w-0"):
                ui.icon(icone, size="1.1rem").classes(f"text-{couleur} shrink-0")
                ui.label(libelle).classes("text-xs font-medium text-ardoise leading-tight")
            if delta_texte is not None:
                badge_delta(delta_texte, delta_valeur)
        ui.label(valeur).classes("text-xl sm:text-2xl font-semibold text-slate-800 tabular-nums truncate w-full")
        ui.label(sous_texte).classes("text-[11px] text-ardoise truncate w-full")


def options_echart_base(
    labels: list[str],
    series: list[dict],
    y_axis: list[dict] | dict,
    *,
    legende: list[str] | None = None,
) -> dict:
    """Construit une configuration ECharts responsive avec tooltip confiné et axes propres."""
    return {
        "tooltip": {"trigger": "axis", "confine": True},
        "legend": {
            "data": legende if legende is not None else [s.get("name", "") for s in series],
            "bottom": 0,
            "type": "scroll",
        },
        "grid": {"left": 10, "right": 10, "top": 36, "bottom": 36, "containLabel": True},
        "xAxis": {
            "type": "category",
            "data": labels,
            "axisLabel": {"hideOverlap": True},
        },
        "yAxis": y_axis,
        "series": series,
    }


def enregistrer_routes_analyses() -> None:
    """Enregistre de façon idempotente toutes les routes d'export des pages d'analyse."""
    from ma_receptionniste.pages.analyse_pilotage import enregistrer_routes_pilotage
    from ma_receptionniste.pages.analyse_previsions import enregistrer_routes_previsions
    from ma_receptionniste.pages.analyse_statistiques import enregistrer_routes_statistiques
    from ma_receptionniste.pages.analyse_tresorerie import enregistrer_routes_tresorerie
    from ma_receptionniste.pages.analyse_veille import enregistrer_routes_veille

    enregistrer_routes_pilotage()
    enregistrer_routes_previsions()
    enregistrer_routes_statistiques()
    enregistrer_routes_tresorerie()
    enregistrer_routes_veille()
