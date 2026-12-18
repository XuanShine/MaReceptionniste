from __future__ import annotations

from datetime import date, timedelta
from io import BytesIO
from zipfile import ZipFile

import pytest
from sqlmodel import Session

from ma_receptionniste.administration import creer_hotel_avec_admin
from ma_receptionniste.analyses.exports import generer_excel_veille
from ma_receptionniste.analyses.veille import (
    ErreurVeille,
    charger_veille_tarifaire,
    creer_concurrent,
    definir_concurrent_actif,
    enregistrer_releve_tarif,
    importer_releves_csv,
    lister_concurrents,
    modele_csv_veille,
    modifier_concurrent,
    supprimer_concurrent,
)
from ma_receptionniste.models import Chambre, Reservation, Sejour, StatutReservation, TypeChambre
from ma_receptionniste.tenant import contexte_hotel


def test_veille_compset_csv_positionnement_et_rls(base) -> None:
    auj = date(2026, 12, 18)
    with Session(base) as session:
        tc = TypeChambre(libelle="Double", prix_defaut=100.0)
        session.add(tc)
        session.flush()
        ch = Chambre(nom="101", position=1, type_chambre_id=tc.id)
        session.add(ch)
        session.flush()
        res = Reservation(nom_occupant="Client Test", statut=StatutReservation.confirmee)
        session.add(res)
        session.flush()
        session.add(
            Sejour(
                reservation_id=res.id,
                chambre_id=ch.id,
                date_debut=auj,
                date_fin=auj + timedelta(days=2),
                prix_nuit_centimes=10000,
            )
        )
        session.commit()

    with pytest.raises(ErreurVeille):
        creer_concurrent("   ")
    c1 = creer_concurrent("Hôtel Rival", etoiles=4, distance_km=0.5)
    with pytest.raises(ErreurVeille):
        creer_concurrent("hotel rival")
    c1 = modifier_concurrent(c1.id, "Hôtel Rival Grand", etoiles=4, distance_km=0.8)
    assert c1.nom == "Hôtel Rival Grand"

    enregistrer_releve_tarif(c1.id, auj, prix_centimes=13000, date_releve=auj)
    enregistrer_releve_tarif(c1.id, auj + timedelta(days=1), complet=True, date_releve=auj)

    csv_txt = (
        "concurrent;date_sejour;prix;complet;type_chambre;remboursable;date_releve\n"
        f"Hôtel Deux;{auj.isoformat()};120,00;non;Standard;oui;{auj.isoformat()}\n"
        f"Hôtel Deux;{(auj + timedelta(days=1)).isoformat()};;oui;Standard;oui;{auj.isoformat()}\n"
        "Hôtel Erreur;date-invalide;100;non;Standard;oui;\n"
    )
    bilan = importer_releves_csv(csv_txt, date_releve_defaut=auj)
    assert bilan.importes == 2
    assert bilan.concurrents_crees == 1
    assert len(bilan.erreurs) == 1

    assert "concurrent;date_sejour" in modele_csv_veille()

    rapport = charger_veille_tarifaire(horizon_jours=30, aujourd_hui=auj)
    assert len(rapport.concurrents) == 2
    # Jour 0 : notre tarif 100 €, concurrents 120 € et 130 € -> médiane 125 €, sous-évalué (-20 %)
    j0 = rapport.lignes[0]
    assert j0.notre_tarif_centimes == 10000
    assert j0.mediane_compset_centimes == 12500
    assert j0.rang_tarifaire == "1/3"
    assert j0.signal == "Sous-évalué"
    # Jour 1 : les 2 concurrents complets -> Compression
    j1 = rapport.lignes[1]
    assert j1.nb_complets == 2
    assert j1.signal == "Compression"

    with ZipFile(BytesIO(generer_excel_veille(rapport))) as arch:
        assert "xl/worksheets/sheet1.xml" in arch.namelist()

    assert definir_concurrent_actif(c1.id, False) is True
    assert len(lister_concurrents(actifs_seulement=True)) == 1
    assert supprimer_concurrent(c1.id) is True

    # Isolation multi-tenant
    autre = creer_hotel_avec_admin(
        nom="Hôtel Veille Bis",
        slug="hotel-bis-veille",
        admin_email="bis-veille@example.com",
        admin_nom="Admin Bis",
        admin_mot_de_passe="SecretVeille2026!",
        verifier_droits=False,
    )
    with contexte_hotel(autre.hotel.id):
        assert lister_concurrents() == []
