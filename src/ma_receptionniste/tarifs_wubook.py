"""Tarifs partagés avec WuBook : lecture du serveur, comparaison, envoi et téléchargement des différences.

Une lecture n'écrase jamais une valeur d'ici : elle adopte ce qui est nouveau sur WuBook et note l'état du serveur à
côté de chaque valeur. Les différences se lisent ensuite en base, sans appel réseau, et l'utilisateur décide du sens.
"""

from collections import Counter, defaultdict
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum

import sqlalchemy as sa
from sqlmodel import Session, select

from ma_receptionniste.cache_redis import verrou_distribue
from ma_receptionniste.db import get_session
from ma_receptionniste.disponibilites_wubook import environnement_instance, upload_disponibilites_autorise
from ma_receptionniste.models import (
    ChambreTarif,
    Hotel,
    PlanTarifaire,
    PrixJournalier,
    TypePlanTarifaire,
    VariationChambre,
)
from ma_receptionniste.tarifs import (
    LignePrix,
    MatricePrix,
    Origine,
    TarifInvalide,
    Variation,
    chambres_tarifs,
    etat_plan,
    format_montant,
    origine_champ_plan,
    origine_ecart,
    periode_tarifs,
)
from ma_receptionniste.tenant import exiger_hotel_id
from ma_receptionniste.wired import PLAN_PARITE, ChambreWired, ClientWired, ErreurWired, PlanWired
from ma_receptionniste.wubook import ImportWubookImpossible, identifiants_wubook_hotel

NOM_PARITE = "Parité WuBook"
# WuBook limite les lectures par jour : au-delà de ce délai, la page vérifie d'elle-même les différences.
DELAI_VERIFICATION = timedelta(minutes=30)
# WuBook accepte 16 000 prix par appel, et 4 380 jours par chambre en trois minutes.
MAX_PRIX_PAR_APPEL = 15_000
MAX_JOURS_PAR_CHAMBRE = 4_380
# Un trou plus court est renvoyé avec le prix lu sur WuBook, pour regrouper les jours en moins d'appels.
MAX_JOURS_COMBLES = 14


class SynchronisationImpossible(ValueError):
    """L'échange avec WuBook a échoué ou n'est pas permis."""


class DifferencesPerimees(SynchronisationImpossible):
    """Les différences ne sont plus celles que l'utilisateur a vues : il doit les relire avant de décider."""


class NatureEcartPlan(StrEnum):
    creation = "creation"
    suppression = "suppression"
    disparition = "disparition"
    nom = "nom"
    variation = "variation"


@dataclass(frozen=True, slots=True)
class EcartPlan:
    plan_id: int
    nature: NatureEcartPlan
    origine: Origine
    ici: str
    wubook: str


@dataclass(frozen=True, slots=True)
class EcartPrix:
    plan_id: int
    chambre_id: int
    jour: date
    origine: Origine
    ici: int
    wubook: int | None


@dataclass(frozen=True, slots=True)
class PeriodeEcart:
    """Jours consécutifs qui ont le même écart, ou une différence sur le plan lui-même (sans jour)."""

    libelle: str
    wubook: str
    ici: str


@dataclass(frozen=True, slots=True)
class GroupeEcarts:
    """Une ligne à cocher dans la synchronisation : un changement de plan, ou les prix d'une chambre dans un plan."""

    cle: str
    origine: Origine
    plan: str
    objet: str
    nb: int
    periodes: tuple[PeriodeEcart, ...]


@dataclass(frozen=True, slots=True)
class Comparaison:
    plans: tuple[EcartPlan, ...]
    prix: tuple[EcartPrix, ...]
    noms_plans: dict[int, str]
    noms_chambres: dict[int, str]
    lue_le: datetime | None

    def __len__(self) -> int:
        return len(self.plans) + len(self.prix)

    def groupes(self) -> list[GroupeEcarts]:
        groupes = [
            GroupeEcarts(
                cle=_cle(ecart),
                origine=ecart.origine,
                plan=self.noms_plans[ecart.plan_id],
                objet=_LIBELLES_NATURE[ecart.nature],
                nb=1,
                periodes=(PeriodeEcart("", ecart.wubook, ecart.ici),),
            )
            for ecart in self.plans
        ]
        par_cle: dict[str, list[EcartPrix]] = defaultdict(list)
        for ecart in self.prix:
            par_cle[_cle(ecart)].append(ecart)
        groupes += [
            GroupeEcarts(
                cle=cle,
                origine=ecarts[0].origine,
                plan=self.noms_plans[ecarts[0].plan_id],
                objet=self.noms_chambres[ecarts[0].chambre_id],
                nb=len(ecarts),
                periodes=_regrouper_jours(ecarts),
            )
            for cle, ecarts in par_cle.items()
        ]
        return groupes

    def restreindre(self, cles: Collection[str]) -> "Comparaison":
        return replace(
            self,
            plans=tuple(ecart for ecart in self.plans if _cle(ecart) in cles),
            prix=tuple(ecart for ecart in self.prix if _cle(ecart) in cles),
        )


