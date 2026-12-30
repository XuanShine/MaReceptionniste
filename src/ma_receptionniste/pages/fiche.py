import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from functools import partial
from typing import Any
from zoneinfo import ZoneInfo

from nicegui import app, background_tasks, ui

from ma_receptionniste.auth import est_admin_hotel_courant, hotel_courant_info
from ma_receptionniste.consommation_recurrente import chambres_du_sejour, jours_du_sejour, jours_par_chambre
from ma_receptionniste.consultations import (
    STATUT_SEJOUR,
    chambres_occupees,
    conflits_sejours,
    fiche_sejour,
    fiche_sejour_par_uuid,
    libelle_client,
    lire_client,
    lister_chambres,
    lister_produits,
    lister_reservations_client,
    options_chambres,
    options_types_chambre,
    rechercher_clients,
    uuid_reservation,
)
from ma_receptionniste.etiquettes import (
    EtiquetteInvalide,
    ajouter_etiquette_sejour,
    lister_etiquettes,
    retirer_etiquette_sejour,
)
from ma_receptionniste.facturation import (
    Totaux,
    aujourd_hui_hotel,
    centimes,
    format_euros,
    montant_ligne,
    nuits,
    prix_nuit_depuis_montant,
    taxe_sejour,
)
from ma_receptionniste.models import (
    LIBELLES_STATUT_TAXE,
    STATUTS_INACTIFS,
    Client,
    LiaisonWubook,
    ModeCalculTaxeSejour,
    ModeReglement,
    Reservation,
    StatutCollecteTaxe,
    StatutReservation,
    TaxeSejour,
    TypeFacture,
)
from ma_receptionniste.pages.clients import PAYS_COURANTS
from ma_receptionniste.pages.composants.echanges import ControleurEchanges
from ma_receptionniste.pages.composants.facture import (
    afficher_facture,
    bouton_devis,
    confirmer_annulation_facture,
    enregistrer_routes_pdf,
    ouvrir_facturation,
)
from ma_receptionniste.pages.composants.notifications_paiement import enregistrer_hook_paiement_client
from ma_receptionniste.pages.composants.paiements_en_ligne import (
    charger_etat_paiements_en_ligne,
    monter_bloc_paiements_en_ligne,
)
from ma_receptionniste.pages.composants.whatsapp_fiche import ControleurWhatsAppFiche
from ma_receptionniste.pages.layout import (
    ACTIF_DETAIL,
    CHEMIN_ETIQUETTES,
    CHEMIN_RESERVATIONS_INTERNET,
    badge,
    etat_vide,
    fermer_reservation,
    ouvrir_reservation,
    page,
)
from ma_receptionniste.pages.reservations_internet import page_prendre_abonnement
from ma_receptionniste.pages.theme import JOURS, couleur_texte_lisible, date_courte, date_heure, heure_locale
from ma_receptionniste.reservations_internet import (
    ErreurImportInternet,
    ResultatImportInternet,
    actualiser_petits_dejeuners_inclus,
    enregistrer_reservation_internet,
    ignorer_alerte_annulation_wubook,
    preparer_brouillon_internet,
)
from ma_receptionniste.saisie import (
    CHAMPS_CLIENT,
    CHAMPS_FICHE,
    CHAMPS_HEURE,
    FicheInvalide,
    ProduitInvalide,
    ReglementInvalide,
    ajouter_consommation_produit,
    ajouter_note,
    ajouter_reglement,
    ajouter_sejour,
    annuler_reservation,
    champs_modifies,
    conflits_reprise,
    creer_client,
    declarer_no_show,
    definir_arrivee_sejour,
    delier_client,
    dupliquer_reservation,
    dupliquer_sejour,
    enregistrer_fiche,
    modifier_chambre_consommation,
    modifier_consommation,
    modifier_dates_consommation,
    modifier_reglement,
    modifier_sejour,
    reprendre_reservation,
    separer_sejour,
    supprimer_consommation,
    supprimer_reglement,
    supprimer_sejour,
)
from ma_receptionniste.sejours import INCHANGE, SejourInvalide, periodes_se_chevauchent, verifier_dates_sejour
from ma_receptionniste.taxes_sejour import (
    TaxeSejourInvalide,
    ajouter_taxe_sejour_au_sejour,
    lister_taxes_sejour,
    modifier_taxe_sejour_du_sejour,
    quantite_taxe_pour_sejour,
    resoudre_taxes_par_defaut_pour_nuits,
    resynchroniser_taxes_sejour,
    supprimer_taxe_sejour_du_sejour,
)
from ma_receptionniste.tenant import run_io
from ma_receptionniste.wubook import liaison_wubook_hotel

enregistrer_routes_pdf()

logger = logging.getLogger(__name__)

PARTENAIRES = ["Booking.com", "Expedia", "Airbnb", "Direct", "Téléphone", "Site web", "Agence de voyage"]
_CLE_AVERTISSEMENT_IMPORT = "avertissement_import_internet"
CHAMPS_EDITABLES_FICHE = tuple(cle for cle in CHAMPS_FICHE if cle != "notes_informatiques")
ONGLETS_COMPTES: dict[str, tuple[str, str]] = {
    "reservations": ("Séjours", "bed"),
    "consommations": ("Consommations", "room_service"),
    "reglements": ("Règlements", "payments"),
}
ETAPES_CHECKIN: tuple[tuple[int, str, bool], ...] = (
    (1, "Changer le statut", False),
    (2, "Vérifier l'occupant", False),
    (3, "Vérifier les notes", False),
    (4, "Vérifier le séjour", False),
    (5, "Vérifier les consommations", False),
    (6, "Vérifier les règlements", False),
    (7, "Faire la facturation (optionnel)", True),
)
_ETAPES_CHECKIN_PAR_NUMERO: dict[int, tuple[int, str, bool]] = {etape[0]: etape for etape in ETAPES_CHECKIN}
_ETAPE_ONGLET_COMPTES: dict[str, int] = {"reservations": 4, "consommations": 5, "reglements": 6}
OPTIONS_STATUT = {
    statut.value: STATUT_SEJOUR[statut].libelle
    for statut in (
        StatutReservation.option_devis,
        StatutReservation.confirmee,
        StatutReservation.en_cours,
        StatutReservation.parti,
    )
}
DEFAUTS_LIGNE = {"adultes": 1, "enfants": 0, "prix_nuit_centimes": 0, "nom_client": None}

A_DROITE = "text-right"
A_GAUCHE = "text-left"
COLONNES_LIGNES: tuple[tuple[str, Callable[[dict], str], str], ...] = (
    ("Arrivé", lambda _: "", A_GAUCHE),
    ("Type", lambda ligne: ligne["type_chambre"] or "—", A_GAUCHE),
    (
        "Chambre",
        lambda ligne: " · ".join(filter(None, (ligne["chambre_nom"], ligne["nom_client"]))),
        A_GAUCHE,
    ),
    ("Nb nuits", lambda ligne: str(ligne["nuits"]), A_DROITE),
    ("Début", lambda ligne: date_courte(ligne["date_debut"]), A_GAUCHE),
    ("Fin", lambda ligne: date_courte(ligne["date_fin"]), A_GAUCHE),
    (
        "Prix TTC/nuit",
        lambda ligne: format_euros(ligne["prix_nuit_centimes"]) if ligne.get("montant_total_centimes") is None else "—",
        A_DROITE,
    ),
    ("Montant", lambda ligne: format_euros(ligne["montant"]), f"{A_DROITE} font-semibold"),
    ("Adultes", lambda ligne: str(ligne["adultes"]), A_DROITE),
    ("Enfants", lambda ligne: str(ligne["enfants"]), A_DROITE),
    ("Taxe de séjour", lambda ligne: format_euros(ligne["taxe"]), A_DROITE),
    ("", lambda _: "", A_DROITE),
)
GROUPES_LIGNES = ((None, 3), ("Période / Prix", 5), ("Occupation / Taxe", 3), (None, 1))
CLASSES_CELLULES_SEJOUR = {
    "Arrivé": "fiche-sej-arrive",
    "Type": "fiche-sej-type",
    "Chambre": "fiche-sej-chambre",
    "Nb nuits": "fiche-sej-nuits",
    "Début": "fiche-sej-debut",
    "Fin": "fiche-sej-fin",
    "Prix TTC/nuit": "fiche-sej-prix",
    "Montant": "fiche-sej-montant",
    "Adultes": "fiche-sej-adultes",
    "Enfants": "fiche-sej-enfants",
    "Taxe de séjour": "fiche-sej-taxe",
}
COLONNES_CONSOMMATIONS = (
    ("Date", A_GAUCHE),
    ("Libellé", f"{A_GAUCHE} w-full"),
    ("Chambre", A_GAUCHE),
    ("Qté par jour", A_DROITE),
    ("Qté Totale", A_DROITE),
    ("PU TTC", A_DROITE),
    ("Montant", f"{A_DROITE} font-semibold"),
    ("", A_DROITE),
)
CLASSES_CELLULES_CONSOMMATIONS = (
    ("fiche-conso-date", "Date"),
    ("fiche-conso-libelle", None),
    ("fiche-conso-chambre", "Chambre"),
    ("fiche-conso-qte-jour", "Qté / jour"),
    ("fiche-conso-qte-totale", "Qté totale"),
    ("fiche-conso-pu", "PU TTC"),
    ("fiche-conso-montant", "Montant"),
    ("fiche-conso-actions", None),
)
COLONNES_REGLEMENTS = (
    ("Date", A_GAUCHE),
    ("Mode", f"{A_GAUCHE} w-full"),
    ("Montant", f"{A_DROITE} font-semibold"),
    ("", A_DROITE),
)
COLONNES_HISTORIQUE = (
    ("Date", A_GAUCHE),
    ("Auteur", A_GAUCHE),
    ("Description", f"{A_GAUCHE} w-full whitespace-pre-line!"),
)
COLONNES_RESERVATIONS_CLIENT = (
    ("Arrivée", A_GAUCHE),
    ("Départ", A_GAUCHE),
    ("Chambres", A_GAUCHE),
    ("Canal", A_GAUCHE),
    ("Statut", A_GAUCHE),
    ("Total TTC", f"{A_DROITE} font-semibold"),
    ("", A_DROITE),
)
TH = "px-3 py-1.5 text-xs font-semibold text-ardoise bg-slate-50 border-b border-slate-200 whitespace-nowrap"
TD = "px-3 h-9 border-b border-slate-100 whitespace-nowrap tabular-nums"
PROPS_SAISIE = "dense borderless hide-bottom-space"

# Sur une réservation existante : Ctrl+Z / Ctrl+Y ne reviennent jamais en arrière ; Ctrl+S purge le champ actif.
RACCOURCIS_FICHE = """
<script>
window.addEventListener('keydown', (event) => {
  const cle = event.key.toLowerCase();
  if ((event.ctrlKey || event.metaKey) && (cle === 'z' || cle === 'y')) {
    event.preventDefault();
    event.stopPropagation();
  } else if ((event.ctrlKey || event.metaKey) && cle === 's') {
    event.preventDefault();
    emitEvent('fiche-purger');
  }
}, true);
window.addEventListener('beforeinput', (event) => {
  if (event.inputType === 'historyUndo' || event.inputType === 'historyRedo') {
    event.preventDefault();
  }
}, true);
</script>
"""

# Sur un brouillon d'import WuBook : Ctrl+S confirme l'import et Échap propose l'abandon.
RACCOURCIS_BROUILLON = """
<script>
window.addEventListener('keydown', (event) => {
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's') {
    event.preventDefault();
    emitEvent('fiche-confirmer');
  } else if (event.key === 'Escape' && !document.querySelector('.q-dialog, .q-menu, .ligne-ouverte')) {
    emitEvent('fiche-abandon');
  }
}, true);
</script>
"""


@dataclass(frozen=True)
class EntreeCtrlZ:
    texte: str
    detail: str | None = None


class _AideCheckIn:
    """État local de l'aide guidée pour le parcours check-in sur la fiche."""

    def __init__(self) -> None:
        self.actif: bool = True
        self._pastilles: list[ui.element] = []

    def enregistrer(self, pastille: ui.element) -> ui.element:
        self._pastilles = [element for element in self._pastilles if not element.is_deleted]
        pastille.set_visibility(self.actif)
        self._pastilles.append(pastille)
        return pastille

    def basculer(self) -> bool:
        self.actif = not self.actif
        self._pastilles = [element for element in self._pastilles if not element.is_deleted]
        for pastille in self._pastilles:
            pastille.set_visibility(self.actif)
        return self.actif


@dataclass
class EnteteFiche:
    titre: ui.label
    sous_titre: ui.label
    badge_modifications: ui.badge | None = None
    badge_ctrl_z: ui.badge | None = None
    conteneur_ctrl_z: ui.column | None = None
    conteneur_etiquettes: ui.row | None = None
    signature_etiquettes: tuple[tuple[int, str, str, tuple[str, ...]], ...] | None = None


@dataclass
class BrouillonLigne:
    chambre: ui.select
    type_chambre: ui.select
    nom: ui.input
    arrivee: ui.date_input
    depart: ui.date_input
    adultes: ui.number
    enfants: ui.number
    prix: ui.number
    montant: ui.number
    libelle_nuits: ui.label
    libelle_taxe: ui.label
    arrive: ui.checkbox


@dataclass(frozen=True)
class _LienPrixSejour:
    synchroniser_montant: Callable[[], None]
    suspendre: Callable[[Callable[[], None]], None]


@ui.page("/reservations/{reservation_uuid}")
async def fiche(reservation_uuid: str) -> None:
    donnees = await run_io(fiche_sejour_par_uuid, reservation_uuid)
    if donnees is None:
        fermer_reservation()
        with page("/reservations", "Fiche séjour"):
            etat_vide(
                "search_off",
                "Cette réservation n'existe pas.",
                "Voir les réservations",
                "/reservations",
            )
        return
    ouvrir_reservation(donnees["uuid"])
    await _monter_fiche(donnees)
    avertissement = app.storage.user.pop(f"{_CLE_AVERTISSEMENT_IMPORT}:{reservation_uuid}", None)
    if avertissement:
        ui.notify(avertissement, type="warning")


@ui.page(f"{CHEMIN_RESERVATIONS_INTERNET}/ajouter/{{rcode}}")
async def fiche_ajout_internet(rcode: int) -> None:
    await _ouvrir_import_internet(rcode, modification=False)


@ui.page(f"{CHEMIN_RESERVATIONS_INTERNET}/modifier/{{rcode}}")
async def fiche_modifier_internet(rcode: int) -> None:
    await _ouvrir_import_internet(rcode, modification=True)


async def _ouvrir_import_internet(rcode: int, *, modification: bool) -> None:
    fermer_reservation()
    liaison = await run_io(liaison_wubook_hotel)
    if liaison is None:
        return
    if liaison == LiaisonWubook.aucune:
        page_prendre_abonnement()
        return
    traitement = "à la modification" if modification else "à l'ajout"
    message = f"La réservation Channel Manager n° {rcode} n'est pas disponible {traitement}."
    try:
        donnees = await run_io(preparer_brouillon_internet, rcode, modification=modification)
    except ErreurImportInternet as erreur:
        donnees = None
        message = str(erreur)
    if donnees is None:
        with page(CHEMIN_RESERVATIONS_INTERNET, "Fiche séjour"):
            etat_vide(
                "search_off",
                message,
                "Voir les réservations Internet",
                CHEMIN_RESERVATIONS_INTERNET,
            )
        return
    if "deja_importee_uuid" in donnees:
        ui.navigate.to(f"/reservations/{donnees['deja_importee_uuid']}")
        return
    await _monter_fiche(donnees, rcode_brouillon=rcode)


