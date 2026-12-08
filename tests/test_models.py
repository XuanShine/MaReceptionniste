from collections.abc import Iterator
from datetime import date

import pytest
from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, SQLModel, create_engine, select

from ma_receptionniste.models import (
    Chambre,
    ChambreChambreVirtuelle,
    ChambreVirtuelle,
    Client,
    Etiquette,
    Reservation,
    Sejour,
    SejourEtiquette,
    TypeChambre,
)


def test_creer_client() -> None:
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)

    with Session(engine) as session:
        session.add(Client(nom="Dupont", email="dupont@example.com"))
        session.commit()
        client = session.exec(select(Client)).one()

    assert client.id is not None
    assert client.nom == "Dupont"


@pytest.fixture
def base_relations() -> Iterator[Engine]:
    engine = create_engine("sqlite://")

    @event.listens_for(engine, "connect")
    def activer_cles_etrangeres(connexion, _enregistrement) -> None:
        connexion.execute("PRAGMA foreign_keys=ON")

    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(TypeChambre(id=1, libelle="Double"))
        session.add_all([Chambre(id=i, nom=f"10{i}", position=i) for i in range(1, 4)])
        session.commit()
        session.add_all(
            [
                ChambreVirtuelle(id=i, type_chambre_id=1, nom_raccourci=f"V{i}", prix_defaut=80, prix_mini=50)
                for i in range(1, 4)
            ]
        )
        session.commit()
    yield engine
    engine.dispose()


def test_relations_chambres_virtuelles_dans_les_deux_sens(base_relations: Engine) -> None:
    with Session(base_relations) as session:
        chambre1, chambre2, chambre3 = [session.get(Chambre, i) for i in range(1, 4)]
        virtuelle1, virtuelle2, virtuelle3 = [session.get(ChambreVirtuelle, i) for i in range(1, 4)]
        assert chambre3.chambres_virtuelles == []
        assert virtuelle3.chambres == []
        chambre1.chambres_virtuelles.extend([virtuelle1, virtuelle2])
        virtuelle1.chambres.append(chambre2)
        session.commit()

    with Session(base_relations) as session:
        assert {v.id for v in session.get(Chambre, 1).chambres_virtuelles} == {1, 2}
        assert {v.id for v in session.get(Chambre, 2).chambres_virtuelles} == {1}
        assert session.get(Chambre, 3).chambres_virtuelles == []
        assert {c.id for c in session.get(ChambreVirtuelle, 1).chambres} == {1, 2}
        assert {c.id for c in session.get(ChambreVirtuelle, 2).chambres} == {1}
        assert session.get(ChambreVirtuelle, 3).chambres == []


def test_liaison_unique_et_cles_etrangeres_actives(base_relations: Engine) -> None:
    with base_relations.connect() as connexion:
        assert connexion.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1

    with Session(base_relations) as session:
        session.add(ChambreChambreVirtuelle(chambre_id=1, chambre_virtuelle_id=1))
        session.commit()

    for chambre_id, virtuelle_id in [(1, 1), (999, 1), (1, 999)]:
        with Session(base_relations) as session:
            session.add(ChambreChambreVirtuelle(chambre_id=chambre_id, chambre_virtuelle_id=virtuelle_id))
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()
    with Session(base_relations) as session:
        liens = [(lien.chambre_id, lien.chambre_virtuelle_id) for lien in session.exec(select(ChambreChambreVirtuelle))]
        assert liens == [(1, 1)]


@pytest.mark.parametrize("cote", ["chambre", "virtuelle"])
@pytest.mark.parametrize("mode", ["sql", "orm_charge", "orm_non_charge"])
def test_suppression_en_cascade_des_liaisons(base_relations: Engine, cote: str, mode: str) -> None:
    with Session(base_relations) as session:
        session.add_all(
            [
                ChambreChambreVirtuelle(chambre_id=chambre_id, chambre_virtuelle_id=virtuelle_id)
                for chambre_id, virtuelle_id in [(1, 1), (1, 2), (2, 1), (2, 2)]
            ]
        )
        session.commit()

    if mode == "sql":
        table = "chambre" if cote == "chambre" else "chambre_virtuelle"
        with base_relations.begin() as connexion:
            assert connexion.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1
            connexion.exec_driver_sql(f"DELETE FROM {table} WHERE id = 1")
    else:
        with Session(base_relations) as session:
            objet = session.get(Chambre if cote == "chambre" else ChambreVirtuelle, 1)
            if mode == "orm_charge":
                assert len(objet.chambres_virtuelles if cote == "chambre" else objet.chambres) == 2
            session.delete(objet)
            session.commit()

    with Session(base_relations) as session:
        assert {c.id for c in session.exec(select(Chambre))} == ({2, 3} if cote == "chambre" else {1, 2, 3})
        assert {v.id for v in session.exec(select(ChambreVirtuelle))} == ({2, 3} if cote == "virtuelle" else {1, 2, 3})
        assert session.get(TypeChambre, 1).libelle == "Double"
        liens = {(lien.chambre_id, lien.chambre_virtuelle_id) for lien in session.exec(select(ChambreChambreVirtuelle))}
        assert liens == ({(2, 1), (2, 2)} if cote == "chambre" else {(1, 2), (2, 2)})


