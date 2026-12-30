"""Types de chambres et chambres virtuelles partagés avec WuBook : lecture, comparaison, envoi et téléchargement.

Une lecture ne crée ni n'écrase rien ici : elle remplit les champs encore vides et note l'état de WuBook. Les
différences se lisent ensuite en base, sans appel réseau, et l'utilisateur décide du sens.
"""

from collections import defaultdict
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from ma_receptionniste.cache_redis import verrou_distribue
from ma_receptionniste.db import get_session
from ma_receptionniste.disponibilites_wubook import environnement_instance, upload_disponibilites_autorise
from ma_receptionniste.erreurs_pg import est_violation_unicite
from ma_receptionniste.models import (
    Chambre,
    ChambreTarif,
    ChambreVirtuelle,
    Hotel,
    LiaisonWubook,
    NatureHebergement,
    Sejour,
    TypeChambre,
    VariationChambre,
)
from ma_receptionniste.photos_types import cles_photos, effacer_fichiers
from ma_receptionniste.tarifs import Origine, chambres_tarifs, format_montant, origine_ecart
from ma_receptionniste.tenant import exiger_hotel_id
from ma_receptionniste.wired import ChambreWired, ClientWired, ErreurWired
from ma_receptionniste.wubook import (
    ImportWubookImpossible,
    identifiants_wubook_hotel,
    liaison_wubook_hotel,
    message_identifiants_absents,
)

# WuBook limite les lectures par jour : au-delà de ce délai, la page vérifie d'elle-même les différences.
DELAI_VERIFICATION = timedelta(minutes=30)
MAX_CHAMBRES_WUBOOK = 80
PRIX_LIMITE_MINI_CENTIMES = 500

LIBELLES_NATURE: dict[NatureHebergement, str] = {
    NatureHebergement.chambre: "Chambre",
    NatureHebergement.appartement: "Appartement",
    NatureHebergement.lit: "Lit",
    NatureHebergement.unite: "Unité",
    NatureHebergement.bungalow: "Bungalow",
    NatureHebergement.tente: "Tente",
    NatureHebergement.villa: "Villa",
    NatureHebergement.chalet: "Chalet",
    NatureHebergement.camping_car: "Emplacement de camping-car",
}

_LIBELLES_CHAMPS: dict[str, str] = {
    "nom": "Nom",
    "nom_raccourci": "Nom raccourci",
    "capacite": "Personnes",
    "enfants": "Enfants",
    "prix_defaut_centimes": "Prix par défaut",
    "prix_mini_centimes": "Prix minimum",
    "prix_maxi_centimes": "Prix maximum",
    "nature": "Nature",
    "baisse_disponibilite": "Baisse de disponibilité",
    "channel_manager_uniquement": "Channel Manager uniquement",
    "parent_id": "Type parent",
}

_CHAMPS_TYPE: tuple[str, ...] = (
    "nom",
    "nom_raccourci",
    "capacite",
    "prix_defaut_centimes",
    "prix_mini_centimes",
    "prix_maxi_centimes",
    "nature",
    "channel_manager_uniquement",
)

_CHAMPS_VIRTUELLE: tuple[str, ...] = (
    "nom",
    "nom_raccourci",
    "capacite",
    "enfants",
    "prix_defaut_centimes",
    "prix_mini_centimes",
    "prix_maxi_centimes",
    "baisse_disponibilite",
    "channel_manager_uniquement",
    "parent_id",
)


class SynchronisationImpossible(ValueError):
    """L'échange avec WuBook a échoué ou n'est pas permis."""


class DifferencesPerimees(SynchronisationImpossible):
    """Les différences ne sont plus celles que l'utilisateur a vues : il doit les relire avant de décider."""


class NatureEcartType(StrEnum):
    creation = "creation"
    nouveau = "nouveau"
    suppression = "suppression"
    disparition = "disparition"
    champ = "champ"


@dataclass(frozen=True, slots=True)
class EcartType:
    cle: str
    nature: NatureEcartType
    origine: Origine
    virtuelle: bool
    objet_id: int | None
    wubook_id: int | None
    nom: str
    champ: str | None
    libelle: str
    ici: str
    wubook: str
    envoyable: bool
    telechargeable: bool


@dataclass(frozen=True, slots=True)
class ComparaisonTypes:
    ecarts: tuple[EcartType, ...]
    lue_le: datetime | None

    def __len__(self) -> int:
        return len(self.ecarts)

    def restreindre(self, cles: Collection[str]) -> "ComparaisonTypes":
        return replace(self, ecarts=tuple(ecart for ecart in self.ecarts if ecart.cle in cles))


@dataclass(frozen=True, slots=True)
class ResultatEnvoiTypes:
    nb_crees: int
    nb_modifies: int
    nb_supprimes: int
    non_retenus: tuple[str, ...]


# Connexion et garde-fous communs


def message_envoi_interdit() -> str | None:
    """Seule l'instance de production peut écrire sur WuBook, comme pour les disponibilités."""
    if upload_disponibilites_autorise():
        return None
    return (
        f"Instance « {environnement_instance()} » : l'envoi vers le Channel Manager est désactivé "
        "(APP_ENV=prod requis dans .env). Le téléchargement reste possible."
    )


@contextmanager
def client_wubook() -> Iterator[ClientWired]:
    """Connexion exclusive : deux échanges simultanés pour un même hôtel se marcheraient dessus."""
    if liaison_wubook_hotel() == LiaisonWubook.aucune:
        raise SynchronisationImpossible("Le Channel Manager n'est pas activé pour cet hôtel.")
    try:
        identifiants = identifiants_wubook_hotel()
    except ImportWubookImpossible as erreur:
        raise SynchronisationImpossible(str(erreur)) from erreur
    if identifiants is None:
        raise SynchronisationImpossible(message_identifiants_absents())
    try:
        with verrou_distribue(f"wubook:tarifs:{exiger_hotel_id()}", ttl_secondes=300, attente_max=2.0):
            with ClientWired(*identifiants) as client:
                yield client
    except TimeoutError as erreur:
        raise SynchronisationImpossible("Une synchronisation avec le Channel Manager est déjà en cours.") from erreur
    except ErreurWired as erreur:
        raise SynchronisationImpossible(str(erreur)) from erreur


# Représentation


def _texte(valeur: str | None) -> str | None:
    propre = (valeur or "").strip()
    return propre or None


def _centimes(prix: float | None) -> int | None:
    return None if prix is None else round(prix * 100)


def _definition_chambre_wired(chambre: ChambreWired) -> dict[str, Any]:
    brut = asdict(chambre)
    if brut["nature"] is not None:
        brut["nature"] = str(brut["nature"])
    brut["champs_inconnus"] = list(brut["champs_inconnus"])
    return brut


