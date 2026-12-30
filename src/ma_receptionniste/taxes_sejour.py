"""Catalogue des taxes de séjour, calcul par séjour et suivi par nuit."""

from collections.abc import Iterable, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, func, select

from ma_receptionniste.consommation_recurrente import jours_du_sejour
from ma_receptionniste.db import get_session
from ma_receptionniste.erreurs_pg import est_violation_unicite, nom_contrainte
from ma_receptionniste.models import (
    LIBELLES_STATUT_TAXE,
    Chambre,
    Historique,
    ModeCalculTaxeSejour,
    Sejour,
    SejourTaxeSejour,
    SejourTaxeSejourDate,
    StatutCollecteTaxe,
    TaxeSejour,
)
from ma_receptionniste.tenant import exiger_hotel_id

NOM_TAXE_DEFAUT = "Taxe de séjour"
INCHANGE = object()
_ESPACE_FINE = "\u202f"
_ESPACE_INSECABLE = "\u00a0"


class TaxeSejourInvalide(ValueError):
    """Une taxe de séjour, sa configuration ou son affectation au séjour est refusée."""


def _format_euros(centimes: int) -> str:
    signe = "-" if centimes < 0 else ""
    euros, reste = divmod(abs(centimes), 100)
    milliers = f"{euros:,}".replace(",", _ESPACE_FINE)
    return f"{signe}{milliers},{reste:02d}{_ESPACE_INSECABLE}€"


def _vide(valeur: str | None) -> str | None:
    if valeur is None:
        return None
    texte = " ".join(valeur.split())
    return texte or None


def _exiger_nom(nom: str | None) -> str:
    propre = _vide(nom)
    if propre is None:
        raise TaxeSejourInvalide("Le nom de la taxe de séjour est obligatoire")
    return propre


def _exiger_centimes(prix: int) -> int:
    if isinstance(prix, bool) or not isinstance(prix, int):
        raise TaxeSejourInvalide("Le tarif doit être un entier de centimes")
    if prix < 0:
        raise TaxeSejourInvalide("Le tarif ne peut pas être négatif")
    return prix


def _exiger_quantite(quantite: int) -> int:
    if isinstance(quantite, bool) or not isinstance(quantite, int) or quantite < 0:
        raise TaxeSejourInvalide("La quantité doit être un entier positif ou nul")
    return quantite


def _exiger_mode(mode: ModeCalculTaxeSejour | str) -> ModeCalculTaxeSejour:
    try:
        return mode if isinstance(mode, ModeCalculTaxeSejour) else ModeCalculTaxeSejour(str(mode))
    except ValueError as erreur:
        raise TaxeSejourInvalide("Le mode de calcul n'est pas reconnu") from erreur


def _exiger_statut(statut: StatutCollecteTaxe | str) -> StatutCollecteTaxe:
    try:
        return statut if isinstance(statut, StatutCollecteTaxe) else StatutCollecteTaxe(str(statut))
    except ValueError as erreur:
        raise TaxeSejourInvalide("Le statut de collecte n'est pas reconnu") from erreur


def _exiger_periode_validite(debut: date | None, fin: date | None) -> tuple[date | None, date | None]:
    if debut is not None and type(debut) is not date:
        raise TaxeSejourInvalide("La date de début de validité n'est pas valide")
    if fin is not None and type(fin) is not date:
        raise TaxeSejourInvalide("La date de fin de validité n'est pas valide")
    if debut is not None and fin is not None and debut > fin:
        raise TaxeSejourInvalide("La date de fin de validité doit être postérieure ou égale à la date de début")
    return debut, fin


def _exiger_id_wubook(valeur: int | str | None) -> int | None:
    if isinstance(valeur, str):
        texte = _vide(valeur)
        if texte is None:
            return None
        if texte.isascii() and texte.isdecimal():
            chiffres = texte.lstrip("0")
            if len(chiffres) <= 19:
                valeur = int(chiffres or "0")
    if valeur is None:
        return None
    if isinstance(valeur, bool) or not isinstance(valeur, int) or not 1 <= valeur <= 2**63 - 1:
        raise TaxeSejourInvalide("L'identifiant du supplément Channel Manager doit être un entier positif")
    return valeur


