"""Tests du service d'abonnement plateforme (Stancer, factures, Channel Manager, boucle)."""

from __future__ import annotations

import threading
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import pytest
from faux_stancer import FauxStancer
from sqlmodel import select

from ma_receptionniste import (
    abonnement_pdf,
    abonnements,
    abonnements_emails,
    administration,
    compte_stancer,
    comptes_wubook,
    envoi_email,
    stancer,
    stockage,
)
from ma_receptionniste.abonnements import (
    FUSEAU,
    PRIX_CHAMBRE_HT_CENTIMES,
    PRIX_INSTALLATION_HT_CENTIMES,
    TAUX_TVA_POUR_MILLE,
    AccesAbonnementRefuse,
    Coordonnees,
    ErreurAbonnement,
    _mois_suivant,
    _traiter_tous_hotels,
    a_un_abonnement,
    activer_channel_manager,
    actualiser_abonnement,
    envoyer_rappel_essai,
    generer_facture,
    generer_facture_admin,
    lire_abonnement,
    lire_abonnement_admin,
    proposer_coordonnees,
    regler_paiement,
    reprendre,
    resilier,
    resumer_abonnements,
    souscrire,
    traiter_echeance,
    traiter_remboursement_installation,
    verifier_impayes,
    verifier_souscription,
)
from ma_receptionniste.administration import AccesSuperAdminRefuse, creer_hotel_avec_admin
from ma_receptionniste.auth import register_user
from ma_receptionniste.compte_stancer import Vendeur, enregistrer_cle_stancer, enregistrer_vendeur
from ma_receptionniste.comptes_wubook import CompteWubookSimilaire, CreationIncertaine
from ma_receptionniste.db import get_session, get_session_globale
from ma_receptionniste.facturation import PdfIndisponible
from ma_receptionniste.models import (
    Abonnement,
    ActivationChannelManager,
    Chambre,
    Hotel,
    IdentiteFacturation,
    LiaisonWubook,
    ModeEnvironnementPaiement,
    PaiementAbonnement,
    StatutAbonnement,
    StatutPaiementAbonnement,
    TypePaiementAbonnement,
    User,
)
from ma_receptionniste.tenant import contexte_hotel
from ma_receptionniste.wired import CompteCree, CompteWired

_MDP_SUPER = "SuperAdminAbo2026!"
_MDP_HOTEL = "HotelAdminAbo2026!"
_CLE_TEST_1 = "stest_11111111111111111111111111"
_CLE_TEST_2 = "stest_22222222222222222222222222"
_CLE_PROD_1 = "sprod_11111111111111111111111111"


def _coordonnees_valides(**surcharges: str) -> Coordonnees:
    base = Coordonnees(
        raison_sociale="SAS Hôtel des Pins",
        siren="123 456 789",
        numero_tva="FR12123456789",
        adresse_facturation="",
        etablissement_nom="Hôtel des Pins",
        adresse="12 rue des Lilas",
        code_postal="06130",
        ville="Grasse",
        telephone="+33493000000",
        site="https://hotel-des-pins.fr",
        email="contact@hotel-des-pins.fr",
        prenom="Jean",
        nom="Dupont",
        telephone_responsable="+33600000000",
        email_responsable="jean.dupont@hotel-des-pins.fr",
    )
    return replace(base, **surcharges)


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


def _creer_super_admin(email: str = "super@plateforme.fr") -> User:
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
    nb_non_vendables: int = 0,
    est_template: bool = False,
    actif: bool = True,
) -> tuple[int, User]:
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
        hotel.wubook_liaison = LiaisonWubook.aucune
        hotel.est_template = est_template
        hotel.actif = actif
        session.add(hotel)
        session.commit()

    with contexte_hotel(hid), get_session(hid) as session:
        for idx in range(1, nb_chambres + 1):
            session.add(Chambre(nom=f"{100 + idx}", position=idx, non_vendable=False))
        for idx in range(1, nb_non_vendables + 1):
            session.add(Chambre(nom=f"NV{idx}", position=nb_chambres + idx, non_vendable=True))
        session.commit()

    return hid, creation.admin


@pytest.fixture
def faux_stancer(monkeypatch: pytest.MonkeyPatch) -> FauxStancer:
    serveur = FauxStancer()
    serveur.enregistrer_cle(_CLE_TEST_1, mode="test", compte="acct_test_1")
    serveur.enregistrer_cle(_CLE_TEST_2, mode="test", compte="acct_test_2")
    serveur.enregistrer_cle(_CLE_PROD_1, mode="live", compte="acct_prod_1")
    monkeypatch.setattr(
        compte_stancer,
        "ClientStancer",
        lambda cle: stancer.ClientStancer(cle, transport=serveur.transport()),
    )
    return serveur


@pytest.fixture
def emails_envoyes(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, object]]:
    envoyes: list[dict[str, object]] = []

    def _faux_envoyer(
        destinataire: str,
        sujet: str,
        texte: str,
        contenu_html: str | None = None,
        *,
        lien_debug: str | None = None,
    ) -> bool:
        envoyes.append(
            {
                "destinataire": destinataire,
                "sujet": sujet,
                "texte": texte,
                "html": contenu_html,
                "lien_debug": lien_debug,
            }
        )
        return True

    monkeypatch.setattr(abonnements_emails, "envoyer_email", _faux_envoyer)
    return envoyes


def _configurer_plateforme(
    monkeypatch: pytest.MonkeyPatch,
    *,
    cle: str = _CLE_TEST_1,
    vendeur: Vendeur | None = None,
    super_admin: User | None = None,
) -> User:
    sa_user = super_admin or _creer_super_admin()
    monkeypatch.setattr(administration, "current_user", lambda: sa_user)
    enregistrer_cle_stancer(cle, mot_de_passe_super_admin=_MDP_SUPER)
    if vendeur is not None:
        enregistrer_vendeur(vendeur, mot_de_passe_super_admin=_MDP_SUPER)
    else:
        enregistrer_vendeur(_vendeur_complet(), mot_de_passe_super_admin=_MDP_SUPER)
    return sa_user


def _connecter_admin(monkeypatch: pytest.MonkeyPatch, user: User | None) -> None:
    monkeypatch.setattr(abonnements, "current_user", lambda: user)


def _dernier_paiement(hotel_id: int) -> PaiementAbonnement:
    with contexte_hotel(hotel_id), get_session(hotel_id) as session:
        p = session.exec(select(PaiementAbonnement).order_by(PaiementAbonnement.id.desc())).first()
        assert p is not None
        session.expunge(p)
        return p


def _lire_abo_db(hotel_id: int) -> Abonnement | None:
    with contexte_hotel(hotel_id), get_session(hotel_id) as session:
        abo = session.get(Abonnement, hotel_id)
        if abo is not None:
            session.expunge(abo)
        return abo


def _souscrire_et_payer(
    monkeypatch: pytest.MonkeyPatch,
    faux: FauxStancer,
    hotel_id: int,
    admin: User,
    *,
    installation: bool = False,
    maintenant: datetime | None = None,
    last4: str = "4242",
) -> tuple[str, str]:
    """Souscrit, simule le paiement client sur Stancer et finalise. Retourne (intent_id, carte_id)."""
    _connecter_admin(monkeypatch, admin)
    with contexte_hotel(hotel_id):
        url = souscrire(_coordonnees_valides(), installation=installation, cgv_acceptees=True)
    assert url.startswith("https://payment.stancer.com/pi_")
    p = _dernier_paiement(hotel_id)
    assert p.intent_stancer_id is not None
    carte_id = faux.payer_page(p.intent_stancer_id, last4=last4)
    assert carte_id is not None
    assert verifier_souscription(hotel_id, maintenant=maintenant) is True
    return p.intent_stancer_id, carte_id


# ==============================================================================
# 1. Souscription nominale (0 € et installation), coordonnées et contrôles
# ==============================================================================


def test_souscription_zero_euro_et_avec_installation(
    monkeypatch: pytest.MonkeyPatch,
    faux_stancer: FauxStancer,
    emails_envoyes: list[dict[str, object]],
) -> None:
    _configurer_plateforme(monkeypatch)
    h1, admin1 = _creer_hotel_libre("Hôtel Zéro", "hotel-zero", "admin@zero.fr", nb_chambres=5)
    h2, admin2 = _creer_hotel_libre("Hôtel Install", "hotel-install", "admin@install.fr", nb_chambres=8)

    ref = datetime(2027, 1, 15, 10, 0, tzinfo=FUSEAU)

    # 1) Souscription 0 € : aucune facture, pas d'alerte installation
    _souscrire_et_payer(monkeypatch, faux_stancer, h1, admin1, installation=False, maintenant=ref)
    abo1 = _lire_abo_db(h1)
    assert abo1 is not None
    assert abo1.statut == StatutAbonnement.essai
    assert abo1.mode == ModeEnvironnementPaiement.test
    assert abo1.compte_stancer == "acct_test_1"
    assert abo1.essai_debute_le == date(2027, 1, 15)
    assert abo1.essai_fin_le == date(2027, 2, 15)
    assert abo1.prochain_debit_le == date(2027, 2, 15)
    assert abo1.jour_echeance == 15
    assert abo1.carte_derniers_chiffres == "4242"
    assert abo1.carte_expiration == "12/2030"
    assert abo1.activation == ActivationChannelManager.a_verifier
    p1 = _dernier_paiement(h1)
    assert p1.type_paiement == TypePaiementAbonnement.carte
    assert p1.statut == StatutPaiementAbonnement.paye
    assert p1.montant_ttc_centimes == 0
    assert p1.numero_facture is None
    assert len(emails_envoyes) == 0

    _connecter_admin(monkeypatch, admin1)
    with contexte_hotel(h1):
        vue1 = lire_abonnement()
    assert vue1.statut == StatutAbonnement.essai
    assert vue1.installation_demandee is False
    assert vue1.paiements == ()  # Lignes carte masquées

    # 2) Souscription avec installation (50 € HT / 10 € TVA / 60 € TTC) : facture + alerte super-admin
    _souscrire_et_payer(monkeypatch, faux_stancer, h2, admin2, installation=True, maintenant=ref)
    p2 = _dernier_paiement(h2)
    assert p2.type_paiement == TypePaiementAbonnement.installation
    assert p2.statut == StatutPaiementAbonnement.paye
    assert p2.montant_ht_centimes == PRIX_INSTALLATION_HT_CENTIMES == 5000
    assert p2.taux_tva_pour_mille == TAUX_TVA_POUR_MILLE == 200
    assert p2.montant_tva_centimes == 1000
    assert p2.montant_ttc_centimes == 6000
    assert p2.numero_facture == "TEST-000001"
    assert p2.donnees_facture is not None
    assert p2.donnees_facture["designation"] == "Installation et migration des données"
    assert len(emails_envoyes) == 1
    assert "Installation demandée" in str(emails_envoyes[0]["sujet"])

    _connecter_admin(monkeypatch, admin2)
    with contexte_hotel(h2):
        vue2 = lire_abonnement()
    assert vue2.installation_demandee is True
    assert vue2.installation_remboursee is False
    assert len(vue2.paiements) == 1
    assert vue2.paiements[0].numero_facture == "TEST-000001"


