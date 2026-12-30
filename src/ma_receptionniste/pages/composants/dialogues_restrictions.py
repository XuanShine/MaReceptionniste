"""Dialogues de la page Restrictions : plans de restrictions et saisie des règles."""

from datetime import date

from nicegui import ui

from ma_receptionniste.models import Restrictions, TypePlanRestriction
from ma_receptionniste.pages.composants.dialogues_tarifs import Terminer, actions, dialogue, lire_date
from ma_receptionniste.pages.theme import JOURS, date_courte
from ma_receptionniste.restrictions import (
    NUITS_MAXI,
    ColonneRestriction,
    PlanRestrictionAffiche,
    RestrictionInvalide,
    creer_plan_restriction,
    modifier_plan_restriction,
    modifier_restrictions,
    supprimer_plan_restriction,
)
from ma_receptionniste.tarifs import LONGUEUR_NOM_PLAN
from ma_receptionniste.tenant import run_io

_AIDE_ARRIVEE = "S'applique seulement aux séjours qui commencent ce jour-là."

_CHAMPS_NUITS = (
    ("sejour_mini", "Séjour minimum", "0 = aucune limite"),
    ("sejour_mini_arrivee", "Séjour minimum à l'arrivée", f"{_AIDE_ARRIVEE} 0 = aucune limite."),
    ("sejour_maxi", "Séjour maximum", "0 = aucune limite"),
    ("sejour_maxi_arrivee", "Séjour maximum à l'arrivée", f"{_AIDE_ARRIVEE} 0 = aucune limite."),
)

_CHAMPS_FERMETURES = (
    ("ferme", "Vente"),
    ("ferme_arrivee", "Arrivée"),
    ("ferme_depart", "Départ"),
)


def _pluriel_jours(nb: int) -> str:
    if nb == 0:
        return "Aucun jour modifié"
    return f"{nb} jour{'s' if nb > 1 else ''} modifié{'s' if nb > 1 else ''}"


def _lire_nuits(valeur: object, *, obligatoire: bool) -> int | None:
    if valeur is None or valeur == "":
        return 0 if obligatoire else None
    if isinstance(valeur, bool):
        raise RestrictionInvalide("Indiquez un nombre entier de nuits")
    if isinstance(valeur, int):
        entier = valeur
    elif isinstance(valeur, float):
        if not valeur.is_integer():
            raise RestrictionInvalide("Indiquez un nombre entier de nuits")
        entier = int(valeur)
    elif isinstance(valeur, str):
        try:
            nombre = float(valeur.replace(",", "."))
        except ValueError as erreur:
            raise RestrictionInvalide("Indiquez un nombre entier de nuits") from erreur
        if not nombre.is_integer():
            raise RestrictionInvalide("Indiquez un nombre entier de nuits")
        entier = int(nombre)
    else:
        raise RestrictionInvalide("Indiquez un nombre entier de nuits")
    if not 0 <= entier <= NUITS_MAXI:
        raise RestrictionInvalide(f"Un nombre de nuits doit être compris entre 0 et {NUITS_MAXI}")
    return entier


