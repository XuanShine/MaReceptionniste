import html
import logging
import math
import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from xmlrpc.client import Error as XmlRpcError

from handling_rooms import HandlingRooms, Room
from pydantic import ValidationError
from wubook import Wubook
from wubook.handling_prices import HandlingPrices
from wubook.updating_availability import UpdatingAvailability

from ma_receptionniste.db import get_session_globale
from ma_receptionniste.disponibilites_wubook import (
    environnement_instance,
    upload_disponibilites_autorise,
)
from ma_receptionniste.email_hotel import (
    ResultatEnvoiEmailHotel,
    _parser_email_strict,
    envoyer_email_hotel,
)
from ma_receptionniste.facturation import aujourd_hui_hotel, format_euros, nuits
from ma_receptionniste.models import Hotel
from ma_receptionniste.saisie import FicheInvalide, normaliser_heure
from ma_receptionniste.tenant import exiger_hotel_id
from ma_receptionniste.wubook import identifiants_wubook_hotel, lire_config_wubook_hotel

_LOGGER = logging.getLogger(__name__)

SOURCES_APPEL: tuple[str, ...] = ("Telephone", "Email", "Sur Place", "Autre")
LONGUEUR_MAX_SOURCE_AUTRE = 64
MAX_QUANTITE_SUPPLEMENT_DEFAUT = 30

APPLICATION_ANCILLARY = "Ma Receptionniste"
_PREFIXE_SUPPLEMENT_ANCILLARY = "Supplement ("
# Ancien format texte : « 2 × 10,00 € × 3 nuits = 60,00 € »
_SUPPLEMENT_ANCILLARY_TEXTE = re.compile(r"(\d+) × [^×=]+(× \d+ nuits? )?= ([\d\s]+),(\d{2})\s€")

LIBELLES_PENSIONS: dict[str, str] = {
    "nb": "Sans repas (NB)",
    "bb": "Petit-déjeuner (BB)",
    "hb": "Demi-pension (HB)",
    "fb": "Pension complète (FB)",
    "ai": "Tout compris (AI)",
}

PAYS_ISO_COURANTS: dict[str, str] = {
    "FR": "France (FR)",
    "BE": "Belgique (BE)",
    "CH": "Suisse (CH)",
    "DE": "Allemagne (DE)",
    "IT": "Italie (IT)",
    "ES": "Espagne (ES)",
    "GB": "Royaume-Uni (GB)",
    "NL": "Pays-Bas (NL)",
    "US": "États-Unis (US)",
    "LU": "Luxembourg (LU)",
    "MC": "Monaco (MC)",
    "PT": "Portugal (PT)",
    "CA": "Canada (CA)",
}


class ReservationWubookImpossible(ValueError):
    """La consultation ou la création d'une réservation WuBook a échoué."""


@dataclass(frozen=True, slots=True)
class VariationPensionWubook:
    code: str
    libelle: str
    dtype: int | None
    valeur: float


@dataclass(frozen=True, slots=True)
class ChambreOffreWubook:
    room_id: int
    nom: str
    raccourci: str
    est_virtuelle: bool
    parent_dispo_id: int | None
    parent_tarif_id: int | None
    dec_avail: int
    occupation_max: int
    adultes_max: int
    enfants_max: int
    disponibilite_min: int
    prix_par_nuit_centimes: tuple[tuple[date, int], ...]
    total_base_centimes: int
    pension_defaut: str
    pensions: tuple[VariationPensionWubook, ...]
    channel_manager_uniquement: bool


@dataclass(frozen=True, slots=True)
class SupplementWubook:
    oid: int
    nom: str
    prix_centimes: int
    par_jour: bool
    max_quantite: int
    chambres_eligibles: frozenset[int]


@dataclass(frozen=True, slots=True)
class OffreDisponibilitesWubook:
    date_debut: date
    date_fin: date
    nb_nuits: int
    plan_tarifaire_id: int
    plan_tarifaire_nom: str
    chambres: tuple[ChambreOffreWubook, ...]
    supplements: tuple[SupplementWubook, ...]
    avertissements: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class LigneChambreSelection:
    room_id: int
    quantite: int
    pension: str
    adultes: int
    enfants: int


@dataclass(frozen=True, slots=True)
class LigneSupplementSelection:
    oid: int
    quantite: int


@dataclass(frozen=True, slots=True)
class LigneTableauChambreWubook:
    chambre: ChambreOffreWubook
    pension: VariationPensionWubook
    prix_unitaire_centimes: int
    prix_nuit_moyen_centimes: int


@dataclass(frozen=True, slots=True)
class DemandeReservationWubook:
    date_debut: date
    date_fin: date
    chambres: tuple[LigneChambreSelection, ...]
    supplements: tuple[LigneSupplementSelection, ...]
    source_appel: str
    source_autre: str
    nom: str
    prenom: str
    email: str
    telephone: str
    pays: str
    adresse: str = ""
    code_postal: str = ""
    ville: str = ""
    heure_arrivee: str = ""
    notes: str = ""
    montant_final_centimes: int | None = None
    motif_prix_modifie: str = ""


@dataclass(frozen=True, slots=True)
class ResultatCreationWubook:
    rcode: int
    montant_calcule_centimes: int
    montant_final_centimes: int
    prix_modifie: bool
    source_libelle: str
    surbooking: bool = False


def wubook_est_branche(hotel_id: int | None = None) -> bool:
    """Indique si l'hôtel dispose d'identifiants WuBook utilisables."""
    return identifiants_wubook_hotel(hotel_id) is not None


def ecriture_reservation_wubook_autorisee() -> bool:
    """Seule une instance en production (``APP_ENV=prod``) peut créer une réservation sur WuBook."""
    return upload_disponibilites_autorise()


