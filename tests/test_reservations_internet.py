from datetime import UTC, date, datetime, timedelta
from uuid import uuid4
from xmlrpc.client import Fault

import pytest
from fetching_reservations import (
    FETCH_CAP,
    DatedBatch,
    FetchingReservations,
    _reservation,
)
from fetching_reservations import (
    Reservation as WubookReservation,
)
from handling_rooms import HandlingRooms, Room
from sqlmodel import Session, select

from ma_receptionniste import reservations_internet
from ma_receptionniste.auth import register_user
from ma_receptionniste.consultations import fiche_sejour
from ma_receptionniste.facturation import (
    SelectionFacture,
    aujourd_hui_hotel,
    destinataire_de_sejour,
    emettre_facture,
    format_euros,
    preparer_apercu,
    preparer_devis,
)
from ma_receptionniste.models import (
    AnnulationInternetTraitee,
    CategorieLigne,
    Chambre,
    ChambreChambreVirtuelle,
    ChambreVirtuelle,
    Client,
    Consommation,
    IdentiteFacturation,
    ModePaiement,
    ModeReglement,
    Produit,
    RegimeTVA,
    Reservation,
    Sejour,
    StatutReservation,
    TypeChambre,
)
from ma_receptionniste.reservations_internet import (
    PLAFOND_APPELS_AUTO,
    PLAFOND_APPELS_MANUEL,
    STATUT_RESERVATION_INTERNET,
    ErreurImportInternet,
    QuotaWubookAtteint,
    StatutReservationInternet,
    _assainir_payload_wubook,
    _ClientWubook,
    _planifier_tranches,
    classer_reservation_wubook,
    definir_reservation_internet_ignoree,
    ecrire_cache_reservations_internet,
    enregistrer_reservation_internet,
    ignorer_alerte_annulation_wubook,
    lister_reservations_internet,
    obtenir_reservation_internet,
    preparer_brouillon_internet,
    telecharger_reservations_wubook,
    traiter_annulation_internet,
    vider_cache_reservations_internet,
)
from ma_receptionniste.taxes_sejour import synchroniser_taxes_sejour_en_session
from ma_receptionniste.wubook import ImportWubookImpossible, enregistrer_config_wubook_hotel


@pytest.fixture(autouse=True)
def nettoyer_cache():
    vider_cache_reservations_internet()
    yield
    vider_cache_reservations_internet()


