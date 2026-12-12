import asyncio
from collections.abc import Awaitable, Callable, Iterable
from datetime import UTC, date, datetime, timedelta
from functools import partial

from nicegui import app, background_tasks, ui

from ma_receptionniste.consommation_recurrente import chambres_du_sejour, jours_du_sejour, jours_par_chambre
from ma_receptionniste.consultations import (
    STATUT_SEJOUR,
    fiche_sejour,
    fiche_sejour_par_uuid,
    lister_produits,
)
from ma_receptionniste.etiquettes import (
    EtiquetteInvalide,
    ajouter_etiquette_sejour,
    lister_etiquettes,
    retirer_etiquette_sejour,
)
from ma_receptionniste.facturation import (
    aujourd_hui_hotel,
    format_euros,
    montant_ligne,
    nuits,
)
from ma_receptionniste.models import (
    LIBELLES_STATUT_TAXE,
    Client,
    ModeCalculTaxeSejour,
    ModeReglement,
    Reservation,
    StatutCollecteTaxe,
    StatutReservation,
    TypeFacture,
)
from ma_receptionniste.pages.clients import PAYS_COURANTS
from ma_receptionniste.pages.composants.facture import (
    afficher_facture,
    bouton_devis,
    confirmer_annulation_facture,
    enregistrer_routes_pdf,
    ouvrir_facturation,
)
from ma_receptionniste.pages.fiche import (
    A_DROITE,
    A_GAUCHE,
    COLONNES_CONSOMMATIONS,
    DEFAUTS_LIGNE,
    OPTIONS_STATUT,
    PARTENAIRES,
    RACCOURCIS_FICHE,
    TD,
    EntreeCtrlZ,
    _catalogue_chambres,
    _champ_date,
    _champ_euros,
    _champ_heure,
    _champs,
    _code_statut,
    _confirmation,
    _dialogue_clients,
    _dialogue_ligne,
    _entete_date_recurrente,
    _estimer_taxe_depuis_catalogue,
    _etiquettes_reservation,
    _euros,
    _libelle_statut,
    _lier_prix_sejour,
    _lire_date,
    _pastille,
    _prix_saisi,
    _rangee_consommation,
    _rangee_petit_dejeuner_inclus,
    _rangee_vide,
    _remplir_etiquettes_entete,
    _remplir_menu_ctrl_z,
    _signature_etiquettes,
    _tableau_reglements,
    _taxes_defaut_modeles,
    _td,
    _texte_compact,
    _th,
    _tracer_modification_sejour,
    _transition_texte,
    _valeur_affichee,
)
from ma_receptionniste.pages.layout import (
    ACTIF_DETAIL_V2,
    CHEMIN_ETIQUETTES,
    RESERVATION_OUVERTE,
    badge,
    etat_vide,
    fermer_reservation,
    ouvrir_reservation,
    page,
)
from ma_receptionniste.pages.theme import couleur_texte_lisible, date_courte, date_heure, heure_locale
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
    definir_arrivee_sejour,
    delier_client,
    enregistrer_fiche,
    modifier_chambre_consommation,
    modifier_consommation,
    modifier_dates_consommation,
    modifier_reglement,
    modifier_sejour,
    reprendre_reservation,
    supprimer_consommation,
    supprimer_reglement,
    supprimer_sejour,
)
from ma_receptionniste.sejours import INCHANGE, SejourInvalide
from ma_receptionniste.taxes_sejour import (
    TaxeSejourInvalide,
    ajouter_taxe_sejour_au_sejour,
    lister_taxes_sejour,
    modifier_taxe_sejour_du_sejour,
    resynchroniser_taxes_sejour,
    supprimer_taxe_sejour_du_sejour,
)
from ma_receptionniste.tenant import run_io

enregistrer_routes_pdf()

_ONGLETS_ESPACE = {
    "reservations": "Séjours",
    "consommations": "Consommations",
    "reglements": "Règlements",
    "factures": "Factures",
    "modifications": "Journal",
}
_ONGLETS_NOTES: tuple[tuple[str, str], ...] = (
    ("notes", "Notes"),
    ("notes_client", "Notes client"),
    ("facturation", "Facturation"),
    ("notes_informatiques", "Notes info"),
)
_BARRE_ONGLET = "w-full items-center gap-2 px-4 py-3 bg-slate-50 border-b border-slate-200 flex-wrap"
_BORDURE_STATUT = {
    StatutReservation.confirmee: "border-l-amber-500",
    StatutReservation.en_cours: "border-l-emerald-600",
    StatutReservation.annulee: "border-l-red-600",
    StatutReservation.parti: "border-l-slate-400",
    StatutReservation.option_devis: "border-l-slate-400",
}
_TOUTES_BORDURES_STATUT = "border-l-amber-500 border-l-emerald-600 border-l-red-600 border-l-slate-400"


@ui.page("/reservations-v2")
async def fiche_v2_index() -> None:
    """Redirige vers la réservation ouverte en session ou affiche un état vide."""
    ouverte = app.storage.user.get(RESERVATION_OUVERTE)
    if ouverte:
        ui.navigate.to(f"/reservations-v2/{ouverte}")
        return
    with page(ACTIF_DETAIL_V2, "Détails Réservation 2"):
        etat_vide(
            "description",
            "Aucune réservation sélectionnée.",
            "Voir les réservations",
            "/reservations",
        )


@ui.page("/reservations-v2/{reservation_uuid}")
async def fiche_v2(reservation_uuid: str) -> None:
    """Page redesignée des détails d'une réservation."""
    donnees = await run_io(fiche_sejour_par_uuid, reservation_uuid)
    if donnees is None:
        fermer_reservation()
        with page(ACTIF_DETAIL_V2, "Détails Réservation 2"):
            etat_vide(
                "search_off",
                "Cette réservation n'existe pas.",
                "Voir les réservations",
                "/reservations",
            )
        return
    ouvrir_reservation(donnees["uuid"])
    await _monter_fiche_v2(donnees)


def _premiere_ligne_note(texte: object, limite: int = 110) -> str:
    brut = "" if texte is None else str(texte)
    for ligne in brut.splitlines():
        propre = " ".join(ligne.split())
        if propre:
            return f"{propre[: limite - 1].rstrip()}…" if len(propre) > limite else propre
    return ""


def _texte_meta_hero(fiche: dict, *, partenaire_saisi: str | None = None) -> str:
    details = [f"Réservation n° {fiche['id']}"]
    if fiche["debut"] and fiche["fin"]:
        nombre = nuits(fiche["debut"], fiche["fin"])
        details.append(
            f"Du {date_courte(fiche['debut'])} au {date_courte(fiche['fin'])} "
            f"({nombre} nuit{'s' if nombre > 1 else ''})"
        )
    lignes = fiche["lignes"]
    if lignes:
        adultes = sum(ligne["adultes"] for ligne in lignes)
        enfants = sum(ligne["enfants"] for ligne in lignes)
        pax = f"{adultes} ad." + (f", {enfants} enf." if enfants > 0 else "")
        details.append(pax)
        noms_chambres = list(dict.fromkeys(ligne["chambre_nom"] for ligne in lignes if ligne.get("chambre_nom")))
        if noms_chambres:
            details.append(f"Ch. {', '.join(noms_chambres)}")
    partenaire = fiche["reservation"]["partenaire"] if partenaire_saisi is None else partenaire_saisi
    if partenaire:
        details.append(partenaire)
    return " · ".join(details)