def calculer_prix_nuit_pension_centimes(prix_base_centimes: int, variation: VariationPensionWubook) -> int:
    if variation.dtype is None:
        return max(0, int(prix_base_centimes))
    if variation.dtype == 2:
        return max(0, round(prix_base_centimes + variation.valeur * 100))
    if variation.dtype == 1:
        return max(0, round(prix_base_centimes * (1 + variation.valeur / 100)))
    if variation.dtype == -1:
        return max(0, round(prix_base_centimes * (1 - variation.valeur / 100)))
    if variation.dtype == -2:
        return max(0, round(prix_base_centimes - variation.valeur * 100))
    return max(0, int(prix_base_centimes))


def trouver_pension(chambre: ChambreOffreWubook, code: str) -> VariationPensionWubook | None:
    cible = (code or "").strip().lower()
    for pension in chambre.pensions:
        if pension.code.lower() == cible:
            return pension
    return None


def calculer_total_chambre_unitaire_centimes(chambre: ChambreOffreWubook, pension: str) -> int:
    variation = trouver_pension(chambre, pension)
    if variation is None:
        raise ReservationWubookImpossible(f"Pension « {pension} » indisponible pour « {chambre.nom} ».")
    return sum(calculer_prix_nuit_pension_centimes(prix, variation) for _, prix in chambre.prix_par_nuit_centimes)


def calculer_total_ligne_chambre_centimes(chambre: ChambreOffreWubook, pension: str, quantite: int) -> int:
    if quantite <= 0:
        return 0
    return calculer_total_chambre_unitaire_centimes(chambre, pension) * int(quantite)


def calculer_total_supplement_centimes(supplement: SupplementWubook, quantite: int, nb_nuits: int) -> int:
    if quantite <= 0:
        return 0
    facteur_jours = max(1, int(nb_nuits)) if supplement.par_jour else 1
    return int(supplement.prix_centimes) * int(quantite) * facteur_jours


def _supplement_vers_ancillary(supplement: SupplementWubook, quantite: int, total_centimes: int) -> dict[str, str]:
    return {
        "Id": str(supplement.oid),
        "Nom": supplement.nom,
        "Quantite": str(int(quantite)),
        "Par jour": "Oui" if supplement.par_jour else "Non",
        "Total centimes": str(int(total_centimes)),
    }


def lire_supplements_ancillary(ancillary: Mapping[str, object]) -> list[dict[str, object]]:
    """Relit les suppléments des réservations créées ici, au format des lignes ``addons_list`` de WuBook.

    ``new_reservation`` n'accepte aucun extra : WuBook renvoie donc ``addons_list`` vide pour ces réservations.
    """
    origine = ancillary.get("Origine")
    if not isinstance(origine, dict) or origine.get("Application") != APPLICATION_ANCILLARY:
        return []

    addons: list[dict[str, object]] = []
    for cle, bloc in ancillary.items():
        if not cle.startswith(_PREFIXE_SUPPLEMENT_ANCILLARY) or not isinstance(bloc, dict):
            continue
        try:
            quantite = int(bloc["Quantite"])
            total_centimes = int(bloc["Total centimes"])
        except (KeyError, TypeError, ValueError):
            _LOGGER.warning("Supplément illisible dans les données complémentaires WuBook")
            continue
        addons.append(
            {
                "id": bloc.get("Id"),
                "name": bloc.get("Nom"),
                "number": quantite,
                "perday": int(bloc.get("Par jour") == "Oui"),
                "price": total_centimes / 100,
            }
        )
    if addons:
        return addons

    anciens = ancillary.get("Supplements")
    for nom, texte in anciens.items() if isinstance(anciens, dict) else ():
        correspondance = _SUPPLEMENT_ANCILLARY_TEXTE.fullmatch(str(texte).strip())
        if correspondance is None:
            _LOGGER.warning("Supplément illisible dans les données complémentaires WuBook")
            continue
        quantite, par_jour, euros, reste = correspondance.groups()
        addons.append(
            {
                "name": nom,
                "number": int(quantite),
                "perday": int(par_jour is not None),
                "price": int("".join(euros.split()) + reste) / 100,
            }
        )
    return addons


def resoudre_source_appel(source_appel: str, source_autre: str = "") -> str:
    source = (source_appel or "").strip()
    if source not in SOURCES_APPEL:
        raise ReservationWubookImpossible("Sélectionnez une source de l'appel valide.")
    if source != "Autre":
        return source
    detail = " ".join((source_autre or "").split())
    if not detail:
        raise ReservationWubookImpossible("Précisez la source lorsque « Autre » est sélectionné.")
    if len(detail) > LONGUEUR_MAX_SOURCE_AUTRE:
        raise ReservationWubookImpossible(
            f"La précision de la source ne doit pas dépasser {LONGUEUR_MAX_SOURCE_AUTRE} caractères."
        )
    return detail


def disponibilites_restantes_par_chambre(
    offre: OffreDisponibilitesWubook,
    selection: Sequence[LigneChambreSelection],
) -> dict[int, int]:
    """Calcule la disponibilité restante par chambre en liant réelle et virtuelles du même pool."""
    par_id = {chambre.room_id: chambre for chambre in offre.chambres}
    consomme_par_pool: dict[int, int] = defaultdict(int)
    for ligne in selection:
        if ligne.quantite <= 0:
            continue
        chambre = par_id.get(ligne.room_id)
        if chambre is None:
            continue
        pool_id = chambre.parent_dispo_id if chambre.parent_dispo_id is not None else chambre.room_id
        consomme_par_pool[pool_id] += int(ligne.quantite)

    return {
        chambre.room_id: int(chambre.disponibilite_min)
        - consomme_par_pool[chambre.parent_dispo_id if chambre.parent_dispo_id is not None else chambre.room_id]
        for chambre in offre.chambres
    }


