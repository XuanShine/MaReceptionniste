import unicodedata

from nicegui import ui

from ma_receptionniste.consultations import STATUT_SEJOUR, ResumeJour, charger_resume, lister_reservations_du_jour
from ma_receptionniste.pages.layout import etat_vide, page
from ma_receptionniste.pages.theme import date_courte
from ma_receptionniste.tenant import run_io

COLONNES = [
    {"name": "client", "label": "Client", "field": "client", "align": "left", "sortable": True},
    {"name": "canal", "label": "Canal", "field": "canal", "align": "left", "sortable": True},
    {"name": "chambres", "label": "Chambres", "field": "chambres", "align": "left", "sortable": True},
    {"name": "arrivee", "label": "Arrivée", "field": "arrivee", "align": "left", "sortable": True},
    {"name": "depart", "label": "Départ", "field": "depart", "align": "left", "sortable": True},
    {"name": "mouvement", "label": "Aujourd'hui", "field": "mouvement", "align": "left", "sortable": True},
    {"name": "statut", "label": "Statut", "field": "statut", "align": "left", "sortable": True},
]
BADGE_STATUT = """
<q-td :props="props">
  <q-badge :color="props.row.couleur + '-soft'" :text-color="props.row.couleur" :label="props.value"
           class="px-2 py-1 font-medium" />
</q-td>
"""


def _donnees() -> tuple[ResumeJour, list[dict]]:
    return charger_resume(), lister_reservations_du_jour()


def _ligne_tableau(reservation: dict) -> dict:
    statut = STATUT_SEJOUR[reservation["statut"]]
    return {
        "id": reservation["id"],
        "uuid": reservation["uuid"],
        "client": reservation["client"],
        "canal": reservation["partenaire"] or "—",
        "chambres": reservation["chambres"] or "—",
        "arrivee": reservation["date_debut"].isoformat(),
        "depart": reservation["date_fin"].isoformat(),
        "arrivee_affichee": date_courte(reservation["date_debut"]),
        "depart_affiche": date_courte(reservation["date_fin"]),
        "mouvement": reservation["mouvement"],
        "statut": statut.libelle,
        "couleur": statut.couleur,
    }


def _normaliser_recherche(texte: str) -> str:
    return "".join(
        caractere
        for caractere in unicodedata.normalize("NFD", texte.casefold())
        if not unicodedata.combining(caractere)
    )


@ui.page("/dashboard")
async def dashboard() -> None:
    with page("/dashboard", "Dashboard"):
        resume, reservations = await run_io(_donnees)
        _indicateurs(resume)
        _reservations(reservations)


def _indicateurs(resume: ResumeJour) -> None:
    cartes = (
        ("Arrivées", resume.arrivees, "login", "primary"),
        ("Départs", resume.departs, "logout", "accent"),
        ("En cours", resume.en_maison, "hotel", "secondary"),
        ("Chambres non prêtes", resume.chambres_non_pretes, "cleaning_services", "warning"),
    )
    with ui.grid(columns=4).classes("w-full gap-3"):
        for libelle, valeur, icone, couleur in cartes:
            with ui.card().props("flat bordered").classes("flex-row items-center gap-3 px-4 py-3 rounded-lg"):
                with ui.element("div").classes(f"rounded-lg p-2 bg-{couleur}-soft text-{couleur} flex"):
                    ui.icon(icone, size="1.25rem")
                with ui.column().classes("gap-0"):
                    ui.label(str(valeur)).classes("text-2xl font-semibold leading-none tabular-nums")
                    ui.label(libelle).classes("text-xs text-ardoise mt-1")


def _reservations(lignes: list[dict]) -> None:
    with ui.card().props("flat bordered").classes("w-full rounded-lg p-0 gap-0"):
        with ui.row().classes("w-full items-center justify-between px-4 py-3 border-b border-slate-200"):
            ui.label("Réservations du jour").classes("font-medium")
            ui.label(f"{len(lignes)} réservation{'s' if len(lignes) > 1 else ''}").classes("text-sm text-ardoise")
        if not lignes:
            etat_vide("book_online", "Aucune réservation aujourd'hui.")
            return
        recherche = (
            ui.input(placeholder="Rechercher une réservation").props("outlined dense clearable").classes("mx-4 my-3")
        )
        lignes_tableau = [_ligne_tableau(ligne) for ligne in lignes]
        tableau = (
            ui.table(columns=COLONNES, rows=lignes_tableau, row_key="id", pagination=50)
            .props("dense flat")
            .classes("w-full [&_tbody_tr]:cursor-pointer")
        )

        def filtrer() -> None:
            terme = _normaliser_recherche(recherche.value or "")
            champs = ("client", "canal", "chambres", "arrivee_affichee", "depart_affiche", "mouvement", "statut")
            tableau.rows = [
                ligne
                for ligne in lignes_tableau
                if any(terme in _normaliser_recherche(ligne[champ]) for champ in champs)
            ]

        recherche.on_value_change(filtrer)
        tableau.add_slot("body-cell-arrivee", '<q-td :props="props">{{ props.row.arrivee_affichee }}</q-td>')
        tableau.add_slot("body-cell-depart", '<q-td :props="props">{{ props.row.depart_affiche }}</q-td>')
        tableau.add_slot("body-cell-statut", BADGE_STATUT)
        tableau.on("rowClick", lambda evenement: ui.navigate.to(f"/reservations/{evenement.args[1]['uuid']}"))
