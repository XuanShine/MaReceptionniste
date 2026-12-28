from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest
from nicegui.testing import User as NiceguiUser
from sqlmodel import Session, select

from ma_receptionniste import api_cles
from ma_receptionniste.api_cles import ScopeApi, creer_cle_api, definir_api_active
from ma_receptionniste.auth import register_user
from ma_receptionniste.db import get_session
from ma_receptionniste.models import Consommation, ConsommationDate, Reglement, Reservation
from ma_receptionniste.tenant import contexte_hotel

_MDP = "MarketingApi2026!"
_SCOPES_MARKETING = [
    ScopeApi.reservations_read.value,
    ScopeApi.reglements_read.value,
    ScopeApi.dashboard_read.value,
    ScopeApi.clients_read.value,
]


def _preparer_cles(base, hotel_id: int, monkeypatch: pytest.MonkeyPatch) -> tuple[dict, dict]:
    with Session(base) as session:
        admin = register_user(session, "admin.mkt@example.com", "Admin Mkt", _MDP, hotel_id=hotel_id, est_admin=True)
        session.expunge(admin)
    monkeypatch.setattr(api_cles, "current_user", lambda: admin)
    with contexte_hotel(hotel_id):
        definir_api_active(True, mot_de_passe_admin=_MDP)
        complete = creer_cle_api("Complète", [s.value for s in ScopeApi], mot_de_passe_admin=_MDP)
        anonyme = creer_cle_api("Bot marketing", _SCOPES_MARKETING, anonymisee=True, mot_de_passe_admin=_MDP)
    assert anonyme.cle.anonymisee is True
    return (
        {"Authorization": f"Bearer {complete.secret}"},
        {"Authorization": f"Bearer {anonyme.secret}"},
    )


