"""Composant Paramètres → Taxe de séjour (catalogue des tarifs et périodes)."""

from datetime import date, datetime

from nicegui import ui

from ma_receptionniste.facturation import centimes, format_euros
from ma_receptionniste.models import LIBELLES_MODE_CALCUL_TAXE, ModeCalculTaxeSejour
from ma_receptionniste.pages.layout import badge, etat_vide
from ma_receptionniste.pages.theme import date_courte
from ma_receptionniste.taxes_sejour import (
    TaxeSejourInvalide,
    creer_taxe_sejour,
    definir_taxe_sejour_active,
    lister_taxes_sejour,
    modifier_taxe_sejour,
    supprimer_taxe_sejour,
)
from ma_receptionniste.tenant import run_io


def _euros(montant: int) -> float:
    return montant / 100


def _prix_saisi(valeur: float | None) -> int | None:
    if valeur is None:
        return None
    try:
        return centimes(valeur)
    except (ArithmeticError, ValueError):
        return None


def _champ_prix(libelle: str) -> ui.number:
    champ = ui.number(libelle, min=0, step=0.01, precision=2, format="%.2f")
    champ.props["suffix"] = "€"
    return champ


def _parser_date_optionnelle(valeur: str | None) -> tuple[bool, date | None]:
    texte = (valeur or "").strip()
    if not texte:
        return True, None
    try:
        return True, date.fromisoformat(texte)
    except ValueError:
        pass
    try:
        return True, datetime.strptime(texte, "%d/%m/%Y").date()
    except ValueError:
        return False, None


def _libelle_periode(debut: date | None, fin: date | None) -> str:
    if debut is not None and fin is not None:
        return f"Du {date_courte(debut)} au {date_courte(fin)}"
    if debut is not None:
        return f"À partir du {date_courte(debut)}"
    if fin is not None:
        return f"Jusqu'au {date_courte(fin)}"
    return "Toujours valide"


def _libelle_nb_lignes(nombre: int) -> str:
    if nombre == 0:
        return "Aucun séjour"
    if nombre == 1:
        return "1 séjour"
    return f"{nombre} séjours"


def _phrase_compteur(nombre: int) -> str:
    if nombre == 0:
        return "Aucune taxe de séjour"
    if nombre == 1:
        return "1 taxe de séjour"
    return f"{nombre} taxes de séjour"


def _options_mode_calcul() -> dict[str, str]:
    return {mode.value: LIBELLES_MODE_CALCUL_TAXE[mode] for mode in ModeCalculTaxeSejour}


