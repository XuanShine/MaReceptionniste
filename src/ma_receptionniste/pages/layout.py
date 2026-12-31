from collections.abc import Callable, Iterator
from contextlib import contextmanager
from weakref import WeakKeyDictionary
from zoneinfo import ZoneInfo

from nicegui import Client, app, ui

from ma_receptionniste.auth import (
    CHEMIN_ADMIN_HOTELS,
    CHEMIN_CHOIX_HOTEL,
    current_user,
    est_admin_hotel_courant,
    est_super_admin_courant,
    hotel_courant_info,
    hotels_actifs_utilisateur,
)
from ma_receptionniste.chiffrement import est_staging
from ma_receptionniste.consultations import uuid_reservation
from ma_receptionniste.facturation import aujourd_hui_hotel
from ma_receptionniste.models import LiaisonWubook
from ma_receptionniste.pages.composants.logo import logo_marque
from ma_receptionniste.pages.composants.notifications_paiement import ControleurNotificationsPaiement
from ma_receptionniste.pages.composants.releve import Releve
from ma_receptionniste.pages.composants.reservations_internet import VoyantReservationsInternet
from ma_receptionniste.pages.composants.whatsapp_outils import pastille_non_lus
from ma_receptionniste.pages.theme import date_longue
from ma_receptionniste.reinitialisation_mdp import ResultatEmissionReinitialisation
from ma_receptionniste.saisie import creer_reservation
from ma_receptionniste.tenant import run_io
from ma_receptionniste.version import VERSION

RESERVATION_OUVERTE = "reservation_ouverte"
ACTIF_DETAIL = "detail"
CHEMIN_NOUVELLE_RESERVATION = "/nouvelle-reservation"
CHEMIN_EVENEMENTS = "/evenements"
CHEMIN_RESERVATIONS_INTERNET = "/reservations-internet"
CHEMIN_DEVIS_FACTURES = "/devis-factures"
CHEMIN_RECETTES = "/recettes"
CHEMIN_TARIFS = "/tarifs"
CHEMIN_ANALYSE_PILOTAGE = "/analyse/pilotage"
CHEMIN_ANALYSE_PREVISIONS = "/analyse/previsions"
CHEMIN_ANALYSE_STATISTIQUES = "/analyse/statistiques"
CHEMIN_ANALYSE_TRESORERIE = "/analyse/tresorerie"
CHEMIN_ANALYSE_VEILLE = "/analyse/veille-tarifaire"
CHEMIN_PARAMETRES = "/parametres"
CHEMIN_INFORMATIONS_HOTEL = "/parametres/informations-hotel"
CHEMIN_FACTURATION = "/parametres/facturation"
CHEMIN_TAXE_SEJOUR = "/parametres/taxe-sejour"
CHEMIN_MODES_PAIEMENT = "/parametres/modes-paiement"
CHEMIN_GESTION_CHAMBRES = "/parametres/chambres"
CHEMIN_PLANS_TARIFAIRES = "/parametres/plans-tarifaires"
CHEMIN_RESTRICTIONS = "/parametres/restrictions"
CHEMIN_REGLAGES_PLANNING = "/parametres/planning"
CHEMIN_ETIQUETTES = "/parametres/etiquettes"
CHEMIN_ABONNEMENT = "/abonnement"
CHEMIN_UTILISATEURS = "/parametres/utilisateurs"
CHEMIN_EMAIL = "/parametres/email"
CHEMIN_PAIEMENTS = "/parametres/paiements"
CHEMIN_WHATSAPP = "/whatsapp"
CHEMIN_WHATSAPP_ADMIN = "/parametres/whatsapp"
CHEMIN_API = "/parametres/api"
_CLE_MENU = "menu_etat"
_CLE_LARGEUR_MENU = "menu_largeur"
_ETAT_OUVERT = "ouvert"
_ETAT_REDUIT = "reduit"
_ETAT_CACHE = "cache"
_ETATS_MENU = (_ETAT_OUVERT, _ETAT_REDUIT, _ETAT_CACHE)
_LARGEUR_MENU = 272
_LARGEUR_MENU_REDUIT = 72

_Entree = tuple[str | None, str, str, str]
_CommandeAffichage = tuple[ui.button, ui.tooltip]

