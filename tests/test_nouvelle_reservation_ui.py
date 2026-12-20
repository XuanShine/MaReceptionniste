from datetime import date, timedelta
from types import SimpleNamespace

from fetching_reservations import DatedBatch, FetchingReservations, _reservation
from handling_rooms import HandlingRooms, Room
from nicegui import ui
from nicegui.testing import User
from sqlmodel import Session, select
from wubook.handling_prices import HandlingPrices, PricingPlan
from wubook.updating_availability import RoomDay, UpdatingAvailability

from ma_receptionniste import reservation_wubook as rw
from ma_receptionniste.auth import register_user
from ma_receptionniste.facturation import format_euros
from ma_receptionniste.models import Reservation, Sejour
from ma_receptionniste.reservations_internet import (
    _assainir_payload_wubook,
    vider_cache_reservations_internet,
)
from ma_receptionniste.wubook import enregistrer_config_wubook_hotel, lire_config_wubook_hotel


def _chambre(**changements) -> Room:
    return Room.model_validate(
        {
            "id": 100,
            "name": "Double Standard",
            "shortname": "DBL",
            "occupancy": 2,
            "men": 2,
            "children": 0,
            "subroom": 0,
            "anchorate": 0,
            "price": 100.0,
            "availability": 2,
            "board": "nb",
            "boards": {"bb": {"dtype": 2, "value": 15.0}},
            "woodoo": 0,
            "dec_avail": 0,
            "min_price": 50.0,
            "max_price": 0.0,
            "rtype": 1,
            "rtype_name": "Room",
            **changements,
        }
    )


def _mock_lecture_wubook(monkeypatch, debut: date):
    rooms = [
        _chambre(id=100, name="Double Standard", shortname="DBL"),
        _chambre(
            id=101,
            name="Double Single Use",
            shortname="DSU",
            subroom=100,
            occupancy=1,
            men=1,
            children=0,
            price=80.0,
        ),
    ]
    monkeypatch.setattr(HandlingRooms, "fetch_rooms", lambda self: rooms)
    monkeypatch.setattr(
        UpdatingAvailability,
        "fetch_rooms_values",
        lambda self, dfrom, dto, rooms=None: {
            100: {
                debut + timedelta(days=i): RoomDay(avail=2, no_ota=0, booked=0)
                for i in range((dto - dfrom).days + 1)
            },
            101: {
                debut + timedelta(days=i): RoomDay(avail=2, no_ota=0, booked=0)
                for i in range((dto - dfrom).days + 1)
            },
        },
    )
    monkeypatch.setattr(
        HandlingPrices,
        "fetch_plan_prices",
        lambda self, pid, dfrom, dto, rooms=None: {
            100: {debut + timedelta(days=i): 100.0 for i in range((dto - dfrom).days + 1)},
            101: {debut + timedelta(days=i): 80.0 for i in range((dto - dfrom).days + 1)},
        },
    )
    monkeypatch.setattr(
        HandlingPrices,
        "get_pricing_plans",
        lambda self: [PricingPlan(id=231177, name="Tarif Direct", daily=1)],
    )

    class FauxServeur:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def fetch_opportunities(self, token, lcode, dfrom, dto):
            del token, lcode, dfrom, dto
            return (
                0,
                [{"oid": 5, "name": "Parking", "extra": 1, "perday": 0, "price": 15.0, "how": 3, "active": 1}],
            )

    monkeypatch.setattr(rw, "Wubook", lambda: SimpleNamespace(server=FauxServeur()))


async def _connecter(user: User, base, email: str = "resa-wb@hotel-panorama.fr") -> None:
    with Session(base) as session:
        register_user(session, email, "Réception", "panorama-wb", est_admin=True)
    await user.open("/login")
    user.find("Email").type(email)
    user.find("Mot de passe").type("panorama-wb")
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)


