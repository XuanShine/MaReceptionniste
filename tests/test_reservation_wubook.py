from datetime import date, timedelta
from types import SimpleNamespace
from xmlrpc.client import Fault

import pytest
from fetching_reservations import _reservation
from handling_rooms import HandlingRooms, Room
from sqlmodel import Session, select
from wubook.handling_prices import HandlingPrices, PricingPlan
from wubook.updating_availability import RoomDay, UpdatingAvailability

from ma_receptionniste import reservation_wubook as rw
from ma_receptionniste.email_hotel import ResultatEnvoiEmailHotel
from ma_receptionniste.facturation import format_euros
from ma_receptionniste.models import Hotel, Reservation, Sejour
from ma_receptionniste.reservations_internet import _assainir_payload_wubook, _nom_canal
from ma_receptionniste.wubook import (
    ImportWubookImpossible,
    enregistrer_config_wubook_hotel,
    lire_config_wubook_hotel,
    lister_plans_tarifaires_wubook,
)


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
            "price": 90.0,
            "availability": 3,
            "board": "nb",
            "boards": {
                "bb": {"dtype": 2, "value": 12.0},
                "hb": {"dtype": 1, "value": 25.0},
                "fb": {"dtype": -1, "value": 10.0},
                "ai": {"dtype": -2, "value": 5.0},
            },
            "woodoo": 0,
            "dec_avail": 0,
            "min_price": 50.0,
            "max_price": 0.0,
            "rtype": 1,
            "rtype_name": "Room",
            **changements,
        }
    )


def _configurer_wubook(plan_tarifaire_id: int = 0) -> None:
    enregistrer_config_wubook_hotel(
        lcode="123456",
        token="secret-token-xyz",
        plan_tarifaire_id=plan_tarifaire_id,
    )


def _faux_serveur_opportunites(monkeypatch, reponse):
    appels = []

    class FauxServeur:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def fetch_opportunities(self, token, lcode, dfrom, dto):
            appels.append((token, lcode, dfrom, dto))
            if isinstance(reponse, Exception):
                raise reponse
            return reponse

    monkeypatch.setattr(rw, "Wubook", lambda: SimpleNamespace(server=FauxServeur()))
    return appels


def test_wubook_est_branche(base):
    del base
    assert rw.wubook_est_branche() is False

    _configurer_wubook()
    assert rw.wubook_est_branche() is True


def test_wubook_est_branche_token_illisible(base):
    with Session(base) as session:
        hotel = session.exec(select(Hotel)).one()
        hotel.wubook_lcode = "123456"
        hotel.wubook_token_chiffre = "pas-un-jeton-fernet-valide"
        session.add(hotel)
        session.commit()

    with pytest.raises(ImportWubookImpossible, match="illisible"):
        rw.wubook_est_branche()


def test_config_plan_tarifaire_persiste_et_valide(base):
    del base
    _configurer_wubook(plan_tarifaire_id=231177)
    cfg = lire_config_wubook_hotel()
    assert cfg.plan_tarifaire_id == 231177

    with pytest.raises(ImportWubookImpossible, match="entier positif ou nul"):
        enregistrer_config_wubook_hotel(lcode="123456", plan_tarifaire_id=-1)
    with pytest.raises(ImportWubookImpossible, match="entier positif ou nul"):
        enregistrer_config_wubook_hotel(lcode="123456", plan_tarifaire_id=True)  # type: ignore[arg-type]


def test_lister_plans_tarifaires_wubook(base, monkeypatch):
    del base
    _configurer_wubook()
    monkeypatch.setattr(
        HandlingPrices,
        "get_pricing_plans",
        lambda self: [
            PricingPlan(id=200, name="Non Remboursable", daily=0),
            PricingPlan(id=100, name="Barème Été", daily=1),
        ],
    )
    plans = lister_plans_tarifaires_wubook()
    assert plans == [
        (0, "Parité WuBook (défaut)"),
        (100, "Barème Été"),
        (200, "Non Remboursable"),
    ]

    def echouer(self):
        raise Fault(1, "boom")

    monkeypatch.setattr(HandlingPrices, "get_pricing_plans", echouer)
    with pytest.raises(ImportWubookImpossible, match="plans tarifaires"):
        lister_plans_tarifaires_wubook()


