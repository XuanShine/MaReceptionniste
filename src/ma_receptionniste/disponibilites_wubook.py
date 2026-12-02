import asyncio
import logging
import os
import threading
import time
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Literal
from xmlrpc.client import Error as XmlRpcError

from nicegui import run
from pydantic import ValidationError
from wubook.updating_availability import (
    DayPatch,
    RoomGrid,
    SparseDay,
    SparseUpdate,
    UpdatingAvailability,
)

from ma_receptionniste.disponibilites import disponibilites_par_type, matrice_disponibilites

_LOGGER = logging.getLogger(__name__)

# Limite Wired : 16 000 room-days par appel update_avail.
MAX_CELLULES_PAR_APPEL = 15_000
SEUIL_SPARSE_CELLULES = 60
SEUIL_SPARSE_DENSITE = 0.15

INTERVALLE_SYNC_AUTO_DEFAUT = 300  # 5 minutes
DEBOUNCE_SYNC_AUTO_DEFAUT = 30
DEBOUNCE_SYNC_AUTO_MAX_DEFAUT = 120
HORIZON_SYNC_AUTO_DEFAUT = 365
AGE_MIN_REFRESH_RESERVATIONS_DB = 60.0
MAX_ECART_FUSION_PLAGES = 14
INTERVALLE_VERIFICATION_SYNC_AUTO = 5.0
BACKOFF_INIT_SECONDES = 60
BACKOFF_MAX_SECONDES = 1800

_VALEURS_FAUSSES = {"0", "false", "non", "no", "off"}
_ENVIRONNEMENTS_PROD = {"prod", "production"}
ENVIRONNEMENT_DEFAUT = "test"


class UploadWubookImpossible(ValueError):
    """L'envoi ou la préparation des disponibilités WuBook a échoué."""


@dataclass(frozen=True)
class EcartDisponibilite:
    jour: date
    wubook_id: int
    libelle: str
    distant: int
    local: int


@dataclass(frozen=True)
class ResumeTypeUpload:
    wubook_id: int
    libelle: str
    modifiees: int
    hausses: int
    baisses: int
    exemples: tuple[EcartDisponibilite, ...]


@dataclass(frozen=True)
class ApercuUploadDisponibilites:
    debut: date
    fin: date
    jours_passes_ignores: int
    nb_types_compares: int
    ecarts: tuple[EcartDisponibilite, ...]
    resumes_types: tuple[ResumeTypeUpload, ...]
    types_sans_wubook_id: tuple[str, ...]
    types_absents_wubook: tuple[str, ...]
    reservations_internet_en_attente: int
    nb_nuits_ajustees_ota: int
    cache_internet_absent: bool

    @property
    def nb_ecarts(self) -> int:
        return len(self.ecarts)

    @property
    def nb_types_modifies(self) -> int:
        return len(self.resumes_types)

    @property
    def nb_hausses(self) -> int:
        return sum(resume.hausses for resume in self.resumes_types)

    @property
    def nb_baisses(self) -> int:
        return sum(resume.baisses for resume in self.resumes_types)


@dataclass(frozen=True)
class ResultatUploadDisponibilites:
    debut: date
    fin: date
    nb_types_modifies: int
    nb_nuits_modifiees: int
    nb_appels: int
    methode: Literal["aucune", "sparse", "grille"]
    envoye_le: datetime
    nb_nuits_ajustees_ota: int = 0


@dataclass(frozen=True)
class EtatSyncDisponibilites:
    environnement: str
    upload_autorise: bool
    dernier_envoi_le: datetime | None
    dernier_resultat: ResultatUploadDisponibilites | None
    derniere_erreur: str | None
    nb_jours_en_attente: int
    prochain_envoi_le: datetime | None
    auto_active: bool
    intervalle_auto_secondes: int


_VERROU_ENVOI = threading.Lock()
_VERROU_FILE = threading.Lock()

_dates_en_attente: set[date] = set()
_premiere_modif_monotone: float | None = None
_prochain_debounce_monotone: float | None = None
_prochain_debounce_utc: datetime | None = None
_prochain_periodique_monotone: float | None = None
_prochain_periodique_utc: datetime | None = None
_backoff_jusqu_a_monotone: float | None = None
_backoff_jusqu_a_utc: datetime | None = None
_echecs_consecutifs = 0
_dernier_envoi_le: datetime | None = None
_dernier_resultat: ResultatUploadDisponibilites | None = None
_derniere_erreur: str | None = None
_cache_distant: dict[int, dict[date, int]] = {}
_cache_distant_absents: set[int] = set()
_cache_distant_maj_monotone: float | None = None
_tache_sync_auto: asyncio.Task[None] | None = None


