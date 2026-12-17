"""Exports PDF (via ODT + Gotenberg/LibreOffice) et Excel (.xlsx) du rapport des recettes."""

from __future__ import annotations

import re
import tempfile
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from ma_receptionniste.facturation import PdfIndisponible, format_euros, libelle_taux
from ma_receptionniste.facturation_odt import convertir_pdf
from ma_receptionniste.models import RegimeTVA
from ma_receptionniste.recettes import RapportRecettes

MIME_PDF = "application/pdf"
MIME_EXCEL = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

_XML_HEADER = '<?xml version="1.0" encoding="UTF-8"?>'
_INVALID_XML_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff]")

_NS_ODT = (
    'xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
    'xmlns:style="urn:oasis:names:tc:opendocument:xmlns:style:1.0" '
    'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
    'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" '
    'xmlns:fo="urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0" '
    'xmlns:svg="urn:oasis:names:tc:opendocument:xmlns:svg-compatible:1.0" '
    'xmlns:dc="http://purl.org/dc/elements/1.1/"'
)

_PRIMARY = "#1f4e5f"
_PRIMARY_SOFT = "#e4eef1"
_ARDOISE = "#64748b"
_ENCRE = "#1e293b"
_BORDURE = "#cbd5e1"
_FOND_ALERTE = "#f8f0e0"
_TEXTE_ALERTE = "#92400e"


def _clean_xml_text(valeur: object) -> str:
    return _INVALID_XML_CHARS.sub("", "" if valeur is None else str(valeur))


def _esc(valeur: object) -> str:
    return escape(_clean_xml_text(valeur))


# ==============================================================================
# Export PDF via ODT + convertir_pdf (Gotenberg en prod / LibreOffice en local)
# ==============================================================================


def _p(texte: str = "", style: str = "Corps", *, echappe: bool = True) -> str:
    contenu = _esc(texte) if echappe else texte
    return f'<text:p text:style-name="{style}">{contenu}</text:p>'


def _cellule(contenu: str, style: str = "Cellule") -> str:
    return f'<table:table-cell table:style-name="{style}" office:value-type="string">{contenu}</table:table-cell>'


def _ligne(*cellules: str) -> str:
    return '<table:table-row table:style-name="Ligne">' + "".join(cellules) + "</table:table-row>"


def _tableau(nom: str, col_styles: tuple[str, ...], contenu: str, *, style_tableau: str = "Tableau") -> str:
    colonnes = "".join(f'<table:table-column table:style-name="{col}"/>' for col in col_styles)
    return f'<table:table table:name="{nom}" table:style-name="{style_tableau}">{colonnes}{contenu}</table:table>'


def _odt_styles_xml(etablissement: str, mention: str) -> str:
    def paragraphe(
        nom: str,
        taille: str = "9pt",
        couleur: str = _ENCRE,
        *,
        gras: bool = False,
        italique: bool = False,
        align: str = "start",
        avant: str = "0cm",
        apres: str = "0.06cm",
        plus: str = "",
    ) -> str:
        style_italique = ' fo:font-style="italic"' if italique else ""
        return (
            f'<style:style style:name="{nom}" style:family="paragraph">'
            f'<style:paragraph-properties fo:text-align="{align}" fo:margin-top="{avant}" '
            f'fo:margin-bottom="{apres}" fo:line-height="120%" {plus}/>'
            f'<style:text-properties style:font-name="Liberation Sans" fo:font-size="{taille}" '
            f'fo:color="{couleur}" fo:font-weight="{"bold" if gras else "normal"}"{style_italique}/>'
            "</style:style>"
        )

    styles = "".join(
        (
            paragraphe("Corps"),
            paragraphe("Petit", "8pt"),
            paragraphe("Discret", "7.5pt", _ARDOISE),
            paragraphe("Hotel", "17pt", _PRIMARY, gras=True, apres="0.06cm"),
            paragraphe("TitreDoc", "15pt", _PRIMARY, gras=True, align="end", apres="0.05cm"),
            paragraphe("Periode", "10pt", _ENCRE, gras=True, align="end", apres="0.04cm"),
            paragraphe("Droite", "8.5pt", _ARDOISE, align="end"),
            paragraphe("Chiffre", "8.5pt", _ENCRE, align="end", apres="0cm"),
            paragraphe("ChiffreGras", "8.5pt", _PRIMARY, gras=True, align="end", apres="0cm"),
            paragraphe("TexteGras", "8.5pt", _PRIMARY, gras=True, apres="0cm"),
            paragraphe("TexteCellule", "8.5pt", _ENCRE, apres="0cm"),
            paragraphe("KpiLibelle", "7.5pt", _ARDOISE, gras=True, apres="0.04cm"),
            paragraphe("KpiValeur", "12pt", _PRIMARY, gras=True, apres="0cm"),
            paragraphe(
                "Section",
                "10pt",
                _PRIMARY,
                gras=True,
                avant="0.28cm",
                apres="0.08cm",
                plus='fo:keep-with-next="always"',
            ),
            paragraphe("EnteteCol", "7.5pt", "#FFFFFF", gras=True, apres="0cm"),
            paragraphe("EnteteColDroite", "7.5pt", "#FFFFFF", gras=True, align="end", apres="0cm"),
            paragraphe("AlerteLigne", "8.5pt", _TEXTE_ALERTE, gras=True, apres="0cm"),
            paragraphe("AlerteDroite", "8.5pt", _TEXTE_ALERTE, gras=True, align="end", apres="0cm"),
            paragraphe("MentionFin", "8pt", _ARDOISE, italique=True, avant="0.30cm", apres="0.04cm"),
            paragraphe("Pied", "7pt", _ARDOISE, align="center", apres="0.02cm"),
        )
    )
    pied = _p(f"{etablissement} · {mention}", "Pied") + _p(
        'Page <text:page-number text:select-page="current">1</text:page-number> / <text:page-count>1</text:page-count>',
        "Pied",
        echappe=False,
    )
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
        'style:print-orientation="portrait" fo:margin-top="1.1cm" fo:margin-bottom="1.1cm" '
        'fo:margin-left="1.8cm" fo:margin-right="1.8cm" fo:background-color="#FFFFFF"/>'
        '<style:footer-style><style:header-footer-properties fo:min-height="0.8cm" '
        f'fo:margin-top="0.2cm" fo:border-top="0.5pt solid {_BORDURE}" fo:padding-top="0.12cm"/>'
        "</style:footer-style>"
        "</style:page-layout>"
        "</office:automatic-styles>"
        '<office:master-styles>'
        '<style:master-page style:name="Standard" style:page-layout-name="A4">'
        f"<style:footer>{pied}</style:footer>"
        "</style:master-page>"
        "</office:master-styles>"
        "</office:document-styles>"
    )