def _chambre_wired_depuis_definition(definition: dict[str, Any]) -> ChambreWired:
    nature = definition.get("nature")
    return ChambreWired(
        id=definition["id"],
        nom=definition["nom"],
        parent_id=definition.get("parent_id"),
        ancrage_id=definition.get("ancrage_id"),
        prix_mini_centimes=definition.get("prix_mini_centimes", 0),
        prix_maxi_centimes=definition.get("prix_maxi_centimes", 0),
        nom_raccourci=definition.get("nom_raccourci", ""),
        capacite=definition.get("capacite", 0),
        enfants=definition.get("enfants", 0),
        prix_defaut_centimes=definition.get("prix_defaut_centimes", 0),
        disponibilite=definition.get("disponibilite", 0),
        baisse_disponibilite=definition.get("baisse_disponibilite", 0),
        channel_manager_uniquement=bool(definition.get("channel_manager_uniquement", False)),
        nature=NatureHebergement(nature) if nature is not None else None,
        pensions=dict(definition.get("pensions") or {}),
        noms=dict(definition.get("noms") or {}),
        descriptions=dict(definition.get("descriptions") or {}),
        champs_inconnus=tuple(definition.get("champs_inconnus") or ()),
    )


def _etat_wubook(chambre: ChambreWired) -> dict[str, Any]:
    if chambre.parent_id is None:
        return {
            "nom": _texte(chambre.nom),
            "nom_raccourci": _texte(chambre.nom_raccourci),
            "capacite": chambre.capacite,
            "prix_defaut_centimes": chambre.prix_defaut_centimes,
            "prix_mini_centimes": chambre.prix_mini_centimes,
            "prix_maxi_centimes": chambre.prix_maxi_centimes,
            "nature": str(chambre.nature) if chambre.nature is not None else None,
            "channel_manager_uniquement": bool(chambre.channel_manager_uniquement),
        }
    return {
        "nom": _texte(chambre.nom),
        "nom_raccourci": _texte(chambre.nom_raccourci),
        "capacite": chambre.capacite,
        "enfants": chambre.enfants,
        "prix_defaut_centimes": chambre.prix_defaut_centimes,
        "prix_mini_centimes": chambre.prix_mini_centimes,
        "prix_maxi_centimes": chambre.prix_maxi_centimes,
        "baisse_disponibilite": chambre.baisse_disponibilite,
        "channel_manager_uniquement": bool(chambre.channel_manager_uniquement),
        "parent_id": chambre.parent_id,
    }


def _etat_local(
    objet: TypeChambre | ChambreVirtuelle,
    parents_wubook_id: dict[int, int | None],
) -> dict[str, Any]:
    if isinstance(objet, TypeChambre):
        return {
            "nom": _texte(objet.libelle),
            "nom_raccourci": _texte(objet.nom_raccourci),
            "capacite": objet.capacite,
            "prix_defaut_centimes": _centimes(objet.prix_defaut),
            "prix_mini_centimes": _centimes(objet.prix_mini),
            "prix_maxi_centimes": _centimes(objet.prix_maxi),
            "nature": str(objet.nature) if objet.nature is not None else None,
            "channel_manager_uniquement": bool(objet.channel_manager_uniquement),
        }
    return {
        "nom": _texte(objet.nom),
        "nom_raccourci": _texte(objet.nom_raccourci),
        "capacite": objet.capacite,
        "enfants": objet.enfants,
        "prix_defaut_centimes": _centimes(objet.prix_defaut),
        "prix_mini_centimes": _centimes(objet.prix_mini),
        "prix_maxi_centimes": _centimes(objet.prix_maxi),
        "baisse_disponibilite": objet.baisse_disponibilite,
        "channel_manager_uniquement": (
            None if objet.channel_manager_uniquement is None else bool(objet.channel_manager_uniquement)
        ),
        "parent_id": parents_wubook_id.get(objet.type_chambre_id),
    }


def _nom_affiche(objet: TypeChambre | ChambreVirtuelle) -> str:
    if isinstance(objet, TypeChambre):
        return _texte(objet.libelle) or _texte(objet.nom_raccourci) or ""
    return _texte(objet.nom) or _texte(objet.nom_raccourci) or ""


def _affecter_si_change(objet: Any, attribut: str, valeur: Any) -> None:
    if getattr(objet, attribut) != valeur:
        setattr(objet, attribut, valeur)


def _appliquer_champ(objet: TypeChambre | ChambreVirtuelle, champ: str, valeur: Any) -> None:
    match champ:
        case "nom":
            if isinstance(objet, TypeChambre):
                if valeur is not None:
                    _affecter_si_change(objet, "libelle", valeur)
            else:
                _affecter_si_change(objet, "nom", valeur)
        case "nom_raccourci":
            if isinstance(objet, TypeChambre):
                _affecter_si_change(objet, "nom_raccourci", valeur)
            elif valeur is not None:
                _affecter_si_change(objet, "nom_raccourci", valeur)
        case "capacite" | "enfants" | "baisse_disponibilite":
            _affecter_si_change(objet, champ, valeur)
        case "prix_defaut_centimes":
            if valeur is not None:
                _affecter_si_change(objet, "prix_defaut", valeur / 100)
        case "prix_mini_centimes":
            if valeur is not None:
                _affecter_si_change(objet, "prix_mini", valeur / 100)
        case "prix_maxi_centimes":
            _affecter_si_change(objet, "prix_maxi", None if valeur is None else valeur / 100)
        case "nature":
            _affecter_si_change(objet, "nature", None if valeur is None else NatureHebergement(valeur))
        case "channel_manager_uniquement":
            if isinstance(objet, TypeChambre):
                if valeur is not None:
                    _affecter_si_change(objet, "channel_manager_uniquement", bool(valeur))
            else:
                _affecter_si_change(objet, "channel_manager_uniquement", None if valeur is None else bool(valeur))


def _afficher_valeur(champ: str, valeur: Any) -> str:
    if valeur is None:
        return "Non renseigné"
    if champ == "prix_defaut_centimes":
        return f"{format_montant(valeur)} €"
    if champ in ("prix_mini_centimes", "prix_maxi_centimes"):
        return "Aucun" if valeur == 0 else f"{format_montant(valeur)} €"
    if champ == "channel_manager_uniquement":
        return "Oui" if valeur else "Non"
    if champ == "nature":
        return LIBELLES_NATURE[NatureHebergement(valeur)]
    return str(valeur)


def _raccourcis_pris(
    types: Collection[TypeChambre],
    virtuelles: Collection[ChambreVirtuelle],
) -> set[str]:
    pris: set[str] = set()
    for objet in (*types, *virtuelles):
        raccourci = _texte(objet.nom_raccourci)
        if raccourci is not None:
            pris.add(raccourci)
    return pris


def _usage(
    session: Session,
    objet: TypeChambre | ChambreVirtuelle,
    supprimes: Collection[int] = (),
) -> str | None:
    if isinstance(objet, ChambreVirtuelle):
        return None
    if session.exec(select(Chambre.id).where(Chambre.type_chambre_id == objet.id).limit(1)).first() is not None:
        return f"« {objet.libelle} » est utilisé par une chambre."
    if session.exec(select(Sejour.id).where(Sejour.type_chambre_id == objet.id).limit(1)).first() is not None:
        return f"« {objet.libelle} » est utilisé par un séjour."
    requete = select(ChambreVirtuelle.id).where(ChambreVirtuelle.type_chambre_id == objet.id)
    if supprimes:
        requete = requete.where(ChambreVirtuelle.id.notin_(supprimes))
    if session.exec(requete.limit(1)).first() is not None:
        return f"« {objet.libelle} » est utilisé par une chambre virtuelle."
    return None