def test_refus_souscription_droits_cgv_vendeur_hotel_et_validation(
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
    faux_stancer: FauxStancer,
) -> None:
    super_admin = _creer_super_admin()
    hid, admin = _creer_hotel_libre("Hôtel Éligible", "hotel-eligible", "admin@eligible.fr")
    hid_modele, admin_modele = _creer_hotel_libre(
        "Hôtel Modèle", "hotel-modele", "admin@modele.fr", est_template=True
    )
    hid_inactif, admin_inactif = _creer_hotel_libre(
        "Hôtel Inactif", "hotel-inactif", "admin@inactif.fr", actif=False
    )

    with contexte_hotel(hid), get_session(hid) as session:
        employe = register_user(session, "emp@eligible.fr", "Employé", _MDP_HOTEL, hotel_id=hid, est_admin=False)
        session.commit()
        session.refresh(employe)
        session.expunge(employe)

    # Non connecté ou employé non admin -> refusé
    for compte in (None, employe):
        _connecter_admin(monkeypatch, compte)
        with contexte_hotel(hid):
            with pytest.raises(AccesAbonnementRefuse):
                souscrire(_coordonnees_valides(), installation=False, cgv_acceptees=True)
            with pytest.raises(AccesAbonnementRefuse):
                lire_abonnement()
            with pytest.raises(AccesAbonnementRefuse):
                proposer_coordonnees()
            with pytest.raises(AccesAbonnementRefuse):
                resilier()

    # Vendeur incomplet (clé seule sans vendeur)
    monkeypatch.setattr(administration, "current_user", lambda: super_admin)
    enregistrer_cle_stancer(_CLE_TEST_1, mot_de_passe_super_admin=_MDP_SUPER)
    _connecter_admin(monkeypatch, admin)
    with contexte_hotel(hid):
        with pytest.raises(ErreurAbonnement, match="n'est pas ouverte"):
            souscrire(_coordonnees_valides(), installation=False, cgv_acceptees=True)

    # Enregistrer le vendeur pour ouvrir la souscription
    enregistrer_vendeur(_vendeur_complet(), mot_de_passe_super_admin=_MDP_SUPER)

    # Envoi d'e-mails indisponible sur serveur -> souscription fermée
    with monkeypatch.context() as mp:
        mp.setattr(compte_stancer, "envoi_emails_possible", lambda: False)
        with contexte_hotel(hid):
            with pytest.raises(ErreurAbonnement, match="La souscription n'est pas ouverte pour le moment."):
                souscrire(_coordonnees_valides(), installation=False, cgv_acceptees=True)

    # CGV non cochées
    with contexte_hotel(hid):
        with pytest.raises(ErreurAbonnement, match="Acceptez les conditions générales de vente."):
            souscrire(_coordonnees_valides(), installation=False, cgv_acceptees=False)

    # Coordonnées invalides (SIREN, code postal, e-mail, raison sociale)
    with contexte_hotel(hid):
        with pytest.raises(ErreurAbonnement, match="SIREN"):
            souscrire(_coordonnees_valides(siren="1234"), installation=False, cgv_acceptees=True)
        with pytest.raises(ErreurAbonnement, match="code postal"):
            souscrire(_coordonnees_valides(code_postal="750"), installation=False, cgv_acceptees=True)
        with pytest.raises(ErreurAbonnement, match="e-mail"):
            souscrire(_coordonnees_valides(email="invalide"), installation=False, cgv_acceptees=True)
        with pytest.raises(ErreurAbonnement, match="raison sociale"):
            souscrire(_coordonnees_valides(raison_sociale="AB"), installation=False, cgv_acceptees=True)
        with pytest.raises(ErreurAbonnement, match="Le téléphone du responsable est obligatoire"):
            souscrire(_coordonnees_valides(telephone_responsable=""), installation=False, cgv_acceptees=True)

    # Hôtel par clé API (hotel_defaut_id a wubook_liaison = cle_api)
    with contexte_hotel(hotel_defaut_id), get_session(hotel_defaut_id) as session:
        admin_api = register_user(
            session, "admin@api.fr", "Admin API", _MDP_HOTEL, hotel_id=hotel_defaut_id, est_admin=True
        )
        session.commit()
        session.refresh(admin_api)
        session.expunge(admin_api)
    _connecter_admin(monkeypatch, admin_api)
    with contexte_hotel(hotel_defaut_id):
        with pytest.raises(ErreurAbonnement, match="clé API"):
            souscrire(_coordonnees_valides(), installation=False, cgv_acceptees=True)

    # Hôtel modèle
    _connecter_admin(monkeypatch, admin_modele)
    with contexte_hotel(hid_modele):
        with pytest.raises(ErreurAbonnement, match="modèle"):
            souscrire(_coordonnees_valides(), installation=False, cgv_acceptees=True)

    # Hôtel désactivé
    _connecter_admin(monkeypatch, admin_inactif)
    with contexte_hotel(hid_inactif):
        with pytest.raises(ErreurAbonnement, match="désactivé"):
            souscrire(_coordonnees_valides(), installation=False, cgv_acceptees=True)

    # Préremplissage proposer_coordonnees()
    with contexte_hotel(hid), get_session(hid) as session:
        identite = session.get(IdentiteFacturation, hid)
        assert identite is not None
        identite.denomination = "SARL Éligible"
        identite.siren = "555666777"
        identite.numero_tva = "FR55555666777"
        identite.adresse_siege = "8 avenue Victor Hugo\n06000 Nice"
        session.add(identite)
        session.commit()
    _connecter_admin(monkeypatch, admin)
    with contexte_hotel(hid):
        prop = proposer_coordonnees()
    assert prop.raison_sociale == "SARL Éligible"
    assert prop.siren == "555666777"
    assert prop.numero_tva == "FR55555666777"
    assert prop.code_postal == "06000"
    assert prop.ville == "Nice"
    assert prop.email_responsable == "admin@eligible.fr"


# ==============================================================================
# 2. Double clic, annulation refusée (course), retour sans paiement, page 8 j
# ==============================================================================


def test_double_clic_ancienne_page_payee_et_retour_sans_paiement(
    monkeypatch: pytest.MonkeyPatch,
    faux_stancer: FauxStancer,
) -> None:
    _configurer_plateforme(monkeypatch)
    hid, admin = _creer_hotel_libre("Hôtel Double", "hotel-double", "admin@double.fr")
    _connecter_admin(monkeypatch, admin)

    with contexte_hotel(hid):
        url1 = souscrire(_coordonnees_valides(), installation=True, cgv_acceptees=True)
        p1 = _dernier_paiement(hid)
        assert p1.intent_stancer_id is not None

        # Retour sans paiement -> reste en_attente_carte
        vue = actualiser_abonnement()
        assert vue.statut == StatutAbonnement.en_attente_carte
        # ... et le formulaire reprend la saisie précédente
        assert proposer_coordonnees() == _coordonnees_valides(siren="123456789")

        # Panne Stancer lors de actualiser_abonnement -> n'empêche pas l'affichage
        faux_stancer.programmer_panne(moment="avant", effet="500", methode="GET", chemin_contient="/payment_intents/")
        vue_panne = actualiser_abonnement()
        assert vue_panne.statut == StatutAbonnement.en_attente_carte

        # Double clic : ancienne page annulée chez Stancer, une seule page active
        url2 = souscrire(_coordonnees_valides(), installation=True, cgv_acceptees=True)
        assert url2 != url1
        assert faux_stancer.intent_statut(p1.intent_stancer_id) == "canceled"

        with get_session(hid) as session:
            p1_relu = session.get(PaiementAbonnement, p1.id)
            assert p1_relu is not None and p1_relu.statut == StatutPaiementAbonnement.annule

        p2 = _dernier_paiement(hid)
        assert p2.intent_stancer_id is not None

        # Ancienne page déjà payée -> finalise et refuse une nouvelle page
        faux_stancer.payer_page(p2.intent_stancer_id)
        with pytest.raises(ErreurAbonnement, match="Votre carte est déjà enregistrée."):
            souscrire(_coordonnees_valides(), installation=True, cgv_acceptees=True)

        vue_finale = lire_abonnement()
        assert vue_finale.statut == StatutAbonnement.essai
        assert faux_stancer.nb_pages_creees == 2


