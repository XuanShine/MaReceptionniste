import asyncio
from contextvars import Context
from datetime import date, timedelta

import pytest
from fetching_reservations import DatedBatch, FetchingReservations, _reservation
from handling_rooms import HandlingRooms, Room
from nicegui import ui
from nicegui.testing import User
from sqlmodel import Session, select, update

from ma_receptionniste.auth import register_user
from ma_receptionniste.cache_redis import publier_reservations_internet
from ma_receptionniste.consultations import fiche_sejour
from ma_receptionniste.facturation import format_euros
from ma_receptionniste.models import (
    Chambre,
    Client,
    Consommation,
    ModePaiement,
    Produit,
    Reglement,
    Reservation,
    ReservationInternetIgnoree,
    Sejour,
    StatutReservation,
    TypeChambre,
)
from ma_receptionniste.reservations_internet import (
    StatutReservationInternet,
    _assainir_payload_wubook,
    definir_reservation_internet_ignoree,
    ecrire_cache_reservations_internet,
    traiter_annulation_internet,
    vider_cache_reservations_internet,
)
from ma_receptionniste.wubook import enregistrer_config_wubook_hotel


@pytest.fixture(autouse=True)
def nettoyer_cache():
    vider_cache_reservations_internet()
    yield
    vider_cache_reservations_internet()


@pytest.fixture
def base_import(base):
    return base


def _payload(
    *,
    code: int,
    status: int,
    arrival: date,
    customer_name: str,
    customer_surname: str,
    was_modified: int = 0,
    modified_reservations: list[int] | None = None,
    id_channel: int = 2,
    amount: float = 100.0,
) -> dict:
    departure = arrival + timedelta(days=2)
    payload: dict = {
        "reservation_code": code,
        "status": status,
        "was_modified": was_modified,
        "modified_reservations": modified_reservations or [],
        "amount": amount,
        "date_received_time": "28/10/2026 11:01:37",
        "date_arrival": arrival.strftime("%d/%m/%Y"),
        "date_departure": departure.strftime("%d/%m/%Y"),
        "id_channel": id_channel,
        "customer_name": customer_name,
        "customer_surname": customer_surname,
        "booked_rooms": [
            {
                "room_id": 329039,
                "roomdays": [
                    {"day": arrival.strftime("%d/%m/%Y"), "price": amount / 2, "rate_id": 0},
                    {"day": (arrival + timedelta(days=1)).strftime("%d/%m/%Y"), "price": amount / 2, "rate_id": 0},
                ],
            }
        ],
    }
    if status in (5, 6):
        payload["deleted_at_time"] = "29/10/2026 09:00:00"
        payload["deleted_advance"] = 2
        payload["deleted_from"] = 8 if was_modified else 3
    return payload


async def test_page_reservations_internet_telecharge_filtre_et_persiste_en_cache(
    user: User, base, monkeypatch
) -> None:
    aujourd_hui = date.today()
    veille = aujourd_hui - timedelta(days=1)
    avant_veille = aujourd_hui - timedelta(days=2)

    with Session(base) as session:
        register_user(session, "internet@hotel-panorama.fr", "Réception", "panorama-internet")
        client = Client(nom="Déjà importé")
        session.add(client)
        session.add(TypeChambre(libelle="Double", wubook_id=329039))
        session.flush()
        session.add(Reservation(client_id=client.id, rcode=9006, statut=StatutReservation.confirmee))
        session.commit()

    reservations_wubook = (
        _reservation(
            "fetch_bookings",
            _payload(code=9001, status=1, arrival=veille, customer_name="Alice", customer_surname="Nouvelle"),
        ),
        _reservation(
            "fetch_bookings",
            _assainir_payload_wubook(
                {
                    **_payload(
                        code=9002,
                        status=4,
                        arrival=aujourd_hui,
                        customer_name="Bob",
                        customer_surname="Accepte",
                        id_channel=0,
                    ),
                    "fount": "wowowowowowwowowowowowowwowowowo",
                }
            ),
        ),
        _reservation(
            "fetch_bookings",
            _payload(
                code=9003,
                status=1,
                arrival=aujourd_hui + timedelta(days=2),
                customer_name="Claire",
                customer_surname="Modifiee",
                modified_reservations=[9000],
                id_channel=1,
            ),
        ),
        _reservation(
            "fetch_bookings",
            _payload(
                code=9000,
                status=5,
                arrival=aujourd_hui + timedelta(days=2),
                customer_name="Claire",
                customer_surname="Ancienne",
                was_modified=1,
                modified_reservations=[9000],
            ),
        ),
        _reservation(
            "fetch_bookings",
            _payload(
                code=9004,
                status=5,
                arrival=aujourd_hui + timedelta(days=1),
                customer_name="David",
                customer_surname="Annule",
                was_modified=0,
            ),
        ),
        _reservation(
            "fetch_bookings",
            _payload(
                code=9005,
                status=1,
                arrival=avant_veille,
                customer_name="Ancien",
                customer_surname="TropTot",
            ),
        ),
        _reservation(
            "fetch_bookings",
            _payload(
                code=9006,
                status=1,
                arrival=aujourd_hui + timedelta(days=3),
                customer_name="Deja",
                customer_surname="Planning",
            ),
        ),
    )

    enregistrer_config_wubook_hotel(lcode="123456", token="token-test")
    monkeypatch.setattr(
        FetchingReservations,
        "fetch_bookings",
        lambda self, dfrom, dto, axis="created": DatedBatch(
            reservations=tuple(r for r in reservations_wubook if dfrom <= r.arrival <= dto)
        ),
    )

    await user.open("/login")
    user.find("Email").type("internet@hotel-panorama.fr")
    user.find("Mot de passe").type("panorama-internet")
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)

    await user.should_see("Réservations Internet")
    assert any(lien.props.get("href") == "/reservations-internet" for lien in user.find(ui.link).elements)
    await user.open("/reservations-internet")
    await user.should_see("Télécharger les réservations", retries=20)
    await user.should_see("Aucun téléchargement effectué")

    user.find(marker="telecharger-reservations").click()
    await user.should_see("4 réservations en attente", retries=20)
    await user.should_see("Dernier téléchargement :", retries=20)

    tableau = next(iter(user.find(ui.table).elements))
    assert tableau.props.get("wrap-cells") is True
    assert "max-w-full" in tableau._classes
    assert "tableau-reservations-internet" in tableau._classes
    assert [col["name"] for col in tableau.columns] == [
        "statut",
        "rcode",
        "client",
        "canal",
        "chambres",
        "sejour",
        "total",
        "action",
    ]
    from ma_receptionniste.pages.theme import CSS

    assert {"header", "body"}.issubset(tableau.slots)
    assert "@media (max-width: 1080px)" in CSS
    assert CSS.index("@media (max-width: 1080px)") < CSS.index(
        ".tableau-reservations-internet .res-internet-mobile { display: table-row; }"
    )
    entete = tableau.slots["header"].template or ""
    for extrait in (
        "res-internet-desktop",
        "res-internet-mobile",
        'rowspan="3"',
        "Statut",
        "Rcode",
        "Client",
        "Canal",
        "Chambres",
        "Séjour",
        "Montant TTC",
        "Action",
        "props.sort('statut')",
        "props.sort('rcode')",
        "props.sort('client')",
        "props.sort('canal')",
    ):
        assert extrait in entete
    corps = tableau.slots["body"].template or ""
    for extrait in (
        "res-internet-desktop",
        "res-internet-mobile",
        "res-internet-td-infos",
        "res-internet-td-action",
        "flex-col",
        "action-reservation",
        "changer-ignoree",
    ):
        assert extrait in corps
    par_rcode = {ligne["rcode"]: ligne for ligne in tableau.rows}
    assert set(par_rcode) == {9001, 9002, 9003, 9004}
    assert par_rcode[9001]["client"] == "Alice Nouvelle"
    assert par_rcode[9001]["arrivee"] in par_rcode[9001]["sejour"]
    assert par_rcode[9001]["depart"] in par_rcode[9001]["sejour"]
    assert par_rcode[9002]["client"] == "Bob Accepte"
    assert par_rcode[9002]["canal"] == "WooDoo Online Reception"
    assert par_rcode[9003]["client"] == "Claire Modifiee"
    assert par_rcode[9004]["client"] == "David Annule"
    assert (par_rcode[9001]["statut"], par_rcode[9001]["couleur"]) == ("Nouvelle réservation", "ardoise")
    assert (par_rcode[9001]["action_label"], par_rcode[9001]["action_couleur"]) == ("Ajouter", "positive")
    assert (par_rcode[9002]["statut"], par_rcode[9002]["couleur"]) == ("Nouvelle réservation", "ardoise")
    assert (par_rcode[9002]["action_label"], par_rcode[9002]["action_couleur"]) == ("Ajouter", "positive")
    assert (par_rcode[9003]["statut"], par_rcode[9003]["couleur"]) == ("Modification", "warning")
    assert (par_rcode[9003]["action_label"], par_rcode[9003]["action_couleur"]) == ("Modifier", "warning")
    assert par_rcode[9003]["remplace_rcode"] == 9000
    assert par_rcode[9003]["rcode_affiche"] == "9003 (remplace 9000)"
    assert (par_rcode[9004]["statut"], par_rcode[9004]["couleur"]) == ("Annulation", "negative")
    assert (par_rcode[9004]["action_label"], par_rcode[9004]["action_couleur"]) == ("Annuler", "negative")

    await user.open("/")
    await user.should_see("Aujourd'hui", retries=20)
    await user.open("/reservations-internet")
    await user.should_see("4 réservations en attente", retries=20)
    tableau_recharge = next(iter(user.find(ui.table).elements))
    assert {ligne["rcode"] for ligne in tableau_recharge.rows} == {9001, 9002, 9003, 9004}


