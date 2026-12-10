import asyncio
import unicodedata
from collections.abc import Awaitable, Callable
from datetime import date, timedelta

from nicegui import app, ui

from ma_receptionniste.dashboard import (
    PERIODES_PILOTAGE,
    charger_dashboard_exploitation,
    charger_dashboard_pilotage,
)
from ma_receptionniste.facturation import aujourd_hui_hotel, format_euros
from ma_receptionniste.models import StatutReservation
from ma_receptionniste.pages.evenements import formater_periode_incluse
from ma_receptionniste.pages.layout import CHEMIN_EVENEMENTS, CHEMIN_RESERVATIONS_INTERNET, etat_vide, page
from ma_receptionniste.pages.theme import JOURS, couleur_texte_lisible, date_courte, date_heure, date_longue
from ma_receptionniste.saisie import basculer_etat, enregistrer_fiche
from ma_receptionniste.tenant import run_io

_COLONNES_PAR_ONGLET: dict[str, list[dict]] = {
    "arrivees": [
        {"name": "heure", "label": "Heure", "field": "heure", "align": "left", "sortable": True},
        {"name": "client", "label": "Client", "field": "client", "align": "left", "sortable": True},
        {"name": "chambres", "label": "Chambres", "field": "chambres", "align": "left", "sortable": True},
        {"name": "personnes", "label": "Pers.", "field": "personnes", "align": "right", "sortable": True},
        {"name": "nuits", "label": "Nuits", "field": "nuits", "align": "right", "sortable": True},
        {"name": "canal", "label": "Canal", "field": "canal", "align": "left", "sortable": True},
        {"name": "etiquettes", "label": "Étiquettes", "field": "etiquettes_texte", "align": "left"},
        {"name": "solde", "label": "Solde", "field": "solde_centimes", "align": "right", "sortable": True},
        {"name": "statut", "label": "Statut", "field": "statut", "align": "left", "sortable": True},
    ],
    "departs": [
        {"name": "heure", "label": "Heure", "field": "heure", "align": "left", "sortable": True},
        {"name": "client", "label": "Client", "field": "client", "align": "left", "sortable": True},
        {"name": "chambres", "label": "Chambres", "field": "chambres", "align": "left", "sortable": True},
        {"name": "personnes", "label": "Pers.", "field": "personnes", "align": "right", "sortable": True},
        {"name": "canal", "label": "Canal", "field": "canal", "align": "left", "sortable": True},
        {"name": "facture", "label": "Facture", "field": "facture_texte", "align": "left", "sortable": True},
        {"name": "solde", "label": "Solde", "field": "solde_centimes", "align": "right", "sortable": True},
        {"name": "statut", "label": "Statut", "field": "statut", "align": "left", "sortable": True},
        {"name": "action", "label": "Action", "field": "id", "align": "right"},
    ],
    "en_maison": [
        {"name": "mouvement", "label": "Mouvement", "field": "mouvement", "align": "left", "sortable": True},
        {"name": "client", "label": "Client", "field": "client", "align": "left", "sortable": True},
        {"name": "chambres", "label": "Chambres", "field": "chambres", "align": "left", "sortable": True},
        {"name": "depart", "label": "Départ", "field": "depart", "align": "left", "sortable": True},
        {"name": "personnes", "label": "Pers.", "field": "personnes", "align": "right", "sortable": True},
        {"name": "canal", "label": "Canal", "field": "canal", "align": "left", "sortable": True},
        {"name": "etiquettes", "label": "Étiquettes", "field": "etiquettes_texte", "align": "left"},
        {"name": "solde", "label": "Solde", "field": "solde_centimes", "align": "right", "sortable": True},
        {"name": "statut", "label": "Statut", "field": "statut", "align": "left", "sortable": True},
    ],
    "tous": [
        {"name": "mouvement", "label": "Aujourd'hui", "field": "mouvement", "align": "left", "sortable": True},
        {"name": "heure", "label": "Heure", "field": "heure", "align": "left", "sortable": True},
        {"name": "client", "label": "Client", "field": "client", "align": "left", "sortable": True},
        {"name": "chambres", "label": "Chambres", "field": "chambres", "align": "left", "sortable": True},
        {"name": "arrivee", "label": "Arrivée", "field": "arrivee", "align": "left", "sortable": True},
        {"name": "depart", "label": "Départ", "field": "depart", "align": "left", "sortable": True},
        {"name": "canal", "label": "Canal", "field": "canal", "align": "left", "sortable": True},
        {"name": "solde", "label": "Solde", "field": "solde_centimes", "align": "right", "sortable": True},
        {"name": "statut", "label": "Statut", "field": "statut", "align": "left", "sortable": True},
    ],
}

_SLOT_CLIENT = """
<q-td :props="props">
  <div class="font-medium text-slate-800">{{ props.row.client }}</div>
  <div v-if="props.row.notes_apercu" class="text-xs text-ardoise truncate max-w-[260px]">
    {{ props.row.notes_apercu }}
  </div>
</q-td>
"""

_SLOT_CHAMBRES = """
<q-td :props="props">
  <div v-if="props.row.chambres_details.length" class="flex flex-wrap gap-1">
    <q-badge v-for="ch in props.row.chambres_details" :key="ch.id"
             :color="ch.prete ? 'positive-soft' : 'warning-soft'"
             :text-color="ch.prete ? 'positive' : 'warning'"
             :label="ch.nom"
             class="px-2 py-0.5 font-medium" />
  </div>
  <span v-else class="text-ardoise">—</span>
</q-td>
"""

_SLOT_ETIQUETTES = """
<q-td :props="props">
  <div v-if="props.row.etiquettes.length" class="flex flex-wrap gap-1">
    <span v-for="et in props.row.etiquettes" :key="et.id"
          class="px-2 py-0.5 rounded-full text-xs font-semibold leading-tight"
          :style="{ backgroundColor: et.couleur, color: et.texte_couleur }">
      {{ et.nom }}
    </span>
  </div>
  <span v-else class="text-ardoise">—</span>
</q-td>
"""

_SLOT_SOLDE = """
<q-td :props="props">
  <span :class="props.row.solde_centimes > 0 ? 'text-negative font-semibold' : 'text-positive'">
    {{ props.row.solde_affiche }}
  </span>
</q-td>
"""

_SLOT_FACTURE = """
<q-td :props="props">
  <q-badge v-if="props.row.facture_emise" color="positive-soft" text-color="positive" label="Émise"
           class="px-2 py-0.5 font-medium" />
  <q-badge v-else-if="props.row.total_centimes > 0" color="warning-soft" text-color="warning" label="À émettre"
           class="px-2 py-0.5 font-medium" />
  <span v-else class="text-ardoise">—</span>
</q-td>
"""

_SLOT_STATUT = """
<q-td :props="props">
  <div class="flex items-center gap-1.5">
    <q-badge :color="props.row.couleur + '-soft'" :text-color="props.row.couleur" :label="props.value"
             class="px-2 py-1 font-medium" />
    <q-badge v-if="props.row.arrivee_badge" :color="props.row.arrive ? 'positive-soft' : 'ardoise-soft'"
             :text-color="props.row.arrive ? 'positive' : 'ardoise'" :label="props.row.arrivee_badge"
             class="px-1.5 py-0.5 text-xs" />
  </div>
</q-td>
"""

_SLOT_ACTION_DEPART = """
<q-td :props="props">
  <q-btn v-if="props.row.peut_checkout" dense unelevated no-caps size="sm" color="primary" label="Check-out"
         class="px-2.5 font-medium" @click.stop="$parent.$emit('checkout', props.row)" />
  <span v-else-if="props.row.statut_code !== 'parti'" class="text-xs text-ardoise">Multi-séjours</span>
  <span v-else class="text-xs text-ardoise">—</span>
</q-td>
"""

_BADGES_MENAGE: dict[str, tuple[str, str]] = {
    "enchainement": ("negative", "negative-soft"),
    "arrivee": ("primary", "primary-soft"),
    "depart": ("accent", "accent-soft"),
    "recouche": ("secondary", "secondary-soft"),
    "bloquee": ("negative", "negative-soft"),
    "libre": ("ardoise", "ardoise-soft"),
}


def _normaliser_recherche(texte: str) -> str:
    return "".join(
        caractere
        for caractere in unicodedata.normalize("NFD", texte.casefold())
        if not unicodedata.combining(caractere)
    )


def _format_pourcent(valeur: float) -> str:
    return f"{valeur:.1f}\u00a0%".replace(".", ",")


def _jour_court_fr(jour: date) -> str:
    return f"{JOURS[jour.weekday()][:3].capitalize()} {jour.strftime('%d/%m')}"


