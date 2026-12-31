"""Tests de la clé du compte administrateur WuBook (migration, métier et écran super-admin)."""

from __future__ import annotations

import logging
import threading
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic.config import Config
from faux_wubook import JETON_ADMINISTRATEUR, FauxWubook, Refus
from nicegui.testing import User
from sqlalchemy import Engine, text
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from alembic import command
from ma_receptionniste import administration, comptes_wubook, db, wired
from ma_receptionniste.administration import AccesSuperAdminRefuse, ErreurAdministration
from ma_receptionniste.auth import register_user
from ma_receptionniste.comptes_wubook import (
    ComptesDisponibles,
    CompteWubookSimilaire,
    CreationIncertaine,
    DemandeCompteWubook,
    EtablissementDisponible,
    EtatCleAdministrateur,
    comptes_adherents_disponibles,
    creer_compte_adherent,
    enregistrer_cle_administrateur,
    etat_cle_administrateur,
    exiger_hotel_sans_wubook,
    lire_mot_de_passe_wubook,
    lister_comptes_wubook,
    proposer_compte_wubook,
    relier_compte_adherent,
)
from ma_receptionniste.db import get_session, get_session_globale, initialiser_donnees_hotel
from ma_receptionniste.models import (
    ChambreTarif,
    ChambreVirtuelle,
    CompteEmail,
    ConfigurationWubookPlateforme,
    FournisseurEmail,
    Hotel,
    IdentiteFacturation,
    LiaisonWubook,
    PlanRestriction,
    PlanTarifaire,
    TypeChambre,
    TypePlanRestriction,
    TypePlanTarifaire,
)
from ma_receptionniste.tenant import contexte_hotel
from ma_receptionniste.wired import (
    CompteWired,
    EtablissementACreer,
    EtablissementWired,
    ProprietaireACreer,
    ReponseIncertaine,
)
from ma_receptionniste.wubook import ImportWubookImpossible, cle_administrateur_wubook
from tests.conftest import TEST_DATABASE_MIGRATION_URL

_RACINE = Path(__file__).resolve().parents[1]
_MDP_SUPER = "SuperAdminPass2026!"
_MDP_HOTEL = "HotelAdminPass2026!"


def _alembic_config() -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(_RACINE / "alembic"))
    cfg.set_main_option("sqlalchemy.url", TEST_DATABASE_MIGRATION_URL)
    return cfg


def _el(user: User, marque: str):
    [trouve] = user.find(marker=marque).elements
    return trouve


def _creer_super_admin(email: str = "super@wubook-admin.fr") -> db.User:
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


async def _connecter_super_admin(user: User, email: str) -> None:
    await user.open("/login")
    user.find("Email").type(email)
    user.find("Mot de passe").type(_MDP_SUPER)
    user.find("Se connecter").click()
    await user.should_see("Administration de la plateforme", retries=30)


def test_migration_0021_aller_retour_et_droits_app_runtime(migrator_engine: Engine, base: Engine) -> None:
    cfg = _alembic_config()
    try:
        command.downgrade(cfg, "0020")
        with migrator_engine.connect() as conn:
            existe = conn.execute(
                text(
                    "SELECT EXISTS (SELECT 1 FROM pg_tables "
                    "WHERE schemaname = 'public' AND tablename = 'configuration_wubook_plateforme')"
                )
            ).scalar_one()
        assert existe is False

        command.upgrade(cfg, "0021")
        with Session(base) as session:
            session.execute(
                text("INSERT INTO configuration_wubook_plateforme (id, cle_chiffree) VALUES (1, 'valeur-chiffree')")
            )
            session.commit()
            assert (
                session.execute(
                    text("SELECT cle_chiffree FROM configuration_wubook_plateforme WHERE id = 1")
                ).scalar_one()
                == "valeur-chiffree"
            )
            session.execute(text("UPDATE configuration_wubook_plateforme SET cle_chiffree = 'autre' WHERE id = 1"))
            session.commit()
            assert (
                session.execute(
                    text("SELECT cle_chiffree FROM configuration_wubook_plateforme WHERE id = 1")
                ).scalar_one()
                == "autre"
            )
            with pytest.raises(IntegrityError):
                session.execute(
                    text("INSERT INTO configuration_wubook_plateforme (id, cle_chiffree) VALUES (2, 'interdit')")
                )
            session.rollback()
            session.execute(text("DELETE FROM configuration_wubook_plateforme WHERE id = 1"))
            session.commit()
    finally:
        command.upgrade(cfg, "head")


