"""Page d'administration de l'API REST par établissement (/parametres/api)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

from fastapi.responses import HTMLResponse
from nicegui import ui

from ma_receptionniste.api_cles import (
    DOMAINES_SCOPES,
    PREREGLAGES_SCOPES,
    AccesApiAdminRefuse,
    CreationCleApi,
    ErreurCleApi,
    EtatApiHotel,
    PageJournalApi,
    ResumeCleApi,
    creer_cle_api,
    definir_api_active,
    definir_cle_api_active,
    lire_etat_api_hotel,
    lister_cles_api,
    lister_journal_api,
    modifier_cle_api,
    regenerer_cle_api,
    revoquer_cle_api,
)
from ma_receptionniste.auth import hotel_courant_info
from ma_receptionniste.page_erreur import reponse_acces_refuse
from ma_receptionniste.pages.layout import CHEMIN_API, badge, etat_vide, page
from ma_receptionniste.tenant import run_io

_CARTE_DIALOGUE = "w-[28rem] max-w-[94vw] p-4 sm:p-5 gap-4"
_CARTE_DIALOGUE_CLE = "w-[44rem] max-w-[96vw] max-h-[90vh] overflow-y-auto p-4 sm:p-5 gap-4"
_TAILLE_PAGE_JOURNAL = 25

_STATUT_BADGES = {
    "active": ("Active", "positive"),
    "suspendue": ("Suspendue", "warning"),
    "expiree": ("Expirée", "warning"),
    "revoquee": ("Révoquée", "negative"),
}


def _fuseau_hotel() -> ZoneInfo:
    hotel = hotel_courant_info()
    try:
        return ZoneInfo(hotel.timezone if hotel is not None else "Europe/Paris")
    except Exception:
        return ZoneInfo("Europe/Paris")


def _parser_expiration(texte: str | None, tz: ZoneInfo) -> datetime | None:
    propre = (texte or "").strip()
    if not propre:
        return None
    try:
        jour = date.fromisoformat(propre)
    except ValueError as erreur:
        raise ErreurCleApi("La date d'expiration doit être au format AAAA-MM-JJ.") from erreur
    return datetime.combine(jour, time(23, 59, 59), tzinfo=tz).astimezone(UTC)


def _formater_dt(dt: datetime | None, tz: ZoneInfo) -> str:
    if dt is None:
        return "—"
    return dt.astimezone(tz).strftime("%d/%m/%Y %H:%M")


def _formater_dt_sec(dt: datetime, tz: ZoneInfo) -> str:
    return dt.astimezone(tz).strftime("%d/%m/%Y %H:%M:%S")


def _charger_donnees_initiales() -> tuple[EtatApiHotel, list[ResumeCleApi], PageJournalApi, ZoneInfo]:
    etat = lire_etat_api_hotel()
    cles = lister_cles_api()
    journal = lister_journal_api(limite=_TAILLE_PAGE_JOURNAL, offset=0)
    return etat, cles, journal, _fuseau_hotel()


@ui.page(CHEMIN_API)
async def administration_api() -> HTMLResponse | None:
    try:
        etat_init, cles_init, journal_init, tz = await run_io(_charger_donnees_initiales)  # type: ignore[misc]
    except AccesApiAdminRefuse as erreur:
        return reponse_acces_refuse(str(erreur))

    filtres_journal: dict[str, object] = {
        "cle_id": "toutes",
        "methode": "toutes",
        "statut": "tous",
        "offset": 0,
    }

    async def actualiser_tout() -> None:
        try:
            nouvel_etat = await run_io(lire_etat_api_hotel)
            nouvelles_cles = await run_io(lister_cles_api) or []
        except AccesApiAdminRefuse:
            ui.navigate.to("/login")
            return
        if nouvel_etat is not None:
            vue_etat.refresh(nouvel_etat)
        vue_cles.refresh(nouvelles_cles)
        _mettre_a_jour_options_filtre_cles(nouvelles_cles)
        await actualiser_journal()

    async def actualiser_journal() -> None:
        cle_brute = filtres_journal["cle_id"]
        cle_id = int(cle_brute) if isinstance(cle_brute, str) and cle_brute.isdigit() else None
        methode = None if filtres_journal["methode"] == "toutes" else str(filtres_journal["methode"])
        statut = None if filtres_journal["statut"] == "tous" else str(filtres_journal["statut"])
        offset = int(filtres_journal["offset"])  # type: ignore[arg-type]
        try:
            page_journal = await run_io(
                lister_journal_api,
                cle_api_id=cle_id,
                methode=methode,
                categorie_statut=statut,
                limite=_TAILLE_PAGE_JOURNAL,
                offset=offset,
            )
        except AccesApiAdminRefuse:
            ui.navigate.to("/login")
            return
        if page_journal is not None:
            vue_journal.refresh(page_journal)

    def _mettre_a_jour_options_filtre_cles(cles: list[ResumeCleApi]) -> None:
        options = {"toutes": "Toutes les clés", **{str(c.id): f"{c.nom} ({c.prefixe})" for c in cles}}
        valeur = filtres_journal["cle_id"] if filtres_journal["cle_id"] in options else "toutes"
        filtres_journal["cle_id"] = valeur
        select_filtre_cle.set_options(options, value=valeur)

    @ui.refreshable
    def vue_etat(etat: EtatApiHotel) -> None:
        with ui.card().props("flat bordered").classes("w-full max-w-full min-w-0 rounded-lg px-3 sm:px-4 py-3 gap-3"):
            with ui.row().classes("w-full items-center justify-between gap-3 flex-wrap"):
                with ui.column().classes("gap-1 min-w-0 flex-1"):
                    with ui.row().classes("items-center gap-2 flex-wrap"):
                        ui.label("API REST de l’établissement").classes("text-base font-semibold")
                        with ui.element("span").mark("statut-api-hotel"):
                            badge(
                                "API active" if etat.api_active else "API désactivée",
                                "positive" if etat.api_active else "ardoise",
                            )
                    ui.label(
                        "Lorsque l’API est désactivée, toutes les clés de cet établissement sont "
                        "temporairement refusées."
                    ).classes("text-sm text-ardoise")
                ui.button(
                    "Désactiver l'API" if etat.api_active else "Activer l'API",
                    icon="power_settings_new",
                    on_click=lambda e=etat: _basculer_api_hotel(e, actualiser_tout),
                ).props("outline color=negative" if etat.api_active else "color=primary").classes(
                    "w-full sm:w-auto"
                ).mark("basculer-api-hotel")

            ui.separator()
            with ui.row().classes("w-full items-center justify-between gap-3 flex-wrap"):
                with ui.row().classes("items-center gap-3 flex-wrap text-sm"):
                    ui.label("Point d’entrée :").classes("text-ardoise")
                    ui.label("/api/v1").classes("font-mono font-medium")
                    ui.link("Documentation Swagger", "/api/v1/docs", new_tab=True).classes(
                        "text-primary font-medium no-underline hover:underline"
                    ).mark("lien-swagger-api")
                    ui.link("Documentation ReDoc", "/api/v1/redoc", new_tab=True).classes(
                        "text-primary font-medium no-underline hover:underline"
                    ).mark("lien-redoc-api")
                    ui.link("Schéma OpenAPI (JSON)", "/api/v1/openapi.json", new_tab=True).classes(
                        "text-primary font-medium no-underline hover:underline"
                    ).mark("lien-openapi-api")

                exemple_curl = 'curl -H "Authorization: Bearer <VOTRE_CLE_API>" /api/v1/moi'

                async def copier_curl() -> None:
                    await ui.clipboard.write(exemple_curl)
                    ui.notify("Exemple curl copié.", type="positive")

                ui.button("Copier l’exemple curl", icon="content_copy", on_click=copier_curl).props("flat dense")

    @ui.refreshable
    def vue_cles(cles: list[ResumeCleApi]) -> None:
        with (
            ui.card()
            .props("flat bordered")
            .classes("w-full max-w-full min-w-0 rounded-lg p-0 gap-0 divide-y divide-slate-100 overflow-hidden")
        ):
            if not cles:
                etat_vide("vpn_key", "Aucune clé API créée pour cet établissement.")
                return
            for cle in cles:
                libelle_statut, couleur_statut = _STATUT_BADGES.get(cle.statut, ("Inconnue", "ardoise"))
                with (
                    ui.row()
                    .classes("w-full items-start justify-between gap-3 px-3 sm:px-4 py-3 flex-wrap")
                    .mark(f"cle-api-{cle.id}")
                ):
                    with ui.column().classes("flex-1 gap-1.5 min-w-[min(16rem,100%)]"):
                        with ui.row().classes("items-center gap-2 flex-wrap"):
                            ui.label(cle.nom).classes("font-semibold [overflow-wrap:anywhere]")
                            ui.label(cle.prefixe).classes("font-mono text-xs bg-slate-100 px-2 py-0.5 rounded")
                            badge(libelle_statut, couleur_statut)
                            if cle.anonymisee:
                                badge("Anonymisée", "info")
                        if cle.description:
                            ui.label(cle.description).classes("text-sm text-ardoise [overflow-wrap:anywhere]")
                        with ui.row().classes("items-center gap-1 flex-wrap"):
                            for scope in cle.scopes:
                                badge(scope, "ardoise")
                        details = [
                            f"Créée le {_formater_dt(cle.cree_le, tz)}"
                            + (f" par {cle.cree_par_nom}" if cle.cree_par_nom else ""),
                            f"Expiration : {_formater_dt(cle.expire_le, tz)}"
                            if cle.expire_le is not None
                            else "Sans expiration",
                            f"Dernier appel : {_formater_dt(cle.derniere_utilisation_le, tz)}"
                            + (f" ({cle.derniere_ip})" if cle.derniere_ip else ""),
                        ]
                        if cle.revoquee_le is not None:
                            details.append(f"Révoquée le {_formater_dt(cle.revoquee_le, tz)}")
                        ui.label(" · ".join(details)).classes("text-xs text-ardoise [overflow-wrap:anywhere]")

                    if cle.statut != "revoquee":
                        with ui.row().classes("items-center gap-1 flex-wrap ml-auto"):
                            ui.button(
                                "Modifier",
                                on_click=lambda c=cle: _dialogue_cle(tz, actualiser_tout, cle=c),
                            ).props("flat dense").mark(f"modifier-cle-{cle.id}")
                            ui.button(
                                "Suspendre" if cle.active else "Réactiver",
                                on_click=lambda c=cle: _basculer_cle(c, actualiser_tout),
                            ).props("flat dense").mark(f"basculer-cle-{cle.id}")
                            ui.button(
                                "Régénérer",
                                on_click=lambda c=cle: _regenerer_cle(c, actualiser_tout),
                            ).props("flat dense").mark(f"regenerer-cle-{cle.id}")
                            ui.button(
                                "Révoquer",
                                on_click=lambda c=cle: _revoquer_cle(c, actualiser_tout),
                            ).props("flat dense color=negative").mark(f"revoquer-cle-{cle.id}")

    @ui.refreshable
    def vue_journal(page_journal: PageJournalApi) -> None:
        with (
            ui.card()
            .props("flat bordered")
            .classes("w-full max-w-full min-w-0 rounded-lg p-0 gap-0 divide-y divide-slate-100 overflow-hidden")
        ):
            if not page_journal.items:
                etat_vide("history", "Aucun appel API enregistré pour ces critères.")
                return
            for entree in page_journal.items:
                couleur = (
                    "positive" if entree.statut_http < 400 else ("warning" if entree.statut_http < 500 else "negative")
                )
                with (
                    ui.row()
                    .classes("w-full items-center justify-between gap-3 px-3 sm:px-4 py-2.5 flex-wrap text-sm")
                    .mark(f"journal-api-ligne-{entree.id}")
                ):
                    with ui.row().classes("items-center gap-2 flex-wrap min-w-0 flex-1"):
                        ui.label(_formater_dt_sec(entree.cree_le, tz)).classes("text-xs text-ardoise tabular-nums")
                        badge(str(entree.statut_http), couleur)
                        ui.label(entree.methode).classes("font-mono text-xs font-semibold")
                        ui.label(entree.chemin).classes("font-mono text-xs break-all")
                        if entree.code_erreur:
                            badge(entree.code_erreur, "ardoise")
                    with ui.row().classes("items-center gap-3 text-xs text-ardoise flex-wrap"):
                        ui.label(
                            f"{entree.cle_api_nom}" + (f" ({entree.cle_api_prefixe})" if entree.cle_api_prefixe else "")
                        )
                        ui.label(f"{entree.duree_ms} ms").classes("tabular-nums")
                        ui.label(entree.ip_client or "—").classes("tabular-nums")

            total_pages = max((page_journal.total + page_journal.limite - 1) // page_journal.limite, 1)
            page_courante = (page_journal.offset // page_journal.limite) + 1
            with ui.row().classes("w-full items-center justify-between gap-2 px-3 sm:px-4 py-2 bg-slate-50 flex-wrap"):
                ui.label(f"Page {page_courante} / {total_pages} · {page_journal.total} appel(s)").classes(
                    "text-xs text-ardoise"
                )
                with ui.row().classes("items-center gap-2"):

                    async def page_precedente() -> None:
                        filtres_journal["offset"] = max(int(filtres_journal["offset"]) - _TAILLE_PAGE_JOURNAL, 0)  # type: ignore[arg-type]
                        await actualiser_journal()

                    async def page_suivante() -> None:
                        filtres_journal["offset"] = int(filtres_journal["offset"]) + _TAILLE_PAGE_JOURNAL  # type: ignore[arg-type]
                        await actualiser_journal()

                    ui.button("Précédent", on_click=page_precedente).props("flat dense").set_enabled(
                        page_journal.offset > 0
                    ).mark("journal-precedent")
                    ui.button("Suivant", on_click=page_suivante).props("flat dense").set_enabled(
                        page_journal.offset + page_journal.limite < page_journal.total
                    ).mark("journal-suivant")

    with page(CHEMIN_API, "API", responsive=True):
        vue_etat(etat_init)

        with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
            ui.label("Clés API").classes("text-base font-semibold")
            ui.button(
                "Créer une clé API",
                icon="add",
                on_click=lambda: _dialogue_cle(tz, actualiser_tout),
            ).classes("w-full sm:w-auto").mark("creer-cle-api")
        vue_cles(cles_init)

        with ui.column().classes("w-full gap-3 min-w-0"):
            with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                ui.label("Journal d’activité API").classes("text-base font-semibold")
                ui.button("Actualiser", icon="refresh", on_click=actualiser_tout).props("flat dense").mark(
                    "actualiser-journal-api"
                )

            async def _changer_filtre() -> None:
                filtres_journal["cle_id"] = select_filtre_cle.value
                filtres_journal["methode"] = select_filtre_methode.value
                filtres_journal["statut"] = select_filtre_statut.value
                filtres_journal["offset"] = 0
                await actualiser_journal()

            with ui.row().classes("w-full items-center gap-3 flex-wrap"):
                options_cles = {
                    "toutes": "Toutes les clés",
                    **{str(c.id): f"{c.nom} ({c.prefixe})" for c in cles_init},
                }
                select_filtre_cle = (
                    ui.select(options_cles, label="Clé API", value="toutes", on_change=_changer_filtre)
                    .props("outlined dense")
                    .classes("w-full sm:w-64")
                    .mark("filtre-journal-cle")
                )
                select_filtre_methode = (
                    ui.select(
                        {
                            "toutes": "Toutes",
                            "GET": "GET",
                            "POST": "POST",
                            "PUT": "PUT",
                            "PATCH": "PATCH",
                            "DELETE": "DELETE",
                        },
                        label="Méthode",
                        value="toutes",
                        on_change=_changer_filtre,
                    )
                    .props("outlined dense")
                    .classes("w-full sm:w-40")
                    .mark("filtre-journal-methode")
                )
                select_filtre_statut = (
                    ui.select(
                        {
                            "tous": "Tous",
                            "2xx": "Succès (2xx)",
                            "4xx": "Client (4xx)",
                            "5xx": "Serveur (5xx)",
                        },
                        label="Statut",
                        value="tous",
                        on_change=_changer_filtre,
                    )
                    .props("outlined dense")
                    .classes("w-full sm:w-44")
                    .mark("filtre-journal-statut")
                )
            vue_journal(journal_init)

    return None


def _confirmer[T](
    dialogue: ui.dialog,
    libelle: str,
    operation: Callable[[str], T],
    apres_succes: Callable[[T], Awaitable[None]],
    *,
    marque: str = "confirmer-operation-api",
    couleur: str | None = None,
) -> None:
    mot_de_passe = ui.input("Votre mot de passe complet", password=True).props("autocomplete=current-password")
    mot_de_passe.classes("w-full")

    async def valider() -> None:
        client = dialogue.client
        try:
            resultat = await run_io(operation, mot_de_passe.value or "")
        except ErreurCleApi as erreur:
            mot_de_passe.value = ""
            ui.notify(str(erreur), type="negative")
            return
        with client:
            dialogue.delete()
            await apres_succes(resultat)  # type: ignore[arg-type]

    mot_de_passe.on("keydown.enter", valider)
    with ui.row().classes("w-full justify-end gap-2 flex-wrap"):
        ui.button("Annuler", on_click=dialogue.delete).props("flat")
        bouton = ui.button(libelle, on_click=valider).mark(marque)
        if couleur:
            bouton.props(f"color={couleur}")


def _ouvrir_secret_genere(creation: CreationCleApi) -> None:
    with ui.dialog().props("persistent") as dialogue, ui.card().classes("w-[34rem] max-w-[94vw] p-4 sm:p-5 gap-4"):
        ui.label("Clé API générée").classes("text-base font-semibold")
        ui.label(
            f"Copiez cette clé secrète maintenant pour « {creation.cle.nom} » : "
            "pour votre sécurité, elle ne pourra plus jamais être affichée."
        ).classes("text-sm text-ardoise [overflow-wrap:anywhere]")
        champ = (
            ui.input("Clé secrète", value=creation.secret)
            .props("readonly outlined")
            .classes("w-full font-mono text-xs")
            .mark("secret-cle-api-genere")
        )

        async def copier() -> None:
            await ui.clipboard.write(champ.value or creation.secret)
            ui.notify("Clé API copiée dans le presse-papiers.", type="positive")

        with ui.row().classes("w-full justify-end gap-2 flex-wrap"):
            ui.button("Copier la clé", icon="content_copy", on_click=copier).props("outline no-caps").mark(
                "copier-secret-cle-api"
            )
            ui.button("Fermer", on_click=dialogue.delete).props("no-caps").mark("fermer-secret-cle-api")
    dialogue.open()


def _basculer_api_hotel(etat: EtatApiHotel, actualiser: Callable[[], Awaitable[None]]) -> None:
    cible = not etat.api_active
    action = "Activer l'API" if cible else "Désactiver l'API"
    succes = "API activée pour cet établissement." if cible else "API désactivée pour cet établissement."
    with ui.dialog().props("persistent") as dialogue, ui.card().classes(_CARTE_DIALOGUE):
        ui.label(action).classes("text-base font-semibold")
        ui.label(
            "Toutes les clés API existantes recommenceront à fonctionner."
            if cible
            else "Toutes les requêtes API vers cet établissement seront immédiatement refusées (HTTP 403)."
        ).classes("text-sm text-ardoise")

        def executer(secret: str) -> EtatApiHotel:
            return definir_api_active(cible, mot_de_passe_admin=secret)

        async def termine(_: EtatApiHotel) -> None:
            ui.notify(succes, type="positive")
            await actualiser()

        _confirmer(
            dialogue,
            action,
            executer,
            termine,
            marque="confirmer-bascule-api-hotel",
            couleur="negative" if not cible else None,
        )
    dialogue.open()


def _dialogue_cle(
    tz: ZoneInfo,
    actualiser: Callable[[], Awaitable[None]],
    *,
    cle: ResumeCleApi | None = None,
) -> None:
    edition = cle is not None
    scopes_initiaux = set(cle.scopes) if cle is not None else set()
    valeur_exp = cle.expire_le.astimezone(tz).date().isoformat() if (cle is not None and cle.expire_le) else ""

    with ui.dialog().props("persistent") as dialogue, ui.card().classes(_CARTE_DIALOGUE_CLE):
        ui.label(f"Modifier la clé « {cle.nom} »" if cle else "Créer une clé API").classes(
            "text-base font-semibold [overflow-wrap:anywhere]"
        )
        nom = (
            ui.input("Nom de la clé *", value=cle.nom if cle else "")
            .props("autofocus")
            .classes("w-full")
            .mark("nom-cle-api")
        )
        description = (
            ui.input("Description (facultatif)", value=(cle.description or "") if cle else "")
            .classes("w-full")
            .mark("description-cle-api")
        )
        expiration = (
            ui.input("Date d'expiration (AAAA-MM-JJ, facultatif)", value=valeur_exp, placeholder="2027-12-31")
            .classes("w-full")
            .mark("expiration-cle-api")
        )

        anonymisee = (
            ui.checkbox(
                "Clé anonymisée (sans noms de clients, pour les bots marketing)",
                value=bool(cle.anonymisee) if cle else False,
            )
            .props("dense")
            .mark("anonymisee-cle-api")
        )
        ui.label(
            "Elle ne voit que les listes et statistiques sans données personnelles ; "
            "les fiches, les clients et toute écriture lui sont refusés."
        ).classes("text-xs text-ardoise")

        checkboxes: dict[str, ui.checkbox] = {}

        def appliquer_preset(scopes_preset: tuple) -> None:
            cible = {s.value for s in scopes_preset}
            for scope_val, case in checkboxes.items():
                case.set_value(scope_val in cible)

        ui.label("Préréglages rapides").classes("text-sm font-medium")
        with ui.row().classes("w-full items-center gap-1.5 flex-wrap"):
            for cle_preset, (libelle_preset, scopes_preset) in PREREGLAGES_SCOPES.items():
                ui.button(
                    libelle_preset,
                    on_click=lambda s=scopes_preset: appliquer_preset(s),
                ).props("outline dense no-caps size=sm").mark(f"preset-{cle_preset}")

        ui.label("Permissions par domaine").classes("text-sm font-medium")
        with ui.card().props("flat bordered").classes("w-full p-0 gap-0 divide-y divide-slate-100"):
            for _, libelle, scope_r, scope_w, desc in DOMAINES_SCOPES:
                with ui.row().classes("w-full items-center justify-between gap-3 px-3 py-2 flex-wrap"):
                    with ui.column().classes("gap-0 flex-1 min-w-[min(14rem,100%)]"):
                        ui.label(libelle).classes("text-sm font-medium")
                        ui.label(desc).classes("text-xs text-ardoise [overflow-wrap:anywhere]")
                    with ui.row().classes("items-center gap-3 shrink-0"):
                        if scope_r is not None:
                            checkboxes[scope_r.value] = (
                                ui.checkbox("Lecture", value=scope_r.value in scopes_initiaux)
                                .props("dense")
                                .mark(f"scope-{scope_r.value}")
                            )
                        if scope_w is not None:
                            checkboxes[scope_w.value] = (
                                ui.checkbox("Écriture", value=scope_w.value in scopes_initiaux)
                                .props("dense")
                                .mark(f"scope-{scope_w.value}")
                            )

        def enregistrer(secret: str):
            scopes_selectionnes = [val for val, case in checkboxes.items() if case.value]
            exp = _parser_expiration(expiration.value, tz)
            if edition:
                assert cle is not None
                return modifier_cle_api(
                    cle.id,
                    nom=nom.value or "",
                    description=description.value,
                    scopes=scopes_selectionnes,
                    expire_le=exp,
                    anonymisee=bool(anonymisee.value),
                    mot_de_passe_admin=secret,
                )
            return creer_cle_api(
                nom.value or "",
                scopes_selectionnes,
                description=description.value,
                expire_le=exp,
                anonymisee=bool(anonymisee.value),
                mot_de_passe_admin=secret,
            )

        async def termine(resultat) -> None:
            if edition:
                ui.notify("Clé API mise à jour.", type="positive")
                await actualiser()
            else:
                ui.notify("Clé API créée.", type="positive")
                await actualiser()
                _ouvrir_secret_genere(resultat)

        _confirmer(
            dialogue,
            "Enregistrer" if edition else "Créer",
            enregistrer,
            termine,
            marque="confirmer-cle-api",
        )
    dialogue.open()


def _basculer_cle(cle: ResumeCleApi, actualiser: Callable[[], Awaitable[None]]) -> None:
    cible = not cle.active
    action = "Réactiver" if cible else "Suspendre"
    succes = "Clé API réactivée." if cible else "Clé API suspendue."
    with ui.dialog().props("persistent") as dialogue, ui.card().classes(_CARTE_DIALOGUE):
        ui.label(f"{action} « {cle.nom} »").classes("text-base font-semibold [overflow-wrap:anywhere]")

        def executer(secret: str) -> ResumeCleApi:
            return definir_cle_api_active(cle.id, cible, mot_de_passe_admin=secret)

        async def termine(_: ResumeCleApi) -> None:
            ui.notify(succes, type="positive")
            await actualiser()

        _confirmer(dialogue, action, executer, termine, marque="confirmer-etat-cle-api")
    dialogue.open()


def _regenerer_cle(cle: ResumeCleApi, actualiser: Callable[[], Awaitable[None]]) -> None:
    with ui.dialog().props("persistent") as dialogue, ui.card().classes(_CARTE_DIALOGUE):
        ui.label(f"Régénérer « {cle.nom} »").classes("text-base font-semibold [overflow-wrap:anywhere]")
        ui.label(
            "L’ancien secret cessera immédiatement de fonctionner. Les permissions et l’expiration sont conservées."
        ).classes("text-sm text-ardoise")

        def executer(secret: str) -> CreationCleApi:
            return regenerer_cle_api(cle.id, mot_de_passe_admin=secret)

        async def termine(resultat: CreationCleApi) -> None:
            ui.notify("Clé API régénérée.", type="positive")
            await actualiser()
            _ouvrir_secret_genere(resultat)

        _confirmer(dialogue, "Régénérer", executer, termine, marque="confirmer-regenerer-cle-api")
    dialogue.open()


def _revoquer_cle(cle: ResumeCleApi, actualiser: Callable[[], Awaitable[None]]) -> None:
    with ui.dialog().props("persistent") as dialogue, ui.card().classes(_CARTE_DIALOGUE):
        ui.label(f"Révoquer « {cle.nom} »").classes("text-base font-semibold [overflow-wrap:anywhere]")
        ui.label("Cette action est définitive : la clé ne pourra plus être réactivée.").classes("text-sm text-ardoise")

        def executer(secret: str) -> ResumeCleApi:
            return revoquer_cle_api(cle.id, mot_de_passe_admin=secret)

        async def termine(_: ResumeCleApi) -> None:
            ui.notify("Clé API révoquée.", type="positive")
            await actualiser()

        _confirmer(dialogue, "Révoquer", executer, termine, marque="confirmer-revoquer-cle-api", couleur="negative")
    dialogue.open()
