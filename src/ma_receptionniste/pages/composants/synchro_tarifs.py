"""Dialogue de synchronisation des tarifs : explique les différences avec WuBook et demande qui a raison."""

import logging
from collections.abc import Awaitable, Callable

from nicegui import ui

from ma_receptionniste.tarifs import Origine
from ma_receptionniste.tarifs_wubook import (
    Comparaison,
    GroupeEcarts,
    PeriodeEcart,
    ResultatEnvoi,
    SynchronisationImpossible,
    comparer,
    envoyer,
    message_envoi_interdit,
    telecharger,
)
from ma_receptionniste.tenant import run_io

_LOGGER = logging.getLogger(__name__)

TITRES_ORIGINE = {
    Origine.ici: "Modifié ici",
    Origine.wubook: "Modifié sur le Channel Manager",
    Origine.deux: "Modifié des deux côtés",
}
_PERIODES_VISIBLES = 3

_Operation = Callable[[Comparaison], ResultatEnvoi | None]


def resumer_comparaison(comparaison: Comparaison) -> str:
    """« 12 prix et 1 plan tarifaire diffèrent de WuBook »"""
    nb_prix, nb_plans = len(comparaison.prix), len({ecart.plan_id for ecart in comparaison.plans})
    morceaux = [f"{nb_prix} prix"] if nb_prix else []
    if nb_plans:
        morceaux.append(f"{nb_plans} plan{'s' if nb_plans > 1 else ''} tarifaire{'s' if nb_plans > 1 else ''}")
    verbe = "diffère" if nb_prix + nb_plans == 1 else "diffèrent"
    return f"{' et '.join(morceaux)} {verbe} du Channel Manager"


def _periodes(periodes: tuple[PeriodeEcart, ...]) -> None:
    def ligne(periode: PeriodeEcart) -> None:
        with ui.row().classes("items-baseline gap-x-2 gap-y-0 text-xs tabular-nums"):
            if periode.libelle:
                ui.label(periode.libelle).classes("text-ardoise w-44")
            ui.label(f"Channel Manager : {periode.wubook}").classes("text-ardoise")
            ui.label("→").classes("text-ardoise")
            ui.label(f"Ici : {periode.ici}").classes("font-medium text-slate-800")

    def tout_afficher() -> None:
        suite.delete()
        with contenu:
            for periode in periodes[_PERIODES_VISIBLES:]:
                ligne(periode)

    with ui.column().classes("w-full gap-0.5") as contenu:
        for periode in periodes[:_PERIODES_VISIBLES]:
            ligne(periode)
        if len(periodes) > _PERIODES_VISIBLES:
            nb = len(periodes) - _PERIODES_VISIBLES
            suite = ui.button(
                f"Voir {nb} période{'s' if nb > 1 else ''} de plus",
                on_click=tout_afficher,
            ).props("flat dense size=sm")


