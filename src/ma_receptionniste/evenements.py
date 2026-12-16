import re
from collections.abc import Iterable, Mapping
from datetime import date, datetime, timedelta

import sqlalchemy as sa
from sqlalchemy.orm import selectinload
from sqlmodel import Session, select

from ma_receptionniste.db import get_session
from ma_receptionniste.disponibilites_wubook import signaler_modification_disponibilites
from ma_receptionniste.models import (
    COULEURS_IMPORTANCE_PAR_DEFAUT,
    LIBELLES_IMPORTANCE,
    RANG_IMPORTANCE,
    Chambre,
    CouleurImportance,
    Evenement,
    EvenementChambre,
    ImportanceEvenement,
)
from ma_receptionniste.tenant import exiger_hotel_id

_MOTIF_COULEUR_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")


class EvenementInvalide(ValueError):
    """Un événement ou un réglage d'importance est refusé."""


def _exiger_dates(date_debut: date, date_fin: date) -> tuple[date, date]:
    if (
        not isinstance(date_debut, date)
        or isinstance(date_debut, datetime)
        or not isinstance(date_fin, date)
        or isinstance(date_fin, datetime)
    ):
        raise EvenementInvalide("Renseignez deux dates valides")
    if date_fin < date_debut:
        raise EvenementInvalide("La date de fin doit être égale ou postérieure à la date de début")
    return date_debut, date_fin


def _exiger_importance(importance: ImportanceEvenement | str) -> ImportanceEvenement:
    try:
        return ImportanceEvenement(str(importance))
    except ValueError as erreur:
        raise EvenementInvalide("L'importance sélectionnée est invalide") from erreur


def _exiger_couleur(couleur: str | None) -> str:
    propre = (couleur or "").strip().lower()
    if not _MOTIF_COULEUR_HEX.match(propre):
        raise EvenementInvalide("La couleur doit être au format #RRGGBB")
    return propre


def _exiger_chambres(
    session: Session,
    chambres_ids: Iterable[int],
    *,
    toutes_chambres: bool,
) -> list[Chambre]:
    if toutes_chambres:
        return []
    ids_uniques: list[int] = []
    vus: set[int] = set()
    for identifiant in chambres_ids:
        if isinstance(identifiant, bool) or not isinstance(identifiant, int) or identifiant <= 0:
            raise EvenementInvalide("Une chambre sélectionnée est invalide")
        if identifiant not in vus:
            vus.add(identifiant)
            ids_uniques.append(identifiant)
    if not ids_uniques:
        raise EvenementInvalide("Sélectionnez au moins une chambre ou cochez « Toutes les chambres »")
    chambres = list(session.exec(select(Chambre).where(Chambre.id.in_(ids_uniques))).all())
    if len(chambres) != len(ids_uniques):
        raise EvenementInvalide("Une chambre sélectionnée est introuvable")
    chambres.sort(key=lambda chambre: (chambre.position, chambre.nom, chambre.id or 0))
    return chambres


def couleurs_et_libelles_importance_en_session(
    session: Session,
) -> tuple[dict[ImportanceEvenement, str], dict[ImportanceEvenement, str]]:
    couleurs = {importance: COULEURS_IMPORTANCE_PAR_DEFAUT[importance.value] for importance in ImportanceEvenement}
    libelles = LIBELLES_IMPORTANCE.copy()
    for ligne in session.exec(select(CouleurImportance)):
        try:
            code = ImportanceEvenement(str(ligne.code))
        except ValueError:
            continue
        if _MOTIF_COULEUR_HEX.match(ligne.couleur or ""):
            couleurs[code] = ligne.couleur.lower()
        if ligne.libelle:
            libelles[code] = ligne.libelle
    return couleurs, libelles


def couleurs_importance_en_session(session: Session) -> dict[ImportanceEvenement, str]:
    couleurs, _ = couleurs_et_libelles_importance_en_session(session)
    return couleurs


def _libelles_importance_en_session(session: Session) -> dict[ImportanceEvenement, str]:
    _, libelles = couleurs_et_libelles_importance_en_session(session)
    return libelles