def verifier_disponibilites_selection(
    offre: OffreDisponibilitesWubook,
    selection: Sequence[LigneChambreSelection],
) -> list[str]:
    """Vérifie les disponibilités par chambre et par pool partagé (chambre réelle + virtuelles)."""
    par_id = {chambre.room_id: chambre for chambre in offre.chambres}
    erreurs: list[str] = []
    cumul_par_pool: dict[int, int] = defaultdict(int)
    noms_par_pool: dict[int, list[str]] = defaultdict(list)

    for ligne in selection:
        if ligne.quantite <= 0:
            continue
        chambre = par_id.get(ligne.room_id)
        if chambre is None:
            erreurs.append(f"Chambre WuBook introuvable (#{ligne.room_id}).")
            continue
        if ligne.quantite > chambre.disponibilite_min:
            erreurs.append(
                f"« {chambre.nom} » : {ligne.quantite} demandée(s) mais seulement "
                f"{chambre.disponibilite_min} disponible(s)."
            )
        pool_id = chambre.parent_dispo_id if chambre.parent_dispo_id is not None else chambre.room_id
        cumul_par_pool[pool_id] += ligne.quantite
        noms_par_pool[pool_id].append(f"{ligne.quantite}× {chambre.nom}")

    for pool_id, total_demande in cumul_par_pool.items():
        if len(noms_par_pool[pool_id]) <= 1:
            continue
        parent = par_id.get(pool_id)
        if parent is None:
            capacite = max(
                (
                    (c.parent_dispo_id == pool_id and c.disponibilite_min + c.dec_avail)
                    for c in offre.chambres
                    if c.parent_dispo_id == pool_id
                ),
                default=0,
            )
            nom_pool = f"pool #{pool_id}"
        else:
            capacite = parent.disponibilite_min
            nom_pool = parent.nom
        if total_demande > capacite:
            detail = " + ".join(noms_par_pool[pool_id])
            erreurs.append(
                f"Disponibilité partagée insuffisante pour « {nom_pool} » : "
                f"{detail} = {total_demande} > {capacite} disponible(s)."
            )

    return erreurs


def grouper_lignes_tableau_chambres(
    offre: OffreDisponibilitesWubook,
) -> list[tuple[int, list[LigneTableauChambreWubook]]]:
    """Regroupe les couples (chambre, pension) par capacité croissante puis prix décroissant."""
    nb_nuits = max(1, int(offre.nb_nuits))
    groupes: dict[int, list[LigneTableauChambreWubook]] = defaultdict(list)
    for chambre in offre.chambres:
        capacite = max(1, int(chambre.occupation_max))
        for pension in chambre.pensions:
            prix_unitaire = calculer_total_chambre_unitaire_centimes(chambre, pension.code)
            prix_nuit_moyen = round(prix_unitaire / nb_nuits)
            groupes[capacite].append(
                LigneTableauChambreWubook(
                    chambre=chambre,
                    pension=pension,
                    prix_unitaire_centimes=prix_unitaire,
                    prix_nuit_moyen_centimes=prix_nuit_moyen,
                )
            )
    resultat: list[tuple[int, list[LigneTableauChambreWubook]]] = []
    for capacite in sorted(groupes):
        lignes = sorted(
            groupes[capacite],
            key=lambda item: (
                -item.prix_unitaire_centimes,
                item.chambre.nom.casefold(),
                item.chambre.room_id,
                item.pension.code,
            ),
        )
        resultat.append((capacite, lignes))
    return resultat


def construire_notes_wubook(
    *,
    source_appel: str,
    source_autre: str,
    notes_client: str,
    supplements_selection: Sequence[LigneSupplementSelection],
    offre: OffreDisponibilitesWubook,
    montant_calcule_centimes: int,
    montant_final_centimes: int,
    motif_prix_modifie: str = "",
    alertes_surbooking: Sequence[str] = (),
) -> str:
    lignes: list[str] = []
    source_propre = (source_appel or "").strip()
    if source_propre == "Autre":
        detail = " ".join((source_autre or "").split())
        lignes.append(f"Source de l'appel : Autre ({detail})" if detail else "Source de l'appel : Autre")
    elif source_propre:
        lignes.append(f"Source de l'appel : {source_propre}")

    supp_par_id = {supp.oid: supp for supp in offre.supplements}
    resume_supplements: list[str] = []
    for ligne in supplements_selection:
        if ligne.quantite <= 0:
            continue
        supp = supp_par_id.get(ligne.oid)
        if supp is None:
            continue
        total_supp = calculer_total_supplement_centimes(supp, ligne.quantite, offre.nb_nuits)
        suffixe = "/j" if supp.par_jour else ""
        resume_supplements.append(f"{supp.nom} × {ligne.quantite}{suffixe} ({format_euros(total_supp)})")
    if resume_supplements:
        lignes.append(f"Suppléments : {', '.join(resume_supplements)}")

    if montant_final_centimes != montant_calcule_centimes:
        ecart = montant_final_centimes - montant_calcule_centimes
        signe = "+" if ecart > 0 else ""
        note_prix = (
            f"Prix modifié manuellement : {format_euros(montant_final_centimes)} "
            f"au lieu de {format_euros(montant_calcule_centimes)} "
            f"(écart : {signe}{format_euros(ecart)})"
        )
        motif = " ".join((motif_prix_modifie or "").split())
        if motif:
            note_prix = f"{note_prix} — Motif : {motif}"
        lignes.append(note_prix)

    if alertes_surbooking:
        lignes.append(f"Surbooking forcé : {' '.join(alertes_surbooking)}")

    remarques = (notes_client or "").strip()
    if remarques:
        if lignes:
            lignes.append("")
        lignes.append(remarques)

    return "\n".join(lignes)


