"""Analyses prévisionnelles : OTB, Booking Pace / STLY, Forecast 12 mois, tension et Pick-up."""

from __future__ import annotations

import asyncio
import logging
import os
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta

from nicegui import run
from sqlalchemy import func
from sqlalchemy.orm import selectinload
from sqlmodel import Session, select

from ma_receptionniste.analyses.communs import (
    MOIS_COURTS,
    MOIS_LONGS,
    bloquees_par_jour,
    bornes_utc_jours,
    decaler_annee,
    en_local,
    mois_suivant,
    montants_par_nuit_sejour,
    montants_par_nuit_valeurs,
    nom_client_reservation,
    noms_chambres_tries,
)
from ma_receptionniste.db import get_session, get_session_globale
from ma_receptionniste.evenements import evenements_visibles_en_session
from ma_receptionniste.facturation import aujourd_hui_hotel, fuseau_hotel, montant_sejour, nuits
from ma_receptionniste.models import (
    COULEURS_IMPORTANCE_PAR_DEFAUT,
    LIBELLES_IMPORTANCE,
    STATUTS_INACTIFS,
    Chambre,
    Hotel,
    ImportanceEvenement,
    ObjectifMensuel,
    Reservation,
    Sejour,
    SnapshotOtb,
    StatutReservation,
    TypeChambre,
)
from ma_receptionniste.tenant import contexte_hotel, hotel_id_courant
from ma_receptionniste.vendabilite import chambres_non_vendables, sejour_vendable, sejours_vendables

__all__ = [
    "DetailMouvementPickup",
    "DetailReservationJour",
    "DispoTypeJour",
    "EvenementTension",
    "LigneForecastMois",
    "LignePickupCanal",
    "LignePickupMois",
    "LigneTensionJour",
    "RapportPrevisions",
    "SyntheseOtb",
    "SynthesePickup",
    "arreter_snapshots_otb_auto",
    "capturer_snapshot_otb",
    "capturer_snapshots_tous_hotels",
    "charger_previsions",
    "demarrer_snapshots_otb_auto",
]

_LOGGER = logging.getLogger(__name__)
INTERVALLE_VERIFICATION_SNAPSHOT = 3600
_tache_snapshot: asyncio.Task | None = None


@dataclass(frozen=True)
class SyntheseOtb:
    horizon_jours: int
    nuits_vendables: int
    nuits_bloquees: int
    nuits_confirmees: int
    nuits_options: int
    reste_a_vendre: int
    taux_occupation: float
    adr_centimes: int
    revpar_centimes: int
    ca_hebergement_centimes: int
    ca_options_centimes: int
    stly_nuits: int
    stly_taux_occupation: float
    stly_ca_centimes: int
    ecart_stly_pts: float
    ecart_stly_ca_centimes: int
    final_n1_nuits: int
    final_n1_taux_occupation: float
    final_n1_ca_centimes: int
    stly_depuis_snapshot: bool


@dataclass(frozen=True)
class LigneForecastMois:
    annee: int
    mois: int
    libelle: str
    nuits_vendables: int
    nuits_confirmees: int
    taux_occupation_otb: float
    adr_otb_centimes: int
    ca_otb_centimes: int
    nuits_options: int
    ca_options_centimes: int
    stly_taux_occupation: float
    stly_ca_centimes: int
    final_n1_taux_occupation: float
    final_n1_ca_centimes: int
    budget_ca_centimes: int
    projection_nuits: int
    projection_to: float
    projection_ca_centimes: int


@dataclass(frozen=True)
class EvenementTension:
    note: str
    importance_libelle: str
    couleur: str
    bloquant: bool


@dataclass(frozen=True)
class DetailReservationJour:
    reservation_id: int
    reservation_uuid: str
    client: str
    chambres: str
    statut_libelle: str
    canal: str
    prix_nuit_centimes: int
    est_option: bool


@dataclass(frozen=True)
class DispoTypeJour:
    libelle: str
    total: int
    occupees: int
    bloquees: int
    restantes: int


@dataclass(frozen=True)
class LigneTensionJour:
    jour: date
    evenements: tuple[EvenementTension, ...]
    nuits_bloquees: int
    nuits_vendues: int
    nuits_vendables: int
    reste_a_vendre: int
    taux_occupation: float
    adr_otb_centimes: int
    prix_defaut_moyen_centimes: int
    ecart_prix_defaut_pct: float
    nuits_options: int
    pickup_7j_nuits: int
    reservations: tuple[DetailReservationJour, ...]
    dispos_par_type: tuple[DispoTypeJour, ...]


