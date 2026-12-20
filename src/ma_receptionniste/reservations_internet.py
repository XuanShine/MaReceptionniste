import logging
import math
import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from enum import Enum, StrEnum
from typing import Any
from xmlrpc.client import Error as XmlRpcError

from fetching_reservations import (
    BookedDay,
    BookedRoom,
    DeletedFrom,
    FetchingReservations,
    ReservationStatus,
)
from fetching_reservations import (
    Reservation as WubookReservation,
)
from handling_rooms import HandlingRooms
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.orm import selectinload
from sqlmodel import Session, select

from ma_receptionniste.cache_redis import ecrire_json, lire_json, supprimer_cle
from ma_receptionniste.consommation_recurrente import (
    chambres_du_sejour,
    definir_dates,
    jours_du_sejour,
    jours_par_chambre,
)
from ma_receptionniste.consultations import STATUT_SEJOUR, fiche_sejour
from ma_receptionniste.db import get_session
from ma_receptionniste.disponibilites_wubook import signaler_modification_disponibilites
from ma_receptionniste.etiquettes import appliquer_etiquettes_sejour_en_session, etiquettes_triees
from ma_receptionniste.facturation import (
    TAUX_TVA_DEFAUT,
    Totaux,
    aujourd_hui_hotel,
    centimes,
    format_euros,
    heure_hotel,
    montant_consommation,
    montant_ligne,
    nuits,
)
from ma_receptionniste.models import (
    STATUTS_INACTIFS,
    AnnulationInternetTraitee,
    Chambre,
    ChambreVirtuelle,
    Client,
    Consommation,
    Produit,
    Reglement,
    Reservation,
    ReservationInternetIgnoree,
    Sejour,
    StatutReservation,
    TypeChambre,
)
from ma_receptionniste.modes_paiement import modes_en_session
from ma_receptionniste.saisie import (
    CHAMPS_CLIENT,
    CHAMPS_FICHE,
    NOM_PRODUIT_DISCOUNT,
    FicheInvalide,
    _journaliser,
    _valeur_fiche,
    _vide,
    appliquer_arrivee,
    normaliser_heure,
)
from ma_receptionniste.sejours import (
    INCHANGE,
    chambre_libre,
    enregistrer_sejour,
    periodes_se_chevauchent,
)
from ma_receptionniste.taxes_sejour import (
    estimer_taxe_sejour_en_session,
    synchroniser_taxes_sejour_en_session,
)
from ma_receptionniste.tenant import exiger_hotel_id
from ma_receptionniste.wubook import ImportWubookImpossible, identifiants_wubook_hotel

_FENETRE_JOURS = 60
HORIZON_JOURS_DEFAUT = 365
_LOGGER = logging.getLogger(__name__)

_CANAL_BOOKING = 2
_CHAMPS_MODIFICATION_WUBOOK = (
    "statut",
    "partenaire",
    "numero_reservation_partenaire",
    "nom_occupant",
    "telephone_occupant",
    "email_occupant",
    "heure_check_in",
    "heure_check_out",
    "notes",
)

CANAUX_WUBOOK = {
    1: "Expedia",
    _CANAL_BOOKING: "Booking.com",
    43: "Airbnb",
}

_CLE_FOUNT_BRUT = "fount_raw"

FOUNTS_WUBOOK: dict[str, str] = {
    "1946abbfb5d94fb6961da5eb657408e3": "YouBook",
    "wowowowowowwowowowowowowwowowowo": "WooDoo Online Reception",
    "4ecadd502b4eecea08aba6b3ef74dc72": "Google Free Booking Link",
    "f41t22170134e2dc176c3c4eehb5ab4a": "Alien",
}


@dataclass(frozen=True, slots=True)
class _PetitDejeunerInclus:
    index_chambre: int
    nuits: frozenset[date]
    produit: tuple[str, int]


@dataclass(frozen=True, slots=True)
class _PaiementBookingWubook:
    paye_centimes: int | None
    a_encaisser_centimes: int | None


class ErreurImportInternet(ValueError):
    """Une réservation Internet ne peut pas être enregistrée en base."""


@dataclass(frozen=True, slots=True)
class ResultatImportInternet:
    reservation_id: int
    avertissement: str | None = None
    reservation_uuid: str = ""


@dataclass(frozen=True, slots=True)
class ModificationInternet:
    source: WubookReservation
    codes_remplaces: tuple[int, ...]
    dossier: tuple[int, int] | None
    etat_dossier: tuple | None


class StatutReservationInternet(StrEnum):
    nouvelle = "nouvelle"
    modification = "modification"
    annulation = "annulation"


STATUT_RESERVATION_INTERNET: dict[StatutReservationInternet, tuple[str, str]] = {
    StatutReservationInternet.nouvelle: ("Nouvelle réservation", "ardoise"),
    StatutReservationInternet.modification: ("Modification", "warning"),
    StatutReservationInternet.annulation: ("Annulation", "negative"),
}

_TTL_CACHE_RESAS_SECONDES = 24 * 3600
_TTL_CACHE_ECHEC_CHAMBRES_SECONDES = 300


def _cle_cache_resas(hotel_id: int | None = None) -> str:
    hid = exiger_hotel_id() if hotel_id is None else int(hotel_id)
    return f"wubook:resas:{hid}"


def _cle_cache_chambres_wubook(hotel_id: int | None = None) -> str:
    hid = exiger_hotel_id() if hotel_id is None else int(hotel_id)
    return f"wubook:chambres:{hid}"


def _lire_cache_chambres_wubook(hotel_id: int | None = None) -> dict[int, str] | None:
    payload = lire_json(_cle_cache_chambres_wubook(hotel_id))
    if not isinstance(payload, dict):
        return None
    brut_noms = payload.get("noms")
    if not isinstance(brut_noms, dict):
        return None
    noms: dict[int, str] = {}
    for cle, valeur in brut_noms.items():
        if not isinstance(valeur, str):
            continue
        try:
            room_id = int(cle)
        except (TypeError, ValueError):
            continue
        nom = valeur.strip()
        if nom:
            noms[room_id] = nom
    return noms


def _ecrire_cache_chambres_wubook(
    noms: dict[int, str],
    *,
    hotel_id: int | None = None,
    ttl_secondes: int = _TTL_CACHE_RESAS_SECONDES,
) -> None:
    payload = {
        "noms": {
            str(room_id): nom.strip()
            for room_id, nom in noms.items()
            if isinstance(nom, str) and nom.strip()
        }
    }
    ecrire_json(_cle_cache_chambres_wubook(hotel_id), payload, ttl_secondes=ttl_secondes)


def _encoder_cache(valeur: Any) -> Any:
    if isinstance(valeur, datetime):
        return {"__dt__": valeur.isoformat()}
    if isinstance(valeur, date):
        return {"__d__": valeur.isoformat()}
    if isinstance(valeur, Enum):
        return valeur.value
    if isinstance(valeur, dict):
        return {str(cle): _encoder_cache(item) for cle, item in valeur.items()}
    if isinstance(valeur, list | tuple):
        return [_encoder_cache(item) for item in valeur]
    return valeur


def _decoder_cache(valeur: Any) -> Any:
    if isinstance(valeur, dict):
        if set(valeur.keys()) == {"__dt__"} and isinstance(valeur["__dt__"], str):
            return datetime.fromisoformat(valeur["__dt__"])
        if set(valeur.keys()) == {"__d__"} and isinstance(valeur["__d__"], str):
            return date.fromisoformat(valeur["__d__"])
        return {cle: _decoder_cache(item) for cle, item in valeur.items()}
    if isinstance(valeur, list):
        return [_decoder_cache(item) for item in valeur]
    return valeur


def _lire_cache_reservations(hotel_id: int | None = None) -> tuple[dict[int, WubookReservation], datetime | None]:
    payload = lire_json(_cle_cache_resas(hotel_id))
    if not isinstance(payload, dict):
        return {}, None
    brut_ts = payload.get("telecharge_le")
    telecharge_le = datetime.fromisoformat(brut_ts) if isinstance(brut_ts, str) else None
    resas: dict[int, WubookReservation] = {}
    for cle, item in (payload.get("reservations") or {}).items():
        resas[int(cle)] = WubookReservation.model_validate(_decoder_cache(item))
    return resas, telecharge_le


def ecrire_cache_reservations_internet(
    reservations: dict[int, WubookReservation],
    *,
    telecharge_le: datetime | None = None,
    hotel_id: int | None = None,
) -> None:
    horodatage = datetime.now(UTC) if telecharge_le is None else telecharge_le
    payload = {
        "telecharge_le": horodatage.isoformat(),
        "reservations": {
            str(rcode): _encoder_cache(resa.model_dump(mode="python")) for rcode, resa in reservations.items()
        },
    }
    ecrire_json(_cle_cache_resas(hotel_id), payload, ttl_secondes=_TTL_CACHE_RESAS_SECONDES)


def vider_cache_reservations_internet(hotel_id: int | None = None) -> None:
    supprimer_cle(_cle_cache_resas(hotel_id))
    supprimer_cle(_cle_cache_chambres_wubook(hotel_id))


def obtenir_reservation_internet(rcode: int) -> WubookReservation | None:
    resas, _ = _lire_cache_reservations()
    return resas.get(rcode)


def classer_reservation_wubook(reservation: WubookReservation) -> StatutReservationInternet | None:
    if reservation.status in (ReservationStatus.CONFIRMED, ReservationStatus.ACCEPTED):
        if reservation.modification.replaces is None:
            return StatutReservationInternet.nouvelle
        return StatutReservationInternet.modification
    if reservation.status in (ReservationStatus.CANCELLED, ReservationStatus.CANCELLED_WITH_PENALTY):
        if reservation.modification.superseded or (
            reservation.deletion is not None and reservation.deletion.source == DeletedFrom.AFTER_MODIFICATION
        ):
            return None
        return StatutReservationInternet.annulation
    return None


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


def _normaliser_date_vcc(valeur: object) -> object:
    if isinstance(valeur, (int, float)) and not isinstance(valeur, bool):
        if not math.isfinite(valeur):
            return valeur
        ts = int(valeur)
        return None if ts <= 0 else datetime.fromtimestamp(ts, UTC).strftime("%d/%m/%Y")
    if isinstance(valeur, str):
        brut = valeur.strip()
        if brut.isascii() and brut.isdigit():
            ts = int(brut)
            return None if ts <= 0 else datetime.fromtimestamp(ts, UTC).strftime("%d/%m/%Y")
    return valeur


def _extraire_fount_brut(valeur: object) -> str | None:
    if valeur is None or isinstance(valeur, bool):
        return None
    if isinstance(valeur, int):
        return str(valeur) if valeur > 0 else None
    if isinstance(valeur, str):
        propre = valeur.strip()
        return None if not propre or propre == "0" else propre
    return None


