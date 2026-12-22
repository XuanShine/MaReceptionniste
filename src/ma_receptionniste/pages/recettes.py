"""Page « Recettes » et routes de téléchargement PDF / Excel."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date

from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from nicegui import app, ui

from ma_receptionniste.auth import est_admin_hotel_courant, lire_session
from ma_receptionniste.facturation import PdfIndisponible, aujourd_hui_hotel, format_euros, libelle_taux
from ma_receptionniste.page_erreur import reponse_acces_refuse
from ma_receptionniste.pages.layout import CHEMIN_RECETTES, etat_vide, page
from ma_receptionniste.pages.theme import date_courte
from ma_receptionniste.recettes import (
    DetailPrestationReservation,
    DetailReglementRecette,
    DetailReservationRecette,
    DetailResteAEncaisser,
    DetailTaxeSejourReservation,
    DetailTvaReservation,
    RapportRecettes,
    charger_rapport_recettes,
    decaler_mois,
    periode_annee_courante,
    periode_annee_precedente,
    periode_mois_courant,
    periode_mois_precedent,
)
from ma_receptionniste.recettes_exports import (
    MIME_EXCEL,
    MIME_PDF,
    generer_excel_recettes,
    generer_pdf_recettes,
)
from ma_receptionniste.tenant import contexte_hotel, run_io

_MSG_ACCES_REFUSE = "Accès réservé aux administrateurs actifs."

_RACCOURCIS: tuple[tuple[str, str, Callable[[date], tuple[date, date]], str], ...] = (
    ("mois_precedent", "Mois précédent", periode_mois_precedent, "recettes-raccourci-mois-precedent"),
    ("mois_courant", "Mois en cours", periode_mois_courant, "recettes-raccourci-mois-courant"),
    ("annee_courante", "Année en cours", periode_annee_courante, "recettes-raccourci-annee-courante"),
    ("annee_precedente", "Année précédente", periode_annee_precedente, "recettes-raccourci-annee-precedente"),
)


def _parser_bornes(debut: str | None, fin: str | None) -> tuple[date | None, date | None]:
    if debut is None and fin is None:
        return None, None
    if not debut or not fin:
        raise ValueError("Indiquez les dates de début et de fin.")
    try:
        d_debut = date.fromisoformat(debut.strip())
        d_fin = date.fromisoformat(fin.strip())
    except ValueError as erreur:
        raise ValueError("Format de date invalide (AAAA-MM-JJ attendu).") from erreur
    if d_debut > d_fin:
        raise ValueError("La date de début doit être antérieure ou égale à la date de fin.")
    return d_debut, d_fin


def _exporter_route(debut: str | None, fin: str | None, *, format_export: str) -> Response:
    etat = lire_session()
    if etat is None or etat.hotel_id is None:
        return RedirectResponse("/login", status_code=303)
    with contexte_hotel(etat.hotel_id):
        if not est_admin_hotel_courant():
            return reponse_acces_refuse(_MSG_ACCES_REFUSE)
        try:
            d_debut, d_fin = _parser_bornes(debut, fin)
        except ValueError as erreur:
            return PlainTextResponse(str(erreur), status_code=400)
        try:
            rapport = charger_rapport_recettes(d_debut, d_fin)
        except ValueError as erreur:
            return PlainTextResponse(str(erreur), status_code=400)
        if format_export == "pdf":
            try:
                contenu = generer_pdf_recettes(rapport)
            except PdfIndisponible as erreur:
                return PlainTextResponse(str(erreur), status_code=503)
            media_type = MIME_PDF
            extension = "pdf"
        else:
            contenu = generer_excel_recettes(rapport)
            media_type = MIME_EXCEL
            extension = "xlsx"
    return Response(
        contenu,
        media_type=media_type,
        headers={
            "Cache-Control": "no-store",
            "Content-Disposition": f'attachment; filename="recettes-{rapport.slug_periode}.{extension}"',
        },
    )


def _export_pdf(debut: str | None = None, fin: str | None = None) -> Response:
    return _exporter_route(debut, fin, format_export="pdf")


def _export_excel(debut: str | None = None, fin: str | None = None) -> Response:
    return _exporter_route(debut, fin, format_export="xlsx")


def enregistrer_routes_recettes() -> None:
    """Enregistre les routes d'export de manière idempotente (notamment après reset NiceGUI)."""
    chemins = {getattr(route, "path", None) for route in app.routes}
    for chemin, vue in (
        ("/recettes/export.pdf", _export_pdf),
        ("/recettes/export.xlsx", _export_excel),
    ):
        if chemin not in chemins:
            app.add_api_route(chemin, vue, methods=["GET"])


enregistrer_routes_recettes()


