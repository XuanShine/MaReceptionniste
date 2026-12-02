import logging
import math
import os
import threading
from collections import Counter, defaultdict
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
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
from pydantic import ValidationError
from sqlalchemy.orm import selectinload
from sqlmodel import Session, select

from ma_receptionniste.consommation_recurrente import chambres_du_sejour
from ma_receptionniste.db import get_session
from ma_receptionniste.disponibilites_wubook import signaler_modification_disponibilites
from ma_receptionniste.facturation import (
    TAUX_TVA_DEFAUT,
    Totaux,
    format_euros,
    montant_ligne,
    nuits,
    taxe_sejour,
)
from ma_receptionniste.models import (
    Chambre,
    ChambreVirtuelle,
    Client,
    Consommation,
    Produit,
    Reservation,
    ReservationInternetIgnoree,
    Sejour,
    StatutReservation,
    TypeChambre,
)
from ma_receptionniste.saisie import (
    CHAMPS_CLIENT,
    CHAMPS_FICHE,
    NOM_PRODUIT_DISCOUNT,
    FicheInvalide,
    _journaliser,
    _valeur_fiche,
    _vide,
    initialiser_consommations_recurrentes,
)
from ma_receptionniste.sejours import (
    INCHANGE,
    chambre_libre,
    enregistrer_sejour,
    periodes_se_chevauchent,
)
from ma_receptionniste.wubook import ImportWubookImpossible

_FENETRE_JOURS = 60
HORIZON_JOURS_DEFAUT = 365
_LOGGER = logging.getLogger(__name__)

CANAUX_WUBOOK = {
    0: "Direct",
    1: "Expedia",
    2: "Booking.com",
    43: "Airbnb",
}

ADDONS_WUBOOK_PRODUITS: dict[int, tuple[str, int]] = {
    25344: ("Petit-Déjeuner", 100),
    31344: ("Parking", 200),
    25635: ("Animal", 100),
    31373: ("Plateau d'accueil", 100),
    31371: ("Mini-Frigo", 200),
    31370: ("Lit Bébé", 100),
}


class ErreurImportInternet(ValueError):
    """Une réservation Internet ne peut pas être enregistrée en base."""


class StatutReservationInternet(StrEnum):
    nouvelle = "nouvelle"
    modification = "modification"
    annulation = "annulation"


STATUT_RESERVATION_INTERNET: dict[StatutReservationInternet, tuple[str, str]] = {
    StatutReservationInternet.nouvelle: ("Nouvelle réservation", "ardoise"),
    StatutReservationInternet.modification: ("Modification", "warning"),
    StatutReservationInternet.annulation: ("Annulation", "negative"),
}

_VERROU_CACHE = threading.Lock()
_cache_reservations: dict[int, WubookReservation] = {}
_telecharge_le: datetime | None = None
_telecharge_complet_le: datetime | None = None

INTERVALLE_TELECHARGEMENT_COMPLET_DEFAUT = 10_800.0  # 3 heures


def vider_cache_reservations_internet() -> None:
    global _telecharge_le, _telecharge_complet_le
    with _VERROU_CACHE:
        _cache_reservations.clear()
        _telecharge_le = None
        _telecharge_complet_le = None


def obtenir_reservation_internet(rcode: int) -> WubookReservation | None:
    with _VERROU_CACHE:
        return _cache_reservations.get(rcode)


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


def _assainir_fount(valeur: object) -> int | None:
    if valeur is None or isinstance(valeur, bool):
        return None
    if isinstance(valeur, int):
        return valeur if valeur >= 0 else None
    if isinstance(valeur, str):
        brut = valeur.strip()
        return int(brut) if brut.isascii() and brut.isdigit() else None
    return None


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
        if method in ("fetch_bookings", "fetch_deleted_bookings") and isinstance(payload, list):
            return [_assainir_payload_wubook(item) for item in payload]
        return payload


