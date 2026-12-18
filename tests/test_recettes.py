from __future__ import annotations

from datetime import UTC, date, datetime
from io import BytesIO
from uuid import uuid4
from xml.etree import ElementTree
from zipfile import ZipFile

import pytest
from sqlmodel import Session, select

from ma_receptionniste import db
from ma_receptionniste.administration import creer_hotel_avec_admin
from ma_receptionniste.auth import register_user
from ma_receptionniste.facturation import (
    PdfIndisponible,
    annuler_facture_par_avoir,
    destinataire_de_sejour,
    emettre_facture,
    format_euros,
    preparer_apercu,
)
from ma_receptionniste.models import (
    Chambre,
    Client,
    Consommation,
    IdentiteFacturation,
    ModeReglement,
    RegimeTVA,
    Reglement,
    Reservation,
    Sejour,
    SejourTaxeSejour,
    StatutCollecteTaxe,
    StatutReservation,
    TypeChambre,
)
from ma_receptionniste.recettes import (
    charger_rapport_recettes,
    decaler_mois,
    libelle_periode,
    mention_generation,
    periode_annee_courante,
    periode_annee_precedente,
    periode_mois_courant,
    periode_mois_precedent,
    slug_periode,
)
from ma_receptionniste.recettes_exports import _odt_content_xml, generer_excel_recettes, generer_pdf_recettes
from ma_receptionniste.taxes_sejour import creer_taxe_sejour
from ma_receptionniste.tenant import contexte_hotel


def _preparer_identite(session: Session, *, taux_heb: int = 100) -> None:
    identite = session.exec(select(IdentiteFacturation)).one()
    identite.nom_commercial = "Hôtel Panorama"
    identite.denomination = "Hôtel Panorama SAS"
    identite.adresse_siege = "12 rue des Alpes, 06000 Nice"
    identite.siren = "123456789"
    identite.siret = "12345678900012"
    identite.regime_tva = RegimeTVA.assujetti
    identite.taux_hebergement_pour_mille = taux_heb
    session.add(identite)


def _utc(jour: date, heure: int = 12, minute: int = 0) -> datetime:
    return datetime(jour.year, jour.month, jour.day, heure, minute, tzinfo=UTC)


def test_helpers_periodes_et_libelles() -> None:
    assert periode_mois_precedent(date(2026, 12, 17)) == (date(2026, 11, 1), date(2026, 11, 30))
    assert periode_mois_precedent(date(2026, 1, 5)) == (date(2025, 12, 1), date(2025, 12, 31))
    assert periode_mois_courant(date(2026, 2, 10)) == (date(2026, 2, 1), date(2026, 2, 28))
    assert periode_annee_courante(date(2026, 7, 14)) == (date(2026, 1, 1), date(2026, 12, 31))
    assert periode_annee_precedente(date(2026, 7, 14)) == (date(2025, 1, 1), date(2025, 12, 31))
    assert decaler_mois(date(2026, 1, 1), -1) == (date(2025, 12, 1), date(2025, 12, 31))
    assert decaler_mois(date(2026, 12, 1), 1) == (date(2027, 1, 1), date(2027, 1, 31))

    assert libelle_periode(date(2026, 11, 1), date(2026, 11, 30)) == "Novembre 2026"
    assert libelle_periode(date(2026, 1, 1), date(2026, 12, 31)) == "Année 2026"
    assert libelle_periode(date(2026, 11, 5), date(2026, 11, 5)) == "05/11/2026"
    assert libelle_periode(date(2026, 11, 5), date(2026, 11, 12)) == "Du 05/11/2026 au 12/11/2026"

    assert slug_periode(date(2026, 11, 1), date(2026, 11, 30)) == "2026-11"
    assert slug_periode(date(2026, 1, 1), date(2026, 12, 31)) == "2026"
    assert slug_periode(date(2026, 11, 5), date(2026, 11, 12)) == "2026-11-05-au-2026-11-12"

    mention = mention_generation(datetime(2026, 12, 17, 14, 35))
    assert mention == "Rapport généré le 17/12/2026 à 14h35"
    assert "Soldes actualisés" not in mention

    with pytest.raises(ValueError):
        charger_rapport_recettes(date(2026, 11, 1), None)
    with pytest.raises(ValueError):
        charger_rapport_recettes(date(2026, 11, 30), date(2026, 11, 1))


