from uuid import uuid4

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from ma_receptionniste.db import get_session
from ma_receptionniste.models import LIBELLES_MODES_PAR_DEFAUT, ModePaiement


class ModePaiementInvalide(ValueError):
    """Un mode de paiement est introuvable ou son libellé est invalide."""


def modes_en_session(session: Session) -> list[ModePaiement]:
    return list(session.exec(select(ModePaiement).order_by(ModePaiement.cle_libelle)))


def lister_modes_paiement() -> list[ModePaiement]:
    with get_session() as session:
        return modes_en_session(session)


def libelles_modes(modes: list[ModePaiement]) -> dict[str, str]:
    return {**LIBELLES_MODES_PAR_DEFAUT, **{mode.code: mode.libelle for mode in modes}}


def enregistrer_mode_paiement(libelle: str, *, code: str | None = None, ota: bool | None = None) -> None:
    propre = " ".join(libelle.split())
    if not propre:
        raise ModePaiementInvalide("Le libellé est obligatoire")
    cle = propre.casefold()
    with get_session() as session:
        if code is None:
            mode = ModePaiement(code=uuid4().hex, libelle=propre, cle_libelle=cle)
        else:
            mode = _exiger_mode(session, code)
            mode.libelle = propre
            mode.cle_libelle = cle
        if ota is not None:
            mode.ota = ota
        session.add(mode)
        try:
            session.commit()
        except IntegrityError as erreur:
            if getattr(erreur.orig, "sqlite_errorname", None) == "SQLITE_CONSTRAINT_UNIQUE":
                raise ModePaiementInvalide("Ce mode de paiement existe déjà") from erreur
            raise


def definir_mode_paiement_actif(code: str, actif: bool) -> None:
    with get_session() as session:
        _exiger_mode(session, code).actif = actif
        session.commit()


def _exiger_mode(session: Session, code: str) -> ModePaiement:
    mode = session.get(ModePaiement, code)
    if mode is None:
        raise ModePaiementInvalide("Ce mode de paiement est introuvable")
    return mode
