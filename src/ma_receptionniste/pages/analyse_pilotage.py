"""Page Analyse > Pilotage (/analyse/pilotage) : KPIs avancés, N vs N-1, semaine/week-end, budgets."""

from __future__ import annotations

import logging

from fastapi.responses import HTMLResponse, PlainTextResponse, Response
from nicegui import app, ui

from ma_receptionniste.analyses.communs import MOIS_LONGS, PERIODES_ANALYSE
from ma_receptionniste.analyses.exports import generer_excel_pilotage
from ma_receptionniste.analyses.pilotage import (
    ErreurObjectif,
    RapportPilotage,
    charger_pilotage,
    enregistrer_objectif_mensuel,
    lister_objectifs_annee,
    supprimer_objectif_mensuel,
)
from ma_receptionniste.auth import est_admin_hotel_courant
from ma_receptionniste.facturation import aujourd_hui_hotel, centimes, format_euros
from ma_receptionniste.pages.analyses_communs import (
    carte_kpi_analyse,
    etat_chargement,
    etat_erreur_analyse,
    executer_route_admin,
    format_pourcent,
    options_echart_base,
    parser_bornes_dates,
    verifier_admin_page,
)
from ma_receptionniste.pages.layout import CHEMIN_ANALYSE_PILOTAGE, page
from ma_receptionniste.recettes_exports import MIME_EXCEL
from ma_receptionniste.tenant import run_io

_LOGGER = logging.getLogger(__name__)


def _export_pilotage_xlsx(
    periode: str = "mois_en_cours",
    comparaison: str = "n_moins_1",
    debut: str | None = None,
    fin: str | None = None,
) -> Response:
    def _construire() -> Response:
        try:
            d_deb, d_fin = parser_bornes_dates(debut, fin)
            rapport = charger_pilotage(d_deb, d_fin, periode=periode, comparaison=comparaison)
        except ValueError as erreur:
            return PlainTextResponse(str(erreur), status_code=400)
        return Response(
            generer_excel_pilotage(rapport),
            media_type=MIME_EXCEL,
            headers={
                "Cache-Control": "no-store",
                "Content-Disposition": f'attachment; filename="pilotage-{rapport.debut:%Y%m%d}.xlsx"',
            },
        )

    return executer_route_admin(_construire)


def enregistrer_routes_pilotage() -> None:
    chemins = {getattr(route, "path", None) for route in app.routes}
    if "/analyse/pilotage/export.xlsx" not in chemins:
        app.add_api_route("/analyse/pilotage/export.xlsx", _export_pilotage_xlsx, methods=["GET"])


enregistrer_routes_pilotage()