def test_statuts_factures_avoirs_et_non_double_comptabilisation(base) -> None:
    with Session(base) as session:
        _preparer_identite(session, taux_heb=100)
        admin = register_user(session, "recettes@hotel.fr", "Admin", "Secret123!", est_admin=True)
        type_ch = TypeChambre(libelle="Double", prix_defaut=110.0)
        session.add(type_ch)
        session.flush()
        ch1 = Chambre(nom="101", position=1, type_chambre_id=type_ch.id)
        ch2 = Chambre(nom="102", position=2, type_chambre_id=type_ch.id)
        ch3 = Chambre(nom="103", position=3, type_chambre_id=type_ch.id)
        ch4 = Chambre(nom="104", position=4, type_chambre_id=type_ch.id)
        ch5 = Chambre(nom="105", position=5, type_chambre_id=type_ch.id)
        ch6 = Chambre(nom="106", position=6, type_chambre_id=type_ch.id)
        ch7 = Chambre(nom="107", position=7, type_chambre_id=type_ch.id)
        session.add_all([ch1, ch2, ch3, ch4, ch5, ch6, ch7])
        session.flush()

        # 1. Option / Devis -> exclue même avec règlement et consommation
        r_opt = Reservation(nom_occupant="Option Client", statut=StatutReservation.option_devis)
        # 2. Confirmée -> exclue même avec règlement
        r_conf = Reservation(nom_occupant="Confirmée Client", statut=StatutReservation.confirmee)
        # 3. En cours sans facture -> incluse (220 €)
        r_enc = Reservation(nom_occupant="EnCours Client", statut=StatutReservation.en_cours)
        # 4. Parti AVEC facture émise -> incluse 1 seule fois (330 € + 24 € = 354 €)
        c_parti = Client(nom="Parti Client", adresse="1 rue Test")
        session.add(c_parti)
        session.flush()
        r_parti = Reservation(client_id=c_parti.id, nom_occupant="Parti Client", statut=StatutReservation.parti)
        # 5. Annulée SANS facture -> exclue même avec séjour et acompte
        r_ann_sans = Reservation(nom_occupant="Annulée Sans Facture", statut=StatutReservation.annulee)
        # 6. Annulée AVEC facture puis annulée par avoir à 100 % -> exclue
        c_ann_avoir = Client(nom="Annulée Avoir Total", adresse="2 rue Test")
        session.add(c_ann_avoir)
        session.flush()
        r_ann_avoir = Reservation(
            client_id=c_ann_avoir.id, nom_occupant="Annulée Avoir Total", statut=StatutReservation.annulee
        )
        # 7. No-show AVEC facture remplacée (100 € -> remplacée par 88 €)
        c_ns = Client(nom="NoShow Facturé", adresse="3 rue Test")
        session.add(c_ns)
        session.flush()
        r_ns = Reservation(client_id=c_ns.id, nom_occupant="NoShow Facturé", statut=StatutReservation.no_show)
        # 8. Annulée : facture 100 € annulée par avoir, puis refacturée 55 € frais d'annulation
        c_ann_frais = Client(nom="Annulée Frais", adresse="4 rue Test")
        session.add(c_ann_frais)
        session.flush()
        r_ann_frais = Reservation(
            client_id=c_ann_frais.id, nom_occupant="Annulée Frais", statut=StatutReservation.annulee
        )

        session.add_all([r_opt, r_conf, r_enc, r_parti, r_ann_sans, r_ann_avoir, r_ns, r_ann_frais])
        session.flush()

        session.add_all(
            [
                Sejour(
                    reservation_id=r_opt.id,
                    chambre_id=ch1.id,
                    date_debut=date(2026, 11, 2),
                    date_fin=date(2026, 11, 4),
                    prix_nuit_centimes=10000,
                ),
                Sejour(
                    reservation_id=r_conf.id,
                    chambre_id=ch2.id,
                    date_debut=date(2026, 11, 3),
                    date_fin=date(2026, 11, 5),
                    prix_nuit_centimes=10000,
                ),
                Sejour(
                    reservation_id=r_enc.id,
                    chambre_id=ch3.id,
                    date_debut=date(2026, 11, 10),
                    date_fin=date(2026, 11, 12),
                    prix_nuit_centimes=11000,
                ),
                Sejour(
                    reservation_id=r_parti.id,
                    chambre_id=ch4.id,
                    date_debut=date(2026, 11, 12),
                    date_fin=date(2026, 11, 15),
                    prix_nuit_centimes=11000,
                ),
                Sejour(
                    reservation_id=r_ann_sans.id,
                    chambre_id=ch5.id,
                    date_debut=date(2026, 11, 15),
                    date_fin=date(2026, 11, 16),
                    prix_nuit_centimes=10000,
                ),
                Sejour(
                    reservation_id=r_ann_avoir.id,
                    chambre_id=ch6.id,
                    date_debut=date(2026, 11, 18),
                    date_fin=date(2026, 11, 19),
                    prix_nuit_centimes=11000,
                ),
                Sejour(
                    reservation_id=r_ns.id,
                    chambre_id=ch7.id,
                    date_debut=date(2026, 11, 20),
                    date_fin=date(2026, 11, 21),
                    prix_nuit_centimes=10000,
                ),
                Sejour(
                    reservation_id=r_ann_frais.id,
                    chambre_id=ch1.id,
                    date_debut=date(2026, 11, 22),
                    date_fin=date(2026, 11, 23),
                    prix_nuit_centimes=10000,
                ),
            ]
        )
        session.flush()
        session.add_all(
            [
                Consommation(
                    reservation_id=r_opt.id,
                    libelle="Bar",
                    quantite=1,
                    prix_unitaire_centimes=1000,
                    taux_tva_pour_mille=200,
                ),
                Consommation(
                    reservation_id=r_parti.id,
                    libelle="Boisson",
                    quantite=2,
                    prix_unitaire_centimes=1200,
                    taux_tva_pour_mille=200,
                ),
                Reglement(reservation_id=r_opt.id, mode=ModeReglement.carte.value, montant_centimes=5000),
                Reglement(reservation_id=r_conf.id, mode=ModeReglement.carte.value, montant_centimes=5000),
                Reglement(reservation_id=r_ann_sans.id, mode=ModeReglement.carte.value, montant_centimes=3000),
                Reglement(reservation_id=r_parti.id, mode=ModeReglement.carte.value, montant_centimes=35400),
            ]
        )
        session.commit()
        admin_id = admin.id
        r_parti_id = r_parti.id
        r_ann_avoir_id = r_ann_avoir.id
        r_ns_id = r_ns.id
        r_ann_frais_id = r_ann_frais.id

    # Émettre facture pour Parti
    f_parti = emettre_facture(
        preparer_apercu(r_parti_id, destinataire_de_sejour(r_parti_id)), uuid4(), user_id=admin_id
    )
    assert f_parti.totaux.total_a_payer_centimes == 35400

    # Émettre facture puis avoir total pour Annulée Avoir Total
    f_ann_avoir = emettre_facture(
        preparer_apercu(r_ann_avoir_id, destinataire_de_sejour(r_ann_avoir_id)), uuid4(), user_id=admin_id
    )
    annuler_facture_par_avoir(f_ann_avoir.id, uuid4(), user_id=admin_id)

    # Émettre facture 100 € sur No-show puis la remplacer par 88 €
    f_ns_1 = emettre_facture(preparer_apercu(r_ns_id, destinataire_de_sejour(r_ns_id)), uuid4(), user_id=admin_id)
    with Session(base) as session:
        sej_ns = session.exec(select(Sejour).where(Sejour.reservation_id == r_ns_id)).one()
        sej_ns.prix_nuit_centimes = 8800
        session.add(sej_ns)
        session.commit()
    emettre_facture(
        preparer_apercu(r_ns_id, destinataire_de_sejour(r_ns_id), remplace_id=f_ns_1.id),
        uuid4(),
        user_id=admin_id,
    )

    # Annulée Frais : facture 100 €, avoir, puis frais d'annulation 55 €
    f_frais_1 = emettre_facture(
        preparer_apercu(r_ann_frais_id, destinataire_de_sejour(r_ann_frais_id)), uuid4(), user_id=admin_id
    )
    annuler_facture_par_avoir(f_frais_1.id, uuid4(), user_id=admin_id)
    with Session(base) as session:
        sej_frais = session.exec(select(Sejour).where(Sejour.reservation_id == r_ann_frais_id)).one()
        sej_frais.prix_nuit_centimes = 5500
        session.add(sej_frais)
        session.commit()
    emettre_facture(
        preparer_apercu(r_ann_frais_id, destinataire_de_sejour(r_ann_frais_id)), uuid4(), user_id=admin_id
    )

    rapport = charger_rapport_recettes(
        date(2026, 11, 1), date(2026, 11, 30), maintenant=datetime(2026, 12, 17, 14, 35)
    )

    # Uniquement r_enc (220 €), r_parti (354 €), r_ns (88 €), r_ann_frais (55 €)
    assert rapport.nb_reservations == 4
    clients = {r.client for r in rapport.reservations}
    assert clients == {"EnCours Client", "Parti Client", "NoShow Facturé", "Annulée Frais"}

    # Hébergement : 22000 + 33000 + 8800 + 5500 = 69300 TTC (10% TVA -> 63000 HT + 6300 TVA)
    # Boisson : 2400 TTC (20% TVA -> 2000 HT + 400 TVA)
    assert rapport.recettes_ttc_centimes == 71700
    assert rapport.recettes_ht_centimes == 65000
    assert rapport.recettes_tva_centimes == 6700
    assert rapport.total_prestations_ttc_centimes == 71700
    assert rapport.total_tva_ttc_centimes == 71700

    # Règlements : uniquement celui de r_parti (35400), pas ceux de r_opt, r_conf, r_ann_sans
    assert rapport.total_reglements_nombre == 1
    assert rapport.total_reglements_centimes == 35400

    # Restes : r_enc (22000) + r_ns (8800) + r_ann_frais (5500) = 36300
    par_cle = {ligne.cle: ligne.montant_centimes for ligne in rapport.restes_par_statut}
    assert par_cle == {
        "en_cours": 22000,
        "parti": 0,
        "annulee": 5500,
        "no_show": 8800,
    }
    assert rapport.total_reste_periode_centimes == 36300