def _styliser_select_statut_hero(select_statut: ui.select, statut: StatutReservation | str | None) -> None:
    if statut is None:
        return
    valeur = StatutReservation(str(statut))
    select_statut.props(remove="bg-color color")
    if valeur == StatutReservation.confirmee:
        select_statut.props("bg-color=warning color=warning")
        select_statut.classes(
            replace=(
                "w-44 rounded font-semibold shadow-sm ring-2 ring-warning/40 "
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


def _onglet_notes_initial(valeurs: dict, notes_internes: str | None) -> str:
    for cle, _ in _ONGLETS_NOTES:
        if (str(valeurs.get(cle) or "")).strip():
            return cle
    if (notes_internes or "").strip():
        return "notes_internes"
    return "notes"


def _dialogue_ajout_sejour(
    reservation_id: int,
    user_id: int | None,
    donnees_courantes: Callable[[], dict],
    apres_ajout: Callable[[], Awaitable[None]],
    tracer: Callable[..., None],
    estimer_taxe: Callable[[date, date, int, int], int],
    *,
    avant_ajout: Callable[[], Awaitable[None]],
) -> Callable[[], Awaitable[None]]:
    ajout_en_cours = False
    premiere_chambre_choisie = False
    types_par_chambre_courants: dict[int, int | None] = {}
    types_courants: dict[int, str] = {}

    def apercu_a_jour() -> None:
        debut, fin = _lire_date(arrivee.value), _lire_date(depart.value)
        if debut is None or fin is None or fin <= debut:
            apercu.set_text("Le départ doit être après l'arrivée.")
            return
        nombre = nuits(debut, fin)
        prix_centimes = _prix_saisi(prix.value)
        montant_total = None if prix_centimes is None else montant_ligne(prix_centimes, nombre)
        adultes_val = int(adultes.value or 0)
        enfants_val = int(enfants.value or 0)
        taxe = estimer_taxe(debut, fin, adultes_val, enfants_val)
        apercu.set_text(
            f"{nombre} nuit{'s' if nombre > 1 else ''} · montant "
            f"{'—' if montant_total is None else format_euros(montant_total)}"
            f" · taxe de séjour {format_euros(taxe)}"
        )

    def proposer_type(evenement) -> None:
        nonlocal premiere_chambre_choisie
        if evenement.value is None or premiere_chambre_choisie:
            return
        premiere_chambre_choisie = True
        type_propose = types_par_chambre_courants.get(evenement.value)
        if type_chambre.value is None and type_propose in types_courants:
            type_chambre.value = type_propose

    async def enregistrer() -> None:
        nonlocal ajout_en_cours
        if ajout_en_cours:
            return
        debut, fin = _lire_date(arrivee.value), _lire_date(depart.value)
        if chambre.value is None or debut is None or fin is None:
            ui.notify("Choisissez la chambre et les dates d'arrivée et de départ", type="warning")
            return
        prix_centimes = _prix_saisi(prix.value)
        ajout_en_cours = True
        bouton_ajouter.disable()
        try:
            await avant_ajout()
            nouveau_sejour_id = await run_io(
                ajouter_sejour,
                reservation_id,
                chambre_id=chambre.value,
                type_chambre_id=type_chambre.value,
                date_debut=debut,
                date_fin=fin,
                adultes=int(adultes.value or 0),
                enfants=int(enfants.value or 0),
                prix_nuit_centimes=0 if prix_centimes is None else prix_centimes,
                nom_client=(nom.value or "").strip() or None,
                arrive=bool(arrive.value),
                user_id=user_id,
            )
        except SejourInvalide as erreur:
            ui.notify(str(erreur), type="warning")
            return
        finally:
            ajout_en_cours = False
            if not bouton_ajouter.is_deleted:
                bouton_ajouter.enable()
        dialogue.close()
        await apres_ajout()
        ajoute = next((item for item in donnees_courantes()["lignes"] if item["id"] == nouveau_sejour_id), None)
        if ajoute is not None:
            tracer(
                "Séjour",
                f"Ch. {ajoute['chambre_nom']}",
                "Ajout",
                f"{date_courte(ajoute['date_debut'])} -> {date_courte(ajoute['date_fin'])} "
                f"({format_euros(ajoute['prix_nuit_centimes'])}/nuit)",
            )
        ui.notify("Séjour ajouté", type="positive")

    with (
        ui.dialog().mark("fiche2-dialogue-ajout-sejour") as dialogue,
        ui.card().classes("w-[34rem] max-w-[95vw] gap-4 p-5"),
    ):
        ui.label("Ajouter un séjour").classes("text-base font-semibold")
        type_chambre = (
            ui.select({}, label="Type de chambre", with_input=True, clearable=True)
            .classes("w-full")
            .mark("fiche2-type-ajout-sejour")
        )
        chambre = ui.select({}, label="Chambre", with_input=True).classes("w-full").mark("fiche2-chambre-ajout-sejour")
        with ui.grid(columns=2).classes("w-full gap-3"):
            arrivee = _champ_date("Arrivée").mark("fiche2-arrivee-ajout-sejour")
            depart = _champ_date("Départ").mark("fiche2-depart-ajout-sejour")
            adultes = (
                ui.number("Adultes", value=DEFAUTS_LIGNE["adultes"], min=0, precision=0, format="%d")
                .on_value_change(apercu_a_jour)
                .mark("fiche2-adultes-ajout-sejour")
            )
            enfants = (
                ui.number("Enfants", value=DEFAUTS_LIGNE["enfants"], min=0, precision=0, format="%d")
                .on_value_change(apercu_a_jour)
                .mark("fiche2-enfants-ajout-sejour")
            )
            prix = _champ_euros("Prix TTC/nuit", _euros(DEFAUTS_LIGNE["prix_nuit_centimes"])).mark(
                "fiche2-prix-nuit-ajout-sejour"
            )
            montant = _champ_euros("Prix total TTC", _euros(DEFAUTS_LIGNE["prix_nuit_centimes"])).mark(
                "fiche2-prix-total-ajout-sejour"
            )
        nom = ui.input("Nom sur le séjour, si différent du client").classes("w-full").mark("fiche2-nom-ajout-sejour")
        arrive = ui.checkbox("Déjà arrivé", value=False).props("dense").mark("fiche2-arrive-ajout-sejour")
        apercu = ui.label().classes("text-sm text-ardoise tabular-nums")
        with ui.row().classes("w-full items-center justify-end gap-2 pt-1"):
            ui.button("Annuler", on_click=dialogue.close).props("flat color=ardoise")
            bouton_ajouter = ui.button("Ajouter le séjour", icon="add", on_click=enregistrer).mark(
                "fiche2-valider-ajout-sejour"
            )

    chambre.on_value_change(proposer_type)
    lien = _lier_prix_sejour(arrivee, depart, prix, montant, apres_mise_a_jour=apercu_a_jour)

    async def ouvrir() -> None:
        nonlocal premiere_chambre_choisie, types_par_chambre_courants, types_courants
        catalogue = await run_io(_catalogue_chambres)
        if catalogue is None:
            return
        options, types_par_chambre, types = catalogue
        if not options:
            ui.notify("Ajoutez d'abord une chambre", type="warning")
            return
        types_par_chambre_courants = types_par_chambre
        types_courants = types
        premiere_chambre_choisie = False
        donnees = donnees_courantes()
        debut = donnees["debut"] or aujourd_hui_hotel()
        fin = donnees["fin"] or debut + timedelta(days=1)

        chambre.set_options(options, value=None)
        type_chambre.set_options(types, value=None)

        def remplir() -> None:
            arrivee.value = f"{debut:%d/%m/%Y}"
            depart.value = f"{fin:%d/%m/%Y}"
            adultes.value = DEFAUTS_LIGNE["adultes"]
            enfants.value = DEFAUTS_LIGNE["enfants"]
            prix.value = _euros(DEFAUTS_LIGNE["prix_nuit_centimes"])
            nom.value = ""
            arrive.value = False

        lien.suspendre(remplir)
        lien.synchroniser_montant()
        dialogue.open()

    return ouvrir


async def _monter_fiche_v2(donnees: dict) -> None:
    reservation_id = donnees["id"]
    user_id = app.storage.user.get("user_id")
    auteur_session = (app.storage.user.get("nom") or "").strip() or "—"
    enregistre = _champs(donnees)
    valeurs = {cle: _valeur_affichee(valeur) for cle, valeur in enregistre.items()}
    client_id = donnees["client"]["id"]
    client_nom = donnees["client"]["nom"]
    enregistre_client_id = client_id
    champs: dict[str, ui.element] = {}
    historique_ctrl_z: list[EntreeCtrlZ] = []
    ouvrir_clients: list[Callable[..., None]] = []
    sejour_a_supprimer: dict | None = None
    suppression_sejour_en_cours = False
    sejour_etiquettes_id: int | None = None
    etiquettes_catalogue: list[dict] = []
    etiquette_en_cours = False
    sejour_taxes_id: int | None = None
    taxes_catalogue: list[dict] = await run_io(lister_taxes_sejour, actives_seulement=True) or []
    taxe_en_cours = False
    vente_en_cours = False
    consommation_a_supprimer: dict | None = None
    reglement_en_cours = False
    reglement_a_supprimer: dict | None = None

    verrou_fiche = asyncio.Lock()
    verrou_consommation = asyncio.Lock()
    verrou_reglement = asyncio.Lock()
    purgeurs_consommations: list[Callable[[bool], Awaitable[None]]] = []
    purgeurs_reglements: list[Callable[[bool], Awaitable[None]]] = []
    suivis_ouverts: set[int] = set()
    produits_vente = await run_io(lister_produits, actifs_seulement=True) or []
    signature_etiquettes: tuple[tuple[int, str, str, tuple[str, ...]], ...] | None = None

    def estimer_taxe_locale(debut: date, fin: date, adultes: int, enfants: int = 0) -> int:
        return _estimer_taxe_depuis_catalogue(_taxes_defaut_modeles(taxes_catalogue), debut, fin, adultes, enfants)

    def statut_courant() -> StatutReservation:
        if donnees["reservation"]["statut"] == StatutReservation.annulee:
            return StatutReservation.annulee
        if valeurs.get("statut") in OPTIONS_STATUT:
            return StatutReservation(str(valeurs["statut"]))
        return donnees["reservation"]["statut"]

    def rafraichir_ctrl_z() -> None:
        if not badge_ctrl_z.is_deleted:
            total_modifs = len(historique_ctrl_z)
            badge_ctrl_z.set_text(str(total_modifs))
            badge_ctrl_z.visible = total_modifs > 0
        if not conteneur_ctrl_z.is_deleted:
            _remplir_menu_ctrl_z(conteneur_ctrl_z, historique_ctrl_z)

    def tracer(categorie: str, *segments: str, detail: str | None = None) -> None:
        moment = f"{heure_locale(datetime.now(UTC)):%H:%M}"
        texte = f"{auteur_session} {moment} - {' - '.join((categorie, *segments))}"
        historique_ctrl_z.append(EntreeCtrlZ(texte=texte, detail=detail))
        rafraichir_ctrl_z()

    def actualiser_entete() -> None:
        nonlocal signature_etiquettes
        statut = statut_courant()
        if not carte_hero.is_deleted:
            bordure = _BORDURE_STATUT.get(statut, "border-l-slate-400")
            carte_hero.classes(remove=_TOUTES_BORDURES_STATUT, add=bordure)
        if not titre_hero.is_deleted:
            occupant = (str(valeurs.get("nom_occupant") or "")).strip()
            nom_affiche = occupant or (str(valeurs.get("nom") or "")).strip() or client_nom or "Aucun client"
            titre_hero.set_text(nom_affiche)
        if not sous_titre_hero.is_deleted:
            partenaire = (str(valeurs.get("partenaire") or "")).strip() or None
            sous_titre_hero.set_text(_texte_meta_hero(donnees, partenaire_saisi=partenaire))
        if not conteneur_etiquettes.is_deleted:
            nouvelle_sig = _signature_etiquettes(_etiquettes_reservation(donnees["lignes"]))
            if nouvelle_sig != signature_etiquettes:
                signature_etiquettes = _remplir_etiquettes_entete(conteneur_etiquettes, donnees["lignes"])

    def actualiser_solde_reglement() -> None:
        solde = donnees["totaux"].solde
        if not montant_reglement.is_deleted:
            montant_reglement.value = _euros(max(solde, 0))
        if not bouton_solder.is_deleted:
            bouton_solder.set_visibility(solde > 0)

    def verrouiller_client() -> None:
        modifiable = client_id is not None
        champ_notes_client = champs.get("notes_client")
        if champ_notes_client is not None and not champ_notes_client.is_deleted:
            champ_notes_client.set_enabled(modifiable)
        if not aide_notes_client.is_deleted:
            aide_notes_client.set_visibility(not modifiable)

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

    def actualiser_pastille_facturation() -> None:
        onglet = champs.get("onglet_facturation")
        if onglet is None or onglet.is_deleted:
            return
        _pastille(
            onglet,
            valeurs.get("facturation"),
            force=bool(donnees.get("factures")) or bool(donnees["reservation"].get("numero_facture")),
        )

    async def sauver_champs_modifies(
        cles: Iterable[str] | None = None,
        *,
        silencieux: bool = False,
    ) -> bool:
        async with verrou_fiche:
            cibles = list(CHAMPS_FICHE) if cles is None else [cle for cle in cles if cle in CHAMPS_FICHE]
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
                libelles = await run_io(enregistrer_fiche, reservation_id, user_id, envoyes)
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
                        _styliser_select_statut_hero(select_statut, valeurs["statut"])
                actualiser_entete()
                banniere_notes.refresh()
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
                sejours_liste.refresh()
            if "notes" in modifies or "notes_client" in modifies:
                banniere_notes.refresh()
            if "facturation" in modifies:
                panneau_factures.refresh()
            if not silencieux:
                await historique.refresh()
                compter()
            return True

    async def sauver_champ(cle: str) -> None:
        await sauver_champs_modifies((cle,))

    async def appliquer_client(client: dict) -> None:
        nonlocal donnees, enregistre, client_id, client_nom, enregistre_client_id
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
                valeurs[cle] = _valeur_affichee(client.get(source))
            champ_notes_client = champs.get("notes_client")
            if champ_notes_client is not None and not champ_notes_client.is_deleted:
                champ_notes_client.set_value(valeurs["notes_client"])
            section_client.refresh()
            verrouiller_client()
            banniere_notes.refresh()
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
            await historique.refresh()
            compter()

    async def delier_le_client() -> None:
        nonlocal donnees, enregistre, client_id, client_nom, enregistre_client_id
        if client_id is None:
            return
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
                if cle != "notes_client":
                    champs.pop(cle, None)
            section_client.refresh()
            champ_notes_client = champs.get("notes_client")
            if champ_notes_client is not None and not champ_notes_client.is_deleted:
                champ_notes_client.set_value("")
            verrouiller_client()
            banniere_notes.refresh()
            await run_io(delier_client, reservation_id, user_id)
            donnees = await run_io(fiche_sejour, reservation_id)
            enregistre = _champs(donnees)
            enregistre_client_id = None
            tracer("Client", "Fiche", f"{ancien_nom} -> Aucun client")
            actualiser_entete()
            await historique.refresh()
            compter()
            ui.notify("Client délié", type="positive")

    async def purger_tout(*, silencieux: bool = False) -> None:
        for purger_conso in list(purgeurs_consommations):
            await purger_conso(silencieux)
        for purger_regl in list(purgeurs_reglements):
            await purger_regl(silencieux)
        await sauver_champs_modifies(silencieux=silencieux)

    async def recharger_donnees() -> None:
        nonlocal donnees
        donnees = await run_io(fiche_sejour, reservation_id)

    async def rafraichir_apres_sejours() -> None:
        await recharger_donnees()
        actualiser_entete()
        sejours_liste.refresh()
        await consommations.refresh()
        folio.refresh()
        await historique.refresh()
        compter()
        actualiser_solde_reglement()

    async def rafraichir_apres_consommations(*, reconstruire_lignes: bool = True) -> None:
        await recharger_donnees()
        if reconstruire_lignes:
            await consommations.refresh()
        folio.refresh()
        await historique.refresh()
        compter()
        actualiser_solde_reglement()

    async def rafraichir_apres_reglements(*, reconstruire_lignes: bool = True) -> None:
        await recharger_donnees()
        synchroniser_modes_reglement()
        if reconstruire_lignes:
            await reglements.refresh()
        folio.refresh()
        await historique.refresh()
        compter()
        actualiser_solde_reglement()

    async def partir() -> None:
        await purger_tout()
        fermer_reservation()
        ui.navigate.to("/")

    async def ouvrir_vue_classique() -> None:
        await purger_tout()
        ui.navigate.to(f"/reservations/{donnees['uuid']}")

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
        sejours_liste.refresh()
        await consommations.refresh()
        await reglements.refresh()
        folio.refresh()
        panneau_factures.refresh()
        actualiser_pastille_facturation()
        verrouiller_client()
        barre_pied.refresh()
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
        statut_hero.refresh()
        banniere_annulee.refresh()
        actualiser_entete()
        folio.refresh()
        panneau_factures.refresh()
        verrouiller_client()
        barre_pied.refresh()
        await historique.refresh()
        compter()

    async def annuler() -> None:
        await purger_tout()
        avant_statut = donnees["reservation"]["statut"]
        await run_io(annuler_reservation, reservation_id, user_id)
        await appliquer_changement_statut_global()
        if avant_statut != StatutReservation.annulee:
            tracer(
                "Réservation",
                "Statut",
                f"{_libelle_statut(avant_statut)} -> {_libelle_statut(StatutReservation.annulee)}",
            )
        ui.notify("Réservation annulée", type="warning")

    async def reprendre() -> None:
        await purger_tout()
        avant_statut = donnees["reservation"]["statut"]
        await run_io(reprendre_reservation, reservation_id, user_id)
        await appliquer_changement_statut_global()
        if avant_statut == StatutReservation.annulee:
            tracer(
                "Réservation",
                "Statut",
                f"{_libelle_statut(StatutReservation.annulee)} -> {_libelle_statut(donnees['reservation']['statut'])}",
            )
        ui.notify("Réservation reprise", type="positive")

    async def modifier_ligne(ligne: dict) -> None:
        await purger_tout()
        await ouvrir_ligne(ligne)

    async def basculer_arrivee(ligne: dict, arrive: bool, carte: ui.card | None = None) -> None:
        if bool(ligne.get("arrive")) == arrive:
            return
        await run_io(definir_arrivee_sejour, int(ligne["id"]), arrive)
        ligne["arrive"] = arrive
        if carte is not None and not carte.is_deleted and ligne.get("chambre_id") is not None:
            if arrive:
                carte.classes(remove="border-l-slate-300", add="border-l-emerald-600")
            else:
                carte.classes(remove="border-l-emerald-600", add="border-l-slate-300")

    async def actualiser_produits() -> None:
        nonlocal produits_vente
        produits = await run_io(lister_produits, actifs_seulement=True)
        if produits is None:
            return
        produits_vente = produits
        produit_choisi.set_options({produit.id: produit.nom for produit in produits_vente})

    async def sur_changement_onglet_workspace(evenement) -> None:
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
        mode.set_enabled(bool(options))
        aucun_mode_reglement.set_visibility(not options)
        bouton_reglement.set_enabled(bool(options) and not reglement_en_cours)

    def remplir_solde() -> None:
        if not montant_reglement.is_deleted:
            montant_reglement.value = _euros(max(donnees["totaux"].solde, 0))

    async def ajouter_un_reglement() -> None:
        nonlocal reglement_en_cours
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
        valeurs["statut"] = statut
        actualiser_entete()
        cible = champs.get("statut") or ui.context.client
        background_tasks.create(sauver_champ("statut"), context=cible)

    def ouvrir_recherche_client() -> None:
        synchroniser_valeurs_depuis_champs(("nom_occupant", "telephone_occupant", "email_occupant"))
        ouvrir_clients[0](
            (str(valeurs.get("nom_occupant") or "")).strip(),
            telephone=(str(valeurs.get("telephone_occupant") or "")).strip() or None,
            email=(str(valeurs.get("email_occupant") or "")).strip() or None,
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
                    await recharger_donnees()
                    if not silencieux:
                        nouveaux_ids = [item["id"] for item in donnees["consommations"]]
                        nouvelle = next((item for item in donnees["consommations"] if item["id"] == ligne["id"]), None)
                        reconstruire = nouvelle is None or nouveaux_ids != anciens_ids
                        if reconstruire:
                            await consommations.refresh()
                            rechargee = True
                        else:
                            ligne.update(nouvelle)
                        folio.refresh()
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
                await run_io(modifier_chambre_consommation, reservation_id, ligne["id"], chambre_id, user_id)
            except ProduitInvalide as erreur:
                ui.notify(str(erreur), type="warning")
            await rafraichir_apres_consommations(reconstruire_lignes=False)
            nouvelle = next((item for item in donnees["consommations"] if item["id"] == ligne["id"]), None)
            if nouvelle is not None:
                ligne.update(nouvelle)

    def _suivi_consommation(
        ligne: dict, bouton: ui.button, actualiser_ligne: Callable[[], None]
    ) -> Callable[[], Awaitable[None]]:
        identifiant, produit = ligne["id"], ligne["libelle"]

        def nom_chambre() -> str | None:
            return chambres_du_sejour(donnees["lignes"]).get(ligne.get("chambre_id"))

        async def enregistrer_dates(chambre_id: int, nom: str, jour: date, coche: bool) -> None:
            async with verrou_consommation:
                try:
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
                folio.refresh()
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

        with ui.element("tr").mark(f"suivi-consommation-{identifiant}") as volet:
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
                        folio.refresh()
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
                bouton_reglement.set_enabled(bool(donnees.get("modes_reglement")))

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
        if suppression_sejour_en_cours:
            ui.notify("Un séjour est en cours d'enregistrement. Réessayez dans un instant.", type="warning")
            return
        suppression_sejour_en_cours = True
        try:
            await purger_tout()
            await supprimer_ligne_existante(ligne["id"])
        except SejourInvalide as erreur:
            ui.notify(str(erreur), type="warning")
            await rafraichir_apres_sejours()
        else:
            await rafraichir_apres_sejours()
            ui.notify("Séjour supprimé", type="positive")
        finally:
            suppression_sejour_en_cours = False

    async def ouvrir_etiquettes_sejour(ligne: dict) -> None:
        nonlocal sejour_etiquettes_id, etiquettes_catalogue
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
            modifie = await run_io(ajouter_etiquette_sejour, sejour_etiquettes_id, etiquette["id"], user_id)
            await recharger_donnees()
            sejours_liste.refresh()
            actualiser_entete()
            await historique.refresh()
            compter()
            if modifie:
                tracer("Séjour", f"Ch. {ligne['chambre_nom']}", "Étiquette", f"Ajout : {etiquette['nom']}")
        except EtiquetteInvalide as erreur:
            ui.notify(str(erreur), type="warning")
            etiquettes_catalogue = await run_io(lister_etiquettes) or []
            await recharger_donnees()
            sejours_liste.refresh()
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
            modifie = await run_io(retirer_etiquette_sejour, sejour_etiquettes_id, etiquette["id"], user_id)
            await recharger_donnees()
            sejours_liste.refresh()
            actualiser_entete()
            await historique.refresh()
            compter()
            if modifie:
                tracer("Séjour", f"Ch. {ligne['chambre_nom']}", "Étiquette", f"Retrait : {etiquette['nom']}")
        except EtiquetteInvalide as erreur:
            ui.notify(str(erreur), type="warning")
            etiquettes_catalogue = await run_io(lister_etiquettes) or []
            await recharger_donnees()
            sejours_liste.refresh()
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

    # Raccourcis clavier identiques à la fiche classique.
    ui.add_body_html(RACCOURCIS_FICHE)
    ui.on("fiche-purger", purger_tout)
    try:
        client_connecte = ui.context.client
    except RuntimeError:
        client_connecte = None
    if client_connecte is not None:
        client_connecte.on_disconnect(lambda: purger_tout(silencieux=True))

    with page(ACTIF_DETAIL_V2, "Détails Réservation 2"):
        ui.query(".nicegui-content").classes("page-fiche2")
        ouvrir_ligne = _dialogue_ligne(
            user_id,
            rafraichir_apres_sejours,
            sur_enregistrer=modifier_ligne_existante,
            sur_supprimer=supprimer_ligne_existante,
            estimer_taxe=estimer_taxe_locale,
        )
        ouvrir_ajout_sejour = _dialogue_ajout_sejour(
            reservation_id,
            user_id,
            lambda: donnees,
            rafraichir_apres_sejours,
            tracer,
            estimer_taxe_locale,
            avant_ajout=purger_tout,
        )
        confirmation_annulation = _confirmation(
            "Annuler la réservation ?",
            "Elle passe au statut « Annulée » et ses chambres sont libérées sur le planning.",
            "Annuler la réservation",
            annuler,
        ).mark("fiche2-confirmation-annulation")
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
        ouvrir_clients.append(_dialogue_clients(appliquer_client))

        @ui.refreshable
        def statut_hero() -> None:
            statut = statut_courant()
            if statut == StatutReservation.annulee:
                champs.pop("statut", None)
                etiquette = ui.badge(STATUT_SEJOUR[StatutReservation.annulee].libelle).props(
                    "color=negative text-color=white"
                ).classes("px-3 py-1.5 text-sm font-bold").mark("fiche2-statut-badge")
                champs["badge_statut"] = etiquette
                return
            champs.pop("badge_statut", None)
            select_statut = (
                ui.select(OPTIONS_STATUT)
                .bind_value(valeurs, "statut")
                .mark("fiche2-statut")
            )
            _styliser_select_statut_hero(select_statut, valeurs.get("statut"))
            champs["statut"] = select_statut

            def _quand_statut_change(evenement) -> None:
                _styliser_select_statut_hero(select_statut, evenement.value)
                quand_statut_change(evenement.value)

            select_statut.on_value_change(_quand_statut_change)

        @ui.refreshable
        def banniere_annulee() -> None:
            if statut_courant() != StatutReservation.annulee:
                return
            with (
                ui.row()
                .classes(
                    "w-full items-center justify-between gap-3 px-5 py-2.5 "
                    "bg-negative-soft text-negative border-t border-red-200 flex-wrap"
                )
                .mark("fiche2-banniere-annulee")
            ):
                with ui.row().classes("items-center gap-2"):
                    ui.icon("event_busy", size="1.15rem")
                    ui.label("Réservation annulée — ses chambres sont libérées sur le planning.").classes(
                        "text-sm font-medium"
                    )
                (
                    ui.button("Reprendre la réservation", icon="event_available", on_click=reprendre)
                    .props("dense unelevated color=negative")
                    .mark("fiche2-reprendre-banniere")
                )

        @ui.refreshable
        def banniere_notes() -> None:
            note_resa = (str(valeurs.get("notes") or "")).strip()
            note_client = (str(valeurs.get("notes_client") or "")).strip()
            if note_resa:
                cible, etiquette, apercu = "notes", "Notes", _premiere_ligne_note(note_resa)
            elif note_client:
                cible, etiquette, apercu = "notes_client", "Notes client", _premiere_ligne_note(note_client)
            else:
                return
            with (
                ui.row()
                .classes(
                    "w-full items-center justify-between gap-3 px-5 py-2 "
                    "bg-warning-soft/70 border-t border-amber-200/80 cursor-pointer hover:bg-warning-soft "
                    "transition-colors no-wrap"
                )
                .on("click", lambda cible=cible: onglets_notes.set_value(cible))
                .mark("fiche2-banniere-notes")
            ):
                with ui.row().classes("items-center gap-2 min-w-0 flex-1 no-wrap"):
                    ui.icon("sticky_note_2", size="1rem").classes("text-warning shrink-0")
                    ui.label(f"{etiquette} :").classes("text-xs font-semibold text-warning shrink-0")
                    ui.label(apercu).classes("text-xs text-slate-800 truncate min-w-0")
                ui.label("Voir dans Notes →").classes("text-xs font-medium text-primary whitespace-nowrap shrink-0")

        # 1. Bandeau Hero
        bordure_initiale = _BORDURE_STATUT.get(statut_courant(), "border-l-slate-400")
        with (
            ui.card()
            .props("flat bordered")
            .classes(f"w-full rounded-lg p-0 gap-0 overflow-hidden border-l-4 {bordure_initiale}")
            .mark("fiche2-hero") as carte_hero
        ):
            with ui.column().classes("w-full gap-1.5 px-5 py-4"):
                with ui.row().classes("w-full items-center justify-between gap-3 flex-wrap"):
                    with ui.row().classes("items-center gap-3 flex-wrap min-w-0"):
                        titre_hero = (
                            ui.label(
                                donnees["reservation"]["nom_occupant"]
                                or donnees["client"]["nom_complet"]
                                or "Aucun client"
                            )
                            .classes("text-2xl font-semibold leading-tight")
                            .mark("fiche2-titre")
                        )
                        statut_hero()
                        conteneur_etiquettes = (
                            ui.row()
                            .classes("items-center gap-1.5 flex-wrap")
                            .mark("etiquettes-entete-reservation")
                        )
                        signature_etiquettes = _remplir_etiquettes_entete(conteneur_etiquettes, donnees["lignes"])
                    with ui.row().classes("items-center gap-2 flex-wrap"):
                        with (
                            ui.button("CTRL Z", icon="history")
                            .props("outline dense color=ardoise")
                            .classes("font-medium")
                            .mark("bouton-ctrl-z") as bouton_ctrl_z
                        ):
                            badge_ctrl_z = (
                                ui.badge("0")
                                .props("color=primary text-color=white floating")
                                .mark("compteur-ctrl-z")
                            )
                            badge_ctrl_z.visible = False
                            with (
                                ui.menu()
                                .props("no-parent-event anchor='bottom right' self='top right'")
                                .classes("p-0 min-w-80 max-w-[40rem]")
                                .mark("menu-ctrl-z") as menu_ctrl_z
                            ):
                                with ui.row().classes(
                                    "w-full items-center justify-between gap-4 px-3 py-2 "
                                    "bg-slate-50 border-b border-slate-200"
                                ):
                                    ui.label("Modifications de la session").classes(
                                        "text-xs font-semibold text-slate-700"
                                    )
                                    ui.label("Lecture seule").classes("text-[11px] text-ardoise")
                                conteneur_ctrl_z = ui.column().classes(
                                    "w-full gap-0 max-h-80 overflow-x-auto overflow-y-auto divide-y divide-slate-100"
                                )
                        bouton_ctrl_z.on(
                            "click",
                            lambda: menu_ctrl_z.close() if menu_ctrl_z.value else menu_ctrl_z.open(),
                        )
                        (
                            ui.button("Vue classique", icon="open_in_new", on_click=ouvrir_vue_classique)
                            .props("flat dense color=ardoise")
                            .mark("fiche2-vue-classique")
                        )
                        (
                            ui.button("Planning", icon="arrow_back", on_click=partir)
                            .props("flat dense color=ardoise")
                            .mark("retour-planning")
                        )
                sous_titre_hero = (
                    ui.label(_texte_meta_hero(donnees))
                    .classes("text-sm text-ardoise tabular-nums")
                    .mark("fiche2-sous-titre")
                )
            with ui.column().classes("w-full gap-0"):
                banniere_annulee()
                banniere_notes()

        rafraichir_ctrl_z()

        # 2. Grille responsive principale (8 cols / 4 cols)
        with ui.element("div").classes("w-full fiche2-conteneur"):
            with ui.element("div").classes("w-full fiche2-grille-principale"):
                # Colonne principale
                with ui.element("div").classes("fiche2-colonne-principale"):
                    # Carte Logistique & Canal
                    with ui.card().props("flat bordered").classes("w-full rounded-lg px-4 py-3 gap-2"):
                        ui.label("LOGISTIQUE & CANAL").classes(
                            "text-[11px] font-semibold tracking-wider text-ardoise uppercase"
                        )
                        with ui.element("div").classes("w-full fiche2-grille-logistique"):
                            heure_check_in = (
                                _champ_heure(valeurs, "heure_check_in", "heure-check-in", sauver_champ)
                                .props('label="Check-in"')
                                .classes(replace="w-full")
                            )
                            heure_check_out = (
                                _champ_heure(valeurs, "heure_check_out", "heure-check-out", sauver_champ)
                                .props('label="Check-out"')
                                .classes(replace="w-full")
                            )
                            partenaire = (
                                ui.input("Partenaire", autocomplete=PARTENAIRES)
                                .bind_value(valeurs, "partenaire")
                                .on("blur", lambda: sauver_champ("partenaire"))
                                .on("keydown.enter", lambda: sauver_champ("partenaire"))
                                .classes("w-full")
                                .mark("partenaire-reservation")
                            )
                            numero_partenaire = (
                                ui.input("N° Partenaire")
                                .bind_value(valeurs, "numero_reservation_partenaire")
                                .on("blur", lambda: sauver_champ("numero_reservation_partenaire"))
                                .on("keydown.enter", lambda: sauver_champ("numero_reservation_partenaire"))
                                .classes("w-full")
                                .mark("numero-partenaire-reservation")
                            )
                            with ui.column().classes("gap-0.5"):
                                ui.label("Rcode").classes("text-[11px] text-ardoise leading-none")
                                (
                                    ui.label(
                                        str(donnees["reservation"]["rcode"])
                                        if donnees["reservation"]["rcode"] is not None
                                        else "—"
                                    )
                                    .classes(
                                        "h-10 w-full flex items-center px-3 rounded bg-slate-50 "
                                        "text-sm text-slate-700 tabular-nums border border-slate-200"
                                    )
                                    .mark("rcode-reservation")
                                )
                        champs.update(
                            {
                                "heure_check_in": heure_check_in,
                                "heure_check_out": heure_check_out,
                                "partenaire": partenaire,
                                "numero_reservation_partenaire": numero_partenaire,
                            }
                        )

                    # Carte Espace opérationnel (5 onglets)
                    with ui.card().props("flat bordered").classes("w-full rounded-lg p-0 gap-0 overflow-hidden"):
                        with (
                            ui.tabs(value="reservations")
                            .props(
                                "dense align=left no-caps inline-label outside-arrows mobile-arrows "
                                "active-color=primary indicator-color=primary"
                            )
                            .classes("w-full px-3 text-ardoise border-b border-slate-200")
                            .mark("fiche2-onglets-workspace") as onglets_workspace
                        ):
                            onglets_comptes = {
                                "reservations": ui.tab("reservations", icon="bed"),
                                "consommations": ui.tab("consommations", icon="room_service"),
                                "reglements": ui.tab("reglements", icon="payments"),
                                "factures": ui.tab("factures", icon="receipt_long"),
                                "modifications": ui.tab("modifications", icon="history"),
                            }
                        onglets_workspace.on_value_change(sur_changement_onglet_workspace)

                        with ui.tab_panels(onglets_workspace, value="reservations", animated=False).classes("w-full"):
                            # Onglet Séjours
                            with ui.tab_panel("reservations").classes("p-0"):
                                @ui.refreshable
                                def sejours_liste() -> None:
                                    lignes = donnees["lignes"]
                                    total_heb = sum(ligne["montant"] for ligne in lignes)
                                    total_taxe = sum(ligne["taxe"] for ligne in lignes)
                                    if not resume_sejours_label.is_deleted:
                                        nb = len(lignes)
                                        resume_sejours_label.set_text(
                                            f"{nb} séjour{'s' if nb > 1 else ''} · "
                                            f"Hébergement {format_euros(total_heb)} · "
                                            f"Taxe {format_euros(total_taxe)}"
                                        )
                                    if not lignes:
                                        etat_vide("bed", "Aucune chambre sur cette réservation.")
                                        return
                                    with ui.column().classes("w-full gap-2.5 p-4"):
                                        for ligne in lignes:
                                            _carte_sejour_v2(
                                                ligne,
                                                modifier_ligne=modifier_ligne,
                                                basculer_arrivee=basculer_arrivee,
                                                ouvrir_taxes=ouvrir_taxes_sejour,
                                                ouvrir_etiquettes=ouvrir_etiquettes_sejour,
                                                demander_suppression=demander_suppression_sejour,
                                            )

                                with ui.row().classes(
                                    "w-full items-center justify-between gap-3 px-4 py-2.5 "
                                    "border-b border-slate-200 bg-slate-50 flex-wrap"
                                ):
                                    resume_sejours_label = ui.label("").classes("text-xs text-ardoise tabular-nums")
                                    (
                                        ui.button("Ajouter un séjour", icon="add", on_click=ouvrir_ajout_sejour)
                                        .props("dense color=primary")
                                        .mark("fiche2-ajouter-sejour")
                                    )
                                sejours_liste()

                            # Onglet Consommations
                            with ui.tab_panel("consommations").classes("p-0"):
                                with ui.row().classes(_BARRE_ONGLET):
                                    produit_choisi = (
                                        ui.select(
                                            {produit.id: produit.nom for produit in produits_vente},
                                            label="Produit",
                                            with_input=True,
                                        )
                                        .classes("flex-1 min-w-52 max-w-80")
                                        .mark("produit-consommation")
                                    )
                                    bouton_consommation = ui.button(
                                        "Ajouter", icon="add", on_click=ajouter_une_consommation
                                    ).mark("ajouter-consommation")

                                @ui.refreshable
                                def consommations() -> None:
                                    purgeurs_consommations.clear()
                                    lignes = donnees["consommations"]
                                    chambres = chambres_du_sejour(donnees["lignes"])
                                    with ui.element("table").classes("w-full text-sm border-collapse"):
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

                                with ui.element("div").classes("w-full overflow-x-auto"):
                                    consommations()

                            # Onglet Règlements
                            with ui.tab_panel("reglements").classes("p-0"):
                                with ui.row().classes(_BARRE_ONGLET):
                                    mode = ui.select({}, label="Mode").classes("w-52").mark("mode-reglement")
                                    montant_reglement = (
                                        _champ_euros(
                                            "Montant",
                                            _euros(max(donnees["totaux"].solde, 0)),
                                            fleches=False,
                                            autoriser_negatif=True,
                                        )
                                        .classes("w-36")
                                        .mark("montant-reglement")
                                    )
                                    bouton_solder = (
                                        ui.button("Solder", on_click=remplir_solde)
                                        .props("flat dense color=primary")
                                        .mark("fiche2-solder-montant")
                                    )
                                    bouton_solder.set_visibility(donnees["totaux"].solde > 0)
                                    bouton_reglement = ui.button(
                                        "Enregistrer", icon="add", on_click=ajouter_un_reglement
                                    ).mark("ajouter-reglement")
                                    aucun_mode_reglement = ui.label("Aucun mode de paiement actif.").classes(
                                        "text-sm text-ardoise"
                                    )
                                    synchroniser_modes_reglement()

                                @ui.refreshable
                                def reglements() -> None:
                                    purgeurs_reglements.clear()
                                    _tableau_reglements(
                                        donnees["reglements"],
                                        donnees.get("modes_reglement", {}),
                                        enregistrer_reglement,
                                        demander_suppression_reglement,
                                        purgeurs_reglements,
                                    )

                                with ui.element("div").classes("w-full overflow-x-auto"):
                                    reglements()

                            # Onglet Factures
                            with ui.tab_panel("factures").classes("p-4"):
                                @ui.refreshable
                                def panneau_factures() -> None:
                                    annulee = statut_courant() == StatutReservation.annulee
                                    note_facturation = (str(valeurs.get("facturation") or "")).strip()
                                    if note_facturation:
                                        with ui.row().classes(
                                            "w-full items-start justify-between gap-3 px-3 py-2 mb-3 rounded-md "
                                            "bg-primary-pale border border-primary/20"
                                        ):
                                            with ui.column().classes("gap-0.5 min-w-0 flex-1"):
                                                ui.label("Notes de facturation").classes(
                                                    "text-xs font-semibold text-primary"
                                                )
                                                ui.label(note_facturation).classes(
                                                    "text-sm text-slate-800 whitespace-pre-line"
                                                )
                                            (
                                                ui.button(
                                                    "Modifier",
                                                    on_click=lambda: onglets_notes.set_value("facturation"),
                                                )
                                                .props("flat dense color=primary")
                                                .mark("fiche2-modifier-note-facturation")
                                            )

                                    factures = donnees.get("factures", [])
                                    numero_heritage = donnees["reservation"].get("numero_facture")
                                    if not factures and not numero_heritage:
                                        etat_vide("receipt_long", "Aucune facture émise pour cette réservation.")
                                        with ui.row().classes("w-full justify-center gap-2 pb-2"):
                                            (
                                                ui.button("Facturer", icon="receipt_long", on_click=consulter_facture)
                                                .props("outline color=primary")
                                                .set_enabled(not annulee)
                                            )
                                            bouton_devis(reservation_id, actif=not annulee, avant=purger_tout)
                                        return

                                    _tableau_factures_v2(
                                        factures=factures,
                                        numero_heritage=numero_heritage,
                                        date_heritage=donnees["reservation"]["date_facture"],
                                        voir_facture=voir_facture,
                                        annuler_facture=annuler_facture,
                                        consulter_facture=consulter_facture,
                                    )
                                    with ui.row().classes("w-full justify-end gap-2 pt-3"):
                                        (
                                            ui.button("Facturer", icon="receipt_long", on_click=consulter_facture)
                                            .props("outline color=primary")
                                            .set_enabled(not annulee)
                                        )
                                        bouton_devis(reservation_id, actif=not annulee, avant=purger_tout)

                                panneau_factures()

                            # Onglet Journal
                            with ui.tab_panel("modifications").classes("p-0"):
                                with ui.row().classes(_BARRE_ONGLET):
                                    note = (
                                        ui.input("Ajouter une note au journal")
                                        .classes("flex-1 min-w-56")
                                        .on("keydown.enter", noter)
                                        .mark("fiche2-note-journal")
                                    )
                                    (
                                        ui.button("Ajouter la note", icon="edit_note", on_click=noter)
                                        .mark("fiche2-ajouter-note-journal")
                                    )

                                @ui.refreshable
                                def historique() -> None:
                                    entrees = donnees["historique"]
                                    if not entrees:
                                        etat_vide("history", "Aucune modification enregistrée.")
                                        return
                                    with ui.column().classes("w-full gap-0 divide-y divide-slate-100"):
                                        for entree in entrees:
                                            with ui.row().classes(
                                                "w-full items-start gap-3 px-4 py-2.5 text-sm hover:bg-slate-50"
                                            ):
                                                ui.label(date_heure(entree["date"])).classes(
                                                    "text-xs text-ardoise tabular-nums whitespace-nowrap pt-0.5"
                                                )
                                                ui.label(entree["auteur"] or "—").classes(
                                                    "px-2 py-0.5 rounded bg-slate-100 text-slate-700 "
                                                    "text-xs font-medium whitespace-nowrap"
                                                )
                                                ui.label(entree["description"]).classes(
                                                    "text-sm text-slate-800 whitespace-pre-line flex-1 min-w-0"
                                                )

                                historique()

                    # Carte Notes & Consignes
                    notes_internes = donnees["reservation"]["notes_internes"]
                    onglet_notes_depart = _onglet_notes_initial(valeurs, notes_internes)
                    with ui.card().props("flat bordered").classes("w-full rounded-lg p-0 gap-0 overflow-hidden"):
                        with ui.row().classes(
                            "w-full items-center justify-between px-4 pt-3 pb-1 border-b border-slate-200 bg-slate-50"
                        ):
                            ui.label("NOTES & CONSIGNES").classes(
                                "text-[11px] font-semibold tracking-wider text-ardoise uppercase"
                            )
                        with (
                            ui.tabs(value=onglet_notes_depart)
                            .props(
                                "dense align=left no-caps inline-label outside-arrows mobile-arrows "
                                "active-color=primary indicator-color=primary"
                            )
                            .classes("w-full bg-slate-50 text-ardoise border-b border-slate-200 px-2")
                            .mark("fiche2-onglets-notes") as onglets_notes
                        ):
                            pastilles_notes = {
                                cle: ui.tab(cle, libelle).mark(f"fiche2-onglet-{cle}")
                                for cle, libelle in _ONGLETS_NOTES
                            }
                            onglet_notes_internes = ui.tab("notes_internes", "Notes internes").mark(
                                "fiche2-onglet-notes_internes"
                            )
                        onglets_notes.on_value_change(lambda _: sauver_champs_modifies())

                        def _maj_pastille_et_apercu(cle: str, valeur: object) -> None:
                            valeurs[cle] = "" if valeur is None else valeur
                            _pastille(
                                pastilles_notes[cle],
                                None if valeur is None else str(valeur),
                                force=(
                                    bool(donnees.get("factures")) or bool(donnees["reservation"].get("numero_facture"))
                                )
                                if cle == "facturation"
                                else False,
                            )
                            if cle in ("notes", "notes_client"):
                                banniere_notes.refresh()

                        with ui.tab_panels(onglets_notes, value=onglet_notes_depart, animated=False).classes("w-full"):
                            marques_notes = {
                                "notes": "notes-reservation",
                                "notes_client": "notes-client",
                                "facturation": "facturation-reservation",
                                "notes_informatiques": "notes-informatiques",
                            }
                            for cle, _libelle in _ONGLETS_NOTES:
                                with ui.tab_panel(cle).classes("p-3 gap-2"):
                                    if cle == "notes_client":
                                        aide_notes_client = ui.label(
                                            "Rattachez un client pour enregistrer des notes client."
                                        ).classes("text-xs text-ardoise")
                                    champs[cle] = (
                                        ui.textarea()
                                        .bind_value(valeurs, cle)
                                        .on("blur", lambda cle=cle: sauver_champ(cle))
                                        .props("rows=5")
                                        .classes("w-full")
                                        .on_value_change(
                                            lambda evenement, cle=cle: _maj_pastille_et_apercu(cle, evenement.value)
                                        )
                                        .mark(marques_notes[cle])
                                    )
                                _pastille(
                                    pastilles_notes[cle],
                                    valeurs[cle],
                                    force=(
                                        bool(donnees.get("factures"))
                                        or bool(donnees["reservation"].get("numero_facture"))
                                    )
                                    if cle == "facturation"
                                    else False,
                                )
                            with ui.tab_panel("notes_internes").classes("p-3"):
                                champs["notes_internes"] = (
                                    ui.textarea(value=notes_internes or "")
                                    .props("rows=5 readonly")
                                    .classes("w-full font-mono")
                                    .mark("notes-internes")
                                )
                            _pastille(onglet_notes_internes, notes_internes)
                        champs["onglet_facturation"] = pastilles_notes["facturation"]

                # Colonne latérale (Folio permanent + Client & Contacts)
                with ui.element("div").classes("fiche2-colonne-laterale"):
                    # Carte Synthèse financière (Folio)
                    with (
                        ui.card()
                        .props("flat bordered")
                        .classes("w-full rounded-lg p-4 gap-3")
                        .mark("fiche2-folio")
                    ):
                        @ui.refreshable
                        def folio() -> None:
                            tot = donnees["totaux"]
                            annulee = statut_courant() == StatutReservation.annulee
                            if tot.solde > 0:
                                couleur_solde, libelle_etat, libelle_solde = "negative", "Solde dû", "Reste à régler"
                            elif tot.solde == 0:
                                couleur_solde, libelle_etat, libelle_solde = "positive", "Soldé", "Soldé"
                            else:
                                couleur_solde, libelle_etat, libelle_solde = "warning", "Trop-perçu", "Trop-perçu"

                            with ui.row().classes("w-full items-center justify-between gap-2"):
                                ui.label("SYNTHÈSE FINANCIÈRE").classes(
                                    "text-[11px] font-semibold tracking-wider text-ardoise uppercase"
                                )
                                badge(libelle_etat, couleur_solde)

                            with ui.column().classes("w-full gap-1.5 text-sm"):
                                _ligne_folio("Hébergement", tot.hebergement)
                                _ligne_folio("Taxe de séjour", tot.taxe_sejour)
                                _ligne_folio("Consommations", tot.consommations)
                                ui.separator().classes("my-1")
                                _ligne_folio("Total TTC", tot.total, gras=True)
                                _ligne_folio("Réglé", tot.regle)

                            with (
                                ui.row()
                                .classes(
                                    f"w-full items-center justify-between gap-2 rounded-lg px-3 py-2.5 "
                                    f"bg-{couleur_solde}-soft text-{couleur_solde}"
                                )
                                .mark("fiche2-solde")
                            ):
                                ui.label(libelle_solde).classes("text-xs font-semibold")
                                ui.label(format_euros(tot.solde)).classes("text-xl font-bold tabular-nums")

                            if tot.total > 0:
                                ratio = min(max(tot.regle / tot.total, 0.0), 1.0)
                                pourcent = round(ratio * 100)
                                couleur_barre = "bg-positive" if tot.solde <= 0 else "bg-primary"
                                with ui.column().classes("w-full gap-1"):
                                    with ui.element("div").classes(
                                        "w-full h-1.5 rounded-full bg-slate-200 overflow-hidden"
                                    ):
                                        ui.element("div").classes(f"h-full {couleur_barre}").style(
                                            f"width: {pourcent}%"
                                        )
                                    ui.label(f"{pourcent}\u00a0% réglé").classes(
                                        "text-[11px] text-ardoise text-right w-full tabular-nums"
                                    )

                            def aller_encaisser() -> None:
                                onglets_workspace.set_value("reglements")
                                actualiser_solde_reglement()

                            with ui.column().classes("w-full gap-2"):
                                if tot.solde > 0 and not annulee:
                                    (
                                        ui.button("Encaisser", icon="payments", on_click=aller_encaisser)
                                        .props("color=primary")
                                        .classes("w-full")
                                        .mark("fiche2-encaisser")
                                    )
                                with ui.row().classes("w-full items-center gap-2 no-wrap"):
                                    (
                                        ui.button("Facturer", icon="receipt_long", on_click=consulter_facture)
                                        .props("outline color=primary")
                                        .classes("flex-1")
                                        .set_enabled(not annulee)
                                        .mark("fiche2-facturer")
                                    )
                                    bouton_devis(reservation_id, actif=not annulee, avant=purger_tout)

                            ui.separator()
                            factures = donnees.get("factures", [])
                            courante = next(
                                (
                                    f
                                    for f in factures
                                    if f.get("courante")
                                    and f["type_facture"] == TypeFacture.facture
                                    and not f.get("est_annulee")
                                ),
                                None,
                            )
                            numero_heritage = donnees["reservation"].get("numero_facture")
                            if courante is not None:
                                with ui.row().classes("w-full items-center justify-between gap-2"):
                                    with ui.column().classes("gap-0 min-w-0 flex-1"):
                                        ui.label(f"Facture n° {courante['numero']}").classes(
                                            "text-xs font-semibold text-slate-800"
                                        )
                                        ui.label(
                                            f"{date_courte(courante['date_emission']) or '—'} · "
                                            f"{format_euros(courante['total_a_payer_centimes'])}"
                                        ).classes("text-[11px] text-ardoise tabular-nums")
                                    (
                                        ui.button(
                                            "Voir",
                                            icon="visibility",
                                            on_click=partial(voir_facture, courante["id"]),
                                        )
                                        .props("flat dense color=primary")
                                        .mark("fiche2-voir-facture-courante")
                                    )
                            elif numero_heritage:
                                with ui.row().classes("w-full items-center justify-between gap-2"):
                                    ui.label(f"Facture n° {numero_heritage} (sans archive)").classes(
                                        "text-xs text-slate-700"
                                    )
                                    ui.button("Voir", icon="visibility", on_click=consulter_facture).props(
                                        "flat dense color=primary"
                                    )
                            else:
                                with ui.row().classes("w-full items-center justify-between gap-2"):
                                    ui.label("Aucune facture émise").classes("text-xs text-ardoise")
                                    if factures:
                                        (
                                            ui.button(
                                                f"Historique ({len(factures)})",
                                                on_click=lambda: onglets_workspace.set_value("factures"),
                                            )
                                            .props("flat dense color=primary")
                                        )

                        folio()

                    # Carte Client & Contacts
                    with (
                        ui.card()
                        .props("flat bordered")
                        .classes("w-full rounded-lg p-4 gap-3")
                        .mark("fiche2-carte-client")
                    ):
                        # Sous-section Occupant (réservation)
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
                        with ui.element("div").classes("w-full fiche2-grille-contacts-duo"):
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
                        champs.update(
                            {
                                "nom_occupant": occupant,
                                "rechercher_client": loupe,
                                "telephone_occupant": telephone_occupant,
                                "email_occupant": email_occupant,
                            }
                        )

                        ui.separator()

                        # Sous-section Fiche Client (répertoire)
                        @ui.refreshable
                        def section_client() -> None:
                            with ui.row().classes("w-full items-center justify-between gap-2"):
                                with ui.row().classes("items-center gap-2"):
                                    ui.label("FICHE CLIENT").classes(
                                        "text-[11px] font-semibold tracking-wider text-ardoise uppercase"
                                    )
                                    if client_id is not None:
                                        ui.badge(f"n° {client_id}").props(
                                            "color=primary-soft text-color=primary"
                                        ).classes("px-2 py-0.5 text-xs font-semibold").mark("fiche2-client-id")
                                if client_id is not None:
                                    with ui.row().classes("items-center gap-0.5"):
                                        (
                                            ui.button(icon="swap_horiz", on_click=ouvrir_recherche_client)
                                            .props('flat dense round color=primary aria-label="Changer de client"')
                                            .tooltip("Changer de client")
                                            .mark("fiche2-changer-client")
                                        )
                                        (
                                            ui.button(icon="link_off", on_click=confirmation_delier_client.open)
                                            .props('flat dense round color=negative aria-label="Délier le client"')
                                            .tooltip("Délier le client")
                                            .mark("delier-client")
                                        )

                            if client_id is None:
                                with (
                                    ui.column()
                                    .classes(
                                        "w-full items-center gap-2 p-3 rounded-lg border border-dashed "
                                        "border-slate-300 bg-slate-50 text-center"
                                    )
                                    .mark("fiche2-client-vide")
                                ):
                                    ui.label("Aucune fiche client rattachée.").classes("text-xs text-ardoise")
                                    (
                                        ui.button(
                                            "Choisir ou créer un client",
                                            icon="person_search",
                                            on_click=ouvrir_recherche_client,
                                        )
                                        .props("outline dense color=primary")
                                        .mark("fiche2-lier-client")
                                    )
                                return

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
                            with ui.element("div").classes("w-full fiche2-grille-contacts-duo"):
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

                        section_client()

        verrouiller_client()

        # 3. Barre de pied discrète
        @ui.refreshable
        def barre_pied() -> None:
            annulee = statut_courant() == StatutReservation.annulee
            with ui.row().classes(
                "w-full items-center justify-between gap-3 px-4 py-2.5 bg-white "
                "border border-slate-200 rounded-lg flex-wrap"
            ):
                if annulee:
                    (
                        ui.button("Reprendre la réservation", icon="event_available", on_click=reprendre)
                        .props("outline dense color=primary")
                        .mark("fiche2-reprendre-reservation")
                    )
                else:
                    (
                        ui.button(
                            "Annuler la réservation",
                            icon="event_busy",
                            on_click=confirmation_annulation.open,
                        )
                        .props("outline dense color=negative")
                        .mark("fiche2-annuler-reservation")
                    )
                ui.label("Enregistrement automatique · Ctrl+S").classes("text-xs text-slate-400")

        def compter() -> None:
            nb_factures = len(donnees.get("factures", [])) or (
                1 if donnees["reservation"].get("numero_facture") else 0
            )
            compteurs = {**donnees["compteurs"], "factures": nb_factures}
            for cle, onglet in onglets_comptes.items():
                onglet.props["label"] = f"{_ONGLETS_ESPACE[cle]} ({compteurs[cle]})"

        compter()
        barre_pied()


def _ligne_folio(libelle: str, montant: int, *, gras: bool = False) -> None:
    classe_texte = "font-semibold text-slate-900" if gras else "text-slate-600"
    classe_montant = "font-semibold text-slate-900 text-base" if gras else "text-slate-800"
    with ui.row().classes("w-full items-center justify-between gap-2"):
        ui.label(libelle).classes(classe_texte)
        ui.label(format_euros(montant)).classes(f"{classe_montant} tabular-nums")


def _tableau_factures_v2(
    *,
    factures: list[dict],
    numero_heritage: int | None,
    date_heritage: date | None,
    voir_facture: Callable[[int], Awaitable[None]],
    annuler_facture: Callable[[int, int], Awaitable[None]],
    consulter_facture: Callable[[], Awaitable[None]],
) -> None:
    with ui.element("div").classes("w-full overflow-x-auto"):
        with ui.element("table").classes("w-full text-sm border-collapse").mark("liste-factures-reservation"):
            with ui.element("thead"), ui.element("tr"):
                _th("Date", A_GAUCHE)
                _th("Numéro", A_GAUCHE)
                _th("Destinataire", A_GAUCHE)
                _th("Prix total", A_DROITE)
                _th("Actions", A_DROITE)
            with ui.element("tbody"):
                if not factures:
                    with ui.element("tr"):
                        _td(date_courte(date_heritage) or "—", A_GAUCHE)
                        with ui.element("td").classes(f"{TD} {A_GAUCHE}"):
                            with ui.row().classes("items-center gap-2 no-wrap"):
                                ui.label(f"n° {numero_heritage}")
                                ui.badge("Sans archive", color="ardoise-soft", text_color="ardoise")
                        _td("—", A_GAUCHE)
                        _td("—", A_DROITE)
                        with ui.element("td").classes(f"{TD} {A_DROITE}"):
                            (
                                ui.button("Voir", icon="visibility", on_click=consulter_facture)
                                .props("flat dense no-caps color=primary")
                                .mark("numero-facture")
                            )
                    return

                for facture in factures:
                    facture_id = facture["id"]
                    est_avoir = facture["type_facture"] == TypeFacture.avoir
                    est_annulee = bool(facture.get("est_annulee"))
                    courante = bool(facture.get("courante", True))
                    grisee = est_annulee or est_avoir or not courante
                    classe_ligne = "border-b border-slate-200 bg-slate-100 text-slate-400" if grisee else ""
                    with ui.element("tr").classes(classe_ligne).mark(f"ligne-facture-{facture_id}"):
                        _td(date_courte(facture["date_emission"]) or "—", A_GAUCHE)
                        with ui.element("td").classes(f"{TD} {A_GAUCHE}"):
                            with ui.row().classes("items-center gap-2 no-wrap"):
                                ui.label(f"n° {facture['numero']}")
                                if est_avoir:
                                    ui.badge("Avoir", color="ardoise-soft", text_color="ardoise")
                                elif est_annulee:
                                    ui.badge("Annulée", color="negative")
                                elif not courante:
                                    ui.badge("Remplacée", color="ardoise-soft", text_color="ardoise")
                        _td(facture.get("destinataire_nom") or "—", A_GAUCHE)
                        _td(format_euros(facture["total_a_payer_centimes"]), f"{A_DROITE} font-semibold")
                        with ui.element("td").classes(f"{TD} {A_DROITE}"):
                            with ui.row().classes("items-center justify-end gap-1 no-wrap"):
                                (
                                    ui.button("Voir", icon="visibility", on_click=partial(voir_facture, facture_id))
                                    .props("flat dense no-caps color=primary")
                                    .mark(f"voir-facture-{facture_id}")
                                )
                                couleur_ann = "grey-5" if grisee else "negative"
                                bouton_annuler = (
                                    ui.button(
                                        "Annuler",
                                        icon="cancel",
                                        on_click=partial(annuler_facture, facture_id, facture["numero"]),
                                    )
                                    .props(f"flat dense no-caps color={couleur_ann}")
                                    .mark(f"annuler-facture-{facture_id}")
                                )
                                if grisee:
                                    bouton_annuler.disable()


def _carte_sejour_v2(
    ligne: dict,
    *,
    modifier_ligne: Callable[[dict], Awaitable[None]],
    basculer_arrivee: Callable[[dict, bool, ui.card], Awaitable[None]],
    ouvrir_taxes: Callable[[dict], Awaitable[None]],
    ouvrir_etiquettes: Callable[[dict], Awaitable[None]],
    demander_suppression: Callable[[dict], None],
) -> None:
    manquante = ligne.get("chambre_id") is None
    arrive = bool(ligne.get("arrive"))
    bordure = "border-l-amber-500" if manquante else ("border-l-emerald-600" if arrive else "border-l-slate-300")
    fond_manquante = " bg-warning-soft/50" if manquante else ""
    etiquettes = ligne.get("etiquettes", [])
    taxes = ligne.get("taxes_sejour", [])

    with (
        ui.card()
        .props("flat bordered")
        .classes(
            f"w-full p-3 gap-2 cursor-pointer hover:bg-primary-pale/50 transition-colors border-l-4 {bordure}"
            f"{fond_manquante}"
        )
        .on("click", lambda ligne=ligne: modifier_ligne(ligne))
        .mark(f"ligne-sejour-{ligne['id']}")
    ) as carte_sejour:
        # Ligne haute : arrivée, chambre, type, occupant, étiquettes, actions
        with ui.element("div").classes("fiche2-sejour-ligne-haute w-full"):
            with ui.row().classes("items-center gap-2 flex-wrap min-w-0"):
                with ui.element("div").on("click.stop", js_handler="() => {}"):
                    (
                        ui.checkbox("Arrivé", value=arrive)
                        .props('dense aria-label="Arrivé"')
                        .on_value_change(
                            lambda evenement, ligne=ligne, carte=carte_sejour: basculer_arrivee(
                                ligne, bool(evenement.value), carte
                            )
                        )
                        .mark(f"arrive-sejour-{ligne['id']}")
                    )
                if manquante:
                    badge("Chambre à choisir", "warning")
                else:
                    ui.label(f"Ch. {ligne['chambre_nom']}").classes(
                        "px-2.5 py-0.5 rounded bg-primary-soft text-primary text-xs font-semibold"
                    )
                if ligne.get("type_chambre"):
                    ui.label(ligne["type_chambre"]).classes("text-sm font-medium text-slate-800")
                if ligne.get("nom_client"):
                    ui.label(f"· {ligne['nom_client']}").classes("text-sm text-ardoise")
                for etiquette in etiquettes:
                    couleur = etiquette["couleur"]
                    texte = couleur_texte_lisible(couleur)
                    (
                        ui.label(etiquette["nom"])
                        .classes("px-2 py-0.5 rounded-full text-[11px] font-semibold leading-tight")
                        .style(f"background-color: {couleur}; color: {texte};")
                        .mark(f"fiche2-etiquette-sejour-{ligne['id']}-{etiquette['id']}")
                    )

            with ui.row().classes("items-center gap-0.5 shrink-0").on("click.stop", js_handler="() => {}"):
                (
                    ui.button(icon="edit", on_click=lambda ligne=ligne: modifier_ligne(ligne))
                    .props('flat dense round color=ardoise aria-label="Modifier le séjour"')
                    .tooltip("Modifier le séjour")
                    .mark(f"fiche2-modifier-sejour-{ligne['id']}")
                )
                particulier_taxe = any(
                    item["statut_collecte"] is not StatutCollecteTaxe.a_collecter or not item["synchronisee"]
                    for item in taxes
                )
                with (
                    ui.button(icon="account_balance", on_click=lambda ligne=ligne: ouvrir_taxes(ligne))
                    .props(
                        f'flat dense round color={"primary" if particulier_taxe else "ardoise"} '
                        'aria-label="Gérer les taxes de séjour"'
                    )
                    .tooltip("Gérer les taxes de séjour")
                    .mark(f"taxes-sejour-{ligne['id']}")
                ):
                    if len(taxes) > 1:
                        ui.badge(str(len(taxes))).props("floating rounded color=primary").classes("text-[10px]")
                noms_etiquettes = ", ".join(item["nom"] for item in etiquettes)
                with (
                    ui.button(icon="label", on_click=lambda ligne=ligne: ouvrir_etiquettes(ligne))
                    .props(
                        f'flat dense round color={"primary" if etiquettes else "ardoise"} '
                        'aria-label="Gérer les étiquettes du séjour"'
                    )
                    .tooltip(f"Étiquettes : {noms_etiquettes}" if noms_etiquettes else "Gérer les étiquettes")
                    .mark(f"etiquettes-sejour-{ligne['id']}")
                ):
                    if etiquettes:
                        ui.badge(str(len(etiquettes))).props("floating rounded color=primary").classes("text-[10px]")
                (
                    ui.button(icon="delete", on_click=lambda ligne=ligne: demander_suppression(ligne))
                    .props('flat dense round color=negative aria-label="Supprimer le séjour"')
                    .tooltip("Supprimer le séjour")
                    .mark(f"supprimer-sejour-{ligne['id']}")
                )

        # Ligne basse : dates, nuits, occupation, tarif -> montant + taxe de séjour
        with ui.element("div").classes("fiche2-sejour-ligne-basse w-full text-xs text-ardoise"):
            with ui.row().classes("items-center gap-2 flex-wrap"):
                ui.label(f"{date_courte(ligne['date_debut'])} → {date_courte(ligne['date_fin'])}").classes(
                    "text-slate-700 font-medium tabular-nums"
                )
                badge(f"{ligne['nuits']} nuit{'s' if ligne['nuits'] > 1 else ''}", "ardoise")
                occupation = f"{ligne['adultes']} ad." + (f", {ligne['enfants']} enf." if ligne["enfants"] else "")
                ui.label(occupation).classes("tabular-nums")
            with ui.row().classes("items-center gap-3 flex-wrap tabular-nums"):
                tarif = (
                    f"{format_euros(ligne['prix_nuit_centimes'])}/nuit"
                    if ligne.get("montant_total_centimes") is None
                    else "Forfait"
                )
                with ui.row().classes("items-center gap-1.5"):
                    ui.label(f"{tarif} →")
                    ui.label(format_euros(ligne["montant"])).classes("text-sm font-semibold text-slate-900")
                with ui.element("div").on("click.stop", js_handler="() => {}"):
                    with (
                        ui.row()
                        .classes(
                            "items-center gap-1 px-2 py-0.5 rounded bg-slate-100 hover:bg-slate-200 "
                            "cursor-pointer transition-colors"
                        )
                        .on("click", lambda ligne=ligne: ouvrir_taxes(ligne))
                        .mark(f"fiche2-puce-taxe-{ligne['id']}") as puce_taxe
                    ):
                        ui.label(f"TS {format_euros(ligne['taxe'])}").classes("text-slate-700 font-medium")
                        if any(item["statut_collecte"] is StatutCollecteTaxe.collectee_ota for item in taxes):
                            badge("OTA", "primary")
                        elif any(item["statut_collecte"] is StatutCollecteTaxe.exoneree for item in taxes):
                            badge("Exonérée", "warning")
                        elif any(not item["synchronisee"] for item in taxes):
                            badge("Perso", "ardoise")
                if taxes:
                    details = []
                    for item in taxes:
                        statut_taxe = LIBELLES_STATUT_TAXE[item["statut_collecte"]]
                        morceau = f"{item['libelle']} : {format_euros(item['montant'])} ({statut_taxe})"
                        if item["motif_exoneration"]:
                            morceau += f" — {item['motif_exoneration']}"
                        details.append(morceau)
                    puce_taxe.tooltip("\n".join(details))