def test_charger_offre_wubook_dates_incluses_virtuelles_pensions_et_supplements(base, monkeypatch):
    del base
    _configurer_wubook(plan_tarifaire_id=231177)
    debut = date.today() + timedelta(days=2)
    fin = debut + timedelta(days=2)
    fin_incluse = fin - timedelta(days=1)

    rooms = [
        _chambre(id=100, name="Double Standard", shortname="DBL", subroom=0),
        _chambre(
            id=101,
            name="Double Single Use",
            shortname="DSU",
            subroom=100,
            dec_avail=1,
            occupancy=1,
            men=1,
            children=0,
            price=75.0,
        ),
    ]
    appels_dispo = []
    appels_prix = []

    monkeypatch.setattr(HandlingRooms, "fetch_rooms", lambda self: rooms)

    def faux_fetch_values(self, dfrom, dto, rooms=None):
        appels_dispo.append((self.token, self.lcode, dfrom, dto, list(rooms or ())))
        return {
            100: {
                debut: RoomDay(avail=3, no_ota=0, booked=0),
                fin_incluse: RoomDay(avail=2, no_ota=0, booked=1),
            }
            # Chambre virtuelle 101 omise volontairement -> fallback sur parent 100 - dec_avail=1
        }

    def faux_fetch_prices(self, pid, dfrom, dto, rooms=None):
        appels_prix.append((self.token, self.lcode, pid, dfrom, dto, list(rooms or ())))
        return {
            100: {debut: 100.0, fin_incluse: 110.0},
            101: {debut: 80.0, fin_incluse: 85.0},
        }

    monkeypatch.setattr(UpdatingAvailability, "fetch_rooms_values", faux_fetch_values)
    monkeypatch.setattr(HandlingPrices, "fetch_plan_prices", faux_fetch_prices)
    monkeypatch.setattr(
        HandlingPrices,
        "get_pricing_plans",
        lambda self: [PricingPlan(id=231177, name="Prix Spécial", daily=1)],
    )
    appels_opp = _faux_serveur_opportunites(
        monkeypatch,
        (
            0,
            [
                {"oid": 1, "name": "Petit-Déjeuner", "extra": 1, "perday": 1, "price": 12.5, "how": 10, "active": 1},
                {"oid": 2, "name": "Parking", "extra": 1, "perday": 0, "price": 15.0, "how": 4, "active": 1},
                {"oid": 3, "name": "Remise", "extra": 0, "perday": 0, "price": 10.0, "how": 1, "active": 1},
                {"oid": 4, "name": "Inactif", "extra": 1, "perday": 0, "price": 5.0, "how": 1, "active": 0},
            ],
        ),
    )

    offre = rw.charger_offre_wubook(debut, fin)

    assert appels_dispo == [("secret-token-xyz", "123456", debut, fin_incluse, [100])]
    assert appels_prix == [("secret-token-xyz", "123456", 231177, debut, fin_incluse, [100, 101])]
    assert appels_opp == [
        ("secret-token-xyz", 123456, debut.strftime("%d/%m/%Y"), fin_incluse.strftime("%d/%m/%Y"))
    ]
    assert offre.nb_nuits == 2
    assert offre.plan_tarifaire_id == 231177
    assert offre.plan_tarifaire_nom == "Prix Spécial"
    assert [c.room_id for c in offre.chambres] == [100, 101]

    double, virtuelle = offre.chambres
    assert double.disponibilite_min == 2
    assert double.total_base_centimes == 21000
    assert virtuelle.est_virtuelle is True
    assert virtuelle.parent_dispo_id == 100
    assert virtuelle.disponibilite_min == 1  # min(3, 2) - dec_avail(1)
    assert virtuelle.total_base_centimes == 16500

    # Vérification des 4 types de variation de pension
    assert rw.calculer_total_chambre_unitaire_centimes(double, "nb") == 21000
    assert rw.calculer_total_chambre_unitaire_centimes(double, "bb") == 23400  # +12€ × 2 nuits
    assert rw.calculer_total_chambre_unitaire_centimes(double, "hb") == 26250  # +25%
    assert rw.calculer_total_chambre_unitaire_centimes(double, "fb") == 18900  # -10%
    assert rw.calculer_total_chambre_unitaire_centimes(double, "ai") == 20000  # -5€ × 2 nuits

    assert [(s.oid, s.nom, s.prix_centimes, s.par_jour) for s in offre.supplements] == [
        (2, "Parking", 1500, False),
        (1, "Petit-Déjeuner", 1250, True),
    ]
    assert offre.avertissements == ()