async def _monter_fiche(donnees: dict, *, rcode_brouillon: int | None = None) -> None:
    est_brouillon = rcode_brouillon is not None
    modification_internet = donnees.get("modification_internet")
    modifie_dossier = modification_internet is not None and modification_internet.dossier is not None
    consommations_conservees = donnees.get("consommations_conservees", [])
    consommations_a_remplacer: set[int] = set()
    reservation_id = donnees["id"]
    user_id = app.storage.user.get("user_id")
    auteur_session = (app.storage.user.get("nom") or "").strip() or "—"
    enregistre = _champs(donnees)
    valeurs = {cle: _valeur_affichee(valeur) for cle, valeur in enregistre.items()}
    client_id = donnees["client"]["id"]
    client_nom = donnees["client"]["nom"]
    enregistre_client_id = client_id
    champs: dict[str, ui.element] = {}
    entete_refs: list[EnteteFiche] = []
    historique_ctrl_z: list[EntreeCtrlZ] = []
    ouvrir_clients: list[Callable[..., None]] = []
    aide_checkin = None if est_brouillon else _AideCheckIn()
    brouillon: BrouillonLigne | None = None
    ajout_en_cours = False
    enregistrement_en_cours = False
    sejour_a_supprimer: dict | None = None
    suppression_sejour_en_cours = False
    duplication_sejour_en_cours = False
    sejour_a_separer_id: int | None = None
    separation_sejour_en_cours = False
    sejour_etiquettes_id: int | None = None
    etiquettes_catalogue: list[dict] = []
    etiquette_en_cours = False
    sejour_taxes_id: int | None = None
    taxes_catalogue: list[dict] = await run_io(lister_taxes_sejour, actives_seulement=True) or []
    aujourd_hui_fiche: date = date.today() if est_brouillon else (await run_io(aujourd_hui_hotel) or date.today())
    taxe_en_cours = False
    vente_en_cours = False
    consommation_a_supprimer: dict | None = None
    reglement_en_cours = False
    reglement_a_supprimer: dict | None = None
    duplication_en_cours = False
    ouverture_duplication_en_cours = False

    def definir_duplication_en_cours(actif: bool) -> None:
        nonlocal duplication_en_cours
        duplication_en_cours = actif

    def dessiner_sejours() -> None:
        return None

    verrou_fiche = asyncio.Lock()
    verrou_consommation = asyncio.Lock()
    verrou_reglement = asyncio.Lock()
    purgeurs_consommations: list[Callable[[bool], Awaitable[None]]] = []
    purgeurs_reglements: list[Callable[[bool], Awaitable[None]]] = []
    suivis_ouverts: set[int] = set()
    produits_vente = await run_io(lister_produits, actifs_seulement=True) or []
    etat_paiements_en_ligne = (
        await run_io(charger_etat_paiements_en_ligne, reservation_id)
        if not est_brouillon and not modifie_dossier
        else None
    )
    requete_http = getattr(ui.context.client, "request", None)
    auth_ctx = getattr(requete_http.state, "auth_context", None) if requete_http is not None else None
    if auth_ctx is not None:
        est_admin_echanges = bool(auth_ctx.est_admin_hotel)
        hotel_echanges = auth_ctx.hotel
    else:
        est_admin_echanges = await run_io(est_admin_hotel_courant)
        hotel_echanges = await run_io(hotel_courant_info)
    try:
        fuseau_echanges = ZoneInfo(hotel_echanges.timezone if hotel_echanges is not None else "Europe/Paris")
    except Exception:
        fuseau_echanges = ZoneInfo("Europe/Paris")

    def _lire_adresses_echanges() -> tuple[str | None, str | None]:
        synchroniser_valeurs_depuis_champs(("email_occupant", "email"))
        return (
            str(valeurs.get("email_occupant") or "").strip() or None,
            str(valeurs.get("email") or "").strip() or None,
        )

    echanges_ctrl = ControleurEchanges(
        _lire_adresses_echanges,
        est_admin=est_admin_echanges,
        fuseau=fuseau_echanges,
        obtenir_onglet=lambda: champs.get("onglet_echanges"),
    )

    def _lire_telephones_whatsapp() -> tuple[str | None, str | None]:
        synchroniser_valeurs_depuis_champs(("telephone_occupant", "telephone"))
        return (
            str(valeurs.get("telephone_occupant") or "").strip() or None,
            str(valeurs.get("telephone") or "").strip() or None,
        )

    hotel_id_wa = hotel_echanges.id if hotel_echanges is not None else None
    whatsapp_ctrl = (
        ControleurWhatsAppFiche(
            reservation_id,
            hotel_id_wa,
            _lire_telephones_whatsapp,
            user_id=user_id,
            est_admin=est_admin_echanges,
            fuseau=fuseau_echanges,
            obtenir_onglet=lambda: champs.get("onglet_whatsapp"),
        )
        if not est_brouillon and reservation_id is not None and hotel_id_wa is not None
        else None
    )

    def estimer_taxe_locale(debut: date, fin: date, adultes: int, enfants: int = 0) -> int:
        return _estimer_taxe_depuis_catalogue(_taxes_defaut_modeles(taxes_catalogue), debut, fin, adultes, enfants)

    def rafraichir_ctrl_z() -> None:
        if not entete_refs:
            return
        vue = entete_refs[0]
        if vue.badge_ctrl_z is not None and not vue.badge_ctrl_z.is_deleted:
            total_modifs = len(historique_ctrl_z)
            vue.badge_ctrl_z.set_text(str(total_modifs))
            vue.badge_ctrl_z.visible = total_modifs > 0
        if vue.conteneur_ctrl_z is not None and not vue.conteneur_ctrl_z.is_deleted:
            _remplir_menu_ctrl_z(vue.conteneur_ctrl_z, historique_ctrl_z)

    def tracer(categorie: str, *segments: str, detail: str | None = None) -> None:
        if est_brouillon:
            return
        moment = f"{heure_locale(datetime.now(UTC)):%H:%M}"
        texte = f"{auteur_session} {moment} - {' - '.join((categorie, *segments))}"
        historique_ctrl_z.append(EntreeCtrlZ(texte=texte, detail=detail))
        rafraichir_ctrl_z()

    def statut_courant() -> StatutReservation:
        if donnees["reservation"]["statut"] in STATUTS_INACTIFS:
            return donnees["reservation"]["statut"]
        if valeurs.get("statut") in OPTIONS_STATUT:
            return StatutReservation(str(valeurs["statut"]))
        return donnees["reservation"]["statut"]

    def actualiser_entete() -> None:
        if not entete_refs:
            return
        vue = entete_refs[0]
        if not vue.titre.is_deleted:
            occupant = (str(valeurs.get("nom_occupant") or "")).strip()
            nom_affiche = occupant or (str(valeurs.get("nom") or "")).strip() or client_nom or "Aucun client"
            vue.titre.set_text(nom_affiche)
        select_statut = champs.get("statut")
        if isinstance(select_statut, ui.select) and not select_statut.is_deleted:
            _styliser_select_statut(select_statut, valeurs.get("statut"))
        if not vue.sous_titre.is_deleted:
            partenaire = (str(valeurs.get("partenaire") or "")).strip() or None
            vue.sous_titre.set_text(_texte_details_entete(donnees, partenaire_saisi=partenaire))
        if vue.conteneur_etiquettes is not None and not vue.conteneur_etiquettes.is_deleted:
            signature = _signature_etiquettes(_etiquettes_reservation(donnees["lignes"]))
            if signature != vue.signature_etiquettes:
                vue.signature_etiquettes = _remplir_etiquettes_entete(vue.conteneur_etiquettes, donnees["lignes"])

    def actualiser_solde_reglement() -> None:
        if not montant_reglement.is_deleted:
            montant_reglement.value = _euros(max(donnees["totaux"].solde, 0))

    def verrouiller_client() -> None:
        modifiable = client_id is not None and not modifie_dossier
        for cle in CHAMPS_CLIENT:
            champ = champs.get(cle)
            if champ is not None and not champ.is_deleted:
                champ.set_enabled(modifiable)
        for cle in ("delier_client", "copier_coordonnees_client"):
            bouton = champs.get(cle)
            if bouton is not None and not bouton.is_deleted:
                bouton.set_enabled(modifiable)
        for cle in ("rechercher_client", "lier_client"):
            bouton = champs.get(cle)
            if bouton is not None and not bouton.is_deleted:
                bouton.set_enabled(not modifie_dossier)

    def synchroniser_valeurs_depuis_champs(cles: Iterable[str]) -> None:
        for cle in cles:
            champ = champs.get(cle)
            if champ is not None and not champ.is_deleted and hasattr(champ, "value"):
                valeurs[cle] = champ.value

    def _synchroniser_champ_heure(cle: str, valeur_brute: object) -> None:
        if cle not in CHAMPS_HEURE:
            return
        aff = _valeur_affichee(valeur_brute)
        valeurs[cle] = aff
        champ = champs.get(cle)
        if champ is not None and not champ.is_deleted and champ.value != aff:
            champ.set_value(aff)

    async def sauver_champs_modifies(
        cles: Iterable[str] | None = None,
        *,
        silencieux: bool = False,
    ) -> bool:
        if est_brouillon:
            actualiser_entete()
            return False
        async with verrou_fiche:
            cibles = (
                list(CHAMPS_EDITABLES_FICHE)
                if cles is None
                else [cle for cle in cles if cle in CHAMPS_EDITABLES_FICHE]
            )
            synchroniser_valeurs_depuis_champs(cibles)
            modifies = champs_modifies(enregistre, {cle: valeurs[cle] for cle in cibles})
            if not modifies:
                for cle in cibles:
                    _synchroniser_champ_heure(cle, enregistre[cle])
                actualiser_entete()
                return False
            avant = {cle: enregistre[cle] for cle in modifies}
            envoyes = {cle: valeurs[cle] for cle in modifies}
            try:
                libelles = await run_io(
                    enregistrer_fiche,
                    reservation_id,
                    user_id,
                    envoyes,
                )
            except FicheInvalide as erreur:
                for cle in modifies:
                    ancienne = _valeur_affichee(enregistre[cle])
                    valeurs[cle] = ancienne
                    champ = champs.get(cle)
                    if champ is not None and not champ.is_deleted:
                        champ.set_value(ancienne)
                if "statut" in modifies:
                    select_statut = champs.get("statut")
                    if isinstance(select_statut, ui.select) and not select_statut.is_deleted:
                        _styliser_select_statut(select_statut, valeurs["statut"])
                actualiser_entete()
                if not silencieux:
                    ui.notify(str(erreur), type="warning")
                return False
            if not libelles:
                return False
            nonlocal donnees, client_nom
            donnees = await run_io(fiche_sejour, reservation_id)
            if donnees is None or ui.context.client.is_deleted:
                return False
            nouveaux = _champs(donnees)
            client_nom = donnees["client"]["nom"]
            for cle in modifies:
                modele, libelle_champ = CHAMPS_FICHE[cle]
                categorie = "Client" if modele is Client else "Fiche"
                if cle == "statut":
                    tracer(
                        categorie,
                        libelle_champ,
                        f"{_libelle_statut(avant[cle])} -> {_libelle_statut(nouveaux[cle])}",
                    )
                else:
                    transition, detail = _transition_texte(avant[cle], nouveaux[cle])
                    tracer(categorie, libelle_champ, transition, detail=detail)
                enregistre[cle] = nouveaux[cle]
                champ = champs.get(cle)
                if champ is None or champ.is_deleted or champ.value == envoyes[cle]:
                    _synchroniser_champ_heure(cle, nouveaux[cle])
            actualiser_entete()
            if (
                "statut" in modifies
                and _code_statut(avant.get("statut")) == StatutReservation.confirmee.value
                and _code_statut(nouveaux.get("statut")) == StatutReservation.en_cours.value
            ):
                dessiner_sejours()
            if "statut" in modifies:
                await bandeaux_statut.refresh()
                await actions.refresh()
            if not silencieux:
                if any(cle in modifies for cle in ("statut", "partenaire", "nom_occupant")):
                    await rafraichir_reservations_client()
                await historique.refresh()
                compter()
            if "email_occupant" in modifies or "email" in modifies:
                await echanges_ctrl.invalider()
            return True

    async def sauver_champ(cle: str) -> None:
        await sauver_champs_modifies((cle,))

    async def appliquer_client(client: dict) -> None:
        nonlocal donnees, enregistre, client_id, client_nom, enregistre_client_id
        if not est_brouillon:
            cles_resa = [cle for cle, (modele, _) in CHAMPS_FICHE.items() if modele is Reservation]
            await sauver_champs_modifies(cles_resa)
        async with verrou_fiche:
            ancien_id, ancien_nom = enregistre_client_id, client_nom
            client_id = client["id"]
            client_nom = client["nom"]
            for cle, source in (
                ("nom", "nom"),
                ("pays", "pays"),
                ("telephone", "telephone"),
                ("email", "email"),
                ("adresse", "adresse"),
                ("notes_client", "notes"),
            ):
                aff = _valeur_affichee(client.get(source))
                valeurs[cle] = aff
                champ = champs.get(cle)
                if champ is not None and not champ.is_deleted:
                    champ.set_value(aff)
            await section_client.refresh()
            verrouiller_client()
            if est_brouillon:
                donnees["reservations_client"] = await run_io(lister_reservations_client, client_id)
                await rafraichir_reservations_client()
                await echanges_ctrl.invalider()
                actualiser_entete()
                return
            if client_id == enregistre_client_id:
                for cle, (modele, _) in CHAMPS_FICHE.items():
                    if modele is Client:
                        enregistre[cle] = client.get("notes" if cle == "notes_client" else cle)
                actualiser_entete()
                return
            try:
                await run_io(enregistrer_fiche, reservation_id, user_id, {}, client_id)
            except FicheInvalide as erreur:
                ui.notify(str(erreur), type="warning")
                return
            donnees = await run_io(fiche_sejour, reservation_id)
            enregistre = _champs(donnees)
            enregistre_client_id = client_id
            if ancien_nom == client_nom:
                transition = f"{ancien_nom} (n° {ancien_id}) -> {client_nom} (n° {client_id})"
            else:
                transition = f"{ancien_nom or 'Aucun client'} -> {client_nom}"
            tracer("Client", "Fiche", transition)
            actualiser_entete()
            await rafraichir_reservations_client()
            await echanges_ctrl.invalider()
            await historique.refresh()
            compter()

    async def delier_le_client() -> None:
        nonlocal donnees, enregistre, client_id, client_nom, enregistre_client_id
        if client_id is None:
            return
        if not est_brouillon:
            cles_resa = [cle for cle, (modele, _) in CHAMPS_FICHE.items() if modele is Reservation]
            await sauver_champs_modifies(cles_resa)
        async with verrou_fiche:
            if client_id is None:
                return
            ancien_nom = client_nom or "Aucun client"
            client_id = None
            client_nom = ""
            for cle in CHAMPS_CLIENT:
                valeurs[cle] = ""
                champ = champs.get(cle)
                if champ is not None and not champ.is_deleted:
                    champ.set_value("")
            await section_client.refresh()
            verrouiller_client()
            if est_brouillon:
                donnees["reservations_client"] = []
                await rafraichir_reservations_client()
                await echanges_ctrl.invalider()
                actualiser_entete()
                return
            await run_io(delier_client, reservation_id, user_id)
            donnees = await run_io(fiche_sejour, reservation_id)
            enregistre = _champs(donnees)
            enregistre_client_id = None
            tracer("Client", "Fiche", f"{ancien_nom} -> Aucun client")
            actualiser_entete()
            await rafraichir_reservations_client()
            await echanges_ctrl.invalider()
            await historique.refresh()
            compter()
            ui.notify("Client délié", type="positive")

    async def purger_tout(*, silencieux: bool = False) -> None:
        for purger_conso in list(purgeurs_consommations):
            await purger_conso(silencieux)
        for purger_regl in list(purgeurs_reglements):
            await purger_regl(silencieux)
        if not est_brouillon:
            await sauver_champs_modifies(silencieux=silencieux)

    def _recalculer_brouillon() -> None:
        lignes_sejour = donnees["lignes"]
        conso_lignes = actualiser_petits_dejeuners_inclus(lignes_sejour, donnees["consommations"])
        donnees["consommations"] = conso_lignes
        donnees["debut"] = min((ligne["date_debut"] for ligne in lignes_sejour), default=None)
        donnees["fin"] = max((ligne["date_fin"] for ligne in lignes_sejour), default=None)
        hebergement = sum(ligne["montant"] for ligne in lignes_sejour)
        taxe = sum(ligne["taxe"] for ligne in lignes_sejour)
        chambres = chambres_du_sejour(lignes_sejour)
        premiere = next(iter(chambres), None)
        jours = jours_par_chambre(lignes_sejour)
        for ligne in conso_lignes:
            if ligne.get("petit_dejeuner_inclus"):
                continue
            if ligne.get("chambre_id") not in chambres:
                ligne["chambre_id"] = premiere
            if ligne.get("quantite_par_jour") is not None:
                disponibles = (
                    jours.get(ligne["chambre_id"], set())
                    if ligne["chambre_id"] is not None
                    else {jour for sejour in lignes_sejour for jour in jours_du_sejour(sejour)}
                )
                ligne["dates"] = sorted(disponibles.intersection(ligne.get("dates", disponibles)))
                ligne["quantite"] = ligne["quantite_par_jour"] * len(ligne["dates"])
                ligne["montant"] = ligne["quantite"] * ligne["prix_unitaire_centimes"]
        conservees = [ligne for ligne in consommations_conservees if ligne["id"] not in consommations_a_remplacer]
        conso_total = sum(ligne["montant"] for ligne in conso_lignes + conservees)
        regle = sum(ligne["montant_centimes"] for ligne in donnees["reglements"])
        total = hebergement + taxe + conso_total
        donnees["totaux"] = Totaux(
            hebergement=hebergement,
            taxe_sejour=taxe,
            consommations=conso_total,
            total=total,
            regle=regle,
            solde=total - regle,
        )
        donnees["compteurs"] = {
            "reservations": len(lignes_sejour),
            "consommations": len(conso_lignes) + len(conservees),
            "reglements": len(donnees["reglements"]),
            "modifications": len(donnees["historique"]),
        }

    async def recharger_donnees() -> None:
        nonlocal donnees
        if est_brouillon:
            _recalculer_brouillon()
        else:
            donnees = await run_io(fiche_sejour, reservation_id)

    async def rafraichir_apres_sejours() -> None:
        await recharger_donnees()
        actualiser_entete()
        dessiner_persiste()
        await consommations.refresh()
        await totaux.refresh()
        await rafraichir_reservations_client()
        await actions.refresh()
        await historique.refresh()
        compter()
        actualiser_solde_reglement()

    async def rafraichir_apres_consommations(*, reconstruire_lignes: bool = True) -> None:
        await recharger_donnees()
        if reconstruire_lignes:
            await consommations.refresh()
        await totaux.refresh()
        await rafraichir_reservations_client()
        await actions.refresh()
        await historique.refresh()
        compter()
        actualiser_solde_reglement()

    async def rafraichir_apres_reglements(*, reconstruire_lignes: bool = True) -> None:
        await recharger_donnees()
        synchroniser_modes_reglement()
        if reconstruire_lignes:
            await reglements.refresh()
        await totaux.refresh()
        await historique.refresh()
        compter()
        actualiser_solde_reglement()

    async def rafraichir_historique_paiements() -> None:
        await recharger_donnees()
        await historique.refresh()
        compter()

    async def ouvrir_prochaine_chambre_manquante(*, alerte: bool = True) -> bool:
        manquante = next((ligne for ligne in donnees["lignes"] if ligne.get("chambre_id") is None), None)
        if manquante is None:
            return False
        if alerte:
            ui.notify("Aucune chambre libre du même type : choisissez une chambre manuellement", type="warning")
        await ouvrir_ligne(manquante)
        return True

    async def sauver_brouillon_internet() -> ResultatImportInternet | None:
        if await ouvrir_prochaine_chambre_manquante(alerte=True):
            return None
        try:
            synchroniser_valeurs_depuis_champs(CHAMPS_EDITABLES_FICHE)
            lignes = list(donnees["lignes"])
            if brouillon is not None:
                lignes.append(_lire_brouillon(brouillon))
            return await run_io(
                enregistrer_reservation_internet,
                rcode_brouillon,
                user_id,
                {**valeurs, "ancillary": donnees["ancillary"], "notes_wubook": donnees.get("notes_wubook")},
                client_id,
                lignes,
                list(donnees["consommations"]),
                modification=modification_internet,
                consommations_a_remplacer=frozenset(consommations_a_remplacer),
            )
        except (ErreurImportInternet, FicheInvalide, SejourInvalide) as erreur:
            ui.notify(str(erreur), type="warning")
            return None

    async def confirmer() -> None:
        nonlocal enregistrement_en_cours
        if not est_brouillon or enregistrement_en_cours:
            return
        enregistrement_en_cours = True
        try:
            resultat = await sauver_brouillon_internet()
            if resultat is not None:
                ui.notify("Réservation modifiée" if modifie_dossier else "Réservation enregistrée", type="positive")
                if resultat.avertissement:
                    app.storage.user[f"{_CLE_AVERTISSEMENT_IMPORT}:{resultat.reservation_uuid}"] = (
                        resultat.avertissement
                    )
                ui.navigate.to(f"/reservations/{resultat.reservation_uuid}")
        finally:
            enregistrement_en_cours = False

    async def partir() -> None:
        if not est_brouillon:
            await purger_tout()
        fermer_reservation()
        ui.navigate.to(CHEMIN_RESERVATIONS_INTERNET if est_brouillon else "/")

    async def abandonner() -> None:
        if est_brouillon and confirmation_abandon is not None:
            confirmation_abandon.open()
        else:
            await partir()

    def actualiser_pastille_facturation() -> None:
        onglet = champs.get("onglet_facturation")
        if onglet is None or onglet.is_deleted:
            return
        _pastille(
            onglet,
            valeurs.get("facturation"),
            force=bool(donnees.get("factures")) or bool(donnees["reservation"].get("numero_facture")),
        )

    async def apres_facturation() -> None:
        nonlocal donnees
        avant_facturation = enregistre.get("facturation")
        avant_numero = donnees["reservation"].get("numero_facture")
        donnees = await run_io(fiche_sejour, reservation_id)
        nouveaux = _champs(donnees)
        if champs_modifies({"facturation": avant_facturation}, {"facturation": nouveaux["facturation"]}):
            transition, detail = _transition_texte(avant_facturation, nouveaux["facturation"])
            tracer("Fiche", CHAMPS_FICHE["facturation"][1], transition, detail=detail)
        enregistre["facturation"] = nouveaux["facturation"]
        aff_facturation = _valeur_affichee(nouveaux["facturation"])
        valeurs["facturation"] = aff_facturation
        zone_facturation = champs.get("facturation")
        if zone_facturation is not None and not zone_facturation.is_deleted:
            zone_facturation.set_value(aff_facturation)
        apres_numero = donnees["reservation"].get("numero_facture")
        if apres_numero != avant_numero and apres_numero is not None:
            ancien_txt = f"n° {avant_numero}" if avant_numero is not None else "—"
            tracer("Facture", "Numéro", f"{ancien_txt} -> n° {apres_numero}")
        dessiner_sejours()
        await consommations.refresh()
        await reglements.refresh()
        await totaux.refresh()
        actualiser_pastille_facturation()
        await infos_facture.refresh()
        await rafraichir_reservations_client()
        await echanges_ctrl.invalider(forcer_si_ouvert=True)
        verrouiller_client()
        await actions.refresh()
        await historique.refresh()
        compter()

    async def consulter_facture() -> None:
        await purger_tout()
        await ouvrir_facturation(reservation_id, user_id=user_id, apres=apres_facturation)

    async def voir_facture(facture_id: int) -> None:
        await purger_tout()
        await afficher_facture(facture_id, apres=apres_facturation)

    async def annuler_facture(facture_id: int, numero: int) -> None:
        await purger_tout()
        confirmer_annulation_facture(facture_id, numero=numero, user_id=user_id, apres=apres_facturation)

    async def appliquer_changement_statut_global() -> None:
        await recharger_donnees()
        nouveaux = _champs(donnees)
        enregistre["statut"] = nouveaux["statut"]
        valeurs["statut"] = _valeur_affichee(nouveaux["statut"])
        actualiser_entete()
        await statut_entete.refresh()
        await bandeaux_statut.refresh()
        await infos_facture.refresh()
        await rafraichir_reservations_client()
        verrouiller_client()
        await actions.refresh()
        await historique.refresh()
        compter()

    async def annuler(motif: str | None = None) -> None:
        await purger_tout()
        avant_statut = donnees["reservation"]["statut"]
        await run_io(annuler_reservation, reservation_id, user_id, motif=motif)
        await appliquer_changement_statut_global()
        if avant_statut != StatutReservation.annulee:
            motif_propre = (motif or "").strip() or None
            tracer(
                "Réservation",
                "Statut",
                f"{_libelle_statut(avant_statut)} -> {_libelle_statut(StatutReservation.annulee)}",
                detail=motif_propre,
            )
        ui.notify("Réservation annulée", type="warning")

    async def passer_no_show(motif: str | None = None) -> None:
        await purger_tout()
        avant_statut = donnees["reservation"]["statut"]
        await run_io(declarer_no_show, reservation_id, user_id, motif=motif)
        await appliquer_changement_statut_global()
        if avant_statut != StatutReservation.no_show:
            motif_propre = (motif or "").strip() or None
            tracer(
                "Réservation",
                "Statut",
                f"{_libelle_statut(avant_statut)} -> {_libelle_statut(StatutReservation.no_show)}",
                detail=motif_propre,
            )
        ui.notify("No-show déclaré", type="warning")

    async def reprendre() -> None:
        await purger_tout()
        avant_statut = donnees["reservation"]["statut"]
        await run_io(reprendre_reservation, reservation_id, user_id)
        await appliquer_changement_statut_global()
        if avant_statut in STATUTS_INACTIFS:
            tracer(
                "Réservation",
                "Statut",
                f"{_libelle_statut(avant_statut)} -> {_libelle_statut(donnees['reservation']['statut'])}",
            )
        ui.notify("Réservation reprise", type="positive")

    async def demander_reprise() -> None:
        await purger_tout()
        conflits = await run_io(conflits_reprise, reservation_id)
        if not conflits:
            await reprendre()
            return
        liste_conflits_reprise.clear()
        with liste_conflits_reprise:
            for conflit in conflits:
                ui.label(
                    f"• Chambre {conflit['chambre_nom']} : "
                    f"{date_courte(conflit['date_debut'])} → {date_courte(conflit['date_fin'])}"
                )
        confirmation_reprise_conflit.open()

    async def ignorer_wubook_annulation() -> None:
        if est_brouillon:
            return
        await purger_tout()
        await run_io(ignorer_alerte_annulation_wubook, reservation_id)
        await recharger_donnees()
        await bandeaux_statut.refresh()
        ui.notify("Alerte d'annulation Channel Manager ignorée", type="info")

    async def modifier_ligne(ligne: dict) -> None:
        await purger_tout()
        await ouvrir_ligne(ligne)

    async def actualiser_produits() -> None:
        nonlocal produits_vente
        produits = await run_io(lister_produits, actifs_seulement=True)
        if produits is None:
            return
        produits_vente = produits
        produit_choisi.set_options({produit.id: produit.nom for produit in produits_vente})

    async def sur_changement_onglet(evenement) -> None:
        await purger_tout()
        if vente_en_cours:
            return
        if evenement.value == "consommations":
            await actualiser_produits()

    async def ajouter_une_consommation() -> None:
        nonlocal vente_en_cours
        if vente_en_cours:
            return
        produit_id = produit_choisi.value
        if produit_id is None:
            ui.notify("Choisissez un produit", type="warning")
            return
        vente_en_cours = True
        bouton_consommation.disable()
        try:
            if est_brouillon:
                produit = next((item for item in produits_vente if item.id == produit_id), None)
                if produit is None:
                    raise ProduitInvalide("Ce produit est introuvable")
                prix = produit.prix_unitaire_centimes
                prochain_id = min((c["id"] for c in donnees["consommations"]), default=0) - 1
                donnees["consommations"].append(
                    {
                        "id": prochain_id,
                        "date": datetime.now(UTC),
                        "libelle": produit.nom,
                        "quantite": 1,
                        "quantite_par_jour": 1 if produit.recurrent else None,
                        "prix_unitaire_centimes": prix,
                        "taux_tva_pour_mille": produit.taux_tva_pour_mille,
                        "montant": prix,
                    }
                )
            else:
                nouveau_conso_id = await run_io(
                    ajouter_consommation_produit,
                    reservation_id,
                    produit_id,
                    user_id=user_id,
                )
        except ProduitInvalide as erreur:
            await actualiser_produits()
            ui.notify(str(erreur), type="warning")
        else:
            produit_choisi.set_value(None)
            await actualiser_produits()
            await rafraichir_apres_consommations(reconstruire_lignes=True)
            if not est_brouillon:
                creee = next((c for c in donnees["consommations"] if c["id"] == nouveau_conso_id), None)
                if creee is not None:
                    prix_affiche = format_euros(creee["prix_unitaire_centimes"])
                    tracer(
                        "Consommation",
                        creee["libelle"],
                        "Ajout",
                        f"{creee['quantite']} × {prix_affiche} ({format_euros(creee['montant'])})",
                    )
            ui.notify("Consommation ajoutée", type="positive")
        finally:
            vente_en_cours = False
            bouton_consommation.enable()

    def synchroniser_modes_reglement() -> None:
        options = donnees.get("modes_reglement", {})
        selection = mode.value
        if selection not in options:
            carte = ModeReglement.carte.value
            selection = carte if carte in options else next(iter(options), None)
        mode.set_options(options, value=selection)
        mode.set_enabled(bool(options) and not est_brouillon)
        aucun_mode_reglement.set_visibility(not options and not est_brouillon)
        bouton_reglement.set_enabled(bool(options) and not est_brouillon and not reglement_en_cours)

    async def ajouter_un_reglement() -> None:
        nonlocal reglement_en_cours
        if est_brouillon:
            ui.notify("Enregistrez d'abord la réservation", type="warning")
            return
        if reglement_en_cours:
            return
        if not mode.value:
            ui.notify("Choisissez un mode de paiement", type="warning")
            return
        montant_saisi = montant_reglement.value
        montant_accepte = _prix_saisi(montant_saisi)
        if not montant_accepte:
            ui.notify("Indiquez un montant", type="warning")
            return
        reglement_en_cours = True
        bouton_reglement.disable()
        mode_choisi = mode.value
        libelle_avant = donnees.get("modes_reglement", {}).get(mode_choisi, mode_choisi)
        try:
            try:
                nouveau_regl_id = await run_io(
                    ajouter_reglement,
                    reservation_id,
                    mode_choisi,
                    montant_accepte,
                    user_id,
                )
            except ReglementInvalide as erreur:
                ui.notify(str(erreur), type="warning")
                await rafraichir_apres_reglements(reconstruire_lignes=True)
                montant_reglement.value = montant_saisi
            else:
                await rafraichir_apres_reglements(reconstruire_lignes=True)
                cree = next((r for r in donnees["reglements"] if r["id"] == nouveau_regl_id), None)
                libelle_mode = cree["libelle_mode"] if cree is not None else libelle_avant
                tracer("Règlement", libelle_mode, "Ajout", format_euros(montant_accepte))
                ui.notify("Règlement enregistré", type="positive")
        finally:
            reglement_en_cours = False
            bouton_reglement.set_enabled(bool(donnees.get("modes_reglement")))

    async def noter() -> None:
        if est_brouillon:
            ui.notify("Enregistrez d'abord la réservation", type="warning")
            return
        texte_note = (note.value or "").strip()
        if not texte_note:
            ui.notify("La note est vide", type="warning")
            return
        await run_io(ajouter_note, reservation_id, user_id, note.value)
        note.value = ""
        court, tronque = _texte_compact(texte_note)
        tracer("Journal", "Note", "Ajout", court, detail=texte_note if tronque else None)
        await recharger_donnees()
        await historique.refresh()
        compter()
        ui.notify("Note ajoutée au journal", type="positive")

    def quand_statut_change(statut: object) -> None:
        if statut is None:
            return
        ancien = valeurs.get("statut")
        valeurs["statut"] = statut
        if est_brouillon and ancien == StatutReservation.confirmee.value and statut == StatutReservation.en_cours.value:
            for ligne in donnees["lignes"]:
                ligne["arrive"] = True
            dessiner_sejours()
        actualiser_entete()
        if not est_brouillon:
            cible = champs.get("statut") or ui.context.client
            background_tasks.create(sauver_champ("statut"), context=cible)

    def ouvrir_recherche_client() -> None:
        synchroniser_valeurs_depuis_champs(("nom_occupant", "telephone_occupant", "email_occupant"))
        ouvrir_clients[0](
            (str(valeurs.get("nom_occupant") or "")).strip(),
            telephone=(str(valeurs.get("telephone_occupant") or "")).strip() or None,
            email=(str(valeurs.get("email_occupant") or "")).strip() or None,
        )

    async def copier_coordonnees_vers_client() -> None:
        if client_id is None or modifie_dossier:
            return
        synchroniser_valeurs_depuis_champs(("telephone_occupant", "email_occupant"))
        a_copier: dict[str, str] = {}
        tel_resa = str(valeurs.get("telephone_occupant") or "").strip()
        email_resa = str(valeurs.get("email_occupant") or "").strip()
        if tel_resa:
            a_copier["telephone"] = tel_resa
        if email_resa:
            a_copier["email"] = email_resa
        if not a_copier:
            ui.notify("Aucun téléphone ni email de réservation à copier", type="info")
            return
        deja_identiques = all(str(valeurs.get(cle) or "").strip() == valeur for cle, valeur in a_copier.items())
        for cle, valeur in a_copier.items():
            valeurs[cle] = valeur
            champ = champs.get(cle)
            if champ is not None and not champ.is_deleted:
                champ.set_value(valeur)
        if est_brouillon:
            if "email" in a_copier:
                await echanges_ctrl.invalider()
            ui.notify("Coordonnées copiées dans la fiche client", type="positive")
            return
        if deja_identiques:
            ui.notify("Les coordonnées client sont déjà à jour", type="info")
            return
        if await sauver_champs_modifies(tuple(a_copier)):
            ui.notify("Coordonnées copiées dans la fiche client", type="positive")

    @ui.refreshable
    def statut_entete() -> None:
        statut = statut_courant()
        with ui.row().classes("items-center gap-1.5 no-wrap"):
            if statut in STATUTS_INACTIFS:
                champs.pop("statut", None)
                aff = STATUT_SEJOUR[statut]
                etiquette = (
                    ui.badge(aff.libelle)
                    .props(f"color={aff.couleur}-soft text-color={aff.couleur}")
                    .classes("px-2 py-1 font-medium")
                    .mark("badge-statut")
                )
                champs["badge_statut"] = etiquette
            else:
                champs.pop("badge_statut", None)
                select_statut = ui.select(OPTIONS_STATUT).bind_value(valeurs, "statut").mark("statut-reservation")
                _styliser_select_statut(select_statut, valeurs.get("statut"))
                champs["statut"] = select_statut

                def _quand_statut_change(evenement) -> None:
                    _styliser_select_statut(select_statut, evenement.value)
                    quand_statut_change(evenement.value)

                select_statut.on_value_change(_quand_statut_change)
            _pastille_checkin(aide_checkin, 1)

    async def ouvrir_reservation_client(cible_uuid: str) -> None:
        if est_brouillon:
            ui.navigate.to(f"/reservations/{cible_uuid}", new_tab=True)
            return
        await purger_tout()
        ui.navigate.to(f"/reservations/{cible_uuid}")

    @ui.refreshable
    def reservations_client_vue() -> None:
        _liste_reservations_client(
            donnees.get("reservations_client", []),
            client_id,
            reservation_id,
            ouvrir_reservation_client,
        )

    def actualiser_onglet_reservations_client() -> None:
        onglet = champs.get("onglet_reservations_client")
        if onglet is None or onglet.is_deleted:
            return
        nb = len(donnees.get("reservations_client", []))
        onglet.set_label(f"Anciennes Réservations ({nb})" if nb else "Anciennes Réservations")

    async def rafraichir_reservations_client() -> None:
        await reservations_client_vue.refresh()
        actualiser_onglet_reservations_client()

    @ui.refreshable
    def infos_facture() -> None:
        _infos_facture(
            donnees["reservation"],
            donnees.get("factures", []),
            voir_facture,
            annuler_facture,
            consulter_facture,
        )

    async def enregistrer_consommation(
        ligne: dict,
        quantite_saisie: int,
        prix_accepte: int | None,
        jour: date | None,
        *,
        par_jour: bool = False,
        silencieux: bool = False,
    ) -> bool:
        nonlocal vente_en_cours
        async with verrou_consommation:
            vente_en_cours = True
            if not bouton_consommation.is_deleted:
                bouton_consommation.disable()
            rechargee = False
            cle_quantite = "quantite_par_jour" if par_jour else "quantite"
            ancienne_qte = ligne.get(cle_quantite) if par_jour else ligne["quantite"]
            if ancienne_qte is None:
                ancienne_qte = ligne["quantite"]
            ancien_prix = ligne["prix_unitaire_centimes"]
            ancien_jour = heure_locale(ligne["date"]).date()
            libelle_ligne = ligne["libelle"]
            anciens_ids = [item["id"] for item in donnees["consommations"]]
            try:
                if est_brouillon:
                    nouveau_prix = ancien_prix if prix_accepte is None else prix_accepte
                    nouveau_jour = ancien_jour if jour is None else jour
                    modifie = (
                        ancienne_qte != quantite_saisie or ancien_prix != nouveau_prix or ancien_jour != nouveau_jour
                    )
                    if modifie:
                        ligne[cle_quantite] = quantite_saisie
                        ligne["prix_unitaire_centimes"] = nouveau_prix
                        ligne["montant"] = ligne["quantite"] * nouveau_prix
                        if nouveau_jour != ancien_jour:
                            ligne["date"] = datetime.combine(nouveau_jour, datetime.min.time(), tzinfo=UTC)
                else:
                    modifie = await run_io(
                        modifier_consommation,
                        ligne["id"],
                        ligne["quantite"] if par_jour else quantite_saisie,
                        prix_accepte,
                        jour,
                        user_id,
                        quantite_par_jour=quantite_saisie if par_jour else None,
                    )
            except ProduitInvalide as erreur:
                if not silencieux:
                    ui.notify(str(erreur), type="warning")
                    await rafraichir_apres_consommations(reconstruire_lignes=True)
                rechargee = True
            else:
                if modifie:
                    if ancienne_qte != quantite_saisie:
                        libelle_quantite = "Quantité par jour" if par_jour else "Quantité"
                        tracer("Consommation", libelle_ligne, libelle_quantite, f"{ancienne_qte} -> {quantite_saisie}")
                    if prix_accepte is not None and ancien_prix != prix_accepte:
                        tracer(
                            "Consommation",
                            libelle_ligne,
                            "PU TTC",
                            f"{format_euros(ancien_prix)} -> {format_euros(prix_accepte)}",
                        )
                    if jour is not None and ancien_jour != jour:
                        tracer(
                            "Consommation",
                            libelle_ligne,
                            "Date",
                            f"{date_courte(ancien_jour)} -> {date_courte(jour)}",
                        )
                    if silencieux:
                        await recharger_donnees()
                    else:
                        await recharger_donnees()
                        nouveaux_ids = [item["id"] for item in donnees["consommations"]]
                        nouvelle = next((item for item in donnees["consommations"] if item["id"] == ligne["id"]), None)
                        reconstruire = nouvelle is None or nouveaux_ids != anciens_ids
                        if reconstruire:
                            await consommations.refresh()
                            rechargee = True
                        else:
                            ligne.update(nouvelle)
                        await totaux.refresh()
                        await rafraichir_reservations_client()
                        await historique.refresh()
                        compter()
                        actualiser_solde_reglement()
                        if prix_accepte is not None or jour is not None:
                            ui.notify("Consommation modifiée", type="positive")
            finally:
                vente_en_cours = False
                if not bouton_consommation.is_deleted:
                    bouton_consommation.enable()
            return rechargee

    def demander_suppression_consommation(ligne: dict) -> None:
        nonlocal consommation_a_supprimer
        consommation_a_supprimer = ligne
        confirmation_suppression_consommation.open()

    async def supprimer_une_consommation() -> None:
        nonlocal consommation_a_supprimer, vente_en_cours
        ligne = consommation_a_supprimer
        consommation_a_supprimer = None
        if ligne is None:
            return
        if vente_en_cours:
            ui.notify("Une consommation est en cours d'enregistrement. Réessayez dans un instant.", type="warning")
            return
        vente_en_cours = True
        bouton_consommation.disable()
        libelle_supprime = ligne["libelle"]
        qte_supprimee = ligne["quantite"]
        pu_supprime = ligne["prix_unitaire_centimes"]
        montant_supprime = ligne["montant"]
        try:
            if est_brouillon:
                donnees["consommations"] = [item for item in donnees["consommations"] if item is not ligne]
            else:
                await run_io(supprimer_consommation, reservation_id, ligne["id"], ligne["date"], user_id)
        except ProduitInvalide as erreur:
            ui.notify(str(erreur), type="warning")
            await rafraichir_apres_consommations(reconstruire_lignes=True)
        else:
            suivis_ouverts.discard(ligne["id"])
            await rafraichir_apres_consommations(reconstruire_lignes=True)
            tracer(
                "Consommation",
                libelle_supprime,
                "Suppression",
                f"{qte_supprimee} × {format_euros(pu_supprime)} ({format_euros(montant_supprime)})",
            )
            ui.notify("Consommation supprimée", type="positive")
        finally:
            vente_en_cours = False
            bouton_consommation.enable()

    async def enregistrer_chambre(ligne: dict, chambre_id: int) -> None:
        async with verrou_consommation:
            try:
                if est_brouillon:
                    ligne["chambre_id"] = chambre_id
                else:
                    await run_io(modifier_chambre_consommation, reservation_id, ligne["id"], chambre_id, user_id)
            except ProduitInvalide as erreur:
                ui.notify(str(erreur), type="warning")
            await rafraichir_apres_consommations(reconstruire_lignes=False)
            nouvelle = next((item for item in donnees["consommations"] if item["id"] == ligne["id"]), None)
            if nouvelle is not None:
                ligne.update(nouvelle)

    @ui.refreshable
    def consommations() -> None:
        purgeurs_consommations.clear()
        lignes = donnees["consommations"]
        chambres = chambres_du_sejour(donnees["lignes"])
        with (
            ui.element("table")
            .classes("w-full text-sm border-collapse fiche-table-responsive fiche-table-consommations")
        ):
            with ui.element("thead"), ui.element("tr"):
                for titre, classes in COLONNES_CONSOMMATIONS:
                    _th(titre, classes)
            with ui.element("tbody"):
                if not lignes:
                    _rangee_vide("Aucune consommation.", len(COLONNES_CONSOMMATIONS))
                for ligne in lignes:
                    if ligne.get("petit_dejeuner_inclus"):
                        _rangee_petit_dejeuner_inclus(ligne, chambres)
                        continue
                    recurrent = ligne.get("quantite_par_jour") is not None
                    suivi = _suivi_consommation if recurrent else None
                    _rangee_consommation(
                        ligne,
                        enregistrer_consommation,
                        demander_suppression_consommation,
                        purgeurs_consommations,
                        chambres,
                        enregistrer_chambre,
                        suivi,
                    )

    def _suivi_consommation(
        ligne: dict, bouton: ui.button, actualiser_ligne: Callable[[], None]
    ) -> Callable[[], Awaitable[None]]:
        identifiant, produit = ligne["id"], ligne["libelle"]

        def nom_chambre() -> str | None:
            return chambres_du_sejour(donnees["lignes"]).get(ligne.get("chambre_id"))

        async def enregistrer_dates(chambre_id: int, nom: str, jour: date, coche: bool) -> None:
            async with verrou_consommation:
                try:
                    if est_brouillon:
                        jours = set(ligne["dates"])
                        modifie = (jour in jours) != coche
                        if coche:
                            jours.add(jour)
                        else:
                            jours.discard(jour)
                        ligne["dates"] = sorted(jours)
                    else:
                        modifie = await run_io(
                            modifier_dates_consommation,
                            reservation_id,
                            identifiant,
                            chambre_id,
                            user_id,
                            jour=jour,
                            coche=coche,
                        )
                except ProduitInvalide as erreur:
                    ui.notify(str(erreur), type="warning")
                else:
                    if modifie:
                        quantite = ligne.get("quantite_par_jour") or ligne["quantite"]
                        transition = f"— -> {quantite}" if coche else f"{quantite} -> —"
                        tracer("Récurrente", f"{produit} (Ch. {nom})", f"{jour:%d/%m}", transition)
                await recharger_donnees()
                nouvelle = next((item for item in donnees["consommations"] if item["id"] == identifiant), None)
                if nouvelle is not None:
                    ligne.update(nouvelle)
                    actualiser_ligne()
                await calendrier.refresh()
                await totaux.refresh()
                await rafraichir_reservations_client()
                await historique.refresh()
                compter()
                actualiser_solde_reglement()

        @ui.refreshable
        def calendrier() -> None:
            if not volet.visible:
                return
            nom = nom_chambre()
            if nom is None:
                ui.label("Ajoutez une chambre au séjour pour cocher ses dates.").classes("text-ardoise")
                return
            chambre_id = ligne["chambre_id"]
            selections = set(ligne["dates"])
            jours = sorted(jours_par_chambre(donnees["lignes"]).get(chambre_id, set()))
            if not jours:
                ui.label("Cette chambre n'a pas de dates de séjour.").classes("text-ardoise")
                return

            async def changer_date(evenement, jour: date) -> None:
                await enregistrer_dates(chambre_id, nom, jour, bool(evenement.value))

            aujourd_hui = aujourd_hui_hotel()
            with ui.element("table").classes("border-collapse"):
                with ui.element("thead"), ui.element("tr"):
                    for jour in jours:
                        _entete_date_recurrente(jour, aujourd_hui, marque=f"date-suivi-{identifiant}")
                with ui.element("tbody"), ui.element("tr"):
                    for jour in jours:
                        fond = "bg-primary-pale" if jour == aujourd_hui else ""
                        with ui.element("td").classes(f"px-2 h-9 border-b border-slate-100 text-center {fond}"):
                            (
                                ui.checkbox(value=jour in selections)
                                .props(f'dense aria-label="{jour:%d/%m/%Y}"')
                                .on_value_change(lambda evenement, jour=jour: changer_date(evenement, jour))
                                .mark(f"case-suivi-{identifiant}|{nom}|{jour.isoformat()}")
                            )

        def afficher(ouvert: bool) -> None:
            volet.set_visibility(ouvert)
            bouton.set_icon("expand_less" if ouvert else "expand_more")
            bouton.props["aria-expanded"] = "true" if ouvert else "false"

        async def basculer_volet() -> None:
            ouvert = not volet.visible
            afficher(ouvert)
            if ouvert:
                suivis_ouverts.add(identifiant)
            else:
                suivis_ouverts.discard(identifiant)
            await calendrier.refresh()

        with ui.element("tr").classes("fiche-conso-suivi").mark(f"suivi-consommation-{identifiant}") as volet:
            with (
                ui.element("td")
                .props(f"colspan={len(COLONNES_CONSOMMATIONS)}")
                .classes("bg-slate-50 border-b border-slate-200 px-4 py-2")
            ):
                afficher(identifiant in suivis_ouverts)
                with ui.element("div").classes("overflow-x-auto mt-2").style("contain: inline-size"):
                    calendrier()
        bouton.on_click(basculer_volet)
        return calendrier.refresh

    async def enregistrer_reglement(
        ligne: dict,
        mode_choisi: str,
        montant_accepte: int,
        jour: date,
        *,
        silencieux: bool = False,
    ) -> bool:
        nonlocal reglement_en_cours
        async with verrou_reglement:
            reglement_en_cours = True
            if not bouton_reglement.is_deleted:
                bouton_reglement.disable()
            rechargee = False
            ancien_mode = ligne["mode"]
            ancien_libelle_mode = ligne["libelle_mode"]
            ancien_montant = ligne["montant_centimes"]
            ancien_jour = heure_locale(ligne["date"]).date()
            anciens_ids = [item["id"] for item in donnees["reglements"]]
            try:
                modifie = await run_io(
                    modifier_reglement, ligne["id"], mode_choisi, montant_accepte, jour, user_id
                )
            except ReglementInvalide as erreur:
                if not silencieux:
                    ui.notify(str(erreur), type="warning")
                    await rafraichir_apres_reglements(reconstruire_lignes=True)
                rechargee = True
            else:
                if modifie:
                    await recharger_donnees()
                    nouvelle = next((item for item in donnees["reglements"] if item["id"] == ligne["id"]), None)
                    nouveau_libelle = (
                        nouvelle["libelle_mode"]
                        if nouvelle is not None
                        else donnees.get("modes_reglement", {}).get(mode_choisi, mode_choisi)
                    )
                    if ancien_mode != mode_choisi:
                        tracer(
                            "Règlement",
                            ancien_libelle_mode,
                            "Mode",
                            f"{ancien_libelle_mode} -> {nouveau_libelle}",
                        )
                    if ancien_montant != montant_accepte:
                        tracer(
                            "Règlement",
                            nouveau_libelle,
                            "Montant",
                            f"{format_euros(ancien_montant)} -> {format_euros(montant_accepte)}",
                        )
                    if ancien_jour != jour:
                        tracer(
                            "Règlement",
                            nouveau_libelle,
                            "Date",
                            f"{date_courte(ancien_jour)} -> {date_courte(jour)}",
                        )
                    if not silencieux:
                        synchroniser_modes_reglement()
                        nouveaux_ids = [item["id"] for item in donnees["reglements"]]
                        reconstruire = nouvelle is None or nouveaux_ids != anciens_ids
                        if reconstruire:
                            await reglements.refresh()
                            rechargee = True
                        else:
                            ligne.update(nouvelle)
                        await totaux.refresh()
                        await historique.refresh()
                        compter()
                        actualiser_solde_reglement()
                        ui.notify("Règlement modifié", type="positive")
            finally:
                reglement_en_cours = False
                if not bouton_reglement.is_deleted:
                    bouton_reglement.set_enabled(bool(donnees.get("modes_reglement")))
            return rechargee

    def demander_suppression_reglement(ligne: dict) -> None:
        nonlocal reglement_a_supprimer
        reglement_a_supprimer = ligne
        confirmation_suppression_reglement.open()

    async def supprimer_un_reglement() -> None:
        nonlocal reglement_a_supprimer, reglement_en_cours
        ligne = reglement_a_supprimer
        reglement_a_supprimer = None
        if ligne is None:
            return
        if reglement_en_cours:
            ui.notify("Un règlement est en cours d'enregistrement. Réessayez dans un instant.", type="warning")
            return
        reglement_en_cours = True
        if not bouton_reglement.is_deleted:
            bouton_reglement.disable()
        libelle_mode = ligne["libelle_mode"]
        montant_supprime = ligne["montant_centimes"]
        try:
            await run_io(supprimer_reglement, reservation_id, ligne["id"], ligne["date"], user_id)
        except ReglementInvalide as erreur:
            ui.notify(str(erreur), type="warning")
            await rafraichir_apres_reglements(reconstruire_lignes=True)
        else:
            await rafraichir_apres_reglements(reconstruire_lignes=True)
            tracer("Règlement", libelle_mode, "Suppression", format_euros(montant_supprime))
            ui.notify("Règlement supprimé", type="positive")
        finally:
            reglement_en_cours = False
            if not bouton_reglement.is_deleted:
                bouton_reglement.set_enabled(bool(donnees.get("modes_reglement")) and not est_brouillon)

    @ui.refreshable
    def reglements() -> None:
        purgeurs_reglements.clear()
        if modifie_dossier:
            _tableau(
                COLONNES_REGLEMENTS[:-1],
                [
                    [
                        date_courte(heure_locale(ligne["date"])),
                        f"{ligne['libelle_mode']} · En ligne" if ligne.get("en_ligne") else ligne["libelle_mode"],
                        format_euros(ligne["montant_centimes"]),
                    ]
                    for ligne in donnees["reglements"]
                ],
                "Aucun règlement enregistré.",
                classe_table="fiche-table-responsive fiche-table-reglements-ro",
                classe_ligne="fiche-regl-ligne-ro",
                classes_cellules=(
                    ("fiche-regl-date", "Date"),
                    ("fiche-regl-mode", "Mode"),
                    ("fiche-regl-montant", "Montant"),
                ),
            )
            return
        _tableau_reglements(
            donnees["reglements"],
            donnees.get("modes_reglement", {}),
            enregistrer_reglement,
            demander_suppression_reglement,
            purgeurs_reglements,
        )

    @ui.refreshable
    def historique() -> None:
        _tableau(
            COLONNES_HISTORIQUE,
            [
                [date_heure(entree["date"]), entree["auteur"] or "—", entree["description"]]
                for entree in donnees["historique"]
            ],
            "Aucune modification enregistrée.",
        )

    @ui.refreshable
    def totaux() -> None:
        _totaux(donnees["totaux"])

    @ui.refreshable
    def bandeaux_statut() -> None:
        if est_brouillon:
            return
        statut = donnees["reservation"]["statut"]
        if donnees.get("annulation_wubook_a_confirmer") and statut not in STATUTS_INACTIFS:
            with (
                ui.row()
                .classes(
                    "w-full items-center justify-between gap-3 px-6 py-2.5 bg-amber-50 "
                    "border-b border-amber-200 flex-wrap"
                )
                .mark("bandeau-annulation-wubook")
            ):
                with ui.row().classes("items-center gap-2 min-w-0"):
                    ui.icon("warning", size="1.15rem").classes("text-warning shrink-0")
                    ui.label(
                        "Annulation Channel Manager reçue — cette réservation est encore active sur le planning."
                    ).classes("text-sm font-medium text-slate-800")
                with ui.row().classes("items-center gap-2 shrink-0"):
                    ui.button(
                        "Confirmer l'annulation",
                        icon="event_busy",
                        on_click=ouvrir_confirmation_annulation,
                    ).props("outline dense color=negative").mark("confirmer-annulation-wubook")
                    ui.button(
                        "Ignorer",
                        on_click=ignorer_wubook_annulation,
                    ).props("flat dense color=ardoise").mark("ignorer-annulation-wubook")
        if statut in STATUTS_INACTIFS:
            aff = STATUT_SEJOUR[statut]
            est_annul = statut == StatutReservation.annulee
            fond_b = "bg-negative-soft border-red-200" if est_annul else "bg-secondary-soft border-purple-200"
            titre_b = "Réservation annulée" if est_annul else "No-show déclaré"
            annulee_le = donnees["reservation"].get("annulee_le")
            motif_annul = donnees["reservation"].get("motif_annulation")
            details_b = [f"{titre_b} le {date_heure(annulee_le)}" if annulee_le is not None else titre_b]
            if motif_annul:
                details_b.append(f"Motif : {motif_annul}")
            with (
                ui.row()
                .classes(f"w-full items-center gap-2 px-6 py-2.5 {fond_b} border-b flex-wrap")
                .mark("bandeau-statut-inactif")
            ):
                ui.icon("event_busy" if est_annul else "person_off", size="1.15rem").classes(
                    f"text-{aff.couleur} shrink-0"
                )
                ui.label(" · ".join(details_b)).classes(f"text-sm font-medium text-{aff.couleur}")

    @ui.refreshable
    def actions() -> None:
        statut = statut_courant()
        est_inactif = statut in STATUTS_INACTIFS
        facturation_active = not est_brouillon
        peut_no_show = (
            not est_brouillon
            and statut == StatutReservation.confirmee
            and donnees.get("debut") is not None
            and donnees["debut"] <= aujourd_hui_fiche
        )
        with (
            ui.button("Facturer", icon="receipt_long", on_click=consulter_facture)
            .props("outline")
            .mark("bouton-facturer") as bouton_facturer
        ):
            _pastille_checkin(aide_checkin, 7, marque="etape-checkin-7-bouton", classes="ml-1.5")
        bouton_facturer.set_enabled(facturation_active)
        bouton_devis(reservation_id, actif=facturation_active, avant=purger_tout)
        if not est_inactif:
            (
                ui.button("No-show", icon="person_off", on_click=ouvrir_confirmation_no_show)
                .props("outline color=secondary")
                .mark("bouton-no-show")
                .set_enabled(peut_no_show)
            )
        ui.button("Annuler la réservation", icon="event_busy", on_click=ouvrir_confirmation_annulation).props(
            "outline color=negative"
        ).set_enabled(not est_brouillon and not est_inactif)
        ui.button("Reprendre", icon="event_available", on_click=demander_reprise).props("outline").set_enabled(
            not est_brouillon and est_inactif
        )
        ui.button("Dupliquer", icon="content_copy", on_click=ouvrir_duplication).props("outline").mark(
            "bouton-dupliquer"
        ).set_enabled(not est_brouillon)

    def compter() -> None:
        for cle, (libelle, _) in ONGLETS_COMPTES.items():
            onglets_comptes[cle].set_label(f"{libelle} ({donnees['compteurs'][cle]})")
        if entete_refs:
            badge_modifs = entete_refs[0].badge_modifications
            if badge_modifs is not None and not badge_modifs.is_deleted:
                nb_modifs = donnees["compteurs"]["modifications"]
                badge_modifs.set_text(str(nb_modifs))
                badge_modifs.visible = nb_modifs > 0

    if est_brouillon:
        ui.add_body_html(RACCOURCIS_BROUILLON)
        ui.on("fiche-confirmer", confirmer)
        ui.on("fiche-abandon", abandonner)
    else:
        ui.add_body_html(RACCOURCIS_FICHE)
        ui.on("fiche-purger", purger_tout)
        try:
            client_connecte = ui.context.client
        except RuntimeError:
            client_connecte = None
        if client_connecte is not None:
            client_connecte.on_disconnect(lambda: purger_tout(silencieux=True))

    async def modifier_ligne_brouillon(sejour_id: int, champs_ligne: dict) -> None:
        ligne = next((item for item in donnees["lignes"] if item["id"] == sejour_id), None)
        if ligne is None:
            raise SejourInvalide("Séjour introuvable")
        verifier_dates_sejour(champs_ligne["date_debut"], champs_ligne["date_fin"])
        catalogue = await run_io(lister_chambres)
        chambre_info = next((c for c in catalogue if c["id"] == champs_ligne["chambre_id"]), None)
        types = await run_io(options_types_chambre)
        nb_nuits = nuits(champs_ligne["date_debut"], champs_ligne["date_fin"])
        montant_total = champs_ligne["montant_total_centimes"]
        ligne.update(
            {
                "chambre_id": champs_ligne["chambre_id"],
                "chambre_nom": chambre_info["nom"] if chambre_info is not None else str(champs_ligne["chambre_id"]),
                "type_chambre_id": champs_ligne["type_chambre_id"],
                "type_chambre": types.get(champs_ligne["type_chambre_id"]),
                "chambre_manquante": False,
                "date_debut": champs_ligne["date_debut"],
                "date_fin": champs_ligne["date_fin"],
                "nuits": nb_nuits,
                "prix_nuit_centimes": champs_ligne["prix_nuit_centimes"],
                "montant_total_centimes": montant_total,
                "adultes": champs_ligne["adultes"],
                "enfants": champs_ligne["enfants"],
                "nom_client": (champs_ligne["nom_client"] or "").strip() or None,
                "taxe": estimer_taxe_locale(
                    champs_ligne["date_debut"],
                    champs_ligne["date_fin"],
                    champs_ligne["adultes"],
                    champs_ligne["enfants"],
                ),
                "montant": montant_ligne(
                    champs_ligne["prix_nuit_centimes"], nb_nuits, montant_total_centimes=montant_total
                ),
            }
        )

    async def supprimer_ligne_brouillon(sejour_id: int) -> None:
        donnees["lignes"][:] = [item for item in donnees["lignes"] if item["id"] != sejour_id]

    def dupliquer_ligne_brouillon(sejour_id: int) -> None:
        source = next((item for item in donnees["lignes"] if item["id"] == sejour_id), None)
        if source is None:
            raise SejourInvalide("Séjour introuvable")
        prochain_id = min((item["id"] for item in donnees["lignes"]), default=0) - 1
        nb_nuits = nuits(source["date_debut"], source["date_fin"])
        montant_total = source.get("montant_total_centimes")
        donnees["lignes"].append(
            {
                "id": prochain_id,
                "chambre_id": source["chambre_id"],
                "chambre_nom": source["chambre_nom"],
                "type_chambre_id": source.get("type_chambre_id"),
                "type_chambre": source.get("type_chambre"),
                "chambre_manquante": bool(source.get("chambre_manquante")),
                "date_debut": source["date_debut"],
                "date_fin": source["date_fin"],
                "nuits": nb_nuits,
                "prix_nuit_centimes": source["prix_nuit_centimes"],
                "montant_total_centimes": montant_total,
                "adultes": source["adultes"],
                "enfants": source["enfants"],
                "nom_client": source.get("nom_client"),
                "arrive": False,
                "etiquettes": [dict(etiquette) for etiquette in source.get("etiquettes", [])],
                "taxe": estimer_taxe_locale(
                    source["date_debut"],
                    source["date_fin"],
                    source["adultes"],
                    source["enfants"],
                ),
                "montant": montant_ligne(
                    source["prix_nuit_centimes"],
                    nb_nuits,
                    montant_total_centimes=montant_total,
                ),
            }
        )

    async def modifier_ligne_existante(sejour_id: int, champs_ligne: dict) -> None:
        avant = next((dict(item) for item in donnees["lignes"] if item["id"] == sejour_id), None)
        await run_io(modifier_sejour, sejour_id, **champs_ligne)
        await recharger_donnees()
        apres_ligne = next((item for item in donnees["lignes"] if item["id"] == sejour_id), None)
        if avant is not None and apres_ligne is not None:
            _tracer_modification_sejour(tracer, avant, apres_ligne)

    async def supprimer_ligne_existante(sejour_id: int) -> None:
        avant = next((dict(item) for item in donnees["lignes"] if item["id"] == sejour_id), None)
        await run_io(supprimer_sejour, sejour_id, user_id)
        if avant is not None:
            tracer(
                "Séjour",
                f"Ch. {avant['chambre_nom']}",
                "Suppression",
                f"{date_courte(avant['date_debut'])} -> {date_courte(avant['date_fin'])} "
                f"({format_euros(avant['montant'])})",
            )

    def demander_suppression_sejour(ligne: dict) -> None:
        nonlocal sejour_a_supprimer
        sejour_a_supprimer = ligne
        confirmation_suppression_sejour.open()

    async def supprimer_un_sejour() -> None:
        nonlocal sejour_a_supprimer, suppression_sejour_en_cours
        ligne = sejour_a_supprimer
        sejour_a_supprimer = None
        if ligne is None:
            return
        if (
            suppression_sejour_en_cours
            or duplication_sejour_en_cours
            or separation_sejour_en_cours
            or enregistrement_en_cours
        ):
            ui.notify("Un séjour est en cours d'enregistrement. Réessayez dans un instant.", type="warning")
            return
        suppression_sejour_en_cours = True
        try:
            if not est_brouillon:
                await purger_tout()
            if est_brouillon:
                await supprimer_ligne_brouillon(ligne["id"])
            else:
                await supprimer_ligne_existante(ligne["id"])
        except SejourInvalide as erreur:
            ui.notify(str(erreur), type="warning")
            await rafraichir_apres_sejours()
        else:
            await rafraichir_apres_sejours()
            ui.notify("Séjour supprimé", type="positive")
        finally:
            suppression_sejour_en_cours = False

    async def dupliquer_un_sejour(ligne: dict) -> None:
        nonlocal duplication_sejour_en_cours
        if (
            duplication_sejour_en_cours
            or suppression_sejour_en_cours
            or separation_sejour_en_cours
            or enregistrement_en_cours
        ):
            ui.notify("Un séjour est en cours d'enregistrement. Réessayez dans un instant.", type="warning")
            return
        duplication_sejour_en_cours = True
        nouveau_sejour_id: int | None = None
        try:
            if not est_brouillon:
                await purger_tout()
                nouveau_sejour_id = await run_io(dupliquer_sejour, int(ligne["id"]), user_id)
            else:
                dupliquer_ligne_brouillon(ligne["id"])
        except SejourInvalide as erreur:
            ui.notify(str(erreur), type="warning")
            await rafraichir_apres_sejours()
        else:
            await rafraichir_apres_sejours()
            if nouveau_sejour_id is not None:
                copie = next((item for item in donnees["lignes"] if item["id"] == nouveau_sejour_id), None)
                if copie is not None:
                    tarif = (
                        format_euros(copie["montant"])
                        if copie.get("montant_total_centimes") is not None
                        else f"{format_euros(copie['prix_nuit_centimes'])}/nuit"
                    )
                    tracer(
                        "Séjour",
                        f"Ch. {copie['chambre_nom']}",
                        "Duplication",
                        f"{date_courte(copie['date_debut'])} -> {date_courte(copie['date_fin'])} ({tarif})",
                    )
            ui.notify("Séjour dupliqué", type="positive")
        finally:
            duplication_sejour_en_cours = False

    async def ouvrir_separation_sejour(ligne: dict) -> None:
        nonlocal sejour_a_separer_id
        if est_brouillon:
            return
        if (
            separation_sejour_en_cours
            or suppression_sejour_en_cours
            or duplication_sejour_en_cours
            or enregistrement_en_cours
        ):
            ui.notify("Un séjour est en cours d'enregistrement. Réessayez dans un instant.", type="warning")
            return
        await purger_tout()
        actuelle = next((item for item in donnees["lignes"] if item["id"] == ligne["id"]), None)
        if actuelle is None:
            ui.notify("Séjour introuvable", type="warning")
            await rafraichir_apres_sejours()
            return
        if len(donnees["lignes"]) <= 1:
            ui.notify("Impossible de séparer l'unique séjour de la réservation", type="warning")
            return
        if actuelle.get("facture_id") is not None or any(
            taxe.get("facture_id") is not None for taxe in actuelle.get("taxes_sejour", ())
        ):
            ui.notify(
                "Ce séjour (ou sa taxe de séjour) est déjà facturé. "
                "Annulez la facture par un avoir avant de le séparer.",
                type="warning",
            )
            return
        sejour_a_separer_id = actuelle["id"]
        contenu_dialogue_separation_sejour.refresh()
        dialogue_separation_sejour.open()

    @ui.refreshable
    def contenu_dialogue_separation_sejour() -> None:
        if sejour_a_separer_id is None:
            return
        ligne = next((item for item in donnees["lignes"] if item["id"] == sejour_a_separer_id), None)
        if ligne is None:
            ui.label("Séjour introuvable.").classes("text-sm text-ardoise")
            return
        nb_nuits = nuits(ligne["date_debut"], ligne["date_fin"])
        res = donnees["reservation"]
        statut_actuel = statut_courant()
        nom_occ = (res.get("nom_occupant") or "").strip()
        partenaire = (res.get("partenaire") or "").strip()
        a_client = client_id is not None
        a_occupant = any(
            (res.get(cle) or "").strip()
            for cle in (
                "nom_occupant",
                "telephone_occupant",
                "email_occupant",
                "heure_check_in",
                "heure_check_out",
            )
        )
        a_partenaire = any(
            (res.get(cle) or "").strip() for cle in ("partenaire", "numero_reservation_partenaire")
        )
        a_notes = any(
            (res.get(cle) or "").strip() for cle in ("notes", "notes_internes", "notes_informatiques")
        )
        a_facturation = bool((res.get("facturation") or "").strip())

        ui.label("Séparer le séjour dans une nouvelle réservation ?").classes("text-base font-semibold")
        ui.label(
            f"Chambre {ligne['chambre_nom']} · {date_courte(ligne['date_debut'])} → "
            f"{date_courte(ligne['date_fin'])} · {nb_nuits} nuit{'s' if nb_nuits > 1 else ''} · "
            f"{format_euros(ligne['montant'])}"
        ).classes("text-sm font-medium text-slate-700 tabular-nums")
        ui.label(
            "Le séjour sera déplacé avec ses étiquettes et ses taxes de séjour. "
            "Le rcode, les factures et les règlements restent sur la réservation actuelle."
        ).classes("text-xs text-ardoise")

        ui.separator()
        ui.label("Informations à copier vers la nouvelle réservation").classes(
            "text-xs font-semibold text-ardoise uppercase tracking-wide"
        )
        with ui.column().classes("w-full gap-1"):
            case_client = (
                ui.checkbox(
                    f"Fiche client ({client_nom})" if a_client else "Fiche client (aucune)",
                    value=a_client,
                )
                .props("dense")
                .mark("separer-copier-client")
            )
            case_client.set_enabled(a_client)
            case_statut = (
                ui.checkbox(
                    f"Statut actuel ({STATUT_SEJOUR[statut_actuel].libelle})",
                    value=True,
                )
                .props("dense")
                .mark("separer-copier-statut")
            )
            case_occupant = (
                ui.checkbox(
                    f"Occupant, coordonnées et horaires ({nom_occ})"
                    if nom_occ
                    else "Occupant, coordonnées et horaires",
                    value=a_occupant,
                )
                .props("dense")
                .mark("separer-copier-occupant")
            )
            case_occupant.set_enabled(a_occupant)
            case_partenaire = (
                ui.checkbox(
                    f"Canal / partenaire ({partenaire})" if partenaire else "Canal / partenaire",
                    value=a_partenaire,
                )
                .props("dense")
                .mark("separer-copier-partenaire")
            )
            case_partenaire.set_enabled(a_partenaire)
            case_notes = (
                ui.checkbox("Notes (réservation, Info et internes)", value=a_notes)
                .props("dense")
                .mark("separer-copier-notes")
            )
            case_notes.set_enabled(a_notes)
            case_facturation = (
                ui.checkbox("Notes de facturation", value=a_facturation)
                .props("dense")
                .mark("separer-copier-facturation")
            )
            case_facturation.set_enabled(a_facturation)

        consommations_sejour = [
            conso
            for conso in donnees["consommations"]
            if conso.get("facture_id") is None and conso.get("chambre_id") == ligne["chambre_id"]
        ]
        case_conso: ui.checkbox | None = None
        if consommations_sejour:
            nb_conso = len(consommations_sejour)
            total_conso = sum(conso["montant"] for conso in consommations_sejour)
            autre_sejour_meme_chambre = any(
                item["id"] != ligne["id"] and item["chambre_id"] == ligne["chambre_id"] for item in donnees["lignes"]
            )
            ui.separator()
            case_conso = (
                ui.checkbox(
                    f"Transférer les consommations de la chambre {ligne['chambre_nom']} "
                    f"({nb_conso} ligne{'s' if nb_conso > 1 else ''} · {format_euros(total_conso)})",
                    value=not autre_sejour_meme_chambre,
                )
                .props("dense")
                .mark("separer-transferer-consommations")
            )
            if autre_sejour_meme_chambre:
                ui.label("Une autre ligne de cette réservation utilise aussi cette chambre.").classes(
                    "text-xs text-ardoise ml-7 -mt-1"
                )

        async def confirmer_separation(*, ouvrir_nouvelle: bool) -> None:
            nonlocal separation_sejour_en_cours
            if (
                separation_sejour_en_cours
                or suppression_sejour_en_cours
                or duplication_sejour_en_cours
                or enregistrement_en_cours
            ):
                ui.notify("Un séjour est en cours d'enregistrement. Réessayez dans un instant.", type="warning")
                return
            separation_sejour_en_cours = True
            dialogue_separation_sejour.close()
            try:
                resultat = await run_io(
                    separer_sejour,
                    int(ligne["id"]),
                    user_id,
                    copier_client=bool(case_client.value),
                    copier_statut=bool(case_statut.value),
                    copier_occupant=bool(case_occupant.value),
                    copier_partenaire=bool(case_partenaire.value),
                    copier_notes=bool(case_notes.value),
                    copier_facturation=bool(case_facturation.value),
                    transferer_consommations=bool(case_conso.value) if case_conso is not None else False,
                )
            except SejourInvalide as erreur:
                ui.notify(str(erreur), type="warning")
                await rafraichir_apres_sejours()
            else:
                if resultat is not None:
                    if ouvrir_nouvelle:
                        ui.notify(
                            f"Séjour séparé dans la réservation n° {resultat.reservation_id}",
                            type="positive",
                        )
                        ui.navigate.to(f"/reservations/{resultat.reservation_uuid}")
                        return
                    await rafraichir_apres_sejours()
                    tracer(
                        "Séjour",
                        f"Ch. {ligne['chambre_nom']}",
                        "Séparation",
                        f"-> Réservation n° {resultat.reservation_id}",
                    )
                    ui.notify(
                        f"Séjour séparé dans la réservation n° {resultat.reservation_id}",
                        type="positive",
                    )
            finally:
                separation_sejour_en_cours = False

        with ui.row().classes("w-full justify-end gap-2 pt-2 flex-wrap"):
            (
                ui.button("Annuler", on_click=dialogue_separation_sejour.close)
                .props("flat color=ardoise")
                .mark("annuler-separation-sejour")
            )
            (
                ui.button(
                    "Séparer",
                    icon="call_split",
                    on_click=lambda: confirmer_separation(ouvrir_nouvelle=False),
                )
                .props("outline color=primary")
                .mark("confirmer-separation-sejour")
            )
            (
                ui.button(
                    "Séparer et ouvrir",
                    icon="open_in_new",
                    on_click=lambda: confirmer_separation(ouvrir_nouvelle=True),
                )
                .props("color=primary")
                .mark("confirmer-separation-et-ouvrir")
            )

    async def apres_dialogue_ligne() -> None:
        await rafraichir_apres_sejours()
        if est_brouillon:
            await ouvrir_prochaine_chambre_manquante(alerte=False)

    async def ouvrir_etiquettes_sejour(ligne: dict) -> None:
        nonlocal sejour_etiquettes_id, etiquettes_catalogue
        if not est_brouillon:
            await purger_tout()
        catalogue = await run_io(lister_etiquettes)
        etiquettes_catalogue = catalogue or []
        sejour_etiquettes_id = ligne["id"]
        contenu_dialogue_etiquettes.refresh()
        dialogue_etiquettes.open()

    async def ajouter_etiquette_au_sejour(etiquette: dict) -> None:
        nonlocal etiquette_en_cours, etiquettes_catalogue
        if etiquette_en_cours or sejour_etiquettes_id is None:
            return
        ligne = next((item for item in donnees["lignes"] if item["id"] == sejour_etiquettes_id), None)
        if ligne is None:
            dialogue_etiquettes.close()
            return
        etiquette_en_cours = True
        try:
            if est_brouillon:
                actuelles = ligne.setdefault("etiquettes", [])
                if all(item["id"] != etiquette["id"] for item in actuelles):
                    actuelles.append({"id": etiquette["id"], "nom": etiquette["nom"], "couleur": etiquette["couleur"]})
                    actuelles.sort(key=lambda item: (item["nom"].casefold(), item["id"] or 0))
                dessiner_sejours()
                actualiser_entete()
            else:
                modifie = await run_io(
                    ajouter_etiquette_sejour,
                    sejour_etiquettes_id,
                    etiquette["id"],
                    user_id,
                )
                await recharger_donnees()
                dessiner_sejours()
                actualiser_entete()
                await historique.refresh()
                compter()
                if modifie:
                    tracer("Séjour", f"Ch. {ligne['chambre_nom']}", "Étiquette", f"Ajout : {etiquette['nom']}")
        except EtiquetteInvalide as erreur:
            ui.notify(str(erreur), type="warning")
            etiquettes_catalogue = await run_io(lister_etiquettes) or []
            if not est_brouillon:
                await recharger_donnees()
                dessiner_sejours()
                actualiser_entete()
        finally:
            etiquette_en_cours = False
            contenu_dialogue_etiquettes.refresh()

    async def retirer_etiquette_du_sejour(etiquette: dict) -> None:
        nonlocal etiquette_en_cours, etiquettes_catalogue
        if etiquette_en_cours or sejour_etiquettes_id is None:
            return
        ligne = next((item for item in donnees["lignes"] if item["id"] == sejour_etiquettes_id), None)
        if ligne is None:
            dialogue_etiquettes.close()
            return
        etiquette_en_cours = True
        try:
            if est_brouillon:
                ligne["etiquettes"] = [item for item in ligne.get("etiquettes", []) if item["id"] != etiquette["id"]]
                dessiner_sejours()
                actualiser_entete()
            else:
                modifie = await run_io(
                    retirer_etiquette_sejour,
                    sejour_etiquettes_id,
                    etiquette["id"],
                    user_id,
                )
                await recharger_donnees()
                dessiner_sejours()
                actualiser_entete()
                await historique.refresh()
                compter()
                if modifie:
                    tracer("Séjour", f"Ch. {ligne['chambre_nom']}", "Étiquette", f"Retrait : {etiquette['nom']}")
        except EtiquetteInvalide as erreur:
            ui.notify(str(erreur), type="warning")
            etiquettes_catalogue = await run_io(lister_etiquettes) or []
            if not est_brouillon:
                await recharger_donnees()
                dessiner_sejours()
                actualiser_entete()
        finally:
            etiquette_en_cours = False
            contenu_dialogue_etiquettes.refresh()

    @ui.refreshable
    def contenu_dialogue_etiquettes() -> None:
        ligne = next((item for item in donnees["lignes"] if item["id"] == sejour_etiquettes_id), None)
        if ligne is None:
            ui.label("Séjour introuvable.").classes("text-sm text-ardoise")
            return
        titre_chambre = "chambre à choisir" if ligne.get("chambre_id") is None else f"chambre {ligne['chambre_nom']}"
        ui.label(f"Étiquettes · {titre_chambre}").classes("text-base font-semibold")
        ui.label(f"{date_courte(ligne['date_debut'])} → {date_courte(ligne['date_fin'])}").classes(
            "text-xs text-ardoise -mt-2"
        )
        attribuees = ligne.get("etiquettes", [])
        ids_attribuees = {item["id"] for item in attribuees}
        ui.label("Étiquettes du séjour").classes("text-xs font-semibold text-ardoise uppercase tracking-wide")
        if not attribuees:
            ui.label("Aucune étiquette sur ce séjour.").classes("text-sm text-ardoise")
        else:
            with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                for etiquette in attribuees:
                    couleur = etiquette["couleur"]
                    texte = couleur_texte_lisible(couleur)
                    with (
                        ui.row()
                        .classes("items-center gap-1 pl-2.5 pr-1 py-0.5 rounded-full text-xs font-semibold")
                        .style(f"background-color: {couleur}; color: {texte};")
                    ):
                        ui.label(etiquette["nom"])
                        bouton_retirer = (
                            ui.button(
                                icon="close",
                                on_click=lambda etiquette=etiquette: retirer_etiquette_du_sejour(etiquette),
                            )
                            .props("flat dense round size=xs")
                            .style(f"color: {texte};")
                            .mark(f"retirer-etiquette-sejour-{etiquette['id']}")
                        )
                        bouton_retirer.props["aria-label"] = f"Retirer l'étiquette {etiquette['nom']}"
        ui.separator()
        ui.label("Ajouter une étiquette").classes("text-xs font-semibold text-ardoise uppercase tracking-wide")
        disponibles = [item for item in etiquettes_catalogue if item["id"] not in ids_attribuees]
        if not etiquettes_catalogue:
            with ui.column().classes("gap-1"):
                ui.label("Aucune étiquette configurée.").classes("text-sm text-ardoise")
                ui.link("Créer dans Paramètres → Étiquettes", CHEMIN_ETIQUETTES).classes(
                    "text-sm text-primary font-medium no-underline hover:underline"
                )
        elif not disponibles:
            ui.label("Toutes les étiquettes disponibles sont déjà attribuées.").classes("text-sm text-ardoise")
        else:
            with ui.column().classes("w-full gap-1 max-h-60 overflow-y-auto"):
                for etiquette in disponibles:
                    couleur = etiquette["couleur"]
                    texte = couleur_texte_lisible(couleur)
                    with ui.row().classes("w-full items-center justify-between gap-2 py-1"):
                        ui.label(etiquette["nom"]).classes("px-2.5 py-0.5 rounded text-xs font-semibold").style(
                            f"background-color: {couleur}; color: {texte};"
                        )
                        ui.button(
                            "Ajouter",
                            icon="add",
                            on_click=lambda etiquette=etiquette: ajouter_etiquette_au_sejour(etiquette),
                        ).props("flat dense color=primary").mark(f"ajouter-etiquette-sejour-{etiquette['id']}")
        with ui.row().classes("w-full justify-end pt-2"):
            ui.button("Fermer", on_click=dialogue_etiquettes.close).props("flat color=ardoise")

    async def ouvrir_taxes_sejour(ligne: dict) -> None:
        nonlocal sejour_taxes_id, taxes_catalogue
        if not est_brouillon:
            await purger_tout()
        taxes_catalogue = await run_io(lister_taxes_sejour, actives_seulement=True) or []
        sejour_taxes_id = ligne["id"]
        contenu_dialogue_taxes_sejour.refresh()
        dialogue_taxes_sejour.open()

    @ui.refreshable
    def contenu_dialogue_taxes_sejour() -> None:
        ligne = next((item for item in donnees["lignes"] if item["id"] == sejour_taxes_id), None)
        if ligne is None:
            ui.label("Séjour introuvable.").classes("text-sm text-ardoise")
            return
        titre_chambre = "chambre à choisir" if ligne.get("chambre_id") is None else f"chambre {ligne['chambre_nom']}"

        async def recalculer_taxes() -> None:
            nonlocal taxe_en_cours
            if taxe_en_cours:
                return
            taxe_en_cours = True
            try:
                await run_io(resynchroniser_taxes_sejour, ligne["id"], user_id)
                await rafraichir_apres_sejours()
            except TaxeSejourInvalide as erreur:
                ui.notify(str(erreur), type="warning")
            else:
                tracer("Séjour", f"Ch. {ligne['chambre_nom']}", "Taxe de séjour", "Recalcul par défaut")
                ui.notify("Taxe de séjour recalculée", type="positive")
            finally:
                taxe_en_cours = False
                contenu_dialogue_taxes_sejour.refresh()

        with ui.row().classes("w-full items-start justify-between gap-2"):
            with ui.column().classes("gap-0.5"):
                ui.label(f"Taxes de séjour · {titre_chambre}").classes("text-base font-semibold")
                ui.label(
                    f"{date_courte(ligne['date_debut'])} → {date_courte(ligne['date_fin'])} · "
                    f"{ligne['adultes']} ad., {ligne['enfants']} enf. · Total : {format_euros(ligne['taxe'])}"
                ).classes("text-xs text-ardoise tabular-nums")
            (
                ui.button("Recalculer par défaut", icon="refresh", on_click=recalculer_taxes)
                .props("flat dense color=primary")
                .mark("resynchroniser-taxes-sejour")
            )

        taxes = ligne.get("taxes_sejour", [])
        jours_sejour = jours_du_sejour(ligne)
        if not taxes:
            ui.label("Aucune taxe de séjour sur ce séjour.").classes("text-sm text-ardoise")
        else:
            with ui.column().classes("w-full gap-2 max-h-96 overflow-y-auto"):
                for taxe_ligne in taxes:
                    tid = taxe_ligne["id"]
                    est_forfait = taxe_ligne["mode_calcul"] is ModeCalculTaxeSejour.forfait_sejour
                    dates_selectionnees = set(taxe_ligne["dates"])
                    with ui.card().props("flat bordered").classes("w-full p-3 gap-2").mark(f"ligne-taxe-fiche-{tid}"):
                        with ui.row().classes("w-full items-center gap-2"):
                            ui.label(taxe_ligne["libelle"]).classes("text-sm font-semibold")
                            badge(
                                "Personnalisée" if not taxe_ligne["synchronisee"] else "Auto",
                                "ardoise" if not taxe_ligne["synchronisee"] else "positive",
                            )
                            ui.space()
                            ui.label(format_euros(taxe_ligne["montant"])).classes("text-sm font-semibold tabular-nums")

                            async def supprimer_ligne_taxe(
                                tid: int = tid, libelle: str = taxe_ligne["libelle"]
                            ) -> None:
                                nonlocal taxe_en_cours
                                if taxe_en_cours:
                                    return
                                taxe_en_cours = True
                                try:
                                    await run_io(supprimer_taxe_sejour_du_sejour, tid, user_id)
                                    await rafraichir_apres_sejours()
                                except TaxeSejourInvalide as erreur:
                                    ui.notify(str(erreur), type="warning")
                                else:
                                    tracer(
                                        "Séjour",
                                        f"Ch. {ligne['chambre_nom']}",
                                        "Taxe de séjour",
                                        f"Suppression : {libelle}",
                                    )
                                    ui.notify("Ligne de taxe supprimée", type="positive")
                                finally:
                                    taxe_en_cours = False
                                    contenu_dialogue_taxes_sejour.refresh()

                            (
                                ui.button(icon="delete", on_click=supprimer_ligne_taxe)
                                .props('flat dense round color=negative aria-label="Supprimer cette taxe"')
                                .mark(f"supprimer-taxe-fiche-{tid}")
                            )

                        with ui.row().classes("w-full items-end gap-2 flex-wrap"):
                            statut_sel = (
                                ui.select(
                                    {statut.value: LIBELLES_STATUT_TAXE[statut] for statut in StatutCollecteTaxe},
                                    label="Statut",
                                    value=taxe_ligne["statut_collecte"].value,
                                )
                                .classes("w-44")
                                .mark(f"statut-taxe-fiche-{tid}")
                            )
                            prix_inp = (
                                _champ_euros("Tarif unitaire", _euros(taxe_ligne["prix_unitaire_centimes"]))
                                .classes("w-32")
                                .mark(f"prix-taxe-fiche-{tid}")
                            )
                            qte_inp = (
                                ui.number(
                                    "Quantité" if est_forfait else "Qté / nuit",
                                    value=taxe_ligne["quantite"] if est_forfait else taxe_ligne["quantite_par_nuit"],
                                    min=0,
                                    precision=0,
                                    format="%d",
                                )
                                .classes("w-28")
                                .mark(f"{'quantite' if est_forfait else 'quantite-nuit'}-taxe-fiche-{tid}")
                            )
                        motif_inp = (
                            ui.input("Motif d'exonération", value=taxe_ligne["motif_exoneration"] or "")
                            .classes("w-full")
                            .mark(f"motif-taxe-fiche-{tid}")
                        )
                        motif_inp.bind_visibility_from(statut_sel, "value", value=StatutCollecteTaxe.exoneree.value)

                        cases_nuits: dict[date, ui.checkbox] = {}
                        if jours_sejour:
                            with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                                ui.label("Nuits :").classes("text-xs text-ardoise")
                                for jour in jours_sejour:
                                    cases_nuits[jour] = (
                                        ui.checkbox(f"{jour:%d/%m}", value=jour in dates_selectionnees)
                                        .props("dense")
                                        .mark(f"nuit-taxe-fiche-{tid}-{jour.isoformat()}")
                                    )

                        async def sauver_ligne_taxe(
                            tid: int = tid,
                            est_forfait: bool = est_forfait,
                            statut_sel: ui.select = statut_sel,
                            prix_inp: ui.number = prix_inp,
                            qte_inp: ui.number = qte_inp,
                            motif_inp: ui.input = motif_inp,
                            cases_nuits: dict[date, ui.checkbox] = cases_nuits,
                            libelle: str = taxe_ligne["libelle"],
                        ) -> None:
                            nonlocal taxe_en_cours
                            if taxe_en_cours:
                                return
                            prix = _prix_saisi(prix_inp.value)
                            if prix is None or prix < 0:
                                ui.notify("Indiquez un tarif unitaire valide", type="warning")
                                return
                            if (
                                qte_inp.value is None
                                or float(qte_inp.value) < 0
                                or not float(qte_inp.value).is_integer()
                            ):
                                ui.notify("Indiquez une quantité entière positive ou nulle", type="warning")
                                return
                            qte_val = int(qte_inp.value)
                            statut_val = StatutCollecteTaxe(statut_sel.value)
                            dates_choisies = [jour for jour, case in cases_nuits.items() if case.value]
                            taxe_en_cours = True
                            try:
                                modifie = await run_io(
                                    modifier_taxe_sejour_du_sejour,
                                    tid,
                                    prix_unitaire_centimes=prix,
                                    quantite=qte_val if est_forfait else INCHANGE,
                                    quantite_par_nuit=INCHANGE if est_forfait else qte_val,
                                    dates=dates_choisies if cases_nuits else INCHANGE,
                                    statut_collecte=statut_val,
                                    motif_exoneration=motif_inp.value or "",
                                    user_id=user_id,
                                )
                                await rafraichir_apres_sejours()
                            except TaxeSejourInvalide as erreur:
                                ui.notify(str(erreur), type="warning")
                            else:
                                if modifie:
                                    tracer(
                                        "Séjour",
                                        f"Ch. {ligne['chambre_nom']}",
                                        "Taxe de séjour",
                                        f"{libelle} ({LIBELLES_STATUT_TAXE[statut_val]})",
                                    )
                                    ui.notify("Taxe de séjour enregistrée", type="positive")
                            finally:
                                taxe_en_cours = False
                                contenu_dialogue_taxes_sejour.refresh()

                        with ui.row().classes("w-full justify-end"):
                            (
                                ui.button("Enregistrer", on_click=sauver_ligne_taxe)
                                .props("dense color=primary")
                                .mark(f"enregistrer-taxe-fiche-{tid}")
                            )

        ui.separator()
        ui.label("Ajouter une taxe au séjour").classes("text-xs font-semibold text-ardoise uppercase tracking-wide")
        if not taxes_catalogue:
            ui.label("Aucune taxe active dans le catalogue.").classes("text-sm text-ardoise")
        else:
            with ui.row().classes("w-full items-end gap-2 flex-wrap"):
                taxe_ajout_sel = (
                    ui.select(
                        {
                            item["id"]: f"{item['nom']} ({format_euros(item['prix_unitaire_centimes'])})"
                            for item in taxes_catalogue
                        },
                        label="Taxe du catalogue",
                        value=taxes_catalogue[0]["id"],
                    )
                    .classes("flex-1 min-w-48")
                    .mark("select-ajout-taxe-sejour")
                )
                statut_ajout_sel = (
                    ui.select(
                        {statut.value: LIBELLES_STATUT_TAXE[statut] for statut in StatutCollecteTaxe},
                        label="Statut",
                        value=StatutCollecteTaxe.a_collecter.value,
                    )
                    .classes("w-44")
                    .mark("statut-ajout-taxe-sejour")
                )
            motif_ajout_inp = ui.input("Motif d'exonération").classes("w-full").mark("motif-ajout-taxe-sejour")
            motif_ajout_inp.bind_visibility_from(statut_ajout_sel, "value", value=StatutCollecteTaxe.exoneree.value)

            async def ajouter_taxe_ligne() -> None:
                nonlocal taxe_en_cours
                if taxe_en_cours or taxe_ajout_sel.value is None:
                    return
                statut_val = StatutCollecteTaxe(statut_ajout_sel.value)
                taxe_en_cours = True
                try:
                    await run_io(
                        ajouter_taxe_sejour_au_sejour,
                        ligne["id"],
                        int(taxe_ajout_sel.value),
                        statut_collecte=statut_val,
                        motif_exoneration=motif_ajout_inp.value or "",
                        user_id=user_id,
                    )
                    await rafraichir_apres_sejours()
                except TaxeSejourInvalide as erreur:
                    ui.notify(str(erreur), type="warning")
                else:
                    tracer("Séjour", f"Ch. {ligne['chambre_nom']}", "Taxe de séjour", "Ajout manuel")
                    ui.notify("Taxe de séjour ajoutée", type="positive")
                finally:
                    taxe_en_cours = False
                    contenu_dialogue_taxes_sejour.refresh()

            with ui.row().classes("w-full justify-end"):
                (
                    ui.button("Ajouter", icon="add", on_click=ajouter_taxe_ligne)
                    .props("color=primary")
                    .mark("ajouter-taxe-fiche")
                )

        with ui.row().classes("w-full justify-end pt-2"):
            ui.button("Fermer", on_click=dialogue_taxes_sejour.close).props("flat color=ardoise")

    async def remplacer_consommation(identifiant: int, remplacer: bool) -> None:
        if remplacer:
            consommations_a_remplacer.add(identifiant)
        else:
            consommations_a_remplacer.discard(identifiant)
        await rafraichir_apres_consommations(reconstruire_lignes=False)

    if modifie_dossier:
        _recalculer_brouillon()

    with page(CHEMIN_RESERVATIONS_INTERNET if est_brouillon else ACTIF_DETAIL, "Fiche séjour", responsive=True):
        ouvrir_ligne = _dialogue_ligne(
            user_id,
            apres_dialogue_ligne,
            sur_enregistrer=modifier_ligne_brouillon if est_brouillon else modifier_ligne_existante,
            sur_supprimer=supprimer_ligne_brouillon if est_brouillon else supprimer_ligne_existante,
            estimer_taxe=estimer_taxe_locale,
            est_brouillon=est_brouillon,
            reservation_exclue_id=reservation_id if (est_brouillon and modifie_dossier) else None,
            lignes_brouillon=(lambda: donnees["lignes"]) if est_brouillon else None,
        )
        with (
            ui.dialog().mark("confirmation-annulation") as confirmation_annulation,
            ui.card().classes("w-[28rem] max-w-[95vw] gap-3 p-5"),
        ):
            ui.label("Annuler la réservation ?").classes("text-base font-semibold")
            ui.label("Elle passe au statut « Annulée » et ses chambres sont libérées sur le planning.").classes(
                "text-sm text-ardoise"
            )
            motif_annulation_input = ui.input("Motif (optionnel)").classes("w-full").mark("motif-annulation")

            async def _executer_annulation() -> None:
                confirmation_annulation.close()
                await annuler(motif_annulation_input.value)

            with ui.row().classes("w-full justify-end gap-2 pt-2"):
                ui.button("Retour", on_click=confirmation_annulation.close).props("flat color=ardoise")
                ui.button("Annuler la réservation", on_click=_executer_annulation).props("color=negative")

        def ouvrir_confirmation_annulation() -> None:
            motif_annulation_input.value = ""
            confirmation_annulation.open()

        with (
            ui.dialog().mark("confirmation-no-show") as confirmation_no_show,
            ui.card().classes("w-[28rem] max-w-[95vw] gap-3 p-5"),
        ):
            ui.label("Déclarer un no-show ?").classes("text-base font-semibold")
            ui.label(
                "La réservation passe au statut « No-show » et ses chambres sont libérées sur le planning."
            ).classes("text-sm text-ardoise")
            motif_no_show_input = ui.input("Motif (optionnel)").classes("w-full").mark("motif-no-show")

            async def _executer_no_show() -> None:
                confirmation_no_show.close()
                await passer_no_show(motif_no_show_input.value)

            with ui.row().classes("w-full justify-end gap-2 pt-2"):
                ui.button("Retour", on_click=confirmation_no_show.close).props("flat color=ardoise")
                ui.button("Déclarer no-show", on_click=_executer_no_show).props("color=secondary").mark(
                    "confirmer-no-show"
                )

        def ouvrir_confirmation_no_show() -> None:
            motif_no_show_input.value = ""
            confirmation_no_show.open()

        with (
            ui.dialog().mark("confirmation-reprise-conflit") as confirmation_reprise_conflit,
            ui.card().classes("w-[30rem] max-w-[95vw] gap-3 p-5"),
        ):
            ui.label("Conflit de disponibilité").classes("text-base font-semibold")
            ui.label("Une ou plusieurs chambres de cette réservation sont déjà occupées ou bloquées :").classes(
                "text-sm text-ardoise"
            )
            liste_conflits_reprise = ui.column().classes("w-full gap-1 text-sm text-slate-800")

            async def _confirmer_reprise_conflit() -> None:
                confirmation_reprise_conflit.close()
                await reprendre()

            with ui.row().classes("w-full justify-end gap-2 pt-2"):
                ui.button("Retour", on_click=confirmation_reprise_conflit.close).props("flat color=ardoise")
                ui.button("Forcer la reprise", on_click=_confirmer_reprise_conflit).props("color=warning").mark(
                    "confirmer-reprise-conflit"
                )
        confirmation_abandon = (
            _confirmation(
                "Abandonner l'import ?",
                "Les modifications Channel Manager seront abandonnées."
                if modifie_dossier
                else "La réservation n'a pas encore été enregistrée en base.",
                "Abandonner",
                partir,
            )
            if est_brouillon
            else None
        )
        confirmation_suppression_sejour = _confirmation(
            "Supprimer ce séjour ?",
            "Le total de la réservation sera recalculé.",
            "Supprimer",
            supprimer_un_sejour,
        ).mark("confirmation-suppression-sejour")
        confirmation_suppression_consommation = _confirmation(
            "Supprimer cette consommation ?",
            "Le total de la réservation sera recalculé.",
            "Supprimer",
            supprimer_une_consommation,
        ).mark("confirmation-suppression-consommation")
        confirmation_suppression_reglement = _confirmation(
            "Supprimer ce règlement ?",
            "Le solde de la réservation sera recalculé.",
            "Supprimer",
            supprimer_un_reglement,
        ).mark("confirmation-suppression-reglement")
        confirmation_delier_client = _confirmation(
            "Délier le client ?",
            "La réservation ne sera plus rattachée à aucune fiche client.",
            "Délier",
            delier_le_client,
        ).mark("confirmation-delier-client")
        with ui.dialog().mark("dialogue-etiquettes-sejour") as dialogue_etiquettes:
            with ui.card().classes("w-[30rem] max-w-full gap-3 p-5"):
                contenu_dialogue_etiquettes()
        with ui.dialog().mark("dialogue-taxes-sejour") as dialogue_taxes_sejour:
            with ui.card().classes("w-[42rem] max-w-full gap-3 p-5"):
                contenu_dialogue_taxes_sejour()
        with ui.dialog().mark("dialogue-duplication") as dialogue_duplication:
            carte_duplication = ui.card().classes("w-[36rem] max-w-[95vw] gap-4 p-4 sm:p-5")

        async def ouvrir_duplication() -> None:
            nonlocal ouverture_duplication_en_cours
            if est_brouillon or duplication_en_cours or ouverture_duplication_en_cours:
                return
            ouverture_duplication_en_cours = True
            try:
                await purger_tout()
                catalogue = await run_io(_catalogue_chambres) if donnees["lignes"] else None
                if carte_duplication.is_deleted:
                    return
                if donnees["lignes"] and (catalogue is None or not catalogue[0]):
                    ui.notify("Ajoutez d'abord une chambre", type="warning")
                    return
                options_ch = catalogue[0] if catalogue is not None else {}
                nom_affiche = (
                    (str(valeurs.get("nom_occupant") or "")).strip()
                    or (str(valeurs.get("nom") or "")).strip()
                    or client_nom
                    or "Aucun client"
                )
                carte_duplication.clear()
                with carte_duplication:
                    _remplir_dialogue_duplication(
                        dialogue_duplication,
                        reservation_id=reservation_id,
                        user_id=user_id,
                        nom_affiche=nom_affiche,
                        donnees=donnees,
                        options_chambres=options_ch,
                        valeurs=valeurs,
                        en_cours_getter=lambda: duplication_en_cours,
                        en_cours_setter=definir_duplication_en_cours,
                    )
                dialogue_duplication.open()
            finally:
                ouverture_duplication_en_cours = False
        with ui.dialog().mark("dialogue-separation-sejour") as dialogue_separation_sejour:
            with ui.card().classes("w-[34rem] max-w-[95vw] gap-3 p-5"):
                contenu_dialogue_separation_sejour()
        with ui.dialog().mark("dialogue-modifications") as dialogue_modifications:
            with ui.card().classes("w-[56rem] max-w-[95vw] p-0 gap-0 overflow-hidden") as carte_modifications:
                with ui.row().classes(
                    "w-full items-center justify-between gap-2 px-5 py-3 border-b border-slate-200 bg-slate-50"
                ):
                    ui.label("Journal des modifications").classes("text-base font-semibold")
                    (
                        ui.button(icon="close", on_click=dialogue_modifications.close)
                        .props('flat round dense color=ardoise aria-label="Fermer"')
                        .mark("fermer-modifications")
                    )
                with _barre_saisie(haut=True):
                    note = (
                        ui.input("Ajouter une note au journal")
                        .classes("w-full sm:flex-1")
                        .on("keydown.enter", noter)
                    )
                    bouton_note = ui.button("Ajouter la note", icon="edit_note", on_click=noter).classes(
                        "w-full sm:w-auto"
                    )
                    bouton_note.set_enabled(not est_brouillon)
                with ui.element("div").classes("w-full max-h-[65vh] overflow-y-auto"):
                    historique()
                with ui.row().classes("w-full justify-end px-5 py-3 border-t border-slate-200 bg-slate-50"):
                    ui.button("Fermer", on_click=dialogue_modifications.close).props("flat color=ardoise")
        carte_modifications.set_visibility(False)
        dialogue_modifications.on_value_change(lambda e: carte_modifications.set_visibility(bool(e.value)))

        async def ouvrir_modifications() -> None:
            if not est_brouillon:
                await purger_tout()
            dialogue_modifications.open()

        ouvrir_clients.append(_dialogue_clients(appliquer_client))
        with ui.card().props("flat bordered").classes("w-full rounded-lg p-0 gap-0 fiche-conteneur min-w-0"):
            vue_entete = _entete(
                donnees,
                abandonner if est_brouillon else partir,
                ouvrir_modifications,
                statut_entete,
                afficher_ctrl_z=not est_brouillon,
                aide_checkin=aide_checkin,
            )
            entete_refs.append(vue_entete)
            rafraichir_ctrl_z()
            bandeaux_statut()
            if modifie_dossier:
                ancien_rcode = modification_internet.dossier[1]
                with ui.column().classes("w-full gap-1 px-6 py-3 bg-amber-50"):
                    ui.label(f"Modification Channel Manager · {ancien_rcode} → {rcode_brouillon}").classes(
                        "font-medium"
                    )
                    if any(ligne["origine_inconnue"] for ligne in consommations_conservees):
                        ui.label("Vérifiez les lignes à reprendre dans l’onglet Consommations.").classes("text-sm")
            with ui.element("div").classes("w-full fiche-grille-haute"):
                with ui.column().classes("gap-3 fiche-col-client"):
                    with (
                        ui.card()
                        .props("flat bordered")
                        .classes("w-full rounded-lg p-4 gap-3")
                        .mark("carte-client-reservation")
                    ):
                        ui.label("OCCUPANT (RÉSERVATION)").classes(
                            "text-[11px] font-semibold tracking-wider text-ardoise uppercase"
                        )
                        with ui.row().classes("w-full items-center gap-1 no-wrap"):
                            occupant = (
                                ui.input("Occupant (planning)", placeholder="Nom sur le planning")
                                .bind_value(valeurs, "nom_occupant")
                                .on("blur", lambda: sauver_champ("nom_occupant"))
                                .on("keydown.enter", lambda: sauver_champ("nom_occupant"))
                                .classes("flex-1")
                                .mark("occupant-reservation")
                            )
                            loupe = (
                                ui.button(icon="search", on_click=ouvrir_recherche_client)
                                .props("flat round dense color=primary")
                                .mark("loupe-occupant")
                            )
                            loupe.tooltip("Rechercher ce nom dans le répertoire client")
                            _pastille_checkin(aide_checkin, 2, classes="ml-1")
                        with ui.element("div").classes("w-full fiche-grille-duo"):
                            telephone_occupant = (
                                ui.input("Tél. résa")
                                .bind_value(valeurs, "telephone_occupant")
                                .on("blur", lambda: sauver_champ("telephone_occupant"))
                                .on("keydown.enter", lambda: sauver_champ("telephone_occupant"))
                                .mark("telephone-reservation")
                            )
                            email_occupant = (
                                ui.input("Email résa")
                                .bind_value(valeurs, "email_occupant")
                                .on("blur", lambda: sauver_champ("email_occupant"))
                                .on("keydown.enter", lambda: sauver_champ("email_occupant"))
                                .mark("email-reservation")
                            )
                        with ui.element("div").classes("w-full fiche-grille-duo"):
                            heure_check_in = (
                                _champ_heure(valeurs, "heure_check_in", "heure-check-in", sauver_champ)
                                .props(f'label="{CHAMPS_FICHE["heure_check_in"][1]}"')
                                .classes(replace="w-full")
                            )
                            heure_check_out = (
                                _champ_heure(valeurs, "heure_check_out", "heure-check-out", sauver_champ)
                                .props(f'label="{CHAMPS_FICHE["heure_check_out"][1]}"')
                                .classes(replace="w-full")
                            )
                        champs.update(
                            {
                                "nom_occupant": occupant,
                                "rechercher_client": loupe,
                                "telephone_occupant": telephone_occupant,
                                "email_occupant": email_occupant,
                                "heure_check_in": heure_check_in,
                                "heure_check_out": heure_check_out,
                            }
                        )

                        ui.separator()

                        @ui.refreshable
                        def section_client() -> None:
                            with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                                with ui.row().classes("items-center gap-2"):
                                    ui.label("FICHE CLIENT").classes(
                                        "text-[11px] font-semibold tracking-wider text-ardoise uppercase"
                                    )
                                    if client_id is not None:
                                        (
                                            ui.badge(f"n° {client_id}")
                                            .props("color=primary-soft text-color=primary")
                                            .classes("px-2 py-0.5 text-xs font-semibold")
                                            .mark("client-sejour-id")
                                        )
                                if client_id is not None:
                                    bouton_copier = (
                                        ui.button(
                                            "Copier tél/email",
                                            icon="content_copy",
                                            on_click=copier_coordonnees_vers_client,
                                        )
                                        .props(
                                            "outline dense no-caps size=sm color=primary "
                                            'aria-label="Copier tél et email résa vers le client"'
                                        )
                                        .tooltip("Copier Tél. résa et Email résa vers la fiche client")
                                        .mark("copier-coordonnees-client")
                                    )
                                    champs["copier_coordonnees_client"] = bouton_copier
                                    with ui.row().classes("items-center gap-0.5"):
                                        bouton_delier = (
                                            ui.button(icon="link_off", on_click=confirmation_delier_client.open)
                                            .props('flat dense round color=negative aria-label="Délier le client"')
                                            .tooltip("Délier le client")
                                            .mark("delier-client")
                                        )
                                        champs["delier_client"] = bouton_delier

                            if client_id is None:
                                for cle in (
                                    "nom",
                                    "pays",
                                    "telephone",
                                    "email",
                                    "adresse",
                                    "delier_client",
                                    "copier_coordonnees_client",
                                ):
                                    champs.pop(cle, None)
                                with (
                                    ui.column()
                                    .classes(
                                        "w-full items-center gap-2 p-3 rounded-lg border border-dashed "
                                        "border-slate-300 bg-slate-50 text-center"
                                    )
                                    .mark("client-vide")
                                ):
                                    ui.label("Aucune fiche client rattachée.").classes("text-xs text-ardoise")
                                    champs["lier_client"] = (
                                        ui.button(
                                            "Choisir ou créer un client",
                                            icon="person_search",
                                            on_click=ouvrir_recherche_client,
                                        )
                                        .props("outline dense color=primary")
                                        .mark("lier-client")
                                    )
                                verrouiller_client()
                                return

                            champs.pop("lier_client", None)
                            nom_cli = (
                                ui.input("Nom", placeholder="Nom du client")
                                .bind_value(valeurs, "nom")
                                .on("blur", lambda: sauver_champ("nom"))
                                .on("keydown.enter", lambda: sauver_champ("nom"))
                                .classes("w-full")
                                .mark("nom-client")
                            )
                            pays_cli = (
                                ui.input("Pays de nat.", autocomplete=PAYS_COURANTS)
                                .bind_value(valeurs, "pays")
                                .on("blur", lambda: sauver_champ("pays"))
                                .on("keydown.enter", lambda: sauver_champ("pays"))
                                .classes("w-full")
                                .mark("pays-client")
                            )
                            with ui.element("div").classes("w-full fiche-grille-duo"):
                                tel_cli = (
                                    ui.input("Téléphone")
                                    .bind_value(valeurs, "telephone")
                                    .on("blur", lambda: sauver_champ("telephone"))
                                    .on("keydown.enter", lambda: sauver_champ("telephone"))
                                    .mark("telephone-client")
                                )
                                email_cli = (
                                    ui.input("Email")
                                    .bind_value(valeurs, "email")
                                    .on("blur", lambda: sauver_champ("email"))
                                    .on("keydown.enter", lambda: sauver_champ("email"))
                                    .mark("email-client")
                                )
                            adresse_cli = (
                                ui.textarea("Adresse")
                                .bind_value(valeurs, "adresse")
                                .on("blur", lambda: sauver_champ("adresse"))
                                .props("rows=3")
                                .classes("w-full")
                                .mark("adresse-client")
                            )
                            champs.update(
                                {
                                    "nom": nom_cli,
                                    "pays": pays_cli,
                                    "telephone": tel_cli,
                                    "email": email_cli,
                                    "adresse": adresse_cli,
                                }
                            )
                            verrouiller_client()

                        section_client()
                with ui.column().classes("gap-0 fiche-col-onglets"):
                    async def sur_changement_onglet_contacts(evenement) -> None:
                        await sauver_champs_modifies()
                        nom_onglet = str(getattr(evenement, "value", "") or "")
                        await echanges_ctrl.sur_changement_onglet(nom_onglet)
                        if whatsapp_ctrl is not None:
                            await whatsapp_ctrl.sur_changement_onglet(nom_onglet)

                    champs.update(
                        _onglets_contacts(
                            valeurs,
                            sauver_champ,
                            sur_changement_onglet_contacts,
                            rcode=donnees["reservation"]["rcode"],
                            notes_internes=donnees["reservation"]["notes_internes"],
                            echanges_vue=echanges_ctrl.vue,
                            whatsapp_vue=whatsapp_ctrl.vue if whatsapp_ctrl is not None else None,
                            reservations_client_vue=reservations_client_vue,
                            aide_checkin=aide_checkin,
                        )
                    )
            actualiser_onglet_reservations_client()
            ui.timer(0, echanges_ctrl.precharger, once=True)
            verrouiller_client()

            with ui.column().classes("w-full gap-0 border-t border-slate-200"):
                with (
                    ui.tabs(value="reservations")
                    .props(
                        "dense align=left no-caps inline-label outside-arrows mobile-arrows "
                        "active-color=primary indicator-color=primary"
                    )
                    .classes("w-full px-3 text-ardoise border-b border-slate-200")
                    .mark("onglets-fiche") as onglets
                ):
                    onglets_comptes: dict[str, ui.tab] = {}
                    for cle, (libelle, icone) in ONGLETS_COMPTES.items():
                        with ui.tab(cle, libelle, icon=icone).mark(f"onglet-{cle}") as onglet_compte:
                            _pastille_checkin(aide_checkin, _ETAPE_ONGLET_COMPTES[cle], classes="ml-1.5")
                        onglets_comptes[cle] = onglet_compte
                    with ui.tab("facturation", "Facturation", icon="receipt_long").mark(
                        "onglet-facturation"
                    ) as onglet_facturation:
                        _pastille_checkin(aide_checkin, 7, marque="etape-checkin-7-onglet", classes="ml-1.5")
                champs["onglet_facturation"] = onglet_facturation
                actualiser_pastille_facturation()
                compter()
                with ui.tab_panels(onglets, value="reservations", animated=False).classes("w-full"):
                    with ui.tab_panel("reservations").classes("p-0 relative"):
                        with ui.element("div").classes("w-full overflow-x-auto"):
                            corps_persiste, corps_brouillon, pied_lignes = _tableau_lignes()

                        def dessiner_persiste() -> None:
                            _remplir_persiste(
                                corps_persiste,
                                donnees["lignes"],
                                modifier_ligne,
                                dupliquer_un_sejour,
                                demander_suppression_sejour,
                                brouillon is None,
                                basculer_arrivee,
                                ouvrir_etiquettes_sejour,
                                None if est_brouillon else ouvrir_taxes_sejour,
                                None if est_brouillon else ouvrir_separation_sejour,
                            )

                        dessiner_sejours = dessiner_persiste

                        async def basculer_arrivee(ligne: dict, arrive: bool) -> None:
                            if bool(ligne.get("arrive")) == arrive:
                                return
                            if est_brouillon:
                                ligne["arrive"] = arrive
                                return
                            await run_io(definir_arrivee_sejour, int(ligne["id"]), arrive)
                            ligne["arrive"] = arrive

                        def dessiner_pied() -> None:
                            pied_lignes.clear()
                            if brouillon is None:
                                with pied_lignes:
                                    _lien_ajout(ajouter_ligne)

                        def fermer_brouillon() -> None:
                            nonlocal brouillon
                            brouillon = None
                            corps_brouillon.clear()
                            dessiner_pied()

                        def annuler_brouillon() -> None:
                            if enregistrement_en_cours:
                                return
                            fermer_brouillon()
                            dessiner_persiste()

                        async def ajouter_ligne() -> None:
                            nonlocal brouillon, ajout_en_cours
                            if (
                                brouillon is not None
                                or ajout_en_cours
                                or enregistrement_en_cours
                                or duplication_sejour_en_cours
                                or separation_sejour_en_cours
                            ):
                                return
                            ajout_en_cours = True
                            try:
                                options, types_par_chambre, types = await run_io(_catalogue_chambres)
                                if enregistrement_en_cours or duplication_sejour_en_cours or separation_sejour_en_cours:
                                    return
                                if not options:
                                    ui.notify("Ajoutez d'abord une chambre", type="warning")
                                    return
                                debut = donnees["debut"] or aujourd_hui_hotel()
                                brouillon = _monter_brouillon(
                                    corps_brouillon,
                                    options,
                                    types_par_chambre,
                                    types,
                                    debut,
                                    donnees["fin"] or debut + timedelta(days=1),
                                    enregistrer=enregistrer_brouillon,
                                    annuler=annuler_brouillon,
                                    estimer_taxe=estimer_taxe_locale,
                                )
                                dessiner_persiste()
                                dessiner_pied()
                            finally:
                                ajout_en_cours = False

                        async def enregistrer_brouillon() -> None:
                            nonlocal enregistrement_en_cours
                            if (
                                brouillon is None
                                or enregistrement_en_cours
                                or duplication_sejour_en_cours
                                or separation_sejour_en_cours
                            ):
                                return
                            enregistrement_en_cours = True
                            nouveau_sejour_id: int | None = None
                            try:
                                champs_ligne = _lire_brouillon(brouillon)
                                if est_brouillon:
                                    chambre_id = champs_ligne["chambre_id"]
                                    type_chambre_id = champs_ligne["type_chambre_id"]
                                    catalogue = await run_io(lister_chambres)
                                    chambre_info = next((c for c in catalogue if c["id"] == chambre_id), None)
                                    prochain_id = min((ligne["id"] for ligne in donnees["lignes"]), default=0) - 1
                                    nb_nuits = nuits(champs_ligne["date_debut"], champs_ligne["date_fin"])
                                    nom_chambre = chambre_info["nom"] if chambre_info is not None else str(chambre_id)
                                    donnees["lignes"].append(
                                        {
                                            **champs_ligne,
                                            "id": prochain_id,
                                            "chambre_nom": nom_chambre,
                                            "type_chambre": brouillon.type_chambre.options.get(type_chambre_id),
                                            "chambre_manquante": False,
                                            "etiquettes": [],
                                            "nuits": nb_nuits,
                                            "taxe": estimer_taxe_locale(
                                                champs_ligne["date_debut"],
                                                champs_ligne["date_fin"],
                                                champs_ligne["adultes"],
                                                champs_ligne["enfants"],
                                            ),
                                            "montant": montant_ligne(champs_ligne["prix_nuit_centimes"], nb_nuits),
                                        }
                                    )
                                else:
                                    nouveau_sejour_id = await run_io(
                                        ajouter_sejour,
                                        reservation_id,
                                        user_id=user_id,
                                        **champs_ligne,
                                    )
                            except SejourInvalide as erreur:
                                ui.notify(str(erreur), type="warning")
                            else:
                                fermer_brouillon()
                                await rafraichir_apres_sejours()
                                if nouveau_sejour_id is not None:
                                    ajoute = next(
                                        (item for item in donnees["lignes"] if item["id"] == nouveau_sejour_id),
                                        None,
                                    )
                                    if ajoute is not None:
                                        tracer(
                                            "Séjour",
                                            f"Ch. {ajoute['chambre_nom']}",
                                            "Ajout",
                                            f"{date_courte(ajoute['date_debut'])} -> {date_courte(ajoute['date_fin'])} "
                                            f"({format_euros(ajoute['prix_nuit_centimes'])}/nuit)",
                                        )
                                ui.notify("Ligne ajoutée", type="positive")
                            finally:
                                enregistrement_en_cours = False

                        dessiner_persiste()
                        dessiner_pied()
                    with ui.tab_panel("consommations").classes("p-0"):
                        with ui.element("div").classes("w-full overflow-x-auto"):
                            consommations()
                        if consommations_conservees:
                            with ui.column().classes("w-full gap-1 px-5 py-3 border-t border-slate-200"):
                                ui.label("Consommations du dossier existant").classes("font-medium")
                                if any(ligne["origine_inconnue"] for ligne in consommations_conservees):
                                    ui.label(
                                        "Cochez les lignes qui provenaient de l’ancienne réservation Channel Manager. "
                                        "La confirmation les remplacera par les suppléments affichés ci-dessus."
                                    ).classes("text-sm")
                                for ligne in consommations_conservees:
                                    libelle = f"{ligne['libelle']} · {format_euros(ligne['montant'])}"
                                    if ligne["origine_inconnue"]:
                                        ui.checkbox(
                                            libelle,
                                            on_change=lambda e, identifiant=ligne["id"]: remplacer_consommation(
                                                identifiant, e.value
                                            ),
                                        ).mark(f"reprendre-consommation-{ligne['id']}")
                                    else:
                                        ui.label(libelle).classes("text-sm")
                        with _barre_saisie():
                            produit_choisi = (
                                ui.select(
                                    {produit.id: produit.nom for produit in produits_vente},
                                    label="Produit",
                                    with_input=True,
                                )
                                .classes("w-full sm:w-64 fiche-saisie-champ")
                                .mark("produit-consommation")
                            )
                            bouton_consommation = (
                                ui.button("Ajouter", icon="add", on_click=ajouter_une_consommation)
                                .classes("w-full sm:w-auto fiche-saisie-bouton")
                                .mark("ajouter-consommation")
                            )
                        onglets.on_value_change(sur_changement_onglet)
                    with ui.tab_panel("reglements").classes("p-0"):
                        totaux()
                        with ui.element("div").classes("w-full overflow-x-auto"):
                            reglements()
                        with _barre_saisie():
                            mode = (
                                ui.select({}, label="Mode")
                                .classes("w-full sm:w-56 fiche-saisie-champ")
                                .mark("mode-reglement")
                            )
                            montant_reglement = (
                                _champ_euros(
                                    "Montant",
                                    _euros(max(donnees["totaux"].solde, 0)),
                                    fleches=False,
                                    autoriser_negatif=True,
                                )
                                .classes("w-full sm:w-36 fiche-saisie-champ")
                                .mark("montant-reglement")
                            )
                            bouton_reglement = (
                                ui.button(
                                    "Enregistrer le règlement", icon="add", on_click=ajouter_un_reglement
                                )
                                .classes("w-full sm:w-auto fiche-saisie-bouton")
                                .mark("ajouter-reglement")
                            )
                            aucun_mode_reglement = ui.label("Aucun mode de paiement actif.").classes(
                                "text-sm text-ardoise"
                            )
                            synchroniser_modes_reglement()
                        if not est_brouillon and not modifie_dossier and etat_paiements_en_ligne is not None:
                            rafraichir_paiements = monter_bloc_paiements_en_ligne(
                                reservation_id=reservation_id,
                                obtenir_solde_centimes=lambda: donnees["totaux"].solde,
                                obtenir_email_client=lambda: str(
                                    valeurs.get("email_occupant") or valeurs.get("email") or ""
                                ).strip(),
                                est_admin=est_admin_echanges,
                                user_id=user_id,
                                fuseau=fuseau_echanges,
                                apres_changement_reglements=rafraichir_apres_reglements,
                                apres_changement_historique=rafraichir_historique_paiements,
                                donnees_initiales=etat_paiements_en_ligne,
                            )

                            async def _sur_evenement_paiement_fiche(evt: dict) -> None:
                                if evt.get("reservation_id") == reservation_id:
                                    await rafraichir_paiements()

                            enregistrer_hook_paiement_client(_sur_evenement_paiement_fiche)
                    with ui.tab_panel("facturation").classes("p-4"):
                        infos_facture()
                        zone_facturation = (
                            ui.textarea(label="Notes de facturation")
                            .bind_value(valeurs, "facturation")
                            .on("blur", lambda: sauver_champ("facturation"))
                            .props("rows=4")
                            .classes("w-full")
                            .on_value_change(lambda _: actualiser_pastille_facturation())
                            .mark("facturation-reservation")
                        )
                        if modifie_dossier:
                            zone_facturation.props("readonly")
                        champs["facturation"] = zone_facturation
            with ui.row().classes(
                "w-full items-center gap-2 bg-white border-t border-slate-200 rounded-b-lg fiche-pied-actions"
            ):
                actions()
                ui.space().classes("fiche-pied-espace")
                if est_brouillon:
                    ui.label("Ctrl+S confirme · Échap abandonne").classes("text-xs text-slate-400 mr-2")
                    ui.button("Confirmer", icon="check", on_click=confirmer)
                    ui.button("Abandon", on_click=abandonner).props("flat color=ardoise")
                else:
                    ui.label("Enregistrement automatique").classes("text-xs text-slate-400")

        if est_brouillon and any(ligne.get("chambre_id") is None for ligne in donnees["lignes"]):
            ui.timer(0.1, lambda: ouvrir_prochaine_chambre_manquante(alerte=True), once=True)