def _assainir_fount(valeur: object) -> int | None:
    if valeur is None or isinstance(valeur, bool):
        return None
    if isinstance(valeur, int):
        return valeur if valeur >= 0 else None
    if isinstance(valeur, str):
        brut = valeur.strip()
        return int(brut) if brut.isascii() and brut.isdigit() else None
    return None


def _fount_reservation(reservation: WubookReservation) -> str | None:
    brut = _extraire_fount_brut(reservation.rest.get(_CLE_FOUNT_BRUT))
    if brut is not None:
        return brut
    return _extraire_fount_brut(reservation.fount)


def _assainir_vcc(brut_vcc: dict) -> dict:
    vcc = dict(brut_vcc)
    for cle in ("vcc_valid_from", "vcc_valid_til"):
        if cle in vcc:
            vcc[cle] = _normaliser_date_vcc(vcc[cle])
    if "vcc_balance" in vcc and isinstance(vcc["vcc_balance"], str):
        solde = vcc["vcc_balance"].strip()
        if solde == "":
            vcc["vcc_balance"] = None
        else:
            try:
                nombre = float(solde)
            except ValueError:
                pass
            else:
                if math.isfinite(nombre):
                    vcc["vcc_balance"] = nombre
    return vcc


def _assainir_jour_wubook(jour: object) -> object:
    if not isinstance(jour, dict):
        return jour
    code = jour.get("board_code")
    if not isinstance(code, str) or not code.strip():
        return jour

    # Les versions de BookedDay sans champ board_code conservent ancillary.
    ancillary = jour.get("ancillary")
    if ancillary is None or ancillary == "":
        ancillary = {}
    if not isinstance(ancillary, dict):
        return jour
    return {**jour, "ancillary": {**ancillary, "board_code": code}}


def _assainir_payload_wubook(item: object) -> object:
    if not isinstance(item, dict):
        return item
    nettoye = dict(item)
    if "fount" in nettoye and nettoye["fount"] is not None:
        fount_brut = _extraire_fount_brut(nettoye["fount"])
        if fount_brut is not None:
            nettoye[_CLE_FOUNT_BRUT] = fount_brut
        nettoye["fount"] = _assainir_fount(nettoye["fount"])
    modifs = nettoye.get("modified_reservations")
    if isinstance(modifs, list) and len(modifs) > 1:
        nettoye["modified_reservations"] = modifs[:1]
    canal = nettoye.get("channel_data")
    if isinstance(canal, dict) and isinstance(canal.get("vcc_additional_info"), dict):
        nettoye_canal = dict(canal)
        nettoye_canal["vcc_additional_info"] = _assainir_vcc(canal["vcc_additional_info"])
        nettoye["channel_data"] = nettoye_canal
    chambres = nettoye.get("booked_rooms")
    if isinstance(chambres, list):
        nettoye["booked_rooms"] = [
            {**chambre, "roomdays": [_assainir_jour_wubook(jour) for jour in chambre["roomdays"]]}
            if isinstance(chambre, dict) and isinstance(chambre.get("roomdays"), list)
            else chambre
            for chambre in chambres
        ]
    return nettoye


class _ClientWubook(FetchingReservations):
    """Normalise les champs hors-schéma de WuBook avant la validation Pydantic amont."""

    def _call(self, method: str, args: tuple[object, ...]) -> object:
        payload = super()._call(method, args)
        if method == "fetch_bookings" and isinstance(payload, list):
            return [_assainir_payload_wubook(item) for item in payload]
        if method == "fetch_booking":
            # WuBook peut renvoyer une liste à un élément pour une recherche par code.
            if isinstance(payload, list) and len(payload) == 1:
                payload = payload[0]
            return _assainir_payload_wubook(payload)
        return payload


def _recuperer_noms_chambres_wubook(token: str, lcode: str) -> dict[int, str] | None:
    client = HandlingRooms()
    client.token = token
    client.lcode = lcode
    try:
        rooms = client.fetch_rooms()
    except (OSError, XmlRpcError, ConnectionError, ValidationError, ValueError) as erreur:
        detail = _resumer_erreur_wubook(erreur, secret=token)
        _LOGGER.warning("Impossible de récupérer les noms de chambres WuBook (%s)", detail)
        return None
    finally:
        try:
            client.server("close")()
        except Exception:
            pass

    noms: dict[int, str] = {}
    for room in rooms:
        nom = room.name.strip() or room.shortname.strip()
        if nom:
            noms[room.id] = nom
    return noms


def telecharger_reservations_wubook(
    *,
    aujourd_hui: date | None = None,
    horizon_jours: int = HORIZON_JOURS_DEFAUT,
) -> int:
    hid = exiger_hotel_id()
    identifiants = identifiants_wubook_hotel(hid)
    if identifiants is None:
        raise ImportWubookImpossible("Configurez les identifiants WuBook (LCODE et token) avant le téléchargement")
    token, lcode = identifiants

    reference = aujourd_hui or aujourd_hui_hotel()
    debut = reference - timedelta(days=1)
    fin = reference + timedelta(days=horizon_jours)

    client = _ClientWubook()
    client.token = token
    client.lcode = lcode
    try:
        nouvelles = _recuperer_plage(client, debut, fin)
    except (OSError, XmlRpcError, ConnectionError, ValidationError, ValueError) as erreur:
        _LOGGER.exception("Échec du téléchargement des réservations WuBook")
        detail = _resumer_erreur_wubook(erreur, secret=token)
        raise ImportWubookImpossible(
            f"Impossible de télécharger les réservations WuBook ({detail}). Le cache précédent est conservé."
        ) from erreur
    finally:
        try:
            client.server("close")()
        except Exception:
            pass

    ecrire_cache_reservations_internet(nouvelles, telecharge_le=datetime.now(UTC), hotel_id=hid)
    with get_session(hid) as session:
        noms_locaux = _noms_chambres_wubook(session)
    if _ids_chambres_reservations(nouvelles.values()) - noms_locaux.keys():
        noms_distants = _recuperer_noms_chambres_wubook(token, lcode)
        if noms_distants is not None:
            _ecrire_cache_chambres_wubook(noms_distants, hotel_id=hid)
        elif _lire_cache_chambres_wubook(hid) is None:
            _ecrire_cache_chambres_wubook({}, hotel_id=hid, ttl_secondes=_TTL_CACHE_ECHEC_CHAMBRES_SECONDES)
    return len(nouvelles)


def _recuperer_plage(client: FetchingReservations, debut: date, fin: date) -> dict[int, WubookReservation]:
    collectees: dict[int, WubookReservation] = {}
    curseur = debut
    while curseur <= fin:
        tranche_fin = min(curseur + timedelta(days=_FENETRE_JOURS - 1), fin)
        _recuperer_tranche(client, curseur, tranche_fin, collectees)
        curseur = tranche_fin + timedelta(days=1)
    return collectees


def _recuperer_tranche(
    client: FetchingReservations,
    debut: date,
    fin: date,
    collectees: dict[int, WubookReservation],
) -> None:
    lot = client.fetch_bookings(debut, fin, axis="arrival")
    if lot.overflow and debut < fin:
        milieu = debut + timedelta(days=(fin - debut).days // 2)
        _recuperer_tranche(client, debut, milieu, collectees)
        _recuperer_tranche(client, milieu + timedelta(days=1), fin, collectees)
        return
    for reservation in lot.reservations:
        collectees[reservation.code] = reservation


def _est_en_attente(statut: StatutReservationInternet, statut_local: StatutReservation | None) -> bool:
    if statut == StatutReservationInternet.annulation:
        return statut_local not in STATUTS_INACTIFS
    return statut_local is None


def _obtenir_evenement_disponible(
    rcode: int, statut: StatutReservationInternet, session: Session | None = None
) -> WubookReservation:
    reservation = obtenir_reservation_internet(rcode)
    if (
        reservation is None
        or reservation.arrival < aujourd_hui_hotel(session) - timedelta(days=1)
        or classer_reservation_wubook(reservation) != statut
    ):
        raise ErreurImportInternet("Cette réservation WuBook n'est plus disponible dans la liste")
    return reservation


def definir_reservation_internet_ignoree(rcode: int, statut: StatutReservationInternet, *, ignoree: bool) -> None:
    hid = exiger_hotel_id()
    with get_session(hid) as session:
        session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:cle, 0))"),
            {"cle": f"wubook:{hid}:{rcode}"},
        )
        _obtenir_evenement_disponible(rcode, statut, session=session)
        statut_local = session.exec(select(Reservation.statut).where(Reservation.rcode == rcode)).first()
        if not _est_en_attente(statut, statut_local) or (
            statut == StatutReservationInternet.annulation
            and session.get(AnnulationInternetTraitee, (hid, rcode)) is not None
        ):
            raise ErreurImportInternet("Cet événement WuBook a déjà été traité dans le planning")
        marque = session.get(ReservationInternetIgnoree, (hid, rcode, statut.value))
        if ignoree and marque is None:
            session.add(ReservationInternetIgnoree(hotel_id=hid, rcode=rcode, statut=statut.value))
        elif not ignoree and marque is not None:
            session.delete(marque)
        session.commit()


def traiter_annulation_internet(rcode: int) -> int | None:
    """Consigne l'annulation sur la fiche locale et renvoie son identifiant si elle existe."""
    hid = exiger_hotel_id()
    statut = StatutReservationInternet.annulation
    with get_session(hid) as session:
        session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:cle, 0))"),
            {"cle": f"wubook:{hid}:{rcode}"},
        )
        source = _obtenir_evenement_disponible(rcode, statut, session=session)
        reservation = session.exec(select(Reservation).where(Reservation.rcode == rcode)).one_or_none()
        if reservation is None:
            return None
        if session.get(AnnulationInternetTraitee, (hid, rcode)) is not None:
            return reservation.id
        if session.get(ReservationInternetIgnoree, (hid, rcode, statut.value)) is not None:
            raise ErreurImportInternet("Réactivez cette annulation avant de la traiter.")

        moment = source.deletion.at if source.deletion is not None else datetime.now(UTC)
        note = f"{moment:%d/%m/%Y %H:%M}: annulé"
        reservation.notes_informatiques = _joindre_notes(reservation.notes_informatiques, note)
        session.add(reservation)
        session.add(AnnulationInternetTraitee(hotel_id=hid, rcode=rcode, confirmee=False))
        reservation_id = reservation.id
        session.commit()
        return reservation_id