def _premiere_ligne(erreur: BaseException) -> str:
    for ligne in str(erreur).splitlines():
        propre = ligne.strip()
        if propre:
            return propre
    return type(erreur).__name__


def _resumer_erreur(erreur: BaseException, *, secret: str = "") -> str:
    texte = _premiere_ligne(erreur)
    if erreur.__cause__ is not None:
        cause = _premiere_ligne(erreur.__cause__)
        if cause and cause not in texte:
            texte = f"{texte} : {cause}"
    if secret:
        texte = texte.replace(secret, "***")
    return texte[:199] + "…" if len(texte) > 200 else texte


def _fermer_client(client) -> None:
    try:
        client.server("close")()
    except Exception:
        pass


def _horizon_max_wubook(reference: date) -> date:
    try:
        return reference.replace(year=reference.year + 2)
    except ValueError:
        return reference.replace(year=reference.year + 2, day=28)


def _extraire_lcode_int(lcode_str: str) -> int:
    try:
        lcode = int(lcode_str)
    except ValueError:
        lcode = 0
    if not 1 <= lcode <= 2**31 - 1:
        raise ReservationWubookImpossible("Le code établissement WuBook (lcode) de l'hôtel est invalide.")
    return lcode


def _charger_supplements_wubook(
    token: str,
    lcode: int,
    date_debut: date,
    fin_incluse: date,
) -> tuple[list[SupplementWubook], str | None]:
    try:
        with Wubook().server as serveur:
            reponse = serveur.fetch_opportunities(
                token,
                lcode,
                date_debut.strftime("%d/%m/%Y"),
                fin_incluse.strftime("%d/%m/%Y"),
            )
    except (OSError, XmlRpcError) as erreur:
        detail = _resumer_erreur(erreur, secret=token)
        _LOGGER.warning("Impossible de charger les suppléments WuBook (%s)", detail)
        return [], f"Les suppléments WuBook n'ont pas pu être chargés ({detail})."

    if not isinstance(reponse, (list, tuple)) or len(reponse) != 2 or reponse[0] != 0:
        return [], "Les suppléments WuBook n'ont pas pu être chargés."
    donnees = reponse[1]
    if not isinstance(donnees, list):
        return [], "La liste des suppléments reçue de WuBook est invalide."

    supplements: list[SupplementWubook] = []
    for ligne in donnees:
        if not isinstance(ligne, dict) or ligne.get("extra") != 1:
            continue
        if "active" in ligne and ligne.get("active") in (0, False):
            continue
        oid = ligne.get("oid")
        nom = ligne.get("name")
        prix_brut = ligne.get("price")
        if type(oid) is not int or oid <= 0 or not isinstance(nom, str) or not nom.strip():
            continue
        if isinstance(prix_brut, bool) or not isinstance(prix_brut, (int, float)) or not math.isfinite(prix_brut):
            continue
        if prix_brut < 0:
            continue
        how_brut = ligne.get("how")
        if isinstance(how_brut, bool) or not isinstance(how_brut, int) or how_brut <= 0:
            max_qte = MAX_QUANTITE_SUPPLEMENT_DEFAUT
        else:
            max_qte = max(1, min(how_brut, MAX_QUANTITE_SUPPLEMENT_DEFAUT))
        brut_chambres = ligne.get("rooms")
        eligibles: set[int] = set()
        if isinstance(brut_chambres, list):
            for item in brut_chambres:
                if type(item) is int and item > 0:
                    eligibles.add(item)
                elif isinstance(item, str) and item.isascii() and item.isdigit() and int(item) > 0:
                    eligibles.add(int(item))
        supplements.append(
            SupplementWubook(
                oid=oid,
                nom=nom.strip(),
                prix_centimes=round(float(prix_brut) * 100),
                par_jour=bool(ligne.get("perday")),
                max_quantite=max_qte,
                chambres_eligibles=frozenset(eligibles),
            )
        )
    supplements.sort(key=lambda item: (item.nom.casefold(), item.oid))
    return supplements, None


def _construire_pensions_chambre(room: Room) -> tuple[VariationPensionWubook, ...]:
    defaut = (room.board or "nb").strip().lower()
    pensions: list[VariationPensionWubook] = [
        VariationPensionWubook(
            code=defaut,
            libelle=LIBELLES_PENSIONS.get(defaut, defaut.upper()),
            dtype=None,
            valeur=0.0,
        )
    ]
    for code_brut, variation in sorted(room.boards.items(), key=lambda item: item[0].lower()):
        code = code_brut.strip().lower()
        if not code or code == defaut:
            continue
        pensions.append(
            VariationPensionWubook(
                code=code,
                libelle=LIBELLES_PENSIONS.get(code, code.upper()),
                dtype=int(variation.dtype),
                valeur=float(variation.value),
            )
        )
    return tuple(pensions)


