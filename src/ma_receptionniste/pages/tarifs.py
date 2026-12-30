"""Page « Tarifs » : prix par jour et par chambre, un onglet par plan tarifaire, synchronisés avec WuBook."""

import asyncio
import logging
from collections import Counter
from dataclasses import dataclass, replace
from datetime import date, timedelta

from nicegui import background_tasks, events, ui

from ma_receptionniste.db import get_session
from ma_receptionniste.facturation import aujourd_hui_hotel
from ma_receptionniste.models import LiaisonWubook, TypePlanTarifaire
from ma_receptionniste.pages.composants.dialogues_tarifs import (
    ouvrir_modification_plan,
    ouvrir_nouveau_plan,
    ouvrir_prix_plan_virtuel,
    ouvrir_saisie_groupee,
    ouvrir_suppression_plan,
    ouvrir_variations,
)
from ma_receptionniste.pages.composants.grille_tarifs import CLASSES_ORIGINE, TableauTarifs, ligne_grille
from ma_receptionniste.pages.composants.synchro_tarifs import (
    TITRES_ORIGINE,
    ouvrir_synchronisation,
    resumer_comparaison,
)
from ma_receptionniste.pages.layout import CHEMIN_INFORMATIONS_HOTEL, CHEMIN_TARIFS, badge, etat_vide, page
from ma_receptionniste.pages.theme import date_courte, date_heure
from ma_receptionniste.tarifs import (
    GrilleTarifs,
    PlanAffiche,
    StatutPlan,
    TarifInvalide,
    charger_grille,
    lister_plans,
    modifier_prix,
    periode_tarifs,
    proposer_prix_source,
    restaurer_plan,
)
from ma_receptionniste.tarifs_wubook import (
    Comparaison,
    ResultatLecture,
    SynchronisationImpossible,
    comparer,
    lire_wubook,
    verification_necessaire,
)
from ma_receptionniste.tenant import run_io
from ma_receptionniste.wubook import liaison_wubook_hotel, lire_config_wubook_hotel

_LOGGER = logging.getLogger(__name__)

_DUREES = {31: "1 mois", 92: "3 mois", 183: "6 mois", 366: "1 an", 731: "2 ans"}
_BADGES_STATUT = {
    StatutPlan.a_creer: ("À créer sur le Channel Manager", "accent"),
    StatutPlan.modifie: ("Modifié", "accent"),
    StatutPlan.a_supprimer: ("À supprimer du Channel Manager", "negative"),
    StatutPlan.absent: ("Supprimé sur le Channel Manager", "negative"),
}


@dataclass(frozen=True, slots=True)
class _Ecran:
    liaison: LiaisonWubook
    relie: bool
    plans: list[PlanAffiche]
    plan: PlanAffiche | None
    grille: GrilleTarifs | None
    periode: tuple[date, date]
    comparaison: Comparaison


def _charger_ecran(plan_id: int | None, debut: date, nb_jours: int) -> _Ecran:
    config = lire_config_wubook_hotel()
    with get_session() as session:
        plans = lister_plans(session)
        periode = periode_tarifs(session)
        comparaison = comparer(session)
    plan = next((plan for plan in plans if plan.id == plan_id), plans[0] if plans else None)
    return _Ecran(
        liaison=config.liaison,
        relie=config.relie,
        plans=plans,
        plan=plan,
        grille=charger_grille(plan.id, debut, debut + timedelta(days=nb_jours - 1)) if plan is not None else None,
        periode=periode,
        comparaison=comparaison,
    )


def _resumer_lecture(lecture: ResultatLecture) -> str:
    def compter(nb: int, nom: str, suite: str = "") -> str:
        s = "s" if nb > 1 else ""
        return f"{nb} {nom}{s}" + (f" {suite}{s}" if suite else "")

    return (
        f"Lu sur le Channel Manager : {compter(lecture.nb_chambres_reelles, 'chambre', 'réelle')}, "
        f"{compter(lecture.nb_chambres_virtuelles, 'chambre', 'virtuelle')} et "
        f"{compter(lecture.nb_plans, 'plan', 'tarifaire')}"
    )