def _libelle_statut(valeur: object) -> str:
    if valeur is None or valeur == "":
        return "—"
    try:
        return STATUT_SEJOUR[StatutReservation(str(valeur))].libelle
    except ValueError:
        return str(valeur)


def _texte_compact(valeur: object, limite: int = 36) -> tuple[str, bool]:
    brut = "" if valeur is None else str(valeur).strip()
    if not brut:
        return "—", False
    multiligne = "\n" in brut or "\r" in brut
    lignes = [" ".join(segment.split()) for segment in brut.splitlines()]
    compact = " ↵ ".join(segment for segment in lignes if segment) or "—"
    if len(compact) > limite:
        return f"{compact[: limite - 1]}…", True
    return compact, multiligne


def _transition_texte(avant: object, apres: object) -> tuple[str, str | None]:
    court_avant, replie_avant = _texte_compact(avant)
    court_apres, replie_apres = _texte_compact(apres)
    detail = None
    if replie_avant or replie_apres:
        complet_avant = ("" if avant is None else str(avant).strip()) or "—"
        complet_apres = ("" if apres is None else str(apres).strip()) or "—"
        detail = f"Avant : {complet_avant}\nAprès : {complet_apres}"
    return f"{court_avant} -> {court_apres}", detail


def _tracer_modification_sejour(
    tracer: Callable[..., None],
    avant: dict,
    apres: dict,
) -> None:
    cible = f"Ch. {avant['chambre_nom']}"
    if avant["chambre_id"] != apres["chambre_id"]:
        tracer("Séjour", cible, "Chambre", f"{avant['chambre_nom']} -> {apres['chambre_nom']}")
    if avant.get("type_chambre_id") != apres.get("type_chambre_id"):
        tracer(
            "Séjour",
            cible,
            "Type",
            f"{avant.get('type_chambre') or '—'} -> {apres.get('type_chambre') or '—'}",
        )
    if avant["date_debut"] != apres["date_debut"]:
        tracer("Séjour", cible, "Début", f"{date_courte(avant['date_debut'])} -> {date_courte(apres['date_debut'])}")
    if avant["date_fin"] != apres["date_fin"]:
        tracer("Séjour", cible, "Fin", f"{date_courte(avant['date_fin'])} -> {date_courte(apres['date_fin'])}")
    if avant["prix_nuit_centimes"] != apres["prix_nuit_centimes"]:
        tracer(
            "Séjour",
            cible,
            "Prix/nuit",
            f"{format_euros(avant['prix_nuit_centimes'])} -> {format_euros(apres['prix_nuit_centimes'])}",
        )
    montant_avant, montant_apres = avant.get("montant_total_centimes"), apres.get("montant_total_centimes")
    if montant_avant != montant_apres:
        tracer("Séjour", cible, "Prix total", f"{format_euros(avant['montant'])} -> {format_euros(apres['montant'])}")
    if avant["adultes"] != apres["adultes"]:
        tracer("Séjour", cible, "Adultes", f"{avant['adultes']} -> {apres['adultes']}")
    if avant["enfants"] != apres["enfants"]:
        tracer("Séjour", cible, "Enfants", f"{avant['enfants']} -> {apres['enfants']}")
    if (avant.get("nom_client") or None) != (apres.get("nom_client") or None):
        transition, detail = _transition_texte(avant.get("nom_client"), apres.get("nom_client"))
        tracer("Séjour", cible, "Occupant", transition, detail=detail)


