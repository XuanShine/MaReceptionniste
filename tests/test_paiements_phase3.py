from __future__ import annotations

import base64
import hashlib
import hmac
import json
import socket
import time
from datetime import date
from email import message_from_bytes, policy

import httpx
import pytest
from sqlmodel import select

from ma_receptionniste import db, email_hotel
from ma_receptionniste.administration import creer_hotel_avec_admin
from ma_receptionniste.auth import register_user
from ma_receptionniste.chiffrement import chiffrer_secret
from ma_receptionniste.email_hotel import CompteEmailIndisponible
from ma_receptionniste.facturation import format_euros
from ma_receptionniste.models import (
    CompteEmail,
    FournisseurEmail,
    FournisseurPaiement,
    Historique,
    Hotel,
    LienPaiement,
    ModeEnvironnementPaiement,
    StatutCompteEmail,
    StatutLienPaiement,
    TypeModeleEmailPaiement,
    TypeOperationPaiement,
    User,
)
from ma_receptionniste.paiements import (
    AccesPaiementAdminRefuse,
    ErreurPaiement,
    ModeleEmailPaiementInvalide,
    annuler_lien_paiement,
    capturer_preautorisation,
    creer_configuration_paiement,
    creer_lien_paiement,
    enregistrer_modele_email_paiement,
    envoyer_confirmation_paiement_par_email,
    envoyer_lien_paiement_par_email,
    generer_qrcode_lien_svg,
    generer_qrcode_url_svg,
    liberer_preautorisation,
    lire_lien_paiement,
    lire_modele_email_paiement,
    lister_modeles_email_paiement,
    partage,
    preparer_brouillon_email_paiement,
    preparer_contenu_email_paiement,
    reconcilier_retour_public,
    reinitialiser_modele_email_paiement,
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
    enregistrer_fiche,
)
from ma_receptionniste.tenant import contexte_hotel

_MDP = "PaiementsPhase3!2026"
_CLE_TEST = "sk_test_51PHASE300000000000000000001234"
_WH_SECRET = "whsec_phase3_secret_1234567890abcdef"


class _FauxSMTP:
    def __init__(self, messages: list[object], *, echouer: bool = False) -> None:
        self._messages = messages
        self._echouer = echouer

    def __enter__(self) -> _FauxSMTP:
        return self

    def __exit__(self, *args) -> None:
        return None

    def ehlo(self) -> None:
        return None

    def starttls(self, *, context=None) -> None:
        return None

    def login(self, user: str, password: str) -> None:
        if self._echouer:
            raise RuntimeError("SMTP indisponible")

    def send_message(self, message) -> None:
        if self._echouer:
            raise RuntimeError("SMTP indisponible")
        self._messages.append(message)


