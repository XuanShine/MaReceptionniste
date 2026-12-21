"""Boîte de réception WhatsApp multi-tenant temps réel (/whatsapp)."""

from __future__ import annotations

import asyncio
import re
from datetime import datetime
from zoneinfo import ZoneInfo

from nicegui import ui

from ma_receptionniste.auth import current_user, est_admin_hotel_courant, hotel_courant_info
from ma_receptionniste.cache_redis import desinscrire_ecoute_whatsapp, enregistrer_ecoute_whatsapp
from ma_receptionniste.models import DirectionMessageWhatsApp, StatutLivraisonWhatsApp
from ma_receptionniste.pages.composants.whatsapp_outils import bouton_reponses
from ma_receptionniste.pages.layout import CHEMIN_WHATSAPP, CHEMIN_WHATSAPP_ADMIN, badge, etat_vide, page
from ma_receptionniste.tenant import contexte_hotel, exiger_hotel_id, run_io
from ma_receptionniste.whatsapp import (
    MIMES_MEDIA_ENVOI_AUTORISES,
    TAILLE_MAX_MEDIA_OCTETS,
    ErreurWhatsApp,
    ResumeConversationWhatsApp,
    ResumeMessageWhatsApp,
    TemplateWhatsApp,
    envoyer_message_template,
    envoyer_message_texte,
    envoyer_piece_jointe,
    etat_resume_whatsapp_hotel,
    formater_numero_affiche,
    lire_conversation,
    lire_messages_conversation,
    lister_conversations,
    lister_templates_hotel,
    marquer_conversation_lue,
    normaliser_wa_id,
    rattacher_conversation,
    rechercher_clients_pour_liaison,
    rechercher_reservations_pour_liaison,
)
from ma_receptionniste.whatsapp.service import conversation_pour_numero

_REGEX_VAR = re.compile(r"\{\{\s*(\d+)\s*\}\}")

_ICONES_STATUT: dict[StatutLivraisonWhatsApp, tuple[str, str, str]] = {
    StatutLivraisonWhatsApp.en_attente: ("schedule", "text-slate-400", "En attente"),
    StatutLivraisonWhatsApp.envoye: ("done", "text-slate-500", "Envoyé"),
    StatutLivraisonWhatsApp.distribue: ("done_all", "text-slate-500", "Distribué"),
    StatutLivraisonWhatsApp.lu: ("done_all", "text-sky-600", "Lu"),
    StatutLivraisonWhatsApp.echoue: ("error_outline", "text-red-600", "Échec"),
}


def _fuseau_hotel() -> ZoneInfo:
    hotel = hotel_courant_info()
    try:
        return ZoneInfo(hotel.timezone if hotel is not None else "Europe/Paris")
    except Exception:
        return ZoneInfo("Europe/Paris")


def _formater_heure(dt: datetime | None, tz: ZoneInfo) -> str:
    if dt is None:
        return ""
    return dt.astimezone(tz).strftime("%d/%m %H:%M")


def _titre_conversation(conv: ResumeConversationWhatsApp) -> str:
    return (
        conv.client_nom
        or conv.nom_profil_whatsapp
        or formater_numero_affiche(conv.wa_id)
        if (conv.client_nom or conv.nom_profil_whatsapp or conv.wa_id)
        else (conv.bsuid or "Contact WhatsApp")
    )


def _rendre_apercu_template(corps: str, parametres: list[str]) -> str:
    def _remplacer(match: re.Match[str]) -> str:
        idx = int(match.group(1)) - 1
        if 0 <= idx < len(parametres) and parametres[idx].strip():
            return parametres[idx].strip()
        return match.group(0)

    return _REGEX_VAR.sub(_remplacer, corps)


def _libelle_fenetre(conv: ResumeConversationWhatsApp, tz: ZoneInfo) -> tuple[str, str]:
    if conv.fenetre_ouverte and conv.fenetre_expire_le is not None:
        return (
            f"Fenêtre libre ouverte · jusqu’au {conv.fenetre_expire_le.astimezone(tz).strftime('%d/%m %H:%M')}",
            "positive",
        )
    return "Fenêtre 24 h expirée · modèle approuvé requis", "warning"


