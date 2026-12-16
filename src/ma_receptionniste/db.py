import logging
import os
from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import Engine, event, text
from sqlalchemy.dialects.postgresql import insert
from sqlmodel import Session, create_engine

from ma_receptionniste.cache_redis import incrementer_version_planning
from ma_receptionniste.models import (
    COULEURS_IMPORTANCE_PAR_DEFAUT,
    LIBELLES_MODES_PAR_DEFAUT,
    TABLES_MULTI_TENANT_SET,
    CompteurFacture,
    CouleurImportance,
    Historique,
    Hotel,
    IdentiteFacturation,
    ModeCalculTaxeSejour,
    ModePaiement,
    ModeReglement,
    ParametresPlanning,
    TaxeSejour,
)
from ma_receptionniste.tenant import (
    HotelContexteManquant,
    ViolationIsolationHotel,
    acteur_api_courant,
    exiger_hotel_id,
    hotel_id_courant,
)

logger = logging.getLogger(__name__)

_TABLES_PLANNING_CACHE = frozenset(
    {
        "chambre",
        "type_chambre",
        "sejour",
        "reservation",
        "client",
        "reglement",
        "consommation",
        "consommationdate",
        "taxe_sejour",
        "sejour_taxe_sejour",
        "sejour_taxe_sejour_date",
        "etiquette",
        "sejour_etiquette",
        "evenement",
        "evenement_chambre",
        "couleur_importance",
        "parametres_planning",
        "produit",
    }
)

DATABASE_URL = os.environ.get(
    "DATABASE_URL",
    "postgresql+psycopg://app_runtime:dev-runtime@127.0.0.1:5432/ma_receptionniste",
)


def creer_moteur(url: str | None = None) -> Engine:
    cible = url or DATABASE_URL
    return create_engine(
        cible,
        echo=os.environ.get("SQL_ECHO") == "1",
        pool_pre_ping=True,
        pool_size=int(os.environ.get("DB_POOL_SIZE", "10")),
        max_overflow=int(os.environ.get("DB_MAX_OVERFLOW", "20")),
        pool_recycle=1800,
    )


engine = creer_moteur()


@event.listens_for(Session, "after_begin")
def _appliquer_contexte_rls(session: Session, transaction, connection) -> None:
    del transaction
    if session.info.get("global_session"):
        connection.execute(text("SELECT set_config('app.current_hotel_id', '', true)"))
        return
    hid = session.info.get("hotel_id")
    if hid is None:
        hid = hotel_id_courant()
    valeur = "" if hid is None else str(int(hid))
    connection.execute(text("SELECT set_config('app.current_hotel_id', :hid, true)"), {"hid": valeur})


@event.listens_for(Session, "before_flush")
def _verifier_et_injecter_hotel_id(session: Session, flush_context, instances) -> None:
    del flush_context, instances
    if session.info.get("global_session"):
        autorise = bool(session.info.get("allow_explicit_hotel_id"))
        for obj in (*session.new, *session.dirty):
            nom_table = getattr(obj.__class__, "__tablename__", None)
            if nom_table in TABLES_MULTI_TENANT_SET:
                if not autorise:
                    raise ViolationIsolationHotel(f"Écriture interdite sur {nom_table} depuis une session globale.")
                if getattr(obj, "hotel_id", None) is None:
                    raise ViolationIsolationHotel(f"hotel_id manquant sur {nom_table} lors du provisioning.")
        _marquer_invalidation_planning_flush(session, None)
        return

    hid = session.info.get("hotel_id")
    if hid is None:
        hid = hotel_id_courant()
    for obj in session.new:
        nom_table = getattr(obj.__class__, "__tablename__", None)
        if nom_table not in TABLES_MULTI_TENANT_SET:
            continue
        if hid is None:
            raise HotelContexteManquant(f"Contexte hôtel requis pour insérer dans {nom_table}.")
        actuel = getattr(obj, "hotel_id", None)
        if actuel is None:
            obj.hotel_id = hid
        elif actuel != hid:
            raise ViolationIsolationHotel(
                f"Violation d'isolation sur {nom_table} : hotel_id={actuel} != contexte={hid}."
            )
        if isinstance(obj, Historique) and obj.user_id is None and obj.cle_api_id is None and obj.auteur_api is None:
            acteur = acteur_api_courant()
            if acteur is not None:
                obj.cle_api_id = acteur.cle_api_id
                obj.auteur_api = acteur.nom[:120]
    for obj in session.dirty:
        nom_table = getattr(obj.__class__, "__tablename__", None)
        if nom_table not in TABLES_MULTI_TENANT_SET or not session.is_modified(obj, include_collections=False):
            continue
        if hid is None:
            raise HotelContexteManquant(f"Contexte hôtel requis pour modifier {nom_table}.")
        actuel = getattr(obj, "hotel_id", None)
        if actuel != hid:
            raise ViolationIsolationHotel(
                f"Violation d'isolation sur {nom_table} : hotel_id={actuel} != contexte={hid}."
            )
    _marquer_invalidation_planning_flush(session, hid)


