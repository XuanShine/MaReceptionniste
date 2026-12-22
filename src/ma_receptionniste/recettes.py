"""Calcul dynamique du rapport des recettes et des restes à encaisser."""

from __future__ import annotations

import calendar
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime

import sqlalchemy as sa
from sqlalchemy.orm import selectinload
from sqlmodel import Session, func, select

from ma_receptionniste.analyses.communs import cle_normalisee
from ma_receptionniste.consultations import STATUT_SEJOUR
from ma_receptionniste.db import get_session
from ma_receptionniste.facturation import (
    IdentiteFacturation,
    _identite_de_session,
    fuseau_hotel,
    heure_hotel,
    ht_depuis_ttc,
    libelle_taux,
    montant_consommation,
    montant_sejour,
    nuits,
)
from ma_receptionniste.models import (
    CategorieComptable,
    CategorieLigne,
    Chambre,
    Consommation,
    Facture,
    Hotel,
    Produit,
    Reglement,
    Reservation,
    Sejour,
    SejourTaxeSejour,
    StatutCollecteTaxe,
    StatutReservation,
    TypeFacture,
)
from ma_receptionniste.modes_paiement import libelles_modes, modes_en_session
from ma_receptionniste.tenant import exiger_hotel_id

MOIS_FR: tuple[str, ...] = (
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

STATUTS_RECETTES: tuple[StatutReservation, ...] = (
    StatutReservation.en_cours,
    StatutReservation.parti,
    StatutReservation.annulee,
    StatutReservation.no_show,
)

_ORDRE_STATUTS_RESTES: tuple[tuple[StatutReservation, str], ...] = (
    (StatutReservation.en_cours, "En cours"),
    (StatutReservation.parti, "Parti"),
    (StatutReservation.annulee, "Annulée avec facture"),
    (StatutReservation.no_show, "No-show avec facture"),
)

_CLE_HEBERGEMENT = "__hebergement__"
_LIBELLE_HEBERGEMENT = "Hébergement"
_LIBELLE_SANS_CATEGORIE = "Sans catégorie"
_COLLECTEUR_ETABLISSEMENT = ("etablissement", "Établissement")
_COLLECTEUR_PLATEFORMES = ("plateformes", "Plateformes de réservation")


def _dernier_jour_mois(annee: int, mois: int) -> date:
    return date(annee, mois, calendar.monthrange(annee, mois)[1])


def periode_mois_precedent(aujourd_hui: date) -> tuple[date, date]:
    """Retourne ``(premier_jour, dernier_jour_inclus)`` du mois précédent."""
    if aujourd_hui.month == 1:
        annee, mois = aujourd_hui.year - 1, 12
    else:
        annee, mois = aujourd_hui.year, aujourd_hui.month - 1
    return date(annee, mois, 1), _dernier_jour_mois(annee, mois)


def periode_mois_courant(aujourd_hui: date) -> tuple[date, date]:
    return date(aujourd_hui.year, aujourd_hui.month, 1), _dernier_jour_mois(aujourd_hui.year, aujourd_hui.month)


def periode_annee_courante(aujourd_hui: date) -> tuple[date, date]:
    return date(aujourd_hui.year, 1, 1), date(aujourd_hui.year, 12, 31)


def periode_annee_precedente(aujourd_hui: date) -> tuple[date, date]:
    annee = aujourd_hui.year - 1
    return date(annee, 1, 1), date(annee, 12, 31)


def decaler_mois(debut: date, delta_mois: int) -> tuple[date, date]:
    """Retourne le mois entier décalé de ``delta_mois`` par rapport au mois de ``debut``."""
    index = (debut.year * 12 + (debut.month - 1)) + delta_mois
    annee, mois_zero = divmod(index, 12)
    mois = mois_zero + 1
    return date(annee, mois, 1), _dernier_jour_mois(annee, mois)


def libelle_periode(debut: date, fin: date) -> str:
    if debut.day == 1 and fin == _dernier_jour_mois(debut.year, debut.month) and debut.year == fin.year:
        if debut.month == fin.month:
            return f"{MOIS_FR[debut.month - 1]} {debut.year}"
    if debut == date(debut.year, 1, 1) and fin == date(debut.year, 12, 31):
        return f"Année {debut.year}"
    if debut == fin:
        return f"{debut:%d/%m/%Y}"
    return f"Du {debut:%d/%m/%Y} au {fin:%d/%m/%Y}"


def slug_periode(debut: date, fin: date) -> str:
    if debut.day == 1 and fin == _dernier_jour_mois(debut.year, debut.month) and debut.year == fin.year:
        if debut.month == fin.month:
            return f"{debut.year}-{debut.month:02d}"
    if debut == date(debut.year, 1, 1) and fin == date(debut.year, 12, 31):
        return f"{debut.year}"
    return f"{debut.isoformat()}-au-{fin.isoformat()}"


def mention_generation(genere_le: datetime) -> str:
    return f"Rapport généré le {genere_le:%d/%m/%Y} à {genere_le:%H}h{genere_le:%M}"


@dataclass(frozen=True)
class DetailReservationRecette:
    reservation_id: int
    reservation_uuid: str
    client: str
    chambres: str
    statut: StatutReservation
    statut_libelle: str
    date_arrivee: date
    date_depart: date
    nuits: int
    hebergement_ttc_centimes: int
    consommations_ttc_centimes: int
    total_ht_centimes: int
    total_tva_centimes: int
    total_ttc_centimes: int
    taxe_etablissement_centimes: int
    taxe_plateformes_centimes: int
    total_du_centimes: int
    total_regle_centimes: int
    reste_centimes: int


@dataclass(frozen=True)
class DetailPrestationReservation:
    reservation_id: int
    reservation_uuid: str
    client: str
    chambres: str
    statut_libelle: str
    date_arrivee: date
    date_depart: date
    prestation_cle: str
    prestation_libelle: str
    quantite: int
    taux_tva_pour_mille: int
    ht_centimes: int
    tva_centimes: int
    ttc_centimes: int


@dataclass(frozen=True)
class LignePrestationRecette:
    cle: str
    libelle: str
    quantite: int
    ht_centimes: int
    tva_centimes: int
    ttc_centimes: int
    details: tuple[DetailPrestationReservation, ...]


@dataclass(frozen=True)
class DetailTvaReservation:
    reservation_id: int
    reservation_uuid: str
    client: str
    chambres: str
    statut_libelle: str
    date_arrivee: date
    date_depart: date
    taux_tva_pour_mille: int
    base_ht_centimes: int
    montant_tva_centimes: int
    montant_ttc_centimes: int


@dataclass(frozen=True)
class LigneTvaRecette:
    taux_tva_pour_mille: int
    libelle_taux: str
    base_ht_centimes: int
    montant_tva_centimes: int
    montant_ttc_centimes: int
    details: tuple[DetailTvaReservation, ...]


@dataclass(frozen=True)
class DetailTaxeSejourReservation:
    reservation_id: int
    reservation_uuid: str
    client: str
    chambres: str
    statut_libelle: str
    date_arrivee: date
    date_depart: date
    collecteur_cle: str
    collecteur_libelle: str
    quantite: int
    montant_centimes: int


@dataclass(frozen=True)
class LigneTaxeSejourRecette:
    cle: str
    libelle: str
    quantite: int
    montant_centimes: int
    details: tuple[DetailTaxeSejourReservation, ...]


@dataclass(frozen=True)
class DetailReglementRecette:
    reglement_id: int
    reservation_id: int
    reservation_uuid: str
    client: str
    chambres: str
    statut_libelle: str
    date_arrivee: date
    date_reglement: date
    mode_code: str
    mode_libelle: str
    nature_libelle: str
    montant_centimes: int


@dataclass(frozen=True)
class LigneReglementMode:
    code: str
    libelle: str
    nombre: int
    montant_centimes: int
    details: tuple[DetailReglementRecette, ...]


@dataclass(frozen=True)
class DetailResteAEncaisser:
    reservation_id: int
    reservation_uuid: str
    client: str
    chambres: str
    statut_cle: str
    statut_libelle: str
    date_arrivee: date
    date_depart: date
    montant_du_centimes: int
    montant_regle_centimes: int
    reste_centimes: int


@dataclass(frozen=True)
class LigneResteStatut:
    cle: str
    libelle: str
    montant_centimes: int
    details: tuple[DetailResteAEncaisser, ...]


@dataclass(frozen=True)
class RapportRecettes:
    date_debut: date
    date_fin: date
    libelle_periode: str
    slug_periode: str
    genere_le: datetime
    mention_generation: str
    hotel_nom: str
    identite: IdentiteFacturation
    # Section A — Synthèse générale
    recettes_ht_centimes: int
    recettes_tva_centimes: int
    recettes_ttc_centimes: int
    taxe_sejour_centimes: int
    taxe_sejour_etablissement_centimes: int
    taxe_sejour_plateformes_centimes: int
    nb_reservations: int
    reservations: tuple[DetailReservationRecette, ...]
    # Section B — Détail des recettes
    prestations: tuple[LignePrestationRecette, ...]
    total_prestations_ht_centimes: int
    total_prestations_tva_centimes: int
    total_prestations_ttc_centimes: int
    # Section C — Ventilation de la TVA
    ventilations_tva: tuple[LigneTvaRecette, ...]
    total_tva_base_ht_centimes: int
    total_tva_montant_centimes: int
    total_tva_ttc_centimes: int
    # Section D — Taxe de séjour
    taxes_sejour: tuple[LigneTaxeSejourRecette, ...]
    total_taxe_sejour_centimes: int
    # Section E — Règlements par mode de paiement
    reglements_par_mode: tuple[LigneReglementMode, ...]
    total_reglements_nombre: int
    total_reglements_centimes: int
    tous_reglements: tuple[DetailReglementRecette, ...]
    # Section F — Restes à encaisser
    restes_par_statut: tuple[LigneResteStatut, ...]
    total_reste_periode_centimes: int
    details_reste_periode: tuple[DetailResteAEncaisser, ...]
    debut_cumul_annuel: date
    total_reste_cumul_annuel_centimes: int
    details_reste_cumul_annuel: tuple[DetailResteAEncaisser, ...]
    total_impayes_anterieurs_centimes: int
    details_impayes_anterieurs: tuple[DetailResteAEncaisser, ...]


def _categories_par_produit(session: Session) -> dict[str, CategorieComptable]:
    """Catégorie de chaque produit, par nom : une vente copie le nom du produit sans garder de lien."""
    lignes = session.exec(
        select(Produit.nom, CategorieComptable).join(
            CategorieComptable, CategorieComptable.id == Produit.categorie_comptable_id
        )
    ).all()
    return {cle_normalisee(nom): categorie for nom, categorie in lignes}


def _cle_et_libelle_categorie(categorie: CategorieComptable | None, taux: int) -> tuple[str, str]:
    """Une ligne de recettes ne mélange jamais deux taux, même si la vente a gardé un ancien taux."""
    if categorie is None:
        return f"categorie:aucune:{taux}", f"{_LIBELLE_SANS_CATEGORIE} (TVA {libelle_taux(taux)})"
    if categorie.taux_tva_pour_mille != taux:
        return f"categorie:{categorie.id}:{taux}", f"{categorie.nom} (TVA {libelle_taux(taux)})"
    return f"categorie:{categorie.id}:{taux}", categorie.nom


def _nom_client(reservation: Reservation) -> str:
    return (
        (reservation.nom_occupant or "").strip()
        or (reservation.client.nom.strip() if reservation.client and reservation.client.nom else "")
        or "Sans nom"
    )


def _chambres_reservation(sejours: list[Sejour]) -> str:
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


def _en_local(moment: datetime, tz) -> datetime:
    from datetime import UTC

    return (moment if moment.tzinfo else moment.replace(tzinfo=UTC)).astimezone(tz)


def _factures_actives_reservation(factures: list[Facture]) -> list[Facture]:
    """Retourne les factures nettes non remplacées et non annulées par un avoir."""
    if not factures:
        return []
    remplacees_ids = {f.remplace_id for f in factures if f.remplace_id is not None}
    non_remplacees = [f for f in factures if f.id not in remplacees_ids]
    annulees_ids = {
        f.annule_facture_id
        for f in non_remplacees
        if TypeFacture(str(f.type_facture)) is TypeFacture.avoir and f.annule_facture_id is not None
    }
    ids_factures_presentes = {
        f.id for f in non_remplacees if TypeFacture(str(f.type_facture)) is TypeFacture.facture
    }
    return [
        f
        for f in non_remplacees
        if (TypeFacture(str(f.type_facture)) is TypeFacture.facture and f.id not in annulees_ids)
        or (
            TypeFacture(str(f.type_facture)) is TypeFacture.avoir
            and (f.annule_facture_id is None or f.annule_facture_id not in ids_factures_presentes)
        )
    ]


def _cte_factures_actives():
    cte_remplacees = (
        select(Facture.remplace_id.label("facture_id"))
        .where(Facture.remplace_id.is_not(None))
        .distinct()
        .cte("cte_remplacees")
    )
    cte_factures_non_remplacees = (
        select(Facture.id.label("facture_id"))
        .where(Facture.type_facture == TypeFacture.facture.value)
        .where(~Facture.id.in_(select(cte_remplacees.c.facture_id)))
        .cte("cte_factures_non_remplacees")
    )
    cte_annulees = (
        select(Facture.annule_facture_id.label("facture_id"))
        .where(Facture.type_facture == TypeFacture.avoir.value)
        .where(Facture.annule_facture_id.is_not(None))
        .where(~Facture.id.in_(select(cte_remplacees.c.facture_id)))
        .distinct()
        .cte("cte_annulees")
    )
    condition_active = sa.and_(
        ~Facture.id.in_(select(cte_remplacees.c.facture_id)),
        sa.or_(
            sa.and_(
                Facture.type_facture == TypeFacture.facture.value,
                ~Facture.id.in_(select(cte_annulees.c.facture_id)),
            ),
            sa.and_(
                Facture.type_facture == TypeFacture.avoir.value,
                sa.or_(
                    Facture.annule_facture_id.is_(None),
                    ~Facture.annule_facture_id.in_(select(cte_factures_non_remplacees.c.facture_id)),
                ),
            ),
        ),
    )
    return (
        select(
            Facture.reservation_id.label("reservation_id"),
            func.count(Facture.id).label("nb_factures_actives"),
            func.coalesce(func.sum(sa.cast(Facture.total_a_payer_centimes, sa.BigInteger)), 0).label(
                "total_facture_net"
            ),
            func.min(func.coalesce(Facture.date_prestation, Facture.date_emission)).label("date_fact_fallback"),
        )
        .where(condition_active)
        .group_by(Facture.reservation_id)
        .cte("cte_fact")
    )


def _ids_reservations_periode(session: Session, date_debut: date, date_fin: date) -> list[int]:
    cte_sej = (
        select(
            Sejour.reservation_id.label("reservation_id"),
            func.min(Sejour.date_debut).label("date_arrivee"),
        )
        .group_by(Sejour.reservation_id)
        .cte("cte_sej_periode")
    )
    cte_fact = _cte_factures_actives()
    date_arr_eff = sa.case(
        (
            Reservation.statut.in_([StatutReservation.en_cours.value, StatutReservation.parti.value]),
            cte_sej.c.date_arrivee,
        ),
        else_=func.coalesce(cte_sej.c.date_arrivee, cte_fact.c.date_fact_fallback),
    )
    eligibles = [
        Reservation.statut.in_([StatutReservation.en_cours.value, StatutReservation.parti.value]),
        sa.and_(
            Reservation.statut.in_([StatutReservation.annulee.value, StatutReservation.no_show.value]),
            func.coalesce(cte_fact.c.nb_factures_actives, 0) > 0,
        ),
    ]
    requete = (
        select(Reservation.id)
        .outerjoin(cte_sej, cte_sej.c.reservation_id == Reservation.id)
        .outerjoin(cte_fact, cte_fact.c.reservation_id == Reservation.id)
        .where(sa.or_(*eligibles))
        .where(date_arr_eff.is_not(None))
        .where(date_arr_eff >= date_debut)
        .where(date_arr_eff <= date_fin)
    )
    return [int(res_id) for res_id in session.exec(requete).all() if res_id is not None]


def _chambres_par_reservation(session: Session, reservation_ids: list[int]) -> dict[int, str]:
    if not reservation_ids:
        return {}
    lignes = session.exec(
        select(Sejour.reservation_id, Chambre.nom, Chambre.position, Sejour.id)
        .join(Chambre, Chambre.id == Sejour.chambre_id)
        .where(Sejour.reservation_id.in_(reservation_ids))
        .order_by(Sejour.reservation_id, Chambre.position, Chambre.nom, Sejour.id)
    ).all()
    par_res: dict[int, list[str]] = defaultdict(list)
    for res_id, chambre_nom, _, _ in lignes:
        if chambre_nom and chambre_nom not in par_res[res_id]:
            par_res[res_id].append(chambre_nom)
    return {res_id: ", ".join(noms) for res_id, noms in par_res.items()}


def _charger_impayes_anterieurs_a_periode(
    session: Session,
    date_debut: date,
    debut_cumul: date,
) -> tuple[list[DetailResteAEncaisser], list[DetailResteAEncaisser]]:
    cte_sej = (
        select(
            Sejour.reservation_id.label("reservation_id"),
            func.min(Sejour.date_debut).label("date_arrivee"),
            func.max(Sejour.date_fin).label("date_depart"),
            func.coalesce(
                func.sum(
                    func.coalesce(
                        Sejour.montant_total_centimes,
                        sa.cast(Sejour.prix_nuit_centimes, sa.BigInteger)
                        * func.greatest(Sejour.date_fin - Sejour.date_debut, 0),
                    )
                ),
                0,
            ).label("heb"),
        )
        .group_by(Sejour.reservation_id)
        .cte("cte_sej_impayes")
    )
    cte_taxe = (
        select(
            Sejour.reservation_id.label("reservation_id"),
            func.coalesce(
                func.sum(
                    sa.case(
                        (
                            SejourTaxeSejour.statut_collecte == StatutCollecteTaxe.a_collecter.value,
                            sa.cast(SejourTaxeSejour.quantite, sa.BigInteger)
                            * SejourTaxeSejour.prix_unitaire_centimes,
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("taxe"),
        )
        .select_from(Sejour)
        .join(SejourTaxeSejour, SejourTaxeSejour.sejour_id == Sejour.id)
        .group_by(Sejour.reservation_id)
        .cte("cte_taxe_impayes")
    )
    cte_conso = (
        select(
            Consommation.reservation_id.label("reservation_id"),
            func.coalesce(
                func.sum(
                    sa.case(
                        (
                            sa.and_(
                                Consommation.quantite == 0,
                                Consommation.quantite_par_jour.is_not(None),
                            ),
                            0,
                        ),
                        else_=sa.cast(Consommation.quantite, sa.BigInteger)
                        * Consommation.prix_unitaire_centimes,
                    )
                ),
                0,
            ).label("conso"),
        )
        .group_by(Consommation.reservation_id)
        .cte("cte_conso_impayes")
    )
    cte_regl = (
        select(
            Reglement.reservation_id.label("reservation_id"),
            func.coalesce(func.sum(sa.cast(Reglement.montant_centimes, sa.BigInteger)), 0).label("regl"),
        )
        .group_by(Reglement.reservation_id)
        .cte("cte_regl_impayes")
    )
    cte_fact = _cte_factures_actives()

    est_sejour_actif = Reservation.statut.in_([StatutReservation.en_cours.value, StatutReservation.parti.value])
    est_annul_facturee = sa.and_(
        Reservation.statut.in_([StatutReservation.annulee.value, StatutReservation.no_show.value]),
        func.coalesce(cte_fact.c.nb_factures_actives, 0) > 0,
    )
    date_arr_eff = sa.case(
        (est_sejour_actif, cte_sej.c.date_arrivee),
        else_=func.coalesce(cte_sej.c.date_arrivee, cte_fact.c.date_fact_fallback),
    )
    date_dep_eff = func.coalesce(cte_sej.c.date_depart, date_arr_eff)
    total_du_expr = sa.case(
        (
            est_sejour_actif,
            func.coalesce(cte_sej.c.heb, 0)
            + func.coalesce(cte_taxe.c.taxe, 0)
            + func.coalesce(cte_conso.c.conso, 0),
        ),
        else_=func.coalesce(cte_fact.c.total_facture_net, 0),
    )
    total_regle_expr = func.coalesce(cte_regl.c.regl, 0)
    reste_expr = total_du_expr - total_regle_expr

    from ma_receptionniste.models import Client

    requete = (
        select(
            Reservation.id,
            Reservation.uuid,
            Reservation.statut,
            Reservation.nom_occupant,
            Client.nom,
            date_arr_eff.label("date_arrivee"),
            date_dep_eff.label("date_depart"),
            total_du_expr.label("total_du"),
            total_regle_expr.label("total_regle"),
            reste_expr.label("reste"),
        )
        .outerjoin(Client, Client.id == Reservation.client_id)
        .outerjoin(cte_sej, cte_sej.c.reservation_id == Reservation.id)
        .outerjoin(cte_taxe, cte_taxe.c.reservation_id == Reservation.id)
        .outerjoin(cte_conso, cte_conso.c.reservation_id == Reservation.id)
        .outerjoin(cte_regl, cte_regl.c.reservation_id == Reservation.id)
        .outerjoin(cte_fact, cte_fact.c.reservation_id == Reservation.id)
        .where(sa.or_(est_sejour_actif, est_annul_facturee))
        .where(date_arr_eff.is_not(None))
        .where(date_arr_eff < date_debut)
        .where(reste_expr > 0)
    )
    lignes = session.exec(requete).all()
    if not lignes:
        return [], []

    chambres_map = _chambres_par_reservation(session, [int(ligne[0]) for ligne in lignes])
    cumul_avant_periode: list[DetailResteAEncaisser] = []
    anterieurs: list[DetailResteAEncaisser] = []
    for res_id, res_uuid, statut_brut, nom_occupant, nom_client, d_arr, d_dep, total_du, total_regle, reste in lignes:
        statut = StatutReservation(str(statut_brut))
        client = (nom_occupant or "").strip() or (nom_client or "").strip() or "Sans nom"
        detail = DetailResteAEncaisser(
            reservation_id=int(res_id),
            reservation_uuid=str(res_uuid),
            client=client,
            chambres=chambres_map.get(int(res_id), "—"),
            statut_cle=statut.value,
            statut_libelle=STATUT_SEJOUR[statut].libelle,
            date_arrivee=d_arr,
            date_depart=d_dep or d_arr,
            montant_du_centimes=int(total_du),
            montant_regle_centimes=int(total_regle),
            reste_centimes=int(reste),
        )
        if d_arr >= debut_cumul:
            cumul_avant_periode.append(detail)
        else:
            anterieurs.append(detail)

    return cumul_avant_periode, anterieurs


def charger_rapport_recettes(
    date_debut: date | None = None,
    date_fin: date | None = None,
    *,
    aujourd_hui: date | None = None,
    maintenant: datetime | None = None,
) -> RapportRecettes:
    """Calcule dynamiquement le rapport des recettes sur ``[date_debut, date_fin]``."""
    with get_session() as session:
        hid = session.info.get("hotel_id") or exiger_hotel_id()
        tz = fuseau_hotel(session)
        genere_le = maintenant if maintenant is not None else heure_hotel(session)
        ref_auj = aujourd_hui if aujourd_hui is not None else genere_le.date()

        if date_debut is None and date_fin is None:
            date_debut, date_fin = periode_mois_precedent(ref_auj)
        elif date_debut is None or date_fin is None:
            raise ValueError("Indiquez les dates de début et de fin.")
        if type(date_debut) is not date or type(date_fin) is not date:
            raise ValueError("Les dates de la période ne sont pas valides.")
        if date_debut > date_fin:
            raise ValueError("La date de début doit être antérieure ou égale à la date de fin.")

        debut_cumul = date(date_fin.year if date_debut.year == date_fin.year else date_debut.year, 1, 1)

        hotel = session.get(Hotel, hid)
        hotel_nom = hotel.nom if hotel is not None else ""
        identite = _identite_de_session(session)
        taux_hebergement = identite.taux_hebergement_pour_mille
        categories = _categories_par_produit(session)
        libelles_mode = libelles_modes(modes_en_session(session))

        ids_periode = _ids_reservations_periode(session, date_debut, date_fin)
        reservations_orm: list[Reservation] = []
        if ids_periode:
            reservations_orm = list(
                session.exec(
                    select(Reservation)
                    .where(Reservation.id.in_(ids_periode))
                    .options(
                        selectinload(Reservation.client),
                        selectinload(Reservation.sejours).selectinload(Sejour.chambre),
                        selectinload(Reservation.sejours).selectinload(Sejour.taxes_sejour),
                        selectinload(Reservation.consommations),
                        selectinload(Reservation.reglements),
                        selectinload(Reservation.factures).selectinload(Facture.lignes),
                    )
                ).all()
            )

        cumul_avant_periode, details_impayes_anterieurs = _charger_impayes_anterieurs_a_periode(
            session, date_debut, debut_cumul
        )

    prestations_agg: dict[str, dict] = {}
    prestations_res_agg: dict[tuple[str, int], dict] = {}
    tva_agg: dict[int, dict] = {}
    tva_res_agg: dict[tuple[int, int], dict] = {}
    taxes_details: dict[str, list[DetailTaxeSejourReservation]] = {
        _COLLECTEUR_ETABLISSEMENT[0]: [],
        _COLLECTEUR_PLATEFORMES[0]: [],
    }
    taxes_totaux: dict[str, list[int]] = {
        _COLLECTEUR_ETABLISSEMENT[0]: [0, 0],
        _COLLECTEUR_PLATEFORMES[0]: [0, 0],
    }
    reglements_par_mode_agg: dict[str, dict] = {}
    tous_reglements: list[DetailReglementRecette] = []
    details_reservations: list[DetailReservationRecette] = []
    restes_par_statut_agg: dict[StatutReservation, list[DetailResteAEncaisser]] = {
        statut: [] for statut, _ in _ORDRE_STATUTS_RESTES
    }
    details_reste_periode: list[DetailResteAEncaisser] = []

    for res in reservations_orm:
        assert res.id is not None
        statut = StatutReservation(str(res.statut))
        statut_libelle = STATUT_SEJOUR[statut].libelle
        sejours_tries = sorted(res.sejours, key=lambda s: (s.date_debut, s.id or 0))
        chambres_str = _chambres_reservation(sejours_tries)
        client_nom = _nom_client(res)

        lignes_revenus: list[tuple[str, str, int, int, int, int, int]] = []
        taxe_etab_qte = 0
        taxe_etab_montant = 0
        taxe_ota_qte = 0
        taxe_ota_montant = 0

        if statut in (StatutReservation.en_cours, StatutReservation.parti):
            if not sejours_tries:
                continue
            date_arrivee = min(s.date_debut for s in sejours_tries)
            date_depart = max(s.date_fin for s in sejours_tries)
            nb_nuits = sum(max(nuits(s.date_debut, s.date_fin), 0) for s in sejours_tries)

            for sejour in sejours_tries:
                n = nuits(sejour.date_debut, sejour.date_fin)
                if n > 0:
                    ttc = montant_sejour(sejour)
                    ht = ht_depuis_ttc(ttc, taux_hebergement)
                    tva = ttc - ht
                    lignes_revenus.append(
                        (_CLE_HEBERGEMENT, _LIBELLE_HEBERGEMENT, n, taux_hebergement, ht, tva, ttc)
                    )
                for ligne_taxe in sejour.taxes_sejour:
                    sc = StatutCollecteTaxe(str(ligne_taxe.statut_collecte))
                    montant = ligne_taxe.quantite * ligne_taxe.prix_unitaire_centimes
                    if sc is StatutCollecteTaxe.a_collecter:
                        taxe_etab_qte += ligne_taxe.quantite
                        taxe_etab_montant += montant
                    elif sc is StatutCollecteTaxe.collectee_ota:
                        taxe_ota_qte += ligne_taxe.quantite
                        taxe_ota_montant += montant

            for conso in res.consommations:
                if conso.quantite == 0 and conso.quantite_par_jour is not None:
                    continue
                ttc = montant_consommation(conso)
                taux = conso.taux_tva_pour_mille
                ht = ht_depuis_ttc(ttc, taux)
                tva = ttc - ht
                cle, lib = _cle_et_libelle_categorie(categories.get(cle_normalisee(conso.libelle)), taux)
                lignes_revenus.append((cle, lib, conso.quantite, taux, ht, tva, ttc))
        else:
            factures_actives = _factures_actives_reservation(res.factures)
            if not factures_actives:
                continue
            if sejours_tries:
                date_arrivee = min(s.date_debut for s in sejours_tries)
                date_depart = max(s.date_fin for s in sejours_tries)
                nb_nuits = sum(max(nuits(s.date_debut, s.date_fin), 0) for s in sejours_tries)
            else:
                date_arrivee = min(f.date_prestation or f.date_emission for f in factures_actives)
                date_depart = date_arrivee
                nb_nuits = 0

            for facture in factures_actives:
                signe_qte = -1 if TypeFacture(str(facture.type_facture)) is TypeFacture.avoir else 1
                for ligne in sorted(facture.lignes, key=lambda item: item.ordre):
                    cat = CategorieLigne(str(ligne.categorie))
                    if cat is CategorieLigne.chambre:
                        if (
                            ligne.periode_debut is not None
                            and ligne.periode_fin is not None
                            and nuits(ligne.periode_debut, ligne.periode_fin) > 0
                        ):
                            qte = signe_qte * nuits(ligne.periode_debut, ligne.periode_fin)
                        else:
                            qte = signe_qte * ligne.quantite
                        lignes_revenus.append(
                            (
                                _CLE_HEBERGEMENT,
                                _LIBELLE_HEBERGEMENT,
                                qte,
                                ligne.taux_tva_pour_mille,
                                ligne.montant_ht_centimes,
                                ligne.montant_tva_centimes,
                                ligne.montant_ttc_centimes,
                            )
                        )
                    elif cat is CategorieLigne.consommation:
                        cle, lib = _cle_et_libelle_categorie(
                            categories.get(cle_normalisee(ligne.libelle)), ligne.taux_tva_pour_mille
                        )
                        lignes_revenus.append(
                            (
                                cle,
                                lib,
                                signe_qte * ligne.quantite,
                                ligne.taux_tva_pour_mille,
                                ligne.montant_ht_centimes,
                                ligne.montant_tva_centimes,
                                ligne.montant_ttc_centimes,
                            )
                        )
                    elif cat is CategorieLigne.taxe_sejour and ligne.montant_ttc_centimes != 0:
                        taxe_etab_qte += signe_qte * ligne.quantite
                        taxe_etab_montant += ligne.montant_ttc_centimes

        res_heb_ttc = 0
        res_conso_ttc = 0
        res_ht = 0
        res_tva = 0
        res_ttc = 0

        for cle, lib, qte, taux, ht, tva, ttc in lignes_revenus:
            if cle == _CLE_HEBERGEMENT:
                res_heb_ttc += ttc
            else:
                res_conso_ttc += ttc
            res_ht += ht
            res_tva += tva
            res_ttc += ttc

            p_agg = prestations_agg.setdefault(
                cle, {"cle": cle, "libelle": lib, "quantite": 0, "ht": 0, "tva": 0, "ttc": 0}
            )
            p_agg["quantite"] += qte
            p_agg["ht"] += ht
            p_agg["tva"] += tva
            p_agg["ttc"] += ttc

            pr_agg = prestations_res_agg.setdefault(
                (cle, res.id),
                {
                    "reservation_id": res.id,
                    "reservation_uuid": res.uuid,
                    "client": client_nom,
                    "chambres": chambres_str,
                    "statut_libelle": statut_libelle,
                    "date_arrivee": date_arrivee,
                    "date_depart": date_depart,
                    "prestation_cle": cle,
                    "prestation_libelle": p_agg["libelle"],
                    "quantite": 0,
                    "taux_tva_pour_mille": taux,
                    "ht": 0,
                    "tva": 0,
                    "ttc": 0,
                },
            )
            pr_agg["quantite"] += qte
            pr_agg["ht"] += ht
            pr_agg["tva"] += tva
            pr_agg["ttc"] += ttc

            t_agg = tva_agg.setdefault(taux, {"base_ht": 0, "tva": 0, "ttc": 0})
            t_agg["base_ht"] += ht
            t_agg["tva"] += tva
            t_agg["ttc"] += ttc

            tr_agg = tva_res_agg.setdefault(
                (taux, res.id),
                {
                    "reservation_id": res.id,
                    "reservation_uuid": res.uuid,
                    "client": client_nom,
                    "chambres": chambres_str,
                    "statut_libelle": statut_libelle,
                    "date_arrivee": date_arrivee,
                    "date_depart": date_depart,
                    "taux_tva_pour_mille": taux,
                    "base_ht": 0,
                    "tva": 0,
                    "ttc": 0,
                },
            )
            tr_agg["base_ht"] += ht
            tr_agg["tva"] += tva
            tr_agg["ttc"] += ttc

        if taxe_etab_montant != 0 or taxe_etab_qte != 0:
            cle_col, lib_col = _COLLECTEUR_ETABLISSEMENT
            taxes_totaux[cle_col][0] += taxe_etab_qte
            taxes_totaux[cle_col][1] += taxe_etab_montant
            taxes_details[cle_col].append(
                DetailTaxeSejourReservation(
                    reservation_id=res.id,
                    reservation_uuid=res.uuid,
                    client=client_nom,
                    chambres=chambres_str,
                    statut_libelle=statut_libelle,
                    date_arrivee=date_arrivee,
                    date_depart=date_depart,
                    collecteur_cle=cle_col,
                    collecteur_libelle=lib_col,
                    quantite=taxe_etab_qte,
                    montant_centimes=taxe_etab_montant,
                )
            )
        if taxe_ota_montant != 0 or taxe_ota_qte != 0:
            cle_col, lib_col = _COLLECTEUR_PLATEFORMES
            taxes_totaux[cle_col][0] += taxe_ota_qte
            taxes_totaux[cle_col][1] += taxe_ota_montant
            taxes_details[cle_col].append(
                DetailTaxeSejourReservation(
                    reservation_id=res.id,
                    reservation_uuid=res.uuid,
                    client=client_nom,
                    chambres=chambres_str,
                    statut_libelle=statut_libelle,
                    date_arrivee=date_arrivee,
                    date_depart=date_depart,
                    collecteur_cle=cle_col,
                    collecteur_libelle=lib_col,
                    quantite=taxe_ota_qte,
                    montant_centimes=taxe_ota_montant,
                )
            )

        res_regle = 0
        for reglement in sorted(res.reglements, key=lambda item: (item.date, item.id or 0)):
            assert reglement.id is not None
            res_regle += reglement.montant_centimes
            mode_code = reglement.mode
            mode_lib = libelles_mode.get(mode_code, mode_code)
            nature = "Remboursement" if reglement.montant_centimes < 0 else "Paiement"
            jour_regl = _en_local(reglement.date, tz).date()
            detail_regl = DetailReglementRecette(
                reglement_id=reglement.id,
                reservation_id=res.id,
                reservation_uuid=res.uuid,
                client=client_nom,
                chambres=chambres_str,
                statut_libelle=statut_libelle,
                date_arrivee=date_arrivee,
                date_reglement=jour_regl,
                mode_code=mode_code,
                mode_libelle=mode_lib,
                nature_libelle=nature,
                montant_centimes=reglement.montant_centimes,
            )
            tous_reglements.append(detail_regl)
            m_agg = reglements_par_mode_agg.setdefault(
                mode_code, {"code": mode_code, "libelle": mode_lib, "nombre": 0, "montant": 0, "details": []}
            )
            m_agg["nombre"] += 1
            m_agg["montant"] += reglement.montant_centimes
            m_agg["details"].append(detail_regl)

        total_du = res_ttc + taxe_etab_montant
        reste = max(total_du - res_regle, 0)

        details_reservations.append(
            DetailReservationRecette(
                reservation_id=res.id,
                reservation_uuid=res.uuid,
                client=client_nom,
                chambres=chambres_str,
                statut=statut,
                statut_libelle=statut_libelle,
                date_arrivee=date_arrivee,
                date_depart=date_depart,
                nuits=nb_nuits,
                hebergement_ttc_centimes=res_heb_ttc,
                consommations_ttc_centimes=res_conso_ttc,
                total_ht_centimes=res_ht,
                total_tva_centimes=res_tva,
                total_ttc_centimes=res_ttc,
                taxe_etablissement_centimes=taxe_etab_montant,
                taxe_plateformes_centimes=taxe_ota_montant,
                total_du_centimes=total_du,
                total_regle_centimes=res_regle,
                reste_centimes=reste,
            )
        )

        if reste > 0:
            detail_reste = DetailResteAEncaisser(
                reservation_id=res.id,
                reservation_uuid=res.uuid,
                client=client_nom,
                chambres=chambres_str,
                statut_cle=statut.value,
                statut_libelle=statut_libelle,
                date_arrivee=date_arrivee,
                date_depart=date_depart,
                montant_du_centimes=total_du,
                montant_regle_centimes=res_regle,
                reste_centimes=reste,
            )
            restes_par_statut_agg[statut].append(detail_reste)
            details_reste_periode.append(detail_reste)

    details_reservations.sort(key=lambda item: (item.date_arrivee, item.client.casefold(), item.reservation_id))

    # Section B — Prestations
    details_par_prestation: dict[str, list[DetailPrestationReservation]] = defaultdict(list)
    for (cle, _), item in prestations_res_agg.items():
        details_par_prestation[cle].append(
            DetailPrestationReservation(
                reservation_id=item["reservation_id"],
                reservation_uuid=item["reservation_uuid"],
                client=item["client"],
                chambres=item["chambres"],
                statut_libelle=item["statut_libelle"],
                date_arrivee=item["date_arrivee"],
                date_depart=item["date_depart"],
                prestation_cle=item["prestation_cle"],
                prestation_libelle=item["prestation_libelle"],
                quantite=item["quantite"],
                taux_tva_pour_mille=item["taux_tva_pour_mille"],
                ht_centimes=item["ht"],
                tva_centimes=item["tva"],
                ttc_centimes=item["ttc"],
            )
        )
    lignes_prestations = [
        LignePrestationRecette(
            cle=item["cle"],
            libelle=item["libelle"],
            quantite=item["quantite"],
            ht_centimes=item["ht"],
            tva_centimes=item["tva"],
            ttc_centimes=item["ttc"],
            details=tuple(
                sorted(
                    details_par_prestation[item["cle"]],
                    key=lambda d: (d.date_arrivee, d.client.casefold(), d.reservation_id),
                )
            ),
        )
        for item in prestations_agg.values()
    ]
    lignes_prestations.sort(
        key=lambda item: (item.cle != _CLE_HEBERGEMENT, -item.ttc_centimes, item.libelle.casefold())
    )

    # Section C — Ventilation TVA
    details_par_taux: dict[int, list[DetailTvaReservation]] = defaultdict(list)
    for (taux, _), item in tva_res_agg.items():
        details_par_taux[taux].append(
            DetailTvaReservation(
                reservation_id=item["reservation_id"],
                reservation_uuid=item["reservation_uuid"],
                client=item["client"],
                chambres=item["chambres"],
                statut_libelle=item["statut_libelle"],
                date_arrivee=item["date_arrivee"],
                date_depart=item["date_depart"],
                taux_tva_pour_mille=taux,
                base_ht_centimes=item["base_ht"],
                montant_tva_centimes=item["tva"],
                montant_ttc_centimes=item["ttc"],
            )
        )
    lignes_tva = [
        LigneTvaRecette(
            taux_tva_pour_mille=taux,
            libelle_taux=libelle_taux(taux),
            base_ht_centimes=item["base_ht"],
            montant_tva_centimes=item["tva"],
            montant_ttc_centimes=item["ttc"],
            details=tuple(
                sorted(
                    details_par_taux[taux],
                    key=lambda d: (d.date_arrivee, d.client.casefold(), d.reservation_id),
                )
            ),
        )
        for taux, item in sorted(tva_agg.items())
    ]

    # Section D — Taxe de séjour
    lignes_taxes = tuple(
        LigneTaxeSejourRecette(
            cle=cle_col,
            libelle=lib_col,
            quantite=taxes_totaux[cle_col][0],
            montant_centimes=taxes_totaux[cle_col][1],
            details=tuple(
                sorted(
                    taxes_details[cle_col],
                    key=lambda d: (d.date_arrivee, d.client.casefold(), d.reservation_id),
                )
            ),
        )
        for cle_col, lib_col in (_COLLECTEUR_ETABLISSEMENT, _COLLECTEUR_PLATEFORMES)
    )

    # Section E — Règlements par mode
    lignes_reglements = sorted(
        (
            LigneReglementMode(
                code=item["code"],
                libelle=item["libelle"],
                nombre=item["nombre"],
                montant_centimes=item["montant"],
                details=tuple(
                    sorted(
                        item["details"],
                        key=lambda d: (d.date_reglement, d.date_arrivee, d.client.casefold(), d.reglement_id),
                    )
                ),
            )
            for item in reglements_par_mode_agg.values()
        ),
        key=lambda item: (-item.montant_centimes, item.libelle.casefold()),
    )
    tous_reglements.sort(key=lambda d: (d.date_reglement, d.date_arrivee, d.client.casefold(), d.reglement_id))

    # Section F — Restes à encaisser
    lignes_restes = tuple(
        LigneResteStatut(
            cle=statut.value,
            libelle=libelle,
            montant_centimes=sum(item.reste_centimes for item in restes_par_statut_agg[statut]),
            details=tuple(
                sorted(
                    restes_par_statut_agg[statut],
                    key=lambda d: (d.date_arrivee, d.client.casefold(), d.reservation_id),
                )
            ),
        )
        for statut, libelle in _ORDRE_STATUTS_RESTES
    )
    details_reste_periode.sort(key=lambda d: (d.date_arrivee, d.client.casefold(), d.reservation_id))
    details_cumul = sorted(
        [*cumul_avant_periode, *details_reste_periode],
        key=lambda d: (d.date_arrivee, d.client.casefold(), d.reservation_id),
    )
    details_impayes_anterieurs.sort(key=lambda d: (d.date_arrivee, d.client.casefold(), d.reservation_id))

    total_ht = sum(item.ht_centimes for item in lignes_prestations)
    total_tva = sum(item.tva_centimes for item in lignes_prestations)
    total_ttc = sum(item.ttc_centimes for item in lignes_prestations)
    taxe_etab_total = taxes_totaux[_COLLECTEUR_ETABLISSEMENT[0]][1]
    taxe_ota_total = taxes_totaux[_COLLECTEUR_PLATEFORMES[0]][1]

    return RapportRecettes(
        date_debut=date_debut,
        date_fin=date_fin,
        libelle_periode=libelle_periode(date_debut, date_fin),
        slug_periode=slug_periode(date_debut, date_fin),
        genere_le=genere_le,
        mention_generation=mention_generation(genere_le),
        hotel_nom=hotel_nom,
        identite=identite,
        recettes_ht_centimes=total_ht,
        recettes_tva_centimes=total_tva,
        recettes_ttc_centimes=total_ttc,
        taxe_sejour_centimes=taxe_etab_total + taxe_ota_total,
        taxe_sejour_etablissement_centimes=taxe_etab_total,
        taxe_sejour_plateformes_centimes=taxe_ota_total,
        nb_reservations=len(details_reservations),
        reservations=tuple(details_reservations),
        prestations=tuple(lignes_prestations),
        total_prestations_ht_centimes=total_ht,
        total_prestations_tva_centimes=total_tva,
        total_prestations_ttc_centimes=total_ttc,
        ventilations_tva=tuple(lignes_tva),
        total_tva_base_ht_centimes=sum(item.base_ht_centimes for item in lignes_tva),
        total_tva_montant_centimes=sum(item.montant_tva_centimes for item in lignes_tva),
        total_tva_ttc_centimes=sum(item.montant_ttc_centimes for item in lignes_tva),
        taxes_sejour=lignes_taxes,
        total_taxe_sejour_centimes=taxe_etab_total + taxe_ota_total,
        reglements_par_mode=tuple(lignes_reglements),
        total_reglements_nombre=sum(item.nombre for item in lignes_reglements),
        total_reglements_centimes=sum(item.montant_centimes for item in lignes_reglements),
        tous_reglements=tuple(tous_reglements),
        restes_par_statut=lignes_restes,
        total_reste_periode_centimes=sum(item.reste_centimes for item in details_reste_periode),
        details_reste_periode=tuple(details_reste_periode),
        debut_cumul_annuel=debut_cumul,
        total_reste_cumul_annuel_centimes=sum(item.reste_centimes for item in details_cumul),
        details_reste_cumul_annuel=tuple(details_cumul),
        total_impayes_anterieurs_centimes=sum(item.reste_centimes for item in details_impayes_anterieurs),
        details_impayes_anterieurs=tuple(details_impayes_anterieurs),
    )
