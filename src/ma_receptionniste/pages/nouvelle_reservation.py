from datetime import date, timedelta

from nicegui import app, background_tasks, ui

from ma_receptionniste.disponibilites_wubook import environnement_instance
from ma_receptionniste.facturation import aujourd_hui_hotel, centimes, format_euros, nuits
from ma_receptionniste.pages.layout import (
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
    OffreDisponibilitesWubook,
    ReservationWubookImpossible,
    calculer_total_chambre_unitaire_centimes,
    calculer_total_ligne_chambre_centimes,
    calculer_total_supplement_centimes,
    charger_offre_wubook,
    creer_reservation_wubook,
    ecriture_reservation_wubook_autorisee,
    verifier_disponibilites_selection,
    wubook_est_branche,
)
from ma_receptionniste.reservations_internet import HORIZON_JOURS_DEFAUT, telecharger_reservations_wubook
from ma_receptionniste.tenant import run_io
from ma_receptionniste.wubook import ImportWubookImpossible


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


def _resume_prix_nuits(chambre: ChambreOffreWubook) -> str:
    if not chambre.prix_par_nuit_centimes:
        return ""
    if len(chambre.prix_par_nuit_centimes) == 1:
        _, prix = chambre.prix_par_nuit_centimes[0]
        return f"{format_euros(prix)} / nuit"
    uniques = {prix for _, prix in chambre.prix_par_nuit_centimes}
    if len(uniques) == 1:
        return f"{format_euros(next(iter(uniques)))} / nuit"
    return " · ".join(f"{jour:%d/%m} : {format_euros(prix)}" for jour, prix in chambre.prix_par_nuit_centimes)