def _normaliser_motif(statut: StatutCollecteTaxe, motif: str | None) -> str | None:
    if statut is not StatutCollecteTaxe.exoneree:
        return None
    return _vide(motif)


def _verrouiller_taxes_sejour(session: Session, cle: str) -> None:
    hotel_id = session.info.get("hotel_id") or exiger_hotel_id()
    session.connection().execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:cle, 0))"),
        {"cle": f"taxes_sejour:{hotel_id}:{cle}"},
    )


def _nom_existe(session: Session, nom: str, exclure_id: int | None = None) -> bool:
    cible = nom.casefold()
    requete = select(TaxeSejour.id, TaxeSejour.nom)
    if exclure_id is not None:
        requete = requete.where(TaxeSejour.id != exclure_id)
    return any(existant.casefold() == cible for _, existant in session.exec(requete))


def _commit_taxe(session: Session) -> None:
    try:
        session.commit()
    except IntegrityError as erreur:
        session.rollback()
        if est_violation_unicite(erreur):
            if nom_contrainte(erreur) == "uq_taxe_sejour_hotel_wubook_addon_id":
                raise TaxeSejourInvalide(
                    "Cet identifiant de supplément Channel Manager est déjà lié à une taxe"
                ) from erreur
            raise TaxeSejourInvalide("Cette taxe de séjour existe déjà") from erreur
        raise


def _verifier_absence_chevauchement_defaut(
    session: Session,
    debut: date | None,
    fin: date | None,
    *,
    exclure_id: int | None = None,
) -> None:
    requete = select(TaxeSejour).where(TaxeSejour.actif.is_(True), TaxeSejour.par_defaut.is_(True))
    if exclure_id is not None:
        requete = requete.where(TaxeSejour.id != exclure_id)
    for existante in session.exec(requete):
        if periodes_validite_se_chevauchent(debut, fin, existante.date_debut_validite, existante.date_fin_validite):
            raise TaxeSejourInvalide(f"La période de validité chevauche la taxe par défaut « {existante.nom} »")


def _definir_dates_ligne(ligne: SejourTaxeSejour, jours: Iterable[date]) -> None:
    cible = set(jours)
    existantes = {selection.date for selection in ligne.dates}
    ligne.dates[:] = [selection for selection in ligne.dates if selection.date in cible]
    ligne.dates.extend(SejourTaxeSejourDate(date=jour) for jour in sorted(cible - existantes))


def _journaliser_taxe(
    session: Session,
    sejour: Sejour,
    user_id: int | None,
    description: str,
) -> None:
    chambre = session.get(Chambre, sejour.chambre_id)
    nom_chambre = chambre.nom if chambre is not None else str(sejour.chambre_id)
    session.add(
        Historique(
            reservation_id=sejour.reservation_id,
            user_id=user_id,
            description=f"{description} (chambre {nom_chambre})",
            date=datetime.now(UTC),
        )
    )


def montant_ligne_taxe_sejour(ligne: SejourTaxeSejour) -> int:
    if StatutCollecteTaxe(str(ligne.statut_collecte)) is not StatutCollecteTaxe.a_collecter:
        return 0
    return ligne.quantite * ligne.prix_unitaire_centimes


def montant_taxes_sejour(lignes: Iterable[SejourTaxeSejour]) -> int:
    return sum(montant_ligne_taxe_sejour(ligne) for ligne in lignes)


def quantite_taxe_pour_sejour(
    mode: ModeCalculTaxeSejour | str,
    adultes: int,
    enfants: int,
    nb_nuits: int,
) -> tuple[int, int]:
    """Retourne ``(quantite_par_nuit, quantite_totale)`` selon le mode de calcul."""
    if nb_nuits <= 0:
        return 0, 0
    mode_enum = ModeCalculTaxeSejour(str(mode))
    if mode_enum is ModeCalculTaxeSejour.par_adulte_et_nuit:
        par_nuit = max(int(adultes), 0)
        return par_nuit, par_nuit * nb_nuits
    if mode_enum is ModeCalculTaxeSejour.par_personne_et_nuit:
        par_nuit = max(int(adultes), 0) + max(int(enfants), 0)
        return par_nuit, par_nuit * nb_nuits
    return 0, 1