class _Synchronisation:
    """Une section par origine, avec ses propres boutons.

    Envoyer ce qui a été modifié ici ne peut donc pas écraser au passage ce qui a été modifié sur WuBook.
    """

    def __init__(self, comparaison: Comparaison, terminer: Callable[[], Awaitable[None]]) -> None:
        self.page = ui.context.client
        self.comparaison = comparaison
        self.terminer = terminer
        self.interdit = message_envoi_interdit()
        # Gardé d'un échange à l'autre : ce qui a été décoché ne part jamais par mégarde.
        self.decoches: set[str] = set()
        self.boutons: list[ui.button] = []
        self.en_cours = False
        # Rattaché à la page : recharger le bouton qui l'a ouvert ne doit pas fermer le dialogue.
        with (
            self.page,
            ui.dialog().props("persistent").mark("dialogue-synchro") as self.dialogue,
            ui.card().classes("w-[46rem] max-w-[95vw] max-h-[90vh] flex-nowrap p-4 sm:p-5 gap-3"),
        ):
            ui.label("Synchroniser avec le Channel Manager").classes("text-lg font-semibold")
            self.contenu = ui.column().classes("w-full gap-4 overflow-y-auto flex-nowrap min-h-0")
            with ui.row().classes("w-full justify-end"):
                ui.button("Fermer", on_click=self.dialogue.delete).props("flat color=ardoise").mark("synchro-fermer")
        self._remplir()
        self.dialogue.open()

    def _remplir(self, alerte: str = "") -> None:
        self.en_cours = False
        self.boutons.clear()
        self.contenu.clear()
        groupes = self.comparaison.groupes()
        with self.contenu:
            if alerte:
                ui.label(alerte).classes("w-full text-sm rounded bg-warning-soft text-warning px-3 py-2").mark(
                    "synchro-alerte"
                )
            with ui.column().classes("w-full gap-1"):
                ui.label(f"{resumer_comparaison(self.comparaison)}.").classes("text-sm text-slate-700")
                ui.label(
                    "Envoyer : le Channel Manager prend les valeurs d'ici. "
                    "Télécharger : les valeurs du Channel Manager remplacent celles d'ici, qui sont perdues."
                ).classes("text-xs text-ardoise")
                if self.interdit is not None:
                    ui.label(self.interdit).classes("text-xs text-warning font-medium").mark("synchro-envoi-interdit")
            for origine in Origine:
                if concernes := [groupe for groupe in groupes if groupe.origine == origine]:
                    self._section(origine, concernes)

    def _section(self, origine: Origine, groupes: list[GroupeEcarts]) -> None:
        cases: list[ui.checkbox] = []
        total = sum(groupe.nb for groupe in groupes)

        def coches() -> set[str]:
            return {groupe.cle for groupe in groupes} - self.decoches

        def actualiser() -> None:
            nb = sum(groupe.nb for groupe in groupes if groupe.cle not in self.decoches)
            toutes.set_text(f"{TITRES_ORIGINE[origine]} ({total if nb == total else f'{nb} sur {total}'})")
            toutes.set_value(nb == total)
            bouton_telecharger.set_enabled(nb > 0 and not self.en_cours)
            bouton_envoyer.set_enabled(nb > 0 and not self.en_cours and self.interdit is None)

        def cocher(cle: str, valeur: bool) -> None:
            self.decoches.discard(cle) if valeur else self.decoches.add(cle)
            actualiser()

        def tout_cocher(valeur: bool) -> None:
            # Sans effet quand la case ne fait que refléter celles du dessous.
            if valeur != self.decoches.isdisjoint(groupe.cle for groupe in groupes):
                for case in cases:
                    case.set_value(valeur)

        def bouton(libelle: str, icone: str, operation: _Operation, marque: str, *, conseille: bool) -> ui.button:
            cree = ui.button(libelle, icon=icone, on_click=lambda: self._echanger(operation, coches(), cree))
            cree.props("dense" if conseille else "dense outline").classes("px-3").mark(f"{marque}-{origine}")
            self.boutons.append(cree)
            return cree

        with ui.column().classes("w-full gap-1"):
            with ui.row().classes(
                "w-full items-center justify-between gap-2 flex-wrap sticky top-0 z-10 bg-white pb-1"
            ):
                toutes = (
                    ui.checkbox(on_change=lambda e: tout_cocher(bool(e.value)))
                    .props("dense")
                    .classes("font-semibold")
                    .mark(f"origine-{origine}")
                )
                with ui.row().classes("gap-2 flex-wrap"):
                    bouton_telecharger = bouton(
                        "Télécharger du Channel Manager",
                        "cloud_download",
                        telecharger,
                        "synchro-telecharger",
                        conseille=origine == Origine.wubook,
                    )
                    bouton_envoyer = bouton(
                        "Envoyer vers le Channel Manager",
                        "cloud_upload",
                        envoyer,
                        "synchro-envoyer",
                        conseille=origine == Origine.ici,
                    )
            with ui.column().classes("w-full gap-0 pl-6 divide-y divide-slate-100"):
                for groupe in groupes:
                    nuits = f" · {groupe.nb} nuit{'s' if groupe.nb > 1 else ''}" if groupe.periodes[0].libelle else ""
                    with ui.column().classes("w-full gap-0.5 py-1.5"):
                        cases.append(
                            ui.checkbox(
                                f"{groupe.plan} · {groupe.objet}{nuits}",
                                value=groupe.cle not in self.decoches,
                                on_change=lambda e, cle=groupe.cle: cocher(cle, bool(e.value)),
                            )
                            .props("dense")
                            .classes("text-sm [overflow-wrap:anywhere]")
                            .mark(f"ecart-{groupe.cle}")
                        )
                        with ui.element("div").classes("w-full pl-7"):
                            _periodes(groupe.periodes)
        actualiser()

    async def _echanger(self, operation: _Operation, cles: set[str], bouton: ui.button) -> None:
        self.en_cours = True
        for autre in self.boutons:
            autre.disable()
        bouton.props("loading")
        resultat, alerte = None, ""
        try:
            resultat = await run_io(operation, self.comparaison.restreindre(cles))
        except SynchronisationImpossible as erreur:
            alerte = str(erreur)
        except Exception:
            _LOGGER.exception("Erreur inattendue pendant l'échange de tarifs avec WuBook")
            alerte = "L'échange s'est arrêté sur une erreur inattendue. Vérifiez les différences qui restent."
        if self.page.is_deleted:
            return
        with self.page:
            alerte = alerte or _annoncer(resultat)
            relue = await run_io(comparer)
            await self.terminer()
            if self.dialogue.is_deleted:
                # Fermé pendant l'échange, qui est allé jusqu'au bout.
                if alerte:
                    ui.notify(alerte, type="warning")
                return
            if relue is not None:
                self.comparaison = relue
            if len(self.comparaison) == 0:
                self.dialogue.delete()
            else:
                self._remplir(alerte)


async def ouvrir_synchronisation(terminer: Callable[[], Awaitable[None]]) -> ui.dialog | None:
    """Ouvre le dialogue s'il y a des différences. `terminer` recharge la page après chaque échange."""
    comparaison = await run_io(comparer)
    if comparaison is None or len(comparaison) == 0:
        return None
    return _Synchronisation(comparaison, terminer).dialogue


def _annoncer(resultat: ResultatEnvoi | None) -> str:
    """Affiche le résultat et renvoie l'alerte à garder dans le dialogue s'il reste ouvert."""
    if resultat is None:
        ui.notify("Valeurs du Channel Manager reprises", type="positive")
        return ""
    if resultat.nb_non_retenus:
        nb = resultat.nb_non_retenus
        return (
            f"Le Channel Manager n'a pas gardé {nb} prix envoyé{'s' if nb > 1 else ''}. "
            "Sa valeur est affichée ci-dessous."
        )
    ui.notify("Changements envoyés au Channel Manager et vérifiés", type="positive")
    return ""