_MENUS_PAR_CLIENT: WeakKeyDictionary[Client, Callable[[], None]] = WeakKeyDictionary()
_AFFICHAGE_PAR_CLIENT: WeakKeyDictionary[Client, _CommandeAffichage] = WeakKeyDictionary()


def _rafraichir_menu_courant() -> None:
    try:
        client = ui.context.client
    except RuntimeError:
        return
    rafraichir = _MENUS_PAR_CLIENT.get(client)
    if rafraichir is not None:
        rafraichir()


def _etat_menu() -> str:
    etat = app.storage.user.get(_CLE_MENU, _ETAT_OUVERT)
    return etat if etat in _ETATS_MENU else _ETAT_OUVERT


def _largeur_menu() -> str:
    largeur = app.storage.user.get(_CLE_LARGEUR_MENU, _ETAT_OUVERT)
    return largeur if largeur in (_ETAT_OUVERT, _ETAT_REDUIT) else _ETAT_OUVERT


def _definir_etat_menu(etat: str) -> None:
    app.storage.user[_CLE_MENU] = etat
    if etat != _ETAT_CACHE:
        app.storage.user[_CLE_LARGEUR_MENU] = etat


def _menu_cache() -> bool:
    return _etat_menu() == _ETAT_CACHE


def _menu_reduit() -> bool:
    return _etat_menu() == _ETAT_REDUIT


def _basculer_affichage_menu() -> None:
    if _menu_cache():
        _definir_etat_menu(_largeur_menu())
    else:
        app.storage.user[_CLE_MENU] = _ETAT_CACHE
    _rafraichir_menu_courant()


def _basculer_reduction_menu() -> None:
    if _menu_cache():
        return
    _definir_etat_menu(_ETAT_OUVERT if _menu_reduit() else _ETAT_REDUIT)
    _rafraichir_menu_courant()


def _texte_affichage(cache: bool) -> str:
    return "Afficher le menu" if cache else "Masquer le menu"


def _texte_reduction(reduit: bool) -> str:
    return "Agrandir le menu" if reduit else "Réduire le menu"


def _infobulle(cible: ui.element, texte: str) -> ui.tooltip:
    info = ui.tooltip(texte)
    info.props["target"] = f"#{cible.html_id}"
    return info


def _ajuster_affichage_menu() -> None:
    try:
        client = ui.context.client
    except RuntimeError:
        return
    commande = _AFFICHAGE_PAR_CLIENT.get(client)
    if commande is None:
        return
    bouton, info = commande
    if bouton.is_deleted:
        return
    cache = _menu_cache()
    texte = _texte_affichage(cache)
    bouton.set_icon("menu" if cache else "menu_open")
    bouton.props["aria-label"] = texte
    info.set_text(texte)


def commande_affichage_menu() -> None:
    cache = _menu_cache()
    texte = _texte_affichage(cache)
    bouton = (
        ui.button(icon="menu" if cache else "menu_open", on_click=_basculer_affichage_menu)
        .props("flat round dense color=ardoise")
        .mark("afficher-menu")
    )
    bouton.props["aria-label"] = texte
    _AFFICHAGE_PAR_CLIENT[ui.context.client] = (bouton, _infobulle(bouton, texte))


def ouvrir_reservation(reservation_uuid: str | int) -> None:
    valeur = reservation_uuid if isinstance(reservation_uuid, str) else uuid_reservation(reservation_uuid)
    if valeur is not None:
        app.storage.user[RESERVATION_OUVERTE] = valeur
    _rafraichir_menu_courant()


def fermer_reservation() -> None:
    app.storage.user.pop(RESERVATION_OUVERTE, None)
    _rafraichir_menu_courant()


def _entrees_principales() -> tuple[_Entree, ...]:
    ouverte = app.storage.user.get(RESERVATION_OUVERTE)
    return (
        ("/dashboard", "Dashboard", "dashboard", "/dashboard"),
        ("/", "Planning", "calendar_month", "/"),
        (CHEMIN_EVENEMENTS, "Événement", "event_note", CHEMIN_EVENEMENTS),
        (
            f"/reservations/{ouverte}" if ouverte else None,
            "Détails Réservation",
            "description",
            ACTIF_DETAIL,
        ),
        (CHEMIN_DEVIS_FACTURES, "Devis/Facture", "receipt_long", CHEMIN_DEVIS_FACTURES),
        (
            CHEMIN_RESERVATIONS_INTERNET,
            "Réservations Internet",
            "cloud_download",
            CHEMIN_RESERVATIONS_INTERNET,
        ),
        (CHEMIN_WHATSAPP, "WhatsApp", "chat", CHEMIN_WHATSAPP),
    )


