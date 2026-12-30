"""Dialogue super-administrateur de gestion de la liaison WuBook d'un hôtel."""

from __future__ import annotations

from collections.abc import Callable

from nicegui import background_tasks, ui

from ma_receptionniste.administration import (
    ErreurAdministration,
    ResumeHotelAdmin,
    definir_liaison_wubook,
)
from ma_receptionniste.comptes_wubook import (
    ComptesDisponibles,
    CompteWubookSimilaire,
    CreationIncertaine,
    DemandeCompteWubook,
    comptes_adherents_disponibles,
    creer_compte_adherent,
    etat_cle_administrateur,
    lire_mot_de_passe_wubook,
    proposer_compte_wubook,
    relier_compte_adherent,
    verifier_eligibilite_compte_adherent,
)
from ma_receptionniste.models import LiaisonWubook
from ma_receptionniste.tenant import run_io
from ma_receptionniste.wired import CompteCree, EtablissementACreer, ProprietaireACreer

_CARTE_DIALOGUE = "w-[36rem] max-w-[94vw] max-h-[90dvh] overflow-y-auto p-4 sm:p-5 gap-4"
_CARTE_RESULTAT = "w-[36rem] max-w-[94vw] p-4 sm:p-5 gap-4"

_AIDES_LIAISON_WUBOOK: dict[str, str] = {
    LiaisonWubook.aucune.value: "Les fonctions Channel Manager sont masquées pour cet hôtel.",
    LiaisonWubook.cle_api.value: (
        "L'administrateur de l'hôtel saisit le code établissement et la clé API dans « Informations de l'hôtel »."
    ),
    LiaisonWubook.compte_adherent.value: (
        "Cet hôtel utilise son compte adhérent Channel Manager géré par Ma Réceptionniste."
    ),
}

_MESSAGE_REFUS_CLE_API = "Cet hôtel a un compte adhérent Channel Manager : il ne peut pas passer en clé API."
_MESSAGE_CLE_ADMIN_ABSENTE = "Enregistrez d'abord la clé du compte administrateur Channel Manager."


def _preparer_ouverture(hotel_id: int, a_compte_adherent: bool) -> tuple[bool, str | None, DemandeCompteWubook | None]:
    if a_compte_adherent:
        return True, None, None
    etat_cle = etat_cle_administrateur()
    raison_refus = verifier_eligibilite_compte_adherent(hotel_id)
    if raison_refus is not None or not etat_cle.enregistree:
        return etat_cle.enregistree, raison_refus, None
    return True, None, proposer_compte_wubook(hotel_id)


def _afficher_compte_wubook_cree(nom_hotel: str, compte: CompteCree) -> None:
    with ui.dialog() as dialogue, ui.card().classes(_CARTE_RESULTAT).mark("resultat-compte-wubook"):
        ui.label(f"Compte Channel Manager créé : {nom_hotel}").classes("text-lg font-semibold [overflow-wrap:anywhere]")
        ui.label(
            "Notez ces identifiants. Le mot de passe reste chiffré et consultable depuis le dialogue Channel Manager."
        ).classes("text-xs text-ardoise")
        with ui.column().classes("w-full gap-1 rounded bg-slate-50 border border-slate-200 px-3 py-2"):
            ui.label(f"Compte Channel Manager : {compte.acode}").classes("text-sm font-mono break-all")
            ui.label(f"Établissement : {compte.lcode}").classes("text-sm font-mono break-all")
            ui.label(f"Mot de passe : {compte.mot_de_passe}").classes("text-sm font-mono break-all")
        with ui.row().classes("w-full justify-end"):
            ui.button("Fermer", on_click=dialogue.delete).props("no-caps")
    dialogue.open()


