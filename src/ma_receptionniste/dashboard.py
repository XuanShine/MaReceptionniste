from collections import Counter, defaultdict
from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy.orm import selectinload
from sqlmodel import Session, select

from ma_receptionniste.consultations import STATUT_SEJOUR, _mouvement, _rang_mouvement
from ma_receptionniste.db import get_session
from ma_receptionniste.disponibilites import disponibilites_par_type, matrice_disponibilites
from ma_receptionniste.disponibilites_wubook import etat_sync_disponibilites
from ma_receptionniste.etiquettes import etiquettes_triees
from ma_receptionniste.evenements import evenements_visibles_en_session
from ma_receptionniste.facturation import (
    aujourd_hui_hotel,
    fuseau_hotel,
    montant_consommation,
    montant_sejour,
    nuits,
    totaux,
)
from ma_receptionniste.models import (
    STATUTS_INACTIFS,
    Chambre,
    EtatChambre,
    Facture,
    Historique,
    LiaisonWubook,
    ModeCalculTaxeSejour,
    Reglement,
    Reservation,
    Sejour,
    SejourTaxeSejour,
    StatutCollecteTaxe,
    StatutReservation,
    TypeChambre,
    TypeFacture,
)
from ma_receptionniste.modes_paiement import libelles_modes, modes_en_session
from ma_receptionniste.reservations_internet import StatutReservationInternet, lister_reservations_internet
from ma_receptionniste.saisie import (
    FENETRE_DEPARTS_PASSES_JOURS,
    STATUTS_CHECKOUT_J2,
    est_eligible_checkout_j2_solde,
)
from ma_receptionniste.vendabilite import (
    chambres_non_vendables,
    consommation_vendable,
    reservation_vendable,
    sejour_vendable,
    sejours_vendables,
)
from ma_receptionniste.wubook import liaison_wubook_hotel

PERIODE_PERSONNALISEE = "personnalisee"
PERIODES_PILOTAGE: dict[str, str] = {
    "mois_en_cours": "Mois en cours",
    "mois_precedent": "Mois précédent",
    "7_derniers_jours": "7 derniers jours",
    "30_derniers_jours": "30 derniers jours",
    "30_prochains_jours": "30 prochains jours",
    "annee_en_cours": "Année en cours",
}

_MOIS_COURTS = (
    "Jan",
    "Fév",
    "Mar",
    "Avr",
    "Mai",
    "Juin",
    "Juil",
    "Août",
    "Sep",
    "Oct",
    "Nov",
    "Déc",
)

_CATEGORIES_MENAGE: dict[str, tuple[str, int]] = {
    "enchainement": ("Départ + Arrivée", 0),
    "arrivee": ("Arrivée", 1),
    "depart": ("Départ", 2),
    "recouche": ("Recouche", 3),
    "bloquee": ("Bloquée", 4),
    "libre": ("Libre", 5),
}


def _en_local(moment: datetime, tz=None) -> datetime:
    """Normalise un horodatage UTC/aware vers le fuseau de l'hôtel."""
    cible = tz or fuseau_hotel()
    return (moment if moment.tzinfo else moment.replace(tzinfo=UTC)).astimezone(cible)


def _bornes_utc_pour_jours(debut: date, fin: date) -> tuple[datetime, datetime]:
    """Fenêtre SQL élargie de +/- 1 jour avant filtrage exact en heure locale."""
    return (
        datetime.combine(debut - timedelta(days=1), time.min, tzinfo=UTC),
        datetime.combine(fin + timedelta(days=1), time.min, tzinfo=UTC),
    )


def _nom_client_reservation(reservation: Reservation) -> str:
    return reservation.nom_occupant or (reservation.client.nom if reservation.client else "") or "Sans nom"


def _premiere_ligne_note(texte: str | None, limite: int = 90) -> str | None:
    if not texte:
        return None
    for ligne in texte.splitlines():
        propre = ligne.strip()
        if not propre:
            continue
        if len(propre) > limite:
            return propre[: limite - 1].rstrip() + "…"
        return propre
    return None


def _libelle_etage(etage: int) -> str:
    if etage == 0:
        return "RDC"
    if etage < 0:
        return f"Sous-sol {abs(etage)}"
    return f"Étage {etage}"


def _noms_chambres_tries(sejours: list[Sejour]) -> str:
    tries = sorted(sejours, key=lambda s: (s.chambre.position, s.chambre.nom, s.id or 0))
    return ", ".join(dict.fromkeys(s.chambre.nom for s in tries))


def _chambres_details(sejours: list[Sejour]) -> list[dict]:
    tries = sorted(sejours, key=lambda s: (s.chambre.position, s.chambre.nom, s.id or 0))
    par_chambre: dict[int, dict] = {}
    for sejour in tries:
        chambre = sejour.chambre
        etat = EtatChambre(str(chambre.etat))
        if chambre.id not in par_chambre:
            par_chambre[chambre.id] = {
                "id": chambre.id,
                "nom": chambre.nom,
                "prete": etat == EtatChambre.pret,
                "arrive": bool(sejour.arrive),
            }
        else:
            par_chambre[chambre.id]["arrive"] = par_chambre[chambre.id]["arrive"] and bool(sejour.arrive)
    return list(par_chambre.values())


def _etiquettes_sejours(sejours: list[Sejour]) -> list[dict]:
    uniques: dict[int, object] = {}
    for sejour in sejours:
        for etiquette in sejour.etiquettes:
            if etiquette.id is not None:
                uniques.setdefault(etiquette.id, etiquette)
    return etiquettes_triees(uniques.values())


def _bloquees_par_jour(
    evenements: list[dict],
    toutes_chambres_ids: list[int],
    debut: date,
    fin: date,
) -> dict[date, set[int]]:
    bloquees: dict[date, set[int]] = {}
    jour = debut
    while jour < fin:
        bloquees[jour] = set()
        jour += timedelta(days=1)
    tous = set(toutes_chambres_ids)
    for evenement in evenements:
        if not evenement["bloquer_reservations"]:
            continue
        cibles = tous if evenement["toutes_chambres"] else set(evenement["chambres_ids"])
        for jour_ev in evenement["jours"]:
            if jour_ev in bloquees:
                bloquees[jour_ev].update(cibles)
    return bloquees


def _ligne_mouvement(
    reservation: Reservation,
    sejours_onglet: list[Sejour],
    *,
    mouvement: str,
    totaux_resa,
    facture_emise: bool,
    arrive: bool,
    nb_sejours_arrives: int,
    nb_sejours_arrivee: int,
    peut_checkout: bool,
    pax_sejours: list[Sejour] | None = None,
) -> dict:
    sejours_tries = sorted(reservation.sejours, key=lambda s: (s.date_debut, s.id or 0))
    debut = min(s.date_debut for s in sejours_tries)
    fin = max(s.date_fin for s in sejours_tries)
    statut = StatutReservation(str(reservation.statut))
    affichage = STATUT_SEJOUR[statut]
    details = _chambres_details(sejours_onglet)
    etiquettes = _etiquettes_sejours(sejours_onglet)
    source_pax = sejours_onglet if pax_sejours is None else pax_sejours
    adultes = sum(s.adultes for s in source_pax)
    enfants = sum(s.enfants for s in source_pax)
    return {
        "id": reservation.id,
        "uuid": reservation.uuid,
        "client": _nom_client_reservation(reservation),
        "canal": reservation.partenaire or "—",
        "partenaire": reservation.partenaire,
        "chambres": ", ".join(item["nom"] for item in details),
        "chambres_details": details,
        "toutes_chambres_pretes": all(item["prete"] for item in details) if details else True,
        "nb_chambres_non_pretes": sum(not item["prete"] for item in details),
        "date_debut": debut,
        "date_fin": fin,
        "nuits": nuits(debut, fin),
        "adultes": adultes,
        "enfants": enfants,
        "personnes": adultes + enfants,
        "heure_check_in": reservation.heure_check_in,
        "heure_check_out": reservation.heure_check_out,
        "statut": statut,
        "statut_libelle": affichage.libelle,
        "statut_couleur": affichage.couleur,
        "arrive": arrive,
        "nb_sejours_arrives": nb_sejours_arrives,
        "nb_sejours_arrivee": nb_sejours_arrivee,
        "etiquettes": etiquettes,
        "solde_centimes": totaux_resa.solde,
        "total_centimes": totaux_resa.total,
        "facture_emise": facture_emise,
        "notes_apercu": _premiere_ligne_note(reservation.notes),
        "mouvement": mouvement,
        "peut_checkout": peut_checkout,
    }


