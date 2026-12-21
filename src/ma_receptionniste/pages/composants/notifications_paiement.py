"""Cloche et panneau temps réel des notifications de paiements dans le layout commun."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import suppress
from datetime import UTC, datetime
from functools import partial
from typing import Any
from weakref import WeakKeyDictionary
from zoneinfo import ZoneInfo

from nicegui import Client, ui

from ma_receptionniste.cache_redis import enregistrer_ecoute_evenement_paiement
from ma_receptionniste.facturation import format_euros
from ma_receptionniste.models import RoleNotificationPaiement, TypeNotificationPaiement
from ma_receptionniste.paiements import (
    ResumeNotificationPaiement,
    compter_notifications_non_lues,
    lister_notifications_paiement,
    marquer_notification_lue,
    marquer_toutes_notifications_lues,
)
from ma_receptionniste.tenant import run_io

CLE_CONTROLEUR_NOTIFS = "notifications_paiement"

_STYLES_NOTIFICATION: dict[TypeNotificationPaiement, tuple[str, str, str]] = {
    TypeNotificationPaiement.paiement_recu: ("check_circle", "positive", "positive"),
    TypeNotificationPaiement.preautorisation_recue: ("verified_user", "primary", "positive"),
    TypeNotificationPaiement.remboursement_a_valider: ("approval", "warning", "warning"),
    TypeNotificationPaiement.remboursement_execute: ("undo", "ardoise", "info"),
    TypeNotificationPaiement.remboursement_externe: ("sync_problem", "warning", "warning"),
    TypeNotificationPaiement.litige_ouvert: ("gavel", "negative", "negative"),
    TypeNotificationPaiement.echec_paiement: ("error_outline", "negative", "negative"),
}

_CONTROLEURS_ACTIFS: WeakKeyDictionary[Client, ControleurNotificationsPaiement] = WeakKeyDictionary()


def _formater_dt(dt: datetime, tz: ZoneInfo) -> str:
    ref = dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt
    return ref.astimezone(tz).strftime("%d/%m/%Y %H:%M")


def _texte_badge(nombre: int) -> str:
    return "99+" if nombre > 99 else str(max(0, nombre))


def _style_notif(type_brut: TypeNotificationPaiement | str) -> tuple[str, str, str]:
    try:
        cle = type_brut if isinstance(type_brut, TypeNotificationPaiement) else TypeNotificationPaiement(str(type_brut))
    except ValueError:
        return "notifications", "ardoise", "info"
    return _STYLES_NOTIFICATION.get(cle, ("notifications", "ardoise", "info"))


class ControleurNotificationsPaiement:
    """Gère la pastille, le panneau et la poussée temps réel pour un client NiceGUI."""

    def __init__(
        self,
        *,
        hotel_id: int | None,
        user_id: int | None,
        est_admin: bool,
        fuseau: ZoneInfo,
    ) -> None:
        self.client = ui.context.client
        self.hotel_id = hotel_id
        self.user_id = user_id
        self.est_admin = bool(est_admin)
        self.fuseau = fuseau
        self.filtre_non_lues = False
        self.hooks_page: list[Callable[[dict[str, Any]], Awaitable[None]]] = []
        self._taches: set[asyncio.Task[Any]] = set()
        self.badge_el: ui.badge | None = None
        self.dialogue: ui.dialog | None = None
        self._zone_liste: Callable[[], None] | None = None
        self._notifs_chargees: list[ResumeNotificationPaiement] = []
        self._btn_tout_lire: ui.button | None = None

        try:
            self.loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:
            self.loop = None

        if hotel_id is not None:
            try:
                self.nb_non_lues = compter_notifications_non_lues(
                    est_admin=self.est_admin,
                    hotel_id=hotel_id,
                )
            except Exception:
                self.nb_non_lues = 0
        else:
            self.nb_non_lues = 0

        self.client.storage[CLE_CONTROLEUR_NOTIFS] = self
        if hotel_id is not None:
            _CONTROLEURS_ACTIFS[self.client] = self
        self.client.on_disconnect(self._nettoyer)

    def _nettoyer(self) -> None:
        _CONTROLEURS_ACTIFS.pop(self.client, None)
        for tache in list(self._taches):
            if not tache.done():
                tache.cancel()
        self._taches.clear()

    def _maj_badge(self) -> None:
        if self.badge_el is not None and not self.badge_el.is_deleted:
            self.badge_el.set_text(_texte_badge(self.nb_non_lues))
            self.badge_el.set_visibility(self.nb_non_lues > 0)
        if self._btn_tout_lire is not None and not self._btn_tout_lire.is_deleted:
            self._btn_tout_lire.set_visibility(self.nb_non_lues > 0)

    def monter_bouton(self, *, reduit: bool = False) -> None:
        del reduit
        bouton = (
            ui.button(icon="notifications", on_click=self.ouvrir_panneau)
            .props("flat round dense color=ardoise")
            .mark("btn-notifications-paiement")
        )
        bouton.props["aria-label"] = "Notifications paiements"
        bouton.tooltip("Notifications paiements")
        with bouton:
            self.badge_el = (
                ui.badge(_texte_badge(self.nb_non_lues), color="negative")
                .props("floating rounded")
                .mark("badge-notifications-paiement")
            )
            self.badge_el.set_visibility(self.nb_non_lues > 0)

    async def _recharger_panneau(self) -> None:
        if self.hotel_id is None or self.client.is_deleted:
            return
        notifs = await run_io(
            partial(
                lister_notifications_paiement,
                non_lues_seulement=self.filtre_non_lues,
                limite=30,
                est_admin=self.est_admin,
                hotel_id=self.hotel_id,
            )
        )
        nb = await run_io(
            partial(
                compter_notifications_non_lues,
                est_admin=self.est_admin,
                hotel_id=self.hotel_id,
            )
        )
        if self.client.is_deleted:
            return
        self._notifs_chargees = list(notifs or [])
        self.nb_non_lues = int(nb or 0)
        self._maj_badge()
        if self._zone_liste is not None:
            self._zone_liste()

    async def _marquer_lue(self, notification_id: int) -> None:
        if self.hotel_id is None:
            return
        ok = await run_io(
            partial(
                marquer_notification_lue,
                notification_id,
                user_id=self.user_id,
                est_admin=self.est_admin,
                hotel_id=self.hotel_id,
            )
        )
        if ok:
            await self._recharger_panneau()

    async def _ouvrir_reservation_notif(self, notif: ResumeNotificationPaiement) -> None:
        if not notif.est_lue and self.hotel_id is not None:
            await run_io(
                partial(
                    marquer_notification_lue,
                    notif.id,
                    user_id=self.user_id,
                    est_admin=self.est_admin,
                    hotel_id=self.hotel_id,
                )
            )
        if self.dialogue is not None and not self.dialogue.is_deleted:
            self.dialogue.close()
        if notif.reservation_uuid:
            ui.navigate.to(f"/reservations/{notif.reservation_uuid}")

    async def _tout_marquer_lu(self) -> None:
        if self.hotel_id is None:
            return
        await run_io(
            partial(
                marquer_toutes_notifications_lues,
                user_id=self.user_id,
                est_admin=self.est_admin,
                hotel_id=self.hotel_id,
            )
        )
        await self._recharger_panneau()

    async def _changer_filtre(self, non_lues: bool) -> None:
        self.filtre_non_lues = non_lues
        await self._recharger_panneau()

    async def ouvrir_panneau(self) -> None:
        if self.hotel_id is None or self.client.is_deleted:
            return
        if self.dialogue is not None and not self.dialogue.is_deleted:
            await self._recharger_panneau()
            self.dialogue.open()
            return

        with (
            self.client.layout,
            ui.dialog().mark("dialogue-notifications-paiement") as dialogue,
            ui.card().classes("w-[34rem] max-w-[96vw] max-h-[85vh] overflow-y-auto p-4 sm:p-5 gap-3"),
        ):
            self.dialogue = dialogue
            with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                ui.label("Notifications paiements").classes("text-base font-semibold")
                self._btn_tout_lire = (
                    ui.button("Tout marquer comme lu", icon="done_all", on_click=self._tout_marquer_lu)
                    .props("flat dense no-caps size=sm color=primary")
                    .mark("btn-notifs-tout-lire")
                )
                self._btn_tout_lire.set_visibility(self.nb_non_lues > 0)

            with ui.row().classes("w-full items-center gap-2"):
                btn_toutes = (
                    ui.button("Toutes", on_click=lambda: self._changer_filtre(False))
                    .props("dense no-caps size=sm")
                    .mark("filtre-notifs-toutes")
                )
                btn_non_lues = (
                    ui.button("Non lues", on_click=lambda: self._changer_filtre(True))
                    .props("dense no-caps size=sm")
                    .mark("filtre-notifs-non-lues")
                )

            def maj_boutons_filtre() -> None:
                if self.filtre_non_lues:
                    btn_toutes.props("flat color=ardoise", remove="unelevated color=primary")
                    btn_non_lues.props("unelevated color=primary", remove="flat color=ardoise")
                else:
                    btn_toutes.props("unelevated color=primary", remove="flat color=ardoise")
                    btn_non_lues.props("flat color=ardoise", remove="unelevated color=primary")

            conteneur_liste = ui.column().classes("w-full gap-2")

            def rendre_liste() -> None:
                if conteneur_liste.is_deleted:
                    return
                maj_boutons_filtre()
                conteneur_liste.clear()
                with conteneur_liste:
                    if not self._notifs_chargees:
                        ui.label(
                            "Aucune notification non lue." if self.filtre_non_lues else "Aucune notification."
                        ).classes("text-sm text-ardoise py-4 text-center w-full")
                        return
                    for notif in self._notifs_chargees:
                        icone, couleur, _ = _style_notif(notif.type_notification)
                        fond = "bg-primary-soft/30 border-primary/20" if not notif.est_lue else "bg-white"
                        with (
                            ui.card()
                            .props("flat bordered")
                            .classes(f"w-full rounded-lg p-2.5 gap-1 {fond}")
                            .mark(f"notif-paiement-{notif.id}")
                        ):
                            with ui.row().classes("w-full items-start justify-between gap-2 no-wrap"):
                                with ui.row().classes("items-start gap-2 min-w-0 flex-1 no-wrap"):
                                    ui.icon(icone, size="1.2rem").classes(f"text-{couleur} mt-0.5 shrink-0")
                                    with ui.column().classes("gap-0.5 min-w-0 flex-1"):
                                        with ui.row().classes("items-center gap-1.5 flex-wrap"):
                                            ui.label(notif.titre).classes(
                                                "text-sm font-semibold text-slate-900"
                                                if not notif.est_lue
                                                else "text-sm font-medium text-slate-700"
                                            )
                                            if notif.destinataire_role == RoleNotificationPaiement.admin:
                                                ui.badge("Admin").props(
                                                    "color=warning-soft text-color=warning"
                                                ).classes("px-1.5 py-0.5 text-[11px] font-semibold")
                                        ui.label(notif.message).classes(
                                            "text-xs text-slate-700 [overflow-wrap:anywhere]"
                                        )
                                        meta = [_formater_dt(notif.cree_le, self.fuseau)]
                                        if notif.client_nom:
                                            meta.append(notif.client_nom)
                                        if notif.montant_centimes is not None:
                                            meta.append(format_euros(notif.montant_centimes))
                                        ui.label(" · ".join(meta)).classes("text-[11px] text-ardoise")
                                with ui.column().classes("items-end gap-1 shrink-0"):
                                    if notif.reservation_uuid:
                                        ui.button(
                                            "Ouvrir",
                                            on_click=lambda n=notif: self._ouvrir_reservation_notif(n),
                                        ).props("flat dense no-caps size=xs color=primary").mark(
                                            f"btn-ouvrir-notif-{notif.id}"
                                        )
                                    if not notif.est_lue:
                                        ui.button(
                                            "Lu",
                                            on_click=lambda nid=notif.id: self._marquer_lue(nid),
                                        ).props("flat dense no-caps size=xs color=ardoise").mark(
                                            f"btn-lire-notif-{notif.id}"
                                        )

            self._zone_liste = rendre_liste
            with ui.row().classes("w-full justify-end"):
                ui.button("Fermer", on_click=dialogue.close).props("flat no-caps")

        await self._recharger_panneau()
        dialogue.open()

    async def recevoir_evenement(self, evenement: dict[str, Any]) -> None:
        if self.client.is_deleted or self.hotel_id is None:
            return
        try:
            nb = await run_io(
                partial(
                    compter_notifications_non_lues,
                    est_admin=self.est_admin,
                    hotel_id=self.hotel_id,
                )
            )
        except Exception:
            return
        if self.client.is_deleted:
            return
        self.nb_non_lues = int(nb or 0)
        titre = str(evenement.get("titre") or "Paiement en ligne")
        message = str(evenement.get("message") or "").strip()
        _, _, ton = _style_notif(str(evenement.get("type_notification") or ""))
        texte_toast = f"{titre} — {message}" if message else titre

        with self.client:
            self._maj_badge()
            ui.notify(texte_toast, type=ton)
            if self.dialogue is not None and not self.dialogue.is_deleted and self.dialogue.value:
                await self._recharger_panneau()
            for hook in list(self.hooks_page):
                if self.client.is_deleted:
                    return
                with suppress(Exception):
                    await hook(evenement)


def enregistrer_hook_paiement_client(callback: Callable[[dict[str, Any]], Awaitable[None]]) -> None:
    """Rattache un rafraîchissement de page au contrôleur de notifications du client courant."""
    try:
        client = ui.context.client
    except RuntimeError:
        return
    ctrl = client.storage.get(CLE_CONTROLEUR_NOTIFS)
    if isinstance(ctrl, ControleurNotificationsPaiement) and callback not in ctrl.hooks_page:
        ctrl.hooks_page.append(callback)


def _sur_evenement_paiement(hotel_id: int, evenement: dict[str, Any]) -> None:
    role_cible = str(evenement.get("destinataire_role") or RoleNotificationPaiement.tous.value)
    for ctrl in list(_CONTROLEURS_ACTIFS.values()):
        if ctrl.client.is_deleted or ctrl.hotel_id != hotel_id:
            continue
        if role_cible == RoleNotificationPaiement.admin.value and not ctrl.est_admin:
            continue
        releve = ctrl.client.storage.get("releve")
        if releve is not None and (releve.depart or releve.verrouillee or releve.compte_revoque):
            continue
        boucle = ctrl.loop
        if boucle is None or boucle.is_closed():
            continue

        def _planifier(c: ControleurNotificationsPaiement = ctrl) -> None:
            if c.client.is_deleted:
                return
            tache = c.loop.create_task(c.recevoir_evenement(evenement))  # type: ignore[union-attr]
            c._taches.add(tache)
            tache.add_done_callback(c._taches.discard)

        try:
            courante = asyncio.get_running_loop()
        except RuntimeError:
            courante = None
        if courante is boucle:
            _planifier()
        else:
            with suppress(RuntimeError):
                boucle.call_soon_threadsafe(_planifier)


enregistrer_ecoute_evenement_paiement(_sur_evenement_paiement)