def _remplir_menu_ctrl_z(conteneur: ui.column, entrees: list[EntreeCtrlZ]) -> None:
    conteneur.clear()
    with conteneur:
        if not entrees:
            ui.label("Aucune modification dans cette session.").classes("px-3 py-3 text-xs text-ardoise")
            return
        for index, entree in enumerate(reversed(entrees)):
            ligne = (
                ui.label(entree.texte)
                .classes("w-full px-3 py-1.5 text-xs text-slate-700 tabular-nums whitespace-nowrap")
                .mark(f"entree-ctrl-z-{index}")
            )
            if entree.detail:
                ligne.tooltip(entree.detail)


def _code_statut(valeur: object) -> str:
    if isinstance(valeur, StatutReservation):
        return valeur.value
    return "" if valeur is None else str(valeur)


def _valeur_affichee(valeur: object) -> object:
    if valeur is None:
        return ""
    if isinstance(valeur, StatutReservation):
        return valeur.value
    return valeur


def _champs(fiche: dict) -> dict:
    sources = {Client: fiche["client"], Reservation: fiche["reservation"]}
    return {cle: sources[modele][cle] for cle, (modele, _) in CHAMPS_FICHE.items()}


def _styliser_select_statut(select_statut: ui.select, statut: StatutReservation | str | None) -> None:
    if statut is None:
        return
    valeur = StatutReservation(str(statut))
    select_statut.props(remove="bg-color color")
    if valeur == StatutReservation.confirmee:
        select_statut.props("bg-color=negative color=negative")
        select_statut.classes(
            replace=(
                "w-44 rounded font-semibold shadow-sm ring-2 ring-negative/40 "
                "[&_.q-field__native]:text-white [&_.q-field__native]:font-semibold "
                "[&_.q-field__append]:text-white"
            )
        )
    elif valeur == StatutReservation.en_cours:
        select_statut.props("bg-color=positive-soft color=positive")
        select_statut.classes(
            replace="w-44 rounded [&_.q-field__native]:text-positive [&_.q-field__native]:font-semibold"
        )
    else:
        select_statut.classes(replace="w-44")


