"""Calendrier des restrictions d'un plan journalier : une ligne par jour, une colonne par chambre."""

from collections.abc import Awaitable, Callable
from datetime import date
from inspect import isawaitable

from nicegui import events, ui

from ma_receptionniste.models import Restrictions
from ma_receptionniste.pages.composants.grille_tarifs import (
    CLASSES_ORIGINE,
    PREFIXE_CHAMBRE,
    RENDU_ENTETE,
    champ_chambre,
    entete_chambre,
    libelle_jour,
    regle_classe,
)
from ma_receptionniste.restrictions import (
    CalendrierRestrictions,
    CelluleRestriction,
    ColonneRestriction,
    decrire,
    resumer,
)

_CLASSES_CELLULE = (*CLASSES_ORIGINE.values(), "restriction-fermee")

# Le texte passe par textContent : une valeur n'est jamais interprétée comme du HTML.
_RENDU_CELLULE = """params => {
  const cellule = document.createElement('span');
  cellule.textContent = params.value || '';
  return cellule;
}"""


def _infobulle_colonne(colonne: ColonneRestriction) -> str:
    return f"Chambre virtuelle de {colonne.chambre_reelle}" if colonne.chambre_reelle else "Chambre réelle"


def _colonnes(calendrier: CalendrierRestrictions) -> list[dict]:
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
                    "innerHeaderComponentParams": {
                        "lignes": entete_chambre(colonne.nom, colonne.wubook_id, colonne.chambre_reelle)
                    },
                },
                "tooltipField": f"{champ_chambre(colonne.chambre_id)}_info",
                "cellClass": "restriction-case",
                "minWidth": 130,
                "flex": 1,
            }
            for colonne in calendrier.colonnes
        ),
    ]


def _infobulle(cellule: CelluleRestriction) -> str:
    phrases = [decrire(cellule.valeurs)]
    if cellule.origine is not None:
        wubook = Restrictions() if cellule.wubook is None else cellule.wubook
        phrases.append(f"Sur le Channel Manager : {decrire(wubook)}")
    return ". ".join(phrases)


def ligne_calendrier(plan_id: int, jour: date, cellules: dict[int, CelluleRestriction]) -> dict:
    ligne: dict = {
        "id": jour.isoformat(),
        "plan": plan_id,
        "jour": libelle_jour(jour),
        "week_end": jour.weekday() >= 5,
        "debut_mois": jour.day == 1,
    }
    for chambre_id, cellule in cellules.items():
        champ = champ_chambre(chambre_id)
        ligne[champ] = resumer(cellule.valeurs)
        classes = [CLASSES_ORIGINE[cellule.origine]] if cellule.origine is not None else []
        if cellule.valeurs.ferme:
            classes.append("restriction-fermee")
        if classes:
            ligne[f"{champ}_classes"] = classes
        ligne[f"{champ}_info"] = _infobulle(cellule)
    return ligne


class CalendrierRestrictionsUI:
    """Tableau en lecture seule : cliquer ou appuyer sur Entrée sur une case ouvre la saisie."""

    def __init__(self, sur_clic: Callable[[int, int, date], Awaitable[None] | None]) -> None:
        self._sur_clic = sur_clic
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
                },
                auto_size_columns=False,
            )
            .classes("grille-tarifs")
            .mark("calendrier-restrictions")
        )
        # aggrid.js retire `event` lors du relayage de cellKeyDown : on filtre Entrée directement dans onCellKeyDown.
        self.grille.options[":onCellKeyDown"] = (
            "params => { if (params.event?.key === 'Enter' && params.column?.colId) "
            f"getElement({self.grille.id})?.$emit('cellClicked', "
            "{ colId: params.column.colId, rowId: params.node?.id, data: params.data }); }"
        )
        self.grille.on("cellClicked", self._cellule_cliquee, ["colId", "rowId", "data"])

    def afficher(self, plan_id: int, calendrier: CalendrierRestrictions) -> None:
        """Remplace les colonnes et les lignes sans recréer le tableau, ce qui garde la position de défilement."""
        colonnes = _colonnes(calendrier)
        lignes = [ligne_calendrier(plan_id, jour, cellules) for jour, cellules in calendrier.lignes]
        colonnes_changees = colonnes != self.grille.options["columnDefs"]
        with self.grille.props.suspend_updates():
            self.grille.options["columnDefs"] = colonnes
            self.grille.options["rowData"] = lignes
        if colonnes_changees:
            self.grille.run_grid_method("setGridOption", "columnDefs", colonnes)
        self.grille.run_grid_method("setGridOption", "rowData", lignes)
        self.grille.run_grid_method("refreshCells", {"force": True})

    async def _cellule_cliquee(self, evenement: events.GenericEventArguments) -> None:
        champ = str(evenement.args.get("colId") or "")
        ligne = str(evenement.args.get("rowId") or "")
        if not champ.startswith(PREFIXE_CHAMBRE):
            return
        try:
            plan_id = int(evenement.args["data"]["plan"])
            chambre_id = int(champ.removeprefix(PREFIXE_CHAMBRE))
            jour = date.fromisoformat(ligne)
        except (KeyError, TypeError, ValueError):
            return
        resultat = self._sur_clic(plan_id, chambre_id, jour)
        if isawaitable(resultat):
            await resultat
