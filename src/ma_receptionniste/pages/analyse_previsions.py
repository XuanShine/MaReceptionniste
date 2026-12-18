"""Page Analyse > Prévisions & Pick-up (/analyse/previsions) : OTB, Pace STLY, Forecast 12 mois, Tension."""

from __future__ import annotations

import logging

from fastapi.responses import PlainTextResponse, Response
from nicegui import app, ui

from ma_receptionniste.analyses.exports import generer_excel_previsions
from ma_receptionniste.analyses.previsions import (
    LigneTensionJour,
    RapportPrevisions,
    capturer_snapshot_otb,
    charger_previsions,
)
from ma_receptionniste.auth import est_admin_hotel_courant
from ma_receptionniste.facturation import format_euros
from ma_receptionniste.pages.analyses_communs import (
    carte_kpi_analyse,
    etat_chargement,
    etat_erreur_analyse,
    executer_route_admin,
    format_pourcent,
    options_echart_base,
    verifier_admin_page,
)
from ma_receptionniste.pages.layout import CHEMIN_ANALYSE_PREVISIONS, etat_vide, page
from ma_receptionniste.pages.theme import date_courte
from ma_receptionniste.recettes_exports import MIME_EXCEL
from ma_receptionniste.tenant import run_io

_LOGGER = logging.getLogger(__name__)


def _export_previsions_xlsx(horizon: int = 90, pickup: int = 7) -> Response:
    def _construire() -> Response:
        rapport = charger_previsions(horizon_jours=horizon, fenetre_pickup_jours=pickup)
        return Response(
            generer_excel_previsions(rapport),
            media_type=MIME_EXCEL,
            headers={
                "Cache-Control": "no-store",
                "Content-Disposition": f'attachment; filename="previsions-{rapport.aujourd_hui:%Y%m%d}.xlsx"',
            },
        )

    return executer_route_admin(_construire)


def enregistrer_routes_previsions() -> None:
    chemins = {getattr(route, "path", None) for route in app.routes}
    if "/analyse/previsions/export.xlsx" not in chemins:
        app.add_api_route("/analyse/previsions/export.xlsx", _export_previsions_xlsx, methods=["GET"])


enregistrer_routes_previsions()


