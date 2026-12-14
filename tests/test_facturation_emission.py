"""Aperçu, émission, remplacement, PDF et email : ce qu'un séjour laisse après coup."""

import hashlib
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path
from uuid import uuid4
from zipfile import ZipFile

import pytest
from alembic.config import Config
from sqlalchemy import text
from sqlmodel import Session, select

from alembic import command
from ma_receptionniste.consultations import fiche_sejour, lister_documents_facturation
from ma_receptionniste.facturation import (
    MESSAGE_SOLDE_NEGATIF_REGLEMENT,
    TAUX_TVA_DEFAUT,
    ApercuPerime,
    DestinataireFacture,
    EmissionImpossible,
    IdentiteFacturation,
    MentionsManquantes,
    PdfIndisponible,
    RemplacementInterdit,
    SelectionFacture,
    annuler_facture_par_avoir,
    appliquer_taxe_et_reglements,
    calculer_totaux,
    contenu_apercu,
    contenu_facture,
    destinataire_de_sejour,
    destinataire_depuis_saisie,
    elements_a_facturer,
    emettre_facture,
    enregistrer_identite,
    ht_depuis_ttc,
    ligne_ttc,
    lire_facture,
    lire_identite,
    lister_factures,
    numero_sans_archive,
    obtenir_facture_courante,
    preparer_apercu,
    preparer_devis,
)
from ma_receptionniste.facturation_email import BrouillonIndisponible, preparer_brouillon
from ma_receptionniste.facturation_odt import (
    AVERTISSEMENT_APERCU,
    chemin_modele,
    contexte_apercu,
    contexte_facture,
    convertir_pdf,
    rendre_odt,
)
from ma_receptionniste.facturation_pdf import generer_pdf, generer_pdf_apercu
from ma_receptionniste.models import (
    CategorieLigne,
    CompteurFacture,
    FormeJuridique,
    ModeReglement,
    NatureReglement,
    Produit,
    RegimeTVA,
    Reservation,
    StatutCollecteTaxe,
    TypeDestinataire,
    TypeDocument,
    TypeFacture,
    User,
)
from ma_receptionniste.models import (
    Facture as FactureTable,
)
from ma_receptionniste.modes_paiement import definir_mode_paiement_actif, enregistrer_mode_paiement
from ma_receptionniste.saisie import (
    ProduitInvalide,
    ReglementInvalide,
    ajouter_consommation_produit,
    ajouter_reglement,
    ajouter_sejour,
    annuler_reservation,
    creer_chambre,
    creer_client,
    creer_produit,
    creer_reservation,
    creer_type_chambre,
    declarer_no_show,
    deloger_sejours,
    facturer,
    modifier_chambre_consommation,
    modifier_consommation,
    modifier_dates_consommation,
    modifier_reglement,
    modifier_sejour,
    supprimer_consommation,
    supprimer_reglement,
    supprimer_sejour,
)
from ma_receptionniste.sejours import SejourInvalide
from ma_receptionniste.stockage import obtenir_stockage
from ma_receptionniste.taxes_sejour import (
    TaxeSejourInvalide,
    modifier_taxe_sejour_du_sejour,
    resynchroniser_taxes_sejour,
    supprimer_taxe_sejour_du_sejour,
)
from ma_receptionniste.tenant import contexte_hotel

ARRIVEE = date(2026, 10, 18)
DEPART = date(2026, 10, 20)


@pytest.fixture
def reception(base) -> int:
    with Session(base) as session:
        user = User(email="reception@hotel-panorama.fr", nom="Réception", password_hash="x")
        session.add(user)
        session.commit()
        return user.id


def identite(**ecarts) -> IdentiteFacturation:
    valeurs = dict(
        nom_commercial="Hôtel Panorama",
        denomination="Panorama SAS",
        forme_juridique=FormeJuridique.sas,
        capital_centimes=1_000_000,
        adresse_siege="1 quai du Port\n29200 Brest",
        adresse_facturation=None,
        siren="123456789",
        siret="12345678900012",
        immatriculation="RCS Brest",
        numero_tva="FR12123456789",
        regime_tva=RegimeTVA.assujetti,
        taux_hebergement_pour_mille=100,
        delai_paiement_jours=0,
        conditions_paiement=None,
        escompte=None,
        penalites=None,
    )
    valeurs.update(ecarts)
    return IdentiteFacturation(**valeurs)


def destinataire(**ecarts) -> DestinataireFacture:
    valeurs = dict(
        type=TypeDestinataire.particulier,
        nom="LE CLOEREC",
        adresse="1 rue du Port, 29200 Brest",
        adresse_facturation=None,
        siren=None,
        numero_tva=None,
        reference_commande=None,
    )
    valeurs.update(ecarts)
    return DestinataireFacture(**valeurs)


def sejour_facture(reception: int, *, prix: int = 6882, taux_produit: int = 200) -> int:
    enregistrer_identite(identite())
    reservation_id = creer_reservation(creer_client("LE CLOEREC", adresse="1 rue du Port, 29200 Brest"))
    type_id = creer_type_chambre("Single BB")
    chambre_id = creer_chambre(f"406-{reservation_id}", 1, type_chambre_id=type_id)
    ajouter_sejour(reservation_id, chambre_id, ARRIVEE, DEPART, prix_nuit_centimes=prix, user_id=reception)
    produit_id = creer_produit("Vin", 1200, taux_tva_pour_mille=taux_produit)
    ajouter_consommation_produit(reservation_id, produit_id, 1, 1200, reception)
    return reservation_id


def test_migration_0002_conserve_les_lignes_facturees_et_les_nuitees(reception: int, base) -> None:
    reservation_id = sejour_facture(reception)
    ajouter_reglement(reservation_id, ModeReglement.carte, 4000, reception)
    facture = emettre_facture(preparer_apercu(reservation_id, destinataire()), uuid4())

    cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    command.downgrade(cfg, "0001")
    command.upgrade(cfg, "head")
    command.upgrade(cfg, "head")

    with Session(base) as session:
        for table in ("sejour", "consommation", "reglement", "sejour_taxe_sejour"):
            assert session.execute(text(f"SELECT facture_id FROM {table}")).scalars().all() == [facture.id]
        assert session.execute(text(
            "SELECT prix_unitaire_centimes, quantite FROM sejour_taxe_sejour"
        )).one() == (200, 2)
        assert session.execute(text("SELECT date FROM sejour_taxe_sejour_date ORDER BY date")).scalars().all() == [
            ARRIVEE, ARRIVEE + timedelta(days=1)
        ]


