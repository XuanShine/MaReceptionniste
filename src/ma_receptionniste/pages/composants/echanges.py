"""Composant UI en lecture seule pour l'onglet Détails Réservation > Échanges."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from nicegui import ui

from ma_receptionniste.echanges_email import (
    NB_ECHANGES_INITIAL,
    NB_ECHANGES_MAX,
    PAS_CHARGEMENT_ECHANGES,
    AdresseRecherchee,
    DetailEchangeEmail,
    DirectionEmail,
    ErreurEchangeEmail,
    EtatEchangesEmail,
    ResultatEchangesEmail,
    ResumeEchangeEmail,
    SourceAdresseEmail,
    lire_detail_echange_email,
    lister_echanges_reservation,
)
from ma_receptionniste.pages.layout import CHEMIN_EMAIL, badge
from ma_receptionniste.tenant import run_io

_MOIS_COURTS = (
    "janv.",
    "févr.",
    "mars",
    "avr.",
    "mai",
    "juin",
    "juil.",
    "août",
    "sept.",
    "oct.",
    "nov.",
    "déc.",
)

_LIBELLES_FILTRE_SOURCE = {
    "tous": "Tous",
    "reservation": "Email résa",
    "client": "Email client",
}


def _formater_dt(dt: datetime, fuseau: ZoneInfo) -> str:
    return dt.astimezone(fuseau).strftime("%d/%m/%Y %H:%M")


def _formater_heure(dt: datetime, fuseau: ZoneInfo) -> str:
    return dt.astimezone(fuseau).strftime("%H:%M")


def _libelle_jour(jour: date, aujourd_hui: date) -> str:
    if jour == aujourd_hui:
        return "Aujourd’hui"
    if jour == aujourd_hui - timedelta(days=1):
        return "Hier"
    return f"{jour.day} {_MOIS_COURTS[jour.month - 1]} {jour.year}"


def _formater_taille(octets: int | None) -> str:
    if octets is None or octets < 0:
        return ""
    if octets < 1024:
        return f"{octets} o"
    if octets < 1024 * 1024:
        return f"{octets / 1024:.1f} Ko".replace(".", ",")
    return f"{octets / (1024 * 1024):.1f} Mo".replace(".", ",")


def _normaliser_signature(email_resa: str | None, email_client: str | None) -> tuple[str, str]:
    return (email_resa or "").strip().lower(), (email_client or "").strip().lower()


def _deux_adresses_distinctes(adresses: tuple[AdresseRecherchee, ...]) -> bool:
    if len(adresses) <= 1:
        return False
    a_resa = any(a.source in (SourceAdresseEmail.reservation, SourceAdresseEmail.les_deux) for a in adresses)
    a_client = any(a.source in (SourceAdresseEmail.client, SourceAdresseEmail.les_deux) for a in adresses)
    return a_resa and a_client


def _filtrer_emails(
    emails: tuple[ResumeEchangeEmail, ...],
    filtre_source: str,
) -> list[ResumeEchangeEmail]:
    if filtre_source == "reservation":
        return [e for e in emails if SourceAdresseEmail.reservation in e.sources]
    if filtre_source == "client":
        return [e for e in emails if SourceAdresseEmail.client in e.sources]
    return list(emails)


def _libelle_adresses(adresses: tuple[AdresseRecherchee, ...]) -> str:
    morceaux: list[str] = []
    for adresse in adresses:
        if adresse.source == SourceAdresseEmail.les_deux:
            morceaux.append(adresse.email)
        elif adresse.source == SourceAdresseEmail.reservation:
            morceaux.append(f"Résa : {adresse.email}")
        else:
            morceaux.append(f"Client : {adresse.email}")
    return " · ".join(morceaux)


def _libelle_correspondant(resume: ResumeEchangeEmail) -> str:
    if resume.direction == DirectionEmail.envoye:
        if resume.destinataires:
            return f"Vous → {', '.join(resume.destinataires)}"
        return "Vous"
    if resume.expediteur_nom and resume.expediteur_email:
        return f"{resume.expediteur_nom} <{resume.expediteur_email}>"
    return resume.expediteur_nom or resume.expediteur_email or "Inconnu"


def _construire_srcdoc(html_sanitise: str) -> str:
    return (
        '<!DOCTYPE html><html lang="fr"><head><meta charset="utf-8">'
        '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\';">'
        "<style>"
        'body{font-family:system-ui,-apple-system,"Segoe UI",sans-serif;font-size:14px;'
        "line-height:1.5;color:#1e293b;margin:0;padding:12px;word-break:break-word;}"
        "a{color:#1f4e5f;}"
        "blockquote{margin:8px 0;padding-left:10px;border-left:3px solid #cbd5e1;color:#475569;}"
        "table{border-collapse:collapse;max-width:100%;}"
        "td,th{border:1px solid #e2e8f0;padding:4px 6px;}"
        "</style></head><body>"
        f"{html_sanitise}</body></html>"
    )


class ControleurEchanges:
    """Pilote le chargement paresseux, le filtrage, le tri et la consultation des échanges e-mail."""

    def __init__(
        self,
        lire_adresses: Callable[[], tuple[str | None, str | None]],
        *,
        est_admin: bool,
        fuseau: ZoneInfo,
        obtenir_onglet: Callable[[], ui.tab | None],
    ) -> None:
        self._lire_adresses = lire_adresses
        self._est_admin = est_admin
        self._fuseau = fuseau
        self._obtenir_onglet = obtenir_onglet
        self._client = ui.context.client

        self.ouvert = False
        self.charge = False
        self.chargement_en_cours = False
        self.limite = NB_ECHANGES_INITIAL
        self.filtre_source = "tous"
        self.resultat: ResultatEchangesEmail | None = None
        self.signature_adresses: tuple[str, str] | None = None
        self._numero_requete = 0
        self._requete_en_cours_cle: tuple[tuple[str, str], int] | None = None
        self._scroller_en_bas = True
        self._conteneur_liste: ui.element | None = None

        self.vue = ui.refreshable(self._dessiner_vue)

    def _maj_onglet(self) -> None:
        onglet = self._obtenir_onglet()
        if onglet is None or onglet.is_deleted:
            return
        a_echanges = bool(
            self.charge
            and self.resultat is not None
            and self.resultat.etat == EtatEchangesEmail.ok
            and self.resultat.emails
        )
        onglet.props.set_optional("alert", "accent" if a_echanges else None)
        if a_echanges and self.resultat is not None:
            nb = len(self.resultat.emails)
            onglet.set_label(f"Échanges ({nb}+)" if self.resultat.tronque else f"Échanges ({nb})")
        else:
            onglet.set_label("Échanges")

    def _declencher_scroll_bas(self) -> None:
        if not self.ouvert or self._client.is_deleted:
            return
        conteneur = self._conteneur_liste
        if conteneur is None or conteneur.is_deleted:
            return
        try:
            self._client.run_javascript(
                "requestAnimationFrame(() => {"
                f" const el = document.getElementById('{conteneur.html_id}');"
                " if (el) { el.scrollTop = el.scrollHeight; }"
                "});"
            )
        except Exception:
            pass

    def _changer_filtre_source(self, valeur: object) -> None:
        choix = str(valeur or "tous")
        self.filtre_source = choix if choix in _LIBELLES_FILTRE_SOURCE else "tous"
        self.vue.refresh()
        self._declencher_scroll_bas()

    async def precharger(self) -> None:
        if self._client.is_deleted or self.charge or self.chargement_en_cours:
            return
        await self.charger(depuis_prechargement=True)

    async def sur_changement_onglet(self, onglet: str) -> None:
        self.ouvert = onglet == "echanges"
        if not self.ouvert:
            return
        email_resa, email_client = self._lire_adresses()
        sig = _normaliser_signature(email_resa, email_client)
        if self.chargement_en_cours and self._requete_en_cours_cle == (sig, self.limite):
            self.vue.refresh()
            return
        if not self.charge or sig != self.signature_adresses:
            await self.charger()
        else:
            self._declencher_scroll_bas()

    async def charger_plus(self) -> None:
        if self.limite >= NB_ECHANGES_MAX:
            return
        self.limite = min(self.limite + PAS_CHARGEMENT_ECHANGES, NB_ECHANGES_MAX)
        await self.charger(forcer=False, scroller_en_bas=False)

    async def charger(
        self,
        *,
        forcer: bool = False,
        depuis_prechargement: bool = False,
        scroller_en_bas: bool = True,
    ) -> None:
        email_resa, email_client = self._lire_adresses()
        sig = _normaliser_signature(email_resa, email_client)
        cle_requete = (sig, self.limite)
        if not forcer and self.chargement_en_cours and self._requete_en_cours_cle == cle_requete:
            return

        self._numero_requete += 1
        requete_id = self._numero_requete
        self.signature_adresses = sig
        self._requete_en_cours_cle = cle_requete
        self._scroller_en_bas = scroller_en_bas
        self.chargement_en_cours = True
        if not (depuis_prechargement and not self.ouvert):
            self.vue.refresh()

        try:
            resultat = await run_io(
                lister_echanges_reservation,
                email_resa,
                email_client,
                forcer_rafraichissement=forcer,
                max_resultats=self.limite,
            )
        except Exception as erreur:
            resultat = ResultatEchangesEmail(
                etat=EtatEchangesEmail.erreur_lecture,
                emails=(),
                adresses_recherchees=(),
                message=f"Impossible de charger les échanges e-mail : {erreur}",
            )

        if requete_id != self._numero_requete or self._client.is_deleted:
            return

        self.resultat = resultat
        self.charge = True
        self.chargement_en_cours = False
        self._requete_en_cours_cle = None
        if not _deux_adresses_distinctes(resultat.adresses_recherchees):
            self.filtre_source = "tous"
        self._maj_onglet()
        self.vue.refresh()
        if self.ouvert and self._scroller_en_bas:
            self._declencher_scroll_bas()

    async def invalider(self, *, forcer_si_ouvert: bool = False) -> None:
        self._numero_requete += 1
        self.limite = NB_ECHANGES_INITIAL
        self.charge = False
        self.chargement_en_cours = False
        self._requete_en_cours_cle = None
        if self.ouvert:
            await self.charger(forcer=forcer_si_ouvert)
            return
        self.resultat = None
        self._maj_onglet()
        self.vue.refresh()
        if not self._client.is_deleted:
            with self._client:
                ui.timer(0, self.precharger, once=True)

    def _lien_config_email(self, libelle: str = "Configurer un compte e-mail") -> None:
        if not self._est_admin:
            return
        ui.link(libelle, CHEMIN_EMAIL).classes("text-xs text-primary font-medium no-underline hover:underline").mark(
            "echanges-lien-config"
        )

    def _dessiner_vue(self) -> None:
        self._conteneur_liste = None
        if self.resultat is None:
            if self.chargement_en_cours:
                with ui.row().classes("w-full items-center gap-2 py-2 text-sm text-ardoise").mark(
                    "echanges-chargement"
                ):
                    ui.spinner(size="sm", color="primary")
                    ui.label("Chargement des échanges e-mail…")
                return
            ui.label("Aucun échange pour l'instant.").classes("text-sm text-ardoise").mark("echanges-vide")
            return

        if self.chargement_en_cours:
            with ui.row().classes("w-full items-center gap-2 py-2 text-sm text-ardoise").mark("echanges-chargement"):
                ui.spinner(size="sm", color="primary")
                ui.label("Actualisation des échanges e-mail…")
            return

        res = self.resultat
        if res.etat == EtatEchangesEmail.non_connecte:
            with ui.column().classes("w-full gap-1"):
                ui.label("Aucun échange pour l'instant.").classes("text-sm text-ardoise").mark("echanges-vide")
                self._lien_config_email()
            return

        if res.etat in (
            EtatEchangesEmail.desactive,
            EtatEchangesEmail.erreur_auth,
            EtatEchangesEmail.lecture_non_configuree,
            EtatEchangesEmail.scope_lecture_manquant,
        ):
            with (
                ui.row()
                .classes(
                    "w-full items-start gap-2 rounded-lg bg-amber-50 border border-amber-200 "
                    "px-3 py-2 text-amber-900 text-sm flex-wrap"
                )
                .mark("echanges-alerte")
            ):
                ui.icon("info_outline", size="1.1rem").classes("mt-0.5 shrink-0")
                with ui.column().classes("flex-1 gap-1 min-w-0"):
                    ui.label(res.message or "La lecture des e-mails n’est pas disponible.").classes(
                        "[overflow-wrap:anywhere]"
                    )
                    self._lien_config_email("Ouvrir les paramètres e-mail")
            return

        if res.etat in (EtatEchangesEmail.aucune_adresse, EtatEchangesEmail.adresse_hotel_uniquement):
            ui.label(
                res.message or "Renseignez un email sur la réservation ou la fiche client pour afficher les échanges."
            ).classes("text-sm text-ardoise").mark("echanges-aucune-adresse")
            return

        if res.etat == EtatEchangesEmail.erreur_lecture:
            with (
                ui.row()
                .classes(
                    "w-full items-center justify-between gap-2 rounded-lg bg-red-50 border border-red-200 "
                    "px-3 py-2 text-red-900 text-sm flex-wrap"
                )
                .mark("echanges-alerte")
            ):
                with ui.row().classes("items-start gap-2 flex-1 min-w-0"):
                    ui.icon("error_outline", size="1.1rem").classes("mt-0.5 shrink-0")
                    ui.label(res.message or "Erreur lors de la lecture des échanges e-mail.").classes(
                        "[overflow-wrap:anywhere]"
                    )
                ui.button(
                    "Réessayer",
                    icon="refresh",
                    on_click=lambda: self.charger(forcer=True),
                ).props("outline dense color=negative").mark("echanges-reessayer")
            return

        # État OK
        deux_adresses = _deux_adresses_distinctes(res.adresses_recherchees)
        with ui.column().classes("w-full gap-2"):
            with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                ui.label(_libelle_adresses(res.adresses_recherchees)).classes(
                    "text-xs text-ardoise [overflow-wrap:anywhere] flex-1 min-w-0"
                ).mark("echanges-adresses")
                with ui.row().classes("items-center gap-1.5 flex-wrap"):
                    if deux_adresses:
                        (
                            ui.select(
                                _LIBELLES_FILTRE_SOURCE,
                                value=self.filtre_source,
                                on_change=lambda e: self._changer_filtre_source(e.value),
                            )
                            .props("dense outlined options-dense")
                            .classes("min-w-[8.5rem]")
                            .mark("echanges-filtre-source")
                        )
                    ui.button(
                        "Actualiser",
                        icon="refresh",
                        on_click=lambda: self.charger(forcer=True),
                    ).props("flat dense color=primary").mark("echanges-actualiser")

            visibles = list(reversed(_filtrer_emails(res.emails, self.filtre_source)))

            if not visibles:
                ui.label("Aucun e-mail trouvé pour ces adresses.").classes("text-sm text-ardoise py-2").mark(
                    "echanges-aucun-resultat"
                )
                return

            with (
                ui.column()
                .classes(
                    # flex-nowrap : la classe Quasar `.column` impose flex-wrap: wrap, ce qui, avec une
                    # hauteur maximale, fait déborder les bulles en colonnes vers la droite.
                    "w-full max-h-96 overflow-y-auto overflow-x-hidden flex flex-col flex-nowrap gap-2 p-3 "
                    "rounded-lg bg-slate-50 border border-slate-200"
                )
                .mark("liste-echanges") as conteneur_liste
            ):
                if res.tronque and self.limite < NB_ECHANGES_MAX:
                    ui.button(
                        "Charger les échanges plus anciens",
                        icon="history",
                        on_click=self.charger_plus,
                    ).props("flat dense no-caps size=sm color=primary").classes("self-center").mark(
                        "echanges-charger-plus"
                    )
                elif res.tronque:
                    ui.label("Affichage limité aux 50 échanges les plus récents.").classes(
                        "text-[11px] text-ardoise text-center w-full"
                    )

                aujourd_hui = datetime.now(self._fuseau).date()
                dernier_jour: date | None = None
                for idx, resume in enumerate(visibles):
                    jour_msg = resume.date.astimezone(self._fuseau).date()
                    if jour_msg != dernier_jour:
                        dernier_jour = jour_msg
                        with ui.row().classes("w-full justify-center py-0.5"):
                            ui.label(_libelle_jour(jour_msg, aujourd_hui)).classes(
                                "px-2.5 py-0.5 rounded-full bg-white border border-slate-200 "
                                "text-[11px] font-medium text-ardoise"
                            ).mark("echange-separateur-date")
                    self._dessiner_bulle(idx, resume, deux_adresses=deux_adresses)
            self._conteneur_liste = conteneur_liste

    def _dessiner_bulle(self, idx: int, resume: ResumeEchangeEmail, *, deux_adresses: bool) -> None:
        async def _ouvrir() -> None:
            await self.ouvrir_detail(resume)

        est_envoye = resume.direction == DirectionEmail.envoye
        classes_align = "w-full flex justify-end" if est_envoye else "w-full flex justify-start"
        classes_bulle = (
            "max-w-[85%] rounded-2xl rounded-br-sm px-3 py-2 gap-1 bg-primary-soft "
            "border border-primary/20 cursor-pointer hover:shadow-sm transition-shadow"
            if est_envoye
            else "max-w-[85%] rounded-2xl rounded-bl-sm px-3 py-2 gap-1 bg-white "
            "border border-slate-200 cursor-pointer hover:shadow-sm transition-shadow"
        )
        with ui.element("div").classes(classes_align):
            with ui.column().classes(classes_bulle).on("click", _ouvrir).mark(f"echange-item-{idx}"):
                with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                    ui.label(_libelle_correspondant(resume)).classes(
                        "text-[11px] font-medium text-ardoise [overflow-wrap:anywhere] min-w-0"
                    )
                    if deux_adresses:
                        if (
                            SourceAdresseEmail.reservation in resume.sources
                            and SourceAdresseEmail.client in resume.sources
                        ):
                            badge("Résa & Client", "ardoise")
                        elif SourceAdresseEmail.reservation in resume.sources:
                            badge("Résa", "ardoise")
                        elif SourceAdresseEmail.client in resume.sources:
                            badge("Client", "ardoise")
                classes_objet = (
                    "text-xs font-bold text-slate-900 [overflow-wrap:anywhere]"
                    if resume.non_lu
                    else "text-xs font-semibold text-slate-700 [overflow-wrap:anywhere]"
                )
                ui.label(resume.objet).classes(classes_objet)
                if resume.apercu:
                    ui.label(resume.apercu).classes(
                        "text-sm text-slate-800 whitespace-pre-line [overflow-wrap:anywhere]"
                    )
                else:
                    ui.label("(Cliquer pour consulter le message)").classes("text-xs italic text-ardoise")
                if resume.apercu_tronque:
                    ui.label("Voir le message complet").classes("text-[11px] text-primary font-medium").mark(
                        f"echange-voir-plus-{idx}"
                    )
                with ui.row().classes("w-full items-center justify-between gap-3 pt-0.5"):
                    if resume.a_pieces_jointes:
                        with ui.row().classes("items-center gap-1 text-[11px] text-ardoise"):
                            ui.icon("attach_file", size="0.85rem").classes("text-ardoise")
                            ui.label("Pièce jointe")
                    else:
                        ui.element("span")
                    ui.label(_formater_heure(resume.date, self._fuseau)).classes(
                        "text-[11px] text-ardoise tabular-nums whitespace-nowrap"
                    )

    async def ouvrir_detail(self, resume: ResumeEchangeEmail) -> None:
        with (
            self._client.layout,
            ui.dialog().mark("dialogue-detail-echange") as dialogue,
            ui.card().classes("w-[46rem] max-w-[95vw] max-h-[90vh] overflow-y-auto p-4 sm:p-5 gap-3"),
        ):
            with ui.row().classes("w-full items-start justify-between gap-2 no-wrap"):
                with ui.column().classes("gap-1 flex-1 min-w-0"):
                    with ui.row().classes("items-center gap-2 flex-wrap"):
                        if resume.direction == DirectionEmail.envoye:
                            badge("Envoyé", "positive")
                        else:
                            badge("Reçu", "primary")
                        ui.label(_formater_dt(resume.date, self._fuseau)).classes("text-xs text-ardoise tabular-nums")
                    ui.label(resume.objet).classes("text-base font-semibold [overflow-wrap:anywhere]")
                ui.button(icon="close", on_click=dialogue.delete).props("flat round dense color=ardoise")

            ui.separator()
            conteneur = ui.column().classes("w-full gap-3")
            with conteneur:
                with ui.row().classes("items-center gap-2 text-sm text-ardoise py-4"):
                    ui.spinner(size="sm", color="primary")
                    ui.label("Chargement du message…")

            with ui.row().classes("w-full justify-end"):
                ui.button("Fermer", on_click=dialogue.delete).props("flat")

        dialogue.open()

        try:
            detail: DetailEchangeEmail = await run_io(lire_detail_echange_email, resume.identifiant)
        except ErreurEchangeEmail as erreur:
            if not conteneur.is_deleted and not self._client.is_deleted:
                conteneur.clear()
                with conteneur:
                    ui.label(str(erreur)).classes("text-sm text-negative [overflow-wrap:anywhere]")
            return
        except Exception as erreur:
            if not conteneur.is_deleted and not self._client.is_deleted:
                conteneur.clear()
                with conteneur:
                    ui.label(f"Impossible de lire ce message : {erreur}").classes(
                        "text-sm text-negative [overflow-wrap:anywhere]"
                    )
            return

        if conteneur.is_deleted or self._client.is_deleted:
            return

        conteneur.clear()
        with conteneur:
            with ui.column().classes("w-full gap-1 text-xs bg-slate-50 border border-slate-200 rounded-lg p-3"):
                exp_txt = (
                    f"{detail.expediteur_nom} <{detail.expediteur_email}>"
                    if detail.expediteur_nom and detail.expediteur_email
                    else (detail.expediteur_nom or detail.expediteur_email or "—")
                )
                ui.label(f"De : {exp_txt}").classes("[overflow-wrap:anywhere]")
                ui.label(f"À : {', '.join(detail.destinataires) if detail.destinataires else '—'}").classes(
                    "[overflow-wrap:anywhere]"
                )
                if detail.cc:
                    ui.label(f"Cc : {', '.join(detail.cc)}").classes("[overflow-wrap:anywhere]")
                ui.label(f"Date : {_formater_dt(detail.date, self._fuseau)}").classes("tabular-nums")

            if detail.pieces_jointes:
                with ui.column().classes("w-full gap-1").mark("detail-echange-pieces-jointes"):
                    ui.label("Pièces jointes").classes("text-xs font-semibold text-ardoise")
                    with ui.row().classes("w-full gap-1.5 flex-wrap"):
                        for pj in detail.pieces_jointes:
                            taille_txt = _formater_taille(pj.taille_octets)
                            libelle_pj = f"{pj.nom} ({taille_txt})" if taille_txt else pj.nom
                            with ui.row().classes(
                                "items-center gap-1 px-2 py-1 rounded bg-slate-100 text-xs text-slate-700"
                            ):
                                ui.icon("attach_file", size="0.9rem").classes("text-ardoise")
                                ui.label(libelle_pj).classes("[overflow-wrap:anywhere]")

            zone_texte = (
                ui.element("div")
                .classes(
                    "w-full whitespace-pre-wrap text-sm text-slate-800 bg-white border border-slate-200 "
                    "rounded-lg p-3 [overflow-wrap:anywhere]"
                )
                .mark("detail-echange-corps")
            )
            with zone_texte:
                ui.label(detail.texte or "(Message sans contenu texte)").classes("w-full whitespace-pre-wrap")

            if detail.html_sanitise:
                etat_vue = {"html": False}
                zone_html = ui.column().classes("w-full gap-1")
                zone_html.set_visibility(False)
                with zone_html:
                    iframe = (
                        ui.element("iframe")
                        .classes("w-full rounded-lg border border-slate-200 bg-white")
                        .style("height: min(24rem, 50dvh);")
                        .mark("detail-echange-iframe-html")
                    )
                    iframe._props["sandbox"] = ""
                    iframe._props["referrerpolicy"] = "no-referrer"
                    iframe._props["srcdoc"] = _construire_srcdoc(detail.html_sanitise)

                def basculer_html() -> None:
                    etat_vue["html"] = not etat_vue["html"]
                    zone_texte.set_visibility(not etat_vue["html"])
                    zone_html.set_visibility(etat_vue["html"])
                    btn_html.set_text(
                        "Afficher le texte brut" if etat_vue["html"] else "Afficher la mise en page HTML"
                    )

                btn_html = (
                    ui.button("Afficher la mise en page HTML", icon="code", on_click=basculer_html)
                    .props("flat dense color=primary")
                    .classes("self-start")
                    .mark("detail-echange-bascule-html")
                )