def lister_couleurs_importance() -> list[dict]:
    with get_session() as session:
        couleurs = couleurs_importance_en_session(session)
        libelles = _libelles_importance_en_session(session)
    return [
        {
            "code": importance,
            "libelle": libelles[importance],
            "couleur": couleurs[importance],
            "couleur_defaut": COULEURS_IMPORTANCE_PAR_DEFAUT[importance.value],
        }
        for importance in ImportanceEvenement
    ]


def modifier_couleur_importance(code: ImportanceEvenement | str, couleur: str) -> bool:
    return modifier_importance(code, couleur)


def modifier_importance(code: ImportanceEvenement | str, couleur: str, *, libelle: str | None = None) -> bool:
    importance = _exiger_importance(code)
    couleur = _exiger_couleur(couleur)
    if libelle is not None:
        libelle = libelle.strip()
        if not libelle:
            raise EvenementInvalide("Renseignez un nom pour ce niveau d’importance")
    hotel_id = exiger_hotel_id()
    with get_session(hotel_id) as session:
        ligne = session.get(CouleurImportance, (hotel_id, importance.value))
        couleur_actuelle = (ligne.couleur if ligne else None) or ""
        if not _MOTIF_COULEUR_HEX.match(couleur_actuelle):
            couleur_actuelle = COULEURS_IMPORTANCE_PAR_DEFAUT[importance.value]
        libelle_actuel = (ligne.libelle if ligne else None) or LIBELLES_IMPORTANCE[importance]
        modifie = couleur_actuelle.lower() != couleur or (libelle is not None and libelle != libelle_actuel)
        if ligne is None:
            session.add(CouleurImportance(hotel_id=hotel_id, code=importance, couleur=couleur, libelle=libelle))
        elif modifie:
            ligne.couleur = couleur
            if libelle is not None:
                ligne.libelle = libelle
        session.commit()
        return modifie


def creer_evenement(
    *,
    date_debut: date,
    date_fin: date,
    importance: ImportanceEvenement | str,
    note: str = "",
    bloquer_reservations: bool = False,
    chambres_ids: Iterable[int] = (),
    toutes_chambres: bool = False,
) -> int:
    debut, fin = _exiger_dates(date_debut, date_fin)
    niveau = _exiger_importance(importance)
    note_propre = (note or "").strip()
    toutes = bool(toutes_chambres)
    bloquer = bool(bloquer_reservations)
    with get_session() as session:
        chambres = _exiger_chambres(session, chambres_ids, toutes_chambres=toutes)
        evenement = Evenement(
            date_debut=debut,
            date_fin=fin,
            importance=niveau,
            note=note_propre,
            bloquer_reservations=bloquer,
            toutes_chambres=toutes,
        )
        evenement.chambres = chambres
        session.add(evenement)
        session.commit()
        assert evenement.id is not None
        evenement_id = evenement.id
    if bloquer:
        signaler_modification_disponibilites(debut, fin + timedelta(days=1))
    return evenement_id


