"""Note YAML des consommations récurrentes : lecture, cases, totaux, incohérences, journal."""

from datetime import date, timedelta

import pytest
from sqlmodel import Session

from ma_receptionniste.consommation_recurrente import (
    CLE_CHAMBRES,
    CLE_SUIVI,
    NoteIllisible,
    ecrire,
    jours_du_sejour,
    lire,
    quantites_par_chambre_et_jour,
)
from ma_receptionniste.consultations import fiche_sejour
from ma_receptionniste.db import get_session
from ma_receptionniste.models import Consommation, Reservation, User
from ma_receptionniste.saisie import (
    ProduitInvalide,
    ajouter_consommation,
    ajouter_consommation_produit,
    ajouter_sejour,
    creer_chambre,
    creer_client,
    creer_produit,
    creer_reservation,
    creer_type_chambre,
    modifier_chambre_consommation,
    modifier_dates_consommation,
    reprendre_dates_consommations,
    supprimer_consommation,
)

EXEMPLE = """\
Consommation:
  Chambre_12:
    Petit-déjeuner:
      2026-11-11: 2
      2026-11-12: 2
"""

JOUR = date(2026, 11, 11)
LENDEMAIN = date(2026, 11, 12)


def test_le_yaml_relu_apres_ecriture_est_identique() -> None:
    donnees = {
        "Consommation": {
            "Chambre_2": {"Taxe de séjour": {LENDEMAIN: 1}},
            "Chambre_12": {"Petit-déjeuner": {LENDEMAIN: 2, JOUR: 2}},
        }
    }

    texte = ecrire(donnees)
    assert lire(texte) == {
        "Consommation": {
            "Chambre_12": {"Petit-déjeuner": {JOUR: 2, LENDEMAIN: 2}},
            "Chambre_2": {"Taxe de séjour": {LENDEMAIN: 1}},
        }
    }
    assert ecrire(lire(texte)) == texte
    assert ecrire(lire(EXEMPLE)) == EXEMPLE
    assert lire(None) == {}
    assert lire("  \n") == {}
    assert ecrire({}) == ""

    with pytest.raises(NoteIllisible):
        lire("[")
    with pytest.raises(NoteIllisible):
        lire("Consommation: [1]\n")
    with pytest.raises(NoteIllisible):
        lire("Consommation:\n  Chambre_12:\n    Petit-déjeuner:\n      2026-11-11: oui\n")


def test_les_jours_du_sejour_excluent_le_depart() -> None:
    assert jours_du_sejour({"date_debut": JOUR, "date_fin": LENDEMAIN}) == [JOUR]
    assert jours_du_sejour({"date_debut": JOUR, "date_fin": JOUR}) == []


@pytest.fixture
def reception(base) -> int:
    with Session(base) as session:
        user = User(email="recurrente@hotel-panorama.fr", nom="Réception", password_hash="x")
        session.add(user)
        session.commit()
        return user.id


def _poser(reservation_id: int, brut: str) -> None:
    with get_session() as session:
        reservation = session.get(Reservation, reservation_id)
        assert reservation is not None
        reservation.notes_internes = brut
        session.add(reservation)
        session.commit()


@pytest.mark.parametrize("brut", ["[", "Consommation: [1]\n"])
def test_une_note_illisible_n_est_jamais_ecrasee(brut: str, reception: int) -> None:
    reservation_id = creer_reservation(creer_client(f"NOTE {brut!r}"))
    produit = creer_produit("Petit-déjeuner", 900, recurrent=True)
    ligne = ajouter_consommation_produit(reservation_id, produit, 2, 900, reception)
    _poser(reservation_id, brut)
    historique = fiche_sejour(reservation_id)["historique"]

    assert not reprendre_dates_consommations(reservation_id)
    with pytest.raises(NoteIllisible):
        modifier_dates_consommation(reservation_id, ligne, "12", reception, jour=JOUR)

    fiche = fiche_sejour(reservation_id)
    assert fiche["reservation"]["notes_internes"] == brut
    assert fiche["historique"] == historique


def test_la_reprise_des_anciennes_dates_ne_les_compte_qu_une_fois(reception: int) -> None:
    reservation_id = creer_reservation(creer_client("LE CLOEREC"))
    type_id = creer_type_chambre("Single")
    chambre = creer_chambre("12", 1, type_chambre_id=type_id)
    ajouter_sejour(reservation_id, chambre, JOUR, LENDEMAIN + timedelta(days=1), prix_nuit_centimes=5000)
    creer_produit("Petit-déjeuner", 900, recurrent=True)
    premiere = ajouter_consommation(reservation_id, "Petit-déjeuner", 4, 900, reception)
    ajouter_consommation(reservation_id, "Petit-déjeuner", 2, 900, reception)
    _poser(reservation_id, EXEMPLE)

    assert reprendre_dates_consommations(reservation_id)
    assert not reprendre_dates_consommations(reservation_id)
    fiche = fiche_sejour(reservation_id)
    notes = lire(fiche["reservation"]["notes_internes"])
    assert notes[CLE_SUIVI] == {premiere: {"Chambre_12": [JOUR, LENDEMAIN]}}
    assert notes["Consommation"] == {"Chambre_12": {"Petit-déjeuner": {JOUR: 4, LENDEMAIN: 4}}}
    ligne = next(conso for conso in fiche["consommations"] if conso["id"] == premiere)
    assert (ligne["quantite_par_jour"], ligne["quantite"]) == (4, 8)