def _patch_smtp(monkeypatch: pytest.MonkeyPatch, *, echouer: bool = False) -> list[object]:
    messages: list[object] = []

    def dns_public(host: str, port: int, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    monkeypatch.setattr(email_hotel.socket, "getaddrinfo", dns_public)
    monkeypatch.setattr(
        email_hotel.smtplib,
        "SMTP_SSL",
        lambda host, port, timeout=None, context=None: _FauxSMTP(messages, echouer=echouer),
    )
    monkeypatch.setattr(
        email_hotel.smtplib,
        "SMTP",
        lambda host, port, timeout=None: _FauxSMTP(messages, echouer=echouer),
    )
    return messages


def _connecter_smtp_hotel(hotel_id: int, adresse: str = "reception@hotel-panorama.fr") -> None:
    with db.get_session(hotel_id) as session:
        session.add(
            CompteEmail(
                hotel_id=hotel_id,
                fournisseur=FournisseurEmail.smtp,
                statut=StatutCompteEmail.actif,
                adresse_email=adresse,
                nom_expediteur="Hôtel Panorama",
                smtp_host="smtp.example.org",
                smtp_port=465,
                smtp_security="ssl",
                smtp_user=adresse,
                smtp_password_chiffre=chiffrer_secret("mot-de-passe-smtp"),
            )
        )
        session.commit()


def _signer_stripe(payload_brut: bytes, secret: str = _WH_SECRET) -> str:
    ts = int(time.time())
    sig = hmac.new(secret.encode("utf-8"), f"{ts}.".encode() + payload_brut, hashlib.sha256).hexdigest()
    return f"t={ts},v1={sig}"


def _creer_admin_et_employe(hotel_id: int, suffixe: str = "a") -> tuple[User, User]:
    with db.get_session(hotel_id) as session:
        admin = register_user(
            session,
            f"admin-p3-{suffixe}@hotel-panorama.fr",
            f"Admin P3 {suffixe}",
            _MDP,
            hotel_id=hotel_id,
            est_admin=True,
        )
        employe = register_user(
            session,
            f"rec-p3-{suffixe}@hotel-panorama.fr",
            f"Réception P3 {suffixe}",
            _MDP,
            hotel_id=hotel_id,
            est_admin=False,
        )
        session.refresh(admin)
        session.refresh(employe)
        session.expunge(admin)
        session.expunge(employe)
        return admin, employe


def _configurer_stripe_et_resa(
    hotel_id: int,
    admin: User,
    monkeypatch: pytest.MonkeyPatch,
    *,
    suffixe: str = "1",
    email_client: str | None = "client@example.com",
    email_occupant: str | None = None,
    nom_client: str = "Alice Martin",
) -> tuple[str, str, int]:
    monkeypatch.setattr(cfg_mod, "current_user", lambda: admin)
    monkeypatch.setattr(partage, "_exiger_admin_hotel", lambda: (admin, hotel_id))
    monkeypatch.setenv("APP_PUBLIC_URL", "https://reception.hotel-panorama.fr")
    with contexte_hotel(hotel_id):
        cfg = creer_configuration_paiement(
            fournisseur=FournisseurPaiement.stripe,
            nom=f"Stripe P3 {suffixe}",
            mode_environnement=ModeEnvironnementPaiement.test,
            mode_paiement_code="carte",
            cle_secrete=_CLE_TEST,
            webhook_secret=_WH_SECRET,
            tester_connexion=False,
        )
        type_id = creer_type_chambre(f"Suite {suffixe}")
        chambre_id = creer_chambre(f"30{suffixe}", 1, type_chambre_id=type_id)
        client_id = creer_client(nom_client, email=email_client)
        res_id = creer_reservation(client_id)
        ajouter_sejour(res_id, chambre_id, date(2026, 12, 24), date(2026, 12, 26), prix_nuit_centimes=11000)
        if email_occupant is not None:
            enregistrer_fiche(res_id, admin.id, {"email_occupant": email_occupant})
    with db.get_session_globale() as session_g:
        hotel = session_g.get(Hotel, hotel_id)
        assert hotel is not None
        hotel_uuid = hotel.uuid
    return hotel_uuid, cfg.uuid, res_id


def test_modeles_email_paiement_validation_droits_et_rls(
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin_a, employe_a = _creer_admin_et_employe(hotel_defaut_id, "mod")
    creation_b = creer_hotel_avec_admin(
        nom="Hôtel Azur P3",
        slug="hotel-azur-p3",
        admin_email="admin@hotel-azur-p3.fr",
        admin_nom="Admin Azur",
        admin_mot_de_passe=_MDP,
        verifier_droits=False,
    )
    hotel_b = creation_b.hotel.id
    assert hotel_b is not None

    # 4 modèles par défaut disponibles.
    modeles_def = lister_modeles_email_paiement()
    assert [m.type_modele for m in modeles_def] == [
        TypeModeleEmailPaiement.lien_paiement,
        TypeModeleEmailPaiement.preautorisation,
        TypeModeleEmailPaiement.relance_paiement,
        TypeModeleEmailPaiement.confirmation_paiement,
    ]
    assert all(not m.personnalise for m in modeles_def)

    # Employé non-admin refusé.
    monkeypatch.setattr(cfg_mod, "current_user", lambda: employe_a)
    with pytest.raises(AccesPaiementAdminRefuse):
        enregistrer_modele_email_paiement(TypeModeleEmailPaiement.lien_paiement, "Objet", "Message")
    with pytest.raises(AccesPaiementAdminRefuse):
        reinitialiser_modele_email_paiement(TypeModeleEmailPaiement.lien_paiement)

    # Passe en admin.
    monkeypatch.setattr(cfg_mod, "current_user", lambda: admin_a)

    # Validations strictes.
    with pytest.raises(ModeleEmailPaiementInvalide, match="objet et le message"):
        enregistrer_modele_email_paiement(TypeModeleEmailPaiement.lien_paiement, " ", "Bonjour")
    with pytest.raises(ModeleEmailPaiementInvalide, match="seule ligne"):
        enregistrer_modele_email_paiement(TypeModeleEmailPaiement.lien_paiement, "Ligne 1\nLigne 2", "Bonjour")
    with pytest.raises(ModeleEmailPaiementInvalide, match="Variable inconnue"):
        enregistrer_modele_email_paiement(
            TypeModeleEmailPaiement.lien_paiement,
            "Objet {{ variable_inconnue }}",
            "Bonjour",
        )
    with pytest.raises(ModeleEmailPaiementInvalide, match="Entourez"):
        enregistrer_modele_email_paiement(
            TypeModeleEmailPaiement.lien_paiement,
            "Objet {{ montant",
            "Bonjour",
        )

    # Personnalisation + mise à jour + isolation RLS.
    m1 = enregistrer_modele_email_paiement(
        TypeModeleEmailPaiement.confirmation_paiement,
        "Merci {{ nom_client }} — {{ montant }}",
        "Paiement reçu le {{ date_paiement }} pour {{ motif }} ({{ dates_sejour }}).",
    )
    assert m1.personnalise is True
    assert lire_modele_email_paiement(TypeModeleEmailPaiement.confirmation_paiement).sujet == m1.sujet

    # Hôtel B voit toujours le défaut.
    with contexte_hotel(hotel_b):
        m_b = lire_modele_email_paiement(TypeModeleEmailPaiement.confirmation_paiement)
        assert m_b.personnalise is False
        assert m_b.sujet != m1.sujet

    # Réinitialisation ramène au défaut.
    m_reset = reinitialiser_modele_email_paiement(TypeModeleEmailPaiement.confirmation_paiement)
    assert m_reset.personnalise is False


def test_envoi_relance_xss_staging_et_brouillon_eml(
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin, employe = _creer_admin_et_employe(hotel_defaut_id, "env")
    _hotel_uuid, _cfg_uuid, res_id = _configurer_stripe_et_resa(
        hotel_defaut_id,
        admin,
        monkeypatch,
        email_client="client@example.com",
        email_occupant="occupant@example.com",
        nom_client="<script>alert(1)</script> Dupont",
    )
    lien = creer_lien_paiement(
        res_id,
        montant_centimes=18000,
        motif="Acompte <Noël>",
        user_id=employe.id,
    )
    lien_caution = creer_lien_paiement(
        res_id,
        montant_centimes=30000,
        motif="Caution",
        type_operation=TypeOperationPaiement.preautorisation,
        user_id=employe.id,
    )

    # Priorité email_occupant > client.email + échappement XSS HTML.
    contenu = preparer_contenu_email_paiement(lien.id)
    assert contenu.destinataire == "occupant@example.com"
    assert contenu.type_modele == TypeModeleEmailPaiement.lien_paiement
    assert contenu.est_relance is False
    assert "<script>" not in contenu.contenu_html
    assert "&lt;script&gt;" in contenu.contenu_html
    assert "&lt;Noël&gt;" in contenu.contenu_html
    assert lien.url_publique in contenu.contenu_html

    # Caution sélectionne automatiquement le modèle preautorisation.
    contenu_caution = preparer_contenu_email_paiement(lien_caution.id)
    assert contenu_caution.type_modele == TypeModeleEmailPaiement.preautorisation
    assert "Enregistrer ma caution" in contenu_caution.contenu_html

    # Refus si CompteEmail absent.
    with pytest.raises(CompteEmailIndisponible):
        envoyer_lien_paiement_par_email(lien.id, user_id=employe.id)

    # Refus confirmation dans envoyer_lien_paiement_par_email.
    with pytest.raises(ErreurPaiement, match="envoyer_confirmation_paiement_par_email"):
        envoyer_lien_paiement_par_email(
            lien.id,
            type_modele=TypeModeleEmailPaiement.confirmation_paiement,
            user_id=employe.id,
        )

    # Connexion SMTP + 1er envoi puis relance automatique.
    _connecter_smtp_hotel(hotel_defaut_id)
    messages = _patch_smtp(monkeypatch)

    res1 = envoyer_lien_paiement_par_email(lien.id, user_id=employe.id)
    assert res1.nb_envois == 1
    assert res1.type_modele == TypeModeleEmailPaiement.lien_paiement
    assert res1.destinataire == "occupant@example.com"
    assert len(messages) == 1

    lien_maj = lire_lien_paiement(lien.id)
    assert lien_maj.nb_envois == 1
    assert lien_maj.dernier_envoi_le is not None
    assert lien_maj.dernier_destinataire_email == "occupant@example.com"

    # 2e envoi -> automatiquement relance_paiement.
    res2 = envoyer_lien_paiement_par_email(
        lien.id,
        sujet="Rappel personnalisé",
        message="Petit rappel pour {{ motif }}." if False else "Petit rappel pour votre séjour.",
        user_id=employe.id,
    )
    assert res2.nb_envois == 2
    assert res2.type_modele == TypeModeleEmailPaiement.relance_paiement
    assert len(messages) == 2

    # Redirection staging vers admin hôtel.
    monkeypatch.setenv("APP_ENV", "staging")
    res_stg = envoyer_lien_paiement_par_email(lien_caution.id, user_id=employe.id)
    assert res_stg.resultat_envoi.redirige_staging is True
    assert res_stg.resultat_envoi.destinataires_effectifs == (admin.email,)
    monkeypatch.setenv("APP_ENV", "test")

    with db.get_session(hotel_defaut_id) as session:
        hist = session.exec(select(Historique).where(Historique.reservation_id == res_id)).all()
        assert any("Lien de paiement envoyé par e-mail" in h.description for h in hist)
        assert any("Relance de lien de paiement envoyée" in h.description for h in hist)
        assert any("redirigé vers" in h.description for h in hist)

    # Brouillon .eml RFC (X-Unsent: 1 + plain + html).
    nom_eml, brut_eml = preparer_brouillon_email_paiement(lien.id)
    assert nom_eml.startswith("lien-paiement-") and nom_eml.endswith(".eml")
    eml_msg = message_from_bytes(brut_eml, policy=policy.default)
    assert eml_msg["X-Unsent"] == "1"
    assert eml_msg["To"] == "occupant@example.com"
    assert eml_msg.get_body(preferencelist=("plain",)) is not None
    assert eml_msg.get_body(preferencelist=("html",)) is not None
    assert lien.url_publique in eml_msg.get_body(preferencelist=("plain",)).get_content()

    # Refus d'envoi sur lien annulé.
    annuler_lien_paiement(lien.id, user_id=employe.id)
    with pytest.raises(ErreurPaiement, match="actif et non expiré"):
        envoyer_lien_paiement_par_email(lien.id, user_id=employe.id)


def test_confirmation_paiement_auto_webhook_retour_capture_et_manuelle(
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin, employe = _creer_admin_et_employe(hotel_defaut_id, "conf")
    hotel_uuid, cfg_uuid, res_id = _configurer_stripe_et_resa(hotel_defaut_id, admin, monkeypatch, suffixe="2")
    _connecter_smtp_hotel(hotel_defaut_id)
    messages = _patch_smtp(monkeypatch)

    lien_wh = creer_lien_paiement(res_id, montant_centimes=12000, motif="Acompte WH", user_id=employe.id)
    lien_ret = creer_lien_paiement(res_id, montant_centimes=9000, motif="Acompte Retour", user_id=employe.id)
    lien_pre = creer_lien_paiement(
        res_id,
        montant_centimes=20000,
        motif="Caution",
        type_operation=TypeOperationPaiement.preautorisation,
        user_id=employe.id,
    )
    lien_lib = creer_lien_paiement(
        res_id,
        montant_centimes=15000,
        motif="Caution libérée",
        type_operation=TypeOperationPaiement.preautorisation,
        user_id=employe.id,
    )

    # 1) Refus confirmation manuelle sur lien non payé.
    with pytest.raises(ErreurPaiement, match="paiement confirmé"):
        envoyer_confirmation_paiement_par_email(lien_wh.id, user_id=employe.id)

    # 2) Webhook encaissement -> 1 seul e-mail auto même si rejoué ou payment_intent.succeeded ensuite.
    p_wh = json.dumps(
        {
            "id": "evt_conf_1",
            "type": "checkout.session.completed",
            "data": {
                "object": {
                    "id": "cs_conf_1",
                    "payment_intent": "pi_conf_1",
                    "payment_status": "paid",
                    "amount_total": 12000,
                    "currency": "eur",
                    "metadata": {"lien_uuid": lien_wh.uuid},
                }
            },
        }
    ).encode("utf-8")
    traiter_webhook_psp("stripe", hotel_uuid, cfg_uuid, p_wh, {"Stripe-Signature": _signer_stripe(p_wh)})
    traiter_webhook_psp("stripe", hotel_uuid, cfg_uuid, p_wh, {"Stripe-Signature": _signer_stripe(p_wh)})

    p_pi = json.dumps(
        {
            "id": "evt_conf_pi_1",
            "type": "payment_intent.succeeded",
            "data": {
                "object": {
                    "id": "pi_conf_1",
                    "amount_received": 12000,
                    "currency": "eur",
                    "metadata": {"lien_uuid": lien_wh.uuid},
                }
            },
        }
    ).encode("utf-8")
    traiter_webhook_psp("stripe", hotel_uuid, cfg_uuid, p_pi, {"Stripe-Signature": _signer_stripe(p_pi)})
    assert len(messages) == 1
    assert format_euros(12000) in str(messages[-1])
    assert lire_lien_paiement(lien_wh.id).nb_envois == 0

    # 3) Envoi manuel de confirmation (ne touche pas nb_envois) + brouillon .eml confirmation.
    res_man = envoyer_confirmation_paiement_par_email(lien_wh.id, user_id=employe.id)
    assert res_man.nb_envois == 0
    assert res_man.type_modele == TypeModeleEmailPaiement.confirmation_paiement
    assert len(messages) == 2
    nom_eml, brut_eml = preparer_brouillon_email_paiement(
        lien_wh.id,
        type_modele=TypeModeleEmailPaiement.confirmation_paiement,
    )
    assert nom_eml.startswith("confirmation-paiement-")
    assert b"X-Unsent: 1" in brut_eml

    # 4) Réconciliation retour -> 1 seul e-mail auto, pas de doublon au webhook suivant.
    with db.get_session(hotel_defaut_id) as session:
        brut = session.get(LienPaiement, lien_ret.id)
        assert brut is not None
        brut.psp_session_id = "cs_ret_1"
        session.commit()

    def faux_stripe(methode, url, data=None, **kwargs):
        if methode == "GET" and url.endswith("/checkout/sessions/cs_ret_1"):
            return httpx.Response(
                200,
                json={
                    "id": "cs_ret_1",
                    "payment_status": "paid",
                    "amount_total": 9000,
                    "payment_intent": {"id": "pi_ret_1", "status": "succeeded"},
                },
            )
        if url.endswith("/pi_pre_c/capture"):
            return httpx.Response(
                200,
                json={
                    "id": "pi_pre_c",
                    "latest_charge": "ch_pre_c",
                    "amount_received": int(data["amount_to_capture"]),
                    "status": "succeeded",
                },
            )
        if url.endswith("/pi_pre_l/cancel"):
            return httpx.Response(200, json={"id": "pi_pre_l", "status": "canceled"})
        return httpx.Response(404, json={})

    monkeypatch.setattr(stripe_psp.httpx, "request", faux_stripe)
    ctx = reconcilier_retour_public(lien_ret.jeton_public, "cs_ret_1")
    assert ctx is not None and ctx.statut == StatutLienPaiement.paye
    assert len(messages) == 3

    p_ret_wh = json.dumps(
        {
            "id": "evt_ret_after",
            "type": "payment_intent.succeeded",
            "data": {"object": {"id": "pi_ret_1", "amount_received": 9000, "metadata": {"lien_uuid": lien_ret.uuid}}},
        }
    ).encode("utf-8")
    traiter_webhook_psp("stripe", hotel_uuid, cfg_uuid, p_ret_wh, {"Stripe-Signature": _signer_stripe(p_ret_wh)})
    assert len(messages) == 3

    # 5) Pré-autorisation & libération -> AUCUN e-mail auto ; capture -> 1 e-mail auto.
    for uuid_l, pi_id, mnt in ((lien_pre.uuid, "pi_pre_c", 20000), (lien_lib.uuid, "pi_pre_l", 15000)):
        p_auth = json.dumps(
            {
                "id": f"evt_auth_{pi_id}",
                "type": "payment_intent.amount_capturable_updated",
                "data": {"object": {"id": pi_id, "amount_capturable": mnt, "metadata": {"lien_uuid": uuid_l}}},
            }
        ).encode("utf-8")
        traiter_webhook_psp("stripe", hotel_uuid, cfg_uuid, p_auth, {"Stripe-Signature": _signer_stripe(p_auth)})
    assert len(messages) == 3

    liberer_preautorisation(lien_lib.id, user_id=employe.id)
    assert len(messages) == 3

    capturer_preautorisation(lien_pre.id, montant_centimes=8000, user_id=employe.id)
    assert len(messages) == 4


def test_confirmation_auto_best_effort_en_cas_dechec_smtp(
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin, employe = _creer_admin_et_employe(hotel_defaut_id, "best")
    hotel_uuid, cfg_uuid, res_id = _configurer_stripe_et_resa(hotel_defaut_id, admin, monkeypatch, suffixe="3")
    _connecter_smtp_hotel(hotel_defaut_id)
    _patch_smtp(monkeypatch, echouer=True)

    lien = creer_lien_paiement(res_id, montant_centimes=7500, motif="Solde", user_id=employe.id)
    p_wh = json.dumps(
        {
            "id": "evt_best_effort",
            "type": "payment_intent.succeeded",
            "data": {"object": {"id": "pi_best", "amount_received": 7500, "metadata": {"lien_uuid": lien.uuid}}},
        }
    ).encode("utf-8")
    res = traiter_webhook_psp("stripe", hotel_uuid, cfg_uuid, p_wh, {"Stripe-Signature": _signer_stripe(p_wh)})
    assert res["statut"] == "traite"
    assert lire_lien_paiement(lien.id).statut == StatutLienPaiement.paye


def test_qrcode_svg_et_isolation_rls(
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin, employe = _creer_admin_et_employe(hotel_defaut_id, "qr")
    _hotel_uuid, _cfg_uuid, res_id = _configurer_stripe_et_resa(hotel_defaut_id, admin, monkeypatch, suffixe="4")
    lien = creer_lien_paiement(res_id, montant_centimes=6000, motif="QR test", user_id=employe.id)

    with pytest.raises(ErreurPaiement, match="obligatoire"):
        generer_qrcode_url_svg("   ")

    qr = generer_qrcode_lien_svg(lien.id)
    assert qr.url_publique == lien.url_publique
    assert qr.svg.startswith("<svg") and qr.svg.endswith("</svg>")
    assert "<path" in qr.svg
    assert qr.data_uri.startswith("data:image/svg+xml;base64,")
    decode = base64.b64decode(qr.data_uri.split(",", 1)[1]).decode("utf-8")
    assert decode == qr.svg

    creation_b = creer_hotel_avec_admin(
        nom="Hôtel B QR",
        slug="hotel-b-qr",
        admin_email="admin-b-qr@example.com",
        admin_nom="Admin B",
        admin_mot_de_passe=_MDP,
        verifier_droits=False,
    )
    with contexte_hotel(creation_b.hotel.id):
        with pytest.raises(ErreurPaiement, match="introuvable"):
            generer_qrcode_lien_svg(lien.id)
