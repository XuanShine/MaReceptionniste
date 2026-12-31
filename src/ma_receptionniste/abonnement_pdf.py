"""Génération du PDF des factures et avoirs d'abonnement (ODT XML + Gotenberg/LibreOffice)."""

from __future__ import annotations

import re
import tempfile
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from ma_receptionniste.facturation import PdfIndisponible, format_euros, libelle_taux
from ma_receptionniste.facturation_odt import convertir_pdf
from ma_receptionniste.recettes_exports import _cellule, _esc, _ligne, _p, _tableau

_XML_HEADER = '<?xml version="1.0" encoding="UTF-8"?>'
_CARACTERES_CONTROLE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ud800-\udfff]")

_NS_ODT = (
    'xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
    'xmlns:style="urn:oasis:names:tc:opendocument:xmlns:style:1.0" '
    'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
    'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" '
    'xmlns:fo="urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0" '
    'xmlns:svg="urn:oasis:names:tc:opendocument:xmlns:svg-compatible:1.0" '
    'xmlns:dc="http://purl.org/dc/elements/1.1/"'
)

# Palette reprise de recettes_exports.py
_PRIMARY = "#1f4e5f"
_PRIMARY_SOFT = "#e4eef1"
_ARDOISE = "#64748b"
_ENCRE = "#1e293b"
_BORDURE = "#cbd5e1"
_FOND_ALERTE = "#f8f0e0"
_TEXTE_ALERTE = "#92400e"
_BORDURE_ALERTE = "#d97706"
_FOND_CLIENT = "#f8fafc"

_MENTIONS_FACTURE = (
    "Pas d'escompte pour paiement anticipé. En cas de retard de paiement : pénalités au taux de refinancement "
    "de la Banque centrale européenne majoré de 10 points et indemnité forfaitaire de 40 € pour frais de recouvrement."
)
_BANDEAU_TEST = "DOCUMENT DE TEST — SANS VALEUR COMPTABLE"
_NATURE_OPERATION = "Nature de l'opération : prestation de services"
_MENTION_REMBOURSEMENT_AVOIR = "Remboursé sur la carte bancaire utilisée pour le paiement."


@dataclass(frozen=True)
class PartieFacture:
    denomination: str
    adresse: str
    siren: str = ""
    numero_tva: str = ""
    forme_juridique: str = ""
    capital: str = ""
    immatriculation: str = ""
    email: str = ""
    telephone: str = ""


@dataclass(frozen=True)
class LigneFactureAbonnement:
    designation: str
    detail: str
    quantite: int
    prix_unitaire_ht_centimes: int
    montant_ht_centimes: int


@dataclass(frozen=True)
class FactureAbonnementPdf:
    numero: str
    date_emission: date
    vendeur: PartieFacture
    client: PartieFacture
    lignes: tuple[LigneFactureAbonnement, ...]
    montant_ht_centimes: int
    taux_tva_pour_mille: int
    montant_tva_centimes: int
    montant_ttc_centimes: int
    payee_le: date | None = None
    mode_paiement: str = "Carte bancaire"
    avoir_de: str | None = None
    date_facture_origine: date | None = None
    test: bool = False


def _nettoyer_texte(valeur: object) -> str:
    if valeur is None:
        return ""
    return _CARACTERES_CONTROLE.sub("", str(valeur))


def _nettoyer_ligne(valeur: object) -> str:
    return re.sub(r"[\r\n\t]+", " ", _nettoyer_texte(valeur)).strip()


def _decouper_lignes(valeur: object) -> list[str]:
    return [re.sub(r"\t+", " ", morceau).strip() for morceau in _nettoyer_texte(valeur).splitlines() if morceau.strip()]


def _est_avoir(facture: FactureAbonnementPdf) -> bool:
    return bool(_nettoyer_ligne(facture.avoir_de))


