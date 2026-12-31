import asyncio

from nicegui import app, ui

from ma_receptionniste.auth import est_admin_hotel_courant
from ma_receptionniste.consultations import uuid_reservation
from ma_receptionniste.facturation import format_euros
from ma_receptionniste.models import LiaisonWubook
from ma_receptionniste.pages.composants.reservations_internet import suivre_reservations_internet
from ma_receptionniste.pages.layout import CHEMIN_ABONNEMENT, CHEMIN_RESERVATIONS_INTERNET, etat_vide, page
from ma_receptionniste.pages.theme import date_courte, date_heure
from ma_receptionniste.reservations_internet import (
    ErreurImportInternet,
    QuotaWubookAtteint,
    StatutReservationInternet,
    definir_reservation_internet_ignoree,
    lister_reservations_internet,
    telecharger_reservations_wubook,
    traiter_annulation_internet,
)
from ma_receptionniste.tenant import exiger_hotel_id, run_io
from ma_receptionniste.wubook import ImportWubookImpossible, liaison_wubook_hotel

COLONNES = [
    {
        "name": "statut",
        "label": "Statut",
        "field": "statut",
        "align": "left",
        "sortable": True,
        "classes": "w-px",
        "headerClasses": "whitespace-nowrap",
    },
    {
        "name": "rcode",
        "label": "Rcode",
        "field": "rcode_affiche",
        "align": "left",
        "sortable": True,
        "classes": "w-px",
        "headerClasses": "whitespace-nowrap",
    },
    {
        "name": "client",
        "label": "Client",
        "field": "client",
        "align": "left",
        "sortable": True,
        "headerClasses": "whitespace-nowrap",
    },
    {
        "name": "canal",
        "label": "Canal",
        "field": "canal",
        "align": "left",
        "sortable": True,
        "classes": "w-px whitespace-nowrap",
        "headerClasses": "whitespace-nowrap",
    },
    {
        "name": "chambres",
        "label": "Chambres",
        "field": "chambres",
        "align": "left",
        "headerClasses": "whitespace-nowrap",
    },
    {
        "name": "sejour",
        "label": "Séjour",
        "field": "sejour",
        "align": "left",
        "headerClasses": "whitespace-nowrap",
    },
    {
        "name": "total",
        "label": "Montant TTC",
        "field": "total",
        "align": "right",
        "classes": "w-px whitespace-nowrap",
        "headerClasses": "whitespace-nowrap",
    },
    {
        "name": "action",
        "label": "Action",
        "field": "action_label",
        "align": "right",
        "headerClasses": "whitespace-nowrap",
    },
]

ACTIONS_STATUT = {
    StatutReservationInternet.nouvelle: ("Ajouter", "positive"),
    StatutReservationInternet.modification: ("Modifier", "warning"),
    StatutReservationInternet.annulation: ("Annuler", "negative"),
}

ENTETE_TABLEAU = """
<q-tr :props="props" class="res-internet-desktop">
  <q-th v-for="col in props.cols" :key="col.name" :props="props">{{ col.label }}</q-th>
</q-tr>
<tr class="res-internet-mobile res-internet-mobile-entete">
  <th class="text-left res-internet-th-sous">
    <div class="flex items-center justify-between gap-2">
      <button type="button" class="res-internet-tri" :class="props.colsMap.statut.__thClass"
              @click="props.sort('statut')">
        Statut
        <q-icon name="arrow_upward" :class="props.colsMap.statut.__iconClass" />
      </button>
      <button type="button" class="res-internet-tri" :class="props.colsMap.rcode.__thClass"
              @click="props.sort('rcode')">
        Rcode
        <q-icon name="arrow_upward" :class="props.colsMap.rcode.__iconClass" />
      </button>
    </div>
  </th>
  <th rowspan="3" class="text-right align-middle w-px whitespace-nowrap res-internet-th-action">Action</th>
</tr>
<tr class="res-internet-mobile res-internet-mobile-entete">
  <th class="text-left res-internet-th-sous">
    <div class="flex flex-wrap items-center gap-x-1.5 gap-y-0.5">
      <button type="button" class="res-internet-tri" :class="props.colsMap.client.__thClass"
              @click="props.sort('client')">
        Client
        <q-icon name="arrow_upward" :class="props.colsMap.client.__iconClass" />
      </button>
      <span class="text-slate-300">·</span>
      <button type="button" class="res-internet-tri" :class="props.colsMap.canal.__thClass"
              @click="props.sort('canal')">
        Canal
        <q-icon name="arrow_upward" :class="props.colsMap.canal.__iconClass" />
      </button>
      <span class="text-slate-300">·</span>
      <span>Chambres</span>
    </div>
  </th>
</tr>
<tr class="res-internet-mobile res-internet-mobile-entete">
  <th class="text-left res-internet-th-fin">
    <div class="flex items-center justify-between gap-2">
      <span>Séjour</span>
      <span>Montant TTC</span>
    </div>
  </th>
</tr>
"""

