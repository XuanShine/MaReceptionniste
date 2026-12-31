"""Client HTTP pur pour l'API Stancer v2 (abonnements plateforme)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

import httpx

from ma_receptionniste import chiffrement
from ma_receptionniste.models import ModeEnvironnementPaiement

URL_API_STANCER = "https://api.stancer.com/v2"
_TIMEOUT_SECONDES = 20.0
_LONGUEUR_MAX_ERREUR = 500
_MOTIF_ID_STANCER = re.compile(r"^(pi|card|cust)_[A-Za-z0-9]{24}$")


class ErreurStancer(RuntimeError):
    """Erreur renvoyée ou détectée lors d'un échange avec Stancer."""


class StancerInjoignable(ErreurStancer):
    """Résultat incertain : panne réseau, délai dépassé, 5xx, 429 ou réponse illisible/incomplète."""


class CleStancerRefusee(ErreurStancer):
    """Authentification refusée par Stancer (401 ou 403)."""


class DoublonStancer(ErreurStancer):
    """Une intention de paiement existe déjà pour cet identifiant unique (409 duplicate unique_id)."""

    def __init__(self, message: str, *, intent_id: str) -> None:
        self.intent_id = intent_id
        super().__init__(message)


class RefusStancer(ErreurStancer):
    """Refus définitif de l'API Stancer (autres réponses 4xx)."""

    def __init__(self, message: str, *, code_http: int) -> None:
        self.code_http = code_http
        super().__init__(message)


@dataclass(frozen=True)
class IdentiteStancer:
    mode: ModeEnvironnementPaiement
    compte: str


@dataclass(frozen=True)
class IntentStancer:
    id: str
    statut: str
    montant_centimes: int
    url: str | None
    carte_id: str | None
    paiement_id: str | None


@dataclass(frozen=True)
class PaiementStancer:
    id: str
    statut: str
    code_reponse: str | None


@dataclass(frozen=True)
class CarteStancer:
    id: str
    derniers_chiffres: str
    mois: int
    annee: int


@dataclass(frozen=True)
class RemboursementStancer:
    id: str
    montant_centimes: int
    statut: str


def _tronquer_message(message: str) -> str:
    propre = " ".join((message or "").splitlines()).strip()
    if len(propre) <= _LONGUEUR_MAX_ERREUR:
        return propre
    return propre[: _LONGUEUR_MAX_ERREUR - 1] + "…"


def _contient_caracteres_invalides(valeur: str) -> bool:
    return any(car.isspace() or ord(car) < 32 or ord(car) == 127 for car in valeur)


def mode_de_cle(cle: str) -> ModeEnvironnementPaiement:
    if not isinstance(cle, str) or not cle:
        raise ErreurStancer("La clé secrète Stancer doit commencer par stest_ ou sprod_.")
    if _contient_caracteres_invalides(cle):
        raise ErreurStancer("La clé secrète Stancer contient des caractères invalides.")
    if cle.startswith(("ptest_", "pprod_")):
        raise ErreurStancer("Saisissez la clé secrète, pas la clé publique.")
    if cle.startswith("stest_") and len(cle) > len("stest_"):
        return ModeEnvironnementPaiement.test
    if cle.startswith("sprod_") and len(cle) > len("sprod_"):
        return ModeEnvironnementPaiement.production
    raise ErreurStancer("La clé secrète Stancer doit commencer par stest_ ou sprod_.")


def _valider_id(identifiant: str, prefixe: str) -> str:
    if (
        not isinstance(identifiant, str)
        or not _MOTIF_ID_STANCER.fullmatch(identifiant)
        or not identifiant.startswith(f"{prefixe}_")
    ):
        raise ErreurStancer(f"Identifiant Stancer invalide ({prefixe}).")
    return identifiant


def _extraire_chaine(valeur: Any) -> str | None:
    if isinstance(valeur, str):
        propre = valeur.strip()
        return propre or None
    return None


