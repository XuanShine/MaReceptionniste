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
from typing import Any, Self
from xmlrpc.client import Error as XmlRpcError
from xmlrpc.client import SafeTransport, ServerProxy, Transport

from ma_receptionniste.models import NatureHebergement, Restrictions, TypePlanRestriction, TypePlanTarifaire

URL_WIRED = "https://wired.wubook.net/xrws/"
DELAI_SECONDES = 60.0
PLAN_PARITE = 0
PLAN_STANDARD = 0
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
    }
)
_NATURES_PAR_RTYPE: dict[int, NatureHebergement] = dict(enumerate(NatureHebergement, start=1))
_RTYPE_PAR_NATURE: dict[NatureHebergement, int] = {nature: code for code, nature in _NATURES_PAR_RTYPE.items()}

_EXPLICATIONS = {
    -1: "le token ou le code établissement (lcode) est refusé",
    -9: "cette chambre n'existe pas sur le Channel Manager",
    -10: "le code établissement (lcode) ne correspond pas au token",
    -11: "ce nom raccourci est déjà utilisé par une autre chambre",
    -12: "cette chambre est utilisée par une offre spéciale, un canal de vente, un prix ancré ou un forfait",
    -15: "ce plan est utilisé par un canal de vente",
    -18: "trop de prix envoyés en une seule fois",
    -19: "une date est déjà passée",
    -22: "ce compte Channel Manager n'a pas le droit de faire cette opération",
    -24: "le Channel Manager accepte 80 types de chambres au maximum",
    -29: "ce plan n'existe pas",
}

_CHAMPS_RESTRICTIONS_WIRED: tuple[tuple[str, str, bool], ...] = (
    ("sejour_mini", "min_stay", False),
    ("sejour_mini_arrivee", "min_stay_arrival", False),
    ("sejour_maxi", "max_stay", False),
    ("sejour_maxi_arrivee", "max_stay_arrival", False),
    ("ferme", "closed", True),
    ("ferme_arrivee", "closed_arrival", True),
    ("ferme_depart", "closed_departure", True),
)


class ErreurWired(Exception):
    """WuBook a refusé l'appel, n'a pas répondu, ou a répondu autre chose que ce que prévoit sa documentation."""

    def __init__(self, message: str, code: int | None = None) -> None:
        super().__init__(message)
        self.code = code


class ReponseIncertaine(ErreurWired):
    """L'appel est parti vers WuBook, mais son résultat est inconnu."""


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


@dataclass(frozen=True, slots=True)
class PlanRestrictionWired:
    id: int
    nom: str
    type_plan: TypePlanRestriction
    regles: Restrictions | None = None


@dataclass(frozen=True, slots=True)
class EtablissementWired:
    lcode: int
    nom: str = ""


@dataclass(frozen=True, slots=True)
class CompteWired:
    code: str
    email: str
    etablissements: tuple[EtablissementWired, ...]


@dataclass(frozen=True, slots=True)
class EtablissementACreer:
    nom: str
    adresse: str
    code_postal: str
    ville: str
    pays: str
    telephone: str
    site: str
    email_contact: str
    email_reservation: str
    fuseau: str | None = None


@dataclass(frozen=True, slots=True)
class ProprietaireACreer:
    prenom: str
    nom: str
    telephone: str
    email: str
    langue: str
    devise: str


@dataclass(frozen=True, slots=True)
class CompteCree:
    lcode: int
    acode: str
    mot_de_passe: str = field(repr=False)


def _reponse_inattendue(methode: str) -> ErreurWired:
    return ErreurWired(f"Réponse du Channel Manager illisible ({methode}).")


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


def _restrictions_depuis_wired(brut: Any, methode: str) -> Restrictions:
    if not isinstance(brut, dict):
        raise _reponse_inattendue(methode)
    valeurs: dict[str, int | bool] = {}
    for champ_fr, champ_wb, est_booleen in _CHAMPS_RESTRICTIONS_WIRED:
        valeur = brut.get(champ_wb)
        entier = 0 if valeur is None else _entier(valeur, methode)
        valeurs[champ_fr] = bool(entier) if est_booleen else entier
    return Restrictions(**valeurs)  # type: ignore[arg-type]