def environnement_instance() -> str:
    """Nom normalisé de l'environnement (``APP_ENV``, ``test`` par défaut)."""
    brut = (os.environ.get("APP_ENV") or "").strip().lower()
    return brut or ENVIRONNEMENT_DEFAUT


def est_instance_production() -> bool:
    return environnement_instance() in _ENVIRONNEMENTS_PROD


def upload_disponibilites_autorise() -> bool:
    """Seule une instance marquée en production (``APP_ENV=prod``) peut écrire sur WuBook."""
    return est_instance_production()


def _identifiants_wubook() -> tuple[str, str] | None:
    token = (os.environ.get("WUBOOK_TOKEN") or "").strip()
    lcode = (os.environ.get("WUBOOK_LCODE") or "").strip()
    if not token or not lcode:
        return None
    return token, lcode


def sync_auto_active() -> bool:
    if not upload_disponibilites_autorise() or _identifiants_wubook() is None:
        return False
    brut = (os.environ.get("WUBOOK_SYNC_AUTO") or "1").strip().lower()
    return brut not in _VALEURS_FAUSSES


def _entier_env(nom: str, defaut: int, *, minimum: int, maximum: int | None = None) -> int:
    brut = (os.environ.get(nom) or "").strip()
    if not brut:
        return defaut
    try:
        valeur = int(brut)
    except ValueError:
        return defaut
    valeur = max(valeur, minimum)
    if maximum is not None:
        valeur = min(valeur, maximum)
    return valeur


def _intervalle_sync_auto() -> float:
    # Rétrocompatibilité si l'ancien nom WUBOOK_SYNC_DELAI_SECONDES est défini.
    if (os.environ.get("WUBOOK_SYNC_INTERVALLE_SECONDES") or "").strip():
        return float(_entier_env("WUBOOK_SYNC_INTERVALLE_SECONDES", INTERVALLE_SYNC_AUTO_DEFAUT, minimum=30))
    return float(_entier_env("WUBOOK_SYNC_DELAI_SECONDES", INTERVALLE_SYNC_AUTO_DEFAUT, minimum=30))


def _debounce_sync_auto() -> float:
    return float(_entier_env("WUBOOK_SYNC_DEBOUNCE_SECONDES", DEBOUNCE_SYNC_AUTO_DEFAUT, minimum=1))


def _debounce_max_sync_auto() -> float:
    delai = int(_debounce_sync_auto())
    defaut_max = max(DEBOUNCE_SYNC_AUTO_MAX_DEFAUT, delai)
    return float(_entier_env("WUBOOK_SYNC_DEBOUNCE_MAX_SECONDES", defaut_max, minimum=delai))


def _horizon_sync_auto() -> int:
    return _entier_env("WUBOOK_SYNC_HORIZON_JOURS", HORIZON_SYNC_AUTO_DEFAUT, minimum=1, maximum=730)


def _horizon_wubook(reference: date) -> date:
    try:
        return reference.replace(year=reference.year + 2)
    except ValueError:
        return reference.replace(year=reference.year + 2, day=28)


def _plancher_wubook(reference: date) -> date:
    # Une nuit passée est toujours incluse (arrivées tardives / audit de nuit).
    return reference - timedelta(days=1)


def _premiere_ligne(erreur: BaseException) -> str:
    for ligne in str(erreur).splitlines():
        propre = ligne.strip()
        if propre:
            return propre
    return type(erreur).__name__


def _resumer_erreur_wubook(erreur: BaseException, *, secret: str = "") -> str:
    texte = _premiere_ligne(erreur)
    if erreur.__cause__ is not None:
        cause = _premiere_ligne(erreur.__cause__)
        if cause and cause not in texte:
            texte = f"{texte} : {cause}"
    if secret:
        texte = texte.replace(secret, "***")
    return texte[:199] + "…" if len(texte) > 200 else texte


def _ouvrir_client() -> tuple[UpdatingAvailability, str]:
    identifiants = _identifiants_wubook()
    if identifiants is None:
        raise UploadWubookImpossible("Configurez WUBOOK_TOKEN et WUBOOK_LCODE avant l'envoi")
    token, lcode = identifiants
    client = UpdatingAvailability()
    client.token = token
    client.lcode = lcode
    return client, token


