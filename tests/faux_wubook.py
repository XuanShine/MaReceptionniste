"""Faux serveur WuBook : les appels XML-RPC documentés, en mémoire, sur un vrai port HTTP local.

Il applique les règles de la documentation officielle (dates jj/mm/aaaa, clés texte, dates passées refusées, prix d'une
chambre ancrée calculé par le serveur…) pour que les tests passent par le même format que la production.
"""

import copy
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from xmlrpc.server import SimpleXMLRPCRequestHandler, SimpleXMLRPCServer

JETON = "jeton-de-test"
JETON_ADMINISTRATEUR = "jeton-administrateur"
LCODE = 123456

DOUBLE_CLASSIQUE, DOUBLE_BALCON, SINGLE_CLASSIQUE, SINGLE_BALCON = 1001, 1002, 1003, 1004
PARITE, NON_REMBOURSABLE, AGENCES = 0, 11, 12
STANDARD, SEMAINE, BOOKING = 0, 21, 22
MAX_CHAMBRES = 80

_RESTRICTION_VIDE = {
    "min_stay": 0,
    "min_stay_arrival": 0,
    "max_stay": 0,
    "max_stay_arrival": 0,
    "closed": 0,
    "closed_arrival": 0,
    "closed_departure": 0,
}

_PENSIONS = frozenset({"nb", "bb", "hb", "fb", "ai"})
_NATURES = {
    1: "Room",
    2: "Apartment",
    3: "Bed",
    4: "Unit",
    5: "Bungalow",
    6: "Tent",
    7: "Villa",
    8: "Chalet",
    9: "RV park",
}


_CLES_LODG_REQUISES = frozenset(
    {
        "name",
        "address",
        "url",
        "zip",
        "city",
        "phone",
        "contact_email",
        "booking_email",
        "country",
    }
)
_CLES_LODG_AUTORISEES = _CLES_LODG_REQUISES | {"timezone"}
_CLES_ACCOUNT_REQUISES = frozenset({"first_name", "last_name", "phone", "lang", "email", "currency"})