def _montant_affiche(centimes: int, est_avoir: bool) -> int:
    return -abs(centimes) if est_avoir else centimes


def _format_mode_paiement(mode: str) -> str:
    propre = _nettoyer_ligne(mode)
    if not propre:
        return ""
    if propre.isupper():
        return propre
    return propre[0].lower() + propre[1:]


def nom_fichier_facture(facture: FactureAbonnementPdf) -> str:
    """Retourne le nom de fichier PDF (« facture-<numero>.pdf » ou « avoir-<numero>.pdf »)."""
    prefixe = "avoir" if _est_avoir(facture) else "facture"
    numero = _nettoyer_ligne(facture.numero).replace("/", "-").replace("\\", "-")
    return f"{prefixe}-{numero}.pdf"


def _odt_styles_xml(pied_ligne: str) -> str:
    def paragraphe(
        nom: str,
        taille: str = "9pt",
        couleur: str = _ENCRE,
        *,
        gras: bool = False,
        italique: bool = False,
        align: str = "start",
        avant: str = "0cm",
        apres: str = "0.05cm",
        interligne: str = "120%",
        plus: str = "",
    ) -> str:
        style_italique = ' fo:font-style="italic"' if italique else ""
        return (
            f'<style:style style:name="{nom}" style:family="paragraph">'
            f'<style:paragraph-properties fo:text-align="{align}" fo:margin-top="{avant}" '
            f'fo:margin-bottom="{apres}" fo:line-height="{interligne}" {plus}/>'
            f'<style:text-properties style:font-name="Liberation Sans" fo:font-size="{taille}" '
            f'fo:color="{couleur}" fo:font-weight="{"bold" if gras else "normal"}"{style_italique}/>'
            "</style:style>"
        )

    styles = "".join(
        (
            paragraphe("Corps"),
            paragraphe("BandeauTest", "10.5pt", _TEXTE_ALERTE, gras=True, align="center", apres="0cm"),
            paragraphe("VendeurNom", "15pt", _PRIMARY, gras=True, apres="0.06cm"),
            paragraphe("VendeurMeta", "8.5pt", _ARDOISE, apres="0.06cm"),
            paragraphe("VendeurLigne", "8.5pt", _ENCRE, apres="0.03cm"),
            paragraphe("VendeurDetail", "8pt", _ARDOISE, apres="0.03cm"),
            paragraphe("TitreDoc", "19pt", _PRIMARY, gras=True, align="end", apres="0.08cm"),
            paragraphe("NumeroDoc", "10.5pt", _ENCRE, gras=True, align="end", apres="0.06cm"),
            paragraphe("DateDoc", "8.5pt", _ARDOISE, align="end", apres="0.03cm"),
            paragraphe("Etiquette", "7.5pt", _PRIMARY, gras=True, apres="0.06cm"),
            paragraphe("ClientNom", "10pt", _ENCRE, gras=True, apres="0.05cm"),
            paragraphe("ClientLigne", "8.5pt", _ENCRE, apres="0.03cm"),
            paragraphe("ClientDetail", "8pt", _ARDOISE, apres="0.02cm"),
            paragraphe("InfoGras", "9pt", _PRIMARY, gras=True, apres="0cm"),
            paragraphe(
                "NatureOperation",
                "8.5pt",
                _ARDOISE,
                avant="0.28cm",
                apres="0.14cm",
                plus='fo:keep-with-next="always"',
            ),
            paragraphe("EnteteCol", "8pt", "#FFFFFF", gras=True, apres="0cm"),
            paragraphe("EnteteColDroite", "8pt", "#FFFFFF", gras=True, align="end", apres="0cm"),
            paragraphe("DesignationLigne", "9pt", _ENCRE, gras=True, apres="0.03cm"),
            paragraphe("DetailLigne", "7.5pt", _ARDOISE, apres="0.02cm"),
            paragraphe("Chiffre", "8.5pt", _ENCRE, align="end", apres="0cm"),
            paragraphe("TotalLibelle", "8.5pt", _ENCRE, apres="0cm"),
            paragraphe("TotalTtcLibelle", "10pt", _PRIMARY, gras=True, apres="0cm"),
            paragraphe("TotalTtcValeur", "10pt", _PRIMARY, gras=True, align="end", apres="0cm"),
            paragraphe("PaiementTexte", "8.5pt", _PRIMARY, gras=True, apres="0cm"),
            paragraphe(
                "MentionsLegales",
                "7.5pt",
                _ARDOISE,
                avant="0.42cm",
                apres="0cm",
                interligne="130%",
                plus=f'fo:border-top="0.5pt solid {_BORDURE}" fo:padding-top="0.18cm"',
            ),
            paragraphe("Pied", "7pt", _ARDOISE, align="center", apres="0.02cm"),
        )
    )
    pied_parties = []
    if pied_ligne:
        pied_parties.append(_p(pied_ligne, "Pied"))
    pied_parties.append(
        _p(
            'Page <text:page-number text:select-page="current">1</text:page-number> / '
            "<text:page-count>1</text:page-count>",
            "Pied",
            echappe=False,
        )
    )
    pied = "".join(pied_parties)
    return (
        _XML_HEADER
        + f'<office:document-styles {_NS_ODT} office:version="1.2">'
        "<office:font-face-decls>"
        '<style:font-face style:name="Liberation Sans" svg:font-family="Liberation Sans"/>'
        "</office:font-face-decls>"
        "<office:styles>"
        '<style:default-style style:family="paragraph">'
        '<style:paragraph-properties fo:orphans="2" fo:widows="2"/>'
        '<style:text-properties style:font-name="Liberation Sans" fo:font-size="9pt" fo:language="fr" fo:country="FR"/>'
        "</style:default-style>"
        + styles
        + "</office:styles>"
        "<office:automatic-styles>"
        '<style:page-layout style:name="A4">'
        '<style:page-layout-properties fo:page-width="21cm" fo:page-height="29.7cm" '
        'style:print-orientation="portrait" fo:margin-top="1.2cm" fo:margin-bottom="1.2cm" '
        'fo:margin-left="1.8cm" fo:margin-right="1.8cm" fo:background-color="#FFFFFF"/>'
        '<style:footer-style><style:header-footer-properties fo:min-height="0.75cm" '
        f'fo:margin-top="0.2cm" fo:border-top="0.5pt solid {_BORDURE}" fo:padding-top="0.10cm"/>'
        "</style:footer-style>"
        "</style:page-layout>"
        "</office:automatic-styles>"
        "<office:master-styles>"
        '<style:master-page style:name="Standard" style:page-layout-name="A4">'
        f"<style:footer>{pied}</style:footer>"
        "</style:master-page>"
        "</office:master-styles>"
        "</office:document-styles>"
    )