def _ligne_tableau(reservation: dict, onglet: str) -> dict:
    mouvement = reservation["mouvement"]
    if onglet == "arrivees":
        heure = reservation["heure_check_in"] or "—"
    elif onglet == "departs":
        heure = reservation["heure_check_out"] or "—"
    elif "Départ" in mouvement and "Arrivée" not in mouvement:
        heure = reservation["heure_check_out"] or "—"
    else:
        heure = reservation["heure_check_in"] or reservation["heure_check_out"] or "—"

    etiquettes = [
        {**item, "texte_couleur": couleur_texte_lisible(item["couleur"])} for item in reservation["etiquettes"]
    ]
    arrivee_badge = None
    if onglet in ("arrivees", "tous") and reservation["nb_sejours_arrivee"] > 0:
        if reservation["arrive"]:
            arrivee_badge = "Arrivé"
        elif reservation["nb_sejours_arrivee"] > 1:
            arrivee_badge = f"{reservation['nb_sejours_arrives']}/{reservation['nb_sejours_arrivee']}"

    if reservation["facture_emise"]:
        facture_texte = "Émise"
    elif reservation["total_centimes"] > 0:
        facture_texte = "À émettre"
    else:
        facture_texte = ""

    return {
        "id": reservation["id"],
        "uuid": reservation["uuid"],
        "client": reservation["client"],
        "canal": reservation["canal"],
        "chambres": reservation["chambres"] or "—",
        "chambres_details": reservation["chambres_details"],
        "arrivee": reservation["date_debut"].isoformat(),
        "depart": reservation["date_fin"].isoformat(),
        "arrivee_affichee": date_courte(reservation["date_debut"]),
        "depart_affiche": date_courte(reservation["date_fin"]),
        "nuits": reservation["nuits"],
        "personnes": reservation["personnes"],
        "heure": heure,
        "mouvement": mouvement,
        "statut": reservation["statut_libelle"],
        "statut_code": reservation["statut"].value,
        "couleur": reservation["statut_couleur"],
        "arrive": reservation["arrive"],
        "arrivee_badge": arrivee_badge,
        "etiquettes": etiquettes,
        "etiquettes_texte": " ".join(item["nom"] for item in etiquettes),
        "solde_centimes": reservation["solde_centimes"],
        "solde_affiche": format_euros(reservation["solde_centimes"]),
        "total_centimes": reservation["total_centimes"],
        "facture_emise": reservation["facture_emise"],
        "facture_texte": facture_texte,
        "notes_apercu": reservation["notes_apercu"] or "",
        "peut_checkout": reservation["peut_checkout"],
    }


def _classes_carte_menage(prete: bool, categorie: str) -> str:
    bordure = (
        "border-emerald-200 bg-emerald-50/40 hover:bg-emerald-50"
        if prete
        else (
            "border-rose-300 bg-rose-50/60 hover:bg-rose-50"
            if categorie == "enchainement"
            else "border-amber-200 bg-amber-50/40 hover:bg-amber-50"
        )
    )
    return f"rounded-lg border {bordure} p-2.5 cursor-pointer transition-colors"


def _props_badge_etat_menage(prete: bool) -> str:
    return f"color={'positive-soft' if prete else 'warning-soft'} text-color={'positive' if prete else 'warning'}"


def _chambres_filtrees_menage(etage_info: dict, filtre: str) -> list[dict]:
    return [
        ch
        for ch in etage_info["chambres"]
        if filtre == "toutes"
        or (filtre == "non_pretes" and not ch["prete"])
        or (filtre == "prioritaires" and ch["categorie"] in ("enchainement", "arrivee", "depart"))
    ]


def _etat_kpi_alertes(ind: dict) -> tuple[str, str, str]:
    couleur = (
        "negative" if ind["nb_alertes_critiques"] > 0 else ("warning" if ind["nb_alertes_total"] > 0 else "positive")
    )
    sous_texte = (
        f"{ind['nb_alertes_critiques']} critique{'s' if ind['nb_alertes_critiques'] > 1 else ''}"
        if ind["nb_alertes_total"] > 0
        else "R.A.S."
    )
    icone = "notifications_active" if ind["nb_alertes_total"] > 0 else "verified"
    return sous_texte, icone, couleur


def _carte_kpi(
    libelle: str,
    valeur: str | int,
    sous_texte: str,
    icone: str,
    couleur: str,
    marque: str,
) -> Callable[..., None]:
    def _classes_badge(c: str) -> str:
        return f"rounded-lg p-2 bg-{c}-soft text-{c} flex shrink-0"

    with ui.card().props("flat bordered").classes("flex-row items-center gap-3 px-4 py-3 rounded-lg").mark(marque):
        badge_icone = ui.element("div").classes(_classes_badge(couleur))
        with badge_icone:
            el_icone = ui.icon(icone, size="1.25rem")
        with ui.column().classes("gap-0 min-w-0"):
            el_valeur = ui.label(str(valeur)).classes("text-2xl font-semibold leading-none tabular-nums truncate")
            ui.label(libelle).classes("text-xs font-medium text-slate-700 mt-1")
            el_sous_texte = ui.label(sous_texte).classes("text-[11px] text-ardoise truncate")

    def maj(
        nouvelle_valeur: str | int,
        nouveau_sous_texte: str,
        *,
        nouvelle_icone: str | None = None,
        nouvelle_couleur: str | None = None,
    ) -> None:
        el_valeur.set_text(str(nouvelle_valeur))
        el_sous_texte.set_text(nouveau_sous_texte)
        if nouvelle_icone is not None:
            el_icone.set_name(nouvelle_icone)
        if nouvelle_couleur is not None:
            badge_icone.classes(replace=_classes_badge(nouvelle_couleur))

    return maj