class _PageTarifs:
    """Un bouton remplacé pendant qu'on appuie dessus ne reçoit pas le clic.

    Or cliquer ailleurs après avoir tapé un prix l'enregistre et met l'écran à jour pendant l'appui. Les boutons et les
    onglets sont donc modifiés sur place, et recréés seulement si les plans changent. Au cas où celui qui a lancé une
    action disparaîtrait entre-temps, elle s'exécute dans le contexte de la page, avec `with self.client`.
    """

    def __init__(self) -> None:
        self.client = ui.context.client
        self.liaison_initiale = liaison_wubook_hotel()
        self.plan_id: int | None = None
        self.debut = aujourd_hui_hotel()
        self.nb_jours = 92
        self.ecran: _Ecran | None = None
        self.lecture_en_cours = False
        self.erreur_wubook = ""
        self._numero_chargement = 0
        self._verrou_saisie = asyncio.Lock()
        self._dialogue_synchro: ui.dialog | None = None

        self._carte_wubook()
        self.accueil()
        with ui.column().classes("w-full gap-3 min-w-0") as self.bloc_tarifs:
            self.onglets()
            with ui.card().props("flat bordered").classes("w-full min-w-0 rounded-lg px-3 sm:px-4 py-3 gap-3"):
                with ui.row().classes("w-full items-start justify-between gap-3 flex-wrap"):
                    self.entete_plan()
                    self._commandes()
                with ui.column().classes("w-full gap-3 min-w-0") as self.bloc_prix:
                    self.tableau = TableauTarifs(self.saisir)
                    self._legende()
        self.bloc_tarifs.set_visibility(False)
        self.bouton_synchro.on("click", self.synchroniser, js_handler=self.tableau.js_apres_saisie)
        self._actualiser_carte()

    # Chargement

    async def demarrer(self) -> None:
        await self.recharger()
        if (
            self.ecran is not None
            and self.ecran.liaison != LiaisonWubook.aucune
            and await run_io(verification_necessaire)
        ):
            await self.lire(automatique=True)

    async def recharger(self, plan_id: int | None = None) -> None:
        """Relit tout l'écran. Si l'utilisateur change encore d'onglet entre-temps, seul le dernier choix s'affiche."""
        self.plan_id = plan_id if plan_id is not None else self.plan_id
        self._numero_chargement += 1
        numero = self._numero_chargement
        with self.client:
            ecran = await run_io(_charger_ecran, self.plan_id, self.debut, self.nb_jours)
            if ecran is None or numero != self._numero_chargement or self.client.is_deleted:
                return
            avant, self.ecran = self.ecran, ecran
            self.plan_id = ecran.plan.id if ecran.plan is not None else None
            self.bloc_tarifs.set_visibility(ecran.plan is not None)
            self._actualiser_carte()
            self.accueil.refresh()
            self._actualiser_plans(avant)
            self.champ_debut.props(f"min={ecran.periode[0].isoformat()} max={ecran.periode[1].isoformat()}")
            if ecran.plan is not None and ecran.grille is not None:
                type_plan = ecran.plan.type_plan
                self.commandes.set_visibility(type_plan != TypePlanTarifaire.intensif)
                self.commandes_prix.set_visibility(type_plan == TypePlanTarifaire.journalier)
                self.bloc_prix.set_visibility(type_plan != TypePlanTarifaire.intensif)
                self.tableau.afficher(ecran.plan.id, ecran.grille, calcule=type_plan == TypePlanTarifaire.virtuel)

    async def terminer(self, message: str, plan_id: int | None = None) -> None:
        if self.client.is_deleted:
            return
        with self.client:
            ui.notify(message, type="positive")
        await self.recharger(plan_id)

    # Échanges avec WuBook

    async def lire(self, *, automatique: bool = False) -> None:
        if self.lecture_en_cours:
            return
        self.lecture_en_cours, self.erreur_wubook = True, ""
        with self.client:
            self._actualiser_carte()
            try:
                lecture = await run_io(lire_wubook)
            except SynchronisationImpossible as erreur:
                self.erreur_wubook = str(erreur)
            except Exception:
                _LOGGER.exception("Erreur inattendue pendant la lecture des tarifs WuBook")
                self.erreur_wubook = (
                    "La lecture du Channel Manager s'est arrêtée sur une erreur inattendue. Vos tarifs sont intacts."
                )
            else:
                if lecture is not None and not automatique and not self.client.is_deleted:
                    ui.notify(_resumer_lecture(lecture), type="positive")
            finally:
                self.lecture_en_cours = False
        await self.recharger()

    async def synchroniser(self) -> None:
        """Attend les saisies en cours : un prix tapé juste avant le clic fait partie des différences affichées."""
        with self.client:
            async with self._verrou_saisie:
                # Un double clic n'ouvre qu'un dialogue.
                if self._dialogue_synchro is None or self._dialogue_synchro.is_deleted:
                    self._dialogue_synchro = await ouvrir_synchronisation(self.recharger)

    def _carte_wubook(self) -> None:
        with ui.card().props("flat bordered").classes(
            "w-full min-w-0 rounded-lg px-3 sm:px-4 py-3 gap-2"
        ) as self.carte_wubook:
            with ui.row().classes("w-full items-center gap-3 flex-wrap"):
                self.bouton_lire = (
                    ui.button(
                        "Télécharger depuis le Channel Manager",
                        icon="cloud_download",
                        on_click=lambda: self.lire(),
                    )
                    .props("outline")
                    .tooltip(
                        "Chambres réelles et virtuelles, plans tarifaires et prix. Vos modifications sont conservées."
                    )
                    .mark("lire-wubook")
                )
                self.bouton_synchro = ui.button("Synchroniser", icon="sync").mark("synchroniser")
                self.zone_etat = ui.row().classes("items-center gap-2 no-wrap min-w-0")
            self.texte_erreur = (
                ui.label().classes("text-sm text-negative [overflow-wrap:anywhere]").mark("erreur-wubook")
            )

    def _actualiser_carte(self) -> None:
        liaison = self.ecran.liaison if self.ecran is not None else self.liaison_initiale
        visible = liaison != LiaisonWubook.aucune
        self.carte_wubook.set_visibility(visible)
        if not visible:
            return
        nb = len(self.ecran.comparaison) if self.ecran is not None else 0
        self.bouton_lire.set_enabled(self.ecran is not None and self.ecran.relie and not self.lecture_en_cours)
        # Grisé tant que tout est identique à WuBook.
        self.bouton_synchro.set_text(f"Synchroniser ({nb})" if nb else "Synchroniser")
        self.bouton_synchro.props(f"color={'primary' if nb else 'grey-5'}")
        self.bouton_synchro.set_enabled(nb > 0 and not self.lecture_en_cours)
        self.zone_etat.clear()
        with self.zone_etat:
            self._etat_wubook()
        self.texte_erreur.set_text(self.erreur_wubook)
        self.texte_erreur.set_visibility(bool(self.erreur_wubook))

    def _etat_wubook(self) -> None:
        if self.lecture_en_cours or self.ecran is None:
            ui.spinner(size="sm")
            ui.label("Lecture du Channel Manager…" if self.lecture_en_cours else "Chargement…").classes(
                "text-sm text-ardoise"
            )
            return
        comparaison = self.ecran.comparaison
        if comparaison.lue_le is None:
            return
        identique = len(comparaison) == 0
        ui.icon("check_circle" if identique else "sync_problem", size="1.2rem").classes(
            "text-positive" if identique else "text-warning"
        )
        etat = "Identique au Channel Manager" if identique else resumer_comparaison(comparaison)
        ui.label(f"{etat} · lu le {date_heure(comparaison.lue_le)}").classes("text-sm text-slate-700").mark(
            "etat-wubook"
        )

    @ui.refreshable_method
    def accueil(self) -> None:
        """Tant que rien n'a été téléchargé, la page explique par où commencer."""
        if self.ecran is None or self.ecran.plan is not None:
            return
        with ui.card().props("flat bordered").classes("w-full rounded-lg p-0"):
            if self.ecran.liaison == LiaisonWubook.aucune:
                etat_vide("cloud_off", "L'hôtel n'est pas relié au Channel Manager.")
            elif self.ecran.relie:
                etat_vide(
                    "sell",
                    "Téléchargez les chambres et les plans tarifaires du Channel Manager pour gérer vos prix ici.",
                )
            elif self.ecran.liaison == LiaisonWubook.compte_adherent:
                etat_vide("cloud_off", "La liaison Channel Manager de cet hôtel est momentanément indisponible.")
            else:
                etat_vide(
                    "cloud_off",
                    "L'hôtel n'est pas encore relié au Channel Manager.",
                    "Renseigner le code établissement et la clé API",
                    CHEMIN_INFORMATIONS_HOTEL,
                )

    # Plans tarifaires

    @ui.refreshable_method
    def onglets(self) -> None:
        if self.ecran is None or self.ecran.plan is None:
            return
        self.compteurs_ecarts: dict[int, ui.badge] = {}
        with ui.row().classes("w-full items-center gap-x-2 gap-y-0 sm:flex-nowrap border-b border-slate-200"):
            with (
                ui.tabs(value=str(self.ecran.plan.id), on_change=self._choisir_plan)
                .props(
                    "dense no-caps inline-label align=left outside-arrows mobile-arrows "
                    "active-color=primary indicator-color=primary"
                )
                .classes("w-full sm:w-auto sm:flex-1 min-w-0")
                .mark("onglets-plans") as self.onglets_plans
            ):
                for plan in self.ecran.plans:
                    virtuel = plan.type_plan == TypePlanTarifaire.virtuel
                    with (
                        ui.tab(str(plan.id), plan.nom, icon="subdirectory_arrow_right" if virtuel else None)
                        .classes("onglet-tarif")
                        .mark(f"onglet-{plan.id}")
                    ):
                        if plan.statut in (StatutPlan.a_supprimer, StatutPlan.absent):
                            ui.icon("delete_outline", size="1rem").classes("text-negative")
                        if plan.variation is not None:
                            badge(str(plan.variation), "secondary")
                        # Dans la marge de l'onglet : son apparition ne décale pas les onglets voisins.
                        self.compteurs_ecarts[plan.id] = (
                            ui.badge().props("floating rounded color=accent").mark(f"ecarts-{plan.id}")
                        )
            ui.button("Nouveau plan", icon="add", on_click=self._nouveau_plan).props("flat dense").classes(
                "shrink-0"
            ).mark("nouveau-plan")
        self._compter_ecarts()

    def _compter_ecarts(self) -> None:
        comparaison = self.ecran.comparaison
        nb_par_plan = Counter(ecart.plan_id for ecart in (*comparaison.plans, *comparaison.prix))
        for plan_id, compteur in self.compteurs_ecarts.items():
            nb = nb_par_plan[plan_id]
            compteur.set_text(str(nb) if nb < 100 else "99+")
            compteur.set_visibility(nb > 0)

    def _actualiser_plans(self, avant: _Ecran | None) -> None:
        if avant is None or avant.plans != self.ecran.plans:
            self.onglets.refresh()
            self.entete_plan.refresh()
        elif self.ecran.plan is not None:
            self.onglets_plans.set_value(str(self.ecran.plan.id))
            self._compter_ecarts()
            if avant.plan != self.ecran.plan:
                self.entete_plan.refresh()

    async def _choisir_plan(self, evenement: events.ValueChangeEventArguments) -> None:
        # L'onglet suit aussi le plan affiché, qui est alors déjà chargé.
        if int(evenement.value) != self.plan_id:
            await self.recharger(int(evenement.value))

    def _nouveau_plan(self) -> None:
        ouvrir_nouveau_plan(self.ecran.plans, self.ecran.plan, self.terminer)

    async def _restaurer(self, plan: PlanAffiche) -> None:
        with self.client:
            try:
                await run_io(restaurer_plan, plan.id)
            except TarifInvalide as erreur:
                ui.notify(str(erreur), type="warning")
                return
        await self.terminer("Plan restauré", plan.id)

    @ui.refreshable_method
    def entete_plan(self) -> None:
        if self.ecran is None or self.ecran.plan is None:
            return
        plan, plans = self.ecran.plan, self.ecran.plans
        with ui.column().classes("gap-1 min-w-0"):
            with ui.row().classes("items-center gap-2 flex-wrap"):
                ui.label(plan.nom).classes("text-base font-semibold [overflow-wrap:anywhere]").mark("plan-courant")
                if plan.wubook_id is not None:
                    ui.label(f"ID {plan.wubook_id}").classes("text-xs text-ardoise")
                if plan.statut in _BADGES_STATUT:
                    badge(*_BADGES_STATUT[plan.statut])
                if plan.statut == StatutPlan.a_supprimer:
                    ui.button("Restaurer", on_click=lambda: self._restaurer(plan)).props("flat dense size=sm").mark(
                        "restaurer-plan"
                    )
                elif plan.wubook_id != 0:
                    ui.button(icon="edit", on_click=lambda: ouvrir_modification_plan(plan, self.terminer)).props(
                        'flat round dense size=sm color=ardoise aria-label="Modifier le plan"'
                    ).mark("modifier-plan")
                    ui.button(icon="delete", on_click=lambda: ouvrir_suppression_plan(plan, self.terminer)).props(
                        'flat round dense size=sm color=negative aria-label="Supprimer le plan"'
                    ).mark("supprimer-plan")
            self._description_plan(plan, plans)

    def _commandes(self) -> None:
        """Créées une seule fois : les recréer à chaque chargement couperait la saisie de la date."""
        with ui.row().classes("items-center gap-2 flex-wrap") as self.commandes:
            self.champ_debut = (
                ui.input("À partir du", value=self.debut.isoformat(), on_change=self._changer_debut)
                .props("type=date")
                .classes("w-40")
                .on("blur", self._verifier_debut)
                .mark("tarifs-debut")
            )
            ui.select(_DUREES, value=self.nb_jours, label="Durée", on_change=self._changer_duree).classes("w-28").mark(
                "tarifs-duree"
            )
            with ui.row().classes("items-center gap-2 flex-wrap") as self.commandes_prix:
                ui.button(
                    "Modifier plusieurs prix",
                    icon="edit_calendar",
                    on_click=lambda: ouvrir_saisie_groupee(
                        self.ecran.plan, self.ecran.grille.colonnes, self.debut, self.ecran.periode, self.terminer
                    ),
                ).props("outline").mark("saisie-groupee")
                ui.button(
                    "Variations entre chambres",
                    icon="link",
                    on_click=lambda: ouvrir_variations(self.ecran.plan, self.ecran.grille.colonnes, self.terminer),
                ).props("outline").mark("variations-chambres")

    def _description_plan(self, plan: PlanAffiche, plans: list[PlanAffiche]) -> None:
        if plan.type_plan == TypePlanTarifaire.intensif:
            ui.label(
                "Ancien plan « intensif » : le Channel Manager ne permet plus de lire ni de modifier "
                "ses prix jour par jour."
            ).classes("text-sm text-ardoise")
            return
        if plan.type_plan == TypePlanTarifaire.virtuel:
            with ui.row().classes("items-center gap-1 text-sm"):
                ui.label("Plan virtuel, calculé :").classes("text-ardoise")
                ui.button(plan.parent_nom, on_click=lambda: self.recharger(plan.parent_id)).props(
                    'flat dense no-caps padding="0 4px"'
                ).mark("ouvrir-plan-origine")
                ui.label(str(plan.variation)).classes("font-semibold text-secondary").mark("variation-plan")
            return
        derives = [autre for autre in plans if autre.parent_id == plan.id]
        texte = "Plan journalier : un prix par chambre et par jour."
        if derives:
            texte += " En dérivent : " + ", ".join(f"{derive.nom} {derive.variation}" for derive in derives) + "."
        ui.label(texte).classes("text-sm text-ardoise [overflow-wrap:anywhere]")

    async def _changer_debut(self, evenement: events.ValueChangeEventArguments) -> None:
        """Au clavier, le champ passe par des dates incomplètes ou hors période : elles sont ignorées sans rien dire."""
        try:
            debut = date.fromisoformat(evenement.value or "")
        except ValueError:
            return
        premier, dernier = self.ecran.periode
        if premier <= debut <= dernier and debut != self.debut:
            self.debut = debut
            await self.recharger()

    def _verifier_debut(self) -> None:
        """En quittant le champ, une date refusée est expliquée et laisse la place à celle du tableau."""
        if self.champ_debut.value != self.debut.isoformat():
            premier, dernier = self.ecran.periode
            ui.notify(f"Les prix sont gérés du {date_courte(premier)} au {date_courte(dernier)}", type="warning")
            self.champ_debut.set_value(self.debut.isoformat())

    async def _changer_duree(self, evenement: events.ValueChangeEventArguments) -> None:
        self.nb_jours = int(evenement.value)
        await self.recharger()

    # Prix

    def _legende(self) -> None:
        with ui.row().classes("w-full items-center gap-x-4 gap-y-1 text-xs text-ardoise flex-wrap"):
            ui.label("Prix en euros par nuit. Dans une case : 95, +10 ou -5 %.")
            for origine, titre in TITRES_ORIGINE.items():
                with ui.row().classes("items-center gap-1 no-wrap"):
                    ui.element("span").classes(f"tarif-pastille {CLASSES_ORIGINE[origine]}")
                    ui.label(titre)

    async def saisir(self, plan_id: int, chambre_id: int, jour: date, saisie: str) -> None:
        plan = next((plan for plan in self.ecran.plans if plan.id == plan_id), None)
        if plan is not None:
            # Une saisie à la fois : la dernière tapée dans une case doit aussi être la dernière enregistrée.
            async with self._verrou_saisie:
                await self._enregistrer_saisie(plan, chambre_id, jour, saisie)

    async def _enregistrer_saisie(self, plan: PlanAffiche, chambre_id: int, jour: date, saisie: str) -> None:
        try:
            if plan.type_plan == TypePlanTarifaire.virtuel:
                proposition = await run_io(proposer_prix_source, plan.id, chambre_id, jour, saisie)
                if proposition is None or proposition.prix_propose == proposition.prix_actuel:
                    self.tableau.retablir(jour)
                    return
                ouvrir_prix_plan_virtuel(
                    plan, chambre_id, jour, proposition, self.terminer, lambda: self.tableau.retablir(jour)
                )
                return
            await run_io(modifier_prix, plan.id, [chambre_id], jour, jour, saisie)
        except TarifInvalide as erreur:
            ui.notify(str(erreur), type="warning")
            self.tableau.retablir(jour)
            return
        await self._actualiser_jour(plan, jour)

    async def _actualiser_jour(self, plan: PlanAffiche, jour: date) -> None:
        """Après une saisie, seule la ligne du jour change : le reste du tableau et la case active ne bougent pas."""
        lus = await run_io(lambda: (charger_grille(plan.id, jour, jour), comparer()))
        if lus is None or self.client.is_deleted:
            return
        if self.plan_id != plan.id:
            await self.recharger()
            return
        grille, comparaison = lus
        self.ecran = replace(self.ecran, comparaison=comparaison)
        for le, cellules in grille.lignes:
            self.tableau.remplacer_ligne(ligne_grille(plan.id, le, cellules))
        self._actualiser_carte()
        self._compter_ecarts()


@ui.page(CHEMIN_TARIFS)
def tarifs() -> None:
    with page(CHEMIN_TARIFS, "Tarifs", responsive=True):
        ecran = _PageTarifs()
        background_tasks.create(ecran.demarrer(), context=ui.context.client)
