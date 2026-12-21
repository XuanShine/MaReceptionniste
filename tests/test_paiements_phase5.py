from __future__ import annotations

import hashlib
import hmac
import json
import time
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
from nicegui.testing import User
from sqlmodel import Session, select

from ma_receptionniste import cache_redis, db
from ma_receptionniste.auth import logout_user, register_user
from ma_receptionniste.facturation import format_euros
from ma_receptionniste.models import (
    DemandeRemboursement,
    FournisseurPaiement,
    Hotel,
    LienPaiement,
    ModeEnvironnementPaiement,
    NotificationPaiement,
    RoleNotificationPaiement,
    StatutDemandeRemboursement,
    TypeNotificationPaiement,
    TypeOperationPaiement,
)
from ma_receptionniste.models import User as CompteUser
from ma_receptionniste.paiements import (
    charger_synthese_paiements_dashboard,
    compter_notifications_non_lues,
    creer_configuration_paiement,
    creer_lien_paiement,
    demander_remboursement,
    lister_notifications_paiement,
    marquer_notification_lue,
    marquer_toutes_notifications_lues,
    stripe_psp,
    traiter_webhook_psp,
)
from ma_receptionniste.paiements import configurations as cfg_mod
from ma_receptionniste.saisie import (
    ajouter_sejour,
    creer_chambre,
    creer_client,
    creer_reservation,
    creer_type_chambre,
)
from ma_receptionniste.tenant import contexte_hotel

_MDP = "PaiementsPhase5!2026"
_CLE_TEST = "sk_test_51PHASE500000000000000000005555"
_WH_SECRET = "whsec_phase5_secret_1234567890abcdef"


def _signer_stripe(payload_brut: bytes, secret: str = _WH_SECRET) -> str:
    horodatage = int(time.time())
    charge = f"{horodatage}.".encode() + payload_brut
    sig = hmac.new(secret.encode("utf-8"), charge, hashlib.sha256).hexdigest()
    return f"t={horodatage},v1={sig}"


def _hotel_panorama() -> tuple[int, str]:
    with db.get_session_globale() as session:
        hotel = session.exec(select(Hotel).where(Hotel.slug == "hotel-panorama")).one()
        assert hotel.id is not None
        return hotel.id, hotel.uuid


def _par_marque(user: User, marque: str):
    return next(iter(user.find(marker=marque).elements))


async def _connecter(user: User, base, email: str, nom: str, *, est_admin: bool) -> None:
    with Session(base) as session:
        register_user(session, email, nom, _MDP, est_admin=est_admin)
        session.commit()
    await user.open("/login")
    user.find("Email").type(email)
    user.find("Mot de passe").type(_MDP)
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)


def _preparer_sejour(hotel_id: int, suffixe: str) -> int:
    with contexte_hotel(hotel_id):
        type_ch = creer_type_chambre(f"Double P5 {suffixe}")
        chambre_id = creer_chambre(f"701-{hotel_id}-{suffixe}", 1, type_chambre_id=type_ch)
        client_id = creer_client(f"Client P5 {suffixe}", email=f"client-{suffixe}@example.com")
        res_id = creer_reservation(client_id)
        debut = date.today() + timedelta(days=3)
        ajouter_sejour(res_id, chambre_id, debut, debut + timedelta(days=2), prix_nuit_centimes=10000)
        return res_id


def _installer_faux_stripe(monkeypatch: pytest.MonkeyPatch) -> None:
    compteur = {"refund": 0}

    def faux_request(method: str, url: str, headers=None, params=None, data=None, timeout=None):
        if method == "POST" and url.endswith("/refunds"):
            compteur["refund"] += 1
            return httpx.Response(
                200,
                json={
                    "id": f"re_p5_{compteur['refund']}",
                    "payment_intent": data["payment_intent"],
                    "charge": "ch_p5_refund",
                    "amount": int(data["amount"]),
                    "status": "succeeded",
                },
            )
        raise AssertionError(f"Appel Stripe inattendu : {method} {url}")

    monkeypatch.setattr(stripe_psp.httpx, "request", faux_request)