def test_ht_et_ventilation_sur_plusieurs_taux() -> None:
    chambre = ligne_ttc(CategorieLigne.chambre, "Chambre 406", 2, 6882, 100)
    vin = ligne_ttc(CategorieLigne.consommation, "Vin", 1, 1200, 200, remise_centimes=0)
    assert chambre.montant_ttc_centimes == 13764
    assert chambre.montant_ht_centimes == ht_depuis_ttc(13764, 100)
    assert chambre.montant_tva_centimes == 13764 - chambre.montant_ht_centimes
    assert vin.montant_ht_centimes == 1000
    assert vin.montant_tva_centimes == 200
    totaux = appliquer_taxe_et_reglements(
        calculer_totaux([chambre, vin]),
        400,
        [],
    )
    assert totaux.total_prestations_ttc_centimes == 13764 + 1200
    assert totaux.taxe_sejour_centimes == 400
    assert totaux.total_a_payer_centimes == 13764 + 1200 + 400
    assert {ventilation.taux_tva_pour_mille for ventilation in totaux.ventilations} == {100, 200}
    assert totaux.total_ht_centimes + totaux.total_tva_centimes == totaux.total_prestations_ttc_centimes


def test_une_remise_reduit_le_ttc_avant_la_tva() -> None:
    ligne = ligne_ttc(CategorieLigne.consommation, "Café", 2, 500, 100, remise_centimes=100)
    assert ligne.montant_ttc_centimes == 900
    assert ligne.montant_ht_centimes + ligne.montant_tva_centimes == 900


def test_enregistrer_l_identite_autorise_une_fiche_incomplete(base) -> None:
    enregistrer_identite(identite(denomination=None, siren=None, siret=None))
    assert lire_identite().nom_commercial == "Hôtel Panorama"
    with pytest.raises(MentionsManquantes) as erreur:
        preparer_apercu(creer_reservation(creer_client("LE CLOEREC", adresse="1 rue")), destinataire())
    assert erreur.value.mentions == ("SIRET",)


def test_l_apercu_n_ecrit_rien(reception: int) -> None:
    reservation_id = sejour_facture(reception)
    apercu = preparer_apercu(reservation_id, destinataire())
    fiche = fiche_sejour(reservation_id)
    assert fiche["reservation"]["numero_facture"] is None
    assert fiche["reservation"]["facturation"] is None
    assert obtenir_facture_courante(reservation_id) is None
    assert apercu.empreinte
    assert "Aperçu — facture non émise" in contenu_apercu(apercu)
    assert "adulte" not in " ".join(contenu_apercu(apercu)).lower()
    assert "1. Chambres" in contenu_apercu(apercu)
    assert any(ligne.startswith("Chambre 406-") and "Single BB" in ligne for ligne in contenu_apercu(apercu))
    assert "Taxe de séjour (hors base TVA)" in "\n".join(contenu_apercu(apercu))
    assert "Acomptes déjà facturés : aucun." in contenu_apercu(apercu)


def test_emission_fige_les_montants_et_le_nom(reception: int) -> None:
    reservation_id = sejour_facture(reception)
    apercu = preparer_apercu(reservation_id, destinataire(nom="Facturation Client"))
    facture = emettre_facture(apercu, uuid4(), user_id=reception)
    ht_chambre = next(
        ligne.montant_ht_centimes for ligne in facture.lignes if ligne.categorie is CategorieLigne.chambre
    )

    ligne = fiche_sejour(reservation_id)["lignes"][0]
    with pytest.raises(SejourInvalide, match="déjà facturé"):
        modifier_sejour(
            ligne["id"],
            ligne["chambre_id"],
            ARRIVEE,
            DEPART,
            2,
            0,
            1000,
            None,
            user_id=reception,
        )
    enregistrer_identite(identite(denomination="Autre SAS"))
    relue = lire_facture(facture.id)
    assert relue.numero == 1
    assert relue.destinataire.nom == "Facturation Client"
    assert relue.identite.denomination == "Panorama SAS"
    chambre = next(ligne for ligne in relue.lignes if ligne.categorie is CategorieLigne.chambre)
    assert chambre.montant_ht_centimes == ht_chambre
    assert fiche_sejour(reservation_id)["reservation"]["facturation"] is None
    assert fiche_sejour(reservation_id)["reservation"]["numero_facture"] == 1
    assert "Facture n° 1 émise" in [note["description"] for note in fiche_sejour(reservation_id)["historique"]]
    with pytest.raises(EmissionImpossible):
        emettre_facture(apercu, uuid4())


def test_un_changement_depuis_l_apercu_n_emet_rien(reception: int) -> None:
    reservation_id = sejour_facture(reception)
    apercu = preparer_apercu(reservation_id, destinataire())
    from ma_receptionniste.saisie import modifier_sejour

    ligne = fiche_sejour(reservation_id)["lignes"][0]
    modifier_sejour(ligne["id"], ligne["chambre_id"], ARRIVEE, DEPART, 1, 0, 1000, None, user_id=reception)
    with pytest.raises(ApercuPerime):
        emettre_facture(apercu, uuid4())
    assert obtenir_facture_courante(reservation_id) is None
    assert fiche_sejour(reservation_id)["reservation"]["numero_facture"] is None
    assert fiche_sejour(reservation_id)["reservation"]["facturation"] is None


def test_la_meme_cle_ne_cree_pas_une_seconde_facture(reception: int) -> None:
    reservation_id = sejour_facture(reception)
    apercu = preparer_apercu(reservation_id, destinataire())
    cle = uuid4()
    premiere = emettre_facture(apercu, cle)
    seconde = emettre_facture(apercu, cle)
    assert premiere.id == seconde.id
    assert len(lister_factures(reservation_id)) == 1


def test_deux_sejours_prennent_deux_numeros_sans_trou(reception: int, base) -> None:
    premiere = sejour_facture(reception)
    seconde = creer_reservation(creer_client("MARTIN", adresse="2 rue du Port"))
    ajouter_consommation_produit(seconde, creer_produit("Café", 300), 1, 300, reception)
    emettre_facture(preparer_apercu(premiere, destinataire()), uuid4())
    emettre_facture(preparer_apercu(seconde, destinataire(nom="MARTIN")), uuid4())
    with Session(base) as session:
        numeros = set(session.exec(select(FactureTable.numero)).all())
    assert numeros == {1, 2}


