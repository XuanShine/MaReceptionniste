from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from fetching_reservations import DatedBatch, FetchingReservations, _reservation
from sqlmodel import Session

from ma_receptionniste.auth import register_user
from ma_receptionniste.dashboard import (
    charger_dashboard_exploitation,
    charger_dashboard_pilotage,
)
from ma_receptionniste.disponibilites_wubook import (
    reinitialiser_etat_sync_disponibilites,
    signaler_modification_disponibilites,
)
from ma_receptionniste.etiquettes import ajouter_etiquette_sejour, creer_etiquette
from ma_receptionniste.evenements import creer_evenement
from ma_receptionniste.models import (
    Chambre,
    Client,
    Consommation,
    ConsommationDate,
    EtatChambre,
    Facture,
    Historique,
    ImportanceEvenement,
    ModeReglement,
    Reglement,
    Reservation,
    Sejour,
    StatutReservation,
    TypeChambre,
    TypeDestinataire,
    TypeFacture,
)
from ma_receptionniste.reservations_internet import (
    telecharger_reservations_wubook,
    vider_cache_reservations_internet,
)
from ma_receptionniste.taxes_sejour import synchroniser_taxes_sejour_en_session
from ma_receptionniste.wubook import enregistrer_config_wubook_hotel


def _utc_depuis_local(jour: date, heure: int, minute: int = 0) -> datetime:
    fuseau_local = datetime.now().astimezone().tzinfo or ZoneInfo("UTC")
    return datetime(jour.year, jour.month, jour.day, heure, minute, tzinfo=fuseau_local).astimezone(UTC)


def test_dashboard_exploitation_base_vide(base) -> None:
    vider_cache_reservations_internet()
    jour = date(2026, 12, 8)
    donnees = charger_dashboard_exploitation(jour, aujourd_hui=jour)

    assert donnees["jour"] == jour
    assert donnees["indicateurs"] == {
        "arrivees_total": 0,
        "arrivees_faites": 0,
        "arrivees_restantes": 0,
        "departs_total": 0,
        "departs_faits": 0,
        "departs_restants": 0,
        "en_maison_chambres": 0,
        "en_maison_recouches": 0,
        "en_maison_adultes": 0,
        "en_maison_enfants": 0,
        "en_maison_personnes": 0,
        "chambres_total": 0,
        "chambres_bloquees": 0,
        "chambres_vendables": 0,
        "chambres_occupees": 0,
        "chambres_libres": 0,
        "taux_occupation": 0.0,
        "chambres_non_pretes": 0,
        "chambres_pretes": 0,
        "nb_alertes_critiques": 0,
        "nb_alertes_attention": 0,
        "nb_alertes_total": 0,
    }
    assert all(liste == [] for liste in donnees["mouvements"].values())
    assert all(liste == [] for liste in donnees["alertes"].values())
    assert donnees["menage"]["etages"] == []
    assert donnees["prestations"] == {"jour": [], "lendemain": []}
    assert donnees["disponibilites"]["ce_soir_par_type"] == []
    assert len(donnees["disponibilites"]["prevision_7j"]) == 7
    assert donnees["evenements"] == []
    assert donnees["caisse"]["total_encaisse_centimes"] == 0
    assert donnees["activite"] == []
    assert donnees["wubook"]["nb_total"] == 0