def test_notifications_paiement_roles_marquage_et_isolation_rls(hotel_defaut_id: int) -> None:
    res_1 = _preparer_sejour(hotel_defaut_id, "rls-1")
    with db.get_session(hotel_defaut_id) as session:
        n_tous = NotificationPaiement(
            type_notification=TypeNotificationPaiement.paiement_recu,
            destinataire_role=RoleNotificationPaiement.tous,
            reservation_id=res_1,
            titre="Paiement reçu",
            message="100,00 € encaissés",
            montant_centimes=10000,
        )
        n_admin = NotificationPaiement(
            type_notification=TypeNotificationPaiement.remboursement_a_valider,
            destinataire_role=RoleNotificationPaiement.admin,
            reservation_id=res_1,
            titre="Remboursement à valider",
            message="20,00 € demandés",
            montant_centimes=2000,
        )
        session.add_all([n_tous, n_admin])
        session.commit()
        n_tous_id = n_tous.id
        n_admin_id = n_admin.id
    assert n_tous_id is not None and n_admin_id is not None

    # Hôtel 2 isolé via RLS.
    with db.get_session_globale() as session:
        hotel_2 = Hotel(slug="hotel-deux-p5", nom="Hôtel Deux P5", actif=True)
        session.add(hotel_2)
        session.commit()
        hotel_2_id = hotel_2.id
    assert hotel_2_id is not None
    with db.get_session(hotel_2_id) as session:
        db.initialiser_donnees_hotel(session, hotel_2_id)
        session.add(
            NotificationPaiement(
                type_notification=TypeNotificationPaiement.litige_ouvert,
                destinataire_role=RoleNotificationPaiement.admin,
                titre="Litige hôtel 2",
                message="Externe",
            )
        )
        session.commit()

    # Réceptionniste hôtel 1 : ne voit que "tous", ne peut ni lire ni marquer "admin".
    with contexte_hotel(hotel_defaut_id):
        notifs_rec = lister_notifications_paiement(est_admin=False)
        assert [n.id for n in notifs_rec] == [n_tous_id]
        assert notifs_rec[0].client_nom == "Client P5 rls-1"
        assert compter_notifications_non_lues(est_admin=False) == 1
        assert marquer_notification_lue(n_admin_id, est_admin=False) is False
        assert marquer_toutes_notifications_lues(est_admin=False) == 1
        assert compter_notifications_non_lues(est_admin=False) == 0

        # Admin hôtel 1 : l'alerte admin est toujours non lue et aucune fuite d'hôtel 2.
        assert compter_notifications_non_lues(est_admin=True) == 1
        notifs_admin = lister_notifications_paiement(est_admin=True)
        assert {n.id for n in notifs_admin} == {n_tous_id, n_admin_id}
        assert marquer_toutes_notifications_lues(est_admin=True) == 1
        assert compter_notifications_non_lues(est_admin=True) == 0

    with contexte_hotel(hotel_2_id):
        assert compter_notifications_non_lues(est_admin=True) == 1
        assert [n.titre for n in lister_notifications_paiement(est_admin=True)] == ["Litige hôtel 2"]