def _odt_auto_styles() -> str:
    largeurs = {
        "Col174": "17.4cm",
        "Col104": "10.4cm",
        "Col70": "7cm",
        "Col74": "7.4cm",
        "Col100": "10cm",
        "Col94": "9.4cm",
        "Col20": "2cm",
        "Col30": "3cm",
        "Col46": "4.6cm",
        "Col34": "3.4cm",
    }
    colonnes = "".join(
        f'<style:style style:name="{nom}" style:family="table-column">'
        f'<style:table-column-properties style:column-width="{largeur}"/></style:style>'
        for nom, largeur in largeurs.items()
    )
    tableaux = "".join(
        f'<style:style style:name="{nom}" style:family="table">'
        f'<style:table-properties style:width="17.4cm" table:align="margins" '
        f'fo:margin-top="{avant}" fo:margin-bottom="{apres}"/></style:style>'
        for nom, avant, apres in (
            ("Tableau", "0cm", "0.20cm"),
            ("TableauBandeau", "0cm", "0.30cm"),
            ("TableauEntete", "0cm", "0.32cm"),
            ("TableauClient", "0cm", "0.24cm"),
            ("TableauLignes", "0cm", "0.18cm"),
            ("TableauTotaux", "0cm", "0.30cm"),
            ("TableauPaiement", "0cm", "0.10cm"),
        )
    )
    cellules_specs = (
        ("Cellule", "transparent", "none", "none", "none", "none", "0.04cm", "0.04cm", "0.06cm", "top"),
        (
            "BandeauTestCell",
            _FOND_ALERTE,
            f"1pt solid {_BORDURE_ALERTE}",
            f"1pt solid {_BORDURE_ALERTE}",
            f"1pt solid {_BORDURE_ALERTE}",
            f"1pt solid {_BORDURE_ALERTE}",
            "0.18cm",
            "0.18cm",
            "0.24cm",
            "middle",
        ),
        (
            "EnteteDocCell",
            "transparent",
            "none",
            f"1pt solid {_PRIMARY}",
            "none",
            "none",
            "0.02cm",
            "0.18cm",
            "0.06cm",
            "top",
        ),
        (
            "ClientCarte",
            _FOND_CLIENT,
            f"0.5pt solid {_BORDURE}",
            f"0.5pt solid {_BORDURE}",
            f"2pt solid {_PRIMARY}",
            f"0.5pt solid {_BORDURE}",
            "0.18cm",
            "0.18cm",
            "0.24cm",
            "top",
        ),
        (
            "EncadreAvoir",
            _PRIMARY_SOFT,
            f"0.5pt solid {_BORDURE}",
            f"0.5pt solid {_BORDURE}",
            f"2pt solid {_PRIMARY}",
            f"0.5pt solid {_BORDURE}",
            "0.13cm",
            "0.13cm",
            "0.20cm",
            "middle",
        ),
        ("Entete", _PRIMARY, "none", "none", "none", "none", "0.12cm", "0.12cm", "0.14cm", "middle"),
        (
            "Donnee",
            "transparent",
            "none",
            f"0.4pt solid {_BORDURE}",
            "none",
            "none",
            "0.14cm",
            "0.14cm",
            "0.14cm",
            "top",
        ),
        (
            "TotalDonnee",
            "transparent",
            "none",
            f"0.4pt solid {_BORDURE}",
            "none",
            "none",
            "0.10cm",
            "0.10cm",
            "0.14cm",
            "middle",
        ),
        (
            "TotalCell",
            _PRIMARY_SOFT,
            f"0.75pt solid {_PRIMARY}",
            f"0.75pt solid {_PRIMARY}",
            "none",
            "none",
            "0.13cm",
            "0.13cm",
            "0.14cm",
            "middle",
        ),
        (
            "PaiementCell",
            _PRIMARY_SOFT,
            f"0.5pt solid {_BORDURE}",
            f"0.5pt solid {_BORDURE}",
            f"2pt solid {_PRIMARY}",
            f"0.5pt solid {_BORDURE}",
            "0.14cm",
            "0.14cm",
            "0.22cm",
            "middle",
        ),
    )
    cellules = "".join(
        f'<style:style style:name="{nom}" style:family="table-cell">'
        f'<style:table-cell-properties fo:padding-top="{pad_haut}" fo:padding-bottom="{pad_bas}" '
        f'fo:padding-left="{pad_h}" fo:padding-right="{pad_h}" fo:background-color="{fond}" '
        f'fo:border-top="{b_haut}" fo:border-bottom="{b_bas}" '
        f'fo:border-left="{b_gauche}" fo:border-right="{b_droite}" '
        f'style:vertical-align="{valign}"/></style:style>'
        for nom, fond, b_haut, b_bas, b_gauche, b_droite, pad_haut, pad_bas, pad_h, valign in cellules_specs
    )
    return (
        tableaux
        + '<style:style style:name="Ligne" style:family="table-row">'
        '<style:table-row-properties fo:keep-together="always"/></style:style>'
        + colonnes
        + cellules
    )