def test_annulation_refusee_car_client_vient_de_payer_ou_en_cours(
    monkeypatch: pytest.MonkeyPatch,
    faux_stancer: FauxStancer,
) -> None:
    _configurer_plateforme(monkeypatch)
    hid, admin = _creer_hotel_libre("Hôtel Course", "hotel-course", "admin@course.fr")
    _connecter_admin(monkeypatch, admin)

    with contexte_hotel(hid):
        souscrire(_coordonnees_valides(), installation=True, cgv_acceptees=True)
        p1 = _dernier_paiement(hid)
        assert p1.intent_stancer_id is not None

        # Cas 1 : annulation refusée car paiement 3DS en cours (non captured) -> pas de nouvelle page
        faux_stancer.marquer_intent_non_annulable(p1.intent_stancer_id, statut="require_authentication")
        with pytest.raises(ErreurAbonnement, match="Un paiement est en cours"):
            souscrire(_coordonnees_valides(), installation=True, cgv_acceptees=True)
        assert faux_stancer.nb_pages_creees == 1

        # Cas 2 : Stancer injoignable -> pas de nouvelle page
        faux_stancer.programmer_panne(
            moment="avant", effet="timeout", methode="GET", chemin_contient="/payment_intents/"
        )
        with pytest.raises(ErreurAbonnement, match="Un paiement est en cours"):
            souscrire(_coordonnees_valides(), installation=True, cgv_acceptees=True)
        assert faux_stancer.nb_pages_creees == 1

        # Cas 3 : le client finit de payer entre lire_intent et annuler_intent (409 sur DELETE) -> finalisé !
        faux_stancer._intents[p1.intent_stancer_id].statut = "require_payment_method"
        faux_stancer._intents[p1.intent_stancer_id].verrouille_annulation = False
        faux_stancer.programmer_hook_annulation(
            p1.intent_stancer_id,
            lambda pid=p1.intent_stancer_id: faux_stancer.payer_page(pid),
        )
        with pytest.raises(ErreurAbonnement, match="Votre carte est déjà enregistrée."):
            souscrire(_coordonnees_valides(), installation=True, cgv_acceptees=True)
        assert faux_stancer.nb_pages_creees == 1

        abo = _lire_abo_db(hid)
        assert abo is not None and abo.statut == StatutAbonnement.essai
        with get_session(hid) as session:
            installations = session.exec(
                select(PaiementAbonnement).where(
                    PaiementAbonnement.type_paiement == TypePaiementAbonnement.installation,
                    PaiementAbonnement.statut == StatutPaiementAbonnement.paye,
                )
            ).all()
            assert len(installations) == 1


def test_page_abandonnee_8_jours_annulee_ou_finalisee(
    monkeypatch: pytest.MonkeyPatch,
    faux_stancer: FauxStancer,
) -> None:
    _configurer_plateforme(monkeypatch)
    h1, admin1 = _creer_hotel_libre("Hôtel Abandon", "hotel-abandon", "admin@abandon.fr")
    h2, admin2 = _creer_hotel_libre("Hôtel Paye Tard", "hotel-tard", "admin@tard.fr")

    _connecter_admin(monkeypatch, admin1)
    with contexte_hotel(h1):
        souscrire(_coordonnees_valides(), installation=False, cgv_acceptees=True)
    p1 = _dernier_paiement(h1)
    assert p1.intent_stancer_id is not None

    _connecter_admin(monkeypatch, admin2)
    with contexte_hotel(h2):
        souscrire(_coordonnees_valides(), installation=True, cgv_acceptees=True)
    p2 = _dernier_paiement(h2)
    assert p2.intent_stancer_id is not None
    faux_stancer.payer_page(p2.intent_stancer_id)

    dans_8_jours = datetime.now(UTC) + timedelta(days=8)

    # Page non payée depuis 8 jours -> annulée chez Stancer et en base
    assert verifier_souscription(h1, maintenant=dans_8_jours) is False
    assert faux_stancer.intent_statut(p1.intent_stancer_id) == "canceled"
    assert _dernier_paiement(h1).statut == StatutPaiementAbonnement.annule

    # Page payée entre-temps depuis 8 jours -> finalisée (jamais annulée/ignorée)
    assert verifier_souscription(h2, maintenant=dans_8_jours) is True
    assert _dernier_paiement(h2).statut == StatutPaiementAbonnement.paye
    abo2 = _lire_abo_db(h2)
    assert abo2 is not None and abo2.statut == StatutAbonnement.essai


# ==============================================================================
# 3. Dates d'échéance (31/01, 30/01, 29/02)
# ==============================================================================


def test_dates_echeances_31_30_et_29_fevrier() -> None:
    # 30/01 -> 28/02 -> 30/03
    assert _mois_suivant(date(2027, 1, 30), 30) == date(2027, 2, 28)
    assert _mois_suivant(date(2027, 2, 28), 30) == date(2027, 3, 30)

    # 31/01 -> 28/02 -> 31/03 -> 30/04 -> 31/05
    assert _mois_suivant(date(2027, 1, 31), 31) == date(2027, 2, 28)
    assert _mois_suivant(date(2027, 2, 28), 31) == date(2027, 3, 31)
    assert _mois_suivant(date(2027, 3, 31), 31) == date(2027, 4, 30)
    assert _mois_suivant(date(2027, 4, 30), 31) == date(2027, 5, 31)

    # Année bissextile 2028 : 31/01 -> 29/02 -> 31/03 ; ancre 29/02/2028 -> 29/03/2028 -> ... -> 28/02/2029 -> 29/03
    assert _mois_suivant(date(2028, 1, 31), 31) == date(2028, 2, 29)
    assert _mois_suivant(date(2028, 2, 29), 31) == date(2028, 3, 31)
    assert _mois_suivant(date(2028, 2, 29), 29) == date(2028, 3, 29)
    assert _mois_suivant(date(2029, 1, 29), 29) == date(2029, 2, 28)
    assert _mois_suivant(date(2029, 2, 28), 29) == date(2029, 3, 29)


# ==============================================================================
# 4. Débit nominal, montants, 0 chambre, perte de réponse, concurrence, retard
# ==============================================================================


def test_debit_nominal_chambres_vendables_et_zero_chambre(
    monkeypatch: pytest.MonkeyPatch,
    faux_stancer: FauxStancer,
) -> None:
    _configurer_plateforme(monkeypatch)
    # 12 chambres dont 2 non vendables -> 10 chambres -> 40,00 € HT / 8,00 € TVA / 48,00 € TTC
    hid, admin = _creer_hotel_libre(
        "Hôtel 12", "hotel-12", "admin@hotel12.fr", nb_chambres=10, nb_non_vendables=2
    )
    debut = datetime(2027, 1, 30, 9, 0, tzinfo=FUSEAU)
    _souscrire_et_payer(monkeypatch, faux_stancer, hid, admin, installation=False, maintenant=debut)

    # Pas encore échu le 27/02
    assert traiter_echeance(hid, date(2027, 2, 27)) is None
    assert faux_stancer.nb_debits == 0

    # Échu le 28/02/2027 (ancre 30) -> période 28/02 au 29/03, prochain débit 30/03
    pid = traiter_echeance(hid, date(2027, 2, 28), maintenant=datetime(2027, 2, 28, 8, 0, tzinfo=FUSEAU))
    assert pid is not None
    assert faux_stancer.nb_debits == 1

    p = _dernier_paiement(hid)
    assert p.statut == StatutPaiementAbonnement.paye
    assert p.nb_chambres == 10
    assert p.montant_ht_centimes == 10 * PRIX_CHAMBRE_HT_CENTIMES == 4000
    assert p.montant_tva_centimes == 800
    assert p.montant_ttc_centimes == 4800
    assert p.periode_debut == date(2027, 2, 28)
    assert p.periode_fin == date(2027, 3, 29)
    assert p.numero_facture == "TEST-000001"

    abo = _lire_abo_db(hid)
    assert abo is not None
    assert abo.statut == StatutAbonnement.actif
    assert abo.prochain_debit_le == date(2027, 3, 30)

    # Hôtel avec 0 chambre vendable -> pas de ligne, pas d'appel Stancer, statut actif
    h0, admin0 = _creer_hotel_libre("Hôtel Vide", "hotel-vide", "admin@vide.fr", nb_chambres=0, nb_non_vendables=2)
    _souscrire_et_payer(monkeypatch, faux_stancer, h0, admin0, installation=False, maintenant=debut)
    assert traiter_echeance(h0, date(2027, 2, 28)) is None
    assert faux_stancer.nb_debits == 1
    abo0 = _lire_abo_db(h0)
    assert abo0 is not None
    assert abo0.statut == StatutAbonnement.actif
    assert abo0.prochain_debit_le == date(2027, 3, 30)


def test_reponse_perdue_apres_debit_un_seul_debit_et_une_facture(
    monkeypatch: pytest.MonkeyPatch,
    faux_stancer: FauxStancer,
) -> None:
    _configurer_plateforme(monkeypatch)
    hid, admin = _creer_hotel_libre("Hôtel Timeout", "hotel-timeout", "admin@timeout.fr", nb_chambres=5)
    _souscrire_et_payer(
        monkeypatch,
        faux_stancer,
        hid,
        admin,
        installation=False,
        maintenant=datetime(2027, 1, 10, 10, 0, tzinfo=FUSEAU),
    )

    # Timeout APRÈS création du débit : Stancer a débité, la réponse est perdue
    faux_stancer.programmer_panne(moment="apres", effet="timeout", methode="POST", chemin_contient="/payment_intents/")
    pid = traiter_echeance(hid, date(2027, 2, 10))
    assert pid is not None
    assert faux_stancer.nb_debits == 1

    p = _dernier_paiement(hid)
    assert p.statut == StatutPaiementAbonnement.en_cours
    assert p.intent_stancer_id is None
    assert p.numero_facture is None

    # Reprise avec le même UUID -> 409 DoublonStancer -> lecture intent -> paye, UN SEUL débit, UNE SEULE facture
    regler_paiement(hid, pid)
    assert faux_stancer.nb_debits == 1
    p_apres = _dernier_paiement(hid)
    assert p_apres.statut == StatutPaiementAbonnement.paye
    assert p_apres.intent_stancer_id is not None
    assert p_apres.numero_facture == "TEST-000001"

    # Second passage idempotent -> rien de plus
    regler_paiement(hid, pid)
    assert faux_stancer.nb_debits == 1
    assert _dernier_paiement(hid).numero_facture == "TEST-000001"