def telecharger_reservations_wubook(
    *,
    aujourd_hui: date | None = None,
    horizon_jours: int = HORIZON_JOURS_DEFAUT,
) -> int:
    global _telecharge_le, _telecharge_complet_le
    token = os.environ.get("WUBOOK_TOKEN")
    lcode = os.environ.get("WUBOOK_LCODE")
    if not token or not lcode:
        raise ImportWubookImpossible("Configurez WUBOOK_TOKEN et WUBOOK_LCODE avant le téléchargement")

    reference = aujourd_hui or date.today()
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
            f"Impossible de télécharger les réservations Wubook ({detail}). Le cache précédent est conservé."
        ) from erreur
    finally:
        try:
            client.server("close")()
        except Exception:
            pass

    maintenant = datetime.now(UTC)
    with _VERROU_CACHE:
        _cache_reservations.clear()
        _cache_reservations.update(nouvelles)
        _telecharge_le = maintenant
        _telecharge_complet_le = maintenant
    return len(nouvelles)


def rafraichir_reservations_wubook_incremental(
    *,
    aujourd_hui: date | None = None,
    horizon_jours: int = HORIZON_JOURS_DEFAUT,
    intervalle_complet_secondes: float = INTERVALLE_TELECHARGEMENT_COMPLET_DEFAUT,
    age_min_secondes: float = 0.0,
) -> int:
    """Met à jour le cache des réservations WuBook en économisant le quota ``fetch_bookings``.

    Effectue un téléchargement complet si le cache est vide ou plus ancien que
    ``intervalle_complet_secondes`` (3 h par défaut) ; sinon interroge uniquement
    les créations et annulations depuis la veille (1 appel ``fetch_bookings`` +
    1 appel ``fetch_deleted_bookings``) et les fusionne dans le cache.
    """
    global _telecharge_le
    maintenant = datetime.now(UTC)
    with _VERROU_CACHE:
        telecharge_le = _telecharge_le
        complet_le = _telecharge_complet_le

    if (
        age_min_secondes > 0
        and telecharge_le is not None
        and (maintenant - telecharge_le).total_seconds() < age_min_secondes
    ):
        return 0

    besoin_complet = complet_le is None or (maintenant - complet_le).total_seconds() >= intervalle_complet_secondes
    if besoin_complet:
        return telecharger_reservations_wubook(aujourd_hui=aujourd_hui, horizon_jours=horizon_jours)

    token = os.environ.get("WUBOOK_TOKEN")
    lcode = os.environ.get("WUBOOK_LCODE")
    if not token or not lcode:
        raise ImportWubookImpossible("Configurez WUBOOK_TOKEN et WUBOOK_LCODE avant le téléchargement")

    reference = aujourd_hui or date.today()
    veille = reference - timedelta(days=1)
    client = _ClientWubook()
    client.token = token
    client.lcode = lcode
    collectees: dict[int, WubookReservation] = {}
    try:
        _recuperer_tranche_axe(client, veille, reference, collectees, axis="created")
        _recuperer_tranche_supprimees(client, veille, reference, collectees)
    except (OSError, XmlRpcError, ConnectionError, ValidationError, ValueError) as erreur:
        _LOGGER.exception("Échec du rafraîchissement incrémental des réservations WuBook")
        detail = _resumer_erreur_wubook(erreur, secret=token)
        raise ImportWubookImpossible(
            f"Impossible de télécharger les réservations Wubook ({detail}). Le cache précédent est conservé."
        ) from erreur
    finally:
        try:
            client.server("close")()
        except Exception:
            pass

    with _VERROU_CACHE:
        _cache_reservations.update(collectees)
        _telecharge_le = datetime.now(UTC)
    return len(collectees)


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
    _recuperer_tranche_axe(client, debut, fin, collectees, axis="arrival")


