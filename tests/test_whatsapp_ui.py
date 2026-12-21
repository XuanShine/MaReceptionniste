from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
from nicegui.testing import User
from sqlmodel import Session, select

from ma_receptionniste import db
from ma_receptionniste.auth import register_user
from ma_receptionniste.cache_redis import supprimer_cle
from ma_receptionniste.consultations import uuid_reservation
from ma_receptionniste.db import get_session, get_session_globale
from ma_receptionniste.models import (
    ConversationWhatsApp,
    DirectionMessageWhatsApp,
    Hotel,
    MessageWhatsApp,
    StatutLivraisonWhatsApp,
)
from ma_receptionniste.saisie import (
    ajouter_sejour,
    creer_chambre,
    creer_client,
    creer_reservation,
    creer_type_chambre,
)
from ma_receptionniste.stockage import obtenir_stockage
from ma_receptionniste.tenant import contexte_hotel
from ma_receptionniste.whatsapp import (
    client_dualhook as wa_client_mod,
)
from ma_receptionniste.whatsapp import (
    configurations as wa_cfg,
)
from ma_receptionniste.whatsapp import (
    definir_statut_configuration_whatsapp,
    enregistrer_configuration_whatsapp,
)

_MDP = "AdminWaUi2026!"
_PHONE_ID = "106540352242922"
_WABA_ID = "102290129340398"


async def _connecter(user: User, base, email: str, nom: str, *, est_admin: bool) -> int:
    with Session(base) as session:
        compte = register_user(session, email, nom, _MDP, est_admin=est_admin)
        session.commit()
        user_id = compte.id
    await user.open("/login")
    user.find("Email").type(email)
    user.find("Mot de passe").type(_MDP)
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)
    assert user_id is not None
    return user_id


async def test_admin_whatsapp_refuse_non_admin(user: User, base) -> None:
    await _connecter(user, base, "recep-wa@hotel-panorama.fr", "Réception", est_admin=False)
    reponse_403 = await user.http_client.get("/parametres/whatsapp", follow_redirects=True)
    assert reponse_403.status_code == 403
    assert "réservée aux administrateurs" in reponse_403.text


