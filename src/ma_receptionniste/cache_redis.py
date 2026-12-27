from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import secrets
import threading
import time as time_module
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager, suppress
from typing import Any
from uuid import uuid4

import redis as redis_sync
import redis.asyncio as redis_async

_LOGGER = logging.getLogger(__name__)
_INSTANCE_ID = uuid4().hex


class TentativesBloquees(ValueError):
    def __init__(
        self,
        message: str = "Trop de tentatives. Patientez jusqu’à cinq minutes avant de réessayer.",
    ) -> None:
        super().__init__(message)

_LUA_LIBERER_VERROU = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('del', KEYS[1])
end
return 0
"""

_LUA_EST_BLOQUE = """
local limite = tonumber(ARGV[1])
local maintenant = tonumber(ARGV[2])
for i = 1, #KEYS do
    local k = KEYS[i]
    local echecs = tonumber(redis.call('HGET', k, 'echecs') or '0')
    local expire_le = tonumber(redis.call('HGET', k, 'expire_le') or '0')
    if expire_le > maintenant and echecs >= limite then
        return 1
    end
end
return 0
"""

_LUA_ENREGISTRER_ECHEC = """
local duree = tonumber(ARGV[1])
local maintenant = tonumber(ARGV[2])
local ttl_mur = tonumber(ARGV[3])
for i = 1, #KEYS do
    local k = KEYS[i]
    local echecs = tonumber(redis.call('HGET', k, 'echecs') or '0')
    local expire_le = tonumber(redis.call('HGET', k, 'expire_le') or '0')
    if expire_le <= maintenant then
        echecs = 0
    end
    redis.call('HSET', k, 'echecs', echecs + 1, 'expire_le', maintenant + duree)
    redis.call('EXPIRE', k, ttl_mur)
end
return 1
"""

_LUA_CONSOMMER_QUOTA = """
local compteur = redis.call('INCR', KEYS[1])
if compteur == 1 then
    redis.call('EXPIRE', KEYS[1], tonumber(ARGV[1]))
