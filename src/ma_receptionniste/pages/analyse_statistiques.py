"""Page Analyse > Statistiques (/analyse/statistiques) : canaux, chambres, produits/PDJ, timing, clientèle."""

from __future__ import annotations

import logging

from fastapi.responses import HTMLResponse, PlainTextResponse, Response
from nicegui import app, ui

from ma_receptionniste.analyses.communs import PERIODES_ANALYSE, bornes_periode
from ma_receptionniste.analyses.exports import generer_excel_statistiques
from ma_receptionniste.analyses.statistiques import (
    ErreurCommission,
    RapportStatistiques,
    charger_statistiques,
    enregistrer_commission_canal,
    lister_commissions,
    supprimer_commission_canal,
)
from ma_receptionniste.auth import est_admin_hotel_courant
from ma_receptionniste.facturation import aujourd_hui_hotel, format_euros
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
from ma_receptionniste.pages.layout import CHEMIN_ANALYSE_STATISTIQUES, etat_vide, page
from ma_receptionniste.pages.theme import date_courte
from ma_receptionniste.recettes_exports import MIME_EXCEL
from ma_receptionniste.tenant import run_io

_LOGGER = logging.getLogger(__name__)


def _export_statistiques_xlsx(
    periode: str = "mois_en_cours",
    debut: str | None = None,
    fin: str | None = None,
) -> Response:
    def _construire() -> Response:
        try:
            d_deb, d_fin = parser_bornes_dates(debut, fin)
            if d_deb is None or d_fin is None:
                _, d_deb, d_fin_exclue = bornes_periode(periode, aujourd_hui_hotel())
                from datetime import timedelta

                d_fin = d_fin_exclue - timedelta(days=1)
            rapport = charger_statistiques(d_deb, d_fin)
        except ValueError as erreur:
            return PlainTextResponse(str(erreur), status_code=400)
        return Response(
            generer_excel_statistiques(rapport),
            media_type=MIME_EXCEL,
            headers={
                "Cache-Control": "no-store",
                "Content-Disposition": f'attachment; filename="statistiques-{rapport.debut:%Y%m%d}.xlsx"',
            },
        )

    return executer_route_admin(_construire)


def enregistrer_routes_statistiques() -> None:
    chemins = {getattr(route, "path", None) for route in app.routes}
    if "/analyse/statistiques/export.xlsx" not in chemins:
        app.add_api_route("/analyse/statistiques/export.xlsx", _export_statistiques_xlsx, methods=["GET"])


enregistrer_routes_statistiques()


def _entetes(colonnes: tuple[tuple[str, bool], ...]) -> None:
    with ui.element("thead"):
        with ui.element("tr"):
            for lib, dr in colonnes:
                th = ui.element("th")
                if dr:
                    th.classes("recettes-droite")
                with th:
                    ui.label(lib)