@ui.page("/dashboard")
async def dashboard() -> None:
    aujourd_hui = await run_io(aujourd_hui_hotel)
    if aujourd_hui is None or ui.context.client.is_deleted:
        return
    etat: dict = {
        "onglet": "exploitation",
        "jour": aujourd_hui,
        "sous_onglet": "arrivees",
        "recherche": "",
        "filtre_menage": "toutes",
        "onglet_prestations": "jour",
        "periode": "mois_en_cours",
    }
    verrou_action = asyncio.Lock()
    checkout_cible: dict = {"ligne": None}
    maj_exploitation_menage: dict[str, Callable[[dict], Awaitable[None]] | None] = {"fn": None}

    with page("/dashboard", "Dashboard"):
        # Dialogue de confirmation de check-out si un solde reste dû
        with (
            ui.dialog().mark("dialogue-confirmation-checkout") as dialogue_checkout,
            ui.card().classes("w-[28rem] max-w-full gap-3 p-5"),
        ):
            titre_checkout = ui.label("Confirmer le départ ?").classes("text-base font-semibold")
            message_checkout = ui.label("").classes("text-sm text-slate-700")
            with ui.row().classes("w-full justify-end gap-2 mt-2"):
                ui.button("Annuler", on_click=dialogue_checkout.close).props("flat color=ardoise")
                bouton_fiche_checkout = ui.button(
                    "Ouvrir la fiche",
                    on_click=lambda: (
                        ui.navigate.to(f"/reservations/{checkout_cible['ligne']['uuid']}")
                        if checkout_cible["ligne"]
                        else None
                    ),
                ).props("outline color=primary")
                bouton_fiche_checkout.set_visibility(True)

                async def confirmer_checkout_impaye() -> None:
                    ligne = checkout_cible["ligne"]
                    dialogue_checkout.close()
                    if ligne is not None:
                        await _executer_checkout(ligne["id"])

                ui.button("Confirmer le départ", color="primary", on_click=confirmer_checkout_impaye).mark(
                    "confirmer-checkout"
                )

        # Barre d'onglets principaux et contrôles contextuels
        with ui.card().props("flat bordered").classes("w-full rounded-lg px-4 py-2"):
            with ui.row().classes("w-full items-center justify-between gap-3 flex-wrap"):
                with ui.tabs(value="exploitation").props(
                    "dense no-caps inline-label active-color=primary indicator-color=primary"
                ) as onglets_principaux:
                    ui.tab("exploitation", "Exploitation / Jour J", icon="today").mark("onglet-exploitation")
                    ui.tab("pilotage", "Pilotage / Stats", icon="insights").mark("onglet-pilotage")

                with ui.row().classes("items-center gap-2 flex-wrap") as barre_exploitation:
                    btn_hier = (
                        ui.button("Hier", on_click=lambda: changer_jour(aujourd_hui - timedelta(days=1)))
                        .props("dense")
                        .mark("jour-hier")
                    )
                    btn_auj = (
                        ui.button("Aujourd'hui", on_click=lambda: changer_jour(aujourd_hui))
                        .props("dense")
                        .mark("jour-aujourdhui")
                    )
                    btn_demain = (
                        ui.button("Demain", on_click=lambda: changer_jour(aujourd_hui + timedelta(days=1)))
                        .props("dense")
                        .mark("jour-demain")
                    )
                    ui.button(
                        icon="chevron_left",
                        on_click=lambda: changer_jour(etat["jour"] - timedelta(days=1)),
                    ).props("flat round dense color=ardoise").mark("jour-precedent")
                    with (
                        ui.button(date_longue(etat["jour"]), icon="calendar_today")
                        .props("outline dense color=ardoise")
                        .classes("first-letter:uppercase")
                        .mark("bouton-calendrier-jour") as btn_calendrier
                    ):
                        with ui.menu().mark("menu-calendrier-jour") as menu_calendrier:
                            calendrier_jour = ui.date(value=etat["jour"].isoformat()).mark("calendrier-jour")
                    ui.button(
                        icon="chevron_right",
                        on_click=lambda: changer_jour(etat["jour"] + timedelta(days=1)),
                    ).props("flat round dense color=ardoise").mark("jour-suivant")
                    ui.button(icon="refresh", on_click=lambda: vue_exploitation.refresh()).props(
                        "flat round dense color=ardoise"
                    ).tooltip("Actualiser").mark("actualiser-exploitation")

                with ui.row().classes("items-center gap-3 flex-wrap") as barre_pilotage:
                    ui.select(
                        PERIODES_PILOTAGE,
                        value=etat["periode"],
                        on_change=lambda e: changer_periode(e.value),
                    ).classes("w-52").mark("select-periode-pilotage")
                    libelle_plage_pilotage = ui.label("").classes("text-sm text-ardoise")
                    ui.button(icon="refresh", on_click=lambda: vue_pilotage.refresh()).props(
                        "flat round dense color=ardoise"
                    ).tooltip("Actualiser").mark("actualiser-pilotage")
                barre_pilotage.set_visibility(False)

        def _maj_controles_jour() -> None:
            j = etat["jour"]
            btn_calendrier.set_text(date_longue(j))
            calendrier_jour.set_value(j.isoformat())
            for bouton, cible in (
                (btn_hier, aujourd_hui - timedelta(days=1)),
                (btn_auj, aujourd_hui),
                (btn_demain, aujourd_hui + timedelta(days=1)),
            ):
                if j == cible:
                    bouton.props("color=primary unelevated", remove="outline")
                else:
                    bouton.props("outline color=ardoise", remove="unelevated")

        async def changer_jour(nouveau_jour: date) -> None:
            if etat["jour"] == nouveau_jour:
                return
            etat["jour"] = nouveau_jour
            _maj_controles_jour()
            await vue_exploitation.refresh()

        async def _sur_calendrier(evenement) -> None:
            valeur = evenement.value
            menu_calendrier.close()
            if not valeur:
                return
            try:
                nouveau_jour = date.fromisoformat(str(valeur))
            except ValueError:
                return
            await changer_jour(nouveau_jour)

        calendrier_jour.on_value_change(_sur_calendrier)

        async def changer_periode(nouvelle_periode: str) -> None:
            if not nouvelle_periode or etat["periode"] == nouvelle_periode:
                return
            etat["periode"] = nouvelle_periode
            if etat["onglet"] == "pilotage":
                await vue_pilotage.refresh()

        async def _executer_checkout(reservation_id: int) -> None:
            async with verrou_action:
                user_id = app.storage.user.get("user_id")
                await run_io(
                    enregistrer_fiche,
                    reservation_id,
                    user_id,
                    {"statut": StatutReservation.parti.value},
                )
            ui.notify("Départ enregistré", type="positive")
            await vue_exploitation.refresh()

        async def _demander_checkout(evenement) -> None:
            ligne = evenement.args
            if not ligne or not ligne.get("peut_checkout"):
                return
            if ligne.get("solde_centimes", 0) > 0:
                checkout_cible["ligne"] = ligne
                titre_checkout.set_text(f"Départ avec solde impayé · {ligne['client']}")
                message_checkout.set_text(
                    f"Il reste {ligne['solde_affiche']} à encaisser sur cette réservation. "
                    "Voulez-vous tout de même enregistrer le départ ?"
                )
                dialogue_checkout.open()
                return
            await _executer_checkout(int(ligne["id"]))

        async def _basculer_menage(chambre_id: int) -> None:
            async with verrou_action:
                nouvel_etat = await run_io(basculer_etat, chambre_id)
                if nouvel_etat is not None:
                    libelle = "Prête" if nouvel_etat.value == "pret" else "Non prête"
                    ui.notify(f"Chambre passée en « {libelle} »", type="positive")
                maj = maj_exploitation_menage["fn"]
                if maj is not None and etat["onglet"] == "exploitation":
                    jour_cible = etat["jour"]
                    nouvelles_donnees = await run_io(charger_dashboard_exploitation, jour_cible)
                    if nouvelles_donnees is None or ui.context.client.is_deleted:
                        return
                    if (
                        maj_exploitation_menage["fn"] is maj
                        and etat["onglet"] == "exploitation"
                        and etat["jour"] == jour_cible
                    ):
                        await maj(nouvelles_donnees)
                        return
            await vue_exploitation.refresh()

        @ui.refreshable
        async def vue_exploitation() -> None:
            if etat["onglet"] != "exploitation":
                maj_exploitation_menage["fn"] = None
                return
            donnees = await run_io(charger_dashboard_exploitation, etat["jour"])
            if donnees is None or ui.context.client.is_deleted:
                return
            _maj_controles_jour()
            ind = donnees["indicateurs"]

            # Ligne 1 : 6 cartes KPI
            with ui.element("div").classes("w-full grid grid-cols-2 md:grid-cols-3 lg:grid-cols-6 gap-3"):
                _carte_kpi(
                    "Arrivées",
                    ind["arrivees_total"],
                    f"{ind['arrivees_faites']} arrivée{'s' if ind['arrivees_faites'] > 1 else ''} · "
                    f"{ind['arrivees_restantes']} attendue{'s' if ind['arrivees_restantes'] > 1 else ''}",
                    "login",
                    "primary",
                    "kpi-arrivees",
                )
                _carte_kpi(
                    "Départs",
                    ind["departs_total"],
                    f"{ind['departs_faits']} parti{'s' if ind['departs_faits'] > 1 else ''} · "
                    f"{ind['departs_restants']} restant{'s' if ind['departs_restants'] > 1 else ''}",
                    "logout",
                    "accent",
                    "kpi-departs",
                )
                _carte_kpi(
                    "En cours",
                    ind["en_maison_chambres"],
                    f"{ind['en_maison_personnes']} pers. "
                    f"({ind['en_maison_adultes']} ad. · {ind['en_maison_enfants']} enf.)",
                    "hotel",
                    "secondary",
                    "kpi-en-cours",
                )
                _carte_kpi(
                    "Occupation",
                    _format_pourcent(ind["taux_occupation"]),
                    f"{ind['chambres_occupees']}/{ind['chambres_vendables']} vendables · "
                    f"{ind['chambres_libres']} libre{'s' if ind['chambres_libres'] > 1 else ''}",
                    "bed",
                    "positive",
                    "kpi-occupation",
                )
                maj_kpi_non_pretes = _carte_kpi(
                    "Chambres non prêtes",
                    ind["chambres_non_pretes"],
                    f"sur {ind['chambres_total']} chambre{'s' if ind['chambres_total'] > 1 else ''}",
                    "cleaning_services",
                    "warning",
                    "kpi-non-pretes",
                )
                sous_alerte, icone_alerte, couleur_alerte = _etat_kpi_alertes(ind)
                maj_kpi_alertes = _carte_kpi(
                    "Alertes",
                    ind["nb_alertes_total"],
                    sous_alerte,
                    icone_alerte,
                    couleur_alerte,
                    "kpi-alertes",
                )

            # Ligne 2 : grille principale 8 / 4
            with ui.element("div").classes("w-full grid grid-cols-1 lg:grid-cols-12 gap-4 items-start"):
                with ui.column().classes("lg:col-span-8 w-full gap-4 min-w-0"):
                    maj_reservations = _section_reservations(donnees["mouvements"], etat, _demander_checkout)
                    maj_menage = _section_menage(donnees["menage"], etat, _basculer_menage)
                    _section_activite(donnees["activite"])

                with ui.column().classes("lg:col-span-4 w-full gap-4 min-w-0"):
                    maj_alertes = _section_alertes(donnees["alertes"])
                    _section_wubook(donnees["wubook"])
                    _section_prestations(donnees["prestations"], donnees["jour"], etat)
                    _section_disponibilites(donnees["disponibilites"], changer_jour)
                    _section_evenements(donnees["evenements"])
                    _section_caisse(donnees["caisse"])

            async def _appliquer_maj_menage(nouvelles_donnees: dict) -> None:
                nouvel_ind = nouvelles_donnees["indicateurs"]
                maj_kpi_non_pretes(
                    nouvel_ind["chambres_non_pretes"],
                    f"sur {nouvel_ind['chambres_total']} chambre{'s' if nouvel_ind['chambres_total'] > 1 else ''}",
                )
                nouveau_sous_alerte, nouvelle_icone_alerte, nouvelle_couleur_alerte = _etat_kpi_alertes(nouvel_ind)
                maj_kpi_alertes(
                    nouvel_ind["nb_alertes_total"],
                    nouveau_sous_alerte,
                    nouvelle_icone=nouvelle_icone_alerte,
                    nouvelle_couleur=nouvelle_couleur_alerte,
                )
                await maj_reservations(nouvelles_donnees["mouvements"])
                await maj_menage(nouvelles_donnees["menage"])
                await maj_alertes(nouvelles_donnees["alertes"])

            maj_exploitation_menage["fn"] = _appliquer_maj_menage

        @ui.refreshable
        async def vue_pilotage() -> None:
            if etat["onglet"] != "pilotage":
                return
            donnees = await run_io(charger_dashboard_pilotage, etat["periode"])
            if donnees is None or ui.context.client.is_deleted:
                return
            libelle_plage_pilotage.set_text(
                f"Du {date_courte(donnees['debut'])} au {date_courte(donnees['fin_incluse'])}"
            )
            _rendre_pilotage(donnees)

        async def _changer_onglet_principal(evenement) -> None:
            nouveau = evenement.value or "exploitation"
            if etat["onglet"] == nouveau:
                return
            etat["onglet"] = nouveau
            barre_exploitation.set_visibility(nouveau == "exploitation")
            barre_pilotage.set_visibility(nouveau == "pilotage")
            if nouveau == "exploitation":
                await vue_exploitation.refresh()
            else:
                await vue_pilotage.refresh()

        onglets_principaux.on_value_change(_changer_onglet_principal)

        with ui.tab_panels(onglets_principaux, value="exploitation", animated=False).classes(
            "w-full bg-transparent p-0"
        ):
            with ui.tab_panel("exploitation").classes("p-0 w-full flex flex-col gap-4"):
                await vue_exploitation()
            with ui.tab_panel("pilotage").classes("p-0 w-full flex flex-col gap-4"):
                await vue_pilotage()