def _entrees_analyse() -> tuple[_Entree, ...]:
    return (
        (CHEMIN_ANALYSE_PILOTAGE, "Pilotage", "insights", CHEMIN_ANALYSE_PILOTAGE),
        (CHEMIN_ANALYSE_PREVISIONS, "Prévisions & Pick-up", "trending_up", CHEMIN_ANALYSE_PREVISIONS),
        (CHEMIN_ANALYSE_STATISTIQUES, "Statistiques", "bar_chart", CHEMIN_ANALYSE_STATISTIQUES),
        (CHEMIN_RECETTES, "Recettes", "euro", CHEMIN_RECETTES),
        (CHEMIN_ANALYSE_TRESORERIE, "Trésorerie & Audit", "account_balance_wallet", CHEMIN_ANALYSE_TRESORERIE),
        (CHEMIN_ANALYSE_VEILLE, "Veille tarifaire", "radar", CHEMIN_ANALYSE_VEILLE),
    )


def _entrees_donnees() -> tuple[_Entree, ...]:
    return (
        ("/disponibilites", "Disponibilités", "event_available", "/disponibilites"),
        (CHEMIN_TARIFS, "Tarifs", "sell", CHEMIN_TARIFS),
        ("/reservations", "Réservations", "book_online", "/reservations"),
        ("/clients", "Clients", "people", "/clients"),
    )


def _entrees_parametres() -> tuple[_Entree, ...]:
    return (
        ("/produits", "Produits", "inventory_2", "/produits"),
        (CHEMIN_INFORMATIONS_HOTEL, "Informations de l'hôtel", "apartment", CHEMIN_INFORMATIONS_HOTEL),
        (CHEMIN_FACTURATION, "Facturation", "receipt_long", CHEMIN_FACTURATION),
        (CHEMIN_TAXE_SEJOUR, "Taxe de séjour", "account_balance", CHEMIN_TAXE_SEJOUR),
        (CHEMIN_MODES_PAIEMENT, "Modes de paiement", "payments", CHEMIN_MODES_PAIEMENT),
        (CHEMIN_GESTION_CHAMBRES, "Gestion des chambres", "bed", CHEMIN_GESTION_CHAMBRES),
        (CHEMIN_PLANS_TARIFAIRES, "Plans tarifaires", "price_change", CHEMIN_PLANS_TARIFAIRES),
        (CHEMIN_RESTRICTIONS, "Restrictions", "event_busy", CHEMIN_RESTRICTIONS),
        (CHEMIN_REGLAGES_PLANNING, "Réglages Planning", "calendar_month", CHEMIN_REGLAGES_PLANNING),
        (CHEMIN_ETIQUETTES, "Étiquettes", "label", CHEMIN_ETIQUETTES),
    )


@contextmanager
def page(
    actif: str,
    titre: str,
    *,
    afficher_entete: bool = True,
    pleine_largeur: bool = False,
    menu_masquable: bool | None = None,
    responsive: bool = False,
) -> Iterator[None]:
    """Cadre commun : menu latéral, barre de titre, puis le contenu de la page."""
    ui.page_title(f"{prefixe_titre_staging()}{titre} · Ma Réceptionniste")
    ui.query("body").classes("bg-fond")
    if pleine_largeur:
        ui.query(".nicegui-content").classes("p-0")
    if responsive:
        ui.query(".nicegui-content").classes("page-responsive")
    releve = Releve(ui.context.client.request.state.session_reception)
    peut_masquer_menu = afficher_entete if menu_masquable is None else menu_masquable
    _menu(actif, releve, toujours_visible=not peut_masquer_menu)
    classes_conteneur = "w-full px-2 py-2 gap-2" if pleine_largeur else "w-full max-w-[1400px] mx-auto px-6 py-4 gap-4"
    if responsive:
        classes_conteneur += " min-w-0"
    with ui.column().classes(classes_conteneur):
        if afficher_entete:
            with ui.row().classes("w-full items-center justify-between no-wrap"):
                with ui.row().classes("items-center gap-2 no-wrap min-w-0"):
                    commande_affichage_menu()
                    ui.label(titre).classes("text-xl font-semibold")
                with ui.row().classes("items-center gap-4 no-wrap"):
                    ui.label(date_longue(aujourd_hui_hotel())).classes("text-sm text-ardoise first-letter:uppercase")
                    ui.button("Nouvelle réservation", icon="add", on_click=nouvelle_reservation)
        yield


