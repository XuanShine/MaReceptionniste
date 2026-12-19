"""Fusion ponctuelle d'une extraction SQLite Panorama (DbPanorama.mdb) dans un hôtel PostgreSQL existant."""

from __future__ import annotations

import argparse
import sqlite3
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid5

import sqlalchemy as sa
from sqlalchemy.exc import SQLAlchemyError

from ma_receptionniste.administration import _valider_slug
from ma_receptionniste.cache_redis import incrementer_version_planning
from ma_receptionniste.db import engine
from ma_receptionniste.models import (
    Chambre,
    Consommation,
    Hotel,
    ModePaiement,
    Produit,
    Reglement,
    Reservation,
    Sejour,
    StatutReservation,
)
from scripts.importer_panorama import (
    PRODUIT_TAXI_TVA20_ID,
    ErreurImport,
    _construire_facturation_reservation,
    _inserer_par_lots,
    _inserer_par_lots_avec_ids,
    _normaliser_partenaire,
    _ouvrir_sqlite_source,
    calculer_hebergement,
    extraire_heure_hhmm,
    nettoyer_bloc_texte,
    nettoyer_texte,
    parse_date_panorama,
    parse_datetime_paris_utc,
    transformer_consommation,
)

VERSIONS_SCHEMA_COMPATIBLES: frozenset[str] = frozenset({"0007", "0008"})

TABLES_REQUISES_FUSION = (
    "t_Chambre",
    "t_Partenaire",
    "t_Produit",
    "t_Sejour",
    "t_Resa",
    "t_Occupant",
    "t_Conso",
    "t_Reglement",
)

SEJOURS_PANORAMA_EXCLUS_PAR_DEFAUT: frozenset[int] = frozenset({468233, 473580, 476587, 476025, 463828})
CHAMBRES_REMAP: dict[str, str] = {"103/4": "103", "Aucune": "101"}

MAPPING_PRODUITS_EXISTANTS: dict[int, str] = {
    22: "Petit-Déjeuner",
    23: "Petit-déjeuner Enfant",
    8575: "Parking",
    1176: "Ticket de sortie (indigo)",
    149545: "Animal",
    4336: "cafe chocolat thé",
    7978: "Personne suplémentaire",
    7326: "Caution",
    16397: "Discount",
    348144: "Plateau D'accueil",
    230729: "Mini-Frigo",
    41587: "Check-out late (1H)",
    124960: "Linge",
    154810: "Frais d’annulation",
    268236: "Recharge électrique",
    286041: "Lit bébé",
    4335: "Embout de chargeur",
}

PRODUITS_HORS_CATALOGUE_IDS: frozenset[int] = frozenset({84135, 84136, 124723})

CLES_INCHANGEES: tuple[str, ...] = (
    "chambres",
    "clients",
    "factures",
    "devis",
    "compteur_facture",
    "taxes_sejour",
    "sejour_taxes_sejour",
    "etiquettes",
    "sejour_etiquettes",
    "evenements",
    "historiques",
)

_CODES_MODES_SYSTEME = ("carte", "especes", "ota", "virement")
_LIBELLES_CHEQUES_VACANCES = ("chèques vacances", "chèques vacances (on ne rembourse pas la monnaie)")
_LIBELLES_CHEQUES_BANCAIRES = ("chèque", "cheque", "chèque (les chèques ne sont pas acceptés)")


def cle_normalisee(texte: str) -> str:
    """Normalise apostrophes typographiques, espaces et casse pour les rapprochements."""
    unifie = texte.replace("’", "'").replace("‘", "'")
    return " ".join(unifie.split()).casefold()