end
return compteur
"""

_CACHE_LOCK = threading.Lock()
_CLIENT_TEXTE: tuple[str, redis_sync.Redis] | None = None
_CLIENT_BINAIRE: tuple[str, redis_sync.Redis] | None = None

_MEMOIRE_VERROU = threading.Lock()
_MEMOIRE_VERROUS: dict[str, threading.Lock] = {}
_MEMOIRE_TENTATIVES: dict[str, tuple[int, float]] = {}
_MEMOIRE_QUOTAS: dict[str, tuple[int, int]] = {}
_MEMOIRE_APERCUS: dict[str, tuple[int, int, bytes, float]] = {}
_MEMOIRE_JSON: dict[str, tuple[str, float | None]] = {}
_MEMOIRE_VERSIONS_PLANNING: dict[int, int] = {}
_MEMOIRE_VERSIONS_ECHANGES: dict[int, int] = {}
_MEMOIRE_SNAPSHOTS_PLANNING: dict[str, tuple[str, float]] = {}
_MAX_SNAPSHOTS_PLANNING = 128
_DERNIER_TTL_NICEGUI: dict[str, float] = {}
_INTERVALLE_TTL_NICEGUI_SEC = 60.0

_ABONNES_DESACTIVATION: list[Callable[[int | None, int], None]] = []
_ABONNES_PAIEMENTS: list[Callable[[int, dict[str, Any]], None]] = []
_ABONNES_WHATSAPP: list[Callable[[int, int | None, str], None]] = []
_ABONNES_RESERVATIONS_INTERNET: list[Callable[[int], None]] = []
_TACHE_PUBSUB: asyncio.Task[None] | None = None


def _url_redis() -> str | None:
    brut = (os.environ.get("REDIS_URL") or "").strip()
    return brut or None


def _prefixe() -> str:
    return (os.environ.get("REDIS_KEY_PREFIX") or "mr:").strip() or "mr:"


def _cle(nom: str) -> str:
    return f"{_prefixe()}{nom}"


def _client_texte() -> redis_sync.Redis | None:
    global _CLIENT_TEXTE
    url = _url_redis()
    if not url:
        return None
    with _CACHE_LOCK:
        if _CLIENT_TEXTE is None or _CLIENT_TEXTE[0] != url:
            _CLIENT_TEXTE = (
                url,
                redis_sync.from_url(
                    url,
                    decode_responses=True,
                    socket_connect_timeout=3,
                    socket_timeout=5,
                    health_check_interval=10,
                ),
            )
        return _CLIENT_TEXTE[1]


def _client_binaire() -> redis_sync.Redis | None:
    global _CLIENT_BINAIRE
    url = _url_redis()
    if not url:
        return None
    with _CACHE_LOCK:
        if _CLIENT_BINAIRE is None or _CLIENT_BINAIRE[0] != url:
            _CLIENT_BINAIRE = (
                url,
                redis_sync.from_url(
                    url,
                    decode_responses=False,
                    socket_connect_timeout=3,
                    socket_timeout=5,
                    health_check_interval=10,
                ),
            )
        return _CLIENT_BINAIRE[1]


def sante_redis() -> bool:
    client = _client_texte()
    if client is None:
        return False
    try:
        return bool(client.ping())
    except Exception:
        return False


def reinitialiser_cache_tests() -> None:
    with _MEMOIRE_VERROU:
        _MEMOIRE_TENTATIVES.clear()
        _MEMOIRE_QUOTAS.clear()
        _MEMOIRE_APERCUS.clear()
        _MEMOIRE_JSON.clear()
        _MEMOIRE_VERSIONS_PLANNING.clear()
        _MEMOIRE_VERSIONS_ECHANGES.clear()
        _MEMOIRE_SNAPSHOTS_PLANNING.clear()
        _DERNIER_TTL_NICEGUI.clear()
    client = _client_texte()
    if client is not None:
        prefixe = _prefixe()
        curseur = 0
        while True:
            curseur, cles = client.scan(cursor=curseur, match=f"{prefixe}*", count=200)
            if cles:
                client.delete(*cles)
            if curseur == 0:
                break


@contextmanager
def verrou_distribue(cle: str, *, ttl_secondes: int = 60, attente_max: float = 30.0) -> Iterator[None]:
    client = _client_texte()
    if client is None:
        with _MEMOIRE_VERROU:
            verrou = _MEMOIRE_VERROUS.setdefault(cle, threading.Lock())
        if not verrou.acquire(timeout=attente_max):
            raise TimeoutError(f"Impossible d'obtenir le verrou local {cle}")
        try:
            yield
        finally:
            verrou.release()
        return

    nom = _cle(f"verrou:{cle}")
    jeton = uuid4().hex
    echeance = time_module.monotonic() + attente_max
    while not client.set(nom, jeton, nx=True, ex=ttl_secondes):
        if time_module.monotonic() >= echeance:
            raise TimeoutError(f"Impossible d'obtenir le verrou Redis {cle}")
        time_module.sleep(0.015)
    try:
        yield
    finally:
        with suppress(Exception):
            client.eval(_LUA_LIBERER_VERROU, 1, nom, jeton)


def est_bloque_tentatives(cles: Sequence[str], *, limite: int, maintenant: float | None = None) -> bool:
    if not cles:
        return False
    horodatage = time_module.time() if maintenant is None else float(maintenant)
    client = _client_texte()
    if client is not None:
        noms = [_cle(f"tentatives:{cle}") for cle in cles]
        return bool(client.eval(_LUA_EST_BLOQUE, len(noms), *noms, str(limite), repr(horodatage)))
    with _MEMOIRE_VERROU:
        for cle in cles:
            etat = _MEMOIRE_TENTATIVES.get(cle)
            if etat is None:
                continue
            echecs, expire_le = etat
            if expire_le > horodatage and echecs >= limite:
                return True
        return False


def enregistrer_echec_tentatives(
    cles: Sequence[str], *, duree_blocage: float, maintenant: float | None = None
) -> None:
    if not cles:
        return
    horodatage = time_module.time() if maintenant is None else float(maintenant)
    client = _client_texte()
    if client is not None:
        noms = [_cle(f"tentatives:{cle}") for cle in cles]
        ttl_mur = max(math.ceil(duree_blocage) + 60, 60)
        client.eval(
            _LUA_ENREGISTRER_ECHEC,
            len(noms),
            *noms,
            repr(float(duree_blocage)),
            repr(horodatage),
            str(ttl_mur),
        )
        return
    with _MEMOIRE_VERROU:
        for cle in cles:
            echecs, expire_le = _MEMOIRE_TENTATIVES.get(cle, (0, 0.0))
            if expire_le <= horodatage:
                echecs = 0
            _MEMOIRE_TENTATIVES[cle] = (echecs + 1, horodatage + duree_blocage)


def reinitialiser_tentatives(cles: Sequence[str]) -> None:
    if not cles:
        return
    client = _client_texte()
    if client is not None:
        noms = [_cle(f"tentatives:{cle}") for cle in cles]
        client.delete(*noms)
        return
    with _MEMOIRE_VERROU:
        for cle in cles:
            _MEMOIRE_TENTATIVES.pop(cle, None)


def consommer_quota_fenetre(
    cle: str,
    *,
    limite: int,
    fenetre_secondes: int = 60,
    maintenant: float | None = None,
) -> tuple[bool, int, int]:
    """Incrémente le compteur sur la fenêtre fixe courante et retourne (autorise, restant, reset_epoch)."""
    if fenetre_secondes <= 0 or limite <= 0:
        raise ValueError("limite et fenetre_secondes doivent être strictement positifs.")
    horodatage = time_module.time() if maintenant is None else float(maintenant)
    fenetre_id = int(horodatage // fenetre_secondes)
    reset_epoch = (fenetre_id + 1) * fenetre_secondes
    client = _client_texte()
    if client is not None:
        nom = _cle(f"quota:{cle}:{fenetre_id}")
        compteur = int(client.eval(_LUA_CONSOMMER_QUOTA, 1, nom, str(fenetre_secondes + 5)))
    else:
        with _MEMOIRE_VERROU:
            precedent = _MEMOIRE_QUOTAS.get(cle)
            if precedent is None or precedent[0] != fenetre_id:
                compteur = 1
            else:
                compteur = precedent[1] + 1
            _MEMOIRE_QUOTAS[cle] = (fenetre_id, compteur)
    return compteur <= limite, max(limite - compteur, 0), reset_epoch


def stocker_apercu_pdf(pdf: bytes, *, user_id: int, hotel_id: int, ttl_secondes: int = 300) -> str:
    token = secrets.token_urlsafe(24)
    client = _client_binaire()
    if client is not None:
        charge = f"{hotel_id}:{user_id}\n".encode("ascii") + pdf
        client.set(_cle(f"apercu:pdf:{token}"), charge, ex=ttl_secondes)
        return token
    with _MEMOIRE_VERROU:
        maintenant = time_module.monotonic()
        expirees = [cle for cle, (_, _, _, fin) in _MEMOIRE_APERCUS.items() if fin <= maintenant]
        for cle in expirees:
            _MEMOIRE_APERCUS.pop(cle, None)
        _MEMOIRE_APERCUS[token] = (hotel_id, user_id, pdf, maintenant + ttl_secondes)
    return token


def lire_apercu_pdf(token: str, *, user_id: int, hotel_id: int) -> bytes | None:
    if not token or len(token) > 128:
        return None
    client = _client_binaire()
    if client is not None:
        brut = client.get(_cle(f"apercu:pdf:{token}"))
        if not brut or b"\n" not in brut:
            return None
        entete, pdf = brut.split(b"\n", 1)
        if entete != f"{hotel_id}:{user_id}".encode("ascii"):
            return None
        return pdf
    with _MEMOIRE_VERROU:
        entree = _MEMOIRE_APERCUS.get(token)
        if entree is None:
            return None
        h_id, u_id, pdf, fin = entree
        if fin <= time_module.monotonic():
            _MEMOIRE_APERCUS.pop(token, None)
            return None
        if h_id != hotel_id or u_id != user_id:
            return None
        return pdf


def lire_json(cle: str) -> Any | None:
    client = _client_texte()
    if client is not None:
        brut = client.get(_cle(cle))
        return None if brut is None else json.loads(brut)
    with _MEMOIRE_VERROU:
        entree = _MEMOIRE_JSON.get(cle)
        if entree is None:
            return None
        brut, fin = entree
        if fin is not None and fin <= time_module.monotonic():
            _MEMOIRE_JSON.pop(cle, None)
            return None
        return json.loads(brut)


def ecrire_json(cle: str, valeur: Any, *, ttl_secondes: int | None = None) -> None:
    brut = json.dumps(valeur, ensure_ascii=False)
    client = _client_texte()
    if client is not None:
        if ttl_secondes is not None:
            client.set(_cle(cle), brut, ex=ttl_secondes)
        else:
            client.set(_cle(cle), brut)
        return
    with _MEMOIRE_VERROU:
        fin = None if ttl_secondes is None else time_module.monotonic() + ttl_secondes
        _MEMOIRE_JSON[cle] = (brut, fin)


def supprimer_cle(cle: str) -> None:
    client = _client_texte()
    if client is not None:
        client.delete(_cle(cle))
        return
    with _MEMOIRE_VERROU:
        _MEMOIRE_JSON.pop(cle, None)


def version_planning(hotel_id: int) -> int | None:
    """Retourne la version courante du cache planning d'un hôtel, ou None si Redis est indisponible."""
    client = _client_texte()
    if client is not None:
        try:
            brut = client.get(_cle(f"planning:v:{hotel_id}"))
            return 0 if brut is None else int(brut)
        except Exception:
            _LOGGER.warning("Lecture version_planning Redis échouée (hotel_id=%s)", hotel_id, exc_info=True)
            return None
    with _MEMOIRE_VERROU:
        return _MEMOIRE_VERSIONS_PLANNING.get(hotel_id, 0)