def _bloc_vendeur(vendeur: PartieFacture) -> str:
    paragraphes: list[str] = []
    denomination = _nettoyer_ligne(vendeur.denomination)
    if denomination:
        paragraphes.append(_p(denomination, "VendeurNom"))

    forme = _nettoyer_ligne(vendeur.forme_juridique)
    capital = _nettoyer_ligne(vendeur.capital)
    if forme and capital:
        paragraphes.append(_p(f"{forme} au capital de {capital}", "VendeurMeta"))
    elif forme:
        paragraphes.append(_p(forme, "VendeurMeta"))
    elif capital:
        paragraphes.append(_p(f"Capital : {capital}", "VendeurMeta"))

    for morceau in _decouper_lignes(vendeur.adresse):
        paragraphes.append(_p(morceau, "VendeurLigne"))

    siren = _nettoyer_ligne(vendeur.siren)
    if siren:
        paragraphes.append(_p(f"SIREN : {siren}", "VendeurDetail"))

    immatriculation = _nettoyer_ligne(vendeur.immatriculation)
    if immatriculation:
        paragraphes.append(_p(immatriculation, "VendeurDetail"))

    numero_tva = _nettoyer_ligne(vendeur.numero_tva)
    if numero_tva:
        paragraphes.append(_p(f"N° TVA : {numero_tva}", "VendeurDetail"))

    email = _nettoyer_ligne(vendeur.email)
    if email:
        paragraphes.append(_p(f"E-mail : {email}", "VendeurDetail"))

    telephone = _nettoyer_ligne(vendeur.telephone)
    if telephone:
        paragraphes.append(_p(f"Tél. : {telephone}", "VendeurDetail"))

    return "".join(paragraphes) or _p("", "VendeurLigne")


