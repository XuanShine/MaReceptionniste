"""Client de l'API XML-RPC officielle de WuBook (« Wired ») pour les chambres, les plans tarifaires et les prix.

Documentation : https://tdocs.wubook.net/wired.html. Chaque méthode correspond à un appel documenté, sans paquet tiers.
Les montants entrent et sortent en centimes, les variations en centièmes signés d'euro ou de pour cent.
"""

import math
import time
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from http.client import HTTPException
from typing import Any
from xmlrpc.client import Error as XmlRpcError
from xmlrpc.client import SafeTransport, ServerProxy, Transport

from ma_receptionniste.models import NatureHebergement, TypePlanTarifaire

URL_WIRED = "https://wired.wubook.net/xrws/"
DELAI_SECONDES = 60.0
PLAN_PARITE = 0
PENSION_ENVOYEE = "nb"
# Au-delà, WuBook bloque les envois : nombre de jours modifiés par chambre en une seconde.
MAX_JOURS_PAR_SECONDE = 1_460

_CLES_CHAMBRE_WIRED = frozenset(
    {
        "id",
        "name",
        "shortname",
        "occupancy",
        "men",
        "children",
        "subroom",
        "anchorate",
        "price",
        "availability",
        "board",
        "boards",
        "woodoo",
        "dec_avail",
        "min_price",
        "max_price",
        "rtype",
        "rtype_name",
        "names",
        "descriptions",
    }
)
_NATURES_PAR_RTYPE: dict[int, NatureHebergement] = dict(enumerate(NatureHebergement, start=1))
_RTYPE_PAR_NATURE: dict[NatureHebergement, int] = {nature: code for code, nature in _NATURES_PAR_RTYPE.items()}

_EXPLICATIONS = {
    -1: "le token ou le code établissement (lcode) est refusé",
    -9: "cette chambre n'existe pas sur WuBook",
    -10: "le code établissement (lcode) ne correspond pas au token",
    -11: "ce nom raccourci est déjà utilisé par une autre chambre",
    -12: "cette chambre est utilisée par une offre spéciale, un canal de vente, un prix ancré ou un forfait",
    -15: "ce plan tarifaire est utilisé par un canal de vente",
    -18: "trop de prix envoyés en une seule fois",
    -19: "une date est déjà passée",
    -24: "WuBook accepte 80 types de chambres au maximum",
    -29: "ce plan tarifaire n'existe pas",
}


class ErreurWired(Exception):
    """WuBook a refusé l'appel, n'a pas répondu, ou a répondu autre chose que ce que prévoit sa documentation."""

    def __init__(self, message: str, code: int | None = None) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class ChambreWired:
    id: int
    nom: str
    parent_id: int | None = None
    ancrage_id: int | None = None
    prix_mini_centimes: int = 0
    prix_maxi_centimes: int = 0
    nom_raccourci: str = ""
    capacite: int = 0
    enfants: int = 0
    prix_defaut_centimes: int = 0
    disponibilite: int = 0
    baisse_disponibilite: int = 0
    channel_manager_uniquement: bool = False
    nature: NatureHebergement | None = None
    pensions: dict[str, Any] = field(default_factory=dict)
    noms: dict[str, Any] = field(default_factory=dict)
    descriptions: dict[str, Any] = field(default_factory=dict)
    champs_inconnus: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PlanWired:
    id: int
    nom: str
    type_plan: TypePlanTarifaire
    parent_id: int | None = None
    variation: int | None = None
    variation_pourcent: bool = False


def _reponse_inattendue(methode: str) -> ErreurWired:
    return ErreurWired(f"Réponse de WuBook illisible ({methode}).")


def _entier(valeur: Any, methode: str) -> int:
    if isinstance(valeur, bool) or not isinstance(valeur, (int, float, str)):
        raise _reponse_inattendue(methode)
    try:
        return int(valeur)
    except (ValueError, OverflowError) as erreur:
        raise _reponse_inattendue(methode) from erreur


def _centiemes(valeur: Any, methode: str) -> int:
    if isinstance(valeur, bool) or not isinstance(valeur, (int, float, str)):
        raise _reponse_inattendue(methode)
    try:
        nombre = float(valeur)
    except ValueError as erreur:
        raise _reponse_inattendue(methode) from erreur
    if not math.isfinite(nombre):
        raise _reponse_inattendue(methode)
    return round(nombre * 100)


