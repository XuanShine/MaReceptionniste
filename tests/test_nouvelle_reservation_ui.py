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
from ma_receptionniste.email_hotel import EtatMessagerieHotel, ResultatEnvoiEmailHotel
from ma_receptionniste.facturation import format_euros
from ma_receptionniste.models import FournisseurEmail, Reservation, Sejour, StatutCompteEmail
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


def _mock_lecture_wubook(monkeypatch, debut: date, *, avail_100: int = 2, avail_102: int = 0):
    compteur_appels = {"rooms": 0, "dispo": 0, "prix": 0}
    rooms = [
        _chambre(id=100, name="Double Standard", shortname="DBL", occupancy=2, men=2),
        _chambre(
            id=101,
            name="Double Single Use",
            shortname="DSU",
            subroom=100,
            occupancy=1,
            men=1,
            children=0,
            price=80.0,
            boards={"bb": {"dtype": 2, "value": 12.0}},
        ),
        _chambre(
            id=102,
            name="Double Balcon",
            shortname="DBLC",
            occupancy=2,
            men=2,
            children=0,
            price=120.0,
            boards={},
        ),
    ]

    def faux_fetch_rooms(self):
        compteur_appels["rooms"] += 1
        return rooms

    def faux_fetch_values(self, dfrom, dto, rooms=None):
        compteur_appels["dispo"] += 1
        assert rooms == [100, 102], f"Chambres virtuelles interdites dans fetch_rooms_values : {rooms}"
        return {
            100: {
                debut + timedelta(days=i): RoomDay(avail=avail_100, no_ota=0, booked=0)
                for i in range((dto - dfrom).days + 1)
            },
            102: {
                debut + timedelta(days=i): RoomDay(avail=avail_102, no_ota=0, booked=0)
                for i in range((dto - dfrom).days + 1)
            },
        }

    def faux_fetch_prices(self, pid, dfrom, dto, rooms=None):
        compteur_appels["prix"] += 1
        return {
            100: {debut + timedelta(days=i): 100.0 for i in range((dto - dfrom).days + 1)},
            101: {debut + timedelta(days=i): 80.0 for i in range((dto - dfrom).days + 1)},
            102: {debut + timedelta(days=i): 120.0 for i in range((dto - dfrom).days + 1)},
        }

    monkeypatch.setattr(HandlingRooms, "fetch_rooms", faux_fetch_rooms)
    monkeypatch.setattr(UpdatingAvailability, "fetch_rooms_values", faux_fetch_values)
    monkeypatch.setattr(HandlingPrices, "fetch_plan_prices", faux_fetch_prices)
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
    return compteur_appels


def _etat_email_actif() -> EtatMessagerieHotel:
    return EtatMessagerieHotel(
        connecte=True,
        actif=True,
        statut=StatutCompteEmail.actif,
        fournisseur=FournisseurEmail.smtp,
        preset_smtp="ovh",
        adresse_email="reception@hotel-panorama.fr",
        nom_expediteur="Hôtel Panorama",
    )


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


async def test_avec_wubook_les_boutons_creent_un_brouillon_local_vide(user: User, base, monkeypatch) -> None:
    enregistrer_config_wubook_hotel(lcode="123456", token="token-test", plan_tarifaire_id=231177)
    compteur = _mock_lecture_wubook(monkeypatch, date.today())

    await _connecter(user, base)
    user.find("Nouvelle réservation").click()
    await user.should_see("Fiche séjour", retries=30)
    await user.should_see(marker="client-vide")

    await user.open("/reservations")
    user.find(marker="creer-reservation").click()
    await user.should_see("Fiche séjour", retries=30)
    await user.should_see(marker="client-vide")

    assert compteur == {"rooms": 0, "dispo": 0, "prix": 0}
    with Session(base) as session:
        reservations = session.exec(select(Reservation)).all()
        assert len(reservations) == 2
        assert all(reservation.client_id is None for reservation in reservations)
        assert session.exec(select(Sejour)).all() == []


