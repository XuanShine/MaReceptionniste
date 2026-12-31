"""Tests d'interface de la page /abonnement, des routes PDF, du menu et du dialogue super-admin."""

from __future__ import annotations

import asyncio
import html
from datetime import UTC, date, datetime, timedelta

import pytest
from faux_stancer import FauxStancer
from nicegui import ui
from nicegui.testing import User
from sqlmodel import select

from ma_receptionniste import (
    abonnement_pdf,
    abonnements,
    abonnements_emails,
    administration,
    compte_stancer,
    stancer,
)
from ma_receptionniste.abonnements import (
    PRIX_CHAMBRE_HT_CENTIMES,
    PRIX_INSTALLATION_HT_CENTIMES,
    TAUX_TVA_POUR_MILLE,
    _calculer_montants,
    _mois_suivant,
    traiter_echeance,
    traiter_remboursement_installation,
    verifier_souscription,
)
from ma_receptionniste.administration import creer_hotel_avec_admin, initialiser_hotel_template
from ma_receptionniste.auth import register_user
from ma_receptionniste.compte_stancer import VERSION_CGV, Vendeur, enregistrer_cle_stancer, enregistrer_vendeur
from ma_receptionniste.db import get_session, get_session_globale
from ma_receptionniste.facturation import PdfIndisponible, format_euros
from ma_receptionniste.models import (
    Abonnement,
    ActivationChannelManager,
    Chambre,
    Hotel,
    LiaisonWubook,
    ModeEnvironnementPaiement,
    PaiementAbonnement,
    StatutAbonnement,
    StatutPaiementAbonnement,
    TypePaiementAbonnement,
)
from ma_receptionniste.models import (
    User as ModeleUser,
)
from ma_receptionniste.tenant import contexte_hotel

CHEMIN_ABONNEMENT = "/abonnement"
CHEMIN_RESERVATIONS_INTERNET = "/reservations-internet"
_MDP_SUPER = "SuperAdminAboUi2026!"
_MDP_HOTEL = "HotelAdminAboUi2026!"
_CLE_TEST = "stest_11111111111111111111111111"


def _el(user: User, marque: str):
    [trouve] = user.find(marker=marque).elements
    return trouve


def _vendeur_complet() -> Vendeur:
    return Vendeur(
        denomination="Ma Réceptionniste",
        forme_juridique="SAS",
        capital="10 000 €",
        adresse="10 rue de la Paix\n75001 Paris",
        siren="987 654 321",
        immatriculation="RCS Paris B 987 654 321",
        numero_tva="FR99987654321",
        email="facturation@mareceptionniste.fr",
        telephone="01 23 45 67 89",
    )


def _creer_super_admin(email: str = "super@abo-ui.fr") -> ModeleUser:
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


def _creer_hotel_libre(
    nom: str = "Hôtel des Pins",
    slug: str = "hotel-des-pins",
    admin_email: str = "admin@hotel-des-pins.fr",
    *,
    nb_chambres: int = 10,
    liaison: LiaisonWubook = LiaisonWubook.aucune,
    est_template: bool = False,
) -> tuple[int, ModeleUser]:
    creation = creer_hotel_avec_admin(
        nom=nom,
        slug=slug,
        admin_email=admin_email,
        admin_nom="Jean Dupont",
        admin_mot_de_passe=_MDP_HOTEL,
        verifier_droits=False,
    )
    hid = creation.hotel.id
    assert hid is not None
    with get_session_globale() as session:
        hotel = session.get(Hotel, hid)
        assert hotel is not None
        hotel.wubook_liaison = liaison
        hotel.est_template = est_template
        session.add(hotel)
        session.commit()

    with contexte_hotel(hid), get_session(hid) as session:
        for idx in range(1, nb_chambres + 1):
            session.add(Chambre(nom=f"{100 + idx}", position=idx, non_vendable=False))
        session.commit()
    return hid, creation.admin


def _creer_employe(hotel_id: int, email: str = "employe@hotel-des-pins.fr") -> ModeleUser:
    with get_session(hotel_id) as session:
        employe = register_user(
            session,
            email,
            "Marie Employée",
            _MDP_HOTEL,
            hotel_id=hotel_id,
            est_admin=False,
        )
        session.commit()
        session.refresh(employe)
        session.expunge(employe)
        return employe