def _construire_mouvements_et_alertes(
    session: Session,
    jour: date,
    aujourd_hui: date,
) -> tuple[dict[str, list[dict]], dict[str, list[dict]], list[Sejour]]:
    ids_jour = session.exec(
        select(Sejour.reservation_id)
        .join(Reservation, Reservation.id == Sejour.reservation_id)
        .where(Reservation.statut.notin_(STATUTS_INACTIFS))
        .where(Sejour.date_debut <= jour)
        .where(Sejour.date_fin >= jour)
        .distinct()
    ).all()

    reservations_jour: list[Reservation] = []
    if ids_jour:
        reservations_jour = list(
            session.exec(
                select(Reservation)
                .where(Reservation.id.in_(ids_jour))
                .options(
                    selectinload(Reservation.client),
                    selectinload(Reservation.sejours).selectinload(Sejour.chambre),
                    selectinload(Reservation.sejours).selectinload(Sejour.etiquettes),
                    selectinload(Reservation.sejours).selectinload(Sejour.taxes_sejour),
                    selectinload(Reservation.consommations),
                    selectinload(Reservation.reglements),
                    selectinload(Reservation.factures),
                )
            ).all()
        )

    arrivees: list[dict] = []
    departs: list[dict] = []
    en_maison: list[dict] = []
    tous: list[dict] = []
    sejours_jour_tous: list[Sejour] = []

    arrivees_chambre_non_prete: list[dict] = []
    departs_impayes: list[dict] = []
    departs_sans_facture: list[dict] = []

    for res in reservations_jour:
        statut = StatutReservation(str(res.statut))
        sejours_touches = sorted(
            (s for s in res.sejours if s.date_debut <= jour <= s.date_fin),
            key=lambda s: (s.chambre.position, s.chambre.nom, s.id or 0),
        )
        sejours_jour_tous.extend(sejours_touches)
        sejours_arr = [s for s in sejours_touches if s.date_debut == jour]
        sejours_dep = [s for s in sejours_touches if s.date_fin == jour]
        sejours_nuit = [s for s in sejours_touches if s.date_debut <= jour < s.date_fin]

        totaux_resa = totaux(res.sejours, res.consommations, res.reglements)
        if res.factures:
            annulees_ids = {f.annule_facture_id for f in res.factures if f.annule_facture_id is not None}
            facture_emise = any(
                TypeFacture(str(f.type_facture)) is TypeFacture.facture
                and bool(f.courante)
                and f.id not in annulees_ids
                for f in res.factures
            )
        else:
            facture_emise = res.numero_facture is not None

        nb_arr = len(sejours_arr)
        nb_arr_faits = sum(bool(s.arrive) or statut == StatutReservation.parti for s in sejours_arr)
        est_arrive = nb_arr_faits == nb_arr if nb_arr > 0 else False
        est_parti = statut == StatutReservation.parti
        peut_checkout = (not est_parti) and not any(s.date_fin > jour for s in res.sejours)

        if sejours_arr:
            mvt_arr = "Arrivée · Départ" if sejours_dep else "Arrivée"
            ligne_arr = _ligne_mouvement(
                res,
                sejours_arr,
                mouvement=mvt_arr,
                totaux_resa=totaux_resa,
                facture_emise=facture_emise,
                arrive=est_arrive,
                nb_sejours_arrives=nb_arr_faits,
                nb_sejours_arrivee=nb_arr,
                peut_checkout=peut_checkout,
            )
            arrivees.append(ligne_arr)
            if (not est_arrive) and (not est_parti) and ligne_arr["nb_chambres_non_pretes"] > 0:
                chambres_np = [c["nom"] for c in ligne_arr["chambres_details"] if not c["prete"]]
                arrivees_chambre_non_prete.append(
                    {
                        "reservation_id": res.id,
                        "reservation_uuid": res.uuid,
                        "client": ligne_arr["client"],
                        "chambres_non_pretes": ", ".join(chambres_np),
                        "heure_check_in": res.heure_check_in,
                    }
                )

        if sejours_dep:
            mvt_dep = "Arrivée · Départ" if sejours_arr else "Départ"
            ligne_dep = _ligne_mouvement(
                res,
                sejours_dep,
                mouvement=mvt_dep,
                totaux_resa=totaux_resa,
                facture_emise=facture_emise,
                arrive=est_arrive,
                nb_sejours_arrives=nb_arr_faits,
                nb_sejours_arrivee=nb_arr,
                peut_checkout=peut_checkout,
            )
            departs.append(ligne_dep)
            if totaux_resa.solde > 0:
                departs_impayes.append(
                    {
                        "reservation_id": res.id,
                        "reservation_uuid": res.uuid,
                        "client": ligne_dep["client"],
                        "chambres": ligne_dep["chambres"],
                        "solde_centimes": totaux_resa.solde,
                        "statut_libelle": ligne_dep["statut_libelle"],
                    }
                )
            if not facture_emise and totaux_resa.total > 0:
                departs_sans_facture.append(
                    {
                        "reservation_id": res.id,
                        "reservation_uuid": res.uuid,
                        "client": ligne_dep["client"],
                        "chambres": ligne_dep["chambres"],
                        "total_centimes": totaux_resa.total,
                    }
                )

        if sejours_nuit:
            if all(s.date_debut == jour for s in sejours_nuit):
                mvt_nuit = "Arrivée"
            elif all(s.date_debut < jour for s in sejours_nuit):
                mvt_nuit = "Recouche"
            else:
                mvt_nuit = "Arrivée · Recouche"
            en_maison.append(
                _ligne_mouvement(
                    res,
                    sejours_nuit,
                    mouvement=mvt_nuit,
                    totaux_resa=totaux_resa,
                    facture_emise=facture_emise,
                    arrive=est_arrive,
                    nb_sejours_arrives=nb_arr_faits,
                    nb_sejours_arrivee=nb_arr,
                    peut_checkout=peut_checkout,
                )
            )

        mvt_tous = _mouvement(sejours_touches, jour)
        pax_source = sejours_nuit if sejours_nuit else sejours_dep
        tous.append(
            _ligne_mouvement(
                res,
                sejours_touches,
                mouvement=mvt_tous,
                totaux_resa=totaux_resa,
                facture_emise=facture_emise,
                arrive=est_arrive,
                nb_sejours_arrives=nb_arr_faits,
                nb_sejours_arrivee=nb_arr,
                peut_checkout=peut_checkout,
                pax_sejours=pax_source,
            )
        )

    arrivees.sort(
        key=lambda item: (
            item["arrive"],
            item["heure_check_in"] is None,
            item["heure_check_in"] or "",
            item["client"].casefold(),
        )
    )
    departs.sort(
        key=lambda item: (
            item["statut"] == StatutReservation.parti,
            item["heure_check_out"] is None,
            item["heure_check_out"] or "",
            item["client"].casefold(),
        )
    )
    en_maison.sort(key=lambda item: (item["chambres"].casefold(), item["client"].casefold()))

    def _cle_tri_tous(item: dict) -> tuple:
        est_depart_seul = "Départ" in item["mouvement"] and "Arrivée" not in item["mouvement"]
        heure = item["heure_check_out"] if est_depart_seul else item["heure_check_in"]
        return (_rang_mouvement(item["mouvement"]), heure is None, heure or "", item["client"].casefold())

    tous.sort(key=_cle_tri_tous)

    fenetre_debut = min(aujourd_hui - timedelta(days=FENETRE_DEPARTS_PASSES_JOURS), jour)
    fenetre_fin = max(aujourd_hui, jour + timedelta(days=7))
    ids_alertes = session.exec(
        select(Sejour.reservation_id)
        .join(Reservation, Reservation.id == Sejour.reservation_id)
        .where(
            Reservation.statut.in_(
                [StatutReservation.option_devis, StatutReservation.confirmee, StatutReservation.en_cours]
            )
        )
        .where(Sejour.date_debut <= fenetre_fin)
        .where(Sejour.date_fin >= fenetre_debut)
        .distinct()
    ).all()

    departs_passes_non_clotures: list[dict] = []
    arrivees_passees_non_cochees: list[dict] = []
    options_a_confirmer: list[dict] = []

    if ids_alertes:
        candidates = session.exec(
            select(Reservation)
            .where(Reservation.id.in_(ids_alertes))
            .options(
                selectinload(Reservation.client),
                selectinload(Reservation.sejours).selectinload(Sejour.chambre),
                selectinload(Reservation.sejours).selectinload(Sejour.taxes_sejour),
                selectinload(Reservation.consommations),
                selectinload(Reservation.reglements),
            )
        ).all()
        limite_depart_passe = aujourd_hui - timedelta(days=FENETRE_DEPARTS_PASSES_JOURS)
        limite_arrivee_passee = aujourd_hui - timedelta(days=7)
        limite_options = jour + timedelta(days=7)
        for res in candidates:
            if not res.sejours:
                continue
            statut = StatutReservation(str(res.statut))
            client_nom = _nom_client_reservation(res)
            if statut in STATUTS_CHECKOUT_J2:
                fin_max = max(s.date_fin for s in res.sejours)
                if limite_depart_passe <= fin_max < aujourd_hui:
                    totaux_res = totaux(res.sejours, res.consommations, res.reglements)
                    departs_passes_non_clotures.append(
                        {
                            "reservation_id": res.id,
                            "reservation_uuid": res.uuid,
                            "client": client_nom,
                            "chambres": _noms_chambres_tries(res.sejours),
                            "date_fin": fin_max,
                            "statut": statut,
                            "statut_libelle": STATUT_SEJOUR[statut].libelle,
                            "solde_centimes": totaux_res.solde,
                            "eligible_checkout_j2": est_eligible_checkout_j2_solde(
                                statut, fin_max, totaux_res.solde, aujourd_hui
                            ),
                        }
                    )
                non_cochees = [
                    s
                    for s in res.sejours
                    if limite_arrivee_passee <= s.date_debut < aujourd_hui <= s.date_fin and not s.arrive
                ]
                if non_cochees:
                    arrivees_passees_non_cochees.append(
                        {
                            "reservation_id": res.id,
                            "reservation_uuid": res.uuid,
                            "client": client_nom,
                            "chambres": _noms_chambres_tries(non_cochees),
                            "date_debut": min(s.date_debut for s in non_cochees),
                            "statut": statut,
                        }
                    )
            elif statut == StatutReservation.option_devis:
                debut_min = min(s.date_debut for s in res.sejours)
                if jour <= debut_min <= limite_options:
                    options_a_confirmer.append(
                        {
                            "reservation_id": res.id,
                            "reservation_uuid": res.uuid,
                            "client": client_nom,
                            "chambres": _noms_chambres_tries(res.sejours),
                            "date_debut": debut_min,
                        }
                    )

    arrivees_chambre_non_prete.sort(
        key=lambda item: (item["heure_check_in"] is None, item["heure_check_in"] or "", item["client"].casefold())
    )
    departs_impayes.sort(key=lambda item: (-item["solde_centimes"], item["client"].casefold()))
    departs_sans_facture.sort(key=lambda item: item["client"].casefold())
    departs_passes_non_clotures.sort(key=lambda item: (item["date_fin"], item["client"].casefold()))
    arrivees_passees_non_cochees.sort(key=lambda item: (item["date_debut"], item["client"].casefold()))
    options_a_confirmer.sort(key=lambda item: (item["date_debut"], item["client"].casefold()))

    mouvements = {
        "arrivees": arrivees,
        "departs": departs,
        "en_maison": en_maison,
        "tous": tous,
    }
    alertes = {
        "arrivees_chambre_non_prete": arrivees_chambre_non_prete,
        "departs_impayes": departs_impayes,
        "departs_sans_facture": departs_sans_facture,
        "departs_passes_non_clotures": departs_passes_non_clotures,
        "arrivees_passees_non_cochees": arrivees_passees_non_cochees,
        "options_a_confirmer": options_a_confirmer,
    }
    return mouvements, alertes, sejours_jour_tous