def test_dashboard_exploitation_indicateurs_mouvements_et_tri_heures(base) -> None:
    jour = date(2026, 12, 8)
    with Session(base) as session:
        double = TypeChambre(libelle="Double", prix_defaut=95.0)
        session.add(double)
        session.flush()
        ch1 = Chambre(nom="101", position=1, etage=1, etat=EtatChambre.pret, type_chambre_id=double.id)
        ch2 = Chambre(nom="102", position=2, etage=1, etat=EtatChambre.non_pret, type_chambre_id=double.id)
        ch3 = Chambre(nom="103", position=3, etage=1, etat=EtatChambre.pret, type_chambre_id=double.id)
        ch4 = Chambre(nom="104", position=4, etage=1, etat=EtatChambre.pret, type_chambre_id=double.id)
        ch5 = Chambre(nom="105", position=5, etage=1, etat=EtatChambre.pret, type_chambre_id=double.id)
        session.add_all([ch1, ch2, ch3, ch4, ch5])

        c_arr1 = Client(nom="Arrivée Tôt")
        c_arr2 = Client(nom="Arrivée Déjà Là")
        c_arr3 = Client(nom="Arrivée Sans Heure")
        c_dep1 = Client(nom="Départ Soldé")
        c_multi = Client(nom="Multi Chambres")
        session.add_all([c_arr1, c_arr2, c_arr3, c_dep1, c_multi])
        session.flush()

        r_arr_tot = Reservation(
            client_id=c_arr1.id,
            nom_occupant="DUPONT Alice",
            partenaire="Direct",
            heure_check_in="14:00",
            notes="Lit bébé souhaité\nDeuxième ligne",
        )
        r_arr_fait = Reservation(
            client_id=c_arr2.id,
            nom_occupant="BERNARD Luc",
            partenaire="Booking.com",
            statut=StatutReservation.en_cours,
            heure_check_in="11:00",
        )
        r_arr_sans_heure = Reservation(
            client_id=c_arr3.id,
            nom_occupant="ZOLA Marc",
            partenaire="Expedia",
        )
        r_dep_solde = Reservation(
            client_id=c_dep1.id,
            nom_occupant="MARTIN Paul",
            statut=StatutReservation.en_cours,
            heure_check_out="09:30",
            numero_facture=42,
        )
        r_multi = Reservation(
            client_id=c_multi.id,
            nom_occupant="GROUPE Soleil",
            statut=StatutReservation.en_cours,
            heure_check_out="10:00",
        )
        session.add_all([r_arr_tot, r_arr_fait, r_arr_sans_heure, r_dep_solde, r_multi])
        session.flush()

        s_arr_tot = Sejour(
            reservation_id=r_arr_tot.id,
            chambre_id=ch1.id,
            date_debut=jour,
            date_fin=jour + timedelta(days=2),
            adultes=2,
            enfants=1,
            prix_nuit_centimes=9000,
        )
        s_arr_fait = Sejour(
            reservation_id=r_arr_fait.id,
            chambre_id=ch2.id,
            date_debut=jour,
            date_fin=jour + timedelta(days=1),
            adultes=1,
            enfants=0,
            prix_nuit_centimes=8000,
            arrive=True,
        )
        s_arr_sans_heure = Sejour(
            reservation_id=r_arr_sans_heure.id,
            chambre_id=ch3.id,
            date_debut=jour,
            date_fin=jour + timedelta(days=1),
            adultes=1,
            enfants=0,
            prix_nuit_centimes=8000,
        )
        s_dep_solde = Sejour(
            reservation_id=r_dep_solde.id,
            chambre_id=ch1.id,
            date_debut=jour - timedelta(days=1),
            date_fin=jour,
            adultes=1,
            enfants=0,
            prix_nuit_centimes=5000,
        )
        s_multi_dep = Sejour(
            reservation_id=r_multi.id,
            chambre_id=ch3.id,
            date_debut=jour - timedelta(days=2),
            date_fin=jour,
            adultes=2,
            enfants=0,
            prix_nuit_centimes=7000,
        )
        s_multi_reste = Sejour(
            reservation_id=r_multi.id,
            chambre_id=ch4.id,
            date_debut=jour - timedelta(days=1),
            date_fin=jour + timedelta(days=2),
            adultes=2,
            enfants=0,
            prix_nuit_centimes=7000,
            arrive=True,
        )
        sejours = [s_arr_tot, s_arr_fait, s_arr_sans_heure, s_dep_solde, s_multi_dep, s_multi_reste]
        session.add_all(sejours)
        session.flush()
        for sejour in sejours:
            synchroniser_taxes_sejour_en_session(session, sejour, nouveau=True)
        # Régler r_dep_solde : 1 nuit à 50 € + 2 € taxe = 5200
        session.add(Reglement(reservation_id=r_dep_solde.id, mode=ModeReglement.carte, montant_centimes=5200))
        session.commit()
        s_arr_tot_id = s_arr_tot.id
        ch5_id = ch5.id

    et_id = creer_etiquette("VIP", "#dc2626")
    ajouter_etiquette_sejour(s_arr_tot_id, et_id)
    # Bloquer ch5 sur jour -> 4 chambres vendables sur 5
    creer_evenement(
        date_debut=jour,
        date_fin=jour,
        importance=ImportanceEvenement.bloquant,
        note="Travaux plomberie",
        bloquer_reservations=True,
        chambres_ids=[ch5_id],
    )

    donnees = charger_dashboard_exploitation(jour, aujourd_hui=jour)
    ind = donnees["indicateurs"]

    assert ind["arrivees_total"] == 3
    assert ind["arrivees_faites"] == 1
    assert ind["arrivees_restantes"] == 2
    assert ind["departs_total"] == 2
    assert ind["departs_faits"] == 0
    assert ind["departs_restants"] == 2
    # En maison ce soir : ch1, ch2, ch3, ch4 -> 4 chambres, 6 ad + 1 enf = 7 pers
    assert ind["en_maison_chambres"] == 4
    assert ind["en_maison_recouches"] == 1
    assert ind["en_maison_adultes"] == 6
    assert ind["en_maison_enfants"] == 1
    assert ind["en_maison_personnes"] == 7
    assert ind["chambres_total"] == 5
    assert ind["chambres_bloquees"] == 1
    assert ind["chambres_vendables"] == 4
    assert ind["chambres_occupees"] == 4
    assert ind["chambres_libres"] == 0
    assert ind["taux_occupation"] == 100.0
    assert ind["chambres_non_pretes"] == 1

    # Tri des arrivées : non arrivées d'abord (heure présente avant sans heure), puis arrivées déjà cochées
    arr = donnees["mouvements"]["arrivees"]
    assert [ligne["client"] for ligne in arr] == ["DUPONT Alice", "ZOLA Marc", "BERNARD Luc"]
    assert arr[0]["notes_apercu"] == "Lit bébé souhaité"
    assert [e["nom"] for e in arr[0]["etiquettes"]] == ["VIP"]
    assert arr[0]["toutes_chambres_pretes"] is True
    assert arr[2]["toutes_chambres_pretes"] is False
    assert arr[2]["arrive"] is True

    # Départs : heure_check_out triée, facture_emise et peut_checkout
    dep = donnees["mouvements"]["departs"]
    assert [ligne["client"] for ligne in dep] == ["MARTIN Paul", "GROUPE Soleil"]
    assert dep[0]["solde_centimes"] == 0
    assert dep[0]["facture_emise"] is True
    assert dep[0]["peut_checkout"] is True
    # Multi-chambres avec un séjour qui continue après `jour` -> ne pas proposer check-out global
    assert dep[1]["peut_checkout"] is False


