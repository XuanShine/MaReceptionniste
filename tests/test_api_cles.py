from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from nicegui.testing import User as NiceguiUser
from sqlalchemy import text
from sqlmodel import Session, select

from ma_receptionniste import api_cles
from ma_receptionniste.administration import creer_hotel_avec_admin
from ma_receptionniste.api_cles import (
    AccesApiAdminRefuse,
    ErreurCleApi,
    ScopeApi,
    authentifier_jeton_api,
    creer_cle_api,
    definir_api_active,
    definir_cle_api_active,
    enregistrer_appel_journal_api,
    generer_jeton_api,
    hacher_jeton_api,
    lire_etat_api_hotel,
    lister_cles_api,
    lister_journal_api,
    modifier_cle_api,
    parser_hotel_uuid_jeton,
    regenerer_cle_api,
    revoquer_cle_api,
)
from ma_receptionniste.auth import register_user
from ma_receptionniste.db import get_session
from ma_receptionniste.models import CleApi, Hotel, JournalApi
from ma_receptionniste.tenant import contexte_hotel

_MDP = "MotDePasseApi2026!"


def _creer_utilisateurs(base, hotel_id: int) -> tuple[object, object]:
    with Session(base) as session:
        admin = register_user(
            session,
            "admin.api@hotel-panorama.fr",
            "Admin API",
            _MDP,
            hotel_id=hotel_id,
            est_admin=True,
        )
        session.expunge(admin)
        employe = register_user(
            session,
            "employe.api@hotel-panorama.fr",
            "Employé API",
            _MDP,
            hotel_id=hotel_id,
            est_admin=False,
        )
        session.expunge(employe)
        return admin, employe


def test_format_et_hachage_jeton(base, hotel_defaut_id: int) -> None:
    with Session(base) as session:
        hotel = session.get(Hotel, hotel_defaut_id)
        assert hotel is not None
        hotel_uuid = hotel.uuid

    jeton, prefixe, hash_cle = generer_jeton_api(hotel_uuid)
    assert jeton.startswith("mr_")
    assert prefixe.startswith("mr_…_")
    assert len(prefixe) <= 32
    assert len(hash_cle) == 64
    assert hacher_jeton_api(jeton) == hash_cle
    assert parser_hotel_uuid_jeton(jeton) == hotel_uuid
    assert parser_hotel_uuid_jeton("invalide") is None
    assert parser_hotel_uuid_jeton("mr_zzzz_12345678_secret") is None


