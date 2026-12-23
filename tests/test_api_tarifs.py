from __future__ import annotations

from datetime import timedelta

import pytest
from faux_wubook import (
    DOUBLE_BALCON,
    DOUBLE_CLASSIQUE,
    NON_REMBOURSABLE,
    PARITE,
    SINGLE_CLASSIQUE,
    FauxWubook,
    Refus,
)
from httpx import ASGITransport, AsyncClient
from sqlmodel import Session
from test_tarifs import cellule, chambre_locale, plan_local

from ma_receptionniste import api_cles
from ma_receptionniste.api import creer_app_api
from ma_receptionniste.api_cles import ScopeApi, creer_cle_api, definir_api_active
from ma_receptionniste.auth import register_user
from ma_receptionniste.db import get_session, get_session_globale, initialiser_donnees_hotel
from ma_receptionniste.facturation import aujourd_hui_hotel
from ma_receptionniste.models import Hotel, PlanTarifaire, TypePlanTarifaire
from ma_receptionniste.tarifs import (
    SuiviChambre,
    Variation,
    creer_plan_journalier,
    definir_variations,
    modifier_prix,
)
from ma_receptionniste.tarifs_wubook import (
    comparer,
    executer_sync_auto_tarifs_en_attente,
    lire_wubook,
    reinitialiser_etat_sync_tarifs,
    sync_auto_tarifs_due,
)
from ma_receptionniste.tenant import contexte_hotel

_MDP = "TarifsApi2026!"


def _creer_cle(
    base,
    hotel_id: int,
    monkeypatch: pytest.MonkeyPatch,
    *,
    nom: str = "Clé tarifs",
    scopes: list[str] | None = None,
    anonymisee: bool = False,
    email: str | None = None,
) -> dict[str, str]:
    adresse = email or f"admin.{hotel_id}.{nom.lower().replace(' ', '_')}@example.com"
    with Session(base) as session:
        admin = register_user(session, adresse, "Admin Tarifs", _MDP, hotel_id=hotel_id, est_admin=True)
        session.expunge(admin)
    monkeypatch.setattr(api_cles, "current_user", lambda: admin)
    with contexte_hotel(hotel_id):
        definir_api_active(True, mot_de_passe_admin=_MDP)
        creation = creer_cle_api(
            nom,
            scopes if scopes is not None else [ScopeApi.tarifs_read.value, ScopeApi.tarifs_write.value],
            anonymisee=anonymisee,
            mot_de_passe_admin=_MDP,
        )
    return {"Authorization": f"Bearer {creation.secret}"}


def _client_api() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=creer_app_api()), base_url="http://test")


@pytest.fixture
def tarifs_prets(faux_wubook: FauxWubook) -> FauxWubook:
    lire_wubook()
    faux_wubook.appels.clear()
    return faux_wubook


