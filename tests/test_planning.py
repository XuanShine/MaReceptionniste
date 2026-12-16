"""Le planning compte les nuits, pas les matins de départ, et ignore les réservations annulées."""

from datetime import date, timedelta

import pytest
from sqlalchemy import event
from sqlmodel import Session, select

from ma_receptionniste.consommation_recurrente import definir_dates
from ma_receptionniste.consultations import (
    JOURS_APRES_INITIAL_RAPIDE,
    JOURS_AVANT_INITIAL_RAPIDE,
    calculer_fenetre_rapide,
    charger_planning_grille,
    charger_planning_initial,
    nom_planning,
    nuits_entre,
    planning,
    repartir_sous_lignes,
)
from ma_receptionniste.db import engine, get_session
from ma_receptionniste.facturation import TAXE_SEJOUR_CENTIMES
from ma_receptionniste.models import (
    Chambre,
    ChambreVirtuelle,
    Client,
    Consommation,
    ConsommationDate,
    Facture,
    ModeReglement,
    OccupationChambre,
    Produit,
    Reglement,
    Reservation,
    Sejour,
    SejourTaxeSejour,
    StatutCollecteTaxe,
    StatutReservation,
    TaxeSejour,
    TypeChambre,
    TypeDestinataire,
    TypeFacture,
)
from ma_receptionniste.taxes_sejour import NOM_TAXE_DEFAUT, synchroniser_taxes_sejour_en_session

NUIT_10 = date(2026, 10, 10)
NUIT_11 = date(2026, 10, 11)
DEPART_12 = date(2026, 10, 12)


@pytest.fixture
def session(base):
    with get_session() as session:
        yield session


def test_planning_compte_les_nuits_et_ignore_les_annulees(session: Session) -> None:
    # Du 10 au 12 : nuits du 10 et du 11. Le 12 est le matin du départ.
    client = Client(nom="Dupont")
    chambre = Chambre(nom="101", position=1)
    autre = Chambre(nom="102", position=2)
    session.add(client)
    session.add(chambre)
    session.add(autre)
    session.commit()

    confirmee = Reservation(client_id=client.id)
    annulee = Reservation(client_id=client.id, statut=StatutReservation.annulee)
    session.add(confirmee)
    session.add(annulee)
    session.commit()
    session.add(Sejour(reservation_id=confirmee.id, chambre_id=chambre.id, date_debut=NUIT_10, date_fin=DEPART_12))
    session.add(
        Sejour(
            reservation_id=annulee.id,
            chambre_id=autre.id,
            date_debut=NUIT_10,
            date_fin=DEPART_12,
            nom_client="Ne pas afficher",
        )
    )
    session.commit()

    data = planning(session, NUIT_10, date(2026, 10, 13))

    assert [chambre["nom"] for chambre in data["chambres"]] == ["101", "102"]
    assert len(data["sejours"]) == 1
    sejour = data["sejours"][0]
    assert sejour["nom"] == "Dupont"
    assert sejour["nuits"] == [NUIT_10, NUIT_11]
    assert DEPART_12 not in sejour["nuits"]
    assert nuits_entre(NUIT_10, DEPART_12, NUIT_10, date(2026, 10, 13)) == [NUIT_10, NUIT_11]


def test_le_planning_affiche_l_occupant_plutot_que_le_compte(session: Session) -> None:
    client = Client(nom="CLIENT PASSAGE")
    chambre = Chambre(nom="406", position=1)
    session.add(client)
    session.add(chambre)
    session.commit()
    reservation = Reservation(client_id=client.id, nom_occupant="LE CLOEREC Benedicte")
    session.add(reservation)
    session.commit()
    session.add(Sejour(reservation_id=reservation.id, chambre_id=chambre.id, date_debut=NUIT_10, date_fin=DEPART_12))
    session.commit()

    data = planning(session, NUIT_10, date(2026, 10, 13))

    assert data["sejours"][0]["nom"] == "LE CLOEREC Benedicte"