def _recuperer_tranche_axe(
    client: FetchingReservations,
    debut: date,
    fin: date,
    collectees: dict[int, WubookReservation],
    *,
    axis: str,
) -> None:
    lot = client.fetch_bookings(debut, fin, axis=axis)
    if lot.overflow and debut < fin:
        milieu = debut + timedelta(days=(fin - debut).days // 2)
        _recuperer_tranche_axe(client, debut, milieu, collectees, axis=axis)
        _recuperer_tranche_axe(client, milieu + timedelta(days=1), fin, collectees, axis=axis)
        return
    for reservation in lot.reservations:
        collectees[reservation.code] = reservation


def _recuperer_tranche_supprimees(
    client: FetchingReservations,
    debut: date,
    fin: date,
    collectees: dict[int, WubookReservation],
) -> None:
    lot = client.fetch_deleted_bookings(debut, fin)
    if lot.overflow and debut < fin:
        milieu = debut + timedelta(days=(fin - debut).days // 2)
        _recuperer_tranche_supprimees(client, debut, milieu, collectees)
        _recuperer_tranche_supprimees(client, milieu + timedelta(days=1), fin, collectees)
        return
    for reservation in lot.reservations:
        collectees[reservation.code] = reservation


def _plages_chambres_reservation_wubook(reservation: WubookReservation) -> list[tuple[int, date, date]]:
    if reservation.booked_rooms:
        plages: list[tuple[int, date, date]] = []
        for booked_room in reservation.booked_rooms:
            if booked_room.days:
                for jour in booked_room.days:
                    plages.append((booked_room.room_id, jour.day, jour.day + timedelta(days=1)))
            else:
                plages.append((booked_room.room_id, reservation.arrival, reservation.departure))
        return plages
    return [(room_id, reservation.arrival, reservation.departure) for room_id in reservation.room_ids]


def ajustements_disponibilites_reservations_internet(
    debut: date,
    fin: date,
    *,
    aujourd_hui: date | None = None,
) -> tuple[dict[tuple[int, date], int], int, bool]:
    """Calcule l'ajustement par ``(type_wubook_id, jour)`` dû aux réservations Internet en attente.

    - Nouvelle en attente : ``-1`` par chambre et par nuit (mappée sur le type parent si virtuelle).
    - Modification en attente : libère l'ancienne réservation locale (``+1``) puis déduit la nouvelle (``-1``).
    - Annulation en attente d'une réservation active en base : libère ses séjours locaux (``+1``).
    """
    with _VERROU_CACHE:
        en_cache = list(_cache_reservations.values())
        telecharge_le = _telecharge_le

    veille = (aujourd_hui or date.today()) - timedelta(days=1)
    remplaces = {
        reservation.modification.replaces for reservation in en_cache if reservation.modification.replaces is not None
    }

    with get_session() as session:
        en_base: dict[int, tuple[int, StatutReservation]] = {
            rcode: (res_id, StatutReservation(str(statut)))
            for res_id, rcode, statut in session.exec(
                select(Reservation.id, Reservation.rcode, Reservation.statut).where(Reservation.rcode.is_not(None))
            )
            if res_id is not None and rcode is not None
        }
        ignorees = {
            (rcode, statut)
            for rcode, statut in session.exec(
                select(ReservationInternetIgnoree.rcode, ReservationInternetIgnoree.statut)
            )
        }
        type_wubook_par_id: dict[int, int] = {}
        parent_wubook_id: dict[int, int] = {}
        for type_chambre in session.exec(select(TypeChambre)):
            if type_chambre.id is not None and type_chambre.wubook_id is not None:
                type_wubook_par_id[type_chambre.id] = type_chambre.wubook_id
                parent_wubook_id[type_chambre.wubook_id] = type_chambre.wubook_id
        for virtuelle in session.exec(select(ChambreVirtuelle)):
            if virtuelle.wubook_id is not None:
                parent_wid = type_wubook_par_id.get(virtuelle.type_chambre_id)
                if parent_wid is not None:
                    parent_wubook_id[virtuelle.wubook_id] = parent_wid

        ids_a_liberer: set[int] = set()
        for reservation in en_cache:
            if reservation.arrival < veille or reservation.code in remplaces:
                continue
            statut = classer_reservation_wubook(reservation)
            if statut is None:
                continue
            info_locale = en_base.get(reservation.code)
            statut_local = info_locale[1] if info_locale is not None else None
            if not _est_en_attente(statut, statut_local) or (reservation.code, statut.value) in ignorees:
                continue
            if statut == StatutReservationInternet.annulation and info_locale is not None:
                ids_a_liberer.add(info_locale[0])
            elif statut == StatutReservationInternet.modification and reservation.modification.replaces is not None:
                ancien = en_base.get(reservation.modification.replaces)
                if ancien is not None and ancien[1] != StatutReservation.annulee:
                    ids_a_liberer.add(ancien[0])

        sejours_par_reservation: dict[int, list[tuple[int, date, date]]] = defaultdict(list)
        if ids_a_liberer:
            lignes_sejours = session.exec(
                select(Sejour.reservation_id, Chambre.type_chambre_id, Sejour.date_debut, Sejour.date_fin)
                .join(Chambre, Chambre.id == Sejour.chambre_id)
                .where(Sejour.reservation_id.in_(ids_a_liberer))
                .where(Sejour.date_debut < fin)
                .where(Sejour.date_fin > debut)
            ).all()
            for res_id, type_id, d1, d2 in lignes_sejours:
                if type_id is not None and type_id in type_wubook_par_id:
                    sejours_par_reservation[res_id].append((type_wubook_par_id[type_id], d1, d2))

    ajustements: dict[tuple[int, date], int] = defaultdict(int)
    nb_en_attente = 0

    def _appliquer(type_wid: int, d1: date, d2: date, delta: int) -> bool:
        if not (d1 < fin and d2 > debut):
            return False
        jour = max(d1, debut)
        borne = min(d2, fin)
        while jour < borne:
            ajustements[(type_wid, jour)] += delta
            jour += timedelta(days=1)
        return True

    for reservation in en_cache:
        if reservation.arrival < veille or reservation.code in remplaces:
            continue
        statut = classer_reservation_wubook(reservation)
        if statut is None:
            continue
        info_locale = en_base.get(reservation.code)
        statut_local = info_locale[1] if info_locale is not None else None
        if not _est_en_attente(statut, statut_local) or (reservation.code, statut.value) in ignorees:
            continue

        touche_periode = False
        if statut == StatutReservationInternet.annulation:
            if info_locale is not None:
                for type_wid, d1, d2 in sejours_par_reservation.get(info_locale[0], ()):
                    touche_periode = _appliquer(type_wid, d1, d2, +1) or touche_periode
            elif reservation.arrival < fin and reservation.departure > debut:
                touche_periode = True
        else:
            if statut == StatutReservationInternet.modification and reservation.modification.replaces is not None:
                ancien = en_base.get(reservation.modification.replaces)
                if ancien is not None and ancien[1] != StatutReservation.annulee:
                    for type_wid, d1, d2 in sejours_par_reservation.get(ancien[0], ()):
                        touche_periode = _appliquer(type_wid, d1, d2, +1) or touche_periode
            for room_id, d1, d2 in _plages_chambres_reservation_wubook(reservation):
                type_wid = parent_wubook_id.get(room_id)
                if type_wid is not None:
                    touche_periode = _appliquer(type_wid, d1, d2, -1) or touche_periode
                elif d1 < fin and d2 > debut:
                    touche_periode = True

        if touche_periode:
            nb_en_attente += 1

    return {cle: val for cle, val in ajustements.items() if val != 0}, nb_en_attente, telecharge_le is None


def _est_en_attente(statut: StatutReservationInternet, statut_local: StatutReservation | None) -> bool:
    if statut == StatutReservationInternet.annulation:
        return statut_local != StatutReservation.annulee
    return statut_local is None


def definir_reservation_internet_ignoree(rcode: int, statut: StatutReservationInternet, *, ignoree: bool) -> None:
    reservation = obtenir_reservation_internet(rcode)
    if (
        reservation is None
        or reservation.arrival < date.today() - timedelta(days=1)
        or classer_reservation_wubook(reservation) != statut
    ):
        raise ErreurImportInternet("Cette réservation WuBook n'est plus disponible dans la liste")

    with get_session() as session:
        session.connection().exec_driver_sql("BEGIN IMMEDIATE")
        statut_local = session.exec(select(Reservation.statut).where(Reservation.rcode == rcode)).first()
        if not _est_en_attente(statut, statut_local):
            raise ErreurImportInternet("Cet événement WuBook a déjà été traité dans le planning")

        marque = session.get(ReservationInternetIgnoree, (rcode, statut.value))
        if ignoree and marque is None:
            session.add(ReservationInternetIgnoree(rcode=rcode, statut=statut.value))
        elif not ignoree and marque is not None:
            session.delete(marque)
        session.commit()


def lister_reservations_internet(
    *, aujourd_hui: date | None = None, afficher_ignorees: bool = False
) -> tuple[list[dict], datetime | None]:
    with _VERROU_CACHE:
        en_cache = list(_cache_reservations.values())
        telecharge_le = _telecharge_le

    veille = (aujourd_hui or date.today()) - timedelta(days=1)
    with get_session() as session:
        en_base = {
            rcode: StatutReservation(str(statut))
            for rcode, statut in session.exec(
                select(Reservation.rcode, Reservation.statut).where(Reservation.rcode.is_not(None))
            )
            if rcode is not None
        }
        noms_chambres = _noms_chambres_wubook(session)
        ignorees = {
            (rcode, statut)
            for rcode, statut in session.exec(
                select(ReservationInternetIgnoree.rcode, ReservationInternetIgnoree.statut)
            )
        }

    lignes: list[dict] = []
    for reservation in en_cache:
        if reservation.arrival < veille:
            continue
        statut = classer_reservation_wubook(reservation)
        if statut is None or not _est_en_attente(statut, en_base.get(reservation.code)):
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
                "canal": _nom_canal(reservation.id_channel),
                "chambres": _resumer_chambres(reservation, noms_chambres),
                "date_debut": reservation.arrival,
                "date_fin": reservation.departure,
                "nuits": max((reservation.departure - reservation.arrival).days, 0),
                "montant_centimes": round(reservation.amount * 100),
                "date_reception": reservation.received_at,
            }
        )

    lignes.sort(key=lambda ligne: (ligne["date_debut"], -ligne["rcode"]))
    return lignes, telecharge_le