def _construire_menage(
    chambres: list[Chambre],
    sejours_jour: list[Sejour],
    bloquees_jour: set[int],
    jour: date,
) -> dict:
    par_chambre: dict[int, list[Sejour]] = defaultdict(list)
    for sejour in sejours_jour:
        par_chambre[sejour.chambre_id].append(sejour)

    etages_map: dict[int, list[dict]] = defaultdict(list)
    resume = {
        "enchainements_non_pretes": 0,
        "enchainements_total": 0,
        "departs_non_pretes": 0,
        "departs_total": 0,
        "arrivees_non_pretes": 0,
        "arrivees_total": 0,
        "recouches_total": 0,
        "pretes_total": 0,
        "non_pretes_total": 0,
        "bloquees_total": 0,
    }

    for chambre in chambres:
        sejours_ch = par_chambre.get(chambre.id, [])
        sejours_dep = [s for s in sejours_ch if s.date_fin == jour]
        sejours_arr = [s for s in sejours_ch if s.date_debut == jour]
        sejours_rec = [s for s in sejours_ch if s.date_debut < jour < s.date_fin]

        a_depart = bool(sejours_dep)
        a_arrivee = bool(sejours_arr)
        en_recouche = bool(sejours_rec)
        bloquee = chambre.id in bloquees_jour

        if a_depart and a_arrivee:
            categorie = "enchainement"
            resume["enchainements_total"] += 1
        elif a_arrivee:
            categorie = "arrivee"
            resume["arrivees_total"] += 1
        elif a_depart:
            categorie = "depart"
            resume["departs_total"] += 1
        elif en_recouche:
            categorie = "recouche"
            resume["recouches_total"] += 1
        elif bloquee:
            categorie = "bloquee"
        else:
            categorie = "libre"

        if bloquee:
            resume["bloquees_total"] += 1

        etat = EtatChambre(str(chambre.etat))
        prete = etat == EtatChambre.pret
        if prete:
            resume["pretes_total"] += 1
        else:
            resume["non_pretes_total"] += 1
            if categorie == "enchainement":
                resume["enchainements_non_pretes"] += 1
            elif categorie == "arrivee":
                resume["arrivees_non_pretes"] += 1
            elif categorie == "depart":
                resume["departs_non_pretes"] += 1

        categorie_label, priorite = _CATEGORIES_MENAGE[categorie]
        heure_check_in = next((s.reservation.heure_check_in for s in sejours_arr if s.reservation.heure_check_in), None)
        heure_check_out = next(
            (s.reservation.heure_check_out for s in sejours_dep if s.reservation.heure_check_out), None
        )
        depart_fait = (
            all(StatutReservation(str(s.reservation.statut)) == StatutReservation.parti for s in sejours_dep)
            if a_depart
            else False
        )
        arrivee_faite = (
            all(
                bool(s.arrive) or StatutReservation(str(s.reservation.statut)) == StatutReservation.parti
                for s in sejours_arr
            )
            if a_arrivee
            else False
        )
        cible_nom = (
            sejours_arr[0]
            if sejours_arr
            else (sejours_rec[0] if sejours_rec else (sejours_dep[0] if sejours_dep else None))
        )
        client_courant = _nom_client_reservation(cible_nom.reservation) if cible_nom is not None else None
        libelle_type_ch = (
            chambre.type_de_chambre.libelle.strip()
            if chambre.type_de_chambre and chambre.type_de_chambre.libelle
            else None
        )

        etages_map[chambre.etage].append(
            {
                "id": chambre.id,
                "nom": chambre.nom,
                "etage": chambre.etage,
                "type_chambre": libelle_type_ch,
                "etat": etat.value,
                "prete": prete,
                "bloquee": bloquee,
                "categorie": categorie,
                "categorie_label": categorie_label,
                "priorite": priorite,
                "heure_check_in": heure_check_in,
                "heure_check_out": heure_check_out,
                "depart_fait": depart_fait,
                "arrivee_faite": arrivee_faite,
                "client": client_courant,
            }
        )

    etages = []
    for etage in sorted(etages_map):
        liste_ch = etages_map[etage]
        nb_pretes = sum(item["prete"] for item in liste_ch)
        nb_total = len(liste_ch)
        etages.append(
            {
                "etage": etage,
                "libelle": _libelle_etage(etage),
                "chambres": liste_ch,
                "nb_pretes": nb_pretes,
                "nb_non_pretes": nb_total - nb_pretes,
                "nb_total": nb_total,
            }
        )
    return {"etages": etages, "resume": resume}