@pytest.mark.parametrize("solde", [7600 + 3 * TAXE_SEJOUR_CENTIMES, 1, 0, -1])
def test_le_planning_tient_compte_du_solde_de_toute_la_reservation(session: Session, solde: int) -> None:
    if session.exec(select(TaxeSejour).where(TaxeSejour.nom == NOM_TAXE_DEFAUT)).first() is None:
        session.add(
            TaxeSejour(
                nom=NOM_TAXE_DEFAUT,
                prix_unitaire_centimes=TAXE_SEJOUR_CENTIMES,
                par_defaut=True,
                actif=True,
            )
        )
    chambre = Chambre(nom="101", position=1)
    reservation = Reservation(client=Client(nom="Dupont"))
    session.add_all([chambre, reservation])
    session.flush()
    s1 = Sejour(
        reservation_id=reservation.id,
        chambre_id=chambre.id,
        date_debut=NUIT_10,
        date_fin=NUIT_11,
        prix_nuit_centimes=3000,
        adultes=2,
    )
    s2 = Sejour(
        reservation_id=reservation.id,
        chambre_id=chambre.id,
        date_debut=NUIT_11,
        date_fin=DEPART_12,
        prix_nuit_centimes=4000,
    )
    session.add_all(
        [
            s1,
            s2,
            Consommation(reservation_id=reservation.id, libelle="Café", quantite=2, prix_unitaire_centimes=300),
        ]
    )
    session.flush()
    synchroniser_taxes_sejour_en_session(session, s1, nouveau=True)
    synchroniser_taxes_sejour_en_session(session, s2, nouveau=True)
    regle = 7600 + 3 * TAXE_SEJOUR_CENTIMES - solde
    if regle:
        session.add(Reglement(reservation_id=reservation.id, mode=ModeReglement.especes.value, montant_centimes=regle))
    session.commit()

    visibles = planning(session, NUIT_10, NUIT_11, aujourd_hui=NUIT_10)["sejours"]
    assert [sejour["reservation_reglee"] for sejour in visibles] == [solde <= 0]

    visibles = planning(session, NUIT_10, DEPART_12, aujourd_hui=NUIT_10)["sejours"]
    assert [sejour["reservation_reglee"] for sejour in visibles] == [solde <= 0, solde <= 0]


def test_le_nom_du_bloc_porte_le_symbole_du_statut() -> None:
    nom = "LE CLOEREC Benedicte"
    assert nom_planning(nom, StatutReservation.option_devis) == f"📄 {nom}"
    assert nom_planning(nom, StatutReservation.confirmee) == f"📁 {nom}"
    assert nom_planning(nom, StatutReservation.en_cours) == nom
    assert nom_planning(nom, StatutReservation.parti) == f"👋 {nom}"
    assert nom_planning(nom, StatutReservation.annulee) == nom
    assert nom_planning(nom, StatutReservation.annulee, arrive=True) == nom
    assert nom_planning(nom, StatutReservation.no_show) == nom
    assert nom_planning(nom, StatutReservation.no_show, arrive=True) == nom
    assert nom_planning(nom, StatutReservation.confirmee, arrive=True) == f"▶️ {nom}"
    assert nom_planning(nom, StatutReservation.en_cours, arrive=True) == f"▶️ {nom}"
    assert nom_planning(nom, StatutReservation.parti, arrive=True) == f"👋 {nom}"