# Lecture de WuBook


def _rapprocher_objet(
    objet: TypeChambre | ChambreVirtuelle,
    lue: ChambreWired,
    parents_wubook_id: dict[int, int | None],
    raccourcis_pris: set[str],
) -> None:
    ici = _etat_local(objet, parents_wubook_id)
    wb = _etat_wubook(lue)
    for champ, valeur in wb.items():
        if champ == "parent_id" or valeur is None:
            continue
        if champ == "prix_defaut_centimes" and lue.ancrage_id is not None:
            _appliquer_champ(objet, champ, valeur)
            continue
        if ici[champ] is not None:
            continue
        if champ == "nom_raccourci":
            if valeur in raccourcis_pris:
                continue
            raccourcis_pris.add(valeur)
        _appliquer_champ(objet, champ, valeur)

    ici = _etat_local(objet, parents_wubook_id)
    egales = {champ: valeur for champ, valeur in wb.items() if valeur == ici[champ]}
    nouvelle_reference = {**(objet.etat_reference or {}), **egales}
    _affecter_si_change(objet, "etat_reference", nouvelle_reference)


def enregistrer_chambres(session: Session, lues: list[ChambreWired]) -> dict[int, ChambreTarif]:
    """Enregistre les chambres lues dans `chambre_tarif` et rapproche les types locaux sans rien écraser."""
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
    chambres: dict[int, ChambreTarif] = {}
    for position, lue in enumerate(rangees):
        chambre = locales.pop(lue.id, None) or ChambreTarif(wubook_id=lue.id, nom=lue.nom)
        chambre.nom = lue.nom
        chambre.parent_wubook_id = lue.parent_id
        chambre.ancrage_wubook_id = lue.ancrage_id
        chambre.prix_mini_centimes = lue.prix_mini_centimes
        chambre.prix_maxi_centimes = lue.prix_maxi_centimes
        chambre.position = position
        chambre.definition = _definition_chambre_wired(lue)
        session.add(chambre)
        chambres[lue.id] = chambre
    for disparue in locales.values():
        session.delete(disparue)
    session.flush()
    ancrees = [chambre.id for chambre in chambres.values() if chambre.ancrage_wubook_id is not None]
    if ancrees:
        session.execute(
            sa.delete(VariationChambre).where(
                sa.or_(VariationChambre.chambre_id.in_(ancrees), VariationChambre.reference_id.in_(ancrees))
            )
        )

    reelles_lues = {lue.id: lue for lue in lues if lue.parent_id is None}
    virtuelles_lues = {lue.id: lue for lue in lues if lue.parent_id is not None}
    types = list(session.exec(select(TypeChambre).order_by(TypeChambre.id)).all())
    virtuelles = list(session.exec(select(ChambreVirtuelle).order_by(ChambreVirtuelle.id)).all())
    parents_wubook_id = {type_.id: type_.wubook_id for type_ in types}
    raccourcis_pris = _raccourcis_pris(types, virtuelles)

    virtuelles_supprimees = False
    for virtuelle in virtuelles:
        if virtuelle.wubook_id is None:
            continue
        lue = virtuelles_lues.get(virtuelle.wubook_id)
        if lue is not None:
            _rapprocher_objet(virtuelle, lue, parents_wubook_id, raccourcis_pris)
        elif virtuelle.a_supprimer:
            session.delete(virtuelle)
            virtuelles_supprimees = True
    if virtuelles_supprimees:
        session.flush()

    cles_a_effacer: list[str] = []
    for type_ in types:
        if type_.wubook_id is None:
            continue
        lue = reelles_lues.get(type_.wubook_id)
        if lue is not None:
            _rapprocher_objet(type_, lue, parents_wubook_id, raccourcis_pris)
        elif type_.a_supprimer and _usage(session, type_) is None:
            cles_a_effacer.extend(cles_photos(session, type_.id))
            session.delete(type_)
    if cles_a_effacer:

        def _effacer_apres_commit(_session: Session, cles: list[str] = cles_a_effacer) -> None:
            if cles:
                copie = list(cles)
                cles.clear()
                effacer_fichiers(copie)

        sa.event.listen(session, "after_commit", _effacer_apres_commit, once=True)
        sa.event.listen(session, "after_rollback", lambda _session, cles=cles_a_effacer: cles.clear(), once=True)

    session.execute(
        sa.update(Hotel).where(Hotel.id == exiger_hotel_id()).values(wubook_chambres_lues_le=datetime.now(UTC))
    )
    return chambres


def lire_types_wubook() -> None:
    """Lit les types de chambres et chambres virtuelles sur WuBook sans écraser les valeurs d'ici."""
    with client_wubook() as client:
        lues = client.fetch_rooms()
        with get_session() as session:
            if not lues and session.exec(select(ChambreTarif.id).limit(1)).first() is not None:
                raise SynchronisationImpossible(
                    "Le Channel Manager n'a renvoyé aucune chambre. Rien n'a été modifié."
                )
            enregistrer_chambres(session, lues)
            session.commit()


def verification_types_necessaire() -> bool:
    """Vrai si les types ont déjà été lus sur WuBook, mais que la dernière lecture est ancienne."""
    with get_session() as session:
        lue_le = session.exec(select(Hotel.wubook_chambres_lues_le).where(Hotel.id == exiger_hotel_id())).one()
    return lue_le is not None and datetime.now(UTC) - lue_le > DELAI_VERIFICATION


# Comparaison