def est_valide_pour_jour(taxe: TaxeSejour, jour: date) -> bool:
    if taxe.date_debut_validite is not None and jour < taxe.date_debut_validite:
        return False
    if taxe.date_fin_validite is not None and jour > taxe.date_fin_validite:
        return False
    return True


def periodes_validite_se_chevauchent(
    debut_a: date | None,
    fin_a: date | None,
    debut_b: date | None,
    fin_b: date | None,
) -> bool:
    """Les bornes de validité sont inclusives ; ``None`` représente une borne ouverte."""
    if fin_a is not None and debut_b is not None and fin_a < debut_b:
        return False
    if fin_b is not None and debut_a is not None and fin_b < debut_a:
        return False
    return True


def resoudre_taxes_par_defaut_pour_nuits(
    taxes_defaut: Sequence[TaxeSejour],
    jours: Sequence[date],
) -> list[tuple[TaxeSejour, list[date]]]:
    """Associe chaque nuit à sa taxe par défaut valide et regroupe les nuits contiguës par tarif."""
    actives = sorted(
        (taxe for taxe in taxes_defaut if taxe.actif and taxe.par_defaut),
        key=lambda taxe: (taxe.date_debut_validite or date.min, taxe.id or 0),
    )
    segments: list[tuple[TaxeSejour, list[date]]] = []
    for jour in sorted(jours):
        correspondante = next((taxe for taxe in actives if est_valide_pour_jour(taxe, jour)), None)
        if correspondante is None:
            continue
        if segments and segments[-1][0].id == correspondante.id:
            segments[-1][1].append(jour)
        else:
            segments.append((correspondante, [jour]))
    return segments


def estimer_taxe_sejour_en_session(
    session: Session,
    date_debut: date,
    date_fin: date,
    adultes: int,
    enfants: int = 0,
) -> int:
    if date_fin <= date_debut:
        return 0
    jours = [date_debut + timedelta(days=ecart) for ecart in range((date_fin - date_debut).days)]
    taxes_defaut = list(
        session.exec(select(TaxeSejour).where(TaxeSejour.actif.is_(True), TaxeSejour.par_defaut.is_(True))).all()
    )
    total = 0
    for taxe, segment_jours in resoudre_taxes_par_defaut_pour_nuits(taxes_defaut, jours):
        _, quantite = quantite_taxe_pour_sejour(taxe.mode_calcul, adultes, enfants, len(segment_jours))
        total += quantite * taxe.prix_unitaire_centimes
    return total


def estimer_taxe_sejour(date_debut: date, date_fin: date, adultes: int, enfants: int = 0) -> int:
    with get_session() as session:
        return estimer_taxe_sejour_en_session(session, date_debut, date_fin, adultes, enfants)


def taxes_sejour_triees(lignes: Iterable[SejourTaxeSejour]) -> list[dict]:
    triees = sorted(
        lignes,
        key=lambda ligne: (min((selection.date for selection in ligne.dates), default=date.max), ligne.id or 0),
    )
    return [
        {
            "id": ligne.id,
            "sejour_id": ligne.sejour_id,
            "taxe_sejour_id": ligne.taxe_sejour_id,
            "libelle": ligne.libelle,
            "prix_unitaire_centimes": ligne.prix_unitaire_centimes,
            "mode_calcul": ModeCalculTaxeSejour(str(ligne.mode_calcul)),
            "quantite_par_nuit": ligne.quantite_par_nuit,
            "quantite": ligne.quantite,
            "statut_collecte": StatutCollecteTaxe(str(ligne.statut_collecte)),
            "motif_exoneration": ligne.motif_exoneration,
            "synchronisee": bool(ligne.synchronisee),
            "facture_id": ligne.facture_id,
            "dates": sorted(selection.date for selection in ligne.dates),
            "montant": montant_ligne_taxe_sejour(ligne),
        }
        for ligne in triees
    ]