def test_un_numero_deja_pose_n_est_pas_reutilise(reception: int, base) -> None:
    reservation_id = creer_reservation(creer_client("ANCIEN", adresse="3 rue du Port"))
    with Session(base) as session:
        reservation = session.get(Reservation, reservation_id)
        reservation.numero_facture = 7
        reservation.date_facture = date.today()
        session.add(reservation)
        session.commit()
    assert facturer(reservation_id, reception) == 7
    assert numero_sans_archive(reservation_id).numero == 7
    autre = creer_reservation(creer_client("SUIVANT", adresse="4 rue du Port"))
    ajouter_consommation_produit(autre, creer_produit("Thé", 300), 1, 300, reception)
    enregistrer_identite(identite())
    suivante = emettre_facture(preparer_apercu(autre, destinataire(nom="SUIVANT")), uuid4())
    assert suivante.numero == 8
    assert fiche_sejour(reservation_id)["reservation"]["numero_facture"] == 7


def test_le_compteur_reprend_le_maximum_apres_suppression_de_la_ligne(base, reception: int) -> None:
    reservation_id = sejour_facture(reception)
    with Session(base) as session:
        reservation = session.get(Reservation, reservation_id)
        chambre_id = reservation.sejours[0].chambre_id
        reservation.numero_facture = 4
        session.add(reservation)
        session.commit()
        session.execute(text("DELETE FROM compteur_facture"))
        session.commit()
    autre = creer_reservation(creer_client("SUIVANT", adresse="4 rue du Port"))
    ajouter_sejour(
        autre,
        chambre_id,
        date.today() + timedelta(days=10),
        date.today() + timedelta(days=12),
        prix_nuit_centimes=8000,
    )
    enregistrer_identite(identite())
    suivante = emettre_facture(preparer_apercu(autre, destinataire(nom="SUIVANT")), uuid4())
    assert suivante.numero == 5
    with Session(base) as session:
        assert session.get(CompteurFacture, 1).dernier_numero == 5


def test_remplacement_d_une_facture_impayee(reception: int) -> None:
    reservation_id = sejour_facture(reception)
    premiere = emettre_facture(preparer_apercu(reservation_id, destinataire()), uuid4())
    apercu = preparer_apercu(reservation_id, destinataire(nom="LE CLOEREC"), remplace_id=premiere.id)
    assert f"Annule et remplace la facture n° 1 du {date.today():%d/%m/%Y}" in contenu_apercu(apercu)
    seconde = emettre_facture(apercu, uuid4())
    assert seconde.numero == 2
    assert seconde.courante is True
    assert lire_facture(premiere.id).courante is False
    assert fiche_sejour(reservation_id)["reservation"]["numero_facture"] == 2
    assert [facture.numero for facture in lister_factures(reservation_id)] == [1, 2]
    with pytest.raises(RemplacementInterdit):
        preparer_apercu(reservation_id, destinataire(), remplace_id=premiere.id)


def test_une_facture_reglee_ou_partielle_ne_se_remplace_pas(reception: int) -> None:
    reservation_id = sejour_facture(reception)
    ajouter_reglement(reservation_id, ModeReglement.carte, 100, reception)
    facture = emettre_facture(preparer_apercu(reservation_id, destinataire()), uuid4())
    with pytest.raises(RemplacementInterdit, match="partiellement"):
        preparer_apercu(reservation_id, destinataire(), remplace_id=facture.id)
    assert len(lister_factures(reservation_id)) == 1


def test_une_facture_soldee_cite_l_avoir(reception: int) -> None:
    reservation_id = sejour_facture(reception)
    apercu = preparer_apercu(reservation_id, destinataire())
    ajouter_reglement(reservation_id, ModeReglement.carte, apercu.totaux.total_a_payer_centimes, reception)
    facture = emettre_facture(preparer_apercu(reservation_id, destinataire()), uuid4())
    with pytest.raises(RemplacementInterdit, match="déjà réglée"):
        preparer_apercu(reservation_id, destinataire(), remplace_id=facture.id)


def test_un_reglement_apres_emission_bloque_le_remplacement(reception: int) -> None:
    reservation_id = sejour_facture(reception)
    facture = emettre_facture(preparer_apercu(reservation_id, destinataire()), uuid4())
    ajouter_reglement(reservation_id, ModeReglement.especes, 500, reception)
    with pytest.raises(RemplacementInterdit):
        preparer_apercu(reservation_id, destinataire(), remplace_id=facture.id)


def test_la_date_ne_peut_pas_reculer(reception: int, base) -> None:
    reservation_id = sejour_facture(reception)
    emettre_facture(preparer_apercu(reservation_id, destinataire()), uuid4())
    with Session(base) as session:
        facture = session.exec(select(FactureTable)).one()
        facture.date_emission = date.today() + timedelta(days=1)
        session.add(facture)
        session.commit()
    autre = creer_reservation(creer_client("AUTRE", adresse="5 rue du Port"))
    ajouter_consommation_produit(autre, creer_produit("Eau", 250), 1, 250, reception)
    with pytest.raises(EmissionImpossible, match="antérieure"):
        emettre_facture(preparer_apercu(autre, destinataire(nom="AUTRE")), uuid4())
    with Session(base) as session:
        assert session.get(CompteurFacture, 1).dernier_numero == 1


def test_deux_emissions_concurrentes_n_attribuent_qu_un_numero(base, hotel_defaut_id: int) -> None:
    with Session(base) as session:
        utilisateur = User(email="concurrent@hotel.fr", nom="Réception", password_hash="x")
        session.add(utilisateur)
        session.commit()
        user_id = utilisateur.id
    reservation_id = sejour_facture(user_id)
    apercu = preparer_apercu(reservation_id, destinataire())

    def emettre():
        with contexte_hotel(hotel_defaut_id):
            try:
                return emettre_facture(apercu, uuid4()).numero
            except EmissionImpossible:
                courante = obtenir_facture_courante(reservation_id)
                return None if courante is None else courante.numero

    with ThreadPoolExecutor(max_workers=2) as pool:
        numeros = list(pool.map(lambda _: emettre(), range(2)))
    assert sorted(numeros) == [1, 1]
    assert len(lister_factures(reservation_id)) == 1


