from __future__ import annotations

from datetime import date, timedelta
from uuid import uuid4

import pytest
from faux_wubook import DOUBLE_CLASSIQUE, FauxWubook
from nicegui.testing import User as NiceguiUser
from sqlmodel import Session

from ma_receptionniste import api_cles
from ma_receptionniste.administration import creer_hotel_avec_admin
from ma_receptionniste.api_cles import ScopeApi, creer_cle_api, definir_api_active
from ma_receptionniste.auth import register_user
from ma_receptionniste.db import get_session
from ma_receptionniste.models import ChambreTarif, TypeChambre
from ma_receptionniste.photos_types import ajouter_photo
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


def _creer_cle_scopes(
    base,
    hotel_id: int,
    monkeypatch: pytest.MonkeyPatch,
    *,
    email: str,
    nom: str,
    scopes: list[str],
    anonymisee: bool = False,
) -> dict[str, str]:
    with Session(base) as session:
        admin = register_user(session, email, f"Admin {nom}", _MDP, hotel_id=hotel_id, est_admin=True)
        session.expunge(admin)
    monkeypatch.setattr(api_cles, "current_user", lambda: admin)
    with contexte_hotel(hotel_id):
        definir_api_active(True, mot_de_passe_admin=_MDP)
        creation = creer_cle_api(nom, scopes, anonymisee=anonymisee, mot_de_passe_admin=_MDP)
    return {"Authorization": f"Bearer {creation.secret}"}


