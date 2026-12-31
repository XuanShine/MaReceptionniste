"""Gestion de la clé administrateur et des comptes adhérents WuBook par le super-administrateur."""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import sqlalchemy as sa
from sqlalchemy import text
from sqlmodel import Session, select

from ma_receptionniste.administration import ErreurAdministration, _exiger_super_admin
from ma_receptionniste.cache_redis import verrou_distribue
from ma_receptionniste.chiffrement import ErreurChiffrement, chiffrer_secret, dechiffrer_secret
from ma_receptionniste.db import get_session, get_session_globale
from ma_receptionniste.models import (
    ChambreTarif,
    ChambreVirtuelle,
    CompteEmail,
    ConfigurationWubookPlateforme,
    Hotel,
    IdentiteFacturation,
    LiaisonWubook,
    PlanRestriction,
    PlanTarifaire,
    TypeChambre,
    User,
    UtilisateurHotel,
)
from ma_receptionniste.tenant import contexte_hotel
from ma_receptionniste.wired import (
    ClientWiredAdministrateur,
    CompteCree,
    CompteWired,
    ErreurWired,
    EtablissementACreer,
    ProprietaireACreer,
    ReponseIncertaine,
)
from ma_receptionniste.wubook import ImportWubookImpossible, cle_administrateur_wubook

_CLE_VERROU_COMPTES = "wubook:comptes-adherents"
_MOTIF_CP_VILLE = re.compile(r"^(\d{5})\s+(.+)$")
_MOTIF_EMAIL = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
_MOTIF_CODE_2 = re.compile(r"^[A-Za-z]{2}$")
_MOTIF_CODE_3 = re.compile(r"^[A-Za-z]{3}$")


@dataclass(frozen=True)
class EtatCleAdministrateur:
    enregistree: bool
    modifie_le: datetime | None


@dataclass(frozen=True)
class DemandeCompteWubook:
    etablissement: EtablissementACreer
    proprietaire: ProprietaireACreer


@dataclass(frozen=True)
class EtablissementDisponible:
    acode: str
    email: str
    lcode: int
    nom: str
    hotel_relie: str | None = None


@dataclass(frozen=True)
class ComptesDisponibles:
    etablissements: tuple[EtablissementDisponible, ...]

    @property
    def libres(self) -> tuple[EtablissementDisponible, ...]:
        return tuple(etab for etab in self.etablissements if etab.hotel_relie is None)

    @property
    def deja_relies(self) -> tuple[EtablissementDisponible, ...]:
        return tuple(etab for etab in self.etablissements if etab.hotel_relie is not None)


class CompteWubookSimilaire(ErreurAdministration):
    """Un ou plusieurs comptes WuBook portent déjà l'e-mail du propriétaire."""

    def __init__(self, comptes: Sequence[CompteWired]) -> None:
        self.comptes: tuple[CompteWired, ...] = tuple(comptes)
        super().__init__(
            "Un compte Channel Manager existe déjà avec cet e-mail. "
            "Reliez-le, ou confirmez la création d'un second compte."
        )


class CreationIncertaine(ErreurAdministration):
    """La création du compte WuBook a peut-être abouti mais n'a pas pu être confirmée localement."""


def _exiger_cle_administrateur() -> str:
    try:
        cle = cle_administrateur_wubook()
    except ImportWubookImpossible as erreur:
        raise ErreurAdministration(str(erreur)) from erreur
    if not cle:
        raise ErreurAdministration("Enregistrez d'abord la clé du compte administrateur Channel Manager.")
    return cle


@contextmanager
def _verrou_comptes_adherents() -> Iterator[None]:
    try:
        with verrou_distribue(_CLE_VERROU_COMPTES, ttl_secondes=300, attente_max=0):
            yield
    except TimeoutError as erreur:
        raise ErreurAdministration("Une création ou une liaison de compte est déjà en cours.") from erreur


def _decouper_adresse(brute: str | None) -> tuple[str, str, str]:
    lignes = [ligne.strip() for ligne in (brute or "").splitlines() if ligne.strip()]
    if not lignes:
        return "", "", ""
    for idx in range(len(lignes) - 1, -1, -1):
        correspondance = _MOTIF_CP_VILLE.match(lignes[idx])
        if correspondance:
            autres = [ligne for pos, ligne in enumerate(lignes) if pos != idx]
            return ", ".join(autres), correspondance.group(1), correspondance.group(2).strip()
    derniere = lignes[-1]
    if "," in derniere:
        debut, fin = derniere.rsplit(",", 1)
        correspondance = _MOTIF_CP_VILLE.match(fin.strip())
        if correspondance:
            autres = [*lignes[:-1]]
            if debut.strip():
                autres.append(debut.strip())
            return ", ".join(autres), correspondance.group(1), correspondance.group(2).strip()
    return ", ".join(lignes), "", ""


