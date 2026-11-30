"""Production des aperçus et archivage des PDF de devis et de facture."""

import fcntl
import hashlib
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from sqlmodel import select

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


def dossier_factures() -> Path:
    chemin = Path(os.environ.get("FACTURES_DIR", "data/factures"))
    chemin.mkdir(parents=True, exist_ok=True)
    return chemin


def generer_pdf_apercu(apercu: ApercuFacture) -> bytes:
    """PDF provisoire en mémoire. Aucun fichier d'archive, aucun numéro."""
    return _rendre_pdf(contexte_apercu(apercu), "apercu")


def generer_pdf_devis(sejour_id: int) -> tuple[str, bytes]:
    devis = preparer_devis(sejour_id)
    nom = f"devis-{devis.numero}"
    pdf = _rendre_pdf(contexte_devis(devis), nom, chemin_modele("devis_hotel.odt"))
    with get_session() as session:
        session.add(
            DevisTable(
                reservation_id=sejour_id,
                numero=devis.numero,
                date_emission=devis.date_emission,
                destinataire_nom=devis.destinataire.nom,
                total_a_payer_centimes=devis.totaux.total_a_payer_centimes,
                pdf=pdf,
            )
        )
        session.commit()
    return f"{nom}.pdf", pdf


def lire_pdf_devis(devis_id: int) -> tuple[str, bytes] | None:
    with get_session() as session:
        devis = session.exec(select(DevisTable.numero, DevisTable.pdf).where(DevisTable.id == devis_id)).first()
        if devis is None:
            return None
        return f"devis-{devis.numero}.pdf", devis.pdf


def _rendre_pdf(contexte: ContexteFactureODT, nom: str, modele: Path | None = None) -> bytes:
    with tempfile.TemporaryDirectory(prefix=f"{nom}-") as dossier:
        racine = Path(dossier)
        odt = rendre_odt(contexte, racine / f"{nom}.odt", modele)
        return convertir_pdf(odt, racine).read_bytes()


def generer_pdf(facture_id: int) -> Path:
    """Sert l'archive. La première écriture est verrouillée. Une archive connue manquante n'est pas réécrite."""
    with _verrou_facture(facture_id):
        facture = lire_facture(facture_id)
        if facture is None:
            raise PdfIndisponible("Facture introuvable")
        chemin = dossier_factures() / f"facture-{facture.numero}.pdf"
        if chemin.is_file():
            return _verifier_archive(facture_id, facture.pdf_empreinte, chemin)
        if facture.pdf_empreinte:
            raise PdfIndisponible(
                f"L'archive facture-{facture.numero}.pdf est absente. Restaurez ce fichier avant de le régénérer."
            )
        return _produire(facture_id, facture, chemin)


def _produire(facture_id: int, facture, chemin: Path) -> Path:
    data = _rendre_pdf(contexte_facture(facture), chemin.stem)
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