@dataclass(frozen=True)
class LignePickupMois:
    label: str
    nuits_gagnees: int
    ca_gagne_centimes: int
    nuits_perdues: int
    ca_perdu_centimes: int
    nuits_net: int
    ca_net_centimes: int


@dataclass(frozen=True)
class LignePickupCanal:
    canal: str
    reservations_nouvelles: int
    nuits_gagnees: int
    ca_gagne_centimes: int
    annulations: int
    nuits_perdues: int
    ca_perdu_centimes: int
    nuits_net: int
    ca_net_centimes: int


@dataclass(frozen=True)
class DetailMouvementPickup:
    reservation_id: int
    reservation_uuid: str
    type_mouvement: str
    date_mouvement: date
    date_arrivee: date | None
    client: str
    canal: str
    nuits: int
    ca_centimes: int


@dataclass(frozen=True)
class SynthesePickup:
    fenetre_jours: int
    nouvelles_reservations: int
    nuits_gagnees: int
    ca_gagne_centimes: int
    annulations: int
    no_shows: int
    nuits_perdues: int
    ca_perdu_centimes: int
    nuits_net: int
    ca_net_centimes: int
    adr_pickup_centimes: int
    par_mois: tuple[LignePickupMois, ...]
    par_canal: tuple[LignePickupCanal, ...]
    details: tuple[DetailMouvementPickup, ...]


@dataclass(frozen=True)
class RapportPrevisions:
    aujourd_hui: date
    horizon_jours: int
    fenetre_pickup_jours: int
    synthese: SyntheseOtb
    forecast_12_mois: tuple[LigneForecastMois, ...]
    tension: tuple[LigneTensionJour, ...]
    pickup: SynthesePickup
    dernier_snapshot: date | None
    nb_jours_snapshots: int


def _calculer_otb_par_jour(
    session: Session,
    debut: date,
    fin_exclue: date,
    chambres: list[Chambre],
) -> dict[date, dict]:
    chambres_ids = [ch.id for ch in chambres if ch.id is not None]
    evenements = evenements_visibles_en_session(session, debut, fin_exclue)
    bloquees = bloquees_par_jour(evenements, chambres_ids, debut, fin_exclue)
    sejours = session.exec(
        select(
            Sejour.date_debut,
            Sejour.date_fin,
            Sejour.prix_nuit_centimes,
            Sejour.montant_total_centimes,
            Reservation.statut,
        )
        .join(Reservation, Reservation.id == Sejour.reservation_id)
        .where(Reservation.statut.notin_(STATUTS_INACTIFS))
        .where(Sejour.date_debut < fin_exclue)
        .where(Sejour.date_fin > debut)
        .where(sejour_vendable())
    ).all()

    par_jour: dict[date, dict] = {}
    courant = debut
    while courant < fin_exclue:
        nb_bloq = len(bloquees[courant])
        par_jour[courant] = {
            "vendables": max(len(chambres) - nb_bloq, 0),
            "bloquees": nb_bloq,
            "confirmees": 0,
            "options": 0,
            "ca_conf": 0,
            "ca_opt": 0,
        }
        courant += timedelta(days=1)

    for d_deb, d_fin, prix_nuit, montant_tot, statut in sejours:
        est_option = statut == StatutReservation.option_devis
        for jour_nuit, montant_nuit in montants_par_nuit_valeurs(
            d_deb, d_fin, prix_nuit, montant_tot, debut, fin_exclue
        ):
            slot = par_jour.get(jour_nuit)
            if slot is None:
                continue
            if est_option:
                slot["options"] += 1
                slot["ca_opt"] += montant_nuit
            else:
                slot["confirmees"] += 1
                slot["ca_conf"] += montant_nuit
    return par_jour


