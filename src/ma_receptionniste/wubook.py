import math
from collections import Counter
from dataclasses import dataclass
from uuid import uuid4
from xmlrpc.client import Error as XmlRpcError

from handling_rooms import HandlingRooms, Room
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError
from sqlmodel import delete, select, update
from wubook import Wubook
from wubook.handling_prices import HandlingPrices

from ma_receptionniste.chiffrement import ErreurChiffrement, chiffrer_secret, dechiffrer_secret
from ma_receptionniste.db import get_session, get_session_globale
from ma_receptionniste.disponibilites_wubook import signaler_modification_catalogue_disponibilites
from ma_receptionniste.models import Chambre, ChambreChambreVirtuelle, ChambreVirtuelle, Hotel, Sejour, TypeChambre
from ma_receptionniste.tenant import exiger_hotel_id


class ImportWubookImpossible(ValueError):
    """L'import a échoué ; le catalogue local reste inchangé."""


@dataclass(frozen=True)
class ConfigWubookHotel:
    lcode: str | None
    token_configure: bool
    sync_auto: bool
    sync_delai_secondes: int
    sync_delai_max_secondes: int
    sync_horizon_jours: int
    plan_tarifaire_id: int = 0


def identifiants_wubook_hotel(hotel_id: int | None = None) -> tuple[str, str] | None:
    hid = exiger_hotel_id() if hotel_id is None else int(hotel_id)
    with get_session_globale() as session:
        hotel = session.get(Hotel, hid)
        if hotel is None:
            return None
        lcode = (hotel.wubook_lcode or "").strip()
        token_chiffre = (hotel.wubook_token_chiffre or "").strip()
    if not lcode or not token_chiffre:
        return None
    try:
        token = dechiffrer_secret(token_chiffre).strip()
    except ErreurChiffrement as erreur:
        raise ImportWubookImpossible("Le token WuBook enregistré est illisible. Saisissez-le à nouveau.") from erreur
    if not token:
        return None
    return token, lcode


def lire_config_wubook_hotel(hotel_id: int | None = None) -> ConfigWubookHotel:
    hid = exiger_hotel_id() if hotel_id is None else int(hotel_id)
    with get_session_globale() as session:
        hotel = session.get(Hotel, hid)
        if hotel is None:
            raise ImportWubookImpossible("Hôtel introuvable.")
        return ConfigWubookHotel(
            lcode=(hotel.wubook_lcode or "").strip() or None,
            token_configure=bool((hotel.wubook_token_chiffre or "").strip()),
            sync_auto=bool(hotel.wubook_sync_auto),
            sync_delai_secondes=int(hotel.wubook_sync_delai_secondes),
            sync_delai_max_secondes=int(hotel.wubook_sync_delai_max_secondes),
            sync_horizon_jours=int(hotel.wubook_sync_horizon_jours),
            plan_tarifaire_id=int(hotel.wubook_plan_tarifaire_id),
        )


def enregistrer_config_wubook_hotel(
    *,
    lcode: str | None,
    token: str | None = None,
    effacer_token: bool = False,
    sync_auto: bool = False,
    sync_delai_secondes: int = 600,
    sync_delai_max_secondes: int = 600,
    sync_horizon_jours: int = 365,
    plan_tarifaire_id: int | None = None,
    hotel_id: int | None = None,
) -> None:
    hid = exiger_hotel_id() if hotel_id is None else int(hotel_id)
    lcode_propre = (lcode or "").strip() or None
    if lcode_propre is not None:
        if not (lcode_propre.isascii() and lcode_propre.isdigit() and 1 <= int(lcode_propre) <= 2**31 - 1):
            raise ImportWubookImpossible("Le code établissement WuBook (lcode) doit être un entier positif.")
    if sync_delai_secondes < 1:
        raise ImportWubookImpossible("Le délai de synchronisation doit être d'au moins 1 seconde.")
    if sync_delai_max_secondes < sync_delai_secondes:
        raise ImportWubookImpossible("Le délai maximal doit être supérieur ou égal au délai initial.")
    if not 1 <= sync_horizon_jours <= 730:
        raise ImportWubookImpossible("L'horizon de synchronisation doit être compris entre 1 et 730 jours.")
    if plan_tarifaire_id is not None and (
        isinstance(plan_tarifaire_id, bool) or not isinstance(plan_tarifaire_id, int) or plan_tarifaire_id < 0
    ):
        raise ImportWubookImpossible("L'identifiant du plan tarifaire WuBook doit être un entier positif ou nul.")

    with get_session_globale() as session:
        hotel = session.get(Hotel, hid)
        if hotel is None:
            raise ImportWubookImpossible("Hôtel introuvable.")
        hotel.wubook_lcode = lcode_propre
        if effacer_token:
            hotel.wubook_token_chiffre = None
        elif token is not None and token.strip():
            hotel.wubook_token_chiffre = chiffrer_secret(token.strip())
        hotel.wubook_sync_auto = bool(sync_auto)
        hotel.wubook_sync_delai_secondes = int(sync_delai_secondes)
        hotel.wubook_sync_delai_max_secondes = int(sync_delai_max_secondes)
        hotel.wubook_sync_horizon_jours = int(sync_horizon_jours)
        if plan_tarifaire_id is not None:
            hotel.wubook_plan_tarifaire_id = int(plan_tarifaire_id)
        session.add(hotel)
        session.commit()