def test_deux_passages_simultanes_un_seul_debit(
    monkeypatch: pytest.MonkeyPatch,
    faux_stancer: FauxStancer,
) -> None:
    _configurer_plateforme(monkeypatch)
    hid, admin = _creer_hotel_libre("Hôtel Concurrent", "hotel-conc", "admin@conc.fr", nb_chambres=6)
    _souscrire_et_payer(
        monkeypatch,
        faux_stancer,
        hid,
        admin,
        installation=False,
        maintenant=datetime(2027, 1, 10, 10, 0, tzinfo=FUSEAU),
    )

    barriere = threading.Barrier(2)
    erreurs: list[Exception] = []

    def _travailleur() -> None:
        try:
            barriere.wait(timeout=5)
            traiter_echeance(hid, date(2027, 2, 10))
        except Exception as err:  # noqa: BLE001
            erreurs.append(err)

    t1 = threading.Thread(target=_travailleur)
    t2 = threading.Thread(target=_travailleur)
    t1.start()
    t2.start()
    t1.join(timeout=15)
    t2.join(timeout=15)

    assert erreurs == []
    assert faux_stancer.nb_debits == 1
    with contexte_hotel(hid), get_session(hid) as session:
        mensualites = session.exec(
            select(PaiementAbonnement).where(PaiementAbonnement.type_paiement == TypePaiementAbonnement.mensualite)
        ).all()
        assert len(mensualites) == 1
        assert mensualites[0].statut == StatutPaiementAbonnement.paye
        assert mensualites[0].numero_facture == "TEST-000001"


def test_retard_trois_mois_une_seule_mensualite(
    monkeypatch: pytest.MonkeyPatch,
    faux_stancer: FauxStancer,
) -> None:
    _configurer_plateforme(monkeypatch)
    hid, admin = _creer_hotel_libre("Hôtel Retard", "hotel-retard", "admin@retard.fr", nb_chambres=4)
    _souscrire_et_payer(
        monkeypatch,
        faux_stancer,
        hid,
        admin,
        installation=False,
        maintenant=datetime(2027, 1, 15, 10, 0, tzinfo=FUSEAU),
    )

    # 3 mois plus tard : 20/05/2027 -> une seule mensualité (15/05 au 14/06), prochain débit 15/06
    traiter_echeance(hid, date(2027, 5, 20))
    assert faux_stancer.nb_debits == 1
    p = _dernier_paiement(hid)
    assert p.periode_debut == date(2027, 5, 15)
    assert p.periode_fin == date(2027, 6, 14)
    abo = _lire_abo_db(hid)
    assert abo is not None and abo.prochain_debit_le == date(2027, 6, 15)


# ==============================================================================
# 5. Refus, alerte unique, liaison intacte, paiement par lien nouvelle carte, 24h
# ==============================================================================


def test_refus_une_alerte_liaison_intacte_puis_paiement_autre_carte(
    monkeypatch: pytest.MonkeyPatch,
    faux_stancer: FauxStancer,
    emails_envoyes: list[dict[str, object]],
) -> None:
    _configurer_plateforme(monkeypatch)
    hid, admin = _creer_hotel_libre("Hôtel Refus", "hotel-refus", "admin@refus.fr", nb_chambres=5)
    _, carte1 = _souscrire_et_payer(
        monkeypatch,
        faux_stancer,
        hid,
        admin,
        installation=False,
        maintenant=datetime(2027, 1, 10, 10, 0, tzinfo=FUSEAU),
    )

    # Simuler une liaison Channel Manager déjà active pour vérifier qu'elle n'est pas coupée
    with get_session_globale() as session:
        hotel = session.get(Hotel, hid)
        assert hotel is not None
        hotel.wubook_liaison = LiaisonWubook.compte_adherent
        hotel.wubook_acode = "AC123"
        hotel.wubook_lcode = "123456"
        session.add(hotel)
        session.commit()

    faux_stancer.definir_comportement_carte(carte1, "refus", code_reponse="51")
    pid = traiter_echeance(hid, date(2027, 2, 10))
    assert pid is not None
    assert faux_stancer.nb_debits == 1

    p = _dernier_paiement(hid)
    assert p.statut == StatutPaiementAbonnement.refuse
    assert p.code_reponse == "51"
    assert p.url_paiement is not None
    assert p.numero_facture is None

    abo = _lire_abo_db(hid)
    assert abo is not None and abo.statut == StatutAbonnement.impaye

    # Liaison Channel Manager intacte
    with get_session_globale() as session:
        hotel = session.get(Hotel, hid)
        assert hotel is not None and hotel.wubook_liaison == LiaisonWubook.compte_adherent

    # Exactement 1 e-mail à l'hôtel + 1 alerte super-admin
    assert len(emails_envoyes) == 2
    destinataires = {e["destinataire"] for e in emails_envoyes}
    assert destinataires == {"jean.dupont@hotel-des-pins.fr", "super@plateforme.fr"}

    # Passage de la boucle -> aucune relance de débit, aucune nouvelle alerte
    _traiter_tous_hotels(aujourd_hui=date(2027, 2, 11))
    assert faux_stancer.nb_debits == 1
    assert len(emails_envoyes) == 2

    # Le client paie par le lien avec une NOUVELLE carte (last4=9999)
    assert p.intent_stancer_id is not None
    nouvelle_carte = faux_stancer.payer_page(p.intent_stancer_id, last4="9999", mois=6, annee=2031)
    assert nouvelle_carte is not None and nouvelle_carte != carte1

    assert verifier_impayes(hid) == 1
    abo_apres = _lire_abo_db(hid)
    assert abo_apres is not None
    assert abo_apres.statut == StatutAbonnement.actif
    assert abo_apres.carte_stancer_id == nouvelle_carte
    assert abo_apres.carte_derniers_chiffres == "9999"
    assert abo_apres.carte_expiration == "06/2031"
    p_apres = _dernier_paiement(hid)
    assert p_apres.statut == StatutPaiementAbonnement.paye
    assert p_apres.numero_facture == "TEST-000001"


def test_refus_stancer_carte_supprimee_et_paiements_en_attente_24h(
    monkeypatch: pytest.MonkeyPatch,
    faux_stancer: FauxStancer,
    emails_envoyes: list[dict[str, object]],
) -> None:
    _configurer_plateforme(monkeypatch)
    h1, admin1 = _creer_hotel_libre("Hôtel Suppr", "hotel-suppr", "admin@suppr.fr", nb_chambres=3)
    _, carte1 = _souscrire_et_payer(
        monkeypatch,
        faux_stancer,
        h1,
        admin1,
        installation=False,
        maintenant=datetime(2027, 1, 10, 10, 0, tzinfo=FUSEAU),
    )
    faux_stancer.supprimer_carte(carte1)

    # Carte supprimée -> RefusStancer(404) -> crée une page de paiement avec le même uuid -> statut refuse + url
    pid1 = traiter_echeance(h1, date(2027, 2, 10))
    assert pid1 is not None
    p1 = _dernier_paiement(h1)
    assert p1.statut == StatutPaiementAbonnement.refuse
    assert p1.url_paiement is not None and p1.intent_stancer_id is not None

    # Paiements mixtes [refused, to_capture] (ordre quelconque) -> reste en_cours, alerte 24h UNE fois
    h2, admin2 = _creer_hotel_libre("Hôtel Mixte", "hotel-mixte", "admin@mixte.fr", nb_chambres=3)
    _, carte2 = _souscrire_et_payer(
        monkeypatch,
        faux_stancer,
        h2,
        admin2,
        installation=False,
        maintenant=datetime(2027, 1, 10, 10, 0, tzinfo=FUSEAU),
    )
    faux_stancer.definir_comportement_carte(carte2, "refus_puis_en_attente")
    t0 = datetime(2027, 2, 10, 8, 0, tzinfo=UTC)
    pid2 = traiter_echeance(h2, date(2027, 2, 10), maintenant=t0)
    assert pid2 is not None
    p2 = _dernier_paiement(h2)
    assert p2.statut == StatutPaiementAbonnement.en_cours

    # Forcer cree_le à t0 et passer > 24h -> 1 seule alerte super-admin, reste en_cours
    with contexte_hotel(h2), get_session(h2) as session:
        p_db = session.get(PaiementAbonnement, pid2)
        assert p_db is not None
        p_db.cree_le = t0
        session.add(p_db)
        session.commit()

    emails_envoyes.clear()
    regler_paiement(h2, pid2, maintenant=t0 + timedelta(hours=25))
    regler_paiement(h2, pid2, maintenant=t0 + timedelta(hours=26))
    assert _dernier_paiement(h2).statut == StatutPaiementAbonnement.en_cours
    assert len(emails_envoyes) == 1
    assert "plus de 24 h" in str(emails_envoyes[0]["sujet"])


# ==============================================================================
# 6. Remboursement installation après 2e mensualité, réponse perdue, résiliation
# ==============================================================================


def test_remboursement_apres_deux_mensualites_reponse_perdue_et_resilie(
    monkeypatch: pytest.MonkeyPatch,
    faux_stancer: FauxStancer,
) -> None:
    _configurer_plateforme(monkeypatch)
    hid, admin = _creer_hotel_libre("Hôtel Remb", "hotel-remb", "admin@remb.fr", nb_chambres=5)
    _souscrire_et_payer(
        monkeypatch, faux_stancer, hid, admin, installation=True, maintenant=datetime(2027, 1, 10, 10, 0, tzinfo=FUSEAU)
    )
    install = _dernier_paiement(hid)
    assert install.numero_facture == "TEST-000001"

    # 1re mensualité -> pas encore remboursé
    traiter_echeance(hid, date(2027, 2, 10))
    assert traiter_remboursement_installation(hid) is False
    assert faux_stancer.nb_remboursements == 0

    # 2e mensualité -> puis résiliation juste avant le remboursement
    traiter_echeance(hid, date(2027, 3, 10))
    _connecter_admin(monkeypatch, admin)
    with contexte_hotel(hid):
        resilier()

    # Réponse perdue APRÈS remboursement chez Stancer
    faux_stancer.programmer_panne(moment="apres", effet="timeout", methode="POST", chemin_contient="/refund")
    assert traiter_remboursement_installation(hid) is False
    assert faux_stancer.nb_remboursements == 1

    with contexte_hotel(hid), get_session(hid) as session:
        inst = session.get(PaiementAbonnement, install.id)
        assert inst is not None
        assert inst.statut == StatutPaiementAbonnement.paye
        assert inst.remboursement_demande_le is not None
        assert inst.rembourse_le is None

    # Reprise -> lit lire_remboursements d'abord -> finalise SANS rappeler rembourser() !
    assert traiter_remboursement_installation(hid) is True
    assert faux_stancer.nb_remboursements == 1

    with contexte_hotel(hid), get_session(hid) as session:
        inst = session.get(PaiementAbonnement, install.id)
        assert inst is not None
        assert inst.statut == StatutPaiementAbonnement.rembourse
        assert inst.rembourse_le is not None
        assert inst.remboursement_stancer_id is not None
        # Suite continue sans trou : TEST-000001 (install), TEST-000002 (m1), TEST-000003 (m2), TEST-000004 (avoir)
        assert inst.numero_avoir == "TEST-000004"

    # Second passage -> jamais deux fois
    assert traiter_remboursement_installation(hid) is False
    assert faux_stancer.nb_remboursements == 1


