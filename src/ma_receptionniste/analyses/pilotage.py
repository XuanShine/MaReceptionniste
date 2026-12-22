"""Analyses de pilotage direction : KPIs avancés, N vs N-1, semaine/week-end, saisonnalité et budgets."""

from __future__ import annotations

import calendar
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta

from sqlmodel import Session, select

from ma_receptionniste.analyses.communs import (
    JOURS_COURTS,
    MOIS_COURTS,
    bloquees_par_jour,
    bornes_periode,
    charger_commissions_map,
    cle_normalisee,
    consommations_ttc_periode,
    libelle_plage,
    montants_par_nuit_valeurs,
    periode_comparaison,
    prorata_taxe_sejour,
)
from ma_receptionniste.db import get_session
from ma_receptionniste.evenements import evenements_visibles_en_session
from ma_receptionniste.facturation import aujourd_hui_hotel, fuseau_hotel, nuits
from ma_receptionniste.models import (
    STATUTS_INACTIFS,
    Chambre,
    ModeCalculTaxeSejour,
    ObjectifMensuel,
    Reservation,
    Sejour,
    SejourTaxeSejour,
    SejourTaxeSejourDate,
)
from ma_receptionniste.vendabilite import sejour_vendable

__all__ = [
    "ErreurObjectif",
    "IndicateursPilotage",
    "LigneJourSemaine",
    "LigneSaisonnalite",
    "ObjectifPeriode",
    "PointSeriePilotage",
    "RapportPilotage",
    "charger_pilotage",
    "enregistrer_objectif_mensuel",
    "lister_objectifs_annee",
    "supprimer_objectif_mensuel",
]


class ErreurObjectif(ValueError):
    """Erreur de validation sur un objectif mensuel."""


@dataclass(frozen=True)
class IndicateursPilotage:
    nuits_vendables: int
    nuits_bloquees: int
    nuits_occupees: int
    nuits_vendues: int
    taux_occupation: float
    ca_hebergement_centimes: int
    ca_consommations_centimes: int
    ca_taxe_sejour_centimes: int
    ca_total_centimes: int
    commissions_centimes: int
    ca_net_centimes: int
    adr_centimes: int
    revpar_centimes: int
    trevpar_centimes: int
    net_revpar_centimes: int
    alos: float
    nb_reservations: int
    indice_occupation: float
    manque_a_gagner_blocage_centimes: int


@dataclass(frozen=True)
class ObjectifPeriode:
    renseigne: bool
    ca_hebergement_centimes: int
    ca_total_centimes: int
    taux_occupation_cible: float
    adr_cible_centimes: int
    atteinte_ca_heb_pct: float
    atteinte_ca_total_pct: float
    ecart_ca_heb_centimes: int
    ecart_ca_total_centimes: int


@dataclass(frozen=True)
class PointSeriePilotage:
    label: str
    nuits_occupees: int
    nuits_vendables: int
    taux_occupation: float
    taux_occupation_comp: float
    ca_hebergement_centimes: int
    ca_consommations_centimes: int
    adr_centimes: int
    revpar_centimes: int


@dataclass(frozen=True)
class LigneJourSemaine:
    libelle: str
    nuits_vendables: int
    nuits_occupees: int
    taux_occupation: float
    adr_centimes: int
    revpar_centimes: int
    ca_hebergement_centimes: int


@dataclass(frozen=True)
class LigneSaisonnalite:
    mois: int
    libelle: str
    taux_occupation: float
    taux_occupation_n1: float
    ecart_to_pts: float
    adr_centimes: int
    adr_n1_centimes: int
    revpar_centimes: int
    revpar_n1_centimes: int
    ca_hebergement_centimes: int
    ca_hebergement_n1_centimes: int
    objectif_ca_heb_centimes: int
    atteinte_pct: float