def test_le_changement_de_chambre_retrouve_les_dates_de_chaque_chambre(reception: int) -> None:
    reservation_id = creer_reservation(creer_client("LE CLOEREC"))
    type_id = creer_type_chambre("Single")
    premiere = creer_chambre("12", 1, type_chambre_id=type_id)
    seconde = creer_chambre("13", 2, type_chambre_id=type_id)
    hors_sejour = creer_chambre("14", 3, type_chambre_id=type_id)
    ajouter_sejour(reservation_id, seconde, LENDEMAIN, LENDEMAIN + timedelta(days=1), prix_nuit_centimes=5000)
    ajouter_sejour(reservation_id, premiere, JOUR, LENDEMAIN, prix_nuit_centimes=5000)
    produit = creer_produit("Petit-déjeuner", 900, recurrent=True)
    identifiant = ajouter_consommation_produit(reservation_id, produit)
    [ligne] = fiche_sejour(reservation_id)["consommations"]
    assert (ligne["chambre_id"], ligne["quantite"]) == (premiere, 1)

    with pytest.raises(ProduitInvalide, match="ne fait plus partie"):
        modifier_chambre_consommation(reservation_id, identifiant, hors_sejour, reception)
    modifier_chambre_consommation(reservation_id, identifiant, seconde, reception)
    fiche = fiche_sejour(reservation_id)
    [ligne] = fiche["consommations"]
    assert (ligne["chambre_id"], ligne["quantite"]) == (seconde, 2)
    note = lire(fiche["reservation"]["notes_internes"])
    assert note[CLE_CHAMBRES][identifiant]["Chambre"] == "Chambre_13"
    assert note[CLE_SUIVI][identifiant] == {
        "Chambre_12": [JOUR],
        "Chambre_13": [LENDEMAIN],
    }

    modifier_dates_consommation(reservation_id, identifiant, "13", reception, jour=LENDEMAIN, coche=False)
    modifier_chambre_consommation(reservation_id, identifiant, premiere, reception)
    assert lire(fiche_sejour(reservation_id)["reservation"]["notes_internes"])[CLE_CHAMBRES][identifiant] == {
        "Produit": "Petit-déjeuner",
        "Chambre": "Chambre_12",
    }
    modifier_chambre_consommation(reservation_id, identifiant, seconde, reception)
    [ligne] = fiche_sejour(reservation_id)["consommations"]
    assert (ligne["chambre_id"], ligne["quantite"]) == (seconde, 1)


def test_le_yaml_suit_la_chambre_et_la_suppression_d_un_produit_non_recurrent(reception: int) -> None:
    reservation_id = creer_reservation(creer_client("LE CLOEREC"))
    type_id = creer_type_chambre("Single")
    premiere = creer_chambre("12", 1, type_chambre_id=type_id)
    seconde = creer_chambre("13", 2, type_chambre_id=type_id)
    ajouter_sejour(reservation_id, premiere, JOUR, LENDEMAIN, prix_nuit_centimes=5000)
    ajouter_sejour(reservation_id, seconde, LENDEMAIN, LENDEMAIN + timedelta(days=1), prix_nuit_centimes=5000)
    produit = creer_produit("Café", 200)
    identifiant = ajouter_consommation_produit(reservation_id, produit)

    modifier_chambre_consommation(reservation_id, identifiant, seconde, reception)
    fiche = fiche_sejour(reservation_id)
    assert lire(fiche["reservation"]["notes_internes"]) == {
        CLE_CHAMBRES: {identifiant: {"Produit": "Café", "Chambre": "Chambre_13"}},
    }
    supprimer_consommation(reservation_id, identifiant, fiche["consommations"][0]["date"], reception)
    assert fiche_sejour(reservation_id)["reservation"]["notes_internes"] is None


def test_quantites_par_chambre_et_jour_combine_suivi_anciennes_notes_et_lignes() -> None:
    surlendemain = LENDEMAIN + timedelta(days=1)
    sejours = [
        {"chambre_id": 1, "chambre_nom": "12", "date_debut": JOUR, "date_fin": surlendemain},
        {"chambre_id": 2, "chambre_nom": "13", "date_debut": JOUR, "date_fin": surlendemain},
    ]
    note = ecrire(
        {
            "Consommation": {
                "Chambre_12": {"Petit-déjeuner": {JOUR: 2, LENDEMAIN: 2}, "Parking": {LENDEMAIN: 1}},
            },
            CLE_SUIVI: {
                10: {"Chambre_12": [JOUR]},
                11: {"Chambre_12": [JOUR, LENDEMAIN]},
            },
        }
    )
    lignes = [
        Consommation(id=10, reservation_id=1, chambre_id=1, libelle="Petit-déjeuner", quantite=2, quantite_par_jour=2),
        Consommation(id=11, reservation_id=1, chambre_id=1, libelle="Petit-déjeuner", quantite=2, quantite_par_jour=1),
        Consommation(id=12, reservation_id=1, chambre_id=2, libelle="Navette", quantite=2, quantite_par_jour=2),
    ]

    resultat = quantites_par_chambre_et_jour(note, lignes, sejours)

    assert resultat == {
        "Chambre_12": {
            "Petit-déjeuner": {JOUR: 3, LENDEMAIN: 1},
            "Parking": {LENDEMAIN: 1},
        },
        "Chambre_13": {
            "Navette": {JOUR: 2, LENDEMAIN: 2},
        },
    }
    assert quantites_par_chambre_et_jour(EXEMPLE, [], sejours) == {
        "Chambre_12": {"Petit-déjeuner": {JOUR: 2, LENDEMAIN: 2}}
    }
    assert quantites_par_chambre_et_jour("[", lignes, sejours) == {}
