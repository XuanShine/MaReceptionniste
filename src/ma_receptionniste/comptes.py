import argparse
import hashlib
import hmac
import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from getpass import getpass
from time import time

from nicegui import Event
from sqlalchemy import func, text
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from ma_receptionniste.auth import (
    MIN_PASSWORD_LENGTH,
    adhesion_utilisateur,
    current_user,
    hash_password,
    normalize_email,
    verify_password,
)
from ma_receptionniste.cache_redis import (
    TentativesBloquees,
    enregistrer_echec_tentatives,
    enregistrer_ecoute_desactivation,
    est_bloque_tentatives,
    publier_desactivation_compte,
    reinitialiser_tentatives,
    verrou_distribue,
)
from ma_receptionniste.db import get_session_globale
from ma_receptionniste.envoi_email import ErreurConfigurationEmail, ErreurEnvoiEmail
from ma_receptionniste.erreurs_pg import est_violation_unicite
from ma_receptionniste.models import Hotel, User, UtilisateurHotel
from ma_receptionniste.reinitialisation_mdp import (
    ErreurReinitialisation,
    ResultatEmissionReinitialisation,
    creer_reinitialisation_utilisateur,
    forcer_mot_de_passe_utilisateur,
    revoquer_jetons_reinitialisation,
)
from ma_receptionniste.tenant import exiger_hotel_id

_FORMAT_PIN = re.compile(r"[0-9]{4}")
_FORMAT_EMAIL = re.compile(r"[^\s@]+@[^\s@]+")
_LIMITE_ECHECS = 5
_DUREE_BLOCAGE = 5 * 60
compte_desactive = Event[[tuple[int | None, int]]]()
enregistrer_ecoute_desactivation(lambda hotel_id, user_id: compte_desactive.emit((hotel_id, user_id)))


class IdentifiantsInvalides(ValueError):
    def __init__(self) -> None:
        super().__init__("Code PIN ou mot de passe incorrect.")


class ErreurCompte(ValueError):
    pass


class AccesUtilisateursRefuse(ErreurCompte):
    def __init__(self) -> None:
        super().__init__("Accès réservé aux administrateurs actifs.")


@dataclass(frozen=True)
class CompteUtilisateur:
    id: int
    nom: str
    email: str
    actif: bool
    est_admin: bool
    pin_configure: bool
    email_modifiable: bool = True
    est_super_admin: bool = False
    multi_hotels: bool = False


@contextmanager
def _ecriture_hotel(hotel_id: int | None = None) -> Iterator[Session]:
    cible = exiger_hotel_id() if hotel_id is None else int(hotel_id)
    with get_session_globale() as session:
        session.execute(text("SELECT id FROM hotel WHERE id = :hid FOR UPDATE"), {"hid": cible})
        yield session
        session.commit()


def _secret_pin(code: str) -> str | None:
    cle = os.environ.get("PIN_SECRET")
    if not cle:
        return None
    return hmac.digest(cle.encode(), b"ma-receptionniste:code-pin:v1\0" + code.encode(), "sha256").hex()


def _hacher_pin(code: str) -> str:
    if not _FORMAT_PIN.fullmatch(code):
        raise ErreurCompte("Le code PIN doit contenir exactement quatre chiffres de 0 à 9.")
    secret = _secret_pin(code)
    if secret is None:
        raise ErreurCompte("Configurez PIN_SECRET sur le serveur avant de définir un code PIN.")
    return hash_password(secret)


def _secret_valide(compte: User, adhesion: UtilisateurHotel, secret: str) -> bool:
    if adhesion.code_pin_hash is None:
        return verify_password(secret, compte.password_hash)
    if not _FORMAT_PIN.fullmatch(secret):
        return False
    secret_pin = _secret_pin(secret)
    return secret_pin is not None and verify_password(secret_pin, adhesion.code_pin_hash)


def verifier_blocage_login(client_cle: str, email: str) -> None:
    maintenant = time()
    cles = _cles_login(client_cle, email)
    if est_bloque_tentatives(cles, limite=_LIMITE_ECHECS, maintenant=maintenant):
        raise TentativesBloquees()