def _comparer_objet(
    objet: TypeChambre | ChambreVirtuelle,
    lue: ChambreWired | None,
    parents_locaux: dict[int, TypeChambre],
    parents_wubook_id: dict[int, int | None],
    chambres_wb: dict[int, ChambreWired],
) -> Iterator[EcartType]:
    virtuelle = isinstance(objet, ChambreVirtuelle)
    prefixe = "virtuelle" if virtuelle else "type"
    nom = _nom_affiche(objet)

    if objet.wubook_id is None:
        if objet.a_supprimer:
            return
        yield EcartType(
            cle=f"{prefixe}:{objet.id}:creation",
            nature=NatureEcartType.creation,
            origine=Origine.ici,
            virtuelle=virtuelle,
            objet_id=objet.id,
            wubook_id=None,
            nom=nom,
            champ=None,
            libelle="Absent du Channel Manager",
            ici="Présent",
            wubook="Absent",
            envoyable=True,
            telechargeable=False,
        )
        return

    if lue is None:
        yield EcartType(
            cle=f"{prefixe}:{objet.id}:disparition",
            nature=NatureEcartType.disparition,
            origine=Origine.wubook,
            virtuelle=virtuelle,
            objet_id=objet.id,
            wubook_id=objet.wubook_id,
            nom=nom,
            champ=None,
            libelle="Supprimé sur le Channel Manager",
            ici="Présent",
            wubook="Absent",
            envoyable=True,
            telechargeable=True,
        )
        return

    if objet.a_supprimer:
        yield EcartType(
            cle=f"{prefixe}:{objet.id}:suppression",
            nature=NatureEcartType.suppression,
            origine=Origine.ici,
            virtuelle=virtuelle,
            objet_id=objet.id,
            wubook_id=objet.wubook_id,
            nom=nom,
            champ=None,
            libelle="À supprimer",
            ici="À supprimer",
            wubook="Présent",
            envoyable=True,
            telechargeable=True,
        )
        return

    ici = _etat_local(objet, parents_wubook_id)
    wb = _etat_wubook(lue)
    reference = objet.etat_reference or {}
    champs = _CHAMPS_VIRTUELLE if virtuelle else _CHAMPS_TYPE

    for champ in champs:
        if champ == "prix_defaut_centimes" and lue.ancrage_id is not None:
            continue
        if ici[champ] == wb[champ]:
            continue
        # Une valeur qui n'a jamais été identique des deux côtés ne dit pas lequel a changé.
        origine = origine_ecart(ici[champ], reference[champ], wb[champ]) if champ in reference else Origine.deux
        if champ == "parent_id":
            parent_local = parents_locaux.get(objet.type_chambre_id)
            texte_ici = _nom_affiche(parent_local) if parent_local is not None else "Non renseigné"
            wb_parent_id = wb["parent_id"]
            if wb_parent_id is None:
                texte_wb = "Non renseigné"
            elif wb_parent_id in chambres_wb:
                texte_wb = chambres_wb[wb_parent_id].nom
            else:
                texte_wb = f"Chambre {wb_parent_id}"
        else:
            texte_ici = _afficher_valeur(champ, ici[champ])
            texte_wb = _afficher_valeur(champ, wb[champ])
        yield EcartType(
            cle=f"{prefixe}:{objet.id}:{champ}",
            nature=NatureEcartType.champ,
            origine=origine,
            virtuelle=virtuelle,
            objet_id=objet.id,
            wubook_id=objet.wubook_id,
            nom=nom,
            champ=champ,
            libelle=_LIBELLES_CHAMPS[champ],
            ici=texte_ici,
            wubook=texte_wb,
            envoyable=champ != "parent_id",
            telechargeable=True,
        )


def comparer_types(session: Session | None = None) -> ComparaisonTypes:
    """Différences entre les types et virtuelles d'ici et la dernière lecture de WuBook."""
    if session is None:
        with get_session() as nouvelle:
            return comparer_types(nouvelle)
    liaison, lue_le = session.exec(
        select(Hotel.wubook_liaison, Hotel.wubook_chambres_lues_le).where(Hotel.id == exiger_hotel_id())
    ).one()
    if LiaisonWubook(liaison) == LiaisonWubook.aucune or lue_le is None:
        return ComparaisonTypes(ecarts=(), lue_le=None)

    chambres_lues = [
        _chambre_wired_depuis_definition(ligne.definition)
        for ligne in chambres_tarifs(session)
        if ligne.definition is not None
    ]
    chambres_wb = {chambre.id: chambre for chambre in chambres_lues}
    reelles_wb = {chambre.id: chambre for chambre in chambres_lues if chambre.parent_id is None}
    virtuelles_wb = {chambre.id: chambre for chambre in chambres_lues if chambre.parent_id is not None}

    types = sorted(
        session.exec(select(TypeChambre)).all(),
        key=lambda type_: (type_.libelle.casefold(), type_.id or 0),
    )
    virtuelles = list(session.exec(select(ChambreVirtuelle)).all())
    virtuelles_par_type: dict[int, list[ChambreVirtuelle]] = defaultdict(list)
    for virtuelle in virtuelles:
        virtuelles_par_type[virtuelle.type_chambre_id].append(virtuelle)

    parents_locaux = {type_.id: type_ for type_ in types}
    parents_wubook_id = {type_.id: type_.wubook_id for type_ in types}

    ecarts: list[EcartType] = []
    for type_ in types:
        lue = reelles_wb.get(type_.wubook_id) if type_.wubook_id is not None else None
        ecarts.extend(_comparer_objet(type_, lue, parents_locaux, parents_wubook_id, chambres_wb))
        siennes = sorted(
            virtuelles_par_type.get(type_.id, ()),
            key=lambda virtuelle: (_nom_affiche(virtuelle).casefold(), virtuelle.id or 0),
        )
        for virtuelle in siennes:
            lue_virtuelle = virtuelles_wb.get(virtuelle.wubook_id) if virtuelle.wubook_id is not None else None
            ecarts.extend(_comparer_objet(virtuelle, lue_virtuelle, parents_locaux, parents_wubook_id, chambres_wb))

    types_lies = {type_.wubook_id for type_ in types if type_.wubook_id is not None}
    virtuelles_liees = {virtuelle.wubook_id for virtuelle in virtuelles if virtuelle.wubook_id is not None}
    for chambre in chambres_lues:
        est_virtuelle = chambre.parent_id is not None
        if chambre.id in (virtuelles_liees if est_virtuelle else types_lies):
            continue
        ecarts.append(
            EcartType(
                cle=f"wubook:{chambre.id}:nouveau",
                nature=NatureEcartType.nouveau,
                origine=Origine.wubook,
                virtuelle=est_virtuelle,
                objet_id=None,
                wubook_id=chambre.id,
                nom=_texte(chambre.nom) or _texte(chambre.nom_raccourci) or f"Chambre {chambre.id}",
                champ=None,
                libelle="Absent d'ici",
                ici="Absent",
                wubook="Présent",
                envoyable=False,
                telechargeable=True,
            )
        )

    return ComparaisonTypes(ecarts=tuple(ecarts), lue_le=lue_le)


def _exiger_a_jour(session: Session, choix: ComparaisonTypes) -> None:
    actuelle = comparer_types(session)
    if not set(choix.ecarts) <= set(actuelle.ecarts):
        raise DifferencesPerimees("Des types ont changé entre-temps. Rien n'a été fait : relisez les différences.")


# Téléchargement (WuBook → ici)


