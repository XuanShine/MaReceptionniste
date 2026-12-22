"""Page Analyse > Trésorerie & Audit (/analyse/tresorerie)."""

from __future__ import annotations

import logging
from datetime import timedelta

from fastapi.responses import HTMLResponse, PlainTextResponse, Response
from nicegui import app, ui

from ma_receptionniste.analyses.communs import PERIODES_ANALYSE, bornes_periode
from ma_receptionniste.analyses.exports import generer_excel_balance_agee, generer_excel_taxe_sejour
from ma_receptionniste.analyses.tresorerie import RapportTresorerie, charger_tresorerie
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
from ma_receptionniste.pages.layout import CHEMIN_ANALYSE_TRESORERIE, etat_vide, page
from ma_receptionniste.pages.theme import date_courte
from ma_receptionniste.recettes_exports import MIME_EXCEL
from ma_receptionniste.tenant import run_io

_LOGGER = logging.getLogger(__name__)
_PAS_PAGINATION = 100


def _export_balance_xlsx(destinataire: str = "tous") -> Response:
    def _construire() -> Response:
        auj = aujourd_hui_hotel()
        rapport = charger_tresorerie(auj.replace(day=1), auj, aujourd_hui=auj, filtre_destinataire=destinataire)
        return Response(
            generer_excel_balance_agee(rapport),
            media_type=MIME_EXCEL,
            headers={
                "Cache-Control": "no-store",
                "Content-Disposition": f'attachment; filename="balance-agee-{auj:%Y%m%d}.xlsx"',
            },
        )

    return executer_route_admin(_construire)


def _export_taxe_xlsx(
    periode: str = "mois_en_cours",
    debut: str | None = None,
    fin: str | None = None,
) -> Response:
    def _construire() -> Response:
        try:
            d_deb, d_fin = parser_bornes_dates(debut, fin)
            if d_deb is None or d_fin is None:
                _, d_deb, d_fin_ex = bornes_periode(periode, aujourd_hui_hotel())
                d_fin = d_fin_ex - timedelta(days=1)
            rapport = charger_tresorerie(d_deb, d_fin)
        except ValueError as err:
            return PlainTextResponse(str(err), status_code=400)
        return Response(
            generer_excel_taxe_sejour(rapport),
            media_type=MIME_EXCEL,
            headers={
                "Cache-Control": "no-store",
                "Content-Disposition": f'attachment; filename="declaration-taxe-sejour-{d_deb:%Y%m%d}.xlsx"',
            },
        )

    return executer_route_admin(_construire)


def enregistrer_routes_tresorerie() -> None:
    chemins = {getattr(route, "path", None) for route in app.routes}
    if "/analyse/tresorerie/balance-agee.xlsx" not in chemins:
        app.add_api_route("/analyse/tresorerie/balance-agee.xlsx", _export_balance_xlsx, methods=["GET"])
    if "/analyse/tresorerie/taxe-sejour.xlsx" not in chemins:
        app.add_api_route("/analyse/tresorerie/taxe-sejour.xlsx", _export_taxe_xlsx, methods=["GET"])


enregistrer_routes_tresorerie()


def _entetes(colonnes: tuple[tuple[str, bool], ...]) -> None:
    with ui.element("thead"):
        with ui.element("tr"):
            for lib, dr in colonnes:
                th = ui.element("th")
                if dr:
                    th.classes("recettes-droite")
                with th:
                    ui.label(lib)


