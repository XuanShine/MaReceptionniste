from nicegui import run, ui

from ma_receptionniste.facturation import format_euros
from ma_receptionniste.pages.layout import CHEMIN_RESERVATIONS_INTERNET, etat_vide, page
from ma_receptionniste.pages.theme import date_courte, date_heure
from ma_receptionniste.reservations_internet import (
    StatutReservationInternet,
    lister_reservations_internet,
    telecharger_reservations_wubook,
)
from ma_receptionniste.wubook import ImportWubookImpossible

COLONNES = [
    {"name": "statut", "label": "Statut", "field": "statut", "align": "left", "sortable": True},
    {"name": "rcode", "label": "Rcode", "field": "rcode_affiche", "align": "left", "sortable": True},
    {"name": "client", "label": "Client", "field": "client", "align": "left", "sortable": True},
    {"name": "canal", "label": "Canal", "field": "canal", "align": "left", "sortable": True},
    {"name": "chambres", "label": "Chambres", "field": "chambres", "align": "left"},
    {"name": "arrivee", "label": "Arrivée", "field": "arrivee", "align": "left"},
    {"name": "depart", "label": "Départ", "field": "depart", "align": "left"},
    {"name": "nuits", "label": "Nuits", "field": "nuits", "align": "right"},
    {"name": "total", "label": "Montant TTC", "field": "total", "align": "right"},
    {"name": "action", "label": "Action", "field": "action_label", "align": "right"},
]

ACTIONS_STATUT = {
    StatutReservationInternet.nouvelle: ("Ajouter", "positive"),
    StatutReservationInternet.modification: ("Modifier", "warning"),
    StatutReservationInternet.annulation: ("Annuler", "negative"),
}

BADGE_STATUT = """
<q-td :props="props">
  <q-badge :color="props.row.couleur + '-soft'" :text-color="props.row.couleur" :label="props.value"
           class="px-2 py-1 font-medium" />
</q-td>
"""

BOUTON_ACTION = """
<q-td :props="props">
  <q-btn dense unelevated no-caps :color="props.row.action_couleur" :label="props.value"
         class="px-3 font-medium" @click="$parent.$emit('action-reservation', props.row)" />
</q-td>
"""


def _ligne_tableau(reservation: dict) -> dict:
    remplace = reservation["remplace_rcode"]
    rcode_affiche = f"{reservation['rcode']} (remplace {remplace})" if remplace else str(reservation["rcode"])
    action_label, action_couleur = ACTIONS_STATUT[reservation["statut"]]
    return {
        "rcode": reservation["rcode"],
        "rcode_affiche": rcode_affiche,
        "statut_cle": reservation["statut"].value,
        "statut": reservation["statut_label"],
        "couleur": reservation["couleur"],
        "client": reservation["client"],
        "canal": reservation["canal"],
        "chambres": reservation["chambres"],
        "arrivee": date_courte(reservation["date_debut"]),
        "depart": date_courte(reservation["date_fin"]),
        "nuits": reservation["nuits"] or "",
        "total": format_euros(reservation["montant_centimes"]),
        "action_label": action_label,
        "action_couleur": action_couleur,
    }


def _texte_telechargement(telecharge_le) -> str:
    if telecharge_le is None:
        return "Aucun téléchargement effectué"
    return f"Dernier téléchargement : {date_heure(telecharge_le)}"


@ui.page(CHEMIN_RESERVATIONS_INTERNET)
async def reservations_internet() -> None:
    lignes, telecharge_le = await run.io_bound(lister_reservations_internet)
    telechargement_en_cours = False

    async def telecharger() -> None:
        nonlocal lignes, telecharge_le, telechargement_en_cours
        if telechargement_en_cours:
            return
        telechargement_en_cours = True
        bouton_telecharger.disable()
        try:
            total = await run.io_bound(telecharger_reservations_wubook)
        except ImportWubookImpossible as erreur:
            ui.notify(str(erreur), type="negative")
            return
        finally:
            telechargement_en_cours = False
            bouton_telecharger.enable()
        lignes, telecharge_le = await run.io_bound(lister_reservations_internet)
        libelle_telechargement.set_text(_texte_telechargement(telecharge_le))
        contenu.refresh()
        ui.notify(
            f"{total} réservation{'s' if total > 1 else ''} téléchargée{'s' if total > 1 else ''} depuis WuBook",
            type="positive",
        )

    with page(CHEMIN_RESERVATIONS_INTERNET, "Réservations Internet"):
        with ui.card().props("flat bordered").classes("w-full rounded-lg px-4 py-3"):
            with ui.row().classes("w-full items-center gap-3 no-wrap"):
                ui.icon("cloud_download", size="1.25rem").classes("text-primary")
                libelle_telechargement = ui.label(_texte_telechargement(telecharge_le)).classes(
                    "text-sm text-ardoise whitespace-nowrap"
                )
                ui.space()
                bouton_telecharger = ui.button(
                    "Télécharger les réservations",
                    icon="download",
                    on_click=telecharger,
                ).mark("telecharger-reservations")

        @ui.refreshable
        def contenu() -> None:
            with ui.card().props("flat bordered").classes("w-full rounded-lg p-0 gap-0"):
                with ui.row().classes("w-full items-center justify-between px-4 py-3 border-b border-slate-200"):
                    ui.label(
                        f"{len(lignes)} réservation{'s' if len(lignes) > 1 else ''} en attente"
                    ).classes("text-sm text-ardoise")
                    recherche = (
                        ui.input(placeholder="Rechercher un client, un rcode, un canal…")
                        .props("clearable")
                        .classes("w-96")
                    )
                    with recherche.add_slot("prepend"):
                        ui.icon("search", size="1.1rem")
                if not lignes:
                    if telecharge_le is None:
                        etat_vide(
                            "cloud_download",
                            "Cliquez sur « Télécharger les réservations » pour récupérer les réservations WuBook.",
                        )
                    else:
                        etat_vide("cloud_done", "Aucune réservation Internet en attente.")
                    return
                tableau = (
                    ui.table(
                        columns=COLONNES,
                        rows=[_ligne_tableau(ligne) for ligne in lignes],
                        row_key="rcode",
                        pagination=50,
                    )
                    .props("dense flat no-results-label='Aucune réservation ne correspond'")
                    .classes("w-full")
                )
                def _gerer_action(evenement) -> None:
                    ligne = evenement.args
                    if ligne.get("statut_cle") == StatutReservationInternet.nouvelle.value:
                        ui.navigate.to(f"{CHEMIN_RESERVATIONS_INTERNET}/ajouter/{ligne['rcode']}")
                    else:
                        ui.notify("Cette action sera disponible dans une prochaine étape")

                tableau.add_slot("body-cell-statut", BADGE_STATUT)
                tableau.add_slot("body-cell-action", BOUTON_ACTION)
                tableau.on("action-reservation", _gerer_action)
                recherche.bind_value_to(tableau, "filter")

        contenu()