@dataclass(frozen=True, slots=True)
class ResultatLecture:
    nb_chambres_reelles: int
    nb_chambres_virtuelles: int
    nb_plans: int
    nb_prix: int


@dataclass(frozen=True, slots=True)
class ResultatEnvoi:
    nb_plans: int
    nb_prix: int
    # Prix envoyés que WuBook n'a pas gardés, constatés à la relecture.
    nb_non_retenus: int


_LIBELLES_NATURE = {
    NatureEcartPlan.creation: "Nouveau plan",
    NatureEcartPlan.suppression: "Plan supprimé ici",
    NatureEcartPlan.disparition: "Plan supprimé sur WuBook",
    NatureEcartPlan.nom: "Nom du plan",
    NatureEcartPlan.variation: "Variation du plan",
}


# Envoyer l'un ou l'autre crée le plan sur WuBook, avec un nouvel identifiant.
_NATURES_A_CREER = (NatureEcartPlan.creation, NatureEcartPlan.disparition)


def _cle(ecart: EcartPlan | EcartPrix) -> str:
    objet = ecart.nature if isinstance(ecart, EcartPlan) else ecart.chambre_id
    return f"{ecart.origine}:{ecart.plan_id}:{objet}"


def _regrouper_jours(ecarts: list[EcartPrix]) -> tuple[PeriodeEcart, ...]:
    periodes: list[list[EcartPrix]] = []
    for ecart in sorted(ecarts, key=lambda ecart: ecart.jour):
        precedent = periodes[-1][-1] if periodes else None
        if (
            precedent is not None
            and (precedent.ici, precedent.wubook) == (ecart.ici, ecart.wubook)
            and ecart.jour - precedent.jour == timedelta(days=1)
        ):
            periodes[-1].append(ecart)
        else:
            periodes.append([ecart])
    return tuple(
        PeriodeEcart(
            f"{jours[0].jour:%d/%m/%Y}" + (f" au {jours[-1].jour:%d/%m/%Y}" if len(jours) > 1 else ""),
            "—" if jours[0].wubook is None else f"{format_montant(jours[0].wubook)} €",
            f"{format_montant(jours[0].ici)} €",
        )
        for jours in periodes
    )


# Comparaison


def _comparer_plan(plan: PlanTarifaire, noms: dict[int, str]) -> Iterator[EcartPlan]:
    def decrire(etat: dict) -> str:
        if etat["variation"] is None:
            return "Plan journalier et ses prix"
        return f"{noms.get(plan.parent_id, '')} {Variation(*etat['variation'])}".strip()

    def ecart(nature: NatureEcartPlan, origine: Origine, *, wubook: str, ici: str) -> EcartPlan:
        return EcartPlan(plan.id, nature, origine, ici=ici, wubook=wubook)

    if plan.wubook_id is None:
        yield ecart(NatureEcartPlan.creation, Origine.ici, wubook="Absent", ici=decrire(etat_plan(plan)))
    elif plan.etat_wubook is None:
        yield ecart(NatureEcartPlan.disparition, Origine.wubook, wubook="Supprimé", ici=decrire(etat_plan(plan)))
    elif plan.a_supprimer:
        yield ecart(NatureEcartPlan.suppression, Origine.ici, wubook=decrire(plan.etat_wubook), ici="Supprimé")
    else:
        if origine := origine_champ_plan(plan, "nom"):
            yield ecart(NatureEcartPlan.nom, origine, wubook=plan.etat_wubook["nom"], ici=plan.nom)
        if origine := origine_champ_plan(plan, "variation"):
            etat = etat_plan(plan)
            yield ecart(NatureEcartPlan.variation, origine, wubook=decrire(plan.etat_wubook), ici=decrire(etat))