@ui.page(CHEMIN_ANALYSE_PILOTAGE, response_timeout=15.0)
async def analyse_pilotage() -> HTMLResponse | None:
    refus = await verifier_admin_page()
    if refus is not None:
        return refus
    if ui.context.client.is_deleted:
        return None
    aujourd_hui = await run_io(aujourd_hui_hotel)
    if aujourd_hui is None or ui.context.client.is_deleted:
        return None

    etat: dict = {
        "periode": "mois_en_cours",
        "comparaison": "n_moins_1",
        "debut": None,
        "fin": None,
        "rapport": None,
        "erreur": None,
        "annee_obj": aujourd_hui.year,
        "objectifs_charges": False,
    }

    with page(CHEMIN_ANALYSE_PILOTAGE, "Pilotage", responsive=True):
        # Dialogue CRUD Objectifs mensuels
        with (
            ui.dialog().mark("dialogue-objectifs") as dialogue_obj,
            ui.card().classes("w-[48rem] max-w-[96vw] max-h-[88vh] overflow-y-auto gap-3 p-4 sm:p-5"),
        ):
            with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                ui.label("Objectifs / Budgets mensuels").classes("text-lg font-semibold")
                select_annee_obj = (
                    ui.select(
                        {a: str(a) for a in range(aujourd_hui.year - 2, aujourd_hui.year + 3)},
                        label="Année",
                        value=etat["annee_obj"],
                    )
                    .classes("w-28")
                    .mark("select-annee-objectifs")
                )

            with ui.element("div").classes("w-full grid grid-cols-1 sm:grid-cols-5 gap-2 items-end"):
                sel_mois = (
                    ui.select(
                        {i + 1: nom for i, nom in enumerate(MOIS_LONGS)},
                        label="Mois",
                        value=aujourd_hui.month,
                    )
                    .classes("w-full")
                    .mark("obj-mois")
                )
                inp_ca_heb = (
                    ui.number("CA Héb. (€)", min=0, step=100, format="%.0f").classes("w-full").mark("obj-ca-heb")
                )
                inp_ca_tot = (
                    ui.number("CA Total (€)", min=0, step=100, format="%.0f").classes("w-full").mark("obj-ca-tot")
                )
                inp_to = (
                    ui.number("TO cible (%)", min=0, max=100, step=1, format="%.1f").classes("w-full").mark("obj-to")
                )
                inp_adr = ui.number("ADR cible (€)", min=0, step=5, format="%.0f").classes("w-full").mark("obj-adr")

            async def _enregistrer_obj() -> None:
                try:
                    ca_h = centimes(inp_ca_heb.value or 0)
                    ca_t = centimes(inp_ca_tot.value or 0)
                    to_d = round(float(inp_to.value or 0) * 10)
                    adr_c = centimes(inp_adr.value or 0)
                    await run_io(
                        enregistrer_objectif_mensuel,
                        int(select_annee_obj.value),
                        int(sel_mois.value),
                        ca_hebergement_centimes=ca_h,
                        ca_total_centimes=ca_t,
                        taux_occupation_cible_dixiemes=to_d,
                        adr_cible_centimes=adr_c,
                    )
                except (ErreurObjectif, ValueError) as err:
                    ui.notify(str(err), type="warning")
                    return
                ui.notify("Objectif enregistré", type="positive")
                await liste_objectifs.refresh()
                await _recharger()

            ui.button("Enregistrer l'objectif", icon="save", on_click=_enregistrer_obj).props(
                "color=primary unelevated"
            ).classes("self-start").mark("btn-enregistrer-objectif")

            @ui.refreshable
            async def liste_objectifs() -> None:
                if not etat["objectifs_charges"]:
                    return
                objs = await run_io(lister_objectifs_annee, int(select_annee_obj.value))
                if objs is None or ui.context.client.is_deleted:
                    return
                if not objs:
                    ui.label("Aucun objectif renseigné pour cette année.").classes("text-sm text-ardoise py-2")
                    return
                with ui.element("div").classes("w-full overflow-x-auto"):
                    with ui.element("table").classes("recettes-table"):
                        with ui.element("thead"):
                            with ui.element("tr"):
                                for lib, dr in (
                                    ("Mois", False),
                                    ("CA Héb.", True),
                                    ("CA Total", True),
                                    ("TO cible", True),
                                    ("ADR cible", True),
                                    ("", True),
                                ):
                                    th = ui.element("th")
                                    if dr:
                                        th.classes("recettes-droite")
                                    with th:
                                        ui.label(lib)
                        with ui.element("tbody"):
                            for obj in objs:

                                async def _suppr(a=obj.annee, m=obj.mois) -> None:
                                    await run_io(supprimer_objectif_mensuel, a, m)
                                    await liste_objectifs.refresh()
                                    await _recharger()

                                with ui.element("tr"):
                                    with ui.element("td").classes("font-medium"):
                                        ui.label(MOIS_LONGS[obj.mois - 1])
                                    with ui.element("td").classes("recettes-droite"):
                                        ui.label(format_euros(obj.ca_hebergement_centimes))
                                    with ui.element("td").classes("recettes-droite"):
                                        ui.label(format_euros(obj.ca_total_centimes))
                                    with ui.element("td").classes("recettes-droite"):
                                        ui.label(format_pourcent(obj.taux_occupation_cible_dixiemes / 10))
                                    with ui.element("td").classes("recettes-droite"):
                                        ui.label(format_euros(obj.adr_cible_centimes))
                                    with ui.element("td").classes("recettes-droite"):
                                        ui.button(icon="delete", on_click=_suppr).props(
                                            "flat round dense color=negative"
                                        )

            async def _changer_annee_obj() -> None:
                if etat["objectifs_charges"]:
                    await liste_objectifs.refresh()

            select_annee_obj.on_value_change(_changer_annee_obj)
            await liste_objectifs()
            with ui.row().classes("w-full justify-end"):
                ui.button("Fermer", on_click=dialogue_obj.close).props("flat color=ardoise")

        async def _ouvrir_objectifs() -> None:
            etat["objectifs_charges"] = True
            await liste_objectifs.refresh()
            dialogue_obj.open()

        with ui.column().classes("w-full gap-4 min-w-0 analyse-conteneur"):
            # Barre de filtres
            with ui.card().props("flat bordered").classes("w-full rounded-lg p-3 sm:p-4 gap-3 min-w-0 max-w-full"):
                with ui.row().classes("w-full items-end justify-between gap-2 flex-wrap"):
                    with ui.row().classes("items-end gap-2 flex-wrap"):
                        sel_periode = (
                            ui.select(
                                PERIODES_ANALYSE,
                                label="Période",
                                value=etat["periode"],
                            )
                            .classes("w-48")
                            .mark("pilotage-periode")
                        )
                        sel_comp = (
                            ui.select(
                                {"n_moins_1": "vs N-1", "precedent": "vs Période précédente"},
                                label="Comparaison",
                                value=etat["comparaison"],
                            )
                            .classes("w-52")
                            .mark("pilotage-comparaison")
                        )
                        inp_deb = ui.input("Du").props("type=date").classes("w-40").mark("pilotage-debut")
                        inp_fin = ui.input("Au").props("type=date").classes("w-40").mark("pilotage-fin")
                        ui.button("Appliquer", icon="check", on_click=lambda: _appliquer_dates()).props(
                            "outline dense color=primary"
                        ).mark("pilotage-appliquer")
                    with ui.row().classes("items-center gap-2 flex-wrap"):
                        ui.button("Objectifs", icon="flag", on_click=_ouvrir_objectifs).props(
                            "outline dense color=primary"
                        ).mark("btn-gerer-objectifs")
                        btn_xlsx = (
                            ui.button("Exporter Excel", icon="table_view", on_click=lambda: _telecharger())
                            .props("outline dense color=primary")
                            .mark("pilotage-export-excel")
                        )

            async def _recharger() -> None:
                if not await run_io(est_admin_hotel_courant):
                    ui.navigate.to("/login")
                    return
                try:
                    rapport = await run_io(
                        charger_pilotage,
                        etat["debut"],
                        etat["fin"],
                        periode=etat["periode"],
                        comparaison=etat["comparaison"],
                        aujourd_hui=aujourd_hui,
                    )
                except Exception:
                    _LOGGER.exception("Erreur lors du chargement de la page Pilotage")
                    if not ui.context.client.is_deleted:
                        etat["erreur"] = "Impossible de charger les données de pilotage."
                        etat["rapport"] = None
                        await contenu.refresh()
                    return
                if rapport is None or ui.context.client.is_deleted:
                    return
                etat["erreur"] = None
                etat["rapport"] = rapport
                await contenu.refresh()

            async def _changer_periode(e) -> None:
                if not e.value:
                    return
                etat["periode"] = str(e.value)
                etat["debut"] = None
                etat["fin"] = None
                inp_deb.set_value("")
                inp_fin.set_value("")
                await _recharger()

            async def _changer_comp(e) -> None:
                if not e.value:
                    return
                etat["comparaison"] = str(e.value)
                await _recharger()

            async def _appliquer_dates() -> None:
                try:
                    d_deb, d_fin = parser_bornes_dates(inp_deb.value, inp_fin.value)
                except ValueError as err:
                    ui.notify(str(err), type="warning")
                    return
                etat["debut"] = d_deb
                etat["fin"] = d_fin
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
                    rapport: RapportPilotage = etat["rapport"]
                    data = await run_io(generer_excel_pilotage, rapport)
                finally:
                    if not btn_xlsx.is_deleted:
                        btn_xlsx.props(remove="loading")
                if data is not None and not ui.context.client.is_deleted:
                    ui.download.content(data, filename=f"pilotage-{rapport.debut:%Y%m%d}.xlsx", media_type=MIME_EXCEL)

            sel_periode.on_value_change(_changer_periode)
            sel_comp.on_value_change(_changer_comp)

            @ui.refreshable
            def contenu() -> None:
                if etat["erreur"]:
                    etat_erreur_analyse(etat["erreur"], _recharger)
                    return
                r: RapportPilotage | None = etat["rapport"]
                if r is None:
                    etat_chargement("Chargement du pilotage…")
                    return
                ind = r.indicateurs
                obj = r.objectif
                ui.label(f"{r.libelle_periode} · Comparé à : {r.libelle_comp}").classes("text-xs text-ardoise")

                # 8 KPIs
                with ui.element("div").classes("w-full analyse-kpi-grille"):
                    carte_kpi_analyse(
                        "Taux d'occupation",
                        format_pourcent(ind.taux_occupation),
                        f"{ind.nuits_occupees}/{ind.nuits_vendables} nuits vendables",
                        "bed",
                        "primary",
                        delta_texte=f"{r.delta_to_pts:+.1f} pts".replace(".", ","),
                        delta_valeur=r.delta_to_pts,
                    )
                    carte_kpi_analyse(
                        "Prix moyen (ADR)",
                        format_euros(ind.adr_centimes),
                        f"{ind.nuits_vendues} nuits vendues",
                        "euro",
                        "accent",
                        delta_texte=format_euros(r.delta_adr_centimes),
                        delta_valeur=r.delta_adr_centimes,
                    )
                    carte_kpi_analyse(
                        "RevPAR",
                        format_euros(ind.revpar_centimes),
                        "Hébergement / nuits vendables",
                        "trending_up",
                        "secondary",
                        delta_texte=format_euros(r.delta_revpar_centimes),
                        delta_valeur=r.delta_revpar_centimes,
                    )
                    carte_kpi_analyse(
                        "TRevPAR",
                        format_euros(ind.trevpar_centimes),
                        "Héb. + extras / vendables",
                        "add_chart",
                        "positive",
                        delta_texte=format_euros(r.delta_trevpar_centimes),
                        delta_valeur=r.delta_trevpar_centimes,
                    )
                    carte_kpi_analyse(
                        "CA Total TTC",
                        format_euros(ind.ca_total_centimes),
                        f"Héb. {format_euros(ind.ca_hebergement_centimes)} · "
                        f"Consos {format_euros(ind.ca_consommations_centimes)}",
                        "payments",
                        "positive",
                        delta_texte=format_euros(r.delta_ca_total_centimes),
                        delta_valeur=r.delta_ca_total_centimes,
                    )
                    carte_kpi_analyse(
                        "Net RevPAR / CA Net",
                        format_euros(ind.net_revpar_centimes),
                        f"CA net {format_euros(ind.ca_net_centimes)} (comm. {format_euros(ind.commissions_centimes)})",
                        "account_balance_wallet",
                        "primary",
                        delta_texte=format_euros(r.delta_net_revpar_centimes),
                        delta_valeur=r.delta_net_revpar_centimes,
                    )
                    carte_kpi_analyse(
                        "ALOS & Occupation",
                        f"{ind.alos:.1f} nuits".replace(".", ","),
                        f"{ind.nb_reservations} résas · {ind.indice_occupation:.2f} pers./ch.".replace(".", ","),
                        "nights_stay",
                        "ardoise",
                    )
                    carte_kpi_analyse(
                        "Nuits bloquées",
                        str(ind.nuits_bloquees),
                        f"Manque à gagner est. : {format_euros(ind.manque_a_gagner_blocage_centimes)}",
                        "block",
                        "negative" if ind.nuits_bloquees > 0 else "ardoise",
                    )

                # Bandeau Objectif / Budget
                if obj.renseigne:
                    with ui.card().props("flat bordered").classes("w-full rounded-lg p-3 sm:p-4 gap-2"):
                        with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                            ui.label("Suivi Budget / Objectif").classes("font-medium")
                            ui.label(
                                f"Atteinte CA hébergement : {format_pourcent(obj.atteinte_ca_heb_pct)} "
                                f"({format_euros(obj.ecart_ca_heb_centimes)})"
                            ).classes("text-xs text-ardoise tabular-nums")
                        with ui.row().classes("w-full items-center gap-3 flex-wrap text-sm tabular-nums"):
                            ui.label(f"Budget CA Héb. : {format_euros(obj.ca_hebergement_centimes)}")
                            if obj.ca_total_centimes > 0:
                                ui.label(
                                    f"Budget CA Total : {format_euros(obj.ca_total_centimes)} "
                                    f"({format_pourcent(obj.atteinte_ca_total_pct)})"
                                )
                            if obj.taux_occupation_cible > 0:
                                ui.label(f"TO cible : {format_pourcent(obj.taux_occupation_cible)}")
                            if obj.adr_cible_centimes > 0:
                                ui.label(f"ADR cible : {format_euros(obj.adr_cible_centimes)}")

                # Graphique principal CA & TO vs comparaison
                with (
                    ui.card()
                    .props("flat bordered")
                    .classes("w-full max-w-full rounded-lg p-3 sm:p-4 gap-2 min-w-0 overflow-hidden")
                ):
                    ui.label("Évolution CA et Taux d'occupation").classes("font-medium")
                    opts = options_echart_base(
                        [p.label for p in r.serie],
                        [
                            {
                                "name": "CA hébergement (€)",
                                "type": "bar",
                                "stack": "ca",
                                "itemStyle": {"color": "#1f4e5f"},
                                "data": [round(p.ca_hebergement_centimes / 100, 2) for p in r.serie],
                            },
                            {
                                "name": "CA consommations (€)",
                                "type": "bar",
                                "stack": "ca",
                                "itemStyle": {"color": "#5f8c9a", "borderRadius": [4, 4, 0, 0]},
                                "data": [round(p.ca_consommations_centimes / 100, 2) for p in r.serie],
                            },
                            {
                                "name": "TO (%)",
                                "type": "line",
                                "yAxisIndex": 1,
                                "smooth": True,
                                "itemStyle": {"color": "#c08a3e"},
                                "data": [p.taux_occupation for p in r.serie],
                            },
                            {
                                "name": "TO comp. (%)",
                                "type": "line",
                                "yAxisIndex": 1,
                                "smooth": True,
                                "lineStyle": {"type": "dashed"},
                                "itemStyle": {"color": "#94a3b8"},
                                "data": [p.taux_occupation_comp for p in r.serie],
                            },
                        ],
                        [
                            {"type": "value", "name": "CA (€)"},
                            {"type": "value", "name": "TO (%)", "min": 0, "max": 100},
                        ],
                    )
                    ui.echart(opts).classes("w-full h-64 sm:h-72 min-w-0")

                # Grille duo : Jours semaine + Graphique RevPAR saisonnalité
                with ui.element("div").classes("w-full analyse-grille-duo"):
                    with (
                        ui.card()
                        .props("flat bordered")
                        .classes("w-full max-w-full rounded-lg p-0 gap-0 min-w-0 overflow-hidden")
                    ):
                        with ui.row().classes(
                            "w-full items-center justify-between px-4 py-3 border-b border-slate-200"
                        ):
                            ui.label("Semaine vs Week-end & Jours").classes("font-medium")
                            ui.label("Performance par jour").classes("text-xs text-ardoise")
                        with ui.element("div").classes("w-full overflow-x-auto"):
                            with ui.element("table").classes("recettes-table"):
                                with ui.element("thead"):
                                    with ui.element("tr"):
                                        for lib, dr in (
                                            ("Jour", False),
                                            ("Occ.", True),
                                            ("TO", True),
                                            ("ADR", True),
                                            ("RevPAR", True),
                                            ("CA Héb.", True),
                                        ):
                                            th = ui.element("th")
                                            if dr:
                                                th.classes("recettes-droite")
                                            with th:
                                                ui.label(lib)
                                with ui.element("tbody"):
                                    for item in r.par_jour_semaine:
                                        with ui.element("tr"):
                                            with ui.element("td").classes("font-medium"):
                                                ui.label(item.libelle)
                                            with ui.element("td").classes("recettes-droite"):
                                                ui.label(f"{item.nuits_occupees}/{item.nuits_vendables}")
                                            with ui.element("td").classes("recettes-droite"):
                                                ui.label(format_pourcent(item.taux_occupation))
                                            with ui.element("td").classes("recettes-droite"):
                                                ui.label(format_euros(item.adr_centimes))
                                            with ui.element("td").classes("recettes-droite"):
                                                ui.label(format_euros(item.revpar_centimes))
                                            with ui.element("td").classes("recettes-droite font-medium"):
                                                ui.label(format_euros(item.ca_hebergement_centimes))
                                    for item in r.semaine_vs_weekend:
                                        with ui.element("tr").classes("recettes-total"):
                                            with ui.element("td"):
                                                ui.label(item.libelle)
                                            with ui.element("td").classes("recettes-droite"):
                                                ui.label(f"{item.nuits_occupees}/{item.nuits_vendables}")
                                            with ui.element("td").classes("recettes-droite"):
                                                ui.label(format_pourcent(item.taux_occupation))
                                            with ui.element("td").classes("recettes-droite"):
                                                ui.label(format_euros(item.adr_centimes))
                                            with ui.element("td").classes("recettes-droite"):
                                                ui.label(format_euros(item.revpar_centimes))
                                            with ui.element("td").classes("recettes-droite"):
                                                ui.label(format_euros(item.ca_hebergement_centimes))

                    with (
                        ui.card()
                        .props("flat bordered")
                        .classes("w-full max-w-full rounded-lg p-3 sm:p-4 gap-2 min-w-0 overflow-hidden")
                    ):
                        ui.label(f"RevPAR mensuel {r.annee_saisonnalite} vs {r.annee_saisonnalite - 1}").classes(
                            "font-medium"
                        )
                        opts_s = options_echart_base(
                            [m.libelle for m in r.saisonnalite_annuelle],
                            [
                                {
                                    "name": str(r.annee_saisonnalite),
                                    "type": "bar",
                                    "itemStyle": {"color": "#1f4e5f"},
                                    "data": [round(m.revpar_centimes / 100, 2) for m in r.saisonnalite_annuelle],
                                },
                                {
                                    "name": str(r.annee_saisonnalite - 1),
                                    "type": "bar",
                                    "itemStyle": {"color": "#cbd5e1"},
                                    "data": [round(m.revpar_n1_centimes / 100, 2) for m in r.saisonnalite_annuelle],
                                },
                            ],
                            {"type": "value", "name": "RevPAR (€)"},
                        )
                        ui.echart(opts_s).classes("w-full h-64 min-w-0")

                # Tableau Saisonnalité 12 mois
                with (
                    ui.card()
                    .props("flat bordered")
                    .classes("w-full max-w-full rounded-lg p-0 gap-0 min-w-0 overflow-hidden")
                ):
                    with ui.row().classes("w-full items-center justify-between px-4 py-3 border-b border-slate-200"):
                        ui.label(
                            f"Saisonnalité annuelle — {r.annee_saisonnalite} vs {r.annee_saisonnalite - 1}"
                        ).classes("font-medium")
                    with ui.element("div").classes("w-full overflow-x-auto"):
                        with ui.element("table").classes("recettes-table"):
                            with ui.element("thead"):
                                with ui.element("tr"):
                                    for lib, dr in (
                                        ("Mois", False),
                                        ("TO N", True),
                                        ("TO N-1", True),
                                        ("Écart", True),
                                        ("ADR N", True),
                                        ("RevPAR N", True),
                                        ("CA N", True),
                                        ("CA N-1", True),
                                        ("Budget", True),
                                    ):
                                        th = ui.element("th")
                                        if dr:
                                            th.classes("recettes-droite")
                                        with th:
                                            ui.label(lib)
                            with ui.element("tbody"):
                                for m in r.saisonnalite_annuelle:
                                    with ui.element("tr"):
                                        with ui.element("td").classes("font-medium"):
                                            ui.label(m.libelle)
                                        with ui.element("td").classes("recettes-droite"):
                                            ui.label(format_pourcent(m.taux_occupation))
                                        with ui.element("td").classes("recettes-droite text-ardoise"):
                                            ui.label(format_pourcent(m.taux_occupation_n1))
                                        with ui.element("td").classes("recettes-droite"):
                                            ui.label(f"{m.ecart_to_pts:+.1f} pts".replace(".", ","))
                                        with ui.element("td").classes("recettes-droite"):
                                            ui.label(format_euros(m.adr_centimes))
                                        with ui.element("td").classes("recettes-droite"):
                                            ui.label(format_euros(m.revpar_centimes))
                                        with ui.element("td").classes("recettes-droite font-medium"):
                                            ui.label(format_euros(m.ca_hebergement_centimes))
                                        with ui.element("td").classes("recettes-droite text-ardoise"):
                                            ui.label(format_euros(m.ca_hebergement_n1_centimes))
                                        with ui.element("td").classes("recettes-droite"):
                                            ui.label(
                                                f"{format_euros(m.objectif_ca_heb_centimes)} "
                                                f"({format_pourcent(m.atteinte_pct)})"
                                                if m.objectif_ca_heb_centimes > 0
                                                else "—"
                                            )

            contenu()
    await ui.context.client.connected()
    if ui.context.client.is_deleted:
        return None
    await _recharger()
    return None