def charger_offre_wubook(
    date_debut: date,
    date_fin: date,
    *,
    hotel_id: int | None = None,
) -> OffreDisponibilitesWubook:
    """Charge en direct les disponibilités, tarifs (sur le plan configuré) et suppléments WuBook."""
    if type(date_debut) is not date or type(date_fin) is not date:
        raise ReservationWubookImpossible("Renseignez deux dates valides.")
    if date_fin <= date_debut:
        raise ReservationWubookImpossible("La date de départ doit être postérieure à la date d'arrivée.")

    reference = aujourd_hui_hotel()
    veille = reference - timedelta(days=1)
    if date_debut < veille:
        raise ReservationWubookImpossible("La date d'arrivée ne peut pas être antérieure à la veille.")
    fin_incluse = date_fin - timedelta(days=1)
    horizon_max = _horizon_max_wubook(reference)
    if fin_incluse > horizon_max:
        raise ReservationWubookImpossible(
            f"Les dates dépassent l'horizon WuBook de 2 ans (maximum {horizon_max:%d/%m/%Y})."
        )

    identifiants = identifiants_wubook_hotel(hotel_id)
    if identifiants is None:
        raise ReservationWubookImpossible("Configurez les identifiants WuBook (LCODE et token) de l'hôtel.")
    token, lcode_str = identifiants
    lcode_int = _extraire_lcode_int(lcode_str)
    config = lire_config_wubook_hotel(hotel_id)
    plan_id = int(config.plan_tarifaire_id)
    jours = [date_debut + timedelta(days=i) for i in range((date_fin - date_debut).days)]

    client_rooms = HandlingRooms()
    client_rooms.token = token
    client_rooms.lcode = lcode_str
    try:
        rooms = client_rooms.fetch_rooms()
    except (OSError, XmlRpcError, ConnectionError, ValidationError, ValueError) as erreur:
        detail = _resumer_erreur(erreur, secret=token)
        raise ReservationWubookImpossible(f"Impossible de récupérer les chambres WuBook ({detail}).") from erreur
    finally:
        _fermer_client(client_rooms)

    if not rooms:
        return OffreDisponibilitesWubook(
            date_debut=date_debut,
            date_fin=date_fin,
            nb_nuits=len(jours),
            plan_tarifaire_id=plan_id,
            plan_tarifaire_nom="Parité WuBook" if plan_id == 0 else f"Plan #{plan_id}",
            chambres=(),
            supplements=(),
            avertissements=("Aucune chambre n'est retournée par WuBook.",),
        )

    ids_toutes = [room.id for room in rooms]
    ids_reels = [room.id for room in rooms if not room.virtual]
    valeurs_dispo = {}
    if ids_reels:
        client_dispo = UpdatingAvailability()
        client_dispo.token = token
        client_dispo.lcode = lcode_str
        try:
            valeurs_dispo = client_dispo.fetch_rooms_values(date_debut, fin_incluse, rooms=ids_reels)
        except (OSError, XmlRpcError, ConnectionError, ValidationError, ValueError) as erreur:
            detail = _resumer_erreur(erreur, secret=token)
            _LOGGER.warning("Impossible de lire les disponibilités WuBook (%s)", detail)
            raise ReservationWubookImpossible(
                f"Impossible de lire les disponibilités WuBook ({detail})."
            ) from erreur
        finally:
            _fermer_client(client_dispo)

    client_prix = HandlingPrices()
    client_prix.token = token
    client_prix.lcode = lcode_str
    avertissements: list[str] = []
    plan_nom = "Parité WuBook" if plan_id == 0 else f"Plan #{plan_id}"
    try:
        prix_plan = client_prix.fetch_plan_prices(plan_id, date_debut, fin_incluse, rooms=ids_toutes)
        if plan_id != 0:
            try:
                plans = client_prix.get_pricing_plans()
            except (OSError, XmlRpcError, ConnectionError, ValidationError, ValueError):
                avertissements.append(f"Le nom du plan tarifaire #{plan_id} n'a pas pu être lu.")
            else:
                correspondant = next((p for p in plans if int(p.id) == plan_id), None)
                if correspondant is not None and correspondant.name.strip():
                    plan_nom = correspondant.name.strip()
    except (OSError, XmlRpcError, ConnectionError, ValidationError, ValueError) as erreur:
        detail = _resumer_erreur(erreur, secret=token)
        raise ReservationWubookImpossible(
            f"Impossible de lire les tarifs WuBook pour le plan {plan_id} ({detail})."
        ) from erreur
    finally:
        _fermer_client(client_prix)

    supplements, avertissement_supp = _charger_supplements_wubook(token, lcode_int, date_debut, fin_incluse)
    if avertissement_supp:
        avertissements.append(avertissement_supp)

    chambres: list[ChambreOffreWubook] = []
    for room in rooms:
        jours_dispo = valeurs_dispo.get(room.id)
        if jours_dispo is not None:
            dispos_nuits = [jours_dispo[jour].avail if jour in jours_dispo else 0 for jour in jours]
        elif room.virtual and room.subroom in valeurs_dispo:
            jours_parent = valeurs_dispo[room.subroom]
            dispos_nuits = [
                max(0, jours_parent[jour].avail - room.dec_avail) if jour in jours_parent else 0
                for jour in jours
            ]
        else:
            dispos_nuits = [0] * len(jours)
        dispo_min = min(dispos_nuits) if dispos_nuits else 0

        jours_prix = prix_plan.get(room.id)
        jours_prix_parent = prix_plan.get(room.anchorate) if room.anchored else None
        prix_par_nuit: list[tuple[date, int]] = []
        for jour in jours:
            if jours_prix is not None and jour in jours_prix:
                prix_euros = jours_prix[jour]
            elif jours_prix_parent is not None and jour in jours_prix_parent:
                prix_euros = jours_prix_parent[jour]
            else:
                prix_euros = room.price
            prix_par_nuit.append((jour, max(0, round(float(prix_euros) * 100))))

        pensions = _construire_pensions_chambre(room)
        chambres.append(
            ChambreOffreWubook(
                room_id=room.id,
                nom=room.name.strip() or room.shortname.strip() or f"Chambre #{room.id}",
                raccourci=room.shortname.strip(),
                est_virtuelle=bool(room.virtual),
                parent_dispo_id=room.subroom if room.virtual else None,
                parent_tarif_id=room.anchorate if room.anchored else None,
                dec_avail=int(room.dec_avail),
                occupation_max=int(room.occupancy),
                adultes_max=int(room.men),
                enfants_max=int(room.children),
                disponibilite_min=int(dispo_min),
                prix_par_nuit_centimes=tuple(prix_par_nuit),
                total_base_centimes=sum(prix for _, prix in prix_par_nuit),
                pension_defaut=pensions[0].code,
                pensions=pensions,
                channel_manager_uniquement=bool(room.woodoo),
            )
        )

    chambres.sort(key=lambda item: (item.est_virtuelle, item.nom.casefold(), item.room_id))
    return OffreDisponibilitesWubook(
        date_debut=date_debut,
        date_fin=date_fin,
        nb_nuits=len(jours),
        plan_tarifaire_id=plan_id,
        plan_tarifaire_nom=plan_nom,
        chambres=tuple(chambres),
        supplements=tuple(supplements),
        avertissements=tuple(avertissements),
    )