def test_dashboard_exploitation_alertes_et_anomalies_de_veille(base) -> None:
    jour = date(2026, 12, 8)
    with Session(base) as session:
        ch1 = Chambre(nom="101", position=1, etat=EtatChambre.non_pret)
        ch2 = Chambre(nom="102", position=2, etat=EtatChambre.pret)
        ch3 = Chambre(nom="103", position=3, etat=EtatChambre.pret)
        ch4 = Chambre(nom="104", position=4, etat=EtatChambre.pret)
        ch5 = Chambre(nom="105", position=5, etat=EtatChambre.pret)
        ch6 = Chambre(nom="106", position=6, etat=EtatChambre.pret)
        session.add_all([ch1, ch2, ch3, ch4, ch5, ch6])
        session.flush()

        # 1. Arrivée aujourd'hui sur chambre non prête
        r_arr_np = Reservation(nom_occupant="ARR Non Prête", heure_check_in="14:30")
        # 2. Départ aujourd'hui impayé & sans facture
        r_dep_impaye = Reservation(nom_occupant="DEP Impayé", statut=StatutReservation.en_cours)
        # 3. Départ hier non clôturé
        r_dep_passe = Reservation(nom_occupant="DEP Oublié", statut=StatutReservation.en_cours)
        # 4. Arrivée hier toujours en cours mais arrive=False
        r_arr_passee = Reservation(nom_occupant="ARR Oubliée", statut=StatutReservation.confirmee)
        # 5. Option devis dans 3 jours (et une hors délai à +12 jours)
        r_option_proche = Reservation(nom_occupant="OPT Proche", statut=StatutReservation.option_devis)
        r_option_loin = Reservation(nom_occupant="OPT Lointaine", statut=StatutReservation.option_devis)
        # 6. Réservations annulée et no-show ne doivent jamais générer d'alerte
        r_annulee = Reservation(nom_occupant="RES Annulée", statut=StatutReservation.annulee)
        r_noshow = Reservation(nom_occupant="RES NoShow", statut=StatutReservation.no_show)
        session.add_all(
            [r_arr_np, r_dep_impaye, r_dep_passe, r_arr_passee, r_option_proche, r_option_loin, r_annulee, r_noshow]
        )
        session.flush()

        sejours_alertes = [
            Sejour(
                reservation_id=r_arr_np.id,
                chambre_id=ch1.id,
                date_debut=jour,
                date_fin=jour + timedelta(days=1),
            ),
            Sejour(
                reservation_id=r_dep_impaye.id,
                chambre_id=ch2.id,
                date_debut=jour - timedelta(days=1),
                date_fin=jour,
                prix_nuit_centimes=8000,
                arrive=True,
            ),
            Sejour(
                reservation_id=r_dep_passe.id,
                chambre_id=ch3.id,
                date_debut=jour - timedelta(days=3),
                date_fin=jour - timedelta(days=1),
            ),
            Sejour(
                reservation_id=r_arr_passee.id,
                chambre_id=ch4.id,
                date_debut=jour - timedelta(days=1),
                date_fin=jour + timedelta(days=2),
                arrive=False,
            ),
            Sejour(
                reservation_id=r_option_proche.id,
                chambre_id=ch5.id,
                date_debut=jour + timedelta(days=3),
                date_fin=jour + timedelta(days=5),
            ),
            Sejour(
                reservation_id=r_option_loin.id,
                chambre_id=ch6.id,
                date_debut=jour + timedelta(days=12),
                date_fin=jour + timedelta(days=14),
            ),
            Sejour(
                reservation_id=r_annulee.id,
                chambre_id=ch1.id,
                date_debut=jour,
                date_fin=jour + timedelta(days=1),
            ),
            Sejour(
                reservation_id=r_noshow.id,
                chambre_id=ch2.id,
                date_debut=jour - timedelta(days=1),
                date_fin=jour + timedelta(days=1),
            ),
        ]
        session.add_all(sejours_alertes)
        session.flush()
        for sejour in sejours_alertes:
            synchroniser_taxes_sejour_en_session(session, sejour, nouveau=True)
        session.commit()

    donnees = charger_dashboard_exploitation(jour, aujourd_hui=jour)
    alertes = donnees["alertes"]

    assert [i["client"] for i in alertes["arrivees_chambre_non_prete"]] == ["ARR Non Prête"]
    assert alertes["arrivees_chambre_non_prete"][0]["chambres_non_pretes"] == "101"
    assert [i["client"] for i in alertes["departs_impayes"]] == ["DEP Impayé"]
    assert alertes["departs_impayes"][0]["solde_centimes"] == 8200
    assert [i["client"] for i in alertes["departs_sans_facture"]] == ["DEP Impayé"]
    assert [i["client"] for i in alertes["departs_passes_non_clotures"]] == ["DEP Oublié"]
    assert [i["client"] for i in alertes["arrivees_passees_non_cochees"]] == ["ARR Oubliée"]
    assert [i["client"] for i in alertes["options_a_confirmer"]] == ["OPT Proche"]
    assert donnees["indicateurs"]["nb_alertes_critiques"] == 3
    assert donnees["indicateurs"]["nb_alertes_attention"] == 3
    assert donnees["indicateurs"]["nb_alertes_total"] == 6