def _construire_prestations(session: Session, jour: date) -> dict[str, list[dict]]:
    from ma_receptionniste.models import Consommation, ConsommationDate

    lendemain = jour + timedelta(days=1)
    lignes = session.exec(
        select(
            ConsommationDate.date,
            Consommation.libelle,
            Consommation.quantite_par_jour,
            Chambre.nom,
            Reservation.id,
            Reservation.uuid,
            Reservation.nom_occupant,
            Reservation.client_id,
        )
        .join(Consommation, Consommation.id == ConsommationDate.consommation_id)
        .join(Reservation, Reservation.id == Consommation.reservation_id)
        .outerjoin(Chambre, Chambre.id == Consommation.chambre_id)
        .where(Reservation.statut.notin_(STATUTS_INACTIFS))
        .where(Consommation.quantite_par_jour.is_not(None))
        .where(ConsommationDate.date.in_([jour, lendemain]))
    ).all()

    client_ids = {cid for *_, cid in lignes if cid is not None}
    clients_noms = {}
    if client_ids:
        from ma_receptionniste.models import Client

        clients_noms = dict(session.exec(select(Client.id, Client.nom).where(Client.id.in_(client_ids))).all())

    agregats: dict[date, dict[str, dict[tuple[int, str, str, str], int]]] = {
        jour: defaultdict(lambda: defaultdict(int)),
        lendemain: defaultdict(lambda: defaultdict(int)),
    }
    for d_conso, libelle, qte_jour, chambre_nom, res_id, res_uuid, occupant, client_id in lignes:
        if (qte_jour or 0) <= 0:
            continue
        nom_client = occupant or (clients_noms.get(client_id, "") if client_id is not None else "") or "Sans nom"
        agregats[d_conso][libelle][(res_id, res_uuid, chambre_nom or "—", nom_client)] += int(qte_jour)

    def _formater(cible: date) -> list[dict]:
        resultat = []
        for libelle in sorted(agregats[cible], key=str.casefold):
            details = [
                {
                    "reservation_id": res_id,
                    "reservation_uuid": res_uuid,
                    "chambre": ch_nom,
                    "client": nom,
                    "quantite": qte,
                }
                for (res_id, res_uuid, ch_nom, nom), qte in agregats[cible][libelle].items()
            ]
            details.sort(key=lambda item: (item["chambre"].casefold(), item["client"].casefold()))
            resultat.append(
                {"libelle": libelle, "total": sum(item["quantite"] for item in details), "details": details}
            )
        return resultat

    return {"jour": _formater(jour), "lendemain": _formater(lendemain)}


def _construire_caisse_et_activite(
    session: Session,
    jour: date,
    mouvements_departs: list[dict],
) -> tuple[dict, list[dict]]:
    tz = fuseau_hotel(session)
    borne_debut, borne_fin = _bornes_utc_pour_jours(jour, jour + timedelta(days=1))
    libelles = libelles_modes(modes_en_session(session))
    reglements = session.exec(
        select(Reglement).where(Reglement.date >= borne_debut).where(Reglement.date < borne_fin)
    ).all()

    totaux_modes: dict[str, int] = defaultdict(int)
    nb_modes: dict[str, int] = defaultdict(int)
    total_encaisse = 0
    nb_reglements = 0
    for reglement in reglements:
        if _en_local(reglement.date, tz).date() != jour:
            continue
        totaux_modes[reglement.mode] += reglement.montant_centimes
        nb_modes[reglement.mode] += 1
        total_encaisse += reglement.montant_centimes
        nb_reglements += 1

    par_mode = [
        {
            "code": code,
            "libelle": libelles.get(code, code),
            "montant_centimes": montant,
            "nb": nb_modes[code],
        }
        for code, montant in totaux_modes.items()
    ]
    par_mode.sort(key=lambda item: (-item["montant_centimes"], item["libelle"].casefold()))

    remplacees = select(Facture.remplace_id).where(Facture.remplace_id.is_not(None)).scalar_subquery()
    factures_jour = session.exec(
        select(Facture.total_a_payer_centimes).where(~Facture.id.in_(remplacees)).where(Facture.date_emission == jour)
    ).all()

    caisse = {
        "total_encaisse_centimes": total_encaisse,
        "nb_reglements": nb_reglements,
        "par_mode": par_mode,
        "reste_a_encaisser_departs_centimes": sum(max(ligne["solde_centimes"], 0) for ligne in mouvements_departs),
        "factures_emises_nb": len(factures_jour),
        "factures_emises_centimes": sum(int(total) for total in factures_jour),
    }

    entrees = session.exec(
        select(Historique)
        .options(
            selectinload(Historique.user),
            selectinload(Historique.reservation).selectinload(Reservation.client),
        )
        .order_by(Historique.date.desc(), Historique.id.desc())
        .limit(15)
    ).all()
    activite = [
        {
            "id": entree.id,
            "date": entree.date,
            "auteur": (
                entree.user.nom
                if entree.user
                else (f"API · {entree.auteur_api}" if entree.auteur_api else "Système")
            ),
            "description": entree.description,
            "reservation_id": entree.reservation_id,
            "reservation_uuid": entree.reservation.uuid if entree.reservation is not None else None,
            "client": _nom_client_reservation(entree.reservation) if entree.reservation is not None else None,
        }
        for entree in entrees
    ]
    return caisse, activite