def _texte_details_entete(fiche: dict, *, partenaire_saisi: str | None = None) -> str:
    details = ["Nouvelle réservation Channel Manager" if fiche["id"] is None else f"Réservation n° {fiche['id']}"]
    if fiche["debut"]:
        nombre = nuits(fiche["debut"], fiche["fin"])
        details.append(f"du {date_courte(fiche['debut'])} au {date_courte(fiche['fin'])}")
        details.append(f"{nombre} nuit{'s' if nombre > 1 else ''}")
    partenaire = fiche["reservation"]["partenaire"] if partenaire_saisi is None else partenaire_saisi
    if partenaire:
        details.append(partenaire)
    return " · ".join(details)


def _etiquettes_reservation(lignes: list[dict]) -> list[dict]:
    par_id: dict[int, dict] = {}
    for ligne in lignes:
        chambre = ligne.get("chambre_nom") if ligne.get("chambre_id") is not None else None
        for etiquette in ligne.get("etiquettes", ()):
            entree = par_id.setdefault(
                etiquette["id"],
                {
                    "id": etiquette["id"],
                    "nom": etiquette["nom"],
                    "couleur": etiquette["couleur"],
                    "chambres": [],
                },
            )
            if chambre and chambre not in entree["chambres"]:
                entree["chambres"].append(chambre)
    resultat = list(par_id.values())
    resultat.sort(key=lambda item: (item["nom"].casefold(), item["id"] or 0))
    return resultat


def _signature_etiquettes(etiquettes: list[dict]) -> tuple[tuple[int, str, str, tuple[str, ...]], ...]:
    return tuple((item["id"], item["nom"], item["couleur"], tuple(item["chambres"])) for item in etiquettes)


def _remplir_etiquettes_entete(
    conteneur: ui.row,
    lignes: list[dict],
) -> tuple[tuple[int, str, str, tuple[str, ...]], ...]:
    etiquettes = _etiquettes_reservation(lignes)
    signature = _signature_etiquettes(etiquettes)
    conteneur.clear()
    if not etiquettes:
        conteneur.set_visibility(False)
        return signature
    conteneur.set_visibility(True)
    with conteneur:
        for item in etiquettes:
            couleur = item["couleur"]
            texte = couleur_texte_lisible(couleur)
            pastille = (
                ui.label(item["nom"])
                .classes("px-2.5 py-0.5 rounded-full text-xs font-semibold leading-tight")
                .style(f"background-color: {couleur}; color: {texte};")
                .mark(f"etiquette-entete-{item['id']}")
            )
            chambres = item["chambres"]
            if chambres:
                prefixe = "Chambre" if len(chambres) == 1 else "Chambres"
                pastille.tooltip(f"{prefixe} {', '.join(chambres)}")
    return signature


def _entete(
    fiche: dict,
    retour: Callable[[], Awaitable[None]],
    ouvrir_modifications: Callable[[], Awaitable[None]],
    statut_entete: Callable[[], None],
    *,
    afficher_ctrl_z: bool = False,
    aide_checkin: _AideCheckIn | None = None,
) -> EnteteFiche:
    badge_ctrl_z: ui.badge | None = None
    conteneur_ctrl_z: ui.column | None = None
    with ui.row().classes("w-full border-b border-slate-200 fiche-entete"):
        with ui.column().classes("gap-1 min-w-0"):
            with ui.row().classes("items-center gap-3 flex-wrap"):
                titre = (
                    ui.label(fiche["reservation"]["nom_occupant"] or fiche["client"]["nom_complet"] or "Aucun client")
                    .classes("text-xl sm:text-2xl font-semibold leading-tight")
                    .mark("titre-reservation")
                )
                statut_entete()
                conteneur_etiquettes = (
                    ui.row().classes("items-center gap-1.5 flex-wrap").mark("etiquettes-entete-reservation")
                )
                signature_etiquettes = _remplir_etiquettes_entete(conteneur_etiquettes, fiche["lignes"])
            sous_titre = ui.label(_texte_details_entete(fiche)).classes("text-sm text-ardoise")
        ui.space().classes("fiche-entete-espace")
        with ui.row().classes("fiche-entete-actions"):
            if aide_checkin is not None:
                bouton_aide = (
                    ui.button("Aide", icon="help_outline")
                    .props("dense")
                    .classes("font-medium")
                    .mark("bouton-aide-checkin")
                )
                info_aide = ui.tooltip("")
                info_aide.props["target"] = f"#{bouton_aide.html_id}"

                def appliquer_etat_aide(actif: bool) -> None:
                    if actif:
                        bouton_aide.props(remove="outline")
                        bouton_aide.props("color=secondary")
                        bouton_aide.props["aria-pressed"] = "true"
                        info_aide.set_text("Masquer le parcours check-in")
                    else:
                        bouton_aide.props("outline color=ardoise")
                        bouton_aide.props["aria-pressed"] = "false"
                        info_aide.set_text("Afficher le parcours check-in")

                appliquer_etat_aide(aide_checkin.actif)

                def basculer_aide() -> None:
                    appliquer_etat_aide(aide_checkin.basculer())

                bouton_aide.on_click(basculer_aide)
            with (
                ui.button("Modifications", icon="list_alt", on_click=ouvrir_modifications)
                .props("outline dense color=ardoise")
                .classes("font-medium")
                .mark("bouton-modifications")
            ):
                badge_modifications = (
                    ui.badge("0").props("color=ardoise text-color=white floating").mark("compteur-modifications")
                )
                badge_modifications.visible = False
            if afficher_ctrl_z:
                with (
                    ui.button("Modifications Rapides", icon="history")
                    .props("outline dense color=ardoise")
                    .classes("font-medium")
                    .mark("bouton-ctrl-z") as bouton_ctrl_z
                ):
                    badge_ctrl_z = (
                        ui.badge("0").props("color=primary text-color=white floating").mark("compteur-ctrl-z")
                    )
                    badge_ctrl_z.visible = False
                    with (
                        ui.menu()
                        .props("no-parent-event anchor='bottom right' self='top right'")
                        .classes("p-0 min-w-64 max-w-[min(40rem,92vw)]")
                        .mark("menu-ctrl-z") as menu_ctrl_z
                    ):
                        with ui.row().classes(
                            "w-full items-center justify-between gap-4 px-3 py-2 bg-slate-50 border-b border-slate-200"
                        ):
                            ui.label("Modifications de la session").classes("text-xs font-semibold text-slate-700")
                            ui.label("Lecture seule").classes("text-[11px] text-ardoise")
                        conteneur_ctrl_z = ui.column().classes(
                            "w-full gap-0 max-h-80 overflow-x-auto overflow-y-auto divide-y divide-slate-100"
                        )
                bouton_ctrl_z.on("click", lambda: menu_ctrl_z.close() if menu_ctrl_z.value else menu_ctrl_z.open())
            ui.button("Planning", icon="arrow_back", on_click=retour).props("flat color=ardoise").mark(
                "retour-planning"
            )
    return EnteteFiche(
        titre=titre,
        sous_titre=sous_titre,
        badge_modifications=badge_modifications,
        badge_ctrl_z=badge_ctrl_z,
        conteneur_ctrl_z=conteneur_ctrl_z,
        conteneur_etiquettes=conteneur_etiquettes,
        signature_etiquettes=signature_etiquettes,
    )