def confirmer_annulation_wubook_en_session(session: Session, reservation: Reservation) -> None:
    """Marque l'annulation WuBook comme confirmée (ou ignorée) pour masquer l'alerte sur la fiche."""
    if reservation.rcode is None:
        return
    hid = reservation.hotel_id or session.info.get("hotel_id")
    if hid is None:
        return
    traitee = session.get(AnnulationInternetTraitee, (hid, reservation.rcode))
    if traitee is not None:
        if not traitee.confirmee:
            traitee.confirmee = True
            session.add(traitee)
        return
    try:
        resas, _ = _lire_cache_reservations(hotel_id=hid)
        source = resas.get(reservation.rcode)
    except Exception:
        source = None
    if source is not None and classer_reservation_wubook(source) == StatutReservationInternet.annulation:
        session.add(AnnulationInternetTraitee(hotel_id=hid, rcode=reservation.rcode, confirmee=True))


def ignorer_alerte_annulation_wubook(reservation_id: int) -> bool:
    """Masque le bandeau d'alerte d'annulation WuBook sur une réservation gardée active."""
    hid = exiger_hotel_id()
    with get_session(hid) as session:
        reservation = session.get(Reservation, reservation_id)
        if reservation is None or reservation.rcode is None:
            return False
        traitee = session.get(AnnulationInternetTraitee, (hid, reservation.rcode))
        if traitee is not None:
            if not traitee.confirmee:
                traitee.confirmee = True
                session.add(traitee)
        else:
            session.add(AnnulationInternetTraitee(hotel_id=hid, rcode=reservation.rcode, confirmee=True))
        session.commit()
        return True


def annulation_wubook_a_confirmer(session: Session, reservation: Reservation) -> bool:
    """Indique si une annulation WuBook non confirmée/non ignorée concerne cette réservation active."""
    if reservation.rcode is None or StatutReservation(str(reservation.statut)) in STATUTS_INACTIFS:
        return False
    hid = reservation.hotel_id or session.info.get("hotel_id")
    if hid is None:
        return False
    traitee = session.get(AnnulationInternetTraitee, (hid, reservation.rcode))
    if traitee is not None:
        return not bool(traitee.confirmee)
    if session.get(ReservationInternetIgnoree, (hid, reservation.rcode, StatutReservationInternet.annulation.value)):
        return False
    try:
        resas, _ = _lire_cache_reservations(hotel_id=hid)
        source = resas.get(reservation.rcode)
    except Exception:
        return False
    return source is not None and classer_reservation_wubook(source) == StatutReservationInternet.annulation


def lister_reservations_internet(
    *, aujourd_hui: date | None = None, afficher_ignorees: bool = False
) -> tuple[list[dict], datetime | None]:
    en_cache_dict, telecharge_le = _lire_cache_reservations()
    en_cache = list(en_cache_dict.values())

    with get_session() as session:
        veille = (aujourd_hui or aujourd_hui_hotel(session)) - timedelta(days=1)
        en_base = {
            rcode: StatutReservation(str(statut))
            for rcode, statut in session.exec(
                select(Reservation.rcode, Reservation.statut).where(Reservation.rcode.is_not(None))
            )
            if rcode is not None
        }
        noms_locaux = _noms_chambres_wubook(session)
        ignorees = {
            (rcode, statut)
            for rcode, statut in session.exec(
                select(ReservationInternetIgnoree.rcode, ReservationInternetIgnoree.statut)
            )
        }
        annulations_traitees = set(session.exec(select(AnnulationInternetTraitee.rcode)))

    noms_chambres = _resoudre_noms_chambres_distants(en_cache, noms_locaux)
    noms_ancillary = _noms_chambres_ancillary(en_cache)

    lignes: list[dict] = []
    for reservation in en_cache:
        if reservation.arrival < veille:
            continue
        statut = classer_reservation_wubook(reservation)
        if statut is None or not _est_en_attente(statut, en_base.get(reservation.code)):
            continue
        if statut == StatutReservationInternet.annulation and reservation.code in annulations_traitees:
            continue
        ignoree = (reservation.code, statut.value) in ignorees
        if ignoree and not afficher_ignorees:
            continue

        libelle, couleur = STATUT_RESERVATION_INTERNET[statut]
        lignes.append(
            {
                "rcode": reservation.code,
                "remplace_rcode": (
                    reservation.modification.replaces if statut == StatutReservationInternet.modification else None
                ),
                "ignoree": ignoree,
                "statut": statut,
                "statut_label": libelle,
                "couleur": couleur,
                "client": _nom_client_wubook(reservation) or "—",
                "canal": _nom_canal(reservation) or "—",
                "chambres": _resumer_chambres(reservation, noms_chambres, noms_ancillary),
                "date_debut": reservation.arrival,
                "date_fin": reservation.departure,
                "nuits": max((reservation.departure - reservation.arrival).days, 0),
                "montant_centimes": round(reservation.amount * 100),
                "date_reception": reservation.received_at,
            }
        )

    lignes.sort(key=lambda ligne: (ligne["date_debut"], -ligne["rcode"]))
    return lignes, telecharge_le


def _codes_remplaces(source: WubookReservation, codes_locaux: set[int]) -> tuple[int, ...]:
    codes: list[int] = []
    vus = {source.code}
    precedent = source.modification.replaces
    client = None
    try:
        while precedent is not None:
            if precedent in vus:
                raise ErreurImportInternet("La chaîne des modifications WuBook est incohérente.")
            vus.add(precedent)
            codes.append(precedent)
            if precedent in codes_locaux:
                break
            ancienne = obtenir_reservation_internet(precedent)
            if ancienne is None:
                if client is None:
                    identifiants = identifiants_wubook_hotel()
                    if identifiants is None:
                        raise ErreurImportInternet(
                            "Configurez les identifiants WuBook pour vérifier la réservation d’origine."
                        )
                    token, lcode = identifiants
                    client = _ClientWubook()
                    client.token = token
                    client.lcode = lcode
                ancienne = client.fetch_booking(precedent)
            if ancienne.code != precedent:
                raise ErreurImportInternet("WuBook a renvoyé un code différent de la réservation recherchée.")
            precedent = ancienne.modification.replaces
            # WuBook fait pointer la version d'origine remplacée vers son propre code.
            if ancienne.modification.superseded and precedent == ancienne.code:
                break
    except ErreurImportInternet:
        raise
    except (OSError, XmlRpcError, ValueError) as erreur:
        raise ErreurImportInternet(
            "La réservation d’origine n’a pas pu être vérifiée auprès de WuBook. Réessayez."
        ) from erreur
    finally:
        if client is not None:
            try:
                client.server("close")()
            except Exception:
                pass
    return tuple(codes)


def _dossier_remplace(session: Session, codes: tuple[int, ...]) -> tuple[int, int] | None:
    if not codes:
        return None
    dossiers = {
        rcode: identifiant
        for rcode, identifiant in session.exec(
            select(Reservation.rcode, Reservation.id).where(Reservation.rcode.in_(codes))
        )
    }
    return next(((dossiers[code], code) for code in codes if code in dossiers), None)


def preparer_brouillon_internet(rcode: int, *, modification: bool = False) -> dict | None:
    reservation = obtenir_reservation_internet(rcode)
    if reservation is None:
        return None
    statut = StatutReservationInternet.modification if modification else StatutReservationInternet.nouvelle
    hid = exiger_hotel_id()
    with get_session(hid) as session:
        existante = session.exec(select(Reservation).where(Reservation.rcode == rcode)).first()
        if existante is not None:
            return {"deja_importee_id": existante.id, "deja_importee_uuid": existante.uuid}
        if classer_reservation_wubook(reservation) != statut:
            return None
        if session.get(ReservationInternetIgnoree, (hid, rcode, statut.value)) is not None:
            return None
        codes_locaux = set()
        if modification:
            codes_locaux = set(session.exec(select(Reservation.rcode).where(Reservation.rcode.is_not(None))))

    contexte = None
    fiche = None
    consommations_conservees = []
    codes = _codes_remplaces(reservation, codes_locaux) if modification else ()
    with get_session() as session:
        ancienne = None
        if modification:
            dossier = _dossier_remplace(session, codes)
            etat = None
            if dossier is not None:
                ancienne = session.get(Reservation, dossier[0])
                if ancienne is None:
                    raise ErreurImportInternet("Le dossier d’origine a changé. Rouvrez la modification.")
                etat = _etat_dossier(ancienne)
                fiche = fiche_sejour(dossier[0])
                if fiche is None:
                    raise ErreurImportInternet("Le dossier d’origine a changé. Rouvrez la modification.")
                origines = {conso.id: conso.importee_wubook for conso in ancienne.consommations}
                consommations_conservees = [
                    {**ligne, "origine_inconnue": origines[ligne["id"]] is None}
                    for ligne in fiche["consommations"]
                    if not origines[ligne["id"]]
                ]
            contexte = ModificationInternet(reservation, codes, dossier, etat)
        produits = session.exec(select(Produit)).all()
        produits_par_nom = {produit.nom.strip().lower(): produit for produit in produits}
        produits_par_addon = {
            produit.wubook_addon_id: produit for produit in produits if produit.wubook_addon_id is not None
        }
        produit_pdj = produits_par_nom.get("petit-déjeuner") or produits_par_nom.get("petit-dejeuner")
        if produit_pdj is not None:
            libelle, taux_tva = produit_pdj.nom, produit_pdj.taux_tva_pour_mille
        else:
            libelle, taux_tva = "Petit-Déjeuner", TAUX_TVA_DEFAUT
        lignes, alerte_repartition = _construire_lignes_sejours(
            session, reservation, (libelle, taux_tva), ancienne=ancienne
        )
        total_sejours = sum(ligne["montant"] for ligne in lignes)
        consommations, ecart_centimes = _construire_consommations(
            reservation, total_sejours, lignes, produits_par_nom, produits_par_addon
        )
        consommations = actualiser_petits_dejeuners_inclus(lignes, consommations)
        noms_locaux = _noms_chambres_wubook(session)

    noms_chambres = _resoudre_noms_chambres_distants((reservation,), noms_locaux)
    partenaire = _nom_canal(reservation)
    nom_occupant = _nom_client_wubook(reservation)
    heure_check_in = _heure_check_in_wubook(reservation)
    notes = _construire_notes(reservation, partenaire)
    notes_informatiques = _construire_notes_informatiques(
        reservation, ecart_centimes, alerte_repartition=alerte_repartition, noms_chambres=noms_chambres
    )
    debut = min((ligne["date_debut"] for ligne in lignes), default=None)
    fin = max((ligne["date_fin"] for ligne in lignes), default=None)
    hebergement = total_sejours
    taxe_totale = sum(ligne["taxe"] for ligne in lignes)
    total_conso = sum(conso["montant"] for conso in consommations)
    total = hebergement + taxe_totale + total_conso
    paiement = reservation.ancillary.get("Payment") if reservation.id_channel == _CANAL_BOOKING else None
    ancillary = {}
    if isinstance(paiement, dict) and "Amount" in paiement:
        ancillary["Payment"] = {"Amount": paiement["Amount"]}
    donnees = {
        "id": None,
        "rcode": reservation.code,
        "ancillary": ancillary,
        "chambres_manquantes": any(ligne["chambre_manquante"] for ligne in lignes),
        "client": {
            "id": None,
            "nom": "",
            "nom_complet": "",
            "pays": None,
            "telephone": None,
            "email": None,
            "adresse": None,
            "notes_client": None,
        },
        "reservation": {
            "rcode": reservation.code,
            "statut": StatutReservation.confirmee,
            "partenaire": partenaire,
            "numero_reservation_partenaire": _vide(reservation.channel_reservation_code),
            "nom_occupant": nom_occupant,
            "telephone_occupant": _vide(reservation.customer_phone),
            "email_occupant": _vide(reservation.customer_mail),
            "heure_check_in": heure_check_in,
            "heure_check_out": None,
            "date_facture": None,
            "numero_facture": None,
            "notes": notes,
            "notes_internes": None,
            "notes_informatiques": notes_informatiques,
            "facturation": None,
        },
        "debut": debut,
        "fin": fin,
        "statut_sejour": StatutReservation.confirmee,
        "lignes": lignes,
        "consommations": consommations,
        "reglements": [],
        "historique": [],
        "reservations_client": [],
        "compteurs": {
            "reservations": len(lignes),
            "consommations": len(consommations),
            "reglements": 0,
            "modifications": 0,
        },
        "totaux": Totaux(
            hebergement=hebergement,
            taxe_sejour=taxe_totale,
            consommations=total_conso,
            total=total,
            regle=0,
            solde=total,
        ),
    }
    if contexte is not None:
        donnees["modification_internet"] = contexte
    if fiche is not None:
        donnees.update(
            id=fiche["id"],
            client=fiche["client"],
            reglements=fiche["reglements"],
            historique=fiche["historique"],
            factures=fiche.get("factures", []),
            reservations_client=fiche.get("reservations_client", []),
            consommations_conservees=consommations_conservees,
            notes_wubook=donnees["reservation"]["notes_informatiques"],
        )
        champs_wubook = donnees["reservation"]
        donnees["reservation"] = {
            **fiche["reservation"],
            **{
                cle: champs_wubook[cle]
                for cle in _CHAMPS_MODIFICATION_WUBOOK
                if cle not in ("partenaire", "heure_check_in", "heure_check_out")
            },
            "rcode": rcode,
        }
        if champs_wubook["partenaire"] is not None:
            donnees["reservation"]["partenaire"] = champs_wubook["partenaire"]
        if champs_wubook["heure_check_in"] is not None:
            donnees["reservation"]["heure_check_in"] = champs_wubook["heure_check_in"]
        ancien_statut = fiche["reservation"]["statut"]
        if ancien_statut in (StatutReservation.en_cours, StatutReservation.parti):
            donnees["reservation"]["statut"] = ancien_statut
        donnees["statut_sejour"] = donnees["reservation"]["statut"]
        notes_existantes = fiche["reservation"]["notes"]
        if notes_existantes and notes != notes_existantes:
            donnees["reservation"]["notes"] = _joindre_notes(
                notes_existantes,
                f"Notes WuBook · {rcode}\n{notes}" if notes else None,
            )
    return donnees


