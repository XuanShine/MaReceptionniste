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
    with page(CHEMIN_DEVIS_FACTURES, "Devis/Facture"):
        ui.link("Modèles de document", CHEMIN_FACTURATION).classes("self-end text-sm text-primary hover:underline")
        with ui.card().props("flat bordered").classes("w-full rounded-lg p-0 gap-0"):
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

            with ui.row().classes("w-full items-center gap-3 px-4 py-3 border-b border-slate-200"):
                type_document = ui.select(
                    {
                        "": "Tous les documents",
                        TypeDocument.devis.value: "Devis",
                        TypeDocument.facture.value: "Factures",
                        TypeDocument.avoir.value: "Avoirs",
                    },
                    value="",
                    label="Type de document",
                ).classes("w-48")
                recherche = (
                    ui.input(placeholder="Rechercher un numéro ou un destinataire…")
                    .props("clearable")
                    .classes("w-full sm:w-96")
                )
                with recherche.add_slot("prepend"):
                    ui.icon("search", size="1.1rem")

            tableau = (
                ui.table(columns=COLONNES, rows=lignes, row_key="id", pagination=25)
                .props("dense flat no-results-label='Aucun document ne correspond'")
                .classes("w-full")
                .mark("documents-facturation")
            )
            tableau.add_slot(
                "body-cell",
                """<q-td :props="props" :class="props.row.grisee ? 'text-slate-400 bg-slate-50' : ''">
                    {{ props.value }}
                </q-td>""",
            )
            tableau.add_slot(
                "body-cell-type",
                """<q-td :props="props" :class="props.row.grisee ? 'text-slate-400 bg-slate-50' : ''">
                    {{ props.value }}
                    <q-badge v-if="props.row.annulee" label="Annulée" color="negative" class="ml-2" />
                    <q-badge v-else-if="props.row.remplacee" label="Remplacée" color="ardoise-soft"
                             text-color="ardoise" class="ml-2" />
                </q-td>""",
            )
            tableau.add_slot(
                "body-cell-reservation",
                """<q-td :props="props" :class="props.row.grisee ? 'text-slate-400 bg-slate-50' : ''">
                    <a
                        :href="'/reservations/' + (props.row.reservation_uuid || props.value)"
                        class="text-primary hover:underline"
                    >
                        n° {{ props.value }}
                    </a>
                </q-td>""",
            )
            tableau.add_slot(
                "body-cell-pdf",
                """<q-td :props="props" :class="props.row.grisee ? 'text-slate-400 bg-slate-50' : ''">
                    <div v-if="props.value" class="flex items-center gap-2">
                        <a :href="props.value" target="_blank" rel="noopener"
                           class="text-primary hover:underline">Ouvrir le PDF</a>
                        <q-btn flat dense no-caps color="primary" label="Consulter"
                               @click="$parent.$emit('consulter', props.row.id)" />
                    </div>
                    <span v-else class="text-ardoise">PDF non archivé</span>
                </q-td>""",
            )
            tableau.on("consulter", consulter)
            recherche.bind_value_to(tableau, "filter")
            type_document.on_value_change(
                lambda e: tableau.update_rows([ligne for ligne in lignes if not e.value or ligne["type"] == e.value])
            )