def test_pdf_apercu_et_archive_stable(reception: int) -> None:
    reservation_id = sejour_facture(reception)
    apercu = preparer_apercu(reservation_id, destinataire())
    premier = generer_pdf_apercu(apercu)
    assert premier.startswith(b"%PDF")
    assert generer_pdf_apercu(apercu).startswith(b"%PDF")
    facture = emettre_facture(apercu, uuid4())
    archive = generer_pdf(facture.id)
    empreinte = hashlib.sha256(archive.contenu).hexdigest()
    assert lire_facture(facture.id).pdf_empreinte == empreinte
    obtenir_stockage().supprimer(archive.cle)
    with pytest.raises(PdfIndisponible, match="Restaurez"):
        generer_pdf(facture.id)
    assert lire_facture(facture.id).pdf_empreinte == empreinte
    obtenir_stockage().ecrire(archive.cle, premier, content_type="application/pdf")
    obtenir_stockage().ecrire(archive.cle, b"modifie", content_type="application/pdf")
    with pytest.raises(PdfIndisponible, match="modifié"):
        generer_pdf(facture.id)
    assert "Aperçu — facture non émise" not in contenu_facture(lire_facture(facture.id))


def test_echec_pdf_puis_meme_cle(reception: int, monkeypatch) -> None:
    reservation_id = sejour_facture(reception)
    apercu = preparer_apercu(reservation_id, destinataire())
    cle = uuid4()
    appels = {"n": 0}
    import ma_receptionniste.facturation_pdf as pdf

    original = pdf.generer_pdf

    def fragile(facture_id: int):
        appels["n"] += 1
        if appels["n"] == 1:
            raise PdfIndisponible("disque plein")
        return original(facture_id)

    monkeypatch.setattr(pdf, "generer_pdf", fragile)
    with pytest.raises(PdfIndisponible):
        emettre_facture(apercu, cle)
    assert obtenir_facture_courante(reservation_id).numero == 1
    reprise = emettre_facture(apercu, cle)
    assert reprise.numero == 1
    assert reprise.pdf_empreinte
    assert len(lister_factures(reservation_id)) == 1


def test_brouillon_refuse_adresse_invalide_et_archive_manquante(reception: int) -> None:
    reservation_id = sejour_facture(reception)
    facture = emettre_facture(preparer_apercu(reservation_id, destinataire()), uuid4())
    historique = fiche_sejour(reservation_id)["historique"]
    with pytest.raises(BrouillonIndisponible, match="pas valide"):
        preparer_brouillon(TypeDocument.facture, facture.id, "client@hotel.fr, autre@hotel.fr")
    obtenir_stockage().supprimer(generer_pdf(facture.id).cle)
    with pytest.raises(PdfIndisponible, match="Restaurez"):
        preparer_brouillon(TypeDocument.facture, facture.id, "client@hotel.fr")
    assert len(lister_factures(reservation_id)) == 1
    assert fiche_sejour(reservation_id)["historique"] == historique


def test_professionnel_et_franchise(reception: int) -> None:
    enregistrer_identite(
        identite(
            regime_tva=RegimeTVA.franchise,
            numero_tva=None,
            forme_juridique=FormeJuridique.ei,
            capital_centimes=None,
        )
    )
    reservation_id = creer_reservation(creer_client("SOCIETE", adresse="10 rue Nationale, 75001 Paris"))
    ajouter_consommation_produit(reservation_id, creer_produit("Repas", 2500), 1, 2500, reception)
    pro = destinataire(
        type=TypeDestinataire.professionnel,
        nom="SOCIETE",
        adresse="10 rue Nationale, 75001 Paris",
        siren="987654321",
        reference_commande="BC-1",
    )
    apercu = preparer_apercu(reservation_id, pro)
    texte = "\n".join(contenu_apercu(apercu))
    assert "TVA non applicable, article 293 B du CGI" in texte
    assert "indemnité forfaitaire de recouvrement de 40 €" in texte
    assert "Bon de commande BC-1" in texte
    assert "SIREN client 987654321" in texte


def test_le_taux_de_la_consommation_reste_celui_de_la_vente(reception: int, base) -> None:
    reservation_id = sejour_facture(reception, taux_produit=200)
    from ma_receptionniste.saisie import modifier_produit

    apercu = preparer_apercu(reservation_id, destinataire())
    vin = next(ligne for ligne in apercu.lignes if ligne.libelle == "Vin")
    assert vin.taux_tva_pour_mille == 200
    assert TAUX_TVA_DEFAUT == 100
    with Session(base) as session:
        produit_id = session.exec(select(Produit).where(Produit.nom == "Vin")).one().id
    modifier_produit(produit_id, "Vin", 1200, taux_tva_pour_mille=100)
    assert (
        next(
            ligne for ligne in preparer_apercu(reservation_id, destinataire()).lignes if ligne.libelle == "Vin"
        ).taux_tva_pour_mille
        == 200
    )


def test_la_facture_utilise_la_quantite_totale_des_consommations_recurrentes(reception: int) -> None:
    reservation_id = sejour_facture(reception)
    produit = creer_produit("Petit-déjeuner", 900, recurrent=True)
    consommation = ajouter_consommation_produit(reservation_id, produit)
    modifier_consommation(consommation, 99, 900, ARRIVEE, reception)
    apercu = preparer_apercu(reservation_id, destinataire())
    ligne = next(ligne for ligne in apercu.lignes if ligne.libelle == "Petit-déjeuner")
    assert (ligne.quantite, ligne.montant_ttc_centimes) == (2, 1800)

    modifier_consommation(consommation, 99, None, None, reception, quantite_par_jour=3)
    apercu = preparer_apercu(reservation_id, destinataire())
    ligne = next(ligne for ligne in apercu.lignes if ligne.libelle == "Petit-déjeuner")
    assert (ligne.quantite, ligne.prix_unitaire_ttc_centimes, ligne.periode_debut) == (6, 900, ARRIVEE)

    chambre = fiche_sejour(reservation_id)["lignes"][0]["chambre_id"]
    for jour in (ARRIVEE, ARRIVEE + timedelta(days=1)):
        modifier_dates_consommation(reservation_id, consommation, chambre, reception, jour=jour, coche=False)
    assert all(ligne.libelle != "Petit-déjeuner" for ligne in preparer_apercu(reservation_id, destinataire()).lignes)


def test_remboursement_negatif(reception: int) -> None:
    reservation_id = sejour_facture(reception)
    ajouter_reglement(reservation_id, ModeReglement.carte, -300, reception)
    apercu = preparer_apercu(reservation_id, destinataire())
    assert apercu.reglements[0].nature is NatureReglement.remboursement
    assert "Remboursement" in "\n".join(contenu_apercu(apercu))