def preparer_brouillon_internet(rcode: int) -> dict | None:
    reservation = obtenir_reservation_internet(rcode)
    if reservation is None:
        return None
    with get_session() as session:
        existante = session.exec(select(Reservation).where(Reservation.rcode == rcode)).first()
        if existante is not None:
            return {"deja_importee_id": existante.id}
        if classer_reservation_wubook(reservation) != StatutReservationInternet.nouvelle:
            return None
        if session.get(ReservationInternetIgnoree, (rcode, StatutReservationInternet.nouvelle.value)) is not None:
            return None

        lignes, alerte_repartition = _construire_lignes_sejours(session, reservation)
        total_sejours = sum(ligne["montant"] for ligne in lignes)
        consommations, ecart_centimes = _construire_consommations(session, reservation, total_sejours)

    partenaire = _nom_canal(reservation.id_channel)
    nom_occupant = _nom_client_wubook(reservation)
    notes = _construire_notes(reservation, partenaire)
    notes_informatiques = _construire_notes_informatiques(
        reservation, ecart_centimes, alerte_repartition=alerte_repartition
    )
    debut = min((ligne["date_debut"] for ligne in lignes), default=None)
    fin = max((ligne["date_fin"] for ligne in lignes), default=None)
    hebergement = total_sejours
    taxe_totale = sum(ligne["taxe"] for ligne in lignes)
    total_conso = sum(conso["montant"] for conso in consommations)
    total = hebergement + taxe_totale + total_conso
    return {
        "id": None,
        "rcode": reservation.code,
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


def enregistrer_reservation_internet(
    rcode: int,
    user_id: int | None,
    valeurs: dict,
    client_id: int | None,
    sejours: list[dict],
    consommations: list[dict],
) -> int:
    if any(ligne.get("chambre_id") is None for ligne in sejours):
        raise ErreurImportInternet("Choisissez une chambre pour chaque ligne de séjour")
    statut = _valeur_fiche("statut", valeurs.get("statut") or StatutReservation.confirmee.value)

    with get_session() as session:
        # Sérialise la confirmation et l'action Ignorer, même depuis deux sessions de réception.
        session.connection().exec_driver_sql("BEGIN IMMEDIATE")
        if session.exec(select(Reservation).where(Reservation.rcode == rcode)).first() is not None:
            raise ErreurImportInternet("Cette réservation WuBook est déjà dans le planning")
        if session.get(ReservationInternetIgnoree, (rcode, StatutReservationInternet.nouvelle.value)) is not None:
            raise ErreurImportInternet("Cette réservation WuBook est ignorée. Réactivez-la pour l'ajouter au planning.")

        if client_id is None:
            cible = None
            if any(_vide(valeurs.get(cle)) is not None for cle in CHAMPS_CLIENT):
                raise FicheInvalide("Sélectionnez un client pour modifier ses coordonnées")
        else:
            cible = session.get(Client, client_id)
            if cible is None:
                raise FicheInvalide("Ce client est introuvable")
            if "nom" in valeurs and _vide(valeurs["nom"]) is None:
                raise FicheInvalide("Le nom du client est obligatoire")
            for cle, (modele, _) in CHAMPS_FICHE.items():
                if modele is Client and cle in valeurs:
                    attribut = "notes" if cle == "notes_client" else cle
                    setattr(cible, attribut, _vide(valeurs[cle]))
            session.add(cible)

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

        reservation = Reservation(
            client_id=cible.id if cible is not None else None,
            rcode=rcode,
            statut=statut,
            partenaire=_vide(valeurs.get("partenaire")),
            numero_reservation_partenaire=_vide(valeurs.get("numero_reservation_partenaire")),
            nom_occupant=_vide(valeurs.get("nom_occupant")),
            telephone_occupant=_vide(valeurs.get("telephone_occupant")),
            email_occupant=_vide(valeurs.get("email_occupant")),
            notes=_vide(valeurs.get("notes")),
            notes_informatiques=_vide(valeurs.get("notes_informatiques")),
            facturation=_vide(valeurs.get("facturation")),
        )
        session.add(reservation)
        session.flush()

        for ligne in sejours:
            enregistrer_sejour(
                session,
                reservation_id=reservation.id,
                chambre_id=int(ligne["chambre_id"]),
                date_debut=ligne["date_debut"],
                date_fin=ligne["date_fin"],
                nom_client=_vide(ligne.get("nom_client")),
                adultes=int(ligne["adultes"]),
                enfants=int(ligne["enfants"]),
                prix_nuit_centimes=int(ligne["prix_nuit_centimes"]),
                type_chambre_id=ligne.get("type_chambre_id", INCHANGE),
            )

        session.flush()
        chambres = chambres_du_sejour(reservation.sejours)
        premiere_chambre = next(iter(chambres), None)
        recurrentes = []
        for conso in consommations:
            chambre_id = conso.get("chambre_id")
            ligne = Consommation(
                reservation_id=reservation.id,
                chambre_id=chambre_id if chambre_id in chambres else premiere_chambre,
                libelle=conso["libelle"],
                quantite=int(conso["quantite"]),
                quantite_par_jour=conso.get("quantite_par_jour"),
                prix_unitaire_centimes=int(conso["prix_unitaire_centimes"]),
                taux_tva_pour_mille=int(conso.get("taux_tva_pour_mille", TAUX_TVA_DEFAUT)),
                date=conso.get("date") or datetime.now(UTC),
            )
            session.add(ligne)
            if ligne.quantite_par_jour is not None:
                recurrentes.append(ligne)
        initialiser_consommations_recurrentes(session, reservation, recurrentes)

        source = obtenir_reservation_internet(rcode)
        suffixe = (
            f", reçue le {source.received_at:%d/%m/%Y %H:%M:%S}"
            if source is not None and source.received_at is not None
            else ""
        )
        _journaliser(session, reservation.id, user_id, f"Import WuBook (rcode {rcode}{suffixe})")
        session.commit()
        reservation_id = reservation.id
    if statut != StatutReservation.annulee:
        for ligne in sejours:
            signaler_modification_disponibilites(ligne["date_debut"], ligne["date_fin"])
    return reservation_id


def _nom_canal(id_channel: int) -> str:
    return CANAUX_WUBOOK.get(id_channel, f"Canal {id_channel}")


def _nom_client_wubook(reservation: WubookReservation) -> str | None:
    texte = " ".join(filter(None, (reservation.customer_name.strip(), reservation.customer_surname.strip())))
    return texte or None


def _noms_chambres_wubook(session: Session) -> dict[int, str]:
    noms: dict[int, str] = {}
    types_par_id: dict[int, str] = {}
    for type_chambre in session.exec(select(TypeChambre)):
        if type_chambre.id is not None:
            types_par_id[type_chambre.id] = type_chambre.libelle
        if type_chambre.wubook_id is not None:
            noms[type_chambre.wubook_id] = type_chambre.libelle
    for virtuelle in session.exec(select(ChambreVirtuelle)):
        if virtuelle.wubook_id is not None:
            noms[virtuelle.wubook_id] = virtuelle.nom_raccourci.strip() or types_par_id.get(
                virtuelle.type_chambre_id, ""
            )
    return noms


def _resumer_chambres(reservation: WubookReservation, noms_chambres: dict[int, str]) -> str:
    ids = (
        [chambre.room_id for chambre in reservation.booked_rooms]
        if reservation.booked_rooms
        else list(reservation.room_ids)
    )
    if not ids:
        return "—"
    comptes = Counter(noms_chambres.get(identifiant) or f"#{identifiant}" for identifiant in ids)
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


def _paliers_chambre(reservation: WubookReservation, booked_room: BookedRoom) -> list[tuple[date, date, int]]:
    if not booked_room.days:
        total_nuits = max(nuits(reservation.arrival, reservation.departure), 1)
        nb_chambres = max(len(reservation.booked_rooms), len(reservation.room_ids), 1)
        prix_nuit = round(reservation.amount * 100 / (total_nuits * nb_chambres))
        return [(reservation.arrival, reservation.departure, prix_nuit)]

    jours = sorted(booked_room.days, key=lambda item: item.day)
    paliers: list[tuple[date, date, int]] = []
    debut = jours[0].day
    fin = debut + timedelta(days=1)
    prix_courant = round(jours[0].price * 100)
    for jour in jours[1:]:
        prix = round(jour.price * 100)
        if jour.day == fin and prix == prix_courant:
            fin += timedelta(days=1)
        else:
            paliers.append((debut, fin, prix_courant))
            debut = jour.day
            fin = debut + timedelta(days=1)
            prix_courant = prix
    paliers.append((debut, fin, prix_courant))
    return paliers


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
    occupations_locales: list[tuple[int, date, date]] = []
    lignes: list[dict] = []
    alerte_repartition = False
    prochain_id = -1

    for index, booked_room in enumerate(chambres_reservees):
        paliers = _paliers_chambre(reservation, booked_room)
        debut_chambre = min(palier[0] for palier in paliers)
        fin_chambre = max(palier[1] for palier in paliers)
        adultes, enfants, manque_repartition = _occupation_chambre(
            reservation, booked_room, index, len(chambres_reservees), rooms_occupancies
        )
        alerte_repartition = alerte_repartition or manque_repartition

        guest_name = str(booked_room.ancillary.get("guest_name") or "").strip() or None
        if guest_name and guest_name.lower() == occupant_principal:
            guest_name = None

        type_chambre, candidates = _type_et_chambres_wubook(session, booked_room.room_id)
        chambre_choisie: Chambre | None = None
        for candidate in candidates:
            if candidate.id is None:
                continue
            if not chambre_libre(session, candidate.id, debut_chambre, fin_chambre):
                continue
            if any(
                cid == candidate.id and periodes_se_chevauchent(debut_chambre, fin_chambre, d1, d2)
                for cid, d1, d2 in occupations_locales
            ):
                continue
            chambre_choisie = candidate
            break

        if chambre_choisie is not None and chambre_choisie.id is not None:
            occupations_locales.append((chambre_choisie.id, debut_chambre, fin_chambre))
            chambre_id = chambre_choisie.id
            chambre_nom = chambre_choisie.nom
            manquante = False
        else:
            chambre_id = None
            chambre_nom = "À choisir"
            manquante = True

        for debut, fin, prix_nuit in paliers:
            nb_nuits = nuits(debut, fin)
            lignes.append(
                {
                    "id": prochain_id,
                    "chambre_id": chambre_id,
                    "chambre_nom": chambre_nom,
                    "type_chambre_id": type_chambre.id if type_chambre is not None else None,
                    "type_chambre": type_chambre.libelle if type_chambre is not None else None,
                    "chambre_manquante": manquante,
                    "date_debut": debut,
                    "date_fin": fin,
                    "nuits": nb_nuits,
                    "prix_nuit_centimes": prix_nuit,
                    "adultes": adultes,
                    "enfants": enfants,
                    "nom_client": guest_name,
                    "taxe": taxe_sejour(adultes, nb_nuits),
                    "montant": montant_ligne(prix_nuit, nb_nuits),
                }
            )
            prochain_id -= 1

    return lignes, alerte_repartition


def _construire_consommations(
    session: Session,
    reservation: WubookReservation,
    total_sejours_centimes: int,
) -> tuple[list[dict], int]:
    produits_par_nom = {produit.nom.strip().lower(): produit for produit in session.exec(select(Produit))}
    maintenant = datetime.now(UTC)
    consommations: list[dict] = []
    prochain_id = -1

    if reservation.id_channel == 0:
        addons = reservation.rest.get("addons_list")
        nuits_totales = max(nuits(reservation.arrival, reservation.departure), 1)
        if isinstance(addons, list):
            for addon in addons:
                if not isinstance(addon, dict) or addon.get("price") is None:
                    continue
                total_centimes = round(float(addon["price"]) * 100)
                number = max(int(addon.get("number") or 1), 1)
                qte_demandee = number * nuits_totales if addon.get("perday") else number
                if total_centimes % qte_demandee == 0:
                    quantite = qte_demandee
                    pu = total_centimes // qte_demandee
                else:
                    quantite = 1
                    pu = total_centimes
                libelle, taux_tva = _resoudre_addon(addon, produits_par_nom)
                consommations.append(
                    {
                        "id": prochain_id,
                        "date": maintenant,
                        "libelle": libelle,
                        "quantite": quantite,
                        "prix_unitaire_centimes": pu,
                        "taux_tva_pour_mille": taux_tva,
                        "montant": quantite * pu,
                    }
                )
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
            }
        )

    return consommations, ecart