def enregistrer_echec_login(client_cle: str, email: str) -> None:
    enregistrer_echec_tentatives(_cles_login(client_cle, email), duree_blocage=_DUREE_BLOCAGE, maintenant=time())


def reinitialiser_echecs_login(client_cle: str, email: str) -> None:
    reinitialiser_tentatives(_cles_login(client_cle, email))


def _cles_login(client_cle: str, email: str) -> list[str]:
    h_client = hashlib.sha256(client_cle.encode()).hexdigest()
    h_email = hashlib.sha256(normalize_email(email).encode()).hexdigest()
    return [f"login:client:{h_client}", f"login:email:{h_email}"]


def verifier_releve(navigateur: str, user_id: int, secret: str) -> User:
    hotel_id = exiger_hotel_id()
    empreinte = hashlib.sha256(navigateur.encode()).hexdigest()
    id_valide = isinstance(user_id, int) and not isinstance(user_id, bool) and 0 < user_id <= 2**63 - 1
    verrou_cle = f"releve:cible:{hotel_id}:{user_id}" if id_valide else f"releve:nav:{hotel_id}:{empreinte}"

    with verrou_distribue(verrou_cle):
        maintenant = time()
        cles = [f"releve:nav:{hotel_id}:{empreinte}"]
        compte: User | None = None
        adhesion: UtilisateurHotel | None = None
        if id_valide:
            with get_session_globale() as session:
                compte = session.get(User, user_id)
                adhesion = session.get(UtilisateurHotel, (user_id, hotel_id))
                if (
                    compte is not None
                    and compte.actif
                    and adhesion is not None
                    and adhesion.actif
                ):
                    cles.append(f"releve:compte:{hotel_id}:{user_id}")
                    session.expunge(compte)
                    session.expunge(adhesion)
                else:
                    compte = None
                    adhesion = None

        if est_bloque_tentatives(cles, limite=_LIMITE_ECHECS, maintenant=maintenant):
            raise TentativesBloquees()

        if compte is not None and adhesion is not None and _secret_valide(compte, adhesion, secret):
            return compte

        enregistrer_echec_tentatives(cles, duree_blocage=_DUREE_BLOCAGE, maintenant=maintenant)
        raise IdentifiantsInvalides()


def _administrateur_courant() -> tuple[int, int]:
    compte = current_user()
    hotel_id = exiger_hotel_id()
    if compte is None or compte.id is None or not compte.actif:
        raise AccesUtilisateursRefuse()
    adhesion = adhesion_utilisateur(compte.id, hotel_id)
    if adhesion is None or not adhesion.actif or not adhesion.est_admin:
        raise AccesUtilisateursRefuse()
    return compte.id, hotel_id


def _valider_email(email: str) -> str:
    propre = normalize_email(email or "")
    if not _FORMAT_EMAIL.fullmatch(propre):
        raise ErreurCompte("L'adresse email est invalide.")
    return propre


@contextmanager
def _operation_administrateur(mot_de_passe_admin: str) -> Iterator[tuple[Session, int, User]]:
    administrateur_id, hotel_id = _administrateur_courant()
    with _ecriture_hotel(hotel_id) as session:
        admin = session.get(User, administrateur_id)
        adhesion = session.get(UtilisateurHotel, (administrateur_id, hotel_id))
        if admin is None or not admin.actif or adhesion is None or not adhesion.actif or not adhesion.est_admin:
            raise AccesUtilisateursRefuse()
        if not verify_password(mot_de_passe_admin, admin.password_hash):
            raise ErreurCompte("Votre mot de passe est incorrect.")
        yield session, hotel_id, admin