async def test_traiter_une_annulation_internet_avec_ou_sans_fiche(
    user: User, base_import, hotel_defaut_id: int, monkeypatch
) -> None:
    debut = date.today()
    rcode_fiche, rcode_sans_fiche = 9410, 9411
    with Session(base_import) as session:
        register_user(session, "annulation@hotel-panorama.fr", "Réception", "panorama-annulation")
        reservation = Reservation(
            rcode=rcode_fiche, nom_occupant="Alice Martin", notes_informatiques="Note WuBook existante"
        )
        session.add(reservation)
        session.commit()
        reservation_id = reservation.id

    annulations = tuple(
        _reservation(
            "fetch_bookings",
            _payload(code=rcode, status=statut, arrival=debut, customer_name="Alice", customer_surname="Martin"),
        )
        for rcode, statut in [(rcode_fiche, 6), (rcode_sans_fiche, 5)]
    )
    enregistrer_config_wubook_hotel(lcode="123456", token="token-test")
    monkeypatch.setattr(
        FetchingReservations, "fetch_bookings", lambda *args, **kwargs: DatedBatch(reservations=annulations)
    )

    await user.open("/login")
    user.find("Email").type("annulation@hotel-panorama.fr")
    user.find("Mot de passe").type("panorama-annulation")
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)
    await user.open("/reservations-internet")
    user.find(marker="telecharger-reservations").click()
    await user.should_see("2 réservations en attente", retries=20)

    tableau = user.find(ui.table)
    ligne = next(ligne for ligne in next(iter(tableau.elements)).rows if ligne["rcode"] == rcode_fiche)
    tableau.trigger("actionReservation", args=ligne)
    await user.should_see("Fiche séjour", retries=20)
    user.find(marker="onglet-info").click()
    await user.should_see("Notes informatiques")
    await user.should_see(marker="notes-informatiques")
    notes = "Note WuBook existante\n\n29/10/2026 09:00: annulé"
    champ_notes_info = next(iter(user.find(marker="notes-informatiques").elements))
    assert champ_notes_info.value == notes
    assert champ_notes_info._props.get("readonly") is True
    assert traiter_annulation_internet(rcode_fiche) == reservation_id

    vider_cache_reservations_internet()
    await user.open("/reservations-internet")
    user.find(marker="telecharger-reservations").click()
    await user.should_see("1 réservation en attente", retries=20)
    tableau = user.find(ui.table)
    ligne, = next(iter(tableau.elements)).rows
    assert ligne["rcode"] == rcode_sans_fiche
    tableau.trigger("actionReservation", args=ligne)
    await user.should_see(f"Aucune réservation ne correspond au Rcode {rcode_sans_fiche}.")
    await user.should_see("1 réservation en attente")
    user.find(kind=ui.button, content="Retour").click()
    await user.should_not_see("Réservation introuvable")
    await user.should_see("1 réservation en attente")
    with Session(base_import) as session:
        assert session.get(ReservationInternetIgnoree, (hotel_defaut_id, rcode_sans_fiche, "annulation")) is None

    tableau.trigger("actionReservation", args=ligne)
    await user.should_see("Réservation introuvable")
    user.find(kind=ui.button, content="Ignorer").click()
    await user.should_see("0 réservation en attente", retries=20)

    user.find("Afficher les réservations ignorées").click()
    await user.should_see(ui.table)
    tableau = user.find(ui.table)
    ligne, = next(iter(tableau.elements)).rows
    assert (ligne["rcode"], ligne["ignoree"]) == (rcode_sans_fiche, True)
    tableau.trigger("changerIgnoree", args=ligne)
    await user.should_see("1 réservation en attente", retries=20)

    with Session(base_import) as session:
        reservation, = session.exec(select(Reservation)).all()
        assert reservation.id == reservation_id
        assert reservation.statut == StatutReservation.confirmee
        assert reservation.notes_informatiques == notes
        assert not reservation.historiques


