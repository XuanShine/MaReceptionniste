"""Helpers communs de calcul pour le package d'analyses hôtelières."""

from __future__ import annotations

import unicodedata
from collections import defaultdict
from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy.orm import selectinload
from sqlmodel import Session, select

from ma_receptionniste.facturation import nuits
from ma_receptionniste.models import (
    LIBELLES_CATEGORIE_PRODUIT,
    STATUTS_INACTIFS,
    CommissionCanal,
    Consommation,
    ConsommationDate,
    Facture,
    ModeCalculTaxeSejour,
    Reservation,
    Sejour,
    SejourTaxeSejour,
    TypeFacture,
)
from ma_receptionniste.vendabilite import consommation_vendable

__all__ = [
    "JOURS_COURTS",
    "LIBELLES_CATEGORIE_PRODUIT",
    "MOIS_COURTS",
    "MOIS_LONGS",
    "PERIODES_ANALYSE",
    "bloquees_par_jour",
    "bornes_periode",
    "bornes_utc_jours",
    "charger_commissions_map",
    "cle_normalisee",
    "consommations_ttc_periode",
    "decaler_annee",
    "en_local",
    "factures_actives_reservation",
    "libelle_plage",
    "mois_precedent",
    "mois_suivant",
    "montants_par_nuit_sejour",
    "montants_par_nuit_valeurs",
    "nom_client_reservation",
    "noms_chambres_tries",
    "periode_comparaison",
    "prorata_taxe_sejour",
    "taxe_sejour_periode",
]

JOURS_COURTS = ("Lun", "Mar", "Mer", "Jeu", "Ven", "Sam", "Dim")
MOIS_COURTS = ("Jan", "Fév", "Mar", "Avr", "Mai", "Juin", "Juil", "Août", "Sep", "Oct", "Nov", "Déc")
MOIS_LONGS = (
    "Janvier",
    "Février",
    "Mars",
    "Avril",
    "Mai",
    "Juin",
    "Juillet",
    "Août",
    "Septembre",
    "Octobre",
    "Novembre",
    "Décembre",
)

PERIODES_ANALYSE: dict[str, str] = {
    "mois_en_cours": "Mois en cours",
    "mois_precedent": "Mois précédent",
    "7_derniers_jours": "7 derniers jours",
    "30_derniers_jours": "30 derniers jours",
    "trimestre_en_cours": "Trimestre en cours",
    "annee_en_cours": "Année en cours",
    "annee_precedente": "Année précédente",
}


def cle_normalisee(texte: str | None) -> str:
    """Clé insensible à la casse, aux accents et aux espaces multiples."""
    propre = " ".join((texte or "").strip().split()).casefold()
    sans_accents = "".join(c for c in unicodedata.normalize("NFD", propre) if not unicodedata.combining(c))
    return sans_accents


def en_local(moment: datetime, tz) -> datetime:
    return (moment if moment.tzinfo else moment.replace(tzinfo=UTC)).astimezone(tz)


def bornes_utc_jours(debut: date, fin_exclue: date) -> tuple[datetime, datetime]:
    """Fenêtre SQL UTC élargie de +/- 1 jour avant filtrage exact en fuseau hôtel."""
    return (
        datetime.combine(debut - timedelta(days=1), time.min, tzinfo=UTC),
        datetime.combine(fin_exclue + timedelta(days=1), time.min, tzinfo=UTC),
    )


def decaler_annee(jour: date, delta_annees: int) -> date:
    """Décale une date d'un nombre entier d'années (29/02 -> 28/02)."""
    try:
        return jour.replace(year=jour.year + delta_annees)
    except ValueError:
        return jour.replace(year=jour.year + delta_annees, day=28)


def mois_suivant(premier: date) -> date:
    if premier.month == 12:
        return date(premier.year + 1, 1, 1)
    return date(premier.year, premier.month + 1, 1)


def mois_precedent(premier: date) -> date:
    if premier.month == 1:
        return date(premier.year - 1, 12, 1)
    return date(premier.year, premier.month - 1, 1)