def _verifier_modification_email_autorisee(
    session: Session,
    admin: User,
    compte: User,
    hotel_id: int,
) -> None:
    if compte.id == admin.id or admin.est_super_admin:
        return
    if compte.est_super_admin:
        raise ErreurCompte("Impossible de modifier l'email d'un compte super-administrateur.")
    autres_hotels = set(
        session.exec(
            select(UtilisateurHotel.hotel_id).where(
                UtilisateurHotel.user_id == compte.id,
                UtilisateurHotel.hotel_id != hotel_id,
            )
        ).all()
    )
    if not autres_hotels:
        return
    hotels_administres = set(
        session.exec(
            select(UtilisateurHotel.hotel_id).where(
                UtilisateurHotel.user_id == admin.id,
                UtilisateurHotel.hotel_id.in_(autres_hotels),
                UtilisateurHotel.actif.is_(True),
                UtilisateurHotel.est_admin.is_(True),
            )
        ).all()
    )
    if not autres_hotels.issubset(hotels_administres):
        raise ErreurCompte("Impossible de modifier l'email d'un compte rattaché à un autre établissement.")


def lister_comptes() -> list[CompteUtilisateur]:
    administrateur_id, hotel_id = _administrateur_courant()
    with get_session_globale() as session:
        admin = session.get(User, administrateur_id)
        if admin is None:
            raise AccesUtilisateursRefuse()
        lignes = session.exec(
            select(User, UtilisateurHotel)
            .join(UtilisateurHotel, UtilisateurHotel.user_id == User.id)
            .where(UtilisateurHotel.hotel_id == hotel_id)
            .order_by(User.nom, User.email)
        ).all()
        autres_hotels_par_user: dict[int, set[int]] = {}
        hotels_administres: set[int] = set()
        if not admin.est_super_admin:
            cibles_ids = [
                compte.id
                for compte, _ in lignes
                if compte.id is not None and compte.id != administrateur_id and not compte.est_super_admin
            ]
            if cibles_ids:
                tous_autres_hotels: set[int] = set()
                for uid, autre_hid in session.exec(
                    select(UtilisateurHotel.user_id, UtilisateurHotel.hotel_id).where(
                        UtilisateurHotel.user_id.in_(cibles_ids),
                        UtilisateurHotel.hotel_id != hotel_id,
                    )
                ).all():
                    autres_hotels_par_user.setdefault(uid, set()).add(autre_hid)
                    tous_autres_hotels.add(autre_hid)
                if tous_autres_hotels:
                    hotels_administres = set(
                        session.exec(
                            select(UtilisateurHotel.hotel_id).where(
                                UtilisateurHotel.user_id == administrateur_id,
                                UtilisateurHotel.hotel_id.in_(tous_autres_hotels),
                                UtilisateurHotel.actif.is_(True),
                                UtilisateurHotel.est_admin.is_(True),
                            )
                        ).all()
                    )

        def _peut_modifier_email(compte: User) -> bool:
            if compte.id == administrateur_id or admin.est_super_admin:
                return True
            if compte.est_super_admin:
                return False
            autres = autres_hotels_par_user.get(compte.id)
            return not autres or autres.issubset(hotels_administres)

        user_ids = [compte.id for compte, _ in lignes if compte.id is not None]
        nb_hotels_par_user: dict[int, int] = {}
        if user_ids:
            nb_hotels_par_user = dict(
                session.exec(
                    select(UtilisateurHotel.user_id, func.count(UtilisateurHotel.hotel_id))
                    .where(UtilisateurHotel.user_id.in_(user_ids))
                    .group_by(UtilisateurHotel.user_id)
                ).all()
            )
        return [
            CompteUtilisateur(
                compte.id,
                compte.nom,
                compte.email,
                bool(compte.actif and adhesion.actif),
                bool(adhesion.est_admin),
                adhesion.code_pin_hash is not None,
                email_modifiable=_peut_modifier_email(compte),
                est_super_admin=bool(compte.est_super_admin),
                multi_hotels=nb_hotels_par_user.get(compte.id, 0) > 1,
            )
            for compte, adhesion in lignes
        ]