async def test_ignorer_afficher_et_reactiver_une_reservation_internet(user: User, base, monkeypatch) -> None:
    with Session(base) as session:
        register_user(session, "internet@hotel-panorama.fr", "Réception", "panorama-internet")

    reservation = _reservation(
        "fetch_bookings",
        _payload(code=9401, status=1, arrival=date.today(), customer_name="Alice", customer_surname="Martin"),
    )
    enregistrer_config_wubook_hotel(lcode="123456", token="token-test")
    monkeypatch.setattr(
        FetchingReservations,
        "fetch_bookings",
        lambda self, dfrom, dto, axis="created": DatedBatch(reservations=(reservation,)),
    )

    await user.open("/login")
    user.find("Email").type("internet@hotel-panorama.fr")
    user.find("Mot de passe").type("panorama-internet")
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)

    await user.open("/reservations-internet")
    user.find(marker="telecharger-reservations").click()
    await user.should_see("1 réservation en attente", retries=20)
    interrupteur = user.find(kind=ui.switch, content="Afficher les réservations ignorées")
    assert not next(iter(interrupteur.elements)).value
    user.find(ui.input).type("Alice")

    tableau = user.find(ui.table)
    ligne = next(iter(tableau.elements)).rows[0]
    tableau.trigger("changerIgnoree", args=ligne)
    await user.should_see("Aucune réservation Internet en attente.", retries=20)
    await user.should_see("0 réservation en attente")

    interrupteur.click()
    await user.should_see(ui.table)
    tableau = user.find(ui.table)
    affiche = next(iter(tableau.elements))
    assert affiche.filter == "Alice"
    assert [(ligne["rcode"], ligne["ignoree"]) for ligne in affiche.rows] == [(9401, True)]
    interrupteur.click()
    await user.should_see("Aucune réservation Internet en attente.")
    interrupteur.click()
    await user.should_see(ui.table)
    tableau = user.find(ui.table)
    tableau.trigger("changerIgnoree", args=next(iter(tableau.elements)).rows[0])
    await user.should_see("1 réservation en attente", retries=20)
    ligne_reactivee = next(iter(user.find(ui.table).elements)).rows[0]
    assert (ligne_reactivee["rcode"], ligne_reactivee["ignoree"], ligne_reactivee["action_label"]) == (
        9401, False, "Ajouter"
    )


@pytest.mark.parametrize("dossier_existant", [True, False])
async def test_modifier_depuis_la_liste_wubook(user: User, base_import, monkeypatch, dossier_existant: bool) -> None:
    debut = date.today()
    with Session(base_import) as session:
        register_user(session, "modification@hotel-panorama.fr", "Réception", "panorama-modification")
        client = Client(nom="Client entreprise")
        double = TypeChambre(libelle="Double", wubook_id=329039)
        session.add_all([client, double])
        session.flush()
        chambre_101 = Chambre(nom="101", position=1, type_chambre_id=double.id)
        chambre_102 = Chambre(nom="102", position=2, type_chambre_id=double.id)
        session.add_all([chambre_101, chambre_102])
        session.flush()
        client_id, chambre_102_id = client.id, chambre_102.id
        if dossier_existant:
            ancienne = Reservation(
                client_id=client_id,
                rcode=9501,
                nom_occupant="Ancien occupant",
                heure_check_in="14:00",
                heure_check_out="11:00",
                notes="Demande réception",
                notes_informatiques="Note existante",
            )
            session.add(ancienne)
            session.flush()
            ancienne_id = ancienne.id
            extra_historique = Consommation(
                reservation_id=ancienne_id, libelle="Ancien extra", prix_unitaire_centimes=1500
            )
            session.add_all([
                Sejour(
                    reservation_id=ancienne_id, chambre_id=chambre_102_id, type_chambre_id=double.id,
                    date_debut=debut, date_fin=debut + timedelta(days=2), prix_nuit_centimes=5000,
                ),
                Consommation(reservation_id=ancienne_id, libelle="Boisson", prix_unitaire_centimes=400),
                Consommation(reservation_id=ancienne_id, libelle="Ancien supplément", importee_wubook=True,
                             prix_unitaire_centimes=1000),
                extra_historique,
                Reglement(reservation_id=ancienne_id, mode="carte", montant_centimes=2000),
            ])
            session.flush()
            extra_id = extra_historique.id
            session.exec(update(Consommation).where(Consommation.id == extra_id).values(importee_wubook=None))
        session.commit()

    version_originale = _payload(
        code=9501, status=5, arrival=debut, customer_name="Ancien", customer_surname="Occupant",
        was_modified=1, modified_reservations=[9501],
    )
    version_modifiee = _payload(
        code=9502, status=1, arrival=debut + timedelta(days=1), customer_name="Nouvel",
        customer_surname="Occupant", modified_reservations=[9501], amount=140.0,
    )
    for jour in version_modifiee["booked_rooms"][0]["roomdays"]:
        jour["price"] = 75
    version_modifiee["customer_phone"] = "0123456789"
    version_modifiee["arrival_hour"] = "--"
    lot = DatedBatch(
        reservations=tuple(_reservation("fetch_bookings", r) for r in (version_originale, version_modifiee))
    )
    enregistrer_config_wubook_hotel(lcode="123456", token="token-test")
    monkeypatch.setattr(FetchingReservations, "fetch_bookings", lambda *args, **kwargs: lot)

    await user.open("/login")
    user.find("Email").type("modification@hotel-panorama.fr")
    user.find("Mot de passe").type("panorama-modification")
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)
    await user.open("/reservations-internet")
    user.find(marker="telecharger-reservations").click()
    await user.should_see("1 réservation en attente", retries=20)
    tableau = user.find(ui.table)
    ligne = next(iter(tableau.elements)).rows[0]
    assert ligne["action_label"] == "Modifier"
    tableau.trigger("actionReservation", args=ligne)

    if dossier_existant:
        await user.should_see("Modification Channel Manager · 9501 → 9502", retries=20)
        await user.should_see("Client entreprise")
        assert not next(iter(user.find(marker="loupe-occupant").elements)).enabled
        user.find("Règlements (1)").click()
        await user.should_see("20,00")
        await user.should_not_see(marker="supprimer-reglement-1")
        user.find("Consommations (3)").click()
        user.find(marker=f"reprendre-consommation-{extra_id}").click()
        await user.should_see("Consommations (2)")
    else:
        await user.should_see("Nouvelle réservation Channel Manager", retries=20)
    with Session(base_import) as session:
        assert session.exec(select(Reservation).where(Reservation.rcode == 9502)).first() is None

    user.find("Confirmer").click()
    await user.should_see("Réservation modifiée" if dossier_existant else "Réservation enregistrée", retries=20)
    with Session(base_import) as session:
        dossier = session.exec(select(Reservation)).one()
        assert dossier.rcode == 9502
        assert dossier.nom_occupant == "Nouvel Occupant"
        assert dossier.telephone_occupant == "0123456789"
        assert dossier.sejours[0].date_debut == debut + timedelta(days=1)
        assert dossier.sejours[0].prix_nuit_centimes == 7500
        if dossier_existant:
            assert dossier.id == ancienne_id
            assert dossier.client_id == client_id
            assert dossier.client.nom == "Client entreprise"
            assert dossier.sejours[0].chambre_id == chambre_102_id
            assert dossier.heure_check_in == "14:00"
            assert dossier.heure_check_out == "11:00"
            assert dossier.notes.startswith("Demande réception")
            assert dossier.notes_informatiques.startswith("Note existante\n\n")
            notes = dossier.notes_informatiques.splitlines()
            arrivee = debut + timedelta(days=1)
            ancien_depart = debut + timedelta(days=2)
            nouveau_depart = debut + timedelta(days=3)
            assert any("9501 → 9502" in ligne for ligne in notes)
            assert "Nom du client Channel Manager (occupant) : Ancien occupant → Nouvel Occupant" in notes
            assert "Téléphone de l’occupant : — → 0123456789" in notes
            assert f"Date d’arrivée : {debut:%d/%m/%Y} → {arrivee:%d/%m/%Y}" in notes
            assert f"Date de départ : {ancien_depart:%d/%m/%Y} → {nouveau_depart:%d/%m/%Y}" in notes
            assert f"Tarif par nuit : {format_euros(5000)} → {format_euros(7500)}" in notes
            assert f"Supplément Ancien supplément : quantité 1, total {format_euros(1000)} → —" in notes
            assert not any(ligne.startswith("Chambre :") for ligne in notes)
            assert [r.montant_centimes for r in dossier.reglements] == [2000]
            assert {c.libelle for c in dossier.consommations} == {"Boisson", "Discount"}
        else:
            assert dossier.client_id is None
        assert next(c for c in dossier.consommations if c.libelle == "Discount").importee_wubook
    await user.open("/reservations-internet")
    await user.should_see("Aucune réservation Internet en attente.", retries=20)


