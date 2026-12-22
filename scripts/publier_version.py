"""Prépare une nouvelle version : numéro dans pyproject.toml et uv.lock, section datée dans CHANGELOG.md.

Usage : uv run python scripts/publier_version.py {patch,minor,major}

Le script ne crée ni commit ni tag : il affiche les commandes à lancer ensuite.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from datetime import date
from pathlib import Path

RACINE = Path(__file__).resolve().parents[1]
_NON_PUBLIE = re.compile(r"^## \[Non publié\][ \t]*\n(?P<contenu>.*?)(?=^## \[|\Z)", re.MULTILINE | re.DOTALL)


def dater_section(changelog: str, version: str, jour: date) -> str:
    """Transforme la section « Non publié » en version datée et en rouvre une vide au-dessus."""
    section = _NON_PUBLIE.search(changelog)
    if section is None:
        raise ValueError("Section « ## [Non publié] » introuvable dans CHANGELOG.md.")
    contenu = section["contenu"].strip()
    if not re.search(r"^- \S", contenu, re.MULTILINE):
        raise ValueError("La section « Non publié » de CHANGELOG.md ne contient aucun changement.")
    if f"## [{version}]" in changelog:
        raise ValueError(f"La version {version} figure déjà dans CHANGELOG.md.")
    remplacement = f"## [Non publié]\n\n## [{version}] - {jour.isoformat()}\n\n{contenu}\n\n"
    return (changelog[: section.start()] + remplacement + changelog[section.end() :]).rstrip() + "\n"


def _uv_version(*arguments: str) -> str:
    resultat = subprocess.run(
        ["uv", "version", "--short", *arguments], cwd=RACINE, check=True, stdout=subprocess.PIPE, text=True
    )
    return resultat.stdout.strip().split()[-1]


def main() -> int:
    analyseur = argparse.ArgumentParser(description="Prépare une nouvelle version de Ma Réceptionniste.")
    analyseur.add_argument("increment", choices=("patch", "minor", "major"))
    increment = analyseur.parse_args().increment

    chemin = RACINE / "CHANGELOG.md"
    try:
        version = _uv_version("--bump", increment, "--dry-run")
        changelog = dater_section(chemin.read_text(encoding="utf-8"), version, date.today())
        _uv_version("--bump", increment)
    except ValueError as erreur:
        print(f"Erreur : {erreur}", file=sys.stderr)
        return 1
    except subprocess.CalledProcessError as erreur:
        print("Erreur : uv n'a pas pu changer la version.", file=sys.stderr)
        return erreur.returncode
    chemin.write_text(changelog, encoding="utf-8")

    print(f"Version {version} prête. Relisez le diff, puis :")
    print(f'  git commit -m "Publie la version {version}" pyproject.toml uv.lock CHANGELOG.md')
    print("Une fois ce commit sur master :")
    print(f'  git tag -a v{version} -m "Version {version}" && git push origin v{version}')
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