def _restrictions_vers_wired(regles: Restrictions) -> dict[str, int]:
    return {champ_wb: int(getattr(regles, champ_fr)) for champ_fr, champ_wb, _ in _CHAMPS_RESTRICTIONS_WIRED}


def _lcode_etablissement(valeur: Any, methode: str) -> int:
    if isinstance(valeur, bool):
        raise _reponse_inattendue(methode)
    if isinstance(valeur, int):
        if valeur <= 0:
            raise _reponse_inattendue(methode)
        return valeur
    if isinstance(valeur, str):
        propre = valeur.strip()
        if propre.isascii() and propre.isdigit() and int(propre) > 0:
            return int(propre)
    raise _reponse_inattendue(methode)


def _liste_etablissements(infos: dict[str, Any], methode: str) -> list[Any]:
    if "properties" in infos:
        valeur = infos["properties"]
        if not isinstance(valeur, list):
            raise _reponse_inattendue(methode)
        return valeur
    listes = [valeur for valeur in infos.values() if isinstance(valeur, list)]
    if len(listes) != 1:
        raise _reponse_inattendue(methode)
    return listes[0]


def _etablissement_wired(element: Any, methode: str) -> EtablissementWired:
    if isinstance(element, dict):
        brut_lcode = element.get("lcode")
        if brut_lcode is None:
            brut_lcode = element.get("id")
        lcode = _lcode_etablissement(brut_lcode, methode)
        nom_brut = element.get("name")
        if nom_brut is not None and not isinstance(nom_brut, str):
            raise _reponse_inattendue(methode)
        return EtablissementWired(lcode=lcode, nom=(nom_brut or "").strip())
    return EtablissementWired(lcode=_lcode_etablissement(element, methode), nom="")


def _dictionnaire_chambre(ligne: dict[str, Any], cle: str, inconnus: set[str]) -> dict[str, Any]:
    valeur = ligne.get(cle)
    if not valeur:
        return {}
    if isinstance(valeur, dict):
        return dict(valeur)
    inconnus.add(cle)
    return {}


def _extraire_traductions(ligne: dict[str, Any]) -> tuple[dict[str, str], dict[str, str], set[str]]:
    # Format observé sur le vrai WuBook (contrairement à sa documentation) : clés name_<langue> et descr_<langue>.
    noms: dict[str, str] = {}
    descriptions: dict[str, str] = {}
    inconnus: set[str] = set()
    for cle, valeur in ligne.items():
        if cle in _CLES_CHAMBRE_WIRED:
            continue
        if isinstance(cle, str) and isinstance(valeur, str):
            if cle.startswith("name_") and len(cle) > 5:
                noms[cle[5:]] = valeur
                continue
            if cle.startswith("descr_") and len(cle) > 6:
                descriptions[cle[6:]] = valeur
                continue
        inconnus.add(str(cle))
    return noms, descriptions, inconnus


def _rtype(nature: NatureHebergement | None) -> int:
    return _RTYPE_PAR_NATURE[nature] if nature is not None else 1


def _refuser_si_champs_inconnus(chambre: ChambreWired) -> None:
    if chambre.champs_inconnus:
        champs = ", ".join(chambre.champs_inconnus)
        raise ErreurWired(
            f"« {chambre.nom} » contient une information que l'application ne sait pas renvoyer au Channel Manager "
            f"({champs}). Rien n'a été envoyé pour ne pas l'effacer."
        )


def _variation_wired(variation: int, pourcent: bool) -> tuple[int, float]:
    """`dtype` porte le sens et l'unité, `value` est toujours positif : -1/1 pour cent, -2/2 montant."""
    dtype = 1 if pourcent else 2
    return (dtype if variation >= 0 else -dtype), abs(variation) / 100