def lister_taxes_sejour(*, actives_seulement: bool = False) -> list[dict]:
    with get_session() as session:
        requete = (
            select(TaxeSejour, func.count(SejourTaxeSejour.id))
            .outerjoin(SejourTaxeSejour, SejourTaxeSejour.taxe_sejour_id == TaxeSejour.id)
            .group_by(TaxeSejour.id)
        )
        if actives_seulement:
            requete = requete.where(TaxeSejour.actif.is_(True))
        lignes = session.exec(requete).all()
        resultat = [
            {
                "id": taxe.id,
                "nom": taxe.nom,
                "prix_unitaire_centimes": taxe.prix_unitaire_centimes,
                "mode_calcul": ModeCalculTaxeSejour(str(taxe.mode_calcul)),
                "date_debut_validite": taxe.date_debut_validite,
                "date_fin_validite": taxe.date_fin_validite,
                "par_defaut": bool(taxe.par_defaut),
                "actif": bool(taxe.actif),
                "wubook_addon_id": taxe.wubook_addon_id,
                "nb_lignes": int(nb_lignes),
            }
            for taxe, nb_lignes in lignes
        ]
    resultat.sort(
        key=lambda item: (
            not item["par_defaut"],
            not item["actif"],
            item["date_debut_validite"] or date.min,
            item["nom"].casefold(),
            item["id"] or 0,
        )
    )
    return resultat


def creer_taxe_sejour(
    nom: str,
    prix_unitaire_centimes: int,
    *,
    mode_calcul: ModeCalculTaxeSejour | str = ModeCalculTaxeSejour.par_adulte_et_nuit,
    date_debut_validite: date | None = None,
    date_fin_validite: date | None = None,
    par_defaut: bool = False,
    actif: bool = True,
    wubook_addon_id: int | str | None = None,
) -> int:
    propre = _exiger_nom(nom)
    prix = _exiger_centimes(prix_unitaire_centimes)
    mode = _exiger_mode(mode_calcul)
    debut, fin = _exiger_periode_validite(date_debut_validite, date_fin_validite)
    addon_id = _exiger_id_wubook(wubook_addon_id)
    par_defaut_bool = bool(par_defaut)
    actif_bool = bool(actif)
    if par_defaut_bool and not actif_bool:
        raise TaxeSejourInvalide("Une taxe désactivée ne peut pas être définie par défaut")

    with get_session() as session:
        if _nom_existe(session, propre):
            raise TaxeSejourInvalide("Cette taxe de séjour existe déjà")
        if par_defaut_bool:
            _verifier_absence_chevauchement_defaut(session, debut, fin)
        taxe = TaxeSejour(
            nom=propre,
            prix_unitaire_centimes=prix,
            mode_calcul=mode,
            date_debut_validite=debut,
            date_fin_validite=fin,
            par_defaut=par_defaut_bool,
            actif=actif_bool,
            wubook_addon_id=addon_id,
        )
        session.add(taxe)
        _commit_taxe(session)
        assert taxe.id is not None
        return taxe.id


def modifier_taxe_sejour(
    taxe_id: int,
    nom: str,
    prix_unitaire_centimes: int,
    *,
    mode_calcul: ModeCalculTaxeSejour | str = ModeCalculTaxeSejour.par_adulte_et_nuit,
    date_debut_validite: Any = INCHANGE,
    date_fin_validite: Any = INCHANGE,
    par_defaut: bool | None = None,
    wubook_addon_id: Any = INCHANGE,
) -> bool:
    propre = _exiger_nom(nom)
    prix = _exiger_centimes(prix_unitaire_centimes)
    mode = _exiger_mode(mode_calcul)
    with get_session() as session:
        taxe = session.get(TaxeSejour, taxe_id)
        if taxe is None:
            raise TaxeSejourInvalide("Cette taxe de séjour est introuvable")
        debut = taxe.date_debut_validite if date_debut_validite is INCHANGE else date_debut_validite
        fin = taxe.date_fin_validite if date_fin_validite is INCHANGE else date_fin_validite
        debut, fin = _exiger_periode_validite(debut, fin)
        voulu_defaut = bool(taxe.par_defaut) if par_defaut is None else bool(par_defaut)
        if voulu_defaut and not taxe.actif:
            raise TaxeSejourInvalide("Réactivez cette taxe avant de la définir par défaut")
        addon_id = taxe.wubook_addon_id if wubook_addon_id is INCHANGE else _exiger_id_wubook(wubook_addon_id)
        if (
            taxe.nom == propre
            and taxe.prix_unitaire_centimes == prix
            and ModeCalculTaxeSejour(str(taxe.mode_calcul)) is mode
            and taxe.date_debut_validite == debut
            and taxe.date_fin_validite == fin
            and bool(taxe.par_defaut) == voulu_defaut
            and taxe.wubook_addon_id == addon_id
        ):
            return False
        if taxe.nom.casefold() != propre.casefold() and _nom_existe(session, propre, exclure_id=taxe_id):
            raise TaxeSejourInvalide("Cette taxe de séjour existe déjà")
        if voulu_defaut:
            _verifier_absence_chevauchement_defaut(session, debut, fin, exclure_id=taxe_id)
        taxe.nom = propre
        taxe.prix_unitaire_centimes = prix
        taxe.mode_calcul = mode
        taxe.date_debut_validite = debut
        taxe.date_fin_validite = fin
        taxe.par_defaut = voulu_defaut
        taxe.wubook_addon_id = addon_id
        session.add(taxe)
        _commit_taxe(session)
        return True