@ui.page(CHEMIN_ANALYSE_TRESORERIE, response_timeout=15.0)
async def analyse_tresorerie() -> HTMLResponse | None:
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
        "destinataire": "tous",
        "rapport": None,
        "erreur": None,
        "filtre_audit": "Toutes",
        "limite_acomptes": _PAS_PAGINATION,
        "limite_creances": _PAS_PAGINATION,
    }

    with page(CHEMIN_ANALYSE_TRESORERIE, "Trésorerie & Audit", responsive=True):
        with ui.column().classes("w-full gap-4 min-w-0 analyse-conteneur"):
            with ui.card().props("flat bordered").classes("w-full rounded-lg p-3 sm:p-4 gap-3 min-w-0 max-w-full"):
                with ui.row().classes("w-full items-end justify-between gap-2 flex-wrap"):
                    with ui.row().classes("items-end gap-2 flex-wrap"):
                        sel_periode = ui.select(PERIODES_ANALYSE, label="Période", value=etat["periode"]).classes(
                            "w-48"
                        )
                        inp_deb = ui.input("Du", value=etat["debut"].isoformat()).props("type=date").classes("w-40")
                        inp_fin = ui.input("Au", value=etat["fin"].isoformat()).props("type=date").classes("w-40")
                        sel_dest = ui.select(
                            {"tous": "Tous", "particulier": "Particuliers", "professionnel": "Professionnels"},
                            label="Balance âgée",
                            value=etat["destinataire"],
                        ).classes("w-40")
                        ui.button("Appliquer", icon="check", on_click=lambda: _appliquer_dates()).props(
                            "outline dense color=primary"
                        )
                    with ui.row().classes("items-center gap-2 flex-wrap"):
                        btn_bal = (
                            ui.button("Balance âgée (.xlsx)", icon="table_view", on_click=lambda: _dl_balance())
                            .props("outline dense color=primary")
                            .mark("tresorerie-export-balance")
                        )
                        btn_taxe = (
                            ui.button("Taxe séjour (.xlsx)", icon="table_view", on_click=lambda: _dl_taxe())
                            .props("outline dense color=primary")
                            .mark("tresorerie-export-taxe")
                        )

            async def _recharger() -> None:
                if not await run_io(est_admin_hotel_courant):
                    ui.navigate.to("/login")
                    return
                try:
                    r = await run_io(
                        charger_tresorerie,
                        etat["debut"],
                        etat["fin"],
                        aujourd_hui=aujourd_hui,
                        filtre_destinataire=etat["destinataire"],
                    )
                except Exception:
                    _LOGGER.exception("Erreur lors du chargement de la page Trésorerie & Audit")
                    if not ui.context.client.is_deleted:
                        etat["erreur"] = "Impossible de charger les données de trésorerie."
                        etat["rapport"] = None
                        await contenu.refresh()
                    return
                if r is None or ui.context.client.is_deleted:
                    return
                etat["erreur"] = None
                etat["rapport"] = r
                etat["limite_acomptes"] = _PAS_PAGINATION
                etat["limite_creances"] = _PAS_PAGINATION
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

            async def _changer_dest(e) -> None:
                if e.value:
                    etat["destinataire"] = str(e.value)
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

            async def _dl_balance() -> None:
                if etat["rapport"] is None:
                    ui.notify("Chargement des données en cours…", type="info")
                    return
                btn_bal.props("loading")
                try:
                    if not await run_io(est_admin_hotel_courant):
                        ui.navigate.to("/login")
                        return
                    data = await run_io(generer_excel_balance_agee, etat["rapport"])
                finally:
                    if not btn_bal.is_deleted:
                        btn_bal.props(remove="loading")
                if data is not None and not ui.context.client.is_deleted:
                    ui.download.content(data, filename=f"balance-agee-{aujourd_hui:%Y%m%d}.xlsx", media_type=MIME_EXCEL)

            async def _dl_taxe() -> None:
                if etat["rapport"] is None:
                    ui.notify("Chargement des données en cours…", type="info")
                    return
                btn_taxe.props("loading")
                try:
                    if not await run_io(est_admin_hotel_courant):
                        ui.navigate.to("/login")
                        return
                    data = await run_io(generer_excel_taxe_sejour, etat["rapport"])
                finally:
                    if not btn_taxe.is_deleted:
                        btn_taxe.props(remove="loading")
                if data is not None and not ui.context.client.is_deleted:
                    ui.download.content(
                        data,
                        filename=f"declaration-taxe-sejour-{etat['debut']:%Y%m%d}.xlsx",
                        media_type=MIME_EXCEL,
                    )

            sel_periode.on_value_change(_changer_periode)
            sel_dest.on_value_change(_changer_dest)

            @ui.refreshable
            def contenu() -> None:
                if etat["erreur"]:
                    etat_erreur_analyse(etat["erreur"], _recharger)
                    return
                r: RapportTresorerie | None = etat["rapport"]
                if r is None:
                    etat_chargement("Chargement de la trésorerie et de l'audit…")
                    return
                enc = r.encaissements
                aud = r.audit
                with ui.tabs().props("dense no-caps active-color=primary indicator-color=primary") as tabs:
                    ui.tab("encaissements", "Encaissements & Acomptes", icon="payments")
                    ui.tab("balance", "Balance âgée", icon="account_balance")
                    ui.tab("taxe", "Taxe de séjour", icon="receipt_long")
                    ui.tab("audit", "Contrôle & Audit", icon="policy")

                with ui.tab_panels(tabs, value="encaissements", animated=False).classes("w-full bg-transparent p-0"):
                    # 1. Encaissements & Acomptes détenus
                    with ui.tab_panel("encaissements").classes("p-0 flex flex-col gap-4"):
                        with ui.element("div").classes("w-full analyse-kpi-grille"):
                            carte_kpi_analyse(
                                "Total encaissé",
                                format_euros(enc.total_centimes),
                                f"{enc.nb_reglements} règlement(s) · Panier {format_euros(enc.panier_moyen_centimes)}",
                                "payments",
                                "primary",
                            )
                            carte_kpi_analyse(
                                "Acomptes reçus",
                                format_euros(enc.acomptes_centimes),
                                "Encaissés avant arrivée",
                                "savings",
                                "positive",
                            )
                            carte_kpi_analyse(
                                "Remboursements",
                                format_euros(enc.remboursements_centimes),
                                "Règlements négatifs",
                                "money_off",
                                "negative" if enc.remboursements_centimes < 0 else "ardoise",
                            )
                            carte_kpi_analyse(
                                "Acomptes détenus (jour J)",
                                format_euros(r.total_acomptes_detenus_centimes),
                                f"{len(r.acomptes_detenus)} réservation(s) future(s)",
                                "account_balance_wallet",
                                "accent",
                            )

                        with ui.card().props("flat bordered").classes("w-full rounded-lg p-3 sm:p-4 gap-2"):
                            ui.label("Flux d'encaissements par date réelle de paiement").classes("font-medium")
                            opts_e = options_echart_base(
                                [p.label for p in enc.serie],
                                [
                                    {
                                        "name": "Encaissements (€)",
                                        "type": "bar",
                                        "itemStyle": {"color": "#1f4e5f"},
                                        "data": [round(p.encaissements_centimes / 100, 2) for p in enc.serie],
                                    },
                                    {
                                        "name": "Remboursements (€)",
                                        "type": "bar",
                                        "itemStyle": {"color": "#c53030"},
                                        "data": [round(p.remboursements_centimes / 100, 2) for p in enc.serie],
                                    },
                                ],
                                {"type": "value", "name": "€"},
                            )
                            ui.echart(opts_e).classes("w-full h-60 min-w-0")

                        with ui.element("div").classes("w-full analyse-grille-duo"):
                            with (
                                ui.card().props("flat bordered").classes("w-full rounded-lg p-0 gap-0 overflow-hidden")
                            ):
                                with ui.row().classes("px-4 py-3 border-b border-slate-200"):
                                    ui.label("Par mode de paiement").classes("font-medium")
                                if not enc.par_mode:
                                    etat_vide("payments", "Aucun règlement sur cette période.")
                                else:
                                    with ui.element("table").classes("recettes-table"):
                                        _entetes((("Mode", False), ("Type", False), ("Montant", True), ("Part", True)))
                                        with ui.element("tbody"):
                                            for m in enc.par_mode:
                                                with ui.element("tr"):
                                                    with ui.element("td").classes("font-medium"):
                                                        ui.label(m.libelle)
                                                    with ui.element("td"):
                                                        ui.label("OTA" if m.est_ota else "Direct")
                                                    with ui.element("td").classes("recettes-droite font-medium"):
                                                        ui.label(format_euros(m.montant_centimes))
                                                    with ui.element("td").classes("recettes-droite"):
                                                        ui.label(format_pourcent(m.part_pct))

                            with (
                                ui.card().props("flat bordered").classes("w-full rounded-lg p-0 gap-0 overflow-hidden")
                            ):
                                with ui.row().classes("px-4 py-3 border-b border-slate-200"):
                                    ui.label("Registre des acomptes détenus").classes("font-medium")
                                if not r.acomptes_detenus:
                                    etat_vide("savings", "Aucun acompte en attente de séjour.")
                                else:

                                    @ui.refreshable
                                    def table_acomptes() -> None:
                                        limite = etat["limite_acomptes"]
                                        visibles = r.acomptes_detenus[:limite]
                                        with ui.element("div").classes("w-full overflow-x-auto"):
                                            with ui.element("table").classes("recettes-table"):
                                                _entetes(
                                                    (
                                                        ("Réservation", False),
                                                        ("Arrivée", False),
                                                        ("Statut", False),
                                                        ("Acompte", True),
                                                    )
                                                )
                                                with ui.element("tbody"):
                                                    for a in visibles:
                                                        with ui.element("tr"):
                                                            with ui.element("td"):
                                                                ui.link(
                                                                    f"#{a.reservation_id} · {a.client}",
                                                                    f"/reservations/{a.reservation_uuid}",
                                                                ).classes("text-primary no-underline hover:underline")
                                                            with ui.element("td").classes("whitespace-nowrap"):
                                                                ui.label(date_courte(a.date_arrivee))
                                                            with ui.element("td"):
                                                                ui.label(a.statut_libelle)
                                                            with ui.element("td").classes(
                                                                "recettes-droite font-medium"
                                                            ):
                                                                ui.label(format_euros(a.montant_acompte_centimes))
                                        if len(r.acomptes_detenus) > limite:

                                            def _plus_acomptes() -> None:
                                                etat["limite_acomptes"] += _PAS_PAGINATION
                                                table_acomptes.refresh()

                                            with ui.row().classes(
                                                "w-full items-center justify-between px-4 py-2"
                                                " border-t border-slate-200"
                                            ):
                                                ui.label(
                                                    f"Affichage de {len(visibles)} sur"
                                                    f" {len(r.acomptes_detenus)} acomptes"
                                                ).classes("text-xs text-ardoise")
                                                ui.button(
                                                    f"Afficher {_PAS_PAGINATION} de plus",
                                                    on_click=_plus_acomptes,
                                                ).props("flat dense no-caps color=primary")

                                    table_acomptes()

                    # 2. Balance âgée
                    with ui.tab_panel("balance").classes("p-0 flex flex-col gap-4"):
                        with ui.element("div").classes("w-full analyse-kpi-grille"):
                            for tr in r.tranches_balance:
                                carte_kpi_analyse(
                                    tr.libelle,
                                    format_euros(tr.montant_centimes),
                                    f"{tr.nb_dossiers} dossier(s)",
                                    "schedule",
                                    "negative"
                                    if tr.cle in ("61_90", "plus_90") and tr.montant_centimes > 0
                                    else "primary",
                                )

                        with ui.card().props("flat bordered").classes("w-full rounded-lg p-0 gap-0 overflow-hidden"):
                            with ui.row().classes("px-4 py-3 border-b border-slate-200 justify-between items-center"):
                                ui.label("Détail des créances").classes("font-medium")
                                ui.label(f"Total : {format_euros(r.total_balance_agee_centimes)}").classes(
                                    "text-sm font-semibold text-primary tabular-nums"
                                )
                            if not r.creances:
                                etat_vide("check_circle", "Aucune créance impayée.")
                            else:

                                @ui.refreshable
                                def table_creances() -> None:
                                    limite = etat["limite_creances"]
                                    visibles = r.creances[:limite]
                                    with ui.element("div").classes("w-full overflow-x-auto"):
                                        with ui.element("table").classes("recettes-table"):
                                            _entetes(
                                                (
                                                    ("Réservation", False),
                                                    ("Type", False),
                                                    ("Échéance", False),
                                                    ("Retard", True),
                                                    ("Tranche", False),
                                                    ("Dû", True),
                                                    ("Réglé", True),
                                                    ("Solde", True),
                                                )
                                            )
                                            with ui.element("tbody"):
                                                for c in visibles:
                                                    with ui.element("tr"):
                                                        with ui.element("td"):
                                                            ui.link(
                                                                f"#{c.reservation_id} · {c.client}",
                                                                f"/reservations/{c.reservation_uuid}",
                                                            ).classes("text-primary no-underline hover:underline")
                                                        with ui.element("td"):
                                                            ui.label(c.destinataire_type)
                                                        with ui.element("td").classes("whitespace-nowrap"):
                                                            ui.label(date_courte(c.date_echeance))
                                                        with ui.element("td").classes("recettes-droite"):
                                                            txt_ret = f"{c.jours_retard} j" if c.jours_retard else "—"
                                                            ui.label(txt_ret)
                                                        with ui.element("td"):
                                                            ui.label(c.tranche_libelle)
                                                        with ui.element("td").classes("recettes-droite"):
                                                            ui.label(format_euros(c.montant_du_centimes))
                                                        with ui.element("td").classes("recettes-droite"):
                                                            ui.label(format_euros(c.montant_regle_centimes))
                                                        with ui.element("td").classes(
                                                            "recettes-droite font-semibold text-negative"
                                                        ):
                                                            ui.label(format_euros(c.solde_centimes))
                                    if len(r.creances) > limite:

                                        def _plus_creances() -> None:
                                            etat["limite_creances"] += _PAS_PAGINATION
                                            table_creances.refresh()

                                        with ui.row().classes(
                                            "w-full items-center justify-between px-4 py-2 border-t border-slate-200"
                                        ):
                                            ui.label(
                                                f"Affichage de {len(visibles)} sur {len(r.creances)} créances"
                                            ).classes("text-xs text-ardoise")
                                            ui.button(
                                                f"Afficher {_PAS_PAGINATION} de plus",
                                                on_click=_plus_creances,
                                            ).props("flat dense no-caps color=primary")

                                table_creances()

                    # 3. Taxe de séjour
                    with ui.tab_panel("taxe").classes("p-0 flex flex-col gap-4"):
                        with ui.element("div").classes("w-full analyse-kpi-grille"):
                            carte_kpi_analyse(
                                "À reverser (Établissement)",
                                format_euros(r.total_taxe_etablissement_centimes),
                                r.libelle_periode,
                                "account_balance",
                                "primary",
                            )
                            carte_kpi_analyse(
                                "Collectée par Plateformes",
                                format_euros(r.total_taxe_plateformes_centimes),
                                "Pour déclaration séparée",
                                "public",
                                "accent",
                            )

                        with ui.card().props("flat bordered").classes("w-full rounded-lg p-0 gap-0 overflow-hidden"):
                            if not r.declaration_taxe_sejour:
                                etat_vide("receipt_long", "Aucune ligne de taxe de séjour sur cette période.")
                            else:
                                with ui.element("div").classes("w-full overflow-x-auto"):
                                    with ui.element("table").classes("recettes-table"):
                                        _entetes(
                                            (
                                                ("Collecteur", False),
                                                ("Tarif", False),
                                                ("PU", True),
                                                ("Séjours", True),
                                                ("Nuitées taxées", True),
                                                ("Adultes / Enf.", True),
                                                ("Montant", True),
                                            )
                                        )
                                        with ui.element("tbody"):
                                            for t in r.declaration_taxe_sejour:
                                                with ui.element("tr"):
                                                    with ui.element("td"):
                                                        ui.label(t.collecteur)
                                                    with ui.element("td").classes("font-medium"):
                                                        ui.label(t.libelle)
                                                    with ui.element("td").classes("recettes-droite"):
                                                        ui.label(format_euros(t.prix_unitaire_centimes))
                                                    with ui.element("td").classes("recettes-droite"):
                                                        ui.label(str(t.nb_sejours))
                                                    with ui.element("td").classes("recettes-droite"):
                                                        ui.label(str(t.nuitees_taxees))
                                                    with ui.element("td").classes("recettes-droite text-ardoise"):
                                                        ui.label(f"{t.adultes} / {t.enfants}")
                                                    with ui.element("td").classes("recettes-droite font-medium"):
                                                        ui.label(format_euros(t.montant_centimes))

                    # 4. Contrôle interne & Audit
                    with ui.tab_panel("audit").classes("p-0 flex flex-col gap-4"):
                        with ui.element("div").classes("w-full analyse-kpi-grille"):
                            carte_kpi_analyse(
                                "Avoirs émis",
                                str(aud.nb_avoirs),
                                format_euros(aud.montant_avoirs_centimes),
                                "receipt_long",
                                "warning" if aud.nb_avoirs else "ardoise",
                            )
                            carte_kpi_analyse(
                                "Factures remplacées",
                                str(aud.nb_factures_remplacees),
                                "Sur la période",
                                "find_replace",
                                "ardoise",
                            )
                            carte_kpi_analyse(
                                "Remises / lignes nég.",
                                str(aud.nb_remises_negatives),
                                format_euros(aud.montant_remises_centimes),
                                "local_offer",
                                "accent" if aud.nb_remises_negatives else "ardoise",
                            )
                            carte_kpi_analyse(
                                "Remboursements",
                                str(aud.nb_remboursements),
                                format_euros(aud.montant_remboursements_centimes),
                                "money_off",
                                "negative" if aud.nb_remboursements else "ardoise",
                            )

                        with ui.card().props("flat bordered").classes("w-full rounded-lg p-0 gap-0 overflow-hidden"):
                            with ui.row().classes("px-4 py-3 border-b border-slate-200"):
                                ui.label("Opérations sensibles par utilisateur").classes("font-medium")
                            if not aud.par_utilisateur:
                                etat_vide("verified_user", "Aucune opération sensible enregistrée.")
                            else:
                                with ui.element("div").classes("w-full overflow-x-auto"):
                                    with ui.element("table").classes("recettes-table"):
                                        _entetes(
                                            (
                                                ("Utilisateur", False),
                                                ("Total", True),
                                                ("Règl. suppr.", True),
                                                ("Règl. modif.", True),
                                                ("Conso suppr.", True),
                                                ("Conso modif.", True),
                                                ("Séj. suppr.", True),
                                                ("Annul./No-show", True),
                                            )
                                        )
                                        with ui.element("tbody"):
                                            for u in aud.par_utilisateur:
                                                with ui.element("tr"):
                                                    with ui.element("td").classes("font-medium"):
                                                        ui.label(u.auteur)
                                                    with ui.element("td").classes("recettes-droite font-semibold"):
                                                        ui.label(str(u.total))
                                                    with ui.element("td").classes("recettes-droite"):
                                                        ui.label(str(u.suppressions_reglements))
                                                    with ui.element("td").classes("recettes-droite"):
                                                        ui.label(str(u.modifications_reglements))
                                                    with ui.element("td").classes("recettes-droite"):
                                                        ui.label(str(u.suppressions_consos))
                                                    with ui.element("td").classes("recettes-droite"):
                                                        ui.label(str(u.modifications_consos))
                                                    with ui.element("td").classes("recettes-droite"):
                                                        ui.label(str(u.suppressions_sejours))
                                                    with ui.element("td").classes("recettes-droite"):
                                                        ui.label(str(u.annulations_noshows))

                        with ui.card().props("flat bordered").classes("w-full rounded-lg p-0 gap-0 overflow-hidden"):
                            with ui.row().classes(
                                "px-4 py-3 border-b border-slate-200 items-center justify-between flex-wrap gap-2"
                            ):
                                ui.label("Journal détaillé").classes("font-medium")
                                cats = ["Toutes"] + sorted({j.categorie for j in aud.journal})
                                sel_cat = ui.select(cats, value=etat["filtre_audit"]).classes("w-56")

                                def _changer_cat(e) -> None:
                                    etat["filtre_audit"] = e.value or "Toutes"
                                    table_journal.refresh()

                                sel_cat.on_value_change(_changer_cat)

                            @ui.refreshable
                            def table_journal() -> None:
                                lignes = [
                                    j
                                    for j in aud.journal
                                    if etat["filtre_audit"] == "Toutes" or j.categorie == etat["filtre_audit"]
                                ]
                                if not lignes:
                                    etat_vide("history", "Aucune entrée.")
                                    return
                                with ui.element("div").classes("w-full max-h-96 overflow-auto"):
                                    with ui.element("table").classes("recettes-table"):
                                        _entetes(
                                            (
                                                ("Date", False),
                                                ("Auteur", False),
                                                ("Catégorie", False),
                                                ("Description", False),
                                                ("Résa", False),
                                            )
                                        )
                                        with ui.element("tbody"):
                                            for j in lignes:
                                                with ui.element("tr"):
                                                    with ui.element("td").classes("whitespace-nowrap"):
                                                        ui.label(f"{date_courte(j.date_operation)} {j.heure}")
                                                    with ui.element("td"):
                                                        ui.label(j.auteur)
                                                    with ui.element("td"):
                                                        ui.label(j.categorie)
                                                    with ui.element("td"):
                                                        ui.label(j.description)
                                                    with ui.element("td"):
                                                        if j.reservation_uuid:
                                                            ui.link(
                                                                f"#{j.reservation_id}",
                                                                f"/reservations/{j.reservation_uuid}",
                                                            ).classes("text-primary no-underline hover:underline")
                                                        else:
                                                            ui.label("—")

                            table_journal()

            contenu()
    await ui.context.client.connected()
    if ui.context.client.is_deleted:
        return None
    await _recharger()
    return None
