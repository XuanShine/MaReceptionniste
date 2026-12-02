"""Reprise unique des sélections auparavant enregistrées dans les notes internes."""

from collections import Counter, defaultdict
from datetime import UTC, date, datetime

import yaml
from sqlalchemy import Engine, func
from sqlmodel import Session, select

from ma_receptionniste.consommation_recurrente import chambres_du_sejour, definir_dates, jours_par_chambre
from ma_receptionniste.models import Consommation, ConsommationDate, Historique, Reservation

SUIVI = "Dates par ligne de consommation"
CHAMBRES = "Chambres par ligne de consommation"
RUBRIQUES = {"Consommation", SUIVI, CHAMBRES}


def _jour(valeur) -> date:
    return valeur if type(valeur) is date else date.fromisoformat(valeur)


def _quantite(valeur) -> int:
    if type(valeur) is not int or valeur < 1:
        raise ValueError(f"Quantité journalière invalide ({valeur!r})")
    return valeur


def _autres_notes(texte: str, note: dict) -> str | None:
    """Conserve aussi les commentaires et la présentation des notes écrites à la main."""
    autres = {cle: valeur for cle, valeur in note.items() if cle not in RUBRIQUES}
    document = yaml.compose(texte)
    if not document.flow_style:
        lignes = texte.splitlines(keepends=True)
        for index, (cle, _valeur) in enumerate(document.value):
            if cle.value in RUBRIQUES:
                fin = document.value[index + 1][0].start_mark.line if index + 1 < len(document.value) else len(lignes)
                for numero in range(cle.start_mark.line, fin):
                    if not lignes[numero].lstrip().startswith("#"):
                        lignes[numero] = ""
        reste = "".join(lignes)
        try:
            if (yaml.safe_load(reste) or {}) == autres:
                return reste if reste.strip() else None
        except yaml.YAMLError:
            pass  # Une autre rubrique peut référencer une ancre définie dans le suivi.
    return yaml.safe_dump(autres, allow_unicode=True, sort_keys=False) if autres else None