@dataclass(frozen=True)
class RapportPilotage:
    debut: date
    fin_incluse: date
    libelle_periode: str
    cle_periode: str
    comparaison: str
    debut_comp: date
    fin_comp_incluse: date
    libelle_comp: str
    mode_mensuel: bool
    indicateurs: IndicateursPilotage
    indicateurs_comp: IndicateursPilotage
    delta_to_pts: float
    delta_adr_centimes: int
    delta_revpar_centimes: int
    delta_trevpar_centimes: int
    delta_net_revpar_centimes: int
    delta_ca_total_centimes: int
    delta_ca_net_centimes: int
    delta_alos: float
    objectif: ObjectifPeriode
    serie: tuple[PointSeriePilotage, ...]
    par_jour_semaine: tuple[LigneJourSemaine, ...]
    semaine_vs_weekend: tuple[LigneJourSemaine, ...]
    saisonnalite_annuelle: tuple[LigneSaisonnalite, ...]
    annee_saisonnalite: int


def lister_objectifs_annee(annee: int) -> list[ObjectifMensuel]:
    with get_session() as session:
        lignes = list(
            session.exec(
                select(ObjectifMensuel).where(ObjectifMensuel.annee == int(annee)).order_by(ObjectifMensuel.mois.asc())
            ).all()
        )
        for ligne in lignes:
            session.expunge(ligne)
        return lignes


def enregistrer_objectif_mensuel(
    annee: int,
    mois: int,
    *,
    ca_hebergement_centimes: int = 0,
    ca_total_centimes: int = 0,
    taux_occupation_cible_dixiemes: int = 0,
    adr_cible_centimes: int = 0,
) -> ObjectifMensuel:
    annee_i = int(annee)
    mois_i = int(mois)
    if not (2000 <= annee_i <= 2100):
        raise ErreurObjectif("L'année doit être comprise entre 2000 et 2100.")
    if not (1 <= mois_i <= 12):
        raise ErreurObjectif("Le mois doit être compris entre 1 et 12.")
    ca_heb = int(ca_hebergement_centimes)
    ca_tot = int(ca_total_centimes)
    to_cible = int(taux_occupation_cible_dixiemes)
    adr_cible = int(adr_cible_centimes)
    if ca_heb < 0 or ca_tot < 0 or adr_cible < 0:
        raise ErreurObjectif("Les montants cibles doivent être positifs ou nuls.")
    if not (0 <= to_cible <= 1000):
        raise ErreurObjectif("Le taux d'occupation cible doit être compris entre 0 et 100 %.")
    with get_session() as session:
        obj = session.exec(
            select(ObjectifMensuel).where(ObjectifMensuel.annee == annee_i, ObjectifMensuel.mois == mois_i)
        ).first()
        if obj is None:
            obj = ObjectifMensuel(
                annee=annee_i,
                mois=mois_i,
                ca_hebergement_centimes=ca_heb,
                ca_total_centimes=ca_tot,
                taux_occupation_cible_dixiemes=to_cible,
                adr_cible_centimes=adr_cible,
            )
        else:
            obj.ca_hebergement_centimes = ca_heb
            obj.ca_total_centimes = ca_tot
            obj.taux_occupation_cible_dixiemes = to_cible
            obj.adr_cible_centimes = adr_cible
        session.add(obj)
        session.commit()
        session.refresh(obj)
        session.expunge(obj)
        return obj


def supprimer_objectif_mensuel(annee: int, mois: int) -> bool:
    with get_session() as session:
        obj = session.exec(
            select(ObjectifMensuel).where(ObjectifMensuel.annee == int(annee), ObjectifMensuel.mois == int(mois))
        ).first()
        if obj is None:
            return False
        session.delete(obj)
        session.commit()
        return True