def bornes_periode(cle: str, aujourd_hui: date) -> tuple[str, date, date]:
    """Retourne (cle_resolue, debut_inclus, fin_exclue)."""
    resolue = cle if cle in PERIODES_ANALYSE else "mois_en_cours"
    if resolue == "mois_en_cours":
        debut = aujourd_hui.replace(day=1)
        return resolue, debut, mois_suivant(debut)
    if resolue == "mois_precedent":
        fin = aujourd_hui.replace(day=1)
        return resolue, mois_precedent(fin), fin
    if resolue == "7_derniers_jours":
        return resolue, aujourd_hui - timedelta(days=6), aujourd_hui + timedelta(days=1)
    if resolue == "30_derniers_jours":
        return resolue, aujourd_hui - timedelta(days=29), aujourd_hui + timedelta(days=1)
    if resolue == "trimestre_en_cours":
        premier_mois = ((aujourd_hui.month - 1) // 3) * 3 + 1
        debut = date(aujourd_hui.year, premier_mois, 1)
        fin = date(aujourd_hui.year + 1, 1, 1) if premier_mois == 10 else date(aujourd_hui.year, premier_mois + 3, 1)
        return resolue, debut, fin
    if resolue == "annee_en_cours":
        return resolue, date(aujourd_hui.year, 1, 1), date(aujourd_hui.year + 1, 1, 1)
    return resolue, date(aujourd_hui.year - 1, 1, 1), date(aujourd_hui.year, 1, 1)


def periode_comparaison(debut: date, fin_exclue: date, mode: str) -> tuple[date, date]:
    """Retourne (debut_comp, fin_comp_exclue) pour 'n_moins_1' ou 'precedent'."""
    if mode == "precedent":
        nb_jours = (fin_exclue - debut).days
        return debut - timedelta(days=nb_jours), debut
    return decaler_annee(debut, -1), decaler_annee(fin_exclue, -1)


def libelle_plage(debut: date, fin_incluse: date) -> str:
    if debut.day == 1 and mois_suivant(debut) - timedelta(days=1) == fin_incluse:
        return f"{MOIS_LONGS[debut.month - 1]} {debut.year}"
    if debut == date(debut.year, 1, 1) and fin_incluse == date(debut.year, 12, 31):
        return f"Année {debut.year}"
    if debut == fin_incluse:
        return debut.strftime("%d/%m/%Y")
    return f"Du {debut:%d/%m/%Y} au {fin_incluse:%d/%m/%Y}"


def nom_client_reservation(reservation: Reservation) -> str:
    return (
        (reservation.nom_occupant or "").strip()
        or (reservation.client.nom.strip() if reservation.client and reservation.client.nom else "")
        or "Sans nom"
    )


def noms_chambres_tries(sejours: list[Sejour]) -> str:
    if not sejours:
        return "—"
    tries = sorted(
        sejours,
        key=lambda s: (
            s.chambre.position if s.chambre is not None else 0,
            s.chambre.nom if s.chambre is not None else "",
            s.id or 0,
        ),
    )
    noms = list(dict.fromkeys(s.chambre.nom for s in tries if s.chambre is not None and s.chambre.nom))
    return ", ".join(noms) if noms else "—"


def montants_par_nuit_valeurs(
    date_debut: date,
    date_fin: date,
    prix_nuit_centimes: int,
    montant_total_centimes: int | None,
    debut: date,
    fin_exclue: date,
) -> list[tuple[date, int]]:
    """Répartit exactement le montant hébergement d'un séjour sur les nuits de [debut, fin_exclue)."""
    n_total = nuits(date_debut, date_fin)
    if n_total <= 0:
        return []
    chevauche_debut = max(date_debut, debut)
    chevauche_fin = min(date_fin, fin_exclue)
    if chevauche_debut >= chevauche_fin:
        return []
    if montant_total_centimes is None:
        return [
            (chevauche_debut + timedelta(days=i), prix_nuit_centimes)
            for i in range((chevauche_fin - chevauche_debut).days)
        ]
    base, reste = divmod(montant_total_centimes, n_total)
    resultat: list[tuple[date, int]] = []
    for idx in range(n_total):
        jour = date_debut + timedelta(days=idx)
        if chevauche_debut <= jour < chevauche_fin:
            resultat.append((jour, base + (1 if idx < reste else 0)))
    return resultat


def montants_par_nuit_sejour(sejour: Sejour, debut: date, fin_exclue: date) -> list[tuple[date, int]]:
    """Répartit exactement le montant hébergement du séjour sur les nuits de [debut, fin_exclue)."""
    return montants_par_nuit_valeurs(
        sejour.date_debut,
        sejour.date_fin,
        sejour.prix_nuit_centimes,
        sejour.montant_total_centimes,
        debut,
        fin_exclue,
    )


def bloquees_par_jour(
    evenements: list[dict],
    chambres_ids: list[int],
    debut: date,
    fin_exclue: date,
) -> dict[date, set[int]]:
    toutes = set(chambres_ids)
    par_date: dict[date, set[int]] = defaultdict(set)
    for ev in evenements:
        if not ev["bloquer_reservations"]:
            continue
        cibles = toutes if ev["toutes_chambres"] else {cid for cid in ev["chambres_ids"] if cid in toutes}
        if not cibles:
            continue
        for jour_ev in ev["jours"]:
            if debut <= jour_ev < fin_exclue:
                par_date[jour_ev].update(cibles)
    return par_date


def factures_actives_reservation(factures: list[Facture]) -> list[Facture]:
    """Factures nettes non remplacées et non annulées par un avoir."""
    if not factures:
        return []
    remplacees_ids = {f.remplace_id for f in factures if f.remplace_id is not None}
    non_remplacees = [f for f in factures if f.id not in remplacees_ids]
    annulees_ids = {
        f.annule_facture_id
        for f in non_remplacees
        if TypeFacture(str(f.type_facture)) is TypeFacture.avoir and f.annule_facture_id is not None
    }
    ids_factures_presentes = {f.id for f in non_remplacees if TypeFacture(str(f.type_facture)) is TypeFacture.facture}
    return [
        f
        for f in non_remplacees
        if (TypeFacture(str(f.type_facture)) is TypeFacture.facture and f.id not in annulees_ids)
        or (
            TypeFacture(str(f.type_facture)) is TypeFacture.avoir
            and (f.annule_facture_id is None or f.annule_facture_id not in ids_factures_presentes)
        )
    ]


def prorata_taxe_sejour(montant: int, n_periode: int, n_total: int) -> int:
    if n_total <= 0 or n_periode <= 0:
        return 0
    if n_periode >= n_total:
        return montant
    return round(montant * n_periode / n_total)


def taxe_sejour_periode(sejour: Sejour, debut: date, fin_exclue: date, n_periode: int, n_total: int) -> int:
    if not sejour.taxes_sejour or n_total <= 0 or n_periode <= 0:
        return 0
    total = 0
    for ligne in sejour.taxes_sejour:
        mode = (
            ligne.mode_calcul
            if isinstance(ligne.mode_calcul, ModeCalculTaxeSejour)
            else ModeCalculTaxeSejour(str(ligne.mode_calcul))
        )
        if mode is ModeCalculTaxeSejour.forfait_sejour:
            total += prorata_taxe_sejour(ligne.quantite * ligne.prix_unitaire_centimes, n_periode, n_total)
        else:
            dates_ligne = [d.date for d in ligne.dates] if ligne.dates else []
            nb_nuits_periode = (
                sum(1 for jour in dates_ligne if debut <= jour < fin_exclue) if dates_ligne else n_periode
            )
            total += ligne.quantite_par_nuit * nb_nuits_periode * ligne.prix_unitaire_centimes
    return total


def consommations_ttc_periode(session: Session, debut: date, fin_exclue: date, tz) -> tuple[int, dict[date, int]]:
    """Retourne (total_ttc_centimes, ca_conso_par_jour) pour [debut, fin_exclue)."""
    par_jour: dict[date, int] = defaultdict(int)
    lignes_recurrentes = session.exec(
        select(ConsommationDate.date, Consommation.quantite_par_jour, Consommation.prix_unitaire_centimes)
        .join(Consommation, ConsommationDate.consommation_id == Consommation.id)
        .join(Reservation, Reservation.id == Consommation.reservation_id)
        .where(Reservation.statut.notin_(STATUTS_INACTIFS))
        .where(Consommation.quantite_par_jour.is_not(None))
        .where(ConsommationDate.date >= debut)
        .where(ConsommationDate.date < fin_exclue)
        .where(consommation_vendable())
    ).all()
    total = 0
    for jour, qte, pu in lignes_recurrentes:
        if qte is None:
            continue
        montant = int(qte) * int(pu)
        par_jour[jour] += montant
        total += montant

    borne_debut, borne_fin = bornes_utc_jours(debut, fin_exclue)
    ponctuelles = session.exec(
        select(Consommation.date, Consommation.quantite, Consommation.prix_unitaire_centimes)
        .join(Reservation, Reservation.id == Consommation.reservation_id)
        .where(Reservation.statut.notin_(STATUTS_INACTIFS))
        .where(Consommation.quantite_par_jour.is_(None))
        .where(Consommation.date >= borne_debut)
        .where(Consommation.date < borne_fin)
        .where(consommation_vendable())
    ).all()
    for date_conso, qte, pu in ponctuelles:
        jour = en_local(date_conso, tz).date()
        if debut <= jour < fin_exclue:
            montant = int(qte) * int(pu)
            par_jour[jour] += montant
            total += montant
    return total, par_jour


def charger_commissions_map(session: Session) -> dict[str, int]:
    """Retourne {cle_normalisee(partenaire): taux_pour_mille}."""
    lignes = session.exec(select(CommissionCanal)).all()
    return {ligne.cle_partenaire: int(ligne.taux_pour_mille) for ligne in lignes}


def charger_sejours_periode(session: Session, debut: date, fin_exclue: date) -> list[tuple[Sejour, Reservation]]:
    return list(
        session.exec(
            select(Sejour, Reservation)
            .join(Reservation, Reservation.id == Sejour.reservation_id)
            .options(
                selectinload(Sejour.taxes_sejour).selectinload(SejourTaxeSejour.dates),
                selectinload(Sejour.chambre),
                selectinload(Sejour.etiquettes),
                selectinload(Reservation.client),
            )
            .where(Reservation.statut.notin_(STATUTS_INACTIFS))
            .where(Sejour.date_debut < fin_exclue)
            .where(Sejour.date_fin > debut)
        ).all()
    )