CORPS_TABLEAU = """
<q-tr :props="props" class="res-internet-desktop">
  <q-td key="statut" :props="props">
    <div class="flex flex-col items-start gap-1">
      <q-badge :color="props.row.couleur + '-soft'" :text-color="props.row.couleur"
               :label="props.row.statut" class="px-2 py-1 font-medium whitespace-nowrap" />
      <q-badge v-if="props.row.ignoree" color="ardoise-soft" text-color="ardoise"
               label="Ignorée" class="px-2 py-1 font-medium whitespace-nowrap" />
    </div>
  </q-td>
  <q-td key="rcode" :props="props">
    <div class="leading-tight whitespace-nowrap">{{ props.row.rcode }}</div>
    <div v-if="props.row.remplace_rcode" class="text-xs text-ardoise leading-tight whitespace-nowrap">
      remplace {{ props.row.remplace_rcode }}
    </div>
  </q-td>
  <q-td key="client" :props="props">
    <div class="min-w-[7.5rem] max-w-[16rem] leading-snug" style="overflow-wrap: anywhere">
      {{ props.row.client }}
    </div>
  </q-td>
  <q-td key="canal" :props="props">{{ props.row.canal }}</q-td>
  <q-td key="chambres" :props="props">
    <div class="min-w-[9.5rem] max-w-[22rem] leading-snug" style="overflow-wrap: anywhere">
      {{ props.row.chambres }}
    </div>
  </q-td>
  <q-td key="sejour" :props="props">
    <div class="flex flex-wrap items-baseline gap-x-1 leading-tight">
      <span class="whitespace-nowrap">{{ props.row.arrivee }}</span>
      <span v-if="props.row.depart" class="whitespace-nowrap text-ardoise">→ {{ props.row.depart }}</span>
    </div>
    <div v-if="props.row.nuits" class="text-xs text-ardoise leading-tight whitespace-nowrap">
      {{ props.row.nuits }} nuit{{ props.row.nuits > 1 ? 's' : '' }}
    </div>
  </q-td>
  <q-td key="total" :props="props">{{ props.row.total }}</q-td>
  <q-td key="action" :props="props">
    <div class="flex flex-wrap justify-end gap-1.5">
      <q-btn v-if="!props.row.ignoree" dense unelevated no-caps :color="props.row.action_couleur"
             :label="props.row.action_label" class="px-2.5 font-medium"
             @click="$parent.$emit('action-reservation', props.row)" />
      <q-btn dense flat no-caps color="ardoise"
             :label="props.row.ignoree ? 'Réactiver' : 'Ignorer'" class="px-2.5 font-medium"
             @click="$parent.$emit('changer-ignoree', props.row)" />
    </div>
  </q-td>
</q-tr>
<q-tr :props="props" class="res-internet-mobile">
  <td class="text-left align-top res-internet-td-infos">
    <div class="flex flex-col gap-1.5 min-w-0">
      <div class="flex flex-wrap items-center justify-between gap-x-2 gap-y-1">
        <div class="flex flex-wrap items-center gap-1">
          <q-badge :color="props.row.couleur + '-soft'" :text-color="props.row.couleur"
                   :label="props.row.statut" class="px-2 py-0.5 font-medium whitespace-nowrap" />
          <q-badge v-if="props.row.ignoree" color="ardoise-soft" text-color="ardoise"
                   label="Ignorée" class="px-2 py-0.5 font-medium whitespace-nowrap" />
        </div>
        <div class="text-right leading-tight">
          <span class="font-medium whitespace-nowrap">{{ props.row.rcode }}</span>
          <div v-if="props.row.remplace_rcode" class="text-[11px] text-ardoise whitespace-nowrap">
            remplace {{ props.row.remplace_rcode }}
          </div>
        </div>
      </div>
      <div class="flex flex-wrap items-baseline gap-x-1.5 gap-y-0.5 leading-snug"
           style="overflow-wrap: anywhere">
        <span class="font-medium text-slate-900">{{ props.row.client }}</span>
        <span class="text-slate-300">·</span>
        <span class="text-xs text-ardoise whitespace-nowrap">{{ props.row.canal }}</span>
        <span class="text-slate-300">·</span>
        <span class="text-xs text-slate-700">{{ props.row.chambres }}</span>
      </div>
      <div class="flex flex-wrap items-baseline justify-between gap-x-2 gap-y-0.5 leading-tight">
        <div class="flex flex-wrap items-baseline gap-x-1">
          <span class="whitespace-nowrap">{{ props.row.arrivee }}</span>
          <span v-if="props.row.depart" class="whitespace-nowrap text-ardoise">→ {{ props.row.depart }}</span>
          <span v-if="props.row.nuits" class="text-xs text-ardoise whitespace-nowrap">
            ({{ props.row.nuits }} nuit{{ props.row.nuits > 1 ? 's' : '' }})
          </span>
        </div>
        <span class="font-semibold text-slate-900 whitespace-nowrap">{{ props.row.total }}</span>
      </div>
    </div>
  </td>
  <td class="text-right align-middle w-px res-internet-td-action">
    <div class="flex flex-col items-stretch gap-1.5">
      <q-btn v-if="!props.row.ignoree" dense unelevated no-caps :color="props.row.action_couleur"
             :label="props.row.action_label" class="px-2.5 font-medium whitespace-nowrap"
             @click="$parent.$emit('action-reservation', props.row)" />
      <q-btn dense flat no-caps color="ardoise"
             :label="props.row.ignoree ? 'Réactiver' : 'Ignorer'"
             class="px-2.5 font-medium whitespace-nowrap"
             @click="$parent.$emit('changer-ignoree', props.row)" />
    </div>
  </td>
</q-tr>
"""


