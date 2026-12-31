"""Tests de la liaison WuBook choisie par hôtel (migration, métier, administration et écrans)."""

from __future__ import annotations

import asyncio
import threading
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.config import Config
from faux_wubook import DOUBLE_CLASSIQUE, JETON, JETON_ADMINISTRATEUR, LCODE, PARITE, FauxWubook
from fetching_reservations import _reservation
from nicegui.testing import User
from sqlalchemy import Engine, text
from sqlmodel import select

from alembic import command
from ma_receptionniste import administration, db, wired
from ma_receptionniste.administration import (
    AccesSuperAdminRefuse,
    ErreurAdministration,
    creer_hotel_avec_admin,
    definir_liaison_wubook,
    initialiser_hotel_template,
    lister_hotels_admin,
)
from ma_receptionniste.auth import register_user
from ma_receptionniste.comptes_wubook import (
    DemandeCompteWubook,
    creer_compte_adherent,
    enregistrer_cle_administrateur,
    relier_compte_adherent,
)
from ma_receptionniste.dashboard import charger_dashboard_exploitation
from ma_receptionniste.db import get_session, get_session_globale, initialiser_donnees_hotel
from ma_receptionniste.disponibilites_wubook import (
    UploadWubookImpossible,
    _hotel_wubook_config,
    _hotels_sync_auto_actifs,
    preparer_upload_disponibilites_wubook,
    sync_auto_active,
)
from ma_receptionniste.facturation import aujourd_hui_hotel
from ma_receptionniste.models import (
    ConfigurationWubookPlateforme,
    Hotel,
    LiaisonWubook,
    PlanRestriction,
    PlanTarifaire,
    TypeChambre,
)
from ma_receptionniste.reservation_wubook import ReservationWubookImpossible, charger_offre_wubook
from ma_receptionniste.reservations_internet import (
    _assainir_payload_wubook,
    compter_reservations_internet_a_ajouter,
    ecrire_cache_reservations_internet,
    telecharger_reservations_wubook,
)
from ma_receptionniste.restrictions_wubook import lire_restrictions
from ma_receptionniste.tarifs import charger_grille, modifier_prix
from ma_receptionniste.tarifs_wubook import (
    _hotels_sync_auto_tarifs_actifs,
    comparer,
    envoyer,
    lire_wubook,
    sync_auto_tarifs_active,
)
from ma_receptionniste.tenant import contexte_hotel
from ma_receptionniste.types_wubook import (
    SynchronisationImpossible,
    client_wubook,
    comparer_types,
    envoyer_types,
    lire_types_wubook,
    telecharger_types,
)
from ma_receptionniste.verification_reservations_internet import _hotels_a_verifier
from ma_receptionniste.wired import EtablissementACreer, ProprietaireACreer, ReponseIncertaine
from ma_receptionniste.wubook import (
    ImportWubookImpossible,
    enregistrer_config_wubook_hotel,
    identifiants_wubook_hotel,
    liaison_wubook_hotel,
    lire_config_wubook_hotel,
    lister_plans_tarifaires_wubook,
    lister_supplements_wubook,
)
from tests.conftest import TEST_DATABASE_MIGRATION_URL

_RACINE = Path(__file__).resolve().parents[1]
_MDP_SUPER = "SuperAdminPass2026!"
_MDP_HOTEL = "HotelAdminPass2026!"
_CHEMIN_GESTION_CHAMBRES = "/parametres/chambres"
_CHEMIN_INFORMATIONS_HOTEL = "/parametres/informations-hotel"
_CHEMIN_NOUVELLE_RESERVATION = "/nouvelle-reservation"
_CHEMIN_PLANS_TARIFAIRES = "/parametres/plans-tarifaires"
_CHEMIN_RESERVATIONS_INTERNET = "/reservations-internet"
_CHEMIN_RESTRICTIONS = "/parametres/restrictions"
_CHEMIN_TARIFS = "/tarifs"


def _alembic_config() -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(_RACINE / "alembic"))
    cfg.set_main_option("sqlalchemy.url", TEST_DATABASE_MIGRATION_URL)
    return cfg


def _el(user: User, marque: str):
    [trouve] = user.find(marker=marque).elements
    return trouve


def _creer_super_admin(email: str = "super@liaison.fr") -> db.User:
    with get_session_globale() as session:
        compte = register_user(
            session,
            email,
            "Super Admin",
            _MDP_SUPER,
            est_super_admin=True,
            rattacher_hotel=False,
        )
        session.commit()
        session.refresh(compte)
        session.expunge(compte)
        return compte


def _resa_wubook(code: int, arrivee: date):
    fin = arrivee + timedelta(days=2)
    payload = {
        "reservation_code": code,
        "status": 1,
        "was_modified": 0,
        "modified_reservations": [],
        "amount": 120.0,
        "date_received_time": "28/10/2026 11:01:37",
        "date_arrival": arrivee.strftime("%d/%m/%Y"),
        "date_departure": fin.strftime("%d/%m/%Y"),
        "id_channel": 2,
        "customer_name": "Alice",
        "customer_surname": "Dupont",
        "booked_rooms": [
            {
                "room_id": 329039,
                "roomdays": [
                    {"day": arrivee.strftime("%d/%m/%Y"), "price": 60.0, "rate_id": 0},
                    {"day": (arrivee + timedelta(days=1)).strftime("%d/%m/%Y"), "price": 60.0, "rate_id": 0},
                ],
            }
        ],
    }
    return _reservation("fetch_bookings", _assainir_payload_wubook(payload))


async def _connecter(user: User, email: str, mot_de_passe: str, *, attente: str = "Aujourd'hui") -> None:
    await user.open("/login")
    user.find("Email").type(email)
    user.find("Mot de passe").type(mot_de_passe)
    user.find("Se connecter").click()
    await user.should_see(attente, retries=30)


def test_migration_0020_classe_hotels_existants(migrator_engine: Engine) -> None:
    cfg = _alembic_config()
    try:
        command.downgrade(cfg, "0019")
        with migrator_engine.begin() as conn:
            conn.execute(text("TRUNCATE TABLE hotel RESTART IDENTITY CASCADE"))
            cas = [
                ("code-et-cle", "Code et clé", "123456", "tok-chiffre"),
                ("code-seul", "Code seul", "123456", None),
                ("cle-seule", "Clé seule", None, "tok-chiffre"),
                ("rien", "Rien", None, None),
                ("vides", "Chaînes vides", "   ", ""),
            ]
            for idx, (slug, nom, lcode, token) in enumerate(cas, 1):
                conn.execute(
                    text(
                        "INSERT INTO hotel (uuid, slug, nom, wubook_lcode, wubook_token_chiffre) "
                        "VALUES (:uuid, :slug, :nom, :lcode, :token)"
                    ),
                    {
                        "uuid": f"00000000-0000-0000-0000-00000000000{idx}",
                        "slug": slug,
                        "nom": nom,
                        "lcode": lcode,
                        "token": token,
                    },
                )

        command.upgrade(cfg, "0020")
        with migrator_engine.connect() as conn:
            lignes = dict(conn.execute(text("SELECT slug, wubook_liaison FROM hotel")).all())

        assert lignes == {
            "code-et-cle": "cle_api",
            "code-seul": "cle_api",
            "cle-seule": "cle_api",
            "rien": "aucune",
            "vides": "aucune",
        }
    finally:
        command.upgrade(cfg, "head")