def _booleen(valeur: Any, methode: str) -> bool:
    if isinstance(valeur, bool):
        return valeur
    return bool(_entier(valeur or 0, methode))


def _dictionnaire_chambre(ligne: dict[str, Any], cle: str, inconnus: set[str]) -> dict[str, Any]:
    valeur = ligne.get(cle)
    if not valeur:
        return {}
    if isinstance(valeur, dict):
        return dict(valeur)
    inconnus.add(cle)
    return {}


def _rtype(nature: NatureHebergement | None) -> int:
    return _RTYPE_PAR_NATURE[nature] if nature is not None else 1


def _refuser_si_champs_inconnus(chambre: ChambreWired) -> None:
    if chambre.champs_inconnus:
        champs = ", ".join(chambre.champs_inconnus)
        raise ErreurWired(
            f"« {chambre.nom} » contient une information que l'application ne sait pas renvoyer à WuBook "
            f"({champs}). Rien n'a été envoyé pour ne pas l'effacer."
        )


def _variation_wired(variation: int, pourcent: bool) -> tuple[int, float]:
    """`dtype` porte le sens et l'unité, `value` est toujours positif : -1/1 pour cent, -2/2 montant."""
    dtype = 1 if pourcent else 2
    return (dtype if variation >= 0 else -dtype), abs(variation) / 100


def _date(jour: date) -> str:
    return jour.strftime("%d/%m/%Y")


def _transport(url: str, delai: float) -> Transport:
    base = SafeTransport if url.startswith("https:") else Transport

    class TransportAvecDelai(base):  # type: ignore[misc, valid-type]
        def make_connection(self, host):
            connexion = super().make_connection(host)
            connexion.timeout = delai
            return connexion

    return TransportAvecDelai()


