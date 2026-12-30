import json
from datetime import UTC, date, datetime, timedelta
from xmlrpc.client import Fault

import pytest
from fetching_reservations import DatedBatch, FetchingReservations, _reservation
from sqlmodel import Session

from ma_receptionniste import cache_redis
from ma_receptionniste.db import get_session, get_session_globale, initialiser_donnees_hotel
from ma_receptionniste.models import (
    Chambre,
    Client,
    Hotel,
    LiaisonWubook,
    Reservation,
    StatutReservation,
    TypeChambre,
)
from ma_receptionniste.reservations_internet import (
    QuotaWubookAtteint,
    StatutReservationInternet,
    _assainir_payload_wubook,
    compter_reservations_internet_a_ajouter,
    definir_reservation_internet_ignoree,
    ecrire_cache_reservations_internet,
    enregistrer_reservation_internet,
    lister_reservations_internet,
    telecharger_reservations_wubook,
    vider_cache_reservations_internet,
)
from ma_receptionniste.tenant import contexte_hotel
from ma_receptionniste.verification_reservations_internet import (
    _hotels_a_verifier,
    _verifier_tous_hotels,
    verifier_reservations_internet,
)
from ma_receptionniste.wubook import ImportWubookImpossible, enregistrer_config_wubook_hotel


def _payload(
    *,
    code: int,
    status: int = 1,
    arrival: date | None = None,
    was_modified: int = 0,
    modified_reservations: list[int] | None = None,
    customer_name: str = "Alice",
    customer_surname: str = "Dupont",
    room_id: int = 329039,
    amount: float = 120.0,
) -> dict:
    debut = arrival or date.today()
    fin = debut + timedelta(days=2)
    payload: dict = {
        "reservation_code": code,
        "status": status,
        "was_modified": was_modified,
        "modified_reservations": modified_reservations or [],
        "amount": amount,
        "date_received_time": "28/10/2026 11:01:37",
        "date_arrival": debut.strftime("%d/%m/%Y"),
        "date_departure": fin.strftime("%d/%m/%Y"),
        "id_channel": 2,
        "customer_name": customer_name,
        "customer_surname": customer_surname,
        "booked_rooms": [
            {
                "room_id": room_id,
                "roomdays": [
                    {"day": debut.strftime("%d/%m/%Y"), "price": amount / 2, "rate_id": 0},
                    {"day": (debut + timedelta(days=1)).strftime("%d/%m/%Y"), "price": amount / 2, "rate_id": 0},
                ],
            }
        ],
    }
    if status in (5, 6):
        payload["deleted_at_time"] = "29/10/2026 09:00:00"
        payload["deleted_advance"] = 2
        payload["deleted_from"] = 8 if was_modified else 3
    return payload


def _resa(**kwargs):
    return _reservation("fetch_bookings", _assainir_payload_wubook(_payload(**kwargs)))


def test_compter_reservations_internet_a_ajouter_filtre_et_cache_vide(base) -> None:
    aujourd_hui = date.today()
    veille = aujourd_hui - timedelta(days=1)
    avant_veille = aujourd_hui - timedelta(days=2)

    vider_cache_reservations_internet()
    assert compter_reservations_internet_a_ajouter(aujourd_hui=aujourd_hui) == 0

    with Session(base) as session:
        client = Client(nom="Déjà PMS")
        session.add(client)
        session.flush()
        session.add(Reservation(client_id=client.id, rcode=5005, statut=StatutReservation.confirmee))
        session.commit()

    ecrire_cache_reservations_internet(
        {
            # Nouvelle à compter
            5001: _resa(code=5001, status=1, arrival=veille),
            # Modification à compter
            5002: _resa(code=5002, status=1, arrival=aujourd_hui, modified_reservations=[4999]),
            # Annulation : ne compte pas
            5003: _resa(code=5003, status=5, arrival=aujourd_hui, was_modified=0),
            # Nouvelle qui sera ignorée : ne compte pas
            5004: _resa(code=5004, status=1, arrival=aujourd_hui + timedelta(days=1)),
            # Nouvelle déjà dans le PMS : ne compte pas
            5005: _resa(code=5005, status=1, arrival=aujourd_hui + timedelta(days=1)),
            # Arrivée avant la veille : ne compte pas
            5006: _resa(code=5006, status=1, arrival=avant_veille),
        }
    )
    definir_reservation_internet_ignoree(5004, StatutReservationInternet.nouvelle, ignoree=True)

    assert compter_reservations_internet_a_ajouter(aujourd_hui=aujourd_hui) == 2

    lignes, _ = lister_reservations_internet(aujourd_hui=aujourd_hui, afficher_ignorees=False)
    attendu = sum(
        1
        for ligne in lignes
        if ligne["statut"] in (StatutReservationInternet.nouvelle, StatutReservationInternet.modification)
    )
    assert compter_reservations_internet_a_ajouter(aujourd_hui=aujourd_hui) == attendu