def test_rattachement_date_arrivee_multi_sejours_et_reglements_decales(base) -> None:
    with Session(base) as session:
        _preparer_identite(session, taux_heb=100)
        ch1 = Chambre(nom="201", position=1)
        ch2 = Chambre(nom="202", position=2)
        session.add_all([ch1, ch2])
        session.flush()

        # Séjour à cheval 29 nov -> 3 déc (4 nuits à 100 €) + 2e séjour 2 déc -> 4 déc (2 nuits à 50 €)
        # Première arrivée = 29 novembre -> tout doit être rattaché à novembre !
        res = Reservation(nom_occupant="Multi Cheval", statut=StatutReservation.parti)
        session.add(res)
        session.flush()
        session.add_all(
            [
                Sejour(
                    reservation_id=res.id,
                    chambre_id=ch1.id,
                    date_debut=date(2026, 11, 29),
                    date_fin=date(2026, 12, 3),
                    prix_nuit_centimes=10000,
                ),
                Sejour(
                    reservation_id=res.id,
                    chambre_id=ch2.id,
                    date_debut=date(2026, 12, 2),
                    date_fin=date(2026, 12, 4),
                    prix_nuit_centimes=5000,
                ),
                # Acompte en septembre, paiement en novembre, solde en décembre, puis remboursement en décembre
                Reglement(
                    reservation_id=res.id,
                    mode=ModeReglement.virement.value,
                    montant_centimes=10000,
                    date=_utc(date(2026, 9, 15)),
                ),
                Reglement(
                    reservation_id=res.id,
                    mode=ModeReglement.carte.value,
                    montant_centimes=20000,
                    date=_utc(date(2026, 11, 29)),
                ),
                Reglement(
                    reservation_id=res.id,
                    mode=ModeReglement.especes.value,
                    montant_centimes=25000,
                    date=_utc(date(2026, 12, 3)),
                ),
                Reglement(
                    reservation_id=res.id,
                    mode=ModeReglement.especes.value,
                    montant_centimes=-5000,
                    date=_utc(date(2026, 12, 4)),
                ),
            ]
        )
        session.commit()

    nov = charger_rapport_recettes(date(2026, 11, 1), date(2026, 11, 30))
    dec = charger_rapport_recettes(date(2026, 12, 1), date(2026, 12, 31))

    assert nov.nb_reservations == 1
    assert nov.recettes_ttc_centimes == 50000
    assert nov.prestations[0].quantite == 6
    assert nov.total_reglements_nombre == 4
    assert nov.total_reglements_centimes == 50000
    modes = {m.code: m.montant_centimes for m in nov.reglements_par_mode}
    assert modes == {"virement": 10000, "carte": 20000, "especes": 20000}
    assert nov.total_reste_periode_centimes == 0

    # Décembre ne doit rien contenir
    assert dec.nb_reservations == 0
    assert dec.recettes_ttc_centimes == 0
    assert dec.total_reglements_centimes == 0


