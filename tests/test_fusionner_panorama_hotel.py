import gzip
import sqlite3
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlmodel import select

from ma_receptionniste.db import get_session, get_session_globale
from ma_receptionniste.models import (
    Chambre,
    Client,
    CompteurFacture,
    Consommation,
    Etiquette,
    Evenement,
    Facture,
    Historique,
    Hotel,
    ImportanceEvenement,
    ModePaiement,
    Produit,
    Reglement,
    Reservation,
    Sejour,
    SejourEtiquette,
    SejourTaxeSejour,
    StatutReservation,
    TaxeSejour,
    TypeChambre,
    TypeDestinataire,
    TypeFacture,
)
from ma_receptionniste.tenant import contexte_hotel
from scripts.fusionner_panorama_hotel import (
    MAPPING_PRODUITS_EXISTANTS,
    cle_normalisee,
    fusionner_panorama_hotel,
)
from scripts.importer_panorama import ErreurImport

_PRODUITS_EXISTANTS_PROD: tuple[tuple[str, int, int], ...] = (
    ("Petit-Déjeuner", 1000, 100),
    ("Parking", 1000, 200),
    ("Linge", 1500, 200),
    ("Ticket de sortie (indigo)", 700, 200),
    ("Recharge électrique", 1500, 200),
    ("Discount", 0, 100),
    ("Embout de chargeur", 500, 100),
    ("Lit bébé", 500, 100),
    ("check-in avant 14h30", 1500, 100),
    ("Animal", 500, 100),
    ("Mini-Frigo", 500, 100),
    ("Plateau D'accueil", 500, 100),
    ("Personne suplémentaire", 1500, 100),
    ("Check-out late (1H)", 1000, 100),
    ("cafe chocolat thé", 200, 200),
    ("Caution", 5000, 100),
    ("carte perdu", 500, 100),
    ("Frais d’annulation", 1000, 100),
    ("Caution Rendue", -5000, 100),
    ("Petit-déjeuner Enfant", 700, 100),
)

_MODES_EXISTANTS_PROD: tuple[tuple[str, str, bool, bool], ...] = (
    ("carte", "Carte bancaire", True, False),
    ("especes", "Espèces", True, False),
    ("virement", "Virement", True, False),
    ("cheque", "Chèque vacances", True, False),
    ("ota", 'OTA (prépayé)"carte virtuelle"', True, True),
    ("780714c8290340db8de85b63401c5673", "Lien de paiement", True, False),
    ("df220bdefeea494a892bc7d728383ced", "Internet", True, False),
)


