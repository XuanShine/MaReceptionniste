import asyncio
import logging
from datetime import UTC, datetime, timedelta

from nicegui import run
from sqlmodel import select

from ma_receptionniste.cache_redis import ecrire_json, lire_json, verrou_distribue
from ma_receptionniste.db import get_session_globale
from ma_receptionniste.disponibilites_wubook import _wubook_sync_auto_global, est_instance_production
from ma_receptionniste.models import Hotel
from ma_receptionniste.reservations_internet import (
    PLAFOND_APPELS_AUTO,
    QuotaWubookAtteint,
    telecharger_reservations_wubook,
)
from ma_receptionniste.tenant import contexte_hotel, exiger_hotel_id
from ma_receptionniste.wubook import ImportWubookImpossible

_LOGGER = logging.getLogger(__name__)

INTERVALLE_VERIFICATION = timedelta(hours=1)
# WuBook limite fetch_bookings à 288 appels par 12 h ; au-delà d'un premier échec, la reprise passe à 1 h.
DELAI_REPRISE_ECHEC = timedelta(minutes=15)
PAS_BOUCLE_SECONDES = 30.0

_tache_verification: asyncio.Task[None] | None = None


def _cle_etat(hotel_id: int) -> str:
    return f"wubook:verification-internet:{hotel_id}"


def _utc(moment: datetime) -> datetime:
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)


def _programmer(hotel_id: int, moment: datetime, *, echecs: int = 0) -> None:
    ecrire_json(_cle_etat(hotel_id), {"prochaine_le": _utc(moment).isoformat(), "echecs": max(int(echecs), 0)})


def _echecs_consecutifs(hotel_id: int) -> int:
    etat = lire_json(_cle_etat(hotel_id))
    if not isinstance(etat, dict):
        return 0
    valeur = etat.get("echecs")
    if isinstance(valeur, bool) or not isinstance(valeur, int) or valeur < 0:
        return 0
    return valeur


def verification_due(hotel_id: int, *, maintenant: datetime | None = None) -> bool:
    etat = lire_json(_cle_etat(hotel_id))
    if not isinstance(etat, dict):
        return True
    brut = etat.get("prochaine_le")
    if not isinstance(brut, str):
        return True
    try:
        prochaine = _utc(datetime.fromisoformat(brut))
    except ValueError:
        return True
    ref = datetime.now(UTC) if maintenant is None else _utc(maintenant)
    return ref >= prochaine


def verifier_reservations_internet(*, maintenant: datetime | None = None) -> bool:
    hid = exiger_hotel_id()
    ref = datetime.now(UTC) if maintenant is None else _utc(maintenant)
    with verrou_distribue(f"wubook:verification-internet:{hid}", ttl_secondes=300, attente_max=0):
        if not verification_due(hid, maintenant=ref):
            return False
        echecs_precedents = _echecs_consecutifs(hid)
        delai_echec = DELAI_REPRISE_ECHEC if echecs_precedents == 0 else INTERVALLE_VERIFICATION
        # Écrit l'échéance de reprise avant l'appel pour éviter une boucle en cas d'échec ou d'arrêt brutal.
        _programmer(hid, ref + delai_echec, echecs=echecs_precedents + 1)
        try:
            telecharger_reservations_wubook(plafond_appels=PLAFOND_APPELS_AUTO, maintenant=ref)
        except QuotaWubookAtteint as erreur:
            _programmer(hid, max(erreur.reprise_le, ref + DELAI_REPRISE_ECHEC), echecs=echecs_precedents)
            raise
        _programmer(hid, ref + INTERVALLE_VERIFICATION, echecs=0)
        return True


def _hotels_a_verifier() -> list[int]:
    if not est_instance_production() or not _wubook_sync_auto_global():
        return []
    with get_session_globale() as session:
        return list(
            session.exec(
                select(Hotel.id).where(
                    Hotel.actif.is_(True),
                    Hotel.wubook_lcode.is_not(None),
                    Hotel.wubook_token_chiffre.is_not(None),
                )
            ).all()
        )


def _verifier_tous_hotels() -> None:
    for hid in _hotels_a_verifier():
        with contexte_hotel(hid):
            try:
                verifier_reservations_internet()
            except TimeoutError:
                continue
            except ImportWubookImpossible as erreur:
                _LOGGER.warning("Vérification des réservations Internet échouée (hotel=%s) : %s", hid, erreur)
            except Exception:
                _LOGGER.exception("Erreur inattendue dans la vérification des réservations Internet (hotel=%s)", hid)


async def _boucle_verification() -> None:
    while True:
        await asyncio.sleep(PAS_BOUCLE_SECONDES)
        try:
            await run.io_bound(_verifier_tous_hotels)
        except asyncio.CancelledError:
            raise
        except Exception:
            _LOGGER.exception("Erreur inattendue dans la boucle de vérification des réservations Internet")


def demarrer_verification_reservations_internet() -> None:
    global _tache_verification
    if _tache_verification is not None and not _tache_verification.done():
        return
    _tache_verification = asyncio.create_task(
        _boucle_verification(), name="wubook-verification-reservations-internet"
    )


def arreter_verification_reservations_internet() -> None:
    global _tache_verification
    if _tache_verification is not None and not _tache_verification.done():
        _tache_verification.cancel()
    _tache_verification = None
