import asyncio
import unicodedata
from collections.abc import Awaitable, Callable
from datetime import date, timedelta
from functools import partial
from zoneinfo import ZoneInfo

from nicegui import app, context, ui

from ma_receptionniste.auth import est_admin_hotel_courant, hotel_courant_info
from ma_receptionniste.dashboard import charger_dashboard_exploitation
from ma_receptionniste.facturation import aujourd_hui_hotel, format_euros
from ma_receptionniste.models import StatutReservation
from ma_receptionniste.pages.composants.notifications_paiement import enregistrer_hook_paiement_client
from ma_receptionniste.pages.composants.taches import creer_panneau_taches
from ma_receptionniste.pages.evenements import formater_periode_incluse
from ma_receptionniste.pages.layout import (
    CHEMIN_EVENEMENTS,
    CHEMIN_PAIEMENTS,
    CHEMIN_RESERVATIONS_INTERNET,
    badge,
    etat_vide,
    page,
)
from ma_receptionniste.pages.theme import JOURS, couleur_texte_lisible, date_courte, date_heure, date_longue
from ma_receptionniste.paiements import (
    ErreurPaiement,
    ResumeDemandeRemboursementDashboard,
    SynthesePaiementsDashboard,
    charger_synthese_paiements_dashboard,
    refuser_demande_remboursement,
    valider_demande_remboursement,
)
from ma_receptionniste.saisie import basculer_etat, cloturer_sejours_j2_soldes, declarer_no_show, enregistrer_fiche
from ma_receptionniste.taches import taches_du_jour
from ma_receptionniste.tenant import run_io

_COLONNES_PAR_ONGLET: dict[str, list[dict]] = {
    "arrivees": [
        {
            "name": "heure",
            "label": "Heure",
            "field": "heure",
            "align": "left",
            "sortable": True,
            "classes": "w-px whitespace-nowrap",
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
            "name": "chambres",
            "label": "Chambres",
            "field": "chambres",
            "align": "left",
            "sortable": True,
            "headerClasses": "whitespace-nowrap",
        },
        {
            "name": "personnes",
            "label": "Pers.",
            "field": "personnes",
            "align": "right",
            "sortable": True,
            "classes": "w-px whitespace-nowrap",
            "headerClasses": "whitespace-nowrap",
        },
        {
            "name": "nuits",
            "label": "Nuits",
            "field": "nuits",
            "align": "right",
            "sortable": True,
            "classes": "w-px whitespace-nowrap",
            "headerClasses": "whitespace-nowrap",
        },
        {
            "name": "canal",
            "label": "Canal",
            "field": "canal",
            "align": "left",
            "sortable": True,
            "headerClasses": "whitespace-nowrap",
        },
        {
            "name": "etiquettes",
            "label": "Étiquettes",
            "field": "etiquettes_texte",
            "align": "left",
            "headerClasses": "whitespace-nowrap",
        },
        {
            "name": "solde",
            "label": "Solde",
            "field": "solde_centimes",
            "align": "right",
            "sortable": True,
            "classes": "w-px whitespace-nowrap",
            "headerClasses": "whitespace-nowrap",
        },
        {
            "name": "statut",
            "label": "Statut",
            "field": "statut",
            "align": "left",
            "sortable": True,
            "headerClasses": "whitespace-nowrap",
        },
    ],
    "departs": [
        {
            "name": "heure",
            "label": "Heure",
            "field": "heure",
            "align": "left",
            "sortable": True,
            "classes": "w-px whitespace-nowrap",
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
            "name": "chambres",
            "label": "Chambres",
            "field": "chambres",
            "align": "left",
            "sortable": True,
            "headerClasses": "whitespace-nowrap",
        },
        {
            "name": "personnes",
            "label": "Pers.",
            "field": "personnes",
            "align": "right",
            "sortable": True,
            "classes": "w-px whitespace-nowrap",
            "headerClasses": "whitespace-nowrap",
        },
        {
            "name": "canal",
            "label": "Canal",
            "field": "canal",
            "align": "left",
            "sortable": True,
            "headerClasses": "whitespace-nowrap",
        },
        {
            "name": "facture",
            "label": "Facture",
            "field": "facture_texte",
            "align": "left",
            "sortable": True,
            "headerClasses": "whitespace-nowrap",
        },
        {
            "name": "solde",
            "label": "Solde",
            "field": "solde_centimes",
            "align": "right",
            "sortable": True,
            "classes": "w-px whitespace-nowrap",
            "headerClasses": "whitespace-nowrap",
        },
        {
            "name": "statut",
            "label": "Statut",
            "field": "statut",
            "align": "left",
            "sortable": True,
            "headerClasses": "whitespace-nowrap",
        },
        {
            "name": "action",
            "label": "Action",
            "field": "id",
            "align": "right",
            "classes": "w-px whitespace-nowrap",
            "headerClasses": "whitespace-nowrap",
        },
    ],
    "en_maison": [
        {
            "name": "mouvement",
            "label": "Mouvement",
            "field": "mouvement",
            "align": "left",
            "sortable": True,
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
            "name": "chambres",
            "label": "Chambres",
            "field": "chambres",
            "align": "left",
            "sortable": True,
            "headerClasses": "whitespace-nowrap",
        },
        {
            "name": "depart",
            "label": "Départ",
            "field": "depart",
            "align": "left",
            "sortable": True,
            "classes": "w-px whitespace-nowrap",
            "headerClasses": "whitespace-nowrap",
        },
        {
            "name": "personnes",
            "label": "Pers.",
            "field": "personnes",
            "align": "right",
            "sortable": True,
            "classes": "w-px whitespace-nowrap",
            "headerClasses": "whitespace-nowrap",
        },
        {
            "name": "canal",
            "label": "Canal",
            "field": "canal",
            "align": "left",
            "sortable": True,
            "headerClasses": "whitespace-nowrap",
        },
        {
            "name": "etiquettes",
            "label": "Étiquettes",
            "field": "etiquettes_texte",
            "align": "left",
            "headerClasses": "whitespace-nowrap",
        },
        {
            "name": "solde",
            "label": "Solde",
            "field": "solde_centimes",
            "align": "right",
            "sortable": True,
            "classes": "w-px whitespace-nowrap",
            "headerClasses": "whitespace-nowrap",
        },
        {
            "name": "statut",
            "label": "Statut",
            "field": "statut",
            "align": "left",
            "sortable": True,
            "headerClasses": "whitespace-nowrap",
        },
    ],
    "tous": [
        {
            "name": "mouvement",
            "label": "Aujourd'hui",
            "field": "mouvement",
            "align": "left",
            "sortable": True,
            "headerClasses": "whitespace-nowrap",
        },
        {
            "name": "heure",
            "label": "Heure",
            "field": "heure",
            "align": "left",
            "sortable": True,
            "classes": "w-px whitespace-nowrap",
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
            "name": "chambres",
            "label": "Chambres",
            "field": "chambres",
            "align": "left",
            "sortable": True,
            "headerClasses": "whitespace-nowrap",
        },
        {
            "name": "arrivee",
            "label": "Arrivée",
            "field": "arrivee",
            "align": "left",
            "sortable": True,
            "classes": "w-px whitespace-nowrap",
            "headerClasses": "whitespace-nowrap",
        },
        {
            "name": "depart",
            "label": "Départ",
            "field": "depart",
            "align": "left",
            "sortable": True,
            "classes": "w-px whitespace-nowrap",
            "headerClasses": "whitespace-nowrap",
        },
        {
            "name": "canal",
            "label": "Canal",
            "field": "canal",
            "align": "left",
            "sortable": True,
            "headerClasses": "whitespace-nowrap",
        },
        {
            "name": "solde",
            "label": "Solde",
            "field": "solde_centimes",
            "align": "right",
            "sortable": True,
            "classes": "w-px whitespace-nowrap",
            "headerClasses": "whitespace-nowrap",
        },
        {
            "name": "statut",
            "label": "Statut",
            "field": "statut",
            "align": "left",
            "sortable": True,
            "headerClasses": "whitespace-nowrap",
        },
    ],
}

