import asyncio

from nicegui import ui

from ma_receptionniste.consultations import uuid_reservation
from ma_receptionniste.facturation import format_euros
from ma_receptionniste.pages.layout import CHEMIN_RESERVATIONS_INTERNET, etat_vide, page
from ma_receptionniste.pages.theme import date_courte, date_heure
from ma_receptionniste.reservations_internet import (
    ErreurImportInternet,
    StatutReservationInternet,
    definir_reservation_internet_ignoree,
    lister_reservations_internet,
    telecharger_reservations_wubook,
    traiter_annulation_internet,
)
from ma_receptionniste.tenant import run_io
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
  <q-badge v-if="props.row.ignoree" color="ardoise-soft" text-color="ardoise" label="Ignorée"
           class="ml-2 px-2 py-1 font-medium" />
</q-td>
"""

BOUTONS_ACTION = """
<q-td :props="props">
  <div class="flex flex-wrap justify-end gap-2">
    <q-btn v-if="!props.row.ignoree" dense unelevated no-caps :color="props.row.action_couleur" :label="props.value"
           class="px-3 font-medium" @click="$parent.$emit('action-reservation', props.row)" />
    <q-btn dense flat no-caps color="ardoise" :label="props.row.ignoree ? 'Réactiver' : 'Ignorer'"
           class="px-3 font-medium" @click="$parent.$emit('changer-ignoree', props.row)" />
  </div>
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
        "ignoree": reservation["ignoree"],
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


def _texte_en_attente(lignes: list[dict]) -> str:
    total = sum(not ligne["ignoree"] for ligne in lignes)
    return f"{total} réservation{'s' if total > 1 else ''} en attente"


@ui.page(CHEMIN_RESERVATIONS_INTERNET)
async def reservations_internet() -> None:
    lignes, telecharge_le = await run_io(lister_reservations_internet, afficher_ignorees=True)
    telechargement_en_cours = False
    verrou_actualisation = asyncio.Lock()

    async def actualiser_liste() -> None:
        nonlocal lignes, telecharge_le
        async with verrou_actualisation:
            lignes, telecharge_le = await run_io(lister_reservations_internet, afficher_ignorees=True)
            libelle_telechargement.set_text(_texte_telechargement(telecharge_le))
            compteur.set_text(_texte_en_attente(lignes))
            await contenu.refresh()

    async def telecharger() -> None:
        nonlocal telechargement_en_cours
        if telechargement_en_cours:
            return
        telechargement_en_cours = True
        bouton_telecharger.disable()
        try:
            total = await run_io(telecharger_reservations_wubook)
            await actualiser_liste()
        except ImportWubookImpossible as erreur:
            ui.notify(str(erreur), type="negative")
            return
        finally:
            telechargement_en_cours = False
            bouton_telecharger.enable()
        ui.notify(
            f"{total} réservation{'s' if total > 1 else ''} téléchargée{'s' if total > 1 else ''} depuis WuBook",
            type="positive",
        )

    async def enregistrer_etat_ignore(rcode: int, statut: StatutReservationInternet, *, ignoree: bool) -> None:
        try:
            await run_io(definir_reservation_internet_ignoree, rcode, statut, ignoree=ignoree)
        except ErreurImportInternet as erreur:
            ui.notify(str(erreur), type="warning")
        await actualiser_liste()

    async def changer_ignoree(evenement) -> None:
        ligne = evenement.args
        await enregistrer_etat_ignore(
            ligne["rcode"], StatutReservationInternet(ligne["statut_cle"]), ignoree=not ligne["ignoree"]
        )

    async def informer_fiche_absente(rcode: int) -> None:
        with ui.dialog() as dialogue, ui.card().classes("w-[28rem] gap-3 p-5"):
            ui.label("Réservation introuvable").classes("text-base font-semibold")
            ui.label(f"Aucune réservation ne correspond au Rcode {rcode}. Vous pouvez ignorer cette annulation.")
            with ui.row().classes("w-full justify-end gap-2"):
                ui.button("Retour", on_click=lambda: dialogue.submit(False)).props("flat color=ardoise")
                ui.button("Ignorer", on_click=lambda: dialogue.submit(True))
        try:
            ignorer = await dialogue
        finally:
            dialogue.delete()
        if ignorer:
            await enregistrer_etat_ignore(rcode, StatutReservationInternet.annulation, ignoree=True)

    async def gerer_action(evenement) -> None:
        ligne = evenement.args
        if ligne.get("statut_cle") == StatutReservationInternet.nouvelle.value:
            ui.navigate.to(f"{CHEMIN_RESERVATIONS_INTERNET}/ajouter/{ligne['rcode']}")
        elif ligne.get("statut_cle") == StatutReservationInternet.modification.value:
            ui.navigate.to(f"{CHEMIN_RESERVATIONS_INTERNET}/modifier/{ligne['rcode']}")
        elif ligne.get("statut_cle") == StatutReservationInternet.annulation.value:
            try:
                reservation_id = await run_io(traiter_annulation_internet, ligne["rcode"])
            except ErreurImportInternet as erreur:
                ui.notify(str(erreur), type="warning")
                await actualiser_liste()
                return
            if reservation_id is None:
                await informer_fiche_absente(ligne["rcode"])
            else:
                reservation_uuid = await run_io(uuid_reservation, reservation_id)
                ui.navigate.to(f"/reservations/{reservation_uuid or reservation_id}")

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

        with ui.card().props("flat bordered").classes("w-full rounded-lg p-0 gap-0"):
            with ui.row().classes("w-full items-center justify-between gap-3 px-4 py-3 border-b border-slate-200"):
                compteur = ui.label(_texte_en_attente(lignes)).classes("text-sm text-ardoise")
                afficher_ignorees = ui.switch(
                    "Afficher les réservations ignorées", on_change=lambda: contenu.refresh()
                ).classes("text-sm")
                recherche = (
                    ui.input(placeholder="Rechercher un client, un rcode, un canal…")
                    .props("clearable")
                    .classes("w-full sm:w-96")
                )
                with recherche.add_slot("prepend"):
                    ui.icon("search", size="1.1rem")

            @ui.refreshable
            def contenu() -> None:
                lignes_visibles = [ligne for ligne in lignes if afficher_ignorees.value or not ligne["ignoree"]]
                if not lignes_visibles:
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
                        rows=[_ligne_tableau(ligne) for ligne in lignes_visibles],
                        row_key="rcode",
                        pagination=50,
                    )
                    .props("dense flat no-results-label='Aucune réservation ne correspond'")
                    .classes("w-full")
                )
                tableau.add_slot("body-cell-statut", BADGE_STATUT)
                tableau.add_slot("body-cell-action", BOUTONS_ACTION)
                tableau.on("action-reservation", gerer_action)
                tableau.on("changer-ignoree", changer_ignoree)
                recherche.bind_value_to(tableau, "filter")

            contenu()