async def test_avec_wubook_ouverture_masque_formulaire_et_actualiser_affiche_tableau(
    user: User, base, monkeypatch
) -> None:
    monkeypatch.setenv("APP_ENV", "staging")
    enregistrer_config_wubook_hotel(lcode="123456", token="token-test", plan_tarifaire_id=231177)
    compteur = _mock_lecture_wubook(monkeypatch, date.today(), avail_100=2, avail_102=0)

    await _connecter(user, base)
    await user.open("/nouvelle-reservation")
    await user.should_see("Nouvelle réservation (WuBook)", retries=30)
    await user.should_see(marker="bandeau-wubook-hors-prod")
    await user.should_see(marker="resa-wb-rechercher")

    # Aucun appel WuBook automatique et formulaire masqué à l'ouverture
    assert compteur == {"rooms": 0, "dispo": 0, "prix": 0}
    await user.should_not_see(marker="resa-wb-formulaire")
    conteneur = next(
        el for el in user.client.elements.values() if "resa-wb-formulaire" in el._markers
    )
    assert conteneur.visible is False

    # Clic sur Actualiser -> charge WuBook et affiche le tableau
    user.find(marker="resa-wb-rechercher").click()
    await user.should_see("1 personne", retries=20)
    assert compteur == {"rooms": 1, "dispo": 1, "prix": 1}
    assert conteneur.visible is True
    await user.should_see("2 personnes")
    await user.should_see("Double Standard")
    await user.should_see("Double Single Use")
    await user.should_see("Double Balcon")
    await user.should_see("Virtuelle")
    await user.should_see("Parking")
    await user.should_see("Plan tarifaire : Tarif Direct")

    # Vérification de l'ordre des lignes : capacité croissante, prix décroissant
    marqueurs_lignes = [
        el.props["data-testid"] if "data-testid" in el.props else next(iter(el._markers))
        for el in user.client.elements.values()
        if any(m.startswith("resa-wb-ligne-") for m in el._markers)
    ]
    assert marqueurs_lignes == [
        "resa-wb-ligne-101-bb",   # 1 pers : 92 €
        "resa-wb-ligne-101-nb",   # 1 pers : 80 €
        "resa-wb-ligne-102-nb",   # 2 pers : 120 € (dispo 0)
        "resa-wb-ligne-100-bb",   # 2 pers : 115 €
        "resa-wb-ligne-100-nb",   # 2 pers : 100 €
    ]

    # Dispo <= 0 affichée en rouge
    badge_zero = next(iter(user.find(marker="resa-wb-dispo-102-nb").elements))
    assert badge_zero.props.get("color") == "negative-soft"
    assert badge_zero.props.get("text-color") == "negative"

    # Champs adresse, code postal et ville retirés
    for marque_retiree in ("resa-wb-adresse", "resa-wb-cp", "resa-wb-ville"):
        assert not any(marque_retiree in el._markers for el in user.client.elements.values())

    # Case e-mail désactivée car messagerie hôtel non configurée
    case_email = next(iter(user.find(marker="resa-wb-envoyer-email").elements))
    assert case_email.enabled is False

    # Bouton envoi désactivé hors prod
    bouton = next(iter(user.find(marker="resa-wb-envoyer").elements))
    assert bouton.enabled is False

    with Session(base) as session:
        assert session.exec(select(Reservation)).all() == []


