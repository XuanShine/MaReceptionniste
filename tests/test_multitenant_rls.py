from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import psycopg.errors
import pytest
from nicegui.testing import User as NiceguiUser
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError
from sqlmodel import Session, select
from wubook.fetching_reservations import Modification, ReservationStatus
from wubook.fetching_reservations import Reservation as WubookReservation

from ma_receptionniste import cache_redis, comptes, db
from ma_receptionniste.administration import creer_hotel_avec_admin
from ma_receptionniste.auth import (
    CHEMIN_CHOIX_HOTEL,
    adhesion_utilisateur,
    authenticate,
    hotels_actifs_utilisateur,
    logout_user,
    register_user,
)
from ma_receptionniste.cache_redis import stocker_apercu_pdf
from ma_receptionniste.comptes import (
    ErreurCompte,
    IdentifiantsInvalides,
    definir_compte_actif,
    lister_comptes,
    modifier_email,
    modifier_pin,
    promouvoir_administrateur,
    verifier_releve,
)
from ma_receptionniste.consultations import uuid_reservation
from ma_receptionniste.disponibilites_wubook import (
    etat_sync_disponibilites,
    reinitialiser_etat_sync_disponibilites,
    sync_auto_due,
)
from ma_receptionniste.facturation import (
    destinataire_de_sejour,
    emettre_facture,
    preparer_apercu,
)
from ma_receptionniste.facturation_pdf import archiver_devis, generer_pdf
from ma_receptionniste.models import (
    TABLES_MULTI_TENANT_SET,
    Chambre,
    CompteurFacture,
    Evenement,
    IdentiteFacturation,
    ImportanceEvenement,
    Produit,
    RegimeTVA,
    Reservation,
    TaxeSejour,
    TypeChambre,
    User,
    UtilisateurHotel,
)
from ma_receptionniste.reservations_internet import (
    _lire_cache_reservations,
    ecrire_cache_reservations_internet,
    vider_cache_reservations_internet,
)
from ma_receptionniste.saisie import (
    ajouter_consommation_produit,
    ajouter_sejour,
    creer_chambre,
    creer_client,
    creer_produit,
    creer_reservation,
    creer_type_chambre,
)
from ma_receptionniste.tenant import HotelContexteManquant, ViolationIsolationHotel, contexte_hotel

_MOT_DE_PASSE = "SecretMultiTenant2026!"


def _preparer_facturation_hotel(session: Session, nom_commercial: str, siren: str) -> None:
    identite = session.exec(select(IdentiteFacturation)).one()
    identite.nom_commercial = nom_commercial
    identite.denomination = f"{nom_commercial} SAS"
    identite.adresse_siege = "10 avenue de Paris, 06130 Grasse"
    identite.siren = siren
    identite.siret = f"{siren}00015"
    identite.regime_tva = RegimeTVA.assujetti
    identite.taux_hebergement_pour_mille = 100


def _creer_reservation_facture_et_devis(
    hotel_id: int,
    *,
    nom_commercial: str,
    siren: str,
    nom_client: str,
    user_id: int,
) -> tuple[int, str, str, str]:
    """Crée un séjour facturé + devis archivé dans un hôtel et renvoie leurs UUID."""
    debut = date(2026, 12, 15)
    with contexte_hotel(hotel_id):
        with db.get_session(hotel_id) as session:
            _preparer_facturation_hotel(session, nom_commercial, siren)
            session.commit()

        type_id = creer_type_chambre("Double")
        chambre_id = creer_chambre("101", 1, type_chambre_id=type_id)
        produit_id = creer_produit("Petit-Déjeuner", 1200)
        client_id = creer_client(nom_client, email=f"{nom_client.lower().replace(' ', '.')}@example.com")
        res_id = creer_reservation(client_id)
        ajouter_sejour(res_id, chambre_id, debut, debut + timedelta(days=2), prix_nuit_centimes=9000)
        ajouter_consommation_produit(res_id, produit_id, quantite=2)

        apercu = preparer_apercu(res_id, destinataire_de_sejour(res_id))
        facture = emettre_facture(apercu, uuid4(), user_id=user_id)
        generer_pdf(facture.id)
        devis = archiver_devis(res_id)
        res_uuid = uuid_reservation(res_id)
        assert res_uuid is not None
        return facture.numero, res_uuid, facture.uuid, devis.uuid


