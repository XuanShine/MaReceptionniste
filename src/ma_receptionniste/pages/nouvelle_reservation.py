from collections.abc import Callable
from datetime import date, timedelta

from nicegui import app, ui

from ma_receptionniste.disponibilites_wubook import environnement_instance
from ma_receptionniste.email_hotel import ErreurEmailHotel, etat_messagerie_hotel
from ma_receptionniste.facturation import aujourd_hui_hotel, centimes, format_euros, nuits
from ma_receptionniste.models import LiaisonWubook
from ma_receptionniste.pages.layout import (
    CHEMIN_EMAIL,
    CHEMIN_INFORMATIONS_HOTEL,
    CHEMIN_NOUVELLE_RESERVATION,
    CHEMIN_RESERVATIONS_INTERNET,
    badge,
    etat_vide,
    ouvrir_nouvelle_reservation,
    page,
)
from ma_receptionniste.pages.reservations_internet import CLE_FLASH_RESERVATION_WUBOOK
from ma_receptionniste.reservation_wubook import (
    PAYS_ISO_COURANTS,
    SOURCES_APPEL,
    ChambreOffreWubook,
    DemandeReservationWubook,
    LigneChambreSelection,
    LigneSupplementSelection,
    LigneTableauChambreWubook,
    OffreDisponibilitesWubook,
    ReservationWubookImpossible,
    calculer_total_ligne_chambre_centimes,
    calculer_total_supplement_centimes,
    charger_offre_wubook,
    creer_reservation_wubook,
    disponibilites_restantes_par_chambre,
    ecriture_reservation_wubook_autorisee,
    envoyer_email_confirmation_reservation_wubook,
    grouper_lignes_tableau_chambres,
    valider_email_confirmation_wubook,
    verifier_disponibilites_selection,
    wubook_est_branche,
)
from ma_receptionniste.reservations_internet import HORIZON_JOURS_DEFAUT, telecharger_reservations_wubook
from ma_receptionniste.tenant import run_io
from ma_receptionniste.wubook import ImportWubookImpossible, liaison_wubook_hotel

_CleSelection = tuple[int, str]


def _entier_saisi(valeur: object, defaut: int = 0) -> int:
    if valeur is None or valeur == "" or isinstance(valeur, bool):
        return defaut
    try:
        return int(float(valeur))
    except (TypeError, ValueError):
        return defaut


def _montant_centimes_saisi(valeur: object) -> int | None:
    if valeur is None or valeur == "" or isinstance(valeur, bool):
        return None
    try:
        return centimes(valeur)
    except (ArithmeticError, ValueError):
        return None


def _texte_nuits(debut: date, fin: date) -> str:
    nb = nuits(debut, fin)
    return f"{nb} nuit{'s' if nb > 1 else ''}"


def _adultes_par_defaut(chambre: ChambreOffreWubook, quantite: int) -> int:
    return max(1, chambre.adultes_max or chambre.occupation_max or 1) * max(1, quantite)


def _construire_flash_creation(
    rcode: int,
    *,
    email_demande: bool,
    erreur_email: str | None,
    erreur_telechargement: str | None,
) -> tuple[str, str]:
    morceaux = [f"Réservation Channel Manager n° {rcode} créée"]
    type_notif = "positive"
    if email_demande:
        if erreur_email:
            morceaux.append(f"échec de l'e-mail de confirmation ({erreur_email})")
            type_notif = "warning"
        else:
            morceaux.append("e-mail de confirmation envoyé")
    if erreur_telechargement:
        morceaux.append(f"échec du téléchargement ({erreur_telechargement})")
        type_notif = "warning"
    else:
        morceaux.append("liste actualisée")
    return " · ".join(morceaux) + ".", type_notif