def _fermer_client(client: UpdatingAvailability) -> None:
    try:
        client.server("close")()
    except Exception:
        pass


def _lire_cache_distant(
    ids_reels: list[int], dates: list[date], *, age_max_secondes: float
) -> dict[int, dict[date, int]] | None:
    with _VERROU_FILE:
        if _cache_distant_maj_monotone is None:
            return None
        if time.monotonic() - _cache_distant_maj_monotone > age_max_secondes:
            return None
        extrait: dict[int, dict[date, int]] = {}
        for rid in ids_reels:
            if rid in _cache_distant_absents:
                continue
            jours_room = _cache_distant.get(rid)
            if jours_room is None or not all(jour in jours_room for jour in dates):
                return None
            extrait[rid] = {jour: jours_room[jour] for jour in dates}
        return extrait


def _memoriser_valeurs_distantes(
    valeurs: dict[int, dict[date, int]],
    *,
    ids_demandes: Iterable[int] = (),
    marquer_fraicheur: bool,
) -> None:
    global _cache_distant_maj_monotone
    with _VERROU_FILE:
        for rid, jours in valeurs.items():
            _cache_distant_absents.discard(rid)
            cible = _cache_distant.setdefault(rid, {})
            cible.update(jours)
        for rid in ids_demandes:
            if rid not in valeurs:
                _cache_distant_absents.add(rid)
        if marquer_fraicheur:
            _cache_distant_maj_monotone = time.monotonic()