def _bloc_client(client: PartieFacture) -> str:
    paragraphes = [_p("CLIENT", "Etiquette")]
    denomination = _nettoyer_ligne(client.denomination)
    if denomination:
        paragraphes.append(_p(denomination, "ClientNom"))

    for morceau in _decouper_lignes(client.adresse):
        paragraphes.append(_p(morceau, "ClientLigne"))

    siren = _nettoyer_ligne(client.siren)
    if siren:
        paragraphes.append(_p(f"SIREN : {siren}", "ClientDetail"))

    numero_tva = _nettoyer_ligne(client.numero_tva)
    if numero_tva:
        paragraphes.append(_p(f"N° TVA : {numero_tva}", "ClientDetail"))

    return "".join(paragraphes)


def _texte_reference_avoir(facture: FactureAbonnementPdf) -> str:
    avoir_de = _nettoyer_ligne(facture.avoir_de)
    if facture.date_facture_origine is not None:
        return f"Avoir sur la facture n° {avoir_de} du {facture.date_facture_origine:%d/%m/%Y}"
    return f"Avoir sur la facture n° {avoir_de}"


def _texte_paiement(facture: FactureAbonnementPdf, est_avoir: bool) -> str:
    if est_avoir:
        return _MENTION_REMBOURSEMENT_AVOIR
    if facture.payee_le is None:
        return ""
    mode = _format_mode_paiement(facture.mode_paiement)
    if mode:
        return f"Payée le {facture.payee_le:%d/%m/%Y} par {mode}. Reste à payer : {format_euros(0)}"
    return f"Payée le {facture.payee_le:%d/%m/%Y}. Reste à payer : {format_euros(0)}"