def badge(libelle: str, couleur: str) -> None:
    ui.badge(libelle).props(f"color={couleur}-soft text-color={couleur}").classes("px-2 py-1 font-medium")


def prefixe_titre_staging() -> str:
    return "[TEST] " if est_staging() else ""


def bandeau_staging() -> None:
    if not est_staging():
        return
    with (
        ui.row()
        .classes(
            "w-full items-center justify-center gap-2 px-3 py-1.5 rounded-lg flex-wrap "
            "bg-warning-soft text-warning border border-amber-300"
        )
        .mark("bandeau-staging")
    ):
        ui.icon("science", size="1rem")
        ui.label("ENVIRONNEMENT DE TEST — Channel Manager désactivé").classes(
            "text-xs font-semibold tracking-wide text-center [overflow-wrap:anywhere]"
        )


def etat_vide(icone: str, phrase: str, action: str | None = None, cible: str | None = None) -> None:
    with ui.column().classes("w-full items-center gap-2 py-10 px-4 text-center text-ardoise"):
        ui.icon(icone, size="2.5rem").classes("text-slate-300")
        ui.label(phrase).classes("text-sm")
        if action and cible:
            ui.link(action, cible).classes("text-sm text-primary font-medium no-underline hover:underline")


def _menu(actif: str, releve: Releve, *, toujours_visible: bool = False) -> None:
    nom = app.storage.user.get("nom", "")
    nom_etablissement = (app.storage.user.get("hotel_nom") or "").strip()
    requete = getattr(ui.context.client, "request", None)
    ctx = getattr(requete.state, "auth_context", None) if requete is not None else None
    if not nom_etablissement:
        if ctx is not None and ctx.hotel is not None:
            nom_etablissement = ctx.hotel.nom
        else:
            hotel_info = hotel_courant_info()
            nom_etablissement = hotel_info.nom if hotel_info is not None else "Ma Réceptionniste"
    if ctx is not None:
        nb_hotels = ctx.nb_hotels_actifs
        super_admin = bool(ctx.user.est_super_admin)
        admin_hotel = ctx.est_admin_hotel
        menu_abonnement = ctx.menu_abonnement
    else:
        utilisateur = current_user()
        nb_hotels = len(hotels_actifs_utilisateur(utilisateur.id)) if utilisateur is not None and utilisateur.id else 0
        super_admin = est_super_admin_courant()
        admin_hotel = est_admin_hotel_courant()
        hotel_courant = hotel_courant_info()
        menu_abonnement = False
        if (
            admin_hotel
            and hotel_courant is not None
            and not hotel_courant.est_template
            and hotel_courant.id is not None
        ):
            if hotel_courant.wubook_liaison == LiaisonWubook.aucune:
                menu_abonnement = True
            else:
                from ma_receptionniste.abonnements import a_un_abonnement

                menu_abonnement = a_un_abonnement(hotel_courant.id)
    if toujours_visible and _menu_cache():
        _definir_etat_menu(_largeur_menu())

    hotel_tz_brut = (
        ctx.hotel.timezone
        if ctx is not None and ctx.hotel is not None
        else (hotel_courant_info().timezone if hotel_courant_info() is not None else "Europe/Paris")
    )
    try:
        fuseau_notifs = ZoneInfo(hotel_tz_brut or "Europe/Paris")
    except Exception:
        fuseau_notifs = ZoneInfo("Europe/Paris")
    ctrl_notifs = ControleurNotificationsPaiement(
        hotel_id=releve.etat_montage.hotel_id,
        user_id=releve.etat_montage.user_id,
        est_admin=admin_hotel,
        fuseau=fuseau_notifs,
    )
    voyant_internet = (
        VoyantReservationsInternet(releve.etat_montage.hotel_id)
        if releve.etat_montage.hotel_id is not None
        else None
    )

    reduit = _menu_reduit()
    tiroir = (
        ui.left_drawer(value=not _menu_cache(), fixed=True, bordered=True)
        .props(f"width={_LARGEUR_MENU} mini-width={_LARGEUR_MENU_REDUIT} behavior=desktop")
        .classes("bg-white p-0 column no-wrap")
    )
    if reduit:
        tiroir.props.set_bool("mini", True)
        tiroir.classes(add="menu-reduit overflow-x-hidden")
    with tiroir:
        bandeau_menu: ui.row | None = None
        libelle_bandeau_menu: ui.label | None = None
        if est_staging():
            with (
                ui.row()
                .classes(
                    "w-full items-center justify-center gap-1.5 px-3 py-1.5 "
                    "bg-warning-soft text-warning border-b border-amber-200 no-wrap"
                )
                .mark("bandeau-staging-menu")
            ) as bandeau_menu:
                ui.icon("science", size="1rem")
                libelle_bandeau_menu = ui.label("ENVIRONNEMENT DE TEST").classes(
                    "text-xs font-bold tracking-wide truncate"
                )
                _infobulle(bandeau_menu, "Environnement de test — envoi Channel Manager désactivé")
        with ui.row().classes("w-full items-center no-wrap gap-2 justify-between px-3 pt-4 pb-3") as en_tete:
            with ui.row().classes("items-center no-wrap gap-2.5 min-w-0"):
                logo_marque(34).mark("logo-menu")
                marque = ui.column().classes("gap-0 min-w-0").mark("marque-menu")
                with marque:
                    ui.label(nom_etablissement).classes("text-lg font-semibold text-primary leading-tight truncate")
                    ui.label("Ma Réceptionniste").classes("text-xs text-ardoise tracking-wide")
                    ui.label(f"v{VERSION}").classes("text-xs text-ardoise").mark("version-application")
            texte_reduction = _texte_reduction(reduit)
            bouton_reduire = (
                ui.button(
                    icon="keyboard_double_arrow_right" if reduit else "keyboard_double_arrow_left",
                    on_click=_basculer_reduction_menu,
                )
                .props("flat round dense color=ardoise")
                .mark("reduire-menu")
            )
            bouton_reduire.props["aria-label"] = texte_reduction
            info_reduire = _infobulle(bouton_reduire, texte_reduction)
        # Une seule zone défile : sinon les entrées du bas, plus nombreuses, masquent celles du haut.
        # « contents » : l'entrée allumée reste collée dans toute la zone, pas seulement parmi les entrées du haut.
        with ui.column().classes("w-full flex-1 min-h-0 gap-1 px-3 no-wrap overflow-y-auto") as defilement:
            defilement.mark("menu-defilement")
            conteneur_entrees = ui.element("div").classes("contents")
            ui.space()
            barre_bas = ui.column().classes("w-full gap-1 py-2 shrink-0").mark("menu-bas")
        pied = ui.row().classes("w-full items-center gap-2 px-4 py-3 border-t border-slate-200 no-wrap")

        def remplir_bas() -> None:
            if barre_bas.is_deleted:
                return
            est_reduit = _menu_reduit()
            barre_bas.set_visibility(admin_hotel or nb_hotels > 1 or super_admin)
            barre_bas.clear()
            with barre_bas:
                if est_reduit:
                    _separateur_menu()
                if nb_hotels > 1:
                    _entree_menu(
                        CHEMIN_CHOIX_HOTEL,
                        "Changer d'hôtel",
                        "swap_horiz",
                        courant=actif == CHEMIN_CHOIX_HOTEL,
                        reduit=est_reduit,
                    )
                if super_admin:
                    _entree_menu(
                        CHEMIN_ADMIN_HOTELS,
                        "Plateforme (Admin)",
                        "admin_panel_settings",
                        courant=actif == CHEMIN_ADMIN_HOTELS,
                        reduit=est_reduit,
                    )
                if admin_hotel:
                    if est_reduit:
                        for cible, libelle, icone, cle in _entrees_analyse():
                            _entree_menu(cible, libelle, icone, courant=cle == actif, reduit=True)
                    else:
                        _groupe("Analyse", "analytics", _entrees_analyse(), actif)
                    if menu_abonnement:
                        _entree_menu(
                            CHEMIN_ABONNEMENT,
                            "Abonnement",
                            "workspace_premium",
                            courant=actif == CHEMIN_ABONNEMENT,
                            reduit=est_reduit,
                        )
                    _entree_menu(
                        CHEMIN_UTILISATEURS,
                        "Utilisateurs",
                        "manage_accounts",
                        courant=actif == CHEMIN_UTILISATEURS,
                        reduit=est_reduit,
                    )
                    _entree_menu(
                        CHEMIN_EMAIL,
                        "Compte e-mail",
                        "mail",
                        courant=actif == CHEMIN_EMAIL,
                        reduit=est_reduit,
                    )
                    _entree_menu(
                        CHEMIN_PAIEMENTS,
                        "Paiements en ligne",
                        "credit_card",
                        courant=actif == CHEMIN_PAIEMENTS,
                        reduit=est_reduit,
                    )
                    _entree_menu(
                        CHEMIN_WHATSAPP_ADMIN,
                        "WhatsApp",
                        "forum",
                        courant=actif == CHEMIN_WHATSAPP_ADMIN,
                        reduit=est_reduit,
                    )
                    _entree_menu(
                        CHEMIN_API,
                        "API",
                        "api",
                        courant=actif == CHEMIN_API,
                        reduit=est_reduit,
                    )

        def remplir_entrees() -> None:
            if conteneur_entrees.is_deleted:
                return
            est_reduit = _menu_reduit()
            defilement.classes(add="px-1" if est_reduit else "px-3", remove="px-3" if est_reduit else "px-1")
            conteneur_entrees.clear()
            with conteneur_entrees:
                for cible, libelle, icone, cle in _entrees_principales():
                    _entree_menu(
                        cible,
                        libelle,
                        icone,
                        courant=cle == actif,
                        reduit=est_reduit,
                        hotel_id=releve.etat_montage.hotel_id,
                        voyant=voyant_internet if cible == CHEMIN_RESERVATIONS_INTERNET else None,
                    )
                if est_reduit:
                    _separateur_menu()
                    for cible, libelle, icone, cle in _entrees_donnees():
                        _entree_menu(cible, libelle, icone, courant=cle == actif, reduit=True)
                    _separateur_menu()
                    for cible, libelle, icone, cle in _entrees_parametres():
                        _entree_menu(cible, libelle, icone, courant=cle == actif, reduit=True)
                else:
                    _groupe("Données", "folder", _entrees_donnees(), actif, ecart=True)
                    _groupe("Paramètres", "settings", _entrees_parametres(), actif)

        def remplir_pied() -> None:
            if pied.is_deleted:
                return
            est_reduit = _menu_reduit()
            if est_reduit:
                pied.classes(add="column px-1", remove="row no-wrap px-4")
            else:
                pied.classes(add="row no-wrap px-4", remove="column px-1")
            pied.clear()
            with pied:
                avatar = ui.avatar(_initiales(nom), color="primary-soft", text_color="primary", size="2rem").classes(
                    "text-xs"
                )
                if est_reduit and nom:
                    avatar.tooltip(nom)
                if not est_reduit:
                    ui.label(nom).classes("text-sm truncate flex-1").mark("utilisateur-actif")
                ctrl_notifs.monter_bouton(reduit=est_reduit)
                changer = (
                    ui.button(icon="switch_account", on_click=releve.ouvrir)
                    .props("flat round dense color=ardoise")
                    .mark("changer-utilisateur")
                )
                changer.props["aria-label"] = "Changer d’utilisateur"
                changer.tooltip("Changer d’utilisateur")
                ui.button(icon="logout", on_click=releve.deconnecter).props("flat round dense color=ardoise").tooltip(
                    "Se déconnecter"
                )

        def appliquer() -> None:
            if tiroir.is_deleted:
                return
            est_reduit = _menu_reduit()
            tiroir.set_value(not _menu_cache())
            tiroir.props.set_bool("mini", est_reduit)
            if est_reduit:
                tiroir.classes(add="menu-reduit overflow-x-hidden")
                en_tete.classes(
                    add="column items-center gap-1.5 px-1 pt-3 pb-2",
                    remove="row no-wrap justify-between gap-2 px-3 pt-4 pb-3",
                )
            else:
                tiroir.classes(remove="menu-reduit overflow-x-hidden")
                en_tete.classes(
                    add="row no-wrap justify-between gap-2 px-3 pt-4 pb-3",
                    remove="column items-center gap-1.5 px-1 pt-3 pb-2",
                )
            marque.set_visibility(not est_reduit)
            if bandeau_menu is not None and libelle_bandeau_menu is not None:
                libelle_bandeau_menu.set_visibility(not est_reduit)
                bandeau_menu.classes(add="px-1" if est_reduit else "px-3", remove="px-3" if est_reduit else "px-1")
            texte = _texte_reduction(est_reduit)
            bouton_reduire.set_icon("keyboard_double_arrow_right" if est_reduit else "keyboard_double_arrow_left")
            bouton_reduire.props["aria-label"] = texte
            info_reduire.set_text(texte)
            remplir_entrees()
            remplir_bas()
            remplir_pied()
            _ajuster_affichage_menu()

        appliquer()
        _MENUS_PAR_CLIENT[ui.context.client] = appliquer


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