def telecharger_types(choix: ComparaisonTypes) -> None:
    """Applique ici les valeurs de WuBook pour les différences choisies, en une seule transaction."""
    if any(not ecart.telechargeable for ecart in choix.ecarts):
        raise SynchronisationImpossible("Une différence choisie ne peut pas être téléchargée.")
    if not choix.ecarts:
        return

    cles_a_effacer: list[str] = []
    with get_session() as session:
        types = {
            type_.id: type_
            for type_ in session.exec(select(TypeChambre).order_by(TypeChambre.id).with_for_update()).all()
        }
        virtuelles = {
            virtuelle.id: virtuelle
            for virtuelle in session.exec(
                select(ChambreVirtuelle).order_by(ChambreVirtuelle.id).with_for_update()
            ).all()
        }
        _exiger_a_jour(session, choix)

        chambres_wb = {
            ligne.wubook_id: _chambre_wired_depuis_definition(ligne.definition)
            for ligne in chambres_tarifs(session)
            if ligne.definition is not None
        }
        types_par_wubook = {type_.wubook_id: type_ for type_ in types.values() if type_.wubook_id is not None}

        try:
            # 1. Disparitions : virtuelles d'abord, puis types réels.
            disparitions_virtuelles = {
                ecart.objet_id
                for ecart in choix.ecarts
                if ecart.nature == NatureEcartType.disparition and ecart.virtuelle and ecart.objet_id is not None
            }
            for virtuelle_id in disparitions_virtuelles:
                virtuelle = virtuelles.pop(virtuelle_id)
                session.delete(virtuelle)
            if disparitions_virtuelles:
                session.flush()

            for ecart in choix.ecarts:
                if ecart.nature == NatureEcartType.disparition and not ecart.virtuelle and ecart.objet_id is not None:
                    type_ = types[ecart.objet_id]
                    if (raison := _usage(session, type_, disparitions_virtuelles)) is not None:
                        raise SynchronisationImpossible(raison)
                    types.pop(type_.id)
                    if type_.wubook_id is not None:
                        types_par_wubook.pop(type_.wubook_id, None)
                    cles_a_effacer.extend(cles_photos(session, type_.id))
                    session.delete(type_)
            session.flush()

            # 2. Nouveaux : types réels d'abord, puis virtuelles.
            nouveaux = [ecart for ecart in choix.ecarts if ecart.nature == NatureEcartType.nouveau]
            for ecart in sorted(nouveaux, key=lambda ecart: ecart.virtuelle):
                lue = chambres_wb[ecart.wubook_id]
                wb = _etat_wubook(lue)
                if not ecart.virtuelle:
                    for existant in types.values():
                        if existant.wubook_id is not None:
                            continue
                        if _texte(existant.libelle) == wb["nom"] or (
                            wb["nom_raccourci"] is not None and _texte(existant.nom_raccourci) == wb["nom_raccourci"]
                        ):
                            raise SynchronisationImpossible(
                                f"« {existant.libelle} » existe déjà ici : reliez-le au type Channel Manager "
                                "au lieu de le télécharger."
                            )
                    nouveau_type = TypeChambre(
                        wubook_id=lue.id,
                        libelle=wb["nom"] or lue.nom,
                        nom_raccourci=wb["nom_raccourci"],
                        capacite=wb["capacite"],
                        prix_defaut=(wb["prix_defaut_centimes"] or 0) / 100,
                        prix_mini=(wb["prix_mini_centimes"] or 0) / 100,
                        prix_maxi=(wb["prix_maxi_centimes"] or 0) / 100,
                        nature=NatureHebergement(wb["nature"]) if wb["nature"] is not None else None,
                        channel_manager_uniquement=bool(wb["channel_manager_uniquement"]),
                        etat_reference=dict(wb),
                    )
                    session.add(nouveau_type)
                    session.flush()
                    types[nouveau_type.id] = nouveau_type
                    types_par_wubook[lue.id] = nouveau_type
                else:
                    parent = types_par_wubook.get(lue.parent_id)
                    if parent is None:
                        nom_parent = (
                            chambres_wb[lue.parent_id].nom if lue.parent_id in chambres_wb else str(lue.parent_id)
                        )
                        raise SynchronisationImpossible(f"Téléchargez d'abord le type « {nom_parent} ».")
                    for existante in virtuelles.values():
                        if existante.wubook_id is not None:
                            continue
                        if wb["nom_raccourci"] is not None and _texte(existante.nom_raccourci) == wb["nom_raccourci"]:
                            raise SynchronisationImpossible(
                                f"« {_nom_affiche(existante)} » existe déjà ici : reliez-le au type Channel Manager "
                                "au lieu de le télécharger."
                            )
                    nouvelle_virtuelle = ChambreVirtuelle(
                        wubook_id=lue.id,
                        type_chambre_id=parent.id,
                        nom=wb["nom"],
                        nom_raccourci=wb["nom_raccourci"] or "",
                        capacite=wb["capacite"],
                        enfants=wb["enfants"],
                        prix_defaut=(wb["prix_defaut_centimes"] or 0) / 100,
                        prix_mini=(wb["prix_mini_centimes"] or 0) / 100,
                        prix_maxi=(wb["prix_maxi_centimes"] or 0) / 100,
                        baisse_disponibilite=wb["baisse_disponibilite"],
                        channel_manager_uniquement=bool(wb["channel_manager_uniquement"]),
                        etat_reference=dict(wb),
                    )
                    session.add(nouvelle_virtuelle)
                    session.flush()
                    virtuelles[nouvelle_virtuelle.id] = nouvelle_virtuelle

            # 3. Annulation des suppressions locales.
            for ecart in choix.ecarts:
                if ecart.nature == NatureEcartType.suppression and ecart.objet_id is not None:
                    objet = virtuelles[ecart.objet_id] if ecart.virtuelle else types[ecart.objet_id]
                    _affecter_si_change(objet, "a_supprimer", False)

            # 4. Champs modifiés.
            for ecart in choix.ecarts:
                if ecart.nature != NatureEcartType.champ or ecart.objet_id is None or ecart.champ is None:
                    continue
                objet = virtuelles[ecart.objet_id] if ecart.virtuelle else types[ecart.objet_id]
                lue = chambres_wb[objet.wubook_id]
                wb = _etat_wubook(lue)
                valeur = wb[ecart.champ]
                if ecart.champ == "parent_id":
                    parent = types_par_wubook.get(valeur)
                    if parent is None:
                        nom_parent = chambres_wb[valeur].nom if valeur in chambres_wb else str(valeur)
                        raise SynchronisationImpossible(f"Téléchargez d'abord le type « {nom_parent} ».")
                    _affecter_si_change(objet, "type_chambre_id", parent.id)
                else:
                    _appliquer_champ(objet, ecart.champ, valeur)
                nouvelle_reference = {**(objet.etat_reference or {}), ecart.champ: valeur}
                _affecter_si_change(objet, "etat_reference", nouvelle_reference)

            session.commit()
        except IntegrityError as erreur:
            session.rollback()
            if est_violation_unicite(erreur):
                raise SynchronisationImpossible(
                    "Un nom ou un nom raccourci est déjà utilisé ici. Rien n'a été téléchargé."
                ) from erreur
            raise
    if cles_a_effacer:
        effacer_fichiers(cles_a_effacer)


# Envoi (ici → WuBook)