def _section_reservations(
    mouvements: dict[str, list[dict]],
    etat: dict,
    on_checkout,
) -> Callable[[dict[str, list[dict]]], Awaitable[None]]:
    donnees_mouvements = {"valeur": mouvements}
    filtrer_courant = [lambda: None]
    lignes_courantes: list[list[dict]] = [[]]
    tableau_courant: list[ui.table | None] = [None]

    with ui.card().props("flat bordered").classes("w-full rounded-lg p-0 gap-0").mark("carte-reservations"):
        with ui.row().classes(
            "w-full items-center justify-between gap-3 px-4 py-3 border-b border-slate-200 flex-wrap"
        ):
            with ui.row().classes("items-center gap-3"):
                ui.label("Réservations du jour").classes("font-medium")
                compteur_label = ui.label("").classes("text-sm text-ardoise").mark("compteur-reservations-jour")
            with ui.row().classes("items-center gap-1 flex-wrap"):
                boutons_onglets = {
                    "arrivees": ui.button(
                        f"Arrivées ({len(mouvements['arrivees'])})",
                        on_click=lambda: selectionner_sous_onglet("arrivees"),
                    )
                    .props("dense")
                    .mark("tab-arrivees"),
                    "departs": ui.button(
                        f"Départs ({len(mouvements['departs'])})",
                        on_click=lambda: selectionner_sous_onglet("departs"),
                    )
                    .props("dense")
                    .mark("tab-departs"),
                    "en_maison": ui.button(
                        f"En maison ({len(mouvements['en_maison'])})",
                        on_click=lambda: selectionner_sous_onglet("en_maison"),
                    )
                    .props("dense")
                    .mark("tab-en-maison"),
                    "tous": ui.button(
                        f"Toutes ({len(mouvements['tous'])})",
                        on_click=lambda: selectionner_sous_onglet("tous"),
                    )
                    .props("dense")
                    .mark("tab-toutes"),
                }

        recherche = (
            ui.input(value=etat["recherche"], placeholder="Rechercher une réservation")
            .props("outlined dense clearable")
            .classes("mx-4 mt-3 mb-1")
        )

        def _maj_styles_onglets() -> None:
            courant = etat["sous_onglet"]
            for cle, bouton in boutons_onglets.items():
                if cle == courant:
                    bouton.props("color=primary unelevated", remove="flat")
                else:
                    bouton.props("flat color=ardoise", remove="unelevated")

        async def selectionner_sous_onglet(cle: str) -> None:
            if etat["sous_onglet"] == cle:
                return
            etat["sous_onglet"] = cle
            _maj_styles_onglets()
            await zone_tableau.refresh()

        def _quand_recherche(evenement) -> None:
            etat["recherche"] = evenement.value or ""
            filtrer_courant[0]()

        recherche.on_value_change(_quand_recherche)

        @ui.refreshable
        def zone_tableau() -> None:
            onglet = etat["sous_onglet"]
            lignes = donnees_mouvements["valeur"][onglet]
            compteur_label.set_text(f"{len(lignes)} réservation{'s' if len(lignes) > 1 else ''}")
            if not lignes:
                lignes_courantes[0] = []
                tableau_courant[0] = None
                filtrer_courant[0] = lambda: None
                messages_vides = {
                    "arrivees": ("login", "Aucune arrivée pour cette date."),
                    "departs": ("logout", "Aucun départ pour cette date."),
                    "en_maison": ("hotel", "Aucun client en maison pour cette date."),
                    "tous": ("book_online", "Aucune réservation pour cette date."),
                }
                icone_vide, texte_vide = messages_vides[onglet]
                etat_vide(icone_vide, texte_vide)
                return

            lignes_courantes[0] = [_ligne_tableau(ligne, onglet) for ligne in lignes]
            tableau = (
                ui.table(columns=_COLONNES_PAR_ONGLET[onglet], rows=lignes_courantes[0], row_key="id", pagination=50)
                .props("dense flat")
                .classes("w-full [&_tbody_tr]:cursor-pointer")
            )
            tableau_courant[0] = tableau

            def filtrer() -> None:
                source = lignes_courantes[0]
                terme = _normaliser_recherche(etat["recherche"])
                if not terme:
                    tableau.rows = list(source)
                    tableau.update()
                    return
                champs = (
                    "client",
                    "canal",
                    "chambres",
                    "arrivee_affichee",
                    "depart_affiche",
                    "mouvement",
                    "statut",
                    "heure",
                    "etiquettes_texte",
                    "notes_apercu",
                    "facture_texte",
                )
                tableau.rows = [
                    ligne
                    for ligne in source
                    if any(terme in _normaliser_recherche(str(ligne[champ])) for champ in champs)
                ]
                tableau.update()

            filtrer_courant[0] = filtrer
            filtrer()

            tableau.add_slot("body-cell-client", _SLOT_CLIENT)
            tableau.add_slot("body-cell-chambres", _SLOT_CHAMBRES)
            tableau.add_slot("body-cell-solde", _SLOT_SOLDE)
            tableau.add_slot("body-cell-statut", _SLOT_STATUT)
            if onglet in ("arrivees", "en_maison"):
                tableau.add_slot("body-cell-etiquettes", _SLOT_ETIQUETTES)
            if onglet == "departs":
                tableau.add_slot("body-cell-facture", _SLOT_FACTURE)
                tableau.add_slot("body-cell-action", _SLOT_ACTION_DEPART)
                tableau.on("checkout", on_checkout)
            if onglet == "tous":
                tableau.add_slot("body-cell-arrivee", '<q-td :props="props">{{ props.row.arrivee_affichee }}</q-td>')
            if onglet in ("en_maison", "tous"):
                tableau.add_slot("body-cell-depart", '<q-td :props="props">{{ props.row.depart_affiche }}</q-td>')
            tableau.on("rowClick", lambda evenement: ui.navigate.to(f"/reservations/{evenement.args[1]['uuid']}"))

        _maj_styles_onglets()
        zone_tableau()

    async def maj_reservations(nouveaux_mouvements: dict[str, list[dict]]) -> None:
        donnees_mouvements["valeur"] = nouveaux_mouvements
        libelles = {
            "arrivees": "Arrivées",
            "departs": "Départs",
            "en_maison": "En maison",
            "tous": "Toutes",
        }
        for cle, libelle in libelles.items():
            boutons_onglets[cle].set_text(f"{libelle} ({len(nouveaux_mouvements[cle])})")

        onglet = etat["sous_onglet"]
        nouvelles_lignes = nouveaux_mouvements[onglet]
        compteur_label.set_text(f"{len(nouvelles_lignes)} réservation{'s' if len(nouvelles_lignes) > 1 else ''}")

        if tableau_courant[0] is not None and nouvelles_lignes:
            lignes_courantes[0] = [_ligne_tableau(ligne, onglet) for ligne in nouvelles_lignes]
            filtrer_courant[0]()
            return
        if tableau_courant[0] is None and not nouvelles_lignes:
            return
        await zone_tableau.refresh()

    return maj_reservations