async def test_second_actualiser_purge_sauf_source_et_client(user: User, base, monkeypatch) -> None:
    monkeypatch.setenv("APP_ENV", "prod")
    enregistrer_config_wubook_hotel(lcode="123456", token="token-prod", plan_tarifaire_id=231177)
    _mock_lecture_wubook(monkeypatch, date.today())
    import ma_receptionniste.pages.nouvelle_reservation as page_nr

    monkeypatch.setattr(page_nr, "etat_messagerie_hotel", lambda: _etat_email_actif())

    await _connecter(user, base)
    await user.open("/nouvelle-reservation")
    user.find(marker="resa-wb-rechercher").click()
    await user.should_see("1 personne", retries=20)

    # Remplit sélections, supplément, prix forcé, case mail, ET source + client
    user.find(marker="resa-wb-plus-100-bb").click()
    await user.should_see(marker="resa-wb-bloc-occupation", retries=10)
    next(iter(user.find(marker="resa-wb-supp-5").elements)).set_value(1)
    next(iter(user.find(marker="resa-wb-montant-final").elements)).set_value(99.0)
    next(iter(user.find(marker="resa-wb-motif-prix").elements)).set_value("Remise")
    next(iter(user.find(marker="resa-wb-envoyer-email").elements)).set_value(True)

    next(iter(user.find(marker="resa-wb-source").elements)).set_value("Autre")
    await user.should_see(marker="resa-wb-source-autre", retries=10)
    next(iter(user.find(marker="resa-wb-source-autre").elements)).set_value("Partenaire")
    next(iter(user.find(marker="resa-wb-nom").elements)).set_value("Durand")
    next(iter(user.find(marker="resa-wb-prenom").elements)).set_value("Luc")
    next(iter(user.find(marker="resa-wb-telephone").elements)).set_value("0611223344")
    next(iter(user.find(marker="resa-wb-email").elements)).set_value("luc@example.com")
    next(iter(user.find(marker="resa-wb-notes").elements)).set_value("Lit bébé souhaité")

    # Second clic sur Actualiser -> purge sélections/suppléments/prix/mail, conserve source & client
    user.find(marker="resa-wb-rechercher").click()
    await user.should_not_see(marker="resa-wb-bloc-occupation", retries=20)

    assert next(iter(user.find(marker="resa-wb-qte-100-bb").elements)).text == "0"
    assert next(iter(user.find(marker="resa-wb-supp-5").elements)).value == 0
    assert next(iter(user.find(marker="resa-wb-montant-final").elements)).value == 0.0
    assert next(
        el for el in user.client.elements.values() if "resa-wb-motif-prix" in el._markers
    ).value == ""
    assert next(iter(user.find(marker="resa-wb-envoyer-email").elements)).value is False
    bloc_occ = next(
        el for el in user.client.elements.values() if "resa-wb-bloc-occupation" in el._markers
    )
    assert bloc_occ.visible is False

    # Informations source & client conservées
    assert next(iter(user.find(marker="resa-wb-source").elements)).value == "Autre"
    assert next(iter(user.find(marker="resa-wb-source-autre").elements)).value == "Partenaire"
    assert next(iter(user.find(marker="resa-wb-nom").elements)).value == "Durand"
    assert next(iter(user.find(marker="resa-wb-prenom").elements)).value == "Luc"
    assert next(iter(user.find(marker="resa-wb-telephone").elements)).value == "0611223344"
    assert next(iter(user.find(marker="resa-wb-email").elements)).value == "luc@example.com"
    assert next(iter(user.find(marker="resa-wb-notes").elements)).value == "Lit bébé souhaité"