def _migrer_reservation(session: Session, reservation: Reservation) -> None:
    texte = reservation.notes_internes or ""
    note = {}
    if any(cle in texte for cle in RUBRIQUES):
        try:
            contenu = yaml.safe_load(texte)
        except yaml.YAMLError:
            if any(ligne.startswith(tuple(cle + ":" for cle in RUBRIQUES)) for ligne in texte.splitlines()):
                raise
            contenu = None
        if isinstance(contenu, dict):
            note = contenu

    chambres = chambres_du_sejour(reservation.sejours)
    par_nom = {f"Chambre_{nom}": identifiant for identifiant, nom in chambres.items()}
    disponibles = jours_par_chambre(reservation.sejours)
    lignes = {ligne.id: ligne for ligne in reservation.consommations}
    montant_avant = sum(ligne.quantite * ligne.prix_unitaire_centimes for ligne in lignes.values())
    suivis = note.get(SUIVI, {})
    affectations = note.get(CHAMBRES, {})
    cumuls = note.get("Consommation") or {}
    hors_sejour = set()
    attendus = Counter()

    def dates_valides(chambre: str, produit: str, quantite: int, jours) -> set[date]:
        chambre_id = par_nom.get(chambre)
        selection = {_jour(jour) for jour in jours}
        valides = selection.intersection(disponibles.get(chambre_id, set()))
        for jour in selection - valides:
            hors_sejour.add((chambre, produit, jour, quantite))
        return valides

    def ajouter_ligne(libelle, chambre_id, par_jour, jours, source=None):
        ligne = Consommation(
            reservation_id=reservation.id,
            chambre_id=chambre_id,
            libelle=libelle,
            prix_unitaire_centimes=source.prix_unitaire_centimes if source else 0,
            taux_tva_pour_mille=source.taux_tva_pour_mille if source else 100,
            date=source.date if source else reservation.date_creation,
            quantite_par_jour=par_jour,
        )
        definir_dates(ligne, jours)
        session.add(ligne)
        return ligne

    if set(suivis) - lignes.keys() or set(affectations) - lignes.keys():
        raise ValueError("Identifiant de consommation inconnu dans les notes")

    premiere = next(iter(chambres), None)
    suivis_par_produit = set()
    lignes_en_ecart = set()
    for identifiant, ligne in lignes.items():
        nom = affectations.get(identifiant, {}).get("Chambre")
        if ligne.chambre_id not in chambres:
            ligne.chambre_id = par_nom.get(nom, premiere)
        if identifiant not in suivis and ligne.quantite_par_jour is None:
            continue
        par_jour = _quantite(ligne.quantite_par_jour if ligne.quantite_par_jour is not None else ligne.quantite)
        selection = {}
        if identifiant in suivis:
            for chambre, dates in suivis[identifiant].items():
                suivis_par_produit.add((chambre, ligne.libelle))
                jours = dates_valides(chambre, ligne.libelle, par_jour, dates)
                if chambre in par_nom:
                    selection[par_nom[chambre]] = jours
        else:
            selection[ligne.chambre_id] = disponibles.get(ligne.chambre_id, set())
            nom = chambres.get(ligne.chambre_id)
            if nom is not None:
                suivis_par_produit.add((f"Chambre_{nom}", ligne.libelle))
        for chambre_id, jours in selection.items():
            for jour in jours:
                attendus[chambre_id, ligne.libelle, jour] += par_jour
        nombre = sum(len(jours) for jours in selection.values())
        if par_jour * nombre != ligne.quantite:
            if ligne.quantite_par_jour is not None:
                lignes_en_ecart.add(identifiant)
                ligne.dates.clear()
                # La facturation ignore les lignes récurrentes sans quantité.
                if ligne.quantite != 0:
                    ligne.quantite_par_jour = None
                for chambre_id, jours in selection.items():
                    if jours:
                        ajouter_ligne(ligne.libelle, chambre_id, par_jour, jours)
                session.add(
                    Historique(
                        reservation_id=reservation.id,
                        date=datetime.now(UTC),
                        description=(
                            f"Migration de la consommation {identifiant} · {ligne.libelle} · "
                            f"quantité facturée conservée : {ligne.quantite} · "
                            f"quantité reprise au planning : {par_jour * nombre}"
                        ),
                    )
                )
                continue
            # Avant la Qté par jour, le prix n'était compté qu'une fois pour toute la sélection.
            if not nombre:
                continue
            if not selection.get(ligne.chambre_id):
                ligne.chambre_id = next(chambre for chambre, jours in selection.items() if jours)
            jour_facture = min(selection[ligne.chambre_id])
            selection[ligne.chambre_id].remove(jour_facture)
            ligne.quantite_par_jour = par_jour
            definir_dates(ligne, {jour_facture})
            for chambre_id, jours in selection.items():
                if jours:
                    ajouter_ligne(ligne.libelle, chambre_id, par_jour, jours)
            continue
        ligne.quantite_par_jour = par_jour
        definir_dates(ligne, selection.pop(ligne.chambre_id, set()))
        for chambre_id, jours in selection.items():
            if jours:
                ajouter_ligne(ligne.libelle, chambre_id, par_jour, jours, ligne)

    anciens_par_produit = defaultdict(list)
    for chambre, produits in cumuls.items():
        chambre_id = par_nom.get(chambre)
        for produit, dates in produits.items():
            groupes = defaultdict(set)
            for jour, quantite in dates.items():
                par_jour = _quantite(quantite)
                groupes[par_jour].update(dates_valides(chambre, produit, par_jour, [jour]))
            if (chambre, produit) in suivis_par_produit:
                ancien = {jour: q for q, jours in groupes.items() for jour in jours}
                repris = {j: q for (c, p, j), q in attendus.items() if c == chambre_id and p == produit}
                if ancien != repris:
                    raise ValueError(f"Le cumul de {produit} en {chambre} contredit les dates par ligne")
                continue
            for par_jour, jours in groupes.items():
                if not jours:
                    continue
                for jour in jours:
                    attendus[chambre_id, produit, jour] += par_jour
                anciens_par_produit[produit].append((chambre_id, par_jour, jours))

    for produit, groupes in anciens_par_produit.items():
        ventes = [
            ligne
            for identifiant, ligne in lignes.items()
            if identifiant not in lignes_en_ecart and ligne.quantite_par_jour is None and ligne.libelle == produit
        ]
        total = sum(par_jour * len(jours) for _, par_jour, jours in groupes)
        if len(ventes) == 1 and ventes[0].quantite == total:
            source = ventes[0]
            groupes.sort(key=lambda groupe: groupe[0] != source.chambre_id)
            chambre_id, par_jour, jours = groupes[0]
            source.chambre_id, source.quantite_par_jour = chambre_id, par_jour
            definir_dates(source, jours)
            for chambre_id, par_jour, jours in groupes[1:]:
                ajouter_ligne(produit, chambre_id, par_jour, jours, source)
            continue
        for chambre_id, par_jour, jours in groupes:
            candidates = [
                ligne
                for ligne in ventes
                if ligne.quantite_par_jour is None
                and ligne.quantite == par_jour * len(jours)
                and ligne.chambre_id == chambre_id
            ]
            if len(candidates) == 1:
                ligne = candidates[0]
                ligne.quantite_par_jour = par_jour
                definir_dates(ligne, jours)
            else:
                # Aucune vente certaine pour cette prestation déjà inscrite au planning.
                ajouter_ligne(produit, chambre_id, par_jour, jours)

    session.flush()
    montant_apres = sum(
        ligne.quantite * ligne.prix_unitaire_centimes
        for ligne in session.exec(select(Consommation).where(Consommation.reservation_id == reservation.id))
    )
    par_jour_sql = session.exec(
        select(
            Consommation.chambre_id,
            Consommation.libelle,
            ConsommationDate.date,
            func.sum(Consommation.quantite_par_jour),
        )
        .join(ConsommationDate, ConsommationDate.consommation_id == Consommation.id)
        .where(Consommation.reservation_id == reservation.id)
        .group_by(Consommation.chambre_id, Consommation.libelle, ConsommationDate.date)
    )
    if montant_apres != montant_avant or {(c, p, j): q for c, p, j, q in par_jour_sql} != attendus:
        raise ValueError("Les montants ou les quantités journalières diffèrent après reprise")

    for chambre, produit, jour, quantite in sorted(hors_sejour):
        session.add(
            Historique(
                reservation_id=reservation.id,
                date=datetime.now(UTC),
                description=f"Ancienne consommation hors séjour · {chambre} · {produit} · {jour:%d/%m/%Y} × {quantite}",
            )
        )
    if RUBRIQUES.intersection(note):
        reservation.notes_internes = _autres_notes(texte, note)


def migrer_consommations(engine: Engine) -> None:
    with Session(engine) as session:
        connexion = session.connection()
        connexion.exec_driver_sql("BEGIN IMMEDIATE")
        connexion.exec_driver_sql("CREATE TABLE IF NOT EXISTS migration_donnees (nom TEXT PRIMARY KEY)")
        marque = "dates_consommations"
        if connexion.exec_driver_sql("SELECT 1 FROM migration_donnees WHERE nom = ?", (marque,)).first():
            return
        requete = select(Reservation).where(
            Reservation.notes_internes.is_not(None) | Reservation.id.in_(select(Consommation.reservation_id))
        )
        for reservation in session.exec(requete):
            try:
                _migrer_reservation(session, reservation)
            except (ValueError, KeyError, TypeError, AttributeError, yaml.YAMLError) as erreur:
                message = f"Migration des consommations de la réservation {reservation.id} : {erreur}"
                raise ValueError(message) from erreur
        connexion.exec_driver_sql("INSERT INTO migration_donnees VALUES (?)", (marque,))
        session.commit()
