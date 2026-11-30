from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import date
from weakref import WeakKeyDictionary

from nicegui import Client, app, run, ui

from ma_receptionniste.auth import logout_user
from ma_receptionniste.pages.theme import date_longue
from ma_receptionniste.saisie import creer_reservation

RESERVATION_OUVERTE = "reservation_ouverte"
ACTIF_DETAIL = "detail"
CHEMIN_RESERVATIONS_INTERNET = "/reservations-internet"
CHEMIN_DEVIS_FACTURES = "/devis-factures"
CHEMIN_PARAMETRES = "/parametres"
CHEMIN_INFORMATIONS_HOTEL = "/parametres/informations-hotel"
CHEMIN_TAXE_SEJOUR = "/parametres/taxe-sejour"
CHEMIN_MODES_PAIEMENT = "/parametres/modes-paiement"
CHEMIN_GESTION_CHAMBRES = "/parametres/chambres"
NOM_ETABLISSEMENT = "Hôtel Panorama"

_Entree = tuple[str | None, str, str, str]

_MENUS_PAR_CLIENT: WeakKeyDictionary[Client, Callable[[], None]] = WeakKeyDictionary()


def _rafraichir_menu_courant() -> None:
    try:
        client = ui.context.client
    except RuntimeError:
        return
    rafraichir = _MENUS_PAR_CLIENT.get(client)
    if rafraichir is not None:
        rafraichir()


def ouvrir_reservation(reservation_id: int) -> None:
    app.storage.user[RESERVATION_OUVERTE] = reservation_id
    _rafraichir_menu_courant()


def fermer_reservation() -> None:
    app.storage.user.pop(RESERVATION_OUVERTE, None)
    _rafraichir_menu_courant()


def _entrees_principales() -> tuple[_Entree, ...]:
    ouverte = app.storage.user.get(RESERVATION_OUVERTE)
    return (
        ("/dashboard", "Dashboard", "dashboard", "/dashboard"),
        ("/", "Planning", "calendar_month", "/"),
        (
            f"/reservations/{ouverte}" if ouverte else None,
            "Détails Réservation",
            "description",
            ACTIF_DETAIL,
        ),
        (CHEMIN_DEVIS_FACTURES, "Devis/Facture", "receipt_long", CHEMIN_DEVIS_FACTURES),
    )


def _entrees_donnees() -> tuple[_Entree, ...]:
    return (
        ("/disponibilites", "Disponibilités", "event_available", "/disponibilites"),
        ("/reservations", "Réservations", "book_online", "/reservations"),
        ("/clients", "Clients", "people", "/clients"),
        (
            CHEMIN_RESERVATIONS_INTERNET,
            "Réservations Internet",
            "cloud_download",
            CHEMIN_RESERVATIONS_INTERNET,
        ),
    )


def _entrees_parametres() -> tuple[_Entree, ...]:
    return (
        ("/produits", "Produits", "inventory_2", "/produits"),
        (CHEMIN_INFORMATIONS_HOTEL, "Informations de l'hôtel", "apartment", CHEMIN_INFORMATIONS_HOTEL),
        (CHEMIN_TAXE_SEJOUR, "Taxe de séjour", "account_balance", CHEMIN_TAXE_SEJOUR),
        (CHEMIN_MODES_PAIEMENT, "Modes de paiements", "payments", CHEMIN_MODES_PAIEMENT),
        (CHEMIN_GESTION_CHAMBRES, "Gestions Chambre", "bed", CHEMIN_GESTION_CHAMBRES),
    )


@contextmanager
def page(actif: str, titre: str) -> Iterator[None]:
    """Cadre commun : menu latéral, barre de titre, puis le contenu de la page."""
    ui.page_title(f"{titre} · Ma Réceptionniste")
    ui.query("body").classes("bg-fond")
    _menu(actif)
    with ui.column().classes("w-full max-w-[1400px] mx-auto px-6 py-4 gap-4"):
        with ui.row().classes("w-full items-center justify-between no-wrap"):
            ui.label(titre).classes("text-xl font-semibold")
            with ui.row().classes("items-center gap-4 no-wrap"):
                ui.label(date_longue(date.today())).classes("text-sm text-ardoise first-letter:uppercase")
                ui.button("Nouvelle réservation", icon="add", on_click=nouvelle_reservation)
        yield