def definir_taxe_sejour_active(taxe_id: int, actif: bool) -> bool:
    with get_session() as session:
        taxe = session.get(TaxeSejour, taxe_id)
        if taxe is None:
            raise TaxeSejourInvalide("Cette taxe de séjour est introuvable")
        voulu = bool(actif)
        if bool(taxe.actif) == voulu:
            return False
        taxe.actif = voulu
        if not voulu:
            taxe.par_defaut = False
        session.add(taxe)
        session.commit()
        return True


def supprimer_taxe_sejour(taxe_id: int) -> None:
    with get_session() as session:
        taxe = session.get(TaxeSejour, taxe_id)
        if taxe is None:
            raise TaxeSejourInvalide("Cette taxe de séjour est introuvable")
        session.delete(taxe)
        session.commit()


def _creer_ligne_synchronisee(
    session: Session,
    sejour: Sejour,
    taxe: TaxeSejour,
    segment_jours: Sequence[date],
) -> SejourTaxeSejour:
    qte_nuit, qte = quantite_taxe_pour_sejour(taxe.mode_calcul, sejour.adultes, sejour.enfants, len(segment_jours))
    ligne = SejourTaxeSejour(
        sejour_id=sejour.id,
        taxe_sejour_id=taxe.id,
        libelle=taxe.nom,
        prix_unitaire_centimes=taxe.prix_unitaire_centimes,
        mode_calcul=ModeCalculTaxeSejour(str(taxe.mode_calcul)),
        quantite_par_nuit=qte_nuit,
        quantite=qte,
        statut_collecte=StatutCollecteTaxe.a_collecter,
        synchronisee=True,
    )
    _definir_dates_ligne(ligne, segment_jours)
    session.add(ligne)
    return ligne


def _mettre_a_jour_ligne_synchronisee(
    session: Session,
    ligne: SejourTaxeSejour,
    sejour: Sejour,
    segment_jours: Sequence[date],
) -> None:
    _definir_dates_ligne(ligne, segment_jours)
    qte_nuit, qte = quantite_taxe_pour_sejour(ligne.mode_calcul, sejour.adultes, sejour.enfants, len(segment_jours))
    ligne.quantite_par_nuit = qte_nuit
    ligne.quantite = qte
    session.add(ligne)


