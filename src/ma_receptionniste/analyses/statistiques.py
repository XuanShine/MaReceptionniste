"""Statistiques complètes : canaux & commissions nettes, chambres, produits/PDJ, étiquettes, timing, clientèle."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import func
from sqlalchemy.orm import selectinload
from sqlmodel import select

from ma_receptionniste.analyses.communs import (
    LIBELLES_CATEGORIE_PRODUIT,
    bloquees_par_jour,
    bornes_utc_jours,
    charger_commissions_map,
    cle_normalisee,
    en_local,
    factures_actives_reservation,
    libelle_plage,
    montants_par_nuit_sejour,
    montants_par_nuit_valeurs,
)
from ma_receptionniste.db import get_session
from ma_receptionniste.evenements import evenements_visibles_en_session
from ma_receptionniste.facturation import fuseau_hotel, nuits
from ma_receptionniste.models import (
    STATUTS_INACTIFS,
    CategorieProduit,
    Chambre,
    CommissionCanal,
    Consommation,
    ConsommationDate,
    Facture,
    Produit,
    Reservation,
    Sejour,
    StatutReservation,
    TypeChambre,
    TypeDestinataire,
)
from ma_receptionniste.vendabilite import consommation_vendable, reservation_vendable, sejour_vendable

__all__ = [
    "AnalyseAnnulations",
    "AnalyseClientele",
    "CaptationPetitDejeuner",
    "ErreurCommission",
    "LigneCanalStat",
    "LigneCategorieProduitStat",
    "LigneChambreStat",
    "LigneEtiquetteStat",
    "LignePaysStat",
    "LigneProduitStat",
    "LigneTrancheStat",
    "LigneTypeChambreStat",
    "LigneTypeDestinataire",
    "RapportStatistiques",
    "TopClientStat",
    "charger_statistiques",
    "enregistrer_commission_canal",
    "lister_commissions",
    "supprimer_commission_canal",
]


class ErreurCommission(ValueError):
    """Erreur de validation sur une commission canal."""


@dataclass(frozen=True)
class LigneCanalStat:
    canal: str
    reservations: int
    nuits: int
    part_nuits_pct: float
    ca_brut_centimes: int
    part_ca_pct: float
    taux_commission_pour_mille: int
    commission_centimes: int
    ca_net_centimes: int
    adr_brut_centimes: int
    adr_net_centimes: int
    alos: float
    lead_time_moyen_jours: float
    annulations: int
    no_shows: int
    taux_annulation_pct: float
    taux_no_show_pct: float
    ca_annule_centimes: int


@dataclass(frozen=True)
class LigneTypeChambreStat:
    type_chambre: str
    nb_chambres: int
    nuits_vendables: int
    nuits_vendues: int
    taux_occupation: float
    ca_centimes: int
    adr_centimes: int
    revpar_centimes: int
    prix_defaut_centimes: int
    indice_tarifaire_pct: float
    ecarts_type: int


@dataclass(frozen=True)
class LigneChambreStat:
    chambre: str
    etage: int
    type_chambre: str
    nuits_vendables: int
    nuits_bloquees: int
    nuits_vendues: int
    taux_occupation: float
    ca_centimes: int
    adr_centimes: int


@dataclass(frozen=True)
class LigneProduitStat:
    libelle: str
    categorie_libelle: str
    quantite: int
    nb_reservations: int
    ca_ttc_centimes: int
    part_extras_pct: float
    pu_moyen_centimes: int
    qte_ota: int
    qte_sur_place: int


@dataclass(frozen=True)
class LigneCategorieProduitStat:
    cle: str
    libelle: str
    quantite: int
    ca_ttc_centimes: int
    part_extras_pct: float


@dataclass(frozen=True)
class CaptationPetitDejeuner:
    quantite_pdj: int
    nuitees_personnes: int
    taux_captation_pct: float
    ca_pdj_centimes: int


@dataclass(frozen=True)
class LigneEtiquetteStat:
    nom: str
    couleur: str
    reservations: int
    nuits: int
    ca_hebergement_centimes: int
    ca_consommations_centimes: int
    adr_centimes: int
    alos: float
    lead_time_moyen_jours: float


@dataclass(frozen=True)
class LigneTrancheStat:
    libelle: str
    reservations: int
    part_pct: float
    nuits: int
    ca_centimes: int
    adr_centimes: int
    taux_annulation_pct: float


@dataclass(frozen=True)
class AnalyseAnnulations:
    nb_reservations_totales: int
    nb_annulations: int
    nb_no_shows: int
    taux_annulation_pct: float
    taux_no_show_pct: float
    nuits_perdues: int
    ca_perdu_centimes: int
    par_delai: tuple[LigneTrancheStat, ...]
    par_canal: tuple[LigneTrancheStat, ...]
    par_motif: tuple[tuple[str, int, int], ...]


@dataclass(frozen=True)
class TopClientStat:
    nom: str
    pays: str
    sejours: int
    nuits: int
    ca_total_centimes: int
    derniere_venue: date


@dataclass(frozen=True)
class LignePaysStat:
    pays: str
    clients: int
    nuits: int
    ca_centimes: int
    part_pct: float
    alos: float


@dataclass(frozen=True)
class LigneTypeDestinataire:
    libelle: str
    factures: int
    ca_ttc_centimes: int
    part_pct: float


@dataclass(frozen=True)
class AnalyseClientele:
    nb_clients_nouveaux: int
    nb_clients_recurrents: int
    ca_nouveaux_centimes: int
    ca_recurrents_centimes: int
    part_ca_recurrents_pct: float
    adr_nouveaux_centimes: int
    adr_recurrents_centimes: int
    top_clients: tuple[TopClientStat, ...]
    par_pays: tuple[LignePaysStat, ...]
    par_destinataire: tuple[LigneTypeDestinataire, ...]


@dataclass(frozen=True)
class RapportStatistiques:
    debut: date
    fin_incluse: date
    libelle_periode: str
    ca_hebergement_total_centimes: int
    ca_consommations_total_centimes: int
    commissions_total_centimes: int
    ca_net_total_centimes: int
    nb_reservations_actives: int
    panier_extras_par_resa_centimes: int
    panier_extras_par_nuitee_pers_centimes: int
    par_canal: tuple[LigneCanalStat, ...]
    par_type_chambre: tuple[LigneTypeChambreStat, ...]
    par_chambre: tuple[LigneChambreStat, ...]
    par_produit: tuple[LigneProduitStat, ...]
    par_categorie_produit: tuple[LigneCategorieProduitStat, ...]
    captation_petit_dejeuner: CaptationPetitDejeuner
    par_etiquette: tuple[LigneEtiquetteStat, ...]
    distribution_lead_time: tuple[LigneTrancheStat, ...]
    distribution_duree: tuple[LigneTrancheStat, ...]
    annulations: AnalyseAnnulations
    clientele: AnalyseClientele


def lister_commissions() -> list[CommissionCanal]:
    with get_session() as session:
        lignes = list(session.exec(select(CommissionCanal).order_by(CommissionCanal.partenaire.asc())).all())
        for ligne in lignes:
            session.expunge(ligne)
        return lignes


def enregistrer_commission_canal(partenaire: str, taux_pour_mille: int) -> CommissionCanal:
    nom = " ".join((partenaire or "").strip().split())
    if not nom:
        raise ErreurCommission("Le nom du canal / partenaire est obligatoire.")
    if len(nom) > 120:
        raise ErreurCommission("Le nom du canal ne doit pas dépasser 120 caractères.")
    taux = int(taux_pour_mille)
    if not (0 <= taux <= 1000):
        raise ErreurCommission("Le taux de commission doit être compris entre 0 % et 100 %.")
    cle = cle_normalisee(nom)
    with get_session() as session:
        obj = session.exec(select(CommissionCanal).where(CommissionCanal.cle_partenaire == cle)).first()
        if obj is None:
            obj = CommissionCanal(partenaire=nom, cle_partenaire=cle, taux_pour_mille=taux)
        else:
            obj.partenaire = nom
            obj.taux_pour_mille = taux
        session.add(obj)
        session.commit()
        session.refresh(obj)
        session.expunge(obj)
        return obj


def supprimer_commission_canal(commission_id: int) -> bool:
    with get_session() as session:
        obj = session.get(CommissionCanal, int(commission_id))
        if obj is None:
            return False
        session.delete(obj)
        session.commit()
        return True


def _tranche_lead_time(jours: int) -> str:
    if jours <= 0:
        return "Jour J"
    if jours <= 3:
        return "1–3j"
    if jours <= 7:
        return "4–7j"
    if jours <= 14:
        return "8–14j"
    if jours <= 30:
        return "15–30j"
    if jours <= 60:
        return "31–60j"
    if jours <= 90:
        return "61–90j"
    return "> 90j"


_ORDRE_LEAD_TIME = ("Jour J", "1–3j", "4–7j", "8–14j", "15–30j", "31–60j", "61–90j", "> 90j")


def _tranche_duree(nb_nuits: int) -> str:
    if nb_nuits <= 1:
        return "1 nuit"
    if nb_nuits == 2:
        return "2 nuits"
    if nb_nuits == 3:
        return "3 nuits"
    if nb_nuits <= 6:
        return "4–6 nuits"
    return "7+ nuits"


_ORDRE_DUREE = ("1 nuit", "2 nuits", "3 nuits", "4–6 nuits", "7+ nuits")


def _tranche_delai_annulation(jours: int) -> str:
    if jours < 1:
        return "< 24h"
    if jours <= 3:
        return "1–3j"
    if jours <= 7:
        return "4–7j"
    if jours <= 14:
        return "8–14j"
    return "> 14j"


_ORDRE_DELAI_ANNUL = ("< 24h", "1–3j", "4–7j", "8–14j", "> 14j")


def _resoudre_categorie(libelle: str, produits_cat: dict[str, CategorieProduit]) -> tuple[str, str]:
    cle = cle_normalisee(libelle)
    cat = produits_cat.get(cle)
    if cat is not None:
        return cat.value, LIBELLES_CATEGORIE_PRODUIT[cat]
    if "petit" in cle and "dejeuner" in cle:
        return CategorieProduit.petit_dejeuner.value, LIBELLES_CATEGORIE_PRODUIT[CategorieProduit.petit_dejeuner]
    return "non_classe", "Non classé"


def charger_statistiques(
    debut: date,
    fin_incluse: date,
    *,
    aujourd_hui: date | None = None,
) -> RapportStatistiques:
    if debut > fin_incluse:
        raise ValueError("La date de début doit être antérieure ou égale à la date de fin.")
    fin_exclue = fin_incluse + timedelta(days=1)
    jours_periode = [debut + timedelta(days=i) for i in range((fin_exclue - debut).days)]

    with get_session() as session:
        del aujourd_hui
        tz = fuseau_hotel(session)
        commissions_map = charger_commissions_map(session)
        chambres = list(
            session.exec(
                select(Chambre)
                .where(Chambre.non_vendable.is_(False))
                .order_by(Chambre.position, Chambre.nom, Chambre.id)
            ).all()
        )
        chambres_ids = [ch.id for ch in chambres if ch.id is not None]
        chambres_map = {ch.id: ch for ch in chambres if ch.id is not None}
        types_list = list(session.exec(select(TypeChambre)).all())
        types_map = {t.id: t for t in types_list if t.id is not None}

        evenements = evenements_visibles_en_session(session, debut, fin_exclue)
        bloquees = bloquees_par_jour(evenements, chambres_ids, debut, fin_exclue)

        # Tous les séjours chevauchant la période (actifs) — sans taxes ni chambre inutiles
        lignes_actives = list(
            session.exec(
                select(Sejour, Reservation)
                .join(Reservation, Reservation.id == Sejour.reservation_id)
                .options(
                    selectinload(Sejour.etiquettes),
                    selectinload(Reservation.client),
                )
                .where(Reservation.statut.notin_(STATUTS_INACTIFS))
                .where(Sejour.date_debut < fin_exclue)
                .where(Sejour.date_fin > debut)
                .where(sejour_vendable())
            ).all()
        )

        # Réservations annulées/no-show dont le séjour chevauche la période (scalaire)
        lignes_inactives = session.exec(
            select(
                Sejour.date_debut,
                Sejour.date_fin,
                Sejour.prix_nuit_centimes,
                Sejour.montant_total_centimes,
                Reservation.id,
                Reservation.partenaire,
                Reservation.statut,
                Reservation.date_creation,
                Reservation.annulee_le,
                Reservation.motif_annulation,
            )
            .join(Reservation, Reservation.id == Sejour.reservation_id)
            .where(Reservation.statut.in_(STATUTS_INACTIFS))
            .where(Sejour.date_debut < fin_exclue)
            .where(Sejour.date_fin > debut)
            .where(sejour_vendable())
        ).all()

        # Agrégations actives
        canaux: dict[str, dict] = defaultdict(
            lambda: {
                "res": set(),
                "nuits": 0,
                "ca": 0,
                "comm": 0,
                "ann": set(),
                "ns": set(),
                "ca_ann": 0,
                "lead": [],
                "durees": [],
            }
        )
        types_stats: dict[str, dict] = defaultdict(
            lambda: {"nb_ch": 0, "nv": 0, "sold": 0, "ca": 0, "pd": 0, "ecarts": 0}
        )
        ch_stats: dict[int, dict] = {}
        for ch in chambres:
            if ch.id is None:
                continue
            tc = types_map.get(ch.type_chambre_id)
            lib_t = tc.libelle if tc is not None else "Sans type"
            types_stats[lib_t]["nb_ch"] += 1
            if tc is not None and tc.prix_defaut:
                types_stats[lib_t]["pd"] = round(float(tc.prix_defaut) * 100)
            nb_bl = sum(1 for d in jours_periode if ch.id in bloquees[d])
            nv_ch = max(len(jours_periode) - nb_bl, 0)
            types_stats[lib_t]["nv"] += nv_ch
            ch_stats[ch.id] = {
                "chambre": ch.nom,
                "etage": ch.etage,
                "type_chambre": lib_t,
                "nv": nv_ch,
                "bl": nb_bl,
                "sold": 0,
                "ca": 0,
            }

        etiquettes_agg: dict[str, dict] = {}
        res_info: dict[int, dict] = {}
        nuits_total = 0
        ca_heb_total = 0
        nuitees_personnes = 0
        sejours_par_res: dict[int, list[Sejour]] = defaultdict(list)

        for sejour, res in lignes_actives:
            repartition = montants_par_nuit_sejour(sejour, debut, fin_exclue)
            if not repartition:
                continue
            n_p = len(repartition)
            heb = sum(m for _, m in repartition)
            canal = res.partenaire or "Non renseigné"
            taux_comm = commissions_map.get(cle_normalisee(canal), 0)
            comm = round(heb * taux_comm / 1000)

            nuits_total += n_p
            ca_heb_total += heb
            nuitees_personnes += max((sejour.adultes or 0) + (sejour.enfants or 0), 0) * n_p

            c_slot = canaux[canal]
            c_slot["nuits"] += n_p
            c_slot["ca"] += heb
            c_slot["comm"] += comm
            if res.id is not None:
                c_slot["res"].add(res.id)
                sejours_par_res[res.id].append(sejour)
                info = res_info.setdefault(
                    res.id,
                    {
                        "res": res,
                        "canal": canal,
                        "nuits": 0,
                        "ca_heb": 0,
                        "ca_conso": 0,
                        "d_min": sejour.date_debut,
                        "d_max": sejour.date_fin,
                        "etiquettes": set(),
                    },
                )
                info["nuits"] += n_p
                info["ca_heb"] += heb
                info["d_min"] = min(info["d_min"], sejour.date_debut)
                info["d_max"] = max(info["d_max"], sejour.date_fin)

            ch_obj = chambres_map.get(sejour.chambre_id)
            type_id_sej = (
                sejour.type_chambre_id
                if sejour.type_chambre_id is not None
                else (ch_obj.type_chambre_id if ch_obj is not None else None)
            )
            tc_sej = types_map.get(type_id_sej)
            lib_t_sej = tc_sej.libelle if tc_sej is not None else "Sans type"
            t_slot = types_stats[lib_t_sej]
            t_slot["sold"] += n_p
            t_slot["ca"] += heb
            if (
                sejour.type_chambre_id is not None
                and ch_obj is not None
                and ch_obj.type_chambre_id is not None
                and sejour.type_chambre_id != ch_obj.type_chambre_id
            ):
                t_slot["ecarts"] += 1

            if sejour.chambre_id in ch_stats:
                ch_stats[sejour.chambre_id]["sold"] += n_p
                ch_stats[sejour.chambre_id]["ca"] += heb

            etqs = sejour.etiquettes or []
            if etqs:
                for etq in etqs:
                    slot = etiquettes_agg.setdefault(
                        etq.nom,
                        {
                            "nom": etq.nom,
                            "couleur": etq.couleur or "#64748b",
                            "res": set(),
                            "nuits": 0,
                            "ca_h": 0,
                            "ca_c": 0,
                            "leads": [],
                            "durees": [],
                        },
                    )
                    slot["nuits"] += n_p
                    slot["ca_h"] += heb
                    if res.id is not None:
                        slot["res"].add(res.id)
                        res_info[res.id]["etiquettes"].add(etq.nom)
            else:
                slot = etiquettes_agg.setdefault(
                    "Sans étiquette",
                    {
                        "nom": "Sans étiquette",
                        "couleur": "#94a3b8",
                        "res": set(),
                        "nuits": 0,
                        "ca_h": 0,
                        "ca_c": 0,
                        "leads": [],
                        "durees": [],
                    },
                )
                slot["nuits"] += n_p
                slot["ca_h"] += heb
                if res.id is not None:
                    slot["res"].add(res.id)

        # Réservations annulées/no-show sur la période
        inactives_par_res: dict[int, dict] = {}
        for d_deb, d_fin, prix_nuit, montant_tot, res_id, partenaire, statut, date_cree, annulee_le, motif_ann in (
            lignes_inactives
        ):
            repartition = montants_par_nuit_valeurs(d_deb, d_fin, prix_nuit, montant_tot, debut, fin_exclue)
            if not repartition:
                continue
            n_p = len(repartition)
            heb = sum(m for _, m in repartition)
            canal = partenaire or "Non renseigné"
            if res_id is None:
                continue
            slot_in = inactives_par_res.setdefault(
                int(res_id),
                {
                    "statut": statut,
                    "date_creation": date_cree,
                    "annulee_le": annulee_le,
                    "motif_annulation": motif_ann,
                    "canal": canal,
                    "nuits": 0,
                    "ca": 0,
                    "d_min": d_deb,
                },
            )
            slot_in["nuits"] += n_p
            slot_in["ca"] += heb
            slot_in["d_min"] = min(slot_in["d_min"], d_deb)

        # Consommations de la période (récurrentes via ConsommationDate + ponctuelles)
        produits_cat: dict[str, CategorieProduit] = {}
        for prod in session.exec(select(Produit)).all():
            if prod.categorie is not None:
                cat_val = (
                    prod.categorie
                    if isinstance(prod.categorie, CategorieProduit)
                    else CategorieProduit(str(prod.categorie))
                )
                produits_cat[cle_normalisee(prod.nom)] = cat_val

        prod_agg: dict[str, dict] = defaultdict(
            lambda: {
                "libelle": "",
                "cat": ("non_classe", "Non classé"),
                "qte": 0,
                "res": set(),
                "ca": 0,
                "ota": 0,
                "sp": 0,
            }
        )
        cat_agg: dict[str, dict] = defaultdict(lambda: {"libelle": "", "qte": 0, "ca": 0})
        ca_conso_total = 0

        consos_rec = session.exec(
            select(
                Consommation.libelle,
                Consommation.reservation_id,
                Consommation.importee_wubook,
                Consommation.quantite_par_jour,
                Consommation.prix_unitaire_centimes,
            )
            .join(ConsommationDate, ConsommationDate.consommation_id == Consommation.id)
            .join(Reservation, Reservation.id == Consommation.reservation_id)
            .where(Reservation.statut.notin_(STATUTS_INACTIFS))
            .where(Consommation.quantite_par_jour.is_not(None))
            .where(ConsommationDate.date >= debut)
            .where(ConsommationDate.date < fin_exclue)
            .where(consommation_vendable())
        ).all()
        for libelle_c, res_id_c, importee_wb, qte_pj, pu_c in consos_rec:
            qte = int(qte_pj or 0)
            montant = qte * int(pu_c)
            _cumuler_produit(prod_agg, cat_agg, produits_cat, libelle_c, res_id_c, importee_wb, qte, montant)
            ca_conso_total += montant
            if res_id_c in res_info:
                res_info[res_id_c]["ca_conso"] += montant

        b_deb, b_fin = bornes_utc_jours(debut, fin_exclue)
        consos_ponc = session.exec(
            select(
                Consommation.libelle,
                Consommation.reservation_id,
                Consommation.importee_wubook,
                Consommation.quantite,
                Consommation.prix_unitaire_centimes,
                Consommation.date,
            )
            .join(Reservation, Reservation.id == Consommation.reservation_id)
            .where(Reservation.statut.notin_(STATUTS_INACTIFS))
            .where(Consommation.quantite_par_jour.is_(None))
            .where(Consommation.date >= b_deb)
            .where(Consommation.date < b_fin)
            .where(consommation_vendable())
        ).all()
        for libelle_c, res_id_c, importee_wb, qte_raw, pu_c, date_c in consos_ponc:
            if debut <= en_local(date_c, tz).date() < fin_exclue:
                qte = int(qte_raw)
                montant = qte * int(pu_c)
                _cumuler_produit(prod_agg, cat_agg, produits_cat, libelle_c, res_id_c, importee_wb, qte, montant)
                ca_conso_total += montant
                if res_id_c in res_info:
                    res_info[res_id_c]["ca_conso"] += montant

        for info in res_info.values():
            for nom_e in info["etiquettes"]:
                etiquettes_agg[nom_e]["ca_c"] += info["ca_conso"]

        # Lead time & durées actives
        lt_agg: dict[str, dict] = {k: {"res": 0, "nuits": 0, "ca": 0, "ann": 0} for k in _ORDRE_LEAD_TIME}
        dur_agg: dict[str, dict] = {k: {"res": 0, "nuits": 0, "ca": 0} for k in _ORDRE_DUREE}
        for info in res_info.values():
            res = info["res"]
            d_cree = en_local(res.date_creation, tz).date()
            lead = max((info["d_min"] - d_cree).days, 0)
            duree = nuits(info["d_min"], info["d_max"])
            canaux[info["canal"]]["lead"].append(lead)
            canaux[info["canal"]]["durees"].append(duree)
            for nom_e in info["etiquettes"] or {"Sans étiquette"}:
                if nom_e in etiquettes_agg:
                    etiquettes_agg[nom_e]["leads"].append(lead)
                    etiquettes_agg[nom_e]["durees"].append(duree)
            tr_lt = _tranche_lead_time(lead)
            lt_agg[tr_lt]["res"] += 1
            lt_agg[tr_lt]["nuits"] += info["nuits"]
            lt_agg[tr_lt]["ca"] += info["ca_heb"]
            tr_d = _tranche_duree(duree)
            dur_agg[tr_d]["res"] += 1
            dur_agg[tr_d]["nuits"] += info["nuits"]
            dur_agg[tr_d]["ca"] += info["ca_heb"]

        # Annulations & no-shows détaillés
        delai_annul_agg: dict[str, dict] = {k: {"res": 0, "nuits": 0, "ca": 0} for k in _ORDRE_DELAI_ANNUL}
        motifs: Counter[tuple[str, int]] = Counter()
        motifs_ca: dict[str, int] = defaultdict(int)
        nb_annul = 0
        nb_ns = 0
        nuits_perdues = 0
        ca_perdu = 0
        for rid, s_in in inactives_par_res.items():
            canal = s_in["canal"]
            c_slot = canaux[canal]
            c_slot["ca_ann"] += s_in["ca"]
            nuits_perdues += s_in["nuits"]
            ca_perdu += s_in["ca"]
            if s_in["statut"] == StatutReservation.no_show:
                nb_ns += 1
                c_slot["ns"].add(rid)
            else:
                nb_annul += 1
                c_slot["ann"].add(rid)
            d_cree = en_local(s_in["date_creation"], tz).date()
            lead = max((s_in["d_min"] - d_cree).days, 0)
            lt_agg[_tranche_lead_time(lead)]["ann"] += 1
            if s_in["annulee_le"] is not None:
                delai = max((s_in["d_min"] - en_local(s_in["annulee_le"], tz).date()).days, 0)
                tr_delai = _tranche_delai_annulation(delai)
                delai_annul_agg[tr_delai]["res"] += 1
                delai_annul_agg[tr_delai]["nuits"] += s_in["nuits"]
                delai_annul_agg[tr_delai]["ca"] += s_in["ca"]
            motif = (s_in["motif_annulation"] or "").strip() or "Non précisé"
            motifs[(motif, 0)] += 1
            motifs_ca[motif] += s_in["ca"]

        # Clientèle : récurrents sur tout l'historique actif (GROUP BY SQL)
        client_ids_periode = {info["res"].client_id for info in res_info.values() if info["res"].client_id is not None}
        compteur_hist: dict[int, int] = {}
        if client_ids_periode:
            rows_hist = session.exec(
                select(Reservation.client_id, func.count(Reservation.id))
                .where(Reservation.client_id.in_(client_ids_periode))
                .where(Reservation.statut.notin_(STATUTS_INACTIFS))
                .group_by(Reservation.client_id)
            ).all()
            compteur_hist = {int(cid): int(nb) for cid, nb in rows_hist if cid is not None}

        clients_stats: dict[str, dict] = {}
        pays_stats: dict[str, dict] = defaultdict(lambda: {"clients": set(), "nuits": 0, "ca": 0, "durees": []})
        ca_nouv = ca_rec = nuits_nouv = nuits_rec = 0
        clients_nouv: set[str] = set()
        clients_rec: set[str] = set()
        for info in res_info.values():
            res = info["res"]
            cl = res.client
            cle_cl = (
                f"id:{cl.id}" if cl is not None and cl.id is not None else f"nom:{cle_normalisee(res.nom_occupant)}"
            )
            nom_cl = (cl.nom if cl is not None and cl.nom else res.nom_occupant) or "Sans nom"
            pays = cl.pays.strip() if cl is not None and cl.pays and cl.pays.strip() else "Non renseigné"
            est_rec = bool(cl is not None and cl.id is not None and compteur_hist.get(cl.id, 0) >= 2)
            ca_tot_res = info["ca_heb"] + info["ca_conso"]
            if est_rec:
                clients_rec.add(cle_cl)
                ca_rec += ca_tot_res
                nuits_rec += info["nuits"]
            else:
                clients_nouv.add(cle_cl)
                ca_nouv += ca_tot_res
                nuits_nouv += info["nuits"]
            cs = clients_stats.setdefault(
                cle_cl, {"nom": nom_cl, "pays": pays, "sejours": 0, "nuits": 0, "ca": 0, "derniere": info["d_min"]}
            )
            cs["sejours"] += 1
            cs["nuits"] += info["nuits"]
            cs["ca"] += ca_tot_res
            cs["derniere"] = max(cs["derniere"], info["d_min"])
            ps = pays_stats[pays]
            ps["clients"].add(cle_cl)
            ps["nuits"] += info["nuits"]
            ps["ca"] += ca_tot_res
            ps["durees"].append(nuits(info["d_min"], info["d_max"]))

        # Particuliers vs Professionnels via factures actives émises sur la période
        factures_periode = session.exec(
            select(Facture)
            .where(Facture.date_emission >= debut)
            .where(Facture.date_emission < fin_exclue)
            .where(reservation_vendable(Facture.reservation_id))
        ).all()
        factures_par_res: dict[int, list[Facture]] = defaultdict(list)
        for fac in factures_periode:
            factures_par_res[fac.reservation_id].append(fac)
        dest_agg: dict[str, dict] = {
            "Particuliers": {"nb": 0, "ca": 0},
            "Professionnels": {"nb": 0, "ca": 0},
        }
        for facs in factures_par_res.values():
            for fac in factures_actives_reservation(facs):
                est_pro = TypeDestinataire(str(fac.destinataire_type)) is TypeDestinataire.professionnel
                cle_d = "Professionnels" if est_pro else "Particuliers"
                dest_agg[cle_d]["nb"] += 1
                dest_agg[cle_d]["ca"] += fac.total_a_payer_centimes

    # Finalisation des structures immuables
    comm_total = sum(v["comm"] for v in canaux.values())
    lignes_canaux = tuple(
        LigneCanalStat(
            canal=canal,
            reservations=len(v["res"]),
            nuits=v["nuits"],
            part_nuits_pct=round(v["nuits"] / nuits_total * 100, 1) if nuits_total > 0 else 0.0,
            ca_brut_centimes=v["ca"],
            part_ca_pct=round(v["ca"] / ca_heb_total * 100, 1) if ca_heb_total > 0 else 0.0,
            taux_commission_pour_mille=commissions_map.get(cle_normalisee(canal), 0),
            commission_centimes=v["comm"],
            ca_net_centimes=v["ca"] - v["comm"],
            adr_brut_centimes=round(v["ca"] / v["nuits"]) if v["nuits"] > 0 else 0,
            adr_net_centimes=round((v["ca"] - v["comm"]) / v["nuits"]) if v["nuits"] > 0 else 0,
            alos=round(sum(v["durees"]) / len(v["durees"]), 1) if v["durees"] else 0.0,
            lead_time_moyen_jours=round(sum(v["lead"]) / len(v["lead"]), 1) if v["lead"] else 0.0,
            annulations=len(v["ann"]),
            no_shows=len(v["ns"]),
            taux_annulation_pct=round(len(v["ann"]) / (len(v["res"]) + len(v["ann"]) + len(v["ns"])) * 100, 1)
            if (len(v["res"]) + len(v["ann"]) + len(v["ns"])) > 0
            else 0.0,
            taux_no_show_pct=round(len(v["ns"]) / (len(v["res"]) + len(v["ann"]) + len(v["ns"])) * 100, 1)
            if (len(v["res"]) + len(v["ann"]) + len(v["ns"])) > 0
            else 0.0,
            ca_annule_centimes=v["ca_ann"],
        )
        for canal, v in sorted(canaux.items(), key=lambda kv: (-kv[1]["ca"], kv[0].casefold()))
        if v["res"] or v["ann"] or v["ns"]
    )

    lignes_types = tuple(
        LigneTypeChambreStat(
            type_chambre=lib_t,
            nb_chambres=v["nb_ch"],
            nuits_vendables=v["nv"],
            nuits_vendues=v["sold"],
            taux_occupation=round(v["sold"] / v["nv"] * 100, 1) if v["nv"] > 0 else 0.0,
            ca_centimes=v["ca"],
            adr_centimes=round(v["ca"] / v["sold"]) if v["sold"] > 0 else 0,
            revpar_centimes=round(v["ca"] / v["nv"]) if v["nv"] > 0 else 0,
            prix_defaut_centimes=v["pd"],
            indice_tarifaire_pct=round((v["ca"] / v["sold"]) / v["pd"] * 100, 1)
            if v["sold"] > 0 and v["pd"] > 0
            else 0.0,
            ecarts_type=v["ecarts"],
        )
        for lib_t, v in sorted(types_stats.items(), key=lambda kv: (-kv[1]["ca"], kv[0].casefold()))
        if v["nv"] > 0 or v["sold"] > 0
    )

    lignes_chambres = tuple(
        LigneChambreStat(
            chambre=v["chambre"],
            etage=v["etage"],
            type_chambre=v["type_chambre"],
            nuits_vendables=v["nv"],
            nuits_bloquees=v["bl"],
            nuits_vendues=v["sold"],
            taux_occupation=round(v["sold"] / v["nv"] * 100, 1) if v["nv"] > 0 else 0.0,
            ca_centimes=v["ca"],
            adr_centimes=round(v["ca"] / v["sold"]) if v["sold"] > 0 else 0,
        )
        for v in ch_stats.values()
    )

    lignes_produits = tuple(
        LigneProduitStat(
            libelle=v["libelle"],
            categorie_libelle=v["cat"][1],
            quantite=v["qte"],
            nb_reservations=len(v["res"]),
            ca_ttc_centimes=v["ca"],
            part_extras_pct=round(v["ca"] / ca_conso_total * 100, 1) if ca_conso_total > 0 else 0.0,
            pu_moyen_centimes=round(v["ca"] / v["qte"]) if v["qte"] != 0 else 0,
            qte_ota=v["ota"],
            qte_sur_place=v["sp"],
        )
        for v in sorted(prod_agg.values(), key=lambda item: (-item["ca"], item["libelle"].casefold()))
    )
    lignes_cats = tuple(
        LigneCategorieProduitStat(
            cle=cle_c,
            libelle=v["libelle"],
            quantite=v["qte"],
            ca_ttc_centimes=v["ca"],
            part_extras_pct=round(v["ca"] / ca_conso_total * 100, 1) if ca_conso_total > 0 else 0.0,
        )
        for cle_c, v in sorted(cat_agg.items(), key=lambda kv: (-kv[1]["ca"], kv[1]["libelle"].casefold()))
    )
    pdj_slot = cat_agg.get(CategorieProduit.petit_dejeuner.value, {"qte": 0, "ca": 0})
    captation = CaptationPetitDejeuner(
        quantite_pdj=pdj_slot["qte"],
        nuitees_personnes=nuitees_personnes,
        taux_captation_pct=round(pdj_slot["qte"] / nuitees_personnes * 100, 1) if nuitees_personnes > 0 else 0.0,
        ca_pdj_centimes=pdj_slot["ca"],
    )

    lignes_etq = tuple(
        LigneEtiquetteStat(
            nom=v["nom"],
            couleur=v["couleur"],
            reservations=len(v["res"]),
            nuits=v["nuits"],
            ca_hebergement_centimes=v["ca_h"],
            ca_consommations_centimes=v["ca_c"],
            adr_centimes=round(v["ca_h"] / v["nuits"]) if v["nuits"] > 0 else 0,
            alos=round(sum(v["durees"]) / len(v["durees"]), 1) if v["durees"] else 0.0,
            lead_time_moyen_jours=round(sum(v["leads"]) / len(v["leads"]), 1) if v["leads"] else 0.0,
        )
        for v in sorted(etiquettes_agg.values(), key=lambda item: (-item["ca_h"], item["nom"].casefold()))
    )

    nb_actives = len(res_info)
    total_res_toutes = nb_actives + nb_annul + nb_ns
    dist_lt = tuple(
        LigneTrancheStat(
            libelle=k,
            reservations=lt_agg[k]["res"],
            part_pct=round(lt_agg[k]["res"] / nb_actives * 100, 1) if nb_actives > 0 else 0.0,
            nuits=lt_agg[k]["nuits"],
            ca_centimes=lt_agg[k]["ca"],
            adr_centimes=round(lt_agg[k]["ca"] / lt_agg[k]["nuits"]) if lt_agg[k]["nuits"] > 0 else 0,
            taux_annulation_pct=round(lt_agg[k]["ann"] / (lt_agg[k]["res"] + lt_agg[k]["ann"]) * 100, 1)
            if (lt_agg[k]["res"] + lt_agg[k]["ann"]) > 0
            else 0.0,
        )
        for k in _ORDRE_LEAD_TIME
    )
    dist_dur = tuple(
        LigneTrancheStat(
            libelle=k,
            reservations=dur_agg[k]["res"],
            part_pct=round(dur_agg[k]["res"] / nb_actives * 100, 1) if nb_actives > 0 else 0.0,
            nuits=dur_agg[k]["nuits"],
            ca_centimes=dur_agg[k]["ca"],
            adr_centimes=round(dur_agg[k]["ca"] / dur_agg[k]["nuits"]) if dur_agg[k]["nuits"] > 0 else 0,
            taux_annulation_pct=0.0,
        )
        for k in _ORDRE_DUREE
    )
    par_delai_ann = tuple(
        LigneTrancheStat(
            libelle=k,
            reservations=delai_annul_agg[k]["res"],
            part_pct=round(delai_annul_agg[k]["res"] / (nb_annul + nb_ns) * 100, 1) if (nb_annul + nb_ns) > 0 else 0.0,
            nuits=delai_annul_agg[k]["nuits"],
            ca_centimes=delai_annul_agg[k]["ca"],
            adr_centimes=round(delai_annul_agg[k]["ca"] / delai_annul_agg[k]["nuits"])
            if delai_annul_agg[k]["nuits"] > 0
            else 0,
            taux_annulation_pct=0.0,
        )
        for k in _ORDRE_DELAI_ANNUL
    )
    par_canal_ann = tuple(
        LigneTrancheStat(
            libelle=item.canal,
            reservations=item.annulations + item.no_shows,
            part_pct=round((item.annulations + item.no_shows) / (nb_annul + nb_ns) * 100, 1)
            if (nb_annul + nb_ns) > 0
            else 0.0,
            nuits=0,
            ca_centimes=item.ca_annule_centimes,
            adr_centimes=0,
            taux_annulation_pct=item.taux_annulation_pct,
        )
        for item in lignes_canaux
        if (item.annulations + item.no_shows) > 0
    )
    analyse_ann = AnalyseAnnulations(
        nb_reservations_totales=total_res_toutes,
        nb_annulations=nb_annul,
        nb_no_shows=nb_ns,
        taux_annulation_pct=round(nb_annul / total_res_toutes * 100, 1) if total_res_toutes > 0 else 0.0,
        taux_no_show_pct=round(nb_ns / total_res_toutes * 100, 1) if total_res_toutes > 0 else 0.0,
        nuits_perdues=nuits_perdues,
        ca_perdu_centimes=ca_perdu,
        par_delai=par_delai_ann,
        par_canal=par_canal_ann,
        par_motif=tuple(
            sorted(((m, n, motifs_ca[m]) for (m, _), n in motifs.items()), key=lambda x: (-x[1], x[0].casefold()))
        ),
    )

    ca_clients_tot = ca_nouv + ca_rec
    top_clients = tuple(
        TopClientStat(
            nom=v["nom"],
            pays=v["pays"],
            sejours=v["sejours"],
            nuits=v["nuits"],
            ca_total_centimes=v["ca"],
            derniere_venue=v["derniere"],
        )
        for v in sorted(clients_stats.values(), key=lambda x: (-x["ca"], x["nom"].casefold()))[:20]
    )
    par_pays = tuple(
        LignePaysStat(
            pays=p,
            clients=len(v["clients"]),
            nuits=v["nuits"],
            ca_centimes=v["ca"],
            part_pct=round(v["ca"] / ca_clients_tot * 100, 1) if ca_clients_tot > 0 else 0.0,
            alos=round(sum(v["durees"]) / len(v["durees"]), 1) if v["durees"] else 0.0,
        )
        for p, v in sorted(pays_stats.items(), key=lambda kv: (-kv[1]["ca"], kv[0].casefold()))
    )
    tot_dest = sum(v["ca"] for v in dest_agg.values())
    par_dest = tuple(
        LigneTypeDestinataire(
            libelle=lib,
            factures=v["nb"],
            ca_ttc_centimes=v["ca"],
            part_pct=round(v["ca"] / tot_dest * 100, 1) if tot_dest > 0 else 0.0,
        )
        for lib, v in dest_agg.items()
    )
    clientele = AnalyseClientele(
        nb_clients_nouveaux=len(clients_nouv),
        nb_clients_recurrents=len(clients_rec),
        ca_nouveaux_centimes=ca_nouv,
        ca_recurrents_centimes=ca_rec,
        part_ca_recurrents_pct=round(ca_rec / ca_clients_tot * 100, 1) if ca_clients_tot > 0 else 0.0,
        adr_nouveaux_centimes=round(ca_nouv / nuits_nouv) if nuits_nouv > 0 else 0,
        adr_recurrents_centimes=round(ca_rec / nuits_rec) if nuits_rec > 0 else 0,
        top_clients=top_clients,
        par_pays=par_pays,
        par_destinataire=par_dest,
    )

    return RapportStatistiques(
        debut=debut,
        fin_incluse=fin_incluse,
        libelle_periode=libelle_plage(debut, fin_incluse),
        ca_hebergement_total_centimes=ca_heb_total,
        ca_consommations_total_centimes=ca_conso_total,
        commissions_total_centimes=comm_total,
        ca_net_total_centimes=ca_heb_total - comm_total,
        nb_reservations_actives=nb_actives,
        panier_extras_par_resa_centimes=round(ca_conso_total / nb_actives) if nb_actives > 0 else 0,
        panier_extras_par_nuitee_pers_centimes=round(ca_conso_total / nuitees_personnes)
        if nuitees_personnes > 0
        else 0,
        par_canal=lignes_canaux,
        par_type_chambre=lignes_types,
        par_chambre=lignes_chambres,
        par_produit=lignes_produits,
        par_categorie_produit=lignes_cats,
        captation_petit_dejeuner=captation,
        par_etiquette=lignes_etq,
        distribution_lead_time=dist_lt,
        distribution_duree=dist_dur,
        annulations=analyse_ann,
        clientele=clientele,
    )


def _cumuler_produit(
    prod_agg: dict[str, dict],
    cat_agg: dict[str, dict],
    produits_cat: dict[str, CategorieProduit],
    libelle: str,
    reservation_id: int,
    importee_wubook: bool | None,
    qte: int,
    montant: int,
) -> None:
    cle = cle_normalisee(libelle)
    slot = prod_agg[cle]
    if not slot["libelle"]:
        slot["libelle"] = libelle
        slot["cat"] = _resoudre_categorie(libelle, produits_cat)
    slot["qte"] += qte
    slot["ca"] += montant
    slot["res"].add(reservation_id)
    if importee_wubook:
        slot["ota"] += qte
    else:
        slot["sp"] += qte
    c_cle, c_lib = slot["cat"]
    c_slot = cat_agg[c_cle]
    c_slot["libelle"] = c_lib
    c_slot["qte"] += qte
    c_slot["ca"] += montant
