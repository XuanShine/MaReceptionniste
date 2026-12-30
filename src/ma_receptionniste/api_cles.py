"""Gestion des clés API, des permissions granulaires (scopes) et du journal d'activité."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from uuid import UUID

from sqlalchemy import delete, func, text
from sqlmodel import Session, select

from ma_receptionniste.auth import adhesion_utilisateur, current_user, verify_password
from ma_receptionniste.db import get_session, get_session_globale
from ma_receptionniste.models import CleApi, Hotel, JournalApi, User, UtilisateurHotel
from ma_receptionniste.tenant import contexte_hotel, exiger_hotel_id

_MOTIF_JETON = re.compile(r"^mr_([0-9a-f]{32})_([0-9a-f]{8})_([A-Za-z0-9_-]{32,128})$")
_MAX_NOM_CLE = 120
_MAX_DESCRIPTION_CLE = 500
_METHODES_JOURNAL = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE"})


class ScopeApi(StrEnum):
    hotel_read = "hotel:read"
    hotel_write = "hotel:write"
    chambres_read = "chambres:read"
    chambres_write = "chambres:write"
    disponibilites_read = "disponibilites:read"
    tarifs_read = "tarifs:read"
    tarifs_write = "tarifs:write"
    clients_read = "clients:read"
    clients_write = "clients:write"
    reservations_read = "reservations:read"
    reservations_write = "reservations:write"
    reglements_read = "reglements:read"
    reglements_write = "reglements:write"
    paiements_read = "paiements:read"
    paiements_write = "paiements:write"
    factures_read = "factures:read"
    factures_write = "factures:write"
    evenements_read = "evenements:read"
    evenements_write = "evenements:write"
    produits_read = "produits:read"
    produits_write = "produits:write"
    taxes_sejour_read = "taxes_sejour:read"
    taxes_sejour_write = "taxes_sejour:write"
    referentiels_read = "referentiels:read"
    referentiels_write = "referentiels:write"
    dashboard_read = "dashboard:read"


ORDRE_SCOPES: tuple[ScopeApi, ...] = tuple(ScopeApi)
SCOPES_VALIDES: frozenset[str] = frozenset(scope.value for scope in ScopeApi)

DOMAINES_SCOPES: tuple[tuple[str, str, ScopeApi | None, ScopeApi | None, str], ...] = (
    (
        "hotel",
        "Établissement & réglages",
        ScopeApi.hotel_read,
        ScopeApi.hotel_write,
        "Informations de l’hôtel, identité de facturation, réglages du planning et couleurs d’importance.",
    ),
    (
        "chambres",
        "Chambres & ménage",
        ScopeApi.chambres_read,
        ScopeApi.chambres_write,
        "Chambres physiques, état de préparation, ordre, types de chambres, virtuelles et occupations.",
    ),
    (
        "disponibilites",
        "Disponibilités & planning",
        ScopeApi.disponibilites_read,
        None,
        "Matrice de disponibilités par chambre/type, vue planning et résumé du jour.",
    ),
    (
        "tarifs",
        "Tarifs",
        ScopeApi.tarifs_read,
        ScopeApi.tarifs_write,
        (
            "Chambres tarifaires, plans tarifaires, grille des prix, "
            "modifications de prix et synchronisation Channel Manager."
        ),
    ),
    (
        "clients",
        "Clients",
        ScopeApi.clients_read,
        ScopeApi.clients_write,
        "Fiches clients, recherche et historique des séjours d’un client.",
    ),
    (
        "reservations",
        "Réservations & séjours",
        ScopeApi.reservations_read,
        ScopeApi.reservations_write,
        (
            "Réservations, séjours, file d’attente Channel Manager (Réservations Internet), "
            "check-in, délogement, notes, consommations, étiquettes et taxes du séjour."
        ),
    ),
    (
        "reglements",
        "Règlements",
        ScopeApi.reglements_read,
        ScopeApi.reglements_write,
        "Consultation, encaissements, modifications et suppressions de règlements.",
    ),
    (
        "paiements",
        "Paiements en ligne",
        ScopeApi.paiements_read,
        ScopeApi.paiements_write,
        (
            "Prestataires actifs, liens de paiement, cautions, envois par e-mail, "
            "QR codes et propositions de remboursement."
        ),
    ),
    (
        "factures",
        "Facturation & devis",
        ScopeApi.factures_read,
        ScopeApi.factures_write,
        "Éléments facturables, aperçus, émission de factures/avoirs, devis et téléchargement PDF.",
    ),
    (
        "evenements",
        "Événements & blocages",
        ScopeApi.evenements_read,
        ScopeApi.evenements_write,
        "Événements du planning et blocages de chambres.",
    ),
    (
        "produits",
        "Catalogue produits",
        ScopeApi.produits_read,
        ScopeApi.produits_write,
        "Produits et prestations facturables (petit-déjeuner, parking, etc.).",
    ),
    (
        "taxes_sejour",
        "Taxes de séjour",
        ScopeApi.taxes_sejour_read,
        ScopeApi.taxes_sejour_write,
        "Catalogue des taxes de séjour, règles de calcul et estimation.",
    ),
    (
        "referentiels",
        "Étiquettes & modes de paiement",
        ScopeApi.referentiels_read,
        ScopeApi.referentiels_write,
        "Étiquettes de séjour et modes de paiement configurés.",
    ),
    (
        "dashboard",
        "Tableaux de bord",
        ScopeApi.dashboard_read,
        None,
        "Indicateurs d’exploitation du jour et statistiques de pilotage.",
    ),
)

PREREGLAGES_SCOPES: dict[str, tuple[str, tuple[ScopeApi, ...]]] = {
    "lecture_seule": (
        "Lecture seule",
        tuple(scope for scope in ScopeApi if scope.value.endswith(":read")),
    ),
    "reception": (
        "Réception / Opérations",
        (
            ScopeApi.hotel_read,
            ScopeApi.chambres_read,
            ScopeApi.chambres_write,
            ScopeApi.disponibilites_read,
            ScopeApi.clients_read,
            ScopeApi.clients_write,
            ScopeApi.reservations_read,
            ScopeApi.reservations_write,
            ScopeApi.reglements_read,
            ScopeApi.reglements_write,
            ScopeApi.paiements_read,
            ScopeApi.paiements_write,
            ScopeApi.factures_read,
            ScopeApi.evenements_read,
            ScopeApi.produits_read,
            ScopeApi.taxes_sejour_read,
            ScopeApi.referentiels_read,
        ),
    ),
    "menage": (
        "Ménage / Gouvernante",
        (
            ScopeApi.chambres_read,
            ScopeApi.chambres_write,
            ScopeApi.disponibilites_read,
            ScopeApi.reservations_read,
        ),
    ),
    "comptabilite": (
        "Comptabilité / Facturation",
        (
            ScopeApi.hotel_read,
            ScopeApi.clients_read,
            ScopeApi.reservations_read,
            ScopeApi.reglements_read,
            ScopeApi.reglements_write,
            ScopeApi.paiements_read,
            ScopeApi.factures_read,
            ScopeApi.factures_write,
            ScopeApi.produits_read,
            ScopeApi.taxes_sejour_read,
            ScopeApi.referentiels_read,
            ScopeApi.dashboard_read,
        ),
    ),
    "complet": (
        "Accès complet",
        ORDRE_SCOPES,
    ),
}


class ErreurCleApi(ValueError):
    pass


class AccesApiAdminRefuse(ErreurCleApi):
    def __init__(self) -> None:
        super().__init__("Accès réservé aux administrateurs actifs.")


@dataclass(frozen=True)
class EtatApiHotel:
    hotel_id: int
    hotel_uuid: str
    hotel_nom: str
    api_active: bool


@dataclass(frozen=True)
class ResumeCleApi:
    id: int
    uuid: str
    nom: str
    description: str | None
    prefixe: str
    scopes: tuple[str, ...]
    active: bool
    statut: str
    cree_le: datetime
    expire_le: datetime | None
    revoquee_le: datetime | None
    derniere_utilisation_le: datetime | None
    derniere_ip: str | None
    cree_par_nom: str | None
    anonymisee: bool = False


@dataclass(frozen=True)
class CreationCleApi:
    cle: ResumeCleApi
    secret: str


@dataclass(frozen=True)
class EntreeJournalApi:
    id: int
    cle_api_id: int | None
    cle_api_nom: str
    cle_api_prefixe: str | None
    methode: str
    chemin: str
    statut_http: int
    duree_ms: int
    ip_client: str | None
    code_erreur: str | None
    cree_le: datetime


@dataclass(frozen=True)
class PageJournalApi:
    items: list[EntreeJournalApi]
    total: int
    limite: int
    offset: int


@dataclass(frozen=True)
class ContexteAuthApi:
    hotel_id: int
    hotel_uuid: str
    hotel_slug: str
    hotel_nom: str
    hotel_timezone: str
    hotel_devise: str
    api_active: bool
    cle_id: int
    cle_uuid: str
    cle_nom: str
    cle_prefixe: str
    scopes: frozenset[str]
    expire_le: datetime | None
    anonymisee: bool = False


def _utc(horodatage: datetime) -> datetime:
    if horodatage.tzinfo is None:
        return horodatage.replace(tzinfo=UTC)
    return horodatage.astimezone(UTC)


def _retention_journal_jours() -> int:
    brut = (os.environ.get("API_JOURNAL_RETENTION_JOURS") or "90").strip()
    try:
        return max(int(brut), 0)
    except ValueError:
        return 90


def hacher_jeton_api(jeton: str) -> str:
    return hashlib.sha256(jeton.encode("ascii")).hexdigest()


def generer_jeton_api(hotel_uuid: str) -> tuple[str, str, str]:
    hotel_hex = UUID(hotel_uuid).hex
    identifiant = secrets.token_hex(4)
    secret = secrets.token_urlsafe(32)
    jeton = f"mr_{hotel_hex}_{identifiant}_{secret}"
    prefixe = f"mr_…_{identifiant}"
    return jeton, prefixe, hacher_jeton_api(jeton)


def parser_hotel_uuid_jeton(jeton: str) -> str | None:
    if not isinstance(jeton, str) or len(jeton) > 256:
        return None
    correspondance = _MOTIF_JETON.fullmatch(jeton.strip())
    if correspondance is None:
        return None
    return str(UUID(correspondance.group(1)))


def _administrateur_courant() -> tuple[int, int]:
    compte = current_user()
    hotel_id = exiger_hotel_id()
    if compte is None or compte.id is None or not compte.actif:
        raise AccesApiAdminRefuse()
    adhesion = adhesion_utilisateur(compte.id, hotel_id)
    if adhesion is None or not adhesion.actif or not adhesion.est_admin:
        raise AccesApiAdminRefuse()
    return compte.id, hotel_id


def _verifier_admin_et_mot_de_passe(session: Session, admin_id: int, hotel_id: int, mot_de_passe: str) -> User:
    session.execute(text("SELECT id FROM hotel WHERE id = :hid FOR UPDATE"), {"hid": hotel_id})
    admin = session.get(User, admin_id)
    adhesion = session.get(UtilisateurHotel, (admin_id, hotel_id))
    if admin is None or not admin.actif or adhesion is None or not adhesion.actif or not adhesion.est_admin:
        raise AccesApiAdminRefuse()
    if not verify_password(mot_de_passe, admin.password_hash):
        raise ErreurCleApi("Votre mot de passe est incorrect.")
    return admin


def _valider_nom(nom: str) -> str:
    propre = (nom or "").strip()
    if not propre:
        raise ErreurCleApi("Le nom de la clé API est obligatoire.")
    if len(propre) > _MAX_NOM_CLE:
        raise ErreurCleApi(f"Le nom de la clé API ne doit pas dépasser {_MAX_NOM_CLE} caractères.")
    return propre


def _valider_description(description: str | None) -> str | None:
    if description is None:
        return None
    propre = description.strip()
    if not propre:
        return None
    if len(propre) > _MAX_DESCRIPTION_CLE:
        raise ErreurCleApi(f"La description ne doit pas dépasser {_MAX_DESCRIPTION_CLE} caractères.")
    return propre


def _valider_scopes(scopes: Iterable[str]) -> tuple[str, ...]:
    saisis = {str(s).strip() for s in scopes if str(s).strip()}
    if not saisis:
        raise ErreurCleApi("Sélectionnez au moins une permission (scope).")
    inconnus = saisis - SCOPES_VALIDES
    if inconnus:
        raise ErreurCleApi(f"Permissions inconnues : {', '.join(sorted(inconnus))}.")
    return tuple(scope.value for scope in ORDRE_SCOPES if scope.value in saisis)


def _valider_expiration(expire_le: datetime | None, maintenant: datetime) -> datetime | None:
    if expire_le is None:
        return None
    cible = _utc(expire_le)
    if cible <= maintenant:
        raise ErreurCleApi("La date d'expiration doit être dans le futur.")
    return cible


def _extraire_scopes_stockes(scopes_json: str) -> tuple[str, ...]:
    try:
        donnees = json.loads(scopes_json or "[]")
    except ValueError:
        return ()
    if not isinstance(donnees, list):
        return ()
    presents = {str(item) for item in donnees if str(item) in SCOPES_VALIDES}
    return tuple(scope.value for scope in ORDRE_SCOPES if scope.value in presents)


def _statut_cle(cle: CleApi, maintenant: datetime) -> str:
    if cle.revoquee_le is not None:
        return "revoquee"
    if not cle.active:
        return "suspendue"
    if cle.expire_le is not None and _utc(cle.expire_le) <= maintenant:
        return "expiree"
    return "active"


def _resumer_cle(cle: CleApi, noms_users: dict[int, str], maintenant: datetime) -> ResumeCleApi:
    return ResumeCleApi(
        id=cle.id,
        uuid=cle.uuid,
        nom=cle.nom,
        description=cle.description,
        prefixe=cle.prefixe,
        scopes=_extraire_scopes_stockes(cle.scopes_json),
        active=bool(cle.active),
        statut=_statut_cle(cle, maintenant),
        cree_le=_utc(cle.cree_le),
        expire_le=_utc(cle.expire_le) if cle.expire_le is not None else None,
        revoquee_le=_utc(cle.revoquee_le) if cle.revoquee_le is not None else None,
        derniere_utilisation_le=_utc(cle.derniere_utilisation_le) if cle.derniere_utilisation_le is not None else None,
        derniere_ip=cle.derniere_ip,
        cree_par_nom=noms_users.get(cle.cree_par_user_id) if cle.cree_par_user_id is not None else None,
        anonymisee=bool(cle.anonymisee),
    )


def _noms_createurs(session: Session, cles: Iterable[CleApi]) -> dict[int, str]:
    ids = {cle.cree_par_user_id for cle in cles if cle.cree_par_user_id is not None}
    if not ids:
        return {}
    lignes = session.exec(select(User.id, User.nom).where(User.id.in_(ids))).all()
    return {uid: nom for uid, nom in lignes if uid is not None}


def lire_etat_api_hotel() -> EtatApiHotel:
    _, hotel_id = _administrateur_courant()
    with get_session_globale() as session:
        hotel = session.get(Hotel, hotel_id)
        if hotel is None or not hotel.actif:
            raise ErreurCleApi("Établissement introuvable.")
        return EtatApiHotel(
            hotel_id=hotel.id,
            hotel_uuid=hotel.uuid,
            hotel_nom=hotel.nom,
            api_active=bool(hotel.api_active),
        )


def definir_api_active(active: bool, *, mot_de_passe_admin: str) -> EtatApiHotel:
    admin_id, hotel_id = _administrateur_courant()
    with get_session_globale() as session:
        _verifier_admin_et_mot_de_passe(session, admin_id, hotel_id, mot_de_passe_admin)
        hotel = session.get(Hotel, hotel_id)
        if hotel is None or not hotel.actif:
            raise ErreurCleApi("Établissement introuvable.")
        hotel.api_active = bool(active)
        session.add(hotel)
        session.commit()
        session.refresh(hotel)
        return EtatApiHotel(
            hotel_id=hotel.id,
            hotel_uuid=hotel.uuid,
            hotel_nom=hotel.nom,
            api_active=bool(hotel.api_active),
        )


def lister_cles_api() -> list[ResumeCleApi]:
    _, hotel_id = _administrateur_courant()
    maintenant = datetime.now(UTC)
    with get_session(hotel_id) as session:
        cles = list(session.exec(select(CleApi).order_by(CleApi.cree_le.desc(), CleApi.id.desc())).all())
        noms = _noms_createurs(session, cles)
        return [_resumer_cle(cle, noms, maintenant) for cle in cles]


def creer_cle_api(
    nom: str,
    scopes: Iterable[str],
    *,
    description: str | None = None,
    expire_le: datetime | None = None,
    anonymisee: bool = False,
    mot_de_passe_admin: str,
) -> CreationCleApi:
    admin_id, hotel_id = _administrateur_courant()
    nom_propre = _valider_nom(nom)
    description_propre = _valider_description(description)
    scopes_valides = _valider_scopes(scopes)
    maintenant = datetime.now(UTC)
    expiration = _valider_expiration(expire_le, maintenant)

    with get_session(hotel_id) as session:
        admin = _verifier_admin_et_mot_de_passe(session, admin_id, hotel_id, mot_de_passe_admin)
        hotel = session.get(Hotel, hotel_id)
        if hotel is None or not hotel.actif:
            raise ErreurCleApi("Établissement introuvable.")
        jeton, prefixe, hash_cle = generer_jeton_api(hotel.uuid)
        cle = CleApi(
            hotel_id=hotel_id,
            nom=nom_propre,
            description=description_propre,
            prefixe=prefixe,
            hash_cle=hash_cle,
            scopes_json=json.dumps(list(scopes_valides)),
            active=True,
            cree_par_user_id=admin.id,
            cree_le=maintenant,
            expire_le=expiration,
            anonymisee=bool(anonymisee),
        )
        session.add(cle)
        session.commit()
        session.refresh(cle)
        resume = _resumer_cle(cle, {admin.id: admin.nom} if admin.id is not None else {}, maintenant)
        return CreationCleApi(cle=resume, secret=jeton)


def _cle_existante_modifiable(session: Session, cle_id: int) -> CleApi:
    cle = session.get(CleApi, cle_id)
    if cle is None:
        raise ErreurCleApi("Cette clé API est introuvable.")
    if cle.revoquee_le is not None:
        raise ErreurCleApi("Une clé API révoquée ne peut plus être modifiée.")
    return cle


def modifier_cle_api(
    cle_id: int,
    *,
    nom: str,
    description: str | None = None,
    scopes: Iterable[str],
    expire_le: datetime | None = None,
    anonymisee: bool | None = None,
    mot_de_passe_admin: str,
) -> ResumeCleApi:
    admin_id, hotel_id = _administrateur_courant()
    nom_propre = _valider_nom(nom)
    description_propre = _valider_description(description)
    scopes_valides = _valider_scopes(scopes)
    maintenant = datetime.now(UTC)
    expiration = _valider_expiration(expire_le, maintenant)

    with get_session(hotel_id) as session:
        _verifier_admin_et_mot_de_passe(session, admin_id, hotel_id, mot_de_passe_admin)
        cle = _cle_existante_modifiable(session, cle_id)
        cle.nom = nom_propre
        cle.description = description_propre
        cle.scopes_json = json.dumps(list(scopes_valides))
        cle.expire_le = expiration
        if anonymisee is not None:
            cle.anonymisee = bool(anonymisee)
        session.add(cle)
        session.commit()
        session.refresh(cle)
        noms = _noms_createurs(session, (cle,))
        return _resumer_cle(cle, noms, maintenant)


def definir_cle_api_active(cle_id: int, active: bool, *, mot_de_passe_admin: str) -> ResumeCleApi:
    admin_id, hotel_id = _administrateur_courant()
    maintenant = datetime.now(UTC)
    with get_session(hotel_id) as session:
        _verifier_admin_et_mot_de_passe(session, admin_id, hotel_id, mot_de_passe_admin)
        cle = _cle_existante_modifiable(session, cle_id)
        cle.active = bool(active)
        session.add(cle)
        session.commit()
        session.refresh(cle)
        noms = _noms_createurs(session, (cle,))
        return _resumer_cle(cle, noms, maintenant)


def regenerer_cle_api(cle_id: int, *, mot_de_passe_admin: str) -> CreationCleApi:
    admin_id, hotel_id = _administrateur_courant()
    maintenant = datetime.now(UTC)
    with get_session(hotel_id) as session:
        _verifier_admin_et_mot_de_passe(session, admin_id, hotel_id, mot_de_passe_admin)
        hotel = session.get(Hotel, hotel_id)
        if hotel is None or not hotel.actif:
            raise ErreurCleApi("Établissement introuvable.")
        cle = _cle_existante_modifiable(session, cle_id)
        jeton, prefixe, hash_cle = generer_jeton_api(hotel.uuid)
        cle.prefixe = prefixe
        cle.hash_cle = hash_cle
        session.add(cle)
        session.commit()
        session.refresh(cle)
        noms = _noms_createurs(session, (cle,))
        return CreationCleApi(cle=_resumer_cle(cle, noms, maintenant), secret=jeton)


def revoquer_cle_api(cle_id: int, *, mot_de_passe_admin: str) -> ResumeCleApi:
    admin_id, hotel_id = _administrateur_courant()
    maintenant = datetime.now(UTC)
    with get_session(hotel_id) as session:
        admin = _verifier_admin_et_mot_de_passe(session, admin_id, hotel_id, mot_de_passe_admin)
        cle = session.get(CleApi, cle_id)
        if cle is None:
            raise ErreurCleApi("Cette clé API est introuvable.")
        if cle.revoquee_le is None:
            cle.active = False
            cle.revoquee_le = maintenant
            cle.revoquee_par_user_id = admin.id
            session.add(cle)
            session.commit()
            session.refresh(cle)
        noms = _noms_createurs(session, (cle,))
        return _resumer_cle(cle, noms, maintenant)


def lister_journal_api(
    *,
    cle_api_id: int | None = None,
    methode: str | None = None,
    categorie_statut: str | None = None,
    limite: int = 50,
    offset: int = 0,
) -> PageJournalApi:
    _, hotel_id = _administrateur_courant()
    limite_propre = min(max(int(limite), 1), 200)
    offset_propre = max(int(offset), 0)

    criteres = []
    if cle_api_id is not None:
        criteres.append(JournalApi.cle_api_id == int(cle_api_id))
    if methode:
        methode_propre = methode.strip().upper()
        if methode_propre in _METHODES_JOURNAL:
            criteres.append(JournalApi.methode == methode_propre)
    if categorie_statut == "2xx":
        criteres.extend((JournalApi.statut_http >= 200, JournalApi.statut_http < 300))
    elif categorie_statut == "4xx":
        criteres.extend((JournalApi.statut_http >= 400, JournalApi.statut_http < 500))
    elif categorie_statut == "5xx":
        criteres.append(JournalApi.statut_http >= 500)

    with get_session(hotel_id) as session:
        requete_total = select(func.count(JournalApi.id))
        requete_lignes = select(JournalApi)
        for critere in criteres:
            requete_total = requete_total.where(critere)
            requete_lignes = requete_lignes.where(critere)
        total = int(session.exec(requete_total).one() or 0)
        lignes = session.exec(
            requete_lignes.order_by(JournalApi.cree_le.desc(), JournalApi.id.desc())
            .offset(offset_propre)
            .limit(limite_propre)
        ).all()
        items = [
            EntreeJournalApi(
                id=ligne.id,
                cle_api_id=ligne.cle_api_id,
                cle_api_nom=ligne.cle_api_nom,
                cle_api_prefixe=ligne.cle_api_prefixe,
                methode=ligne.methode,
                chemin=ligne.chemin,
                statut_http=ligne.statut_http,
                duree_ms=ligne.duree_ms,
                ip_client=ligne.ip_client,
                code_erreur=ligne.code_erreur,
                cree_le=_utc(ligne.cree_le),
            )
            for ligne in lignes
        ]
        return PageJournalApi(items=items, total=total, limite=limite_propre, offset=offset_propre)


def authentifier_jeton_api(jeton: str) -> ContexteAuthApi | None:
    hotel_uuid = parser_hotel_uuid_jeton(jeton)
    if hotel_uuid is None:
        return None
    with get_session_globale() as session_g:
        hotel = session_g.exec(select(Hotel).where(Hotel.uuid == hotel_uuid)).first()
        if hotel is None or not hotel.actif or hotel.id is None:
            return None
        hotel_id = hotel.id
        hotel_slug = hotel.slug
        hotel_nom = hotel.nom
        hotel_timezone = hotel.timezone
        hotel_devise = hotel.devise
        api_active = bool(hotel.api_active)

    hash_cle = hacher_jeton_api(jeton.strip())
    maintenant = datetime.now(UTC)
    with contexte_hotel(hotel_id), get_session(hotel_id) as session:
        cle = session.exec(select(CleApi).where(CleApi.hash_cle == hash_cle)).first()
        if cle is None or cle.id is None:
            return None
        if not hmac.compare_digest(cle.hash_cle, hash_cle):
            return None
        if not cle.active or cle.revoquee_le is not None:
            return None
        expire_le = _utc(cle.expire_le) if cle.expire_le is not None else None
        if expire_le is not None and expire_le <= maintenant:
            return None
        scopes = frozenset(_extraire_scopes_stockes(cle.scopes_json))
        return ContexteAuthApi(
            hotel_id=hotel_id,
            hotel_uuid=hotel_uuid,
            hotel_slug=hotel_slug,
            hotel_nom=hotel_nom,
            hotel_timezone=hotel_timezone,
            hotel_devise=hotel_devise,
            api_active=api_active,
            cle_id=cle.id,
            cle_uuid=cle.uuid,
            cle_nom=cle.nom,
            cle_prefixe=cle.prefixe,
            scopes=scopes,
            expire_le=expire_le,
            anonymisee=bool(cle.anonymisee),
        )


def enregistrer_appel_journal_api(
    hotel_id: int,
    cle_api_id: int,
    cle_api_nom: str,
    cle_api_prefixe: str,
    *,
    methode: str,
    chemin: str,
    statut_http: int,
    duree_ms: int,
    ip_client: str | None,
    code_erreur: str | None = None,
) -> None:
    maintenant = datetime.now(UTC)
    ip_propre = (ip_client or "").strip()[:64] or None
    with contexte_hotel(hotel_id), get_session(hotel_id) as session:
        session.add(
            JournalApi(
                hotel_id=hotel_id,
                cle_api_id=cle_api_id,
                cle_api_nom=cle_api_nom[:120],
                cle_api_prefixe=cle_api_prefixe[:32] if cle_api_prefixe else None,
                methode=methode[:10],
                chemin=chemin[:255],
                statut_http=int(statut_http),
                duree_ms=max(int(duree_ms), 0),
                ip_client=ip_propre,
                code_erreur=code_erreur[:64] if code_erreur else None,
                cree_le=maintenant,
            )
        )
        cle = session.get(CleApi, cle_api_id)
        if cle is not None:
            if (
                cle.derniere_utilisation_le is None
                or (maintenant - _utc(cle.derniere_utilisation_le)) >= timedelta(seconds=60)
                or cle.derniere_ip != ip_propre
            ):
                cle.derniere_utilisation_le = maintenant
                cle.derniere_ip = ip_propre
                session.add(cle)

        retention = _retention_journal_jours()
        if retention > 0 and secrets.randbelow(100) == 0:
            seuil = maintenant - timedelta(days=retention)
            session.execute(delete(JournalApi).where(JournalApi.cree_le < seuil))

        session.commit()