def synchroniser_taxes_sejour_en_session(
    session: Session,
    sejour: Sejour,
    *,
    nouveau: bool = False,
    forcer: bool = False,
) -> None:
    """Aligne les lignes de taxe d'un séjour sur les taxes par défaut et les occupants du séjour."""
    if sejour.id is None:
        session.flush()
    jours = jours_du_sejour(sejour)
    existantes = list(session.exec(select(SejourTaxeSejour).where(SejourTaxeSejour.sejour_id == sejour.id)).all())
    taxes_defaut = list(
        session.exec(select(TaxeSejour).where(TaxeSejour.actif.is_(True), TaxeSejour.par_defaut.is_(True))).all()
    )
    segments = resoudre_taxes_par_defaut_pour_nuits(taxes_defaut, jours)

    if forcer or nouveau:
        if forcer:
            for ligne in existantes:
                if ligne.facture_id is None:
                    session.delete(ligne)
            session.flush()
        elif existantes:
            return
        for taxe, segment_jours in segments:
            _creer_ligne_synchronisee(session, sejour, taxe, segment_jours)
        return

    dates_facturees = {
        selection.date for ligne in existantes if ligne.facture_id is not None for selection in ligne.dates
    }
    jours_non_factures = [jour for jour in jours if jour not in dates_facturees]
    segments_non_factures = resoudre_taxes_par_defaut_pour_nuits(taxes_defaut, jours_non_factures)
    jours_set = set(jours)
    manuelles = [ligne for ligne in existantes if not ligne.synchronisee and ligne.facture_id is None]
    synchronisees = [ligne for ligne in existantes if ligne.synchronisee and ligne.facture_id is None]

    for ligne in manuelles:
        conservees = [selection.date for selection in ligne.dates if selection.date in jours_set]
        _definir_dates_ligne(ligne, conservees)
        if ModeCalculTaxeSejour(str(ligne.mode_calcul)) is not ModeCalculTaxeSejour.forfait_sejour:
            ligne.quantite = ligne.quantite_par_nuit * len(ligne.dates)
        session.add(ligne)

    if not synchronisees:
        return

    existante_par_taxe: dict[int, SejourTaxeSejour] = {}
    for ligne in synchronisees:
        if ligne.taxe_sejour_id is not None and ligne.taxe_sejour_id not in existante_par_taxe:
            existante_par_taxe[ligne.taxe_sejour_id] = ligne

    utilisees: set[int] = set()
    for taxe, segment_jours in segments_non_factures:
        existante = existante_par_taxe.get(taxe.id) if taxe.id is not None else None
        if existante is not None:
            utilisees.add(id(existante))
            _mettre_a_jour_ligne_synchronisee(session, existante, sejour, segment_jours)
        elif len(synchronisees) == 1 and len(segments_non_factures) == 1:
            candidate = synchronisees[0]
            taxe_origine = (
                session.get(TaxeSejour, candidate.taxe_sejour_id) if candidate.taxe_sejour_id is not None else None
            )
            if taxe_origine is None or all(est_valide_pour_jour(taxe_origine, jour) for jour in segment_jours):
                utilisees.add(id(candidate))
                _mettre_a_jour_ligne_synchronisee(session, candidate, sejour, segment_jours)
            else:
                _creer_ligne_synchronisee(session, sejour, taxe, segment_jours)
        else:
            _creer_ligne_synchronisee(session, sejour, taxe, segment_jours)

    for ligne in synchronisees:
        if id(ligne) in utilisees:
            continue
        if not segments_non_factures and not taxes_defaut and len(synchronisees) == 1:
            _mettre_a_jour_ligne_synchronisee(session, ligne, sejour, jours_non_factures)
        else:
            session.delete(ligne)


def _exiger_dates_du_sejour(dates: Iterable[date], jours_valides: set[date]) -> list[date]:
    selection: list[date] = []
    for jour in dates:
        if type(jour) is not date:
            raise TaxeSejourInvalide("Une date sélectionnée n'est pas valide")
        if jour not in jours_valides:
            raise TaxeSejourInvalide("Une date sélectionnée ne fait pas partie du séjour")
        selection.append(jour)
    return sorted(set(selection))