def modifier_evenement(
    evenement_id: int,
    *,
    date_debut: date,
    date_fin: date,
    importance: ImportanceEvenement | str,
    note: str = "",
    bloquer_reservations: bool = False,
    chambres_ids: Iterable[int] = (),
    toutes_chambres: bool = False,
) -> bool:
    debut, fin = _exiger_dates(date_debut, date_fin)
    niveau = _exiger_importance(importance)
    note_propre = (note or "").strip()
    toutes = bool(toutes_chambres)
    bloquer = bool(bloquer_reservations)
    with get_session() as session:
        evenement = session.exec(
            select(Evenement).options(selectinload(Evenement.chambres)).where(Evenement.id == evenement_id)
        ).first()
        if evenement is None:
            raise EvenementInvalide("Cet événement est introuvable")
        chambres = _exiger_chambres(session, chambres_ids, toutes_chambres=toutes)
        ids_actuels = {chambre.id for chambre in evenement.chambres}
        ids_nouveaux = {chambre.id for chambre in chambres}
        if (
            evenement.date_debut == debut
            and evenement.date_fin == fin
            and ImportanceEvenement(str(evenement.importance)) == niveau
            and evenement.note == note_propre
            and bool(evenement.bloquer_reservations) == bloquer
            and bool(evenement.toutes_chambres) == toutes
            and ids_actuels == ids_nouveaux
        ):
            return False
        ancien_debut = evenement.date_debut
        ancienne_fin = evenement.date_fin
        ancien_bloquer = bool(evenement.bloquer_reservations)
        evenement.date_debut = debut
        evenement.date_fin = fin
        evenement.importance = niveau
        evenement.note = note_propre
        evenement.bloquer_reservations = bloquer
        evenement.toutes_chambres = toutes
        evenement.chambres = chambres
        session.add(evenement)
        session.commit()
    if ancien_bloquer:
        signaler_modification_disponibilites(ancien_debut, ancienne_fin + timedelta(days=1))
    if bloquer:
        signaler_modification_disponibilites(debut, fin + timedelta(days=1))
    return True


def supprimer_evenement(evenement_id: int) -> None:
    with get_session() as session:
        evenement = session.get(Evenement, evenement_id)
        if evenement is None:
            raise EvenementInvalide("Cet événement est introuvable")
        debut = evenement.date_debut
        fin = evenement.date_fin
        bloquer = bool(evenement.bloquer_reservations)
        session.delete(evenement)
        session.commit()
    if bloquer:
        signaler_modification_disponibilites(debut, fin + timedelta(days=1))


def _evenement_dict_depuis_chambres(
    evenement: Evenement,
    couleurs: Mapping[ImportanceEvenement, str],
    libelles: Mapping[ImportanceEvenement, str],
    chambres_ids: list[int],
    chambres_noms: list[str],
) -> dict:
    niveau = ImportanceEvenement(str(evenement.importance))
    return {
        "id": evenement.id,
        "date_debut": evenement.date_debut,
        "date_fin": evenement.date_fin,
        "importance": niveau,
        "importance_label": libelles[niveau],
        "rang": RANG_IMPORTANCE[niveau],
        "couleur": couleurs[niveau],
        "note": evenement.note,
        "bloquer_reservations": bool(evenement.bloquer_reservations),
        "toutes_chambres": bool(evenement.toutes_chambres),
        "chambres_ids": chambres_ids,
        "chambres_noms": chambres_noms,
    }


def _evenement_dict(
    evenement: Evenement,
    couleurs: Mapping[ImportanceEvenement, str],
    libelles: Mapping[ImportanceEvenement, str],
) -> dict:
    chambres_triees = sorted(evenement.chambres, key=lambda c: (c.position, c.nom, c.id or 0))
    return _evenement_dict_depuis_chambres(
        evenement,
        couleurs,
        libelles,
        [chambre.id for chambre in chambres_triees if chambre.id is not None],
        [chambre.nom for chambre in chambres_triees],
    )


def lister_evenements() -> list[dict]:
    with get_session() as session:
        couleurs, libelles = couleurs_et_libelles_importance_en_session(session)
        evenements = session.exec(
            select(Evenement)
            .options(selectinload(Evenement.chambres))
            .order_by(Evenement.date_debut.desc(), Evenement.date_fin.desc(), Evenement.id.desc())
        ).all()
        return [_evenement_dict(evenement, couleurs, libelles) for evenement in evenements]


def jours_evenement_entre(debut_ev: date, fin_ev_incluse: date, debut_fenetre: date, fin_fenetre: date) -> list[date]:
    """Jours de [debut_ev, fin_ev_incluse] visibles dans la fenêtre [debut_fenetre, fin_fenetre)."""
    jour = max(debut_ev, debut_fenetre)
    borne = min(fin_ev_incluse + timedelta(days=1), fin_fenetre)
    jours: list[date] = []
    while jour < borne:
        jours.append(jour)
        jour += timedelta(days=1)
    return jours