def _champ_heure(
    valeurs: dict,
    cle: str,
    marque: str,
    sauver_champ: Callable[[str], Awaitable[None]],
) -> ui.time_input:
    champ = (
        ui.time_input(placeholder="HH:MM")
        .bind_value(valeurs, cle)
        .on("blur", lambda: sauver_champ(cle))
        .on("keydown.enter", lambda: sauver_champ(cle))
        .classes("w-48")
        .mark(marque)
    )
    champ.picker.props("format24h")
    champ.button.props("dense")
    champ.menu.mark(f"menu-{marque}").on("hide", lambda: sauver_champ(cle))
    return champ


def _infos_facture(
    reservation: dict,
    factures: list[dict],
    voir_facture: Callable[[int], Awaitable[None]],
    annuler_facture: Callable[[int, int], Awaitable[None]],
    consulter_facture: Callable[[], Awaitable[None]],
) -> None:
    if not factures and not reservation.get("numero_facture"):
        ui.label("Aucune facture émise pour cette réservation.").classes("text-sm text-ardoise mb-3").mark(
            "liste-factures-reservation"
        )
        return

    with (
        ui.element("table")
        .classes("w-full text-sm border-collapse mb-3 fiche-table-responsive fiche-table-factures")
        .mark("liste-factures-reservation")
    ):
        with ui.element("thead"), ui.element("tr"):
            _th("Date", A_GAUCHE)
            _th("Numéro de facture", A_GAUCHE)
            _th("Prix total", A_DROITE)
            _th("Actions", A_DROITE)
        with ui.element("tbody"):
            if factures:
                for facture in factures:
                    facture_id = facture["id"]
                    est_avoir = facture["type_facture"] == TypeFacture.avoir
                    est_annulee = bool(facture.get("est_annulee"))
                    courante = bool(facture.get("courante", True))
                    grisee = est_annulee or est_avoir or not courante
                    classe_ligne = (
                        "fiche-fact-ligne border-b border-slate-200 bg-slate-100 text-slate-400"
                        if grisee
                        else "fiche-fact-ligne"
                    )
                    with ui.element("tr").classes(classe_ligne).mark(f"ligne-facture-{facture_id}"):
                        _td(date_courte(facture["date_emission"]) or "—", f"{A_GAUCHE} fiche-fact-date", libelle="Date")
                        with (
                            ui.element("td")
                            .classes(f"{TD} {A_GAUCHE} fiche-fact-numero")
                            .props('data-label="Facture"')
                        ):
                            with ui.row().classes("items-center gap-2 no-wrap"):
                                ui.label(f"n° {facture['numero']}")
                                if est_avoir:
                                    ui.badge("Avoir", color="ardoise-soft", text_color="ardoise")
                                elif est_annulee:
                                    ui.badge("Annulée", color="negative")
                                elif not courante:
                                    ui.badge("Remplacée", color="ardoise-soft", text_color="ardoise")
                        _td(
                            format_euros(facture["total_a_payer_centimes"]),
                            f"{A_DROITE} font-semibold fiche-fact-total",
                            libelle="Prix total",
                        )
                        with ui.element("td").classes(f"{TD} {A_DROITE} fiche-fact-actions"):
                            with ui.row().classes("items-center justify-end gap-1 no-wrap"):
                                (
                                    ui.button(
                                        "Voir",
                                        icon="visibility",
                                        on_click=partial(voir_facture, facture_id),
                                    )
                                    .props("flat dense no-caps color=primary")
                                    .mark(f"voir-facture-{facture_id}")
                                )
                                bouton_annuler = (
                                    ui.button(
                                        "Annuler",
                                        icon="cancel",
                                        on_click=partial(annuler_facture, facture_id, facture["numero"]),
                                    )
                                    .props(f"flat dense no-caps color={'grey-5' if grisee else 'negative'}")
                                    .mark(f"annuler-facture-{facture_id}")
                                )
                                if grisee:
                                    bouton_annuler.disable()
            else:
                with ui.element("tr").classes("fiche-fact-ligne"):
                    _td(date_courte(reservation["date_facture"]) or "—", f"{A_GAUCHE} fiche-fact-date", libelle="Date")
                    with ui.element("td").classes(f"{TD} {A_GAUCHE} fiche-fact-numero").props('data-label="Facture"'):
                        with ui.row().classes("items-center gap-2 no-wrap"):
                            ui.label(f"n° {reservation['numero_facture']}")
                            ui.badge("Sans archive", color="ardoise-soft", text_color="ardoise")
                    _td("—", f"{A_DROITE} fiche-fact-total", libelle="Prix total")
                    with ui.element("td").classes(f"{TD} {A_DROITE} fiche-fact-actions"):
                        ui.button("Voir", icon="visibility", on_click=consulter_facture).props(
                            "flat dense no-caps color=primary"
                        ).mark("numero-facture")


def _liste_reservations_client(
    reservations: list[dict],
    client_id: int | None,
    reservation_id: int | None,
    ouvrir_reservation_client: Callable[[str], Awaitable[None]],
) -> None:
    if client_id is None:
        ui.label("Aucun client associé à cette réservation.").classes("text-sm text-ardoise").mark(
            "reservations-client-vide"
        )
        return
    if not reservations:
        ui.label("Aucune réservation associée à ce client.").classes("text-sm text-ardoise").mark(
            "reservations-client-vide"
        )
        return
    with ui.element("div").classes("w-full max-h-72 overflow-y-auto overflow-x-auto"):
        with (
            ui.element("table")
            .classes("w-full text-sm border-collapse fiche-table-responsive fiche-table-reservations-client")
            .mark("liste-reservations-client")
        ):
            with ui.element("thead"), ui.element("tr"):
                for titre, classes in COLONNES_RESERVATIONS_CLIENT:
                    _th(titre, classes)
            with ui.element("tbody"):
                for ligne in reservations:
                    est_courante = reservation_id is not None and ligne["id"] == reservation_id
                    statut = STATUT_SEJOUR[ligne["statut"]]
                    classes_ligne = (
                        "fiche-hist-ligne bg-primary-pale"
                        if est_courante
                        else "fiche-hist-ligne cursor-pointer hover:bg-primary-pale"
                    )
                    rangee = ui.element("tr").classes(classes_ligne).mark(f"reservation-client-{ligne['id']}")
                    if not est_courante:
                        rangee.on("click", partial(ouvrir_reservation_client, ligne["uuid"]))
                    with rangee:
                        _td(
                            date_courte(ligne["date_debut"]) or "—",
                            f"{A_GAUCHE} fiche-hist-arrivee",
                            libelle="Arrivée",
                        )
                        _td(
                            date_courte(ligne["date_fin"]) or "—",
                            f"{A_GAUCHE} fiche-hist-depart",
                            libelle="Départ",
                        )
                        _td(
                            ligne["chambres"] or "—",
                            f"{A_GAUCHE} fiche-hist-chambres",
                            libelle="Chambres",
                        )
                        _td(
                            ligne["partenaire"] or "—",
                            f"{A_GAUCHE} fiche-hist-canal",
                            libelle="Canal",
                        )
                        with ui.element("td").classes(f"{TD} {A_GAUCHE} fiche-hist-statut"):
                            with ui.row().classes("items-center gap-1.5 no-wrap"):
                                badge(statut.libelle, statut.couleur)
                                if est_courante:
                                    badge("Actuelle", "primary")
                        _td(
                            format_euros(ligne["total"]),
                            f"{A_DROITE} font-semibold fiche-hist-total",
                            libelle="Total TTC",
                        )
                        with (
                            ui.element("td")
                            .classes(f"{TD} {A_DROITE} align-middle fiche-hist-actions")
                            .on("click.stop", js_handler="() => {}")
                        ):
                            cible = None if est_courante else partial(ouvrir_reservation_client, ligne["uuid"])
                            bouton_voir = (
                                ui.button("Voir", icon="visibility", on_click=cible)
                                .props(f"flat dense no-caps color={'grey-5' if est_courante else 'primary'}")
                                .mark(f"voir-reservation-client-{ligne['id']}")
                            )
                            if est_courante:
                                bouton_voir.disable()


def _onglets_contacts(
    valeurs: dict,
    sauver_champ: Callable[[str], Awaitable[None]],
    sur_changement_onglet: Callable[[object], Awaitable[bool]],
    *,
    rcode: int | None,
    notes_internes: str | None,
    echanges_vue: Callable[[], None],
    whatsapp_vue: Callable[[], None] | None = None,
    reservations_client_vue: Callable[[], None],
    aide_checkin: _AideCheckIn | None = None,
) -> dict[str, ui.element]:
    ouvert = "notes"
    with ui.column().classes("w-full gap-0 border border-slate-200 rounded-lg overflow-hidden"):
        with (
            ui.tabs(value=ouvert)
            .props(
                "dense align=left no-caps inline-label outside-arrows mobile-arrows "
                "active-color=primary indicator-color=primary"
            )
            .classes("w-full bg-slate-50 text-ardoise border-b border-slate-200")
            .mark("onglets-contacts") as onglets
        ):
            onglet_info = ui.tab("info", "Info").mark("onglet-info")
            with ui.tab("notes", CHAMPS_FICHE["notes"][1]).mark("onglet-notes") as onglet_notes:
                _pastille_checkin(aide_checkin, 3, classes="ml-1.5")
            onglet_echanges = ui.tab("echanges", "Échanges").mark("onglet-echanges")
            onglet_whatsapp = (
                ui.tab("whatsapp", "WhatsApp").mark("onglet-whatsapp") if whatsapp_vue is not None else None
            )
            onglet_reservations_client = ui.tab("reservations_client", "Anciennes Réservations").mark(
                "onglet-reservations-client"
            )
        onglets.on_value_change(sur_changement_onglet)
        with ui.tab_panels(onglets, value=ouvert, animated=False).classes("w-full"):
            with ui.tab_panel("info").classes("p-4"):
                with ui.column().classes("w-full gap-3"):
                    with ui.element("div").classes("w-full fiche-grille-info"):
                        _libelle(CHAMPS_FICHE["partenaire"][1])
                        partenaire = (
                            ui.input(autocomplete=PARTENAIRES)
                            .bind_value(valeurs, "partenaire")
                            .on("blur", lambda: sauver_champ("partenaire"))
                            .on("keydown.enter", lambda: sauver_champ("partenaire"))
                            .mark("partenaire-reservation")
                        )
                        _libelle(CHAMPS_FICHE["numero_reservation_partenaire"][1])
                        numero_partenaire = (
                            ui.input()
                            .bind_value(valeurs, "numero_reservation_partenaire")
                            .on("blur", lambda: sauver_champ("numero_reservation_partenaire"))
                            .on("keydown.enter", lambda: sauver_champ("numero_reservation_partenaire"))
                            .mark("numero-partenaire-reservation")
                        )
                        _libelle("Rcode")
                        _lecture(str(rcode) if rcode is not None else "—").mark("rcode-reservation")
                    ui.separator()
                    with ui.column().classes("w-full gap-1.5"):
                        ui.label(CHAMPS_FICHE["notes_informatiques"][1]).classes(
                            "text-xs font-semibold text-ardoise"
                        )
                        notes_informatiques = (
                            ui.textarea(value=valeurs.get("notes_informatiques") or "")
                            .props("rows=5 readonly bg-color=grey-1")
                            .classes("w-full font-mono")
                            .mark("notes-informatiques")
                        )
                    with ui.column().classes("w-full gap-1.5"):
                        ui.label("Notes internes").classes("text-xs font-semibold text-ardoise")
                        notes_internes_zone = (
                            ui.textarea(value=notes_internes or "")
                            .props("rows=5 readonly bg-color=grey-1")
                            .classes("w-full font-mono")
                            .mark("notes-internes")
                        )
                _pastille(
                    onglet_info,
                    None,
                    force=bool((valeurs.get("notes_informatiques") or "").strip() or (notes_internes or "").strip()),
                )
            with ui.tab_panel("notes").classes("p-3"):
                with ui.element("div").classes("w-full fiche-grille-notes").mark("grille-notes"):
                    with ui.column().classes("w-full gap-1.5").mark("colonne-notes-reservation"):
                        with ui.row().classes("w-full items-center gap-1.5 min-h-[1.25rem]"):
                            ui.label("Notes Réservation").classes(
                                "text-xs font-semibold text-ardoise whitespace-nowrap"
                            )
                        notes = (
                            ui.textarea()
                            .bind_value(valeurs, "notes")
                            .on("blur", lambda: sauver_champ("notes"))
                            .props("rows=11")
                            .classes("w-full")
                            .mark("notes-reservation")
                        )
                    with ui.column().classes("w-full gap-1.5").mark("colonne-notes-client"):
                        with ui.row().classes("w-full items-center gap-1.5 min-h-[1.25rem]"):
                            ui.label(CHAMPS_FICHE["notes_client"][1]).classes(
                                "text-xs font-semibold text-ardoise whitespace-nowrap"
                            )
                            (
                                ui.icon("info", size="0.95rem")
                                .classes("text-primary cursor-help shrink-0")
                                .tooltip("Conservées sur la fiche client pour ses futures réservations.")
                                .mark("info-notes-client")
                            )
                            ui.label("Encore besoin dans 1 mois").classes("text-[11px] text-ardoise").mark(
                                "texte-info-notes-client"
                            )
                        notes_client = (
                            ui.textarea()
                            .bind_value(valeurs, "notes_client")
                            .on("blur", lambda: sauver_champ("notes_client"))
                            .props("rows=11")
                            .classes("w-full")
                            .mark("notes-client")
                        )

                def _actualiser_pastille_notes(_evenement=None) -> None:
                    rempli = bool((notes_client.value or "").strip() or (notes.value or "").strip())
                    _pastille(onglet_notes, None, force=rempli)

                notes_client.on_value_change(_actualiser_pastille_notes)
                notes.on_value_change(_actualiser_pastille_notes)
                _actualiser_pastille_notes()
            with ui.tab_panel("echanges").classes("p-3"):
                echanges_vue()
            if whatsapp_vue is not None:
                with ui.tab_panel("whatsapp").classes("p-3"):
                    whatsapp_vue()
            with ui.tab_panel("reservations_client").classes("p-3"):
                reservations_client_vue()
    refs_contacts = {
        "partenaire": partenaire,
        "numero_reservation_partenaire": numero_partenaire,
        "notes_client": notes_client,
        "notes": notes,
        "notes_informatiques": notes_informatiques,
        "notes_internes": notes_internes_zone,
        "onglet_echanges": onglet_echanges,
        "onglet_reservations_client": onglet_reservations_client,
    }
    if onglet_whatsapp is not None:
        refs_contacts["onglet_whatsapp"] = onglet_whatsapp
    return refs_contacts


def _pastille(onglet: ui.tab, texte: str | None, *, force: bool = False) -> None:
    onglet.props.set_optional("alert", "accent" if (force or bool((texte or "").strip())) else None)


def _pastille_checkin(
    aide: _AideCheckIn | None,
    etape: int,
    *,
    marque: str | None = None,
    classes: str = "",
) -> ui.badge | None:
    if aide is None:
        return None
    numero, libelle, optionnel = _ETAPES_CHECKIN_PAR_NUMERO[etape]
    props = (
        "rounded color=secondary-soft text-color=secondary"
        if optionnel
        else "rounded color=secondary text-color=white"
    )
    classes_base = (
        "inline-flex items-center justify-center min-w-5 h-5 px-1.5 "
        "text-[11px] font-bold leading-none shrink-0"
    )
    if optionnel:
        classes_base += " border border-dashed border-current"
    if classes:
        classes_base += f" {classes}"
    pastille = ui.badge(str(numero)).props(props).classes(classes_base).mark(marque or f"etape-checkin-{numero}")
    with pastille:
        ui.tooltip(f"{numero}. {libelle}")
    return aide.enregistrer(pastille)


def _libelle(texte: str) -> None:
    ui.label(texte).classes("text-sm text-ardoise whitespace-nowrap fiche-libelle-info")


def _lecture(texte: str) -> ui.label:
    return ui.label(texte).classes(
        "h-10 flex items-center px-3 rounded bg-slate-50 text-sm text-slate-700 tabular-nums"
    )


def _th(texte: str, classes: str, **fusion: int) -> None:
    with ui.element("th").classes(f"{TH} {classes}") as cellule:
        ui.label(texte)
    cellule.props.update(fusion)


def _td(texte: str, classes: str, *, libelle: str | None = None) -> None:
    with ui.element("td").classes(f"{TD} {classes}") as cellule:
        ui.label(texte)
    if libelle:
        cellule.props["data-label"] = libelle


def _rangee_vide(texte: str, largeur: int) -> None:
    with (
        ui.element("tr").classes("fiche-rangee-vide"),
        ui.element("td").classes(f"{TD} text-center text-ardoise").props(f"colspan={largeur}"),
    ):
        ui.label(texte)


def _tableau_lignes() -> tuple[ui.element, ui.element, ui.element]:
    with ui.element("table").classes("w-full text-sm border-collapse fiche-table-responsive fiche-table-sejours"):
        with ui.element("thead"):
            haut = ui.element("tr")
            bas = ui.element("tr")
        debut = 0
        for titre, nombre in GROUPES_LIGNES:
            colonnes = COLONNES_LIGNES[debut : debut + nombre]
            debut += nombre
            if titre is None:
                with haut:
                    for libelle, _, classes in colonnes:
                        _th(libelle, f"{classes} align-bottom", rowspan=2)
                continue
            with haut:
                _th(titre, "text-center border-x py-1!", colspan=nombre)
            with bas:
                for libelle, _, classes in colonnes:
                    _th(libelle, classes)
        persiste = ui.element("tbody")
        brouillon = ui.element("tbody")
        pied = ui.element("tbody")
    return persiste, brouillon, pied


def _entete_date_recurrente(jour: date, aujourd_hui: date, *, marque: str) -> None:
    courant = jour == aujourd_hui
    fond = "bg-primary-pale text-primary" if courant else "bg-slate-50 text-ardoise"
    with (
        ui.element("th")
        .classes(f"px-2 py-1 border-b border-slate-200 text-center whitespace-nowrap {fond}")
        .mark(f"{marque}|{jour.isoformat()}")
    ):
        with ui.column().classes("items-center gap-0"):
            ui.label(f"{JOURS[jour.weekday()][:3]}.").classes("text-[11px] uppercase tracking-wide")
            ui.label(f"{jour:%d/%m}").classes("text-sm font-semibold tabular-nums leading-tight")


def _case_arrivee(ligne: dict, basculer: Callable[[dict, bool], Awaitable[None]]) -> None:
    with (
        ui.element("td")
        .classes(f"{TD} {A_GAUCHE} align-middle fiche-sej-arrive")
        .on("click.stop", js_handler="() => {}") as cellule
    ):
        cellule.props["data-label"] = "Arrivé"
        (
            ui.checkbox(value=bool(ligne.get("arrive")))
            .props('dense aria-label="Arrivé"')
            .on_value_change(lambda evenement, ligne=ligne: basculer(ligne, bool(evenement.value)))
            .mark(f"arrive-sejour-{ligne['id']}")
        )


def _taxes_defaut_modeles(catalogue: list[dict]) -> list[TaxeSejour]:
    return [
        TaxeSejour(
            id=item["id"],
            nom=item["nom"],
            prix_unitaire_centimes=item["prix_unitaire_centimes"],
            mode_calcul=item["mode_calcul"],
            date_debut_validite=item["date_debut_validite"],
            date_fin_validite=item["date_fin_validite"],
            par_defaut=item["par_defaut"],
            actif=item["actif"],
        )
        for item in catalogue
        if item["actif"] and item["par_defaut"]
    ]


def _estimer_taxe_depuis_catalogue(
    taxes_defaut: list[TaxeSejour], debut: date, fin: date, adultes: int, enfants: int = 0
) -> int:
    if fin <= debut:
        return 0
    jours = [debut + timedelta(days=ecart) for ecart in range((fin - debut).days)]
    total = 0
    for taxe, segment_jours in resoudre_taxes_par_defaut_pour_nuits(taxes_defaut, jours):
        _, quantite = quantite_taxe_pour_sejour(taxe.mode_calcul, adultes, enfants, len(segment_jours))
        total += quantite * taxe.prix_unitaire_centimes
    return total


def _cellule_taxe_sejour(ligne: dict) -> None:
    taxes = ligne.get("taxes_sejour", [])
    with ui.element("td").classes(f"{TD} {A_DROITE} align-middle fiche-sej-taxe") as cellule:
        cellule.props["data-label"] = "Taxe de séjour"
        with ui.row().classes("items-center justify-end gap-1 no-wrap"):
            ui.label(format_euros(ligne["taxe"]))
            if any(item["statut_collecte"] is StatutCollecteTaxe.collectee_ota for item in taxes):
                badge("OTA", "primary")
            elif any(item["statut_collecte"] is StatutCollecteTaxe.exoneree for item in taxes):
                badge("Exonérée", "warning")
            elif any(not item["synchronisee"] for item in taxes):
                badge("Perso", "ardoise")
    if taxes:
        details = []
        for item in taxes:
            statut = LIBELLES_STATUT_TAXE[item["statut_collecte"]]
            morceau = f"{item['libelle']} : {format_euros(item['montant'])} ({statut})"
            if item["motif_exoneration"]:
                morceau += f" — {item['motif_exoneration']}"
            details.append(morceau)
        cellule.tooltip("\n".join(details))


def _remplir_persiste(
    corps: ui.element,
    lignes: list[dict],
    modifier: Callable[[dict], Awaitable[None]],
    dupliquer: Callable[[dict], Awaitable[None]],
    demander_suppression: Callable[[dict], None],
    montrer_vide: bool,
    basculer_arrivee: Callable[[dict, bool], Awaitable[None]],
    gerer_etiquettes: Callable[[dict], Awaitable[None]],
    gerer_taxes: Callable[[dict], Awaitable[None]] | None = None,
    separer: Callable[[dict], Awaitable[None]] | None = None,
) -> None:
    corps.clear()
    with corps:
        for ligne in lignes:
            style_manquante = " bg-warning-soft text-warning font-medium" if ligne.get("chambre_id") is None else ""
            with (
                ui.element("tr")
                .classes(f"fiche-sejour-ligne cursor-pointer hover:bg-primary-pale{style_manquante}")
                .on("click", lambda ligne=ligne: modifier(ligne))
                .mark(f"ligne-sejour-{ligne['id']}")
            ):
                for libelle, rendu, classes in COLONNES_LIGNES[:-1]:
                    if libelle == "Arrivé":
                        _case_arrivee(ligne, basculer_arrivee)
                    elif libelle == "Taxe de séjour":
                        _cellule_taxe_sejour(ligne)
                    else:
                        _td(rendu(ligne), f"{classes} {CLASSES_CELLULES_SEJOUR[libelle]}", libelle=libelle)
                with (
                    ui.element("td")
                    .classes(f"{TD} {A_DROITE} align-middle fiche-sej-actions")
                    .on("click.stop", js_handler="() => {}")
                ):
                    (
                        ui.button(icon="content_copy", on_click=lambda ligne=ligne: dupliquer(ligne))
                        .props('flat dense round color=ardoise aria-label="Dupliquer le séjour"')
                        .classes("mr-1")
                        .tooltip("Dupliquer le séjour")
                        .mark(f"dupliquer-sejour-{ligne['id']}")
                    )
                    if separer is not None:
                        sejour_unique = len(lignes) <= 1
                        info_separation = (
                            "Impossible de séparer l'unique séjour de la réservation"
                            if sejour_unique
                            else "Séparer dans une nouvelle réservation"
                        )
                        bouton_separer = (
                            ui.button(icon="call_split", on_click=lambda ligne=ligne: separer(ligne))
                            .props(
                                'flat dense round color=ardoise '
                                'aria-label="Séparer le séjour dans une nouvelle réservation"'
                            )
                            .classes("mr-1")
                            .tooltip(info_separation)
                            .mark(f"separer-sejour-{ligne['id']}")
                        )
                        if sejour_unique:
                            bouton_separer.disable()
                    if gerer_taxes is not None:
                        taxes = ligne.get("taxes_sejour", [])
                        particulier = any(
                            item["statut_collecte"] is not StatutCollecteTaxe.a_collecter or not item["synchronisee"]
                            for item in taxes
                        )
                        couleur_taxe = "primary" if particulier else "ardoise"
                        with (
                            ui.button(icon="account_balance", on_click=lambda ligne=ligne: gerer_taxes(ligne))
                            .props(f'flat dense round color={couleur_taxe} aria-label="Gérer les taxes de séjour"')
                            .classes("mr-1")
                            .tooltip("Gérer les taxes de séjour")
                            .mark(f"taxes-sejour-{ligne['id']}")
                        ):
                            if len(taxes) > 1:
                                ui.badge(str(len(taxes))).props("floating rounded color=primary").classes("text-[10px]")
                    etiquettes = ligne.get("etiquettes", [])
                    noms_etiquettes = ", ".join(item["nom"] for item in etiquettes)
                    info_etiquettes = f"Étiquettes : {noms_etiquettes}" if noms_etiquettes else "Gérer les étiquettes"
                    couleur_bouton = "primary" if etiquettes else "ardoise"
                    with (
                        ui.button(icon="label", on_click=lambda ligne=ligne: gerer_etiquettes(ligne))
                        .props(f'flat dense round color={couleur_bouton} aria-label="Gérer les étiquettes du séjour"')
                        .classes("mr-1")
                        .tooltip(info_etiquettes)
                        .mark(f"etiquettes-sejour-{ligne['id']}")
                    ):
                        if etiquettes:
                            ui.badge(str(len(etiquettes))).props("floating rounded color=primary").classes(
                                "text-[10px]"
                            )
                    (
                        ui.button(icon="delete", on_click=lambda ligne=ligne: demander_suppression(ligne))
                        .props('flat dense round color=negative aria-label="Supprimer le séjour"')
                        .tooltip("Supprimer le séjour")
                        .mark(f"supprimer-sejour-{ligne['id']}")
                    )
        if not lignes and montrer_vide:
            _rangee_vide("Aucune ligne de séjour pour l'instant.", len(COLONNES_LIGNES))


def _lien_ajout(ajouter: Callable[[], Awaitable[None]]) -> None:
    with ui.element("tr").classes("fiche-ligne-ajout cursor-pointer hover:bg-primary-pale").on("click", ajouter):
        with ui.element("td").classes(f"{TD} text-primary font-medium").props(f"colspan={len(COLONNES_LIGNES)}"):
            with ui.row().classes("items-center gap-1"):
                ui.icon("add", size="1.1rem")
                ui.label("Ajouter une nouvelle ligne").on("click", ajouter)


def _rangee_petit_dejeuner_inclus(ligne: dict, chambres: dict[int, str]) -> None:
    valeurs = (
        date_courte(heure_locale(ligne["date"])),
        f"{ligne['libelle']} (inclus)",
        chambres.get(ligne["chambre_id"], "À choisir"),
        str(ligne["quantite_par_jour"]),
        str(ligne["quantite"]),
        format_euros(ligne["prix_unitaire_centimes"]),
        format_euros(ligne["montant"]),
        "",
    )
    with ui.element("tr").classes("fiche-conso-ligne fiche-conso-inclus").mark("petit-dejeuner-inclus") as rangee:
        rangee.props["title"] = "Nuits avec petit-déjeuner inclus : " + ", ".join(map(date_courte, ligne["dates"]))
        for (_, classes), (classe_cell, libelle), texte in zip(
            COLONNES_CONSOMMATIONS, CLASSES_CELLULES_CONSOMMATIONS, valeurs, strict=True
        ):
            _td(texte, f"{classes} {classe_cell}", libelle=libelle)


