"""Catégories comptables : TVA commune aux produits et regroupement des recettes."""

from datetime import date

import pytest
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from ma_receptionniste.categories_comptables import (
    CategorieComptableInvalide,
    creer_categorie_comptable,
    lister_categories_comptables,
    modifier_categorie_comptable,
    supprimer_categorie_comptable,
)
from ma_receptionniste.consultations import lister_produits
from ma_receptionniste.models import (
    CategorieProduit,
    Chambre,
    Consommation,
    Produit,
    Reservation,
    Sejour,
    StatutReservation,
)
from ma_receptionniste.recettes import charger_rapport_recettes
from ma_receptionniste.saisie import ProduitInvalide, creer_produit, modifier_produit


def test_creer_modifier_et_supprimer_une_categorie(base) -> None:
    bar = creer_categorie_comptable("  Bar  ", 200)
    with pytest.raises(CategorieComptableInvalide, match="existe déjà"):
        creer_categorie_comptable("bar", 100)
    with pytest.raises(CategorieComptableInvalide, match="obligatoire"):
        creer_categorie_comptable(" ", 100)
    with pytest.raises(CategorieComptableInvalide, match="pas reconnu"):
        creer_categorie_comptable("Autre", 12)

    produit = creer_produit("Vin", 600, taux_tva_pour_mille=200, categorie_comptable_id=bar)
    assert [(c.nom, c.taux_tva_pour_mille, c.nb_produits) for c in lister_categories_comptables()] == [("Bar", 200, 1)]
    with pytest.raises(CategorieComptableInvalide, match="Des produits utilisent"):
        supprimer_categorie_comptable(bar)

    assert modifier_produit(produit, "Vin", 600, taux_tva_pour_mille=200, categorie_comptable_id=None)
    supprimer_categorie_comptable(bar)
    assert lister_categories_comptables() == []


def test_les_produits_d_une_categorie_ont_toujours_son_taux(base) -> None:
    bar = creer_categorie_comptable("Bar", 200)
    with pytest.raises(ProduitInvalide, match="celui de la catégorie « Bar »"):
        creer_produit("Vin", 600, taux_tva_pour_mille=100, categorie_comptable_id=bar)
    with pytest.raises(ProduitInvalide, match="introuvable"):
        creer_produit("Vin", 600, categorie_comptable_id=999)
    vin = creer_produit("Vin", 600, taux_tva_pour_mille=200, categorie_comptable_id=bar)
    creer_produit("Café", 200, taux_tva_pour_mille=100)
    with pytest.raises(ProduitInvalide, match="celui de la catégorie"):
        modifier_produit(vin, "Vin", 600, taux_tva_pour_mille=100)

    # La base refuse aussi un écart écrit sans passer par les fonctions de saisie.
    with Session(base) as session:
        ligne = session.get(Produit, vin)
        ligne.taux_tva_pour_mille = 100
        session.add(ligne)
        with pytest.raises(IntegrityError):
            session.commit()

    # Changer le taux de la catégorie change celui de ses produits, et d'eux seuls.
    assert modifier_categorie_comptable(bar, "Bar", 55)
    assert not modifier_categorie_comptable(bar, "Bar", 55)
    assert {p.nom: p.taux_tva_pour_mille for p in lister_produits()} == {"Vin": 55, "Café": 100}


def test_la_categorie_statistique_est_lue_avec_le_produit(base) -> None:
    creer_produit("Parking", 1000, categorie="parking")
    assert lister_produits()[0].categorie == CategorieProduit.parking


def test_les_recettes_regroupent_les_produits_par_categorie(base) -> None:
    bar = creer_categorie_comptable("Bar", 200)
    for nom in ("Vin", "Bière"):
        creer_produit(nom, 600, taux_tva_pour_mille=200, categorie_comptable_id=bar)
    with Session(base) as session:
        chambre = Chambre(nom="101", position=1)
        reservation = Reservation(nom_occupant="Client Bar", statut=StatutReservation.parti)
        session.add_all([chambre, reservation])
        session.flush()
        session.add(
            Sejour(
                reservation_id=reservation.id,
                chambre_id=chambre.id,
                date_debut=date(2026, 11, 2),
                date_fin=date(2026, 11, 3),
                prix_nuit_centimes=11000,
            )
        )
        for libelle, quantite, prix, taux in (
            ("Vin", 1, 600, 200),
            ("biere", 2, 600, 200),
            ("Vin", 1, 1100, 100),  # vendu avant le changement de taux
            ("Saisie libre", 1, 2200, 100),
        ):
            session.add(
                Consommation(
                    reservation_id=reservation.id,
                    libelle=libelle,
                    quantite=quantite,
                    prix_unitaire_centimes=prix,
                    taux_tva_pour_mille=taux,
                )
            )
        session.commit()
        assert len(session.exec(select(Consommation)).all()) == 4

    rapport = charger_rapport_recettes(date(2026, 11, 1), date(2026, 11, 30))
    lignes = [
        (p.libelle.replace("\u202f", " "), p.quantite, p.ht_centimes, p.tva_centimes, p.ttc_centimes)
        for p in rapport.prestations
    ]
    assert lignes == [
        ("Hébergement", 1, 10000, 1000, 11000),
        ("Sans catégorie (TVA 10 %)", 1, 2000, 200, 2200),
        ("Bar", 3, 1500, 300, 1800),
        ("Bar (TVA 10 %)", 1, 1000, 100, 1100),
    ]
    assert rapport.total_prestations_ttc_centimes == rapport.recettes_ttc_centimes == 16100
    assert all(len(p.details) == 1 for p in rapport.prestations)
