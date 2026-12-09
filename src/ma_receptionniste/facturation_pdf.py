"""Production des aperçus et archivage des PDF de devis et de facture."""

import fcntl
import hashlib
import json
import os
import tempfile
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path, PurePosixPath
from typing import Final
from urllib.parse import unquote
from uuid import uuid4
from xml.etree.ElementTree import Element, ParseError
from zipfile import BadZipFile, ZipFile

from defusedxml.common import DefusedXmlException
from defusedxml.ElementTree import fromstring

from ma_receptionniste.db import get_session
from ma_receptionniste.facturation import ApercuFacture, PdfIndisponible, lire_facture, preparer_devis
from ma_receptionniste.facturation_odt import (
    ContexteFactureODT,
    chemin_modele,
    contexte_apercu,
    contexte_devis,
    contexte_facture,
    convertir_pdf,
    rendre_odt,
)
from ma_receptionniste.models import (
    Devis as DevisTable,
)
from ma_receptionniste.models import Facture as FactureTable
from ma_receptionniste.models import TypeDocument, TypeFacture

TYPE_MIME_ODT = "application/vnd.oasis.opendocument.text"
TAILLE_MAX_MODELE_ODT = 5 * 1024 * 1024
_XML_ODT = {"content.xml", "styles.xml", "meta.xml", "settings.xml", "META-INF/manifest.xml", "manifest.rdf"}
_LIEN_ODT = "{http://www.w3.org/1999/xlink}href"
_LIEN_TEXTE_ODT = "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}a"
_SCRIPT_ODT = "{urn:oasis:names:tc:opendocument:xmlns:script:1.0}"
_ENTETES_IMAGES: Final = {".png": b"\x89PNG\r\n\x1a\n", ".jpg": b"\xff\xd8\xff", ".jpeg": b"\xff\xd8\xff"}


def dossier_factures() -> Path:
    chemin = Path(os.environ.get("FACTURES_DIR", "data/factures"))
    chemin.mkdir(parents=True, exist_ok=True)
    return chemin


def modele_odt_origine(document: TypeDocument) -> Path:
    return chemin_modele(f"{document.name}_hotel.odt")


def _modele_odt_personnalise(document: TypeDocument) -> Path:
    return dossier_factures() / "modeles" / modele_odt_origine(document).name


def modele_odt_actif(document: TypeDocument) -> Path:
    personnalise = _modele_odt_personnalise(document)
    return personnalise if personnalise.is_file() else modele_odt_origine(document)


def enregistrer_modele_odt(document: TypeDocument, contenu: bytes) -> None:
    origine = modele_odt_origine(document)
    _verifier_archive_odt(contenu, origine)
    contexte: ContexteFactureODT = json.loads(chemin_modele("exemple_contexte.json").read_text(encoding="utf-8"))
    contexte["reglements"] = [{"date": "16/11/2026", "libelle": "Carte bancaire", "montant": "50,00 €"}]
    contexte["mentions"] = ["Mention de facturation"]
    contexte["chambres"][0]["remise"] = "Remise 5,00 €"
    contexte["client"]["complements"] = "Référence de commande"
    contexte["facture"]["remplacement"] = "Exemple de facture de remplacement"
    contexte["conditions"]["penalites"] = "Exemple de pénalités"
    contexte["conditions"]["mention_tva"] = "Exemple de mention de TVA"

    cible = _modele_odt_personnalise(document)
    cible.parent.mkdir(parents=True, exist_ok=True)
    # Le fichier est testé à part, puis publié par renommage sur le même volume.
    with tempfile.TemporaryDirectory(dir=cible.parent) as dossier:
        candidat = Path(dossier) / cible.name
        candidat.write_bytes(contenu)
        _rendre_pdf(contexte, "test-modele", candidat, reference=origine)
        if contenu == origine.read_bytes():
            cible.unlink(missing_ok=True)
        else:
            candidat.replace(cible)


def _verifier_archive_odt(contenu: bytes, origine: Path) -> None:
    if len(contenu) > TAILLE_MAX_MODELE_ODT:
        raise PdfIndisponible("Le fichier ODT doit faire 5 Mo maximum.")
    try:
        with ZipFile(BytesIO(contenu)) as archive:
            entrees = archive.infolist()
            noms = set(archive.namelist())
            if len(noms) != len(entrees) or sum(entree.file_size for entree in entrees) > 25 * 1024 * 1024:
                raise PdfIndisponible("L’archive ODT est trop volumineuse ou contient des fichiers en double.")
            if archive.read("mimetype") != TYPE_MIME_ODT.encode():
                raise PdfIndisponible("Enregistrez le modèle au format LibreOffice Writer (.odt).")
            with ZipFile(origine) as modele:
                svg_origine = {modele.read(nom) for nom in modele.namelist() if nom.endswith(".svg")}
            for nom in noms - {"mimetype"}:
                chemin = PurePosixPath(nom)
                if not chemin.parts or chemin.is_absolute() or ".." in chemin.parts or "\\" in nom:
                    raise PdfIndisponible("Le modèle contient un chemin de fichier invalide.")
                repertoire = chemin.parts[0]
                entete = _ENTETES_IMAGES.get(chemin.suffix.lower())
                if nom in _XML_ODT:
                    _verifier_xml_odt(fromstring(archive.read(nom), forbid_dtd=True), noms)
                elif repertoire in {"Pictures", "Thumbnails"} and entete is not None:
                    with archive.open(nom) as image:
                        if image.read(len(entete)) != entete:
                            raise PdfIndisponible("Une image du modèle n’est pas un fichier PNG ou JPEG valide.")
                elif repertoire == "Pictures" and chemin.suffix == ".svg" and archive.read(nom) in svg_origine:
                    continue
                elif repertoire in {"Configurations2", "Pictures", "Thumbnails"} and nom.endswith("/"):
                    continue
                else:
                    raise PdfIndisponible(
                        "Le modèle contient un élément non pris en charge. Ajoutez vos images au format PNG ou JPEG."
                    )
    except (BadZipFile, KeyError, ParseError, DefusedXmlException, RuntimeError, NotImplementedError) as erreur:
        raise PdfIndisponible("Ce fichier n’est pas un document LibreOffice Writer (.odt) valide.") from erreur


