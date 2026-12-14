import contextvars
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from nicegui import run, ui

hotel_courant: contextvars.ContextVar[int | None] = contextvars.ContextVar("hotel_courant", default=None)


@dataclass(frozen=True)
class ActeurApi:
    """Identité de la clé API exécutant une opération dans le contexte courant."""

    cle_api_id: int
    nom: str
    prefixe: str


acteur_api_var: contextvars.ContextVar[ActeurApi | None] = contextvars.ContextVar("acteur_api", default=None)


class HotelContexteManquant(RuntimeError):
    """Une opération métier ou une session base exige un hôtel actif dans le contexte."""


class ViolationIsolationHotel(RuntimeError):
    """Tentative d'écriture ou de modification d'un objet appartenant à un autre hôtel."""


@contextmanager
def contexte_hotel(hotel_id: int | None) -> Iterator[None]:
    jeton = hotel_courant.set(hotel_id)
    try:
        yield
    finally:
        hotel_courant.reset(jeton)


def hotel_id_courant() -> int | None:
    return hotel_courant.get()


def exiger_hotel_id() -> int:
    hotel_id = hotel_courant.get()
    if hotel_id is None:
        raise HotelContexteManquant("Aucun hôtel actif dans le contexte courant.")
    return hotel_id


@contextmanager
def contexte_acteur_api(acteur: ActeurApi | None) -> Iterator[None]:
    """Associe temporairement un acteur API au contexte d'exécution courant."""
    jeton = acteur_api_var.set(acteur)
    try:
        yield
    finally:
        acteur_api_var.reset(jeton)


def acteur_api_courant() -> ActeurApi | None:
    return acteur_api_var.get()


def _resoudre_hotel_depuis_client_ui() -> int | None:
    try:
        client = ui.context.client
    except RuntimeError:
        return None
    session_req = getattr(client.request.state, "session_reception", None)
    if session_req is None or session_req.hotel_id is None:
        return None
    from ma_receptionniste.auth import lire_session

    actuelle = lire_session()
    if (
        actuelle is not None
        and actuelle.generation == session_req.generation
        and actuelle.hotel_id == session_req.hotel_id
    ):
        return session_req.hotel_id
    return None


async def run_io[**P, R](callback: Callable[P, R], *args: P.args, **kwargs: P.kwargs) -> R | None:
    """Exécute un appel bloquant dans un thread tout en propageant le ContextVar hotel_courant."""
    hotel_ui = _resoudre_hotel_depuis_client_ui()
    if hotel_ui is not None and hotel_courant.get() != hotel_ui:
        with contexte_hotel(hotel_ui):
            ctx = contextvars.copy_context()
            return await run.io_bound(ctx.run, callback, *args, **kwargs)
    ctx = contextvars.copy_context()
    return await run.io_bound(ctx.run, callback, *args, **kwargs)
