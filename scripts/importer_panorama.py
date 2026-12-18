"""Import ponctuel d'une extraction SQLite Panorama (DbPanorama.mdb) vers un NOUVEL hôtel PostgreSQL."""

from __future__ import annotations

import argparse
import gzip
import os
import re
import shutil
import sqlite3
import tempfile
from collections import defaultdict
from collections.abc import Sequence
from contextlib import closing, contextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, uuid5
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from sqlalchemy.exc import SQLAlchemyError

from ma_receptionniste.administration import _valider_slug
from ma_receptionniste.auth import normalize_email
from ma_receptionniste.cache_redis import incrementer_version_planning
from ma_receptionniste.db import engine
from ma_receptionniste.facturation import prix_nuit_depuis_montant
from ma_receptionniste.models import (
    COULEURS_IMPORTANCE_PAR_DEFAUT,
    LIBELLES_MODES_PAR_DEFAUT,
    Chambre,
    ChambreChambreVirtuelle,
    ChambreVirtuelle,
    Client,
    CompteurFacture,
    Consommation,
    CouleurImportance,
    EtatChambre,
    Etiquette,
    FormeJuridique,
    Hotel,
    IdentiteFacturation,
    ModeCalculTaxeSejour,
    ModePaiement,
    ModeReglement,
    OccupationChambre,
    ParametresPlanning,
    Produit,
    RegimeTVA,
    Reglement,
    Reservation,
    Sejour,
    SejourEtiquette,
    SejourTaxeSejour,
    SejourTaxeSejourDate,
    StatutCollecteTaxe,
    StatutReservation,
    TaxeSejour,
    TypeChambre,
    User,
    UtilisateurHotel,
)

PARIS_TZ = ZoneInfo("Europe/Paris")
DATE_BASCULE_EN_COURS = date(2026, 11, 27)
BATCH_SIZE = 1000
VERSION_SCHEMA_ATTENDUE = "0007"

# Catalogue WuBook connu pour Hôtel Panorama : (libelle, nom_raccourci, prix_defaut, prix_mini)
TYPES_CHAMBRE_WUBOOK: dict[int, tuple[str, str, float, float]] = {
    469744: ("Double Cuisinette", "Cui", 80.0, 55.0),
    329039: ("Double Classique", "2C", 75.0, 55.0),
    469743: ("Familiale Balcon", "4B", 135.0, 55.0),
    329667: ("Double Balcon", "2B", 85.0, 55.0),
    329670: ("Triple Classique", "3C", 90.0, 55.0),
    656739: ("Familiale Classique", "4C", 100.0, 55.0),
    407751: ("Triple Balcon", "3B", 110.0, 55.0),
}

# Chambres virtuelles WuBook : (type_chambre_wubook_id, nom_raccourci, description, prix_defaut, prix_mini)
CHAMBRES_VIRTUELLES_WUBOOK: dict[int, tuple[int, str, str, float, float]] = {
    405127: (329039, "1C", "Single Eco", 65.0, 55.0),
    405126: (329667, "1B", "Single Balcon", 75.0, 55.0),
    656043: (407751, "2TwB", "Jumelle Balcon", 80.0, 55.0),
    656044: (329670, "2TwC", "Jumelle Eco", 80.0, 55.0),
    562928: (329667, "bnb1", "AirBnB 1", 100.0, 55.0),
    563031: (329667, "bnb2", "AirBnB 2", 100.0, 55.0),
}

# Couleurs Access BGR (#rrggbb) -> (nombre_personnes, type_lits)
OCCUPATIONS_PAR_COULEUR: dict[str, tuple[int, str]] = {
    "#ffff00": (2, "Grand lit"),
    "#00ff00": (2, "Lit 140"),
    "#ff00ff": (3, "Grand lit + petit lit"),
    "#800000": (4, "Familiale"),
    "#c0c0c0": (2, "Standard"),
}

MODES_PAIEMENT_COMPLEMENTAIRES: tuple[tuple[str, str, bool, bool], ...] = (
    ("cheques_vacances", "Chèques vacances", True, False),
    ("lien_paiement", "Lien de paiement", True, False),
    ("internet", "Internet", True, False),
    ("non_renseigne", "Non renseigné (import)", False, False),
)

MAPPING_MODES_PAIEMENT: dict[str, str] = {
    "carte bancaire": ModeReglement.carte.value,
    "espèces": ModeReglement.especes.value,
    "especes": ModeReglement.especes.value,
    "virement bancaire": ModeReglement.virement.value,
    "virement bancaire (sur confirmation)": ModeReglement.virement.value,
    "chèque": ModeReglement.cheque.value,
    "cheque": ModeReglement.cheque.value,
    "chèque (les chèques ne sont pas acceptés)": ModeReglement.cheque.value,
    "transfert d'argent": ModeReglement.ota.value,
    "transfert d'argent (seulement cartes virtuelles)": ModeReglement.ota.value,
    "carte virtuelle": ModeReglement.ota.value,
    "chèques vacances": "cheques_vacances",
    "chèques vacances (on ne rembourse pas la monnaie)": "cheques_vacances",
    "lien de paiement": "lien_paiement",
    "internet": "internet",
}

TAXES_SEJOUR_CATALOGUE: tuple[tuple[str, int, date | None, date | None, bool, bool], ...] = (
    ("Taxe de séjour", 200, date(2025, 1, 1), None, True, True),
    ("Taxe de séjour (1,00 €)", 100, date(2022, 1, 1), date(2024, 12, 31), False, False),
    ("Taxe de séjour (0,80 €)", 80, date(2018, 1, 1), date(2022, 12, 31), False, False),
    ("Taxe de séjour (0,50 €)", 50, date(2016, 1, 1), date(2018, 12, 31), False, False),
)

PRODUITS_RECURRENTS_IDS = frozenset({22, 23, 8575, 149545, 230729, 286041})
PRODUIT_TAXI_TVA20_ID = 4332

ETIQUETTES_DEFINITION: tuple[tuple[str, str], ...] = (
    ("Porter attention", "#ef4444"),
    ("Long Séjour", "#8b5cf6"),
    ("Parking", "#0ea5e9"),
    ("BB", "#f59e0b"),
)

TYPE_RESA_ETIQUETTES: dict[int, str] = {
    77781: "Porter attention",
    214325: "Long Séjour",
    343184: "Parking",
    3355: "BB",
    8112: "BB",
    16654: "BB",
    343335: "BB",
    297920: "BB",
}

CHAMBRES_SPECIALES = frozenset({"Annulation", "Aucune"})
TABLES_REQUISES = (
    "t_Etablissement",
    "t_NumFacture",
    "t_Chambre",
    "t_Partenaire",
    "t_Produit",
    "t_Client",
    "t_Sejour",
    "t_Resa",
    "t_Occupant",
    "t_Conso",
    "t_Reglement",
)