def test_multi_taux_tva_discount_et_taxes_sejour_collecteurs(base) -> None:
    taxe_id = creer_taxe_sejour("Taxe métropole", 200, par_defaut=False)
    with Session(base) as session:
        _preparer_identite(session, taux_heb=100)
        ch1 = Chambre(nom="301", position=1)
        ch2 = Chambre(nom="302", position=2)
        session.add_all([ch1, ch2])
        session.flush()

        r1 = Reservation(nom_occupant="Client Multi TVA", statut=StatutReservation.en_cours)
        r2 = Reservation(nom_occupant="Client OTA Exonéré", statut=StatutReservation.parti)
        session.add_all([r1, r2])
        session.flush()

        s1 = Sejour(
            reservation_id=r1.id,
            chambre_id=ch1.id,
            date_debut=date(2026, 10, 10),
            date_fin=date(2026, 10, 12),
            adultes=2,
            prix_nuit_centimes=11000,
        )
        s2 = Sejour(
            reservation_id=r2.id,
            chambre_id=ch2.id,
            date_debut=date(2026, 10, 15),
            date_fin=date(2026, 10, 17),
            adultes=1,
            prix_nuit_centimes=11000,
        )
        session.add_all([s1, s2])
        session.flush()

        session.add_all(
            [
                # Taxe à collecter par l'établissement : 4 × 200 = 800
                SejourTaxeSejour(
                    sejour_id=s1.id,
                    taxe_sejour_id=taxe_id,
                    libelle="Taxe métropole",
                    prix_unitaire_centimes=200,
                    quantite_par_nuit=2,
                    quantite=4,
                    statut_collecte=StatutCollecteTaxe.a_collecter,
                ),
                # Taxe collectée par OTA : 2 × 200 = 400 (doit apparaître en section D, pas en reste client)
                SejourTaxeSejour(
                    sejour_id=s2.id,
                    taxe_sejour_id=taxe_id,
                    libelle="Taxe métropole",
                    prix_unitaire_centimes=200,
                    quantite_par_nuit=1,
                    quantite=2,
                    statut_collecte=StatutCollecteTaxe.collectee_ota,
                ),
                # Taxe exonérée : 0
                SejourTaxeSejour(
                    sejour_id=s2.id,
                    taxe_sejour_id=taxe_id,
                    libelle="Taxe exonérée",
                    prix_unitaire_centimes=200,
                    quantite_par_nuit=1,
                    quantite=2,
                    statut_collecte=StatutCollecteTaxe.exoneree,
                    motif_exoneration="Mineur",
                ),
                # Consommations multi-taux + remise négative
                Consommation(
                    reservation_id=r1.id,
                    libelle="Petit-déjeuner",
                    quantite=4,
                    prix_unitaire_centimes=1100,
                    taux_tva_pour_mille=100,
                ),
                Consommation(
                    reservation_id=r1.id,
                    libelle="Champagne",
                    quantite=1,
                    prix_unitaire_centimes=6000,
                    taux_tva_pour_mille=200,
                ),
                Consommation(
                    reservation_id=r1.id,
                    libelle="Épicerie",
                    quantite=1,
                    prix_unitaire_centimes=1055,
                    taux_tva_pour_mille=55,
                ),
                Consommation(
                    reservation_id=r1.id,
                    libelle="Assurance",
                    quantite=1,
                    prix_unitaire_centimes=500,
                    taux_tva_pour_mille=0,
                ),
                Consommation(
                    reservation_id=r1.id,
                    libelle="Discount",
                    quantite=1,
                    prix_unitaire_centimes=-1100,
                    taux_tva_pour_mille=100,
                ),
                # r2 paye exactement sa chambre (22000) sans payer la taxe collectée par OTA
                Reglement(reservation_id=r2.id, mode=ModeReglement.ota.value, montant_centimes=22000),
            ]
        )
        session.commit()
        r2_id = r2.id

    rapport = charger_rapport_recettes(date(2026, 10, 1), date(2026, 10, 31))

    # Réconciliation globale
    assert rapport.recettes_ht_centimes + rapport.recettes_tva_centimes == rapport.recettes_ttc_centimes
    assert rapport.recettes_ht_centimes == rapport.total_prestations_ht_centimes == rapport.total_tva_base_ht_centimes
    assert rapport.recettes_tva_centimes == rapport.total_prestations_tva_centimes == rapport.total_tva_montant_centimes
    assert rapport.recettes_ttc_centimes == rapport.total_prestations_ttc_centimes == rapport.total_tva_ttc_centimes

    # Prestations : Hébergement en premier
    assert rapport.prestations[0].libelle == "Hébergement"
    assert rapport.prestations[0].ttc_centimes == 44000

    # Ventilation par taux : 0%, 5.5%, 10%, 20%
    par_taux = {v.taux_tva_pour_mille: v for v in rapport.ventilations_tva}
    assert list(par_taux) == [0, 55, 100, 200]
    assert par_taux[0].montant_tva_centimes == 0
    assert par_taux[55].base_ht_centimes == 1000
    assert par_taux[55].montant_tva_centimes == 55
    assert par_taux[200].base_ht_centimes == 5000
    assert par_taux[200].montant_tva_centimes == 1000
    # 10% : 44000 + 4400 - 1100 = 47300 TTC -> 43000 HT + 4300 TVA
    assert par_taux[100].base_ht_centimes == 43000
    assert par_taux[100].montant_tva_centimes == 4300

    # Taxe de séjour par collecteur
    assert [t.libelle for t in rapport.taxes_sejour] == ["Établissement", "Plateformes de réservation"]
    assert rapport.taxe_sejour_etablissement_centimes == 800
    assert rapport.taxe_sejour_plateformes_centimes == 400
    assert rapport.taxe_sejour_centimes == 1200

    # r2 a tout réglé (la taxe OTA n'est pas due par le client à l'hôtel)
    r2_detail = next(r for r in rapport.reservations if r.reservation_id == r2_id)
    assert r2_detail.total_du_centimes == 22000
    assert r2_detail.reste_centimes == 0