def capturer_snapshot_otb(
    hotel_id: int | None = None,
    *,
    date_snapshot: date | None = None,
    horizon_jours: int = 365,
) -> int:
    """Enregistre (upsert idempotent) le portefeuille OTB jour par jour pour l'hôtel."""
    cible = hotel_id if hotel_id is not None else hotel_id_courant()
    with contexte_hotel(cible) if cible is not None else _nullctx():
        with get_session() as session:
            d_snap = date_snapshot or aujourd_hui_hotel(session)
            horizon = max(1, min(int(horizon_jours), 730))
            d_fin = d_snap + timedelta(days=horizon)
            chambres = list(session.exec(select(Chambre).where(Chambre.non_vendable.is_(False))).all())
            otb = _calculer_otb_par_jour(session, d_snap, d_fin, chambres)

            existants = {
                s.date_sejour: s
                for s in session.exec(
                    select(SnapshotOtb).where(
                        SnapshotOtb.date_snapshot == d_snap,
                        SnapshotOtb.date_sejour >= d_snap,
                        SnapshotOtb.date_sejour < d_fin,
                    )
                ).all()
            }
            for jour_sejour, slot in otb.items():
                snap = existants.get(jour_sejour)
                if snap is None:
                    snap = SnapshotOtb(
                        date_snapshot=d_snap,
                        date_sejour=jour_sejour,
                        nuits_vendables=slot["vendables"],
                        nuits_confirmees=slot["confirmees"],
                        nuits_options=slot["options"],
                        ca_hebergement_centimes=slot["ca_conf"],
                        ca_options_centimes=slot["ca_opt"],
                    )
                else:
                    snap.nuits_vendables = slot["vendables"]
                    snap.nuits_confirmees = slot["confirmees"]
                    snap.nuits_options = slot["options"]
                    snap.ca_hebergement_centimes = slot["ca_conf"]
                    snap.ca_options_centimes = slot["ca_opt"]
                session.add(snap)
            session.commit()
            return len(otb)


class _nullctx:
    def __enter__(self):
        return None

    def __exit__(self, *_):
        return False


def capturer_snapshots_tous_hotels() -> int:
    """Capture 1 snapshot quotidien par hôtel actif qui n'en possède pas encore aujourd'hui."""
    with get_session_globale() as session:
        hotel_ids = [
            int(hid) for hid in session.exec(select(Hotel.id).where(Hotel.actif.is_(True))).all() if hid is not None
        ]
    captures = 0
    for hid in hotel_ids:
        try:
            with contexte_hotel(hid), get_session(hid) as session:
                jour_local = aujourd_hui_hotel(session)
                deja_fait = session.exec(
                    select(SnapshotOtb.id).where(SnapshotOtb.date_snapshot == jour_local).limit(1)
                ).first()
            if deja_fait is None:
                capturer_snapshot_otb(hid, date_snapshot=jour_local)
                captures += 1
        except Exception:
            _LOGGER.exception("Erreur lors de la capture OTB de l'hôtel %s", hid)
    return captures


async def _boucle_snapshots_otb() -> None:
    while True:
        try:
            await run.io_bound(capturer_snapshots_tous_hotels)
        except asyncio.CancelledError:
            raise
        except Exception:
            _LOGGER.exception("Erreur dans la boucle automatique de snapshots OTB")
        await asyncio.sleep(INTERVALLE_VERIFICATION_SNAPSHOT)


def demarrer_snapshots_otb_auto() -> None:
    global _tache_snapshot
    if os.environ.get("APP_ENV") == "test" or os.environ.get("ANALYSES_SNAPSHOT_AUTO") == "0":
        return
    if _tache_snapshot is not None and not _tache_snapshot.done():
        return
    _tache_snapshot = asyncio.create_task(_boucle_snapshots_otb(), name="analyses-snapshots-otb")


def arreter_snapshots_otb_auto() -> None:
    global _tache_snapshot
    if _tache_snapshot is not None and not _tache_snapshot.done():
        _tache_snapshot.cancel()
    _tache_snapshot = None


def _stly_par_jour(
    session: Session,
    debut_n1: date,
    fin_n1_exclue: date,
    as_of: date,
    chambres: list[Chambre],
    tz,
) -> tuple[dict[date, tuple[int, int]], bool]:
    """Retourne ({jour_n1: (nuits_confirmees, ca_centimes)}, depuis_snapshot)."""
    snaps = list(
        session.exec(
            select(SnapshotOtb).where(
                SnapshotOtb.date_snapshot == as_of,
                SnapshotOtb.date_sejour >= debut_n1,
                SnapshotOtb.date_sejour < fin_n1_exclue,
            )
        ).all()
    )
    if snaps:
        return (
            {s.date_sejour: (s.nuits_confirmees, s.ca_hebergement_centimes) for s in snaps},
            True,
        )

    # Reconstruction historique via date_creation <= as_of (fin de journée locale)
    limite_local = datetime.combine(as_of + timedelta(days=1), time.min, tzinfo=tz)
    limite_utc = limite_local.astimezone(UTC)
    sejours = session.exec(
        select(
            Sejour.date_debut,
            Sejour.date_fin,
            Sejour.prix_nuit_centimes,
            Sejour.montant_total_centimes,
            Reservation.statut,
            Reservation.annulee_le,
        )
        .join(Reservation, Reservation.id == Sejour.reservation_id)
        .where(Reservation.statut != StatutReservation.option_devis)
        .where(Reservation.date_creation < limite_utc)
        .where(Sejour.date_debut < fin_n1_exclue)
        .where(Sejour.date_fin > debut_n1)
        .where(sejour_vendable())
    ).all()

    agg: dict[date, list[int]] = defaultdict(lambda: [0, 0])
    for d_deb, d_fin, prix_nuit, montant_tot, statut, annulee_le in sejours:
        est_inactif = statut in STATUTS_INACTIFS
        if est_inactif:
            if annulee_le is None or en_local(annulee_le, tz) < limite_local:
                continue
        for jour_nuit, montant_nuit in montants_par_nuit_valeurs(
            d_deb, d_fin, prix_nuit, montant_tot, debut_n1, fin_n1_exclue
        ):
            agg[jour_nuit][0] += 1
            agg[jour_nuit][1] += montant_nuit
    del chambres
    return {d: (v[0], v[1]) for d, v in agg.items()}, False