# ==============================================================================
# 7. Résiliation en essai / attente carte et reprise avant / après fin_service
# ==============================================================================


def test_resiliation_essai_attente_et_reprise_avant_apres(
    monkeypatch: pytest.MonkeyPatch,
    faux_stancer: FauxStancer,
    emails_envoyes: list[dict[str, object]],
) -> None:
    _configurer_plateforme(monkeypatch)

    # 1) Résiliation en_attente_carte -> annule la page et supprime la ligne d'abonnement
    h_att, admin_att = _creer_hotel_libre("Hôtel Attente", "hotel-att", "admin@att.fr")
    _connecter_admin(monkeypatch, admin_att)
    with contexte_hotel(h_att):
        souscrire(_coordonnees_valides(), installation=False, cgv_acceptees=True)
        p_att = _dernier_paiement(h_att)
        assert p_att.intent_stancer_id is not None
        resilier()
    assert faux_stancer.intent_statut(p_att.intent_stancer_id) == "canceled"
    assert _lire_abo_db(h_att) is None
    assert a_un_abonnement(h_att) is False

    # 2) Résiliation en essai -> aucun débit à l'échéance, alerte super-admin sur liaison Channel Manager
    hid, admin = _creer_hotel_libre("Hôtel Résil", "hotel-resil", "admin@resil.fr", nb_chambres=5)
    _souscrire_et_payer(
        monkeypatch,
        faux_stancer,
        hid,
        admin,
        installation=False,
        maintenant=datetime(2027, 1, 10, 10, 0, tzinfo=FUSEAU),
    )
    emails_envoyes.clear()
    _connecter_admin(monkeypatch, admin)
    with contexte_hotel(hid):
        resilier()
    abo = _lire_abo_db(hid)
    assert abo is not None
    assert abo.statut == StatutAbonnement.resilie
    assert abo.fin_service_le == date(2027, 2, 10)
    assert abo.prochain_debit_le is None
    assert len(emails_envoyes) == 1
    assert "la liaison Channel Manager n'est pas coupée" in str(emails_envoyes[0]["texte"])

    # Échéance le 10/02 -> aucun débit !
    assert traiter_echeance(hid, date(2027, 2, 10)) is None
    assert faux_stancer.nb_debits == 0

    # 3) Reprise AVANT fin_service_le (le 20/01, encore en essai) -> reprend essai, pas de débit immédiat
    monkeypatch.setattr(abonnements, "_aujourd_hui_paris", lambda: date(2027, 1, 20))
    with contexte_hotel(hid):
        reprendre(cgv_acceptees=True)
    abo_av = _lire_abo_db(hid)
    assert abo_av is not None
    assert abo_av.statut == StatutAbonnement.essai
    assert abo_av.prochain_debit_le == date(2027, 2, 10)
    assert abo_av.fin_service_le is None
    assert faux_stancer.nb_debits == 0

    # 4) Re-résilier puis reprendre APRÈS fin_service_le (le 25/02) -> débit immédiat, pas de nouvel essai
    with contexte_hotel(hid):
        resilier()
    monkeypatch.setattr(abonnements, "_aujourd_hui_paris", lambda: date(2027, 2, 25))
    with contexte_hotel(hid):
        reprendre(cgv_acceptees=True)
    abo_ap = _lire_abo_db(hid)
    assert abo_ap is not None
    assert abo_ap.statut == StatutAbonnement.actif
    assert abo_ap.jour_echeance == 25
    assert abo_ap.prochain_debit_le == date(2027, 3, 25)
    assert faux_stancer.nb_debits == 1


# ==============================================================================
# 8. Hôtel désactivé, clé test en prod, clé prod hors prod, test->réel, changement compte
# ==============================================================================


def test_hotel_desactive_cles_prod_test_et_changement_mode_ou_compte(
    monkeypatch: pytest.MonkeyPatch,
    faux_stancer: FauxStancer,
) -> None:
    sa_user = _configurer_plateforme(monkeypatch, cle=_CLE_TEST_1)

    # Hôtel désactivé -> aucun débit
    h_off, admin_off = _creer_hotel_libre("Hôtel Off", "hotel-off", "admin@off.fr", nb_chambres=5)
    _souscrire_et_payer(
        monkeypatch,
        faux_stancer,
        h_off,
        admin_off,
        installation=False,
        maintenant=datetime(2027, 1, 10, 10, 0, tzinfo=FUSEAU),
    )
    with get_session_globale() as session:
        hotel = session.get(Hotel, h_off)
        assert hotel is not None
        hotel.actif = False
        session.add(hotel)
        session.commit()
    _traiter_tous_hotels(aujourd_hui=date(2027, 2, 10))
    assert faux_stancer.nb_debits == 0

    # Clé de test utilisable même en APP_ENV=prod (mode test)
    h_ok, admin_ok = _creer_hotel_libre("Hôtel Mode", "hotel-mode", "admin@mode.fr", nb_chambres=4)
    monkeypatch.setenv("APP_ENV", "prod")
    monkeypatch.setenv("APP_PUBLIC_URL", "https://app.mareceptionniste.fr")
    monkeypatch.setattr(compte_stancer, "envoi_emails_possible", lambda: True)
    _souscrire_et_payer(
        monkeypatch,
        faux_stancer,
        h_ok,
        admin_ok,
        installation=False,
        maintenant=datetime(2027, 1, 10, 10, 0, tzinfo=FUSEAU),
    )
    traiter_echeance(h_ok, date(2027, 2, 10))
    assert faux_stancer.nb_debits == 1
    assert _dernier_paiement(h_ok).numero_facture == "TEST-000001"

    # Résilier les deux hôtels pour pouvoir changer de clé (test -> réel en prod)
    _connecter_admin(monkeypatch, admin_ok)
    with contexte_hotel(h_ok):
        resilier()
    with contexte_hotel(h_off), get_session(h_off) as session:
        abo_off = session.get(Abonnement, h_off)
        assert abo_off is not None
        abo_off.statut = StatutAbonnement.resilie
        session.add(abo_off)
        session.commit()

    monkeypatch.setattr(administration, "current_user", lambda: sa_user)
    enregistrer_cle_stancer(_CLE_PROD_1, mot_de_passe_super_admin=_MDP_SUPER)

    # Clé réelle hors production -> bloquée, boucle ne fait rien
    monkeypatch.setenv("APP_ENV", "test")
    _traiter_tous_hotels(aujourd_hui=date(2027, 3, 10))
    _connecter_admin(monkeypatch, admin_ok)
    with contexte_hotel(h_ok):
        with pytest.raises(ErreurAbonnement, match="production"):
            souscrire(_coordonnees_valides(), installation=False, cgv_acceptees=True)

    # En production : test -> réel réinitialise la ligne, garde les paiements test, suite ABO- séparée
    monkeypatch.setenv("APP_ENV", "prod")
    monkeypatch.setattr(
        comptes_wubook,
        "creer_compte_adherent_abonnement",
        lambda hid, dem: CompteCree(acode="AC999", lcode=999111, mot_de_passe="mdp-secret"),
    )
    _souscrire_et_payer(
        monkeypatch,
        faux_stancer,
        h_ok,
        admin_ok,
        installation=True,
        maintenant=datetime(2027, 3, 10, 10, 0, tzinfo=FUSEAU),
    )
    p_prod = _dernier_paiement(h_ok)
    assert p_prod.mode == ModeEnvironnementPaiement.production
    assert p_prod.compte_stancer == "acct_prod_1"
    assert p_prod.numero_facture == "ABO-000001"  # Numérotation séparée de TEST-000001 !

    with contexte_hotel(h_ok), get_session(h_ok) as session:
        tous = session.exec(select(PaiementAbonnement)).all()
        assert any(p.mode == ModeEnvironnementPaiement.test and p.numero_facture == "TEST-000001" for p in tous)
        assert any(p.mode == ModeEnvironnementPaiement.production and p.numero_facture == "ABO-000001" for p in tous)


def test_changement_compte_stancer_meme_mode_ne_lit_ni_debite_ancienne_carte(
    monkeypatch: pytest.MonkeyPatch,
    faux_stancer: FauxStancer,
) -> None:
    sa_user = _configurer_plateforme(monkeypatch, cle=_CLE_TEST_1)
    hid, admin = _creer_hotel_libre("Hôtel Compte", "hotel-compte", "admin@compte.fr", nb_chambres=5)
    _souscrire_et_payer(
        monkeypatch, faux_stancer, hid, admin, installation=True, maintenant=datetime(2027, 1, 10, 10, 0, tzinfo=FUSEAU)
    )

    # Basculer la plateforme sur acct_test_2 (même mode test) en contournant le garde-fou via résiliation
    # puis remettre artificiellement l'abonnement actif sur acct_test_1 pour prouver la défense en profondeur
    _connecter_admin(monkeypatch, admin)
    with contexte_hotel(hid):
        resilier()
    monkeypatch.setattr(administration, "current_user", lambda: sa_user)
    enregistrer_cle_stancer(_CLE_TEST_2, mot_de_passe_super_admin=_MDP_SUPER)

    with contexte_hotel(hid), get_session(hid) as session:
        abo = session.get(Abonnement, hid)
        assert abo is not None
        abo.statut = StatutAbonnement.actif
        abo.prochain_debit_le = date(2027, 2, 10)
        session.add(abo)
        session.commit()

    nb_req_avant = len(faux_stancer.requetes)
    _traiter_tous_hotels(aujourd_hui=date(2027, 2, 10))
    assert faux_stancer.nb_debits == 0
    assert faux_stancer.nb_remboursements == 0
    assert len(faux_stancer.requetes) == nb_req_avant  # Aucun appel Stancer avec l'autre clé