def _normaliser_pays_iso(valeur: str) -> str:
    propre = (valeur or "").strip().upper()
    if not propre:
        return "FR"
    if len(propre) != 2 or not (propre.isascii() and propre.isalpha()):
        raise ReservationWubookImpossible("Le pays doit être un code ISO à 2 lettres (ex. FR, BE, CH).")
    return propre


def _appeler_new_reservation_wubook(
    token: str,
    lcode: int,
    dfrom: str,
    dto: str,
    rooms: dict[str, list[object]],
    customer: dict[str, str],
    amount: float,
    origin: str,
    ccard: int,
    ancillary: dict[str, dict[str, str]],
    guests: dict[str, int],
    ignore_restrs: int,
    ignore_avail: int,
    status: int,
) -> object:
    """Appel XML-RPC multi-tenant (contourne les globales TOKEN/LCODE de Wubook.new_reservation)."""
    with Wubook().server as serveur:
        return serveur.new_reservation(
            token,
            lcode,
            dfrom,
            dto,
            rooms,
            customer,
            amount,
            origin,
            ccard,
            ancillary,
            guests,
            ignore_restrs,
            ignore_avail,
            status,
        )


def _extraire_rcode_reponse(reponse: object, *, secret: str) -> int:
    if not isinstance(reponse, (list, tuple)) or len(reponse) != 2:
        raise ReservationWubookImpossible("Réponse inattendue de WuBook lors de la création de la réservation.")
    code, data = reponse
    if code != 0:
        detail = str(data).replace(secret, "***") if secret else str(data)
        raise ReservationWubookImpossible(f"WuBook a refusé la réservation ({code}) : {detail[:200]}")

    brut_rcode = data.get("rcode") if isinstance(data, dict) else data
    if isinstance(brut_rcode, bool):
        raise ReservationWubookImpossible("Code de réservation (rcode) invalide reçu de WuBook.")
    if isinstance(brut_rcode, int) and brut_rcode > 0:
        return brut_rcode
    if isinstance(brut_rcode, str) and brut_rcode.strip().isascii() and brut_rcode.strip().isdigit():
        entier = int(brut_rcode.strip())
        if entier > 0:
            return entier
    raise ReservationWubookImpossible("Code de réservation (rcode) invalide reçu de WuBook.")


