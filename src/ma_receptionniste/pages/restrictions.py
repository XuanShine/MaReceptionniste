"""Page « Restrictions » dans les Paramètres : plans de restrictions et calendrier synchronisés avec WuBook."""

from collections import Counter
from dataclasses import dataclass
from datetime import date, timedelta

from nicegui import background_tasks, events, ui

from ma_receptionniste.db import get_session
from ma_receptionniste.models import LiaisonWubook, Restrictions, TypePlanRestriction
from ma_receptionniste.pages.composants.calendrier_restrictions import CalendrierRestrictionsUI
from ma_receptionniste.pages.composants.carte_synchro import CarteSynchro, EtatSynchro, accueil_sans_donnees
from ma_receptionniste.pages.composants.dialogues_restrictions import (
    ouvrir_modification_plan_restriction,
    ouvrir_nouveau_plan_restriction,
    ouvrir_saisie_restrictions,
    ouvrir_suppression_plan_restriction,
)
from ma_receptionniste.pages.composants.dialogues_tarifs import BADGES_STATUT
from ma_receptionniste.pages.composants.grille_tarifs import CLASSES_ORIGINE
from ma_receptionniste.pages.composants.synchro_tarifs import (
    ECHANGE_RESTRICTIONS,
    TITRES_ORIGINE,
    ouvrir_synchronisation,
    resumer_comparaison_restrictions,
)
from ma_receptionniste.pages.layout import CHEMIN_RESTRICTIONS, badge, page
from ma_receptionniste.pages.theme import date_courte
from ma_receptionniste.restrictions import (
    CalendrierRestrictions,
    PlanRestrictionAffiche,
    RestrictionInvalide,
    charger_calendrier,
    decrire,
    lister_plans_restriction,
    restaurer_plan_restriction,
)
from ma_receptionniste.restrictions_wubook import (
    ComparaisonRestrictions,
    ResultatLectureRestrictions,
    comparer_restrictions,
    lire_restrictions,
    verification_restrictions_necessaire,
)
from ma_receptionniste.tarifs import StatutPlan, periode_tarifs
from ma_receptionniste.tenant import run_io
from ma_receptionniste.wired import PLAN_STANDARD
from ma_receptionniste.wubook import lire_config_wubook_hotel

_DUREES = {31: "1 mois", 92: "3 mois", 183: "6 mois", 366: "1 an", 731: "2 ans"}


@dataclass(frozen=True, slots=True)
class _Ecran:
    etat: EtatSynchro
    plans: list[PlanRestrictionAffiche]
    plan: PlanRestrictionAffiche | None
    calendrier: CalendrierRestrictions | None
    periode: tuple[date, date]
    comparaison: ComparaisonRestrictions


def _charger_ecran(plan_id: int | None, debut: date | None, nb_jours: int) -> _Ecran:
    config = lire_config_wubook_hotel()
    with get_session() as session:
        plans = lister_plans_restriction(session)
        periode = periode_tarifs(session)
        comparaison = comparer_restrictions(session)
    plan = next((p for p in plans if p.id == plan_id), plans[0] if plans else None)
    debut_effectif = debut if debut is not None else periode[0]
    calendrier = (
        charger_calendrier(plan.id, debut_effectif, debut_effectif + timedelta(days=nb_jours - 1))
        if plan is not None and plan.type_plan == TypePlanRestriction.journalier
        else None
    )
    return _Ecran(
        etat=EtatSynchro(
            liaison=config.liaison,
            relie=config.relie,
            nb_ecarts=len(comparaison),
            resume=resumer_comparaison_restrictions(comparaison) if len(comparaison) else "",
            lue_le=comparaison.lue_le,
        ),
        plans=plans,
        plan=plan,
        calendrier=calendrier,
        periode=periode,
        comparaison=comparaison,
    )


def _resumer_lecture(lecture: ResultatLectureRestrictions) -> str:
    s = "s" if lecture.nb_plans > 1 else ""
    return f"Lu sur le Channel Manager : {lecture.nb_plans} plan{s} de restrictions"


def _description_plan(plan: PlanRestrictionAffiche) -> str:
    if plan.wubook_id == PLAN_STANDARD:
        return "Restrictions par défaut, au jour le jour."
    if plan.type_plan == TypePlanRestriction.journalier:
        return "Une valeur par chambre et par jour."
    return "Les mêmes règles tous les jours et pour toutes les chambres."