def ajouter_compte_dans_hotel(
    session: Session,
    hotel_id: int,
    email: str,
    nom: str,
    mot_de_passe: str,
    code_pin: str = "",
    *,
    est_admin: bool = False,
) -> User:
    nom = nom.strip()
    if not nom:
        raise ErreurCompte("Le nom est obligatoire.")
    email = _valider_email(email)
    if len(mot_de_passe) < MIN_PASSWORD_LENGTH:
        raise ErreurCompte(f"Le mot de passe doit contenir au moins {MIN_PASSWORD_LENGTH} caractères.")
    if session.exec(select(User.id).where(User.email == email)).first() is not None:
        raise ErreurCompte("Un compte existe déjà avec cet email.")
    code_pin_hash = _hacher_pin(code_pin) if code_pin else None
    utilisateur = User(
        email=email,
        nom=nom,
        password_hash=hash_password(mot_de_passe),
    )
    session.add(utilisateur)
    session.flush()
    session.add(
        UtilisateurHotel(
            user_id=utilisateur.id,
            hotel_id=hotel_id,
            est_admin=est_admin,
            actif=True,
            code_pin_hash=code_pin_hash,
        )
    )
    return utilisateur


def creer_compte(email: str, nom: str, mot_de_passe: str, code_pin: str, *, mot_de_passe_admin: str) -> None:
    with _operation_administrateur(mot_de_passe_admin) as (session, hotel_id, _):
        ajouter_compte_dans_hotel(session, hotel_id, email, nom, mot_de_passe, code_pin)


def _adhesion_existante(session: Session, user_id: int, hotel_id: int) -> tuple[User, UtilisateurHotel]:
    compte = session.get(User, user_id)
    adhesion = session.get(UtilisateurHotel, (user_id, hotel_id))
    if compte is None or adhesion is None:
        raise ErreurCompte("Ce compte n'existe plus.")
    return compte, adhesion


def modifier_email(user_id: int, nouvel_email: str, *, mot_de_passe_admin: str) -> None:
    """Modifie l'email d'un utilisateur rattaché à l'établissement courant."""
    with _operation_administrateur(mot_de_passe_admin) as (session, hotel_id, admin):
        compte, _ = _adhesion_existante(session, user_id, hotel_id)
        _verifier_modification_email_autorisee(session, admin, compte, hotel_id)
        email = _valider_email(nouvel_email)
        if compte.email == email:
            return
        if session.exec(select(User.id).where(User.email == email, User.id != user_id)).first() is not None:
            raise ErreurCompte("Un compte existe déjà avec cet email.")
        compte.email = email
        try:
            session.flush()
        except IntegrityError as erreur:
            session.rollback()
            if est_violation_unicite(erreur):
                raise ErreurCompte("Un compte existe déjà avec cet email.") from erreur
            raise
        if compte.id is not None:
            revoquer_jetons_reinitialisation(session, compte.id)


def modifier_pin(user_id: int, code_pin: str | None, *, mot_de_passe_admin: str) -> None:
    with _operation_administrateur(mot_de_passe_admin) as (session, hotel_id, _):
        _, adhesion = _adhesion_existante(session, user_id, hotel_id)
        adhesion.code_pin_hash = None if code_pin is None else _hacher_pin(code_pin)


def definir_compte_actif(user_id: int, actif: bool, *, mot_de_passe_admin: str) -> None:
    with _operation_administrateur(mot_de_passe_admin) as (session, hotel_id, _):
        _, adhesion = _adhesion_existante(session, user_id, hotel_id)
        if not actif and adhesion.actif and adhesion.est_admin:
            autre_admin = (
                select(UtilisateurHotel.user_id)
                .join(User, User.id == UtilisateurHotel.user_id)
                .where(
                    UtilisateurHotel.hotel_id == hotel_id,
                    UtilisateurHotel.actif.is_(True),
                    UtilisateurHotel.est_admin.is_(True),
                    User.actif.is_(True),
                    UtilisateurHotel.user_id != user_id,
                )
            )
            if session.exec(autre_admin).first() is None:
                raise ErreurCompte("Au moins un administrateur doit rester actif.")
        adhesion.actif = actif
    if not actif:
        publier_desactivation_compte(hotel_id, user_id)