def test_charger_offre_wubook_degrade_si_supplements_echouent(base, monkeypatch):
    del base
    _configurer_wubook()
    debut = date.today() + timedelta(days=1)
    fin = debut + timedelta(days=1)
    monkeypatch.setattr(HandlingRooms, "fetch_rooms", lambda self: [_chambre(id=100)])
    monkeypatch.setattr(
        UpdatingAvailability,
        "fetch_rooms_values",
        lambda self, dfrom, dto, rooms=None: {100: {debut: RoomDay(avail=2, no_ota=0, booked=0)}},
    )
    monkeypatch.setattr(
        HandlingPrices,
        "fetch_plan_prices",
        lambda self, pid, dfrom, dto, rooms=None: {100: {debut: 95.0}},
    )
    _faux_serveur_opportunites(monkeypatch, Fault(2, "erreurs secret-token-xyz"))

    offre = rw.charger_offre_wubook(debut, fin)
    assert offre.supplements == ()
    assert len(offre.avertissements) == 1
    assert "secret-token-xyz" not in offre.avertissements[0]
    assert "***" in offre.avertissements[0]


def test_charger_offre_wubook_sans_chambre_reelle_n_appelle_pas_fetch_rooms_values(base, monkeypatch):
    del base
    _configurer_wubook()
    debut = date.today() + timedelta(days=1)
    fin = debut + timedelta(days=1)
    monkeypatch.setattr(HandlingRooms, "fetch_rooms", lambda self: [_chambre(id=101, subroom=100)])

    def interdit(self, dfrom, dto, rooms=None):
        raise AssertionError("fetch_rooms_values ne doit pas être appelé sans chambre réelle")

    monkeypatch.setattr(UpdatingAvailability, "fetch_rooms_values", interdit)
    monkeypatch.setattr(
        HandlingPrices,
        "fetch_plan_prices",
        lambda self, pid, dfrom, dto, rooms=None: {101: {debut: 80.0}},
    )
    _faux_serveur_opportunites(monkeypatch, (0, []))

    offre = rw.charger_offre_wubook(debut, fin)
    assert len(offre.chambres) == 1
    assert offre.chambres[0].room_id == 101
    assert offre.chambres[0].disponibilite_min == 0


def test_charger_offre_valide_dates(base):
    del base
    _configurer_wubook()
    aujourd_hui = date.today()
    with pytest.raises(rw.ReservationWubookImpossible, match="postérieure"):
        rw.charger_offre_wubook(aujourd_hui, aujourd_hui)
    with pytest.raises(rw.ReservationWubookImpossible, match="veille"):
        rw.charger_offre_wubook(aujourd_hui - timedelta(days=2), aujourd_hui)


def _offre_test(debut: date, fin: date) -> rw.OffreDisponibilitesWubook:
    fin_incluse = fin - timedelta(days=1)
    pensions = (
        rw.VariationPensionWubook("nb", "Sans repas (NB)", None, 0.0),
        rw.VariationPensionWubook("bb", "Petit-déjeuner (BB)", 2, 10.0),
    )
    double = rw.ChambreOffreWubook(
        room_id=100,
        nom="Double",
        raccourci="DBL",
        est_virtuelle=False,
        parent_dispo_id=None,
        parent_tarif_id=None,
        dec_avail=0,
        occupation_max=2,
        adultes_max=2,
        enfants_max=0,
        disponibilite_min=2,
        prix_par_nuit_centimes=((debut, 10000), (fin_incluse, 10000)),
        total_base_centimes=20000,
        pension_defaut="nb",
        pensions=pensions,
        channel_manager_uniquement=False,
    )
    virtuelle = rw.ChambreOffreWubook(
        room_id=101,
        nom="Double Eco Single",
        raccourci="DSU",
        est_virtuelle=True,
        parent_dispo_id=100,
        parent_tarif_id=None,
        dec_avail=0,
        occupation_max=1,
        adultes_max=1,
        enfants_max=0,
        disponibilite_min=2,
        prix_par_nuit_centimes=((debut, 8000), (fin_incluse, 8000)),
        total_base_centimes=16000,
        pension_defaut="nb",
        pensions=pensions,
        channel_manager_uniquement=False,
    )
    supplements = (
        rw.SupplementWubook(
            oid=1,
            nom="Petit-Déjeuner",
            prix_centimes=1000,
            par_jour=True,
            max_quantite=10,
            chambres_eligibles=frozenset(),
        ),
        rw.SupplementWubook(
            oid=2,
            nom="Parking",
            prix_centimes=1500,
            par_jour=False,
            max_quantite=2,
            chambres_eligibles=frozenset(),
        ),
    )
    return rw.OffreDisponibilitesWubook(
        date_debut=debut,
        date_fin=fin,
        nb_nuits=2,
        plan_tarifaire_id=0,
        plan_tarifaire_nom="Parité WuBook",
        chambres=(double, virtuelle),
        supplements=supplements,
        avertissements=(),
    )


