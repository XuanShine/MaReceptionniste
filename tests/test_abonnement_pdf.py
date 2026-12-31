from __future__ import annotations

import shutil
import subprocess
from datetime import date
from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZIP_STORED, ZipFile

import pytest

from ma_receptionniste import abonnement_pdf
from ma_receptionniste.abonnement_pdf import (
    FactureAbonnementPdf,
    LigneFactureAbonnement,
    PartieFacture,
    _construire_odt_facture_abonnement,
    _odt_content_xml,
    generer_pdf_facture_abonnement,
    nom_fichier_facture,
)
from ma_receptionniste.facturation import PdfIndisponible

_OUTILS_PDF_DISPONIBLES = bool(shutil.which("libreoffice") and shutil.which("pdfinfo") and shutil.which("pdftotext"))


def _normaliser_espaces(texte: str) -> str:
    return " ".join(texte.replace("\u202f", " ").replace("\u00a0", " ").split())


def _vendeur_complet() -> PartieFacture:
    return PartieFacture(
        denomination="Société Exemple",
        adresse="18 rue de la République\n69002 Lyon\nFrance",
        siren="812 345 678",
        numero_tva="FR42812345678",
        forme_juridique="SAS",
        capital="10 000 €",
        immatriculation="RCS Lyon 812 345 678",
        email="facturation@societe-exemple.fr",
        telephone="04 72 00 00 00",
    )


def _client_complet() -> PartieFacture:
    return PartieFacture(
        denomination="Hôtel des Essais",
        adresse="42 avenue du Littoral\n06000 Nice",
        siren="901 234 567",
        numero_tva="FR19901234567",
    )


def _facture_payee() -> FactureAbonnementPdf:
    return FactureAbonnementPdf(
        numero="AB-2026-0042",
        date_emission=date(2026, 12, 1),
        vendeur=_vendeur_complet(),
        client=_client_complet(),
        lignes=(
            LigneFactureAbonnement(
                designation="Abonnement Ma Réceptionniste — Formule Essentielle",
                detail="Période du 01/12/2026 au 31/12/2026 · 1 établissement",
                quantite=1,
                prix_unitaire_ht_centimes=7900,
                montant_ht_centimes=7900,
            ),
        ),
        montant_ht_centimes=7900,
        taux_tva_pour_mille=200,
        montant_tva_centimes=1580,
        montant_ttc_centimes=9480,
        payee_le=date(2026, 12, 1),
        mode_paiement="Carte bancaire",
    )