def test_verifier_reservations_internet_cadence_et_reprise_echec(base, monkeypatch: pytest.MonkeyPatch) -> None:
    enregistrer_config_wubook_hotel(lcode="123456", token="token-test")
    echouer = False
    appels = 0

    def faux_fetch_bookings(self, dfrom: date, dto: date, *, axis: str = "created") -> DatedBatch:
        nonlocal appels
        appels += 1
        if echouer:
            raise Fault(500, "WuBook indisponible")
        return DatedBatch(reservations=())

    monkeypatch.setattr(FetchingReservations, "fetch_bookings", faux_fetch_bookings)

    t0 = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    assert verifier_reservations_internet(maintenant=t0) is True
    assert appels > 0
    appels_apres_1 = appels

    assert verifier_reservations_internet(maintenant=t0 + timedelta(minutes=59)) is False
    assert appels == appels_apres_1

    t1 = t0 + timedelta(minutes=60)
    assert verifier_reservations_internet(maintenant=t1) is True
    assert appels > appels_apres_1
    appels_apres_2 = appels

    echouer = True
    t2 = t1 + timedelta(minutes=60)
    with pytest.raises(ImportWubookImpossible):
        verifier_reservations_internet(maintenant=t2)
    appels_apres_echec = appels
    assert appels_apres_echec > appels_apres_2

    assert verifier_reservations_internet(maintenant=t2 + timedelta(minutes=14)) is False
    assert appels == appels_apres_echec

    echouer = False
    assert verifier_reservations_internet(maintenant=t2 + timedelta(minutes=15)) is True
    assert appels > appels_apres_echec