def _chambre_pour_creation(
    objet: TypeChambre | ChambreVirtuelle,
    parents_wubook_id: dict[int, int | None],
) -> ChambreWired:
    ici = _etat_local(objet, parents_wubook_id)
    if isinstance(objet, TypeChambre):
        return ChambreWired(
            id=0,
            nom=ici["nom"] or "",
            nom_raccourci=ici["nom_raccourci"] or "",
            capacite=ici["capacite"] if ici["capacite"] is not None else 0,
            prix_defaut_centimes=ici["prix_defaut_centimes"] if ici["prix_defaut_centimes"] is not None else 0,
            prix_mini_centimes=ici["prix_mini_centimes"] if ici["prix_mini_centimes"] is not None else 0,
            prix_maxi_centimes=ici["prix_maxi_centimes"] if ici["prix_maxi_centimes"] is not None else 0,
            disponibilite=0,
            channel_manager_uniquement=bool(ici["channel_manager_uniquement"]),
            nature=NatureHebergement(ici["nature"]) if ici["nature"] is not None else NatureHebergement.chambre,
        )
    return ChambreWired(
        id=0,
        nom=ici["nom"] or "",
        parent_id=ici["parent_id"],
        nom_raccourci=ici["nom_raccourci"] or "",
        capacite=ici["capacite"] if ici["capacite"] is not None else 0,
        enfants=ici["enfants"] if ici["enfants"] is not None else 0,
        prix_defaut_centimes=ici["prix_defaut_centimes"] if ici["prix_defaut_centimes"] is not None else 0,
        prix_mini_centimes=ici["prix_mini_centimes"] if ici["prix_mini_centimes"] is not None else 0,
        prix_maxi_centimes=ici["prix_maxi_centimes"] if ici["prix_maxi_centimes"] is not None else 0,
        baisse_disponibilite=ici["baisse_disponibilite"] if ici["baisse_disponibilite"] is not None else 0,
        channel_manager_uniquement=bool(ici["channel_manager_uniquement"]),
    )


def _chambre_pour_modification(
    base: ChambreWired,
    objet: TypeChambre | ChambreVirtuelle,
    champs: Collection[str],
    parents_wubook_id: dict[int, int | None],
) -> ChambreWired:
    ici = _etat_local(objet, parents_wubook_id)
    remplacements: dict[str, Any] = {}
    for champ in champs:
        valeur = ici[champ]
        match champ:
            case "nom" | "nom_raccourci":
                remplacements[champ] = valeur or ""
            case (
                "capacite"
                | "enfants"
                | "prix_defaut_centimes"
                | "prix_mini_centimes"
                | "prix_maxi_centimes"
                | "baisse_disponibilite"
            ):
                remplacements[champ] = valeur if valeur is not None else 0
            case "channel_manager_uniquement":
                remplacements[champ] = bool(valeur)
            case "nature":
                remplacements[champ] = NatureHebergement(valeur) if valeur is not None else NatureHebergement.chambre
    return replace(base, **remplacements)


def _valider_chambre_envoi(chambre: ChambreWired, nom_secours: str, *, modification: bool) -> None:
    nom = chambre.nom.strip() or nom_secours
    if modification and chambre.champs_inconnus:
        champs = ", ".join(chambre.champs_inconnus)
        raise SynchronisationImpossible(
            f"« {nom} » contient une information que l'application ne sait pas renvoyer au Channel Manager "
            f"({champs}). Rien n'a été envoyé pour ne pas l'effacer."
        )
    if not chambre.nom.strip():
        raise SynchronisationImpossible(f"« {nom} » : renseignez le nom.")
    raccourci = chambre.nom_raccourci.strip()
    if not 1 <= len(raccourci) <= 4:
        raise SynchronisationImpossible(f"« {nom} » : renseignez un nom raccourci de 1 à 4 caractères.")
    if chambre.capacite < 1:
        raise SynchronisationImpossible(f"« {nom} » : renseignez la capacité.")
    if chambre.enfants < 0 or chambre.enfants >= chambre.capacite:
        raise SynchronisationImpossible(
            f"« {nom} » : le nombre d'enfants doit être compris entre 0 et {chambre.capacite - 1}."
        )
    if chambre.prix_defaut_centimes <= 0:
        raise SynchronisationImpossible(f"« {nom} » : renseignez un prix par défaut supérieur à 0 €.")
    if chambre.prix_mini_centimes < 0 or 0 < chambre.prix_mini_centimes < PRIX_LIMITE_MINI_CENTIMES:
        raise SynchronisationImpossible(f"« {nom} » : le prix minimum doit être à 0 € ou d'au moins 5 €.")
    if chambre.prix_maxi_centimes < 0 or 0 < chambre.prix_maxi_centimes < PRIX_LIMITE_MINI_CENTIMES:
        raise SynchronisationImpossible(f"« {nom} » : le prix maximum doit être à 0 € ou d'au moins 5 €.")
    if chambre.prix_maxi_centimes != 0 and chambre.prix_mini_centimes > chambre.prix_maxi_centimes:
        raise SynchronisationImpossible(f"« {nom} » : le prix minimum dépasse le prix maximum.")
    if chambre.baisse_disponibilite < 0:
        raise SynchronisationImpossible(f"« {nom} » : la baisse de disponibilité ne peut pas être négative.")


def _noter_chambre_tarif(session: Session, chambre: ChambreWired) -> None:
    ligne = session.exec(select(ChambreTarif).where(ChambreTarif.wubook_id == chambre.id)).first()
    if ligne is None:
        max_pos = session.exec(select(sa.func.coalesce(sa.func.max(ChambreTarif.position), -1))).one()
        ligne = ChambreTarif(wubook_id=chambre.id, nom=chambre.nom, position=max_pos + 1)
    ligne.nom = chambre.nom
    ligne.parent_wubook_id = chambre.parent_id
    ligne.ancrage_wubook_id = chambre.ancrage_id
    ligne.prix_mini_centimes = chambre.prix_mini_centimes
    ligne.prix_maxi_centimes = chambre.prix_maxi_centimes
    ligne.definition = _definition_chambre_wired(chambre)
    session.add(ligne)