def creer_reservation_wubook(
    demande: DemandeReservationWubook,
    offre: OffreDisponibilitesWubook,
    *,
    hotel_id: int | None = None,
) -> ResultatCreationWubook:
    """Crée une réservation confirmée directement sur WuBook sans écrire en base locale."""
    if not ecriture_reservation_wubook_autorisee():
        raise ReservationWubookImpossible(
            f"La création de réservation sur WuBook est désactivée hors production "
            f"(APP_ENV={environnement_instance()} ; définissez APP_ENV=prod pour l'activer)."
        )

    identifiants = identifiants_wubook_hotel(hotel_id)
    if identifiants is None:
        raise ReservationWubookImpossible("Configurez les identifiants WuBook (LCODE et token) de l'hôtel.")
    token, lcode_str = identifiants
    lcode_int = _extraire_lcode_int(lcode_str)

    if demande.date_debut != offre.date_debut or demande.date_fin != offre.date_fin:
        raise ReservationWubookImpossible(
            "Les dates ont changé : actualisez les disponibilités et tarifs avant de valider."
        )

    chambres_selectionnees = tuple(ligne for ligne in demande.chambres if ligne.quantite > 0)
    if not chambres_selectionnees:
        raise ReservationWubookImpossible("Sélectionnez au moins une chambre.")

    chambres_offre = {chambre.room_id: chambre for chambre in offre.chambres}
    vus: set[int] = set()
    total_chambres = 0
    total_adultes = 0
    total_enfants = 0
    rooms_payload: dict[str, list[object]] = {}
    ancillary: dict[str, dict[str, str]] = {}

    for index, ligne in enumerate(chambres_selectionnees, start=1):
        if ligne.room_id in vus:
            raise ReservationWubookImpossible(
                "WuBook n'accepte qu'une seule pension par chambre dans une même réservation."
            )
        vus.add(ligne.room_id)
        chambre = chambres_offre.get(ligne.room_id)
        if chambre is None:
            raise ReservationWubookImpossible(f"La chambre WuBook #{ligne.room_id} n'appartient pas à l'offre chargée.")
        if ligne.adultes < 1:
            raise ReservationWubookImpossible(f"Indiquez au moins 1 adulte pour « {chambre.nom} ».")
        if ligne.enfants < 0:
            raise ReservationWubookImpossible(f"Le nombre d'enfants ne peut pas être négatif pour « {chambre.nom} ».")
        pension = trouver_pension(chambre, ligne.pension)
        if pension is None:
            raise ReservationWubookImpossible(f"Pension « {ligne.pension} » invalide pour « {chambre.nom} ».")
        sous_total = calculer_total_ligne_chambre_centimes(chambre, pension.code, ligne.quantite)
        total_chambres += sous_total
        total_adultes += int(ligne.adultes)
        total_enfants += int(ligne.enfants)
        rooms_payload[str(chambre.room_id)] = [int(ligne.quantite), pension.code]
        ancillary[f"Chambre ({index}) {chambre.nom}"] = {
            "Quantite": str(int(ligne.quantite)),
            "Pension": pension.libelle,
            "Adultes": str(int(ligne.adultes)),
            "Enfants": str(int(ligne.enfants)),
            "Sous-total": format_euros(sous_total),
        }

    erreurs_dispo = verifier_disponibilites_selection(offre, chambres_selectionnees)
    surbooking = bool(erreurs_dispo)
    ignore_avail = 1 if surbooking else 0

    supplements_selectionnes = tuple(ligne for ligne in demande.supplements if ligne.quantite > 0)
    supplements_offre = {supp.oid: supp for supp in offre.supplements}
    total_supplements = 0
    for index, ligne in enumerate(supplements_selectionnes, start=1):
        supp = supplements_offre.get(ligne.oid)
        if supp is None:
            raise ReservationWubookImpossible(f"Le supplément WuBook #{ligne.oid} n'est plus disponible.")
        if ligne.quantite > supp.max_quantite:
            raise ReservationWubookImpossible(
                f"Quantité invalide pour « {supp.nom} » (maximum {supp.max_quantite})."
            )
        sous_total = calculer_total_supplement_centimes(supp, ligne.quantite, offre.nb_nuits)
        total_supplements += sous_total
        ancillary[f"{_PREFIXE_SUPPLEMENT_ANCILLARY}{index})"] = _supplement_vers_ancillary(
            supp, ligne.quantite, sous_total
        )

    source_libelle = resoudre_source_appel(demande.source_appel, demande.source_autre)
    nom = (demande.nom or "").strip()
    prenom = (demande.prenom or "").strip()
    if not nom or not prenom:
        raise ReservationWubookImpossible("Renseignez le nom et le prénom du client.")

    pays_iso = _normaliser_pays_iso(demande.pays)
    heure_brute = (demande.heure_arrivee or "").strip()
    if heure_brute:
        try:
            heure_normalisee = normaliser_heure(heure_brute) or ""
        except FicheInvalide as erreur:
            raise ReservationWubookImpossible(str(erreur)) from erreur
    else:
        heure_normalisee = ""

    montant_calcule = total_chambres + total_supplements
    montant_final = montant_calcule if demande.montant_final_centimes is None else int(demande.montant_final_centimes)
    if montant_final < 0:
        raise ReservationWubookImpossible("Le montant final ne peut pas être négatif.")
    prix_modifie = montant_final != montant_calcule

    notes_completes = construire_notes_wubook(
        source_appel=demande.source_appel,
        source_autre=demande.source_autre,
        notes_client=demande.notes,
        supplements_selection=supplements_selectionnes,
        offre=offre,
        montant_calcule_centimes=montant_calcule,
        montant_final_centimes=montant_final,
        motif_prix_modifie=demande.motif_prix_modifie,
        alertes_surbooking=erreurs_dispo,
    )

    ancillary["Origine"] = {
        "Source": source_libelle,
        "Application": APPLICATION_ANCILLARY,
    }
    ancillary["Tarif"] = {
        "Plan": offre.plan_tarifaire_nom,
        "Montant calcule": format_euros(montant_calcule),
        "Montant final": format_euros(montant_final),
        "Prix modifie": "Oui" if prix_modifie else "Non",
        "Surbooking": "Oui" if surbooking else "Non",
    }

    ville_avec_cp = " ".join(filter(None, ((demande.code_postal or "").strip(), (demande.ville or "").strip())))
    customer = {
        "lname": nom,
        "fname": prenom,
        "email": (demande.email or "").strip(),
        "city": ville_avec_cp,
        "phone": (demande.telephone or "").strip(),
        "street": (demande.adresse or "").strip(),
        "country": pays_iso,
        "arrival_hour": heure_normalisee,
        "notes": notes_completes,
    }
    guests = {"men": total_adultes, "children": total_enfants}

    try:
        reponse = _appeler_new_reservation_wubook(
            token,
            lcode_int,
            demande.date_debut.strftime("%d/%m/%Y"),
            demande.date_fin.strftime("%d/%m/%Y"),
            rooms_payload,
            customer,
            round(montant_final / 100, 2),
            source_libelle,
            0,
            ancillary,
            guests,
            0,
            ignore_avail,
            1,
        )
    except (OSError, XmlRpcError, ConnectionError, ValueError) as erreur:
        detail = _resumer_erreur(erreur, secret=token)
        raise ReservationWubookImpossible(
            f"Impossible de créer la réservation sur WuBook ({detail})."
        ) from erreur

    rcode = _extraire_rcode_reponse(reponse, secret=token)
    _LOGGER.info(
        "Réservation WuBook créée (rcode=%s, nuits=%s, source=%s, prix_modifie=%s, surbooking=%s)",
        rcode,
        nuits(demande.date_debut, demande.date_fin),
        source_libelle,
        prix_modifie,
        surbooking,
    )
    return ResultatCreationWubook(
        rcode=rcode,
        montant_calcule_centimes=montant_calcule,
        montant_final_centimes=montant_final,
        prix_modifie=prix_modifie,
        source_libelle=source_libelle,
        surbooking=surbooking,
    )


def valider_email_confirmation_wubook(email: str) -> str:
    """Valide et normalise l'adresse e-mail destinataire de la confirmation."""
    try:
        adresse = _parser_email_strict(email, "L’adresse e-mail du client")
    except Exception as erreur:
        raise ReservationWubookImpossible(
            "Renseignez une adresse e-mail client valide pour envoyer la confirmation."
        ) from erreur
    return adresse.addr_spec