def _libelle_statut_court(statut: StatutReservation) -> str:
    return {
        StatutReservation.option_devis: "Option",
        StatutReservation.confirmee: "Confirmée",
        StatutReservation.en_cours: "En cours",
        StatutReservation.parti: "Parti",
        StatutReservation.annulee: "Annulée",
        StatutReservation.no_show: "No-show",
    }.get(statut, str(statut))


def _construire_pickup(
    session: Session,
    aujourd_hui: date,
    fenetre_jours: int,
    tz,
) -> tuple[SynthesePickup, dict[date, int]]:
    debut_f = aujourd_hui - timedelta(days=fenetre_jours - 1)
    b_deb, b_fin = bornes_utc_jours(debut_f, aujourd_hui + timedelta(days=1))

    creees = session.exec(
        select(Reservation)
        .where(Reservation.statut.notin_(STATUTS_INACTIFS))
        .where(Reservation.statut != StatutReservation.option_devis)
        .where(Reservation.date_creation >= b_deb)
        .where(Reservation.date_creation < b_fin)
        .options(selectinload(Reservation.sejours), selectinload(Reservation.client))
    ).all()

    inactives = session.exec(
        select(Reservation)
        .where(Reservation.statut.in_(STATUTS_INACTIFS))
        .where(Reservation.annulee_le.is_not(None))
        .where(Reservation.annulee_le >= b_deb)
        .where(Reservation.annulee_le < b_fin)
        .options(selectinload(Reservation.sejours), selectinload(Reservation.client))
    ).all()

    non_vendables = chambres_non_vendables(session)
    debut_7j = aujourd_hui - timedelta(days=6)
    pickup_7j_par_date: dict[date, int] = defaultdict(int)

    par_mois: dict[tuple[int, int], dict] = defaultdict(lambda: {"g_n": 0, "g_ca": 0, "p_n": 0, "p_ca": 0})
    par_canal: dict[str, dict] = defaultdict(lambda: {"rn": 0, "gn": 0, "gca": 0, "ann": 0, "pn": 0, "pca": 0})
    details: list[DetailMouvementPickup] = []
    nb_nouvelles = 0
    nuits_g = 0
    ca_g = 0
    nb_annul = 0
    nb_ns = 0
    nuits_p = 0
    ca_p = 0

    for res in creees:
        j_cree = en_local(res.date_creation, tz).date()
        if not (debut_f <= j_cree <= aujourd_hui):
            continue
        sejours = sejours_vendables(res.sejours, non_vendables)
        if res.sejours and not sejours:
            continue
        canal = res.partenaire or "Non renseigné"
        n_res = 0
        ca_res = 0
        d_arr = min((s.date_debut for s in sejours), default=None)
        for s in sejours:
            n_s = nuits(s.date_debut, s.date_fin)
            if n_s <= 0:
                continue
            ca_s = montant_sejour(s)
            n_res += n_s
            ca_res += ca_s
            for j_nuit, m_nuit in montants_par_nuit_sejour(s, s.date_debut, s.date_fin):
                pm = par_mois[(j_nuit.year, j_nuit.month)]
                pm["g_n"] += 1
                pm["g_ca"] += m_nuit
                if debut_7j <= j_cree <= aujourd_hui:
                    pickup_7j_par_date[j_nuit] += 1
        nb_nouvelles += 1
        nuits_g += n_res
        ca_g += ca_res
        pc = par_canal[canal]
        pc["rn"] += 1
        pc["gn"] += n_res
        pc["gca"] += ca_res
        details.append(
            DetailMouvementPickup(
                reservation_id=res.id or 0,
                reservation_uuid=res.uuid,
                type_mouvement="Nouvelle",
                date_mouvement=j_cree,
                date_arrivee=d_arr,
                client=nom_client_reservation(res),
                canal=canal,
                nuits=n_res,
                ca_centimes=ca_res,
            )
        )

    # Remplir pickup_7j si fenetre < 7j
    if fenetre_jours < 7:
        b7_deb, b7_fin = bornes_utc_jours(debut_7j, aujourd_hui + timedelta(days=1))
        creees_7 = session.exec(
            select(Reservation)
            .where(Reservation.statut.notin_(STATUTS_INACTIFS))
            .where(Reservation.statut != StatutReservation.option_devis)
            .where(Reservation.date_creation >= b7_deb)
            .where(Reservation.date_creation < b7_fin)
            .options(selectinload(Reservation.sejours))
        ).all()
        pickup_7j_par_date.clear()
        for res in creees_7:
            j_cree = en_local(res.date_creation, tz).date()
            if not (debut_7j <= j_cree <= aujourd_hui):
                continue
            for s in sejours_vendables(res.sejours, non_vendables):
                courant = s.date_debut
                while courant < s.date_fin:
                    pickup_7j_par_date[courant] += 1
                    courant += timedelta(days=1)

    for res in inactives:
        if res.annulee_le is None:
            continue
        j_ann = en_local(res.annulee_le, tz).date()
        if not (debut_f <= j_ann <= aujourd_hui):
            continue
        sejours = sejours_vendables(res.sejours, non_vendables)
        if res.sejours and not sejours:
            continue
        canal = res.partenaire or "Non renseigné"
        n_res = 0
        ca_res = 0
        d_arr = min((s.date_debut for s in sejours), default=None)
        for s in sejours:
            n_s = nuits(s.date_debut, s.date_fin)
            if n_s <= 0:
                continue
            ca_s = montant_sejour(s)
            n_res += n_s
            ca_res += ca_s
            for j_nuit, m_nuit in montants_par_nuit_sejour(s, s.date_debut, s.date_fin):
                pm = par_mois[(j_nuit.year, j_nuit.month)]
                pm["p_n"] += 1
                pm["p_ca"] += m_nuit
        if res.statut == StatutReservation.no_show:
            nb_ns += 1
            type_m = "No-show"
        else:
            nb_annul += 1
            type_m = "Annulation"
        nuits_p += n_res
        ca_p += ca_res
        pc = par_canal[canal]
        pc["ann"] += 1
        pc["pn"] += n_res
        pc["pca"] += ca_res
        details.append(
            DetailMouvementPickup(
                reservation_id=res.id or 0,
                reservation_uuid=res.uuid,
                type_mouvement=type_m,
                date_mouvement=j_ann,
                date_arrivee=d_arr,
                client=nom_client_reservation(res),
                canal=canal,
                nuits=-n_res,
                ca_centimes=-ca_res,
            )
        )

    lignes_mois = tuple(
        LignePickupMois(
            label=f"{MOIS_COURTS[m - 1]} {a}",
            nuits_gagnees=v["g_n"],
            ca_gagne_centimes=v["g_ca"],
            nuits_perdues=v["p_n"],
            ca_perdu_centimes=v["p_ca"],
            nuits_net=v["g_n"] - v["p_n"],
            ca_net_centimes=v["g_ca"] - v["p_ca"],
        )
        for (a, m), v in sorted(par_mois.items())
    )
    lignes_canal = tuple(
        LignePickupCanal(
            canal=canal,
            reservations_nouvelles=v["rn"],
            nuits_gagnees=v["gn"],
            ca_gagne_centimes=v["gca"],
            annulations=v["ann"],
            nuits_perdues=v["pn"],
            ca_perdu_centimes=v["pca"],
            nuits_net=v["gn"] - v["pn"],
            ca_net_centimes=v["gca"] - v["pca"],
        )
        for canal, v in sorted(par_canal.items(), key=lambda kv: (-(kv[1]["gca"] - kv[1]["pca"]), kv[0].casefold()))
    )
    details.sort(key=lambda d: (d.date_mouvement, d.reservation_id), reverse=True)
    nuits_net = nuits_g - nuits_p
    ca_net = ca_g - ca_p
    return (
        SynthesePickup(
            fenetre_jours=fenetre_jours,
            nouvelles_reservations=nb_nouvelles,
            nuits_gagnees=nuits_g,
            ca_gagne_centimes=ca_g,
            annulations=nb_annul,
            no_shows=nb_ns,
            nuits_perdues=nuits_p,
            ca_perdu_centimes=ca_p,
            nuits_net=nuits_net,
            ca_net_centimes=ca_net,
            adr_pickup_centimes=round(ca_g / nuits_g) if nuits_g > 0 else 0,
            par_mois=lignes_mois,
            par_canal=lignes_canal,
            details=tuple(details[:200]),
        ),
        pickup_7j_par_date,
    )


