from datetime import date, timedelta

import pytest
import yaml
from sqlmodel import Session, select

from ma_receptionniste.consommation_recurrente import quantites_par_chambre_et_jour
from ma_receptionniste.consultations import fiche_sejour
from ma_receptionniste.db import create_db_and_tables
from ma_receptionniste.migration_consommations import CHAMBRES, SUIVI
from ma_receptionniste.models import Consommation, ConsommationDate, Reservation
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


def ancienne_note(base, rid, note):
    with Session(base) as session:
        session.connection().exec_driver_sql("DELETE FROM migration_donnees WHERE nom = 'dates_consommations'")
        session.get(Reservation, rid).notes_internes = yaml.safe_dump(note, allow_unicode=True)
        session.commit()


def test_migration_multichambre_et_prestations_incluses(base, reservation):
    rid, a, b = reservation
    cid = ajouter_consommation(rid, "Buffet", 6, 900)
    with Session(base) as session:
        ligne = session.get(Consommation, cid)
        ligne.chambre_id, ligne.quantite_par_jour = b, 2
        session.commit()
    ancienne_note(
        base,
        rid,
        {
            SUIVI: {cid: {"Chambre_12": [JOUR, LENDEMAIN], "Chambre_13": [LENDEMAIN]}},
            CHAMBRES: {cid: {"Produit": "Buffet", "Chambre": "Chambre_13"}},
            "Consommation": {
                "Chambre_12": {"Buffet": {JOUR: 2, LENDEMAIN: 2}, "Parking": {JOUR: 3, DEPART: 4}},
                "Chambre_13": {"Buffet": {LENDEMAIN: 2}},
            },
            "Accueil": "Arrivée tardive",
        },
    )
    for _ in range(2):
        create_db_and_tables(base)
        with Session(base) as session:
            res = session.get(Reservation, rid)
            assert yaml.safe_load(res.notes_internes) == {"Accueil": "Arrivée tardive"}
            assert session.get(Consommation, cid).chambre_id == b
            assert len(res.consommations) == 3
            assert sum(ligne.quantite * ligne.prix_unitaire_centimes for ligne in res.consommations) == 5400
            assert quantites_par_chambre_et_jour(res.consommations) == {
                a: {"Buffet": {JOUR: 2, LENDEMAIN: 2}, "Parking": {JOUR: 3}},
                b: {"Buffet": {LENDEMAIN: 2}},
            }
            assert any("04/12/2026 × 4" in h.description for h in res.historiques)


@pytest.mark.parametrize(
    ("quantite_facturee", "jours"),
    [(3, [JOUR, LENDEMAIN]), (5, [JOUR, LENDEMAIN]), (3, [DEPART]), (0, [JOUR, LENDEMAIN])],
)
def test_migration_conserve_la_facturation_en_cas_ecart(base, reservation, quantite_facturee, jours):
    rid, a, _ = reservation
    cid = ajouter_consommation(rid, "Buffet", 3, 900)
    with Session(base) as session:
        ligne = session.get(Consommation, cid)
        ligne.quantite = quantite_facturee
        ligne.quantite_par_jour = 2
        ligne.taux_tva_pour_mille = 55
        session.commit()
    ancienne_note(
        base,
        rid,
        {
            SUIVI: {cid: {"Chambre_12": jours}},
            "Consommation": {"Chambre_12": {"Buffet": dict.fromkeys(jours, 2)}},
            "Accueil": "Arrivée tardive",
        },
    )
    for _ in range(2):
        create_db_and_tables(base)
    with Session(base) as session:
        res = session.get(Reservation, rid)
        ligne = session.get(Consommation, cid)
        assert yaml.safe_load(res.notes_internes) == {"Accueil": "Arrivée tardive"}
        assert (ligne.quantite, ligne.prix_unitaire_centimes, ligne.taux_tva_pour_mille) == (quantite_facturee, 900, 55)
        assert ligne.quantite_par_jour == (None if quantite_facturee else 2)
        assert ligne.dates == []
        dates_valides = {jour: 2 for jour in jours if jour < DEPART}
        assert len(res.consommations) == 1 + bool(dates_valides)
        montant = sum(ligne.quantite * ligne.prix_unitaire_centimes for ligne in res.consommations)
        assert montant == quantite_facturee * 900
        planning = {a: {"Buffet": dates_valides}} if dates_valides else {}
        assert quantites_par_chambre_et_jour(res.consommations) == planning
        assert sum("quantité facturée conservée" in h.description for h in res.historiques) == 1


def test_migration_du_cumul_sans_identifiants_ventile_la_vente(base, reservation):
    rid, a, b = reservation
    cid = ajouter_consommation(rid, "Buffet", 5, 895)
    ancienne_note(
        base,
        rid,
        {"Consommation": {"Chambre_12": {"Buffet": {JOUR: 2, LENDEMAIN: 2}}, "Chambre_13": {"Buffet": {LENDEMAIN: 1}}}},
    )
    create_db_and_tables(base)
    with Session(base) as session:
        lignes = session.get(Reservation, rid).consommations
        assert session.get(Consommation, cid).chambre_id == a
        assert {(ligne.chambre_id, ligne.quantite, ligne.prix_unitaire_centimes) for ligne in lignes} == {
            (a, 4, 895),
            (b, 1, 895),
        }


def test_migration_du_suivi_anterieur_a_la_quantite_par_jour(base, reservation):
    rid, a, _ = reservation
    cid = ajouter_consommation(rid, "Buffet", 2, 900)
    ancienne_note(base, rid, {SUIVI: {cid: {"Chambre_12": [JOUR, LENDEMAIN]}}})
    create_db_and_tables(base)
    with Session(base) as session:
        lignes = session.get(Reservation, rid).consommations
        assert quantites_par_chambre_et_jour(lignes) == {a: {"Buffet": {JOUR: 2, LENDEMAIN: 2}}}
        assert sum(ligne.quantite * ligne.prix_unitaire_centimes for ligne in lignes) == 1800
