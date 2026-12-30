import logging
from asyncio import Lock
from datetime import timedelta
from typing import Literal

from fastapi.responses import RedirectResponse, Response
from nicegui import app, background_tasks, events, ui
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from ma_receptionniste.auth import autoriser_page, current_user, hotel_courant_info, lire_session
from ma_receptionniste.consultations import ecran_parametres
from ma_receptionniste.disponibilites import disponibilites_par_type, matrice_disponibilites
from ma_receptionniste.facturation import PdfIndisponible, aujourd_hui_hotel
from ma_receptionniste.facturation_email import (
    VARIABLES_EMAIL,
    ModeleEmail,
    ModeleEmailInvalide,
    enregistrer_modele_email,
    lire_modele_email,
)
from ma_receptionniste.facturation_pdf import (
    TAILLE_MAX_MODELE_ODT,
    TYPE_MIME_ODT,
    enregistrer_modele_odt,
    lire_modele_odt,
    modele_odt_origine,
    modele_odt_personnalise_existe,
)
from ma_receptionniste.models import (
    JOURS_CHARGEMENT_PLANNING_MAX,
    HauteurPlanning,
    LiaisonWubook,
    ReglagesPlanning,
    TypeDocument,
)
from ma_receptionniste.pages.composants.etiquettes import carte_etiquettes
from ma_receptionniste.pages.composants.facture import carte_identite_hotel
from ma_receptionniste.pages.composants.fiche_type_chambre import ouvrir_fiche_type, ouvrir_fiche_virtuelle
from ma_receptionniste.pages.composants.modes_paiement import carte_modes_paiement
from ma_receptionniste.pages.composants.synchro_types import ouvrir_synchronisation_types
from ma_receptionniste.pages.composants.taxes_sejour import carte_taxes_sejour
from ma_receptionniste.pages.layout import (
    CHEMIN_ETIQUETTES,
    CHEMIN_FACTURATION,
    CHEMIN_GESTION_CHAMBRES,
    CHEMIN_INFORMATIONS_HOTEL,
    CHEMIN_MODES_PAIEMENT,
    CHEMIN_PARAMETRES,
    CHEMIN_REGLAGES_PLANNING,
    CHEMIN_TAXE_SEJOUR,
    badge,
    etat_vide,
    page,
)
from ma_receptionniste.pages.theme import date_heure
from ma_receptionniste.reglages_planning import (
    DELAIS_INFOBULLE,
    ZOOMS,
    enregistrer_reglages_planning,
    lire_reglages_planning,
)
from ma_receptionniste.saisie import (
    CatalogueInvalide,
    attribuer_chambres_virtuelles,
    attribuer_occupation_chambre,
    attribuer_type_chambre,
    basculer_etat,
    creer_chambre,
    creer_occupation_chambre,
    definir_chambre_non_vendable,
    modifier_etage_chambre,
    modifier_occupation_chambre,
    reordonner_chambres,
    supprimer_occupation_chambre,
)
from ma_receptionniste.tarifs import format_montant
from ma_receptionniste.tenant import contexte_hotel, run_io
from ma_receptionniste.types_wubook import (
    ComparaisonTypes,
    NatureEcartType,
    SynchronisationImpossible,
    comparer_types,
    lire_types_wubook,
    verification_types_necessaire,
)
from ma_receptionniste.wubook import (
    ImportWubookImpossible,
    enregistrer_config_wubook_hotel,
    lire_config_wubook_hotel,
    lister_plans_tarifaires_wubook,
)

_AVERTISSEMENTS = frozenset(
    {
        "Le libellé est obligatoire",
        "Le nom raccourci est obligatoire",
        "Le nom raccourci tient sur 4 caractères",
        "Le prix est obligatoire",
        "Le prix ne peut pas être négatif",
        "Le nombre de personnes doit être au moins 1",
        "Le type de lits est obligatoire",
        "L'étage doit être un nombre entier",
    }
)
_CHAMP = "borderless dense hide-bottom-space"
_CHAMP_CLASSES = "w-full rounded px-2 hover:bg-slate-100 focus-within:bg-slate-100"
_ENTETE = "text-xs font-semibold text-ardoise"
_LOGGER = logging.getLogger(__name__)
_AIDE_NON_VENDABLE = (
    "Une chambre non vendable est exclue des statistiques, des disponibilités et des mises à jour Channel Manager. "
    "Vous pouvez toujours y placer des réservations."
)

_CSS_ORDRE_CHAMBRES = """
[data-chambre-en-deplacement] { opacity: 0.5; }
[data-insertion-chambre="avant"] { box-shadow: inset 0 3px var(--q-primary); }
[data-insertion-chambre="apres"] { box-shadow: inset 0 -3px var(--q-primary); }
"""

_JS_DEBUT_DEPLACEMENT_CHAMBRE = """(e) => {
    const poignee = e.target.closest('[data-poignee-chambre]');
    if (!poignee) return;
    if (e.currentTarget.dataset.enregistrementOrdre) {
        e.preventDefault();
        return;
    }
    const ligne = poignee.closest('[data-chambre-ordre]');
    ligne.dataset.chambreEnDeplacement = '';
    e.dataTransfer.effectAllowed = 'move';
    e.dataTransfer.setData('text/plain', ligne.dataset.chambreOrdre);
}"""

_JS_SURVOL_DEPLACEMENT_CHAMBRE = """(e) => {
    const liste = e.currentTarget;
    if (!liste.querySelector('[data-chambre-en-deplacement]')) return;
    const cible = e.target.closest('[data-chambre-ordre]');
    if (!cible) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = 'move';
    liste.querySelector('[data-insertion-chambre]')?.removeAttribute('data-insertion-chambre');
    if (cible.hasAttribute('data-chambre-en-deplacement')) return;
    const boite = cible.getBoundingClientRect();
    cible.dataset.insertionChambre = e.clientY < boite.top + boite.height / 2 ? 'avant' : 'apres';
}"""

_JS_FIN_DEPLACEMENT_CHAMBRE = """(e) => {
    const liste = e.currentTarget;
    if (e.type === 'dragleave' && liste.contains(e.relatedTarget)) return;
    liste.querySelector('[data-insertion-chambre]')?.removeAttribute('data-insertion-chambre');
    if (e.type === 'dragend') {
        liste.querySelector('[data-chambre-en-deplacement]')?.removeAttribute('data-chambre-en-deplacement');
    }
}"""

_JS_DEPOT_CHAMBRE = """(e) => {
    const liste = e.currentTarget;
    const source = liste.querySelector('[data-chambre-en-deplacement]');
    const cible = e.target.closest('[data-insertion-chambre]');
    if (!source || !cible) return;
    e.preventDefault();
    const lignes = Array.from(liste.children);
    const precedent = lignes.indexOf(source);
    lignes.splice(precedent, 1);
    const suivant = lignes.indexOf(cible) + (cible.dataset.insertionChambre === 'apres' ? 1 : 0);
    if (precedent === suivant) return;
    lignes.splice(suivant, 0, source);
    liste.dataset.enregistrementOrdre = '1';
    emit({ordre: lignes.map(ligne => Number(ligne.dataset.chambreOrdre))});
}"""

_JS_DEPLACEMENT_CHAMBRE_CLAVIER = """(e) => {
    const poignee = e.target.closest('[data-poignee-chambre]');
    if (!poignee || !['ArrowUp', 'ArrowDown'].includes(e.key)) return;
    e.preventDefault();
    const liste = e.currentTarget;
    if (liste.dataset.enregistrementOrdre) return;
    const lignes = Array.from(liste.children);
    const source = poignee.closest('[data-chambre-ordre]');
    const precedent = lignes.indexOf(source);
    const suivant = precedent + (e.key === 'ArrowUp' ? -1 : 1);
    if (suivant < 0 || suivant >= lignes.length) return;
    [lignes[precedent], lignes[suivant]] = [lignes[suivant], lignes[precedent]];
    liste.dataset.enregistrementOrdre = '1';
    emit({ordre: lignes.map(ligne => Number(ligne.dataset.chambreOrdre)), focus: Number(source.dataset.chambreOrdre)});
}"""