class _PageRestrictions:
    """Gestion des plans de restrictions et de leurs calendriers.

    Les boutons, le champ de date et le tableau sont créés une fois puis modifiés sur place pour ne pas perdre la
    saisie ou la position de défilement lors d'un rafraîchissement.
    """

    def __init__(self) -> None:
        self.client = ui.context.client
        self.plan_id: int | None = None
        self.debut: date | None = None
        self.nb_jours = 92
        self.ecran: _Ecran | None = None
        self._numero_chargement = 0
        self.compteurs_ecarts: dict[int, ui.badge] = {}

        self.carte_synchro = CarteSynchro(
            infobulle="Plans de restrictions et règles jour par jour. Vos modifications sont conservées.",
            lire=lire_restrictions,
            resumer_lecture=_resumer_lecture,
            message_erreur=(
                "La lecture du Channel Manager s'est arrêtée sur une erreur inattendue. Vos restrictions sont intactes."
            ),
            ouvrir_dialogue=lambda: ouvrir_synchronisation(self.recharger, echange=ECHANGE_RESTRICTIONS),
            recharger=self.recharger,
        )
        self.accueil()
        with ui.column().classes("w-full gap-3 min-w-0") as self.bloc_restrictions:
            self.onglets()
            with ui.card().props("flat bordered").classes("w-full min-w-0 rounded-lg px-3 sm:px-4 py-3 gap-3"):
                with ui.row().classes("w-full items-start justify-between gap-3 flex-wrap"):
                    self.entete_plan()
                    self._commandes()
                with ui.column().classes("w-full gap-3 min-w-0") as self.bloc_calendrier:
                    self.calendrier = CalendrierRestrictionsUI(self._clic_case)
                    self._legende()
                with ui.column().classes("w-full gap-3 min-w-0") as self.bloc_fixe:
                    self.label_regles_fixe = (
                        ui.label().classes("text-sm text-slate-700 [overflow-wrap:anywhere]").mark("regles-plan-fixe")
                    )
                    with ui.row().classes("items-center gap-2"):
                        self.bouton_modifier_regles = (
                            ui.button("Modifier les règles", icon="edit", on_click=self._modifier_plan_courant)
                            .props("outline")
                            .mark("modifier-regles-plan-fixe")
                        )
        self.bloc_restrictions.set_visibility(False)

    # Chargement

    async def demarrer(self) -> None:
        await self.recharger()
        if (
            self.ecran is not None
            and self.ecran.etat.liaison != LiaisonWubook.aucune
            and await run_io(verification_restrictions_necessaire)
        ):
            await self.carte_synchro.lire(automatique=True)

    async def recharger(self, plan_id: int | None = None) -> None:
        """Relit l'écran. Si l'utilisateur change encore d'onglet entre-temps, seul le dernier choix s'affiche."""
        self.plan_id = plan_id if plan_id is not None else self.plan_id
        self._numero_chargement += 1
        numero = self._numero_chargement
        if self.client.is_deleted:
            return
        with self.client:
            ecran = await run_io(_charger_ecran, self.plan_id, self.debut, self.nb_jours)
            if ecran is None or numero != self._numero_chargement or self.client.is_deleted:
                return
            avant, self.ecran = self.ecran, ecran
            if self.debut is None:
                self.debut = ecran.periode[0]
                self.champ_debut.set_value(self.debut.isoformat())
            self.plan_id = ecran.plan.id if ecran.plan is not None else None
            self.bloc_restrictions.set_visibility(ecran.plan is not None)
            self.carte_synchro.actualiser(ecran.etat)
            self.accueil.refresh()
            self._actualiser_plans(avant)
            self.champ_debut.props(f"min={ecran.periode[0].isoformat()} max={ecran.periode[1].isoformat()}")
            if ecran.plan is not None:
                est_journalier = ecran.plan.type_plan == TypePlanRestriction.journalier
                est_a_supprimer = ecran.plan.statut == StatutPlan.a_supprimer
                self.commandes.set_visibility(est_journalier)
                self.bloc_calendrier.set_visibility(est_journalier)
                self.bloc_fixe.set_visibility(not est_journalier)
                if est_journalier and ecran.calendrier is not None:
                    self.bouton_saisie.set_enabled(not est_a_supprimer)
                    self.calendrier.afficher(ecran.plan.id, ecran.calendrier)
                else:
                    self.label_regles_fixe.set_text(decrire(ecran.plan.regles or Restrictions()))
                    self.bouton_modifier_regles.set_enabled(not est_a_supprimer)

    async def terminer(self, message: str, plan_id: int | None = None) -> None:
        if self.client.is_deleted:
            return
        with self.client:
            ui.notify(message, type="positive")
        await self.recharger(plan_id)

    # Accueil et onglets

    @ui.refreshable_method
    def accueil(self) -> None:
        if self.ecran is None or self.ecran.plan is not None:
            return
        accueil_sans_donnees(
            self.ecran.etat,
            icone="event_busy",
            phrase="Téléchargez les restrictions du Channel Manager pour les gérer ici.",
        )

    @ui.refreshable_method
    def onglets(self) -> None:
        if self.ecran is None or self.ecran.plan is None:
            return
        self.compteurs_ecarts = {}
        with ui.row().classes("w-full items-center gap-x-2 gap-y-0 sm:flex-nowrap border-b border-slate-200"):
            with (
                ui.tabs(value=str(self.ecran.plan.id), on_change=self._choisir_plan)
                .props(
                    "dense no-caps inline-label align=left outside-arrows mobile-arrows "
                    "active-color=primary indicator-color=primary"
                )
                .classes("w-full sm:w-auto sm:flex-1 min-w-0")
                .mark("onglets-plans-restrictions") as self.onglets_plans
            ):
                for plan in self.ecran.plans:
                    with ui.tab(str(plan.id), plan.nom).classes("onglet-tarif").mark(f"onglet-{plan.id}"):
                        if plan.statut in (StatutPlan.a_supprimer, StatutPlan.absent):
                            ui.icon("delete_outline", size="1rem").classes("text-negative")
                        # Dans la marge de l'onglet : son apparition ne décale pas les onglets voisins.
                        self.compteurs_ecarts[plan.id] = (
                            ui.badge().props("floating rounded color=accent").mark(f"ecarts-{plan.id}")
                        )
            ui.button("Nouveau plan", icon="add", on_click=self._nouveau_plan).props("flat dense").classes(
                "shrink-0"
            ).mark("nouveau-plan-restriction")
        self._compter_ecarts()

    def _compter_ecarts(self) -> None:
        if self.ecran is None:
            return
        comparaison = self.ecran.comparaison
        nb_par_plan = Counter(ecart.plan_id for ecart in (*comparaison.plans, *comparaison.cellules))
        for plan_id, compteur in self.compteurs_ecarts.items():
            nb = nb_par_plan[plan_id]
            compteur.set_text(str(nb) if nb < 100 else "99+")
            compteur.set_visibility(nb > 0)

    def _actualiser_plans(self, avant: _Ecran | None) -> None:
        if self.ecran is None:
            return
        if avant is None or avant.plans != self.ecran.plans:
            self.onglets.refresh()
            self.entete_plan.refresh()
        elif self.ecran.plan is not None:
            self.onglets_plans.set_value(str(self.ecran.plan.id))
            self._compter_ecarts()
            if avant.plan != self.ecran.plan:
                self.entete_plan.refresh()

    async def _choisir_plan(self, evenement: events.ValueChangeEventArguments) -> None:
        if int(evenement.value) != self.plan_id:
            await self.recharger(int(evenement.value))

    def _nouveau_plan(self) -> None:
        ouvrir_nouveau_plan_restriction(self.terminer)

    def _modifier_plan_courant(self) -> None:
        if self.ecran is None or self.ecran.plan is None or self.ecran.plan.statut == StatutPlan.a_supprimer:
            return
        ouvrir_modification_plan_restriction(self.ecran.plan, self.terminer)

    async def _restaurer(self, plan: PlanRestrictionAffiche) -> None:
        if self.client.is_deleted:
            return
        with self.client:
            try:
                await run_io(restaurer_plan_restriction, plan.id)
            except RestrictionInvalide as erreur:
                if not self.client.is_deleted:
                    ui.notify(str(erreur), type="warning")
                return
        if self.client.is_deleted:
            return
        await self.terminer("Plan restauré", plan.id)

    @ui.refreshable_method
    def entete_plan(self) -> None:
        if self.ecran is None or self.ecran.plan is None:
            return
        plan = self.ecran.plan
        with ui.column().classes("gap-1 min-w-0"):
            with ui.row().classes("items-center gap-2 flex-wrap"):
                ui.label(plan.nom).classes("text-base font-semibold [overflow-wrap:anywhere]").mark("plan-courant")
                if plan.wubook_id is not None:
                    ui.label(f"ID {plan.wubook_id}").classes("text-xs text-ardoise")
                if plan.statut in BADGES_STATUT:
                    badge(*BADGES_STATUT[plan.statut])
                if plan.statut == StatutPlan.a_supprimer:
                    ui.button("Restaurer", on_click=lambda plan=plan: self._restaurer(plan)).props(
                        "flat dense size=sm"
                    ).mark("restaurer-plan-restriction")
                elif plan.wubook_id != PLAN_STANDARD:
                    ui.button(
                        icon="edit",
                        on_click=lambda plan=plan: ouvrir_modification_plan_restriction(plan, self.terminer),
                    ).props('flat round dense size=sm color=ardoise aria-label="Modifier le plan"').mark(
                        "modifier-plan-restriction"
                    )
                    ui.button(
                        icon="delete",
                        on_click=lambda plan=plan: ouvrir_suppression_plan_restriction(plan, self.terminer),
                    ).props('flat round dense size=sm color=negative aria-label="Supprimer le plan"').mark(
                        "supprimer-plan-restriction"
                    )
            ui.label(_description_plan(plan)).classes("text-sm text-ardoise [overflow-wrap:anywhere]")

    # Commandes et calendrier

    def _commandes(self) -> None:
        """Créées une seule fois : les recréer à chaque chargement couperait la saisie de la date."""
        with ui.row().classes("items-center gap-2 flex-wrap") as self.commandes:
            self.champ_debut = (
                ui.input("À partir du", value="", on_change=self._changer_debut)
                .props("type=date")
                .classes("w-40")
                .on("blur", self._verifier_debut)
                .mark("restrictions-debut")
            )
            ui.select(_DUREES, value=self.nb_jours, label="Durée", on_change=self._changer_duree).classes("w-28").mark(
                "restrictions-duree"
            )
            self.bouton_saisie = (
                ui.button("Modifier plusieurs jours", icon="edit_calendar", on_click=self._ouvrir_saisie_groupee)
                .props("outline")
                .mark("saisie-restrictions")
            )

    async def _changer_debut(self, evenement: events.ValueChangeEventArguments) -> None:
        if self.ecran is None:
            return
        try:
            debut = date.fromisoformat(evenement.value or "")
        except ValueError:
            return
        premier, dernier = self.ecran.periode
        if premier <= debut <= dernier and debut != self.debut:
            self.debut = debut
            await self.recharger()

    def _verifier_debut(self) -> None:
        if self.ecran is None or self.debut is None:
            return
        if self.champ_debut.value != self.debut.isoformat():
            premier, dernier = self.ecran.periode
            if not self.client.is_deleted:
                with self.client:
                    ui.notify(
                        f"Les restrictions sont gérées du {date_courte(premier)} au {date_courte(dernier)}",
                        type="warning",
                    )
            self.champ_debut.set_value(self.debut.isoformat())

    async def _changer_duree(self, evenement: events.ValueChangeEventArguments) -> None:
        self.nb_jours = int(evenement.value)
        await self.recharger()

    def _ouvrir_saisie_groupee(self) -> None:
        if (
            self.ecran is None
            or self.ecran.plan is None
            or self.ecran.plan.statut == StatutPlan.a_supprimer
            or self.ecran.calendrier is None
            or self.debut is None
        ):
            return
        ouvrir_saisie_restrictions(
            self.ecran.plan,
            self.ecran.calendrier.colonnes,
            self.ecran.periode,
            self.terminer,
            debut=self.debut,
        )

    def _clic_case(self, plan_id: int, chambre_id: int, jour: date) -> None:
        if (
            self.ecran is None
            or self.ecran.plan is None
            or self.ecran.plan.id != plan_id
            or self.ecran.plan.type_plan != TypePlanRestriction.journalier
            or self.ecran.plan.statut == StatutPlan.a_supprimer
            or self.ecran.calendrier is None
        ):
            return
        cellules_jour = next((cellules for le, cellules in self.ecran.calendrier.lignes if le == jour), None)
        if cellules_jour is None or chambre_id not in cellules_jour:
            return
        ouvrir_saisie_restrictions(
            self.ecran.plan,
            self.ecran.calendrier.colonnes,
            self.ecran.periode,
            self.terminer,
            debut=jour,
            chambre_id=chambre_id,
            valeurs=cellules_jour[chambre_id].valeurs,
        )

    def _legende(self) -> None:
        with ui.row().classes("w-full items-center gap-x-4 gap-y-1 text-xs text-ardoise flex-wrap"):
            ui.label(
                "min 2 : séjour minimum de 2 nuits. arr. : seulement pour les arrivées de ce jour. "
                "Cliquez une case pour la modifier."
            )
            for origine, titre in TITRES_ORIGINE.items():
                with ui.row().classes("items-center gap-1 no-wrap"):
                    ui.element("span").classes(f"tarif-pastille {CLASSES_ORIGINE[origine]}")
                    ui.label(titre)


@ui.page(CHEMIN_RESTRICTIONS)
def restrictions() -> None:
    with page(CHEMIN_RESTRICTIONS, "Restrictions", responsive=True):
        ecran = _PageRestrictions()
        background_tasks.create(ecran.demarrer(), context=ui.context.client)
