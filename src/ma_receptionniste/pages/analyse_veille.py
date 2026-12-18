"""Page Analyse > Veille tarifaire & Compset (/analyse/veille-tarifaire)."""

from __future__ import annotations

import logging
from datetime import date

from fastapi.responses import PlainTextResponse, Response
from nicegui import app, ui

from ma_receptionniste.analyses.exports import generer_excel_veille
from ma_receptionniste.analyses.veille import (
    ErreurVeille,
    RapportVeille,
    charger_veille_tarifaire,
    creer_concurrent,
    definir_concurrent_actif,
    enregistrer_releve_tarif,
    importer_releves_csv,
    lister_concurrents,
    modele_csv_veille,
    supprimer_concurrent,
)
from ma_receptionniste.auth import est_admin_hotel_courant
from ma_receptionniste.facturation import aujourd_hui_hotel, centimes, format_euros
from ma_receptionniste.pages.analyses_communs import (
    MIME_CSV,
    carte_kpi_analyse,
    etat_chargement,
    etat_erreur_analyse,
    executer_route_admin,
    format_pourcent,
    options_echart_base,
    verifier_admin_page,
)
from ma_receptionniste.pages.layout import CHEMIN_ANALYSE_VEILLE, etat_vide, page
from ma_receptionniste.pages.theme import date_courte
from ma_receptionniste.recettes_exports import MIME_EXCEL
from ma_receptionniste.tenant import run_io

_LOGGER = logging.getLogger(__name__)


def _export_veille_xlsx(horizon: int = 60, type_chambre: str | None = None) -> Response:
    def _construire() -> Response:
        rapport = charger_veille_tarifaire(horizon_jours=horizon, type_chambre=type_chambre or None)
        return Response(
            generer_excel_veille(rapport),
            media_type=MIME_EXCEL,
            headers={
                "Cache-Control": "no-store",
                "Content-Disposition": f'attachment; filename="veille-tarifaire-{rapport.aujourd_hui:%Y%m%d}.xlsx"',
            },
        )

    return executer_route_admin(_construire)


def _export_modele_csv() -> Response:
    def _construire() -> Response:
        return Response(
            modele_csv_veille().encode("utf-8-sig"),
            media_type=MIME_CSV,
            headers={
                "Cache-Control": "no-store",
                "Content-Disposition": 'attachment; filename="modele-veille-tarifaire.csv"',
            },
        )

    return executer_route_admin(_construire)


def enregistrer_routes_veille() -> None:
    chemins = {getattr(route, "path", None) for route in app.routes}
    if "/analyse/veille-tarifaire/export.xlsx" not in chemins:
        app.add_api_route("/analyse/veille-tarifaire/export.xlsx", _export_veille_xlsx, methods=["GET"])
    if "/analyse/veille-tarifaire/modele.csv" not in chemins:
        app.add_api_route("/analyse/veille-tarifaire/modele.csv", _export_modele_csv, methods=["GET"])


enregistrer_routes_veille()


_COULEUR_SIGNAL = {
    "Compression": "negative",
    "Sous-évalué": "warning",
    "Aligné": "positive",
    "Au-dessus": "accent",
}


