from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from nicegui.testing import User as NiceguiUser
from sqlmodel import Session, select

from ma_receptionniste import api_cles, facturation_pdf
from ma_receptionniste.administration import creer_hotel_avec_admin
from ma_receptionniste.api_cles import ScopeApi, creer_cle_api, definir_api_active
from ma_receptionniste.auth import register_user
from ma_receptionniste.db import get_session
from ma_receptionniste.models import Historique, Reservation
from ma_receptionniste.tenant import contexte_hotel

_MDP = "ReservationsApi2026!"


def _preparer_cle(
    base,
    hotel_id: int,
    monkeypatch: pytest.MonkeyPatch,
    nom: str = "Channel Manager",
) -> tuple[int, dict[str, str]]:
    with Session(base) as session:
        admin = register_user(
            session,
            f"admin.{hotel_id}@example.com",
            "Admin Resa",
            _MDP,
            hotel_id=hotel_id,
            est_admin=True,
        )
        session.expunge(admin)
    monkeypatch.setattr(api_cles, "current_user", lambda: admin)
    with contexte_hotel(hotel_id):
        definir_api_active(True, mot_de_passe_admin=_MDP)
        creation = creer_cle_api(nom, [s.value for s in ScopeApi], mot_de_passe_admin=_MDP)
    return creation.cle.id, {"Authorization": f"Bearer {creation.secret}"}