def _etat_dossier(reservation: Reservation) -> tuple:
    return (
        reservation.client_id,
        tuple(getattr(reservation, cle) for cle in _CHAMPS_MODIFICATION_WUBOOK),
        tuple(ligne.model_dump() for ligne in sorted(reservation.sejours, key=lambda ligne: ligne.id)),
        tuple(
            (ligne.model_dump(), tuple(jour.date for jour in ligne.dates))
            for ligne in sorted(reservation.consommations, key=lambda ligne: ligne.id)
        ),
    )


def _enregistrer_client_import(session: Session, client_id: int | None, valeurs: dict) -> Client | None:
    if client_id is None:
        if any(_vide(valeurs.get(cle)) is not None for cle in CHAMPS_CLIENT):
            raise FicheInvalide("Sélectionnez un client pour modifier ses coordonnées")
        return None
    client = session.get(Client, client_id)
    if client is None:
        raise FicheInvalide("Ce client est introuvable")
    if "nom" in valeurs and _vide(valeurs["nom"]) is None:
        raise FicheInvalide("Le nom du client est obligatoire")
    for cle in CHAMPS_CLIENT:
        if cle in valeurs:
            attribut = "notes" if cle == "notes_client" else cle
            setattr(client, attribut, _vide(valeurs[cle]))
    return client


def _verifier_chambres_modification(session: Session, sejours: list[dict], reservation_id: int | None) -> None:
    occupations: dict[int, list[tuple[date, date]]] = {}
    if not sejours:
        raise ErreurImportInternet("Ajoutez au moins une ligne de séjour.")
    for ligne in sejours:
        chambre_id = int(ligne["chambre_id"])
        debut, fin = ligne["date_debut"], ligne["date_fin"]
        periodes = occupations.setdefault(chambre_id, [])
        if not chambre_libre(session, chambre_id, debut, fin, reservation_exclue_id=reservation_id) or any(
            periodes_se_chevauchent(debut, fin, autre_debut, autre_fin) for autre_debut, autre_fin in periodes
        ):
            chambre = session.get(Chambre, chambre_id)
            nom = chambre.nom if chambre is not None else chambre_id
            raise ErreurImportInternet(
                f"La chambre {nom} est indisponible du {debut:%d/%m/%Y} au {fin:%d/%m/%Y}. "
                "Choisissez une autre chambre."
            )
        periodes.append((debut, fin))


def _joindre_notes(*blocs: str | None) -> str | None:
    return "\n\n".join(bloc for bloc in blocs if bloc) or None


def _sejour_modifie_pour_facture(ancienne_ligne: Sejour, ligne: dict) -> bool:
    type_chambre_id = ligne.get("type_chambre_id", INCHANGE)
    return (
        int(ligne["chambre_id"]) != ancienne_ligne.chambre_id
        or ligne["date_debut"] != ancienne_ligne.date_debut
        or ligne["date_fin"] != ancienne_ligne.date_fin
        or _vide(ligne.get("nom_client")) != ancienne_ligne.nom_client
        or int(ligne["adultes"]) != ancienne_ligne.adultes
        or int(ligne["enfants"]) != ancienne_ligne.enfants
        or int(ligne["prix_nuit_centimes"]) != ancienne_ligne.prix_nuit_centimes
        or ligne.get("montant_total_centimes") != ancienne_ligne.montant_total_centimes
        or (type_chambre_id is not INCHANGE and type_chambre_id != ancienne_ligne.type_chambre_id)
    )


def _verifier_elements_non_factures(
    modifications_sejours: list[tuple[Sejour | None, dict | None]],
    consos_remplacees: list[Consommation],
) -> None:
    for ancienne_ligne, ligne in modifications_sejours:
        if ancienne_ligne is None:
            continue
        if ligne is None:
            if ancienne_ligne.facture_id is not None or any(
                taxe.facture_id is not None for taxe in ancienne_ligne.taxes_sejour
            ):
                raise ErreurImportInternet(
                    "Un séjour (ou sa taxe de séjour) de cette réservation est déjà facturé. "
                    "Annulez la facture par un avoir avant d’appliquer la modification."
                )
            continue
        if ancienne_ligne.facture_id is not None and _sejour_modifie_pour_facture(ancienne_ligne, ligne):
            raise ErreurImportInternet(
                "Un séjour de cette réservation est déjà facturé. "
                "Annulez la facture par un avoir avant d’appliquer la modification."
            )
    if any(ligne.facture_id is not None for ligne in consos_remplacees):
        raise ErreurImportInternet(
            "Une consommation de cette réservation est déjà facturée. "
            "Annulez la facture par un avoir avant d’appliquer la modification."
        )


def _associer_sejours_modifies(anciens: list[Sejour], nouveaux: list[dict]) -> list[tuple[Sejour | None, dict | None]]:
    restantes = anciens.copy()
    associes: dict[int, Sejour] = {}
    chambres = {ligne["chambre_id"] for ligne in nouveaux}
    for index, ligne in enumerate(nouveaux):
        debut, fin = ligne["date_debut"], ligne["date_fin"]
        meme_chambre = (sejour for sejour in restantes if sejour.chambre_id == ligne["chambre_id"])
        ancienne = max(
            meme_chambre,
            key=lambda sejour: (
                periodes_se_chevauchent(debut, fin, sejour.date_debut, sejour.date_fin),
                sejour.arrive,
            ),
            default=None,
        )
        if ancienne is not None:
            associes[index] = ancienne
            restantes.remove(ancienne)

    autres_chambres = iter([sejour for sejour in restantes if sejour.chambre_id not in chambres])
    resultat: list[tuple[Sejour | None, dict | None]] = []
    for index, ligne in enumerate(nouveaux):
        ancienne = associes.get(index)
        if ancienne is None:
            ancienne = next(autres_chambres, None)
            if ancienne is not None:
                restantes.remove(ancienne)
        resultat.append((ancienne, ligne))
    resultat.extend((ancienne, None) for ancienne in restantes)
    return resultat