def test_pubsub_redis_routage_deduplication_et_diffusion_webhook(
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hotel_id, hotel_uuid = _hotel_panorama()
    assert hotel_id == hotel_defaut_id

    recus_comptes: list[tuple[int | None, int]] = []
    recus_paiements: list[tuple[int, dict]] = []

    def cb_compte(hid: int | None, uid: int) -> None:
        recus_comptes.append((hid, uid))

    def cb_paiement(hid: int, evt: dict) -> None:
        recus_paiements.append((hid, evt))

    cache_redis.enregistrer_ecoute_desactivation(cb_compte)
    cache_redis.enregistrer_ecoute_evenement_paiement(cb_paiement)
    try:
        # Déduplication de l'instance courante.
        assert (
            cache_redis._traiter_message_pubsub(
                "mr:paiements:evenement",
                json.dumps({"instance": cache_redis._INSTANCE_ID, "hotel_id": hotel_id, "evenement": {"a": 1}}),
                canal_comptes="mr:comptes:desactive",
                canal_paiements="mr:paiements:evenement",
                canal_whatsapp="mr:whatsapp:evenement",
            )
            is False
        )
        assert recus_paiements == []

        # Routage comptes:desactive et paiements:evenement depuis une autre instance.
        assert (
            cache_redis._traiter_message_pubsub(
                "mr:comptes:desactive",
                json.dumps({"instance": "autre-worker", "hotel_id": hotel_id, "user_id": 42}),
                canal_comptes="mr:comptes:desactive",
                canal_paiements="mr:paiements:evenement",
                canal_whatsapp="mr:whatsapp:evenement",
            )
            is True
        )
        assert recus_comptes == [(hotel_id, 42)]

        assert (
            cache_redis._traiter_message_pubsub(
                "mr:paiements:evenement",
                json.dumps(
                    {
                        "instance": "autre-worker",
                        "hotel_id": hotel_id,
                        "evenement": {"type_notification": "paiement_recu", "titre": "Reçu"},
                    }
                ),
                canal_comptes="mr:comptes:desactive",
                canal_paiements="mr:paiements:evenement",
                canal_whatsapp="mr:whatsapp:evenement",
            )
            is True
        )
        assert len(recus_paiements) == 1
        assert recus_paiements[0][0] == hotel_id
        assert recus_paiements[0][1]["type_notification"] == "paiement_recu"

        # Diffusion réelle depuis un webhook Stripe + proposition de remboursement.
        recus_paiements.clear()
        with db.get_session(hotel_id) as session:
            admin = register_user(session, "admin-p5-pub@example.com", "Admin P5", _MDP, est_admin=True)
            rec = register_user(session, "rec-p5-pub@example.com", "Rec P5", _MDP, est_admin=False)
            session.commit()
            session.refresh(admin)
            admin_id, rec_id = admin.id, rec.id
            session.expunge(admin)
        assert admin_id is not None and rec_id is not None

        with contexte_hotel(hotel_id):
            with monkeypatch.context():
                monkeypatch.setattr(cfg_mod, "current_user", lambda: admin)
                cfg = creer_configuration_paiement(
                    fournisseur=FournisseurPaiement.stripe,
                    nom="Stripe PubSub",
                    mode_environnement=ModeEnvironnementPaiement.test,
                    mode_paiement_code="carte",
                    cle_secrete=_CLE_TEST,
                    webhook_secret=_WH_SECRET,
                    tester_connexion=False,
                )
            res_id = _preparer_sejour(hotel_id, "pubsub")
            lien = creer_lien_paiement(
                res_id,
                montant_centimes=12000,
                motif="Séjour PubSub",
                configuration_paiement_id=cfg.id,
            )
            payload = json.dumps(
                {
                    "id": "evt_p5_pub",
                    "type": "payment_intent.succeeded",
                    "data": {
                        "object": {
                            "id": "pi_p5_pub",
                            "latest_charge": "ch_p5_pub",
                            "amount_received": 12000,
                            "currency": "eur",
                            "metadata": {"lien_uuid": lien.uuid},
                        }
                    },
                }
            ).encode("utf-8")
            traiter_webhook_psp(
                FournisseurPaiement.stripe,
                hotel_uuid,
                cfg.uuid,
                payload,
                {"Stripe-Signature": _signer_stripe(payload)},
            )
            assert any(
                hid == hotel_id
                and evt["type_notification"] == TypeNotificationPaiement.paiement_recu.value
                and evt["destinataire_role"] == RoleNotificationPaiement.tous.value
                for hid, evt in recus_paiements
            )

            recus_paiements.clear()
            demander_remboursement(
                lien.id,
                montant_centimes=3000,
                motif="Demande test",
                user_id=rec_id,
            )
            assert any(
                hid == hotel_id
                and evt["type_notification"] == TypeNotificationPaiement.remboursement_a_valider.value
                and evt["destinataire_role"] == RoleNotificationPaiement.admin.value
                for hid, evt in recus_paiements
            )
    finally:
        if cb_compte in cache_redis._ABONNES_DESACTIVATION:
            cache_redis._ABONNES_DESACTIVATION.remove(cb_compte)
        if cb_paiement in cache_redis._ABONNES_PAIEMENTS:
            cache_redis._ABONNES_PAIEMENTS.remove(cb_paiement)


async def test_ui_cloche_notifications_temps_reel_roles_et_marquage(
    user: User,
    base,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _installer_faux_stripe(monkeypatch)
    hotel_id, hotel_uuid = _hotel_panorama()

    # Préparer admin + config + lien payé ultérieurement.
    await _connecter(user, base, "admin-cloche@hotel-panorama.fr", "Admin Cloche", est_admin=True)
    with contexte_hotel(hotel_id):
        with user.client:
            cfg = creer_configuration_paiement(
                fournisseur=FournisseurPaiement.stripe,
                nom="Stripe Cloche",
                mode_environnement=ModeEnvironnementPaiement.test,
                mode_paiement_code="carte",
                cle_secrete=_CLE_TEST,
                webhook_secret=_WH_SECRET,
                tester_connexion=False,
            )
        res_id = _preparer_sejour(hotel_id, "cloche")
        lien = creer_lien_paiement(
            res_id,
            montant_centimes=15000,
            motif="Acompte cloche",
            configuration_paiement_id=cfg.id,
        )
    with user.client:
        logout_user()

    # Connecter en réceptionniste sur /dashboard.
    await _connecter(user, base, "rec-cloche@hotel-panorama.fr", "Rec Cloche", est_admin=False)
    await user.open("/dashboard")
    await user.should_see(marker="btn-notifications-paiement", retries=20)
    await user.should_not_see(marker="badge-notifications-paiement")

    # Webhook paiement reçu -> poussée temps réel (toast + pastille "1").
    payload = json.dumps(
        {
            "id": "evt_cloche_1",
            "type": "payment_intent.succeeded",
            "data": {
                "object": {
                    "id": "pi_cloche_1",
                    "latest_charge": "ch_cloche_1",
                    "amount_received": 15000,
                    "currency": "eur",
                    "metadata": {"lien_uuid": lien.uuid},
                }
            },
        }
    ).encode("utf-8")
    traiter_webhook_psp(
        FournisseurPaiement.stripe,
        hotel_uuid,
        cfg.uuid,
        payload,
        {"Stripe-Signature": _signer_stripe(payload)},
    )
    await user.should_see("Paiement en ligne reçu", retries=20)
    badge_el = _par_marque(user, "badge-notifications-paiement")
    assert badge_el.visible is True
    assert badge_el.text == "1"

    # Demande de remboursement (notification admin uniquement) -> compteur du réceptionniste reste à 1.
    with db.get_session_globale() as session:
        rec_id = session.exec(select(CompteUser.id).where(CompteUser.email == "rec-cloche@hotel-panorama.fr")).one()
    with contexte_hotel(hotel_id):
        demander_remboursement(lien.id, montant_centimes=2500, motif="Geste cloche", user_id=rec_id)
    await user.should_not_see("Demande de remboursement à valider")
    assert _par_marque(user, "badge-notifications-paiement").text == "1"

    # Ouverture du panneau notifications par le réceptionniste -> voit paiement_recu, marque lu.
    user.find(marker="btn-notifications-paiement").click()
    await user.should_see("Notifications paiements", retries=15)
    with contexte_hotel(hotel_id):
        notifs_rec = lister_notifications_paiement(est_admin=False)
        assert len(notifs_rec) == 1
        notif_paye_id = notifs_rec[0].id
    await user.should_see(marker=f"btn-lire-notif-{notif_paye_id}", retries=15)
    user.find(marker=f"btn-lire-notif-{notif_paye_id}").click()
    await user.should_not_see(marker=f"btn-lire-notif-{notif_paye_id}", retries=15)
    await user.should_not_see(marker="badge-notifications-paiement")

    # Admin voit la notification admin non lue et clique "Tout marquer comme lu".
    with user.client:
        logout_user()
    await user.open("/login")
    user.find("Email").type("admin-cloche@hotel-panorama.fr")
    user.find("Mot de passe").type(_MDP)
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)
    await user.open("/dashboard")
    badge_admin = _par_marque(user, "badge-notifications-paiement")
    assert badge_admin.visible is True
    assert badge_admin.text == "1"

    user.find(marker="btn-notifications-paiement").click()
    await user.should_see(marker="btn-notifs-tout-lire", retries=15)
    await user.should_see("Remboursement à valider", retries=15)
    user.find(marker="btn-notifs-tout-lire").click()
    await user.should_not_see(marker="btn-notifs-tout-lire", retries=15)
    await user.should_not_see(marker="badge-notifications-paiement", retries=15)
    with contexte_hotel(hotel_id):
        assert compter_notifications_non_lues(est_admin=True) == 0


async def test_ui_dashboard_remboursements_a_valider_et_bloc_paiements_en_ligne(
    user: User,
    base,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _installer_faux_stripe(monkeypatch)
    hotel_id, hotel_uuid = _hotel_panorama()

    # 1. Sans PSP actif ni liens : les cartes paiements sont absentes du dashboard.
    await _connecter(user, base, "admin-dash-p5@hotel-panorama.fr", "Admin Dash", est_admin=True)
    await user.open("/dashboard")
    await user.should_see("Alertes & Points de vigilance", retries=20)
    await user.should_not_see(marker="carte-paiements-en-ligne")
    await user.should_not_see(marker="carte-remboursements-a-valider")

    # 2. Créer PSP + lien en attente + caution expirant sous 24h + paiement reçu + litige + 2 demandes remb.
    with contexte_hotel(hotel_id):
        with user.client:
            cfg = creer_configuration_paiement(
                fournisseur=FournisseurPaiement.stripe,
                nom="Stripe Dash",
                mode_environnement=ModeEnvironnementPaiement.test,
                mode_paiement_code="carte",
                cle_secrete=_CLE_TEST,
                webhook_secret=_WH_SECRET,
                tester_connexion=False,
            )
        res_id = _preparer_sejour(hotel_id, "dash")
        creer_lien_paiement(
            res_id,
            montant_centimes=9000,
            motif="Solde en attente",
            configuration_paiement_id=cfg.id,
        )
        caution = creer_lien_paiement(
            res_id,
            montant_centimes=20000,
            motif="Caution urgente",
            type_operation=TypeOperationPaiement.preautorisation,
            configuration_paiement_id=cfg.id,
        )
        paye = creer_lien_paiement(
            res_id,
            montant_centimes=18000,
            motif="Séjour payé",
            configuration_paiement_id=cfg.id,
        )
        litige = creer_lien_paiement(
            res_id,
            montant_centimes=7500,
            motif="Séjour contesté",
            configuration_paiement_id=cfg.id,
        )

        # Autoriser la caution avec expiration < 48 h.
        exp_proche = (datetime.now(UTC) + timedelta(hours=20)).timestamp()
        p_caut = json.dumps(
            {
                "id": "evt_dash_caut",
                "type": "payment_intent.amount_capturable_updated",
                "data": {
                    "object": {
                        "id": "pi_dash_caut",
                        "amount": 20000,
                        "amount_capturable": 20000,
                        "currency": "eur",
                        "metadata": {"lien_uuid": caution.uuid},
                    }
                },
            }
        ).encode("utf-8")
        traiter_webhook_psp(
            FournisseurPaiement.stripe,
            hotel_uuid,
            cfg.uuid,
            p_caut,
            {"Stripe-Signature": _signer_stripe(p_caut)},
        )
        with db.get_session(hotel_id) as session:
            c_db = session.get(LienPaiement, caution.id)
            assert c_db is not None
            c_db.psp_capture_expire_le = datetime.fromtimestamp(exp_proche, tz=UTC)
            session.add(c_db)
            session.commit()

        # Confirmer le paiement reçu et le litige.
        for eid, pi_id, ch_id, amt, luuid in (
            ("evt_dash_pay", "pi_dash_pay", "ch_dash_pay", 18000, paye.uuid),
            ("evt_dash_lit_p", "pi_dash_lit", "ch_dash_lit", 7500, litige.uuid),
        ):
            raw = json.dumps(
                {
                    "id": eid,
                    "type": "payment_intent.succeeded",
                    "data": {
                        "object": {
                            "id": pi_id,
                            "latest_charge": ch_id,
                            "amount_received": amt,
                            "currency": "eur",
                            "metadata": {"lien_uuid": luuid},
                        }
                    },
                }
            ).encode("utf-8")
            traiter_webhook_psp(
                FournisseurPaiement.stripe,
                hotel_uuid,
                cfg.uuid,
                raw,
                {"Stripe-Signature": _signer_stripe(raw)},
            )

        p_dispute = json.dumps(
            {
                "id": "evt_dash_dispute",
                "type": "charge.dispute.created",
                "data": {"object": {"id": "dp_dash_1", "charge": "ch_dash_lit", "payment_intent": "pi_dash_lit"}},
            }
        ).encode("utf-8")
        traiter_webhook_psp(
            FournisseurPaiement.stripe,
            hotel_uuid,
            cfg.uuid,
            p_dispute,
            {"Stripe-Signature": _signer_stripe(p_dispute)},
        )

    # Créer un réceptionniste et 2 demandes de remboursement en attente.
    with Session(base) as session:
        rec = register_user(session, "rec-dash-p5@hotel-panorama.fr", "Rec Dash", _MDP, est_admin=False)
        session.commit()
        rec_id = rec.id
    assert rec_id is not None
    with contexte_hotel(hotel_id):
        dem_refus = demander_remboursement(paye.id, montant_centimes=1500, motif="Motif refus", user_id=rec_id)
        dem_valide = demander_remboursement(paye.id, montant_centimes=2500, motif="Motif validé", user_id=rec_id)
        synth_admin = charger_synthese_paiements_dashboard(est_admin=True)
        assert synth_admin.nb_liens_en_attente == 1
        assert synth_admin.nb_litiges_ouverts == 1
        assert len(synth_admin.cautions_a_capturer) == 1
        assert synth_admin.cautions_a_capturer[0].expire_bientot is True

    # 3. Admin voit les deux cartes, refuse la 1re et valide la 2e depuis /dashboard.
    await user.open("/dashboard")
    await user.should_see(marker="carte-remboursements-a-valider", retries=20)
    await user.should_see(marker="carte-paiements-en-ligne")
    await user.should_see(marker=f"badge-caution-urgente-{caution.id}")
    await user.should_see("Expire bientôt")
    await user.should_see(format_euros(9000))
    await user.should_see(format_euros(18000))

    user.find(marker=f"dashboard-btn-refuser-remb-{dem_refus.id}").click()
    await user.should_see(marker="dashboard-btn-confirmer-refus-remb", retries=15)
    _par_marque(user, "dashboard-commentaire-refus-remb").set_value("Refusé")
    user.find(marker="dashboard-btn-confirmer-refus-remb").click()
    await user.should_not_see(marker=f"dashboard-demande-remb-{dem_refus.id}", retries=15)

    await user.should_see(marker=f"dashboard-btn-valider-remb-{dem_valide.id}", retries=20)
    user.find(marker=f"dashboard-btn-valider-remb-{dem_valide.id}").click()
    await user.should_see(marker="dashboard-btn-confirmer-valider-remb", retries=15)
    _par_marque(user, "dashboard-commentaire-validation-remb").set_value("OK")
    user.find(marker="dashboard-btn-confirmer-valider-remb").click()
    await user.should_not_see(marker="carte-remboursements-a-valider", retries=15)

    with db.get_session(hotel_id) as session:
        d1 = session.get(DemandeRemboursement, dem_refus.id)
        d2 = session.get(DemandeRemboursement, dem_valide.id)
        assert d1 is not None and d1.statut == StatutDemandeRemboursement.refusee
        assert d2 is not None and d2.statut == StatutDemandeRemboursement.executee

    # 4. Réceptionniste : voit carte-paiements-en-ligne mais jamais carte-remboursements-a-valider.
    with contexte_hotel(hotel_id):
        demander_remboursement(paye.id, montant_centimes=1000, motif="Masqué rec", user_id=rec_id)
    with user.client:
        logout_user()
    await user.open("/login")
    user.find("Email").type("rec-dash-p5@hotel-panorama.fr")
    user.find("Mot de passe").type(_MDP)
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)
    await user.open("/dashboard")
    await user.should_see(marker="carte-paiements-en-ligne", retries=20)
    await user.should_not_see(marker="carte-remboursements-a-valider")