class Refus(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


def _chambre(
    identifiant: int, nom: str, nom_raccourci: str, prix: float, *, subroom: int = 0, anchorate: int = 0
) -> dict:
    return {
        "id": identifiant,
        "name": nom,
        "shortname": nom_raccourci,
        "occupancy": 2,
        "men": 2,
        "children": 0,
        "subroom": subroom,
        "anchorate": anchorate,
        "price": prix,
        "availability": 1,
        "board": "nb",
        "boards": {},
        "woodoo": 0,
        "dec_avail": 0,
        "min_price": 0,
        "max_price": 0,
        "rtype": 1,
        "rtype_name": "Room",
    }


class FauxWubook:
    """Deux chambres réelles et leurs virtuelles, la parité, un plan virtuel qui en dérive et un plan journalier."""

    def __init__(self, aujourd_hui: date) -> None:
        self.aujourd_hui = aujourd_hui
        self.chambres = {
            DOUBLE_CLASSIQUE: _chambre(DOUBLE_CLASSIQUE, "Double Classique", "DC", 85.0),
            DOUBLE_BALCON: _chambre(DOUBLE_BALCON, "Double Balcon", "DB", 100.0),
            SINGLE_CLASSIQUE: _chambre(SINGLE_CLASSIQUE, "Single Classique", "SC", 77.0, subroom=DOUBLE_CLASSIQUE),
            SINGLE_BALCON: _chambre(SINGLE_BALCON, "Single Balcon", "SB", 92.0, subroom=DOUBLE_BALCON),
        }
        self.plans: dict[int, dict] = {
            PARITE: {"id": PARITE, "name": "WuBook Parity", "daily": 1},
            NON_REMBOURSABLE: {
                "id": NON_REMBOURSABLE,
                "name": "Non remboursable",
                "daily": 0,
                "vpid": PARITE,
                "variation": 10.0,
                "variation_type": -1,
            },
            AGENCES: {"id": AGENCES, "name": "Agences", "daily": 1},
        }
        self.prix: dict[tuple[int, int, date], float] = {}
        self.plans_restrictions: dict[int, dict] = {
            SEMAINE: {
                "id": SEMAINE,
                "name": "Semaine",
                "rules": {
                    "min_stay": 7,
                    "min_stay_arrival": 0,
                    "max_stay": 0,
                    "closed": 0,
                    "closed_arrival": 0,
                    "closed_departure": 0,
                },
            },
            BOOKING: {"id": BOOKING, "name": "Booking"},
        }
        self.restrictions: dict[tuple[int, int, date], dict] = {}
        self.supplements: list[dict] = []
        self.comptes: dict[str, dict] = {}
        self._prochain_compte = 1
        self._prochain_lcode = 700_001
        self.appels: list[tuple] = []
        # Écart fixe appliqué par le serveur à chaque chambre ancrée.
        self.ancrages: dict[int, float] = {}
        # Appelé avant chaque méthode : permet à un test de simuler une panne ou un changement au mauvais moment.
        self.avant_appel: Callable[[str], None] = lambda methode: None

    # Préparation et contrôle par les tests

    def ancrer(self, chambre: int, reference: int, ecart: float) -> None:
        self.chambres[chambre]["anchorate"] = reference
        self.ancrages[chambre] = ecart

    def prix_du(self, plan: int, chambre: int, jour: date) -> float:
        if chambre in self.ancrages:
            return self.prix_du(plan, self.chambres[chambre]["anchorate"], jour) + self.ancrages[chambre]
        return self.prix.get((plan, chambre, jour), self.chambres[chambre]["price"])

    def restriction_du(self, plan: int, chambre: int, jour: date) -> dict[str, int]:
        return {**_RESTRICTION_VIDE, **self.restrictions.get((plan, chambre, jour), {})}

    def methodes_appelees(self) -> list[str]:
        return [appel[0] for appel in self.appels]

    # Point d'entrée XML-RPC

    def _lcodes_administrateur(self) -> set[int]:
        codes: set[int] = set()
        for infos in self.comptes.values():
            if not isinstance(infos, dict):
                continue
            etabs = infos.get("properties")
            if not isinstance(etabs, list):
                listes = [valeur for valeur in infos.values() if isinstance(valeur, list)]
                etabs = listes[0] if len(listes) == 1 else []
            for elem in etabs:
                brut = elem.get("lcode", elem.get("id")) if isinstance(elem, dict) else elem
                if isinstance(brut, int) and not isinstance(brut, bool) and brut > 0:
                    codes.add(brut)
                elif isinstance(brut, str) and brut.strip().isascii() and brut.strip().isdigit():
                    valeur = int(brut.strip())
                    if valeur > 0:
                        codes.add(valeur)
        return codes

    def _dispatch(self, methode: str, arguments: tuple):
        if methode.startswith("corporate_"):
            jeton, *reste = arguments
            self.appels.append((methode, *reste))
            if jeton != JETON_ADMINISTRATEUR:
                return [-1, "Authentication Failed"]
        else:
            jeton, lcode, *reste = arguments
            self.appels.append((methode, *reste))
            valide_hotel = jeton == JETON and lcode == LCODE
            valide_admin = jeton == JETON_ADMINISTRATEUR and lcode in self._lcodes_administrateur()
            if not (valide_hotel or valide_admin):
                return [-1, "Authentication Failed"]
        try:
            self.avant_appel(methode)
            return [0, getattr(self, f"_api_{methode}")(*reste)]
        except Refus as refus:
            return [refus.code, str(refus)]

    @staticmethod
    def _jour(texte: str) -> date:
        return datetime.strptime(texte, "%d/%m/%Y").date()

    def _plan(self, identifiant: int) -> dict:
        if identifiant not in self.plans:
            raise Refus(-29, "Invalid pricing plan ID")
        return self.plans[identifiant]

    def _plan_journalier(self, identifiant: int) -> dict:
        plan = self._plan(identifiant)
        if not plan["daily"]:
            raise Refus(-103, "Make sure the specified pricing plan is Daily")
        return plan

    def _nouveau_plan(self, plan: dict) -> int:
        identifiant = max(self.plans) + 1
        self.plans[identifiant] = {"id": identifiant, **plan}
        return identifiant

    def _verifier_chambre(
        self,
        *,
        shortname: str,
        beds: int,
        children: int,
        defprice: float,
        defboard: str,
        boards: dict | None,
        rtype: int,
        min_price: float,
        max_price: float,
        ignorer: int | None = None,
    ) -> None:
        if not isinstance(shortname, str) or not shortname.strip() or len(shortname) > 4:
            raise Refus(-13, "Shortname: max 4 chars please")
        if any(cid != ignorer and c["shortname"] == shortname for cid, c in self.chambres.items()):
            raise Refus(-11, "Shortname has to be unique. This shortname is already used")
        if beds <= 0 or children < 0 or children >= beds:
            raise Refus(-13, "Wrong call: pass right arguments please")
        if defprice <= 0:
            raise Refus(-13, "Please specify a greater then zero default price.")
        if (min_price != 0 and min_price < 5) or (max_price != 0 and max_price < 5):
            raise Refus(-13, "Min/max price must be 0 or >= 5")
        if rtype not in _NATURES:
            raise Refus(-13, "Wrong rtype field")
        if defboard not in _PENSIONS:
            raise Refus(-13, "Invalid default board")
        if boards and (not isinstance(boards, dict) or any(cle not in _PENSIONS for cle in boards)):
            raise Refus(-13, "Invalid board identifier")

    def _api_fetch_rooms(self, ancillary: int = 0) -> list[dict]:
        resultat = []
        for chambre in self.chambres.values():
            copie = copy.deepcopy(chambre)
            if copie.get("boards") == {}:
                copie["boards"] = ""
            for cle, prefixe in (("names", "name_"), ("descriptions", "descr_")):
                valeur = copie.get(cle)
                if isinstance(valeur, dict):
                    copie.pop(cle, None)
                    if ancillary == 1:
                        for langue, texte in valeur.items():
                            copie[f"{prefixe}{langue}"] = texte
                elif ancillary != 1:
                    copie.pop(cle, None)
            resultat.append(copie)
        return resultat

    def _api_new_room(
        self,
        woodoo: int,
        name: str,
        beds: int,
        defprice: float,
        avail: int,
        shortname: str,
        defboard: str,
        names: dict | None = None,
        descriptions: dict | None = None,
        boards: dict | None = None,
        rtype: int = 1,
        min_price: float = 0,
        max_price: float = 0,
    ) -> int:
        if len(self.chambres) >= MAX_CHAMBRES:
            raise Refus(-24, "limit is reached each property can contain max 80 rooms types.")
        self._verifier_chambre(
            shortname=shortname,
            beds=beds,
            children=0,
            defprice=defprice,
            defboard=defboard,
            boards=boards,
            rtype=rtype,
            min_price=min_price,
            max_price=max_price,
        )
        identifiant = max(self.chambres, default=1000) + 1
        self.chambres[identifiant] = {
            "id": identifiant,
            "name": name,
            "shortname": shortname,
            "occupancy": int(beds),
            "men": int(beds),
            "children": 0,
            "subroom": 0,
            "anchorate": 0,
            "price": float(defprice),
            "availability": int(avail),
            "board": defboard,
            "boards": copy.deepcopy(boards or {}),
            "woodoo": int(bool(woodoo)),
            "dec_avail": 0,
            "min_price": float(min_price),
            "max_price": float(max_price),
            "rtype": rtype,
            "rtype_name": _NATURES[rtype],
            "names": copy.deepcopy(names or {}),
            "descriptions": copy.deepcopy(descriptions or {}),
        }
        return identifiant

    def _api_new_virtual_room(
        self,
        rid: int,
        woodoo: int,
        name: str,
        beds: int,
        children: int,
        defprice: float,
        shortname: str,
        defboard: str,
        names: dict | None = None,
        descriptions: dict | None = None,
        boards: dict | None = None,
        dec_avail: int = 0,
        min_price: float = 0,
        max_price: float = 0,
    ) -> int:
        if len(self.chambres) >= MAX_CHAMBRES:
            raise Refus(-24, "limit is reached each property can contain max 80 rooms types.")
        if rid not in self.chambres:
            raise Refus(-9, "Invalid room ID(s)")
        parent = self.chambres[rid]
        if parent["subroom"]:
            raise Refus(-9, "Virtual room's father cannot be a virtual room!")
        self._verifier_chambre(
            shortname=shortname,
            beds=beds,
            children=children,
            defprice=defprice,
            defboard=defboard,
            boards=boards,
            rtype=parent["rtype"],
            min_price=min_price,
            max_price=max_price,
        )
        identifiant = max(self.chambres, default=1000) + 1
        self.chambres[identifiant] = {
            "id": identifiant,
            "name": name,
            "shortname": shortname,
            "occupancy": int(beds),
            "men": int(beds) - int(children),
            "children": int(children),
            "subroom": rid,
            "anchorate": 0,
            "price": float(defprice),
            "availability": parent["availability"],
            "board": defboard,
            "boards": copy.deepcopy(boards or {}),
            "woodoo": int(bool(woodoo)),
            "dec_avail": int(dec_avail),
            "min_price": float(min_price),
            "max_price": float(max_price),
            "rtype": parent["rtype"],
            "rtype_name": parent["rtype_name"],
            "names": copy.deepcopy(names or {}),
            "descriptions": copy.deepcopy(descriptions or {}),
        }
        return identifiant

    def _api_mod_room(
        self,
        rid: int,
        name: str,
        beds: int,
        defprice: float,
        avail: int,
        shortname: str,
        defboard: str,
        names: dict | None = None,
        descriptions: dict | None = None,
        boards: dict | None = None,
        min_price: float = 0,
        max_price: float = 0,
        rtype: int = 1,
        woodoo_only: int = 0,
    ) -> int:
        if rid not in self.chambres or self.chambres[rid]["subroom"]:
            raise Refus(-9, "Invalid room ID(s)")
        existante = self.chambres[rid]
        self._verifier_chambre(
            shortname=shortname,
            beds=beds,
            children=0,
            defprice=defprice,
            defboard=defboard,
            boards=boards,
            rtype=rtype,
            min_price=min_price,
            max_price=max_price,
            ignorer=rid,
        )
        self.chambres[rid] = {
            "id": rid,
            "name": name,
            "shortname": shortname,
            "occupancy": int(beds),
            "men": int(beds),
            "children": 0,
            "subroom": existante["subroom"],
            "anchorate": existante["anchorate"],
            "price": float(defprice),
            "availability": int(avail),
            "board": defboard,
            "boards": copy.deepcopy(boards or {}),
            "woodoo": int(bool(woodoo_only)),
            "dec_avail": 0,
            "min_price": float(min_price),
            "max_price": float(max_price),
            "rtype": rtype,
            "rtype_name": _NATURES[rtype],
            "names": copy.deepcopy(names or {}),
            "descriptions": copy.deepcopy(descriptions or {}),
        }
        return rid

    def _api_mod_virtual_room(
        self,
        rid: int,
        name: str,
        beds: int,
        children: int,
        defprice: float,
        short: str,
        defboard: str,
        names: dict | None = None,
        descriptions: dict | None = None,
        boards: dict | None = None,
        dec_avail: int = 0,
        min_price: float = 0,
        max_price: float = 0,
        woodoo_only: int = 0,
    ) -> int:
        if rid not in self.chambres or not self.chambres[rid]["subroom"]:
            raise Refus(-9, "Invalid room ID(s)")
        existante = self.chambres[rid]
        self._verifier_chambre(
            shortname=short,
            beds=beds,
            children=children,
            defprice=defprice,
            defboard=defboard,
            boards=boards,
            rtype=existante["rtype"],
            min_price=min_price,
            max_price=max_price,
            ignorer=rid,
        )
        self.chambres[rid] = {
            "id": rid,
            "name": name,
            "shortname": short,
            "occupancy": int(beds),
            "men": int(beds) - int(children),
            "children": int(children),
            "subroom": existante["subroom"],
            "anchorate": existante["anchorate"],
            "price": float(defprice),
            "availability": existante["availability"],
            "board": defboard,
            "boards": copy.deepcopy(boards or {}),
            "woodoo": int(bool(woodoo_only)),
            "dec_avail": int(dec_avail),
            "min_price": float(min_price),
            "max_price": float(max_price),
            "rtype": existante["rtype"],
            "rtype_name": existante["rtype_name"],
            "names": copy.deepcopy(names or {}),
            "descriptions": copy.deepcopy(descriptions or {}),
        }
        return rid

    def _api_del_room(self, rid: int) -> int:
        if rid not in self.chambres:
            raise Refus(-9, "Invalid room ID(s)")
        if any(c["subroom"] == rid or c["anchorate"] == rid for c in self.chambres.values()):
            raise Refus(-12, "Room Not Deleted: Special Offer Mapped Channels Anchorate or Packages are Involved")
        del self.chambres[rid]
        self.ancrages.pop(rid, None)
        self.prix = {cle: valeur for cle, valeur in self.prix.items() if cle[1] != rid}
        self.restrictions = {cle: valeur for cle, valeur in self.restrictions.items() if cle[1] != rid}
        return 0

    def _api_fetch_opportunities(self, *_args) -> list[dict]:
        return copy.deepcopy(self.supplements)

    def _api_corporate_fetch_accounts(self, acode: str | None = None) -> dict:
        if not self.comptes:
            raise Refus(-100, "Invalid Input")
        if acode is not None:
            if acode not in self.comptes:
                raise Refus(-100, "Invalid Input")
            return {acode: copy.deepcopy(self.comptes[acode])}
        return copy.deepcopy(self.comptes)

    def _api_corporate_new_account_and_property(self, lodg: dict, woodoo_only: int, account: dict) -> dict:
        if type(woodoo_only) is not int or woodoo_only != 0:
            raise Refus(-13, "woodoo_only must be 0")
        if not isinstance(lodg, dict) or not isinstance(account, dict):
            raise Refus(-13, "Wrong call: pass right arguments please")
        inconnus_lodg = set(lodg) - _CLES_LODG_AUTORISEES
        if inconnus_lodg:
            raise Refus(-13, f"Unknown lodg fields: {', '.join(sorted(inconnus_lodg))}")
        manquants_lodg = _CLES_LODG_REQUISES - set(lodg)
        if manquants_lodg:
            raise Refus(-13, f"Missing lodg fields: {', '.join(sorted(manquants_lodg))}")
        for cle, valeur in lodg.items():
            if not isinstance(valeur, str) or not valeur.strip():
                raise Refus(-13, f"Invalid lodg field: {cle}")
        inconnus_account = set(account) - _CLES_ACCOUNT_REQUISES
        if inconnus_account:
            raise Refus(-13, f"Unknown account fields: {', '.join(sorted(inconnus_account))}")
        manquants_account = _CLES_ACCOUNT_REQUISES - set(account)
        if manquants_account:
            raise Refus(-13, f"Missing account fields: {', '.join(sorted(manquants_account))}")
        for cle, valeur in account.items():
            if not isinstance(valeur, str) or not valeur.strip():
                raise Refus(-13, f"Invalid account field: {cle}")

        codes_existants = self._lcodes_administrateur() | {LCODE}
        while self._prochain_lcode in codes_existants:
            self._prochain_lcode += 1
        lcode = self._prochain_lcode
        self._prochain_lcode += 1

        acode = f"AC{self._prochain_compte:04d}"
        while acode in self.comptes:
            self._prochain_compte += 1
            acode = f"AC{self._prochain_compte:04d}"
        self._prochain_compte += 1

        password = f"SecretWuBook!{acode}-{lcode}"
        self.comptes[acode] = {
            "email": account["email"],
            "properties": [{"lcode": lcode, "name": lodg["name"]}],
        }
        return {"lcode": lcode, "acode": acode, "password": password}

    def _api_get_pricing_plans(self) -> list[dict]:
        return list(self.plans.values())

    def _api_add_pricing_plan(self, name: str) -> int:
        return self._nouveau_plan({"name": name, "daily": 1})

    def _api_add_vplan(self, name: str, pid: int, dtype: int, value: float) -> int:
        self._plan(pid)
        if dtype not in (-2, -1, 1, 2) or value < 0:
            raise Refus(-13, "Wrong call: pass right arguments please")
        return self._nouveau_plan({"name": name, "daily": 0, "vpid": pid, "variation": value, "variation_type": dtype})

    def _api_update_plan_name(self, pid: int, name: str) -> str:
        self._plan(pid)["name"] = name
        return "Ok"

    def _api_mod_vplans(self, plans: list[dict]) -> str:
        for demande in plans:
            plan = self._plan(demande["pid"])
            plan["variation"], plan["variation_type"] = demande["variation"], demande["variation_type"]
        return "Ok"

    def _api_del_plan(self, pid: int) -> str:
        self._plan(pid)
        if pid == PARITE or any(plan.get("vpid") == pid for plan in self.plans.values()):
            raise Refus(-15, "This plan is actually in use")
        del self.plans[pid]
        return "Ok"

    def _api_fetch_plan_prices(self, pid: int, dfrom: str, dto: str, rooms: list[int] | None = None) -> dict:
        self._plan_journalier(pid)
        debut, fin = self._jour(dfrom), self._jour(dto)
        jours = [debut + timedelta(days=ecart) for ecart in range((fin - debut).days + 1)]
        return {
            str(chambre): [self.prix_du(pid, chambre, jour) for jour in jours] for chambre in rooms or self.chambres
        }

    def _api_update_plan_prices(self, pid: int, dfrom: str, prices: dict[str, list[float]]) -> str:
        self._plan_journalier(pid)
        debut = self._jour(dfrom)
        if debut < self.aujourd_hui:
            raise Refus(-19, "Invalid date: past date")
        for chambre, valeurs in prices.items():
            if int(chambre) not in self.chambres:
                raise Refus(-9, "Invalid room ID(s)")
            if any(valeur <= 0.01 for valeur in valeurs):
                raise Refus(-13, "Prices must be greater than 0.01")
            for ecart, valeur in enumerate(valeurs):
                if int(chambre) not in self.ancrages:
                    self.prix[pid, int(chambre), debut + timedelta(days=ecart)] = float(valeur)
        return "Ok"

    # Restrictions

    def _api_rplan_rplans(self) -> list[dict]:
        return [copy.deepcopy(plan) for plan in self.plans_restrictions.values()]

    def _api_rplan_add_rplan(self, name: str, compact: int) -> int:
        identifiant = max(self.plans_restrictions, default=20) + 1
        plan: dict = {"id": identifiant, "name": name}
        if compact:
            plan["rules"] = {cle: 0 for cle in _RESTRICTION_VIDE if cle != "max_stay_arrival"}
        self.plans_restrictions[identifiant] = plan
        return identifiant

    def _api_rplan_rename_rplan(self, rpid: int, name: str) -> str:
        # Le vrai serveur renvoie « Ok » même si le plan n'existe pas.
        if rpid in self.plans_restrictions:
            self.plans_restrictions[rpid]["name"] = name
        return "Ok"

    def _api_rplan_del_rplan(self, rpid: int) -> str:
        if rpid not in self.plans_restrictions:
            raise Refus(-100, "Invalid rplan id")
        del self.plans_restrictions[rpid]
        self.restrictions = {cle: valeur for cle, valeur in self.restrictions.items() if cle[0] != rpid}
        return "Ok"

    def _api_rplan_update_rplan_rules(self, rpid: int, rules: dict) -> str:
        if rpid not in self.plans_restrictions or "rules" not in self.plans_restrictions[rpid]:
            raise Refus(-100, "Invalid rplan id")
        regles = self.plans_restrictions[rpid]["rules"]
        # Le vrai serveur accepte `max_stay_arrival` sans erreur puis l'oublie.
        for cle in ("min_stay", "min_stay_arrival", "max_stay", "closed", "closed_arrival", "closed_departure"):
            if cle in rules:
                regles[cle] = int(rules[cle])
        regles.pop("max_stay_arrival", None)
        return "Ok"

    def _api_rplan_get_rplan_values(self, dfrom: str, dto: str, rpids: list[int] | None = None) -> dict:
        debut, fin = self._jour(dfrom), self._jour(dto)
        jours = [debut + timedelta(days=ecart) for ecart in range((fin - debut).days + 1)]
        demandes = list(self.plans_restrictions) if rpids is None else rpids
        cibles = [
            rpid
            for rpid in demandes
            if rpid in self.plans_restrictions and "rules" not in self.plans_restrictions[rpid]
        ]
        return {
            str(rpid): {
                str(chambre): [
                    {
                        **self.restriction_du(rpid, chambre, jour),
                        "id_rplan": rpid,
                        "id_room": chambre,
                        "date": jour.strftime("%d/%m/%Y"),
                        "day": jour.strftime("%Y-%m-%d"),
                    }
                    for jour in jours
                ]
                for chambre in self.chambres
            }
            for rpid in cibles
        }

    def _api_fetch_rooms_values(self, dfrom: str, dto: str, rooms: list[int] | None = None) -> dict:
        debut, fin = self._jour(dfrom), self._jour(dto)
        jours = [debut + timedelta(days=ecart) for ecart in range((fin - debut).days + 1)]
        cibles = list(self.chambres) if not rooms else rooms
        resultat: dict[str, list[dict]] = {}
        for chambre in cibles:
            if chambre not in self.chambres:
                raise Refus(-9, "Invalid room ID(s)")
            est_virtuelle = bool(self.chambres[chambre]["subroom"])
            valeurs_jours: list[dict] = []
            for jour in jours:
                brut = self.restriction_du(STANDARD, chambre, jour)
                entree: dict = {
                    **brut,
                    # Le vrai serveur renvoie `closed_departure` en texte ("0" / "1").
                    "closed_departure": str(brut["closed_departure"]),
                    "price": self.prix_du(PARITE, chambre, jour),
                    "booked": 0,
                    "no_ota": 0,
                }
                if not est_virtuelle:
                    entree["avail"] = self.chambres[chambre]["availability"]
                valeurs_jours.append(entree)
            resultat[str(chambre)] = valeurs_jours
        return resultat

    def _api_rplan_update_rplan_values(self, rpid: int, dfrom: str, values: dict[str, list[dict]]) -> str:
        if rpid != STANDARD and (rpid not in self.plans_restrictions or "rules" in self.plans_restrictions[rpid]):
            raise Refus(-100, "Invalid rplan id or not daily rplan")
        debut = self._jour(dfrom)
        longueurs = {len(jours) for jours in values.values()}
        if len(longueurs) > 1:
            raise Refus(-100, "Please, send homegenous data for all rooms")
        for chambre in values:
            if int(chambre) not in self.chambres:
                raise Refus(-9, "Invalid room ID(s)")
        for chambre, jours in values.items():
            cid = int(chambre)
            for ecart, champs in enumerate(jours):
                if not champs:
                    continue
                jour = debut + timedelta(days=ecart)
                if jour < self.aujourd_hui:
                    continue
                existant = self.restriction_du(rpid, cid, jour)
                for cle, valeur in champs.items():
                    if cle in _RESTRICTION_VIDE:
                        existant[cle] = int(valeur)
                self.restrictions[rpid, cid, jour] = existant
        return "Ok"


class _Requetes(SimpleXMLRPCRequestHandler):
    rpc_paths = ("/xrws/",)


@contextmanager
def servir(faux: FauxWubook) -> Iterator[str]:
    """Démarre le faux serveur et donne son adresse, avec le même chemin que l'adresse officielle."""
    with SimpleXMLRPCServer(("127.0.0.1", 0), requestHandler=_Requetes, logRequests=False) as serveur:
        serveur.register_instance(faux)
        fil = threading.Thread(target=serveur.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        fil.start()
        try:
            yield f"http://127.0.0.1:{serveur.server_address[1]}/xrws/"
        finally:
            serveur.shutdown()
            fil.join()
