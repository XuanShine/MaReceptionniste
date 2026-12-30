"""Page « Plans tarifaires » dans les Paramètres : gestion des plans synchronisés avec WuBook."""

from dataclasses import dataclass

from nicegui import background_tasks, ui

from ma_receptionniste.db import get_session
from ma_receptionniste.models import LiaisonWubook, TypePlanTarifaire
from ma_receptionniste.pages.composants.carte_synchro import CarteSynchro, EtatSynchro, accueil_sans_donnees
from ma_receptionniste.pages.composants.dialogues_tarifs import (
    BADGES_STATUT,
    ouvrir_modification_plan,
    ouvrir_nouveau_plan,
    ouvrir_suppression_plan,
)
from ma_receptionniste.pages.composants.synchro_tarifs import (
    ECHANGE_PLANS,
    ouvrir_synchronisation,
    resumer_comparaison,
)
from ma_receptionniste.pages.layout import CHEMIN_PLANS_TARIFAIRES, CHEMIN_TARIFS, badge, page
from ma_receptionniste.tarifs import PlanAffiche, StatutPlan, TarifInvalide, lister_plans, restaurer_plan
from ma_receptionniste.tarifs_wubook import ResultatLecture, comparer, lire_wubook, verification_necessaire
from ma_receptionniste.tenant import run_io
from ma_receptionniste.wubook import lire_config_wubook_hotel

_LIBELLES_TYPE = {
    TypePlanTarifaire.journalier: "Journalier",
    TypePlanTarifaire.virtuel: "Virtuel",
    TypePlanTarifaire.intensif: "Intensif",
}


@dataclass(frozen=True, slots=True)
class _Ecran:
    etat: EtatSynchro
    plans: list[PlanAffiche]


