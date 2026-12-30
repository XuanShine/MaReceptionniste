"""Dialogues de la page Tarifs : plans tarifaires, saisie groupée et variations entre chambres."""

from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from datetime import date

from nicegui import ui

from ma_receptionniste.models import TypePlanTarifaire
from ma_receptionniste.pages.theme import JOURS, date_courte
from ma_receptionniste.tarifs import (
    LONGUEUR_NOM_PLAN,
    ColonneTarif,
    PlanAffiche,
    PropositionPrix,
    SuiviChambre,
    TarifInvalide,
    creer_plan_journalier,
    creer_plan_virtuel,
    definir_variations,
    format_montant,
    lire_variation,
    modifier_plan,
    modifier_prix,
    suggerer_variation,
    supprimer_plan,
    variations_chambres,
)
from ma_receptionniste.tenant import run_io

# Appelé après une opération réussie, avec le message à afficher et le plan à ouvrir.
Terminer = Callable[[str, int | None], Awaitable[None]]

_CARTE_DIALOGUE = "w-[34rem] max-w-[95vw] max-h-[90vh] overflow-y-auto flex-nowrap p-4 sm:p-5 gap-3"
_AIDE_VARIATION = "Par exemple -10 % ou +12"


@contextmanager
def _dialogue(titre: str, marque: str) -> Iterator[ui.dialog]:
    # Rattaché à la page : recharger le bouton qui l'a ouvert ne doit pas fermer le dialogue pendant la saisie.
    with (
        ui.context.client,
        ui.dialog().props("persistent").mark(marque) as dialogue,
        ui.card().classes(_CARTE_DIALOGUE),
    ):
        ui.label(titre).classes("text-base font-semibold [overflow-wrap:anywhere]")
        yield dialogue
    dialogue.open()


def _actions(
    dialogue: ui.dialog,
    libelle: str,
    valider: Callable[[], Awaitable[None]],
    *,
    couleur: str = "primary",
    sur_annulation: Callable[[], None] | None = None,
) -> None:
    """Une saisie refusée laisse le dialogue ouvert, avec l'explication."""

    def annuler() -> None:
        if sur_annulation is not None:
            sur_annulation()
        dialogue.delete()

    async def cliquer() -> None:
        if not bouton_valider.enabled:
            return
        # Une fois l'enregistrement parti, « Annuler » n'annulerait plus rien.
        bouton_annuler.disable()
        bouton_valider.disable()
        try:
            await valider()
        except TarifInvalide as erreur:
            ui.notify(str(erreur), type="warning")
        finally:
            if not dialogue.is_deleted:
                bouton_annuler.enable()
                bouton_valider.enable()

    with ui.row().classes("w-full justify-end gap-2 mt-2 flex-wrap"):
        bouton_annuler = ui.button("Annuler", on_click=annuler).props("flat color=ardoise").mark("annuler-tarifs")
        bouton_valider = ui.button(libelle, color=couleur, on_click=cliquer).mark("valider-tarifs")


def _lire_date(champ: ui.input) -> date:
    try:
        return date.fromisoformat(champ.value or "")
    except ValueError as erreur:
        raise TarifInvalide("Renseignez deux dates valides") from erreur


def _pluriel_prix(nb: int) -> str:
    return "Aucun prix modifié" if nb == 0 else f"{nb} prix modifié{'s' if nb > 1 else ''}"


# Plans tarifaires


def ouvrir_nouveau_plan(plans: list[PlanAffiche], plan_courant: PlanAffiche, terminer: Terminer) -> None:
    journaliers = {plan.id: plan.nom for plan in plans if plan.type_plan == TypePlanTarifaire.journalier}
    initial = plan_courant.id if plan_courant.id in journaliers else next(iter(journaliers))

    async def creer() -> None:
        if type_plan.value == TypePlanTarifaire.virtuel:
            plan_id = await run_io(
                creer_plan_virtuel, nom.value, parent_id=source.value, variation=lire_variation(variation.value)
            )
        else:
            plan_id = await run_io(creer_plan_journalier, nom.value, copier_de=source.value)
        dialogue.delete()
        await terminer("Plan créé ici. Synchronisez pour le créer sur le Channel Manager.", plan_id)

    def adapter() -> None:
        virtuel = type_plan.value == TypePlanTarifaire.virtuel
        variation.set_visibility(virtuel)
        source.props(f'label="{"Calculé à partir de" if virtuel else "Copier les prix de"}"')
        explication.set_text(
            "Ses prix se recalculent tout seuls quand le plan d'origine change."
            if virtuel
            else "Il a ses propres prix, jour par jour. Ils partent d'une copie."
        )

    with _dialogue("Nouveau plan tarifaire", "dialogue-plan") as dialogue:
        nom = ui.input("Nom").props(f"autofocus maxlength={LONGUEUR_NOM_PLAN}").classes("w-full").mark("plan-nom")
        type_plan = (
            ui.toggle(
                {TypePlanTarifaire.virtuel.value: "Virtuel", TypePlanTarifaire.journalier.value: "Journalier"},
                value=TypePlanTarifaire.virtuel.value,
                on_change=adapter,
            )
            .props("no-caps")
            .mark("plan-type")
        )
        explication = ui.label().classes("text-xs text-ardoise")
        source = ui.select(journaliers, value=initial).classes("w-full").mark("plan-source")
        variation = (
            ui.input("Variation", placeholder=_AIDE_VARIATION)
            .props(f'hint="{_AIDE_VARIATION}"')
            .classes("w-full")
            .mark("plan-variation")
        )
        adapter()
        _actions(dialogue, "Créer", creer)


