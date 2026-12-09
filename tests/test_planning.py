"""Le planning compte les nuits, pas les matins de départ, et ignore les réservations annulées."""

from datetime import date

import pytest
import yaml
from sqlalchemy import event
from sqlmodel import Session, SQLModel, create_engine

from ma_receptionniste.consultations import nom_planning, nuits_entre, planning
from ma_receptionniste.facturation import TAXE_SEJOUR_CENTIMES
from ma_receptionniste.migration_consommations import SUIVI, migrer_consommations
from ma_receptionniste.models import (
    Chambre,
    Client,
    Consommation,
    ModeReglement,
    Produit,
    Reglement,
    Reservation,
    Sejour,
    StatutReservation,
    TaxeSejour,
)
from ma_receptionniste.taxes_sejour import NOM_TAXE_DEFAUT, synchroniser_taxes_sejour_en_session

NUIT_10 = date(2026, 10, 10)
NUIT_11 = date(2026, 10, 11)
DEPART_12 = date(2026, 10, 12)


@pytest.fixture
def session():
    engine = create_engine("sqlite://")

    @event.listens_for(engine, "connect")
    def _activer_cles_etrangeres(dbapi_connection, _):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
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
    res_ancienne = Reservation(
        client_id=client.id,
        notes_internes=yaml.safe_dump({"Consommation": {"Chambre_102": {"Parking": {NUIT_11: 1, nuit_12: 2}}}}),
    )
    session.add_all([res_multi, res_ancienne])
    session.flush()

    s101 = Sejour(reservation_id=res_multi.id, chambre_id=c101.id, date_debut=NUIT_10, date_fin=depart_13)
    s102_multi = Sejour(reservation_id=res_multi.id, chambre_id=c102.id, date_debut=NUIT_10, date_fin=NUIT_11)
    s102_ancienne = Sejour(reservation_id=res_ancienne.id, chambre_id=c102.id, date_debut=NUIT_11, date_fin=depart_13)
    session.add_all([s101, s102_multi, s102_ancienne])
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
    session.add_all([pdj_1, pdj_2, pdj_102])
    session.flush()

    res_multi.notes_internes = yaml.safe_dump(
        {
            SUIVI: {
                pdj_1.id: {"Chambre_101": [NUIT_10, nuit_12]},
                pdj_2.id: {"Chambre_101": [nuit_12]},
                pdj_102.id: {"Chambre_102": [NUIT_10]},
            }
        }
    )
    session.commit()
    migrer_consommations(session.get_bind())

    data = planning(session, NUIT_10, depart_13, aujourd_hui=NUIT_10)

    assert data["produits_recurrents"] == ["Parking", "Petit-Déjeuner"]
    par_id = {sejour["id"]: sejour["produits_recurrents"] for sejour in data["sejours"]}
    assert par_id[s101.id] == {"Petit-Déjeuner": {NUIT_10: 2, nuit_12: 3}}
    assert par_id[s102_multi.id] == {"Petit-Déjeuner": {NUIT_10: 1}}
    assert par_id[s102_ancienne.id] == {"Parking": {NUIT_11: 1, nuit_12: 2}}

    # Une fenêtre plus étroite ne conserve que les nuits visibles.
    data_partielle = planning(session, NUIT_10, DEPART_12, aujourd_hui=NUIT_10)
    par_id_partiel = {sejour["id"]: sejour["produits_recurrents"] for sejour in data_partielle["sejours"]}
    assert par_id_partiel[s101.id] == {"Petit-Déjeuner": {NUIT_10: 2}}
    assert par_id_partiel[s102_ancienne.id] == {"Parking": {NUIT_11: 1}}