async def test_types_et_virtuelles_options_validation_et_suppression_via_api(
    user: NiceguiUser,
    base,
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = _creer_cle_complete(base, hotel_defaut_id, monkeypatch)

    # Création puis lecture d'un type avec toutes les nouvelles options
    t_res = await user.http_client.post(
        "/api/v1/types-chambre",
        headers=headers,
        json={
            "libelle": "Suite Panorama",
            "nom_raccourci": "SP",
            "prix_defaut": 180.0,
            "prix_mini": 120.0,
            "prix_maxi": 260.0,
            "capacite": 4,
            "nature": "villa",
            "channel_manager_uniquement": True,
            "description": "Terrasse plein sud",
        },
    )
    assert t_res.status_code == 201
    type_cree = t_res.json()
    type_id = type_cree["id"]
    assert type_cree["capacite"] == 4
    assert type_cree["prix_maxi"] == 260.0
    assert type_cree["nature"] == "villa"
    assert type_cree["channel_manager_uniquement"] is True
    assert type_cree["description"] == "Terrasse plein sud"
    assert type_cree["a_supprimer"] is False
    assert type_cree["photos"] == []

    types_lus = (await user.http_client.get("/api/v1/types-chambre", headers=headers)).json()
    type_lu = next(t for t in types_lus if t["id"] == type_id)
    assert (type_lu["capacite"], type_lu["prix_maxi"], type_lu["nature"]) == (4, 260.0, "villa")

    # Création puis lecture d'une chambre virtuelle avec toutes les nouvelles options
    v_res = await user.http_client.post(
        "/api/v1/chambres-virtuelles",
        headers=headers,
        json={
            "type_chambre_id": type_id,
            "nom_raccourci": "SP2",
            "nom": "Suite Famille",
            "prix_defaut": 160.0,
            "prix_mini": 100.0,
            "prix_maxi": 240.0,
            "capacite": 3,
            "enfants": 1,
            "baisse_disponibilite": 1,
            "channel_manager_uniquement": False,
            "description": "Offre famille",
        },
    )
    assert v_res.status_code == 201
    virt_creee = v_res.json()
    virt_id = virt_creee["id"]
    assert virt_creee["nom"] == "Suite Famille"
    assert virt_creee["capacite"] == 3
    assert virt_creee["enfants"] == 1
    assert virt_creee["baisse_disponibilite"] == 1
    assert virt_creee["prix_maxi"] == 240.0
    assert virt_creee["channel_manager_uniquement"] is False
    assert virt_creee["a_supprimer"] is False

    virtuelles_lues = (await user.http_client.get("/api/v1/chambres-virtuelles", headers=headers)).json()
    virt_lue = next(v for v in virtuelles_lues if v["id"] == virt_id)
    assert (virt_lue["nom"], virt_lue["capacite"], virt_lue["enfants"], virt_lue["baisse_disponibilite"]) == (
        "Suite Famille",
        3,
        1,
        1,
    )
    assert (virt_lue["prix_maxi"], virt_lue["channel_manager_uniquement"]) == (240.0, False)

    # PUT avec les seuls anciens champs : les nouvelles valeurs sont gardées
    t_put_ancien = await user.http_client.put(
        f"/api/v1/types-chambre/{type_id}",
        headers=headers,
        json={
            "libelle": "Suite Panorama Maj",
            "nom_raccourci": "SP",
            "prix_defaut": 190.0,
            "prix_mini": 120.0,
            "channel_manager_uniquement": True,
            "description": "Vue mer",
        },
    )
    assert t_put_ancien.status_code == 200
    assert t_put_ancien.json()["libelle"] == "Suite Panorama Maj"
    assert t_put_ancien.json()["capacite"] == 4
    assert t_put_ancien.json()["prix_maxi"] == 260.0
    assert t_put_ancien.json()["nature"] == "villa"

    # PUT avec capacite seule en plus : seule elle change
    t_put_capacite = await user.http_client.put(
        f"/api/v1/types-chambre/{type_id}",
        headers=headers,
        json={
            "libelle": "Suite Panorama Maj",
            "nom_raccourci": "SP",
            "prix_defaut": 190.0,
            "prix_mini": 120.0,
            "channel_manager_uniquement": True,
            "description": "Vue mer",
            "capacite": 5,
        },
    )
    assert t_put_capacite.status_code == 200
    assert t_put_capacite.json()["capacite"] == 5
    assert t_put_capacite.json()["prix_maxi"] == 260.0
    assert t_put_capacite.json()["nature"] == "villa"

    # Même règle sur chambre virtuelle
    v_put_ancien = await user.http_client.put(
        f"/api/v1/chambres-virtuelles/{virt_id}",
        headers=headers,
        json={
            "nom_raccourci": "SP2",
            "prix_defaut": 165.0,
            "prix_mini": 100.0,
            "description": "Offre famille maj",
        },
    )
    assert v_put_ancien.status_code == 200
    assert v_put_ancien.json()["nom"] == "Suite Famille"
    assert v_put_ancien.json()["capacite"] == 3
    assert v_put_ancien.json()["enfants"] == 1
    assert v_put_ancien.json()["baisse_disponibilite"] == 1
    assert v_put_ancien.json()["prix_maxi"] == 240.0
    assert v_put_ancien.json()["channel_manager_uniquement"] is False

    v_put_capacite = await user.http_client.put(
        f"/api/v1/chambres-virtuelles/{virt_id}",
        headers=headers,
        json={
            "nom_raccourci": "SP2",
            "prix_defaut": 165.0,
            "prix_mini": 100.0,
            "description": "Offre famille maj",
            "capacite": 4,
        },
    )
    assert v_put_capacite.status_code == 200
    assert v_put_capacite.json()["capacite"] == 4
    assert v_put_capacite.json()["nom"] == "Suite Famille"
    assert v_put_capacite.json()["enfants"] == 1
    assert v_put_capacite.json()["baisse_disponibilite"] == 1
    assert v_put_capacite.json()["prix_maxi"] == 240.0
    assert v_put_capacite.json()["channel_manager_uniquement"] is False

    # Valeurs refusées
    r_prix = await user.http_client.post(
        "/api/v1/types-chambre",
        headers=headers,
        json={"libelle": "Borne invalide", "prix_defaut": 100.0, "prix_mini": 150.0, "prix_maxi": 100.0},
    )
    assert r_prix.status_code == 400
    assert r_prix.json()["code"] == "catalogue_invalide"

    r_enfants = await user.http_client.post(
        "/api/v1/chambres-virtuelles",
        headers=headers,
        json={
            "type_chambre_id": type_id,
            "nom_raccourci": "ENF",
            "prix_defaut": 100.0,
            "prix_mini": 50.0,
            "capacite": 2,
            "enfants": 2,
        },
    )
    assert r_enfants.status_code == 400
    assert r_enfants.json()["code"] == "catalogue_invalide"

    r_nature = await user.http_client.post(
        "/api/v1/types-chambre",
        headers=headers,
        json={"libelle": "Nature invalide", "nature": "igloo"},
    )
    assert r_nature.status_code == 422
    assert r_nature.json()["code"] == "validation_invalide"

    # DELETE d'un type inconnu de WuBook : disparu
    assert (await user.http_client.delete(f"/api/v1/chambres-virtuelles/{virt_id}", headers=headers)).status_code == 204
    assert (await user.http_client.delete(f"/api/v1/types-chambre/{type_id}", headers=headers)).status_code == 204
    assert not any(
        t["id"] == type_id for t in (await user.http_client.get("/api/v1/types-chambre", headers=headers)).json()
    )

    # DELETE d'un type connu de WuBook : 204, toujours présent avec a_supprimer vrai
    with contexte_hotel(hotel_defaut_id), get_session() as session:
        session.add(ChambreTarif(wubook_id=4242, nom="Type WuBook"))
        type_wb = TypeChambre(libelle="Type WuBook", nom_raccourci="TWB", wubook_id=4242)
        session.add(type_wb)
        session.commit()
        wb_type_id = type_wb.id
        assert wb_type_id is not None

    r_del_wb = await user.http_client.delete(f"/api/v1/types-chambre/{wb_type_id}", headers=headers)
    assert r_del_wb.status_code == 204
    types_apres = (await user.http_client.get("/api/v1/types-chambre", headers=headers)).json()
    type_wb_apres = next(t for t in types_apres if t["id"] == wb_type_id)
    assert type_wb_apres["a_supprimer"] is True


async def test_photos_types_chambre_via_api(
    user: NiceguiUser,
    base,
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
    headers = _creer_cle_complete(base, hotel_defaut_id, monkeypatch)
    headers_sans_read = _creer_cle_scopes(
        base,
        hotel_defaut_id,
        monkeypatch,
        email="sans.chambres@hotel-panorama.fr",
        nom="Sans chambres",
        scopes=[ScopeApi.hotel_read.value],
    )
    headers_anonyme = _creer_cle_scopes(
        base,
        hotel_defaut_id,
        monkeypatch,
        email="anonyme.chambres@hotel-panorama.fr",
        nom="Anonyme chambres",
        scopes=[ScopeApi.chambres_read.value],
        anonymisee=True,
    )

    t_res = await user.http_client.post("/api/v1/types-chambre", headers=headers, json={"libelle": "Double Photo"})
    assert t_res.status_code == 201
    type_id = t_res.json()["id"]
    with contexte_hotel(hotel_defaut_id):
        ajouter_photo(type_id, "chambre.png", png)

    type_lu = next(
        t for t in (await user.http_client.get("/api/v1/types-chambre", headers=headers)).json() if t["id"] == type_id
    )
    assert len(type_lu["photos"]) == 1
    photo_uuid = type_lu["photos"][0]["uuid"]

    r_photo = await user.http_client.get(f"/api/v1/types-chambre/photos/{photo_uuid}", headers=headers)
    assert r_photo.status_code == 200
    assert r_photo.content == png
    assert r_photo.headers["content-type"].startswith("image/png")
    assert r_photo.headers["x-content-type-options"] == "nosniff"
    assert r_photo.headers["content-disposition"] == "inline"
    assert r_photo.headers["cache-control"] == "private, max-age=86400"

    r_anonyme = await user.http_client.get(f"/api/v1/types-chambre/photos/{photo_uuid}", headers=headers_anonyme)
    assert r_anonyme.status_code == 200
    assert r_anonyme.content == png

    r_inconnu = await user.http_client.get(f"/api/v1/types-chambre/photos/{uuid4()}", headers=headers)
    assert r_inconnu.status_code == 404
    assert r_inconnu.json()["code"] == "introuvable"

    r_refus = await user.http_client.get(f"/api/v1/types-chambre/photos/{photo_uuid}", headers=headers_sans_read)
    assert r_refus.status_code == 403
    assert r_refus.json()["code"] == "scope_insuffisant"

    hotel_b = creer_hotel_avec_admin(
        nom="Hôtel Photo B",
        slug="hotel-photo-b",
        admin_email="admin.photo.b@example.com",
        admin_nom="Admin Photo B",
        admin_mot_de_passe=_MDP,
        verifier_droits=False,
    )
    assert hotel_b.hotel.id is not None
    monkeypatch.setattr(api_cles, "current_user", lambda: hotel_b.admin)
    with contexte_hotel(hotel_b.hotel.id):
        definir_api_active(True, mot_de_passe_admin=_MDP)
        cle_b = creer_cle_api("Clé Photo B", [ScopeApi.chambres_read.value], mot_de_passe_admin=_MDP)

    r_autre_hotel = await user.http_client.get(
        f"/api/v1/types-chambre/photos/{photo_uuid}",
        headers={"Authorization": f"Bearer {cle_b.secret}"},
    )
    assert r_autre_hotel.status_code == 404
    assert r_autre_hotel.json()["code"] == "introuvable"


async def test_lire_types_wubook_via_api(
    user: NiceguiUser,
    base,
    hotel_defaut_id: int,
    faux_wubook: FauxWubook,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del faux_wubook
    headers = _creer_cle_complete(base, hotel_defaut_id, monkeypatch)
    headers_read = _creer_cle_scopes(
        base,
        hotel_defaut_id,
        monkeypatch,
        email="read.wb@hotel-panorama.fr",
        nom="Lecture chambres",
        scopes=[ScopeApi.chambres_read.value],
    )

    with contexte_hotel(hotel_defaut_id), get_session() as session:
        type_local = TypeChambre(
            wubook_id=DOUBLE_CLASSIQUE,
            libelle="Ma Double Locale",
            prix_defaut=123.0,
            capacite=3,
        )
        session.add(type_local)
        session.commit()
        local_id = type_local.id
        assert local_id is not None

    r_refus = await user.http_client.post("/api/v1/types-chambre/wubook/lire", headers=headers_read)
    assert r_refus.status_code == 403
    assert r_refus.json()["code"] == "scope_insuffisant"

    r_lire = await user.http_client.post("/api/v1/types-chambre/wubook/lire", headers=headers)
    assert r_lire.status_code == 200
    donnees = r_lire.json()
    assert donnees["nb_types"] == 2
    assert donnees["nb_chambres_virtuelles"] == 2
    assert donnees["lue_le"] is not None
    assert donnees["nb_ecarts"] == 6

    types_apres = (await user.http_client.get("/api/v1/types-chambre", headers=headers)).json()
    local_apres = next(t for t in types_apres if t["id"] == local_id)
    assert local_apres["libelle"] == "Ma Double Locale"
    assert local_apres["prix_defaut"] == 123.0
    assert local_apres["capacite"] == 3