@ui.page(CHEMIN_ANALYSE_STATISTIQUES, response_timeout=15.0)
async def analyse_statistiques() -> HTMLResponse | None:
    from datetime import timedelta

    refus = await verifier_admin_page()
    if refus is not None:
        return refus
    if ui.context.client.is_deleted:
        return None
    aujourd_hui = await run_io(aujourd_hui_hotel)
    if aujourd_hui is None or ui.context.client.is_deleted:
        return None
    _, deb_init, fin_ex_init = bornes_periode("mois_en_cours", aujourd_hui)
    fin_init = fin_ex_init - timedelta(days=1)

    etat: dict = {
        "periode": "mois_en_cours",
        "debut": deb_init,
        "fin": fin_init,
        "rapport": None,
        "erreur": None,
        "commissions_chargees": False,
    }

    with page(CHEMIN_ANALYSE_STATISTIQUES, "Statistiques", responsive=True):
        # Dialogue Commissions par canal
        with (
            ui.dialog().mark("dialogue-commissions") as dialogue_comm,
            ui.card().classes("w-[40rem] max-w-[96vw] max-h-[85vh] overflow-y-auto gap-3 p-4 sm:p-5"),
        ):
            ui.label("Commissions par canal (%)").classes("text-lg font-semibold")
            ui.label(
                "Utilisées pour calculer le CA net, l'ADR net et le Net RevPAR dans Pilotage et Statistiques."
            ).classes("text-xs text-ardoise")
            with ui.row().classes("w-full items-end gap-2 flex-wrap"):
                inp_canal = (
                    ui.input("Canal / Partenaire (ex. Booking.com)").classes("flex-1 min-w-48").mark("comm-canal")
                )
                inp_taux = (
                    ui.number("Taux (%)", min=0, max=100, step=0.5, format="%.1f").classes("w-28").mark("comm-taux")
                )

                async def _sauver_comm() -> None:
                    try:
                        taux_pm = round(float(inp_taux.value or 0) * 10)
                        await run_io(enregistrer_commission_canal, inp_canal.value or "", taux_pm)
                    except (ErreurCommission, ValueError) as err:
                        ui.notify(str(err), type="warning")
                        return
                    inp_canal.set_value("")
                    inp_taux.set_value(None)
                    ui.notify("Commission enregistrée", type="positive")
                    await liste_commissions.refresh()
                    await _recharger()

                ui.button("Enregistrer", icon="save", on_click=_sauver_comm).props("color=primary unelevated").mark(
                    "btn-enregistrer-commission"
                )

            @ui.refreshable
            async def liste_commissions() -> None:
                if not etat["commissions_chargees"]:
                    return
                lignes = await run_io(lister_commissions)
                if lignes is None or ui.context.client.is_deleted:
                    return
                if not lignes:
                    ui.label("Aucune commission configurée.").classes("text-sm text-ardoise py-2")
                    return
                with ui.element("table").classes("recettes-table"):
                    _entetes((("Canal", False), ("Taux", True), ("", True)))
                    with ui.element("tbody"):
                        for item in lignes:

                            async def _suppr_c(cid=item.id) -> None:
                                if cid is not None:
                                    await run_io(supprimer_commission_canal, cid)
                                    await liste_commissions.refresh()
                                    await _recharger()

                            with ui.element("tr"):
                                with ui.element("td").classes("font-medium"):
                                    ui.label(item.partenaire)
                                with ui.element("td").classes("recettes-droite"):
                                    ui.label(format_pourcent(item.taux_pour_mille / 10))
                                with ui.element("td").classes("recettes-droite"):
                                    ui.button(icon="delete", on_click=_suppr_c).props("flat round dense color=negative")

            await liste_commissions()
            with ui.row().classes("w-full justify-end"):
                ui.button("Fermer", on_click=dialogue_comm.close).props("flat color=ardoise")

        async def _ouvrir_commissions() -> None:
            etat["commissions_chargees"] = True
            await liste_commissions.refresh()
            dialogue_comm.open()

        with ui.column().classes("w-full gap-4 min-w-0 analyse-conteneur"):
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
                            .mark("stats-periode")
                        )
                        inp_deb = ui.input("Du", value=etat["debut"].isoformat()).props("type=date").classes("w-40")
                        inp_fin = ui.input("Au", value=etat["fin"].isoformat()).props("type=date").classes("w-40")
                        ui.button("Appliquer", icon="check", on_click=lambda: _appliquer_dates()).props(
                            "outline dense color=primary"
                        )
                    with ui.row().classes("items-center gap-2 flex-wrap"):
                        ui.button("Commissions", icon="percent", on_click=_ouvrir_commissions).props(
                            "outline dense color=primary"
                        ).mark("btn-gerer-commissions")
                        btn_xlsx = (
                            ui.button("Exporter Excel", icon="table_view", on_click=lambda: _telecharger())
                            .props("outline dense color=primary")
                            .mark("stats-export-excel")
                        )

            async def _recharger() -> None:
                if not await run_io(est_admin_hotel_courant):
                    ui.navigate.to("/login")
                    return
                try:
                    r = await run_io(charger_statistiques, etat["debut"], etat["fin"], aujourd_hui=aujourd_hui)
                except Exception:
                    _LOGGER.exception("Erreur lors du chargement de la page Statistiques")
                    if not ui.context.client.is_deleted:
                        etat["erreur"] = "Impossible de charger les statistiques."
                        etat["rapport"] = None
                        await contenu.refresh()
                    return
                if r is None or ui.context.client.is_deleted:
                    return
                etat["erreur"] = None
                etat["rapport"] = r
                await contenu.refresh()

            async def _changer_periode(e) -> None:
                if not e.value:
                    return
                _, d_deb, d_fin_ex = bornes_periode(str(e.value), aujourd_hui)
                etat["periode"] = str(e.value)
                etat["debut"] = d_deb
                etat["fin"] = d_fin_ex - timedelta(days=1)
                inp_deb.set_value(etat["debut"].isoformat())
                inp_fin.set_value(etat["fin"].isoformat())
                await _recharger()

            async def _appliquer_dates() -> None:
                try:
                    d_deb, d_fin = parser_bornes_dates(inp_deb.value, inp_fin.value)
                except ValueError as err:
                    ui.notify(str(err), type="warning")
                    return
                if d_deb is None or d_fin is None:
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
                    r: RapportStatistiques = etat["rapport"]
                    data = await run_io(generer_excel_statistiques, r)
                finally:
                    if not btn_xlsx.is_deleted:
                        btn_xlsx.props(remove="loading")
                if data is not None and not ui.context.client.is_deleted:
                    ui.download.content(data, filename=f"statistiques-{r.debut:%Y%m%d}.xlsx", media_type=MIME_EXCEL)

            sel_periode.on_value_change(_changer_periode)

            @ui.refreshable
            def contenu() -> None:
                if etat["erreur"]:
                    etat_erreur_analyse(etat["erreur"], _recharger)
                    return
                r: RapportStatistiques | None = etat["rapport"]
                if r is None:
                    etat_chargement("Chargement des statistiques…")
                    return
                with ui.element("div").classes("w-full analyse-kpi-grille"):
                    carte_kpi_analyse(
                        "CA Hébergement brut",
                        format_euros(r.ca_hebergement_total_centimes),
                        f"{r.nb_reservations_actives} réservations actives",
                        "hotel",
                        "primary",
                    )
                    carte_kpi_analyse(
                        "CA Net (après comm.)",
                        format_euros(r.ca_net_total_centimes),
                        f"Commissions : {format_euros(r.commissions_total_centimes)}",
                        "account_balance_wallet",
                        "positive",
                    )
                    carte_kpi_analyse(
                        "Extras / Consommations",
                        format_euros(r.ca_consommations_total_centimes),
                        f"Panier moyen : {format_euros(r.panier_extras_par_resa_centimes)} / résa",
                        "restaurant",
                        "accent",
                    )
                    carte_kpi_analyse(
                        "Captation petit-déjeuner",
                        format_pourcent(r.captation_petit_dejeuner.taux_captation_pct),
                        f"{r.captation_petit_dejeuner.quantite_pdj} PDJ / "
                        f"{r.captation_petit_dejeuner.nuitees_personnes} nuitées-pers.",
                        "bakery_dining",
                        "secondary",
                    )

                with ui.tabs().props("dense no-caps active-color=primary indicator-color=primary") as tabs:
                    ui.tab("canaux", "Canaux", icon="public")
                    ui.tab("chambres", "Chambres", icon="bed")
                    ui.tab("produits", "Produits & Extras", icon="inventory_2")
                    ui.tab("timing", "Étiquettes & Timing", icon="schedule")
                    ui.tab("annulations", "Annulations", icon="cancel")
                    ui.tab("clientele", "Clientèle", icon="people")

                with ui.tab_panels(tabs, value="canaux", animated=False).classes("w-full bg-transparent p-0"):
                    # 1. Canaux
                    with ui.tab_panel("canaux").classes("p-0 flex flex-col gap-4"):
                        if r.par_canal:
                            with ui.card().props("flat bordered").classes("w-full rounded-lg p-3 sm:p-4 gap-2"):
                                ui.label("CA brut vs CA net et ADR par canal").classes("font-medium")
                                opts_c = options_echart_base(
                                    [c.canal for c in r.par_canal],
                                    [
                                        {
                                            "name": "CA Brut (€)",
                                            "type": "bar",
                                            "itemStyle": {"color": "#94a3b8"},
                                            "data": [round(c.ca_brut_centimes / 100, 2) for c in r.par_canal],
                                        },
                                        {
                                            "name": "CA Net (€)",
                                            "type": "bar",
                                            "itemStyle": {"color": "#1f4e5f"},
                                            "data": [round(c.ca_net_centimes / 100, 2) for c in r.par_canal],
                                        },
                                        {
                                            "name": "ADR Brut (€)",
                                            "type": "line",
                                            "yAxisIndex": 1,
                                            "itemStyle": {"color": "#c08a3e"},
                                            "data": [round(c.adr_brut_centimes / 100, 2) for c in r.par_canal],
                                        },
                                    ],
                                    [
                                        {"type": "value", "name": "CA (€)"},
                                        {"type": "value", "name": "ADR (€)"},
                                    ],
                                )
                                ui.echart(opts_c).classes("w-full h-64 min-w-0")
                        with ui.card().props("flat bordered").classes("w-full rounded-lg p-0 gap-0 overflow-hidden"):
                            if not r.par_canal:
                                etat_vide("public", "Aucune donnée canal sur cette période.")
                            else:
                                with ui.element("div").classes("w-full overflow-x-auto"):
                                    with ui.element("table").classes("recettes-table"):
                                        _entetes(
                                            (
                                                ("Canal", False),
                                                ("Résas", True),
                                                ("Nuits", True),
                                                ("CA Brut", True),
                                                ("Part CA", True),
                                                ("Comm.", True),
                                                ("CA Net", True),
                                                ("ADR Brut", True),
                                                ("ADR Net", True),
                                                ("ALOS", True),
                                                ("Lead (j)", True),
                                                ("Annul.", True),
                                            )
                                        )
                                        with ui.element("tbody"):
                                            for c in r.par_canal:
                                                with ui.element("tr"):
                                                    with ui.element("td").classes("font-medium"):
                                                        ui.label(c.canal)
                                                    with ui.element("td").classes("recettes-droite"):
                                                        ui.label(str(c.reservations))
                                                    with ui.element("td").classes("recettes-droite"):
                                                        ui.label(str(c.nuits))
                                                    with ui.element("td").classes("recettes-droite"):
                                                        ui.label(format_euros(c.ca_brut_centimes))
                                                    with ui.element("td").classes("recettes-droite"):
                                                        ui.label(format_pourcent(c.part_ca_pct))
                                                    with ui.element("td").classes("recettes-droite text-ardoise"):
                                                        ui.label(
                                                            f"{format_euros(c.commission_centimes)} "
                                                            f"({format_pourcent(c.taux_commission_pour_mille / 10)})"
                                                        )
                                                    with ui.element("td").classes("recettes-droite font-medium"):
                                                        ui.label(format_euros(c.ca_net_centimes))
                                                    with ui.element("td").classes("recettes-droite"):
                                                        ui.label(format_euros(c.adr_brut_centimes))
                                                    with ui.element("td").classes("recettes-droite"):
                                                        ui.label(format_euros(c.adr_net_centimes))
                                                    with ui.element("td").classes("recettes-droite"):
                                                        ui.label(f"{c.alos:.1f}".replace(".", ","))
                                                    with ui.element("td").classes("recettes-droite"):
                                                        ui.label(f"{c.lead_time_moyen_jours:.1f}".replace(".", ","))
                                                    with ui.element("td").classes("recettes-droite"):
                                                        ui.label(format_pourcent(c.taux_annulation_pct))

                    # 2. Chambres & Types
                    with ui.tab_panel("chambres").classes("p-0 flex flex-col gap-4"):
                        with ui.card().props("flat bordered").classes("w-full rounded-lg p-0 gap-0 overflow-hidden"):
                            with ui.row().classes("px-4 py-3 border-b border-slate-200"):
                                ui.label("Performance par type de chambre").classes("font-medium")
                            with ui.element("div").classes("w-full overflow-x-auto"):
                                with ui.element("table").classes("recettes-table"):
                                    _entetes(
                                        (
                                            ("Type", False),
                                            ("Chambres", True),
                                            ("Vend./Vendables", True),
                                            ("TO", True),
                                            ("CA", True),
                                            ("ADR", True),
                                            ("RevPAR", True),
                                            ("Prix défaut", True),
                                            ("Indice", True),
                                            ("Écarts type", True),
                                        )
                                    )
                                    with ui.element("tbody"):
                                        for t in r.par_type_chambre:
                                            with ui.element("tr"):
                                                with ui.element("td").classes("font-medium"):
                                                    ui.label(t.type_chambre)
                                                with ui.element("td").classes("recettes-droite"):
                                                    ui.label(str(t.nb_chambres))
                                                with ui.element("td").classes("recettes-droite"):
                                                    ui.label(f"{t.nuits_vendues}/{t.nuits_vendables}")
                                                with ui.element("td").classes("recettes-droite"):
                                                    ui.label(format_pourcent(t.taux_occupation))
                                                with ui.element("td").classes("recettes-droite font-medium"):
                                                    ui.label(format_euros(t.ca_centimes))
                                                with ui.element("td").classes("recettes-droite"):
                                                    ui.label(format_euros(t.adr_centimes))
                                                with ui.element("td").classes("recettes-droite"):
                                                    ui.label(format_euros(t.revpar_centimes))
                                                with ui.element("td").classes("recettes-droite text-ardoise"):
                                                    ui.label(
                                                        format_euros(t.prix_defaut_centimes)
                                                        if t.prix_defaut_centimes
                                                        else "—"
                                                    )
                                                with ui.element("td").classes("recettes-droite"):
                                                    ui.label(
                                                        format_pourcent(t.indice_tarifaire_pct)
                                                        if t.indice_tarifaire_pct
                                                        else "—"
                                                    )
                                                with ui.element("td").classes("recettes-droite"):
                                                    ui.label(str(t.ecarts_type) if t.ecarts_type else "—")

                        with ui.card().props("flat bordered").classes("w-full rounded-lg p-0 gap-0 overflow-hidden"):
                            with ui.row().classes("px-4 py-3 border-b border-slate-200"):
                                ui.label("Performance par chambre").classes("font-medium")
                            with ui.element("div").classes("w-full overflow-x-auto"):
                                with ui.element("table").classes("recettes-table"):
                                    _entetes(
                                        (
                                            ("Chambre", False),
                                            ("Étage", True),
                                            ("Type", False),
                                            ("Vend./Vendables", True),
                                            ("Bloquées", True),
                                            ("TO", True),
                                            ("CA", True),
                                            ("ADR", True),
                                        )
                                    )
                                    with ui.element("tbody"):
                                        for ch in r.par_chambre:
                                            with ui.element("tr"):
                                                with ui.element("td").classes("font-medium"):
                                                    ui.label(ch.chambre)
                                                with ui.element("td").classes("recettes-droite"):
                                                    ui.label(str(ch.etage))
                                                with ui.element("td"):
                                                    ui.label(ch.type_chambre)
                                                with ui.element("td").classes("recettes-droite"):
                                                    ui.label(f"{ch.nuits_vendues}/{ch.nuits_vendables}")
                                                with ui.element("td").classes("recettes-droite"):
                                                    ui.label(str(ch.nuits_bloquees) if ch.nuits_bloquees else "—")
                                                with ui.element("td").classes("recettes-droite"):
                                                    ui.label(format_pourcent(ch.taux_occupation))
                                                with ui.element("td").classes("recettes-droite font-medium"):
                                                    ui.label(format_euros(ch.ca_centimes))
                                                with ui.element("td").classes("recettes-droite"):
                                                    ui.label(format_euros(ch.adr_centimes))

                    # 3. Produits & Extras
                    with ui.tab_panel("produits").classes("p-0 flex flex-col gap-4"):
                        with ui.element("div").classes("w-full analyse-grille-duo"):
                            with (
                                ui.card().props("flat bordered").classes("w-full rounded-lg p-0 gap-0 overflow-hidden")
                            ):
                                with ui.row().classes("px-4 py-3 border-b border-slate-200"):
                                    ui.label("Ventilation par catégorie").classes("font-medium")
                                if not r.par_categorie_produit:
                                    etat_vide("category", "Aucune consommation sur cette période.")
                                else:
                                    with ui.element("table").classes("recettes-table"):
                                        _entetes(
                                            (("Catégorie", False), ("Qté", True), ("CA TTC", True), ("Part", True))
                                        )
                                        with ui.element("tbody"):
                                            for cat in r.par_categorie_produit:
                                                with ui.element("tr"):
                                                    with ui.element("td").classes("font-medium"):
                                                        ui.label(cat.libelle)
                                                    with ui.element("td").classes("recettes-droite"):
                                                        ui.label(str(cat.quantite))
                                                    with ui.element("td").classes("recettes-droite font-medium"):
                                                        ui.label(format_euros(cat.ca_ttc_centimes))
                                                    with ui.element("td").classes("recettes-droite"):
                                                        ui.label(format_pourcent(cat.part_extras_pct))

                            with ui.card().props("flat bordered").classes("w-full rounded-lg p-4 gap-2"):
                                ui.label("Captation Petit-déjeuner & Panier extras").classes("font-medium")
                                pdj = r.captation_petit_dejeuner
                                ui.label(
                                    f"Taux de captation PDJ : {format_pourcent(pdj.taux_captation_pct)} "
                                    f"({pdj.quantite_pdj} / {pdj.nuitees_personnes} nuitées-personnes)"
                                ).classes("text-sm")
                                ui.label(f"CA Petit-déjeuner : {format_euros(pdj.ca_pdj_centimes)}").classes("text-sm")
                                ui.label(
                                    f"Panier extras / réservation : {format_euros(r.panier_extras_par_resa_centimes)}"
                                ).classes("text-sm")
                                ui.label(
                                    f"Panier extras / nuitée-personne : "
                                    f"{format_euros(r.panier_extras_par_nuitee_pers_centimes)}"
                                ).classes("text-sm")

                        with ui.card().props("flat bordered").classes("w-full rounded-lg p-0 gap-0 overflow-hidden"):
                            with ui.row().classes("px-4 py-3 border-b border-slate-200"):
                                ui.label("Top produits & services").classes("font-medium")
                            if not r.par_produit:
                                etat_vide("inventory_2", "Aucun produit vendu sur cette période.")
                            else:
                                with ui.element("div").classes("w-full overflow-x-auto"):
                                    with ui.element("table").classes("recettes-table"):
                                        _entetes(
                                            (
                                                ("Produit", False),
                                                ("Catégorie", False),
                                                ("Qté", True),
                                                ("Résas", True),
                                                ("PU moyen", True),
                                                ("OTA / Sur place", True),
                                                ("CA TTC", True),
                                                ("Part", True),
                                            )
                                        )
                                        with ui.element("tbody"):
                                            for p in r.par_produit:
                                                with ui.element("tr"):
                                                    with ui.element("td").classes("font-medium"):
                                                        ui.label(p.libelle)
                                                    with ui.element("td"):
                                                        ui.label(p.categorie_libelle)
                                                    with ui.element("td").classes("recettes-droite"):
                                                        ui.label(str(p.quantite))
                                                    with ui.element("td").classes("recettes-droite"):
                                                        ui.label(str(p.nb_reservations))
                                                    with ui.element("td").classes("recettes-droite"):
                                                        ui.label(format_euros(p.pu_moyen_centimes))
                                                    with ui.element("td").classes("recettes-droite text-ardoise"):
                                                        ui.label(f"{p.qte_ota} / {p.qte_sur_place}")
                                                    with ui.element("td").classes("recettes-droite font-medium"):
                                                        ui.label(format_euros(p.ca_ttc_centimes))
                                                    with ui.element("td").classes("recettes-droite"):
                                                        ui.label(format_pourcent(p.part_extras_pct))

                    # 4. Étiquettes & Timing
                    with ui.tab_panel("timing").classes("p-0 flex flex-col gap-4"):
                        with ui.card().props("flat bordered").classes("w-full rounded-lg p-3 sm:p-4 gap-2"):
                            ui.label("Distribution du Lead Time (anticipation de réservation)").classes("font-medium")
                            opts_lt = options_echart_base(
                                [t.libelle for t in r.distribution_lead_time],
                                [
                                    {
                                        "name": "Réservations",
                                        "type": "bar",
                                        "itemStyle": {"color": "#1f4e5f"},
                                        "data": [t.reservations for t in r.distribution_lead_time],
                                    },
                                    {
                                        "name": "Taux d'annulation (%)",
                                        "type": "line",
                                        "yAxisIndex": 1,
                                        "itemStyle": {"color": "#c53030"},
                                        "data": [t.taux_annulation_pct for t in r.distribution_lead_time],
                                    },
                                ],
                                [
                                    {"type": "value", "name": "Résas"},
                                    {"type": "value", "name": "Annul. (%)", "min": 0, "max": 100},
                                ],
                            )
                            ui.echart(opts_lt).classes("w-full h-60 min-w-0")

                        with ui.element("div").classes("w-full analyse-grille-duo"):
                            with (
                                ui.card().props("flat bordered").classes("w-full rounded-lg p-0 gap-0 overflow-hidden")
                            ):
                                with ui.row().classes("px-4 py-3 border-b border-slate-200"):
                                    ui.label("Durée de séjour (ALOS)").classes("font-medium")
                                with ui.element("table").classes("recettes-table"):
                                    _entetes(
                                        (("Durée", False), ("Résas", True), ("Part", True), ("ADR", True), ("CA", True))
                                    )
                                    with ui.element("tbody"):
                                        for d in r.distribution_duree:
                                            with ui.element("tr"):
                                                with ui.element("td").classes("font-medium"):
                                                    ui.label(d.libelle)
                                                with ui.element("td").classes("recettes-droite"):
                                                    ui.label(str(d.reservations))
                                                with ui.element("td").classes("recettes-droite"):
                                                    ui.label(format_pourcent(d.part_pct))
                                                with ui.element("td").classes("recettes-droite"):
                                                    ui.label(format_euros(d.adr_centimes))
                                                with ui.element("td").classes("recettes-droite font-medium"):
                                                    ui.label(format_euros(d.ca_centimes))

                            with (
                                ui.card().props("flat bordered").classes("w-full rounded-lg p-0 gap-0 overflow-hidden")
                            ):
                                with ui.row().classes("px-4 py-3 border-b border-slate-200"):
                                    ui.label("Segments par étiquette").classes("font-medium")
                                if not r.par_etiquette:
                                    etat_vide("label", "Aucune donnée d'étiquette.")
                                else:
                                    with ui.element("div").classes("w-full overflow-x-auto"):
                                        with ui.element("table").classes("recettes-table"):
                                            _entetes(
                                                (
                                                    ("Étiquette", False),
                                                    ("Résas", True),
                                                    ("Nuits", True),
                                                    ("ADR", True),
                                                    ("CA Héb.", True),
                                                )
                                            )
                                            with ui.element("tbody"):
                                                for e in r.par_etiquette:
                                                    with ui.element("tr"):
                                                        with ui.element("td").classes("font-medium"):
                                                            ui.label(e.nom)
                                                        with ui.element("td").classes("recettes-droite"):
                                                            ui.label(str(e.reservations))
                                                        with ui.element("td").classes("recettes-droite"):
                                                            ui.label(str(e.nuits))
                                                        with ui.element("td").classes("recettes-droite"):
                                                            ui.label(format_euros(e.adr_centimes))
                                                        with ui.element("td").classes("recettes-droite font-medium"):
                                                            ui.label(format_euros(e.ca_hebergement_centimes))

                    # 5. Annulations & No-shows
                    with ui.tab_panel("annulations").classes("p-0 flex flex-col gap-4"):
                        ann = r.annulations
                        with ui.element("div").classes("w-full analyse-kpi-grille"):
                            carte_kpi_analyse(
                                "Taux d'annulation",
                                format_pourcent(ann.taux_annulation_pct),
                                f"{ann.nb_annulations} annulées / {ann.nb_reservations_totales}",
                                "cancel",
                                "negative",
                            )
                            carte_kpi_analyse(
                                "Taux de no-show",
                                format_pourcent(ann.taux_no_show_pct),
                                f"{ann.nb_no_shows} no-show(s)",
                                "person_off",
                                "warning",
                            )
                            carte_kpi_analyse(
                                "Nuits perdues",
                                str(ann.nuits_perdues),
                                "Sur la période",
                                "event_busy",
                                "ardoise",
                            )
                            carte_kpi_analyse(
                                "CA perdu estimé",
                                format_euros(ann.ca_perdu_centimes),
                                "Hébergement annulé / no-show",
                                "money_off",
                                "negative",
                            )

                        with ui.element("div").classes("w-full analyse-grille-duo"):
                            with (
                                ui.card().props("flat bordered").classes("w-full rounded-lg p-0 gap-0 overflow-hidden")
                            ):
                                with ui.row().classes("px-4 py-3 border-b border-slate-200"):
                                    ui.label("Par délai avant arrivée").classes("font-medium")
                                with ui.element("table").classes("recettes-table"):
                                    _entetes(
                                        (("Délai", False), ("Dossiers", True), ("Nuits", True), ("CA perdu", True))
                                    )
                                    with ui.element("tbody"):
                                        for d in ann.par_delai:
                                            with ui.element("tr"):
                                                with ui.element("td").classes("font-medium"):
                                                    ui.label(d.libelle)
                                                with ui.element("td").classes("recettes-droite"):
                                                    ui.label(str(d.reservations))
                                                with ui.element("td").classes("recettes-droite"):
                                                    ui.label(str(d.nuits))
                                                with ui.element("td").classes("recettes-droite font-medium"):
                                                    ui.label(format_euros(d.ca_centimes))

                            with (
                                ui.card().props("flat bordered").classes("w-full rounded-lg p-0 gap-0 overflow-hidden")
                            ):
                                with ui.row().classes("px-4 py-3 border-b border-slate-200"):
                                    ui.label("Par motif").classes("font-medium")
                                if not ann.par_motif:
                                    etat_vide("check_circle", "Aucune annulation sur cette période.")
                                else:
                                    with ui.element("table").classes("recettes-table"):
                                        _entetes((("Motif", False), ("Nombre", True), ("CA perdu", True)))
                                        with ui.element("tbody"):
                                            for motif, nb, ca_m in ann.par_motif:
                                                with ui.element("tr"):
                                                    with ui.element("td"):
                                                        ui.label(motif)
                                                    with ui.element("td").classes("recettes-droite"):
                                                        ui.label(str(nb))
                                                    with ui.element("td").classes("recettes-droite font-medium"):
                                                        ui.label(format_euros(ca_m))

                    # 6. Clientèle
                    with ui.tab_panel("clientele").classes("p-0 flex flex-col gap-4"):
                        cl = r.clientele
                        with ui.element("div").classes("w-full analyse-kpi-grille"):
                            carte_kpi_analyse(
                                "Nouveaux clients",
                                str(cl.nb_clients_nouveaux),
                                f"CA {format_euros(cl.ca_nouveaux_centimes)} · "
                                f"ADR {format_euros(cl.adr_nouveaux_centimes)}",
                                "person_add",
                                "primary",
                            )
                            carte_kpi_analyse(
                                "Clients récurrents",
                                str(cl.nb_clients_recurrents),
                                f"CA {format_euros(cl.ca_recurrents_centimes)} "
                                f"({format_pourcent(cl.part_ca_recurrents_pct)})",
                                "repeat",
                                "positive",
                            )
                            for dest in cl.par_destinataire:
                                carte_kpi_analyse(
                                    f"Factures {dest.libelle}",
                                    format_euros(dest.ca_ttc_centimes),
                                    f"{dest.factures} facture(s) · {format_pourcent(dest.part_pct)}",
                                    "receipt",
                                    "accent" if dest.libelle == "Professionnels" else "ardoise",
                                )

                        with ui.element("div").classes("w-full analyse-grille-duo"):
                            with (
                                ui.card().props("flat bordered").classes("w-full rounded-lg p-0 gap-0 overflow-hidden")
                            ):
                                with ui.row().classes("px-4 py-3 border-b border-slate-200"):
                                    ui.label("Top clients").classes("font-medium")
                                if not cl.top_clients:
                                    etat_vide("people", "Aucun client sur cette période.")
                                else:
                                    with ui.element("div").classes("w-full overflow-x-auto"):
                                        with ui.element("table").classes("recettes-table"):
                                            _entetes(
                                                (
                                                    ("Client", False),
                                                    ("Pays", False),
                                                    ("Séjours", True),
                                                    ("Nuits", True),
                                                    ("CA", True),
                                                    ("Dernière", True),
                                                )
                                            )
                                            with ui.element("tbody"):
                                                for c in cl.top_clients:
                                                    with ui.element("tr"):
                                                        with ui.element("td").classes("font-medium"):
                                                            ui.label(c.nom)
                                                        with ui.element("td"):
                                                            ui.label(c.pays)
                                                        with ui.element("td").classes("recettes-droite"):
                                                            ui.label(str(c.sejours))
                                                        with ui.element("td").classes("recettes-droite"):
                                                            ui.label(str(c.nuits))
                                                        with ui.element("td").classes("recettes-droite font-medium"):
                                                            ui.label(format_euros(c.ca_total_centimes))
                                                        with ui.element("td").classes(
                                                            "recettes-droite whitespace-nowrap"
                                                        ):
                                                            ui.label(date_courte(c.derniere_venue))

                            with (
                                ui.card().props("flat bordered").classes("w-full rounded-lg p-0 gap-0 overflow-hidden")
                            ):
                                with ui.row().classes("px-4 py-3 border-b border-slate-200"):
                                    ui.label("Répartition par pays").classes("font-medium")
                                if not cl.par_pays:
                                    etat_vide("public", "Aucun pays renseigné.")
                                else:
                                    with ui.element("table").classes("recettes-table"):
                                        _entetes(
                                            (
                                                ("Pays", False),
                                                ("Clients", True),
                                                ("Nuits", True),
                                                ("CA", True),
                                                ("Part", True),
                                            )
                                        )
                                        with ui.element("tbody"):
                                            for p in cl.par_pays:
                                                with ui.element("tr"):
                                                    with ui.element("td").classes("font-medium"):
                                                        ui.label(p.pays)
                                                    with ui.element("td").classes("recettes-droite"):
                                                        ui.label(str(p.clients))
                                                    with ui.element("td").classes("recettes-droite"):
                                                        ui.label(str(p.nuits))
                                                    with ui.element("td").classes("recettes-droite font-medium"):
                                                        ui.label(format_euros(p.ca_centimes))
                                                    with ui.element("td").classes("recettes-droite"):
                                                        ui.label(format_pourcent(p.part_pct))

            contenu()
    await ui.context.client.connected()
    if ui.context.client.is_deleted:
        return None
    await _recharger()
    return None