def _section_menage(
    menage: dict,
    etat: dict,
    on_basculer,
) -> Callable[[dict], Awaitable[None]]:
    donnees_menage = {"valeur": menage}
    compteurs_etages: dict[int, ui.label] = {}
    cartes_chambres: dict[int, tuple[ui.element, ui.badge, tuple]] = {}

    def _signature_affichage(ch: dict) -> tuple:
        return (ch["categorie"], ch["client"], ch["heure_check_in"], ch["heure_check_out"])

    with ui.card().props("flat bordered").classes("w-full rounded-lg p-0 gap-0").mark("carte-menage"):
        with ui.row().classes(
            "w-full items-center justify-between gap-3 px-4 py-3 border-b border-slate-200 flex-wrap"
        ):
            with ui.row().classes("items-center gap-3 flex-wrap"):
                ui.label("Suivi ménage").classes("font-medium")
                badge_enchainements = (
                    ui.badge("")
                    .props("color=negative-soft text-color=negative")
                    .classes("px-2 py-0.5 text-xs font-medium")
                )
                badge_departs = (
                    ui.badge("").props("color=accent-soft text-color=accent").classes("px-2 py-0.5 text-xs font-medium")
                )
                badge_recouches = (
                    ui.badge("")
                    .props("color=secondary-soft text-color=secondary")
                    .classes("px-2 py-0.5 text-xs font-medium")
                )
                badge_pretes = (
                    ui.badge("")
                    .props("color=positive-soft text-color=positive")
                    .classes("px-2 py-0.5 text-xs font-medium")
                )

            with ui.row().classes("items-center gap-1"):
                filtres = {
                    "toutes": (
                        ui.button("Toutes", on_click=lambda: changer_filtre("toutes"))
                        .props("dense")
                        .mark("filtre-menage-toutes")
                    ),
                    "non_pretes": (
                        ui.button("Non prêtes", on_click=lambda: changer_filtre("non_pretes"))
                        .props("dense")
                        .mark("filtre-menage-non-pretes")
                    ),
                    "prioritaires": (
                        ui.button("Prioritaires", on_click=lambda: changer_filtre("prioritaires"))
                        .props("dense")
                        .mark("filtre-menage-prioritaires")
                    ),
                }

        def _maj_badges_resume(resume: dict) -> None:
            badge_enchainements.set_text(
                f"Enchaînements : {resume['enchainements_non_pretes']}/{resume['enchainements_total']}"
            )
            badge_departs.set_text(f"Départs : {resume['departs_non_pretes']}/{resume['departs_total']}")
            badge_recouches.set_text(f"Recouches : {resume['recouches_total']}")
            total_menage = resume["pretes_total"] + resume["non_pretes_total"]
            badge_pretes.set_text(f"Prêtes : {resume['pretes_total']}/{total_menage}")

        def _maj_styles_filtres() -> None:
            courant = etat["filtre_menage"]
            for cle, bouton in filtres.items():
                if cle == courant:
                    bouton.props("color=primary unelevated", remove="flat")
                else:
                    bouton.props("flat color=ardoise", remove="unelevated")

        async def changer_filtre(cle: str) -> None:
            if etat["filtre_menage"] == cle:
                return
            etat["filtre_menage"] = cle
            _maj_styles_filtres()
            await grille_menage.refresh()

        @ui.refreshable
        def grille_menage() -> None:
            compteurs_etages.clear()
            cartes_chambres.clear()
            etages = donnees_menage["valeur"]["etages"]
            with ui.column().classes("w-full p-4 gap-4"):
                if not etages:
                    etat_vide("bed", "Aucune chambre configurée.")
                    return
                filtre = etat["filtre_menage"]
                nb_affichees = 0
                for etage_info in etages:
                    chambres_filtrees = _chambres_filtrees_menage(etage_info, filtre)
                    if not chambres_filtrees:
                        continue
                    nb_affichees += len(chambres_filtrees)
                    with ui.column().classes("w-full gap-2"):
                        with ui.row().classes("items-center gap-2"):
                            ui.label(etage_info["libelle"]).classes(
                                "text-xs font-semibold uppercase tracking-wide text-ardoise"
                            )
                            compteur_etage = ui.label(
                                f"{etage_info['nb_pretes']}/{etage_info['nb_total']} prêtes"
                            ).classes("text-xs text-ardoise")
                            compteurs_etages[etage_info["etage"]] = compteur_etage
                        with ui.element("div").classes("w-full grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 gap-2"):
                            for ch in chambres_filtrees:
                                prete = ch["prete"]
                                couleur_cat, soft_cat = _BADGES_MENAGE[ch["categorie"]]
                                carte = (
                                    ui.element("div")
                                    .classes(_classes_carte_menage(prete, ch["categorie"]))
                                    .mark(f"menage-chambre-{ch['id']}")
                                )
                                carte.on("click", lambda _, cid=ch["id"]: on_basculer(cid))
                                with carte:
                                    with ui.row().classes("w-full items-center justify-between gap-1 no-wrap"):
                                        ui.label(ch["nom"]).classes("font-semibold text-sm text-slate-800 truncate")
                                        badge_etat = (
                                            ui.badge("Prête" if prete else "Non prête")
                                            .props(_props_badge_etat_menage(prete))
                                            .classes("px-1.5 py-0.5 text-[11px] font-medium")
                                        )
                                    with ui.row().classes("w-full items-center gap-1 mt-1.5 flex-wrap"):
                                        ui.badge(ch["categorie_label"]).props(
                                            f"color={soft_cat} text-color={couleur_cat}"
                                        ).classes("px-1.5 py-0.5 text-[11px] font-medium")
                                        if ch["heure_check_in"]:
                                            ui.label(f"IN {ch['heure_check_in']}").classes("text-[11px] text-ardoise")
                                        elif ch["heure_check_out"]:
                                            ui.label(f"OUT {ch['heure_check_out']}").classes("text-[11px] text-ardoise")
                                    if ch["client"]:
                                        ui.label(ch["client"]).classes("text-xs text-slate-600 truncate mt-1")
                                cartes_chambres[ch["id"]] = (carte, badge_etat, _signature_affichage(ch))
                if nb_affichees == 0:
                    etat_vide("cleaning_services", "Aucune chambre pour ce filtre.")

        _maj_badges_resume(menage["resume"])
        _maj_styles_filtres()
        grille_menage()

    async def maj_menage(nouveau_menage: dict) -> None:
        donnees_menage["valeur"] = nouveau_menage
        _maj_badges_resume(nouveau_menage["resume"])

        filtre = etat["filtre_menage"]
        etages_attendus: list[tuple[dict, list[dict]]] = []
        chambres_attendues: list[dict] = []
        for etage_info in nouveau_menage["etages"]:
            chambres_filtrees = _chambres_filtrees_menage(etage_info, filtre)
            if not chambres_filtrees:
                continue
            etages_attendus.append((etage_info, chambres_filtrees))
            chambres_attendues.extend(chambres_filtrees)

        meme_etages = [etage_info["etage"] for etage_info, _ in etages_attendus] == list(compteurs_etages.keys())
        memes_cartes = [(ch["id"], _signature_affichage(ch)) for ch in chambres_attendues] == [
            (cid, sig) for cid, (_, _, sig) in cartes_chambres.items()
        ]
        if meme_etages and memes_cartes:
            for etage_info, _ in etages_attendus:
                compteurs_etages[etage_info["etage"]].set_text(
                    f"{etage_info['nb_pretes']}/{etage_info['nb_total']} prêtes"
                )
            for ch in chambres_attendues:
                carte, badge_etat, _ = cartes_chambres[ch["id"]]
                prete = ch["prete"]
                carte.classes(replace=_classes_carte_menage(prete, ch["categorie"]))
                badge_etat.set_text("Prête" if prete else "Non prête")
                badge_etat.props(_props_badge_etat_menage(prete))
            return

        await grille_menage.refresh()

    return maj_menage


def _section_activite(activite: list[dict]) -> None:
    with ui.card().props("flat bordered").classes("w-full rounded-lg p-0 gap-0").mark("carte-activite"):
        with ui.row().classes("w-full items-center justify-between px-4 py-3 border-b border-slate-200"):
            ui.label("Activité récente").classes("font-medium")
            ui.label(f"{len(activite)} entrée{'s' if len(activite) > 1 else ''}").classes("text-xs text-ardoise")
        if not activite:
            etat_vide("history", "Aucune activité enregistrée.")
            return
        with ui.column().classes("w-full divide-y divide-slate-100"):
            for entree in activite:
                with ui.row().classes("w-full items-start justify-between gap-3 px-4 py-2.5"):
                    with ui.column().classes("gap-0.5 min-w-0 flex-1"):
                        with ui.row().classes("items-center gap-2 flex-wrap"):
                            ui.label(entree["auteur"]).classes("text-xs font-semibold text-slate-700")
                            if entree["reservation_id"] is not None:
                                libelle = entree["client"] or f"Réservation #{entree['reservation_id']}"
                                cible = entree.get("reservation_uuid") or entree["reservation_id"]
                                ui.link(libelle, f"/reservations/{cible}").classes(
                                    "text-xs font-medium text-primary no-underline hover:underline"
                                )
                        ui.label(entree["description"]).classes("text-sm text-slate-700")
                    ui.label(date_heure(entree["date"])).classes("text-xs text-ardoise whitespace-nowrap")


def _bloc_alerte(titre: str, couleur: str, items: list[dict], formater) -> None:
    if not items:
        return
    with ui.column().classes("w-full gap-1.5"):
        with ui.row().classes("items-center gap-2"):
            ui.badge(str(len(items))).props(f"color={couleur}-soft text-color={couleur}").classes(
                "px-2 py-0.5 text-xs font-semibold"
            )
            ui.label(titre).classes(f"text-xs font-semibold text-{couleur}")
        with ui.column().classes("w-full gap-1 pl-2 border-l-2 border-slate-200"):
            for item in items:
                libelle, detail = formater(item)
                with ui.row().classes("w-full items-center justify-between gap-2 text-xs"):
                    ui.link(libelle, f"/reservations/{item['reservation_uuid']}").classes(
                        "font-medium text-slate-800 no-underline hover:text-primary hover:underline truncate"
                    )
                    ui.label(detail).classes("text-ardoise whitespace-nowrap")