def _marquer_hotel_planning(session: Session, hotel_id: int | None) -> None:
    if hotel_id is not None:
        session.info.setdefault("_planning_invalidation_hotels", set()).add(int(hotel_id))


def _marquer_invalidation_planning_flush(session: Session, hid: int | None) -> None:
    for obj in session.new:
        nom_table = getattr(obj.__class__, "__tablename__", None)
        if nom_table in _TABLES_PLANNING_CACHE:
            _marquer_hotel_planning(session, getattr(obj, "hotel_id", None) or hid)
    for obj in session.dirty:
        nom_table = getattr(obj.__class__, "__tablename__", None)
        if nom_table in _TABLES_PLANNING_CACHE and session.is_modified(obj, include_collections=False):
            _marquer_hotel_planning(session, getattr(obj, "hotel_id", None) or hid)
    for obj in session.deleted:
        nom_table = getattr(obj.__class__, "__tablename__", None)
        if nom_table in _TABLES_PLANNING_CACHE:
            _marquer_hotel_planning(session, getattr(obj, "hotel_id", None) or hid)


@event.listens_for(Session, "do_orm_execute")
def _surveiller_ecritures_core_planning(orm_execute_state) -> None:
    if not (orm_execute_state.is_insert or orm_execute_state.is_update or orm_execute_state.is_delete):
        return
    table = getattr(orm_execute_state.statement, "table", None)
    if table is None and orm_execute_state.bind_mapper is not None:
        table = orm_execute_state.bind_mapper.local_table
    nom_table = getattr(table, "name", None)
    if nom_table not in _TABLES_PLANNING_CACHE:
        return
    session = orm_execute_state.session
    hid = session.info.get("hotel_id")
    if hid is None:
        hid = hotel_id_courant()
    _marquer_hotel_planning(session, hid)


@event.listens_for(Session, "after_commit")
def _invalider_cache_planning_apres_commit(session: Session) -> None:
    hotels = session.info.pop("_planning_invalidation_hotels", None)
    if not hotels:
        return
    for hid in hotels:
        incrementer_version_planning(hid)


@event.listens_for(Session, "after_rollback")
def _annuler_invalidation_cache_planning(session: Session) -> None:
    session.info.pop("_planning_invalidation_hotels", None)


def initialiser_donnees_hotel(session: Session, hotel_id: int) -> None:
    """Initialise de façon idempotente les référentiels par défaut d'un hôtel."""
    session.execute(
        insert(ModePaiement.__table__).on_conflict_do_nothing(),
        [
            {
                "hotel_id": hotel_id,
                "code": code,
                "libelle": libelle,
                "cle_libelle": libelle.casefold(),
                "actif": True,
                "ota": code == ModeReglement.ota.value,
            }
            for code, libelle in LIBELLES_MODES_PAR_DEFAUT.items()
        ],
    )
    session.execute(
        insert(CouleurImportance.__table__).on_conflict_do_nothing(),
        [
            {"hotel_id": hotel_id, "code": code, "couleur": couleur}
            for code, couleur in COULEURS_IMPORTANCE_PAR_DEFAUT.items()
        ],
    )
    session.execute(
        insert(CompteurFacture.__table__).on_conflict_do_nothing(),
        {"hotel_id": hotel_id, "dernier_numero": 0},
    )
    session.execute(
        insert(ParametresPlanning.__table__).on_conflict_do_nothing(),
        {"hotel_id": hotel_id},
    )
    session.execute(
        insert(IdentiteFacturation.__table__).on_conflict_do_nothing(),
        {"hotel_id": hotel_id},
    )
    hotel = session.get(Hotel, hotel_id)
    tarif_taxe = hotel.taxe_sejour_centimes if hotel is not None else 200
    session.execute(
        insert(TaxeSejour.__table__).on_conflict_do_nothing(
            index_elements=["hotel_id", "nom"],
        ),
        {
            "hotel_id": hotel_id,
            "nom": "Taxe de séjour",
            "prix_unitaire_centimes": tarif_taxe,
            "mode_calcul": ModeCalculTaxeSejour.par_adulte_et_nuit,
            "par_defaut": True,
            "actif": True,
        },
    )


@contextmanager
def get_session(hotel_id: int | None = None) -> Iterator[Session]:
    cible = exiger_hotel_id() if hotel_id is None else int(hotel_id)
    with Session(engine, info={"hotel_id": cible}) as session:
        yield session


@contextmanager
def get_session_globale() -> Iterator[Session]:
    with Session(engine, info={"global_session": True, "hotel_id": None}) as session:
        yield session


def sante_db() -> bool:
    try:
        with engine.connect() as connexion:
            connexion.execute(text("SELECT 1"))
        return True
    except Exception:
        return False