@pytest.fixture
def faux_stancer(monkeypatch: pytest.MonkeyPatch) -> FauxStancer:
    serveur = FauxStancer()
    serveur.enregistrer_cle(_CLE_TEST, mode="test", compte="acct_test_ui")
    monkeypatch.setattr(
        compte_stancer,
        "ClientStancer",
        lambda cle: stancer.ClientStancer(cle, transport=serveur.transport()),
    )
    monkeypatch.setattr(abonnements_emails, "envoyer_email", lambda *args, **kwargs: True)
    return serveur


def _configurer_plateforme(monkeypatch: pytest.MonkeyPatch, *, super_admin: ModeleUser | None = None) -> ModeleUser:
    sa_user = super_admin or _creer_super_admin()
    monkeypatch.setattr(administration, "current_user", lambda: sa_user)
    enregistrer_cle_stancer(_CLE_TEST, mot_de_passe_super_admin=_MDP_SUPER)
    enregistrer_vendeur(_vendeur_complet(), mot_de_passe_super_admin=_MDP_SUPER)
    return sa_user


async def _connecter(user: User, email: str, mot_de_passe: str, *, attente: str = "Aujourd'hui") -> None:
    user.http_client.cookies.clear()
    await user.open("/login")
    user.find("Email").type(email)
    user.find("Mot de passe").type(mot_de_passe)
    user.find("Se connecter").click()
    await user.should_see(attente, retries=30)


def _remplir_formulaire_complet(user: User) -> None:
    valeurs = {
        "abo-raison-sociale": "SAS Hôtel des Pins",
        "abo-siren": "123 456 789",
        "abo-numero-tva": "FR12123456789",
        "abo-etab-nom": "Hôtel des Pins",
        "abo-etab-adresse": "12 rue des Lilas",
        "abo-etab-cp": "06130",
        "abo-etab-ville": "Grasse",
        "abo-etab-telephone": "+33493000000",
        "abo-etab-site": "https://hotel-des-pins.fr",
        "abo-etab-email": "contact@hotel-des-pins.fr",
        "abo-resp-prenom": "Jean",
        "abo-resp-nom": "Dupont",
        "abo-resp-telephone": "+33600000000",
        "abo-resp-email": "jean.dupont@hotel-des-pins.fr",
    }
    for marque, valeur in valeurs.items():
        _el(user, marque).set_value(valeur)


def _dernier_paiement(hotel_id: int) -> PaiementAbonnement:
    with contexte_hotel(hotel_id), get_session(hotel_id) as session:
        p = session.exec(select(PaiementAbonnement).order_by(PaiementAbonnement.id.desc())).first()
        assert p is not None
        session.expunge(p)
        return p


# --- 1. Menu et accès ---