def _exiger_texte(valeur: str | None, libelle: str) -> str:
    propre = (valeur or "").strip()
    if not propre:
        raise ErreurAdministration(f"{libelle} est obligatoire.")
    return propre


def _exiger_email(valeur: str | None, libelle: str) -> str:
    propre = _exiger_texte(valeur, libelle)
    if not _MOTIF_EMAIL.fullmatch(propre):
        raise ErreurAdministration(f"{libelle} est invalide.")
    return propre


def _valider_demande_compte(demande: DemandeCompteWubook) -> DemandeCompteWubook:
    etab = demande.etablissement
    prop = demande.proprietaire

    nom = _exiger_texte(etab.nom, "Le nom de l'établissement")
    adresse = _exiger_texte(etab.adresse, "L'adresse de l'établissement")
    code_postal = _exiger_texte(etab.code_postal, "Le code postal")
    ville = _exiger_texte(etab.ville, "La ville")
    pays_brut = _exiger_texte(etab.pays, "Le pays")
    if not _MOTIF_CODE_2.fullmatch(pays_brut):
        raise ErreurAdministration("Le pays doit être un code de 2 lettres (ex. FR).")
    pays = pays_brut.upper()
    telephone_etab = _exiger_texte(etab.telephone, "Le téléphone de l'établissement")
    site = _exiger_texte(etab.site, "Le site web de l'établissement")
    email_contact = _exiger_email(etab.email_contact, "L'e-mail de contact")
    email_reservation = _exiger_email(etab.email_reservation, "L'e-mail de réservation")
    fuseau_brut = (etab.fuseau or "").strip()
    fuseau: str | None = None
    if fuseau_brut:
        try:
            ZoneInfo(fuseau_brut)
        except (ZoneInfoNotFoundError, ValueError, KeyError) as erreur:
            raise ErreurAdministration("Le fuseau horaire est inconnu.") from erreur
        fuseau = fuseau_brut

    prenom = _exiger_texte(prop.prenom, "Le prénom du propriétaire")
    nom_prop = _exiger_texte(prop.nom, "Le nom du propriétaire")
    telephone_prop = _exiger_texte(prop.telephone, "Le téléphone du propriétaire")
    email_prop = _exiger_email(prop.email, "L'e-mail du propriétaire")
    langue_brut = _exiger_texte(prop.langue, "La langue")
    if not _MOTIF_CODE_2.fullmatch(langue_brut):
        raise ErreurAdministration("La langue doit être un code de 2 lettres (ex. fr).")
    langue = langue_brut.lower()
    devise_brut = _exiger_texte(prop.devise, "La devise")
    if not _MOTIF_CODE_3.fullmatch(devise_brut):
        raise ErreurAdministration("La devise doit être un code de 3 lettres (ex. EUR).")
    devise = devise_brut.upper()

    return DemandeCompteWubook(
        etablissement=EtablissementACreer(
            nom=nom,
            adresse=adresse,
            code_postal=code_postal,
            ville=ville,
            pays=pays,
            telephone=telephone_etab,
            site=site,
            email_contact=email_contact,
            email_reservation=email_reservation,
            fuseau=fuseau,
        ),
        proprietaire=ProprietaireACreer(
            prenom=prenom,
            nom=nom_prop,
            telephone=telephone_prop,
            email=email_prop,
            langue=langue,
            devise=devise,
        ),
    )


def _valider_lcode(lcode: int | str) -> int:
    if isinstance(lcode, bool):
        raise ErreurAdministration("Le code établissement Channel Manager (lcode) est invalide.")
    if isinstance(lcode, int):
        if 1 <= lcode <= 2**31 - 1:
            return lcode
        raise ErreurAdministration("Le code établissement Channel Manager (lcode) est invalide.")
    if isinstance(lcode, str):
        propre = lcode.strip()
        if propre.isascii() and propre.isdigit() and 1 <= int(propre) <= 2**31 - 1:
            return int(propre)
    raise ErreurAdministration("Le code établissement Channel Manager (lcode) est invalide.")


def etat_cle_administrateur() -> EtatCleAdministrateur:
    _exiger_super_admin()
    with get_session_globale() as session:
        config = session.get(ConfigurationWubookPlateforme, 1)
        if config is None or not (config.cle_chiffree or "").strip():
            return EtatCleAdministrateur(enregistree=False, modifie_le=None)
        return EtatCleAdministrateur(enregistree=True, modifie_le=config.modifie_le)