def ajouter_taxe_sejour_au_sejour(
    sejour_id: int,
    taxe_sejour_id: int,
    *,
    statut_collecte: StatutCollecteTaxe | str = StatutCollecteTaxe.a_collecter,
    motif_exoneration: str | None = None,
    prix_unitaire_centimes: int | None = None,
    quantite_par_nuit: int | None = None,
    quantite: int | None = None,
    dates: Iterable[date] | None = None,
    user_id: int | None = None,
) -> int:
    statut = _exiger_statut(statut_collecte)
    motif = _normaliser_motif(statut, motif_exoneration)
    with get_session() as session:
        _verrouiller_taxes_sejour(session, f"sejour:{sejour_id}")
        sejour = session.get(Sejour, sejour_id)
        if sejour is None:
            raise TaxeSejourInvalide("Ce séjour est introuvable")
        taxe = session.get(TaxeSejour, taxe_sejour_id)
        if taxe is None:
            raise TaxeSejourInvalide("Cette taxe de séjour est introuvable")
        if not taxe.actif:
            raise TaxeSejourInvalide("Cette taxe de séjour est désactivée")
        prix = (
            taxe.prix_unitaire_centimes if prix_unitaire_centimes is None else _exiger_centimes(prix_unitaire_centimes)
        )
        jours_sejour = jours_du_sejour(sejour)
        if dates is None:
            jours_choisis = [jour for jour in jours_sejour if est_valide_pour_jour(taxe, jour)] or list(jours_sejour)
        else:
            jours_choisis = _exiger_dates_du_sejour(dates, set(jours_sejour))
        mode = ModeCalculTaxeSejour(str(taxe.mode_calcul))
        defaut_nuit, defaut_qte = quantite_taxe_pour_sejour(mode, sejour.adultes, sejour.enfants, len(jours_choisis))
        if mode is ModeCalculTaxeSejour.forfait_sejour:
            qte_nuit = 0
            qte = defaut_qte if quantite is None else _exiger_quantite(quantite)
        else:
            qte_nuit = defaut_nuit if quantite_par_nuit is None else _exiger_quantite(quantite_par_nuit)
            qte = qte_nuit * len(jours_choisis) if quantite is None else _exiger_quantite(quantite)

        ligne = SejourTaxeSejour(
            sejour_id=sejour_id,
            taxe_sejour_id=taxe.id,
            libelle=taxe.nom,
            prix_unitaire_centimes=prix,
            mode_calcul=mode,
            quantite_par_nuit=qte_nuit,
            quantite=qte,
            statut_collecte=statut,
            motif_exoneration=motif,
            synchronisee=False,
        )
        _definir_dates_ligne(ligne, jours_choisis)
        session.add(ligne)
        session.flush()
        _journaliser_taxe(
            session,
            sejour,
            user_id,
            f"Taxe de séjour ajoutée : {ligne.libelle} ({LIBELLES_STATUT_TAXE[statut]}, "
            f"{_format_euros(montant_ligne_taxe_sejour(ligne))})",
        )
        session.commit()
        assert ligne.id is not None
        return ligne.id


