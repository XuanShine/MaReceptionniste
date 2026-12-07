import argparse
import hashlib
import hmac
import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from getpass import getpass
from time import time

from nicegui import Event
from sqlalchemy import delete
from sqlmodel import Session, select

from ma_receptionniste.auth import MIN_PASSWORD_LENGTH, current_user, hash_password, normalize_email, verify_password
from ma_receptionniste.db import create_db_and_tables, get_session
from ma_receptionniste.models import TentativesReleve, User

_FORMAT_PIN = re.compile(r"[0-9]{4}")
_LIMITE_ECHECS = 5
_DUREE_BLOCAGE = 5 * 60
compte_desactive = Event[[int]]()


class IdentifiantsInvalides(ValueError):
    def __init__(self) -> None:
        super().__init__("Code PIN ou mot de passe incorrect.")


class TentativesBloquees(ValueError):
    def __init__(self) -> None:
        super().__init__("Trop de tentatives. Patientez jusqu’à cinq minutes avant de réessayer.")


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


@contextmanager
def _ecriture() -> Iterator[Session]:
    with get_session() as session:
        session.connection().exec_driver_sql("BEGIN IMMEDIATE")
        yield session
        session.commit()


def _secret_pin(code: str) -> str | None:
    cle = os.environ.get("STORAGE_SECRET")
    if not cle:
        return None
    return hmac.digest(cle.encode(), b"ma-receptionniste:code-pin:v1\0" + code.encode(), "sha256").hex()


def _hacher_pin(code: str) -> str:
    if not _FORMAT_PIN.fullmatch(code):
        raise ErreurCompte("Le code PIN doit contenir exactement quatre chiffres de 0 à 9.")
    secret = _secret_pin(code)
    if secret is None:
        raise ErreurCompte("Configurez STORAGE_SECRET sur le serveur avant de définir un code PIN.")
    return hash_password(secret)


def _secret_valide(compte: User, secret: str) -> bool:
    if compte.code_pin_hash is None:
        return verify_password(secret, compte.password_hash)
    if not _FORMAT_PIN.fullmatch(secret):
        return False
    secret_pin = _secret_pin(secret)
    return secret_pin is not None and verify_password(secret_pin, compte.code_pin_hash)


def verifier_releve(navigateur: str, user_id: int, secret: str) -> User:
    with _ecriture() as session:
        maintenant = time()
        expirees = (
            select(TentativesReleve.cle)
            .where(TentativesReleve.expire_le <= maintenant)
            .order_by(TentativesReleve.expire_le)
            .limit(100)
        )
        session.execute(
            delete(TentativesReleve)
            .where(TentativesReleve.cle.in_(expirees))
            .execution_options(synchronize_session=False)
        )

        empreinte = hashlib.sha256(navigateur.encode()).hexdigest()
        cles = [f"navigateur:{empreinte}"]
        compte = session.get(User, user_id) if 0 < user_id <= 2**63 - 1 else None
        if compte is not None and compte.actif:
            cles.append(f"compte:{user_id}")

        compteurs = []
        for cle in cles:
            compteur = session.get(TentativesReleve, cle)
            if compteur is None:
                compteur = TentativesReleve(cle=cle, expire_le=maintenant)
            elif compteur.expire_le <= maintenant:
                compteur.echecs = 0
            if compteur.echecs >= _LIMITE_ECHECS:
                raise TentativesBloquees()
            compteurs.append(compteur)

        if compte is not None and compte.actif and _secret_valide(compte, secret):
            session.expunge(compte)
            return compte

        for compteur in compteurs:
            compteur.echecs += 1
            compteur.expire_le = maintenant + _DUREE_BLOCAGE
            session.add(compteur)
    raise IdentifiantsInvalides()


def _administrateur_courant() -> int:
    compte = current_user()
    if compte is None or compte.id is None or not compte.actif or not compte.est_admin:
        raise AccesUtilisateursRefuse()
    return compte.id


@contextmanager
def _operation_administrateur(mot_de_passe_admin: str) -> Iterator[Session]:
    administrateur_id = _administrateur_courant()
    with _ecriture() as session:
        admin = session.get(User, administrateur_id)
        if admin is None or not admin.actif or not admin.est_admin:
            raise AccesUtilisateursRefuse()
        if not verify_password(mot_de_passe_admin, admin.password_hash):
            raise ErreurCompte("Votre mot de passe est incorrect.")
        yield session


