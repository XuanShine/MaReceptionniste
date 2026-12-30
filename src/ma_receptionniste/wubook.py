from dataclasses import dataclass

import sqlalchemy as sa
from sqlmodel import select

from ma_receptionniste.chiffrement import ErreurChiffrement, chiffrer_secret, dechiffrer_secret
from ma_receptionniste.db import get_session_globale
from ma_receptionniste.models import ConfigurationWubookPlateforme, Hotel, LiaisonWubook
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
    liaison: LiaisonWubook = LiaisonWubook.aucune

    @property
    def relie(self) -> bool:
        return self.liaison != LiaisonWubook.aucune and bool(self.lcode and self.token_configure)


def liaison_wubook_hotel(hotel_id: int | None = None) -> LiaisonWubook:
    hid = exiger_hotel_id() if hotel_id is None else int(hotel_id)
    with get_session_globale() as session:
        liaison = session.exec(select(Hotel.wubook_liaison).where(Hotel.id == hid)).first()
    if liaison is None:
        return LiaisonWubook.aucune
    return LiaisonWubook(liaison)


def condition_hotel_relie() -> sa.ColumnElement[bool]:
    cle_admin_existe = sa.exists(
        select(sa.literal(1)).where(
            ConfigurationWubookPlateforme.id == 1,
            sa.func.nullif(sa.func.btrim(ConfigurationWubookPlateforme.cle_chiffree), "").is_not(None),
        )
    )
    return sa.or_(
        sa.and_(
            Hotel.wubook_liaison == LiaisonWubook.cle_api,
            Hotel.wubook_lcode.is_not(None),
            Hotel.wubook_token_chiffre.is_not(None),
        ),
        sa.and_(
            Hotel.wubook_liaison == LiaisonWubook.compte_adherent,
            Hotel.wubook_lcode.is_not(None),
            sa.func.nullif(sa.func.btrim(Hotel.wubook_lcode), "").is_not(None),
            cle_admin_existe,
        ),
    )


def cle_administrateur_wubook() -> str | None:
    with get_session_globale() as session:
        config = session.get(ConfigurationWubookPlateforme, 1)
        cle_chiffree = (config.cle_chiffree or "").strip() if config is not None else ""
    if not cle_chiffree:
        return None
    try:
        cle = dechiffrer_secret(cle_chiffree).strip()
    except ErreurChiffrement as erreur:
        raise ImportWubookImpossible("La clé du compte administrateur Channel Manager est illisible.") from erreur
    return cle or None


def identifiants_wubook_hotel(hotel_id: int | None = None) -> tuple[str, str] | None:
    hid = exiger_hotel_id() if hotel_id is None else int(hotel_id)
    with get_session_globale() as session:
        hotel = session.get(Hotel, hid)
        if hotel is None:
            return None
        liaison = LiaisonWubook(hotel.wubook_liaison)
        if liaison == LiaisonWubook.aucune:
            return None
        lcode = (hotel.wubook_lcode or "").strip()
        token_chiffre = (hotel.wubook_token_chiffre or "").strip()
    if not lcode:
        return None
    if liaison == LiaisonWubook.compte_adherent:
        cle = cle_administrateur_wubook()
        if not cle:
            return None
        return cle, lcode
    if not token_chiffre:
        return None
    try:
        token = dechiffrer_secret(token_chiffre).strip()
    except ErreurChiffrement as erreur:
        raise ImportWubookImpossible(
            "Le token Channel Manager enregistré est illisible. Saisissez-le à nouveau."
        ) from erreur
    if not token:
        return None
    return token, lcode


def message_identifiants_absents(hotel_id: int | None = None) -> str:
    """Un hôtel en compte adhérent ne règle pas sa liaison lui-même : inutile de lui demander de la configurer."""
    if liaison_wubook_hotel(hotel_id) == LiaisonWubook.compte_adherent:
        return "La liaison avec le Channel Manager est momentanément indisponible."
    return "Renseignez le code établissement et la clé API du Channel Manager dans les informations de l'hôtel."