def incrementer_version_planning(hotel_id: int) -> None:
    """Incrémente la version du cache planning d'un hôtel après modification en base."""
    client = _client_texte()
    if client is not None:
        try:
            client.incr(_cle(f"planning:v:{hotel_id}"))
        except Exception:
            _LOGGER.warning("Incrémentation version_planning Redis échouée (hotel_id=%s)", hotel_id, exc_info=True)
        return
    prefixe_hotel = f"planning:{hotel_id}:"
    with _MEMOIRE_VERROU:
        _MEMOIRE_VERSIONS_PLANNING[hotel_id] = _MEMOIRE_VERSIONS_PLANNING.get(hotel_id, 0) + 1
        obsoletes = [cle for cle in _MEMOIRE_SNAPSHOTS_PLANNING if cle.startswith(prefixe_hotel)]
        for cle in obsoletes:
            _MEMOIRE_SNAPSHOTS_PLANNING.pop(cle, None)


def version_echanges_email(hotel_id: int) -> int:
    """Retourne la version courante du cache des échanges e-mail d'un hôtel."""
    client = _client_texte()
    if client is not None:
        try:
            brut = client.get(_cle(f"email:echanges:v:{hotel_id}"))
            return 0 if brut is None else int(brut)
        except Exception:
            _LOGGER.warning("Lecture version_echanges_email Redis échouée (hotel_id=%s)", hotel_id, exc_info=True)
            return 0
    with _MEMOIRE_VERROU:
        return _MEMOIRE_VERSIONS_ECHANGES.get(hotel_id, 0)


