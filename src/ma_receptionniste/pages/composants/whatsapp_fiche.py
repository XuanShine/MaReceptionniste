"""Composant UI WhatsApp intégré dans l'onglet Détails Réservation > WhatsApp."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from datetime import datetime
from zoneinfo import ZoneInfo

from nicegui import ui

from ma_receptionniste.cache_redis import desinscrire_ecoute_whatsapp, enregistrer_ecoute_whatsapp
from ma_receptionniste.facturation import format_euros
from ma_receptionniste.models import DirectionMessageWhatsApp, StatutLienPaiement, StatutLivraisonWhatsApp
from ma_receptionniste.pages.composants.whatsapp_outils import bouton_reponses
from ma_receptionniste.pages.layout import CHEMIN_WHATSAPP, CHEMIN_WHATSAPP_ADMIN, badge
from ma_receptionniste.paiements import lister_liens_paiement_reservation
from ma_receptionniste.tenant import contexte_hotel, run_io
from ma_receptionniste.whatsapp import (
    ErreurWhatsApp,
    ResumeConversationWhatsApp,
    ResumeMessageWhatsApp,
    TemplateWhatsApp,
    envoyer_document_reservation_whatsapp,
    envoyer_lien_paiement_whatsapp,
    envoyer_message_template,
    envoyer_message_texte,
    etat_resume_whatsapp_hotel,
    formater_numero_affiche,
    lire_conversation,
    lire_messages_conversation,
    lister_documents_reservation_pour_whatsapp,
    lister_templates_hotel,
    normaliser_wa_id,
    rattacher_conversation,
    trouver_conversation_pour_reservation,
)
from ma_receptionniste.whatsapp.service import conversation_pour_numero

_REGEX_VAR = re.compile(r"\{\{\s*(\d+)\s*\}\}")
_STATUTS_LIEN_PAYABLES = frozenset(
    {StatutLienPaiement.en_attente, StatutLienPaiement.en_cours, StatutLienPaiement.echoue}
)
_ICONES_STATUT: dict[StatutLivraisonWhatsApp, tuple[str, str]] = {
    StatutLivraisonWhatsApp.en_attente: ("schedule", "text-slate-400"),
    StatutLivraisonWhatsApp.envoye: ("done", "text-slate-500"),
    StatutLivraisonWhatsApp.distribue: ("done_all", "text-slate-500"),
    StatutLivraisonWhatsApp.lu: ("done_all", "text-sky-600"),
    StatutLivraisonWhatsApp.echoue: ("error_outline", "text-red-600"),
}


def _rendre_apercu_template(corps: str, parametres: list[str]) -> str:
    def _remplacer(match: re.Match[str]) -> str:
        idx = int(match.group(1)) - 1
        if 0 <= idx < len(parametres) and parametres[idx].strip():
            return parametres[idx].strip()
        return match.group(0)

    return _REGEX_VAR.sub(_remplacer, corps)


def _formater_heure(dt: datetime, tz: ZoneInfo) -> str:
    return dt.astimezone(tz).strftime("%d/%m %H:%M")


class ControleurWhatsAppFiche:
    """Gère le fil WhatsApp et les raccourcis métier (lien paiement / PDF) d'une fiche séjour."""

    def __init__(
        self,
        reservation_id: int,
        hotel_id: int,
        lire_telephones: Callable[[], tuple[str | None, str | None]],
        *,
        user_id: int | None,
        est_admin: bool,
        fuseau: ZoneInfo,
        obtenir_onglet: Callable[[], ui.element | None],
    ) -> None:
        self._reservation_id = reservation_id
        self._hotel_id = hotel_id
        self._lire_telephones = lire_telephones
        self._user_id = user_id
        self._est_admin = est_admin
        self._fuseau = fuseau
        self._obtenir_onglet = obtenir_onglet
        self._client = ui.context.client
        self._boucle = asyncio.get_running_loop()

        self.ouvert = False
        self.charge = False
        self.est_configure = False
        self.est_actif = False
        self.conversation: ResumeConversationWhatsApp | None = None
        self.messages: list[ResumeMessageWhatsApp] = []
        self._wa_id_manuel: str | None = None

        self.vue = ui.refreshable(self._dessiner_vue)
        enregistrer_ecoute_whatsapp(self._on_evenement_whatsapp)
        self._client.on_disconnect(lambda: desinscrire_ecoute_whatsapp(self._on_evenement_whatsapp))

    def _on_evenement_whatsapp(self, evt_hotel_id: int, evt_conv_id: int | None, _type_evt: str) -> None:
        if evt_hotel_id != self._hotel_id or self._client.is_deleted or not self.ouvert:
            return
        if self.conversation is not None and evt_conv_id is not None and evt_conv_id != self.conversation.id:
            return

        def _planifier() -> None:
            if not self._client.is_deleted:
                with self._client:
                    ui.timer(0, self.charger, once=True)

        try:
            self._boucle.call_soon_threadsafe(_planifier)
        except RuntimeError:
            pass

    def _cible_envoi(self) -> int | str | None:
        if self.conversation is not None:
            return self.conversation.id
        tel_occ, tel_cli = self._lire_telephones()
        for tel in (tel_occ, tel_cli):
            wa_id = normaliser_wa_id(tel)
            if wa_id:
                return wa_id
        return None

    def _maj_onglet(self) -> None:
        onglet = self._obtenir_onglet()
        if onglet is None or onglet.is_deleted:
            return
        non_lus = self.conversation.nb_non_lus if self.conversation is not None else 0
        if non_lus > 0:
            onglet.set_label(f"WhatsApp ({non_lus})")
        else:
            onglet.set_label("WhatsApp")

    async def sur_changement_onglet(self, onglet: str) -> None:
        self.ouvert = onglet == "whatsapp"
        if not self.ouvert:
            return
        await self.charger()

    async def charger(self) -> None:
        with contexte_hotel(self._hotel_id):
            est_config, est_actif, _ = await run_io(etat_resume_whatsapp_hotel)  # type: ignore[misc]
            self.est_configure = bool(est_config)
            self.est_actif = bool(est_actif)
            if self.est_configure:
                tel_occ, tel_cli = self._lire_telephones()
                candidats = (tel_occ, tel_cli, self._wa_id_manuel) if self._wa_id_manuel else (tel_occ, tel_cli)
                conv = await run_io(
                    trouver_conversation_pour_reservation,
                    self._reservation_id,
                    candidats,
                )
                self.conversation = conv
                self.messages = (
                    await run_io(lire_messages_conversation, conv.id, limit=40) or []
                    if conv is not None
                    else []
                )
            else:
                self.conversation = None
                self.messages = []
        self.charge = True
        self._maj_onglet()
        if not self._client.is_deleted:
            self.vue.refresh()

    async def _ouvrir_dialogue_lien_paiement(self, cible: int | str) -> None:
        liens = await run_io(lister_liens_paiement_reservation, self._reservation_id) or []
        payables = [lien for lien in liens if lien.statut in _STATUTS_LIEN_PAYABLES]
        if not payables:
            ui.notify("Aucun lien de paiement actif pour cette réservation.", type="warning")
            return
        options = {
            lien.id: f"{format_euros(lien.montant_demande_centimes)} · {lien.motif}"
            for lien in payables
        }
        premier_id = payables[0].id
        with (
            self._client.layout,
            ui.dialog() as dlg,
            ui.card().classes("w-[30rem] max-w-[95vw] p-5 gap-3"),
        ):
            ui.label("Envoyer un lien de paiement par WhatsApp").classes("text-base font-semibold")
            sel = ui.select(options=options, value=premier_id, label="Lien de paiement").classes("w-full")
            msg_inp = ui.textarea(
                "Message personnalisé (optionnel)",
                placeholder="Laisser vide pour le message standard avec lien sécurisé",
            ).props("rows=2").classes("w-full")
            with ui.row().classes("w-full justify-end gap-2"):
                ui.button("Annuler", on_click=dlg.delete).props("flat")

                async def envoyer() -> None:
                    try:
                        await run_io(
                            envoyer_lien_paiement_whatsapp,
                            self._reservation_id,
                            int(sel.value),
                            cible,
                            texte_personnalise=(msg_inp.value or "").strip() or None,
                            user_id=self._user_id,
                        )
                        dlg.delete()
                        await self.charger()
                        ui.notify("Lien de paiement envoyé sur WhatsApp.", type="positive")
                    except ErreurWhatsApp as erreur:
                        ui.notify(str(erreur), type="negative")

                ui.button("Envoyer", icon="send", color="primary", on_click=envoyer)
        dlg.open()

    async def _ouvrir_dialogue_document(self, cible: int | str) -> None:
        docs = await run_io(lister_documents_reservation_pour_whatsapp, self._reservation_id) or []
        if not docs:
            ui.notify("Aucune facture ni devis disponible pour cette réservation.", type="warning")
            return
        par_cle = {f"{d.type_doc}:{d.id}": d for d in docs}
        options = {
            cle: f"{d.libelle} ({format_euros(d.total_centimes)})"
            for cle, d in par_cle.items()
        }
        with (
            self._client.layout,
            ui.dialog() as dlg,
            ui.card().classes("w-[30rem] max-w-[95vw] p-5 gap-3"),
        ):
            ui.label("Envoyer une facture ou un devis PDF").classes("text-base font-semibold")
            sel = ui.select(options=options, value=next(iter(options)), label="Document").classes("w-full")
            legende_inp = ui.input("Légende (optionnelle)").classes("w-full")
            with ui.row().classes("w-full justify-end gap-2"):
                ui.button("Annuler", on_click=dlg.delete).props("flat")

                async def envoyer() -> None:
                    doc = par_cle.get(str(sel.value or ""))
                    if doc is None:
                        return
                    try:
                        await run_io(
                            envoyer_document_reservation_whatsapp,
                            self._reservation_id,
                            doc.type_doc,
                            doc.id,
                            cible,
                            legende=(legende_inp.value or "").strip() or None,
                            user_id=self._user_id,
                        )
                        dlg.delete()
                        await self.charger()
                        ui.notify(f"{doc.libelle} envoyé sur WhatsApp.", type="positive")
                    except ErreurWhatsApp as erreur:
                        ui.notify(str(erreur), type="negative")

                ui.button("Envoyer PDF", icon="picture_as_pdf", color="primary", on_click=envoyer)
        dlg.open()

    async def _ouvrir_dialogue_template(self, cible: int | str) -> None:
        try:
            templates = await run_io(lister_templates_hotel) or []
        except ErreurWhatsApp as erreur:
            ui.notify(str(erreur), type="negative")
            return
        if not templates:
            ui.notify("Aucun modèle WhatsApp approuvé disponible.", type="warning")
            return
        par_cle: dict[str, TemplateWhatsApp] = {f"{t.nom}::{t.langue}": t for t in templates}
        options = {cle: f"{t.nom} ({t.langue})" for cle, t in par_cle.items()}
        inputs_vars: list[ui.input] = []

        with (
            self._client.layout,
            ui.dialog() as dlg,
            ui.card().classes("w-[32rem] max-w-[95vw] p-5 gap-3"),
        ):
            ui.label("Envoyer un modèle WhatsApp approuvé").classes("text-base font-semibold")
            if isinstance(cible, str):
                ui.label(formater_numero_affiche(cible)).classes("text-xs text-ardoise tabular-nums")
            sel_tpl = ui.select(options=options, value=next(iter(options)), label="Modèle").classes("w-full")
            zone_vars = ui.column().classes("w-full gap-2")
            zone_apercu = ui.label("").classes(
                "w-full text-sm bg-slate-50 border border-slate-200 rounded-lg p-3 whitespace-pre-wrap"
            )

            def maj_apercu() -> None:
                tpl = par_cle.get(str(sel_tpl.value or ""))
                if tpl is not None:
                    zone_apercu.set_text(_rendre_apercu_template(tpl.corps, [i.value or "" for i in inputs_vars]))

            def reconstruire() -> None:
                inputs_vars.clear()
                zone_vars.clear()
                tpl = par_cle.get(str(sel_tpl.value or ""))
                if tpl is None:
                    return
                with zone_vars:
                    for i in range(1, tpl.nb_variables_corps + 1):
                        inp = ui.input(f"Variable {{{{{i}}}}}").classes("w-full")
                        inp.on_value_change(lambda _: maj_apercu())
                        inputs_vars.append(inp)
                maj_apercu()

            sel_tpl.on_value_change(lambda _: reconstruire())
            reconstruire()

            with ui.row().classes("w-full justify-end gap-2"):
                ui.button("Annuler", on_click=dlg.delete).props("flat")

                async def envoyer() -> None:
                    tpl = par_cle.get(str(sel_tpl.value or ""))
                    if tpl is None:
                        return
                    params = [(inp.value or "").strip() for inp in inputs_vars]
                    if any(not p for p in params):
                        ui.notify("Renseignez toutes les variables.", type="warning")
                        return
                    try:
                        await run_io(
                            envoyer_message_template,
                            cible,
                            tpl.nom,
                            tpl.langue,
                            params,
                            apercu_texte=_rendre_apercu_template(tpl.corps, params),
                            user_id=self._user_id,
                            reservation_id=self._reservation_id,
                        )
                        dlg.delete()
                        await self.charger()
                        ui.notify("Modèle envoyé.", type="positive")
                    except ErreurWhatsApp as erreur:
                        ui.notify(str(erreur), type="negative")

                ui.button("Envoyer", icon="send", color="primary", on_click=envoyer).mark(
                    "btn-wa-fiche-template-envoyer"
                )
        dlg.open()

    def _numero_initial(self) -> str:
        if self.conversation is not None and self.conversation.wa_id:
            return formater_numero_affiche(self.conversation.wa_id)
        cible = self._cible_envoi()
        if isinstance(cible, str):
            return formater_numero_affiche(cible)
        return ""

    async def _demarrer_conversation(self) -> None:
        if self.conversation is not None and not self.conversation.wa_id:
            await self._ouvrir_dialogue_template(self.conversation.id)
            return

        with (
            self._client.layout,
            ui.dialog() as dlg,
            ui.card().classes("w-96 max-w-[95vw] p-5 gap-3"),
        ):
            ui.label("Démarrer une conversation").classes("text-base font-semibold")
            numero = (
                ui.input("Téléphone", value=self._numero_initial(), placeholder="+33 6 12 34 56 78")
                .classes("w-full")
                .mark("fiche-wa-numero")
            )
            ui.label("Pour un premier contact, choisissez ensuite un modèle approuvé.").classes(
                "text-xs text-ardoise"
            )

            async def continuer() -> None:
                brut = (numero.value or "").strip()
                cible = normaliser_wa_id(brut)
                if not cible or not re.fullmatch(r"[+]?[0-9 ().-]+", brut):
                    ui.notify("Numéro WhatsApp invalide.", type="warning")
                    return
                try:
                    identifiant = await run_io(conversation_pour_numero, cible)
                except ErreurWhatsApp as erreur:
                    ui.notify(str(erreur), type="negative")
                    return
                if identifiant is not None:
                    conv_existante = await run_io(lire_conversation, identifiant)
                    if conv_existante is not None and conv_existante.reservation_id is None:
                        try:
                            await run_io(
                                rattacher_conversation,
                                identifiant,
                                reservation_id=self._reservation_id,
                            )
                        except ErreurWhatsApp as erreur:
                            ui.notify(str(erreur), type="negative")
                            return
                    self._wa_id_manuel = cible
                    dlg.delete()
                    await self.charger()
                    if not self.messages:
                        await self._ouvrir_dialogue_template(identifiant)
                    return
                dlg.delete()
                await self._ouvrir_dialogue_template(cible)

            numero.on("keydown.enter", continuer)
            with ui.row().classes("w-full justify-end gap-2"):
                ui.button("Annuler", on_click=dlg.delete).props("flat")
                ui.button("Continuer", color="primary", on_click=continuer).mark("fiche-wa-continuer")
        dlg.open()

    def _dessiner_vue(self) -> None:
        if not self.charge:
            with ui.row().classes("items-center gap-2 text-sm text-ardoise py-3"):
                ui.spinner(size="sm", color="primary")
                ui.label("Chargement WhatsApp…")
            return

        if not self.est_configure:
            with ui.column().classes("w-full gap-2 py-2").mark("fiche-wa-non-configure"):
                ui.label("WhatsApp n’est pas encore configuré pour cet établissement.").classes("text-sm text-ardoise")
                if self._est_admin:
                    ui.link("Configurer WhatsApp", CHEMIN_WHATSAPP_ADMIN).classes(
                        "text-xs text-primary font-medium no-underline hover:underline"
                    )
            return

        cible = self._cible_envoi()
        with ui.column().classes("w-full gap-2").mark("fiche-wa-panneau"):
            with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                with ui.row().classes("items-center gap-2 flex-wrap"):
                    if self.conversation is not None:
                        if self.conversation.wa_id:
                            ui.label(formater_numero_affiche(self.conversation.wa_id)).classes(
                                "text-xs font-medium text-slate-700 tabular-nums"
                            )
                        badge(
                            "Fenêtre 24 h ouverte" if self.conversation.fenetre_ouverte else "Modèle requis",
                            "positive" if self.conversation.fenetre_ouverte else "warning",
                        )
                    elif isinstance(cible, str):
                        ui.label(f"Numéro : {formater_numero_affiche(cible)}").classes(
                            "text-xs font-medium text-slate-700 tabular-nums"
                        )
                    else:
                        ui.label("Aucun numéro de téléphone sur cette réservation.").classes("text-xs text-ardoise")
                ui.link("Ouvrir /whatsapp", CHEMIN_WHATSAPP).classes(
                    "text-xs text-primary no-underline hover:underline"
                )

            if cible is not None:
                with ui.row().classes("w-full gap-2 flex-wrap"):
                    ui.button(
                        "Lien de paiement",
                        icon="payments",
                        on_click=lambda: self._ouvrir_dialogue_lien_paiement(cible),
                    ).props("outline dense color=primary").mark("btn-wa-fiche-paiement")
                    ui.button(
                        "Facture / Devis PDF",
                        icon="picture_as_pdf",
                        on_click=lambda: self._ouvrir_dialogue_document(cible),
                    ).props("outline dense color=primary").mark("btn-wa-fiche-pdf")
                    ui.button(
                        "Modèle approuvé",
                        icon="article",
                        on_click=lambda: self._ouvrir_dialogue_template(cible),
                    ).props("flat dense color=primary").mark("btn-wa-fiche-template")

            with ui.column().classes(
                "w-full flex-nowrap gap-1.5 max-h-72 overflow-y-auto overflow-x-hidden "
                "bg-slate-50 border border-slate-200 rounded-lg p-2"
            ):
                if not self.messages:
                    with ui.column().classes("w-full items-center justify-center gap-2 py-4"):
                        ui.label("Aucun message WhatsApp pour cette réservation.").classes("text-xs text-ardoise")
                        if self.est_actif:
                            ui.button(
                                "Démarrer une conversation",
                                icon="add_comment",
                                color="primary",
                                on_click=self._demarrer_conversation,
                            ).props("dense").mark("btn-wa-fiche-demarrer")
                        else:
                            ui.label("La connexion WhatsApp est actuellement inactive.").classes(
                                "text-xs text-warning"
                            )
                for msg in self.messages:
                    est_entrant = msg.direction == DirectionMessageWhatsApp.entrant
                    est_tel = msg.direction == DirectionMessageWhatsApp.sortant_telephone
                    align = "items-start" if est_entrant else "items-end"
                    fond = (
                        "bg-white border border-slate-200"
                        if est_entrant
                        else ("bg-emerald-50 border border-emerald-200" if est_tel else "bg-primary-soft")
                    )
                    with ui.column().classes(f"w-full {align}"):
                        with ui.column().classes(f"max-w-[85%] rounded-lg px-2.5 py-1.5 gap-0.5 {fond}"):
                            if msg.direction == DirectionMessageWhatsApp.sortant_pms:
                                ui.label(msg.auteur or "Réception").classes("text-xs text-primary").mark("wa-auteur")
                            if est_tel:
                                ui.label("Téléphone").classes("text-[10px] font-semibold text-emerald-700")
                            if msg.supprime:
                                ui.label("Message supprimé").classes("text-xs italic text-ardoise")
                            else:
                                if msg.media_disponible:
                                    ui.link(
                                        msg.media_nom or "Pièce jointe",
                                        f"/whatsapp/medias/{msg.id}",
                                        new_tab=True,
                                    ).classes("text-xs text-primary font-medium no-underline hover:underline")
                                if msg.corps_texte:
                                    ui.label(msg.corps_texte).classes(
                                        "text-xs whitespace-pre-wrap [overflow-wrap:anywhere]"
                                    )
                            with ui.row().classes("items-center justify-end gap-1 text-[10px] text-ardoise"):
                                ui.label(_formater_heure(msg.horodate_whatsapp, self._fuseau)).classes("tabular-nums")
                                if not est_entrant and msg.statut_livraison in _ICONES_STATUT:
                                    icone, coul = _ICONES_STATUT[msg.statut_livraison]
                                    ui.icon(icone, size="0.8rem").classes(coul)

            if self.conversation is not None and self.conversation.fenetre_ouverte and self.est_actif:
                with ui.row().classes("w-full items-end gap-2 no-wrap"):
                    saisie = (
                        ui.textarea(placeholder="Répondre sur WhatsApp…").props("autogrow rows=1")
                        .props("dense outlined")
                        .classes("flex-1")
                        .mark("fiche-wa-composer")
                    )

                    bouton_reponses(saisie)

                    async def envoyer() -> None:
                        texte = (saisie.value or "").strip()
                        if not texte or self.conversation is None:
                            return
                        try:
                            await run_io(
                                envoyer_message_texte,
                                self.conversation.id,
                                texte,
                                user_id=self._user_id,
                                reservation_id=self._reservation_id,
                            )
                            saisie.set_value("")
                            await self.charger()
                        except ErreurWhatsApp as erreur:
                            ui.notify(str(erreur), type="negative")

                    ui.button("Envoyer", icon="send", color="primary", on_click=envoyer).props("dense").mark(
                        "btn-wa-fiche-envoyer"
                    )
