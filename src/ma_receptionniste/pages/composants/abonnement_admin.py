"""Dialogue super-administrateur en lecture seule de l'abonnement d'un hôtel."""

from __future__ import annotations

from nicegui import ui

from ma_receptionniste.abonnements import ErreurAbonnement, lire_abonnement_admin
from ma_receptionniste.administration import ErreurAdministration, ResumeHotelAdmin
from ma_receptionniste.facturation import format_euros
from ma_receptionniste.models import (
    ActivationChannelManager,
    ModeEnvironnementPaiement,
    StatutPaiementAbonnement,
    TypePaiementAbonnement,
)
from ma_receptionniste.pages.abonnement import (
    BADGES_STATUT_ABONNEMENT,
    afficher_tableau_paiements,
    libelle_carte,
)
from ma_receptionniste.pages.layout import badge
from ma_receptionniste.pages.theme import date_courte
from ma_receptionniste.tenant import run_io

_CARTE_DIALOGUE = "w-[44rem] max-w-[95vw] max-h-[90dvh] overflow-y-auto p-4 sm:p-5 gap-4"

_BADGES_ACTIVATION_ADMIN: dict[ActivationChannelManager, tuple[str, str]] = {
    ActivationChannelManager.a_faire: ("À faire", "ardoise"),
    ActivationChannelManager.en_cours: ("En cours", "primary"),
    ActivationChannelManager.active: ("Activé", "positive"),
    ActivationChannelManager.a_verifier: ("À vérifier", "warning"),
}


def _champ_info(titre: str, valeur: str) -> None:
    with ui.column().classes("gap-0 min-w-0"):
        ui.label(titre).classes("text-xs text-ardoise")
        ui.label(valeur).classes("text-sm font-medium text-slate-900 [overflow-wrap:anywhere]")


async def ouvrir_abonnement_admin(hotel: ResumeHotelAdmin) -> None:
    client = ui.context.client
    try:
        vue = await run_io(lire_abonnement_admin, hotel.id)
    except (ErreurAdministration, ErreurAbonnement) as erreur:
        if not client.is_deleted:
            with client:
                ui.notify(str(erreur), type="negative")
        return
    if vue is None or client.is_deleted:
        return

    with client, ui.dialog().mark("dialogue-abonnement-admin") as dialogue, ui.card().classes(_CARTE_DIALOGUE):
        with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
            ui.label(f"Abonnement de {hotel.nom}").classes("text-lg font-semibold [overflow-wrap:anywhere]")
            with ui.row().classes("items-center gap-1.5 flex-wrap"):
                if vue.statut is not None:
                    badge(*BADGES_STATUT_ABONNEMENT[vue.statut])
                else:
                    badge("Aucun abonnement actif", "ardoise")
                if vue.mode == ModeEnvironnementPaiement.test:
                    badge("Mode test", "warning")

        # Dates, carte, chambres et installation
        with ui.element("div").classes("w-full grid grid-cols-1 sm:grid-cols-2 gap-3"):
            mot_chambre = "chambre" if vue.nb_chambres == 1 else "chambres"
            _champ_info(
                "Mensualité estimée",
                f"{vue.nb_chambres} {mot_chambre} — {format_euros(vue.mensualite_ht_centimes)} HT "
                f"({format_euros(vue.mensualite_ttc_centimes)} TTC)",
            )
            carte_txt = (
                libelle_carte(vue.carte_derniers_chiffres, vue.carte_expiration)
                if vue.statut is not None
                else "—"
            )
            _champ_info("Carte enregistrée", carte_txt)

            if vue.essai_debute_le is not None or vue.essai_fin_le is not None:
                debut = date_courte(vue.essai_debute_le) or "—"
                fin = date_courte(vue.essai_fin_le) or "—"
                _champ_info("Période d'essai", f"du {debut} au {fin}")
            if vue.prochain_debit_le is not None:
                _champ_info("Prochain débit", date_courte(vue.prochain_debit_le))
            if vue.fin_service_le is not None:
                _champ_info("Fin de service", date_courte(vue.fin_service_le))

            if vue.installation_remboursee:
                ligne_install = next(
                    (
                        p
                        for p in vue.paiements
                        if p.type_paiement == TypePaiementAbonnement.installation
                        and p.statut == StatutPaiementAbonnement.rembourse
                    ),
                    None,
                )
                date_remb = ligne_install.rembourse_le if ligne_install is not None else None
                install_txt = (
                    f"Remboursée le {date_courte(date_remb)}" if date_remb is not None else "Remboursée"
                )
            elif vue.installation_demandee:
                install_txt = "Demandée (à faire / non remboursée)"
            else:
                install_txt = "Non demandée"
            _champ_info("Installation", install_txt)

        # Activation Channel Manager (avec message technique complet pour le super-admin)
        if vue.activation is not None or vue.activation_message:
            ui.separator()
            with ui.column().classes("w-full gap-2 min-w-0"):
                with ui.row().classes("items-center gap-2 flex-wrap"):
                    ui.label("Activation Channel Manager").classes("text-sm font-semibold")
                    if vue.activation is not None:
                        badge(*_BADGES_ACTIVATION_ADMIN[vue.activation])
                if vue.activation_message:
                    ui.label(vue.activation_message).classes(
                        "w-full text-xs text-slate-700 rounded bg-slate-50 border border-slate-200 "
                        "px-3 py-2 [overflow-wrap:anywhere]"
                    ).mark("activation-message-admin")

        ui.separator()

        # Paiements avec liens factures/avoirs super-admin
        with ui.column().classes("w-full gap-2 min-w-0"):
            ui.label("Paiements et factures").classes("text-sm font-semibold")
            afficher_tableau_paiements(
                vue.paiements,
                prefixe_pdf=f"/admin/hotels/{hotel.id}/abonnement",
            )

        with ui.row().classes("w-full justify-end"):
            ui.button("Fermer", on_click=dialogue.delete).props("flat no-caps")
    dialogue.open()
