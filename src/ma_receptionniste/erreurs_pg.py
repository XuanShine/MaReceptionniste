from sqlalchemy.exc import IntegrityError


def sqlstate(erreur: IntegrityError) -> str | None:
    return getattr(erreur.orig, "sqlstate", None)


def nom_contrainte(erreur: IntegrityError) -> str:
    diag = getattr(getattr(erreur, "orig", None), "diag", None)
    return getattr(diag, "constraint_name", None) or ""


def est_violation_unicite(erreur: IntegrityError) -> bool:
    return sqlstate(erreur) == "23505"


def est_violation_cle_etrangere(erreur: IntegrityError) -> bool:
    return sqlstate(erreur) == "23503"