def lister_plans_tarifaires_wubook(hotel_id: int | None = None) -> list[tuple[int, str]]:
    """Lit les plans tarifaires configurés dans WuBook pour l'hôtel courant."""
    identifiants = identifiants_wubook_hotel(hotel_id)
    if identifiants is None:
        raise ImportWubookImpossible("Configurez les identifiants WuBook de l'hôtel pour lister les plans tarifaires.")
    token, lcode = identifiants
    client = HandlingPrices()
    client.token = token
    client.lcode = lcode
    try:
        plans = client.get_pricing_plans()
    except (OSError, XmlRpcError, ConnectionError, ValidationError, ValueError) as erreur:
        raise ImportWubookImpossible("Impossible de récupérer les plans tarifaires WuBook.") from erreur
    finally:
        try:
            client.server("close")()
        except Exception:
            pass

    par_id: dict[int, str] = {0: "Parité WuBook (défaut)"}
    for plan in plans:
        nom = plan.name.strip() or (f"Plan #{plan.id}" if plan.id != 0 else "Parité WuBook (défaut)")
        par_id[int(plan.id)] = f"{nom} (parité)" if plan.id == 0 and "parit" not in nom.casefold() else nom
    return sorted(par_id.items(), key=lambda ligne: (ligne[0] != 0, ligne[1].casefold(), ligne[0]))


def lister_supplements_wubook() -> list[tuple[int, str]]:
    """Lit les identifiants et noms des suppléments dans le catalogue distant."""
    identifiants = identifiants_wubook_hotel()
    if identifiants is None:
        raise ImportWubookImpossible("Configurez les identifiants WuBook de l'hôtel pour lister les suppléments.")
    token, lcode_str = identifiants
    try:
        lcode = int(lcode_str)
    except ValueError:
        lcode = 0
    if not 1 <= lcode <= 2**31 - 1:
        raise ImportWubookImpossible("Le code établissement WuBook (lcode) de l'hôtel est invalide.")

    try:
        with Wubook().server as serveur:
            reponse = serveur.fetch_opportunities(token, lcode)
    except (OSError, XmlRpcError) as erreur:
        raise ImportWubookImpossible("Impossible de récupérer les suppléments WuBook.") from erreur

    if not isinstance(reponse, (list, tuple)) or len(reponse) != 2 or reponse[0] != 0:
        raise ImportWubookImpossible("Impossible de récupérer les suppléments WuBook.")

    donnees = reponse[1]
    message = "La liste des suppléments reçue de WuBook est invalide."
    if not isinstance(donnees, list):
        raise ImportWubookImpossible(message)
    supplements = []
    for ligne in donnees:
        if not isinstance(ligne, dict) or ligne.get("extra") not in (0, 1):
            raise ImportWubookImpossible(message)
        if ligne["extra"] == 0:
            continue
        identifiant, nom = ligne.get("oid"), ligne.get("name")
        if type(identifiant) is not int or identifiant <= 0 or not isinstance(nom, str) or not nom.strip():
            raise ImportWubookImpossible(message)
        supplements.append((identifiant, nom.strip()))
    return sorted(supplements, key=lambda ligne: (ligne[1].casefold(), ligne[0]))