def _section_alertes(alertes: dict[str, list[dict]]) -> Callable[[dict[str, list[dict]]], Awaitable[None]]:
    donnees_alertes = {"valeur": alertes}
    with ui.card().props("flat bordered").classes("w-full rounded-lg p-0 gap-0").mark("carte-alertes"):
        with ui.row().classes("w-full items-center justify-between px-4 py-3 border-b border-slate-200"):
            ui.label("Alertes & Points de vigilance").classes("font-medium")
            badge_total = (
                ui.badge("").props("color=negative-soft text-color=negative").classes("px-2 py-0.5 font-semibold")
            )

        def _maj_badge_total(total: int) -> None:
            badge_total.set_text(str(total))
            badge_total.set_visibility(total > 0)

        @ui.refreshable
        def contenu_alertes() -> None:
            courantes = donnees_alertes["valeur"]
            total = sum(len(liste) for liste in courantes.values())
            if total == 0:
                with ui.row().classes("w-full items-center gap-2 px-4 py-4 text-positive"):
                    ui.icon("check_circle", size="1.25rem")
                    ui.label("Aucune alerte à traiter").classes("text-sm font-medium")
                return
            with ui.column().classes("w-full p-4 gap-3"):
                _bloc_alerte(
                    "Arrivées sur chambre non prête",
                    "negative",
                    courantes["arrivees_chambre_non_prete"],
                    lambda i: (
                        f"{i['client']} ({i['chambres_non_pretes']})",
                        f"IN {i['heure_check_in']}" if i["heure_check_in"] else "À préparer",
                    ),
                )
                _bloc_alerte(
                    "Départs impayés",
                    "negative",
                    courantes["departs_impayes"],
                    lambda i: (f"{i['client']} ({i['chambres'] or '—'})", format_euros(i["solde_centimes"])),
                )
                _bloc_alerte(
                    "Départs passés non clôturés",
                    "negative",
                    courantes["departs_passes_non_clotures"],
                    lambda i: (f"{i['client']} ({i['chambres'] or '—'})", f"Départ {date_courte(i['date_fin'])}"),
                )
                _bloc_alerte(
                    "Départs sans facture",
                    "warning",
                    courantes["departs_sans_facture"],
                    lambda i: (f"{i['client']} ({i['chambres'] or '—'})", format_euros(i["total_centimes"])),
                )
                _bloc_alerte(
                    "Arrivées passées non cochées",
                    "warning",
                    courantes["arrivees_passees_non_cochees"],
                    lambda i: (f"{i['client']} ({i['chambres'] or '—'})", f"Arrivée {date_courte(i['date_debut'])}"),
                )
                _bloc_alerte(
                    "Options à confirmer (7 j)",
                    "warning",
                    courantes["options_a_confirmer"],
                    lambda i: (f"{i['client']} ({i['chambres'] or '—'})", date_courte(i["date_debut"])),
                )

        _maj_badge_total(sum(len(liste) for liste in alertes.values()))
        contenu_alertes()

    async def maj_alertes(nouvelles_alertes: dict[str, list[dict]]) -> None:
        if nouvelles_alertes == donnees_alertes["valeur"]:
            return
        donnees_alertes["valeur"] = nouvelles_alertes
        _maj_badge_total(sum(len(liste) for liste in nouvelles_alertes.values()))
        await contenu_alertes.refresh()

    return maj_alertes


def _section_wubook(wubook: dict) -> None:
    with ui.card().props("flat bordered").classes("w-full rounded-lg p-0 gap-0").mark("carte-wubook"):
        with ui.row().classes("w-full items-center justify-between px-4 py-3 border-b border-slate-200"):
            ui.label("WuBook & Réservations Internet").classes("font-medium")
            ui.badge("Prod" if wubook["upload_autorise"] else "Test").props(
                f"color={'positive-soft' if wubook['upload_autorise'] else 'ardoise-soft'} "
                f"text-color={'positive' if wubook['upload_autorise'] else 'ardoise'}"
            ).classes("px-2 py-0.5 text-xs font-medium")
        with ui.column().classes("w-full p-4 gap-2.5"):
            with ui.row().classes("w-full items-center justify-between gap-2"):
                ui.label("En attente (cache local)").classes("text-sm text-slate-700")
                ui.badge(str(wubook["nb_total"])).props(
                    f"color={'warning-soft' if wubook['nb_total'] > 0 else 'ardoise-soft'} "
                    f"text-color={'warning' if wubook['nb_total'] > 0 else 'ardoise'}"
                ).classes("px-2 py-0.5 font-semibold")
            if wubook["nb_total"] > 0:
                ui.label(
                    f"{wubook['nb_nouvelles']} nouv. · {wubook['nb_modifications']} modif. · "
                    f"{wubook['nb_annulations']} annul."
                ).classes("text-xs text-ardoise")
            if wubook["telecharge_le"] is not None:
                ui.label(f"Dernier téléchargement : {date_heure(wubook['telecharge_le'])}").classes(
                    "text-xs text-ardoise"
                )
            else:
                ui.label("Aucun téléchargement en mémoire").classes("text-xs text-ardoise")

            ui.separator()
            statut_sync = "Synchronisation auto active" if wubook["auto_active"] else "Synchronisation auto inactive"
            ui.label(statut_sync).classes("text-xs font-medium text-slate-700")
            if wubook["dernier_envoi_le"] is not None:
                ui.label(f"Dernier envoi dispos : {date_heure(wubook['dernier_envoi_le'])}").classes(
                    "text-xs text-ardoise"
                )
            if wubook["nb_jours_en_attente"] > 0:
                ui.label(f"{wubook['nb_jours_en_attente']} jour(s) en attente d'envoi").classes("text-xs text-ardoise")
            if wubook["dates_reportees_ota"]:
                ui.label(f"{len(wubook['dates_reportees_ota'])} date(s) retenue(s) par OTA en attente").classes(
                    "text-xs text-warning"
                )
            if wubook["derniere_erreur"]:
                ui.label(f"Erreur synchro : {wubook['derniere_erreur']}").classes("text-xs text-negative")

            with ui.row().classes("w-full items-center justify-between gap-2 pt-1"):
                ui.link("Réservations Internet", CHEMIN_RESERVATIONS_INTERNET).classes(
                    "text-xs font-medium text-primary no-underline hover:underline"
                )
                ui.link("Disponibilités", "/disponibilites").classes(
                    "text-xs font-medium text-primary no-underline hover:underline"
                )


def _section_prestations(prestations: dict[str, list[dict]], jour: date, etat: dict) -> None:
    lendemain = jour + timedelta(days=1)

    with ui.card().props("flat bordered").classes("w-full rounded-lg p-0 gap-0").mark("carte-prestations"):
        with ui.row().classes(
            "w-full items-center justify-between gap-2 px-4 py-3 border-b border-slate-200 flex-wrap"
        ):
            ui.label("Prestations & Services").classes("font-medium")
            with ui.row().classes("items-center gap-1"):
                btn_jour = ui.button(
                    f"Jour ({date_courte(jour)[:5]})",
                    on_click=lambda: basculer("jour"),
                ).props("dense")
                btn_lendemain = ui.button(
                    f"Demain ({date_courte(lendemain)[:5]})",
                    on_click=lambda: basculer("lendemain"),
                ).props("dense")

        def _maj_boutons() -> None:
            for cle, bouton in (("jour", btn_jour), ("lendemain", btn_lendemain)):
                if etat["onglet_prestations"] == cle:
                    bouton.props("color=primary unelevated", remove="flat")
                else:
                    bouton.props("flat color=ardoise", remove="unelevated")

        async def basculer(cle: str) -> None:
            if etat["onglet_prestations"] == cle:
                return
            etat["onglet_prestations"] = cle
            _maj_boutons()
            await liste_prestations.refresh()

        @ui.refreshable
        def liste_prestations() -> None:
            elements = prestations[etat["onglet_prestations"]]
            if not elements:
                etat_vide("restaurant", "Aucune prestation prévue.")
                return
            with ui.column().classes("w-full divide-y divide-slate-100"):
                for produit in elements:
                    with ui.expansion(value=False).props("dense").classes("w-full") as panneau:
                        with panneau.add_slot("header"):
                            with ui.row().classes("w-full items-center justify-between pr-2"):
                                ui.label(produit["libelle"]).classes("text-sm font-medium text-slate-800")
                                ui.badge(str(produit["total"])).props("color=primary-soft text-color=primary").classes(
                                    "px-2 py-0.5 font-semibold"
                                )
                        with ui.column().classes("w-full px-4 pb-2 gap-1"):
                            for detail in produit["details"]:
                                with ui.row().classes("w-full items-center justify-between text-xs gap-2"):
                                    ui.link(
                                        f"Ch. {detail['chambre']} · {detail['client']}",
                                        f"/reservations/{detail['reservation_uuid']}",
                                    ).classes("text-slate-700 no-underline hover:text-primary hover:underline truncate")
                                    ui.label(f"×{detail['quantite']}").classes(
                                        "font-semibold text-slate-800 tabular-nums"
                                    )

        _maj_boutons()
        liste_prestations()