def _nom_hotel_confirmation(hotel_id: int | None = None) -> str:
    hid = exiger_hotel_id() if hotel_id is None else int(hotel_id)
    with get_session_globale() as session:
        hotel = session.get(Hotel, hid)
        nom = (hotel.nom or "").strip() if hotel is not None else ""
    return nom or "Votre hôtel"


def envoyer_email_confirmation_reservation_wubook(
    demande: DemandeReservationWubook,
    offre: OffreDisponibilitesWubook,
    resultat: ResultatCreationWubook,
    *,
    hotel_id: int | None = None,
) -> ResultatEnvoiEmailHotel:
    """Envoie un e-mail de confirmation client sobre (sans aucune note interne)."""
    email_valide = valider_email_confirmation_wubook(demande.email)
    nom_hotel = _nom_hotel_confirmation(hotel_id)
    chambres_offre = {chambre.room_id: chambre for chambre in offre.chambres}
    supp_offre = {supp.oid: supp for supp in offre.supplements}

    lignes_chambres_txt: list[str] = []
    for ligne in demande.chambres:
        if ligne.quantite <= 0:
            continue
        chambre = chambres_offre.get(ligne.room_id)
        if chambre is None:
            continue
        pension = trouver_pension(chambre, ligne.pension)
        libelle_pension = pension.libelle if pension is not None else ligne.pension.upper()
        adultes_txt = f"{ligne.adultes} adulte{'s' if ligne.adultes > 1 else ''}"
        occ_txt = f"{adultes_txt}, {ligne.enfants} enfant{'s' if ligne.enfants > 1 else ''}" if ligne.enfants else (
            adultes_txt
        )
        lignes_chambres_txt.append(f"- {ligne.quantite}× {chambre.nom} — {libelle_pension} ({occ_txt})")

    lignes_supp_txt: list[str] = []
    for ligne in demande.supplements:
        if ligne.quantite <= 0:
            continue
        supp = supp_offre.get(ligne.oid)
        if supp is None:
            continue
        sous_total = calculer_total_supplement_centimes(supp, ligne.quantite, offre.nb_nuits)
        suffixe = "/j" if supp.par_jour else ""
        lignes_supp_txt.append(f"- {supp.nom} × {ligne.quantite}{suffixe} ({format_euros(sous_total)})")

    nom_client = " ".join(filter(None, ((demande.prenom or "").strip(), (demande.nom or "").strip())))
    nb_nuits = nuits(demande.date_debut, demande.date_fin)
    nuits_txt = f"{nb_nuits} nuit{'s' if nb_nuits > 1 else ''}"
    heure_txt = (demande.heure_arrivee or "").strip()
    if heure_txt:
        try:
            heure_txt = normaliser_heure(heure_txt) or heure_txt
        except FicheInvalide:
            pass
    remarques_client = (demande.notes or "").strip()

    sujet = f"Confirmation de votre réservation n° {resultat.rcode} ({nom_hotel})"

    blocs_txt = [
        f"Bonjour {nom_client}," if nom_client else "Bonjour,",
        "",
        f"Nous vous confirmons votre réservation n° {resultat.rcode} à {nom_hotel}.",
        "",
        f"Arrivée : {demande.date_debut:%d/%m/%Y}" + (f" (à partir de {heure_txt})" if heure_txt else ""),
        f"Départ : {demande.date_fin:%d/%m/%Y} ({nuits_txt})",
        "",
        "Chambres réservées :",
        *lignes_chambres_txt,
    ]
    if lignes_supp_txt:
        blocs_txt.extend(["", "Suppléments :", *lignes_supp_txt])
    blocs_txt.extend(["", f"Montant total TTC : {format_euros(resultat.montant_final_centimes)}"])
    if remarques_client:
        blocs_txt.extend(["", "Remarques :", remarques_client])
    blocs_txt.extend(["", "Nous restons à votre disposition pour toute question.", "", f"Cordialement,\n{nom_hotel}"])
    texte = "\n".join(blocs_txt)

    chambres_html = "".join(f"<li>{html.escape(item[2:])}</li>" for item in lignes_chambres_txt)
    supp_html = (
        f"<p><strong>Suppléments :</strong></p><ul>{''.join(f'<li>{html.escape(i[2:])}</li>' for i in lignes_supp_txt)}"
        "</ul>"
        if lignes_supp_txt
        else ""
    )
    remarques_html = (
        f"<p><strong>Remarques :</strong><br>{html.escape(remarques_client).replace(chr(10), '<br>')}</p>"
        if remarques_client
        else ""
    )
    arrivee_html = f"{demande.date_debut:%d/%m/%Y}" + (f" ({html.escape(heure_txt)})" if heure_txt else "")
    salutation_html = f"Bonjour {html.escape(nom_client)}," if nom_client else "Bonjour,"
    contenu_html = (
        f"<p>{salutation_html}</p>"
        f"<p>Nous vous confirmons votre réservation <strong>n° {resultat.rcode}</strong> "
        f"à <strong>{html.escape(nom_hotel)}</strong>.</p>"
        f"<p><strong>Arrivée :</strong> {arrivee_html}<br>"
        f"<strong>Départ :</strong> {demande.date_fin:%d/%m/%Y} ({nuits_txt})</p>"
        f"<p><strong>Chambres réservées :</strong></p><ul>{chambres_html}</ul>"
        f"{supp_html}"
        f"<p><strong>Montant total TTC : {html.escape(format_euros(resultat.montant_final_centimes))}</strong></p>"
        f"{remarques_html}"
        f"<p>Nous restons à votre disposition pour toute question.</p>"
        f"<p>Cordialement,<br>{html.escape(nom_hotel)}</p>"
    )

    return envoyer_email_hotel(
        destinataire=email_valide,
        sujet=sujet,
        texte=texte,
        contenu_html=contenu_html,
        hotel_id=hotel_id,
    )