_HTML_CHAMBRES_BADGES = (
    '<div v-if="props.row.chambres_details.length" class="flex flex-wrap gap-1">\n'
    '  <q-badge v-for="ch in props.row.chambres_details" :key="ch.id"\n'
    "           :color=\"ch.prete ? 'positive-soft' : 'warning-soft'\"\n"
    "           :text-color=\"ch.prete ? 'positive' : 'warning'\"\n"
    '           :label="ch.nom"\n'
    '           class="px-2 py-0.5 font-medium" />\n'
    "</div>\n"
    '<span v-else class="text-ardoise">—</span>'
)

_HTML_ETIQUETTES_SPANS = (
    '<span v-for="et in props.row.etiquettes" :key="et.id"\n'
    '      class="px-2 py-0.5 rounded-full text-xs font-semibold leading-tight"\n'
    '      :style="{ backgroundColor: et.couleur, color: et.texte_couleur }">\n'
    "  {{ et.nom }}\n"
    "</span>"
)

_HTML_SOLDE = (
    '<span :class="props.row.solde_centimes > 0 ? \'text-negative font-semibold\' : \'text-positive\'">\n'
    "  {{ props.row.solde_affiche }}\n"
    "</span>"
)

_HTML_FACTURE_BADGES = (
    '<q-badge v-if="props.row.facture_emise" color="positive-soft" text-color="positive" label="Émise"\n'
    '         class="px-2 py-0.5 font-medium" />\n'
    '<q-badge v-else-if="props.row.total_centimes > 0" color="warning-soft" text-color="warning"\n'
    '         label="À émettre" class="px-2 py-0.5 font-medium" />'
)

_HTML_STATUT_BADGES = (
    '<q-badge :color="props.row.couleur + \'-soft\'" :text-color="props.row.couleur"\n'
    '         :label="props.row.statut" class="px-2 py-1 font-medium" />\n'
    '<q-badge v-if="props.row.arrivee_badge" :color="props.row.arrive ? \'positive-soft\' : \'ardoise-soft\'"\n'
    "         :text-color=\"props.row.arrive ? 'positive' : 'ardoise'\" :label=\"props.row.arrivee_badge\"\n"
    '         class="px-1.5 py-0.5 text-xs" />'
)

_HTML_ACTION_DEPART = (
    '<q-btn v-if="props.row.peut_checkout" dense unelevated no-caps size="sm" color="primary" label="Check-out"\n'
    '       class="px-2.5 font-medium whitespace-nowrap" @click.stop="$parent.$emit(\'checkout\', props.row)" />\n'
    '<span v-else-if="props.row.statut_code !== \'parti\'" class="text-xs text-ardoise whitespace-nowrap">\n'
    "  Multi-séjours\n"
    "</span>\n"
    '<span v-else class="text-xs text-ardoise">—</span>'
)

_CELLULES_DESKTOP: dict[str, str] = {
    "heure": '<q-td key="heure" :props="props">{{ props.row.heure }}</q-td>',
    "mouvement": '<q-td key="mouvement" :props="props">{{ props.row.mouvement }}</q-td>',
    "client": (
        '<q-td key="client" :props="props">\n'
        '  <div class="font-medium text-slate-800">{{ props.row.client }}</div>\n'
        '  <div v-if="props.row.notes_apercu" class="text-xs text-ardoise truncate max-w-[260px]">\n'
        "    {{ props.row.notes_apercu }}\n"
        "  </div>\n"
        "</q-td>"
    ),
    "chambres": f'<q-td key="chambres" :props="props">\n{_HTML_CHAMBRES_BADGES}\n</q-td>',
    "personnes": '<q-td key="personnes" :props="props">{{ props.row.personnes }}</q-td>',
    "nuits": '<q-td key="nuits" :props="props">{{ props.row.nuits }}</q-td>',
    "arrivee": '<q-td key="arrivee" :props="props">{{ props.row.arrivee_affichee }}</q-td>',
    "depart": '<q-td key="depart" :props="props">{{ props.row.depart_affiche }}</q-td>',
    "canal": '<q-td key="canal" :props="props">{{ props.row.canal }}</q-td>',
    "etiquettes": (
        '<q-td key="etiquettes" :props="props">\n'
        f'  <div v-if="props.row.etiquettes.length" class="flex flex-wrap gap-1">\n{_HTML_ETIQUETTES_SPANS}\n  </div>\n'
        '  <span v-else class="text-ardoise">—</span>\n'
        "</q-td>"
    ),
    "facture": (
        f'<q-td key="facture" :props="props">\n{_HTML_FACTURE_BADGES}\n'
        '  <span v-else class="text-ardoise">—</span>\n'
        "</q-td>"
    ),
    "solde": f'<q-td key="solde" :props="props">\n{_HTML_SOLDE}\n</q-td>',
    "statut": (
        '<q-td key="statut" :props="props">\n'
        f'  <div class="flex items-center gap-1.5">\n{_HTML_STATUT_BADGES}\n  </div>\n'
        "</q-td>"
    ),
    "action": f'<q-td key="action" :props="props">\n{_HTML_ACTION_DEPART}\n</q-td>',
}


def _bouton_tri(col: str, libelle: str) -> str:
    return (
        '<button type="button" class="dashboard-tri" '
        f':class="props.colsMap.{col}.__thClass" @click="props.sort(\'{col}\')">\n'
        f"  {libelle}\n"
        f'  <q-icon name="arrow_upward" :class="props.colsMap.{col}.__iconClass" />\n'
        "</button>"
    )


def _entete_tableau(onglet: str) -> str:
    sep = '<span class="text-slate-300">·</span>'
    l1_gauche = _bouton_tri("statut", "Statut")
    if onglet in ("arrivees", "departs"):
        l1_droite = _bouton_tri("heure", "Heure")
    elif onglet == "en_maison":
        l1_droite = _bouton_tri("mouvement", "Mouvement")
    else:
        l1_droite = f'{_bouton_tri("mouvement", "Aujourd\'hui")}\n{sep}\n{_bouton_tri("heure", "Heure")}'

    th_action = (
        '\n  <th rowspan="3" class="text-right align-middle w-px whitespace-nowrap dashboard-th-action">Action</th>'
        if onglet == "departs"
        else ""
    )

    l2 = f'{_bouton_tri("client", "Client")}\n{sep}\n{_bouton_tri("chambres", "Chambres")}\n{sep}\n'
    l2 += _bouton_tri("canal", "Canal")

    if onglet == "arrivees":
        l3_gauche = f'{_bouton_tri("personnes", "Pers.")}\n{sep}\n{_bouton_tri("nuits", "Nuits")}\n{sep}\n'
        l3_gauche += "<span>Étiquettes</span>"
    elif onglet == "departs":
        l3_gauche = f'{_bouton_tri("personnes", "Pers.")}\n{sep}\n{_bouton_tri("facture", "Facture")}'
    elif onglet == "en_maison":
        l3_gauche = f'{_bouton_tri("depart", "Départ")}\n{sep}\n{_bouton_tri("personnes", "Pers.")}\n{sep}\n'
        l3_gauche += "<span>Étiquettes</span>"
    else:
        l3_gauche = f'{_bouton_tri("arrivee", "Arrivée")}\n<span>→</span>\n{_bouton_tri("depart", "Départ")}'

    l3_droite = _bouton_tri("solde", "Solde")

    return (
        '<q-tr :props="props" class="dashboard-table-desktop">\n'
        '  <q-th v-for="col in props.cols" :key="col.name" :props="props">{{ col.label }}</q-th>\n'
        "</q-tr>\n"
        '<tr class="dashboard-table-mobile dashboard-mobile-entete">\n'
        '  <th class="text-left dashboard-th-sous">\n'
        '    <div class="flex flex-wrap items-center justify-between gap-2">\n'
        f"      {l1_gauche}\n"
        f'      <div class="flex items-center gap-1.5">{l1_droite}</div>\n'
        "    </div>\n"
        f"  </th>{th_action}\n"
        "</tr>\n"
        '<tr class="dashboard-table-mobile dashboard-mobile-entete">\n'
        '  <th class="text-left dashboard-th-sous">\n'
        '    <div class="flex flex-wrap items-center gap-x-1.5 gap-y-0.5">\n'
        f"      {l2}\n"
        "    </div>\n"
        "  </th>\n"
        "</tr>\n"
        '<tr class="dashboard-table-mobile dashboard-mobile-entete">\n'
        '  <th class="text-left dashboard-th-fin">\n'
        '    <div class="flex flex-wrap items-center justify-between gap-2">\n'
        f'      <div class="flex flex-wrap items-center gap-x-1.5 gap-y-0.5">{l3_gauche}</div>\n'
        f"      {l3_droite}\n"
        "    </div>\n"
        "  </th>\n"
        "</tr>"
    )