class ClientWired:
    """Une connexion à WuBook pour un établissement. Les appels se suivent : WuBook refuse les appels simultanés."""

    def __init__(self, token: str, lcode: str | int, *, url: str | None = None, delai: float = DELAI_SECONDES) -> None:
        adresse = url or URL_WIRED
        self._token = token
        self._lcode = int(lcode)
        self._serveur = ServerProxy(adresse, transport=_transport(adresse, delai), allow_none=False)
        self._jours_envoyes: Counter[int] = Counter()

    def __enter__(self) -> "ClientWired":
        return self

    def __exit__(self, *_exc: object) -> None:
        self._serveur("close")()

    def _appeler(self, methode: str, *arguments: Any) -> Any:
        try:
            reponse = getattr(self._serveur, methode)(self._token, self._lcode, *arguments)
        except (OSError, HTTPException, XmlRpcError) as erreur:
            # Le détail peut contenir la requête, donc le token : il reste hors du message.
            raise ErreurWired("WuBook n'a pas répondu. Réessayez dans quelques instants.") from erreur
        if not isinstance(reponse, (list, tuple)) or len(reponse) != 2:
            raise _reponse_inattendue(methode)
        code = _entier(reponse[0], methode)
        if code != 0:
            brut = " ".join(str(reponse[1]).replace(self._token, "***").split())[:200]
            explication = _EXPLICATIONS.get(code)
            raise ErreurWired(f"WuBook a refusé : {explication or brut or 'erreur sans détail'} (code {code}).", code)
        return reponse[1]

    # Chambres

    def fetch_rooms(self) -> list[ChambreWired]:
        methode = "fetch_rooms"
        lignes = self._appeler(methode, 1)
        if not isinstance(lignes, list):
            raise _reponse_inattendue(methode)
        chambres = []
        for ligne in lignes:
            if not isinstance(ligne, dict):
                raise _reponse_inattendue(methode)
            identifiant = _entier(ligne.get("id"), methode)
            inconnus = {str(cle) for cle in ligne if cle not in _CLES_CHAMBRE_WIRED}
            code_rtype = _entier(ligne.get("rtype") or 0, methode)
            nature = _NATURES_PAR_RTYPE.get(code_rtype) if code_rtype else None
            if code_rtype and nature is None:
                inconnus.add("rtype")
            pensions = _dictionnaire_chambre(ligne, "boards", inconnus)
            noms = _dictionnaire_chambre(ligne, "names", inconnus)
            descriptions = _dictionnaire_chambre(ligne, "descriptions", inconnus)
            chambres.append(
                ChambreWired(
                    id=identifiant,
                    nom=str(ligne.get("name") or "").strip() or f"Chambre {identifiant}",
                    parent_id=_entier(ligne.get("subroom") or 0, methode) or None,
                    ancrage_id=_entier(ligne.get("anchorate") or 0, methode) or None,
                    prix_mini_centimes=_centiemes(ligne.get("min_price") or 0, methode),
                    prix_maxi_centimes=_centiemes(ligne.get("max_price") or 0, methode),
                    nom_raccourci=str(ligne.get("shortname") or "").strip(),
                    capacite=_entier(ligne.get("occupancy") or 0, methode),
                    enfants=_entier(ligne.get("children") or 0, methode),
                    prix_defaut_centimes=_centiemes(ligne.get("price") or 0, methode),
                    disponibilite=_entier(ligne.get("availability") or 0, methode),
                    baisse_disponibilite=_entier(ligne.get("dec_avail") or 0, methode),
                    channel_manager_uniquement=_booleen(ligne.get("woodoo"), methode),
                    nature=nature,
                    pensions=pensions,
                    noms=noms,
                    descriptions=descriptions,
                    champs_inconnus=tuple(sorted(inconnus)),
                )
            )
        return chambres

    def new_room(self, chambre: ChambreWired) -> int:
        return _entier(
            self._appeler(
                "new_room",
                int(chambre.channel_manager_uniquement),
                chambre.nom,
                chambre.capacite,
                chambre.prix_defaut_centimes / 100,
                chambre.disponibilite,
                chambre.nom_raccourci,
                PENSION_ENVOYEE,
                dict(chambre.noms),
                dict(chambre.descriptions),
                dict(chambre.pensions),
                _rtype(chambre.nature),
                chambre.prix_mini_centimes / 100,
                chambre.prix_maxi_centimes / 100,
            ),
            "new_room",
        )

    def new_virtual_room(self, chambre: ChambreWired) -> int:
        return _entier(
            self._appeler(
                "new_virtual_room",
                chambre.parent_id or 0,
                int(chambre.channel_manager_uniquement),
                chambre.nom,
                chambre.capacite,
                chambre.enfants,
                chambre.prix_defaut_centimes / 100,
                chambre.nom_raccourci,
                PENSION_ENVOYEE,
                dict(chambre.noms),
                dict(chambre.descriptions),
                dict(chambre.pensions),
                chambre.baisse_disponibilite,
                chambre.prix_mini_centimes / 100,
                chambre.prix_maxi_centimes / 100,
            ),
            "new_virtual_room",
        )

    def mod_room(self, chambre: ChambreWired) -> None:
        _refuser_si_champs_inconnus(chambre)
        self._appeler(
            "mod_room",
            chambre.id,
            chambre.nom,
            chambre.capacite,
            chambre.prix_defaut_centimes / 100,
            chambre.disponibilite,
            chambre.nom_raccourci,
            PENSION_ENVOYEE,
            dict(chambre.noms),
            dict(chambre.descriptions),
            dict(chambre.pensions),
            chambre.prix_mini_centimes / 100,
            chambre.prix_maxi_centimes / 100,
            _rtype(chambre.nature),
            int(chambre.channel_manager_uniquement),
        )

    def mod_virtual_room(self, chambre: ChambreWired) -> None:
        _refuser_si_champs_inconnus(chambre)
        self._appeler(
            "mod_virtual_room",
            chambre.id,
            chambre.nom,
            chambre.capacite,
            chambre.enfants,
            chambre.prix_defaut_centimes / 100,
            chambre.nom_raccourci,
            PENSION_ENVOYEE,
            dict(chambre.noms),
            dict(chambre.descriptions),
            dict(chambre.pensions),
            chambre.baisse_disponibilite,
            chambre.prix_mini_centimes / 100,
            chambre.prix_maxi_centimes / 100,
            int(chambre.channel_manager_uniquement),
        )

    def del_room(self, chambre_id: int) -> None:
        self._appeler("del_room", chambre_id)

    # Suppléments

    def fetch_opportunities(self) -> list[tuple[int, str]]:
        methode = "fetch_opportunities"
        lignes = self._appeler(methode)
        if not isinstance(lignes, list):
            raise _reponse_inattendue(methode)
        supplements: list[tuple[int, str]] = []
        for ligne in lignes:
            if not isinstance(ligne, dict):
                raise _reponse_inattendue(methode)
            extra = ligne.get("extra")
            if extra not in (0, 1):
                raise _reponse_inattendue(methode)
            if extra == 0:
                continue
            identifiant, nom = ligne.get("oid"), ligne.get("name")
            if type(identifiant) is not int or identifiant <= 0 or not isinstance(nom, str) or not nom.strip():
                raise _reponse_inattendue(methode)
            supplements.append((identifiant, nom.strip()))
        return supplements

    # Plans tarifaires

    def get_pricing_plans(self) -> list[PlanWired]:
        methode = "get_pricing_plans"
        lignes = self._appeler(methode)
        if not isinstance(lignes, list):
            raise _reponse_inattendue(methode)
        plans = []
        for ligne in lignes:
            if not isinstance(ligne, dict):
                raise _reponse_inattendue(methode)
            identifiant = _entier(ligne.get("id"), methode)
            nom = str(ligne.get("name") or "").strip() or f"Plan {identifiant}"
            dtype = _entier(ligne.get("variation_type") or 0, methode)
            parent = ligne.get("vpid")
            if dtype in (-2, -1, 1, 2) and parent is not None:
                centiemes = _centiemes(ligne.get("variation") or 0, methode)
                plans.append(
                    PlanWired(
                        id=identifiant,
                        nom=nom,
                        type_plan=TypePlanTarifaire.virtuel,
                        parent_id=_entier(parent, methode),
                        variation=centiemes if dtype > 0 else -centiemes,
                        variation_pourcent=abs(dtype) == 1,
                    )
                )
                continue
            # La parité est toujours journalière ; les autres plans non journaliers sont les anciens plans intensifs.
            journalier = identifiant == PLAN_PARITE or bool(_entier(ligne.get("daily") or 0, methode))
            type_plan = TypePlanTarifaire.journalier if journalier else TypePlanTarifaire.intensif
            plans.append(PlanWired(id=identifiant, nom=nom, type_plan=type_plan))
        return plans

    def add_pricing_plan(self, nom: str) -> int:
        return _entier(self._appeler("add_pricing_plan", nom), "add_pricing_plan")

    def add_vplan(self, nom: str, parent_id: int, variation: int, pourcent: bool) -> int:
        dtype, valeur = _variation_wired(variation, pourcent)
        return _entier(self._appeler("add_vplan", nom, parent_id, dtype, valeur), "add_vplan")

    def mod_vplans(self, plan_id: int, variation: int, pourcent: bool) -> None:
        dtype, valeur = _variation_wired(variation, pourcent)
        self._appeler("mod_vplans", [{"pid": plan_id, "variation": valeur, "variation_type": dtype}])

    def update_plan_name(self, plan_id: int, nom: str) -> None:
        self._appeler("update_plan_name", plan_id, nom)

    def del_plan(self, plan_id: int) -> None:
        self._appeler("del_plan", plan_id)

    # Prix par jour d'un plan journalier

    def fetch_plan_prices(
        self, plan_id: int, debut: date, fin: date, chambres: Sequence[int] = ()
    ) -> dict[int, list[int]]:
        """Prix de `debut` à `fin` inclus, en centimes, par identifiant de chambre."""
        methode = "fetch_plan_prices"
        brut = self._appeler(methode, plan_id, _date(debut), _date(fin), list(chambres))
        if not isinstance(brut, dict):
            raise _reponse_inattendue(methode)
        attendu = (fin - debut).days + 1
        prix: dict[int, list[int]] = {}
        for chambre, valeurs in brut.items():
            if not isinstance(valeurs, list) or len(valeurs) != attendu:
                raise _reponse_inattendue(methode)
            prix[_entier(chambre, methode)] = [_centiemes(valeur, methode) for valeur in valeurs]
        return prix

    def update_plan_prices(self, plan_id: int, debut: date, prix: Mapping[int, Sequence[int]]) -> None:
        """Écrit les prix jour après jour depuis `debut`, en centimes, par identifiant de chambre."""
        self._attendre_si_besoin({chambre: len(valeurs) for chambre, valeurs in prix.items()})
        struct = {str(chambre): [centimes / 100 for centimes in valeurs] for chambre, valeurs in prix.items()}
        self._appeler("update_plan_prices", plan_id, _date(debut), struct)

    def _attendre_si_besoin(self, jours_par_chambre: Mapping[int, int]) -> None:
        """Marque une pause avant qu'une chambre ne dépasse le nombre de jours permis par seconde."""
        if any(self._jours_envoyes[chambre] + nb > MAX_JOURS_PAR_SECONDE for chambre, nb in jours_par_chambre.items()):
            time.sleep(1)
            self._jours_envoyes.clear()
        self._jours_envoyes.update(jours_par_chambre)