def test_planning_expose_les_produits_recurrents_actifs_et_quantites_par_jour(session: Session) -> None:
    nuit_12 = DEPART_12
    depart_13 = date(2026, 10, 13)
    session.add_all(
        [
            Produit(nom="Petit-Déjeuner", prix_unitaire_centimes=1000, recurrent=True, actif=True),
            Produit(nom="Parking", prix_unitaire_centimes=1000, recurrent=True, actif=True),
            Produit(nom="Demi-pension", prix_unitaire_centimes=2500, recurrent=True, actif=False),
            Produit(nom="Café", prix_unitaire_centimes=300, recurrent=False, actif=True),
        ]
    )
    c101 = Chambre(nom="101", position=1)
    c102 = Chambre(nom="102", position=2)
    client = Client(nom="Dupont")
    session.add_all([c101, c102, client])
    session.flush()

    res_multi = Reservation(client_id=client.id)
    res_autre = Reservation(client_id=client.id)
    session.add_all([res_multi, res_autre])
    session.flush()

    s101 = Sejour(reservation_id=res_multi.id, chambre_id=c101.id, date_debut=NUIT_10, date_fin=depart_13)
    s102_multi = Sejour(reservation_id=res_multi.id, chambre_id=c102.id, date_debut=NUIT_10, date_fin=NUIT_11)
    s102_autre = Sejour(reservation_id=res_autre.id, chambre_id=c102.id, date_debut=NUIT_11, date_fin=depart_13)
    session.add_all([s101, s102_multi, s102_autre])
    session.flush()

    pdj_1 = Consommation(
        reservation_id=res_multi.id,
        chambre_id=c101.id,
        libelle="Petit-Déjeuner",
        quantite=4,
        quantite_par_jour=2,
        prix_unitaire_centimes=1000,
    )
    pdj_2 = Consommation(
        reservation_id=res_multi.id,
        chambre_id=c101.id,
        libelle="Petit-Déjeuner",
        quantite=1,
        quantite_par_jour=1,
        prix_unitaire_centimes=1000,
    )
    pdj_102 = Consommation(
        reservation_id=res_multi.id,
        chambre_id=c102.id,
        libelle="Petit-Déjeuner",
        quantite=1,
        quantite_par_jour=1,
        prix_unitaire_centimes=1000,
    )
    pkg_1 = Consommation(
        reservation_id=res_autre.id,
        chambre_id=c102.id,
        libelle="Parking",
        quantite=1,
        quantite_par_jour=1,
        prix_unitaire_centimes=1000,
    )
    pkg_2 = Consommation(
        reservation_id=res_autre.id,
        chambre_id=c102.id,
        libelle="Parking",
        quantite=2,
        quantite_par_jour=2,
        prix_unitaire_centimes=1000,
    )
    session.add_all([pdj_1, pdj_2, pdj_102, pkg_1, pkg_2])
    session.flush()

    definir_dates(pdj_1, {NUIT_10, nuit_12})
    definir_dates(pdj_2, {nuit_12})
    definir_dates(pdj_102, {NUIT_10})
    definir_dates(pkg_1, {NUIT_11})
    definir_dates(pkg_2, {nuit_12})
    session.commit()

    data = planning(session, NUIT_10, depart_13, aujourd_hui=NUIT_10)

    assert data["produits_recurrents"] == ["Parking", "Petit-Déjeuner"]
    par_id = {sejour["id"]: sejour["produits_recurrents"] for sejour in data["sejours"]}
    assert par_id[s101.id] == {"Petit-Déjeuner": {NUIT_10: 2, nuit_12: 3}}
    assert par_id[s102_multi.id] == {"Petit-Déjeuner": {NUIT_10: 1}}
    assert par_id[s102_autre.id] == {"Parking": {NUIT_11: 1, nuit_12: 2}}

    # Une fenêtre plus étroite ne conserve que les nuits visibles.
    data_partielle = planning(session, NUIT_10, DEPART_12, aujourd_hui=NUIT_10)
    par_id_partiel = {sejour["id"]: sejour["produits_recurrents"] for sejour in data_partielle["sejours"]}
    assert par_id_partiel[s101.id] == {"Petit-Déjeuner": {NUIT_10: 2}}
    assert par_id_partiel[s102_autre.id] == {"Parking": {NUIT_11: 1}}