_ZERO_WIDTH_RE = re.compile(r"[\x00\u200b\u200c\u200d\ufeff]+")


class ErreurImport(ValueError):
    """Erreur métier ou d'intégrité détectée pendant la reprise Panorama."""


def nettoyer_texte(valeur: Any) -> str | None:
    """Supprime les caractères invisibles et compacte les espaces d'une chaîne."""
    if valeur is None:
        return None
    sans_zw = _ZERO_WIDTH_RE.sub("", str(valeur))
    propre = " ".join(sans_zw.split())
    return propre or None


def nettoyer_bloc_texte(valeur: Any) -> str | None:
    """Nettoie un champ multi-lignes en conservant les sauts de ligne utiles."""
    if valeur is None:
        return None
    lignes = [
        " ".join(_ZERO_WIDTH_RE.sub("", ligne).split())
        for ligne in str(valeur).replace("\r\n", "\n").replace("\r", "\n").split("\n")
    ]
    filtrees = [ligne for ligne in lignes if ligne]
    return "\n".join(filtrees) or None


def couleur_access_en_hex(valeur: Any) -> str | None:
    """Convertit un entier couleur BGR Microsoft Access en `#rrggbb`."""
    if valeur is None:
        return None
    entier = int(round(float(valeur)))
    if entier < 0:
        return None
    rouge = entier & 0xFF
    vert = (entier >> 8) & 0xFF
    bleu = (entier >> 16) & 0xFF
    return f"#{rouge:02x}{vert:02x}{bleu:02x}"


def parse_date_panorama(valeur: Any) -> date | None:
    """Parse une date ou un horodatage ISO issu de Panorama."""
    texte = nettoyer_texte(valeur)
    if not texte:
        return None
    return date.fromisoformat(texte[:10])


def parse_datetime_paris_utc(valeur: Any) -> datetime | None:
    """Parse un horodatage Panorama (heure locale Europe/Paris) vers UTC."""
    texte = nettoyer_texte(valeur)
    if not texte:
        return None
    if len(texte) == 10:
        instant = datetime.combine(date.fromisoformat(texte), datetime.min.time())
    elif texte.endswith((" 24:00:00", "T24:00:00")):
        instant = datetime.combine(date.fromisoformat(texte[:10]) + timedelta(days=1), datetime.min.time())
    else:
        instant = datetime.fromisoformat(texte)
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=PARIS_TZ)
    return instant.astimezone(UTC)


def extraire_heure_hhmm(valeur: Any) -> str | None:
    """Extrait `HH:MM` d'un champ horaire Access (`1899-12-30 HH:MM:SS`)."""
    texte = nettoyer_texte(valeur)
    if not texte:
        return None
    morceau = texte.split(" ")[-1]
    if len(morceau) >= 5 and morceau[2] == ":":
        return morceau[:5]
    return None


def mapper_mode_paiement(valeur: str | None) -> str:
    """Traduit un libellé de règlement Panorama vers un code `ModePaiement`."""
    propre = nettoyer_texte(valeur)
    if not propre:
        return "non_renseigne"
    code = MAPPING_MODES_PAIEMENT.get(propre.casefold())
    if code is None:
        raise ErreurImport(f"Mode de règlement Panorama inconnu : {propre!r}")
    return code


def mapper_statut_reservation(
    statut_panorama: str | None,
    bol_no_show: int | bool | None,
    max_date_fin: date | None,
) -> StatutReservation | None:
    """Retourne le statut cible MaRéceptionniste ou `None` si le dossier est exclu."""
    code = (statut_panorama or "").strip().upper()
    if code in {"C", "O"}:
        return None
    if code == "A":
        return StatutReservation.no_show if int(bol_no_show or 0) == 1 else None
    if code in {"R", "F"}:
        return StatutReservation.parti
    if code == "E":
        if max_date_fin is None or max_date_fin < DATE_BASCULE_EN_COURS:
            return StatutReservation.parti
        return StatutReservation.en_cours
    raise ErreurImport(f"Statut séjour Panorama inconnu : {statut_panorama!r}")


def transformer_consommation(
    *,
    libelle_produit: str | None,
    libelle_catalogue: str | None,
    quantite_raw: Any,
    prix_ttc_raw: Any,
    taux_tva_raw: Any,
) -> tuple[str, int, int, int] | None:
    """Normalise une consommation Panorama en `(libelle, quantite, prix_unitaire_c, taux_tva_pour_mille)`."""
    libelle = nettoyer_texte(libelle_produit) or nettoyer_texte(libelle_catalogue)
    if not libelle:
        raise ErreurImport("Une consommation active ne possède aucun libellé.")
    qte = int(quantite_raw or 0)
    total_c = round(float(prix_ttc_raw or 0.0) * 100)
    if qte == 0 and total_c == 0:
        return None
    if qte == 0:
        qte_out = 1
        pu_c = total_c
    else:
        abs_q = abs(qte)
        if total_c % abs_q == 0:
            qte_out = abs_q
            pu_c = total_c // abs_q
        else:
            qte_out = 1
            pu_c = total_c
            libelle = f"{libelle} (×{qte})"
    taux_float = 10.0 if taux_tva_raw is None else float(taux_tva_raw)
    taux_pour_mille = round(taux_float * 10)
    return libelle, qte_out, pu_c, taux_pour_mille


def calculer_hebergement(total_ttc_raw: Any, nb_nuits: int) -> tuple[int, int | None]:
    """Convertit un total TTC de séjour en `(prix_nuit_centimes, montant_total_centimes)`."""
    if nb_nuits <= 0:
        raise ErreurImport("Un séjour doit durer au moins une nuit.")
    total_c = round(float(total_ttc_raw or 0.0) * 100)
    if total_c < 0:
        raise ErreurImport(f"Montant d'hébergement négatif inattendu : {total_c} centimes.")
    if total_c % nb_nuits == 0:
        return total_c // nb_nuits, None
    return prix_nuit_depuis_montant(total_c, nb_nuits), total_c


def calculer_taxe_sejour(
    taxe_ttc_raw: Any,
    adultes: int,
    nb_nuits: int,
    taxe_ids_par_tarif: dict[int, int],
) -> tuple[ModeCalculTaxeSejour, int | None, int, int, int, bool] | None:
    """Retourne `(mode, taxe_sejour_id, pu_c, qte_nuit, qte_totale, avec_dates)` ou `None`."""
    ts_c = round(float(taxe_ttc_raw or 0.0) * 100)
    if ts_c < 0:
        raise ErreurImport(f"Taxe de séjour négative inattendue : {ts_c} centimes.")
    if ts_c == 0:
        return None
    if adultes > 0 and ts_c % (adultes * nb_nuits) == 0:
        pu_c = ts_c // (adultes * nb_nuits)
        return (
            ModeCalculTaxeSejour.par_adulte_et_nuit,
            taxe_ids_par_tarif.get(pu_c),
            pu_c,
            adultes,
            adultes * nb_nuits,
            True,
        )
    return (
        ModeCalculTaxeSejour.forfait_sejour,
        None,
        ts_c,
        0,
        1,
        False,
    )