def _lien(valeur: int | str | None) -> int | None:
    if valeur is None or valeur == "":
        return None
    return int(valeur)


def _ton(message: str) -> str:
    return "warning" if message in _AVERTISSEMENTS else "negative"


def _options_types(types: list[dict]) -> dict[int | None, str]:
    return {None: "Aucune", **{ligne["id"]: ligne["libelle"] for ligne in types}}


def _options_occupations(occupations: list[dict]) -> dict[int | None, str]:
    return {
        None: "Aucune",
        **{ligne["id"]: f"{ligne['nombre_personnes']} · {ligne['type_lits']}" for ligne in occupations},
    }


def _options_virtuelles(virtuelles: list[dict]) -> dict[int, str]:
    return {ligne["id"]: ligne["nom_raccourci"] for ligne in virtuelles}


def _conserver(valeur: int | None, options: dict[int | None, str]) -> int | None:
    return valeur if valeur in options else None


def _avec_choix(options: dict[int | None, str], identifiant: int | None, libelle: str | None) -> dict[int | None, str]:
    if identifiant is None or identifiant in options:
        return options
    return {**options, identifiant: libelle or "—"}


def anciennes_adresses_parametres() -> RedirectResponse:
    return RedirectResponse(CHEMIN_GESTION_CHAMBRES)


def telecharger_modele_odt(
    type_document: Literal["facture", "avoir", "devis"], origine: bool = False
) -> Response:
    etat = lire_session()
    if etat is None or etat.hotel_id is None:
        return RedirectResponse("/login", status_code=303)
    document = TypeDocument[type_document]
    with contexte_hotel(etat.hotel_id):
        try:
            nom, contenu = lire_modele_odt(document, origine=origine)
        except PdfIndisponible as erreur:
            return Response(str(erreur), status_code=503, media_type="text/plain")
    return Response(
        contenu,
        media_type=TYPE_MIME_ODT,
        headers={"Content-Disposition": f'attachment; filename="{nom}"'},
    )


def enregistrer_routes_modeles() -> None:
    """Rétablit les routes auxiliaires des paramètres si NiceGUI les a vidées entre deux tests."""
    chemins = {getattr(route, "path", None) for route in app.routes}
    for chemin in ("/chambres", CHEMIN_PARAMETRES):
        if chemin not in chemins:
            app.add_api_route(chemin, anciennes_adresses_parametres, methods=["GET"])
    chemin_odt = f"{CHEMIN_FACTURATION}/modeles/{{type_document}}.odt"
    if chemin_odt not in chemins:
        app.add_api_route(chemin_odt, telecharger_modele_odt, methods=["GET"])


enregistrer_routes_modeles()


@ui.page(CHEMIN_INFORMATIONS_HOTEL)
async def informations_hotel() -> None:
    with page(CHEMIN_INFORMATIONS_HOTEL, "Informations de l'hôtel", responsive=True):
        await _faits_etablissement()
        await carte_identite_hotel()
        await _carte_wubook()


@ui.page(CHEMIN_TAXE_SEJOUR)
async def taxe_de_sejour() -> None:
    with page(CHEMIN_TAXE_SEJOUR, "Taxe de séjour", responsive=True):
        await carte_taxes_sejour()


@ui.page(CHEMIN_REGLAGES_PLANNING)
async def parametres_planning() -> None:
    reglages = await run_io(lire_reglages_planning)

    async def enregistrer() -> None:
        try:
            nouveaux = ReglagesPlanning.model_validate({cle: champ.value for cle, champ in champs.items()})
        except ValidationError:
            ui.notify(
                f"Saisissez des nombres entiers de 0 à {JOURS_CHARGEMENT_PLANNING_MAX} pour les jours.",
                type="warning",
            )
            return
        bouton.disable()
        try:
            await run_io(enregistrer_reglages_planning, nouveaux)
        except SQLAlchemyError:
            _LOGGER.exception("Impossible d’enregistrer les réglages du planning")
            ui.notify("Impossible d’enregistrer les réglages du planning.", type="negative")
        else:
            ui.notify("Réglages du planning enregistrés.", type="positive")
        finally:
            bouton.enable()

    champs = {}
    with page(CHEMIN_REGLAGES_PLANNING, "Réglages Planning", responsive=True):
        with (
            ui.card()
            .props("flat bordered")
            .classes("w-full max-w-3xl min-w-0 rounded-lg px-3 sm:px-4 py-3 sm:py-4 gap-4")
        ):
            ui.label("Grille du planning").classes("text-base font-semibold")
            ui.label("Ces réglages s’appliquent à tous les utilisateurs.").classes("text-sm text-ardoise")
            with ui.element("div").classes("w-full grid grid-cols-1 sm:grid-cols-2 gap-4"):
                for cle, libelle in (
                    ("jours_avant", "Jours à charger avant aujourd’hui"),
                    ("jours_apres", "Jours à charger après aujourd’hui"),
                    ("jours_precedents", "Jours précédents à afficher à l’ouverture"),
                ):
                    champs[cle] = (
                        ui.number(
                            libelle, value=getattr(reglages, cle), min=0, max=JOURS_CHARGEMENT_PLANNING_MAX, step=1
                        )
                        .props("outlined dense")
                        .classes("w-full min-w-0")
                        .mark(cle)
                    )
                champs["zoom"] = (
                    ui.select(
                        {cle: f"{jours} jours" for cle, (jours, _) in ZOOMS.items()},
                        label="Zoom à l’ouverture",
                        value=reglages.zoom,
                    )
                    .props("outlined dense")
                    .classes("w-full min-w-0")
                    .mark("zoom")
                )
                champs["hauteur"] = (
                    ui.select(
                        {hauteur: hauteur.capitalize() for hauteur in HauteurPlanning},
                        label="Hauteur des lignes",
                        value=reglages.hauteur,
                    )
                    .props("outlined dense")
                    .classes("w-full min-w-0")
                    .mark("hauteur")
                )
            ui.label("Aujourd’hui est inclus. Les jours précédents visibles sont limités aux jours chargés.").classes(
                "text-sm text-ardoise"
            )
            with ui.column().classes("w-full min-w-0 gap-1"):
                for cle, libelle in (
                    ("afficher_partenaire", "Afficher le partenaire sur les réservations"),
                    ("afficher_reglement", "Afficher l’état du règlement sur les réservations"),
                    ("surligner_week_ends", "Mettre en évidence les week-ends"),
                ):
                    champs[cle] = ui.switch(libelle, value=getattr(reglages, cle)).mark(cle)

        with (
            ui.card()
            .props("flat bordered")
            .classes("w-full max-w-3xl min-w-0 rounded-lg px-3 sm:px-4 py-3 sm:py-4 gap-4")
        ):
            ui.label("Infobulles du planning").classes("text-base font-semibold")
            ui.label(
                "Choisissez les informations affichées au survol des séjours et des chambres, "
                "indépendamment des blocs de la grille."
            ).classes("text-sm text-ardoise")
            with ui.column().classes("w-full min-w-0 gap-1"):
                for cle, libelle in (
                    ("infobulles_actives", "Activer les infobulles sur les séjours"),
                    (
                        "infobulle_chambre_en_tete",
                        "Afficher une infobulle détaillée sur les chambres (colonne de gauche)",
                    ),
                ):
                    champs[cle] = ui.switch(libelle, value=getattr(reglages, cle)).mark(cle)
            champs["infobulle_delai_ms"] = (
                ui.select(
                    DELAIS_INFOBULLE,
                    label="Délai d’apparition",
                    value=reglages.infobulle_delai_ms,
                )
                .props("outlined dense")
                .classes("w-full sm:w-64")
                .mark("infobulle_delai_ms")
            )
            ui.separator()
            ui.label("Informations affichées dans l’infobulle des séjours").classes("text-sm font-medium")
            with ui.element("div").classes("w-full grid grid-cols-1 sm:grid-cols-2 gap-x-6 gap-y-1"):
                for cle, libelle in (
                    ("infobulle_occupation", "Occupation (adultes / enfants)"),
                    ("infobulle_chambre_groupe", "Chambre, type et groupe (multi-chambres)"),
                    ("infobulle_horaires", "Horaires check-in / check-out"),
                    ("infobulle_partenaire", "Partenaire et référence de réservation"),
                    ("infobulle_reglement", "Montants et détail du règlement"),
                    ("infobulle_etiquettes", "Étiquettes"),
                    ("infobulle_consommations", "Produits récurrents et consommations"),
                    ("infobulle_notes", "Notes de la réservation"),
                    ("infobulle_notes_internes", "Notes internes"),
                    ("infobulle_evenements", "Événements recouverts"),
                    ("infobulle_coordonnees", "Coordonnées (téléphone, email, pays)"),
                    ("infobulle_notes_client_facturation", "Notes client et facturation"),
                ):
                    interrupteur = ui.switch(libelle, value=getattr(reglages, cle)).mark(cle)
                    interrupteur.bind_enabled_from(champs["infobulles_actives"], "value")
                    champs[cle] = interrupteur

        bouton = (
            ui.button("Enregistrer", on_click=enregistrer)
            .classes("w-full sm:w-auto self-start")
            .mark("enregistrer-reglages-planning")
        )