def incrementer_version_echanges_email(hotel_id: int) -> None:
    """Incrémente la version du cache des échanges e-mail d'un hôtel."""
    client = _client_texte()
    if client is not None:
        try:
            client.incr(_cle(f"email:echanges:v:{hotel_id}"))
        except Exception:
            _LOGGER.warning(
                "Incrémentation version_echanges_email Redis échouée (hotel_id=%s)", hotel_id, exc_info=True
            )
        return
    with _MEMOIRE_VERROU:
        _MEMOIRE_VERSIONS_ECHANGES[hotel_id] = _MEMOIRE_VERSIONS_ECHANGES.get(hotel_id, 0) + 1


def lire_snapshot_planning(hotel_id: int, cle_cache: str) -> Any | None:
    """Lit un snapshot JSON du planning pour un hôtel, ou None s'il est absent/expiré."""
    client = _client_texte()
    if client is not None:
        try:
            brut = client.get(_cle(f"planning:snap:{hotel_id}:{cle_cache}"))
            return None if brut is None else json.loads(brut)
        except Exception:
            _LOGGER.warning("Lecture snapshot planning Redis échouée (hotel_id=%s)", hotel_id, exc_info=True)
            return None
    mem_cle = f"planning:{hotel_id}:{cle_cache}"
    with _MEMOIRE_VERROU:
        entree = _MEMOIRE_SNAPSHOTS_PLANNING.get(mem_cle)
        if entree is None:
            return None
        brut, fin = entree
        if fin <= time_module.monotonic():
            _MEMOIRE_SNAPSHOTS_PLANNING.pop(mem_cle, None)
            return None
        return json.loads(brut)