@pytest.mark.parametrize("supprimer_discount", [False, True])
async def test_ajouter_ouvre_brouillon_et_enregistre_sur_confirmer(
    user: User, base_import, monkeypatch, supprimer_discount: bool
) -> None:
    aujourd_hui = date.today()
    with Session(base_import) as session:
        register_user(session, "ajout@hotel-panorama.fr", "Réception", "panorama-ajout")
        double = TypeChambre(libelle="Double", wubook_id=329039)
        session.add(double)
        session.flush()
        autre_chambre = Chambre(nom="102", position=2, type_chambre_id=double.id)
        session.add_all([Chambre(nom="101", position=1, type_chambre_id=double.id), autre_chambre])
        produit = Produit(nom="Jus de pomme", prix_unitaire_centimes=350, recurrent=supprimer_discount)
        session.add(produit)
        session.flush()
        autre_chambre_id = autre_chambre.id
        produit_id = produit.id
        session.commit()

    payload_9101 = _payload(
        code=9101,
        status=1,
        arrival=aujourd_hui,
        customer_name="Léa",
        customer_surname="Martin",
        id_channel=0,
        amount=85.0,  # 2 × 50 = 100 -> Discount -15.00
    )
    payload_9101.update(
        arrival_hour="16:45",
        customer_phone="0600000001",
        customer_mail="lea@example.com",
        customer_notes="Chambre calme svp",
        fount="1946abbfb5d94fb6961da5eb657408e3",
    )
    for jour_item in payload_9101["booked_rooms"][0]["roomdays"]:
        jour_item["price"] = 50.0
    resa = _reservation("fetch_bookings", _assainir_payload_wubook(payload_9101))
    enregistrer_config_wubook_hotel(lcode="123456", token="token-test")
    monkeypatch.setattr(
        FetchingReservations,
        "fetch_bookings",
        lambda self, dfrom, dto, axis="created": DatedBatch(reservations=(resa,)),
    )

    await user.open("/login")
    user.find("Email").type("ajout@hotel-panorama.fr")
    user.find("Mot de passe").type("panorama-ajout")
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)

    await user.open("/reservations-internet")
    user.find(marker="telecharger-reservations").click()
    await user.should_see("1 réservation en attente", retries=20)

    await user.open("/reservations-internet/ajouter/9101")
    await user.should_see("Nouvelle réservation Channel Manager", retries=20)
    await user.should_see("Aucun client")
    await user.should_see("9101")
    await user.should_see("YouBook")
    await user.should_see("Discount")
    assert next(iter(user.find(marker="heure-check-in").elements)).value == "16:45"
    assert next(iter(user.find(marker="heure-check-out").elements)).value == ""
    await user.should_see(kind=ui.button, content="Confirmer")
    await user.should_not_see(kind=ui.button, content="Ok")
    assert next(iter(user.find(marker="bouton-dupliquer").elements)).enabled is False

    # Abandonner ne crée rien en base
    user.find("Abandon").click()
    await user.should_see("Abandonner l'import ?", retries=10)
    user.find(kind=ui.button, content="Abandonner").click()
    await user.should_see("1 réservation en attente", retries=20)
    with Session(base_import) as session:
        assert session.exec(select(Reservation).where(Reservation.rcode == 9101)).first() is None

    # Revenir et Confirmer -> enregistre en base et ouvre la fiche créée
    await user.open("/reservations-internet/ajouter/9101")
    await user.should_see("Nouvelle réservation Channel Manager", retries=20)
    user.find("Ajouter une nouvelle ligne").click()
    await user.should_see(marker="chambre-ajout")
    next(iter(user.find(marker="chambre-ajout").elements)).set_value(autre_chambre_id)
    if supprimer_discount:
        user.find("Consommations (1)").click()
        user.find(marker="supprimer-consommation--1").click()
        with user.scope(kind=ui.dialog, marker="confirmation-suppression-consommation") as dialogue:
            assert dialogue.value
            user.find(kind=ui.button, content="Supprimer").click()
        await user.should_see("Consommations (0)")
    else:
        user.find("Consommations (1)").click()
    next(iter(user.find(marker="produit-consommation").elements)).set_value(produit_id)
    user.find(marker="ajouter-consommation").click()
    await user.should_see("Consommation ajoutée")
    if supprimer_discount:
        quotidienne = next(iter(user.find(marker="quantite-par-jour-ligne--1").elements))
        quotidienne.set_value(2)
        await user.should_see("14,00")
        user.find(marker="ouvrir-suivi--1").click()
        marque = f"case-suivi--1|101|{aujourd_hui.isoformat()}"
        await user.should_see(marker=marque)
        user.find(marker=marque).click()
        await user.should_see("7,00")
    user.find("Confirmer").click()
    await user.should_see("Réservation enregistrée", retries=20)
    await user.should_see("Réservation n° 1", retries=20)

    with Session(base_import) as session:
        creee = session.exec(select(Reservation).where(Reservation.rcode == 9101)).one()
        assert creee.partenaire == "YouBook"
        assert creee.telephone_occupant == "0600000001"
        assert creee.email_occupant == "lea@example.com"
        assert creee.heure_check_in == "16:45"
        assert creee.heure_check_out is None
        assert "Chambre calme svp" in creee.notes
        assert "Arrivée prévue" not in creee.notes
        assert "0600000001" not in creee.notes
        assert "lea@example.com" not in creee.notes
        fiche = fiche_sejour(creee.id)
    assert fiche["client"]["id"] is None
    assert fiche["client"]["nom"] == ""
    assert fiche["reservation"]["partenaire"] == "YouBook"
    assert fiche["reservation"]["nom_occupant"] == "Léa Martin"
    assert fiche["reservation"]["heure_check_in"] == "16:45"
    assert fiche["reservation"]["heure_check_out"] is None
    assert {ligne["chambre_nom"] for ligne in fiche["lignes"]} == {"101", "102"}
    attendu = {"Jus de pomme": (2, 700) if supprimer_discount else (1, 350)}
    if not supprimer_discount:
        attendu["Discount"] = (1, -1500)
    assert {c["libelle"]: (c["quantite"], c["montant"]) for c in fiche["consommations"]} == attendu
    assert {c["chambre_id"] for c in fiche["consommations"]} == {fiche["lignes"][0]["chambre_id"]}

    await user.open("/reservations-internet")
    await user.should_see("Aucune réservation Internet en attente.", retries=20)