def _payload_wubook(
    *,
    code: int = 1793181697,
    status: int = 1,
    arrival: date | None = None,
    departure: date | None = None,
    was_modified: int = 0,
    modified_reservations: list[int] | None = None,
    id_channel: int = 2,
    room_id: int = 329039,
    amount: float = 120.0,
    customer_name: str = "Alice",
    customer_surname: str = "Dupont",
    extra: dict | None = None,
) -> dict:
    debut = arrival or date.today()
    fin = departure or (debut + timedelta(days=2))
    payload: dict = {
        "reservation_code": code,
        "status": status,
        "was_modified": was_modified,
        "modified_reservations": modified_reservations or [],
        "amount": amount,
        "date_received_time": "28/10/2026 11:01:37",
        "date_arrival": debut.strftime("%d/%m/%Y"),
        "date_departure": fin.strftime("%d/%m/%Y"),
        "id_channel": id_channel,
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
        payload["deleted_advance"] = 3
        payload["deleted_from"] = 8 if was_modified else 3
    if extra:
        payload.update(extra)
    return payload


def _resa_wubook(**kwargs) -> WubookReservation:
    return _reservation("fetch_bookings", _assainir_payload_wubook(_payload_wubook(**kwargs)))


def test_client_wubook_assainit_fount_timestamps_vcc_et_modifications_multiples() -> None:
    payload_hexa = _payload_wubook(
        code=1793181701,
        modified_reservations=[1790000001, 1790000002],
        extra={
            "fount": "1946abbfb5d94fb6961da5eb657408e3",
            "channel_data": {
                "paymodel": "merchant",
                "vcc_additional_info": {
                    "vcc_valid_from": 1780272000,
                    "vcc_valid_til": "1780876800",
                    "vcc_balance": "145.50",
                    "vcc_currency_code": "EUR",
                },
            },
        },
    )
    payload_texte = _payload_wubook(
        code=1793181702,
        extra={
            "fount": "Direct / Site web",
            "channel_data": {
                "vcc_additional_info": {
                    "vcc_valid_from": "10/06/2026",
                    "vcc_valid_til": 0,
                }
            },
        },
    )
    payload_numerique = _payload_wubook(code=1793181703, extra={"fount": "42"})

    assaini = _assainir_payload_wubook(payload_hexa)
    assert isinstance(assaini, dict)
    assert assaini["fount"] is None
    assert assaini["fount_raw"] == "1946abbfb5d94fb6961da5eb657408e3"
    assert assaini["modified_reservations"] == [1790000001]
    assert assaini["channel_data"]["vcc_additional_info"] == {
        "vcc_valid_from": "01/06/2026",
        "vcc_valid_til": "08/06/2026",
        "vcc_balance": 145.5,
        "vcc_currency_code": "EUR",
    }
    assert payload_hexa["fount"] == "1946abbfb5d94fb6961da5eb657408e3"
    assaini_numerique = _assainir_payload_wubook(payload_numerique)
    assert assaini_numerique["fount"] == 42
    assert assaini_numerique["fount_raw"] == "42"
    for valeur_vide in ("", "0", 0):
        assaini_vide = _assainir_payload_wubook(_payload_wubook(code=1793181704, extra={"fount": valeur_vide}))
        assert "fount_raw" not in assaini_vide

    class _FauxServeur:
        def fetch_bookings(self, token: str, lcode: str, dfrom: str, dto: str, axis: int, import_rooms: int):
            return (0, [payload_hexa, payload_texte, payload_numerique])

    client = _ClientWubook()
    client.token = "token-test"
    client.lcode = "123456"
    client.server = _FauxServeur()

    lot = client.fetch_bookings(date(2026, 6, 1), date(2026, 6, 30), axis="arrival")
    resa_hexa, resa_texte, resa_numerique = lot.reservations
    assert resa_hexa.fount is None
    assert resa_hexa.rest["fount_raw"] == "1946abbfb5d94fb6961da5eb657408e3"
    assert resa_hexa.modification.replaces == 1790000001
    assert resa_hexa.channel_data is not None
    assert resa_hexa.channel_data.virtual_card is not None
    assert resa_hexa.channel_data.virtual_card.valid_from == date(2026, 6, 1)
    assert resa_hexa.channel_data.virtual_card.valid_to == date(2026, 6, 8)
    assert resa_hexa.channel_data.virtual_card.balance == 145.50

    assert resa_texte.fount is None
    assert resa_texte.rest["fount_raw"] == "Direct / Site web"
    assert resa_texte.channel_data is not None
    assert resa_texte.channel_data.virtual_card is not None
    assert resa_texte.channel_data.virtual_card.valid_from == date(2026, 6, 10)
    assert resa_texte.channel_data.virtual_card.valid_to is None

    assert resa_numerique.fount == 42
    assert resa_numerique.rest["fount_raw"] == "42"


@pytest.mark.parametrize("reponse_liste", [False, True])
def test_client_wubook_lit_une_reservation_remplacee_par_code(reponse_liste: bool) -> None:
    code = 1790000001
    ancienne = _payload_wubook(
        code=code, status=5, was_modified=1, modified_reservations=[code], extra={"fount": "Site web"}
    )

    class FauxServeur:
        def fetch_booking(self, token: str, lcode: str, rcode: int, ancillary: int):
            assert rcode == code
            return 0, [ancienne] if reponse_liste else ancienne

    client = _ClientWubook()
    client.token = "token-test"
    client.lcode = "123456"
    client.server = FauxServeur()

    reservation = client.fetch_booking(code)
    assert reservation.code == code
    assert reservation.modification.superseded
    assert reservation.modification.replaces == code
    assert reservation.fount is None
    assert reservation.rest["fount_raw"] == "Site web"


def test_classification_des_statuts_wubook() -> None:
    assert classer_reservation_wubook(_resa_wubook(status=1)) == StatutReservationInternet.nouvelle
    assert classer_reservation_wubook(_resa_wubook(status=4)) == StatutReservationInternet.nouvelle
    assert STATUT_RESERVATION_INTERNET[StatutReservationInternet.nouvelle] == ("Nouvelle réservation", "ardoise")

    assert (
        classer_reservation_wubook(_resa_wubook(status=1, modified_reservations=[111]))
        == StatutReservationInternet.modification
    )
    assert (
        classer_reservation_wubook(_resa_wubook(status=4, modified_reservations=[111]))
        == StatutReservationInternet.modification
    )
    assert STATUT_RESERVATION_INTERNET[StatutReservationInternet.modification] == ("Modification", "warning")

    assert classer_reservation_wubook(_resa_wubook(status=5, was_modified=1, modified_reservations=[999])) is None
    assert classer_reservation_wubook(_resa_wubook(status=5, was_modified=0)) == StatutReservationInternet.annulation
    assert classer_reservation_wubook(_resa_wubook(status=6, was_modified=0)) == StatutReservationInternet.annulation
    assert STATUT_RESERVATION_INTERNET[StatutReservationInternet.annulation] == ("Annulation", "negative")

    assert classer_reservation_wubook(_resa_wubook(status=2)) is None
    assert classer_reservation_wubook(_resa_wubook(status=3)) is None


def test_telecharger_et_lister_filtre_dates_planning_et_resout_chambres(base, monkeypatch) -> None:
    aujourd_hui = date(2026, 11, 29)
    veille = aujourd_hui - timedelta(days=1)
    avant_veille = aujourd_hui - timedelta(days=2)

    with Session(base) as session:
        client = Client(nom="Existant")
        double = TypeChambre(libelle="Double Éco", wubook_id=329039)
        session.add_all([client, double])
        session.flush()
        virtuelle = ChambreVirtuelle(
            type_chambre_id=double.id,
            nom_raccourci="SGL",
            prix_defaut=70,
            prix_mini=50,
            wubook_id=405127,
        )
        session.add(virtuelle)
        session.add_all(
            [
                Reservation(client_id=client.id, rcode=1001, statut=StatutReservation.confirmee),
                Reservation(client_id=client.id, rcode=1002, statut=StatutReservation.confirmee),
                Reservation(client_id=client.id, rcode=1003, statut=StatutReservation.annulee),
            ]
        )
        session.commit()

    reservations_api = [
        _resa_wubook(code=2001, status=1, arrival=veille, id_channel=2, room_id=329039, amount=140.0),
        _resa_wubook(
            code=2002,
            status=4,
            arrival=aujourd_hui,
            id_channel=0,
            room_id=405127,
            amount=75.5,
            extra={"fount": "wowowowowowwowowowowowowwowowowo"},
        ),
        _resa_wubook(
            code=2003,
            status=1,
            arrival=aujourd_hui + timedelta(days=3),
            modified_reservations=[2000],
            id_channel=1,
            room_id=329039,
        ),
        # Ancienne remplacée : masquée
        _resa_wubook(
            code=2000,
            status=5,
            was_modified=1,
            modified_reservations=[2000],
            arrival=aujourd_hui + timedelta(days=3),
        ),
        # Annulation sans dossier local -> visible
        _resa_wubook(code=2004, status=5, was_modified=0, arrival=aujourd_hui + timedelta(days=1), id_channel=43),
        # Annulation d'un dossier encore actif en base -> visible
        _resa_wubook(code=1002, status=5, was_modified=0, arrival=aujourd_hui + timedelta(days=2)),
        # Annulation déjà annulée en base -> masquée
        _resa_wubook(code=1003, status=5, was_modified=0, arrival=aujourd_hui + timedelta(days=2)),
        # Nouvelle déjà importée dans le planning -> masquée
        _resa_wubook(code=1001, status=1, arrival=aujourd_hui + timedelta(days=2)),
        # Trop ancienne (< veille) -> masquée
        _resa_wubook(code=2005, status=1, arrival=avant_veille),
        # En attente / refusée -> masquée
        _resa_wubook(code=2006, status=2, arrival=aujourd_hui),
        _resa_wubook(code=2007, status=3, arrival=aujourd_hui),
    ]

    appels: list[tuple[date, date, str]] = []

    def faux_fetch_bookings(self, dfrom: date, dto: date, *, axis: str = "created") -> DatedBatch:
        appels.append((dfrom, dto, axis))
        return DatedBatch(reservations=tuple(reservations_api))

    enregistrer_config_wubook_hotel(lcode="123456", token="token-test")
    monkeypatch.setattr(FetchingReservations, "fetch_bookings", faux_fetch_bookings)

    total = telecharger_reservations_wubook(aujourd_hui=aujourd_hui, horizon_jours=30)
    assert total == len(reservations_api)
    assert appels == [(veille, aujourd_hui + timedelta(days=30), "arrival")]

    lignes, telecharge_le = lister_reservations_internet(aujourd_hui=aujourd_hui)
    assert telecharge_le is not None
    assert [ligne["rcode"] for ligne in lignes] == [2001, 2002, 2004, 1002, 2003]

    par_rcode = {ligne["rcode"]: ligne for ligne in lignes}
    assert par_rcode[2001]["statut_label"] == "Nouvelle réservation"
    assert par_rcode[2001]["couleur"] == "ardoise"
    assert par_rcode[2001]["canal"] == "Booking.com"
    assert par_rcode[2001]["chambres"] == "Double Éco"
    assert par_rcode[2001]["montant_centimes"] == 14000

    assert par_rcode[2002]["statut_label"] == "Nouvelle réservation"
    assert par_rcode[2002]["canal"] == "WooDoo Online Reception"
    assert par_rcode[2002]["chambres"] == "SGL"
    assert par_rcode[2002]["montant_centimes"] == 7550

    assert par_rcode[2003]["statut_label"] == "Modification"
    assert par_rcode[2003]["couleur"] == "warning"
    assert par_rcode[2003]["remplace_rcode"] == 2000
    assert par_rcode[2003]["canal"] == "Expedia"

    assert par_rcode[2004]["statut_label"] == "Annulation"
    assert par_rcode[2004]["couleur"] == "negative"
    assert par_rcode[2004]["canal"] == "Airbnb"

    assert obtenir_reservation_internet(2001) is not None
    assert obtenir_reservation_internet(999999) is None


def test_modifier_remonte_une_version_hors_cache_et_revalide_la_chambre(base, monkeypatch) -> None:
    debut = date.today()
    with Session(base) as session:
        double = TypeChambre(libelle="Double", wubook_id=329039)
        dossier = Reservation(rcode=9301)
        session.add_all([double, dossier])
        session.flush()
        chambre = Chambre(nom="101", position=1, type_chambre_id=double.id)
        autre = Chambre(nom="102", position=2, type_chambre_id=double.id)
        session.add_all([chambre, autre])
        session.flush()
        dossier_id, chambre_id, autre_id = dossier.id, chambre.id, autre.id
        session.add(
            Sejour(
                reservation_id=dossier_id,
                chambre_id=chambre_id,
                date_debut=debut,
                date_fin=debut + timedelta(days=2),
            )
        )
        session.commit()

    courante = _resa_wubook(code=9303, arrival=debut + timedelta(days=1), modified_reservations=[9302])
    intermediaire = _resa_wubook(code=9302, status=5, was_modified=1, modified_reservations=[9301])
    enregistrer_config_wubook_hotel(lcode="123456", token="token-test")
    monkeypatch.setattr(
        FetchingReservations, "fetch_bookings", lambda *args, **kwargs: DatedBatch(reservations=(courante,))
    )
    lectures = []

    def lire_version(_client, code):
        lectures.append(code)
        return intermediaire

    monkeypatch.setattr(FetchingReservations, "fetch_booking", lire_version)
    periodes = []
    monkeypatch.setattr(
        reservations_internet, "signaler_modification_disponibilites", lambda *dates: periodes.append(dates)
    )
    telecharger_reservations_wubook(aujourd_hui=debut, horizon_jours=5)

    brouillon = preparer_brouillon_internet(9303, modification=True)
    assert lectures == [9302]
    assert brouillon["id"] == dossier_id
    assert brouillon["lignes"][0]["chambre_id"] == chambre_id

    def confirmer():
        return enregistrer_reservation_internet(
            9303,
            None,
            brouillon["reservation"],
            None,
            brouillon["lignes"],
            brouillon["consommations"],
            modification=brouillon["modification_internet"],
        )

    with Session(base) as session:
        autre_dossier = Reservation()
        session.add(autre_dossier)
        session.flush()
        session.add(
            Sejour(
                reservation_id=autre_dossier.id,
                chambre_id=chambre_id,
                date_debut=debut + timedelta(days=2),
                date_fin=debut + timedelta(days=4),
            )
        )
        session.commit()
    with pytest.raises(ErreurImportInternet, match="chambre 101 est indisponible"):
        confirmer()
    assert fiche_sejour(dossier_id)["reservation"]["rcode"] == 9301
    assert periodes == []

    brouillon["lignes"][0]["chambre_id"] = autre_id
    assert confirmer().reservation_id == dossier_id
    assert confirmer().reservation_id == dossier_id
    fiche = fiche_sejour(dossier_id)
    assert fiche["reservation"]["rcode"] == 9303
    assert fiche["reservation"]["notes_informatiques"].count("9301 → 9303") == 1
    assert fiche["lignes"][0]["chambre_id"] == autre_id
    assert len(fiche["historique"]) == 1
    assert periodes == [(debut, debut + timedelta(days=2)), (courante.arrival, courante.departure)]


def test_une_recherche_wubook_en_echec_ne_propose_pas_de_creer_un_dossier(base, monkeypatch) -> None:
    nouvelle = _resa_wubook(code=9352, modified_reservations=[9351])
    enregistrer_config_wubook_hotel(lcode="123456", token="token-test")
    monkeypatch.setattr(
        FetchingReservations, "fetch_bookings", lambda *args, **kwargs: DatedBatch(reservations=(nouvelle,))
    )

    def lecture_en_echec(*args):
        raise ConnectionError("Hors ligne")

    monkeypatch.setattr(FetchingReservations, "fetch_booking", lecture_en_echec)
    telecharger_reservations_wubook(horizon_jours=5)
    with pytest.raises(ErreurImportInternet, match="n’a pas pu être vérifiée"):
        preparer_brouillon_internet(9352, modification=True)
    assert [ligne["rcode"] for ligne in lister_reservations_internet()[0]] == [9352]


def test_ignorer_survit_au_rechargement_du_cache_et_laisse_apparaitre_une_annulation(base, monkeypatch) -> None:
    rcode = 7251
    nouvelle = StatutReservationInternet.nouvelle
    with Session(base) as session:
        double = TypeChambre(libelle="Double", wubook_id=329039)
        session.add(double)
        session.flush()
        session.add(Chambre(nom="101", position=1, type_chambre_id=double.id))
        session.commit()

    reservation_api = _resa_wubook(code=rcode)
    enregistrer_config_wubook_hotel(lcode="123456", token="token-test")
    monkeypatch.setattr(
        FetchingReservations,
        "fetch_bookings",
        lambda self, dfrom, dto, axis="created": DatedBatch(reservations=(reservation_api,)),
    )
    telecharger_reservations_wubook(horizon_jours=1)
    brouillon = preparer_brouillon_internet(rcode)
    assert brouillon is not None

    definir_reservation_internet_ignoree(rcode, nouvelle, ignoree=True)
    definir_reservation_internet_ignoree(rcode, nouvelle, ignoree=True)
    assert preparer_brouillon_internet(rcode) is None
    with pytest.raises(ErreurImportInternet, match="ignorée"):
        enregistrer_reservation_internet(rcode, None, {}, None, brouillon["lignes"], brouillon["consommations"])
    with Session(base) as session:
        assert session.exec(select(Reservation)).first() is None

    vider_cache_reservations_internet()
    telecharger_reservations_wubook(horizon_jours=1)
    assert lister_reservations_internet()[0] == []
    lignes, _ = lister_reservations_internet(afficher_ignorees=True)
    assert [(ligne["rcode"], ligne["ignoree"]) for ligne in lignes] == [(rcode, True)]

    reservation_api = _resa_wubook(code=rcode, status=5)
    telecharger_reservations_wubook(horizon_jours=1)
    lignes, _ = lister_reservations_internet()
    assert [(ligne["rcode"], ligne["statut"], ligne["ignoree"]) for ligne in lignes] == [
        (rcode, StatutReservationInternet.annulation, False)
    ]


def test_telecharger_subdivise_la_plage_en_cas_d_overflow(monkeypatch) -> None:
    aujourd_hui = date(2026, 11, 29)
    veille = aujourd_hui - timedelta(days=1)
    tranches: list[tuple[date, date]] = []

    def faux_fetch_overflow(self, dfrom: date, dto: date, *, axis: str = "created") -> DatedBatch:
        tranches.append((dfrom, dto))
        if dfrom == veille and dto == aujourd_hui + timedelta(days=3):
            return DatedBatch(reservations=tuple(_resa_wubook(code=5000 + i, arrival=dfrom) for i in range(FETCH_CAP)))
        if dfrom <= aujourd_hui <= dto:
            return DatedBatch(reservations=(_resa_wubook(code=6001, arrival=aujourd_hui),))
        return DatedBatch(reservations=(_resa_wubook(code=6002, arrival=dfrom),))

    enregistrer_config_wubook_hotel(lcode="123456", token="token-test")
    monkeypatch.setattr(FetchingReservations, "fetch_bookings", faux_fetch_overflow)

    total = telecharger_reservations_wubook(aujourd_hui=aujourd_hui, horizon_jours=3)
    assert len(tranches) == 3
    assert total == 2
    assert obtenir_reservation_internet(6001) is not None
    assert obtenir_reservation_internet(6002) is not None


def test_erreurs_wubook_conservent_le_cache_precedent(base, monkeypatch) -> None:
    enregistrer_config_wubook_hotel(lcode=None, effacer_token=True)
    with pytest.raises(ImportWubookImpossible, match="identifiants WuBook"):
        telecharger_reservations_wubook()

    enregistrer_config_wubook_hotel(lcode="123456", token="token-test")
    monkeypatch.setattr(
        FetchingReservations,
        "fetch_bookings",
        lambda self, dfrom, dto, axis="created": DatedBatch(reservations=(_resa_wubook(code=7001),)),
    )
    assert telecharger_reservations_wubook(horizon_jours=1) == 1

    def echec_xmlrpc(self, dfrom: date, dto: date, *, axis: str = "created"):
        raise Fault(1, "Erreur serveur (jeton token-test)")

    monkeypatch.setattr(FetchingReservations, "fetch_bookings", echec_xmlrpc)
    with pytest.raises(ImportWubookImpossible, match="Erreur serveur") as exc_info:
        telecharger_reservations_wubook(horizon_jours=1)
    assert "token-test" not in str(exc_info.value)
    assert "***" in str(exc_info.value)

    lignes, _ = lister_reservations_internet()
    assert [ligne["rcode"] for ligne in lignes] == [7001]


def test_preparer_brouillon_ne_cree_rien_et_regroupe_les_nuits_avec_discount(base, monkeypatch) -> None:
    aujourd_hui = date(2026, 11, 29)
    with Session(base) as session:
        double = TypeChambre(libelle="Double Éco", wubook_id=329039)
        session.add(double)
        session.flush()
        chambre_1 = Chambre(nom="101", position=1, type_chambre_id=double.id)
        chambre_2 = Chambre(nom="102", position=2, type_chambre_id=double.id)
        session.add_all([chambre_1, chambre_2])
        session.add(Produit(nom="Petit-Déjeuner", prix_unitaire_centimes=1000, taux_tva_pour_mille=100, recurrent=True))
        session.commit()

    # Réservation directe avec deux nuits, deux petits-déjeuners par jour et un parking pour le séjour.
    payload_direct = _payload_wubook(
        code=8101,
        status=1,
        arrival=aujourd_hui,
        departure=aujourd_hui + timedelta(days=2),
        id_channel=0,
        amount=135.0,  # 60 + 70 = 130 nuits + 20 PDJ + 10 Parking = 160 -> Discount -25.00
        customer_name="Jean",
        customer_surname="Direct",
        extra={
            "arrival_hour": "15:30",
            "customer_mail": "jean@example.com",
            "customer_phone": "0600000001",
            "customer_address": "12 rue des Fleurs",
            "customer_zip": "06130",
            "customer_city": "Grasse",
            "customer_country": "FR",
            "customer_notes": "Chambre calme svp",
            "fount": "1946abbfb5d94fb6961da5eb657408e3",
            "forced_price": 1,
            "men": 2,
            "children": 1,
            "booked_rooms": [
                {
                    "room_id": 329039,
                    "roomdays": [
                        {"day": aujourd_hui.strftime("%d/%m/%Y"), "price": 60.0, "rate_id": 0, "board_code": "nb"},
                        {
                            "day": (aujourd_hui + timedelta(days=1)).strftime("%d/%m/%Y"),
                            "price": 70.0,
                            "rate_id": 0,
                            "board_code": "bb",
                        },
                    ],
                }
            ],
            "addons_list": [
                {"id": 25344, "name": "Petit-Déjeuner", "number": 2, "perday": 1, "price": 20.0},
                {"id": 31344, "name": "Parking", "number": 1, "perday": 0, "price": 10.0},
            ],
        },
    )

    # Réservation Booking multi-chambres (même type, doit prendre 101 et 102)
    payload_booking = _payload_wubook(
        code=8102,
        status=1,
        arrival=aujourd_hui + timedelta(days=5),
        departure=aujourd_hui + timedelta(days=7),
        id_channel=2,
        amount=240.0,
        customer_name="Marie",
        customer_surname="Booking",
        extra={
            "channel_reservation_code": "5052128670",
            "booked_rooms": [
                {
                    "room_id": 329039,
                    "ancillary": {
                        "guest_name": "Marie Booking",
                        "guests_adults": 2,
                        "guests_children": 0,
                        "channel_room_name": "Chambre Double Éco",
                    },
                    "roomdays": [
                        {
                            "day": (aujourd_hui + timedelta(days=5)).strftime("%d/%m/%Y"),
                            "price": 60.0,
                            "rate_id": 185704,
                            "board_code": "bb",
                            "ancillary": {"channel_rate_name": "Double Petit-déjeuner inclus"},
                        },
                        {
                            "day": (aujourd_hui + timedelta(days=6)).strftime("%d/%m/%Y"),
                            "price": 60.0,
                            "rate_id": 185704,
                            "board_code": "bb",
                            "ancillary": {"channel_rate_name": "Double Petit-déjeuner inclus"},
                        },
                    ],
                },
                {
                    "room_id": 329039,
                    "ancillary": {
                        "guest_name": "Paul Invité",
                        "guests_adults": 1,
                        "guests_children": 1,
                    },
                    "roomdays": [
                        {
                            "day": (aujourd_hui + timedelta(days=5)).strftime("%d/%m/%Y"),
                            "price": 60.0,
                            "rate_id": 185704,
                        },
                        {
                            "day": (aujourd_hui + timedelta(days=6)).strftime("%d/%m/%Y"),
                            "price": 60.0,
                            "rate_id": 185704,
                        },
                    ],
                },
            ],
            "addons_list": [
                {"name": "taxe de séjour", "req": 6, "price": 2.0},
            ],
        },
    )

    enregistrer_config_wubook_hotel(lcode="123456", token="token-test")
    monkeypatch.setattr(
        FetchingReservations,
        "_call",
        lambda self, method, args: [payload_direct, payload_booking],
    )
    telecharger_reservations_wubook(aujourd_hui=aujourd_hui, horizon_jours=30)

    brouillon_direct = preparer_brouillon_internet(8101)
    assert brouillon_direct is not None
    assert brouillon_direct["id"] is None
    assert brouillon_direct["client"]["id"] is None
    assert brouillon_direct["client"]["nom"] == ""
    assert brouillon_direct["reservation"]["rcode"] == 8101
    assert brouillon_direct["reservation"]["statut"] == StatutReservation.confirmee
    assert brouillon_direct["reservation"]["partenaire"] == "YouBook"
    assert brouillon_direct["reservation"]["nom_occupant"] == "Jean Direct"
    assert brouillon_direct["reservation"]["telephone_occupant"] == "0600000001"
    assert brouillon_direct["reservation"]["email_occupant"] == "jean@example.com"
    assert brouillon_direct["reservation"]["heure_check_in"] == "15:30"
    assert brouillon_direct["reservation"]["heure_check_out"] is None
    assert "Arrivée prévue" not in brouillon_direct["reservation"]["notes"]
    assert "0600000001" not in brouillon_direct["reservation"]["notes"]
    assert "jean@example.com" not in brouillon_direct["reservation"]["notes"]
    assert "Chambre calme svp" in brouillon_direct["reservation"]["notes"]
    assert "Petit-déjeuner inclus" in brouillon_direct["reservation"]["notes"]
    assert "Montant WuBook (hors taxe de séjour)" in brouillon_direct["reservation"]["notes_informatiques"]
    assert "Discount" in brouillon_direct["reservation"]["notes_informatiques"]
    assert "board=bb,nb" in brouillon_direct["reservation"]["notes_informatiques"]
    assert "Chambre #1 : Double Éco (room_id=329039)" in brouillon_direct["reservation"]["notes_informatiques"]
    assert (
        "Fount WuBook : YouBook (1946abbfb5d94fb6961da5eb657408e3)"
        in brouillon_direct["reservation"]["notes_informatiques"]
    )

    assert [
        (ligne["chambre_nom"], ligne["nuits"], ligne["montant_total_centimes"]) for ligne in brouillon_direct["lignes"]
    ] == [
        ("101", 2, 13000),
    ]
    assert [
        (c["libelle"], c["quantite"], c["prix_unitaire_centimes"], c["montant"])
        for c in brouillon_direct["consommations"]
    ] == [
        ("Petit-Déjeuner", 4, 500, 2000),
        ("Parking", 1, 1000, 1000),
        ("Discount", 1, -2500, -2500),
    ]
    petit_dejeuner = brouillon_direct["consommations"][0]
    assert petit_dejeuner["quantite_par_jour"] == 2
    assert petit_dejeuner["dates"] == [aujourd_hui, aujourd_hui + timedelta(days=1)]
    assert brouillon_direct["totaux"].hebergement == 13000
    assert brouillon_direct["totaux"].consommations == 500
    assert brouillon_direct["totaux"].taxe_sejour == 800

    with Session(base) as session:
        session.add(
            Produit(
                nom="Petit-déjeuner buffet",
                prix_unitaire_centimes=1500,
                taux_tva_pour_mille=55,
                recurrent=True,
                wubook_addon_id=25344,
                wubook_quantite_par_jour=True,
            )
        )
        session.commit()
    supplement_lie = preparer_brouillon_internet(8101)["consommations"][0]
    assert supplement_lie["libelle"] == "Petit-déjeuner buffet"
    assert supplement_lie["taux_tva_pour_mille"] == 55
    assert (supplement_lie["quantite"], supplement_lie["prix_unitaire_centimes"]) == (4, 500)
    assert supplement_lie["dates"] == petit_dejeuner["dates"]

    with Session(base) as session:
        produit_lie = session.exec(select(Produit).where(Produit.wubook_addon_id == 25344)).one()
        produit_lie.wubook_quantite_par_jour = False
        session.commit()
    supplement_total = preparer_brouillon_internet(8101)["consommations"][0]
    assert (supplement_total["quantite"], supplement_total["prix_unitaire_centimes"]) == (2, 1000)
    assert supplement_total["montant"] == supplement_lie["montant"] == 2000
    assert supplement_total["quantite_par_jour"] == 1
    assert supplement_total["dates"] == petit_dejeuner["dates"]

    # Rien écrit en base avant confirmation
    with Session(base) as session:
        assert session.exec(select(Reservation)).all() == []
        assert session.exec(select(Sejour)).all() == []
        assert session.exec(select(Consommation)).all() == []
        assert session.exec(select(Client)).all() == []

    # Booking multi-chambres : 2 chambres distinctes attribuées, pas de consommation taxe de séjour
    brouillon_booking = preparer_brouillon_internet(8102)
    assert brouillon_booking is not None
    assert brouillon_booking["reservation"]["heure_check_in"] is None
    assert brouillon_booking["reservation"]["heure_check_out"] is None
    assert [
        (ligne["chambre_nom"], ligne["adultes"], ligne["enfants"], ligne["nom_client"])
        for ligne in brouillon_booking["lignes"]
    ] == [
        ("101", 2, 0, None),
        ("102", 1, 1, "Paul Invité"),
    ]
    [petit_dejeuner] = brouillon_booking["consommations"]
    assert petit_dejeuner["chambre_id"] == brouillon_booking["lignes"][0]["chambre_id"]
    assert petit_dejeuner["libelle"] == "Petit-Déjeuner"
    assert petit_dejeuner["taux_tva_pour_mille"] == 100
    assert petit_dejeuner["quantite_par_jour"] == 2
    assert petit_dejeuner["quantite"] == 4
    assert petit_dejeuner["dates"] == [aujourd_hui + timedelta(days=5), aujourd_hui + timedelta(days=6)]
    assert petit_dejeuner["prix_unitaire_centimes"] == petit_dejeuner["montant"] == 0
    assert "Booking.com : 5052128670" in brouillon_booking["reservation"]["notes"]
    assert "Double Petit-déjeuner inclus" in brouillon_booking["reservation"]["notes"].splitlines()
    assert brouillon_booking["reservation"]["notes_informatiques"].count("board=") == 1
    assert "Chambre #1 : Double Éco (room_id=329039)" in brouillon_booking["reservation"]["notes_informatiques"]
    assert "Chambre #2 : Double Éco (room_id=329039)" in brouillon_booking["reservation"]["notes_informatiques"]

    def confirmer_booking() -> int:
        return enregistrer_reservation_internet(
            8102, None, {}, None, brouillon_booking["lignes"], brouillon_booking["consommations"]
        ).reservation_id

    res_id = confirmer_booking()
    with pytest.raises(ErreurImportInternet, match="déjà dans le planning"):
        confirmer_booking()
    fiche = fiche_sejour(res_id)
    [consommation] = fiche["consommations"]
    assert consommation["chambre_id"] == petit_dejeuner["chambre_id"]
    assert consommation["dates"] == petit_dejeuner["dates"]
    assert consommation["quantite"] == petit_dejeuner["quantite"]
    assert consommation["montant"] == 0
    assert fiche["totaux"].total == brouillon_booking["totaux"].total


@pytest.mark.parametrize("modification", [False, True])
def test_import_regroupe_les_nuits_par_chambre_et_facture_les_totaux_exacts(base, monkeypatch, modification) -> None:
    debut = date(2026, 11, 29)
    fin = debut + timedelta(days=4)
    tarifs = [[60, 60, 70, 60], [50, 55, 60, 65]]
    with Session(base) as session:
        double = TypeChambre(libelle="Double", wubook_id=329039)
        session.add(double)
        identite = session.exec(select(IdentiteFacturation)).one()
        identite.nom_commercial = "Hôtel Panorama"
        identite.denomination = "Hôtel Panorama SAS"
        identite.adresse_siege = "1 rue de la Gare, 06130 Grasse"
        identite.siren = "123456789"
        identite.siret = "12345678900012"
        identite.regime_tva = RegimeTVA.assujetti
        identite.taux_hebergement_pour_mille = 100
        session.flush()
        chambres = [Chambre(nom=nom, position=i, type_chambre_id=double.id) for i, nom in enumerate(("101", "102"), 1)]
        session.add_all(chambres)
        session.flush()
        dossier_id = None
        if modification:
            dossier = Reservation(rcode=8204)
            session.add(dossier)
            session.flush()
            dossier_id = dossier.id
            for chambre, prix_chambre in zip(chambres, tarifs, strict=True):
                for i, prix in enumerate(prix_chambre):
                    sejour = Sejour(
                        reservation_id=dossier_id,
                        chambre_id=chambre.id,
                        date_debut=debut + timedelta(days=i),
                        date_fin=debut + timedelta(days=i + 1),
                        prix_nuit_centimes=prix * 100,
                        arrive=chambre.nom == "102" and i == 2,
                    )
                    session.add(sejour)
                    synchroniser_taxes_sejour_en_session(session, sejour, nouveau=True)
        session.commit()

    source = _resa_wubook(
        code=8205,
        arrival=debut,
        departure=fin,
        amount=480,
        modified_reservations=[8204] if modification else None,
        extra={
            "booked_rooms": [
                {
                    "room_id": 329039,
                    "roomdays": [
                        {"day": (debut + timedelta(days=i)).strftime("%d/%m/%Y"), "price": prix, "rate_id": 0}
                        for i, prix in reversed(list(enumerate(prix_chambre)))
                    ],
                }
                for prix_chambre in tarifs
            ]
        },
    )
    monkeypatch.setattr(reservations_internet, "obtenir_reservation_internet", lambda _: source)
    brouillon = preparer_brouillon_internet(8205, modification=modification)
    attendues = [("101", debut, fin, 25000), ("102", debut, fin, 23000)]

    def lignes(fiche):
        return [
            (ligne["chambre_nom"], ligne["date_debut"], ligne["date_fin"], ligne["montant"])
            for ligne in fiche["lignes"]
        ]

    assert lignes(brouillon) == attendues
    resultat = enregistrer_reservation_internet(
        8205,
        None,
        brouillon["reservation"],
        None,
        brouillon["lignes"],
        brouillon["consommations"],
        modification=brouillon.get("modification_internet"),
    )
    if modification:
        assert resultat.reservation_id == dossier_id
    fiche = fiche_sejour(resultat.reservation_id)
    assert lignes(fiche) == attendues
    assert fiche["totaux"].hebergement == 48000
    assert fiche["consommations"] == []
    assert [ligne["arrive"] for ligne in fiche["lignes"]] == [False, modification]
    devis = preparer_devis(resultat.reservation_id)
    assert [ligne.montant_ttc_centimes for ligne in devis.lignes if ligne.categorie is CategorieLigne.chambre] == [
        25000,
        23000,
    ]
    assert [ligne.montant_ttc_centimes for ligne in devis.lignes if ligne.categorie is CategorieLigne.taxe_sejour] == [
        800,
        800,
    ]
    apercu = preparer_apercu(resultat.reservation_id, destinataire_de_sejour(resultat.reservation_id))
    facture = emettre_facture(apercu, uuid4())
    assert [ligne.montant_ttc_centimes for ligne in facture.lignes if ligne.categorie is CategorieLigne.chambre] == [
        25000,
        23000,
    ]
    assert [
        ligne.montant_ttc_centimes for ligne in facture.lignes if ligne.categorie is CategorieLigne.taxe_sejour
    ] == [800, 800]


def test_import_separe_les_periodes_discontinues_sans_perdre_de_centime(base, monkeypatch) -> None:
    debut = date(2026, 11, 29)
    with Session(base) as session:
        double = TypeChambre(libelle="Double", wubook_id=329039)
        session.add(double)
        session.flush()
        session.add(Chambre(nom="101", position=1, type_chambre_id=double.id))
        session.commit()
    source = _resa_wubook(
        code=8206,
        arrival=debut,
        departure=debut + timedelta(days=5),
        amount=245.01,
        extra={
            "booked_rooms": [
                {
                    "room_id": 329039,
                    "roomdays": [
                        {"day": (debut + timedelta(days=i)).strftime("%d/%m/%Y"), "price": prix, "rate_id": 0}
                        for i, prix in [(0, 60), (1, 60.01), (2, 60), (4, 65)]
                    ],
                }
            ]
        },
    )
    monkeypatch.setattr(reservations_internet, "obtenir_reservation_internet", lambda _: source)
    brouillon = preparer_brouillon_internet(8206)
    resultat = enregistrer_reservation_internet(
        8206, None, brouillon["reservation"], None, brouillon["lignes"], brouillon["consommations"]
    )
    fiche = fiche_sejour(resultat.reservation_id)
    assert [
        (ligne["date_debut"] - debut, ligne["date_fin"] - debut, ligne["montant"]) for ligne in fiche["lignes"]
    ] == [
        (timedelta(days=0), timedelta(days=3), 18001),
        (timedelta(days=4), timedelta(days=5), 6500),
    ]
    assert fiche["totaux"].hebergement == 24501
    assert fiche["consommations"] == []


@pytest.mark.parametrize("ancien_format", [False, True])
@pytest.mark.parametrize("remise", [0, 1500])
def test_supplements_reservation_creee_ici_ne_deviennent_pas_discount(base, monkeypatch, ancien_format, remise) -> None:
    arrivee = date(2026, 12, 22)
    with Session(base) as session:
        type_chambre = TypeChambre(libelle="Double", wubook_id=329039)
        session.add(type_chambre)
        session.flush()
        session.add(Chambre(nom="101", position=1, type_chambre_id=type_chambre.id))
        session.add(
            Produit(
                nom="Petit-Déjeuner",
                prix_unitaire_centimes=1000,
                taux_tva_pour_mille=100,
                recurrent=True,
                wubook_addon_id=25344,
                # Ne doit pas l'emporter sur le « par jour » que nous avons nous-mêmes transmis.
                wubook_quantite_par_jour=False,
            )
        )
        session.commit()

    if ancien_format:
        supplements = {
            "Supplements": {
                "Petit-Déjeuner": f"2 × {format_euros(1000)} × 2 nuits = {format_euros(4000)}",
                "Parking": f"1 × {format_euros(1500)} = {format_euros(1500)}",
            }
        }
    else:
        supplements = {
            "Supplement (1)": {
                "Id": "25344",
                "Nom": "Petit-Déjeuner Continental",
                "Quantite": "2",
                "Par jour": "Oui",
                "Total centimes": "4000",
            },
            "Supplement (2)": {
                "Id": "31344",
                "Nom": "Parking",
                "Quantite": "1",
                "Par jour": "Non",
                "Total centimes": "1500",
            },
        }
    payload = _payload_wubook(
        code=8150,
        arrival=arrivee,
        departure=arrivee + timedelta(days=2),
        id_channel=0,
        amount=175.0 - remise / 100,  # 120 nuits + 40 petits-déjeuners + 15 parking
        extra={
            "men": 2,
            "addons_list": [],
            "ancillary": {"Origine": {"Source": "Telephone", "Application": "Ma Receptionniste"}, **supplements},
            "booked_rooms": [
                {
                    "room_id": 329039,
                    "roomdays": [
                        {"day": (arrivee + timedelta(days=i)).strftime("%d/%m/%Y"), "price": 60.0, "rate_id": 0}
                        for i in range(2)
                    ],
                }
            ],
        },
    )
    enregistrer_config_wubook_hotel(lcode="123456", token="token-test")
    monkeypatch.setattr(FetchingReservations, "_call", lambda self, method, args: [payload])
    telecharger_reservations_wubook(aujourd_hui=arrivee, horizon_jours=30)

    brouillon = preparer_brouillon_internet(8150)
    assert brouillon is not None
    consommations = brouillon["consommations"]
    attendu = [("Petit-Déjeuner", 4, 1000, 4000), ("Parking", 1, 1500, 1500)]
    if remise:
        attendu.append(("Discount", 1, -remise, -remise))
    assert [
        (c["libelle"], c["quantite"], c["prix_unitaire_centimes"], c["montant"]) for c in consommations
    ] == attendu
    assert consommations[0]["quantite_par_jour"] == 2
    assert consommations[0]["dates"] == [arrivee, arrivee + timedelta(days=1)]


def test_enregistrer_reservation_internet_et_facturation_discount(base, monkeypatch) -> None:
    aujourd_hui = date(2026, 11, 29)
    with Session(base) as session:
        user_id = register_user(session, "import@hotel-panorama.fr", "Réception", "mdp-secret").id
        double = TypeChambre(libelle="Double", wubook_id=329039)
        session.add(double)
        session.flush()
        chambre_1 = Chambre(nom="101", position=1, type_chambre_id=double.id)
        session.add(chambre_1)
        identite = session.exec(select(IdentiteFacturation)).one()
        identite.nom_commercial = "Hôtel Panorama"
        identite.denomination = "Hôtel Panorama SAS"
        identite.adresse_siege = "1 rue de la Gare, 06130 Grasse"
        identite.siren = "123456789"
        identite.siret = "12345678900012"
        identite.regime_tva = RegimeTVA.assujetti
        identite.taux_hebergement_pour_mille = 100
        session.commit()
        chambre_id = chambre_1.id

    payload = _payload_wubook(
        code=8201,
        status=1,
        arrival=aujourd_hui,
        departure=aujourd_hui + timedelta(days=2),
        id_channel=0,
        amount=100.0,  # 2 × 60 = 120 -> Discount -20.00
        extra={
            "booked_rooms": [
                {
                    "room_id": 329039,
                    "roomdays": [
                        {"day": aujourd_hui.strftime("%d/%m/%Y"), "price": 60.0, "rate_id": 0},
                        {"day": (aujourd_hui + timedelta(days=1)).strftime("%d/%m/%Y"), "price": 60.0, "rate_id": 0},
                    ],
                }
            ]
        },
    )
    enregistrer_config_wubook_hotel(lcode="123456", token="token-test")
    monkeypatch.setattr(
        FetchingReservations,
        "fetch_bookings",
        lambda self, dfrom, dto, axis="created": DatedBatch(reservations=(_reservation("fetch_bookings", payload),)),
    )
    telecharger_reservations_wubook(aujourd_hui=aujourd_hui, horizon_jours=5)

    brouillon = preparer_brouillon_internet(8201)
    assert brouillon is not None
    valeurs = {
        "statut": brouillon["reservation"]["statut"].value,
        "partenaire": brouillon["reservation"]["partenaire"],
        "nom_occupant": brouillon["reservation"]["nom_occupant"],
        "notes": brouillon["reservation"]["notes"],
        "notes_informatiques": brouillon["reservation"]["notes_informatiques"],
    }
    res_id = enregistrer_reservation_internet(
        8201,
        user_id,
        valeurs,
        brouillon["client"]["id"],
        brouillon["lignes"],
        brouillon["consommations"],
    ).reservation_id

    fiche = fiche_sejour(res_id)
    assert fiche["client"]["id"] is None
    assert fiche["client"]["nom"] == ""
    assert fiche["reservation"]["rcode"] == 8201
    assert [(ligne["chambre_id"], ligne["prix_nuit_centimes"]) for ligne in fiche["lignes"]] == [(chambre_id, 6000)]
    assert [(c["libelle"], c["montant"]) for c in fiche["consommations"]] == [("Discount", -2000)]
    assert "Import WuBook (rcode 8201" in fiche["historique"][0]["description"]

    # Vérifier la création automatique du produit Discount et la facturation avec montant négatif
    with Session(base) as session:
        assert session.exec(select(Produit).where(Produit.nom == "Discount")).one().prix_unitaire_centimes == 0
    apercu = preparer_apercu(res_id, destinataire_de_sejour(res_id))
    assert apercu.totaux.total_prestations_ttc_centimes == 10000
    facture = emettre_facture(apercu, uuid4(), user_id=user_id)
    assert facture.totaux.total_prestations_ttc_centimes == 10000

    # Doublon rcode refusé
    with pytest.raises(ErreurImportInternet, match="déjà dans le planning"):
        enregistrer_reservation_internet(8201, user_id, valeurs, None, brouillon["lignes"], brouillon["consommations"])

    # Sans chambre libre, le brouillon attend une affectation manuelle.
    payload_conflit = _payload_wubook(
        code=8202, status=1, arrival=aujourd_hui, departure=aujourd_hui + timedelta(days=2)
    )
    monkeypatch.setattr(
        FetchingReservations,
        "fetch_bookings",
        lambda self, dfrom, dto, axis="created": DatedBatch(
            reservations=(_reservation("fetch_bookings", payload_conflit),)
        ),
    )
    telecharger_reservations_wubook(aujourd_hui=aujourd_hui, horizon_jours=5)
    brouillon_sans_chambre = preparer_brouillon_internet(8202)
    assert brouillon_sans_chambre["chambres_manquantes"] is True
    assert brouillon_sans_chambre["lignes"][0]["chambre_id"] is None

    with pytest.raises(ErreurImportInternet, match="Choisissez une chambre"):
        enregistrer_reservation_internet(
            8202, user_id, valeurs, None, brouillon_sans_chambre["lignes"], brouillon_sans_chambre["consommations"]
        )

    ligne = {**brouillon_sans_chambre["lignes"][0], "chambre_id": chambre_id}
    second_id = enregistrer_reservation_internet(
        8202, user_id, valeurs, None, [ligne, {**ligne, "nom_client": "Autre occupant"}], []
    ).reservation_id
    seconde_fiche = fiche_sejour(second_id)
    assert seconde_fiche["reservation"]["rcode"] == 8202
    assert [sejour["chambre_id"] for sejour in seconde_fiche["lignes"]] == [chambre_id, chambre_id]


@pytest.mark.parametrize(
    ("modele", "mode_ota", "montant", "annulee", "paye_centimes", "avertissement"),
    [
        ("merchant", True, "223.21 EUR", False, 22321, None),
        ("merchant", False, "223.21 EUR", False, 22321, "Aucun mode de paiement OTA actif"),
        ("merchant", True, "223.21 USD", False, None, "WuBook n’a pas fourni de montant payé"),
        ("merchant", True, "invalide EUR", False, None, "WuBook n’a pas fourni de montant payé"),
        ("merchant", True, "0.00 EUR", False, None, "WuBook n’a pas fourni de montant payé"),
        ("merchant", True, None, False, None, "WuBook n’a pas fourni de montant payé"),
        ("merchant", True, "223.21 EUR", True, None, None),
        ("agency", True, "223.21 EUR", False, None, None),
    ],
)
def test_import_booking_enregistre_le_montant_fourni_par_wubook(
    base, hotel_defaut_id: int, monkeypatch, modele, mode_ota, montant, annulee, paye_centimes, avertissement
) -> None:
    aujourd_hui = date.today()
    with Session(base) as session:
        double = TypeChambre(libelle="Double", wubook_id=329039)
        session.add(double)
        session.flush()
        session.add(Chambre(nom="101", position=1, type_chambre_id=double.id))
        session.get(ModePaiement, (hotel_defaut_id, ModeReglement.ota.value)).ota = mode_ota
        session.commit()

    paiement = {"Type": "payment on Booking.com", "Payout": "BankTransfer"}
    if montant is not None:
        paiement["Amount"] = montant
    payload = _payload_wubook(
        code=8210,
        status=1,
        arrival=aujourd_hui,
        departure=aujourd_hui + timedelta(days=2),
        id_channel=2,
        extra={
            "currency": "EUR",
            "channel_data": {"pay_model": modele},
            "total_amount_paid": 120.0,
            "ancillary": {"Payment": paiement},
        },
    )
    resa = _reservation("fetch_bookings", payload)
    monkeypatch.setattr(reservations_internet, "obtenir_reservation_internet", lambda _: resa)
    brouillon = preparer_brouillon_internet(8210)
    assert brouillon["ancillary"] == ({"Payment": {"Amount": montant}} if montant is not None else {})
    valeurs = {"ancillary": brouillon["ancillary"]}
    if annulee:
        valeurs["statut"] = StatutReservation.annulee.value
    resultat = enregistrer_reservation_internet(
        8210, None, valeurs, None, brouillon["lignes"], brouillon["consommations"]
    )
    fiche = fiche_sejour(resultat.reservation_id)
    if avertissement:
        assert avertissement in resultat.avertissement
    else:
        assert resultat.avertissement is None

    if paye_centimes is not None and mode_ota:
        [reglement] = fiche["reglements"]
        assert (reglement["mode"], reglement["montant_centimes"]) == (ModeReglement.ota, paye_centimes)
    else:
        assert fiche["reglements"] == []
    notes = fiche["reservation"]["notes_informatiques"] or ""
    if paye_centimes is not None:
        assert f"Payé à Booking.com : {format_euros(paye_centimes)}" in notes
    else:
        assert "Payé à Booking.com" not in notes
    assert "À encaisser sur place" not in notes


@pytest.mark.parametrize(
    ("canal", "devise", "acompte", "ota_actif", "montant_attendu", "avertissement"),
    [
        (0, "EUR", 50.25, True, 5025, None),
        (0, "EUR", "", True, None, None),
        (0, "EUR", "50.25", False, None, "Aucun mode de paiement OTA actif"),
        (0, "USD", 50.25, True, None, "Vérifiez le règlement"),
        (2, "EUR", 50.25, True, None, None),
    ],
)
def test_import_wubook_enregistre_l_acompte_en_ota(
    base, hotel_defaut_id: int, monkeypatch, canal, devise, acompte, ota_actif, montant_attendu, avertissement
) -> None:
    with Session(base) as session:
        double = TypeChambre(libelle="Double", wubook_id=329039)
        session.add(double)
        session.flush()
        session.add(Chambre(nom="101", position=1, type_chambre_id=double.id))
        session.get(ModePaiement, (hotel_defaut_id, ModeReglement.ota.value)).actif = ota_actif
        session.commit()

    payload = _payload_wubook(code=8211, id_channel=canal, extra={"currency": devise, "payment_gateway_fee": acompte})
    resa = _reservation("fetch_bookings", payload)
    monkeypatch.setattr(reservations_internet, "obtenir_reservation_internet", lambda _: resa)
    brouillon = preparer_brouillon_internet(8211)
    resultat = enregistrer_reservation_internet(8211, None, {}, None, brouillon["lignes"], brouillon["consommations"])
    fiche = fiche_sejour(resultat.reservation_id)

    if avertissement:
        assert avertissement in resultat.avertissement
    else:
        assert resultat.avertissement is None
    if montant_attendu is None:
        assert fiche["reglements"] == []
        return

    with pytest.raises(ErreurImportInternet, match="déjà dans le planning"):
        enregistrer_reservation_internet(8211, None, {}, None, brouillon["lignes"], brouillon["consommations"])
    fiche = fiche_sejour(resultat.reservation_id)
    [reglement] = fiche["reglements"]
    assert (reglement["mode"], reglement["montant_centimes"]) == (ModeReglement.ota, montant_attendu)
    assert fiche["totaux"].solde == fiche["totaux"].total - montant_attendu


def test_chambre_virtuelle_resout_chambres_liees(base, monkeypatch) -> None:
    aujourd_hui = date(2026, 11, 29)
    with Session(base) as session:
        double = TypeChambre(libelle="Double", wubook_id=329039)
        suite = TypeChambre(libelle="Suite")
        session.add_all([double, suite])
        session.flush()
        chambre_201 = Chambre(nom="201", position=1, type_chambre_id=suite.id)
        virt = ChambreVirtuelle(
            type_chambre_id=double.id, nom_raccourci="V201", prix_defaut=80, prix_mini=60, wubook_id=405127
        )
        session.add_all([chambre_201, virt])
        session.flush()
        session.add(ChambreChambreVirtuelle(chambre_id=chambre_201.id, chambre_virtuelle_id=virt.id))
        session.commit()

    payload = _payload_wubook(code=8301, status=1, arrival=aujourd_hui, room_id=405127)
    enregistrer_config_wubook_hotel(lcode="123456", token="token-test")
    monkeypatch.setattr(
        FetchingReservations,
        "fetch_bookings",
        lambda self, dfrom, dto, axis="created": DatedBatch(reservations=(_reservation("fetch_bookings", payload),)),
    )
    telecharger_reservations_wubook(aujourd_hui=aujourd_hui, horizon_jours=5)

    brouillon = preparer_brouillon_internet(8301)
    assert brouillon is not None
    assert brouillon["chambres_manquantes"] is False
    assert brouillon["lignes"][0]["chambre_nom"] == "201"
    assert brouillon["lignes"][0]["type_chambre"] == "Double"


def test_import_wubook_extrait_heure_check_in_sans_polluer_les_notes(base, monkeypatch) -> None:
    aujourd_hui = date(2026, 11, 29)
    with Session(base) as session:
        double = TypeChambre(libelle="Double", wubook_id=329039)
        session.add(double)
        session.flush()
        session.add(Chambre(nom="101", position=1, type_chambre_id=double.id))
        session.commit()

    payload_horaire = _payload_wubook(
        code=8401, status=1, arrival=aujourd_hui, extra={"arrival_hour": "9h15", "customer_notes": "Vue jardin"}
    )
    payload_tiret = _payload_wubook(code=8402, status=1, arrival=aujourd_hui, extra={"arrival_hour": "--"})
    payload_texte = _payload_wubook(code=8403, status=1, arrival=aujourd_hui, extra={"arrival_hour": "vers 18h"})
    lots = {
        8401: _reservation("fetch_bookings", payload_horaire),
        8402: _reservation("fetch_bookings", payload_tiret),
        8403: _reservation("fetch_bookings", payload_texte),
    }
    monkeypatch.setattr(reservations_internet, "obtenir_reservation_internet", lots.get)

    brouillon_horaire = preparer_brouillon_internet(8401)
    assert brouillon_horaire["reservation"]["heure_check_in"] == "09:15"
    assert brouillon_horaire["reservation"]["heure_check_out"] is None
    assert "Arrivée prévue" not in (brouillon_horaire["reservation"]["notes"] or "")
    assert "Vue jardin" in (brouillon_horaire["reservation"]["notes"] or "")

    with pytest.raises(reservations_internet.FicheInvalide, match="Format d’heure invalide"):
        enregistrer_reservation_internet(
            8401,
            None,
            {**brouillon_horaire["reservation"], "heure_check_in": "25:99"},
            None,
            brouillon_horaire["lignes"],
            brouillon_horaire["consommations"],
        )

    res_id = enregistrer_reservation_internet(
        8401,
        None,
        brouillon_horaire["reservation"],
        None,
        brouillon_horaire["lignes"],
        brouillon_horaire["consommations"],
    ).reservation_id
    fiche = fiche_sejour(res_id)
    assert fiche["reservation"]["heure_check_in"] == "09:15"
    assert fiche["reservation"]["heure_check_out"] is None

    brouillon_tiret = preparer_brouillon_internet(8402)
    assert brouillon_tiret["reservation"]["heure_check_in"] is None
    assert "Arrivée prévue" not in (brouillon_tiret["reservation"]["notes"] or "")

    brouillon_texte = preparer_brouillon_internet(8403)
    assert brouillon_texte["reservation"]["heure_check_in"] is None
    assert "Arrivée prévue : vers 18h" in (brouillon_texte["reservation"]["notes"] or "")


def test_modification_wubook_preserve_ou_met_a_jour_heure_check_in(base, monkeypatch) -> None:
    debut = date(2026, 11, 29)
    with Session(base) as session:
        double = TypeChambre(libelle="Double", wubook_id=329039)
        dossier = Reservation(rcode=8501, heure_check_in="14:00", heure_check_out="11:00")
        session.add_all([double, dossier])
        session.flush()
        chambre = Chambre(nom="101", position=1, type_chambre_id=double.id)
        session.add(chambre)
        session.flush()
        dossier_id = dossier.id
        session.add(
            Sejour(
                reservation_id=dossier_id,
                chambre_id=chambre.id,
                date_debut=debut,
                date_fin=debut + timedelta(days=2),
            )
        )
        session.commit()

    modif_sans_heure = _resa_wubook(code=8502, arrival=debut, modified_reservations=[8501])
    modif_avec_heure = _reservation(
        "fetch_bookings",
        _payload_wubook(
            code=8503,
            status=1,
            arrival=debut,
            modified_reservations=[8502],
            extra={"arrival_hour": "17:45"},
        ),
    )
    anciennes = {8501: _resa_wubook(code=8501, status=5, was_modified=1, modified_reservations=[8501])}
    monkeypatch.setattr(
        reservations_internet,
        "obtenir_reservation_internet",
        lambda code: {8502: modif_sans_heure, 8503: modif_avec_heure}.get(code),
    )
    enregistrer_config_wubook_hotel(lcode="123456", token="token-test")
    monkeypatch.setattr(FetchingReservations, "fetch_booking", lambda _self, code: anciennes.get(code))

    brouillon_1 = preparer_brouillon_internet(8502, modification=True)
    assert brouillon_1["reservation"]["heure_check_in"] == "14:00"
    assert brouillon_1["reservation"]["heure_check_out"] == "11:00"
    enregistrer_reservation_internet(
        8502,
        None,
        brouillon_1["reservation"],
        None,
        brouillon_1["lignes"],
        brouillon_1["consommations"],
        modification=brouillon_1["modification_internet"],
    )
    fiche_1 = fiche_sejour(dossier_id)
    assert fiche_1["reservation"]["heure_check_in"] == "14:00"
    assert fiche_1["reservation"]["heure_check_out"] == "11:00"

    anciennes[8502] = _resa_wubook(code=8502, status=5, was_modified=1, modified_reservations=[8501])
    brouillon_2 = preparer_brouillon_internet(8503, modification=True)
    assert brouillon_2["reservation"]["heure_check_in"] == "17:45"
    assert brouillon_2["reservation"]["heure_check_out"] == "11:00"
    enregistrer_reservation_internet(
        8503,
        None,
        brouillon_2["reservation"],
        None,
        brouillon_2["lignes"],
        brouillon_2["consommations"],
        modification=brouillon_2["modification_internet"],
    )
    fiche_2 = fiche_sejour(dossier_id)
    assert fiche_2["reservation"]["heure_check_in"] == "17:45"
    assert fiche_2["reservation"]["heure_check_out"] == "11:00"
    assert "Heure check-in : 14:00 → 17:45" in fiche_2["reservation"]["notes_informatiques"]


def test_modification_wubook_refuse_sejour_ou_consommation_deja_factures(base, monkeypatch) -> None:
    debut = date(2026, 12, 1)
    fin = debut + timedelta(days=2)
    with Session(base) as session:
        double = TypeChambre(libelle="Double", wubook_id=329039)
        identite = session.exec(select(IdentiteFacturation)).one()
        identite.nom_commercial = "Hôtel Panorama"
        identite.denomination = "Hôtel Panorama SAS"
        identite.adresse_siege = "1 rue de la Gare, 06130 Grasse"
        identite.siren = "123456789"
        identite.siret = "12345678900012"
        identite.regime_tva = RegimeTVA.assujetti
        identite.taux_hebergement_pour_mille = 100
        session.add(double)
        session.flush()
        chambre = Chambre(nom="101", position=1, type_chambre_id=double.id)
        session.add(chambre)
        session.flush()

        resa_sejour = Reservation(rcode=8601)
        resa_conso = Reservation(rcode=8701)
        session.add_all([resa_sejour, resa_conso])
        session.flush()

        sejour_facture = Sejour(
            reservation_id=resa_sejour.id,
            chambre_id=chambre.id,
            date_debut=debut,
            date_fin=fin,
            prix_nuit_centimes=10000,
        )
        sejour_libre = Sejour(
            reservation_id=resa_conso.id,
            chambre_id=chambre.id,
            date_debut=debut + timedelta(days=5),
            date_fin=fin + timedelta(days=5),
            prix_nuit_centimes=10000,
        )
        conso_facturee = Consommation(
            reservation_id=resa_conso.id,
            chambre_id=chambre.id,
            importee_wubook=True,
            libelle="Petit-déjeuner",
            quantite=2,
            prix_unitaire_centimes=1200,
        )
        session.add_all([sejour_facture, sejour_libre, conso_facturee])
        session.flush()
        synchroniser_taxes_sejour_en_session(session, sejour_facture, nouveau=True)
        synchroniser_taxes_sejour_en_session(session, sejour_libre, nouveau=True)
        session.commit()
        resa_sejour_id, sejour_facture_id = resa_sejour.id, sejour_facture.id
        resa_conso_id, conso_facturee_id = resa_conso.id, conso_facturee.id

    emettre_facture(preparer_apercu(resa_sejour_id, destinataire_de_sejour(resa_sejour_id)), uuid4())
    emettre_facture(
        preparer_apercu(
            resa_conso_id,
            destinataire_de_sejour(resa_conso_id),
            selection=SelectionFacture(consommation_ids=(conso_facturee_id,)),
        ),
        uuid4(),
    )

    modif_sejour = _resa_wubook(
        code=8602,
        arrival=debut,
        departure=fin + timedelta(days=1),
        amount=180.0,
        modified_reservations=[8601],
        extra={
            "booked_rooms": [
                {
                    "room_id": 329039,
                    "roomdays": [
                        {"day": (debut + timedelta(days=i)).strftime("%d/%m/%Y"), "price": 60.0, "rate_id": 0}
                        for i in range(3)
                    ],
                }
            ]
        },
    )
    modif_conso = _resa_wubook(
        code=8702,
        arrival=debut + timedelta(days=5),
        departure=fin + timedelta(days=5),
        amount=100.0,
        modified_reservations=[8701],
    )
    sources = {8602: modif_sejour, 8702: modif_conso}
    monkeypatch.setattr(reservations_internet, "obtenir_reservation_internet", lambda code: sources.get(code))
    enregistrer_config_wubook_hotel(lcode="123456", token="token-test")
    monkeypatch.setattr(FetchingReservations, "fetch_booking", lambda _self, _code: None)

    brouillon_sejour = preparer_brouillon_internet(8602, modification=True)
    with pytest.raises(ErreurImportInternet, match="avoir"):
        enregistrer_reservation_internet(
            8602,
            None,
            brouillon_sejour["reservation"],
            None,
            brouillon_sejour["lignes"],
            brouillon_sejour["consommations"],
            modification=brouillon_sejour["modification_internet"],
        )

    brouillon_conso = preparer_brouillon_internet(8702, modification=True)
    with pytest.raises(ErreurImportInternet, match="avoir"):
        enregistrer_reservation_internet(
            8702,
            None,
            brouillon_conso["reservation"],
            None,
            brouillon_conso["lignes"],
            brouillon_conso["consommations"],
            modification=brouillon_conso["modification_internet"],
        )

    with Session(base) as session:
        resa_1 = session.get(Reservation, resa_sejour_id)
        sejour_1 = session.get(Sejour, sejour_facture_id)
        assert resa_1.rcode == 8601
        assert (sejour_1.date_debut, sejour_1.date_fin) == (debut, fin)

        resa_2 = session.get(Reservation, resa_conso_id)
        conso_2 = session.get(Consommation, conso_facturee_id)
        assert resa_2.rcode == 8701
        assert conso_2 is not None and conso_2.facture_id is not None


def _room_wubook(room_id: int, name: str, shortname: str, *, subroom: int = 0) -> Room:
    return Room.model_validate(
        {
            "id": room_id,
            "name": name,
            "shortname": shortname,
            "occupancy": 2,
            "men": 2,
            "children": 0,
            "subroom": subroom,
            "anchorate": 0,
            "price": 80.0,
            "availability": 4,
            "board": "nb",
            "woodoo": 1,
            "dec_avail": 0,
            "min_price": 0,
            "max_price": 0,
            "rtype": 1,
            "rtype_name": "Room",
        }
    )


def test_lister_resout_noms_chambres_via_wubook_et_ancillary_sans_catalogue_local(base, monkeypatch) -> None:
    aujourd_hui = date(2026, 11, 29)
    with Session(base) as session:
        session.add(TypeChambre(libelle="Suite Locale", wubook_id=111))
        session.commit()

    payload_ota = _payload_wubook(code=3004, arrival=aujourd_hui, id_channel=2, room_id=999001)
    payload_ota["booked_rooms"][0]["ancillary"] = {"channel_room_name": "Chambre Supérieure OTA"}
    reservations_api = (
        _resa_wubook(code=3001, arrival=aujourd_hui, id_channel=0, room_id=111),
        _resa_wubook(code=3002, arrival=aujourd_hui, id_channel=0, room_id=329039),
        _resa_wubook(code=3003, arrival=aujourd_hui, id_channel=0, room_id=405127),
        _reservation("fetch_bookings", payload_ota),
        _resa_wubook(code=3005, arrival=aujourd_hui, id_channel=0, room_id=999001),
        _resa_wubook(code=3006, arrival=aujourd_hui, id_channel=0, room_id=999002),
    )

    enregistrer_config_wubook_hotel(lcode="123456", token="token-test")
    monkeypatch.setattr(
        FetchingReservations,
        "fetch_bookings",
        lambda self, dfrom, dto, axis="created": DatedBatch(reservations=reservations_api),
    )
    monkeypatch.setattr(
        HandlingRooms,
        "fetch_rooms",
        lambda self: [
            _room_wubook(111, "Suite WuBook", "SUI"),
            _room_wubook(329039, "Double Classique", "2C"),
            _room_wubook(405127, "Single Classique", "1C", subroom=329039),
        ],
    )

    telecharger_reservations_wubook(aujourd_hui=aujourd_hui, horizon_jours=10)
    lignes, _ = lister_reservations_internet(aujourd_hui=aujourd_hui)
    par_rcode = {ligne["rcode"]: ligne for ligne in lignes}

    assert par_rcode[3001]["chambres"] == "Suite Locale"
    assert par_rcode[3002]["chambres"] == "Double Classique"
    assert par_rcode[3003]["chambres"] == "Single Classique"
    assert par_rcode[3004]["chambres"] == "Chambre Supérieure OTA"
    assert par_rcode[3005]["chambres"] == "Chambre Supérieure OTA"
    assert par_rcode[3006]["chambres"] == "#999002"


def test_lister_resout_noms_chambres_en_cache_existant_et_tolere_echec_fetch_rooms(base, monkeypatch) -> None:
    aujourd_hui = date(2026, 11, 29)
    enregistrer_config_wubook_hotel(lcode="123456", token="token-test")

    appels_fetch_rooms = 0

    def fetch_rooms_ok(self):
        nonlocal appels_fetch_rooms
        appels_fetch_rooms += 1
        return [_room_wubook(329039, "Double Classique", "2C")]

    monkeypatch.setattr(HandlingRooms, "fetch_rooms", fetch_rooms_ok)
    ecrire_cache_reservations_internet(
        {3101: _resa_wubook(code=3101, arrival=aujourd_hui, id_channel=0, room_id=329039)}
    )

    lignes_1, _ = lister_reservations_internet(aujourd_hui=aujourd_hui)
    lignes_2, _ = lister_reservations_internet(aujourd_hui=aujourd_hui)
    assert lignes_1[0]["chambres"] == "Double Classique"
    assert lignes_2[0]["chambres"] == "Double Classique"
    assert appels_fetch_rooms == 1

    vider_cache_reservations_internet()
    appels_echec = 0

    def fetch_rooms_ko(self):
        nonlocal appels_echec
        appels_echec += 1
        raise OSError("WuBook indisponible (token-test)")

    payload_ota = _payload_wubook(code=3102, arrival=aujourd_hui, id_channel=2, room_id=329039)
    payload_ota["booked_rooms"][0]["ancillary"] = {"channel_room_name": "Double Éco Booking"}
    monkeypatch.setattr(HandlingRooms, "fetch_rooms", fetch_rooms_ko)
    resa_ota = _reservation("fetch_bookings", payload_ota)
    monkeypatch.setattr(
        FetchingReservations,
        "fetch_bookings",
        lambda self, dfrom, dto, axis="created": DatedBatch(reservations=(resa_ota,)),
    )

    assert telecharger_reservations_wubook(aujourd_hui=aujourd_hui, horizon_jours=10) == 1
    lignes_secours, _ = lister_reservations_internet(aujourd_hui=aujourd_hui)
    assert lignes_secours[0]["chambres"] == "Double Éco Booking"
    assert appels_echec == 1


@pytest.mark.parametrize("addon_id_wubook", [25344, "25344"])
def test_import_produit_lie_recurrent_repartit_ou_ajoute_premiere_nuitee(
    base, monkeypatch, addon_id_wubook: int | str
) -> None:
    debut = date(2026, 12, 14)
    with Session(base) as session:
        double = TypeChambre(libelle="Double", wubook_id=329039)
        session.add(double)
        session.flush()
        chambre = Chambre(nom="101", position=1, type_chambre_id=double.id)
        session.add(chambre)
        session.add(
            Produit(
                nom="Petit-déjeuner",
                prix_unitaire_centimes=1200,
                taux_tva_pour_mille=55,
                recurrent=True,
                wubook_addon_id=25344,
                wubook_quantite_par_jour=False,
            )
        )
        session.commit()
        chambre_id = chambre.id

    def _resa_directe(code: int, nb_nuits: int, number: int, price: float) -> WubookReservation:
        fin = debut + timedelta(days=nb_nuits)
        roomdays = [
            {"day": (debut + timedelta(days=i)).strftime("%d/%m/%Y"), "price": 60.0, "rate_id": 0}
            for i in range(nb_nuits)
        ]
        return _resa_wubook(
            code=code,
            arrival=debut,
            departure=fin,
            id_channel=0,
            amount=60.0 * nb_nuits + price,
            extra={
                "booked_rooms": [{"room_id": 329039, "roomdays": roomdays}],
                "addons_list": [
                    {
                        "id": addon_id_wubook,
                        "name": "Petit-Déjeuner Continental (total)",
                        "number": number,
                        "perday": 0,
                        "price": price,
                    }
                ],
            },
        )

    ecrire_cache_reservations_internet(
        {
            9801: _resa_directe(9801, 2, 4, 40.0),
            9802: _resa_directe(9802, 3, 2, 20.0),
            9803: _resa_directe(9803, 2, 3, 30.0),
            9804: _resa_directe(9804, 2, 3, 25.0),
        }
    )

    [conso_divisible] = preparer_brouillon_internet(9801)["consommations"]
    assert conso_divisible["libelle"] == "Petit-déjeuner"
    assert conso_divisible["taux_tva_pour_mille"] == 55
    assert conso_divisible["chambre_id"] == chambre_id
    assert conso_divisible["quantite_par_jour"] == 2
    assert conso_divisible["dates"] == [debut, debut + timedelta(days=1)]
    assert (conso_divisible["quantite"], conso_divisible["prix_unitaire_centimes"], conso_divisible["montant"]) == (
        4,
        1000,
        4000,
    )

    brouillon_9802 = preparer_brouillon_internet(9802)
    [conso_non_div_3n] = brouillon_9802["consommations"]
    assert conso_non_div_3n["libelle"] == "Petit-déjeuner"
    assert conso_non_div_3n["taux_tva_pour_mille"] == 55
    assert conso_non_div_3n["chambre_id"] == chambre_id
    assert conso_non_div_3n["quantite_par_jour"] == 2
    assert conso_non_div_3n["dates"] == [debut]
    assert (conso_non_div_3n["quantite"], conso_non_div_3n["prix_unitaire_centimes"], conso_non_div_3n["montant"]) == (
        2,
        1000,
        2000,
    )

    [conso_non_div_2n] = preparer_brouillon_internet(9803)["consommations"]
    assert conso_non_div_2n["quantite_par_jour"] == 3
    assert conso_non_div_2n["dates"] == [debut]
    assert (conso_non_div_2n["quantite"], conso_non_div_2n["prix_unitaire_centimes"], conso_non_div_2n["montant"]) == (
        3,
        1000,
        3000,
    )

    [conso_montant_non_div] = preparer_brouillon_internet(9804)["consommations"]
    assert conso_montant_non_div["quantite_par_jour"] == 1
    assert conso_montant_non_div["dates"] == [debut]
    assert (
        conso_montant_non_div["quantite"],
        conso_montant_non_div["prix_unitaire_centimes"],
        conso_montant_non_div["montant"],
    ) == (1, 2500, 2500)

    resultat = enregistrer_reservation_internet(
        9802, None, {}, None, brouillon_9802["lignes"], brouillon_9802["consommations"]
    )
    fiche = fiche_sejour(resultat.reservation_id)
    [conso_bdd] = fiche["consommations"]
    assert conso_bdd["libelle"] == "Petit-déjeuner"
    assert conso_bdd["chambre_id"] == chambre_id
    assert conso_bdd["quantite_par_jour"] == 2
    assert conso_bdd["dates"] == [debut]
    assert (conso_bdd["quantite"], conso_bdd["prix_unitaire_centimes"], conso_bdd["montant"]) == (2, 1000, 2000)
    with Session(base) as session:
        ligne_bdd = session.exec(
            select(Consommation).where(Consommation.reservation_id == resultat.reservation_id)
        ).one()
        assert ligne_bdd.taux_tva_pour_mille == 55
        assert ligne_bdd.quantite_par_jour == 2
        assert [jour.date for jour in ligne_bdd.dates] == [debut]


def test_import_produit_lie_non_recurrent_et_fallback_habituel(base) -> None:
    debut = date(2026, 12, 14)
    with Session(base) as session:
        double = TypeChambre(libelle="Double", wubook_id=329039)
        session.add(double)
        session.flush()
        session.add(Chambre(nom="101", position=1, type_chambre_id=double.id))
        session.add_all(
            [
                Produit(
                    nom="Place de parking",
                    prix_unitaire_centimes=1500,
                    taux_tva_pour_mille=200,
                    recurrent=False,
                    wubook_addon_id=31344,
                    wubook_quantite_par_jour=True,
                ),
                Produit(
                    nom="Corbeille de fruits",
                    prix_unitaire_centimes=800,
                    taux_tva_pour_mille=55,
                    recurrent=False,
                ),
            ]
        )
        session.commit()

    jours = [debut + timedelta(days=i) for i in range(2)]
    roomdays = [{"day": jour.strftime("%d/%m/%Y"), "price": 60.0, "rate_id": 0} for jour in jours]
    ecrire_cache_reservations_internet(
        {
            9805: _resa_wubook(
                code=9805,
                arrival=debut,
                departure=debut + timedelta(days=2),
                id_channel=0,
                amount=180.0,
                extra={
                    "booked_rooms": [{"room_id": 329039, "roomdays": roomdays}],
                    "addons_list": [
                        {"id": 31344, "name": "Parking WuBook", "number": 1, "perday": 0, "price": 20.0},
                        {"id": 99999, "name": "Corbeille de fruits", "number": 1, "perday": 0, "price": 8.0},
                        {"id": None, "name": "Supplément inconnu", "number": 1, "perday": 0, "price": 12.0},
                        {"id": "abc", "name": "Service bagages", "number": 2, "perday": 0, "price": 10.0},
                        {"id": True, "name": "Navette", "number": 1, "perday": 0, "price": 10.0},
                    ],
                },
            )
        }
    )

    consos = preparer_brouillon_internet(9805)["consommations"]
    parking, corbeille, inconnu, bagages, navette = consos
    assert (parking["libelle"], parking["taux_tva_pour_mille"], parking["quantite"], parking["montant"]) == (
        "Place de parking",
        200,
        2,
        2000,
    )
    assert "quantite_par_jour" not in parking and "dates" not in parking
    assert (corbeille["libelle"], corbeille["taux_tva_pour_mille"], corbeille["montant"]) == (
        "Corbeille de fruits",
        55,
        800,
    )
    assert (inconnu["libelle"], inconnu["taux_tva_pour_mille"], inconnu["montant"]) == ("Supplément inconnu", 100, 1200)
    assert (bagages["libelle"], bagages["taux_tva_pour_mille"], bagages["quantite"], bagages["montant"]) == (
        "Service bagages",
        100,
        2,
        1000,
    )
    assert (navette["libelle"], navette["taux_tva_pour_mille"], navette["montant"]) == ("Navette", 100, 1000)


def test_import_produit_lie_recurrent_sans_chambre_attribuee(base) -> None:
    debut = date(2026, 12, 14)
    fin = debut + timedelta(days=3)
    with Session(base) as session:
        double = TypeChambre(libelle="Double", wubook_id=329039)
        suite = TypeChambre(libelle="Suite", wubook_id=469743)
        session.add_all([double, suite])
        session.flush()
        chambre_suite = Chambre(nom="301", position=1, type_chambre_id=suite.id)
        session.add(chambre_suite)
        session.add(
            Produit(
                nom="Petit-déjeuner",
                prix_unitaire_centimes=1000,
                taux_tva_pour_mille=55,
                recurrent=True,
                wubook_addon_id=25344,
                wubook_quantite_par_jour=False,
            )
        )
        session.commit()
        chambre_id = chambre_suite.id

    jours = [debut + timedelta(days=i) for i in range(3)]
    roomdays = [{"day": jour.strftime("%d/%m/%Y"), "price": 60.0, "rate_id": 0} for jour in jours]
    ecrire_cache_reservations_internet(
        {
            9806: _resa_wubook(
                code=9806,
                arrival=debut,
                departure=fin,
                id_channel=0,
                amount=200.0,
                extra={
                    "booked_rooms": [{"room_id": 329039, "roomdays": roomdays}],
                    "addons_list": [
                        {
                            "id": 25344,
                            "name": "Petit-Déjeuner Continental (total)",
                            "number": 2,
                            "perday": 0,
                            "price": 20.0,
                        }
                    ],
                },
            )
        }
    )

    brouillon = preparer_brouillon_internet(9806)
    assert brouillon["chambres_manquantes"] is True
    [conso] = brouillon["consommations"]
    assert conso["libelle"] == "Petit-déjeuner"
    assert conso["chambre_id"] is None
    assert conso["quantite_par_jour"] == 2
    assert conso["dates"] == [debut]
    assert (conso["quantite"], conso["montant"]) == (2, 2000)

    brouillon["lignes"][0]["chambre_id"] = chambre_id
    brouillon["lignes"][0]["chambre_nom"] = "301"
    brouillon["lignes"][0]["chambre_manquante"] = False
    resultat = enregistrer_reservation_internet(9806, None, {}, None, brouillon["lignes"], brouillon["consommations"])
    [conso_bdd] = fiche_sejour(resultat.reservation_id)["consommations"]
    assert conso_bdd["chambre_id"] == chambre_id
    assert conso_bdd["quantite_par_jour"] == 2
    assert conso_bdd["dates"] == [debut]
    assert (conso_bdd["quantite"], conso_bdd["montant"]) == (2, 2000)


def test_notes_informatiques_affichent_nom_chambre_pour_room_id(base, monkeypatch) -> None:
    debut = date(2026, 12, 15)
    fin = debut + timedelta(days=2)
    with Session(base) as session:
        double = TypeChambre(libelle="Double Éco", wubook_id=329039)
        session.add(double)
        session.flush()
        chambre_101 = Chambre(nom="101", position=1, type_chambre_id=double.id)
        chambre_102 = Chambre(nom="102", position=2, type_chambre_id=double.id)
        virtuelle = ChambreVirtuelle(
            type_chambre_id=double.id,
            nom_raccourci="SGL",
            prix_defaut=70,
            prix_mini=50,
            wubook_id=405127,
        )
        session.add_all([chambre_101, chambre_102, virtuelle])
        session.flush()
        session.add(ChambreChambreVirtuelle(chambre_id=chambre_102.id, chambre_virtuelle_id=virtuelle.id))
        session.commit()

    enregistrer_config_wubook_hotel(lcode="123456", token="token-test")
    monkeypatch.setattr(
        HandlingRooms,
        "fetch_rooms",
        lambda self: [_room_wubook(555001, "Triple Supérieure", "3S")],
    )

    def _roomdays(prix: float) -> list[dict]:
        jours = [debut + timedelta(days=i) for i in range(2)]
        return [{"day": jour.strftime("%d/%m/%Y"), "price": prix, "rate_id": 0} for jour in jours]

    ecrire_cache_reservations_internet(
        {
            9901: _resa_wubook(
                code=9901,
                arrival=debut,
                departure=fin,
                id_channel=0,
                amount=260.0,
                extra={
                    "booked_rooms": [
                        {"room_id": 329039, "roomdays": _roomdays(70.0)},
                        {"room_id": 405127, "roomdays": _roomdays(60.0)},
                    ]
                },
            ),
            9902: _resa_wubook(
                code=9902,
                arrival=debut,
                departure=fin,
                id_channel=0,
                amount=160.0,
                room_id=555001,
            ),
            9903: _resa_wubook(
                code=9903,
                arrival=debut,
                departure=fin,
                id_channel=2,
                amount=240.0,
                extra={
                    "booked_rooms": [
                        {
                            "room_id": 999001,
                            "ancillary": {"channel_room_name": "Suite OTA"},
                            "roomdays": _roomdays(60.0),
                        },
                        {
                            "room_id": 999002,
                            "roomdays": _roomdays(60.0),
                        },
                    ]
                },
            ),
        }
    )

    brouillon_local = preparer_brouillon_internet(9901)
    notes_locales = brouillon_local["reservation"]["notes_informatiques"]
    assert "Chambre #1 : Double Éco (room_id=329039)" in notes_locales
    assert "Chambre #2 : SGL (room_id=405127)" in notes_locales

    resultat = enregistrer_reservation_internet(
        9901,
        None,
        {"notes_informatiques": notes_locales},
        None,
        brouillon_local["lignes"],
        brouillon_local["consommations"],
    )
    notes_enregistrees = fiche_sejour(resultat.reservation_id)["reservation"]["notes_informatiques"]
    assert "Chambre #1 : Double Éco (room_id=329039)" in notes_enregistrees
    assert "Chambre #2 : SGL (room_id=405127)" in notes_enregistrees

    notes_distantes = preparer_brouillon_internet(9902)["reservation"]["notes_informatiques"]
    assert "Chambre #1 : Triple Supérieure (room_id=555001)" in notes_distantes

    notes_secours = preparer_brouillon_internet(9903)["reservation"]["notes_informatiques"]
    assert "Chambre #1 : Suite OTA (room_id=999001)" in notes_secours
    assert "Chambre #2 (room_id=999002)" in notes_secours
    assert "Chambre #2 : " not in notes_secours


def test_alerte_annulation_wubook_confirmee_ou_ignoree(base, hotel_defaut_id: int) -> None:
    from ma_receptionniste.saisie import annuler_reservation, reprendre_reservation

    aujourd_hui = aujourd_hui_hotel()
    with Session(base) as session:
        r1 = Reservation(rcode=8801, nom_occupant="Client A", statut=StatutReservation.confirmee)
        r2 = Reservation(rcode=8802, nom_occupant="Client B", statut=StatutReservation.confirmee)
        r3 = Reservation(rcode=8803, nom_occupant="Client C", statut=StatutReservation.no_show)
        session.add_all([r1, r2, r3])
        session.commit()
        r1_id, r2_id = r1.id, r2.id

    ecrire_cache_reservations_internet(
        {
            8801: _resa_wubook(code=8801, status=5, was_modified=0, arrival=aujourd_hui),
            8802: _resa_wubook(code=8802, status=5, was_modified=0, arrival=aujourd_hui),
            8803: _resa_wubook(code=8803, status=5, was_modified=0, arrival=aujourd_hui),
        }
    )

    # r3 est déjà en no_show -> son annulation WuBook n'est plus en attente dans Réservations Internet
    lignes, _ = lister_reservations_internet(aujourd_hui=aujourd_hui)
    assert {item["rcode"] for item in lignes} == {8801, 8802}

    # Avant traitement, le cache signale une annulation WuBook à confirmer sur la fiche
    assert fiche_sejour(r1_id)["annulation_wubook_a_confirmer"] is True
    assert traiter_annulation_internet(8801) == r1_id
    assert fiche_sejour(r1_id)["annulation_wubook_a_confirmer"] is True

    # Confirmer l'annulation locale masque le bandeau et le garde masqué même si reprise ensuite
    annuler_reservation(r1_id)
    assert fiche_sejour(r1_id)["annulation_wubook_a_confirmer"] is False
    reprendre_reservation(r1_id, None)
    assert fiche_sejour(r1_id)["annulation_wubook_a_confirmer"] is False

    # Ignorer l'alerte depuis la fiche r2 la marque confirmée
    assert traiter_annulation_internet(8802) == r2_id
    assert ignorer_alerte_annulation_wubook(r2_id) is True
    assert fiche_sejour(r2_id)["annulation_wubook_a_confirmer"] is False
    with Session(base) as session:
        ligne = session.get(AnnulationInternetTraitee, (hotel_defaut_id, 8802))
        assert ligne is not None and ligne.confirmee is True


@pytest.mark.parametrize(
    ("fount_brut", "partenaire_attendu"),
    [
        ("1946abbfb5d94fb6961da5eb657408e3", "YouBook"),
        ("wowowowowowwowowowowowowwowowowo", "WooDoo Online Reception"),
        ("4ecadd502b4eecea08aba6b3ef74dc72", "Google Free Booking Link"),
        ("f41t22170134e2dc176c3c4eehb5ab4a", "Alien"),
        ("1946ABBFB5D94FB6961DA5EB657408E3", "YouBook"),
    ],
)
def test_import_identifie_partenaire_depuis_fount(
    base, monkeypatch, fount_brut: str, partenaire_attendu: str
) -> None:
    aujourd_hui = date.today()
    with Session(base) as session:
        double = TypeChambre(libelle="Double", wubook_id=329039)
        session.add(double)
        session.flush()
        session.add(Chambre(nom="101", position=1, type_chambre_id=double.id))
        session.commit()

    payload = _payload_wubook(
        code=8901,
        arrival=aujourd_hui,
        departure=aujourd_hui + timedelta(days=2),
        id_channel=0,
        extra={"fount": fount_brut},
    )
    enregistrer_config_wubook_hotel(lcode="123456", token="token-test")
    monkeypatch.setattr(FetchingReservations, "_call", lambda self, method, args: [payload])
    telecharger_reservations_wubook(aujourd_hui=aujourd_hui, horizon_jours=5)

    lignes, _ = lister_reservations_internet(aujourd_hui=aujourd_hui)
    assert len(lignes) == 1
    assert lignes[0]["canal"] == partenaire_attendu

    brouillon = preparer_brouillon_internet(8901)
    assert brouillon is not None
    assert brouillon["reservation"]["partenaire"] == partenaire_attendu
    assert f"Fount WuBook : {partenaire_attendu} ({fount_brut})" in brouillon["reservation"]["notes_informatiques"]

    resultat = enregistrer_reservation_internet(
        8901,
        None,
        brouillon["reservation"],
        None,
        brouillon["lignes"],
        brouillon["consommations"],
    )
    fiche = fiche_sejour(resultat.reservation_id)
    assert fiche["reservation"]["partenaire"] == partenaire_attendu
    assert f"Fount WuBook : {partenaire_attendu} ({fount_brut})" in fiche["reservation"]["notes_informatiques"]
    with Session(base) as session:
        creee = session.get(Reservation, resultat.reservation_id)
        assert creee is not None
        assert creee.partenaire == partenaire_attendu


@pytest.mark.parametrize(
    ("extra_fount", "fount_attendu"),
    [
        ({}, None),
        ({"fount": ""}, None),
        ({"fount": "0"}, None),
        ({"fount": 0}, None),
        ({"fount": "fount-inconnu"}, "fount-inconnu"),
    ],
)
def test_import_hors_ota_sans_fount_reconnu_ne_met_pas_direct(
    base, monkeypatch, extra_fount: dict, fount_attendu: str | None
) -> None:
    aujourd_hui = date.today()
    with Session(base) as session:
        double = TypeChambre(libelle="Double", wubook_id=329039)
        session.add(double)
        session.flush()
        session.add(Chambre(nom="101", position=1, type_chambre_id=double.id))
        session.commit()

    payload = _payload_wubook(
        code=8902,
        arrival=aujourd_hui,
        departure=aujourd_hui + timedelta(days=2),
        id_channel=0,
        extra={**extra_fount, "channel_reservation_code": "EXT-123"},
    )
    enregistrer_config_wubook_hotel(lcode="123456", token="token-test")
    monkeypatch.setattr(FetchingReservations, "_call", lambda self, method, args: [payload])
    telecharger_reservations_wubook(aujourd_hui=aujourd_hui, horizon_jours=5)

    lignes, _ = lister_reservations_internet(aujourd_hui=aujourd_hui)
    assert lignes[0]["canal"] == "—"

    brouillon = preparer_brouillon_internet(8902)
    assert brouillon is not None
    assert brouillon["reservation"]["partenaire"] is None
    assert brouillon["reservation"]["notes"] == "EXT-123"
    if fount_attendu is not None:
        assert f"Fount WuBook : {fount_attendu}" in brouillon["reservation"]["notes_informatiques"]
    else:
        assert "Fount WuBook" not in brouillon["reservation"]["notes_informatiques"]

    resultat = enregistrer_reservation_internet(
        8902,
        None,
        brouillon["reservation"],
        None,
        brouillon["lignes"],
        brouillon["consommations"],
    )
    with Session(base) as session:
        creee = session.get(Reservation, resultat.reservation_id)
        assert creee is not None
        assert creee.partenaire is None


@pytest.mark.parametrize(
    ("fount_modif", "partenaire_attendu"),
    [
        (None, "Téléphone"),
        ("fount-inconnu", "Téléphone"),
        ("1946abbfb5d94fb6961da5eb657408e3", "YouBook"),
    ],
)
def test_modification_wubook_preserve_partenaire_si_fount_inconnu_ou_absent(
    base, monkeypatch, fount_modif: str | None, partenaire_attendu: str
) -> None:
    aujourd_hui = date.today()
    with Session(base) as session:
        double = TypeChambre(libelle="Double", wubook_id=329039)
        dossier = Reservation(rcode=8910, partenaire="Téléphone")
        session.add_all([double, dossier])
        session.flush()
        chambre = Chambre(nom="101", position=1, type_chambre_id=double.id)
        session.add(chambre)
        session.flush()
        session.add(
            Sejour(
                reservation_id=dossier.id,
                chambre_id=chambre.id,
                date_debut=aujourd_hui,
                date_fin=aujourd_hui + timedelta(days=2),
            )
        )
        session.commit()
        dossier_id = dossier.id

    extra = {"fount": fount_modif} if fount_modif is not None else {}
    payload = _payload_wubook(
        code=8911,
        arrival=aujourd_hui,
        departure=aujourd_hui + timedelta(days=2),
        id_channel=0,
        modified_reservations=[8910],
        extra=extra,
    )
    enregistrer_config_wubook_hotel(lcode="123456", token="token-test")
    monkeypatch.setattr(FetchingReservations, "_call", lambda self, method, args: [payload])
    telecharger_reservations_wubook(aujourd_hui=aujourd_hui, horizon_jours=5)

    brouillon = preparer_brouillon_internet(8911, modification=True)
    assert brouillon is not None
    assert brouillon["id"] == dossier_id
    assert brouillon["reservation"]["partenaire"] == partenaire_attendu

    enregistrer_reservation_internet(
        8911,
        None,
        brouillon["reservation"],
        None,
        brouillon["lignes"],
        brouillon["consommations"],
        modification=brouillon["modification_internet"],
    )
    with Session(base) as session:
        dossier_maj = session.get(Reservation, dossier_id)
        assert dossier_maj is not None
        assert dossier_maj.partenaire == partenaire_attendu


def _verifier_couverture_tranches(tranches: list[tuple[date, date]], debut: date, fin: date) -> None:
    assert tranches
    assert tranches[0][0] == debut
    assert tranches[-1][1] == fin
    for i, (d, f) in enumerate(tranches):
        assert d <= f
        if i > 0:
            assert d == tranches[i - 1][1] + timedelta(days=1)


def test_planifier_tranches_sans_arrivees_conserve_decoupage_60_jours() -> None:
    debut = date(2026, 11, 28)
    fin = debut + timedelta(days=366)  # 367 jours inclus

    tranches = _planifier_tranches(debut, fin, [])

    assert len(tranches) == 7
    _verifier_couverture_tranches(tranches, debut, fin)
    assert [(f - d).days + 1 for d, f in tranches] == [60, 60, 60, 60, 60, 60, 7]


def test_planifier_tranches_arrivees_denses_et_jour_sature() -> None:
    debut = date(2026, 7, 1)
    fin = debut + timedelta(days=29)
    arrivees_denses = [debut + timedelta(days=j) for j in range(30) for _ in range(10)]

    tranches = _planifier_tranches(debut, fin, arrivees_denses)
    _verifier_couverture_tranches(tranches, debut, fin)
    for d, f in tranches:
        assert sum(1 for jour in arrivees_denses if d <= jour <= f) <= 90

    # Un seul jour au-dessus de 90 réservations forme sa propre tranche, même suivi d'un jour vide.
    jour_sature = debut + timedelta(days=2)
    arrivees_saturees = [debut] * 5 + [jour_sature] * 95 + [debut + timedelta(days=4)] * 5
    tranches_saturees = _planifier_tranches(debut, debut + timedelta(days=4), arrivees_saturees)
    _verifier_couverture_tranches(tranches_saturees, debut, debut + timedelta(days=4))
    assert (jour_sature, jour_sature) in tranches_saturees


def test_telecharger_utilise_cache_pour_eviter_overflows_au_second_appel(monkeypatch) -> None:
    aujourd_hui = date(2026, 7, 2)
    veille = aujourd_hui - timedelta(days=1)
    toutes = [
        _resa_wubook(code=95000 + j * 10 + k, arrival=veille + timedelta(days=j))
        for j in range(30)
        for k in range(10)
    ]

    appels: list[tuple[date, date, bool]] = []

    def faux_fetch_bookings(self, dfrom: date, dto: date, *, axis: str = "created") -> DatedBatch:
        filtrees = [r for r in toutes if dfrom <= r.arrival <= dto]
        lot = DatedBatch(reservations=tuple(filtrees[:FETCH_CAP]))
        appels.append((dfrom, dto, lot.overflow))
        return lot

    enregistrer_config_wubook_hotel(lcode="123456", token="token-test")
    monkeypatch.setattr(FetchingReservations, "fetch_bookings", faux_fetch_bookings)

    t0 = datetime(2026, 7, 2, 10, 0, tzinfo=UTC)
    total_1 = telecharger_reservations_wubook(aujourd_hui=aujourd_hui, horizon_jours=28, maintenant=t0)
    appels_1 = list(appels)
    appels.clear()

    total_2 = telecharger_reservations_wubook(
        aujourd_hui=aujourd_hui, horizon_jours=28, maintenant=t0 + timedelta(minutes=5)
    )
    appels_2 = list(appels)

    assert total_1 == len(toutes)
    assert total_2 == total_1
    assert any(overflow for _, _, overflow in appels_1)
    assert len(appels_2) < len(appels_1)
    assert not any(overflow for _, _, overflow in appels_2)


def test_quota_refuse_par_wubook_bloque_pendant_une_heure_et_conserve_cache(base, monkeypatch) -> None:
    enregistrer_config_wubook_hotel(lcode="123456", token="token-test")
    t0 = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)

    mode = "ok"
    appels = 0

    def faux_fetch_bookings(self, dfrom: date, dto: date, *, axis: str = "created") -> DatedBatch:
        nonlocal appels
        appels += 1
        if mode == "quota":
            raise ConnectionError(
                "fetch_bookings failed (-21): More than 288 (299+) fetch_bookings() calls "
                "in the last 43200 seconds for 123456 (client=1.2.3.4). Please wait."
            )
        return DatedBatch(reservations=(_resa_wubook(code=7101 if mode == "ok" else 7102),))

    monkeypatch.setattr(FetchingReservations, "fetch_bookings", faux_fetch_bookings)

    assert telecharger_reservations_wubook(horizon_jours=1, maintenant=t0) == 1
    assert obtenir_reservation_internet(7101) is not None

    mode = "quota"
    t_refus = t0 + timedelta(minutes=10)
    with pytest.raises(QuotaWubookAtteint) as exc_info:
        telecharger_reservations_wubook(horizon_jours=1, maintenant=t_refus)
    assert exc_info.value.reprise_le == t_refus + timedelta(hours=1)
    assert obtenir_reservation_internet(7101) is not None

    appels_avant_blocage = appels
    with pytest.raises(QuotaWubookAtteint) as exc_bloque:
        telecharger_reservations_wubook(horizon_jours=1, maintenant=t_refus + timedelta(minutes=30))
    assert exc_bloque.value.reprise_le == t_refus + timedelta(hours=1)
    assert appels == appels_avant_blocage

    mode = "reprise"
    assert telecharger_reservations_wubook(horizon_jours=1, maintenant=t_refus + timedelta(hours=1)) == 1
    assert appels == appels_avant_blocage + 1
    assert obtenir_reservation_internet(7102) is not None