def test_migration_0023_renomme_plan_parite(migrator_engine: Engine) -> None:
    cfg = _alembic_config()
    try:
        command.downgrade(cfg, "0022")
        with migrator_engine.begin() as conn:
            conn.execute(text("TRUNCATE TABLE hotel RESTART IDENTITY CASCADE"))
            hotel_a_id = conn.execute(
                text(
                    "INSERT INTO hotel (uuid, slug, nom) "
                    "VALUES ('00000000-0000-0000-0000-000000000011', 'hotel-a', 'Hôtel A') RETURNING id"
                )
            ).scalar_one()
            hotel_b_id = conn.execute(
                text(
                    "INSERT INTO hotel (uuid, slug, nom) "
                    "VALUES ('00000000-0000-0000-0000-000000000012', 'hotel-b', 'Hôtel B') RETURNING id"
                )
            ).scalar_one()
            conn.execute(
                text(
                    "INSERT INTO plan_tarifaire "
                    "(hotel_id, wubook_id, nom, type_plan, etat_wubook, etat_reference) VALUES "
                    "(:ha, 0, 'Parité WuBook', 'journalier', "
                    " '{\"nom\": \"Parité WuBook\", \"variation\": null}'::jsonb, "
                    " '{\"nom\": \"Parité WuBook\", \"variation\": null}'::jsonb), "
                    "(:ha, 5, 'Parité WuBook', 'journalier', "
                    " '{\"nom\": \"Parité WuBook\", \"variation\": null}'::jsonb, "
                    " '{\"nom\": \"Parité WuBook\", \"variation\": null}'::jsonb), "
                    "(:hb, 0, 'Parité', 'journalier', "
                    " '{\"nom\": \"Parité\", \"variation\": null}'::jsonb, NULL)"
                ),
                {"ha": hotel_a_id, "hb": hotel_b_id},
            )

        def lire() -> dict[tuple[int, int], tuple[str, dict | None, dict | None]]:
            with migrator_engine.connect() as conn:
                return {
                    (hid, wid): (nom, etat_wb, etat_ref)
                    for hid, wid, nom, etat_wb, etat_ref in conn.execute(
                        text("SELECT hotel_id, wubook_id, nom, etat_wubook, etat_reference FROM plan_tarifaire")
                    ).all()
                }

        command.upgrade(cfg, "0023")
        assert lire() == {
            (hotel_a_id, 0): (
                "Parité Channel Manager",
                {"nom": "Parité Channel Manager", "variation": None},
                {"nom": "Parité Channel Manager", "variation": None},
            ),
            (hotel_a_id, 5): (
                "Parité WuBook",
                {"nom": "Parité WuBook", "variation": None},
                {"nom": "Parité WuBook", "variation": None},
            ),
            (hotel_b_id, 0): ("Parité", {"nom": "Parité", "variation": None}, None),
        }

        command.downgrade(cfg, "0022")
        assert lire() == {
            (hotel_a_id, 0): (
                "Parité WuBook",
                {"nom": "Parité WuBook", "variation": None},
                {"nom": "Parité WuBook", "variation": None},
            ),
            (hotel_a_id, 5): (
                "Parité WuBook",
                {"nom": "Parité WuBook", "variation": None},
                {"nom": "Parité WuBook", "variation": None},
            ),
            (hotel_b_id, 0): ("Parité", {"nom": "Parité", "variation": None}, None),
        }
    finally:
        command.upgrade(cfg, "head")