async def test_menu_abonnement_visibilite_et_acces_refuses(
    user: User,
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A) Admin sur hôtel liaison aucune -> menu visible
    hid_libre, _ = _creer_hotel_libre(
        nom="Hôtel Libre",
        slug="hotel-libre",
        admin_email="admin@libre.fr",
        liaison=LiaisonWubook.aucune,
    )
    _creer_employe(hid_libre, "emp@libre.fr")

    await _connecter(user, "admin@libre.fr", _MDP_HOTEL)
    await user.should_see("Abonnement", retries=20)

    # B) Employé sur hôtel liaison aucune -> menu caché et /abonnement refusé (403)
    await _connecter(user, "emp@libre.fr", _MDP_HOTEL)
    await user.should_not_see("Abonnement")
    rep_emp = await user.http_client.get(CHEMIN_ABONNEMENT)
    assert rep_emp.status_code == 403
    assert "Accès réservé aux administrateurs de l'hôtel." in html.unescape(rep_emp.text)

    # C) Admin sur hôtel relié par clé API sans abonnement -> menu caché et /abonnement refusé (403)
    with get_session(hotel_defaut_id) as session:
        register_user(
            session, "admin@cle-api.fr", "Admin API", _MDP_HOTEL, hotel_id=hotel_defaut_id, est_admin=True
        )
        session.commit()
    await _connecter(user, "admin@cle-api.fr", _MDP_HOTEL)
    await user.should_not_see("Abonnement")
    rep_api = await user.http_client.get(CHEMIN_ABONNEMENT)
    assert rep_api.status_code == 403
    assert "Cet hôtel n'a pas besoin d'abonnement." in html.unescape(rep_api.text)

    # D) Hôtel modèle -> menu caché et /abonnement refusé (403)
    sa_user = _creer_super_admin("super@menu-modele.fr")
    monkeypatch.setattr(administration, "current_user", lambda: sa_user)
    modele = initialiser_hotel_template(sa_user.id)
    assert modele.id is not None
    with get_session(modele.id) as session:
        register_user(session, "admin@modele.fr", "Admin Modèle", _MDP_HOTEL, hotel_id=modele.id, est_admin=True)
        session.commit()
    await _connecter(user, "admin@modele.fr", _MDP_HOTEL)
    await user.should_not_see("Abonnement")
    rep_modele = await user.http_client.get(CHEMIN_ABONNEMENT)
    assert rep_modele.status_code == 403
    assert "Cet hôtel n'a pas besoin d'abonnement." in html.unescape(rep_modele.text)

    # E) Hôtel relié (compte adhérent ou clé API) AVEC un abonnement -> menu visible et /abonnement accessible
    hid_relie, _ = _creer_hotel_libre(
        nom="Hôtel Relié Abonné",
        slug="hotel-relie-abonne",
        admin_email="admin@relie-abo.fr",
        liaison=LiaisonWubook.compte_adherent,
    )
    with contexte_hotel(hid_relie), get_session(hid_relie) as session:
        session.add(
            Abonnement(
                hotel_id=hid_relie,
                statut=StatutAbonnement.actif,
                mode=ModeEnvironnementPaiement.test,
                cgv_version=VERSION_CGV,
                cgv_acceptees_le=datetime.now(UTC),
                activation=ActivationChannelManager.active,
            )
        )
        session.commit()

    await _connecter(user, "admin@relie-abo.fr", _MDP_HOTEL)
    await user.should_see("Abonnement", retries=20)
    await user.open(CHEMIN_ABONNEMENT)
    await user.should_see("Votre abonnement", retries=30)
    await user.should_see("Activé")


# --- 2. Souscription : fermé, estimation, validation, installation, parcours complet ---


async def test_abonnement_non_ouvert_aucun_formulaire_et_estimation_chambres(
    user: User,
    faux_stancer: FauxStancer,
) -> None:
    _ = faux_stancer
    _creer_hotel_libre(
        nom="Hôtel Dix Chambres",
        slug="hotel-dix-chambres",
        admin_email="admin@dix.fr",
        nb_chambres=10,
    )
    _creer_hotel_libre(
        nom="Hôtel Zéro Chambre",
        slug="hotel-zero-chambre",
        admin_email="admin@zero.fr",
        nb_chambres=0,
    )

    # Plateforme non configurée -> aucun formulaire, estimation 10 chambres visible
    await _connecter(user, "admin@dix.fr", _MDP_HOTEL)
    await user.open(CHEMIN_ABONNEMENT)
    await user.should_see(marker="offre-abonnement", retries=30)
    await user.should_see("1 mois d'essai gratuit, sans engagement")
    await user.should_see(f"Votre hôtel : 10 chambres, soit {format_euros(10 * PRIX_CHAMBRE_HT_CENTIMES)} HT par mois")
    _, _, ttc_10 = _calculer_montants(10 * PRIX_CHAMBRE_HT_CENTIMES, TAUX_TVA_POUR_MILLE)
    await user.should_see(f"({format_euros(ttc_10)} TTC)")
    await user.should_see("Channel Manager")
    await user.should_see("Moteur de réservation")
    await user.should_see("Bientôt disponible")
    await user.should_see("L'abonnement en ligne n'est pas encore ouvert.")
    await user.should_not_see(marker="formulaire-abonnement")

    # 0 chambre -> message d'invite vers Gestion des chambres
    await _connecter(user, "admin@zero.fr", _MDP_HOTEL)
    await user.open(CHEMIN_ABONNEMENT)
    await user.should_see("Ajoutez vos chambres dans Gestion des chambres pour voir le montant.", retries=30)