def charger_dashboard_exploitation(jour: date | None = None, *, aujourd_hui: date | None = None) -> dict:
    with get_session() as session:
        aujourd_hui = aujourd_hui or aujourd_hui_hotel(session)
        jour = jour or aujourd_hui
        fin_7j = jour + timedelta(days=7)

        chambres = list(
            session.exec(
                select(Chambre)
                .options(selectinload(Chambre.type_de_chambre))
                .order_by(Chambre.etage, Chambre.position, Chambre.nom, Chambre.id)
            ).all()
        )
        types_chambre = list(session.exec(select(TypeChambre).order_by(TypeChambre.libelle, TypeChambre.id)).all())

        mouvements, alertes, sejours_jour = _construire_mouvements_et_alertes(session, jour, aujourd_hui)
        evenements_7j = evenements_visibles_en_session(session, jour, fin_7j)
        for ev in evenements_7j:
            ev["actif_ce_jour"] = ev["date_debut"] <= jour <= ev["date_fin"]
        evenements_7j.sort(key=lambda ev: (not ev["actif_ce_jour"], ev["rang"], ev["date_debut"], ev["id"] or 0))

        chambres_a_vendre = [ch for ch in chambres if not ch.non_vendable]
        ids_a_vendre = {ch.id for ch in chambres_a_vendre}
        chambres_ids = [ch.id for ch in chambres if ch.id is not None]
        bloquees_par_date = _bloquees_par_jour(evenements_7j, chambres_ids, jour, fin_7j)
        menage = _construire_menage(chambres, sejours_jour, bloquees_par_date[jour], jour)
        prestations = _construire_prestations(session, jour)
        caisse, activite = _construire_caisse_et_activite(session, jour, mouvements["departs"])

        sejours_7j = session.exec(
            select(Sejour.chambre_id, Sejour.date_debut, Sejour.date_fin)
            .join(Reservation, Reservation.id == Sejour.reservation_id)
            .where(Reservation.statut.notin_(STATUTS_INACTIFS))
            .where(Sejour.date_debut < fin_7j)
            .where(Sejour.date_fin > jour)
            .where(sejour_vendable())
        ).all()

    matrice = matrice_disponibilites(jour, fin_7j)
    par_type = disponibilites_par_type(matrice)
    prix_par_type = {t.id: round((t.prix_defaut or 0) * 100) for t in types_chambre}
    total_par_type = Counter(c.type_chambre_id for c in chambres_a_vendre)
    ce_soir_par_type = [
        {
            "id": type_info["id"],
            "libelle": type_info["libelle"],
            "libres": valeurs_type[0],
            "total": total_type,
            "prix_defaut_centimes": prix_par_type.get(type_info["id"], 0),
        }
        for type_info, valeurs_type in zip(par_type["types"], par_type["valeurs"], strict=True)
        if (total_type := total_par_type.get(type_info["id"], 0)) > 0
    ]
    sans_type_total = total_par_type.get(None, 0)
    sans_type_libres = sum(
        ligne[0]
        for ch, ligne in zip(matrice["chambres"], matrice["valeurs"], strict=True)
        if ch["type_chambre_id"] is None
    )

    occupees_7j: dict[date, set[int]] = {jour + timedelta(days=i): set() for i in range(7)}
    for ch_id, debut_s, fin_s in sejours_7j:
        cur = max(debut_s, jour)
        borne = min(fin_s, fin_7j)
        while cur < borne:
            occupees_7j[cur].add(ch_id)
            cur += timedelta(days=1)

    nb_chambres_total = len(chambres)
    prevision_7j = []
    for offset in range(7):
        d = jour + timedelta(days=offset)
        libres = sum(ligne[offset] for ligne in matrice["valeurs"])
        occupees = len(occupees_7j[d])
        bloquees = len(bloquees_par_date[d] & ids_a_vendre)
        vendables = max(len(chambres_a_vendre) - bloquees, 0)
        to = round(occupees / vendables * 100, 1) if vendables > 0 else 0.0
        prevision_7j.append(
            {
                "jour": d,
                "libres": libres,
                "occupees": occupees,
                "bloquees": bloquees,
                "vendables": vendables,
                "taux_occupation": to,
                "complet": libres == 0 and bool(chambres_a_vendre),
            }
        )

    sejours_arr_jour = [s for s in sejours_jour if s.date_debut == jour]
    sejours_dep_jour = [s for s in sejours_jour if s.date_fin == jour]
    sejours_nuit_jour = [s for s in sejours_jour if s.date_debut <= jour < s.date_fin]

    arrivees_total = len(sejours_arr_jour)
    arrivees_faites = sum(
        bool(s.arrive) or StatutReservation(str(s.reservation.statut)) == StatutReservation.parti
        for s in sejours_arr_jour
    )
    departs_total = len(sejours_dep_jour)
    departs_faits = sum(
        StatutReservation(str(s.reservation.statut)) == StatutReservation.parti for s in sejours_dep_jour
    )
    en_maison_adultes = sum(s.adultes for s in sejours_nuit_jour)
    en_maison_enfants = sum(s.enfants for s in sejours_nuit_jour)

    chambres_occupees = prevision_7j[0]["occupees"]
    chambres_bloquees = prevision_7j[0]["bloquees"]
    chambres_vendables = prevision_7j[0]["vendables"]
    chambres_libres = prevision_7j[0]["libres"]
    taux_occupation = prevision_7j[0]["taux_occupation"]

    nb_critiques = (
        len(alertes["arrivees_chambre_non_prete"])
        + len(alertes["departs_impayes"])
        + len(alertes["departs_passes_non_clotures"])
    )
    nb_attention = (
        len(alertes["departs_sans_facture"])
        + len(alertes["arrivees_passees_non_cochees"])
        + len(alertes["options_a_confirmer"])
    )

    indicateurs = {
        "arrivees_total": arrivees_total,
        "arrivees_faites": arrivees_faites,
        "arrivees_restantes": arrivees_total - arrivees_faites,
        "departs_total": departs_total,
        "departs_faits": departs_faits,
        "departs_restants": departs_total - departs_faits,
        "en_maison_chambres": len(sejours_nuit_jour),
        "en_maison_recouches": sum(s.date_debut < jour < s.date_fin for s in sejours_nuit_jour),
        "en_maison_adultes": en_maison_adultes,
        "en_maison_enfants": en_maison_enfants,
        "en_maison_personnes": en_maison_adultes + en_maison_enfants,
        "chambres_total": nb_chambres_total,
        "chambres_bloquees": chambres_bloquees,
        "chambres_vendables": chambres_vendables,
        "chambres_occupees": chambres_occupees,
        "chambres_libres": chambres_libres,
        "taux_occupation": taux_occupation,
        "chambres_non_pretes": menage["resume"]["non_pretes_total"],
        "chambres_pretes": menage["resume"]["pretes_total"],
        "nb_alertes_critiques": nb_critiques,
        "nb_alertes_attention": nb_attention,
        "nb_alertes_total": nb_critiques + nb_attention,
    }

    wubook_actif = liaison_wubook_hotel() != LiaisonWubook.aucune
    if wubook_actif:
        en_attente, telecharge_le = lister_reservations_internet(aujourd_hui=aujourd_hui, afficher_ignorees=False)
        sync_dispos = etat_sync_disponibilites()
        wubook = {
            "actif": True,
            "nb_total": len(en_attente),
            "nb_nouvelles": sum(item["statut"] == StatutReservationInternet.nouvelle for item in en_attente),
            "nb_modifications": sum(item["statut"] == StatutReservationInternet.modification for item in en_attente),
            "nb_annulations": sum(item["statut"] == StatutReservationInternet.annulation for item in en_attente),
            "telecharge_le": telecharge_le,
            "environnement": sync_dispos.environnement,
            "upload_autorise": sync_dispos.upload_autorise,
            "auto_active": sync_dispos.auto_active,
            "dernier_envoi_le": sync_dispos.dernier_envoi_le,
            "derniere_erreur": sync_dispos.derniere_erreur,
            "nb_jours_en_attente": sync_dispos.nb_jours_en_attente,
            "prochain_envoi_le": sync_dispos.prochain_envoi_le,
            "dates_reportees_ota": sync_dispos.dates_reportees_ota,
        }
    else:
        wubook = {
            "actif": False,
            "nb_total": 0,
            "nb_nouvelles": 0,
            "nb_modifications": 0,
            "nb_annulations": 0,
            "telecharge_le": None,
            "environnement": None,
            "upload_autorise": False,
            "auto_active": False,
            "dernier_envoi_le": None,
            "derniere_erreur": None,
            "nb_jours_en_attente": 0,
            "prochain_envoi_le": None,
            "dates_reportees_ota": (),
        }

    return {
        "jour": jour,
        "aujourd_hui": aujourd_hui,
        "indicateurs": indicateurs,
        "mouvements": mouvements,
        "alertes": alertes,
        "wubook": wubook,
        "menage": menage,
        "prestations": prestations,
        "disponibilites": {
            "ce_soir_par_type": ce_soir_par_type,
            "sans_type_libres": sans_type_libres,
            "sans_type_total": sans_type_total,
            "prevision_7j": prevision_7j,
        },
        "evenements": evenements_7j,
        "caisse": caisse,
        "activite": activite,
    }