def test_dashboard_exploitation_menage_prestations_dispos_caisse_activite_wubook(base, monkeypatch) -> None:
    jour = date(2026, 12, 8)
    lendemain = jour + timedelta(days=1)
    with Session(base) as session:
        user = register_user(session, "rec@hotel.fr", "Camille", "mdp-rec")
        t_double = TypeChambre(libelle="Double", prix_defaut=110.0)
        t_suite = TypeChambre(libelle="Suite", prix_defaut=180.0)
        session.add_all([t_double, t_suite])
        session.flush()

        # RDC : 001 (enchaînement), 002 (bloquée) ; Étage 1 : 101 (recouche), 102 (départ), 103 (arrivée)
        c_001 = Chambre(nom="001", position=1, etage=0, etat=EtatChambre.non_pret, type_chambre_id=t_double.id)
        c_002 = Chambre(nom="002", position=2, etage=0, etat=EtatChambre.pret, type_chambre_id=t_double.id)
        c_101 = Chambre(nom="101", position=3, etage=1, etat=EtatChambre.pret, type_chambre_id=t_suite.id)
        c_102 = Chambre(nom="102", position=4, etage=1, etat=EtatChambre.non_pret, type_chambre_id=t_double.id)
        c_103 = Chambre(nom="103", position=5, etage=1, etat=EtatChambre.pret, type_chambre_id=t_suite.id)
        session.add_all([c_001, c_002, c_101, c_102, c_103])
        session.flush()

        r_dep = Reservation(nom_occupant="Sortant", statut=StatutReservation.parti, heure_check_out="09:00")
        r_arr = Reservation(nom_occupant="Entrant", heure_check_in="15:00")
        r_rec = Reservation(nom_occupant="Recouche", statut=StatutReservation.en_cours)
        r_dep2 = Reservation(nom_occupant="Sortant 2")
        r_arr2 = Reservation(nom_occupant="Entrant 2")
        session.add_all([r_dep, r_arr, r_rec, r_dep2, r_arr2])
        session.flush()

        session.add_all(
            [
                Sejour(
                    reservation_id=r_dep.id,
                    chambre_id=c_001.id,
                    date_debut=jour - timedelta(days=1),
                    date_fin=jour,
                ),
                Sejour(
                    reservation_id=r_arr.id,
                    chambre_id=c_001.id,
                    date_debut=jour,
                    date_fin=jour + timedelta(days=2),
                ),
                Sejour(
                    reservation_id=r_rec.id,
                    chambre_id=c_101.id,
                    date_debut=jour - timedelta(days=1),
                    date_fin=jour + timedelta(days=2),
                ),
                Sejour(
                    reservation_id=r_dep2.id,
                    chambre_id=c_102.id,
                    date_debut=jour - timedelta(days=2),
                    date_fin=jour,
                ),
                Sejour(
                    reservation_id=r_arr2.id,
                    chambre_id=c_103.id,
                    date_debut=jour,
                    date_fin=jour + timedelta(days=1),
                ),
            ]
        )
        session.flush()

        # Prestations récurrentes : Petit-Déjeuner pour r_arr (jour + lendemain) et r_rec (jour)
        pdj_arr = Consommation(
            reservation_id=r_arr.id,
            chambre_id=c_001.id,
            libelle="Petit-Déjeuner",
            quantite=4,
            quantite_par_jour=2,
            prix_unitaire_centimes=1200,
        )
        pdj_arr.dates = [ConsommationDate(date=jour), ConsommationDate(date=lendemain)]
        pdj_rec = Consommation(
            reservation_id=r_rec.id,
            chambre_id=c_101.id,
            libelle="Petit-Déjeuner",
            quantite=1,
            quantite_par_jour=1,
            prix_unitaire_centimes=1200,
        )
        pdj_rec.dates = [ConsommationDate(date=jour)]
        session.add_all([pdj_arr, pdj_rec])

        # Règlements en heure locale (un aujourd'hui, un hier)
        session.add_all(
            [
                Reglement(
                    reservation_id=r_dep.id,
                    mode=ModeReglement.carte,
                    montant_centimes=10000,
                    date=_utc_depuis_local(jour, 10, 15),
                ),
                Reglement(
                    reservation_id=r_rec.id,
                    mode=ModeReglement.especes,
                    montant_centimes=2500,
                    date=_utc_depuis_local(jour, 23, 30),
                ),
                Reglement(
                    reservation_id=r_dep.id,
                    mode=ModeReglement.carte,
                    montant_centimes=9999,
                    date=_utc_depuis_local(jour - timedelta(days=1), 22, 0),
                ),
            ]
        )
        # Facture émise ce jour
        session.add(
            Facture(
                reservation_id=r_dep.id,
                numero=101,
                cle_idempotence="f-101",
                courante=True,
                date_emission=jour,
                date_echeance=jour,
                nom_facture="Facture 101",
                destinataire_type=TypeDestinataire.particulier,
                destinataire_nom="Sortant",
                destinataire_adresse="1 rue",
                hotel_taux_hebergement_pour_mille=100,
                hotel_delai_paiement_jours=0,
                taxe_sejour_centimes=200,
                total_ht_centimes=5000,
                total_tva_centimes=500,
                total_prestations_ttc_centimes=5500,
                total_a_payer_centimes=5700,
                montant_regle_centimes=5700,
                solde_centimes=0,
            )
        )
        # Activité récente
        session.add(
            Historique(
                reservation_id=r_arr.id,
                user_id=user.id,
                description="Check-in préparé",
                date=datetime.now(UTC),
            )
        )
        session.commit()
        c_002_id = c_002.id

    creer_evenement(
        date_debut=jour,
        date_fin=jour + timedelta(days=1),
        importance=ImportanceEvenement.bloquant,
        note="Peinture",
        bloquer_reservations=True,
        chambres_ids=[c_002_id],
    )

    # Remplir le cache WuBook puis bloquer tout accès réseau ultérieur
    vider_cache_reservations_internet()
    payload_wb = {
        "reservation_code": 7701,
        "status": 1,
        "was_modified": 0,
        "modified_reservations": [],
        "amount": 110.0,
        "date_received_time": "08/12/2026 09:00:00",
        "date_arrival": jour.strftime("%d/%m/%Y"),
        "date_departure": (jour + timedelta(days=1)).strftime("%d/%m/%Y"),
        "id_channel": 2,
        "customer_name": "Web",
        "customer_surname": "Client",
        "booked_rooms": [
            {
                "room_id": 329039,
                "roomdays": [{"day": jour.strftime("%d/%m/%Y"), "price": 110.0, "rate_id": 0}],
            }
        ],
    }
    enregistrer_config_wubook_hotel(lcode="123", token="tok", sync_auto=True)
    monkeypatch.setattr(
        FetchingReservations,
        "fetch_bookings",
        lambda *_a, **_kw: DatedBatch(reservations=(_reservation("fetch_bookings", payload_wb),)),
    )
    monkeypatch.setenv("APP_ENV", "prod")
    monkeypatch.setenv("WUBOOK_SYNC_AUTO", "1")
    telecharger_reservations_wubook(aujourd_hui=jour, horizon_jours=5)
    reinitialiser_etat_sync_disponibilites()
    signaler_modification_disponibilites(jour, jour + timedelta(days=2), aujourd_hui=jour)

    def interdire_reseau(*_a, **_kw):
        raise AssertionError("Aucun appel réseau WuBook ne doit être exécuté par le dashboard")

    monkeypatch.setattr(FetchingReservations, "__init__", interdire_reseau)

    donnees = charger_dashboard_exploitation(jour, aujourd_hui=jour)

    # Ménage par étage
    menage = donnees["menage"]
    assert [e["libelle"] for e in menage["etages"]] == ["RDC", "Étage 1"]
    rdc = {c["nom"]: c for c in menage["etages"][0]["chambres"]}
    assert rdc["001"]["categorie"] == "enchainement"
    assert rdc["001"]["heure_check_in"] == "15:00"
    assert rdc["001"]["depart_fait"] is True
    assert rdc["002"]["categorie"] == "bloquee"
    et1 = {c["nom"]: c for c in menage["etages"][1]["chambres"]}
    assert et1["101"]["categorie"] == "recouche"
    assert et1["102"]["categorie"] == "depart"
    assert et1["103"]["categorie"] == "arrivee"

    # Prestations jour & lendemain
    [pdj_j] = donnees["prestations"]["jour"]
    assert pdj_j["libelle"] == "Petit-Déjeuner"
    assert pdj_j["total"] == 3
    assert [(d["chambre"], d["quantite"]) for d in pdj_j["details"]] == [("001", 2), ("101", 1)]
    [pdj_l] = donnees["prestations"]["lendemain"]
    assert pdj_l["total"] == 2

    # Dispos par type & prévision 7j
    dispos_types = {d["libelle"]: d for d in donnees["disponibilites"]["ce_soir_par_type"]}
    assert dispos_types["Double"]["libres"] == 1  # 102 libre ce soir ; 001 occupée ; 002 bloquée
    assert dispos_types["Double"]["total"] == 3
    assert dispos_types["Double"]["prix_defaut_centimes"] == 11000
    assert dispos_types["Suite"]["libres"] == 0
    assert len(donnees["disponibilites"]["prevision_7j"]) == 7

    # Caisse & activité
    caisse = donnees["caisse"]
    assert caisse["total_encaisse_centimes"] == 12500
    assert caisse["nb_reglements"] == 2
    assert {m["code"]: m["montant_centimes"] for m in caisse["par_mode"]} == {"carte": 10000, "especes": 2500}
    assert caisse["factures_emises_nb"] == 1
    assert caisse["factures_emises_centimes"] == 5700
    assert donnees["activite"][0]["auteur"] == "Camille"
    assert donnees["activite"][0]["description"] == "Check-in préparé"

    # WuBook cache local
    assert donnees["wubook"]["nb_total"] == 1
    assert donnees["wubook"]["nb_nouvelles"] == 1
    assert donnees["wubook"]["nb_jours_en_attente"] >= 1