def preparer_upload_disponibilites_wubook(
    date_debut: date,
    date_fin: date,
    *,
    aujourd_hui: date | None = None,
    rafraichir_reservations: bool = True,
    age_min_reservations_secondes: float = 0.0,
    utiliser_cache_distant_si_frais: bool = False,
) -> ApercuUploadDisponibilites:
    """Télécharge les réservations WuBook, déduit celles en attente et calcule le delta sur [date_debut, date_fin)."""
    if date_fin <= date_debut:
        raise UploadWubookImpossible("La date de fin doit être après la date de début")

    reference = aujourd_hui or date.today()
    plancher = _plancher_wubook(reference)
    if date_fin <= plancher:
        raise UploadWubookImpossible(
            "La période demandée est trop ancienne pour WuBook "
            f"(seules les nuits à partir du {plancher:%d/%m/%Y} sont acceptées)"
        )
    debut_effectif = max(date_debut, plancher)
    jours_passes_ignores = (debut_effectif - date_debut).days

    fin_incluse = date_fin - timedelta(days=1)
    horizon = _horizon_wubook(reference)
    if fin_incluse > horizon:
        raise UploadWubookImpossible(f"WuBook n'accepte pas de dates au-delà du {horizon:%d/%m/%Y}")

    # Vérifie les identifiants avant toute requête locale ou distante.
    client, token = _ouvrir_client()
    try:
        matrice = matrice_disponibilites(debut_effectif, date_fin)
        disponibilites = disponibilites_par_type(matrice)
        chambres_par_type = Counter(
            chambre["type_chambre_id"] for chambre in matrice["chambres"] if chambre["type_chambre_id"] is not None
        )

        types_lies: list[tuple[int, int, str, list[int]]] = []
        types_sans_wubook_id: list[str] = []
        for type_, ligne in zip(disponibilites["types"], disponibilites["valeurs"], strict=True):
            wubook_id = type_.get("wubook_id")
            if wubook_id is None:
                types_sans_wubook_id.append(type_["libelle"])
                continue
            if isinstance(wubook_id, bool) or not isinstance(wubook_id, int) or wubook_id <= 0:
                raise UploadWubookImpossible(f"Identifiant WuBook invalide pour le type « {type_['libelle']} »")
            types_lies.append((type_["id"], wubook_id, type_["libelle"], ligne))

        occurrences = Counter(wubook_id for _, wubook_id, _, _ in types_lies)
        if any(compte > 1 for compte in occurrences.values()):
            raise UploadWubookImpossible(
                "Plusieurs types de chambres partagent le même identifiant WuBook. "
                "Importez le catalogue WuBook avant l'envoi."
            )

        # Import local pour éviter un cycle reservations_internet -> saisie -> disponibilites_wubook.
        from ma_receptionniste.reservations_internet import (
            ajustements_disponibilites_reservations_internet,
            rafraichir_reservations_wubook_incremental,
        )
        from ma_receptionniste.wubook import ImportWubookImpossible

        if rafraichir_reservations and types_lies:
            try:
                rafraichir_reservations_wubook_incremental(
                    aujourd_hui=reference,
                    horizon_jours=_horizon_sync_auto(),
                    age_min_secondes=age_min_reservations_secondes,
                )
            except ImportWubookImpossible as erreur:
                raise UploadWubookImpossible(str(erreur)) from erreur

        ajustements_ota, en_attente, cache_absent = ajustements_disponibilites_reservations_internet(
            debut_effectif, date_fin, aujourd_hui=reference
        )
        if not types_lies:
            return ApercuUploadDisponibilites(
                debut=debut_effectif,
                fin=date_fin,
                jours_passes_ignores=jours_passes_ignores,
                nb_types_compares=0,
                ecarts=(),
                resumes_types=(),
                types_sans_wubook_id=tuple(sorted(types_sans_wubook_id)),
                types_absents_wubook=(),
                reservations_internet_en_attente=en_attente,
                nb_nuits_ajustees_ota=0,
                cache_internet_absent=cache_absent,
            )

        ids_reels = [wubook_id for _, wubook_id, _, _ in types_lies]
        dates = disponibilites["dates"]
        valeurs_distantes_int: dict[int, dict[date, int]] | None = None
        if utiliser_cache_distant_si_frais:
            valeurs_distantes_int = _lire_cache_distant(ids_reels, dates, age_max_secondes=_intervalle_sync_auto())
        if valeurs_distantes_int is None:
            try:
                # Ne demande que les types réels : les chambres virtuelles n'ont pas de champ `avail`
                # dans fetch_rooms_values (WuBook ignore aussi silencieusement un ancien wubook_id absent).
                brut_distant = client.fetch_rooms_values(debut_effectif, fin_incluse, rooms=ids_reels)
            except (OSError, XmlRpcError, ConnectionError, ValidationError, ValueError) as erreur:
                _LOGGER.exception("Échec de lecture des disponibilités WuBook")
                detail = _resumer_erreur_wubook(erreur, secret=token)
                raise UploadWubookImpossible(
                    f"Impossible de lire les disponibilités actuelles sur WuBook ({detail})."
                ) from erreur
            valeurs_distantes_int = {
                rid: {jour: cell.avail for jour, cell in jours_room.items()} for rid, jours_room in brut_distant.items()
            }
            _memoriser_valeurs_distantes(valeurs_distantes_int, ids_demandes=ids_reels, marquer_fraicheur=True)
    finally:
        _fermer_client(client)

    types_absents_wubook: list[str] = []
    nb_types_compares = 0
    nb_nuits_ajustees_ota = 0
    ecarts: list[EcartDisponibilite] = []
    ecarts_par_type: dict[tuple[int, str], list[EcartDisponibilite]] = {}

    for type_id, wubook_id, libelle, valeurs_locales in types_lies:
        jours_distants = valeurs_distantes_int.get(wubook_id)
        if jours_distants is None:
            types_absents_wubook.append(libelle)
            continue
        nb_types_compares += 1
        plafond_type = chambres_par_type.get(type_id, 0)
        for jour, local_brut in zip(dates, valeurs_locales, strict=True):
            delta_ota = ajustements_ota.get((wubook_id, jour), 0)
            local = min(max(local_brut + delta_ota, 0), plafond_type)
            if local != local_brut:
                nb_nuits_ajustees_ota += 1
            distant = jours_distants.get(jour, -1)
            if distant != local:
                ecart = EcartDisponibilite(
                    jour=jour,
                    wubook_id=wubook_id,
                    libelle=libelle,
                    distant=distant,
                    local=local,
                )
                ecarts.append(ecart)
                ecarts_par_type.setdefault((wubook_id, libelle), []).append(ecart)

    resumes_types = tuple(
        ResumeTypeUpload(
            wubook_id=wubook_id,
            libelle=libelle,
            modifiees=len(items),
            hausses=sum(1 for item in items if item.local > item.distant),
            baisses=sum(1 for item in items if item.local < item.distant),
            exemples=tuple(items[:5]),
        )
        for (wubook_id, libelle), items in sorted(ecarts_par_type.items(), key=lambda entree: entree[0][1])
    )
    return ApercuUploadDisponibilites(
        debut=debut_effectif,
        fin=date_fin,
        jours_passes_ignores=jours_passes_ignores,
        nb_types_compares=nb_types_compares,
        ecarts=tuple(ecarts),
        resumes_types=resumes_types,
        types_sans_wubook_id=tuple(sorted(types_sans_wubook_id)),
        types_absents_wubook=tuple(sorted(types_absents_wubook)),
        reservations_internet_en_attente=en_attente,
        nb_nuits_ajustees_ota=nb_nuits_ajustees_ota,
        cache_internet_absent=cache_absent,
    )