def _calculer_taxe_sejours_scalaires(
    session: Session,
    sejours_info: dict[int, tuple[int, int]],
    debut: date,
    fin_exclue: date,
) -> int:
    """Calcule la taxe de séjour sur [debut, fin_exclue) sans charger les graphes ORM Sejour."""
    if not sejours_info:
        return 0
    ids = sorted(sejours_info)
    lignes_taxe: list[tuple[int, ModeCalculTaxeSejour, int, int, int, int]] = []
    ids_non_forfait: list[int] = []
    for i in range(0, len(ids), 1000):
        lot = ids[i : i + 1000]
        for tid, sid, mode_raw, qte, qte_nuit, pu in session.exec(
            select(
                SejourTaxeSejour.id,
                SejourTaxeSejour.sejour_id,
                SejourTaxeSejour.mode_calcul,
                SejourTaxeSejour.quantite,
                SejourTaxeSejour.quantite_par_nuit,
                SejourTaxeSejour.prix_unitaire_centimes,
            ).where(SejourTaxeSejour.sejour_id.in_(lot))
        ).all():
            mode = (
                mode_raw
                if isinstance(mode_raw, ModeCalculTaxeSejour)
                else ModeCalculTaxeSejour(str(mode_raw))
            )
            lignes_taxe.append((int(tid), int(sid), mode, int(qte), int(qte_nuit), int(pu)))
            if mode is not ModeCalculTaxeSejour.forfait_sejour:
                ids_non_forfait.append(int(tid))

    if not lignes_taxe:
        return 0

    dates_par_ligne: dict[int, list[date]] = defaultdict(list)
    for i in range(0, len(ids_non_forfait), 1000):
        lot = ids_non_forfait[i : i + 1000]
        for tid, jour in session.exec(
            select(SejourTaxeSejourDate.sejour_taxe_sejour_id, SejourTaxeSejourDate.date).where(
                SejourTaxeSejourDate.sejour_taxe_sejour_id.in_(lot)
            )
        ).all():
            dates_par_ligne[int(tid)].append(jour)

    total = 0
    for tid, sid, mode, qte, qte_nuit, pu in lignes_taxe:
        n_periode, n_total = sejours_info[sid]
        if mode is ModeCalculTaxeSejour.forfait_sejour:
            total += prorata_taxe_sejour(qte * pu, n_periode, n_total)
        else:
            dates_ligne = dates_par_ligne.get(tid)
            nb_nuits_periode = (
                sum(1 for jour in dates_ligne if debut <= jour < fin_exclue) if dates_ligne else n_periode
            )
            total += qte_nuit * nb_nuits_periode * pu
    return total