async def ouvrir_liaison_wubook(
    hotel: ResumeHotelAdmin,
    actualiser: Callable[[], object],
) -> None:
    client = ui.context.client
    a_compte_adherent = bool(hotel.compte_wubook)

    try:
        donnees = await run_io(_preparer_ouverture, hotel.id, a_compte_adherent)
    except ErreurAdministration as erreur:
        if not client.is_deleted:
            with client:
                ui.notify(str(erreur), type="negative")
        return
    if donnees is None or client.is_deleted:
        return
    cle_admin_enregistree, raison_refus_adherent, proposition = donnees

    options = {
        LiaisonWubook.aucune.value: "Aucune liaison",
        LiaisonWubook.cle_api.value: "Clé API",
        LiaisonWubook.compte_adherent.value: "Compte adhérent",
    }
    valeur_initiale = (
        hotel.liaison_wubook.value if hotel.liaison_wubook.value in options else LiaisonWubook.aucune.value
    )
    etait_relie_avec_code = hotel.liaison_wubook != LiaisonWubook.aucune and bool(hotel.code_wubook)

    action_en_cours = False
    chargement_relier_en_cours = False
    liste_relier_chargee = False
    numero_chargement_relier = 0
    options_relier_map: dict[str, tuple[str, int]] = {}

    with client:
        with ui.dialog().props("persistent") as dialogue, ui.card().classes(_CARTE_DIALOGUE):
            ui.label(f"Liaison Channel Manager de {hotel.nom}").classes(
                "text-lg font-semibold [overflow-wrap:anywhere]"
            )
            selecteur = ui.radio(options, value=valeur_initiale).classes("w-full").mark("liaison-wubook")
            aide = ui.label().classes("text-sm text-ardoise [overflow-wrap:anywhere]").mark("aide-liaison-wubook")

            with (
                ui.row()
                .classes(
                    "w-full items-center gap-2 rounded bg-amber-50 border border-amber-300 "
                    "px-3 py-2 text-amber-900 flex-wrap"
                )
                .mark("avertissement-liaison-wubook") as bloc_avertissement
            ):
                ui.icon("warning", size="1.2rem").classes("shrink-0")
                ui.label(
                    "Les ventes en ligne continuent sur le Channel Manager, mais les réservations n'arriveront plus "
                    "ici et les disponibilités ne seront plus envoyées. Le code, la clé et les données sont conservés."
                ).classes("text-sm flex-1 min-w-[12rem]")

            zone_mdp_wubook: ui.label | None = None
            bouton_afficher_mdp: ui.button | None = None
            if a_compte_adherent:
                with ui.column().classes("w-full gap-2 rounded bg-slate-50 border border-slate-200 px-3 py-2"):
                    info_compte = (
                        f"Compte Channel Manager : {hotel.compte_wubook} · établissement {hotel.code_wubook}"
                        if hotel.code_wubook
                        else f"Compte Channel Manager : {hotel.compte_wubook}"
                    )
                    ui.label(info_compte).classes("text-sm font-medium [overflow-wrap:anywhere]")
                    with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                        bouton_afficher_mdp = (
                            ui.button("Afficher le mot de passe Channel Manager", icon="visibility")
                            .props("outline dense no-caps")
                            .mark("afficher-mdp-wubook")
                        )
                    zone_mdp_wubook = (
                        ui.label().classes("text-sm font-mono break-all text-slate-800").mark("valeur-mdp-wubook")
                    )
                    zone_mdp_wubook.set_visibility(False)

            mode_adherent: ui.toggle | None = None
            bloc_compte_adherent: ui.column | None = None
            bloc_creer: ui.column | None = None
            bloc_relier: ui.column | None = None
            bloc_doublon: ui.column | None = None
            label_doublon: ui.label | None = None
            bouton_confirmer_doublon: ui.button | None = None
            bloc_incertitude: ui.row | None = None
            label_incertitude: ui.label | None = None

            # Champs du formulaire de création.
            champ_nom: ui.input | None = None
            champ_adresse: ui.input | None = None
            champ_cp: ui.input | None = None
            champ_ville: ui.input | None = None
            champ_pays: ui.input | None = None
            champ_tel: ui.input | None = None
            champ_site: ui.input | None = None
            champ_email_contact: ui.input | None = None
            champ_email_resa: ui.input | None = None
            champ_fuseau: ui.input | None = None
            champ_prop_prenom: ui.input | None = None
            champ_prop_nom: ui.input | None = None
            champ_prop_tel: ui.input | None = None
            champ_prop_email: ui.input | None = None
            champ_prop_langue: ui.input | None = None
            champ_prop_devise: ui.input | None = None

            # Éléments de la liaison d'un compte existant.
            zone_attente_relier: ui.row | None = None
            label_erreur_relier: ui.label | None = None
            select_compte_existant: ui.select | None = None
            label_aucun_compte: ui.label | None = None
            zone_deja_relies: ui.column | None = None

            if not a_compte_adherent and proposition is not None:
                etab = proposition.etablissement
                prop = proposition.proprietaire
                with ui.column().classes("w-full gap-3") as bloc_compte_adherent:
                    mode_adherent = (
                        ui.toggle(
                            {
                                "creer": "Créer un nouveau compte",
                                "relier": "Relier un compte existant",
                            },
                            value="creer",
                        )
                        .props("no-caps")
                        .mark("mode-compte-adherent")
                    )

                    with (
                        ui.row()
                        .classes(
                            "w-full items-center gap-2 rounded bg-amber-50 border border-amber-300 "
                            "px-3 py-2 text-amber-900 flex-wrap"
                        )
                        .mark("alerte-creation-incertaine") as bloc_incertitude
                    ):
                        ui.icon("warning", size="1.2rem").classes("shrink-0")
                        label_incertitude = ui.label().classes("text-sm flex-1 min-w-[12rem] [overflow-wrap:anywhere]")
                    bloc_incertitude.set_visibility(False)

                    with ui.column().classes("w-full gap-3") as bloc_creer:
                        ui.label("Hôtel").classes("text-sm font-semibold")
                        champ_nom = (
                            ui.input("Nom de l'établissement", value=etab.nom).classes("w-full").mark("wubook-etab-nom")
                        )
                        champ_adresse = (
                            ui.input("Adresse", value=etab.adresse).classes("w-full").mark("wubook-etab-adresse")
                        )
                        with ui.element("div").classes("w-full grid grid-cols-1 sm:grid-cols-12 gap-2"):
                            champ_cp = (
                                ui.input("Code postal", value=etab.code_postal)
                                .classes("w-full min-w-0 sm:col-span-3")
                                .mark("wubook-etab-cp")
                            )
                            champ_ville = (
                                ui.input("Ville", value=etab.ville)
                                .classes("w-full min-w-0 sm:col-span-6")
                                .mark("wubook-etab-ville")
                            )
                            champ_pays = (
                                ui.input("Pays", value=etab.pays)
                                .props("maxlength=2")
                                .classes("w-full min-w-0 sm:col-span-3")
                                .mark("wubook-etab-pays")
                            )
                        with ui.element("div").classes("w-full grid grid-cols-1 sm:grid-cols-2 gap-2"):
                            champ_tel = (
                                ui.input("Téléphone", value=etab.telephone)
                                .classes("w-full min-w-0")
                                .mark("wubook-etab-tel")
                            )
                            champ_site = (
                                ui.input("Site web", value=etab.site).classes("w-full min-w-0").mark("wubook-etab-site")
                            )
                        with ui.element("div").classes("w-full grid grid-cols-1 sm:grid-cols-2 gap-2"):
                            champ_email_contact = (
                                ui.input("E-mail de contact", value=etab.email_contact)
                                .props("type=email")
                                .classes("w-full min-w-0")
                                .mark("wubook-etab-email-contact")
                            )
                            champ_email_resa = (
                                ui.input("E-mail de réservation", value=etab.email_reservation)
                                .props("type=email")
                                .classes("w-full min-w-0")
                                .mark("wubook-etab-email-resa")
                            )
                        champ_fuseau = (
                            ui.input("Fuseau horaire (optionnel)", value=etab.fuseau or "")
                            .classes("w-full")
                            .mark("wubook-etab-fuseau")
                        )

                        ui.separator()
                        ui.label("Propriétaire du compte").classes("text-sm font-semibold")
                        with ui.element("div").classes("w-full grid grid-cols-1 sm:grid-cols-2 gap-2"):
                            champ_prop_prenom = (
                                ui.input("Prénom", value=prop.prenom)
                                .classes("w-full min-w-0")
                                .mark("wubook-prop-prenom")
                            )
                            champ_prop_nom = (
                                ui.input("Nom", value=prop.nom).classes("w-full min-w-0").mark("wubook-prop-nom")
                            )
                        with ui.element("div").classes("w-full grid grid-cols-1 sm:grid-cols-2 gap-2"):
                            champ_prop_tel = (
                                ui.input("Téléphone du propriétaire", value=prop.telephone)
                                .classes("w-full min-w-0")
                                .mark("wubook-prop-tel")
                            )
                            champ_prop_email = (
                                ui.input("E-mail du propriétaire", value=prop.email)
                                .props("type=email")
                                .classes("w-full min-w-0")
                                .mark("wubook-prop-email")
                            )
                        with ui.element("div").classes("w-full grid grid-cols-2 sm:grid-cols-6 gap-2"):
                            champ_prop_langue = (
                                ui.input("Langue", value=prop.langue)
                                .props("maxlength=2")
                                .classes("w-full min-w-0 sm:col-span-2")
                                .mark("wubook-prop-langue")
                            )
                            champ_prop_devise = (
                                ui.input("Devise", value=prop.devise)
                                .props("maxlength=3")
                                .classes("w-full min-w-0 sm:col-span-2")
                                .mark("wubook-prop-devise")
                            )

                        ui.label("Un vrai compte Channel Manager sera créé.").classes(
                            "text-xs text-amber-800 font-medium"
                        )

                        with (
                            ui.column()
                            .classes(
                                "w-full gap-2 rounded bg-amber-50 border border-amber-300 px-3 py-2 text-amber-900"
                            )
                            .mark("alerte-doublon-wubook") as bloc_doublon
                        ):
                            label_doublon = ui.label().classes("text-sm [overflow-wrap:anywhere]")
                            with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                                ui.button(
                                    "Voir les comptes existants",
                                    on_click=lambda: _basculer_vers_relier(recharger=True),
                                ).props("outline dense no-caps").mark("voir-comptes-existants")
                                bouton_confirmer_doublon = (
                                    ui.button("Créer quand même")
                                    .props("dense no-caps")
                                    .mark("confirmer-doublon-wubook")
                                )
                        bloc_doublon.set_visibility(False)

                    with ui.column().classes("w-full gap-2") as bloc_relier:
                        with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                            ui.label("Comptes existants sous le compte administrateur").classes("text-sm font-medium")
                            ui.button(
                                "Actualiser la liste",
                                icon="refresh",
                                on_click=lambda: background_tasks.create(charger_comptes_existants()),
                            ).props("outline dense no-caps").mark("actualiser-comptes-wubook")
                        with ui.row().classes("items-center gap-2") as zone_attente_relier:
                            ui.spinner(size="sm")
                            ui.label("Chargement des comptes Channel Manager…").classes("text-sm text-ardoise")
                        zone_attente_relier.set_visibility(False)
                        label_erreur_relier = ui.label().classes("text-sm text-negative [overflow-wrap:anywhere]")
                        label_erreur_relier.set_visibility(False)
                        select_compte_existant = (
                            ui.select({}, label="Compte et établissement Channel Manager")
                            .classes("w-full")
                            .mark("compte-existant-wubook")
                        )
                        select_compte_existant.set_visibility(False)
                        label_aucun_compte = ui.label("Aucun compte disponible.").classes("text-sm text-ardoise")
                        label_aucun_compte.set_visibility(False)
                        zone_deja_relies = ui.column().classes("w-full gap-1")

            mot_de_passe = (
                ui.input("Votre mot de passe super-admin", password=True)
                .props("autocomplete=current-password")
                .classes("w-full")
                .mark("liaison-wubook-mdp")
            )

            with ui.row().classes("w-full justify-end gap-2 flex-wrap"):
                ui.button("Annuler", on_click=dialogue.delete).props("flat no-caps")
                bouton_valider = ui.button("Enregistrer").props("no-caps").mark("liaison-wubook-valider")

            def _afficher_comptes_disponibles(disponibles: ComptesDisponibles) -> None:
                if (
                    select_compte_existant is None
                    or label_aucun_compte is None
                    or zone_deja_relies is None
                    or select_compte_existant.is_deleted
                ):
                    return
                options_relier_map.clear()
                options_select: dict[str, str] = {}
                for etab in disponibles.libres:
                    cle = f"{etab.acode}:{etab.lcode}"
                    libelle = f"{etab.email} · compte {etab.acode} · établissement {etab.lcode}"
                    if etab.nom:
                        libelle = f"{libelle} · {etab.nom}"
                    options_relier_map[cle] = (etab.acode, etab.lcode)
                    options_select[cle] = libelle

                if options_select:
                    valeur_courante = select_compte_existant.value
                    nouvelle_valeur = valeur_courante if valeur_courante in options_select else None
                    select_compte_existant.set_options(options_select, value=nouvelle_valeur)
                    select_compte_existant.set_visibility(True)
                    label_aucun_compte.set_visibility(False)
                else:
                    select_compte_existant.set_options({}, value=None)
                    select_compte_existant.set_visibility(False)
                    label_aucun_compte.set_visibility(True)

                zone_deja_relies.clear()
                with zone_deja_relies:
                    for etab in disponibles.deja_relies:
                        ui.label(f"Déjà relié à {etab.hotel_relie} : établissement {etab.lcode}").classes(
                            "text-xs text-ardoise [overflow-wrap:anywhere]"
                        )

            async def charger_comptes_existants() -> None:
                nonlocal chargement_relier_en_cours, liste_relier_chargee, numero_chargement_relier
                if client.is_deleted or dialogue.is_deleted or zone_attente_relier is None:
                    return
                numero_chargement_relier += 1
                numero = numero_chargement_relier
                chargement_relier_en_cours = True
                with client:
                    if not dialogue.is_deleted:
                        zone_attente_relier.set_visibility(True)
                        if label_erreur_relier is not None and not label_erreur_relier.is_deleted:
                            label_erreur_relier.set_visibility(False)
                        maj_etat()
                try:
                    disponibles = await run_io(comptes_adherents_disponibles)
                except ErreurAdministration as erreur:
                    if numero != numero_chargement_relier:
                        return
                    chargement_relier_en_cours = False
                    if not client.is_deleted:
                        with client:
                            if not dialogue.is_deleted:
                                zone_attente_relier.set_visibility(False)
                                if label_erreur_relier is not None and not label_erreur_relier.is_deleted:
                                    label_erreur_relier.set_text(str(erreur))
                                    label_erreur_relier.set_visibility(True)
                                maj_etat()
                    return
                if numero != numero_chargement_relier:
                    return
                chargement_relier_en_cours = False
                liste_relier_chargee = True
                if not client.is_deleted:
                    with client:
                        if not dialogue.is_deleted:
                            zone_attente_relier.set_visibility(False)
                            if disponibles is not None:
                                _afficher_comptes_disponibles(disponibles)
                            maj_etat()

            def _basculer_vers_relier(*, recharger: bool = False) -> None:
                nonlocal liste_relier_chargee
                if mode_adherent is None or mode_adherent.is_deleted:
                    return
                if bloc_doublon is not None and not bloc_doublon.is_deleted:
                    bloc_doublon.set_visibility(False)
                deja_en_relier = mode_adherent.value == "relier"
                if recharger:
                    liste_relier_chargee = False
                mode_adherent.set_value("relier")
                if recharger and deja_en_relier:
                    background_tasks.create(charger_comptes_existants())

            def maj_etat() -> None:
                if dialogue.is_deleted:
                    return
                choix = str(selecteur.value or LiaisonWubook.aucune.value)
                bloc_avertissement.set_visibility(etait_relie_avec_code and choix == LiaisonWubook.aucune.value)

                if a_compte_adherent:
                    if choix == LiaisonWubook.cle_api.value:
                        aide.set_text(_MESSAGE_REFUS_CLE_API)
                        aide.set_visibility(True)
                        bouton_valider.set_text("Enregistrer")
                        bouton_valider.disable()
                    else:
                        aide.set_text(_AIDES_LIAISON_WUBOOK.get(choix, ""))
                        aide.set_visibility(True)
                        bouton_valider.set_text("Enregistrer")
                        bouton_valider.set_enabled(not action_en_cours)
                    return

                if choix != LiaisonWubook.compte_adherent.value:
                    aide.set_text(_AIDES_LIAISON_WUBOOK.get(choix, ""))
                    aide.set_visibility(True)
                    if bloc_compte_adherent is not None:
                        bloc_compte_adherent.set_visibility(False)
                    bouton_valider.set_text("Enregistrer")
                    bouton_valider.set_enabled(not action_en_cours)
                    return

                if raison_refus_adherent is not None:
                    aide.set_text(raison_refus_adherent)
                    aide.set_visibility(True)
                    if bloc_compte_adherent is not None:
                        bloc_compte_adherent.set_visibility(False)
                    bouton_valider.set_text("Enregistrer")
                    bouton_valider.disable()
                    return

                if not cle_admin_enregistree:
                    aide.set_text(_MESSAGE_CLE_ADMIN_ABSENTE)
                    aide.set_visibility(True)
                    if bloc_compte_adherent is not None:
                        bloc_compte_adherent.set_visibility(False)
                    bouton_valider.set_text("Enregistrer")
                    bouton_valider.disable()
                    return

                aide.set_text("")
                aide.set_visibility(False)
                if bloc_compte_adherent is not None:
                    bloc_compte_adherent.set_visibility(True)
                mode = str(mode_adherent.value or "creer") if mode_adherent is not None else "creer"
                if bloc_creer is not None:
                    bloc_creer.set_visibility(mode == "creer")
                if bloc_relier is not None:
                    bloc_relier.set_visibility(mode == "relier")
                if mode == "creer":
                    bouton_valider.set_text("Créer le compte")
                    bouton_valider.set_enabled(not action_en_cours)
                else:
                    bouton_valider.set_text("Relier ce compte")
                    a_selection = bool(
                        select_compte_existant is not None
                        and select_compte_existant.value
                        and str(select_compte_existant.value) in options_relier_map
                    )
                    bouton_valider.set_enabled(not action_en_cours and not chargement_relier_en_cours and a_selection)

            def sur_changement_mode() -> None:
                maj_etat()
                if (
                    str(selecteur.value or "") == LiaisonWubook.compte_adherent.value
                    and mode_adherent is not None
                    and mode_adherent.value == "relier"
                    and not liste_relier_chargee
                    and not chargement_relier_en_cours
                ):
                    background_tasks.create(charger_comptes_existants())

            selecteur.on_value_change(lambda _: sur_changement_mode())
            if mode_adherent is not None:
                mode_adherent.on_value_change(lambda _: sur_changement_mode())
            if select_compte_existant is not None:
                select_compte_existant.on_value_change(lambda _: maj_etat())

            async def afficher_mdp_wubook() -> None:
                if bouton_afficher_mdp is None or zone_mdp_wubook is None or action_en_cours:
                    return
                bouton_afficher_mdp.disable()
                bouton_afficher_mdp.props("loading")
                try:
                    mdp = await run_io(
                        lire_mot_de_passe_wubook,
                        hotel.id,
                        mot_de_passe_super_admin=mot_de_passe.value or "",
                    )
                except ErreurAdministration as erreur:
                    if not client.is_deleted:
                        with client:
                            if not mot_de_passe.is_deleted:
                                mot_de_passe.value = ""
                            ui.notify(str(erreur), type="negative")
                    return
                finally:
                    if not client.is_deleted and not bouton_afficher_mdp.is_deleted:
                        with client:
                            bouton_afficher_mdp.props(remove="loading")
                            bouton_afficher_mdp.enable()
                if not client.is_deleted and not dialogue.is_deleted and not zone_mdp_wubook.is_deleted:
                    with client:
                        if mdp is None:
                            zone_mdp_wubook.set_text("Mot de passe non connu de Ma Réceptionniste.")
                        else:
                            zone_mdp_wubook.set_text(f"Mot de passe Channel Manager : {mdp}")
                        zone_mdp_wubook.set_visibility(True)

            if bouton_afficher_mdp is not None:
                bouton_afficher_mdp.on_click(afficher_mdp_wubook)

            def _construire_demande() -> DemandeCompteWubook:
                assert champ_nom is not None
                assert champ_adresse is not None
                assert champ_cp is not None
                assert champ_ville is not None
                assert champ_pays is not None
                assert champ_tel is not None
                assert champ_site is not None
                assert champ_email_contact is not None
                assert champ_email_resa is not None
                assert champ_fuseau is not None
                assert champ_prop_prenom is not None
                assert champ_prop_nom is not None
                assert champ_prop_tel is not None
                assert champ_prop_email is not None
                assert champ_prop_langue is not None
                assert champ_prop_devise is not None
                return DemandeCompteWubook(
                    etablissement=EtablissementACreer(
                        nom=champ_nom.value or "",
                        adresse=champ_adresse.value or "",
                        code_postal=champ_cp.value or "",
                        ville=champ_ville.value or "",
                        pays=champ_pays.value or "",
                        telephone=champ_tel.value or "",
                        site=champ_site.value or "",
                        email_contact=champ_email_contact.value or "",
                        email_reservation=champ_email_resa.value or "",
                        fuseau=(champ_fuseau.value or "").strip() or None,
                    ),
                    proprietaire=ProprietaireACreer(
                        prenom=champ_prop_prenom.value or "",
                        nom=champ_prop_nom.value or "",
                        telephone=champ_prop_tel.value or "",
                        email=champ_prop_email.value or "",
                        langue=champ_prop_langue.value or "",
                        devise=champ_prop_devise.value or "",
                    ),
                )

            async def lancer_creation(*, confirmer_doublon: bool = False) -> None:
                nonlocal action_en_cours
                if action_en_cours:
                    return
                action_en_cours = True
                if not confirmer_doublon and bloc_doublon is not None and not bloc_doublon.is_deleted:
                    bloc_doublon.set_visibility(False)
                if not bouton_valider.is_deleted:
                    bouton_valider.disable()
                    bouton_valider.props("loading")
                if bouton_confirmer_doublon is not None and not bouton_confirmer_doublon.is_deleted:
                    bouton_confirmer_doublon.disable()
                demande = _construire_demande()
                mdp_admin = mot_de_passe.value or ""
                try:
                    cree = await run_io(
                        creer_compte_adherent,
                        hotel.id,
                        demande,
                        confirmer_doublon=confirmer_doublon,
                        mot_de_passe_super_admin=mdp_admin,
                    )
                except CompteWubookSimilaire as erreur:
                    if not client.is_deleted:
                        with client:
                            if (
                                not dialogue.is_deleted
                                and bloc_doublon is not None
                                and label_doublon is not None
                                and not bloc_doublon.is_deleted
                            ):
                                label_doublon.set_text(str(erreur))
                                bloc_doublon.set_visibility(True)
                            else:
                                ui.notify(str(erreur), type="warning")
                    return
                except CreationIncertaine as erreur:
                    if not client.is_deleted:
                        with client:
                            if (
                                not dialogue.is_deleted
                                and bloc_incertitude is not None
                                and label_incertitude is not None
                                and not bloc_incertitude.is_deleted
                            ):
                                label_incertitude.set_text(str(erreur))
                                bloc_incertitude.set_visibility(True)
                                _basculer_vers_relier(recharger=True)
                            else:
                                ui.notify(str(erreur), type="warning")
                    return
                except ErreurAdministration as erreur:
                    if not client.is_deleted:
                        with client:
                            if not mot_de_passe.is_deleted and "mot de passe" in str(erreur).casefold():
                                mot_de_passe.value = ""
                            ui.notify(str(erreur), type="negative")
                    return
                finally:
                    action_en_cours = False
                    if not client.is_deleted:
                        with client:
                            if not bouton_valider.is_deleted:
                                bouton_valider.props(remove="loading")
                            if bouton_confirmer_doublon is not None and not bouton_confirmer_doublon.is_deleted:
                                bouton_confirmer_doublon.enable()
                            if not dialogue.is_deleted:
                                maj_etat()

                if cree is None or client.is_deleted:
                    return
                with client:
                    res = actualiser()
                    if hasattr(res, "__await__"):
                        await res
                    if not dialogue.is_deleted:
                        dialogue.delete()
                    if not client.is_deleted:
                        ui.notify("Compte adhérent Channel Manager créé.", type="positive")
                        _afficher_compte_wubook_cree(hotel.nom, cree)

            if bouton_confirmer_doublon is not None:
                bouton_confirmer_doublon.on_click(lambda: lancer_creation(confirmer_doublon=True))

            async def lancer_liaison_existante() -> None:
                nonlocal action_en_cours
                if action_en_cours or select_compte_existant is None:
                    return
                cle = str(select_compte_existant.value or "")
                cible = options_relier_map.get(cle)
                if cible is None:
                    if not client.is_deleted:
                        with client:
                            ui.notify("Choisissez un compte Channel Manager à relier.", type="warning")
                    return
                acode, lcode = cible
                action_en_cours = True
                if not bouton_valider.is_deleted:
                    bouton_valider.disable()
                    bouton_valider.props("loading")
                try:
                    await run_io(
                        relier_compte_adherent,
                        hotel.id,
                        acode,
                        lcode,
                        mot_de_passe_super_admin=mot_de_passe.value or "",
                    )
                except ErreurAdministration as erreur:
                    if not client.is_deleted:
                        with client:
                            if not mot_de_passe.is_deleted and "mot de passe" in str(erreur).casefold():
                                mot_de_passe.value = ""
                            ui.notify(str(erreur), type="negative")
                    return
                finally:
                    action_en_cours = False
                    if not client.is_deleted:
                        with client:
                            if not bouton_valider.is_deleted:
                                bouton_valider.props(remove="loading")
                            if not dialogue.is_deleted:
                                maj_etat()

                if client.is_deleted:
                    return
                with client:
                    res = actualiser()
                    if hasattr(res, "__await__"):
                        await res
                    if not dialogue.is_deleted:
                        dialogue.delete()
                    if not client.is_deleted:
                        ui.notify("Compte adhérent Channel Manager relié.", type="positive")

            async def valider() -> None:
                nonlocal action_en_cours
                if action_en_cours or dialogue.is_deleted or not bouton_valider.enabled:
                    return
                choix = str(selecteur.value or LiaisonWubook.aucune.value)
                if not a_compte_adherent and choix == LiaisonWubook.compte_adherent.value:
                    mode = str(mode_adherent.value or "creer") if mode_adherent is not None else "creer"
                    if mode == "creer":
                        await lancer_creation(confirmer_doublon=False)
                    else:
                        await lancer_liaison_existante()
                    return

                action_en_cours = True
                if not bouton_valider.is_deleted:
                    bouton_valider.disable()
                    bouton_valider.props("loading")
                try:
                    await run_io(
                        definir_liaison_wubook,
                        hotel.id,
                        LiaisonWubook(choix),
                        mot_de_passe_super_admin=mot_de_passe.value or "",
                    )
                except ErreurAdministration as erreur:
                    if not client.is_deleted:
                        with client:
                            if not mot_de_passe.is_deleted:
                                mot_de_passe.value = ""
                            ui.notify(str(erreur), type="negative")
                    return
                finally:
                    action_en_cours = False
                    if not client.is_deleted:
                        with client:
                            if not bouton_valider.is_deleted:
                                bouton_valider.props(remove="loading")
                            if not dialogue.is_deleted:
                                maj_etat()

                if client.is_deleted:
                    return
                with client:
                    res = actualiser()
                    if hasattr(res, "__await__"):
                        await res
                    if not dialogue.is_deleted:
                        dialogue.delete()
                    if not client.is_deleted:
                        ui.notify("Liaison Channel Manager mise à jour", type="positive")

            bouton_valider.on_click(valider)
            mot_de_passe.on("keydown.enter", valider)
            maj_etat()
        dialogue.open()