def _extraire_id(valeur: Any) -> str | None:
    if isinstance(valeur, str):
        propre = valeur.strip()
        return propre or None
    if isinstance(valeur, dict):
        return _extraire_chaine(valeur.get("id"))
    return None


def _extraire_entier(valeur: Any) -> int | None:
    if isinstance(valeur, bool) or valeur is None:
        return None
    if isinstance(valeur, int):
        return valeur
    if isinstance(valeur, str):
        propre = valeur.strip()
        if propre.isascii() and propre.isdigit():
            return int(propre)
    return None


def _extraire_message_erreur(donnees: Any, code_http: int) -> str:
    if isinstance(donnees, dict):
        err = donnees.get("error")
        if isinstance(err, str) and err.strip():
            return _tronquer_message(err)
        if isinstance(err, dict):
            msg = err.get("message")
            if isinstance(msg, str) and msg.strip():
                return _tronquer_message(msg)
            if isinstance(msg, dict):
                texte = msg.get("error") or msg.get("message")
                if isinstance(texte, str) and texte.strip():
                    return _tronquer_message(texte)
            texte = err.get("error")
            if isinstance(texte, str) and texte.strip():
                return _tronquer_message(texte)
    return f"Erreur HTTP {code_http} renvoyée par Stancer."


def _extraire_doublon_intent_id(donnees: Any) -> tuple[str, str] | None:
    if not isinstance(donnees, dict):
        return None
    err = donnees.get("error")
    if not isinstance(err, dict):
        return None
    msg = err.get("message")
    if isinstance(msg, dict):
        intent_id = _extraire_chaine(msg.get("id"))
        texte = _extraire_chaine(msg.get("error")) or "Une intention de paiement existe déjà pour cet identifiant."
        if intent_id:
            return intent_id, _tronquer_message(texte)
    return None


def _parser_intent(donnees: dict[str, Any]) -> IntentStancer:
    intent_id = _extraire_chaine(donnees.get("id"))
    statut = _extraire_chaine(donnees.get("status"))
    montant = _extraire_entier(donnees.get("amount"))
    if not intent_id or not statut or montant is None or montant < 0:
        raise StancerInjoignable("Réponse Stancer incomplète (intention de paiement).")
    return IntentStancer(
        id=intent_id,
        statut=statut,
        montant_centimes=montant,
        url=_extraire_chaine(donnees.get("url")),
        carte_id=_extraire_id(donnees.get("card")),
        paiement_id=_extraire_id(donnees.get("payment")),
    )


def _parser_remboursement(donnees: dict[str, Any]) -> RemboursementStancer:
    remboursement_id = _extraire_chaine(donnees.get("id"))
    montant = _extraire_entier(donnees.get("amount"))
    statut = _extraire_chaine(donnees.get("status"))
    if not remboursement_id or montant is None or montant < 0 or not statut:
        raise StancerInjoignable("Réponse Stancer incomplète (remboursement).")
    return RemboursementStancer(id=remboursement_id, montant_centimes=montant, statut=statut)