def _ligne_tableau(reservation: dict) -> dict:
    remplace = reservation["remplace_rcode"]
    rcode_affiche = f"{reservation['rcode']} (remplace {remplace})" if remplace else str(reservation["rcode"])
    action_label, action_couleur = ACTIONS_STATUT[reservation["statut"]]
    arrivee = date_courte(reservation["date_debut"])
    depart = date_courte(reservation["date_fin"])
    return {
        "rcode": reservation["rcode"],
        "remplace_rcode": remplace,
        "rcode_affiche": rcode_affiche,
        "statut_cle": reservation["statut"].value,
        "statut": reservation["statut_label"],
        "couleur": reservation["couleur"],
        "ignoree": reservation["ignoree"],
        "client": reservation["client"],
        "canal": reservation["canal"],
        "chambres": reservation["chambres"],
        "arrivee": arrivee,
        "depart": depart,
        "sejour": f"{arrivee} → {depart}" if arrivee and depart else arrivee or depart,
        "nuits": reservation["nuits"] or "",
        "total": format_euros(reservation["montant_centimes"]),
        "action_label": action_label,
        "action_couleur": action_couleur,
    }


def _texte_telechargement(telecharge_le) -> str:
    if telecharge_le is None:
        return "Aucun téléchargement effectué"
    return f"Dernier téléchargement : {date_heure(telecharge_le)}"


CLE_FLASH_RESERVATION_WUBOOK = "flash_reservation_wubook"


def _texte_en_attente(lignes: list[dict]) -> str:
    total = sum(not ligne["ignoree"] for ligne in lignes)
    return f"{total} réservation{'s' if total > 1 else ''} en attente"


def page_prendre_abonnement() -> None:
    requete = getattr(ui.context.client, "request", None)
    ctx = getattr(requete.state, "auth_context", None) if requete is not None else None
    est_admin = ctx.est_admin_hotel if ctx is not None else est_admin_hotel_courant()
    with page(CHEMIN_RESERVATIONS_INTERNET, "Prendre abonnement", responsive=True):
        with ui.card().props("flat bordered").classes("w-full max-w-2xl rounded-lg p-4 sm:p-6 gap-4"):
            ui.label(
                "Les réservations internet arrivent par le Channel Manager, inclus dans l'abonnement."
            ).classes("text-sm text-slate-700 [overflow-wrap:anywhere]")
            if est_admin:
                ui.button(
                    "Voir l'abonnement",
                    icon="workspace_premium",
                    on_click=lambda: ui.navigate.to(CHEMIN_ABONNEMENT),
                ).props("no-caps").classes("self-start").mark("voir-abonnement")
            else:
                ui.label(
                    "Demandez à l'administrateur de votre hôtel de prendre l'abonnement."
                ).classes("text-sm text-ardoise [overflow-wrap:anywhere]")


