import re
import tomllib
from datetime import date
from pathlib import Path

import pytest

from ma_receptionniste.version import VERSION
from scripts.publier_version import dater_section

_RACINE = Path(__file__).resolve().parents[1]
_ENTETE = "# Journal\n\n## [Non publié]\n"
_ANCIENNE = "## [0.1.0] - 2026-12-22\n\n- Départ.\n"


def test_version_coherente_avec_pyproject_et_changelog() -> None:
    projet = tomllib.loads((_RACINE / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    versions = re.findall(r"^## \[(\d+\.\d+\.\d+)\]", (_RACINE / "CHANGELOG.md").read_text(encoding="utf-8"), re.M)
    assert VERSION == projet["version"] == versions[0]


def test_dater_section_conserve_l_historique() -> None:
    resultat = dater_section(f"{_ENTETE}\n### Corrigé\n\n- Un bug.\n\n{_ANCIENNE}", "0.1.1", date(2027, 1, 5))
    assert resultat == f"{_ENTETE}\n## [0.1.1] - 2027-01-05\n\n### Corrigé\n\n- Un bug.\n\n{_ANCIENNE}"


@pytest.mark.parametrize(
    ("changelog", "message"),
    [
        (f"# Journal\n\n{_ANCIENNE}", "introuvable"),
        (f"{_ENTETE}\n### Corrigé\n\n{_ANCIENNE}", "aucun changement"),
        (f"{_ENTETE}\n- Un bug.\n\n## [0.1.1] - 2027-01-01\n", "figure déjà"),
    ],
)
def test_dater_section_refuse_un_changelog_invalide(changelog: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        dater_section(changelog, "0.1.1", date(2027, 1, 5))