@pytest.mark.parametrize("numero", ["101", "301"])
async def test_ajouter_ouvre_selecteur_manuel_si_aucune_chambre_libre_du_meme_type(
    user: User, base_import, monkeypatch, numero: str
) -> None:
    aujourd_hui = date.today()
    with Session(base_import) as session:
        register_user(session, "manuel@hotel-panorama.fr", "Réception", "panorama-manuel")
        double = TypeChambre(libelle="Double", wubook_id=329039)
        suite = TypeChambre(libelle="Suite", wubook_id=469743)
        session.add_all([double, suite])
        session.flush()
        chambre_double = Chambre(nom="101", position=1, type_chambre_id=double.id)
        chambre_suite = Chambre(nom="301", position=2, type_chambre_id=suite.id)
        occupant = Client(nom="Déjà là")
        session.add_all([chambre_double, chambre_suite, occupant])
        session.flush()
        resa_existante = Reservation(client_id=occupant.id, statut=StatutReservation.confirmee)
        session.add(resa_existante)
        session.flush()
        session.add(
            Sejour(
                reservation_id=resa_existante.id,
                chambre_id=chambre_double.id,
                date_debut=aujourd_hui,
                date_fin=aujourd_hui + timedelta(days=2),
            )
        )
        session.commit()
        chambre_id = chambre_double.id if numero == "101" else chambre_suite.id

    payload = _payload(
        code=9201, status=1, arrival=aujourd_hui, customer_name="Paul", customer_surname="Surclasse", amount=100.01
    )
    chambre_wubook = payload["booked_rooms"][0]
    chambre_wubook["ancillary"] = {"guests_adults": 1, "guests_children": 1}
    chambre_wubook["roomdays"][0]["board_code"] = "nb"
    chambre_wubook["roomdays"][0]["price"] = 50
    chambre_wubook["roomdays"][1]["board_code"] = "bb"
    chambre_wubook["roomdays"][1]["price"] = 50.01
    enregistrer_config_wubook_hotel(lcode="123456", token="token-test")
    monkeypatch.setattr(
        FetchingReservations,
        "_call",
        lambda self, method, args: [payload],
    )

    await user.open("/login")
    user.find("Email").type("manuel@hotel-panorama.fr")
    user.find("Mot de passe").type("panorama-manuel")
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)

    await user.open("/reservations-internet")
    user.find(marker="telecharger-reservations").click()
    await user.should_see("1 réservation en attente", retries=20)

    await user.open("/reservations-internet/ajouter/9201")
    await user.should_see("Ligne de séjour · chambre à choisir", retries=30)
    await user.should_see("Aucune chambre libre du même type")

    prix_total = next(iter(user.find(marker="prix-total-ligne").elements))
    user.find(marker="prix-total-ligne").trigger("blur")
    assert prix_total.value == 100.01
    chambre_select = next(iter(user.find(marker="chambre-dialogue-ligne").elements))
    chambre_select.set_value(chambre_id)
    next(iter(user.find(kind=ui.number, content="Adultes").elements)).set_value(2)
    user.find(marker="enregistrer-ligne").click()
    await user.should_see("Ligne modifiée", retries=20)

    user.find("Consommations (1)").click()
    with user.scope(marker="petit-dejeuner-inclus"):
        await user.should_see("Petit-Déjeuner (inclus)")
        await user.should_see(numero)
        assert [label.text for label in user.find(ui.label).elements].count("3") == 2

    user.find("Confirmer").click()
    await user.should_see("Réservation enregistrée", retries=20)
    await user.should_see("Réservation n° 2", retries=20)

    with Session(base_import) as session:
        creee = session.exec(select(Reservation).where(Reservation.rcode == 9201)).one()
        fiche = fiche_sejour(creee.id)
    [ligne] = fiche["lignes"]
    assert ligne["chambre_id"] == chambre_id
    assert ligne["chambre_nom"] == numero
    assert ligne["type_chambre"] == "Double"
    assert ligne["montant"] == 10001
    [petit_dejeuner] = fiche["consommations"]
    assert petit_dejeuner["chambre_id"] == chambre_id
    assert petit_dejeuner["quantite"] == petit_dejeuner["quantite_par_jour"] == 3
    assert petit_dejeuner["dates"] == [aujourd_hui + timedelta(days=1)]
    assert petit_dejeuner["prix_unitaire_centimes"] == 0

    user.find(marker=f"ligne-sejour-{ligne['id']}").click()
    await user.should_see(f"Ligne de séjour · chambre {numero}", retries=20)
    prix_total = next(iter(user.find(marker="prix-total-ligne").elements))
    assert prix_total.value == 100.01
    dialogue = next(parent for parent in prix_total.ancestors() if isinstance(parent, ui.dialog))
    assert dialogue.value
    prix_total.set_value(99.99)
    user.find(marker="prix-total-ligne").trigger("blur")
    user.find(marker="enregistrer-ligne").click()
    async with asyncio.timeout(3):
        while dialogue.value:
            await asyncio.sleep(0.02)
    assert fiche_sejour(fiche["id"])["totaux"].hebergement == 9999