def _section_disponibilites(dispos: dict, changer_jour) -> None:
    ce_soir = dispos["ce_soir_par_type"]
    prevision = dispos["prevision_7j"]

    with ui.card().props("flat bordered").classes("w-full rounded-lg p-0 gap-0").mark("carte-disponibilites"):
        with ui.row().classes("w-full items-center justify-between px-4 py-3 border-b border-slate-200"):
            ui.label("Disponibilités ce soir & 7 jours").classes("font-medium")
            ui.link("Grille", "/disponibilites").classes(
                "text-xs font-medium text-primary no-underline hover:underline"
            )
        with ui.column().classes("w-full p-4 gap-3"):
            if not ce_soir and dispos["sans_type_total"] == 0:
                ui.label("Aucune chambre configurée.").classes("text-sm text-ardoise")
            else:
                with ui.column().classes("w-full gap-1.5"):
                    for item in ce_soir:
                        with ui.row().classes("w-full items-center justify-between text-sm gap-2"):
                            ui.label(item["libelle"]).classes("text-slate-700 truncate flex-1")
                            if item["prix_defaut_centimes"] > 0:
                                ui.label(format_euros(item["prix_defaut_centimes"])).classes(
                                    "text-xs text-ardoise tabular-nums"
                                )
                            couleur = "positive" if item["libres"] > 0 else "negative"
                            ui.badge(f"{item['libres']}/{item['total']}").props(
                                f"color={couleur}-soft text-color={couleur}"
                            ).classes("px-2 py-0.5 text-xs font-semibold tabular-nums")
                    if dispos["sans_type_total"] > 0:
                        with ui.row().classes("w-full items-center justify-between text-sm gap-2"):
                            ui.label("Sans type").classes("text-ardoise flex-1")
                            ui.badge(f"{dispos['sans_type_libres']}/{dispos['sans_type_total']}").props(
                                "color=ardoise-soft text-color=ardoise"
                            ).classes("px-2 py-0.5 text-xs font-semibold tabular-nums")

            ui.separator()
            ui.label("Prévision 7 jours").classes("text-xs font-semibold text-ardoise")
            with ui.column().classes("w-full gap-1.5"):
                for item in prevision:
                    ligne = (
                        ui.row()
                        .classes(
                            "w-full items-center gap-2 text-xs px-2 py-1 rounded cursor-pointer "
                            "hover:bg-slate-50 no-wrap"
                        )
                        .mark(f"prevision-jour-{item['jour'].isoformat()}")
                    )
                    ligne.on("click", lambda _, cible=item["jour"]: changer_jour(cible))
                    with ligne:
                        ui.label(_jour_court_fr(item["jour"])).classes("w-20 text-slate-700 font-medium shrink-0")
                        largeur = min(max(item["taux_occupation"], 0.0), 100.0)
                        couleur_barre = "bg-negative" if item["complet"] else "bg-primary"
                        with ui.element("div").classes("flex-1 h-2 bg-slate-100 rounded-full overflow-hidden"):
                            ui.element("div").classes(f"h-full {couleur_barre} rounded-full").style(
                                f"width: {largeur:.0f}%"
                            )
                        ui.label(_format_pourcent(item["taux_occupation"])).classes(
                            "w-14 text-right text-ardoise tabular-nums shrink-0"
                        )
                        if item["complet"]:
                            ui.badge("Complet").props("color=negative-soft text-color=negative").classes(
                                "px-1.5 py-0 text-[10px] font-semibold"
                            )
                        else:
                            ui.label(f"{item['libres']} lib.").classes(
                                "w-12 text-right font-medium text-slate-700 tabular-nums shrink-0"
                            )


def _section_evenements(evenements: list[dict]) -> None:
    with ui.card().props("flat bordered").classes("w-full rounded-lg p-0 gap-0").mark("carte-evenements"):
        with ui.row().classes("w-full items-center justify-between px-4 py-3 border-b border-slate-200"):
            ui.label("Événements (7 jours)").classes("font-medium")
            ui.link("Voir tout", CHEMIN_EVENEMENTS).classes(
                "text-xs font-medium text-primary no-underline hover:underline"
            )
        if not evenements:
            etat_vide("event_available", "Aucun événement sur les 7 prochains jours.")
            return
        with ui.column().classes("w-full divide-y divide-slate-100"):
            for ev in evenements:
                with ui.column().classes("w-full px-4 py-2.5 gap-1"):
                    with ui.row().classes("w-full items-center justify-between gap-2"):
                        with ui.row().classes("items-center gap-1.5 flex-wrap"):
                            texte_couleur = couleur_texte_lisible(ev["couleur"])
                            ui.label(ev["importance_label"]).classes(
                                "px-2 py-0.5 rounded-full text-[11px] font-semibold leading-tight"
                            ).style(f"background-color: {ev['couleur']}; color: {texte_couleur};")
                            if ev["actif_ce_jour"]:
                                ui.badge("En cours").props("color=primary-soft text-color=primary").classes(
                                    "px-1.5 py-0.5 text-[11px]"
                                )
                            if ev["bloquer_reservations"]:
                                ui.badge("Bloquant").props("color=negative-soft text-color=negative").classes(
                                    "px-1.5 py-0.5 text-[11px]"
                                )
                        ui.label(formater_periode_incluse(ev["date_debut"], ev["date_fin"])).classes(
                            "text-xs text-ardoise"
                        )
                    chambres_txt = "Toutes les chambres" if ev["toutes_chambres"] else ", ".join(ev["chambres_noms"])
                    if chambres_txt:
                        ui.label(chambres_txt).classes("text-xs text-ardoise")
                    if ev["note"]:
                        ui.label(ev["note"]).classes("text-sm text-slate-700")


def _section_caisse(caisse: dict) -> None:
    with ui.card().props("flat bordered").classes("w-full rounded-lg p-0 gap-0").mark("carte-caisse"):
        with ui.row().classes("w-full items-center justify-between px-4 py-3 border-b border-slate-200"):
            ui.label("Caisse & Encaissements du jour").classes("font-medium")
            ui.label(f"{caisse['nb_reglements']} règlement{'s' if caisse['nb_reglements'] > 1 else ''}").classes(
                "text-xs text-ardoise"
            )
        with ui.column().classes("w-full p-4 gap-2.5"):
            ui.label(format_euros(caisse["total_encaisse_centimes"])).classes(
                "text-2xl font-semibold text-primary tabular-nums"
            )
            if caisse["par_mode"]:
                with ui.column().classes("w-full gap-1"):
                    for mode in caisse["par_mode"]:
                        with ui.row().classes("w-full items-center justify-between text-xs"):
                            ui.label(f"{mode['libelle']} ({mode['nb']})").classes("text-slate-700")
                            ui.label(format_euros(mode["montant_centimes"])).classes("font-medium tabular-nums")
            else:
                ui.label("Aucun encaissement sur cette journée.").classes("text-xs text-ardoise")
            ui.separator()
            with ui.row().classes("w-full items-center justify-between text-xs"):
                ui.label("Reste à encaisser (départs)").classes("text-ardoise")
                solde_dep = caisse["reste_a_encaisser_departs_centimes"]
                ui.label(format_euros(solde_dep)).classes(
                    f"font-semibold tabular-nums {'text-negative' if solde_dep > 0 else 'text-positive'}"
                )
            with ui.row().classes("w-full items-center justify-between text-xs"):
                ui.label("Factures émises ce jour").classes("text-ardoise")
                ui.label(
                    f"{caisse['factures_emises_nb']} · {format_euros(caisse['factures_emises_centimes'])}"
                ).classes("font-medium text-slate-700 tabular-nums")


def _badge_delta(texte: str, valeur: float | int) -> None:
    if valeur > 0:
        couleur, prefixe = "positive", "+"
    elif valeur < 0:
        couleur, prefixe = "negative", ""
    else:
        couleur, prefixe = "ardoise", ""
    ui.badge(f"{prefixe}{texte}").props(f"color={couleur}-soft text-color={couleur}").classes(
        "px-2 py-0.5 text-[11px] font-semibold tabular-nums"
    )