def enregistrer_cle_administrateur(cle: str, *, mot_de_passe_super_admin: str) -> EtatCleAdministrateur:
    _exiger_super_admin(mot_de_passe=mot_de_passe_super_admin)
    cle_propre = (cle or "").strip()
    if not cle_propre:
        raise ErreurAdministration("Saisissez la clé API du compte administrateur Channel Manager.")
    cle_chiffree = chiffrer_secret(cle_propre)
    maintenant = datetime.now(UTC)
    with get_session_globale() as session:
        config = session.get(ConfigurationWubookPlateforme, 1)
        if config is None:
            config = ConfigurationWubookPlateforme(id=1, cle_chiffree=cle_chiffree, modifie_le=maintenant)
        else:
            config.cle_chiffree = cle_chiffree
            config.modifie_le = maintenant
        session.add(config)
        session.commit()
        session.refresh(config)
        return EtatCleAdministrateur(enregistree=True, modifie_le=config.modifie_le)


def lister_comptes_wubook() -> list[CompteWired]:
    _exiger_super_admin()
    cle = _exiger_cle_administrateur()
    try:
        with ClientWiredAdministrateur(cle) as client:
            return client.comptes()
    except ErreurWired as erreur:
        raise ErreurAdministration(str(erreur)) from erreur


def _proposer_compte_wubook(hotel_id: int) -> DemandeCompteWubook:
    with get_session_globale() as session:
        hotel = session.get(Hotel, hotel_id)
        if hotel is None:
            raise ErreurAdministration("Cet hôtel est introuvable.")
        nom_hotel = (hotel.nom or "").strip()
        fuseau = (hotel.timezone or "").strip() or None
        devise = (hotel.devise or "EUR").strip().upper() or "EUR"
        admin = session.exec(
            select(User)
            .join(UtilisateurHotel, UtilisateurHotel.user_id == User.id)
            .where(
                UtilisateurHotel.hotel_id == hotel_id,
                UtilisateurHotel.est_admin.is_(True),
                UtilisateurHotel.actif.is_(True),
                User.actif.is_(True),
            )
            .order_by(UtilisateurHotel.cree_le.asc(), User.id.asc())
        ).first()
        admin_nom = (admin.nom or "").strip() if admin is not None else ""
        admin_email = (admin.email or "").strip() if admin is not None else ""

    with contexte_hotel(hotel_id), get_session(hotel_id) as session_hotel:
        identite = session_hotel.get(IdentiteFacturation, hotel_id)
        compte_email = session_hotel.get(CompteEmail, hotel_id)
        nom_commercial = (identite.nom_commercial or "").strip() if identite is not None else ""
        adresse_brute = ""
        if identite is not None:
            adresse_brute = (identite.adresse_siege or "").strip() or (identite.adresse_facturation or "").strip()
        email_hotel = (compte_email.adresse_email or "").strip() if compte_email is not None else ""

    adresse, code_postal, ville = _decouper_adresse(adresse_brute)
    prenom, _, nom_famille = admin_nom.partition(" ")
    return DemandeCompteWubook(
        etablissement=EtablissementACreer(
            nom=nom_commercial or nom_hotel,
            adresse=adresse,
            code_postal=code_postal,
            ville=ville,
            pays="FR",
            telephone="",
            site="",
            email_contact=email_hotel,
            email_reservation=email_hotel,
            fuseau=fuseau,
        ),
        proprietaire=ProprietaireACreer(
            prenom=prenom.strip(),
            nom=nom_famille.strip(),
            telephone="",
            email=admin_email,
            langue="fr",
            devise=devise,
        ),
    )


def proposer_compte_wubook(hotel_id: int) -> DemandeCompteWubook:
    _exiger_super_admin()
    return _proposer_compte_wubook(hotel_id)