def _calculer_bloc(
    session: Session,
    debut: date,
    fin_exclue: date,
    chambres: list[Chambre],
    commissions_map: dict[str, int],
    tz,
) -> dict:
    nb_jours = max((fin_exclue - debut).days, 0)
    jours = [debut + timedelta(days=i) for i in range(nb_jours)]
    chambres_ids = [ch.id for ch in chambres if ch.id is not None]
    evenements = evenements_visibles_en_session(session, debut, fin_exclue) if nb_jours > 0 else []
    bloquees = bloquees_par_jour(evenements, chambres_ids, debut, fin_exclue)

    nuits_bloquees = sum(len(bloquees[d]) for d in jours)
    nuits_vendables_jour = {d: max(len(chambres) - len(bloquees[d]), 0) for d in jours}
    nuits_vendables = sum(nuits_vendables_jour.values())

    lignes = (
        session.exec(
            select(
                Sejour.id,
                Sejour.reservation_id,
                Sejour.chambre_id,
                Sejour.date_debut,
                Sejour.date_fin,
                Sejour.prix_nuit_centimes,
                Sejour.montant_total_centimes,
                Sejour.adultes,
                Sejour.enfants,
                Reservation.partenaire,
            )
            .join(Reservation, Reservation.id == Sejour.reservation_id)
            .where(Reservation.statut.notin_(STATUTS_INACTIFS))
            .where(Sejour.date_debut < fin_exclue)
            .where(Sejour.date_fin > debut)
            .where(sejour_vendable())
        ).all()
        if nb_jours > 0
        else []
    )
    paires_occupees: set[tuple[date, int]] = set()
    occupees_par_jour: dict[date, set[int]] = defaultdict(set)
    ca_heb_par_jour: dict[date, int] = defaultdict(int)
    vendues_par_jour: dict[date, int] = defaultdict(int)
    nuits_vendues = 0
    ca_heb = 0
    commissions = 0
    personnes_nuits = 0
    reservations_actives: set[int] = set()
    bornes_res: dict[int, tuple[date, date]] = {}
    sejours_taxe_info: dict[int, tuple[int, int]] = {}

    for sej_id, res_id, chambre_id, d_deb, d_fin, prix_nuit, montant_tot, adultes, enfants, partenaire in lignes:
        n_total = nuits(d_deb, d_fin)
        if n_total <= 0:
            continue
        repartition = montants_par_nuit_valeurs(d_deb, d_fin, prix_nuit, montant_tot, debut, fin_exclue)
        if not repartition:
            continue
        n_periode = len(repartition)
        heb = sum(m for _, m in repartition)
        taux_comm = commissions_map.get(cle_normalisee(partenaire), 0)
        commissions += round(heb * taux_comm / 1000)

        nuits_vendues += n_periode
        ca_heb += heb
        personnes_nuits += max((adultes or 0) + (enfants or 0), 0) * n_periode
        if sej_id is not None:
            sejours_taxe_info[int(sej_id)] = (n_periode, n_total)

        if res_id is not None:
            reservations_actives.add(int(res_id))
            prec = bornes_res.get(int(res_id))
            if prec is None:
                bornes_res[int(res_id)] = (d_deb, d_fin)
            else:
                bornes_res[int(res_id)] = (min(prec[0], d_deb), max(prec[1], d_fin))

        for jour_nuit, montant_nuit in repartition:
            paires_occupees.add((jour_nuit, chambre_id))
            occupees_par_jour[jour_nuit].add(chambre_id)
            ca_heb_par_jour[jour_nuit] += montant_nuit
            vendues_par_jour[jour_nuit] += 1

    ca_taxe = _calculer_taxe_sejours_scalaires(session, sejours_taxe_info, debut, fin_exclue) if nb_jours > 0 else 0
    ca_conso, ca_conso_par_jour = consommations_ttc_periode(session, debut, fin_exclue, tz) if nb_jours > 0 else (0, {})

    nuits_occupees = len(paires_occupees)
    taux_occ = round(nuits_occupees / nuits_vendables * 100, 1) if nuits_vendables > 0 else 0.0
    ca_total = ca_heb + ca_conso + ca_taxe
    ca_net = ca_heb - commissions
    adr = round(ca_heb / nuits_vendues) if nuits_vendues > 0 else 0
    revpar = round(ca_heb / nuits_vendables) if nuits_vendables > 0 else 0
    trevpar = round((ca_heb + ca_conso) / nuits_vendables) if nuits_vendables > 0 else 0
    net_revpar = round(ca_net / nuits_vendables) if nuits_vendables > 0 else 0
    durees = [nuits(d_min, d_max) for d_min, d_max in bornes_res.values() if debut <= d_min < fin_exclue]
    alos = round(sum(durees) / len(durees), 1) if durees else 0.0
    indice_occ = round(personnes_nuits / nuits_vendues, 2) if nuits_vendues > 0 else 0.0

    indicateurs = IndicateursPilotage(
        nuits_vendables=nuits_vendables,
        nuits_bloquees=nuits_bloquees,
        nuits_occupees=nuits_occupees,
        nuits_vendues=nuits_vendues,
        taux_occupation=taux_occ,
        ca_hebergement_centimes=ca_heb,
        ca_consommations_centimes=ca_conso,
        ca_taxe_sejour_centimes=ca_taxe,
        ca_total_centimes=ca_total,
        commissions_centimes=commissions,
        ca_net_centimes=ca_net,
        adr_centimes=adr,
        revpar_centimes=revpar,
        trevpar_centimes=trevpar,
        net_revpar_centimes=net_revpar,
        alos=alos,
        nb_reservations=len(reservations_actives),
        indice_occupation=indice_occ,
        manque_a_gagner_blocage_centimes=nuits_bloquees * adr,
    )
    return {
        "jours": jours,
        "indicateurs": indicateurs,
        "nuits_vendables_jour": nuits_vendables_jour,
        "occupees_par_jour": occupees_par_jour,
        "vendues_par_jour": vendues_par_jour,
        "ca_heb_par_jour": ca_heb_par_jour,
        "ca_conso_par_jour": ca_conso_par_jour,
    }