def _mois_suivant(premier: date) -> date:
    if premier.month == 12:
        return date(premier.year + 1, 1, 1)
    return date(premier.year, premier.month + 1, 1)


def _mois_precedent(premier: date) -> date:
    if premier.month == 1:
        return date(premier.year - 1, 12, 1)
    return date(premier.year, premier.month - 1, 1)


def _resoudre_periode(periode: str, aujourd_hui: date) -> tuple[str, date, date, date, date]:
    cle = periode if periode in PERIODES_PILOTAGE else "mois_en_cours"
    if cle == "mois_en_cours":
        debut = aujourd_hui.replace(day=1)
        fin = _mois_suivant(debut)
        debut_prec = _mois_precedent(debut)
        fin_prec = debut
    elif cle == "mois_precedent":
        fin = aujourd_hui.replace(day=1)
        debut = _mois_precedent(fin)
        debut_prec = _mois_precedent(debut)
        fin_prec = debut
    elif cle == "7_derniers_jours":
        fin = aujourd_hui + timedelta(days=1)
        debut = aujourd_hui - timedelta(days=6)
        debut_prec = debut - timedelta(days=7)
        fin_prec = debut
    elif cle == "30_derniers_jours":
        fin = aujourd_hui + timedelta(days=1)
        debut = aujourd_hui - timedelta(days=29)
        debut_prec = debut - timedelta(days=30)
        fin_prec = debut
    elif cle == "30_prochains_jours":
        debut = aujourd_hui
        fin = aujourd_hui + timedelta(days=30)
        debut_prec = debut - timedelta(days=30)
        fin_prec = debut
    else:
        debut = date(aujourd_hui.year, 1, 1)
        fin = date(aujourd_hui.year + 1, 1, 1)
        debut_prec = date(aujourd_hui.year - 1, 1, 1)
        fin_prec = debut
    return cle, debut, fin, debut_prec, fin_prec


def _montants_par_nuit_sejour(sejour: Sejour, debut: date, fin: date) -> list[tuple[date, int]]:
    n_total = nuits(sejour.date_debut, sejour.date_fin)
    if n_total <= 0:
        return []
    d_debut = max(sejour.date_debut, debut)
    d_fin = min(sejour.date_fin, fin)
    if d_fin <= d_debut:
        return []
    nuit_courante = d_debut
    resultat: list[tuple[date, int]] = []
    if sejour.montant_total_centimes is None:
        while nuit_courante < d_fin:
            resultat.append((nuit_courante, sejour.prix_nuit_centimes))
            nuit_courante += timedelta(days=1)
        return resultat
    base, reste = divmod(sejour.montant_total_centimes, n_total)
    while nuit_courante < d_fin:
        index = (nuit_courante - sejour.date_debut).days
        montant = base + (1 if index < reste else 0)
        resultat.append((nuit_courante, montant))
        nuit_courante += timedelta(days=1)
    return resultat


def _taxe_sejour_periode(sejour: Sejour, debut: date, fin: date, n_periode: int, n_total: int) -> int:
    total = 0
    for ligne in sejour.taxes_sejour:
        if StatutCollecteTaxe(str(ligne.statut_collecte)) is not StatutCollecteTaxe.a_collecter:
            continue
        dates_ligne = [selection.date for selection in ligne.dates]
        if ModeCalculTaxeSejour(str(ligne.mode_calcul)) is ModeCalculTaxeSejour.forfait_sejour:
            nb_total_ligne = len(dates_ligne) if dates_ligne else n_total
            nb_dans_periode = sum(1 for jour in dates_ligne if debut <= jour < fin) if dates_ligne else n_periode
            if nb_total_ligne > 0 and nb_dans_periode > 0:
                montant_total = ligne.quantite * ligne.prix_unitaire_centimes
                total += int(
                    (Decimal(montant_total * nb_dans_periode) / Decimal(nb_total_ligne)).quantize(
                        Decimal(1), rounding=ROUND_HALF_UP
                    )
                )
        else:
            nb_nuits_periode = sum(1 for jour in dates_ligne if debut <= jour < fin) if dates_ligne else n_periode
            total += ligne.quantite_par_nuit * nb_nuits_periode * ligne.prix_unitaire_centimes
    return total