def ecrire_snapshot_planning(hotel_id: int, cle_cache: str, valeur: Any, *, ttl_secondes: int = 300) -> None:
    """Stocke un snapshot JSON du planning pour un hôtel avec expiration bornée."""
    brut = json.dumps(valeur, ensure_ascii=False, separators=(",", ":"))
    client = _client_texte()
    if client is not None:
        try:
            client.set(_cle(f"planning:snap:{hotel_id}:{cle_cache}"), brut, ex=ttl_secondes)
        except Exception:
            _LOGGER.warning("Écriture snapshot planning Redis échouée (hotel_id=%s)", hotel_id, exc_info=True)
        return
    mem_cle = f"planning:{hotel_id}:{cle_cache}"
    maintenant = time_module.monotonic()
    with _MEMOIRE_VERROU:
        expirees = [cle for cle, (_, fin) in _MEMOIRE_SNAPSHOTS_PLANNING.items() if fin <= maintenant]
        for cle in expirees:
            _MEMOIRE_SNAPSHOTS_PLANNING.pop(cle, None)
        if mem_cle not in _MEMOIRE_SNAPSHOTS_PLANNING and len(_MEMOIRE_SNAPSHOTS_PLANNING) >= _MAX_SNAPSHOTS_PLANNING:
            ancienne = next(iter(_MEMOIRE_SNAPSHOTS_PLANNING))
            _MEMOIRE_SNAPSHOTS_PLANNING.pop(ancienne, None)
        _MEMOIRE_SNAPSHOTS_PLANNING.pop(mem_cle, None)
        _MEMOIRE_SNAPSHOTS_PLANNING[mem_cle] = (brut, maintenant + ttl_secondes)


_NICEGUI_CLIENT: tuple[str, redis_sync.Redis] | None = None


def doit_rafraichir_ttl_session_nicegui(session_id: str) -> bool:
    url = (os.environ.get("NICEGUI_REDIS_URL") or "").strip()
    if not url or not session_id:
        return False
    maintenant = time_module.monotonic()
    with _MEMOIRE_VERROU:
        dernier = _DERNIER_TTL_NICEGUI.get(session_id)
        return dernier is None or (maintenant - dernier) >= _INTERVALLE_TTL_NICEGUI_SEC