def lister_comptes() -> list[CompteUtilisateur]:
    _administrateur_courant()
    with get_session() as session:
        return [
            CompteUtilisateur(
                compte.id, compte.nom, compte.email, compte.actif, compte.est_admin, compte.code_pin_hash is not None
            )
            for compte in session.exec(select(User).order_by(User.nom, User.email))
        ]


def _ajouter_compte(
    session: Session, email: str, nom: str, mot_de_passe: str, code_pin: str = "", *, est_admin: bool = False
) -> None:
    email = normalize_email(email)
    nom = nom.strip()
    if not nom:
        raise ErreurCompte("Le nom est obligatoire.")
    if not re.fullmatch(r"[^\s@]+@[^\s@]+", email):
        raise ErreurCompte("L'adresse email est invalide.")
    if len(mot_de_passe) < MIN_PASSWORD_LENGTH:
        raise ErreurCompte(f"Le mot de passe doit contenir au moins {MIN_PASSWORD_LENGTH} caractères.")
    if session.exec(select(User.id).where(User.email == email)).first() is not None:
        raise ErreurCompte("Un compte existe déjà avec cet email.")
    code_pin_hash = _hacher_pin(code_pin) if code_pin else None
    session.add(
        User(
            email=email,
            nom=nom,
            password_hash=hash_password(mot_de_passe),
            code_pin_hash=code_pin_hash,
            est_admin=est_admin,
        )
    )


def creer_compte(email: str, nom: str, mot_de_passe: str, code_pin: str, *, mot_de_passe_admin: str) -> None:
    with _operation_administrateur(mot_de_passe_admin) as session:
        _ajouter_compte(session, email, nom, mot_de_passe, code_pin)


def _compte_existant(session: Session, user_id: int) -> User:
    compte = session.get(User, user_id)
    if compte is None:
        raise ErreurCompte("Ce compte n'existe plus.")
    return compte


def modifier_pin(user_id: int, code_pin: str | None, *, mot_de_passe_admin: str) -> None:
    with _operation_administrateur(mot_de_passe_admin) as session:
        compte = _compte_existant(session, user_id)
        compte.code_pin_hash = None if code_pin is None else _hacher_pin(code_pin)


def definir_compte_actif(user_id: int, actif: bool, *, mot_de_passe_admin: str) -> None:
    with _operation_administrateur(mot_de_passe_admin) as session:
        compte = _compte_existant(session, user_id)
        if not actif and compte.actif and compte.est_admin:
            autre_admin = select(User.id).where(User.actif, User.est_admin, User.id != user_id)
            if session.exec(autre_admin).first() is None:
                raise ErreurCompte("Au moins un administrateur doit rester actif.")
        compte.actif = actif
    if not actif:
        compte_desactive.emit(user_id)


def _promouvoir_administrateur(email: str) -> None:
    with _ecriture() as session:
        compte = session.exec(select(User).where(User.email == normalize_email(email), User.actif)).one_or_none()
        if compte is None:
            raise ErreurCompte("Aucun compte actif ne correspond à cet email.")
        compte.est_admin = True


def _creer_premier_administrateur(email: str, nom: str, mot_de_passe: str) -> None:
    with _ecriture() as session:
        if session.exec(select(User.id).limit(1)).first() is not None:
            raise ErreurCompte("La base contient déjà des comptes. Utilisez la commande promouvoir.")
        _ajouter_compte(session, email, nom, mot_de_passe, est_admin=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Initialiser un administrateur de Ma Réceptionniste.")
    commandes = parser.add_subparsers(dest="commande", required=True)
    promouvoir = commandes.add_parser("promouvoir", help="Donner le rôle administrateur à un compte actif.")
    promouvoir.add_argument("email")
    creer = commandes.add_parser("creer", help="Créer le premier administrateur dans une base sans comptes.")
    creer.add_argument("email")
    creer.add_argument("nom")
    arguments = parser.parse_args()

    try:
        if arguments.commande == "promouvoir":
            create_db_and_tables()
            _promouvoir_administrateur(arguments.email)
        else:
            mot_de_passe = getpass("Mot de passe du premier administrateur : ")
            if mot_de_passe != getpass("Confirmez le mot de passe : "):
                raise ErreurCompte("Les mots de passe ne correspondent pas.")
            create_db_and_tables()
            _creer_premier_administrateur(arguments.email, arguments.nom, mot_de_passe)
    except ErreurCompte as erreur:
        parser.exit(1, f"{erreur}\n")
    print("Compte administrateur enregistré.")


if __name__ == "__main__":
    main()
