"""Relevés sur une période pour l'analyse marketing : encaissements et petits-déjeuners servis."""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, date, datetime, time, timedelta

from sqlmodel import select

from ma_receptionniste.analyses.communs import cle_normalisee, en_local
from ma_receptionniste.db import get_session
from ma_receptionniste.facturation import fuseau_hotel
from ma_receptionniste.models import (
    STATUTS_INACTIFS,
    CategorieProduit,
    Consommation,
    ConsommationDate,
    ModeReglement,
    Produit,
    Reglement,
    Reservation,
)
from ma_receptionniste.modes_paiement import libelles_modes, modes_en_session

COUT_PETIT_DEJEUNER_CENTIMES = 550


def _bornes_utc(du: date, au: date, tz) -> tuple[datetime, datetime]:
    """Instants UTC couvrant les jours locaux ``[du, au]`` inclus."""
    debut = datetime.combine(du, time.min, tzinfo=tz).astimezone(UTC)
    fin = datetime.combine(au + timedelta(days=1), time.min, tzinfo=tz).astimezone(UTC)
    return debut, fin


def lister_encaissements(du: date, au: date, *, mode: str | None = None) -> dict:
    """Tous les règlements enregistrés entre ``du`` et ``au`` inclus (jour de l'hôtel), plus récents en dernier.

    Les montants négatifs (remboursements) sont inclus et viennent en déduction des totaux.
    """
    with get_session() as session:
        tz = fuseau_hotel(session)
        modes = modes_en_session(session)
        libelles = libelles_modes(modes)
        codes_ota = {m.code for m in modes if m.ota} | {ModeReglement.ota.value}
        borne_debut, borne_fin = _bornes_utc(du, au, tz)
        requete = (
            select(Reglement, Reservation.uuid, Reservation.rcode, Reservation.partenaire)
            .join(Reservation, Reservation.id == Reglement.reservation_id)
            .where(Reglement.date >= borne_debut)
            .where(Reglement.date < borne_fin)
            .order_by(Reglement.date, Reglement.id)
        )
        if mode is not None:
            requete = requete.where(Reglement.mode == mode)
        lignes = session.exec(requete).all()

    items: list[dict] = []
    par_mode: dict[str, dict] = {}
    for reglement, res_uuid, rcode, partenaire in lignes:
        libelle = libelles.get(reglement.mode, reglement.mode)
        ota = reglement.mode in codes_ota
        items.append(
            {
                "id": reglement.id,
                "date": reglement.date,
                "jour": en_local(reglement.date, tz).date(),
                "montant_centimes": reglement.montant_centimes,
                "mode": reglement.mode,
                "mode_libelle": libelle,
                "ota": ota,
                "facture": reglement.facture_id is not None,
                "reservation_uuid": res_uuid,
                "rcode": rcode,
                "partenaire": partenaire,
            }
        )
        entree = par_mode.setdefault(
            reglement.mode,
            {"mode": reglement.mode, "mode_libelle": libelle, "ota": ota, "nb": 0, "montant_centimes": 0},
        )
        entree["nb"] += 1
        entree["montant_centimes"] += reglement.montant_centimes

    return {
        "du": du,
        "au": au,
        "items": items,
        "total_centimes": sum(item["montant_centimes"] for item in items),
        "nb": len(items),
        "par_mode": sorted(par_mode.values(), key=lambda e: (-e["montant_centimes"], e["mode_libelle"].casefold())),
    }


def _est_petit_dejeuner(libelle: str, categories: dict[str, CategorieProduit]) -> bool:
    cle = cle_normalisee(libelle)
    categorie = categories.get(cle)
    if categorie is not None:
        return categorie is CategorieProduit.petit_dejeuner
    return "petit" in cle and "dejeuner" in cle


def compter_petits_dejeuners(
    du: date,
    au: date,
    *,
    cout_unitaire_centimes: int = COUT_PETIT_DEJEUNER_CENTIMES,
) -> dict:
    """Petits-déjeuners notés par jour sur ``[du, au]`` inclus, réservations annulées et no-show exclues.

    Un produit est un petit-déjeuner s'il est classé dans la catégorie « Petit-déjeuner » du catalogue,
    ou, à défaut de produit du même nom, si son libellé contient « petit-déjeuner ». Les lignes suivies par
    jour comptent leur quantité par jour à chaque date cochée ; les ventes ponctuelles comptent au jour de
    la vente. Le jour est celui inscrit sur la consommation (celui du service).
    """
    with get_session() as session:
        tz = fuseau_hotel(session)
        categories = {
            cle_normalisee(p.nom): CategorieProduit(str(p.categorie))
            for p in session.exec(select(Produit)).all()
            if p.categorie is not None
        }
        recurrentes = session.exec(
            select(ConsommationDate.date, Consommation.libelle, Consommation.quantite_par_jour)
            .join(Consommation, Consommation.id == ConsommationDate.consommation_id)
            .join(Reservation, Reservation.id == Consommation.reservation_id)
            .where(Reservation.statut.notin_(STATUTS_INACTIFS))
            .where(Consommation.quantite_par_jour.is_not(None))
            .where(ConsommationDate.date >= du)
            .where(ConsommationDate.date <= au)
        ).all()
        borne_debut, borne_fin = _bornes_utc(du, au, tz)
        ponctuelles = session.exec(
            select(Consommation.date, Consommation.libelle, Consommation.quantite)
            .join(Reservation, Reservation.id == Consommation.reservation_id)
            .where(Reservation.statut.notin_(STATUTS_INACTIFS))
            .where(Consommation.quantite_par_jour.is_(None))
            .where(Consommation.date >= borne_debut)
            .where(Consommation.date < borne_fin)
        ).all()

    par_jour: dict[date, int] = defaultdict(int)
    for jour, libelle, quantite in recurrentes:
        if quantite and quantite > 0 and _est_petit_dejeuner(libelle, categories):
            par_jour[jour] += int(quantite)
    for moment, libelle, quantite in ponctuelles:
        if quantite and quantite > 0 and _est_petit_dejeuner(libelle, categories):
            par_jour[en_local(moment, tz).date()] += int(quantite)

    jours = []
    courant = du
    while courant <= au:
        nombre = par_jour.get(courant, 0)
        jours.append({"jour": courant, "nombre": nombre, "cout_centimes": nombre * cout_unitaire_centimes})
        courant += timedelta(days=1)
    total = sum(j["nombre"] for j in jours)
    return {
        "du": du,
        "au": au,
        "cout_unitaire_centimes": cout_unitaire_centimes,
        "total": total,
        "cout_total_centimes": total * cout_unitaire_centimes,
        "par_jour": jours,
    }