async def test_auth_scopes_et_cle_anonymisee(
    base,
    hotel_defaut_id: int,
    tarifs_prets: FauxWubook,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del tarifs_prets
    jour = aujourd_hui_hotel()
    parite = plan_local(PARITE)
    double = chambre_locale(DOUBLE_CLASSIQUE)

    headers_hotel = _creer_cle(base, hotel_defaut_id, monkeypatch, nom="Hotel seul", scopes=[ScopeApi.hotel_read.value])
    headers_read = _creer_cle(
        base, hotel_defaut_id, monkeypatch, nom="Lecture", scopes=[ScopeApi.tarifs_read.value], email="r@example.com"
    )
    headers_anonyme = _creer_cle(
        base,
        hotel_defaut_id,
        monkeypatch,
        nom="Anonyme",
        scopes=[ScopeApi.tarifs_read.value, ScopeApi.tarifs_write.value],
        anonymisee=True,
        email="anon@example.com",
    )

    async with _client_api() as client:
        for chemin in ("/tarifs/chambres", "/tarifs/plans", f"/tarifs/plans/{parite}/prix", "/tarifs/sync-wubook"):
            r_sans = await client.get(chemin, headers=headers_hotel)
            assert r_sans.status_code == 403
            assert r_sans.json()["code"] == "scope_insuffisant"

            r_anon = await client.get(chemin, headers=headers_anonyme)
            assert r_anon.status_code == 200

        r_write_read = await client.put(
            f"/tarifs/plans/{parite}/prix",
            headers=headers_read,
            json={"modifications": [{"chambre_id": double, "jour": jour.isoformat(), "prix_centimes": 9500}]},
        )
        assert r_write_read.status_code == 403
        assert r_write_read.json()["code"] == "scope_insuffisant"

        r_patch_read = await client.patch(
            f"/tarifs/plans/{parite}/prix/plage",
            headers=headers_read,
            json={"chambre_ids": [double], "du": jour.isoformat(), "au": jour.isoformat(), "prix_centimes": 9500},
        )
        assert r_patch_read.status_code == 403
        assert r_patch_read.json()["code"] == "scope_insuffisant"

        r_post_read = await client.post("/tarifs/wubook/lire", headers=headers_read)
        assert r_post_read.status_code == 403
        assert r_post_read.json()["code"] == "scope_insuffisant"

        r_put_anon = await client.put(
            f"/tarifs/plans/{parite}/prix",
            headers=headers_anonyme,
            json={"modifications": [{"chambre_id": double, "jour": jour.isoformat(), "prix_centimes": 9500}]},
        )
        assert r_put_anon.status_code == 403
        assert r_put_anon.json()["code"] == "cle_anonymisee"

        r_patch_anon = await client.patch(
            f"/tarifs/plans/{parite}/prix/plage",
            headers=headers_anonyme,
            json={"chambre_ids": [double], "du": jour.isoformat(), "au": jour.isoformat(), "prix_centimes": 9500},
        )
        assert r_patch_anon.status_code == 403
        assert r_patch_anon.json()["code"] == "cle_anonymisee"

        r_post_anon = await client.post("/tarifs/wubook/lire", headers=headers_anonyme)
        assert r_post_anon.status_code == 403
        assert r_post_anon.json()["code"] == "cle_anonymisee"


async def test_lectures_chambres_plans_et_grille(
    base,
    hotel_defaut_id: int,
    tarifs_prets: FauxWubook,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del tarifs_prets
    jour = aujourd_hui_hotel()
    parite = plan_local(PARITE)
    virtuel = plan_local(NON_REMBOURSABLE)
    double = chambre_locale(DOUBLE_CLASSIQUE)
    headers = _creer_cle(base, hotel_defaut_id, monkeypatch)

    with get_session() as session:
        intensif = PlanTarifaire(nom="Ancien intensif", type_plan=TypePlanTarifaire.intensif)
        session.add(intensif)
        session.commit()
        intensif_id = intensif.id

    async with _client_api() as client:
        r_chambres = await client.get("/tarifs/chambres", headers=headers)
        assert r_chambres.status_code == 200
        chambres = r_chambres.json()
        assert [c["nom"] for c in chambres] == [
            "Double Classique",
            "Single Classique",
            "Double Balcon",
            "Single Balcon",
        ]
        assert chambres[1]["est_virtuelle"] is True
        assert chambres[0]["modifiable"] is True

        r_plans = await client.get("/tarifs/plans", headers=headers)
        assert r_plans.status_code == 200
        donnees_plans = r_plans.json()
        assert donnees_plans["wubook_tarifs_lus_le"] is not None
        assert len(donnees_plans["plans"]) == 4

        r_grille = await client.get(
            f"/tarifs/plans/{parite}/prix",
            headers=headers,
            params={
                "du": jour.isoformat(),
                "au": (jour + timedelta(days=1)).isoformat(),
                "chambre_ids": [double],
            },
        )
        assert r_grille.status_code == 200
        grille = r_grille.json()
        assert len(grille["chambres"]) == 1
        assert grille["chambres"][0]["chambre_id"] == double
        assert len(grille["jours"]) == 2
        assert grille["jours"][0]["prix"][0]["prix_centimes"] == 8500

        r_virtuel = await client.get(
            f"/tarifs/plans/{virtuel}/prix",
            headers=headers,
            params={"du": jour.isoformat(), "au": jour.isoformat(), "chambre_ids": [double]},
        )
        assert r_virtuel.status_code == 200
        assert r_virtuel.json()["jours"][0]["prix"][0]["prix_centimes"] == 7650

        assert (await client.get("/tarifs/plans/999999/prix", headers=headers)).status_code == 404
        r_ch_inconnue = await client.get(
            f"/tarifs/plans/{parite}/prix",
            headers=headers,
            params={"chambre_ids": [999999]},
        )
        assert r_ch_inconnue.status_code == 404

        r_intensif = await client.get(f"/tarifs/plans/{intensif_id}/prix", headers=headers)
        assert r_intensif.status_code == 400
        assert r_intensif.json()["code"] == "tarif_invalide"

        r_inversee = await client.get(
            f"/tarifs/plans/{parite}/prix",
            headers=headers,
            params={"du": (jour + timedelta(days=2)).isoformat(), "au": jour.isoformat()},
        )
        assert r_inversee.status_code == 422
        assert r_inversee.json()["code"] == "periode_invalide"

        r_longue = await client.get(
            f"/tarifs/plans/{parite}/prix",
            headers=headers,
            params={"du": jour.isoformat(), "au": (jour + timedelta(days=366)).isoformat()},
        )
        assert r_longue.status_code == 422
        assert r_longue.json()["code"] == "periode_trop_longue"


async def test_ecritures_hors_prod_locales_sans_appel_wubook(
    base,
    hotel_defaut_id: int,
    tarifs_prets: FauxWubook,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    jour = aujourd_hui_hotel()
    demain = jour + timedelta(days=1)
    parite = plan_local(PARITE)
    double = chambre_locale(DOUBLE_CLASSIQUE)
    single = chambre_locale(SINGLE_CLASSIQUE)
    definir_variations(parite, {single: SuiviChambre(double, Variation(-800))})
    headers = _creer_cle(base, hotel_defaut_id, monkeypatch)

    async with _client_api() as client:
        r_put = await client.put(
            f"/tarifs/plans/{parite}/prix",
            headers=headers,
            json={"modifications": [{"chambre_id": double, "jour": jour.isoformat(), "prix_centimes": 9500}]},
        )
        assert r_put.status_code == 200
        corps_put = r_put.json()
        assert corps_put["wubook_envoye"] is False
        assert corps_put["wubook_planifie"] is False
        assert corps_put["wubook_statut"] == "hors_prod"
        assert corps_put["nb_prix_modifies"] == 2
        assert corps_put["nb_cellules_planifiees"] == 0
        assert corps_put["prochain_envoi_le"] is None

        assert cellule(parite, DOUBLE_CLASSIQUE, jour).prix == 9500
        assert cellule(parite, SINGLE_CLASSIQUE, jour).prix == 8700

        r_patch = await client.patch(
            f"/tarifs/plans/{parite}/prix/plage",
            headers=headers,
            json={
                "chambre_ids": [double],
                "du": demain.isoformat(),
                "au": (demain + timedelta(days=1)).isoformat(),
                "saisie": "+10",
            },
        )
        assert r_patch.status_code == 200
        corps_patch = r_patch.json()
        assert corps_patch["wubook_envoye"] is False
        assert corps_patch["wubook_planifie"] is False
        assert corps_patch["wubook_statut"] == "hors_prod"
        assert cellule(parite, DOUBLE_CLASSIQUE, demain).prix == 9500
        assert cellule(parite, SINGLE_CLASSIQUE, demain).prix == 8700

    assert tarifs_prets.appels == []


async def test_file_asynchrone_prod_debounce_isolation_brouillon_et_flush(
    base,
    hotel_defaut_id: int,
    tarifs_prets: FauxWubook,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("APP_ENV", "prod")
    monkeypatch.setenv("WUBOOK_SYNC_AUTO", "1")
    monkeypatch.setenv("WUBOOK_TARIFS_SYNC_DELAI_SECONDES", "30")
    monkeypatch.setenv("WUBOOK_TARIFS_SYNC_DELAI_MAX_SECONDES", "60")

    jour = aujourd_hui_hotel()
    j1 = jour + timedelta(days=1)
    j2 = jour + timedelta(days=2)
    j3 = jour + timedelta(days=3)
    parite = plan_local(PARITE)
    double = chambre_locale(DOUBLE_CLASSIQUE)
    single = chambre_locale(SINGLE_CLASSIQUE)
    definir_variations(parite, {single: SuiviChambre(double, Variation(-800))})
    headers = _creer_cle(base, hotel_defaut_id, monkeypatch)

    # Brouillon saisi hors API (comme depuis l'écran Données > Tarifs) : ne doit pas partir dans la file API.
    modifier_prix(parite, [chambre_locale(DOUBLE_BALCON)], j2, j2, "150")

    async with _client_api() as client:
        r_put1 = await client.put(
            f"/tarifs/plans/{parite}/prix",
            headers=headers,
            json={"modifications": [{"chambre_id": double, "jour": jour.isoformat(), "prix_centimes": 9500}]},
        )
        assert r_put1.status_code == 200
        body1 = r_put1.json()
        assert body1["wubook_envoye"] is False
        assert body1["wubook_planifie"] is True
        assert body1["wubook_statut"] == "planifie"
        assert body1["nb_cellules_planifiees"] == 2
        assert body1["prochain_envoi_le"] is not None
        assert tarifs_prets.appels == []
        assert not sync_auto_tarifs_due()

        r_etat1 = await client.get("/tarifs/sync-wubook", headers=headers)
        assert r_etat1.status_code == 200
        etat1 = r_etat1.json()
        assert etat1["nb_cellules_en_attente"] == 2
        assert etat1["plans_en_attente"] == [parite]

        # Deuxième modification API fusionnée dans la même file (avec trou j1/j2 non modifié).
        r_put2 = await client.put(
            f"/tarifs/plans/{parite}/prix",
            headers=headers,
            json={"modifications": [{"chambre_id": double, "jour": j3.isoformat(), "prix_centimes": 11000}]},
        )
        assert r_put2.status_code == 200
        assert tarifs_prets.appels == []

        r_etat2 = await client.get("/tarifs/sync-wubook", headers=headers)
        assert r_etat2.json()["nb_cellules_en_attente"] == 4

        # Déclenchement du flush asynchrone.
        res = executer_sync_auto_tarifs_en_attente(forcer=True)
        assert res is not None
        assert res.nb_plans == 1
        assert res.nb_prix == 4
        assert res.nb_non_retenus == 0

        # Vérifie les appels envoyés : uniquement jour et j3, jamais j1/j2 ni le brouillon Double Balcon.
        appels_update = [appel for appel in tarifs_prets.appels if appel[0] == "update_plan_prices"]
        assert len(appels_update) == 2
        for _, _, dfrom, struct in appels_update:
            assert dfrom in (jour.strftime("%d/%m/%Y"), j3.strftime("%d/%m/%Y"))
            assert str(DOUBLE_BALCON) not in struct
            assert all(len(vals) == 1 for vals in struct.values())

        assert tarifs_prets.prix_du(PARITE, DOUBLE_CLASSIQUE, jour) == 95.0
        assert tarifs_prets.prix_du(PARITE, SINGLE_CLASSIQUE, jour) == 87.0
        assert tarifs_prets.prix_du(PARITE, DOUBLE_CLASSIQUE, j3) == 110.0
        assert tarifs_prets.prix_du(PARITE, SINGLE_CLASSIQUE, j3) == 102.0
        assert tarifs_prets.prix_du(PARITE, DOUBLE_CLASSIQUE, j1) == 85.0
        assert tarifs_prets.prix_du(PARITE, DOUBLE_BALCON, j2) == 100.0

        assert cellule(parite, DOUBLE_CLASSIQUE, jour).prix_wubook == 9500
        assert cellule(parite, DOUBLE_BALCON, j2).prix == 15000
        assert cellule(parite, DOUBLE_BALCON, j2).prix_wubook == 10000

        # La relecture de vérification ne couvre que les chambres ciblées.
        appels_fetch = [appel for appel in tarifs_prets.appels if appel[0] == "fetch_plan_prices"]
        assert len(appels_fetch) == 1
        assert set(appels_fetch[0][4]) == {DOUBLE_CLASSIQUE, SINGLE_CLASSIQUE}

        r_etat_apres = await client.get("/tarifs/sync-wubook", headers=headers)
        etat_apres = r_etat_apres.json()
        assert etat_apres["nb_cellules_en_attente"] == 0
        assert etat_apres["plans_en_attente"] == []
        assert etat_apres["dernier_resultat"]["nb_prix"] == 4
        assert etat_apres["derniere_erreur"] is None
        assert etat_apres["nb_ecarts_prix"] == 1


async def test_idempotence_reprise_panne_et_plan_non_synchronise(
    base,
    hotel_defaut_id: int,
    tarifs_prets: FauxWubook,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("APP_ENV", "prod")
    monkeypatch.setenv("WUBOOK_SYNC_AUTO", "1")
    jour = aujourd_hui_hotel()
    parite = plan_local(PARITE)
    double = chambre_locale(DOUBLE_CLASSIQUE)
    headers = _creer_cle(base, hotel_defaut_id, monkeypatch)

    # Plan créé localement, absent de WuBook.
    plan_local_seul = creer_plan_journalier("Brouillon", copier_de=parite)

    async with _client_api() as client:
        r_local = await client.put(
            f"/tarifs/plans/{plan_local_seul}/prix",
            headers=headers,
            json={"modifications": [{"chambre_id": double, "jour": jour.isoformat(), "prix_centimes": 9900}]},
        )
        assert r_local.status_code == 200
        assert r_local.json()["wubook_planifie"] is False
        assert r_local.json()["wubook_statut"] == "plan_non_synchronise"

        # Renvoyer un prix déjà présent en base mais différent de WuBook replanifie l'envoi.
        modifier_prix(parite, [double], jour, jour, "95")
        r_idem = await client.put(
            f"/tarifs/plans/{parite}/prix",
            headers=headers,
            json={"modifications": [{"chambre_id": double, "jour": jour.isoformat(), "prix_centimes": 9500}]},
        )
        assert r_idem.status_code == 200
        assert r_idem.json()["nb_prix_modifies"] == 0
        assert r_idem.json()["wubook_planifie"] is True
        assert r_idem.json()["nb_cellules_planifiees"] == 1

        # Revenir au prix WuBook avant le flush -> 0 appel réseau.
        await client.put(
            f"/tarifs/plans/{parite}/prix",
            headers=headers,
            json={"modifications": [{"chambre_id": double, "jour": jour.isoformat(), "prix_centimes": 8500}]},
        )
        assert executer_sync_auto_tarifs_en_attente(forcer=True) is None
        assert tarifs_prets.appels == []

        # Simulation d'une panne WuBook puis reprise.
        await client.put(
            f"/tarifs/plans/{parite}/prix",
            headers=headers,
            json={"modifications": [{"chambre_id": double, "jour": jour.isoformat(), "prix_centimes": 9800}]},
        )

        def panne(_methode: str) -> None:
            raise Refus(-1, "Panne simulée")

        tarifs_prets.avant_appel = panne
        assert executer_sync_auto_tarifs_en_attente(forcer=True) is None
        etat_echec = (await client.get("/tarifs/sync-wubook", headers=headers)).json()
        assert etat_echec["nb_cellules_en_attente"] == 1
        assert etat_echec["derniere_erreur"]
        assert not sync_auto_tarifs_due()

        tarifs_prets.avant_appel = lambda _methode: None
        res_ok = executer_sync_auto_tarifs_en_attente(forcer=True)
        assert res_ok is not None
        assert res_ok.nb_prix == 1
        etat_ok = (await client.get("/tarifs/sync-wubook", headers=headers)).json()
        assert etat_ok["nb_cellules_en_attente"] == 0
        assert etat_ok["derniere_erreur"] is None
        assert tarifs_prets.prix_du(PARITE, DOUBLE_CLASSIQUE, jour) == 98.0


async def test_rafraichissement_wubook_sans_ecraser_modifs_locales(
    base,
    hotel_defaut_id: int,
    tarifs_prets: FauxWubook,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    jour = aujourd_hui_hotel()
    parite = plan_local(PARITE)
    double = chambre_locale(DOUBLE_CLASSIQUE)
    headers = _creer_cle(base, hotel_defaut_id, monkeypatch)

    modifier_prix(parite, [double], jour, jour, "95")
    tarifs_prets.prix[PARITE, DOUBLE_BALCON, jour] = 120.0

    async with _client_api() as client:
        r_lire = await client.post("/tarifs/wubook/lire", headers=headers)
        assert r_lire.status_code == 200
        bilan = r_lire.json()
        assert bilan["nb_chambres_reelles"] == 2
        assert bilan["nb_plans"] == 3
        assert bilan["nb_ecarts_prix"] == 2

    assert cellule(parite, DOUBLE_CLASSIQUE, jour).prix == 9500
    assert cellule(parite, DOUBLE_BALCON, jour).prix_wubook == 12000
    assert len(comparer().prix) == 2


async def test_validations_et_erreurs(
    base,
    hotel_defaut_id: int,
    tarifs_prets: FauxWubook,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    jour = aujourd_hui_hotel()
    parite = plan_local(PARITE)
    virtuel = plan_local(NON_REMBOURSABLE)
    double = chambre_locale(DOUBLE_CLASSIQUE)
    tarifs_prets.ancrer(DOUBLE_BALCON, DOUBLE_CLASSIQUE, 15.0)
    lire_wubook()
    balcon = chambre_locale(DOUBLE_BALCON)
    headers = _creer_cle(base, hotel_defaut_id, monkeypatch)

    async with _client_api() as client:
        # Prix et saisie ensemble
        assert (
            await client.put(
                f"/tarifs/plans/{parite}/prix",
                headers=headers,
                json={
                    "modifications": [
                        {"chambre_id": double, "jour": jour.isoformat(), "prix_centimes": 9500, "saisie": "95"}
                    ]
                },
            )
        ).status_code == 422
        # Ni prix ni saisie
        assert (
            await client.put(
                f"/tarifs/plans/{parite}/prix",
                headers=headers,
                json={"modifications": [{"chambre_id": double, "jour": jour.isoformat()}]},
            )
        ).status_code == 422
        # Champ inconnu
        assert (
            await client.put(
                f"/tarifs/plans/{parite}/prix",
                headers=headers,
                json={
                    "modifications": [{"chambre_id": double, "jour": jour.isoformat(), "prix_centimes": 9500}],
                    "inconnu": 1,
                },
            )
        ).status_code == 422
        # jours_semaine invalide
        assert (
            await client.patch(
                f"/tarifs/plans/{parite}/prix/plage",
                headers=headers,
                json={
                    "chambre_ids": [double],
                    "du": jour.isoformat(),
                    "au": jour.isoformat(),
                    "prix_centimes": 9500,
                    "jours_semaine": [7],
                },
            )
        ).status_code == 422
        # Doublon de cellule
        r_doublon = await client.put(
            f"/tarifs/plans/{parite}/prix",
            headers=headers,
            json={
                "modifications": [
                    {"chambre_id": double, "jour": jour.isoformat(), "prix_centimes": 9500},
                    {"chambre_id": double, "jour": jour.isoformat(), "prix_centimes": 9600},
                ]
            },
        )
        assert r_doublon.status_code == 400
        assert r_doublon.json()["code"] == "tarif_invalide"
        # Plan virtuel
        assert (
            await client.put(
                f"/tarifs/plans/{virtuel}/prix",
                headers=headers,
                json={"modifications": [{"chambre_id": double, "jour": jour.isoformat(), "prix_centimes": 9500}]},
            )
        ).status_code == 400
        # Chambre ancrée WuBook
        assert (
            await client.put(
                f"/tarifs/plans/{parite}/prix",
                headers=headers,
                json={"modifications": [{"chambre_id": balcon, "jour": jour.isoformat(), "prix_centimes": 11000}]},
            )
        ).status_code == 400
        # Date passée
        assert (
            await client.put(
                f"/tarifs/plans/{parite}/prix",
                headers=headers,
                json={
                    "modifications": [
                        {"chambre_id": double, "jour": (jour - timedelta(days=1)).isoformat(), "prix_centimes": 9500}
                    ]
                },
            )
        ).status_code == 400
        # Plan / chambre introuvables
        assert (
            await client.put(
                "/tarifs/plans/999999/prix",
                headers=headers,
                json={"modifications": [{"chambre_id": double, "jour": jour.isoformat(), "prix_centimes": 9500}]},
            )
        ).status_code == 404
        assert (
            await client.put(
                f"/tarifs/plans/{parite}/prix",
                headers=headers,
                json={"modifications": [{"chambre_id": 999999, "jour": jour.isoformat(), "prix_centimes": 9500}]},
            )
        ).status_code == 404


async def test_isolation_multi_tenant_rls_et_redis(
    base,
    hotel_defaut_id: int,
    tarifs_prets: FauxWubook,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del tarifs_prets
    monkeypatch.setenv("APP_ENV", "prod")
    monkeypatch.setenv("WUBOOK_SYNC_AUTO", "1")
    jour = aujourd_hui_hotel()
    parite_a = plan_local(PARITE)
    double_a = chambre_locale(DOUBLE_CLASSIQUE)

    with get_session_globale() as session:
        hotel_b = Hotel(slug="hotel-tarifs-b", nom="Hôtel Tarifs B", actif=True)
        session.add(hotel_b)
        session.commit()
        hotel_b_id = hotel_b.id
    with contexte_hotel(hotel_b_id), get_session(hotel_b_id) as session:
        initialiser_donnees_hotel(session, hotel_b_id)
        session.commit()

    headers_a = _creer_cle(base, hotel_defaut_id, monkeypatch, nom="Clé A", email="a@example.com")
    headers_b = _creer_cle(base, hotel_b_id, monkeypatch, nom="Clé B", email="b@example.com")

    try:
        async with _client_api() as client:
            r_a = await client.put(
                f"/tarifs/plans/{parite_a}/prix",
                headers=headers_a,
                json={"modifications": [{"chambre_id": double_a, "jour": jour.isoformat(), "prix_centimes": 9700}]},
            )
            assert r_a.status_code == 200
            assert r_a.json()["wubook_planifie"] is True

            assert (await client.get("/tarifs/chambres", headers=headers_b)).json() == []
            assert (await client.get("/tarifs/plans", headers=headers_b)).json()["plans"] == []
            assert (await client.get(f"/tarifs/plans/{parite_a}/prix", headers=headers_b)).status_code == 404
            assert (
                await client.put(
                    f"/tarifs/plans/{parite_a}/prix",
                    headers=headers_b,
                    json={"modifications": [{"chambre_id": double_a, "jour": jour.isoformat(), "prix_centimes": 9900}]},
                )
            ).status_code == 404
            etat_b = (await client.get("/tarifs/sync-wubook", headers=headers_b)).json()
            assert etat_b["nb_cellules_en_attente"] == 0
            assert etat_b["plans_en_attente"] == []
    finally:
        with contexte_hotel(hotel_b_id):
            reinitialiser_etat_sync_tarifs()