def _odt_content_xml(facture: FactureAbonnementPdf) -> str:
    est_avoir = _est_avoir(facture)
    titre_doc = "Avoir" if est_avoir else "Facture"
    numero = _nettoyer_ligne(facture.numero)

    sections: list[str] = []

    if facture.test:
        sections.append(
            _tableau(
                "BandeauTest",
                ("Col174",),
                _ligne(_cellule(_p(_BANDEAU_TEST, "BandeauTest"), "BandeauTestCell")),
                style_tableau="TableauBandeau",
            )
        )

    bloc_droite = (
        _p(titre_doc, "TitreDoc")
        + _p(f"N° {numero}", "NumeroDoc")
        + _p(f"Date d'émission : {facture.date_emission:%d/%m/%Y}", "DateDoc")
    )
    sections.append(
        _tableau(
            "EnTete",
            ("Col104", "Col70"),
            _ligne(
                _cellule(_bloc_vendeur(facture.vendeur), "EnteteDocCell"),
                _cellule(bloc_droite, "EnteteDocCell"),
            ),
            style_tableau="TableauEntete",
        )
    )

    sections.append(
        _tableau(
            "BlocClient",
            ("Col74", "Col100"),
            _ligne(_cellule(_p("", "Corps"), "Cellule"), _cellule(_bloc_client(facture.client), "ClientCarte")),
            style_tableau="TableauClient",
        )
    )

    if est_avoir:
        sections.append(
            _tableau(
                "ReferenceAvoir",
                ("Col174",),
                _ligne(_cellule(_p(_texte_reference_avoir(facture), "InfoGras"), "EncadreAvoir")),
                style_tableau="Tableau",
            )
        )

    sections.append(_p(_NATURE_OPERATION, "NatureOperation"))

    entete_lignes = (
        "<table:table-header-rows>"
        + _ligne(
            _cellule(_p("Désignation", "EnteteCol"), "Entete"),
            _cellule(_p("Quantité", "EnteteColDroite"), "Entete"),
            _cellule(_p("Prix unitaire HT", "EnteteColDroite"), "Entete"),
            _cellule(_p("Montant HT", "EnteteColDroite"), "Entete"),
        )
        + "</table:table-header-rows>"
    )
    corps_lignes_items: list[str] = []
    for item in facture.lignes:
        designation_parts = [_p(_nettoyer_ligne(item.designation), "DesignationLigne")]
        for morceau in _decouper_lignes(item.detail):
            designation_parts.append(_p(morceau, "DetailLigne"))
        pu_ht = _montant_affiche(item.prix_unitaire_ht_centimes, est_avoir)
        mt_ht = _montant_affiche(item.montant_ht_centimes, est_avoir)
        corps_lignes_items.append(
            _ligne(
                _cellule("".join(designation_parts), "Donnee"),
                _cellule(_p(str(item.quantite), "Chiffre"), "Donnee"),
                _cellule(_p(format_euros(pu_ht), "Chiffre"), "Donnee"),
                _cellule(_p(format_euros(mt_ht), "Chiffre"), "Donnee"),
            )
        )
    sections.append(
        _tableau(
            "LignesFacture",
            ("Col94", "Col20", "Col30", "Col30"),
            entete_lignes + "".join(corps_lignes_items),
            style_tableau="TableauLignes",
        )
    )

    total_ht = _montant_affiche(facture.montant_ht_centimes, est_avoir)
    total_tva = _montant_affiche(facture.montant_tva_centimes, est_avoir)
    total_ttc = _montant_affiche(facture.montant_ttc_centimes, est_avoir)
    libelle_tva = f"TVA ({libelle_taux(facture.taux_tva_pour_mille)})"
    corps_totaux = (
        _ligne(
            _cellule(_p("", "Corps"), "Cellule"),
            _cellule(_p("Total HT", "TotalLibelle"), "TotalDonnee"),
            _cellule(_p(format_euros(total_ht), "Chiffre"), "TotalDonnee"),
        )
        + _ligne(
            _cellule(_p("", "Corps"), "Cellule"),
            _cellule(_p(libelle_tva, "TotalLibelle"), "TotalDonnee"),
            _cellule(_p(format_euros(total_tva), "Chiffre"), "TotalDonnee"),
        )
        + _ligne(
            _cellule(_p("", "Corps"), "Cellule"),
            _cellule(_p("Total TTC", "TotalTtcLibelle"), "TotalCell"),
            _cellule(_p(format_euros(total_ttc), "TotalTtcValeur"), "TotalCell"),
        )
    )
    sections.append(
        _tableau(
            "TotauxFacture",
            ("Col94", "Col46", "Col34"),
            corps_totaux,
            style_tableau="TableauTotaux",
        )
    )

    texte_paiement = _texte_paiement(facture, est_avoir)
    if texte_paiement:
        sections.append(
            _tableau(
                "StatutPaiement",
                ("Col174",),
                _ligne(_cellule(_p(texte_paiement, "PaiementTexte"), "PaiementCell")),
                style_tableau="TableauPaiement",
            )
        )

    sections.append(_p(_MENTIONS_FACTURE, "MentionsLegales"))

    return (
        _XML_HEADER
        + f'<office:document-content {_NS_ODT} office:version="1.2">'
        "<office:automatic-styles>"
        + _odt_auto_styles()
        + "</office:automatic-styles>"
        "<office:body><office:text>"
        + "".join(sections)
        + "</office:text></office:body>"
        "</office:document-content>"
    )