def test_planning_expose_details_chambres_et_sejours_pour_infobulles(session: Session) -> None:
    type_double = TypeChambre(libelle="Double", description="Vue jardin", prix_defaut=110.0)
    type_suite = TypeChambre(libelle="Suite", prix_defaut=180.0)
    occupation = OccupationChambre(nombre_personnes=2, type_lits="1 lit double")
    session.add_all([type_double, type_suite, occupation])
    session.flush()

    virtuelle_z = ChambreVirtuelle(type_chambre_id=type_double.id, nom_raccourci="Z-V2", prix_defaut=100, prix_mini=60)
    virtuelle_a = ChambreVirtuelle(type_chambre_id=type_double.id, nom_raccourci="a-v1", prix_defaut=95, prix_mini=55)
    c101 = Chambre(
        nom="101",
        position=1,
        etage=2,
        type_chambre_id=type_double.id,
        occupation_chambre_id=occupation.id,
    )
    c102 = Chambre(nom="102", position=2, etage=0, type_chambre_id=type_suite.id)
    session.add_all([virtuelle_z, virtuelle_a, c101, c102])
    session.flush()
    c101.chambres_virtuelles.extend([virtuelle_z, virtuelle_a])

    client = Client(
        nom="Dupont Titulaire",
        telephone="0601020304",
        email="client@example.com",
        pays="France",
        notes="Client fidèle",
    )
    session.add(client)
    session.flush()

    reservation = Reservation(
        client_id=client.id,
        rcode=554433,
        partenaire="Booking.com",
        numero_reservation_partenaire="BK-1234",
        nom_occupant="Dupont Occupant",
        telephone_occupant="0699887766",
        heure_check_in="16:00",
        heure_check_out="11:00",
        notes="Lit bébé",
        notes_internes="Prévoir accueil",
        facturation="Société ABC",
    )
    session.add(reservation)
    session.flush()

    nuit_12 = DEPART_12
    depart_13 = date(2026, 10, 13)
    s1 = Sejour(
        reservation_id=reservation.id,
        chambre_id=c101.id,
        type_chambre_id=type_suite.id,
        date_debut=NUIT_10,
        date_fin=depart_13,
        adultes=2,
        enfants=1,
        prix_nuit_centimes=9000,
        arrive=True,
    )
    s2 = Sejour(
        reservation_id=reservation.id,
        chambre_id=c102.id,
        type_chambre_id=type_suite.id,
        date_debut=NUIT_10,
        date_fin=NUIT_11,
        prix_nuit_centimes=15000,
    )
    session.add_all([s1, s2])
    session.flush()

    pdj = Consommation(
        reservation_id=reservation.id,
        chambre_id=c101.id,
        libelle="Petit-Déjeuner",
        quantite=4,
        quantite_par_jour=2,
        prix_unitaire_centimes=1000,
        dates=[ConsommationDate(date=NUIT_10), ConsommationDate(date=nuit_12)],
    )
    champagne = Consommation(
        reservation_id=reservation.id,
        chambre_id=c101.id,
        libelle="Champagne",
        quantite=1,
        prix_unitaire_centimes=4500,
    )
    dossier = Consommation(
        reservation_id=reservation.id,
        chambre_id=None,
        libelle="Dossier",
        quantite=1,
        prix_unitaire_centimes=500,
    )
    autre_chambre = Consommation(
        reservation_id=reservation.id,
        chambre_id=c102.id,
        libelle="Parking",
        quantite=1,
        prix_unitaire_centimes=1200,
    )
    reglement = Reglement(reservation_id=reservation.id, mode=ModeReglement.carte.value, montant_centimes=10000)

    def _facture(numero: int, *, courante: bool, type_facture: TypeFacture, annule_id: int | None = None) -> Facture:
        return Facture(
            reservation_id=reservation.id,
            numero=numero,
            cle_idempotence=f"cle-{numero}",
            courante=courante,
            type_facture=type_facture,
            annule_facture_id=annule_id,
            date_emission=NUIT_10,
            date_echeance=NUIT_10,
            nom_facture="Dupont",
            destinataire_type=TypeDestinataire.particulier,
            destinataire_nom="Dupont",
            destinataire_adresse="1 rue Test",
            hotel_taux_hebergement_pour_mille=100,
            hotel_delai_paiement_jours=0,
            taxe_sejour_centimes=0,
            total_ht_centimes=1000,
            total_tva_centimes=100,
            total_prestations_ttc_centimes=1100,
            total_a_payer_centimes=1100,
            montant_regle_centimes=0,
            solde_centimes=1100,
        )

    f10 = _facture(10, courante=False, type_facture=TypeFacture.facture)
    f11 = _facture(11, courante=True, type_facture=TypeFacture.facture)
    f12 = _facture(12, courante=True, type_facture=TypeFacture.facture)
    session.add_all([pdj, champagne, dossier, autre_chambre, reglement, f10, f11, f12])
    session.flush()
    session.add(_facture(13, courante=True, type_facture=TypeFacture.avoir, annule_id=f12.id))
    session.commit()

    data = planning(session, NUIT_10, NUIT_11, aujourd_hui=NUIT_10)

    ch101 = data["chambres"][0]
    assert ch101["type_description"] == "Vue jardin"
    assert ch101["type_prix_defaut"] == 110.0
    assert ch101["occupation_personnes"] == 2
    assert ch101["occupation_lits"] == "1 lit double"
    assert ch101["chambres_virtuelles"] == ["a-v1", "Z-V2"]

    par_id = {sejour["id"]: sejour for sejour in data["sejours"]}
    sejour = par_id[s1.id]
    assert sejour["produits_recurrents"] == {"Petit-Déjeuner": {NUIT_10: 2}}
    assert sejour["resume_produits_recurrents"] == [
        {
            "libelle": "Petit-Déjeuner",
            "quantite_par_jour": 2,
            "nb_jours": 2,
            "nb_nuits_sejour": 3,
            "total": 4,
        }
    ]
    assert [(c["libelle"], c["quantite"], c["montant_centimes"]) for c in sejour["consommations_ponctuelles"]] == [
        ("Champagne", 1, 4500),
        ("Dossier", 1, 500),
    ]
    assert sejour["nb_nuits"] == 3
    assert (sejour["adultes"], sejour["enfants"]) == (2, 1)
    assert (sejour["chambre_nom"], sejour["chambre_type"], sejour["type_chambre"]) == ("101", "Double", "Suite")
    assert sejour["chambres_reservation"] == ["101", "102"]
    assert sejour["nb_sejours_reservation"] == 2
    assert (sejour["heure_check_in"], sejour["heure_check_out"]) == ("16:00", "11:00")
    assert (sejour["numero_reservation_partenaire"], sejour["rcode"]) == ("BK-1234", 554433)
    assert (sejour["prix_nuit_centimes"], sejour["montant_sejour_centimes"]) == (9000, 27000)
    assert sejour["total_centimes"] == 27000 + 15000 + 4000 + 4500 + 500 + 1200
    assert sejour["regle_centimes"] == 10000
    assert sejour["solde_centimes"] == sejour["total_centimes"] - 10000
    assert sejour["client_nom"] == "Dupont Titulaire"
    assert (sejour["telephone"], sejour["email"], sejour["pays"]) == ("0699887766", "client@example.com", "France")
    assert (sejour["notes"], sejour["notes_internes"]) == ("Lit bébé", "Prévoir accueil")
    assert (sejour["notes_client"], sejour["facturation"]) == ("Client fidèle", "Société ABC")
    assert sejour["numeros_factures"] == [11]