@ui.page(CHEMIN_RESERVATIONS_INTERNET)
async def reservations_internet() -> None:
    hotel_id = exiger_hotel_id()
    liaison = await run_io(liaison_wubook_hotel, hotel_id)
    if liaison is None:
        return
    if liaison == LiaisonWubook.aucune:
        page_prendre_abonnement()
        return
    lignes, telecharge_le = await run_io(lister_reservations_internet, afficher_ignorees=True)
    telechargement_en_cours = False
    verrou_actualisation = asyncio.Lock()

    async def actualiser_liste() -> None:
        nonlocal lignes, telecharge_le
        async with verrou_actualisation:
            resultat = await run_io(lister_reservations_internet, afficher_ignorees=True)
            if resultat is None:
                return
            nouvelles_lignes, nouvelle_date = resultat
            if (nouvelles_lignes, nouvelle_date) == (lignes, telecharge_le):
                return
            lignes, telecharge_le = nouvelles_lignes, nouvelle_date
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
        except QuotaWubookAtteint as erreur:
            ui.notify(str(erreur), type="warning")
            return
        except ImportWubookImpossible as erreur:
            ui.notify(str(erreur), type="negative")
            return
        finally:
            telechargement_en_cours = False
            bouton_telecharger.enable()
        ui.notify(
            f"{total} réservation{'s' if total > 1 else ''} téléchargée{'s' if total > 1 else ''} "
            "depuis le Channel Manager",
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
        with ui.dialog() as dialogue, ui.card().classes("w-[28rem] max-w-full gap-3 p-5"):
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
        ui.query(".nicegui-content").classes("page-reservations-internet")
        with ui.card().props("flat bordered").classes("w-full min-w-0 max-w-full rounded-lg px-4 py-3"):
            with ui.row().classes("w-full items-center justify-between gap-3"):
                with ui.row().classes("items-center gap-3 min-w-0"):
                    ui.icon("cloud_download", size="1.25rem").classes("text-primary shrink-0")
                    libelle_telechargement = ui.label(_texte_telechargement(telecharge_le)).classes(
                        "text-sm text-ardoise"
                    )
                bouton_telecharger = ui.button(
                    "Télécharger les réservations",
                    icon="download",
                    on_click=telecharger,
                ).mark("telecharger-reservations")

        with ui.card().props("flat bordered").classes("w-full min-w-0 max-w-full rounded-lg p-0 gap-0 overflow-hidden"):
            with ui.row().classes("w-full items-center justify-between gap-3 px-4 py-3 border-b border-slate-200"):
                compteur = ui.label(_texte_en_attente(lignes)).classes("text-sm text-ardoise")
                afficher_ignorees = ui.switch(
                    "Afficher les réservations ignorées", on_change=lambda: contenu.refresh()
                ).classes("text-sm")
                recherche = (
                    ui.input(placeholder="Rechercher un client, un rcode, un canal…")
                    .props("clearable")
                    .classes("w-full sm:w-80 md:w-96 max-w-full")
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
                            "Cliquez sur « Télécharger les réservations » pour récupérer les réservations "
                            "Channel Manager.",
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
                    .props("dense flat wrap-cells no-results-label='Aucune réservation ne correspond'")
                    .classes("w-full max-w-full tableau-reservations-internet")
                )
                tableau.add_slot("header", ENTETE_TABLEAU)
                tableau.add_slot("body", CORPS_TABLEAU)
                tableau.on("action-reservation", gerer_action)
                tableau.on("changer-ignoree", changer_ignoree)
                recherche.bind_value_to(tableau, "filter")

            contenu()

    suivre_reservations_internet(hotel_id, actualiser_liste)

    flash = app.storage.user.pop(CLE_FLASH_RESERVATION_WUBOOK, None)
    if isinstance(flash, (list, tuple)) and len(flash) == 2 and flash[0]:
        ui.notify(str(flash[0]), type=str(flash[1]))