def test_erreur_concurrence_wubook_code_21_nest_pas_traitee_comme_quota(base, monkeypatch) -> None:
    enregistrer_config_wubook_hotel(lcode="123456", token="token-test")
    t0 = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    echouer = True
    appels = 0

    def faux_fetch_bookings(self, dfrom: date, dto: date, *, axis: str = "created") -> DatedBatch:
        nonlocal appels
        appels += 1
        if echouer:
            raise ConnectionError("fetch_bookings failed (-21): too many concurrent calls for the same property")
        return DatedBatch(reservations=(_resa_wubook(code=7201),))

    monkeypatch.setattr(FetchingReservations, "fetch_bookings", faux_fetch_bookings)

    with pytest.raises(ImportWubookImpossible) as exc_info:
        telecharger_reservations_wubook(horizon_jours=1, maintenant=t0)
    assert not isinstance(exc_info.value, QuotaWubookAtteint)

    echouer = False
    assert telecharger_reservations_wubook(horizon_jours=1, maintenant=t0 + timedelta(seconds=5)) == 1
    assert appels == 2


def test_journal_plafond_auto_manuel_et_expiration_12h(base, monkeypatch) -> None:
    enregistrer_config_wubook_hotel(lcode="123456", token="token-test")
    appels = 0

    def faux_fetch_bookings(self, dfrom: date, dto: date, *, axis: str = "created") -> DatedBatch:
        nonlocal appels
        appels += 1
        return DatedBatch(reservations=())

    monkeypatch.setattr(FetchingReservations, "fetch_bookings", faux_fetch_bookings)

    t0 = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
    # 70 appels à t0, puis 126 appels à t0 + 1 h = 196 appels sur la fenêtre de 12 h.
    for _ in range(10):
        telecharger_reservations_wubook(maintenant=t0)
    t1 = t0 + timedelta(hours=1)
    for _ in range(18):
        telecharger_reservations_wubook(maintenant=t1)
    assert appels == 196

    # À t0 + 2 h, un téléchargement auto (7 tranches -> 203 > 200) est refusé sans aucun appel réseau.
    t2 = t0 + timedelta(hours=2)
    with pytest.raises(QuotaWubookAtteint) as exc_auto:
        telecharger_reservations_wubook(plafond_appels=PLAFOND_APPELS_AUTO, maintenant=t2)
    assert appels == 196
    assert exc_auto.value.reprise_le == t0 + timedelta(hours=12)

    # Le téléchargement manuel dispose encore de sa réserve jusqu'à 270 appels.
    assert telecharger_reservations_wubook(plafond_appels=PLAFOND_APPELS_MANUEL, maintenant=t2) == 0
    assert appels == 203

    # On atteint 266 appels ; un nouvel essai manuel (266 + 7 > 270) est refusé sans appel.
    for _ in range(9):
        telecharger_reservations_wubook(plafond_appels=PLAFOND_APPELS_MANUEL, maintenant=t2)
    assert appels == 266
    with pytest.raises(QuotaWubookAtteint) as exc_manuel:
        telecharger_reservations_wubook(plafond_appels=PLAFOND_APPELS_MANUEL, maintenant=t2 + timedelta(minutes=10))
    assert appels == 266
    assert exc_manuel.value.reprise_le == t0 + timedelta(hours=12)

    # 12 h après t0, les 70 appels de t0 sortent de la fenêtre : le manuel repart.
    assert (
        telecharger_reservations_wubook(plafond_appels=PLAFOND_APPELS_MANUEL, maintenant=t0 + timedelta(hours=12)) == 0
    )
    assert appels == 273

    # 12 h après t1, les 126 appels de t1 sortent aussi : l'automatique repart.
    assert telecharger_reservations_wubook(plafond_appels=PLAFOND_APPELS_AUTO, maintenant=t1 + timedelta(hours=12)) == 0
    assert appels == 280