def _date(jour: date) -> str:
    return jour.strftime("%d/%m/%Y")


def _transport(url: str, delai: float, *, relancer: bool = True) -> Transport:
    base = SafeTransport if url.startswith("https:") else Transport

    class TransportAvecDelai(base):  # type: ignore[misc, valid-type]
        def make_connection(self, host):
            connexion = super().make_connection(host)
            connexion.timeout = delai
            return connexion

        if not relancer:

            def request(self, host, handler, request_body, verbose=False):
                # Sans second essai : évite de renvoyer une création si le serveur coupe après l'avoir exécutée.
                return self.single_request(host, handler, request_body, verbose)

    return TransportAvecDelai()


class _ConnexionWired:
    """Connexion XML-RPC à WuBook, commune aux appels d'établissement et d'administrateur."""

    def __init__(
        self,
        token: str,
        *,
        url: str | None = None,
        delai: float = DELAI_SECONDES,
        relancer: bool = True,
    ) -> None:
        adresse = url or URL_WIRED
        self._url = adresse
        self._delai = delai
        self._token = token
        self._serveur = ServerProxy(adresse, transport=_transport(adresse, delai, relancer=relancer), allow_none=False)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exc: object) -> None:
        self._serveur("close")()

    def _explication_refus(self, code: int) -> str | None:
        return _EXPLICATIONS.get(code)

    def _executer(self, methode: str, *arguments: Any) -> Any:
        try:
            reponse = getattr(self._serveur, methode)(self._token, *arguments)
        except (OSError, HTTPException, XmlRpcError) as erreur:
            # Le détail peut contenir la requête, donc le token : il reste hors du message.
            raise ErreurWired("Le Channel Manager n'a pas répondu. Réessayez dans quelques instants.") from erreur
        if not isinstance(reponse, (list, tuple)) or len(reponse) != 2:
            raise _reponse_inattendue(methode)
        code = _entier(reponse[0], methode)
        if code != 0:
            texte_brut = str(reponse[1])
            if self._token:
                texte_brut = texte_brut.replace(self._token, "***")
            brut = " ".join(texte_brut.split())[:200]
            explication = self._explication_refus(code)
            raise ErreurWired(
                f"Le Channel Manager a refusé : {explication or brut or 'erreur sans détail'} (code {code}).",
                code,
            )
        return reponse[1]