def _preparer_hotel_reprise(slug: str = "panorama-reprise") -> int:
    with get_session_globale() as session:
        hotel = Hotel(
            uuid=str(uuid4()),
            slug=slug,
            nom="Hôtel Panorama",
            actif=True,
            wubook_sync_auto=True,
        )
        session.add(hotel)
        session.commit()
        session.refresh(hotel)
        hotel_id = int(hotel.id)

    with contexte_hotel(hotel_id):
        with get_session(hotel_id) as session:
            type_ch = TypeChambre(
                hotel_id=hotel_id,
                libelle="Double Classique",
                nom_raccourci="2C",
                prix_defaut=75.0,
                prix_mini=55.0,
            )
            session.add(type_ch)
            session.flush()

            ch_101 = Chambre(hotel_id=hotel_id, nom="101", position=1, etage=1, type_chambre_id=type_ch.id)
            ch_102 = Chambre(hotel_id=hotel_id, nom="102", position=2, etage=1, type_chambre_id=type_ch.id)
            ch_103 = Chambre(hotel_id=hotel_id, nom="103", position=3, etage=1, type_chambre_id=type_ch.id)
            ch_ann = Chambre(hotel_id=hotel_id, nom="Annulation", position=4, etage=0, type_chambre_id=None)
            session.add_all([ch_101, ch_102, ch_103, ch_ann])
            session.flush()

            for nom, prix_c, tva_mille in _PRODUITS_EXISTANTS_PROD:
                session.add(
                    Produit(
                        hotel_id=hotel_id,
                        nom=nom,
                        prix_unitaire_centimes=prix_c,
                        taux_tva_pour_mille=tva_mille,
                        actif=True,
                    )
                )

            for code, libelle, actif, ota in _MODES_EXISTANTS_PROD:
                session.add(
                    ModePaiement(
                        hotel_id=hotel_id,
                        code=code,
                        libelle=libelle,
                        cle_libelle=libelle.casefold(),
                        actif=actif,
                        ota=ota,
                    )
                )

            client = Client(hotel_id=hotel_id, nom="Client Existant")
            taxe = TaxeSejour(hotel_id=hotel_id, nom="Taxe de séjour", prix_unitaire_centimes=200, par_defaut=True)
            etiq = Etiquette(hotel_id=hotel_id, nom="VIP", couleur="#ff0000")
            evt = Evenement(
                hotel_id=hotel_id,
                date_debut=date(2026, 12, 1),
                date_fin=date(2026, 12, 2),
                importance=ImportanceEvenement.informative,
                note="Note existante",
            )
            compteur = CompteurFacture(hotel_id=hotel_id, dernier_numero=73)
            session.add_all([client, taxe, etiq, evt, compteur])
            session.flush()

            res_exist = Reservation(
                hotel_id=hotel_id,
                client_id=client.id,
                rcode=777001,
                statut=StatutReservation.en_cours,
                nom_occupant="Existant Prod",
                numero_facture=73,
                date_facture=date(2026, 12, 10),
            )
            session.add(res_exist)
            session.flush()

            sej_exist = Sejour(
                hotel_id=hotel_id,
                reservation_id=int(res_exist.id),
                chambre_id=int(ch_102.id),
                type_chambre_id=type_ch.id,
                date_debut=date(2026, 12, 10),
                date_fin=date(2026, 12, 12),
                prix_nuit_centimes=9000,
                arrive=True,
            )
            session.add(sej_exist)
            session.flush()

            session.add(SejourEtiquette(hotel_id=hotel_id, sejour_id=int(sej_exist.id), etiquette_id=int(etiq.id)))
            session.add(
                SejourTaxeSejour(
                    hotel_id=hotel_id,
                    sejour_id=int(sej_exist.id),
                    taxe_sejour_id=int(taxe.id),
                    libelle="Taxe de séjour",
                    prix_unitaire_centimes=200,
                    quantite_par_nuit=1,
                    quantite=2,
                )
            )
            session.add(
                Facture(
                    hotel_id=hotel_id,
                    reservation_id=int(res_exist.id),
                    numero=73,
                    cle_idempotence="facture-73",
                    type_facture=TypeFacture.facture,
                    date_emission=date(2026, 12, 10),
                    date_echeance=date(2026, 12, 10),
                    nom_facture="F-73",
                    destinataire_type=TypeDestinataire.particulier,
                    destinataire_nom="Client Existant",
                    destinataire_adresse="Grasse",
                    hotel_taux_hebergement_pour_mille=100,
                    hotel_delai_paiement_jours=0,
                    taxe_sejour_centimes=400,
                    total_ht_centimes=16364,
                    total_tva_centimes=1636,
                    total_prestations_ttc_centimes=18000,
                    total_a_payer_centimes=18400,
                    montant_regle_centimes=18400,
                    solde_centimes=0,
                )
            )
            session.add(
                Historique(
                    hotel_id=hotel_id,
                    reservation_id=int(res_exist.id),
                    description="Création existante",
                    date=datetime(2026, 12, 10, 10, 0, tzinfo=UTC),
                )
            )
            session.commit()
    return hotel_id