def test_le_libelle_du_mode_de_paiement_est_fige_a_l_emission(reception: int) -> None:
    reservation_id = sejour_facture(reception)
    mode = ModeReglement.carte.value
    ajouter_reglement(reservation_id, mode, 300, reception)
    premier_apercu = preparer_apercu(reservation_id, destinataire())
    enregistrer_mode_paiement("Carte au terminal", code=mode)
    with pytest.raises(ApercuPerime):
        emettre_facture(premier_apercu, uuid4())

    apercu = preparer_apercu(reservation_id, destinataire())
    assert contexte_apercu(apercu)["reglements"][0]["libelle"] == "Carte au terminal · Paiement"
    facture = emettre_facture(apercu, uuid4())
    enregistrer_mode_paiement("Carte à la réception", code=mode)
    definir_mode_paiement_actif(mode, False)
    with pytest.raises(ReglementInvalide, match="désactivé"):
        ajouter_reglement(reservation_id, mode, 300, reception)

    [reglement] = lire_facture(facture.id).reglements
    assert reglement.libelle == "Carte au terminal"
    assert contexte_facture(lire_facture(facture.id))["reglements"][0]["libelle"] == "Carte au terminal · Paiement"
    assert fiche_sejour(reservation_id)["reglements"][0]["libelle_mode"] == "Carte à la réception"


def test_facturation_client_accepte_nimporte_quel_texte(reception: int) -> None:
    reservation_id = sejour_facture(reception)
    for nom in ("", "n'importe quoi", "Dupond & Fils <hôtel>"):
        apercu = preparer_apercu(reservation_id, destinataire(nom=nom, adresse="", siren="abc", numero_tva="???"))
        assert apercu.destinataire.nom == nom
        assert apercu.destinataire.adresse == ""
    facture = emettre_facture(
        preparer_apercu(reservation_id, destinataire(nom="texte libre", adresse="")),
        uuid4(),
    )
    assert lire_facture(facture.id).destinataire.nom == "texte libre"


def test_prefill_nom(reception: int) -> None:
    from ma_receptionniste.saisie import enregistrer_fiche

    client_id = creer_client(
        "LE CLOEREC",
        adresse="1 rue du Port\n29200 Brest",
        email="client@hotel.fr",
    )
    reservation_id = creer_reservation(client_id)
    ajouter_consommation_produit(reservation_id, creer_produit("Café prérempli", 300), 1, 300, reception)
    enregistrer_fiche(
        reservation_id,
        reception,
        {"nom_occupant": "Occupant Seul", "email_occupant": "occupant@hotel.fr", "facturation": "Ignoré"},
    )

    elements = elements_a_facturer(reservation_id)
    assert elements.destinataire_texte_defaut == "LE CLOEREC\n1 rue du Port\n29200 Brest"
    assert elements.email_defaut == "client@hotel.fr"

    # Client sans email -> repli sur email_occupant de la réservation
    client_sans_email = creer_client("DUPONT", adresse="2 quai Sud")
    resa_repli = creer_reservation(client_sans_email)
    ajouter_consommation_produit(resa_repli, creer_produit("Thé repli", 300), 1, 300, reception)
    enregistrer_fiche(resa_repli, reception, {"email_occupant": "occupant@hotel.fr"})
    assert elements_a_facturer(resa_repli).email_defaut == "occupant@hotel.fr"

    # Sans client -> nom de la réservation et email de la réservation (ou nom_client du séjour)
    sans_client = creer_reservation()
    chambre_id = creer_chambre(f"101-{sans_client}", 10)
    ajouter_sejour(sans_client, chambre_id, ARRIVEE, DEPART, nom_client="Occupant Chambre", user_id=reception)
    assert elements_a_facturer(sans_client).destinataire_texte_defaut == "Occupant Chambre"
    assert elements_a_facturer(sans_client).email_defaut == ""

    enregistrer_fiche(sans_client, reception, {"nom_occupant": "Nom Réservation", "email_occupant": "resa@hotel.fr"})
    elem_sans_client = elements_a_facturer(sans_client)
    assert elem_sans_client.destinataire_texte_defaut == "Nom Réservation"
    assert elem_sans_client.email_defaut == "resa@hotel.fr"
    assert destinataire_de_sejour(sans_client).nom == "Nom Réservation"


def test_contexte_apercu_sans_numero_et_facture_figee(reception: int) -> None:
    reservation_id = sejour_facture(reception)
    informations = "Accueil & réservations\nRCS Brest"
    profil = identite(
        denomination="Hôtel du Port",
        forme_juridique=None,
        capital_centimes=None,
        siren=None,
        immatriculation=None,
        numero_tva=None,
        informations_supplementaires=informations,
    )
    enregistrer_identite(profil)
    apercu = preparer_apercu(
        reservation_id,
        destinataire(nom="Dupond & Fils <hôtel>", type=TypeDestinataire.professionnel, siren="123456789"),
    )
    contexte = contexte_apercu(apercu)
    assert contexte["facture"]["numero"] == ""
    assert contexte["facture"]["date_emission"] == ""
    assert contexte["facture"]["avertissement"] == AVERTISSEMENT_APERCU
    assert contexte["hotel"] == {
        "nom": "Hôtel du Port",
        "adresse": "1 quai du Port\n29200 Brest",
        "siret": "SIRET 12345678900012",
        "regime_tva": "Régime de TVA : Assujetti à la TVA",
        "informations_supplementaires": informations,
    }
    assert contexte["client"]["nom"] == "Dupond & Fils <hôtel>"
    assert {ligne["taux"] for ligne in contexte["ventilations"]} >= {"10\u202f%", "20\u202f%"}
    assert contexte["totaux"]["taxe_sejour"]
    assert contexte["acomptes"] == "Acomptes déjà facturés : aucun."
    assert contexte["mentions"]
    assert lister_factures(reservation_id) == []
    facture = emettre_facture(apercu, uuid4())
    enregistrer_identite(identite(informations_supplementaires="Nouvelle information"))
    figee = contexte_facture(lire_facture(facture.id))
    assert figee["hotel"] == contexte["hotel"]
    assert figee["facture"]["numero"] == "1"
    assert figee["facture"]["avertissement"] == ""
    assert figee["client"]["nom"] == "Dupond & Fils <hôtel>"
    assert "Annule et remplace" not in figee["facture"]["remplacement"]