async def test_import_booking_choisit_le_premier_mode_ota_actif_et_avertit(
    user: User, base_import, monkeypatch
) -> None:
    aujourd_hui = date.today()
    with Session(base_import) as session:
        register_user(session, "ota@hotel-panorama.fr", "Réception", "panorama-ota")
        double = TypeChambre(libelle="Double", wubook_id=329039)
        session.add(double)
        session.flush()
        session.add(Chambre(nom="101", position=1, type_chambre_id=double.id))
        session.add_all(
            [
                ModePaiement(code="z", libelle="ZZ OTA", cle_libelle="zz ota", ota=True),
                ModePaiement(code="a", libelle="AA Booking", cle_libelle="aa booking", ota=True),
                ModePaiement(code="0", libelle="00 Inactif", cle_libelle="00 inactif", ota=True, actif=False),
            ]
        )
        session.commit()

    payload = _payload(code=9202, status=1, arrival=aujourd_hui, customer_name="Paul", customer_surname="Test")
    payload["channel_reservation_code"] = "5123456789"
    payload["channel_data"] = {
        "pay_model": "merchant",
        "total_amount_to_collect_at_property": {"value": "40", "decimals": 1, "currency": "EUR"},
    }
    payload["ancillary"] = {"Payment": {"Amount": "96.25 EUR"}}
    enregistrer_config_wubook_hotel(lcode="123456", token="token-test")
    monkeypatch.setattr(FetchingReservations, "_call", lambda self, method, args: [payload])
    await user.open("/login")
    user.find("Email").type("ota@hotel-panorama.fr")
    user.find("Mot de passe").type("panorama-ota")
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)
    await user.open("/reservations-internet")
    user.find(marker="telecharger-reservations").click()
    await user.should_see("1 réservation en attente", retries=20)
    await user.open("/reservations-internet/ajouter/9202")
    await user.should_see("Nouvelle réservation Channel Manager")
    user.find("Confirmer").click()
    avertissement = "Plusieurs modes de paiement sont cochés OTA. Le règlement a été enregistré avec « AA Booking »."
    await user.should_see("Réservation n° 1", retries=20)
    await user.should_see(avertissement)

    fiche = fiche_sejour(1)
    [reglement] = fiche["reglements"]
    assert (reglement["mode"], reglement["montant_centimes"]) == ("a", 9625)
    notes = fiche["reservation"]["notes_informatiques"]
    assert "Dates Channel Manager" in notes
    assert f"Payé à Booking.com : {format_euros(9625)}" in notes
    assert f"À encaisser sur place : {format_euros(400)}" in notes

    user.notify.messages.clear()
    await user.open("/reservations-internet/ajouter/9202")
    await user.should_see("Réservation n° 1", retries=20)
    await user.should_not_see(avertissement)
    assert len(fiche_sejour(1)["reglements"]) == 1


async def test_modifier_wubook_avec_heure_check_in_met_a_jour_sur_la_fiche(
    user: User, base_import, monkeypatch
) -> None:
    debut = date.today()
    with Session(base_import) as session:
        register_user(session, "modif-heure@hotel-panorama.fr", "Réception", "panorama-modif-heure")
        double = TypeChambre(libelle="Double", wubook_id=329039)
        session.add(double)
        session.flush()
        chambre = Chambre(nom="101", position=1, type_chambre_id=double.id)
        session.add(chambre)
        session.flush()
        ancienne = Reservation(
            rcode=9601,
            nom_occupant="Jean Dupont",
            heure_check_in="14:00",
            heure_check_out="11:00",
        )
        session.add(ancienne)
        session.flush()
        ancienne_id = ancienne.id
        session.add(
            Sejour(
                reservation_id=ancienne_id,
                chambre_id=chambre.id,
                type_chambre_id=double.id,
                date_debut=debut,
                date_fin=debut + timedelta(days=2),
                prix_nuit_centimes=5000,
            )
        )
        session.commit()

    originale = _payload(
        code=9601, status=5, arrival=debut, customer_name="Jean", customer_surname="Dupont",
        was_modified=1, modified_reservations=[9601],
    )
    modifiee = _payload(
        code=9602, status=1, arrival=debut, customer_name="Jean", customer_surname="Dupont",
        modified_reservations=[9601],
    )
    modifiee["arrival_hour"] = "18:30"
    lot = DatedBatch(reservations=tuple(_reservation("fetch_bookings", r) for r in (originale, modifiee)))
    enregistrer_config_wubook_hotel(lcode="123456", token="token-test")
    monkeypatch.setattr(FetchingReservations, "fetch_bookings", lambda *args, **kwargs: lot)

    await user.open("/login")
    user.find("Email").type("modif-heure@hotel-panorama.fr")
    user.find("Mot de passe").type("panorama-modif-heure")
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)

    await user.open("/reservations-internet")
    user.find(marker="telecharger-reservations").click()
    await user.should_see("1 réservation en attente", retries=20)
    tableau = user.find(ui.table)
    tableau.trigger("actionReservation", args=next(iter(tableau.elements)).rows[0])

    await user.should_see("Modification Channel Manager · 9601 → 9602", retries=20)
    assert next(iter(user.find(marker="heure-check-in").elements)).value == "18:30"
    assert next(iter(user.find(marker="heure-check-out").elements)).value == "11:00"

    user.find("Confirmer").click()
    await user.should_see("Réservation modifiée", retries=20)
    fiche = fiche_sejour(ancienne_id)
    assert fiche["reservation"]["rcode"] == 9602
    assert fiche["reservation"]["heure_check_in"] == "18:30"
    assert fiche["reservation"]["heure_check_out"] == "11:00"
    assert "Heure check-in : 14:00 → 18:30" in fiche["reservation"]["notes_informatiques"]