@ui.page(CHEMIN_RECETTES)
async def recettes() -> HTMLResponse | None:
    if not await run_io(est_admin_hotel_courant):
        return reponse_acces_refuse(_MSG_ACCES_REFUSE)
    if ui.context.client.is_deleted:
        return None
    aujourd_hui = await run_io(aujourd_hui_hotel)
    if aujourd_hui is None or ui.context.client.is_deleted:
        return None
    debut_defaut, fin_defaut = periode_mois_precedent(aujourd_hui)
    rapport_initial = await run_io(charger_rapport_recettes, debut_defaut, fin_defaut)
    if rapport_initial is None or ui.context.client.is_deleted:
        return None

    etat: dict = {
        "debut": debut_defaut,
        "fin": fin_defaut,
        "rapport": rapport_initial,
    }

    with page(CHEMIN_RECETTES, "Recettes", responsive=True):
        with (
            ui.dialog().mark("dialogue-detail-recettes") as dialogue_detail,
            ui.card().classes("w-[60rem] max-w-[95vw] gap-3 p-4 sm:p-5"),
        ):
            titre_detail = ui.label("").classes("text-lg font-semibold")
            sous_titre_detail = ui.label("").classes("text-xs text-ardoise")
            zone_detail = ui.column().classes("w-full max-h-[65vh] overflow-y-auto gap-2")
            with ui.row().classes("w-full justify-end pt-1"):
                ui.button("Fermer", on_click=dialogue_detail.close).props("flat color=ardoise").mark(
                    "fermer-detail-recettes"
                )

        def _ouvrir_detail(titre: str, sous_titre: str, remplir: Callable[[], None]) -> None:
            titre_detail.set_text(titre)
            sous_titre_detail.set_text(sous_titre)
            zone_detail.clear()
            with zone_detail:
                remplir()
            dialogue_detail.open()

        def _ouvrir_detail_reservations(
            titre: str,
            items: tuple[DetailReservationRecette, ...],
            *,
            colonne_valeur: str = "TTC",
        ) -> None:
            def remplir() -> None:
                if not items:
                    etat_vide("receipt_long", "Aucune réservation correspondante.")
                    return
                with ui.element("div").classes("w-full overflow-x-auto"):
                    with ui.element("table").classes("recettes-table"):
                        with ui.element("thead"):
                            with ui.element("tr"):
                                for lib, droite in (
                                    ("Réservation", False),
                                    ("Chambres", False),
                                    ("Statut", False),
                                    ("Séjour", False),
                                    ("HT", True),
                                    ("TVA", True),
                                    (colonne_valeur, True),
                                    ("Taxe séjour", True),
                                ):
                                    th = ui.element("th")
                                    if droite:
                                        th.classes("recettes-droite")
                                    with th:
                                        ui.label(lib)
                        with ui.element("tbody"):
                            for r in items:
                                with ui.element("tr").mark(f"detail-reservation-{r.reservation_id}"):
                                    with ui.element("td"):
                                        ui.link(
                                            f"#{r.reservation_id} · {r.client}",
                                            f"/reservations/{r.reservation_uuid}",
                                        ).classes("text-primary font-medium no-underline hover:underline")
                                    with ui.element("td"):
                                        ui.label(r.chambres)
                                    with ui.element("td"):
                                        ui.label(r.statut_libelle)
                                    with ui.element("td"):
                                        ui.label(f"{date_courte(r.date_arrivee)} → {date_courte(r.date_depart)}")
                                    with ui.element("td").classes("recettes-droite"):
                                        ui.label(format_euros(r.total_ht_centimes))
                                    with ui.element("td").classes("recettes-droite"):
                                        ui.label(format_euros(r.total_tva_centimes))
                                    with ui.element("td").classes("recettes-droite font-medium"):
                                        ui.label(format_euros(r.total_ttc_centimes))
                                    with ui.element("td").classes("recettes-droite"):
                                        ui.label(
                                            format_euros(r.taxe_etablissement_centimes + r.taxe_plateformes_centimes)
                                        )

            _ouvrir_detail(
                titre,
                f"{etat['rapport'].libelle_periode} · {len(items)} réservation{'s' if len(items) > 1 else ''}",
                remplir,
            )

        def _ouvrir_detail_prestation(
            titre: str, items: tuple[DetailPrestationReservation, ...], total_ttc: int
        ) -> None:
            def remplir() -> None:
                if not items:
                    etat_vide("receipt_long", "Aucune réservation correspondante.")
                    return
                with ui.element("div").classes("w-full overflow-x-auto"):
                    with ui.element("table").classes("recettes-table"):
                        with ui.element("thead"):
                            with ui.element("tr"):
                                for lib, droite in (
                                    ("Réservation", False),
                                    ("Chambres", False),
                                    ("Statut", False),
                                    ("Arrivée", False),
                                    ("Quantité", True),
                                    ("HT", True),
                                    ("TVA", True),
                                    ("TTC", True),
                                ):
                                    th = ui.element("th")
                                    if droite:
                                        th.classes("recettes-droite")
                                    with th:
                                        ui.label(lib)
                        with ui.element("tbody"):
                            for d in items:
                                with ui.element("tr").mark(f"detail-prestation-res-{d.reservation_id}"):
                                    with ui.element("td"):
                                        ui.link(
                                            f"#{d.reservation_id} · {d.client}",
                                            f"/reservations/{d.reservation_uuid}",
                                        ).classes("text-primary font-medium no-underline hover:underline")
                                    with ui.element("td"):
                                        ui.label(d.chambres)
                                    with ui.element("td"):
                                        ui.label(d.statut_libelle)
                                    with ui.element("td"):
                                        ui.label(date_courte(d.date_arrivee))
                                    with ui.element("td").classes("recettes-droite"):
                                        ui.label(str(d.quantite))
                                    with ui.element("td").classes("recettes-droite"):
                                        ui.label(format_euros(d.ht_centimes))
                                    with ui.element("td").classes("recettes-droite"):
                                        ui.label(format_euros(d.tva_centimes))
                                    with ui.element("td").classes("recettes-droite font-medium"):
                                        ui.label(format_euros(d.ttc_centimes))

            _ouvrir_detail(
                titre,
                f"{etat['rapport'].libelle_periode} · {len(items)} réservation{'s' if len(items) > 1 else ''} · "
                f"Total TTC {format_euros(total_ttc)}",
                remplir,
            )

        def _ouvrir_detail_tva(titre: str, items: tuple[DetailTvaReservation, ...], total_tva: int) -> None:
            def remplir() -> None:
                if not items:
                    etat_vide("receipt_long", "Aucune réservation correspondante.")
                    return
                with ui.element("div").classes("w-full overflow-x-auto"):
                    with ui.element("table").classes("recettes-table"):
                        with ui.element("thead"):
                            with ui.element("tr"):
                                for lib, droite in (
                                    ("Réservation", False),
                                    ("Chambres", False),
                                    ("Statut", False),
                                    ("Arrivée", False),
                                    ("Base HT", True),
                                    ("TVA", True),
                                    ("TTC", True),
                                ):
                                    th = ui.element("th")
                                    if droite:
                                        th.classes("recettes-droite")
                                    with th:
                                        ui.label(lib)
                        with ui.element("tbody"):
                            for d in items:
                                with ui.element("tr").mark(f"detail-tva-res-{d.reservation_id}"):
                                    with ui.element("td"):
                                        ui.link(
                                            f"#{d.reservation_id} · {d.client}",
                                            f"/reservations/{d.reservation_uuid}",
                                        ).classes("text-primary font-medium no-underline hover:underline")
                                    with ui.element("td"):
                                        ui.label(d.chambres)
                                    with ui.element("td"):
                                        ui.label(d.statut_libelle)
                                    with ui.element("td"):
                                        ui.label(date_courte(d.date_arrivee))
                                    with ui.element("td").classes("recettes-droite"):
                                        ui.label(format_euros(d.base_ht_centimes))
                                    with ui.element("td").classes("recettes-droite font-medium"):
                                        ui.label(format_euros(d.montant_tva_centimes))
                                    with ui.element("td").classes("recettes-droite"):
                                        ui.label(format_euros(d.montant_ttc_centimes))

            _ouvrir_detail(
                titre,
                f"{etat['rapport'].libelle_periode} · {len(items)} réservation{'s' if len(items) > 1 else ''} · "
                f"Total TVA {format_euros(total_tva)}",
                remplir,
            )

        def _ouvrir_detail_taxe(
            titre: str, items: tuple[DetailTaxeSejourReservation, ...], total_taxe: int
        ) -> None:
            def remplir() -> None:
                if not items:
                    etat_vide("account_balance", "Aucune taxe de séjour sur cette sélection.")
                    return
                with ui.element("div").classes("w-full overflow-x-auto"):
                    with ui.element("table").classes("recettes-table"):
                        with ui.element("thead"):
                            with ui.element("tr"):
                                for lib, droite in (
                                    ("Réservation", False),
                                    ("Chambres", False),
                                    ("Collecteur", False),
                                    ("Arrivée", False),
                                    ("Quantité", True),
                                    ("Montant", True),
                                ):
                                    th = ui.element("th")
                                    if droite:
                                        th.classes("recettes-droite")
                                    with th:
                                        ui.label(lib)
                        with ui.element("tbody"):
                            for d in items:
                                with ui.element("tr").mark(f"detail-taxe-res-{d.reservation_id}"):
                                    with ui.element("td"):
                                        ui.link(
                                            f"#{d.reservation_id} · {d.client}",
                                            f"/reservations/{d.reservation_uuid}",
                                        ).classes("text-primary font-medium no-underline hover:underline")
                                    with ui.element("td"):
                                        ui.label(d.chambres)
                                    with ui.element("td"):
                                        ui.label(d.collecteur_libelle)
                                    with ui.element("td"):
                                        ui.label(date_courte(d.date_arrivee))
                                    with ui.element("td").classes("recettes-droite"):
                                        ui.label(str(d.quantite))
                                    with ui.element("td").classes("recettes-droite font-medium"):
                                        ui.label(format_euros(d.montant_centimes))

            _ouvrir_detail(
                titre,
                f"{etat['rapport'].libelle_periode} · {len(items)} ligne{'s' if len(items) > 1 else ''} · "
                f"Total {format_euros(total_taxe)}",
                remplir,
            )

        def _ouvrir_detail_reglements(
            titre: str, items: tuple[DetailReglementRecette, ...], total_regle: int
        ) -> None:
            def remplir() -> None:
                if not items:
                    etat_vide("payments", "Aucun règlement correspondant.")
                    return
                with ui.element("div").classes("w-full overflow-x-auto"):
                    with ui.element("table").classes("recettes-table"):
                        with ui.element("thead"):
                            with ui.element("tr"):
                                for lib, droite in (
                                    ("Date règlement", False),
                                    ("Mode", False),
                                    ("Nature", False),
                                    ("Réservation", False),
                                    ("Arrivée", False),
                                    ("Montant", True),
                                ):
                                    th = ui.element("th")
                                    if droite:
                                        th.classes("recettes-droite")
                                    with th:
                                        ui.label(lib)
                        with ui.element("tbody"):
                            for d in items:
                                with ui.element("tr").mark(f"detail-reglement-{d.reglement_id}"):
                                    with ui.element("td"):
                                        ui.label(date_courte(d.date_reglement))
                                    with ui.element("td"):
                                        ui.label(d.mode_libelle)
                                    with ui.element("td"):
                                        ui.label(d.nature_libelle)
                                    with ui.element("td"):
                                        ui.link(
                                            f"#{d.reservation_id} · {d.client}",
                                            f"/reservations/{d.reservation_uuid}",
                                        ).classes("text-primary font-medium no-underline hover:underline")
                                    with ui.element("td"):
                                        ui.label(date_courte(d.date_arrivee))
                                    with ui.element("td").classes("recettes-droite font-medium"):
                                        ui.label(format_euros(d.montant_centimes))

            _ouvrir_detail(
                titre,
                f"{etat['rapport'].libelle_periode} · {len(items)} règlement{'s' if len(items) > 1 else ''} · "
                f"Total {format_euros(total_regle)}",
                remplir,
            )

        def _ouvrir_detail_restes(
            titre: str, sous_titre: str, items: tuple[DetailResteAEncaisser, ...]
        ) -> None:
            def remplir() -> None:
                if not items:
                    etat_vide("check_circle", "Aucun reste à encaisser sur cette sélection.")
                    return
                with ui.element("div").classes("w-full overflow-x-auto"):
                    with ui.element("table").classes("recettes-table"):
                        with ui.element("thead"):
                            with ui.element("tr"):
                                for lib, droite in (
                                    ("Réservation", False),
                                    ("Chambres", False),
                                    ("Statut", False),
                                    ("Séjour", False),
                                    ("Montant dû", True),
                                    ("Réglé", True),
                                    ("Reste à encaisser", True),
                                ):
                                    th = ui.element("th")
                                    if droite:
                                        th.classes("recettes-droite")
                                    with th:
                                        ui.label(lib)
                        with ui.element("tbody"):
                            for d in items:
                                with ui.element("tr").mark(f"detail-reste-res-{d.reservation_id}"):
                                    with ui.element("td"):
                                        ui.link(
                                            f"#{d.reservation_id} · {d.client}",
                                            f"/reservations/{d.reservation_uuid}",
                                        ).classes("text-primary font-medium no-underline hover:underline")
                                    with ui.element("td"):
                                        ui.label(d.chambres)
                                    with ui.element("td"):
                                        ui.label(d.statut_libelle)
                                    with ui.element("td"):
                                        ui.label(f"{date_courte(d.date_arrivee)} → {date_courte(d.date_depart)}")
                                    with ui.element("td").classes("recettes-droite"):
                                        ui.label(format_euros(d.montant_du_centimes))
                                    with ui.element("td").classes("recettes-droite"):
                                        ui.label(format_euros(d.montant_regle_centimes))
                                    with ui.element("td").classes("recettes-droite font-semibold text-negative"):
                                        ui.label(format_euros(d.reste_centimes))

            _ouvrir_detail(titre, sous_titre, remplir)

        conteneur = ui.column().classes("w-full gap-4 min-w-0 recettes-conteneur")
        with conteneur:
            # Barre de période et exports
            with ui.card().props("flat bordered").classes("w-full rounded-lg p-3 sm:p-4 gap-3 min-w-0 max-w-full"):
                with ui.row().classes("w-full items-center justify-between gap-3 flex-wrap"):
                    with ui.row().classes("items-center gap-1.5 flex-wrap"):
                        ui.button(
                            icon="chevron_left",
                            on_click=lambda: _decaler(-1),
                        ).props("flat round dense color=ardoise").tooltip("Mois précédent").mark(
                            "recettes-mois-precedent"
                        )
                        libelle_periode_lbl = (
                            ui.label(rapport_initial.libelle_periode)
                            .classes("text-base font-semibold text-slate-800 min-w-[10rem] text-center")
                            .mark("recettes-libelle-periode")
                        )
                        ui.button(
                            icon="chevron_right",
                            on_click=lambda: _decaler(1),
                        ).props("flat round dense color=ardoise").tooltip("Mois suivant").mark(
                            "recettes-mois-suivant"
                        )

                    boutons_raccourcis: dict[str, tuple[ui.button, Callable[[date], tuple[date, date]]]] = {}
                    with ui.row().classes("items-center gap-1.5 flex-wrap"):
                        for cle, libelle, fn_periode, marque in _RACCOURCIS:
                            btn = (
                                ui.button(libelle, on_click=lambda _, fn=fn_periode: _selectionner_raccourci(fn))
                                .props("dense")
                                .mark(marque)
                            )
                            boutons_raccourcis[cle] = (btn, fn_periode)

                    with ui.row().classes("items-center gap-2 flex-wrap ml-auto"):
                        btn_pdf = (
                            ui.button("Exporter PDF", icon="picture_as_pdf", on_click=lambda: _telecharger_pdf())
                            .props("outline dense color=primary")
                            .mark("recettes-export-pdf")
                        )
                        btn_excel = (
                            ui.button("Exporter Excel", icon="table_view", on_click=lambda: _telecharger_excel())
                            .props("outline dense color=primary")
                            .mark("recettes-export-excel")
                        )

                with ui.row().classes(
                    "w-full items-center justify-between gap-3 flex-wrap pt-1 border-t border-slate-100"
                ):
                    with ui.row().classes("items-end gap-2 flex-wrap"):
                        champ_debut = (
                            ui.input("Du", value=etat["debut"].isoformat())
                            .props("type=date")
                            .classes("w-40")
                            .mark("recettes-date-debut")
                        )
                        champ_fin = (
                            ui.input("Au", value=etat["fin"].isoformat())
                            .props("type=date")
                            .classes("w-40")
                            .mark("recettes-date-fin")
                        )
                        ui.button("Appliquer", icon="check", on_click=lambda: _appliquer_dates()).props(
                            "outline dense color=primary"
                        ).mark("recettes-appliquer-dates")

                    resume_periode_lbl = ui.label("").classes("text-xs text-ardoise")

            def _maj_barre() -> None:
                rapport: RapportRecettes = etat["rapport"]
                libelle_periode_lbl.set_text(rapport.libelle_periode)
                champ_debut.set_value(etat["debut"].isoformat())
                champ_fin.set_value(etat["fin"].isoformat())
                n = rapport.nb_reservations
                resume_periode_lbl.set_text(
                    f"Du {rapport.date_debut:%d/%m/%Y} au {rapport.date_fin:%d/%m/%Y} · "
                    f"{n} réservation{'s' if n > 1 else ''}"
                )
                for btn, fn_periode in boutons_raccourcis.values():
                    if (etat["debut"], etat["fin"]) == fn_periode(aujourd_hui):
                        btn.props("color=primary unelevated", remove="outline")
                    else:
                        btn.props("outline color=ardoise", remove="unelevated")

            async def _charger_et_rafraichir(nouveau_debut: date, nouvelle_fin: date) -> None:
                if not await run_io(est_admin_hotel_courant):
                    ui.navigate.to("/login")
                    return
                if ui.context.client.is_deleted:
                    return
                rapport = await run_io(charger_rapport_recettes, nouveau_debut, nouvelle_fin)
                if rapport is None or ui.context.client.is_deleted:
                    return
                etat["debut"] = nouveau_debut
                etat["fin"] = nouvelle_fin
                etat["rapport"] = rapport
                _maj_barre()
                await contenu_rapport.refresh()

            async def _decaler(delta_mois: int) -> None:
                nouveau_debut, nouvelle_fin = decaler_mois(etat["debut"], delta_mois)
                await _charger_et_rafraichir(nouveau_debut, nouvelle_fin)

            async def _selectionner_raccourci(fn_periode: Callable[[date], tuple[date, date]]) -> None:
                nouveau_debut, nouvelle_fin = fn_periode(aujourd_hui)
                await _charger_et_rafraichir(nouveau_debut, nouvelle_fin)

            async def _appliquer_dates() -> None:
                try:
                    nouveau_debut, nouvelle_fin = _parser_bornes(champ_debut.value, champ_fin.value)
                except ValueError as erreur:
                    ui.notify(str(erreur), type="warning")
                    return
                if nouveau_debut is None or nouvelle_fin is None:
                    ui.notify("Indiquez les dates de début et de fin.", type="warning")
                    return
                await _charger_et_rafraichir(nouveau_debut, nouvelle_fin)

            async def _telecharger_pdf() -> None:
                btn_pdf.props("loading")
                try:
                    if not await run_io(est_admin_hotel_courant):
                        ui.navigate.to("/login")
                        return
                    if ui.context.client.is_deleted:
                        return
                    rapport: RapportRecettes = etat["rapport"]
                    contenu = await run_io(generer_pdf_recettes, rapport)
                except PdfIndisponible as erreur:
                    ui.notify(str(erreur), type="warning")
                else:
                    if contenu is not None and not ui.context.client.is_deleted:
                        ui.download.content(
                            contenu,
                            filename=f"recettes-{rapport.slug_periode}.pdf",
                            media_type=MIME_PDF,
                        )
                finally:
                    if not btn_pdf.is_deleted:
                        btn_pdf.props(remove="loading")

            async def _telecharger_excel() -> None:
                btn_excel.props("loading")
                try:
                    if not await run_io(est_admin_hotel_courant):
                        ui.navigate.to("/login")
                        return
                    if ui.context.client.is_deleted:
                        return
                    rapport: RapportRecettes = etat["rapport"]
                    contenu = await run_io(generer_excel_recettes, rapport)
                finally:
                    if not btn_excel.is_deleted:
                        btn_excel.props(remove="loading")
                if contenu is not None and not ui.context.client.is_deleted:
                    ui.download.content(
                        contenu,
                        filename=f"recettes-{rapport.slug_periode}.xlsx",
                        media_type=MIME_EXCEL,
                    )

            _maj_barre()

            @ui.refreshable
            def contenu_rapport() -> None:
                rapport: RapportRecettes = etat["rapport"]

                # A. Synthèse générale
                with ui.element("div").classes("w-full recettes-kpi-grille"):
                    for titre, valeur, sous_texte, icone, couleur, marque, action in (
                        (
                            "Recettes HT",
                            format_euros(rapport.recettes_ht_centimes),
                            f"{rapport.nb_reservations} réservation{'s' if rapport.nb_reservations > 1 else ''}",
                            "receipt",
                            "primary",
                            "recettes-kpi-ht",
                            lambda r=rapport: _ouvrir_detail_reservations(
                                "Détail — Recettes HT", r.reservations, colonne_valeur="TTC"
                            ),
                        ),
                        (
                            "TVA",
                            format_euros(rapport.recettes_tva_centimes),
                            f"{len(rapport.ventilations_tva)} taux appliqué"
                            f"{'s' if len(rapport.ventilations_tva) > 1 else ''}",
                            "percent",
                            "accent",
                            "recettes-kpi-tva",
                            lambda r=rapport: _ouvrir_detail_reservations(
                                "Détail — TVA", r.reservations, colonne_valeur="TTC"
                            ),
                        ),
                        (
                            "Recettes TTC",
                            format_euros(rapport.recettes_ttc_centimes),
                            "Hébergement et prestations",
                            "euro",
                            "positive",
                            "recettes-kpi-ttc",
                            lambda r=rapport: _ouvrir_detail_reservations(
                                "Détail — Recettes TTC", r.reservations, colonne_valeur="TTC"
                            ),
                        ),
                        (
                            "Taxe de séjour",
                            format_euros(rapport.taxe_sejour_centimes),
                            f"Étab. {format_euros(rapport.taxe_sejour_etablissement_centimes)} · "
                            f"Plateformes {format_euros(rapport.taxe_sejour_plateformes_centimes)}",
                            "account_balance",
                            "secondary",
                            "recettes-kpi-taxe",
                            lambda r=rapport: _ouvrir_detail_taxe(
                                "Détail — Taxe de séjour",
                                tuple(d for ligne in r.taxes_sejour for d in ligne.details),
                                r.taxe_sejour_centimes,
                            ),
                        ),
                    ):
                        carte = (
                            ui.card()
                            .props("flat bordered")
                            .classes(
                                "p-3.5 rounded-lg gap-1.5 min-w-0 w-full cursor-pointer "
                                "hover:border-primary transition-colors"
                            )
                            .mark(marque)
                        )
                        carte.on("click", action)
                        with carte:
                            with ui.row().classes("items-center gap-1.5 min-w-0"):
                                ui.icon(icone, size="1.1rem").classes(f"text-{couleur} shrink-0")
                                ui.label(titre).classes("text-xs font-medium text-ardoise")
                            ui.label(valeur).classes(
                                "text-xl sm:text-2xl font-semibold text-slate-800 tabular-nums truncate w-full"
                            )
                            ui.label(sous_texte).classes("text-[11px] text-ardoise truncate w-full")

                # B. Détail des recettes
                with (
                    ui.card()
                    .props("flat bordered")
                    .classes("w-full max-w-full rounded-lg p-0 gap-0 min-w-0 overflow-hidden")
                    .mark("carte-recettes-prestations")
                ):
                    with ui.row().classes(
                        "w-full items-center justify-between gap-2 px-4 py-3 border-b border-slate-200"
                    ):
                        ui.label("Détail des recettes").classes("font-medium")
                        ui.label("Cliquez sur une ligne pour consulter les réservations").classes(
                            "text-xs text-ardoise"
                        )
                    if not rapport.prestations:
                        etat_vide("receipt_long", "Aucune recette sur cette période.")
                    else:
                        with ui.element("div").classes("w-full overflow-x-auto"):
                            with ui.element("table").classes("recettes-table"):
                                with ui.element("thead"):
                                    with ui.element("tr"):
                                        for lib, droite in (
                                            ("Prestation", False),
                                            ("Quantité", True),
                                            ("HT", True),
                                            ("TVA", True),
                                            ("TTC", True),
                                        ):
                                            th = ui.element("th")
                                            if droite:
                                                th.classes("recettes-droite")
                                            with th:
                                                ui.label(lib)
                                with ui.element("tbody"):
                                    for idx, prestation in enumerate(rapport.prestations):
                                        ligne = (
                                            ui.element("tr")
                                            .classes("recettes-ligne-cliquable")
                                            .mark(f"recettes-prestation-{idx}")
                                        )
                                        ligne.on(
                                            "click",
                                            lambda _, p=prestation: _ouvrir_detail_prestation(
                                                f"Détail — {p.libelle}", p.details, p.ttc_centimes
                                            ),
                                        )
                                        with ligne:
                                            with ui.element("td").classes("font-medium text-slate-800"):
                                                ui.label(prestation.libelle)
                                            with ui.element("td").classes("recettes-droite"):
                                                ui.label(str(prestation.quantite))
                                            with ui.element("td").classes("recettes-droite"):
                                                ui.label(format_euros(prestation.ht_centimes))
                                            with ui.element("td").classes("recettes-droite"):
                                                ui.label(format_euros(prestation.tva_centimes))
                                            with ui.element("td").classes("recettes-droite font-medium"):
                                                ui.label(format_euros(prestation.ttc_centimes))
                                    ligne_tot = (
                                        ui.element("tr")
                                        .classes("recettes-total recettes-ligne-cliquable")
                                        .mark("recettes-prestation-total")
                                    )
                                    ligne_tot.on(
                                        "click",
                                        lambda _, r=rapport: _ouvrir_detail_reservations(
                                            "Détail — Toutes les recettes", r.reservations
                                        ),
                                    )
                                    with ligne_tot:
                                        with ui.element("td"):
                                            ui.label("Total")
                                        with ui.element("td").classes("recettes-droite"):
                                            ui.label("")
                                        with ui.element("td").classes("recettes-droite"):
                                            ui.label(format_euros(rapport.total_prestations_ht_centimes))
                                        with ui.element("td").classes("recettes-droite"):
                                            ui.label(format_euros(rapport.total_prestations_tva_centimes))
                                        with ui.element("td").classes("recettes-droite"):
                                            ui.label(format_euros(rapport.total_prestations_ttc_centimes))

                # Grille duo 1 : C. Ventilation de la TVA + D. Taxe de séjour
                with ui.element("div").classes("w-full recettes-grille-duo"):
                    with (
                        ui.card()
                        .props("flat bordered")
                        .classes("w-full max-w-full rounded-lg p-0 gap-0 min-w-0 overflow-hidden")
                        .mark("carte-recettes-tva")
                    ):
                        with ui.row().classes(
                            "w-full items-center justify-between gap-2 px-4 py-3 border-b border-slate-200"
                        ):
                            ui.label("Ventilation de la TVA").classes("font-medium")
                            ui.label("Par taux").classes("text-xs text-ardoise")
                        if not rapport.ventilations_tva:
                            etat_vide("percent", "Aucune donnée TVA sur cette période.")
                        else:
                            with ui.element("div").classes("w-full overflow-x-auto"):
                                with ui.element("table").classes("recettes-table"):
                                    with ui.element("thead"):
                                        with ui.element("tr"):
                                            for lib, droite in (
                                                ("Taux", False),
                                                ("Base HT", True),
                                                ("TVA", True),
                                                ("TTC", True),
                                            ):
                                                th = ui.element("th")
                                                if droite:
                                                    th.classes("recettes-droite")
                                                with th:
                                                    ui.label(lib)
                                    with ui.element("tbody"):
                                        for vent in rapport.ventilations_tva:
                                            ligne = (
                                                ui.element("tr")
                                                .classes("recettes-ligne-cliquable")
                                                .mark(f"recettes-tva-{vent.taux_tva_pour_mille}")
                                            )
                                            ligne.on(
                                                "click",
                                                lambda _, v=vent: _ouvrir_detail_tva(
                                                    f"Détail — TVA {v.libelle_taux}", v.details, v.montant_tva_centimes
                                                ),
                                            )
                                            with ligne:
                                                with ui.element("td").classes("font-medium text-slate-800"):
                                                    ui.label(libelle_taux(vent.taux_tva_pour_mille))
                                                with ui.element("td").classes("recettes-droite"):
                                                    ui.label(format_euros(vent.base_ht_centimes))
                                                with ui.element("td").classes("recettes-droite"):
                                                    ui.label(format_euros(vent.montant_tva_centimes))
                                                with ui.element("td").classes("recettes-droite font-medium"):
                                                    ui.label(format_euros(vent.montant_ttc_centimes))
                                        ligne_tot_tva = (
                                            ui.element("tr")
                                            .classes("recettes-total recettes-ligne-cliquable")
                                            .mark("recettes-tva-total")
                                        )
                                        ligne_tot_tva.on(
                                            "click",
                                            lambda _, r=rapport: _ouvrir_detail_reservations(
                                                "Détail — Ventilation TVA", r.reservations
                                            ),
                                        )
                                        with ligne_tot_tva:
                                            with ui.element("td"):
                                                ui.label("Total")
                                            with ui.element("td").classes("recettes-droite"):
                                                ui.label(format_euros(rapport.total_tva_base_ht_centimes))
                                            with ui.element("td").classes("recettes-droite"):
                                                ui.label(format_euros(rapport.total_tva_montant_centimes))
                                            with ui.element("td").classes("recettes-droite"):
                                                ui.label(format_euros(rapport.total_tva_ttc_centimes))

                    with (
                        ui.card()
                        .props("flat bordered")
                        .classes("w-full max-w-full rounded-lg p-0 gap-0 min-w-0 overflow-hidden")
                        .mark("carte-recettes-taxe")
                    ):
                        with ui.row().classes(
                            "w-full items-center justify-between gap-2 px-4 py-3 border-b border-slate-200"
                        ):
                            ui.label("Taxe de séjour").classes("font-medium")
                            ui.label("Par collecteur").classes("text-xs text-ardoise")
                        with ui.element("div").classes("w-full overflow-x-auto"):
                            with ui.element("table").classes("recettes-table"):
                                with ui.element("thead"):
                                    with ui.element("tr"):
                                        with ui.element("th"):
                                            ui.label("Collecteur")
                                        with ui.element("th").classes("recettes-droite"):
                                            ui.label("Montant")
                                with ui.element("tbody"):
                                    for taxe_ligne in rapport.taxes_sejour:
                                        ligne = (
                                            ui.element("tr")
                                            .classes("recettes-ligne-cliquable")
                                            .mark(f"recettes-taxe-{taxe_ligne.cle}")
                                        )
                                        ligne.on(
                                            "click",
                                            lambda _, t=taxe_ligne: _ouvrir_detail_taxe(
                                                f"Détail — Taxe de séjour ({t.libelle})",
                                                t.details,
                                                t.montant_centimes,
                                            ),
                                        )
                                        with ligne:
                                            with ui.element("td").classes("font-medium text-slate-800"):
                                                ui.label(taxe_ligne.libelle)
                                            with ui.element("td").classes("recettes-droite"):
                                                ui.label(format_euros(taxe_ligne.montant_centimes))
                                    ligne_tot_taxe = (
                                        ui.element("tr")
                                        .classes("recettes-total recettes-ligne-cliquable")
                                        .mark("recettes-taxe-total")
                                    )
                                    ligne_tot_taxe.on(
                                        "click",
                                        lambda _, r=rapport: _ouvrir_detail_taxe(
                                            "Détail — Taxe de séjour",
                                            tuple(d for item in r.taxes_sejour for d in item.details),
                                            r.total_taxe_sejour_centimes,
                                        ),
                                    )
                                    with ligne_tot_taxe:
                                        with ui.element("td"):
                                            ui.label("Total")
                                        with ui.element("td").classes("recettes-droite"):
                                            ui.label(format_euros(rapport.total_taxe_sejour_centimes))

                # Grille duo 2 : E. Règlements par mode de paiement + F. Restes à encaisser
                with ui.element("div").classes("w-full recettes-grille-duo"):
                    with (
                        ui.card()
                        .props("flat bordered")
                        .classes("w-full max-w-full rounded-lg p-0 gap-0 min-w-0 overflow-hidden")
                        .mark("carte-recettes-reglements")
                    ):
                        with ui.row().classes(
                            "w-full items-center justify-between gap-2 px-4 py-3 border-b border-slate-200"
                        ):
                            ui.label("Règlements par mode de paiement").classes("font-medium")
                            ui.label("Rattachés à la date d'arrivée").classes("text-xs text-ardoise")
                        if not rapport.reglements_par_mode:
                            etat_vide("payments", "Aucun règlement sur cette période.")
                        else:
                            with ui.element("div").classes("w-full overflow-x-auto"):
                                with ui.element("table").classes("recettes-table"):
                                    with ui.element("thead"):
                                        with ui.element("tr"):
                                            for lib, droite in (
                                                ("Mode de règlement", False),
                                                ("Montant", True),
                                            ):
                                                th = ui.element("th")
                                                if droite:
                                                    th.classes("recettes-droite")
                                                with th:
                                                    ui.label(lib)
                                    with ui.element("tbody"):
                                        for mode in rapport.reglements_par_mode:
                                            ligne = (
                                                ui.element("tr")
                                                .classes("recettes-ligne-cliquable")
                                                .mark(f"recettes-mode-{mode.code}")
                                            )
                                            ligne.on(
                                                "click",
                                                lambda _, m=mode: _ouvrir_detail_reglements(
                                                    f"Détail — {m.libelle}", m.details, m.montant_centimes
                                                ),
                                            )
                                            with ligne:
                                                with ui.element("td").classes("font-medium text-slate-800"):
                                                    ui.label(mode.libelle)
                                                with ui.element("td").classes("recettes-droite font-medium"):
                                                    ui.label(format_euros(mode.montant_centimes))
                                        ligne_tot_regl = (
                                            ui.element("tr")
                                            .classes("recettes-total recettes-ligne-cliquable")
                                            .mark("recettes-reglements-total")
                                        )
                                        ligne_tot_regl.on(
                                            "click",
                                            lambda _, r=rapport: _ouvrir_detail_reglements(
                                                "Détail — Tous les règlements",
                                                r.tous_reglements,
                                                r.total_reglements_centimes,
                                            ),
                                        )
                                        with ligne_tot_regl:
                                            with ui.element("td"):
                                                ui.label("Total réglé")
                                            with ui.element("td").classes("recettes-droite"):
                                                ui.label(format_euros(rapport.total_reglements_centimes))

                    with (
                        ui.card()
                        .props("flat bordered")
                        .classes("w-full max-w-full rounded-lg p-0 gap-0 min-w-0 overflow-hidden")
                        .mark("carte-recettes-restes")
                    ):
                        with ui.row().classes(
                            "w-full items-center justify-between gap-2 px-4 py-3 border-b border-slate-200"
                        ):
                            ui.label("Restes à encaisser").classes("font-medium")
                            ui.label("Soldes au jour de consultation").classes("text-xs text-ardoise")
                        with ui.element("div").classes("w-full overflow-x-auto"):
                            with ui.element("table").classes("recettes-table"):
                                with ui.element("thead"):
                                    with ui.element("tr"):
                                        with ui.element("th"):
                                            ui.label("Statut")
                                        with ui.element("th").classes("recettes-droite"):
                                            ui.label(rapport.libelle_periode)
                                        with ui.element("th").classes("recettes-droite"):
                                            ui.label("Cumul annuel")
                                with ui.element("tbody"):
                                    for reste_statut in rapport.restes_par_statut:
                                        ligne = (
                                            ui.element("tr")
                                            .classes("recettes-ligne-cliquable")
                                            .mark(f"recettes-reste-statut-{reste_statut.cle}")
                                        )
                                        ligne.on(
                                            "click",
                                            lambda _, rs=reste_statut, r=rapport: _ouvrir_detail_restes(
                                                f"Restes à encaisser — {rs.libelle}",
                                                f"{r.libelle_periode} · {len(rs.details)} réservation"
                                                f"{'s' if len(rs.details) > 1 else ''} · "
                                                f"Total {format_euros(rs.montant_centimes)}",
                                                rs.details,
                                            ),
                                        )
                                        with ligne:
                                            with ui.element("td").classes("font-medium text-slate-800"):
                                                ui.label(reste_statut.libelle)
                                            with ui.element("td").classes("recettes-droite"):
                                                ui.label(format_euros(reste_statut.montant_centimes))
                                            with ui.element("td").classes("recettes-droite"):
                                                ui.label("")
                                    with ui.element("tr").classes("recettes-total"):
                                        cell_lib = ui.element("td").classes("recettes-cell-cliquable")
                                        cell_lib.on(
                                            "click",
                                            lambda _, r=rapport: _ouvrir_detail_restes(
                                                f"Restes à encaisser — {r.libelle_periode}",
                                                f"{len(r.details_reste_periode)} réservation"
                                                f"{'s' if len(r.details_reste_periode) > 1 else ''} · "
                                                f"Total {format_euros(r.total_reste_periode_centimes)}",
                                                r.details_reste_periode,
                                            ),
                                        )
                                        with cell_lib:
                                            ui.label("Total restant à encaisser")
                                        cell_periode = (
                                            ui.element("td")
                                            .classes("recettes-droite recettes-cell-cliquable")
                                            .mark("recettes-reste-total-periode")
                                        )
                                        cell_periode.on(
                                            "click",
                                            lambda _, r=rapport: _ouvrir_detail_restes(
                                                f"Restes à encaisser — {r.libelle_periode}",
                                                f"{len(r.details_reste_periode)} réservation"
                                                f"{'s' if len(r.details_reste_periode) > 1 else ''} · "
                                                f"Total {format_euros(r.total_reste_periode_centimes)}",
                                                r.details_reste_periode,
                                            ),
                                        )
                                        with cell_periode:
                                            ui.label(format_euros(rapport.total_reste_periode_centimes))
                                        cell_cumul = (
                                            ui.element("td")
                                            .classes("recettes-droite recettes-cell-cliquable")
                                            .mark("recettes-reste-cumul-annuel")
                                        )
                                        cell_cumul.on(
                                            "click",
                                            lambda _, r=rapport: _ouvrir_detail_restes(
                                                "Cumul annuel restant à encaisser",
                                                f"Du {r.debut_cumul_annuel:%d/%m/%Y} au {r.date_fin:%d/%m/%Y} · "
                                                f"{len(r.details_reste_cumul_annuel)} réservation"
                                                f"{'s' if len(r.details_reste_cumul_annuel) > 1 else ''} · "
                                                f"Total {format_euros(r.total_reste_cumul_annuel_centimes)}",
                                                r.details_reste_cumul_annuel,
                                            ),
                                        )
                                        with cell_cumul:
                                            ui.label(format_euros(rapport.total_reste_cumul_annuel_centimes))

                        if rapport.total_impayes_anterieurs_centimes > 0:
                            bandeau_ant = (
                                ui.row()
                                .classes(
                                    "w-full items-center justify-between gap-2 px-4 py-2.5 "
                                    "bg-warning-soft text-warning border-t border-amber-200 cursor-pointer"
                                )
                                .mark("recettes-impayes-anterieurs")
                            )
                            bandeau_ant.on(
                                "click",
                                lambda _, r=rapport: _ouvrir_detail_restes(
                                    "Impayés des années antérieures",
                                    f"Arrivées antérieures au {r.debut_cumul_annuel:%d/%m/%Y} · "
                                    f"{len(r.details_impayes_anterieurs)} réservation"
                                    f"{'s' if len(r.details_impayes_anterieurs) > 1 else ''} · "
                                    f"Total {format_euros(r.total_impayes_anterieurs_centimes)}",
                                    r.details_impayes_anterieurs,
                                ),
                            )
                            with bandeau_ant:
                                with ui.row().classes("items-center gap-1.5"):
                                    ui.icon("warning", size="1rem")
                                    ui.label("Impayés des années antérieures").classes("text-xs font-semibold")
                                ui.label(format_euros(rapport.total_impayes_anterieurs_centimes)).classes(
                                    "text-sm font-semibold tabular-nums"
                                )

                # Pied de rapport
                ui.label(rapport.mention_generation).classes("text-xs text-ardoise text-right w-full").mark(
                    "recettes-date-generation"
                )

            contenu_rapport()
    return None