def _agregation_objectifs(
    session: Session,
    debut: date,
    fin_exclue: date,
    ind: IndicateursPilotage,
) -> ObjectifPeriode:
    annees = sorted({debut.year, (fin_exclue - timedelta(days=1)).year})
    lignes = session.exec(select(ObjectifMensuel).where(ObjectifMensuel.annee.in_(annees))).all()
    par_mois = {(ligne.annee, ligne.mois): ligne for ligne in lignes}
    total_jours = max((fin_exclue - debut).days, 0)
    ca_heb_cible = 0.0
    ca_tot_cible = 0.0
    to_pondere = 0.0
    adr_pondere = 0.0
    jours_avec_to = 0
    jours_avec_adr = 0
    renseigne = False

    courant = debut
    while courant < fin_exclue:
        obj = par_mois.get((courant.year, courant.month))
        if obj is not None:
            renseigne = True
            nb_j_mois = calendar.monthrange(courant.year, courant.month)[1]
            ca_heb_cible += obj.ca_hebergement_centimes / nb_j_mois
            ca_tot_cible += obj.ca_total_centimes / nb_j_mois
            if obj.taux_occupation_cible_dixiemes > 0:
                to_pondere += obj.taux_occupation_cible_dixiemes / 10
                jours_avec_to += 1
            if obj.adr_cible_centimes > 0:
                adr_pondere += obj.adr_cible_centimes
                jours_avec_adr += 1
        courant += timedelta(days=1)

    cible_heb_int = round(ca_heb_cible)
    cible_tot_int = round(ca_tot_cible)
    to_cible = round(to_pondere / jours_avec_to, 1) if jours_avec_to > 0 else 0.0
    adr_cible = round(adr_pondere / jours_avec_adr) if jours_avec_adr > 0 else 0
    return ObjectifPeriode(
        renseigne=renseigne and total_jours > 0,
        ca_hebergement_centimes=cible_heb_int,
        ca_total_centimes=cible_tot_int,
        taux_occupation_cible=to_cible,
        adr_cible_centimes=adr_cible,
        atteinte_ca_heb_pct=round(ind.ca_hebergement_centimes / cible_heb_int * 100, 1) if cible_heb_int > 0 else 0.0,
        atteinte_ca_total_pct=round(ind.ca_total_centimes / cible_tot_int * 100, 1) if cible_tot_int > 0 else 0.0,
        ecart_ca_heb_centimes=ind.ca_hebergement_centimes - cible_heb_int,
        ecart_ca_total_centimes=ind.ca_total_centimes - cible_tot_int,
    )


