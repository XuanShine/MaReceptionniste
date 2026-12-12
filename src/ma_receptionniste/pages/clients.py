from nicegui import ui

from ma_receptionniste.consultations import lister_clients
from ma_receptionniste.pages.layout import etat_vide, page
from ma_receptionniste.saisie import creer_client
from ma_receptionniste.tenant import run_io

PAYS_COURANTS = [
    "France",
    "Belgique",
    "Suisse",
    "Allemagne",
    "Italie",
    "Espagne",
    "Royaume-Uni",
    "Pays-Bas",
    "États-Unis",
]
COLONNES = [
    {"name": "nom", "label": "Nom", "field": "nom", "align": "left", "sortable": True},
    {"name": "pays", "label": "Pays", "field": "pays", "align": "left", "sortable": True},
    {"name": "telephone", "label": "Téléphone", "field": "telephone", "align": "left"},
    {"name": "email", "label": "Email", "field": "email", "align": "left"},
    {"name": "adresse", "label": "Adresse", "field": "adresse", "align": "left"},
    {"name": "notes", "label": "Notes", "field": "notes", "align": "left"},
]

ENTETE_TABLEAU = """
<q-tr :props="props" class="table-resp-desktop">
  <q-th v-for="col in props.cols" :key="col.name" :props="props">{{ col.label }}</q-th>
</q-tr>
<tr class="table-resp-mobile table-resp-mobile-entete">
  <th class="text-left table-resp-th-sous">
    <div class="flex items-center justify-between gap-2">
      <button type="button" class="table-tri" :class="props.colsMap.nom.__thClass"
              @click="props.sort('nom')">
        Nom
        <q-icon name="arrow_upward" :class="props.colsMap.nom.__iconClass" />
      </button>
      <button type="button" class="table-tri" :class="props.colsMap.pays.__thClass"
              @click="props.sort('pays')">
        Pays
        <q-icon name="arrow_upward" :class="props.colsMap.pays.__iconClass" />
      </button>
    </div>
  </th>
</tr>
<tr class="table-resp-mobile table-resp-mobile-entete">
  <th class="text-left table-resp-th-fin">
    <span>Coordonnées · Adresse · Notes</span>
  </th>
</tr>
"""

CORPS_TABLEAU = """
<q-tr :props="props" class="table-resp-desktop">
  <q-td key="nom" :props="props">
    <div class="min-w-[7rem] max-w-[15rem] leading-snug" style="overflow-wrap: anywhere">
      {{ props.row.nom }}
    </div>
  </q-td>
  <q-td key="pays" :props="props">{{ props.row.pays }}</q-td>
  <q-td key="telephone" :props="props">
    <span class="whitespace-nowrap">{{ props.row.telephone }}</span>
  </q-td>
  <q-td key="email" :props="props">
    <div class="max-w-[16rem] leading-snug break-all">{{ props.row.email }}</div>
  </q-td>
  <q-td key="adresse" :props="props">
    <div class="max-w-[18rem] leading-snug" style="overflow-wrap: anywhere">{{ props.row.adresse }}</div>
  </q-td>
  <q-td key="notes" :props="props">
    <div class="max-w-[18rem] leading-snug" style="overflow-wrap: anywhere">{{ props.row.notes }}</div>
  </q-td>
</q-tr>
<q-tr :props="props" class="table-resp-mobile">
  <td class="text-left align-top table-resp-td-infos">
    <div class="flex flex-col gap-1 min-w-0">
      <div class="flex flex-wrap items-baseline justify-between gap-x-2 gap-y-0.5">
        <span class="font-medium text-slate-900 leading-snug" style="overflow-wrap: anywhere">
          {{ props.row.nom || '—' }}
        </span>
        <span v-if="props.row.pays" class="text-xs text-ardoise whitespace-nowrap">{{ props.row.pays }}</span>
      </div>
      <div v-if="props.row.telephone || props.row.email"
           class="flex flex-wrap items-baseline gap-x-2 gap-y-0.5 text-xs text-slate-700">
        <span v-if="props.row.telephone" class="whitespace-nowrap tabular-nums">{{ props.row.telephone }}</span>
        <span v-if="props.row.telephone && props.row.email" class="text-slate-300">·</span>
        <span v-if="props.row.email" class="break-all">{{ props.row.email }}</span>
      </div>
      <div v-if="props.row.adresse" class="text-xs text-slate-700 leading-snug" style="overflow-wrap: anywhere">
        {{ props.row.adresse }}
      </div>
      <div v-if="props.row.notes" class="text-xs text-ardoise leading-snug" style="overflow-wrap: anywhere">
        {{ props.row.notes }}
      </div>
    </div>
  </td>
</q-tr>
"""