def test_restes_trop_percus_cumul_annuel_impayes_anterieurs_et_actualisation(base) -> None:
    with Session(base) as session:
        _preparer_identite(session, taux_heb=100)
        ch = Chambre(nom="401", position=1)
        session.add(ch)
        session.flush()

        # Impayé année antérieure (décembre 2025) : 350 €
        r_2025 = Reservation(nom_occupant="Impayé 2025", statut=StatutReservation.parti)
        # Impayé antérieur dans la même année (août 2026) : 1240 €
        r_aout = Reservation(nom_occupant="Impayé Août", statut=StatutReservation.parti)
        # Novembre 2026 : Dupont (500/300 -> 200), Martin (300/350 -> 0), Durand (400/400 -> 0)
        r_dupont = Reservation(nom_occupant="Dupont", statut=StatutReservation.en_cours)
        r_martin = Reservation(nom_occupant="Martin", statut=StatutReservation.parti)
        r_durand = Reservation(nom_occupant="Durand", statut=StatutReservation.parti)
        session.add_all([r_2025, r_aout, r_dupont, r_martin, r_durand])
        session.flush()

        session.add_all(
            [
                Sejour(
                    reservation_id=r_2025.id,
                    chambre_id=ch.id,
                    date_debut=date(2025, 12, 10),
                    date_fin=date(2025, 12, 12),
                    montant_total_centimes=35000,
                ),
                Sejour(
                    reservation_id=r_aout.id,
                    chambre_id=ch.id,
                    date_debut=date(2026, 8, 5),
                    date_fin=date(2026, 8, 10),
                    montant_total_centimes=124000,
                ),
                Sejour(
                    reservation_id=r_dupont.id,
                    chambre_id=ch.id,
                    date_debut=date(2026, 11, 4),
                    date_fin=date(2026, 11, 6),
                    montant_total_centimes=50000,
                ),
                Sejour(
                    reservation_id=r_martin.id,
                    chambre_id=ch.id,
                    date_debut=date(2026, 11, 8),
                    date_fin=date(2026, 11, 10),
                    montant_total_centimes=30000,
                ),
                Sejour(
                    reservation_id=r_durand.id,
                    chambre_id=ch.id,
                    date_debut=date(2026, 11, 12),
                    date_fin=date(2026, 11, 14),
                    montant_total_centimes=40000,
                ),
            ]
        )
        session.flush()
        session.add_all(
            [
                Reglement(reservation_id=r_dupont.id, mode=ModeReglement.carte.value, montant_centimes=30000),
                Reglement(reservation_id=r_martin.id, mode=ModeReglement.carte.value, montant_centimes=35000),
                Reglement(reservation_id=r_durand.id, mode=ModeReglement.carte.value, montant_centimes=40000),
            ]
        )
        session.commit()
        r_dupont_id = r_dupont.id

    nov = charger_rapport_recettes(date(2026, 11, 1), date(2026, 11, 30))
    # Trop-perçu de Martin (50 €) ne compense PAS la dette de Dupont (200 €)
    assert nov.total_reste_periode_centimes == 20000
    assert [d.client for d in nov.details_reste_periode] == ["Dupont"]
    # Cumul annuel = Août (1240 €) + Novembre (200 €) = 1440 €
    assert nov.total_reste_cumul_annuel_centimes == 144000
    assert {d.client for d in nov.details_reste_cumul_annuel} == {"Impayé Août", "Dupont"}
    # Impayés des années antérieures = Décembre 2025 (350 €)
    assert nov.total_impayes_anterieurs_centimes == 35000
    assert [d.client for d in nov.details_impayes_anterieurs] == ["Impayé 2025"]

    # Période vide (octobre 2026) doit quand même refléter cumul annuel (Août 1240 €) et impayés antérieurs (350 €)
    oct = charger_rapport_recettes(date(2026, 10, 1), date(2026, 10, 31))
    assert oct.nb_reservations == 0
    assert oct.total_reste_periode_centimes == 0
    assert oct.total_reste_cumul_annuel_centimes == 124000
    assert oct.total_impayes_anterieurs_centimes == 35000

    # Règlement tardif en décembre pour Dupont -> actualisation immédiate sur novembre
    with Session(base) as session:
        session.add(
            Reglement(
                reservation_id=r_dupont_id,
                mode=ModeReglement.virement.value,
                montant_centimes=20000,
                date=_utc(date(2026, 12, 10)),
            )
        )
        session.commit()

    nov_maj = charger_rapport_recettes(date(2026, 11, 1), date(2026, 11, 30))
    assert nov_maj.total_reste_periode_centimes == 0
    assert nov_maj.total_reste_cumul_annuel_centimes == 124000
    # Le règlement de décembre est rattaché à l'arrivée de novembre
    assert nov_maj.total_reglements_centimes == 125000


