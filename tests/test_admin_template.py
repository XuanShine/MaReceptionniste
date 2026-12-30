from __future__ import annotations

from datetime import date, timedelta

import pytest
from nicegui.testing import User as NiceguiUser
from sqlmodel import select

from ma_receptionniste import administration, db
from ma_receptionniste.administration import (
    AccesSuperAdminRefuse,
    creer_hotel_avec_admin,
    definir_hotel_actif,
    definir_hotel_template,
    initialiser_hotel_template,
    lister_hotels_admin,
    lister_membres_hotel_admin,
    ouvrir_hotel_template_super_admin,
)
from ma_receptionniste.auth import (
    CHEMIN_ADMIN_HOTELS,
    authenticate,
    hotels_actifs_utilisateur,
    logout_user,
    register_user,
)
from ma_receptionniste.categories_comptables import creer_categorie_comptable
from ma_receptionniste.models import (
    CategorieComptable,
    Chambre,
    ChambreVirtuelle,
    Client,
    CompteurFacture,
    ConsommationDate,
    Etiquette,
    Evenement,
    Hotel,
    IdentiteFacturation,
    NatureHebergement,
    OccupationChambre,
    Produit,
    Reservation,
    Sejour,
    SejourTaxeSejour,
    SejourTaxeSejourDate,
    TaxeSejour,
    TypeChambre,
    User,
    UtilisateurHotel,
)
from ma_receptionniste.saisie import creer_produit
from ma_receptionniste.tenant import contexte_hotel

_MDP_SUPER = "SuperAdminPass2026!"
_MDP_HOTEL = "HotelAdminPass2026!"


def _deconnecter_ui(user: NiceguiUser) -> None:
    with user.client:
        releve = user.client.storage.get("releve")
        if releve is not None:
            releve.deconnecter()
        else:
            logout_user()


def _creer_super_admin(email: str = "superadmin@hotelbonjour.fr", nom: str = "Super Admin") -> User:
    with db.get_session_globale() as session:
        user = register_user(
            session,
            email,
            nom,
            _MDP_SUPER,
            est_super_admin=True,
            rattacher_hotel=False,
        )
        session.commit()
        session.refresh(user)
        session.expunge(user)
        return user


def test_controle_acces_super_admin_backend(hotel_defaut_id: int, monkeypatch: pytest.MonkeyPatch) -> None:
    with db.get_session(hotel_defaut_id) as session:
        admin_hotel = register_user(
            session,
            "hotelier@hotel-panorama.fr",
            "Hôtelier Panorama",
            _MDP_HOTEL,
            hotel_id=hotel_defaut_id,
            est_admin=True,
        )
        employe = register_user(
            session,
            "employe@hotel-panorama.fr",
            "Employé Panorama",
            _MDP_HOTEL,
            hotel_id=hotel_defaut_id,
            est_admin=False,
        )
        session.commit()
        session.refresh(admin_hotel)
        session.refresh(employe)
        session.expunge(admin_hotel)
        session.expunge(employe)

    for utilisateur in (None, employe, admin_hotel):
        monkeypatch.setattr(administration, "current_user", lambda u=utilisateur: u)
        with pytest.raises(AccesSuperAdminRefuse):
            lister_hotels_admin()
        with pytest.raises(AccesSuperAdminRefuse):
            creer_hotel_avec_admin(
                nom="Non Autorisé",
                slug="non-autorise",
                admin_email="a@example.com",
                admin_nom="A",
                admin_mot_de_passe=_MDP_HOTEL,
            )
        with pytest.raises(AccesSuperAdminRefuse):
            definir_hotel_actif(hotel_defaut_id, False, mot_de_passe_super_admin=_MDP_HOTEL)
        with pytest.raises(AccesSuperAdminRefuse):
            definir_hotel_template(hotel_defaut_id, True, mot_de_passe_super_admin=_MDP_HOTEL)
        with pytest.raises(AccesSuperAdminRefuse):
            ouvrir_hotel_template_super_admin(hotel_defaut_id, selectionner_session=False)


