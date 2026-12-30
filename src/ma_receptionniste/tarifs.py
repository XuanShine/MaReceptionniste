"""Prix par jour, plans tarifaires et variations entre chambres, gérés ici puis comparés à WuBook.

Un plan journalier porte un prix par chambre et par jour. Un plan virtuel n'a pas de prix propre : il applique une
variation à un autre plan. De la même façon, une chambre peut suivre le prix d'une autre chambre, à une variation près ;
les prix obtenus sont alors enregistrés comme les autres et un jour peut faire exception.

Les échanges avec le serveur sont dans `tarifs_wubook`.
"""

import re
import statistics
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta
from enum import StrEnum
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlmodel import Session, select

from ma_receptionniste.db import get_session
from ma_receptionniste.facturation import aujourd_hui_hotel
from ma_receptionniste.models import (
    ChambreTarif,
    Hotel,
    PlanTarifaire,
    PrixJournalier,
    TypePlanTarifaire,
    VariationChambre,
)
from ma_receptionniste.tenant import exiger_hotel_id

PRIX_MINI_CENTIMES = 100
PRIX_MAXI_CENTIMES = 9_999_900
LONGUEUR_NOM_PLAN = 100
HORIZON_MAXI_JOURS = 730

_ESPACE_INSECABLE = "\u00a0"
_SAISIE = re.compile(r"(?P<signe>[+-]?)(?P<nombre>\d{1,5}(?:[.,]\d{1,2})?)(?P<unite>[€%]?)")


class TarifInvalide(ValueError):
    """La saisie ou l'action demandée sur un tarif est refusée."""


class Origine(StrEnum):
    """Côté où une valeur a changé depuis la dernière fois où elle était identique des deux côtés."""

    ici = "ici"
    wubook = "wubook"
    deux = "deux"


def origine_ecart(ici: Any, reference: Any, wubook: Any) -> Origine | None:
    if ici == wubook:
        return None
    if reference is None or reference == wubook:
        return Origine.ici
    return Origine.wubook if reference == ici else Origine.deux


# Montants et variations


def format_montant(centimes: int) -> str:
    """Montant sans devise ni décimales inutiles : 85 ou 85,50."""
    euros, reste = divmod(abs(centimes), 100)
    texte = f"{euros},{reste:02d}" if reste else str(euros)
    return f"-{texte}" if centimes < 0 else texte


