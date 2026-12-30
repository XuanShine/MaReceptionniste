"""Tableau des prix d'un plan tarifaire : une ligne par jour, une colonne par chambre."""

from collections.abc import Awaitable, Callable
from datetime import date

from nicegui import events, ui

from ma_receptionniste.pages.theme import JOURS
from ma_receptionniste.tarifs import CelluleTarif, ColonneTarif, GrilleTarifs, Origine, format_montant

CLASSES_ORIGINE = {Origine.ici: "tarif-ici", Origine.wubook: "tarif-wubook", Origine.deux: "tarif-deux"}
PREFIXE_CHAMBRE = "chambre_"
_CLASSES_CELLULE = (
    *CLASSES_ORIGINE.values(),
    "tarif-exception",
    "tarif-estime",
    "tarif-hors-limites",
)

# Le texte passe par textContent : une saisie n'est jamais interprétée comme du HTML.
_RENDU_CELLULE = """params => {
  const cellule = document.createElement('span');
  const ajouter = (texte, classe) => {
    if (!texte) return;
    const morceau = document.createElement('span');
    morceau.className = classe;
    morceau.textContent = texte;
    cellule.appendChild(morceau);
  };
  ajouter(params.value, 'tarif-prix');
  ajouter(params.data[params.colDef.field + '_ecart'], 'tarif-ecart');
  return cellule;
}"""

RENDU_ENTETE = """class {
  init(params) {
    this.element = document.createElement('div');
    this.element.className = 'tarif-entete';
    this.refresh(params);
  }
  refresh(params) {
    this.element.replaceChildren(...params.lignes.map(([texte, classe]) => {
      const ligne = document.createElement('div');
      ligne.className = classe;
      ligne.textContent = texte;
      return ligne;
    }));
    return true;
  }
  getGui() { return this.element; }
}"""


def regle_classe(classe: str) -> str:
    return f"params => (params.data[params.colDef.field + '_classes'] || []).includes('{classe}')"


def champ_chambre(chambre_id: int) -> str:
    return f"{PREFIXE_CHAMBRE}{chambre_id}"


def libelle_jour(jour: date) -> str:
    return f"{JOURS[jour.weekday()][:3]}. {jour:%d/%m/%y}"


def entete_chambre(nom: str, wubook_id: int, chambre_reelle: str | None) -> list[tuple[str, str]]:
    return [
        (nom, "tarif-entete-nom"),
        (f"ID {wubook_id}" + (" · virtuelle" if chambre_reelle else ""), "tarif-entete-id"),
    ]


def _entete(colonne: ColonneTarif, *, calcule: bool) -> list[tuple[str, str]]:
    lignes = entete_chambre(colonne.nom, colonne.wubook_id, colonne.chambre_reelle)
    # Dans un plan virtuel, l'écart affiché est celui avec le plan d'origine, pas celui entre chambres.
    if colonne.suit is not None and not calcule:
        lignes.append((f"= {colonne.suit} {colonne.variation or ''}".rstrip(), "tarif-entete-suit"))
    return lignes


def _infobulle_colonne(colonne: ColonneTarif) -> str:
    phrases = [
        f"Chambre virtuelle de {colonne.chambre_reelle}" if colonne.chambre_reelle else "Chambre réelle",
    ]
    if colonne.ancree:
        phrases.append(f"Le Channel Manager calcule son prix à partir de {colonne.suit or 'une autre chambre'}")
    elif colonne.suit is not None:
        phrases.append(f"Son prix suit celui de {colonne.suit}")
    return ". ".join(phrases)


def _colonnes(grille: GrilleTarifs, *, calcule: bool) -> list[dict]:
    return [
        {
            "field": "jour",
            "headerName": "Date",
            "pinned": "left",
            "width": 118,
        },
        *(
            {
                "field": champ_chambre(colonne.chambre_id),
                "headerName": colonne.nom,
                "headerTooltip": _infobulle_colonne(colonne),
                "headerComponentParams": {
                    ":innerHeaderComponent": RENDU_ENTETE,
                    "innerHeaderComponentParams": {"lignes": _entete(colonne, calcule=calcule)},
                },
                "tooltipField": f"{champ_chambre(colonne.chambre_id)}_info",
                "editable": not colonne.ancree,
                "cellClass": "tarif-calcule" if calcule or colonne.ancree else None,
                "minWidth": 112,
                "flex": 1,
            }
            for colonne in grille.colonnes
        ),
    ]


def _infobulle(cellule: CelluleTarif) -> str:
    phrases = []
    if cellule.origine is not None:
        phrases.append(f"Sur le Channel Manager : {format_montant(cellule.prix_wubook)} €")
    if cellule.estimation:
        phrases.append("Prix estimé : le Channel Manager le calculera après l'envoi")
    if cellule.exception:
        phrases.append("Exception à la variation de la chambre. Videz la case pour y revenir")
    if cellule.hors_limites:
        phrases.append("Hors du prix minimum ou maximum réglé sur le Channel Manager pour cette chambre")
    return ". ".join(phrases)