def modifier_taxe_sejour_du_sejour(
    ligne_id: int,
    *,
    prix_unitaire_centimes: Any = INCHANGE,
    quantite_par_nuit: Any = INCHANGE,
    quantite: Any = INCHANGE,
    dates: Any = INCHANGE,
    statut_collecte: Any = INCHANGE,
    motif_exoneration: Any = INCHANGE,
    libelle: Any = INCHANGE,
    user_id: int | None = None,
) -> bool:
    with get_session() as session:
        _verrouiller_taxes_sejour(session, f"ligne:{ligne_id}")
        ligne = session.get(SejourTaxeSejour, ligne_id)
        if ligne is None:
            raise TaxeSejourInvalide("Cette ligne de taxe de séjour est introuvable")
        if ligne.facture_id is not None:
            raise TaxeSejourInvalide(
                "Cette taxe de séjour est déjà facturée. Annulez la facture par un avoir avant de la modifier."
            )
        sejour = session.get(Sejour, ligne.sejour_id)
        if sejour is None:
            raise TaxeSejourInvalide("Ce séjour est introuvable")
        jours_valides = set(jours_du_sejour(sejour))
        nouveau_libelle = ligne.libelle if libelle is INCHANGE else _exiger_nom(libelle)
        nouveau_prix = (
            ligne.prix_unitaire_centimes
            if prix_unitaire_centimes is INCHANGE
            else _exiger_centimes(prix_unitaire_centimes)
        )
        nouveau_statut = (
            StatutCollecteTaxe(str(ligne.statut_collecte))
            if statut_collecte is INCHANGE
            else _exiger_statut(statut_collecte)
        )
        brut_motif = ligne.motif_exoneration if motif_exoneration is INCHANGE else motif_exoneration
        nouveau_motif = _normaliser_motif(nouveau_statut, brut_motif)
        anciennes_dates = sorted(selection.date for selection in ligne.dates)
        nouvelles_dates = anciennes_dates if dates is INCHANGE else _exiger_dates_du_sejour(dates, jours_valides)
        mode = ModeCalculTaxeSejour(str(ligne.mode_calcul))
        if mode is ModeCalculTaxeSejour.forfait_sejour:
            nouvelle_qte_nuit = 0
            nouvelle_qte = ligne.quantite if quantite is INCHANGE else _exiger_quantite(quantite)
        else:
            nouvelle_qte_nuit = (
                ligne.quantite_par_nuit if quantite_par_nuit is INCHANGE else _exiger_quantite(quantite_par_nuit)
            )
            if quantite is INCHANGE or quantite_par_nuit is not INCHANGE or dates is not INCHANGE:
                nouvelle_qte = nouvelle_qte_nuit * len(nouvelles_dates)
            else:
                nouvelle_qte = _exiger_quantite(quantite)

        if (
            ligne.libelle == nouveau_libelle
            and ligne.prix_unitaire_centimes == nouveau_prix
            and StatutCollecteTaxe(str(ligne.statut_collecte)) is nouveau_statut
            and ligne.motif_exoneration == nouveau_motif
            and ligne.quantite_par_nuit == nouvelle_qte_nuit
            and ligne.quantite == nouvelle_qte
            and anciennes_dates == nouvelles_dates
        ):
            return False

        ligne.libelle = nouveau_libelle
        ligne.prix_unitaire_centimes = nouveau_prix
        ligne.statut_collecte = nouveau_statut
        ligne.motif_exoneration = nouveau_motif
        ligne.quantite_par_nuit = nouvelle_qte_nuit
        ligne.quantite = nouvelle_qte
        ligne.synchronisee = False
        _definir_dates_ligne(ligne, nouvelles_dates)
        session.add(ligne)
        detail = f"{LIBELLES_STATUT_TAXE[nouveau_statut]}, {_format_euros(montant_ligne_taxe_sejour(ligne))}"
        if nouveau_motif:
            detail += f" — {nouveau_motif}"
        _journaliser_taxe(session, sejour, user_id, f"Taxe de séjour modifiée : {ligne.libelle} ({detail})")
        session.commit()
        return True


def supprimer_taxe_sejour_du_sejour(ligne_id: int, user_id: int | None = None) -> None:
    with get_session() as session:
        _verrouiller_taxes_sejour(session, f"ligne:{ligne_id}")
        ligne = session.get(SejourTaxeSejour, ligne_id)
        if ligne is None:
            raise TaxeSejourInvalide("Cette ligne de taxe de séjour est introuvable")
        if ligne.facture_id is not None:
            raise TaxeSejourInvalide(
                "Cette taxe de séjour est déjà facturée. Annulez la facture par un avoir avant de la supprimer."
            )
        sejour = session.get(Sejour, ligne.sejour_id)
        if sejour is not None:
            _journaliser_taxe(
                session,
                sejour,
                user_id,
                f"Taxe de séjour supprimée : {ligne.libelle} ({_format_euros(montant_ligne_taxe_sejour(ligne))})",
            )
        session.delete(ligne)
        session.commit()


def resynchroniser_taxes_sejour(sejour_id: int, user_id: int | None = None) -> None:
    with get_session() as session:
        _verrouiller_taxes_sejour(session, f"sejour:{sejour_id}")
        sejour = session.get(Sejour, sejour_id)
        if sejour is None:
            raise TaxeSejourInvalide("Ce séjour est introuvable")
        if any(ligne.facture_id is not None for ligne in sejour.taxes_sejour):
            raise TaxeSejourInvalide(
                "Une taxe de séjour de ce séjour est déjà facturée. Annulez la facture par un avoir avant."
            )
        synchroniser_taxes_sejour_en_session(session, sejour, forcer=True)
        session.flush()
        lignes = list(session.exec(select(SejourTaxeSejour).where(SejourTaxeSejour.sejour_id == sejour_id)).all())
        _journaliser_taxe(
            session,
            sejour,
            user_id,
            f"Taxe de séjour recalculée par défaut ({_format_euros(montant_taxes_sejour(lignes))})",
        )
        session.commit()