def _note_modification_wubook(
    session: Session,
    reservation: Reservation,
    champs: dict,
    modifications_sejours: list[tuple[Sejour | None, dict | None]],
    anciens_supplements: list[Consommation],
    nouveaux_supplements: list[dict],
) -> str:
    maintenant = heure_hotel(session)
    lignes = [f"Modification WuBook du {maintenant:%d/%m/%Y à %H:%M} · {reservation.rcode} → {champs['rcode']}"]
    libelles_occupant = {
        "nom_occupant": "Nom du client WuBook (occupant)",
        "telephone_occupant": "Téléphone de l’occupant",
        "email_occupant": "E-mail de l’occupant",
    }
    for cle in _CHAMPS_MODIFICATION_WUBOOK:
        ancien, nouveau = getattr(reservation, cle), champs[cle]
        if ancien == nouveau:
            continue
        libelle = libelles_occupant.get(cle, CHAMPS_FICHE[cle][1])
        if cle == "notes":
            lignes.append("Notes de réservation actualisées")
        elif cle == "statut":
            lignes.append(f"{libelle} : {STATUT_SEJOUR[ancien].libelle} → {STATUT_SEJOUR[nouveau].libelle}")
        else:
            lignes.append(f"{libelle} : {ancien or '—'} → {nouveau or '—'}")

    def decrire_sejour(ligne: dict) -> dict[str, str]:
        chambre_id = ligne["chambre_id"]
        type_id = ligne.get("type_chambre_id")
        chambre = session.get(Chambre, chambre_id)
        type_chambre = session.get(TypeChambre, type_id) if type_id is not None else None
        montant_total = ligne.get("montant_total_centimes")
        tarif = (
            {"Tarif par nuit": format_euros(ligne["prix_nuit_centimes"])}
            if montant_total is None
            else {"Montant total du séjour": format_euros(montant_total)}
        )
        return {
            "Date d’arrivée": f"{ligne['date_debut']:%d/%m/%Y}",
            "Date de départ": f"{ligne['date_fin']:%d/%m/%Y}",
            "Chambre": chambre.nom if chambre is not None else str(chambre_id),
            "Type de chambre": type_chambre.libelle if type_chambre is not None else "—",
            **tarif,
            "Nombre d’adultes": str(int(ligne["adultes"])),
            "Nombre d’enfants": str(int(ligne["enfants"])),
            "Nom sur le séjour": _vide(ligne.get("nom_client")) or "—",
        }

    def decrire_supplement(quantite: int, montant: int, dates: list[date]) -> str:
        jours = f" · {', '.join(jour.strftime('%d/%m/%Y') for jour in dates)}" if dates else ""
        return f"quantité {quantite}, total {format_euros(montant)}{jours}"

    for ancienne, nouvelle in modifications_sejours:
        avant = decrire_sejour(ancienne.model_dump()) if ancienne is not None else {}
        apres = decrire_sejour(nouvelle) if nouvelle is not None else {}
        if avant == apres:
            continue
        if not avant:
            lignes.append(f"Séjour ajouté · chambre {apres['Chambre']}")
        elif not apres:
            lignes.append(f"Séjour supprimé · chambre {avant['Chambre']}")
        elif len(modifications_sejours) > 1:
            lignes.append(f"Séjour · chambre d’origine {avant['Chambre']}")
        for libelle in dict.fromkeys((*avant, *apres)):
            ancienne_valeur = avant.get(libelle, "—")
            nouvelle_valeur = apres.get(libelle, "—")
            if ancienne_valeur != nouvelle_valeur:
                lignes.append(f"{libelle} : {ancienne_valeur} → {nouvelle_valeur}")

    avant_supplements = Counter(
        (
            ligne.libelle,
            decrire_supplement(ligne.quantite, montant_consommation(ligne), [jour.date for jour in ligne.dates]),
        )
        for ligne in anciens_supplements
    )
    apres_supplements = Counter(
        (
            ligne["libelle"],
            decrire_supplement(ligne["quantite"], ligne["montant"], ligne.get("dates", [])),
        )
        for ligne in nouveaux_supplements
    )
    retraits = list((avant_supplements - apres_supplements).elements())
    ajouts = list((apres_supplements - avant_supplements).elements())
    for libelle in dict.fromkeys(nom for nom, _ in retraits + ajouts):
        detail_avant = " / ".join(texte for nom, texte in retraits if nom == libelle)
        detail_apres = " / ".join(texte for nom, texte in ajouts if nom == libelle)
        lignes.append(f"Supplément {libelle} : {detail_avant or '—'} → {detail_apres or '—'}")
    return "\n".join(lignes)


def _montant_deja_regle_ota(session: Session, reservation: Reservation) -> int:
    modes_ota = {mode.code for mode in modes_en_session(session) if mode.ota}
    return sum(reglement.montant_centimes for reglement in reservation.reglements if reglement.mode in modes_ota)


def enregistrer_reservation_internet(
    rcode: int,
    user_id: int | None,
    valeurs: dict,
    client_id: int | None,
    sejours: list[dict],
    consommations: list[dict],
    *,
    modification: ModificationInternet | None = None,
    consommations_a_remplacer: frozenset[int] = frozenset(),
) -> ResultatImportInternet:
    if any(ligne.get("chambre_id") is None for ligne in sejours):
        raise ErreurImportInternet("Choisissez une chambre pour chaque ligne de séjour")
    consommations = actualiser_petits_dejeuners_inclus(sejours, consommations)
    statut = _valeur_fiche("statut", valeurs.get("statut") or StatutReservation.confirmee.value)
    champs_reservation = {
        cle: _valeur_fiche(cle, valeurs.get(cle)) for cle in _CHAMPS_MODIFICATION_WUBOOK if cle != "statut"
    }
    champs_reservation.update(rcode=rcode, statut=statut)
    source = obtenir_reservation_internet(rcode)
    paiement: _PaiementBookingWubook | None = None
    montant_ota: int | None = None
    origine_ota = "WuBook"
    avertissement: str | None = None
    if source is not None and source.id_channel == 0 and statut not in STATUTS_INACTIFS:
        montant_ota = _montant_paye_wubook(source)
        if montant_ota is not None and source.currency != "EUR":
            montant_ota = None
            avertissement = "Le paiement en ligne WuBook n’est pas renseigné en euros. Vérifiez le règlement."
    elif source is not None and source.id_channel == _CANAL_BOOKING and statut not in STATUTS_INACTIFS:
        origine_ota = "Booking.com"
        paiement = _paiement_booking_wubook(source, valeurs)
        if paiement is not None:
            montant_ota = paiement.paye_centimes
            if montant_ota is None:
                avertissement = "WuBook n’a pas fourni de montant payé à Booking.com en euros. Vérifiez le règlement."

    statut_internet = StatutReservationInternet.modification if modification else StatutReservationInternet.nouvelle
    anciennes_periodes: set[tuple[date, date]] = set()
    hid = exiger_hotel_id()
    with get_session(hid) as session:
        # Sérialise la confirmation et l'action Ignorer, même depuis deux instances applicatives.
        session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:cle, 0))"),
            {"cle": f"wubook:{hid}:{rcode}"},
        )
        existante = session.exec(select(Reservation).where(Reservation.rcode == rcode)).first()
        if existante is not None:
            if modification and (modification.dossier is None or existante.id == modification.dossier[0]):
                return ResultatImportInternet(existante.id, reservation_uuid=existante.uuid)
            raise ErreurImportInternet("Cette réservation WuBook est déjà dans le planning")
        if session.get(ReservationInternetIgnoree, (hid, rcode, statut_internet.value)) is not None:
            raise ErreurImportInternet("Cette réservation WuBook est ignorée. Réactivez-la avant de la traiter.")

        dossier = None
        if modification is not None:
            if obtenir_reservation_internet(rcode) != modification.source:
                raise ErreurImportInternet("La version WuBook a changé. Rouvrez la modification.")
            dossier = _dossier_remplace(session, modification.codes_remplaces)
            if dossier != modification.dossier:
                raise ErreurImportInternet("Le dossier d’origine a changé. Rouvrez la modification.")
            _verifier_chambres_modification(session, sejours, dossier[0] if dossier else None)

        modifications_sejours: list[tuple[Sejour | None, dict | None]] = [(None, ligne) for ligne in sejours]
        consos_remplacees = []
        if dossier is not None:
            reservation = session.get(Reservation, dossier[0])
            if _etat_dossier(reservation) != modification.etat_dossier:
                raise ErreurImportInternet("La fiche a été modifiée depuis son ouverture. Rouvrez la modification.")
            anciennes_lignes = sorted(reservation.sejours, key=lambda ligne: (ligne.date_debut, ligne.id))
            modifications_sejours = _associer_sejours_modifies(anciennes_lignes, sejours)
            if reservation.statut not in STATUTS_INACTIFS:
                anciennes_periodes = {(sejour.date_debut, sejour.date_fin) for sejour in anciennes_lignes}
            consos_remplacees = [
                ligne
                for ligne in reservation.consommations
                if ligne.importee_wubook or (ligne.importee_wubook is None and ligne.id in consommations_a_remplacer)
            ]
            _verifier_elements_non_factures(modifications_sejours, consos_remplacees)
            note = _note_modification_wubook(
                session, reservation, champs_reservation, modifications_sejours, consos_remplacees, consommations
            )
            montant_deja_regle = _montant_deja_regle_ota(session, reservation) if montant_ota is not None else None
            if montant_ota is not None and montant_ota != montant_deja_regle:
                avertissement = (
                    f"{origine_ota} indique {format_euros(montant_ota)} payés. "
                    f"Montant OTA enregistré : {format_euros(montant_deja_regle or 0)}. Vérifiez le règlement."
                )
            notes_wubook = _notes_informatiques_avec_paiement(valeurs.get("notes_wubook"), paiement)
            champs_reservation["notes_informatiques"] = _joindre_notes(
                reservation.notes_informatiques, note, notes_wubook, avertissement
            )
            for cle, valeur in champs_reservation.items():
                setattr(reservation, cle, valeur)
        else:
            cible = _enregistrer_client_import(session, client_id, valeurs)
            reservation = Reservation(
                client_id=cible.id if cible is not None else None,
                notes_informatiques=_notes_informatiques_avec_paiement(valeurs.get("notes_informatiques"), paiement),
                facturation=_vide(valeurs.get("facturation")),
                **champs_reservation,
            )
            session.add(reservation)
            session.flush()

        if any(conso["libelle"] == NOM_PRODUIT_DISCOUNT for conso in consommations):
            existe_discount = session.exec(select(Produit).where(Produit.nom == NOM_PRODUIT_DISCOUNT)).first()
            if existe_discount is None:
                session.add(
                    Produit(
                        nom=NOM_PRODUIT_DISCOUNT,
                        prix_unitaire_centimes=0,
                        taux_tva_pour_mille=TAUX_TVA_DEFAUT,
                        actif=True,
                        recurrent=False,
                    )
                )
                session.flush()

        nouveaux_sejours = []
        for ancienne_ligne, ligne in modifications_sejours:
            if ligne is None:
                session.delete(ancienne_ligne)
                continue
            ancienne_signature = (
                (ancienne_ligne.date_debut, ancienne_ligne.date_fin, ancienne_ligne.adultes, ancienne_ligne.enfants)
                if ancienne_ligne is not None
                else None
            )
            sejour = enregistrer_sejour(
                session,
                reservation_id=reservation.id,
                chambre_id=int(ligne["chambre_id"]),
                date_debut=ligne["date_debut"],
                date_fin=ligne["date_fin"],
                nom_client=_vide(ligne.get("nom_client")),
                adultes=int(ligne["adultes"]),
                enfants=int(ligne["enfants"]),
                prix_nuit_centimes=int(ligne["prix_nuit_centimes"]),
                montant_total_centimes=ligne.get("montant_total_centimes"),
                type_chambre_id=ligne.get("type_chambre_id", INCHANGE),
                sejour_id=ancienne_ligne.id if ancienne_ligne else None,
            )
            if ancienne_signature is None:
                synchroniser_taxes_sejour_en_session(session, sejour, nouveau=True)
            elif ancienne_signature != (sejour.date_debut, sejour.date_fin, sejour.adultes, sejour.enfants):
                synchroniser_taxes_sejour_en_session(session, sejour, nouveau=False)
            if "arrive" in ligne:
                appliquer_arrivee(session, sejour, bool(ligne["arrive"]))
            if "etiquettes" in ligne:
                appliquer_etiquettes_sejour_en_session(session, sejour, [e["id"] for e in ligne["etiquettes"]])
            nouveaux_sejours.append(sejour)

        for ligne in consos_remplacees:
            session.delete(ligne)
        session.flush()
        chambres = chambres_du_sejour(nouveaux_sejours)
        premiere_chambre = next(iter(chambres), None)
        jours = jours_par_chambre(nouveaux_sejours)
        for conso in consommations:
            chambre_id = conso.get("chambre_id")
            ligne = Consommation(
                reservation_id=reservation.id,
                chambre_id=chambre_id if chambre_id in chambres else premiere_chambre,
                importee_wubook=conso.get("importee_wubook", False),
                libelle=conso["libelle"],
                quantite=int(conso["quantite"]),
                quantite_par_jour=conso.get("quantite_par_jour"),
                prix_unitaire_centimes=int(conso["prix_unitaire_centimes"]),
                taux_tva_pour_mille=int(conso.get("taux_tva_pour_mille", TAUX_TVA_DEFAUT)),
                date=conso.get("date") or datetime.now(UTC),
            )
            session.add(ligne)
            if ligne.quantite_par_jour is not None:
                disponibles = jours.get(ligne.chambre_id, set())
                definir_dates(ligne, disponibles.intersection(conso.get("dates", disponibles)))

        suffixe = (
            f", reçue le {source.received_at:%d/%m/%Y %H:%M:%S}"
            if source is not None and source.received_at is not None
            else ""
        )
        if dossier is not None:
            _journaliser(session, reservation.id, user_id, f"Modification WuBook (rcode {dossier[1]} → {rcode})")
        else:
            _journaliser(session, reservation.id, user_id, f"Import WuBook (rcode {rcode}{suffixe})")
        if dossier is None and montant_ota is not None and montant_ota > 0:
            avertissement = _enregistrer_reglement_ota(session, reservation.id, user_id, montant_ota, origine_ota)
        session.commit()
        reservation_id = reservation.id
        reservation_uuid = reservation.uuid
    if statut not in STATUTS_INACTIFS:
        anciennes_periodes.update((ligne["date_debut"], ligne["date_fin"]) for ligne in sejours)
    for debut, fin in sorted(anciennes_periodes):
        signaler_modification_disponibilites(debut, fin)
    return ResultatImportInternet(reservation_id, avertissement, reservation_uuid=reservation_uuid)