def test_reservation_rcode_nullable_et_unique() -> None:
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)

    with Session(engine) as session:
        client = Client(nom="Dupont")
        session.add(client)
        session.flush()
        session.add_all(
            [
                Reservation(client_id=client.id),
                Reservation(client_id=client.id),
                Reservation(client_id=client.id, rcode=1793181697),
            ]
        )
        session.commit()

        session.add(Reservation(client_id=client.id, rcode=1793181697))
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()

        reservations = session.exec(select(Reservation).order_by(Reservation.id)).all()
        assert [r.rcode for r in reservations] == [None, None, 1793181697]


@pytest.fixture
def base_etiquettes() -> Iterator[Engine]:
    engine = create_engine("sqlite://")

    @event.listens_for(engine, "connect")
    def activer_cles_etrangeres(connexion, _enregistrement) -> None:
        connexion.execute("PRAGMA foreign_keys=ON")

    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(Client(id=1, nom="Dupont"))
        session.add(Reservation(id=1, client_id=1))
        session.add_all([Chambre(id=i, nom=f"20{i}", position=i) for i in range(1, 4)])
        session.flush()
        session.add_all(
            [
                Sejour(
                    id=i,
                    reservation_id=1,
                    chambre_id=i,
                    date_debut=date(2026, 7, 1),
                    date_fin=date(2026, 7, 3),
                )
                for i in range(1, 4)
            ]
        )
        session.add_all(
            [
                Etiquette(id=i, nom=f"Tag {i}", couleur=f"#11223{i}")
                for i in range(1, 4)
            ]
        )
        session.commit()
    yield engine
    engine.dispose()


def test_relations_etiquettes_sejours_dans_les_deux_sens(base_etiquettes: Engine) -> None:
    with Session(base_etiquettes) as session:
        sejour1, sejour2, sejour3 = [session.get(Sejour, i) for i in range(1, 4)]
        etiquette1, etiquette2, etiquette3 = [session.get(Etiquette, i) for i in range(1, 4)]
        assert sejour3.etiquettes == []
        assert etiquette3.sejours == []
        sejour1.etiquettes.extend([etiquette1, etiquette2])
        etiquette1.sejours.append(sejour2)
        session.commit()

    with Session(base_etiquettes) as session:
        assert {e.id for e in session.get(Sejour, 1).etiquettes} == {1, 2}
        assert {e.id for e in session.get(Sejour, 2).etiquettes} == {1}
        assert session.get(Sejour, 3).etiquettes == []
        assert {s.id for s in session.get(Etiquette, 1).sejours} == {1, 2}
        assert {s.id for s in session.get(Etiquette, 2).sejours} == {1}
        assert session.get(Etiquette, 3).sejours == []


def test_liaison_sejour_etiquette_unique_et_cles_etrangeres_actives(base_etiquettes: Engine) -> None:
    with base_etiquettes.connect() as connexion:
        assert connexion.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1

    with Session(base_etiquettes) as session:
        session.add(SejourEtiquette(sejour_id=1, etiquette_id=1))
        session.commit()

    for sejour_id, etiquette_id in [(1, 1), (999, 1), (1, 999)]:
        with Session(base_etiquettes) as session:
            session.add(SejourEtiquette(sejour_id=sejour_id, etiquette_id=etiquette_id))
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

    with Session(base_etiquettes) as session:
        liens = [(lien.sejour_id, lien.etiquette_id) for lien in session.exec(select(SejourEtiquette))]
        assert liens == [(1, 1)]


@pytest.mark.parametrize("cote", ["sejour", "etiquette"])
@pytest.mark.parametrize("mode", ["sql", "orm_charge", "orm_non_charge"])
def test_suppression_en_cascade_etiquettes_et_sejours(base_etiquettes: Engine, cote: str, mode: str) -> None:
    with Session(base_etiquettes) as session:
        session.add_all(
            [
                SejourEtiquette(sejour_id=sejour_id, etiquette_id=etiquette_id)
                for sejour_id, etiquette_id in [(1, 1), (1, 2), (2, 1), (2, 2)]
            ]
        )
        session.commit()

    if mode == "sql":
        table = "sejour" if cote == "sejour" else "etiquette"
        with base_etiquettes.begin() as connexion:
            assert connexion.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1
            connexion.exec_driver_sql(f"DELETE FROM {table} WHERE id = 1")
    else:
        with Session(base_etiquettes) as session:
            objet = session.get(Sejour if cote == "sejour" else Etiquette, 1)
            if mode == "orm_charge":
                assert len(objet.etiquettes if cote == "sejour" else objet.sejours) == 2
            session.delete(objet)
            session.commit()

    with Session(base_etiquettes) as session:
        assert {s.id for s in session.exec(select(Sejour))} == ({2, 3} if cote == "sejour" else {1, 2, 3})
        assert {e.id for e in session.exec(select(Etiquette))} == ({2, 3} if cote == "etiquette" else {1, 2, 3})
        liens = {(lien.sejour_id, lien.etiquette_id) for lien in session.exec(select(SejourEtiquette))}
        assert liens == ({(2, 1), (2, 2)} if cote == "sejour" else {(1, 2), (2, 2)})

