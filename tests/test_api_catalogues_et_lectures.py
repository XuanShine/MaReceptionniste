from __future__ import annotations

from datetime import date, timedelta

import pytest
from nicegui.testing import User as NiceguiUser
from sqlmodel import Session

from ma_receptionniste import api_cles
from ma_receptionniste.api_cles import ScopeApi, creer_cle_api, definir_api_active
from ma_receptionniste.auth import register_user
from ma_receptionniste.tenant import contexte_hotel

_MDP = "CataloguesApi2026!"


def _creer_cle_complete(base, hotel_id: int, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    with Session(base) as session:
        admin = register_user(
            session,
            "admin.cat@hotel-panorama.fr",
            "Admin Cat",
            _MDP,
            hotel_id=hotel_id,
            est_admin=True,
        )
        session.expunge(admin)
    monkeypatch.setattr(api_cles, "current_user", lambda: admin)
    with contexte_hotel(hotel_id):
        definir_api_active(True, mot_de_passe_admin=_MDP)
        creation = creer_cle_api(
            "Clé Complète",
            [s.value for s in ScopeApi],
            mot_de_passe_admin=_MDP,
        )
    return {"Authorization": f"Bearer {creation.secret}"}


async def test_hotel_et_parametres_via_api(
    user: NiceguiUser,
    base,
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = _creer_cle_complete(base, hotel_defaut_id, monkeypatch)

    hotel = await user.http_client.get("/api/v1/hotel", headers=headers)
    assert hotel.status_code == 200
    assert hotel.json()["slug"] == "hotel-panorama"
    assert hotel.json()["api_active"] is True

    identite_put = await user.http_client.put(
        "/api/v1/hotel/identite-facturation",
        headers=headers,
        json={
            "nom_commercial": "Hôtel Panorama",
            "denomination": "Panorama SAS",
            "forme_juridique": "sas",
            "capital_centimes": 500000,
            "adresse_siege": "10 avenue de Paris\n06130 Grasse",
            "siren": "123456789",
            "siret": "12345678900012",
            "regime_tva": "assujetti",
            "taux_hebergement_pour_mille": 100,
            "delai_paiement_jours": 15,
        },
    )
    assert identite_put.status_code == 200
    assert identite_put.json()["siret"] == "12345678900012"
    identite_get = await user.http_client.get("/api/v1/hotel/identite-facturation", headers=headers)
    assert identite_get.status_code == 200
    assert identite_get.json()["delai_paiement_jours"] == 15

    plan_put = await user.http_client.put(
        "/api/v1/hotel/reglages-planning",
        headers=headers,
        json={
            "jours_avant": 14,
            "jours_apres": 60,
            "jours_precedents": 2,
            "zoom": "large",
            "hauteur": "compacte",
            "afficher_partenaire": False,
            "afficher_reglement": True,
            "surligner_week_ends": False,
        },
    )
    assert plan_put.status_code == 200
    assert plan_put.json()["zoom"] == "large"
    assert plan_put.json()["jours_avant"] == 14

    couleurs_get = await user.http_client.get("/api/v1/hotel/couleurs-importance", headers=headers)
    assert couleurs_get.status_code == 200
    assert len(couleurs_get.json()) == 3

    couleur_put = await user.http_client.put(
        "/api/v1/hotel/couleurs-importance/attention",
        headers=headers,
        json={"couleur": "#f59e0b", "libelle": "Vigilance"},
    )
    assert couleur_put.status_code == 200
    assert couleur_put.json()["couleur"] == "#f59e0b"
    assert couleur_put.json()["libelle"] == "Vigilance"


async def test_chambres_structure_clients_evenements_et_disponibilites(
    user: NiceguiUser,
    base,
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = _creer_cle_complete(base, hotel_defaut_id, monkeypatch)

    # Types, virtuelles, occupations, chambres
    t_res = await user.http_client.post(
        "/api/v1/types-chambre",
        headers=headers,
        json={
            "libelle": "Double Standard",
            "nom_raccourci": "DBL",
            "prix_defaut": 95.0,
            "prix_mini": 65.0,
            "description": "Vue jardin",
        },
    )
    assert t_res.status_code == 201
    type_id = t_res.json()["id"]
    assert t_res.json()["description"] == "Vue jardin"

    t_put = await user.http_client.put(
        f"/api/v1/types-chambre/{type_id}",
        headers=headers,
        json={
            "libelle": "Double Supérieure",
            "nom_raccourci": "DBLS",
            "prix_defaut": 110.0,
            "prix_mini": 75.0,
            "description": "Vue mer",
        },
    )
    assert t_put.status_code == 200
    assert t_put.json()["libelle"] == "Double Supérieure"

    v_res = await user.http_client.post(
        "/api/v1/chambres-virtuelles",
        headers=headers,
        json={
            "type_chambre_id": type_id,
            "nom_raccourci": "DBLV",
            "prix_defaut": 120.0,
            "prix_mini": 80.0,
            "description": "Offre web",
        },
    )
    assert v_res.status_code == 201
    virt_id = v_res.json()["id"]
    assert len((await user.http_client.get("/api/v1/chambres-virtuelles", headers=headers)).json()) == 1

    o_res = await user.http_client.post(
        "/api/v1/occupations",
        headers=headers,
        json={"nombre_personnes": 2, "type_lits": "1 lit double"},
    )
    assert o_res.status_code == 201
    occ_id = o_res.json()["id"]

    c1 = await user.http_client.post(
        "/api/v1/chambres",
        headers=headers,
        json={
            "nom": "101",
            "etage": 1,
            "type_chambre_id": type_id,
            "occupation_chambre_id": occ_id,
            "chambres_virtuelles_ids": [virt_id],
        },
    )
    assert c1.status_code == 201
    c1_id = c1.json()["id"]

    c2 = await user.http_client.post(
        "/api/v1/chambres",
        headers=headers,
        json={"nom": "102", "etage": 1, "type_chambre_id": type_id},
    )
    assert c2.status_code == 201
    c2_id = c2.json()["id"]

    assert (
        await user.http_client.patch(
            f"/api/v1/chambres/{c1_id}/etat",
            headers=headers,
            json={"etat": "pret"},
        )
    ).json()["etat"] == "pret"
    assert (
        await user.http_client.patch(
            f"/api/v1/chambres/{c2_id}",
            headers=headers,
            json={"etage": 2, "etat": "pret"},
        )
    ).json()["etage"] == 2

    ordre = await user.http_client.put(
        "/api/v1/chambres/ordre",
        headers=headers,
        json={"ordre": [c2_id, c1_id]},
    )
    assert ordre.status_code == 200
    assert [c["id"] for c in ordre.json()] == [c2_id, c1_id]

    chambres_f = await user.http_client.get("/api/v1/chambres?etage=2", headers=headers)
    assert chambres_f.json()["total"] == 1
    assert (await user.http_client.get("/api/v1/chambres/999999", headers=headers)).status_code == 404

    # Événement bloquant sur c1 le premier jour
    debut = date.today() + timedelta(days=5)
    fin = debut + timedelta(days=2)
    ev = await user.http_client.post(
        "/api/v1/evenements",
        headers=headers,
        json={
            "date_debut": debut.isoformat(),
            "date_fin": debut.isoformat(),
            "importance": "bloquant",
            "note": "Travaux peinture",
            "bloquer_reservations": True,
            "chambres_ids": [c1_id],
            "toutes_chambres": False,
        },
    )
    assert ev.status_code == 201
    ev_id = ev.json()["id"]
    assert (await user.http_client.get("/api/v1/evenements?bloquer_reservations=true", headers=headers)).json()[
        "total"
    ] == 1

    # Disponibilités & planning
    dispo = await user.http_client.get(
        f"/api/v1/disponibilites?date_debut={debut.isoformat()}&date_fin={fin.isoformat()}",
        headers=headers,
    )
    assert dispo.status_code == 200
    d_json = dispo.json()
    assert d_json["dates"] == [debut.isoformat(), (debut + timedelta(days=1)).isoformat()]
    # Jour 1 : c1 bloquée, c2 libre -> total type = 1 ; Jour 2 : 2 libres
    assert d_json["par_type"] == [[1, 2]]

    assert (
        await user.http_client.get(
            f"/api/v1/disponibilites?date_debut={fin.isoformat()}&date_fin={debut.isoformat()}",
            headers=headers,
        )
    ).status_code == 400

    plan = await user.http_client.get(
        f"/api/v1/planning?date_debut={debut.isoformat()}&date_fin={fin.isoformat()}",
        headers=headers,
    )
    assert plan.status_code == 200
    assert len(plan.json()["chambres"]) == 2
    assert len(plan.json()["evenements"]) == 1

    resume = await user.http_client.get("/api/v1/resume-jour", headers=headers)
    assert resume.status_code == 200
    assert "chambres_non_pretes" in resume.json()

    # Modification & suppression événement
    assert (
        await user.http_client.put(
            f"/api/v1/evenements/{ev_id}",
            headers=headers,
            json={
                "date_debut": debut.isoformat(),
                "date_fin": debut.isoformat(),
                "importance": "informative",
                "note": "Info",
                "bloquer_reservations": False,
                "chambres_ids": [c1_id],
                "toutes_chambres": False,
            },
        )
    ).status_code == 200
    assert (await user.http_client.delete(f"/api/v1/evenements/{ev_id}", headers=headers)).status_code == 204

    # Clients
    cl = await user.http_client.post(
        "/api/v1/clients",
        headers=headers,
        json={"nom": "Dupont Jean", "telephone": "06 11 22 33 44", "email": "jean.dupont@example.com"},
    )
    assert cl.status_code == 201
    cl_id = cl.json()["id"]
    assert (await user.http_client.get("/api/v1/clients?q=dupont", headers=headers)).json()["total"] == 1
    assert (await user.http_client.get("/api/v1/clients?telephone=0611223344", headers=headers)).json()["total"] == 1
    patch_cl = await user.http_client.patch(
        f"/api/v1/clients/{cl_id}",
        headers=headers,
        json={"pays": "France"},
    )
    assert patch_cl.status_code == 200
    assert patch_cl.json()["nom"] == "Dupont Jean"
    assert patch_cl.json()["pays"] == "France"
    detail_cl = await user.http_client.get(f"/api/v1/clients/{cl_id}?inclure_reservations=true", headers=headers)
    assert detail_cl.status_code == 200
    assert detail_cl.json()["reservations"] == []

    # Suppression virtuelle/occupation/type inutilisés? Libérons d'abord c1/c2 pour nettoyer
    await user.http_client.patch(
        f"/api/v1/chambres/{c1_id}",
        headers=headers,
        json={"type_chambre_id": None, "occupation_chambre_id": None, "chambres_virtuelles_ids": []},
    )
    await user.http_client.patch(f"/api/v1/chambres/{c2_id}", headers=headers, json={"type_chambre_id": None})
    assert (await user.http_client.delete(f"/api/v1/chambres-virtuelles/{virt_id}", headers=headers)).status_code == 204
    assert (await user.http_client.delete(f"/api/v1/occupations/{occ_id}", headers=headers)).status_code == 204
    assert (await user.http_client.delete(f"/api/v1/types-chambre/{type_id}", headers=headers)).status_code == 204


async def test_catalogues_et_dashboard_via_api(
    user: NiceguiUser,
    base,
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = _creer_cle_complete(base, hotel_defaut_id, monkeypatch)

    # Produits
    p = await user.http_client.post(
        "/api/v1/produits",
        headers=headers,
        json={"nom": "Petit-Déjeuner", "prix_unitaire_centimes": 1400, "taux_tva_pour_mille": 100, "recurrent": True},
    )
    assert p.status_code == 201
    p_id = p.json()["id"]
    assert (
        await user.http_client.put(
            f"/api/v1/produits/{p_id}",
            headers=headers,
            json={
                "nom": "Petit-Déjeuner Buffet",
                "prix_unitaire_centimes": 1500,
                "taux_tva_pour_mille": 100,
                "recurrent": True,
            },
        )
    ).json()["prix_unitaire_centimes"] == 1500
    assert (
        await user.http_client.patch(f"/api/v1/produits/{p_id}/actif", headers=headers, json={"actif": False})
    ).json()["actif"] is False
    assert (await user.http_client.get("/api/v1/produits?actifs_seulement=true", headers=headers)).json() == []

    p_neg = await user.http_client.post(
        "/api/v1/produits",
        headers=headers,
        json={"nom": "Remise Fidélité", "prix_unitaire_centimes": -1500, "taux_tva_pour_mille": 100},
    )
    assert p_neg.status_code == 201
    assert p_neg.json()["prix_unitaire_centimes"] == -1500
    p_neg_id = p_neg.json()["id"]
    p_neg_maj = await user.http_client.put(
        f"/api/v1/produits/{p_neg_id}",
        headers=headers,
        json={"nom": "Remise Fidélité", "prix_unitaire_centimes": -2200, "taux_tva_pour_mille": 100},
    )
    assert p_neg_maj.status_code == 200
    assert p_neg_maj.json()["prix_unitaire_centimes"] == -2200

    # Taxes de séjour
    ts = await user.http_client.post(
        "/api/v1/taxes-sejour",
        headers=headers,
        json={"nom": "Taxe Saisonnière", "prix_unitaire_centimes": 250, "mode_calcul": "par_adulte_et_nuit"},
    )
    assert ts.status_code == 201
    ts_id = ts.json()["id"]
    est = await user.http_client.get(
        "/api/v1/taxes-sejour/estimation?date_debut=2026-12-20&date_fin=2026-12-22&adultes=2&enfants=1",
        headers=headers,
    )
    assert est.status_code == 200
    assert est.json()["taxe_sejour_centimes"] == 800  # taxe par défaut 200 * 2 adultes * 2 nuits
    assert (
        await user.http_client.patch(f"/api/v1/taxes-sejour/{ts_id}/actif", headers=headers, json={"actif": False})
    ).json()["actif"] is False
    assert (await user.http_client.delete(f"/api/v1/taxes-sejour/{ts_id}", headers=headers)).status_code == 204

    # Étiquettes
    et = await user.http_client.post("/api/v1/etiquettes", headers=headers, json={"nom": "VIP", "couleur": "#10b981"})
    assert et.status_code == 201
    et_id = et.json()["id"]
    assert (
        await user.http_client.put(
            f"/api/v1/etiquettes/{et_id}", headers=headers, json={"nom": "VIP Gold", "couleur": "#eab308"}
        )
    ).json()["nom"] == "VIP Gold"
    assert (await user.http_client.delete(f"/api/v1/etiquettes/{et_id}", headers=headers)).status_code == 204

    # Modes de paiement
    mp = await user.http_client.post(
        "/api/v1/modes-paiement",
        headers=headers,
        json={"libelle": "Chèque Vacances", "ota": False},
    )
    assert mp.status_code == 201
    code = mp.json()["code"]
    assert (
        await user.http_client.put(
            f"/api/v1/modes-paiement/{code}",
            headers=headers,
            json={"libelle": "ANCV", "ota": False},
        )
    ).json()["libelle"] == "ANCV"
    assert (
        await user.http_client.patch(f"/api/v1/modes-paiement/{code}/actif", headers=headers, json={"actif": False})
    ).json()["actif"] is False

    # Dashboards
    exp = await user.http_client.get("/api/v1/dashboard/exploitation", headers=headers)
    assert exp.status_code == 200
    assert "indicateurs" in exp.json() and "caisse" in exp.json()

    pil = await user.http_client.get("/api/v1/dashboard/pilotage?periode=30_derniers_jours", headers=headers)
    assert pil.status_code == 200
    assert pil.json()["periode"] == "30_derniers_jours"