def test_dashboard_pilotage_kpis_prorata_canaux_types_et_pickup(base) -> None:
    aujourd_hui = date(2026, 12, 10)
    with Session(base) as session:
        t_double = TypeChambre(libelle="Double")
        t_suite = TypeChambre(libelle="Suite")
        session.add_all([t_double, t_suite])
        session.flush()
        ch1 = Chambre(nom="101", position=1, type_chambre_id=t_double.id)
        ch2 = Chambre(nom="102", position=2, type_chambre_id=t_suite.id)
        session.add_all([ch1, ch2])
        session.flush()

        # Séjour à cheval sur novembre / décembre (30 nov -> 3 déc : 1 nuit en nov, 2 nuits en déc)
        # Prix nuit 100 €, 2 adultes
        r_cheval = Reservation(
            nom_occupant="Cheval",
            partenaire="Direct",
            date_creation=_utc_depuis_local(aujourd_hui, 9, 0),
        )
        # Séjour en décembre avec montant_total_centimes fixe = 30000 sur 3 nuits (100 €/nuit), du 5 au 8 déc
        r_suite = Reservation(
            nom_occupant="Suite Client",
            partenaire="Booking.com",
            date_creation=_utc_depuis_local(aujourd_hui - timedelta(days=3), 12, 0),
        )
        # Réservation annulée créée récemment -> exclue du pick-up, comptée dans annulations 7j
        r_annul = Reservation(
            nom_occupant="Annulée",
            partenaire="Booking.com",
            statut=StatutReservation.annulee,
            date_creation=_utc_depuis_local(aujourd_hui - timedelta(days=1), 8, 0),
        )
        session.add_all([r_cheval, r_suite, r_annul])
        session.flush()

        sejours_pilotage = [
            Sejour(
                reservation_id=r_cheval.id,
                chambre_id=ch1.id,
                type_chambre_id=t_double.id,
                date_debut=date(2026, 11, 30),
                date_fin=date(2026, 12, 3),
                adultes=2,
                prix_nuit_centimes=10000,
            ),
            Sejour(
                reservation_id=r_suite.id,
                chambre_id=ch2.id,
                type_chambre_id=t_suite.id,
                date_debut=date(2026, 12, 5),
                date_fin=date(2026, 12, 8),
                adultes=1,
                prix_nuit_centimes=0,
                montant_total_centimes=30000,
            ),
            Sejour(
                reservation_id=r_annul.id,
                chambre_id=ch1.id,
                type_chambre_id=t_double.id,
                date_debut=date(2026, 12, 12),
                date_fin=date(2026, 12, 14),
                adultes=1,
                prix_nuit_centimes=10000,
            ),
        ]
        session.add_all(sejours_pilotage)
        session.flush()
        for sejour in sejours_pilotage:
            synchroniser_taxes_sejour_en_session(session, sejour, nouveau=True)
        # Consommations : 1 récurrente avec 2 dates en décembre + 1 ponctuelle en décembre
        conso_rec = Consommation(
            reservation_id=r_suite.id,
            chambre_id=ch2.id,
            libelle="Petit-Déjeuner",
            quantite=2,
            quantite_par_jour=1,
            prix_unitaire_centimes=1500,
        )
        conso_rec.dates = [ConsommationDate(date=date(2026, 12, 5)), ConsommationDate(date=date(2026, 12, 6))]
        conso_ponct = Consommation(
            reservation_id=r_cheval.id,
            libelle="Boisson",
            quantite=2,
            prix_unitaire_centimes=500,
            date=_utc_depuis_local(date(2026, 12, 2), 19, 0),
        )
        session.add_all([conso_rec, conso_ponct])
        session.add(
            Reglement(
                reservation_id=r_suite.id,
                mode=ModeReglement.ota,
                montant_centimes=33000,
                date=_utc_depuis_local(date(2026, 12, 5), 14, 0),
            )
        )
        session.add(
            Historique(
                reservation_id=r_annul.id,
                description="Réservation annulée",
                date=_utc_depuis_local(aujourd_hui - timedelta(days=2), 16, 0),
            )
        )
        session.commit()
        ch2_id = ch2.id

    # Bloquer ch2 le 20 et 21 décembre -> 2 nuits bloquées en décembre (62 - 2 = 60 vendables)
    creer_evenement(
        date_debut=date(2026, 12, 20),
        date_fin=date(2026, 12, 21),
        importance=ImportanceEvenement.bloquant,
        note="Maintenance",
        bloquer_reservations=True,
        chambres_ids=[ch2_id],
    )

    donnees = charger_dashboard_pilotage("mois_en_cours", aujourd_hui=aujourd_hui)
    ind = donnees["indicateurs"]

    assert donnees["debut"] == date(2026, 12, 1)
    assert donnees["fin_incluse"] == date(2026, 12, 31)
    assert ind["nuits_bloquees"] == 2
    assert ind["nuits_vendables"] == 60
    assert ind["nuits_occupees"] == 5
    assert ind["nuits_vendues"] == 5
    assert ind["taux_occupation"] == 8.3
    # Décembre : r_cheval (2*10000 = 20000) + r_suite (3*10000 = 30000) = 50000
    assert ind["ca_hebergement_centimes"] == 50000
    assert ind["ca_consommations_centimes"] == 4000
    # Taxe séjour : r_cheval (2 ad * 2 nuits * 200 = 800) + r_suite (1 ad * 3 nuits * 200 = 600) = 1400
    assert ind["ca_taxe_sejour_centimes"] == 1400
    assert ind["ca_total_centimes"] == 55400
    assert ind["adr_centimes"] == 10000
    assert ind["revpar_centimes"] == round(50000 / 60)
    # Novembre (période précédente) : 1 nuit à 10000 + 400 taxe = 10400, ADR = 10000
    assert ind["deltas"]["adr_centimes"] == 0
    assert ind["deltas"]["ca_total_centimes"] == 55400 - 10400

    # Canaux
    canaux = {c["canal"]: c for c in donnees["par_canal"]}
    assert canaux["Booking.com"]["nuits"] == 3
    assert canaux["Booking.com"]["ca_hebergement_centimes"] == 30000
    assert canaux["Direct"]["nuits"] == 2
    assert canaux["Direct"]["ca_hebergement_centimes"] == 20000

    # Types
    types = {t["type_chambre"]: t for t in donnees["par_type"]}
    assert types["Double"]["nuits_vendables"] == 31
    assert types["Double"]["nuits_vendues"] == 2
    assert types["Suite"]["nuits_vendables"] == 29
    assert types["Suite"]["nuits_vendues"] == 3

    # Encaissements
    assert donnees["encaissements"]["total_centimes"] == 33000

    # Pick-up & annulations
    assert donnees["pickup"]["dernieres_24h"] == {"reservations": 1, "nuits": 3, "ca_hebergement_centimes": 30000}
    assert donnees["pickup"]["derniers_7j"] == {
        "reservations": 2,
        "nuits": 6,
        "ca_hebergement_centimes": 60000,
        "annulations": 1,
        "no_shows": 0,
    }

    # Série mensuelle sur année en cours
    annuel = charger_dashboard_pilotage("annee_en_cours", aujourd_hui=aujourd_hui)
    assert len(annuel["serie"]) == 12
    assert annuel["serie"][10]["label"] == "Nov"
    assert annuel["serie"][10]["ca_hebergement_centimes"] == 10000
    assert annuel["serie"][11]["label"] == "Déc"
    assert annuel["serie"][11]["ca_hebergement_centimes"] == 50000