def _inserer_par_lots_avec_ids(
    conn: sa.Connection,
    table: sa.Table,
    lignes: Sequence[dict[str, Any]],
) -> list[int]:
    ids: list[int] = []
    if not lignes:
        return ids
    stmt = table.insert().returning(table.c.id)
    for i in range(0, len(lignes), BATCH_SIZE):
        lot = lignes[i : i + BATCH_SIZE]
        ids.extend(int(val) for val in conn.scalars(stmt, lot))
    return ids


def _inserer_par_lots(
    conn: sa.Connection,
    table: sa.Table,
    lignes: Sequence[dict[str, Any]],
) -> None:
    if not lignes:
        return
    stmt = table.insert()
    for i in range(0, len(lignes), BATCH_SIZE):
        conn.execute(stmt, lignes[i : i + BATCH_SIZE])


@contextmanager
def _ouvrir_sqlite_source(chemin: Path):
    """Ouvre un fichier `.sqlite3` ou `.sqlite3.gz` en lecture seule."""
    if not chemin.is_file():
        raise ErreurImport(f"Fichier source introuvable : {chemin}")
    fichier_temp: Path | None = None
    cible = chemin
    if chemin.suffix == ".gz":
        ancien_umask = os.umask(0o077)
        try:
            with tempfile.NamedTemporaryFile(prefix="panorama-src-", suffix=".sqlite3", delete=False) as tmp:
                fichier_temp = Path(tmp.name)
                with gzip.open(chemin, "rb") as gz:
                    shutil.copyfileobj(gz, tmp)
        finally:
            os.umask(ancien_umask)
        cible = fichier_temp
    try:
        uri = cible.resolve().as_uri() + "?mode=ro&immutable=1"
        with closing(sqlite3.connect(uri, uri=True)) as source:
            source.row_factory = sqlite3.Row
            yield source
    finally:
        if fichier_temp is not None:
            fichier_temp.unlink(missing_ok=True)