def _separateur_menu() -> None:
    ui.element("div").classes("w-8 h-px shrink-0 bg-slate-200 mx-auto my-2")


def _entree_menu(
    cible: str | None,
    libelle: str,
    icone: str,
    *,
    courant: bool,
    sous_menu: bool = False,
    reduit: bool = False,
    hotel_id: int | None = None,
    voyant: VoyantReservationsInternet | None = None,
) -> None:
    if cible is None:
        style = "text-slate-300 cursor-default"
    elif courant:
        style = "bg-primary-soft text-primary font-semibold"
    else:
        style = "text-slate-600 hover:bg-slate-100 hover:text-slate-900"
    if reduit:
        classes = (
            "menu-entree w-full flex items-center justify-center rounded-md px-0 py-2"
            f" text-sm no-underline transition-colors {style}"
        )
    else:
        retrait = "pl-8 pr-3" if sous_menu else "px-3"
        classes = (
            f"menu-entree w-full flex items-center gap-3 rounded-md {retrait} py-2"
            f" text-sm no-underline transition-colors {style}"
        )
    conteneur = ui.element("div").classes(classes) if cible is None else ui.link(target=cible).classes(classes)
    with conteneur:
        if not reduit:
            ui.element("div").classes("w-[3px] h-4 -ml-3 rounded-r " + ("bg-primary" if courant else ""))
        ui.icon(icone, size="1.25rem")
        if not reduit:
            ui.label(libelle)
        if voyant is not None:
            voyant.monter(conteneur, reduit=reduit)
        if cible == CHEMIN_WHATSAPP and hotel_id:
            conteneur.classes("relative")
            pastille_non_lus(hotel_id, reduit)
    if reduit:
        conteneur.tooltip(libelle)