@ui.page(CHEMIN_FACTURATION)
async def parametres_facturation() -> None:
    facture = await run_io(lire_modele_email, TypeDocument.facture)
    avoir = await run_io(lire_modele_email, TypeDocument.avoir)
    devis = await run_io(lire_modele_email, TypeDocument.devis)
    personnalise_facture = bool(await run_io(modele_odt_personnalise_existe, TypeDocument.facture))
    personnalise_avoir = bool(await run_io(modele_odt_personnalise_existe, TypeDocument.avoir))
    personnalise_devis = bool(await run_io(modele_odt_personnalise_existe, TypeDocument.devis))
    with page(CHEMIN_FACTURATION, "Facturation", responsive=True):
        with ui.column().classes("w-full gap-4 min-w-0 facturation-conteneur"):
            with ui.column().classes("w-full gap-2"):
                ui.label("Modèles de document LibreOffice").classes("text-base font-semibold")
                ui.label(
                    "Téléchargez le modèle actif et modifiez sa mise en page dans LibreOffice Writer. "
                    "Conservez les champs automatiques, puis déposez le fichier .odt."
                ).classes("text-sm text-ardoise")
            with ui.element("div").classes("w-full facturation-grille-cartes"):
                _carte_modele_odt(TypeDocument.facture, personnalise_initial=personnalise_facture)
                _carte_modele_odt(TypeDocument.avoir, personnalise_initial=personnalise_avoir)
                _carte_modele_odt(TypeDocument.devis, personnalise_initial=personnalise_devis)
            with ui.element("div").classes("w-full facturation-grille-cartes"):
                _carte_modele_email(TypeDocument.facture, facture)
                _carte_modele_email(TypeDocument.avoir, avoir)
                _carte_modele_email(TypeDocument.devis, devis)
            with (
                ui.card()
                .props("flat bordered")
                .classes("w-full max-w-full min-w-0 rounded-lg px-3 sm:px-4 py-3 gap-2")
            ):
                ui.label("Variables disponibles").classes("text-sm font-semibold")
                ui.label("Insérez ces variables dans l’objet ou le message.").classes("text-sm text-ardoise")
                for variable, libelle in VARIABLES_EMAIL.items():
                    with ui.row().classes("w-full items-baseline gap-x-2 gap-y-0.5 text-sm flex-wrap"):
                        ui.label(f"{{{{ {variable} }}}}").classes("font-mono break-all")
                        ui.label(libelle).classes("text-ardoise [overflow-wrap:anywhere]")


def _carte_modele_odt(document: TypeDocument, *, personnalise_initial: bool = False) -> None:
    origine = modele_odt_origine(document)
    url = f"{CHEMIN_FACTURATION}/modeles/{document.name}.odt"

    def definir_etat(personnalise: bool) -> None:
        etat.set_text("Modèle personnalisé actif" if personnalise else "Modèle d’origine actif")
        bouton_origine.set_visibility(personnalise)

    async def actualiser() -> None:
        personnalise = bool(await run_io(modele_odt_personnalise_existe, document))
        definir_etat(personnalise)

    def rejeter() -> None:
        ui.notify("Choisissez un fichier .odt de 5 Mo maximum.", type="warning")

    async def deposer(e: events.UploadEventArguments) -> None:
        if not e.file.name.lower().endswith(".odt") or e.file.size() > TAILLE_MAX_MODELE_ODT:
            rejeter()
            depot.reset()
            return

        depot.disable()
        etat.set_text("Vérification du modèle et génération du PDF…")
        try:
            contenu = await e.file.read()
            session = lire_session()
            if session is None or not autoriser_page(e.client.request, session) or current_user() is None:
                ui.notify("Reconnectez-vous pour modifier le modèle.", type="warning")
                return
            await run_io(enregistrer_modele_odt, document, contenu)
        except PdfIndisponible as erreur:
            ui.notify(str(erreur), type="negative")
        except OSError:
            _LOGGER.exception("Échec de l’enregistrement du modèle ODT de %s", document.value)
            ui.notify("Le modèle n’a pas pu être enregistré.", type="negative")
        else:
            ui.notify(f"Modèle de {document.value.lower()} enregistré.", type="positive")
        finally:
            await actualiser()
            depot.reset()
            depot.enable()

    with (
        ui.card()
        .props("flat bordered")
        .classes("w-full max-w-full min-w-0 rounded-lg px-3 sm:px-4 py-3 gap-3 overflow-hidden")
    ):
        ui.label(f"Modèle de {document.value.lower()}").classes("text-sm font-semibold")
        etat = ui.label().classes("text-sm text-ardoise")
        with ui.row().classes("w-full items-center gap-2 flex-wrap"):
            ui.button(
                "Télécharger le modèle actif",
                icon="download",
                on_click=lambda: ui.download.from_url(url, filename=origine.name),
            ).props("flat").mark(f"telecharger-modele-odt-{document.name}")
            bouton_origine = (
                ui.button(
                    "Télécharger l’original",
                    on_click=lambda: ui.download.from_url(f"{url}?origine=true", filename=origine.name),
                )
                .props("flat")
                .tooltip("Redéposez ce fichier pour rétablir le modèle d’origine.")
                .mark(f"telecharger-modele-origine-{document.name}")
            )
        depot = (
            ui.upload(
                label="Déposer et activer un fichier .odt",
                auto_upload=True,
                max_file_size=TAILLE_MAX_MODELE_ODT,
                on_upload=deposer,
                on_rejected=rejeter,
            )
            .props("accept=.odt flat bordered")
            .classes("w-full max-w-full min-w-0")
            .mark(f"deposer-modele-odt-{document.name}")
        )
        definir_etat(personnalise_initial)


