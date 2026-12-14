"""Reprise ponctuelle de la sauvegarde SQLite mono-hôtel dans un NOUVEL hôtel."""

import argparse
import hashlib
import sqlite3
from collections import Counter
from contextlib import closing
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import NAMESPACE_URL, uuid4, uuid5

import sqlalchemy as sa
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import SQLModel

from ma_receptionniste.administration import _valider_slug
from ma_receptionniste.auth import normalize_email
from ma_receptionniste.db import engine
from ma_receptionniste.models import TABLES_MULTI_TENANT_SET, Hotel, User, UtilisateurHotel
from ma_receptionniste.stockage import ErreurStockage, obtenir_stockage


class ErreurImport(ValueError):
    pass


SINGLETONS = {"identite_facturation", "compteur_facture", "parametres_planning"}
TABLES_TECHNIQUES = {"migration_donnees", "tentatives_releve"}
TABLES_ABSENTES_SQLITE = {"cle_api", "journal_api"}


def empreinte(contenu):
    return hashlib.sha256(contenu).hexdigest()


def verifier_schema(source):
    if source.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        raise ErreurImport("La base SQLite est endommagée.")
    if source.execute("PRAGMA foreign_key_check").fetchone():
        raise ErreurImport("La base SQLite contient une référence invalide.")
    tables = {r[0] for r in source.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
    attendues = (TABLES_MULTI_TENANT_SET - TABLES_ABSENTES_SQLITE) | {"user"}
    if attendues - tables or tables - attendues - TABLES_TECHNIQUES - {"sqlite_sequence"}:
        raise ErreurImport("Schéma SQLite différent de la sauvegarde mono-hôtel prise en charge.")
    for nom in attendues:
        table = SQLModel.metadata.tables["utilisateur" if nom == "user" else nom]
        colonnes = set(table.c.keys()) - {"hotel_id", "uuid"}
        if nom in SINGLETONS:
            colonnes.add("id")
            if source.execute(f'SELECT COUNT(*) FROM "{nom}"').fetchone()[0] != 1:
                raise ErreurImport(f"Il faut exactement une ligne dans {nom}.")
        if nom == "user":
            colonnes = (colonnes - {"est_super_admin"}) | {"est_admin", "code_pin_hash"}
        if nom == "devis":
            colonnes = (colonnes - {"pdf_chemin", "pdf_empreinte"}) | {"pdf"}
        if nom == "historique":
            colonnes -= {"cle_api_id", "auteur_api"}
        presentes = {r[1] for r in source.execute(f'PRAGMA table_info("{nom}")')}
        if nom == "client" and "prenom" in presentes:
            presentes.remove("prenom")
            if source.execute("SELECT 1 FROM client WHERE trim(prenom) != '' LIMIT 1").fetchone():
                raise ErreurImport("La colonne historique client.prenom contient des données à convertir.")
        if presentes != colonnes:
            raise ErreurImport(f"Colonnes SQLite inattendues dans {nom}.")


def lire_documents(dossier, source, hotel_uuid):
    racine = dossier / "factures"
    fichiers = {}
    for chemin in racine.rglob("*.pdf"):
        contenu = chemin.read_bytes()
        fichiers[empreinte(contenu)] = contenu
    documents = {}
    for ligne in source.execute("SELECT id, numero, type_facture, pdf_empreinte FROM facture"):
        digest = ligne["pdf_empreinte"]
        contenu = fichiers.pop(digest, None)
        if contenu is None or not contenu.startswith(b"%PDF-"):
            raise ErreurImport(f"PDF de la facture nº {ligne['numero']} absent ou différent de son empreinte.")
        prefixe = "avoir" if ligne["type_facture"] == "avoir" else "facture"
        cle = f"hotels/{hotel_uuid}/factures/{prefixe}-{ligne['numero']}.pdf"
        documents["facture", ligne["id"]] = (cle, contenu, digest)
    if fichiers:
        raise ErreurImport("Le dossier contient des PDF sans facture correspondante.")
    for ligne in source.execute("SELECT id, pdf FROM devis"):
        contenu = ligne["pdf"]
        if not contenu or not contenu.startswith(b"%PDF-"):
            raise ErreurImport(f"PDF absent ou invalide pour le devis SQLite {ligne['id']}.")
        identifiant = uuid5(hotel_uuid, f"devis/{ligne['id']}")
        cle = f"hotels/{hotel_uuid}/devis/devis-{identifiant}.pdf"
        documents["devis", ligne["id"]] = (cle, contenu, empreinte(contenu))
    if any(racine.rglob("*.odt")):
        raise ErreurImport("Des modèles ODT supplémentaires sont à reprendre avant la bascule.")
    return documents


def valeur_sqlite(colonne, valeur):
    if valeur is None:
        return None
    if isinstance(colonne.type, sa.DateTime):
        instant = datetime.fromisoformat(valeur)
        return instant if instant.tzinfo else instant.replace(tzinfo=UTC)
    if isinstance(colonne.type, sa.Date):
        return date.fromisoformat(valeur)
    if isinstance(colonne.type, sa.Boolean):
        if valeur not in (0, 1):
            raise ErreurImport(f"Booléen SQLite invalide pour {colonne}.")
        return bool(valeur)
    return valeur


def rattacher_utilisateurs(conn, source, hotel_id, admin_id):
    users = User.__table__
    membres = UtilisateurHotel.__table__
    references = {}
    rattachements = set()
    for ancien in source.execute('SELECT * FROM "user" ORDER BY id'):
        email = normalize_email(ancien["email"])
        user_id = conn.scalar(sa.select(users.c.id).where(users.c.email == email))
        if user_id is None:
            user_id = conn.scalar(
                users.insert()
                .returning(users.c.id)
                .values(
                    email=email,
                    nom=ancien["nom"],
                    password_hash=ancien["password_hash"],
                    cree_le=valeur_sqlite(users.c.cree_le, ancien["cree_le"]),
                    est_super_admin=False,
                    actif=bool(ancien["actif"]),
                )
            )
            actif = bool(ancien["actif"])
        else:
            # Un compte homonyme sur la plateforme doit être validé avant de lui ouvrir cet hôtel.
            actif = user_id == admin_id
        if user_id in rattachements:
            raise ErreurImport("Deux anciens comptes correspondent à la même adresse normalisée.")
        conn.execute(
            membres.insert().values(
                hotel_id=hotel_id,
                user_id=user_id,
                actif=actif,
                est_admin=user_id == admin_id or bool(ancien["est_admin"]),
            )
        )
        references[ancien["id"]] = user_id
        rattachements.add(user_id)
    if admin_id not in rattachements:
        conn.execute(membres.insert().values(hotel_id=hotel_id, user_id=admin_id, actif=True, est_admin=True))
    return references


def copier_table(conn, source, table, hotel_id, references, documents):
    nom = table.name
    ordre = " ORDER BY id" if "id" in table.c else ""
    colonnes = list(table.c.keys())
    attendues = Counter()
    liens = {fk.parent.name: fk.column.table.name for fk in table.foreign_keys if fk.parent.name != "hotel_id"}
    references[nom] = {}
    for ligne in source.execute(f'SELECT * FROM "{nom}"{ordre}'):
        valeurs = {"hotel_id": hotel_id}
        for col in table.c:
            if col.name in {"id", "hotel_id", "uuid"} or col.name not in ligne.keys():
                continue
            valeur = valeur_sqlite(col, ligne[col.name])
            if col.name in liens and valeur is not None:
                cible = references[liens[col.name]]
                if valeur not in cible:
                    raise ErreurImport(f"Référence non résolue dans {nom}.{col.name}.")
                valeur = cible[valeur]
            valeurs[col.name] = valeur
        if "uuid" in table.c:
            valeurs["uuid"] = str(uuid4())
        if nom in {"facture", "devis"}:
            cle, _, digest = documents[nom, ligne["id"]]
            valeurs.update(pdf_chemin=cle, pdf_empreinte=digest)
        insertion = table.insert().values(valeurs)
        if "id" in table.c:
            identifiant = conn.scalar(insertion.returning(table.c.id))
            references[nom][ligne["id"]] = identifiant
            valeurs["id"] = identifiant
        else:
            conn.execute(insertion)
        attendues[tuple(valeurs[c] for c in colonnes)] += 1
    # Relire aussi les clés étrangères, les montants, les textes et les dates après conversion.
    relues = Counter(map(tuple, conn.execute(sa.select(table).where(table.c.hotel_id == hotel_id))))
    if attendues != relues:
        raise ErreurImport(f"Écart entre la source convertie et la relecture PostgreSQL pour {nom}.")
    return attendues.total()


def transferer_documents(stockage, documents):
    for cle, contenu, digest in documents.values():
        present = stockage.lire(cle)
        if present is None:
            stockage.ecrire(cle, contenu, content_type="application/pdf")
            present = stockage.lire(cle)
        if present is None or empreinte(present) != digest:
            raise ErreurImport(f"Échec du contrôle du document {cle}.")


def importer(dossier: Path, slug: str, nom: str, admin: str, appliquer: bool):
    engine.echo = False  # Les paramètres SQL de cette commande contiennent les données de la sauvegarde.
    chemin = dossier / "ma_receptionniste.db"
    if not chemin.is_file() or not (dossier / "factures").is_dir():
        raise ErreurImport("Le dossier doit contenir ma_receptionniste.db et factures/.")
    if any(Path(str(chemin) + suffixe).exists() for suffixe in ("-wal", "-journal")):
        raise ErreurImport("Utilisez une sauvegarde SQLite autonome et fermée.")
    slug = _valider_slug(slug)
    if not nom.strip():
        raise ErreurImport("Le nom du nouvel hôtel est obligatoire.")
    # Une reprise après interruption retrouve les mêmes objets dans le stockage de cet hôtel.
    with chemin.open("rb") as fichier:
        digest = hashlib.file_digest(fichier, "sha256").hexdigest()
    hotel_uuid = uuid5(NAMESPACE_URL, f"ma-receptionniste/import/{slug}/{digest}")
    with closing(sqlite3.connect(chemin.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as source:
        source.row_factory = sqlite3.Row
        verifier_schema(source)
        documents = lire_documents(dossier, source, hotel_uuid)
        with engine.begin() as conn:
            if conn.scalar(sa.text("SELECT version_num FROM alembic_version")) != "0002":
                raise ErreurImport("La reprise requiert le schéma PostgreSQL 0002.")
            hotels = Hotel.__table__
            users = User.__table__
            if conn.scalar(sa.select(hotels.c.id).where(hotels.c.slug == slug)):
                raise ErreurImport(
                    f"Le slug {slug} est déjà utilisé. Aucun hôtel existant ne peut être importé dessus."
                )
            admin_id = conn.scalar(
                sa.select(users.c.id).where(
                    users.c.email == normalize_email(admin), users.c.actif, users.c.est_super_admin
                )
            )
            if admin_id is None:
                raise ErreurImport("Le super-administrateur indiqué doit exister et être actif.")
            tarif = source.execute(
                "SELECT prix_unitaire_centimes FROM taxe_sejour WHERE par_defaut AND actif ORDER BY id LIMIT 1"
            ).fetchone()
            hotel_id = conn.scalar(
                hotels.insert()
                .returning(hotels.c.id)
                .values(
                    uuid=str(hotel_uuid),
                    slug=slug,
                    nom=nom.strip(),
                    taxe_sejour_centimes=tarif[0] if tarif else 0,
                )
            )
            conn.execute(sa.text("SELECT set_config('app.current_hotel_id', :hid, true)"), {"hid": str(hotel_id)})
            references = {"utilisateur": rattacher_utilisateurs(conn, source, hotel_id, admin_id)}
            comptes = {}
            for table in SQLModel.metadata.sorted_tables:
                if table.name in TABLES_MULTI_TENANT_SET - TABLES_ABSENTES_SQLITE:
                    comptes[table.name] = copier_table(conn, source, table, hotel_id, references, documents)
            prochain = conn.scalar(
                sa.text(
                    "SELECT GREATEST(dernier_numero, (SELECT MAX(numero) FROM facture WHERE hotel_id=:id),"
                    " (SELECT MAX(numero_facture) FROM reservation WHERE hotel_id=:id)) + 1 "
                    "FROM compteur_facture WHERE hotel_id=:id"
                ),
                {"id": hotel_id},
            )
            if appliquer:
                transferer_documents(obtenir_stockage(), documents)
            else:
                conn.rollback()
    print(f"{'Import validé' if appliquer else 'Simulation réussie'} • {nom} ({slug})")
    for table in ("chambre", "client", "reservation", "sejour", "reglement", "facture", "devis"):
        print(f"{table} : {comptes[table]}")
    print(f"{len(documents)} PDF contrôlés. Prochain numéro de facture : {prochain}.")
    return hotel_uuid


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dossier", type=Path)
    parser.add_argument("--slug", required=True, help="Identifiant libre du nouvel hôtel")
    parser.add_argument("--nom", required=True)
    parser.add_argument("--admin", required=True, help="E-mail d’un super-administrateur existant")
    parser.add_argument("--appliquer", action="store_true", help="Valider la transaction et transférer les PDF")
    args = parser.parse_args()
    try:
        importer(args.dossier, args.slug, args.nom, args.admin, args.appliquer)
    except SQLAlchemyError as erreur:
        # Les paramètres SQL peuvent contenir des données personnelles et des empreintes de mots de passe.
        code = getattr(getattr(erreur, "orig", None), "sqlstate", None)
        parser.exit(1, f"Impossible de terminer l’import PostgreSQL (code {code or 'indisponible'}).\n")
    except (ValueError, sqlite3.Error, ErreurStockage, OSError) as erreur:
        parser.exit(1, f"Import interrompu : {erreur}\n")


if __name__ == "__main__":
    main()