async def test_avec_wubook_prod_surbooking_multi_pension_et_email_confirmation(
    user: User, base, monkeypatch
) -> None:
    vider_cache_reservations_internet()
    monkeypatch.setenv("APP_ENV", "prod")
    enregistrer_config_wubook_hotel(lcode="123456", token="token-prod", plan_tarifaire_id=231177)
    aujourd_hui = date.today()
    demain = aujourd_hui + timedelta(days=1)
    _mock_lecture_wubook(monkeypatch, aujourd_hui, avail_100=2, avail_102=0)

    import ma_receptionniste.pages.nouvelle_reservation as page_nr

    monkeypatch.setattr(page_nr, "etat_messagerie_hotel", lambda: _etat_email_actif())

    appels_creation = []
    appels_emails = []
    appels_download = []

    def faux_new_reservation(*args):
        appels_creation.append(args)
        return (0, {"rcode": 1800001234})

    def faux_envoi_email(**kwargs):
        appels_emails.append(kwargs)
        return ResultatEnvoiEmailHotel(
            destinataires_effectifs=(kwargs["destinataire"],),
            redirige_staging=False,
            destinataires_originaux=(kwargs["destinataire"],),
        )

    monkeypatch.setattr(rw, "_appeler_new_reservation_wubook", faux_new_reservation)
    monkeypatch.setattr(rw, "envoyer_email_hotel", faux_envoi_email)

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
                    "amount": 300.0,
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
    await user.open("/nouvelle-reservation")
    await user.should_see(marker="resa-wb-rechercher", retries=30)
    user.find(marker="resa-wb-rechercher").click()
    await user.should_see("Double Standard", retries=20)

    # Double Standard BB (115 €) + refus de cumuler NB sur la même chambre 100
    user.find(marker="resa-wb-plus-100-bb").click()
    user.find(marker="resa-wb-plus-100-nb").click()
    await user.should_see("WuBook n'accepte qu'une seule pension par chambre", retries=10)
    assert next(iter(user.find(marker="resa-wb-qte-100-nb").elements)).text == "0"

    # Double Single Use NB (80 €) + Double Balcon NB (120 €, dispo 0 -> surbooking) + Parking (15 €) = 330 €
    user.find(marker="resa-wb-plus-101-nb").click()
    user.find(marker="resa-wb-plus-102-nb").click()
    next(iter(user.find(marker="resa-wb-supp-5").elements)).set_value(1)

    await user.should_see(format_euros(33000), retries=20)
    await user.should_see("Dépasse dispo", retries=10)
    await user.should_see("surbooking autorisé", retries=10)

    # Modification manuelle du prix -> badge + motif + bouton rétablir
    champ_montant = next(iter(user.find(marker="resa-wb-montant-final").elements))
    champ_montant.set_value(300.0)
    await user.should_see(marker="resa-wb-badge-prix-modifie", retries=10)
    next(iter(user.find(marker="resa-wb-motif-prix").elements)).set_value("Remise fidélité")

    # Source "Autre" -> champ précision
    next(iter(user.find(marker="resa-wb-source").elements)).set_value("Autre")
    await user.should_see(marker="resa-wb-source-autre", retries=10)
    next(iter(user.find(marker="resa-wb-source-autre").elements)).set_value("Salon Pro")

    next(iter(user.find(marker="resa-wb-nom").elements)).set_value("Martin")
    next(iter(user.find(marker="resa-wb-prenom").elements)).set_value("Claire")
    next(iter(user.find(marker="resa-wb-telephone").elements)).set_value("0601020304")
    next(iter(user.find(marker="resa-wb-notes").elements)).set_value("Arrivée vers 18h")

    # Cocher l'e-mail sans adresse client bloque AVANT tout appel WuBook
    next(iter(user.find(marker="resa-wb-envoyer-email").elements)).set_value(True)
    user.find(marker="resa-wb-envoyer").click()
    await user.should_see("Renseignez une adresse e-mail client valide", retries=10)
    assert appels_creation == []

    # Renseigner l'e-mail et valider
    next(iter(user.find(marker="resa-wb-email").elements)).set_value("claire@example.com")
    user.find(marker="resa-wb-envoyer").click()

    await user.should_see("Réservations Internet", retries=30)
    await user.should_see("e-mail de confirmation envoyé", retries=20)
    tableau = next(iter(user.find(ui.table).elements))
    assert len(tableau.rows) == 1
    ligne = tableau.rows[0]
    assert ligne["rcode"] == 1800001234
    assert ligne["canal"] == "Salon Pro"
    assert ligne["client"] == "Claire Martin"

    assert len(appels_creation) == 1
    assert len(appels_emails) == 1
    assert len(appels_download) >= 1
    _, _, _, _, rooms, customer, amount, origin, ccard, _, guests, _, ignore_avail, status = appels_creation[0]
    assert rooms == {"100": [1, "bb"], "101": [1, "nb"], "102": [1, "nb"]}
    assert amount == 300.0
    assert origin == "Salon Pro"
    assert ccard == 0
    assert ignore_avail == 1
    assert status == 1
    assert guests == {"men": 5, "children": 0}
    assert "Remise fidélité" in customer["notes"]
    assert "Source de l'appel : Autre (Salon Pro)" in customer["notes"]
    assert "Surbooking forcé" in customer["notes"]

    mail = appels_emails[0]
    assert mail["destinataire"] == "claire@example.com"
    assert "1800001234" in mail["sujet"]
    assert "Arrivée vers 18h" in mail["texte"]
    assert "Remise fidélité" not in mail["texte"]
    assert "Prix modifié" not in mail["texte"]
    assert "Surbooking" not in mail["texte"]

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