def ouvrir_modification_plan(plan: PlanAffiche, terminer: Terminer) -> None:
    async def enregistrer() -> None:
        await run_io(
            modifier_plan,
            plan.id,
            nom=nom.value,
            variation=lire_variation(variation.value) if variation is not None else None,
        )
        dialogue.delete()
        await terminer("Plan modifié", plan.id)

    with _dialogue(f"Modifier « {plan.nom} »", "dialogue-plan") as dialogue:
        nom = ui.input("Nom", value=plan.nom).props(f"maxlength={LONGUEUR_NOM_PLAN}").classes("w-full").mark("plan-nom")
        variation = None
        if plan.variation is not None:
            variation = (
                ui.input(f"Variation par rapport à {plan.parent_nom}", value=str(plan.variation))
                .props(f'autofocus hint="{_AIDE_VARIATION}"')
                .classes("w-full")
                .mark("plan-variation")
            )
        _actions(dialogue, "Enregistrer", enregistrer)


def ouvrir_suppression_plan(plan: PlanAffiche, terminer: Terminer) -> None:
    async def supprimer() -> None:
        immediat = await run_io(supprimer_plan, plan.id)
        dialogue.delete()
        await terminer(
            "Plan supprimé" if immediat else "Le plan sera supprimé du Channel Manager à la synchronisation",
            None,
        )

    with _dialogue(f"Supprimer « {plan.nom} » ?", "dialogue-plan") as dialogue:
        ui.label(
            "Le plan n'a jamais été envoyé au Channel Manager : il disparaît tout de suite, avec ses prix."
            if plan.wubook_id is None
            else "Il reste sur le Channel Manager, et vous pouvez le restaurer ici, jusqu'à la prochaine "
            "synchronisation. Le Channel Manager refuse de supprimer un plan utilisé par un canal de vente."
        ).classes("text-sm text-slate-700")
        _actions(dialogue, "Supprimer", supprimer, couleur="negative")


# Prix


def ouvrir_saisie_groupee(
    plan: PlanAffiche, colonnes: list[ColonneTarif], debut: date, periode: tuple[date, date], terminer: Terminer
) -> None:
    modifiables = {colonne.chambre_id: colonne.nom for colonne in colonnes if not colonne.ancree}
    independantes = [colonne.chambre_id for colonne in colonnes if not colonne.ancree and colonne.suit is None]

    async def appliquer() -> None:
        if not chambres.value:
            raise TarifInvalide("Choisissez au moins une chambre")
        jours = [jour for jour, case in enumerate(cases_jours) if case.value]
        if not jours:
            raise TarifInvalide("Choisissez au moins un jour de la semaine")
        nb = await run_io(
            modifier_prix,
            plan.id,
            chambres.value,
            _lire_date(du),
            _lire_date(au),
            saisie.value,
            jours_semaine=jours,
            arrondir=arrondir.value,
        )
        dialogue.delete()
        await terminer(_pluriel_prix(nb or 0), plan.id)

    with _dialogue(f"Modifier plusieurs prix · {plan.nom}", "dialogue-saisie-groupee") as dialogue:
        bornes = f"type=date min={periode[0].isoformat()} max={periode[1].isoformat()}"
        with ui.element("div").classes("w-full grid grid-cols-2 gap-3"):
            du = ui.input("Du", value=debut.isoformat()).props(bornes).mark("groupe-du")
            au = ui.input("Au (inclus)", value=debut.isoformat()).props(bornes).mark("groupe-au")
        with ui.row().classes("w-full gap-x-3 gap-y-1 flex-wrap"):
            cases_jours = [
                ui.checkbox(nom[:3].capitalize(), value=True).props("dense").mark(f"groupe-jour-{jour}")
                for jour, nom in enumerate(JOURS)
            ]
        chambres = (
            ui.select(modifiables, value=independantes, multiple=True, label="Chambres")
            .props("use-chips")
            .classes("w-full")
            .mark("groupe-chambres")
        )
        if len(independantes) < len(modifiables):
            ui.label(
                "Les chambres qui en suivent une autre sont recalculées sans avoir à les choisir. "
                "Pour effacer leurs exceptions, choisissez-les et laissez le prix vide."
            ).classes("text-xs text-ardoise")
        saisie = (
            ui.input("Nouveau prix ou variation", placeholder="95, +10 ou -5 %")
            .props('hint="95 fixe le prix. +10 et -5 % partent du prix actuel, ou de celui de la chambre suivie."')
            .classes("w-full")
            .mark("groupe-saisie")
        )
        arrondir = ui.checkbox("Arrondir à l'euro").props("dense").classes("mt-2").mark("groupe-arrondir")
        _actions(dialogue, "Appliquer", appliquer)