def _odt_auto_styles() -> str:
    largeurs = {
        "Col98": "9.8cm",
        "Col76": "7.6cm",
        "Col435": "4.35cm",
        "Col72": "7.2cm",
        "Col18": "1.8cm",
        "Col28": "2.8cm",
        "Col54": "5.4cm",
        "Col40": "4cm",
        "Col124": "12.4cm",
        "Col50": "5cm",
        "Col104": "10.4cm",
        "Col25": "2.5cm",
        "Col45": "4.5cm",
        "Col94": "9.4cm",
        "Col134": "13.4cm",
    }
    colonnes = "".join(
        f'<style:style style:name="{nom}" style:family="table-column">'
        f'<style:table-column-properties style:column-width="{largeur}"/></style:style>'
        for nom, largeur in largeurs.items()
    )
    cellules = ""
    for nom, fond, bordure, pad_v, pad_h in (
        ("Cellule", "transparent", "none", "0.06cm", "0.10cm"),
        ("KpiCarte", _PRIMARY_SOFT, f"0.5pt solid {_BORDURE}", "0.14cm", "0.18cm"),
        ("Entete", _PRIMARY, "none", "0.11cm", "0.14cm"),
        ("Donnee", "transparent", f"0.35pt solid {_BORDURE}", "0.10cm", "0.14cm"),
        ("Total", _PRIMARY_SOFT, f"0.75pt solid {_PRIMARY}", "0.11cm", "0.14cm"),
        ("AlerteCell", _FOND_ALERTE, "0.5pt solid #d97706", "0.11cm", "0.14cm"),
    ):
        cellules += (
            f'<style:style style:name="{nom}" style:family="table-cell">'
            f'<style:table-cell-properties fo:padding-top="{pad_v}" fo:padding-bottom="{pad_v}" '
            f'fo:padding-left="{pad_h}" fo:padding-right="{pad_h}" fo:background-color="{fond}" '
            f'fo:border-bottom="{bordure}" style:vertical-align="middle"/></style:style>'
        )
    return (
        '<style:style style:name="Tableau" style:family="table">'
        '<style:table-properties style:width="17.4cm" table:align="margins" '
        'fo:margin-bottom="0.12cm"/></style:style>'
        '<style:style style:name="Ligne" style:family="table-row">'
        '<style:table-row-properties fo:keep-together="always"/></style:style>' + colonnes + cellules
    )