def test_liaison_aucune_coupe_tout_et_retour_cle_api_preserve_les_donnees(
    faux_wubook: FauxWubook,
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("APP_ENV", "prod")
    monkeypatch.setenv("WUBOOK_SYNC_AUTO", "1")
    enregistrer_config_wubook_hotel(lcode=str(LCODE), token=JETON, sync_auto=True, sync_horizon_jours=10)

    lire_wubook()
    lire_types_wubook()
    telecharger_types(comparer_types())

    # Crée un écart tarifaire, un écart de type et une réservation Internet en attente.
    jour = aujourd_hui_hotel()
    with get_session() as session:
        plan_parite = session.exec(select(PlanTarifaire).where(PlanTarifaire.wubook_id == PARITE)).one()
        type_double = session.exec(select(TypeChambre).where(TypeChambre.wubook_id == DOUBLE_CLASSIQUE)).one()
        plan_id = plan_parite.id
        type_double.libelle = "Double modifiée"
        session.add(type_double)
        session.commit()
    grille = charger_grille(plan_id, jour, jour)
    modifier_prix(plan_id, [grille.colonnes[0].chambre_id], jour, jour, "199")
    ecrire_cache_reservations_internet({9001: _resa_wubook(9001, jour)})

    assert len(comparer()) > 0
    assert comparer().lue_le is not None
    assert len(comparer_types()) > 0
    assert comparer_types().lue_le is not None
    assert compter_reservations_internet_a_ajouter(aujourd_hui=jour) == 1
    assert charger_dashboard_exploitation(jour, aujourd_hui=jour)["wubook"]["actif"] is True
    assert sync_auto_active(hotel_defaut_id) is True
    assert sync_auto_tarifs_active(hotel_defaut_id) is True
    assert hotel_defaut_id in _hotels_sync_auto_actifs()
    assert hotel_defaut_id in _hotels_sync_auto_tarifs_actifs()
    assert hotel_defaut_id in _hotels_a_verifier()

    # Passage en « aucune » : identifiants conservés mais inactifs partout.
    definir_liaison_wubook(hotel_defaut_id, LiaisonWubook.aucune, verifier_droits=False)
    faux_wubook.appels.clear()

    assert liaison_wubook_hotel(hotel_defaut_id) == LiaisonWubook.aucune
    assert liaison_wubook_hotel(999_999) == LiaisonWubook.aucune
    assert identifiants_wubook_hotel(hotel_defaut_id) is None

    cfg = lire_config_wubook_hotel(hotel_defaut_id)
    assert cfg.liaison == LiaisonWubook.aucune
    assert cfg.relie is False
    assert cfg.lcode == str(LCODE)
    assert cfg.token_configure is True

    assert hotel_defaut_id not in _hotels_sync_auto_actifs()
    assert hotel_defaut_id not in _hotels_sync_auto_tarifs_actifs()
    assert hotel_defaut_id not in _hotels_a_verifier()
    assert sync_auto_active(hotel_defaut_id) is False
    assert sync_auto_tarifs_active(hotel_defaut_id) is False

    with pytest.raises(ImportWubookImpossible, match="Le Channel Manager n'est pas activé pour cet hôtel."):
        enregistrer_config_wubook_hotel(lcode="999999", token="autre", sync_auto=False)
    assert lire_config_wubook_hotel(hotel_defaut_id).lcode == str(LCODE)
    assert lire_config_wubook_hotel(hotel_defaut_id).sync_auto is True

    with pytest.raises(SynchronisationImpossible, match="Le Channel Manager n'est pas activé pour cet hôtel."):
        lire_types_wubook()

    comp_tarifs = comparer()
    assert len(comp_tarifs) == 0
    assert comp_tarifs.lue_le is None
    assert plan_id in comp_tarifs.noms_plans
    assert comp_tarifs.noms_chambres

    comp_types = comparer_types()
    assert len(comp_types) == 0
    assert comp_types.lue_le is None

    assert compter_reservations_internet_a_ajouter(aujourd_hui=jour) == 0
    assert charger_dashboard_exploitation(jour, aujourd_hui=jour)["wubook"]["actif"] is False
    assert faux_wubook.appels == []

    # Retour en « cle_api » : tout est conservé et redevient actif.
    definir_liaison_wubook(hotel_defaut_id, LiaisonWubook.cle_api, verifier_droits=False)

    assert identifiants_wubook_hotel(hotel_defaut_id) == (JETON, str(LCODE))
    cfg_retour = lire_config_wubook_hotel(hotel_defaut_id)
    assert cfg_retour.liaison == LiaisonWubook.cle_api
    assert cfg_retour.relie is True
    assert hotel_defaut_id in _hotels_sync_auto_actifs()
    assert hotel_defaut_id in _hotels_sync_auto_tarifs_actifs()
    assert hotel_defaut_id in _hotels_a_verifier()
    assert len(comparer()) > 0
    assert comparer().lue_le is not None
    assert len(comparer_types()) > 0
    assert comparer_types().lue_le is not None
    assert compter_reservations_internet_a_ajouter(aujourd_hui=jour) == 1
    assert charger_dashboard_exploitation(jour, aujourd_hui=jour)["wubook"]["actif"] is True


def test_definir_liaison_wubook_droits_erreurs_et_isolation(
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    super_admin = _creer_super_admin()
    with get_session(hotel_defaut_id) as session:
        admin_hotel = register_user(
            session, "admin@panorama.fr", "Admin", _MDP_HOTEL, hotel_id=hotel_defaut_id, est_admin=True
        )
        employe = register_user(
            session, "emp@panorama.fr", "Employé", _MDP_HOTEL, hotel_id=hotel_defaut_id, est_admin=False
        )
        session.commit()
        session.refresh(admin_hotel)
        session.refresh(employe)
        session.expunge(admin_hotel)
        session.expunge(employe)

    for compte in (None, employe, admin_hotel):
        monkeypatch.setattr(administration, "current_user", lambda u=compte: u)
        with pytest.raises(AccesSuperAdminRefuse):
            definir_liaison_wubook(hotel_defaut_id, LiaisonWubook.aucune, mot_de_passe_super_admin=_MDP_SUPER)

    monkeypatch.setattr(administration, "current_user", lambda: super_admin)
    with pytest.raises(ErreurAdministration, match="mot de passe"):
        definir_liaison_wubook(hotel_defaut_id, LiaisonWubook.aucune, mot_de_passe_super_admin="mauvais-mdp")

    with pytest.raises(ErreurAdministration, match="introuvable"):
        definir_liaison_wubook(999_999, LiaisonWubook.aucune, mot_de_passe_super_admin=_MDP_SUPER)

    with pytest.raises(ErreurAdministration, match="Cet hôtel n'a pas de compte adhérent Channel Manager."):
        definir_liaison_wubook(hotel_defaut_id, LiaisonWubook.compte_adherent, mot_de_passe_super_admin=_MDP_SUPER)

    enregistrer_config_wubook_hotel(lcode="123456", token="secret-tok", sync_auto=True, hotel_id=hotel_defaut_id)
    definir_liaison_wubook(hotel_defaut_id, LiaisonWubook.aucune, mot_de_passe_super_admin=_MDP_SUPER)

    with get_session_globale() as session:
        hotel = session.get(Hotel, hotel_defaut_id)
        assert hotel is not None
        assert hotel.wubook_liaison == LiaisonWubook.aucune
        assert hotel.wubook_lcode == "123456"
        assert hotel.wubook_token_chiffre is not None
        assert hotel.wubook_sync_auto is True
        assert hotel.nom == "Hôtel Panorama"
        assert hotel.actif is True


def test_hotel_cree_depuis_modele_relie_a_liaison_aucune(monkeypatch: pytest.MonkeyPatch) -> None:
    super_admin = _creer_super_admin()
    monkeypatch.setattr(administration, "current_user", lambda: super_admin)

    modele = initialiser_hotel_template(super_admin.id)
    definir_liaison_wubook(modele.id, LiaisonWubook.cle_api, mot_de_passe_super_admin=_MDP_SUPER)
    enregistrer_config_wubook_hotel(lcode="777888", token="tok-modele", hotel_id=modele.id)

    cree = creer_hotel_avec_admin(
        nom="Hôtel Fille",
        slug="hotel-fille",
        admin_email="admin@hotel-fille.fr",
        admin_nom="Admin Fille",
        admin_mot_de_passe=_MDP_HOTEL,
        template_hotel_id=modele.id,
        mot_de_passe_super_admin=_MDP_SUPER,
    )
    assert cree.hotel.wubook_liaison == LiaisonWubook.aucune
    assert liaison_wubook_hotel(cree.hotel.id) == LiaisonWubook.aucune


def test_deux_hotels_aux_liaisons_differentes_ne_s_influencent_pas(
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("APP_ENV", "prod")
    monkeypatch.setenv("WUBOOK_SYNC_AUTO", "1")
    enregistrer_config_wubook_hotel(lcode="111111", token="tok-a", sync_auto=True, hotel_id=hotel_defaut_id)

    with get_session_globale() as session:
        hotel_b = Hotel(slug="hotel-b-sans", nom="Hôtel B", actif=True, wubook_liaison=LiaisonWubook.cle_api)
        session.add(hotel_b)
        session.commit()
        hotel_b_id = hotel_b.id
    with contexte_hotel(hotel_b_id), get_session(hotel_b_id) as session:
        initialiser_donnees_hotel(session, hotel_b_id)
        session.commit()
    enregistrer_config_wubook_hotel(lcode="222222", token="tok-b", sync_auto=True, hotel_id=hotel_b_id)
    definir_liaison_wubook(hotel_b_id, LiaisonWubook.aucune, verifier_droits=False)

    assert identifiants_wubook_hotel(hotel_defaut_id) == ("tok-a", "111111")
    assert identifiants_wubook_hotel(hotel_b_id) is None
    assert _hotels_sync_auto_actifs() == [hotel_defaut_id]
    assert _hotels_sync_auto_tarifs_actifs() == [hotel_defaut_id]
    assert _hotels_a_verifier() == [hotel_defaut_id]

    resumes = {h.id: h for h in lister_hotels_admin(verifier_droits=False)}
    assert resumes[hotel_defaut_id].liaison_wubook == LiaisonWubook.cle_api
    assert resumes[hotel_defaut_id].code_wubook == "111111"
    assert resumes[hotel_b_id].liaison_wubook == LiaisonWubook.aucune
    assert resumes[hotel_b_id].code_wubook == "222222"


async def test_ecrans_hotel_sans_liaison_wubook(
    user: User,
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    enregistrer_config_wubook_hotel(lcode=str(LCODE), token="tok-existant", sync_auto=True)
    definir_liaison_wubook(hotel_defaut_id, LiaisonWubook.aucune, verifier_droits=False)

    with get_session(hotel_defaut_id) as session:
        register_user(session, "admin@ecrans.fr", "Admin", _MDP_HOTEL, hotel_id=hotel_defaut_id, est_admin=True)
        session.commit()

    await _connecter(user, "admin@ecrans.fr", _MDP_HOTEL)

    # Le menu garde l'entrée « Réservations Internet » dans tous les cas.
    await user.should_see("Réservations Internet")

    # 1. Informations de l'hôtel : carte WuBook masquée.
    await user.open(_CHEMIN_INFORMATIONS_HOTEL)
    await user.should_see("Informations de l'hôtel", retries=30)
    await user.should_not_see("Synchronisation Channel Manager")
    await user.should_not_see(marker="wubook-lcode")
    await user.should_not_see(marker="enregistrer-wubook")

    # 2. Gestion des chambres : pas de boutons WuBook.
    await user.open(_CHEMIN_GESTION_CHAMBRES)
    await user.should_see("Types de chambre", retries=30)
    await user.should_not_see(marker="lire-types-wubook")

    # 3. Réservations Internet et routes d'ajout/modification : page « Prendre abonnement ».
    for chemin in (
        _CHEMIN_RESERVATIONS_INTERNET,
        f"{_CHEMIN_RESERVATIONS_INTERNET}/ajouter/12345",
        f"{_CHEMIN_RESERVATIONS_INTERNET}/modifier/12345",
    ):
        await user.open(chemin)
        await user.should_see("Prendre abonnement", retries=30)
        await user.should_see(
            "Les réservations internet arrivent par le Channel Manager, inclus dans l'abonnement."
        )
        await user.should_see(marker="voir-abonnement")
        await user.should_see("Voir l'abonnement")
        await user.should_not_see(marker="telecharger-reservations")
        await user.should_not_see("Télécharger les réservations")
        await user.should_not_see("Fiche séjour")

    # 4. Disponibilités : pas de bouton ni d'état WuBook, et etat_sync_disponibilites non appelé.
    from ma_receptionniste.pages import disponibilites as page_disponibilites

    etat_appele = False

    def faux_etat_sync(*args, **kwargs):
        nonlocal etat_appele
        etat_appele = True
        raise AssertionError("etat_sync_disponibilites ne doit pas être appelé")

    monkeypatch.setattr(page_disponibilites, "etat_sync_disponibilites", faux_etat_sync)
    await user.open("/disponibilites")
    await user.should_see("Disponibilités", retries=30)
    await user.should_not_see(marker="envoyer-wubook")
    await user.should_not_see("Envoyer sur le Channel Manager")
    await user.should_not_see(marker="envoi-complet-wubook")
    await user.should_not_see("Envoi complet")
    await user.should_not_see(marker="wubook-mode-instance")
    await user.should_not_see(marker="wubook-dernier-envoi")
    assert etat_appele is False

    # 5. Tarifs, Plans tarifaires et Restrictions sans plan : carte WuBook masquée, texte sans lien vers les paramètres.
    for chemin in (_CHEMIN_TARIFS, _CHEMIN_PLANS_TARIFAIRES, _CHEMIN_RESTRICTIONS):
        await user.open(chemin)
        await user.should_see("L'hôtel n'est pas relié au Channel Manager.", retries=30)
        await user.should_not_see("Renseigner le code établissement et la clé API")
        await user.should_not_see("Télécharger depuis le Channel Manager")
        await user.should_not_see(marker="lire-wubook")

    # 6. Nouvelle réservation : texte et bouton local présents, lien « Configurer le Channel Manager » absent.
    await user.open(_CHEMIN_NOUVELLE_RESERVATION)
    await user.should_see("Créer une réservation locale", retries=30)
    await user.should_see("Les réservations sont enregistrées localement.")
    await user.should_not_see("Configurer le Channel Manager")

    # 7. Produits : bouton « Lister ID produit Channel Manager » masqué.
    await user.open("/produits")
    await user.should_see("Nouveau produit", retries=30)
    await user.should_not_see(marker="lister-produits-wubook")
    await user.should_not_see("Lister ID produit Channel Manager")

    # 8. Dashboard : carte WuBook masquée.
    await user.open("/dashboard")
    await user.should_see("Exploitation", retries=30)
    await user.should_not_see(marker="carte-wubook")
    await user.should_not_see("Channel Manager & Réservations Internet")


async def test_tarifs_ui_sans_liaison_garde_prix_existants_et_cle_api_incomplet_garde_lien(
    user: User,
    faux_wubook: FauxWubook,
    hotel_defaut_id: int,
) -> None:
    lire_wubook()
    lire_restrictions()
    # Vieillit la dernière lecture pour vérifier qu'aucune lecture auto ne part en mode « aucune ».
    with get_session_globale() as session:
        session.execute(
            sa.update(Hotel)
            .where(Hotel.id == hotel_defaut_id)
            .values(
                wubook_tarifs_lus_le=datetime.now(UTC) - timedelta(hours=2),
                wubook_restrictions_lues_le=datetime.now(UTC) - timedelta(hours=2),
            )
        )
        session.commit()
    definir_liaison_wubook(hotel_defaut_id, LiaisonWubook.aucune, verifier_droits=False)
    faux_wubook.appels.clear()

    with get_session(hotel_defaut_id) as session:
        register_user(session, "tarifs@ecrans.fr", "Admin", _MDP_HOTEL, hotel_id=hotel_defaut_id, est_admin=True)
        session.commit()

    await _connecter(user, "tarifs@ecrans.fr", _MDP_HOTEL)
    await user.open(_CHEMIN_TARIFS)
    await user.should_see("Parité Channel Manager", retries=30)
    await user.should_see(marker="saisie-groupee")
    await user.should_not_see(marker="lire-wubook")
    await user.should_not_see("Télécharger depuis le Channel Manager")
    assert faux_wubook.appels == []

    # Plans tarifaires et Restrictions gardent aussi les plans existants sans carte WuBook.
    await user.open(_CHEMIN_PLANS_TARIFAIRES)
    await user.should_see("Parité Channel Manager", retries=30)
    await user.should_not_see(marker="lire-wubook")
    assert faux_wubook.appels == []

    await user.open(_CHEMIN_RESTRICTIONS)
    await user.should_see("Restrictions standard", retries=30)
    await user.should_see(marker="saisie-restrictions")
    await user.should_not_see(marker="lire-wubook")
    assert faux_wubook.appels == []

    # Modification d'un tarif existant toujours possible sans liaison.
    jour = aujourd_hui_hotel()
    with get_session(hotel_defaut_id) as session:
        plan_id = session.exec(select(PlanTarifaire.id).where(PlanTarifaire.wubook_id == PARITE)).one()
    chambre_id = charger_grille(plan_id, jour, jour).colonnes[0].chambre_id
    modifier_prix(plan_id, [chambre_id], jour, jour, "135")
    assert charger_grille(plan_id, jour, jour).lignes[0][1][chambre_id].prix == 13500
    assert faux_wubook.appels == []

    # En « cle_api » sans code ni clé et sans plan : l'accueil actuel avec lien reste affiché.
    with get_session(hotel_defaut_id) as session:
        session.execute(sa.delete(PlanTarifaire))
        session.execute(sa.delete(PlanRestriction))
        session.commit()
    definir_liaison_wubook(hotel_defaut_id, LiaisonWubook.cle_api, verifier_droits=False)
    enregistrer_config_wubook_hotel(lcode=None, effacer_token=True)

    for chemin in (_CHEMIN_TARIFS, _CHEMIN_PLANS_TARIFAIRES, _CHEMIN_RESTRICTIONS):
        await user.open(chemin)
        await user.should_see("L'hôtel n'est pas encore relié au Channel Manager.", retries=30)
        await user.should_see("Renseigner le code établissement et la clé API")


@pytest.mark.usefixtures("notify_realiste")
async def test_dialogue_super_admin_liaison_wubook(
    user: User,
    hotel_defaut_id: int,
) -> None:
    _creer_super_admin("super@dialogue.fr")
    enregistrer_config_wubook_hotel(lcode="123456", token="tok-ui", hotel_id=hotel_defaut_id)

    await _connecter(user, "super@dialogue.fr", _MDP_SUPER, attente="Administration de la plateforme")
    await user.should_see(marker="hotel-admin-hotel-panorama", retries=30)
    await user.should_see("Channel Manager : clé API")

    # Ouverture du dialogue.
    user.find(marker="wubook-hotel-panorama").click()
    await user.should_see("Liaison Channel Manager de Hôtel Panorama", retries=30)
    radio = _el(user, "liaison-wubook")
    assert radio.value == LiaisonWubook.cle_api.value
    assert set(radio.options) == {
        LiaisonWubook.aucune.value,
        LiaisonWubook.cle_api.value,
        LiaisonWubook.compte_adherent.value,
    }
    await user.should_see("L'administrateur de l'hôtel saisit le code établissement et la clé API")
    await user.should_not_see(marker="avertissement-liaison-wubook")

    # Choix « Aucune liaison » sur un hôtel relié avec code : avertissement visible.
    _el(user, "liaison-wubook").set_value(LiaisonWubook.aucune.value)
    await user.should_see("Les fonctions Channel Manager sont masquées pour cet hôtel.", retries=20)
    await user.should_see(marker="avertissement-liaison-wubook", retries=20)
    await user.should_see("Les ventes en ligne continuent sur le Channel Manager")

    # Mauvais mot de passe : notification d'erreur, champ vidé, dialogue toujours ouvert.
    user.find(marker="liaison-wubook-mdp").type("mauvais-mot-de-passe")
    user.find(marker="liaison-wubook-valider").click()
    await user.should_see("Votre mot de passe est incorrect.", retries=30)
    assert _el(user, "liaison-wubook-mdp").value == ""
    await user.should_see("Liaison Channel Manager de Hôtel Panorama")

    # Bon mot de passe : dialogue fermé, notification succès, badge mis à jour.
    user.find(marker="liaison-wubook-mdp").type(_MDP_SUPER)
    user.find(marker="liaison-wubook-valider").click()
    await user.should_see("Liaison Channel Manager mise à jour", retries=30)
    await user.should_not_see("Liaison Channel Manager de Hôtel Panorama", retries=30)
    await user.should_see("Sans Channel Manager", retries=30)
    assert liaison_wubook_hotel(hotel_defaut_id) == LiaisonWubook.aucune

    # Réouverture en « Aucune liaison » : pas d'avertissement, passage en « Clé API » fonctionne.
    user.find(marker="wubook-hotel-panorama").click()
    await user.should_see("Liaison Channel Manager de Hôtel Panorama", retries=30)
    assert _el(user, "liaison-wubook").value == LiaisonWubook.aucune.value
    await user.should_not_see(marker="avertissement-liaison-wubook")
    _el(user, "liaison-wubook").set_value(LiaisonWubook.cle_api.value)
    user.find(marker="liaison-wubook-mdp").type(_MDP_SUPER)
    user.find(marker="liaison-wubook-valider").click()
    await user.should_see("Liaison Channel Manager mise à jour", retries=30)
    await user.should_see("Channel Manager : clé API", retries=30)
    assert liaison_wubook_hotel(hotel_defaut_id) == LiaisonWubook.cle_api
    await user.should_not_see(marker="liaison-wubook", retries=20)


def _creer_hotel_vierge(slug: str, nom: str) -> int:
    with get_session_globale() as session:
        hotel = Hotel(slug=slug, nom=nom, actif=True, wubook_liaison=LiaisonWubook.aucune)
        session.add(hotel)
        session.commit()
        hid = hotel.id
    assert hid is not None
    with contexte_hotel(hid), get_session(hid) as session:
        initialiser_donnees_hotel(session, hid)
        session.commit()
    return hid


def _demande_creation(nom: str = "Hôtel Adhérent", email_prop: str = "patron@adherent.fr") -> DemandeCompteWubook:
    return DemandeCompteWubook(
        etablissement=EtablissementACreer(
            nom=nom,
            adresse="1 rue du Port",
            code_postal="06130",
            ville="Grasse",
            pays="FR",
            telephone="+33 4 93 00 00 00",
            site="https://adherent.fr",
            email_contact="contact@adherent.fr",
            email_reservation="resa@adherent.fr",
            fuseau="Europe/Paris",
        ),
        proprietaire=ProprietaireACreer(
            prenom="Paul",
            nom="Martin",
            telephone="+33 6 00 00 00 00",
            email=email_prop,
            langue="fr",
            devise="EUR",
        ),
    )


def test_passages_interdits_clonage_et_config_compte_adherent(
    faux_wubook: FauxWubook,
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    super_admin = _creer_super_admin("super@transitions.fr")
    monkeypatch.setattr(administration, "current_user", lambda: super_admin)
    enregistrer_cle_administrateur(JETON_ADMINISTRATEUR, mot_de_passe_super_admin=_MDP_SUPER)

    # 1. Hôtel déjà relié par clé API -> même en repassant par « Aucune liaison », impossible de passer en adhérent.
    enregistrer_config_wubook_hotel(lcode=str(LCODE), token=JETON, hotel_id=hotel_defaut_id)
    definir_liaison_wubook(hotel_defaut_id, LiaisonWubook.aucune, mot_de_passe_super_admin=_MDP_SUPER)
    with pytest.raises(ErreurAdministration, match="déjà relié au Channel Manager par une clé API"):
        creer_compte_adherent(hotel_defaut_id, _demande_creation(), mot_de_passe_super_admin=_MDP_SUPER)

    # 2. Hôtel en compte adhérent -> retour par « Aucune liaison » possible, passage en clé API interdit.
    hid = _creer_hotel_vierge("hotel-adherent", "Hôtel Adhérent")
    cree = creer_compte_adherent(hid, _demande_creation(), mot_de_passe_super_admin=_MDP_SUPER)
    resumes = {h.id: h for h in lister_hotels_admin(verifier_droits=False)}
    assert resumes[hid].compte_wubook == cree.acode
    assert resumes[hid].code_wubook == str(cree.lcode)

    with pytest.raises(ErreurAdministration, match="ne peut pas passer en clé API"):
        definir_liaison_wubook(hid, LiaisonWubook.cle_api, mot_de_passe_super_admin=_MDP_SUPER)

    definir_liaison_wubook(hid, LiaisonWubook.aucune, mot_de_passe_super_admin=_MDP_SUPER)
    assert identifiants_wubook_hotel(hid) is None
    with pytest.raises(ErreurAdministration, match="ne peut pas passer en clé API"):
        definir_liaison_wubook(hid, LiaisonWubook.cle_api, mot_de_passe_super_admin=_MDP_SUPER)

    # Retour au compte adhérent autorisé et tout est conservé.
    definir_liaison_wubook(hid, LiaisonWubook.compte_adherent, mot_de_passe_super_admin=_MDP_SUPER)
    assert identifiants_wubook_hotel(hid) == (JETON_ADMINISTRATEUR, str(cree.lcode))

    # 3. Un hôtel cloné d'un modèle en compte adhérent n'en hérite pas.
    modele = initialiser_hotel_template(super_admin.id)
    creer_compte_adherent(
        modele.id,
        _demande_creation(nom="Modèle", email_prop="modele@adherent.fr"),
        mot_de_passe_super_admin=_MDP_SUPER,
    )
    clone = creer_hotel_avec_admin(
        nom="Hôtel Cloné",
        slug="hotel-clone-adh",
        admin_email="admin@clone-adh.fr",
        admin_nom="Admin Clone",
        admin_mot_de_passe=_MDP_HOTEL,
        template_hotel_id=modele.id,
        mot_de_passe_super_admin=_MDP_SUPER,
    )
    assert clone.hotel.wubook_liaison == LiaisonWubook.aucune
    assert clone.hotel.wubook_acode is None
    assert clone.hotel.wubook_mot_de_passe_chiffre is None
    assert clone.hotel.wubook_lcode is None

    # 4. enregistrer_config_wubook_hotel sur compte_adherent : réglages OK, lcode/token/effacer refusés.
    enregistrer_config_wubook_hotel(
        lcode=None,
        sync_auto=True,
        sync_delai_secondes=120,
        sync_delai_max_secondes=300,
        sync_horizon_jours=90,
        plan_tarifaire_id=12,
        hotel_id=hid,
    )
    cfg = lire_config_wubook_hotel(hid)
    assert cfg.lcode == str(cree.lcode)
    assert cfg.token_configure is True
    assert cfg.sync_auto is True
    assert cfg.sync_delai_secondes == 120
    assert cfg.sync_horizon_jours == 90
    assert cfg.plan_tarifaire_id == 12

    for kwargs in (
        {"lcode": "999999"},
        {"lcode": None, "token": "nouveau-token"},
        {"lcode": None, "effacer_token": True},
    ):
        with pytest.raises(
            ImportWubookImpossible,
            match="Le compte Channel Manager de cet hôtel est géré par Ma Réceptionniste.",
        ):
            enregistrer_config_wubook_hotel(hotel_id=hid, **kwargs)
    assert lire_config_wubook_hotel(hid).lcode == str(cree.lcode)

    # 5. _hotel_wubook_config passe par identifiants_wubook_hotel et garde son message si clé API illisible.
    hotel_lu, token_lu = _hotel_wubook_config(hid)
    assert hotel_lu is not None and token_lu == JETON_ADMINISTRATEUR
    with get_session_globale() as session:
        h_api = session.get(Hotel, hotel_defaut_id)
        assert h_api is not None
        h_api.wubook_liaison = LiaisonWubook.cle_api
        h_api.wubook_token_chiffre = "corrompu"
        session.add(h_api)
        session.commit()
    with pytest.raises(UploadWubookImpossible, match="Le token Channel Manager enregistré est illisible."):
        _hotel_wubook_config(hotel_defaut_id)


def test_compte_adherent_synchronise_types_tarifs_et_boucles_automatiques(
    faux_wubook: FauxWubook,
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("APP_ENV", "prod")
    monkeypatch.setenv("WUBOOK_SYNC_AUTO", "1")
    # Coupe l'hôtel par défaut pour observer uniquement l'hôtel adhérent dans les boucles.
    definir_liaison_wubook(hotel_defaut_id, LiaisonWubook.aucune, verifier_droits=False)

    super_admin = _creer_super_admin("super@sync-adh.fr")
    monkeypatch.setattr(administration, "current_user", lambda: super_admin)
    enregistrer_cle_administrateur(JETON_ADMINISTRATEUR, mot_de_passe_super_admin=_MDP_SUPER)

    hid = _creer_hotel_vierge("hotel-sync-adh", "Hôtel Sync Adhérent")
    cree = creer_compte_adherent(hid, _demande_creation(), mot_de_passe_super_admin=_MDP_SUPER)
    enregistrer_config_wubook_hotel(lcode=None, sync_auto=True, sync_horizon_jours=10, hotel_id=hid)

    # Présent dans les trois boucles automatiques.
    assert sync_auto_active(hid) is True
    assert sync_auto_tarifs_active(hid) is True
    assert _hotels_sync_auto_actifs() == [hid]
    assert _hotels_sync_auto_tarifs_actifs() == [hid]
    assert _hotels_a_verifier() == [hid]

    # Télécharge et synchronise types et tarifs avec le faux WuBook via la clé administrateur.
    with contexte_hotel(hid):
        lire_types_wubook()
        telecharger_types(comparer_types())
        with get_session(hid) as session:
            type_double = session.exec(select(TypeChambre).where(TypeChambre.wubook_id == DOUBLE_CLASSIQUE)).one()
            type_double.libelle = "Double Adhérent"
            session.add(type_double)
            session.commit()
        assert len(comparer_types()) > 0
        envoyer_types(comparer_types())
        assert faux_wubook.chambres[DOUBLE_CLASSIQUE]["name"] == "Double Adhérent"

        lire_wubook()
        jour = aujourd_hui_hotel()
        with get_session(hid) as session:
            plan_id = session.exec(select(PlanTarifaire.id).where(PlanTarifaire.wubook_id == PARITE)).one()
        grille = charger_grille(plan_id, jour, jour)
        modifier_prix(plan_id, [grille.colonnes[0].chambre_id], jour, jour, "149")
        assert len(comparer()) > 0
        envoyer(comparer())
        assert faux_wubook.prix_du(PARITE, grille.colonnes[0].wubook_id, jour) == 149.0

    # Suppression de la clé administrateur -> disparaît immédiatement des trois boucles.
    with get_session_globale() as session:
        session.execute(sa.delete(ConfigurationWubookPlateforme))
        session.commit()

    assert identifiants_wubook_hotel(hid) is None
    assert lire_config_wubook_hotel(hid).token_configure is False
    assert lire_config_wubook_hotel(hid).relie is False
    assert sync_auto_active(hid) is False
    assert sync_auto_tarifs_active(hid) is False
    assert _hotels_sync_auto_actifs() == []
    assert _hotels_sync_auto_tarifs_actifs() == []
    assert _hotels_a_verifier() == []
    assert cree.acode


@pytest.mark.usefixtures("notify_realiste")
async def test_ecran_admin_compte_adherent_creation_double_clic_doublon_incertitude_liaison_mdp_refus(
    user: User,
    faux_wubook: FauxWubook,
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    super_admin = _creer_super_admin("super@adherent-ui.fr")
    # Hôtel par défaut relié par clé API (pour tester le refus).
    enregistrer_config_wubook_hotel(lcode=str(LCODE), token=JETON, hotel_id=hotel_defaut_id)
    h_creer = _creer_hotel_vierge("hotel-ui-creer", "Hôtel UI Créer")
    h_doublon = _creer_hotel_vierge("hotel-ui-doublon", "Hôtel UI Doublon")
    h_incertain = _creer_hotel_vierge("hotel-ui-incertain", "Hôtel UI Incertain")
    h_relier = _creer_hotel_vierge("hotel-ui-relier", "Hôtel UI Relier")

    await _connecter(user, "super@adherent-ui.fr", _MDP_SUPER, attente="Administration de la plateforme")

    # 1. Refus sur hôtel déjà relié par clé API.
    user.find(marker="wubook-hotel-panorama").click()
    await user.should_see("Liaison Channel Manager de Hôtel Panorama", retries=30)
    _el(user, "liaison-wubook").set_value(LiaisonWubook.compte_adherent.value)
    await user.should_see(
        "Cet hôtel est déjà relié au Channel Manager par une clé API : il ne peut pas passer en compte adhérent.",
        retries=20,
    )
    assert _el(user, "liaison-wubook-valider").enabled is False
    user.find("Annuler").click()
    await user.should_not_see("Liaison Channel Manager de Hôtel Panorama", retries=20)

    # 2. Refus si aucune clé administrateur enregistrée.
    user.find(marker="wubook-hotel-ui-creer").click()
    await user.should_see("Liaison Channel Manager de Hôtel UI Créer", retries=30)
    _el(user, "liaison-wubook").set_value(LiaisonWubook.compte_adherent.value)
    await user.should_see("Enregistrez d'abord la clé du compte administrateur Channel Manager.", retries=20)
    assert _el(user, "liaison-wubook-valider").enabled is False
    user.find("Annuler").click()
    await user.should_not_see("Liaison Channel Manager de Hôtel UI Créer", retries=20)

    # Enregistre la clé administrateur.
    monkeypatch.setattr(administration, "current_user", lambda: super_admin)
    enregistrer_cle_administrateur(JETON_ADMINISTRATEUR, mot_de_passe_super_admin=_MDP_SUPER)

    # 3. Création + protection double clic + dialogue résultat + consultation du mot de passe + refus clé API.
    def _remplir_formulaire(email_prop: str) -> None:
        _el(user, "wubook-etab-adresse").set_value("1 rue du Port")
        _el(user, "wubook-etab-cp").set_value("06130")
        _el(user, "wubook-etab-ville").set_value("Grasse")
        _el(user, "wubook-etab-tel").set_value("+33 4 93 00 00 00")
        _el(user, "wubook-etab-site").set_value("https://ui-creer.fr")
        _el(user, "wubook-etab-email-contact").set_value("contact@ui-creer.fr")
        _el(user, "wubook-etab-email-resa").set_value("resa@ui-creer.fr")
        _el(user, "wubook-prop-prenom").set_value("Luc")
        _el(user, "wubook-prop-nom").set_value("Moreau")
        _el(user, "wubook-prop-tel").set_value("+33 6 12 34 56 78")
        _el(user, "wubook-prop-email").set_value(email_prop)

    user.find(marker="wubook-hotel-ui-creer").click()
    await user.should_see("Liaison Channel Manager de Hôtel UI Créer", retries=30)
    _el(user, "liaison-wubook").set_value(LiaisonWubook.compte_adherent.value)
    await user.should_see("Un vrai compte Channel Manager sera créé.", retries=20)
    assert _el(user, "liaison-wubook-valider").text == "Créer le compte"
    _remplir_formulaire("luc@ui-creer.fr")
    user.find(marker="liaison-wubook-mdp").type(_MDP_SUPER)

    # Ralentit légèrement la création pour simuler un double clic.
    depart_creation = threading.Event()
    finir_creation = threading.Event()

    def ralentir(methode: str) -> None:
        if methode == "corporate_new_account_and_property":
            depart_creation.set()
            finir_creation.wait(timeout=5)

    faux_wubook.appels.clear()
    faux_wubook.avant_appel = ralentir
    user.find(marker="liaison-wubook-valider").click()
    user.find(marker="liaison-wubook-valider").click()
    for _ in range(50):
        if depart_creation.is_set():
            break
        await asyncio.sleep(0.02)
    assert depart_creation.is_set()
    assert _el(user, "liaison-wubook-valider").enabled is False
    finir_creation.set()
    faux_wubook.avant_appel = lambda _: None

    await user.should_see("Compte Channel Manager créé : Hôtel UI Créer", retries=40)
    assert faux_wubook.methodes_appelees().count("corporate_new_account_and_property") == 1
    with get_session_globale() as session:
        hotel_cree = session.get(Hotel, h_creer)
        assert hotel_cree is not None and hotel_cree.wubook_acode is not None
        acode_cree = hotel_cree.wubook_acode
        lcode_cree = hotel_cree.wubook_lcode
    await user.should_see(f"Compte Channel Manager : {acode_cree}")
    await user.should_see(f"Établissement : {lcode_cree}")
    user.find("Fermer").click()
    await user.should_not_see("Compte Channel Manager créé : Hôtel UI Créer", retries=20)
    with user.scope(marker="hotel-admin-hotel-ui-creer"):
        await user.should_see("Channel Manager : compte adhérent", retries=30)

    # Réouverture sur l'hôtel adhérent : affichage mot de passe + refus passage en clé API.
    user.find(marker="wubook-hotel-ui-creer").click()
    await user.should_see(f"Compte Channel Manager : {acode_cree} · établissement {lcode_cree}", retries=30)
    user.find(marker="liaison-wubook-mdp").type(_MDP_SUPER)
    user.find(marker="afficher-mdp-wubook").click()
    await user.should_see("SecretWuBook!", retries=30)

    _el(user, "liaison-wubook").set_value(LiaisonWubook.cle_api.value)
    await user.should_see(
        "Cet hôtel a un compte adhérent Channel Manager : il ne peut pas passer en clé API.", retries=20
    )
    assert _el(user, "liaison-wubook-valider").enabled is False
    user.find("Annuler").click()
    await user.should_not_see("Liaison Channel Manager de Hôtel UI Créer", retries=20)

    # 4. Doublon d'e-mail puis confirmation (« Créer quand même »).
    user.find(marker="wubook-hotel-ui-doublon").click()
    await user.should_see("Liaison Channel Manager de Hôtel UI Doublon", retries=30)
    _el(user, "liaison-wubook").set_value(LiaisonWubook.compte_adherent.value)
    _remplir_formulaire("LUC@ui-creer.fr")
    user.find(marker="liaison-wubook-mdp").type(_MDP_SUPER)
    user.find(marker="liaison-wubook-valider").click()
    await user.should_see("Un compte Channel Manager existe déjà avec cet e-mail.", retries=30)
    await user.should_see("Voir les comptes existants")
    await user.should_see(marker="confirmer-doublon-wubook")
    user.find(marker="confirmer-doublon-wubook").click()
    await user.should_see("Compte Channel Manager créé : Hôtel UI Doublon", retries=40)
    user.find("Fermer").click()
    await user.should_not_see("Compte Channel Manager créé : Hôtel UI Doublon", retries=20)
    assert h_doublon

    # 5. Incertitude (CreationIncertaine) -> message + bascule vers « Relier un compte existant ».
    original_creer = wired.ClientWiredAdministrateur.creer_compte

    def simuler_incertitude(self, etab, prop):
        original_creer(self, etab, prop)
        raise ReponseIncertaine("Le Channel Manager n'a pas répondu.")

    monkeypatch.setattr(wired.ClientWiredAdministrateur, "creer_compte", simuler_incertitude)
    user.find(marker="wubook-hotel-ui-incertain").click()
    await user.should_see("Liaison Channel Manager de Hôtel UI Incertain", retries=30)
    _el(user, "liaison-wubook").set_value(LiaisonWubook.compte_adherent.value)
    _remplir_formulaire("incertain@ui.fr")
    user.find(marker="liaison-wubook-mdp").type(_MDP_SUPER)
    user.find(marker="liaison-wubook-valider").click()
    await user.should_see("Le Channel Manager n'a pas confirmé la création.", retries=30)
    assert _el(user, "mode-compte-adherent").value == "relier"
    await user.should_see(f"Déjà relié à Hôtel UI Créer : établissement {lcode_cree}", retries=30)
    assert _el(user, "liaison-wubook-valider").text == "Relier ce compte"
    monkeypatch.setattr(wired.ClientWiredAdministrateur, "creer_compte", original_creer)
    user.find("Annuler").click()
    await user.should_not_see("Liaison Channel Manager de Hôtel UI Incertain", retries=20)
    assert h_incertain

    # 6. Relier le compte existant créé lors de l'incertitude, puis vérifier « Mot de passe non connu ».
    user.find(marker="wubook-hotel-ui-relier").click()
    await user.should_see("Liaison Channel Manager de Hôtel UI Relier", retries=30)
    _el(user, "liaison-wubook").set_value(LiaisonWubook.compte_adherent.value)
    _el(user, "mode-compte-adherent").set_value("relier")
    await user.should_see(f"Déjà relié à Hôtel UI Créer : établissement {lcode_cree}", retries=30)
    select_existant = _el(user, "compte-existant-wubook")
    assert select_existant.value is None
    assert _el(user, "liaison-wubook-valider").enabled is False
    select_existant.set_value(next(iter(select_existant.options)))
    assert _el(user, "liaison-wubook-valider").enabled is True
    user.find(marker="liaison-wubook-mdp").type(_MDP_SUPER)
    user.find(marker="liaison-wubook-valider").click()
    await user.should_see("Compte adhérent Channel Manager relié.", retries=30)
    with user.scope(marker="hotel-admin-hotel-ui-relier"):
        await user.should_see("Channel Manager : compte adhérent", retries=30)

    user.find(marker="wubook-hotel-ui-relier").click()
    await user.should_see("Liaison Channel Manager de Hôtel UI Relier", retries=30)
    user.find(marker="liaison-wubook-mdp").type(_MDP_SUPER)
    user.find(marker="afficher-mdp-wubook").click()
    await user.should_see("Mot de passe non connu de Ma Réceptionniste.", retries=30)
    user.find("Annuler").click()
    await user.should_not_see("Liaison Channel Manager de Hôtel UI Relier", retries=20)
    assert h_relier


@pytest.mark.usefixtures("notify_realiste")
async def test_ecran_admin_fermeture_dialogue_pendant_creation_actualise_liste(
    user: User,
    faux_wubook: FauxWubook,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    super_admin = _creer_super_admin("super@fermeture-ui.fr")
    monkeypatch.setattr(administration, "current_user", lambda: super_admin)
    enregistrer_cle_administrateur(JETON_ADMINISTRATEUR, mot_de_passe_super_admin=_MDP_SUPER)
    _creer_hotel_vierge("hotel-fermeture", "Hôtel Fermeture")

    await _connecter(user, "super@fermeture-ui.fr", _MDP_SUPER, attente="Administration de la plateforme")
    user.find(marker="wubook-hotel-fermeture").click()
    await user.should_see("Liaison Channel Manager de Hôtel Fermeture", retries=30)
    _el(user, "liaison-wubook").set_value(LiaisonWubook.compte_adherent.value)
    _el(user, "wubook-etab-adresse").set_value("1 rue Haute")
    _el(user, "wubook-etab-cp").set_value("06130")
    _el(user, "wubook-etab-ville").set_value("Grasse")
    _el(user, "wubook-etab-tel").set_value("0493000000")
    _el(user, "wubook-etab-site").set_value("https://fermeture.fr")
    _el(user, "wubook-etab-email-contact").set_value("c@fermeture.fr")
    _el(user, "wubook-etab-email-resa").set_value("r@fermeture.fr")
    _el(user, "wubook-prop-prenom").set_value("Anne")
    _el(user, "wubook-prop-nom").set_value("Roy")
    _el(user, "wubook-prop-tel").set_value("0600000000")
    _el(user, "wubook-prop-email").set_value("anne@fermeture.fr")
    user.find(marker="liaison-wubook-mdp").type(_MDP_SUPER)

    depart = threading.Event()
    liberer = threading.Event()

    def bloquer(methode: str) -> None:
        if methode == "corporate_new_account_and_property":
            depart.set()
            liberer.wait(timeout=5)

    faux_wubook.avant_appel = bloquer
    user.find(marker="liaison-wubook-valider").click()
    for _ in range(50):
        if depart.is_set():
            break
        await asyncio.sleep(0.02)
    assert depart.is_set()
    # Ferme le dialogue avant la réponse WuBook.
    user.find("Annuler").click()
    await user.should_not_see("Liaison Channel Manager de Hôtel Fermeture", retries=20)
    liberer.set()
    faux_wubook.avant_appel = lambda _: None

    # La liste des hôtels s'actualise quand même sans erreur.
    await user.should_see("Compte adhérent Channel Manager créé.", retries=40)
    with user.scope(marker="hotel-admin-hotel-fermeture"):
        await user.should_see("Channel Manager : compte adhérent", retries=20)


@pytest.mark.usefixtures("notify_realiste")
async def test_ecrans_hotel_compte_adherent_parametres_tarifs_et_nouvelle_reservation(
    user: User,
    faux_wubook: FauxWubook,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    super_admin = _creer_super_admin("super@hotel-ui-adh.fr")
    monkeypatch.setattr(administration, "current_user", lambda: super_admin)
    enregistrer_cle_administrateur(JETON_ADMINISTRATEUR, mot_de_passe_super_admin=_MDP_SUPER)

    hid = _creer_hotel_vierge("hotel-carte-adh", "Hôtel Carte Adhérent")
    faux_wubook.comptes = {"AC99": {"email": "carte@hotel.fr", "properties": [{"lcode": 900099, "name": "Carte"}]}}
    relier_compte_adherent(hid, "AC99", 900099, mot_de_passe_super_admin=_MDP_SUPER)

    with contexte_hotel(hid), get_session(hid) as session:
        register_user(session, "admin@carte-adh.fr", "Admin Carte", _MDP_HOTEL, hotel_id=hid, est_admin=True)
        session.commit()

    await _connecter(user, "admin@carte-adh.fr", _MDP_HOTEL)

    # 1. Paramètres -> Informations de l'hôtel : badge « Compte adhérent », aucun champ code/clé/suppression.
    await user.open(_CHEMIN_INFORMATIONS_HOTEL)
    await user.should_see("Synchronisation Channel Manager", retries=30)
    await user.should_see("Compte adhérent")
    await user.should_not_see("Token configuré")
    await user.should_not_see(marker="wubook-lcode")
    await user.should_not_see(marker="wubook-token")
    await user.should_not_see("Supprimer la clé API enregistrée")
    await user.should_not_see("900099")

    user.find(marker="enregistrer-wubook").click()
    await user.should_see("Configuration Channel Manager enregistrée.", retries=30)
    await user.should_see("Compte adhérent")
    await user.should_not_see("Token configuré")
    assert lire_config_wubook_hotel(hid).lcode == "900099"

    # 2. Sans clé administrateur : ni /tarifs ni /nouvelle-reservation ne demandent de saisir une clé.
    with get_session_globale() as session:
        session.execute(sa.delete(ConfigurationWubookPlateforme))
        session.commit()

    await user.open(_CHEMIN_TARIFS)
    await user.should_see("La liaison Channel Manager de cet hôtel est momentanément indisponible.", retries=30)
    await user.should_not_see("Renseigner le code établissement et la clé API")

    await user.open(_CHEMIN_NOUVELLE_RESERVATION)
    await user.should_see("Créer une réservation locale", retries=30)
    await user.should_not_see("Configurer le Channel Manager")


def test_messages_identifiants_absents_selon_type_liaison(hotel_defaut_id: int) -> None:
    neutre = "La liaison avec le Channel Manager est momentanément indisponible."
    cle_api = "Renseignez le code établissement et la clé API du Channel Manager dans les informations de l'hôtel."
    for interdit in ("WuBook", "clé", "Renseignez"):
        assert interdit not in neutre

    # Hôtel en compte adhérent avec code établissement mais sans clé administrateur enregistrée.
    hid_adh = _creer_hotel_vierge("hotel-adh-sans-cle", "Hôtel Adhérent Sans Clé")
    with get_session_globale() as session:
        session.execute(sa.delete(ConfigurationWubookPlateforme))
        hotel_adh = session.get(Hotel, hid_adh)
        assert hotel_adh is not None
        hotel_adh.wubook_liaison = LiaisonWubook.compte_adherent
        hotel_adh.wubook_acode = "AC42"
        hotel_adh.wubook_lcode = "900042"
        session.add(hotel_adh)
        session.commit()

    # Hôtel en clé API sans clé enregistrée.
    enregistrer_config_wubook_hotel(lcode="123456", effacer_token=True, hotel_id=hotel_defaut_id)

    jour = aujourd_hui_hotel()
    fin = jour + timedelta(days=2)

    def _appeler_client() -> None:
        with client_wubook():
            pass

    appels = [
        (_appeler_client, SynchronisationImpossible),
        (lister_plans_tarifaires_wubook, ImportWubookImpossible),
        (lister_supplements_wubook, ImportWubookImpossible),
        (lambda: preparer_upload_disponibilites_wubook(jour, fin, aujourd_hui=jour), UploadWubookImpossible),
        (telecharger_reservations_wubook, ImportWubookImpossible),
        (lambda: charger_offre_wubook(jour, fin), ReservationWubookImpossible),
    ]

    for hid, attendu in ((hid_adh, neutre), (hotel_defaut_id, cle_api)):
        with contexte_hotel(hid):
            for appel, exc_type in appels:
                with pytest.raises(exc_type) as exc_info:
                    appel()
                assert str(exc_info.value) == attendu