@pytest.mark.parametrize("env", ["test", "staging"])
def test_creer_reservation_wubook_refuse_hors_production(base, monkeypatch, env):
    monkeypatch.setenv("APP_ENV", env)
    _configurer_wubook()
    appels = []
    monkeypatch.setattr(rw, "_appeler_new_reservation_wubook", lambda *args: appels.append(args))
    debut = date.today() + timedelta(days=1)
    fin = debut + timedelta(days=2)
    offre = _offre_test(debut, fin)
    demande = rw.DemandeReservationWubook(
        date_debut=debut,
        date_fin=fin,
        chambres=(rw.LigneChambreSelection(room_id=100, quantite=1, pension="nb", adultes=2, enfants=0),),
        supplements=(),
        source_appel="Telephone",
        source_autre="",
        nom="Dupont",
        prenom="Jean",
        email="jean@example.com",
        telephone="0601020304",
        pays="FR",
        adresse="1 rue de la Paix",
        code_postal="06130",
        ville="Grasse",
        heure_arrivee="15:00",
        notes="",
        montant_final_centimes=20000,
    )

    with pytest.raises(rw.ReservationWubookImpossible, match="hors production"):
        rw.creer_reservation_wubook(demande, offre)
    assert appels == []
    with Session(base) as session:
        assert session.exec(select(Reservation)).all() == []
        assert session.exec(select(Sejour)).all() == []


def test_creer_reservation_wubook_prod_payload_complet_sans_ecriture_locale(base, monkeypatch):
    monkeypatch.setenv("APP_ENV", "prod")
    _configurer_wubook()
    debut = date.today() + timedelta(days=3)
    fin = debut + timedelta(days=2)
    offre = _offre_test(debut, fin)
    appels = []

    def faux_appel(*args):
        appels.append(args)
        return (0, {"rcode": 1799999001})

    monkeypatch.setattr(rw, "_appeler_new_reservation_wubook", faux_appel)

    # 1 Double BB (220€) + 1 Virtuelle NB (160€) + 1 PDJ/jour (20€) + 1 Parking (15€) = 415€
    # Prix forcé à 390€ (-25€)
    demande = rw.DemandeReservationWubook(
        date_debut=debut,
        date_fin=fin,
        chambres=(
            rw.LigneChambreSelection(room_id=100, quantite=1, pension="bb", adultes=2, enfants=1),
            rw.LigneChambreSelection(room_id=101, quantite=1, pension="nb", adultes=1, enfants=0),
        ),
        supplements=(
            rw.LigneSupplementSelection(oid=1, quantite=1),
            rw.LigneSupplementSelection(oid=2, quantite=1),
        ),
        source_appel="Autre",
        source_autre="Office de tourisme",
        nom="Martin",
        prenom="Claire",
        email="claire@example.com",
        telephone="0600000001",
        pays="fr",
        adresse="2 place aux Aires",
        code_postal="06130",
        ville="Grasse",
        heure_arrivee="14h30",
        notes="Arrivée tardive possible.",
        montant_final_centimes=39000,
        motif_prix_modifie="Remise fidélité",
    )

    resultat = rw.creer_reservation_wubook(demande, offre)
    assert resultat == rw.ResultatCreationWubook(
        rcode=1799999001,
        montant_calcule_centimes=41500,
        montant_final_centimes=39000,
        prix_modifie=True,
        source_libelle="Office de tourisme",
        surbooking=False,
    )

    assert len(appels) == 1
    (
        token,
        lcode,
        dfrom,
        dto,
        rooms,
        customer,
        amount,
        origin,
        ccard,
        ancillary,
        guests,
        ignore_restrs,
        ignore_avail,
        status,
    ) = appels[0]
    assert token == "secret-token-xyz"
    assert lcode == 123456
    assert dfrom == debut.strftime("%d/%m/%Y")
    assert dto == fin.strftime("%d/%m/%Y")
    assert rooms == {"100": [1, "bb"], "101": [1, "nb"]}
    assert amount == 390.0
    assert origin == "Office de tourisme"
    assert ccard == 0
    assert guests == {"men": 3, "children": 1}
    assert (ignore_restrs, ignore_avail, status) == (0, 0, 1)
    assert customer["lname"] == "Martin"
    assert customer["fname"] == "Claire"
    assert customer["country"] == "FR"
    assert customer["city"] == "06130 Grasse"
    assert customer["arrival_hour"] == "14:30"
    assert "Source de l'appel : Autre (Office de tourisme)" in customer["notes"]
    assert f"Prix modifié manuellement : {format_euros(39000)} au lieu de {format_euros(41500)}" in customer["notes"]
    assert "Remise fidélité" in customer["notes"]
    assert "Arrivée tardive possible." in customer["notes"]
    assert ancillary["Origine"] == {"Source": "Office de tourisme", "Application": "Ma Receptionniste"}
    assert ancillary["Tarif"]["Prix modifie"] == "Oui"
    assert ancillary["Tarif"]["Surbooking"] == "Non"
    assert ancillary["Supplement (1)"] == {
        "Id": "1",
        "Nom": "Petit-Déjeuner",
        "Quantite": "1",
        "Par jour": "Oui",
        "Total centimes": "2000",
    }
    assert rw.lire_supplements_ancillary(ancillary) == [
        {"id": "1", "name": "Petit-Déjeuner", "number": 1, "perday": 1, "price": 20.0},
        {"id": "2", "name": "Parking", "number": 1, "perday": 0, "price": 15.0},
    ]

    with Session(base) as session:
        assert session.exec(select(Reservation)).all() == []
        assert session.exec(select(Sejour)).all() == []


