"""Veille tarifaire & Compset : gestion des concurrents, relevés manuels/import CSV et positionnement."""

from __future__ import annotations

import csv
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from io import StringIO
from statistics import median

from sqlmodel import select

from ma_receptionniste.analyses.communs import (
    bloquees_par_jour,
    cle_normalisee,
    montants_par_nuit_valeurs,
)
from ma_receptionniste.db import get_session
from ma_receptionniste.evenements import evenements_visibles_en_session
from ma_receptionniste.facturation import aujourd_hui_hotel
from ma_receptionniste.models import (
    STATUTS_INACTIFS,
    Chambre,
    ConcurrentHotel,
    ReleveTarifConcurrent,
    Reservation,
    Sejour,
    StatutReservation,
    TypeChambre,
)
from ma_receptionniste.vendabilite import sejour_vendable

__all__ = [
    "ErreurVeille",
    "LigneVeilleJour",
    "RapportVeille",
    "ResultatImportVeille",
    "TarifConcurrentJour",
    "charger_veille_tarifaire",
    "creer_concurrent",
    "definir_concurrent_actif",
    "enregistrer_releve_tarif",
    "importer_releves_csv",
    "lister_concurrents",
    "modele_csv_veille",
    "modifier_concurrent",
    "supprimer_concurrent",
    "supprimer_releve_tarif",
]


class ErreurVeille(ValueError):
    """Erreur de validation sur la veille tarifaire / compset."""


@dataclass(frozen=True)
class TarifConcurrentJour:
    concurrent_id: int
    concurrent_nom: str
    releve_id: int
    date_releve: date
    prix_centimes: int | None
    complet: bool
    remboursable: bool
    type_chambre: str
    source: str


@dataclass(frozen=True)
class LigneVeilleJour:
    jour: date
    notre_tarif_centimes: int
    taux_occupation: float
    evenements_texte: str
    tarifs_concurrents: dict[int, TarifConcurrentJour]
    min_compset_centimes: int | None
    mediane_compset_centimes: int | None
    moyenne_compset_centimes: int | None
    max_compset_centimes: int | None
    rang_tarifaire: str
    ecart_mediane_centimes: int | None
    ecart_mediane_pct: float | None
    nb_complets: int
    signal: str


@dataclass(frozen=True)
class ResultatImportVeille:
    importes: int
    concurrents_crees: int
    erreurs: tuple[str, ...]


@dataclass(frozen=True)
class RapportVeille:
    aujourd_hui: date
    horizon_jours: int
    concurrents: tuple[ConcurrentHotel, ...]
    types_chambre_releves: tuple[str, ...]
    lignes: tuple[LigneVeilleJour, ...]
    ecart_moyen_mediane_pct: float
    nb_jours_compression: int
    nb_jours_sous_evalues: int
    nb_jours_au_dessus: int
    nb_jours_releves: int


def lister_concurrents(*, actifs_seulement: bool = False) -> list[ConcurrentHotel]:
    with get_session() as session:
        req = select(ConcurrentHotel)
        if actifs_seulement:
            req = req.where(ConcurrentHotel.actif.is_(True))
        lignes = list(session.exec(req.order_by(ConcurrentHotel.nom.asc())).all())
        for ligne in lignes:
            session.expunge(ligne)
        return lignes


def _valider_etoiles_distance(etoiles: int | None, distance_km: float | None) -> tuple[int | None, int | None]:
    et_val = None
    if etoiles is not None:
        et_val = int(etoiles)
        if not (1 <= et_val <= 5):
            raise ErreurVeille("Le nombre d'étoiles doit être compris entre 1 et 5.")
    dist_val = None
    if distance_km is not None:
        if distance_km < 0:
            raise ErreurVeille("La distance doit être positive ou nulle.")
        dist_val = round(float(distance_km) * 10)
    return et_val, dist_val


def creer_concurrent(
    nom: str,
    *,
    etoiles: int | None = None,
    distance_km: float | None = None,
    url_reference: str | None = None,
) -> ConcurrentHotel:
    propre = " ".join((nom or "").strip().split())
    if not propre:
        raise ErreurVeille("Le nom du concurrent est obligatoire.")
    if len(propre) > 120:
        raise ErreurVeille("Le nom du concurrent ne doit pas dépasser 120 caractères.")
    et_val, dist_val = _valider_etoiles_distance(etoiles, distance_km)
    url = (url_reference or "").strip() or None
    cle = cle_normalisee(propre)
    with get_session() as session:
        existant = session.exec(select(ConcurrentHotel).where(ConcurrentHotel.cle_nom == cle)).first()
        if existant is not None:
            raise ErreurVeille("Un concurrent avec ce nom existe déjà.")
        obj = ConcurrentHotel(
            nom=propre,
            cle_nom=cle,
            etoiles=et_val,
            distance_km_dixiemes=dist_val,
            url_reference=url[:500] if url else None,
            actif=True,
        )
        session.add(obj)
        session.commit()
        session.refresh(obj)
        session.expunge(obj)
        return obj