async def test_admin_whatsapp_configuration_et_test(
    user: User,
    base,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _connecter(user, base, "admin-wa-ui@hotel-panorama.fr", "Admin", est_admin=True)
    await user.open("/parametres/whatsapp")
    await user.should_see("Connexion WhatsApp")

    user.find(marker="wa-phone-id").type(_PHONE_ID)
    user.find(marker="wa-waba-id").type(_WABA_ID)
    user.find(marker="wa-cle-api").type("dh_live_ui_test_key_99999")
    user.find(marker="btn-enregistrer-wa").click()
    await user.should_see(marker="encart-webhook-dualhook", retries=20)
    await user.should_see("/webhooks/wa/")

    # Mock test de connexion
    orig_client = httpx.Client

    def faux_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(
            lambda req: httpx.Response(
                200,
                json={
                    "id": _PHONE_ID,
                    "display_phone_number": "+33 4 93 22 33 44",
                    "verified_name": "Hôtel Panorama",
                    "quality_rating": "GREEN",
                    "is_on_biz_app": True,
                },
            )
        )
        return orig_client(*args, **kwargs)

    monkeypatch.setattr(wa_client_mod.httpx, "Client", faux_client)
    user.find(marker="btn-tester-wa").click()
    await user.should_see("Connecté", retries=20)
    await user.should_see("+33 4 93 22 33 44")
    user.find(marker="wa-gerer-rapides").click()
    await user.should_see("Enregistrer les réponses")
    user.find("Titre").type("Arrivée")
    user.find(marker="wa-texte-rapide").type("Bienvenue à partir de 15 h.")
    user.find("Enregistrer les réponses").click()
    await user.should_see("Réponses rapides enregistrées.")
    await user.open("/parametres/whatsapp")
    user.find(marker="wa-gerer-rapides").click()
    await user.should_see("Bienvenue à partir de 15 h.")


async def test_boite_whatsapp_media_prive_et_onglet_fiche_sejour(
    user: User,
    base,
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("WHATSAPP_AUTORISER_ENVOI_HORS_PROD", "1")
    user_id = await _connecter(user, base, "admin-inbox@hotel-panorama.fr", "Admin Inbox", est_admin=True)

    with contexte_hotel(hotel_defaut_id):
        from ma_receptionniste.models import User as UserModel

        monkeypatch.setattr(
            wa_cfg,
            "current_user",
            lambda: Session(base).get(UserModel, user_id),
        )
        enregistrer_configuration_whatsapp(
            phone_number_id=_PHONE_ID,
            waba_id=_WABA_ID,
            cle_api="dh_live_inbox_test_key_1234",
            verify_token="verify-inbox-123",
        )
        definir_statut_configuration_whatsapp(True)

        wa_cfg.enregistrer_reponses_rapides({"Accueil": "Nous vous attendons"})
        type_id = creer_type_chambre("Double")
        ch_id = creer_chambre("102", 1, type_chambre_id=type_id)
        cid = creer_client("Paul Durand", telephone="06 44 55 66 77")
        rid = creer_reservation(cid)
        ajouter_sejour(rid, ch_id, date.today(), date.today() + timedelta(days=2))
        resa_uuid = uuid_reservation(rid)
        assert resa_uuid is not None

        cle_s3 = f"hotels/{hotel_defaut_id}/whatsapp/test/carte.jpg"
        obtenir_stockage().ecrire(cle_s3, b"\xff\xd8\xff\xe0", content_type="image/jpeg")

        maintenant = datetime.now(UTC)
        with get_session(hotel_defaut_id) as session:
            conv = ConversationWhatsApp(
                hotel_id=hotel_defaut_id,
                wa_id="33644556677",
                cle_contact="33644556677",
                nom_profil_whatsapp="Paul",
                client_id=cid,
                reservation_id=rid,
                dernier_message_le=maintenant,
                dernier_message_client_le=maintenant,
                dernier_apercu="Bonjour, à quelle heure est le check-in ?",
                nb_non_lus=1,
            )
            session.add(conv)
            session.flush()
            msg_in = MessageWhatsApp(
                hotel_id=hotel_defaut_id,
                conversation_id=conv.id,
                wamid="wamid.ui.in.1",
                direction=DirectionMessageWhatsApp.entrant,
                type_message="image",
                corps_texte="Bonjour, à quelle heure est le check-in ?",
                media_cle_s3=cle_s3,
                media_mime="image/jpeg",
                media_nom="carte.jpg",
                media_taille=4,
                statut_livraison=StatutLivraisonWhatsApp.recu,
                horodate_whatsapp=maintenant - timedelta(minutes=2),
            )
            session.add(msg_in)
            session.add(
                MessageWhatsApp(
                    hotel_id=hotel_defaut_id,
                    conversation_id=conv.id,
                    wamid="wamid.ui.echo.1",
                    direction=DirectionMessageWhatsApp.sortant_telephone,
                    type_message="text",
                    corps_texte="À partir de 15h !",
                    statut_livraison=StatutLivraisonWhatsApp.envoye,
                    horodate_whatsapp=maintenant - timedelta(minutes=1),
                )
            )
            session.commit()
            msg_in_id = msg_in.id

    # Route média protégée : 200 + nosniff sur le bon hôtel, 404 si inexistant
    resp_media = await user.http_client.get(f"/whatsapp/medias/{msg_in_id}")
    assert resp_media.status_code == 200
    assert resp_media.headers.get("x-content-type-options") == "nosniff"
    assert resp_media.content == b"\xff\xd8\xff\xe0"

    resp_inconnu = await user.http_client.get("/whatsapp/medias/999999")
    assert resp_inconnu.status_code == 404

    await user.open("/whatsapp")
    await user.should_see("Paul Durand", retries=20)
    await user.should_see("Bonjour, à quelle heure est le check-in ?")
    await user.should_see("Téléphone (Coexistence)")
    await user.should_see("À partir de 15h !")

    await user.should_see(marker="wa-non-lus")
    user.find(marker="wa-nouvelle").click()
    await user.should_see(marker="wa-numero")
    user.find(marker="wa-numero").type("06 44 55 66 77")
    user.find(marker="wa-continuer").click()
    await user.should_not_see(marker="wa-non-lus", retries=30)
    await user.should_not_see(marker="wa-numero")
    user.find(marker="wa-rapides").click()
    await user.should_see("Accueil")
    user.find("Accueil").click()
    await user.should_see("Nous vous attendons")

    orig_client = httpx.Client

    def faux_envoi(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(
            lambda req: httpx.Response(200, json={"messages": [{"id": "wamid.ui.out.1"}]})
        )
        return orig_client(*args, **kwargs)

    monkeypatch.setattr(wa_client_mod.httpx, "Client", faux_envoi)
    user.find(marker="wa-composer-texte").type(" avec plaisir.")
    user.find(marker="btn-wa-envoyer").click()
    await user.should_see("Nous vous attendons avec plaisir.", retries=20)

    await user.should_see(marker="wa-auteur")
    assert next(iter(user.find(marker="wa-auteur").elements)).text == "Admin Inbox"

    def api_modele(req: httpx.Request) -> httpx.Response:
        if req.method == "GET":
            modele = {
                "id": "1", "name": "bonjour", "language": "fr", "status": "APPROVED",
                "components": [{"type": "BODY", "text": "Bonjour de la réception"}],
            }
            return httpx.Response(200, json={"data": [modele]})
        assert b"33612345678" in req.content
        return httpx.Response(200, json={"messages": [{"id": "wamid.ui.template"}]})

    def client_modele(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(api_modele)
        return orig_client(*args, **kwargs)

    monkeypatch.setattr(wa_client_mod.httpx, "Client", client_modele)
    user.find(marker="wa-nouvelle").click()
    await user.should_see(marker="wa-numero")
    user.find(marker="wa-numero").type("+33 6 12 34 56 78")
    user.find(marker="wa-continuer").click()
    await user.should_see("Envoyer le modèle")
    user.find("Envoyer le modèle").click()
    await user.should_see("Modèle : bonjour", retries=30)
    await user.should_not_see(marker="wa-rapides")

    # Onglet WhatsApp dans la fiche séjour
    await user.open(f"/reservations/{resa_uuid}")
    await user.should_see(marker="onglet-whatsapp", retries=30)
    user.find(marker="onglet-whatsapp").click()
    await user.should_see(marker="fiche-wa-panneau", retries=20)
    await user.should_see(marker="btn-wa-fiche-paiement")
    await user.should_see(marker="btn-wa-fiche-pdf")
    await user.should_see(marker="wa-rapides")
    await user.should_see(marker="wa-auteur")
    await user.should_see("Nous vous attendons avec plaisir.")
    await user.should_not_see(marker="btn-wa-fiche-demarrer")


async def test_fiche_whatsapp_demarrer_conversation_vide(
    user: User,
    base,
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("WHATSAPP_AUTORISER_ENVOI_HORS_PROD", "1")
    user_id = await _connecter(user, base, "admin-demarrer@hotel-panorama.fr", "Admin Départ", est_admin=True)
    supprimer_cle(f"whatsapp:templates:{hotel_defaut_id}")

    with contexte_hotel(hotel_defaut_id):
        from ma_receptionniste.models import User as UserModel

        monkeypatch.setattr(
            wa_cfg,
            "current_user",
            lambda: Session(base).get(UserModel, user_id),
        )
        enregistrer_configuration_whatsapp(
            phone_number_id=_PHONE_ID,
            waba_id=_WABA_ID,
            cle_api="dh_live_demarrer_test_key_1234",
            verify_token="verify-demarrer-123",
        )
        definir_statut_configuration_whatsapp(True)

        type_id = creer_type_chambre("Simple")
        ch_id = creer_chambre("201", 2, type_chambre_id=type_id)

        cid1 = creer_client("Claire Martin", telephone="06 11 22 33 44")
        rid1 = creer_reservation(cid1)
        ajouter_sejour(rid1, ch_id, date.today(), date.today() + timedelta(days=1))
        uuid1 = uuid_reservation(rid1)
        assert uuid1 is not None

        cid2 = creer_client("Marc Sans Tel")
        rid2 = creer_reservation(cid2)
        ajouter_sejour(rid2, ch_id, date.today() + timedelta(days=2), date.today() + timedelta(days=3))
        uuid2 = uuid_reservation(rid2)
        assert uuid2 is not None

        cid3 = creer_client("Sophie Existant")
        rid3 = creer_reservation(cid3)
        ajouter_sejour(rid3, ch_id, date.today() + timedelta(days=4), date.today() + timedelta(days=5))
        uuid3 = uuid_reservation(rid3)
        assert uuid3 is not None

        maintenant = datetime.now(UTC)
        with get_session(hotel_defaut_id) as session:
            conv_non_liee = ConversationWhatsApp(
                hotel_id=hotel_defaut_id,
                wa_id="33688776655",
                cle_contact="33688776655",
                nom_profil_whatsapp="Sophie",
                dernier_message_le=maintenant,
                dernier_message_client_le=maintenant,
                dernier_apercu="Message existant non rattaché",
            )
            session.add(conv_non_liee)
            session.flush()
            session.add(
                MessageWhatsApp(
                    hotel_id=hotel_defaut_id,
                    conversation_id=conv_non_liee.id,
                    wamid="wamid.ui.exist.1",
                    direction=DirectionMessageWhatsApp.entrant,
                    type_message="text",
                    corps_texte="Message existant non rattaché",
                    statut_livraison=StatutLivraisonWhatsApp.recu,
                    horodate_whatsapp=maintenant,
                )
            )
            session.commit()
            conv_non_liee_id = conv_non_liee.id

    destinataires_envoyes: list[bytes] = []
    compteur = 0
    orig_client = httpx.Client

    def api_modele(req: httpx.Request) -> httpx.Response:
        nonlocal compteur
        if req.method == "GET":
            modele = {
                "id": "1",
                "name": "bienvenue",
                "language": "fr",
                "status": "APPROVED",
                "components": [{"type": "BODY", "text": "Bienvenue à l’hôtel !"}],
            }
            return httpx.Response(200, json={"data": [modele]})
        compteur += 1
        destinataires_envoyes.append(req.content)
        return httpx.Response(200, json={"messages": [{"id": f"wamid.ui.demarrer.{compteur}"}]})

    def faux_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(api_modele)
        return orig_client(*args, **kwargs)

    monkeypatch.setattr(wa_client_mod.httpx, "Client", faux_client)

    # Cas 1 : réservation avec numéro de téléphone pré-rempli
    await user.open(f"/reservations/{uuid1}")
    await user.should_see(marker="onglet-whatsapp", retries=30)
    user.find(marker="onglet-whatsapp").click()
    await user.should_see("Aucun message WhatsApp pour cette réservation.", retries=20)
    await user.should_see(marker="btn-wa-fiche-demarrer")
    user.find(marker="btn-wa-fiche-demarrer").click()
    await user.should_see(marker="fiche-wa-numero", retries=20)
    champ_num1 = next(iter(user.find(marker="fiche-wa-numero").elements))
    assert champ_num1.value == "+33 6 11 22 33 44"
    user.find(marker="fiche-wa-continuer").click()
    await user.should_see(marker="btn-wa-fiche-template-envoyer", retries=20)
    user.find(marker="btn-wa-fiche-template-envoyer").click()
    await user.should_see("Bienvenue à l’hôtel !", retries=20)
    await user.should_not_see(marker="btn-wa-fiche-demarrer")
    assert b"33611223344" in destinataires_envoyes[0]

    with contexte_hotel(hotel_defaut_id), get_session(hotel_defaut_id) as session:
        conv1 = session.exec(
            select(ConversationWhatsApp).where(ConversationWhatsApp.wa_id == "33611223344")
        ).one()
        assert conv1.reservation_id == rid1
        assert conv1.client_id == cid1

    # Cas 2 : réservation sans numéro de téléphone, validation puis saisie manuelle
    await user.open(f"/reservations/{uuid2}")
    await user.should_see(marker="onglet-whatsapp", retries=30)
    user.find(marker="onglet-whatsapp").click()
    await user.should_see(marker="btn-wa-fiche-demarrer", retries=20)
    user.find(marker="btn-wa-fiche-demarrer").click()
    await user.should_see(marker="fiche-wa-numero", retries=20)
    user.find(marker="fiche-wa-numero").type("abc")
    user.find(marker="fiche-wa-continuer").click()
    await user.should_see("Numéro WhatsApp invalide.", retries=20)
    await user.should_see(marker="fiche-wa-numero")
    user.find(marker="fiche-wa-numero").clear()
    user.find(marker="fiche-wa-numero").type("+33 6 77 88 99 00")
    user.find(marker="fiche-wa-continuer").click()
    await user.should_see(marker="btn-wa-fiche-template-envoyer", retries=20)
    user.find(marker="btn-wa-fiche-template-envoyer").click()
    await user.should_see("Bienvenue à l’hôtel !", retries=20)
    await user.should_not_see(marker="btn-wa-fiche-demarrer")
    assert b"33677889900" in destinataires_envoyes[1]

    with contexte_hotel(hotel_defaut_id), get_session(hotel_defaut_id) as session:
        conv2 = session.exec(
            select(ConversationWhatsApp).where(ConversationWhatsApp.wa_id == "33677889900")
        ).one()
        assert conv2.reservation_id == rid2
        assert conv2.client_id == cid2

    # Cas 3 : numéro correspondant à une conversation existante non rattachée
    await user.open(f"/reservations/{uuid3}")
    await user.should_see(marker="onglet-whatsapp", retries=30)
    user.find(marker="onglet-whatsapp").click()
    await user.should_see(marker="btn-wa-fiche-demarrer", retries=20)
    user.find(marker="btn-wa-fiche-demarrer").click()
    await user.should_see(marker="fiche-wa-numero", retries=20)
    user.find(marker="fiche-wa-numero").type("06 88 77 66 55")
    user.find(marker="fiche-wa-continuer").click()
    await user.should_see("Message existant non rattaché", retries=20)
    await user.should_not_see(marker="btn-wa-fiche-demarrer")
    await user.should_not_see(marker="btn-wa-fiche-template-envoyer")

    with contexte_hotel(hotel_defaut_id), get_session(hotel_defaut_id) as session:
        conv3 = session.get(ConversationWhatsApp, conv_non_liee_id)
        assert conv3 is not None
        assert conv3.reservation_id == rid3


async def test_media_prive_isolation_autre_hotel(user: User, base, hotel_defaut_id: int) -> None:
    cle_s3 = f"hotels/{hotel_defaut_id}/whatsapp/test/secret.pdf"
    obtenir_stockage().ecrire(cle_s3, b"%PDF-1.4", content_type="application/pdf")
    maintenant = datetime.now(UTC)
    with contexte_hotel(hotel_defaut_id):
        with get_session(hotel_defaut_id) as session:
            conv = ConversationWhatsApp(
                hotel_id=hotel_defaut_id,
                wa_id="33600000001",
                cle_contact="33600000001",
                dernier_message_le=maintenant,
            )
            session.add(conv)
            session.flush()
            msg = MessageWhatsApp(
                hotel_id=hotel_defaut_id,
                conversation_id=conv.id,
                wamid="wamid.ui.iso.1",
                direction=DirectionMessageWhatsApp.entrant,
                type_message="document",
                media_cle_s3=cle_s3,
                media_mime="application/pdf",
                media_nom="secret.pdf",
                media_taille=8,
                statut_livraison=StatutLivraisonWhatsApp.recu,
                horodate_whatsapp=maintenant,
            )
            session.add(msg)
            session.commit()
            msg_id = msg.id

    # Crée un second hôtel et se connecte en tant qu'admin de cet hôtel
    with get_session_globale() as session:
        hotel_b = Hotel(slug="hotel-autre", nom="Hôtel Autre", actif=True)
        session.add(hotel_b)
        session.commit()
        hotel_b_id = hotel_b.id
    with contexte_hotel(hotel_b_id):
        with get_session(hotel_b_id) as session:
            db.initialiser_donnees_hotel(session, hotel_b_id)
            register_user(session, "admin@hotel-autre.fr", "Admin Autre", _MDP, hotel_id=hotel_b_id, est_admin=True)
            session.commit()
    await user.open("/login")
    user.find("Email").type("admin@hotel-autre.fr")
    user.find("Mot de passe").type(_MDP)
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)

    resp_autre = await user.http_client.get(f"/whatsapp/medias/{msg_id}")
    assert resp_autre.status_code == 404