def test_isolation_multitenant_rls_recettes(base, hotel_defaut_id: int) -> None:
    creation_b = creer_hotel_avec_admin(
        nom="Hôtel Rivage",
        slug="hotel-rivage",
        admin_email="admin@hotel-rivage.fr",
        admin_nom="Admin Rivage",
        admin_mot_de_passe="SecretRivage2026!",
        verifier_droits=False,
    )
    hotel_a = hotel_defaut_id
    hotel_b = creation_b.hotel.id
    assert hotel_b is not None and hotel_b != hotel_a

    with contexte_hotel(hotel_a):
        with db.get_session(hotel_a) as session_a:
            _preparer_identite(session_a, taux_heb=100)
            ch_a = Chambre(nom="A1", position=1)
            session_a.add(ch_a)
            session_a.flush()
            res_a = Reservation(nom_occupant="Client Hotel A", statut=StatutReservation.parti)
            session_a.add(res_a)
            session_a.flush()
            session_a.add(
                Sejour(
                    reservation_id=res_a.id,
                    chambre_id=ch_a.id,
                    date_debut=date(2026, 11, 5),
                    date_fin=date(2026, 11, 7),
                    montant_total_centimes=20000,
                )
            )
            session_a.commit()

    with contexte_hotel(hotel_b):
        with db.get_session(hotel_b) as session_b:
            _preparer_identite(session_b, taux_heb=100)
            ch_b = Chambre(nom="B1", position=1)
            session_b.add(ch_b)
            session_b.flush()
            res_b_nov = Reservation(nom_occupant="Client Hotel B", statut=StatutReservation.parti)
            res_b_2025 = Reservation(nom_occupant="Impayé Hotel B 2025", statut=StatutReservation.parti)
            session_b.add_all([res_b_nov, res_b_2025])
            session_b.flush()
            session_b.add_all(
                [
                    Sejour(
                        reservation_id=res_b_nov.id,
                        chambre_id=ch_b.id,
                        date_debut=date(2026, 11, 5),
                        date_fin=date(2026, 11, 7),
                        montant_total_centimes=90000,
                    ),
                    Sejour(
                        reservation_id=res_b_2025.id,
                        chambre_id=ch_b.id,
                        date_debut=date(2025, 6, 1),
                        date_fin=date(2025, 6, 3),
                        montant_total_centimes=75000,
                    ),
                ]
            )
            session_b.commit()

    with contexte_hotel(hotel_a):
        rapport_a = charger_rapport_recettes(date(2026, 11, 1), date(2026, 11, 30))
        assert rapport_a.nb_reservations == 1
        assert rapport_a.recettes_ttc_centimes == 20000
        assert rapport_a.total_impayes_anterieurs_centimes == 0
        assert [r.client for r in rapport_a.reservations] == ["Client Hotel A"]

    with contexte_hotel(hotel_b):
        rapport_b = charger_rapport_recettes(date(2026, 11, 1), date(2026, 11, 30))
        assert rapport_b.nb_reservations == 1
        assert rapport_b.recettes_ttc_centimes == 90000
        assert rapport_b.total_impayes_anterieurs_centimes == 75000


