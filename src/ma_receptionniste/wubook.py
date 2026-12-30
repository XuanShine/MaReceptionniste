from dataclasses import dataclass

from ma_receptionniste.chiffrement import ErreurChiffrement, chiffrer_secret, dechiffrer_secret
from ma_receptionniste.db import get_session_globale
from ma_receptionniste.models import Hotel
from ma_receptionniste.tenant import exiger_hotel_id
from ma_receptionniste.wired import ClientWired, ErreurWired


class ImportWubookImpossible(ValueError):
    """L'échange avec WuBook a échoué ; le catalogue local reste inchangé."""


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
    try:
        with ClientWired(token, lcode) as client:
            plans = client.get_pricing_plans()
    except (ErreurWired, ValueError) as erreur:
        raise ImportWubookImpossible("Impossible de récupérer les plans tarifaires WuBook.") from erreur

    par_id: dict[int, str] = {0: "Parité WuBook (défaut)"}
    for plan in plans:
        nom = plan.nom.strip() or (f"Plan #{plan.id}" if plan.id != 0 else "Parité WuBook (défaut)")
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
        with ClientWired(token, lcode) as client:
            supplements = client.fetch_opportunities()
    except ErreurWired as erreur:
        if erreur.code is None and "illisible" in str(erreur):
            raise ImportWubookImpossible("La liste des suppléments reçue de WuBook est invalide.") from erreur
        raise ImportWubookImpossible("Impossible de récupérer les suppléments WuBook.") from erreur

    return sorted(supplements, key=lambda ligne: (ligne[1].casefold(), ligne[0]))