def _construire_serie(bloc: dict, bloc_comp: dict, *, mode_mensuel: bool) -> tuple[PointSeriePilotage, ...]:
    jours: list[date] = bloc["jours"]
    jours_comp: list[date] = bloc_comp["jours"]
    if not mode_mensuel:
        points: list[PointSeriePilotage] = []
        for idx, d in enumerate(jours):
            nv = bloc["nuits_vendables_jour"].get(d, 0)
            no = len(bloc["occupees_par_jour"].get(d, set()))
            nv_sold = bloc["vendues_par_jour"].get(d, 0)
            ca_h = bloc["ca_heb_par_jour"].get(d, 0)
            ca_c = bloc["ca_conso_par_jour"].get(d, 0)
            to_comp = 0.0
            if idx < len(jours_comp):
                dc = jours_comp[idx]
                nv_c = bloc_comp["nuits_vendables_jour"].get(dc, 0)
                no_c = len(bloc_comp["occupees_par_jour"].get(dc, set()))
                to_comp = round(no_c / nv_c * 100, 1) if nv_c > 0 else 0.0
            points.append(
                PointSeriePilotage(
                    label=d.strftime("%d/%m"),
                    nuits_occupees=no,
                    nuits_vendables=nv,
                    taux_occupation=round(no / nv * 100, 1) if nv > 0 else 0.0,
                    taux_occupation_comp=to_comp,
                    ca_hebergement_centimes=ca_h,
                    ca_consommations_centimes=ca_c,
                    adr_centimes=round(ca_h / nv_sold) if nv_sold > 0 else 0,
                    revpar_centimes=round(ca_h / nv) if nv > 0 else 0,
                )
            )
        return tuple(points)

    # Agrégation mensuelle ordonnée
    cles_mois: list[tuple[int, int]] = []
    agg: dict[tuple[int, int], dict] = {}
    for d in jours:
        cle = (d.year, d.month)
        if cle not in agg:
            cles_mois.append(cle)
            agg[cle] = {"nv": 0, "no": 0, "sold": 0, "ca_h": 0, "ca_c": 0}
        agg[cle]["nv"] += bloc["nuits_vendables_jour"].get(d, 0)
        agg[cle]["no"] += len(bloc["occupees_par_jour"].get(d, set()))
        agg[cle]["sold"] += bloc["vendues_par_jour"].get(d, 0)
        agg[cle]["ca_h"] += bloc["ca_heb_par_jour"].get(d, 0)
        agg[cle]["ca_c"] += bloc["ca_conso_par_jour"].get(d, 0)

    agg_comp: dict[int, dict] = defaultdict(lambda: {"nv": 0, "no": 0})
    for dc in jours_comp:
        agg_comp[dc.month]["nv"] += bloc_comp["nuits_vendables_jour"].get(dc, 0)
        agg_comp[dc.month]["no"] += len(bloc_comp["occupees_par_jour"].get(dc, set()))

    annee_unique = len({a for a, _ in cles_mois}) <= 1
    points = []
    for annee, mois in cles_mois:
        m = agg[(annee, mois)]
        mc = agg_comp.get(mois, {"nv": 0, "no": 0})
        lib = MOIS_COURTS[mois - 1] if annee_unique else f"{MOIS_COURTS[mois - 1]} {str(annee)[-2:]}"
        nv = m["nv"]
        points.append(
            PointSeriePilotage(
                label=lib,
                nuits_occupees=m["no"],
                nuits_vendables=nv,
                taux_occupation=round(m["no"] / nv * 100, 1) if nv > 0 else 0.0,
                taux_occupation_comp=round(mc["no"] / mc["nv"] * 100, 1) if mc["nv"] > 0 else 0.0,
                ca_hebergement_centimes=m["ca_h"],
                ca_consommations_centimes=m["ca_c"],
                adr_centimes=round(m["ca_h"] / m["sold"]) if m["sold"] > 0 else 0,
                revpar_centimes=round(m["ca_h"] / nv) if nv > 0 else 0,
            )
        )
    return tuple(points)


def _construire_jours_semaine(bloc: dict) -> tuple[tuple[LigneJourSemaine, ...], tuple[LigneJourSemaine, ...]]:
    stats = {i: {"nv": 0, "no": 0, "sold": 0, "ca_h": 0} for i in range(7)}
    for d in bloc["jours"]:
        s = stats[d.weekday()]
        s["nv"] += bloc["nuits_vendables_jour"].get(d, 0)
        s["no"] += len(bloc["occupees_par_jour"].get(d, set()))
        s["sold"] += bloc["vendues_par_jour"].get(d, 0)
        s["ca_h"] += bloc["ca_heb_par_jour"].get(d, 0)

    def _ligne(lib: str, s: dict) -> LigneJourSemaine:
        nv = s["nv"]
        sold = s["sold"]
        ca_h = s["ca_h"]
        return LigneJourSemaine(
            libelle=lib,
            nuits_vendables=nv,
            nuits_occupees=s["no"],
            taux_occupation=round(s["no"] / nv * 100, 1) if nv > 0 else 0.0,
            adr_centimes=round(ca_h / sold) if sold > 0 else 0,
            revpar_centimes=round(ca_h / nv) if nv > 0 else 0,
            ca_hebergement_centimes=ca_h,
        )

    par_jour = tuple(_ligne(JOURS_COURTS[i], stats[i]) for i in range(7))
    sem = {"nv": 0, "no": 0, "sold": 0, "ca_h": 0}
    wk = {"nv": 0, "no": 0, "sold": 0, "ca_h": 0}
    for i in range(7):
        cible = wk if i in (4, 5) else sem
        for k in ("nv", "no", "sold", "ca_h"):
            cible[k] += stats[i][k]
    resume = (_ligne("Semaine (Lun–Jeu, Dim)", sem), _ligne("Week-end (Ven–Sam)", wk))
    return par_jour, resume