def _textes_feuille_xlsx(archive: ZipFile, idx: int) -> tuple[list[str], list[str]]:
    racine = ElementTree.fromstring(archive.read(f"xl/worksheets/sheet{idx}.xml"))
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    textes = [el.text for el in racine.iter(f"{ns}t") if el.text is not None]
    valeurs = [el.text for el in racine.iter(f"{ns}v") if el.text is not None]
    return textes, valeurs


def _lignes_feuille_xlsx(archive: ZipFile, idx: int) -> list[list[str]]:
    racine = ElementTree.fromstring(archive.read(f"xl/worksheets/sheet{idx}.xml"))
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    lignes: list[list[str]] = []
    for row in racine.iter(f"{ns}row"):
        valeurs_ligne: list[str] = []
        for cell in row.findall(f"{ns}c"):
            texte_el = cell.find(f"{ns}is/{ns}t")
            val_el = cell.find(f"{ns}v")
            if texte_el is not None and texte_el.text is not None:
                valeurs_ligne.append(texte_el.text)
            elif val_el is not None and val_el.text is not None:
                valeurs_ligne.append(val_el.text)
        lignes.append(valeurs_ligne)
    return lignes


def _lignes_table_odt(xml_contenu: str, nom_table: str) -> tuple[list[str], list[list[str]]]:
    racine = ElementTree.fromstring(xml_contenu)
    ns_table = "{urn:oasis:names:tc:opendocument:xmlns:table:1.0}"
    ns_text = "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}"
    table = next(
        t for t in racine.iter(f"{ns_table}table") if t.attrib.get(f"{ns_table}name") == nom_table
    )
    colonnes = [
        col.attrib[f"{ns_table}style-name"] for col in table.findall(f"{ns_table}table-column")
    ]
    lignes = [
        [
            "".join(p.itertext())
            for cell in row.findall(f"{ns_table}table-cell")
            if (p := cell.find(f"{ns_text}p")) is not None
        ]
        for row in table.iter(f"{ns_table}table-row")
    ]
    return colonnes, lignes