def evenements_visibles_en_session(
    session: Session,
    debut: date,
    fin: date,
    *,
    couleurs: Mapping[ImportanceEvenement, str] | None = None,
    libelles: Mapping[ImportanceEvenement, str] | None = None,
    chambres_par_id: Mapping[int, Mapping] | None = None,
) -> list[dict]:
    if fin <= debut:
        return []
    if couleurs is None or libelles is None:
        couleurs_lues, libelles_lues = couleurs_et_libelles_importance_en_session(session)
        palette = couleurs_lues if couleurs is None else couleurs
        libelles_map = libelles_lues if libelles is None else libelles
    else:
        palette = couleurs
        libelles_map = libelles

    requete = (
        select(Evenement)
        .where(Evenement.date_debut < fin)
        .where(Evenement.date_fin >= debut)
        .order_by(Evenement.date_debut, Evenement.id)
    )
    if chambres_par_id is None:
        evenements = list(session.exec(requete.options(selectinload(Evenement.chambres))).all())
        visibles: list[dict] = []
        for evenement in evenements:
            ligne = _evenement_dict(evenement, palette, libelles_map)
            ligne["jours"] = jours_evenement_entre(evenement.date_debut, evenement.date_fin, debut, fin)
            visibles.append(ligne)
        return visibles

    evenements = list(session.exec(requete).all())
    if not evenements:
        return []
    ids_cibles = [ev.id for ev in evenements if not ev.toutes_chambres and ev.id is not None]
    chambres_par_ev: dict[int, list[Mapping]] = {}
    if ids_cibles:
        for ev_id, ch_id in session.exec(
            select(EvenementChambre.evenement_id, EvenementChambre.chambre_id).where(
                EvenementChambre.evenement_id.in_(ids_cibles)
            )
        ):
            chambre = chambres_par_id.get(ch_id)
            if chambre is not None:
                chambres_par_ev.setdefault(ev_id, []).append(chambre)
    visibles = []
    for evenement in evenements:
        if evenement.toutes_chambres:
            chambres_ids: list[int] = []
            chambres_noms: list[str] = []
        else:
            triees = sorted(
                chambres_par_ev.get(evenement.id or 0, ()),
                key=lambda c: (c["position"], c["nom"], c["id"]),
            )
            chambres_ids = [int(c["id"]) for c in triees]
            chambres_noms = [str(c["nom"]) for c in triees]
        ligne = _evenement_dict_depuis_chambres(evenement, palette, libelles_map, chambres_ids, chambres_noms)
        ligne["jours"] = jours_evenement_entre(evenement.date_debut, evenement.date_fin, debut, fin)
        visibles.append(ligne)
    return visibles


def evenements_chambre_periode_en_session(
    session: Session,
    chambre_id: int,
    debut: date,
    fin: date,
) -> list[dict]:
    """Événements affectant une chambre donnée sur au moins une nuit de [debut, fin)."""
    if fin <= debut:
        return []
    couleurs, libelles = couleurs_et_libelles_importance_en_session(session)
    requete = (
        select(Evenement)
        .where(Evenement.date_debut < fin)
        .where(Evenement.date_fin >= debut)
        .where(
            sa.or_(
                Evenement.toutes_chambres.is_(True),
                select(EvenementChambre.evenement_id)
                .where(
                    EvenementChambre.evenement_id == Evenement.id,
                    EvenementChambre.chambre_id == chambre_id,
                )
                .exists(),
            )
        )
    )
    resultat: list[dict] = []
    for evenement in session.exec(requete):
        niveau = ImportanceEvenement(str(evenement.importance))
        resultat.append(
            {
                "id": evenement.id,
                "date_debut": evenement.date_debut,
                "date_fin": evenement.date_fin,
                "importance": niveau,
                "importance_label": libelles[niveau],
                "rang": RANG_IMPORTANCE[niveau],
                "couleur": couleurs[niveau],
                "note": evenement.note,
                "bloquer_reservations": bool(evenement.bloquer_reservations),
            }
        )
    resultat.sort(key=lambda ev: (ev["rang"], ev["id"] or 0))
    return resultat