def test_planning_mode_fantome_et_sous_lignes(session: Session) -> None:
    client = Client(nom="Dupont")
    c101 = Chambre(nom="101", position=1)
    session.add_all([client, c101])
    session.commit()

    res_active = Reservation(client_id=client.id, nom_occupant="Actif", statut=StatutReservation.confirmee)
    res_annul = Reservation(
        client_id=client.id,
        nom_occupant="Annule",
        statut=StatutReservation.annulee,
        motif_annulation="Client malade",
    )
    res_ns = Reservation(
        client_id=client.id,
        nom_occupant="NoShow",
        statut=StatutReservation.no_show,
    )
    session.add_all([res_active, res_annul, res_ns])
    session.commit()

    s_actif = Sejour(reservation_id=res_active.id, chambre_id=c101.id, date_debut=NUIT_10, date_fin=DEPART_12)
    s_annul = Sejour(reservation_id=res_annul.id, chambre_id=c101.id, date_debut=NUIT_10, date_fin=DEPART_12)
    s_ns = Sejour(reservation_id=res_ns.id, chambre_id=c101.id, date_debut=date(2026, 10, 8), date_fin=NUIT_10)
    session.add_all([s_actif, s_annul, s_ns])
    session.commit()

    defaut = planning(session, date(2026, 10, 8), date(2026, 10, 13))
    assert [s["nom"] for s in defaut["sejours"]] == ["Actif"]

    fantome = planning(session, date(2026, 10, 8), date(2026, 10, 13), inclure_inactifs=True)
    par_nom = {s["nom"]: s for s in fantome["sejours"]}
    assert set(par_nom) == {"Actif", "Annule", "NoShow"}
    assert par_nom["Actif"]["inactif"] is False
    assert par_nom["Annule"]["inactif"] is True
    assert par_nom["Annule"]["motif_annulation"] == "Client malade"
    assert par_nom["NoShow"]["inactif"] is True

    # Actif reste en première sous-ligne ; fantôme sans chevauchement (8->10) s'aligne sur la ligne 0,
    # tandis que le fantôme en chevauchement (10->12) passe en sous-ligne 1.
    lignes = repartir_sous_lignes(fantome["sejours"])
    assert len(lignes) == 2
    assert [s["nom"] for s in lignes[0]] == ["NoShow", "Actif"]
    assert [s["nom"] for s in lignes[1]] == ["Annule"]