def _carte_modele_email(type_document: TypeDocument, modele: ModeleEmail) -> None:
    libelles = {
        TypeDocument.facture: "la facture",
        TypeDocument.avoir: "la facture d’avoir",
        TypeDocument.devis: "le devis",
    }
    document = libelles[type_document]

    async def enregistrer() -> None:
        try:
            await run_io(enregistrer_modele_email, type_document, sujet.value or "", message.value or "")
        except ModeleEmailInvalide as erreur:
            ui.notify(str(erreur), type="warning")
            return
        ui.notify(f"Modèle d’email enregistré pour {document}", type="positive")

    suffixe = type_document.name
    with ui.card().props("flat bordered").classes("w-full max-w-full min-w-0 rounded-lg px-3 sm:px-4 py-3 gap-3"):
        ui.label(f"Modèle d’email pour {document}").classes("text-sm font-semibold")
        sujet = ui.input("Objet", value=modele.sujet).classes("w-full min-w-0").mark(f"sujet-email-{suffixe}")
        message = (
            ui.textarea("Message", value=modele.message)
            .props("rows=7")
            .classes("w-full min-w-0")
            .mark(f"message-email-{suffixe}")
        )
        ui.button("Enregistrer le modèle", on_click=enregistrer).classes("w-full sm:w-auto self-start").mark(
            f"enregistrer-modele-email-{suffixe}"
        )


@ui.page(CHEMIN_MODES_PAIEMENT)
async def modes_de_paiement() -> None:
    with page(CHEMIN_MODES_PAIEMENT, "Modes de paiement", responsive=True):
        await carte_modes_paiement()


@ui.page(CHEMIN_ETIQUETTES)
async def parametres_etiquettes() -> None:
    with page(CHEMIN_ETIQUETTES, "Étiquettes", responsive=True):
        await carte_etiquettes()


def _prix_affiche(prix: float | None) -> str:
    if prix is None:
        return "—"
    return f"{format_montant(round(float(prix) * 100))} €"


def _badge_wubook(comparaison: ComparaisonTypes, *, virtuelle: bool, objet: dict) -> None:
    if comparaison.lue_le is None:
        ui.label("—").classes("text-ardoise")
        return
    ecarts = [ecart for ecart in comparaison.ecarts if ecart.virtuelle == virtuelle and ecart.objet_id == objet["id"]]
    if objet["a_supprimer"] or any(ecart.nature == NatureEcartType.suppression for ecart in ecarts):
        badge("À supprimer", "negative")
    elif any(ecart.nature == NatureEcartType.creation for ecart in ecarts):
        badge("À créer sur le Channel Manager", "accent")
    elif any(ecart.nature == NatureEcartType.disparition for ecart in ecarts):
        badge("Supprimé sur le Channel Manager", "negative")
    elif ecarts:
        nb = len(ecarts)
        badge(f"{nb} différence{'s' if nb > 1 else ''}", "warning")
    else:
        badge("Identique", "positive")