def _verifier_tables_source_fusion(source: sqlite3.Connection) -> None:
    tables = {row[0] for row in source.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    manquantes = [nom for nom in TABLES_REQUISES_FUSION if nom not in tables]
    if manquantes:
        raise ErreurImport(f"Tables Panorama manquantes dans le SQLite source : {', '.join(manquantes)}")


def _charger_donnees_fusion(
    source: sqlite3.Connection,
    sejours_exclus: frozenset[int],
) -> tuple[
    list[sqlite3.Row],
    dict[int, list[sqlite3.Row]],
    dict[int, str],
    dict[int, str],
    list[sqlite3.Row],
    list[sqlite3.Row],
]:
    filtre_s = "s.txtStatutSejour IN ('R', 'F', 'E')"
    sejours_pan = [
        row
        for row in source.execute(f"SELECT * FROM t_Sejour s WHERE {filtre_s} ORDER BY s.IdSejour")
        if int(row["IdSejour"]) not in sejours_exclus
    ]
    ids_retenus = {int(row["IdSejour"]) for row in sejours_pan}

    partenaires = {
        int(row["IdPartenaire"]): _normaliser_partenaire(row["txtNomPartenaire"])
        for row in source.execute(
            "SELECT IdPartenaire, txtNomPartenaire FROM t_Partenaire WHERE IdPartenaire IS NOT NULL"
        )
    }

    resas_par_sejour: dict[int, list[sqlite3.Row]] = defaultdict(list)
    for row in source.execute(
        f"SELECT r.* FROM t_Resa r JOIN t_Sejour s ON s.IdSejour = r.IdSejour WHERE {filtre_s} ORDER BY r.IdResa"
    ):
        id_sej = int(row["IdSejour"])
        if id_sej in ids_retenus:
            resas_par_sejour[id_sej].append(row)

    occupants_par_resa: dict[int, list[str]] = defaultdict(list)
    for row in source.execute(
        "SELECT o.IdResa, r.IdSejour, o.txtNomOccupant FROM t_Occupant o "
        "JOIN t_Resa r ON r.IdResa = o.IdResa "
        "JOIN t_Sejour s ON s.IdSejour = r.IdSejour "
        f"WHERE {filtre_s} ORDER BY o.IdOccupant"
    ):
        if int(row["IdSejour"]) not in ids_retenus:
            continue
        nom = nettoyer_texte(row["txtNomOccupant"])
        if nom:
            occupants_par_resa[int(row["IdResa"])].append(nom)
    occupants_joint = {rid: ", ".join(noms) for rid, noms in occupants_par_resa.items()}

    consos = [
        row
        for row in source.execute(
            "SELECT c.* FROM t_Conso c JOIN t_Sejour s ON s.IdSejour = c.IdSejour "
            f"WHERE {filtre_s} AND COALESCE(c.bolAnnuleConso, 0) = 0 ORDER BY c.IdConso"
        )
        if int(row["IdSejour"]) in ids_retenus
    ]

    reglements = [
        row
        for row in source.execute(
            "SELECT g.* FROM t_Reglement g JOIN t_Sejour s ON s.IdSejour = g.IdSejour "
            f"WHERE {filtre_s} AND COALESCE(g.bolAnnuleReglement, 0) = 0 ORDER BY g.IdReglement"
        )
        if int(row["IdSejour"]) in ids_retenus
    ]

    partenaires_clean = {pid: nom for pid, nom in partenaires.items() if nom is not None}
    return sejours_pan, resas_par_sejour, partenaires_clean, occupants_joint, consos, reglements


def _mesurer_etat_hotel(conn: sa.Connection, hotel_id: int) -> dict[str, int]:
    params = {"h": hotel_id}
    requetes = {
        "chambres": "SELECT COUNT(*) FROM chambre WHERE hotel_id = :h",
        "clients": "SELECT COUNT(*) FROM client WHERE hotel_id = :h",
        "factures": "SELECT COUNT(*) FROM facture WHERE hotel_id = :h",
        "devis": "SELECT COUNT(*) FROM devis WHERE hotel_id = :h",
        "compteur_facture": "SELECT COALESCE((SELECT dernier_numero FROM compteur_facture WHERE hotel_id = :h), 0)",
        "taxes_sejour": "SELECT COUNT(*) FROM taxe_sejour WHERE hotel_id = :h",
        "sejour_taxes_sejour": "SELECT COUNT(*) FROM sejour_taxe_sejour WHERE hotel_id = :h",
        "etiquettes": "SELECT COUNT(*) FROM etiquette WHERE hotel_id = :h",
        "sejour_etiquettes": "SELECT COUNT(*) FROM sejour_etiquette WHERE hotel_id = :h",
        "evenements": "SELECT COUNT(*) FROM evenement WHERE hotel_id = :h",
        "historiques": "SELECT COUNT(*) FROM historique WHERE hotel_id = :h",
        "produits": "SELECT COUNT(*) FROM produit WHERE hotel_id = :h",
        "modes_paiement": "SELECT COUNT(*) FROM mode_paiement WHERE hotel_id = :h",
        "reservations": "SELECT COUNT(*) FROM reservation WHERE hotel_id = :h",
        "sejours": "SELECT COUNT(*) FROM sejour WHERE hotel_id = :h",
        "hebergement_centimes": (
            "SELECT COALESCE(SUM(COALESCE(montant_total_centimes, "
            "prix_nuit_centimes::bigint * (date_fin - date_debut))), 0) "
            "FROM sejour WHERE hotel_id = :h"
        ),
        "consommations": "SELECT COUNT(*) FROM consommation WHERE hotel_id = :h",
        "consommations_centimes": (
            "SELECT COALESCE(SUM(quantite::bigint * prix_unitaire_centimes), 0) FROM consommation WHERE hotel_id = :h"
        ),
        "reglements": "SELECT COUNT(*) FROM reglement WHERE hotel_id = :h",
        "reglements_centimes": (
            "SELECT COALESCE(SUM(montant_centimes::bigint), 0) FROM reglement WHERE hotel_id = :h"
        ),
    }
    return {cle: int(conn.scalar(sa.text(sql), params) or 0) for cle, sql in requetes.items()}


def _resoudre_chambres_existantes(
    conn: sa.Connection,
    source: sqlite3.Connection,
    hotel_id: int,
    resas_par_sejour: dict[int, list[sqlite3.Row]],
) -> tuple[dict[int, int], dict[int, int | None]]:
    chambres_db = conn.execute(
        sa.select(Chambre.id, Chambre.nom, Chambre.type_chambre_id).where(Chambre.hotel_id == hotel_id)
    ).mappings()
    existantes_par_cle: dict[str, tuple[int, int | None]] = {}
    for row in chambres_db:
        existantes_par_cle[cle_normalisee(str(row["nom"]))] = (
            int(row["id"]),
            int(row["type_chambre_id"]) if row["type_chambre_id"] is not None else None,
        )

    noms_panorama = {
        int(row["IdChambre"]): nettoyer_texte(row["txtNomChambre"])
        for row in source.execute("SELECT IdChambre, txtNomChambre FROM t_Chambre")
    }
    ids_utilises = sorted(
        {int(r["IdChambre"] or 0) for resas in resas_par_sejour.values() for r in resas}
    )

    chambre_map: dict[int, int] = {}
    chambre_type_map: dict[int, int | None] = {}
    for id_ch_pan in ids_utilises:
        nom_pan = noms_panorama.get(id_ch_pan)
        if not nom_pan:
            raise ErreurImport(f"Chambre Panorama introuvable : IdChambre={id_ch_pan}")
        nom_cible = CHAMBRES_REMAP.get(nom_pan, nom_pan)
        trouve = existantes_par_cle.get(cle_normalisee(nom_cible))
        if trouve is None:
            raise ErreurImport(
                f"Chambre cible absente dans l'hôtel {hotel_id} pour Panorama {nom_pan!r} -> {nom_cible!r}"
            )
        ch_id, type_ch_id = trouve
        chambre_map[id_ch_pan] = ch_id
        chambre_type_map[ch_id] = type_ch_id

    return chambre_map, chambre_type_map


def _synchroniser_produits(
    conn: sa.Connection,
    source: sqlite3.Connection,
    hotel_id: int,
    consos_pan: list[sqlite3.Row],
) -> tuple[dict[int, str], int, int]:
    produits_db = conn.execute(
        sa.select(Produit.id, Produit.nom).where(Produit.hotel_id == hotel_id)
    ).mappings()
    existants_par_cle: dict[str, str] = {
        cle_normalisee(str(row["nom"])): str(row["nom"]) for row in produits_db
    }
    catalogue_panorama = {
        int(row["IdProduit"]): row
        for row in source.execute(
            "SELECT IdProduit, txtNomProduit, dblPrixVenteTTCProduit, dblTauxTVAVenteProduit "
            "FROM t_Produit WHERE IdProduit != -1"
        )
    }

    ids_utilises = sorted({int(c["IdProduit"]) for c in consos_pan if c["IdProduit"] is not None})
    noms_produits: dict[int, str] = {}
    lignes_a_inserer: list[dict[str, Any]] = []
    nb_matches = 0

    for pid in ids_utilises:
        if pid in MAPPING_PRODUITS_EXISTANTS:
            cible = MAPPING_PRODUITS_EXISTANTS[pid]
            nom_db = existants_par_cle.get(cle_normalisee(cible))
            if nom_db is None:
                raise ErreurImport(
                    f"Produit existant attendu introuvable dans l'hôtel {hotel_id} "
                    f"pour IdProduit={pid} : {cible!r}"
                )
            noms_produits[pid] = nom_db
            nb_matches += 1
            continue

        prod_row = catalogue_panorama.get(pid)
        if pid in PRODUITS_HORS_CATALOGUE_IDS:
            nom_hc = nettoyer_texte(prod_row["txtNomProduit"]) if prod_row is not None else None
            if not nom_hc:
                raise ErreurImport(f"Libellé introuvable pour le produit hors catalogue IdProduit={pid}")
            noms_produits[pid] = nom_hc
            continue

        if prod_row is None:
            raise ErreurImport(f"Produit Panorama introuvable dans t_Produit : IdProduit={pid}")
        nom = nettoyer_texte(prod_row["txtNomProduit"]) or f"Produit {pid}"
        if pid == PRODUIT_TAXI_TVA20_ID and nom == "Taxi":
            nom = "Taxi (TVA 20 %)"

        cle = cle_normalisee(nom)
        if cle in existants_par_cle:
            noms_produits[pid] = existants_par_cle[cle]
            nb_matches += 1
            continue

        prix_c = max(0, round(float(prod_row["dblPrixVenteTTCProduit"] or 0.0) * 100))
        taux_mille = round(float(prod_row["dblTauxTVAVenteProduit"] or 0.0) * 10)
        existants_par_cle[cle] = nom
        noms_produits[pid] = nom
        lignes_a_inserer.append(
            {
                "hotel_id": hotel_id,
                "nom": nom,
                "prix_unitaire_centimes": prix_c,
                "taux_tva_pour_mille": taux_mille,
                "actif": False,
                "recurrent": False,
                "wubook_addon_id": None,
                "wubook_quantite_par_jour": False,
                "categorie": None,
            }
        )

    _inserer_par_lots(conn, Produit.__table__, lignes_a_inserer)
    return noms_produits, nb_matches, len(lignes_a_inserer)


def _synchroniser_modes_paiement(
    conn: sa.Connection,
    hotel_id: int,
    reglements_pan: list[sqlite3.Row],
) -> tuple[dict[str | None, str], int, int]:
    modes_db = conn.execute(
        sa.select(ModePaiement.code, ModePaiement.libelle, ModePaiement.cle_libelle).where(
            ModePaiement.hotel_id == hotel_id
        )
    ).mappings()
    par_code: dict[str, str] = {}
    par_cle: dict[str, str] = {}
    for row in modes_db:
        code = str(row["code"])
        par_code[code] = code
        par_cle[cle_normalisee(str(row["libelle"]))] = code
        par_cle[cle_normalisee(str(row["cle_libelle"]))] = code

    codes_resolus: dict[str, str] = {}
    for code_sys in _CODES_MODES_SYSTEME:
        if code_sys not in par_code:
            raise ErreurImport(f"Mode de paiement système {code_sys!r} absent dans l'hôtel {hotel_id}.")
        codes_resolus[code_sys] = code_sys

    code_cv = par_cle.get(cle_normalisee("chèque vacances")) or par_cle.get(cle_normalisee("chèques vacances"))
    if code_cv is None:
        raise ErreurImport(f"Mode de paiement 'Chèque vacances' absent dans l'hôtel {hotel_id}.")
    codes_resolus["cheques_vacances"] = code_cv

    code_lien = par_cle.get(cle_normalisee("lien de paiement"))
    if code_lien is None:
        raise ErreurImport(f"Mode de paiement 'Lien de paiement' absent dans l'hôtel {hotel_id}.")
    codes_resolus["lien_paiement"] = code_lien

    code_internet = par_cle.get(cle_normalisee("internet"))
    if code_internet is None:
        raise ErreurImport(f"Mode de paiement 'Internet' absent dans l'hôtel {hotel_id}.")
    codes_resolus["internet"] = code_internet

    libelles_fixes: dict[str, str] = {
        cle_normalisee("carte bancaire"): codes_resolus["carte"],
        cle_normalisee("espèces"): codes_resolus["especes"],
        cle_normalisee("especes"): codes_resolus["especes"],
        cle_normalisee("transfert d'argent"): codes_resolus["ota"],
        cle_normalisee("transfert d'argent (seulement cartes virtuelles)"): codes_resolus["ota"],
        cle_normalisee("carte virtuelle"): codes_resolus["ota"],
        cle_normalisee("virement bancaire"): codes_resolus["virement"],
        cle_normalisee("virement bancaire (sur confirmation)"): codes_resolus["virement"],
        cle_normalisee("lien de paiement"): codes_resolus["lien_paiement"],
        cle_normalisee("internet"): codes_resolus["internet"],
    }
    for lib_cv in _LIBELLES_CHEQUES_VACANCES:
        libelles_fixes[cle_normalisee(lib_cv)] = codes_resolus["cheques_vacances"]

    modes_a_inserer: list[dict[str, Any]] = []
    mode_map: dict[str | None, str] = {}
    besoin_cheque = False
    besoin_non_renseigne = False

    for regl in reglements_pan:
        montant_c = round(float(regl["dblReglement"] or 0.0) * 100)
        if montant_c == 0:
            continue
        propre = nettoyer_texte(regl["txtTypeReglement"])
        if not propre:
            besoin_non_renseigne = True
            continue
        cle = cle_normalisee(propre)
        if cle in {cle_normalisee(lib) for lib in _LIBELLES_CHEQUES_BANCAIRES}:
            besoin_cheque = True
            continue
        code_trouve = libelles_fixes.get(cle)
        if code_trouve is None:
            raise ErreurImport(f"Mode de règlement Panorama inconnu : {propre!r}")
        mode_map[cle] = code_trouve

    if besoin_cheque:
        # Ne jamais réutiliser par_code["cheque"] car en prod il porte le libellé "Chèque vacances".
        code_cheque = par_cle.get(cle_normalisee("chèque")) or par_code.get("cheque_bancaire")
        if code_cheque is None:
            code_cheque = "cheque_bancaire"
            modes_a_inserer.append(
                {
                    "hotel_id": hotel_id,
                    "code": code_cheque,
                    "libelle": "Chèque",
                    "cle_libelle": "chèque",
                    "actif": False,
                    "ota": False,
                }
            )
        for lib_cb in _LIBELLES_CHEQUES_BANCAIRES:
            mode_map[cle_normalisee(lib_cb)] = code_cheque

    if besoin_non_renseigne:
        code_nr = par_code.get("non_renseigne") or par_cle.get(cle_normalisee("non renseigné (import)"))
        if code_nr is None:
            code_nr = "non_renseigne"
            modes_a_inserer.append(
                {
                    "hotel_id": hotel_id,
                    "code": code_nr,
                    "libelle": "Non renseigné (import)",
                    "cle_libelle": "non renseigné (import)",
                    "actif": False,
                    "ota": False,
                }
            )
        mode_map[None] = code_nr

    _inserer_par_lots(conn, ModePaiement.__table__, modes_a_inserer)
    return mode_map, len(codes_resolus), len(modes_a_inserer)


def _verifier_reconciliation_fusion(
    conn: sa.Connection,
    hotel_id: int,
    avant: dict[str, int],
    attendus_deltas: dict[str, int],
) -> dict[str, int]:
    apres = _mesurer_etat_hotel(conn, hotel_id)
    for cle in CLES_INCHANGEES:
        if apres[cle] != avant[cle]:
            raise ErreurImport(
                f"Table censée être intacte modifiée ({cle}) : avant={avant[cle]}, apres={apres[cle]}."
            )
    for cle, delta_attendu in attendus_deltas.items():
        delta_obtenu = apres[cle] - avant[cle]
        if delta_obtenu != delta_attendu:
            raise ErreurImport(
                f"Écart de réconciliation sur {cle} : delta attendu={delta_attendu}, obtenu={delta_obtenu}."
            )
    modes_orphelins = int(
        conn.scalar(
            sa.text(
                "SELECT COUNT(*) FROM reglement r "
                "WHERE r.hotel_id = :h "
                "AND NOT EXISTS ("
                "SELECT 1 FROM mode_paiement m WHERE m.hotel_id = r.hotel_id AND m.code = r.mode"
                ")"
            ),
            {"h": hotel_id},
        )
        or 0
    )
    if modes_orphelins != 0:
        raise ErreurImport(f"Règlements sans mode_paiement correspondant détectés : {modes_orphelins}.")
    return apres


def fusionner_panorama_hotel(
    chemin_source: Path,
    *,
    slug: str,
    sejours_exclus: frozenset[int] = SEJOURS_PANORAMA_EXCLUS_PAR_DEFAUT,
    appliquer: bool = False,
) -> dict[str, int]:
    """Fusionne l'historique Panorama (statuts R/F/E) dans un hôtel PostgreSQL existant."""
    engine.echo = False  # Les paramètres SQL contiennent des données personnelles.
    slug = _valider_slug(slug)

    with _ouvrir_sqlite_source(chemin_source) as source:
        _verifier_tables_source_fusion(source)
        (
            sejours_pan,
            resas_par_sejour,
            partenaires_map,
            occupants_joint,
            consos_pan,
            reglements_pan,
        ) = _charger_donnees_fusion(source, sejours_exclus)

        with engine.begin() as conn:
            version_db = conn.scalar(sa.text("SELECT version_num FROM alembic_version"))
            if version_db not in VERSIONS_SCHEMA_COMPATIBLES:
                attendues = ", ".join(sorted(VERSIONS_SCHEMA_COMPATIBLES))
                raise ErreurImport(
                    f"La fusion requiert le schéma PostgreSQL ({attendues}) (actuel : {version_db})."
                )

            hotel_row = conn.execute(
                sa.select(Hotel.id, Hotel.uuid, Hotel.nom, Hotel.actif).where(Hotel.slug == slug)
            ).mappings().first()
            if hotel_row is None:
                raise ErreurImport(f"Hôtel cible introuvable : {slug!r}")
            if not hotel_row["actif"]:
                raise ErreurImport(f"Hôtel cible inactif : {slug!r}")

            hotel_id = int(hotel_row["id"])
            hotel_uuid = UUID(str(hotel_row["uuid"]))
            nom_hotel = str(hotel_row["nom"])

            conn.execute(sa.text("SELECT set_config('app.current_hotel_id', :hid, true)"), {"hid": str(hotel_id)})

            deja_importes = int(
                conn.scalar(
                    sa.text(
                        "SELECT COUNT(*) FROM reservation "
                        "WHERE hotel_id = :h AND notes_informatiques LIKE 'Import Panorama · %'"
                    ),
                    {"h": hotel_id},
                )
                or 0
            )
            if deja_importes > 0:
                raise ErreurImport(
                    f"Un import Panorama existe déjà dans {slug!r} ({deja_importes} réservations)."
                )

            avant = _mesurer_etat_hotel(conn, hotel_id)
            chambre_map, chambre_type_map = _resoudre_chambres_existantes(conn, source, hotel_id, resas_par_sejour)
            noms_produits, nb_produits_matches, nb_produits_ajoutes = _synchroniser_produits(
                conn, source, hotel_id, consos_pan
            )
            mode_map, nb_modes_matches, nb_modes_ajoutes = _synchroniser_modes_paiement(
                conn, hotel_id, reglements_pan
            )

            rcodes_existants = {
                int(val)
                for val in conn.scalars(
                    sa.select(Reservation.rcode).where(
                        Reservation.hotel_id == hotel_id,
                        Reservation.rcode.is_not(None),
                    )
                )
            }
            rcodes_vus: set[int] = set()

            lignes_reservations: list[dict[str, Any]] = []
            sejour_pan_ids: list[int] = []

            for sej in sejours_pan:
                id_sej = int(sej["IdSejour"])
                resas_sej = resas_par_sejour.get(id_sej)
                if not resas_sej:
                    raise ErreurImport(f"Le séjour Panorama IdSejour={id_sej} n'a aucune ligne t_Resa.")
                sejour_pan_ids.append(id_sej)

                creations = [parse_datetime_paris_utc(r["dtResa"]) for r in resas_sej]
                creations_valides = [dt for dt in creations if dt is not None]
                date_creation = min(creations_valides) if creations_valides else datetime.now(UTC)

                rcode_val: int | None = None
                note_doublon_rcode: str | None = None
                ref_dist = nettoyer_texte(sej["txtReferenceDistributeurSejour"])
                if ref_dist and ref_dist.isdigit():
                    candidat = int(ref_dist)
                    if candidat in rcodes_existants:
                        raise ErreurImport(
                            f"Collision rcode avec l'hôtel {slug!r} pour IdSejour={id_sej} (rcode={candidat})."
                        )
                    if candidat not in rcodes_vus:
                        rcodes_vus.add(candidat)
                        rcode_val = candidat
                    else:
                        note_doublon_rcode = f"WuBook rcode doublon={candidat}"

                nom_occupant = nettoyer_texte(sej["txtNomSejour"]) or nettoyer_texte(sej["txtNomFactClientSejour"])
                tel = " / ".join(
                    dict.fromkeys(
                        t
                        for t in (nettoyer_texte(sej["txtTelMobileSejour"]), nettoyer_texte(sej["txtTelFixeSejour"]))
                        if t
                    )
                ) or None

                notes_pub = "\n".join(
                    p
                    for p in (
                        nettoyer_bloc_texte(sej["memNoteSejour"]),
                        nettoyer_texte(sej["txtDivers1Sejour"]),
                        nettoyer_texte(sej["txtDivers2Sejour"]),
                    )
                    if p
                ) or None

                morceaux_internes = [
                    nettoyer_bloc_texte(sej["memNoteInterneSejour"]),
                    nettoyer_bloc_texte(sej["memNoteTempoSejour"]),
                ]
                for r in resas_sej:
                    morceaux_internes.append(nettoyer_bloc_texte(r["memNoteResa"]))
                    morceaux_internes.append(nettoyer_bloc_texte(r["memNoteInterneResa"]))
                notes_internes = "\n".join(m for m in morceaux_internes if m) or None

                info_parts = [f"Import Panorama · IdSejour={id_sej}"]
                nationalite = nettoyer_texte(sej["txtNationaliteSejour"])
                if nationalite:
                    info_parts.append(f"Nationalité={nationalite}")
                if note_doublon_rcode:
                    info_parts.append(note_doublon_rcode)

                id_partenaire = sej["IdPartenaire"]
                partenaire = partenaires_map.get(int(id_partenaire)) if id_partenaire is not None else None

                lignes_reservations.append(
                    {
                        "hotel_id": hotel_id,
                        "uuid": str(uuid5(hotel_uuid, f"panorama/sejour/{id_sej}")),
                        "client_id": None,
                        "rcode": rcode_val,
                        "statut": StatutReservation.parti.value,
                        "date_creation": date_creation,
                        "partenaire": partenaire,
                        "numero_reservation_partenaire": nettoyer_texte(sej["txtReferencePartenaireSejour"]),
                        "nom_occupant": nom_occupant,
                        "telephone_occupant": tel,
                        "email_occupant": nettoyer_texte(sej["txtMailSejour"]),
                        "heure_check_in": extraire_heure_hhmm(sej["dtHeureArriveeSejour"]),
                        "heure_check_out": None,
                        "date_facture": None,
                        "numero_facture": None,
                        "notes": notes_pub,
                        "notes_internes": notes_internes,
                        "notes_informatiques": " · ".join(info_parts),
                        "notes_facturation": None,
                        "facturation": _construire_facturation_reservation(sej),
                        "annulee_le": None,
                        "motif_annulation": None,
                    }
                )

            res_ids = _inserer_par_lots_avec_ids(conn, Reservation.__table__, lignes_reservations)
            sejour_pan_to_res_id = dict(zip(sejour_pan_ids, res_ids, strict=True))

            lignes_sejours: list[dict[str, Any]] = []
            resa_ids_pan: list[int] = []
            total_hebergement_c = 0

            for id_sej in sejour_pan_ids:
                res_id = sejour_pan_to_res_id[id_sej]
                for r in resas_par_sejour[id_sej]:
                    id_resa = int(r["IdResa"])
                    id_ch_pan = int(r["IdChambre"] or 0)
                    chambre_id = chambre_map[id_ch_pan]
                    debut = parse_date_panorama(r["dtDebutResa"])
                    fin = parse_date_panorama(r["dtFinResa"])
                    if debut is None or fin is None or fin <= debut:
                        raise ErreurImport(f"Dates invalides sur IdResa={id_resa} : {debut} -> {fin}")
                    nb_nuits = (fin - debut).days
                    adultes = max(0, int(r["intNbAdulteResa"] or 0))
                    enfants = max(0, int(r["intNbEnfantResa"] or 0) + int(r["intNbBebeResa"] or 0))
                    prix_nuit_c, montant_total_c = calculer_hebergement(r["dblPrixTTCResa"], nb_nuits)
                    total_hebergement_c += montant_total_c if montant_total_c is not None else prix_nuit_c * nb_nuits

                    lignes_sejours.append(
                        {
                            "hotel_id": hotel_id,
                            "reservation_id": res_id,
                            "chambre_id": chambre_id,
                            "type_chambre_id": chambre_type_map[chambre_id],
                            "date_debut": debut,
                            "date_fin": fin,
                            "nom_client": occupants_joint.get(id_resa),
                            "adultes": adultes,
                            "enfants": enfants,
                            "prix_nuit_centimes": prix_nuit_c,
                            "montant_total_centimes": montant_total_c,
                            "arrive": True,
                            "facture_id": None,
                        }
                    )
                    resa_ids_pan.append(id_resa)

            _inserer_par_lots(conn, Sejour.__table__, lignes_sejours)
            resa_to_chambre_id = {
                id_resa: sej_row["chambre_id"]
                for id_resa, sej_row in zip(resa_ids_pan, lignes_sejours, strict=True)
            }

            lignes_consos: list[dict[str, Any]] = []
            total_consos_c = 0
            for conso in consos_pan:
                id_sej = int(conso["IdSejour"])
                res_id = sejour_pan_to_res_id.get(id_sej)
                if res_id is None:
                    continue
                id_prod = int(conso["IdProduit"]) if conso["IdProduit"] is not None else None
                transfo = transformer_consommation(
                    libelle_produit=noms_produits.get(id_prod) if id_prod is not None else None,
                    libelle_catalogue=conso["txtNomProduitConso"],
                    quantite_raw=conso["intQteConso"],
                    prix_ttc_raw=conso["dblPrixTTCConso"],
                    taux_tva_raw=conso["dblTauxTVAConso"],
                )
                if transfo is None:
                    continue
                libelle, qte_out, pu_c, taux_mille = transfo
                total_consos_c += qte_out * pu_c
                id_resa_c = int(conso["IdResa"]) if conso["IdResa"] is not None else None
                chambre_c = resa_to_chambre_id.get(id_resa_c) if id_resa_c is not None else None
                date_conso = parse_datetime_paris_utc(conso["dtConso"]) or datetime.now(UTC)
                lignes_consos.append(
                    {
                        "hotel_id": hotel_id,
                        "reservation_id": res_id,
                        "chambre_id": chambre_c,
                        "importee_wubook": None,
                        "libelle": libelle,
                        "quantite": qte_out,
                        "quantite_par_jour": None,
                        "prix_unitaire_centimes": pu_c,
                        "taux_tva_pour_mille": taux_mille,
                        "date": date_conso,
                        "facture_id": None,
                    }
                )
            _inserer_par_lots(conn, Consommation.__table__, lignes_consos)

            lignes_reglements: list[dict[str, Any]] = []
            total_reglements_c = 0
            for regl in reglements_pan:
                id_sej = int(regl["IdSejour"])
                res_id = sejour_pan_to_res_id.get(id_sej)
                if res_id is None:
                    continue
                montant_c = round(float(regl["dblReglement"] or 0.0) * 100)
                if montant_c == 0:
                    continue
                propre = nettoyer_texte(regl["txtTypeReglement"])
                cle_mode = cle_normalisee(propre) if propre else None
                mode_code = mode_map[cle_mode]
                date_regl = parse_datetime_paris_utc(regl["dtReglement"]) or datetime.now(UTC)
                total_reglements_c += montant_c
                lignes_reglements.append(
                    {
                        "hotel_id": hotel_id,
                        "reservation_id": res_id,
                        "mode": mode_code,
                        "montant_centimes": montant_c,
                        "date": date_regl,
                        "facture_id": None,
                    }
                )
            _inserer_par_lots(conn, Reglement.__table__, lignes_reglements)

            attendus_deltas = {
                "produits": nb_produits_ajoutes,
                "modes_paiement": nb_modes_ajoutes,
                "reservations": len(lignes_reservations),
                "sejours": len(lignes_sejours),
                "hebergement_centimes": total_hebergement_c,
                "consommations": len(lignes_consos),
                "consommations_centimes": total_consos_c,
                "reglements": len(lignes_reglements),
                "reglements_centimes": total_reglements_c,
            }
            apres = _verifier_reconciliation_fusion(conn, hotel_id, avant, attendus_deltas)

            if not appliquer:
                conn.rollback()

    if appliquer:
        try:
            incrementer_version_planning(hotel_id)
        except Exception:
            pass

    resume = {
        "hotel_id": hotel_id,
        "produits_matches": nb_produits_matches,
        "produits_ajoutes": nb_produits_ajoutes,
        "produits_total": apres["produits"],
        "modes_matches": nb_modes_matches,
        "modes_ajoutes": nb_modes_ajoutes,
        "modes_total": apres["modes_paiement"],
        "reservations": len(lignes_reservations),
        "sejours": len(lignes_sejours),
        "consommations": len(lignes_consos),
        "reglements": len(lignes_reglements),
        "hebergement_centimes": total_hebergement_c,
        "consommations_centimes": total_consos_c,
        "reglements_centimes": total_reglements_c,
        "chambres_total": apres["chambres"],
        "clients_total": apres["clients"],
        "factures_total": apres["factures"],
        "compteur_facture": apres["compteur_facture"],
    }
    print(f"{'Fusion validée' if appliquer else 'Simulation réussie'} • {nom_hotel} ({slug}, id={hotel_id})")
    print(
        f"  produits : +{nb_produits_ajoutes} ({nb_produits_matches} matchés, "
        f"{avant['produits']} -> {apres['produits']})"
    )
    print(
        f"  modes_paiement : +{nb_modes_ajoutes} ({nb_modes_matches} matchés, "
        f"{avant['modes_paiement']} -> {apres['modes_paiement']})"
    )
    print(f"  reservations ajoutées : {len(lignes_reservations)} ({avant['reservations']} -> {apres['reservations']})")
    print(f"  sejours ajoutés : {len(lignes_sejours)} ({avant['sejours']} -> {apres['sejours']})")
    print(f"  consommations ajoutées : {len(lignes_consos)} ({avant['consommations']} -> {apres['consommations']})")
    print(f"  reglements ajoutés : {len(lignes_reglements)} ({avant['reglements']} -> {apres['reglements']})")
    print(
        f"  totaux ajoutés (EUR) : heberg={total_hebergement_c / 100:.2f}, "
        f"consos={total_consos_c / 100:.2f}, "
        f"reglements={total_reglements_c / 100:.2f}"
    )
    print("  tables intactes (delta=0) : " + ", ".join(CLES_INCHANGEES))
    return resume


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Fichier .sqlite3 ou .sqlite3.gz extrait de DbPanorama.mdb")
    parser.add_argument("--slug", required=True, help="Slug de l'hôtel cible existant")
    parser.add_argument(
        "--exclure-id",
        action="append",
        type=int,
        dest="exclus",
        help="IdSejour Panorama à exclure (répétable ; défaut : les 5 doublons prod)",
    )
    parser.add_argument("--appliquer", action="store_true", help="Valider la transaction PostgreSQL")
    args = parser.parse_args()
    sejours_exclus = (
        frozenset(args.exclus) if args.exclus is not None else SEJOURS_PANORAMA_EXCLUS_PAR_DEFAUT
    )
    try:
        fusionner_panorama_hotel(
            args.source,
            slug=args.slug,
            sejours_exclus=sejours_exclus,
            appliquer=args.appliquer,
        )
    except SQLAlchemyError as erreur:
        code = getattr(getattr(erreur, "orig", None), "sqlstate", None)
        parser.exit(1, f"Impossible de terminer la fusion PostgreSQL (code {code or 'indisponible'}).\n")
    except (ValueError, sqlite3.Error, OSError) as erreur:
        parser.exit(1, f"Fusion interrompue : {erreur}\n")


if __name__ == "__main__":
    main()