@ui.page(CHEMIN_ANALYSE_PREVISIONS, response_timeout=15.0)
async def analyse_previsions() -> PlainTextResponse | None:
    refus = await verifier_admin_page()
    if refus is not None:
        return refus
    if ui.context.client.is_deleted:
        return None

    etat: dict = {
        "horizon": 90,
        "pickup": 7,
        "filtre_tension": "tous",
        "rapport": None,
        "erreur": None,
    }

    with page(CHEMIN_ANALYSE_PREVISIONS, "Prévisions & Pick-up", responsive=True):
        # Dialogue drill-down jour
        with (
            ui.dialog().mark("dialogue-detail-jour-previsions") as dialogue_jour,
            ui.card().classes("w-[52rem] max-w-[96vw] max-h-[85vh] overflow-y-auto gap-3 p-4 sm:p-5"),
        ):
            titre_jour = ui.label("").classes("text-lg font-semibold")
            zone_jour = ui.column().classes("w-full gap-3")
            with ui.row().classes("w-full justify-end"):
                ui.button("Fermer", on_click=dialogue_jour.close).props("flat color=ardoise")

        def _ouvrir_jour(ligne: LigneTensionJour) -> None:
            titre_jour.set_text(f"Détail du {date_courte(ligne.jour)} — TO {format_pourcent(ligne.taux_occupation)}")
            zone_jour.clear()
            with zone_jour:
                if ligne.evenements:
                    with ui.row().classes("gap-1.5 flex-wrap"):
                        for ev in ligne.evenements:
                            ui.badge(
                                f"{ev.importance_libelle} : {ev.note}" if ev.note else ev.importance_libelle
                            ).style(f"background-color: {ev.couleur}; color: #1e293b;")
                ui.label("Disponibilités par type de chambre").classes("text-sm font-semibold")
                with ui.row().classes("gap-2 flex-wrap"):
                    for d in ligne.dispos_par_type:
                        ui.badge(f"{d.libelle} : {d.restantes}/{d.total} libre(s)").props(
                            "color=primary-soft text-color=primary"
                        )
                ui.label("Réservations présentes").classes("text-sm font-semibold pt-2")
                if not ligne.reservations:
                    etat_vide("event_available", "Aucune réservation sur cette date.")
                else:
                    with ui.element("table").classes("recettes-table"):
                        with ui.element("thead"):
                            with ui.element("tr"):
                                for lib, dr in (
                                    ("Réservation", False),
                                    ("Chambres", False),
                                    ("Canal", False),
                                    ("Statut", False),
                                    ("Tarif/nuit", True),
                                ):
                                    th = ui.element("th")
                                    if dr:
                                        th.classes("recettes-droite")
                                    with th:
                                        ui.label(lib)
                        with ui.element("tbody"):
                            for r_j in ligne.reservations:
                                with ui.element("tr"):
                                    with ui.element("td"):
                                        ui.link(
                                            f"#{r_j.reservation_id} · {r_j.client}",
                                            f"/reservations/{r_j.reservation_uuid}",
                                        ).classes("text-primary font-medium no-underline hover:underline")
                                    with ui.element("td"):
                                        ui.label(r_j.chambres)
                                    with ui.element("td"):
                                        ui.label(r_j.canal)
                                    with ui.element("td"):
                                        ui.label(r_j.statut_libelle)
                                    with ui.element("td").classes("recettes-droite"):
                                        ui.label(format_euros(r_j.prix_nuit_centimes))
            dialogue_jour.open()

        with ui.column().classes("w-full gap-4 min-w-0 analyse-conteneur"):
            # Barre de contrôle
            with ui.card().props("flat bordered").classes("w-full rounded-lg p-3 sm:p-4 gap-3 min-w-0 max-w-full"):
                with ui.row().classes("w-full items-end justify-between gap-2 flex-wrap"):
                    with ui.row().classes("items-end gap-2 flex-wrap"):
                        sel_horizon = (
                            ui.select(
                                {30: "30 jours", 60: "60 jours", 90: "90 jours", 180: "180 jours", 365: "365 jours"},
                                label="Horizon OTB",
                                value=etat["horizon"],
                            )
                            .classes("w-36")
                            .mark("previsions-horizon")
                        )
                        sel_pickup = (
                            ui.select(
                                {1: "24 heures", 7: "7 jours", 14: "14 jours", 30: "30 jours"},
                                label="Fenêtre Pick-up",
                                value=etat["pickup"],
                            )
                            .classes("w-36")
                            .mark("previsions-pickup")
                        )
                    with ui.row().classes("items-center gap-2 flex-wrap"):
                        btn_snap = (
                            ui.button("Capturer snapshot OTB", icon="photo_camera", on_click=lambda: _capturer())
                            .props("outline dense color=primary")
                            .mark("btn-capturer-snapshot-otb")
                        )
                        btn_xlsx = (
                            ui.button("Exporter Excel", icon="table_view", on_click=lambda: _telecharger())
                            .props("outline dense color=primary")
                            .mark("previsions-export-excel")
                        )

            async def _recharger() -> None:
                if not await run_io(est_admin_hotel_courant):
                    ui.navigate.to("/login")
                    return
                try:
                    rapport = await run_io(
                        charger_previsions,
                        int(etat["horizon"]),
                        fenetre_pickup_jours=int(etat["pickup"]),
                    )
                except Exception:
                    _LOGGER.exception("Erreur lors du chargement de la page Prévisions")
                    if not ui.context.client.is_deleted:
                        etat["erreur"] = "Impossible de charger les prévisions."
                        etat["rapport"] = None
                        await contenu.refresh()
                    return
                if rapport is None or ui.context.client.is_deleted:
                    return
                etat["erreur"] = None
                etat["rapport"] = rapport
                await contenu.refresh()

            async def _capturer() -> None:
                btn_snap.props("loading")
                try:
                    if not await run_io(est_admin_hotel_courant):
                        ui.navigate.to("/login")
                        return
                    nb = await run_io(capturer_snapshot_otb)
                finally:
                    if not btn_snap.is_deleted:
                        btn_snap.props(remove="loading")
                if nb is not None:
                    ui.notify(f"Snapshot OTB enregistré ({nb} jours).", type="positive")
                    await _recharger()

            async def _telecharger() -> None:
                if etat["rapport"] is None:
                    ui.notify("Chargement des données en cours…", type="info")
                    return
                btn_xlsx.props("loading")
                try:
                    if not await run_io(est_admin_hotel_courant):
                        ui.navigate.to("/login")
                        return
                    r: RapportPrevisions = etat["rapport"]
                    data = await run_io(generer_excel_previsions, r)
                finally:
                    if not btn_xlsx.is_deleted:
                        btn_xlsx.props(remove="loading")
                if data is not None and not ui.context.client.is_deleted:
                    ui.download.content(data, filename=f"previsions-{r.aujourd_hui:%Y%m%d}.xlsx", media_type=MIME_EXCEL)

            async def _changer_horizon(e) -> None:
                if e.value:
                    etat["horizon"] = int(e.value)
                    await _recharger()

            async def _changer_pickup(e) -> None:
                if e.value:
                    etat["pickup"] = int(e.value)
                    await _recharger()

            sel_horizon.on_value_change(_changer_horizon)
            sel_pickup.on_value_change(_changer_pickup)

            @ui.refreshable
            def contenu() -> None:
                if etat["erreur"]:
                    etat_erreur_analyse(etat["erreur"], _recharger)
                    return
                r: RapportPrevisions | None = etat["rapport"]
                if r is None:
                    etat_chargement("Chargement des prévisions…")
                    return
                syn = r.synthese
                source_stly = "Snapshot OTB" if syn.stly_depuis_snapshot else "Historique reconstruit"
                snap_info = (
                    f"Dernier snapshot : {r.dernier_snapshot:%d/%m/%Y} ({r.nb_jours_snapshots} j archivés)"
                    if r.dernier_snapshot
                    else "Aucun snapshot OTB enregistré"
                )
                ui.label(f"STLY : {source_stly} · {snap_info}").classes("text-xs text-ardoise")

                with ui.tabs().props("dense no-caps active-color=primary indicator-color=primary") as tabs:
                    ui.tab("otb", "OTB & Forecast 12 mois", icon="insights")
                    ui.tab("tension", "Calendrier de tension", icon="calendar_view_day")
                    ui.tab("pickup", "Pick-up récent", icon="bolt")

                with ui.tab_panels(tabs, value="otb", animated=False).classes("w-full bg-transparent p-0"):
                    # Vue 1 : OTB & Forecast
                    with ui.tab_panel("otb").classes("p-0 flex flex-col gap-4"):
                        with ui.element("div").classes("w-full analyse-kpi-grille"):
                            carte_kpi_analyse(
                                "TO OTB (Confirmé)",
                                format_pourcent(syn.taux_occupation),
                                f"{syn.nuits_confirmees}/{syn.nuits_vendables} nuits · {syn.reste_a_vendre} libres",
                                "bed",
                                "primary",
                                delta_texte=f"{syn.ecart_stly_pts:+.1f} pts".replace(".", ","),
                                delta_valeur=syn.ecart_stly_pts,
                            )
                            carte_kpi_analyse(
                                "CA Hébergement OTB",
                                format_euros(syn.ca_hebergement_centimes),
                                f"ADR {format_euros(syn.adr_centimes)} · RevPAR {format_euros(syn.revpar_centimes)}",
                                "euro",
                                "positive",
                                delta_texte=format_euros(syn.ecart_stly_ca_centimes),
                                delta_valeur=syn.ecart_stly_ca_centimes,
                            )
                            carte_kpi_analyse(
                                "Options en cours",
                                f"{syn.nuits_options} nuits",
                                f"Potentiel {format_euros(syn.ca_options_centimes)}",
                                "pending_actions",
                                "accent",
                            )
                            carte_kpi_analyse(
                                "STLY / Final N-1",
                                format_pourcent(syn.stly_taux_occupation),
                                f"Final N-1 : {format_pourcent(syn.final_n1_taux_occupation)} "
                                f"({format_euros(syn.final_n1_ca_centimes)})",
                                "history",
                                "secondary",
                            )

                        with (
                            ui.card()
                            .props("flat bordered")
                            .classes("w-full max-w-full rounded-lg p-3 sm:p-4 gap-2 min-w-0 overflow-hidden")
                        ):
                            ui.label("Portefeuille OTB & Booking Pace (12 prochains mois)").classes("font-medium")
                            opts_fc = options_echart_base(
                                [m.libelle[:3] + " " + str(m.annee)[-2:] for m in r.forecast_12_mois],
                                [
                                    {
                                        "name": "Confirmé (nuits)",
                                        "type": "bar",
                                        "stack": "otb",
                                        "itemStyle": {"color": "#1f4e5f"},
                                        "data": [m.nuits_confirmees for m in r.forecast_12_mois],
                                    },
                                    {
                                        "name": "Options (nuits)",
                                        "type": "bar",
                                        "stack": "otb",
                                        "itemStyle": {"color": "#c08a3e"},
                                        "data": [m.nuits_options for m in r.forecast_12_mois],
                                    },
                                    {
                                        "name": "TO OTB (%)",
                                        "type": "line",
                                        "yAxisIndex": 1,
                                        "smooth": True,
                                        "itemStyle": {"color": "#1f4e5f"},
                                        "data": [m.taux_occupation_otb for m in r.forecast_12_mois],
                                    },
                                    {
                                        "name": "STLY (%)",
                                        "type": "line",
                                        "yAxisIndex": 1,
                                        "smooth": True,
                                        "lineStyle": {"type": "dashed"},
                                        "itemStyle": {"color": "#64748b"},
                                        "data": [m.stly_taux_occupation for m in r.forecast_12_mois],
                                    },
                                    {
                                        "name": "Final N-1 (%)",
                                        "type": "line",
                                        "yAxisIndex": 1,
                                        "smooth": True,
                                        "itemStyle": {"color": "#94a3b8"},
                                        "data": [m.final_n1_taux_occupation for m in r.forecast_12_mois],
                                    },
                                ],
                                [
                                    {"type": "value", "name": "Nuits"},
                                    {"type": "value", "name": "TO (%)", "min": 0, "max": 100},
                                ],
                            )
                            ui.echart(opts_fc).classes("w-full h-64 sm:h-72 min-w-0")

                        with (
                            ui.card()
                            .props("flat bordered")
                            .classes("w-full max-w-full rounded-lg p-0 gap-0 min-w-0 overflow-hidden")
                        ):
                            with ui.row().classes(
                                "w-full items-center justify-between px-4 py-3 border-b border-slate-200"
                            ):
                                ui.label("Prévisions 12 prochains mois (Forecast)").classes("font-medium")
                            with ui.element("div").classes("w-full overflow-x-auto"):
                                with ui.element("table").classes("recettes-table"):
                                    with ui.element("thead"):
                                        with ui.element("tr"):
                                            for lib, dr in (
                                                ("Mois", False),
                                                ("OTB Nuits", True),
                                                ("TO OTB", True),
                                                ("ADR OTB", True),
                                                ("CA OTB", True),
                                                ("Options", True),
                                                ("STLY", True),
                                                ("Final N-1", True),
                                                ("Projection", True),
                                                ("Budget", True),
                                            ):
                                                th = ui.element("th")
                                                if dr:
                                                    th.classes("recettes-droite")
                                                with th:
                                                    ui.label(lib)
                                    with ui.element("tbody"):
                                        for m in r.forecast_12_mois:
                                            with ui.element("tr"):
                                                with ui.element("td").classes("font-medium"):
                                                    ui.label(m.libelle)
                                                with ui.element("td").classes("recettes-droite"):
                                                    ui.label(f"{m.nuits_confirmees}/{m.nuits_vendables}")
                                                with ui.element("td").classes("recettes-droite"):
                                                    ui.label(format_pourcent(m.taux_occupation_otb))
                                                with ui.element("td").classes("recettes-droite"):
                                                    ui.label(format_euros(m.adr_otb_centimes))
                                                with ui.element("td").classes("recettes-droite font-medium"):
                                                    ui.label(format_euros(m.ca_otb_centimes))
                                                with ui.element("td").classes("recettes-droite text-ardoise"):
                                                    ui.label(f"{m.nuits_options} n." if m.nuits_options else "—")
                                                with ui.element("td").classes("recettes-droite text-ardoise"):
                                                    ui.label(format_pourcent(m.stly_taux_occupation))
                                                with ui.element("td").classes("recettes-droite text-ardoise"):
                                                    ui.label(format_pourcent(m.final_n1_taux_occupation))
                                                with ui.element("td").classes(
                                                    "recettes-droite font-semibold text-primary"
                                                ):
                                                    ui.label(
                                                        f"{format_pourcent(m.projection_to)} · "
                                                        f"{format_euros(m.projection_ca_centimes)}"
                                                    )
                                                with ui.element("td").classes("recettes-droite"):
                                                    ui.label(
                                                        format_euros(m.budget_ca_centimes)
                                                        if m.budget_ca_centimes
                                                        else "—"
                                                    )

                    # Vue 2 : Calendrier de tension
                    with ui.tab_panel("tension").classes("p-0 flex flex-col gap-4"):
                        with ui.row().classes("gap-2 flex-wrap"):
                            for cle, lib in (
                                ("tous", "Tous les jours"),
                                ("tension", "Forte tension (≥ 75 %)"),
                                ("faible", "Faible occ. (< 40 %)"),
                                ("evenements", "Avec événements"),
                            ):

                                def _set_filtre(_, c=cle) -> None:
                                    etat["filtre_tension"] = c
                                    table_tension.refresh()

                                ui.button(lib, on_click=_set_filtre).props(
                                    "dense "
                                    + (
                                        "unelevated color=primary"
                                        if etat["filtre_tension"] == cle
                                        else "outline color=ardoise"
                                    )
                                )

                        @ui.refreshable
                        def table_tension() -> None:
                            ft = etat["filtre_tension"]
                            lignes = [
                                j
                                for j in r.tension
                                if ft == "tous"
                                or (ft == "tension" and j.taux_occupation >= 75)
                                or (ft == "faible" and j.taux_occupation < 40)
                                or (ft == "evenements" and bool(j.evenements))
                            ]
                            if not lignes:
                                etat_vide("calendar_today", "Aucune journée ne correspond à ce filtre.")
                                return
                            with (
                                ui.card()
                                .props("flat bordered")
                                .classes("w-full max-w-full rounded-lg p-0 gap-0 overflow-hidden")
                            ):
                                with ui.element("div").classes("w-full overflow-x-auto"):
                                    with ui.element("table").classes("recettes-table"):
                                        with ui.element("thead"):
                                            with ui.element("tr"):
                                                for lib, dr in (
                                                    ("Date", False),
                                                    ("Événements", False),
                                                    ("Vend./Vendables", True),
                                                    ("Reste", True),
                                                    ("TO", True),
                                                    ("ADR OTB", True),
                                                    ("vs Défaut", True),
                                                    ("Options", True),
                                                    ("Pick-up 7j", True),
                                                ):
                                                    th = ui.element("th")
                                                    if dr:
                                                        th.classes("recettes-droite")
                                                    with th:
                                                        ui.label(lib)
                                        with ui.element("tbody"):
                                            for j in lignes:
                                                ligne_el = ui.element("tr").classes("recettes-ligne-cliquable")
                                                ligne_el.on("click", lambda _, d=j: _ouvrir_jour(d))
                                                couleur_to = (
                                                    "negative"
                                                    if j.taux_occupation >= 85
                                                    else "warning"
                                                    if j.taux_occupation >= 70
                                                    else "positive"
                                                    if j.taux_occupation >= 40
                                                    else "ardoise"
                                                )
                                                with ligne_el:
                                                    with ui.element("td").classes("font-medium whitespace-nowrap"):
                                                        ui.label(date_courte(j.jour))
                                                    with ui.element("td"):
                                                        if j.evenements:
                                                            ui.label(
                                                                " · ".join(
                                                                    e.note or e.importance_libelle for e in j.evenements
                                                                )
                                                            ).classes("text-xs")
                                                        else:
                                                            ui.label("—").classes("text-xs text-ardoise")
                                                    with ui.element("td").classes("recettes-droite"):
                                                        ui.label(f"{j.nuits_vendues}/{j.nuits_vendables}")
                                                    with ui.element("td").classes("recettes-droite"):
                                                        ui.label(str(j.reste_a_vendre))
                                                    with ui.element("td").classes("recettes-droite"):
                                                        ui.badge(format_pourcent(j.taux_occupation)).props(
                                                            f"color={couleur_to}-soft text-color={couleur_to}"
                                                        )
                                                    with ui.element("td").classes("recettes-droite"):
                                                        ui.label(
                                                            format_euros(j.adr_otb_centimes)
                                                            if j.adr_otb_centimes
                                                            else "—"
                                                        )
                                                    with ui.element("td").classes("recettes-droite"):
                                                        ui.label(
                                                            f"{j.ecart_prix_defaut_pct:+.1f} %".replace(".", ",")
                                                            if j.adr_otb_centimes and j.prix_defaut_moyen_centimes
                                                            else "—"
                                                        )
                                                    with ui.element("td").classes("recettes-droite"):
                                                        ui.label(str(j.nuits_options) if j.nuits_options else "—")
                                                    with ui.element("td").classes("recettes-droite"):
                                                        ui.label(f"+{j.pickup_7j_nuits}" if j.pickup_7j_nuits else "—")

                        table_tension()

                    # Vue 3 : Pick-up récent
                    with ui.tab_panel("pickup").classes("p-0 flex flex-col gap-4"):
                        pk = r.pickup
                        with ui.element("div").classes("w-full analyse-kpi-grille"):
                            carte_kpi_analyse(
                                f"Nouvelles ({pk.fenetre_jours}j)",
                                str(pk.nouvelles_reservations),
                                f"+{pk.nuits_gagnees} nuits · {format_euros(pk.ca_gagne_centimes)}",
                                "add_circle",
                                "positive",
                            )
                            carte_kpi_analyse(
                                f"Annul. & No-shows ({pk.fenetre_jours}j)",
                                str(pk.annulations + pk.no_shows),
                                f"-{pk.nuits_perdues} nuits · {format_euros(-pk.ca_perdu_centimes)}",
                                "cancel",
                                "negative",
                            )
                            carte_kpi_analyse(
                                "Pick-up net",
                                f"{pk.nuits_net:+d} nuits",
                                format_euros(pk.ca_net_centimes),
                                "trending_up",
                                "primary",
                            )
                            carte_kpi_analyse(
                                "ADR du pick-up",
                                format_euros(pk.adr_pickup_centimes),
                                "Sur les nouvelles résas",
                                "euro",
                                "accent",
                            )

                        if pk.par_mois:
                            with (
                                ui.card()
                                .props("flat bordered")
                                .classes("w-full max-w-full rounded-lg p-3 sm:p-4 gap-2 min-w-0 overflow-hidden")
                            ):
                                ui.label("Pick-up ventilé par mois de séjour impacté").classes("font-medium")
                                opts_pk = options_echart_base(
                                    [m.label for m in pk.par_mois],
                                    [
                                        {
                                            "name": "Nuits gagnées",
                                            "type": "bar",
                                            "itemStyle": {"color": "#2f855a"},
                                            "data": [m.nuits_gagnees for m in pk.par_mois],
                                        },
                                        {
                                            "name": "Nuits perdues",
                                            "type": "bar",
                                            "itemStyle": {"color": "#c53030"},
                                            "data": [-m.nuits_perdues for m in pk.par_mois],
                                        },
                                    ],
                                    {"type": "value", "name": "Nuits"},
                                )
                                ui.echart(opts_pk).classes("w-full h-60 min-w-0")

                        with ui.element("div").classes("w-full analyse-grille-duo"):
                            with (
                                ui.card()
                                .props("flat bordered")
                                .classes("w-full max-w-full rounded-lg p-0 gap-0 overflow-hidden")
                            ):
                                with ui.row().classes("px-4 py-3 border-b border-slate-200"):
                                    ui.label("Pick-up par canal").classes("font-medium")
                                if not pk.par_canal:
                                    etat_vide("public", "Aucun mouvement sur cette fenêtre.")
                                else:
                                    with ui.element("div").classes("w-full overflow-x-auto"):
                                        with ui.element("table").classes("recettes-table"):
                                            with ui.element("thead"):
                                                with ui.element("tr"):
                                                    for lib, dr in (
                                                        ("Canal", False),
                                                        ("Nuits +", True),
                                                        ("Annul.", True),
                                                        ("Net", True),
                                                        ("CA Net", True),
                                                    ):
                                                        th = ui.element("th")
                                                        if dr:
                                                            th.classes("recettes-droite")
                                                        with th:
                                                            ui.label(lib)
                                            with ui.element("tbody"):
                                                for c in pk.par_canal:
                                                    with ui.element("tr"):
                                                        with ui.element("td").classes("font-medium"):
                                                            ui.label(c.canal)
                                                        with ui.element("td").classes("recettes-droite"):
                                                            ui.label(f"+{c.nuits_gagnees}")
                                                        with ui.element("td").classes("recettes-droite"):
                                                            ui.label(f"-{c.nuits_perdues}")
                                                        with ui.element("td").classes("recettes-droite font-medium"):
                                                            ui.label(f"{c.nuits_net:+d}")
                                                        with ui.element("td").classes("recettes-droite font-medium"):
                                                            ui.label(format_euros(c.ca_net_centimes))

                            with (
                                ui.card()
                                .props("flat bordered")
                                .classes("w-full max-w-full rounded-lg p-0 gap-0 overflow-hidden")
                            ):
                                with ui.row().classes("px-4 py-3 border-b border-slate-200"):
                                    ui.label("Mouvements détaillés").classes("font-medium")
                                if not pk.details:
                                    etat_vide("bolt", "Aucun mouvement récent.")
                                else:
                                    with ui.element("div").classes("w-full max-h-80 overflow-auto"):
                                        with ui.element("table").classes("recettes-table"):
                                            with ui.element("thead"):
                                                with ui.element("tr"):
                                                    for lib, dr in (
                                                        ("Date", False),
                                                        ("Type", False),
                                                        ("Client", False),
                                                        ("CA", True),
                                                    ):
                                                        th = ui.element("th")
                                                        if dr:
                                                            th.classes("recettes-droite")
                                                        with th:
                                                            ui.label(lib)
                                            with ui.element("tbody"):
                                                for d in pk.details[:50]:
                                                    with ui.element("tr"):
                                                        with ui.element("td").classes("whitespace-nowrap"):
                                                            ui.label(date_courte(d.date_mouvement))
                                                        with ui.element("td"):
                                                            ui.label(d.type_mouvement)
                                                        with ui.element("td"):
                                                            ui.link(
                                                                f"#{d.reservation_id} · {d.client}",
                                                                f"/reservations/{d.reservation_uuid}",
                                                            ).classes("text-primary no-underline hover:underline")
                                                        with ui.element("td").classes("recettes-droite"):
                                                            ui.label(format_euros(d.ca_centimes))

            contenu()
    await ui.context.client.connected()
    if ui.context.client.is_deleted:
        return None
    await _recharger()
    return None