def exiger_hotel_sans_wubook(session: Session, hotel: Hotel | None) -> Hotel:
    if hotel is None or hotel.id is None:
        raise ErreurAdministration("Cet hôtel est introuvable.")
    if (hotel.wubook_acode or "").strip():
        raise ErreurAdministration("Cet hôtel a déjà un compte adhérent Channel Manager.")
    message_cle_api = (
        "Cet hôtel est déjà relié au Channel Manager par une clé API : il ne peut pas passer en compte adhérent."
    )
    if (hotel.wubook_lcode or "").strip() or (hotel.wubook_token_chiffre or "").strip():
        raise ErreurAdministration(message_cle_api)

    ancien_hid = session.execute(text("SELECT current_setting('app.current_hotel_id', true)")).scalar_one() or ""
    session.execute(text("SELECT set_config('app.current_hotel_id', :hid, true)"), {"hid": str(hotel.id)})
    try:
        a_type = (
            session.exec(
                select(TypeChambre.id)
                .where(TypeChambre.hotel_id == hotel.id, TypeChambre.wubook_id.is_not(None))
                .limit(1)
            ).first()
            is not None
        )
        a_virtuelle = (
            session.exec(
                select(ChambreVirtuelle.id)
                .where(ChambreVirtuelle.hotel_id == hotel.id, ChambreVirtuelle.wubook_id.is_not(None))
                .limit(1)
            ).first()
            is not None
        )
        a_plan = (
            session.exec(
                select(PlanTarifaire.id)
                .where(PlanTarifaire.hotel_id == hotel.id, PlanTarifaire.wubook_id.is_not(None))
                .limit(1)
            ).first()
            is not None
        )
        a_plan_restriction = (
            session.exec(
                select(PlanRestriction.id)
                .where(PlanRestriction.hotel_id == hotel.id, PlanRestriction.wubook_id.is_not(None))
                .limit(1)
            ).first()
            is not None
        )
        a_chambre_tarif = (
            session.exec(select(ChambreTarif.id).where(ChambreTarif.hotel_id == hotel.id).limit(1)).first() is not None
        )
    finally:
        session.execute(text("SELECT set_config('app.current_hotel_id', :hid, true)"), {"hid": ancien_hid})

    if a_type or a_virtuelle or a_plan or a_plan_restriction or a_chambre_tarif:
        raise ErreurAdministration(message_cle_api)
    return hotel


def verifier_eligibilite_compte_adherent(hotel_id: int) -> str | None:
    _exiger_super_admin()
    with get_session_globale() as session:
        try:
            exiger_hotel_sans_wubook(session, session.get(Hotel, hotel_id))
        except ErreurAdministration as erreur:
            return str(erreur)
    return None


def _creer_compte_adherent(
    hotel_id: int,
    demande: DemandeCompteWubook,
    *,
    confirmer_doublon: bool = False,
) -> CompteCree:
    cle = _exiger_cle_administrateur()
    demande_propre = _valider_demande_compte(demande)
    with get_session_globale() as session:
        exiger_hotel_sans_wubook(session, session.get(Hotel, hotel_id))

    with _verrou_comptes_adherents():
        with get_session_globale() as session:
            exiger_hotel_sans_wubook(session, session.get(Hotel, hotel_id))

        with ClientWiredAdministrateur(cle) as client:
            try:
                existants = client.comptes()
            except ErreurWired as erreur:
                raise ErreurAdministration(str(erreur)) from erreur

            email_cible = demande_propre.proprietaire.email.casefold()
            similaires = [compte for compte in existants if compte.email.casefold() == email_cible]
            if similaires and not confirmer_doublon:
                raise CompteWubookSimilaire(similaires)

            try:
                cree = client.creer_compte(demande_propre.etablissement, demande_propre.proprietaire)
            except ReponseIncertaine as erreur:
                raise CreationIncertaine(
                    "Le Channel Manager n'a pas confirmé la création. Le compte existe peut-être : "
                    "cherchez-le dans « Relier un compte existant » avant de recommencer."
                ) from erreur
            except ErreurWired as erreur:
                raise ErreurAdministration(str(erreur)) from erreur

        try:
            mot_de_passe_chiffre = chiffrer_secret(cree.mot_de_passe)
            with get_session_globale() as session:
                hotel = session.get(Hotel, hotel_id)
                if hotel is None:
                    raise RuntimeError("Hôtel introuvable après création du compte Channel Manager.")
                hotel.wubook_liaison = LiaisonWubook.compte_adherent
                hotel.wubook_lcode = str(cree.lcode)
                hotel.wubook_acode = cree.acode
                hotel.wubook_mot_de_passe_chiffre = mot_de_passe_chiffre
                hotel.wubook_token_chiffre = None
                session.add(hotel)
                session.commit()
        except Exception as erreur:
            raise CreationIncertaine(
                f"Le compte Channel Manager {cree.acode} (établissement {cree.lcode}) est créé, "
                "mais n'a pas pu être enregistré ici. Reliez-le depuis « Relier un compte existant »."
            ) from erreur

        return cree