def test_grouper_lignes_tableau_chambres_par_capacite_et_prix_decroissant():
    debut = date.today() + timedelta(days=1)
    fin = debut + timedelta(days=3)
    offre = _offre_test(debut, fin)
    groupes = rw.grouper_lignes_tableau_chambres(offre)

    assert [cap for cap, _ in groupes] == [1, 2]
    assert [(item.chambre.room_id, item.pension.code, item.prix_unitaire_centimes) for item in groupes[0][1]] == [
        (101, "bb", 18000),
        (101, "nb", 16000),
    ]
    assert [(item.chambre.room_id, item.pension.code, item.prix_unitaire_centimes) for item in groupes[1][1]] == [
        (100, "bb", 22000),
        (100, "nb", 20000),
    ]


def test_creer_reservation_wubook_autorise_surbooking_pool_partage_et_valide_contraintes(base, monkeypatch):
    del base
    monkeypatch.setenv("APP_ENV", "prod")
    _configurer_wubook()
    debut = date.today() + timedelta(days=1)
    fin = debut + timedelta(days=3)
    offre = _offre_test(debut, fin)
    appels = []

    def faux_appel(*args):
        appels.append(args)
        return (0, {"rcode": 1799999010})

    monkeypatch.setattr(rw, "_appeler_new_reservation_wubook", faux_appel)

    # 2 Double + 1 Virtuelle (même pool parent 100, capacité 2) -> surbooking forcé avec ignore_avail=1
    demande_pool = rw.DemandeReservationWubook(
        date_debut=debut,
        date_fin=fin,
        chambres=(
            rw.LigneChambreSelection(room_id=100, quantite=2, pension="nb", adultes=2, enfants=0),
            rw.LigneChambreSelection(room_id=101, quantite=1, pension="nb", adultes=1, enfants=0),
        ),
        supplements=(),
        source_appel="Email",
        source_autre="",
        nom="Test",
        prenom="Pool",
        email="",
        telephone="",
        pays="FR",
        heure_arrivee="",
        notes="",
        montant_final_centimes=None,
    )
    resultat = rw.creer_reservation_wubook(demande_pool, offre)
    assert resultat.surbooking is True
    assert len(appels) == 1
    assert appels[0][12] == 1  # ignore_avail
    assert "Surbooking forcé" in appels[0][5]["notes"]
    assert appels[0][9]["Tarif"]["Surbooking"] == "Oui"

    # Deux pensions différentes pour la même chambre -> refusé
    demande_multi_pension = rw.DemandeReservationWubook(
        date_debut=debut,
        date_fin=fin,
        chambres=(
            rw.LigneChambreSelection(room_id=100, quantite=1, pension="bb", adultes=2, enfants=0),
            rw.LigneChambreSelection(room_id=100, quantite=1, pension="nb", adultes=2, enfants=0),
        ),
        supplements=(),
        source_appel="Email",
        source_autre="",
        nom="Test",
        prenom="Pension",
        email="",
        telephone="",
        pays="FR",
    )
    with pytest.raises(rw.ReservationWubookImpossible, match="une seule pension par chambre"):
        rw.creer_reservation_wubook(demande_multi_pension, offre)

    demande_source = rw.DemandeReservationWubook(
        date_debut=debut,
        date_fin=fin,
        chambres=(rw.LigneChambreSelection(room_id=100, quantite=1, pension="nb", adultes=2, enfants=0),),
        supplements=(),
        source_appel="Autre",
        source_autre="   ",
        nom="Test",
        prenom="Source",
        email="",
        telephone="",
        pays="FR",
    )
    with pytest.raises(rw.ReservationWubookImpossible, match="Précisez la source"):
        rw.creer_reservation_wubook(demande_source, offre)


