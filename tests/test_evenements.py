from datetime import date, timedelta

import pytest
from fetching_reservations import _reservation
from sqlmodel import Session, select

from ma_receptionniste.consultations import planning
from ma_receptionniste.db import create_db_and_tables, get_session
from ma_receptionniste.evenements import (
    EvenementInvalide,
    creer_evenement,
    lister_couleurs_importance,
    lister_evenements,
    modifier_couleur_importance,
    modifier_evenement,
    modifier_importance,
    supprimer_evenement,
)
from ma_receptionniste.models import (
    COULEURS_IMPORTANCE_PAR_DEFAUT,
    Chambre,
    EvenementChambre,
    ImportanceEvenement,
    TypeChambre,
)
from ma_receptionniste.reservations_internet import (
    _cache_reservations,
    preparer_brouillon_internet,
    vider_cache_reservations_internet,
)
from ma_receptionniste.saisie import (
    ajouter_sejour,
    creer_chambre,
    creer_client,
    creer_reservation,
    deloger_sejours,
)
from ma_receptionniste.sejours import chambre_libre

J10 = date(2026, 12, 10)
J11 = date(2026, 12, 11)
J12 = date(2026, 12, 12)
J13 = date(2026, 12, 13)


def test_crud_evenements_bornes_incluses_et_validations(base) -> None:
    c101 = creer_chambre("101", 2)
    c102 = creer_chambre("102", 1)

    # Date de fin antérieure refusée.
    with pytest.raises(EvenementInvalide, match="date de fin"):
        creer_evenement(
            date_debut=J12,
            date_fin=J10,
            importance=ImportanceEvenement.bloquant,
            chambres_ids=[c101],
        )

    # Sans chambre et sans « Toutes les chambres » refusé.
    with pytest.raises(EvenementInvalide, match="au moins une chambre"):
        creer_evenement(
            date_debut=J10,
            date_fin=J10,
            importance=ImportanceEvenement.informative,
        )

    # Chambre inexistante refusée.
    with pytest.raises(EvenementInvalide, match="introuvable"):
        creer_evenement(
            date_debut=J10,
            date_fin=J10,
            importance=ImportanceEvenement.informative,
            chambres_ids=[999999],
        )

    # Événement d'une journée (date_debut == date_fin) sur plusieurs chambres.
    ev_id = creer_evenement(
        date_debut=J10,
        date_fin=J10,
        importance=ImportanceEvenement.bloquant,
        note="  Peinture plafond  ",
        bloquer_reservations=True,
        chambres_ids=[c101, c102],
    )
    liste = lister_evenements()
    assert len(liste) == 1
    ev = liste[0]
    assert ev["id"] == ev_id
    assert (ev["date_debut"], ev["date_fin"]) == (J10, J10)
    assert ev["importance"] == ImportanceEvenement.bloquant
    assert ev["importance_label"] == "Bloquant"
    assert ev["note"] == "Peinture plafond"
    assert ev["bloquer_reservations"] is True
    assert ev["toutes_chambres"] is False
    # Triées par position puis nom : 102 (pos 1) puis 101 (pos 2).
    assert ev["chambres_noms"] == ["102", "101"]

    # Modification sans changement renvoie False.
    assert (
        modifier_evenement(
            ev_id,
            date_debut=J10,
            date_fin=J10,
            importance=ImportanceEvenement.bloquant,
            note="Peinture plafond",
            bloquer_reservations=True,
            chambres_ids=[c102, c101],
        )
        is False
    )

    # Passage en « Toutes les chambres » et non-bloquant.
    assert (
        modifier_evenement(
            ev_id,
            date_debut=J10,
            date_fin=J12,
            importance=ImportanceEvenement.informative,
            note="Salon professionnel",
            bloquer_reservations=False,
            toutes_chambres=True,
        )
        is True
    )
    ev_mod = lister_evenements()[0]
    assert (ev_mod["date_debut"], ev_mod["date_fin"]) == (J10, J12)
    assert ev_mod["toutes_chambres"] is True
    assert ev_mod["chambres_ids"] == []
    assert ev_mod["bloquer_reservations"] is False
    with get_session() as session:
        assert session.exec(select(EvenementChambre)).all() == []

    # Dans le planning, [J10, J12] inclus couvre exactement J10, J11 et J12.
    with get_session() as session:
        donnees = planning(session, J10, J13 + timedelta(days=1), aujourd_hui=J10)
    assert len(donnees["evenements"]) == 1
    assert donnees["evenements"][0]["jours"] == [J10, J11, J12]

    supprimer_evenement(ev_id)
    assert lister_evenements() == []
    with pytest.raises(EvenementInvalide, match="introuvable"):
        supprimer_evenement(ev_id)

    # La suppression d'une chambre retire sa liaison en cascade sans erreur de clé étrangère.
    ev_cascade = creer_evenement(
        date_debut=J10,
        date_fin=J11,
        importance=ImportanceEvenement.attention,
        chambres_ids=[c101, c102],
    )
    with get_session() as session:
        chambre_101 = session.get(Chambre, c101)
        assert chambre_101 is not None
        session.delete(chambre_101)
        session.commit()
    restant = lister_evenements()[0]
    assert restant["id"] == ev_cascade
    assert restant["chambres_noms"] == ["102"]


