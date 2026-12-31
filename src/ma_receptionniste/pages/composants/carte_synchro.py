"""Carte de synchronisation commune aux écrans reliés au Channel Manager, et accueil sans données."""

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from nicegui import ui

from ma_receptionniste.models import LiaisonWubook
from ma_receptionniste.pages.layout import CHEMIN_INFORMATIONS_HOTEL, etat_vide
from ma_receptionniste.pages.theme import date_heure
from ma_receptionniste.tenant import run_io
from ma_receptionniste.types_wubook import SynchronisationImpossible

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class EtatSynchro:
    """Résumé de l'état de synchronisation affiché par la carte et l'écran d'accueil."""

    liaison: LiaisonWubook
    relie: bool
    nb_ecarts: int
    resume: str
    lue_le: datetime | None


def _liaison_initiale() -> LiaisonWubook:
    """Lit la liaison de l'hôtel déjà chargée sur la requête, sans accès synchrone à la base."""
    requete = getattr(ui.context.client, "request", None)
    ctx = getattr(requete.state, "auth_context", None) if requete is not None else None
    if ctx is not None and ctx.hotel is not None:
        return LiaisonWubook(ctx.hotel.wubook_liaison)
    return LiaisonWubook.aucune


class CarteSynchro:
    """Carte du haut avec téléchargement, bouton Synchroniser, état de la dernière lecture et erreurs.

    Les deux boutons sont créés une seule fois puis modifiés sur place pour ne pas perdre un clic pendant un
    rafraîchissement.
    """

    def __init__(
        self,
        *,
        infobulle: str,
        lire: Callable[[], Any],
        resumer_lecture: Callable[[Any], str],
        message_erreur: str,
        ouvrir_dialogue: Callable[[], Awaitable[ui.dialog | None]],
        recharger: Callable[[], Awaitable[None]],
    ) -> None:
        self.client = ui.context.client
        self._lire = lire
        self._resumer_lecture = resumer_lecture
        self._message_erreur = message_erreur
        self._ouvrir_dialogue = ouvrir_dialogue
        self._recharger = recharger
        self._liaison_initiale = _liaison_initiale()
        self._etat: EtatSynchro | None = None
        self.lecture_en_cours = False
        self.erreur_wubook = ""
        self._dialogue_synchro: ui.dialog | None = None
        self._ouverture_en_cours = False

        with (
            ui.card().props("flat bordered").classes("w-full min-w-0 rounded-lg px-3 sm:px-4 py-3 gap-2") as self.carte
        ):
            with ui.row().classes("w-full items-center gap-3 flex-wrap"):
                self.bouton_lire = (
                    ui.button(
                        "Télécharger depuis le Channel Manager",
                        icon="cloud_download",
                        on_click=lambda: self.lire(),
                    )
                    .props("outline")
                    .tooltip(infobulle)
                    .mark("lire-wubook")
                )
                self.bouton_synchro = ui.button("Synchroniser", icon="sync", on_click=self.synchroniser).mark(
                    "synchroniser"
                )
                self.zone_etat = ui.row().classes("items-center gap-2 no-wrap min-w-0")
            self.texte_erreur = (
                ui.label().classes("text-sm text-negative [overflow-wrap:anywhere]").mark("erreur-wubook")
            )
        self._rafraichir()

    def actualiser(self, etat: EtatSynchro) -> None:
        self._etat = etat
        self._rafraichir()

    def _rafraichir(self) -> None:
        if self.client.is_deleted:
            return
        liaison = self._etat.liaison if self._etat is not None else self._liaison_initiale
        visible = liaison != LiaisonWubook.aucune
        self.carte.set_visibility(visible)
        if not visible:
            return
        nb = self._etat.nb_ecarts if self._etat is not None else 0
        self.bouton_lire.set_enabled(self._etat is not None and self._etat.relie and not self.lecture_en_cours)
        # Grisé tant que tout est identique au Channel Manager.
        self.bouton_synchro.set_text(f"Synchroniser ({nb})" if nb else "Synchroniser")
        self.bouton_synchro.props(f"color={'primary' if nb else 'grey-5'}")
        self.bouton_synchro.set_enabled(nb > 0 and not self.lecture_en_cours)
        self.zone_etat.clear()
        with self.client, self.zone_etat:
            self._etat_wubook()
        self.texte_erreur.set_text(self.erreur_wubook)
        self.texte_erreur.set_visibility(bool(self.erreur_wubook))

    def _etat_wubook(self) -> None:
        if self.lecture_en_cours or self._etat is None:
            ui.spinner(size="sm")
            ui.label("Lecture du Channel Manager…" if self.lecture_en_cours else "Chargement…").classes(
                "text-sm text-ardoise"
            )
            return
        if self._etat.lue_le is None:
            return
        identique = self._etat.nb_ecarts == 0
        ui.icon("check_circle" if identique else "sync_problem", size="1.2rem").classes(
            "text-positive" if identique else "text-warning"
        )
        etat = "Identique au Channel Manager" if identique else self._etat.resume
        ui.label(f"{etat} · lu le {date_heure(self._etat.lue_le)}").classes("text-sm text-slate-700").mark(
            "etat-wubook"
        )

    async def lire(self, automatique: bool = False) -> None:
        if self.lecture_en_cours or self.client.is_deleted:
            return
        self.lecture_en_cours, self.erreur_wubook = True, ""
        with self.client:
            self._rafraichir()
            try:
                lecture = await run_io(self._lire)
            except SynchronisationImpossible as erreur:
                self.erreur_wubook = str(erreur)
            except Exception:
                _LOGGER.exception("Erreur inattendue pendant la lecture du Channel Manager")
                self.erreur_wubook = self._message_erreur
            else:
                if lecture is not None and not automatique and not self.client.is_deleted:
                    ui.notify(self._resumer_lecture(lecture), type="positive")
            finally:
                self.lecture_en_cours = False
        if self.client.is_deleted:
            return
        await self._recharger()

    async def synchroniser(self) -> None:
        """Un double clic n'ouvre qu'un seul dialogue."""
        if self._ouverture_en_cours or self.client.is_deleted:
            return
        if self._dialogue_synchro is not None and not self._dialogue_synchro.is_deleted:
            return
        self._ouverture_en_cours = True
        try:
            with self.client:
                self._dialogue_synchro = await self._ouvrir_dialogue()
        finally:
            self._ouverture_en_cours = False


def accueil_sans_donnees(etat: EtatSynchro, *, icone: str, phrase: str) -> None:
    """Tant que rien n'a été téléchargé, la page explique par où commencer."""
    with ui.card().props("flat bordered").classes("w-full rounded-lg p-0"):
        if etat.liaison == LiaisonWubook.aucune:
            etat_vide("cloud_off", "L'hôtel n'est pas relié au Channel Manager.")
        elif etat.relie:
            etat_vide(icone, phrase)
        elif etat.liaison == LiaisonWubook.compte_adherent:
            etat_vide("cloud_off", "La liaison Channel Manager de cet hôtel est momentanément indisponible.")
        else:
            etat_vide(
                "cloud_off",
                "L'hôtel n'est pas encore relié au Channel Manager.",
                "Renseigner le code établissement et la clé API",
                CHEMIN_INFORMATIONS_HOTEL,
            )