def _paiement_booking_wubook(reservation: WubookReservation, valeurs: dict) -> _PaiementBookingWubook | None:
    canal = reservation.channel_data
    if canal is None or (canal.paymodel or canal.rest.get("pay_model")) != "merchant":
        return None
    return _PaiementBookingWubook(
        paye_centimes=_montant_paye_booking(valeurs),
        a_encaisser_centimes=_montant_a_encaisser_booking(reservation),
    )


def _montant_paye_booking(valeurs: dict) -> int | None:
    ancillary = valeurs.get("ancillary")
    paiement = ancillary.get("Payment") if isinstance(ancillary, dict) else None
    valeur = paiement.get("Amount") if isinstance(paiement, dict) else None
    if not isinstance(valeur, str):
        return None
    montant_euros = re.fullmatch(r"([0-9]+(?:\.[0-9]{1,2})?)\s+EUR", valeur.strip())
    if montant_euros is None:
        return None
    montant = _montant_en_centimes(montant_euros[1])
    return montant if montant is not None and montant > 0 else None


def _montant_a_encaisser_booking(reservation: WubookReservation) -> int | None:
    canal = reservation.channel_data
    ancillary = reservation.ancillary
    champ = "total_amount_to_collect_at_property"
    for bloc in (canal.rest if canal is not None else {}, reservation.rest, ancillary, ancillary.get("Payment")):
        if not isinstance(bloc, dict):
            continue
        if champ in bloc:
            return _montant_booking_en_centimes(bloc[champ], reservation.currency)
        prix = bloc.get("total_price_of_reservation")
        if isinstance(prix, dict) and champ in prix:
            return _montant_booking_en_centimes(prix[champ], reservation.currency)
    return None


def _montant_booking_en_centimes(valeur: object, devise: str | None) -> int | None:
    if not isinstance(valeur, dict):
        return _montant_en_centimes(valeur) if devise == "EUR" else None
    if valeur.get("currency") != "EUR":
        return None
    nombre, decimales = str(valeur.get("value")), str(valeur.get("decimals"))
    if len(nombre) > 17 or not nombre.removeprefix("-").isascii() or not nombre.removeprefix("-").isdecimal():
        return None
    if decimales not in "0123456789" or len(decimales) != 1:
        return None
    montant, reste = divmod(int(nombre) * 100, 10 ** int(decimales))
    return montant if reste == 0 and abs(montant) <= 2**63 - 1 else None


def _notes_informatiques_avec_paiement(notes: str | None, paiement: _PaiementBookingWubook | None) -> str | None:
    notes = _vide(notes)
    if paiement is None:
        return notes
    lignes = [notes] if notes is not None else []
    if paiement.paye_centimes is not None:
        lignes.append(f"Payé à Booking.com : {format_euros(paiement.paye_centimes)}")
    if paiement.a_encaisser_centimes is not None:
        lignes.append(f"À encaisser sur place : {format_euros(paiement.a_encaisser_centimes)}")
    return "\n".join(lignes) or None


def _montant_paye_wubook(reservation: WubookReservation) -> int | None:
    montant = _montant_en_centimes(reservation.rest.get("payment_gateway_fee"))
    return montant if montant is not None and montant > 0 else None


def _montant_en_centimes(valeur: object) -> int | None:
    if isinstance(valeur, bool) or not isinstance(valeur, (int, float, str)):
        return None
    try:
        montant = centimes(valeur)
    except (ArithmeticError, ValueError):
        return None
    return montant if abs(montant) <= 2**63 - 1 else None


def _enregistrer_reglement_ota(
    session: Session, reservation_id: int, user_id: int | None, montant: int, origine: str
) -> str | None:
    modes_ota = [mode for mode in modes_en_session(session) if mode.actif and mode.ota]
    if not modes_ota:
        return f"Aucun mode de paiement OTA actif. Le règlement {origine} reste à saisir."
    mode = modes_ota[0]
    session.add(Reglement(reservation_id=reservation_id, mode=mode.code, montant_centimes=montant))
    _journaliser(session, reservation_id, user_id, f"Règlement {mode.libelle} : {format_euros(montant)} ({origine})")
    if len(modes_ota) > 1:
        return f"Plusieurs modes de paiement sont cochés OTA. Le règlement a été enregistré avec « {mode.libelle} »."
    return None


def _nom_canal(reservation: WubookReservation) -> str | None:
    if reservation.id_channel != 0:
        return CANAUX_WUBOOK.get(reservation.id_channel, f"Canal {reservation.id_channel}")
    origine = reservation.ancillary.get("Origine")
    if isinstance(origine, dict):
        source = str(origine.get("Source") or "").strip()
        if source:
            return source
    fount = _fount_reservation(reservation)
    if fount is None:
        return None
    return FOUNTS_WUBOOK.get(fount.lower())


def _nom_client_wubook(reservation: WubookReservation) -> str | None:
    texte = " ".join(filter(None, (reservation.customer_name.strip(), reservation.customer_surname.strip())))
    return texte or None


def _noms_chambres_wubook(session: Session) -> dict[int, str]:
    noms: dict[int, str] = {}
    types_par_id: dict[int, str] = {}
    for type_chambre in session.exec(select(TypeChambre)):
        libelle = type_chambre.libelle.strip()
        if type_chambre.id is not None and libelle:
            types_par_id[type_chambre.id] = libelle
        if type_chambre.wubook_id is not None and libelle:
            noms[type_chambre.wubook_id] = libelle
    for virtuelle in session.exec(select(ChambreVirtuelle)):
        if virtuelle.wubook_id is not None:
            nom = virtuelle.nom_raccourci.strip() or types_par_id.get(virtuelle.type_chambre_id, "")
            if nom:
                noms[virtuelle.wubook_id] = nom
    return noms


def _ids_chambres_reservations(reservations: Iterable[WubookReservation]) -> set[int]:
    ids: set[int] = set()
    for reservation in reservations:
        if reservation.booked_rooms:
            ids.update(chambre.room_id for chambre in reservation.booked_rooms)
        else:
            ids.update(reservation.room_ids)
    return ids


def _noms_chambres_ancillary(reservations: Iterable[WubookReservation]) -> dict[int, str]:
    noms: dict[int, str] = {}
    for reservation in reservations:
        for chambre in reservation.booked_rooms:
            if chambre.room_id in noms:
                continue
            nom = str(chambre.ancillary.get("channel_room_name") or "").strip()
            if nom:
                noms[chambre.room_id] = nom
    return noms


def _resoudre_noms_chambres_distants(
    reservations: Iterable[WubookReservation],
    noms_locaux: dict[int, str],
) -> dict[int, str]:
    if _ids_chambres_reservations(reservations) <= noms_locaux.keys():
        return noms_locaux
    noms_distants = _lire_cache_chambres_wubook()
    if noms_distants is None:
        try:
            identifiants = identifiants_wubook_hotel()
        except ImportWubookImpossible:
            identifiants = None
        if identifiants is not None:
            recuperes = _recuperer_noms_chambres_wubook(*identifiants)
            if recuperes is not None:
                _ecrire_cache_chambres_wubook(recuperes)
                noms_distants = recuperes
            else:
                _ecrire_cache_chambres_wubook({}, ttl_secondes=_TTL_CACHE_ECHEC_CHAMBRES_SECONDES)
                noms_distants = {}
        else:
            noms_distants = {}
    return {**noms_distants, **noms_locaux}


def _resumer_chambres(
    reservation: WubookReservation,
    noms_chambres: dict[int, str],
    noms_ancillary: dict[int, str] | None = None,
) -> str:
    ancillary_par_id = noms_ancillary or {}
    if reservation.booked_rooms:
        noms = [
            noms_chambres.get(chambre.room_id)
            or str(chambre.ancillary.get("channel_room_name") or "").strip()
            or ancillary_par_id.get(chambre.room_id)
            or f"#{chambre.room_id}"
            for chambre in reservation.booked_rooms
        ]
    else:
        noms = [
            noms_chambres.get(identifiant) or ancillary_par_id.get(identifiant) or f"#{identifiant}"
            for identifiant in reservation.room_ids
        ]
    if not noms:
        return "—"
    comptes = Counter(noms)
    return ", ".join(f"{nombre}× {nom}" if nombre > 1 else nom for nom, nombre in comptes.items())


