from __future__ import annotations

from datetime import UTC, date, datetime
from io import BytesIO
from xml.etree import ElementTree
from zipfile import ZipFile

import pytest
from sqlmodel import Session

from ma_receptionniste.administration import creer_hotel_avec_admin
from ma_receptionniste.analyses.communs import decaler_annee
from ma_receptionniste.analyses.exports import generer_excel_pilotage
from ma_receptionniste.analyses.pilotage import (
    ErreurObjectif,
    charger_pilotage,
    enregistrer_objectif_mensuel,
    lister_objectifs_annee,
    supprimer_objectif_mensuel,
)
from ma_receptionniste.analyses.statistiques import enregistrer_commission_canal
from ma_receptionniste.models import (
    Chambre,
    Consommation,
    Evenement,
    ImportanceEvenement,
    Reservation,
    Sejour,
    StatutReservation,
)
from ma_receptionniste.tenant import contexte_hotel


def test_decaler_annee_29_fevrier() -> None:
    assert decaler_annee(date(2024, 2, 29), -1) == date(2023, 2, 28)
    assert decaler_annee(date(2024, 2, 29), 1) == date(2025, 2, 28)


def test_pilotage_kpis_objectifs_saisonnalite_et_export(base) -> None:
    with Session(base) as session:
        ch1 = Chambre(nom="101", position=1)
        ch2 = Chambre(nom="102", position=2)
        session.add_all([ch1, ch2])
        session.flush()

        # Blocage ch2 le 10/11/2026
        ev = Evenement(
            date_debut=date(2026, 11, 10),
            date_fin=date(2026, 11, 10),
            importance=ImportanceEvenement.bloquant,
            note="Travaux",
            bloquer_reservations=True,
            toutes_chambres=False,
            chambres=[ch2],
        )
        session.add(ev)

        r_2026 = Reservation(nom_occupant="Client 2026", partenaire="Booking.com", statut=StatutReservation.parti)
        r_2025 = Reservation(nom_occupant="Client 2025", partenaire="Direct", statut=StatutReservation.parti)
        session.add_all([r_2026, r_2025])
        session.flush()
        session.add_all(
            [
                Sejour(
                    reservation_id=r_2026.id,
                    chambre_id=ch1.id,
                    date_debut=date(2026, 11, 10),
                    date_fin=date(2026, 11, 12),
                    adultes=2,
                    enfants=1,
                    prix_nuit_centimes=10000,
                ),
                Consommation(
                    reservation_id=r_2026.id,
                    libelle="Bar",
                    quantite=2,
                    prix_unitaire_centimes=1000,
                    date=datetime(2026, 11, 10, 18, 0, tzinfo=UTC),
                ),
                Sejour(
                    reservation_id=r_2025.id,
                    chambre_id=ch1.id,
                    date_debut=date(2025, 11, 10),
                    date_fin=date(2025, 11, 11),
                    adultes=1,
                    prix_nuit_centimes=8000,
                ),
            ]
        )
        session.commit()

    # Commission Booking 15 %
    enregistrer_commission_canal("Booking.com", 150)

    # CRUD objectifs mensuels
    with pytest.raises(ErreurObjectif):
        enregistrer_objectif_mensuel(2026, 13, ca_hebergement_centimes=1000)
    with pytest.raises(ErreurObjectif):
        enregistrer_objectif_mensuel(2026, 11, taux_occupation_cible_dixiemes=1200)
    enregistrer_objectif_mensuel(
        2026,
        11,
        ca_hebergement_centimes=40000,
        ca_total_centimes=50000,
        taux_occupation_cible_dixiemes=500,
        adr_cible_centimes=11000,
    )
    assert len(lister_objectifs_annee(2026)) == 1

    rapport = charger_pilotage(
        date(2026, 11, 10),
        date(2026, 11, 11),
        comparaison="n_moins_1",
        aujourd_hui=date(2026, 12, 1),
    )
    ind = rapport.indicateurs
    # 2 jours × 2 chambres - 1 nuit bloquée = 3 vendables
    assert ind.nuits_vendables == 3
    assert ind.nuits_bloquees == 1
    assert ind.nuits_occupees == 2
    assert ind.nuits_vendues == 2
    assert ind.ca_hebergement_centimes == 20000
    assert ind.ca_consommations_centimes == 2000
    assert ind.commissions_centimes == 3000
    assert ind.ca_net_centimes == 17000
    assert ind.adr_centimes == 10000
    assert ind.revpar_centimes == round(20000 / 3)
    assert ind.trevpar_centimes == round(22000 / 3)
    assert ind.net_revpar_centimes == round(17000 / 3)
    assert ind.indice_occupation == 3.0
    assert ind.manque_a_gagner_blocage_centimes == 10000
    assert rapport.delta_ca_total_centimes == 14000  # 22000 - 8000
    assert rapport.objectif.renseigne is True
    assert len(rapport.par_jour_semaine) == 7
    assert len(rapport.semaine_vs_weekend) == 2
    assert len(rapport.saisonnalite_annuelle) == 12

    xlsx = generer_excel_pilotage(rapport)
    with ZipFile(BytesIO(xlsx)) as arch:
        wb = ElementTree.fromstring(arch.read("xl/workbook.xml"))
        ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
        assert [s.attrib["name"] for s in wb.iter(f"{ns}sheet")] == ["Synthèse", "Jours de semaine", "Saisonnalité"]

    assert supprimer_objectif_mensuel(2026, 11) is True
    assert lister_objectifs_annee(2026) == []