# ==============================================================================
# 9. Rappel de fin d'essai et panne SMTP sans effet
# ==============================================================================


def test_rappel_essai_et_panne_smtp_sans_effet(
    monkeypatch: pytest.MonkeyPatch,
    faux_stancer: FauxStancer,
) -> None:
    _configurer_plateforme(monkeypatch)
    hid, admin = _creer_hotel_libre("Hôtel Rappel", "hotel-rappel", "admin@rappel.fr", nb_chambres=5)

    # 1) Panne SMTP -> n'interrompt ni souscription ni débit
    def _smtp_en_panne(*_args, **_kwargs) -> bool:
        raise envoi_email.ErreurEnvoiEmail("SMTP HS")

    monkeypatch.setattr(abonnements_emails, "envoyer_email", _smtp_en_panne)
    _souscrire_et_payer(
        monkeypatch, faux_stancer, hid, admin, installation=True, maintenant=datetime(2027, 1, 10, 10, 0, tzinfo=FUSEAU)
    )
    assert _lire_abo_db(hid).statut == StatutAbonnement.essai  # type: ignore[union-attr]

    # 2) Sans SMTP (envoyer_email retourne False) -> rappel_essai_envoye_le NON noté
    monkeypatch.setattr(abonnements_emails, "envoyer_email", lambda *_a, **_k: False)
    assert envoyer_rappel_essai(hid, date(2027, 2, 6)) is False  # J-4 : trop tôt
    assert envoyer_rappel_essai(hid, date(2027, 2, 7)) is False  # J-3 mais SMTP absent
    assert _lire_abo_db(hid).rappel_essai_envoye_le is None  # type: ignore[union-attr]

    # 3) SMTP ok -> envoyé à J-3, noté une seule fois
    envoyes: list[str] = []

    def _smtp_ok(dest: str, sujet: str, *_a, **_k) -> bool:
        envoyes.append(sujet)
        return True

    monkeypatch.setattr(abonnements_emails, "envoyer_email", _smtp_ok)
    assert envoyer_rappel_essai(hid, date(2027, 2, 7)) is True
    assert _lire_abo_db(hid).rappel_essai_envoye_le is not None  # type: ignore[union-attr]
    assert envoyer_rappel_essai(hid, date(2027, 2, 8)) is False
    assert len(envoyes) == 1


# ==============================================================================
# 10. Activation Channel Manager (test, succès, doublon, incertaine, interrompue, manuelle)
# ==============================================================================


def test_activation_channel_manager_tous_les_cas(
    monkeypatch: pytest.MonkeyPatch,
    faux_stancer: FauxStancer,
    emails_envoyes: list[dict[str, object]],
) -> None:
    sa_user = _configurer_plateforme(monkeypatch, cle=_CLE_TEST_1)

    # Cas 1 : Mode test -> a_verifier sans AUCUN appel réseau
    appels_wubook: list[int] = []
    monkeypatch.setattr(
        comptes_wubook,
        "creer_compte_adherent_abonnement",
        lambda hid, dem: appels_wubook.append(hid) or CompteCree(acode="AC1", lcode=111, mot_de_passe="mdp"),
    )
    h_test, admin_test = _creer_hotel_libre("Hôtel Test CM", "hotel-test-cm", "admin@testcm.fr")
    _souscrire_et_payer(monkeypatch, faux_stancer, h_test, admin_test, installation=False)
    abo_t = _lire_abo_db(h_test)
    assert abo_t is not None
    assert abo_t.activation == ActivationChannelManager.a_verifier
    assert "Mode test" in (abo_t.activation_message or "")
    assert appels_wubook == []

    # Passer en production avec clé réelle pour tester la création réelle (mockée)
    with contexte_hotel(h_test), get_session(h_test) as session:
        a = session.get(Abonnement, h_test)
        assert a is not None
        a.statut = StatutAbonnement.resilie
        session.add(a)
        session.commit()
    monkeypatch.setenv("APP_ENV", "prod")
    monkeypatch.setenv("APP_PUBLIC_URL", "https://app.mareceptionniste.fr")
    monkeypatch.setattr(compte_stancer, "envoi_emails_possible", lambda: True)
    monkeypatch.setattr(administration, "current_user", lambda: sa_user)
    enregistrer_cle_stancer(_CLE_PROD_1, mot_de_passe_super_admin=_MDP_SUPER)

    # Cas 2 : Succès en production -> active
    h_ok, admin_ok = _creer_hotel_libre("Hôtel CM OK", "hotel-cm-ok", "admin@cmok.fr")
    _souscrire_et_payer(monkeypatch, faux_stancer, h_ok, admin_ok, installation=False)
    assert appels_wubook == [h_ok]
    assert _lire_abo_db(h_ok).activation == ActivationChannelManager.active  # type: ignore[union-attr]

    # Cas 3 : Doublon (CompteWubookSimilaire) -> a_verifier + alerte, jamais relancé
    nb_appels_doublon = 0

    def _doublon(_hid, _dem):
        nonlocal nb_appels_doublon
        nb_appels_doublon += 1
        raise CompteWubookSimilaire(
            [CompteWired(code="AC_OLD", email="jean.dupont@hotel-des-pins.fr", etablissements=())]
        )

    monkeypatch.setattr(comptes_wubook, "creer_compte_adherent_abonnement", _doublon)
    h_dup, admin_dup = _creer_hotel_libre("Hôtel CM Dup", "hotel-cm-dup", "admin@cmdup.fr")
    emails_envoyes.clear()
    _souscrire_et_payer(monkeypatch, faux_stancer, h_dup, admin_dup, installation=False)
    assert _lire_abo_db(h_dup).activation == ActivationChannelManager.a_verifier  # type: ignore[union-attr]
    assert len(emails_envoyes) == 1
    activer_channel_manager(h_dup)
    assert nb_appels_doublon == 1  # Jamais relancé automatiquement !

    # Cas 4 : Relié à la main après a_verifier -> repasse active
    with get_session_globale() as session:
        hotel_dup = session.get(Hotel, h_dup)
        assert hotel_dup is not None
        hotel_dup.wubook_liaison = LiaisonWubook.compte_adherent
        hotel_dup.wubook_acode = "AC_OLD"
        hotel_dup.wubook_lcode = "777888"
        session.add(hotel_dup)
        session.commit()
    activer_channel_manager(h_dup)
    assert _lire_abo_db(h_dup).activation == ActivationChannelManager.active  # type: ignore[union-attr]

    # Cas 5 : CreationIncertaine -> a_verifier + alerte, jamais relancé
    nb_appels_inc = 0

    def _incertaine(_hid, _dem):
        nonlocal nb_appels_inc
        nb_appels_inc += 1
        raise CreationIncertaine("Création incertaine")

    monkeypatch.setattr(comptes_wubook, "creer_compte_adherent_abonnement", _incertaine)
    h_inc, admin_inc = _creer_hotel_libre("Hôtel CM Inc", "hotel-cm-inc", "admin@cminc.fr")
    emails_envoyes.clear()
    _souscrire_et_payer(monkeypatch, faux_stancer, h_inc, admin_inc, installation=False)
    assert _lire_abo_db(h_inc).activation == ActivationChannelManager.a_verifier  # type: ignore[union-attr]
    assert len(emails_envoyes) == 1
    activer_channel_manager(h_inc)
    assert nb_appels_inc == 1

    # Cas 6 : Interrompue (en_cours > 15 min) -> a_verifier + alerte
    t_debut = datetime(2027, 4, 1, 10, 0, tzinfo=UTC)
    with contexte_hotel(h_inc), get_session(h_inc) as session:
        abo = session.get(Abonnement, h_inc)
        assert abo is not None
        abo.activation = ActivationChannelManager.en_cours
        abo.activation_le = t_debut
        session.add(abo)
        session.commit()
    emails_envoyes.clear()
    activer_channel_manager(h_inc, maintenant=t_debut + timedelta(minutes=16))
    abo_inter = _lire_abo_db(h_inc)
    assert abo_inter is not None
    assert abo_inter.activation == ActivationChannelManager.a_verifier
    assert "interrompue" in (abo_inter.activation_message or "")
    assert len(emails_envoyes) == 1


# ==============================================================================
# 11. Isolation entre deux hôtels, vues super-admin et PDF archivé / empreinte
# ==============================================================================