def test_remplacement_dans_le_contexte(reception: int) -> None:
    reservation_id = sejour_facture(reception)
    ancienne = emettre_facture(preparer_apercu(reservation_id, destinataire()), uuid4())
    suite = preparer_apercu(reservation_id, destinataire(), remplace_id=ancienne.id)
    contexte = contexte_apercu(suite)
    assert f"Annule et remplace la facture n° {ancienne.numero} du" in contexte["facture"]["remplacement"]


def test_rendu_echappe_les_caracteres(reception: int, tmp_path) -> None:
    reservation_id = sejour_facture(reception)
    apercu = preparer_apercu(reservation_id, destinataire(nom="Dupond & Fils <hôtel>"))
    odt = rendre_odt(contexte_apercu(apercu), tmp_path / "apercu.odt")
    with ZipFile(odt) as archive:
        xml = archive.read("content.xml").decode()
    assert "Dupond &amp; Fils" in xml
    assert "<hôtel>" not in xml
    assert "{{" not in xml


def test_modele_independant_du_repertoire(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    assert chemin_modele().is_file()
    assert chemin_modele().name == "facture_hotel.odt"


def test_apercu_necrit_pas_d_archive(reception: int) -> None:
    reservation_id = sejour_facture(reception)
    generer_pdf_apercu(preparer_apercu(reservation_id, destinataire()))
    assert list(Path(os.environ["FACTURES_DIR"]).rglob("*.pdf")) == []
    assert lister_factures(reservation_id) == []


def test_generation_simultanee_une_archive(reception: int, hotel_defaut_id: int) -> None:
    from ma_receptionniste.db import get_session

    reservation_id = sejour_facture(reception)
    facture = emettre_facture(preparer_apercu(reservation_id, destinataire()), uuid4())
    obtenir_stockage().supprimer(lire_facture(facture.id).pdf_chemin)
    with get_session() as session:
        ligne = session.get(FactureTable, facture.id)
        ligne.pdf_empreinte = None
        ligne.pdf_chemin = None
        session.add(ligne)
        session.commit()

    def produire(_):
        with contexte_hotel(hotel_defaut_id):
            return generer_pdf(facture.id).contenu

    with ThreadPoolExecutor(max_workers=2) as pool:
        rendus = list(pool.map(produire, range(2)))
    facture_maj = lire_facture(facture.id)
    archive = obtenir_stockage().lire(facture_maj.pdf_chemin)
    assert archive is not None
    assert rendus[0] == rendus[1] == archive
    assert hashlib.sha256(archive).hexdigest() == facture_maj.pdf_empreinte


def test_conversion_timeout_et_binaire_absent(monkeypatch, tmp_path) -> None:
    import shutil

    odt = tmp_path / "facture.odt"
    odt.write_bytes(b"odt")
    monkeypatch.setattr(shutil, "which", lambda nom: "/usr/bin/libreoffice")

    def trop_long(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd="libreoffice", timeout=45)

    monkeypatch.setattr(subprocess, "run", trop_long)
    with pytest.raises(PdfIndisponible, match="délai"):
        convertir_pdf(odt, tmp_path)
    monkeypatch.setattr(shutil, "which", lambda nom: None)
    with pytest.raises(PdfIndisponible, match="introuvable"):
        convertir_pdf(odt, tmp_path)


def test_facturation_partielle_et_multi_factures(reception: int) -> None:
    enregistrer_identite(identite())
    client_id = creer_client("SOCIETE MULTI", adresse="5 rue Jean Jaurès\n29200 Brest", email="client@multi.fr")
    reservation_id = creer_reservation(client_id)
    type_id = creer_type_chambre("Double Multi")
    ch1 = creer_chambre(f"201-{reservation_id}", 20, type_chambre_id=type_id)
    ch2 = creer_chambre(f"202-{reservation_id}", 21, type_chambre_id=type_id)
    ajouter_sejour(reservation_id, ch1, ARRIVEE, DEPART, prix_nuit_centimes=8000, user_id=reception)
    ajouter_sejour(reservation_id, ch2, ARRIVEE, DEPART, prix_nuit_centimes=9000, user_id=reception)
    cafe = creer_produit("Café multi", 400, taux_tva_pour_mille=100)
    ajouter_consommation_produit(reservation_id, cafe, 2, 400, reception)
    ajouter_reglement(reservation_id, ModeReglement.carte, 16000, reception)
    ajouter_reglement(reservation_id, ModeReglement.especes, 800, reception)

    elements_1 = elements_a_facturer(reservation_id)
    assert len(elements_1.sejours) == 2
    assert len(elements_1.taxes_sejour) == 2
    assert len(elements_1.consommations) == 1
    assert len(elements_1.reglements) == 2
    assert elements_1.a_elements_facturables is True

    # Facture 1 : chambres + règlement carte (en séparant consommation et taxe de séjour)
    dest_entreprise = destinataire_depuis_saisie(
        "Entreprise Cliente\n12 avenue de Paris\n75001 Paris",
        "compta@entreprise.fr",
        base=elements_1.destinataire,
    )
    apercu_1 = preparer_apercu(
        reservation_id,
        dest_entreprise,
        selection=SelectionFacture(
            sejour_ids=tuple(s["id"] for s in elements_1.sejours),
            reglement_ids=(elements_1.reglements[0]["id"],),
        ),
    )
    facture_1 = emettre_facture(apercu_1, uuid4(), user_id=reception)
    assert facture_1.destinataire.nom == "Entreprise Cliente"
    assert facture_1.destinataire.adresse == "12 avenue de Paris\n75001 Paris"
    assert facture_1.destinataire.email == "compta@entreprise.fr"
    assert facture_1.totaux.taxe_sejour_centimes == 0
    assert facture_1.totaux.total_a_payer_centimes == 34000
    assert facture_1.totaux.montant_regle_centimes == 16000
    assert fiche_sejour(reservation_id)["reservation"]["facturation"] is None

    # Vérificateur : seuls la consommation, les 2 taxes et le règlement espèces restent
    elements_2 = elements_a_facturer(reservation_id)
    assert elements_2.sejours == ()
    assert len(elements_2.consommations) == 1
    assert len(elements_2.taxes_sejour) == 2
    assert len(elements_2.reglements) == 1
    assert elements_2.a_elements_facturables is True

    # Facture 2 : consommation + taxes de séjour + règlement espèces (pour l'occupant)
    apercu_2 = preparer_apercu(
        reservation_id,
        elements_2.destinataire,
        selection=SelectionFacture(
            consommation_ids=(elements_2.consommations[0]["id"],),
            taxe_sejour_ids=tuple(t["id"] for t in elements_2.taxes_sejour),
            reglement_ids=(elements_2.reglements[0]["id"],),
        ),
    )
    facture_2 = emettre_facture(apercu_2, uuid4(), user_id=reception)
    assert facture_2.numero == 2
    assert facture_2.totaux.total_prestations_ttc_centimes == 800
    assert facture_2.totaux.taxe_sejour_centimes == 800
    assert facture_2.totaux.total_a_payer_centimes == 1600
    assert facture_2.totaux.montant_regle_centimes == 800

    assert elements_a_facturer(reservation_id).a_elements_facturables is False
    assert [f.numero for f in lister_factures(reservation_id)] == [1, 2]
    assert len(fiche_sejour(reservation_id)["factures"]) == 2


def test_avoir_annule_facture_et_libere_elements(reception: int) -> None:
    reservation_id = sejour_facture(reception)
    ajouter_reglement(reservation_id, ModeReglement.carte, 5000, reception)
    facture = emettre_facture(preparer_apercu(reservation_id, destinataire()), uuid4(), user_id=reception)

    assert elements_a_facturer(reservation_id).a_elements_facturables is False
    assert generer_pdf(facture.id).nom == f"facture-{facture.numero}.pdf"

    cle_avoir = uuid4()
    avoir = annuler_facture_par_avoir(facture.id, cle_avoir, user_id=reception)
    assert avoir.numero == 2
    assert avoir.type_facture is TypeFacture.avoir
    assert avoir.annule_facture_id == facture.id
    assert avoir.annule_facture_numero == facture.numero
    assert avoir.annule_facture_date == facture.date_emission
    assert avoir.totaux.total_ht_centimes == -facture.totaux.total_ht_centimes
    assert avoir.totaux.total_tva_centimes == -facture.totaux.total_tva_centimes
    assert avoir.totaux.total_prestations_ttc_centimes == -facture.totaux.total_prestations_ttc_centimes
    assert avoir.totaux.taxe_sejour_centimes == -facture.totaux.taxe_sejour_centimes
    assert avoir.totaux.total_a_payer_centimes == -facture.totaux.total_a_payer_centimes
    assert avoir.totaux.montant_regle_centimes == 0
    assert avoir.totaux.solde_centimes == -facture.totaux.total_a_payer_centimes
    assert all(ligne.montant_ttc_centimes <= 0 for ligne in avoir.lignes)
    assert generer_pdf(avoir.id).nom == f"avoir-{avoir.numero}.pdf"

    relue = lire_facture(facture.id)
    assert relue.courante is False
    assert relue.est_annulee is True

    # Idempotence & interdiction de double annulation / d'annuler un avoir
    assert annuler_facture_par_avoir(facture.id, cle_avoir).id == avoir.id
    with pytest.raises(EmissionImpossible, match="déjà annulée"):
        annuler_facture_par_avoir(facture.id, uuid4())
    with pytest.raises(EmissionImpossible, match="avoir"):
        annuler_facture_par_avoir(avoir.id, uuid4())

    # Tous les éléments redeviennent facturables
    elements = elements_a_facturer(reservation_id)
    assert len(elements.sejours) == 1
    assert len(elements.consommations) == 1
    assert len(elements.taxes_sejour) == 1
    assert len(elements.reglements) == 1
    assert elements.a_elements_facturables is True

    docs = {doc.numero: doc for doc in lister_documents_facturation()}
    assert docs[str(facture.numero)].annulee is True
    assert docs[str(facture.numero)].remplacee is False
    assert docs[str(avoir.numero)].type is TypeDocument.avoir
    assert docs[str(avoir.numero)].annulee is False

    # Re-facturation possible après avoir
    nouvelle = emettre_facture(preparer_apercu(reservation_id, destinataire()), uuid4(), user_id=reception)
    assert nouvelle.numero == 3
    assert len(lister_factures(reservation_id)) == 3


def test_protections_elements_factures_avant_et_apres_avoir(reception: int) -> None:
    enregistrer_identite(identite())
    reservation_id = creer_reservation(creer_client("PROTECTION", adresse="1 rue du Port"))
    type_id = creer_type_chambre("Single Protection")
    ch1 = creer_chambre(f"301-{reservation_id}", 30, type_chambre_id=type_id)
    ch2 = creer_chambre(f"302-{reservation_id}", 31, type_chambre_id=type_id)
    ajouter_sejour(reservation_id, ch1, ARRIVEE, DEPART, prix_nuit_centimes=8000, user_id=reception)
    pdj = creer_produit("PDJ Protection", 1000, recurrent=True)
    conso_id = ajouter_consommation_produit(reservation_id, pdj)
    reglement_id = ajouter_reglement(reservation_id, ModeReglement.carte, 5000, reception)

    facture = emettre_facture(preparer_apercu(reservation_id, destinataire(nom="PROTECTION")), uuid4())
    fiche = fiche_sejour(reservation_id)
    sejour_ligne = fiche["lignes"][0]
    taxe_ligne = sejour_ligne["taxes_sejour"][0]
    conso_ligne = fiche["consommations"][0]
    reglement_ligne = fiche["reglements"][0]

    with pytest.raises(SejourInvalide, match="avoir"):
        modifier_sejour(sejour_ligne["id"], ch1, ARRIVEE, DEPART, 1, 0, 9000, None, user_id=reception)
    with pytest.raises(SejourInvalide, match="avoir"):
        supprimer_sejour(sejour_ligne["id"], user_id=reception)
    with pytest.raises(SejourInvalide, match="avoir"):
        deloger_sejours({sejour_ligne["id"]: ch2}, user_id=reception)

    with pytest.raises(TaxeSejourInvalide, match="avoir"):
        modifier_taxe_sejour_du_sejour(taxe_ligne["id"], statut_collecte=StatutCollecteTaxe.exoneree, user_id=reception)
    with pytest.raises(TaxeSejourInvalide, match="avoir"):
        supprimer_taxe_sejour_du_sejour(taxe_ligne["id"], user_id=reception)
    with pytest.raises(TaxeSejourInvalide, match="avoir"):
        resynchroniser_taxes_sejour(sejour_ligne["id"], user_id=reception)

    with pytest.raises(ProduitInvalide, match="avoir"):
        modifier_consommation(conso_id, 2, 1200, ARRIVEE, reception)
    with pytest.raises(ProduitInvalide, match="avoir"):
        modifier_chambre_consommation(reservation_id, conso_id, ch2, user_id=reception)
    with pytest.raises(ProduitInvalide, match="avoir"):
        modifier_dates_consommation(reservation_id, conso_id, ch1, reception, jour=ARRIVEE, coche=False)
    with pytest.raises(ProduitInvalide, match="avoir"):
        supprimer_consommation(reservation_id, conso_id, conso_ligne["date"], user_id=reception)

    with pytest.raises(ReglementInvalide, match="avoir"):
        modifier_reglement(reglement_id, ModeReglement.especes, 4000, date.today(), user_id=reception)
    with pytest.raises(ReglementInvalide, match="avoir"):
        supprimer_reglement(reservation_id, reglement_id, reglement_ligne["date"], user_id=reception)

    # Après annulation par avoir, les éléments peuvent de nouveau être modifiés
    annuler_facture_par_avoir(facture.id, uuid4(), user_id=reception)
    modifier_sejour(sejour_ligne["id"], ch1, ARRIVEE, DEPART, 1, 0, 9000, None, user_id=reception)
    modifier_taxe_sejour_du_sejour(taxe_ligne["id"], statut_collecte=StatutCollecteTaxe.exoneree, user_id=reception)
    assert modifier_consommation(conso_id, 2, 1200, None, reception) is True
    assert modifier_reglement(reglement_id, ModeReglement.especes, 4000, date.today(), user_id=reception) is True


def test_refuse_facture_avec_reglement_et_solde_negatif(reception: int) -> None:
    reservation_id = sejour_facture(reception)
    apercu_complet = preparer_apercu(reservation_id, destinataire())
    ajouter_reglement(reservation_id, ModeReglement.carte, apercu_complet.totaux.total_a_payer_centimes, reception)
    elements = elements_a_facturer(reservation_id)

    with pytest.raises(EmissionImpossible) as erreur:
        preparer_apercu(
            reservation_id,
            elements.destinataire,
            selection=SelectionFacture(
                sejour_ids=(elements.sejours[0]["id"],),
                reglement_ids=(elements.reglements[0]["id"],),
            ),
        )
    assert str(erreur.value) == MESSAGE_SOLDE_NEGATIF_REGLEMENT

    apercu_sans_reglement = preparer_apercu(
        reservation_id,
        elements.destinataire,
        selection=SelectionFacture(sejour_ids=(elements.sejours[0]["id"],)),
    )
    facture = emettre_facture(apercu_sans_reglement, uuid4(), user_id=reception)
    assert facture.totaux.montant_regle_centimes == 0
    assert facture.totaux.solde_centimes == facture.totaux.total_a_payer_centimes


def test_facturation_produit_a_prix_negatif_et_refus_total_negatif(reception: int) -> None:
    enregistrer_identite(identite())
    reservation_id = creer_reservation(creer_client("REMISE", adresse="1 rue du Port"))
    type_id = creer_type_chambre("Single Remise")
    chambre_id = creer_chambre(f"305-{reservation_id}", 1, type_chambre_id=type_id)
    ajouter_sejour(reservation_id, chambre_id, ARRIVEE, DEPART, prix_nuit_centimes=5000, user_id=reception)
    remise_id = creer_produit("Remise promotionnelle", -1500, taux_tva_pour_mille=100)
    conso_id = ajouter_consommation_produit(reservation_id, remise_id, 1, user_id=reception)

    apercu = preparer_apercu(reservation_id, destinataire(nom="REMISE"))
    assert apercu.totaux.total_prestations_ttc_centimes == 8500
    ligne_remise = next(ligne for ligne in apercu.lignes if ligne.consommation_id == conso_id)
    assert ligne_remise.prix_unitaire_ttc_centimes == -1500
    assert ligne_remise.montant_ttc_centimes == -1500
    assert ligne_remise.montant_ht_centimes == ht_depuis_ttc(-1500, 100)
    assert ligne_remise.montant_tva_centimes == -1500 - ht_depuis_ttc(-1500, 100)

    facture = emettre_facture(apercu, uuid4(), user_id=reception)
    assert facture.totaux.total_prestations_ttc_centimes == 8500

    avoir = annuler_facture_par_avoir(facture.id, uuid4(), user_id=reception)
    assert avoir.totaux.total_prestations_ttc_centimes == -8500
    ligne_avoir = next(ligne for ligne in avoir.lignes if ligne.consommation_id == conso_id)
    assert ligne_avoir.prix_unitaire_ttc_centimes == 1500
    assert ligne_avoir.montant_ttc_centimes == 1500

    # Une facture dont le total des prestations TTC est négatif reste refusée
    with pytest.raises(EmissionImpossible, match="négatif"):
        preparer_apercu(
            reservation_id,
            destinataire(nom="REMISE"),
            selection=SelectionFacture(consommation_ids=(conso_id,)),
        )


def test_facturation_devis_et_avoir_normaux_sur_annulee_et_no_show(reception: int) -> None:
    enregistrer_identite(identite())
    client_id = creer_client("Client Inactif", adresse="1 rue du Port")
    ch1 = creer_chambre("701", 701)
    ch2 = creer_chambre("702", 702)

    res_annul = creer_reservation(client_id)
    ajouter_sejour(res_annul, ch1, ARRIVEE, DEPART, prix_nuit_centimes=6000, user_id=reception)
    annuler_reservation(res_annul, reception, motif="Annulation tardive")

    devis_annul = preparer_devis(res_annul)
    assert devis_annul.totaux.total_a_payer_centimes > 0
    elements_annul = elements_a_facturer(res_annul)
    assert len(elements_annul.sejours) == 1
    apercu_annul = preparer_apercu(res_annul, destinataire(nom="Client Inactif"))
    fac_annul = emettre_facture(apercu_annul, uuid4(), user_id=reception)
    assert fac_annul.numero == 1
    avoir_annul = annuler_facture_par_avoir(fac_annul.id, uuid4(), user_id=reception)
    assert avoir_annul.type_facture == TypeFacture.avoir

    res_ns = creer_reservation(client_id)
    ajouter_sejour(res_ns, ch2, ARRIVEE, DEPART, prix_nuit_centimes=7500, user_id=reception)
    declarer_no_show(res_ns, reception)

    devis_ns = preparer_devis(res_ns)
    assert devis_ns.totaux.total_a_payer_centimes > 0
    elements_ns = elements_a_facturer(res_ns)
    assert len(elements_ns.sejours) == 1
    fac_ns = emettre_facture(preparer_apercu(res_ns, destinataire(nom="Client Inactif")), uuid4(), user_id=reception)
    assert fac_ns.numero == 3