@ui.page(CHEMIN_ANALYSE_VEILLE, response_timeout=15.0)
async def analyse_veille() -> PlainTextResponse | None:
    refus = await verifier_admin_page()
    if refus is not None:
        return refus
    if ui.context.client.is_deleted:
        return None
    aujourd_hui = await run_io(aujourd_hui_hotel)
    if aujourd_hui is None or ui.context.client.is_deleted:
        return None

    etat: dict = {
        "horizon": 60,
        "type_chambre": "",
        "remboursable": "tous",
        "rapport": None,
        "erreur": None,
        "compset_charge": False,
    }

    with page(CHEMIN_ANALYSE_VEILLE, "Veille tarifaire", responsive=True):
        # Dialogue Gestion du Compset
        with (
            ui.dialog().mark("dialogue-compset") as dialogue_compset,
            ui.card().classes("w-[44rem] max-w-[96vw] max-h-[85vh] overflow-y-auto gap-3 p-4 sm:p-5"),
        ):
            ui.label("Gérer le Compset (concurrents)").classes("text-lg font-semibold")
            with ui.element("div").classes("w-full grid grid-cols-1 sm:grid-cols-4 gap-2 items-end"):
                inp_nom_c = ui.input("Nom du concurrent").classes("sm:col-span-2").mark("compset-nom")
                inp_etoiles = ui.number("Étoiles", min=1, max=5, step=1).classes("w-full").mark("compset-etoiles")
                inp_dist = (
                    ui.number("Distance (km)", min=0, step=0.1, format="%.1f").classes("w-full").mark("compset-dist")
                )

            async def _ajouter_conc() -> None:
                try:
                    et = int(inp_etoiles.value) if inp_etoiles.value is not None else None
                    dist = float(inp_dist.value) if inp_dist.value is not None else None
                    await run_io(creer_concurrent, inp_nom_c.value or "", etoiles=et, distance_km=dist)
                except (ErreurVeille, ValueError) as err:
                    ui.notify(str(err), type="warning")
                    return
                inp_nom_c.set_value("")
                inp_etoiles.set_value(None)
                inp_dist.set_value(None)
                ui.notify("Concurrent ajouté", type="positive")
                await liste_conc.refresh()
                await _recharger()

            ui.button("Ajouter au compset", icon="add", on_click=_ajouter_conc).props(
                "color=primary unelevated"
            ).classes("self-start").mark("btn-ajouter-concurrent")

            @ui.refreshable
            async def liste_conc() -> None:
                if not etat["compset_charge"]:
                    return
                concs = await run_io(lister_concurrents)
                if concs is None or ui.context.client.is_deleted:
                    return
                if not concs:
                    ui.label("Aucun concurrent configuré.").classes("text-sm text-ardoise py-2")
                    return
                with ui.element("table").classes("recettes-table"):
                    with ui.element("thead"):
                        with ui.element("tr"):
                            for lib, dr in (
                                ("Concurrent", False),
                                ("Étoiles", True),
                                ("Dist.", True),
                                ("Actif", False),
                                ("", True),
                            ):
                                th = ui.element("th")
                                if dr:
                                    th.classes("recettes-droite")
                                with th:
                                    ui.label(lib)
                    with ui.element("tbody"):
                        for c in concs:

                            async def _toggle(cid=c.id, act=not c.actif) -> None:
                                if cid is not None:
                                    await run_io(definir_concurrent_actif, cid, act)
                                    await liste_conc.refresh()
                                    await _recharger()

                            async def _suppr(cid=c.id) -> None:
                                if cid is not None:
                                    await run_io(supprimer_concurrent, cid)
                                    await liste_conc.refresh()
                                    await _recharger()

                            with ui.element("tr"):
                                with ui.element("td").classes("font-medium"):
                                    ui.label(c.nom)
                                with ui.element("td").classes("recettes-droite"):
                                    ui.label(f"{c.etoiles}★" if c.etoiles else "—")
                                with ui.element("td").classes("recettes-droite"):
                                    ui.label(
                                        f"{c.distance_km_dixiemes / 10:.1f} km".replace(".", ",")
                                        if c.distance_km_dixiemes is not None
                                        else "—"
                                    )
                                with ui.element("td"):
                                    ui.label("Actif" if c.actif else "Inactif")
                                with ui.element("td").classes("recettes-droite"):
                                    ui.button("Basculer", on_click=_toggle).props("flat dense color=primary")
                                    ui.button(icon="delete", on_click=_suppr).props("flat round dense color=negative")

            await liste_conc()
            with ui.row().classes("w-full justify-end"):
                ui.button("Fermer", on_click=dialogue_compset.close).props("flat color=ardoise")

        async def _ouvrir_compset() -> None:
            etat["compset_charge"] = True
            await liste_conc.refresh()
            dialogue_compset.open()

        # Dialogue Saisie manuelle d'un relevé
        with (
            ui.dialog().mark("dialogue-releve") as dialogue_releve,
            ui.card().classes("w-[32rem] max-w-[96vw] gap-3 p-4 sm:p-5"),
        ):
            ui.label("Saisir un relevé tarifaire").classes("text-lg font-semibold")
            sel_conc_rel = ui.select({}, label="Concurrent").classes("w-full").mark("releve-concurrent")
            inp_date_rel = (
                ui.input("Date de séjour", value=aujourd_hui.isoformat())
                .props("type=date")
                .classes("w-full")
                .mark("releve-date")
            )
            inp_type_rel = ui.input("Type de chambre", value="Standard").classes("w-full").mark("releve-type")
            inp_prix_rel = ui.number("Prix (€)", min=0, step=1, format="%.2f").classes("w-full").mark("releve-prix")
            chk_complet = ui.checkbox("Complet").mark("releve-complet")
            chk_remb = ui.checkbox("Tarif remboursable", value=True).mark("releve-remboursable")

            async def _ouvrir_releve() -> None:
                concs = await run_io(lister_concurrents, actifs_seulement=True)
                if not concs:
                    ui.notify("Ajoutez d'abord un concurrent au compset.", type="warning")
                    return
                sel_conc_rel.set_options({c.id: c.nom for c in concs if c.id is not None})
                sel_conc_rel.set_value(concs[0].id)
                dialogue_releve.open()

            async def _sauver_releve() -> None:
                try:
                    if not sel_conc_rel.value:
                        raise ErreurVeille("Sélectionnez un concurrent.")
                    d_sej = date.fromisoformat(str(inp_date_rel.value).strip())
                    prix_c = None if chk_complet.value else centimes(inp_prix_rel.value or 0)
                    await run_io(
                        enregistrer_releve_tarif,
                        int(sel_conc_rel.value),
                        d_sej,
                        prix_centimes=prix_c,
                        complet=bool(chk_complet.value),
                        type_chambre=inp_type_rel.value or "Standard",
                        remboursable=bool(chk_remb.value),
                        source="Manuel",
                    )
                except (ErreurVeille, ValueError) as err:
                    ui.notify(str(err), type="warning")
                    return
                ui.notify("Relevé enregistré", type="positive")
                dialogue_releve.close()
                await _recharger()

            with ui.row().classes("w-full justify-end gap-2"):
                ui.button("Annuler", on_click=dialogue_releve.close).props("flat color=ardoise")
                ui.button("Enregistrer", on_click=_sauver_releve).props("color=primary unelevated").mark(
                    "btn-sauver-releve"
                )

        # Dialogue Import CSV
        with (
            ui.dialog().mark("dialogue-import-csv") as dialogue_csv,
            ui.card().classes("w-[44rem] max-w-[96vw] gap-3 p-4 sm:p-5"),
        ):
            ui.label("Importer des relevés tarifaires (CSV)").classes("text-lg font-semibold")
            ui.label(
                "Colonnes attendues : concurrent;date_sejour;prix;complet;type_chambre;remboursable;date_releve;source"
            ).classes("text-xs text-ardoise")
            zone_csv = (
                ui.textarea("Coller un contenu CSV")
                .classes("w-full font-mono text-xs")
                .props("rows=7")
                .mark("textarea-csv-veille")
            )

            async def _executer_import_csv(texte_csv: str) -> None:
                res = await run_io(importer_releves_csv, texte_csv)
                if res is None:
                    return
                if res.erreurs:
                    ui.notify(
                        f"{res.importes} relevé(s) importé(s), {len(res.erreurs)} erreur(s) : {res.erreurs[0]}",
                        type="warning",
                    )
                else:
                    ui.notify(
                        f"{res.importes} relevé(s) importé(s) ({res.concurrents_crees} concurrent(s) créé(s)).",
                        type="positive",
                    )
                dialogue_csv.close()
                zone_csv.set_value("")
                await liste_conc.refresh()
                await _recharger()

            async def _on_upload(e) -> None:
                raw = await e.file.read()
                await _executer_import_csv(raw.decode("utf-8-sig", errors="replace"))

            ui.upload(label="Déposer un fichier .csv", auto_upload=True, on_upload=_on_upload).props(
                "accept=.csv flat bordered"
            ).classes("w-full")

            with ui.row().classes("w-full justify-between items-center flex-wrap gap-2"):
                ui.link("Télécharger le modèle CSV", "/analyse/veille-tarifaire/modele.csv").classes(
                    "text-xs text-primary no-underline hover:underline"
                )
                with ui.row().classes("gap-2"):
                    ui.button("Annuler", on_click=dialogue_csv.close).props("flat color=ardoise")
                    ui.button(
                        "Importer le texte CSV",
                        icon="upload",
                        on_click=lambda: _executer_import_csv(zone_csv.value or ""),
                    ).props("color=primary unelevated").mark("btn-importer-csv-veille")

        with ui.column().classes("w-full gap-4 min-w-0 analyse-conteneur"):
            with ui.card().props("flat bordered").classes("w-full rounded-lg p-3 sm:p-4 gap-3 min-w-0 max-w-full"):
                with ui.row().classes("w-full items-end justify-between gap-2 flex-wrap"):
                    with ui.row().classes("items-end gap-2 flex-wrap"):
                        sel_horizon = ui.select(
                            {30: "30 jours", 60: "60 jours", 90: "90 jours"},
                            label="Horizon",
                            value=etat["horizon"],
                        ).classes("w-32")
                        sel_remb = ui.select(
                            {"tous": "Tous", "oui": "Remboursable", "non": "Non remboursable"},
                            label="Condition",
                            value=etat["remboursable"],
                        ).classes("w-44")
                    with ui.row().classes("items-center gap-2 flex-wrap"):
                        ui.button("Compset", icon="hotel", on_click=_ouvrir_compset).props(
                            "outline dense color=primary"
                        ).mark("btn-gerer-compset")
                        ui.button("Saisir un relevé", icon="add", on_click=_ouvrir_releve).props(
                            "outline dense color=primary"
                        ).mark("btn-saisir-releve")
                        ui.button("Importer CSV", icon="upload_file", on_click=dialogue_csv.open).props(
                            "outline dense color=primary"
                        ).mark("btn-ouvrir-import-csv")
                        btn_xlsx = (
                            ui.button("Exporter Excel", icon="table_view", on_click=lambda: _telecharger())
                            .props("outline dense color=primary")
                            .mark("veille-export-excel")
                        )

            async def _recharger() -> None:
                if not await run_io(est_admin_hotel_courant):
                    ui.navigate.to("/login")
                    return
                remb_param = None if etat["remboursable"] == "tous" else (etat["remboursable"] == "oui")
                try:
                    r = await run_io(
                        charger_veille_tarifaire,
                        int(etat["horizon"]),
                        type_chambre=etat["type_chambre"] or None,
                        remboursable=remb_param,
                        aujourd_hui=aujourd_hui,
                    )
                except Exception:
                    _LOGGER.exception("Erreur lors du chargement de la page Veille tarifaire")
                    if not ui.context.client.is_deleted:
                        etat["erreur"] = "Impossible de charger la veille tarifaire."
                        etat["rapport"] = None
                        await contenu.refresh()
                    return
                if r is None or ui.context.client.is_deleted:
                    return
                etat["erreur"] = None
                etat["rapport"] = r
                await contenu.refresh()

            async def _changer_horizon(e) -> None:
                if e.value:
                    etat["horizon"] = int(e.value)
                    await _recharger()

            async def _changer_remb(e) -> None:
                if e.value:
                    etat["remboursable"] = str(e.value)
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
                    r: RapportVeille = etat["rapport"]
                    data = await run_io(generer_excel_veille, r)
                finally:
                    if not btn_xlsx.is_deleted:
                        btn_xlsx.props(remove="loading")
                if data is not None and not ui.context.client.is_deleted:
                    ui.download.content(
                        data, filename=f"veille-tarifaire-{r.aujourd_hui:%Y%m%d}.xlsx", media_type=MIME_EXCEL
                    )

            sel_horizon.on_value_change(_changer_horizon)
            sel_remb.on_value_change(_changer_remb)

            @ui.refreshable
            def contenu() -> None:
                if etat["erreur"]:
                    etat_erreur_analyse(etat["erreur"], _recharger)
                    return
                r: RapportVeille | None = etat["rapport"]
                if r is None:
                    etat_chargement("Chargement de la veille tarifaire…")
                    return
                actifs = [c for c in r.concurrents if c.actif and c.id is not None]

                with ui.element("div").classes("w-full analyse-kpi-grille"):
                    carte_kpi_analyse(
                        "Écart moyen vs médiane",
                        f"{r.ecart_moyen_mediane_pct:+.1f} %".replace(".", ","),
                        f"Sur {r.nb_jours_releves} jour(s) relevé(s)",
                        "compare_arrows",
                        "primary",
                    )
                    carte_kpi_analyse(
                        "Jours en compression",
                        str(r.nb_jours_compression),
                        "Concurrence majoritairement complète",
                        "whatshot",
                        "negative" if r.nb_jours_compression else "ardoise",
                    )
                    carte_kpi_analyse(
                        "Jours sous-évalués",
                        str(r.nb_jours_sous_evalues),
                        "≥ 10 % sous la médiane",
                        "trending_down",
                        "warning" if r.nb_jours_sous_evalues else "ardoise",
                    )
                    carte_kpi_analyse(
                        "Jours au-dessus",
                        str(r.nb_jours_au_dessus),
                        "≥ 10 % au-dessus de la médiane",
                        "trending_up",
                        "accent" if r.nb_jours_au_dessus else "ardoise",
                    )

                with (
                    ui.card()
                    .props("flat bordered")
                    .classes("w-full max-w-full rounded-lg p-3 sm:p-4 gap-2 min-w-0 overflow-hidden")
                ):
                    ui.label("Notre tarif vs Médiane / Min / Max Compset").classes("font-medium")
                    opts_v = options_echart_base(
                        [j.jour.strftime("%d/%m") for j in r.lignes],
                        [
                            {
                                "name": "Notre tarif (€)",
                                "type": "line",
                                "smooth": True,
                                "itemStyle": {"color": "#1f4e5f"},
                                "data": [
                                    round(j.notre_tarif_centimes / 100, 2) if j.notre_tarif_centimes else None
                                    for j in r.lignes
                                ],
                            },
                            {
                                "name": "Médiane compset (€)",
                                "type": "line",
                                "smooth": True,
                                "itemStyle": {"color": "#c08a3e"},
                                "data": [
                                    round(j.mediane_compset_centimes / 100, 2) if j.mediane_compset_centimes else None
                                    for j in r.lignes
                                ],
                            },
                            {
                                "name": "Min compset (€)",
                                "type": "line",
                                "smooth": True,
                                "lineStyle": {"type": "dashed"},
                                "itemStyle": {"color": "#2f855a"},
                                "data": [
                                    round(j.min_compset_centimes / 100, 2) if j.min_compset_centimes else None
                                    for j in r.lignes
                                ],
                            },
                            {
                                "name": "Max compset (€)",
                                "type": "line",
                                "smooth": True,
                                "lineStyle": {"type": "dashed"},
                                "itemStyle": {"color": "#c53030"},
                                "data": [
                                    round(j.max_compset_centimes / 100, 2) if j.max_compset_centimes else None
                                    for j in r.lignes
                                ],
                            },
                        ],
                        {"type": "value", "name": "€"},
                    )
                    ui.echart(opts_v).classes("w-full h-64 min-w-0")

                with ui.card().props("flat bordered").classes("w-full max-w-full rounded-lg p-0 gap-0 overflow-hidden"):
                    if not actifs:
                        etat_vide("radar", "Ajoutez des concurrents via « Compset » ou importez un fichier CSV.")
                    else:
                        with ui.element("div").classes("w-full overflow-x-auto"):
                            with ui.element("table").classes("recettes-table"):
                                with ui.element("thead"):
                                    with ui.element("tr"):
                                        cols = [
                                            ("Date", False),
                                            ("Notre tarif", True),
                                            ("TO", True),
                                            ("Médiane", True),
                                            ("Écart", True),
                                            ("Rang", True),
                                            ("Signal", False),
                                        ] + [(c.nom, True) for c in actifs]
                                        for lib, dr in cols:
                                            th = ui.element("th")
                                            if dr:
                                                th.classes("recettes-droite")
                                            with th:
                                                ui.label(lib)
                                with ui.element("tbody"):
                                    for j in r.lignes:
                                        with ui.element("tr"):
                                            with ui.element("td").classes("font-medium whitespace-nowrap"):
                                                ui.label(date_courte(j.jour))
                                            with ui.element("td").classes("recettes-droite font-medium"):
                                                ui.label(
                                                    format_euros(j.notre_tarif_centimes)
                                                    if j.notre_tarif_centimes
                                                    else "—"
                                                )
                                            with ui.element("td").classes("recettes-droite"):
                                                ui.label(format_pourcent(j.taux_occupation))
                                            with ui.element("td").classes("recettes-droite"):
                                                ui.label(
                                                    format_euros(j.mediane_compset_centimes)
                                                    if j.mediane_compset_centimes
                                                    else "—"
                                                )
                                            with ui.element("td").classes("recettes-droite"):
                                                ui.label(
                                                    f"{j.ecart_mediane_pct:+.1f} %".replace(".", ",")
                                                    if j.ecart_mediane_pct is not None
                                                    else "—"
                                                )
                                            with ui.element("td").classes("recettes-droite"):
                                                ui.label(j.rang_tarifaire)
                                            with ui.element("td"):
                                                if j.signal in _COULEUR_SIGNAL:
                                                    c_sig = _COULEUR_SIGNAL[j.signal]
                                                    ui.badge(j.signal).props(f"color={c_sig}-soft text-color={c_sig}")
                                                else:
                                                    ui.label("—").classes("text-ardoise")
                                            for c in actifs:
                                                tarif = j.tarifs_concurrents.get(c.id)
                                                with ui.element("td").classes("recettes-droite"):
                                                    if tarif is None:
                                                        ui.label("—").classes("text-ardoise")
                                                    elif tarif.complet:
                                                        ui.badge("Complet").props(
                                                            "color=negative-soft text-color=negative"
                                                        )
                                                    else:
                                                        ui.label(format_euros(tarif.prix_centimes or 0))

            contenu()
    await ui.context.client.connected()
    if ui.context.client.is_deleted:
        return None
    await _recharger()
    return None
