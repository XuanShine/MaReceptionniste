from nicegui import ui
from nicegui.events import GenericEventArguments

from ma_receptionniste.consultations import DocumentFacturation, lister_documents_facturation
from ma_receptionniste.facturation import format_euros
from ma_receptionniste.models import TypeDocument
from ma_receptionniste.pages.composants.facture import afficher_devis, afficher_facture
from ma_receptionniste.pages.layout import CHEMIN_DEVIS_FACTURES, CHEMIN_FACTURATION, etat_vide, page
from ma_receptionniste.pages.theme import date_courte
from ma_receptionniste.tenant import run_io

COLONNES = [
    {"name": "type", "label": "Type", "field": "type", "align": "left"},
    {"name": "numero", "label": "Numéro", "field": "numero", "align": "left"},
    {"name": "date", "label": "Émission", "field": "date", "align": "left"},
    {"name": "destinataire", "label": "Destinataire", "field": "destinataire", "align": "left", "sortable": True},
    {"name": "total", "label": "Total à payer", "field": "total", "align": "right"},
    {"name": "reservation", "label": "Réservation", "field": "reservation", "align": "left"},
    {"name": "pdf", "label": "Document", "field": "pdf", "align": "left"},
]

ENTETE_TABLEAU = """
<q-tr :props="props" class="table-resp-desktop">
  <q-th v-for="col in props.cols" :key="col.name" :props="props">{{ col.label }}</q-th>
</q-tr>
<tr class="table-resp-mobile table-resp-mobile-entete">
  <th class="text-left table-resp-th-sous">
    <div class="flex items-center justify-between gap-2">
      <span>Type</span>
      <span>Numéro · Émission</span>
    </div>
  </th>
  <th rowspan="3" class="text-right align-middle w-px whitespace-nowrap table-resp-th-action">Document</th>
</tr>
<tr class="table-resp-mobile table-resp-mobile-entete">
  <th class="text-left table-resp-th-sous">
    <button type="button" class="table-tri" :class="props.colsMap.destinataire.__thClass"
            @click="props.sort('destinataire')">
      Destinataire
      <q-icon name="arrow_upward" :class="props.colsMap.destinataire.__iconClass" />
    </button>
  </th>
</tr>
<tr class="table-resp-mobile table-resp-mobile-entete">
  <th class="text-left table-resp-th-fin">
    <div class="flex items-center justify-between gap-2">
      <span>Réservation</span>
      <span>Total à payer</span>
    </div>
  </th>
</tr>
"""

CORPS_TABLEAU = """
<q-tr :props="props" class="table-resp-desktop" :class="props.row.grisee ? 'text-slate-400 bg-slate-50' : ''">
  <q-td key="type" :props="props">
    <span>{{ props.row.type }}</span>
    <q-badge v-if="props.row.annulee" label="Annulée" color="negative" class="ml-2" />
    <q-badge v-else-if="props.row.remplacee" label="Remplacée" color="ardoise-soft"
             text-color="ardoise" class="ml-2" />
  </q-td>
  <q-td key="numero" :props="props">{{ props.row.numero }}</q-td>
  <q-td key="date" :props="props">{{ props.row.date }}</q-td>
  <q-td key="destinataire" :props="props">
    <div class="min-w-[8rem] max-w-[18rem] leading-snug" style="overflow-wrap: anywhere">
      {{ props.row.destinataire }}
    </div>
  </q-td>
  <q-td key="total" :props="props">{{ props.row.total }}</q-td>
  <q-td key="reservation" :props="props">
    <a :href="'/reservations/' + (props.row.reservation_uuid || props.row.reservation)"
       class="text-primary hover:underline whitespace-nowrap">
      n° {{ props.row.reservation }}
    </a>
  </q-td>
  <q-td key="pdf" :props="props">
    <div v-if="props.row.pdf" class="flex items-center gap-2 whitespace-nowrap">
      <a :href="props.row.pdf" target="_blank" rel="noopener" class="text-primary hover:underline">Ouvrir le PDF</a>
      <q-btn flat dense no-caps color="primary" label="Consulter"
             @click="$parent.$emit('consulter', props.row.id)" />
    </div>
    <span v-else class="text-ardoise whitespace-nowrap">PDF non archivé</span>
  </q-td>
</q-tr>
<q-tr :props="props" class="table-resp-mobile" :class="props.row.grisee ? 'text-slate-400 bg-slate-50' : ''">
  <td class="text-left align-top table-resp-td-infos">
    <div class="flex flex-col gap-1.5 min-w-0">
      <div class="flex flex-wrap items-center justify-between gap-x-2 gap-y-1">
        <div class="flex flex-wrap items-center gap-1.5">
          <span class="font-medium">{{ props.row.type }}</span>
          <q-badge v-if="props.row.annulee" label="Annulée" color="negative" />
          <q-badge v-else-if="props.row.remplacee" label="Remplacée" color="ardoise-soft" text-color="ardoise" />
        </div>
        <span class="text-xs text-ardoise whitespace-nowrap tabular-nums">
          n° {{ props.row.numero }} · {{ props.row.date }}
        </span>
      </div>
      <div class="leading-snug font-medium" style="overflow-wrap: anywhere">
        {{ props.row.destinataire }}
      </div>
      <div class="flex flex-wrap items-baseline justify-between gap-x-2 gap-y-0.5 leading-tight">
        <a :href="'/reservations/' + (props.row.reservation_uuid || props.row.reservation)"
           class="text-xs text-primary hover:underline whitespace-nowrap">
          Résa n° {{ props.row.reservation }}
        </a>
        <span class="font-semibold whitespace-nowrap">{{ props.row.total }}</span>
      </div>
    </div>
  </td>
  <td class="text-right align-middle w-px table-resp-td-action">
    <div v-if="props.row.pdf" class="flex flex-col items-stretch gap-1">
      <q-btn flat dense no-caps color="primary" label="Consulter"
             class="px-2 font-medium whitespace-nowrap"
             @click="$parent.$emit('consulter', props.row.id)" />
      <a :href="props.row.pdf" target="_blank" rel="noopener"
         class="text-xs text-center text-primary hover:underline whitespace-nowrap">Ouvrir le PDF</a>
    </div>
    <span v-else class="text-xs text-ardoise whitespace-nowrap">PDF non archivé</span>
  </td>
</q-tr>
"""