def promouvoir_administrateur(user_id: int, *, mot_de_passe_admin: str) -> None:
    """Donne le rôle administrateur à un utilisateur actif de l'établissement courant."""
    with _operation_administrateur(mot_de_passe_admin) as (session, hotel_id, _):
        compte, adhesion = _adhesion_existante(session, user_id, hotel_id)
        if not compte.actif or not adhesion.actif:
            raise ErreurCompte("Ce compte est inactif.")
        adhesion.est_admin = True


def reinitialiser_mot_de_passe_par_admin(
    user_id: int,
    *,
    envoyer_email: bool,
    mot_de_passe_admin: str,
) -> ResultatEmissionReinitialisation:
    with _operation_administrateur(mot_de_passe_admin) as (session, hotel_id, admin):
        compte, adhesion = _adhesion_existante(session, user_id, hotel_id)
        if not compte.actif or not adhesion.actif:
            raise ErreurCompte("Ce compte est inactif.")
        if compte.est_super_admin and not admin.est_super_admin:
            raise ErreurCompte("Seul un super-administrateur peut réinitialiser ce compte.")
        nb_hotels = session.exec(
            select(func.count(UtilisateurHotel.hotel_id)).where(UtilisateurHotel.user_id == user_id)
        ).one()
        multi_hotels = nb_hotels > 1
        if multi_hotels and not envoyer_email:
            raise ErreurCompte("Ce compte appartient à plusieurs hôtels : seul l'envoi par e-mail est autorisé.")
        admin_id = admin.id

    try:
        resultat = creer_reinitialisation_utilisateur(
            user_id,
            initie_par_user_id=admin_id,
            origine="admin_hotel",
            envoyer_email=envoyer_email,
        )
    except (ErreurReinitialisation, ErreurEnvoiEmail, ErreurConfigurationEmail) as erreur:
        raise ErreurCompte(str(erreur)) from erreur

    if multi_hotels:
        return replace(resultat, lien="")
    return resultat


def _promouvoir_administrateur(email: str, hotel_slug: str | None = None) -> None:
    with get_session_globale() as session:
        compte = session.exec(
            select(User).where(User.email == normalize_email(email), User.actif.is_(True))
        ).one_or_none()
        if compte is None:
            raise ErreurCompte("Aucun compte actif ne correspond à cet email.")
        requete = select(UtilisateurHotel).where(
            UtilisateurHotel.user_id == compte.id,
            UtilisateurHotel.actif.is_(True),
        )
        if hotel_slug:
            hotel = session.exec(select(Hotel).where(Hotel.slug == hotel_slug)).one_or_none()
            if hotel is None:
                raise ErreurCompte(f"Aucun hôtel ne correspond au slug '{hotel_slug}'.")
            requete = requete.where(UtilisateurHotel.hotel_id == hotel.id)
        adhesions = list(session.exec(requete).all())
        if not adhesions:
            raise ErreurCompte("Ce compte n'est rattaché à aucun hôtel correspondant.")
        if len(adhesions) > 1 and not hotel_slug:
            raise ErreurCompte("Ce compte appartient à plusieurs hôtels : précisez --hotel <slug>.")
        adhesions[0].est_admin = True
        session.commit()


def _creer_super_admin_cli(email: str, nom: str, mot_de_passe: str) -> User:
    nom = nom.strip()
    if not nom:
        raise ErreurCompte("Le nom est obligatoire.")
    email = _valider_email(email)
    if len(mot_de_passe) < MIN_PASSWORD_LENGTH:
        raise ErreurCompte(f"Le mot de passe doit contenir au moins {MIN_PASSWORD_LENGTH} caractères.")
    with get_session_globale() as session:
        existant = session.exec(select(User).where(User.email == email)).first()
        if existant is not None:
            raise ErreurCompte("Un compte existe déjà avec cet email.")
        utilisateur = User(
            email=email,
            nom=nom,
            password_hash=hash_password(mot_de_passe),
            actif=True,
            est_super_admin=True,
        )
        session.add(utilisateur)
        session.commit()
        session.refresh(utilisateur)
        session.expunge(utilisateur)
        return utilisateur