async def test_sans_wubook_clic_nouvelle_reservation_garde_fiche_locale_vide(user: User, base) -> None:
    await _connecter(user, base)
    user.find("Nouvelle réservation").click()
    await user.should_see("Fiche séjour", retries=30)
    with Session(base) as session:
        assert len(session.exec(select(Reservation)).all()) == 1

    await user.open("/nouvelle-reservation")
    await user.should_see("WuBook n'est pas configuré pour cet établissement.", retries=20)
    await user.should_see(marker="creer-reservation-locale")
    with Session(base) as session:
        assert len(session.exec(select(Reservation)).all()) == 1


async def test_avec_wubook_hors_prod_affiche_bandeau_et_bloque_envoi(user: User, base, monkeypatch) -> None:
    monkeypatch.setenv("APP_ENV", "staging")
    enregistrer_config_wubook_hotel(lcode="123456", token="token-test", plan_tarifaire_id=231177)
    _mock_lecture_wubook(monkeypatch, date.today())

    await _connecter(user, base)
    user.find("Nouvelle réservation").click()
    await user.should_see("Nouvelle réservation (WuBook)", retries=30)
    await user.should_see(marker="bandeau-wubook-hors-prod")
    await user.should_see("Double Standard", retries=20)
    await user.should_see("Double Single Use")
    await user.should_see("Virtuelle")
    await user.should_see("Parking")
    await user.should_see("Plan tarifaire : Tarif Direct")

    bouton = next(iter(user.find(marker="resa-wb-envoyer").elements))
    assert bouton.enabled is False

    with Session(base) as session:
        assert session.exec(select(Reservation)).all() == []