def rafraichir_ttl_session_nicegui(session_id: str, ttl_secondes: int = 86400) -> None:
    global _NICEGUI_CLIENT
    url = (os.environ.get("NICEGUI_REDIS_URL") or "").strip()
    if not url or not session_id:
        return
    prefixe = os.environ.get("NICEGUI_REDIS_KEY_PREFIX", "nicegui:")
    with suppress(Exception):
        if url == _url_redis():
            client = _client_texte()
        else:
            with _CACHE_LOCK:
                if _NICEGUI_CLIENT is None or _NICEGUI_CLIENT[0] != url:
                    _NICEGUI_CLIENT = (
                        url,
                        redis_sync.from_url(url, socket_connect_timeout=2, socket_timeout=2, health_check_interval=10),
                    )
                client = _NICEGUI_CLIENT[1]
        if client is not None:
            client.expire(f"{prefixe}user-{session_id}", ttl_secondes)
            maintenant = time_module.monotonic()
            with _MEMOIRE_VERROU:
                if len(_DERNIER_TTL_NICEGUI) > 4096:
                    seuil = maintenant - _INTERVALLE_TTL_NICEGUI_SEC
                    obsoletes = [cle for cle, ts in _DERNIER_TTL_NICEGUI.items() if ts <= seuil]
                    for cle in obsoletes:
                        _DERNIER_TTL_NICEGUI.pop(cle, None)
                    if len(_DERNIER_TTL_NICEGUI) > 4096:
                        _DERNIER_TTL_NICEGUI.clear()
                _DERNIER_TTL_NICEGUI[session_id] = maintenant


def enregistrer_ecoute_desactivation(callback: Callable[[int | None, int], None]) -> None:
    if callback not in _ABONNES_DESACTIVATION:
        _ABONNES_DESACTIVATION.append(callback)


def publier_desactivation_compte(hotel_id: int | None, user_id: int) -> None:
    for callback in list(_ABONNES_DESACTIVATION):
        with suppress(Exception):
            callback(hotel_id, user_id)
    client = _client_texte()
    if client is not None:
        with suppress(Exception):
            payload = json.dumps({"instance": _INSTANCE_ID, "hotel_id": hotel_id, "user_id": user_id})
            client.publish(_cle("comptes:desactive"), payload)


def enregistrer_ecoute_evenement_paiement(callback: Callable[[int, dict[str, Any]], None]) -> None:
    if callback not in _ABONNES_PAIEMENTS:
        _ABONNES_PAIEMENTS.append(callback)


def publier_evenement_paiement(hotel_id: int, evenement: dict[str, Any]) -> None:
    for callback in list(_ABONNES_PAIEMENTS):
        with suppress(Exception):
            callback(hotel_id, evenement)
    client = _client_texte()
    if client is not None:
        with suppress(Exception):
            payload = json.dumps(
                {"instance": _INSTANCE_ID, "hotel_id": int(hotel_id), "evenement": evenement},
                ensure_ascii=False,
            )
            client.publish(_cle("paiements:evenement"), payload)


def enregistrer_ecoute_whatsapp(callback: Callable[[int, int | None, str], None]) -> None:
    if callback not in _ABONNES_WHATSAPP:
        _ABONNES_WHATSAPP.append(callback)


def desinscrire_ecoute_whatsapp(callback: Callable[[int, int | None, str], None]) -> None:
    with suppress(ValueError):
        _ABONNES_WHATSAPP.remove(callback)


def publier_evenement_whatsapp(hotel_id: int, conversation_id: int | None, type_evt: str) -> None:
    for callback in list(_ABONNES_WHATSAPP):
        with suppress(Exception):
            callback(hotel_id, conversation_id, type_evt)
    client = _client_texte()
    if client is not None:
        with suppress(Exception):
            payload = json.dumps(
                {
                    "instance": _INSTANCE_ID,
                    "hotel_id": int(hotel_id),
                    "conversation_id": int(conversation_id) if conversation_id is not None else None,
                    "type_evt": str(type_evt),
                }
            )
            client.publish(_cle("whatsapp:evenement"), payload)


def enregistrer_ecoute_reservations_internet(callback: Callable[[int], None]) -> None:
    if callback not in _ABONNES_RESERVATIONS_INTERNET:
        _ABONNES_RESERVATIONS_INTERNET.append(callback)


def desinscrire_ecoute_reservations_internet(callback: Callable[[int], None]) -> None:
    with suppress(ValueError):
        _ABONNES_RESERVATIONS_INTERNET.remove(callback)