def ligne_grille(plan_id: int, jour: date, cellules: dict[int, CelluleTarif]) -> dict:
    ligne: dict = {
        "id": jour.isoformat(),
        # Renvoyé avec chaque saisie : au moment d'un changement d'onglet, le prix va bien au plan affiché à l'écran.
        "plan": plan_id,
        "jour": libelle_jour(jour),
        "week_end": jour.weekday() >= 5,
        "debut_mois": jour.day == 1,
    }
    for chambre_id, cellule in cellules.items():
        champ = champ_chambre(chambre_id)
        ligne[champ] = format_montant(cellule.prix)
        if cellule.ecart is not None:
            ligne[f"{champ}_ecart"] = f"{'' if cellule.ecart < 0 else '+'}{format_montant(cellule.ecart)}"
        classes = [CLASSES_ORIGINE[cellule.origine]] if cellule.origine is not None else []
        classes += ["tarif-exception"] if cellule.exception else []
        classes += ["tarif-estime"] if cellule.estimation else []
        classes += ["tarif-hors-limites"] if cellule.hors_limites else []
        if classes:
            ligne[f"{champ}_classes"] = classes
        if infobulle := _infobulle(cellule):
            ligne[f"{champ}_info"] = infobulle
    return ligne


class TableauTarifs:
    """Le même tableau sert à tous les onglets : changer de plan garde les dates affichées à l'écran."""

    def __init__(self, sur_saisie: Callable[[int, int, date, str], Awaitable[None]]) -> None:
        """`sur_saisie` reçoit le plan, la chambre, le jour et le texte saisi."""
        self._sur_saisie = sur_saisie
        self.grille = (
            ui.aggrid(
                {
                    "columnDefs": [],
                    "rowData": [],
                    ":getRowId": "params => params.data.id",
                    "defaultColDef": {
                        "sortable": False,
                        "resizable": True,
                        "suppressMovable": True,
                        "suppressHeaderMenuButton": True,
                        "cellDataType": "text",
                        "wrapHeaderText": True,
                        "autoHeaderHeight": True,
                        ":cellRenderer": _RENDU_CELLULE,
                        "cellClassRules": {f":{classe}": regle_classe(classe) for classe in _CLASSES_CELLULE},
                    },
                    "rowClassRules": {
                        ":tarif-week-end": "params => params.data.week_end",
                        ":tarif-debut-mois": "params => params.data.debut_mois",
                    },
                    "rowHeight": 34,
                    "animateRows": False,
                    "enableBrowserTooltips": True,
                    "stopEditingWhenCellsLoseFocus": True,
                    "enterNavigatesVertically": True,
                    "enterNavigatesVerticallyAfterEdit": True,
                },
                auto_size_columns=False,
            )
            .classes("grille-tarifs")
            .mark("grille-tarifs")
        )
        self.grille.on("cellValueChanged", self._cellule_modifiee, ["colId", "rowId", "newValue", "data"])

    @property
    def js_apres_saisie(self) -> str:
        """`js_handler` d'un bouton qui a besoin du dernier prix tapé.

        Au doigt, le clic part avant l'enregistrement de la case en cours de saisie : il est retardé juste assez.
        """
        return f"() => {{ getElement({self.grille.id})?.api?.stopEditing(); setTimeout(() => emit(), 50); }}"

    def afficher(self, plan_id: int, grille: GrilleTarifs, *, calcule: bool) -> None:
        """Remplace les colonnes et les lignes sans recréer le tableau, ce qui ferait perdre la position."""
        colonnes = _colonnes(grille, calcule=calcule)
        lignes = [ligne_grille(plan_id, jour, cellules) for jour, cellules in grille.lignes]
        with self.grille.props.suspend_updates():
            self.grille.options["columnDefs"] = colonnes
            self.grille.options["rowData"] = lignes
        self.grille.run_grid_method("setGridOption", "columnDefs", colonnes)
        self.grille.run_grid_method("setGridOption", "rowData", lignes)
        self.grille.run_grid_method("refreshCells", {"force": True})

    def remplacer_ligne(self, ligne: dict) -> None:
        with self.grille.props.suspend_updates():
            self.grille.options["rowData"] = [
                ligne if existante["id"] == ligne["id"] else existante for existante in self.grille.options["rowData"]
            ]
        self.grille.run_grid_method("applyTransaction", {"update": [ligne]})
        self.grille.run_grid_method("refreshCells", {"force": True})

    def retablir(self, jour: date) -> None:
        """Annule à l'écran une saisie refusée."""
        for ligne in self.grille.options["rowData"]:
            if ligne["id"] == jour.isoformat():
                self.remplacer_ligne(ligne)
                return

    async def _cellule_modifiee(self, evenement: events.GenericEventArguments) -> None:
        champ, ligne = str(evenement.args.get("colId") or ""), str(evenement.args.get("rowId") or "")
        try:
            plan_id = int(evenement.args["data"]["plan"])
            chambre_id, jour = int(champ.removeprefix(PREFIXE_CHAMBRE)), date.fromisoformat(ligne)
        except (KeyError, TypeError, ValueError):
            return
        await self._sur_saisie(plan_id, chambre_id, jour, str(evenement.args.get("newValue") or ""))