def _verifier_tables_source(source: sqlite3.Connection) -> None:
    tables = {row[0] for row in source.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    manquantes = [nom for nom in TABLES_REQUISES if nom not in tables]
    if manquantes:
        raise ErreurImport(f"Tables Panorama manquantes dans le SQLite source : {', '.join(manquantes)}")


def _mapper_forme_juridique(valeur: Any) -> FormeJuridique | None:
    propre = nettoyer_texte(valeur)
    if not propre:
        return None
    try:
        return FormeJuridique(propre.casefold())
    except ValueError:
        return FormeJuridique.autre


def _inserer_identite_et_singletons(
    conn: sa.Connection,
    source: sqlite3.Connection,
    hotel_id: int,
    nom_hotel: str,
) -> int:
    etab = source.execute("SELECT * FROM t_Etablissement LIMIT 1").fetchone()
    if etab is None:
        raise ErreurImport("La table t_Etablissement est vide.")
    nom_commercial = nettoyer_texte(etab["txtNomEtablissement"]) or nom_hotel
    denomination = nettoyer_texte(etab["txtNomSocieteEtablissement"]) or nom_commercial
    rue = nettoyer_bloc_texte(etab["memAdresseEtablissement"]) or ""
    suffixe = f", {nom_commercial}"
    if rue.casefold().endswith(suffixe.casefold()):
        rue = rue[: -len(suffixe)].rstrip()
    cp = nettoyer_texte(etab["txtCodePostalEtablissement"]) or ""
    ville = nettoyer_texte(etab["txtVilleEtablissement"]) or ""
    ligne_ville = " ".join(part for part in (cp, ville) if part)
    adresse_siege = "\n".join(part for part in (rue, ligne_ville) if part) or None

    siret = nettoyer_texte(etab["txtSIRETEtablissement"])
    siren = siret[:9] if siret and len(siret) >= 9 else None
    capital_raw = etab["dblCapitalSocialEtablissement"]
    capital_centimes = round(float(capital_raw) * 100) if capital_raw is not None else None

    conn.execute(
        IdentiteFacturation.__table__.insert().values(
            hotel_id=hotel_id,
            nom_commercial=nom_commercial,
            denomination=denomination,
            forme_juridique=_mapper_forme_juridique(etab["txtFormeJuridiqueEtablissement"]),
            capital_centimes=capital_centimes,
            adresse_siege=adresse_siege,
            adresse_facturation=None,
            siren=siren,
            siret=siret,
            immatriculation=nettoyer_texte(etab["txtLieuImmaEtablissement"]),
            numero_tva=nettoyer_texte(etab["txtTVAIdEtablissement"]),
            regime_tva=RegimeTVA.assujetti,
            taux_hebergement_pour_mille=100,
            delai_paiement_jours=0,
        )
    )

    max_table = source.execute("SELECT COALESCE(MAX(intNumFacture), 0) FROM t_NumFacture").fetchone()[0]
    max_sej = source.execute("SELECT COALESCE(MAX(intNumFactureSejour), 0) FROM t_Sejour").fetchone()[0]
    dernier_numero = int(max(max_table or 0, max_sej or 0))
    conn.execute(CompteurFacture.__table__.insert().values(hotel_id=hotel_id, dernier_numero=dernier_numero))

    plan_defaults = ParametresPlanning(hotel_id=hotel_id).model_dump()
    conn.execute(ParametresPlanning.__table__.insert().values(plan_defaults))

    conn.execute(
        CouleurImportance.__table__.insert(),
        [
            {"hotel_id": hotel_id, "code": code, "couleur": couleur}
            for code, couleur in COULEURS_IMPORTANCE_PAR_DEFAUT.items()
        ],
    )
    return dernier_numero


def _inserer_modes_et_taxes(conn: sa.Connection, hotel_id: int) -> dict[int, int]:
    lignes_modes = [
        {
            "hotel_id": hotel_id,
            "code": code,
            "libelle": libelle,
            "cle_libelle": libelle.casefold(),
            "actif": True,
            "ota": code == ModeReglement.ota.value,
        }
        for code, libelle in LIBELLES_MODES_PAR_DEFAUT.items()
    ]
    for code, libelle, actif, ota in MODES_PAIEMENT_COMPLEMENTAIRES:
        lignes_modes.append(
            {
                "hotel_id": hotel_id,
                "code": code,
                "libelle": libelle,
                "cle_libelle": libelle.casefold(),
                "actif": actif,
                "ota": ota,
            }
        )
    conn.execute(ModePaiement.__table__.insert(), lignes_modes)

    lignes_taxes = [
        {
            "hotel_id": hotel_id,
            "nom": nom,
            "prix_unitaire_centimes": prix_c,
            "mode_calcul": ModeCalculTaxeSejour.par_adulte_et_nuit,
            "date_debut_validite": debut,
            "date_fin_validite": fin,
            "par_defaut": par_defaut,
            "actif": actif,
            "wubook_addon_id": None,
        }
        for nom, prix_c, debut, fin, par_defaut, actif in TAXES_SEJOUR_CATALOGUE
    ]
    taxe_ids = _inserer_par_lots_avec_ids(conn, TaxeSejour.__table__, lignes_taxes)
    return {
        prix_c: taxe_id
        for (_, prix_c, *_), taxe_id in zip(TAXES_SEJOUR_CATALOGUE, taxe_ids, strict=True)
    }


def _normaliser_nom_chambre(raw_name: Any) -> str:
    nom = nettoyer_texte(raw_name) or ""
    if nom == "103/4":
        return "103"
    return nom


def _cle_tri_chambre(nom: str, ordre_panorama: int, id_panorama: int) -> tuple[int, int, str, int]:
    if nom in CHAMBRES_SPECIALES:
        return (2, 0 if nom == "Annulation" else 1, nom, id_panorama)
    if len(nom) >= 3 and nom.isdigit():
        return (0, int(nom[0]), nom, id_panorama)
    return (1, ordre_panorama, nom, id_panorama)


def _etage_chambre(nom: str) -> int:
    if nom in CHAMBRES_SPECIALES:
        return 0
    if len(nom) >= 3 and nom.isdigit():
        return int(nom[0])
    return 0


def _inserer_chambres_et_types(
    conn: sa.Connection,
    source: sqlite3.Connection,
    hotel_id: int,
) -> tuple[dict[int, int], dict[int, int | None]]:
    rows_ch = source.execute(
        "SELECT IdChambre, txtNomChambre, intOrdreAffichageChambre, dblCouleurChambre, "
        "txtType1Chambre, bolPreteChambre "
        "FROM t_Chambre ORDER BY intOrdreAffichageChambre, IdChambre"
    ).fetchall()

    chambres_preparees: list[dict[str, Any]] = []
    compteur_dispo: dict[int, int] = defaultdict(int)
    noms_vus: set[str] = set()

    for row in rows_ch:
        id_ch = int(row["IdChambre"])
        nom = _normaliser_nom_chambre(row["txtNomChambre"])
        if id_ch == 0 or nom == "CHAMBRE INCONNUE" or not nom:
            continue
        if nom in noms_vus:
            raise ErreurImport(f"Doublon de nom de chambre après normalisation : {nom!r}")
        noms_vus.add(nom)

        wb_ids = [int(tok) for tok in (row["txtType1Chambre"] or "").split(",") if tok.strip().isdigit()]
        est_speciale = nom in CHAMBRES_SPECIALES
        wb_type = None if est_speciale else next((wid for wid in wb_ids if wid in TYPES_CHAMBRE_WUBOOK), None)
        wb_virtuelles = [] if est_speciale else [wid for wid in wb_ids if wid in CHAMBRES_VIRTUELLES_WUBOOK]
        if wb_type is not None:
            compteur_dispo[wb_type] += 1

        hex_couleur = None if est_speciale else couleur_access_en_hex(row["dblCouleurChambre"])
        occ_info = OCCUPATIONS_PAR_COULEUR.get(hex_couleur) if hex_couleur else None

        chambres_preparees.append(
            {
                "id_panorama": id_ch,
                "nom": nom,
                "ordre_panorama": int(row["intOrdreAffichageChambre"] or 0),
                "etage": _etage_chambre(nom),
                "etat": EtatChambre.pret if int(row["bolPreteChambre"] or 0) == 1 else EtatChambre.non_pret,
                "wb_type": wb_type,
                "wb_virtuelles": wb_virtuelles,
                "occ_info": occ_info,
            }
        )

    chambres_preparees.sort(key=lambda c: _cle_tri_chambre(c["nom"], c["ordre_panorama"], c["id_panorama"]))

    lignes_types = [
        {
            "hotel_id": hotel_id,
            "wubook_id": wb_id,
            "libelle": libelle,
            "description": "",
            "disponibilite": compteur_dispo.get(wb_id, 0),
            "nom_raccourci": raccourci,
            "prix_defaut": prix_def,
            "prix_mini": prix_min,
            "channel_manager_uniquement": False,
        }
        for wb_id, (libelle, raccourci, prix_def, prix_min) in TYPES_CHAMBRE_WUBOOK.items()
    ]
    type_ids_list = _inserer_par_lots_avec_ids(conn, TypeChambre.__table__, lignes_types)
    wb_to_type_id = {wb_id: tid for wb_id, tid in zip(TYPES_CHAMBRE_WUBOOK.keys(), type_ids_list, strict=True)}

    lignes_virtuelles = [
        {
            "hotel_id": hotel_id,
            "wubook_id": wb_id,
            "type_chambre_id": wb_to_type_id[parent_wb_id],
            "description": desc,
            "nom_raccourci": raccourci,
            "prix_defaut": prix_def,
            "prix_mini": prix_min,
        }
        for wb_id, (parent_wb_id, raccourci, desc, prix_def, prix_min) in CHAMBRES_VIRTUELLES_WUBOOK.items()
    ]
    virt_ids_list = _inserer_par_lots_avec_ids(conn, ChambreVirtuelle.__table__, lignes_virtuelles)
    wb_to_virt_id = {wb_id: vid for wb_id, vid in zip(CHAMBRES_VIRTUELLES_WUBOOK.keys(), virt_ids_list, strict=True)}

    occ_cles_ordonnees = list(dict.fromkeys(OCCUPATIONS_PAR_COULEUR.values()))
    lignes_occ = [
        {"hotel_id": hotel_id, "nombre_personnes": nb_pers, "type_lits": type_lits}
        for nb_pers, type_lits in occ_cles_ordonnees
    ]
    occ_ids_list = _inserer_par_lots_avec_ids(conn, OccupationChambre.__table__, lignes_occ)
    occ_to_id = {cle: oid for cle, oid in zip(occ_cles_ordonnees, occ_ids_list, strict=True)}

    lignes_chambres = [
        {
            "hotel_id": hotel_id,
            "nom": ch["nom"],
            "position": idx,
            "etage": ch["etage"],
            "etat": ch["etat"],
            "type_chambre_id": wb_to_type_id[ch["wb_type"]] if ch["wb_type"] is not None else None,
            "occupation_chambre_id": occ_to_id[ch["occ_info"]] if ch["occ_info"] is not None else None,
        }
        for idx, ch in enumerate(chambres_preparees, start=1)
    ]
    ch_ids_list = _inserer_par_lots_avec_ids(conn, Chambre.__table__, lignes_chambres)

    chambre_map: dict[int, int] = {}
    chambre_type_map: dict[int, int | None] = {}
    liens_virtuels: list[dict[str, Any]] = []
    for ch, ch_id, ch_row in zip(chambres_preparees, ch_ids_list, lignes_chambres, strict=True):
        chambre_map[ch["id_panorama"]] = ch_id
        chambre_type_map[ch_id] = ch_row["type_chambre_id"]
        vus_virt: set[int] = set()
        for wb_v in ch["wb_virtuelles"]:
            vid = wb_to_virt_id[wb_v]
            if vid not in vus_virt:
                vus_virt.add(vid)
                liens_virtuels.append({"hotel_id": hotel_id, "chambre_id": ch_id, "chambre_virtuelle_id": vid})

    _inserer_par_lots(conn, ChambreChambreVirtuelle.__table__, liens_virtuels)
    return chambre_map, chambre_type_map


def _inserer_produits_et_etiquettes(
    conn: sa.Connection,
    source: sqlite3.Connection,
    hotel_id: int,
) -> tuple[dict[int, str], dict[str, int]]:
    rows_prod = source.execute(
        "SELECT IdProduit, txtNomProduit, dblPrixVenteTTCProduit, dblTauxTVAVenteProduit, bolActifProduit "
        "FROM t_Produit WHERE IdProduit != -1 ORDER BY IdProduit"
    ).fetchall()

    noms_catalogue: dict[int, str] = {}
    noms_utilises: set[str] = set()
    lignes_produits: list[dict[str, Any]] = []

    for row in rows_prod:
        pid = int(row["IdProduit"])
        nom = nettoyer_texte(row["txtNomProduit"]) or f"Produit {pid}"
        if pid == PRODUIT_TAXI_TVA20_ID and nom == "Taxi":
            nom = "Taxi (TVA 20 %)"
        if nom.casefold() in noms_utilises:
            nom = f"{nom} ({pid})"
        noms_utilises.add(nom.casefold())
        noms_catalogue[pid] = nom

        prix_c = max(0, round(float(row["dblPrixVenteTTCProduit"] or 0.0) * 100))
        taux_mille = round(float(row["dblTauxTVAVenteProduit"] or 0.0) * 10)
        lignes_produits.append(
            {
                "hotel_id": hotel_id,
                "nom": nom,
                "prix_unitaire_centimes": prix_c,
                "taux_tva_pour_mille": taux_mille,
                "actif": bool(int(row["bolActifProduit"] or 0)),
                "recurrent": pid in PRODUITS_RECURRENTS_IDS,
                "wubook_addon_id": None,
                "wubook_quantite_par_jour": False,
            }
        )

    _inserer_par_lots(conn, Produit.__table__, lignes_produits)

    lignes_etiquettes = [
        {"hotel_id": hotel_id, "nom": nom, "couleur": couleur} for nom, couleur in ETIQUETTES_DEFINITION
    ]
    etiq_ids = _inserer_par_lots_avec_ids(conn, Etiquette.__table__, lignes_etiquettes)
    etiquette_map = {nom: eid for (nom, _), eid in zip(ETIQUETTES_DEFINITION, etiq_ids, strict=True)}
    return noms_catalogue, etiquette_map


def _inserer_clients(conn: sa.Connection, source: sqlite3.Connection, hotel_id: int) -> dict[int, int]:
    rows_cl = source.execute("SELECT * FROM t_Client WHERE IdClient != 0 ORDER BY IdClient").fetchall()
    lignes_clients: list[dict[str, Any]] = []
    ids_source: list[int] = []

    for row in rows_cl:
        cid = int(row["IdClient"])
        nom = " ".join(
            part for part in (nettoyer_texte(row["txtNomClient"]), nettoyer_texte(row["txtPrenomClient"])) if part
        )
        if not nom:
            nom = f"Client {cid}"
        tel = " / ".join(
            dict.fromkeys(
                t for t in (nettoyer_texte(row["txtTelMobileClient"]), nettoyer_texte(row["txtTelFixeClient"])) if t
            )
        ) or None
        cp_ville = " ".join(
            part for part in (nettoyer_texte(row["txtCodePostalClient"]), nettoyer_texte(row["txtVilleClient"])) if part
        )
        adresse = "\n".join(
            part
            for part in (
                nettoyer_bloc_texte(row["memAdresseClient"]),
                cp_ville,
                nettoyer_texte(row["txtPaysClient"]),
            )
            if part
        ) or None
        morceaux_notes = [nettoyer_bloc_texte(row["memNoteClient"])]
        for label, col in (
            ("Organisation", "txtOrganisationClient"),
            ("Contact", "txtOrigineContactClient"),
            ("SIRET", "txtSIRETClient"),
            ("TVA", "txtIdentTVAClient"),
        ):
            val = nettoyer_texte(row[col])
            if val:
                morceaux_notes.append(f"{label} : {val}")
        notes = "\n".join(m for m in morceaux_notes if m) or None
        cree_le = parse_datetime_paris_utc(row["dtDernModifClient"]) or datetime.now(UTC)

        ids_source.append(cid)
        lignes_clients.append(
            {
                "hotel_id": hotel_id,
                "nom": nom,
                "pays": nettoyer_texte(row["txtPaysClient"]),
                "telephone": tel,
                "email": nettoyer_texte(row["txtMailClient"]),
                "adresse": adresse,
                "notes": notes,
                "cree_le": cree_le,
            }
        )

    client_ids = _inserer_par_lots_avec_ids(conn, Client.__table__, lignes_clients)
    return dict(zip(ids_source, client_ids, strict=True))


def _construire_facturation_reservation(sej: sqlite3.Row) -> str | None:
    cp_ville = " ".join(
        part
        for part in (
            nettoyer_texte(sej["txtCodePostalClientSejour"]),
            nettoyer_texte(sej["txtVilleClientSejour"]),
        )
        if part
    )
    pays = nettoyer_texte(sej["txtPaysClientSejour"]) or nettoyer_texte(sej["txtNationaliteSejour"])
    lignes = [
        nettoyer_texte(sej["txtNomFactClientSejour"]),
        nettoyer_bloc_texte(sej["memNoteAdresseSejour"]),
        cp_ville or None,
        pays,
        nettoyer_texte(sej["txtIdentTVAClientSejour"]),
    ]
    uniques: list[str] = []
    vus: set[str] = set()
    for ligne in lignes:
        if ligne and ligne not in vus:
            vus.add(ligne)
            uniques.append(ligne)
    return "\n".join(uniques) or None


def _normaliser_partenaire(nom_raw: Any) -> str | None:
    nom = nettoyer_texte(nom_raw)
    if not nom or nom.upper() == "DIRECT":
        return None
    if nom.casefold() == "wubook":
        return "WuBook"
    return nom


def _charger_donnees_sejours_et_enfants(source: sqlite3.Connection) -> tuple[
    list[sqlite3.Row],
    dict[int, list[sqlite3.Row]],
    dict[int, str],
    dict[int, str],
    list[sqlite3.Row],
    list[sqlite3.Row],
]:
    filtre_s = (
        "(s.txtStatutSejour IN ('R', 'F', 'E') "
        "OR (s.txtStatutSejour = 'A' AND COALESCE(s.bolNoShowSejour, 0) = 1))"
    )
    sejours_pan = source.execute(f"SELECT * FROM t_Sejour s WHERE {filtre_s} ORDER BY s.IdSejour").fetchall()

    partenaires = {
        int(row["IdPartenaire"]): _normaliser_partenaire(row["txtNomPartenaire"])
        for row in source.execute(
            "SELECT IdPartenaire, txtNomPartenaire FROM t_Partenaire WHERE IdPartenaire IS NOT NULL"
        )
    }

    resas_par_sejour: dict[int, list[sqlite3.Row]] = defaultdict(list)
    for row in source.execute(
        f"SELECT r.* FROM t_Resa r JOIN t_Sejour s ON s.IdSejour = r.IdSejour "
        f"WHERE {filtre_s} ORDER BY r.IdResa"
    ):
        resas_par_sejour[int(row["IdSejour"])].append(row)

    occupants_par_resa: dict[int, list[str]] = defaultdict(list)
    for row in source.execute(
        "SELECT o.IdResa, o.txtNomOccupant FROM t_Occupant o "
        "JOIN t_Resa r ON r.IdResa = o.IdResa "
        "JOIN t_Sejour s ON s.IdSejour = r.IdSejour "
        f"WHERE {filtre_s} ORDER BY o.IdOccupant"
    ):
        nom = nettoyer_texte(row["txtNomOccupant"])
        if nom:
            occupants_par_resa[int(row["IdResa"])].append(nom)
    occupants_joint = {rid: ", ".join(noms) for rid, noms in occupants_par_resa.items()}

    consos = source.execute(
        "SELECT c.* FROM t_Conso c JOIN t_Sejour s ON s.IdSejour = c.IdSejour "
        f"WHERE {filtre_s} AND COALESCE(c.bolAnnuleConso, 0) = 0 ORDER BY c.IdConso"
    ).fetchall()

    reglements = source.execute(
        "SELECT g.* FROM t_Reglement g JOIN t_Sejour s ON s.IdSejour = g.IdSejour "
        f"WHERE {filtre_s} AND COALESCE(g.bolAnnuleReglement, 0) = 0 ORDER BY g.IdReglement"
    ).fetchall()

    partenaires_clean = {pid: nom for pid, nom in partenaires.items() if nom is not None}
    return sejours_pan, resas_par_sejour, partenaires_clean, occupants_joint, consos, reglements


def _verifier_reconciliation(
    conn: sa.Connection,
    hotel_id: int,
    attendus: dict[str, int],
) -> None:
    checks = {
        "reservations": conn.scalar(sa.text("SELECT COUNT(*) FROM reservation WHERE hotel_id = :h"), {"h": hotel_id}),
        "reservations_exclues": conn.scalar(
            sa.text(
                "SELECT COUNT(*) FROM reservation WHERE hotel_id = :h "
                "AND statut IN ('confirmee', 'option_devis', 'annulee')"
            ),
            {"h": hotel_id},
        ),
        "sejours": conn.scalar(sa.text("SELECT COUNT(*) FROM sejour WHERE hotel_id = :h"), {"h": hotel_id}),
        "hebergement_centimes": conn.scalar(
            sa.text(
                "SELECT COALESCE(SUM(COALESCE(montant_total_centimes, "
                "prix_nuit_centimes::bigint * (date_fin - date_debut))), 0) "
                "FROM sejour WHERE hotel_id = :h"
            ),
            {"h": hotel_id},
        ),
        "taxes_sejour": conn.scalar(
            sa.text("SELECT COUNT(*) FROM sejour_taxe_sejour WHERE hotel_id = :h"), {"h": hotel_id}
        ),
        "taxes_centimes": conn.scalar(
            sa.text(
                "SELECT COALESCE(SUM(quantite::bigint * prix_unitaire_centimes), 0) "
                "FROM sejour_taxe_sejour WHERE hotel_id = :h"
            ),
            {"h": hotel_id},
        ),
        "consommations": conn.scalar(sa.text("SELECT COUNT(*) FROM consommation WHERE hotel_id = :h"), {"h": hotel_id}),
        "consommations_centimes": conn.scalar(
            sa.text(
                "SELECT COALESCE(SUM(quantite::bigint * prix_unitaire_centimes), 0) "
                "FROM consommation WHERE hotel_id = :h"
            ),
            {"h": hotel_id},
        ),
        "reglements": conn.scalar(sa.text("SELECT COUNT(*) FROM reglement WHERE hotel_id = :h"), {"h": hotel_id}),
        "reglements_centimes": conn.scalar(
            sa.text("SELECT COALESCE(SUM(montant_centimes::bigint), 0) FROM reglement WHERE hotel_id = :h"),
            {"h": hotel_id},
        ),
        "evenements": conn.scalar(sa.text("SELECT COUNT(*) FROM evenement WHERE hotel_id = :h"), {"h": hotel_id}),
    }
    for cle, attendu in attendus.items():
        obtenu = int(checks[cle] or 0)
        if obtenu != attendu:
            raise ErreurImport(f"Écart de réconciliation sur {cle} : attendu={attendu}, obtenu={obtenu}.")


def importer_panorama(
    chemin_source: Path,
    *,
    slug: str,
    nom: str,
    admin_email: str,
    appliquer: bool = False,
) -> dict[str, int]:
    """Importe l'extraction Panorama dans un nouvel hôtel PostgreSQL."""
    engine.echo = False  # Les paramètres SQL contiennent des données personnelles.
    slug = _valider_slug(slug)
    nom_propre = nom.strip()
    if not nom_propre:
        raise ErreurImport("Le nom du nouvel hôtel est obligatoire.")
    hotel_uuid = uuid5(NAMESPACE_URL, f"ma-receptionniste/import-panorama/{slug}")
    email_admin = normalize_email(admin_email)

    with _ouvrir_sqlite_source(chemin_source) as source:
        _verifier_tables_source(source)
        (
            sejours_pan,
            resas_par_sejour,
            partenaires_map,
            occupants_joint,
            consos_pan,
            reglements_pan,
        ) = _charger_donnees_sejours_et_enfants(source)

        with engine.begin() as conn:
            version_db = conn.scalar(sa.text("SELECT version_num FROM alembic_version"))
            if version_db != VERSION_SCHEMA_ATTENDUE:
                raise ErreurImport(
                    f"La reprise requiert le schéma PostgreSQL {VERSION_SCHEMA_ATTENDUE} (actuel : {version_db})."
                )
            hotels = Hotel.__table__
            users = User.__table__
            if conn.scalar(sa.select(hotels.c.id).where(hotels.c.slug == slug)):
                raise ErreurImport(f"Le slug {slug} est déjà utilisé.")
            admin_id = conn.scalar(
                sa.select(users.c.id).where(users.c.email == email_admin, users.c.actif, users.c.est_super_admin)
            )
            if admin_id is None:
                raise ErreurImport("Le super-administrateur indiqué doit exister et être actif.")

            hotel_id = int(
                conn.scalar(
                    hotels.insert()
                    .returning(hotels.c.id)
                    .values(
                        uuid=str(hotel_uuid),
                        slug=slug,
                        nom=nom_propre,
                        actif=True,
                        api_active=False,
                        est_template=False,
                        timezone="Europe/Paris",
                        devise="EUR",
                        taxe_sejour_centimes=200,
                        wubook_sync_auto=False,
                    )
                )
            )
            conn.execute(
                UtilisateurHotel.__table__.insert().values(
                    user_id=int(admin_id),
                    hotel_id=hotel_id,
                    est_admin=True,
                    actif=True,
                )
            )
            conn.execute(sa.text("SELECT set_config('app.current_hotel_id', :hid, true)"), {"hid": str(hotel_id)})

            dernier_numero_facture = _inserer_identite_et_singletons(conn, source, hotel_id, nom_propre)
            taxe_ids_par_tarif = _inserer_modes_et_taxes(conn, hotel_id)
            chambre_map, chambre_type_map = _inserer_chambres_et_types(conn, source, hotel_id)
            noms_produits, etiquette_map = _inserer_produits_et_etiquettes(conn, source, hotel_id)
            client_map = _inserer_clients(conn, source, hotel_id)

            rcodes_vus: set[int] = set()
            lignes_reservations: list[dict[str, Any]] = []
            sejour_pan_ids: list[int] = []
            statut_par_id_pan: dict[int, StatutReservation] = {}

            for sej in sejours_pan:
                id_sej = int(sej["IdSejour"])
                resas_sej = resas_par_sejour.get(id_sej)
                if not resas_sej:
                    raise ErreurImport(f"Le séjour Panorama IdSejour={id_sej} n'a aucune ligne t_Resa.")
                fins = [parse_date_panorama(r["dtFinResa"]) for r in resas_sej]
                fins_valides = [f for f in fins if f is not None]
                max_fin = max(fins_valides) if fins_valides else None
                statut = mapper_statut_reservation(sej["txtStatutSejour"], sej["bolNoShowSejour"], max_fin)
                if statut is None:
                    continue

                sejour_pan_ids.append(id_sej)
                statut_par_id_pan[id_sej] = statut

                creations = [parse_datetime_paris_utc(r["dtResa"]) for r in resas_sej]
                creations_valides = [dt for dt in creations if dt is not None]
                date_creation = min(creations_valides) if creations_valides else datetime.now(UTC)

                rcode_val: int | None = None
                note_doublon_rcode: str | None = None
                ref_dist = nettoyer_texte(sej["txtReferenceDistributeurSejour"])
                if ref_dist and ref_dist.isdigit():
                    candidat = int(ref_dist)
                    if candidat not in rcodes_vus:
                        rcodes_vus.add(candidat)
                        rcode_val = candidat
                    else:
                        note_doublon_rcode = f"WuBook rcode doublon={candidat}"

                id_client_pan = int(sej["IdClient"] or 0)
                client_id = client_map.get(id_client_pan) if id_client_pan > 0 else None

                nom_occupant = nettoyer_texte(sej["txtNomSejour"]) or nettoyer_texte(sej["txtNomFactClientSejour"])
                tel = " / ".join(
                    dict.fromkeys(
                        t
                        for t in (nettoyer_texte(sej["txtTelMobileSejour"]), nettoyer_texte(sej["txtTelFixeSejour"]))
                        if t
                    )
                ) or None

                num_fact = sej["intNumFactureSejour"]
                numero_facture = int(num_fact) if num_fact is not None else None
                date_facture = parse_date_panorama(sej["dtFactureSejour"]) if numero_facture is not None else None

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

                motif_annul = (
                    nettoyer_texte(sej["txtMotifExtourneSejour"]) if statut is StatutReservation.no_show else None
                )
                annulee_le = date_creation if statut is StatutReservation.no_show else None

                lignes_reservations.append(
                    {
                        "hotel_id": hotel_id,
                        "uuid": str(uuid5(hotel_uuid, f"panorama/sejour/{id_sej}")),
                        "client_id": client_id,
                        "rcode": rcode_val,
                        "statut": statut.value,
                        "date_creation": date_creation,
                        "partenaire": partenaire,
                        "numero_reservation_partenaire": nettoyer_texte(sej["txtReferencePartenaireSejour"]),
                        "nom_occupant": nom_occupant,
                        "telephone_occupant": tel,
                        "email_occupant": nettoyer_texte(sej["txtMailSejour"]),
                        "heure_check_in": extraire_heure_hhmm(sej["dtHeureArriveeSejour"]),
                        "heure_check_out": None,
                        "date_facture": date_facture,
                        "numero_facture": numero_facture,
                        "notes": notes_pub,
                        "notes_internes": notes_internes,
                        "notes_informatiques": " · ".join(info_parts),
                        "notes_facturation": None,
                        "facturation": _construire_facturation_reservation(sej),
                        "annulee_le": annulee_le,
                        "motif_annulation": motif_annul,
                    }
                )

            res_ids = _inserer_par_lots_avec_ids(conn, Reservation.__table__, lignes_reservations)
            sejour_pan_to_res_id = dict(zip(sejour_pan_ids, res_ids, strict=True))

            lignes_sejours: list[dict[str, Any]] = []
            resa_meta: list[tuple[int, date, date, int | None, Any, int]] = []
            total_hebergement_c = 0

            for id_sej in sejour_pan_ids:
                res_id = sejour_pan_to_res_id[id_sej]
                est_arrive = statut_par_id_pan[id_sej] in (StatutReservation.en_cours, StatutReservation.parti)
                for r in resas_par_sejour[id_sej]:
                    id_resa = int(r["IdResa"])
                    id_ch_pan = int(r["IdChambre"] or 0)
                    if id_ch_pan not in chambre_map:
                        raise ErreurImport(f"Chambre introuvable pour IdResa={id_resa} : IdChambre={id_ch_pan}")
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
                            "arrive": est_arrive,
                            "facture_id": None,
                        }
                    )
                    id_type_resa = int(r["IdTypeResa"]) if r["IdTypeResa"] is not None else None
                    resa_meta.append((id_resa, debut, fin, id_type_resa, r["dblTaxeSejourResa"], adultes))

            sej_ids = _inserer_par_lots_avec_ids(conn, Sejour.__table__, lignes_sejours)
            resa_to_chambre_id = {
                meta[0]: sej_row["chambre_id"]
                for meta, sej_row in zip(resa_meta, lignes_sejours, strict=True)
            }

            lignes_sejour_etiquettes: list[dict[str, Any]] = []
            lignes_taxes: list[dict[str, Any]] = []
            taxes_periodes: list[tuple[date, int] | None] = []
            total_taxes_c = 0

            for sej_id, (_id_resa, debut, fin, id_type_resa, taxe_raw, adultes) in zip(sej_ids, resa_meta, strict=True):
                if id_type_resa is not None:
                    nom_etiq = TYPE_RESA_ETIQUETTES.get(id_type_resa)
                    if nom_etiq is not None:
                        lignes_sejour_etiquettes.append(
                            {
                                "hotel_id": hotel_id,
                                "sejour_id": sej_id,
                                "etiquette_id": etiquette_map[nom_etiq],
                            }
                        )
                nb_nuits = (fin - debut).days
                taxe_calc = calculer_taxe_sejour(taxe_raw, adultes, nb_nuits, taxe_ids_par_tarif)
                if taxe_calc is not None:
                    mode_calc, taxe_cat_id, pu_c, qte_nuit, qte_tot, avec_dates = taxe_calc
                    total_taxes_c += qte_tot * pu_c
                    lignes_taxes.append(
                        {
                            "hotel_id": hotel_id,
                            "sejour_id": sej_id,
                            "taxe_sejour_id": taxe_cat_id,
                            "libelle": "Taxe de séjour",
                            "prix_unitaire_centimes": pu_c,
                            "mode_calcul": mode_calc.value,
                            "quantite_par_nuit": qte_nuit,
                            "quantite": qte_tot,
                            "statut_collecte": StatutCollecteTaxe.a_collecter.value,
                            "motif_exoneration": None,
                            "synchronisee": False,
                            "facture_id": None,
                        }
                    )
                    taxes_periodes.append((debut, nb_nuits) if avec_dates else None)

            _inserer_par_lots(conn, SejourEtiquette.__table__, lignes_sejour_etiquettes)
            sej_taxe_ids = _inserer_par_lots_avec_ids(conn, SejourTaxeSejour.__table__, lignes_taxes)

            lignes_taxe_dates: list[dict[str, Any]] = []
            for st_id, periode in zip(sej_taxe_ids, taxes_periodes, strict=True):
                if periode is None:
                    continue
                debut_t, nb_nuits_t = periode
                for offset in range(nb_nuits_t):
                    lignes_taxe_dates.append(
                        {
                            "hotel_id": hotel_id,
                            "sejour_taxe_sejour_id": st_id,
                            "date": debut_t + timedelta(days=offset),
                        }
                    )
            _inserer_par_lots(conn, SejourTaxeSejourDate.__table__, lignes_taxe_dates)

            lignes_consos: list[dict[str, Any]] = []
            total_consos_c = 0
            for conso in consos_pan:
                id_sej = int(conso["IdSejour"])
                res_id = sejour_pan_to_res_id.get(id_sej)
                if res_id is None:
                    continue
                id_prod = int(conso["IdProduit"]) if conso["IdProduit"] is not None else None
                transfo = transformer_consommation(
                    libelle_produit=conso["txtNomProduitConso"],
                    libelle_catalogue=noms_produits.get(id_prod) if id_prod is not None else None,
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
                mode_code = mapper_mode_paiement(regl["txtTypeReglement"])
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

            attendus = {
                "reservations": len(lignes_reservations),
                "reservations_exclues": 0,
                "sejours": len(lignes_sejours),
                "hebergement_centimes": total_hebergement_c,
                "taxes_sejour": len(lignes_taxes),
                "taxes_centimes": total_taxes_c,
                "consommations": len(lignes_consos),
                "consommations_centimes": total_consos_c,
                "reglements": len(lignes_reglements),
                "reglements_centimes": total_reglements_c,
                "evenements": 0,
            }
            _verifier_reconciliation(conn, hotel_id, attendus)

            if not appliquer:
                conn.rollback()

    if appliquer:
        try:
            incrementer_version_planning(hotel_id)
        except Exception:
            pass

    resume = {
        "hotel_id": hotel_id,
        "chambres": len(chambre_map),
        "clients": len(client_map),
        "produits": len(noms_produits),
        "reservations": len(lignes_reservations),
        "sejours": len(lignes_sejours),
        "sejour_etiquettes": len(lignes_sejour_etiquettes),
        "taxes_sejour": len(lignes_taxes),
        "consommations": len(lignes_consos),
        "reglements": len(lignes_reglements),
        "evenements": 0,
        "hebergement_centimes": total_hebergement_c,
        "taxes_centimes": total_taxes_c,
        "consommations_centimes": total_consos_c,
        "reglements_centimes": total_reglements_c,
        "prochain_numero_facture": dernier_numero_facture + 1,
    }
    print(f"{'Import validé' if appliquer else 'Simulation réussie'} • {nom_propre} ({slug})")
    for cle in (
        "chambres",
        "clients",
        "produits",
        "reservations",
        "sejours",
        "sejour_etiquettes",
        "taxes_sejour",
        "consommations",
        "reglements",
        "evenements",
    ):
        print(f"  {cle} : {resume[cle]}")
    print(
        f"  totaux (EUR) : heberg={total_hebergement_c / 100:.2f}, "
        f"taxes={total_taxes_c / 100:.2f}, "
        f"consos={total_consos_c / 100:.2f}, "
        f"reglements={total_reglements_c / 100:.2f}"
    )
    print(f"  prochain numéro de facture : {resume['prochain_numero_facture']}")
    return resume


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Fichier .sqlite3 ou .sqlite3.gz extrait de DbPanorama.mdb")
    parser.add_argument("--slug", required=True, help="Identifiant libre du nouvel hôtel")
    parser.add_argument("--nom", required=True, help="Nom de l'hôtel")
    parser.add_argument("--admin", required=True, help="E-mail d'un super-administrateur existant")
    parser.add_argument("--appliquer", action="store_true", help="Valider la transaction PostgreSQL")
    args = parser.parse_args()
    try:
        importer_panorama(
            args.source,
            slug=args.slug,
            nom=args.nom,
            admin_email=args.admin,
            appliquer=args.appliquer,
        )
    except SQLAlchemyError as erreur:
        code = getattr(getattr(erreur, "orig", None), "sqlstate", None)
        parser.exit(1, f"Impossible de terminer l'import PostgreSQL (code {code or 'indisponible'}).\n")
    except (ValueError, sqlite3.Error, OSError) as erreur:
        parser.exit(1, f"Import interrompu : {erreur}\n")


if __name__ == "__main__":
    main()