def test_rls_postgres_et_isolation_compteurs_entre_hotels(base, hotel_defaut_id: int) -> None:
    with Session(base) as session:
        role_courant, bypass_rls = session.execute(
            text("SELECT current_user, rolbypassrls FROM pg_roles WHERE rolname = current_user")
        ).one()
        assert role_courant == "app_runtime"
        assert bypass_rls is False

        nb_tables_rls = session.execute(
            text(
                "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'public' AND c.relname = ANY(:tables) "
                "AND c.relrowsecurity IS TRUE AND c.relforcerowsecurity IS TRUE"
            ),
            {"tables": sorted(TABLES_MULTI_TENANT_SET)},
        ).scalar_one()
        assert nb_tables_rls == len(TABLES_MULTI_TENANT_SET) == 50

    creation_b = creer_hotel_avec_admin(
        nom="Hôtel Azur",
        slug="hotel-azur",
        admin_email="patron@hotel-azur.fr",
        admin_nom="Patron Azur",
        admin_mot_de_passe=_MOT_DE_PASSE,
        verifier_droits=False,
    )
    hotel_a = hotel_defaut_id
    hotel_b = creation_b.hotel.id
    assert hotel_b is not None and hotel_b != hotel_a

    with db.get_session(hotel_a) as session_a:
        admin_a = register_user(
            session_a,
            "patron@hotel-panorama.fr",
            "Patron Panorama",
            _MOT_DE_PASSE,
            hotel_id=hotel_a,
            est_admin=True,
        )
        admin_a_id = admin_a.id
        session_a.commit()

    num_a, _, _, _ = _creer_reservation_facture_et_devis(
        hotel_a,
        nom_commercial="Hôtel Panorama",
        siren="111222333",
        nom_client="CLIENT ALPHA",
        user_id=admin_a_id,
    )
    num_b, _, _, _ = _creer_reservation_facture_et_devis(
        hotel_b,
        nom_commercial="Hôtel Azur",
        siren="444555666",
        nom_client="CLIENT BETA",
        user_id=creation_b.admin.id,
    )
    assert num_a == 1
    assert num_b == 1

    with db.get_session(hotel_a) as session_a:
        assert [c.nom for c in session_a.exec(select(Chambre)).all()] == ["101"]
        assert [p.nom for p in session_a.exec(select(Produit)).all()] == ["Petit-Déjeuner"]
        assert session_a.get(CompteurFacture, hotel_a).dernier_numero == 1
        assert [r.id for r in session_a.exec(select(Reservation)).all()] != []
        assert all(r.hotel_id == hotel_a for r in session_a.exec(select(Reservation)).all())

    with db.get_session(hotel_b) as session_b:
        assert [c.nom for c in session_b.exec(select(Chambre)).all()] == ["101"]
        assert [p.nom for p in session_b.exec(select(Produit)).all()] == ["Petit-Déjeuner"]
        assert session_b.get(CompteurFacture, hotel_b).dernier_numero == 1
        assert all(r.hotel_id == hotel_b for r in session_b.exec(select(Reservation)).all())

    # Sans contexte hôtel (app.current_hotel_id = ''), RLS masque les 33 tables multi-tenant.
    with db.get_session_globale() as session_globale:
        for table in sorted(TABLES_MULTI_TENANT_SET):
            compte = session_globale.execute(text(f'SELECT count(*) FROM "{table}"')).scalar_one()
            assert compte == 0, f"Table {table} non vide sans app.current_hotel_id"

    # Rejet SQL direct par la politique RLS WITH CHECK (app_runtime NOBYPASSRLS).
    with contexte_hotel(hotel_a), Session(base) as session_sql:
        with pytest.raises(ProgrammingError) as exc_sql:
            session_sql.execute(
                text(
                    "INSERT INTO produit (hotel_id, nom, prix_unitaire_centimes, taux_tva_pour_mille, "
                    "recurrent, actif, wubook_quantite_par_jour) "
                    "VALUES (:hid, 'Intrusion SQL', 500, 100, false, true, false)"
                ),
                {"hid": hotel_b},
            )
            session_sql.flush()
        assert isinstance(exc_sql.value.orig, psycopg.errors.InsufficientPrivilege)

    # Rejet ORM avant flush (ViolationIsolationHotel & HotelContexteManquant).
    with contexte_hotel(hotel_a), Session(base) as session_orm:
        session_orm.add(Produit(hotel_id=hotel_b, nom="Intrusion ORM", prix_unitaire_centimes=500))
        with pytest.raises(ViolationIsolationHotel):
            session_orm.flush()
        session_orm.rollback()

    with contexte_hotel(None), Session(base) as session_sans_ctx:
        session_sans_ctx.add(TypeChambre(libelle="Sans contexte"))
        with pytest.raises(HotelContexteManquant):
            session_sans_ctx.flush()
        session_sans_ctx.rollback()