def comparer(session: Session | None = None) -> Comparaison:
    """Différences entre les tarifs d'ici et la dernière lecture de WuBook, sur les jours à venir."""
    if session is None:
        with get_session() as nouvelle:
            return comparer(nouvelle)
    plans = session.exec(select(PlanTarifaire).order_by(PlanTarifaire.id)).all()
    noms_plans = {plan.id: plan.nom for plan in plans}
    debut, fin = periode_tarifs(session)
    # Les prix d'un plan absent d'un des deux côtés suivent le sort du plan : ils ne sont pas comparés un à un.
    compares = [plan.id for plan in plans if plan.etat_wubook is not None and not plan.a_supprimer]
    lignes = session.execute(
        sa.select(
            PrixJournalier.plan_id,
            PrixJournalier.chambre_id,
            PrixJournalier.jour,
            PrixJournalier.prix_centimes,
            PrixJournalier.prix_reference_centimes,
            PrixJournalier.prix_wubook_centimes,
        )
        .join(ChambreTarif, ChambreTarif.id == PrixJournalier.chambre_id)
        .where(
            PrixJournalier.plan_id.in_(compares),
            PrixJournalier.jour >= debut,
            PrixJournalier.jour <= fin,
            PrixJournalier.prix_centimes.is_distinct_from(PrixJournalier.prix_wubook_centimes),
            ChambreTarif.ancrage_wubook_id.is_(None),
        )
        .order_by(PrixJournalier.plan_id, ChambreTarif.position, PrixJournalier.jour)
    )
    return Comparaison(
        plans=tuple(ecart for plan in plans for ecart in _comparer_plan(plan, noms_plans)),
        prix=tuple(
            EcartPrix(plan_id, chambre_id, jour, origine_ecart(ici, reference, wubook), ici, wubook)
            for plan_id, chambre_id, jour, ici, reference, wubook in lignes
        ),
        noms_plans=noms_plans,
        noms_chambres={chambre.id: chambre.nom for chambre in chambres_tarifs(session)},
        lue_le=session.exec(select(Hotel.wubook_tarifs_lus_le).where(Hotel.id == exiger_hotel_id())).one(),
    )


# Lecture de WuBook


@dataclass(frozen=True, slots=True)
class _Lecture:
    debut: date
    fin: date
    chambres: list[ChambreWired]
    plans: list[PlanWired]
    prix: dict[int, dict[int, list[int]]]


@contextmanager
def _client_wubook() -> Iterator[ClientWired]:
    """Connexion exclusive : deux échanges simultanés pour un même hôtel se marcheraient dessus."""
    try:
        identifiants = identifiants_wubook_hotel()
    except ImportWubookImpossible as erreur:
        raise SynchronisationImpossible(str(erreur)) from erreur
    if identifiants is None:
        raise SynchronisationImpossible("Renseignez le code établissement et la clé API WuBook dans les paramètres.")
    try:
        with verrou_distribue(f"wubook:tarifs:{exiger_hotel_id()}", ttl_secondes=300, attente_max=2.0):
            with ClientWired(*identifiants) as client:
                yield client
    except TimeoutError as erreur:
        raise SynchronisationImpossible("Une synchronisation des tarifs est déjà en cours.") from erreur
    except ErreurWired as erreur:
        raise SynchronisationImpossible(str(erreur)) from erreur


