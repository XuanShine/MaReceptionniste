import asyncio
from collections.abc import Awaitable, Callable
from contextlib import suppress
from contextvars import copy_context

from nicegui import background_tasks, ui

from ma_receptionniste.cache_redis import (
    desinscrire_ecoute_reservations_internet,
    enregistrer_ecoute_reservations_internet,
)
from ma_receptionniste.reservations_internet import compter_reservations_internet_a_ajouter
from ma_receptionniste.tenant import contexte_hotel, run_io


def suivre_reservations_internet(hotel_id: int, action: Callable[[], Awaitable[None]]) -> None:
    """Lance ``action`` sur la page courante à chaque changement des réservations Internet de l'hôtel."""
    client = ui.context.client
    boucle = asyncio.get_running_loop()
    # L'événement vient d'un thread sans session : l'action s'exécute dans le contexte de la page.
    contexte = copy_context()

    async def executer() -> None:
        if client.is_deleted:
            return
        with contexte_hotel(hotel_id):
            await action()

    def planifier() -> None:
        if not client.is_deleted:
            background_tasks.create(executer(), name="reservations-internet", context=client)

    def evenement(hid: int) -> None:
        if hid == hotel_id and not client.is_deleted:
            with suppress(RuntimeError):
                boucle.call_soon_threadsafe(planifier, context=contexte)

    enregistrer_ecoute_reservations_internet(evenement)
    client.on_delete(lambda: desinscrire_ecoute_reservations_internet(evenement))


class VoyantReservationsInternet:
    """Allume l'entrée « Réservations Internet » du menu tant qu'il reste des réservations à ajouter."""

    def __init__(self, hotel_id: int) -> None:
        self._hotel_id = hotel_id
        self._client = ui.context.client
        self._total = 0
        self._entree: ui.element | None = None
        self._pastille: ui.badge | None = None
        suivre_reservations_internet(hotel_id, self.actualiser)
        self._client.on_connect(self.actualiser)

    async def actualiser(self) -> None:
        with contexte_hotel(self._hotel_id):
            total = await run_io(compter_reservations_internet_a_ajouter)
        if self._client.is_deleted or total is None:
            return
        self._total = total
        self._appliquer()

    def monter(self, entree: ui.element, *, reduit: bool) -> None:
        self._entree = entree
        entree.classes("relative")
        with entree:
            self._pastille = (
                ui.badge("", color=None)
                .props("rounded")
                .classes("absolute top-0 right-0" if reduit else "ml-auto")
                .mark("reservations-internet-a-ajouter")
            )
        self._appliquer()

    def _appliquer(self) -> None:
        if self._entree is None or self._entree.is_deleted or self._pastille is None or self._pastille.is_deleted:
            return
        allume = self._total > 0
        if allume:
            self._entree.classes(add="menu-entree-allumee")
            self._pastille.props["aria-label"] = f"{self._total} réservation{'s' if self._total > 1 else ''} à ajouter"
        else:
            self._entree.classes(remove="menu-entree-allumee")
            self._pastille.props.pop("aria-label", None)
        self._pastille.set_text(str(self._total))
        self._pastille.set_visibility(allume)
