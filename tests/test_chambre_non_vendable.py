from datetime import UTC, date, datetime, timedelta

import pytest
from sqlmodel import Session, select

from ma_receptionniste.analyses import (
    charger_pilotage,
    charger_previsions,
    charger_statistiques,
    charger_veille_tarifaire,
)
from ma_receptionniste.consultations import lister_chambres, options_chambres
from ma_receptionniste.dashboard import charger_dashboard_exploitation, charger_dashboard_pilotage
from ma_receptionniste.disponibilites import disponibilites_par_type, matrice_disponibilites
from ma_receptionniste.models import Chambre, Client, Consommation, Reservation, Sejour, StatutReservation, TypeChambre
from ma_receptionniste.reservations_internet import _construire_lignes_sejours
from ma_receptionniste.saisie import definir_chambre_non_vendable
from tests.test_reservations_internet import _resa_wubook

JOUR = date(2026, 11, 15)
FIN = JOUR + timedelta(days=2)


@pytest.fixture
def chambres(base) -> dict[str, int]:
    """Deux doubles occupées par deux réservations de 2 nuits : 100 € (101) et 500 € (102)."""
    with Session(base) as session:
        double = TypeChambre(libelle="Double", wubook_id=10)
        session.add(double)
        session.flush()
        resultat = {}
        for position, (nom, prix) in enumerate((("101", 10_000), ("102", 50_000)), start=1):
            chambre = Chambre(nom=nom, position=position, type_chambre_id=double.id)
            client = Client(nom=f"Client {nom}")
            session.add_all([chambre, client])
            session.flush()
            cree = datetime(2026, 11, 14, 12, tzinfo=UTC)
            reservation = Reservation(
                client_id=client.id, statut=StatutReservation.confirmee, partenaire=f"Canal {nom}", date_creation=cree
            )
            session.add(reservation)
            session.flush()
            session.add(
                Sejour(
                    reservation_id=reservation.id,
                    chambre_id=chambre.id,
                    date_debut=JOUR,
                    date_fin=FIN,
                    prix_nuit_centimes=prix,
                )
            )
            # La consommation de la 102 n'a pas de chambre : elle suit sa réservation.
            session.add(
                Consommation(
                    reservation_id=reservation.id,
                    chambre_id=chambre.id if nom == "101" else None,
                    libelle="Bar",
                    prix_unitaire_centimes=prix // 10,
                    date=datetime(2026, 11, 15, 12, tzinfo=UTC),
                )
            )
            resultat[nom] = chambre.id
        session.commit()
    return resultat


def test_disponibilites_et_choix_manuel(base, chambres) -> None:
    libre = JOUR + timedelta(days=10)
    fin = libre + timedelta(days=1)
    assert disponibilites_par_type(matrice_disponibilites(libre, fin))["valeurs"] == [[2]]

    assert definir_chambre_non_vendable(chambres["102"], True) is True
    assert definir_chambre_non_vendable(chambres["102"], True) is False

    assert disponibilites_par_type(matrice_disponibilites(libre, fin))["valeurs"] == [[1]]
    # Le séjour de la 102 ne gêne pas le calcul.
    matrice = matrice_disponibilites(JOUR, FIN)
    assert [c["nom"] for c in matrice["chambres"]] == ["101"]
    assert matrice["valeurs"] == [[0, 0]]
    # La chambre reste proposée pour une réservation manuelle.
    assert options_chambres(lister_chambres())[chambres["102"]] == "102 · Double · non vendable"

    # Un type sans aucune chambre vendable est envoyé à zéro, donc fermé à la vente.
    definir_chambre_non_vendable(chambres["101"], True)
    assert disponibilites_par_type(matrice_disponibilites(libre, fin))["valeurs"] == [[0]]


def test_statistiques_ignorent_la_chambre(base, chambres) -> None:
    definir_chambre_non_vendable(chambres["102"], True)

    pilotage = charger_dashboard_pilotage(aujourd_hui=JOUR, du=JOUR, au=JOUR + timedelta(days=1))
    ind = pilotage["indicateurs"]
    assert pilotage["nb_chambres"] == 1
    assert (ind["nuits_vendables"], ind["nuits_occupees"], ind["taux_occupation"]) == (2, 2, 100.0)
    assert (ind["ca_hebergement_centimes"], ind["ca_consommations_centimes"]) == (20_000, 1_000)
    assert [c["canal"] for c in pilotage["par_canal"]] == ["Canal 101"]
    assert pilotage["pickup"]["derniers_7j"]["reservations"] == 1

    analyse = charger_pilotage(JOUR, JOUR + timedelta(days=1), aujourd_hui=JOUR).indicateurs
    assert (analyse.nuits_vendables, analyse.nuits_vendues) == (2, 2)
    assert (analyse.ca_hebergement_centimes, analyse.ca_consommations_centimes) == (20_000, 1_000)

    stats = charger_statistiques(JOUR, JOUR + timedelta(days=1))
    assert [c.chambre for c in stats.par_chambre] == ["101"]

    previsions = charger_previsions(7, aujourd_hui=JOUR)
    assert previsions.tension[0].nuits_vendables == previsions.tension[0].nuits_vendues == 1
    assert len(previsions.tension[0].reservations) == 1
    assert previsions.pickup.nouvelles_reservations == 1

    veille = charger_veille_tarifaire(7, aujourd_hui=JOUR)
    assert (veille.lignes[0].taux_occupation, veille.lignes[0].notre_tarif_centimes) == (100.0, 10_000)


def test_exploitation_garde_les_mouvements(base, chambres) -> None:
    definir_chambre_non_vendable(chambres["102"], True)

    donnees = charger_dashboard_exploitation(JOUR, aujourd_hui=JOUR)

    ind = donnees["indicateurs"]
    assert (ind["chambres_vendables"], ind["chambres_occupees"], ind["taux_occupation"]) == (1, 1, 100.0)
    assert donnees["disponibilites"]["ce_soir_par_type"][0]["total"] == 1
    # Le client de la 102 arrive bien : accueil et ménage doivent le voir.
    assert ind["arrivees_total"] == 2
    assert sum(len(etage["chambres"]) for etage in donnees["menage"]["etages"]) == 2



def test_attribution_automatique_evite_la_chambre_sauf_si_deja_choisie(base, chambres) -> None:
    definir_chambre_non_vendable(chambres["101"], True)
    libre = JOUR + timedelta(days=10)
    resa = _resa_wubook(arrival=libre, room_id=10)

    with Session(base) as session:
        lignes, _ = _construire_lignes_sejours(session, resa, ("Petit-déjeuner", 0))
        assert {ligne["chambre_id"] for ligne in lignes} == {chambres["102"]}

        # Modification d'un dossier que la réception avait placé sur la chambre non vendable.
        ancienne = session.exec(select(Reservation).where(Reservation.partenaire == "Canal 101")).one()
        lignes, _ = _construire_lignes_sejours(session, resa, ("Petit-déjeuner", 0), ancienne=ancienne)
        assert {ligne["chambre_id"] for ligne in lignes} == {chambres["101"]}