def creer_compte_adherent(
    hotel_id: int,
    demande: DemandeCompteWubook,
    *,
    confirmer_doublon: bool = False,
    mot_de_passe_super_admin: str,
) -> CompteCree:
    _exiger_super_admin(mot_de_passe=mot_de_passe_super_admin)
    return _creer_compte_adherent(hotel_id, demande, confirmer_doublon=confirmer_doublon)


def creer_compte_adherent_abonnement(hotel_id: int, demande: DemandeCompteWubook) -> CompteCree:
    """Crée un compte adhérent lors de l'activation automatique d'un abonnement, sans forcer les doublons."""
    return _creer_compte_adherent(hotel_id, demande, confirmer_doublon=False)


def comptes_adherents_disponibles() -> ComptesDisponibles:
    _exiger_super_admin()
    comptes = lister_comptes_wubook()
    with get_session_globale() as session:
        lignes_hotels = session.exec(select(Hotel.wubook_lcode, Hotel.nom).where(Hotel.wubook_lcode.is_not(None))).all()
    par_lcode: dict[str, str] = {}
    for lcode_brut, nom_hotel in lignes_hotels:
        propre = (lcode_brut or "").strip()
        if propre and propre not in par_lcode:
            par_lcode[propre] = nom_hotel

    etablissements = [
        EtablissementDisponible(
            acode=compte.code,
            email=compte.email,
            lcode=etab.lcode,
            nom=etab.nom,
            hotel_relie=par_lcode.get(str(etab.lcode)),
        )
        for compte in comptes
        for etab in compte.etablissements
    ]
    return ComptesDisponibles(etablissements=tuple(etablissements))


def relier_compte_adherent(
    hotel_id: int,
    acode: str,
    lcode: int | str,
    *,
    mot_de_passe_super_admin: str,
) -> None:
    _exiger_super_admin(mot_de_passe=mot_de_passe_super_admin)
    cle = _exiger_cle_administrateur()
    acode_propre = (acode or "").strip()
    if not acode_propre:
        raise ErreurAdministration("Choisissez un compte Channel Manager à relier.")
    lcode_int = _valider_lcode(lcode)

    with get_session_globale() as session:
        exiger_hotel_sans_wubook(session, session.get(Hotel, hotel_id))

    with _verrou_comptes_adherents():
        with get_session_globale() as session:
            exiger_hotel_sans_wubook(session, session.get(Hotel, hotel_id))

        try:
            with ClientWiredAdministrateur(cle) as client:
                comptes = client.comptes()
        except ErreurWired as erreur:
            raise ErreurAdministration(str(erreur)) from erreur

        compte_cible = next((compte for compte in comptes if compte.code == acode_propre), None)
        if compte_cible is None or all(etab.lcode != lcode_int for etab in compte_cible.etablissements):
            raise ErreurAdministration(
                f"L'établissement {lcode_int} n'appartient pas au compte Channel Manager {acode_propre}."
            )

        with get_session_globale() as session:
            hotel = exiger_hotel_sans_wubook(session, session.get(Hotel, hotel_id))
            existant = session.exec(
                select(Hotel).where(sa.func.btrim(Hotel.wubook_lcode) == str(lcode_int))
            ).first()
            if existant is not None:
                raise ErreurAdministration(
                    f"L'établissement Channel Manager {lcode_int} est déjà relié à l'hôtel « {existant.nom} »."
                )
            hotel.wubook_liaison = LiaisonWubook.compte_adherent
            hotel.wubook_lcode = str(lcode_int)
            hotel.wubook_acode = acode_propre
            hotel.wubook_mot_de_passe_chiffre = None
            hotel.wubook_token_chiffre = None
            session.add(hotel)
            session.commit()


def lire_mot_de_passe_wubook(hotel_id: int, *, mot_de_passe_super_admin: str) -> str | None:
    _exiger_super_admin(mot_de_passe=mot_de_passe_super_admin)
    with get_session_globale() as session:
        hotel = session.get(Hotel, hotel_id)
        if hotel is None:
            raise ErreurAdministration("Cet hôtel est introuvable.")
        if not (hotel.wubook_acode or "").strip():
            raise ErreurAdministration("Cet hôtel n'a pas de compte adhérent Channel Manager.")
        mot_de_passe_chiffre = (hotel.wubook_mot_de_passe_chiffre or "").strip()
    if not mot_de_passe_chiffre:
        return None
    try:
        mot_de_passe = dechiffrer_secret(mot_de_passe_chiffre)
    except ErreurChiffrement as erreur:
        raise ErreurAdministration("Le mot de passe Channel Manager enregistré est illisible.") from erreur
    return mot_de_passe or None