def modifier_concurrent(
    concurrent_id: int,
    nom: str,
    *,
    etoiles: int | None = None,
    distance_km: float | None = None,
    url_reference: str | None = None,
) -> ConcurrentHotel:
    propre = " ".join((nom or "").strip().split())
    if not propre:
        raise ErreurVeille("Le nom du concurrent est obligatoire.")
    et_val, dist_val = _valider_etoiles_distance(etoiles, distance_km)
    url = (url_reference or "").strip() or None
    cle = cle_normalisee(propre)
    with get_session() as session:
        obj = session.get(ConcurrentHotel, int(concurrent_id))
        if obj is None:
            raise ErreurVeille("Concurrent introuvable.")
        autre = session.exec(
            select(ConcurrentHotel).where(ConcurrentHotel.cle_nom == cle, ConcurrentHotel.id != obj.id)
        ).first()
        if autre is not None:
            raise ErreurVeille("Un autre concurrent porte déjà ce nom.")
        obj.nom = propre
        obj.cle_nom = cle
        obj.etoiles = et_val
        obj.distance_km_dixiemes = dist_val
        obj.url_reference = url[:500] if url else None
        session.add(obj)
        session.commit()
        session.refresh(obj)
        session.expunge(obj)
        return obj


def definir_concurrent_actif(concurrent_id: int, actif: bool) -> bool:
    with get_session() as session:
        obj = session.get(ConcurrentHotel, int(concurrent_id))
        if obj is None:
            raise ErreurVeille("Concurrent introuvable.")
        if bool(obj.actif) == bool(actif):
            return False
        obj.actif = bool(actif)
        session.add(obj)
        session.commit()
        return True


def supprimer_concurrent(concurrent_id: int) -> bool:
    with get_session() as session:
        obj = session.get(ConcurrentHotel, int(concurrent_id))
        if obj is None:
            return False
        session.delete(obj)
        session.commit()
        return True


def enregistrer_releve_tarif(
    concurrent_id: int,
    date_sejour: date,
    *,
    prix_centimes: int | None = None,
    complet: bool = False,
    date_releve: date | None = None,
    type_chambre: str = "Standard",
    remboursable: bool = True,
    source: str = "Manuel",
) -> ReleveTarifConcurrent:
    if not complet and (prix_centimes is None or prix_centimes < 0):
        raise ErreurVeille("Indiquez un prix positif ou cochez « Complet ».")
    type_propre = " ".join((type_chambre or "Standard").strip().split()) or "Standard"
    source_propre = " ".join((source or "Manuel").strip().split()) or "Manuel"
    prix_val = None if complet else int(prix_centimes or 0)
    with get_session() as session:
        conc = session.get(ConcurrentHotel, int(concurrent_id))
        if conc is None:
            raise ErreurVeille("Concurrent introuvable.")
        d_rel = date_releve or aujourd_hui_hotel(session)
        existant = session.exec(
            select(ReleveTarifConcurrent).where(
                ReleveTarifConcurrent.concurrent_id == conc.id,
                ReleveTarifConcurrent.date_sejour == date_sejour,
                ReleveTarifConcurrent.date_releve == d_rel,
                ReleveTarifConcurrent.type_chambre == type_propre[:120],
                ReleveTarifConcurrent.remboursable == bool(remboursable),
            )
        ).first()
        if existant is None:
            existant = ReleveTarifConcurrent(
                concurrent_id=conc.id,
                date_sejour=date_sejour,
                date_releve=d_rel,
                type_chambre=type_propre[:120],
                prix_centimes=prix_val,
                complet=bool(complet),
                remboursable=bool(remboursable),
                source=source_propre[:60],
            )
        else:
            existant.prix_centimes = prix_val
            existant.complet = bool(complet)
            existant.source = source_propre[:60]
        session.add(existant)
        session.commit()
        session.refresh(existant)
        session.expunge(existant)
        return existant


