"""Faux serveur WuBook : les appels XML-RPC documentés, en mémoire, sur un vrai port HTTP local.

Il applique les règles de la documentation officielle (dates jj/mm/aaaa, clés texte, dates passées refusées, prix d'une
chambre ancrée calculé par le serveur…) pour que les tests passent par le même format que la production.
"""

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from xmlrpc.server import SimpleXMLRPCRequestHandler, SimpleXMLRPCServer

JETON = "jeton-de-test"
LCODE = 123456

DOUBLE_CLASSIQUE, DOUBLE_BALCON, SINGLE_CLASSIQUE, SINGLE_BALCON = 1001, 1002, 1003, 1004
PARITE, NON_REMBOURSABLE, AGENCES = 0, 11, 12


class Refus(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


def _chambre(identifiant: int, nom: str, prix: float, *, subroom: int = 0, anchorate: int = 0) -> dict:
    return {
        "id": identifiant,
        "name": nom,
        "shortname": nom[:4],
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
        "dec_avail": 1,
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
            DOUBLE_CLASSIQUE: _chambre(DOUBLE_CLASSIQUE, "Double Classique", 85.0),
            DOUBLE_BALCON: _chambre(DOUBLE_BALCON, "Double Balcon", 100.0),
            SINGLE_CLASSIQUE: _chambre(SINGLE_CLASSIQUE, "Single Classique", 77.0, subroom=DOUBLE_CLASSIQUE),
            SINGLE_BALCON: _chambre(SINGLE_BALCON, "Single Balcon", 92.0, subroom=DOUBLE_BALCON),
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

    def methodes_appelees(self) -> list[str]:
        return [appel[0] for appel in self.appels]

    # Point d'entrée XML-RPC

    def _dispatch(self, methode: str, arguments: tuple):
        jeton, lcode, *reste = arguments
        self.appels.append((methode, *reste))
        if jeton != JETON or lcode != LCODE:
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

    def _api_fetch_rooms(self, ancillary: int = 0) -> list[dict]:
        return list(self.chambres.values())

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