def mettre_a_jour_types_wubook() -> tuple[int, int]:
    """Remplace le catalogue local, sans écrire sur le serveur Wubook."""
    identifiants = identifiants_wubook_hotel()
    if identifiants is None:
        raise ImportWubookImpossible("Configurez les identifiants WuBook de l'hôtel avant la mise à jour.")
    token, lcode = identifiants
    client = HandlingRooms()
    client.token = token
    client.lcode = lcode
    try:
        rooms = client.fetch_rooms()
    except (OSError, XmlRpcError, ValidationError) as erreur:
        raise ImportWubookImpossible("Impossible de récupérer les chambres WuBook. Aucune donnée modifiée.") from erreur
    finally:
        # Le context manager du paquet libère le token et dépend de returnCode, absent ici.
        client.server("close")()

    _valider_catalogue(rooms)
    reels = [room for room in rooms if not room.virtual]
    virtuels = [room for room in rooms if room.virtual]
    try:
        with get_session() as session:
            anciens = {type_.id: type_.wubook_id for type_ in session.exec(select(TypeChambre))}
            types_des_sejours = session.exec(
                select(TypeChambre).where(TypeChambre.id.in_(select(Sejour.type_chambre_id)))
            ).all()
            anciennes_virtuelles = {
                virtuelle.id: virtuelle.wubook_id for virtuelle in session.exec(select(ChambreVirtuelle))
            }
            chambres = list(session.exec(select(Chambre)))
            affectations = {chambre.id: anciens.get(chambre.type_chambre_id) for chambre in chambres}
            liens = [
                (lien.chambre_id, anciennes_virtuelles[lien.chambre_virtuelle_id])
                for lien in session.exec(select(ChambreChambreVirtuelle))
            ]
            _refuser_affectations_ambigues(anciens.values(), affectations.values())
            _refuser_affectations_ambigues(anciens.values(), (type_.wubook_id for type_ in types_des_sejours))
            _refuser_affectations_ambigues(anciennes_virtuelles.values(), (wubook_id for _, wubook_id in liens))
            session.exec(update(Chambre).values(type_chambre_id=None))
            session.exec(delete(ChambreVirtuelle))
            session.exec(delete(TypeChambre).where(TypeChambre.id.notin_([type_.id for type_ in types_des_sejours])))

            ids_distants = {room.id for room in reels}
            types_a_actualiser = {
                type_.wubook_id: type_ for type_ in types_des_sejours if type_.wubook_id in ids_distants
            }
            # Libère les valeurs uniques avant la mise à jour, même si deux types échangent leurs libellés.
            for type_ in types_a_actualiser.values():
                type_.libelle = uuid4().hex
                type_.nom_raccourci = None
            session.flush()
            nouveaux = {}
            for room in reels:
                type_ = types_a_actualiser.get(room.id) or TypeChambre(wubook_id=room.id)
                type_.libelle = room.name.strip()
                type_.disponibilite = room.availability
                type_.nom_raccourci = room.shortname.strip()
                type_.prix_defaut = room.price
                type_.prix_mini = room.min_price
                type_.channel_manager_uniquement = bool(room.woodoo)
                session.add(type_)
                nouveaux[room.id] = type_
            session.flush()
            nouvelles_virtuelles = {}
            for room in virtuels:
                virtuelle = ChambreVirtuelle(
                    wubook_id=room.id,
                    type_chambre_id=nouveaux[room.subroom].id,
                    nom_raccourci=room.shortname.strip(),
                    prix_defaut=room.price,
                    prix_mini=room.min_price,
                )
                session.add(virtuelle)
                nouvelles_virtuelles[room.id] = virtuelle
            session.flush()
            for chambre_id, wubook_id in liens:
                virtuelle = nouvelles_virtuelles.get(wubook_id)
                if virtuelle is not None:
                    session.add(ChambreChambreVirtuelle(chambre_id=chambre_id, chambre_virtuelle_id=virtuelle.id))
            for chambre in chambres:
                type_ = nouveaux.get(affectations[chambre.id])
                chambre.type_chambre_id = type_.id if type_ is not None else None
                session.add(chambre)
            session.commit()
    except IntegrityError as erreur:
        raise ImportWubookImpossible(
            "Le catalogue WuBook ne respecte pas les contraintes locales. Aucune donnée modifiée."
        ) from erreur
    signaler_modification_catalogue_disponibilites()
    return len(reels), len(virtuels)


def _refuser_affectations_ambigues(identifiants, affectations) -> None:
    occurrences = Counter(identifiant for identifiant in identifiants if identifiant is not None)
    if any(identifiant is not None and occurrences[identifiant] > 1 for identifiant in affectations):
        raise ImportWubookImpossible(
            "Des affectations possèdent un identifiant WuBook ambigu dans le catalogue local. Aucune donnée modifiée."
        )


def _valider_catalogue(rooms: list[Room]) -> None:
    ids, libelles, raccourcis = set(), set(), set()
    parents = {room.id for room in rooms if not room.virtual}
    for room in rooms:
        libelle, raccourci = room.name.strip(), room.shortname.strip()
        if (
            room.id <= 0
            or room.id in ids
            or not libelle
            or not 1 <= len(raccourci) <= 4
            or raccourci in raccourcis
            or room.woodoo not in (0, 1)
            or any(not math.isfinite(prix) or prix < 0 for prix in (room.price, room.min_price))
            or (room.virtual and room.subroom not in parents)
            or (not room.virtual and libelle in libelles)
        ):
            raise ImportWubookImpossible("Le catalogue WuBook est incohérent. Aucune donnée modifiée.")
        ids.add(room.id)
        raccourcis.add(raccourci)
        if not room.virtual:
            libelles.add(libelle)