def _bootstrap_env() -> None:
    from ma_receptionniste.administration import initialiser_hotel_template

    email = (os.environ.get("SUPER_ADMIN_EMAIL") or "").strip()
    mot_de_passe = os.environ.get("SUPER_ADMIN_PASSWORD") or ""
    nom = (os.environ.get("SUPER_ADMIN_NOM") or "Super Admin").strip() or "Super Admin"
    init_template = (os.environ.get("INIT_TEMPLATE_HOTEL") or "1").strip().lower() not in {"0", "false", "non", "off"}

    super_admin_id: int | None = None
    if email:
        with get_session_globale() as session:
            existant = session.exec(select(User).where(User.email == normalize_email(email))).first()
            if existant is not None:
                if not existant.est_super_admin:
                    existant.est_super_admin = True
                    session.commit()
                super_admin_id = existant.id
        if super_admin_id is None:
            if not mot_de_passe:
                raise ErreurCompte("Définissez SUPER_ADMIN_PASSWORD pour créer le super-admin initial.")
            super_admin_id = _creer_super_admin_cli(email, nom, mot_de_passe).id
            print(f"Super-admin créé : {normalize_email(email)}")

    if init_template:
        template = initialiser_hotel_template(super_admin_id=super_admin_id, copier_storage=False)
        print(f"Hôtel template prêt : {template.nom} (slug={template.slug})")


def _demander_mot_de_passe(invite: str) -> str:
    mot_de_passe = getpass(f"{invite} : ")
    if mot_de_passe != getpass("Confirmez le mot de passe : "):
        raise ErreurCompte("Les mots de passe ne correspondent pas.")
    return mot_de_passe