@ui.page(CHEMIN_NOUVELLE_RESERVATION)
async def nouvelle_reservation_page() -> None:
    try:
        branche = await run_io(wubook_est_branche)
    except ImportWubookImpossible as erreur:
        with page("/reservations", "Nouvelle réservation", responsive=True):
            etat_vide("error", str(erreur), "Configurer WuBook", CHEMIN_INFORMATIONS_HOTEL)
        return

    if branche is None:
        return

    if not branche:
        with page("/reservations", "Nouvelle réservation", responsive=True):
            with ui.card().props("flat bordered").classes("w-full max-w-2xl mx-auto rounded-lg p-5 gap-3"):
                etat_vide(
                    "cloud_off",
                    "WuBook n'est pas configuré pour cet établissement. "
                    "Les réservations sont enregistrées localement.",
                    "Configurer WuBook",
                    CHEMIN_INFORMATIONS_HOTEL,
                )
                with ui.row().classes("w-full justify-center"):
                    ui.button(
                        "Créer une réservation locale",
                        icon="add",
                        on_click=ouvrir_nouvelle_reservation,
                    ).mark("creer-reservation-locale")
        return

    aujourd_hui = aujourd_hui_hotel()
    ecriture_autorisee = ecriture_reservation_wubook_autorisee()
    offre_courante: OffreDisponibilitesWubook | None = None
    chargement_en_cours = False
    envoi_en_cours = False
    prix_modifie_manuellement = False
    mise_a_jour_montant_auto = False
    selections_chambres: dict[int, dict[str, int | str]] = {}
    selections_supplements: dict[int, int] = {}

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
            etat = selections_chambres.get(chambre.room_id)
            if not etat:
                continue
            quantite = int(etat["quantite"])
            if quantite <= 0:
                continue
            lignes.append(
                LigneChambreSelection(
                    room_id=chambre.room_id,
                    quantite=quantite,
                    pension=str(etat["pension"]),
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
            if chambre is None:
                continue
            total += calculer_total_ligne_chambre_centimes(chambre, ligne.pension, ligne.quantite)
        return total

    def total_supplements_courant() -> int:
        if offre_courante is None:
            return 0
        par_id = {supp.oid: supp for supp in offre_courante.supplements}
        total = 0
        for ligne in lignes_supplements_courantes():
            supp = par_id.get(ligne.oid)
            if supp is None:
                continue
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
            label_alerte_dispo.set_text(" ".join(erreurs_dispo))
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
                f"Note ajoutée sur WuBook : « Prix modifié manuellement : {format_euros(montant_saisi)} "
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

        offre_courante = offre
        prix_modifie_manuellement = False
        selections_chambres.clear()
        selections_supplements.clear()
        for chambre in offre.chambres:
            adultes_defaut = max(1, chambre.adultes_max or chambre.occupation_max or 1)
            selections_chambres[chambre.room_id] = {
                "quantite": 0,
                "pension": chambre.pension_defaut,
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

        section_chambres.refresh()
        section_supplements.refresh()
        actualiser_recapitulatif()

    async def envoyer() -> None:
        nonlocal envoi_en_cours
        if envoi_en_cours or not ecriture_autorisee:
            return
        if offre_courante is None:
            ui.notify("Chargez d'abord les disponibilités et tarifs WuBook.", type="warning")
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
            adresse=str(champ_adresse.value or ""),
            code_postal=str(champ_cp.value or ""),
            ville=str(champ_ville.value or ""),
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

        horizon = max(HORIZON_JOURS_DEFAUT, (demande.date_debut - aujourd_hui_hotel()).days + 7)
        try:
            await run_io(telecharger_reservations_wubook, horizon_jours=horizon)
        except ImportWubookImpossible as erreur:
            app.storage.user[CLE_FLASH_RESERVATION_WUBOOK] = (
                f"Réservation WuBook n° {resultat.rcode} créée, mais le téléchargement a échoué : {erreur}",
                "warning",
            )
        else:
            app.storage.user[CLE_FLASH_RESERVATION_WUBOOK] = (
                f"Réservation WuBook n° {resultat.rcode} créée et liste actualisée.",
                "positive",
            )
        ui.navigate.to(CHEMIN_RESERVATIONS_INTERNET)

    @ui.refreshable
    def section_chambres() -> None:
        if offre_courante is None:
            ui.label("Chargement des disponibilités et tarifs WuBook…").classes("text-sm text-ardoise")
            return
        if not offre_courante.chambres:
            etat_vide("bed", "Aucune chambre retournée par WuBook sur cette période.")
            return

        with ui.column().classes("w-full gap-3 min-w-0"):
            for chambre in offre_courante.chambres:
                etat = selections_chambres[chambre.room_id]
                options_qte = {i: str(i) for i in range(0, max(0, chambre.disponibilite_min) + 1)}
                options_pension = {
                    pension.code: (
                        f"{pension.libelle} "
                        f"({format_euros(calculer_total_chambre_unitaire_centimes(chambre, pension.code))})"
                    )
                    for pension in chambre.pensions
                }
                qte_initiale = int(etat["quantite"])
                pension_initiale = str(etat["pension"])
                total_initial = calculer_total_ligne_chambre_centimes(chambre, pension_initiale, qte_initiale)

                with (
                    ui.element("div")
                    .classes("w-full rounded-lg border border-slate-200 p-3 flex flex-col gap-2 bg-white")
                    .mark(f"resa-wb-carte-{chambre.room_id}")
                ):
                    with ui.row().classes("w-full items-start justify-between gap-3 flex-wrap"):
                        with ui.column().classes("gap-0.5 min-w-[14rem] flex-1"):
                            with ui.row().classes("items-center gap-2 flex-wrap"):
                                ui.label(chambre.nom).classes("font-semibold text-slate-900")
                                if chambre.raccourci:
                                    badge(chambre.raccourci, "ardoise")
                                if chambre.est_virtuelle:
                                    badge("Virtuelle", "secondary")
                                if chambre.disponibilite_min > 0:
                                    badge(f"{chambre.disponibilite_min} dispo", "positive")
                                else:
                                    badge("Complet", "negative")
                            infos = [f"Capacité max : {chambre.occupation_max} pers."]
                            resume_nuits = _resume_prix_nuits(chambre)
                            if resume_nuits:
                                infos.append(resume_nuits)
                            ui.label(" · ".join(infos)).classes("text-xs text-ardoise")

                        label_sous_total = ui.label(format_euros(total_initial)).classes(
                            "text-sm font-semibold tabular-nums whitespace-nowrap"
                        )

                    with ui.element("div").classes("w-full nouvelle-resa-chambre-controles"):
                        select_pension = (
                            ui.select(options_pension, label="Pension", value=pension_initiale)
                            .classes("w-full min-w-0")
                            .mark(f"resa-wb-pension-{chambre.room_id}")
                        )
                        select_qte = (
                            ui.select(options_qte, label="Quantité", value=qte_initiale)
                            .classes("w-full min-w-0")
                            .mark(f"resa-wb-qte-{chambre.room_id}")
                        )
                        if chambre.disponibilite_min <= 0:
                            select_qte.disable()

                    with ui.row().classes("w-full items-center gap-3 flex-wrap") as ligne_occupation:
                        champ_adultes = (
                            ui.number("Adultes", value=int(etat["adultes"]), min=1, step=1, precision=0)
                            .classes("w-28")
                            .mark(f"resa-wb-adultes-{chambre.room_id}")
                        )
                        champ_enfants = (
                            ui.number("Enfants", value=int(etat["enfants"]), min=0, step=1, precision=0)
                            .classes("w-28")
                            .mark(f"resa-wb-enfants-{chambre.room_id}")
                        )
                    ligne_occupation.set_visibility(qte_initiale > 0)

                    def maj_chambre(
                        ch: ChambreOffreWubook = chambre,
                        s_qte: ui.select = select_qte,
                        s_pen: ui.select = select_pension,
                        c_adu: ui.number = champ_adultes,
                        c_enf: ui.number = champ_enfants,
                        l_occ: ui.row = ligne_occupation,
                        l_tot: ui.label = label_sous_total,
                        ajustement_qte: bool = False,
                    ) -> None:
                        cible = selections_chambres[ch.room_id]
                        ancienne_qte = int(cible["quantite"])
                        nouvelle_qte = max(0, _entier_saisi(s_qte.value, 0))
                        pension = str(s_pen.value or ch.pension_defaut)
                        if ajustement_qte and ancienne_qte == 0 and nouvelle_qte > 0:
                            adultes_unit = max(1, ch.adultes_max or ch.occupation_max or 1)
                            nouvel_adultes = adultes_unit * nouvelle_qte
                            c_adu.set_value(nouvel_adultes)
                            cible["adultes"] = nouvel_adultes
                        else:
                            cible["adultes"] = max(1, _entier_saisi(c_adu.value, 1))
                        cible["enfants"] = max(0, _entier_saisi(c_enf.value, 0))
                        cible["quantite"] = nouvelle_qte
                        cible["pension"] = pension
                        l_occ.set_visibility(nouvelle_qte > 0)
                        l_tot.set_text(
                            format_euros(calculer_total_ligne_chambre_centimes(ch, pension, nouvelle_qte))
                        )
                        actualiser_recapitulatif()

                    select_qte.on_value_change(lambda _, fn=maj_chambre: fn(ajustement_qte=True))
                    select_pension.on_value_change(lambda _, fn=maj_chambre: fn())
                    champ_adultes.on_value_change(lambda _, fn=maj_chambre: fn())
                    champ_enfants.on_value_change(lambda _, fn=maj_chambre: fn())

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

    with page("/reservations", "Nouvelle réservation (WuBook)", responsive=True):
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
                        f"Instance « {environnement_instance()} » — envoi WuBook désactivé "
                        "(APP_ENV=prod requis dans .env). Consultation des disponibilités et tarifs uniquement."
                    ).classes("text-sm font-medium")

            # Carte 1 — Période & tarif
            with ui.card().props("flat bordered").classes("w-full rounded-lg px-3 sm:px-4 py-3 gap-3"):
                with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                    ui.label("Période et tarifs WuBook").classes("text-sm font-semibold")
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
                label_periode = ui.label("Chargement du plan tarifaire…").classes("text-xs text-ardoise")
                with ui.row().classes(
                    "w-full items-center gap-2 rounded bg-amber-50 border border-amber-300 px-3 py-2 text-amber-900"
                ) as bandeau_avertissements:
                    ui.icon("info", size="1.1rem").classes("shrink-0")
                    label_avertissements = ui.label("").classes("text-xs")
                bandeau_avertissements.set_visibility(False)

            # Carte 2 — Chambres (réelles et virtuelles)
            with ui.card().props("flat bordered").classes("w-full rounded-lg px-3 sm:px-4 py-3 gap-3"):
                ui.label("Chambres (réelles et virtuelles)").classes("text-sm font-semibold")
                with (
                    ui.row()
                    .classes("w-full items-center gap-2 rounded bg-red-50 border border-red-300 px-3 py-2 text-red-900")
                    .mark("resa-wb-alerte-dispo")
                ) as bandeau_alerte_dispo:
                    ui.icon("warning", size="1.1rem").classes("shrink-0")
                    label_alerte_dispo = ui.label("").classes("text-xs font-medium")
                bandeau_alerte_dispo.set_visibility(False)
                section_chambres()

            # Carte 3 — Suppléments WuBook
            with (
                ui.card()
                .props("flat bordered")
                .classes("w-full rounded-lg px-3 sm:px-4 py-3 gap-3") as carte_supplements
            ):
                ui.label("Suppléments WuBook").classes("text-sm font-semibold")
                section_supplements()
            carte_supplements.set_visibility(False)

            # Carte 4 — Source de l'appel & Client (sans carte bancaire)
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
                    champ_adresse = (
                        ui.input("Adresse").classes("w-full min-w-0 sm:col-span-2").mark("resa-wb-adresse")
                    )
                    champ_cp = ui.input("Code postal").classes("w-full min-w-0").mark("resa-wb-cp")
                    champ_ville = ui.input("Ville").classes("w-full min-w-0").mark("resa-wb-ville")
                champ_notes = ui.textarea("Notes").classes("w-full min-w-0").props("rows=3").mark("resa-wb-notes")

            # Carte 5 — Récapitulatif, prix forcé & envoi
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
                        ui.label("Total calculé WuBook").classes("text-xs text-ardoise")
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
                        ui.button("Rétablir le tarif WuBook", icon="restart_alt", on_click=retablir_tarif_wubook)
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

                with ui.row().classes("w-full items-center justify-end gap-3 flex-wrap pt-1"):
                    ui.button("Annuler", on_click=lambda: ui.navigate.to("/reservations")).props("flat color=ardoise")
                    bouton_envoyer = (
                        ui.button("Enregistrer sur WuBook", icon="cloud_upload", on_click=envoyer)
                        .mark("resa-wb-envoyer")
                    )
                    bouton_envoyer.disable()

    background_tasks.create(charger_offre(), context=ui.context.client)