def test_droits_admin_et_mot_de_passe_requis(
    base,
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin, employe = _creer_utilisateurs(base, hotel_defaut_id)

    with contexte_hotel(hotel_defaut_id):
        monkeypatch.setattr(api_cles, "current_user", lambda: None)
        with pytest.raises(AccesApiAdminRefuse):
            lire_etat_api_hotel()

        monkeypatch.setattr(api_cles, "current_user", lambda: employe)
        with pytest.raises(AccesApiAdminRefuse):
            lire_etat_api_hotel()
        with pytest.raises(AccesApiAdminRefuse):
            lister_cles_api()
        with pytest.raises(AccesApiAdminRefuse):
            creer_cle_api("PMS", [ScopeApi.reservations_read.value], mot_de_passe_admin=_MDP)

        monkeypatch.setattr(api_cles, "current_user", lambda: admin)
        etat = lire_etat_api_hotel()
        assert etat.api_active is False

        with pytest.raises(ErreurCleApi, match="mot de passe est incorrect"):
            definir_api_active(True, mot_de_passe_admin="mauvais-mdp")
        with pytest.raises(ErreurCleApi, match="mot de passe est incorrect"):
            creer_cle_api("PMS", [ScopeApi.reservations_read.value], mot_de_passe_admin="mauvais-mdp")


def test_cycle_vie_cle_api_et_validation(
    base,
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin, _ = _creer_utilisateurs(base, hotel_defaut_id)
    monkeypatch.setattr(api_cles, "current_user", lambda: admin)

    with contexte_hotel(hotel_defaut_id):
        with pytest.raises(ErreurCleApi, match="obligatoire"):
            creer_cle_api("   ", [ScopeApi.hotel_read.value], mot_de_passe_admin=_MDP)
        with pytest.raises(ErreurCleApi, match="au moins une permission"):
            creer_cle_api("PMS", [], mot_de_passe_admin=_MDP)
        with pytest.raises(ErreurCleApi, match="inconnues"):
            creer_cle_api("PMS", ["inexistant:read"], mot_de_passe_admin=_MDP)
        with pytest.raises(ErreurCleApi, match="futur"):
            creer_cle_api(
                "PMS",
                [ScopeApi.hotel_read.value],
                expire_le=datetime.now(UTC) - timedelta(minutes=1),
                mot_de_passe_admin=_MDP,
            )

        etat = definir_api_active(True, mot_de_passe_admin=_MDP)
        assert etat.api_active is True

        expiration = datetime.now(UTC) + timedelta(days=30)
        creation = creer_cle_api(
            "Channel Manager",
            [ScopeApi.disponibilites_read.value, ScopeApi.reservations_read.value],
            description="Synchro externe",
            expire_le=expiration,
            mot_de_passe_admin=_MDP,
        )
        secret_initial = creation.secret
        cle_id = creation.cle.id
        assert creation.cle.statut == "active"
        assert creation.cle.cree_par_nom == "Admin API"
        assert creation.cle.prefixe in secret_initial[:20] or secret_initial.split("_")[2] in creation.cle.prefixe
        assert secret_initial not in str(lister_cles_api())

        with get_session(hotel_defaut_id) as session:
            ligne = session.get(CleApi, cle_id)
            assert ligne is not None
            assert ligne.hash_cle == hacher_jeton_api(secret_initial)
            assert secret_initial not in ligne.hash_cle

        auth = authentifier_jeton_api(secret_initial)
        assert auth is not None
        assert auth.hotel_id == hotel_defaut_id
        assert auth.api_active is True
        assert auth.scopes == frozenset({ScopeApi.disponibilites_read.value, ScopeApi.reservations_read.value})

        # Modification des scopes et nom
        maj = modifier_cle_api(
            cle_id,
            nom="Channel Manager v2",
            description="Mis à jour",
            scopes=[ScopeApi.reservations_read.value, ScopeApi.reservations_write.value],
            expire_le=None,
            mot_de_passe_admin=_MDP,
        )
        assert maj.nom == "Channel Manager v2"
        assert maj.expire_le is None
        assert set(maj.scopes) == {ScopeApi.reservations_read.value, ScopeApi.reservations_write.value}
        auth = authentifier_jeton_api(secret_initial)
        assert auth is not None
        assert ScopeApi.reservations_write.value in auth.scopes

        # Suspension puis réactivation
        suspendue = definir_cle_api_active(cle_id, False, mot_de_passe_admin=_MDP)
        assert suspendue.statut == "suspendue"
        assert authentifier_jeton_api(secret_initial) is None

        reactivee = definir_cle_api_active(cle_id, True, mot_de_passe_admin=_MDP)
        assert reactivee.statut == "active"
        assert authentifier_jeton_api(secret_initial) is not None

        # Régénération (rotation)
        regen = regenerer_cle_api(cle_id, mot_de_passe_admin=_MDP)
        assert regen.secret != secret_initial
        assert authentifier_jeton_api(secret_initial) is None
        assert authentifier_jeton_api(regen.secret) is not None

        # Révocation définitive
        revoquee = revoquer_cle_api(cle_id, mot_de_passe_admin=_MDP)
        assert revoquee.statut == "revoquee"
        assert revoquee.revoquee_le is not None
        assert authentifier_jeton_api(regen.secret) is None

        with pytest.raises(ErreurCleApi, match="révoquée"):
            modifier_cle_api(cle_id, nom="X", scopes=[ScopeApi.hotel_read.value], mot_de_passe_admin=_MDP)
        with pytest.raises(ErreurCleApi, match="révoquée"):
            definir_cle_api_active(cle_id, True, mot_de_passe_admin=_MDP)
        with pytest.raises(ErreurCleApi, match="révoquée"):
            regenerer_cle_api(cle_id, mot_de_passe_admin=_MDP)


def test_expiration_journal_et_isolation_entre_hotels(
    base,
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin_a, _ = _creer_utilisateurs(base, hotel_defaut_id)
    hotel_b_res = creer_hotel_avec_admin(
        nom="Hôtel B API",
        slug="hotel-b-api",
        admin_email="admin.b@hotel-b.fr",
        admin_nom="Admin B",
        admin_mot_de_passe=_MDP,
        verifier_droits=False,
    )
    hotel_b_id = hotel_b_res.hotel.id
    assert hotel_b_id is not None

    monkeypatch.setattr(api_cles, "current_user", lambda: admin_a)
    with contexte_hotel(hotel_defaut_id):
        cle_a = creer_cle_api("Clé A", [ScopeApi.hotel_read.value], mot_de_passe_admin=_MDP)
        # Forcer une date d'expiration passée en base pour tester le rejet d'expiration.
        with get_session(hotel_defaut_id) as session:
            row = session.get(CleApi, cle_a.cle.id)
            assert row is not None
            row.expire_le = datetime.now(UTC) - timedelta(seconds=5)
            session.add(row)
            session.commit()
        assert authentifier_jeton_api(cle_a.secret) is None
        assert lister_cles_api()[0].statut == "expiree"

        enregistrer_appel_journal_api(
            hotel_defaut_id,
            cle_a.cle.id,
            cle_a.cle.nom,
            cle_a.cle.prefixe,
            methode="GET",
            chemin="/api/v1/hotel",
            statut_http=200,
            duree_ms=12,
            ip_client="10.0.0.1",
        )
        enregistrer_appel_journal_api(
            hotel_defaut_id,
            cle_a.cle.id,
            cle_a.cle.nom,
            cle_a.cle.prefixe,
            methode="POST",
            chemin="/api/v1/reservations",
            statut_http=403,
            duree_ms=3,
            ip_client="10.0.0.1",
            code_erreur="scope_insuffisant",
        )
        page_tous = lister_journal_api()
        assert page_tous.total == 2
        assert lister_journal_api(methode="POST", categorie_statut="4xx").total == 1
        assert lister_journal_api(categorie_statut="2xx").total == 1

    # L'hôtel B ne voit ni les clés ni le journal de l'hôtel A.
    monkeypatch.setattr(api_cles, "current_user", lambda: hotel_b_res.admin)
    with contexte_hotel(hotel_b_id):
        assert lire_etat_api_hotel().api_active is False
        assert lister_cles_api() == []
        assert lister_journal_api().total == 0
        with pytest.raises(ErreurCleApi, match="introuvable"):
            revoquer_cle_api(cle_a.cle.id, mot_de_passe_admin=_MDP)
        with get_session(hotel_b_id) as session_b:
            assert session_b.exec(select(JournalApi)).all() == []
            assert session_b.execute(text("SELECT count(*) FROM cle_api")).scalar_one() == 0


async def test_smoke_user_fixture_dispo(user: NiceguiUser) -> None:
    # Vérifie que la fixture NiceGUI cohabite sans erreur avec le montage API.
    res = await user.http_client.get("/api/v1/openapi.json")
    assert res.status_code == 200