@ui.page(CHEMIN_GESTION_CHAMBRES)
async def parametres() -> None:
    page_courante = ui.context.client
    ui.add_css(_CSS_ORDRE_CHAMBRES, shared=False)
    disponibilites: dict[int, ui.label] = {}
    verrou_disponibilites = Lock()
    cfg_wubook = await run_io(lire_config_wubook_hotel)
    relie = bool(cfg_wubook and cfg_wubook.relie)
    comparaison_types = ComparaisonTypes(ecarts=(), lue_le=None)
    lecture_types_en_cours = False
    erreur_types_wubook = ""
    dialogue_synchro: ui.dialog | None = None
    dialogue_fiche: ui.dialog | None = None
    ouverture_fiche_en_cours = False
    bouton_lire_types: ui.button | None = None
    bouton_synchro_types: ui.button | None = None
    zone_etat_types: ui.row | None = None

    async def actualiser_disponibilites() -> None:
        async with verrou_disponibilites:
            jour = await run_io(aujourd_hui_hotel)
            matrice = await run_io(matrice_disponibilites, jour, jour + timedelta(days=1))
            if matrice is None or page_courante.is_deleted:
                return
            totaux = disponibilites_par_type(matrice)
            par_type = {
                type_["id"]: valeurs[0] for type_, valeurs in zip(totaux["types"], totaux["valeurs"], strict=True)
            }
            for type_id, label in disponibilites.items():
                label.set_text(str(par_type[type_id]) if type_id in par_type else "—")

    def _actualiser_entete_types() -> None:
        if relie and bouton_lire_types is not None and bouton_synchro_types is not None and zone_etat_types is not None:
            nb = len(comparaison_types)
            bouton_lire_types.set_enabled(not lecture_types_en_cours)
            bouton_synchro_types.set_text(f"Synchroniser ({nb})" if nb else "Synchroniser")
            bouton_synchro_types.props(f"color={'primary' if nb else 'grey-5'}")
            bouton_synchro_types.set_enabled(nb > 0 and not lecture_types_en_cours)
            zone_etat_types.clear()
            with zone_etat_types:
                if lecture_types_en_cours:
                    ui.spinner(size="sm")
                    ui.label("Lecture du Channel Manager…").classes("text-sm text-ardoise")
                elif comparaison_types.lue_le is not None:
                    identique = nb == 0
                    ui.icon("check_circle" if identique else "sync_problem", size="1.2rem").classes(
                        "text-positive" if identique else "text-warning"
                    )
                    etat = (
                        "Identique au Channel Manager"
                        if identique
                        else f"{nb} différence{'s' if nb > 1 else ''} avec le Channel Manager"
                    )
                    ui.label(f"{etat} · lu le {date_heure(comparaison_types.lue_le)}").classes(
                        "text-sm text-slate-700"
                    ).mark("etat-types-wubook")
        texte_erreur_types.set_text(erreur_types_wubook)
        texte_erreur_types.set_visibility(bool(erreur_types_wubook))

    async def recharger() -> None:
        if page_courante.is_deleted:
            return
        with page_courante:
            await corps.refresh()

    async def lire_types(*, automatique: bool = False) -> None:
        nonlocal lecture_types_en_cours, erreur_types_wubook
        if lecture_types_en_cours:
            return
        lecture_types_en_cours = True
        erreur_types_wubook = ""
        if not page_courante.is_deleted:
            with page_courante:
                _actualiser_entete_types()
        try:
            await run_io(lire_types_wubook)
        except SynchronisationImpossible as erreur:
            erreur_types_wubook = str(erreur)
        except Exception:
            _LOGGER.exception("Erreur inattendue pendant la lecture des types WuBook")
            erreur_types_wubook = (
                "La lecture du Channel Manager s'est arrêtée sur une erreur inattendue. "
                "Vos types de chambres sont intacts."
            )
        else:
            if not automatique and not page_courante.is_deleted:
                with page_courante:
                    ui.notify("Types téléchargés depuis le Channel Manager", type="positive")
        finally:
            lecture_types_en_cours = False
        await recharger()

    async def synchroniser_types() -> None:
        nonlocal dialogue_synchro
        if page_courante.is_deleted:
            return
        with page_courante:
            if dialogue_synchro is None or dialogue_synchro.is_deleted:
                dialogue_synchro = await ouvrir_synchronisation_types(recharger)

    async def ouvrir_fiche(ouvrir, *arguments) -> None:
        nonlocal dialogue_fiche, ouverture_fiche_en_cours
        if page_courante.is_deleted or ouverture_fiche_en_cours:
            return
        if dialogue_fiche is not None and not dialogue_fiche.is_deleted:
            return
        ouverture_fiche_en_cours = True
        try:
            with page_courante:
                dialogue_fiche = await ouvrir(*arguments)
        finally:
            ouverture_fiche_en_cours = False

    async def verifier_types_auto() -> None:
        if await run_io(verification_types_necessaire):
            await lire_types(automatique=True)

    @ui.refreshable
    async def corps() -> None:
        nonlocal comparaison_types
        ecran = await run_io(ecran_parametres)
        lue_comparaison = await run_io(comparer_types)
        if page_courante.is_deleted or ecran is None:
            return
        comparaison_types = lue_comparaison if lue_comparaison is not None else ComparaisonTypes(ecarts=(), lue_le=None)
        _actualiser_entete_types()
        options_types = _options_types(ecran["types"])
        options_occupations = _options_occupations(ecran["occupations"])
        options_virtuelles = _options_virtuelles(ecran["virtuelles"])
        type_nouvelle.set_options(options_types, value=_conserver(type_nouvelle.value, options_types))
        occupation_nouvelle.set_options(
            options_occupations, value=_conserver(occupation_nouvelle.value, options_occupations)
        )
        virtuelles_nouvelle.set_options(
            options_virtuelles, value=[valeur for valeur in virtuelles_nouvelle.value if valeur in options_virtuelles]
        )
        for slot in (slot_types, slot_occupations, slot_chambres):
            slot.clear()
        disponibilites.clear()
        with slot_types:
            _types(ecran["types"], comparaison_types)
        with slot_occupations:
            _occupations(ecran["occupations"])
        with slot_chambres:
            _chambres(ecran)
        await actualiser_disponibilites()

    async def _sauver(action, message: str | None) -> None:
        try:
            resultat = await action()
        except CatalogueInvalide as erreur:
            if not page_courante.is_deleted:
                with page_courante:
                    ui.notify(str(erreur), type=_ton(str(erreur)))
                    await corps.refresh()
            return
        if message is None:
            if resultat is False:
                return
            await recharger()
            return
        if resultat is not True:
            return
        if not page_courante.is_deleted:
            with page_courante:
                ui.notify(message, type="positive")
                await corps.refresh()

    def _types(types: list[dict], comparaison: ComparaisonTypes) -> None:
        with ui.card().props("flat bordered").classes(
            "w-full max-w-full min-w-0 rounded-lg p-0 gap-0 overflow-hidden"
        ):
            if not types:
                etat_vide("category", "Aucun type")
                return
            with ui.element("div").classes("w-full border-b border-slate-200 text-sm chambres-types-entete"):
                for titre in (
                    "Nom",
                    "Raccourci",
                    "Personnes",
                    "Prix",
                    "Disponibles aujourd’hui",
                    "Channel Manager",
                ):
                    ui.label(titre).classes(_ENTETE)
            for ligne in types:
                _ligne_type(ligne, comparaison)
                for virtuelle in ligne["virtuelles"]:
                    _ligne_virtuelle(ligne, virtuelle, comparaison)

    def _ligne_type(ligne: dict, comparaison: ComparaisonTypes) -> None:
        async def ouvrir() -> None:
            await ouvrir_fiche(ouvrir_fiche_type, ligne, recharger)

        async def ajouter_virtuelle() -> None:
            await ouvrir_fiche(ouvrir_fiche_virtuelle, ligne, None, recharger)

        with (
            ui.element("div")
            .classes("w-full border-b border-slate-100 text-sm chambres-type-ligne cursor-pointer hover:bg-slate-50")
            .props('tabindex=0 role="button"')
            .on("click", ouvrir)
            .on("keydown.enter", ouvrir)
            .mark(f"ligne-type-{ligne['id']}")
        ):
            with ui.element("div").classes("chambres-champ-cell").props('data-label="Nom"'):
                with ui.row().classes("w-full items-center justify-between gap-2 no-wrap min-w-0"):
                    ui.label(ligne["libelle"]).classes("font-medium [overflow-wrap:anywhere] min-w-0")
                    with (
                        ui.element("div")
                        .classes("shrink-0")
                        .on("click.stop", js_handler="() => {}")
                        .on("keydown.enter.stop", js_handler="() => {}")
                    ):
                        bouton_ajout = (
                            ui.button(icon="add", on_click=ajouter_virtuelle)
                            .props('flat round dense size=xs color=ardoise aria-label="Ajouter une chambre virtuelle"')
                            .tooltip("Ajouter une chambre virtuelle")
                            .mark(f"ajouter-virtuelle-{ligne['id']}")
                        )
                        if ligne["a_supprimer"]:
                            bouton_ajout.disable()
            with ui.element("div").classes("chambres-champ-cell").props('data-label="Raccourci"'):
                ui.label(ligne["nom_raccourci"] or "—").classes("tabular-nums text-ardoise")
            with ui.element("div").classes("chambres-champ-cell").props('data-label="Personnes"'):
                ui.label(str(ligne["capacite"]) if ligne["capacite"] is not None else "—").classes("tabular-nums")
            with ui.element("div").classes("chambres-champ-cell").props('data-label="Prix"'):
                ui.label(_prix_affiche(ligne["prix_defaut"])).classes("tabular-nums")
            with ui.element("div").classes("chambres-champ-cell").props('data-label="Disponibles aujourd’hui"'):
                disponibilites[ligne["id"]] = (
                    ui.label("—").classes("tabular-nums").mark(f"disponibilite-type-{ligne['id']}")
                )
            with ui.element("div").classes("chambres-champ-cell").props('data-label="Channel Manager"'):
                with ui.element("div"):
                    _badge_wubook(comparaison, virtuelle=False, objet=ligne)

    def _ligne_virtuelle(type_: dict, virtuelle: dict, comparaison: ComparaisonTypes) -> None:
        async def ouvrir() -> None:
            await ouvrir_fiche(ouvrir_fiche_virtuelle, type_, virtuelle, recharger)

        nom_virtuelle = virtuelle["nom"] or virtuelle["nom_raccourci"]
        with (
            ui.element("div")
            .classes("w-full border-b border-slate-100 text-sm chambres-type-ligne cursor-pointer hover:bg-slate-50")
            .props('tabindex=0 role="button"')
            .on("click", ouvrir)
            .on("keydown.enter", ouvrir)
            .mark(f"ligne-virtuelle-{virtuelle['id']}")
        ):
            with ui.element("div").classes("chambres-champ-cell").props('data-label="Nom"'):
                with ui.row().classes("items-center gap-1.5 pl-4 no-wrap min-w-0"):
                    ui.label("↳").classes("text-ardoise shrink-0")
                    ui.label(nom_virtuelle).classes("text-slate-700 [overflow-wrap:anywhere] min-w-0")
            with ui.element("div").classes("chambres-champ-cell").props('data-label="Raccourci"'):
                ui.label(virtuelle["nom_raccourci"] or "—").classes("tabular-nums text-ardoise")
            with ui.element("div").classes("chambres-champ-cell").props('data-label="Personnes"'):
                ui.label(str(virtuelle["capacite"]) if virtuelle["capacite"] is not None else "—").classes(
                    "tabular-nums"
                )
            with ui.element("div").classes("chambres-champ-cell").props('data-label="Prix"'):
                ui.label(_prix_affiche(virtuelle["prix_defaut"])).classes("tabular-nums")
            with ui.element("div").classes("chambres-champ-cell").props('data-label="Disponibles aujourd’hui"'):
                ui.label("—").classes("text-ardoise")
            with ui.element("div").classes("chambres-champ-cell").props('data-label="Channel Manager"'):
                with ui.element("div"):
                    _badge_wubook(comparaison, virtuelle=True, objet=virtuelle)

    def _occupations(occupations: list[dict]) -> None:
        with ui.card().props("flat bordered").classes(
            "w-full max-w-full min-w-0 rounded-lg p-0 gap-0 overflow-hidden"
        ):
            if not occupations:
                etat_vide("bed", "Aucune occupation. Ajoutez la première avec le formulaire ci-dessus.")
                return
            with ui.element("div").classes("w-full border-b border-slate-200 text-sm chambres-occupations-entete"):
                for titre in ("Personnes", "Lits", ""):
                    ui.label(titre).classes(_ENTETE)
            for ligne in occupations:
                _ligne_occupation(ligne)

    def _ligne_occupation(ligne: dict) -> None:
        with ui.element("div").classes("w-full border-b border-slate-100 text-sm chambres-occupation-ligne"):
            with ui.element("div").classes("chambres-champ-cell").props('data-label="Personnes"'):
                personnes = (
                    ui.number(value=ligne["nombre_personnes"], min=0, precision=0)
                    .props(_CHAMP, remove="outlined")
                    .classes(_CHAMP_CLASSES)
                )
            with ui.element("div").classes("chambres-champ-cell").props('data-label="Lits"'):
                lits = ui.input(value=ligne["type_lits"]).props(_CHAMP, remove="outlined").classes(_CHAMP_CLASSES)

            async def enregistrer() -> None:
                personnes_saisies = int(personnes.value or 0)
                lits_saisis = (lits.value or "").strip()
                if personnes_saisies == ligne["nombre_personnes"] and lits_saisis == ligne["type_lits"]:
                    return
                await _sauver(
                    lambda: run_io(
                        modifier_occupation_chambre,
                        ligne["id"],
                        personnes_saisies,
                        lits_saisis,
                    ),
                    "Occupation enregistrée",
                )

            personnes.on("blur", enregistrer).on("keydown.enter", enregistrer)
            lits.on("blur", enregistrer).on("keydown.enter", enregistrer)

            async def supprimer() -> None:
                await _sauver(lambda: run_io(supprimer_occupation_chambre, ligne["id"]), None)

            with ui.element("div").classes("chambres-occ-actions"):
                ui.button("Supprimer", on_click=supprimer).props("flat dense color=negative")

    def _chambres(ecran: dict) -> None:
        chambres = ecran["chambres"]
        ordre_affiche = tuple(chambre["id"] for chambre in chambres)

        async def enregistrer_ordre(evenement: events.GenericEventArguments) -> None:
            args = evenement.args if isinstance(evenement.args, dict) else {}
            ordre = args.get("ordre")
            focus = args.get("focus")
            try:
                if not isinstance(ordre, list):
                    raise CatalogueInvalide("L'ordre des chambres est invalide")
                if await run_io(reordonner_chambres, ordre, ordre_affiche):
                    ui.notify("Ordre des chambres enregistré", type="positive")
            except CatalogueInvalide as erreur:
                ui.notify(str(erreur), type="warning")
            except SQLAlchemyError:
                _LOGGER.exception("Impossible d'enregistrer l'ordre des chambres")
                ui.notify("Impossible d'enregistrer l'ordre des chambres", type="negative")
            await corps.refresh()
            if type(focus) is int and focus in ordre_affiche:
                selecteur = f'[data-poignee-chambre="{focus}"]'
                evenement.client.run_javascript(
                    f"requestAnimationFrame(() => document.querySelector('{selecteur}')?.focus())"
                )

        with ui.card().props("flat bordered").classes(
            "w-full max-w-full min-w-0 rounded-lg p-0 gap-0 overflow-hidden"
        ):
            if not chambres:
                etat_vide("bed", "Aucune chambre. Ajoutez la première avec le formulaire ci-dessus.")
                return
            options_types = _options_types(ecran["types"])
            options_occupations = _options_occupations(ecran["occupations"])
            options_virtuelles = _options_virtuelles(ecran["virtuelles"])
            with ui.element("div").classes("w-full border-b border-slate-200 text-sm chambres-liste-entete"):
                for titre in (
                    "Position",
                    "Chambre",
                    "Étage",
                    "Type",
                    "Chambres virtuelles",
                    "Occupation",
                    "Non vendable",
                    "État",
                    "",
                ):
                    ui.label(titre).classes(_ENTETE)
            with ui.element("div").mark("ordre-chambres") as liste:
                for chambre in chambres:
                    with (
                        ui.element("div")
                        .classes("w-full border-b border-slate-100 text-sm chambres-liste-ligne")
                        .props(f'data-chambre-ordre="{chambre["id"]}"')
                    ):
                        _ligne_chambre(chambre, options_types, options_occupations, options_virtuelles)
            liste.on("dragstart", js_handler=_JS_DEBUT_DEPLACEMENT_CHAMBRE)
            liste.on("dragover", js_handler=_JS_SURVOL_DEPLACEMENT_CHAMBRE)
            liste.on("dragleave", js_handler=_JS_FIN_DEPLACEMENT_CHAMBRE)
            liste.on("dragend", js_handler=_JS_FIN_DEPLACEMENT_CHAMBRE)
            liste.on("drop", enregistrer_ordre, args=["ordre"], js_handler=_JS_DEPOT_CHAMBRE)
            liste.on(
                "keydown", enregistrer_ordre, args=["ordre", "focus"], js_handler=_JS_DEPLACEMENT_CHAMBRE_CLAVIER
            )

    def _ligne_chambre(chambre: dict, options_types: dict, options_occupations: dict, options_virtuelles: dict) -> None:
        prete = chambre["etat"] == "pret"
        with ui.element("div").classes("chambres-champ-cell chambres-liste-position").props('data-label="Position"'):
            with ui.row().classes("items-center gap-1 no-wrap tabular-nums text-ardoise"):
                with (
                    ui.element("button")
                    .props(f'type=button draggable=true data-poignee-chambre="{chambre["id"]}"')
                    .props('title="Glisser ou utiliser les flèches haut et bas"')
                    .classes("flex h-7 w-7 shrink-0 items-center justify-center rounded cursor-grab hover:bg-slate-100")
                ) as poignee:
                    poignee.props["aria-label"] = f"Déplacer la chambre {chambre['nom']} avec les flèches haut et bas"
                    ui.icon("drag_indicator", size="xs").props("aria-hidden=true").classes("pointer-events-none")
                ui.label(str(chambre["position"]))
        with ui.element("div").classes("chambres-champ-cell").props('data-label="Chambre"'):
            ui.label(chambre["nom"]).classes("font-semibold tabular-nums [overflow-wrap:anywhere]")
        with ui.element("div").classes("chambres-champ-cell").props('data-label="Étage"'):
            etage = (
                ui.number(value=chambre["etage"], precision=0, step=1)
                .props(_CHAMP, remove="outlined")
                .classes(_CHAMP_CLASSES)
                .mark(f"etage-chambre-{chambre['id']}")
            )

        async def changer_etage() -> None:
            if etage.value == chambre["etage"]:
                return
            await _sauver(
                lambda: run_io(modifier_etage_chambre, chambre["id"], etage.value),
                "Étage enregistré",
            )

        etage.on("blur", changer_etage).on("keydown.enter", changer_etage)
        with ui.element("div").classes("chambres-champ-cell").props('data-label="Type"'):
            select_type = (
                ui.select(
                    _avec_choix(options_types, chambre["type_chambre_id"], chambre["type_chambre"]),
                    value=chambre["type_chambre_id"],
                )
                .props("dense options-dense borderless", remove="outlined")
                .classes("w-full min-w-0")
                .mark(f"type-chambre-{chambre['id']}")
            )

        async def changer_type() -> None:
            await _sauver(
                lambda: run_io(attribuer_type_chambre, chambre["id"], _lien(select_type.value)),
                "Type enregistré",
            )

        select_type.on_value_change(changer_type)
        with ui.element("div").classes("chambres-champ-cell chambres-liste-virtuelles").props(
            'data-label="Chambres virtuelles"'
        ):
            select_virtuelles = (
                ui.select(options_virtuelles, value=chambre["chambres_virtuelles_ids"], multiple=True)
                .props("dense options-dense borderless use-chips", remove="outlined")
                .classes("w-full min-w-0")
                .mark(f"virtuelles-chambre-{chambre['id']}")
            )

        async def changer_virtuelles() -> None:
            await _sauver(
                lambda: run_io(
                    attribuer_chambres_virtuelles, chambre["id"], [int(valeur) for valeur in select_virtuelles.value]
                ),
                "Chambres virtuelles enregistrées",
            )

        select_virtuelles.on_value_change(changer_virtuelles)
        with ui.element("div").classes("chambres-champ-cell").props('data-label="Occupation"'):
            select_occupation = (
                ui.select(
                    _avec_choix(options_occupations, chambre["occupation_chambre_id"], None),
                    value=chambre["occupation_chambre_id"],
                )
                .props("dense options-dense borderless", remove="outlined")
                .classes("w-full min-w-0")
            )

        async def changer_occupation() -> None:
            await _sauver(
                lambda: run_io(attribuer_occupation_chambre, chambre["id"], _lien(select_occupation.value)),
                "Occupation enregistrée",
            )

        select_occupation.on_value_change(changer_occupation)
        with ui.element("div").classes("chambres-champ-cell").props('data-label="Non vendable"'):
            case_non_vendable = (
                ui.checkbox(value=chambre["non_vendable"])
                .props("dense")
                .mark(f"non-vendable-chambre-{chambre['id']}")
            )
            case_non_vendable.props["aria-label"] = f"Chambre {chambre['nom']} non vendable"

        async def changer_non_vendable() -> None:
            await _sauver(
                lambda: run_io(definir_chambre_non_vendable, chambre["id"], bool(case_non_vendable.value)),
                "Chambre non vendable" if case_non_vendable.value else "Chambre de nouveau vendable",
            )

        case_non_vendable.on_value_change(changer_non_vendable)
        with ui.element("div").classes("chambres-champ-cell").props('data-label="État"'):
            with ui.element("div"):
                badge(chambre["etat_label"], "positive" if prete else "warning")

        async def basculer() -> None:
            await run_io(basculer_etat, chambre["id"])
            await corps.refresh()

        with ui.element("div").classes("chambres-liste-actions"):
            ui.button("Marquer non prête" if prete else "Marquer prête", on_click=basculer).props(
                "flat dense color=primary"
            )

    async def ajouter_occupation() -> None:
        try:
            occupation_id = await run_io(
                creer_occupation_chambre,
                int(personnes_nouvelles.value or 0),
                lits_nouveaux.value or "",
            )
        except CatalogueInvalide as erreur:
            ui.notify(str(erreur), type=_ton(str(erreur)))
            return
        if occupation_id is None:
            return
        personnes_nouvelles.value = 1
        lits_nouveaux.value = ""
        await corps.refresh()
        ui.notify("Occupation ajoutée", type="positive")

    async def ajouter_chambre() -> None:
        if not (nom.value or "").strip():
            ui.notify("Le nom est obligatoire", type="warning")
            return
        try:
            chambre_id = await run_io(
                creer_chambre,
                nom.value,
                type_chambre_id=_lien(type_nouvelle.value),
                occupation_chambre_id=_lien(occupation_nouvelle.value),
                etage=etage_nouveau.value,
                chambres_virtuelles_ids=[int(valeur) for valeur in virtuelles_nouvelle.value],
                non_vendable=bool(non_vendable_nouvelle.value),
            )
        except CatalogueInvalide as erreur:
            ui.notify(str(erreur), type=_ton(str(erreur)))
            return
        except IntegrityError:
            ui.notify("Ce nom de chambre existe déjà", type="negative")
            return
        if chambre_id is None:
            return
        nom.value = ""
        etage_nouveau.value = 0
        type_nouvelle.value = None
        occupation_nouvelle.value = None
        virtuelles_nouvelle.value = []
        non_vendable_nouvelle.value = False
        await corps.refresh()
        ui.notify("Chambre ajoutée", type="positive")

    with page(CHEMIN_GESTION_CHAMBRES, "Gestion des chambres", responsive=True):
        with ui.column().classes("w-full gap-4 min-w-0 chambres-conteneur"):
            with ui.column().classes("w-full gap-3 min-w-0"):
                with ui.card().props("flat bordered").classes(
                    "w-full max-w-full min-w-0 rounded-lg px-3 sm:px-4 py-3 gap-2"
                ):
                    ui.label("Types de chambre").classes("text-sm font-semibold")
                    with ui.row().classes("w-full items-center gap-3 flex-wrap"):
                        ui.button(
                            "Ajouter un type",
                            icon="add",
                            on_click=lambda: ouvrir_fiche(ouvrir_fiche_type, None, recharger),
                        ).mark("ajouter-type")
                        if relie:
                            bouton_lire_types = (
                                ui.button(
                                    "Télécharger depuis le Channel Manager",
                                    icon="cloud_download",
                                    on_click=lambda: lire_types(),
                                )
                                .props("outline")
                                .tooltip("Vos modifications sont conservées.")
                                .mark("lire-types-wubook")
                            )
                            bouton_synchro_types = ui.button(
                                "Synchroniser",
                                icon="sync",
                                on_click=synchroniser_types,
                            ).mark("synchroniser-types")
                            zone_etat_types = ui.row().classes("items-center gap-2 no-wrap min-w-0")
                    texte_erreur_types = (
                        ui.label()
                        .classes("text-sm text-negative [overflow-wrap:anywhere]")
                        .mark("erreur-types-wubook")
                    )
                    texte_erreur_types.set_visibility(False)
                slot_types = ui.column().classes("w-full min-w-0")
            with ui.column().classes("w-full gap-3 min-w-0"):
                with ui.card().props("flat bordered").classes(
                    "w-full max-w-full min-w-0 rounded-lg px-3 sm:px-4 py-3 gap-3"
                ):
                    ui.label("Occupations").classes("text-sm font-semibold")
                    ui.label(
                        "Une occupation est partagée. La modifier change le nombre de personnes "
                        "et le type de lits de chaque chambre qui la cite."
                    ).classes("text-sm text-ardoise")
                    with ui.element("div").classes("w-full chambres-form-occupation"):
                        personnes_nouvelles = (
                            ui.number("Personnes", value=1, min=0, precision=0).classes("w-full min-w-0")
                        )
                        lits_nouveaux = (
                            ui.input("Type de lits")
                            .classes("w-full min-w-0")
                            .on("keydown.enter", ajouter_occupation)
                        )
                        ui.button("Ajouter", icon="add", on_click=ajouter_occupation).classes(
                            "w-full sm:w-auto shrink-0"
                        )
                slot_occupations = ui.column().classes("w-full min-w-0")
            with ui.column().classes("w-full gap-3 min-w-0"):
                with ui.card().props("flat bordered").classes(
                    "w-full max-w-full min-w-0 rounded-lg px-3 sm:px-4 py-3 gap-3"
                ):
                    ui.label("Chambres").classes("text-sm font-semibold")
                    ui.label(_AIDE_NON_VENDABLE).classes("text-sm text-ardoise")
                    with ui.element("div").classes("w-full chambres-form-ajout").mark("ajout-chambre"):
                        nom = (
                            ui.input("Nom ou numéro *")
                            .classes("w-full min-w-0")
                            .on("keydown.enter", ajouter_chambre)
                        )
                        type_nouvelle = ui.select({None: "Aucune"}, label="Type", value=None).classes(
                            "w-full min-w-0"
                        )
                        virtuelles_nouvelle = (
                            ui.select({}, label="Chambres virtuelles", value=[], multiple=True)
                            .props("use-chips")
                            .classes("w-full min-w-0")
                            .mark("virtuelles-nouvelle-chambre")
                        )
                        occupation_nouvelle = ui.select(
                            {None: "Aucune"}, label="Occupation", value=None
                        ).classes("w-full min-w-0")
                        etage_nouveau = (
                            ui.number("Étage", value=0, precision=0, step=1)
                            .classes("w-full min-w-0")
                            .mark("etage-nouvelle-chambre")
                        )
                        non_vendable_nouvelle = ui.checkbox("Non vendable").mark("non-vendable-nouvelle-chambre")
                        ui.button("Ajouter", icon="add", on_click=ajouter_chambre).classes(
                            "w-full sm:w-auto shrink-0"
                        )
                slot_chambres = ui.column().classes("w-full min-w-0")
        await corps()
        if relie:
            background_tasks.create(verifier_types_auto(), context=page_courante)
        ui.timer(30, actualiser_disponibilites, immediate=False).mark("actualisation-disponibilites")


