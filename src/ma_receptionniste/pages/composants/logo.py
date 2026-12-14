from functools import cache
from pathlib import Path

from nicegui import ui

DOSSIER_ASSETS = Path(__file__).resolve().parents[2] / "assets"


def chemin_asset(nom: str) -> Path:
    """Retourne le chemin absolu d'un asset embarqué dans le paquet."""
    return DOSSIER_ASSETS / nom


@cache
def lire_svg_asset(nom: str) -> str:
    """Lit et met en cache le contenu texte d'un fichier SVG embarqué."""
    return chemin_asset(nom).read_text(encoding="utf-8").strip()


FAVICON_SVG = lire_svg_asset("favicon.svg")


def svg_icone(taille: int = 36) -> str:
    """Retourne le SVG de l'icône dimensionné et marqué décoratif."""
    return lire_svg_asset("logo-icone.svg").replace(
        "<svg ",
        f'<svg width="{taille}" height="{taille}" aria-hidden="true" ',
        1,
    )


def logo_marque(taille: int = 36) -> ui.html:
    """Affiche l'icône vectorielle de Ma Réceptionniste à la taille demandée."""
    return ui.html(svg_icone(taille), sanitize=False, tag="span").classes(
        "inline-flex shrink-0 items-center justify-center leading-none"
    )
