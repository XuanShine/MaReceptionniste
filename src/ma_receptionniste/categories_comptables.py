"""Catégories comptables : regroupent les produits d'un même taux de TVA dans les recettes."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, func, select

from ma_receptionniste.db import get_session
from ma_receptionniste.erreurs_pg import est_violation_cle_etrangere, est_violation_unicite
from ma_receptionniste.facturation import TAUX_TVA_POUR_MILLE
from ma_receptionniste.models import CategorieComptable, Produit


class CategorieComptableInvalide(ValueError):
    """Une catégorie comptable est refusée."""


@dataclass(frozen=True)
class LigneCategorieComptable:
    id: int
    nom: str
    taux_tva_pour_mille: int
    nb_produits: int


def _exiger_nom(nom: str | None) -> str:
    propre = " ".join((nom or "").split())
    if not propre:
        raise CategorieComptableInvalide("Le nom de la catégorie est obligatoire")
    return propre


def _exiger_taux(taux: int) -> int:
    if isinstance(taux, bool) or not isinstance(taux, int) or taux not in TAUX_TVA_POUR_MILLE:
        raise CategorieComptableInvalide("Le taux de TVA n'est pas reconnu")
    return taux


def _verifier_nom_libre(session: Session, nom: str, sauf: int | None = None) -> None:
    for identifiant, existant in session.exec(select(CategorieComptable.id, CategorieComptable.nom)).all():
        if identifiant != sauf and existant.casefold() == nom.casefold():
            raise CategorieComptableInvalide("Cette catégorie existe déjà")


def _commit(session: Session) -> None:
    try:
        session.commit()
    except IntegrityError as erreur:
        session.rollback()
        if est_violation_unicite(erreur):
            raise CategorieComptableInvalide("Cette catégorie existe déjà") from erreur
        raise


def lister_categories_comptables() -> list[LigneCategorieComptable]:
    with get_session() as session:
        lignes = session.exec(
            select(
                CategorieComptable.id,
                CategorieComptable.nom,
                CategorieComptable.taux_tva_pour_mille,
                func.count(Produit.id),
            )
            .outerjoin(Produit, Produit.categorie_comptable_id == CategorieComptable.id)
            .group_by(CategorieComptable.id)
        ).all()
    return sorted((LigneCategorieComptable(*ligne) for ligne in lignes), key=lambda c: (c.nom.casefold(), c.id))


def creer_categorie_comptable(nom: str, taux_tva_pour_mille: int) -> int:
    propre = _exiger_nom(nom)
    taux = _exiger_taux(taux_tva_pour_mille)
    with get_session() as session:
        _verifier_nom_libre(session, propre)
        categorie = CategorieComptable(nom=propre, taux_tva_pour_mille=taux)
        session.add(categorie)
        _commit(session)
        return categorie.id


def modifier_categorie_comptable(categorie_id: int, nom: str, taux_tva_pour_mille: int) -> bool:
    """Un nouveau taux s'applique aussi aux produits de la catégorie, par la clé étrangère (ON UPDATE CASCADE)."""
    propre = _exiger_nom(nom)
    taux = _exiger_taux(taux_tva_pour_mille)
    with get_session() as session:
        categorie = session.get(CategorieComptable, categorie_id)
        if categorie is None:
            raise CategorieComptableInvalide("Cette catégorie est introuvable")
        if (categorie.nom, categorie.taux_tva_pour_mille) == (propre, taux):
            return False
        _verifier_nom_libre(session, propre, sauf=categorie_id)
        categorie.nom = propre
        categorie.taux_tva_pour_mille = taux
        session.add(categorie)
        _commit(session)
        return True


def supprimer_categorie_comptable(categorie_id: int) -> None:
    with get_session() as session:
        categorie = session.get(CategorieComptable, categorie_id)
        if categorie is None:
            raise CategorieComptableInvalide("Cette catégorie est introuvable")
        session.delete(categorie)
        try:
            session.commit()
        except IntegrityError as erreur:
            session.rollback()
            if est_violation_cle_etrangere(erreur):
                raise CategorieComptableInvalide(
                    "Des produits utilisent cette catégorie : retirez-les avant de la supprimer"
                ) from erreur
            raise