@dataclass(frozen=True, slots=True)
class Variation:
    """Écart signé avec un prix de référence, en centièmes d'euro ou de pour cent."""

    valeur: int
    pourcent: bool = False

    def __str__(self) -> str:
        signe = "" if self.valeur < 0 else "+"
        return f"{signe}{format_montant(self.valeur)}{_ESPACE_INSECABLE}{'%' if self.pourcent else '€'}"

    def appliquer(self, centimes: int) -> int:
        if not self.pourcent:
            return max(centimes + self.valeur, 0)
        return max((centimes * (10_000 + self.valeur) + 5_000) // 10_000, 0)

    def retirer(self, centimes: int) -> int:
        """Prix de référence qui donne `centimes` une fois la variation appliquée."""
        if not self.pourcent:
            return centimes - self.valeur
        facteur = 10_000 + self.valeur
        return (centimes * 10_000 + facteur // 2) // facteur


def _analyser(texte: str | None) -> tuple[str, int, bool]:
    propre = "".join((texte or "").split()).replace("−", "-")
    lu = _SAISIE.fullmatch(propre)
    if lu is None:
        raise TarifInvalide("Saisissez un prix (95 ou 95,50) ou une variation (+10, -5 %)")
    euros, _, decimales = lu["nombre"].replace(",", ".").partition(".")
    return lu["signe"], int(euros) * 100 + int(decimales.ljust(2, "0")), lu["unite"] == "%"


def _variation(signe: str, valeur: int, pourcent: bool) -> Variation:
    if pourcent and signe == "-" and valeur >= 10_000:
        raise TarifInvalide("Une baisse doit rester inférieure à 100 %")
    return Variation(-valeur if signe == "-" else valeur, pourcent)


def lire_saisie(texte: str | None) -> int | Variation:
    """« 95 » est un prix, « +10 » et « -5 % » sont des variations."""
    signe, valeur, pourcent = _analyser(texte)
    if signe:
        return _variation(signe, valeur, pourcent)
    if pourcent:
        raise TarifInvalide("Précisez + ou - devant le pourcentage")
    return _exiger_prix(valeur)


def lire_variation(texte: str | None) -> Variation:
    """« -8 », « -10 % » ; sans signe, la variation est une hausse."""
    return _variation(*_analyser(texte))


def _exiger_prix(centimes: int, precision: str = "") -> int:
    if not PRIX_MINI_CENTIMES <= centimes <= PRIX_MAXI_CENTIMES:
        raise TarifInvalide(
            f"Un prix doit être compris entre {format_montant(PRIX_MINI_CENTIMES)} et "
            f"{format_montant(PRIX_MAXI_CENTIMES)} €{precision}"
        )
    return centimes


def deduire_variation(couples: Iterable[tuple[int, int]]) -> Variation | None:
    """Variation unique qui fait passer chaque premier prix au second, au centime près, si elle existe."""
    couples = [couple for couple in couples if couple[0] > 0]
    if not couples:
        return None
    # Le pourcentage se lit sur le prix le plus élevé, là où l'arrondi au centime pèse le moins.
    reference, prix = max(couples)
    for candidate in (Variation(prix - reference), Variation(round((prix - reference) * 10_000 / reference), True)):
        if all(abs(candidate.appliquer(reference) - prix) <= 1 for reference, prix in couples):
            return candidate
    return None


# Accès aux données


def periode_tarifs(session: Session) -> tuple[date, date]:
    """Premier et dernier jours gérés : d'aujourd'hui à l'horizon de synchronisation WuBook de l'hôtel."""
    debut = aujourd_hui_hotel(session)
    horizon = session.exec(select(Hotel.wubook_sync_horizon_jours).where(Hotel.id == exiger_hotel_id())).one()
    return debut, debut + timedelta(days=min(max(horizon, 1), HORIZON_MAXI_JOURS) - 1)


def chambres_tarifs(session: Session) -> list[ChambreTarif]:
    return list(session.exec(select(ChambreTarif).order_by(ChambreTarif.position, ChambreTarif.id)))


def exiger_plan(session: Session, plan_id: int, *, verrouiller: bool = True) -> PlanTarifaire:
    """Le verrou fait passer les écritures d'un même plan l'une après l'autre."""
    requete = select(PlanTarifaire).where(PlanTarifaire.id == plan_id)
    plan = session.exec(requete.with_for_update() if verrouiller else requete).first()
    if plan is None:
        raise TarifInvalide("Ce plan tarifaire n'existe plus")
    return plan


def variation_plan(plan: PlanTarifaire) -> Variation | None:
    return None if plan.variation is None else Variation(plan.variation, plan.variation_pourcent)


def ordre_de_calcul(references: Mapping[int, int]) -> list[int]:
    """Chambres qui en suivent une autre, chacune placée après celle dont elle dépend."""
    ordre: list[int] = []

    def visiter(chambre: int, en_cours: frozenset[int]) -> None:
        if chambre in en_cours:
            raise TarifInvalide("Ces chambres se suivent en boucle : l'une d'elles doit garder ses propres prix")
        if chambre in references and chambre not in ordre:
            visiter(references[chambre], en_cours | {chambre})
            ordre.append(chambre)

    for chambre in references:
        visiter(chambre, frozenset())
    return ordre


@dataclass(slots=True)
class LignePrix:
    prix: int
    reference: int | None = None
    wubook: int | None = None
    exception: bool = False


class MatricePrix:
    """Prix d'un plan journalier sur une période : modifiés en mémoire, puis écrits en une fois."""

    def __init__(self, session: Session, plan_id: int, debut: date, fin: date) -> None:
        self._session = session
        self.plan_id = plan_id
        self.jours = [debut + timedelta(days=ecart) for ecart in range((fin - debut).days + 1)]
        table = PrixJournalier
        self.lignes: dict[tuple[int, date], LignePrix] = {
            (chambre_id, jour): LignePrix(prix, reference, wubook, exception)
            for chambre_id, jour, prix, reference, wubook, exception in session.execute(
                sa.select(
                    table.chambre_id,
                    table.jour,
                    table.prix_centimes,
                    table.prix_reference_centimes,
                    table.prix_wubook_centimes,
                    table.exception,
                ).where(table.plan_id == plan_id, table.jour >= debut, table.jour <= fin)
            )
        }
        self._initiales = {cle: replace(ligne) for cle, ligne in self.lignes.items()}
        self.variations = {
            regle.chambre_id: (regle.reference_id, Variation(regle.variation, regle.variation_pourcent))
            for regle in session.exec(select(VariationChambre).where(VariationChambre.plan_id == plan_id))
        }

    def prix_derive(self, chambre_id: int, jour: date) -> int | None:
        """Prix donné par la variation de la chambre ce jour-là, si elle en suit une."""
        if chambre_id not in self.variations:
            return None
        reference_id, variation = self.variations[chambre_id]
        source = self.lignes.get((reference_id, jour))
        return None if source is None else variation.appliquer(source.prix)

    def deriver(self, *, strict: bool = True) -> None:
        """Recalcule les chambres qui en suivent une autre, sauf les jours en exception.

        Un prix hors limites est refusé. S'il découle de prix lus sur WuBook (`strict=False`), le jour garde son prix et
        devient une exception.
        """
        for chambre_id in ordre_de_calcul({chambre: regle[0] for chambre, regle in self.variations.items()}):
            for jour in self.jours:
                prix = self.prix_derive(chambre_id, jour)
                if prix is None:
                    continue
                ligne = self.lignes.get((chambre_id, jour))
                if ligne is not None and ligne.exception:
                    ligne.exception = ligne.prix != prix
                elif PRIX_MINI_CENTIMES <= prix <= PRIX_MAXI_CENTIMES:
                    if ligne is None:
                        self.lignes[chambre_id, jour] = LignePrix(prix)
                    else:
                        ligne.prix = prix
                elif strict:
                    chambre = self._session.get(ChambreTarif, chambre_id)
                    nom = chambre.nom if chambre is not None else "une chambre dérivée"
                    _exiger_prix(prix, f" : {nom} passerait à {format_montant(prix)} € le {jour:%d/%m/%Y}")
                elif ligne is not None:
                    ligne.exception = True

    def enregistrer_avec_cellules(self) -> tuple[int, set[tuple[int, date]]]:
        """Écrit les lignes modifiées et renvoie (nombre de prix changés, cellules changées)."""
        cellules_changees: set[tuple[int, date]] = set()
        valeurs = []
        for (chambre_id, jour), ligne in self.lignes.items():
            if ligne.prix == ligne.wubook:
                ligne.reference = ligne.wubook
            initiale = self._initiales.get((chambre_id, jour))
            if ligne == initiale:
                continue
            if initiale is None or initiale.prix != ligne.prix:
                cellules_changees.add((chambre_id, jour))
            valeurs.append(
                {
                    "plan_id": self.plan_id,
                    "chambre_id": chambre_id,
                    "jour": jour,
                    "prix_centimes": ligne.prix,
                    "prix_reference_centimes": ligne.reference,
                    "prix_wubook_centimes": ligne.wubook,
                    "exception": ligne.exception,
                }
            )
        if valeurs:
            ajout = insert(PrixJournalier.__table__)
            cles = ("plan_id", "chambre_id", "jour")
            remplacement = {colonne: ajout.excluded[colonne] for colonne in valeurs[0] if colonne not in cles}
            self._session.execute(ajout.on_conflict_do_update(index_elements=cles, set_=remplacement), valeurs)
        return len(cellules_changees), cellules_changees

    def enregistrer(self) -> int:
        """Écrit les lignes modifiées et renvoie le nombre de prix changés."""
        return self.enregistrer_avec_cellules()[0]


# Modification des prix


@dataclass(frozen=True, slots=True)
class CelluleModification:
    """Demande de modification d'une cellule tarifaire par prix absolu (centimes) ou saisie texte."""

    chambre_id: int
    jour: date
    prix_centimes: int | None = None
    saisie: str | None = None


@dataclass(frozen=True, slots=True)
class ResultatModificationPrix:
    """Bilan d'une écriture tarifaire locale et cellules à synchroniser vers WuBook."""

    plan_id: int
    nb_prix_modifies: int
    cellules_a_synchroniser: frozenset[tuple[int, date]]


def _cellules_a_synchroniser(
    matrice: MatricePrix,
    connues: Mapping[int, ChambreTarif],
    candidates: Iterable[tuple[int, date]],
) -> frozenset[tuple[int, date]]:
    resultat: set[tuple[int, date]] = set()
    for chambre_id, jour in candidates:
        chambre = connues.get(chambre_id)
        ligne = matrice.lignes.get((chambre_id, jour))
        if chambre is None or chambre.ancrage_wubook_id is not None or ligne is None:
            continue
        if ligne.prix != ligne.wubook:
            resultat.add((chambre_id, jour))
    return frozenset(resultat)


def _resoudre_voulu(
    prix_centimes: int | None, saisie: str | None, *, exiger_un_des_deux: bool = False
) -> int | Variation | None:
    if prix_centimes is not None and saisie is not None:
        raise TarifInvalide("Précisez soit un prix en centimes, soit une saisie texte")
    if exiger_un_des_deux and prix_centimes is None and saisie is None:
        raise TarifInvalide("Précisez soit un prix en centimes, soit une saisie texte")
    if prix_centimes is not None:
        return _exiger_prix(prix_centimes)
    return lire_saisie(saisie) if (saisie or "").strip() else None


def modifier_prix_plage(
    plan_id: int,
    chambres: Collection[int],
    debut: date,
    fin: date,
    *,
    saisie: str | None = None,
    prix_centimes: int | None = None,
    jours_semaine: Collection[int] = range(7),
    arrondir: bool = False,
) -> ResultatModificationPrix:
    """Applique un prix ou une saisie à des chambres et à des jours (fin incluse).

    « 95 » fixe le prix. « +10 » et « -5 % » partent du prix actuel ou, si la chambre en suit une autre, du prix de
    celle-ci. Une saisie vide rend la chambre à sa variation.
    """
    voulu = _resoudre_voulu(prix_centimes, saisie)
    with get_session() as session:
        plan = exiger_plan(session, plan_id)
        if plan.type_plan != TypePlanTarifaire.journalier:
            raise TarifInvalide("Les prix de ce plan ne se modifient pas jour par jour")
        if plan.a_supprimer:
            raise TarifInvalide("Ce plan tarifaire est marqué à supprimer")
        premier, dernier = periode_tarifs(session)
        if debut < premier or fin > dernier:
            raise TarifInvalide(f"Les prix se modifient du {premier:%d/%m/%Y} au {dernier:%d/%m/%Y}")
        if fin < debut:
            raise TarifInvalide("La date de fin doit suivre la date de début")
        connues = {chambre.id: chambre for chambre in chambres_tarifs(session)}
        for chambre_id in chambres:
            if chambre_id not in connues:
                raise TarifInvalide("Cette chambre n'existe plus sur le Channel Manager")
            if connues[chambre_id].ancrage_wubook_id is not None:
                raise TarifInvalide(f"Le Channel Manager calcule lui-même le prix de {connues[chambre_id].nom}")
        matrice = MatricePrix(session, plan_id, debut, fin)
        if voulu is None and any(chambre_id not in matrice.variations for chambre_id in chambres):
            raise TarifInvalide("Saisissez un prix")

        derivees = ordre_de_calcul({chambre: regle[0] for chambre, regle in matrice.variations.items()})
        cibles_appliquees: set[tuple[int, date]] = set()
        # Une chambre de référence change avant celles qui la suivent.
        for chambre_id in sorted(chambres, key=lambda chambre: derivees.index(chambre) if chambre in derivees else -1):
            for jour in matrice.jours:
                if jour.weekday() not in jours_semaine:
                    continue
                ligne = matrice.lignes.get((chambre_id, jour))
                if ligne is None:
                    if prix_centimes is None:
                        continue
                    prix = (voulu + 50) // 100 * 100 if arrondir else voulu
                    prix = _exiger_prix(prix, f" : {connues[chambre_id].nom}, le {jour:%d/%m/%Y}")
                    matrice.lignes[chambre_id, jour] = LignePrix(prix, exception=chambre_id in matrice.variations)
                    cibles_appliquees.add((chambre_id, jour))
                    continue
                if voulu is None:
                    ligne.exception = False
                    cibles_appliquees.add((chambre_id, jour))
                    continue
                if isinstance(voulu, Variation):
                    regle = matrice.variations.get(chambre_id)
                    source = matrice.lignes.get((regle[0], jour)) if regle else ligne
                    prix = voulu.appliquer((source or ligne).prix)
                else:
                    prix = voulu
                if arrondir:
                    prix = (prix + 50) // 100 * 100
                ligne.prix = _exiger_prix(prix, f" : {connues[chambre_id].nom}, le {jour:%d/%m/%Y}")
                ligne.exception = chambre_id in matrice.variations
                cibles_appliquees.add((chambre_id, jour))
            matrice.deriver()
        nb_prix, cellules_changees = matrice.enregistrer_avec_cellules()
        a_synchroniser = _cellules_a_synchroniser(matrice, connues, cellules_changees | cibles_appliquees)
        session.commit()
        return ResultatModificationPrix(
            plan_id=plan_id,
            nb_prix_modifies=nb_prix,
            cellules_a_synchroniser=a_synchroniser,
        )


def modifier_prix(
    plan_id: int,
    chambres: Collection[int],
    debut: date,
    fin: date,
    saisie: str | None,
    *,
    jours_semaine: Collection[int] = range(7),
    arrondir: bool = False,
) -> int:
    """Applique une saisie à des chambres et à des jours (fin incluse), et renvoie le nombre de prix changés.

    « 95 » fixe le prix. « +10 » et « -5 % » partent du prix actuel ou, si la chambre en suit une autre, du prix de
    celle-ci. Une saisie vide rend la chambre à sa variation.
    """
    return modifier_prix_plage(
        plan_id,
        chambres,
        debut,
        fin,
        saisie=saisie,
        jours_semaine=jours_semaine,
        arrondir=arrondir,
    ).nb_prix_modifies


def modifier_prix_cellules(
    plan_id: int,
    modifications: Sequence[CelluleModification],
    *,
    arrondir: bool = False,
) -> ResultatModificationPrix:
    """Applique une liste de modifications cellule par cellule sur un plan journalier."""
    if not modifications:
        raise TarifInvalide("Fournissez au moins une modification de prix")

    voulus: dict[tuple[int, date], int | Variation | None] = {}
    for mod in modifications:
        cle = (mod.chambre_id, mod.jour)
        if cle in voulus:
            raise TarifInvalide(f"Doublon pour la chambre {mod.chambre_id} le {mod.jour:%d/%m/%Y}")
        voulus[cle] = _resoudre_voulu(mod.prix_centimes, mod.saisie, exiger_un_des_deux=True)

    with get_session() as session:
        plan = exiger_plan(session, plan_id)
        if plan.type_plan != TypePlanTarifaire.journalier:
            raise TarifInvalide("Les prix de ce plan ne se modifient pas jour par jour")
        if plan.a_supprimer:
            raise TarifInvalide("Ce plan tarifaire est marqué à supprimer")
        premier, dernier = periode_tarifs(session)
        connues = {chambre.id: chambre for chambre in chambres_tarifs(session)}
        for chambre_id, jour in voulus:
            if not premier <= jour <= dernier:
                raise TarifInvalide(f"Les prix se modifient du {premier:%d/%m/%Y} au {dernier:%d/%m/%Y}")
            if chambre_id not in connues:
                raise TarifInvalide("Cette chambre n'existe plus sur le Channel Manager")
            if connues[chambre_id].ancrage_wubook_id is not None:
                raise TarifInvalide(f"Le Channel Manager calcule lui-même le prix de {connues[chambre_id].nom}")

        min_jour = min(jour for _, jour in voulus)
        max_jour = max(jour for _, jour in voulus)
        matrice = MatricePrix(session, plan_id, min_jour, max_jour)
        par_chambre: dict[int, list[tuple[date, int | Variation | None]]] = {}
        for (chambre_id, jour), voulu in voulus.items():
            if voulu is None and chambre_id not in matrice.variations:
                raise TarifInvalide("Saisissez un prix")
            par_chambre.setdefault(chambre_id, []).append((jour, voulu))

        derivees = ordre_de_calcul({chambre: regle[0] for chambre, regle in matrice.variations.items()})
        cibles_appliquees: set[tuple[int, date]] = set()
        for chambre_id in sorted(
            par_chambre, key=lambda chambre: derivees.index(chambre) if chambre in derivees else -1
        ):
            for jour, voulu in par_chambre[chambre_id]:
                ligne = matrice.lignes.get((chambre_id, jour))
                if ligne is None:
                    if isinstance(voulu, int):
                        prix = (voulu + 50) // 100 * 100 if arrondir else voulu
                        prix = _exiger_prix(prix, f" : {connues[chambre_id].nom}, le {jour:%d/%m/%Y}")
                        matrice.lignes[chambre_id, jour] = LignePrix(prix, exception=chambre_id in matrice.variations)
                        cibles_appliquees.add((chambre_id, jour))
                        continue
                    raise TarifInvalide(
                        f"Aucun prix de base existant pour {connues[chambre_id].nom} le {jour:%d/%m/%Y}"
                    )
                if voulu is None:
                    ligne.exception = False
                    cibles_appliquees.add((chambre_id, jour))
                    continue
                if isinstance(voulu, Variation):
                    regle = matrice.variations.get(chambre_id)
                    source = matrice.lignes.get((regle[0], jour)) if regle else ligne
                    prix = voulu.appliquer((source or ligne).prix)
                else:
                    prix = voulu
                if arrondir:
                    prix = (prix + 50) // 100 * 100
                ligne.prix = _exiger_prix(prix, f" : {connues[chambre_id].nom}, le {jour:%d/%m/%Y}")
                ligne.exception = chambre_id in matrice.variations
                cibles_appliquees.add((chambre_id, jour))
            matrice.deriver()
        nb_prix, cellules_changees = matrice.enregistrer_avec_cellules()
        a_synchroniser = _cellules_a_synchroniser(matrice, connues, cellules_changees | cibles_appliquees)
        session.commit()
        return ResultatModificationPrix(
            plan_id=plan_id,
            nb_prix_modifies=nb_prix,
            cellules_a_synchroniser=a_synchroniser,
        )


@dataclass(frozen=True, slots=True)
class PropositionPrix:
    """Prix à donner au plan d'origine pour obtenir le prix voulu dans un plan virtuel."""

    plan_id: int
    plan_nom: str
    chambre_nom: str
    prix_voulu: int
    prix_actuel: int
    prix_propose: int


def proposer_prix_source(plan_id: int, chambre_id: int, jour: date, saisie: str | None) -> PropositionPrix:
    """Un plan virtuel n'a pas de prix propre : saisir un prix revient à changer celui du plan dont il dérive."""
    voulu = lire_saisie(saisie)
    with get_session() as session:
        plan = exiger_plan(session, plan_id, verrouiller=False)
        source, chaine = _chaine_variations(session, plan)
        chambre = session.get(ChambreTarif, chambre_id)
        ligne = MatricePrix(session, source.id, jour, jour).lignes.get((chambre_id, jour))
        if chambre is None or ligne is None:
            raise TarifInvalide("Ce prix n'existe plus")
        variations = [variation_plan(etape) for etape in chaine]
        affiche = ligne.prix
        for variation in variations:
            affiche = variation.appliquer(affiche)
        prix_voulu = voulu.appliquer(affiche) if isinstance(voulu, Variation) else voulu
        propose = prix_voulu
        for variation in reversed(variations):
            propose = variation.retirer(propose)
        return PropositionPrix(
            plan_id=source.id,
            plan_nom=source.nom,
            chambre_nom=chambre.nom,
            prix_voulu=prix_voulu,
            prix_actuel=ligne.prix,
            prix_propose=_exiger_prix(propose, f" dans {source.nom}"),
        )


# Variations entre chambres


@dataclass(frozen=True, slots=True)
class SuiviChambre:
    """La chambre suit le prix de `reference_id`, à une variation près."""

    reference_id: int
    variation: Variation


def variations_chambres(plan_id: int) -> dict[int, SuiviChambre]:
    with get_session() as session:
        return {
            regle.chambre_id: SuiviChambre(regle.reference_id, Variation(regle.variation, regle.variation_pourcent))
            for regle in session.exec(select(VariationChambre).where(VariationChambre.plan_id == plan_id))
        }


def definir_variations(plan_id: int, suivis: Mapping[int, SuiviChambre], *, tous_les_plans: bool = False) -> int:
    """Remplace les variations entre chambres du plan, et renvoie le nombre de prix recalculés.

    Une variation nouvelle ou changée s'applique à tous les jours, sans garder d'exception. Une chambre qui ne suit plus
    rien garde ses derniers prix.
    """
    with get_session() as session:
        chambres = {chambre.id: chambre for chambre in chambres_tarifs(session)}
        for chambre_id, suivi in suivis.items():
            if chambre_id not in chambres or suivi.reference_id not in chambres:
                raise TarifInvalide("Cette chambre n'existe plus sur le Channel Manager")
            for concernee in (chambres[chambre_id], chambres[suivi.reference_id]):
                if concernee.ancrage_wubook_id is not None:
                    raise TarifInvalide(f"Le Channel Manager calcule lui-même le prix de {concernee.nom}")
        ordre_de_calcul({chambre_id: suivi.reference_id for chambre_id, suivi in suivis.items()})

        requete = select(PlanTarifaire).where(PlanTarifaire.type_plan == TypePlanTarifaire.journalier)
        if not tous_les_plans:
            requete = requete.where(PlanTarifaire.id == plan_id)
        plans = session.exec(requete.order_by(PlanTarifaire.id).with_for_update()).all()
        if not plans:
            raise TarifInvalide("Ce plan tarifaire n'existe plus")
        debut, fin = periode_tarifs(session)
        nb_prix = 0
        for plan in plans:
            matrice = MatricePrix(session, plan.id, debut, fin)
            nouvelles = {chambre: (suivi.reference_id, suivi.variation) for chambre, suivi in suivis.items()}
            changees = {c for c in {*matrice.variations, *nouvelles} if matrice.variations.get(c) != nouvelles.get(c)}
            if not changees:
                continue
            session.execute(
                sa.delete(VariationChambre).where(
                    VariationChambre.plan_id == plan.id, VariationChambre.chambre_id.in_(changees)
                )
            )
            session.add_all(
                VariationChambre(
                    plan_id=plan.id,
                    chambre_id=chambre_id,
                    reference_id=nouvelles[chambre_id][0],
                    variation=nouvelles[chambre_id][1].valeur,
                    variation_pourcent=nouvelles[chambre_id][1].pourcent,
                )
                for chambre_id in changees & nouvelles.keys()
            )
            for (chambre_id, _), ligne in matrice.lignes.items():
                if chambre_id in changees:
                    ligne.exception = False
            matrice.variations = nouvelles
            matrice.deriver()
            nb_prix += matrice.enregistrer()
        session.commit()
        return nb_prix


def suggerer_variation(plan_id: int, chambre_id: int, reference_id: int) -> Variation:
    """Variation déjà constatée entre deux chambres, ou l'écart le plus fréquent à défaut."""
    with get_session() as session:
        matrice = MatricePrix(session, plan_id, *periode_tarifs(session))
    couples = [
        (matrice.lignes[reference_id, jour].prix, matrice.lignes[chambre_id, jour].prix)
        for jour in matrice.jours
        if (reference_id, jour) in matrice.lignes and (chambre_id, jour) in matrice.lignes
    ]
    if not couples:
        return Variation(0)
    return deduire_variation(couples) or Variation(statistics.mode(prix - reference for reference, prix in couples))


# Plans tarifaires


def _exiger_nom_plan(session: Session, nom: str | None, *, sauf: int | None = None) -> str:
    propre = " ".join((nom or "").split())
    if not propre:
        raise TarifInvalide("Donnez un nom au plan tarifaire")
    if len(propre) > LONGUEUR_NOM_PLAN:
        raise TarifInvalide(f"Le nom ne peut pas dépasser {LONGUEUR_NOM_PLAN} caractères")
    autres = session.exec(
        select(PlanTarifaire.nom).where(PlanTarifaire.id != (sauf or 0), PlanTarifaire.a_supprimer == sa.false())
    )
    if propre.casefold() in {autre.casefold() for autre in autres}:
        raise TarifInvalide(f"Un plan s'appelle déjà « {propre} »")
    return propre


def _exiger_plan_journalier(session: Session, plan_id: int, *, verrouiller: bool = True) -> PlanTarifaire:
    plan = exiger_plan(session, plan_id, verrouiller=verrouiller)
    if plan.type_plan != TypePlanTarifaire.journalier or plan.a_supprimer:
        raise TarifInvalide(f"Choisissez un plan journalier : « {plan.nom} » ne convient pas")
    return plan


def creer_plan_journalier(nom: str, *, copier_de: int) -> int:
    """Crée ici un plan avec les prix et les variations d'un autre. WuBook ne le connaît qu'après l'envoi."""
    with get_session() as session:
        source = _exiger_plan_journalier(session, copier_de)
        plan = PlanTarifaire(nom=_exiger_nom_plan(session, nom), type_plan=TypePlanTarifaire.journalier)
        session.add(plan)
        session.flush()
        for table, colonnes in (
            (PrixJournalier.__table__, ("chambre_id", "jour", "prix_centimes", "exception")),
            (VariationChambre.__table__, ("chambre_id", "reference_id", "variation", "variation_pourcent")),
        ):
            copie = sa.select(sa.literal(plan.id), *(table.c[colonne] for colonne in colonnes))
            session.execute(
                sa.insert(table).from_select(["plan_id", *colonnes], copie.where(table.c.plan_id == source.id))
            )
        session.commit()
        return plan.id


def creer_plan_virtuel(nom: str, *, parent_id: int, variation: Variation) -> int:
    with get_session() as session:
        parent = _exiger_plan_journalier(session, parent_id)
        plan = PlanTarifaire(
            nom=_exiger_nom_plan(session, nom),
            type_plan=TypePlanTarifaire.virtuel,
            parent_id=parent.id,
            variation=variation.valeur,
            variation_pourcent=variation.pourcent,
        )
        session.add(plan)
        session.commit()
        return plan.id


def modifier_plan(plan_id: int, *, nom: str | None = None, variation: Variation | None = None) -> None:
    with get_session() as session:
        plan = exiger_plan(session, plan_id)
        if nom is not None and nom != plan.nom:
            if plan.wubook_id == 0:
                raise TarifInvalide("La parité Channel Manager ne se renomme pas")
            plan.nom = _exiger_nom_plan(session, nom, sauf=plan.id)
        if variation is not None:
            if plan.type_plan != TypePlanTarifaire.virtuel:
                raise TarifInvalide("Seul un plan virtuel a une variation")
            plan.variation, plan.variation_pourcent = variation.valeur, variation.pourcent
        session.commit()


def supprimer_plan(plan_id: int) -> bool:
    """Supprime le plan ici. S'il existe sur WuBook, il attend l'envoi : la fonction renvoie alors False."""
    with get_session() as session:
        plan = exiger_plan(session, plan_id)
        if plan.wubook_id == 0:
            raise TarifInvalide("La parité Channel Manager ne se supprime pas")
        derives = session.exec(
            select(PlanTarifaire.nom).where(PlanTarifaire.parent_id == plan.id, PlanTarifaire.a_supprimer == sa.false())
        ).all()
        if derives:
            raise TarifInvalide(f"Supprimez d'abord les plans calculés à partir de celui-ci : {', '.join(derives)}")
        immediat = plan.etat_wubook is None
        if immediat:
            session.delete(plan)
        else:
            plan.a_supprimer = True
        session.commit()
        return immediat


def restaurer_plan(plan_id: int) -> None:
    with get_session() as session:
        plan = exiger_plan(session, plan_id)
        parent = session.get(PlanTarifaire, plan.parent_id) if plan.parent_id is not None else None
        if parent is not None and parent.a_supprimer:
            raise TarifInvalide(f"Restaurez d'abord « {parent.nom} », dont dépend ce plan")
        plan.a_supprimer = False
        session.commit()


# Affichage


class StatutPlan(StrEnum):
    synchronise = "synchronise"
    a_creer = "a_creer"
    modifie = "modifie"
    a_supprimer = "a_supprimer"
    absent = "absent"


@dataclass(frozen=True, slots=True)
class PlanAffiche:
    id: int
    wubook_id: int | None
    nom: str
    type_plan: TypePlanTarifaire
    parent_id: int | None
    parent_nom: str | None
    variation: Variation | None
    statut: StatutPlan


def etat_plan(plan: PlanTarifaire) -> dict:
    """Ce qui se compare avec WuBook, sous la forme enregistrée dans `etat_wubook` et `etat_reference`."""
    return {
        "nom": plan.nom,
        "variation": None if plan.variation is None else [plan.variation, plan.variation_pourcent],
    }


def origine_champ_plan(plan: PlanTarifaire, champ: str) -> Origine | None:
    """Origine de la différence sur le nom ou la variation d'un plan présent des deux côtés."""
    if plan.etat_wubook is None:
        return None
    return origine_ecart(etat_plan(plan)[champ], (plan.etat_reference or {}).get(champ), plan.etat_wubook[champ])


def _statut_plan(plan: PlanTarifaire) -> StatutPlan:
    if plan.wubook_id is None:
        return StatutPlan.a_creer
    if plan.etat_wubook is None:
        return StatutPlan.absent
    if plan.a_supprimer:
        return StatutPlan.a_supprimer
    return StatutPlan.synchronise if plan.etat_wubook == etat_plan(plan) else StatutPlan.modifie


def lister_plans(session: Session | None = None) -> list[PlanAffiche]:
    """Plans dans l'ordre des onglets : la parité, puis chaque plan suivi des plans virtuels qui en dérivent."""
    if session is None:
        with get_session() as nouvelle:
            return lister_plans(nouvelle)
    plans = {plan.id: plan for plan in session.exec(select(PlanTarifaire))}

    def rang(plan: PlanTarifaire) -> tuple:
        return plan.wubook_id != 0, plan.type_plan == TypePlanTarifaire.intensif, plan.nom.casefold(), plan.id

    ordonnes: list[PlanTarifaire] = []

    def ajouter(parent_id: int | None) -> None:
        for plan in sorted((p for p in plans.values() if p.parent_id == parent_id), key=rang):
            ordonnes.append(plan)
            ajouter(plan.id)

    ajouter(None)
    return [
        PlanAffiche(
            id=plan.id,
            wubook_id=plan.wubook_id,
            nom=plan.nom,
            type_plan=TypePlanTarifaire(plan.type_plan),
            parent_id=plan.parent_id,
            parent_nom=plans[plan.parent_id].nom if plan.parent_id is not None else None,
            variation=variation_plan(plan),
            statut=_statut_plan(plan),
        )
        for plan in ordonnes
    ]


@dataclass(frozen=True, slots=True)
class ColonneTarif:
    chambre_id: int
    wubook_id: int
    nom: str
    chambre_reelle: str | None
    # Chambre dont elle suit le prix, par une variation définie ici ou par l'ancrage de WuBook.
    suit: str | None
    variation: Variation | None
    ancree: bool


@dataclass(frozen=True, slots=True)
class CelluleTarif:
    prix: int
    # Écart avec la chambre suivie ou, dans un plan virtuel, avec le plan dont il dérive.
    ecart: int | None = None
    origine: Origine | None = None
    prix_wubook: int | None = None
    exception: bool = False
    estimation: bool = False
    hors_limites: bool = False


@dataclass(frozen=True, slots=True)
class GrilleTarifs:
    colonnes: list[ColonneTarif]
    lignes: list[tuple[date, dict[int, CelluleTarif]]]


def _chaine_variations(session: Session, plan: PlanTarifaire) -> tuple[PlanTarifaire, list[PlanTarifaire]]:
    """Plan journalier d'origine, puis les plans virtuels à appliquer l'un après l'autre jusqu'à `plan`."""
    chaine: list[PlanTarifaire] = []
    while plan.type_plan == TypePlanTarifaire.virtuel and plan.parent_id is not None and plan not in chaine:
        chaine.insert(0, plan)
        plan = exiger_plan(session, plan.parent_id, verrouiller=False)
    return plan, chaine


def charger_grille(plan_id: int, debut: date, fin: date) -> GrilleTarifs:
    """Prix de toutes les chambres du plan, de `debut` à `fin` inclus, dans la limite de la période gérée."""
    with get_session() as session:
        plan = exiger_plan(session, plan_id, verrouiller=False)
        source, chaine = _chaine_variations(session, plan)
        chambres = chambres_tarifs(session)
        premier, dernier = periode_tarifs(session)
        debut, fin = max(debut, premier), min(fin, dernier)
        par_wubook_id = {chambre.wubook_id: chambre for chambre in chambres}
        noms = {chambre.id: chambre.nom for chambre in chambres}
        ancrages = {
            chambre.id: par_wubook_id[chambre.ancrage_wubook_id].id
            for chambre in chambres
            if chambre.ancrage_wubook_id in par_wubook_id
        }
        # Toute la période sert à reconnaître la variation des chambres que WuBook calcule.
        matrice = MatricePrix(session, source.id, *((premier, dernier) if ancrages else (debut, fin)))
        deduites = {
            chambre_id: deduire_variation(
                (matrice.lignes[reference_id, jour].wubook, matrice.lignes[chambre_id, jour].wubook)
                for jour in matrice.jours
                if (reference_id, jour) in matrice.lignes
                and (chambre_id, jour) in matrice.lignes
                and matrice.lignes[reference_id, jour].wubook is not None
                and matrice.lignes[chambre_id, jour].wubook is not None
            )
            for chambre_id, reference_id in ancrages.items()
        }

        colonnes = []
        for chambre in chambres:
            suivie, variation = matrice.variations.get(chambre.id, (ancrages.get(chambre.id), deduites.get(chambre.id)))
            parente = par_wubook_id.get(chambre.parent_wubook_id)
            colonnes.append(
                ColonneTarif(
                    chambre_id=chambre.id,
                    wubook_id=chambre.wubook_id,
                    nom=chambre.nom,
                    chambre_reelle=parente.nom if parente is not None else None,
                    suit=noms.get(suivie),
                    variation=variation,
                    ancree=chambre.ancrage_wubook_id is not None,
                )
            )

        locales = [variation_plan(etape) for etape in chaine]
        # Ce que WuBook affiche pour ce plan, tant que toute la chaîne existe sur le serveur.
        distantes = [
            Variation(*etape.etat_wubook["variation"]) if etape.etat_wubook and etape.etat_wubook["variation"] else None
            for etape in chaine
        ]
        origine_variation = next(filter(None, (origine_champ_plan(etape, "variation") for etape in chaine)), None)
        lignes = []
        for jour in matrice.jours:
            if not debut <= jour <= fin:
                continue
            prix_du_jour = _prix_du_jour(matrice, jour, chambres, ancrages, deduites)
            cellules = {}
            for chambre in chambres:
                if chambre.id not in prix_du_jour:
                    continue
                ligne = matrice.lignes[chambre.id, jour]
                prix = precedent = prix_du_jour[chambre.id]
                for variation in locales:
                    precedent, prix = prix, variation.appliquer(prix)
                wubook = ligne.wubook if source.etat_wubook is not None else None
                for variation in distantes:
                    wubook = variation.appliquer(wubook) if variation is not None and wubook is not None else None
                suivie = matrice.variations[chambre.id][0] if chambre.id in matrice.variations else None
                suivie = ancrages.get(chambre.id, suivie)
                if chaine:
                    ecart = prix - precedent
                else:
                    ecart = prix - prix_du_jour[suivie] if suivie in prix_du_jour else None
                origine = None
                if wubook is not None and wubook != prix:
                    origine = origine_ecart(ligne.prix, ligne.reference, ligne.wubook)
                    origine = origine or origine_variation or Origine.ici
                cellules[chambre.id] = CelluleTarif(
                    prix=prix,
                    ecart=ecart,
                    origine=origine,
                    prix_wubook=wubook,
                    # Un plan virtuel montre l'écart avec son plan d'origine, pas celui entre chambres.
                    exception=ligne.exception and not chaine,
                    estimation=chambre.id in ancrages and prix_du_jour[chambre.id] != ligne.prix,
                    hors_limites=(0 < prix < chambre.prix_mini_centimes) or (0 < chambre.prix_maxi_centimes < prix),
                )
            lignes.append((jour, cellules))
        return GrilleTarifs(colonnes, lignes)


def _prix_du_jour(
    matrice: MatricePrix,
    jour: date,
    chambres: list[ChambreTarif],
    ancrages: Mapping[int, int],
    deduites: Mapping[int, Variation | None],
) -> dict[int, int]:
    """Prix de chaque chambre. Celui des chambres calculées par WuBook est estimé quand leur référence a changé ici."""
    lignes = matrice.lignes
    prix = {chambre.id: lignes[chambre.id, jour].prix for chambre in chambres if (chambre.id, jour) in lignes}
    for chambre_id, reference_id in ancrages.items():
        reference = lignes.get((reference_id, jour))
        if chambre_id not in prix or reference is None or reference.wubook in (None, reference.prix):
            continue
        variation = deduites[chambre_id] or Variation(prix[chambre_id] - reference.wubook)
        prix[chambre_id] = variation.appliquer(reference.prix)
    return prix