def _lire_prix(client: ClientWired, plan_wubook_id: int, debut: date, fin: date, nb_chambres: int) -> dict:
    prix: dict[int, list[int]] = defaultdict(list)
    pas = max(MAX_PRIX_PAR_APPEL // max(nb_chambres, 1), 1)
    while debut <= fin:
        dernier = min(debut + timedelta(days=pas - 1), fin)
        for chambre, valeurs in client.fetch_plan_prices(plan_wubook_id, debut, dernier).items():
            prix[chambre] += valeurs
        debut = dernier + timedelta(days=1)
    return prix


def _lire(client: ClientWired) -> _Lecture:
    with get_session() as session:
        debut, fin = periode_tarifs(session)
    chambres = client.fetch_rooms()
    if not chambres:
        raise SynchronisationImpossible("WuBook n'a renvoyé aucune chambre. Rien n'a été modifié.")
    plans = client.get_pricing_plans()
    if all(plan.id != PLAN_PARITE for plan in plans):
        plans.insert(0, PlanWired(PLAN_PARITE, NOM_PARITE, TypePlanTarifaire.journalier))
    prix = {
        plan.id: _lire_prix(client, plan.id, debut, fin, len(chambres))
        for plan in plans
        if plan.type_plan == TypePlanTarifaire.journalier
    }
    return _Lecture(debut, fin, chambres, plans, prix)


def _enregistrer_chambres(session: Session, lues: list[ChambreWired]) -> dict[int, ChambreTarif]:
    locales = {chambre.wubook_id: chambre for chambre in chambres_tarifs(session)}
    identifiants = [lue.id for lue in lues]
    # Une chambre virtuelle se range après la chambre réelle dont elle partage la disponibilité.
    rangees = sorted(
        lues,
        key=lambda lue: (
            identifiants.index(lue.parent_id if lue.parent_id in identifiants else lue.id),
            lue.parent_id is not None,
            identifiants.index(lue.id),
        ),
    )
    chambres = {}
    for position, lue in enumerate(rangees):
        chambre = locales.pop(lue.id, None) or ChambreTarif(wubook_id=lue.id, nom=lue.nom)
        chambre.nom = lue.nom
        chambre.parent_wubook_id = lue.parent_id
        chambre.ancrage_wubook_id = lue.ancrage_id
        chambre.prix_mini_centimes = lue.prix_mini_centimes
        chambre.prix_maxi_centimes = lue.prix_maxi_centimes
        chambre.position = position
        session.add(chambre)
        chambres[lue.id] = chambre
    for disparue in locales.values():
        session.delete(disparue)
    session.flush()
    ancrees = [chambre.id for chambre in chambres.values() if chambre.ancrage_wubook_id is not None]
    session.execute(
        sa.delete(VariationChambre).where(
            sa.or_(VariationChambre.chambre_id.in_(ancrees), VariationChambre.reference_id.in_(ancrees))
        )
    )
    return chambres


def _enregistrer_plans(session: Session, lus: list[PlanWired]) -> dict[int, PlanTarifaire]:
    locaux = session.exec(select(PlanTarifaire).order_by(PlanTarifaire.id).with_for_update()).all()
    connus = {plan.wubook_id: plan for plan in locaux if plan.wubook_id is not None}
    # Un envoi interrompu a pu créer le plan sur WuBook sans que son identifiant nous parvienne.
    a_creer = {(plan.nom.casefold(), plan.type_plan): plan for plan in locaux if plan.wubook_id is None}
    plans: dict[int, PlanTarifaire] = {}
    for lu in lus:
        nom = NOM_PARITE if lu.id == PLAN_PARITE else lu.nom
        variation = None if lu.variation is None else [lu.variation, lu.variation_pourcent]
        plan = connus.pop(lu.id, None)
        if plan is None:
            plan = a_creer.pop((nom.casefold(), lu.type_plan), None)
        if plan is None:
            plan = PlanTarifaire(
                nom=nom, type_plan=lu.type_plan, variation=lu.variation, variation_pourcent=lu.variation_pourcent
            )
            session.add(plan)
        plan.wubook_id = lu.id
        plan.type_plan = lu.type_plan
        if (plan.variation is None) != (lu.variation is None):
            plan.variation, plan.variation_pourcent = lu.variation, lu.variation_pourcent
        plan.etat_wubook = {"nom": nom, "variation": variation}
        ici = etat_plan(plan)
        reference = plan.etat_reference or {}
        plan.etat_reference = {
            champ: valeur if valeur == ici[champ] else reference.get(champ)
            for champ, valeur in plan.etat_wubook.items()
        }
        plans[lu.id] = plan
    session.flush()
    for lu in lus:
        plans[lu.id].parent_id = plans[lu.parent_id].id if lu.parent_id in plans else None
    for disparu in connus.values():
        disparu.etat_wubook = None
        if disparu.a_supprimer:
            session.delete(disparu)
    session.flush()
    return plans


def _enregistrer_prix(
    session: Session,
    plan_id: int,
    debut: date,
    fin: date,
    prix: dict[int, list[int]],
    chambres: Collection[ChambreTarif],
) -> None:
    matrice = MatricePrix(session, plan_id, debut, fin)
    for chambre in chambres:
        for jour, wubook in zip(matrice.jours, prix.get(chambre.wubook_id, ()), strict=False):
            ligne = matrice.lignes.get((chambre.id, jour))
            if ligne is None or chambre.ancrage_wubook_id is not None:
                matrice.lignes[chambre.id, jour] = LignePrix(wubook, wubook, wubook)
                continue
            ligne.wubook = wubook
    matrice.deriver(strict=False)
    matrice.enregistrer()


def _enregistrer(lecture: _Lecture) -> None:
    with get_session() as session:
        chambres = _enregistrer_chambres(session, lecture.chambres)
        plans = _enregistrer_plans(session, lecture.plans)
        for plan_wubook_id, prix in lecture.prix.items():
            plan_id = plans[plan_wubook_id].id
            _enregistrer_prix(session, plan_id, lecture.debut, lecture.fin, prix, chambres.values())
        session.execute(
            sa.update(Hotel).where(Hotel.id == exiger_hotel_id()).values(wubook_tarifs_lus_le=datetime.now(UTC))
        )
        session.commit()


def verification_necessaire() -> bool:
    """Vrai si les tarifs ont déjà été téléchargés, mais que la dernière lecture de WuBook est ancienne."""
    with get_session() as session:
        lue_le = session.exec(select(Hotel.wubook_tarifs_lus_le).where(Hotel.id == exiger_hotel_id())).one()
    return lue_le is not None and datetime.now(UTC) - lue_le > DELAI_VERIFICATION


def lire_wubook() -> ResultatLecture:
    """Lit les chambres réelles et virtuelles, les plans tarifaires et les prix. Garde les modifications d'ici."""
    with _client_wubook() as client:
        lecture = _lire(client)
        _enregistrer(lecture)
    virtuelles = sum(chambre.parent_id is not None for chambre in lecture.chambres)
    return ResultatLecture(
        nb_chambres_reelles=len(lecture.chambres) - virtuelles,
        nb_chambres_virtuelles=virtuelles,
        nb_plans=len(lecture.plans),
        nb_prix=sum(len(valeurs) for prix in lecture.prix.values() for valeurs in prix.values()),
    )


# Application des différences choisies


def _exiger_a_jour(session: Session, choix: Comparaison) -> None:
    actuelle = comparer(session)
    if not (set(choix.plans) <= set(actuelle.plans) and set(choix.prix) <= set(actuelle.prix)):
        raise DifferencesPerimees("Des tarifs ont changé entre-temps. Rien n'a été fait : relisez les différences.")


def _prix_par_plan(choix: Comparaison) -> dict[int, list[EcartPrix]]:
    par_plan: dict[int, list[EcartPrix]] = defaultdict(list)
    for ecart in choix.prix:
        par_plan[ecart.plan_id].append(ecart)
    return par_plan


def telecharger(choix: Comparaison) -> None:
    """Remplace les valeurs d'ici par celles de WuBook pour les différences choisies, telles qu'elles sont affichées."""
    with get_session() as session:
        plans = {
            plan.id: plan for plan in session.exec(select(PlanTarifaire).order_by(PlanTarifaire.id).with_for_update())
        }
        _exiger_a_jour(session, choix)
        debut, fin = periode_tarifs(session)
        for plan_id, ecarts in _prix_par_plan(choix).items():
            matrice = MatricePrix(session, plan_id, debut, fin)
            for ecart in ecarts:
                if ecart.wubook is not None:
                    ligne = matrice.lignes[ecart.chambre_id, ecart.jour]
                    ligne.prix = ecart.wubook
                    ligne.exception = ecart.chambre_id in matrice.variations
            matrice.deriver(strict=False)
            matrice.enregistrer()
        for ecart in choix.plans:
            plan = plans[ecart.plan_id]
            match ecart.nature:
                case NatureEcartPlan.creation | NatureEcartPlan.disparition:
                    # Les plans qui en dérivent disparaissent avec lui, comme sur WuBook.
                    session.execute(sa.delete(PlanTarifaire).where(PlanTarifaire.id == plan.id))
                    continue
                case NatureEcartPlan.suppression:
                    plan.a_supprimer = False
                    continue
                case NatureEcartPlan.nom:
                    plan.nom = plan.etat_wubook["nom"]
                case NatureEcartPlan.variation:
                    plan.variation, plan.variation_pourcent = plan.etat_wubook["variation"]
            plan.etat_reference = {**(plan.etat_reference or {}), ecart.nature: plan.etat_wubook[ecart.nature]}
        session.commit()


def message_envoi_interdit() -> str | None:
    """Seule l'instance de production peut écrire sur WuBook, comme pour les disponibilités."""
    if upload_disponibilites_autorise():
        return None
    return (
        f"Instance « {environnement_instance()} » : l'envoi vers WuBook est désactivé "
        "(APP_ENV=prod requis dans .env). Le téléchargement reste possible."
    )


def envoyer(choix: Comparaison) -> ResultatEnvoi:
    """Écrit sur WuBook les différences choisies, puis relit les prix pour vérifier.

    WuBook est relu juste avant : s'il ne correspond plus à ce que l'utilisateur a vu, rien n'est envoyé. Chaque appel
    réussi est enregistré aussitôt, donc un envoi interrompu laisse seulement les différences qui restent.
    """
    if (interdit := message_envoi_interdit()) is not None:
        raise SynchronisationImpossible(interdit)
    with _client_wubook() as client:
        _enregistrer(_lire(client))
        with get_session() as session:
            _exiger_a_jour(session, choix)
            _verifier_dependances(session, choix)
            a_envoyer = _prix_a_envoyer(session, choix)
        for ecart in choix.plans:
            if ecart.nature in (NatureEcartPlan.nom, NatureEcartPlan.variation):
                _envoyer_modification_plan(client, ecart)
        _creer_plans(client, choix)
        nb_prix = sum(_envoyer_prix(client, plan_id, cellules) for plan_id, cellules in a_envoyer.items())
        _supprimer_plans(client, choix)
        nb_non_retenus = _verifier_envoi(client, a_envoyer)
    return ResultatEnvoi(nb_plans=len(choix.plans), nb_prix=nb_prix, nb_non_retenus=nb_non_retenus)


def _verifier_dependances(session: Session, choix: Comparaison) -> None:
    """Refuse avant tout envoi ce que WuBook refuserait : un plan virtuel sans parent, ou un parent encore utilisé."""
    plans = {plan.id: plan for plan in session.exec(select(PlanTarifaire))}
    par_nature: dict[NatureEcartPlan, set[int]] = defaultdict(set)
    for ecart in choix.plans:
        par_nature[ecart.nature].add(ecart.plan_id)
    crees = set().union(*(par_nature[nature] for nature in _NATURES_A_CREER))
    for plan_id in crees:
        parent = plans.get(plans[plan_id].parent_id)
        if parent is not None and parent.etat_wubook is None and parent.id not in crees:
            raise SynchronisationImpossible(
                f"« {plans[plan_id].nom} » dépend de « {parent.nom} », absent de WuBook : envoyez d'abord ce plan."
            )
    supprimes = par_nature[NatureEcartPlan.suppression]
    for plan in plans.values():
        if plan.parent_id in supprimes and plan.etat_wubook is not None and plan.id not in supprimes:
            raise SynchronisationImpossible(
                f"« {plan.nom} » dépend de « {plans[plan.parent_id].nom} » : supprimez les deux ensemble."
            )


def _prix_a_envoyer(session: Session, choix: Comparaison) -> dict[int, set[tuple[int, date]]]:
    """Chambres et jours à écrire dans chaque plan : les prix choisis, et tous ceux des plans journaliers à créer."""
    a_envoyer = {
        plan_id: {(ecart.chambre_id, ecart.jour) for ecart in ecarts}
        for plan_id, ecarts in _prix_par_plan(choix).items()
    }
    periode = periode_tarifs(session)
    modifiables = {chambre.id for chambre in chambres_tarifs(session) if chambre.ancrage_wubook_id is None}
    for ecart in choix.plans:
        if ecart.nature in _NATURES_A_CREER:
            cellules = {cle for cle in MatricePrix(session, ecart.plan_id, *periode).lignes if cle[0] in modifiables}
            if cellules:
                a_envoyer[ecart.plan_id] = cellules

    jours_par_chambre = Counter(chambre_id for cellules in a_envoyer.values() for chambre_id, _ in cellules)
    if max(jours_par_chambre.values(), default=0) > MAX_JOURS_PAR_CHAMBRE:
        raise SynchronisationImpossible(
            "Trop de prix pour un seul envoi : cochez moins de plans à la fois, à quelques minutes d'intervalle."
        )
    return a_envoyer


def _envoyer_modification_plan(client: ClientWired, ecart: EcartPlan) -> None:
    with get_session() as session:
        plan = session.get_one(PlanTarifaire, ecart.plan_id)
        if ecart.nature == NatureEcartPlan.nom:
            client.update_plan_name(plan.wubook_id, plan.nom)
        else:
            client.mod_vplans(plan.wubook_id, plan.variation, plan.variation_pourcent)
        envoye = {ecart.nature: etat_plan(plan)[ecart.nature]}
        plan.etat_wubook = {**plan.etat_wubook, **envoye}
        plan.etat_reference = {**(plan.etat_reference or {}), **envoye}
        session.commit()


def _creer_plans(client: ClientWired, choix: Comparaison) -> None:
    ids = [ecart.plan_id for ecart in choix.plans if ecart.nature in _NATURES_A_CREER]
    with get_session() as session:
        plans = session.exec(select(PlanTarifaire).where(PlanTarifaire.id.in_(ids)).order_by(PlanTarifaire.id)).all()
        # Un plan virtuel a besoin de l'identifiant de son parent.
        for plan in sorted(plans, key=lambda plan: plan.type_plan == TypePlanTarifaire.virtuel):
            if plan.type_plan == TypePlanTarifaire.virtuel:
                parent = session.get_one(PlanTarifaire, plan.parent_id)
                plan.wubook_id = client.add_vplan(plan.nom, parent.wubook_id, plan.variation, plan.variation_pourcent)
            else:
                plan.wubook_id = client.add_pricing_plan(plan.nom)
                # Le nouveau plan n'a aucun de nos prix, même s'il en remplace un que WuBook connaissait.
                session.execute(
                    sa.update(PrixJournalier)
                    .where(PrixJournalier.plan_id == plan.id)
                    .values(prix_wubook_centimes=None, prix_reference_centimes=None)
                )
            plan.etat_wubook = plan.etat_reference = etat_plan(plan)
            session.commit()


def _regrouper_envois(a_envoyer: dict[date, int], connus: dict[date, int]) -> Iterator[tuple[date, list[int]]]:
    """Suites de prix à écrire d'un seul tenant : (premier jour, prix jour après jour).

    WuBook ne sait pas sauter un jour. Un trou court est comblé avec le prix déjà présent sur le serveur.
    """
    debut: date | None = None
    suite: list[int] = []
    for jour in sorted(a_envoyer):
        if debut is not None:
            trou = [debut + timedelta(days=ecart) for ecart in range(len(suite), (jour - debut).days)]
            if len(trou) <= MAX_JOURS_COMBLES and all(connus.get(manquant) for manquant in trou):
                suite += [connus[manquant] for manquant in trou]
            else:
                yield debut, suite
                debut, suite = None, []
        debut = debut or jour
        suite.append(a_envoyer[jour])
    if debut is not None:
        yield debut, suite


def _envoyer_prix(client: ClientWired, plan_id: int, cellules: set[tuple[int, date]]) -> int:
    """Écrit les prix choisis d'un plan. Chaque appel réussi est noté en base avant le suivant."""
    with get_session() as session:
        plan_wubook_id = session.get_one(PlanTarifaire, plan_id).wubook_id
        wubook_ids = {chambre.id: chambre.wubook_id for chambre in chambres_tarifs(session)}
        lignes = MatricePrix(session, plan_id, *periode_tarifs(session)).lignes
    # Un appel couvre plusieurs chambres si leurs suites de prix commencent le même jour.
    appels: dict[date, dict[int, list[int]]] = defaultdict(dict)
    for chambre_id in sorted({chambre_id for chambre_id, _ in cellules}):
        siennes = {jour: ligne for (chambre, jour), ligne in lignes.items() if chambre == chambre_id}
        prix = {jour: ligne.prix for jour, ligne in siennes.items() if (chambre_id, jour) in cellules}
        for debut, suite in _regrouper_envois(prix, {jour: ligne.wubook for jour, ligne in siennes.items()}):
            appels[debut][chambre_id] = suite

    for debut, suites in sorted(appels.items()):
        for lot in _decouper(suites):
            client.update_plan_prices(plan_wubook_id, debut, {wubook_ids[c]: suite for c, suite in lot.items()})
            envoyes = {
                (chambre_id, debut + timedelta(days=ecart)): prix
                for chambre_id, suite in lot.items()
                for ecart, prix in enumerate(suite)
            }
            _noter_envoi(plan_id, {cle: prix for cle, prix in envoyes.items() if cle in cellules})
    return len(cellules)


def _decouper(suites: dict[int, list[int]]) -> Iterator[dict[int, list[int]]]:
    """Répartit les chambres en lots qui respectent la limite de prix par appel."""
    lot: dict[int, list[int]] = {}
    for chambre_id, suite in suites.items():
        if lot and sum(map(len, lot.values())) + len(suite) > MAX_PRIX_PAR_APPEL:
            yield lot
            lot = {}
        lot[chambre_id] = suite
    yield lot


def _noter_envoi(plan_id: int, prix: dict[tuple[int, date], int]) -> None:
    """Note ce que WuBook vient d'accepter. Le prix d'ici, peut-être modifié pendant l'appel, n'est pas touché."""
    table = PrixJournalier.__table__
    requete = (
        sa.update(table)
        .where(
            table.c.plan_id == plan_id,
            table.c.chambre_id == sa.bindparam("chambre"),
            table.c.jour == sa.bindparam("date"),
        )
        .values(prix_wubook_centimes=sa.bindparam("prix"), prix_reference_centimes=sa.bindparam("prix"))
    )
    with get_session() as session:
        session.execute(
            requete,
            [{"chambre": chambre_id, "date": jour, "prix": valeur} for (chambre_id, jour), valeur in prix.items()],
        )
        session.commit()


def _supprimer_plans(client: ClientWired, choix: Comparaison) -> None:
    ids = [ecart.plan_id for ecart in choix.plans if ecart.nature == NatureEcartPlan.suppression]
    with get_session() as session:
        plans = session.exec(select(PlanTarifaire).where(PlanTarifaire.id.in_(ids)).order_by(PlanTarifaire.id)).all()
        for plan in sorted(plans, key=lambda plan: plan.type_plan != TypePlanTarifaire.virtuel):
            client.del_plan(plan.wubook_id)
            session.delete(plan)
            session.commit()


def _verifier_envoi(client: ClientWired, envoyes: dict[int, set[tuple[int, date]]]) -> int:
    """Relit les plans touchés et compte les prix envoyés que WuBook n'a pas gardés."""
    nb_non_retenus = 0
    for plan_id, cellules in envoyes.items():
        with get_session() as session:
            debut, fin = periode_tarifs(session)
            chambres = chambres_tarifs(session)
            plan_wubook_id = session.get_one(PlanTarifaire, plan_id).wubook_id
        prix = _lire_prix(client, plan_wubook_id, debut, fin, len(chambres))
        with get_session() as session:
            session.exec(select(PlanTarifaire).where(PlanTarifaire.id == plan_id).with_for_update()).one()
            avant = MatricePrix(session, plan_id, debut, fin).lignes
            envoye = {cle: avant[cle].wubook for cle in cellules if cle in avant}
            _enregistrer_prix(session, plan_id, debut, fin, prix, chambres)
            apres = MatricePrix(session, plan_id, debut, fin).lignes
            nb_non_retenus += sum(apres[cle].wubook != valeur for cle, valeur in envoye.items())
            session.commit()
    return nb_non_retenus


__all__ = [
    "Comparaison",
    "DifferencesPerimees",
    "GroupeEcarts",
    "NatureEcartPlan",
    "ResultatEnvoi",
    "ResultatLecture",
    "SynchronisationImpossible",
    "TarifInvalide",
    "comparer",
    "envoyer",
    "lire_wubook",
    "message_envoi_interdit",
    "telecharger",
    "verification_necessaire",
]
