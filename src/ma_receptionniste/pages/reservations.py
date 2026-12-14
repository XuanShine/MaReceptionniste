from datetime import date

from nicegui import ui

from ma_receptionniste.consultations import STATUT_SEJOUR, lister_reservations
from ma_receptionniste.facturation import format_euros
from ma_receptionniste.models import STATUTS_INACTIFS, StatutReservation
from ma_receptionniste.pages.layout import etat_vide, nouvelle_reservation, page
from ma_receptionniste.pages.theme import date_courte
from ma_receptionniste.tenant import run_io

COLONNES = [
    {"name": "client", "label": "Client", "field": "client", "align": "left", "sortable": True},
    {"name": "canal", "label": "Canal", "field": "canal", "align": "left", "sortable": True},
    {"name": "chambres", "label": "Chambres", "field": "chambres", "align": "left"},
    {"name": "arrivee", "label": "Arrivée", "field": "arrivee", "align": "left"},
    {"name": "depart", "label": "Départ", "field": "depart", "align": "left"},
    {"name": "nuits", "label": "Nuits", "field": "nuits", "align": "right"},
    {"name": "statut", "label": "Statut", "field": "statut", "align": "left", "sortable": True},
    {"name": "total", "label": "Total TTC", "field": "total", "align": "right"},
]
ENTETE_TABLEAU = """
<q-tr :props="props" class="table-resp-desktop">
  <q-th v-for="col in props.cols" :key="col.name" :props="props">{{ col.label }}</q-th>
</q-tr>
<tr class="table-resp-mobile table-resp-mobile-entete">
  <th class="text-left table-resp-th-sous">
    <div class="flex items-center justify-between gap-2">
      <button type="button" class="table-tri" :class="props.colsMap.statut.__thClass"
              @click="props.sort('statut')">
        Statut
        <q-icon name="arrow_upward" :class="props.colsMap.statut.__iconClass" />
      </button>
      <button type="button" class="table-tri" :class="props.colsMap.canal.__thClass"
              @click="props.sort('canal')">
        Canal
        <q-icon name="arrow_upward" :class="props.colsMap.canal.__iconClass" />
      </button>
    </div>
  </th>
</tr>
<tr class="table-resp-mobile table-resp-mobile-entete">
  <th class="text-left table-resp-th-sous">
    <div class="flex flex-wrap items-center gap-x-1.5 gap-y-0.5">
      <button type="button" class="table-tri" :class="props.colsMap.client.__thClass"
              @click="props.sort('client')">
        Client
        <q-icon name="arrow_upward" :class="props.colsMap.client.__iconClass" />
      </button>
      <span class="text-slate-300">·</span>
      <span>Chambres</span>
    </div>
  </th>
</tr>
<tr class="table-resp-mobile table-resp-mobile-entete">
  <th class="text-left table-resp-th-fin">
    <div class="flex items-center justify-between gap-2">
      <span>Séjour</span>
      <span>Total TTC</span>
    </div>
  </th>
</tr>
"""

CORPS_TABLEAU = """
<q-tr :props="props" class="table-resp-desktop"
      @click="$parent.$emit('rowClick', null, props.row, props.pageIndex)">
  <q-td key="client" :props="props">
    <div class="min-w-[7.5rem] max-w-[16rem] leading-snug" style="overflow-wrap: anywhere">
      {{ props.row.client }}
    </div>
  </q-td>
  <q-td key="canal" :props="props">{{ props.row.canal }}</q-td>
  <q-td key="chambres" :props="props">
    <div class="min-w-[7rem] max-w-[18rem] leading-snug" style="overflow-wrap: anywhere">
      {{ props.row.chambres }}
    </div>
  </q-td>
  <q-td key="arrivee" :props="props">{{ props.row.arrivee }}</q-td>
  <q-td key="depart" :props="props">{{ props.row.depart }}</q-td>
  <q-td key="nuits" :props="props">{{ props.row.nuits }}</q-td>
  <q-td key="statut" :props="props">
    <q-badge :color="props.row.couleur + '-soft'" :text-color="props.row.couleur" :label="props.row.statut"
             class="px-2 py-1 font-medium whitespace-nowrap" />
  </q-td>
  <q-td key="total" :props="props">{{ props.row.total }}</q-td>
</q-tr>
<q-tr :props="props" class="table-resp-mobile"
      @click="$parent.$emit('rowClick', null, props.row, props.pageIndex)">
  <td class="text-left align-top table-resp-td-infos">
    <div class="flex flex-col gap-1.5 min-w-0">
      <div class="flex flex-wrap items-center justify-between gap-x-2 gap-y-1">
        <q-badge :color="props.row.couleur + '-soft'" :text-color="props.row.couleur" :label="props.row.statut"
                 class="px-2 py-0.5 font-medium whitespace-nowrap" />
        <span class="text-xs text-ardoise whitespace-nowrap">{{ props.row.canal }}</span>
      </div>
      <div class="flex flex-wrap items-baseline gap-x-1.5 gap-y-0.5 leading-snug"
           style="overflow-wrap: anywhere">
        <span class="font-medium text-slate-900">{{ props.row.client }}</span>
        <span class="text-slate-300">·</span>
        <span class="text-xs text-slate-700">{{ props.row.chambres }}</span>
      </div>
      <div class="flex flex-wrap items-baseline justify-between gap-x-2 gap-y-0.5 leading-tight">
        <div v-if="props.row.arrivee || props.row.depart" class="flex flex-wrap items-baseline gap-x-1">
          <span class="whitespace-nowrap">{{ props.row.arrivee }}</span>
          <span v-if="props.row.depart" class="whitespace-nowrap text-ardoise">→ {{ props.row.depart }}</span>
          <span v-if="props.row.nuits" class="text-xs text-ardoise whitespace-nowrap">
            ({{ props.row.nuits }} nuit{{ props.row.nuits > 1 ? 's' : '' }})
          </span>
        </div>
        <span v-else class="text-xs text-ardoise">Aucun séjour</span>
        <span class="font-semibold text-slate-900 whitespace-nowrap">{{ props.row.total }}</span>
      </div>
    </div>
  </td>
</q-tr>
"""