def _type_et_chambres_wubook(session: Session, wubook_room_id: int) -> tuple[TypeChambre | None, list[Chambre]]:
    virtuelle = session.exec(
        select(ChambreVirtuelle)
        .options(selectinload(ChambreVirtuelle.chambres), selectinload(ChambreVirtuelle.type_de_chambre))
        .where(ChambreVirtuelle.wubook_id == wubook_room_id)
    ).first()
    if virtuelle is not None:
        type_chambre, chambres = virtuelle.type_de_chambre, virtuelle.chambres
    else:
        type_chambre = session.exec(
            select(TypeChambre)
            .options(selectinload(TypeChambre.chambres))
            .where(TypeChambre.wubook_id == wubook_room_id)
        ).first()
        chambres = type_chambre.chambres if type_chambre is not None else []
    return type_chambre, sorted(chambres, key=lambda c: (c.position, c.nom, c.id or 0))


@dataclass(frozen=True)
class _PeriodeChambre:
    debut: date
    fin: date
    prix_nuit_centimes: int | None
    montant_centimes: int


def _periodes_chambre(reservation: WubookReservation, booked_room: BookedRoom) -> list[_PeriodeChambre]:
    if not booked_room.days:
        total_nuits = max(nuits(reservation.arrival, reservation.departure), 1)
        nb_chambres = max(len(reservation.booked_rooms), len(reservation.room_ids), 1)
        prix_nuit = round(reservation.amount * 100 / (total_nuits * nb_chambres))
        return [
            _PeriodeChambre(
                reservation.arrival, reservation.departure, prix_nuit, montant_ligne(prix_nuit, total_nuits)
            )
        ]

    jours = [(jour.day, round(jour.price * 100)) for jour in sorted(booked_room.days, key=lambda item: item.day)]
    if any(prix < 0 for _, prix in jours):
        raise ErreurImportInternet("WuBook indique un tarif négatif pour une nuit.")
    periodes: list[_PeriodeChambre] = []
    debut, montant = jours[0]
    fin = debut + timedelta(days=1)
    prix_nuit: int | None = montant
    for jour, prix in jours[1:]:
        if jour == fin:
            montant += prix
            if prix != prix_nuit:
                prix_nuit = None
        else:
            periodes.append(_PeriodeChambre(debut, fin, prix_nuit, montant))
            debut = jour
            montant = prix
            prix_nuit = prix
        fin = jour + timedelta(days=1)
    periodes.append(_PeriodeChambre(debut, fin, prix_nuit, montant))
    return periodes


def _occupation_chambre(
    reservation: WubookReservation,
    booked_room: BookedRoom,
    index: int,
    nb_chambres: int,
    rooms_occupancies: list[dict],
) -> tuple[int, int, bool]:
    anc = booked_room.ancillary
    if "guests_adults" in anc or "guests_children" in anc:
        adultes = int(anc.get("guests_adults") or 0)
        enfants = int(anc.get("guests_children") or 0)
        return max(adultes, 0), max(enfants, 0), False
    if nb_chambres == 1:
        adultes = reservation.adults
        if adultes is None and rooms_occupancies:
            adultes = int(rooms_occupancies[0].get("occupancy") or 1)
        return max(adultes if adultes is not None else 1, 0), max(reservation.children, 0), False
    occupancy = 1
    if index < len(rooms_occupancies) and isinstance(rooms_occupancies[index], dict):
        occupancy = int(rooms_occupancies[index].get("occupancy") or 1)
    return max(occupancy, 0), 0, reservation.children > 0


def _construire_lignes_sejours(
    session: Session,
    reservation: WubookReservation,
    produit_petit_dejeuner: tuple[str, int],
    *,
    ancienne: Reservation | None = None,
) -> tuple[list[dict], bool]:
    if reservation.booked_rooms:
        chambres_reservees = list(reservation.booked_rooms)
    else:
        chambres_reservees = [BookedRoom(room_id=room_id) for room_id in reservation.room_ids]

    raw_occupancies = reservation.rest.get("rooms_occupancies")
    rooms_occupancies = (
        [item for item in raw_occupancies if isinstance(item, dict)] if isinstance(raw_occupancies, list) else []
    )

    occupant_principal = (_nom_client_wubook(reservation) or "").lower()
    occupations_locales: dict[int, list[_PeriodeChambre]] = {}
    lignes: list[dict] = []
    alerte_repartition = False
    prochain_id = -1
    chambres_precedentes = chambres_du_sejour(ancienne.sejours) if ancienne is not None else {}

    for index, booked_room in enumerate(chambres_reservees):
        periodes = _periodes_chambre(reservation, booked_room)
        adultes, enfants, manque_repartition = _occupation_chambre(
            reservation, booked_room, index, len(chambres_reservees), rooms_occupancies
        )
        alerte_repartition = alerte_repartition or manque_repartition

        guest_name = str(booked_room.ancillary.get("guest_name") or "").strip() or None
        if guest_name and guest_name.lower() == occupant_principal:
            guest_name = None

        type_chambre, candidates = _type_et_chambres_wubook(session, booked_room.room_id)
        chambre_choisie: Chambre | None = None
        for candidate in sorted(candidates, key=lambda chambre: chambre.id not in chambres_precedentes):
            if candidate.id is None:
                continue
            deja_attribuees = occupations_locales.get(candidate.id, ())
            if any(
                not chambre_libre(
                    session,
                    candidate.id,
                    periode.debut,
                    periode.fin,
                    reservation_exclue_id=ancienne.id if ancienne is not None else None,
                )
                or any(
                    periodes_se_chevauchent(periode.debut, periode.fin, autre.debut, autre.fin)
                    for autre in deja_attribuees
                )
                for periode in periodes
            ):
                continue
            chambre_choisie = candidate
            break

        if chambre_choisie is not None and chambre_choisie.id is not None:
            occupations_locales.setdefault(chambre_choisie.id, []).extend(periodes)
            chambre_id = chambre_choisie.id
            chambre_nom = chambre_choisie.nom
            manquante = False
        else:
            chambre_id = None
            chambre_nom = "À choisir"
            manquante = True

        nuits_avec_petit_dejeuner = (
            frozenset(jour.day for jour in booked_room.days if _code_pension(jour).lower() == "bb")
            if reservation.id_channel == _CANAL_BOOKING
            else frozenset()
        )
        for periode in periodes:
            debut, fin = periode.debut, periode.fin
            nb_nuits = nuits(debut, fin)
            prix_nuit = periode.prix_nuit_centimes
            ligne = {
                "id": prochain_id,
                "chambre_id": chambre_id,
                "chambre_nom": chambre_nom,
                "type_chambre_id": type_chambre.id if type_chambre is not None else None,
                "type_chambre": type_chambre.libelle if type_chambre is not None else None,
                "chambre_manquante": manquante,
                "date_debut": debut,
                "date_fin": fin,
                "nuits": nb_nuits,
                "prix_nuit_centimes": prix_nuit if prix_nuit is not None else 0,
                "montant_total_centimes": periode.montant_centimes if prix_nuit is None else None,
                "adultes": adultes,
                "enfants": enfants,
                "nom_client": guest_name,
                "etiquettes": [],
                "taxe": estimer_taxe_sejour_en_session(session, debut, fin, adultes, enfants),
                "montant": periode.montant_centimes,
            }
            dates = frozenset(jour for jour in nuits_avec_petit_dejeuner if debut <= jour < fin)
            if dates:
                ligne["pension_booking"] = _PetitDejeunerInclus(index, dates, produit_petit_dejeuner)
            lignes.append(ligne)
            prochain_id -= 1

    if ancienne is not None:
        anciennes_lignes = sorted(ancienne.sejours, key=lambda sejour: (sejour.date_debut, sejour.id or 0))
        for ancienne_ligne, ligne in zip(anciennes_lignes, lignes, strict=False):
            ligne["etiquettes"] = etiquettes_triees(ancienne_ligne.etiquettes)

    return lignes, alerte_repartition


def actualiser_petits_dejeuners_inclus(sejours: list[dict], consommations: list[dict]) -> list[dict]:
    """Rattache les nuits réservées aux chambres et occupations du brouillon."""
    lignes = [ligne for ligne in consommations if not ligne.get("petit_dejeuner_inclus")]
    groupes: dict[tuple[int, int | None, int, tuple[str, int]], set[date]] = {}
    for sejour in sejours:
        pension = sejour.get("pension_booking")
        if pension is None:
            continue
        nombre = sejour["adultes"] + sejour["enfants"]
        dates = {jour for jour in pension.nuits if sejour["date_debut"] <= jour < sejour["date_fin"]}
        if nombre > 0 and dates:
            cle = (pension.index_chambre, sejour["chambre_id"], nombre, pension.produit)
            groupes.setdefault(cle, set()).update(dates)

    if not groupes:
        return lignes

    prochain_id = min((ligne["id"] for ligne in lignes), default=0) - 1
    maintenant = datetime.now(UTC)
    for (_, chambre_id, nombre, (libelle, taux_tva)), dates in groupes.items():
        lignes.append(
            {
                "id": prochain_id,
                "date": maintenant,
                "libelle": libelle,
                "chambre_id": chambre_id,
                "quantite_par_jour": nombre,
                "quantite": nombre * len(dates),
                "dates": sorted(dates),
                "prix_unitaire_centimes": 0,
                "taux_tva_pour_mille": taux_tva,
                "montant": 0,
                "petit_dejeuner_inclus": True,
                "importee_wubook": True,
            }
        )
        prochain_id -= 1
    return lignes