def test_isolation_deux_hotels_vues_admin_et_pdf_archive(
    monkeypatch: pytest.MonkeyPatch,
    faux_stancer: FauxStancer,
) -> None:
    sa_user = _configurer_plateforme(monkeypatch)
    h1, admin1 = _creer_hotel_libre("Hôtel Un", "hotel-un", "admin@un.fr", nb_chambres=5)
    h2, admin2 = _creer_hotel_libre("Hôtel Deux", "hotel-deux", "admin@deux.fr", nb_chambres=8)

    _souscrire_et_payer(monkeypatch, faux_stancer, h1, admin1, installation=True)
    _souscrire_et_payer(monkeypatch, faux_stancer, h2, admin2, installation=False)

    assert a_un_abonnement(h1) is True
    assert a_un_abonnement(h2) is True

    p1 = _dernier_paiement(h1)
    assert p1.numero_facture == "TEST-000001"

    # Hôtel 2 ne peut pas lire la facture de Hôtel 1
    _connecter_admin(monkeypatch, admin2)
    with contexte_hotel(h2):
        vue2 = lire_abonnement()
        assert vue2.installation_demandee is False
        assert vue2.paiements == ()
        with pytest.raises(PdfIndisponible):
            generer_facture(p1.uuid)

    # Vues super-admin : refusées à un admin d'hôtel, autorisées au super-admin
    monkeypatch.setattr(administration, "current_user", lambda: admin1)
    with pytest.raises(AccesSuperAdminRefuse):
        resumer_abonnements()
    with pytest.raises(AccesSuperAdminRefuse):
        lire_abonnement_admin(h1)
    with pytest.raises(AccesSuperAdminRefuse):
        generer_facture_admin(h1, p1.uuid)

    monkeypatch.setattr(administration, "current_user", lambda: sa_user)
    resumes = resumer_abonnements()
    assert set(resumes.keys()) == {h1, h2}
    assert resumes[h1].installation_a_faire is True
    assert resumes[h2].installation_a_faire is False
    vue1_sa = lire_abonnement_admin(h1)
    assert vue1_sa.nb_chambres == 5
    assert vue1_sa.mensualite_ht_centimes == 2000
    assert vue1_sa.mensualite_ttc_centimes == 2400

    # PDF archivé et relu avec vérification d'empreinte sha256 (sans appeler LibreOffice)
    appels_pdf = 0

    def _faux_pdf(facture: abonnement_pdf.FactureAbonnementPdf) -> bytes:
        nonlocal appels_pdf
        appels_pdf += 1
        return f"%PDF-1.4\n{facture.numero}\n".encode()

    monkeypatch.setattr(abonnement_pdf, "generer_pdf_facture_abonnement", _faux_pdf)

    _connecter_admin(monkeypatch, admin1)
    with contexte_hotel(h1):
        archive1 = generer_facture(p1.uuid)
        assert archive1.nom == "facture-TEST-000001.pdf"
        assert archive1.contenu.startswith(b"%PDF-1.4")
        assert "/abonnement/facture-TEST-000001.pdf" in archive1.cle
        assert appels_pdf == 1

        # Relecture depuis l'archive sans régénération
        archive2 = generer_facture(p1.uuid)
        assert archive2 == archive1
        assert appels_pdf == 1

        # Super-admin relit la même archive
        archive_sa = generer_facture_admin(h1, p1.uuid)
        assert archive_sa == archive1

        # Archive modifiée -> refusée
        stockage.obtenir_stockage().ecrire(archive1.cle, b"%PDF-1.4\nMODIFIE\n", content_type="application/pdf")
        with pytest.raises(PdfIndisponible, match="modifié"):
            generer_facture(p1.uuid)

        # Archive supprimée -> refusée, pas réécrite
        stockage.obtenir_stockage().supprimer(archive1.cle)
        with pytest.raises(PdfIndisponible, match="absente"):
            generer_facture(p1.uuid)
        assert appels_pdf == 1


def test_cas_limites_avoir_pdf_carte_absente_resiliation_en_cours_et_401(
    monkeypatch: pytest.MonkeyPatch,
    faux_stancer: FauxStancer,
    emails_envoyes: list[dict[str, object]],
) -> None:
    _configurer_plateforme(monkeypatch)

    # 1) Carte absente sur intent -> n'active pas l'essai, 1 alerte ; carte illisible -> garde carte_id, last4 vide
    h_sans, admin_sans = _creer_hotel_libre("Hôtel Sans Carte", "hotel-sc", "admin@sc.fr", nb_chambres=3)
    _connecter_admin(monkeypatch, admin_sans)
    with contexte_hotel(h_sans):
        souscrire(_coordonnees_valides(), installation=False, cgv_acceptees=True)
    p_sc = _dernier_paiement(h_sans)
    assert p_sc.intent_stancer_id is not None
    faux_stancer.payer_page(p_sc.intent_stancer_id, sans_carte=True)
    emails_envoyes.clear()
    assert verifier_souscription(h_sans) is False
    assert _lire_abo_db(h_sans).statut == StatutAbonnement.en_attente_carte  # type: ignore[union-attr]
    assert len(emails_envoyes) == 1

    h_ill, admin_ill = _creer_hotel_libre("Hôtel Carte Illisible", "hotel-ci", "admin@ci.fr", nb_chambres=3)
    _connecter_admin(monkeypatch, admin_ill)
    with contexte_hotel(h_ill):
        souscrire(_coordonnees_valides(), installation=False, cgv_acceptees=True)
    p_ci = _dernier_paiement(h_ill)
    assert p_ci.intent_stancer_id is not None
    cid_ill = faux_stancer.payer_page(p_ci.intent_stancer_id, carte_illisible=True)
    assert verifier_souscription(h_ill) is True
    abo_ci = _lire_abo_db(h_ill)
    assert abo_ci is not None
    assert abo_ci.statut == StatutAbonnement.essai
    assert abo_ci.carte_stancer_id == cid_ill
    assert abo_ci.carte_derniers_chiffres is None

    # 2) Mensualité en_cours + résiliation + 401 puis reprise -> payée sans écraser resilie
    h_r, admin_r = _creer_hotel_libre("Hôtel Résil EnCours", "hotel-rec", "admin@rec.fr", nb_chambres=4)
    _souscrire_et_payer(
        monkeypatch,
        faux_stancer,
        h_r,
        admin_r,
        installation=True,
        maintenant=datetime(2027, 1, 10, 10, 0, tzinfo=FUSEAU),
    )
    install = _dernier_paiement(h_r)

    # 1re mensualité normale
    traiter_echeance(h_r, date(2027, 2, 10))
    # 2e mensualité avec panne 401 -> reste en_cours + alerte super-admin
    emails_envoyes.clear()
    faux_stancer.programmer_panne(moment="avant", effet="401", methode="POST", chemin_contient="/payment_intents/")
    pid2 = traiter_echeance(h_r, date(2027, 3, 10))
    assert pid2 is not None
    assert _dernier_paiement(h_r).statut == StatutPaiementAbonnement.en_cours
    assert len(emails_envoyes) == 1

    # Résiliation pendant que la 2e mensualité est en_cours
    _connecter_admin(monkeypatch, admin_r)
    with contexte_hotel(h_r):
        resilier()
    assert _lire_abo_db(h_r).statut == StatutAbonnement.resilie  # type: ignore[union-attr]

    # Règlement de la 2e mensualité -> payée mais abonnement reste resilie
    regler_paiement(h_r, pid2)
    assert _dernier_paiement(h_r).statut == StatutPaiementAbonnement.paye
    assert _lire_abo_db(h_r).statut == StatutAbonnement.resilie  # type: ignore[union-attr]

    # RefusStancer sur remboursement (sans remboursement existant) -> message + alerte une seule fois
    emails_envoyes.clear()
    faux_stancer.programmer_panne(moment="avant", effet="409_refus", methode="POST", chemin_contient="/refund")
    assert traiter_remboursement_installation(h_r) is False
    assert len(emails_envoyes) == 1
    faux_stancer.programmer_panne(moment="avant", effet="409_refus", methode="POST", chemin_contient="/refund")
    assert traiter_remboursement_installation(h_r) is False
    assert len(emails_envoyes) == 1  # Pas d'alerte en double

    # Remboursement réussi ensuite + génération PDF d'avoir archivé + champ rembourse_le sur LignePaiement
    date_remb = datetime(2027, 4, 5, 11, 0, tzinfo=FUSEAU)
    assert traiter_remboursement_installation(h_r, maintenant=date_remb) is True
    monkeypatch.setattr(
        abonnement_pdf,
        "generer_pdf_facture_abonnement",
        lambda f: f"%PDF-1.4\nAVOIR-{f.numero}\n".encode(),
    )
    _connecter_admin(monkeypatch, admin_r)
    with contexte_hotel(h_r):
        vue_r = lire_abonnement()
        ligne_install = next(lg for lg in vue_r.paiements if lg.uuid == install.uuid)
        assert ligne_install.rembourse_le == date(2027, 4, 5)
        lignes_mens = [lg for lg in vue_r.paiements if lg.type_paiement == TypePaiementAbonnement.mensualite]
        assert all(lg.rembourse_le is None for lg in lignes_mens)
        avoir_pdf = generer_facture(install.uuid, avoir=True)
    assert avoir_pdf.nom.startswith("avoir-TEST-")
    assert avoir_pdf.contenu.startswith(b"%PDF-1.4\nAVOIR-")


# ==============================================================================
# 12. Correctifs revue architecte (remboursement en échec, page régul, activation, vue autre clé)
# ==============================================================================


def test_remboursement_en_echec_direct_et_reprise_sans_boucle(
    monkeypatch: pytest.MonkeyPatch,
    faux_stancer: FauxStancer,
    emails_envoyes: list[dict[str, object]],
) -> None:
    _configurer_plateforme(monkeypatch)
    hid, admin = _creer_hotel_libre("Hôtel Remb Échec", "hotel-remb-echec", "admin@rembechec.fr", nb_chambres=5)
    _souscrire_et_payer(
        monkeypatch,
        faux_stancer,
        hid,
        admin,
        installation=True,
        maintenant=datetime(2027, 1, 10, 10, 0, tzinfo=FUSEAU),
    )
    install = _dernier_paiement(hid)
    traiter_echeance(hid, date(2027, 2, 10))
    traiter_echeance(hid, date(2027, 3, 10))

    # 1a : rembourser() renvoie un statut d'échec ("failed") -> pas de passage à rembourse ni d'avoir, 1 alerte
    faux_stancer.definir_statut_remboursement("failed")
    emails_envoyes.clear()
    assert traiter_remboursement_installation(hid) is False
    assert faux_stancer.nb_remboursements == 1
    assert len(emails_envoyes) == 1
    assert "en échec" in str(emails_envoyes[0]["sujet"])

    with contexte_hotel(hid), get_session(hid) as session:
        inst = session.get(PaiementAbonnement, install.id)
        assert inst is not None
        assert inst.statut == StatutPaiementAbonnement.paye
        assert inst.numero_avoir is None
        assert inst.rembourse_le is None

    # 1b : passes suivantes -> lire_remboursements voit l'échec -> aucun nouvel appel à rembourser(), 0 alerte de plus
    assert traiter_remboursement_installation(hid) is False
    assert traiter_remboursement_installation(hid) is False
    assert faux_stancer.nb_remboursements == 1
    assert len(emails_envoyes) == 1

    # Variante 1b : réponse perdue APRÈS un remboursement "not_honored" -> reprise alerte 1 fois, sans rappeler
    h2, admin2 = _creer_hotel_libre("Hôtel Remb Perdu", "hotel-remb-perdu", "admin@rembperdu.fr", nb_chambres=5)
    _souscrire_et_payer(
        monkeypatch,
        faux_stancer,
        h2,
        admin2,
        installation=True,
        maintenant=datetime(2027, 1, 10, 10, 0, tzinfo=FUSEAU),
    )
    traiter_echeance(h2, date(2027, 2, 10))
    traiter_echeance(h2, date(2027, 3, 10))
    faux_stancer.definir_statut_remboursement("not_honored")
    faux_stancer.programmer_panne(moment="apres", effet="timeout", methode="POST", chemin_contient="/refund")
    emails_envoyes.clear()
    assert traiter_remboursement_installation(h2) is False
    assert faux_stancer.nb_remboursements == 2
    assert len(emails_envoyes) == 0

    assert traiter_remboursement_installation(h2) is False
    assert traiter_remboursement_installation(h2) is False
    assert faux_stancer.nb_remboursements == 2
    assert len(emails_envoyes) == 1