def _creer_sqlite_fusion(chemin: Path, *, rcode_collision: int | None = None) -> None:
    with sqlite3.connect(chemin) as conn:
        conn.executescript(
            """
            CREATE TABLE t_Chambre (IdChambre INTEGER PRIMARY KEY, txtNomChambre TEXT);
            CREATE TABLE t_Partenaire (IdPartenaire INTEGER PRIMARY KEY, txtNomPartenaire TEXT);
            CREATE TABLE t_Produit (
                IdProduit INTEGER PRIMARY KEY,
                txtNomProduit TEXT,
                dblPrixVenteTTCProduit REAL,
                dblTauxTVAVenteProduit REAL,
                bolActifProduit INTEGER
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
            CREATE TABLE t_Occupant (IdOccupant INTEGER PRIMARY KEY, IdResa INTEGER, txtNomOccupant TEXT);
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
        conn.executemany(
            "INSERT INTO t_Chambre VALUES (?, ?)",
            [
                (1, "Aucune"),
                (2, "102"),
                (3, "103/4"),
                (4, "Annulation"),
            ],
        )
        conn.executemany(
            "INSERT INTO t_Partenaire VALUES (?, ?)",
            [(0, "DIRECT"), (113069, "Booking.com")],
        )
        conn.executemany(
            "INSERT INTO t_Produit VALUES (?, ?, ?, ?, ?)",
            [
                (-1, "Acompte", 0.0, 10.0, 0),
                (22, "A - Petit Déjeuner", 10.0, 10.0, 1),
                (16397, "Réduction", 0.0, 10.0, 1),
                (124960, "Lessive", 15.0, 10.0, 1),
                (4335, "Chargeur USB", 7.0, 10.0, 1),
                (154810, "Frais d'annulation", 0.0, 10.0, 1),
                (16922, "Taxi", 20.0, 10.0, 1),
                (4332, "Taxi", 10.0, 20.0, 0),
                (84135, "Espèce", 0.0, 0.0, 1),
                (84136, "Carte Bleue", 0.0, 0.0, 1),
                (124723, "Echange Argent", 0.0, 0.0, 1),
                (24, "Whisky Soda", 5.0, 20.0, 1),
                (338909, "Taxe de séjour", 2.0, 0.0, 1),
            ],
        )
        rcode_1 = str(rcode_collision) if rcode_collision is not None else "900100"
        conn.executemany(
            """
            INSERT INTO t_Sejour VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            [
                (
                    100, "Dupont Jean", 424134, 113069, "10 Rue Haute",
                    "R", 0, "Note", None, "Interne",
                    "2026-10-12 00:00:00", 17320, "FRANCE", "jean@exemple.fr",
                    None, "0600000001", "BK-100", rcode_1, "1899-12-30 15:30:00",
                    None, None, None, None, None, None, None, None,
                ),
                (
                    101, "Martin Paul", 0, 0, None,
                    "F", 0, None, None, None,
                    "2026-11-20 00:00:00", 17321, "ITALIE", None,
                    None, None, None, None, None,
                    None, None, None, None, None, None, None, None,
                ),
                (
                    102, "En Cours Recente", 0, 0, None,
                    "E", 0, None, None, None,
                    None, None, None, None,
                    None, None, None, "900102", None,
                    None, None, None, None, None, None, None, None,
                ),
                (
                    468233, "Doublon Prod Exclu", 0, 113069, None,
                    "F", 0, None, None, None,
                    None, None, None, None,
                    None, None, None, "777001", None,
                    None, None, None, None, None, None, None, None,
                ),
                (
                    104, "NoShow Exclu", 0, 0, None,
                    "A", 1, None, None, None,
                    None, None, None, None,
                    None, None, None, None, None,
                    None, None, None, None, None, None, None, "Absent",
                ),
                (
                    105, "Confirme Exclu", 0, 0, None,
                    "C", 0, None, None, None,
                    None, None, None, None,
                    None, None, None, None, None,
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
                    1001, 100, 1, "2025-10-10", "2025-10-12", 2, 0, 0,
                    160.0, None, 8.0, None, None, "2025-10-01 10:00:00",
                ),
                (
                    1002, 101, 3, "2026-11-18", "2026-11-21", 1, 0, 0,
                    100.0, None, 6.0, None, None, "2026-11-10 09:00:00",
                ),
                (
                    1003, 102, 4, "2026-11-28", "2026-11-30", 1, 0, 0,
                    120.0, None, 4.0, None, None, "2026-11-20 11:00:00",
                ),
                (
                    1004, 468233, 2, "2027-01-09", "2027-01-10", 2, 0, 0,
                    90.0, None, 4.0, None, None, "2026-11-20 11:00:00",
                ),
                (
                    1005, 104, 2, "2026-11-22", "2026-11-23", 1, 0, 0,
                    80.0, None, 0.0, None, None, "2026-11-01 08:00:00",
                ),
                (
                    1006, 105, 2, "2027-01-10", "2027-01-12", 2, 0, 0,
                    180.0, None, 8.0, None, None, "2026-11-20 10:00:00",
                ),
                (
                    1007, 106, 2, "2027-02-10", "2027-02-12", 2, 0, 0,
                    160.0, None, 8.0, None, None, "2026-11-20 10:00:00",
                ),
                (
                    1008, 107, 2, "2026-11-24", "2026-11-25", 1, 0, 0,
                    75.0, None, 0.0, None, None, "2026-11-20 10:00:00",
                ),
            ],
        )
        conn.execute("INSERT INTO t_Occupant VALUES (1, 1001, 'Dupont Claire')")
        conn.executemany(
            "INSERT INTO t_Conso VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                # Ancien libellé conso "Petit Déjeuner" -> doit prendre le nom canonique "Petit-Déjeuner"
                (1, 100, 1001, 22, "2025-10-11 08:30:00", 2, 20.0, 10.0, "Petit Déjeuner", 0),
                # Matchings validés : Réduction -> Discount, Lessive -> Linge, Chargeur USB -> Embout de chargeur
                (2, 100, 1001, 16397, "2025-10-11 09:00:00", 1, -10.0, 10.0, "Geste", 0),
                (3, 100, 1001, 124960, "2025-10-11 09:15:00", 1, 15.0, 10.0, "Lavage", 0),
                (4, 101, 1002, 4335, "2026-11-19 10:00:00", 1, 7.0, 10.0, "Thé", 0),
                (5, 101, 1002, 154810, "2026-11-19 10:30:00", 1, 12.0, 10.0, "Annulation", 0),
                # 2 nouveaux produits historiques : Taxi et Taxi (TVA 20 %)
                (6, 101, 1002, 16922, "2026-11-19 11:00:00", 1, 20.0, 10.0, "Course", 0),
                (7, 101, 1002, 4332, "2026-11-19 11:30:00", 1, 10.0, 20.0, "Course 20", 0),
                # 3 hors catalogue : conservés en consommations, exclus de la table produit
                (8, 102, 1003, 84135, "2026-11-28 24:00:00", 1, -5.0, 0.0, "Ajust", 0),
                (9, 102, 1003, 84136, "2026-11-29 12:00:00", 1, -10.0, 0.0, "Ajust CB", 0),
                (10, 102, 1003, 124723, "2026-11-29 13:00:00", 1, 5.0, 0.0, "Monnaie", 0),
                # Annulée / exclue
                (11, 102, 1003, 22, "2026-11-29 14:00:00", 1, 10.0, 10.0, "Annulée", 1),
                (12, 468233, 1004, 22, "2027-01-09 08:00:00", 1, 10.0, 10.0, "Doublon", 0),
            ],
        )
        conn.executemany(
            "INSERT INTO t_Reglement VALUES (?, ?, ?, ?, ?, ?)",
            [
                (1, 100, "2025-10-12 00:00:00", "Transfert d'argent", 100.0, 0),
                (2, 100, "2025-10-12 00:00:00", "Chèques Vacances (on ne rembourse pas la monnaie)", 50.0, 0),
                (3, 100, "2025-10-12 00:00:00", "Carte bancaire", 35.0, 0),
                (4, 101, "2026-11-20 00:00:00", "Chèque", 80.0, 0),
                (5, 101, "2026-11-20 00:00:00", "Lien de paiement", 39.0, 0),
                (6, 101, "2026-11-20 00:00:00", "Internet", 20.0, 0),
                (7, 102, "2026-11-30 00:00:00", "Virement Bancaire", 50.0, 0),
                (8, 102, "2026-11-30 00:00:00", "Espèces", 30.0, 0),
                (9, 102, "2026-11-30 00:00:00", None, 30.0, 0),
                (10, 102, "2026-11-30 00:00:00", "Espèces", 0.0, 0),  # ignoré (0 €)
                (11, 102, "2026-11-30 00:00:00", "Carte bancaire", 25.0, 1),  # annulé
                (12, 468233, "2027-01-09 00:00:00", "Carte bancaire", 90.0, 0),  # doublon exclu
            ],
        )
        conn.commit()