def _verifier_xml_odt(racine: Element, fichiers: set[str]) -> None:
    for element in racine.iter():
        if element.tag.startswith(_SCRIPT_ODT):
            raise PdfIndisponible("Le modèle doit être enregistré sans macros.")
        if "{http://www.w3.org/XML/1998/namespace}base" in element.attrib:
            raise PdfIndisponible("Le modèle doit utiliser des images intégrées au document.")
        lien = unquote(element.get(_LIEN_ODT, ""))
        if not lien or lien.startswith("#") or lien.removeprefix("./") in fichiers:
            continue
        if element.tag == _LIEN_TEXTE_ODT and lien.startswith(("https://", "http://", "mailto:")):
            continue
        raise PdfIndisponible("Le modèle doit utiliser des images intégrées au document.")


def generer_pdf_apercu(apercu: ApercuFacture) -> bytes:
    """PDF provisoire en mémoire. Aucun fichier d'archive, aucun numéro."""
    return _rendre_pdf_document(TypeDocument.facture, contexte_apercu(apercu), "apercu")


def archiver_devis(sejour_id: int) -> DevisTable:
    devis = preparer_devis(sejour_id)
    nom = f"devis-{devis.numero}"
    archive = DevisTable(
        reservation_id=sejour_id,
        numero=devis.numero,
        date_emission=devis.date_emission,
        destinataire_nom=devis.destinataire.nom,
        total_a_payer_centimes=devis.totaux.total_a_payer_centimes,
        pdf=_rendre_pdf_document(TypeDocument.devis, contexte_devis(devis), nom),
    )
    with get_session() as session:
        session.add(archive)
        session.commit()
        session.refresh(archive)
    return archive


def lire_devis(devis_id: int) -> DevisTable | None:
    with get_session() as session:
        return session.get(DevisTable, devis_id)


def _rendre_pdf_document(document: TypeDocument, contexte: ContexteFactureODT, nom: str) -> bytes:
    origine = modele_odt_origine(document)
    try:
        contenu = _modele_odt_personnalise(document).read_bytes()
    except FileNotFoundError:
        return _rendre_pdf(contexte, nom, origine)
    with tempfile.TemporaryDirectory() as dossier:
        modele = Path(dossier) / origine.name
        modele.write_bytes(contenu)
        return _rendre_pdf(contexte, nom, modele, reference=origine)


def _rendre_pdf(contexte: ContexteFactureODT, nom: str, modele: Path, *, reference: Path | None = None) -> bytes:
    with tempfile.TemporaryDirectory(prefix=f"{nom}-") as dossier:
        racine = Path(dossier)
        odt = rendre_odt(contexte, racine / f"{nom}.odt", modele, reference=reference)
        return convertir_pdf(odt, racine).read_bytes()


def generer_pdf(facture_id: int) -> Path:
    """Sert l'archive. La première écriture est verrouillée. Une archive connue manquante n'est pas réécrite."""
    with _verrou_facture(facture_id):
        facture = lire_facture(facture_id)
        if facture is None:
            raise PdfIndisponible("Facture introuvable")
        type_document = TypeDocument.avoir if facture.type_facture is TypeFacture.avoir else TypeDocument.facture
        prefixe = "avoir" if type_document is TypeDocument.avoir else "facture"
        chemin = dossier_factures() / f"{prefixe}-{facture.numero}.pdf"
        if chemin.is_file():
            return _verifier_archive(facture_id, facture.pdf_empreinte, chemin)
        if facture.pdf_empreinte:
            raise PdfIndisponible(f"L'archive {chemin.name} est absente. Restaurez ce fichier avant de le régénérer.")
        return _produire(facture_id, facture, chemin, type_document)


def _produire(facture_id: int, facture, chemin: Path, type_document: TypeDocument = TypeDocument.facture) -> Path:
    data = _rendre_pdf_document(type_document, contexte_facture(facture), chemin.stem)
    temporaire = chemin.with_name(f".{chemin.stem}.{uuid4().hex}.pdf")
    temporaire.write_bytes(data)
    os.replace(temporaire, chemin)
    _noter_pdf(facture_id, chemin, hashlib.sha256(data).hexdigest())
    return chemin


def _verifier_archive(facture_id: int, empreinte_connue: str | None, chemin: Path) -> Path:
    empreinte = hashlib.sha256(chemin.read_bytes()).hexdigest()
    if empreinte_connue and empreinte != empreinte_connue:
        raise PdfIndisponible("Le PDF archivé a été modifié")
    if not empreinte_connue:
        _noter_pdf(facture_id, chemin, empreinte)
    return chemin


@contextmanager
def _verrou_facture(facture_id: int):
    verrou = dossier_factures() / f"facture-{facture_id}.lock"
    with verrou.open("a") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _noter_pdf(facture_id: int, chemin: Path, empreinte: str) -> None:
    with get_session() as session:
        facture = session.get(FactureTable, facture_id)
        if facture is None:
            raise PdfIndisponible("Facture introuvable")
        facture.pdf_chemin = chemin.name
        facture.pdf_empreinte = empreinte
        session.add(facture)
        session.commit()