def test_dashboard_avoir_et_factures_multiples(base) -> None:
    jour = date(2026, 12, 15)
    with Session(base) as session:
        ch1 = Chambre(nom="201", position=1, etat=EtatChambre.pret)
        ch2 = Chambre(nom="202", position=2, etat=EtatChambre.pret)
        session.add_all([ch1, ch2])
        session.flush()

        # Départ 1 : facture annulée par un avoir -> facture_emise doit repasser à False
        r_annulee = Reservation(nom_occupant="Annulée Avoir", statut=StatutReservation.en_cours)
        # Départ 2 : deux factures distinctes actives sur la même réservation
        r_multi = Reservation(nom_occupant="Multi Factures", statut=StatutReservation.en_cours)
        session.add_all([r_annulee, r_multi])
        session.flush()

        session.add_all(
            [
                Sejour(
                    reservation_id=r_annulee.id,
                    chambre_id=ch1.id,
                    date_debut=jour - timedelta(days=1),
                    date_fin=jour,
                    prix_nuit_centimes=5000,
                ),
                Sejour(
                    reservation_id=r_multi.id,
                    chambre_id=ch2.id,
                    date_debut=jour - timedelta(days=1),
                    date_fin=jour,
                    prix_nuit_centimes=6500,
                ),
            ]
        )

        f1 = Facture(
            reservation_id=r_annulee.id,
            numero=201,
            cle_idempotence="d-201",
            courante=False,
            type_facture=TypeFacture.facture,
            date_emission=jour,
            date_echeance=jour,
            nom_facture="F201",
            destinataire_type=TypeDestinataire.particulier,
            destinataire_nom="Annulée Avoir",
            destinataire_adresse="",
            hotel_taux_hebergement_pour_mille=100,
            hotel_delai_paiement_jours=0,
            taxe_sejour_centimes=0,
            total_ht_centimes=4545,
            total_tva_centimes=455,
            total_prestations_ttc_centimes=5000,
            total_a_payer_centimes=5000,
            montant_regle_centimes=0,
            solde_centimes=5000,
        )
        session.add(f1)
        session.flush()

        avoir = Facture(
            reservation_id=r_annulee.id,
            numero=202,
            cle_idempotence="d-202",
            courante=True,
            type_facture=TypeFacture.avoir,
            annule_facture_id=f1.id,
            annule_facture_numero=201,
            annule_facture_date=jour,
            date_emission=jour,
            date_echeance=jour,
            nom_facture="A202",
            destinataire_type=TypeDestinataire.particulier,
            destinataire_nom="Annulée Avoir",
            destinataire_adresse="",
            hotel_taux_hebergement_pour_mille=100,
            hotel_delai_paiement_jours=0,
            taxe_sejour_centimes=0,
            total_ht_centimes=-4545,
            total_tva_centimes=-455,
            total_prestations_ttc_centimes=-5000,
            total_a_payer_centimes=-5000,
            montant_regle_centimes=0,
            solde_centimes=-5000,
        )
        f_multi_1 = Facture(
            reservation_id=r_multi.id,
            numero=203,
            cle_idempotence="d-203",
            courante=True,
            type_facture=TypeFacture.facture,
            date_emission=jour,
            date_echeance=jour,
            nom_facture="F203",
            destinataire_type=TypeDestinataire.particulier,
            destinataire_nom="Multi Factures",
            destinataire_adresse="",
            hotel_taux_hebergement_pour_mille=100,
            hotel_delai_paiement_jours=0,
            taxe_sejour_centimes=0,
            total_ht_centimes=3636,
            total_tva_centimes=364,
            total_prestations_ttc_centimes=4000,
            total_a_payer_centimes=4000,
            montant_regle_centimes=0,
            solde_centimes=4000,
        )
        f_multi_2 = Facture(
            reservation_id=r_multi.id,
            numero=204,
            cle_idempotence="d-204",
            courante=True,
            type_facture=TypeFacture.facture,
            date_emission=jour,
            date_echeance=jour,
            nom_facture="F204",
            destinataire_type=TypeDestinataire.particulier,
            destinataire_nom="Multi Factures",
            destinataire_adresse="",
            hotel_taux_hebergement_pour_mille=100,
            hotel_delai_paiement_jours=0,
            taxe_sejour_centimes=0,
            total_ht_centimes=2273,
            total_tva_centimes=227,
            total_prestations_ttc_centimes=2500,
            total_a_payer_centimes=2500,
            montant_regle_centimes=0,
            solde_centimes=2500,
        )
        session.add_all([avoir, f_multi_1, f_multi_2])
        session.commit()

    exp = charger_dashboard_exploitation(jour, aujourd_hui=jour)
    departs = {d["client"]: d for d in exp["mouvements"]["departs"]}
    assert departs["Annulée Avoir"]["facture_emise"] is False
    assert departs["Multi Factures"]["facture_emise"] is True
    assert [a["client"] for a in exp["alertes"]["departs_sans_facture"]] == ["Annulée Avoir"]
    # 5000 (F1) - 5000 (avoir) + 4000 (F2) + 2500 (F3) = 6500
    assert exp["caisse"]["factures_emises_centimes"] == 6500

    pil = charger_dashboard_pilotage("mois_en_cours", aujourd_hui=jour)
    assert pil["encaissements"]["factures_emises_centimes"] == 6500