async def _faits_etablissement() -> None:
    hotel = await run_io(hotel_courant_info)
    with ui.card().props("flat bordered").classes("w-full max-w-full min-w-0 rounded-lg px-3 sm:px-4 py-3"):
        with ui.element("div").classes(
            "w-full grid grid-cols-1 min-[360px]:grid-cols-2 md:grid-cols-4 gap-x-6 gap-y-3"
        ):
            _fait("Établissement", hotel.nom if hotel is not None else "—")
            if hotel is not None:
                _fait("Identifiant (slug)", hotel.slug)
                _fait("Fuseau horaire", hotel.timezone)
            _fait("Devise", hotel.devise if hotel is not None else "EUR")


async def _carte_wubook() -> None:
    cfg = await run_io(lire_config_wubook_hotel)
    if cfg is None or cfg.liaison == LiaisonWubook.aucune:
        return

    est_compte_adherent = cfg.liaison == LiaisonWubook.compte_adherent

    def _libelle_badge(config) -> str:
        if config.liaison == LiaisonWubook.compte_adherent:
            return "Compte adhérent"
        return "Token configuré" if config.token_configure else "Token non configuré"

    with ui.card().props("flat bordered").classes("w-full max-w-full min-w-0 rounded-lg px-3 sm:px-4 py-3 gap-3"):
        with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
            ui.label("Synchronisation Channel Manager").classes("text-sm font-semibold")
            statut_badge = badge(
                _libelle_badge(cfg),
                "positive" if cfg.token_configure else "ardoise",
            )
        with ui.element("div").classes("w-full grid grid-cols-1 sm:grid-cols-2 gap-3"):
            lcode: ui.input | None = None
            token: ui.input | None = None
            effacer_token: ui.checkbox | None = None
            if not est_compte_adherent:
                lcode = (
                    ui.input("Code établissement Channel Manager (LCODE)", value=cfg.lcode or "")
                    .classes("w-full min-w-0")
                    .mark("wubook-lcode")
                )
                token = (
                    ui.input("Clé API Channel Manager (laisser vide pour conserver)", password=True)
                    .classes("w-full min-w-0")
                    .mark("wubook-token")
                )
                effacer_token = ui.checkbox("Supprimer la clé API enregistrée").classes("sm:col-span-2")
            sync_auto = ui.switch("Synchronisation automatique des disponibilités", value=cfg.sync_auto).classes(
                "sm:col-span-2"
            )
            sync_delai = ui.number(
                "Délai min avant synchronisation (s)",
                value=cfg.sync_delai_secondes,
                min=1,
                step=1,
            ).classes("w-full min-w-0")
            sync_horizon = ui.number(
                "Horizon de synchronisation (jours)",
                value=cfg.sync_horizon_jours,
                min=1,
                max=730,
                step=1,
            ).classes("w-full min-w-0")
            options_plans = {0: "0 — Parité Channel Manager (défaut)"}
            if cfg.plan_tarifaire_id != 0:
                options_plans[cfg.plan_tarifaire_id] = (
                    f"{cfg.plan_tarifaire_id} — Plan tarifaire #{cfg.plan_tarifaire_id}"
                )
            with ui.row().classes("sm:col-span-2 w-full items-center gap-3 flex-wrap"):
                plan_tarifaire = (
                    ui.select(
                        options_plans,
                        label="Plan tarifaire Channel Manager (nouvelles réservations)",
                        value=cfg.plan_tarifaire_id,
                    )
                    .classes("flex-1 min-w-[16rem]")
                    .mark("wubook-plan-tarifaire")
                )
                bouton_charger_plans = (
                    ui.button("Charger les plans Channel Manager", icon="sync")
                    .props("outline no-caps")
                    .classes("w-full sm:w-auto shrink-0")
                    .mark("charger-plans-wubook")
                )

        async def charger_plans_wubook() -> None:
            bouton_charger_plans.disable()
            bouton_charger_plans.props("loading")
            try:
                plans = await run_io(lister_plans_tarifaires_wubook)
            except ImportWubookImpossible as erreur:
                ui.notify(str(erreur), type="warning")
                return
            finally:
                bouton_charger_plans.props(remove="loading")
                bouton_charger_plans.enable()
            if plans is None:
                return
            valeur_courante = int(plan_tarifaire.value or 0)
            nouvelles_options = {plan_id: f"{plan_id} — {nom}" for plan_id, nom in plans}
            if valeur_courante not in nouvelles_options:
                nouvelles_options[valeur_courante] = f"{valeur_courante} — Plan tarifaire #{valeur_courante}"
            plan_tarifaire.set_options(nouvelles_options, value=valeur_courante)
            plan_tarifaire.update()
            pluriel = "s" if len(plans) > 1 else ""
            ui.notify(f"{len(plans)} plan{pluriel} tarifaire{pluriel} chargé{pluriel}.", type="positive")

        bouton_charger_plans.on_click(charger_plans_wubook)

        async def enregistrer_wubook() -> None:
            try:
                if est_compte_adherent:
                    await run_io(
                        enregistrer_config_wubook_hotel,
                        lcode=None,
                        sync_auto=bool(sync_auto.value),
                        sync_delai_secondes=int(sync_delai.value or 600),
                        sync_delai_max_secondes=max(int(sync_delai.value or 600), cfg.sync_delai_max_secondes),
                        sync_horizon_jours=int(sync_horizon.value or 365),
                        plan_tarifaire_id=int(plan_tarifaire.value or 0),
                    )
                else:
                    assert lcode is not None and token is not None and effacer_token is not None
                    await run_io(
                        enregistrer_config_wubook_hotel,
                        lcode=lcode.value,
                        token=token.value,
                        effacer_token=bool(effacer_token.value),
                        sync_auto=bool(sync_auto.value),
                        sync_delai_secondes=int(sync_delai.value or 600),
                        sync_delai_max_secondes=max(int(sync_delai.value or 600), cfg.sync_delai_max_secondes),
                        sync_horizon_jours=int(sync_horizon.value or 365),
                        plan_tarifaire_id=int(plan_tarifaire.value or 0),
                    )
            except ImportWubookImpossible as erreur:
                ui.notify(str(erreur), type="warning")
                return
            if token is not None:
                token.set_value("")
            if effacer_token is not None:
                effacer_token.set_value(False)
            nouvelle = await run_io(lire_config_wubook_hotel)
            if nouvelle is not None and statut_badge is not None:
                statut_badge.set_text(_libelle_badge(nouvelle))
            ui.notify("Configuration Channel Manager enregistrée.", type="positive")

        ui.button("Enregistrer Channel Manager", on_click=enregistrer_wubook).classes(
            "w-full sm:w-auto self-start"
        ).mark("enregistrer-wubook")


def _fait(titre: str, valeur: str) -> None:
    with ui.column().classes("gap-0 min-w-0"):
        ui.label(titre).classes("text-xs text-ardoise")
        ui.label(valeur).classes("text-sm font-semibold [overflow-wrap:anywhere]")
