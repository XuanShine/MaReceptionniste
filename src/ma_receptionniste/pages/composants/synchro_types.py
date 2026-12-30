"""Dialogue de synchronisation des types de chambres : explique les différences avec WuBook et demande le sens."""

import logging
from collections.abc import Awaitable, Callable

from nicegui import ui

from ma_receptionniste.pages.composants.synchro_tarifs import TITRES_ORIGINE
from ma_receptionniste.tarifs import Origine
from ma_receptionniste.tenant import run_io
from ma_receptionniste.types_wubook import (
    ComparaisonTypes,
    EcartType,
    NatureEcartType,
    ResultatEnvoiTypes,
    SynchronisationImpossible,
    comparer_types,
    envoyer_types,
    message_envoi_interdit,
    telecharger_types,
)

_LOGGER = logging.getLogger(__name__)
_Operation = Callable[[ComparaisonTypes], ResultatEnvoiTypes | None]


def _resumer_ecarts(nb: int) -> str:
    return f"{nb} différence{'s' if nb > 1 else ''} avec le Channel Manager"


def _noms_uniques(ecarts: list[EcartType]) -> list[str]:
    return list(dict.fromkeys(ecart.nom for ecart in ecarts))


class _SynchronisationTypes:
    """Une section par origine, avec ses propres boutons et confirmation avant suppression."""

    def __init__(self, comparaison: ComparaisonTypes, terminer: Callable[[], Awaitable[None]]) -> None:
        self.page = ui.context.client
        self.comparaison = comparaison
        self.terminer = terminer
        self.interdit = message_envoi_interdit()
        self.decoches: set[str] = set()
        self.boutons: list[ui.button] = []
        self.en_cours = False
        with (
            self.page,
            ui.dialog().props("persistent").mark("dialogue-synchro-types") as self.dialogue,
            ui.card().classes("w-[46rem] max-w-[95vw] max-h-[90vh] flex-nowrap p-4 sm:p-5 gap-3"),
        ):
            ui.label("Synchroniser les types avec le Channel Manager").classes("text-lg font-semibold")
            self.contenu = ui.column().classes("w-full gap-4 overflow-y-auto flex-nowrap min-h-0")
            with ui.row().classes("w-full justify-end"):
                ui.button("Fermer", on_click=self.dialogue.delete).props("flat color=ardoise").mark(
                    "types-synchro-fermer"
                )
        self._remplir()
        self.dialogue.open()

    def _remplir(self, alerte: str = "") -> None:
        self.en_cours = False
        self.boutons.clear()
        self.contenu.clear()
        ecarts = self.comparaison.ecarts
        with self.contenu:
            if alerte:
                ui.label(alerte).classes("w-full text-sm rounded bg-warning-soft text-warning px-3 py-2").mark(
                    "types-synchro-alerte"
                )
            with ui.column().classes("w-full gap-1"):
                ui.label(f"{_resumer_ecarts(len(ecarts))}.").classes("text-sm text-slate-700")
                ui.label(
                    "Envoyer : le Channel Manager prend les valeurs d'ici. "
                    "Télécharger : les valeurs du Channel Manager remplacent celles d'ici, qui sont perdues."
                ).classes("text-xs text-ardoise")
                if self.interdit is not None:
                    ui.label(self.interdit).classes("text-xs text-warning font-medium").mark(
                        "types-synchro-envoi-interdit"
                    )
            for origine in Origine:
                if concernes := [ecart for ecart in ecarts if ecart.origine == origine]:
                    self._section(origine, concernes)

    def _section(self, origine: Origine, ecarts: list[EcartType]) -> None:
        cases: list[ui.checkbox] = []
        total = len(ecarts)

        def coches_telechargeables() -> set[str]:
            return {ecart.cle for ecart in ecarts if ecart.cle not in self.decoches and ecart.telechargeable}

        def coches_envoyables() -> set[str]:
            return {ecart.cle for ecart in ecarts if ecart.cle not in self.decoches and ecart.envoyable}

        def actualiser() -> None:
            nb = sum(1 for ecart in ecarts if ecart.cle not in self.decoches)
            nb_tel = len(coches_telechargeables())
            nb_env = len(coches_envoyables())
            toutes.set_text(f"{TITRES_ORIGINE[origine]} ({total if nb == total else f'{nb} sur {total}'})")
            toutes.set_value(nb == total)
            bouton_telecharger.set_text(f"Télécharger du Channel Manager ({nb_tel})")
            bouton_telecharger.set_enabled(nb_tel > 0 and not self.en_cours)
            bouton_envoyer.set_text(f"Envoyer vers le Channel Manager ({nb_env})")
            bouton_envoyer.set_enabled(nb_env > 0 and not self.en_cours and self.interdit is None)

        def cocher(cle: str, valeur: bool) -> None:
            self.decoches.discard(cle) if valeur else self.decoches.add(cle)
            actualiser()

        def tout_cocher(valeur: bool) -> None:
            if valeur != self.decoches.isdisjoint(ecart.cle for ecart in ecarts):
                for case in cases:
                    case.set_value(valeur)

        with ui.column().classes("w-full gap-1"):
            with ui.row().classes(
                "w-full items-center justify-between gap-2 flex-wrap sticky top-0 z-10 bg-white pb-1"
            ):
                toutes = (
                    ui.checkbox(on_change=lambda e: tout_cocher(bool(e.value)))
                    .props("dense")
                    .classes("font-semibold")
                    .mark(f"types-origine-{origine}")
                )
                with ui.row().classes("gap-2 flex-wrap"):
                    bouton_telecharger = ui.button(
                        "Télécharger du Channel Manager (0)",
                        icon="cloud_download",
                        on_click=lambda: self._demander_echange(
                            telecharger_types, coches_telechargeables(), bouton_telecharger, envoi=False
                        ),
                    )
                    bouton_telecharger.props("dense" if origine == Origine.wubook else "dense outline").classes(
                        "px-3"
                    ).mark(f"types-telecharger-{origine}")
                    self.boutons.append(bouton_telecharger)

                    bouton_envoyer = ui.button(
                        "Envoyer vers le Channel Manager (0)",
                        icon="cloud_upload",
                        on_click=lambda: self._demander_echange(
                            envoyer_types, coches_envoyables(), bouton_envoyer, envoi=True
                        ),
                    )
                    bouton_envoyer.props("dense" if origine == Origine.ici else "dense outline").classes("px-3").mark(
                        f"types-envoyer-{origine}"
                    )
                    self.boutons.append(bouton_envoyer)

            with ui.column().classes("w-full gap-0 pl-6 divide-y divide-slate-100"):
                for ecart in ecarts:
                    with ui.column().classes("w-full gap-0.5 py-1.5"):
                        cases.append(
                            ui.checkbox(
                                f"{ecart.nom} · {ecart.libelle}",
                                value=ecart.cle not in self.decoches,
                                on_change=lambda e, cle=ecart.cle: cocher(cle, bool(e.value)),
                            )
                            .props("dense")
                            .classes("text-sm [overflow-wrap:anywhere]")
                            .mark(f"ecart-type-{ecart.cle}")
                        )
                        with ui.column().classes("w-full gap-0.5 pl-7"):
                            with ui.row().classes("items-baseline gap-x-2 gap-y-0 text-xs tabular-nums flex-wrap"):
                                ui.label(f"Channel Manager : {ecart.wubook}").classes("text-ardoise")
                                ui.label("→").classes("text-ardoise")
                                ui.label(f"Ici : {ecart.ici}").classes("font-medium text-slate-800")
                                if ecart.envoyable and not ecart.telechargeable:
                                    ui.label("À envoyer seulement").classes("text-ardoise italic")
                                elif ecart.telechargeable and not ecart.envoyable:
                                    ui.label("À télécharger seulement").classes("text-ardoise italic")
                            if ecart.champ == "prix_defaut_centimes":
                                ui.label(
                                    "S'applique sur le Channel Manager à tous les jours sans prix dans les tarifs."
                                ).classes("text-xs text-ardoise")
                            if ecart.nature == NatureEcartType.creation:
                                ui.label(
                                    "Créé avec 0 chambre disponible sur le Channel Manager, "
                                    "jusqu'à l'envoi des disponibilités."
                                ).classes("text-xs text-ardoise")
        actualiser()

    async def _demander_echange(
        self,
        operation: _Operation,
        cles: set[str],
        bouton: ui.button,
        *,
        envoi: bool,
    ) -> None:
        if not cles or self.en_cours:
            return
        choisis = [ecart for ecart in self.comparaison.ecarts if ecart.cle in cles]
        if envoi:
            suppressions = [ecart for ecart in choisis if ecart.nature == NatureEcartType.suppression]
            if suppressions:
                self._confirmer_suppression(
                    titre="Supprimer sur le Channel Manager ?",
                    message="Cette suppression est définitive, ici et sur le Channel Manager.",
                    noms=_noms_uniques(suppressions),
                    action=lambda: self._echanger(operation, cles, bouton),
                )
                return
        else:
            disparitions = [ecart for ecart in choisis if ecart.nature == NatureEcartType.disparition]
            if disparitions:
                self._confirmer_suppression(
                    titre="Supprimer d'ici ?",
                    message="Cette suppression est définitive.",
                    noms=_noms_uniques(disparitions),
                    action=lambda: self._echanger(operation, cles, bouton),
                )
                return
        await self._echanger(operation, cles, bouton)

    def _confirmer_suppression(
        self,
        *,
        titre: str,
        message: str,
        noms: list[str],
        action: Callable[[], Awaitable[None]],
    ) -> None:
        with (
            self.page,
            ui.dialog().props("persistent") as confirmation,
            ui.card().classes("w-[28rem] max-w-[95vw] p-4 sm:p-5 gap-3"),
        ):
            ui.label(titre).classes("text-base font-semibold")
            ui.label(message).classes("text-sm text-slate-700")
            with ui.column().classes("w-full gap-0.5 pl-3"):
                for nom in noms:
                    ui.label(f"• {nom}").classes("text-sm font-medium")

            async def confirmer() -> None:
                confirmation.delete()
                if self.page.is_deleted:
                    return
                with self.page:
                    await action()

            with ui.row().classes("w-full justify-end gap-2 mt-1"):
                ui.button("Annuler", on_click=confirmation.delete).props("flat color=ardoise")
                ui.button("Supprimer", color="negative", on_click=confirmer).mark("types-confirmer-suppression")
        confirmation.open()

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
            _LOGGER.exception("Erreur inattendue pendant l'échange des types avec WuBook")
            alerte = "L'échange s'est arrêté sur une erreur inattendue. Vérifiez les différences qui restent."
        if self.page.is_deleted:
            return
        with self.page:
            alerte = alerte or _annoncer(resultat)
            relue = await run_io(comparer_types)
            await self.terminer()
            if self.dialogue.is_deleted:
                if alerte:
                    ui.notify(alerte, type="warning")
                return
            if relue is not None:
                self.comparaison = relue
            if len(self.comparaison) == 0:
                self.dialogue.delete()
            else:
                self._remplir(alerte)


async def ouvrir_synchronisation_types(terminer: Callable[[], Awaitable[None]]) -> ui.dialog | None:
    """Ouvre le dialogue s'il y a des différences. `terminer` recharge la page après chaque échange."""
    page = ui.context.client
    comparaison = await run_io(comparer_types)
    if comparaison is None or len(comparaison) == 0 or page.is_deleted:
        return None
    with page:
        return _SynchronisationTypes(comparaison, terminer).dialogue


def _annoncer(resultat: ResultatEnvoiTypes | None) -> str:
    if resultat is None:
        ui.notify("Valeurs du Channel Manager reprises", type="positive")
        return ""
    if resultat.non_retenus:
        return f"Le Channel Manager n'a pas gardé : {', '.join(resultat.non_retenus)}"
    ui.notify("Changements envoyés au Channel Manager et vérifiés", type="positive")
    return ""
