"""Trésorerie, acomptes détenus, balance âgée, déclaration taxe de séjour et contrôle interne / audit."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, timedelta

import sqlalchemy as sa
from sqlalchemy import func
from sqlalchemy.orm import selectinload
from sqlmodel import select

from ma_receptionniste.analyses.communs import (
    bornes_utc_jours,
    en_local,
    factures_actives_reservation,
    libelle_plage,
    nom_client_reservation,
    noms_chambres_tries,
    prorata_taxe_sejour,
)
from ma_receptionniste.db import get_session
from ma_receptionniste.facturation import aujourd_hui_hotel, fuseau_hotel, montant_consommation, nuits
from ma_receptionniste.models import (
    LIBELLES_STATUT_TAXE,
    STATUTS_INACTIFS,
    Consommation,
    Facture,
    Historique,
    ModeCalculTaxeSejour,
    ModePaiement,
    Reglement,
    Reservation,
    Sejour,
    SejourTaxeSejour,
    StatutCollecteTaxe,
    StatutReservation,
    TypeDestinataire,
    TypeFacture,
)
from ma_receptionniste.modes_paiement import libelles_modes, modes_en_session

__all__ = [
    "AuditParUtilisateur",
    "DetailAcompteDetenu",
    "DetailCreance",
    "DetailOperationAudit",
    "LigneDeclarationTaxe",
    "LigneEncaissementMode",
    "PointSerieEncaissement",
    "RapportTresorerie",
    "SyntheseAudit",
    "SyntheseEncaissements",
    "TrancheBalanceAgee",
    "charger_tresorerie",
]

_TRANCHES_BALANCE = (
    ("non_echu", "Non échu / En cours"),
    ("0_30", "0–30j"),
    ("31_60", "31–60j"),
    ("61_90", "61–90j"),
    ("plus_90", "> 90j"),
)

_PREFIXES_AUDIT = (
    ("Règlement supprimé", "Règlement supprimé"),
    ("Règlement modifié", "Règlement modifié"),
    ("Consommation supprimée", "Consommation supprimée"),
    ("Consommation modifiée", "Consommation modifiée"),
    ("Séjour supprimé", "Séjour supprimé"),
    ("Réservation annulée", "Réservation annulée"),
    ("No-show déclaré", "No-show déclaré"),
)


@dataclass(frozen=True)
class PointSerieEncaissement:
    label: str
    total_centimes: int
    encaissements_centimes: int
    remboursements_centimes: int


@dataclass(frozen=True)
class LigneEncaissementMode:
    code: str
    libelle: str
    est_ota: bool
    nombre: int
    montant_centimes: int
    part_pct: float


@dataclass(frozen=True)
class SyntheseEncaissements:
    total_centimes: int
    encaissements_positifs_centimes: int
    remboursements_centimes: int
    acomptes_centimes: int
    nb_reglements: int
    panier_moyen_centimes: int
    par_mode: tuple[LigneEncaissementMode, ...]
    serie: tuple[PointSerieEncaissement, ...]


@dataclass(frozen=True)
class DetailAcompteDetenu:
    reservation_id: int
    reservation_uuid: str
    client: str
    chambres: str
    statut_libelle: str
    date_arrivee: date
    montant_acompte_centimes: int


@dataclass(frozen=True)
class TrancheBalanceAgee:
    cle: str
    libelle: str
    nb_dossiers: int
    montant_centimes: int


@dataclass(frozen=True)
class DetailCreance:
    reservation_id: int
    reservation_uuid: str
    client: str
    chambres: str
    destinataire_type: str
    numero_facture: int | None
    date_echeance: date
    jours_retard: int
    tranche_cle: str
    tranche_libelle: str
    montant_du_centimes: int
    montant_regle_centimes: int
    solde_centimes: int


@dataclass(frozen=True)
class LigneDeclarationTaxe:
    collecteur: str
    libelle: str
    prix_unitaire_centimes: int
    nb_sejours: int
    nuitees_taxees: int
    adultes: int
    enfants: int
    montant_centimes: int


@dataclass(frozen=True)
class AuditParUtilisateur:
    auteur: str
    total: int
    suppressions_reglements: int
    modifications_reglements: int
    suppressions_consos: int
    modifications_consos: int
    suppressions_sejours: int
    annulations_noshows: int


@dataclass(frozen=True)
class DetailOperationAudit:
    date_operation: date
    heure: str
    auteur: str
    categorie: str
    description: str
    reservation_id: int | None
    reservation_uuid: str | None


@dataclass(frozen=True)
class SyntheseAudit:
    nb_avoirs: int
    montant_avoirs_centimes: int
    nb_factures_remplacees: int
    nb_remises_negatives: int
    montant_remises_centimes: int
    nb_remboursements: int
    montant_remboursements_centimes: int
    par_utilisateur: tuple[AuditParUtilisateur, ...]
    journal: tuple[DetailOperationAudit, ...]


@dataclass(frozen=True)
class RapportTresorerie:
    debut: date
    fin_incluse: date
    libelle_periode: str
    aujourd_hui: date
    filtre_destinataire: str
    encaissements: SyntheseEncaissements
    total_acomptes_detenus_centimes: int
    acomptes_detenus: tuple[DetailAcompteDetenu, ...]
    tranches_balance: tuple[TrancheBalanceAgee, ...]
    total_balance_agee_centimes: int
    creances: tuple[DetailCreance, ...]
    declaration_taxe_sejour: tuple[LigneDeclarationTaxe, ...]
    total_taxe_etablissement_centimes: int
    total_taxe_plateformes_centimes: int
    audit: SyntheseAudit


def _tranche_retard(jours_retard: int) -> tuple[str, str]:
    if jours_retard <= 0:
        return _TRANCHES_BALANCE[0]
    if jours_retard <= 30:
        return _TRANCHES_BALANCE[1]
    if jours_retard <= 60:
        return _TRANCHES_BALANCE[2]
    if jours_retard <= 90:
        return _TRANCHES_BALANCE[3]
    return _TRANCHES_BALANCE[4]


def _libelle_statut(statut: StatutReservation) -> str:
    return {
        StatutReservation.option_devis: "Option / Devis",
        StatutReservation.confirmee: "Confirmée",
        StatutReservation.en_cours: "En cours",
        StatutReservation.parti: "Parti",
        StatutReservation.annulee: "Annulée",
        StatutReservation.no_show: "No-show",
    }.get(statut, str(statut))


def _categorie_historique(description: str) -> str | None:
    for prefixe, lib in _PREFIXES_AUDIT:
        if description.startswith(prefixe):
            return lib
    return None


def charger_tresorerie(
    debut: date,
    fin_incluse: date,
    *,
    aujourd_hui: date | None = None,
    filtre_destinataire: str = "tous",
) -> RapportTresorerie:
    if debut > fin_incluse:
        raise ValueError("La date de début doit être antérieure ou égale à la date de fin.")
    fin_exclue = fin_incluse + timedelta(days=1)
    filtre = filtre_destinataire if filtre_destinataire in ("tous", "particulier", "professionnel") else "tous"

    with get_session() as session:
        ref = aujourd_hui or aujourd_hui_hotel(session)
        tz = fuseau_hotel(session)
        modes_liste: list[ModePaiement] = modes_en_session(session)
        libelles = libelles_modes(modes_liste)
        codes_ota = {m.code for m in modes_liste if m.ota}

        # 1. Encaissements par date réelle de paiement
        sej_arr_subq = (
            select(Sejour.reservation_id.label("reservation_id"), func.min(Sejour.date_debut).label("d_arr"))
            .group_by(Sejour.reservation_id)
            .subquery()
        )
        b_deb, b_fin = bornes_utc_jours(debut, fin_exclue)
        reglements_periode = session.exec(
            select(Reglement.date, Reglement.montant_centimes, Reglement.mode, sej_arr_subq.c.d_arr)
            .outerjoin(sej_arr_subq, sej_arr_subq.c.reservation_id == Reglement.reservation_id)
            .where(Reglement.date >= b_deb)
            .where(Reglement.date < b_fin)
        ).all()

        total_enc = pos_enc = remb_enc = acomptes_enc = nb_regl = nb_remb = 0
        par_mode_agg: dict[str, dict] = defaultdict(lambda: {"nb": 0, "montant": 0})
        par_jour_enc: dict[date, list[int]] = defaultdict(lambda: [0, 0, 0])
        mode_mensuel = (fin_exclue - debut).days > 62
        par_mois_enc: dict[tuple[int, int], list[int]] = defaultdict(lambda: [0, 0, 0])

        for date_regl, montant_brut, mode_regl, d_arr in reglements_periode:
            j_regl = en_local(date_regl, tz).date()
            if not (debut <= j_regl < fin_exclue):
                continue
            montant = int(montant_brut)
            total_enc += montant
            nb_regl += 1
            if montant >= 0:
                pos_enc += montant
            else:
                remb_enc += montant
                nb_remb += 1
            if montant > 0 and d_arr is not None and j_regl < d_arr:
                acomptes_enc += montant
            pm = par_mode_agg[mode_regl]
            pm["nb"] += 1
            pm["montant"] += montant
            if mode_mensuel:
                cle_m = (j_regl.year, j_regl.month)
                par_mois_enc[cle_m][0] += montant
                if montant >= 0:
                    par_mois_enc[cle_m][1] += montant
                else:
                    par_mois_enc[cle_m][2] += montant
            else:
                par_jour_enc[j_regl][0] += montant
                if montant >= 0:
                    par_jour_enc[j_regl][1] += montant
                else:
                    par_jour_enc[j_regl][2] += montant

        if mode_mensuel:
            serie_enc: list[PointSerieEncaissement] = []
            cur = debut.replace(day=1)
            fin_m = fin_incluse.replace(day=1)
            while cur <= fin_m:
                vals = par_mois_enc[(cur.year, cur.month)]
                serie_enc.append(
                    PointSerieEncaissement(
                        label=f"{cur.month:02d}/{str(cur.year)[-2:]}",
                        total_centimes=vals[0],
                        encaissements_centimes=vals[1],
                        remboursements_centimes=vals[2],
                    )
                )
                cur = date(cur.year + 1, 1, 1) if cur.month == 12 else date(cur.year, cur.month + 1, 1)
        else:
            serie_enc = []
            cur = debut
            while cur < fin_exclue:
                vals = par_jour_enc[cur]
                serie_enc.append(
                    PointSerieEncaissement(
                        label=cur.strftime("%d/%m"),
                        total_centimes=vals[0],
                        encaissements_centimes=vals[1],
                        remboursements_centimes=vals[2],
                    )
                )
                cur += timedelta(days=1)

        lignes_modes = tuple(
            LigneEncaissementMode(
                code=code,
                libelle=libelles.get(code, code),
                est_ota=code in codes_ota,
                nombre=v["nb"],
                montant_centimes=v["montant"],
                part_pct=round(v["montant"] / total_enc * 100, 1) if total_enc > 0 else 0.0,
            )
            for code, v in sorted(par_mode_agg.items(), key=lambda kv: (-kv[1]["montant"], kv[0]))
        )
        synthese_enc = SyntheseEncaissements(
            total_centimes=total_enc,
            encaissements_positifs_centimes=pos_enc,
            remboursements_centimes=remb_enc,
            acomptes_centimes=acomptes_enc,
            nb_reglements=nb_regl,
            panier_moyen_centimes=round(pos_enc / max(nb_regl - nb_remb, 1)) if (nb_regl - nb_remb) > 0 else 0,
            par_mode=lignes_modes,
            serie=tuple(serie_enc),
        )

        # 2. Acomptes détenus & Balance âgée au jour J (agrégats SQL ciblés)
        regl_sum_subq = (
            select(
                Reglement.reservation_id.label("reservation_id"),
                func.sum(sa.cast(Reglement.montant_centimes, sa.BigInteger)).label("regle"),
            )
            .group_by(Reglement.reservation_id)
            .subquery()
        )
        acomptes_rows = session.exec(
            select(Reservation.id, regl_sum_subq.c.regle)
            .join(sej_arr_subq, sej_arr_subq.c.reservation_id == Reservation.id)
            .join(regl_sum_subq, regl_sum_subq.c.reservation_id == Reservation.id)
            .where(Reservation.statut.in_((StatutReservation.option_devis, StatutReservation.confirmee)))
            .where(sej_arr_subq.c.d_arr > ref)
            .where(regl_sum_subq.c.regle > 0)
        ).all()
        acomptes_map: dict[int, int] = {int(rid): int(regle) for rid, regle in acomptes_rows if rid is not None}

        montant_sej_expr = sa.case(
            (Sejour.montant_total_centimes.is_not(None), sa.cast(Sejour.montant_total_centimes, sa.BigInteger)),
            else_=sa.cast(Sejour.date_fin - Sejour.date_debut, sa.BigInteger)
            * sa.cast(Sejour.prix_nuit_centimes, sa.BigInteger),
        )
        heb_subq = (
            select(
                Sejour.reservation_id.label("reservation_id"),
                func.coalesce(func.sum(montant_sej_expr), 0).label("heb"),
            )
            .group_by(Sejour.reservation_id)
            .subquery()
        )
        taxe_subq = (
            select(
                Sejour.reservation_id.label("reservation_id"),
                func.coalesce(
                    func.sum(
                        sa.cast(SejourTaxeSejour.quantite, sa.BigInteger)
                        * sa.cast(SejourTaxeSejour.prix_unitaire_centimes, sa.BigInteger)
                    ),
                    0,
                ).label("taxe"),
            )
            .join(Sejour, Sejour.id == SejourTaxeSejour.sejour_id)
            .group_by(Sejour.reservation_id)
            .subquery()
        )
        conso_subq = (
            select(
                Consommation.reservation_id.label("reservation_id"),
                func.coalesce(
                    func.sum(
                        sa.cast(Consommation.quantite, sa.BigInteger)
                        * sa.cast(Consommation.prix_unitaire_centimes, sa.BigInteger)
                    ),
                    0,
                ).label("conso"),
            )
            .group_by(Consommation.reservation_id)
            .subquery()
        )
        has_fac_exists = select(Facture.id).where(Facture.reservation_id == Reservation.id).exists()
        du_expr = heb_subq.c.heb + func.coalesce(taxe_subq.c.taxe, 0) + func.coalesce(conso_subq.c.conso, 0)
        regle_expr = func.coalesce(regl_sum_subq.c.regle, 0)
        creances_rows = session.exec(
            select(Reservation.id, du_expr.label("du"), regle_expr.label("regle"))
            .join(heb_subq, heb_subq.c.reservation_id == Reservation.id)
            .outerjoin(taxe_subq, taxe_subq.c.reservation_id == Reservation.id)
            .outerjoin(conso_subq, conso_subq.c.reservation_id == Reservation.id)
            .outerjoin(regl_sum_subq, regl_sum_subq.c.reservation_id == Reservation.id)
            .where(Reservation.statut != StatutReservation.option_devis)
            .where(sa.or_(Reservation.statut.notin_(STATUTS_INACTIFS), has_fac_exists))
            .where(du_expr > regle_expr)
        ).all()
        creances_map: dict[int, tuple[int, int]] = {
            int(rid): (int(du), int(regle)) for rid, du, regle in creances_rows if rid is not None
        }

        ids_cibles = sorted(set(acomptes_map) | set(creances_map))
        reservations_cibles: dict[int, Reservation] = {}
        for i in range(0, len(ids_cibles), 500):
            lot = ids_cibles[i : i + 500]
            for res in session.exec(
                select(Reservation)
                .where(Reservation.id.in_(lot))
                .options(
                    selectinload(Reservation.client),
                    selectinload(Reservation.sejours).selectinload(Sejour.chambre),
                    selectinload(Reservation.factures),
                )
            ).all():
                if res.id is not None:
                    reservations_cibles[int(res.id)] = res

        acomptes_liste: list[DetailAcompteDetenu] = []
        for rid, regle in acomptes_map.items():
            res = reservations_cibles.get(rid)
            if res is None or not res.sejours:
                continue
            d_arr = min(s.date_debut for s in res.sejours)
            acomptes_liste.append(
                DetailAcompteDetenu(
                    reservation_id=rid,
                    reservation_uuid=res.uuid,
                    client=nom_client_reservation(res),
                    chambres=noms_chambres_tries(res.sejours),
                    statut_libelle=_libelle_statut(res.statut),
                    date_arrivee=d_arr,
                    montant_acompte_centimes=regle,
                )
            )

        creances_liste: list[DetailCreance] = []
        tranches_agg: dict[str, dict] = {cle: {"lib": lib, "nb": 0, "montant": 0} for cle, lib in _TRANCHES_BALANCE}
        for rid, (du, regle) in creances_map.items():
            res = reservations_cibles.get(rid)
            if res is None or not res.sejours:
                continue
            solde = du - regle
            if solde <= 0:
                continue
            d_dep = max(s.date_fin for s in res.sejours)
            factures_act = factures_actives_reservation(res.factures)
            est_inactif = res.statut in STATUTS_INACTIFS
            if est_inactif and not factures_act:
                continue

            fac_ref = max(factures_act, key=lambda f: f.numero) if factures_act else None
            if fac_ref is not None:
                dest_type = (
                    "professionnel"
                    if TypeDestinataire(str(fac_ref.destinataire_type)) is TypeDestinataire.professionnel
                    else "particulier"
                )
                d_ech = fac_ref.date_echeance
                num_fac = fac_ref.numero
            else:
                dest_type = "particulier"
                d_ech = d_dep
                num_fac = None

            if filtre != "tous" and dest_type != filtre:
                continue

            retard = max((ref - d_ech).days, 0)
            tr_cle, tr_lib = _tranche_retard(retard)
            tranches_agg[tr_cle]["nb"] += 1
            tranches_agg[tr_cle]["montant"] += solde
            creances_liste.append(
                DetailCreance(
                    reservation_id=rid,
                    reservation_uuid=res.uuid,
                    client=nom_client_reservation(res),
                    chambres=noms_chambres_tries(res.sejours),
                    destinataire_type="Professionnel" if dest_type == "professionnel" else "Particulier",
                    numero_facture=num_fac,
                    date_echeance=d_ech,
                    jours_retard=retard,
                    tranche_cle=tr_cle,
                    tranche_libelle=tr_lib,
                    montant_du_centimes=du,
                    montant_regle_centimes=regle,
                    solde_centimes=solde,
                )
            )

        acomptes_liste.sort(key=lambda a: (a.date_arrivee, a.client.casefold()))
        creances_liste.sort(key=lambda c: (-c.jours_retard, -c.solde_centimes, c.client.casefold()))
        tranches_balance = tuple(
            TrancheBalanceAgee(
                cle=cle,
                libelle=tranches_agg[cle]["lib"],
                nb_dossiers=tranches_agg[cle]["nb"],
                montant_centimes=tranches_agg[cle]["montant"],
            )
            for cle, _ in _TRANCHES_BALANCE
        )

        # 3. Déclaration taxe de séjour sur [debut, fin_exclue)
        sejours_taxe = session.exec(
            select(Sejour, Reservation)
            .join(Reservation, Reservation.id == Sejour.reservation_id)
            .options(selectinload(Sejour.taxes_sejour).selectinload(SejourTaxeSejour.dates))
            .where(Reservation.statut.notin_(STATUTS_INACTIFS))
            .where(Reservation.statut != StatutReservation.option_devis)
            .where(Sejour.date_debut < fin_exclue)
            .where(Sejour.date_fin > debut)
        ).all()
        taxe_agg: dict[tuple[str, str, int], dict] = defaultdict(
            lambda: {"sejours": set(), "nuitees": 0, "adultes": 0, "enfants": 0, "montant": 0}
        )
        tot_taxe_etab = 0
        tot_taxe_ota = 0
        for sejour, _ in sejours_taxe:
            n_total = nuits(sejour.date_debut, sejour.date_fin)
            if n_total <= 0 or not sejour.taxes_sejour:
                continue
            d_deb_c = max(sejour.date_debut, debut)
            d_fin_c = min(sejour.date_fin, fin_exclue)
            n_p = (d_fin_c - d_deb_c).days
            if n_p <= 0:
                continue
            for ligne in sejour.taxes_sejour:
                statut_c = (
                    ligne.statut_collecte
                    if isinstance(ligne.statut_collecte, StatutCollecteTaxe)
                    else StatutCollecteTaxe(str(ligne.statut_collecte))
                )
                collecteur = LIBELLES_STATUT_TAXE.get(statut_c, str(statut_c))
                mode = (
                    ligne.mode_calcul
                    if isinstance(ligne.mode_calcul, ModeCalculTaxeSejour)
                    else ModeCalculTaxeSejour(str(ligne.mode_calcul))
                )
                if mode is ModeCalculTaxeSejour.forfait_sejour:
                    montant = prorata_taxe_sejour(ligne.quantite * ligne.prix_unitaire_centimes, n_p, n_total)
                    nuitees_t = n_p
                else:
                    dates_ligne = [d.date for d in ligne.dates] if ligne.dates else []
                    nb_j = sum(1 for j in dates_ligne if debut <= j < fin_exclue) if dates_ligne else n_p
                    nuitees_t = ligne.quantite_par_nuit * nb_j
                    montant = nuitees_t * ligne.prix_unitaire_centimes
                if montant == 0 and statut_c is not StatutCollecteTaxe.exoneree:
                    continue
                slot = taxe_agg[(collecteur, ligne.libelle, int(ligne.prix_unitaire_centimes))]
                if sejour.id is not None:
                    slot["sejours"].add(sejour.id)
                slot["nuitees"] += nuitees_t
                slot["adultes"] += max(sejour.adultes or 0, 0) * n_p
                slot["enfants"] += max(sejour.enfants or 0, 0) * n_p
                slot["montant"] += montant
                if statut_c is StatutCollecteTaxe.collectee_ota:
                    tot_taxe_ota += montant
                elif statut_c is StatutCollecteTaxe.a_collecter:
                    tot_taxe_etab += montant

        decl_taxe = tuple(
            LigneDeclarationTaxe(
                collecteur=col,
                libelle=lib,
                prix_unitaire_centimes=pu,
                nb_sejours=len(v["sejours"]),
                nuitees_taxees=v["nuitees"],
                adultes=v["adultes"],
                enfants=v["enfants"],
                montant_centimes=v["montant"],
            )
            for (col, lib, pu), v in sorted(taxe_agg.items(), key=lambda kv: (kv[0][0], kv[0][1].casefold(), kv[0][2]))
        )

        # 4. Contrôle interne & Audit sur [debut, fin_exclue)
        factures_p = session.exec(
            select(Facture).where(Facture.date_emission >= debut).where(Facture.date_emission < fin_exclue)
        ).all()
        avoirs = [f for f in factures_p if TypeFacture(str(f.type_facture)) is TypeFacture.avoir]
        nb_remplacees = sum(1 for f in factures_p if f.remplace_id is not None)

        remises = session.exec(
            select(Consommation)
            .where(Consommation.prix_unitaire_centimes < 0)
            .where(Consommation.date >= b_deb)
            .where(Consommation.date < b_fin)
        ).all()
        remises_p = [c for c in remises if debut <= en_local(c.date, tz).date() < fin_exclue]

        hist_lignes = session.exec(
            select(Historique)
            .where(Historique.date >= b_deb)
            .where(Historique.date < b_fin)
            .where(sa.or_(*(Historique.description.like(f"{p}%") for p, _ in _PREFIXES_AUDIT)))
            .options(selectinload(Historique.user), selectinload(Historique.reservation))
            .order_by(Historique.date.desc())
        ).all()

        audit_users: dict[str, Counter[str]] = defaultdict(Counter)
        journal: list[DetailOperationAudit] = []
        for h in hist_lignes:
            dt_loc = en_local(h.date, tz)
            if not (debut <= dt_loc.date() < fin_exclue):
                continue
            cat = _categorie_historique(h.description)
            if cat is None:
                continue
            auteur = h.user.nom if h.user is not None and h.user.nom else (h.auteur_api or "Système")
            audit_users[auteur][cat] += 1
            journal.append(
                DetailOperationAudit(
                    date_operation=dt_loc.date(),
                    heure=dt_loc.strftime("%H:%M"),
                    auteur=auteur,
                    categorie=cat,
                    description=h.description,
                    reservation_id=h.reservation_id,
                    reservation_uuid=h.reservation.uuid if h.reservation is not None else None,
                )
            )

        par_user = tuple(
            AuditParUtilisateur(
                auteur=auteur,
                total=sum(c.values()),
                suppressions_reglements=c["Règlement supprimé"],
                modifications_reglements=c["Règlement modifié"],
                suppressions_consos=c["Consommation supprimée"],
                modifications_consos=c["Consommation modifiée"],
                suppressions_sejours=c["Séjour supprimé"],
                annulations_noshows=c["Réservation annulée"] + c["No-show déclaré"],
            )
            for auteur, c in sorted(audit_users.items(), key=lambda kv: (-sum(kv[1].values()), kv[0].casefold()))
        )

        audit = SyntheseAudit(
            nb_avoirs=len(avoirs),
            montant_avoirs_centimes=sum(int(a.total_a_payer_centimes) for a in avoirs),
            nb_factures_remplacees=nb_remplacees,
            nb_remises_negatives=len(remises_p),
            montant_remises_centimes=sum(montant_consommation(c) for c in remises_p),
            nb_remboursements=nb_remb,
            montant_remboursements_centimes=remb_enc,
            par_utilisateur=par_user,
            journal=tuple(journal[:200]),
        )

    return RapportTresorerie(
        debut=debut,
        fin_incluse=fin_incluse,
        libelle_periode=libelle_plage(debut, fin_incluse),
        aujourd_hui=ref,
        filtre_destinataire=filtre,
        encaissements=synthese_enc,
        total_acomptes_detenus_centimes=sum(a.montant_acompte_centimes for a in acomptes_liste),
        acomptes_detenus=tuple(acomptes_liste),
        tranches_balance=tranches_balance,
        total_balance_agee_centimes=sum(c.solde_centimes for c in creances_liste),
        creances=tuple(creances_liste),
        declaration_taxe_sejour=decl_taxe,
        total_taxe_etablissement_centimes=tot_taxe_etab,
        total_taxe_plateformes_centimes=tot_taxe_ota,
        audit=audit,
    )