class ClientStancer:
    """Client synchrone autour de httpx.Client pour l'API Stancer v2."""

    def __init__(self, cle: str, *, transport: httpx.BaseTransport | None = None) -> None:
        mode = mode_de_cle(cle)
        if mode == ModeEnvironnementPaiement.production and not chiffrement.est_production():
            raise ErreurStancer("Une clé Stancer réelle n'est utilisable qu'en production.")
        self._cle = cle
        self._mode = mode
        self._http = httpx.Client(
            base_url=URL_API_STANCER,
            auth=(cle, ""),
            timeout=_TIMEOUT_SECONDES,
            follow_redirects=False,
            transport=transport,
        )

    def __repr__(self) -> str:
        return f"ClientStancer(mode={self._mode.value!r})"

    def __enter__(self) -> ClientStancer:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def close(self) -> None:
        self._http.close()

    def _nettoyer_message(self, message: str) -> str:
        if self._cle and self._cle in message:
            message = message.replace(self._cle, "***")
        return _tronquer_message(message)

    def _requete(self, methode: str, chemin: str, *, corps: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            reponse = self._http.request(methode, chemin, json=corps)
        except httpx.HTTPError as erreur:
            detail = self._nettoyer_message(f"Impossible de joindre Stancer : {erreur}")
            raise StancerInjoignable(detail) from None

        code = reponse.status_code
        if code in (401, 403):
            donnees_err = self._json_optionnel(reponse)
            message = self._nettoyer_message(_extraire_message_erreur(donnees_err, code))
            raise CleStancerRefusee(f"Clé Stancer refusée : {message}")

        if code == 429 or code >= 500 or 300 <= code < 400:
            raise StancerInjoignable(f"Stancer a répondu de manière inattendue (HTTP {code}).")

        if code >= 400:
            donnees_err = self._json_optionnel(reponse)
            if code == 409:
                doublon = _extraire_doublon_intent_id(donnees_err)
                if doublon is not None:
                    intent_id, msg = doublon
                    raise DoublonStancer(self._nettoyer_message(msg), intent_id=intent_id)
            message = self._nettoyer_message(_extraire_message_erreur(donnees_err, code))
            raise RefusStancer(message, code_http=code)

        try:
            donnees = reponse.json()
        except ValueError as erreur:
            raise StancerInjoignable("Réponse Stancer invalide (JSON illisible).") from erreur
        if not isinstance(donnees, dict):
            raise StancerInjoignable("Réponse Stancer inattendue.")
        return donnees

    @staticmethod
    def _json_optionnel(reponse: httpx.Response) -> Any:
        try:
            return reponse.json()
        except ValueError:
            return None

    def ping(self) -> IdentiteStancer:
        donnees = self._requete("GET", "/ping")
        mode_brut = _extraire_chaine(donnees.get("mode"))
        compte = _extraire_chaine(donnees.get("account"))
        if not compte:
            raise StancerInjoignable("Réponse Stancer incomplète (compte manquant).")
        if mode_brut == "test":
            mode = ModeEnvironnementPaiement.test
        elif mode_brut in ("live", "production"):
            mode = ModeEnvironnementPaiement.production
        else:
            raise StancerInjoignable("Réponse Stancer incomplète (mode inconnu).")
        return IdentiteStancer(mode=mode, compte=compte)

    def creer_client(self, nom: str, email: str) -> str:
        donnees = self._requete("POST", "/customers/", corps={"name": nom.strip(), "email": email.strip()})
        client_id = _extraire_chaine(donnees.get("id"))
        if not client_id:
            raise StancerInjoignable("Réponse Stancer incomplète (identifiant client manquant).")
        return client_id

    def creer_page_paiement(
        self,
        *,
        montant_centimes: int,
        client_id: str,
        unique_id: str,
        description: str,
        url_retour: str,
    ) -> IntentStancer:
        if isinstance(montant_centimes, bool) or montant_centimes < 0:
            raise ErreurStancer("Le montant du paiement ne peut pas être négatif.")
        _valider_id(client_id, "cust")
        donnees = self._requete(
            "POST",
            "/payment_intents/",
            corps={
                "amount": montant_centimes,
                "currency": "eur",
                "customer": client_id,
                "unique_id": unique_id,
                "description": description,
                "return_url": url_retour,
                "methods_allowed": ["card"],
                "threeds": "required",
                "capture": True,
            },
        )
        return _parser_intent(donnees)

    def debiter_carte(
        self,
        *,
        montant_centimes: int,
        client_id: str,
        carte_id: str,
        unique_id: str,
        description: str,
        url_retour: str | None = None,
    ) -> IntentStancer:
        if isinstance(montant_centimes, bool) or montant_centimes <= 0:
            raise ErreurStancer("Le montant à débiter doit être strictement positif.")
        _valider_id(client_id, "cust")
        _valider_id(carte_id, "card")
        donnees = self._requete(
            "POST",
            "/payment_intents/",
            corps={
                "amount": montant_centimes,
                "currency": "eur",
                "customer": client_id,
                "card": carte_id,
                "unique_id": unique_id,
                "description": description,
                "methods_allowed": ["card"],
                "threeds": "none",
                "capture": True,
                **({"return_url": url_retour} if url_retour else {}),
            },
        )
        return _parser_intent(donnees)

    def lire_intent(self, intent_id: str) -> IntentStancer:
        _valider_id(intent_id, "pi")
        donnees = self._requete("GET", f"/payment_intents/{intent_id}")
        return _parser_intent(donnees)

    def lire_paiements(self, intent_id: str) -> list[PaiementStancer]:
        _valider_id(intent_id, "pi")
        donnees = self._requete("GET", f"/payment_intents/{intent_id}/payments")
        bruts = donnees.get("payments")
        if not isinstance(bruts, list):
            raise StancerInjoignable("Réponse Stancer incomplète (liste des paiements manquante).")
        resultats: list[PaiementStancer] = []
        for item in bruts:
            if not isinstance(item, dict):
                raise StancerInjoignable("Réponse Stancer incomplète (paiement invalide).")
            pid = _extraire_chaine(item.get("id"))
            statut = _extraire_chaine(item.get("status"))
            if not pid or not statut:
                raise StancerInjoignable("Réponse Stancer incomplète (paiement incomplet).")
            code_brut = item.get("response")
            code_reponse = str(code_brut).strip() or None if code_brut is not None else None
            resultats.append(PaiementStancer(id=pid, statut=statut, code_reponse=code_reponse))
        return resultats

    def annuler_intent(self, intent_id: str) -> IntentStancer:
        _valider_id(intent_id, "pi")
        donnees = self._requete("DELETE", f"/payment_intents/{intent_id}")
        return _parser_intent(donnees)

    def rembourser(self, intent_id: str, montant_centimes: int) -> RemboursementStancer:
        _valider_id(intent_id, "pi")
        if isinstance(montant_centimes, bool) or montant_centimes <= 0:
            raise ErreurStancer("Le montant du remboursement doit être strictement positif.")
        donnees = self._requete("POST", f"/payment_intents/{intent_id}/refund", corps={"amount": montant_centimes})
        return _parser_remboursement(donnees)

    def lire_remboursements(self, intent_id: str) -> list[RemboursementStancer]:
        _valider_id(intent_id, "pi")
        donnees = self._requete("GET", f"/payment_intents/{intent_id}/refunds")
        bruts = donnees.get("refunds")
        if not isinstance(bruts, list):
            raise StancerInjoignable("Réponse Stancer incomplète (liste des remboursements manquante).")
        resultats: list[RemboursementStancer] = []
        for item in bruts:
            if not isinstance(item, dict):
                raise StancerInjoignable("Réponse Stancer incomplète (remboursement invalide).")
            resultats.append(_parser_remboursement(item))
        return resultats

    def lire_carte(self, carte_id: str) -> CarteStancer:
        _valider_id(carte_id, "card")
        donnees = self._requete("GET", f"/cards/{carte_id}")
        cid = _extraire_chaine(donnees.get("id"))
        last4 = _extraire_chaine(donnees.get("last4"))
        mois = _extraire_entier(donnees.get("exp_month"))
        annee = _extraire_entier(donnees.get("exp_year"))
        if not cid or not last4 or mois is None or not (1 <= mois <= 12) or annee is None or annee <= 0:
            raise StancerInjoignable("Réponse Stancer incomplète (carte invalide).")
        return CarteStancer(id=cid, derniers_chiffres=last4, mois=mois, annee=annee)