def _ligne_tableau(reservation: dict) -> dict:
    statut = STATUT_SEJOUR[reservation["statut"]]
    return {
        "id": reservation["id"],
        "uuid": reservation["uuid"],
        "client": reservation["client"],
        "canal": reservation["partenaire"] or "—",
        "chambres": reservation["chambres"] or "—",
        "arrivee": date_courte(reservation["date_debut"]),
        "depart": date_courte(reservation["date_fin"]),
        "nuits": reservation["nuits"] or "",
        "statut": statut.libelle,
        "couleur": statut.couleur,
        "total": format_euros(reservation["total"]),
    }


@ui.page("/reservations")
async def reservations() -> None:
    lignes = await run_io(lister_reservations)
    # Les réservations sans séjour (juste créées) d'abord, puis de l'arrivée la plus lointaine à la plus ancienne.
    lignes.sort(key=lambda reservation: reservation["date_debut"] or date.max, reverse=True)

    with page("/reservations", "Réservations", responsive=True):
        with ui.card().props("flat bordered").classes("w-full max-w-full min-w-0 rounded-lg px-3 sm:px-4 py-3"):
            with ui.row().classes("w-full items-center justify-between sm:justify-start gap-3 flex-wrap"):
                with ui.row().classes("items-center gap-3 min-w-0"):
                    ui.icon("add_circle", size="1.25rem").classes("text-primary shrink-0")
                    ui.label("Nouvelle réservation").classes("text-sm text-ardoise")
                ui.button("Créer", on_click=nouvelle_reservation).mark("creer-reservation")
        with ui.card().props("flat bordered").classes(
            "w-full max-w-full min-w-0 rounded-lg p-0 gap-0 overflow-hidden reservations-carte"
        ):
            def _libelle_compteur(nb: int) -> str:
                return f"{nb} réservation{'s' if nb > 1 else ''}"

            def _filtrer_par_statut(filtre: str) -> list[dict]:
                if filtre == "actives":
                    return [r for r in lignes if r["statut"] not in STATUTS_INACTIFS]
                if filtre == "annulees":
                    return [r for r in lignes if r["statut"] == StatutReservation.annulee]
                if filtre == "no_show":
                    return [r for r in lignes if r["statut"] == StatutReservation.no_show]
                return lignes

            with ui.row().classes(
                "w-full items-center justify-between gap-3 px-3 sm:px-4 py-3 border-b border-slate-200 flex-wrap"
            ):
                with ui.row().classes("items-center gap-3 flex-wrap"):
                    label_compteur = ui.label(_libelle_compteur(len(lignes))).classes("text-sm text-ardoise")
                    filtre_statut = (
                        ui.toggle(
                            {
                                "toutes": "Toutes",
                                "actives": "Actives",
                                "annulees": "Annulées",
                                "no_show": "No-show",
                            },
                            value="toutes",
                        )
                        .props("dense outline no-caps toggle-color=primary color=white text-color=ardoise")
                        .mark("filtre-statut-reservations")
                    )
                recherche = (
                    ui.input(placeholder="Rechercher un client, une chambre, un canal…")
                    .props("clearable")
                    .classes("w-full sm:w-80 md:w-96 max-w-full")
                )
                with recherche.add_slot("prepend"):
                    ui.icon("search", size="1.1rem")
            if not lignes:
                filtre_statut.set_enabled(False)
                etat_vide("book_online", "Aucune réservation pour l'instant.")
                return
            tableau = (
                ui.table(
                    columns=COLONNES, rows=[_ligne_tableau(ligne) for ligne in lignes], row_key="id", pagination=50
                )
                .props("dense flat wrap-cells no-results-label='Aucune réservation ne correspond'")
                .classes("w-full max-w-full tableau-responsive tableau-reservations [&_tbody_tr]:cursor-pointer")
            )
            tableau.add_slot("header", ENTETE_TABLEAU)
            tableau.add_slot("body", CORPS_TABLEAU)
            tableau.on("rowClick", lambda e: ui.navigate.to(f"/reservations/{e.args[1]['uuid']}"))
            recherche.bind_value_to(tableau, "filter")

            def _appliquer_filtre(evenement) -> None:
                filtrees = _filtrer_par_statut(str(evenement.value or "toutes"))
                label_compteur.set_text(_libelle_compteur(len(filtrees)))
                tableau.rows = [_ligne_tableau(ligne) for ligne in filtrees]
                tableau.update()

            filtre_statut.on_value_change(_appliquer_filtre)
