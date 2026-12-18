from __future__ import annotations

from datetime import UTC, date, datetime
from io import BytesIO
from xml.etree import ElementTree
from zipfile import ZipFile

from sqlmodel import Session

from ma_receptionniste.analyses.exports import generer_excel_balance_agee, generer_excel_taxe_sejour
from ma_receptionniste.analyses.tresorerie import charger_tresorerie
from ma_receptionniste.auth import register_user
from ma_receptionniste.models import (
    Chambre,
    Consommation,
    Facture,
    Historique,
    ModeReglement,
    Reglement,
    Reservation,
    Sejour,
    SejourTaxeSejour,
    StatutCollecteTaxe,
    StatutReservation,
    TypeDestinataire,
    TypeFacture,
)
from ma_receptionniste.taxes_sejour import creer_taxe_sejour


def test_tresorerie_acomptes_balance_agee_taxe_et_audit(base) -> None:
    auj = date(2026, 12, 18)
    taxe_id = creer_taxe_sejour("Taxe séjour", 200, par_defaut=False)

    with Session(base) as session:
        user = register_user(session, "audit@hotel-panorama.fr", "Alice Réception", "AuditSecret2026!")
        ch = Chambre(nom="401", position=1)
        session.add(ch)
        session.flush()

        # 1. Réservation future avec acompte détenu
        r_fut = Reservation(nom_occupant="Client Acompte", statut=StatutReservation.confirmee)
        # 2. Réservation pro impayée avec 45 jours de retard (tranche 31–60j)
        r_pro = Reservation(nom_occupant="Société Retard", statut=StatutReservation.parti)
        # 3. Réservation particulière en cours avec taxe de séjour + remise + remboursement
        r_cur = Reservation(nom_occupant="Client Courant", statut=StatutReservation.en_cours)
        session.add_all([r_fut, r_pro, r_cur])
        session.flush()

        s_cur = Sejour(
            reservation_id=r_cur.id,
            chambre_id=ch.id,
            date_debut=date(2026, 12, 10),
            date_fin=date(2026, 12, 12),
            adultes=2,
            prix_nuit_centimes=10000,
        )
        session.add_all(
            [
                Sejour(
                    reservation_id=r_fut.id,
                    chambre_id=ch.id,
                    date_debut=date(2026, 12, 25),
                    date_fin=date(2026, 12, 27),
                    prix_nuit_centimes=10000,
                ),
                Sejour(
                    reservation_id=r_pro.id,
                    chambre_id=ch.id,
                    date_debut=date(2026, 11, 1),
                    date_fin=date(2026, 11, 3),
                    prix_nuit_centimes=15000,
                ),
                s_cur,
            ]
        )
        session.flush()
        session.add_all(
            [
                Reglement(
                    reservation_id=r_fut.id,
                    mode=ModeReglement.virement.value,
                    montant_centimes=8000,
                    date=datetime(2026, 12, 5, 10, 0, tzinfo=UTC),
                ),
                Reglement(
                    reservation_id=r_cur.id,
                    mode=ModeReglement.carte.value,
                    montant_centimes=-2000,
                    date=datetime(2026, 12, 12, 10, 0, tzinfo=UTC),
                ),
                Consommation(
                    reservation_id=r_cur.id,
                    libelle="Remise commerciale",
                    quantite=1,
                    prix_unitaire_centimes=-1500,
                    date=datetime(2026, 12, 11, 10, 0, tzinfo=UTC),
                ),
                SejourTaxeSejour(
                    sejour_id=s_cur.id,
                    taxe_sejour_id=taxe_id,
                    libelle="Taxe séjour",
                    prix_unitaire_centimes=200,
                    quantite_par_nuit=2,
                    quantite=4,
                    statut_collecte=StatutCollecteTaxe.a_collecter,
                ),
                Facture(
                    reservation_id=r_pro.id,
                    numero=1,
                    cle_idempotence="treso-f1",
                    type_facture=TypeFacture.facture,
                    date_emission=date(2026, 11, 3),
                    date_echeance=date(2026, 11, 3),
                    nom_facture="F1",
                    destinataire_type=TypeDestinataire.professionnel,
                    destinataire_nom="Société Retard",
                    destinataire_adresse="Lyon",
                    hotel_taux_hebergement_pour_mille=100,
                    hotel_delai_paiement_jours=0,
                    taxe_sejour_centimes=0,
                    total_ht_centimes=27273,
                    total_tva_centimes=2727,
                    total_prestations_ttc_centimes=30000,
                    total_a_payer_centimes=30000,
                    montant_regle_centimes=0,
                    solde_centimes=30000,
                ),
                Facture(
                    reservation_id=r_cur.id,
                    numero=2,
                    cle_idempotence="treso-a1",
                    type_facture=TypeFacture.avoir,
                    date_emission=date(2026, 12, 12),
                    date_echeance=date(2026, 12, 12),
                    nom_facture="A1",
                    destinataire_type=TypeDestinataire.particulier,
                    destinataire_nom="Client Courant",
                    destinataire_adresse="Nice",
                    hotel_taux_hebergement_pour_mille=100,
                    hotel_delai_paiement_jours=0,
                    taxe_sejour_centimes=0,
                    total_ht_centimes=-1000,
                    total_tva_centimes=-100,
                    total_prestations_ttc_centimes=-1100,
                    total_a_payer_centimes=-1100,
                    montant_regle_centimes=0,
                    solde_centimes=0,
                ),
                Historique(
                    reservation_id=r_cur.id,
                    user_id=user.id,
                    description="Règlement supprimé : Espèces (50,00 €) le 11/12/2026",
                    date=datetime(2026, 12, 11, 15, 0, tzinfo=UTC),
                ),
            ]
        )
        session.commit()

    rapport = charger_tresorerie(date(2026, 12, 1), date(2026, 12, 31), aujourd_hui=auj)
    assert rapport.encaissements.total_centimes == 6000
    assert rapport.encaissements.acomptes_centimes == 8000
    assert rapport.encaissements.remboursements_centimes == -2000
    assert rapport.total_acomptes_detenus_centimes == 8000

    tr_31_60 = next(t for t in rapport.tranches_balance if t.cle == "31_60")
    assert tr_31_60.nb_dossiers == 1
    assert tr_31_60.montant_centimes == 30000

    rapport_pro = charger_tresorerie(
        date(2026, 12, 1), date(2026, 12, 31), aujourd_hui=auj, filtre_destinataire="professionnel"
    )
    assert len(rapport_pro.creances) == 1
    assert rapport_pro.creances[0].client == "Société Retard"

    assert rapport.total_taxe_etablissement_centimes == 800
    assert rapport.audit.nb_avoirs == 1
    assert rapport.audit.nb_remises_negatives == 1
    assert rapport.audit.nb_remboursements == 1
    assert rapport.audit.par_utilisateur[0].auteur == "Alice Réception"
    assert rapport.audit.par_utilisateur[0].suppressions_reglements == 1

    with ZipFile(BytesIO(generer_excel_balance_agee(rapport))) as arch:
        wb = ElementTree.fromstring(arch.read("xl/workbook.xml"))
        ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
        assert [s.attrib["name"] for s in wb.iter(f"{ns}sheet")] == ["Synthèse balance âgée", "Détail créances"]
    with ZipFile(BytesIO(generer_excel_taxe_sejour(rapport))) as arch:
        assert "xl/worksheets/sheet1.xml" in arch.namelist()
