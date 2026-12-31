"""Carte et dialogues super-administrateur pour le compte Stancer et le vendeur."""

from __future__ import annotations

from collections.abc import Callable

from nicegui import ui

from ma_receptionniste.administration import ErreurAdministration
from ma_receptionniste.auth import CHEMIN_CGV
from ma_receptionniste.compte_stancer import (
    EtatCompteStancer,
    Vendeur,
    enregistrer_cle_stancer,
    enregistrer_vendeur,
    tester_cle_stancer,
)
from ma_receptionniste.models import ModeEnvironnementPaiement
from ma_receptionniste.pages.layout import badge
from ma_receptionniste.pages.theme import date_heure
from ma_receptionniste.tenant import run_io

_CARTE_DIALOGUE = "w-[36rem] max-w-[94vw] max-h-[90dvh] overflow-y-auto p-4 sm:p-5 gap-4"


def afficher_carte_compte_stancer(
    etat: EtatCompteStancer,
    actualiser: Callable[[], object],
) -> None:
    if etat.enregistree and etat.mode == ModeEnvironnementPaiement.production:
        badge_cle = ("Mode réel", "positive")
    elif etat.enregistree and etat.mode == ModeEnvironnementPaiement.test:
        badge_cle = ("Mode test", "warning")
    else:
        badge_cle = ("Aucune clé", "ardoise")

    with (
        ui.card()
        .props("flat bordered")
        .classes("w-full max-w-full min-w-0 p-3 sm:p-4 gap-3")
        .mark("compte-stancer")
    ):
        with ui.row().classes("w-full items-center justify-between gap-3 flex-wrap"):
            with ui.column().classes("gap-0.5 flex-1 min-w-0"):
                with ui.row().classes("items-center gap-2 flex-wrap"):
                    ui.label("Compte Stancer").classes("text-base font-semibold")
                    badge(*badge_cle)
                    badge(
                        "Vendeur complet" if etat.vendeur.complet else "Vendeur à compléter",
                        "positive" if etat.vendeur.complet else "warning",
                    )
                if etat.enregistree and etat.modifie_le is not None:
                    ui.label(f"Enregistrée le {date_heure(etat.modifie_le)}").classes("text-xs text-ardoise")
                if not (etat.enregistree and etat.vendeur.complet):
                    ui.label(
                        "Les hôtels pourront s'abonner quand la clé et les informations du vendeur seront enregistrées."
                    ).classes("text-xs text-ardoise")
                if not etat.emails_possibles:
                    ui.label(
                        "Les abonnements restent fermés tant que l'envoi d'e-mails n'est pas configuré sur le serveur."
                    ).classes("text-xs text-ardoise").mark("stancer-emails-absents")
            with ui.row().classes("items-center gap-2 flex-wrap"):
                if etat.enregistree:
                    bouton_tester = (
                        ui.button("Tester la clé", icon="verified")
                        .props("outline no-caps")
                        .mark("tester-cle-stancer")
                    )

                    async def tester_cle() -> None:
                        client = bouton_tester.client
                        bouton_tester.props("loading")
                        try:
                            identite = await run_io(tester_cle_stancer)
                        except ErreurAdministration as erreur:
                            if not client.is_deleted:
                                with client:
                                    ui.notify(str(erreur), type="negative")
                            return
                        finally:
                            if not bouton_tester.is_deleted:
                                bouton_tester.props(remove="loading")
                        if identite is None or client.is_deleted:
                            return
                        libelle_mode = (
                            "mode réel" if identite.mode == ModeEnvironnementPaiement.production else "mode test"
                        )
                        with client:
                            ui.notify(f"Clé valide ({libelle_mode}, compte {identite.compte}).", type="positive")

                    bouton_tester.on_click(tester_cle)

                ui.button(
                    "Remplacer la clé" if etat.enregistree else "Enregistrer la clé",
                    icon="key",
                    on_click=lambda e=etat: _ouvrir_dialogue_cle_stancer(e.enregistree, actualiser),
                ).props("outline no-caps").mark("modifier-cle-stancer")
                ui.button(
                    "Informations du vendeur",
                    icon="storefront",
                    on_click=lambda v=etat.vendeur: _ouvrir_dialogue_vendeur(v, actualiser),
                ).props("outline no-caps").mark("modifier-vendeur")
                ui.link("Voir les CGV", CHEMIN_CGV, new_tab=True).classes(
                    "text-sm text-primary font-medium no-underline hover:underline px-1"
                )