def _corps_tableau(onglet: str) -> str:
    cellules_desktop = "\n  ".join(_CELLULES_DESKTOP[col["name"]] for col in _COLONNES_PAR_ONGLET[onglet])

    if onglet in ("arrivees", "departs"):
        l1_droite = '<span class="text-xs font-medium text-slate-700 whitespace-nowrap">{{ props.row.heure }}</span>'
    elif onglet == "en_maison":
        l1_droite = '<span class="text-xs font-medium text-slate-700">{{ props.row.mouvement }}</span>'
    else:
        l1_droite = (
            '<div class="flex items-center gap-1.5 text-xs text-slate-700">\n'
            '  <span class="font-medium">{{ props.row.mouvement }}</span>\n'
            '  <span class="text-slate-300">·</span>\n'
            '  <span class="whitespace-nowrap">{{ props.row.heure }}</span>\n'
            "</div>"
        )

    etiquettes_mobile = (
        '  <div v-if="props.row.etiquettes.length" class="flex flex-wrap gap-1">\n'
        f"{_HTML_ETIQUETTES_SPANS}\n"
        "  </div>"
    )
    if onglet == "arrivees":
        l3_gauche = (
            '<span class="text-slate-700">\n'
            "  {{ props.row.personnes }} pers. · {{ props.row.nuits }} nuit{{ props.row.nuits > 1 ? 's' : '' }}\n"
            "</span>\n"
            f"{etiquettes_mobile}"
        )
    elif onglet == "departs":
        l3_gauche = f'<span class="text-slate-700">{{{{ props.row.personnes }}}} pers.</span>\n{_HTML_FACTURE_BADGES}'
    elif onglet == "en_maison":
        l3_gauche = (
            '<span class="text-slate-700">\n'
            "  Départ {{ props.row.depart_affiche }} · {{ props.row.personnes }} pers.\n"
            "</span>\n"
            f"{etiquettes_mobile}"
        )
    else:
        l3_gauche = (
            '<div class="flex flex-wrap items-baseline gap-x-1 text-slate-700">\n'
            '  <span class="whitespace-nowrap">{{ props.row.arrivee_affichee }}</span>\n'
            '  <span class="text-slate-400">→</span>\n'
            '  <span class="whitespace-nowrap">{{ props.row.depart_affiche }}</span>\n'
            "</div>"
        )

    td_action_mobile = (
        '\n  <td class="text-right align-middle w-px dashboard-td-action">\n'
        f"    {_HTML_ACTION_DEPART}\n"
        "  </td>"
        if onglet == "departs"
        else ""
    )

    clic_ligne = "@click=\"$parent.$emit('rowClick', null, props.row, props.pageIndex)\""
    return (
        f'<q-tr :props="props" class="dashboard-table-desktop" {clic_ligne}>\n'
        f"  {cellules_desktop}\n"
        "</q-tr>\n"
        f'<q-tr :props="props" class="dashboard-table-mobile" {clic_ligne}>\n'
        '  <td class="text-left align-top dashboard-td-infos">\n'
        '    <div class="flex flex-col gap-1.5 min-w-0">\n'
        '      <div class="flex flex-wrap items-center justify-between gap-x-2 gap-y-1">\n'
        f'        <div class="flex flex-wrap items-center gap-1">{_HTML_STATUT_BADGES}</div>\n'
        f"        {l1_droite}\n"
        "      </div>\n"
        '      <div class="flex flex-col gap-1 min-w-0">\n'
        '        <div class="flex flex-wrap items-baseline gap-x-1.5 gap-y-0.5 leading-snug"\n'
        '             style="overflow-wrap: anywhere">\n'
        '          <span class="font-medium text-slate-900">{{ props.row.client }}</span>\n'
        '          <span class="text-slate-300">·</span>\n'
        '          <span class="text-xs text-ardoise">{{ props.row.canal }}</span>\n'
        "        </div>\n"
        '        <div v-if="props.row.notes_apercu" class="text-xs text-ardoise" style="overflow-wrap: anywhere">\n'
        "          {{ props.row.notes_apercu }}\n"
        "        </div>\n"
        f"        {_HTML_CHAMBRES_BADGES}\n"
        "      </div>\n"
        '      <div class="flex flex-wrap items-center justify-between gap-x-2 gap-y-1 text-xs leading-tight">\n'
        f'        <div class="flex flex-wrap items-center gap-x-1.5 gap-y-1 min-w-0">{l3_gauche}</div>\n'
        f'        <span class="font-medium whitespace-nowrap">{_HTML_SOLDE}</span>\n'
        "      </div>\n"
        "    </div>\n"
        f"  </td>{td_action_mobile}\n"
        "</q-tr>"
    )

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
    return f"rounded-lg border {bordure} p-2.5 cursor-pointer transition-colors min-w-0"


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

    with (
        ui.card()
        .props("flat bordered")
        .classes("flex-row items-center gap-2.5 sm:gap-3 px-3 py-2.5 sm:px-4 sm:py-3 rounded-lg min-w-0 w-full no-wrap")
        .mark(marque)
    ):
        badge_icone = ui.element("div").classes(_classes_badge(couleur))
        with badge_icone:
            el_icone = ui.icon(icone, size="1.25rem")
        with ui.column().classes("gap-0 min-w-0 flex-1"):
            el_valeur = ui.label(str(valeur)).classes(
                "text-xl sm:text-2xl font-semibold leading-none tabular-nums truncate w-full"
            )
            ui.label(libelle).classes("text-xs font-medium text-slate-700 mt-1 leading-tight")
            el_sous_texte = ui.label(sous_texte).classes("text-[11px] text-ardoise truncate w-full")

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
        "jour": aujourd_hui,
        "sous_onglet": "arrivees",
        "recherche": "",
        "filtre_menage": "toutes",
        "onglet_prestations": "jour",
    }
    verrou_action = asyncio.Lock()
    checkout_cible: dict = {"ligne": None}
    checkout_j2_cibles: dict[str, list[dict]] = {"items": []}
    no_show_cible: dict = {"item": None}
    maj_exploitation_menage: dict[str, Callable[[dict], Awaitable[None]] | None] = {"fn": None}
    client_dash = context.client
    requete_http = getattr(client_dash, "request", None)
    auth_ctx = getattr(requete_http.state, "auth_context", None) if requete_http is not None else None
    if auth_ctx is not None:
        est_admin_hotel = bool(auth_ctx.est_admin_hotel)
        hotel_info = auth_ctx.hotel
    else:
        est_admin_hotel = bool(await run_io(est_admin_hotel_courant))
        hotel_info = await run_io(hotel_courant_info)
    try:
        fuseau_dash = ZoneInfo(hotel_info.timezone if hotel_info is not None else "Europe/Paris")
    except Exception:
        fuseau_dash = ZoneInfo("Europe/Paris")
    user_id_dash = app.storage.user.get("user_id")

    with page("/dashboard", "Dashboard"):
        ui.query(".nicegui-content").classes("page-dashboard")
        # Dialogue de confirmation de check-out si un solde reste dû
        with (
            ui.dialog().mark("dialogue-confirmation-checkout") as dialogue_checkout,
            ui.card().classes("w-[28rem] max-w-full gap-3 p-4 sm:p-5"),
        ):
            titre_checkout = ui.label("Confirmer le départ ?").classes("text-base font-semibold")
            message_checkout = ui.label("").classes("text-sm text-slate-700")
            with ui.row().classes("w-full justify-end gap-2 mt-2 flex-wrap"):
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

        # Dialogue de confirmation de no-show depuis l'alerte Arrivées passées non cochées
        with (
            ui.dialog().mark("dialogue-confirmation-no-show") as dialogue_no_show,
            ui.card().classes("w-[28rem] max-w-full gap-3 p-4 sm:p-5"),
        ):
            titre_no_show = ui.label("Déclarer un no-show ?").classes("text-base font-semibold")
            message_no_show = ui.label("").classes("text-sm text-slate-700")
            motif_no_show_input = ui.input("Motif (optionnel)").classes("w-full").mark("motif-no-show-dashboard")
            with ui.row().classes("w-full justify-end gap-2 mt-2 flex-wrap"):
                ui.button("Annuler", on_click=dialogue_no_show.close).props("flat color=ardoise")

                async def confirmer_no_show_alerte() -> None:
                    item = no_show_cible["item"]
                    motif = motif_no_show_input.value
                    dialogue_no_show.close()
                    if item is not None:
                        await _executer_no_show(int(item["reservation_id"]), motif)

                ui.button("Déclarer no-show", color="secondary", on_click=confirmer_no_show_alerte).mark(
                    "confirmer-no-show-dashboard"
                )

        # Dialogue de confirmation de check-out groupé pour les séjours J-2 soldés
        with (
            ui.dialog().mark("dialogue-confirmation-checkout-j2") as dialogue_checkout_j2,
            ui.card().classes("w-[28rem] max-w-full gap-3 p-4 sm:p-5"),
        ):
            titre_checkout_j2 = ui.label("Confirmer le check-out groupé ?").classes("text-base font-semibold")
            message_checkout_j2 = ui.label("").classes("text-sm text-slate-700")
            liste_checkout_j2 = ui.column().classes(
                "w-full gap-1.5 max-h-60 overflow-y-auto rounded-md border border-slate-200 p-2.5 bg-slate-50/60"
            )
            with ui.row().classes("w-full justify-end gap-2 mt-2 flex-wrap"):
                ui.button("Annuler", on_click=dialogue_checkout_j2.close).props("flat color=ardoise")

                async def confirmer_checkout_j2() -> None:
                    items = list(checkout_j2_cibles["items"])
                    dialogue_checkout_j2.close()
                    if items:
                        await _executer_checkout_j2([int(item["reservation_id"]) for item in items])

                bouton_confirmer_checkout_j2 = ui.button(
                    "Confirmer le check-out",
                    color="primary",
                    on_click=confirmer_checkout_j2,
                ).mark("confirmer-checkout-j2")

        afficher_taches = creer_panneau_taches(etat, aujourd_hui, user_id_dash)

        conteneur_dashboard = ui.column().classes("w-full gap-4 min-w-0 dashboard-conteneur")
        with conteneur_dashboard:
            # Barre de contrôles du jour
            with ui.card().props("flat bordered").classes("w-full rounded-lg px-3 py-2 sm:px-4 min-w-0 max-w-full"):
                with ui.row().classes("w-full items-center justify-between gap-3 flex-wrap"):
                    with ui.row().classes("items-center gap-2 no-wrap"):
                        ui.icon("today", size="1.15rem").classes("text-primary")
                        ui.label("Exploitation / Jour J").classes("text-sm font-semibold text-slate-800")

                    with ui.row().classes("items-center gap-2 flex-wrap max-w-full"):
                        with ui.row().classes("items-center gap-1.5 flex-wrap"):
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
                        with ui.row().classes("items-center gap-1 flex-wrap max-w-full"):
                            ui.button(
                                icon="chevron_left",
                                on_click=lambda: changer_jour(etat["jour"] - timedelta(days=1)),
                            ).props("flat round dense color=ardoise").mark("jour-precedent")
                            with (
                                ui.button(date_longue(etat["jour"]), icon="calendar_today")
                                .props("outline dense color=ardoise")
                                .classes("first-letter:uppercase max-w-full")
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

        async def _executer_no_show(reservation_id: int, motif: str | None) -> None:
            async with verrou_action:
                user_id = app.storage.user.get("user_id")
                await run_io(declarer_no_show, reservation_id, user_id, motif=motif)
            ui.notify("No-show déclaré", type="warning")
            await vue_exploitation.refresh()

        def _demander_no_show(item: dict) -> None:
            no_show_cible["item"] = item
            titre_no_show.set_text(f"Déclarer un no-show · {item['client']}")
            message_no_show.set_text(
                "La réservation passe au statut « No-show » et ses chambres sont libérées sur le planning."
            )
            motif_no_show_input.value = ""
            dialogue_no_show.open()

        async def _executer_checkout_j2(reservation_ids: list[int]) -> None:
            async with verrou_action:
                user_id = app.storage.user.get("user_id")
                clotures = await run_io(
                    cloturer_sejours_j2_soldes,
                    user_id,
                    reservation_ids=reservation_ids,
                )
            nb = len(clotures or [])
            if nb == 0:
                ui.notify("Aucun séjour J-2 soldé à clôturer", type="info")
            elif nb == 1:
                ui.notify("1 séjour passé en « Parti »", type="positive")
            else:
                ui.notify(f"{nb} séjours passés en « Parti »", type="positive")
            await vue_exploitation.refresh()

        def _demander_checkout_j2(items: list[dict]) -> None:
            if not items:
                return
            checkout_j2_cibles["items"] = list(items)
            nb = len(items)
            titre_checkout_j2.set_text(
                f"Check-out de {nb} séjour{'s' if nb > 1 else ''} J-2 soldé{'s' if nb > 1 else ''} ?"
            )
            message_checkout_j2.set_text(
                "Les réservations suivantes (terminées au plus tard à J-2 et exactement soldées) "
                "passeront au statut « Parti » :"
            )
            liste_checkout_j2.clear()
            with liste_checkout_j2:
                for item in items:
                    with ui.row().classes("w-full items-center justify-between gap-2 text-xs no-wrap"):
                        ui.label(f"{item['client']} ({item['chambres'] or '—'})").classes(
                            "font-medium text-slate-800 min-w-0 flex-1 truncate"
                        )
                        ui.label(f"Départ {date_courte(item['date_fin'])} · {item['statut_libelle']}").classes(
                            "text-ardoise whitespace-nowrap shrink-0"
                        )
            bouton_confirmer_checkout_j2.set_text(f"Confirmer le check-out ({nb})")
            dialogue_checkout_j2.open()

        async def _basculer_menage(chambre_id: int) -> None:
            async with verrou_action:
                nouvel_etat = await run_io(basculer_etat, chambre_id)
                if nouvel_etat is not None:
                    libelle = "Prête" if nouvel_etat.value == "pret" else "Non prête"
                    ui.notify(f"Chambre passée en « {libelle} »", type="positive")
                maj = maj_exploitation_menage["fn"]
                if maj is not None:
                    jour_cible = etat["jour"]
                    nouvelles_donnees = await run_io(charger_dashboard_exploitation, jour_cible)
                    if nouvelles_donnees is None or ui.context.client.is_deleted:
                        return
                    if maj_exploitation_menage["fn"] is maj and etat["jour"] == jour_cible:
                        await maj(nouvelles_donnees)
                        return
            await vue_exploitation.refresh()

        @ui.refreshable
        async def vue_exploitation() -> None:
            donnees = await run_io(charger_dashboard_exploitation, etat["jour"])
            synthese_paiements = await run_io(
                partial(charger_synthese_paiements_dashboard, est_admin=est_admin_hotel)
            )
            taches = await run_io(taches_du_jour, etat["jour"])
            if donnees is None or taches is None or ui.context.client.is_deleted:
                return
            _maj_controles_jour()
            ind = donnees["indicateurs"]

            # Ligne 1 : 6 cartes KPI
            with ui.element("div").classes("w-full grid gap-2.5 sm:gap-3 dashboard-kpi-exploitation"):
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
            with ui.element("div").classes("w-full grid gap-4 items-start dashboard-grille-principale"):
                with ui.column().classes("w-full gap-4 min-w-0 dashboard-colonne-principale"):
                    maj_reservations = _section_reservations(donnees["mouvements"], etat, _demander_checkout)
                    maj_menage = _section_menage(donnees["menage"], etat, _basculer_menage)
                    _section_activite(donnees["activite"])

                with ui.element("div").classes("w-full grid gap-4 items-start min-w-0 dashboard-colonne-laterale"):
                    maj_alertes = _section_alertes(donnees["alertes"], _demander_no_show, _demander_checkout_j2)
                    afficher_taches(taches)
                    if synthese_paiements is not None:
                        _section_paiements_dashboard(
                            client_dash,
                            synthese_paiements,
                            est_admin=est_admin_hotel,
                            user_id=user_id_dash,
                            fuseau=fuseau_dash,
                            apres_decision=vue_exploitation.refresh,
                        )
                    if donnees["wubook"]["actif"]:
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

        with conteneur_dashboard:
            await vue_exploitation()

        async def _sur_evenement_paiement_dashboard(_evt: dict) -> None:
            if not client_dash.is_deleted:
                await vue_exploitation.refresh()

        enregistrer_hook_paiement_client(_sur_evenement_paiement_dashboard)


def _section_reservations(
    mouvements: dict[str, list[dict]],
    etat: dict,
    on_checkout,
) -> Callable[[dict[str, list[dict]]], Awaitable[None]]:
    donnees_mouvements = {"valeur": mouvements}
    filtrer_courant = [lambda: None]
    lignes_courantes: list[list[dict]] = [[]]
    tableau_courant: list[ui.table | None] = [None]

    with (
        ui.card()
        .props("flat bordered")
        .classes("w-full max-w-full rounded-lg p-0 gap-0 overflow-hidden min-w-0 dashboard-carte-reservations")
        .mark("carte-reservations")
    ):
        with ui.row().classes(
            "w-full items-center justify-between gap-2 sm:gap-3 px-3 sm:px-4 py-3 border-b border-slate-200 flex-wrap"
        ):
            with ui.row().classes("items-center gap-2 sm:gap-3 flex-wrap"):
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

        with ui.element("div").classes("w-full px-3 sm:px-4 pt-3 pb-1"):
            recherche = (
                ui.input(value=etat["recherche"], placeholder="Rechercher une réservation")
                .props("outlined dense clearable")
                .classes("w-full")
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
                .props("dense flat wrap-cells")
                .classes("w-full max-w-full tableau-dashboard [&_tbody_tr]:cursor-pointer")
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

            tableau.add_slot("header", _entete_tableau(onglet))
            tableau.add_slot("body", _corps_tableau(onglet))
            if onglet == "departs":
                tableau.on("checkout", on_checkout)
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

    with (
        ui.card()
        .props("flat bordered")
        .classes("w-full max-w-full rounded-lg p-0 gap-0 overflow-hidden min-w-0 dashboard-carte-menage")
        .mark("carte-menage")
    ):
        with ui.row().classes(
            "w-full items-center justify-between gap-2 sm:gap-3 px-3 sm:px-4 py-3 border-b border-slate-200 flex-wrap"
        ):
            with ui.row().classes("items-center gap-2 sm:gap-3 flex-wrap"):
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

            with ui.row().classes("items-center gap-1 flex-wrap"):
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
            with ui.column().classes("w-full p-3 sm:p-4 gap-3 sm:gap-4"):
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
                        with ui.row().classes("items-center gap-2 flex-wrap"):
                            ui.label(etage_info["libelle"]).classes(
                                "text-xs font-semibold uppercase tracking-wide text-ardoise"
                            )
                            compteur_etage = ui.label(
                                f"{etage_info['nb_pretes']}/{etage_info['nb_total']} prêtes"
                            ).classes("text-xs text-ardoise")
                            compteurs_etages[etage_info["etage"]] = compteur_etage
                        with ui.element("div").classes("w-full grid gap-2 dashboard-grille-menage"):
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
                                        ui.label(ch["nom"]).classes(
                                            "font-semibold text-sm text-slate-800 min-w-0 flex-1 truncate"
                                        )
                                        badge_etat = (
                                            ui.badge("Prête" if prete else "Non prête")
                                            .props(_props_badge_etat_menage(prete))
                                            .classes("px-1.5 py-0.5 text-[11px] font-medium shrink-0")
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
                                        ui.label(ch["client"]).classes("text-xs text-slate-600 truncate w-full mt-1")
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
    with (
        ui.card()
        .props("flat bordered")
        .classes("w-full max-w-full rounded-lg p-0 gap-0 min-w-0 overflow-hidden")
        .mark("carte-activite")
    ):
        with ui.row().classes(
            "w-full items-center justify-between gap-2 px-3 sm:px-4 py-3 border-b border-slate-200 flex-wrap"
        ):
            ui.label("Activité récente").classes("font-medium")
            ui.label(f"{len(activite)} entrée{'s' if len(activite) > 1 else ''}").classes("text-xs text-ardoise")
        if not activite:
            etat_vide("history", "Aucune activité enregistrée.")
            return
        with ui.column().classes("w-full divide-y divide-slate-100"):
            for entree in activite:
                with ui.row().classes(
                    "w-full items-start justify-between gap-x-3 gap-y-1 px-3 sm:px-4 py-2.5 flex-wrap"
                ):
                    with ui.column().classes("gap-0.5 min-w-0 flex-1"):
                        with ui.row().classes("items-center gap-2 flex-wrap"):
                            ui.label(entree["auteur"]).classes("text-xs font-semibold text-slate-700")
                            if entree["reservation_id"] is not None:
                                libelle = entree["client"] or f"Réservation #{entree['reservation_id']}"
                                cible = entree.get("reservation_uuid") or entree["reservation_id"]
                                ui.link(libelle, f"/reservations/{cible}").classes(
                                    "text-xs font-medium text-primary no-underline hover:underline "
                                    "[overflow-wrap:anywhere]"
                                )
                        ui.label(entree["description"]).classes("text-sm text-slate-700 [overflow-wrap:anywhere]")
                    ui.label(date_heure(entree["date"])).classes("text-xs text-ardoise whitespace-nowrap")


def _bloc_alerte(
    titre: str,
    couleur: str,
    items: list[dict],
    formater,
    *,
    action_item=None,
    action_bloc=None,
) -> None:
    if not items:
        return
    with ui.column().classes("w-full gap-1.5"):
        with ui.row().classes("items-center gap-2"):
            ui.badge(str(len(items))).props(f"color={couleur}-soft text-color={couleur}").classes(
                "px-2 py-0.5 text-xs font-semibold shrink-0"
            )
            ui.label(titre).classes(f"text-xs font-semibold text-{couleur}")
        with ui.column().classes("w-full gap-1 pl-2 border-l-2 border-slate-200"):
            for item in items:
                libelle, detail = formater(item)
                with ui.row().classes("w-full items-center justify-between gap-2 text-xs no-wrap"):
                    ui.link(libelle, f"/reservations/{item['reservation_uuid']}").classes(
                        "font-medium text-slate-800 no-underline hover:text-primary hover:underline "
                        "min-w-0 flex-1 truncate"
                    )
                    ui.label(detail).classes("text-ardoise whitespace-nowrap shrink-0")
                    if action_item is not None:
                        action_item(item)
        if action_bloc is not None:
            action_bloc()


def _section_alertes(
    alertes: dict[str, list[dict]],
    sur_no_show: Callable[[dict], None] | None = None,
    sur_checkout_j2: Callable[[list[dict]], None] | None = None,
) -> Callable[[dict[str, list[dict]]], Awaitable[None]]:
    donnees_alertes = {"valeur": alertes}
    with (
        ui.card()
        .props("flat bordered")
        .classes("w-full max-w-full rounded-lg p-0 gap-0 min-w-0 overflow-hidden")
        .mark("carte-alertes")
    ):
        with ui.row().classes(
            "w-full items-center justify-between gap-2 px-3 sm:px-4 py-3 border-b border-slate-200 flex-wrap"
        ):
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
                with ui.row().classes("w-full items-center gap-2 px-3 sm:px-4 py-4 text-positive"):
                    ui.icon("check_circle", size="1.25rem")
                    ui.label("Aucune alerte à traiter").classes("text-sm font-medium")
                return
            with ui.column().classes("w-full p-3 sm:p-4 gap-3"):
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
                eligibles_j2 = [
                    item for item in courantes["departs_passes_non_clotures"] if item.get("eligible_checkout_j2")
                ]
                _bloc_alerte(
                    "Départs passés non clôturés",
                    "negative",
                    courantes["departs_passes_non_clotures"],
                    lambda i: (
                        f"{i['client']} ({i['chambres'] or '—'})",
                        f"{date_courte(i['date_fin'])[:5]} · "
                        f"{'Soldé' if i.get('solde_centimes', 0) == 0 else format_euros(i['solde_centimes'])}",
                    ),
                    action_bloc=(
                        lambda items=eligibles_j2: (
                            ui.button(
                                f"Check-out tous les séjours J-2 soldés ({len(items)})",
                                icon="done_all",
                                on_click=lambda: sur_checkout_j2(items),
                            )
                            .props("unelevated dense no-caps size=sm color=primary")
                            .classes("w-full max-w-full mt-1 font-medium")
                            .mark("bouton-checkout-j2-soldes")
                        )
                    )
                    if sur_checkout_j2 is not None and eligibles_j2
                    else None,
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
                    action_item=lambda item: (
                        ui.button("No-show", icon="person_off", on_click=lambda i=item: sur_no_show(i))
                        .props("flat dense no-caps size=xs color=secondary")
                        .classes("shrink-0")
                        .mark(f"alerte-no-show-{item['reservation_id']}")
                        if sur_no_show is not None and item.get("statut") == StatutReservation.confirmee
                        else None
                    ),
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
    with (
        ui.card()
        .props("flat bordered")
        .classes("w-full max-w-full rounded-lg p-0 gap-0 min-w-0 overflow-hidden")
        .mark("carte-wubook")
    ):
        with ui.row().classes(
            "w-full items-center justify-between gap-2 px-3 sm:px-4 py-3 border-b border-slate-200 flex-wrap"
        ):
            ui.label("Channel Manager & Réservations Internet").classes("font-medium")
            ui.badge("Prod" if wubook["upload_autorise"] else "Test").props(
                f"color={'positive-soft' if wubook['upload_autorise'] else 'ardoise-soft'} "
                f"text-color={'positive' if wubook['upload_autorise'] else 'ardoise'}"
            ).classes("px-2 py-0.5 text-xs font-medium")
        with ui.column().classes("w-full p-3 sm:p-4 gap-2.5"):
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
                ui.label(f"Erreur synchro : {wubook['derniere_erreur']}").classes(
                    "text-xs text-negative [overflow-wrap:anywhere]"
                )

            with ui.row().classes("w-full items-center justify-between gap-2 pt-1 flex-wrap"):
                ui.link("Réservations Internet", CHEMIN_RESERVATIONS_INTERNET).classes(
                    "text-xs font-medium text-primary no-underline hover:underline"
                )
                ui.link("Disponibilités", "/disponibilites").classes(
                    "text-xs font-medium text-primary no-underline hover:underline"
                )


def _section_prestations(prestations: dict[str, list[dict]], jour: date, etat: dict) -> None:
    lendemain = jour + timedelta(days=1)

    with (
        ui.card()
        .props("flat bordered")
        .classes("w-full max-w-full rounded-lg p-0 gap-0 min-w-0 overflow-hidden")
        .mark("carte-prestations")
    ):
        with ui.row().classes(
            "w-full items-center justify-between gap-2 px-3 sm:px-4 py-3 border-b border-slate-200 flex-wrap"
        ):
            ui.label("Prestations & Services").classes("font-medium")
            with ui.row().classes("items-center gap-1 flex-wrap"):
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
                            with ui.row().classes("w-full items-center justify-between gap-2 pr-2 no-wrap min-w-0"):
                                ui.label(produit["libelle"]).classes(
                                    "text-sm font-medium text-slate-800 min-w-0 flex-1 truncate"
                                )
                                ui.badge(str(produit["total"])).props("color=primary-soft text-color=primary").classes(
                                    "px-2 py-0.5 font-semibold shrink-0"
                                )
                        with ui.column().classes("w-full px-3 sm:px-4 pb-2 gap-1"):
                            for detail in produit["details"]:
                                with ui.row().classes("w-full items-center justify-between text-xs gap-2 no-wrap"):
                                    ui.link(
                                        f"Ch. {detail['chambre']} · {detail['client']}",
                                        f"/reservations/{detail['reservation_uuid']}",
                                    ).classes(
                                        "text-slate-700 no-underline hover:text-primary hover:underline "
                                        "min-w-0 flex-1 truncate"
                                    )
                                    ui.label(f"×{detail['quantite']}").classes(
                                        "font-semibold text-slate-800 tabular-nums shrink-0"
                                    )

        _maj_boutons()
        liste_prestations()


def _section_disponibilites(dispos: dict, changer_jour) -> None:
    ce_soir = dispos["ce_soir_par_type"]
    prevision = dispos["prevision_7j"]

    with (
        ui.card()
        .props("flat bordered")
        .classes("w-full max-w-full rounded-lg p-0 gap-0 min-w-0 overflow-hidden")
        .mark("carte-disponibilites")
    ):
        with ui.row().classes(
            "w-full items-center justify-between gap-2 px-3 sm:px-4 py-3 border-b border-slate-200 flex-wrap"
        ):
            ui.label("Disponibilités ce soir & 7 jours").classes("font-medium")
            ui.link("Grille", "/disponibilites").classes(
                "text-xs font-medium text-primary no-underline hover:underline"
            )
        with ui.column().classes("w-full p-3 sm:p-4 gap-3"):
            if not ce_soir and dispos["sans_type_total"] == 0:
                ui.label("Aucune chambre configurée.").classes("text-sm text-ardoise")
            else:
                with ui.column().classes("w-full gap-1.5"):
                    for item in ce_soir:
                        with ui.row().classes("w-full items-center justify-between text-sm gap-2 no-wrap"):
                            ui.label(item["libelle"]).classes("text-slate-700 truncate flex-1 min-w-0")
                            if item["prix_defaut_centimes"] > 0:
                                ui.label(format_euros(item["prix_defaut_centimes"])).classes(
                                    "text-xs text-ardoise tabular-nums shrink-0 whitespace-nowrap"
                                )
                            couleur = "positive" if item["libres"] > 0 else "negative"
                            ui.badge(f"{item['libres']}/{item['total']}").props(
                                f"color={couleur}-soft text-color={couleur}"
                            ).classes("px-2 py-0.5 text-xs font-semibold tabular-nums shrink-0")
                    if dispos["sans_type_total"] > 0:
                        with ui.row().classes("w-full items-center justify-between text-sm gap-2 no-wrap"):
                            ui.label("Sans type").classes("text-ardoise flex-1 min-w-0 truncate")
                            ui.badge(f"{dispos['sans_type_libres']}/{dispos['sans_type_total']}").props(
                                "color=ardoise-soft text-color=ardoise"
                            ).classes("px-2 py-0.5 text-xs font-semibold tabular-nums shrink-0")

            ui.separator()
            ui.label("Prévision 7 jours").classes("text-xs font-semibold text-ardoise")
            with ui.column().classes("w-full gap-1.5"):
                for item in prevision:
                    ligne = (
                        ui.row()
                        .classes(
                            "w-full items-center gap-1.5 sm:gap-2 text-xs px-1.5 sm:px-2 py-1 rounded "
                            "cursor-pointer hover:bg-slate-50 no-wrap"
                        )
                        .mark(f"prevision-jour-{item['jour'].isoformat()}")
                    )
                    ligne.on("click", lambda _, cible=item["jour"]: changer_jour(cible))
                    with ligne:
                        ui.label(_jour_court_fr(item["jour"])).classes(
                            "w-[4.5rem] sm:w-20 text-slate-700 font-medium shrink-0 whitespace-nowrap"
                        )
                        largeur = min(max(item["taux_occupation"], 0.0), 100.0)
                        couleur_barre = "bg-negative" if item["complet"] else "bg-primary"
                        with ui.element("div").classes(
                            "flex-1 min-w-[2.5rem] h-2 bg-slate-100 rounded-full overflow-hidden"
                        ):
                            ui.element("div").classes(f"h-full {couleur_barre} rounded-full").style(
                                f"width: {largeur:.0f}%"
                            )
                        ui.label(_format_pourcent(item["taux_occupation"])).classes(
                            "w-12 sm:w-14 text-right text-ardoise tabular-nums shrink-0 whitespace-nowrap"
                        )
                        if item["complet"]:
                            ui.badge("Complet").props("color=negative-soft text-color=negative").classes(
                                "px-1.5 py-0 text-[10px] font-semibold shrink-0 whitespace-nowrap"
                            )
                        else:
                            ui.label(f"{item['libres']} lib.").classes(
                                "w-11 sm:w-12 text-right font-medium text-slate-700 tabular-nums shrink-0 "
                                "whitespace-nowrap"
                            )


def _section_evenements(evenements: list[dict]) -> None:
    with (
        ui.card()
        .props("flat bordered")
        .classes("w-full max-w-full rounded-lg p-0 gap-0 min-w-0 overflow-hidden")
        .mark("carte-evenements")
    ):
        with ui.row().classes(
            "w-full items-center justify-between gap-2 px-3 sm:px-4 py-3 border-b border-slate-200 flex-wrap"
        ):
            ui.label("Événements (7 jours)").classes("font-medium")
            ui.link("Voir tout", CHEMIN_EVENEMENTS).classes(
                "text-xs font-medium text-primary no-underline hover:underline"
            )
        if not evenements:
            etat_vide("event_available", "Aucun événement sur les 7 prochains jours.")
            return
        with ui.column().classes("w-full divide-y divide-slate-100"):
            for ev in evenements:
                with ui.column().classes("w-full px-3 sm:px-4 py-2.5 gap-1"):
                    with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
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
                        ui.label(chambres_txt).classes("text-xs text-ardoise [overflow-wrap:anywhere]")
                    if ev["note"]:
                        ui.label(ev["note"]).classes("text-sm text-slate-700 [overflow-wrap:anywhere]")


def _section_caisse(caisse: dict) -> None:
    with (
        ui.card()
        .props("flat bordered")
        .classes("w-full max-w-full rounded-lg p-0 gap-0 min-w-0 overflow-hidden")
        .mark("carte-caisse")
    ):
        with ui.row().classes(
            "w-full items-center justify-between gap-2 px-3 sm:px-4 py-3 border-b border-slate-200 flex-wrap"
        ):
            ui.label("Caisse & Encaissements du jour").classes("font-medium")
            ui.label(f"{caisse['nb_reglements']} règlement{'s' if caisse['nb_reglements'] > 1 else ''}").classes(
                "text-xs text-ardoise"
            )
        with ui.column().classes("w-full p-3 sm:p-4 gap-2.5"):
            ui.label(format_euros(caisse["total_encaisse_centimes"])).classes(
                "text-xl sm:text-2xl font-semibold text-primary tabular-nums"
            )
            if caisse["par_mode"]:
                with ui.column().classes("w-full gap-1"):
                    for mode in caisse["par_mode"]:
                        with ui.row().classes("w-full items-center justify-between gap-2 text-xs flex-wrap"):
                            ui.label(f"{mode['libelle']} ({mode['nb']})").classes("text-slate-700")
                            ui.label(format_euros(mode["montant_centimes"])).classes("font-medium tabular-nums")
            else:
                ui.label("Aucun encaissement sur cette journée.").classes("text-xs text-ardoise")
            ui.separator()
            with ui.row().classes("w-full items-center justify-between gap-2 text-xs flex-wrap"):
                ui.label("Reste à encaisser (départs)").classes("text-ardoise")
                solde_dep = caisse["reste_a_encaisser_departs_centimes"]
                ui.label(format_euros(solde_dep)).classes(
                    f"font-semibold tabular-nums {'text-negative' if solde_dep > 0 else 'text-positive'}"
                )
            with ui.row().classes("w-full items-center justify-between gap-2 text-xs flex-wrap"):
                ui.label("Factures émises ce jour").classes("text-ardoise")
                ui.label(
                    f"{caisse['factures_emises_nb']} · {format_euros(caisse['factures_emises_centimes'])}"
                ).classes("font-medium text-slate-700 tabular-nums")


def _dialogue_decision_remboursement_dashboard(
    client_page,
    item: ResumeDemandeRemboursementDashboard,
    *,
    valider: bool,
    user_id: int | None,
    apres_decision: Callable[[], Awaitable[None]],
) -> None:
    demande = item.demande
    titre = "Valider et rembourser ?" if valider else "Refuser la demande de remboursement ?"
    marque_comm = "dashboard-commentaire-validation-remb" if valider else "dashboard-commentaire-refus-remb"
    marque_btn = "dashboard-btn-confirmer-valider-remb" if valider else "dashboard-btn-confirmer-refus-remb"
    libelle_comm = "Commentaire (optionnel)" if valider else "Motif du refus (optionnel)"
    libelle_btn = "Valider et rembourser" if valider else "Refuser"
    couleur = "positive" if valider else "negative"

    with (
        client_page.layout,
        ui.dialog().props("persistent") as dialogue,
        ui.card().classes("w-[30rem] max-w-[95vw] p-4 sm:p-5 gap-3"),
    ):
        ui.label(titre).classes("text-base font-semibold")
        ui.label(
            f"{item.client_nom or 'Client'} — {format_euros(demande.montant_centimes)} · {demande.motif}"
        ).classes("text-sm text-ardoise [overflow-wrap:anywhere]")
        champ_comm = ui.textarea(libelle_comm).props("outlined dense rows=2").classes("w-full").mark(marque_comm)
        erreur_lbl = ui.label("").classes("text-sm text-negative hidden [overflow-wrap:anywhere]")

        async def confirmer() -> None:
            erreur_lbl.classes(add="hidden")
            bouton.disable()
            fonction = valider_demande_remboursement if valider else refuser_demande_remboursement
            try:
                await run_io(
                    partial(
                        fonction,
                        demande.id,
                        commentaire=(champ_comm.value or "").strip() or None,
                        user_id=user_id,
                    )
                )
            except ErreurPaiement as erreur:
                erreur_lbl.set_text(str(erreur))
                erreur_lbl.classes(remove="hidden")
                bouton.enable()
                return
            dialogue.delete()
            ui.notify(
                "Remboursement validé et exécuté." if valider else "Demande de remboursement refusée.",
                type="positive",
            )
            await apres_decision()

        with ui.row().classes("w-full justify-end gap-2 flex-wrap"):
            ui.button("Annuler", on_click=dialogue.delete).props("flat")
            bouton = ui.button(libelle_btn, on_click=confirmer).props(f"color={couleur}").mark(marque_btn)
    dialogue.open()


def _section_paiements_dashboard(
    client_page,
    synthese: SynthesePaiementsDashboard,
    *,
    est_admin: bool,
    user_id: int | None,
    fuseau: ZoneInfo,
    apres_decision: Callable[[], Awaitable[None]],
) -> None:
    if est_admin and synthese.demandes_remboursement_en_attente:
        nb_dem = len(synthese.demandes_remboursement_en_attente)
        with (
            ui.card()
            .props("flat bordered")
            .classes("w-full max-w-full rounded-lg p-0 gap-0 min-w-0 overflow-hidden")
            .mark("carte-remboursements-a-valider")
        ):
            with ui.row().classes(
                "w-full items-center justify-between gap-2 px-3 sm:px-4 py-3 border-b border-slate-200 flex-wrap"
            ):
                ui.label("Remboursements à valider").classes("font-medium")
                ui.badge(str(nb_dem)).props("color=warning-soft text-color=warning").classes(
                    "px-2 py-0.5 font-semibold"
                )

            with ui.column().classes("w-full divide-y divide-slate-100"):
                for item in synthese.demandes_remboursement_en_attente:
                    dem = item.demande
                    with (
                        ui.column()
                        .classes("w-full px-3 sm:px-4 py-2.5 gap-1.5")
                        .mark(f"dashboard-demande-remb-{dem.id}")
                    ):
                        with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                            libelle_client = item.client_nom or f"Réservation #{dem.reservation_id}"
                            if item.reservation_uuid:
                                ui.link(libelle_client, f"/reservations/{item.reservation_uuid}").classes(
                                    "text-sm font-medium text-primary no-underline hover:underline"
                                )
                            else:
                                ui.label(libelle_client).classes("text-sm font-medium text-slate-900")
                            ui.label(f"-{format_euros(dem.montant_centimes)}").classes(
                                "text-sm font-semibold tabular-nums text-warning"
                            )
                        if item.lien_motif:
                            ui.label(item.lien_motif).classes("text-xs text-ardoise [overflow-wrap:anywhere]")
                        ui.label(dem.motif).classes("text-xs text-slate-700 [overflow-wrap:anywhere]")
                        meta = [date_heure(dem.propose_le.astimezone(fuseau))]
                        if dem.propose_par_nom:
                            meta.append(f"par {dem.propose_par_nom}")
                        ui.label(" · ".join(meta)).classes("text-[11px] text-ardoise")
                        with ui.row().classes("w-full items-center gap-2 flex-wrap pt-0.5"):
                            ui.button(
                                "Valider et rembourser",
                                icon="check",
                                on_click=lambda it=item: _dialogue_decision_remboursement_dashboard(
                                    client_page,
                                    it,
                                    valider=True,
                                    user_id=user_id,
                                    apres_decision=apres_decision,
                                ),
                            ).props("unelevated dense no-caps size=xs color=positive").mark(
                                f"dashboard-btn-valider-remb-{dem.id}"
                            )
                            ui.button(
                                "Refuser",
                                icon="close",
                                on_click=lambda it=item: _dialogue_decision_remboursement_dashboard(
                                    client_page,
                                    it,
                                    valider=False,
                                    user_id=user_id,
                                    apres_decision=apres_decision,
                                ),
                            ).props("outline dense no-caps size=xs color=negative").mark(
                                f"dashboard-btn-refuser-remb-{dem.id}"
                            )

    if not synthese.est_visible:
        return

    with (
        ui.card()
        .props("flat bordered")
        .classes("w-full max-w-full rounded-lg p-0 gap-0 min-w-0 overflow-hidden")
        .mark("carte-paiements-en-ligne")
    ):
        with ui.row().classes(
            "w-full items-center justify-between gap-2 px-3 sm:px-4 py-3 border-b border-slate-200 flex-wrap"
        ):
            ui.label("Paiements en ligne").classes("font-medium")
            if est_admin:
                ui.link("Configurer", CHEMIN_PAIEMENTS).classes(
                    "text-xs font-medium text-primary no-underline hover:underline"
                )
        with ui.column().classes("w-full p-3 sm:p-4 gap-2.5"):
            with ui.row().classes("w-full items-center justify-between gap-2 text-xs flex-wrap"):
                ui.label("Liens en attente").classes("text-slate-700")
                ui.label(
                    f"{synthese.nb_liens_en_attente} · {format_euros(synthese.montant_liens_en_attente_centimes)}"
                ).classes("font-semibold tabular-nums text-slate-900")
            with ui.row().classes("w-full items-center justify-between gap-2 text-xs flex-wrap"):
                ui.label("Cautions à capturer").classes("text-slate-700")
                ui.label(str(len(synthese.cautions_a_capturer))).classes("font-semibold tabular-nums text-slate-900")
            with ui.row().classes("w-full items-center justify-between gap-2 text-xs flex-wrap"):
                ui.label("Litiges ouverts").classes("text-slate-700")
                if synthese.nb_litiges_ouverts > 0:
                    badge(str(synthese.nb_litiges_ouverts), "negative")
                else:
                    ui.label("0").classes("font-semibold tabular-nums text-positive")

            if synthese.litiges_ouverts:
                ui.separator()
                ui.label("Litiges ouverts").classes("text-xs font-semibold text-negative")
                for litige in synthese.litiges_ouverts:
                    with ui.row().classes("w-full items-center justify-between gap-2 text-xs flex-wrap"):
                        nom = litige.client_nom or f"Réservation #{litige.reservation_id}"
                        if litige.reservation_uuid:
                            ui.link(nom, f"/reservations/{litige.reservation_uuid}").classes(
                                "text-primary font-medium no-underline hover:underline"
                            )
                        else:
                            ui.label(nom).classes("font-medium")
                        ui.label(format_euros(litige.montant_centimes)).classes(
                            "font-semibold text-negative tabular-nums"
                        )

            if synthese.cautions_a_capturer:
                ui.separator()
                ui.label("Cautions à capturer").classes("text-xs font-semibold text-slate-700")
                for caution in synthese.cautions_a_capturer:
                    with ui.column().classes("w-full gap-0.5"):
                        with ui.row().classes("w-full items-center justify-between gap-2 text-xs flex-wrap"):
                            nom = caution.client_nom or f"Réservation #{caution.reservation_id}"
                            if caution.reservation_uuid:
                                ui.link(nom, f"/reservations/{caution.reservation_uuid}").classes(
                                    "text-primary font-medium no-underline hover:underline"
                                )
                            else:
                                ui.label(nom).classes("font-medium")
                            ui.label(format_euros(caution.montant_centimes)).classes("font-semibold tabular-nums")
                        with ui.row().classes("w-full items-center gap-1.5 flex-wrap text-[11px] text-ardoise"):
                            if caution.capture_expire_le is not None:
                                ui.label(f"Avant le {date_heure(caution.capture_expire_le.astimezone(fuseau))}")
                            if caution.expire_bientot:
                                with ui.element("span").mark(f"badge-caution-urgente-{caution.lien_id}"):
                                    badge("Expire bientôt", "warning")

            if synthese.derniers_paiements:
                ui.separator()
                ui.label("Derniers paiements reçus").classes("text-xs font-semibold text-slate-700")
                for p in synthese.derniers_paiements:
                    with ui.row().classes("w-full items-center justify-between gap-2 text-xs flex-wrap"):
                        with ui.column().classes("gap-0 min-w-0 flex-1"):
                            nom = p.client_nom or f"Réservation #{p.reservation_id}"
                            if p.reservation_uuid:
                                ui.link(nom, f"/reservations/{p.reservation_uuid}").classes(
                                    "text-primary font-medium no-underline hover:underline truncate"
                                )
                            else:
                                ui.label(nom).classes("font-medium truncate")
                            if p.paye_le is not None:
                                ui.label(
                                    f"{date_heure(p.paye_le.astimezone(fuseau))} · {p.motif}"
                                ).classes("text-[11px] text-ardoise truncate")
                        ui.label(format_euros(p.montant_centimes)).classes("font-semibold text-positive tabular-nums")