def test_reservations_reglees_sql_parite_avec_totaux(session: Session) -> None:
    c101 = Chambre(nom="101", position=1)
    c102 = Chambre(nom="102", position=2)
    client = Client(nom="Parité SQL")
    session.add_all([c101, c102, client])
    session.flush()

    # 1. Réservation multi-séjours avec un séjour hors fenêtre, taxes mixtes et consommation négative.
    r_multi = Reservation(client_id=client.id, nom_occupant="Multi")
    session.add(r_multi)
    session.flush()
    s_in = Sejour(
        reservation_id=r_multi.id,
        chambre_id=c101.id,
        date_debut=NUIT_10,
        date_fin=DEPART_12,
        prix_nuit_centimes=5000,
    )
    s_out = Sejour(
        reservation_id=r_multi.id,
        chambre_id=c102.id,
        date_debut=date(2026, 11, 1),
        date_fin=date(2026, 11, 3),
        montant_total_centimes=4000,
    )
    session.add_all([s_in, s_out])
    session.flush()
    session.add_all(
        [
            SejourTaxeSejour(
                sejour_id=s_in.id,
                libelle="Taxe due",
                prix_unitaire_centimes=150,
                quantite_par_nuit=2,
                quantite=4,
                statut_collecte=StatutCollecteTaxe.a_collecter,
            ),
            SejourTaxeSejour(
                sejour_id=s_out.id,
                libelle="Taxe OTA",
                prix_unitaire_centimes=200,
                quantite_par_nuit=1,
                quantite=2,
                statut_collecte=StatutCollecteTaxe.collectee_ota,
            ),
            SejourTaxeSejour(
                sejour_id=s_out.id,
                libelle="Taxe exonérée",
                prix_unitaire_centimes=200,
                quantite_par_nuit=1,
                quantite=2,
                statut_collecte=StatutCollecteTaxe.exoneree,
            ),
            Consommation(reservation_id=r_multi.id, libelle="Remise", quantite=1, prix_unitaire_centimes=-600),
            Consommation(reservation_id=r_multi.id, libelle="Boisson", quantite=2, prix_unitaire_centimes=350),
            # Total = (2*5000 + 4000) + (4*150) + (-600 + 700) = 14700
            Reglement(reservation_id=r_multi.id, mode=ModeReglement.carte.value, montant_centimes=14699),
        ]
    )

    # 2. Réservation au forfait 0 € (solde 0 -> réglée sans paiement).
    r_gratuit = Reservation(client_id=client.id, nom_occupant="Gratuit")
    session.add(r_gratuit)
    session.flush()
    session.add(
        Sejour(
            reservation_id=r_gratuit.id,
            chambre_id=c102.id,
            date_debut=NUIT_10,
            date_fin=NUIT_11,
            prix_nuit_centimes=9000,
            montant_total_centimes=0,
        )
    )

    # 3. Réservation avec trop-perçu (solde négatif -> réglée).
    r_trop = Reservation(client_id=client.id, nom_occupant="TropPercu")
    session.add(r_trop)
    session.flush()
    session.add(
        Sejour(
            reservation_id=r_trop.id,
            chambre_id=c101.id,
            date_debut=date(2026, 10, 12),
            date_fin=date(2026, 10, 14),
            prix_nuit_centimes=3000,
        )
    )
    session.add(Reglement(reservation_id=r_trop.id, mode=ModeReglement.especes.value, montant_centimes=7000))
    session.commit()

    complet = planning(session, NUIT_10, date(2026, 10, 15), aujourd_hui=NUIT_10)
    grille = charger_planning_grille(NUIT_10, date(2026, 10, 15))

    attendu = {s["id"]: s["reservation_reglee"] for s in complet["sejours"]}
    obtenu = {s["id"]: s["reservation_reglee"] for s in grille["sejours"]}
    assert obtenu == attendu
    assert obtenu[s_in.id] is False

    # Un règlement complémentaire de 1 centime fait passer la réservation multi-séjours à réglée.
    session.add(Reglement(reservation_id=r_multi.id, mode=ModeReglement.especes.value, montant_centimes=1))
    session.commit()
    grille_apres = charger_planning_grille(NUIT_10, date(2026, 10, 15))
    assert {s["id"]: s["reservation_reglee"] for s in grille_apres["sejours"]}[s_in.id] is True


def test_charger_planning_initial_ignore_tables_lourdes(base) -> None:
    del base
    requetes: list[str] = []

    def tracer(conn, cursor, statement, parameters, context, executemany):
        del conn, cursor, parameters, context, executemany
        requetes.append(statement.lower())

    event.listen(engine, "before_cursor_execute", tracer)
    try:
        reglages, debut, fin, data = charger_planning_initial(date.today())
    finally:
        event.remove(engine, "before_cursor_execute", tracer)

    assert debut <= date.today() < fin
    assert reglages is not None
    assert "sejours" in data
    tables_interdites = (
        "sejour_taxe_sejour_date",
        "facture",
        "consommationdate",
        "occupation_chambre",
        "chambre_virtuelle",
        "chambre_chambre_virtuelle",
    )
    for table in tables_interdites:
        assert not any(table in q for q in requetes), f"Requête inattendue sur {table}"