def _rangee_consommation(
    ligne: dict,
    enregistrer: Callable[..., Awaitable[bool]],
    demander_suppression: Callable[[dict], None],
    purgeurs: list[Callable[[bool], Awaitable[None]]],
    chambres: dict[int, str],
    enregistrer_chambre: Callable[[dict, int], Awaitable[None]],
    afficher_suivi: Callable[[dict, ui.button, Callable[[], None]], Callable[[], Awaitable[None]]] | None = None,
) -> None:
    identifiant = ligne["id"]
    recurrent = afficher_suivi is not None or ligne.get("quantite_par_jour") is not None
    verrou_ligne = asyncio.Lock()

    def quantite_par_jour_actuelle() -> int:
        valeur = ligne.get("quantite_par_jour")
        return valeur if valeur is not None else ligne["quantite"]

    with ui.element("tr").classes("fiche-conso-ligne").mark(f"ligne-consommation-{identifiant}"):
        with _cellule_saisie("fiche-conso-date fiche-champ-card", libelle="Date"):
            date_ligne = _champ_date_sans_icone(date_courte(heure_locale(ligne["date"])), "ligne", identifiant)
        with ui.element("td").classes(f"{TD} {A_GAUCHE} align-middle fiche-conso-libelle"):
            with ui.row().classes("items-center gap-1 no-wrap"):
                if afficher_suivi is not None:
                    bouton_suivi = (
                        ui.button(icon="expand_more")
                        .props('flat dense round aria-label="Suivi par chambre et par date"')
                        .tooltip("Suivi par chambre et par date")
                        .mark(f"ouvrir-suivi-{identifiant}")
                    )
                ui.label(ligne["libelle"]).mark(f"libelle-ligne-{identifiant}")
        with _cellule_saisie("fiche-conso-chambre fiche-champ-card", libelle="Chambre"):
            chambre = (
                ui.select(chambres, value=ligne.get("chambre_id", next(iter(chambres), None)))
                .props(f'{PROPS_SAISIE} aria-label="Chambre"')
                .classes("w-24")
                .mark(f"chambre-consommation-{identifiant}")
                .set_enabled(bool(chambres))
            )
        with _cellule_saisie("fiche-conso-qte-jour fiche-champ-card", libelle="Qté / jour"):
            quantite_par_jour = (
                ui.number(value=quantite_par_jour_actuelle() if recurrent else None, min=1, precision=0, format="%d")
                .props(f'{PROPS_SAISIE} input-class=text-right aria-label="Qté par jour"')
                .classes("w-16")
                .mark(f"quantite-par-jour-ligne-{identifiant}")
                .set_enabled(recurrent)
            )
        with _cellule_saisie("fiche-conso-qte-totale fiche-champ-card", libelle="Qté totale"):
            quantite_totale = (
                ui.number(value=ligne["quantite"], min=0 if recurrent else 1, precision=0, format="%d")
                .props(f"{PROPS_SAISIE} input-class=text-right")
                .classes("w-16")
                .mark(f"quantite-ligne-{identifiant}")
            )
            if recurrent:
                quantite_totale.props("readonly")
        with _cellule_saisie("fiche-conso-pu fiche-champ-card", libelle="PU TTC"):
            prix = (
                _champ_euros(
                    "",
                    _euros(ligne["prix_unitaire_centimes"]),
                    fleches=False,
                    autoriser_negatif=True,
                )
                .props(f"{PROPS_SAISIE} input-class=text-right")
                .classes("w-28")
                .mark(f"prix-ligne-{identifiant}")
            )
        with (
            ui.element("td")
            .classes(f"{TD} {A_DROITE} align-middle font-semibold fiche-conso-montant")
            .props('data-label="Montant"')
        ):
            montant = ui.label(format_euros(ligne["montant"])).mark(f"montant-ligne-{identifiant}")
        with ui.element("td").classes(f"{TD} {A_DROITE} align-middle fiche-conso-actions"):
            (
                ui.button(icon="delete", on_click=lambda: demander_suppression(ligne))
                .props('flat dense round color=negative aria-label="Supprimer la consommation"')
                .tooltip("Supprimer la consommation")
                .mark(f"supprimer-consommation-{identifiant}")
            )

    def actualiser_ligne() -> None:
        if not montant.is_deleted:
            if recurrent:
                quantite_totale.set_value(ligne["quantite"])
            montant.set_text(format_euros(ligne["montant"]))

    rafraichir_calendrier = (
        afficher_suivi(ligne, bouton_suivi, actualiser_ligne) if afficher_suivi is not None else None
    )

    async def choisir_chambre() -> None:
        async with verrou_ligne:
            if chambre.is_deleted:
                return
            valeur = chambre.value
            if valeur is None or valeur == ligne.get("chambre_id"):
                return
            await enregistrer_chambre(ligne, valeur)
            if not chambre.is_deleted and chambre.value == valeur and valeur != ligne.get("chambre_id"):
                chambre.set_value(ligne.get("chambre_id"))
            actualiser_ligne()
            if rafraichir_calendrier is not None:
                await rafraichir_calendrier()

    chambre.on_value_change(choisir_chambre)

    quantite = quantite_par_jour if recurrent else quantite_totale

    def afficher_montant() -> None:
        quantite_saisie = ligne["quantite"] if recurrent else _entier_positif(quantite.value)
        prix_accepte = _prix_saisi(prix.value)
        montant.set_text(
            "—" if quantite_saisie is None or prix_accepte is None else format_euros(quantite_saisie * prix_accepte)
        )

    async def memoriser(ignorer_date_incomplete: bool, *, silencieux: bool = False) -> None:
        async with verrou_ligne:
            if date_ligne.is_deleted:
                return
            quantite_saisie = _entier_positif(quantite.value)
            prix_accepte = _prix_saisi(prix.value)
            jour = _lire_date(date_ligne.value)
            if quantite_saisie is None:
                if not silencieux:
                    ui.notify("La quantité doit être un entier supérieur à 0", type="warning")
                return
            if prix_accepte is None:
                if not silencieux:
                    ui.notify("Indiquez le prix unitaire", type="warning")
                return
            if jour is None:
                if ignorer_date_incomplete or silencieux:
                    return
                ui.notify("Indiquez la date", type="warning")
                return
            if (
                quantite_saisie == (quantite_par_jour_actuelle() if recurrent else ligne["quantite"])
                and prix_accepte == ligne["prix_unitaire_centimes"]
                and jour == heure_locale(ligne["date"]).date()
            ):
                return
            if not silencieux:
                for champ in (date_ligne, quantite, prix):
                    champ.disable()
            rechargee = await enregistrer(
                ligne,
                quantite_saisie,
                prix_accepte,
                jour,
                par_jour=recurrent,
                silencieux=silencieux,
            )
            if not rechargee and not silencieux:
                actualiser_ligne()
                for champ in (date_ligne, quantite, prix):
                    if not champ.is_deleted:
                        champ.enable()

    async def sortir() -> None:
        await memoriser(False)

    async def saisir_quantite_par_jour(*, valider: bool = False) -> None:
        async with verrou_ligne:
            if quantite_par_jour.is_deleted:
                return
            valeur = _entier_positif(quantite_par_jour.value)
            actuelle = quantite_par_jour_actuelle()
            if valeur is None:
                if valider:
                    ui.notify("La quantité doit être un entier supérieur à 0", type="warning")
                    quantite_par_jour.set_value(actuelle)
                return
            if valeur == actuelle:
                return
            if not await enregistrer(ligne, valeur, None, None, par_jour=True):
                actualiser_ligne()

    async def saisir_date() -> None:
        await memoriser(True)

    async def purger(silencieux: bool = False) -> None:
        await memoriser(False, silencieux=silencieux)

    purgeurs.append(purger)
    if recurrent:
        quantite_par_jour.on_value_change(lambda _: saisir_quantite_par_jour())
        quantite_par_jour.on("blur", lambda: saisir_quantite_par_jour(valider=True))
        quantite_par_jour.on("keydown.enter", lambda: saisir_quantite_par_jour(valider=True))
    else:
        quantite_totale.on("blur", sortir).on("keydown.enter", sortir).on_value_change(lambda _: afficher_montant())
    prix.on("blur", sortir).on("keydown.enter", sortir).on_value_change(lambda _: afficher_montant())
    date_ligne.on("blur", sortir).on("keydown.enter", sortir).on_value_change(saisir_date)


def _tableau_reglements(
    lignes: list[dict],
    modes: dict[str, str],
    enregistrer: Callable[..., Awaitable[bool]],
    demander_suppression: Callable[[dict], None],
    purgeurs: list[Callable[[bool], Awaitable[None]]],
) -> None:
    with ui.element("table").classes("w-full text-sm border-collapse fiche-table-responsive fiche-table-reglements"):
        with ui.element("thead"), ui.element("tr"):
            for titre, classes in COLONNES_REGLEMENTS:
                _th(titre, classes)
        with ui.element("tbody"):
            if not lignes:
                _rangee_vide("Aucun règlement.", len(COLONNES_REGLEMENTS))
            for ligne in lignes:
                _rangee_reglement(ligne, modes, enregistrer, demander_suppression, purgeurs)


def _rangee_reglement(
    ligne: dict,
    modes: dict[str, str],
    enregistrer: Callable[..., Awaitable[bool]],
    demander_suppression: Callable[[dict], None],
    purgeurs: list[Callable[[bool], Awaitable[None]]],
) -> None:
    identifiant = ligne["id"]
    if ligne.get("en_ligne"):
        with ui.element("tr").classes("fiche-regl-ligne").mark(f"ligne-reglement-{identifiant}"):
            with ui.element("td").classes(f"{TD} fiche-regl-date fiche-champ-card").props('data-label="Date"'):
                ui.label(date_courte(heure_locale(ligne["date"]))).classes("text-sm")
            with ui.element("td").classes(f"{TD} fiche-regl-mode fiche-champ-card").props('data-label="Mode"'):
                with ui.row().classes("items-center gap-2 flex-wrap"):
                    ui.label(ligne["libelle_mode"]).classes("text-sm")
                    with ui.element("span").mark(f"badge-reglement-en-ligne-{identifiant}"):
                        badge("En ligne", "primary")
            with (
                ui.element("td")
                .classes(f"{TD} {A_DROITE} fiche-regl-montant fiche-champ-card tabular-nums font-semibold")
                .props('data-label="Montant"')
            ):
                ui.label(format_euros(ligne["montant_centimes"])).classes("text-sm")
            with ui.element("td").classes(f"{TD} {A_DROITE} align-middle fiche-regl-actions"):
                (
                    ui.icon("lock", size="1.1rem")
                    .classes("text-ardoise")
                    .tooltip(
                        "Paiement en ligne verrouillé : utilisez la section Paiements en ligne pour un remboursement."
                    )
                    .mark(f"verrou-reglement-{identifiant}")
                )
        return
    verrou_ligne = asyncio.Lock()
    options = {**modes, ligne["mode"]: ligne["libelle_mode"]}
    with ui.element("tr").classes("fiche-regl-ligne").mark(f"ligne-reglement-{identifiant}"):
        with _cellule_saisie("fiche-regl-date fiche-champ-card", libelle="Date"):
            date_ligne = _champ_date_sans_icone(date_courte(heure_locale(ligne["date"])), "reglement", identifiant)
        with _cellule_saisie("fiche-regl-mode fiche-champ-card", libelle="Mode"):
            mode_ligne = (
                ui.select(options, value=ligne["mode"])
                .props(PROPS_SAISIE)
                .classes("w-48")
                .mark(f"mode-reglement-{identifiant}")
            )
        with _cellule_saisie("fiche-regl-montant fiche-champ-card", libelle="Montant"):
            montant = (
                _champ_euros("", _euros(ligne["montant_centimes"]), fleches=False, autoriser_negatif=True)
                .props(f'{PROPS_SAISIE} input-class="text-right font-semibold"')
                .classes("w-28")
                .mark(f"montant-reglement-{identifiant}")
            )
        with ui.element("td").classes(f"{TD} {A_DROITE} align-middle fiche-regl-actions"):
            (
                ui.button(icon="delete", on_click=lambda: demander_suppression(ligne))
                .props('flat dense round color=negative aria-label="Supprimer le règlement"')
                .tooltip("Supprimer le règlement")
                .mark(f"supprimer-reglement-{identifiant}")
            )

    async def memoriser(ignorer_date_incomplete: bool, *, silencieux: bool = False) -> None:
        async with verrou_ligne:
            if date_ligne.is_deleted:
                return
            mode_choisi = mode_ligne.value
            if mode_choisi not in options:
                if not silencieux:
                    ui.notify("Choisissez un mode de règlement", type="warning")
                return
            montant_accepte = _prix_saisi(montant.value)
            if not montant_accepte:
                if not silencieux:
                    ui.notify("Indiquez un montant", type="warning")
                return
            jour = _lire_date(date_ligne.value)
            if jour is None:
                if ignorer_date_incomplete or silencieux:
                    return
                ui.notify("Indiquez la date", type="warning")
                return
            if (
                mode_choisi == ligne["mode"]
                and montant_accepte == ligne["montant_centimes"]
                and jour == heure_locale(ligne["date"]).date()
            ):
                return
            if not silencieux:
                for champ in (date_ligne, mode_ligne, montant):
                    champ.disable()
            rechargee = await enregistrer(
                ligne,
                mode_choisi,
                montant_accepte,
                jour,
                silencieux=silencieux,
            )
            if not rechargee and not silencieux:
                for champ in (date_ligne, mode_ligne, montant):
                    if not champ.is_deleted:
                        champ.enable()

    async def sortir() -> None:
        await memoriser(False)

    async def saisir_direct() -> None:
        await memoriser(True)

    async def purger(silencieux: bool = False) -> None:
        await memoriser(False, silencieux=silencieux)

    purgeurs.append(purger)
    mode_ligne.on_value_change(saisir_direct)
    montant.on("blur", sortir).on("keydown.enter", sortir)
    date_ligne.on("blur", sortir).on("keydown.enter", sortir).on_value_change(saisir_direct)


def _tableau(
    colonnes: tuple[tuple[str, str], ...],
    rangees: list[list[str]],
    vide: str,
    *,
    classe_table: str = "",
    classe_ligne: str = "",
    classes_cellules: tuple[tuple[str, str | None], ...] | None = None,
) -> None:
    classes_tab = f"w-full text-sm border-collapse {classe_table}".strip()
    classes_tr = f"hover:bg-slate-50 {classe_ligne}".strip()
    with ui.element("table").classes(classes_tab):
        with ui.element("thead"), ui.element("tr"):
            for titre, classes in colonnes:
                _th(titre, classes)
        with ui.element("tbody"):
            for rangee in rangees:
                with ui.element("tr").classes(classes_tr):
                    for indice, ((_, classes), texte) in enumerate(zip(colonnes, rangee, strict=True)):
                        classe_cell, libelle = (
                            classes_cellules[indice] if classes_cellules is not None else ("", None)
                        )
                        _td(texte, f"{classes} {classe_cell}".strip(), libelle=libelle)
            if not rangees:
                _rangee_vide(vide, len(colonnes))


def _barre_saisie(haut: bool = False) -> ui.element:
    bordure = "border-b" if haut else ""
    return ui.element("div").classes(f"w-full bg-slate-50 border-slate-200 fiche-barre-saisie {bordure}".strip())


def _totaux(totaux: Totaux) -> None:
    couleur = "negative" if totaux.solde > 0 else "positive" if totaux.solde == 0 else "warning"
    with ui.element("div").classes("w-full border-b border-slate-200 bg-slate-50 fiche-totaux"):
        _montant("Hébergement", totaux.hebergement)
        _montant("Taxe de séjour", totaux.taxe_sejour)
        _montant("Consommations", totaux.consommations)
        ui.element("div").classes("w-px self-stretch bg-slate-200 fiche-totaux-sep")
        _montant("Total TTC", totaux.total, "text-lg font-semibold")
        _montant("Réglé", totaux.regle)
        with ui.element("div").classes(f"rounded-md bg-{couleur}-soft text-{couleur} fiche-totaux-solde"):
            ui.label("Solde").classes("text-xs")
            ui.label(format_euros(totaux.solde)).classes("text-lg font-semibold tabular-nums")


def _montant(libelle: str, montant: int, classes: str = "text-base") -> None:
    with ui.column().classes("gap-0 fiche-totaux-item"):
        ui.label(libelle).classes("text-xs text-ardoise")
        ui.label(format_euros(montant)).classes(f"{classes} tabular-nums")


def _confirmation(titre: str, texte: str, action: str, sur_action: Callable[[], Awaitable[None]]) -> ui.dialog:
    async def executer() -> None:
        dialogue.close()
        await sur_action()

    with ui.dialog() as dialogue, ui.card().classes("w-[28rem] max-w-[95vw] gap-3 p-5"):
        ui.label(titre).classes("text-base font-semibold")
        ui.label(texte).classes("text-sm text-ardoise")
        with ui.row().classes("w-full justify-end gap-2 pt-2"):
            ui.button("Retour", on_click=dialogue.close).props("flat color=ardoise")
            ui.button(action, on_click=executer).props("color=negative")
    return dialogue


def _champ_euros(
    libelle: str,
    valeur: float | None = None,
    *,
    fleches: bool = True,
    autoriser_negatif: bool = False,
) -> ui.number:
    champ = ui.number(
        libelle,
        value=valeur,
        min=None if autoriser_negatif else 0,
        step=0.01 if fleches else None,
        precision=2,
        format="%.2f",
    )
    champ.props["suffix"] = "€"
    if not fleches:
        champ.props["step"] = "any"
        champ.classes("sans-fleches")
    return champ


def _champ_date(libelle: str) -> ui.date_input:
    champ = ui.date_input(libelle)
    champ.picker.props["mask"] = "DD/MM/YYYY"
    return champ


def _champ_date_sans_icone(valeur: str, prefixe: str, identifiant: int) -> ui.input:
    champ = (
        ui.input(value=valeur)
        .props(f"{PROPS_SAISIE} input-class=cursor-pointer")
        .classes("w-32")
        .mark(f"date-{prefixe}-{identifiant}")
    )
    with champ, ui.menu().props("no-parent-event no-focus").mark(f"menu-date-{prefixe}-{identifiant}") as menu_date:
        calendrier = ui.date(value=valeur, mask="DD/MM/YYYY").mark(f"calendrier-{prefixe}-{identifiant}")
    calendrier.bind_value(champ)
    calendrier.on_value_change(menu_date.close)
    champ.on("click", lambda: champ.enabled and menu_date.open())
    champ.on("keydown.tab", menu_date.close)
    champ.on("keydown.enter", menu_date.close)
    return champ


def _euros(montant: int) -> float:
    return montant / 100


def _prix_saisi(valeur: float | None) -> int | None:
    if valeur is None:
        return None
    try:
        return centimes(valeur)
    except (ArithmeticError, ValueError):
        return None


def _entier_positif(valeur: object) -> int | None:
    if isinstance(valeur, bool) or valeur is None:
        return None
    if isinstance(valeur, int):
        return valeur if valeur > 0 else None
    if isinstance(valeur, float) and valeur.is_integer():
        entier = int(valeur)
        return entier if entier > 0 else None
    return None


def _lire_date(texte: str | None) -> date | None:
    try:
        return datetime.strptime(texte or "", "%d/%m/%Y").date()
    except ValueError:
        return None


def _lire_brouillon(ligne: BrouillonLigne) -> dict:
    debut, fin = _lire_date(ligne.arrivee.value), _lire_date(ligne.depart.value)
    chambre_id = ligne.chambre.value
    if chambre_id is None or debut is None or fin is None:
        raise SejourInvalide("Choisissez la chambre et les dates d'arrivée et de départ")
    verifier_dates_sejour(debut, fin)
    prix_centimes = _prix_saisi(ligne.prix.value)
    return {
        "chambre_id": chambre_id,
        "type_chambre_id": ligne.type_chambre.value,
        "date_debut": debut,
        "date_fin": fin,
        "nom_client": (ligne.nom.value or "").strip() or None,
        "adultes": int(ligne.adultes.value or 0),
        "enfants": int(ligne.enfants.value or 0),
        "prix_nuit_centimes": 0 if prix_centimes is None else prix_centimes,
        "arrive": bool(ligne.arrive.value),
    }


def _catalogue_chambres() -> tuple[dict[int, str], dict[int, int | None], dict[int, str]]:
    chambres = lister_chambres()
    types_par_chambre = {chambre["id"]: chambre["type_chambre_id"] for chambre in chambres}
    return options_chambres(chambres), types_par_chambre, options_types_chambre()


def _ajuster_depart(ligne: BrouillonLigne) -> None:
    debut, fin = _lire_date(ligne.arrivee.value), _lire_date(ligne.depart.value)
    if debut and (fin is None or fin <= debut):
        ligne.depart.value = f"{debut + timedelta(days=1):%d/%m/%Y}"


def _lier_prix_sejour(
    arrivee: ui.date_input,
    depart: ui.date_input,
    prix: ui.number,
    montant: ui.number,
    *,
    apres_mise_a_jour: Callable[[], None] = lambda: None,
    au_total: Callable[[], bool] = lambda: False,
) -> _LienPrixSejour:
    synchronisation_en_cours = False

    def nb_nuits_valides() -> int | None:
        debut, fin = _lire_date(arrivee.value), _lire_date(depart.value)
        if debut is None or fin is None or fin <= debut:
            return None
        return nuits(debut, fin)

    def suspendre(action: Callable[[], None]) -> None:
        nonlocal synchronisation_en_cours
        precedent = synchronisation_en_cours
        synchronisation_en_cours = True
        try:
            action()
        finally:
            synchronisation_en_cours = precedent

    def synchroniser_montant() -> None:
        if synchronisation_en_cours:
            return

        def appliquer() -> None:
            nombre = nb_nuits_valides()
            montant.set_enabled(nombre is not None)
            if au_total():
                return
            if nombre is None:
                montant.value = None
                return
            prix_centimes = _prix_saisi(prix.value)
            montant.value = None if prix_centimes is None else _euros(montant_ligne(prix_centimes, nombre))

        suspendre(appliquer)
        apres_mise_a_jour()

    def synchroniser_prix() -> None:
        if synchronisation_en_cours:
            return
        nombre = nb_nuits_valides()
        if nombre is None:
            return
        if au_total():
            apres_mise_a_jour()
            return

        def appliquer() -> None:
            montant_centimes = _prix_saisi(montant.value)
            prix.value = (
                None if montant_centimes is None else _euros(prix_nuit_depuis_montant(montant_centimes, nombre))
            )

        suspendre(appliquer)
        apres_mise_a_jour()

    def sur_arrivee() -> None:
        if synchronisation_en_cours:
            return
        debut, fin = _lire_date(arrivee.value), _lire_date(depart.value)
        if debut and (fin is None or fin <= debut):
            suspendre(lambda: depart.set_value(f"{debut + timedelta(days=1):%d/%m/%Y}"))
        synchroniser_montant()

    arrivee.on_value_change(sur_arrivee)
    depart.on_value_change(synchroniser_montant)
    prix.on_value_change(synchroniser_montant)
    montant.on_value_change(synchroniser_prix)
    montant.on("blur", synchroniser_montant)
    return _LienPrixSejour(synchroniser_montant=synchroniser_montant, suspendre=suspendre)


def _mettre_a_jour_brouillon(
    ligne: BrouillonLigne,
    estimer_taxe: Callable[[date, date, int, int], int] | None = None,
) -> None:
    debut, fin = _lire_date(ligne.arrivee.value), _lire_date(ligne.depart.value)
    if debut is None or fin is None or fin <= debut:
        ligne.libelle_nuits.set_text("—")
        ligne.libelle_taxe.set_text("—")
        return
    nombre = nuits(debut, fin)
    ligne.libelle_nuits.set_text(str(nombre))
    adultes_val = int(ligne.adultes.value or 0)
    enfants_val = int(ligne.enfants.value or 0)
    taxe = estimer_taxe(debut, fin, adultes_val, enfants_val) if estimer_taxe else taxe_sejour(adultes_val, nombre)
    ligne.libelle_taxe.set_text(format_euros(taxe))


def _cellule_saisie(classes: str = "", *, libelle: str | None = None) -> ui.element:
    extra = f" {classes}" if classes else ""
    cellule = ui.element("td").classes(f"px-1 py-0.5 border-b border-slate-100 align-middle{extra}")
    if libelle:
        cellule.props["data-label"] = libelle
    return cellule


def _etiquette_colonne(classes: str, *, libelle: str | None = None) -> ui.label:
    with ui.element("td").classes(f"{TD} {classes} align-middle") as cellule:
        if libelle:
            cellule.props["data-label"] = libelle
        return ui.label("—")


def _monter_brouillon(
    corps: ui.element,
    options: dict[int, str],
    types_par_chambre: dict[int, int | None],
    types: dict[int, str],
    debut: date,
    fin: date,
    *,
    enregistrer: Callable[[], Awaitable[None]],
    annuler: Callable[[], None],
    estimer_taxe: Callable[[date, date, int, int], int] | None = None,
) -> BrouillonLigne:
    corps.clear()
    with corps, ui.element("tr").classes("ligne-ouverte fiche-sejour-ligne fiche-sejour-brouillon") as rangee:
        with _cellule_saisie("fiche-sej-arrive", libelle="Arrivé"):
            arrive = ui.checkbox(value=False).props('dense aria-label="Arrivé"').mark("arrive-ajout-sejour")
        with _cellule_saisie("fiche-sej-type fiche-champ-card", libelle="Type"):
            type_chambre = (
                ui.select(types, with_input=True, clearable=True)
                .props(f'{PROPS_SAISIE} aria-label="Type de chambre"')
                .classes("w-40")
                .mark("type-sejour-ajout")
            )
        with _cellule_saisie("fiche-sej-chambre fiche-champ-card", libelle="Chambre"):
            with ui.row().classes("no-wrap items-center gap-1 fiche-sej-chambre-ligne"):
                chambre = ui.select(options, with_input=True).props(PROPS_SAISIE).classes("w-40").mark("chambre-ajout")
                nom = ui.input(placeholder="Nom").props(PROPS_SAISIE).classes("w-32")
        libelle_nuits = _etiquette_colonne(f"{A_DROITE} fiche-sej-nuits", libelle="Nb nuits")
        with _cellule_saisie("fiche-sej-debut fiche-champ-card", libelle="Début"):
            arrivee = _champ_date("").props(PROPS_SAISIE).classes("w-28").mark("arrivee-ajout-sejour")
        with _cellule_saisie("fiche-sej-fin fiche-champ-card", libelle="Fin"):
            depart = _champ_date("").props(PROPS_SAISIE).classes("w-28").mark("depart-ajout-sejour")
        with _cellule_saisie("fiche-sej-prix fiche-champ-card", libelle="Prix TTC/nuit"):
            prix = (
                _champ_euros("", _euros(DEFAUTS_LIGNE["prix_nuit_centimes"]))
                .props(PROPS_SAISIE)
                .classes("w-24")
                .mark("prix-nuit-ajout-sejour")
            )
        with _cellule_saisie("fiche-sej-montant fiche-champ-card", libelle="Montant"):
            montant = (
                _champ_euros("", _euros(DEFAUTS_LIGNE["prix_nuit_centimes"]))
                .props(f'{PROPS_SAISIE} input-class="text-right font-semibold"')
                .classes("w-28")
                .mark("prix-total-ajout-sejour")
            )
        with _cellule_saisie("fiche-sej-adultes fiche-champ-card", libelle="Adultes"):
            adultes = (
                ui.number(value=DEFAUTS_LIGNE["adultes"], min=0, precision=0, format="%d")
                .props(PROPS_SAISIE)
                .classes("w-14")
            )
        with _cellule_saisie("fiche-sej-enfants fiche-champ-card", libelle="Enfants"):
            enfants = (
                ui.number(value=DEFAUTS_LIGNE["enfants"], min=0, precision=0, format="%d")
                .props(PROPS_SAISIE)
                .classes("w-14")
            )
        libelle_taxe = _etiquette_colonne(f"{A_DROITE} fiche-sej-taxe", libelle="Taxe de séjour")
        with ui.element("td").classes(f"{TD} align-middle fiche-sej-actions"):
            with ui.row().classes("no-wrap items-center justify-end gap-2 fiche-sej-actions-ligne") as actions:
                (
                    ui.button(icon="delete", on_click=annuler)
                    .props('flat dense round color=negative aria-label="Supprimer la ligne en cours"')
                    .tooltip("Supprimer la ligne en cours")
                )
                ui.button("Annuler", on_click=annuler).props("flat color=ardoise")
                ui.button("Enregistrer", on_click=enregistrer).mark("enregistrer-ajout-sejour")
    ui.run_javascript(f"""
        requestAnimationFrame(() => {{
            const rangee = getHtmlElement({rangee.id});
            const actions = getHtmlElement({actions.id});
            if (!rangee || !actions) return;
            const corps = rangee.parentElement;
            const tableau = corps.parentElement;
            const defilement = tableau.parentElement;
            const panneau = defilement.parentElement;

            function disposerActions() {{
                if (!defilement.clientWidth) return;
                // Mesurer le tableau avec les boutons dans leur cellule.
                actions.classList.remove('absolute', 'right-3', 'bottom-1');
                if (getComputedStyle(tableau).display !== 'table') {{
                    panneau.style.paddingBottom = '';
                    return;
                }}
                const deborde = tableau.scrollWidth > defilement.clientWidth;
                actions.classList.toggle('absolute', deborde);
                actions.classList.toggle('right-3', deborde);
                actions.classList.toggle('bottom-1', deborde);
                panneau.style.paddingBottom = deborde ? `${{actions.offsetHeight + 8}}px` : '';
            }}

            const redimensionnement = new ResizeObserver(disposerActions);
            redimensionnement.observe(defilement);
            redimensionnement.observe(tableau);
            const fermeture = new MutationObserver(() => {{
                if (rangee.parentElement === corps) return;
                redimensionnement.disconnect();
                panneau.style.paddingBottom = '';
                fermeture.disconnect();
            }});
            fermeture.observe(corps, {{ childList: true }});
        }});
    """)
    ligne = BrouillonLigne(
        chambre=chambre,
        type_chambre=type_chambre,
        nom=nom,
        arrivee=arrivee,
        depart=depart,
        adultes=adultes,
        enfants=enfants,
        prix=prix,
        montant=montant,
        libelle_nuits=libelle_nuits,
        libelle_taxe=libelle_taxe,
        arrive=arrive,
    )

    def sur_champs() -> None:
        _mettre_a_jour_brouillon(ligne, estimer_taxe)

    premiere_chambre_choisie = False

    def proposer_type(evenement) -> None:
        nonlocal premiere_chambre_choisie
        if evenement.value is None or premiere_chambre_choisie:
            return
        premiere_chambre_choisie = True
        type_propose = types_par_chambre.get(evenement.value)
        if type_chambre.value is None and type_propose in types:
            type_chambre.value = type_propose

    lien = _lier_prix_sejour(arrivee, depart, prix, montant, apres_mise_a_jour=sur_champs)

    def initialiser_dates() -> None:
        depart.value = f"{fin:%d/%m/%Y}"
        arrivee.value = f"{debut:%d/%m/%Y}"
        _ajuster_depart(ligne)

    lien.suspendre(initialiser_dates)
    lien.synchroniser_montant()
    chambre.on_value_change(proposer_type)
    adultes.on_value_change(sur_champs)
    enfants.on_value_change(sur_champs)
    return ligne