@ui.page("/clients")
async def clients() -> None:
    lignes = await run_io(lister_clients)

    async def ajouter() -> None:
        if not (nom.value or "").strip():
            ui.notify("Le nom est obligatoire", type="warning")
            return
        await run_io(
            creer_client,
            nom.value,
            email.value,
            telephone.value,
            adresse.value,
            notes.value,
            pays.value,
        )
        for champ in (nom, pays, email, telephone, adresse, notes):
            champ.value = ""
        a_jour = await run_io(lister_clients)
        tableau.update_rows(a_jour)
        _afficher(a_jour)
        ui.notify("Client ajouté", type="positive")

    def _afficher(lignes: list[dict]) -> None:
        compteur.set_text(f"{len(lignes)} client{'s' if len(lignes) > 1 else ''}")
        tableau.set_visibility(bool(lignes))
        vide.set_visibility(not lignes)

    with page("/clients", "Clients", responsive=True):
        with ui.column().classes("w-full gap-4 min-w-0 clients-conteneur"):
            with ui.card().props("flat bordered").classes(
                "w-full max-w-full min-w-0 rounded-lg px-3 sm:px-4 py-3 gap-3 overflow-hidden"
            ):
                ui.label("Nouveau client").classes("text-sm font-semibold")
                with ui.element("div").classes("w-full clients-form-grille"):
                    nom = ui.input("Nom *").classes("w-full min-w-0")
                    pays = ui.input("Pays de nationalité", autocomplete=PAYS_COURANTS).classes("w-full min-w-0")
                    telephone = ui.input("Téléphone").classes("w-full min-w-0")
                    email = ui.input("Email").classes("w-full min-w-0")
                    adresse = ui.input("Adresse").classes("w-full min-w-0 clients-champ-adresse")
                    notes = ui.input("Notes").classes("w-full min-w-0 clients-champ-notes")
                with ui.row().classes("w-full justify-end"):
                    ui.button("Ajouter le client", icon="person_add", on_click=ajouter).classes("w-full sm:w-auto")
            with ui.card().props("flat bordered").classes(
                "w-full max-w-full min-w-0 rounded-lg p-0 gap-0 overflow-hidden clients-carte-table"
            ):
                with ui.row().classes(
                    "w-full items-center justify-between gap-3 px-3 sm:px-4 py-3 border-b border-slate-200 flex-wrap"
                ):
                    compteur = ui.label().classes("text-sm text-ardoise")
                    recherche = (
                        ui.input(placeholder="Rechercher un client…")
                        .props("clearable")
                        .classes("w-full sm:w-80 md:w-96 max-w-full")
                    )
                    with recherche.add_slot("prepend"):
                        ui.icon("search", size="1.1rem")
                tableau = (
                    ui.table(columns=COLONNES, rows=lignes, row_key="id", pagination=50)
                    .props("dense flat wrap-cells no-results-label='Aucun client ne correspond'")
                    .classes("w-full max-w-full tableau-responsive tableau-clients")
                )
                tableau.add_slot("header", ENTETE_TABLEAU)
                tableau.add_slot("body", CORPS_TABLEAU)
                recherche.bind_value_to(tableau, "filter")
                with ui.element("div").classes("w-full") as vide:
                    etat_vide("people", "Aucun client pour l'instant. Commencez par le formulaire ci-dessus.")
        _afficher(lignes)