async def test_compteur_met_a_jour_disponibilites_liees_reelles_et_virtuelles(
    user: User, base, monkeypatch
) -> None:
    monkeypatch.setenv("APP_ENV", "prod")
    enregistrer_config_wubook_hotel(lcode="123456", token="token-prod", plan_tarifaire_id=231177)
    _mock_lecture_wubook(monkeypatch, date.today(), avail_100=2, avail_102=0)

    await _connecter(user, base)
    await user.open("/nouvelle-reservation")
    user.find(marker="resa-wb-rechercher").click()
    await user.should_see("1 personne", retries=20)

    def etat_dispo(suffixe: str) -> tuple[str, str]:
        b = next(iter(user.find(marker=f"resa-wb-dispo-{suffixe}").elements))
        return b.text, str(b.props.get("text-color"))

    def depasse_visible(suffixe: str) -> bool:
        lbl = next(iter(user.find(marker=f"resa-wb-qte-{suffixe}").elements))
        return "text-negative" in lbl._classes

    pool_100 = ("100-bb", "100-nb", "101-bb", "101-nb")
    for cle in pool_100:
        assert etat_dispo(cle) == ("2", "positive")
    assert etat_dispo("102-nb") == ("0", "negative")

    # +1 sur la chambre réelle 100-bb -> les 4 lignes du pool passent à 1 (vert), 102 reste à 0
    user.find(marker="resa-wb-plus-100-bb").click()
    for cle in pool_100:
        assert etat_dispo(cle) == ("1", "positive")
    assert etat_dispo("102-nb") == ("0", "negative")
    assert not depasse_visible("100-bb")

    # +1 sur la chambre virtuelle liée 101-nb -> les 4 lignes du pool passent à 0 (rouge)
    user.find(marker="resa-wb-plus-101-nb").click()
    for cle in pool_100:
        assert etat_dispo(cle) == ("0", "negative")
    assert not depasse_visible("100-bb")
    assert not depasse_visible("101-nb")

    # +1 supplémentaire sur 101-nb (surbooking) -> -1 (rouge) et "Dépasse dispo" sur les lignes sélectionnées
    user.find(marker="resa-wb-plus-101-nb").click()
    for cle in pool_100:
        assert etat_dispo(cle) == ("-1", "negative")
    assert depasse_visible("100-bb")
    assert depasse_visible("101-nb")
    assert not depasse_visible("100-nb")

    # -1 sur 100-bb -> remonte à 0 (rouge), plus de dépassement
    user.find(marker="resa-wb-moins-100-bb").click()
    for cle in pool_100:
        assert etat_dispo(cle) == ("0", "negative")
    assert not depasse_visible("101-nb")

    # -1 sur 101-nb -> remonte à 1 (vert)
    user.find(marker="resa-wb-moins-101-nb").click()
    for cle in pool_100:
        assert etat_dispo(cle) == ("1", "positive")
    assert etat_dispo("102-nb") == ("0", "negative")
