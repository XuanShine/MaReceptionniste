from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest
from fetching_reservations import FetchingReservations, _reservation
from fetching_reservations import Reservation as WubookReservation
from handling_rooms import HandlingRooms
from nicegui.testing import User as NiceguiUser
from sqlmodel import Session

from ma_receptionniste import api_cles
from ma_receptionniste.administration import creer_hotel_avec_admin
from ma_receptionniste.api_cles import ScopeApi, creer_cle_api, definir_api_active
from ma_receptionniste.auth import register_user
from ma_receptionniste.db import get_session
from ma_receptionniste.facturation import aujourd_hui_hotel
from ma_receptionniste.models import (
    AnnulationInternetTraitee,
    Chambre,
    ChambreVirtuelle,
    Client,
    Historique,
    Produit,
    Reservation,
    ReservationInternetIgnoree,
    Sejour,
    StatutReservation,
    TypeChambre,
)
from ma_receptionniste.reservations_internet import (
    _assainir_payload_wubook,
    ecrire_cache_reservations_internet,
    vider_cache_reservations_internet,
)
from ma_receptionniste.tenant import contexte_hotel
from ma_receptionniste.wubook import enregistrer_config_wubook_hotel

_MDP = "WubookApiQueue2026!"


@pytest.fixture(autouse=True)
def _nettoyer_cache_wubook(hotel_defaut_id: int):
    vider_cache_reservations_internet(hotel_defaut_id)
    yield
    vider_cache_reservations_internet(hotel_defaut_id)


def _preparer_cle(
    base,
    hotel_id: int,
    monkeypatch: pytest.MonkeyPatch,
    *,
    email: str | None = None,
    nom: str = "Clé File WuBook",
    scopes: list[str] | None = None,
) -> dict[str, str]:
    with Session(base) as session:
        admin = register_user(
            session,
            email or f"admin.wb.{hotel_id}@example.com",
            "Admin WB",
            _MDP,
            hotel_id=hotel_id,
            est_admin=True,
        )
        session.expunge(admin)
    monkeypatch.setattr(api_cles, "current_user", lambda: admin)
    with contexte_hotel(hotel_id):
        definir_api_active(True, mot_de_passe_admin=_MDP)
        creation = creer_cle_api(
            nom,
            scopes if scopes is not None else [ScopeApi.reservations_read.value, ScopeApi.dashboard_read.value],
            mot_de_passe_admin=_MDP,
        )
    return {"Authorization": f"Bearer {creation.secret}"}


def _resa_wubook(
    *,
    code: int,
    status: int = 1,
    arrival: date,
    departure: date,
    was_modified: int = 0,
    modified_reservations: list[int] | None = None,
    id_channel: int = 2,
    booked_rooms: list[dict] | None = None,
    room_ids: list[int] | None = None,
    amount: float = 200.0,
    currency: str = "EUR",
    customer_name: str = "Alice",
    customer_surname: str = "Martin",
    customer_mail: str = "alice.martin@example.com",
    customer_phone: str = "+33600000001",
    customer_country: str = "FR",
    arrival_hour: str = "15:30",
    channel_reservation_code: str | None = None,
    date_received_time: str = "15/12/2026 10:30:00",
    deleted_at_time: str = "16/12/2026 09:15:00",
    deleted_from: int | None = None,
    adults: int = 2,
    children: int = 0,
    extra: dict | None = None,
) -> WubookReservation:
    nb_nuits = max((departure - arrival).days, 1)
    if booked_rooms is None and room_ids is None:
        prix_nuit = round(amount / nb_nuits, 2)
        booked_rooms = [
            {
                "room_id": 1001,
                "roomdays": [
                    {
                        "day": (arrival + timedelta(days=i)).strftime("%d/%m/%Y"),
                        "price": prix_nuit,
                        "rate_id": 10,
                    }
                    for i in range(nb_nuits)
                ],
            }
        ]
    payload: dict = {
        "reservation_code": code,
        "status": status,
        "was_modified": was_modified,
        "modified_reservations": modified_reservations or [],
        "amount": amount,
        "currency": currency,
        "date_received_time": date_received_time,
        "date_arrival": arrival.strftime("%d/%m/%Y"),
        "date_departure": departure.strftime("%d/%m/%Y"),
        "arrival_hour": arrival_hour,
        "id_channel": id_channel,
        "men": adults,
        "children": children,
        "customer_name": customer_name,
        "customer_surname": customer_surname,
        "customer_mail": customer_mail,
        "customer_phone": customer_phone,
        "customer_country": customer_country,
    }
    if booked_rooms is not None:
        payload["booked_rooms"] = booked_rooms
    if room_ids is not None:
        payload["rooms"] = ",".join(str(rid) for rid in room_ids)
    if channel_reservation_code is not None:
        payload["channel_reservation_code"] = channel_reservation_code
    if status in (5, 6):
        payload["deleted_at_time"] = deleted_at_time
        payload["deleted_advance"] = 2
        payload["deleted_from"] = deleted_from if deleted_from is not None else (8 if was_modified else 3)
    if extra:
        payload.update(extra)
    return _reservation("fetch_bookings", _assainir_payload_wubook(payload))


def _interdire_reseau_wubook(monkeypatch: pytest.MonkeyPatch) -> None:
    def _boom(*args, **kwargs):
        raise AssertionError("Aucun appel réseau sortant vers WuBook ne doit être émis en lecture API.")

    monkeypatch.setattr(HandlingRooms, "fetch_rooms", _boom)
    monkeypatch.setattr(FetchingReservations, "fetch_booking", _boom)