async def test_ui_et_http_cross_tenant_renvoient_404(user: NiceguiUser, hotel_defaut_id: int) -> None:
    creation_b = creer_hotel_avec_admin(
        nom="Hôtel B Cross",
        slug="hotel-b-cross",
        admin_email="admin.b@example.com",
        admin_nom="Admin B",
        admin_mot_de_passe=_MOT_DE_PASSE,
        verifier_droits=False,
    )
    hotel_a = hotel_defaut_id
    hotel_b = creation_b.hotel.id
    assert hotel_b is not None

    with db.get_session(hotel_a) as session_a:
        user_a1 = register_user(
            session_a,
            "a1@hotel-panorama.fr",
            "Alice A1",
            _MOT_DE_PASSE,
            hotel_id=hotel_a,
            est_admin=True,
        )
        register_user(
            session_a,
            "a2@hotel-panorama.fr",
            "Bob A2",
            _MOT_DE_PASSE,
            hotel_id=hotel_a,
            est_admin=False,
        )
        user_a1_id = user_a1.id
        session_a.commit()

    _, res_uuid_a, fac_uuid_a, devis_uuid_a = _creer_reservation_facture_et_devis(
        hotel_a,
        nom_commercial="Hôtel Panorama",
        siren="111222333",
        nom_client="Client A",
        user_id=user_a1_id,
    )
    _, res_uuid_b, fac_uuid_b, devis_uuid_b = _creer_reservation_facture_et_devis(
        hotel_b,
        nom_commercial="Hôtel B Cross",
        siren="444555666",
        nom_client="Client B",
        user_id=creation_b.admin.id,
    )

    token_a = stocker_apercu_pdf(b"%PDF-1.4\n%apercu-a", user_id=user_a1_id, hotel_id=hotel_a)
    token_b = stocker_apercu_pdf(b"%PDF-1.4\n%apercu-b", user_id=creation_b.admin.id, hotel_id=hotel_b)

    # Connexion en tant que user_a1 dans l'Hôtel A.
    await user.open("/login")
    user.find("Email").type("a1@hotel-panorama.fr")
    user.find("Mot de passe").type(_MOT_DE_PASSE)
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)

    # Ressources de A accessibles.
    await user.open(f"/reservations/{res_uuid_a}")
    await user.should_see("Client A", retries=30)
    assert (await user.http_client.get(f"/factures/{fac_uuid_a}.pdf")).status_code == 200
    assert (await user.http_client.get(f"/devis/{devis_uuid_a}.pdf")).status_code == 200
    assert (await user.http_client.get(f"/factures/apercu/{token_a}.pdf")).content.startswith(b"%PDF-1.4")

    # Ressources de B inaccessibles depuis A (404 / message d'absence).
    await user.open(f"/reservations/{res_uuid_b}")
    await user.should_see("Cette réservation n'existe pas.", retries=30)
    assert (await user.http_client.get(f"/factures/{fac_uuid_b}.pdf")).status_code == 404
    assert (await user.http_client.get(f"/devis/{devis_uuid_b}.pdf")).status_code == 404
    assert (await user.http_client.get(f"/factures/apercu/{token_b}.pdf")).status_code == 404

    # Autre utilisateur user_a2 du même hôtel A : jeton aperçu de user_a1 rejeté en 404.
    with user.client:
        logout_user()
    await user.open("/login")
    user.find("Email").type("a2@hotel-panorama.fr")
    user.find("Mot de passe").type(_MOT_DE_PASSE)
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)
    assert (await user.http_client.get(f"/factures/apercu/{token_a}.pdf")).status_code == 404