async def nouvelle_reservation() -> None:
    await ouvrir_nouvelle_reservation()


def _creer_et_uuid(client_id: int | None = None) -> str | None:
    reservation_id = creer_reservation(client_id)
    return uuid_reservation(reservation_id)


async def ouvrir_nouvelle_reservation(client_id: int | None = None) -> None:
    reservation_uuid = await run_io(_creer_et_uuid, client_id)
    if reservation_uuid:
        ui.navigate.to(f"/reservations/{reservation_uuid}")


def _initiales(nom: str) -> str:
    return "".join(mot[0] for mot in nom.split()[:2]).upper() or "?"


def afficher_lien_reinitialisation(resultat: ResultatEmissionReinitialisation) -> None:
    """Affiche un lien de réinitialisation temporaire en lecture seule avec bouton de copie."""
    with ui.dialog() as dialogue, ui.card().classes("w-[32rem] max-w-[94vw] p-4 sm:p-5 gap-4"):
        ui.label("Lien de réinitialisation généré").classes("text-base font-semibold")
        ui.label(
            f"Transmettez ce lien à {resultat.nom} ({resultat.email}). "
            f"Il est valable {resultat.duree_minutes} minutes et utilisable une seule fois."
        ).classes("text-sm text-ardoise [overflow-wrap:anywhere]")
        champ = (
            ui.input("Lien temporaire", value=resultat.lien)
            .props("readonly outlined")
            .classes("w-full font-mono text-xs")
            .mark("lien-reinitialisation-genere")
        )

        async def copier() -> None:
            await ui.clipboard.write(champ.value or resultat.lien)
            ui.notify("Lien copié dans le presse-papiers.", type="positive")

        with ui.row().classes("w-full justify-end gap-2 flex-wrap"):
            ui.button("Copier le lien", icon="content_copy", on_click=copier).props("outline no-caps").mark(
                "btn-copier-lien-reinitialisation"
            )
            ui.button("Fermer", on_click=dialogue.delete).props("no-caps")
    dialogue.open()