def _construire_odt_facture_abonnement(facture: FactureAbonnementPdf, destination: Path) -> Path:
    est_avoir = _est_avoir(facture)
    titre_doc = "Avoir" if est_avoir else "Facture"
    numero = _nettoyer_ligne(facture.numero)
    vendeur_nom = _nettoyer_ligne(facture.vendeur.denomination)
    parties_pied = [partie for partie in (vendeur_nom, f"{titre_doc} n° {numero}" if numero else titre_doc) if partie]
    pied_ligne = " · ".join(parties_pied)

    manifest = (
        _XML_HEADER
        + '<manifest:manifest xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0" '
        'manifest:version="1.2">'
        '<manifest:file-entry manifest:full-path="/" manifest:media-type="application/vnd.oasis.opendocument.text"/>'
        '<manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml"/>'
        '<manifest:file-entry manifest:full-path="styles.xml" manifest:media-type="text/xml"/>'
        '<manifest:file-entry manifest:full-path="meta.xml" manifest:media-type="text/xml"/>'
        "</manifest:manifest>"
    )
    meta = (
        _XML_HEADER
        + f'<office:document-meta {_NS_ODT} office:version="1.2"><office:meta>'
        f"<dc:title>{_esc(titre_doc)} n° {_esc(numero)}</dc:title>"
        "</office:meta></office:document-meta>"
    )
    with ZipFile(destination, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr("mimetype", "application/vnd.oasis.opendocument.text", compress_type=ZIP_STORED)
        for nom, contenu in (
            ("content.xml", _odt_content_xml(facture)),
            ("styles.xml", _odt_styles_xml(pied_ligne)),
            ("meta.xml", meta),
            ("META-INF/manifest.xml", manifest),
        ):
            archive.writestr(nom, contenu.encode("utf-8"))
    return destination


def generer_pdf_facture_abonnement(facture: FactureAbonnementPdf) -> bytes:
    """Produit le PDF d'une facture ou d'un avoir d'abonnement."""
    try:
        with tempfile.TemporaryDirectory(prefix="abonnement-pdf-") as dossier:
            racine = Path(dossier)
            nom_base = Path(nom_fichier_facture(facture)).stem
            odt = _construire_odt_facture_abonnement(facture, racine / f"{nom_base}.odt")
            pdf = convertir_pdf(odt, racine)
            return pdf.read_bytes()
    except PdfIndisponible:
        raise
    except Exception as erreur:
        raise PdfIndisponible("Impossible de générer le PDF de la facture d'abonnement.") from erreur