def test_droits_mot_de_passe_et_cle_vide(hotel_defaut_id: int, monkeypatch: pytest.MonkeyPatch) -> None:
    super_admin = _creer_super_admin()
    with get_session(hotel_defaut_id) as session:
        admin_hotel = register_user(
            session, "admin@hotel.fr", "Admin", _MDP_HOTEL, hotel_id=hotel_defaut_id, est_admin=True
        )
        employe = register_user(
            session, "emp@hotel.fr", "Employé", _MDP_HOTEL, hotel_id=hotel_defaut_id, est_admin=False
        )
        session.commit()
        session.refresh(admin_hotel)
        session.refresh(employe)
        session.expunge(admin_hotel)
        session.expunge(employe)

    for compte in (None, employe, admin_hotel):
        monkeypatch.setattr(administration, "current_user", lambda u=compte: u)
        with pytest.raises(AccesSuperAdminRefuse):
            etat_cle_administrateur()
        with pytest.raises(AccesSuperAdminRefuse):
            enregistrer_cle_administrateur("cle-api", mot_de_passe_super_admin=_MDP_SUPER)
        with pytest.raises(AccesSuperAdminRefuse):
            lister_comptes_wubook()

    monkeypatch.setattr(administration, "current_user", lambda: super_admin)
    assert etat_cle_administrateur() == EtatCleAdministrateur(enregistree=False, modifie_le=None)

    with pytest.raises(ErreurAdministration, match="mot de passe"):
        enregistrer_cle_administrateur("cle-api", mot_de_passe_super_admin="mauvais-mdp")

    for vide in ("", "   "):
        with pytest.raises(
            ErreurAdministration, match="Saisissez la clé API du compte administrateur Channel Manager."
        ):
            enregistrer_cle_administrateur(vide, mot_de_passe_super_admin=_MDP_SUPER)

    assert cle_administrateur_wubook() is None


def test_chiffrement_remplacement_ligne_unique_et_cle_illisible(monkeypatch: pytest.MonkeyPatch) -> None:
    super_admin = _creer_super_admin()
    monkeypatch.setattr(administration, "current_user", lambda: super_admin)

    premiere = enregistrer_cle_administrateur("  cle-admin-secrete-1  ", mot_de_passe_super_admin=_MDP_SUPER)
    assert premiere.enregistree is True
    assert premiere.modifie_le is not None

    with get_session_globale() as session:
        lignes = session.exec(select(ConfigurationWubookPlateforme)).all()
        assert len(lignes) == 1
        assert lignes[0].id == 1
        assert lignes[0].cle_chiffree != "cle-admin-secrete-1"
        assert "cle-admin-secrete-1" not in lignes[0].cle_chiffree
        # Recule la date pour vérifier que le remplacement la met à jour.
        ancienne_date = datetime.now(UTC) - timedelta(hours=2)
        lignes[0].modifie_le = ancienne_date
        session.add(lignes[0])
        session.commit()

    # Lecture déchiffrée sans contrôle de droits.
    monkeypatch.setattr(administration, "current_user", lambda: None)
    assert cle_administrateur_wubook() == "cle-admin-secrete-1"

    # Remplacement : une seule ligne et date mise à jour.
    monkeypatch.setattr(administration, "current_user", lambda: super_admin)
    seconde = enregistrer_cle_administrateur("cle-admin-secrete-2", mot_de_passe_super_admin=_MDP_SUPER)
    assert seconde.enregistree is True
    assert seconde.modifie_le is not None
    assert seconde.modifie_le > ancienne_date
    assert cle_administrateur_wubook() == "cle-admin-secrete-2"

    with get_session_globale() as session:
        lignes = session.exec(select(ConfigurationWubookPlateforme)).all()
        assert len(lignes) == 1
        assert "cle-admin-secrete-2" not in lignes[0].cle_chiffree
        lignes[0].cle_chiffree = "donnees-corrompues"
        session.add(lignes[0])
        session.commit()

    with pytest.raises(
        ImportWubookImpossible, match="La clé du compte administrateur Channel Manager est illisible."
    ):
        cle_administrateur_wubook()
    with pytest.raises(ErreurAdministration, match="La clé du compte administrateur Channel Manager est illisible."):
        lister_comptes_wubook()


