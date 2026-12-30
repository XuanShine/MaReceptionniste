from collections.abc import Callable
from datetime import date, timedelta

from nicegui import background_tasks, ui

from ma_receptionniste.disponibilites import disponibilites_par_type, matrice_disponibilites
from ma_receptionniste.disponibilites_wubook import (
    ApercuUploadDisponibilites,
    EtatSyncDisponibilites,
    UploadWubookImpossible,
    envoyer_disponibilites_wubook,
    etat_sync_disponibilites,
    executer_sync_auto_en_attente,
    periode_envoi_complet,
    preparer_upload_disponibilites_wubook,
)
from ma_receptionniste.models import LiaisonWubook
from ma_receptionniste.pages.layout import CHEMIN_RESERVATIONS_INTERNET, page
from ma_receptionniste.pages.theme import date_heure
from ma_receptionniste.tenant import run_io
from ma_receptionniste.wubook import liaison_wubook_hotel

_COLONNES_APERCU = [
    {"name": "libelle", "label": "Type de chambre", "field": "libelle", "align": "left"},
    {"name": "modifiees", "label": "Nuits", "field": "modifiees", "align": "right"},
    {"name": "hausses", "label": "Hausses (+)", "field": "hausses", "align": "right"},
    {"name": "baisses", "label": "Baisses (-)", "field": "baisses", "align": "right"},
    {"name": "exemples", "label": "Aperçu (Channel Manager → Local)", "field": "exemples", "align": "left"},
]

_ENTETE_APERCU = """
<q-tr :props="props" class="table-resp-desktop">
  <q-th v-for="col in props.cols" :key="col.name" :props="props">{{ col.label }}</q-th>
</q-tr>
<tr class="table-resp-mobile table-resp-mobile-entete">
  <th class="text-left table-resp-th-fin">
    <div class="flex items-center justify-between gap-2">
      <span>Type de chambre</span>
      <span>Nuits · Variations</span>
    </div>
  </th>
</tr>
"""

_CORPS_APERCU = """
<q-tr :props="props" class="table-resp-desktop">
  <q-td key="libelle" :props="props">{{ props.row.libelle }}</q-td>
  <q-td key="modifiees" :props="props">{{ props.row.modifiees }}</q-td>
  <q-td key="hausses" :props="props">{{ props.row.hausses }}</q-td>
  <q-td key="baisses" :props="props">{{ props.row.baisses }}</q-td>
  <q-td key="exemples" :props="props">
    <div class="leading-snug" style="overflow-wrap: anywhere">{{ props.row.exemples }}</div>
  </q-td>
</q-tr>
<q-tr :props="props" class="table-resp-mobile">
  <td class="text-left align-top table-resp-td-infos">
    <div class="flex flex-col gap-1 min-w-0">
      <div class="flex flex-wrap items-baseline justify-between gap-x-2 gap-y-0.5">
        <span class="font-medium text-slate-900">{{ props.row.libelle }}</span>
        <span class="text-xs text-slate-700 tabular-nums whitespace-nowrap">
          {{ props.row.modifiees }} n. ({{ props.row.hausses }} / {{ props.row.baisses }})
        </span>
      </div>
      <div v-if="props.row.exemples" class="text-xs text-ardoise leading-snug" style="overflow-wrap: anywhere">
        {{ props.row.exemples }}
      </div>
    </div>
  </td>
</q-tr>
"""


def _charger_disponibilites(debut: date, fin: date) -> dict:
    return disponibilites_par_type(matrice_disponibilites(debut, fin))


def _texte_dernier_envoi(etat: EtatSyncDisponibilites) -> str:
    if etat.dernier_envoi_le is None or etat.dernier_resultat is None:
        return "Aucun envoi Channel Manager effectué"
    res = etat.dernier_resultat
    if res.nb_nuits_modifiees == 0:
        detail = "déjà à jour"
    else:
        nuits = f"{res.nb_nuits_modifiees} nuit{'s' if res.nb_nuits_modifiees > 1 else ''}"
        types = f"{res.nb_types_modifies} type{'s' if res.nb_types_modifies > 1 else ''}"
        detail = f"{nuits} sur {types}"
    return f"Dernier envoi Channel Manager : {date_heure(etat.dernier_envoi_le)} ({detail})"