def test_pilotage_isolation_rls(base, hotel_defaut_id: int) -> None:
    del base
    with contexte_hotel(hotel_defaut_id):
        enregistrer_objectif_mensuel(2026, 5, ca_hebergement_centimes=100000)

    autre = creer_hotel_avec_admin(
        nom="Hôtel Bis",
        slug="hotel-bis-pilotage",
        admin_email="bis-pil@example.com",
        admin_nom="Admin Bis",
        admin_mot_de_passe="SecretPilotage2026!",
        verifier_droits=False,
    )
    with contexte_hotel(autre.hotel.id):
        assert lister_objectifs_annee(2026) == []


def test_pilotage_taxes_forfait_nuitee_et_saisonnalite_volume(base) -> None:
    from datetime import timedelta

    from ma_receptionniste.models import (
        ModeCalculTaxeSejour,
        SejourTaxeSejour,
        SejourTaxeSejourDate,
        StatutCollecteTaxe,
    )
    from ma_receptionniste.taxes_sejour import creer_taxe_sejour

    taxe_id = creer_taxe_sejour("Taxe séjour test", 200, par_defaut=False)

    with Session(base) as session:
        ch = Chambre(nom="201", position=1)
        session.add(ch)
        session.flush()

        # Séjour à cheval sur fin novembre / début décembre avec taxe forfait + taxe par nuit datée
        r_tax = Reservation(nom_occupant="Client Taxe", statut=StatutReservation.parti)
        session.add(r_tax)
        session.flush()
        s_tax = Sejour(
            reservation_id=r_tax.id,
            chambre_id=ch.id,
            date_debut=date(2026, 11, 29),
            date_fin=date(2026, 12, 3),  # 4 nuits : 2 en nov, 2 en déc
            adultes=2,
            prix_nuit_centimes=10000,
            montant_total_centimes=40001,  # reste 1 centime réparti sur 1re nuit (nov)
        )
        session.add(s_tax)
        session.flush()
        t_nuit = SejourTaxeSejour(
            sejour_id=s_tax.id,
            taxe_sejour_id=taxe_id,
            libelle="Taxe nuit",
            prix_unitaire_centimes=200,
            mode_calcul=ModeCalculTaxeSejour.par_adulte_et_nuit,
            quantite_par_nuit=2,
            quantite=8,
            statut_collecte=StatutCollecteTaxe.a_collecter,
        )
        t_forfait = SejourTaxeSejour(
            sejour_id=s_tax.id,
            taxe_sejour_id=taxe_id,
            libelle="Taxe forfait",
            prix_unitaire_centimes=1000,
            mode_calcul=ModeCalculTaxeSejour.forfait_sejour,
            quantite_par_nuit=0,
            quantite=1,
            statut_collecte=StatutCollecteTaxe.a_collecter,
        )
        session.add_all([t_nuit, t_forfait])
        session.flush()
        # 1 seule nuit datée en décembre sur t_nuit
        session.add(SejourTaxeSejourDate(sejour_taxe_sejour_id=t_nuit.id, date=date(2026, 12, 1)))

        # Volume multi-années (180 séjours sur 2025-2026)
        for i in range(180):
            d_arr = date(2025, 1, 1) + timedelta(days=i * 4)
            if date(2026, 11, 25) <= d_arr <= date(2026, 12, 5):
                continue
            r_b = Reservation(nom_occupant=f"Sais {i}", statut=StatutReservation.parti)
            session.add(r_b)
            session.flush()
            session.add(
                Sejour(
                    reservation_id=r_b.id,
                    chambre_id=ch.id,
                    date_debut=d_arr,
                    date_fin=d_arr + timedelta(days=1),
                    prix_nuit_centimes=9000,
                )
            )
        session.commit()

    rapport = charger_pilotage(
        date(2026, 12, 1),
        date(2026, 12, 2),
        comparaison="n_moins_1",
        aujourd_hui=date(2026, 12, 18),
    )
    # 2 nuits en déc : 2 × 10000 = 20000 (le reste de 1 centime était sur la nuit du 29/11)
    assert rapport.indicateurs.ca_hebergement_centimes == 20000
    # Taxe forfait proratisée (1000 * 2/4 = 500) + 1 nuit datée (2 * 200 = 400) = 900
    assert rapport.indicateurs.ca_taxe_sejour_centimes == 900
    # Vérifier la saisonnalité 2026 vs 2025 sur décembre
    dec = next(m for m in rapport.saisonnalite_annuelle if m.mois == 12)
    assert dec.ca_hebergement_centimes > 0
    assert dec.ca_hebergement_n1_centimes > 0