def test_cle_normalisee_et_mapping_produits() -> None:
    assert cle_normalisee("Frais d’annulation") == cle_normalisee("Frais d'annulation")
    assert cle_normalisee("  Plateau  D‘accueil ") == "plateau d'accueil"
    assert len(MAPPING_PRODUITS_EXISTANTS) == 17


def test_fusionner_panorama_dry_run_application_et_gardefous(tmp_path: Path, base) -> None:
    hotel_id = _preparer_hotel_reprise()
    sqlite_path = tmp_path / "panorama_fusion.sqlite3"
    _creer_sqlite_fusion(sqlite_path)
    gz_path = tmp_path / "panorama_fusion.sqlite3.gz"
    gz_path.write_bytes(gzip.compress(sqlite_path.read_bytes()))

    # 1. Dry-run : aucune mutation en base
    res_dry = fusionner_panorama_hotel(gz_path, slug="panorama-reprise", appliquer=False)
    assert res_dry["produits_matches"] == 5
    assert res_dry["produits_ajoutes"] == 2
    assert res_dry["modes_matches"] == 7
    assert res_dry["modes_ajoutes"] == 2
    assert res_dry["reservations"] == 3
    assert res_dry["sejours"] == 3
    assert res_dry["consommations"] == 10
    assert res_dry["reglements"] == 9
    assert res_dry["hebergement_centimes"] == 38000
    assert res_dry["consommations_centimes"] == 6400
    assert res_dry["reglements_centimes"] == 43400

    with contexte_hotel(hotel_id):
        with get_session(hotel_id) as session:
            assert session.exec(select(sa.func.count()).select_from(Reservation)).one() == 1
            assert session.exec(select(sa.func.count()).select_from(Produit)).one() == 20
            assert session.exec(select(sa.func.count()).select_from(ModePaiement)).one() == 7

    # 2. Collision rcode avec réservation existante -> refusée et rollback
    collision_path = tmp_path / "panorama_collision.sqlite3"
    _creer_sqlite_fusion(collision_path, rcode_collision=777001)
    with pytest.raises(ErreurImport, match="Collision rcode"):
        fusionner_panorama_hotel(collision_path, slug="panorama-reprise", appliquer=True)

    # 3. Fusion réelle
    res = fusionner_panorama_hotel(gz_path, slug="panorama-reprise", appliquer=True)
    assert res["produits_total"] == 22
    assert res["modes_total"] == 9
    assert res["chambres_total"] == 4
    assert res["clients_total"] == 1
    assert res["factures_total"] == 1
    assert res["compteur_facture"] == 73

    with contexte_hotel(hotel_id):
        with get_session(hotel_id) as session:
            # Chambres intactes (0 ajout)
            chambres = {c.nom: c for c in session.exec(select(Chambre)).all()}
            assert set(chambres) == {"101", "102", "103", "Annulation"}

            # Produits : 20 existants intacts + 2 ajoutés inactifs, hors catalogue exclus
            produits = {p.nom: p for p in session.exec(select(Produit)).all()}
            assert len(produits) == 22
            assert produits["Taxi"].actif is False
            assert produits["Taxi"].categorie is None
            assert produits["Taxi (TVA 20 %)"].actif is False
            assert produits["Taxi (TVA 20 %)"].taux_tva_pour_mille == 200
            for exclu in ("Espèce", "Carte Bleue", "Echange Argent", "Whisky Soda", "Taxe de séjour"):
                assert exclu not in produits

            # Modes : 7 existants + cheque_bancaire et non_renseigne inactifs
            modes = {m.code: m for m in session.exec(select(ModePaiement)).all()}
            assert len(modes) == 9
            assert modes["cheque"].libelle == "Chèque vacances"
            assert modes["cheque_bancaire"].libelle == "Chèque"
            assert modes["cheque_bancaire"].actif is False
            assert modes["non_renseigne"].actif is False

            # Réservations : 1 préexistante intacte + 3 importées en statut parti sans client ni facture
            reservations = session.exec(select(Reservation).order_by(Reservation.id)).all()
            assert len(reservations) == 4
            assert reservations[0].statut == StatutReservation.en_cours
            assert reservations[0].client_id is not None
            assert reservations[0].numero_facture == 73
            importees = reservations[1:]
            assert all(r.statut == StatutReservation.parti for r in importees)
            assert all(r.client_id is None for r in importees)
            assert all(r.numero_facture is None and r.date_facture is None for r in importees)

            # Séjours : Aucune -> 101, 103/4 -> 103, Annulation -> Annulation, arrive=True
            sejours_imp = session.exec(
                select(Sejour).where(Sejour.reservation_id.in_([r.id for r in importees])).order_by(Sejour.id)
            ).all()
            assert [s.chambre_id for s in sejours_imp] == [
                chambres["101"].id,
                chambres["103"].id,
                chambres["Annulation"].id,
            ]
            assert all(s.arrive is True for s in sejours_imp)
            assert sejours_imp[0].type_chambre_id == chambres["101"].type_chambre_id
            assert sejours_imp[2].type_chambre_id is None

            # Consommations : libellés canoniques prioritaires + hors catalogue conservées
            consos = session.exec(select(Consommation).order_by(Consommation.id)).all()
            assert [c.libelle for c in consos] == [
                "Petit-Déjeuner",
                "Discount",
                "Linge",
                "Embout de chargeur",
                "Frais d’annulation",
                "Taxi",
                "Taxi (TVA 20 %)",
                "Espèce",
                "Carte Bleue",
                "Echange Argent",
            ]
            assert sum(c.quantite * c.prix_unitaire_centimes for c in consos) == 6400

            # Règlements : codes existants + nouveaux codes
            regls = session.exec(select(Reglement).order_by(Reglement.id)).all()
            assert [r.mode for r in regls] == [
                "ota",
                "cheque",
                "carte",
                "cheque_bancaire",
                "780714c8290340db8de85b63401c5673",
                "df220bdefeea494a892bc7d728383ced",
                "virement",
                "especes",
                "non_renseigne",
            ]
            assert sum(r.montant_centimes for r in regls) == 43400

            # Tables strictement intactes
            assert session.exec(select(sa.func.count()).select_from(Client)).one() == 1
            assert session.exec(select(sa.func.count()).select_from(Facture)).one() == 1
            assert session.exec(select(CompteurFacture)).one().dernier_numero == 73
            assert session.exec(select(sa.func.count()).select_from(TaxeSejour)).one() == 1
            assert session.exec(select(sa.func.count()).select_from(SejourTaxeSejour)).one() == 1
            assert session.exec(select(sa.func.count()).select_from(Etiquette)).one() == 1
            assert session.exec(select(sa.func.count()).select_from(SejourEtiquette)).one() == 1
            assert session.exec(select(sa.func.count()).select_from(Evenement)).one() == 1
            assert session.exec(select(sa.func.count()).select_from(Historique)).one() == 1

    # 4. Garde-fou anti-double import
    with pytest.raises(ErreurImport, match="existe déjà"):
        fusionner_panorama_hotel(gz_path, slug="panorama-reprise", appliquer=True)