class ClientWired(_ConnexionWired):
    """Une connexion à WuBook pour un établissement. Les appels se suivent : WuBook refuse les appels simultanés."""

    def __init__(self, token: str, lcode: str | int, *, url: str | None = None, delai: float = DELAI_SECONDES) -> None:
        super().__init__(token, url=url, delai=delai)
        self._lcode = int(lcode)
        self._jours_envoyes: Counter[int] = Counter()

    def _appeler(self, methode: str, *arguments: Any) -> Any:
        return self._executer(methode, self._lcode, *arguments)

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
            noms, descriptions, inconnus = _extraire_traductions(ligne)
            code_rtype = _entier(ligne.get("rtype") or 0, methode)
            nature = _NATURES_PAR_RTYPE.get(code_rtype) if code_rtype else None
            if code_rtype and nature is None:
                inconnus.add("rtype")
            pensions = _dictionnaire_chambre(ligne, "boards", inconnus)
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

    # Restrictions

    def fetch_rooms_values(self, debut: date, fin: date, chambres: Sequence[int]) -> dict[int, list[Restrictions]]:
        """Lit les valeurs journalières des chambres : seules les restrictions du plan standard sont gardées."""
        methode = "fetch_rooms_values"
        brut = self._appeler(methode, _date(debut), _date(fin), list(chambres))
        if not isinstance(brut, dict):
            raise _reponse_inattendue(methode)
        attendu = (fin - debut).days + 1
        resultat: dict[int, list[Restrictions]] = {}
        for chambre, jours in brut.items():
            if not isinstance(jours, list) or len(jours) != attendu:
                raise _reponse_inattendue(methode)
            resultat[_entier(chambre, methode)] = [_restrictions_depuis_wired(jour, methode) for jour in jours]
        return resultat

    def rplan_rplans(self) -> list[PlanRestrictionWired]:
        methode = "rplan_rplans"
        lignes = self._appeler(methode)
        if not isinstance(lignes, list):
            raise _reponse_inattendue(methode)
        plans: list[PlanRestrictionWired] = []
        for ligne in lignes:
            if not isinstance(ligne, dict):
                raise _reponse_inattendue(methode)
            identifiant = _entier(ligne.get("id"), methode)
            nom = str(ligne.get("name") or "").strip() or f"Plan {identifiant}"
            if "rules" in ligne:
                plans.append(
                    PlanRestrictionWired(
                        id=identifiant,
                        nom=nom,
                        type_plan=TypePlanRestriction.fixe,
                        regles=_restrictions_depuis_wired(ligne["rules"], methode),
                    )
                )
            else:
                plans.append(
                    PlanRestrictionWired(
                        id=identifiant,
                        nom=nom,
                        type_plan=TypePlanRestriction.journalier,
                        regles=None,
                    )
                )
        return plans

    def rplan_add_rplan(self, nom: str, *, fixe: bool) -> int:
        return _entier(self._appeler("rplan_add_rplan", nom, int(fixe)), "rplan_add_rplan")

    def rplan_rename_rplan(self, plan_id: int, nom: str) -> None:
        self._appeler("rplan_rename_rplan", plan_id, nom)

    def rplan_del_rplan(self, plan_id: int) -> None:
        self._appeler("rplan_del_rplan", plan_id)

    def rplan_update_rplan_rules(self, plan_id: int, regles: Restrictions) -> None:
        self._appeler("rplan_update_rplan_rules", plan_id, _restrictions_vers_wired(regles))

    def rplan_get_rplan_values(self, plan_id: int, debut: date, fin: date) -> dict[int, list[Restrictions]]:
        """Lit les restrictions d'un plan journalier (un seul plan par appel), de `debut` à `fin` inclus."""
        methode = "rplan_get_rplan_values"
        brut = self._appeler(methode, _date(debut), _date(fin), [plan_id])
        if not isinstance(brut, dict) or str(plan_id) not in brut:
            raise _reponse_inattendue(methode)
        chambres = brut[str(plan_id)]
        if not isinstance(chambres, dict):
            raise _reponse_inattendue(methode)
        attendu = (fin - debut).days + 1
        resultat: dict[int, list[Restrictions]] = {}
        for chambre, jours in chambres.items():
            if not isinstance(jours, list) or len(jours) != attendu:
                raise _reponse_inattendue(methode)
            resultat[_entier(chambre, methode)] = [_restrictions_depuis_wired(jour, methode) for jour in jours]
        return resultat

    def rplan_update_rplan_values(
        self, plan_id: int, debut: date, valeurs: Mapping[int, Sequence[Restrictions | None]]
    ) -> None:
        """Écrit les restrictions jour après jour depuis `debut`, par identifiant de chambre (`None` = inchangé)."""
        if not valeurs:
            return
        longueur = max(len(suite) for suite in valeurs.values())
        if longueur == 0:
            return
        self._attendre_si_besoin({chambre: longueur for chambre in valeurs})
        struct = {
            str(chambre): [{} if jour is None else _restrictions_vers_wired(jour) for jour in suite]
            + [{}] * (longueur - len(suite))
            for chambre, suite in valeurs.items()
        }
        self._appeler("rplan_update_rplan_values", plan_id, _date(debut), struct)

    def _attendre_si_besoin(self, jours_par_chambre: Mapping[int, int]) -> None:
        """Marque une pause avant qu'une chambre ne dépasse le nombre de jours permis par seconde."""
        if any(self._jours_envoyes[chambre] + nb > MAX_JOURS_PAR_SECONDE for chambre, nb in jours_par_chambre.items()):
            time.sleep(1)
            self._jours_envoyes.clear()
        self._jours_envoyes.update(jours_par_chambre)


