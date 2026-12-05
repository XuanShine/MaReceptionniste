import json
import os
import re
from contextlib import closing
from dataclasses import dataclass
from functools import lru_cache
from http.client import HTTPException, HTTPSConnection
from time import monotonic
from urllib.parse import quote


class PaiementBookingIndisponible(ValueError):
    """Les détails du paiement Booking.com n'ont pas pu être lus."""


@dataclass(frozen=True, slots=True)
class PaiementBooking:
    paye_centimes: int | None
    a_encaisser_centimes: int | None


def _requete_json(
    hote: str, chemin: str, *, donnees: dict[str, str] | None = None, jeton: str | None = None
) -> dict:
    entetes = {"Accept": "application/json"}
    if donnees is not None:
        entetes["Content-Type"] = "application/json"
    if jeton is not None:
        entetes["Authorization"] = f"Bearer {jeton}"
        entetes["accept-version"] = "1.2"
    try:
        with closing(HTTPSConnection(hote, timeout=5)) as connexion:
            corps = json.dumps(donnees) if donnees is not None else None
            connexion.request("POST" if donnees is not None else "GET", chemin, corps, headers=entetes)
            reponse = connexion.getresponse()
            if reponse.status != 200:
                raise PaiementBookingIndisponible(
                    f"Détails du paiement Booking.com indisponibles (HTTP {reponse.status})."
                )
            contenu = json.loads(reponse.read())
    except (OSError, HTTPException, UnicodeError, json.JSONDecodeError):
        raise PaiementBookingIndisponible("Impossible de lire les détails du paiement Booking.com.") from None
    if not isinstance(contenu, dict):
        raise PaiementBookingIndisponible("Réponse de paiement Booking.com invalide.")
    return contenu


@lru_cache(maxsize=1)
def _jeton(client_id: str, secret: str, fenetre: int) -> str:
    reponse = _requete_json(
        "connectivity-authentication.booking.com",
        "/token-based-authentication/exchange",
        donnees={"client_id": client_id, "client_secret": secret},
    )
    jeton = reponse.get("jwt")
    if not isinstance(jeton, str) or re.fullmatch(r"[A-Za-z0-9._-]+", jeton) is None:
        raise PaiementBookingIndisponible("L'authentification Booking.com n'a pas fourni de jeton valide.")
    return jeton


def _centimes(montant: object) -> int | None:
    if not isinstance(montant, dict) or montant.get("currency") != "EUR":
        return None
    valeur, decimales = str(montant.get("value")), str(montant.get("decimals"))
    if re.fullmatch(r"-?[0-9]{1,16}", valeur) is None or re.fullmatch(r"[0-9]", decimales) is None:
        return None
    centimes, reste = divmod(int(valeur) * 100, 10 ** int(decimales))
    return centimes if reste == 0 else None


def lire_paiement_booking(reservation_id: str) -> PaiementBooking:
    client_id = os.environ.get("BOOKING_CONNECTIVITY_CLIENT_ID", "").strip()
    secret = os.environ.get("BOOKING_CONNECTIVITY_CLIENT_SECRET", "").strip()
    if not client_id or not secret:
        raise PaiementBookingIndisponible("L’accès à l’API de paiement Booking.com n’est pas configuré.")
    if not reservation_id:
        raise PaiementBookingIndisponible("La référence Booking.com est manquante.")

    # Booking.com délivre des jetons valables une heure. Renouveler au plus tard après 50 minutes.
    jeton = _jeton(client_id, secret, int(monotonic() // 3000))
    reponse = _requete_json(
        "payments-api.booking.com",
        f"/connectivity-payments/reservations/{quote(reservation_id, safe='')}",
        jeton=jeton,
    )
    details = reponse.get("data")
    if reponse.get("errors") or not isinstance(details, dict) or details.get("reservation_id") != reservation_id:
        raise PaiementBookingIndisponible("Détails du paiement Booking.com introuvables pour cette réservation.")
    prix = details.get("total_price_of_reservation")
    if not isinstance(prix, dict):
        raise PaiementBookingIndisponible("Les montants du paiement Booking.com sont indisponibles.")
    return PaiementBooking(
        paye_centimes=_centimes(prix.get("total_amount_paid")),
        a_encaisser_centimes=_centimes(prix.get("total_amount_to_collect_at_property")),
    )