async def test_avec_wubook_prod_cree_sur_wubook_actualise_et_redirige(user: User, base, monkeypatch) -> None:
    vider_cache_reservations_internet()
    monkeypatch.setenv("APP_ENV", "prod")
    enregistrer_config_wubook_hotel(lcode="123456", token="token-prod", plan_tarifaire_id=231177)
    aujourd_hui = date.today()
    demain = aujourd_hui + timedelta(days=1)
    _mock_lecture_wubook(monkeypatch, aujourd_hui)

    appels_creation = []
    appels_download = []

    def faux_new_reservation(*args):
        appels_creation.append(args)
        return (0, {"rcode": 1800001234})

    monkeypatch.setattr(rw, "_appeler_new_reservation_wubook", faux_new_reservation)

    def faux_fetch_bookings(self, dfrom, dto, axis="created"):
        appels_download.append((dfrom, dto, axis))
        resa = _reservation(
            "fetch_bookings",
            _assainir_payload_wubook(
                {
                    "reservation_code": 1800001234,
                    "status": 1,
                    "was_modified": 0,
                    "modified_reservations": [],
                    "amount": 180.0,
                    "date_received_time": "20/12/2026 12:00:00",
                    "date_arrival": aujourd_hui.strftime("%d/%m/%Y"),
                    "date_departure": demain.strftime("%d/%m/%Y"),
                    "id_channel": 0,
                    "customer_name": "Claire",
                    "customer_surname": "Martin",
                    "ancillary": {"Origine": {"Source": "Salon Pro", "Application": "Ma Receptionniste"}},
                    "booked_rooms": [
                        {
                            "room_id": 100,
                            "roomdays": [{"day": aujourd_hui.strftime("%d/%m/%Y"), "price": 100.0, "rate_id": 0}],
                        }
                    ],
                }
            ),
        )
        return DatedBatch(reservations=(resa,) if dfrom <= resa.arrival <= dto else ())

    monkeypatch.setattr(FetchingReservations, "fetch_bookings", faux_fetch_bookings)

    await _connecter(user, base)
    user.find("Nouvelle réservation").click()
    await user.should_see("Double Standard", retries=30)

    # Sélection multi-chambres : Double (BB = 115€) + Virtuelle (NB = 80€) + Parking (15€) = 210€
    next(iter(user.find(marker="resa-wb-pension-100").elements)).set_value("bb")
    next(iter(user.find(marker="resa-wb-qte-100").elements)).set_value(1)
    next(iter(user.find(marker="resa-wb-qte-101").elements)).set_value(1)
    next(iter(user.find(marker="resa-wb-supp-5").elements)).set_value(1)

    await user.should_see(format_euros(21000), retries=20)

    # Modification manuelle du prix -> badge + note + bouton rétablir
    champ_montant = next(iter(user.find(marker="resa-wb-montant-final").elements))
    champ_montant.set_value(180.0)
    await user.should_see(marker="resa-wb-badge-prix-modifie", retries=10)
    await user.should_see(marker="resa-wb-motif-prix")
    await user.should_see(marker="resa-wb-retablir-prix")
    user.find(marker="resa-wb-retablir-prix").click()
    await user.should_not_see(marker="resa-wb-badge-prix-modifie", retries=10)
    assert champ_montant.value == 210.0

    # Reforcer à 180€ avec motif
    champ_montant.set_value(180.0)
    await user.should_see(marker="resa-wb-motif-prix", retries=10)
    next(iter(user.find(marker="resa-wb-motif-prix").elements)).set_value("Remise fidélité")

    # Source "Autre" -> champ précision affiché
    next(iter(user.find(marker="resa-wb-source").elements)).set_value("Autre")
    await user.should_see(marker="resa-wb-source-autre", retries=10)
    next(iter(user.find(marker="resa-wb-source-autre").elements)).set_value("Salon Pro")

    next(iter(user.find(marker="resa-wb-nom").elements)).set_value("Martin")
    next(iter(user.find(marker="resa-wb-prenom").elements)).set_value("Claire")
    next(iter(user.find(marker="resa-wb-telephone").elements)).set_value("0601020304")
    next(iter(user.find(marker="resa-wb-email").elements)).set_value("claire@example.com")

    user.find(marker="resa-wb-envoyer").click()

    await user.should_see("Réservations Internet", retries=30)
    await user.should_see("Réservation WuBook n° 1800001234 créée et liste actualisée.", retries=20)
    tableau = next(iter(user.find(ui.table).elements))
    assert len(tableau.rows) == 1
    ligne = tableau.rows[0]
    assert ligne["rcode"] == 1800001234
    assert ligne["canal"] == "Salon Pro"
    assert ligne["client"] == "Claire Martin"

    assert len(appels_creation) == 1
    assert len(appels_download) >= 1
    _, _, _, _, rooms, customer, amount, origin, ccard, _, guests, _, _, status = appels_creation[0]
    assert rooms == {"100": [1, "bb"], "101": [1, "nb"]}
    assert amount == 180.0
    assert origin == "Salon Pro"
    assert ccard == 0
    assert status == 1
    assert guests == {"men": 3, "children": 0}
    assert "Remise fidélité" in customer["notes"]
    assert "Source de l'appel : Autre (Salon Pro)" in customer["notes"]

    # Aucune écriture locale
    with Session(base) as session:
        assert session.exec(select(Reservation)).all() == []
        assert session.exec(select(Sejour)).all() == []

    vider_cache_reservations_internet()


async def test_parametres_charge_et_enregistre_plan_tarifaire_wubook(user: User, base, monkeypatch) -> None:
    enregistrer_config_wubook_hotel(lcode="123456", token="token-test", plan_tarifaire_id=0)
    monkeypatch.setattr(
        HandlingPrices,
        "get_pricing_plans",
        lambda self: [PricingPlan(id=231177, name="Tarif Direct Web", daily=1)],
    )

    await _connecter(user, base)
    await user.open("/parametres/informations-hotel")
    await user.should_see(marker="charger-plans-wubook", retries=20)

    user.find(marker="charger-plans-wubook").click()
    await user.should_see("2 plans tarifaires chargés.", retries=20)

    select_plan = next(iter(user.find(marker="wubook-plan-tarifaire").elements))
    assert 231177 in select_plan.options
    select_plan.set_value(231177)

    user.find(marker="enregistrer-wubook").click()
    await user.should_see("Configuration WuBook enregistrée.", retries=20)
    assert lire_config_wubook_hotel().plan_tarifaire_id == 231177