def test_refus_stancer_page_regularisation_panne_puis_reprise_et_doublon_captured(
    monkeypatch: pytest.MonkeyPatch,
    faux_stancer: FauxStancer,
    emails_envoyes: list[dict[str, object]],
) -> None:
    _configurer_plateforme(monkeypatch)

    # 2a : carte supprimée (RefusStancer) + panne lors de creer_page_paiement -> reste en_cours, 0 e-mail ;
    # puis passe suivante -> passe à refuse avec intent + url, 1 seul e-mail hôtel + 1 alerte super-admin
    h1, admin1 = _creer_hotel_libre("Hôtel Régul 2a", "hotel-regul-2a", "admin@regul2a.fr", nb_chambres=4)
    _, carte1 = _souscrire_et_payer(
        monkeypatch,
        faux_stancer,
        h1,
        admin1,
        installation=False,
        maintenant=datetime(2027, 1, 10, 10, 0, tzinfo=FUSEAU),
    )
    faux_stancer.supprimer_carte(carte1)
    faux_stancer.programmer_panne(
        moment="avant",
        effet="500",
        methode="POST",
        chemin_contient="/payment_intents/",
        sans_carte_uniquement=True,
    )
    emails_envoyes.clear()
    pid1 = traiter_echeance(h1, date(2027, 2, 10), maintenant=datetime(2027, 2, 10, 9, 0, tzinfo=UTC))
    assert pid1 is not None
    p1 = _dernier_paiement(h1)
    assert p1.statut == StatutPaiementAbonnement.en_cours
    assert p1.intent_stancer_id is None
    assert len(emails_envoyes) == 0

    # Passe suivante sans panne -> crée la page, passe à refuse avec lien, 1 e-mail hôtel + 1 alerte
    regler_paiement(h1, pid1, maintenant=datetime(2027, 2, 10, 9, 15, tzinfo=UTC))
    p1_apres = _dernier_paiement(h1)
    assert p1_apres.statut == StatutPaiementAbonnement.refuse
    assert p1_apres.intent_stancer_id is not None
    assert p1_apres.url_paiement is not None
    emails_hotel = [e for e in emails_envoyes if e["destinataire"] == "jean.dupont@hotel-des-pins.fr"]
    assert len(emails_hotel) == 1

    # 2b : carte supprimée + page créée mais réponse perdue + client paie -> DoublonStancer -> captured -> paye !
    h2, admin2 = _creer_hotel_libre("Hôtel Régul 2b", "hotel-regul-2b", "admin@regul2b.fr", nb_chambres=4)
    _, carte2 = _souscrire_et_payer(
        monkeypatch,
        faux_stancer,
        h2,
        admin2,
        installation=False,
        maintenant=datetime(2027, 1, 10, 10, 0, tzinfo=FUSEAU),
    )
    faux_stancer.supprimer_carte(carte2)
    faux_stancer.programmer_panne(
        moment="apres",
        effet="timeout",
        methode="POST",
        chemin_contient="/payment_intents/",
        sans_carte_uniquement=True,
    )
    emails_envoyes.clear()
    pid2 = traiter_echeance(h2, date(2027, 2, 10), maintenant=datetime(2027, 2, 10, 9, 0, tzinfo=UTC))
    assert pid2 is not None
    p2 = _dernier_paiement(h2)
    assert p2.statut == StatutPaiementAbonnement.en_cours
    assert p2.intent_stancer_id is None
    assert len(emails_envoyes) == 0

    # Le client paie la page créée sur Stancer avant la passe suivante
    intent_cree = faux_stancer.intent_par_unique_id(p2.uuid)
    assert intent_cree is not None
    faux_stancer.payer_page(intent_cree, last4="8888")

    # Passe suivante : debiter_carte -> RefusStancer -> creer_page_paiement -> DoublonStancer -> lire_intent -> captured
    regler_paiement(h2, pid2, maintenant=datetime(2027, 2, 10, 9, 15, tzinfo=UTC))
    p2_apres = _dernier_paiement(h2)
    assert p2_apres.statut == StatutPaiementAbonnement.paye
    assert p2_apres.intent_stancer_id == intent_cree
    assert p2_apres.numero_facture is not None
    assert len(emails_envoyes) == 0  # Aucun e-mail de refus ni d'alerte !
    assert _lire_abo_db(h2).statut == StatutAbonnement.actif  # type: ignore[union-attr]


def test_activation_ignoree_si_resilie_puis_activee_apres_reprise(
    monkeypatch: pytest.MonkeyPatch,
    faux_stancer: FauxStancer,
) -> None:
    monkeypatch.setenv("APP_ENV", "prod")
    monkeypatch.setenv("APP_PUBLIC_URL", "https://app.mareceptionniste.fr")
    monkeypatch.setattr(compte_stancer, "envoi_emails_possible", lambda: True)
    _configurer_plateforme(monkeypatch, cle=_CLE_PROD_1)

    appels_cm: list[int] = []
    monkeypatch.setattr(
        comptes_wubook,
        "creer_compte_adherent_abonnement",
        lambda hid, dem: appels_cm.append(hid) or CompteCree(acode="AC555", lcode=555000, mot_de_passe="mdp"),
    )

    hid, admin = _creer_hotel_libre("Hôtel Résil CM", "hotel-resil-cm", "admin@resilcm.fr", nb_chambres=5)
    _souscrire_et_payer(
        monkeypatch,
        faux_stancer,
        hid,
        admin,
        installation=False,
        maintenant=datetime(2027, 1, 10, 10, 0, tzinfo=FUSEAU),
    )
    appels_cm.clear()

    # Remettre l'activation à a_faire puis résilier
    with contexte_hotel(hid), get_session(hid) as session:
        abo = session.get(Abonnement, hid)
        assert abo is not None
        abo.activation = ActivationChannelManager.a_faire
        session.add(abo)
        session.commit()
    with get_session_globale() as session:
        hotel = session.get(Hotel, hid)
        assert hotel is not None
        hotel.wubook_liaison = LiaisonWubook.aucune
        hotel.wubook_acode = None
        hotel.wubook_lcode = None
        session.add(hotel)
        session.commit()

    _connecter_admin(monkeypatch, admin)
    with contexte_hotel(hid):
        resilier()

    # Résilié avec activation a_faire -> aucun appel Channel Manager !
    activer_channel_manager(hid)
    assert appels_cm == []
    assert _lire_abo_db(hid).activation == ActivationChannelManager.a_faire  # type: ignore[union-attr]

    # Après reprise avant fin_service_le -> la passe suivante active normalement
    monkeypatch.setattr(abonnements, "_aujourd_hui_paris", lambda: date(2027, 1, 20))
    with contexte_hotel(hid):
        reprendre(cgv_acceptees=True)
    activer_channel_manager(hid)
    assert appels_cm == [hid]
    assert _lire_abo_db(hid).activation == ActivationChannelManager.active  # type: ignore[union-attr]


def test_vue_ancien_abonnement_autre_cle_retourne_statut_none_et_permet_souscrire(
    monkeypatch: pytest.MonkeyPatch,
    faux_stancer: FauxStancer,
) -> None:
    sa_user = _configurer_plateforme(monkeypatch, cle=_CLE_TEST_1)
    hid, admin = _creer_hotel_libre("Hôtel Bascule", "hotel-bascule", "admin@bascule.fr", nb_chambres=5)
    _souscrire_et_payer(
        monkeypatch,
        faux_stancer,
        hid,
        admin,
        installation=True,
        maintenant=datetime(2027, 1, 10, 10, 0, tzinfo=FUSEAU),
    )

    _connecter_admin(monkeypatch, admin)
    with contexte_hotel(hid):
        resilier()

    # Bascule vers clé réelle en production
    monkeypatch.setenv("APP_ENV", "prod")
    monkeypatch.setenv("APP_PUBLIC_URL", "https://app.mareceptionniste.fr")
    monkeypatch.setattr(compte_stancer, "envoi_emails_possible", lambda: True)
    monkeypatch.setattr(administration, "current_user", lambda: sa_user)
    enregistrer_cle_stancer(_CLE_PROD_1, mot_de_passe_super_admin=_MDP_SUPER)

    # La vue indique "aucun abonnement" (statut None, mode plateforme = production), tout en gardant les paiements test
    with contexte_hotel(hid):
        vue = lire_abonnement()
        assert vue.statut is None
        assert vue.mode == ModeEnvironnementPaiement.production
        assert vue.ouverte is True
        assert vue.installation_demandee is False
        assert len(vue.paiements) == 1
        assert vue.paiements[0].numero_facture == "TEST-000001"

        # Et la souscription est possible immédiatement (réinitialise la ligne)
        url = souscrire(_coordonnees_valides(), installation=False, cgv_acceptees=True)
        assert url.startswith("https://payment.stancer.com/pi_")
        vue_apres = lire_abonnement()
        assert vue_apres.statut == StatutAbonnement.en_attente_carte
        assert vue_apres.mode == ModeEnvironnementPaiement.production