def supprimer_releve_tarif(releve_id: int) -> bool:
    with get_session() as session:
        obj = session.get(ReleveTarifConcurrent, int(releve_id))
        if obj is None:
            return False
        session.delete(obj)
        session.commit()
        return True


def modele_csv_veille() -> str:
    return (
        "concurrent;date_sejour;prix;complet;type_chambre;remboursable;date_releve;source\n"
        "Hôtel Exemple;2026-12-20;135,00;non;Standard;oui;2026-12-18;CSV\n"
        "Hôtel Exemple;2026-12-21;;oui;Standard;oui;2026-12-18;CSV\n"
    )


def _parser_date_souple(texte: str) -> date:
    propre = (texte or "").strip()
    if not propre:
        raise ValueError("Date vide")
    if "/" in propre:
        j, m, a = propre.split("/")
        return date(int(a), int(m), int(j))
    return date.fromisoformat(propre)


def _parser_bool_souple(texte: str | None, *, defaut: bool) -> bool:
    if texte is None or not str(texte).strip():
        return defaut
    val = cle_normalisee(texte)
    if val in ("oui", "true", "1", "yes", "complet", "remboursable"):
        return True
    if val in ("non", "false", "0", "no", "non remboursable", "non_remboursable", "nr"):
        return False
    return defaut


def _parser_prix_centimes(texte: str | None) -> int | None:
    propre = (texte or "").strip().replace("€", "").replace("\u00a0", "").replace("\u202f", "").replace(" ", "")
    if not propre:
        return None
    propre = propre.replace(",", ".")
    try:
        dec = Decimal(propre)
    except InvalidOperation as erreur:
        raise ValueError(f"Prix invalide : {texte!r}") from erreur
    if dec < 0:
        raise ValueError(f"Prix négatif : {texte!r}")
    return int((dec * 100).quantize(Decimal("1")))


def importer_releves_csv(contenu_csv: str, *, date_releve_defaut: date | None = None) -> ResultatImportVeille:
    texte = (contenu_csv or "").lstrip("\ufeff").strip()
    if not texte:
        return ResultatImportVeille(importes=0, concurrents_crees=0, erreurs=("Fichier CSV vide.",))
    premiere_ligne = texte.splitlines()[0]
    delimiteur = ";" if premiere_ligne.count(";") >= premiere_ligne.count(",") else ","
    lecteur = csv.DictReader(StringIO(texte), delimiter=delimiteur)
    if not lecteur.fieldnames:
        return ResultatImportVeille(importes=0, concurrents_crees=0, erreurs=("En-têtes CSV manquants.",))

    importes = 0
    crees = 0
    erreurs: list[str] = []

    with get_session() as session:
        d_defaut = date_releve_defaut or aujourd_hui_hotel(session)
        concurrents_map = {c.cle_nom: c for c in session.exec(select(ConcurrentHotel)).all()}

        for num_ligne, brut in enumerate(lecteur, start=2):
            ligne = {cle_normalisee(k): (v or "").strip() for k, v in brut.items() if k is not None}
            nom_conc = ligne.get("concurrent") or ligne.get("hotel") or ligne.get("nom") or ""
            date_sej_txt = ligne.get("date_sejour") or ligne.get("date") or ""
            if not nom_conc and not date_sej_txt:
                continue
            if not nom_conc:
                erreurs.append(f"Ligne {num_ligne} : nom du concurrent manquant.")
                continue
            try:
                d_sejour = _parser_date_souple(date_sej_txt)
            except Exception:
                erreurs.append(f"Ligne {num_ligne} : date de séjour invalide ({date_sej_txt!r}).")
                continue

            d_rel_txt = ligne.get("date_releve")
            try:
                d_releve = _parser_date_souple(d_rel_txt) if d_rel_txt else d_defaut
            except Exception:
                erreurs.append(f"Ligne {num_ligne} : date de relevé invalide ({d_rel_txt!r}).")
                continue

            complet = _parser_bool_souple(ligne.get("complet"), defaut=False)
            remboursable = _parser_bool_souple(ligne.get("remboursable"), defaut=True)
            prix_txt = ligne.get("prix") or ligne.get("tarif") or ligne.get("prix_eur") or ligne.get("prix_euros")
            try:
                prix_c = None if complet else _parser_prix_centimes(prix_txt)
            except ValueError as err:
                erreurs.append(f"Ligne {num_ligne} : {err}")
                continue
            if not complet and prix_c is None:
                erreurs.append(f"Ligne {num_ligne} : prix manquant (ou indiquez complet=oui).")
                continue

            type_ch = (ligne.get("type_chambre") or ligne.get("type") or "Standard")[:120]
            source = (ligne.get("source") or "CSV")[:60]

            cle = cle_normalisee(nom_conc)
            conc = concurrents_map.get(cle)
            if conc is None:
                conc = ConcurrentHotel(nom=nom_conc[:120], cle_nom=cle, actif=True)
                session.add(conc)
                session.flush()
                concurrents_map[cle] = conc
                crees += 1

            existant = session.exec(
                select(ReleveTarifConcurrent).where(
                    ReleveTarifConcurrent.concurrent_id == conc.id,
                    ReleveTarifConcurrent.date_sejour == d_sejour,
                    ReleveTarifConcurrent.date_releve == d_releve,
                    ReleveTarifConcurrent.type_chambre == type_ch,
                    ReleveTarifConcurrent.remboursable == remboursable,
                )
            ).first()
            if existant is None:
                existant = ReleveTarifConcurrent(
                    concurrent_id=conc.id,
                    date_sejour=d_sejour,
                    date_releve=d_releve,
                    type_chambre=type_ch,
                    prix_centimes=prix_c,
                    complet=complet,
                    remboursable=remboursable,
                    source=source,
                )
            else:
                existant.prix_centimes = prix_c
                existant.complet = complet
                existant.source = source
            session.add(existant)
            importes += 1

        session.commit()

    return ResultatImportVeille(importes=importes, concurrents_crees=crees, erreurs=tuple(erreurs[:50]))