def test_initialiser_hotel_template_et_clonage_isole(hotel_defaut_id: int, monkeypatch: pytest.MonkeyPatch) -> None:
    super_admin = _creer_super_admin()
    monkeypatch.setattr(administration, "current_user", lambda: super_admin)

    # Idempotence de l'initialisation du template.
    template_1 = initialiser_hotel_template(super_admin.id)
    template_2 = initialiser_hotel_template(super_admin.id)
    assert template_1.id == template_2.id
    assert template_1.est_template is True
    assert template_1.date_reference_template is not None

    with db.get_session(template_1.id) as session_tpl:
        nb_types = len(session_tpl.exec(select(TypeChambre)).all())
        nb_chambres = len(session_tpl.exec(select(Chambre)).all())
        nb_occ = len(session_tpl.exec(select(OccupationChambre)).all())
        nb_produits = len(session_tpl.exec(select(Produit)).all())
        nb_taxes = len(session_tpl.exec(select(TaxeSejour)).all())
        nb_etiquettes = len(session_tpl.exec(select(Etiquette)).all())
        nb_evenements = len(session_tpl.exec(select(Evenement)).all())
        nb_clients = len(session_tpl.exec(select(Client)).all())
        resas_tpl = session_tpl.exec(select(Reservation)).all()
        sejours_tpl = session_tpl.exec(select(Sejour)).all()
        sejour_taxes_tpl = session_tpl.exec(select(SejourTaxeSejour)).all()
        sejour_taxe_dates_tpl = session_tpl.exec(select(SejourTaxeSejourDate)).all()
        evts_tpl = session_tpl.exec(select(Evenement)).all()
        conso_dates_tpl = session_tpl.exec(select(ConsommationDate)).all()

        assert nb_types > 0
        assert nb_chambres > 0
        assert nb_occ > 0
        assert nb_produits > 0
        assert nb_taxes > 0
        assert nb_etiquettes > 0
        assert nb_evenements > 0
        assert nb_clients > 0
        assert len(resas_tpl) > 0
        assert len(sejours_tpl) > 0
        assert len(sejour_taxes_tpl) > 0
        assert len(sejour_taxe_dates_tpl) > 0

        min_debut_tpl = min(s.date_debut for s in sejours_tpl)
        min_evt_tpl = min(e.date_debut for e in evts_tpl)
        min_taxe_date_tpl = min(d.date for d in sejour_taxe_dates_tpl)
        min_conso_tpl = min(c.date for c in conso_dates_tpl) if conso_dates_tpl else None

        # Simuler un template configuré il y a 10 jours + identifiants WuBook à ne pas copier.
        type_tpl = session_tpl.exec(select(TypeChambre)).first()
        assert type_tpl is not None
        type_tpl.wubook_id = 998877
        type_tpl.capacite = 4
        type_tpl.prix_maxi = 320.0
        type_tpl.nature = NatureHebergement.appartement
        type_tpl.a_supprimer = True
        type_tpl.etat_reference = {"nom": type_tpl.libelle}
        type_tpl_libelle = type_tpl.libelle
        session_tpl.add(
            ChambreVirtuelle(
                hotel_id=template_1.id,
                wubook_id=887766,
                type_chambre_id=type_tpl.id,
                nom="Usage famille",
                nom_raccourci="VF1",
                description="Déclinaison famille",
                prix_defaut=140.0,
                prix_mini=90.0,
                prix_maxi=260.0,
                capacite=3,
                enfants=1,
                baisse_disponibilite=2,
                channel_manager_uniquement=True,
                a_supprimer=True,
                etat_reference={"nom": "Usage famille"},
            )
        )
        prod_tpl = session_tpl.exec(select(Produit)).first()
        assert prod_tpl is not None
        prod_tpl.wubook_addon_id = 554433
        taxe_tpl = session_tpl.exec(select(TaxeSejour)).first()
        assert taxe_tpl is not None
        taxe_tpl.wubook_addon_id = 665544
        resas_tpl[0].rcode = 445566
        session_tpl.commit()

    decalage = 10
    with db.get_session_globale() as session_g:
        tpl_db = session_g.get(Hotel, template_1.id)
        assert tpl_db is not None
        tpl_db.date_reference_template = date.today() - timedelta(days=decalage)
        tpl_db.wubook_lcode = "777888"
        tpl_db.wubook_token_chiffre = "chiffre-secret-modele"
        employes_tpl = session_g.exec(
            select(UtilisateurHotel).where(UtilisateurHotel.hotel_id == template_1.id)
        ).all()
        assert len(employes_tpl) > 0
        session_g.commit()

    # 1. Hôtel vierge sans template : catalogue de base seul, pas les chambres/réservations du modèle.
    vierge = creer_hotel_avec_admin(
        nom="Hôtel Vierge",
        slug="hotel-vierge",
        admin_email="patron@hotel-vierge.fr",
        admin_nom="Patron Vierge",
        admin_mot_de_passe=_MDP_HOTEL,
        template_hotel_id=None,
        mot_de_passe_super_admin=_MDP_SUPER,
    )
    assert vierge.employes_crees == ()
    with db.get_session(vierge.hotel.id) as session_v:
        assert session_v.exec(select(Chambre)).all() == []
        assert session_v.exec(select(Reservation)).all() == []
        assert session_v.get(CompteurFacture, vierge.hotel.id).dernier_numero == 0

    with contexte_hotel(template_1.id):
        creer_produit(
            "Produit classé",
            500,
            taux_tva_pour_mille=200,
            categorie_comptable_id=creer_categorie_comptable("Bar", 200),
        )
    nb_produits += 1

    # 2. Hôtel cloné depuis le template : catalogue + réservations décalées de +10 jours + employés propres.
    clone = creer_hotel_avec_admin(
        nom="Hôtel Clone",
        slug="hotel-clone",
        admin_email="patron@hotel-clone.fr",
        admin_nom="Patron Clone",
        admin_mot_de_passe=_MDP_HOTEL,
        template_hotel_id=template_1.id,
        copier_catalogue=True,
        copier_reservations=True,
        copier_utilisateurs=True,
        mot_de_passe_employes="EmployeClone2026!",
        mot_de_passe_super_admin=_MDP_SUPER,
    )
    assert clone.hotel.wubook_lcode is None
    assert clone.hotel.wubook_token_chiffre is None
    assert len(clone.employes_crees) > 0

    with db.get_session_globale() as session_g:
        adhesion_admin = session_g.get(UtilisateurHotel, (clone.admin.id, clone.hotel.id))
        assert adhesion_admin is not None and adhesion_admin.est_admin is True
        for emp in clone.employes_crees:
            assert "hotel-clone" in emp.email
            user_emp = authenticate(session_g, emp.email, "EmployeClone2026!")
            assert user_emp is not None and user_emp.id is not None
            assert [h.id for h in hotels_actifs_utilisateur(user_emp.id)] == [clone.hotel.id]

    with db.get_session(clone.hotel.id) as session_c:
        assert len(session_c.exec(select(Chambre)).all()) == nb_chambres
        assert len(session_c.exec(select(Produit)).all()) == nb_produits
        categorie_clone = session_c.exec(select(CategorieComptable)).one()
        produit_classe = session_c.exec(select(Produit).where(Produit.nom == "Produit classé")).one()
        assert (categorie_clone.nom, categorie_clone.hotel_id) == ("Bar", clone.hotel.id)
        assert produit_classe.categorie_comptable_id == categorie_clone.id
        assert len(session_c.exec(select(TaxeSejour)).all()) == nb_taxes
        assert len(session_c.exec(select(Reservation)).all()) == len(resas_tpl)
        assert len(session_c.exec(select(SejourTaxeSejour)).all()) == len(sejour_taxes_tpl)

        # Champs fiscaux, WuBook et compteur réinitialisés / nettoyés.
        identite_clone = session_c.exec(select(IdentiteFacturation)).one()
        assert identite_clone.nom_commercial == "Hôtel Clone"
        assert identite_clone.siren is None
        assert identite_clone.siret is None
        assert identite_clone.immatriculation is None
        assert identite_clone.numero_tva is None
        assert session_c.get(CompteurFacture, clone.hotel.id).dernier_numero == 0
        assert all(tc.wubook_id is None for tc in session_c.exec(select(TypeChambre)).all())
        type_clone = session_c.exec(select(TypeChambre).where(TypeChambre.libelle == type_tpl_libelle)).one()
        assert (type_clone.capacite, type_clone.prix_maxi, type_clone.nature) == (
            4,
            320.0,
            NatureHebergement.appartement,
        )
        assert type_clone.a_supprimer is False
        assert type_clone.etat_reference is None

        virt_clone = session_c.exec(select(ChambreVirtuelle).where(ChambreVirtuelle.nom_raccourci == "VF1")).one()
        assert (
            virt_clone.nom,
            virt_clone.capacite,
            virt_clone.enfants,
            virt_clone.baisse_disponibilite,
            virt_clone.prix_maxi,
            virt_clone.channel_manager_uniquement,
        ) == ("Usage famille", 3, 1, 2, 260.0, True)
        assert virt_clone.wubook_id is None
        assert virt_clone.a_supprimer is False
        assert virt_clone.etat_reference is None
        assert all(p.wubook_addon_id is None for p in session_c.exec(select(Produit)).all())
        assert all(t.wubook_addon_id is None for t in session_c.exec(select(TaxeSejour)).all())
        assert all(st.facture_id is None for st in session_c.exec(select(SejourTaxeSejour)).all())
        assert all(r.rcode is None for r in session_c.exec(select(Reservation)).all())

        # Décalage de dates de +10 jours par rapport au template.
        sejours_clone = session_c.exec(select(Sejour)).all()
        evts_clone = session_c.exec(select(Evenement)).all()
        sejour_taxe_dates_clone = session_c.exec(select(SejourTaxeSejourDate)).all()
        conso_dates_clone = session_c.exec(select(ConsommationDate)).all()
        assert min(s.date_debut for s in sejours_clone) == min_debut_tpl + timedelta(days=decalage)
        assert min(e.date_debut for e in evts_clone) == min_evt_tpl + timedelta(days=decalage)
        assert min(d.date for d in sejour_taxe_dates_clone) == min_taxe_date_tpl + timedelta(days=decalage)
        if min_conso_tpl is not None:
            assert min(c.date for c in conso_dates_clone) == min_conso_tpl + timedelta(days=decalage)

    # Indépendance post-clonage : modifier le template n'altère pas le clone existant.
    with db.get_session(template_1.id) as session_tpl:
        chambre_tpl = session_tpl.exec(select(Chambre)).first()
        assert chambre_tpl is not None
        ancien_nom = chambre_tpl.nom
        chambre_tpl.nom = "MODIFIEE-TEMPLATE"
        session_tpl.add(Produit(nom="Produit Post-Clonage", prix_unitaire_centimes=900))
        session_tpl.commit()

    with db.get_session(clone.hotel.id) as session_c:
        noms_chambres_clone = {c.nom for c in session_c.exec(select(Chambre)).all()}
        noms_produits_clone = {p.nom for p in session_c.exec(select(Produit)).all()}
        assert "MODIFIEE-TEMPLATE" not in noms_chambres_clone
        assert ancien_nom in noms_chambres_clone
        assert "Produit Post-Clonage" not in noms_produits_clone