def _calculer_metriques_periode(
    session: Session,
    debut: date,
    fin: date,
    chambres: list[Chambre],
    types_map: dict[int, str],
    *,
    avec_details: bool = False,
    mode_mensuel: bool = False,
) -> dict:
    from ma_receptionniste.models import Consommation, ConsommationDate

    nb_jours = (fin - debut).days
    jours_periode = [debut + timedelta(days=i) for i in range(nb_jours)]
    chambres_ids = [ch.id for ch in chambres if ch.id is not None]
    chambres_type_map = {ch.id: ch.type_chambre_id for ch in chambres if ch.id is not None}

    evenements = evenements_visibles_en_session(session, debut, fin)
    bloquees_par_date = _bloquees_par_jour(evenements, chambres_ids, debut, fin)

    nuits_bloquees = sum(len(bloquees_par_date[d]) for d in jours_periode)
    nuits_vendables = len(chambres) * nb_jours - nuits_bloquees

    lignes_sejours = session.exec(
        select(Sejour, Reservation)
        .join(Reservation, Reservation.id == Sejour.reservation_id)
        .options(selectinload(Sejour.taxes_sejour).selectinload(SejourTaxeSejour.dates))
        .where(Reservation.statut.notin_(STATUTS_INACTIFS))
        .where(Sejour.date_debut < fin)
        .where(Sejour.date_fin > debut)
        .where(sejour_vendable())
    ).all()

    paires_occupees: set[tuple[date, int]] = set()
    nuits_vendues = 0
    ca_hebergement = 0
    ca_taxe = 0
    reservations_actives: set[int] = set()

    occupees_par_jour: dict[date, set[int]] = defaultdict(set)
    ca_par_jour: dict[date, int] = defaultdict(int)
    canaux_stats: dict[str, dict] = {}
    types_stats: dict[str, dict] = {}

    for sejour, reservation in lignes_sejours:
        n_total = nuits(sejour.date_debut, sejour.date_fin)
        if n_total <= 0:
            continue
        nuits_montants = _montants_par_nuit_sejour(sejour, debut, fin)
        if not nuits_montants:
            continue
        n_periode = len(nuits_montants)
        heb = sum(montant for _, montant in nuits_montants)
        taxe = _taxe_sejour_periode(sejour, debut, fin, n_periode, n_total)

        nuits_vendues += n_periode
        ca_hebergement += heb
        ca_taxe += taxe
        if reservation.id is not None:
            reservations_actives.add(reservation.id)

        for d_nuit, montant_nuit in nuits_montants:
            paires_occupees.add((d_nuit, sejour.chambre_id))
            if avec_details:
                occupees_par_jour[d_nuit].add(sejour.chambre_id)
                ca_par_jour[d_nuit] += montant_nuit

        if avec_details:
            canal = reservation.partenaire or "Non renseigné"
            entree_canal = canaux_stats.setdefault(
                canal, {"canal": canal, "reservations_ids": set(), "nuits": 0, "ca_hebergement_centimes": 0}
            )
            if reservation.id is not None:
                entree_canal["reservations_ids"].add(reservation.id)
            entree_canal["nuits"] += n_periode
            entree_canal["ca_hebergement_centimes"] += heb

            type_id = (
                sejour.type_chambre_id
                if sejour.type_chambre_id is not None
                else chambres_type_map.get(sejour.chambre_id)
            )
            libelle_type = types_map.get(type_id, "Sans type") if type_id is not None else "Sans type"
            entree_type = types_stats.setdefault(
                libelle_type,
                {"type_chambre": libelle_type, "nuits_vendues": 0, "nuits_vendables": 0, "ca_hebergement_centimes": 0},
            )
            entree_type["nuits_vendues"] += n_periode
            entree_type["ca_hebergement_centimes"] += heb

    lignes_recurrentes = session.exec(
        select(Consommation.quantite_par_jour, Consommation.prix_unitaire_centimes)
        .join(ConsommationDate, ConsommationDate.consommation_id == Consommation.id)
        .join(Reservation, Reservation.id == Consommation.reservation_id)
        .where(Reservation.statut.notin_(STATUTS_INACTIFS))
        .where(Consommation.quantite_par_jour.is_not(None))
        .where(ConsommationDate.date >= debut)
        .where(ConsommationDate.date < fin)
        .where(consommation_vendable())
    ).all()
    ca_consommations = sum(int(qte) * int(pu) for qte, pu in lignes_recurrentes if qte is not None)

    borne_debut, borne_fin = _bornes_utc_pour_jours(debut, fin)
    ponctuelles = session.exec(
        select(Consommation)
        .join(Reservation, Reservation.id == Consommation.reservation_id)
        .where(Reservation.statut.notin_(STATUTS_INACTIFS))
        .where(Consommation.quantite_par_jour.is_(None))
        .where(Consommation.date >= borne_debut)
        .where(Consommation.date < borne_fin)
        .where(consommation_vendable())
    ).all()
    for conso in ponctuelles:
        if debut <= _en_local(conso.date, fuseau_hotel(session)).date() < fin:
            ca_consommations += montant_consommation(conso)

    nuits_occupees = len(paires_occupees)
    taux_occupation = round(nuits_occupees / nuits_vendables * 100, 1) if nuits_vendables > 0 else 0.0
    ca_total = ca_hebergement + ca_consommations + ca_taxe
    adr = round(ca_hebergement / nuits_vendues) if nuits_vendues > 0 else 0
    revpar = round(ca_hebergement / nuits_vendables) if nuits_vendables > 0 else 0

    resultat: dict = {
        "nuits_vendables": nuits_vendables,
        "nuits_bloquees": nuits_bloquees,
        "nuits_occupees": nuits_occupees,
        "nuits_vendues": nuits_vendues,
        "taux_occupation": taux_occupation,
        "ca_hebergement_centimes": ca_hebergement,
        "ca_consommations_centimes": ca_consommations,
        "ca_taxe_sejour_centimes": ca_taxe,
        "ca_total_centimes": ca_total,
        "adr_centimes": adr,
        "revpar_centimes": revpar,
        "nb_reservations": len(reservations_actives),
    }
    if not avec_details:
        return resultat

    durees: list[int] = []
    if reservations_actives:
        res_avec_sejours = session.exec(
            select(Reservation)
            .where(Reservation.id.in_(reservations_actives))
            .options(selectinload(Reservation.sejours))
        ).all()
        non_vendables = chambres_non_vendables(session)
        for res in res_avec_sejours:
            sejours = sejours_vendables(res.sejours, non_vendables)
            if not sejours:
                continue
            d_min = min(s.date_debut for s in sejours)
            d_max = max(s.date_fin for s in sejours)
            if debut <= d_min < fin:
                durees.append(nuits(d_min, d_max))
    resultat["duree_moyenne_sejour"] = round(sum(durees) / len(durees), 1) if durees else 0.0

    if mode_mensuel:
        par_mois: dict[int, dict] = {
            mois: {
                "label": _MOIS_COURTS[mois - 1],
                "nuits_occupees": 0,
                "nuits_vendables": 0,
                "ca_hebergement_centimes": 0,
            }
            for mois in range(1, 13)
        }
        for d in jours_periode:
            m = par_mois[d.month]
            m["nuits_vendables"] += max(len(chambres) - len(bloquees_par_date[d]), 0)
            m["nuits_occupees"] += len(occupees_par_jour[d])
            m["ca_hebergement_centimes"] += ca_par_jour[d]
        serie = []
        for mois in range(1, 13):
            m = par_mois[mois]
            nv = m["nuits_vendables"]
            serie.append(
                {
                    "label": m["label"],
                    "taux_occupation": round(m["nuits_occupees"] / nv * 100, 1) if nv > 0 else 0.0,
                    "nuits_occupees": m["nuits_occupees"],
                    "nuits_vendables": nv,
                    "ca_hebergement_centimes": m["ca_hebergement_centimes"],
                }
            )
    else:
        serie = []
        for d in jours_periode:
            nv = max(len(chambres) - len(bloquees_par_date[d]), 0)
            no = len(occupees_par_jour[d])
            serie.append(
                {
                    "jour": d,
                    "label": d.strftime("%d/%m"),
                    "taux_occupation": round(no / nv * 100, 1) if nv > 0 else 0.0,
                    "nuits_occupees": no,
                    "nuits_vendables": nv,
                    "ca_hebergement_centimes": ca_par_jour[d],
                }
            )

    par_canal = []
    for entree in canaux_stats.values():
        n_canal = entree["nuits"]
        ca_canal = entree["ca_hebergement_centimes"]
        par_canal.append(
            {
                "canal": entree["canal"],
                "reservations": len(entree["reservations_ids"]),
                "nuits": n_canal,
                "ca_hebergement_centimes": ca_canal,
                "part_nuits_pct": round(n_canal / nuits_vendues * 100, 1) if nuits_vendues > 0 else 0.0,
                "part_ca_pct": round(ca_canal / ca_hebergement * 100, 1) if ca_hebergement > 0 else 0.0,
                "adr_centimes": round(ca_canal / n_canal) if n_canal > 0 else 0,
            }
        )
    par_canal.sort(key=lambda item: (-item["ca_hebergement_centimes"], -item["nuits"], item["canal"].casefold()))

    for d in jours_periode:
        bloquees_d = bloquees_par_date[d]
        for ch in chambres:
            if ch.id in bloquees_d:
                continue
            lib_type = types_map.get(ch.type_chambre_id, "Sans type") if ch.type_chambre_id is not None else "Sans type"
            entree_type = types_stats.setdefault(
                lib_type,
                {"type_chambre": lib_type, "nuits_vendues": 0, "nuits_vendables": 0, "ca_hebergement_centimes": 0},
            )
            entree_type["nuits_vendables"] += 1

    par_type = []
    for entree in types_stats.values():
        nv_t = entree["nuits_vendables"]
        n_t = entree["nuits_vendues"]
        ca_t = entree["ca_hebergement_centimes"]
        if nv_t == 0 and n_t == 0 and ca_t == 0:
            continue
        par_type.append(
            {
                "type_chambre": entree["type_chambre"],
                "nuits_vendues": n_t,
                "nuits_vendables": nv_t,
                "taux_occupation": round(n_t / nv_t * 100, 1) if nv_t > 0 else 0.0,
                "ca_hebergement_centimes": ca_t,
                "adr_centimes": round(ca_t / n_t) if n_t > 0 else 0,
            }
        )
    par_type.sort(
        key=lambda item: (-item["ca_hebergement_centimes"], -item["nuits_vendues"], item["type_chambre"].casefold())
    )

    resultat["serie"] = serie
    resultat["par_canal"] = par_canal
    resultat["par_type"] = par_type
    return resultat