def badge(libelle: str, couleur: str) -> None:
    ui.badge(libelle).props(f"color={couleur}-soft text-color={couleur}").classes("px-2 py-1 font-medium")


def etat_vide(icone: str, phrase: str, action: str | None = None, cible: str | None = None) -> None:
    with ui.column().classes("w-full items-center gap-2 py-10 text-ardoise"):
        ui.icon(icone, size="2.5rem").classes("text-slate-300")
        ui.label(phrase).classes("text-sm")
        if action and cible:
            ui.link(action, cible).classes("text-sm text-primary font-medium no-underline hover:underline")


def _menu(actif: str) -> None:
    nom = app.storage.user.get("nom", "")

    def deconnexion() -> None:
        logout_user()
        ui.navigate.to("/login")

    with (
        ui.left_drawer(value=True, fixed=True, bordered=True)
        .props("width=272 behavior=desktop")
        .classes("bg-white p-0 column no-wrap")
    ):
        with ui.column().classes("gap-0 px-5 pt-5 pb-6"):
            ui.label(NOM_ETABLISSEMENT).classes("text-lg font-semibold text-primary leading-tight")
            ui.label("Ma Réceptionniste").classes("text-xs text-ardoise tracking-wide")
        conteneur_entrees = ui.column().classes("w-full gap-1 px-3 min-h-0 overflow-y-auto")

        def remplir_entrees() -> None:
            if conteneur_entrees.is_deleted:
                return
            conteneur_entrees.clear()
            with conteneur_entrees:
                for cible, libelle, icone, cle in _entrees_principales():
                    _entree_menu(cible, libelle, icone, courant=cle == actif)
                _groupe("Données", "folder", _entrees_donnees(), actif, ecart=True)
                _groupe("Paramètres", "settings", _entrees_parametres(), actif)

        remplir_entrees()
        _MENUS_PAR_CLIENT[ui.context.client] = remplir_entrees
        ui.space()
        with ui.row().classes("w-full items-center gap-2 px-4 py-3 border-t border-slate-200 no-wrap"):
            ui.avatar(_initiales(nom), color="primary-soft", text_color="primary", size="2rem").classes("text-xs")
            ui.label(nom).classes("text-sm truncate flex-1")
            ui.button(icon="logout", on_click=deconnexion).props("flat round dense color=ardoise").tooltip(
                "Se déconnecter"
            )


def _groupe(libelle: str, icone: str, entrees: tuple[_Entree, ...], actif: str, *, ecart: bool = False) -> None:
    classes = "w-full menu-groupe"
    if ecart:
        classes += " mt-3"
    if any(cle == actif for _, _, _, cle in entrees):
        classes += " menu-groupe-actif"
    with ui.expansion(libelle, icon=icone, value=False).classes(classes).props("dense expand-icon=expand_more"):
        with ui.column().classes("w-full gap-0.5 pb-1"):
            for cible, nom, icone_entree, cle in entrees:
                _entree_menu(cible, nom, icone_entree, courant=cle == actif, sous_menu=True)


def _entree_menu(cible: str | None, libelle: str, icone: str, *, courant: bool, sous_menu: bool = False) -> None:
    if cible is None:
        style = "text-slate-300 cursor-default"
    elif courant:
        style = "bg-primary-soft text-primary font-semibold"
    else:
        style = "text-slate-600 hover:bg-slate-100 hover:text-slate-900"
    retrait = "pl-8 pr-3" if sous_menu else "px-3"
    classes = f"w-full flex items-center gap-3 rounded-md {retrait} py-2 text-sm no-underline transition-colors {style}"
    conteneur = ui.element("div").classes(classes) if cible is None else ui.link(target=cible).classes(classes)
    with conteneur:
        ui.element("div").classes("w-[3px] h-4 -ml-3 rounded-r " + ("bg-primary" if courant else ""))
        ui.icon(icone, size="1.25rem")
        ui.label(libelle)


async def nouvelle_reservation() -> None:
    await ouvrir_nouvelle_reservation()


async def ouvrir_nouvelle_reservation(client_id: int | None = None) -> None:
    reservation_id = await run.io_bound(creer_reservation, client_id)
    ui.navigate.to(f"/reservations/{reservation_id}")


def _initiales(nom: str) -> str:
    return "".join(mot[0] for mot in nom.split()[:2]).upper() or "?"