def test_calculer_fenetre_rapide_reduit_longue_fenetre_et_preserve_courte() -> None:
    from ma_receptionniste.models import ReglagesPlanning, ZoomPlanning

    aujourd_hui = date(2026, 10, 15)
    reglages = ReglagesPlanning(jours_avant=30, jours_apres=90, jours_precedents=1, zoom=ZoomPlanning.normal)
    debut_cible = aujourd_hui - timedelta(days=reglages.jours_avant)
    fin_cible = aujourd_hui + timedelta(days=reglages.jours_apres + 1)

    deb_r, fin_r, deux_temps = calculer_fenetre_rapide(aujourd_hui, reglages, debut_cible, fin_cible)
    ancre = aujourd_hui - timedelta(days=1)
    assert deux_temps is True
    assert deb_r == ancre - timedelta(days=JOURS_AVANT_INITIAL_RAPIDE)
    assert fin_r == ancre + timedelta(days=JOURS_APRES_INITIAL_RAPIDE)
    assert (fin_r - deb_r).days == JOURS_AVANT_INITIAL_RAPIDE + JOURS_APRES_INITIAL_RAPIDE

    reglages_compact = reglages.model_copy(update={"zoom": ZoomPlanning.compact})
    _, fin_compact, deux_temps_compact = calculer_fenetre_rapide(
        aujourd_hui, reglages_compact, debut_cible, fin_cible
    )
    assert deux_temps_compact is True
    assert fin_compact == ancre + timedelta(days=37)

    reglages_court = ReglagesPlanning(jours_avant=3, jours_apres=6, jours_precedents=1)
    deb_c = aujourd_hui - timedelta(days=3)
    fin_c = aujourd_hui + timedelta(days=7)
    assert calculer_fenetre_rapide(aujourd_hui, reglages_court, deb_c, fin_c) == (deb_c, fin_c, False)