class _ChampsRestrictions:
    """Champs de règles partagés entre les plans fixes et la saisie du calendrier."""

    def __init__(
        self,
        *,
        valeurs: Restrictions | None = None,
        avec_inchange: bool = False,
        inclure_maxi_arrivee: bool = True,
    ) -> None:
        self._avec_inchange = avec_inchange
        self._nuits: dict[str, ui.number] = {}
        self._fermetures: dict[str, ui.toggle] = {}

        # L'aide peut tenir sur deux lignes : l'écart vertical l'empêche de toucher le champ du dessous.
        with ui.element("div").classes("w-full grid grid-cols-1 sm:grid-cols-2 gap-x-3 gap-y-6 pb-2"):
            for cle, libelle, aide in _CHAMPS_NUITS:
                if cle == "sejour_maxi_arrivee" and not inclure_maxi_arrivee:
                    continue
                if valeurs is not None:
                    initial: int | None = getattr(valeurs, cle)
                else:
                    initial = None if avec_inchange else 0
                self._nuits[cle] = (
                    ui.number(
                        libelle,
                        value=initial,
                        min=0,
                        max=NUITS_MAXI,
                        step=1,
                        placeholder="Ne pas changer" if avec_inchange else None,
                    )
                    .props(f'stack-label hint="{aide}"')
                    .classes("w-full")
                    .mark(f"restriction-{cle}")
                )

        options: dict[bool | None, str] = (
            {None: "Ne pas changer", False: "Ouvert", True: "Fermé"}
            if avec_inchange
            else {False: "Ouvert", True: "Fermé"}
        )
        with ui.column().classes("w-full gap-2 mt-1"):
            for cle, libelle in _CHAMPS_FERMETURES:
                if valeurs is not None:
                    etat_initial: bool | None = getattr(valeurs, cle)
                else:
                    etat_initial = None if avec_inchange else False
                with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                    ui.label(libelle).classes("text-sm text-slate-700")
                    self._fermetures[cle] = (
                        ui.toggle(options, value=etat_initial).props("no-caps dense").mark(f"restriction-{cle}")
                    )

    def lire_changements(self) -> dict[str, int | bool]:
        changements: dict[str, int | bool] = {}
        obligatoire = not self._avec_inchange
        for cle, champ in self._nuits.items():
            entier = _lire_nuits(champ.value, obligatoire=obligatoire)
            if entier is not None:
                changements[cle] = entier
        for cle, champ in self._fermetures.items():
            if champ.value is not None:
                changements[cle] = bool(champ.value)
        return changements

    def lire_restrictions(self) -> Restrictions:
        return Restrictions(**self.lire_changements())  # type: ignore[arg-type]


# Plans de restrictions


def ouvrir_nouveau_plan_restriction(terminer: Terminer) -> None:
    async def creer() -> None:
        type_choisi = TypePlanRestriction(type_plan.value)
        regles = champs.lire_restrictions() if type_choisi == TypePlanRestriction.fixe else None
        plan_id = await run_io(creer_plan_restriction, nom.value, type_choisi, regles=regles)
        if plan_id is None:
            return
        dlg.delete()
        await terminer("Plan créé ici. Synchronisez pour le créer sur le Channel Manager.", plan_id)

    def adapter() -> None:
        est_fixe = type_plan.value == TypePlanRestriction.fixe.value
        bloc_regles.set_visibility(est_fixe)
        explication.set_text(
            "Les mêmes règles tous les jours et pour toutes les chambres."
            if est_fixe
            else "Une valeur par chambre et par jour, dans un calendrier."
        )

    with dialogue("Nouveau plan de restrictions", "dialogue-plan-restriction") as dlg:
        nom = ui.input("Nom").props(f"autofocus maxlength={LONGUEUR_NOM_PLAN}").classes("w-full").mark("plan-nom")
        type_plan = (
            ui.toggle(
                {TypePlanRestriction.journalier.value: "Au jour le jour", TypePlanRestriction.fixe.value: "Fixe"},
                value=TypePlanRestriction.journalier.value,
                on_change=adapter,
            )
            .props("no-caps")
            .mark("plan-type")
        )
        explication = ui.label().classes("text-xs text-ardoise")
        with ui.column().classes("w-full gap-3") as bloc_regles:
            champs = _ChampsRestrictions(avec_inchange=False, inclure_maxi_arrivee=False)
        adapter()
        actions(dlg, "Créer", creer, erreur_attendue=RestrictionInvalide)


def ouvrir_modification_plan_restriction(plan: PlanRestrictionAffiche, terminer: Terminer) -> None:
    async def enregistrer() -> None:
        regles = champs.lire_restrictions() if champs is not None else None
        await run_io(modifier_plan_restriction, plan.id, nom=nom.value, regles=regles)
        dlg.delete()
        await terminer("Plan modifié", plan.id)

    with dialogue(f"Modifier « {plan.nom} »", "dialogue-plan-restriction") as dlg:
        nom = ui.input("Nom", value=plan.nom).props(f"maxlength={LONGUEUR_NOM_PLAN}").classes("w-full").mark("plan-nom")
        champs: _ChampsRestrictions | None = None
        if plan.type_plan == TypePlanRestriction.fixe:
            existantes = plan.regles or Restrictions()
            champs = _ChampsRestrictions(
                valeurs=existantes,
                avec_inchange=False,
                inclure_maxi_arrivee=bool(existantes.sejour_maxi_arrivee),
            )
        actions(dlg, "Enregistrer", enregistrer, erreur_attendue=RestrictionInvalide)


