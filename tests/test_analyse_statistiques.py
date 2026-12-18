from __future__ import annotations

from datetime import UTC, date, datetime
from io import BytesIO
from xml.etree import ElementTree
from zipfile import ZipFile

import pytest
from sqlmodel import Session

from ma_receptionniste.administration import creer_hotel_avec_admin
from ma_receptionniste.analyses.exports import generer_excel_statistiques
from ma_receptionniste.analyses.statistiques import (
    ErreurCommission,
    charger_statistiques,
    enregistrer_commission_canal,
    lister_commissions,
    supprimer_commission_canal,
)
from ma_receptionniste.models import (
    CategorieProduit,
    Chambre,
    Client,
    Consommation,
    ConsommationDate,
    Etiquette,
    Facture,
    Produit,
    Reservation,
    Sejour,
    SejourEtiquette,
    StatutReservation,
    TypeChambre,
    TypeDestinataire,
    TypeFacture,
)
from ma_receptionniste.tenant import contexte_hotel


def test_statistiques_completes_et_commissions(base) -> None:
    with Session(base) as session:
        t_std = TypeChambre(libelle="Standard", prix_defaut=100.0)
        t_sup = TypeChambre(libelle="Supérieure", prix_defaut=150.0)
        session.add_all([t_std, t_sup])
        session.flush()
        ch1 = Chambre(nom="301", position=1, etage=3, type_chambre_id=t_std.id)
        ch2 = Chambre(nom="302", position=2, etage=3, type_chambre_id=t_sup.id)
        cl = Client(nom="Dupont Fidèle", pays="France")
        etq = Etiquette(nom="Affaires", couleur="#1f4e5f")
        prod_pdj = Produit(
            nom="Petit-déjeuner",
            prix_unitaire_centimes=1400,
            recurrent=True,
            categorie=CategorieProduit.petit_dejeuner,
        )
        session.add_all([ch1, ch2, cl, etq, prod_pdj])
        session.flush()

        # Client récurrent : 1 séjour antérieur + 1 séjour en novembre
        r_old = Reservation(client_id=cl.id, partenaire="Direct", statut=StatutReservation.parti)
        r_nov = Reservation(
            client_id=cl.id,
            partenaire="Booking.com",
            statut=StatutReservation.parti,
            date_creation=datetime(2026, 10, 20, 10, 0, tzinfo=UTC),
        )
        r_ann = Reservation(
            nom_occupant="Annul Test",
            partenaire="Booking.com",
            statut=StatutReservation.annulee,
            date_creation=datetime(2026, 10, 25, 10, 0, tzinfo=UTC),
            annulee_le=datetime(2026, 11, 2, 10, 0, tzinfo=UTC),
            motif_annulation="Imprévu",
        )
        session.add_all([r_old, r_nov, r_ann])
        session.flush()
        s_nov = Sejour(
            reservation_id=r_nov.id,
            chambre_id=ch2.id,
            type_chambre_id=t_std.id,  # surclassement / écart type
            date_debut=date(2026, 11, 5),
            date_fin=date(2026, 11, 7),
            adultes=2,
            prix_nuit_centimes=12000,
        )
        session.add_all(
            [
                Sejour(
                    reservation_id=r_old.id,
                    chambre_id=ch1.id,
                    date_debut=date(2026, 9, 1),
                    date_fin=date(2026, 9, 2),
                    prix_nuit_centimes=10000,
                ),
                s_nov,
                Sejour(
                    reservation_id=r_ann.id,
                    chambre_id=ch1.id,
                    date_debut=date(2026, 11, 5),
                    date_fin=date(2026, 11, 6),
                    prix_nuit_centimes=10000,
                ),
            ]
        )
        session.flush()
        session.add(SejourEtiquette(sejour_id=s_nov.id, etiquette_id=etq.id))
        c_pdj = Consommation(
            reservation_id=r_nov.id,
            libelle="Petit-déjeuner",
            quantite=4,
            quantite_par_jour=2,
            prix_unitaire_centimes=1400,
            importee_wubook=True,
        )
        session.add(c_pdj)
        session.flush()
        session.add_all(
            [
                ConsommationDate(consommation_id=c_pdj.id, date=date(2026, 11, 5)),
                ConsommationDate(consommation_id=c_pdj.id, date=date(2026, 11, 6)),
                Facture(
                    reservation_id=r_nov.id,
                    numero=1,
                    cle_idempotence="stat-f1",
                    type_facture=TypeFacture.facture,
                    date_emission=date(2026, 11, 7),
                    date_echeance=date(2026, 11, 7),
                    nom_facture="F1",
                    destinataire_type=TypeDestinataire.professionnel,
                    destinataire_nom="ACME SAS",
                    destinataire_adresse="Paris",
                    hotel_taux_hebergement_pour_mille=100,
                    hotel_delai_paiement_jours=0,
                    taxe_sejour_centimes=0,
                    total_ht_centimes=26000,
                    total_tva_centimes=2600,
                    total_prestations_ttc_centimes=29600,
                    total_a_payer_centimes=29600,
                    montant_regle_centimes=29600,
                    solde_centimes=0,
                ),
            ]
        )
        session.commit()

    with pytest.raises(ErreurCommission):
        enregistrer_commission_canal("Booking.com", 1200)
    comm = enregistrer_commission_canal("Booking.com", 150)
    assert len(lister_commissions()) == 1

    rapport = charger_statistiques(date(2026, 11, 1), date(2026, 11, 30))
    assert rapport.ca_hebergement_total_centimes == 24000
    assert rapport.commissions_total_centimes == 3600
    assert rapport.ca_net_total_centimes == 20400
    assert rapport.par_canal[0].canal == "Booking.com"
    assert rapport.par_canal[0].annulations == 1
    assert rapport.par_canal[0].taux_annulation_pct == 50.0
    assert any(t.ecarts_type == 1 for t in rapport.par_type_chambre)
    assert len(rapport.par_chambre) == 2
    assert rapport.captation_petit_dejeuner.quantite_pdj == 4
    assert rapport.captation_petit_dejeuner.taux_captation_pct == 100.0
    assert rapport.par_etiquette[0].nom == "Affaires"
    assert rapport.annulations.nb_annulations == 1
    assert rapport.annulations.par_motif[0][0] == "Imprévu"
    assert rapport.clientele.nb_clients_recurrents == 1
    assert rapport.clientele.par_pays[0].pays == "France"
    pro = next(d for d in rapport.clientele.par_destinataire if d.libelle == "Professionnels")
    assert pro.factures == 1

    xlsx = generer_excel_statistiques(rapport)
    with ZipFile(BytesIO(xlsx)) as arch:
        wb = ElementTree.fromstring(arch.read("xl/workbook.xml"))
        ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
        assert [s.attrib["name"] for s in wb.iter(f"{ns}sheet")] == [
            "Canaux",
            "Types de chambres",
            "Produits",
            "Clientèle & Timing",
        ]

    assert supprimer_commission_canal(comm.id) is True

    # Isolation multi-tenant
    autre = creer_hotel_avec_admin(
        nom="Hôtel Stats Bis",
        slug="hotel-bis-stats",
        admin_email="bis-stat@example.com",
        admin_nom="Admin Bis",
        admin_mot_de_passe="SecretStats2026!",
        verifier_droits=False,
    )
    with contexte_hotel(autre.hotel.id):
        assert lister_commissions() == []