def test_valider_et_envoyer_email_confirmation_sans_notes_internes(base, monkeypatch):
    del base
    assert rw.valider_email_confirmation_wubook("  Claire@Example.com ") == "Claire@Example.com"
    with pytest.raises(rw.ReservationWubookImpossible, match="e-mail client valide"):
        rw.valider_email_confirmation_wubook("")
    with pytest.raises(rw.ReservationWubookImpossible, match="e-mail client valide"):
        rw.valider_email_confirmation_wubook("pas-un-email")

    appels = []

    def faux_envoi(**kwargs):
        appels.append(kwargs)
        return ResultatEnvoiEmailHotel(
            destinataires_effectifs=(kwargs["destinataire"],),
            redirige_staging=False,
            destinataires_originaux=(kwargs["destinataire"],),
        )

    monkeypatch.setattr(rw, "envoyer_email_hotel", faux_envoi)
    debut = date.today() + timedelta(days=2)
    fin = debut + timedelta(days=2)
    offre = _offre_test(debut, fin)
    demande = rw.DemandeReservationWubook(
        date_debut=debut,
        date_fin=fin,
        chambres=(rw.LigneChambreSelection(room_id=100, quantite=1, pension="bb", adultes=2, enfants=1),),
        supplements=(rw.LigneSupplementSelection(oid=2, quantite=1),),
        source_appel="Autre",
        source_autre="Salon Interne",
        nom="Martin",
        prenom="Claire",
        email="claire@example.com",
        telephone="0601020304",
        pays="FR",
        heure_arrivee="15:00",
        notes="Lit bébé merci",
        montant_final_centimes=20000,
        motif_prix_modifie="Accord patron secret",
    )
    resultat = rw.ResultatCreationWubook(
        rcode=1799999999,
        montant_calcule_centimes=23500,
        montant_final_centimes=20000,
        prix_modifie=True,
        source_libelle="Salon Interne",
        surbooking=True,
    )

    rw.envoyer_email_confirmation_reservation_wubook(demande, offre, resultat)
    assert len(appels) == 1
    mail = appels[0]
    assert mail["destinataire"] == "claire@example.com"
    assert "1799999999" in mail["sujet"]
    assert "Double" in mail["texte"]
    assert "Petit-déjeuner (BB)" in mail["texte"]
    assert "Parking" in mail["texte"]
    assert format_euros(20000) in mail["texte"]
    assert "Lit bébé merci" in mail["texte"]
    for secret_interne in ("Salon Interne", "Prix modifié", "Accord patron secret", "Surbooking", "Source de l'appel"):
        assert secret_interne not in mail["texte"]
        assert secret_interne not in mail["contenu_html"]