@ui.page(CHEMIN_WHATSAPP)
async def whatsapp_page() -> None:
    est_config, est_actif, numero_affiche = await run_io(etat_resume_whatsapp_hotel)  # type: ignore[misc]
    est_admin = await run_io(est_admin_hotel_courant)
    tz = await run_io(_fuseau_hotel)
    hotel_id = exiger_hotel_id()
    user = current_user()
    user_id = user.id if user is not None else None
    client_ui = ui.context.client
    boucle = asyncio.get_running_loop()

    if not est_config:
        with page(CHEMIN_WHATSAPP, "WhatsApp"):
            if est_admin:
                etat_vide(
                    "chat",
                    "Aucune connexion WhatsApp n’est configurée pour cet établissement.",
                    "Configurer WhatsApp",
                    CHEMIN_WHATSAPP_ADMIN,
                )
            else:
                etat_vide(
                    "chat",
                    "WhatsApp n’est pas encore configuré. Contactez un administrateur de l’établissement.",
                )
        return

    etat: dict[str, object] = {
        "filtre": "toutes",
        "recherche": "",
        "conversations": await run_io(lister_conversations),
        "conv_id": None,
        "conv_active": None,
        "messages": [],
    }
    convs_init: list[ResumeConversationWhatsApp] = etat["conversations"]  # type: ignore[assignment]
    if convs_init:
        premiere = convs_init[0]
        etat["conv_id"] = premiere.id
        etat["conv_active"] = premiere
        etat["messages"] = await run_io(lire_messages_conversation, premiere.id)

    async def charger_conversations() -> None:
        conversations = await run_io(
            lister_conversations,
            filtre=etat["filtre"],  # type: ignore[arg-type]
            recherche=str(etat["recherche"] or ""),
        )
        etat["conversations"] = conversations or []
        if not client_ui.is_deleted:
            vue_liste.refresh()

    async def selectionner_conversation(conv_id: int) -> None:
        etat["conv_id"] = conv_id
        conv = await run_io(lire_conversation, conv_id)
        messages = await run_io(lire_messages_conversation, conv_id)
        etat["conv_active"] = conv
        etat["messages"] = messages or []
        if conv is not None and conv.nb_non_lus > 0:
            await run_io(marquer_conversation_lue, conv_id)
            etat["conv_active"] = await run_io(lire_conversation, conv_id)
        await charger_conversations()
        vue_fil.refresh()

    async def rafraichir_temps_reel(conv_evt_id: int | None) -> None:
        if client_ui.is_deleted:
            return
        with contexte_hotel(hotel_id):
            await charger_conversations()
            if (
                not client_ui.is_deleted
                and etat["conv_id"] is not None
                and (conv_evt_id is None or conv_evt_id == etat["conv_id"])
            ):
                etat["conv_active"] = await run_io(lire_conversation, int(etat["conv_id"]))  # type: ignore[arg-type]
                etat["messages"] = await run_io(lire_messages_conversation, int(etat["conv_id"]))  # type: ignore[arg-type]
                if not client_ui.is_deleted:
                    vue_fil.refresh()

    def _on_evenement_whatsapp(evt_hotel_id: int, evt_conv_id: int | None, _type_evt: str) -> None:
        if evt_hotel_id != hotel_id or client_ui.is_deleted:
            return

        def _planifier() -> None:
            if not client_ui.is_deleted:
                with client_ui:
                    ui.timer(
                        0,
                        charger_conversations if _type_evt == "lu" else lambda: rafraichir_temps_reel(evt_conv_id),
                        once=True,
                    )

        try:
            boucle.call_soon_threadsafe(_planifier)
        except RuntimeError:
            pass

    enregistrer_ecoute_whatsapp(_on_evenement_whatsapp)
    client_ui.on_disconnect(lambda: desinscrire_ecoute_whatsapp(_on_evenement_whatsapp))

    async def ouvrir_dialogue_liaison(conv: ResumeConversationWhatsApp) -> None:
        clients_opts = await run_io(rechercher_clients_pour_liaison) or []
        resas_opts = await run_io(rechercher_reservations_pour_liaison) or []
        options_clients = {0: "— Aucun client —", **{cid: lib for cid, lib in clients_opts}}
        options_resas = {0: "— Aucune réservation —", **{rid: lib for rid, lib in resas_opts}}
        with (
            ui.dialog() as dlg,
            ui.card().classes("w-[30rem] max-w-[95vw] p-5 gap-3"),
        ):
            ui.label("Rattacher la conversation").classes("text-base font-semibold")
            sel_client = ui.select(
                options=options_clients,
                value=conv.client_id or 0,
                label="Client",
                with_input=True,
            ).classes("w-full")
            sel_resa = ui.select(
                options=options_resas,
                value=conv.reservation_id or 0,
                label="Réservation",
                with_input=True,
            ).classes("w-full").mark("sel-liaison-reservation")
            with ui.row().classes("w-full justify-end gap-2"):
                ui.button("Annuler", on_click=dlg.close).props("flat")

                async def valider() -> None:
                    cid = int(sel_client.value or 0) or None
                    rid = int(sel_resa.value or 0) or None
                    try:
                        etat["conv_active"] = await run_io(
                            rattacher_conversation,
                            conv.id,
                            client_id=cid,
                            reservation_id=rid,
                        )
                        dlg.close()
                        await charger_conversations()
                        vue_fil.refresh()
                        ui.notify("Liaison mise à jour.", type="positive")
                    except ErreurWhatsApp as erreur:
                        ui.notify(str(erreur), type="negative")

                ui.button("Enregistrer", color="primary", on_click=valider).mark("btn-valider-liaison")
        dlg.open()

    async def nouvelle_conversation() -> None:
        with ui.dialog() as dlg, ui.card().classes("w-96 max-w-full"):
            ui.label("Nouvelle conversation").classes("font-semibold")
            numero = ui.input("Téléphone", placeholder="+33 6 12 34 56 78").classes("w-full").mark("wa-numero")
            ui.label("Pour un premier contact, choisissez ensuite un modèle approuvé.").classes("text-sm")

            async def continuer() -> None:
                brut = (numero.value or "").strip()
                cible = normaliser_wa_id(brut)
                if not cible or not re.fullmatch(r"[+]?[0-9 ().-]+", brut):
                    ui.notify("Numéro WhatsApp invalide.", type="warning")
                    return
                identifiant = await run_io(conversation_pour_numero, cible)
                if identifiant is not None:
                    await selectionner_conversation(identifiant)
                else:
                    with client_ui:
                        await ouvrir_dialogue_template(cible)
                dlg.delete()

            with ui.row():
                ui.button("Annuler", on_click=dlg.delete).props("flat")
                ui.button("Continuer", on_click=continuer).mark("wa-continuer")
        dlg.open()

    async def ouvrir_dialogue_template(cible: int | str) -> None:
        try:
            templates = await run_io(lister_templates_hotel) or []
        except ErreurWhatsApp as erreur:
            ui.notify(str(erreur), type="negative")
            return
        if not templates:
            ui.notify("Aucun modèle WhatsApp approuvé n’est disponible.", type="warning")
            return

        par_cle: dict[str, TemplateWhatsApp] = {f"{t.nom}::{t.langue}": t for t in templates}
        options = {cle: f"{t.nom} ({t.langue})" for cle, t in par_cle.items()}
        premiere_cle = next(iter(options))
        inputs_vars: list[ui.input] = []

        with (
            ui.dialog() as dlg,
            ui.card().classes("w-[34rem] max-w-[95vw] p-5 gap-3"),
        ):
            ui.label("Envoyer un modèle WhatsApp approuvé").classes("text-base font-semibold")
            if isinstance(cible, str):
                ui.label(formater_numero_affiche(cible))
            sel_tpl = ui.select(options=options, value=premiere_cle, label="Modèle").classes("w-full")
            zone_vars = ui.column().classes("w-full gap-2")
            zone_apercu = ui.label("").classes(
                "w-full text-sm bg-slate-50 border border-slate-200 rounded-lg p-3 whitespace-pre-wrap"
            )

            def maj_apercu() -> None:
                tpl = par_cle.get(str(sel_tpl.value or ""))
                if tpl is None:
                    return
                vals = [inp.value or "" for inp in inputs_vars]
                zone_apercu.set_text(_rendre_apercu_template(tpl.corps, vals))

            def reconstruire_champs() -> None:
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

            sel_tpl.on_value_change(lambda _: reconstruire_champs())
            reconstruire_champs()

            with ui.row().classes("w-full justify-end gap-2"):
                ui.button("Annuler", on_click=dlg.close).props("flat")

                async def envoyer() -> None:
                    tpl = par_cle.get(str(sel_tpl.value or ""))
                    if tpl is None:
                        return
                    params = [(inp.value or "").strip() for inp in inputs_vars]
                    if any(not p for p in params):
                        ui.notify("Renseignez toutes les variables du modèle.", type="warning")
                        return
                    apercu = _rendre_apercu_template(tpl.corps, params)
                    try:
                        message = await run_io(
                            envoyer_message_template,
                            cible,
                            tpl.nom,
                            tpl.langue,
                            params,
                            apercu_texte=apercu,
                            user_id=user_id,
                        )
                        dlg.close()
                        if message is not None:
                            await selectionner_conversation(message.conversation_id)
                        ui.notify("Modèle envoyé.", type="positive")
                    except ErreurWhatsApp as erreur:
                        ui.notify(str(erreur), type="negative")

                ui.button("Envoyer le modèle", icon="send", color="primary", on_click=envoyer)
        dlg.open()

    @ui.refreshable
    def vue_liste() -> None:
        convs: list[ResumeConversationWhatsApp] = etat["conversations"]  # type: ignore[assignment]
        actif_id = etat["conv_id"]
        if not convs:
            ui.label("Aucune conversation.").classes("text-sm text-ardoise p-4")
            return
        for conv in convs:
            est_sel = conv.id == actif_id
            classes = (
                "w-full p-3 border-b border-slate-100 cursor-pointer gap-1 transition-colors "
                + ("bg-primary-soft" if est_sel else "hover:bg-slate-50")
            )
            with ui.column().classes(classes).on(
                "click",
                lambda _, cid=conv.id: selectionner_conversation(cid),
            ).mark(f"wa-conv-{conv.id}"):
                with ui.row().classes("w-full items-center justify-between gap-2 no-wrap"):
                    ui.label(_titre_conversation(conv)).classes("text-sm font-semibold truncate flex-1")
                    if conv.nb_non_lus > 0:
                        badge(str(conv.nb_non_lus), "positive")
                    else:
                        ui.label(_formater_heure(conv.dernier_message_le, tz)).classes(
                            "text-[11px] text-ardoise tabular-nums whitespace-nowrap"
                        )
                if conv.wa_id:
                    ui.label(formater_numero_affiche(conv.wa_id)).classes("text-[11px] text-ardoise tabular-nums")
                if conv.dernier_apercu:
                    ui.label(conv.dernier_apercu).classes("text-xs text-slate-600 truncate w-full")
                if conv.reservation_libelle:
                    with ui.row().classes("items-center gap-1 text-[11px] text-primary"):
                        ui.icon("link", size="0.8rem")
                        ui.label(conv.reservation_libelle).classes("truncate")

    @ui.refreshable
    def vue_fil() -> None:
        conv: ResumeConversationWhatsApp | None = etat["conv_active"]  # type: ignore[assignment]
        if conv is None:
            with ui.column().classes("w-full h-full items-center justify-center p-8 text-ardoise gap-2"):
                ui.icon("chat_bubble_outline", size="2.5rem")
                ui.label("Sélectionnez une conversation WhatsApp.").classes("text-sm")
            return

        libelle_fen, couleur_fen = _libelle_fenetre(conv, tz)
        with ui.row().classes("w-full items-center justify-between gap-2 p-3 border-b border-slate-200 flex-wrap"):
            with ui.column().classes("gap-0.5 min-w-0"):
                with ui.row().classes("items-center gap-2 flex-wrap"):
                    ui.label(_titre_conversation(conv)).classes("text-base font-semibold")
                    badge(libelle_fen, couleur_fen)
                with ui.row().classes("items-center gap-2 text-xs text-ardoise flex-wrap"):
                    if conv.wa_id:
                        ui.label(formater_numero_affiche(conv.wa_id)).classes("tabular-nums")
                    if conv.reservation_uuid and conv.reservation_libelle:
                        ui.link(conv.reservation_libelle, f"/reservations/{conv.reservation_uuid}").classes(
                            "text-primary font-medium no-underline hover:underline"
                        )
            ui.button(
                "Rattacher",
                icon="link",
                on_click=lambda: ouvrir_dialogue_liaison(conv),
            ).props("flat dense color=primary").mark("btn-rattacher-conv")

        messages: list[ResumeMessageWhatsApp] = etat["messages"]  # type: ignore[assignment]
        with ui.column().classes("w-full flex-1 overflow-y-auto p-3 gap-2 bg-slate-50 min-h-[20rem] max-h-[58vh]"):
            if not messages:
                ui.label("Aucun message dans ce fil.").classes("text-sm text-ardoise")
            for msg in messages:
                est_entrant = msg.direction == DirectionMessageWhatsApp.entrant
                est_tel = msg.direction == DirectionMessageWhatsApp.sortant_telephone
                align = "items-start" if est_entrant else "items-end"
                fond = (
                    "bg-white border border-slate-200 text-slate-900"
                    if est_entrant
                    else ("bg-emerald-50 border border-emerald-200 text-slate-900" if est_tel else "bg-primary-soft")
                )
                with ui.column().classes(f"w-full {align}"):
                    with ui.column().classes(f"max-w-[82%] rounded-xl px-3 py-2 gap-1 {fond}"):
                        if msg.direction == DirectionMessageWhatsApp.sortant_pms:
                            ui.label(msg.auteur or "Réception").classes("text-xs text-primary").mark("wa-auteur")
                        if est_tel:
                            with ui.row().classes("items-center gap-1 text-[11px] font-medium text-emerald-700"):
                                ui.icon("smartphone", size="0.85rem")
                                ui.label("Téléphone (Coexistence)")
                        elif msg.type_message == "template" and msg.template_nom:
                            with ui.row().classes("items-center gap-1 text-[11px] font-medium text-primary"):
                                ui.icon("article", size="0.85rem")
                                ui.label(f"Modèle : {msg.template_nom}")

                        if msg.supprime:
                            ui.label("Message supprimé").classes("text-xs italic text-ardoise")
                        else:
                            if msg.media_disponible:
                                url_media = f"/whatsapp/medias/{msg.id}"
                                if (msg.media_mime or "").startswith("image/"):
                                    ui.image(url_media).classes("w-60 max-w-full rounded-lg")
                                ui.link(
                                    msg.media_nom or "Télécharger la pièce jointe",
                                    url_media,
                                    new_tab=True,
                                ).classes("text-xs text-primary font-medium no-underline hover:underline")
                            elif msg.media_id_meta:
                                ui.label("Média en cours de récupération…").classes("text-xs italic text-ardoise")
                            if msg.corps_texte:
                                ui.label(msg.corps_texte).classes(
                                    "text-sm whitespace-pre-wrap [overflow-wrap:anywhere]"
                                )

                        with ui.row().classes("items-center justify-end gap-1 text-[11px] text-ardoise"):
                            if msg.modifie:
                                ui.label("(modifié)").classes("italic")
                            ui.label(_formater_heure(msg.horodate_whatsapp, tz)).classes("tabular-nums")
                            if not est_entrant and msg.statut_livraison in _ICONES_STATUT:
                                icone, couleur_ic, infobulle = _ICONES_STATUT[msg.statut_livraison]
                                ic = ui.icon(icone, size="0.95rem").classes(couleur_ic)
                                texte_tip = f"{infobulle} · {msg.erreur_detail}" if msg.erreur_detail else infobulle
                                ic.tooltip(texte_tip)

        with ui.column().classes("w-full p-3 border-t border-slate-200 gap-2 bg-white"):
            if conv.fenetre_ouverte:
                with ui.row().classes("w-full items-end gap-2 no-wrap"):
                    saisie = (
                        ui.textarea(placeholder="Écrire un message WhatsApp…")
                        .props("rows=1 autogrow outlined dense")
                        .classes("flex-1")
                        .mark("wa-composer-texte")
                    )

                    bouton_reponses(saisie)

                    async def envoyer_texte() -> None:
                        texte = (saisie.value or "").strip()
                        if not texte:
                            return
                        try:
                            await run_io(envoyer_message_texte, conv.id, texte, user_id=user_id)
                            saisie.set_value("")
                            etat["conv_active"] = await run_io(lire_conversation, conv.id)
                            etat["messages"] = await run_io(lire_messages_conversation, conv.id)
                            await charger_conversations()
                            vue_fil.refresh()
                        except ErreurWhatsApp as erreur:
                            ui.notify(str(erreur), type="negative")

                    ui.button("Envoyer", icon="send", color="primary", on_click=envoyer_texte).mark(
                        "btn-wa-envoyer"
                    )
            else:
                ui.label(
                    "Plus de 24 h se sont écoulées depuis le dernier message du client. "
                    "Utilisez un modèle approuvé pour reprendre la conversation."
                ).classes("text-xs text-warning")
            with ui.row().classes("w-full justify-between items-center gap-2 flex-wrap"):
                with ui.row().classes("items-center gap-2 flex-wrap"):
                    ui.button(
                        "Envoyer un modèle approuvé",
                        icon="article",
                        on_click=lambda: ouvrir_dialogue_template(conv.id),
                    ).props("flat dense color=primary").mark("btn-wa-template")
                    if conv.fenetre_ouverte:
                        async def gerer_upload_pj(evt) -> None:
                            try:
                                contenu = await evt.file.read()
                                mime = (evt.file.content_type or "application/octet-stream").lower()
                                if mime not in MIMES_MEDIA_ENVOI_AUTORISES:
                                    ui.notify("Format autorisé : PDF, JPEG, PNG ou WebP.", type="warning")
                                    return
                                if len(contenu) > TAILLE_MAX_MEDIA_OCTETS:
                                    ui.notify("Fichier trop volumineux (16 Mo max).", type="warning")
                                    return
                                await run_io(
                                    envoyer_piece_jointe,
                                    conv.id,
                                    contenu,
                                    mime,
                                    evt.file.name,
                                    user_id=user_id,
                                )
                                etat["messages"] = await run_io(lire_messages_conversation, conv.id)
                                await charger_conversations()
                                vue_fil.refresh()
                                ui.notify("Pièce jointe envoyée.", type="positive")
                            except ErreurWhatsApp as erreur:
                                ui.notify(str(erreur), type="negative")

                        ui.upload(
                            label="Pièce jointe (PDF / image)",
                            auto_upload=True,
                            max_file_size=TAILLE_MAX_MEDIA_OCTETS,
                            on_upload=gerer_upload_pj,
                        ).props('accept=".pdf,.jpg,.jpeg,.png,.webp" flat dense').classes("max-w-xs").mark(
                            "wa-upload-pj"
                        )
                if not est_actif:
                    ui.label("Connexion inactive").classes("text-xs text-negative")

    with page(CHEMIN_WHATSAPP, "WhatsApp", pleine_largeur=True):
        with ui.column().classes("w-full gap-3"):
            if not est_actif:
                with ui.row().classes(
                    "w-full items-center justify-between gap-2 rounded-lg bg-amber-50 border border-amber-200 px-3 py-2"
                ):
                    ui.label("La connexion WhatsApp est actuellement inactive.").classes("text-sm text-amber-900")
                    if est_admin:
                        ui.link("Paramètres WhatsApp", CHEMIN_WHATSAPP_ADMIN).classes(
                            "text-sm text-primary font-medium"
                        )
            else:
                with ui.row().classes("w-full justify-between items-center"):
                    if numero_affiche:
                        ui.label(f"Ligne active : {numero_affiche}").classes("text-xs text-ardoise")
                    ui.button("Nouvelle conversation", icon="add_comment", on_click=nouvelle_conversation).mark(
                        "wa-nouvelle"
                    )

            with ui.element("div").classes(
                "w-full grid grid-cols-1 md:grid-cols-[20rem_1fr] border border-slate-200 rounded-xl "
                "bg-white overflow-hidden min-h-[34rem]"
            ):
                with ui.column().classes("w-full border-b md:border-b-0 md:border-r border-slate-200 gap-0"):
                    with ui.column().classes("w-full p-3 gap-2 border-b border-slate-100"):
                        recherche_inp = (
                            ui.input(placeholder="Rechercher un nom ou numéro…")
                            .props("dense outlined clearable")
                            .classes("w-full")
                        )

                        async def maj_recherche(_evt=None) -> None:
                            etat["recherche"] = recherche_inp.value or ""
                            await charger_conversations()

                        recherche_inp.on_value_change(maj_recherche)

                        filtre_toggle = ui.toggle(
                            {"toutes": "Toutes", "non_lues": "Non lues", "non_rattachees": "Sans résa"},
                            value="toutes",
                        ).props("dense no-caps spread unelevated toggle-color=primary").classes("w-full text-xs")

                        async def maj_filtre(_evt=None) -> None:
                            etat["filtre"] = filtre_toggle.value or "toutes"
                            await charger_conversations()

                        filtre_toggle.on_value_change(maj_filtre)

                    with ui.column().classes("w-full flex-1 overflow-y-auto max-h-[65vh] gap-0"):
                        vue_liste()

                with ui.column().classes("w-full h-full gap-0"):
                    vue_fil()