def _odt_content_xml(rapport: RapportRecettes) -> str:
    nom_etab = rapport.identite.nom or rapport.hotel_nom or "Établissement"
    lignes_etab = [_p(nom_etab, "Hotel")]
    if rapport.identite.adresse:
        for morceau in rapport.identite.adresse.splitlines():
            if morceau.strip():
                lignes_etab.append(_p(morceau.strip(), "Petit"))
    if rapport.identite.siret:
        lignes_etab.append(_p(f"SIRET {rapport.identite.siret}", "Petit"))
    if rapport.identite.regime_tva is RegimeTVA.assujetti and rapport.identite.numero_tva:
        lignes_etab.append(_p(f"N° TVA {rapport.identite.numero_tva}", "Petit"))

    bloc_droite = (
        _p("Rapport des recettes", "TitreDoc")
        + _p(rapport.libelle_periode, "Periode")
        + _p(f"Du {rapport.date_debut:%d/%m/%Y} au {rapport.date_fin:%d/%m/%Y}", "Droite")
        + _p(f"{rapport.nb_reservations} réservation{'s' if rapport.nb_reservations > 1 else ''}", "Droite")
    )
    entete_doc = _tableau(
        "EnTete",
        ("Col98", "Col76"),
        _ligne(_cellule("".join(lignes_etab)), _cellule(bloc_droite)),
    )

    # A. Synthèse générale
    sec_a = _p("A. Synthèse générale", "Section") + _tableau(
        "Synthese",
        ("Col435", "Col435", "Col435", "Col435"),
        _ligne(
            _cellule(
                _p("RECETTES HT", "KpiLibelle") + _p(format_euros(rapport.recettes_ht_centimes), "KpiValeur"),
                "KpiCarte",
            ),
            _cellule(
                _p("TVA", "KpiLibelle") + _p(format_euros(rapport.recettes_tva_centimes), "KpiValeur"),
                "KpiCarte",
            ),
            _cellule(
                _p("RECETTES TTC", "KpiLibelle") + _p(format_euros(rapport.recettes_ttc_centimes), "KpiValeur"),
                "KpiCarte",
            ),
            _cellule(
                _p("TAXE DE SÉJOUR", "KpiLibelle") + _p(format_euros(rapport.taxe_sejour_centimes), "KpiValeur"),
                "KpiCarte",
            ),
        ),
    )

    # B. Détail des recettes
    entete_b = (
        "<table:table-header-rows>"
        + _ligne(
            _cellule(_p("Prestation", "EnteteCol"), "Entete"),
            _cellule(_p("Quantité", "EnteteColDroite"), "Entete"),
            _cellule(_p("HT", "EnteteColDroite"), "Entete"),
            _cellule(_p("TVA", "EnteteColDroite"), "Entete"),
            _cellule(_p("TTC", "EnteteColDroite"), "Entete"),
        )
        + "</table:table-header-rows>"
    )
    if rapport.prestations:
        corps_b = "".join(
            _ligne(
                _cellule(_p(p.libelle, "TexteCellule"), "Donnee"),
                _cellule(_p(str(p.quantite), "Chiffre"), "Donnee"),
                _cellule(_p(format_euros(p.ht_centimes), "Chiffre"), "Donnee"),
                _cellule(_p(format_euros(p.tva_centimes), "Chiffre"), "Donnee"),
                _cellule(_p(format_euros(p.ttc_centimes), "Chiffre"), "Donnee"),
            )
            for p in rapport.prestations
        ) + _ligne(
            _cellule(_p("Total", "TexteGras"), "Total"),
            _cellule(_p("", "ChiffreGras"), "Total"),
            _cellule(_p(format_euros(rapport.total_prestations_ht_centimes), "ChiffreGras"), "Total"),
            _cellule(_p(format_euros(rapport.total_prestations_tva_centimes), "ChiffreGras"), "Total"),
            _cellule(_p(format_euros(rapport.total_prestations_ttc_centimes), "ChiffreGras"), "Total"),
        )
    else:
        corps_b = _ligne(
            _cellule(_p("Aucune recette sur cette période.", "Discret"), "Donnee"),
            _cellule(_p("", "Chiffre"), "Donnee"),
            _cellule(_p(format_euros(0), "Chiffre"), "Donnee"),
            _cellule(_p(format_euros(0), "Chiffre"), "Donnee"),
            _cellule(_p(format_euros(0), "Chiffre"), "Donnee"),
        )
    sec_b = _p("B. Détail des recettes", "Section") + _tableau(
        "DetailRecettes", ("Col72", "Col18", "Col28", "Col28", "Col28"), entete_b + corps_b
    )

    # C. Ventilation de la TVA
    entete_c = (
        "<table:table-header-rows>"
        + _ligne(
            _cellule(_p("Taux", "EnteteCol"), "Entete"),
            _cellule(_p("Base HT", "EnteteColDroite"), "Entete"),
            _cellule(_p("TVA", "EnteteColDroite"), "Entete"),
            _cellule(_p("TTC", "EnteteColDroite"), "Entete"),
        )
        + "</table:table-header-rows>"
    )
    if rapport.ventilations_tva:
        corps_c = "".join(
            _ligne(
                _cellule(_p(v.libelle_taux, "TexteCellule"), "Donnee"),
                _cellule(_p(format_euros(v.base_ht_centimes), "Chiffre"), "Donnee"),
                _cellule(_p(format_euros(v.montant_tva_centimes), "Chiffre"), "Donnee"),
                _cellule(_p(format_euros(v.montant_ttc_centimes), "Chiffre"), "Donnee"),
            )
            for v in rapport.ventilations_tva
        ) + _ligne(
            _cellule(_p("Total", "TexteGras"), "Total"),
            _cellule(_p(format_euros(rapport.total_tva_base_ht_centimes), "ChiffreGras"), "Total"),
            _cellule(_p(format_euros(rapport.total_tva_montant_centimes), "ChiffreGras"), "Total"),
            _cellule(_p(format_euros(rapport.total_tva_ttc_centimes), "ChiffreGras"), "Total"),
        )
    else:
        corps_c = _ligne(
            _cellule(_p("Aucune donnée TVA sur cette période.", "Discret"), "Donnee"),
            _cellule(_p(format_euros(0), "Chiffre"), "Donnee"),
            _cellule(_p(format_euros(0), "Chiffre"), "Donnee"),
            _cellule(_p(format_euros(0), "Chiffre"), "Donnee"),
        )
    sec_c = _p("C. Ventilation de la TVA", "Section") + _tableau(
        "VentilationTVA", ("Col54", "Col40", "Col40", "Col40"), entete_c + corps_c
    )

    # D. Taxe de séjour
    entete_d = (
        "<table:table-header-rows>"
        + _ligne(
            _cellule(_p("Collecteur", "EnteteCol"), "Entete"),
            _cellule(_p("Montant", "EnteteColDroite"), "Entete"),
        )
        + "</table:table-header-rows>"
    )
    corps_d = "".join(
        _ligne(
            _cellule(_p(t.libelle, "TexteCellule"), "Donnee"),
            _cellule(_p(format_euros(t.montant_centimes), "Chiffre"), "Donnee"),
        )
        for t in rapport.taxes_sejour
    ) + _ligne(
        _cellule(_p("Total", "TexteGras"), "Total"),
        _cellule(_p(format_euros(rapport.total_taxe_sejour_centimes), "ChiffreGras"), "Total"),
    )
    sec_d = _p("D. Taxe de séjour", "Section") + _tableau("TaxeSejour", ("Col124", "Col50"), entete_d + corps_d)

    # E. Règlements par mode de paiement
    entete_e = (
        "<table:table-header-rows>"
        + _ligne(
            _cellule(_p("Mode de règlement", "EnteteCol"), "Entete"),
            _cellule(_p("Nombre", "EnteteColDroite"), "Entete"),
            _cellule(_p("Montant", "EnteteColDroite"), "Entete"),
        )
        + "</table:table-header-rows>"
    )
    if rapport.reglements_par_mode:
        corps_e = "".join(
            _ligne(
                _cellule(_p(m.libelle, "TexteCellule"), "Donnee"),
                _cellule(_p(str(m.nombre), "Chiffre"), "Donnee"),
                _cellule(_p(format_euros(m.montant_centimes), "Chiffre"), "Donnee"),
            )
            for m in rapport.reglements_par_mode
        ) + _ligne(
            _cellule(_p("Total réglé", "TexteGras"), "Total"),
            _cellule(_p(str(rapport.total_reglements_nombre), "ChiffreGras"), "Total"),
            _cellule(_p(format_euros(rapport.total_reglements_centimes), "ChiffreGras"), "Total"),
        )
    else:
        corps_e = _ligne(
            _cellule(_p("Aucun règlement sur cette période.", "Discret"), "Donnee"),
            _cellule(_p("0", "Chiffre"), "Donnee"),
            _cellule(_p(format_euros(0), "Chiffre"), "Donnee"),
        )
    sec_e = _p("E. Règlements par mode de paiement", "Section") + _tableau(
        "Reglements", ("Col104", "Col25", "Col45"), entete_e + corps_e
    )

    # F. Restes à encaisser
    entete_f = (
        "<table:table-header-rows>"
        + _ligne(
            _cellule(_p("Statut", "EnteteCol"), "Entete"),
            _cellule(_p(rapport.libelle_periode, "EnteteColDroite"), "Entete"),
            _cellule(_p("Cumul annuel", "EnteteColDroite"), "Entete"),
        )
        + "</table:table-header-rows>"
    )
    corps_f = "".join(
        _ligne(
            _cellule(_p(r.libelle, "TexteCellule"), "Donnee"),
            _cellule(_p(format_euros(r.montant_centimes), "Chiffre"), "Donnee"),
            _cellule(_p("", "Chiffre"), "Donnee"),
        )
        for r in rapport.restes_par_statut
    ) + _ligne(
        _cellule(_p("Total restant à encaisser", "TexteGras"), "Total"),
        _cellule(_p(format_euros(rapport.total_reste_periode_centimes), "ChiffreGras"), "Total"),
        _cellule(_p(format_euros(rapport.total_reste_cumul_annuel_centimes), "ChiffreGras"), "Total"),
    )
    sec_f = _p("F. Restes à encaisser", "Section") + _tableau(
        "Restes", ("Col94", "Col40", "Col40"), entete_f + corps_f
    )
    if rapport.total_impayes_anterieurs_centimes > 0:
        sec_f += _tableau(
            "ImpayesAnterieurs",
            ("Col134", "Col40"),
            _ligne(
                _cellule(_p("Impayés des années antérieures", "AlerteLigne"), "AlerteCell"),
                _cellule(_p(format_euros(rapport.total_impayes_anterieurs_centimes), "AlerteDroite"), "AlerteCell"),
            ),
        )

    pied_mention = _p(rapport.mention_generation, "MentionFin")
    corps = entete_doc + sec_a + sec_b + sec_c + sec_d + sec_e + sec_f + pied_mention
    return (
        _XML_HEADER
        + f'<office:document-content {_NS_ODT} office:version="1.2">'
        "<office:automatic-styles>"
        + _odt_auto_styles()
        + "</office:automatic-styles>"
        "<office:body><office:text>"
        + corps
        + "</office:text></office:body>"
        "</office:document-content>"
    )