def test_dashboard_exclut_no_show_et_compte_no_shows_7j(base) -> None:
    from ma_receptionniste.saisie import (
        ajouter_sejour,
        creer_chambre,
        creer_client,
        creer_reservation,
        declarer_no_show,
    )

    aujourd_hui = date.today()
    hier = aujourd_hui - timedelta(days=1)
    ch1 = creer_chambre("601", 1)
    ch2 = creer_chambre("602", 2)

    r_active = creer_reservation(creer_client("Active"))
    ajouter_sejour(r_active, ch1, aujourd_hui, aujourd_hui + timedelta(days=2), prix_nuit_centimes=10000)

    r_ns = creer_reservation(creer_client("Client NoShow"))
    ajouter_sejour(r_ns, ch2, hier, aujourd_hui + timedelta(days=1), prix_nuit_centimes=12000)
    declarer_no_show(r_ns, motif="Non présenté")

    exp = charger_dashboard_exploitation(aujourd_hui, aujourd_hui=aujourd_hui)
    assert [m["client"] for m in exp["mouvements"]["tous"]] == ["Active"]
    assert exp["alertes"]["arrivees_passees_non_cochees"] == []
    assert exp["indicateurs"]["chambres_occupees"] == 1

    pil = charger_dashboard_pilotage("7_derniers_jours", aujourd_hui=aujourd_hui)
    assert pil["indicateurs"]["nuits_vendues"] == 1
    assert pil["pickup"]["derniers_7j"]["no_shows"] == 1
    assert pil["pickup"]["derniers_7j"]["annulations"] == 0