async def test_page_reservations_internet_affiche_nom_chambre_wubook_sans_type_local(
    user: User, base, monkeypatch
) -> None:
    aujourd_hui = date.today()
    with Session(base) as session:
        register_user(session, "noms-wubook@hotel-panorama.fr", "Réception", "panorama-noms-wubook")

    reservation = _reservation(
        "fetch_bookings",
        _payload(
            code=9701,
            status=1,
            arrival=aujourd_hui,
            customer_name="Claire",
            customer_surname="Martin",
            id_channel=0,
        ),
    )
    chambre_distante = Room.model_validate(
        {
            "id": 329039,
            "name": "Double Classique",
            "shortname": "2C",
            "occupancy": 2,
            "men": 2,
            "children": 0,
            "subroom": 0,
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
    enregistrer_config_wubook_hotel(lcode="123456", token="token-test")
    monkeypatch.setattr(
        FetchingReservations,
        "fetch_bookings",
        lambda self, dfrom, dto, axis="created": DatedBatch(reservations=(reservation,)),
    )
    monkeypatch.setattr(HandlingRooms, "fetch_rooms", lambda self: [chambre_distante])

    await user.open("/login")
    user.find("Email").type("noms-wubook@hotel-panorama.fr")
    user.find("Mot de passe").type("panorama-noms-wubook")
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)

    await user.open("/reservations-internet")
    user.find(marker="telecharger-reservations").click()
    await user.should_see("1 réservation en attente", retries=20)
    await user.should_see(ui.table)

    tableau = next(iter(user.find(ui.table).elements))
    assert tableau.rows[0]["chambres"] == "Double Classique"


async def test_import_produit_lie_recurrent_sans_chambre_conserve_premiere_nuitee_en_ui(
    user: User, base_import, monkeypatch
) -> None:
    aujourd_hui = date.today()
    fin = aujourd_hui + timedelta(days=3)
    with Session(base_import) as session:
        register_user(session, "produit-wubook-ui@hotel-panorama.fr", "Réception", "panorama-wubook-ui")
        double = TypeChambre(libelle="Double", wubook_id=329039)
        suite = TypeChambre(libelle="Suite", wubook_id=469743)
        session.add_all([double, suite])
        session.flush()
        chambre_suite = Chambre(nom="301", position=1, type_chambre_id=suite.id)
        session.add(chambre_suite)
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
        chambre_id = chambre_suite.id

    payload = _payload(
        code=9807,
        status=1,
        arrival=aujourd_hui,
        customer_name="Claire",
        customer_surname="Martin",
        id_channel=0,
        amount=200.0,
    )
    payload["date_departure"] = fin.strftime("%d/%m/%Y")
    payload["booked_rooms"] = [
        {
            "room_id": 329039,
            "roomdays": [
                {"day": (aujourd_hui + timedelta(days=i)).strftime("%d/%m/%Y"), "price": 60.0, "rate_id": 0}
                for i in range(3)
            ],
        }
    ]
    payload["addons_list"] = [
        {
            "id": 25344,
            "name": "Petit-Déjeuner Continental (total)",
            "number": 2,
            "perday": 0,
            "price": 20.0,
        }
    ]
    enregistrer_config_wubook_hotel(lcode="123456", token="token-test")
    monkeypatch.setattr(FetchingReservations, "_call", lambda self, method, args: [payload])

    await user.open("/login")
    user.find("Email").type("produit-wubook-ui@hotel-panorama.fr")
    user.find("Mot de passe").type("panorama-wubook-ui")
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)

    await user.open("/reservations-internet")
    user.find(marker="telecharger-reservations").click()
    await user.should_see("1 réservation en attente", retries=20)

    await user.open("/reservations-internet/ajouter/9807")
    await user.should_see("Ligne de séjour · chambre à choisir", retries=30)
    await user.should_see("Aucune chambre libre du même type")

    chambre_select = next(iter(user.find(marker="chambre-dialogue-ligne").elements))
    chambre_select.set_value(chambre_id)
    user.find(marker="enregistrer-ligne").click()
    await user.should_see("Ligne modifiée", retries=20)

    user.find("Consommations (1)").click()
    await user.should_see("Petit-déjeuner", retries=20)
    qte_jour = next(iter(user.find(marker="quantite-par-jour-ligne--1").elements))
    assert qte_jour.value == 2
    assert qte_jour.enabled

    user.find(marker="ouvrir-suivi--1").click()
    case_j0 = f"case-suivi--1|301|{aujourd_hui.isoformat()}"
    case_j1 = f"case-suivi--1|301|{(aujourd_hui + timedelta(days=1)).isoformat()}"
    case_j2 = f"case-suivi--1|301|{(aujourd_hui + timedelta(days=2)).isoformat()}"
    await user.should_see(marker=case_j0, retries=20)
    assert next(iter(user.find(marker=case_j0).elements)).value is True
    assert next(iter(user.find(marker=case_j1).elements)).value is False
    assert next(iter(user.find(marker=case_j2).elements)).value is False

    user.find("Confirmer").click()
    await user.should_see("Réservation enregistrée", retries=20)
    await user.should_see("Réservation n° 1", retries=20)

    with Session(base_import) as session:
        creee = session.exec(select(Reservation).where(Reservation.rcode == 9807)).one()
        fiche = fiche_sejour(creee.id)
        conso_bdd = session.exec(select(Consommation).where(Consommation.reservation_id == creee.id)).one()
        assert conso_bdd.taux_tva_pour_mille == 55
    [conso] = fiche["consommations"]
    assert conso["libelle"] == "Petit-déjeuner"
    assert conso["chambre_id"] == chambre_id
    assert conso["quantite_par_jour"] == 2
    assert conso["dates"] == [aujourd_hui]
    assert (conso["quantite"], conso["montant"]) == (2, 2000)


async def test_bandeau_alerte_annulation_wubook_sur_fiche_confirmer_ou_ignorer(user: User, base_import) -> None:
    aujourd_hui = date.today()
    with Session(base_import) as session:
        register_user(session, "bandeau-wubook@hotel-panorama.fr", "Réception", "panorama-bandeau")
        r1 = Reservation(rcode=9501, nom_occupant="Client Confirme")
        r2 = Reservation(rcode=9502, nom_occupant="Client Ignore")
        session.add_all([r1, r2])
        session.commit()
        r1_id, r1_uuid = r1.id, r1.uuid
        r2_id, r2_uuid = r2.id, r2.uuid

    ecrire_cache_reservations_internet(
        {
            rcode: _reservation(
                "fetch_bookings",
                _payload(code=rcode, status=5, arrival=aujourd_hui, customer_name="Client", customer_surname="Test"),
            )
            for rcode in (9501, 9502)
        }
    )
    assert traiter_annulation_internet(9501) == r1_id
    assert traiter_annulation_internet(9502) == r2_id

    await user.open("/login")
    user.find("Email").type("bandeau-wubook@hotel-panorama.fr")
    user.find("Mot de passe").type("panorama-bandeau")
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)

    # Fiche 1 : bandeau visible -> confirmer l'annulation via le bandeau
    await user.open(f"/reservations/{r1_uuid}")
    await user.should_see(marker="bandeau-annulation-wubook", retries=20)
    user.find(marker="confirmer-annulation-wubook").click()
    await user.should_see("Annuler la réservation ?", retries=10)
    with user.scope(kind=ui.dialog, marker="confirmation-annulation"):
        user.find(kind=ui.button, content="Annuler la réservation").click()
    await user.should_see("Réservation annulée", retries=20)
    await user.should_not_see(marker="bandeau-annulation-wubook")

    # Si reprise ensuite, le bandeau d'annulation WuBook ne réapparaît pas
    user.find("Reprendre").click()
    await user.should_see("Réservation reprise", retries=20)
    await user.should_not_see(marker="bandeau-annulation-wubook")

    # Fiche 2 : bouton Ignorer sur le bandeau
    await user.open(f"/reservations/{r2_uuid}")
    await user.should_see(marker="bandeau-annulation-wubook", retries=20)
    user.find(marker="ignorer-annulation-wubook").click()
    await user.should_see("Alerte d'annulation Channel Manager ignorée", retries=20)
    await user.should_not_see(marker="bandeau-annulation-wubook")
    assert fiche_sejour(r2_id)["reservation"]["statut"] == StatutReservation.confirmee