def _preparer_envoi(
    session: Session,
    choix: ComparaisonTypes,
    lues: list[ChambreWired],
) -> tuple[
    list[tuple[int, int]],
    list[tuple[int, int]],
    list[tuple[bool, int, set[str], ChambreWired]],
    list[tuple[int, ChambreWired]],
    list[tuple[int, ChambreWired]],
]:
    types = {type_.id: type_ for type_ in session.exec(select(TypeChambre)).all()}
    virtuelles = {virtuelle.id: virtuelle for virtuelle in session.exec(select(ChambreVirtuelle)).all()}
    parents_wubook_id = {type_.id: type_.wubook_id for type_ in types.values()}
    lues_par_id = {chambre.id: chambre for chambre in lues}

    supp_virtuelles: list[tuple[int, int]] = []
    supp_types: list[tuple[int, int]] = []
    mod_types_champs: dict[int, set[str]] = defaultdict(set)
    mod_virtuelles_champs: dict[int, set[str]] = defaultdict(set)
    creer_types_ids: list[int] = []
    creer_virtuelles_ids: list[int] = []

    for ecart in choix.ecarts:
        if ecart.objet_id is None:
            continue
        match ecart.nature:
            case NatureEcartType.suppression:
                if ecart.virtuelle:
                    supp_virtuelles.append((ecart.objet_id, virtuelles[ecart.objet_id].wubook_id))
                else:
                    supp_types.append((ecart.objet_id, types[ecart.objet_id].wubook_id))
            case NatureEcartType.champ:
                if ecart.champ is not None:
                    if ecart.virtuelle:
                        mod_virtuelles_champs[ecart.objet_id].add(ecart.champ)
                    else:
                        mod_types_champs[ecart.objet_id].add(ecart.champ)
            case NatureEcartType.creation | NatureEcartType.disparition:
                if ecart.virtuelle:
                    creer_virtuelles_ids.append(ecart.objet_id)
                else:
                    creer_types_ids.append(ecart.objet_id)

    supp_virtuelles_ids = {vid for vid, _ in supp_virtuelles}
    wubook_ids_supprimes = {wid for _, wid in supp_virtuelles} | {wid for _, wid in supp_types}
    creer_types_set = set(creer_types_ids)

    for type_id, type_wubook_id in supp_types:
        type_ = types[type_id]
        if (raison := _usage(session, type_, supp_virtuelles_ids)) is not None:
            raise SynchronisationImpossible(raison)
        for chambre in lues:
            if chambre.parent_id == type_wubook_id and chambre.id not in wubook_ids_supprimes:
                raise SynchronisationImpossible(
                    f"« {type_.libelle} » a encore une chambre virtuelle sur le Channel Manager (« {chambre.nom} ») : "
                    "supprimez-la d'abord."
                )

    reelles_presentes_wb = {chambre.id for chambre in lues if chambre.parent_id is None} - wubook_ids_supprimes
    for virtuelle_id in creer_virtuelles_ids:
        parent = types[virtuelles[virtuelle_id].type_chambre_id]
        if parent.wubook_id not in reelles_presentes_wb and parent.id not in creer_types_set:
            raise SynchronisationImpossible(f"Envoyez aussi le type « {parent.libelle} ».")

    modifications: list[tuple[bool, int, set[str], ChambreWired]] = []
    wubook_ids_modifies: set[int] = set()
    for type_id, champs in mod_types_champs.items():
        type_ = types[type_id]
        cible = _chambre_pour_modification(lues_par_id[type_.wubook_id], type_, champs, parents_wubook_id)
        _valider_chambre_envoi(cible, _nom_affiche(type_), modification=True)
        modifications.append((False, type_id, champs, cible))
        wubook_ids_modifies.add(type_.wubook_id)
    for virtuelle_id, champs in mod_virtuelles_champs.items():
        virtuelle = virtuelles[virtuelle_id]
        cible = _chambre_pour_modification(lues_par_id[virtuelle.wubook_id], virtuelle, champs, parents_wubook_id)
        _valider_chambre_envoi(cible, _nom_affiche(virtuelle), modification=True)
        modifications.append((True, virtuelle_id, champs, cible))
        wubook_ids_modifies.add(virtuelle.wubook_id)

    creations_types: list[tuple[int, ChambreWired]] = []
    for type_id in creer_types_ids:
        type_ = types[type_id]
        cible = _chambre_pour_creation(type_, parents_wubook_id)
        _valider_chambre_envoi(cible, _nom_affiche(type_), modification=False)
        creations_types.append((type_id, cible))

    creations_virtuelles: list[tuple[int, ChambreWired]] = []
    for virtuelle_id in creer_virtuelles_ids:
        virtuelle = virtuelles[virtuelle_id]
        cible = _chambre_pour_creation(virtuelle, parents_wubook_id)
        _valider_chambre_envoi(cible, _nom_affiche(virtuelle), modification=False)
        creations_virtuelles.append((virtuelle_id, cible))

    # État final sur WuBook : unicité des noms raccourcis et limite de 80 chambres.
    finales: list[tuple[str, str]] = [
        (chambre.nom, chambre.nom_raccourci.strip())
        for chambre in lues
        if chambre.id not in wubook_ids_supprimes and chambre.id not in wubook_ids_modifies
    ]
    finales.extend((cible.nom, cible.nom_raccourci.strip()) for _, _, _, cible in modifications)
    finales.extend((cible.nom, cible.nom_raccourci.strip()) for _, cible in creations_types)
    finales.extend((cible.nom, cible.nom_raccourci.strip()) for _, cible in creations_virtuelles)

    vus: dict[str, str] = {}
    for nom, raccourci in finales:
        if raccourci in vus:
            raise SynchronisationImpossible(
                f"Le nom raccourci « {raccourci} » est utilisé par « {vus[raccourci]} » et « {nom} »."
            )
        vus[raccourci] = nom

    if len(finales) > MAX_CHAMBRES_WUBOOK:
        raise SynchronisationImpossible(f"Le Channel Manager accepte {MAX_CHAMBRES_WUBOOK} chambres au maximum.")

    return supp_virtuelles, supp_types, modifications, creations_types, creations_virtuelles