def _mocker_pdf(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_convertir_pdf(odt: Path, dossier_sortie: Path) -> Path:
        dossier_sortie.mkdir(parents=True, exist_ok=True)
        cible = dossier_sortie / f"{odt.stem}.pdf"
        cible.write_bytes(b"%PDF-1.4\n%api-test-pdf\n")
        return cible

    monkeypatch.setattr(facturation_pdf, "convertir_pdf", fake_convertir_pdf)


async def test_cycle_complet_reservation_facturation_tracabilite_et_isolation(
    user: NiceguiUser,
    base,
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mocker_pdf(monkeypatch)
    cle_id, headers = _preparer_cle(base, hotel_defaut_id, monkeypatch, nom="Bot Réception")

    # Identité de facturation + catalogue de base via l'API
    assert (
        await user.http_client.put(
            "/api/v1/hotel/identite-facturation",
            headers=headers,
            json={
                "nom_commercial": "Hôtel Panorama",
                "denomination": "Panorama SAS",
                "forme_juridique": "sas",
                "adresse_siege": "1 quai du Port\n29200 Brest",
                "siren": "123456789",
                "siret": "12345678900012",
                "regime_tva": "assujetti",
                "taux_hebergement_pour_mille": 100,
                "delai_paiement_jours": 0,
            },
        )
    ).status_code == 200

    type_id = (
        await user.http_client.post(
            "/api/v1/types-chambre",
            headers=headers,
            json={"libelle": "Double", "nom_raccourci": "DBL", "prix_defaut": 100.0},
        )
    ).json()["id"]
    c101 = (
        await user.http_client.post(
            "/api/v1/chambres", headers=headers, json={"nom": "101", "type_chambre_id": type_id}
        )
    ).json()["id"]
    c102 = (
        await user.http_client.post(
            "/api/v1/chambres", headers=headers, json={"nom": "102", "type_chambre_id": type_id}
        )
    ).json()["id"]
    p_pdj = (
        await user.http_client.post(
            "/api/v1/produits",
            headers=headers,
            json={
                "nom": "Petit-Déjeuner",
                "prix_unitaire_centimes": 1200,
                "taux_tva_pour_mille": 100,
                "recurrent": True,
            },
        )
    ).json()["id"]
    etiquette_id = (
        await user.http_client.post("/api/v1/etiquettes", headers=headers, json={"nom": "Calme", "couleur": "#3b82f6"})
    ).json()["id"]
    taxe_catalogue_id = (await user.http_client.get("/api/v1/taxes-sejour", headers=headers)).json()[0]["id"]
    client_id = (
        await user.http_client.post(
            "/api/v1/clients",
            headers=headers,
            json={"nom": "LE CLOEREC", "adresse": "5 rue Pasteur\n29200 Brest", "email": "lc@example.com"},
        )
    ).json()["id"]

    debut = date.today()
    fin = debut + timedelta(days=2)

    # 1. Atomicité : une création avec séjour invalide ne crée pas de réservation orpheline
    bad_resa = await user.http_client.post(
        "/api/v1/reservations",
        headers=headers,
        json={
            "client_id": client_id,
            "sejours": [{"chambre_id": c101, "date_debut": fin.isoformat(), "date_fin": debut.isoformat()}],
        },
    )
    assert bad_resa.status_code == 400
    assert (await user.http_client.get("/api/v1/reservations", headers=headers)).json()["total"] == 0

    # 2. Création atomique valide + check-in
    resa_res = await user.http_client.post(
        "/api/v1/reservations",
        headers=headers,
        json={
            "client_id": client_id,
            "partenaire": "Direct",
            "nom_occupant": "Bernard Le Cloerec",
            "heure_check_in": "15h00",
            "notes": "Lit double souhaité",
            "sejours": [
                {
                    "chambre_id": c101,
                    "date_debut": debut.isoformat(),
                    "date_fin": fin.isoformat(),
                    "adultes": 2,
                    "prix_nuit_centimes": 10000,
                }
            ],
        },
    )
    assert resa_res.status_code == 201
    resa = resa_res.json()
    res_uuid = resa["uuid"]
    sejour_id = resa["lignes"][0]["id"]

    # Check-in -> chambre non prête
    arr = await user.http_client.patch(
        f"/api/v1/reservations/{res_uuid}/sejours/{sejour_id}/arrivee",
        headers=headers,
        json={"arrive": True},
    )
    assert arr.status_code == 200
    assert arr.json()["arrive"] is True
    assert (await user.http_client.get(f"/api/v1/chambres/{c101}", headers=headers)).json()["etat"] == "non_pret"

    # Mise à jour fiche + note manuelle + étiquette + taxe de séjour
    assert (
        await user.http_client.patch(
            f"/api/v1/reservations/{res_uuid}",
            headers=headers,
            json={"heure_check_out": "11:00"},
        )
    ).json()["reservation"]["heure_check_out"] == "11:00"
    assert (
        await user.http_client.post(
            f"/api/v1/reservations/{res_uuid}/notes",
            headers=headers,
            json={"description": "Appel confirmé"},
        )
    ).status_code == 201
    assert (
        await user.http_client.put(
            f"/api/v1/reservations/{res_uuid}/sejours/{sejour_id}/etiquettes/{etiquette_id}",
            headers=headers,
        )
    ).status_code == 200

    # Consommation récurrente + décocher une date + modification quantité
    conso = await user.http_client.post(
        f"/api/v1/reservations/{res_uuid}/consommations",
        headers=headers,
        json={"produit_id": p_pdj, "quantite": 2},
    )
    assert conso.status_code == 201
    conso_id = conso.json()["id"]
    assert conso.json()["quantite"] == 4
    conso_date = await user.http_client.patch(
        f"/api/v1/reservations/{res_uuid}/consommations/{conso_id}/dates",
        headers=headers,
        json={"chambre_id": c101, "jour": (debut + timedelta(days=1)).isoformat(), "coche": False},
    )
    assert conso_date.status_code == 200
    assert conso_date.json()["quantite"] == 2

    # Délogement (simulation puis exécution vers c102)
    simu = await user.http_client.post(
        "/api/v1/sejours/deloger",
        headers=headers,
        json={"deplacements": {str(sejour_id): c102}, "verifier_seulement": True},
    )
    assert simu.status_code == 200
    assert simu.json()["deplacements_valides"] is True
    delog = await user.http_client.post(
        "/api/v1/sejours/deloger",
        headers=headers,
        json={"deplacements": {str(sejour_id): c102}, "verifier_seulement": False},
    )
    assert delog.status_code == 200
    assert delog.json()["nb_deplaces"] == 1

    # Règlements
    reg = await user.http_client.post(
        f"/api/v1/reservations/{res_uuid}/reglements",
        headers=headers,
        json={"mode": "carte", "montant_centimes": 10000},
    )
    assert reg.status_code == 201
    reg_id = reg.json()["id"]
    assert (
        await user.http_client.patch(
            f"/api/v1/reservations/{res_uuid}/reglements/{reg_id}",
            headers=headers,
            json={"mode": "especes", "montant_centimes": 12000, "jour": debut.isoformat()},
        )
    ).json()["montant_centimes"] == 12000

    # Appartenance stricte entre réservations : une autre réservation ne peut pas toucher aux lignes de res_uuid
    autre_resa = (
        await user.http_client.post("/api/v1/reservations", headers=headers, json={"nom_occupant": "Autre"})
    ).json()
    autre_uuid = autre_resa["uuid"]
    assert (
        await user.http_client.patch(
            f"/api/v1/reservations/{autre_uuid}/sejours/{sejour_id}",
            headers=headers,
            json={"adultes": 1},
        )
    ).status_code == 404
    assert (
        await user.http_client.delete(
            f"/api/v1/reservations/{autre_uuid}/consommations/{conso_id}",
            headers=headers,
        )
    ).status_code == 404
    assert (
        await user.http_client.delete(
            f"/api/v1/reservations/{autre_uuid}/reglements/{reg_id}",
            headers=headers,
        )
    ).status_code == 404

    # Annulation avec motif puis reprise + no-show puis reprise + facturation autorisée sur annulée/no-show
    annul_resp = await user.http_client.post(
        f"/api/v1/reservations/{autre_uuid}/annuler",
        headers=headers,
        json={"motif": "Annulation client"},
    )
    assert annul_resp.status_code == 200
    assert annul_resp.json()["reservation"]["statut"] == "annulee"
    assert annul_resp.json()["reservation"]["motif_annulation"] == "Annulation client"
    assert (
        await user.http_client.post(f"/api/v1/reservations/{autre_uuid}/reprendre", headers=headers)
    ).status_code == 200
    ns_resp = await user.http_client.post(
        f"/api/v1/reservations/{autre_uuid}/no-show",
        headers=headers,
        json={"motif": "Absent 22h"},
    )
    assert ns_resp.status_code == 200
    assert ns_resp.json()["reservation"]["statut"] == "no_show"
    assert ns_resp.json()["reservation"]["motif_annulation"] == "Absent 22h"
    assert (
        await user.http_client.get(f"/api/v1/reservations/{autre_uuid}/elements-facturables", headers=headers)
    ).status_code == 200
    assert (
        await user.http_client.post(f"/api/v1/reservations/{autre_uuid}/reprendre", headers=headers)
    ).status_code == 200
    assert (
        await user.http_client.post(f"/api/v1/reservations/{autre_uuid}/annuler", headers=headers)
    ).status_code == 200
    assert (
        await user.http_client.post(f"/api/v1/reservations/{autre_uuid}/reprendre", headers=headers)
    ).status_code == 200

    # Facturation & Devis
    elems = await user.http_client.get(f"/api/v1/reservations/{res_uuid}/elements-facturables", headers=headers)
    assert elems.status_code == 200
    assert len(elems.json()["sejours"]) == 1

    apercu = await user.http_client.post(f"/api/v1/reservations/{res_uuid}/factures/apercu", headers=headers)
    assert apercu.status_code == 200

    # Émission sans Idempotency-Key -> 400
    assert (
        await user.http_client.post(f"/api/v1/reservations/{res_uuid}/factures", headers=headers)
    ).status_code == 400

    cle_idem = str(uuid4())
    fac_1 = await user.http_client.post(
        f"/api/v1/reservations/{res_uuid}/factures",
        headers={**headers, "Idempotency-Key": cle_idem},
    )
    assert fac_1.status_code == 201
    fac_uuid = fac_1.json()["uuid"]
    assert fac_1.json()["numero"] == 1

    # Rejeu idempotent -> même facture ; réutilisation sur autre réservation -> 409
    fac_2 = await user.http_client.post(
        f"/api/v1/reservations/{res_uuid}/factures",
        headers={**headers, "Idempotency-Key": cle_idem},
    )
    assert fac_2.status_code == 201
    assert fac_2.json()["uuid"] == fac_uuid
    assert (
        await user.http_client.post(
            f"/api/v1/reservations/{autre_uuid}/factures",
            headers={**headers, "Idempotency-Key": cle_idem},
        )
    ).status_code == 409

    # PDF facture
    pdf_fac = await user.http_client.get(f"/api/v1/factures/{fac_uuid}/pdf", headers=headers)
    assert pdf_fac.status_code == 200
    assert pdf_fac.headers["content-type"] == "application/pdf"
    assert pdf_fac.content.startswith(b"%PDF-1.4")

    # Avoir d'annulation
    avoir = await user.http_client.post(
        f"/api/v1/factures/{fac_uuid}/avoir",
        headers={**headers, "Idempotency-Key": str(uuid4())},
    )
    assert avoir.status_code == 201
    assert avoir.json()["type_facture"] == "avoir"
    assert (await user.http_client.get(f"/api/v1/factures/{fac_uuid}", headers=headers)).json()["est_annulee"] is True

    # Devis + PDF
    devis = await user.http_client.post(f"/api/v1/reservations/{res_uuid}/devis", headers=headers)
    assert devis.status_code == 201
    devis_uuid = devis.json()["uuid"]
    assert (await user.http_client.get(f"/api/v1/devis/{devis_uuid}", headers=headers)).status_code == 200
    pdf_devis = await user.http_client.get(f"/api/v1/devis/{devis_uuid}/pdf", headers=headers)
    assert pdf_devis.status_code == 200
    assert pdf_devis.content.startswith(b"%PDF-1.4")

    docs = await user.http_client.get("/api/v1/documents-facturation", headers=headers)
    assert docs.status_code == 200
    assert docs.json()["total"] == 3

    # Vérification taxe de séjour manuelle après avoir (ligne déverrouillée)
    ts_ajout = await user.http_client.post(
        f"/api/v1/reservations/{res_uuid}/sejours/{sejour_id}/taxes-sejour",
        headers=headers,
        json={"taxe_sejour_id": taxe_catalogue_id, "statut_collecte": "collectee_ota"},
    )
    assert ts_ajout.status_code == 201
    ts_ligne_id = ts_ajout.json()["id"]
    assert (
        await user.http_client.patch(
            f"/api/v1/reservations/{res_uuid}/sejours/{sejour_id}/taxes-sejour/{ts_ligne_id}",
            headers=headers,
            json={"statut_collecte": "exoneree", "motif_exoneration": "Enfant"},
        )
    ).json()["statut_collecte"] == "exoneree"
    assert (
        await user.http_client.delete(
            f"/api/v1/reservations/{res_uuid}/sejours/{sejour_id}/taxes-sejour/{ts_ligne_id}",
            headers=headers,
        )
    ).status_code == 204
    assert (
        await user.http_client.post(
            f"/api/v1/reservations/{res_uuid}/sejours/{sejour_id}/taxes-sejour/resynchroniser",
            headers=headers,
        )
    ).status_code == 200

    # Traçabilité Historique + Dashboard + Fiche
    fiche_api = (await user.http_client.get(f"/api/v1/reservations/{res_uuid}", headers=headers)).json()
    assert fiche_api["historique"]
    assert all(h["auteur"] == "API · Bot Réception" for h in fiche_api["historique"])

    dash = (await user.http_client.get("/api/v1/dashboard/exploitation", headers=headers)).json()
    assert any(item["auteur"] == "API · Bot Réception" for item in dash["activite"])

    with contexte_hotel(hotel_defaut_id), get_session(hotel_defaut_id) as session:
        autre_id = session.exec(select(Reservation.id).where(Reservation.uuid == autre_uuid)).one()
        hist_annul = session.exec(
            select(Historique).where(
                Historique.reservation_id == autre_id,
                Historique.description == "Réservation annulée",
            )
        ).one()
        assert hist_annul.user_id is None
        assert hist_annul.cle_api_id == cle_id
        assert hist_annul.auteur_api == "Bot Réception"

    # Isolation cross-tenant stricte : un deuxième hôtel ne voit rien de l'hôtel A
    hotel_b = creer_hotel_avec_admin(
        nom="Hôtel B Cross API",
        slug="hotel-b-cross-api",
        admin_email="admin.cross.b@example.com",
        admin_nom="Admin Cross B",
        admin_mot_de_passe=_MDP,
        verifier_droits=False,
    )
    assert hotel_b.hotel.id is not None
    monkeypatch.setattr(api_cles, "current_user", lambda: hotel_b.admin)
    with contexte_hotel(hotel_b.hotel.id):
        definir_api_active(True, mot_de_passe_admin=_MDP)
        cle_b = creer_cle_api("Clé B", [s.value for s in ScopeApi], mot_de_passe_admin=_MDP)
    headers_b = {"Authorization": f"Bearer {cle_b.secret}"}

    assert (await user.http_client.get(f"/api/v1/reservations/{res_uuid}", headers=headers_b)).status_code == 404
    assert (await user.http_client.get(f"/api/v1/factures/{fac_uuid}", headers=headers_b)).status_code == 404
    assert (await user.http_client.get(f"/api/v1/devis/{devis_uuid}", headers=headers_b)).status_code == 404
    assert (await user.http_client.get(f"/api/v1/clients/{client_id}", headers=headers_b)).status_code == 404
    assert (await user.http_client.get(f"/api/v1/chambres/{c101}", headers=headers_b)).status_code == 404
    assert (await user.http_client.get("/api/v1/reservations", headers=headers_b)).json()["total"] == 0


async def test_produits_et_consommations_prix_negatifs_via_api(
    user: NiceguiUser,
    base,
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, headers = _preparer_cle(base, hotel_defaut_id, monkeypatch, nom="Bot Remises")
    p_neg = await user.http_client.post(
        "/api/v1/produits",
        headers=headers,
        json={"nom": "Remise API", "prix_unitaire_centimes": -1500, "taux_tva_pour_mille": 100},
    )
    assert p_neg.status_code == 201
    p_neg_id = p_neg.json()["id"]

    p_pos = await user.http_client.post(
        "/api/v1/produits",
        headers=headers,
        json={"nom": "Boisson API", "prix_unitaire_centimes": 400, "taux_tva_pour_mille": 100},
    )
    assert p_pos.status_code == 201
    p_pos_id = p_pos.json()["id"]

    res_uuid = (
        await user.http_client.post("/api/v1/reservations", headers=headers, json={"nom_occupant": "Client Remise"})
    ).json()["uuid"]

    # Consommation issue d'un produit à prix négatif sans prix explicite
    conso_catalogue = await user.http_client.post(
        f"/api/v1/reservations/{res_uuid}/consommations",
        headers=headers,
        json={"produit_id": p_neg_id, "quantite": 1},
    )
    assert conso_catalogue.status_code == 201
    assert conso_catalogue.json()["prix_unitaire_centimes"] == -1500
    assert conso_catalogue.json()["montant"] == -1500

    # Consommation d'un produit positif avec prix négatif surchargé
    conso_surcharge = await user.http_client.post(
        f"/api/v1/reservations/{res_uuid}/consommations",
        headers=headers,
        json={"produit_id": p_pos_id, "quantite": 1, "prix_unitaire_centimes": -500},
    )
    assert conso_surcharge.status_code == 201
    assert conso_surcharge.json()["prix_unitaire_centimes"] == -500

    # Consommation libre à prix négatif
    conso_libre = await user.http_client.post(
        f"/api/v1/reservations/{res_uuid}/consommations",
        headers=headers,
        json={"libelle": "Geste commercial", "quantite": 2, "prix_unitaire_centimes": -400},
    )
    assert conso_libre.status_code == 201
    assert conso_libre.json()["montant"] == -800

    # Modification vers un autre prix négatif
    conso_id = conso_surcharge.json()["id"]
    conso_patch = await user.http_client.patch(
        f"/api/v1/reservations/{res_uuid}/consommations/{conso_id}",
        headers=headers,
        json={"quantite": 2, "prix_unitaire_centimes": -750},
    )
    assert conso_patch.status_code == 200
    assert conso_patch.json()["prix_unitaire_centimes"] == -750
    assert conso_patch.json()["montant"] == -1500