def _construire_odt_recettes(rapport: RapportRecettes, destination: Path) -> Path:
    nom_etab = rapport.identite.nom or rapport.hotel_nom or "Établissement"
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
        f"<dc:title>Rapport des recettes — {_esc(rapport.libelle_periode)}</dc:title>"
        "</office:meta></office:document-meta>"
    )
    with ZipFile(destination, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr("mimetype", "application/vnd.oasis.opendocument.text", compress_type=ZIP_STORED)
        for nom, contenu in (
            ("content.xml", _odt_content_xml(rapport)),
            ("styles.xml", _odt_styles_xml(nom_etab, rapport.mention_generation)),
            ("meta.xml", meta),
            ("META-INF/manifest.xml", manifest),
        ):
            archive.writestr(nom, contenu.encode("utf-8"))
    return destination


def generer_pdf_recettes(rapport: RapportRecettes) -> bytes:
    """Produit le PDF synthétique du rapport des recettes."""
    try:
        with tempfile.TemporaryDirectory(prefix="recettes-pdf-") as dossier:
            racine = Path(dossier)
            odt = _construire_odt_recettes(rapport, racine / f"recettes-{rapport.slug_periode}.odt")
            pdf = convertir_pdf(odt, racine)
            return pdf.read_bytes()
    except PdfIndisponible:
        raise
    except Exception as erreur:
        raise PdfIndisponible("Impossible de générer le PDF du rapport des recettes.") from erreur


# ==============================================================================
# Export Excel (.xlsx) en OOXML pur Python
# ==============================================================================

_STYLE_DEFAULT = 0
_STYLE_TITLE = 1
_STYLE_SECTION = 2
_STYLE_MUTED = 3
_STYLE_BOLD = 4
_STYLE_HEADER_L = 5
_STYLE_HEADER_R = 6
_STYLE_CELL_TEXT = 7
_STYLE_CELL_DATE = 8
_STYLE_CELL_INT = 9
_STYLE_CELL_EUR = 10
_STYLE_TOTAL_TEXT = 11
_STYLE_TOTAL_INT = 12
_STYLE_TOTAL_EUR = 13
_STYLE_ALERT_TEXT = 14
_STYLE_ALERT_EUR = 15
_STYLE_CELL_RIGHT = 16


def _col_letter(index: int) -> str:
    resultat = []
    n = index
    while n > 0:
        n, reste = divmod(n - 1, 26)
        resultat.append(chr(65 + reste))
    return "".join(reversed(resultat))


def _euros_decimal_str(centimes: int) -> str:
    return f"{Decimal(centimes) / Decimal(100):.2f}"


class _FeuilleExcel:
    def __init__(self, nom: str) -> None:
        self.nom = nom[:31]
        self.lignes: list[list[tuple[object, int, str]]] = []
        self.largeurs: dict[int, int] = {}

    def ajouter_ligne(self, cellules: list[tuple[object, int, str]]) -> None:
        self.lignes.append(cellules)
        for col_idx, (valeur, _, kind) in enumerate(cellules, start=1):
            if valeur is None or valeur == "":
                continue
            if kind == "eur":
                longueur = len(f"{Decimal(int(valeur)) / Decimal(100):,.2f} €")
            elif kind == "int":
                longueur = len(f"{int(valeur):,}")
            else:
                longueur = len(str(valeur))
            self.largeurs[col_idx] = max(self.largeurs.get(col_idx, 10), min(longueur + 3, 45))

    def ajouter_vide(self) -> None:
        self.lignes.append([])

    def to_xml(self) -> str:
        cols_xml = ""
        if self.largeurs:
            cols_xml = "<cols>" + "".join(
                f'<col min="{idx}" max="{idx}" width="{largeur}" customWidth="1"/>'
                for idx, largeur in sorted(self.largeurs.items())
            ) + "</cols>"
        rows_xml: list[str] = []
        for row_idx, cellules in enumerate(self.lignes, start=1):
            if not cellules:
                rows_xml.append(f'<row r="{row_idx}"/>')
                continue
            cells_xml: list[str] = []
            for col_idx, (valeur, style, kind) in enumerate(cellules, start=1):
                ref = f"{_col_letter(col_idx)}{row_idx}"
                if valeur is None:
                    cells_xml.append(f'<c r="{ref}" s="{style}"/>')
                elif kind == "eur":
                    cells_xml.append(f'<c r="{ref}" s="{style}"><v>{_euros_decimal_str(int(valeur))}</v></c>')
                elif kind == "int":
                    cells_xml.append(f'<c r="{ref}" s="{style}"><v>{int(valeur)}</v></c>')
                else:
                    texte = _clean_xml_text(valeur)
                    preserve = ' xml:space="preserve"' if texte != texte.strip() else ""
                    cells_xml.append(
                        f'<c r="{ref}" s="{style}" t="inlineStr"><is><t{preserve}>{escape(texte)}</t></is></c>'
                    )
            rows_xml.append(f'<row r="{row_idx}">{"".join(cells_xml)}</row>')
        return (
            _XML_HEADER
            + '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            + cols_xml
            + "<sheetData>"
            + "".join(rows_xml)
            + "</sheetData></worksheet>"
        )


def _xlsx_styles_xml() -> str:
    return (
        _XML_HEADER
        + '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<numFmts count="2">'
        '<numFmt numFmtId="164" formatCode="#,##0.00\\ &quot;€&quot;"/>'
        '<numFmt numFmtId="165" formatCode="#,##0"/>'
        "</numFmts>"
        '<fonts count="6">'
        '<font><sz val="10"/><color rgb="FF1E293B"/><name val="Calibri"/></font>'
        '<font><b/><sz val="10"/><color rgb="FF1E293B"/><name val="Calibri"/></font>'
        '<font><b/><sz val="10"/><color rgb="FFFFFFFF"/><name val="Calibri"/></font>'
        '<font><b/><sz val="13"/><color rgb="FF1F4E5F"/><name val="Calibri"/></font>'
        '<font><b/><sz val="11"/><color rgb="FF1F4E5F"/><name val="Calibri"/></font>'
        '<font><i/><sz val="9"/><color rgb="FF64748B"/><name val="Calibri"/></font>'
        "</fonts>"
        '<fills count="5">'
        '<fill><patternFill patternType="none"/></fill>'
        '<fill><patternFill patternType="gray125"/></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FF1F4E5F"/></patternFill></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FFE4EEF1"/></patternFill></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FFF8F0E0"/></patternFill></fill>'
        "</fills>"
        '<borders count="4">'
        "<border/>"
        '<border><bottom style="thin"><color rgb="FFCBD5E1"/></bottom></border>'
        '<border><left style="thin"><color rgb="FFD97706"/></left><right style="thin"><color rgb="FFD97706"/></right>'
        '<top style="thin"><color rgb="FFD97706"/></top><bottom style="thin"><color rgb="FFD97706"/></bottom></border>'
        '<border><top style="thin"><color rgb="FF1F4E5F"/></top>'
        '<bottom style="double"><color rgb="FF1F4E5F"/></bottom></border>'
        "</borders>"
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        '<cellXfs count="17">'
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
        '<xf numFmtId="0" fontId="3" fillId="0" borderId="0" xfId="0" applyFont="1"/>'
        '<xf numFmtId="0" fontId="4" fillId="0" borderId="0" xfId="0" applyFont="1"/>'
        '<xf numFmtId="0" fontId="5" fillId="0" borderId="0" xfId="0" applyFont="1"/>'
        '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>'
        '<xf numFmtId="0" fontId="2" fillId="2" borderId="0" xfId="0" applyFont="1" applyFill="1" '
        'applyAlignment="1"><alignment horizontal="left" vertical="center"/></xf>'
        '<xf numFmtId="0" fontId="2" fillId="2" borderId="0" xfId="0" applyFont="1" applyFill="1" '
        'applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>'
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyBorder="1" '
        'applyAlignment="1"><alignment horizontal="left" vertical="center"/></xf>'
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyBorder="1" '
        'applyAlignment="1"><alignment horizontal="center" vertical="center"/></xf>'
        '<xf numFmtId="165" fontId="0" fillId="0" borderId="1" xfId="0" applyNumberFormat="1" '
        'applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>'
        '<xf numFmtId="164" fontId="0" fillId="0" borderId="1" xfId="0" applyNumberFormat="1" '
        'applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>'
        '<xf numFmtId="0" fontId="1" fillId="3" borderId="3" xfId="0" applyFont="1" applyFill="1" '
        'applyBorder="1" applyAlignment="1"><alignment horizontal="left" vertical="center"/></xf>'
        '<xf numFmtId="165" fontId="1" fillId="3" borderId="3" xfId="0" applyNumberFormat="1" applyFont="1" '
        'applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>'
        '<xf numFmtId="164" fontId="1" fillId="3" borderId="3" xfId="0" applyNumberFormat="1" applyFont="1" '
        'applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>'
        '<xf numFmtId="0" fontId="1" fillId="4" borderId="2" xfId="0" applyFont="1" applyFill="1" '
        'applyBorder="1" applyAlignment="1"><alignment horizontal="left" vertical="center"/></xf>'
        '<xf numFmtId="164" fontId="1" fillId="4" borderId="2" xfId="0" applyNumberFormat="1" applyFont="1" '
        'applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>'
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyBorder="1" '
        'applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>'
        "</cellXfs>"
        "</styleSheet>"
    )


def _ajouter_entete_feuille(feuille: _FeuilleExcel, rapport: RapportRecettes, titre: str) -> None:
    nom_etab = rapport.identite.nom or rapport.hotel_nom or "Établissement"
    feuille.ajouter_ligne([(f"{nom_etab} — {titre}", _STYLE_TITLE, "str")])
    feuille.ajouter_ligne(
        [
            (
                f"Période : {rapport.libelle_periode} "
                f"(du {rapport.date_debut:%d/%m/%Y} au {rapport.date_fin:%d/%m/%Y})",
                _STYLE_BOLD,
                "str",
            )
        ]
    )
    feuille.ajouter_ligne([(rapport.mention_generation, _STYLE_MUTED, "str")])
    feuille.ajouter_vide()


def _feuille_synthese(rapport: RapportRecettes) -> _FeuilleExcel:
    f = _FeuilleExcel("Synthèse")
    _ajouter_entete_feuille(f, rapport, "Rapport des recettes")

    # A. Synthèse générale
    f.ajouter_ligne([("A. Synthèse générale", _STYLE_SECTION, "str")])
    f.ajouter_ligne(
        [
            ("Recettes HT", _STYLE_HEADER_R, "str"),
            ("TVA", _STYLE_HEADER_R, "str"),
            ("Recettes TTC", _STYLE_HEADER_R, "str"),
            ("Taxe de séjour", _STYLE_HEADER_R, "str"),
        ]
    )
    f.ajouter_ligne(
        [
            (rapport.recettes_ht_centimes, _STYLE_TOTAL_EUR, "eur"),
            (rapport.recettes_tva_centimes, _STYLE_TOTAL_EUR, "eur"),
            (rapport.recettes_ttc_centimes, _STYLE_TOTAL_EUR, "eur"),
            (rapport.taxe_sejour_centimes, _STYLE_TOTAL_EUR, "eur"),
        ]
    )
    f.ajouter_vide()

    # B. Détail des recettes
    f.ajouter_ligne([("B. Détail des recettes", _STYLE_SECTION, "str")])
    f.ajouter_ligne(
        [
            ("Prestation", _STYLE_HEADER_L, "str"),
            ("Quantité", _STYLE_HEADER_R, "str"),
            ("HT", _STYLE_HEADER_R, "str"),
            ("TVA", _STYLE_HEADER_R, "str"),
            ("TTC", _STYLE_HEADER_R, "str"),
        ]
    )
    for p in rapport.prestations:
        f.ajouter_ligne(
            [
                (p.libelle, _STYLE_CELL_TEXT, "str"),
                (p.quantite, _STYLE_CELL_INT, "int"),
                (p.ht_centimes, _STYLE_CELL_EUR, "eur"),
                (p.tva_centimes, _STYLE_CELL_EUR, "eur"),
                (p.ttc_centimes, _STYLE_CELL_EUR, "eur"),
            ]
        )
    f.ajouter_ligne(
        [
            ("Total", _STYLE_TOTAL_TEXT, "str"),
            (None, _STYLE_TOTAL_TEXT, "str"),
            (rapport.total_prestations_ht_centimes, _STYLE_TOTAL_EUR, "eur"),
            (rapport.total_prestations_tva_centimes, _STYLE_TOTAL_EUR, "eur"),
            (rapport.total_prestations_ttc_centimes, _STYLE_TOTAL_EUR, "eur"),
        ]
    )
    f.ajouter_vide()

    # C. Ventilation de la TVA
    f.ajouter_ligne([("C. Ventilation de la TVA", _STYLE_SECTION, "str")])
    f.ajouter_ligne(
        [
            ("Taux", _STYLE_HEADER_L, "str"),
            ("Base HT", _STYLE_HEADER_R, "str"),
            ("TVA", _STYLE_HEADER_R, "str"),
            ("TTC", _STYLE_HEADER_R, "str"),
        ]
    )
    for v in rapport.ventilations_tva:
        f.ajouter_ligne(
            [
                (v.libelle_taux, _STYLE_CELL_TEXT, "str"),
                (v.base_ht_centimes, _STYLE_CELL_EUR, "eur"),
                (v.montant_tva_centimes, _STYLE_CELL_EUR, "eur"),
                (v.montant_ttc_centimes, _STYLE_CELL_EUR, "eur"),
            ]
        )
    f.ajouter_ligne(
        [
            ("Total", _STYLE_TOTAL_TEXT, "str"),
            (rapport.total_tva_base_ht_centimes, _STYLE_TOTAL_EUR, "eur"),
            (rapport.total_tva_montant_centimes, _STYLE_TOTAL_EUR, "eur"),
            (rapport.total_tva_ttc_centimes, _STYLE_TOTAL_EUR, "eur"),
        ]
    )
    f.ajouter_vide()

    # D. Taxe de séjour
    f.ajouter_ligne([("D. Taxe de séjour", _STYLE_SECTION, "str")])
    f.ajouter_ligne(
        [
            ("Collecteur", _STYLE_HEADER_L, "str"),
            ("Montant", _STYLE_HEADER_R, "str"),
        ]
    )
    for t in rapport.taxes_sejour:
        f.ajouter_ligne(
            [
                (t.libelle, _STYLE_CELL_TEXT, "str"),
                (t.montant_centimes, _STYLE_CELL_EUR, "eur"),
            ]
        )
    f.ajouter_ligne(
        [
            ("Total", _STYLE_TOTAL_TEXT, "str"),
            (rapport.total_taxe_sejour_centimes, _STYLE_TOTAL_EUR, "eur"),
        ]
    )
    f.ajouter_vide()

    # E. Règlements par mode de paiement
    f.ajouter_ligne([("E. Règlements par mode de paiement", _STYLE_SECTION, "str")])
    f.ajouter_ligne(
        [
            ("Mode de règlement", _STYLE_HEADER_L, "str"),
            ("Nombre", _STYLE_HEADER_R, "str"),
            ("Montant", _STYLE_HEADER_R, "str"),
        ]
    )
    for m in rapport.reglements_par_mode:
        f.ajouter_ligne(
            [
                (m.libelle, _STYLE_CELL_TEXT, "str"),
                (m.nombre, _STYLE_CELL_INT, "int"),
                (m.montant_centimes, _STYLE_CELL_EUR, "eur"),
            ]
        )
    f.ajouter_ligne(
        [
            ("Total réglé", _STYLE_TOTAL_TEXT, "str"),
            (rapport.total_reglements_nombre, _STYLE_TOTAL_INT, "int"),
            (rapport.total_reglements_centimes, _STYLE_TOTAL_EUR, "eur"),
        ]
    )
    f.ajouter_vide()

    # F. Restes à encaisser
    f.ajouter_ligne([("F. Restes à encaisser", _STYLE_SECTION, "str")])
    f.ajouter_ligne(
        [
            ("Statut", _STYLE_HEADER_L, "str"),
            (rapport.libelle_periode, _STYLE_HEADER_R, "str"),
            ("Cumul annuel", _STYLE_HEADER_R, "str"),
        ]
    )
    for r in rapport.restes_par_statut:
        f.ajouter_ligne(
            [
                (r.libelle, _STYLE_CELL_TEXT, "str"),
                (r.montant_centimes, _STYLE_CELL_EUR, "eur"),
                (None, _STYLE_CELL_EUR, "str"),
            ]
        )
    f.ajouter_ligne(
        [
            ("Total restant à encaisser", _STYLE_TOTAL_TEXT, "str"),
            (rapport.total_reste_periode_centimes, _STYLE_TOTAL_EUR, "eur"),
            (rapport.total_reste_cumul_annuel_centimes, _STYLE_TOTAL_EUR, "eur"),
        ]
    )
    if rapport.total_impayes_anterieurs_centimes > 0:
        f.ajouter_vide()
        f.ajouter_ligne(
            [
                ("Impayés des années antérieures", _STYLE_ALERT_TEXT, "str"),
                (rapport.total_impayes_anterieurs_centimes, _STYLE_ALERT_EUR, "eur"),
            ]
        )
    return f


def _feuille_reservations(rapport: RapportRecettes) -> _FeuilleExcel:
    f = _FeuilleExcel("Réservations")
    _ajouter_entete_feuille(f, rapport, "Détail par réservation")
    f.ajouter_ligne(
        [
            ("N° résa", _STYLE_HEADER_R, "str"),
            ("Client", _STYLE_HEADER_L, "str"),
            ("Chambres", _STYLE_HEADER_L, "str"),
            ("Statut", _STYLE_HEADER_L, "str"),
            ("Arrivée", _STYLE_HEADER_L, "str"),
            ("Départ", _STYLE_HEADER_L, "str"),
            ("Nuits", _STYLE_HEADER_R, "str"),
            ("Hébergement TTC", _STYLE_HEADER_R, "str"),
            ("Consommations TTC", _STYLE_HEADER_R, "str"),
            ("Total HT", _STYLE_HEADER_R, "str"),
            ("TVA", _STYLE_HEADER_R, "str"),
            ("Total TTC", _STYLE_HEADER_R, "str"),
            ("Taxe séjour Étab.", _STYLE_HEADER_R, "str"),
            ("Taxe séjour Plateformes", _STYLE_HEADER_R, "str"),
            ("Montant dû", _STYLE_HEADER_R, "str"),
            ("Réglé", _STYLE_HEADER_R, "str"),
            ("Reste à encaisser", _STYLE_HEADER_R, "str"),
        ]
    )
    for r in rapport.reservations:
        f.ajouter_ligne(
            [
                (r.reservation_id, _STYLE_CELL_INT, "int"),
                (r.client, _STYLE_CELL_TEXT, "str"),
                (r.chambres, _STYLE_CELL_TEXT, "str"),
                (r.statut_libelle, _STYLE_CELL_TEXT, "str"),
                (f"{r.date_arrivee:%d/%m/%Y}", _STYLE_CELL_DATE, "str"),
                (f"{r.date_depart:%d/%m/%Y}", _STYLE_CELL_DATE, "str"),
                (r.nuits, _STYLE_CELL_INT, "int"),
                (r.hebergement_ttc_centimes, _STYLE_CELL_EUR, "eur"),
                (r.consommations_ttc_centimes, _STYLE_CELL_EUR, "eur"),
                (r.total_ht_centimes, _STYLE_CELL_EUR, "eur"),
                (r.total_tva_centimes, _STYLE_CELL_EUR, "eur"),
                (r.total_ttc_centimes, _STYLE_CELL_EUR, "eur"),
                (r.taxe_etablissement_centimes, _STYLE_CELL_EUR, "eur"),
                (r.taxe_plateformes_centimes, _STYLE_CELL_EUR, "eur"),
                (r.total_du_centimes, _STYLE_CELL_EUR, "eur"),
                (r.total_regle_centimes, _STYLE_CELL_EUR, "eur"),
                (r.reste_centimes, _STYLE_CELL_EUR, "eur"),
            ]
        )
    f.ajouter_ligne(
        [
            ("Total", _STYLE_TOTAL_TEXT, "str"),
            (None, _STYLE_TOTAL_TEXT, "str"),
            (None, _STYLE_TOTAL_TEXT, "str"),
            (None, _STYLE_TOTAL_TEXT, "str"),
            (None, _STYLE_TOTAL_TEXT, "str"),
            (None, _STYLE_TOTAL_TEXT, "str"),
            (sum(r.nuits for r in rapport.reservations), _STYLE_TOTAL_INT, "int"),
            (sum(r.hebergement_ttc_centimes for r in rapport.reservations), _STYLE_TOTAL_EUR, "eur"),
            (sum(r.consommations_ttc_centimes for r in rapport.reservations), _STYLE_TOTAL_EUR, "eur"),
            (rapport.recettes_ht_centimes, _STYLE_TOTAL_EUR, "eur"),
            (rapport.recettes_tva_centimes, _STYLE_TOTAL_EUR, "eur"),
            (rapport.recettes_ttc_centimes, _STYLE_TOTAL_EUR, "eur"),
            (rapport.taxe_sejour_etablissement_centimes, _STYLE_TOTAL_EUR, "eur"),
            (rapport.taxe_sejour_plateformes_centimes, _STYLE_TOTAL_EUR, "eur"),
            (sum(r.total_du_centimes for r in rapport.reservations), _STYLE_TOTAL_EUR, "eur"),
            (sum(r.total_regle_centimes for r in rapport.reservations), _STYLE_TOTAL_EUR, "eur"),
            (rapport.total_reste_periode_centimes, _STYLE_TOTAL_EUR, "eur"),
        ]
    )
    return f


def _feuille_prestations(rapport: RapportRecettes) -> _FeuilleExcel:
    f = _FeuilleExcel("Prestations")
    _ajouter_entete_feuille(f, rapport, "Détail des prestations")
    f.ajouter_ligne(
        [
            ("Prestation", _STYLE_HEADER_L, "str"),
            ("N° résa", _STYLE_HEADER_R, "str"),
            ("Client", _STYLE_HEADER_L, "str"),
            ("Chambres", _STYLE_HEADER_L, "str"),
            ("Statut", _STYLE_HEADER_L, "str"),
            ("Arrivée", _STYLE_HEADER_L, "str"),
            ("Départ", _STYLE_HEADER_L, "str"),
            ("Quantité", _STYLE_HEADER_R, "str"),
            ("Taux TVA", _STYLE_HEADER_R, "str"),
            ("HT", _STYLE_HEADER_R, "str"),
            ("TVA", _STYLE_HEADER_R, "str"),
            ("TTC", _STYLE_HEADER_R, "str"),
        ]
    )
    for prestation in rapport.prestations:
        for detail in prestation.details:
            f.ajouter_ligne(
                [
                    (prestation.libelle, _STYLE_CELL_TEXT, "str"),
                    (detail.reservation_id, _STYLE_CELL_INT, "int"),
                    (detail.client, _STYLE_CELL_TEXT, "str"),
                    (detail.chambres, _STYLE_CELL_TEXT, "str"),
                    (detail.statut_libelle, _STYLE_CELL_TEXT, "str"),
                    (f"{detail.date_arrivee:%d/%m/%Y}", _STYLE_CELL_DATE, "str"),
                    (f"{detail.date_depart:%d/%m/%Y}", _STYLE_CELL_DATE, "str"),
                    (detail.quantite, _STYLE_CELL_INT, "int"),
                    (libelle_taux(detail.taux_tva_pour_mille), _STYLE_CELL_RIGHT, "str"),
                    (detail.ht_centimes, _STYLE_CELL_EUR, "eur"),
                    (detail.tva_centimes, _STYLE_CELL_EUR, "eur"),
                    (detail.ttc_centimes, _STYLE_CELL_EUR, "eur"),
                ]
            )
    f.ajouter_ligne(
        [
            ("Total", _STYLE_TOTAL_TEXT, "str"),
            (None, _STYLE_TOTAL_TEXT, "str"),
            (None, _STYLE_TOTAL_TEXT, "str"),
            (None, _STYLE_TOTAL_TEXT, "str"),
            (None, _STYLE_TOTAL_TEXT, "str"),
            (None, _STYLE_TOTAL_TEXT, "str"),
            (None, _STYLE_TOTAL_TEXT, "str"),
            (None, _STYLE_TOTAL_TEXT, "str"),
            (None, _STYLE_TOTAL_TEXT, "str"),
            (rapport.total_prestations_ht_centimes, _STYLE_TOTAL_EUR, "eur"),
            (rapport.total_prestations_tva_centimes, _STYLE_TOTAL_EUR, "eur"),
            (rapport.total_prestations_ttc_centimes, _STYLE_TOTAL_EUR, "eur"),
        ]
    )
    return f


def _feuille_reglements(rapport: RapportRecettes) -> _FeuilleExcel:
    f = _FeuilleExcel("Règlements")
    _ajouter_entete_feuille(f, rapport, "Détail des règlements")
    f.ajouter_ligne(
        [
            ("Date règlement", _STYLE_HEADER_L, "str"),
            ("Mode", _STYLE_HEADER_L, "str"),
            ("Nature", _STYLE_HEADER_L, "str"),
            ("N° résa", _STYLE_HEADER_R, "str"),
            ("Client", _STYLE_HEADER_L, "str"),
            ("Chambres", _STYLE_HEADER_L, "str"),
            ("Statut", _STYLE_HEADER_L, "str"),
            ("Arrivée", _STYLE_HEADER_L, "str"),
            ("Montant", _STYLE_HEADER_R, "str"),
        ]
    )
    for reglement in rapport.tous_reglements:
        f.ajouter_ligne(
            [
                (f"{reglement.date_reglement:%d/%m/%Y}", _STYLE_CELL_DATE, "str"),
                (reglement.mode_libelle, _STYLE_CELL_TEXT, "str"),
                (reglement.nature_libelle, _STYLE_CELL_TEXT, "str"),
                (reglement.reservation_id, _STYLE_CELL_INT, "int"),
                (reglement.client, _STYLE_CELL_TEXT, "str"),
                (reglement.chambres, _STYLE_CELL_TEXT, "str"),
                (reglement.statut_libelle, _STYLE_CELL_TEXT, "str"),
                (f"{reglement.date_arrivee:%d/%m/%Y}", _STYLE_CELL_DATE, "str"),
                (reglement.montant_centimes, _STYLE_CELL_EUR, "eur"),
            ]
        )
    f.ajouter_ligne(
        [
            ("Total réglé", _STYLE_TOTAL_TEXT, "str"),
            (None, _STYLE_TOTAL_TEXT, "str"),
            (None, _STYLE_TOTAL_TEXT, "str"),
            (None, _STYLE_TOTAL_TEXT, "str"),
            (None, _STYLE_TOTAL_TEXT, "str"),
            (None, _STYLE_TOTAL_TEXT, "str"),
            (None, _STYLE_TOTAL_TEXT, "str"),
            (rapport.total_reglements_nombre, _STYLE_TOTAL_INT, "int"),
            (rapport.total_reglements_centimes, _STYLE_TOTAL_EUR, "eur"),
        ]
    )
    return f


def _feuille_restes(rapport: RapportRecettes) -> _FeuilleExcel:
    f = _FeuilleExcel("Restes à encaisser")
    _ajouter_entete_feuille(f, rapport, "Restes à encaisser")
    f.ajouter_ligne(
        [
            ("Périmètre", _STYLE_HEADER_L, "str"),
            ("N° résa", _STYLE_HEADER_R, "str"),
            ("Client", _STYLE_HEADER_L, "str"),
            ("Chambres", _STYLE_HEADER_L, "str"),
            ("Statut", _STYLE_HEADER_L, "str"),
            ("Arrivée", _STYLE_HEADER_L, "str"),
            ("Départ", _STYLE_HEADER_L, "str"),
            ("Montant dû", _STYLE_HEADER_R, "str"),
            ("Réglé", _STYLE_HEADER_R, "str"),
            ("Reste à encaisser", _STYLE_HEADER_R, "str"),
        ]
    )
    ids_periode = {item.reservation_id for item in rapport.details_reste_periode}
    lignes_classees: list[tuple[str, object]] = [("Période", item) for item in rapport.details_reste_periode]
    for item in rapport.details_reste_cumul_annuel:
        if item.reservation_id not in ids_periode:
            lignes_classees.append(("Cumul annuel", item))
    for item in rapport.details_impayes_anterieurs:
        lignes_classees.append(("Années antérieures", item))

    for perimetre, item in lignes_classees:
        f.ajouter_ligne(
            [
                (perimetre, _STYLE_CELL_TEXT, "str"),
                (item.reservation_id, _STYLE_CELL_INT, "int"),
                (item.client, _STYLE_CELL_TEXT, "str"),
                (item.chambres, _STYLE_CELL_TEXT, "str"),
                (item.statut_libelle, _STYLE_CELL_TEXT, "str"),
                (f"{item.date_arrivee:%d/%m/%Y}", _STYLE_CELL_DATE, "str"),
                (f"{item.date_depart:%d/%m/%Y}", _STYLE_CELL_DATE, "str"),
                (item.montant_du_centimes, _STYLE_CELL_EUR, "eur"),
                (item.montant_regle_centimes, _STYLE_CELL_EUR, "eur"),
                (item.reste_centimes, _STYLE_CELL_EUR, "eur"),
            ]
        )

    f.ajouter_ligne(
        [
            ("Total période", _STYLE_TOTAL_TEXT, "str"),
            (None, _STYLE_TOTAL_TEXT, "str"),
            (None, _STYLE_TOTAL_TEXT, "str"),
            (None, _STYLE_TOTAL_TEXT, "str"),
            (None, _STYLE_TOTAL_TEXT, "str"),
            (None, _STYLE_TOTAL_TEXT, "str"),
            (None, _STYLE_TOTAL_TEXT, "str"),
            (None, _STYLE_TOTAL_TEXT, "str"),
            (None, _STYLE_TOTAL_TEXT, "str"),
            (rapport.total_reste_periode_centimes, _STYLE_TOTAL_EUR, "eur"),
        ]
    )
    f.ajouter_ligne(
        [
            ("Total cumul annuel", _STYLE_TOTAL_TEXT, "str"),
            (None, _STYLE_TOTAL_TEXT, "str"),
            (None, _STYLE_TOTAL_TEXT, "str"),
            (None, _STYLE_TOTAL_TEXT, "str"),
            (None, _STYLE_TOTAL_TEXT, "str"),
            (None, _STYLE_TOTAL_TEXT, "str"),
            (None, _STYLE_TOTAL_TEXT, "str"),
            (None, _STYLE_TOTAL_TEXT, "str"),
            (None, _STYLE_TOTAL_TEXT, "str"),
            (rapport.total_reste_cumul_annuel_centimes, _STYLE_TOTAL_EUR, "eur"),
        ]
    )
    if rapport.total_impayes_anterieurs_centimes > 0:
        f.ajouter_ligne(
            [
                ("Impayés des années antérieures", _STYLE_ALERT_TEXT, "str"),
                (None, _STYLE_ALERT_TEXT, "str"),
                (None, _STYLE_ALERT_TEXT, "str"),
                (None, _STYLE_ALERT_TEXT, "str"),
                (None, _STYLE_ALERT_TEXT, "str"),
                (None, _STYLE_ALERT_TEXT, "str"),
                (None, _STYLE_ALERT_TEXT, "str"),
                (None, _STYLE_ALERT_TEXT, "str"),
                (None, _STYLE_ALERT_TEXT, "str"),
                (rapport.total_impayes_anterieurs_centimes, _STYLE_ALERT_EUR, "eur"),
            ]
        )
    return f


def generer_excel_recettes(rapport: RapportRecettes) -> bytes:
    """Produit un classeur Excel (.xlsx) multi-feuilles du rapport des recettes."""
    feuilles = [
        _feuille_synthese(rapport),
        _feuille_reservations(rapport),
        _feuille_prestations(rapport),
        _feuille_reglements(rapport),
        _feuille_restes(rapport),
    ]

    content_types = (
        _XML_HEADER
        + '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/styles.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
        + "".join(
            f'<Override PartName="/xl/worksheets/sheet{idx}.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            for idx in range(1, len(feuilles) + 1)
        )
        + "</Types>"
    )
    rels_racine = (
        _XML_HEADER
        + '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="xl/workbook.xml"/>'
        "</Relationships>"
    )
    workbook_xml = (
        _XML_HEADER
        + '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        "<sheets>"
        + "".join(
            f'<sheet name="{escape(feuille.nom)}" sheetId="{idx}" r:id="rId{idx}"/>'
            for idx, feuille in enumerate(feuilles, start=1)
        )
        + "</sheets></workbook>"
    )
    workbook_rels = (
        _XML_HEADER
        + '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        + "".join(
            f'<Relationship Id="rId{idx}" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
            f'Target="worksheets/sheet{idx}.xml"/>'
            for idx in range(1, len(feuilles) + 1)
        )
        + f'<Relationship Id="rId{len(feuilles) + 1}" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" '
        'Target="styles.xml"/>'
        "</Relationships>"
    )

    tampon = BytesIO()
    with ZipFile(tampon, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", content_types.encode("utf-8"))
        archive.writestr("_rels/.rels", rels_racine.encode("utf-8"))
        archive.writestr("xl/workbook.xml", workbook_xml.encode("utf-8"))
        archive.writestr("xl/_rels/workbook.xml.rels", workbook_rels.encode("utf-8"))
        archive.writestr("xl/styles.xml", _xlsx_styles_xml().encode("utf-8"))
        for idx, feuille in enumerate(feuilles, start=1):
            archive.writestr(f"xl/worksheets/sheet{idx}.xml", feuille.to_xml().encode("utf-8"))
    return tampon.getvalue()