def _construire_grilles(ecarts: list[EcartDisponibilite]) -> list[RoomGrid]:
    types_ids = sorted({ecart.wubook_id for ecart in ecarts})
    min_jour = min(ecart.jour for ecart in ecarts)
    max_jour = max(ecart.jour for ecart in ecarts)
    par_cle = {(ecart.wubook_id, ecart.jour): ecart.local for ecart in ecarts}
    max_jours = max(1, MAX_CELLULES_PAR_APPEL // max(len(types_ids), 1))

    grilles: list[RoomGrid] = []
    curseur = min_jour
    while curseur <= max_jour:
        fin_tranche = min(curseur + timedelta(days=max_jours - 1), max_jour)
        nb_jours = (fin_tranche - curseur).days + 1
        rooms: dict[int, tuple[DayPatch, ...]] = {}
        for wubook_id in types_ids:
            patches = tuple(
                DayPatch(avail=par_cle[(wubook_id, curseur + timedelta(days=offset))])
                if (wubook_id, curseur + timedelta(days=offset)) in par_cle
                else DayPatch()
                for offset in range(nb_jours)
            )
            if any(patch.avail is not None for patch in patches):
                rooms[wubook_id] = patches
        if rooms:
            grilles.append(RoomGrid(start=curseur, rooms=rooms))
        curseur = fin_tranche + timedelta(days=1)
    return grilles


def _choisir_methode(ecarts: list[EcartDisponibilite]) -> Literal["sparse", "grille"]:
    if len(ecarts) > MAX_CELLULES_PAR_APPEL:
        return "grille"
    nb_types = len({ecart.wubook_id for ecart in ecarts})
    min_jour = min(ecart.jour for ecart in ecarts)
    max_jour = max(ecart.jour for ecart in ecarts)
    enveloppe = nb_types * ((max_jour - min_jour).days + 1)
    densite = len(ecarts) / max(enveloppe, 1)
    if len(ecarts) <= SEUIL_SPARSE_CELLULES or densite < SEUIL_SPARSE_DENSITE:
        return "sparse"
    return "grille"


def envoyer_disponibilites_wubook(apercu: ApercuUploadDisponibilites) -> ResultatUploadDisponibilites:
    """Envoie uniquement le delta calculé dans ``apercu`` vers WuBook."""
    if not upload_disponibilites_autorise():
        raise UploadWubookImpossible(
            f"L'envoi des disponibilités sur WuBook est désactivé hors production "
            f"(APP_ENV={environnement_instance()} ; définissez APP_ENV=prod pour l'activer)."
        )
    ecarts_a_envoyer = list(apercu.ecarts)
    if not ecarts_a_envoyer:
        maintenant = datetime.now(UTC)
        resultat = ResultatUploadDisponibilites(
            debut=apercu.debut,
            fin=apercu.fin,
            nb_types_modifies=0,
            nb_nuits_modifiees=0,
            nb_appels=0,
            methode="aucune",
            envoye_le=maintenant,
            nb_nuits_ajustees_ota=apercu.nb_nuits_ajustees_ota,
        )
        _enregistrer_succes_envoi(resultat, ecarts_envoyes=())
        return resultat

    with _VERROU_ENVOI:
        client, token = _ouvrir_client()
        try:
            methode = _choisir_methode(ecarts_a_envoyer)
            nb_appels = 0
            if methode == "sparse":
                par_room: dict[int, list[SparseDay]] = defaultdict(list)
                for ecart in sorted(ecarts_a_envoyer, key=lambda item: (item.wubook_id, item.jour)):
                    par_room[ecart.wubook_id].append(SparseDay(date=ecart.jour, avail=ecart.local))
                update = SparseUpdate(rooms={rid: tuple(jours) for rid, jours in par_room.items()})
                client.update_sparse_avail(update)
                nb_appels = 1
            else:
                for grille in _construire_grilles(ecarts_a_envoyer):
                    client.update_avail(grille)
                    nb_appels += 1
        except (OSError, XmlRpcError, ConnectionError, ValidationError, ValueError) as erreur:
            _LOGGER.exception("Échec d'envoi des disponibilités WuBook")
            detail = _resumer_erreur_wubook(erreur, secret=token)
            raise UploadWubookImpossible(f"Impossible d'envoyer les disponibilités sur WuBook ({detail}).") from erreur
        finally:
            _fermer_client(client)

    maintenant = datetime.now(UTC)
    resultat = ResultatUploadDisponibilites(
        debut=apercu.debut,
        fin=apercu.fin,
        nb_types_modifies=len({ecart.wubook_id for ecart in ecarts_a_envoyer}),
        nb_nuits_modifiees=len(ecarts_a_envoyer),
        nb_appels=nb_appels,
        methode=methode,
        envoye_le=maintenant,
        nb_nuits_ajustees_ota=apercu.nb_nuits_ajustees_ota,
    )
    _enregistrer_succes_envoi(resultat, ecarts_envoyes=ecarts_a_envoyer)
    return resultat


def _enregistrer_succes_envoi(
    resultat: ResultatUploadDisponibilites,
    *,
    ecarts_envoyes: Iterable[EcartDisponibilite],
) -> None:
    global _dernier_envoi_le, _dernier_resultat, _derniere_erreur
    global _echecs_consecutifs, _backoff_jusqu_a_monotone, _backoff_jusqu_a_utc
    global _premiere_modif_monotone, _prochain_debounce_monotone, _prochain_debounce_utc
    with _VERROU_FILE:
        _dernier_envoi_le = resultat.envoye_le
        _dernier_resultat = resultat
        _derniere_erreur = None
        _echecs_consecutifs = 0
        _backoff_jusqu_a_monotone = None
        _backoff_jusqu_a_utc = None
        for ecart in ecarts_envoyes:
            _cache_distant.setdefault(ecart.wubook_id, {})[ecart.jour] = ecart.local
        jour = resultat.debut
        while jour < resultat.fin:
            _dates_en_attente.discard(jour)
            jour += timedelta(days=1)
        if not _dates_en_attente:
            _premiere_modif_monotone = None
            _prochain_debounce_monotone = None
            _prochain_debounce_utc = None


def _prochain_envoi_prevu_locked() -> tuple[float | None, datetime | None]:
    candidats: list[tuple[float, datetime]] = []
    if _dates_en_attente and _prochain_debounce_monotone is not None and _prochain_debounce_utc is not None:
        candidats.append((_prochain_debounce_monotone, _prochain_debounce_utc))
    if _prochain_periodique_monotone is not None and _prochain_periodique_utc is not None:
        candidats.append((_prochain_periodique_monotone, _prochain_periodique_utc))
    if not candidats:
        return None, None
    cible_m, cible_utc = min(candidats, key=lambda item: item[0])
    if (
        _backoff_jusqu_a_monotone is not None
        and _backoff_jusqu_a_utc is not None
        and _backoff_jusqu_a_monotone > cible_m
    ):
        return _backoff_jusqu_a_monotone, _backoff_jusqu_a_utc
    return cible_m, cible_utc


def etat_sync_disponibilites() -> EtatSyncDisponibilites:
    with _VERROU_FILE:
        _, prochain_utc = _prochain_envoi_prevu_locked()
        return EtatSyncDisponibilites(
            environnement=environnement_instance(),
            upload_autorise=upload_disponibilites_autorise(),
            dernier_envoi_le=_dernier_envoi_le,
            dernier_resultat=_dernier_resultat,
            derniere_erreur=_derniere_erreur,
            nb_jours_en_attente=len(_dates_en_attente),
            prochain_envoi_le=prochain_utc,
            auto_active=sync_auto_active(),
            intervalle_auto_secondes=int(_intervalle_sync_auto()),
        )


def reinitialiser_etat_sync_disponibilites() -> None:
    global _premiere_modif_monotone, _prochain_debounce_monotone, _prochain_debounce_utc
    global _prochain_periodique_monotone, _prochain_periodique_utc
    global _backoff_jusqu_a_monotone, _backoff_jusqu_a_utc, _echecs_consecutifs
    global _dernier_envoi_le, _dernier_resultat, _derniere_erreur
    global _cache_distant_maj_monotone
    with _VERROU_FILE:
        _dates_en_attente.clear()
        _cache_distant.clear()
        _cache_distant_absents.clear()
        _cache_distant_maj_monotone = None
        _premiere_modif_monotone = None
        _prochain_debounce_monotone = None
        _prochain_debounce_utc = None
        _prochain_periodique_monotone = None
        _prochain_periodique_utc = None
        _backoff_jusqu_a_monotone = None
        _backoff_jusqu_a_utc = None
        _echecs_consecutifs = 0
        _dernier_envoi_le = None
        _dernier_resultat = None
        _derniere_erreur = None


def _planifier_prochain_periodique_locked(*, maintenant_m: float | None = None) -> None:
    global _prochain_periodique_monotone, _prochain_periodique_utc
    base_m = time.monotonic() if maintenant_m is None else maintenant_m
    intervalle = _intervalle_sync_auto()
    _prochain_periodique_monotone = base_m + intervalle
    _prochain_periodique_utc = datetime.now(UTC) + timedelta(seconds=intervalle)


def signaler_modification_disponibilites(
    date_debut: date,
    date_fin: date,
    *,
    aujourd_hui: date | None = None,
) -> None:
    """Enregistre des dates [date_debut, date_fin) pour la synchronisation automatique sur modification DB."""
    global _premiere_modif_monotone, _prochain_debounce_monotone, _prochain_debounce_utc
    if not sync_auto_active() or date_fin <= date_debut:
        return

    reference = aujourd_hui or date.today()
    plancher = _plancher_wubook(reference)
    borne_fin = _horizon_wubook(reference) + timedelta(days=1)
    debut = max(date_debut, plancher)
    fin = min(date_fin, borne_fin)
    if fin <= debut:
        return

    maintenant_m = time.monotonic()
    delai = _debounce_sync_auto()
    delai_max = _debounce_max_sync_auto()

    with _VERROU_FILE:
        jour = debut
        while jour < fin:
            _dates_en_attente.add(jour)
            jour += timedelta(days=1)
        if _premiere_modif_monotone is None:
            _premiere_modif_monotone = maintenant_m
        cible = min(maintenant_m + delai, _premiere_modif_monotone + delai_max)
        _prochain_debounce_monotone = cible
        _prochain_debounce_utc = datetime.now(UTC) + timedelta(seconds=max(cible - maintenant_m, 0.0))


def signaler_modification_catalogue_disponibilites(*, aujourd_hui: date | None = None) -> None:
    """Planifie une resynchronisation complète sur l'horizon configuré (avec 1 nuit passée)."""
    if not sync_auto_active():
        return
    reference = aujourd_hui or date.today()
    signaler_modification_disponibilites(
        _plancher_wubook(reference),
        reference + timedelta(days=_horizon_sync_auto()),
        aujourd_hui=reference,
    )


def _fusionner_dates_en_plages(
    dates: Iterable[date],
    *,
    ecart_max_jours: int = MAX_ECART_FUSION_PLAGES,
) -> list[tuple[date, date]]:
    triees = sorted(set(dates))
    if not triees:
        return []
    plages: list[tuple[date, date]] = []
    debut = triees[0]
    precedent = triees[0]
    for jour in triees[1:]:
        if (jour - precedent).days <= ecart_max_jours + 1:
            precedent = jour
        else:
            plages.append((debut, precedent + timedelta(days=1)))
            debut = jour
            precedent = jour
    plages.append((debut, precedent + timedelta(days=1)))
    return plages


def sync_auto_due() -> bool:
    if not sync_auto_active():
        return False
    maintenant_m = time.monotonic()
    with _VERROU_FILE:
        cible_m, _ = _prochain_envoi_prevu_locked()
        return cible_m is not None and maintenant_m >= cible_m


def _enregistrer_echec_sync_auto(erreur: UploadWubookImpossible, restantes: set[date]) -> None:
    global _premiere_modif_monotone, _prochain_debounce_monotone, _prochain_debounce_utc
    global _backoff_jusqu_a_monotone, _backoff_jusqu_a_utc, _echecs_consecutifs, _derniere_erreur
    maintenant_m = time.monotonic()
    with _VERROU_FILE:
        if restantes:
            _dates_en_attente.update(restantes)
        _echecs_consecutifs += 1
        attente = min(BACKOFF_INIT_SECONDES * (2 ** (_echecs_consecutifs - 1)), BACKOFF_MAX_SECONDES)
        _backoff_jusqu_a_monotone = maintenant_m + attente
        _backoff_jusqu_a_utc = datetime.now(UTC) + timedelta(seconds=attente)
        if _dates_en_attente:
            _premiere_modif_monotone = _premiere_modif_monotone or maintenant_m
            _prochain_debounce_monotone = _backoff_jusqu_a_monotone
            _prochain_debounce_utc = _backoff_jusqu_a_utc
        _derniere_erreur = str(erreur)


def executer_sync_auto_en_attente(
    *,
    forcer: bool = False,
    complet: bool = False,
    aujourd_hui: date | None = None,
) -> list[ResultatUploadDisponibilites]:
    """Exécute la synchro auto si un déclencheur est dû (modif DB ou cycle 5 min) ou si ``forcer=True``."""
    global _premiere_modif_monotone, _prochain_debounce_monotone, _prochain_debounce_utc
    if not sync_auto_active():
        return []

    reference = aujourd_hui or date.today()
    plancher = _plancher_wubook(reference)
    fin_horizon = reference + timedelta(days=_horizon_sync_auto())
    borne_fin = _horizon_wubook(reference) + timedelta(days=1)
    maintenant_m = time.monotonic()

    with _VERROU_FILE:
        if not forcer and _backoff_jusqu_a_monotone is not None and maintenant_m < _backoff_jusqu_a_monotone:
            return []
        periodique_du = _prochain_periodique_monotone is not None and maintenant_m >= _prochain_periodique_monotone
        debounce_du = (
            bool(_dates_en_attente)
            and _prochain_debounce_monotone is not None
            and maintenant_m >= _prochain_debounce_monotone
        )
        if not forcer and not periodique_du and not debounce_du:
            return []

        faire_complet = complet or periodique_du or (forcer and not _dates_en_attente)
        if faire_complet:
            a_traiter: list[date] = []
            _dates_en_attente.clear()
        else:
            a_traiter = sorted(jour for jour in _dates_en_attente if plancher <= jour < borne_fin)
            _dates_en_attente.clear()
        _premiere_modif_monotone = None
        _prochain_debounce_monotone = None
        _prochain_debounce_utc = None

    if faire_complet:
        try:
            apercu = preparer_upload_disponibilites_wubook(
                plancher,
                fin_horizon,
                aujourd_hui=reference,
                rafraichir_reservations=True,
                age_min_reservations_secondes=0.0,
                utiliser_cache_distant_si_frais=False,
            )
            resultat = envoyer_disponibilites_wubook(apercu)
        except UploadWubookImpossible as erreur:
            _LOGGER.warning("Synchronisation automatique périodique WuBook échouée : %s", erreur)
            _enregistrer_echec_sync_auto(erreur, set())
            return []
        with _VERROU_FILE:
            _planifier_prochain_periodique_locked()
        return [resultat]

    if not a_traiter:
        return []

    plages = _fusionner_dates_en_plages(a_traiter)
    resultats: list[ResultatUploadDisponibilites] = []
    for index, (debut, fin) in enumerate(plages):
        try:
            apercu = preparer_upload_disponibilites_wubook(
                debut,
                fin,
                aujourd_hui=reference,
                rafraichir_reservations=index == 0,
                age_min_reservations_secondes=0.0 if forcer else AGE_MIN_REFRESH_RESERVATIONS_DB,
                utiliser_cache_distant_si_frais=not forcer,
            )
            resultat = envoyer_disponibilites_wubook(apercu)
            resultats.append(resultat)
        except UploadWubookImpossible as erreur:
            _LOGGER.warning("Synchronisation automatique WuBook échouée (%s -> %s) : %s", debut, fin, erreur)
            restantes = {
                jour
                for plage_debut, plage_fin in plages[index:]
                for jour in a_traiter
                if plage_debut <= jour < plage_fin
            }
            _enregistrer_echec_sync_auto(erreur, restantes)
            break

    return resultats


async def _boucle_sync_auto() -> None:
    while True:
        await asyncio.sleep(INTERVALLE_VERIFICATION_SYNC_AUTO)
        if not sync_auto_due():
            continue
        try:
            await run.io_bound(executer_sync_auto_en_attente)
        except asyncio.CancelledError:
            raise
        except Exception:
            _LOGGER.exception("Erreur inattendue dans la boucle de synchronisation WuBook")


def demarrer_sync_auto_disponibilites() -> None:
    global _tache_sync_auto
    if sync_auto_active():
        with _VERROU_FILE:
            if _prochain_periodique_monotone is None:
                _planifier_prochain_periodique_locked()
    if _tache_sync_auto is not None and not _tache_sync_auto.done():
        return
    _tache_sync_auto = asyncio.create_task(_boucle_sync_auto(), name="wubook-sync-auto-disponibilites")


def arreter_sync_auto_disponibilites() -> None:
    global _tache_sync_auto
    if _tache_sync_auto is not None and not _tache_sync_auto.done():
        _tache_sync_auto.cancel()
    _tache_sync_auto = None