def _texte_file_auto(etat: EtatSyncDisponibilites) -> str:
    if etat.nb_jours_en_attente <= 0:
        return ""
    jours = f"{etat.nb_jours_en_attente} jour{'s' if etat.nb_jours_en_attente > 1 else ''}"
    if etat.prochain_envoi_le is not None:
        return f"Synchro auto : {jours} en attente (prévue le {date_heure(etat.prochain_envoi_le)})"
    return f"Synchro auto : {jours} en attente"


def _formater_exemples(exemples) -> str:
    return ", ".join(
        f"{item.jour:%d/%m} ({'—' if item.distant < 0 else item.distant} → {item.local})" for item in exemples
    )


@ui.page("/disponibilites")
def disponibilites() -> None:
    aujourd_hui = date.today()
    wubook_actif = liaison_wubook_hotel() != LiaisonWubook.aucune
    apercu_courant: dict[str, ApercuUploadDisponibilites | None] = {"valeur": None}

    def lire_periode() -> tuple[date, date] | None:
        try:
            debut = date.fromisoformat(date_debut.value or "")
            fin = date.fromisoformat(date_fin.value or "")
        except ValueError:
            ui.notify("Renseignez deux dates valides", type="warning")
            return None
        if fin <= debut:
            ui.notify("La date de fin doit être après la date de début", type="warning")
            return None
        return debut, fin

    def rafraichir_etat_wubook() -> None:
        etat = etat_sync_disponibilites()
        if not etat.upload_autorise:
            bouton_wubook.disable()
            bouton_envoi_complet.disable()
            libelle_mode_instance.set_text(
                f"Instance « {etat.environnement} » — envoi Channel Manager désactivé (APP_ENV=prod requis dans .env)"
            )
            libelle_mode_instance.set_visibility(True)
            libelle_dernier_envoi.set_visibility(False)
            ligne_file_auto.set_visibility(False)
            libelle_erreur_sync.set_visibility(False)
            libelle_ota_reportees.set_visibility(False)
            return

        bouton_wubook.enable()
        bouton_envoi_complet.enable()
        libelle_mode_instance.set_visibility(False)
        libelle_dernier_envoi.set_text(_texte_dernier_envoi(etat))
        libelle_dernier_envoi.set_visibility(True)
        texte_file = _texte_file_auto(etat)
        libelle_file_auto.set_text(texte_file)
        ligne_file_auto.set_visibility(bool(texte_file))
        if etat.derniere_erreur:
            libelle_erreur_sync.set_text(f"Dernière erreur auto : {etat.derniere_erreur}")
            libelle_erreur_sync.set_visibility(True)
        else:
            libelle_erreur_sync.set_text("")
            libelle_erreur_sync.set_visibility(False)
        if etat.dates_reportees_ota:
            nb = len(etat.dates_reportees_ota)
            libelle_ota_reportees.set_text(
                f"{nb} nuit{'s' if nb > 1 else ''} non augmentée{'s' if nb > 1 else ''} automatiquement "
                "(réservation Internet en attente)."
            )
            libelle_ota_reportees.set_visibility(True)
        else:
            libelle_ota_reportees.set_text("")
            libelle_ota_reportees.set_visibility(False)

    async def afficher() -> None:
        if not bouton.enabled:
            return
        periode = lire_periode()
        if periode is None:
            return
        debut, fin = periode

        bouton.disable()
        chargement.set_visibility(True)
        try:
            resultat = await run_io(_charger_disponibilites, debut, fin)
            if resultat is None:
                return
            tableau.columns = [
                {"name": "date", "label": "Date", "field": "date", "align": "left"},
                *[
                    {
                        "name": f"type_{type_['id']}",
                        "label": type_["libelle"],
                        "field": f"type_{type_['id']}",
                        "align": "center",
                    }
                    for type_ in resultat["types"]
                ],
            ]
            tableau.rows = [
                {
                    "id": jour.isoformat(),
                    "date": jour.strftime("%d/%m/%Y"),
                    **{
                        f"type_{type_['id']}": valeurs[index]
                        for type_, valeurs in zip(resultat["types"], resultat["valeurs"], strict=True)
                    },
                }
                for index, jour in enumerate(resultat["dates"])
            ]
            tableau.update()
            tableau.set_visibility(bool(resultat["types"]))
            vide.set_visibility(not resultat["types"])
            resume.set_text(f"Du {debut:%d/%m/%Y} au {fin:%d/%m/%Y} (fin exclue) · {len(resultat['dates'])} nuits")
        finally:
            chargement.set_visibility(False)
            bouton.enable()

    def remplir_dialogue_apercu(apercu: ApercuUploadDisponibilites) -> None:
        contenu_dialogue.clear()
        with contenu_dialogue:
            ui.label(
                f"Période effective : du {apercu.debut:%d/%m/%Y} au {apercu.fin:%d/%m/%Y} (fin exclue) · "
                f"{apercu.nb_ecarts} nuit{'s' if apercu.nb_ecarts > 1 else ''} à mettre à jour "
                f"sur {apercu.nb_types_modifies} type{'s' if apercu.nb_types_modifies > 1 else ''} "
                f"(+{apercu.nb_hausses} hausse{'s' if apercu.nb_hausses > 1 else ''}, "
                f"-{apercu.nb_baisses} baisse{'s' if apercu.nb_baisses > 1 else ''})."
            ).classes("text-sm")
            if apercu.jours_passes_ignores > 0:
                ui.label(
                    f"{apercu.jours_passes_ignores} nuit{'s' if apercu.jours_passes_ignores > 1 else ''} "
                    "antérieure(s) à la veille ignorée(s)."
                ).classes("text-xs text-ardoise")

            if apercu.reservations_internet_en_attente > 0:
                nb_res = apercu.reservations_internet_en_attente
                with ui.row().classes(
                    "w-full items-center gap-2 rounded bg-amber-50 border border-amber-300 "
                    "px-3 py-2 text-amber-900 flex-wrap"
                ):
                    ui.icon("warning", size="1.2rem").classes("shrink-0")
                    ui.label(
                        f"{nb_res} réservation{'s' if nb_res > 1 else ''} Internet en attente sur cette période : "
                        "traitez-les d'abord pour éviter une surréservation."
                    ).classes("text-sm flex-1 min-w-[12rem]")
                    ui.link("Voir", CHEMIN_RESERVATIONS_INTERNET).classes("text-sm font-semibold underline")
            elif apercu.cache_internet_absent:
                with ui.row().classes(
                    "w-full items-center gap-2 rounded bg-amber-50 border border-amber-300 "
                    "px-3 py-2 text-amber-900 flex-wrap"
                ):
                    ui.icon("info", size="1.2rem").classes("shrink-0")
                    ui.label(
                        "Les réservations Internet n'ont pas encore été téléchargées dans cette session : "
                        "vérifiez-les avant l'envoi."
                    ).classes("text-sm flex-1 min-w-[12rem]")
                    ui.link("Ouvrir", CHEMIN_RESERVATIONS_INTERNET).classes("text-sm font-semibold underline")

            with ui.element("div").classes("w-full max-w-full min-w-0 apercu-wubook-carte"):
                tableau_apercu = (
                    ui.table(
                        columns=_COLONNES_APERCU,
                        rows=[
                            {
                                "id": resume_type.wubook_id,
                                "libelle": resume_type.libelle,
                                "modifiees": resume_type.modifiees,
                                "hausses": f"+{resume_type.hausses}" if resume_type.hausses else "0",
                                "baisses": f"-{resume_type.baisses}" if resume_type.baisses else "0",
                                "exemples": _formater_exemples(resume_type.exemples),
                            }
                            for resume_type in apercu.resumes_types
                        ],
                        row_key="id",
                        pagination=0,
                    )
                    .props("flat bordered dense hide-bottom wrap-cells")
                    .classes("w-full max-w-full max-h-64 overflow-auto tableau-responsive tableau-apercu-wubook")
                )
                tableau_apercu.add_slot("header", _ENTETE_APERCU)
                tableau_apercu.add_slot("body", _CORPS_APERCU)

            if apercu.types_sans_wubook_id:
                ui.label(
                    f"Types locaux sans identifiant Channel Manager (ignorés) : "
                    f"{', '.join(apercu.types_sans_wubook_id)}."
                ).classes("text-xs text-ardoise")
            if apercu.types_absents_wubook:
                ui.label(
                    f"Types absents du Channel Manager (ignorés) : {', '.join(apercu.types_absents_wubook)}."
                ).classes("text-xs text-ardoise")

    async def presenter_apercu(
        calculer: Callable[[], ApercuUploadDisponibilites],
        message_a_jour: str,
    ) -> None:
        bouton_wubook.disable()
        bouton_envoi_complet.disable()
        chargement.set_visibility(True)
        try:
            apercu = await run_io(calculer)
        except UploadWubookImpossible as erreur:
            ui.notify(str(erreur), type="negative")
            return
        finally:
            chargement.set_visibility(False)
            bouton_wubook.enable()
            bouton_envoi_complet.enable()

        if apercu is None:
            return
        if apercu.nb_types_compares == 0:
            ui.notify("Aucun type de chambre lié au Channel Manager sur cette période", type="warning")
            return
        if apercu.nb_ecarts == 0:
            ui.notify(message_a_jour, type="positive")
            return

        apercu_courant["valeur"] = apercu
        remplir_dialogue_apercu(apercu)
        dialogue_upload.open()

    async def preparer_envoi_wubook() -> None:
        if not bouton_wubook.enabled:
            return
        periode = lire_periode()
        if periode is None:
            return
        debut, fin = periode
        # Inclut automatiquement la nuit précédente lorsque la période démarre aujourd'hui.
        debut_envoi = debut - timedelta(days=1) if debut == date.today() else debut
        await presenter_apercu(
            lambda: preparer_upload_disponibilites_wubook(debut_envoi, fin),
            "Les disponibilités Channel Manager sont déjà à jour sur cette période",
        )

    async def preparer_envoi_complet() -> None:
        if not bouton_envoi_complet.enabled:
            return
        await presenter_apercu(
            lambda: preparer_upload_disponibilites_wubook(*periode_envoi_complet()),
            "Toutes les disponibilités sont déjà à jour sur le Channel Manager.",
        )

    async def confirmer_envoi_wubook() -> None:
        apercu = apercu_courant["valeur"]
        if apercu is None or not bouton_confirmer_upload.enabled:
            return
        bouton_confirmer_upload.disable()
        bouton_confirmer_upload.props("loading")
        try:
            resultat = await run_io(envoyer_disponibilites_wubook, apercu)
        except UploadWubookImpossible as erreur:
            ui.notify(str(erreur), type="negative")
            return
        finally:
            bouton_confirmer_upload.props(remove="loading")
            bouton_confirmer_upload.enable()

        dialogue_upload.close()
        apercu_courant["valeur"] = None
        rafraichir_etat_wubook()
        if resultat is not None:
            ui.notify(
                f"{resultat.nb_nuits_modifiees} nuit{'s' if resultat.nb_nuits_modifiees > 1 else ''} "
                f"envoyée{'s' if resultat.nb_nuits_modifiees > 1 else ''} sur le Channel Manager "
                f"({resultat.nb_types_modifies} type{'s' if resultat.nb_types_modifies > 1 else ''})",
                type="positive",
            )

    async def synchroniser_auto_maintenant() -> None:
        if not bouton_sync_maintenant.enabled:
            return
        bouton_sync_maintenant.disable()
        try:
            resultats = await run_io(executer_sync_auto_en_attente, forcer=True)
        finally:
            bouton_sync_maintenant.enable()
            rafraichir_etat_wubook()
        etat = etat_sync_disponibilites()
        if etat.derniere_erreur:
            ui.notify(etat.derniere_erreur, type="negative")
            return
        total_nuits = sum(item.nb_nuits_modifiees for item in resultats)
        if total_nuits == 0:
            ui.notify(
                "Synchronisation automatique terminée : le Channel Manager était déjà à jour",
                type="positive",
            )
        else:
            pluriel = "s" if total_nuits > 1 else ""
            ui.notify(
                f"Synchronisation automatique terminée : {total_nuits} nuit{pluriel} mise{pluriel} à jour",
                type="positive",
            )

    with page("/disponibilites", "Disponibilités", responsive=True):
        if wubook_actif:
            with ui.dialog().props("persistent").mark("dialogue-upload-wubook") as dialogue_upload:
                with ui.card().classes("w-full max-w-3xl gap-3 p-4 sm:p-5"):
                    ui.label("Envoyer les disponibilités sur le Channel Manager ?").classes("text-lg font-semibold")
                    contenu_dialogue = ui.column().classes("w-full gap-2 min-w-0")
                    with ui.row().classes("w-full justify-end gap-2 flex-wrap"):
                        ui.button("Annuler", on_click=dialogue_upload.close).props("flat")
                        bouton_confirmer_upload = ui.button(
                            "Confirmer l'envoi",
                            icon="cloud_upload",
                            on_click=confirmer_envoi_wubook,
                        ).mark("confirmer-upload-wubook")

        with ui.column().classes("w-full gap-4 min-w-0 disponibilites-conteneur"):
            with ui.card().props("flat bordered").classes(
                "w-full max-w-full min-w-0 rounded-lg px-3 sm:px-4 py-3 gap-3"
            ):
                with ui.element("div").classes("w-full disponibilites-barre"):
                    with ui.element("div").classes("disponibilites-dates"):
                        date_debut = (
                            ui.input("Date de début", value=aujourd_hui.isoformat())
                            .props("type=date")
                            .classes("w-full min-w-0")
                            .mark("disponibilites-debut")
                        )
                        date_fin = (
                            ui.input("Date de fin (exclue)", value=(aujourd_hui + timedelta(days=365)).isoformat())
                            .props("type=date")
                            .classes("w-full min-w-0")
                            .mark("disponibilites-fin")
                        )
                    with ui.element("div").classes("disponibilites-actions"):
                        bouton = ui.button("Afficher", icon="search", on_click=afficher)
                        chargement = ui.spinner(size="sm")
                        chargement.set_visibility(False)
                        if wubook_actif:
                            bouton_wubook = (
                                ui.button(
                                    "Envoyer sur le Channel Manager",
                                    icon="cloud_upload",
                                    on_click=preparer_envoi_wubook,
                                )
                                .classes("disponibilites-bouton-wubook")
                                .mark("envoyer-wubook")
                            )
                            with (
                                ui.button(
                                    "Envoi complet",
                                    icon="sync",
                                    on_click=preparer_envoi_complet,
                                )
                                .props("outline")
                                .mark("envoi-complet-wubook")
                            ) as bouton_envoi_complet:
                                ui.tooltip(
                                    "Compare toutes les disponibilités avec le Channel Manager, "
                                    "sans tenir compte des dates choisies ici, et envoie toutes les différences. "
                                    "À utiliser quand la liaison a été coupée puis rétablie : les changements faits "
                                    "pendant la coupure ne partent pas tout seuls. "
                                    "Un récapitulatif s'affiche avant l'envoi."
                                ).classes("max-w-xs text-sm")
                ui.label("Nombre de chambres disponibles par type et par nuit.").classes("text-sm text-ardoise")
                if wubook_actif:
                    with ui.row().classes("w-full items-center gap-3 flex-wrap"):
                        libelle_mode_instance = (
                            ui.label()
                            .classes("text-xs text-amber-800 font-medium [overflow-wrap:anywhere]")
                            .mark("wubook-mode-instance")
                        )
                        libelle_dernier_envoi = (
                            ui.label()
                            .classes("text-xs text-ardoise [overflow-wrap:anywhere]")
                            .mark("wubook-dernier-envoi")
                        )
                        with ui.row().classes("items-center gap-2 flex-wrap") as ligne_file_auto:
                            libelle_file_auto = (
                                ui.label()
                                .classes("text-xs text-primary font-medium [overflow-wrap:anywhere]")
                                .mark("wubook-file-auto")
                            )
                            bouton_sync_maintenant = (
                                ui.button("Synchroniser maintenant", on_click=synchroniser_auto_maintenant)
                                .props("flat dense size=sm color=primary")
                                .mark("wubook-sync-maintenant")
                            )
                        libelle_ota_reportees = (
                            ui.label()
                            .classes("text-xs text-amber-800 font-medium [overflow-wrap:anywhere]")
                            .mark("wubook-ota-reportees")
                        )
                        libelle_erreur_sync = (
                            ui.label()
                            .classes("text-xs text-negative [overflow-wrap:anywhere]")
                            .mark("wubook-derniere-erreur")
                        )
                    rafraichir_etat_wubook()

            resume = ui.label().classes("text-sm text-ardoise").mark("disponibilites-periode")
            vide = ui.label("Aucun type de chambre configuré.").classes("text-sm text-ardoise")
            vide.set_visibility(False)
            tableau = (
                ui.table(columns=[], rows=[], row_key="id", pagination=0)
                .props("flat bordered dense hide-bottom")
                .classes("w-full max-w-full max-h-[65vh] overflow-auto tableau-disponibilites")
                .mark("tableau-disponibilites")
            )
            tableau.set_visibility(False)
        background_tasks.create(afficher(), context=ui.context.client)