def lire_config_wubook_hotel(hotel_id: int | None = None) -> ConfigWubookHotel:
    hid = exiger_hotel_id() if hotel_id is None else int(hotel_id)
    with get_session_globale() as session:
        hotel = session.get(Hotel, hid)
        if hotel is None:
            raise ImportWubookImpossible("Hôtel introuvable.")
        liaison = LiaisonWubook(hotel.wubook_liaison)
        if liaison == LiaisonWubook.compte_adherent:
            config_plateforme = session.get(ConfigurationWubookPlateforme, 1)
            token_configure = bool(config_plateforme is not None and (config_plateforme.cle_chiffree or "").strip())
        else:
            token_configure = bool((hotel.wubook_token_chiffre or "").strip())
        return ConfigWubookHotel(
            lcode=(hotel.wubook_lcode or "").strip() or None,
            token_configure=token_configure,
            sync_auto=bool(hotel.wubook_sync_auto),
            sync_delai_secondes=int(hotel.wubook_sync_delai_secondes),
            sync_delai_max_secondes=int(hotel.wubook_sync_delai_max_secondes),
            sync_horizon_jours=int(hotel.wubook_sync_horizon_jours),
            plan_tarifaire_id=int(hotel.wubook_plan_tarifaire_id),
            liaison=liaison,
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
    token_propre = (token or "").strip() or None
    if sync_delai_secondes < 1:
        raise ImportWubookImpossible("Le délai de synchronisation doit être d'au moins 1 seconde.")
    if sync_delai_max_secondes < sync_delai_secondes:
        raise ImportWubookImpossible("Le délai maximal doit être supérieur ou égal au délai initial.")
    if not 1 <= sync_horizon_jours <= 730:
        raise ImportWubookImpossible("L'horizon de synchronisation doit être compris entre 1 et 730 jours.")
    if plan_tarifaire_id is not None and (
        isinstance(plan_tarifaire_id, bool) or not isinstance(plan_tarifaire_id, int) or plan_tarifaire_id < 0
    ):
        raise ImportWubookImpossible(
            "L'identifiant du plan tarifaire Channel Manager doit être un entier positif ou nul."
        )

    with get_session_globale() as session:
        hotel = session.get(Hotel, hid)
        if hotel is None:
            raise ImportWubookImpossible("Hôtel introuvable.")
        liaison = LiaisonWubook(hotel.wubook_liaison)
        if liaison == LiaisonWubook.aucune:
            raise ImportWubookImpossible("Le Channel Manager n'est pas activé pour cet hôtel.")
        if liaison == LiaisonWubook.compte_adherent:
            if lcode_propre is not None or token_propre is not None or effacer_token:
                raise ImportWubookImpossible("Le compte Channel Manager de cet hôtel est géré par Ma Réceptionniste.")
        else:
            if lcode_propre is not None:
                if not (lcode_propre.isascii() and lcode_propre.isdigit() and 1 <= int(lcode_propre) <= 2**31 - 1):
                    raise ImportWubookImpossible(
                        "Le code établissement Channel Manager (lcode) doit être un entier positif."
                    )
            hotel.wubook_lcode = lcode_propre
            if effacer_token:
                hotel.wubook_token_chiffre = None
            elif token_propre is not None:
                hotel.wubook_token_chiffre = chiffrer_secret(token_propre)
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
        raise ImportWubookImpossible(message_identifiants_absents(hotel_id))
    token, lcode = identifiants
    try:
        with ClientWired(token, lcode) as client:
            plans = client.get_pricing_plans()
    except (ErreurWired, ValueError) as erreur:
        raise ImportWubookImpossible("Impossible de récupérer les plans tarifaires Channel Manager.") from erreur

    par_id: dict[int, str] = {0: "Parité Channel Manager (défaut)"}
    for plan in plans:
        nom = plan.nom.strip() or (f"Plan #{plan.id}" if plan.id != 0 else "Parité Channel Manager (défaut)")
        par_id[int(plan.id)] = f"{nom} (parité)" if plan.id == 0 and "parit" not in nom.casefold() else nom
    return sorted(par_id.items(), key=lambda ligne: (ligne[0] != 0, ligne[1].casefold(), ligne[0]))


def lister_supplements_wubook() -> list[tuple[int, str]]:
    """Lit les identifiants et noms des suppléments dans le catalogue distant."""
    identifiants = identifiants_wubook_hotel()
    if identifiants is None:
        raise ImportWubookImpossible(message_identifiants_absents())
    token, lcode_str = identifiants
    try:
        lcode = int(lcode_str)
    except ValueError:
        lcode = 0
    if not 1 <= lcode <= 2**31 - 1:
        raise ImportWubookImpossible("Le code établissement Channel Manager (lcode) de l'hôtel est invalide.")

    try:
        with ClientWired(token, lcode) as client:
            supplements = client.fetch_opportunities()
    except ErreurWired as erreur:
        if erreur.code is None and "illisible" in str(erreur):
            raise ImportWubookImpossible("La liste des suppléments reçue du Channel Manager est invalide.") from erreur
        raise ImportWubookImpossible("Impossible de récupérer les suppléments Channel Manager.") from erreur

    return sorted(supplements, key=lambda ligne: (ligne[1].casefold(), ligne[0]))