def charger_previsions(
    horizon_jours: int = 90,
    *,
    fenetre_pickup_jours: int = 7,
    aujourd_hui: date | None = None,
) -> RapportPrevisions:
    horizon = max(7, min(int(horizon_jours), 365))
    fenetre = fenetre_pickup_jours if fenetre_pickup_jours in (1, 7, 14, 30) else 7
    with get_session() as session:
        ref = aujourd_hui or aujourd_hui_hotel(session)
        tz = fuseau_hotel(session)
        chambres = list(
            session.exec(
                select(Chambre)
                .where(Chambre.non_vendable.is_(False))
                .order_by(Chambre.position, Chambre.nom, Chambre.id)
            ).all()
        )
        chambres_ids = [ch.id for ch in chambres if ch.id is not None]
        types = list(session.exec(select(TypeChambre)).all())
        types_map = {t.id: t for t in types if t.id is not None}

        # Prix par défaut moyen pondéré par le nombre de chambres
        prix_defauts_ch = []
        for ch in chambres:
            tc = types_map.get(ch.type_chambre_id)
            if tc is not None and tc.prix_defaut and tc.prix_defaut > 0:
                prix_defauts_ch.append(round(float(tc.prix_defaut) * 100))
        prix_defaut_moyen = round(sum(prix_defauts_ch) / len(prix_defauts_ch)) if prix_defauts_ch else 0

        # Forecast 12 mois + OTB horizon
        debut_m0 = ref.replace(day=1)
        fin_12m = debut_m0
        for _ in range(12):
            fin_12m = mois_suivant(fin_12m)

        debut_horizon = ref
        fin_horizon = ref + timedelta(days=horizon)
        fin_calcul = max(fin_12m, fin_horizon)

        debut_m0_n1 = decaler_annee(debut_m0, -1)
        debut_n1 = decaler_annee(debut_horizon, -1)
        fin_n1 = decaler_annee(fin_calcul, -1)
        as_of = decaler_annee(ref, -1)

        otb_complet = _calculer_otb_par_jour(session, debut_m0, fin_calcul, chambres)
        stly_map, stly_depuis_snapshot = _stly_par_jour(session, debut_n1, fin_n1, as_of, chambres, tz)
        fn1_complet = _calculer_otb_par_jour(session, debut_m0_n1, fin_n1, chambres)

        # Synthèse sur l'horizon choisi
        nv_h = sum(otb_complet[debut_horizon + timedelta(days=i)]["vendables"] for i in range(horizon))
        bl_h = sum(otb_complet[debut_horizon + timedelta(days=i)]["bloquees"] for i in range(horizon))
        cf_h = sum(otb_complet[debut_horizon + timedelta(days=i)]["confirmees"] for i in range(horizon))
        op_h = sum(otb_complet[debut_horizon + timedelta(days=i)]["options"] for i in range(horizon))
        ca_h = sum(otb_complet[debut_horizon + timedelta(days=i)]["ca_conf"] for i in range(horizon))
        ca_op_h = sum(otb_complet[debut_horizon + timedelta(days=i)]["ca_opt"] for i in range(horizon))

        horizon_n1_jours = (decaler_annee(fin_horizon, -1) - debut_n1).days
        stly_n = 0
        stly_ca = 0
        fn1_n = 0
        fn1_ca = 0
        fn1_nv = 0
        for i in range(horizon_n1_jours):
            dn1 = debut_n1 + timedelta(days=i)
            sn, sca = stly_map.get(dn1, (0, 0))
            stly_n += sn
            stly_ca += sca
            fslot = fn1_complet.get(dn1)
            if fslot is not None:
                fn1_n += fslot["confirmees"]
                fn1_ca += fslot["ca_conf"]
                fn1_nv += fslot["vendables"]

        to_otb = round(cf_h / nv_h * 100, 1) if nv_h > 0 else 0.0
        to_stly = round(stly_n / fn1_nv * 100, 1) if fn1_nv > 0 else 0.0
        to_fn1 = round(fn1_n / fn1_nv * 100, 1) if fn1_nv > 0 else 0.0
        synthese = SyntheseOtb(
            horizon_jours=horizon,
            nuits_vendables=nv_h,
            nuits_bloquees=bl_h,
            nuits_confirmees=cf_h,
            nuits_options=op_h,
            reste_a_vendre=max(nv_h - cf_h, 0),
            taux_occupation=to_otb,
            adr_centimes=round(ca_h / cf_h) if cf_h > 0 else 0,
            revpar_centimes=round(ca_h / nv_h) if nv_h > 0 else 0,
            ca_hebergement_centimes=ca_h,
            ca_options_centimes=ca_op_h,
            stly_nuits=stly_n,
            stly_taux_occupation=to_stly,
            stly_ca_centimes=stly_ca,
            ecart_stly_pts=round(to_otb - to_stly, 1),
            ecart_stly_ca_centimes=ca_h - stly_ca,
            final_n1_nuits=fn1_n,
            final_n1_taux_occupation=to_fn1,
            final_n1_ca_centimes=fn1_ca,
            stly_depuis_snapshot=stly_depuis_snapshot,
        )

        # Budgets pour 12 prochains mois
        annees_fc = sorted({(debut_m0.year), (fin_12m - timedelta(days=1)).year})
        budgets = {
            (o.annee, o.mois): o.ca_hebergement_centimes
            for o in session.exec(select(ObjectifMensuel).where(ObjectifMensuel.annee.in_(annees_fc))).all()
        }
        forecast: list[LigneForecastMois] = []
        cur_m = debut_m0
        for _ in range(12):
            next_m = mois_suivant(cur_m)
            nv_m = cf_m = op_m = ca_m = ca_op_m = 0
            stly_n_m = stly_ca_m = fn1_n_m = fn1_ca_m = fn1_nv_m = 0
            d = cur_m
            while d < next_m:
                slot = otb_complet.get(d)
                if slot is not None:
                    nv_m += slot["vendables"]
                    cf_m += slot["confirmees"]
                    op_m += slot["options"]
                    ca_m += slot["ca_conf"]
                    ca_op_m += slot["ca_opt"]
                dn1 = decaler_annee(d, -1)
                sn, sca = stly_map.get(dn1, (0, 0))
                if d < ref:
                    # Jours déjà passés dans le mois en cours : déjà réalisés l'an dernier aussi
                    f0 = fn1_complet.get(dn1)
                    if f0 is not None:
                        sn, sca = f0["confirmees"], f0["ca_conf"]
                stly_n_m += sn
                stly_ca_m += sca
                fs = fn1_complet.get(dn1)
                if fs is not None:
                    fn1_n_m += fs["confirmees"]
                    fn1_ca_m += fs["ca_conf"]
                    fn1_nv_m += fs["vendables"]
                d += timedelta(days=1)
            pick_res_n = max(fn1_n_m - stly_n_m, 0)
            pick_res_ca = max(fn1_ca_m - stly_ca_m, 0)
            proj_n = min(cf_m + pick_res_n, nv_m) if nv_m > 0 else cf_m + pick_res_n
            proj_ca = ca_m + pick_res_ca
            forecast.append(
                LigneForecastMois(
                    annee=cur_m.year,
                    mois=cur_m.month,
                    libelle=f"{MOIS_LONGS[cur_m.month - 1]} {cur_m.year}",
                    nuits_vendables=nv_m,
                    nuits_confirmees=cf_m,
                    taux_occupation_otb=round(cf_m / nv_m * 100, 1) if nv_m > 0 else 0.0,
                    adr_otb_centimes=round(ca_m / cf_m) if cf_m > 0 else 0,
                    ca_otb_centimes=ca_m,
                    nuits_options=op_m,
                    ca_options_centimes=ca_op_m,
                    stly_taux_occupation=round(stly_n_m / fn1_nv_m * 100, 1) if fn1_nv_m > 0 else 0.0,
                    stly_ca_centimes=stly_ca_m,
                    final_n1_taux_occupation=round(fn1_n_m / fn1_nv_m * 100, 1) if fn1_nv_m > 0 else 0.0,
                    final_n1_ca_centimes=fn1_ca_m,
                    budget_ca_centimes=budgets.get((cur_m.year, cur_m.month), 0),
                    projection_nuits=proj_n,
                    projection_to=round(proj_n / nv_m * 100, 1) if nv_m > 0 else 0.0,
                    projection_ca_centimes=proj_ca,
                )
            )
            cur_m = next_m

        # Pick-up récent
        pickup, pickup_7j_par_date = _construire_pickup(session, ref, fenetre, tz)

        # Calendrier de tension jour par jour sur l'horizon
        evenements = evenements_visibles_en_session(session, debut_horizon, fin_horizon)
        bloquees_h = bloquees_par_jour(evenements, chambres_ids, debut_horizon, fin_horizon)
        sejours_h = session.exec(
            select(Sejour, Reservation)
            .join(Reservation, Reservation.id == Sejour.reservation_id)
            .options(selectinload(Sejour.chambre), selectinload(Reservation.client))
            .where(Reservation.statut.notin_(STATUTS_INACTIFS))
            .where(Sejour.date_debut < fin_horizon)
            .where(Sejour.date_fin > debut_horizon)
            .where(sejour_vendable())
        ).all()
        details_par_jour: dict[date, list[DetailReservationJour]] = defaultdict(list)
        occ_par_jour_ch: dict[date, set[int]] = defaultdict(set)
        for sejour, res in sejours_h:
            est_opt = res.statut == StatutReservation.option_devis
            noms_ch = noms_chambres_tries([sejour])
            client_nom = nom_client_reservation(res)
            canal = res.partenaire or "Non renseigné"
            statut_lib = _libelle_statut_court(res.statut)
            for jour_nuit, montant_nuit in montants_par_nuit_sejour(sejour, debut_horizon, fin_horizon):
                details_par_jour[jour_nuit].append(
                    DetailReservationJour(
                        reservation_id=res.id or 0,
                        reservation_uuid=res.uuid,
                        client=client_nom,
                        chambres=noms_ch,
                        statut_libelle=statut_lib,
                        canal=canal,
                        prix_nuit_centimes=montant_nuit,
                        est_option=est_opt,
                    )
                )
                if not est_opt:
                    occ_par_jour_ch[jour_nuit].add(sejour.chambre_id)

        chambres_par_type: dict[str, list[int]] = defaultdict(list)
        for ch in chambres:
            tc = types_map.get(ch.type_chambre_id)
            lib_t = tc.libelle if tc is not None else "Sans type"
            if ch.id is not None:
                chambres_par_type[lib_t].append(ch.id)

        tension: list[LigneTensionJour] = []
        for i in range(horizon):
            d = debut_horizon + timedelta(days=i)
            slot = otb_complet[d]
            ev_jour = tuple(
                EvenementTension(
                    note=ev.get("note") or "",
                    importance_libelle=LIBELLES_IMPORTANCE.get(
                        ImportanceEvenement(str(ev["importance"])), str(ev["importance"])
                    ),
                    couleur=COULEURS_IMPORTANCE_PAR_DEFAUT.get(str(ev["importance"]), "#e2e8f0"),
                    bloquant=bool(ev["bloquer_reservations"]),
                )
                for ev in evenements
                if ev["date_debut"] <= d <= ev["date_fin"]
            )
            adr_j = round(slot["ca_conf"] / slot["confirmees"]) if slot["confirmees"] > 0 else 0
            ecart_pd = (
                round((adr_j - prix_defaut_moyen) / prix_defaut_moyen * 100, 1)
                if prix_defaut_moyen > 0 and adr_j > 0
                else 0.0
            )
            bloq_d = bloquees_h[d]
            occ_d = occ_par_jour_ch[d]
            dispos_type = tuple(
                DispoTypeJour(
                    libelle=lib_t,
                    total=len(ids),
                    occupees=sum(1 for cid in ids if cid in occ_d),
                    bloquees=sum(1 for cid in ids if cid in bloq_d),
                    restantes=max(sum(1 for cid in ids if cid not in occ_d and cid not in bloq_d), 0),
                )
                for lib_t, ids in sorted(chambres_par_type.items())
            )
            tension.append(
                LigneTensionJour(
                    jour=d,
                    evenements=ev_jour,
                    nuits_bloquees=slot["bloquees"],
                    nuits_vendues=slot["confirmees"],
                    nuits_vendables=slot["vendables"],
                    reste_a_vendre=max(slot["vendables"] - slot["confirmees"], 0),
                    taux_occupation=round(slot["confirmees"] / slot["vendables"] * 100, 1)
                    if slot["vendables"] > 0
                    else 0.0,
                    adr_otb_centimes=adr_j,
                    prix_defaut_moyen_centimes=prix_defaut_moyen,
                    ecart_prix_defaut_pct=ecart_pd,
                    nuits_options=slot["options"],
                    pickup_7j_nuits=pickup_7j_par_date.get(d, 0),
                    reservations=tuple(details_par_jour[d]),
                    dispos_par_type=dispos_type,
                )
            )

        dernier_snap = session.exec(select(func.max(SnapshotOtb.date_snapshot))).one()
        nb_snaps = session.exec(select(func.count(func.distinct(SnapshotOtb.date_snapshot)))).one()

    return RapportPrevisions(
        aujourd_hui=ref,
        horizon_jours=horizon,
        fenetre_pickup_jours=fenetre,
        synthese=synthese,
        forecast_12_mois=tuple(forecast),
        tension=tuple(tension),
        pickup=pickup,
        dernier_snapshot=dernier_snap,
        nb_jours_snapshots=int(nb_snaps or 0),
    )