def ouvrir_suppression_plan_restriction(plan: PlanRestrictionAffiche, terminer: Terminer) -> None:
    async def supprimer() -> None:
        immediat = await run_io(supprimer_plan_restriction, plan.id)
        if immediat is None:
            return
        dlg.delete()
        await terminer(
            "Plan supprimé" if immediat else "Le plan sera supprimé du Channel Manager à la synchronisation",
            None,
        )

    with dialogue(f"Supprimer « {plan.nom} » ?", "dialogue-plan-restriction") as dlg:
        ui.label(
            "Le plan n'a jamais été envoyé au Channel Manager : il disparaît tout de suite, avec ses restrictions."
            if plan.wubook_id is None
            else "Il reste sur le Channel Manager, et vous pouvez le restaurer ici, jusqu'à la prochaine "
            "synchronisation. Le Channel Manager refuse de supprimer un plan utilisé par un canal de vente."
        ).classes("text-sm text-slate-700")
        actions(dlg, "Supprimer", supprimer, couleur="negative", erreur_attendue=RestrictionInvalide)


# Saisie du calendrier


def ouvrir_saisie_restrictions(
    plan: PlanRestrictionAffiche,
    colonnes: list[ColonneRestriction],
    periode: tuple[date, date],
    terminer: Terminer,
    *,
    debut: date,
    chambre_id: int | None = None,
    valeurs: Restrictions | None = None,
) -> None:
    toutes_chambres = {colonne.chambre_id: colonne.nom for colonne in colonnes}
    chambres_initiales = (
        [chambre_id] if chambre_id is not None and chambre_id in toutes_chambres else list(toutes_chambres)
    )
    titre = (
        f"Restrictions · {toutes_chambres[chambre_id]} · {date_courte(debut)}"
        if chambre_id is not None and chambre_id in toutes_chambres
        else f"Modifier plusieurs jours · {plan.nom}"
    )

    async def appliquer() -> None:
        if not chambres.value:
            raise RestrictionInvalide("Choisissez au moins une chambre")
        jours = [jour for jour, case in enumerate(cases_jours) if case.value]
        if not jours:
            raise RestrictionInvalide("Choisissez au moins un jour de la semaine")
        changements = champs.lire_changements()
        nb = await run_io(
            modifier_restrictions,
            plan.id,
            chambres.value,
            lire_date(du, erreur_attendue=RestrictionInvalide),
            lire_date(au, erreur_attendue=RestrictionInvalide),
            changements,
            jours_semaine=jours,
        )
        if nb is None:
            return
        dlg.delete()
        await terminer(_pluriel_jours(nb), plan.id)

    with dialogue(titre, "dialogue-saisie-restrictions") as dlg:
        bornes = f"type=date min={periode[0].isoformat()} max={periode[1].isoformat()}"
        with ui.element("div").classes("w-full grid grid-cols-2 gap-3"):
            du = ui.input("Du", value=debut.isoformat()).props(bornes).mark("restrictions-du")
            au = ui.input("Au (inclus)", value=debut.isoformat()).props(bornes).mark("restrictions-au")
        with ui.row().classes("w-full gap-x-3 gap-y-1 flex-wrap"):
            cases_jours = [
                ui.checkbox(nom[:3].capitalize(), value=True).props("dense").mark(f"restrictions-jour-{jour}")
                for jour, nom in enumerate(JOURS)
            ]
        chambres = (
            ui.select(toutes_chambres, value=chambres_initiales, multiple=True, label="Chambres")
            .props("use-chips")
            .classes("w-full")
            .mark("restrictions-chambres")
        )
        champs = _ChampsRestrictions(valeurs=valeurs, avec_inchange=True, inclure_maxi_arrivee=True)
        actions(dlg, "Appliquer", appliquer, erreur_attendue=RestrictionInvalide)