def _initialiser_catalogue_et_chambres(hotel_id: int) -> tuple[int, int, int, int]:
    with contexte_hotel(hotel_id), get_session(hotel_id) as session:
        type_double = TypeChambre(wubook_id=1001, libelle="Double Standard", nom_raccourci="DBL", prix_defaut=100.0)
        type_suite = TypeChambre(wubook_id=1002, libelle="Suite Junior", nom_raccourci="SUI", prix_defaut=180.0)
        session.add(type_double)
        session.add(type_suite)
        session.flush()
        virtuelle = ChambreVirtuelle(
            wubook_id=2001,
            type_chambre_id=type_suite.id,
            nom_raccourci="SUIV",
            prix_defaut=190.0,
            prix_mini=120.0,
        )
        ch1 = Chambre(nom="101", position=1, type_chambre_id=type_double.id)
        ch2 = Chambre(nom="201", position=2, type_chambre_id=type_suite.id)
        session.add(virtuelle)
        session.add(ch1)
        session.add(ch2)
        session.add(
            Produit(
                nom="Parking",
                prix_unitaire_centimes=1500,
                taux_tva_pour_mille=200,
                wubook_addon_id=77,
                recurrent=False,
            )
        )
        session.commit()
        return type_double.id, type_suite.id, ch1.id, ch2.id