def publier_reservations_internet(hotel_id: int) -> None:
    hid = int(hotel_id)
    for callback in list(_ABONNES_RESERVATIONS_INTERNET):
        with suppress(Exception):
            callback(hid)
    client = _client_texte()
    if client is not None:
        with suppress(Exception):
            payload = json.dumps({"instance": _INSTANCE_ID, "hotel_id": hid})
            client.publish(_cle("reservations-internet:evenement"), payload)


def _traiter_message_pubsub(
    canal: str,
    brut: str,
    *,
    canal_comptes: str,
    canal_paiements: str,
    canal_whatsapp: str,
    canal_reservations_internet: str | None = None,
) -> bool:
    donnees = json.loads(brut)
    if not isinstance(donnees, dict) or donnees.get("instance") == _INSTANCE_ID:
        return False
    if canal == canal_comptes:
        hotel_id = donnees.get("hotel_id")
        user_id = int(donnees["user_id"])
        for callback in list(_ABONNES_DESACTIVATION):
            with suppress(Exception):
                callback(hotel_id, user_id)
        return True
    if canal == canal_paiements:
        hotel_id_p = int(donnees["hotel_id"])
        evenement = donnees.get("evenement")
        if not isinstance(evenement, dict):
            return False
        for callback in list(_ABONNES_PAIEMENTS):
            with suppress(Exception):
                callback(hotel_id_p, dict(evenement))
        return True
    if canal == canal_whatsapp:
        hotel_id = int(donnees["hotel_id"])
        conv_brut = donnees.get("conversation_id")
        conversation_id = int(conv_brut) if conv_brut is not None else None
        type_evt = str(donnees.get("type_evt") or "maj")
        for callback in list(_ABONNES_WHATSAPP):
            with suppress(Exception):
                callback(hotel_id, conversation_id, type_evt)
        return True
    if canal_reservations_internet is not None and canal == canal_reservations_internet:
        hotel_id = int(donnees["hotel_id"])
        for callback in list(_ABONNES_RESERVATIONS_INTERNET):
            with suppress(Exception):
                callback(hotel_id)
        return True
    return False


async def _boucle_pubsub() -> None:
    url = _url_redis()
    if not url:
        return
    canal_comptes = _cle("comptes:desactive")
    canal_paiements = _cle("paiements:evenement")
    canal_whatsapp = _cle("whatsapp:evenement")
    canal_reservations_internet = _cle("reservations-internet:evenement")
    while True:
        client = None
        pubsub = None
        try:
            client = redis_async.from_url(
                url,
                decode_responses=True,
                health_check_interval=10,
                socket_connect_timeout=5,
            )
            pubsub = client.pubsub()
            await pubsub.subscribe(canal_comptes, canal_paiements, canal_whatsapp, canal_reservations_internet)
            async for message in pubsub.listen():
                if message.get("type") != "message":
                    continue
                _traiter_message_pubsub(
                    str(message.get("channel") or ""),
                    str(message["data"]),
                    canal_comptes=canal_comptes,
                    canal_paiements=canal_paiements,
                    canal_whatsapp=canal_whatsapp,
                    canal_reservations_internet=canal_reservations_internet,
                )
        except asyncio.CancelledError:
            raise
        except Exception:
            _LOGGER.warning("Écoute Redis Pub/Sub interrompue, reconnexion...", exc_info=True)
            await asyncio.sleep(2.0)
        finally:
            if pubsub is not None:
                with suppress(Exception):
                    await pubsub.aclose()
            if client is not None:
                with suppress(Exception):
                    await client.aclose()


def demarrer_ecoute_redis() -> None:
    global _TACHE_PUBSUB
    if not _url_redis():
        return
    if _TACHE_PUBSUB is not None and not _TACHE_PUBSUB.done():
        return
    _TACHE_PUBSUB = asyncio.create_task(_boucle_pubsub(), name="redis-pubsub-comptes")


async def arreter_ecoute_redis() -> None:
    global _TACHE_PUBSUB
    tache = _TACHE_PUBSUB
    _TACHE_PUBSUB = None
    if tache is not None and not tache.done():
        tache.cancel()
        with suppress(asyncio.CancelledError):
            await tache