def test_exports_excel_et_pdf(base, monkeypatch: pytest.MonkeyPatch) -> None:
    with Session(base) as session:
        _preparer_identite(session, taux_heb=100)
        ch = Chambre(nom="501", position=1)
        session.add(ch)
        session.flush()
        r_nov = Reservation(nom_occupant="Export Client", statut=StatutReservation.parti)
        session.add(r_nov)
        session.flush()
        session.add(
            Sejour(
                reservation_id=r_nov.id,
                chambre_id=ch.id,
                date_debut=date(2026, 11, 10),
                date_fin=date(2026, 11, 12),
                prix_nuit_centimes=11000,
            )
        )
        session.add(Reglement(reservation_id=r_nov.id, mode=ModeReglement.carte.value, montant_centimes=15000))
        session.commit()

    # 1. Sans impayés antérieurs
    rapport_sans_ant = charger_rapport_recettes(
        date(2026, 11, 1), date(2026, 11, 30), maintenant=datetime(2026, 12, 17, 14, 35)
    )
    xlsx_bytes = generer_excel_recettes(rapport_sans_ant)
    with ZipFile(BytesIO(xlsx_bytes)) as archive:
        wb = ElementTree.fromstring(archive.read("xl/workbook.xml"))
        ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
        feuilles = [sheet.attrib["name"] for sheet in wb.iter(f"{ns}sheet")]
        assert feuilles == ["Synthèse", "Réservations", "Prestations", "Règlements", "Restes à encaisser"]
        textes_s1, valeurs_s1 = _textes_feuille_xlsx(archive, 1)
        assert "Rapport généré le 17/12/2026 à 14h35" in textes_s1
        assert "Impayés des années antérieures" not in textes_s1
        assert "Nombre" not in textes_s1
        assert "220.00" in valeurs_s1
        assert "70.00" in valeurs_s1
        lignes_s1 = _lignes_feuille_xlsx(archive, 1)
        idx_mode = lignes_s1.index(["Mode de règlement", "Montant"])
        assert lignes_s1[idx_mode : idx_mode + 3] == [
            ["Mode de règlement", "Montant"],
            ["Carte bancaire", "150.00"],
            ["Total réglé", "150.00"],
        ]

    colonnes_odt, lignes_odt = _lignes_table_odt(_odt_content_xml(rapport_sans_ant), "Reglements")
    assert colonnes_odt == ["Col124", "Col50"]
    assert all(len(ligne) == 2 for ligne in lignes_odt)
    assert lignes_odt == [
        ["Mode de règlement", "Montant"],
        ["Carte bancaire", format_euros(15000)],
        ["Total réglé", format_euros(15000)],
    ]

    rapport_vide = charger_rapport_recettes(
        date(2026, 1, 1), date(2026, 1, 31), maintenant=datetime(2026, 12, 17, 14, 35)
    )
    colonnes_odt_vide, lignes_odt_vide = _lignes_table_odt(_odt_content_xml(rapport_vide), "Reglements")
    assert colonnes_odt_vide == ["Col124", "Col50"]
    assert all(len(ligne) == 2 for ligne in lignes_odt_vide)
    assert lignes_odt_vide == [
        ["Mode de règlement", "Montant"],
        ["Aucun règlement sur cette période.", format_euros(0)],
    ]

    pdf_bytes = generer_pdf_recettes(rapport_sans_ant)
    assert pdf_bytes.startswith(b"%PDF")
    assert len(pdf_bytes) > 1000

    # 2. Avec impayé année antérieure (2025)
    with Session(base) as session:
        ch = session.exec(select(Chambre)).first()
        assert ch is not None
        r_ant = Reservation(nom_occupant="Ancien Impayé", statut=StatutReservation.parti)
        session.add(r_ant)
        session.flush()
        session.add(
            Sejour(
                reservation_id=r_ant.id,
                chambre_id=ch.id,
                date_debut=date(2025, 11, 1),
                date_fin=date(2025, 11, 3),
                montant_total_centimes=35000,
            )
        )
        session.commit()

    rapport_avec_ant = charger_rapport_recettes(
        date(2026, 11, 1), date(2026, 11, 30), maintenant=datetime(2026, 12, 17, 14, 35)
    )
    xlsx_avec_ant = generer_excel_recettes(rapport_avec_ant)
    with ZipFile(BytesIO(xlsx_avec_ant)) as archive:
        textes_s1, valeurs_s1 = _textes_feuille_xlsx(archive, 1)
        assert "Impayés des années antérieures" in textes_s1
        assert "350.00" in valeurs_s1
        textes_s5, _ = _textes_feuille_xlsx(archive, 5)
        assert "Années antérieures" in textes_s5
        assert "Ancien Impayé" in textes_s5

    pdf_avec_ant = generer_pdf_recettes(rapport_avec_ant)
    assert pdf_avec_ant.startswith(b"%PDF")

    # 3. Gestion propre de PdfIndisponible si conversion indisponible
    monkeypatch.setattr("shutil.which", lambda _: None)
    with pytest.raises(PdfIndisponible):
        generer_pdf_recettes(rapport_avec_ant)