def _resoudre_addon(addon: dict, produits_par_nom: dict[str, Produit]) -> tuple[str, int]:
    addon_id = addon.get("id")
    if isinstance(addon_id, int) and addon_id in ADDONS_WUBOOK_PRODUITS:
        nom_defaut, taux_defaut = ADDONS_WUBOOK_PRODUITS[addon_id]
        produit = produits_par_nom.get(nom_defaut.lower())
        if produit is not None:
            return produit.nom, produit.taux_tva_pour_mille
        return nom_defaut, taux_defaut
    nom_brut = str(addon.get("name") or "Supplément").strip() or "Supplément"
    produit = produits_par_nom.get(nom_brut.lower())
    if produit is not None:
        return produit.nom, produit.taux_tva_pour_mille
    return nom_brut, TAUX_TVA_DEFAUT


def _code_pension(jour: BookedDay) -> str:
    code = getattr(jour, "board_code", None) or jour.ancillary.get("board_code")
    return code.strip() if isinstance(code, str) else ""


def _construire_notes(reservation: WubookReservation, partenaire: str) -> str | None:
    lignes: list[str] = []
    if reservation.channel_reservation_code:
        lignes.append(f"{partenaire} : {reservation.channel_reservation_code}")
    heure = reservation.arrival_hour.strip()
    if heure and heure != "--":
        lignes.append(f"Arrivée prévue : {heure}")

    telephone = reservation.customer_phone.strip()
    if telephone:
        lignes.append(f"Tél : {telephone}")
    email = reservation.customer_mail.strip()
    if email:
        lignes.append(f"Email : {email}")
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

    paiement = reservation.rest.get("payment_gateway_fee")
    if isinstance(paiement, (int, float)) and not isinstance(paiement, bool) and paiement > 0:
        lignes.append(f"Payé en ligne : {format_euros(round(float(paiement) * 100))}")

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
) -> str | None:
    lignes: list[str] = []
    if reservation.received_at is not None:
        lignes.append(f"Reçue le : {reservation.received_at:%d/%m/%Y %H:%M:%S}")
    lignes.append(f"Dates WuBook : {reservation.arrival:%d/%m/%Y} → {reservation.departure:%d/%m/%Y}")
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

    for index, booked_room in enumerate(reservation.booked_rooms, start=1):
        morceaux = [f"Chambre #{index} (room_id={booked_room.room_id})"]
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
