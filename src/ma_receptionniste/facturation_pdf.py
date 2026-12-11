"""Production des aperçus et archivage des PDF de devis et de facture."""

import hashlib
import json
import tempfile
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path, PurePosixPath
from typing import Final
from urllib.parse import unquote
from uuid import uuid4
from xml.etree.ElementTree import Element, ParseError
from zipfile import BadZipFile, ZipFile

from defusedxml.common import DefusedXmlException
from defusedxml.ElementTree import fromstring
from sqlmodel import select

from ma_receptionniste.auth import hotel_courant_info
from ma_receptionniste.cache_redis import verrou_distribue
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
from ma_receptionniste.stockage import ErreurStockage, obtenir_stockage
from ma_receptionniste.tenant import exiger_hotel_id

TYPE_MIME_ODT = "application/vnd.oasis.opendocument.text"
TAILLE_MAX_MODELE_ODT = 5 * 1024 * 1024
_XML_ODT = {"content.xml", "styles.xml", "meta.xml", "settings.xml", "META-INF/manifest.xml", "manifest.rdf"}
_LIEN_ODT = "{http://www.w3.org/1999/xlink}href"
_LIEN_TEXTE_ODT = "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}a"
_SCRIPT_ODT = "{urn:oasis:names:tc:opendocument:xmlns:script:1.0}"
_ENTETES_IMAGES: Final = {".png": b"\x89PNG\r\n\x1a\n", ".jpg": b"\xff\xd8\xff", ".jpeg": b"\xff\xd8\xff"}


@dataclass(frozen=True)
class PdfArchive:
    nom: str
    contenu: bytes
    cle: str
    empreinte: str


def _prefixe_hotel() -> str:
    hotel = hotel_courant_info()
    if hotel is None:
        raise PdfIndisponible("Aucun hôtel actif.")
    return f"hotels/{hotel.uuid}"


def modele_odt_origine(document: TypeDocument) -> Path:
    return chemin_modele(f"{document.name}_hotel.odt")


def _cle_modele_personnalise(document: TypeDocument) -> str:
    return f"{_prefixe_hotel()}/modeles/{modele_odt_origine(document).name}"


def modele_odt_personnalise_existe(document: TypeDocument) -> bool:
    try:
        return obtenir_stockage().existe(_cle_modele_personnalise(document))
    except ErreurStockage:
        return False


def lire_modele_odt(document: TypeDocument, *, origine: bool = False) -> tuple[str, bytes]:
    source = modele_odt_origine(document)
    if not origine:
        try:
            personnalise = obtenir_stockage().lire(_cle_modele_personnalise(document))
            if personnalise is not None:
                return source.name, personnalise
        except ErreurStockage as erreur:
            raise PdfIndisponible("Impossible de lire le modèle ODT personnalisé.") from erreur
    return source.name, source.read_bytes()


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

    with tempfile.TemporaryDirectory(prefix="modele-odt-") as dossier:
        candidat = Path(dossier) / origine.name
        candidat.write_bytes(contenu)
        _rendre_pdf(contexte, "test-modele", candidat, reference=origine)

    cle = _cle_modele_personnalise(document)
    stockage = obtenir_stockage()
    if contenu == origine.read_bytes():
        stockage.supprimer(cle)
    else:
        stockage.ecrire(cle, contenu, content_type=TYPE_MIME_ODT)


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
    prefixe = _prefixe_hotel()
    devis = preparer_devis(sejour_id)
    devis_uuid = str(uuid4())
    nom = f"devis-{devis.numero}"
    data = _rendre_pdf_document(TypeDocument.devis, contexte_devis(devis), nom)
    cle = f"{prefixe}/devis/devis-{devis_uuid}.pdf"
    empreinte = hashlib.sha256(data).hexdigest()
    try:
        obtenir_stockage().ecrire(cle, data, content_type="application/pdf")
    except ErreurStockage as erreur:
        raise PdfIndisponible("Impossible d'archiver le PDF du devis.") from erreur

    archive = DevisTable(
        uuid=devis_uuid,
        reservation_id=sejour_id,
        numero=devis.numero,
        date_emission=devis.date_emission,
        destinataire_nom=devis.destinataire.nom,
        total_a_payer_centimes=devis.totaux.total_a_payer_centimes,
        pdf_chemin=cle,
        pdf_empreinte=empreinte,
    )
    with get_session() as session:
        session.add(archive)
        session.commit()
        session.refresh(archive)
        session.expunge(archive)
    return archive


def lire_devis(devis_id: int) -> DevisTable | None:
    with get_session() as session:
        devis = session.get(DevisTable, devis_id)
        if devis is not None:
            session.expunge(devis)
        return devis


def lire_devis_par_uuid(devis_uuid: str) -> DevisTable | None:
    with get_session() as session:
        devis = session.exec(select(DevisTable).where(DevisTable.uuid == devis_uuid)).first()
        if devis is not None:
            session.expunge(devis)
        return devis