def charger_dashboard_pilotage(
    periode: str = "mois_en_cours",
    *,
    aujourd_hui: date | None = None,
    du: date | None = None,
    au: date | None = None,
) -> dict:
    """Indicateurs de pilotage sur une période toute faite, ou sur ``[du, au]`` inclus si les deux sont donnés.

    Une période libre se compare à la période de même durée qui la précède immédiatement.
    """
    with get_session() as session:
        aujourd_hui = aujourd_hui or aujourd_hui_hotel(session)
        if du is not None and au is not None:
            if au < du:
                raise ValueError("La date de fin doit être postérieure ou égale à la date de début.")
            cle_periode, debut, fin = PERIODE_PERSONNALISEE, du, au + timedelta(days=1)
            debut_prec, fin_prec = debut - (fin - debut), debut
        else:
            cle_periode, debut, fin, debut_prec, fin_prec = _resoudre_periode(periode, aujourd_hui)
        tz = fuseau_hotel(session)
        chambres = list(
            session.exec(
                select(Chambre)
                .where(Chambre.non_vendable.is_(False))
                .order_by(Chambre.position, Chambre.nom, Chambre.id)
            ).all()
        )
        types_map = {
            t.id: t.libelle.strip()
            for t in session.exec(select(TypeChambre)).all()
            if t.id is not None and t.libelle and t.libelle.strip()
        }

        courant = _calculer_metriques_periode(
            session,
            debut,
            fin,
            chambres,
            types_map,
            avec_details=True,
            mode_mensuel=(cle_periode == "annee_en_cours"),
        )
        precedent = _calculer_metriques_periode(session, debut_prec, fin_prec, chambres, types_map)

        # Encaissements et factures sur [debut, fin)
        libelles = libelles_modes(modes_en_session(session))
        borne_debut, borne_fin = _bornes_utc_pour_jours(debut, fin)
        reglements = session.exec(
            select(Reglement).where(Reglement.date >= borne_debut).where(Reglement.date < borne_fin)
        ).all()
        totaux_modes: dict[str, int] = defaultdict(int)
        nb_modes: dict[str, int] = defaultdict(int)
        total_encaisse = 0
        nb_reglements = 0
        for reglement in reglements:
            if not (debut <= _en_local(reglement.date, tz).date() < fin):
                continue
            totaux_modes[reglement.mode] += reglement.montant_centimes
            nb_modes[reglement.mode] += 1
            total_encaisse += reglement.montant_centimes
            nb_reglements += 1

        par_mode = [
            {
                "code": code,
                "libelle": libelles.get(code, code),
                "montant_centimes": montant,
                "nb": nb_modes[code],
            }
            for code, montant in totaux_modes.items()
        ]
        par_mode.sort(key=lambda item: (-item["montant_centimes"], item["libelle"].casefold()))

        remplacees = select(Facture.remplace_id).where(Facture.remplace_id.is_not(None)).scalar_subquery()
        factures = session.exec(
            select(Facture.total_a_payer_centimes)
            .where(~Facture.id.in_(remplacees))
            .where(Facture.date_emission >= debut)
            .where(Facture.date_emission < fin)
        ).all()

        # Pick-up 24h / 7j et annulations 7j
        debut_7j = aujourd_hui - timedelta(days=6)
        debut_24h = aujourd_hui - timedelta(days=1)
        fin_inclus = aujourd_hui + timedelta(days=1)
        b_pickup_debut, b_pickup_fin = _bornes_utc_pour_jours(debut_7j, fin_inclus)
        creees_7j = session.exec(
            select(Reservation)
            .where(Reservation.statut.notin_(STATUTS_INACTIFS))
            .where(Reservation.date_creation >= b_pickup_debut)
            .where(Reservation.date_creation < b_pickup_fin)
            .where(reservation_vendable())
            .options(selectinload(Reservation.sejours))
        ).all()

        pickup_24h = {"reservations": 0, "nuits": 0, "ca_hebergement_centimes": 0}
        pickup_7j = {"reservations": 0, "nuits": 0, "ca_hebergement_centimes": 0, "annulations": 0, "no_shows": 0}
        non_vendables = chambres_non_vendables(session)
        for res in creees_7j:
            jour_cree = _en_local(res.date_creation, tz).date()
            if not (debut_7j <= jour_cree <= aujourd_hui):
                continue
            sejours = sejours_vendables(res.sejours, non_vendables)
            nuits_res = sum(nuits(s.date_debut, s.date_fin) for s in sejours)
            ca_res = sum(montant_sejour(s) for s in sejours)
            pickup_7j["reservations"] += 1
            pickup_7j["nuits"] += nuits_res
            pickup_7j["ca_hebergement_centimes"] += ca_res
            if debut_24h <= jour_cree <= aujourd_hui:
                pickup_24h["reservations"] += 1
                pickup_24h["nuits"] += nuits_res
                pickup_24h["ca_hebergement_centimes"] += ca_res

        def _compter_inactifs_7j(statut_cible: StatutReservation, prefixe_historique: str) -> int:
            horodatees = session.exec(
                select(Reservation.id, Reservation.annulee_le)
                .where(Reservation.statut == statut_cible)
                .where(Reservation.annulee_le.is_not(None))
                .where(Reservation.annulee_le >= b_pickup_debut)
                .where(Reservation.annulee_le < b_pickup_fin)
                .where(reservation_vendable())
            ).all()
            ids_comptes = {
                res_id
                for res_id, moment in horodatees
                if debut_7j <= _en_local(moment, tz).date() <= aujourd_hui
            }
            historiques = session.exec(
                select(Historique.reservation_id, Historique.date)
                .join(Reservation, Reservation.id == Historique.reservation_id)
                .where(Reservation.statut == statut_cible)
                .where(Reservation.annulee_le.is_(None))
                .where(Historique.description.like(f"{prefixe_historique}%"))
                .where(Historique.date >= b_pickup_debut)
                .where(Historique.date < b_pickup_fin)
                .where(reservation_vendable())
            ).all()
            for res_id, moment in historiques:
                if debut_7j <= _en_local(moment, tz).date() <= aujourd_hui:
                    ids_comptes.add(res_id)
            return len(ids_comptes)

        pickup_7j["annulations"] = _compter_inactifs_7j(StatutReservation.annulee, "Réservation annulée")
        pickup_7j["no_shows"] = _compter_inactifs_7j(StatutReservation.no_show, "No-show déclaré")

    deltas = {
        "taux_occupation_pts": round(courant["taux_occupation"] - precedent["taux_occupation"], 1),
        "adr_centimes": courant["adr_centimes"] - precedent["adr_centimes"],
        "revpar_centimes": courant["revpar_centimes"] - precedent["revpar_centimes"],
        "ca_total_centimes": courant["ca_total_centimes"] - precedent["ca_total_centimes"],
    }

    indicateurs = {
        **{
            cle: courant[cle]
            for cle in (
                "nuits_vendables",
                "nuits_bloquees",
                "nuits_occupees",
                "nuits_vendues",
                "taux_occupation",
                "ca_hebergement_centimes",
                "ca_consommations_centimes",
                "ca_taxe_sejour_centimes",
                "ca_total_centimes",
                "adr_centimes",
                "revpar_centimes",
                "duree_moyenne_sejour",
                "nb_reservations",
            )
        },
        "deltas": deltas,
    }

    return {
        "periode": cle_periode,
        "periode_libelle": (
            f"Du {debut:%d/%m/%Y} au {fin - timedelta(days=1):%d/%m/%Y}"
            if cle_periode == PERIODE_PERSONNALISEE
            else PERIODES_PILOTAGE[cle_periode]
        ),
        "debut": debut,
        "fin_incluse": fin - timedelta(days=1),
        "nb_chambres": len(chambres),
        "indicateurs": indicateurs,
        "serie": courant["serie"],
        "par_canal": courant["par_canal"],
        "par_type": courant["par_type"],
        "encaissements": {
            "total_centimes": total_encaisse,
            "nb_reglements": nb_reglements,
            "par_mode": par_mode,
            "factures_emises_nb": len(factures),
            "factures_emises_centimes": sum(int(total) for total in factures),
        },
        "pickup": {
            "dernieres_24h": pickup_24h,
            "derniers_7j": pickup_7j,
        },
    }