class ClientWiredAdministrateur(_ConnexionWired):
    """Connexion avec la clé du compte administrateur (« corporate »), qui gère les comptes des hôtels."""

    def _explication_refus(self, code: int) -> str | None:
        if code == -1:
            return "la clé du compte administrateur est refusée"
        return super()._explication_refus(code)

    def comptes(self) -> list[CompteWired]:
        methode = "corporate_fetch_accounts"
        try:
            brut = self._executer(methode)
        except ErreurWired as erreur:
            # WuBook renvoie -100 (« Invalid Input ») sur un compte administrateur encore vide.
            if erreur.code == -100:
                return []
            raise
        if brut == {} or brut == []:
            return []
        if not isinstance(brut, dict):
            raise _reponse_inattendue(methode)
        resultat: list[CompteWired] = []
        for code, infos in brut.items():
            if not isinstance(code, str) or not code.strip() or not isinstance(infos, dict):
                raise _reponse_inattendue(methode)
            email_brut = infos.get("email")
            if email_brut is not None and not isinstance(email_brut, str):
                raise _reponse_inattendue(methode)
            brut_etablissements = _liste_etablissements(infos, methode)
            etablissements = tuple(_etablissement_wired(elem, methode) for elem in brut_etablissements)
            resultat.append(
                CompteWired(
                    code=code.strip(),
                    email=(email_brut or "").strip(),
                    etablissements=etablissements,
                )
            )
        resultat.sort(key=lambda compte: (compte.email.casefold(), compte.code))
        return resultat

    def creer_compte(
        self,
        etablissement: EtablissementACreer,
        proprietaire: ProprietaireACreer,
    ) -> CompteCree:
        methode = "corporate_new_account_and_property"
        lodg: dict[str, str] = {
            "name": etablissement.nom,
            "address": etablissement.adresse,
            "url": etablissement.site,
            "zip": etablissement.code_postal,
            "city": etablissement.ville,
            "phone": etablissement.telephone,
            "contact_email": etablissement.email_contact,
            "booking_email": etablissement.email_reservation,
            "country": etablissement.pays,
        }
        fuseau = (etablissement.fuseau or "").strip()
        if fuseau:
            lodg["timezone"] = fuseau
        account = {
            "first_name": proprietaire.prenom,
            "last_name": proprietaire.nom,
            "phone": proprietaire.telephone,
            "lang": proprietaire.langue,
            "email": proprietaire.email,
            "currency": proprietaire.devise,
        }
        try:
            with ClientWiredAdministrateur(
                self._token, url=self._url, delai=self._delai, relancer=False
            ) as connexion_creation:
                brut = connexion_creation._executer(methode, lodg, 0, account)
        except ErreurWired as erreur:
            if erreur.code is not None:
                raise
            raise ReponseIncertaine(str(erreur)) from erreur
        if not isinstance(brut, dict):
            raise ReponseIncertaine(f"Réponse du Channel Manager illisible ({methode}).")
        try:
            lcode = _lcode_etablissement(brut.get("lcode"), methode)
        except ErreurWired as erreur:
            raise ReponseIncertaine(f"Réponse du Channel Manager illisible ({methode}).") from erreur
        acode = brut.get("acode")
        mot_de_passe = brut.get("password")
        if (
            not isinstance(acode, str)
            or not acode.strip()
            or not isinstance(mot_de_passe, str)
            or not mot_de_passe.strip()
        ):
            raise ReponseIncertaine(f"Réponse du Channel Manager illisible ({methode}).")
        return CompteCree(lcode=lcode, acode=acode.strip(), mot_de_passe=mot_de_passe)