async def carte_taxes_sejour() -> None:
    taxes = await run_io(lister_taxes_sejour) or []
    taxe_editee: int | None = None
    taxe_a_supprimer: dict | None = None
    ecriture = False

    async def recharger() -> None:
        nonlocal taxes
        taxes = await run_io(lister_taxes_sejour) or []
        liste.refresh()

    async def creer() -> None:
        nonlocal ecriture
        if ecriture:
            return
        if not (nom_nouvelle.value or "").strip():
            ui.notify("Le nom de la taxe de séjour est obligatoire", type="warning")
            return
        prix = _prix_saisi(prix_nouvelle.value)
        if prix is None:
            ui.notify("Le tarif unitaire est obligatoire", type="warning")
            return
        ok_debut, debut = _parser_date_optionnelle(debut_nouvelle.value)
        ok_fin, fin = _parser_date_optionnelle(fin_nouvelle.value)
        if not ok_debut or not ok_fin:
            ui.notify("Format de date invalide (JJ/MM/AAAA)", type="warning")
            return

        ecriture = True
        bouton_creer.disable()
        try:
            await run_io(
                creer_taxe_sejour,
                nom_nouvelle.value or "",
                prix,
                mode_calcul=mode_nouvelle.value or ModeCalculTaxeSejour.par_adulte_et_nuit.value,
                date_debut_validite=debut,
                date_fin_validite=fin,
                par_defaut=bool(defaut_nouvelle.value),
                wubook_addon_id=wubook_nouvelle.value,
            )
        except TaxeSejourInvalide as erreur:
            ui.notify(str(erreur), type="warning")
        else:
            nom_nouvelle.set_value("")
            prix_nouvelle.set_value(2.0)
            mode_nouvelle.set_value(ModeCalculTaxeSejour.par_adulte_et_nuit.value)
            debut_nouvelle.set_value("")
            fin_nouvelle.set_value("")
            wubook_nouvelle.set_value("")
            defaut_nouvelle.set_value(False)
            await recharger()
            ui.notify("Taxe de séjour ajoutée", type="positive")
        finally:
            ecriture = False
            bouton_creer.enable()

    def ouvrir_edition(item: dict) -> None:
        nonlocal taxe_editee
        if ecriture:
            return
        taxe_editee = item["id"]
        nom_edition.set_value(item["nom"])
        prix_edition.set_value(_euros(item["prix_unitaire_centimes"]))
        mode_edition.set_value(item["mode_calcul"].value)
        debut_edition.set_value(item["date_debut_validite"].isoformat() if item["date_debut_validite"] else "")
        fin_edition.set_value(item["date_fin_validite"].isoformat() if item["date_fin_validite"] else "")
        wubook_edition.set_value(str(item["wubook_addon_id"] or ""))
        defaut_edition.set_value(bool(item["par_defaut"]))
        dialogue_edition.open()

    async def enregistrer_edition() -> None:
        nonlocal ecriture
        if ecriture or taxe_editee is None:
            return
        if not (nom_edition.value or "").strip():
            ui.notify("Le nom de la taxe de séjour est obligatoire", type="warning")
            return
        prix = _prix_saisi(prix_edition.value)
        if prix is None:
            ui.notify("Le tarif unitaire est obligatoire", type="warning")
            return
        ok_debut, debut = _parser_date_optionnelle(debut_edition.value)
        ok_fin, fin = _parser_date_optionnelle(fin_edition.value)
        if not ok_debut or not ok_fin:
            ui.notify("Format de date invalide (JJ/MM/AAAA)", type="warning")
            return

        ecriture = True
        bouton_enregistrer_edition.disable()
        bouton_annuler_edition.disable()
        try:
            modifie = await run_io(
                modifier_taxe_sejour,
                taxe_editee,
                nom_edition.value or "",
                prix,
                mode_calcul=mode_edition.value or ModeCalculTaxeSejour.par_adulte_et_nuit.value,
                date_debut_validite=debut,
                date_fin_validite=fin,
                par_defaut=bool(defaut_edition.value),
                wubook_addon_id=wubook_edition.value,
            )
        except TaxeSejourInvalide as erreur:
            ui.notify(str(erreur), type="warning")
        else:
            dialogue_edition.close()
            await recharger()
            if modifie:
                ui.notify("Taxe de séjour modifiée", type="positive")
        finally:
            ecriture = False
            bouton_enregistrer_edition.enable()
            bouton_annuler_edition.enable()

    async def basculer_actif(item: dict) -> None:
        nonlocal ecriture
        if ecriture:
            return
        ecriture = True
        cible = not bool(item["actif"])
        try:
            modifie = await run_io(definir_taxe_sejour_active, item["id"], cible)
        except TaxeSejourInvalide as erreur:
            await recharger()
            ui.notify(str(erreur), type="warning")
        else:
            await recharger()
            if modifie:
                ui.notify("Taxe de séjour réactivée" if cible else "Taxe de séjour désactivée", type="positive")
        finally:
            ecriture = False

    def demander_suppression(item: dict) -> None:
        nonlocal taxe_a_supprimer
        if ecriture:
            return
        taxe_a_supprimer = item
        titre_suppression.set_text(f"Supprimer la taxe « {item['nom']} » ?")
        if item["nb_lignes"] > 0:
            message_suppression.set_text(
                f"Elle sera détachée de {_libelle_nb_lignes(item['nb_lignes'])}. "
                "Les montants déjà appliqués sur les séjours sont conservés."
            )
        else:
            message_suppression.set_text("Cette taxe n'est appliquée à aucun séjour.")
        dialogue_suppression.open()

    async def confirmer_suppression() -> None:
        nonlocal ecriture, taxe_a_supprimer
        if ecriture or taxe_a_supprimer is None:
            return
        cible_id = taxe_a_supprimer["id"]
        ecriture = True
        bouton_confirmer_suppression.disable()
        bouton_annuler_suppression.disable()
        try:
            await run_io(supprimer_taxe_sejour, cible_id)
        except TaxeSejourInvalide as erreur:
            dialogue_suppression.close()
            taxe_a_supprimer = None
            await recharger()
            ui.notify(str(erreur), type="warning")
        else:
            dialogue_suppression.close()
            taxe_a_supprimer = None
            await recharger()
            ui.notify("Taxe de séjour supprimée", type="positive")
        finally:
            ecriture = False
            bouton_confirmer_suppression.enable()
            bouton_annuler_suppression.enable()

    @ui.refreshable
    def liste() -> None:
        compteur.set_text(_phrase_compteur(len(taxes)))
        if not taxes:
            etat_vide("account_balance", "Aucune taxe de séjour configurée.")
            return
        with ui.column().classes("w-full gap-0 divide-y divide-slate-100 border-t border-slate-200"):
            for item in taxes:
                with (
                    ui.row()
                    .classes("w-full items-center justify-between gap-3 px-3 sm:px-4 py-3 flex-wrap")
                    .mark(f"ligne-taxe-sejour-{item['id']}")
                ):
                    with ui.column().classes("gap-1 min-w-0 flex-1"):
                        with ui.row().classes("items-center gap-2 flex-wrap"):
                            ui.label(item["nom"]).classes("text-sm font-semibold [overflow-wrap:anywhere]")
                            if item["par_defaut"]:
                                badge("Par défaut", "primary")
                            if item["actif"]:
                                badge("Active", "positive")
                            else:
                                badge("Désactivée", "ardoise")
                        with ui.row().classes(
                            "items-center gap-x-3 gap-y-1 flex-wrap text-xs text-ardoise tabular-nums"
                        ):
                            ui.label(
                                f"{format_euros(item['prix_unitaire_centimes'])} · "
                                f"{LIBELLES_MODE_CALCUL_TAXE[item['mode_calcul']]}"
                            ).classes("text-slate-700 font-medium")
                            ui.label(_libelle_periode(item["date_debut_validite"], item["date_fin_validite"]))
                            if item["wubook_addon_id"] is not None:
                                ui.label(f"Channel Manager #{item['wubook_addon_id']}")
                            ui.label(_libelle_nb_lignes(item["nb_lignes"]))
                    with ui.row().classes("items-center gap-1 flex-wrap ml-auto"):
                        ui.button("Modifier", on_click=lambda item=item: ouvrir_edition(item)).props(
                            "flat dense color=primary"
                        ).mark(f"modifier-taxe-sejour-{item['id']}")
                        ui.button(
                            "Réactiver" if not item["actif"] else "Désactiver",
                            on_click=lambda item=item: basculer_actif(item),
                        ).props("flat dense color=ardoise").mark(f"actif-taxe-sejour-{item['id']}")
                        ui.button("Supprimer", on_click=lambda item=item: demander_suppression(item)).props(
                            "flat dense color=negative"
                        ).mark(f"supprimer-taxe-sejour-{item['id']}")

    with ui.dialog().props("persistent").mark("dialogue-modifier-taxe-sejour") as dialogue_edition:
        with ui.card().classes("w-[32rem] max-w-full gap-3 p-4 sm:p-5"):
            ui.label("Modifier la taxe de séjour").classes("text-base font-semibold")
            nom_edition = (
                ui.input("Nom")
                .classes("w-full")
                .on("keydown.enter", enregistrer_edition)
                .mark("nom-edition-taxe-sejour")
            )
            with ui.element("div").classes("w-full grid grid-cols-1 sm:grid-cols-2 gap-3"):
                prix_edition = _champ_prix("Tarif unitaire").classes("w-full min-w-0").mark("prix-edition-taxe-sejour")
                mode_edition = (
                    ui.select(_options_mode_calcul(), label="Mode de calcul")
                    .classes("w-full min-w-0")
                    .mark("mode-edition-taxe-sejour")
                )
                debut_edition = (
                    ui.input("Valide du")
                    .props("type=date clearable")
                    .classes("w-full min-w-0")
                    .mark("debut-edition-taxe-sejour")
                )
                fin_edition = (
                    ui.input("Valide au")
                    .props("type=date clearable")
                    .classes("w-full min-w-0")
                    .mark("fin-edition-taxe-sejour")
                )
            wubook_edition = (
                ui.input("ID du supplément Channel Manager")
                .props("inputmode=numeric")
                .classes("w-full")
                .mark("wubook-edition-taxe-sejour")
            )
            defaut_edition = ui.checkbox("Appliquer par défaut sur les séjours").mark("defaut-edition-taxe-sejour")
            with ui.row().classes("w-full justify-end gap-2 pt-2 flex-wrap"):
                bouton_annuler_edition = ui.button("Annuler", on_click=dialogue_edition.close).props(
                    "flat color=ardoise"
                )
                bouton_enregistrer_edition = ui.button("Enregistrer", on_click=enregistrer_edition).mark(
                    "enregistrer-edition-taxe-sejour"
                )

    with ui.dialog().props("persistent").mark("confirmation-suppression-taxe-sejour") as dialogue_suppression:
        with ui.card().classes("w-[28rem] max-w-full gap-3 p-4 sm:p-5"):
            titre_suppression = ui.label().classes("text-base font-semibold")
            message_suppression = ui.label().classes("text-sm text-ardoise")
            with ui.row().classes("w-full justify-end gap-2 pt-2 flex-wrap"):
                bouton_annuler_suppression = ui.button("Annuler", on_click=dialogue_suppression.close).props(
                    "flat color=ardoise"
                )
                bouton_confirmer_suppression = (
                    ui.button("Supprimer", on_click=confirmer_suppression)
                    .props("color=negative")
                    .mark("confirmer-suppression-taxe-sejour")
                )

    with ui.column().classes("w-full gap-4 min-w-0 taxes-sejour-conteneur"):
        with (
            ui.card()
            .props("flat bordered")
            .classes("w-full max-w-full min-w-0 rounded-lg px-3 sm:px-4 py-3 gap-3 overflow-hidden")
        ):
            ui.label("Nouvelle taxe de séjour").classes("text-sm font-semibold")
            with ui.element("div").classes("w-full taxes-form-champs"):
                nom_nouvelle = (
                    ui.input("Nom", placeholder="Ex. Taxe de séjour 2027")
                    .classes("w-full min-w-0")
                    .on("keydown.enter", creer)
                    .mark("nom-nouvelle-taxe-sejour")
                )
                prix_nouvelle = (
                    _champ_prix("Tarif unitaire").classes("w-full min-w-0").mark("prix-nouvelle-taxe-sejour")
                )
                prix_nouvelle.set_value(2.0)
                mode_nouvelle = (
                    ui.select(
                        _options_mode_calcul(),
                        label="Mode de calcul",
                        value=ModeCalculTaxeSejour.par_adulte_et_nuit.value,
                    )
                    .classes("w-full min-w-0")
                    .mark("mode-nouvelle-taxe-sejour")
                )
                debut_nouvelle = (
                    ui.input("Valide du")
                    .props("type=date clearable")
                    .classes("w-full min-w-0")
                    .mark("debut-nouvelle-taxe-sejour")
                )
                fin_nouvelle = (
                    ui.input("Valide au")
                    .props("type=date clearable")
                    .classes("w-full min-w-0")
                    .mark("fin-nouvelle-taxe-sejour")
                )
                wubook_nouvelle = (
                    ui.input("ID Channel Manager")
                    .props("inputmode=numeric")
                    .classes("w-full min-w-0")
                    .mark("wubook-nouvelle-taxe-sejour")
                )
            with ui.element("div").classes("w-full taxes-form-action"):
                defaut_nouvelle = ui.checkbox("Par défaut").mark("defaut-nouvelle-taxe-sejour")
                bouton_creer = (
                    ui.button("Ajouter la taxe", icon="add", on_click=creer)
                    .classes("taxes-bouton-creer shrink-0")
                    .mark("creer-taxe-sejour")
                )

        with (
            ui.card()
            .props("flat bordered")
            .classes("w-full max-w-full min-w-0 rounded-lg p-0 gap-0 overflow-hidden")
        ):
            with ui.row().classes("w-full items-center justify-between gap-2 px-3 sm:px-4 py-3 flex-wrap"):
                ui.label("Taxes de séjour configurées").classes("text-sm font-semibold")
                compteur = ui.label().classes("text-sm text-ardoise")
            liste()