def lire_pdf_devis(devis_ou_id: DevisTable | int) -> bytes:
    devis = lire_devis(devis_ou_id) if isinstance(devis_ou_id, int) else devis_ou_id
    if devis is None:
        raise PdfIndisponible("Devis introuvable")
    try:
        contenu = obtenir_stockage().lire(devis.pdf_chemin)
    except ErreurStockage as erreur:
        raise PdfIndisponible("Impossible de lire le PDF du devis.") from erreur
    if contenu is None:
        raise PdfIndisponible("Le PDF du devis est introuvable.")
    if hashlib.sha256(contenu).hexdigest() != devis.pdf_empreinte:
        raise PdfIndisponible("Le PDF du devis archivé a été modifié.")
    return contenu


def _rendre_pdf_document(document: TypeDocument, contexte: ContexteFactureODT, nom: str) -> bytes:
    origine = modele_odt_origine(document)
    try:
        personnalise = obtenir_stockage().lire(_cle_modele_personnalise(document))
    except ErreurStockage as erreur:
        raise PdfIndisponible("Impossible de lire le modèle ODT.") from erreur
    if personnalise is None:
        return _rendre_pdf(contexte, nom, origine)
    with tempfile.TemporaryDirectory() as dossier:
        modele = Path(dossier) / origine.name
        modele.write_bytes(personnalise)
        return _rendre_pdf(contexte, nom, modele, reference=origine)


def _rendre_pdf(contexte: ContexteFactureODT, nom: str, modele: Path, *, reference: Path | None = None) -> bytes:
    with tempfile.TemporaryDirectory(prefix=f"{nom}-") as dossier:
        racine = Path(dossier)
        odt = rendre_odt(contexte, racine / f"{nom}.odt", modele, reference=reference)
        return convertir_pdf(odt, racine).read_bytes()


def generer_pdf(facture_id: int) -> PdfArchive:
    """Sert l'archive. La première écriture est verrouillée. Une archive connue manquante n'est pas réécrite."""
    hotel_id = exiger_hotel_id()
    prefixe = _prefixe_hotel()
    with verrou_distribue(f"pdf:facture:{hotel_id}:{facture_id}"):
        facture = lire_facture(facture_id)
        if facture is None:
            raise PdfIndisponible("Facture introuvable")
        type_document = TypeDocument.avoir if facture.type_facture is TypeFacture.avoir else TypeDocument.facture
        prefixe_doc = "avoir" if type_document is TypeDocument.avoir else "facture"
        nom_fichier = f"{prefixe_doc}-{facture.numero}.pdf"
        cle = facture.pdf_chemin or f"{prefixe}/factures/{nom_fichier}"
        try:
            stockage = obtenir_stockage()
            contenu = stockage.lire(cle)
        except ErreurStockage as erreur:
            raise PdfIndisponible("Impossible d'accéder au stockage des factures.") from erreur
        if contenu is not None:
            return _verifier_archive(facture_id, facture.pdf_empreinte, nom_fichier, cle, contenu)
        if facture.pdf_empreinte:
            raise PdfIndisponible(
                f"L'archive {nom_fichier} est absente. Restaurez ce fichier avant de le régénérer."
            )
        return _produire(facture_id, facture, nom_fichier, cle, type_document)


def _produire(
    facture_id: int,
    facture,
    nom_fichier: str,
    cle: str,
    type_document: TypeDocument = TypeDocument.facture,
) -> PdfArchive:
    prefixe_doc = "avoir" if type_document is TypeDocument.avoir else "facture"
    data = _rendre_pdf_document(type_document, contexte_facture(facture), f"{prefixe_doc}-{facture.numero}")
    empreinte = hashlib.sha256(data).hexdigest()
    try:
        obtenir_stockage().ecrire(cle, data, content_type="application/pdf")
    except ErreurStockage as erreur:
        raise PdfIndisponible("Impossible d'enregistrer le PDF de la facture.") from erreur
    _noter_pdf(facture_id, cle, empreinte)
    return PdfArchive(nom=nom_fichier, contenu=data, cle=cle, empreinte=empreinte)


def _verifier_archive(
    facture_id: int,
    empreinte_connue: str | None,
    nom_fichier: str,
    cle: str,
    contenu: bytes,
) -> PdfArchive:
    empreinte = hashlib.sha256(contenu).hexdigest()
    if empreinte_connue and empreinte != empreinte_connue:
        raise PdfIndisponible("Le PDF archivé a été modifié")
    if not empreinte_connue:
        _noter_pdf(facture_id, cle, empreinte)
    return PdfArchive(nom=nom_fichier, contenu=contenu, cle=cle, empreinte=empreinte)


def _noter_pdf(facture_id: int, cle: str, empreinte: str) -> None:
    with get_session() as session:
        facture = session.get(FactureTable, facture_id)
        if facture is None:
            raise PdfIndisponible("Facture introuvable")
        facture.pdf_chemin = cle
        facture.pdf_empreinte = empreinte
        session.add(facture)
        session.commit()