def _construire_saisonnalite(
    session: Session,
    annee: int,
    chambres: list[Chambre],
) -> tuple[LigneSaisonnalite, ...]:
    deb_2ans = date(annee - 1, 1, 1)
    fin_2ans = date(annee + 1, 1, 1)
    chambres_ids = [ch.id for ch in chambres if ch.id is not None]
    nb_ch = len(chambres)
    evenements = evenements_visibles_en_session(session, deb_2ans, fin_2ans)
    bloquees = bloquees_par_jour(evenements, chambres_ids, deb_2ans, fin_2ans)

    stats: dict[tuple[int, int], dict] = {
        (a, m): {"nv": 0, "occ": set(), "sold": 0, "ca_h": 0}
        for a in (annee - 1, annee)
        for m in range(1, 13)
    }
    courant = deb_2ans
    while courant < fin_2ans:
        stats[(courant.year, courant.month)]["nv"] += max(nb_ch - len(bloquees[courant]), 0)
        courant += timedelta(days=1)

    lignes_sej = session.exec(
        select(
            Sejour.chambre_id,
            Sejour.date_debut,
            Sejour.date_fin,
            Sejour.prix_nuit_centimes,
            Sejour.montant_total_centimes,
        )
        .join(Reservation, Reservation.id == Sejour.reservation_id)
        .where(Reservation.statut.notin_(STATUTS_INACTIFS))
        .where(Sejour.date_debut < fin_2ans)
        .where(Sejour.date_fin > deb_2ans)
        .where(sejour_vendable())
    ).all()
    for chambre_id, d_deb, d_fin, prix_nuit, montant_tot in lignes_sej:
        for jour_nuit, montant_nuit in montants_par_nuit_valeurs(
            d_deb, d_fin, prix_nuit, montant_tot, deb_2ans, fin_2ans
        ):
            s = stats[(jour_nuit.year, jour_nuit.month)]
            s["occ"].add((jour_nuit, chambre_id))
            s["sold"] += 1
            s["ca_h"] += montant_nuit

    objectifs = {
        obj.mois: obj.ca_hebergement_centimes
        for obj in session.exec(select(ObjectifMensuel).where(ObjectifMensuel.annee == annee)).all()
    }

    lignes: list[LigneSaisonnalite] = []
    for mois in range(1, 13):
        a = stats[(annee, mois)]
        b = stats[(annee - 1, mois)]
        no_a = len(a["occ"])
        no_b = len(b["occ"])
        to_n = round(no_a / a["nv"] * 100, 1) if a["nv"] > 0 else 0.0
        to_b = round(no_b / b["nv"] * 100, 1) if b["nv"] > 0 else 0.0
        obj_ca = objectifs.get(mois, 0)
        lignes.append(
            LigneSaisonnalite(
                mois=mois,
                libelle=MOIS_COURTS[mois - 1],
                taux_occupation=to_n,
                taux_occupation_n1=to_b,
                ecart_to_pts=round(to_n - to_b, 1),
                adr_centimes=round(a["ca_h"] / a["sold"]) if a["sold"] > 0 else 0,
                adr_n1_centimes=round(b["ca_h"] / b["sold"]) if b["sold"] > 0 else 0,
                revpar_centimes=round(a["ca_h"] / a["nv"]) if a["nv"] > 0 else 0,
                revpar_n1_centimes=round(b["ca_h"] / b["nv"]) if b["nv"] > 0 else 0,
                ca_hebergement_centimes=a["ca_h"],
                ca_hebergement_n1_centimes=b["ca_h"],
                objectif_ca_heb_centimes=obj_ca,
                atteinte_pct=round(a["ca_h"] / obj_ca * 100, 1) if obj_ca > 0 else 0.0,
            )
        )
    return tuple(lignes)