def ouvrir_prix_plan_virtuel(
    plan: PlanAffiche,
    chambre_id: int,
    jour: date,
    proposition: PropositionPrix,
    terminer: Terminer,
    sur_annulation: Callable[[], None],
) -> None:
    async def modifier() -> None:
        prix = format_montant(proposition.prix_propose)
        await run_io(modifier_prix, proposition.plan_id, [chambre_id], jour, jour, prix)
        dialogue.delete()
        await terminer(f"Prix modifié dans {proposition.plan_nom}", plan.id)

    with _dialogue(f"Modifier le prix dans « {proposition.plan_nom} » ?", "dialogue-prix-virtuel") as dialogue:
        ui.label(
            f"« {plan.nom} » n'a pas de prix propre : il vaut {plan.parent_nom} {plan.variation}. "
            f"Pour obtenir {format_montant(proposition.prix_voulu)} €, le prix de {proposition.chambre_nom} "
            f"du {date_courte(jour)} passe de {format_montant(proposition.prix_actuel)} € à "
            f"{format_montant(proposition.prix_propose)} € dans {proposition.plan_nom}, "
            "et dans tous les plans qui en dérivent."
        ).classes("text-sm text-slate-700")
        _actions(dialogue, "Modifier le prix", modifier, sur_annulation=sur_annulation)


# Variations entre chambres


async def ouvrir_variations(plan: PlanAffiche, colonnes: list[ColonneTarif], terminer: Terminer) -> None:
    suivis = await run_io(variations_chambres, plan.id)
    if suivis is None:
        return
    modifiables = {colonne.chambre_id: colonne.nom for colonne in colonnes if not colonne.ancree}
    champs: dict[int, tuple[ui.select, ui.input]] = {}

    async def proposer(chambre_id: int) -> None:
        """Reprend l'écart déjà constaté entre les deux chambres : le cas courant ne change alors aucun prix."""
        reference, variation = champs[chambre_id]
        variation.set_visibility(reference.value is not None)
        if reference.value is not None:
            constatee = await run_io(suggerer_variation, plan.id, chambre_id, reference.value)
            variation.set_value(str(constatee))

    def lire(chambre_id: int) -> SuiviChambre:
        reference, variation = champs[chambre_id]
        try:
            return SuiviChambre(reference.value, lire_variation(variation.value))
        except TarifInvalide as erreur:
            raise TarifInvalide(f"{modifiables[chambre_id]} : {erreur}") from erreur

    async def enregistrer() -> None:
        voulus = {chambre_id: lire(chambre_id) for chambre_id, (ref, _) in champs.items() if ref.value is not None}
        nb = await run_io(definir_variations, plan.id, voulus, tous_les_plans=tous_les_plans.value)
        dialogue.delete()
        await terminer(f"Variations enregistrées. {_pluriel_prix(nb or 0)}", plan.id)

    def ligne(colonne: ColonneTarif) -> None:
        with ui.element("div").classes("w-full grid grid-cols-1 sm:grid-cols-[1fr_12rem_7rem] gap-2 items-center"):
            with ui.column().classes("gap-0 min-w-0"):
                ui.label(colonne.nom).classes("text-sm font-medium [overflow-wrap:anywhere]")
                ui.label(f"ID {colonne.wubook_id}").classes("text-xs text-ardoise")
            if colonne.ancree:
                ui.label(
                    f"Suit {colonne.suit or 'une autre chambre'} {colonne.variation or ''}, "
                    "réglé sur le Channel Manager"
                ).classes("text-xs text-ardoise sm:col-span-2")
                return
            suivi = suivis.get(colonne.chambre_id)
            choix = {None: "Prix indépendant"} | {
                chambre_id: f"= {nom}" for chambre_id, nom in modifiables.items() if chambre_id != colonne.chambre_id
            }
            reference = ui.select(
                choix,
                value=suivi.reference_id if suivi else None,
                on_change=lambda _, chambre_id=colonne.chambre_id: proposer(chambre_id),
            ).mark(f"variation-reference-{colonne.wubook_id}")
            variation = ui.input(value=str(suivi.variation) if suivi else "", placeholder="-8 ou +10 %").mark(
                f"variation-valeur-{colonne.wubook_id}"
            )
            variation.set_visibility(suivi is not None)
            champs[colonne.chambre_id] = (reference, variation)

    with _dialogue(f"Variations entre chambres · {plan.nom}", "dialogue-variations") as dialogue:
        ui.label(
            "Une chambre peut suivre le prix d'une autre : elle est recalculée chaque fois que cette autre chambre "
            "change, sauf les jours où vous avez saisi un prix à la main."
        ).classes("text-sm text-ardoise")
        with ui.column().classes("w-full gap-3 sm:gap-2"):
            for colonne in colonnes:
                ligne(colonne)
        tous_les_plans = (
            ui.checkbox("Appliquer aussi aux autres plans journaliers").props("dense").mark("variation-tous-les-plans")
        )
        _actions(dialogue, "Enregistrer", enregistrer)
