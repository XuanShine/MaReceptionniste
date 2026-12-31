"""Faux serveur HTTP Stancer v2 en mémoire pour la suite de tests (aucun appel réseau)."""

from __future__ import annotations

import base64
import json
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx


@dataclass
class _CarteMem:
    id: str
    compte: str
    last4: str = "4242"
    exp_month: int = 12
    exp_year: int = 2030
    comportement: str = "ok"  # "ok", "refus", "en_attente", "refus_puis_en_attente", "supprimee", "illisible"
    code_reponse: str = "51"


@dataclass
class _PaiementMem:
    id: str
    statut: str
    code_reponse: str | None = None


@dataclass
class _RemboursementMem:
    id: str
    montant: int
    statut: str = "payment_canceled"


@dataclass
class _IntentMem:
    id: str
    compte: str
    montant: int
    client_id: str
    unique_id: str
    description: str
    statut: str
    url: str | None = None
    carte_id: str | None = None
    paiement_id: str | None = None
    paiements: list[_PaiementMem] = field(default_factory=list)
    remboursements: list[_RemboursementMem] = field(default_factory=list)
    verrouille_annulation: bool = False


@dataclass
class _Panne:
    moment: str  # "avant" | "apres"
    methode: str | None  # ex. "POST", "GET", "DELETE" ou None pour tout
    chemin_contient: str  # ex. "/payment_intents/", "/refund", ""
    effet: str  # "timeout", "500", "401", "403", "409_refus"
    sans_carte_uniquement: bool = False