async def test_dialogue_ligne_brouillon_marque_chambre_occupee_par_autre_sejour(user: User, base_import) -> None:
    aujourd_hui = date.today()
    with Session(base_import) as session:
        register_user(session, "brouillon-occ@hotel-panorama.fr", "Réception", "panorama-brouillon")
        double = TypeChambre(libelle="Double", wubook_id=329039)
        session.add(double)
        session.flush()
        chambre_1 = Chambre(nom="101", position=1, type_chambre_id=double.id)
        chambre_2 = Chambre(nom="102", position=2, type_chambre_id=double.id)
        session.add_all([chambre_1, chambre_2])
        session.flush()
        chambre_1_id, chambre_2_id = chambre_1.id, chambre_2.id
        session.commit()

    ecrire_cache_reservations_internet(
        {
            9601: _reservation(
                "fetch_bookings",
                _payload(code=9601, status=1, arrival=aujourd_hui, customer_name="Claire", customer_surname="Test"),
            )
        }
    )

    await user.open("/login")
    user.find("Email").type("brouillon-occ@hotel-panorama.fr")
    user.find("Mot de passe").type("panorama-brouillon")
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)

    await user.open("/reservations-internet/ajouter/9601")
    await user.should_see("Nouvelle réservation Channel Manager", retries=20)
    user.find("Ajouter une nouvelle ligne").click()
    await user.should_see(marker="chambre-ajout")
    next(iter(user.find(marker="chambre-ajout").elements)).set_value(chambre_2_id)
    user.find(marker="enregistrer-ajout-sejour").click()
    await user.should_see("Séjours (2)", retries=20)

    user.find(marker="ligne-sejour--1").click()
    await user.should_see("Ligne de séjour · chambre 101", retries=20)
    select_chambre = next(iter(user.find(marker="chambre-dialogue-ligne").elements))
    opts = {select_chambre._values[item["value"]]: item for item in select_chambre._props["options"]}
    assert opts[chambre_1_id]["occupee"] is False
    assert opts[chambre_2_id]["occupee"] is True


def _publier_hors_page(hotel_id: int) -> None:
    """Publie comme la vérification horaire : sans page, ni session, ni hôtel courant."""
    Context().run(publier_reservations_internet, hotel_id)


def _lien_reservations_internet(user: User) -> ui.link:
    return next(
        lien
        for lien in user.find(ui.link).elements
        if lien.props.get("href") == "/reservations-internet" and "menu-entree" in lien.classes
    )


async def test_voyant_menu_reservations_internet_temps_reel_et_reduction(
    user: User, base_import, hotel_defaut_id: int
) -> None:
    aujourd_hui = date.today()
    with Session(base_import) as session:
        register_user(session, "voyant@hotel-panorama.fr", "Réception", "panorama-voyant")

    ecrire_cache_reservations_internet(
        {
            9701: _reservation(
                "fetch_bookings",
                _payload(code=9701, status=1, arrival=aujourd_hui, customer_name="Alice", customer_surname="Un"),
            ),
            9702: _reservation(
                "fetch_bookings",
                _payload(
                    code=9702,
                    status=1,
                    arrival=aujourd_hui + timedelta(days=1),
                    customer_name="Bob",
                    customer_surname="Modif",
                    modified_reservations=[9700],
                ),
            ),
        }
    )

    await user.open("/login")
    user.find("Email").type("voyant@hotel-panorama.fr")
    user.find("Mot de passe").type("panorama-voyant")
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)

    await user.open("/dashboard")
    await user.should_see(marker="reservations-internet-a-ajouter", retries=20)
    pastille = next(iter(user.find(marker="reservations-internet-a-ajouter").elements))
    assert pastille.text == "2"
    assert pastille.props.get("aria-label") == "2 réservations à ajouter"
    assert "menu-entree-allumee" in _lien_reservations_internet(user).classes

    # Réduction puis agrandissement du menu : le voyant reste allumé
    user.find(marker="reduire-menu").click()
    await user.should_see(marker="reservations-internet-a-ajouter", retries=20)
    pastille_reduite = next(iter(user.find(marker="reservations-internet-a-ajouter").elements))
    assert pastille_reduite.text == "2"
    assert "menu-entree-allumee" in _lien_reservations_internet(user).classes

    user.find(marker="reduire-menu").click()
    await user.should_see(marker="reservations-internet-a-ajouter", retries=20)
    assert "menu-entree-allumee" in _lien_reservations_internet(user).classes

    # Ignorer les deux réservations éteint le voyant sans recharger la page
    definir_reservation_internet_ignoree(9701, StatutReservationInternet.nouvelle, ignoree=True)
    for _ in range(20):
        pastille = next(iter(user.find(marker="reservations-internet-a-ajouter").elements))
        if pastille.text == "1":
            break
        await asyncio.sleep(0.05)
    assert pastille.text == "1"
    assert pastille.props.get("aria-label") == "1 réservation à ajouter"

    definir_reservation_internet_ignoree(9702, StatutReservationInternet.modification, ignoree=True)
    await user.should_not_see(marker="reservations-internet-a-ajouter", retries=20)
    assert "menu-entree-allumee" not in _lien_reservations_internet(user).classes

    # Une annulation seule n'allume pas le voyant
    ecrire_cache_reservations_internet(
        {
            9703: _reservation(
                "fetch_bookings",
                _payload(
                    code=9703,
                    status=5,
                    arrival=aujourd_hui,
                    customer_name="Claire",
                    customer_surname="Annulee",
                    was_modified=0,
                ),
            )
        }
    )
    _publier_hors_page(hotel_defaut_id)
    await asyncio.sleep(0.1)
    await user.should_not_see(marker="reservations-internet-a-ajouter", retries=10)
    assert "menu-entree-allumee" not in _lien_reservations_internet(user).classes

    # Nouvelle réservation en cache + publication : se rallume sans recharger
    ecrire_cache_reservations_internet(
        {
            9704: _reservation(
                "fetch_bookings",
                _payload(code=9704, status=1, arrival=aujourd_hui, customer_name="David", customer_surname="Nouveau"),
            )
        }
    )
    _publier_hors_page(hotel_defaut_id)
    await user.should_see(marker="reservations-internet-a-ajouter", retries=20)
    pastille = next(iter(user.find(marker="reservations-internet-a-ajouter").elements))
    assert pastille.text == "1"
    assert "menu-entree-allumee" in _lien_reservations_internet(user).classes


async def test_page_reservations_internet_suit_publication_sans_recharger(
    user: User, base_import, hotel_defaut_id: int
) -> None:
    aujourd_hui = date.today()
    with Session(base_import) as session:
        register_user(session, "live-internet@hotel-panorama.fr", "Réception", "panorama-live")

    await user.open("/login")
    user.find("Email").type("live-internet@hotel-panorama.fr")
    user.find("Mot de passe").type("panorama-live")
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)

    await user.open("/reservations-internet")
    await user.should_see("Aucun téléchargement effectué", retries=20)

    ecrire_cache_reservations_internet(
        {
            9801: _reservation(
                "fetch_bookings",
                _payload(code=9801, status=1, arrival=aujourd_hui, customer_name="Emma", customer_surname="Live"),
            )
        }
    )
    _publier_hors_page(hotel_defaut_id)

    await user.should_see("1 réservation en attente", retries=20)
    tableau = next(iter(user.find(ui.table).elements))
    assert [ligne["rcode"] for ligne in tableau.rows] == [9801]
    assert tableau.rows[0]["client"] == "Emma Live"