def test_creer_reservation_wubook_masque_token_si_erreur_xmlrpc(base, monkeypatch):
    del base
    monkeypatch.setenv("APP_ENV", "prod")
    _configurer_wubook()
    debut = date.today() + timedelta(days=1)
    fin = debut + timedelta(days=3)
    offre = _offre_test(debut, fin)

    def faux_appel(*args):
        del args
        return (-10, "auth error for secret-token-xyz")

    monkeypatch.setattr(rw, "_appeler_new_reservation_wubook", faux_appel)
    demande = rw.DemandeReservationWubook(
        date_debut=debut,
        date_fin=fin,
        chambres=(rw.LigneChambreSelection(room_id=100, quantite=1, pension="nb", adultes=2, enfants=0),),
        supplements=(),
        source_appel="Sur Place",
        source_autre="",
        nom="Dupont",
        prenom="Alice",
        email="",
        telephone="",
        pays="FR",
        adresse="",
        code_postal="",
        ville="",
        heure_arrivee="",
        notes="",
        montant_final_centimes=None,
    )
    with pytest.raises(rw.ReservationWubookImpossible) as exc:
        rw.creer_reservation_wubook(demande, offre)
    assert "secret-token-xyz" not in str(exc.value)
    assert "***" in str(exc.value)


def test_nom_canal_lit_ancillary_origine_source():
    debut = date.today() + timedelta(days=1)
    fin = debut + timedelta(days=2)
    resa = _reservation(
        "fetch_bookings",
        _assainir_payload_wubook(
            {
                "reservation_code": 1799999002,
                "status": 1,
                "was_modified": 0,
                "modified_reservations": [],
                "amount": 100.0,
                "date_received_time": "20/12/2026 10:00:00",
                "date_arrival": debut.strftime("%d/%m/%Y"),
                "date_departure": fin.strftime("%d/%m/%Y"),
                "id_channel": 0,
                "customer_name": "Alice",
                "customer_surname": "Direct",
                "ancillary": {"Origine": {"Source": "Telephone", "Application": "Ma Receptionniste"}},
                "booked_rooms": [
                    {
                        "room_id": 100,
                        "roomdays": [{"day": debut.strftime("%d/%m/%Y"), "price": 100.0, "rate_id": 0}],
                    }
                ],
            }
        ),
    )
    assert _nom_canal(resa) == "Telephone"


def test_disponibilites_restantes_liees_entre_reelle_et_virtuelle():
    debut = date.today() + timedelta(days=1)
    fin = debut + timedelta(days=3)
    offre_base = _offre_test(debut, fin)
    independante = rw.ChambreOffreWubook(
        room_id=102,
        nom="Suite",
        raccourci="STE",
        est_virtuelle=False,
        parent_dispo_id=None,
        parent_tarif_id=None,
        dec_avail=0,
        occupation_max=3,
        adultes_max=3,
        enfants_max=0,
        disponibilite_min=4,
        prix_par_nuit_centimes=((debut, 15000), (fin - timedelta(days=1), 15000)),
        total_base_centimes=30000,
        pension_defaut="nb",
        pensions=offre_base.chambres[0].pensions,
        channel_manager_uniquement=False,
    )
    virtuelle_dec = rw.ChambreOffreWubook(
        room_id=101,
        nom="Double Eco Single",
        raccourci="DSU",
        est_virtuelle=True,
        parent_dispo_id=100,
        parent_tarif_id=None,
        dec_avail=1,
        occupation_max=1,
        adultes_max=1,
        enfants_max=0,
        disponibilite_min=1,
        prix_par_nuit_centimes=((debut, 8000), (fin - timedelta(days=1), 8000)),
        total_base_centimes=16000,
        pension_defaut="nb",
        pensions=offre_base.chambres[1].pensions,
        channel_manager_uniquement=False,
    )
    offre = rw.OffreDisponibilitesWubook(
        date_debut=debut,
        date_fin=fin,
        nb_nuits=2,
        plan_tarifaire_id=0,
        plan_tarifaire_nom="Parité WuBook",
        chambres=(offre_base.chambres[0], virtuelle_dec, independante),
        supplements=(),
        avertissements=(),
    )

    assert rw.disponibilites_restantes_par_chambre(offre, ()) == {100: 2, 101: 1, 102: 4}
    assert rw.disponibilites_restantes_par_chambre(
        offre,
        (rw.LigneChambreSelection(room_id=100, quantite=1, pension="nb", adultes=2, enfants=0),),
    ) == {100: 1, 101: 0, 102: 4}
    assert rw.disponibilites_restantes_par_chambre(
        offre,
        (
            rw.LigneChambreSelection(room_id=100, quantite=1, pension="nb", adultes=2, enfants=0),
            rw.LigneChambreSelection(room_id=101, quantite=2, pension="nb", adultes=2, enfants=0),
        ),
    ) == {100: -1, 101: -2, 102: 4}
