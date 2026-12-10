from datetime import date, timedelta

import pytest
from sqlmodel import Session, select

from ma_receptionniste.consommation_recurrente import definir_dates, quantites_par_chambre_et_jour
from ma_receptionniste.consultations import fiche_sejour
from ma_receptionniste.models import Consommation, ConsommationDate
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
    modifier_sejour,
    supprimer_consommation,
)

JOUR = date(2026, 12, 2)
LENDEMAIN = JOUR + timedelta(days=1)
DEPART = LENDEMAIN + timedelta(days=1)


@pytest.fixture
def reservation(base):
    rid = creer_reservation(creer_client("Test"))
    type_id = creer_type_chambre("Single")
    a, b = [creer_chambre(nom, i, type_chambre_id=type_id) for i, nom in enumerate(["12", "13"])]
    ajouter_sejour(rid, a, JOUR, DEPART)
    ajouter_sejour(rid, b, LENDEMAIN, DEPART + timedelta(days=1))
    return rid, a, b


def test_chambre_dates_et_suppression(base, reservation):
    rid, a, b = reservation
    produit = creer_produit("Buffet", 900, recurrent=True)
    cid = ajouter_consommation_produit(rid, produit, 2)
    assert fiche_sejour(rid)["consommations"][0]["dates"] == [JOUR, LENDEMAIN]
    modifier_chambre_consommation(rid, cid, b)
    [ligne] = fiche_sejour(rid)["consommations"]
    assert (ligne["chambre_id"], ligne["dates"], ligne["quantite"]) == (b, [LENDEMAIN], 2)
    with pytest.raises(ProduitInvalide, match="chambre"):
        modifier_dates_consommation(rid, cid, a, None, jour=LENDEMAIN, coche=False)
    assert not modifier_dates_consommation(rid, cid, b, None, jour=LENDEMAIN)
    with pytest.raises(ProduitInvalide, match="date"):
        modifier_dates_consommation(rid, cid, b, None, jour=DEPART + timedelta(days=1))
    assert modifier_dates_consommation(rid, cid, b, None, jour=DEPART)
    sejour = next(s for s in fiche_sejour(rid)["lignes"] if s["chambre_id"] == b)
    modifier_sejour(sejour["id"], b, LENDEMAIN, DEPART, 1, 0, 0, None)
    [ligne] = fiche_sejour(rid)["consommations"]
    assert (ligne["dates"], ligne["quantite"]) == ([LENDEMAIN], 2)
    supprimer_consommation(rid, cid, ligne["date"])
    with Session(base) as session:
        assert session.exec(select(ConsommationDate)).all() == []


def test_quantites_par_chambre_et_jour_multichambre(base, reservation):
    rid, a, b = reservation
    c1 = ajouter_consommation(rid, "Buffet", 4, 900)
    c2 = ajouter_consommation(rid, "Buffet", 2, 900)
    with Session(base) as session:
        l1 = session.get(Consommation, c1)
        l2 = session.get(Consommation, c2)
        l1.chambre_id, l1.quantite_par_jour = a, 2
        l2.chambre_id, l2.quantite_par_jour = b, 1
        definir_dates(l1, {JOUR, LENDEMAIN})
        definir_dates(l2, {LENDEMAIN, DEPART})
        session.commit()

        consommations = session.exec(select(Consommation).where(Consommation.reservation_id == rid)).all()
        assert quantites_par_chambre_et_jour(consommations) == {
            a: {"Buffet": {JOUR: 2, LENDEMAIN: 2}},
            b: {"Buffet": {LENDEMAIN: 1, DEPART: 1}},
        }