def main() -> None:
    from ma_receptionniste.administration import (
        ErreurAdministration,
        creer_hotel_avec_admin,
        initialiser_hotel_template,
        lister_hotels_admin,
        trouver_hotel_par_slug,
    )

    parser = argparse.ArgumentParser(description="Administration CLI de Ma Réceptionniste.")
    commandes = parser.add_subparsers(dest="commande", required=True)

    p_super = commandes.add_parser("creer-super-admin", help="Créer un compte super-administrateur plateforme.")
    p_super.add_argument("email")
    p_super.add_argument("nom")

    p_tpl = commandes.add_parser("initialiser-template", help="Créer ou vérifier l'hôtel template pré-rempli.")
    p_tpl.add_argument("--slug", default="template")
    p_tpl.add_argument("--nom", default="Hôtel Modèle")

    p_hotel = commandes.add_parser("creer-hotel", help="Créer un nouvel hôtel et son compte hôtelier admin.")
    p_hotel.add_argument("nom")
    p_hotel.add_argument("slug")
    p_hotel.add_argument("--admin-email", required=True)
    p_hotel.add_argument("--admin-nom", required=True)
    p_hotel.add_argument("--template", default=None, help="Slug de l'hôtel template à cloner")

    commandes.add_parser("lister-hotels", help="Lister les hôtels enregistrés.")

    p_promo = commandes.add_parser("promouvoir", help="Donner le rôle administrateur hôtel à un compte actif.")
    p_promo.add_argument("email")
    p_promo.add_argument("--hotel", default=None, help="Slug de l'hôtel")

    commandes.add_parser("bootstrap-env", help="Initialisation idempotente depuis les variables d'environnement.")

    p_reset = commandes.add_parser(
        "reinitialiser-mot-de-passe",
        help="Réinitialiser le mot de passe d'un compte ou générer un lien temporaire.",
    )
    p_reset.add_argument("email")
    groupe_reset = p_reset.add_mutually_exclusive_group()
    groupe_reset.add_argument(
        "--lien",
        action="store_true",
        help="Générer un lien temporaire à usage unique sans modifier le mot de passe immédiatement.",
    )
    groupe_reset.add_argument(
        "--envoyer-email",
        action="store_true",
        help="Envoyer un lien temporaire de réinitialisation par e-mail via SMTP.",
    )

    arguments = parser.parse_args()
    try:
        if arguments.commande == "creer-super-admin":
            mot_de_passe = _demander_mot_de_passe("Mot de passe du super-administrateur")
            _creer_super_admin_cli(arguments.email, arguments.nom, mot_de_passe)
            print("Super-administrateur enregistré.")
        elif arguments.commande == "initialiser-template":
            hotel = initialiser_hotel_template(slug=arguments.slug, nom=arguments.nom, copier_storage=False)
            print(f"Hôtel template prêt : {hotel.nom} (slug={hotel.slug}, uuid={hotel.uuid}).")
        elif arguments.commande == "creer-hotel":
            mot_de_passe = _demander_mot_de_passe("Mot de passe de l'hôtelier admin")
            template_id = None
            if arguments.template:
                tpl = trouver_hotel_par_slug(arguments.template)
                if tpl is None:
                    raise ErreurCompte(f"Hôtel template introuvable : {arguments.template}")
                template_id = tpl.id
            resultat = creer_hotel_avec_admin(
                nom=arguments.nom,
                slug=arguments.slug,
                admin_email=arguments.admin_email,
                admin_nom=arguments.admin_nom,
                admin_mot_de_passe=mot_de_passe,
                template_hotel_id=template_id,
                verifier_droits=False,
                copier_storage=False,
            )
            print(f"Hôtel créé : {resultat.hotel.nom} (slug={resultat.hotel.slug}, admin={resultat.admin.email}).")
        elif arguments.commande == "lister-hotels":
            for h in lister_hotels_admin(verifier_droits=False):
                etiquettes = [
                    "actif" if h.actif else "inactif",
                    *(["template"] if h.est_template else []),
                ]
                print(f"{h.id}\t{h.slug}\t{h.nom}\t[{', '.join(etiquettes)}]\t{h.nb_utilisateurs} utilisateur(s)")
        elif arguments.commande == "promouvoir":
            _promouvoir_administrateur(arguments.email, arguments.hotel)
            print("Compte administrateur enregistré.")
        elif arguments.commande == "bootstrap-env":
            _bootstrap_env()
        elif arguments.commande == "reinitialiser-mot-de-passe":
            email_cible = normalize_email(arguments.email)
            with get_session_globale() as session:
                compte = session.exec(
                    select(User).where(User.email == email_cible, User.actif.is_(True))
                ).first()
                if compte is None or compte.id is None:
                    raise ErreurCompte("Aucun compte actif ne correspond à cet email.")
                compte_id = compte.id
            if arguments.lien or arguments.envoyer_email:
                resultat = creer_reinitialisation_utilisateur(
                    compte_id,
                    initie_par_user_id=None,
                    origine="cli",
                    envoyer_email=bool(arguments.envoyer_email),
                )
                if arguments.lien:
                    print(f"Lien temporaire (valable {resultat.duree_minutes} minutes) :\n{resultat.lien}")
                elif resultat.email_envoye:
                    print(f"E-mail de réinitialisation envoyé à {resultat.email}.")
                else:
                    print(
                        f"SMTP non configuré ; lien temporaire (valable {resultat.duree_minutes} minutes) :\n"
                        f"{resultat.lien}"
                    )
            else:
                mot_de_passe = _demander_mot_de_passe("Nouveau mot de passe")
                forcer_mot_de_passe_utilisateur(email_cible, mot_de_passe)
                print(f"Mot de passe mis à jour pour {email_cible}.")
    except (
        ErreurCompte,
        ErreurAdministration,
        ErreurReinitialisation,
        ErreurEnvoiEmail,
        ErreurConfigurationEmail,
    ) as erreur:
        parser.exit(1, f"{erreur}\n")


if __name__ == "__main__":
    main()