def _ligne(document: DocumentFacturation) -> dict:
    dossier = "devis" if document.type is TypeDocument.devis else "factures"
    return {
        "id": f"{dossier}-{document.id}" if document.id is not None else f"ancienne-{document.reservation_id}",
        "type": document.type.value,
        "remplacee": document.remplacee,
        "annulee": document.annulee,
        "grisee": document.annulee or document.type is TypeDocument.avoir,
        "numero": document.numero,
        "date": date_courte(document.date_emission) or "—",
        "destinataire": document.destinataire or "—",
        "total": format_euros(document.total_centimes) if document.total_centimes is not None else "—",
        "reservation": document.reservation_id,
        "reservation_uuid": document.reservation_uuid,
        "pdf": f"/{dossier}/{document.uuid}.pdf" if document.uuid is not None else None,
    }


@ui.page(CHEMIN_DEVIS_FACTURES)
async def devis_factures() -> None:
    documents = await run_io(lister_documents_facturation)
    with page(CHEMIN_DEVIS_FACTURES, "Devis/Facture", responsive=True):
        ui.link("Modèles de document", CHEMIN_FACTURATION).classes("self-end text-sm text-primary hover:underline")
        with ui.card().props("flat bordered").classes(
            "w-full max-w-full min-w-0 rounded-lg p-0 gap-0 overflow-hidden devis-factures-carte"
        ):
            if not documents:
                etat_vide("receipt_long", "Aucun devis ni facture enregistré.")
                return

            lignes = [_ligne(document) for document in documents]
            documents_par_ligne = {ligne["id"]: document for ligne, document in zip(lignes, documents, strict=True)}

            async def consulter(e: GenericEventArguments) -> None:
                if not isinstance(e.args, str):
                    return
                document = documents_par_ligne.get(e.args)
                if document is None or document.id is None:
                    return
                if document.type is TypeDocument.devis:
                    await afficher_devis(document.id)
                else:
                    await afficher_facture(document.id)

            with ui.row().classes(
                "w-full items-center gap-3 px-3 sm:px-4 py-3 border-b border-slate-200 flex-wrap"
            ):
                type_document = ui.select(
                    {
                        "": "Tous les documents",
                        TypeDocument.devis.value: "Devis",
                        TypeDocument.facture.value: "Factures",
                        TypeDocument.avoir.value: "Avoirs",
                    },
                    value="",
                    label="Type de document",
                ).classes("w-full sm:w-48")
                recherche = (
                    ui.input(placeholder="Rechercher un numéro ou un destinataire…")
                    .props("clearable")
                    .classes("w-full sm:w-80 md:w-96 max-w-full")
                )
                with recherche.add_slot("prepend"):
                    ui.icon("search", size="1.1rem")

            tableau = (
                ui.table(columns=COLONNES, rows=lignes, row_key="id", pagination=25)
                .props("dense flat wrap-cells no-results-label='Aucun document ne correspond'")
                .classes("w-full max-w-full tableau-responsive tableau-devis-factures")
                .mark("documents-facturation")
            )
            tableau.add_slot("header", ENTETE_TABLEAU)
            tableau.add_slot("body", CORPS_TABLEAU)
            tableau.on("consulter", consulter)
            recherche.bind_value_to(tableau, "filter")
            type_document.on_value_change(
                lambda e: tableau.update_rows([ligne for ligne in lignes if not e.value or ligne["type"] == e.value])
            )