@ui.page(CHEMIN_NOUVELLE_RESERVATION)
async def nouvelle_reservation_page() -> None:
    liaison = await run_io(liaison_wubook_hotel)
    if liaison is None:
        return
    try:
        branche = await run_io(wubook_est_branche)
    except ImportWubookImpossible as erreur:
        avec_lien = liaison == LiaisonWubook.cle_api
        with page("/reservations", "Nouvelle réservation", responsive=True):
            etat_vide(
                "error",
                str(erreur),
                "Configurer le Channel Manager" if avec_lien else None,
                CHEMIN_INFORMATIONS_HOTEL if avec_lien else None,
            )
        return

    if branche is None:
        return

    if not branche:
        avec_lien = liaison == LiaisonWubook.cle_api
        message_indispo = (
            "La liaison Channel Manager de cet établissement est momentanément indisponible. "
            "Les réservations sont enregistrées localement."
            if liaison == LiaisonWubook.compte_adherent
            else "Le Channel Manager n'est pas configuré pour cet établissement. "
            "Les réservations sont enregistrées localement."
        )
        with page("/reservations", "Nouvelle réservation", responsive=True):
            with ui.card().props("flat bordered").classes("w-full max-w-2xl mx-auto rounded-lg p-5 gap-3"):
                etat_vide(
                    "cloud_off",
                    message_indispo,
                    "Configurer le Channel Manager" if avec_lien else None,
                    CHEMIN_INFORMATIONS_HOTEL if avec_lien else None,
                )
                with ui.row().classes("w-full justify-center"):
                    ui.button(
                        "Créer une réservation locale",
                        icon="add",
                        on_click=ouvrir_nouvelle_reservation,
                    ).mark("creer-reservation-locale")
        return

    etat_email = await run_io(etat_messagerie_hotel)
    if ui.context.client.is_deleted:
        return
    email_actif = etat_email is not None and etat_email.actif

    aujourd_hui = aujourd_hui_hotel()
    ecriture_autorisee = ecriture_reservation_wubook_autorisee()
    offre_courante: OffreDisponibilitesWubook | None = None
    chargement_en_cours = False
    envoi_en_cours = False
    prix_modifie_manuellement = False
    mise_a_jour_montant_auto = False
    selections_chambres: dict[_CleSelection, dict[str, int]] = {}
    selections_supplements: dict[int, int] = {}
    synchroniseurs_lignes: list[Callable[[dict[int, int]], None]] = []

    def synchroniser_toutes_les_lignes() -> None:
        if offre_courante is None:
            return
        dispos_restantes = disponibilites_restantes_par_chambre(offre_courante, lignes_chambres_courantes())
        for synchroniser in synchroniseurs_lignes:
            synchroniser(dispos_restantes)

    def lire_dates() -> tuple[date, date] | None:
        try:
            debut = date.fromisoformat((date_debut.value or "").strip())
            fin = date.fromisoformat((date_fin.value or "").strip())
        except ValueError:
            ui.notify("Renseignez deux dates valides.", type="warning")
            return None
        if fin <= debut:
            ui.notify("La date de départ doit être postérieure à la date d'arrivée.", type="warning")
            return None
        return debut, fin

    def lignes_chambres_courantes() -> tuple[LigneChambreSelection, ...]:
        if offre_courante is None:
            return ()
        lignes: list[LigneChambreSelection] = []
        for chambre in offre_courante.chambres:
            for pension in chambre.pensions:
                etat = selections_chambres.get((chambre.room_id, pension.code))
                if not etat or int(etat["quantite"]) <= 0:
                    continue
                lignes.append(
                    LigneChambreSelection(
                        room_id=chambre.room_id,
                        quantite=int(etat["quantite"]),
                        pension=pension.code,
                        adultes=int(etat["adultes"]),
                        enfants=int(etat["enfants"]),
                    )
                )
        return tuple(lignes)

    def lignes_supplements_courantes() -> tuple[LigneSupplementSelection, ...]:
        if offre_courante is None:
            return ()
        return tuple(
            LigneSupplementSelection(oid=supp.oid, quantite=int(selections_supplements.get(supp.oid, 0)))
            for supp in offre_courante.supplements
            if int(selections_supplements.get(supp.oid, 0)) > 0
        )

    def total_chambres_courant() -> int:
        if offre_courante is None:
            return 0
        par_id = {chambre.room_id: chambre for chambre in offre_courante.chambres}
        total = 0
        for ligne in lignes_chambres_courantes():
            chambre = par_id.get(ligne.room_id)
            if chambre is not None:
                total += calculer_total_ligne_chambre_centimes(chambre, ligne.pension, ligne.quantite)
        return total

    def total_supplements_courant() -> int:
        if offre_courante is None:
            return 0
        par_id = {supp.oid: supp for supp in offre_courante.supplements}
        total = 0
        for ligne in lignes_supplements_courantes():
            supp = par_id.get(ligne.oid)
            if supp is not None:
                total += calculer_total_supplement_centimes(supp, ligne.quantite, offre_courante.nb_nuits)
        return total

    def _synchroniser_bouton_envoi() -> None:
        if ecriture_autorisee and not envoi_en_cours and not chargement_en_cours and offre_courante is not None:
            bouton_envoyer.enable()
        else:
            bouton_envoyer.disable()

    def actualiser_recapitulatif() -> None:
        nonlocal mise_a_jour_montant_auto
        sous_chambres = total_chambres_courant()
        sous_supplements = total_supplements_courant()
        total_calcule = sous_chambres + sous_supplements
        label_sous_total_chambres.set_text(format_euros(sous_chambres))
        label_sous_total_supplements.set_text(format_euros(sous_supplements))
        label_total_calcule.set_text(format_euros(total_calcule))

        erreurs_dispo = (
            verifier_disponibilites_selection(offre_courante, lignes_chambres_courantes())
            if offre_courante is not None
            else []
        )
        if erreurs_dispo:
            label_alerte_dispo.set_text(
                f"{' '.join(erreurs_dispo)} (surbooking autorisé, le Channel Manager sera forcé)"
            )
            bandeau_alerte_dispo.set_visibility(True)
        else:
            label_alerte_dispo.set_text("")
            bandeau_alerte_dispo.set_visibility(False)

        if not prix_modifie_manuellement:
            mise_a_jour_montant_auto = True
            try:
                montant_final.set_value(round(total_calcule / 100, 2))
            finally:
                mise_a_jour_montant_auto = False

        montant_saisi = _montant_centimes_saisi(montant_final.value)
        est_modifie = offre_courante is not None and montant_saisi is not None and montant_saisi != total_calcule
        badge_prix_modifie.set_visibility(est_modifie)
        champ_motif_prix.set_visibility(est_modifie)
        bouton_retablir_prix.set_visibility(est_modifie or prix_modifie_manuellement)
        if est_modifie and montant_saisi is not None:
            ecart = montant_saisi - total_calcule
            signe = "+" if ecart > 0 else ""
            apercu_note_prix.set_text(
                f"Note ajoutée sur le Channel Manager : « Prix modifié manuellement : {format_euros(montant_saisi)} "
                f"au lieu de {format_euros(total_calcule)} (écart : {signe}{format_euros(ecart)}) »."
            )
            apercu_note_prix.set_visibility(True)
        else:
            apercu_note_prix.set_text("")
            apercu_note_prix.set_visibility(False)

        _synchroniser_bouton_envoi()

    def sur_changement_montant_final() -> None:
        nonlocal prix_modifie_manuellement
        if mise_a_jour_montant_auto:
            return
        montant_saisi = _montant_centimes_saisi(montant_final.value)
        total_calcule = total_chambres_courant() + total_supplements_courant()
        prix_modifie_manuellement = montant_saisi != total_calcule
        actualiser_recapitulatif()

    def retablir_tarif_wubook() -> None:
        nonlocal prix_modifie_manuellement
        prix_modifie_manuellement = False
        actualiser_recapitulatif()

    async def charger_offre() -> None:
        nonlocal offre_courante, chargement_en_cours, prix_modifie_manuellement
        if chargement_en_cours:
            return
        periode = lire_dates()
        if periode is None:
            return
        debut, fin = periode
        chargement_en_cours = True
        bouton_rechercher.disable()
        spinner_recherche.set_visibility(True)
        _synchroniser_bouton_envoi()
        try:
            offre = await run_io(charger_offre_wubook, debut, fin)
        except ReservationWubookImpossible as erreur:
            ui.notify(str(erreur), type="negative")
            return
        finally:
            chargement_en_cours = False
            spinner_recherche.set_visibility(False)
            bouton_rechercher.enable()
            _synchroniser_bouton_envoi()

        if offre is None or ui.context.client.is_deleted:
            return

        # Purge tout sauf « Source de l'appel et informations client ».
        offre_courante = offre
        prix_modifie_manuellement = False
        selections_chambres.clear()
        selections_supplements.clear()
        champ_motif_prix.set_value("")
        case_email_confirmation.set_value(False)

        for chambre in offre.chambres:
            adultes_defaut = _adultes_par_defaut(chambre, 1)
            for pension in chambre.pensions:
                selections_chambres[(chambre.room_id, pension.code)] = {
                    "quantite": 0,
                    "adultes": adultes_defaut,
                    "enfants": 0,
                }
        for supp in offre.supplements:
            selections_supplements[supp.oid] = 0

        label_periode.set_text(
            f"{_texte_nuits(offre.date_debut, offre.date_fin)} · Plan tarifaire : {offre.plan_tarifaire_nom}"
        )
        if offre.avertissements:
            label_avertissements.set_text(" · ".join(offre.avertissements))
            bandeau_avertissements.set_visibility(True)
        else:
            label_avertissements.set_text("")
            bandeau_avertissements.set_visibility(False)

        conteneur_formulaire.set_visibility(True)
        section_chambres.refresh()
        section_occupation.refresh()
        section_supplements.refresh()
        actualiser_recapitulatif()

    async def envoyer() -> None:
        nonlocal envoi_en_cours
        if envoi_en_cours or not ecriture_autorisee:
            return
        if offre_courante is None:
            ui.notify("Chargez d'abord les disponibilités et tarifs Channel Manager.", type="warning")
            return
        periode = lire_dates()
        if periode is None:
            return
        debut, fin = periode
        if debut != offre_courante.date_debut or fin != offre_courante.date_fin:
            ui.notify(
                "Les dates ont été modifiées : cliquez sur « Actualiser disponibilités et tarifs » avant de valider.",
                type="warning",
            )
            return
        montant_saisi = _montant_centimes_saisi(montant_final.value)
        if montant_saisi is None:
            ui.notify("Renseignez un montant final valide.", type="warning")
            return

        envoyer_email = bool(case_email_confirmation.value)
        if envoyer_email:
            try:
                valider_email_confirmation_wubook(str(champ_email.value or ""))
            except ReservationWubookImpossible as erreur:
                ui.notify(str(erreur), type="warning")
                return

        demande = DemandeReservationWubook(
            date_debut=debut,
            date_fin=fin,
            chambres=lignes_chambres_courantes(),
            supplements=lignes_supplements_courantes(),
            source_appel=str(source_appel.value or ""),
            source_autre=str(source_autre.value or ""),
            nom=str(champ_nom.value or ""),
            prenom=str(champ_prenom.value or ""),
            email=str(champ_email.value or ""),
            telephone=str(champ_telephone.value or ""),
            pays=str(champ_pays.value or "FR"),
            heure_arrivee=str(champ_heure.value or ""),
            notes=str(champ_notes.value or ""),
            montant_final_centimes=montant_saisi,
            motif_prix_modifie=str(champ_motif_prix.value or ""),
        )

        envoi_en_cours = True
        bouton_envoyer.disable()
        bouton_envoyer.props("loading")
        try:
            resultat = await run_io(creer_reservation_wubook, demande, offre_courante)
        except ReservationWubookImpossible as erreur:
            ui.notify(str(erreur), type="negative")
            return
        finally:
            if not ui.context.client.is_deleted:
                bouton_envoyer.props(remove="loading")
            envoi_en_cours = False
            _synchroniser_bouton_envoi()

        if resultat is None or ui.context.client.is_deleted:
            return

        erreur_email: str | None = None
        if envoyer_email:
            try:
                await run_io(envoyer_email_confirmation_reservation_wubook, demande, offre_courante, resultat)
            except (ErreurEmailHotel, ReservationWubookImpossible) as erreur_mail:
                erreur_email = str(erreur_mail)

        horizon = max(HORIZON_JOURS_DEFAUT, (demande.date_debut - aujourd_hui_hotel()).days + 7)
        erreur_telechargement: str | None = None
        try:
            await run_io(telecharger_reservations_wubook, horizon_jours=horizon)
        except ImportWubookImpossible as erreur_dl:
            erreur_telechargement = str(erreur_dl)

        app.storage.user[CLE_FLASH_RESERVATION_WUBOOK] = _construire_flash_creation(
            resultat.rcode,
            email_demande=envoyer_email,
            erreur_email=erreur_email,
            erreur_telechargement=erreur_telechargement,
        )
        ui.navigate.to(CHEMIN_RESERVATIONS_INTERNET)

    @ui.refreshable
    def section_occupation() -> None:
        if offre_courante is None:
            bloc_occupation.set_visibility(False)
            return
        selectionnees: list[tuple[ChambreOffreWubook, str, str, _CleSelection]] = []
        for chambre in offre_courante.chambres:
            for pension in chambre.pensions:
                cle = (chambre.room_id, pension.code)
                etat = selections_chambres.get(cle)
                if etat and int(etat["quantite"]) > 0:
                    selectionnees.append((chambre, pension.code, pension.libelle, cle))

        if not selectionnees:
            bloc_occupation.set_visibility(False)
            return

        bloc_occupation.set_visibility(True)
        ui.label("Occupation des chambres sélectionnées").classes("text-xs font-semibold text-ardoise")
        for chambre, code_pension, libelle_pension, cle in selectionnees:
            etat = selections_chambres[cle]
            with ui.row().classes(
                "w-full items-center justify-between gap-3 rounded-lg border border-slate-200 px-3 py-2 flex-wrap"
            ):
                ui.label(f"{etat['quantite']}× {chambre.nom} · {libelle_pension}").classes(
                    "text-sm font-medium text-slate-900 min-w-[12rem]"
                )
                with ui.row().classes("items-center gap-3"):
                    champ_adultes = (
                        ui.number("Adultes", value=int(etat["adultes"]), min=1, step=1, precision=0)
                        .classes("w-24")
                        .mark(f"resa-wb-adultes-{chambre.room_id}-{code_pension}")
                    )
                    champ_enfants = (
                        ui.number("Enfants", value=int(etat["enfants"]), min=0, step=1, precision=0)
                        .classes("w-24")
                        .mark(f"resa-wb-enfants-{chambre.room_id}-{code_pension}")
                    )

                    def maj_occ(
                        c_key: _CleSelection = cle,
                        c_adu: ui.number = champ_adultes,
                        c_enf: ui.number = champ_enfants,
                    ) -> None:
                        selections_chambres[c_key]["adultes"] = max(1, _entier_saisi(c_adu.value, 1))
                        selections_chambres[c_key]["enfants"] = max(0, _entier_saisi(c_enf.value, 0))

                    champ_adultes.on_value_change(lambda _, fn=maj_occ: fn())
                    champ_enfants.on_value_change(lambda _, fn=maj_occ: fn())

    @ui.refreshable
    def section_chambres() -> None:
        synchroniseurs_lignes.clear()
        if offre_courante is None:
            return
        groupes = grouper_lignes_tableau_chambres(offre_courante)
        if not groupes:
            etat_vide("bed", "Aucune chambre retournée par le Channel Manager sur cette période.")
            return

        with ui.element("div").classes("w-full overflow-x-auto"):
            with ui.element("div").classes("nouvelle-resa-table"):
                with ui.element("div").classes("nouvelle-resa-table-entete"):
                    ui.label("Chambre & pension")
                    ui.label("Tarif séjour").classes("text-right")
                    ui.label("Disponibilités").classes("text-center")
                    ui.label("Sélection").classes("text-center")

                for capacite, lignes in groupes:
                    libelle_groupe = f"{capacite} personne{'s' if capacite > 1 else ''}"
                    with (
                        ui.element("div")
                        .classes("nouvelle-resa-table-groupe")
                        .mark(f"resa-wb-groupe-{capacite}")
                    ):
                        ui.label(libelle_groupe)

                    for ligne in lignes:
                        _afficher_ligne_chambre(ligne)
        synchroniser_toutes_les_lignes()

    def _afficher_ligne_chambre(ligne: LigneTableauChambreWubook) -> None:
        chambre = ligne.chambre
        pension = ligne.pension
        cle: _CleSelection = (chambre.room_id, pension.code)
        etat = selections_chambres[cle]
        qte_initiale = int(etat["quantite"])
        dispo = int(chambre.disponibilite_min)
        suffixe = f"{chambre.room_id}-{pension.code}"

        classes_ligne = "nouvelle-resa-table-ligne"
        if qte_initiale > 0:
            classes_ligne += " nouvelle-resa-table-ligne-selectionnee"

        with ui.element("div").classes(classes_ligne).mark(f"resa-wb-ligne-{suffixe}") as conteneur_ligne:
            with ui.column().classes("gap-0.5 min-w-0"):
                with ui.row().classes("items-center gap-1.5 flex-wrap"):
                    ui.label(chambre.nom).classes("font-semibold text-slate-900")
                    if chambre.raccourci:
                        badge(chambre.raccourci, "ardoise")
                    if chambre.est_virtuelle:
                        badge("Virtuelle", "secondary")
                ui.label(pension.libelle).classes("text-xs text-ardoise")

            with ui.column().classes("gap-0 items-end"):
                ui.label(format_euros(ligne.prix_unitaire_centimes)).classes(
                    "font-semibold tabular-nums whitespace-nowrap"
                )
                ui.label(f"{format_euros(ligne.prix_nuit_moyen_centimes)} / nuit").classes(
                    "text-xs text-ardoise tabular-nums whitespace-nowrap"
                )

            with ui.row().classes("justify-center"):
                couleur_dispo = "negative" if dispo <= 0 else "positive"
                badge_dispo = (
                    ui.badge(str(dispo))
                    .props(f"color={couleur_dispo}-soft text-color={couleur_dispo}")
                    .classes("px-2.5 py-1 font-semibold tabular-nums")
                    .mark(f"resa-wb-dispo-{suffixe}")
                )

            with ui.column().classes("items-center gap-0.5"):
                with ui.row().classes("items-center gap-1.5 no-wrap"):
                    bouton_moins = (
                        ui.button(icon="remove")
                        .props("outline dense size=sm color=ardoise")
                        .mark(f"resa-wb-moins-{suffixe}")
                    )
                    label_qte = (
                        ui.label(str(qte_initiale))
                        .classes("w-7 text-center font-semibold tabular-nums")
                        .mark(f"resa-wb-qte-{suffixe}")
                    )
                    bouton_plus = (
                        ui.button(icon="add")
                        .props("outline dense size=sm color=primary")
                        .mark(f"resa-wb-plus-{suffixe}")
                    )
                label_depasse = ui.label("Dépasse dispo").classes("text-[10px] text-negative font-medium")

        def synchroniser_ligne(dispos_restantes: dict[int, int]) -> None:
            qte = int(selections_chambres[cle]["quantite"])
            dispo_restante = dispos_restantes.get(chambre.room_id, dispo)
            badge_dispo.set_text(str(dispo_restante))
            couleur = "negative" if dispo_restante <= 0 else "positive"
            badge_dispo.props(f"color={couleur}-soft text-color={couleur}")
            badge_dispo.update()
            label_qte.set_text(str(qte))
            if qte > 0:
                bouton_moins.enable()
                conteneur_ligne.classes(add="nouvelle-resa-table-ligne-selectionnee")
            else:
                bouton_moins.disable()
                conteneur_ligne.classes(remove="nouvelle-resa-table-ligne-selectionnee")
            depasse = qte > 0 and dispo_restante < 0
            if depasse:
                label_qte.classes(add="text-negative")
            else:
                label_qte.classes(remove="text-negative")
            label_depasse.set_visibility(depasse)

        def modifier_qte(delta: int) -> None:
            actuel = int(selections_chambres[cle]["quantite"])
            if delta > 0 and actuel == 0:
                autre_pension_active = any(
                    r_id == chambre.room_id and code != pension.code and int(val["quantite"]) > 0
                    for (r_id, code), val in selections_chambres.items()
                )
                if autre_pension_active:
                    ui.notify(
                        "Le Channel Manager n'accepte qu'une seule pension par chambre dans une même réservation : "
                        "remettez l'autre pension à 0 d'abord.",
                        type="warning",
                    )
                    return
            nouvelle_qte = max(0, actuel + delta)
            if nouvelle_qte == actuel:
                return
            selections_chambres[cle]["quantite"] = nouvelle_qte
            if actuel == 0 and nouvelle_qte > 0:
                selections_chambres[cle]["adultes"] = _adultes_par_defaut(chambre, nouvelle_qte)
                selections_chambres[cle]["enfants"] = 0
            synchroniser_toutes_les_lignes()
            section_occupation.refresh()
            actualiser_recapitulatif()

        bouton_moins.on_click(lambda: modifier_qte(-1))
        bouton_plus.on_click(lambda: modifier_qte(1))
        synchroniseurs_lignes.append(synchroniser_ligne)

    @ui.refreshable
    def section_supplements() -> None:
        if offre_courante is None or not offre_courante.supplements:
            carte_supplements.set_visibility(False)
            return
        carte_supplements.set_visibility(True)
        with ui.column().classes("w-full gap-2 min-w-0"):
            for supp in offre_courante.supplements:
                qte_initiale = int(selections_supplements.get(supp.oid, 0))
                options_qte = {i: str(i) for i in range(0, supp.max_quantite + 1)}
                unite = "/ nuit" if supp.par_jour else "/ séjour"
                total_initial = calculer_total_supplement_centimes(supp, qte_initiale, offre_courante.nb_nuits)
                with ui.row().classes(
                    "w-full items-center justify-between gap-3 rounded-lg border border-slate-200 px-3 py-2 flex-wrap"
                ):
                    with ui.column().classes("gap-0 min-w-[12rem] flex-1"):
                        ui.label(supp.nom).classes("text-sm font-medium text-slate-900")
                        ui.label(f"{format_euros(supp.prix_centimes)} {unite}").classes("text-xs text-ardoise")
                    with ui.row().classes("items-center gap-3"):
                        select_supp = (
                            ui.select(options_qte, label="Qté", value=qte_initiale)
                            .classes("w-24")
                            .mark(f"resa-wb-supp-{supp.oid}")
                        )
                        label_supp_total = ui.label(format_euros(total_initial)).classes(
                            "text-sm font-semibold tabular-nums w-24 text-right"
                        )

                    def maj_supp(
                        s=supp,
                        sel: ui.select = select_supp,
                        lbl: ui.label = label_supp_total,
                    ) -> None:
                        qte = max(0, _entier_saisi(sel.value, 0))
                        selections_supplements[s.oid] = qte
                        nb = offre_courante.nb_nuits if offre_courante is not None else 1
                        lbl.set_text(format_euros(calculer_total_supplement_centimes(s, qte, nb)))
                        actualiser_recapitulatif()

                    select_supp.on_value_change(lambda _, fn=maj_supp: fn())

    with page("/reservations", "Nouvelle réservation (Channel Manager)", responsive=True):
        with ui.column().classes("w-full gap-4 min-w-0 nouvelle-resa-conteneur"):
            if not ecriture_autorisee:
                with (
                    ui.row()
                    .classes(
                        "w-full items-center gap-2 rounded-lg bg-amber-50 border border-amber-300 "
                        "px-3 py-2 text-amber-900 flex-wrap"
                    )
                    .mark("bandeau-wubook-hors-prod")
                ):
                    ui.icon("science", size="1.2rem").classes("shrink-0")
                    ui.label(
                        f"Instance « {environnement_instance()} » — envoi Channel Manager désactivé "
                        "(APP_ENV=prod requis dans .env). Consultation des disponibilités et tarifs uniquement."
                    ).classes("text-sm font-medium")

            # Carte 1 — Période & tarif (seule carte visible à l'ouverture)
            with ui.card().props("flat bordered").classes("w-full rounded-lg px-3 sm:px-4 py-3 gap-3"):
                with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                    ui.label("Période et tarifs Channel Manager").classes("text-sm font-semibold")
                    ui.link("Changer le plan tarifaire", CHEMIN_INFORMATIONS_HOTEL).classes(
                        "text-xs text-primary no-underline hover:underline"
                    )
                with ui.element("div").classes("w-full nouvelle-resa-dates-barre"):
                    date_debut = (
                        ui.input("Arrivée", value=aujourd_hui.isoformat())
                        .props("type=date")
                        .classes("w-full min-w-0")
                        .mark("resa-wb-debut")
                    )
                    date_fin = (
                        ui.input("Départ", value=(aujourd_hui + timedelta(days=1)).isoformat())
                        .props("type=date")
                        .classes("w-full min-w-0")
                        .mark("resa-wb-fin")
                    )
                    with ui.row().classes("items-center gap-2"):
                        bouton_rechercher = (
                            ui.button(
                                "Actualiser disponibilités et tarifs",
                                icon="sync",
                                on_click=charger_offre,
                            )
                            .classes("w-full sm:w-auto")
                            .mark("resa-wb-rechercher")
                        )
                        spinner_recherche = ui.spinner(size="sm")
                        spinner_recherche.set_visibility(False)
                label_periode = ui.label(
                    "Choisissez les dates puis cliquez sur « Actualiser disponibilités et tarifs »."
                ).classes("text-xs text-ardoise")
                with ui.row().classes(
                    "w-full items-center gap-2 rounded bg-amber-50 border border-amber-300 px-3 py-2 text-amber-900"
                ) as bandeau_avertissements:
                    ui.icon("info", size="1.1rem").classes("shrink-0")
                    label_avertissements = ui.label("").classes("text-xs")
                bandeau_avertissements.set_visibility(False)

            with (
                ui.column().classes("w-full gap-4 min-w-0").mark("resa-wb-formulaire")
                as conteneur_formulaire
            ):
                # Carte 2 — Chambres (réelles et virtuelles)
                with ui.card().props("flat bordered").classes("w-full rounded-lg px-3 sm:px-4 py-3 gap-3"):
                    with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                        ui.label("Chambres (réelles et virtuelles)").classes("text-sm font-semibold")
                        ui.label("Triées par capacité puis prix décroissant").classes("text-xs text-ardoise")
                    with (
                        ui.row()
                        .classes(
                            "w-full items-center gap-2 rounded bg-amber-50 border border-amber-300 "
                            "px-3 py-2 text-amber-900"
                        )
                        .mark("resa-wb-alerte-dispo")
                    ) as bandeau_alerte_dispo:
                        ui.icon("warning", size="1.1rem").classes("shrink-0")
                        label_alerte_dispo = ui.label("").classes("text-xs font-medium")
                    bandeau_alerte_dispo.set_visibility(False)
                    section_chambres()
                    with (
                        ui.column()
                        .classes("w-full gap-2 pt-2 border-t border-slate-200")
                        .mark("resa-wb-bloc-occupation")
                        as bloc_occupation
                    ):
                        section_occupation()
                    bloc_occupation.set_visibility(False)

                # Carte 3 — Suppléments WuBook
                with (
                    ui.card()
                    .props("flat bordered")
                    .classes("w-full rounded-lg px-3 sm:px-4 py-3 gap-3") as carte_supplements
                ):
                    ui.label("Suppléments Channel Manager").classes("text-sm font-semibold")
                    section_supplements()
                carte_supplements.set_visibility(False)

                # Carte 4 — Source de l'appel & Client (conservée lors d'une actualisation)
                with ui.card().props("flat bordered").classes("w-full rounded-lg px-3 sm:px-4 py-3 gap-3"):
                    ui.label("Source de l'appel et informations client").classes("text-sm font-semibold")
                    with ui.element("div").classes("w-full nouvelle-resa-form-grille"):
                        source_appel = (
                            ui.select(list(SOURCES_APPEL), label="Source de l'appel *", value="Telephone")
                            .classes("w-full min-w-0")
                            .mark("resa-wb-source")
                        )
                        source_autre = (
                            ui.input("Préciser la source *", placeholder="Ex. Office de tourisme")
                            .classes("w-full min-w-0")
                            .mark("resa-wb-source-autre")
                        )
                        source_autre.set_visibility(False)
                        source_appel.on_value_change(lambda e: source_autre.set_visibility(e.value == "Autre"))
                        champ_nom = ui.input("Nom *").classes("w-full min-w-0").mark("resa-wb-nom")
                        champ_prenom = ui.input("Prénom *").classes("w-full min-w-0").mark("resa-wb-prenom")
                        champ_telephone = ui.input("Téléphone").classes("w-full min-w-0").mark("resa-wb-telephone")
                        champ_email = ui.input("E-mail").classes("w-full min-w-0").mark("resa-wb-email")
                        champ_pays = (
                            ui.select(PAYS_ISO_COURANTS, label="Pays", value="FR")
                            .classes("w-full min-w-0")
                            .mark("resa-wb-pays")
                        )
                        champ_heure = (
                            ui.input("Heure d'arrivée", placeholder="14:00")
                            .classes("w-full min-w-0")
                            .mark("resa-wb-heure")
                        )
                    champ_notes = ui.textarea("Notes").classes("w-full min-w-0").props("rows=3").mark("resa-wb-notes")

                # Carte 5 — Récapitulatif, prix forcé, e-mail de confirmation & envoi
                with ui.card().props("flat bordered").classes("w-full rounded-lg px-3 sm:px-4 py-3 gap-3"):
                    with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                        ui.label("Récapitulatif et validation").classes("text-sm font-semibold")
                        badge_prix_modifie = (
                            ui.badge("Prix modifié")
                            .props("color=warning-soft text-color=warning")
                            .classes("px-2 py-1 font-medium")
                            .mark("resa-wb-badge-prix-modifie")
                        )
                        badge_prix_modifie.set_visibility(False)

                    with ui.row().classes("w-full items-center gap-6 flex-wrap text-sm"):
                        with ui.column().classes("gap-0"):
                            ui.label("Chambres").classes("text-xs text-ardoise")
                            label_sous_total_chambres = ui.label("0,00 €").classes("font-medium tabular-nums")
                        with ui.column().classes("gap-0"):
                            ui.label("Suppléments").classes("text-xs text-ardoise")
                            label_sous_total_supplements = ui.label("0,00 €").classes("font-medium tabular-nums")
                        with ui.column().classes("gap-0"):
                            ui.label("Total calculé Channel Manager").classes("text-xs text-ardoise")
                            label_total_calcule = (
                                ui.label("0,00 €")
                                .classes("text-base font-semibold text-primary tabular-nums")
                                .mark("resa-wb-total-calcule")
                            )

                    with ui.row().classes("w-full items-center gap-3 flex-wrap"):
                        montant_final = (
                            ui.number("Montant final TTC (€)", value=0.0, min=0, step=0.01, precision=2, format="%.2f")
                            .props("suffix=€")
                            .classes("w-56")
                            .mark("resa-wb-montant-final")
                        )
                        montant_final.on_value_change(lambda _: sur_changement_montant_final())
                        bouton_retablir_prix = (
                            ui.button(
                                "Rétablir le tarif Channel Manager",
                                icon="restart_alt",
                                on_click=retablir_tarif_wubook,
                            )
                            .props("outline color=ardoise")
                            .mark("resa-wb-retablir-prix")
                        )
                        bouton_retablir_prix.set_visibility(False)

                    champ_motif_prix = (
                        ui.input(
                            "Motif de la modification du prix (optionnel)",
                            placeholder="Ex. Remise fidélité ou accord commercial",
                        )
                        .classes("w-full max-w-xl")
                        .mark("resa-wb-motif-prix")
                    )
                    champ_motif_prix.set_visibility(False)

                    apercu_note_prix = ui.label("").classes("text-xs text-warning font-medium")
                    apercu_note_prix.set_visibility(False)

                    with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                        case_email_confirmation = (
                            ui.checkbox("Envoyer un e-mail de confirmation au client", value=False)
                            .mark("resa-wb-envoyer-email")
                        )
                        if email_actif and etat_email is not None:
                            ui.label(f"Envoi depuis {etat_email.adresse_email}").classes("text-xs text-ardoise")
                        else:
                            case_email_confirmation.disable()
                            ui.label("Messagerie hôtel non configurée").classes("text-xs text-ardoise")
                            ui.link("Configurer", CHEMIN_EMAIL).classes(
                                "text-xs text-primary no-underline hover:underline"
                            )

                    with ui.row().classes("w-full items-center justify-end gap-3 flex-wrap pt-1"):
                        ui.button("Annuler", on_click=lambda: ui.navigate.to("/reservations")).props(
                            "flat color=ardoise"
                        )
                        bouton_envoyer = (
                            ui.button("Enregistrer sur le Channel Manager", icon="cloud_upload", on_click=envoyer)
                            .mark("resa-wb-envoyer")
                        )
                        bouton_envoyer.disable()

            conteneur_formulaire.set_visibility(False)