async def test_releve_revocation_par_hotel_et_selecteur_choisir_hotel(
    user: NiceguiUser,
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    creation_b = creer_hotel_avec_admin(
        nom="Hôtel Cimes",
        slug="hotel-cimes",
        admin_email="admin@hotel-cimes.fr",
        admin_nom="Admin Cimes",
        admin_mot_de_passe=_MOT_DE_PASSE,
        verifier_droits=False,
    )
    hotel_a = hotel_defaut_id
    hotel_b = creation_b.hotel.id
    assert hotel_b is not None

    with db.get_session(hotel_a) as session_a:
        admin_a = register_user(
            session_a,
            "admin@hotel-panorama.fr",
            "Admin Panorama",
            _MOT_DE_PASSE,
            hotel_id=hotel_a,
            est_admin=True,
        )
        multi = register_user(
            session_a,
            "polyvalent@example.com",
            "Paul Polyvalent",
            _MOT_DE_PASSE,
            hotel_id=hotel_a,
            est_admin=False,
        )
        admin_a_id = admin_a.id
        multi_id = multi.id
        session_a.commit()

    with db.get_session_globale() as session_g:
        session_g.add(UtilisateurHotel(user_id=multi_id, hotel_id=hotel_b, est_admin=False, actif=True))
        session_g.commit()
        admin_a_obj = session_g.get(type(admin_a), admin_a_id)
        admin_b_obj = creation_b.admin

    # PIN distinct par hôtel et listes de comptes isolées.
    monkeypatch.setattr(comptes, "current_user", lambda: admin_a_obj)
    with contexte_hotel(hotel_a):
        modifier_pin(multi_id, "1111", mot_de_passe_admin=_MOT_DE_PASSE)
        assert verifier_releve("nav-a", multi_id, "1111").id == multi_id
        with pytest.raises(IdentifiantsInvalides):
            verifier_releve("nav-a", multi_id, "2222")
        noms_a = {c.nom for c in lister_comptes()}
        assert noms_a == {"Admin Panorama", "Paul Polyvalent"}

    monkeypatch.setattr(comptes, "current_user", lambda: admin_b_obj)
    with contexte_hotel(hotel_b):
        modifier_pin(multi_id, "2222", mot_de_passe_admin=_MOT_DE_PASSE)
        assert verifier_releve("nav-b", multi_id, "2222").id == multi_id
        with pytest.raises(IdentifiantsInvalides):
            verifier_releve("nav-b", multi_id, "1111")
        noms_b = {c.nom for c in lister_comptes()}
        assert noms_b == {"Admin Cimes", "Paul Polyvalent"}

    # Avant désactivation : connexion UI d'un utilisateur multi-hôtel -> /choisir-hotel -> bascule A/B.
    await user.open("/login")
    user.find("Email").type("polyvalent@example.com")
    user.find("Mot de passe").type(_MOT_DE_PASSE)
    user.find("Se connecter").click()
    await user.should_see("Choisir un établissement", retries=30)
    await user.should_see("Hôtel Panorama")
    await user.should_see("Hôtel Cimes")

    user.find(marker="choisir-hotel-hotel-cimes").click()
    await user.should_see("Aujourd'hui", retries=30)
    await user.should_see("Hôtel Cimes")

    await user.open(CHEMIN_CHOIX_HOTEL)
    await user.should_see("Choisir un établissement", retries=30)
    user.find(marker="choisir-hotel-hotel-panorama").click()
    await user.should_see("Aujourd'hui", retries=30)
    await user.should_see("Hôtel Panorama")

    # Révocation ciblée (hotel_a, multi_id) : A est coupé, B reste actif.
    monkeypatch.setattr(comptes, "current_user", lambda: admin_a_obj)
    with contexte_hotel(hotel_a):
        definir_compte_actif(multi_id, False, mot_de_passe_admin=_MOT_DE_PASSE)
        assert adhesion_utilisateur(multi_id, hotel_a) is None
        with pytest.raises(IdentifiantsInvalides):
            verifier_releve("nav-a-revoked", multi_id, "1111")

    with db.get_session_globale() as session_g:
        assert authenticate(session_g, "polyvalent@example.com", _MOT_DE_PASSE) is not None
    hotels_restants = hotels_actifs_utilisateur(multi_id)
    assert [h.id for h in hotels_restants] == [hotel_b]
    with contexte_hotel(hotel_b):
        assert verifier_releve("nav-b-actif", multi_id, "2222").id == multi_id


def test_promouvoir_administrateur_est_isole_par_etablissement(
    hotel_defaut_id: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    hotel_a = hotel_defaut_id
    hotel_b = creer_hotel_avec_admin(
        nom="Hôtel Brume",
        slug="hotel-brume",
        admin_email="admin@hotel-brume.fr",
        admin_nom="Admin Brume",
        admin_mot_de_passe=_MOT_DE_PASSE,
        verifier_droits=False,
    ).hotel.id
    assert hotel_b is not None

    with db.get_session(hotel_a) as session:
        admin_a = register_user(
            session, "admin.a@hotel-panorama.fr", "Admin A", _MOT_DE_PASSE, hotel_id=hotel_a, est_admin=True
        )
        session.expunge(admin_a)
        multi = register_user(
            session, "polyvalent@example.com", "Paul Multi", _MOT_DE_PASSE, hotel_id=hotel_a, est_admin=False
        )
    with db.get_session(hotel_b) as session:
        session.add(UtilisateurHotel(user_id=multi.id, hotel_id=hotel_b, est_admin=False, actif=True))
        employe_b = register_user(
            session, "employe.b@hotel-brume.fr", "Employé B", _MOT_DE_PASSE, hotel_id=hotel_b, est_admin=False
        )

    monkeypatch.setattr(comptes, "current_user", lambda: admin_a)
    with contexte_hotel(hotel_a):
        with pytest.raises(ErreurCompte, match="n'existe plus"):
            promouvoir_administrateur(employe_b.id, mot_de_passe_admin=_MOT_DE_PASSE)
        with db.get_session_globale() as session:
            assert session.get(UtilisateurHotel, (employe_b.id, hotel_b)).est_admin is False
        promouvoir_administrateur(multi.id, mot_de_passe_admin=_MOT_DE_PASSE)

    with db.get_session_globale() as session:
        assert session.get(UtilisateurHotel, (multi.id, hotel_a)).est_admin is True
        assert session.get(UtilisateurHotel, (multi.id, hotel_b)).est_admin is False
        assert session.get(User, multi.id).est_super_admin is False


async def test_modifier_email_est_isole_par_etablissement(
    user: NiceguiUser,
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    creation_b = creer_hotel_avec_admin(
        nom="Hôtel Brume",
        slug="hotel-brume",
        admin_email="admin@hotel-brume.fr",
        admin_nom="Admin Brume",
        admin_mot_de_passe=_MOT_DE_PASSE,
        verifier_droits=False,
    )
    hotel_a = hotel_defaut_id
    hotel_b = creation_b.hotel.id
    assert hotel_b is not None

    with db.get_session(hotel_a) as session_a:
        admin_a = register_user(
            session_a,
            "admin.a@hotel-panorama.fr",
            "Admin A",
            _MOT_DE_PASSE,
            hotel_id=hotel_a,
            est_admin=True,
        )
        employe_a = register_user(
            session_a,
            "employe.a@hotel-panorama.fr",
            "Employé A",
            _MOT_DE_PASSE,
            hotel_id=hotel_a,
            est_admin=False,
        )
        multi = register_user(
            session_a,
            "polyvalent.email@example.com",
            "Paul Multi",
            _MOT_DE_PASSE,
            hotel_id=hotel_a,
            est_admin=False,
        )
        super_admin = register_user(
            session_a,
            "super@plateforme.test",
            "Super Plateforme",
            _MOT_DE_PASSE,
            hotel_id=hotel_a,
            est_admin=False,
            est_super_admin=True,
        )
        admin_a_id = admin_a.id
        employe_a_id = employe_a.id
        multi_id = multi.id
        super_admin_id = super_admin.id
        session_a.commit()

    with db.get_session_globale() as session_g:
        session_g.add(UtilisateurHotel(user_id=multi_id, hotel_id=hotel_b, est_admin=False, actif=True))
        session_g.commit()
    with db.get_session(hotel_b) as session_b:
        employe_b = register_user(
            session_b,
            "employe.b@hotel-brume.fr",
            "Employé B",
            _MOT_DE_PASSE,
            hotel_id=hotel_b,
            est_admin=False,
        )
        employe_b_id = employe_b.id
        session_b.commit()

    with db.get_session_globale() as session_g:
        admin_a_obj = session_g.get(type(admin_a), admin_a_id)
        multi_obj = session_g.get(type(multi), multi_id)
        super_admin_obj = session_g.get(type(super_admin), super_admin_id)
        session_g.expunge_all()

    with monkeypatch.context() as mp, contexte_hotel(hotel_a):
        mp.setattr(comptes, "current_user", lambda: admin_a_obj)
        with pytest.raises(ErreurCompte, match="n'existe plus"):
            modifier_email(employe_b_id, "libre@example.com", mot_de_passe_admin=_MOT_DE_PASSE)
        with pytest.raises(ErreurCompte, match="existe déjà"):
            modifier_email(employe_a_id, "employe.b@hotel-brume.fr", mot_de_passe_admin=_MOT_DE_PASSE)

        modifiables = {c.id: c.email_modifiable for c in lister_comptes()}
        assert modifiables == {
            admin_a_id: True,
            employe_a_id: True,
            multi_id: False,
            super_admin_id: False,
        }
        with pytest.raises(ErreurCompte, match="autre établissement"):
            modifier_email(multi_id, "autre@example.com", mot_de_passe_admin=_MOT_DE_PASSE)
        with pytest.raises(ErreurCompte, match="super-administrateur"):
            modifier_email(super_admin_id, "autre-super@example.com", mot_de_passe_admin=_MOT_DE_PASSE)

    await user.open("/login?redirect_to=/parametres/utilisateurs")
    user.find("Email").type("admin.a@hotel-panorama.fr")
    user.find("Mot de passe").type(_MOT_DE_PASSE)
    user.find("Se connecter").click()
    await user.should_see("employe.a@hotel-panorama.fr", retries=30)

    with user.scope(marker=f"utilisateur-{employe_a_id}"):
        await user.should_see("Modifier l'email")
    with user.scope(marker=f"utilisateur-{admin_a_id}"):
        await user.should_see("Modifier l'email")
    with user.scope(marker=f"utilisateur-{multi_id}"):
        await user.should_not_see("Modifier l'email")
    with user.scope(marker=f"utilisateur-{super_admin_id}"):
        await user.should_not_see("Modifier l'email")

    # Si admin_a est aussi administrateur actif de hotel_b, l'email du compte multi-établissement est modifiable.
    with db.get_session_globale() as session_g:
        session_g.add(UtilisateurHotel(user_id=admin_a_id, hotel_id=hotel_b, est_admin=True, actif=True))
        adh_multi_a = session_g.get(UtilisateurHotel, (multi_id, hotel_a))
        adh_multi_a.est_admin = True
        adh_super_a = session_g.get(UtilisateurHotel, (super_admin_id, hotel_a))
        adh_super_a.est_admin = True
        session_g.commit()

    with monkeypatch.context() as mp, contexte_hotel(hotel_a):
        mp.setattr(comptes, "current_user", lambda: admin_a_obj)
        assert next(c for c in lister_comptes() if c.id == multi_id).email_modifiable is True
        modifier_email(multi_id, "polyvalent.maj@example.com", mot_de_passe_admin=_MOT_DE_PASSE)

        # Le compte multi-établissement admin de hotel_a peut modifier son propre email.
        mp.setattr(comptes, "current_user", lambda: multi_obj)
        modifier_email(multi_id, "polyvalent.self@example.com", mot_de_passe_admin=_MOT_DE_PASSE)

        # Le super-admin agissant en admin dans hotel_a peut modifier les comptes rattachés à hotel_a,
        # mais pas un compte absent de hotel_a.
        mp.setattr(comptes, "current_user", lambda: super_admin_obj)
        assert all(c.email_modifiable for c in lister_comptes())
        modifier_email(multi_id, "polyvalent.super@example.com", mot_de_passe_admin=_MOT_DE_PASSE)
        with pytest.raises(ErreurCompte, match="n'existe plus"):
            modifier_email(employe_b_id, "brume.interdit@example.com", mot_de_passe_admin=_MOT_DE_PASSE)

    with db.get_session_globale() as session_g:
        assert authenticate(session_g, "polyvalent.super@example.com", _MOT_DE_PASSE).id == multi_id


def test_wubook_cache_et_sync_disponibilites_isoles_par_hotel(hotel_defaut_id: int) -> None:
    creation_b = creer_hotel_avec_admin(
        nom="Hôtel WuBook B",
        slug="hotel-wubook-b",
        admin_email="wubook.b@example.com",
        admin_nom="Admin WB",
        admin_mot_de_passe=_MOT_DE_PASSE,
        verifier_droits=False,
    )
    hotel_a = hotel_defaut_id
    hotel_b = creation_b.hotel.id
    assert hotel_b is not None

    resa_a = WubookReservation(
        code=9001,
        status=ReservationStatus.CONFIRMED,
        modification=Modification(),
        amount=140.0,
        arrival=date(2026, 12, 20),
        departure=date(2026, 12, 22),
        customer_name="Alice",
        customer_surname="Alpha",
    )
    resa_b = WubookReservation(
        code=9002,
        status=ReservationStatus.CONFIRMED,
        modification=Modification(),
        amount=180.0,
        arrival=date(2026, 12, 21),
        departure=date(2026, 12, 23),
        customer_name="Bruno",
        customer_surname="Beta",
    )

    horodatage = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    ecrire_cache_reservations_internet({9001: resa_a}, telecharge_le=horodatage, hotel_id=hotel_a)
    ecrire_cache_reservations_internet({9002: resa_b}, telecharge_le=horodatage, hotel_id=hotel_b)

    resas_a, _ = _lire_cache_reservations(hotel_a)
    resas_b, _ = _lire_cache_reservations(hotel_b)
    assert set(resas_a.keys()) == {9001}
    assert set(resas_b.keys()) == {9002}

    vider_cache_reservations_internet(hotel_a)
    assert _lire_cache_reservations(hotel_a)[0] == {}
    assert set(_lire_cache_reservations(hotel_b)[0].keys()) == {9002}

    # L'état de file WuBook wubook:sync:{hotel_id} est isolé par hôtel.
    cache_redis.ecrire_json(
        f"wubook:sync:{hotel_a}",
        {
            "dates_en_attente": ["2026-12-20", "2026-12-21"],
            "dates_reportees_ota": [],
            "premiere_modif": None,
            "derniere_modif": None,
            "prochain_envoi": None,
            "backoff_jusqu_a": None,
            "echecs_consecutifs": 0,
            "dernier_envoi_le": None,
            "dernier_resultat": None,
            "derniere_erreur": None,
        },
    )
    etat_a = etat_sync_disponibilites(hotel_a)
    etat_b = etat_sync_disponibilites(hotel_b)
    assert etat_a.nb_jours_en_attente == 2
    assert etat_b.nb_jours_en_attente == 0
    assert sync_auto_due(hotel_b) is False

    reinitialiser_etat_sync_disponibilites(hotel_a)
    assert etat_sync_disponibilites(hotel_a).nb_jours_en_attente == 0

    with db.get_session(hotel_a) as session_a:
        session_a.add(
            Evenement(
                nom="Congrès A",
                date_debut=date(2026, 12, 20),
                date_fin=date(2026, 12, 22),
                importance=ImportanceEvenement.informative,
            )
        )
        session_a.add(TaxeSejour(nom="Taxe Isolée A", prix_unitaire_centimes=150, wubook_addon_id=777111))
        session_a.commit()
    with db.get_session(hotel_b) as session_b:
        assert session_b.exec(select(Evenement)).all() == []
        assert session_b.exec(select(TaxeSejour).where(TaxeSejour.nom == "Taxe Isolée A")).all() == []