async def test_parcours_souscription_cgv_installation_et_essai_complet(
    user: User,
    faux_stancer: FauxStancer,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configurer_plateforme(monkeypatch)
    hid, _ = _creer_hotel_libre(
        nom="Hôtel des Pins",
        slug="hotel-des-pins",
        admin_email="admin@pins.fr",
        nb_chambres=10,
    )

    await _connecter(user, "admin@pins.fr", _MDP_HOTEL)
    await user.open(CHEMIN_ABONNEMENT)
    await user.should_see(marker="formulaire-abonnement", retries=30)
    await user.should_see("Mode test")
    await user.should_see("Site web *")
    await user.should_see("Sans site, indiquez une page où l'on trouve votre hôtel.")

    # Récapitulatif par défaut (sans installation) -> 0,00 €
    await user.should_see(f"Aujourd'hui : {format_euros(0)}")

    # Cocher installation -> 60,00 € TTC
    _, _, install_ttc = _calculer_montants(PRIX_INSTALLATION_HT_CENTIMES, TAUX_TVA_POUR_MILLE)
    _el(user, "option-installation").set_value(True)
    await user.should_see(f"Aujourd'hui : {format_euros(install_ttc)} TTC", retries=20)
    _el(user, "option-installation").set_value(False)
    await user.should_see(f"Aujourd'hui : {format_euros(0)}", retries=20)

    # Lien CGV séparé de la case, ouvert dans un nouvel onglet
    lien_cgv = _el(user, "lien-cgv")
    assert isinstance(lien_cgv, ui.link)
    assert lien_cgv._props.get("href") == "/cgv"
    assert lien_cgv._props.get("target") == "_blank"
    assert _el(user, "accepter-cgv").value is False

    # Remplir le formulaire sans cocher CGV -> erreur affichée et saisie conservée
    _remplir_formulaire_complet(user)
    user.find(marker="commencer-essai").click()
    await user.should_see("Acceptez les conditions générales de vente.", retries=30)
    assert _el(user, "abo-raison-sociale").value == "SAS Hôtel des Pins"
    assert _el(user, "abo-etab-site").value == "https://hotel-des-pins.fr"

    # Site web obligatoire : vide -> refusé et saisie conservée
    _el(user, "accepter-cgv").set_value(True)
    _el(user, "abo-etab-site").set_value("")
    user.find(marker="commencer-essai").click()
    await user.should_see("Le site web de l'établissement est obligatoire.", retries=30)
    assert _el(user, "abo-raison-sociale").value == "SAS Hôtel des Pins"
    _el(user, "abo-etab-site").set_value("https://hotel-des-pins.fr")

    # Cocher installation, puis soumettre et capturer la navigation vers Stancer
    _el(user, "option-installation").set_value(True)
    await user.should_see(f"Aujourd'hui : {format_euros(install_ttc)} TTC", retries=20)

    navigations: list[str] = []
    nav_originale = ui.navigate.to

    def espion_navigate(cible, *args, **kwargs):
        if isinstance(cible, str) and cible.startswith("https://payment.stancer.com/"):
            navigations.append(cible)
            return None
        return nav_originale(cible, *args, **kwargs)

    monkeypatch.setattr(ui.navigate, "to", espion_navigate)

    user.find(marker="commencer-essai").click()
    for _ in range(40):
        if navigations:
            break
        await asyncio.sleep(0.05)

    assert len(navigations) == 1
    assert navigations[0].startswith("https://payment.stancer.com/pi_")

    paiement = _dernier_paiement(hid)
    assert paiement.intent_stancer_id is not None
    assert paiement.montant_ttc_centimes == install_ttc

    # Simuler le paiement sur le faux serveur Stancer puis retour sur /abonnement
    faux_stancer.payer_page(paiement.intent_stancer_id, last4="0003", mois=2, annee=2030)

    await user.open(CHEMIN_ABONNEMENT)
    await user.should_see(marker="etat-abonnement", retries=30)
    await user.should_see("Essai gratuit", retries=20)
    await user.should_see("Essai gratuit jusqu'au ")
    await user.should_see("•••• 0003, expire 02/2030")
    await user.should_see("Mode test : aucun compte Channel Manager n'est créé.")
    await user.should_see("Installation : notre équipe vous contactera.")
    await user.should_see("Facture")


# --- 3. Paiement refusé, résiliation et reprise ---


@pytest.mark.usefixtures("notify_realiste")
async def test_paiement_refuse_resiliation_et_reprise(
    user: User,
    faux_stancer: FauxStancer,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configurer_plateforme(monkeypatch)
    hid, admin = _creer_hotel_libre(
        nom="Hôtel Refus",
        slug="hotel-refus",
        admin_email="admin@refus.fr",
        nb_chambres=10,
    )

    # Souscription initiale via le service puis paiement de la carte
    monkeypatch.setattr(abonnements, "current_user", lambda: admin)
    with contexte_hotel(hid):
        abonnements.souscrire(
            abonnements.Coordonnees(
                raison_sociale="SAS Hôtel Refus",
                siren="123456789",
                etablissement_nom="Hôtel Refus",
                adresse="1 rue de la Mer",
                code_postal="06000",
                ville="Nice",
                telephone="+33493000000",
                site="https://hotel-refus.fr",
                email="contact@refus.fr",
                prenom="Jean",
                nom="Dupont",
                telephone_responsable="+33600000000",
                email_responsable="admin@refus.fr",
            ),
            installation=False,
            cgv_acceptees=True,
        )
    paiement_carte = _dernier_paiement(hid)
    assert paiement_carte.intent_stancer_id is not None
    carte_id = faux_stancer.payer_page(paiement_carte.intent_stancer_id, last4="9999", mois=5, annee=2029)
    assert carte_id is not None
    verifier_souscription(hid)

    # Rendre la carte refusante et déclencher la première échéance
    faux_stancer.definir_comportement_carte(carte_id, "refus")
    with contexte_hotel(hid), get_session(hid) as session:
        abo = session.get(Abonnement, hid)
        assert abo is not None and abo.prochain_debit_le is not None
        date_echeance = abo.prochain_debit_le
    traiter_echeance(hid, aujourd_hui=date_echeance)

    # Rétablir current_user pour le parcours UI normal
    from ma_receptionniste import auth

    monkeypatch.setattr(abonnements, "current_user", auth.current_user)

    await _connecter(user, "admin@refus.fr", _MDP_HOTEL)
    await user.open(CHEMIN_ABONNEMENT)
    await user.should_see(marker="bandeau-paiement-refuse", retries=30)
    await user.should_see("Paiement refusé")
    await user.should_see("Payer maintenant")
    lien_payer = _el(user, "payer-maintenant")
    assert isinstance(lien_payer, ui.link)
    assert str(lien_payer._props.get("href", "")).startswith("https://payment.stancer.com/")

    # Résiliation via dialogue
    user.find(marker="resilier-abonnement").click()
    await user.should_see("Aucun nouveau débit ne sera fait.", retries=20)
    await user.should_see("Garder mon abonnement")
    user.find(marker="confirmer-resiliation").click()
    await user.should_see("Votre abonnement a été résilié.", retries=30)
    await user.should_see("Résilié", retries=20)
    await user.should_see("Votre abonnement s'arrête le ")
    await user.should_see(marker="reprendre-abonnement")

    # Simuler date de fin passée -> le dialogue de reprise annonce le débit immédiat AVANT confirmation
    faux_stancer.definir_comportement_carte(carte_id, "ok")
    hier = date.today() - timedelta(days=2)
    with contexte_hotel(hid), get_session(hid) as session:
        abo = session.get(Abonnement, hid)
        assert abo is not None
        abo.fin_service_le = hier
        session.add(abo)
        session.commit()

    await user.open(CHEMIN_ABONNEMENT)
    await user.should_see(f"Votre abonnement s'est arrêté le {hier:%d/%m/%Y}.", retries=30)

    user.find(marker="reprendre-abonnement").click()
    _, _, ttc_10 = _calculer_montants(10 * PRIX_CHAMBRE_HT_CENTIMES, TAUX_TVA_POUR_MILLE)
    await user.should_see(
        f"Votre carte sera débitée aujourd'hui de {format_euros(ttc_10)} TTC.",
        retries=20,
    )

    # Sans CGV -> erreur dans le dialogue
    user.find(marker="confirmer-reprise").click()
    await user.should_see("Acceptez les conditions générales de vente.", retries=20)

    # Avec CGV -> reprise effectuée
    _el(user, "accepter-cgv-reprise").set_value(True)
    user.find(marker="confirmer-reprise").click()
    await user.should_see("Votre abonnement a été repris.", retries=30)
    await user.should_see(marker="resilier-abonnement", retries=30)


# --- 4. Routes PDF (factures et avoirs) : droits, isolation, headers, 503 ---


async def test_routes_pdf_factures_et_avoirs_droits_et_isolation(
    user: User,
    faux_stancer: FauxStancer,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sa_user = _configurer_plateforme(monkeypatch)
    hid_a, admin_a = _creer_hotel_libre(
        nom="Hôtel A PDF",
        slug="hotel-a-pdf",
        admin_email="admin@a-pdf.fr",
        nb_chambres=5,
    )
    _creer_employe(hid_a, "emp@a-pdf.fr")
    _creer_hotel_libre(
        nom="Hôtel B PDF",
        slug="hotel-b-pdf",
        admin_email="admin@b-pdf.fr",
        nb_chambres=5,
    )

    # Créer une souscription avec installation + 2 mensualités pour obtenir une facture ET un avoir
    from ma_receptionniste import auth

    monkeypatch.setattr(abonnements, "current_user", lambda: admin_a)
    with contexte_hotel(hid_a):
        abonnements.souscrire(
            abonnements.Coordonnees(
                raison_sociale="SAS Hôtel A",
                siren="123456789",
                etablissement_nom="Hôtel A PDF",
                adresse="1 rue A",
                code_postal="75001",
                ville="Paris",
                telephone="+33100000000",
                site="https://hotel-a.fr",
                email="contact@a-pdf.fr",
                prenom="Alice",
                nom="Martin",
                telephone_responsable="+33600000000",
                email_responsable="admin@a-pdf.fr",
            ),
            installation=True,
            cgv_acceptees=True,
        )
    p_install = _dernier_paiement(hid_a)
    assert p_install.intent_stancer_id is not None
    faux_stancer.payer_page(p_install.intent_stancer_id)
    verifier_souscription(hid_a)

    with contexte_hotel(hid_a), get_session(hid_a) as session:
        abo = session.get(Abonnement, hid_a)
        assert abo is not None and abo.prochain_debit_le is not None
        d1 = abo.prochain_debit_le
        d2 = _mois_suivant(d1, d1.day)
    traiter_echeance(hid_a, aujourd_hui=d1)
    traiter_echeance(hid_a, aujourd_hui=d2)
    assert traiter_remboursement_installation(hid_a) is True

    monkeypatch.setattr(abonnements, "current_user", auth.current_user)
    monkeypatch.setattr(administration, "current_user", auth.current_user)
    monkeypatch.setattr(
        abonnement_pdf,
        "generer_pdf_facture_abonnement",
        lambda facture: f"%PDF-1.4\n{facture.numero}\n".encode(),
    )

    url_facture = f"/abonnement/factures/{p_install.uuid}.pdf"
    url_avoir = f"/abonnement/avoirs/{p_install.uuid}.pdf"
    url_admin_facture = f"/admin/hotels/{hid_a}/abonnement/factures/{p_install.uuid}.pdf"
    url_admin_avoir = f"/admin/hotels/{hid_a}/abonnement/avoirs/{p_install.uuid}.pdf"

    # 1. Sans session -> redirigé vers /login
    rep_anon = await user.http_client.get(url_facture)
    assert rep_anon.status_code in (303, 307)
    assert rep_anon.headers["location"].startswith("/login")

    # 2. Employé de l'hôtel A -> 403
    await _connecter(user, "emp@a-pdf.fr", _MDP_HOTEL)
    rep_emp = await user.http_client.get(url_facture)
    assert rep_emp.status_code == 403

    # 3. Admin de l'hôtel B -> 404 (isolation multi-tenant)
    await _connecter(user, "admin@b-pdf.fr", _MDP_HOTEL)
    rep_b = await user.http_client.get(url_facture)
    assert rep_b.status_code == 404
    rep_b_admin = await user.http_client.get(url_admin_facture)
    assert rep_b_admin.status_code == 403

    # 4. Admin de l'hôtel A -> 200 facture et 200 avoir avec en-têtes requis + mention remboursement UI
    await _connecter(user, "admin@a-pdf.fr", _MDP_HOTEL)
    rep_a_fact = await user.http_client.get(url_facture)
    assert rep_a_fact.status_code == 200
    assert rep_a_fact.headers["content-type"] == "application/pdf"
    assert rep_a_fact.headers["cache-control"] == "private, no-store"
    assert rep_a_fact.headers["content-disposition"].startswith("inline;")
    assert rep_a_fact.content.startswith(b"%PDF-1.4")

    rep_a_avoir = await user.http_client.get(url_avoir)
    assert rep_a_avoir.status_code == 200
    assert rep_a_avoir.headers["cache-control"] == "private, no-store"
    assert rep_a_avoir.headers["content-disposition"].startswith("inline;")

    await user.open(CHEMIN_ABONNEMENT)
    await user.should_see("Installation remboursée le ", retries=30)
    await user.should_see("Avoir")

    # 5. Super-admin -> 200 sur facture et avoir admin
    await _connecter(user, sa_user.email, _MDP_SUPER, attente="Administration de la plateforme")
    rep_sa_fact = await user.http_client.get(url_admin_facture)
    assert rep_sa_fact.status_code == 200
    assert rep_sa_fact.headers["cache-control"] == "private, no-store"
    assert rep_sa_fact.headers["content-disposition"].startswith("inline;")

    rep_sa_avoir = await user.http_client.get(url_admin_avoir)
    assert rep_sa_avoir.status_code == 200

    # 6. Erreur de génération (PdfIndisponible technique) -> 503
    from ma_receptionniste.pages import abonnement as page_abonnement

    def _panne_pdf(*args, **kwargs):
        raise PdfIndisponible("Service PDF indisponible")

    monkeypatch.setattr(page_abonnement, "generer_facture_admin", _panne_pdf)
    rep_503 = await user.http_client.get(url_admin_facture)
    assert rep_503.status_code == 503


# --- 4b. Minuteur de confirmation Stancer (en_attente_carte) ---


async def test_minuteur_attente_confirmation_puis_actualisation(
    user: User,
    faux_stancer: FauxStancer,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configurer_plateforme(monkeypatch)
    hid, admin = _creer_hotel_libre(
        nom="Hôtel Attente",
        slug="hotel-attente",
        admin_email="admin@attente.fr",
        nb_chambres=6,
    )

    from ma_receptionniste import auth

    monkeypatch.setattr(abonnements, "current_user", lambda: admin)
    with contexte_hotel(hid):
        abonnements.souscrire(
            abonnements.Coordonnees(
                raison_sociale="SAS Hôtel Attente",
                siren="123456789",
                etablissement_nom="Hôtel Attente",
                adresse="1 rue Attente",
                code_postal="75001",
                ville="Paris",
                telephone="+33100000000",
                site="https://hotel-attente.fr",
                email="contact@attente.fr",
                prenom="Paul",
                nom="Durand",
                telephone_responsable="+33600000000",
                email_responsable="admin@attente.fr",
            ),
            installation=False,
            cgv_acceptees=True,
        )
    monkeypatch.setattr(abonnements, "current_user", auth.current_user)
    paiement = _dernier_paiement(hid)
    assert paiement.intent_stancer_id is not None

    from ma_receptionniste.pages import abonnement as page_abonnement

    monkeypatch.setattr(page_abonnement, "_INTERVALLE_CONFIRMATION_SECONDES", 0.02)
    monkeypatch.setattr(page_abonnement, "_MAX_ESSAIS_CONFIRMATION", 2)

    await _connecter(user, "admin@attente.fr", _MDP_HOTEL)
    await user.open(CHEMIN_ABONNEMENT)
    await user.should_see(
        "Votre carte n'est pas encore confirmée. Si vous l'avez validée, cliquez sur Actualiser. "
        "Sinon, recommencez ci-dessous.",
        retries=40,
    )
    await user.should_see(marker="actualiser-abonnement")

    # Une fois payé chez Stancer, le bouton Actualiser fait basculer sur l'essai
    faux_stancer.payer_page(paiement.intent_stancer_id, last4="4242", mois=12, annee=2030)
    user.find(marker="actualiser-abonnement").click()
    await user.should_see("Essai gratuit jusqu'au ", retries=30)


# --- 5. Super-admin : badges, appel unique à resumer_abonnements et dialogue lecture seule ---


async def test_super_admin_badges_et_dialogue_lecture_seule(
    user: User,
    faux_stancer: FauxStancer,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sa_user = _configurer_plateforme(monkeypatch)
    hid_abo, _ = _creer_hotel_libre(
        nom="Hôtel Abonné Test",
        slug="hotel-abonne-test",
        admin_email="admin@abo-test.fr",
        nb_chambres=8,
    )
    _creer_hotel_libre(
        nom="Hôtel Sans Abo",
        slug="hotel-sans-abo",
        admin_email="admin@sans-abo.fr",
        nb_chambres=4,
    )

    with contexte_hotel(hid_abo), get_session(hid_abo) as session:
        session.add(
            Abonnement(
                hotel_id=hid_abo,
                statut=StatutAbonnement.essai,
                mode=ModeEnvironnementPaiement.test,
                compte_stancer="acct_test_ui",
                carte_derniers_chiffres="1234",
                carte_expiration="08/2031",
                cgv_version=VERSION_CGV,
                cgv_acceptees_le=datetime.now(UTC),
                essai_debute_le=date(2027, 1, 1),
                essai_fin_le=date(2027, 2, 1),
                prochain_debit_le=date(2027, 2, 1),
                activation=ActivationChannelManager.a_verifier,
                activation_message="Erreur technique détaillée : compte doublon détecté",
            )
        )
        session.add(
            PaiementAbonnement(
                hotel_id=hid_abo,
                type_paiement=TypePaiementAbonnement.installation,
                statut=StatutPaiementAbonnement.paye,
                mode=ModeEnvironnementPaiement.test,
                compte_stancer="acct_test_ui",
                montant_ht_centimes=5000,
                taux_tva_pour_mille=200,
                montant_tva_centimes=1000,
                montant_ttc_centimes=6000,
                numero_facture="TEST-000099",
            )
        )
        session.commit()

    from ma_receptionniste import auth
    from ma_receptionniste.pages import admin_hotels

    monkeypatch.setattr(administration, "current_user", auth.current_user)

    appels_resume = 0
    vrai_resumer = abonnements.resumer_abonnements

    def espion_resumer():
        nonlocal appels_resume
        appels_resume += 1
        return vrai_resumer()

    monkeypatch.setattr(admin_hotels, "resumer_abonnements", espion_resumer)

    await _connecter(user, sa_user.email, _MDP_SUPER, attente="Administration de la plateforme")
    await user.should_see(marker="hotel-admin-hotel-abonne-test", retries=30)
    assert appels_resume == 1

    # Hôtel avec abonnement : badges + bouton Abonnement
    with user.scope(marker="hotel-admin-hotel-abonne-test"):
        await user.should_see("Essai · test")
        await user.should_see("Channel Manager à vérifier")
        await user.should_see("Installation à faire")
        await user.should_see(marker="abonnement-hotel-abonne-test")

    # Hôtel sans abonnement : pas de bouton Abonnement
    with user.scope(marker="hotel-admin-hotel-sans-abo"):
        await user.should_not_see(marker="abonnement-hotel-sans-abo")

    # Ouverture du dialogue en lecture seule : message technique complet + facture, aucune action de paiement
    user.find(marker="abonnement-hotel-abonne-test").click()
    await user.should_see("Abonnement de Hôtel Abonné Test", retries=30)
    await user.should_see("•••• 1234, expire 08/2031")
    await user.should_see("Erreur technique détaillée : compte doublon détecté")
    await user.should_see("Facture")
    await user.should_not_see("Résilier l'abonnement")
    await user.should_not_see("Reprendre l'abonnement")
    await user.should_not_see("Payer maintenant")


# --- 6. Page « Prendre abonnement » (admin et employé) ---


async def test_page_prendre_abonnement_admin_et_employe(user: User) -> None:
    hid, _ = _creer_hotel_libre(
        nom="Hôtel Sans CM",
        slug="hotel-sans-cm",
        admin_email="admin@sans-cm.fr",
        liaison=LiaisonWubook.aucune,
    )
    _creer_employe(hid, "emp@sans-cm.fr")

    # Administrateur -> bouton « Voir l'abonnement » qui mène à /abonnement
    await _connecter(user, "admin@sans-cm.fr", _MDP_HOTEL)
    await user.open(CHEMIN_RESERVATIONS_INTERNET)
    await user.should_see("Prendre abonnement", retries=30)
    await user.should_see("Les réservations internet arrivent par le Channel Manager, inclus dans l'abonnement.")
    await user.should_see(marker="voir-abonnement")
    await user.should_not_see("Demandez à l'administrateur de votre hôtel de prendre l'abonnement.")
    user.find(marker="voir-abonnement").click()
    await user.should_see(marker="offre-abonnement", retries=30)

    # Employé -> texte d'orientation, aucun bouton vers /abonnement
    await _connecter(user, "emp@sans-cm.fr", _MDP_HOTEL)
    await user.open(CHEMIN_RESERVATIONS_INTERNET)
    await user.should_see("Prendre abonnement", retries=30)
    await user.should_see("Les réservations internet arrivent par le Channel Manager, inclus dans l'abonnement.")
    await user.should_see("Demandez à l'administrateur de votre hôtel de prendre l'abonnement.")
    await user.should_not_see(marker="voir-abonnement")