def _dialogue_clients(appliquer: Callable[[dict], Awaitable[None]]) -> Callable[..., None]:
    generation = 0
    creation_en_cours = False
    contexte_ouverture: tuple[str, str | None, str | None] = ("", None, None)

    with ui.dialog() as dialogue, ui.card().classes("w-[38rem] max-w-[95vw] gap-3 p-5"):
        ui.label("Choisir un client").classes("text-base font-semibold")
        with ui.row().classes("w-full items-center no-wrap gap-2"):
            recherche = (
                ui.input(placeholder="Rechercher un client")
                .props("clearable autofocus")
                .classes("flex-1")
                .mark("recherche-client")
            )
            bouton_plus = ui.button("+").props("flat").classes("text-lg min-w-10 px-3")
            bouton_plus.tooltip("Créer ce client")
            bouton_plus.set_enabled(False)
            bouton_plus.mark("creer-client")
        liste = ui.column().classes("w-full gap-0 max-h-80 overflow-y-auto")

    def autoriser() -> None:
        bouton_plus.set_enabled(bool((recherche.value or "").strip()) and not creation_en_cours)

    async def choisir(client: dict) -> None:
        dialogue.close()
        await appliquer(client)

    def afficher(clients: list[dict]) -> None:
        liste.clear()
        with liste:
            if not clients:
                ui.label("Aucun client ne correspond").classes("text-sm text-ardoise px-1 py-2")
                return
            for client in clients:
                (
                    ui.button(libelle_client(client), on_click=lambda choisi=client: choisir(choisi))
                    .props("flat align=left")
                    .classes("w-full justify-start font-normal")
                    .mark(f"resultat-client-{client['id']}")
                )

    async def rafraichir() -> None:
        nonlocal generation
        generation += 1
        courant = generation
        texte = recherche.value or ""
        initial, telephone, email = contexte_ouverture
        utiliser_contexte = texte == initial or not texte.strip()
        trouves = await run_io(
            rechercher_clients,
            texte,
            telephone=telephone if utiliser_contexte else None,
            email=email if utiliser_contexte else None,
        )
        if courant != generation or liste.is_deleted:
            return
        afficher(trouves)
        autoriser()

    async def creer() -> None:
        nonlocal creation_en_cours
        nom = (recherche.value or "").strip()
        if not nom or creation_en_cours:
            return
        creation_en_cours = True
        bouton_plus.set_enabled(False)
        try:
            nouveau_id = await run_io(creer_client, nom)
            client = await run_io(lire_client, nouveau_id)
        except Exception:
            logger.exception("Création du client impossible")
            creation_en_cours = False
            autoriser()
            ui.notify("Le client n'a pas pu être créé", type="warning")
            return
        creation_en_cours = False
        if client is None:
            autoriser()
            ui.notify("Le client n'a pas pu être créé", type="warning")
            return
        dialogue.close()
        ui.notify("Client créé", type="positive")
        await appliquer(client)

    def ouvrir(texte: str = "", *, telephone: str | None = None, email: str | None = None) -> None:
        nonlocal contexte_ouverture
        contexte_ouverture = (texte, telephone, email)
        dialogue.open()
        if (recherche.value or "") != texte:
            recherche.set_value(texte)
            return
        autoriser()
        background_tasks.create(rafraichir(), context=liste)

    recherche.on_value_change(autoriser)
    recherche.on_value_change(rafraichir)
    bouton_plus.on_click(creer)
    return ouvrir


_SLOT_OPTION_CHAMBRE_SEJOUR = """
<q-item v-bind="props.itemProps" :class="props.selected ? 'bg-primary-pale' : ''">
  <q-item-section>
    <div class="row items-center no-wrap justify-between gap-2 w-full">
      <div class="row items-center no-wrap gap-2 min-w-0">
        <span
          class="inline-block w-2.5 h-2.5 rounded-full shrink-0"
          :class="props.opt.etat === 'pret' ? 'bg-positive' : 'bg-warning'"
          :title="props.opt.etat_label"
          :aria-label="props.opt.etat_label"
        ></span>
        <span
          class="truncate"
          :class="[
            props.opt.type_compatible ? 'text-positive font-semibold' : 'text-slate-800',
            !props.opt.type_compatible && props.selected ? 'font-medium' : '',
          ]"
        >{{ props.opt.label }}</span>
      </div>
      <q-icon
        v-if="props.opt.occupee"
        name="close"
        color="negative"
        size="18px"
        class="shrink-0"
        title="Déjà occupée sur cette période"
        aria-label="Déjà occupée sur cette période"
      ></q-icon>
    </div>
  </q-item-section>
</q-item>
"""


class _SelectChambre(ui.select):
    """Select de chambre conservant les métadonnées visuelles de chaque option lors des mises à jour."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self._meta_chambres: dict[int, dict[str, Any]] = {}
        super().__init__(*args, **kwargs)
        with self._props.suspend_updates():
            for cle, valeur in ui.select._default_props.items():
                self._props.setdefault(cle, valeur)

    def _update_options(self) -> None:
        super()._update_options()
        for item in self._props["options"]:
            chambre_id = self._values[item["value"]]
            details = self._meta_chambres.get(chambre_id)
            if details:
                item.update(details)

    def definir_meta_chambres(self, meta: dict[int, dict[str, Any]], *, mettre_a_jour: bool = True) -> None:
        self._meta_chambres = meta
        if mettre_a_jour:
            self.update()


def _chambre_compatible_type(chambre: dict, type_sejour_id: int | None) -> bool:
    if type_sejour_id is None:
        return False
    return chambre.get("type_chambre_id") == type_sejour_id or type_sejour_id in chambre.get("types_virtuels_ids", ())


def _meta_options_chambres(
    chambres: list[dict],
    *,
    occupees: set[int],
    type_sejour_id: int | None,
) -> dict[int, dict[str, Any]]:
    return {
        chambre["id"]: {
            "etat": chambre["etat"],
            "etat_label": chambre["etat_label"],
            "occupee": chambre["id"] in occupees,
            "type_compatible": _chambre_compatible_type(chambre, type_sejour_id),
        }
        for chambre in chambres
    }


def _donnees_dialogue_ligne(
    debut: date,
    fin: date,
    *,
    sejour_exclu_id: int | None = None,
    reservation_exclue_id: int | None = None,
) -> tuple[list[dict], dict[int, str], set[int]]:
    return (
        lister_chambres(),
        options_types_chambre(),
        chambres_occupees(
            debut,
            fin,
            sejour_exclu_id=sejour_exclu_id,
            reservation_exclue_id=reservation_exclue_id,
        ),
    )


def _dialogue_ligne(
    user_id: int | None,
    apres: Callable[[], Awaitable[None]],
    *,
    sur_enregistrer: Callable[[int, dict], Awaitable[None]] | None = None,
    sur_supprimer: Callable[[int], Awaitable[None]] | None = None,
    estimer_taxe: Callable[[date, date, int, int], int] | None = None,
    est_brouillon: bool = False,
    reservation_exclue_id: int | None = None,
    lignes_brouillon: Callable[[], list[dict]] | None = None,
) -> Callable[[dict], Awaitable[None]]:
    sejour_id: int | None = None
    suppression_armee = False
    au_total = False
    chambres_catalogue: list[dict] = []
    occupees_courantes: set[int] = set()
    periode_chargee: tuple[date, date] | None = None
    generation_occupation = 0
    initialisation_en_cours = False

    def occupees_brouillon(debut: date, fin: date) -> set[int]:
        if lignes_brouillon is None or fin <= debut:
            return set()
        return {
            int(item["chambre_id"])
            for item in lignes_brouillon()
            if item.get("id") != sejour_id
            and item.get("chambre_id") is not None
            and periodes_se_chevauchent(debut, fin, item["date_debut"], item["date_fin"])
        }

    def actualiser_meta_chambres() -> None:
        chambre.definir_meta_chambres(
            _meta_options_chambres(
                chambres_catalogue,
                occupees=occupees_courantes,
                type_sejour_id=type_chambre.value,
            )
        )

    async def charger_occupation(courant: int, debut: date, fin: date) -> None:
        nonlocal occupees_courantes
        sejour_exclu_id = None if est_brouillon else sejour_id
        occupees_base = await run_io(
            chambres_occupees,
            debut,
            fin,
            sejour_exclu_id=sejour_exclu_id,
            reservation_exclue_id=reservation_exclue_id,
        )
        if courant != generation_occupation or chambre.is_deleted or occupees_base is None:
            return
        occupees_courantes = set(occupees_base) | occupees_brouillon(debut, fin)
        actualiser_meta_chambres()

    def synchroniser_occupation() -> None:
        nonlocal generation_occupation, occupees_courantes, periode_chargee
        if initialisation_en_cours:
            return
        debut, fin = _lire_date(arrivee.value), _lire_date(depart.value)
        if debut is None or fin is None or fin <= debut:
            if periode_chargee is not None or occupees_courantes:
                generation_occupation += 1
                periode_chargee = None
                occupees_courantes = set()
                actualiser_meta_chambres()
            return
        if (debut, fin) == periode_chargee:
            return
        periode_chargee = (debut, fin)
        generation_occupation += 1
        courant = generation_occupation
        background_tasks.create(charger_occupation(courant, debut, fin), context=chambre)

    def apercu_a_jour() -> None:
        synchroniser_occupation()
        debut, fin = _lire_date(arrivee.value), _lire_date(depart.value)
        if debut is None or fin is None or fin <= debut:
            apercu.set_text("Le départ doit être après l'arrivée.")
            return
        nombre = nuits(debut, fin)
        prix_centimes = _prix_saisi(prix.value)
        montant_total = _prix_saisi(montant.value) if au_total else montant_ligne(prix_centimes or 0, nombre)
        adultes_val = int(adultes.value or 0)
        enfants_val = int(enfants.value or 0)
        taxe = estimer_taxe(debut, fin, adultes_val, enfants_val) if estimer_taxe else taxe_sejour(adultes_val, nombre)
        apercu.set_text(
            f"{nombre} nuit{'s' if nombre > 1 else ''} · montant "
            f"{'—' if montant_total is None else format_euros(montant_total)}"
            f" · taxe de séjour {format_euros(taxe)}"
        )

    async def enregistrer() -> None:
        debut, fin = _lire_date(arrivee.value), _lire_date(depart.value)
        if chambre.value is None or debut is None or fin is None:
            ui.notify("Choisissez la chambre et les dates d'arrivée et de départ", type="warning")
            return
        prix_centimes = _prix_saisi(prix.value)
        montant_total = _prix_saisi(montant.value) if au_total else None
        if au_total and montant_total is None:
            ui.notify("Indiquez le prix total du séjour", type="warning")
            return
        champs = {
            "chambre_id": chambre.value,
            "type_chambre_id": type_chambre.value,
            "date_debut": debut,
            "date_fin": fin,
            "adultes": int(adultes.value or 0),
            "enfants": int(enfants.value or 0),
            "prix_nuit_centimes": 0 if prix_centimes is None else prix_centimes,
            "montant_total_centimes": montant_total,
            "nom_client": nom.value,
            "user_id": user_id,
        }
        try:
            if sur_enregistrer is not None:
                await sur_enregistrer(sejour_id, champs)
            else:
                await run_io(modifier_sejour, sejour_id, **champs)
        except SejourInvalide as erreur:
            ui.notify(str(erreur), type="warning")
            return
        dialogue.close()
        await apres()
        ui.notify("Ligne modifiée", type="positive")

    async def supprimer() -> None:
        nonlocal suppression_armee
        if not suppression_armee:
            suppression_armee = True
            bouton_supprimer.set_text("Confirmer la suppression")
            return
        try:
            if sur_supprimer is not None:
                await sur_supprimer(sejour_id)
            else:
                await run_io(supprimer_sejour, sejour_id, user_id)
        except SejourInvalide as erreur:
            ui.notify(str(erreur), type="warning")
            suppression_armee = False
            bouton_supprimer.set_text("Supprimer la ligne")
            return
        dialogue.close()
        await apres()
        ui.notify("Ligne supprimée", type="positive")

    with ui.dialog() as dialogue, ui.card().classes("w-[34rem] max-w-[95vw] gap-4 p-4 sm:p-5"):
        titre = ui.label().classes("text-base font-semibold")
        type_chambre = (
            ui.select({}, label="Type de chambre", with_input=True, clearable=True)
            .classes("w-full")
            .mark("type-sejour-modification")
        )
        chambre = (
            _SelectChambre({}, label="Chambre", with_input=True)
            .classes("w-full")
            .mark("chambre-dialogue-ligne")
        )
        chambre.add_slot("option", _SLOT_OPTION_CHAMBRE_SEJOUR)
        with ui.element("div").classes("w-full fiche-dialogue-grille"):
            arrivee = _champ_date("Arrivée").mark("arrivee-ligne")
            depart = _champ_date("Départ").mark("depart-ligne")
            adultes = ui.number("Adultes", min=0, precision=0, format="%d").on_value_change(apercu_a_jour)
            enfants = ui.number("Enfants", min=0, precision=0, format="%d").on_value_change(apercu_a_jour)
            prix = _champ_euros("Prix TTC/nuit").mark("prix-nuit-ligne")
            montant = _champ_euros("Prix total TTC").mark("prix-total-ligne")
        nom = ui.input("Nom sur le séjour, si différent du client").classes("w-full")
        apercu = ui.label().classes("text-sm text-ardoise tabular-nums")
        with ui.row().classes("w-full items-center gap-2 pt-1 flex-wrap"):
            bouton_supprimer = ui.button("Supprimer la ligne", icon="delete", on_click=supprimer).props(
                "flat color=negative"
            )
            ui.space()
            ui.button("Annuler", on_click=dialogue.close).props("flat color=ardoise")
            ui.button("Enregistrer", on_click=enregistrer).mark("enregistrer-ligne")

    type_chambre.on_value_change(lambda _: None if initialisation_en_cours else actualiser_meta_chambres())
    lien = _lier_prix_sejour(arrivee, depart, prix, montant, apres_mise_a_jour=apercu_a_jour, au_total=lambda: au_total)

    async def ouvrir(ligne: dict) -> None:
        nonlocal sejour_id, suppression_armee, au_total
        nonlocal chambres_catalogue, occupees_courantes, periode_chargee
        nonlocal generation_occupation, initialisation_en_cours
        debut_init, fin_init = ligne["date_debut"], ligne["date_fin"]
        sejour_cible_id = ligne["id"]
        charge = await run_io(
            _donnees_dialogue_ligne,
            debut_init,
            fin_init,
            sejour_exclu_id=None if est_brouillon else sejour_cible_id,
            reservation_exclue_id=reservation_exclue_id,
        )
        if charge is None:
            return
        chambres, types, occupees_base = charge
        options = options_chambres(chambres)
        if not options:
            ui.notify("Ajoutez d'abord une chambre", type="warning")
            return
        sejour_id = sejour_cible_id
        suppression_armee = False
        montant_total = ligne.get("montant_total_centimes")
        au_total = montant_total is not None
        prix.set_visibility(not au_total)
        titre.set_text(
            "Ligne de séjour · chambre à choisir"
            if ligne.get("chambre_id") is None
            else f"Ligne de séjour · chambre {ligne['chambre_nom']}"
        )
        generation_occupation += 1
        chambres_catalogue = chambres
        periode_chargee = (debut_init, fin_init) if fin_init > debut_init else None
        occupees_courantes = set(occupees_base) | occupees_brouillon(debut_init, fin_init)
        type_id = ligne.get("type_chambre_id")
        type_selectionne = type_id if type_id in types else None
        initialisation_en_cours = True
        try:
            type_chambre.set_options(types, value=type_selectionne)
            chambre.definir_meta_chambres(
                _meta_options_chambres(
                    chambres_catalogue,
                    occupees=occupees_courantes,
                    type_sejour_id=type_selectionne,
                ),
                mettre_a_jour=False,
            )
            chambre.set_options(options, value=ligne["chambre_id"] if ligne.get("chambre_id") in options else None)

            def remplir() -> None:
                arrivee.value = f"{debut_init:%d/%m/%Y}"
                depart.value = f"{fin_init:%d/%m/%Y}"
                adultes.value = ligne["adultes"]
                enfants.value = ligne["enfants"]
                prix.value = _euros(ligne["prix_nuit_centimes"])
                if montant_total is not None:
                    montant.value = _euros(montant_total)
                nom.value = ligne["nom_client"] or ""

            lien.suspendre(remplir)
        finally:
            initialisation_en_cours = False
        bouton_supprimer.set_text("Supprimer la ligne")
        lien.synchroniser_montant()
        dialogue.open()

    return ouvrir


def _dupliquer_et_uuid(
    reservation_id: int,
    user_id: int | None = None,
    *,
    nouvelle_date_debut: date | None = None,
    nouvelle_date_fin: date | None = None,
    chambres_par_sejour: dict[int, int] | None = None,
    statut: StatutReservation | str | None = None,
    copier_sejours: bool = True,
    copier_consommations: bool = True,
    copier_notes: bool = True,
) -> str | None:
    nouvelle_id = dupliquer_reservation(
        reservation_id,
        user_id,
        nouvelle_date_debut=nouvelle_date_debut,
        nouvelle_date_fin=nouvelle_date_fin,
        chambres_par_sejour=chambres_par_sejour,
        statut=statut,
        copier_sejours=copier_sejours,
        copier_consommations=copier_consommations,
        copier_notes=copier_notes,
    )
    return uuid_reservation(nouvelle_id)


def _remplir_dialogue_duplication(
    dialogue: ui.dialog,
    *,
    reservation_id: int,
    user_id: int | None,
    nom_affiche: str,
    donnees: dict,
    options_chambres: dict[int, str],
    valeurs: dict,
    en_cours_getter: Callable[[], bool],
    en_cours_setter: Callable[[bool], None],
) -> None:
    lignes = sorted(donnees["lignes"], key=lambda ligne: (ligne["date_debut"], ligne["id"]))
    nb_sejours = len(lignes)
    nb_consos = len(donnees["consommations"])
    a_des_notes = bool((str(valeurs.get("notes") or "")).strip() or (str(valeurs.get("facturation") or "")).strip())

    statut_source = donnees["reservation"]["statut"]
    statut_defaut = (
        StatutReservation.option_devis.value
        if statut_source == StatutReservation.option_devis
        else StatutReservation.confirmee.value
    )
    options_statuts = {
        statut.value: STATUT_SEJOUR[statut].libelle
        for statut in (StatutReservation.confirmee, StatutReservation.option_devis)
    }

    ui.label("Dupliquer la réservation").classes("text-base font-semibold")
    ui.label(f"Depuis la réservation n° {reservation_id} · {nom_affiche}").classes("text-xs text-ardoise -mt-3")

    statut_select = (
        ui.select(options_statuts, label="Statut de la copie", value=statut_defaut)
        .classes("w-full")
        .mark("statut-duplication")
    )

    with ui.column().classes("w-full gap-1.5"):
        ui.label("Éléments à copier").classes("text-xs font-semibold text-ardoise uppercase tracking-wide")
        case_sejours = (
            ui.checkbox(
                f"Séjours ({nb_sejours})" if nb_sejours else "Séjours (aucun)",
                value=nb_sejours > 0,
            )
            .props("dense")
            .mark("copier-sejours-duplication")
        )
        if not nb_sejours:
            case_sejours.disable()
        case_consommations = (
            ui.checkbox(
                f"Consommations ({nb_consos})" if nb_consos else "Consommations (aucune)",
                value=nb_consos > 0,
            )
            .props("dense")
            .mark("copier-consommations-duplication")
        )
        if not nb_consos:
            case_consommations.disable()
        case_notes = (
            ui.checkbox("Notes (réservation et facturation)", value=a_des_notes)
            .props("dense")
            .mark("copier-notes-duplication")
        )
        if not a_des_notes:
            case_notes.disable()
        ui.label(
            "Le client, l'occupant, les coordonnées, les horaires et le partenaire sont conservés. "
            "Les règlements, factures, devis, l'historique, le rcode et le statut « Arrivé » ne sont pas copiés."
        ).classes("text-xs text-ardoise")

    arrivee: ui.date_input | None = None
    depart: ui.date_input | None = None
    meme_periode = True
    chambres_selects: dict[int, ui.select] = {}

    if nb_sejours > 0:
        debut_src = min(ligne["date_debut"] for ligne in lignes)
        fin_src = max(ligne["date_fin"] for ligne in lignes)
        meme_periode = len({(ligne["date_debut"], ligne["date_fin"]) for ligne in lignes}) == 1
        duree_courante = (fin_src - debut_src).days
        synchronisation_dates = False
        generation_conflits = 0
        labels_periodes_sejours: list[tuple[dict, ui.label]] = []

        with ui.column().classes("w-full gap-3") as section_sejours:
            section_sejours.bind_visibility_from(case_sejours, "value")
            ui.separator()
            ui.label("Dates et chambres").classes("text-xs font-semibold text-ardoise uppercase tracking-wide")
            with ui.element("div").classes("w-full fiche-dialogue-grille"):
                arrivee = _champ_date("Arrivée").mark("arrivee-duplication")
                depart = _champ_date("Départ").mark("depart-duplication")
                arrivee.value = f"{debut_src:%d/%m/%Y}"
                depart.value = f"{fin_src:%d/%m/%Y}"
                if not meme_periode:
                    depart.disable()
            if not meme_periode:
                ui.label(
                    "Les séjours ont des dates différentes : chaque séjour sera décalé du même nombre de jours."
                ).classes("text-xs text-ardoise")

            if nb_sejours == 1:
                ligne = lignes[0]
                chambre_init = ligne["chambre_id"] if ligne["chambre_id"] in options_chambres else None
                chambres_selects[ligne["id"]] = (
                    ui.select(options_chambres, label="Chambre", value=chambre_init, with_input=True)
                    .classes("w-full")
                    .mark(f"chambre-duplication-{ligne['id']}")
                )
            else:
                with ui.column().classes("w-full gap-2 max-h-44 overflow-y-auto pr-1"):
                    for index, ligne in enumerate(lignes):
                        chambre_init = ligne["chambre_id"] if ligne["chambre_id"] in options_chambres else None
                        with ui.column().classes("w-full gap-0.5"):
                            if not meme_periode:
                                lbl_periode = ui.label(
                                    f"{date_courte(ligne['date_debut'])} → {date_courte(ligne['date_fin'])}"
                                    f" · {ligne['nuits']} nuit{'s' if ligne['nuits'] > 1 else ''}"
                                ).classes("text-xs text-ardoise")
                                labels_periodes_sejours.append((ligne, lbl_periode))
                            chambres_selects[ligne["id"]] = (
                                ui.select(
                                    options_chambres,
                                    label=f"Chambre (séjour {index + 1})",
                                    value=chambre_init,
                                    with_input=True,
                                )
                                .classes("w-full")
                                .mark(f"chambre-duplication-{ligne['id']}")
                            )

            apercu = ui.label().classes("text-sm text-ardoise tabular-nums").mark("apercu-duplication")
            zone_disponibilite = ui.column().classes("w-full gap-1")

        def mettre_a_jour_apercu() -> tuple[date | None, date | None]:
            assert arrivee is not None and depart is not None
            debut = _lire_date(arrivee.value)
            fin = _lire_date(depart.value)
            if debut is None or fin is None or fin <= debut:
                apercu.set_text("")
                return debut, fin
            nb_nuits = nuits(debut, fin)
            apercu.set_text(
                f"{nb_nuits} nuit{'s' if nb_nuits > 1 else ''} · {nb_sejours} séjour{'s' if nb_sejours > 1 else ''}"
            )
            if not meme_periode:
                delta = debut - debut_src
                for ligne, lbl in labels_periodes_sejours:
                    d_l = ligne["date_debut"] + delta
                    f_l = ligne["date_fin"] + delta
                    n_l = nuits(d_l, f_l)
                    lbl.set_text(
                        f"{date_courte(d_l)} → {date_courte(f_l)} · {n_l} nuit{'s' if n_l > 1 else ''}"
                    )
            return debut, fin

        async def verifier_disponibilite(courant: int, periodes: list[tuple[int, date, date]]) -> None:
            conflits = await run_io(conflits_sejours, periodes)
            if courant != generation_conflits or zone_disponibilite.is_deleted:
                return
            zone_disponibilite.clear()
            with zone_disponibilite:
                if conflits:
                    with (
                        ui.column()
                        .classes(
                            "w-full gap-1 px-3 py-2 rounded-md bg-amber-50 border border-amber-300 text-amber-900"
                        )
                        .mark("alerte-conflit-duplication")
                    ):
                        ui.label(
                            "Chevauchement détecté sur le planning (la duplication reste possible) :"
                        ).classes("text-xs font-semibold")
                        for conflit in conflits:
                            ui.label(
                                f"• Chambre {conflit['chambre_nom']} : "
                                f"{date_courte(conflit['date_debut'])} → {date_courte(conflit['date_fin'])}"
                            ).classes("text-xs tabular-nums")
                else:
                    with (
                        ui.row()
                        .classes(
                            "w-full items-center gap-1.5 px-3 py-2 rounded-md "
                            "bg-positive-soft text-positive border border-emerald-200"
                        )
                        .mark("disponibilite-ok-duplication")
                    ):
                        ui.icon("check_circle", size="1rem")
                        ui.label(
                            "Chambre disponible sur cette période."
                            if nb_sejours == 1
                            else "Toutes les chambres sont disponibles sur cette période."
                        ).classes("text-xs font-medium")

        def lancer_verification(_evenement=None) -> None:
            nonlocal generation_conflits
            generation_conflits += 1
            courant = generation_conflits
            debut, fin = mettre_a_jour_apercu()
            zone_disponibilite.clear()
            if debut is None or fin is None or fin <= debut:
                with zone_disponibilite:
                    ui.label("Le départ doit être après l'arrivée.").classes("text-xs font-medium text-warning")
                return
            if any(select_ch.value is None for select_ch in chambres_selects.values()):
                with zone_disponibilite:
                    ui.label("Choisissez une chambre pour chaque séjour.").classes("text-xs text-ardoise")
                return
            delta = debut - debut_src
            periodes = [
                (
                    int(chambres_selects[ligne["id"]].value),
                    debut if meme_periode else ligne["date_debut"] + delta,
                    fin if meme_periode else ligne["date_fin"] + delta,
                )
                for ligne in lignes
            ]
            background_tasks.create(verifier_disponibilite(courant, periodes), context=zone_disponibilite)

        def sur_arrivee_change(_evenement=None) -> None:
            nonlocal synchronisation_dates
            if synchronisation_dates:
                return
            assert arrivee is not None and depart is not None
            debut = _lire_date(arrivee.value)
            if debut is not None:
                synchronisation_dates = True
                try:
                    nouveau_depart = (
                        debut + timedelta(days=max(duree_courante, 1))
                        if meme_periode
                        else fin_src + (debut - debut_src)
                    )
                    depart.set_value(f"{nouveau_depart:%d/%m/%Y}")
                finally:
                    synchronisation_dates = False
            lancer_verification()

        def sur_depart_change(_evenement=None) -> None:
            nonlocal synchronisation_dates, duree_courante
            if synchronisation_dates:
                return
            if meme_periode:
                assert arrivee is not None and depart is not None
                debut = _lire_date(arrivee.value)
                fin = _lire_date(depart.value)
                if debut is not None and fin is not None and fin > debut:
                    duree_courante = (fin - debut).days
            lancer_verification()

        assert arrivee is not None and depart is not None
        arrivee.on_value_change(sur_arrivee_change)
        depart.on_value_change(sur_depart_change)
        for select_ch in chambres_selects.values():
            select_ch.on_value_change(lancer_verification)
        case_sejours.on_value_change(lambda e: e.value and lancer_verification())
        lancer_verification()

    async def confirmer() -> None:
        if en_cours_getter() or bouton_confirmer.is_deleted:
            return
        copier_sejours = bool(case_sejours.value)
        copier_consommations = bool(case_consommations.value)
        copier_notes = bool(case_notes.value)
        statut_choisi = statut_select.value
        nouvelle_date_debut: date | None = None
        nouvelle_date_fin: date | None = None
        chambres_par_sejour: dict[int, int] | None = None

        if copier_sejours and nb_sejours > 0:
            assert arrivee is not None and depart is not None
            debut = _lire_date(arrivee.value)
            fin = _lire_date(depart.value)
            if debut is None or fin is None:
                ui.notify("Indiquez des dates d'arrivée et de départ valides", type="warning")
                return
            if meme_periode:
                try:
                    verifier_dates_sejour(debut, fin)
                except SejourInvalide as erreur:
                    ui.notify(str(erreur), type="warning")
                    return
                nouvelle_date_debut = debut
                nouvelle_date_fin = fin
            else:
                nouvelle_date_debut = debut
                nouvelle_date_fin = None
            if any(select_ch.value is None for select_ch in chambres_selects.values()):
                ui.notify("Choisissez une chambre pour chaque séjour", type="warning")
                return
            chambres_par_sejour = {sejour_id: int(select_ch.value) for sejour_id, select_ch in chambres_selects.items()}

        en_cours_setter(True)
        bouton_confirmer.disable()
        try:
            nouvel_uuid = await run_io(
                _dupliquer_et_uuid,
                reservation_id,
                user_id,
                nouvelle_date_debut=nouvelle_date_debut,
                nouvelle_date_fin=nouvelle_date_fin,
                chambres_par_sejour=chambres_par_sejour,
                statut=statut_choisi,
                copier_sejours=copier_sejours,
                copier_consommations=copier_consommations,
                copier_notes=copier_notes,
            )
        except (FicheInvalide, SejourInvalide) as erreur:
            ui.notify(str(erreur), type="warning")
        else:
            dialogue.close()
            ui.notify("Réservation dupliquée", type="positive")
            if nouvel_uuid:
                ui.navigate.to(f"/reservations/{nouvel_uuid}")
        finally:
            en_cours_setter(False)
            if not bouton_confirmer.is_deleted:
                bouton_confirmer.enable()

    with ui.row().classes("w-full justify-end gap-2 pt-1 flex-wrap"):
        ui.button("Annuler", on_click=dialogue.close).props("flat color=ardoise")
        bouton_confirmer = (
            ui.button("Dupliquer la réservation", icon="content_copy", on_click=confirmer)
            .props("color=primary")
            .mark("confirmer-duplication")
        )