def envoyer_types(choix: ComparaisonTypes) -> ResultatEnvoiTypes:
    """Écrit sur WuBook les différences choisies, puis relit les chambres pour vérifier."""
    if (interdit := message_envoi_interdit()) is not None:
        raise SynchronisationImpossible(interdit)
    if any(not ecart.envoyable for ecart in choix.ecarts):
        raise SynchronisationImpossible("Une différence choisie ne peut pas être envoyée vers le Channel Manager.")
    if not choix.ecarts:
        return ResultatEnvoiTypes(0, 0, 0, ())

    with client_wubook() as client:
        lues = client.fetch_rooms()
        with get_session() as session:
            if not lues and session.exec(select(ChambreTarif.id).limit(1)).first() is not None:
                raise SynchronisationImpossible(
                    "Le Channel Manager n'a renvoyé aucune chambre. Rien n'a été modifié."
                )
            enregistrer_chambres(session, lues)
            session.commit()

        with get_session() as session:
            _exiger_a_jour(session, choix)
            supp_virtuelles, supp_types, modifications, creations_types, creations_virtuelles = _preparer_envoi(
                session, choix, lues
            )

        nb_supprimes = 0
        nb_modifies = 0
        nb_crees = 0
        attendus: list[tuple[int, str, str, Any]] = []

        # 1. Supprimer les virtuelles.
        for virtuelle_id, wubook_id in supp_virtuelles:
            client.del_room(wubook_id)
            with get_session() as session:
                virtuelle = session.get(ChambreVirtuelle, virtuelle_id)
                if virtuelle is not None:
                    session.delete(virtuelle)
                session.execute(sa.delete(ChambreTarif).where(ChambreTarif.wubook_id == wubook_id))
                session.commit()
            nb_supprimes += 1

        # 2. Supprimer les types réels.
        for type_id, wubook_id in supp_types:
            client.del_room(wubook_id)
            cles_type: list[str] = []
            with get_session() as session:
                type_ = session.get(TypeChambre, type_id)
                if type_ is not None:
                    cles_type = cles_photos(session, type_.id)
                    session.delete(type_)
                session.execute(sa.delete(ChambreTarif).where(ChambreTarif.wubook_id == wubook_id))
                session.commit()
            if cles_type:
                effacer_fichiers(cles_type)
            nb_supprimes += 1

        # 3. Modifier les chambres existantes (un seul appel par chambre).
        for est_virtuelle, objet_id, champs, cible in modifications:
            if est_virtuelle:
                client.mod_virtual_room(cible)
            else:
                client.mod_room(cible)
            wb_cible = _etat_wubook(cible)
            with get_session() as session:
                modele = ChambreVirtuelle if est_virtuelle else TypeChambre
                objet = session.get_one(modele, objet_id)
                _noter_chambre_tarif(session, cible)
                nouvelle_reference = {**(objet.etat_reference or {}), **{champ: wb_cible[champ] for champ in champs}}
                _affecter_si_change(objet, "etat_reference", nouvelle_reference)
                session.commit()
            for champ in _CHAMPS_VIRTUELLE if est_virtuelle else _CHAMPS_TYPE:
                if champ in champs:
                    attendus.append((cible.id, cible.nom, champ, wb_cible[champ]))
            nb_modifies += 1

        # 4. Créer les types réels.
        for type_id, cible in creations_types:
            nouveau_id = client.new_room(cible)
            creee = replace(cible, id=nouveau_id)
            wb_creee = _etat_wubook(creee)
            with get_session() as session:
                type_ = session.get_one(TypeChambre, type_id)
                type_.wubook_id = nouveau_id
                _affecter_si_change(type_, "a_supprimer", False)
                types_session = list(session.exec(select(TypeChambre)).all())
                virtuelles_session = list(session.exec(select(ChambreVirtuelle)).all())
                _rapprocher_objet(
                    type_,
                    creee,
                    {t.id: t.wubook_id for t in types_session},
                    _raccourcis_pris(types_session, virtuelles_session),
                )
                _noter_chambre_tarif(session, creee)
                session.commit()
            for champ in _CHAMPS_TYPE:
                attendus.append((nouveau_id, creee.nom, champ, wb_creee[champ]))
            nb_crees += 1

        # 5. Créer les chambres virtuelles.
        for virtuelle_id, cible in creations_virtuelles:
            with get_session() as session:
                virtuelle = session.get_one(ChambreVirtuelle, virtuelle_id)
                parent = session.get_one(TypeChambre, virtuelle.type_chambre_id)
                parent_wubook_id = parent.wubook_id
            cible_liee = replace(cible, parent_id=parent_wubook_id)
            nouveau_id = client.new_virtual_room(cible_liee)
            creee = replace(cible_liee, id=nouveau_id)
            wb_creee = _etat_wubook(creee)
            with get_session() as session:
                virtuelle = session.get_one(ChambreVirtuelle, virtuelle_id)
                virtuelle.wubook_id = nouveau_id
                _affecter_si_change(virtuelle, "a_supprimer", False)
                types_session = list(session.exec(select(TypeChambre)).all())
                virtuelles_session = list(session.exec(select(ChambreVirtuelle)).all())
                _rapprocher_objet(
                    virtuelle,
                    creee,
                    {t.id: t.wubook_id for t in types_session},
                    _raccourcis_pris(types_session, virtuelles_session),
                )
                _noter_chambre_tarif(session, creee)
                session.commit()
            for champ in _CHAMPS_VIRTUELLE:
                attendus.append((nouveau_id, creee.nom, champ, wb_creee[champ]))
            nb_crees += 1

        # Relecture et contrôle des valeurs retenues par WuBook.
        relues = client.fetch_rooms()
        with get_session() as session:
            if relues or session.exec(select(ChambreTarif.id).limit(1)).first() is None:
                enregistrer_chambres(session, relues)
                session.commit()

    relues_par_id = {chambre.id: chambre for chambre in relues}
    non_retenus: list[str] = []
    for wubook_id, nom, champ, attendu in attendus:
        relue = relues_par_id.get(wubook_id)
        if relue is None:
            if nom not in non_retenus:
                non_retenus.append(nom)
            continue
        if champ == "prix_defaut_centimes" and relue.ancrage_id is not None:
            continue
        if _etat_wubook(relue)[champ] != attendu:
            non_retenus.append(f"{nom} · {_LIBELLES_CHAMPS[champ]}")

    return ResultatEnvoiTypes(
        nb_crees=nb_crees,
        nb_modifies=nb_modifies,
        nb_supprimes=nb_supprimes,
        non_retenus=tuple(non_retenus),
    )


# Lien manuel


def relier(virtuelle: bool, objet_id: int, wubook_id: int) -> None:
    """Relie un type ou une virtuelle d'ici à une chambre WuBook de la dernière lecture, sans appel réseau."""
    with get_session() as session:
        modele = ChambreVirtuelle if virtuelle else TypeChambre
        objet = session.get(modele, objet_id)
        if objet is None:
            raise SynchronisationImpossible(
                "Cette chambre virtuelle est introuvable." if virtuelle else "Ce type de chambre est introuvable."
            )
        if objet.wubook_id is not None:
            raise SynchronisationImpossible("Cet élément est déjà relié au Channel Manager.")

        chambre_tarif = session.exec(select(ChambreTarif).where(ChambreTarif.wubook_id == wubook_id)).first()
        if chambre_tarif is None or chambre_tarif.definition is None:
            raise SynchronisationImpossible(
                "Cette chambre Channel Manager est inconnue : relisez d'abord le Channel Manager."
            )
        lue = _chambre_wired_depuis_definition(chambre_tarif.definition)

        if (lue.parent_id is not None) != virtuelle:
            raise SynchronisationImpossible(
                "Cette chambre Channel Manager n'est pas de la même nature (réelle ou virtuelle)."
            )

        deja_lie = session.exec(select(modele.id).where(modele.wubook_id == wubook_id).limit(1)).first()
        if deja_lie is not None:
            raise SynchronisationImpossible("Cette chambre Channel Manager est déjà reliée à un autre élément ici.")

        if virtuelle:
            parent = session.get_one(TypeChambre, objet.type_chambre_id)
            if parent.wubook_id != lue.parent_id:
                raise SynchronisationImpossible(f"Reliez d'abord le type « {parent.libelle} ».")

        types = list(session.exec(select(TypeChambre)).all())
        virtuelles = list(session.exec(select(ChambreVirtuelle)).all())
        parents_wubook_id = {type_.id: type_.wubook_id for type_ in types}
        raccourcis_pris = _raccourcis_pris(types, virtuelles)

        objet.wubook_id = wubook_id
        _rapprocher_objet(objet, lue, parents_wubook_id, raccourcis_pris)
        session.commit()


__all__ = [
    "ComparaisonTypes",
    "DELAI_VERIFICATION",
    "DifferencesPerimees",
    "EcartType",
    "LIBELLES_NATURE",
    "NatureEcartType",
    "ResultatEnvoiTypes",
    "SynchronisationImpossible",
    "client_wubook",
    "comparer_types",
    "enregistrer_chambres",
    "envoyer_types",
    "lire_types_wubook",
    "message_envoi_interdit",
    "relier",
    "telecharger_types",
    "verification_types_necessaire",
]