async def test_liste_pagination_filtres_et_coherence_dashboard(
    user: NiceguiUser,
    base,
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _interdire_reseau_wubook(monkeypatch)
    headers = _preparer_cle(base, hotel_defaut_id, monkeypatch)
    _, _, ch1_id, _ = _initialiser_catalogue_et_chambres(hotel_defaut_id)
    aujourd_hui = aujourd_hui_hotel()

    # 1. Cache vide
    vide = await user.http_client.get("/api/v1/reservations-internet", headers=headers)
    assert vide.status_code == 200
    assert vide.json() == {
        "items": [],
        "total": 0,
        "limit": 50,
        "offset": 0,
        "telecharge_le": None,
        "cache_present": False,
    }

    # 2. Cache téléchargé mais vide -> cache_present = True
    horodatage_cache = datetime(2026, 12, 20, 8, 0, tzinfo=UTC)
    with contexte_hotel(hotel_defaut_id):
        ecrire_cache_reservations_internet({}, telecharge_le=horodatage_cache, hotel_id=hotel_defaut_id)
    cache_vide = await user.http_client.get("/api/v1/reservations-internet", headers=headers)
    assert cache_vide.status_code == 200
    assert cache_vide.json()["cache_present"] is True
    assert cache_vide.json()["total"] == 0
    assert cache_vide.json()["telecharge_le"] is not None

    # 3. Jeu complet couvrant toutes les catégories, statuts et exclusions
    d0 = aujourd_hui + timedelta(days=2)
    d1 = d0 + timedelta(days=2)
    d_passee = aujourd_hui - timedelta(days=5)
    with contexte_hotel(hotel_defaut_id), get_session(hotel_defaut_id) as session:
        res_integree = Reservation(rcode=5001, statut=StatutReservation.confirmee, partenaire="Booking.com")
        res_a_annuler = Reservation(rcode=5004, statut=StatutReservation.confirmee, partenaire="Expedia")
        res_annulee = Reservation(
            rcode=5005,
            statut=StatutReservation.annulee,
            partenaire="Booking.com",
            annulee_le=datetime(2026, 12, 19, 12, 0, tzinfo=UTC),
        )
        session.add_all([res_integree, res_a_annuler, res_annulee])
        session.flush()
        session.add(
            Sejour(
                reservation_id=res_integree.id,
                chambre_id=ch1_id,
                date_debut=d0,
                date_fin=d1,
                adultes=2,
                prix_nuit_centimes=10000,
            )
        )
        session.add(
            Sejour(
                reservation_id=res_a_annuler.id,
                chambre_id=ch1_id,
                date_debut=d0 + timedelta(days=4),
                date_fin=d0 + timedelta(days=6),
                adultes=1,
                prix_nuit_centimes=10000,
            )
        )
        session.add(ReservationInternetIgnoree(hotel_id=hotel_defaut_id, rcode=5006, statut="nouvelle"))
        session.commit()

    cache = {
        5001: _resa_wubook(code=5001, arrival=d0, departure=d1, id_channel=2),  # traitee (deja_integree)
        5002: _resa_wubook(code=5002, arrival=d0, departure=d1, id_channel=2),  # nouvelle en attente Booking.com
        5003: _resa_wubook(
            code=5003,
            arrival=d0 + timedelta(days=1),
            departure=d0 + timedelta(days=3),
            modified_reservations=[5001],
            id_channel=1,
        ),  # modification en attente Expedia
        5004: _resa_wubook(
            code=5004,
            status=5,
            arrival=d0 + timedelta(days=4),
            departure=d0 + timedelta(days=6),
            id_channel=1,
        ),  # annulation en attente sur PMS
        5005: _resa_wubook(
            code=5005,
            status=5,
            arrival=d0 + timedelta(days=10),
            departure=d0 + timedelta(days=12),
            id_channel=2,
        ),  # annulation traitee (annulee_dans_pms)
        5006: _resa_wubook(code=5006, arrival=d0 + timedelta(days=1), departure=d0 + timedelta(days=2), id_channel=2),
        # ignoree
        5007: _resa_wubook(code=5007, arrival=d_passee, departure=d_passee + timedelta(days=2), id_channel=2),
        # passee
        5008: _resa_wubook(
            code=5008,
            status=5,
            was_modified=1,
            modified_reservations=[5008],
            arrival=d0,
            departure=d1,
            deleted_from=8,
        ),  # superseded exclue
        5009: _resa_wubook(code=5009, status=2, arrival=d0, departure=d1),  # WAITING exclue
        5010: _resa_wubook(code=5010, status=3, arrival=d0, departure=d1),  # REFUSED exclue
    }
    with contexte_hotel(hotel_defaut_id):
        ecrire_cache_reservations_internet(cache, telecharge_le=horodatage_cache, hotel_id=hotel_defaut_id)

    # Liste par défaut (en_attente uniquement, hors passées) -> 5002, 5003, 5004
    rep_attente = await user.http_client.get("/api/v1/reservations-internet", headers=headers)
    assert rep_attente.status_code == 200
    data_attente = rep_attente.json()
    assert data_attente["total"] == 3
    assert [item["rcode"] for item in data_attente["items"]] == [5002, 5003, 5004]
    assert data_attente["cache_present"] is True

    # Cohérence exacte avec /dashboard/exploitation
    dash = await user.http_client.get("/api/v1/dashboard/exploitation", headers=headers)
    assert dash.status_code == 200
    wb_dash = dash.json()["wubook"]
    assert wb_dash["nb_total"] == data_attente["total"]
    assert wb_dash["nb_nouvelles"] == 1
    assert wb_dash["nb_modifications"] == 1
    assert wb_dash["nb_annulations"] == 1

    # Pagination
    page1 = await user.http_client.get("/api/v1/reservations-internet?limit=2&offset=0", headers=headers)
    page2 = await user.http_client.get("/api/v1/reservations-internet?limit=2&offset=2", headers=headers)
    assert page1.json()["total"] == 3
    assert [i["rcode"] for i in page1.json()["items"]] == [5002, 5003]
    assert [i["rcode"] for i in page2.json()["items"]] == [5004]

    # Filtres : rcode, categorie, statut_file, partenaire (insensible à la casse), deja_integree, inclure_passees
    f_rcode = await user.http_client.get("/api/v1/reservations-internet?statut_file=tous&rcode=5001", headers=headers)
    assert [i["rcode"] for i in f_rcode.json()["items"]] == [5001]
    assert f_rcode.json()["items"][0]["statut_file"] == "traitee"
    assert f_rcode.json()["items"][0]["statut_rapprochement"] == "integree"

    f_cat = await user.http_client.get("/api/v1/reservations-internet?categorie=modification", headers=headers)
    assert [i["rcode"] for i in f_cat.json()["items"]] == [5003]

    f_ign = await user.http_client.get("/api/v1/reservations-internet?statut_file=ignoree", headers=headers)
    assert [i["rcode"] for i in f_ign.json()["items"]] == [5006]

    f_tr = await user.http_client.get("/api/v1/reservations-internet?statut_file=traitee", headers=headers)
    assert {i["rcode"] for i in f_tr.json()["items"]} == {5001, 5005}

    f_part = await user.http_client.get(
        "/api/v1/reservations-internet?statut_file=tous&partenaire=%20expedia%20",
        headers=headers,
    )
    assert {i["rcode"] for i in f_part.json()["items"]} == {5003, 5004}

    f_integ = await user.http_client.get(
        "/api/v1/reservations-internet?statut_file=tous&deja_integree=true",
        headers=headers,
    )
    assert {i["rcode"] for i in f_integ.json()["items"]} == {5001, 5004, 5005}

    f_passees = await user.http_client.get(
        "/api/v1/reservations-internet?statut_file=tous&inclure_passees=true",
        headers=headers,
    )
    assert 5007 in {i["rcode"] for i in f_passees.json()["items"]}
    # Exclues même avec statut_file=tous&inclure_passees=true
    assert {5008, 5009, 5010}.isdisjoint({i["rcode"] for i in f_passees.json()["items"]})

    # Fenêtre [date_debut, date_fin) semi-ouverte stricte
    f_fenetre = await user.http_client.get(
        f"/api/v1/reservations-internet?date_debut={d0.isoformat()}&date_fin={d1.isoformat()}",
        headers=headers,
    )
    assert {i["rcode"] for i in f_fenetre.json()["items"]} == {5002, 5003}
    # Fin égale à l'arrivée de 5003 -> exclu
    f_fenetre_courte = await user.http_client.get(
        f"/api/v1/reservations-internet?date_debut={d0.isoformat()}&date_fin={(d0 + timedelta(days=1)).isoformat()}",
        headers=headers,
    )
    assert {i["rcode"] for i in f_fenetre_courte.json()["items"]} == {5002}

    # Période invalide -> 400 periode_invalide
    bad = await user.http_client.get(
        f"/api/v1/reservations-internet?date_debut={d1.isoformat()}&date_fin={d0.isoformat()}",
        headers=headers,
    )
    assert bad.status_code == 400
    assert bad.json()["code"] == "periode_invalide"


async def test_detail_dossier_mapping_montants_etats_et_zero_reseau(
    user: NiceguiUser,
    base,
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _interdire_reseau_wubook(monkeypatch)
    headers = _preparer_cle(base, hotel_defaut_id, monkeypatch)
    type_double_id, type_suite_id, ch1_id, _ = _initialiser_catalogue_et_chambres(hotel_defaut_id)
    aujourd_hui = aujourd_hui_hotel()
    d0 = aujourd_hui + timedelta(days=3)
    d1 = d0 + timedelta(days=2)

    with contexte_hotel(hotel_defaut_id), get_session(hotel_defaut_id) as session:
        res_orig = Reservation(rcode=6001, statut=StatutReservation.confirmee, partenaire="Direct")
        res_modif_integree = Reservation(rcode=6010, statut=StatutReservation.confirmee, partenaire="Booking.com")
        res_modif_integree_nouveau = Reservation(
            rcode=6011, statut=StatutReservation.confirmee, partenaire="Booking.com"
        )
        res_annul_signalee = Reservation(rcode=6020, statut=StatutReservation.confirmee, partenaire="Expedia")
        res_annul_ignoree = Reservation(rcode=6021, statut=StatutReservation.confirmee, partenaire="Expedia")
        session.add_all(
            [res_orig, res_modif_integree, res_modif_integree_nouveau, res_annul_signalee, res_annul_ignoree]
        )
        session.flush()
        res_orig_id, res_orig_uuid = res_orig.id, res_orig.uuid
        session.add(
            Sejour(
                reservation_id=res_orig.id,
                chambre_id=ch1_id,
                date_debut=d0,
                date_fin=d1,
                adultes=2,
                prix_nuit_centimes=10000,
            )
        )
        session.add(
            Historique(
                reservation_id=res_modif_integree.id,
                description="Modification WuBook (rcode 6009 → 6010)",
                date=datetime(2026, 12, 18, 14, 22, tzinfo=UTC),
            )
        )
        session.add(
            Historique(
                reservation_id=res_modif_integree_nouveau.id,
                description="Modification Channel Manager (rcode 6008 → 6011)",
                date=datetime(2026, 12, 19, 10, 15, tzinfo=UTC),
            )
        )
        session.add(AnnulationInternetTraitee(hotel_id=hotel_defaut_id, rcode=6020, confirmee=False))
        session.add(AnnulationInternetTraitee(hotel_id=hotel_defaut_id, rcode=6021, confirmee=True))
        session.add(AnnulationInternetTraitee(hotel_id=hotel_defaut_id, rcode=6022, confirmee=True))
        session.commit()

    cache = {
        # Direct (id_channel=0) avec addon Parking (15 €), écart Discount (-5 €), chambre virtuelle et fallback
        6000: _resa_wubook(
            code=6000,
            arrival=d0,
            departure=d1,
            id_channel=0,
            amount=390.0,
            adults=3,
            children=1,
            channel_reservation_code="WEB-6000",
            booked_rooms=[
                {
                    "room_id": 2001,
                    "roomdays": [
                        {"day": d0.strftime("%d/%m/%Y"), "price": 100.0, "rate_id": 1},
                        {"day": (d0 + timedelta(days=1)).strftime("%d/%m/%Y"), "price": 120.0, "rate_id": 1},
                    ],
                    "ancillary": {"guests_adults": 2, "guests_children": 1, "guest_name": "Invité Suite"},
                },
                {
                    "room_id": 9999,
                    "roomdays": [
                        {"day": d0.strftime("%d/%m/%Y"), "price": 80.0, "rate_id": 1},
                        {"day": (d0 + timedelta(days=1)).strftime("%d/%m/%Y"), "price": 80.0, "rate_id": 1},
                    ],
                    "ancillary": {"guests_adults": 1, "guests_children": 0, "channel_room_name": "Chambre Fallback"},
                },
            ],
            extra={
                "addons_list": [{"id": 77, "name": "Parking", "price": 15.0, "number": 1}],
                "fount": "1946abbfb5d94fb6961da5eb657408e3",
            },
        ),
        # Chaîne multi-sauts locale : 6003 -> 6002 -> 6001 (en base)
        6002: _resa_wubook(
            code=6002,
            status=5,
            was_modified=1,
            modified_reservations=[6001],
            arrival=d0,
            departure=d1,
            deleted_from=8,
        ),
        6003: _resa_wubook(
            code=6003,
            arrival=d0,
            departure=d1,
            modified_reservations=[6002],
            id_channel=2,
            booked_rooms=[
                {
                    "room_id": 1001,
                    "roomdays": [
                        {"day": d0.strftime("%d/%m/%Y"), "price": 100.0, "rate_id": 1, "board_code": "bb"},
                        {"day": (d0 + timedelta(days=1)).strftime("%d/%m/%Y"), "price": 100.0, "rate_id": 1},
                    ],
                }
            ],
        ),
        # Modification déjà intégrée (avec date dans Historique : ancien et nouveau préfixes)
        6010: _resa_wubook(code=6010, arrival=d0, departure=d1, modified_reservations=[6009]),
        6011: _resa_wubook(code=6011, arrival=d0, departure=d1, modified_reservations=[6008]),
        # Annulations dans les différents états
        6020: _resa_wubook(code=6020, status=5, arrival=d0, departure=d1, id_channel=1),
        6021: _resa_wubook(code=6021, status=5, arrival=d0, departure=d1, id_channel=1),
        6022: _resa_wubook(code=6022, status=5, arrival=d0, departure=d1, id_channel=1),
        # Tarif de nuit négatif -> pas de 500
        6030: _resa_wubook(
            code=6030,
            arrival=d0,
            departure=d1,
            amount=80.0,
            booked_rooms=[
                {
                    "room_id": 1001,
                    "roomdays": [
                        {"day": d0.strftime("%d/%m/%Y"), "price": 100.0, "rate_id": 1},
                        {"day": (d0 + timedelta(days=1)).strftime("%d/%m/%Y"), "price": -20.0, "rate_id": 1},
                    ],
                }
            ],
        ),
    }
    with contexte_hotel(hotel_defaut_id):
        ecrire_cache_reservations_internet(
            cache,
            telecharge_le=datetime(2026, 12, 20, 9, 0, tzinfo=UTC),
            hotel_id=hotel_defaut_id,
        )

    # Détail complet 6000
    r6000 = await user.http_client.get("/api/v1/reservations-internet/6000", headers=headers)
    assert r6000.status_code == 200
    d = r6000.json()
    assert d["rcode"] == 6000
    assert d["numero_reservation_partenaire"] == "WEB-6000"
    assert d["categorie"] == "nouvelle"
    assert d["statut_file"] == "en_attente"
    assert d["statut_wubook"] == "confirmed"
    assert d["partenaire"] == "YouBook"
    assert d["nuits"] == 2
    assert d["adultes"] == 3
    assert d["enfants"] == 1
    assert d["personnes"] == 4
    assert d["email_occupant"] == "alice.martin@example.com"
    assert d["telephone_occupant"] == "+33600000001"
    assert d["pays"] == "FR"
    assert d["nb_chambres"] == 2
    assert d["chambres"][0]["type_chambre_id"] == type_suite_id
    assert d["chambres"][0]["chambre_virtuelle"] == "SUIV"
    assert d["chambres"][0]["nom_occupant"] == "Invité Suite"
    assert len(d["chambres"][0]["tarifs_par_nuit"]) == 2
    assert d["chambres"][1]["type_chambre_id"] is None
    assert d["chambres"][1]["libelle"] == "Chambre Fallback"
    # Hébergement : 22000 + 16000 = 38000 ; addon Parking = 1500 ; écart Discount = 39000 - (38000 + 1500) = -500
    assert d["montant_hebergement_centimes"] == 38000
    assert d["montant_consommations_centimes"] == 1000
    assert d["montant_wubook_centimes"] == 39000
    # Taxe par défaut 200 centimes * 3 adultes * 2 nuits = 1200
    assert d["taxe_sejour_centimes"] == 1200
    assert d["montant_total_centimes"] == 40200
    assert d["date_reception"].endswith("Z") or "+" in d["date_reception"]
    assert d["telecharge_le"].endswith("Z") or "+" in d["telecharge_le"]
    assert d["date_traitement"] is None
    assert d["date_annulation"] is None
    assert {c["libelle"] for c in d["consommations"]} == {"Parking", "Discount"}

    # Chaîne multi-sauts 6003 -> [6002, 6001] rattachée à res_orig
    r6003 = await user.http_client.get("/api/v1/reservations-internet/6003", headers=headers)
    assert r6003.status_code == 200
    d6003 = r6003.json()
    assert d6003["codes_remplaces"] == [6002, 6001]
    assert d6003["deja_integree"] is False
    assert d6003["statut_rapprochement"] == "modification_sur_dossier_pms"
    assert d6003["reservation_id"] == res_orig_id
    assert d6003["reservation_uuid"] == res_orig_uuid
    assert d6003["reservation_rcode"] == 6001
    assert d6003["chambres"][0]["type_chambre_id"] == type_double_id
    assert d6003["chambres"][0]["tarifs_par_nuit"][0]["code_pension"] == "bb"
    assert any(c["petit_dejeuner_inclus"] for c in d6003["consommations"])

    # Modification intégrée -> date_traitement issue d'Historique (ancien et nouveau libellés)
    r6010 = await user.http_client.get("/api/v1/reservations-internet/6010", headers=headers)
    assert r6010.status_code == 200
    assert r6010.json()["statut_file"] == "traitee"
    assert r6010.json()["date_traitement"] is not None
    assert "2026-12-18T14:22:00" in r6010.json()["date_traitement"]

    r6011 = await user.http_client.get("/api/v1/reservations-internet/6011", headers=headers)
    assert r6011.status_code == 200
    assert r6011.json()["statut_file"] == "traitee"
    assert r6011.json()["date_traitement"] is not None
    assert "2026-12-19T10:15:00" in r6011.json()["date_traitement"]

    # États d'annulation traitées
    assert (await user.http_client.get("/api/v1/reservations-internet/6020", headers=headers)).json()[
        "statut_rapprochement"
    ] == "annulation_signalee_pms"
    assert (await user.http_client.get("/api/v1/reservations-internet/6021", headers=headers)).json()[
        "statut_rapprochement"
    ] == "annulation_ignoree_pms"
    d6022 = (await user.http_client.get("/api/v1/reservations-internet/6022", headers=headers)).json()
    assert d6022["statut_file"] == "traitee"
    assert d6022["statut_rapprochement"] == "absente_pms"
    assert d6022["date_annulation"] is not None

    # Tarif de nuit négatif -> 200 (pas de 500)
    r6030 = await user.http_client.get("/api/v1/reservations-internet/6030", headers=headers)
    assert r6030.status_code == 200
    assert r6030.json()["montant_hebergement_centimes"] == 8000

    # 404 sur rcode inconnu ou annulé par modification (superseded)
    r_absent = await user.http_client.get("/api/v1/reservations-internet/999999", headers=headers)
    assert r_absent.status_code == 404
    assert r_absent.json()["code"] == "introuvable"
    assert (await user.http_client.get("/api/v1/reservations-internet/6002", headers=headers)).status_code == 404


async def test_consolidation_dedoublonnage_par_date(
    user: NiceguiUser,
    base,
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _interdire_reseau_wubook(monkeypatch)
    headers = _preparer_cle(base, hotel_defaut_id, monkeypatch)
    type_double_id, type_suite_id, ch1_id, ch2_id = _initialiser_catalogue_et_chambres(hotel_defaut_id)
    aujourd_hui = aujourd_hui_hotel()
    j0 = aujourd_hui + timedelta(days=1)
    j1 = j0 + timedelta(days=1)
    j2 = j0 + timedelta(days=2)
    j3 = j0 + timedelta(days=3)
    j4 = j0 + timedelta(days=4)

    with contexte_hotel(hotel_defaut_id), get_session(hotel_defaut_id) as session:
        # 7001 déjà intégrée -> doublon exclu
        r_dup = Reservation(rcode=7001, statut=StatutReservation.confirmee)
        # 7003 dossier PMS remplacé par la modification 7004 (décalage [j0, j2) -> [j1, j3))
        r_pms_mod = Reservation(rcode=7003, statut=StatutReservation.confirmee)
        # 7005 dossier PMS actif touché par annulation 7005 sur [j0, j2)
        r_pms_ann = Reservation(rcode=7005, statut=StatutReservation.confirmee)
        session.add_all([r_dup, r_pms_mod, r_pms_ann])
        session.flush()
        session.add_all(
            [
                Sejour(
                    reservation_id=r_dup.id,
                    chambre_id=ch1_id,
                    type_chambre_id=type_double_id,
                    date_debut=j0,
                    date_fin=j2,
                    prix_nuit_centimes=10000,
                ),
                Sejour(
                    reservation_id=r_pms_mod.id,
                    chambre_id=ch1_id,
                    type_chambre_id=type_double_id,
                    date_debut=j0,
                    date_fin=j2,
                    prix_nuit_centimes=10000,
                ),
                Sejour(
                    reservation_id=r_pms_ann.id,
                    chambre_id=ch2_id,
                    type_chambre_id=type_suite_id,
                    date_debut=j0,
                    date_fin=j2,
                    prix_nuit_centimes=18000,
                ),
                ReservationInternetIgnoree(hotel_id=hotel_defaut_id, rcode=7007, statut="nouvelle"),
            ]
        )
        session.commit()

    cache = {
        7001: _resa_wubook(code=7001, arrival=j0, departure=j2, amount=200.0),  # deja_integree -> exclue
        7002: _resa_wubook(
            code=7002,
            arrival=j0,
            departure=j2,
            amount=220.0,
            booked_rooms=[
                {
                    "room_id": 1001,
                    "roomdays": [
                        {"day": j0.strftime("%d/%m/%Y"), "price": 100.0, "rate_id": 1},
                        {"day": j1.strftime("%d/%m/%Y"), "price": 120.0, "rate_id": 1},
                    ],
                }
            ],
        ),  # nouvelle hors PMS (+1 j0, +1 j1)
        7004: _resa_wubook(
            code=7004,
            arrival=j1,
            departure=j3,
            modified_reservations=[7003],
            amount=200.0,
            booked_rooms=[
                {
                    "room_id": 1001,
                    "roomdays": [
                        {"day": j1.strftime("%d/%m/%Y"), "price": 100.0, "rate_id": 1},
                        {"day": j2.strftime("%d/%m/%Y"), "price": 100.0, "rate_id": 1},
                    ],
                }
            ],
        ),  # modifie 7003 ([j0,j2) -> [j1,j3)) => j0: -1, j1: 0, j2: +1
        7005: _resa_wubook(
            code=7005,
            status=5,
            arrival=j0,
            departure=j2,
            booked_rooms=[{"room_id": 1002, "roomdays": []}],
        ),  # annulation sur PMS actif => j0: -1, j1: -1 (Suite)
        7006: _resa_wubook(code=7006, status=5, arrival=j0, departure=j1),  # annulation absente PMS => delta 0
        7007: _resa_wubook(code=7007, arrival=j0, departure=j2),  # ignoree -> exclue
    }
    with contexte_hotel(hotel_defaut_id):
        ecrire_cache_reservations_internet(
            cache,
            telecharge_le=datetime(2026, 12, 20, 10, 0, tzinfo=UTC),
            hotel_id=hotel_defaut_id,
        )

    rep = await user.http_client.get(
        f"/api/v1/reservations-internet/consolidation?date_debut={j0.isoformat()}&date_fin={j4.isoformat()}",
        headers=headers,
    )
    assert rep.status_code == 200
    c = rep.json()
    assert c["cache_present"] is True
    assert c["compteurs"] == {
        "total_file_active": 4,
        "en_attente_nouvelles": 1,
        "en_attente_modifications": 1,
        "en_attente_annulations": 2,
        "ignorees": 1,
        "deja_integrees": 1,
        "doublons_rcode_exclus": 1,
    }
    assert c["rcodes_actifs"] == [7002, 7004, 7005, 7006]
    assert c["rcodes_nouvelles_hors_pms"] == [7002]
    assert c["rcodes_modifications_sur_pms"] == [7004]
    assert c["rcodes_annulations_sur_pms"] == [7005]

    par_jour = {ligne["jour"]: ligne for ligne in c["par_date"]}
    assert set(par_jour.keys()) == {j0.isoformat(), j1.isoformat(), j2.isoformat(), j3.isoformat()}

    # j0 : nouvelle +1 (10000), modif 7004 -1 (0 - 1), annul 7005 -1 (Suite) => delta = -1
    dj0 = par_jour[j0.isoformat()]
    assert dj0["nb_nouvelles"] == 1
    assert dj0["nb_modifications_sur_pms"] == 1
    assert dj0["nb_annulations"] == 2
    assert dj0["nb_annulations_sur_pms"] == 1
    assert dj0["chambres_nouvelles"] == 1
    assert dj0["chambres_modifications"] == 0
    assert dj0["chambres_annulations_sur_pms"] == 1
    assert dj0["delta_chambres_estime"] == -1
    assert dj0["montant_hebergement_nouvelles_centimes"] == 10000
    assert dj0["rcodes"] == [7002, 7004, 7005, 7006]
    types_j0 = {t["libelle"]: t for t in dj0["par_type_chambre"]}
    assert types_j0["Double Standard"]["chambres_nouvelles"] == 1
    assert types_j0["Suite Junior"]["chambres_annulations_sur_pms"] == 1

    # j1 : nouvelle +1 (12000), modif 7004 0 (1 - 1), annul 7005 -1 => delta = 0
    dj1 = par_jour[j1.isoformat()]
    assert dj1["delta_chambres_estime"] == 0
    assert dj1["montant_hebergement_nouvelles_centimes"] == 12000

    # j2 : modif 7004 +1 (1 - 0) => delta = +1
    dj2 = par_jour[j2.isoformat()]
    assert dj2["nb_modifications"] == 1
    assert dj2["delta_chambres_estime"] == 1
    assert dj2["rcodes"] == [7004]

    # j3 : aucun dossier actif
    assert par_jour[j3.isoformat()]["nb_dossiers_actifs"] == 0

    # Filtre jours_avec_activite_seulement=true
    rep_actifs = await user.http_client.get(
        f"/api/v1/reservations-internet/consolidation"
        f"?date_debut={j0.isoformat()}&date_fin={j4.isoformat()}&jours_avec_activite_seulement=true",
        headers=headers,
    )
    assert rep_actifs.status_code == 200
    assert [ligne["jour"] for ligne in rep_actifs.json()["par_date"]] == [
        j0.isoformat(),
        j1.isoformat(),
        j2.isoformat(),
    ]

    # Erreurs de fenêtre
    err_inv = await user.http_client.get(
        f"/api/v1/reservations-internet/consolidation?date_debut={j2.isoformat()}&date_fin={j0.isoformat()}",
        headers=headers,
    )
    assert err_inv.status_code == 400
    assert err_inv.json()["code"] == "periode_invalide"

    fin_longue = j0 + timedelta(days=367)
    err_long = await user.http_client.get(
        f"/api/v1/reservations-internet/consolidation?date_debut={j0.isoformat()}&date_fin={fin_longue.isoformat()}",
        headers=headers,
    )
    assert err_long.status_code == 400
    assert err_long.json()["code"] == "periode_trop_longue"


async def test_rcode_expose_et_filtre_sur_reservations_et_clients(
    user: NiceguiUser,
    base,
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = _preparer_cle(
        base,
        hotel_defaut_id,
        monkeypatch,
        scopes=[ScopeApi.reservations_read.value, ScopeApi.clients_read.value],
    )
    _, _, ch1_id, _ = _initialiser_catalogue_et_chambres(hotel_defaut_id)
    d0 = aujourd_hui_hotel() + timedelta(days=2)
    d1 = d0 + timedelta(days=2)

    with contexte_hotel(hotel_defaut_id), get_session(hotel_defaut_id) as session:
        client = Client(nom="Dupont Paul")
        session.add(client)
        session.flush()
        client_id = client.id
        r_wb = Reservation(
            client_id=client_id,
            rcode=8101,
            partenaire="Booking.com",
            statut=StatutReservation.confirmee,
            nom_occupant="Paul Dupont",
        )
        r_direct = Reservation(
            client_id=client_id,
            rcode=None,
            partenaire="Direct",
            statut=StatutReservation.confirmee,
            nom_occupant="Direct Sans Rcode",
        )
        session.add_all([r_wb, r_direct])
        session.flush()
        session.add_all(
            [
                Sejour(reservation_id=r_wb.id, chambre_id=ch1_id, date_debut=d0, date_fin=d1),
                Sejour(
                    reservation_id=r_direct.id,
                    chambre_id=ch1_id,
                    date_debut=d0 + timedelta(days=5),
                    date_fin=d0 + timedelta(days=7),
                ),
            ]
        )
        session.commit()

    # Liste complète : expose rcode (entier ou null)
    toutes = await user.http_client.get("/api/v1/reservations", headers=headers)
    assert toutes.status_code == 200
    items = toutes.json()["items"]
    assert len(items) == 2
    assert all("rcode" in item for item in items)
    assert {item["rcode"] for item in items} == {8101, None}

    # Filtre rcode seul et combiné avec jour / client_id
    f_seul = await user.http_client.get("/api/v1/reservations?rcode=8101", headers=headers)
    assert f_seul.status_code == 200
    assert f_seul.json()["total"] == 1
    assert f_seul.json()["items"][0]["rcode"] == 8101

    f_combo = await user.http_client.get(
        f"/api/v1/reservations?rcode=8101&jour={d0.isoformat()}&client_id={client_id}",
        headers=headers,
    )
    assert f_combo.status_code == 200
    assert f_combo.json()["total"] == 1
    assert f_combo.json()["items"][0]["rcode"] == 8101

    f_absent = await user.http_client.get("/api/v1/reservations?rcode=999999", headers=headers)
    assert f_absent.status_code == 200
    assert f_absent.json()["total"] == 0
    assert f_absent.json()["items"] == []

    # Clients avec inclure_reservations=true expose aussi rcode
    cl_rep = await user.http_client.get(
        f"/api/v1/clients/{client_id}?inclure_reservations=true",
        headers=headers,
    )
    assert cl_rep.status_code == 200
    assert {r["rcode"] for r in cl_rep.json()["reservations"]} == {8101, None}


async def test_auth_scopes_isolation_multitenant_et_confidentialite(
    user: NiceguiUser,
    base,
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _interdire_reseau_wubook(monkeypatch)
    # Clé sans reservations:read -> 403
    headers_sans_scope = _preparer_cle(
        base,
        hotel_defaut_id,
        monkeypatch,
        email="sans.scope@example.com",
        nom="Sans Scope",
        scopes=[ScopeApi.hotel_read.value, ScopeApi.dashboard_read.value],
    )
    # Clé avec uniquement reservations:read -> 200
    headers_a = _preparer_cle(
        base,
        hotel_defaut_id,
        monkeypatch,
        email="admin.a@example.com",
        nom="Clé A",
        scopes=[ScopeApi.reservations_read.value],
    )

    hotel_b = creer_hotel_avec_admin(
        nom="Hôtel WuBook B",
        slug="hotel-wubook-b",
        admin_email="admin.b@example.com",
        admin_nom="Admin B",
        admin_mot_de_passe=_MDP,
        verifier_droits=False,
    )
    hotel_b_id = hotel_b.hotel.id
    assert hotel_b_id is not None
    monkeypatch.setattr(api_cles, "current_user", lambda: hotel_b.admin)
    with contexte_hotel(hotel_b_id):
        definir_api_active(True, mot_de_passe_admin=_MDP)
        cle_b = creer_cle_api("Clé B", [ScopeApi.reservations_read.value], mot_de_passe_admin=_MDP)
    headers_b = {"Authorization": f"Bearer {cle_b.secret}"}

    # Sans jeton -> 401
    for chemin in (
        "/api/v1/reservations-internet",
        "/api/v1/reservations-internet/consolidation",
        "/api/v1/reservations-internet/9001",
    ):
        assert (await user.http_client.get(chemin)).status_code == 401
        r_scope = await user.http_client.get(chemin, headers=headers_sans_scope)
        assert r_scope.status_code == 403
        assert r_scope.json()["code"] == "scope_insuffisant"

    # Configurer token WuBook + données sensibles VCC/CB sur Hôtel A
    secret_token_wubook = "SUPER_SECRET_WUBOOK_TOKEN_123456"
    numero_carte = "4111222233334444"
    cvv_secret = "987"
    texte_vcc = "Carte virtuelle VCC balance 145.50 EUR"
    d0 = aujourd_hui_hotel() + timedelta(days=2)
    d1 = d0 + timedelta(days=2)

    with contexte_hotel(hotel_defaut_id):
        enregistrer_config_wubook_hotel(lcode="123456789", token=secret_token_wubook, hotel_id=hotel_defaut_id)
        with get_session(hotel_defaut_id) as session:
            session.add(TypeChambre(wubook_id=1001, libelle="Type Secret A", nom_raccourci="TSA"))
            session.add(Reservation(rcode=9002, statut=StatutReservation.confirmee, nom_occupant="Client A"))
            session.commit()
        ecrire_cache_reservations_internet(
            {
                9001: _resa_wubook(
                    code=9001,
                    arrival=d0,
                    departure=d1,
                    customer_name="Alice",
                    customer_surname="HotelA",
                    extra={
                        "cc_info": 1,
                        "cc_number": numero_carte,
                        "cc_cvv": cvv_secret,
                        "customer_notes": texte_vcc,
                        "status_reason": "Deleted by Payment Gateway response",
                        "channel_data": {
                            "paymodel": "merchant",
                            "vcc_additional_info": {
                                "vcc_valid_from": 1780272000,
                                "vcc_valid_til": 1780876800,
                                "vcc_balance": "145.50",
                                "vcc_currency_code": "EUR",
                            },
                        },
                    },
                ),
                9002: _resa_wubook(code=9002, arrival=d0, departure=d1, customer_name="Deja", customer_surname="A"),
            },
            telecharge_le=datetime(2026, 12, 20, 11, 0, tzinfo=UTC),
            hotel_id=hotel_defaut_id,
        )

    # Hôtel B : pas de 9001, même rcode 9002 mais avec son propre dossier/type
    with contexte_hotel(hotel_b_id):
        with get_session(hotel_b_id) as session:
            session.add(TypeChambre(wubook_id=1001, libelle="Type Hôtel B", nom_raccourci="THB"))
            session.commit()
        ecrire_cache_reservations_internet(
            {
                9002: _resa_wubook(code=9002, arrival=d0, departure=d1, customer_name="Bob", customer_surname="HotelB"),
            },
            telecharge_le=datetime(2026, 12, 20, 11, 5, tzinfo=UTC),
            hotel_id=hotel_b_id,
        )

    try:
        # Vérification non-exposition des secrets sur tous les endpoints
        for chemin in (
            "/api/v1/reservations-internet?statut_file=tous",
            "/api/v1/reservations-internet/9001",
            "/api/v1/reservations-internet/consolidation",
            "/api/v1/reservations?rcode=9002",
        ):
            rep = await user.http_client.get(chemin, headers=headers_a)
            assert rep.status_code == 200
            corps = rep.text
            for interdit in (
                secret_token_wubook,
                numero_carte,
                cvv_secret,
                texte_vcc,
                "virtual_card",
                "vcc_",
                "cc_number",
                "cc_cvv",
                "cc_info",
                "wubook_token",
                "Payment Gateway",
            ):
                assert interdit not in corps, f"Fuite potentielle ({interdit}) dans {chemin}"

        # Isolation multi-tenant : B ne voit pas 9001 et obtient son propre 9002
        liste_b = await user.http_client.get("/api/v1/reservations-internet?statut_file=tous", headers=headers_b)
        assert liste_b.status_code == 200
        assert [item["rcode"] for item in liste_b.json()["items"]] == [9002]
        assert liste_b.json()["items"][0]["nom_occupant"] == "Bob HotelB"
        assert liste_b.json()["items"][0]["deja_integree"] is False
        assert liste_b.json()["items"][0]["chambres"][0]["type_chambre"] == "Type Hôtel B"

        assert (await user.http_client.get("/api/v1/reservations-internet/9001", headers=headers_b)).status_code == 404

        detail_9002_a = (await user.http_client.get("/api/v1/reservations-internet/9002", headers=headers_a)).json()
        detail_9002_b = (await user.http_client.get("/api/v1/reservations-internet/9002", headers=headers_b)).json()
        assert detail_9002_a["nom_occupant"] == "Deja A"
        assert detail_9002_a["deja_integree"] is True
        assert detail_9002_a["chambres"][0]["type_chambre"] == "Type Secret A"
        assert detail_9002_b["nom_occupant"] == "Bob HotelB"
        assert detail_9002_b["deja_integree"] is False
        assert detail_9002_b["chambres"][0]["type_chambre"] == "Type Hôtel B"
    finally:
        vider_cache_reservations_internet(hotel_b_id)


async def test_pagination_ne_charge_que_les_reservations_demandees(
    user: NiceguiUser,
    base,
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sqlalchemy import event

    headers = _preparer_cle(base, hotel_defaut_id, monkeypatch, scopes=[ScopeApi.reservations_read.value])
    _, _, chambre, _ = _initialiser_catalogue_et_chambres(hotel_defaut_id)
    jour = date(2026, 8, 10)
    with get_session() as session:
        for i in range(5):
            r = Reservation(rcode=100 + i, partenaire=" Hôtel ", date_creation=datetime(2026, 7, i + 1, tzinfo=UTC))
            session.add(r)
            session.flush()
            debut = jour + timedelta(days=i - 2)
            session.add(
                Sejour(reservation_id=r.id, chambre_id=chambre, date_debut=debut, date_fin=debut + timedelta(days=2))
            )
        session.commit()

    charges = []

    def noter(reservation, context):
        charges.append(reservation.rcode)

    event.listen(Reservation, "load", noter)
    try:
        params = dict(date_debut=jour, date_fin=jour + timedelta(days=1), partenaire="hôtel", limit=1, offset=1)
        reponse = await user.http_client.get("/api/v1/reservations", params=params, headers=headers)
        assert reponse.status_code == 200
        assert reponse.json()["total"] == 2
        assert [r["rcode"] for r in reponse.json()["items"]] == [101]
        assert charges == [101]
        params["offset"] = 2
        vide = await user.http_client.get("/api/v1/reservations", params=params, headers=headers)
        assert vide.json() == {"items": [], "total": 2, "limit": 1, "offset": 2}
        assert charges == [101]
    finally:
        event.remove(Reservation, "load", noter)