def test_dashboard_checkout_groupe_sejours_j2_soldes(base) -> None:
    from ma_receptionniste.saisie import cloturer_sejours_j2_soldes

    aujourd_hui = date(2026, 12, 19)
    with Session(base) as session:
        user = register_user(session, "j2@hotel-panorama.fr", "Camille", "mdp-j2")
        ch1 = Chambre(nom="101", position=1, etat=EtatChambre.pret)
        ch2 = Chambre(nom="102", position=2, etat=EtatChambre.pret)
        ch3 = Chambre(nom="103", position=3, etat=EtatChambre.pret)
        ch4 = Chambre(nom="104", position=4, etat=EtatChambre.pret)
        ch5 = Chambre(nom="105", position=5, etat=EtatChambre.pret)
        ch6 = Chambre(nom="106", position=6, etat=EtatChambre.pret)
        ch7 = Chambre(nom="107", position=7, etat=EtatChambre.pret)
        ch8 = Chambre(nom="108", position=8, etat=EtatChambre.pret)
        session.add_all([ch1, ch2, ch3, ch4, ch5, ch6, ch7, ch8])
        session.flush()

        r_j2_solde = Reservation(nom_occupant="J2 En Cours Soldé", statut=StatutReservation.en_cours)
        r_j5_confirme = Reservation(nom_occupant="J5 Confirmé Soldé", statut=StatutReservation.confirmee)
        r_j1_solde = Reservation(nom_occupant="J1 Soldé", statut=StatutReservation.en_cours)
        r_j2_impaye = Reservation(nom_occupant="J2 Impayé", statut=StatutReservation.en_cours)
        r_j2_trop = Reservation(nom_occupant="J2 Trop Perçu", statut=StatutReservation.en_cours)
        r_multi = Reservation(nom_occupant="Multi Séjours", statut=StatutReservation.en_cours)
        r_j31 = Reservation(nom_occupant="J31 Ancien Soldé", statut=StatutReservation.en_cours)
        session.add_all([r_j2_solde, r_j5_confirme, r_j1_solde, r_j2_impaye, r_j2_trop, r_multi, r_j31])
        session.flush()

        s_j2_solde = Sejour(
            reservation_id=r_j2_solde.id,
            chambre_id=ch1.id,
            date_debut=aujourd_hui - timedelta(days=3),
            date_fin=aujourd_hui - timedelta(days=2),
            adultes=1,
            prix_nuit_centimes=8000,
        )
        s_j5_confirme = Sejour(
            reservation_id=r_j5_confirme.id,
            chambre_id=ch2.id,
            date_debut=aujourd_hui - timedelta(days=6),
            date_fin=aujourd_hui - timedelta(days=5),
            adultes=1,
            prix_nuit_centimes=7000,
        )
        s_j1_solde = Sejour(
            reservation_id=r_j1_solde.id,
            chambre_id=ch3.id,
            date_debut=aujourd_hui - timedelta(days=2),
            date_fin=aujourd_hui - timedelta(days=1),
            adultes=1,
            prix_nuit_centimes=6000,
        )
        s_j2_impaye = Sejour(
            reservation_id=r_j2_impaye.id,
            chambre_id=ch4.id,
            date_debut=aujourd_hui - timedelta(days=3),
            date_fin=aujourd_hui - timedelta(days=2),
            adultes=1,
            prix_nuit_centimes=9000,
        )
        s_j2_trop = Sejour(
            reservation_id=r_j2_trop.id,
            chambre_id=ch5.id,
            date_debut=aujourd_hui - timedelta(days=3),
            date_fin=aujourd_hui - timedelta(days=2),
            adultes=1,
            prix_nuit_centimes=5000,
        )
        s_multi_fini = Sejour(
            reservation_id=r_multi.id,
            chambre_id=ch6.id,
            date_debut=aujourd_hui - timedelta(days=4),
            date_fin=aujourd_hui - timedelta(days=3),
            adultes=1,
            prix_nuit_centimes=5000,
        )
        s_multi_suite = Sejour(
            reservation_id=r_multi.id,
            chambre_id=ch7.id,
            date_debut=aujourd_hui - timedelta(days=2),
            date_fin=aujourd_hui - timedelta(days=1),
            adultes=1,
            prix_nuit_centimes=5000,
        )
        s_j31 = Sejour(
            reservation_id=r_j31.id,
            chambre_id=ch8.id,
            date_debut=aujourd_hui - timedelta(days=32),
            date_fin=aujourd_hui - timedelta(days=31),
            adultes=1,
            prix_nuit_centimes=4000,
        )
        sejours = [s_j2_solde, s_j5_confirme, s_j1_solde, s_j2_impaye, s_j2_trop, s_multi_fini, s_multi_suite, s_j31]
        session.add_all(sejours)
        session.flush()
        for sejour in sejours:
            synchroniser_taxes_sejour_en_session(session, sejour, nouveau=True)

        # Consommation sur r_j2_solde -> total = 8000 (nuit) + 200 (taxe) + 1200 (PDJ) = 9400
        session.add(
            Consommation(
                reservation_id=r_j2_solde.id,
                chambre_id=ch1.id,
                libelle="Petit-Déjeuner",
                quantite=1,
                prix_unitaire_centimes=1200,
            )
        )
        session.add_all(
            [
                Reglement(reservation_id=r_j2_solde.id, mode=ModeReglement.carte, montant_centimes=9400),
                Reglement(reservation_id=r_j5_confirme.id, mode=ModeReglement.carte, montant_centimes=7200),
                Reglement(reservation_id=r_j1_solde.id, mode=ModeReglement.carte, montant_centimes=6200),
                Reglement(reservation_id=r_j2_impaye.id, mode=ModeReglement.carte, montant_centimes=5000),
                Reglement(reservation_id=r_j2_trop.id, mode=ModeReglement.carte, montant_centimes=6000),
                Reglement(reservation_id=r_multi.id, mode=ModeReglement.carte, montant_centimes=10400),
                Reglement(reservation_id=r_j31.id, mode=ModeReglement.carte, montant_centimes=4200),
            ]
        )
        session.commit()
        user_id = user.id
        ids = {
            "j2_solde": r_j2_solde.id,
            "j5_confirme": r_j5_confirme.id,
            "j1_solde": r_j1_solde.id,
            "j2_impaye": r_j2_impaye.id,
            "j2_trop": r_j2_trop.id,
            "multi": r_multi.id,
            "j31": r_j31.id,
        }

    exp = charger_dashboard_exploitation(aujourd_hui, aujourd_hui=aujourd_hui)
    par_client = {item["client"]: item for item in exp["alertes"]["departs_passes_non_clotures"]}
    assert set(par_client) == {
        "J2 En Cours Soldé",
        "J5 Confirmé Soldé",
        "J1 Soldé",
        "J2 Impayé",
        "J2 Trop Perçu",
        "Multi Séjours",
    }
    assert par_client["J2 En Cours Soldé"]["eligible_checkout_j2"] is True
    assert par_client["J2 En Cours Soldé"]["solde_centimes"] == 0
    assert par_client["J5 Confirmé Soldé"]["eligible_checkout_j2"] is True
    assert par_client["J5 Confirmé Soldé"]["solde_centimes"] == 0
    assert par_client["J1 Soldé"]["eligible_checkout_j2"] is False
    assert par_client["J2 Impayé"]["eligible_checkout_j2"] is False
    assert par_client["J2 Impayé"]["solde_centimes"] == 4200
    assert par_client["J2 Trop Perçu"]["eligible_checkout_j2"] is False
    assert par_client["J2 Trop Perçu"]["solde_centimes"] == -800
    assert par_client["Multi Séjours"]["eligible_checkout_j2"] is False

    # Re-vérification serveur : une consommation ajoutée juste avant l'appel empêche la clôture de r_j5_confirme
    with Session(base) as session:
        conso_tardive = Consommation(
            reservation_id=ids["j5_confirme"],
            libelle="Boisson tardive",
            quantite=1,
            prix_unitaire_centimes=500,
        )
        session.add(conso_tardive)
        session.commit()
        conso_tardive_id = conso_tardive.id

    clotures_1 = cloturer_sejours_j2_soldes(
        user_id,
        aujourd_hui=aujourd_hui,
        reservation_ids=[ids["j2_solde"], ids["j5_confirme"], ids["j1_solde"], ids["j2_impaye"]],
    )
    assert clotures_1 == [ids["j2_solde"]]

    # Retirer la consommation tardive puis relancer sans filtre reservation_ids -> clôture r_j5_confirme
    with Session(base) as session:
        session.delete(session.get(Consommation, conso_tardive_id))
        session.commit()

    clotures_2 = cloturer_sejours_j2_soldes(user_id, aujourd_hui=aujourd_hui)
    assert clotures_2 == [ids["j5_confirme"]]

    # Idempotence : plus aucune réservation éligible
    assert cloturer_sejours_j2_soldes(user_id, aujourd_hui=aujourd_hui) == []

    with Session(base) as session:
        assert session.get(Reservation, ids["j2_solde"]).statut == StatutReservation.parti
        assert session.get(Reservation, ids["j5_confirme"]).statut == StatutReservation.parti
        assert session.get(Reservation, ids["j1_solde"]).statut == StatutReservation.en_cours
        assert session.get(Reservation, ids["j2_impaye"]).statut == StatutReservation.en_cours
        assert session.get(Reservation, ids["j2_trop"]).statut == StatutReservation.en_cours
        assert session.get(Reservation, ids["multi"]).statut == StatutReservation.en_cours
        assert session.get(Reservation, ids["j31"]).statut == StatutReservation.en_cours
        historique = session.query(Historique).filter(Historique.reservation_id == ids["j2_solde"]).all()
        assert any(h.user_id == user_id and "Statut" in h.description for h in historique)