def _charger_ecran() -> _Ecran:
    config = lire_config_wubook_hotel()
    with get_session() as session:
        plans = lister_plans(session)
        comparaison = comparer(session).plans_seuls()
    return _Ecran(
        etat=EtatSynchro(
            liaison=config.liaison,
            relie=config.relie,
            nb_ecarts=len(comparaison),
            resume=resumer_comparaison(comparaison) if len(comparaison) else "",
            lue_le=comparaison.lue_le,
        ),
        plans=plans,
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


class _PagePlansTarifaires:
    def __init__(self) -> None:
        self.client = ui.context.client
        self.ecran: _Ecran | None = None
        self._numero_chargement = 0

        self.carte_synchro = CarteSynchro(
            infobulle="Chambres réelles et virtuelles, plans tarifaires et prix. Vos modifications sont conservées.",
            lire=lire_wubook,
            resumer_lecture=_resumer_lecture,
            message_erreur=(
                "La lecture du Channel Manager s'est arrêtée sur une erreur inattendue. "
                "Vos plans tarifaires sont intacts."
            ),
            ouvrir_dialogue=lambda: ouvrir_synchronisation(self.recharger, echange=ECHANGE_PLANS),
            recharger=self.recharger,
        )
        self.contenu()

    async def demarrer(self) -> None:
        await self.recharger()
        if (
            self.ecran is not None
            and self.ecran.etat.liaison != LiaisonWubook.aucune
            and await run_io(verification_necessaire)
        ):
            await self.carte_synchro.lire(automatique=True)

    async def recharger(self) -> None:
        self._numero_chargement += 1
        numero = self._numero_chargement
        if self.client.is_deleted:
            return
        with self.client:
            ecran = await run_io(_charger_ecran)
            if ecran is None or numero != self._numero_chargement or self.client.is_deleted:
                return
            self.ecran = ecran
            self.carte_synchro.actualiser(ecran.etat)
            self.contenu.refresh()

    async def terminer(self, message: str, plan_id: int | None = None) -> None:
        del plan_id
        if self.client.is_deleted:
            return
        with self.client:
            ui.notify(message, type="positive")
        await self.recharger()

    def _nouveau_plan(self) -> None:
        if self.ecran is None or not self.ecran.plans:
            return
        ouvrir_nouveau_plan(self.ecran.plans, self.ecran.plans[0], self.terminer)

    async def _restaurer(self, plan: PlanAffiche) -> None:
        if self.client.is_deleted:
            return
        with self.client:
            try:
                await run_io(restaurer_plan, plan.id)
            except TarifInvalide as erreur:
                if not self.client.is_deleted:
                    ui.notify(str(erreur), type="warning")
                return
        if self.client.is_deleted:
            return
        await self.terminer("Plan restauré", plan.id)

    @ui.refreshable_method
    def contenu(self) -> None:
        if self.ecran is None:
            return
        if not self.ecran.plans:
            accueil_sans_donnees(
                self.ecran.etat,
                icone="price_change",
                phrase="Téléchargez les chambres et les plans tarifaires du Channel Manager pour les gérer ici.",
            )
            return

        plans = self.ecran.plans
        with ui.card().props("flat bordered").classes("w-full min-w-0 rounded-lg px-3 sm:px-4 py-3 gap-3"):
            with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                ui.label("Plans tarifaires").classes("text-base font-semibold")
                if any(plan.type_plan == TypePlanTarifaire.journalier for plan in plans):
                    ui.button("Nouveau plan", icon="add", on_click=self._nouveau_plan).props("flat dense").classes(
                        "shrink-0"
                    ).mark("nouveau-plan")
            with ui.element("p").classes("text-sm text-ardoise m-0"):
                ui.label(
                    "Un plan journalier a ses propres prix, jour par jour. "
                    "Un plan virtuel les calcule à partir d'un autre plan. "
                    "Les prix se modifient dans la page "
                ).classes("inline")
                ui.link("Tarifs", CHEMIN_TARIFS).classes("text-primary font-medium no-underline hover:underline")
                ui.label(".").classes("inline")
            with ui.column().classes("w-full gap-0 min-w-0"):
                with ui.element("div").classes(
                    "max-md:hidden grid w-full grid-cols-[minmax(0,2fr)_minmax(0,1.5fr)_minmax(0,1.3fr)_auto] "
                    "gap-3 items-center pb-2 border-b border-slate-200 text-xs font-semibold text-ardoise"
                ):
                    ui.label("Plan")
                    ui.label("Type")
                    ui.label("Statut")
                    ui.label("").classes("w-20")
                for plan in plans:
                    self._ligne_plan(plan)

    def _ligne_plan(self, plan: PlanAffiche) -> None:
        virtuel = plan.type_plan == TypePlanTarifaire.virtuel
        with (
            ui.element("div")
            .classes(
                "w-full grid grid-cols-1 md:grid-cols-[minmax(0,2fr)_minmax(0,1.5fr)_minmax(0,1.3fr)_auto] "
                "gap-x-3 gap-y-1.5 items-center py-2.5 border-b border-slate-100 last:border-b-0 min-w-0"
            )
            .mark(f"plan-{plan.id}")
        ):
            with ui.row().classes(f"items-center gap-2 min-w-0 flex-wrap{' pl-5' if virtuel else ''}"):
                if virtuel:
                    ui.icon("subdirectory_arrow_right", size="1rem").classes("text-ardoise shrink-0")
                ui.label(plan.nom).classes("text-sm font-medium [overflow-wrap:anywhere]")
                if plan.wubook_id is not None:
                    ui.label(f"ID {plan.wubook_id}").classes("text-xs text-ardoise tabular-nums")
            with ui.row().classes("items-center gap-2 min-w-0 flex-wrap"):
                ui.label(_LIBELLES_TYPE[plan.type_plan]).classes("text-sm text-slate-700")
                if virtuel and plan.variation is not None:
                    calcul = f"{plan.parent_nom} {plan.variation}" if plan.parent_nom else str(plan.variation)
                    ui.label(calcul).classes("text-xs text-secondary font-medium [overflow-wrap:anywhere]")
            with ui.row().classes("items-center min-w-0 flex-wrap"):
                if plan.statut in BADGES_STATUT:
                    badge(*BADGES_STATUT[plan.statut])
            with ui.row().classes("items-center justify-end gap-1 no-wrap md:min-w-20"):
                if plan.statut == StatutPlan.a_supprimer:
                    ui.button("Restaurer", on_click=lambda plan=plan: self._restaurer(plan)).props(
                        "flat dense size=sm"
                    ).mark(f"restaurer-plan-{plan.id}")
                elif plan.wubook_id != 0:
                    ui.button(
                        icon="edit",
                        on_click=lambda plan=plan: ouvrir_modification_plan(plan, self.terminer),
                    ).props('flat round dense size=sm color=ardoise aria-label="Modifier le plan"').mark(
                        f"modifier-plan-{plan.id}"
                    )
                    ui.button(
                        icon="delete",
                        on_click=lambda plan=plan: ouvrir_suppression_plan(plan, self.terminer),
                    ).props('flat round dense size=sm color=negative aria-label="Supprimer le plan"').mark(
                        f"supprimer-plan-{plan.id}"
                    )


@ui.page(CHEMIN_PLANS_TARIFAIRES)
def plans_tarifaires() -> None:
    with page(CHEMIN_PLANS_TARIFAIRES, "Plans tarifaires", responsive=True):
        ecran = _PagePlansTarifaires()
        background_tasks.create(ecran.demarrer(), context=ui.context.client)