def _construire_consommations(
    reservation: WubookReservation,
    total_sejours_centimes: int,
    sejours: list[dict],
    produits_par_nom: dict[str, Produit],
    produits_par_addon: dict[int, Produit],
) -> tuple[list[dict], int]:
    maintenant = datetime.now(UTC)
    consommations: list[dict] = []
    prochain_id = -1

    if reservation.id_channel == 0:
        addons = reservation.rest.get("addons_list")
        nuits_totales = max(nuits(reservation.arrival, reservation.departure), 1)
        chambre_recurrente, dates_recurrentes = _chambre_et_dates_recurrentes(sejours)
        if isinstance(addons, list):
            for addon in addons:
                if not isinstance(addon, dict) or addon.get("price") is None:
                    continue
                total_centimes = round(float(addon["price"]) * 100)
                quantite_wubook = max(int(addon.get("number") or 1), 1)
                libelle, taux_tva, recurrent, par_jour = _resoudre_addon(addon, produits_par_nom, produits_par_addon)
                qte_demandee = quantite_wubook * nuits_totales if par_jour else quantite_wubook
                if total_centimes % qte_demandee == 0:
                    quantite = qte_demandee
                    pu = total_centimes // qte_demandee
                else:
                    quantite = 1
                    pu = total_centimes
                ligne = {
                    "id": prochain_id,
                    "date": maintenant,
                    "libelle": libelle,
                    "quantite": quantite,
                    "prix_unitaire_centimes": pu,
                    "taux_tva_pour_mille": taux_tva,
                    "montant": quantite * pu,
                    "importee_wubook": True,
                }
                if recurrent and dates_recurrentes:
                    # WuBook fournit le total du séjour. Préserver ce montant lors de la répartition.
                    nb_nuits_dates = len(dates_recurrentes)
                    if quantite % nb_nuits_dates == 0:
                        quantite_jour = quantite // nb_nuits_dates
                        dates = list(dates_recurrentes)
                    else:
                        quantite_jour = quantite
                        dates = [dates_recurrentes[0]]
                    ligne.update(chambre_id=chambre_recurrente, quantite_par_jour=quantite_jour, dates=dates)
                consommations.append(ligne)
                prochain_id -= 1

    montant_cible = round(reservation.amount * 100)
    total_extras = sum(conso["montant"] for conso in consommations)
    ecart = montant_cible - (total_sejours_centimes + total_extras)
    if ecart != 0:
        produit_discount = produits_par_nom.get(NOM_PRODUIT_DISCOUNT.lower())
        taux_discount = produit_discount.taux_tva_pour_mille if produit_discount is not None else TAUX_TVA_DEFAUT
        consommations.append(
            {
                "id": prochain_id,
                "date": maintenant,
                "libelle": produit_discount.nom if produit_discount is not None else NOM_PRODUIT_DISCOUNT,
                "quantite": 1,
                "prix_unitaire_centimes": ecart,
                "taux_tva_pour_mille": taux_discount,
                "montant": ecart,
                "importee_wubook": True,
            }
        )

    return consommations, ecart


def _identifiant_addon_wubook(valeur: object) -> int | None:
    if isinstance(valeur, bool):
        return None
    if isinstance(valeur, int):
        return valeur if valeur > 0 else None
    if isinstance(valeur, str):
        texte = valeur.strip()
        if texte.isascii() and texte.isdecimal():
            entier = int(texte)
            return entier if entier > 0 else None
    return None


def _chambre_et_dates_recurrentes(sejours: list[dict]) -> tuple[int | None, list[date]]:
    chambre_id = next(iter(chambres_du_sejour(sejours)), None)
    if chambre_id is not None:
        return chambre_id, sorted(jours_par_chambre(sejours).get(chambre_id, set()))
    if not sejours:
        return None, []
    premier = min(sejours, key=lambda ligne: ligne["date_debut"])
    return None, jours_du_sejour(premier)


def _resoudre_addon(
    addon: dict, produits_par_nom: dict[str, Produit], produits_par_addon: dict[int, Produit]
) -> tuple[str, int, bool, bool]:
    nom_defaut = str(addon.get("name") or "Supplément").strip() or "Supplément"
    taux_defaut = TAUX_TVA_DEFAUT
    addon_id = _identifiant_addon_wubook(addon.get("id"))
    if addon_id is not None:
        produit = produits_par_addon.get(addon_id)
        if produit is not None:
            return (
                produit.nom,
                produit.taux_tva_pour_mille,
                bool(produit.recurrent),
                bool(produit.wubook_quantite_par_jour),
            )
    produit = produits_par_nom.get(nom_defaut.lower())
    par_jour = bool(addon.get("perday"))
    if produit is not None:
        return produit.nom, produit.taux_tva_pour_mille, bool(produit.recurrent), par_jour
    return nom_defaut, taux_defaut, False, par_jour


def _code_pension(jour: BookedDay) -> str:
    code = getattr(jour, "board_code", None) or jour.ancillary.get("board_code")
    return code.strip() if isinstance(code, str) else ""


def _heure_check_in_wubook(reservation: WubookReservation) -> str | None:
    heure = reservation.arrival_hour.strip()
    if not heure or heure == "--":
        return None
    try:
        return normaliser_heure(heure)
    except FicheInvalide:
        return None


def _construire_notes(reservation: WubookReservation, partenaire: str | None) -> str | None:
    lignes: list[str] = []
    if reservation.channel_reservation_code:
        lignes.append(
            f"{partenaire} : {reservation.channel_reservation_code}"
            if partenaire
            else reservation.channel_reservation_code
        )
    heure = reservation.arrival_hour.strip()
    if heure and heure != "--" and _heure_check_in_wubook(reservation) is None:
        lignes.append(f"Arrivée prévue : {heure}")

    adresse_morceaux = [
        morceau
        for morceau in (
            reservation.customer_address.strip(),
            " ".join(filter(None, (reservation.customer_zip.strip(), reservation.customer_city.strip()))),
        )
        if morceau
    ]
    if adresse_morceaux:
        lignes.append(f"Adresse : {', '.join(adresse_morceaux)}")
    pays = reservation.customer_country.strip()
    if pays and pays != "--":
        lignes.append(f"Pays : {pays}")

    infos_tarif: list[str] = []
    pdj_inclus = False
    for booked_room in reservation.booked_rooms:
        nom_chambre = str(booked_room.ancillary.get("channel_room_name") or "").strip()
        if nom_chambre and nom_chambre not in infos_tarif:
            infos_tarif.append(nom_chambre)
        ages = booked_room.ancillary.get("occupancy_children")
        if isinstance(ages, list) and ages:
            detail_ages = ", ".join(
                f"{item.get('count', 1)}× {item.get('age')} ans"
                for item in ages
                if isinstance(item, dict) and item.get("age") is not None
            )
            if detail_ages:
                infos_tarif.append(f"Enfants : {detail_ages}")
        for day in booked_room.days:
            if _code_pension(day).lower() == "bb":
                pdj_inclus = True
            rate_name = str(day.ancillary.get("channel_rate_name") or "").strip()
            if rate_name:
                lower = rate_name.lower()
                if any(mot in lower for mot in ("pdj", "petit-déjeuner", "petit-dejeuner", "breakfast", "nr")):
                    if rate_name not in infos_tarif:
                        infos_tarif.append(rate_name)
    if pdj_inclus and not any(
        "petit" in info.lower() or "breakfast" in info.lower() or "pdj" in info.lower() for info in infos_tarif
    ):
        infos_tarif.append("Petit-déjeuner inclus")
    lignes.extend(infos_tarif)

    paiement = _montant_paye_wubook(reservation)
    if paiement is not None:
        montant = (
            format_euros(paiement)
            if reservation.currency == "EUR"
            else f"{reservation.rest['payment_gateway_fee']} ({reservation.currency or 'devise non renseignée'})"
        )
        lignes.append(f"Payé en ligne : {montant}")

    remarques = reservation.customer_notes.strip()
    if remarques:
        if lignes:
            lignes.append("")
        lignes.append(remarques)

    return "\n".join(lignes) or None


def _construire_notes_informatiques(
    reservation: WubookReservation,
    ecart_centimes: int,
    *,
    alerte_repartition: bool,
    noms_chambres: dict[int, str] | None = None,
) -> str | None:
    lignes: list[str] = []
    if reservation.received_at is not None:
        lignes.append(f"Reçue le : {reservation.received_at:%d/%m/%Y %H:%M:%S}")
    lignes.append(f"Dates WuBook : {reservation.arrival:%d/%m/%Y} → {reservation.departure:%d/%m/%Y}")
    if (fount := _fount_reservation(reservation)) is not None:
        libelle_fount = FOUNTS_WUBOOK.get(fount.lower())
        lignes.append(f"Fount WuBook : {libelle_fount} ({fount})" if libelle_fount else f"Fount WuBook : {fount}")
    montant = f"Montant WuBook (hors taxe de séjour) : {format_euros(round(reservation.amount * 100))}"
    if reservation.orig_amount is not None and round(reservation.orig_amount * 100) != round(reservation.amount * 100):
        montant += f" (origine : {format_euros(round(reservation.orig_amount * 100))})"
    lignes.append(montant)

    if reservation.rest.get("forced_price"):
        lignes.append("Prix forcé (forced_price=1)")
    discount = reservation.rest.get("discount")
    if isinstance(discount, dict) and discount:
        lignes.append(
            f"Remise WuBook : {discount.get('name') or discount.get('code') or 'Remise'} ({discount.get('value')})"
        )
    special_offer = reservation.rest.get("special_offer")
    if isinstance(special_offer, dict) and special_offer:
        lignes.append(f"Offre spéciale : {special_offer.get('name', '')} (-{special_offer.get('discount', 0)} €)")
    if ecart_centimes != 0:
        lignes.append(f"Écart compensé par Discount : {format_euros(ecart_centimes)}")
    if alerte_repartition:
        lignes.append("Multi-chambres avec enfants : vérifier la répartition adultes/enfants par séjour")

    noms_par_id = noms_chambres or {}
    for index, booked_room in enumerate(reservation.booked_rooms, start=1):
        nom_chambre = (
            noms_par_id.get(booked_room.room_id)
            or str(booked_room.ancillary.get("channel_room_name") or "").strip()
        )
        entete_chambre = (
            f"Chambre #{index} : {nom_chambre} (room_id={booked_room.room_id})"
            if nom_chambre
            else f"Chambre #{index} (room_id={booked_room.room_id})"
        )
        morceaux = [entete_chambre]
        rate_ids = sorted({day.rate_id for day in booked_room.days})
        if rate_ids:
            morceaux.append(f"rate_id={','.join(map(str, rate_ids))}")
        boards = sorted({code for day in booked_room.days if (code := _code_pension(day))})
        if boards:
            morceaux.append(f"board={','.join(boards)}")
        anc = booked_room.ancillary
        for cle in ("channel_room_id", "channel_roomreservation_id"):
            if anc.get(cle):
                morceaux.append(f"{cle}={anc[cle]}")
        rate_names = sorted(
            {
                str(day.ancillary["channel_rate_name"])
                for day in booked_room.days
                if day.ancillary.get("channel_rate_name")
            }
        )
        if rate_names:
            morceaux.append(f"tarif={' / '.join(rate_names)}")
        derived = sorted(
            {
                str(day.ancillary.get("booked_derived_rate") or day.ancillary.get("promoName"))
                for day in booked_room.days
                if day.ancillary.get("booked_derived_rate") or day.ancillary.get("promoName")
            }
        )
        if derived:
            morceaux.append(f"promo={' / '.join(derived)}")
        if "tax_inclusive" in anc:
            morceaux.append(f"tax_inclusive={anc['tax_inclusive']}")
        if anc.get("taxes"):
            morceaux.append(f"taxes={anc['taxes']}")
        extra = anc.get("extracomponents")
        if isinstance(extra, list) and extra:
            details_extra = ", ".join(
                f"{item.get('description')}: {item.get('amount')}" for item in extra if isinstance(item, dict)
            )
            if details_extra:
                morceaux.append(f"taxes_ota=[{details_extra}]")
        lignes.append(" · ".join(morceaux))

    return "\n".join(lignes) or None