def test_importance_personnalisation_et_idempotence_migration(base) -> None:
    couleurs = lister_couleurs_importance()
    assert [c["code"] for c in couleurs] == [
        ImportanceEvenement.bloquant,
        ImportanceEvenement.attention,
        ImportanceEvenement.informative,
    ]
    assert [c["libelle"] for c in couleurs] == ["Bloquant", "Attention", "Informative"]
    assert couleurs[0]["couleur"] == COULEURS_IMPORTANCE_PAR_DEFAUT["bloquant"]

    with pytest.raises(EvenementInvalide, match="#RRGGBB"):
        modifier_couleur_importance(ImportanceEvenement.bloquant, "rouge")

    assert modifier_couleur_importance(ImportanceEvenement.bloquant, "#E11D48") is True
    assert modifier_couleur_importance(ImportanceEvenement.bloquant, "#e11d48") is False

    # Une base de l'ancienne version conserve sa couleur et retrouve le nom par défaut.
    with base.begin() as connexion:
        connexion.exec_driver_sql("ALTER TABLE couleur_importance DROP COLUMN libelle")
    create_db_and_tables(base)
    assert lister_couleurs_importance()[0]["libelle"] == "Bloquant"
    assert lister_couleurs_importance()[0]["couleur"] == "#e11d48"

    with pytest.raises(EvenementInvalide, match="Renseignez un nom"):
        modifier_importance(ImportanceEvenement.bloquant, "#ffffff", libelle=" ")
    assert lister_couleurs_importance()[0]["couleur"] == "#e11d48"
    assert modifier_importance(ImportanceEvenement.bloquant, "#e11d48", libelle="  Prioritaire  ")

    create_db_and_tables(base)
    apres = lister_couleurs_importance()
    assert apres[0]["libelle"] == "Prioritaire"
    assert apres[0]["couleur"] == "#e11d48"
    assert apres[1]["couleur"] == COULEURS_IMPORTANCE_PAR_DEFAUT["attention"]


def test_blocage_souple_autorise_manuel_et_exclut_attribution_auto_wubook(base) -> None:
    with Session(base) as session:
        double = TypeChambre(libelle="Double", wubook_id=329039, nom_raccourci="DBL", prix_defaut=90, prix_mini=60)
        session.add(double)
        session.commit()
        type_id = double.id

    c101 = creer_chambre("101", 1, type_chambre_id=type_id)
    c102 = creer_chambre("102", 2, type_chambre_id=type_id)

    # Bloque la chambre 101 le 10/12 inclus.
    creer_evenement(
        date_debut=J10,
        date_fin=J10,
        importance=ImportanceEvenement.bloquant,
        note="Fuite salle de bain",
        bloquer_reservations=True,
        chambres_ids=[c101],
    )

    with get_session() as session:
        assert not chambre_libre(session, c101, J10, J11)
        assert chambre_libre(session, c101, J11, J12)
        assert chambre_libre(session, c102, J10, J12)

    # L'import automatique WuBook évite 101 et choisit automatiquement 102.
    vider_cache_reservations_internet()
    try:
        wubook_res = _reservation(
            "fetch_bookings",
            {
                "reservation_code": 99001122,
                "status": 1,
                "was_modified": 0,
                "modified_reservations": [],
                "amount": 180.0,
                "date_received_time": "01/12/2026 10:00:00",
                "date_arrival": J10.strftime("%d/%m/%Y"),
                "date_departure": J12.strftime("%d/%m/%Y"),
                "id_channel": 2,
                "customer_name": "Jean",
                "customer_surname": "Martin",
                "booked_rooms": [
                    {
                        "room_id": 329039,
                        "ancillary": {"guests_adults": 2, "guests_children": 0},
                        "roomdays": [
                            {"day": J10.strftime("%d/%m/%Y"), "price": 90.0, "rate_id": 0},
                            {"day": J11.strftime("%d/%m/%Y"), "price": 90.0, "rate_id": 0},
                        ],
                    }
                ],
            },
        )
        _cache_reservations[99001122] = wubook_res
        brouillon = preparer_brouillon_internet(99001122)
        assert brouillon is not None
        assert brouillon["lignes"][0]["chambre_id"] == c102
        assert brouillon["lignes"][0]["chambre_nom"] == "102"
    finally:
        vider_cache_reservations_internet()

    # La réception garde la main en saisie manuelle et en délogement sur 101.
    res_id = creer_reservation(creer_client("Client Manuel"))
    sejour_id = ajouter_sejour(res_id, c101, J10, J12)
    assert sejour_id is not None

    autre_res = creer_reservation(creer_client("Client Délogé"))
    autre_sejour = ajouter_sejour(autre_res, c102, J10, J12)
    assert deloger_sejours({autre_sejour: c101}) == 1