def test_hotels_a_verifier_selon_environnement_et_identifiants(
    base, hotel_defaut_id: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    enregistrer_config_wubook_hotel(lcode="123456", token="token-test", hotel_id=hotel_defaut_id)
    with get_session_globale() as session:
        hotel_sans_creds = Hotel(slug="hotel-sans-wubook", nom="Sans WuBook", actif=True)
        session.add(hotel_sans_creds)
        session.commit()

    # Par défaut APP_ENV=test
    assert _hotels_a_verifier() == []

    monkeypatch.setenv("APP_ENV", "prod")
    monkeypatch.setenv("WUBOOK_SYNC_AUTO", "1")
    assert _hotels_a_verifier() == [hotel_defaut_id]

    monkeypatch.setenv("WUBOOK_SYNC_AUTO", "0")
    assert _hotels_a_verifier() == []


def test_verifier_tous_hotels_continue_apres_echec_du_premier(
    base, hotel_defaut_id: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    enregistrer_config_wubook_hotel(lcode="111111", token="token-1", hotel_id=hotel_defaut_id)
    with get_session_globale() as session:
        hotel_2 = Hotel(
            slug="hotel-second",
            nom="Hôtel Second",
            actif=True,
            wubook_liaison=LiaisonWubook.cle_api,
        )
        session.add(hotel_2)
        session.commit()
        hotel_2_id = hotel_2.id
    with contexte_hotel(hotel_2_id), get_session(hotel_2_id) as session:
        initialiser_donnees_hotel(session, hotel_2_id)
        session.commit()
    enregistrer_config_wubook_hotel(lcode="222222", token="token-2", hotel_id=hotel_2_id)

    monkeypatch.setenv("APP_ENV", "prod")
    monkeypatch.setenv("WUBOOK_SYNC_AUTO", "1")

    lcodes_appeles: list[str] = []

    def faux_fetch_bookings(self, dfrom: date, dto: date, *, axis: str = "created") -> DatedBatch:
        if self.lcode not in lcodes_appeles:
            lcodes_appeles.append(self.lcode)
        if self.lcode == "111111":
            raise Fault(500, "Erreur hôtel 1")
        return DatedBatch(reservations=(_resa(code=7001, status=1, arrival=date.today()),))

    monkeypatch.setattr(FetchingReservations, "fetch_bookings", faux_fetch_bookings)

    _verifier_tous_hotels()

    assert lcodes_appeles == ["111111", "222222"]
    with contexte_hotel(hotel_2_id):
        assert compter_reservations_internet_a_ajouter() == 1


def test_publication_reservations_internet_et_pubsub(
    base, hotel_defaut_id: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    enregistrer_config_wubook_hotel(lcode="123456", token="token-test", hotel_id=hotel_defaut_id)
    aujourd_hui = date.today()
    resa = _resa(code=8001, status=1, arrival=aujourd_hui)

    with Session(base) as session:
        type_chambre = TypeChambre(libelle="Double", wubook_id=329039)
        session.add(type_chambre)
        session.flush()
        chambre = Chambre(nom="101", position=1, type_chambre_id=type_chambre.id)
        session.add(chambre)
        session.commit()
        chambre_id = chambre.id
        type_chambre_id = type_chambre.id

    monkeypatch.setattr(
        FetchingReservations,
        "fetch_bookings",
        lambda self, dfrom, dto, axis="created": DatedBatch(
            reservations=(resa,) if dfrom <= resa.arrival <= dto else ()
        ),
    )

    recus: list[int] = []

    def abonnee(hid: int) -> None:
        recus.append(hid)

    cache_redis.enregistrer_ecoute_reservations_internet(abonnee)
    try:
        telecharger_reservations_wubook(aujourd_hui=aujourd_hui, horizon_jours=10)
        assert recus == [hotel_defaut_id]

        definir_reservation_internet_ignoree(8001, StatutReservationInternet.nouvelle, ignoree=True)
        assert recus == [hotel_defaut_id, hotel_defaut_id]

        definir_reservation_internet_ignoree(8001, StatutReservationInternet.nouvelle, ignoree=False)
        assert recus == [hotel_defaut_id, hotel_defaut_id, hotel_defaut_id]

        enregistrer_reservation_internet(
            8001,
            None,
            {"statut": StatutReservation.confirmee.value, "nom_occupant": "Alice Dupont"},
            None,
            [
                {
                    "chambre_id": chambre_id,
                    "type_chambre_id": type_chambre_id,
                    "date_debut": aujourd_hui,
                    "date_fin": aujourd_hui + timedelta(days=2),
                    "adultes": 2,
                    "enfants": 0,
                    "prix_nuit_centimes": 6000,
                }
            ],
            [],
        )
        assert recus == [hotel_defaut_id, hotel_defaut_id, hotel_defaut_id, hotel_defaut_id]

        recus.clear()
        canal = "mr:reservations-internet:evenement"
        assert (
            cache_redis._traiter_message_pubsub(
                canal,
                json.dumps({"instance": cache_redis._INSTANCE_ID, "hotel_id": 99}),
                canal_comptes="mr:comptes:desactive",
                canal_paiements="mr:paiements:evenement",
                canal_whatsapp="mr:whatsapp:evenement",
                canal_reservations_internet=canal,
            )
            is False
        )
        assert recus == []

        assert (
            cache_redis._traiter_message_pubsub(
                canal,
                json.dumps({"instance": "autre-worker", "hotel_id": 99}),
                canal_comptes="mr:comptes:desactive",
                canal_paiements="mr:paiements:evenement",
                canal_whatsapp="mr:whatsapp:evenement",
                canal_reservations_internet=canal,
            )
            is True
        )
        assert recus == [99]
    finally:
        cache_redis.desinscrire_ecoute_reservations_internet(abonnee)


def test_verifier_reservations_internet_espace_les_echecs_consecutifs(base, monkeypatch: pytest.MonkeyPatch) -> None:
    enregistrer_config_wubook_hotel(lcode="123456", token="token-test")
    echouer = True

    def faux_fetch_bookings(self, dfrom: date, dto: date, *, axis: str = "created") -> DatedBatch:
        if echouer:
            raise Fault(500, "WuBook indisponible")
        return DatedBatch(reservations=())

    monkeypatch.setattr(FetchingReservations, "fetch_bookings", faux_fetch_bookings)

    t0 = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    with pytest.raises(ImportWubookImpossible):
        verifier_reservations_internet(maintenant=t0)

    # Premier échec : reprise à 15 min.
    assert verifier_reservations_internet(maintenant=t0 + timedelta(minutes=14)) is False
    t1 = t0 + timedelta(minutes=15)
    with pytest.raises(ImportWubookImpossible):
        verifier_reservations_internet(maintenant=t1)

    # Deuxième échec consécutif : reprise espacée à 1 h.
    assert verifier_reservations_internet(maintenant=t1 + timedelta(minutes=15)) is False
    assert verifier_reservations_internet(maintenant=t1 + timedelta(minutes=59)) is False
    echouer = False
    t2 = t1 + timedelta(hours=1)
    assert verifier_reservations_internet(maintenant=t2) is True

    # Après un succès, un nouvel échec revient à une reprise à 15 min.
    echouer = True
    t3 = t2 + timedelta(hours=1)
    with pytest.raises(ImportWubookImpossible):
        verifier_reservations_internet(maintenant=t3)
    assert verifier_reservations_internet(maintenant=t3 + timedelta(minutes=14)) is False
    echouer = False
    assert verifier_reservations_internet(maintenant=t3 + timedelta(minutes=15)) is True


def test_simulation_24h_echec_permanent_au_7e_appel_respecte_quota_wubook(
    base, monkeypatch: pytest.MonkeyPatch
) -> None:
    enregistrer_config_wubook_hotel(lcode="123456", token="token-test")
    horodatages_appels: list[datetime] = []
    courant: datetime = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)
    appel_dans_tentative = 0

    def faux_fetch_bookings(self, dfrom: date, dto: date, *, axis: str = "created") -> DatedBatch:
        nonlocal appel_dans_tentative
        horodatages_appels.append(courant)
        appel_dans_tentative += 1
        if appel_dans_tentative >= 7:
            raise Fault(500, "Erreur sur la 7e tranche")
        return DatedBatch(reservations=())

    monkeypatch.setattr(FetchingReservations, "fetch_bookings", faux_fetch_bookings)

    t0 = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)
    for pas in range(24 * 4 + 1):
        courant = t0 + timedelta(minutes=15 * pas)
        appel_dans_tentative = 0
        try:
            verifier_reservations_internet(maintenant=courant)
        except ImportWubookImpossible:
            pass

    assert horodatages_appels
    for ts in horodatages_appels:
        debut_fenetre = ts - timedelta(hours=12)
        dans_fenetre = sum(1 for autre in horodatages_appels if debut_fenetre < autre <= ts)
        assert dans_fenetre <= 288


def test_verifier_reservations_internet_quota_refuse_attend_la_reprise(base, monkeypatch: pytest.MonkeyPatch) -> None:
    enregistrer_config_wubook_hotel(lcode="123456", token="token-test")
    refuser = True
    appels = 0

    def faux_fetch_bookings(self, dfrom: date, dto: date, *, axis: str = "created") -> DatedBatch:
        nonlocal appels
        appels += 1
        if refuser:
            raise ConnectionError(
                "fetch_bookings failed (-21): More than 288 (299+) fetch_bookings() calls "
                "in the last 43200 seconds for 123456 (client=1.2.3.4)."
            )
        return DatedBatch(reservations=())

    monkeypatch.setattr(FetchingReservations, "fetch_bookings", faux_fetch_bookings)

    t0 = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    with pytest.raises(QuotaWubookAtteint) as exc_info:
        verifier_reservations_internet(maintenant=t0)
    reprise = exc_info.value.reprise_le
    assert reprise == t0 + timedelta(hours=1)
    assert appels == 1

    assert verifier_reservations_internet(maintenant=t0 + timedelta(minutes=15)) is False
    assert verifier_reservations_internet(maintenant=reprise - timedelta(minutes=1)) is False
    assert appels == 1

    refuser = False
    assert verifier_reservations_internet(maintenant=reprise) is True
    assert appels > 1