def _rendre_pilotage(donnees: dict) -> None:
    ind = donnees["indicateurs"]
    deltas = ind["deltas"]

    # Ligne 1 : 5 KPIs
    with ui.element("div").classes("w-full grid grid-cols-2 md:grid-cols-5 gap-3"):
        for titre, valeur, delta_txt, delta_val, sous_texte, icone, couleur in (
            (
                "Taux d'occupation",
                _format_pourcent(ind["taux_occupation"]),
                f"{deltas['taux_occupation_pts']:+.1f} pts".replace(".", ","),
                deltas["taux_occupation_pts"],
                f"{ind['nuits_occupees']}/{ind['nuits_vendables']} nuits",
                "bed",
                "primary",
            ),
            (
                "Prix moyen (ADR)",
                format_euros(ind["adr_centimes"]),
                format_euros(deltas["adr_centimes"]),
                deltas["adr_centimes"],
                f"{ind['nuits_vendues']} nuits vendues",
                "euro",
                "accent",
            ),
            (
                "RevPAR",
                format_euros(ind["revpar_centimes"]),
                format_euros(deltas["revpar_centimes"]),
                deltas["revpar_centimes"],
                "Héb. / nuits vendables",
                "trending_up",
                "secondary",
            ),
            (
                "CA Total TTC",
                format_euros(ind["ca_total_centimes"]),
                format_euros(deltas["ca_total_centimes"]),
                deltas["ca_total_centimes"],
                f"Héb. {format_euros(ind['ca_hebergement_centimes'])} · "
                f"Consos {format_euros(ind['ca_consommations_centimes'])}",
                "payments",
                "positive",
            ),
            (
                "Durée moyenne",
                f"{ind['duree_moyenne_sejour']:.1f} nuits".replace(".", ","),
                f"{ind['nb_reservations']} résa{'s' if ind['nb_reservations'] > 1 else ''}",
                0,
                f"Taxe séjour : {format_euros(ind['ca_taxe_sejour_centimes'])}",
                "nights_stay",
                "ardoise",
            ),
        ):
            with ui.card().props("flat bordered").classes("p-3.5 rounded-lg gap-1.5"):
                with ui.row().classes("w-full items-center justify-between gap-2"):
                    with ui.row().classes("items-center gap-2"):
                        ui.icon(icone, size="1.1rem").classes(f"text-{couleur}")
                        ui.label(titre).classes("text-xs font-medium text-ardoise")
                    if delta_val != 0 or titre == "Durée moyenne":
                        _badge_delta(delta_txt, delta_val)
                ui.label(valeur).classes("text-2xl font-semibold text-slate-800 tabular-nums")
                ui.label(sous_texte).classes("text-[11px] text-ardoise truncate")

    # Ligne 2 : graphique occupation et CA hébergement
    serie = donnees["serie"]
    with ui.card().props("flat bordered").classes("w-full rounded-lg p-4 gap-2").mark("carte-graphique-pilotage"):
        with ui.row().classes("w-full items-center justify-between"):
            ui.label("Occupation et chiffre d'affaires hébergement").classes("font-medium")
            ui.label(donnees["periode_libelle"]).classes("text-xs text-ardoise")
        ui.echart(
            {
                "tooltip": {"trigger": "axis"},
                "legend": {"data": ["CA hébergement (€)", "Occupation (%)"], "bottom": 0},
                "grid": {"left": "4%", "right": "4%", "top": "12%", "bottom": "18%", "containLabel": True},
                "xAxis": {"type": "category", "data": [p["label"] for p in serie]},
                "yAxis": [
                    {"type": "value", "name": "CA (€)"},
                    {"type": "value", "name": "TO (%)", "min": 0, "max": 100},
                ],
                "series": [
                    {
                        "name": "CA hébergement (€)",
                        "type": "bar",
                        "itemStyle": {"color": "#1f4e5f", "borderRadius": [4, 4, 0, 0]},
                        "data": [round(p["ca_hebergement_centimes"] / 100, 2) for p in serie],
                    },
                    {
                        "name": "Occupation (%)",
                        "type": "line",
                        "yAxisIndex": 1,
                        "smooth": True,
                        "itemStyle": {"color": "#c08a3e"},
                        "data": [p["taux_occupation"] for p in serie],
                    },
                ],
            }
        ).classes("w-full h-72")

    # Ligne 3 : Canaux & Types
    with ui.element("div").classes("w-full grid grid-cols-1 lg:grid-cols-2 gap-4"):
        with ui.card().props("flat bordered").classes("w-full rounded-lg p-0 gap-0").mark("carte-canaux"):
            with ui.row().classes("w-full items-center justify-between px-4 py-3 border-b border-slate-200"):
                ui.label("Répartition par canal").classes("font-medium")
                ui.label(f"{len(donnees['par_canal'])} canaux").classes("text-xs text-ardoise")
            if not donnees["par_canal"]:
                etat_vide("public", "Aucune réservation sur cette période.")
            else:
                with ui.column().classes("w-full p-4 gap-3"):
                    for item in donnees["par_canal"]:
                        with ui.column().classes("w-full gap-1"):
                            with ui.row().classes("w-full items-center justify-between text-sm gap-2"):
                                ui.label(item["canal"]).classes("font-medium text-slate-800")
                                ui.label(
                                    f"{item['reservations']} résa · {item['nuits']} nuits · "
                                    f"{format_euros(item['ca_hebergement_centimes'])} · "
                                    f"ADR {format_euros(item['adr_centimes'])}"
                                ).classes("text-xs text-ardoise tabular-nums")
                            with ui.row().classes("w-full items-center gap-2 no-wrap"):
                                with ui.element("div").classes("flex-1 h-2 bg-slate-100 rounded-full overflow-hidden"):
                                    ui.element("div").classes("h-full bg-primary rounded-full").style(
                                        f"width: {min(max(item['part_ca_pct'], 0.0), 100.0):.0f}%"
                                    )
                                ui.label(_format_pourcent(item["part_ca_pct"])).classes(
                                    "w-14 text-right text-xs font-medium text-slate-700 tabular-nums"
                                )

        with ui.card().props("flat bordered").classes("w-full rounded-lg p-0 gap-0").mark("carte-types-chambre"):
            with ui.row().classes("w-full items-center justify-between px-4 py-3 border-b border-slate-200"):
                ui.label("Performance par type de chambre").classes("font-medium")
                ui.label(f"{len(donnees['par_type'])} types").classes("text-xs text-ardoise")
            if not donnees["par_type"]:
                etat_vide("bed", "Aucune chambre sur cette période.")
            else:
                with ui.column().classes("w-full divide-y divide-slate-100"):
                    for item in donnees["par_type"]:
                        with ui.row().classes("w-full items-center justify-between px-4 py-2.5 text-sm gap-2"):
                            with ui.column().classes("gap-0 min-w-0"):
                                ui.label(item["type_chambre"]).classes("font-medium text-slate-800")
                                ui.label(f"{item['nuits_vendues']}/{item['nuits_vendables']} nuits").classes(
                                    "text-xs text-ardoise tabular-nums"
                                )
                            with ui.row().classes("items-center gap-3 text-xs tabular-nums"):
                                ui.badge(_format_pourcent(item["taux_occupation"])).props(
                                    "color=primary-soft text-color=primary"
                                ).classes("px-2 py-0.5 font-semibold")
                                ui.label(format_euros(item["ca_hebergement_centimes"])).classes(
                                    "font-semibold text-slate-800"
                                )
                                ui.label(f"ADR {format_euros(item['adr_centimes'])}").classes("text-ardoise")

    # Ligne 4 : Encaissements & Pick-up
    enc = donnees["encaissements"]
    pickup = donnees["pickup"]
    with ui.element("div").classes("w-full grid grid-cols-1 lg:grid-cols-2 gap-4"):
        with (
            ui.card().props("flat bordered").classes("w-full rounded-lg p-0 gap-0").mark("carte-encaissements-periode")
        ):
            with ui.row().classes("w-full items-center justify-between px-4 py-3 border-b border-slate-200"):
                ui.label("Encaissements de la période").classes("font-medium")
                ui.label(f"{enc['nb_reglements']} règlement{'s' if enc['nb_reglements'] > 1 else ''}").classes(
                    "text-xs text-ardoise"
                )
            with ui.column().classes("w-full p-4 gap-2.5"):
                ui.label(format_euros(enc["total_centimes"])).classes(
                    "text-2xl font-semibold text-primary tabular-nums"
                )
                if enc["par_mode"]:
                    with ui.column().classes("w-full gap-1"):
                        for mode in enc["par_mode"]:
                            with ui.row().classes("w-full items-center justify-between text-sm"):
                                ui.label(f"{mode['libelle']} ({mode['nb']})").classes("text-slate-700")
                                ui.label(format_euros(mode["montant_centimes"])).classes("font-medium tabular-nums")
                else:
                    ui.label("Aucun règlement enregistré sur cette période.").classes("text-xs text-ardoise")
                ui.separator()
                with ui.row().classes("w-full items-center justify-between text-xs"):
                    ui.label("Factures émises sur la période").classes("text-ardoise")
                    ui.label(f"{enc['factures_emises_nb']} · {format_euros(enc['factures_emises_centimes'])}").classes(
                        "font-semibold text-slate-700 tabular-nums"
                    )

        with ui.card().props("flat bordered").classes("w-full rounded-lg p-0 gap-0").mark("carte-pickup"):
            with ui.row().classes("w-full items-center justify-between px-4 py-3 border-b border-slate-200"):
                ui.label("Pick-up & Annulations récentes").classes("font-medium")
                ui.label("Prises de réservations").classes("text-xs text-ardoise")
            with ui.column().classes("w-full p-4 gap-3"):
                for titre_bloc, bloc in (
                    ("Dernières 24 heures", pickup["dernieres_24h"]),
                    ("7 derniers jours", pickup["derniers_7j"]),
                ):
                    with ui.row().classes("w-full items-center justify-between gap-2 p-2.5 rounded-lg bg-slate-50"):
                        with ui.column().classes("gap-0"):
                            ui.label(titre_bloc).classes("text-xs font-semibold text-slate-700")
                            ui.label(
                                f"{bloc['reservations']} nouvelle{'s' if bloc['reservations'] > 1 else ''} · "
                                f"{bloc['nuits']} nuit{'s' if bloc['nuits'] > 1 else ''}"
                            ).classes("text-xs text-ardoise")
                        ui.label(format_euros(bloc["ca_hebergement_centimes"])).classes(
                            "text-sm font-semibold text-primary tabular-nums"
                        )
                with ui.row().classes("w-full items-center justify-between text-xs pt-1"):
                    ui.label("Annulations (7 derniers jours)").classes("text-ardoise")
                    nb_annul = pickup["derniers_7j"]["annulations"]
                    ui.badge(str(nb_annul)).props(
                        f"color={'negative-soft' if nb_annul > 0 else 'ardoise-soft'} "
                        f"text-color={'negative' if nb_annul > 0 else 'ardoise'}"
                    ).classes("px-2 py-0.5 font-semibold")