async def test_api_marketing_dates_encaissements_dashboard_petits_dejeuners_et_anonymisation(
    user: NiceguiUser,
    base,
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers, headers_anonyme = _preparer_cles(base, hotel_defaut_id, monkeypatch)
    http = user.http_client

    chambre_id = (await http.post("/api/v1/chambres", headers=headers, json={"nom": "201"})).json()["id"]
    autre_id = (await http.post("/api/v1/chambres", headers=headers, json={"nom": "202"})).json()["id"]

    arrivee = date(2026, 7, 10)
    resa = (
        await http.post(
            "/api/v1/reservations",
            headers=headers,
            json={
                "nom_occupant": "DUPONT",
                "partenaire": "Booking.com",
                "sejours": [
                    {
                        "chambre_id": chambre_id,
                        "date_debut": arrivee.isoformat(),
                        "date_fin": (arrivee + timedelta(days=2)).isoformat(),
                        "adultes": 2,
                        "prix_nuit_centimes": 10000,
                    }
                ],
            },
        )
    ).json()
    uuid = resa["uuid"]
    autre = (
        await http.post(
            "/api/v1/reservations",
            headers=headers,
            json={
                "nom_occupant": "MARTIN",
                "sejours": [
                    {
                        "chambre_id": autre_id,
                        "date_debut": arrivee.isoformat(),
                        "date_fin": (arrivee + timedelta(days=1)).isoformat(),
                        "prix_nuit_centimes": 8000,
                    }
                ],
            },
        )
    ).json()

    remise = await http.post(
        f"/api/v1/reservations/{uuid}/consommations",
        headers=headers,
        json={"libelle": "Discount", "quantite": 1, "prix_unitaire_centimes": -1500},
    )
    assert remise.status_code == 201
    for mode, montant in (("carte", 12000), ("ota", 5000)):
        assert (
            await http.post(
                f"/api/v1/reservations/{uuid}/reglements",
                headers=headers,
                json={"mode": mode, "montant_centimes": montant},
            )
        ).status_code == 201
    assert (
        await http.post(f"/api/v1/reservations/{autre['uuid']}/annuler", headers=headers, json={"motif": "Test"})
    ).status_code in (200, 204)

    # Dates de réservation et d'encaissement maîtrisées, petits-déjeuners servis.
    jour_resa = date(2026, 6, 1)
    with contexte_hotel(hotel_defaut_id), get_session() as session:
        for reservation in session.exec(select(Reservation)).all():
            jour_creation = 1 if reservation.uuid == uuid else 3
            reservation.date_creation = datetime(2026, 6, jour_creation, 9, tzinfo=UTC)
        for reglement in session.exec(select(Reglement)).all():
            jour_reglement = 2 if reglement.mode == "carte" else 20
            reglement.date = datetime(2026, 6, jour_reglement, 10, tzinfo=UTC)
        conso = Consommation(
            reservation_id=resa["id"],
            chambre_id=chambre_id,
            libelle="Petit-déjeuner",
            quantite=4,
            quantite_par_jour=2,
            prix_unitaire_centimes=1200,
        )
        session.add(conso)
        session.flush()
        session.add_all(
            [
                ConsommationDate(consommation_id=conso.id, date=arrivee + timedelta(days=1)),
                ConsommationDate(consommation_id=conso.id, date=arrivee + timedelta(days=2)),
            ]
        )
        session.commit()

    # 1. Filtre et champs de date de réservation, montants détaillés.
    liste = await http.get(
        "/api/v1/reservations",
        headers=headers,
        params={"reservee_du": jour_resa.isoformat(), "reservee_au": jour_resa.isoformat()},
    )
    assert liste.status_code == 200
    assert liste.json()["total"] == 1
    [ligne] = liste.json()["items"]
    assert ligne["uuid"] == uuid
    assert ligne["date_reservation"] == "2026-06-01"
    assert ligne["date_creation"].startswith("2026-06-01")
    assert ligne["annulee_le"] is None
    assert ligne["client"] == "DUPONT"
    assert ligne["hebergement_centimes"] == 20000
    assert ligne["remises_centimes"] == -1500
    assert ligne["hebergement_net_centimes"] == 18500
    assert ligne["taxe_sejour_centimes"] > 0
    assert ligne["consommations_centimes"] == 4800
    assert ligne["encaisse_centimes"] == 17000

    annulee = (await http.get("/api/v1/reservations", headers=headers, params={"reservee_du": "2026-06-02"})).json()[
        "items"
    ]
    assert [item["uuid"] for item in annulee] == [autre["uuid"]]
    assert annulee[0]["annulee_le"] is not None
    assert (
        await http.get(
            "/api/v1/reservations", headers=headers, params={"reservee_du": "2026-06-05", "reservee_au": "2026-06-01"}
        )
    ).status_code == 422

    # Le filtre suit le jour de l'hôtel (00 h 30 à Paris = la veille en UTC) et `total` ignore la pagination.
    with contexte_hotel(hotel_defaut_id), get_session() as session:
        tardive = session.exec(select(Reservation).where(Reservation.uuid == uuid)).one()
        tardive.date_creation = datetime(2026, 5, 31, 22, 30, tzinfo=UTC)
        session.commit()
    veille = await http.get("/api/v1/reservations", headers=headers, params={"reservee_au": "2026-05-31"})
    assert veille.json()["total"] == 0
    page = (
        await http.get(
            "/api/v1/reservations", headers=headers, params={"reservee_du": "2026-06-01", "limit": 1, "offset": 1}
        )
    ).json()
    assert page["total"] == 2
    assert [(i["uuid"], i["date_reservation"]) for i in page["items"]] == [(uuid, "2026-06-01")]

    # 2. Encaissements d'une période.
    enc = await http.get("/api/v1/encaissements", headers=headers, params={"du": "2026-06-01", "au": "2026-06-30"})
    assert enc.status_code == 200
    corps = enc.json()
    assert corps["total"] == 2 and corps["nb"] == 2
    assert corps["total_centimes"] == 17000
    assert [(i["jour"], i["mode"], i["montant_centimes"], i["ota"]) for i in corps["items"]] == [
        ("2026-06-02", "carte", 12000, False),
        ("2026-06-20", "ota", 5000, True),
    ]
    assert corps["items"][0]["reservation_uuid"] == uuid
    assert corps["items"][0]["partenaire"] == "Booking.com"
    assert {m["mode"]: m["montant_centimes"] for m in corps["par_mode"]} == {"carte": 12000, "ota": 5000}
    seul = await http.get(
        "/api/v1/encaissements", headers=headers, params={"du": "2026-06-01", "au": "2026-06-10", "mode": "carte"}
    )
    assert seul.json()["total_centimes"] == 12000
    assert (
        await http.get("/api/v1/encaissements", headers=headers, params={"du": "2026-01-01", "au": "2027-12-31"})
    ).status_code == 422

    # 3. Dashboard sur une période libre, jour par jour.
    pilotage = await http.get(
        "/api/v1/dashboard/pilotage", headers=headers, params={"du": "2026-07-09", "au": "2026-07-12"}
    )
    assert pilotage.status_code == 200
    donnees = pilotage.json()
    assert donnees["periode"] == "personnalisee"
    assert donnees["debut"] == "2026-07-09" and donnees["fin_incluse"] == "2026-07-12"
    assert donnees["nb_chambres"] == 2
    assert [j["jour"] for j in donnees["serie"]] == ["2026-07-09", "2026-07-10", "2026-07-11", "2026-07-12"]
    assert [j["nuits_occupees"] for j in donnees["serie"]] == [0, 1, 1, 0]
    assert all(j["nuits_vendables"] == 2 for j in donnees["serie"])
    assert donnees["indicateurs"]["nuits_vendues"] == 2
    assert (
        await http.get("/api/v1/dashboard/pilotage", headers=headers, params={"du": "2026-07-09"})
    ).status_code == 422
    assert (
        await http.get("/api/v1/dashboard/pilotage", headers=headers, params={"periode": "personnalisee"})
    ).status_code == 422

    # 4. Petits-déjeuners par jour.
    pdj = await http.get(
        "/api/v1/dashboard/petits-dejeuners", headers=headers, params={"du": "2026-07-10", "au": "2026-07-12"}
    )
    assert pdj.status_code == 200
    assert [(j["jour"], j["nombre"], j["cout_centimes"]) for j in pdj.json()["par_jour"]] == [
        ("2026-07-10", 0, 0),
        ("2026-07-11", 2, 1100),
        ("2026-07-12", 2, 1100),
    ]
    assert pdj.json()["total"] == 4 and pdj.json()["cout_total_centimes"] == 2200

    # 5. Clé anonymisée : noms masqués, routes nominatives refusées.
    moi = (await http.get("/api/v1/moi", headers=headers_anonyme)).json()
    assert moi["cle"]["anonymisee"] is True
    liste_anonyme = (await http.get("/api/v1/reservations", headers=headers_anonyme)).json()
    assert liste_anonyme["total"] == 2
    assert all(item["client"] is None for item in liste_anonyme["items"])
    for chemin in (f"/api/v1/reservations/{uuid}", "/api/v1/clients", "/api/v1/dashboard/exploitation"):
        refus = await http.get(chemin, headers=headers_anonyme)
        assert refus.status_code == 403, chemin
        assert refus.json()["code"] == "cle_anonymisee"
    assert (await http.get("/api/v1/reservations", headers=headers_anonyme, params={"client_id": 1})).status_code == 403
    for chemin, params in (
        ("/api/v1/encaissements", {"du": "2026-06-01", "au": "2026-06-30"}),
        ("/api/v1/dashboard/pilotage", {"du": "2026-07-09", "au": "2026-07-12"}),
        ("/api/v1/dashboard/petits-dejeuners", {"du": "2026-07-10", "au": "2026-07-12"}),
    ):
        assert (await http.get(chemin, headers=headers_anonyme, params=params)).status_code == 200, chemin


async def test_api_reservations_detaille_les_sejours_sans_nom(
    user: NiceguiUser,
    base,
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers, headers_anonyme = _preparer_cles(base, hotel_defaut_id, monkeypatch)
    http = user.http_client
    chambres = [
        (await http.post("/api/v1/chambres", headers=headers, json={"nom": nom})).json()["id"] for nom in ("201", "202")
    ]
    # Changement de chambre le 12 juillet : une seule chambre occupée chaque nuit. Le second séjour est saisi d'abord.
    creation = await http.post(
        "/api/v1/reservations",
        headers=headers,
        json={
            "nom_occupant": "DUPONT",
            "sejours": [
                {
                    "chambre_id": chambres[1],
                    "date_debut": "2026-07-12",
                    "date_fin": "2026-07-13",
                    "nom_client": "SECRETNOM",
                    "prix_nuit_centimes": 8000,
                },
                {
                    "chambre_id": chambres[0],
                    "date_debut": "2026-07-10",
                    "date_fin": "2026-07-12",
                    "nom_client": "SECRETNOM",
                    "prix_nuit_centimes": 10000,
                },
            ],
        },
    )
    assert creation.status_code == 201
    remise = await http.post(
        f"/api/v1/reservations/{creation.json()['uuid']}/consommations",
        headers=headers,
        json={"libelle": "Discount", "quantite": 1, "prix_unitaire_centimes": -1500},
    )
    assert remise.status_code == 201

    attendu = [
        {"chambre": "201", "date_debut": "2026-07-10", "date_fin": "2026-07-12", "montant_centimes": 20000},
        {"chambre": "202", "date_debut": "2026-07-12", "date_fin": "2026-07-13", "montant_centimes": 8000},
    ]
    [ligne] = (await http.get("/api/v1/reservations", headers=headers)).json()["items"]
    assert ligne["sejours"] == attendu
    assert ligne["hebergement_centimes"] == 28000
    assert ligne["hebergement_net_centimes"] == 26500

    anonyme = await http.get("/api/v1/reservations", headers=headers_anonyme)
    assert anonyme.json()["items"][0]["client"] is None
    assert anonyme.json()["items"][0]["sejours"] == attendu
    assert "SECRETNOM" not in anonyme.text and "DUPONT" not in anonyme.text

    # Le filtre `jour` limite `chambres`, jamais `sejours`.
    [du_jour] = (await http.get("/api/v1/reservations", headers=headers, params={"jour": "2026-07-10"})).json()["items"]
    assert du_jour["chambres"] == "201"
    assert du_jour["sejours"] == attendu