def charger_veille_tarifaire(
    horizon_jours: int = 60,
    *,
    type_chambre: str | None = None,
    remboursable: bool | None = None,
    aujourd_hui: date | None = None,
) -> RapportVeille:
    horizon = max(7, min(int(horizon_jours), 180))
    with get_session() as session:
        ref = aujourd_hui or aujourd_hui_hotel(session)
        fin = ref + timedelta(days=horizon)

        concurrents = list(session.exec(select(ConcurrentHotel).order_by(ConcurrentHotel.nom.asc())).all())
        for conc in concurrents:
            session.expunge(conc)
        actifs = [c for c in concurrents if c.actif and c.id is not None]
        actifs_map = {c.id: c.nom for c in actifs if c.id is not None}

        chambres = list(session.exec(select(Chambre).where(Chambre.non_vendable.is_(False))).all())
        chambres_ids = [ch.id for ch in chambres if ch.id is not None]
        types = {t.id: t for t in session.exec(select(TypeChambre)).all() if t.id is not None}
        prix_defauts = [
            round(float(types[ch.type_chambre_id].prix_defaut) * 100)
            for ch in chambres
            if ch.type_chambre_id in types and types[ch.type_chambre_id].prix_defaut > 0
        ]
        prix_defaut_moyen = round(sum(prix_defauts) / len(prix_defauts)) if prix_defauts else 0

        evenements = evenements_visibles_en_session(session, ref, fin)
        bloquees = bloquees_par_jour(evenements, chambres_ids, ref, fin)
        sejours = session.exec(
            select(
                Sejour.date_debut,
                Sejour.date_fin,
                Sejour.prix_nuit_centimes,
                Sejour.montant_total_centimes,
            )
            .join(Reservation, Reservation.id == Sejour.reservation_id)
            .where(Reservation.statut.notin_(STATUTS_INACTIFS))
            .where(Reservation.statut != StatutReservation.option_devis)
            .where(Sejour.date_debut < fin)
            .where(Sejour.date_fin > ref)
            .where(sejour_vendable())
        ).all()
        occ_jour: dict[date, list[int]] = defaultdict(lambda: [0, 0])  # [nuits, ca]
        for d_deb, d_fin, prix_nuit, montant_tot in sejours:
            for j_nuit, m_nuit in montants_par_nuit_valeurs(d_deb, d_fin, prix_nuit, montant_tot, ref, fin):
                occ_jour[j_nuit][0] += 1
                occ_jour[j_nuit][1] += m_nuit

        # Tous les relevés sur l'horizon
        req = select(ReleveTarifConcurrent).where(
            ReleveTarifConcurrent.date_sejour >= ref,
            ReleveTarifConcurrent.date_sejour < fin,
        )
        tous_releves = list(
            session.exec(req.order_by(ReleveTarifConcurrent.date_releve.asc(), ReleveTarifConcurrent.id.asc())).all()
        )
        types_releves = tuple(sorted({r.type_chambre for r in tous_releves}))

        # Dernier relevé par (date_sejour, concurrent_id) selon les filtres
        derniers: dict[date, dict[int, TarifConcurrentJour]] = defaultdict(dict)
        for rel in tous_releves:
            if rel.concurrent_id not in actifs_map:
                continue
            if type_chambre and rel.type_chambre != type_chambre:
                continue
            if remboursable is not None and bool(rel.remboursable) != bool(remboursable):
                continue
            derniers[rel.date_sejour][rel.concurrent_id] = TarifConcurrentJour(
                concurrent_id=rel.concurrent_id,
                concurrent_nom=actifs_map[rel.concurrent_id],
                releve_id=rel.id or 0,
                date_releve=rel.date_releve,
                prix_centimes=rel.prix_centimes,
                complet=bool(rel.complet),
                remboursable=bool(rel.remboursable),
                type_chambre=rel.type_chambre,
                source=rel.source,
            )

    lignes: list[LigneVeilleJour] = []
    ecarts_pct: list[float] = []
    nb_comp = nb_sous = nb_au_dessus = nb_j_rel = 0

    for i in range(horizon):
        d = ref + timedelta(days=i)
        nv = max(len(chambres) - len(bloquees[d]), 0)
        nuits_d, ca_d = occ_jour[d]
        to_d = round(nuits_d / nv * 100, 1) if nv > 0 else 0.0
        notre_tarif = round(ca_d / nuits_d) if nuits_d > 0 else prix_defaut_moyen
        ev_txt = " · ".join(
            (ev.get("note") or "").strip()
            for ev in evenements
            if ev["date_debut"] <= d <= ev["date_fin"] and (ev.get("note") or "").strip()
        )

        tarifs_d = derniers.get(d, {})
        if tarifs_d:
            nb_j_rel += 1
        prix_ouverts = [t.prix_centimes for t in tarifs_d.values() if not t.complet and t.prix_centimes is not None]
        nb_complets_j = sum(1 for t in tarifs_d.values() if t.complet)

        min_c = min(prix_ouverts) if prix_ouverts else None
        max_c = max(prix_ouverts) if prix_ouverts else None
        med_c = round(median(prix_ouverts)) if prix_ouverts else None
        moy_c = round(sum(prix_ouverts) / len(prix_ouverts)) if prix_ouverts else None

        rang = "—"
        if notre_tarif > 0 and prix_ouverts:
            pos = 1 + sum(1 for p in prix_ouverts if p < notre_tarif)
            rang = f"{pos}/{len(prix_ouverts) + 1}"

        ecart_c = (notre_tarif - med_c) if (notre_tarif > 0 and med_c is not None) else None
        ecart_p = round((notre_tarif - med_c) / med_c * 100, 1) if (notre_tarif > 0 and med_c and med_c > 0) else None
        if ecart_p is not None:
            ecarts_pct.append(ecart_p)

        seuil_comp = max(1, (len(actifs) + 1) // 2) if actifs else 1
        if tarifs_d and nb_complets_j >= seuil_comp:
            signal = "Compression"
            nb_comp += 1
        elif ecart_p is not None and ecart_p <= -10:
            signal = "Sous-évalué"
            nb_sous += 1
        elif ecart_p is not None and ecart_p >= 10:
            signal = "Au-dessus"
            nb_au_dessus += 1
        elif ecart_p is not None:
            signal = "Aligné"
        else:
            signal = "—"

        lignes.append(
            LigneVeilleJour(
                jour=d,
                notre_tarif_centimes=notre_tarif,
                taux_occupation=to_d,
                evenements_texte=ev_txt,
                tarifs_concurrents=tarifs_d,
                min_compset_centimes=min_c,
                mediane_compset_centimes=med_c,
                moyenne_compset_centimes=moy_c,
                max_compset_centimes=max_c,
                rang_tarifaire=rang,
                ecart_mediane_centimes=ecart_c,
                ecart_mediane_pct=ecart_p,
                nb_complets=nb_complets_j,
                signal=signal,
            )
        )

    return RapportVeille(
        aujourd_hui=ref,
        horizon_jours=horizon,
        concurrents=tuple(concurrents),
        types_chambre_releves=types_releves,
        lignes=tuple(lignes),
        ecart_moyen_mediane_pct=round(sum(ecarts_pct) / len(ecarts_pct), 1) if ecarts_pct else 0.0,
        nb_jours_compression=nb_comp,
        nb_jours_sous_evalues=nb_sous,
        nb_jours_au_dessus=nb_au_dessus,
        nb_jours_releves=nb_j_rel,
    )