def _inspecter_pdf(contenu_pdf: bytes, dossier: Path, nom: str) -> tuple[int, str, str]:
    assert contenu_pdf.startswith(b"%PDF")
    fichier = dossier / nom
    fichier.write_bytes(contenu_pdf)
    info = subprocess.run(["pdfinfo", str(fichier)], check=True, capture_output=True, text=True).stdout
    pages = int(next(ligne.split(":")[1] for ligne in info.splitlines() if ligne.startswith("Pages:")))
    texte = subprocess.run(
        ["pdftotext", "-layout", str(fichier), "-"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return pages, info, texte


def test_nom_fichier_facture() -> None:
    facture = _facture_payee()
    assert nom_fichier_facture(facture) == "facture-AB-2026-0042.pdf"

    avoir = FactureAbonnementPdf(
        numero="AV-2026-0007",
        date_emission=date(2026, 12, 5),
        vendeur=_vendeur_complet(),
        client=_client_complet(),
        lignes=facture.lignes,
        montant_ht_centimes=7900,
        taux_tva_pour_mille=200,
        montant_tva_centimes=1580,
        montant_ttc_centimes=9480,
        avoir_de="AB-2026-0042",
        date_facture_origine=date(2026, 12, 1),
    )
    assert nom_fichier_facture(avoir) == "avoir-AV-2026-0007.pdf"

    facture_slash = FactureAbonnementPdf(
        numero="2026/001\x00",
        date_emission=date(2026, 12, 1),
        vendeur=_vendeur_complet(),
        client=_client_complet(),
        lignes=facture.lignes,
        montant_ht_centimes=7900,
        taux_tva_pour_mille=200,
        montant_tva_centimes=1580,
        montant_ttc_centimes=9480,
    )
    assert nom_fichier_facture(facture_slash) == "facture-2026-001.pdf"


def test_odt_archive_et_champs_facultatifs_vides_non_affiches(tmp_path: Path) -> None:
    facture = FactureAbonnementPdf(
        numero="AB-2026-0001",
        date_emission=date(2026, 11, 15),
        vendeur=PartieFacture(
            denomination="Plateforme Minimaliste",
            adresse="1 rue Principale\n75001 Paris",
        ),
        client=PartieFacture(
            denomination="Petit Hôtel",
            adresse="5 place de la Gare\n33000 Bordeaux",
        ),
        lignes=(
            LigneFactureAbonnement(
                designation="Abonnement mensuel",
                detail="",
                quantite=1,
                prix_unitaire_ht_centimes=4900,
                montant_ht_centimes=4900,
            ),
        ),
        montant_ht_centimes=4900,
        taux_tva_pour_mille=200,
        montant_tva_centimes=980,
        montant_ttc_centimes=5880,
        payee_le=None,
        test=False,
    )

    odt = _construire_odt_facture_abonnement(facture, tmp_path / "minimal.odt")
    textes: list[str] = []
    with ZipFile(odt) as archive:
        assert archive.testzip() is None
        assert archive.namelist()[0] == "mimetype"
        assert archive.getinfo("mimetype").compress_type == ZIP_STORED
        assert archive.read("mimetype") == b"application/vnd.oasis.opendocument.text"
        for nom in ("content.xml", "styles.xml", "meta.xml", "META-INF/manifest.xml"):
            racine = ElementTree.fromstring(archive.read(nom))
            if nom in ("content.xml", "styles.xml"):
                textes.append(" ".join(racine.itertext()))

    texte = _normaliser_espaces("\n".join(textes))
    assert "Plateforme Minimaliste" in texte
    assert "Petit Hôtel" in texte
    assert "Nature de l'opération : prestation de services" in texte
    assert "Pas d'escompte pour paiement anticipé." in texte
    assert "indemnité forfaitaire de 40 € pour frais de recouvrement." in texte
    for interdit in (
        "SIREN",
        "N° TVA",
        "E-mail",
        "Tél.",
        "Capital",
        "au capital de",
        "DOCUMENT DE TEST",
        "Avoir sur la facture",
        "Payée le",
        "Remboursé",
    ):
        assert interdit not in texte


def test_odt_taux_tva_55_et_echappement_xml() -> None:
    facture = FactureAbonnementPdf(
        numero="AB-2026-0055",
        date_emission=date(2026, 12, 2),
        vendeur=PartieFacture(
            denomination="Société <Alpha & Bêta>\x00\x07",
            adresse="10 rue de l'Été & Co\x1f\x7f\n69001 Lyon",
        ),
        client=PartieFacture(
            denomination="Hôtel <Soleil & Mer> 🏨",
            adresse="3 quai des Brumes\n29200 Brest",
        ),
        lignes=(
            LigneFactureAbonnement(
                designation="Prestation <Spéciale> & support",
                detail="Détail avec accents éàù & <balise>\x0b",
                quantite=2,
                prix_unitaire_ht_centimes=5000,
                montant_ht_centimes=10000,
            ),
        ),
        montant_ht_centimes=10000,
        taux_tva_pour_mille=55,
        montant_tva_centimes=550,
        montant_ttc_centimes=10550,
    )

    xml_str = _odt_content_xml(facture)
    racine = ElementTree.fromstring(xml_str.encode("utf-8"))
    texte = _normaliser_espaces(" ".join(racine.itertext()))
    assert "TVA (5,5 %)" in texte
    assert "Société <Alpha & Bêta>" in texte
    assert "Hôtel <Soleil & Mer> 🏨" in texte
    assert "Prestation <Spéciale> & support" in texte
    assert "Détail avec accents éàù & <balise>" in texte
    for controle in ("\x00", "\x07", "\x0b", "\x1f", "\x7f"):
        assert controle not in xml_str


def test_echec_conversion_leve_pdf_indisponible(monkeypatch: pytest.MonkeyPatch) -> None:
    facture = _facture_payee()
    monkeypatch.setattr("shutil.which", lambda _: None)
    with pytest.raises(PdfIndisponible):
        generer_pdf_facture_abonnement(facture)

    def _convertir_en_erreur(*_args, **_kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(abonnement_pdf, "convertir_pdf", _convertir_en_erreur)
    with pytest.raises(PdfIndisponible):
        generer_pdf_facture_abonnement(facture)


@pytest.mark.skipif(not _OUTILS_PDF_DISPONIBLES, reason="LibreOffice et Poppler requis pour vérifier le PDF réel")
def test_pdf_facture_payee(tmp_path: Path) -> None:
    pdf_bytes = generer_pdf_facture_abonnement(_facture_payee())
    pages, info, texte_brut = _inspecter_pdf(pdf_bytes, tmp_path, "facture.pdf")
    texte = _normaliser_espaces(texte_brut)

    assert "(A4)" in info
    assert pages == 1
    for attendu in (
        "Société Exemple",
        "SAS au capital de 10 000 €",
        "18 rue de la République",
        "69002 Lyon",
        "SIREN : 812 345 678",
        "RCS Lyon 812 345 678",
        "N° TVA : FR42812345678",
        "E-mail : facturation@societe-exemple.fr",
        "Tél. : 04 72 00 00 00",
        "Facture",
        "N° AB-2026-0042",
        "Date d'émission : 01/12/2026",
        "Hôtel des Essais",
        "42 avenue du Littoral",
        "06000 Nice",
        "SIREN : 901 234 567",
        "N° TVA : FR19901234567",
        "Nature de l'opération : prestation de services",
        "Abonnement Ma Réceptionniste — Formule Essentielle",
        "Période du 01/12/2026 au 31/12/2026",
        "Total HT",
        "79,00 €",
        "TVA (20 %)",
        "15,80 €",
        "Total TTC",
        "94,80 €",
        "Payée le 01/12/2026 par carte bancaire. Reste à payer : 0,00 €",
        "Pas d'escompte pour paiement anticipé.",
        "Banque centrale européenne majoré de 10 points",
        "indemnité forfaitaire de 40 € pour frais de recouvrement.",
    ):
        assert attendu in texte
    assert "DOCUMENT DE TEST" not in texte


@pytest.mark.skipif(not _OUTILS_PDF_DISPONIBLES, reason="LibreOffice et Poppler requis pour vérifier le PDF réel")
def test_pdf_avoir_et_bandeau_test(tmp_path: Path) -> None:
    avoir = FactureAbonnementPdf(
        numero="AV-2026-0007",
        date_emission=date(2026, 12, 5),
        vendeur=_vendeur_complet(),
        client=_client_complet(),
        lignes=(
            LigneFactureAbonnement(
                designation="Abonnement Ma Réceptionniste — Formule Essentielle",
                detail="Remboursement période du 01/12/2026 au 31/12/2026",
                quantite=1,
                prix_unitaire_ht_centimes=7900,
                montant_ht_centimes=7900,
            ),
        ),
        montant_ht_centimes=7900,
        taux_tva_pour_mille=200,
        montant_tva_centimes=1580,
        montant_ttc_centimes=9480,
        avoir_de="AB-2026-0042",
        date_facture_origine=date(2026, 12, 1),
        test=True,
    )
    pdf_bytes = generer_pdf_facture_abonnement(avoir)
    pages, info, texte_brut = _inspecter_pdf(pdf_bytes, tmp_path, "avoir.pdf")
    texte = _normaliser_espaces(texte_brut)

    assert "(A4)" in info
    assert pages == 1
    for attendu in (
        "DOCUMENT DE TEST — SANS VALEUR COMPTABLE",
        "Avoir",
        "N° AV-2026-0007",
        "Date d'émission : 05/12/2026",
        "Avoir sur la facture n° AB-2026-0042 du 01/12/2026",
        "-79,00 €",
        "-15,80 €",
        "-94,80 €",
        "Remboursé sur la carte bancaire utilisée pour le paiement.",
    ):
        assert attendu in texte
    assert "Payée le" not in texte


@pytest.mark.skipif(not _OUTILS_PDF_DISPONIBLES, reason="LibreOffice et Poppler requis pour vérifier le PDF réel")
def test_pdf_valeurs_hostiles_longues_et_taux_55_une_page(tmp_path: Path) -> None:
    nom_vendeur = (
        "Société Générale d'Hôtellerie & Tourisme <Été> 🏨 — "
        "Plateforme Numérique des Établissements Indépendants de France et d'Outre-Mer"
    )
    adresse_vendeur = (
        "Bâtiment A & B <Entrée Sud> — 1234 avenue très longue des Champs-Élysées "
        "et de la Concorde Internationale, Escalier 4 🌟\n75008 Paris — Cedex 08\x00\x07"
    )
    nom_client = (
        "Grand Hôtel & Résidence <Les Étoiles d'Azur> 🛎️ — "
        "Établissement Hôtelier Indépendant de la Côte d'Émeraude et de Bretagne Nord"
    )
    adresse_client = (
        "999 promenade panoramique du Bord de Mer & des Falaises d'Albâtre "
        "<Résidence Belle-Vue>, Boîte Postale 42 🌊\n35400 Saint-Malo\x1f"
    )
    assert len(nom_vendeur) >= 120
    assert len(adresse_vendeur) >= 120
    assert len(nom_client) >= 120
    assert len(adresse_client) >= 120

    facture = FactureAbonnementPdf(
        numero="AB-2026-0099",
        date_emission=date(2026, 12, 10),
        vendeur=PartieFacture(
            denomination=nom_vendeur,
            adresse=adresse_vendeur,
            siren="812 345 678",
            numero_tva="FR42812345678",
            forme_juridique="SAS",
            capital="10 000 €",
            immatriculation="RCS Paris 812 345 678",
            email="contact@societe-exemple.fr",
            telephone="01 40 00 00 00",
        ),
        client=PartieFacture(
            denomination=nom_client,
            adresse=adresse_client,
            siren="901 234 567",
            numero_tva="FR19901234567",
        ),
        lignes=(
            LigneFactureAbonnement(
                designation="Abonnement Premium & Synchronisation <Multi-Canaux> 🏨",
                detail="Période du 10/12/2026 au 09/01/2027 — Option <API & Exports> + support prioritaire",
                quantite=1,
                prix_unitaire_ht_centimes=12500,
                montant_ht_centimes=12500,
            ),
        ),
        montant_ht_centimes=12500,
        taux_tva_pour_mille=55,
        montant_tva_centimes=688,
        montant_ttc_centimes=13188,
        payee_le=date(2026, 12, 10),
        test=True,
    )

    pdf_bytes = generer_pdf_facture_abonnement(facture)
    pages, info, texte_brut = _inspecter_pdf(pdf_bytes, tmp_path, "hostile.pdf")
    texte = _normaliser_espaces(texte_brut)

    assert "(A4)" in info
    assert pages == 1
    assert "TVA (5,5 %)" in texte
    assert "131,88 €" in texte
    assert "<Été>" in texte
    assert "<Les Étoiles d'Azur>" in texte
    assert "<API & Exports>" in texte
    assert "DOCUMENT DE TEST — SANS VALEUR COMPTABLE" in texte
    for controle in ("\x00", "\x07", "\x1f"):
        assert controle not in texte_brut