def charger_pilotage(
    debut: date | None = None,
    fin_incluse: date | None = None,
    *,
    periode: str = "mois_en_cours",
    comparaison: str = "n_moins_1",
    aujourd_hui: date | None = None,
) -> RapportPilotage:
    with get_session() as session:
        ref_jour = aujourd_hui or aujourd_hui_hotel(session)
        tz = fuseau_hotel(session)
        if debut is not None and fin_incluse is not None:
            if debut > fin_incluse:
                raise ValueError("La date de début doit être antérieure ou égale à la date de fin.")
            cle_periode = "personnalisee"
            d_deb = debut
            d_fin_exclue = fin_incluse + timedelta(days=1)
        else:
            cle_periode, d_deb, d_fin_exclue = bornes_periode(periode, ref_jour)

        mode_comp = "precedent" if comparaison == "precedent" else "n_moins_1"
        d_comp_deb, d_comp_fin_exclue = periode_comparaison(d_deb, d_fin_exclue, mode_comp)

        chambres = list(
            session.exec(
                select(Chambre)
                .where(Chambre.non_vendable.is_(False))
                .order_by(Chambre.position, Chambre.nom, Chambre.id)
            ).all()
        )
        commissions_map = charger_commissions_map(session)

        bloc = _calculer_bloc(session, d_deb, d_fin_exclue, chambres, commissions_map, tz)
        bloc_comp = _calculer_bloc(session, d_comp_deb, d_comp_fin_exclue, chambres, commissions_map, tz)
        objectif = _agregation_objectifs(session, d_deb, d_fin_exclue, bloc["indicateurs"])

        mode_mensuel = (d_fin_exclue - d_deb).days > 62
        serie = _construire_serie(bloc, bloc_comp, mode_mensuel=mode_mensuel)
        par_jour, sem_vs_wk = _construire_jours_semaine(bloc)
        annee_sais = d_deb.year
        saisonnalite = _construire_saisonnalite(session, annee_sais, chambres)

    ind = bloc["indicateurs"]
    ind_c = bloc_comp["indicateurs"]
    d_fin_incl = d_fin_exclue - timedelta(days=1)
    d_comp_fin_incl = d_comp_fin_exclue - timedelta(days=1)
    return RapportPilotage(
        debut=d_deb,
        fin_incluse=d_fin_incl,
        libelle_periode=libelle_plage(d_deb, d_fin_incl),
        cle_periode=cle_periode,
        comparaison=mode_comp,
        debut_comp=d_comp_deb,
        fin_comp_incluse=d_comp_fin_incl,
        libelle_comp=libelle_plage(d_comp_deb, d_comp_fin_incl),
        mode_mensuel=mode_mensuel,
        indicateurs=ind,
        indicateurs_comp=ind_c,
        delta_to_pts=round(ind.taux_occupation - ind_c.taux_occupation, 1),
        delta_adr_centimes=ind.adr_centimes - ind_c.adr_centimes,
        delta_revpar_centimes=ind.revpar_centimes - ind_c.revpar_centimes,
        delta_trevpar_centimes=ind.trevpar_centimes - ind_c.trevpar_centimes,
        delta_net_revpar_centimes=ind.net_revpar_centimes - ind_c.net_revpar_centimes,
        delta_ca_total_centimes=ind.ca_total_centimes - ind_c.ca_total_centimes,
        delta_ca_net_centimes=ind.ca_net_centimes - ind_c.ca_net_centimes,
        delta_alos=round(ind.alos - ind_c.alos, 1),
        objectif=objectif,
        serie=serie,
        par_jour_semaine=par_jour,
        semaine_vs_weekend=sem_vs_wk,
        saisonnalite_annuelle=saisonnalite,
        annee_saisonnalite=annee_sais,
    )