def test_lister_comptes_wubook_sans_cle_refusee_et_panne(
    faux_wubook: FauxWubook,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    super_admin = _creer_super_admin()
    monkeypatch.setattr(administration, "current_user", lambda: super_admin)

    with pytest.raises(
        ErreurAdministration, match="Enregistrez d'abord la clé du compte administrateur Channel Manager."
    ):
        lister_comptes_wubook()

    cle_fausse = "cle-invalide-confidentielle-123"
    enregistrer_cle_administrateur(cle_fausse, mot_de_passe_super_admin=_MDP_SUPER)
    with pytest.raises(ErreurAdministration, match="refusé") as refus:
        lister_comptes_wubook()
    assert cle_fausse not in str(refus.value)

    enregistrer_cle_administrateur(JETON_ADMINISTRATEUR, mot_de_passe_super_admin=_MDP_SUPER)
    assert lister_comptes_wubook() == []

    faux_wubook.comptes = {
        "C1": {"email": "hotel@exemple.fr", "properties": [{"lcode": 424242, "name": "Hôtel Test"}]},
    }
    assert lister_comptes_wubook() == [
        CompteWired(
            code="C1",
            email="hotel@exemple.fr",
            etablissements=(EtablissementWired(lcode=424242, nom="Hôtel Test"),),
        )
    ]

    monkeypatch.setattr(wired, "URL_WIRED", "http://127.0.0.1:9/xrws/")
    with pytest.raises(ErreurAdministration, match="n'a pas répondu") as panne:
        lister_comptes_wubook()
    assert JETON_ADMINISTRATEUR not in str(panne.value)


@pytest.mark.usefixtures("notify_realiste")
async def test_ecran_admin_cle_administrateur_wubook(
    user: User,
    faux_wubook: FauxWubook,
) -> None:
    _creer_super_admin("super@ecran-cle.fr")
    await _connecter_super_admin(user, "super@ecran-cle.fr")

    await user.should_see(marker="compte-administrateur-wubook", retries=30)
    with user.scope(marker="compte-administrateur-wubook"):
        await user.should_see("Compte administrateur Channel Manager")
        await user.should_see("Aucune clé")
        await user.should_see("Enregistrer la clé")
        await user.should_not_see(marker="tester-cle-administrateur")

    # Enregistrement de la clé.
    user.find(marker="modifier-cle-administrateur").click()
    await user.should_see("Enregistrer la clé du compte administrateur Channel Manager", retries=30)
    champ_cle = _el(user, "cle-administrateur")
    assert champ_cle._props.get("autocomplete") == "off"
    assert not champ_cle.value

    # Clé vide refusée.
    user.find(marker="cle-administrateur-mdp").type(_MDP_SUPER)
    user.find(marker="cle-administrateur-valider").click()
    await user.should_see("Saisissez la clé API du compte administrateur Channel Manager.", retries=30)
    assert _el(user, "cle-administrateur-mdp").value == ""

    # Mauvais mot de passe refusé.
    user.find(marker="cle-administrateur").type(JETON_ADMINISTRATEUR)
    user.find(marker="cle-administrateur-mdp").type("mauvais-mdp")
    user.find(marker="cle-administrateur-valider").click()
    await user.should_see("Votre mot de passe est incorrect.", retries=30)
    assert _el(user, "cle-administrateur-mdp").value == ""

    # Validation réussie.
    user.find(marker="cle-administrateur-mdp").type(_MDP_SUPER)
    user.find(marker="cle-administrateur-valider").click()
    await user.should_see("Clé du compte administrateur Channel Manager enregistrée.", retries=30)
    await user.should_not_see("Enregistrer la clé du compte administrateur Channel Manager", retries=30)

    with user.scope(marker="compte-administrateur-wubook"):
        await user.should_see("Clé enregistrée", retries=30)
        await user.should_see("Enregistrée le ")
        await user.should_see("Remplacer la clé")
        await user.should_see(marker="tester-cle-administrateur")

    # Test de la clé : 0, 1, puis 2 comptes.
    user.find(marker="tester-cle-administrateur").click()
    await user.should_see("Clé valide : aucun compte pour l'instant.", retries=30)

    faux_wubook.comptes = {"C1": {"email": "a@hotel.fr", "properties": [101]}}
    user.find(marker="tester-cle-administrateur").click()
    await user.should_see("Clé valide : 1 compte.", retries=30)

    faux_wubook.comptes["C2"] = {"email": "b@hotel.fr", "properties": [102]}
    user.find(marker="tester-cle-administrateur").click()
    await user.should_see("Clé valide : 2 comptes.", retries=30)

    # Remplacement : la clé précédente n'est jamais réaffichée.
    user.find(marker="modifier-cle-administrateur").click()
    await user.should_see("Remplacer la clé du compte administrateur Channel Manager", retries=30)
    assert not _el(user, "cle-administrateur").value

    cle_refusee = "cle-refusee-par-wubook"
    user.find(marker="cle-administrateur").type(cle_refusee)
    user.find(marker="cle-administrateur-mdp").type(_MDP_SUPER)
    user.find(marker="cle-administrateur-valider").click()
    await user.should_see("Clé du compte administrateur Channel Manager enregistrée.", retries=30)
    await user.should_not_see("Remplacer la clé du compte administrateur Channel Manager", retries=30)

    user.find(marker="tester-cle-administrateur").click()
    await user.should_see("Le Channel Manager a refusé :", retries=30)
    await user.should_not_see(cle_refusee)


def _creer_hotel_vierge(slug: str, nom: str, *, timezone: str = "Europe/Paris", devise: str = "EUR") -> int:
    with get_session_globale() as session:
        hotel = Hotel(
            slug=slug,
            nom=nom,
            actif=True,
            timezone=timezone,
            devise=devise,
            wubook_liaison=LiaisonWubook.aucune,
        )
        session.add(hotel)
        session.commit()
        hid = hotel.id
    assert hid is not None
    with contexte_hotel(hid), get_session(hid) as session:
        initialiser_donnees_hotel(session, hid)
        session.commit()
    return hid


def _demande_valide(
    *, email_prop: str = "claire@hotel-nord.fr", fuseau: str | None = "Europe/Paris"
) -> DemandeCompteWubook:
    return DemandeCompteWubook(
        etablissement=EtablissementACreer(
            nom="Hôtel du Nord",
            adresse="10 avenue Jean Jaurès",
            code_postal="75019",
            ville="Paris",
            pays="fr",
            telephone="+33 1 40 00 00 00",
            site="https://hotel-nord.fr",
            email_contact="contact@hotel-nord.fr",
            email_reservation="resa@hotel-nord.fr",
            fuseau=fuseau,
        ),
        proprietaire=ProprietaireACreer(
            prenom="Claire",
            nom="Durand",
            telephone="+33 6 01 02 03 04",
            email=email_prop,
            langue="FR",
            devise="eur",
        ),
    )


def test_migration_0022_aller_retour(migrator_engine: Engine) -> None:
    cfg = _alembic_config()
    try:
        command.downgrade(cfg, "0021")
        with migrator_engine.connect() as conn:
            colonnes = {
                row[0]
                for row in conn.execute(
                    text("SELECT column_name FROM information_schema.columns WHERE table_name = 'hotel'")
                )
            }
        assert "wubook_acode" not in colonnes
        assert "wubook_mot_de_passe_chiffre" not in colonnes

        command.upgrade(cfg, "0022")
        with migrator_engine.connect() as conn:
            colonnes = {
                row[0]
                for row in conn.execute(
                    text("SELECT column_name FROM information_schema.columns WHERE table_name = 'hotel'")
                )
            }
        assert "wubook_acode" in colonnes
        assert "wubook_mot_de_passe_chiffre" in colonnes
    finally:
        command.upgrade(cfg, "head")


def test_proposer_compte_wubook_preremplissage_et_adresses(
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    super_admin = _creer_super_admin()
    hotel_a = _creer_hotel_vierge("hotel-pre-a", "Nom Interne A", timezone="Europe/Brussels", devise="CHF")
    hotel_b = _creer_hotel_vierge("hotel-pre-b", "Hôtel B")

    with contexte_hotel(hotel_a), get_session(hotel_a) as session:
        identite = session.get(IdentiteFacturation, hotel_a)
        assert identite is not None
        identite.nom_commercial = "Grand Hôtel Commercial"
        identite.adresse_siege = "12 rue des Fleurs\nBâtiment B\n06130 Grasse"
        session.add(identite)
        session.add(
            CompteEmail(
                hotel_id=hotel_a,
                fournisseur=FournisseurEmail.smtp,
                adresse_email="bonjour@grand-hotel.fr",
            )
        )
        register_user(session, "employe@a.fr", "Employé Un", _MDP_HOTEL, hotel_id=hotel_a, est_admin=False)
        register_user(session, "admin1@a.fr", "Jean de la Tour", _MDP_HOTEL, hotel_id=hotel_a, est_admin=True)
        register_user(session, "admin2@a.fr", "Autre Admin", _MDP_HOTEL, hotel_id=hotel_a, est_admin=True)
        session.commit()

    # Données d'un autre hôtel qui ne doivent pas fuiter par RLS.
    with contexte_hotel(hotel_b), get_session(hotel_b) as session:
        identite_b = session.get(IdentiteFacturation, hotel_b)
        assert identite_b is not None
        identite_b.adresse_facturation = "5 place Bellecour, 69002 Lyon"
        session.add(identite_b)
        session.commit()

    # Droits exigés.
    monkeypatch.setattr(administration, "current_user", lambda: None)
    with pytest.raises(AccesSuperAdminRefuse):
        proposer_compte_wubook(hotel_a)

    monkeypatch.setattr(administration, "current_user", lambda: super_admin)
    prop_a = proposer_compte_wubook(hotel_a)
    assert prop_a == DemandeCompteWubook(
        etablissement=EtablissementACreer(
            nom="Grand Hôtel Commercial",
            adresse="12 rue des Fleurs, Bâtiment B",
            code_postal="06130",
            ville="Grasse",
            pays="FR",
            telephone="",
            site="",
            email_contact="bonjour@grand-hotel.fr",
            email_reservation="bonjour@grand-hotel.fr",
            fuseau="Europe/Brussels",
        ),
        proprietaire=ProprietaireACreer(
            prenom="Jean",
            nom="de la Tour",
            telephone="",
            email="admin1@a.fr",
            langue="fr",
            devise="CHF",
        ),
    )

    # Repli sur Hotel.nom, adresse_facturation avec virgule, et champs inconnus vides.
    prop_b = proposer_compte_wubook(hotel_b)
    assert prop_b.etablissement.nom == "Hôtel B"
    assert prop_b.etablissement.adresse == "5 place Bellecour"
    assert prop_b.etablissement.code_postal == "69002"
    assert prop_b.etablissement.ville == "Lyon"
    assert prop_b.etablissement.email_contact == ""
    assert prop_b.proprietaire.prenom == ""
    assert prop_b.proprietaire.nom == ""
    assert prop_b.proprietaire.email == ""

    # Adresse sans code postal à 5 chiffres : tout va dans l'adresse.
    with contexte_hotel(hotel_b), get_session(hotel_b) as session:
        identite_b = session.get(IdentiteFacturation, hotel_b)
        assert identite_b is not None
        identite_b.adresse_siege = "10 Downing Street\nLondon"
        session.add(identite_b)
        session.commit()
    prop_b2 = proposer_compte_wubook(hotel_b)
    assert prop_b2.etablissement.adresse == "10 Downing Street, London"
    assert prop_b2.etablissement.code_postal == ""
    assert prop_b2.etablissement.ville == ""


def test_validation_demande_avant_appel_wubook(
    faux_wubook: FauxWubook,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    super_admin = _creer_super_admin()
    monkeypatch.setattr(administration, "current_user", lambda: super_admin)
    enregistrer_cle_administrateur(JETON_ADMINISTRATEUR, mot_de_passe_super_admin=_MDP_SUPER)
    hid = _creer_hotel_vierge("hotel-valid", "Hôtel Valid")
    base = _demande_valide()

    cas_invalides = [
        (replace(base, etablissement=replace(base.etablissement, nom="  ")), "nom"),
        (replace(base, etablissement=replace(base.etablissement, adresse="")), "adresse"),
        (replace(base, etablissement=replace(base.etablissement, code_postal="")), "code postal"),
        (replace(base, etablissement=replace(base.etablissement, ville="")), "ville"),
        (replace(base, etablissement=replace(base.etablissement, pays="FRA")), "pays"),
        (replace(base, etablissement=replace(base.etablissement, telephone="")), "téléphone"),
        (replace(base, etablissement=replace(base.etablissement, site="")), "site"),
        (replace(base, etablissement=replace(base.etablissement, email_contact="pas-un-email")), "contact"),
        (replace(base, etablissement=replace(base.etablissement, email_reservation="pas-un-email")), "réservation"),
        (replace(base, etablissement=replace(base.etablissement, fuseau="Mars/Olympus")), "fuseau"),
        (replace(base, proprietaire=replace(base.proprietaire, prenom="")), "prénom"),
        (replace(base, proprietaire=replace(base.proprietaire, nom="")), "nom"),
        (replace(base, proprietaire=replace(base.proprietaire, telephone="")), "téléphone"),
        (replace(base, proprietaire=replace(base.proprietaire, email="invalide")), "propriétaire"),
        (replace(base, proprietaire=replace(base.proprietaire, langue="fra")), "langue"),
        (replace(base, proprietaire=replace(base.proprietaire, devise="EU")), "devise"),
    ]
    for demande, mot in cas_invalides:
        with pytest.raises(ErreurAdministration, match=mot):
            creer_compte_adherent(hid, demande, mot_de_passe_super_admin=_MDP_SUPER)
    assert faux_wubook.appels == []


def test_exiger_hotel_sans_wubook_tous_cas() -> None:
    with get_session_globale() as session:
        with pytest.raises(ErreurAdministration, match="introuvable"):
            exiger_hotel_sans_wubook(session, None)

    # Déjà un compte adhérent.
    h_adherent = _creer_hotel_vierge("h-ex-adh", "Adhérent")
    with get_session_globale() as session:
        h = session.get(Hotel, h_adherent)
        assert h is not None
        h.wubook_acode = "AC0001"
        session.add(h)
        session.commit()
        with pytest.raises(ErreurAdministration, match="Cet hôtel a déjà un compte adhérent Channel Manager."):
            exiger_hotel_sans_wubook(session, h)

    # Chaque trace de clé API bloque, même en liaison « aucune ».
    msg_cle = (
        "Cet hôtel est déjà relié au Channel Manager par une clé API : il ne peut pas passer en compte adhérent."
    )

    h_lcode = _creer_hotel_vierge("h-ex-lcode", "Lcode")
    with get_session_globale() as session:
        h = session.get(Hotel, h_lcode)
        assert h is not None
        h.wubook_lcode = "123456"
        session.add(h)
        session.commit()
        with pytest.raises(ErreurAdministration, match=msg_cle):
            exiger_hotel_sans_wubook(session, h)

    h_tok = _creer_hotel_vierge("h-ex-tok", "Token")
    with get_session_globale() as session:
        h = session.get(Hotel, h_tok)
        assert h is not None
        h.wubook_token_chiffre = "chiffre"
        session.add(h)
        session.commit()
        with pytest.raises(ErreurAdministration, match=msg_cle):
            exiger_hotel_sans_wubook(session, h)

    h_type = _creer_hotel_vierge("h-ex-type", "Type")
    with contexte_hotel(h_type), get_session(h_type) as session:
        session.add(TypeChambre(hotel_id=h_type, libelle="Double", wubook_id=1001))
        session.commit()
    with get_session_globale() as session:
        with pytest.raises(ErreurAdministration, match=msg_cle):
            exiger_hotel_sans_wubook(session, session.get(Hotel, h_type))

    h_virt = _creer_hotel_vierge("h-ex-virt", "Virt")
    with contexte_hotel(h_virt), get_session(h_virt) as session:
        tc = TypeChambre(hotel_id=h_virt, libelle="Double")
        session.add(tc)
        session.flush()
        session.add(
            ChambreVirtuelle(
                hotel_id=h_virt,
                type_chambre_id=tc.id,
                nom_raccourci="SGL",
                prix_defaut=80.0,
                prix_mini=50.0,
                wubook_id=1003,
            )
        )
        session.commit()
    with get_session_globale() as session:
        with pytest.raises(ErreurAdministration, match=msg_cle):
            exiger_hotel_sans_wubook(session, session.get(Hotel, h_virt))

    h_plan = _creer_hotel_vierge("h-ex-plan", "Plan")
    with contexte_hotel(h_plan), get_session(h_plan) as session:
        session.add(PlanTarifaire(hotel_id=h_plan, nom="Parité", type_plan=TypePlanTarifaire.journalier, wubook_id=0))
        session.commit()
    with get_session_globale() as session:
        with pytest.raises(ErreurAdministration, match=msg_cle):
            exiger_hotel_sans_wubook(session, session.get(Hotel, h_plan))

    h_rplan = _creer_hotel_vierge("h-ex-rplan", "PlanRestriction")
    with contexte_hotel(h_rplan), get_session(h_rplan) as session:
        session.add(
            PlanRestriction(
                hotel_id=h_rplan,
                nom="Restrictions standard",
                type_plan=TypePlanRestriction.journalier,
                wubook_id=0,
            )
        )
        session.commit()
    with get_session_globale() as session:
        with pytest.raises(ErreurAdministration, match=msg_cle):
            exiger_hotel_sans_wubook(session, session.get(Hotel, h_rplan))

    h_ct = _creer_hotel_vierge("h-ex-ct", "ChambreTarif")
    with contexte_hotel(h_ct), get_session(h_ct) as session:
        session.add(ChambreTarif(hotel_id=h_ct, wubook_id=1001, nom="Double"))
        session.commit()
    with get_session_globale() as session:
        with pytest.raises(ErreurAdministration, match=msg_cle):
            exiger_hotel_sans_wubook(session, session.get(Hotel, h_ct))


def test_creer_compte_adherent_nominal_doublon_pannes_concurrence_et_secrets(
    faux_wubook: FauxWubook,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    super_admin = _creer_super_admin()
    monkeypatch.setattr(administration, "current_user", lambda: super_admin)
    enregistrer_cle_administrateur(JETON_ADMINISTRATEUR, mot_de_passe_super_admin=_MDP_SUPER)

    # 1. Panne avant l'appel de création (lecture des comptes échoue) -> rien n'est créé.
    h1 = _creer_hotel_vierge("h-creer-1", "Hôtel Un")
    def refuser_lecture(methode: str) -> None:
        if methode == "corporate_fetch_accounts":
            raise Refus(-22, "Denied")

    faux_wubook.avant_appel = refuser_lecture
    with pytest.raises(ErreurAdministration, match="n'a pas le droit"):
        creer_compte_adherent(h1, _demande_valide(), mot_de_passe_super_admin=_MDP_SUPER)
    assert "corporate_new_account_and_property" not in faux_wubook.methodes_appelees()
    assert faux_wubook.comptes == {}
    faux_wubook.avant_appel = lambda _: None

    # 2. Création nominale : casse normalisée, enregistrement local, mot de passe chiffré et absent des logs/repr.
    cree = creer_compte_adherent(h1, _demande_valide(fuseau=""), mot_de_passe_super_admin=_MDP_SUPER)
    assert cree.mot_de_passe not in repr(cree)
    assert JETON_ADMINISTRATEUR not in caplog.text
    assert cree.mot_de_passe not in caplog.text
    # Vérifie normalisation pays/langue/devise et absence de timezone.
    _, lodg_envoye, woodoo_envoye, account_envoye = faux_wubook.appels[-1]
    assert woodoo_envoye == 0
    assert lodg_envoye["country"] == "FR"
    assert "timezone" not in lodg_envoye
    assert account_envoye["lang"] == "fr"
    assert account_envoye["currency"] == "EUR"

    with get_session_globale() as session:
        hotel = session.get(Hotel, h1)
        assert hotel is not None
        assert hotel.wubook_liaison == LiaisonWubook.compte_adherent
        assert hotel.wubook_lcode == str(cree.lcode)
        assert hotel.wubook_acode == cree.acode
        assert hotel.wubook_token_chiffre is None
        assert hotel.wubook_mot_de_passe_chiffre is not None
        assert cree.mot_de_passe not in hotel.wubook_mot_de_passe_chiffre

    assert lire_mot_de_passe_wubook(h1, mot_de_passe_super_admin=_MDP_SUPER) == cree.mot_de_passe
    with pytest.raises(ErreurAdministration, match="mot de passe"):
        lire_mot_de_passe_wubook(h1, mot_de_passe_super_admin="faux")

    # 3. Doublon d'e-mail (insensible à la casse) refusé puis confirmé.
    h2 = _creer_hotel_vierge("h-creer-2", "Hôtel Deux")
    demande_doublon = _demande_valide(email_prop="CLAIRE@hotel-nord.fr")
    faux_wubook.appels.clear()
    with pytest.raises(
        CompteWubookSimilaire, match="Un compte Channel Manager existe déjà avec cet e-mail"
    ) as err_doublon:
        creer_compte_adherent(h2, demande_doublon, mot_de_passe_super_admin=_MDP_SUPER)
    assert len(err_doublon.value.comptes) == 1
    assert err_doublon.value.comptes[0].code == cree.acode
    assert "corporate_new_account_and_property" not in faux_wubook.methodes_appelees()

    cree2 = creer_compte_adherent(h2, demande_doublon, confirmer_doublon=True, mot_de_passe_super_admin=_MDP_SUPER)
    assert cree2.acode != cree.acode
    assert cree2.lcode != cree.lcode

    # 4. Panne après création (ReponseIncertaine) -> CreationIncertaine sans mot de passe.
    h3 = _creer_hotel_vierge("h-creer-3", "Hôtel Trois")
    original_creer_client = wired.ClientWiredAdministrateur.creer_compte

    def creer_avec_panne_reponse(self, etab, prop):
        # Simule : WuBook a bien créé, mais la réponse est perdue.
        original_creer_client(self, etab, prop)
        raise ReponseIncertaine("Le Channel Manager n'a pas répondu.")

    monkeypatch.setattr(wired.ClientWiredAdministrateur, "creer_compte", creer_avec_panne_reponse)
    with pytest.raises(CreationIncertaine, match="Le Channel Manager n'a pas confirmé la création") as err_incertaine:
        creer_compte_adherent(h3, _demande_valide(email_prop="nouveau3@hotel.fr"), mot_de_passe_super_admin=_MDP_SUPER)
    assert "SecretWuBook!" not in str(err_incertaine.value)
    assert JETON_ADMINISTRATEUR not in str(err_incertaine.value)
    with get_session_globale() as session:
        assert session.get(Hotel, h3).wubook_acode is None
    monkeypatch.setattr(wired.ClientWiredAdministrateur, "creer_compte", original_creer_client)

    # 5. Réponse sans mot de passe -> CreationIncertaine.
    original_api = faux_wubook._api_corporate_new_account_and_property
    faux_wubook._api_corporate_new_account_and_property = lambda *_: {"lcode": 777001, "acode": "AC_NO_PWD"}
    with pytest.raises(CreationIncertaine, match="Le Channel Manager n'a pas confirmé la création"):
        creer_compte_adherent(h3, _demande_valide(email_prop="nouveau3b@hotel.fr"), mot_de_passe_super_admin=_MDP_SUPER)
    faux_wubook._api_corporate_new_account_and_property = original_api

    # 6. Deux créations simultanées : une seule part chez WuBook.
    h4 = _creer_hotel_vierge("h-creer-4", "Hôtel Quatre")
    h5 = _creer_hotel_vierge("h-creer-5", "Hôtel Cinq")
    faux_wubook.appels.clear()
    en_cours = threading.Event()
    liberer = threading.Event()

    def bloquer_premiere(methode: str) -> None:
        if methode == "corporate_new_account_and_property":
            en_cours.set()
            liberer.wait(timeout=5)

    faux_wubook.avant_appel = bloquer_premiere
    erreurs_t1: list[BaseException] = []

    def thread_creation() -> None:
        try:
            creer_compte_adherent(
                h4, _demande_valide(email_prop="concurrence1@hotel.fr"), mot_de_passe_super_admin=_MDP_SUPER
            )
        except BaseException as exc:
            erreurs_t1.append(exc)

    fil = threading.Thread(target=thread_creation)
    fil.start()
    assert en_cours.wait(timeout=5)
    with pytest.raises(ErreurAdministration, match="Une création ou une liaison de compte est déjà en cours."):
        creer_compte_adherent(
            h5, _demande_valide(email_prop="concurrence2@hotel.fr"), mot_de_passe_super_admin=_MDP_SUPER
        )
    liberer.set()
    fil.join(timeout=5)
    faux_wubook.avant_appel = lambda _: None
    assert erreurs_t1 == []
    assert faux_wubook.methodes_appelees().count("corporate_new_account_and_property") == 1

    # 7. Échec d'enregistrement local après création WuBook -> CreationIncertaine avec acode et lcode.
    h6 = _creer_hotel_vierge("h-creer-6", "Hôtel Six")
    monkeypatch.setattr(comptes_wubook, "chiffrer_secret", lambda _: (_ for _ in ()).throw(RuntimeError("panne-cle")))
    with pytest.raises(CreationIncertaine, match=r"est créé, mais n'a pas pu être enregistré ici") as err_local:
        creer_compte_adherent(h6, _demande_valide(email_prop="localfail@hotel.fr"), mot_de_passe_super_admin=_MDP_SUPER)
    assert "SecretWuBook!" not in str(err_local.value)
    assert "établissement" in str(err_local.value)


def test_comptes_disponibles_et_relier_compte_adherent(
    faux_wubook: FauxWubook,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    super_admin = _creer_super_admin()
    monkeypatch.setattr(administration, "current_user", lambda: super_admin)
    enregistrer_cle_administrateur(JETON_ADMINISTRATEUR, mot_de_passe_super_admin=_MDP_SUPER)

    h_deja_aucune = _creer_hotel_vierge("h-rel-aucune", "Hôtel Sans Liaison")
    with get_session_globale() as session:
        h = session.get(Hotel, h_deja_aucune)
        assert h is not None
        h.wubook_lcode = "800001"
        session.add(h)
        session.commit()

    h_cible = _creer_hotel_vierge("h-rel-cible", "Hôtel À Relier")
    h_autre = _creer_hotel_vierge("h-rel-autre", "Hôtel Autre")

    faux_wubook.comptes = {
        "AC10": {
            "email": "alpha@hotel.fr",
            "properties": [
                {"lcode": 800001, "name": "Déjà pris"},
                {"lcode": 800002, "name": "Libre Deux"},
            ],
        },
        "AC20": {
            "email": "beta@hotel.fr",
            "properties": [{"lcode": 800003, "name": ""}],
        },
    }

    dispo = comptes_adherents_disponibles()
    assert dispo == ComptesDisponibles(
        etablissements=(
            EtablissementDisponible(
                acode="AC10", email="alpha@hotel.fr", lcode=800001, nom="Déjà pris", hotel_relie="Hôtel Sans Liaison"
            ),
            EtablissementDisponible(
                acode="AC10", email="alpha@hotel.fr", lcode=800002, nom="Libre Deux", hotel_relie=None
            ),
            EtablissementDisponible(acode="AC20", email="beta@hotel.fr", lcode=800003, nom="", hotel_relie=None),
        )
    )
    assert [e.lcode for e in dispo.libres] == [800002, 800003]
    assert [e.lcode for e in dispo.deja_relies] == [800001]

    # Établissement d'un autre compte refusé.
    with pytest.raises(ErreurAdministration, match="n'appartient pas au compte Channel Manager"):
        relier_compte_adherent(h_cible, "AC10", 800003, mot_de_passe_super_admin=_MDP_SUPER)

    # Établissement déjà relié à un hôtel local (même en liaison « aucune ») refusé.
    with pytest.raises(ErreurAdministration, match="déjà relié"):
        relier_compte_adherent(h_cible, "AC10", 800001, mot_de_passe_super_admin=_MDP_SUPER)

    # Liaison nominale : pas de mot de passe stocké.
    relier_compte_adherent(h_cible, "AC10", 800002, mot_de_passe_super_admin=_MDP_SUPER)
    with get_session_globale() as session:
        hotel = session.get(Hotel, h_cible)
        assert hotel is not None
        assert hotel.wubook_liaison == LiaisonWubook.compte_adherent
        assert hotel.wubook_acode == "AC10"
        assert hotel.wubook_lcode == "800002"
        assert hotel.wubook_mot_de_passe_chiffre is None
        assert hotel.wubook_token_chiffre is None
    assert lire_mot_de_passe_wubook(h_cible, mot_de_passe_super_admin=_MDP_SUPER) is None

    # Impossible de relier le même établissement à un second hôtel.
    with pytest.raises(ErreurAdministration, match="déjà relié"):
        relier_compte_adherent(h_autre, "AC10", 800002, mot_de_passe_super_admin=_MDP_SUPER)