def _ouvrir_dialogue_cle_stancer(
    deja_enregistree: bool,
    actualiser: Callable[[], object],
) -> None:
    titre = "Remplacer la clé Stancer" if deja_enregistree else "Enregistrer la clé Stancer"
    with ui.dialog().props("persistent") as dialogue, ui.card().classes(_CARTE_DIALOGUE):
        ui.label(titre).classes("text-lg font-semibold")
        cle_api = (
            ui.input("Clé secrète Stancer", password=True)
            .props("autocomplete=off")
            .classes("w-full")
            .mark("cle-stancer")
        )
        mot_de_passe = (
            ui.input("Votre mot de passe super-admin", password=True)
            .props("autocomplete=current-password")
            .classes("w-full")
            .mark("cle-stancer-mdp")
        )

        async def valider() -> None:
            client = dialogue.client
            bouton_valider.props("loading")
            try:
                await run_io(
                    enregistrer_cle_stancer,
                    cle_api.value or "",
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
                if not bouton_valider.is_deleted:
                    bouton_valider.props(remove="loading")
            if client.is_deleted:
                return
            with client:
                res = actualiser()
                if hasattr(res, "__await__"):
                    await res
                if not dialogue.is_deleted:
                    dialogue.delete()
                if not client.is_deleted:
                    ui.notify("Clé Stancer enregistrée.", type="positive")

        mot_de_passe.on("keydown.enter", valider)
        with ui.row().classes("w-full justify-end gap-2 flex-wrap"):
            ui.button("Annuler", on_click=dialogue.delete).props("flat no-caps")
            bouton_valider = ui.button("Enregistrer", on_click=valider).props("no-caps").mark("cle-stancer-valider")
    dialogue.open()


def _ouvrir_dialogue_vendeur(
    vendeur: Vendeur,
    actualiser: Callable[[], object],
) -> None:
    with ui.dialog().props("persistent") as dialogue, ui.card().classes(_CARTE_DIALOGUE):
        ui.label("Informations du vendeur").classes("text-lg font-semibold")
        denomination = (
            ui.input("Dénomination *", value=vendeur.denomination).classes("w-full").mark("vendeur-denomination")
        )
        with ui.element("div").classes("w-full grid grid-cols-1 sm:grid-cols-2 gap-2"):
            forme = (
                ui.input("Forme juridique", value=vendeur.forme_juridique)
                .classes("w-full min-w-0")
                .mark("vendeur-forme")
            )
            capital = ui.input("Capital", value=vendeur.capital).classes("w-full min-w-0").mark("vendeur-capital")
        adresse = (
            ui.textarea("Adresse *", value=vendeur.adresse)
            .props("autogrow rows=2")
            .classes("w-full")
            .mark("vendeur-adresse")
        )
        with ui.element("div").classes("w-full grid grid-cols-1 sm:grid-cols-2 gap-2"):
            siren = (
                ui.input("SIREN (9 chiffres) *", value=vendeur.siren)
                .classes("w-full min-w-0")
                .mark("vendeur-siren")
            )
            immatriculation = (
                ui.input("Immatriculation", value=vendeur.immatriculation)
                .classes("w-full min-w-0")
                .mark("vendeur-immatriculation")
            )
        tva = ui.input("Numéro de TVA *", value=vendeur.numero_tva).classes("w-full").mark("vendeur-tva")
        with ui.element("div").classes("w-full grid grid-cols-1 sm:grid-cols-2 gap-2"):
            email = (
                ui.input("E-mail *", value=vendeur.email)
                .props("type=email")
                .classes("w-full min-w-0")
                .mark("vendeur-email")
            )
            telephone = (
                ui.input("Téléphone", value=vendeur.telephone)
                .classes("w-full min-w-0")
                .mark("vendeur-telephone")
            )
        mot_de_passe = (
            ui.input("Votre mot de passe super-admin", password=True)
            .props("autocomplete=current-password")
            .classes("w-full")
            .mark("vendeur-mdp")
        )

        async def valider() -> None:
            client = dialogue.client
            bouton_valider.props("loading")
            nouveau = Vendeur(
                denomination=denomination.value or "",
                forme_juridique=forme.value or "",
                capital=capital.value or "",
                adresse=adresse.value or "",
                siren=siren.value or "",
                immatriculation=immatriculation.value or "",
                numero_tva=tva.value or "",
                email=email.value or "",
                telephone=telephone.value or "",
            )
            try:
                await run_io(
                    enregistrer_vendeur,
                    nouveau,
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
                if not bouton_valider.is_deleted:
                    bouton_valider.props(remove="loading")
            if client.is_deleted:
                return
            with client:
                res = actualiser()
                if hasattr(res, "__await__"):
                    await res
                if not dialogue.is_deleted:
                    dialogue.delete()
                if not client.is_deleted:
                    ui.notify("Informations du vendeur enregistrées.", type="positive")

        mot_de_passe.on("keydown.enter", valider)
        with ui.row().classes("w-full justify-end gap-2 flex-wrap"):
            ui.button("Annuler", on_click=dialogue.delete).props("flat no-caps")
            bouton_valider = ui.button("Enregistrer", on_click=valider).props("no-caps").mark("vendeur-valider")
    dialogue.open()
