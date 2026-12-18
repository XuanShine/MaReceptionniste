import gzip
import sqlite3
import sys
from datetime import date
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlmodel import select

from ma_receptionniste.auth import hash_password
from ma_receptionniste.db import get_session, get_session_globale
from ma_receptionniste.models import (
    Chambre,
    Client,
    CompteurFacture,
    Consommation,
    Evenement,
    Hotel,
    IdentiteFacturation,
    ModeCalculTaxeSejour,
    ModePaiement,
    Produit,
    Reglement,
    Reservation,
    Sejour,
    SejourEtiquette,
    SejourTaxeSejour,
    SejourTaxeSejourDate,
    StatutReservation,
    TypeChambre,
    User,
)
from ma_receptionniste.tenant import contexte_hotel
from scripts.importer_panorama import (
    ErreurImport,
    calculer_hebergement,
    calculer_taxe_sejour,
    couleur_access_en_hex,
    importer_panorama,
    mapper_mode_paiement,
    mapper_statut_reservation,
    nettoyer_bloc_texte,
    nettoyer_texte,
    parse_datetime_paris_utc,
    transformer_consommation,
)


def _creer_sqlite_panorama(chemin: Path) -> None:
    with sqlite3.connect(chemin) as conn:
        conn.executescript(
            """
            CREATE TABLE t_Etablissement (
                IdEtablissement INTEGER PRIMARY KEY,
                txtNomEtablissement TEXT,
                txtNomSocieteEtablissement TEXT,
                memAdresseEtablissement TEXT,
                txtCodePostalEtablissement TEXT,
                txtVilleEtablissement TEXT,
                txtPaysEtablissement TEXT,
                txtTVAIdEtablissement TEXT,
                txtSIRETEtablissement TEXT,
                txtLieuImmaEtablissement TEXT,
                txtFormeJuridiqueEtablissement TEXT,
                dblCapitalSocialEtablissement REAL
            );
            CREATE TABLE t_NumFacture (intNumFacture INTEGER PRIMARY KEY);
            CREATE TABLE t_Chambre (
                IdChambre INTEGER PRIMARY KEY,
                txtNomChambre TEXT,
                intOrdreAffichageChambre INTEGER,
                dblCouleurChambre REAL,
                txtType1Chambre TEXT,
                bolPreteChambre INTEGER
            );
            CREATE TABLE t_Partenaire (IdPartenaire INTEGER PRIMARY KEY, txtNomPartenaire TEXT);
            CREATE TABLE t_Produit (
                IdProduit INTEGER PRIMARY KEY,
                txtNomProduit TEXT,
                dblPrixVenteTTCProduit REAL,
                dblTauxTVAVenteProduit REAL,
                bolActifProduit INTEGER
            );
            CREATE TABLE t_Client (
                IdClient INTEGER PRIMARY KEY,
                txtNomClient TEXT,
                txtPrenomClient TEXT,
                memAdresseClient TEXT,
                txtCodePostalClient TEXT,
                txtVilleClient TEXT,
                txtPaysClient TEXT,
                memNoteClient TEXT,
                txtMailClient TEXT,
                txtTelFixeClient TEXT,
                txtTelMobileClient TEXT,
                txtOrganisationClient TEXT,
                txtOrigineContactClient TEXT,
                txtIdentTVAClient TEXT,
                txtSIRETClient TEXT,
                dtDernModifClient TEXT
            );
            CREATE TABLE t_Sejour (
                IdSejour INTEGER PRIMARY KEY,
                txtNomSejour TEXT,
                IdClient INTEGER,
                IdPartenaire INTEGER,
                memNoteAdresseSejour TEXT,
                txtStatutSejour TEXT,
                bolNoShowSejour INTEGER,
                memNoteSejour TEXT,
                memNoteTempoSejour TEXT,
                memNoteInterneSejour TEXT,
                dtFactureSejour TEXT,
                intNumFactureSejour INTEGER,
                txtNationaliteSejour TEXT,
                txtMailSejour TEXT,
                txtTelFixeSejour TEXT,
                txtTelMobileSejour TEXT,
                txtReferencePartenaireSejour TEXT,
                txtReferenceDistributeurSejour TEXT,
                dtHeureArriveeSejour TEXT,
                txtNomFactClientSejour TEXT,
                txtIdentTVAClientSejour TEXT,
                txtCodePostalClientSejour TEXT,
                txtVilleClientSejour TEXT,
                txtPaysClientSejour TEXT,
                txtDivers1Sejour TEXT,
                txtDivers2Sejour TEXT,
                txtMotifExtourneSejour TEXT
            );
            CREATE TABLE t_Resa (
                IdResa INTEGER PRIMARY KEY,
                IdSejour INTEGER,
                IdChambre INTEGER,
                dtDebutResa TEXT,
                dtFinResa TEXT,
                intNbAdulteResa INTEGER,
                intNbEnfantResa INTEGER,
                intNbBebeResa INTEGER,
                dblPrixTTCResa REAL,
                IdTypeResa INTEGER,
                dblTaxeSejourResa REAL,
                memNoteResa TEXT,
                memNoteInterneResa TEXT,
                dtResa TEXT
            );
            CREATE TABLE t_Occupant (
                IdOccupant INTEGER PRIMARY KEY,
                IdResa INTEGER,
                txtNomOccupant TEXT
            );
            CREATE TABLE t_Conso (
                IdConso INTEGER PRIMARY KEY,
                IdSejour INTEGER,
                IdResa INTEGER,
                IdProduit INTEGER,
                dtConso TEXT,
                intQteConso INTEGER,
                dblPrixTTCConso REAL,
                dblTauxTVAConso REAL,
                txtNomProduitConso TEXT,
                bolAnnuleConso INTEGER
            );
            CREATE TABLE t_Reglement (
                IdReglement INTEGER PRIMARY KEY,
                IdSejour INTEGER,
                dtReglement TEXT,
                txtTypeReglement TEXT,
                dblReglement REAL,
                bolAnnuleReglement INTEGER
            );
            """
        )

        conn.execute(
            """
            INSERT INTO t_Etablissement VALUES (
                0, 'Hôtel Panorama', 'J.P.D Hotel', '2 Cours Honoré Cresp, Hôtel Panorama',
                '06130', 'Grasse', 'FRANCE', 'FR55823344809', '82334480900012',
                'RCS Grasse', 'SAS', 10000.0
            )
            """
        )
        conn.execute("INSERT INTO t_NumFacture VALUES (17322)")
        conn.executemany(
            "INSERT INTO t_Chambre VALUES (?, ?, ?, ?, ?, ?)",
            [
                (0, "CHAMBRE INCONNUE", 0, 0.0, None, 0),
                (1, "Aucune", 12, 0.0, None, 0),
                (4, "Annulation", 1, 65535.0, "656739", 0),
                (3, "103/4", 2, 12632256.0, None, 0),
                (2, "102", 1, 12632256.0, "469744", 0),
                (6, "201", 4, 65535.0, "329667,,405126", 1),
            ],
        )
        conn.executemany(
            "INSERT INTO t_Partenaire VALUES (?, ?)",
            [(0, "DIRECT"), (113069, "Booking.com"), (113219, "WuBook")],
        )
        conn.executemany(
            "INSERT INTO t_Produit VALUES (?, ?, ?, ?, ?)",
            [
                (-1, "Acompte", 0.0, 10.0, 0),
                (22, "A - Petit Déjeuner", 10.0, 10.0, 1),
                (16922, "Taxi", 20.0, 10.0, 1),
                (4332, "Taxi", 10.0, 20.0, 0),
            ],
        )
        conn.execute(
            """
            INSERT INTO t_Client VALUES (
                424134, 'Théatre de Grasse', NULL, '2 Av Maximin', '06130', 'Grasse', 'FRANCE',
                'Facturation mensuelle', 'contact@theatre.fr', '0493000000', NULL,
                'Régie', 'Aoitef', NULL, NULL, '2026-06-07 10:03:53'
            )
            """
        )
        # 1: R -> parti ; 2: F -> parti ; 3: E passée -> parti ; 4: E active -> en_cours ;
        # 5: A no_show -> no_show ; 6/7/8: C, O, A annulé -> exclus
        conn.executemany(
            """
            INSERT INTO t_Sejour (
                IdSejour, txtNomSejour, IdClient, IdPartenaire, memNoteAdresseSejour,
                txtStatutSejour, bolNoShowSejour, memNoteSejour, memNoteTempoSejour, memNoteInterneSejour,
                dtFactureSejour, intNumFactureSejour, txtNationaliteSejour, txtMailSejour,
                txtTelFixeSejour, txtTelMobileSejour, txtReferencePartenaireSejour,
                txtReferenceDistributeurSejour, dtHeureArriveeSejour, txtNomFactClientSejour,
                txtIdentTVAClientSejour, txtCodePostalClientSejour, txtVilleClientSejour,
                txtPaysClientSejour, txtDivers1Sejour, txtDivers2Sejour, txtMotifExtourneSejour
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            [
                (
                    100, "Dupont\u200b\x00 Jean", 424134, 113069, "10 Rue Haute",
                    "R", 0, "Note publique", "Tempo", "Interne",
                    "2026-10-12 00:00:00", 17320, "FRANCE", "jean@exemple.fr",
                    None, "0600000001", "BK-100", "9000001", "1899-12-30 15:30:00",
                    "Dupont SA", "FR001", "06130", "Grasse", "FRANCE", "14h", "moto", None,
                ),
                (
                    101, "Martin Paul", 0, 0, None,
                    "F", 0, None, None, None,
                    "2026-11-20 00:00:00", 17321, "ITALIE", None,
                    None, None, None, None, None,
                    None, None, None, None, None, None, None, None,
                ),
                (
                    102, "Ancien En Cours", 0, 113219, None,
                    "E", 0, None, None, None,
                    None, None, None, None,
                    None, None, None, "9000002", None,
                    None, None, None, None, None, None, None, None,
                ),
                (
                    103, "En Cours Actuel", 0, 113219, None,
                    "E", 0, None, None, None,
                    None, None, None, None,
                    None, None, None, "9000003", None,
                    None, None, None, None, None, None, None, None,
                ),
                (
                    104, "Absent NoShow", 0, 113069, None,
                    "A", 1, None, None, None,
                    None, None, None, None,
                    None, None, None, "9000004", None,
                    None, None, None, None, None, None, None, "Client non présenté",
                ),
                (
                    105, "Confirme Exclu", 0, 0, None,
                    "C", 0, None, None, None,
                    None, None, None, None,
                    None, None, None, "9000005", None,
                    None, None, None, None, None, None, None, None,
                ),
                (
                    106, "Option Exclu", 0, 0, None,
                    "O", 0, None, None, None,
                    None, None, None, None,
                    None, None, None, None, None,
                    None, None, None, None, None, None, None, None,
                ),
                (
                    107, "Annule Exclu", 0, 0, None,
                    "A", 0, None, None, None,
                    None, None, None, None,
                    None, None, None, None, None,
                    None, None, None, None, None, None, None, None,
                ),
            ],
        )
        conn.executemany(
            "INSERT INTO t_Resa VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    1001, 100, 6, "2026-10-10", "2026-10-12", 2, 1, 0,
                    170.0, 8112, 8.0, "Note resa", None, "2026-10-01 10:00:00",
                ),
                (
                    1002, 101, 3, "2026-11-18", "2026-11-21", 1, 0, 0,
                    100.0, 77781, 7.0, None, None, "2026-11-10 09:00:00",
                ),
                (
                    1003, 102, 2, "2026-11-20", "2026-11-25", 1, 0, 0,
                    250.0, 343184, 10.0, None, None, "2026-11-15 11:00:00",
                ),
                (
                    1004, 103, 6, "2026-11-26", "2026-11-29", 2, 0, 0,
                    240.0, 214325, 12.0, None, None, "2026-11-20 14:00:00",
                ),
                (
                    1005, 104, 4, "2026-11-22", "2026-11-23", 1, 0, 0,
                    80.0, 16656, 0.0, None, None, "2026-11-01 08:00:00",
                ),
                (
                    1006, 105, 6, "2027-01-10", "2027-01-12", 2, 0, 0,
                    180.0, 16656, 8.0, None, None, "2026-11-20 10:00:00",
                ),
                (
                    1007, 106, 2, "2027-02-10", "2027-02-12", 2, 0, 0,
                    160.0, 16656, 8.0, None, None, "2026-11-20 10:00:00",
                ),
                (
                    1008, 107, 1, "2026-11-24", "2026-11-25", 1, 0, 0,
                    75.0, 16656, 0.0, None, None, "2026-11-20 10:00:00",
                ),
            ],
        )
        conn.execute("INSERT INTO t_Occupant VALUES (1, 1001, 'Dupont Claire')")
        conn.executemany(
            "INSERT INTO t_Conso VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (1, 100, 1001, 22, "2026-10-11 08:30:00", 2, 20.0, 10.0, None, 0),
                (2, 100, None, 22, "2026-10-11 09:00:00", -2, -10.0, 10.0, "Petit Déjeuner", 0),
                (3, 101, None, 16922, "2026-11-19 12:00:00", 3, 2.90, 20.0, "Boisson", 0),
                (4, 101, None, 22, "2026-11-19 12:00:00", 1, 10.0, 10.0, "Annulée", 1),
                (5, 105, None, 22, "2026-11-20 12:00:00", 1, 10.0, 10.0, "Exclue", 0),
            ],
        )
        conn.executemany(
            "INSERT INTO t_Reglement VALUES (?, ?, ?, ?, ?, ?)",
            [
                (1, 100, "2026-10-12 00:00:00", "Transfert d'argent", 190.90, 0),
                (2, 100, "2026-10-12 00:00:00", "Espèces", -10.0, 0),
                (3, 101, "2026-11-20 00:00:00", None, 109.90, 0),
                (4, 101, "2026-11-20 00:00:00", "Carte bancaire", 50.0, 1),
                (5, 105, "2026-11-20 00:00:00", "Carte bancaire", 180.0, 0),
            ],
        )
        conn.commit()


def test_transformations_unitaires() -> None:
    assert nettoyer_texte("  Liquori \u200b\x00Anne  ") == "Liquori Anne"
    assert nettoyer_texte("  \u200b ") is None
    assert nettoyer_bloc_texte("Ligne 1\r\n\r\nLigne \u200b2\n") == "Ligne 1\nLigne 2"
    assert couleur_access_en_hex(65535.0) == "#ffff00"
    assert couleur_access_en_hex(12632256.0) == "#c0c0c0"

    assert mapper_statut_reservation("C", 0, date(2027, 1, 1)) is None
    assert mapper_statut_reservation("O", 0, date(2027, 1, 1)) is None
    assert mapper_statut_reservation("A", 0, date(2026, 10, 1)) is None
    assert mapper_statut_reservation("A", 1, date(2026, 10, 1)) is StatutReservation.no_show
    assert mapper_statut_reservation("R", 0, date(2026, 10, 1)) is StatutReservation.parti
    assert mapper_statut_reservation("F", 0, date(2027, 1, 1)) is StatutReservation.parti
    assert mapper_statut_reservation("E", 0, date(2026, 11, 26)) is StatutReservation.parti
    assert mapper_statut_reservation("E", 0, date(2026, 11, 27)) is StatutReservation.en_cours

    assert mapper_mode_paiement("Transfert d'argent") == "ota"
    assert mapper_mode_paiement("Transfert d'argent (seulement cartes virtuelles)") == "ota"
    assert mapper_mode_paiement("Carte virtuelle") == "ota"
    assert mapper_mode_paiement("Chèques Vacances (on ne rembourse pas la monnaie)") == "cheques_vacances"
    assert mapper_mode_paiement(None) == "non_renseigne"
    with pytest.raises(ErreurImport):
        mapper_mode_paiement("Bitcoin")

    assert transformer_consommation(
        libelle_produit=None,
        libelle_catalogue="A - Petit Déjeuner",
        quantite_raw=-2,
        prix_ttc_raw=-10.0,
        taux_tva_raw=10.0,
    ) == ("A - Petit Déjeuner", 2, -500, 100)
    assert transformer_consommation(
        libelle_produit="Boisson",
        libelle_catalogue=None,
        quantite_raw=3,
        prix_ttc_raw=2.90,
        taux_tva_raw=20.0,
    ) == ("Boisson (×3)", 1, 290, 200)
    assert transformer_consommation(
        libelle_produit="Rien",
        libelle_catalogue=None,
        quantite_raw=0,
        prix_ttc_raw=0.0,
        taux_tva_raw=10.0,
    ) is None

    assert calculer_hebergement(170.0, 2) == (8500, None)
    assert calculer_hebergement(100.0, 3) == (3333, 10000)

    taxe_map = {200: 11, 100: 12, 80: 13, 50: 14}
    assert calculer_taxe_sejour(8.0, 2, 2, taxe_map) == (ModeCalculTaxeSejour.par_adulte_et_nuit, 11, 200, 2, 4, True)
    assert calculer_taxe_sejour(7.0, 1, 3, taxe_map) == (ModeCalculTaxeSejour.forfait_sejour, None, 700, 0, 1, False)
    assert calculer_taxe_sejour(0.0, 2, 2, taxe_map) is None

    dt_24 = parse_datetime_paris_utc("2023-02-21 24:00:00")
    assert dt_24 is not None and dt_24.isoformat() == "2023-02-21T23:00:00+00:00"


def test_importer_panorama_simulation_et_application(tmp_path: Path, base) -> None:
    sqlite_path = tmp_path / "panorama.sqlite3"
    _creer_sqlite_panorama(sqlite_path)
    gz_path = tmp_path / "panorama.sqlite3.gz"
    gz_path.write_bytes(gzip.compress(sqlite_path.read_bytes()))

    with get_session_globale() as session:
        admin = User(
            email="superadmin@exemple.fr",
            nom="Super Admin",
            password_hash=hash_password("MotDePasse123!"),
            actif=True,
            est_super_admin=True,
        )
        session.add(admin)
        session.commit()

    # 1. Simulation via CLI main() sur .sqlite3.gz -> aucun hôtel créé
    monkeypatch_argv = [
        "importer_panorama.py",
        str(gz_path),
        "--slug",
        "panorama-test",
        "--nom",
        "Hôtel Panorama Test",
        "--admin",
        "superadmin@exemple.fr",
    ]
    ancien_argv = sys.argv
    sys.argv = monkeypatch_argv
    try:
        from scripts.importer_panorama import main

        main()
    finally:
        sys.argv = ancien_argv

    resume_sim = importer_panorama(
        gz_path,
        slug="panorama-test",
        nom="Hôtel Panorama Test",
        admin_email="superadmin@exemple.fr",
        appliquer=False,
    )
    assert resume_sim["reservations"] == 5
    assert resume_sim["sejours"] == 5
    assert resume_sim["prochain_numero_facture"] == 17323

    with get_session_globale() as session:
        assert session.exec(select(Hotel).where(Hotel.slug == "panorama-test")).first() is None

    # 2. Import réel
    resume = importer_panorama(
        gz_path,
        slug="panorama-test",
        nom="Hôtel Panorama Test",
        admin_email="superadmin@exemple.fr",
        appliquer=True,
    )
    hotel_id = resume["hotel_id"]
    assert resume["chambres"] == 5
    assert resume["clients"] == 1
    assert resume["produits"] == 3
    assert resume["reservations"] == 5
    assert resume["sejours"] == 5
    assert resume["consommations"] == 3
    assert resume["reglements"] == 3
    assert resume["evenements"] == 0
    assert resume["hebergement_centimes"] == 84000
    assert resume["taxes_centimes"] == 3700
    assert resume["consommations_centimes"] == 1290
    assert resume["reglements_centimes"] == 29080

    with contexte_hotel(hotel_id):
        with get_session(hotel_id) as session:
            identite = session.exec(select(IdentiteFacturation)).one()
            assert identite.nom_commercial == "Hôtel Panorama"
            assert identite.denomination == "J.P.D Hotel"
            assert identite.adresse_siege == "2 Cours Honoré Cresp\n06130 Grasse"
            assert identite.capital_centimes == 1000000

            compteur = session.exec(select(CompteurFacture)).one()
            assert compteur.dernier_numero == 17322

            chambres = session.exec(select(Chambre).order_by(Chambre.position)).all()
            assert [c.nom for c in chambres] == ["102", "103", "201", "Annulation", "Aucune"]
            assert [c.etage for c in chambres] == [1, 1, 2, 0, 0]
            assert chambres[-2].type_chambre_id is None
            assert chambres[-1].type_chambre_id is None

            type_balcon = session.exec(select(TypeChambre).where(TypeChambre.wubook_id == 329667)).one()
            assert type_balcon.disponibilite == 1

            produits = {p.nom: p for p in session.exec(select(Produit)).all()}
            assert "Taxi" in produits
            assert "Taxi (TVA 20 %)" in produits

            modes = {m.code for m in session.exec(select(ModePaiement)).all()}
            assert {"ota", "cheques_vacances", "lien_paiement", "internet", "non_renseigne"}.issubset(modes)

            clients = session.exec(select(Client)).all()
            assert len(clients) == 1
            assert clients[0].nom == "Théatre de Grasse"

            reservations = session.exec(select(Reservation).order_by(Reservation.id)).all()
            statuts = [r.statut for r in reservations]
            assert statuts == [
                StatutReservation.parti,
                StatutReservation.parti,
                StatutReservation.parti,
                StatutReservation.en_cours,
                StatutReservation.no_show,
            ]
            assert reservations[0].nom_occupant == "Dupont Jean"
            assert reservations[0].partenaire == "Booking.com"
            assert reservations[0].heure_check_in == "15:30"
            assert reservations[0].numero_facture == 17320

            sejours = session.exec(select(Sejour).order_by(Sejour.id)).all()
            assert sejours[0].nom_client == "Dupont Claire"
            assert sejours[0].prix_nuit_centimes == 8500
            assert sejours[0].montant_total_centimes is None
            assert sejours[1].prix_nuit_centimes == 3333
            assert sejours[1].montant_total_centimes == 10000

            taxes = session.exec(select(SejourTaxeSejour).order_by(SejourTaxeSejour.id)).all()
            assert len(taxes) == 4
            assert taxes[0].mode_calcul == ModeCalculTaxeSejour.par_adulte_et_nuit
            assert taxes[1].mode_calcul == ModeCalculTaxeSejour.forfait_sejour
            dates_taxes = session.exec(select(SejourTaxeSejourDate)).all()
            assert len(dates_taxes) == 10  # 2 + 5 + 3 nuits (pas de dates pour le forfait)

            assert len(session.exec(select(SejourEtiquette)).all()) == 4
            assert len(session.exec(select(Consommation)).all()) == 3
            regls = session.exec(select(Reglement).order_by(Reglement.id)).all()
            assert [r.mode for r in regls] == ["ota", "especes", "non_renseigne"]
            assert [r.montant_centimes for r in regls] == [19090, -1000, 10990]
            assert session.exec(select(sa.func.count()).select_from(Evenement)).one() == 0