async def test_admin_hotels_ui_et_gestion_employes_hotelier(
    user: NiceguiUser,
    hotel_defaut_id: int,
) -> None:
    _creer_super_admin()
    with db.get_session(hotel_defaut_id) as session_p:
        register_user(
            session_p,
            "admin.panorama@hotel-panorama.fr",
            "Admin Panorama",
            _MDP_HOTEL,
            hotel_id=hotel_defaut_id,
            est_admin=True,
        )
        session_p.commit()

    # Un non-super-admin reçoit 403 sur /admin/hotels.
    await user.open("/login")
    user.find("Email").type("admin.panorama@hotel-panorama.fr")
    user.find("Mot de passe").type(_MDP_HOTEL)
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)
    reponse_interdite = await user.http_client.get(CHEMIN_ADMIN_HOTELS)
    assert reponse_interdite.status_code == 403

    _deconnecter_ui(user)

    # Le super-admin se connecte -> redirigé vers /admin/hotels.
    await user.open("/login")
    user.find("Email").type("superadmin@hotelbonjour.fr")
    user.find("Mot de passe").type(_MDP_SUPER)
    user.find("Se connecter").click()
    await user.should_see("Administration de la plateforme", retries=30)

    # Initialiser le modèle depuis l'UI.
    user.find(marker="btn-init-template").click()
    await user.should_see("Hôtel Modèle", retries=30)

    # Ouvrir la fenêtre de création, créer un hôtel cloné depuis le modèle.
    user.find(marker="btn-creer-hotel").click()
    await user.should_see("Créer un établissement isolé", retries=30)
    user.find(marker="admin-nom-hotel").type("Hôtel Bonjour Grasse")
    user.find(marker="admin-hotelier-nom").type("Claire Bonjour")
    user.find(marker="admin-hotelier-email").type("claire@hotelbonjour.fr")
    user.find(marker="admin-hotelier-mdp").type(_MDP_HOTEL)
    user.find(marker="admin-confirm-mdp").type(_MDP_SUPER)
    user.find(marker="admin-valider-creation").click()

    await user.should_see("Établissement prêt : Hôtel Bonjour Grasse", retries=30)
    user.find("Fermer").click()
    await user.should_see(marker="hotel-admin-hotel-bonjour-grasse", retries=30)

    # Basculer le statut template et actif sur le nouvel hôtel depuis l'UI.
    user.find(marker="toggle-template-hotel-bonjour-grasse").click()
    await user.should_see("Définir comme modèle Hôtel Bonjour Grasse", retries=20)
    user.find("Votre mot de passe super-admin").type(_MDP_SUPER)
    user.find("Confirmer").click()
    await user.should_see(marker="ouvrir-modele-hotel-bonjour-grasse", retries=20)

    user.find(marker="toggle-actif-hotel-bonjour-grasse").click()
    await user.should_see("Désactiver Hôtel Bonjour Grasse", retries=20)
    user.find("Votre mot de passe super-admin").type(_MDP_SUPER)
    user.find("Confirmer").click()
    await user.should_see(marker="toggle-actif-hotel-bonjour-grasse", content="Réactiver", retries=20)

    # Réactiver pour que Claire puisse se connecter ensuite.
    user.find(marker="toggle-actif-hotel-bonjour-grasse").click()
    await user.should_see("Réactiver Hôtel Bonjour Grasse", retries=20)
    user.find("Votre mot de passe super-admin").type(_MDP_SUPER)
    user.find("Confirmer").click()
    await user.should_see(marker="ouvrir-modele-hotel-bonjour-grasse", retries=20)

    # Ouvrir le modèle directement depuis la console super-admin.
    user.find(marker="ouvrir-modele-template").click()
    await user.should_see("Aujourd'hui", retries=30)
    await user.should_see("Hôtel Modèle")

    # Connexion en tant qu'hôtelière Claire -> crée son propre employé dans /parametres/utilisateurs.
    _deconnecter_ui(user)
    await user.open("/login")
    user.find("Email").type("claire@hotelbonjour.fr")
    user.find("Mot de passe").type(_MDP_HOTEL)
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)
    await user.should_see("Hôtel Bonjour Grasse")

    await user.open("/parametres/utilisateurs")
    await user.should_see("Claire Bonjour", retries=30)
    user.find("Créer un compte").click()
    await user.should_see("Mot de passe du nouveau compte", retries=20)
    user.find("Nom").type("Lucas Réception")
    user.find("Email").type("lucas@hotelbonjour.fr")
    user.find("Mot de passe du nouveau compte").type("LucasSecret2026!")
    user.find("Confirmer le mot de passe du nouveau compte").type("LucasSecret2026!")
    user.find("Code PIN (facultatif)").type("4321")
    user.find("Votre mot de passe complet").type(_MDP_HOTEL)
    user.find(marker="confirmer-operation-compte").click()
    await user.should_see("Compte créé.", retries=30)
    await user.should_see("Lucas Réception", retries=30)

    # Vérifier que Lucas est rattaché uniquement à Hôtel Bonjour Grasse, invisible depuis Hôtel Panorama.
    with db.get_session_globale() as session_g:
        bonjour = session_g.exec(select(Hotel).where(Hotel.slug == "hotel-bonjour-grasse")).one()
        lucas = session_g.exec(select(User).where(User.email == "lucas@hotelbonjour.fr")).one()
        assert bonjour.id is not None and lucas.id is not None
        assert [h.id for h in hotels_actifs_utilisateur(lucas.id)] == [bonjour.id]

    membres_panorama = lister_membres_hotel_admin(hotel_defaut_id, verifier_droits=False)
    membres_bonjour = lister_membres_hotel_admin(bonjour.id, verifier_droits=False)
    assert all(m.email != "lucas@hotelbonjour.fr" for m in membres_panorama)
    assert any(m.email == "lucas@hotelbonjour.fr" for m in membres_bonjour)