class FauxStancer:
    """Serveur Stancer v2 en mémoire branché via httpx.MockTransport."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._seq = 0
        self._cles: dict[str, tuple[str, str]] = {}  # cle -> (mode_api "test"|"live", compte)
        self._clients: dict[str, tuple[str, str, str]] = {}  # cust_id -> (compte, nom, email)
        self._cartes: dict[str, _CarteMem] = {}
        self._intents: dict[str, _IntentMem] = {}
        self._unique_ids: dict[tuple[str, str], str] = {}  # (compte, unique_id) -> intent_id
        self._pannes: list[_Panne] = []
        self._hooks_annulation: dict[str, Callable[[], None]] = {}
        self.statut_remboursement_defaut: str = "payment_canceled"

        self.nb_debits: int = 0
        self.nb_remboursements: int = 0
        self.nb_pages_creees: int = 0
        self.requetes: list[tuple[str, str]] = []

    def _prochain_id(self, prefixe: str) -> str:
        self._seq += 1
        return f"{prefixe}_{self._seq:024d}"

    def enregistrer_cle(self, cle: str, *, mode: str = "test", compte: str = "acct_test_1") -> None:
        with self._lock:
            self._cles[cle] = (mode, compte)

    def revoquer_cle(self, cle: str) -> None:
        with self._lock:
            self._cles.pop(cle, None)

    def definir_statut_remboursement(self, statut: str) -> None:
        with self._lock:
            self.statut_remboursement_defaut = statut

    def intent_par_unique_id(self, unique_id: str, compte: str = "acct_test_1") -> str | None:
        with self._lock:
            return self._unique_ids.get((compte, unique_id))

    def programmer_panne(
        self,
        *,
        moment: str = "avant",
        effet: str = "timeout",
        methode: str | None = None,
        chemin_contient: str = "",
        sans_carte_uniquement: bool = False,
    ) -> None:
        with self._lock:
            self._pannes.append(
                _Panne(
                    moment=moment,
                    methode=methode,
                    chemin_contient=chemin_contient,
                    effet=effet,
                    sans_carte_uniquement=sans_carte_uniquement,
                )
            )

    def programmer_hook_annulation(self, intent_id: str, callback: Callable[[], None]) -> None:
        """Exécute `callback` juste avant l'annulation d'un intent (ex. le client paie à l'instant t)."""
        with self._lock:
            self._hooks_annulation[intent_id] = callback

    def creer_carte(
        self,
        compte: str = "acct_test_1",
        *,
        last4: str = "4242",
        mois: int = 12,
        annee: int = 2030,
        comportement: str = "ok",
        code_reponse: str = "51",
    ) -> str:
        with self._lock:
            cid = self._prochain_id("card")
            self._cartes[cid] = _CarteMem(
                id=cid,
                compte=compte,
                last4=last4,
                exp_month=mois,
                exp_year=annee,
                comportement=comportement,
                code_reponse=code_reponse,
            )
            return cid

    def definir_comportement_carte(self, carte_id: str, comportement: str, *, code_reponse: str = "51") -> None:
        with self._lock:
            carte = self._cartes[carte_id]
            carte.comportement = comportement
            carte.code_reponse = code_reponse

    def supprimer_carte(self, carte_id: str) -> None:
        with self._lock:
            self._cartes.pop(carte_id, None)

    def payer_page(
        self,
        intent_id: str,
        *,
        carte_id: str | None = None,
        last4: str = "4242",
        mois: int = 12,
        annee: int = 2030,
        sans_carte: bool = False,
        carte_illisible: bool = False,
    ) -> str | None:
        """Simule le paiement par le client sur la page hébergée Stancer."""
        with self._lock:
            intent = self._intents[intent_id]
            if intent.statut == "canceled":
                raise RuntimeError("Impossible de payer un intent déjà annulé.")
            cid: str | None
            if sans_carte:
                cid = None
            elif carte_id is not None:
                cid = carte_id
            else:
                cid = self._prochain_id("card")
                self._cartes[cid] = _CarteMem(
                    id=cid,
                    compte=intent.compte,
                    last4=last4,
                    exp_month=mois,
                    exp_year=annee,
                    comportement="illisible" if carte_illisible else "ok",
                )
            pid = self._prochain_id("paym")
            intent.statut = "captured"
            intent.carte_id = cid
            intent.paiement_id = pid
            intent.paiements.append(_PaiementMem(id=pid, statut="captured", code_reponse="00"))
            return cid

    def marquer_intent_non_annulable(self, intent_id: str, statut: str = "require_authentication") -> None:
        with self._lock:
            intent = self._intents[intent_id]
            intent.statut = statut
            intent.verrouille_annulation = True

    def annuler_page_client(self, intent_id: str) -> None:
        with self._lock:
            self._intents[intent_id].statut = "canceled"

    def definir_paiements_intent(
        self,
        intent_id: str,
        paiements: list[tuple[str, str | None]],
        *,
        statut_intent: str | None = None,
    ) -> None:
        with self._lock:
            intent = self._intents[intent_id]
            if statut_intent is not None:
                intent.statut = statut_intent
            intent.paiements = [
                _PaiementMem(id=self._prochain_id("paym"), statut=st, code_reponse=code)
                for st, code in paiements
            ]

    def intent_statut(self, intent_id: str) -> str:
        with self._lock:
            return self._intents[intent_id].statut

    def _consommer_panne(
        self, moment: str, methode: str, chemin: str, corps: dict[str, Any]
    ) -> _Panne | None:
        for idx, panne in enumerate(self._pannes):
            if panne.moment != moment:
                continue
            if panne.methode is not None and panne.methode != methode:
                continue
            if panne.chemin_contient and panne.chemin_contient not in chemin:
                continue
            if panne.sans_carte_uniquement and corps.get("card"):
                continue
            return self._pannes.pop(idx)
        return None

    def _appliquer_panne(self, panne: _Panne, requete: httpx.Request) -> httpx.Response:
        if panne.effet == "timeout":
            raise httpx.ReadTimeout("Délai dépassé simulé", request=requete)
        if panne.effet == "500":
            return httpx.Response(500, json={"error": "Internal server error"})
        if panne.effet == "401":
            return httpx.Response(401, json={"error": "Invalid token"})
        if panne.effet == "403":
            return httpx.Response(403, json={"error": "Forbidden"})
        if panne.effet == "409_refus":
            return httpx.Response(409, json={"error": "Refund refused"})
        return httpx.Response(500, json={"error": panne.effet})

    @staticmethod
    def _intent_json(intent: _IntentMem) -> dict[str, Any]:
        return {
            "id": intent.id,
            "status": intent.statut,
            "amount": intent.montant,
            "url": intent.url,
            "card": intent.carte_id,
            "payment": intent.paiement_id,
            "unique_id": intent.unique_id,
        }

    def _authentifier(self, requete: httpx.Request) -> tuple[str, str] | None:
        entete = requete.headers.get("Authorization", "")
        if not entete.startswith("Basic "):
            return None
        brut = base64.b64decode(entete.removeprefix("Basic ")).decode("utf-8")
        cle, _ = brut.split(":", 1)
        return self._cles.get(cle)

    def _traiter(self, requete: httpx.Request) -> httpx.Response:
        methode = requete.method
        chemin = requete.url.path
        corps = json.loads(requete.content.decode("utf-8")) if requete.content else {}

        # Exécuter le hook d'annulation hors verrou pour permettre au callback d'appeler payer_page().
        hook: Callable[[], None] | None = None
        if methode == "DELETE" and chemin.startswith("/v2/payment_intents/"):
            intent_id = chemin.removeprefix("/v2/payment_intents/").strip("/")
            with self._lock:
                hook = self._hooks_annulation.pop(intent_id, None)
        if hook is not None:
            hook()

        with self._lock:
            self.requetes.append((methode, chemin))

            panne_avant = self._consommer_panne("avant", methode, chemin, corps)
            if panne_avant is not None:
                return self._appliquer_panne(panne_avant, requete)

            identite = self._authentifier(requete)
            if identite is None:
                return httpx.Response(401, json={"error": "Invalid token"})
            mode_api, compte = identite

            reponse = self._router(methode, chemin, corps, mode_api, compte)

            panne_apres = self._consommer_panne("apres", methode, chemin, corps)
            if panne_apres is not None:
                return self._appliquer_panne(panne_apres, requete)
            return reponse

    def _router(
        self,
        methode: str,
        chemin: str,
        corps: dict[str, Any],
        mode_api: str,
        compte: str,
    ) -> httpx.Response:
        if methode == "GET" and chemin == "/v2/ping":
            return httpx.Response(200, json={"mode": mode_api, "account": compte})

        if methode == "POST" and chemin == "/v2/customers/":
            cust_id = self._prochain_id("cust")
            self._clients[cust_id] = (compte, str(corps.get("name") or ""), str(corps.get("email") or ""))
            return httpx.Response(200, json={"id": cust_id})

        if methode == "POST" and chemin == "/v2/payment_intents/":
            return self._creer_intent(corps, compte)

        if chemin.startswith("/v2/payment_intents/"):
            reste = chemin.removeprefix("/v2/payment_intents/")
            morceaux = reste.split("/")
            intent_id = morceaux[0]
            intent = self._intents.get(intent_id)
            if intent is None or intent.compte != compte:
                return httpx.Response(404, json={"error": f"Payment intent {intent_id} not found"})

            if len(morceaux) == 1:
                if methode == "GET":
                    return httpx.Response(200, json=self._intent_json(intent))
                if methode == "DELETE":
                    if intent.statut == "captured" or intent.verrouille_annulation:
                        return httpx.Response(409, json={"error": f"{intent_id} is no more editable"})
                    intent.statut = "canceled"
                    return httpx.Response(200, json=self._intent_json(intent))

            if len(morceaux) == 2 and morceaux[1] == "payments" and methode == "GET":
                return httpx.Response(
                    200,
                    json={
                        "payments": [
                            {"id": p.id, "status": p.statut, "response": p.code_reponse} for p in intent.paiements
                        ]
                    },
                )

            if len(morceaux) == 2 and morceaux[1] == "refund" and methode == "POST":
                if intent.statut != "captured":
                    return httpx.Response(409, json={"error": "Payment was not honored"})
                if any(r.statut not in ("failed", "not_honored") for r in intent.remboursements):
                    return httpx.Response(409, json={"error": "Payment already refunded"})
                montant = int(corps["amount"])
                remb = _RemboursementMem(
                    id=self._prochain_id("refd"),
                    montant=montant,
                    statut=self.statut_remboursement_defaut,
                )
                intent.remboursements.append(remb)
                self.nb_remboursements += 1
                return httpx.Response(200, json={"id": remb.id, "amount": remb.montant, "status": remb.statut})

            if len(morceaux) == 2 and morceaux[1] == "refunds" and methode == "GET":
                return httpx.Response(
                    200,
                    json={
                        "refunds": [
                            {"id": r.id, "amount": r.montant, "status": r.statut} for r in intent.remboursements
                        ]
                    },
                )

        if methode == "GET" and chemin.startswith("/v2/cards/"):
            carte_id = chemin.removeprefix("/v2/cards/").strip("/")
            carte = self._cartes.get(carte_id)
            if carte is None or carte.compte != compte or carte.comportement == "illisible":
                return httpx.Response(404, json={"error": f"Card `{carte_id}` not found"})
            return httpx.Response(
                200,
                json={
                    "id": carte.id,
                    "last4": carte.last4,
                    "exp_month": carte.exp_month,
                    "exp_year": carte.exp_year,
                },
            )

        return httpx.Response(404, json={"error": f"Route inconnue : {methode} {chemin}"})

    def _creer_intent(self, corps: dict[str, Any], compte: str) -> httpx.Response:
        unique_id = str(corps.get("unique_id") or "")
        existant_id = self._unique_ids.get((compte, unique_id))
        if existant_id is not None:
            return httpx.Response(
                409,
                json={
                    "error": {
                        "message": {
                            "error": "Payment intent already exists, duplicate unique_id",
                            "unique_id": unique_id,
                            "id": existant_id,
                        }
                    }
                },
            )

        client_id = str(corps.get("customer") or "")
        client_info = self._clients.get(client_id)
        if client_info is None or client_info[0] != compte:
            return httpx.Response(404, json={"error": f"Customer {client_id} not found"})

        montant = int(corps["amount"])
        description = str(corps.get("description") or "")
        carte_id = corps.get("card")

        # Page hébergée (sans carte fournie)
        if not carte_id:
            intent_id = self._prochain_id("pi")
            intent = _IntentMem(
                id=intent_id,
                compte=compte,
                montant=montant,
                client_id=client_id,
                unique_id=unique_id,
                description=description,
                statut="require_payment_method",
                url=f"https://payment.stancer.com/{intent_id}",
            )
            self._intents[intent_id] = intent
            self._unique_ids[(compte, unique_id)] = intent_id
            self.nb_pages_creees += 1
            return httpx.Response(200, json=self._intent_json(intent))

        # Débit direct par carte
        carte = self._cartes.get(str(carte_id))
        if carte is None or carte.compte != compte or carte.comportement == "supprimee":
            return httpx.Response(404, json={"error": f"Card {carte_id} not found"})

        intent_id = self._prochain_id("pi")
        self.nb_debits += 1

        if carte.comportement == "ok":
            pid = self._prochain_id("paym")
            intent = _IntentMem(
                id=intent_id,
                compte=compte,
                montant=montant,
                client_id=client_id,
                unique_id=unique_id,
                description=description,
                statut="captured",
                url=None,
                carte_id=carte.id,
                paiement_id=pid,
                paiements=[_PaiementMem(id=pid, statut="captured", code_reponse="00")],
            )
        elif carte.comportement == "refus":
            pid = self._prochain_id("paym")
            intent = _IntentMem(
                id=intent_id,
                compte=compte,
                montant=montant,
                client_id=client_id,
                unique_id=unique_id,
                description=description,
                statut="require_authentication",
                url=f"https://payment.stancer.com/{intent_id}",
                carte_id=carte.id,
                paiement_id=None,
                paiements=[_PaiementMem(id=pid, statut="refused", code_reponse=carte.code_reponse)],
            )
        elif carte.comportement == "en_attente":
            pid = self._prochain_id("paym")
            intent = _IntentMem(
                id=intent_id,
                compte=compte,
                montant=montant,
                client_id=client_id,
                unique_id=unique_id,
                description=description,
                statut="processing",
                url=f"https://payment.stancer.com/{intent_id}",
                carte_id=carte.id,
                paiement_id=None,
                paiements=[_PaiementMem(id=pid, statut="to_capture", code_reponse="00")],
            )
        elif carte.comportement == "refus_puis_en_attente":
            p1 = self._prochain_id("paym")
            p2 = self._prochain_id("paym")
            intent = _IntentMem(
                id=intent_id,
                compte=compte,
                montant=montant,
                client_id=client_id,
                unique_id=unique_id,
                description=description,
                statut="processing",
                url=f"https://payment.stancer.com/{intent_id}",
                carte_id=carte.id,
                paiement_id=None,
                paiements=[
                    _PaiementMem(id=p1, statut="refused", code_reponse="51"),
                    _PaiementMem(id=p2, statut="to_capture", code_reponse="00"),
                ],
            )
        else:
            return httpx.Response(400, json={"error": f"Comportement inconnu : {carte.comportement}"})

        self._intents[intent_id] = intent
        self._unique_ids[(compte, unique_id)] = intent_id
        return httpx.Response(200, json=self._intent_json(intent))

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._traiter)