def test_cache_snapshot_planning_hit_aller_retour_invalidation_et_isolation(base, hotel_defaut_id: int) -> None:
    from ma_receptionniste.cache_redis import version_planning
    from ma_receptionniste.db import initialiser_donnees_hotel
    from ma_receptionniste.etiquettes import ajouter_etiquette_sejour, creer_etiquette
    from ma_receptionniste.evenements import creer_evenement
    from ma_receptionniste.models import EtatChambre, Hotel, ImportanceEvenement, ReglagesPlanning
    from ma_receptionniste.reglages_planning import enregistrer_reglages_planning, lire_reglages_planning
    from ma_receptionniste.tenant import contexte_hotel

    aujourd_hui = date.today()
    fin = aujourd_hui + timedelta(days=5)
    with get_session(hotel_defaut_id) as session:
        tc = TypeChambre(code="DBL", libelle="Double")
        session.add(tc)
        session.flush()
        ch = Chambre(nom="101", position=1, type_chambre_id=tc.id)
        session.add(ch)
        client = Client(nom="CacheClient")
        session.add(client)
        pdj = Produit(nom="Petit-Déjeuner", prix_centimes=1000, recurrent=True, actif=True)
        session.add(pdj)
        session.flush()
        res_act = Reservation(client_id=client.id, nom_occupant="Cache Occupant")
        res_inact = Reservation(client_id=client.id, nom_occupant="Cache Annulé", statut=StatutReservation.annulee)
        session.add_all([res_act, res_inact])
        session.flush()
        s_act = Sejour(
            reservation_id=res_act.id,
            chambre_id=ch.id,
            type_chambre_id=tc.id,
            date_debut=aujourd_hui,
            date_fin=aujourd_hui + timedelta(days=2),
            prix_nuit_centimes=8000,
        )
        s_inact = Sejour(
            reservation_id=res_inact.id,
            chambre_id=ch.id,
            date_debut=aujourd_hui + timedelta(days=2),
            date_fin=aujourd_hui + timedelta(days=3),
            prix_nuit_centimes=8000,
        )
        session.add_all([s_act, s_inact])
        session.flush()
        conso = Consommation(
            reservation_id=res_act.id,
            chambre_id=ch.id,
            produit_id=pdj.id,
            libelle=pdj.nom,
            prix_unitaire_centimes=1000,
            quantite_par_jour=2,
            quantite=4,
            date=aujourd_hui,
        )
        session.add(conso)
        session.flush()
        session.add(ConsommationDate(consommation_id=conso.id, date=aujourd_hui))
        ch_id = ch.id
        s_act_id = s_act.id
        session.commit()

    tag_id = creer_etiquette("VIP", "#f59e0b")
    ajouter_etiquette_sejour(s_act_id, tag_id)
    creer_evenement(
        date_debut=aujourd_hui,
        date_fin=aujourd_hui,
        importance=ImportanceEvenement.attention,
        note="Ev Cache",
        bloquer_reservations=False,
        toutes_chambres=True,
    )

    def compter_sql(fn):
        requetes: list[str] = []

        def tracer(conn, cursor, statement, parameters, context, executemany):
            del conn, cursor, parameters, context, executemany
            requetes.append(statement)

        event.listen(base, "before_cursor_execute", tracer)
        try:
            resultat = fn()
        finally:
            event.remove(base, "before_cursor_execute", tracer)
        return resultat, requetes

    # 1. Aller-retour fidèle sans perte de type + hit cache à 0 requête SQL.
    froid, req_froid = compter_sql(
        lambda: charger_planning_grille(
            aujourd_hui, fin, inclure_inactifs=True, avec_reglement=True, avec_consommations=True
        )
    )
    chaud, req_chaud = compter_sql(
        lambda: charger_planning_grille(
            aujourd_hui, fin, inclure_inactifs=True, avec_reglement=True, avec_consommations=True
        )
    )
    assert req_froid
    assert req_chaud == []
    assert chaud == froid
    assert isinstance(chaud["sejours"][0]["statut"], StatutReservation)
    assert isinstance(chaud["sejours"][0]["nuits"][0], date)
    assert isinstance(chaud["evenements"][0]["importance"], ImportanceEvenement)
    assert next(iter(chaud["types_chambre"])) == next(iter(froid["types_chambre"]))

    init_froid, req_init_froid = compter_sql(lambda: charger_planning_initial(aujourd_hui, fenetre_rapide=True))
    init_chaud, req_init_chaud = compter_sql(lambda: charger_planning_initial(aujourd_hui, fenetre_rapide=True))
    assert req_init_froid
    assert req_init_chaud == []
    assert init_chaud == init_froid

    # 2. Rollback ne modifie pas la version -> le cache reste valide.
    v_avant = version_planning(hotel_defaut_id)
    with get_session(hotel_defaut_id) as session:
        cible = session.get(Chambre, ch_id)
        assert cible is not None
        cible.etat = EtatChambre.pret.value
        session.add(cible)
        session.flush()
        session.rollback()
    assert version_planning(hotel_defaut_id) == v_avant
    _, req_apres_rollback = compter_sql(
        lambda: charger_planning_grille(
            aujourd_hui, fin, inclure_inactifs=True, avec_reglement=True, avec_consommations=True
        )
    )
    assert req_apres_rollback == []

    # 3. Commit ORM incrémente la version et rafraîchit le planning.
    with get_session(hotel_defaut_id) as session:
        cible = session.get(Chambre, ch_id)
        assert cible is not None
        cible.etat = EtatChambre.pret.value
        session.add(cible)
        session.commit()
    assert version_planning(hotel_defaut_id) == v_avant + 1
    apres_commit, req_apres_commit = compter_sql(
        lambda: charger_planning_grille(
            aujourd_hui, fin, inclure_inactifs=True, avec_reglement=True, avec_consommations=True
        )
    )
    assert req_apres_commit
    assert apres_commit["chambres"][0]["etat"] == EtatChambre.pret.value

    # 4. DML Core (pg_insert via enregistrer_reglages_planning) invalide aussi le cache.
    v_reglages = version_planning(hotel_defaut_id)
    nouveaux_reglages = lire_reglages_planning().model_copy(update={"jours_apres": 60})
    enregistrer_reglages_planning(nouveaux_reglages)
    assert isinstance(nouveaux_reglages, ReglagesPlanning)
    assert version_planning(hotel_defaut_id) == v_reglages + 1
    reglages_recharg, _, _, _ = charger_planning_initial(aujourd_hui, fenetre_rapide=True)
    assert reglages_recharg.jours_apres == 60

    # 5. Isolation stricte entre hôtels.
    with Session(base) as session:
        session.info["global_session"] = True
        hotel_b = Hotel(slug="hotel-cache-b", nom="Hôtel B Cache", actif=True)
        session.add(hotel_b)
        session.commit()
        hotel_b_id = hotel_b.id
    with contexte_hotel(hotel_b_id):
        with get_session(hotel_b_id) as session:
            initialiser_donnees_hotel(session, hotel_b_id)
            session.add(Chambre(nom="B01", position=1))
            session.commit()
        _, req_b_froid = compter_sql(lambda: charger_planning_grille(aujourd_hui, fin))
        v_b = version_planning(hotel_b_id)
        assert req_b_froid

    # Une modification sur l'hôtel A n'invalide pas le cache de l'hôtel B et les données restent isolées.
    with get_session(hotel_defaut_id) as session:
        session.add(Chambre(nom="102", position=2))
        session.commit()
    assert version_planning(hotel_b_id) == v_b
    with contexte_hotel(hotel_b_id):
        data_b, req_b_chaud = compter_sql(lambda: charger_planning_grille(aujourd_hui, fin))
        assert req_b_chaud == []
        assert [c["nom"] for c in data_b["chambres"]] == ["B01"]
