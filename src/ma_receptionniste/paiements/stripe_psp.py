"""Adaptateur Stripe Checkout (encaissement, pré-autorisation, remboursement et webhooks)."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

import httpx

from ma_receptionniste.models import (
    FournisseurPaiement,
    ModeEnvironnementPaiement,
    TypeOperationPaiement,
)
from ma_receptionniste.paiements.base import (
    ConfigurationPaiementInvalide,
    ConnexionPSPImpossible,
    DetailRemboursementWebhook,
    EvenementPSPNormalise,
    IdentifiantsPSP,
    OperationPSPImpossible,
    RequeteSessionPaiement,
    ResultatCapturePSP,
    ResultatLiberationPSP,
    ResultatRemboursementPSP,
    ResultatTestConnexionPSP,
    SessionPaiementPSP,
    SignatureWebhookInvalide,
    TypeEvenementPSP,
    enregistrer_adaptateur,
)

URL_API_STRIPE = "https://api.stripe.com/v1"
_TIMEOUT_HTTP_SECONDES = 15.0
_LONGUEUR_MAX_ERREUR = 500


def _tronquer_message(message: str) -> str:
    propre = " ".join((message or "").splitlines()).strip()
    if len(propre) <= _LONGUEUR_MAX_ERREUR:
        return propre
    return propre[: _LONGUEUR_MAX_ERREUR - 1] + "…"


def _contient_caracteres_invalides(valeur: str) -> bool:
    return any(car.isspace() or ord(car) < 32 for car in valeur)


def _extraire_erreur_stripe(reponse: httpx.Response) -> tuple[str, str | None]:
    try:
        donnees = reponse.json()
    except ValueError:
        return f"Erreur HTTP {reponse.status_code} renvoyée par Stripe.", None
    if isinstance(donnees, dict):
        bloc = donnees.get("error")
        if isinstance(bloc, dict):
            message = str(bloc.get("message") or "").strip()
            code = str(bloc.get("code") or "").strip() or None
            if message:
                return _tronquer_message(message), code
    return f"Erreur HTTP {reponse.status_code} renvoyée par Stripe.", None


def _extraire_id(valeur: Any) -> str | None:
    if isinstance(valeur, str):
        propre = valeur.strip()
        return propre or None
    if isinstance(valeur, dict):
        brut = valeur.get("id")
        if isinstance(brut, str) and brut.strip():
            return brut.strip()
    return None


def _extraire_entier(valeur: Any) -> int | None:
    if isinstance(valeur, bool) or valeur is None:
        return None
    if isinstance(valeur, int):
        return valeur
    return None


def _extraire_datetime_epoch(valeur: Any) -> datetime | None:
    horodatage = _extraire_entier(valeur)
    if horodatage is None or horodatage <= 0:
        return None
    return datetime.fromtimestamp(horodatage, tz=UTC)


def _normaliser_metadata(brut: Any) -> dict[str, str]:
    if not isinstance(brut, dict):
        return {}
    return {str(cle): str(val) for cle, val in brut.items() if val is not None}


def _lire_header_insensible_casse(headers: Mapping[str, str], nom: str) -> str | None:
    cible = nom.lower()
    for cle, valeur in headers.items():
        if cle.lower() == cible:
            return valeur
    return None


def _parser_entete_signature_stripe(entete: str) -> tuple[int, list[str]]:
    timestamp: int | None = None
    signatures_v1: list[str] = []
    for element in entete.split(","):
        morceau = element.strip()
        if not morceau or "=" not in morceau:
            continue
        cle, valeur = morceau.split("=", 1)
        cle = cle.strip()
        valeur = valeur.strip()
        if cle == "t":
            if timestamp is not None:
                raise SignatureWebhookInvalide("En-tête Stripe-Signature invalide (horodatage dupliqué).")
            try:
                timestamp = int(valeur)
            except ValueError as erreur:
                raise SignatureWebhookInvalide("En-tête Stripe-Signature invalide (horodatage).") from erreur
        elif cle == "v1" and valeur:
            signatures_v1.append(valeur)
    if timestamp is None or not signatures_v1:
        raise SignatureWebhookInvalide("En-tête Stripe-Signature incomplet.")
    return timestamp, signatures_v1


def _extraire_nom_compte(donnees: dict[str, Any]) -> str | None:
    profil = donnees.get("business_profile")
    if isinstance(profil, dict):
        nom = str(profil.get("name") or "").strip()
        if nom:
            return nom
    settings = donnees.get("settings")
    if isinstance(settings, dict):
        dashboard = settings.get("dashboard")
        if isinstance(dashboard, dict):
            nom_dash = str(dashboard.get("display_name") or "").strip()
            if nom_dash:
                return nom_dash
    email = str(donnees.get("email") or "").strip()
    return email or None


class AdaptateurStripe:
    """Implémentation de AdaptateurPSP s'appuyant sur l'API REST Stripe."""

    fournisseur: FournisseurPaiement = FournisseurPaiement.stripe

    def valider_cles(
        self,
        mode_environnement: ModeEnvironnementPaiement,
        cle_secrete: str,
        *,
        cle_publique: str | None = None,
        webhook_secret: str | None = None,
    ) -> None:
        secrete = (cle_secrete or "").strip()
        if not secrete:
            raise ConfigurationPaiementInvalide("La clé secrète Stripe est obligatoire.")
        if _contient_caracteres_invalides(secrete):
            raise ConfigurationPaiementInvalide("La clé secrète Stripe contient des caractères invalides.")

        if mode_environnement == ModeEnvironnementPaiement.test:
            if secrete.startswith(("sk_live_", "rk_live_")):
                raise ConfigurationPaiementInvalide(
                    "Une clé live Stripe n’est pas autorisée en mode Test (utilisez sk_test_ ou rk_test_)."
                )
            if not secrete.startswith(("sk_test_", "rk_test_")):
                raise ConfigurationPaiementInvalide(
                    "En mode Test, la clé secrète Stripe doit commencer par sk_test_ ou rk_test_."
                )
        else:
            if secrete.startswith(("sk_test_", "rk_test_")):
                raise ConfigurationPaiementInvalide(
                    "Une clé test Stripe n’est pas autorisée en mode Production (utilisez sk_live_ ou rk_live_)."
                )
            if not secrete.startswith(("sk_live_", "rk_live_")):
                raise ConfigurationPaiementInvalide(
                    "En mode Production, la clé secrète Stripe doit commencer par sk_live_ ou rk_live_."
                )

        if cle_publique is not None and cle_publique.strip():
            publique = cle_publique.strip()
            if _contient_caracteres_invalides(publique):
                raise ConfigurationPaiementInvalide("La clé publique Stripe contient des caractères invalides.")
            prefixe_attendu = "pk_test_" if mode_environnement == ModeEnvironnementPaiement.test else "pk_live_"
            if not publique.startswith(prefixe_attendu):
                libelle_mode = "Test" if mode_environnement == ModeEnvironnementPaiement.test else "Production"
                raise ConfigurationPaiementInvalide(
                    f"En mode {libelle_mode}, la clé publique Stripe doit commencer par {prefixe_attendu}."
                )

        if webhook_secret is not None and webhook_secret.strip():
            secret_wh = webhook_secret.strip()
            if _contient_caracteres_invalides(secret_wh):
                raise ConfigurationPaiementInvalide("Le secret webhook Stripe contient des caractères invalides.")
            if not secret_wh.startswith("whsec_"):
                raise ConfigurationPaiementInvalide("Le secret webhook Stripe doit commencer par whsec_.")

    def _headers_requete(self, identifiants: IdentifiantsPSP, *, idempotency_key: str | None = None) -> dict[str, str]:
        headers = {"Authorization": f"Bearer {identifiants.cle_secrete}"}
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        return headers

    def _verifier_coherence_livemode(
        self,
        donnees: dict[str, Any],
        mode_environnement: ModeEnvironnementPaiement,
    ) -> bool:
        mode_attendu_live = mode_environnement == ModeEnvironnementPaiement.production
        livemode_brut = donnees.get("livemode")
        if isinstance(livemode_brut, bool):
            if livemode_brut != mode_attendu_live:
                raise ConfigurationPaiementInvalide(
                    "Incohérence entre le mode sélectionné et la clé API Stripe renvoyée par le serveur."
                )
            return livemode_brut
        return mode_attendu_live

    def _appel_stripe(
        self,
        methode: str,
        chemin: str,
        identifiants: IdentifiantsPSP,
        *,
        data: Mapping[str, str] | None = None,
        params: Mapping[str, str] | None = None,
        idempotency_key: str | None = None,
        erreur_cls: type[ConnexionPSPImpossible | OperationPSPImpossible] = OperationPSPImpossible,
    ) -> httpx.Response:
        url = f"{URL_API_STRIPE}{chemin}"
        headers = self._headers_requete(identifiants, idempotency_key=idempotency_key)
        try:
            reponse = httpx.request(
                methode,
                url,
                headers=headers,
                data=data,
                params=params,
                timeout=_TIMEOUT_HTTP_SECONDES,
            )
        except httpx.HTTPError as erreur:
            raise erreur_cls(
                _tronquer_message(f"Impossible de joindre l’API Stripe : {erreur}"),
                code="reseau",
            ) from erreur
        return reponse

    def _decoder_json_reussi(
        self,
        reponse: httpx.Response,
        *,
        erreur_cls: type[ConnexionPSPImpossible | OperationPSPImpossible],
    ) -> dict[str, Any]:
        if reponse.status_code >= 400:
            message, code = _extraire_erreur_stripe(reponse)
            if reponse.status_code == 401:
                raise erreur_cls(f"Authentification Stripe refusée : {message}", code="auth")
            raise erreur_cls(message, code=code or f"http_{reponse.status_code}")
        try:
            donnees = reponse.json()
        except ValueError as erreur:
            raise erreur_cls("Réponse Stripe invalide (JSON illisible).", code="reponse_invalide") from erreur
        if not isinstance(donnees, dict):
            raise erreur_cls("Réponse Stripe inattendue.", code="reponse_invalide")
        return donnees

    def tester_connexion(self, identifiants: IdentifiantsPSP) -> ResultatTestConnexionPSP:
        self.valider_cles(
            identifiants.mode_environnement,
            identifiants.cle_secrete,
            cle_publique=identifiants.cle_publique,
            webhook_secret=identifiants.webhook_secret,
        )
        reponse = self._appel_stripe("GET", "/account", identifiants, erreur_cls=ConnexionPSPImpossible)
        if reponse.status_code == 403:
            reponse_balance = self._appel_stripe("GET", "/balance", identifiants, erreur_cls=ConnexionPSPImpossible)
            donnees_balance = self._decoder_json_reussi(reponse_balance, erreur_cls=ConnexionPSPImpossible)
            mode_live = self._verifier_coherence_livemode(donnees_balance, identifiants.mode_environnement)
            return ResultatTestConnexionPSP(
                ok=True,
                identifiant_compte=None,
                nom_compte=None,
                mode_live=mode_live,
                detail="Connexion Stripe validée via clé restreinte (/v1/balance).",
            )
        donnees = self._decoder_json_reussi(reponse, erreur_cls=ConnexionPSPImpossible)
        mode_live = self._verifier_coherence_livemode(donnees, identifiants.mode_environnement)
        identifiant_compte = _extraire_id(donnees.get("id"))
        nom_compte = _extraire_nom_compte(donnees)
        detail = f"Compte Stripe connecté ({nom_compte})." if nom_compte else "Connexion au compte Stripe validée."
        return ResultatTestConnexionPSP(
            ok=True,
            identifiant_compte=identifiant_compte,
            nom_compte=nom_compte,
            mode_live=mode_live,
            detail=detail,
        )

    def creer_session_paiement(
        self,
        identifiants: IdentifiantsPSP,
        requete: RequeteSessionPaiement,
    ) -> SessionPaiementPSP:
        if requete.montant_centimes <= 0:
            raise OperationPSPImpossible("Le montant de la session de paiement doit être strictement positif.")
        capture_method = "manual" if requete.type_operation == TypeOperationPaiement.preautorisation else "automatic"
        formulaire: dict[str, str] = {
            "mode": "payment",
            "success_url": requete.url_succes,
            "cancel_url": requete.url_annulation,
            "client_reference_id": requete.lien_uuid,
            "line_items[0][quantity]": "1",
            "line_items[0][price_data][currency]": requete.devise.lower(),
            "line_items[0][price_data][unit_amount]": str(requete.montant_centimes),
            "line_items[0][price_data][product_data][name]": requete.motif,
            "payment_intent_data[capture_method]": capture_method,
        }
        description = (requete.description_client or "").strip()
        if description:
            formulaire["line_items[0][price_data][product_data][description]"] = description
        email = (requete.email_client or "").strip()
        if email:
            formulaire["customer_email"] = email

        metadonnees = {
            "hotel_id": str(requete.hotel_id),
            "reservation_id": str(requete.reservation_id),
            "lien_paiement_id": str(requete.lien_id),
            "lien_uuid": requete.lien_uuid,
        }
        for cle, valeur in metadonnees.items():
            formulaire[f"metadata[{cle}]"] = valeur
            formulaire[f"payment_intent_data[metadata][{cle}]"] = valeur

        reponse = self._appel_stripe(
            "POST",
            "/checkout/sessions",
            identifiants,
            data=formulaire,
            idempotency_key=requete.idempotency_key,
            erreur_cls=OperationPSPImpossible,
        )
        donnees = self._decoder_json_reussi(reponse, erreur_cls=OperationPSPImpossible)
        session_id = _extraire_id(donnees.get("id"))
        url_redirection = str(donnees.get("url") or "").strip()
        if not session_id or not url_redirection:
            raise OperationPSPImpossible("Réponse Stripe incomplète lors de la création de la session Checkout.")
        return SessionPaiementPSP(
            session_id=session_id,
            url_redirection=url_redirection,
            payment_intent_id=_extraire_id(donnees.get("payment_intent")),
            expire_le=_extraire_datetime_epoch(donnees.get("expires_at")),
        )

    def recuperer_session(self, identifiants: IdentifiantsPSP, session_id: str) -> dict[str, Any]:
        propre = (session_id or "").strip()
        if not propre:
            raise OperationPSPImpossible("Identifiant de session Stripe manquant.")
        reponse = self._appel_stripe(
            "GET",
            f"/checkout/sessions/{quote(propre, safe='')}",
            identifiants,
            params={"expand[]": "payment_intent"},
            erreur_cls=OperationPSPImpossible,
        )
        return self._decoder_json_reussi(reponse, erreur_cls=OperationPSPImpossible)

    def capturer_preautorisation(
        self,
        identifiants: IdentifiantsPSP,
        payment_intent_id: str,
        montant_centimes: int | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> ResultatCapturePSP:
        pi_id = (payment_intent_id or "").strip()
        if not pi_id:
            raise OperationPSPImpossible("Identifiant PaymentIntent Stripe manquant.")
        formulaire: dict[str, str] = {}
        if montant_centimes is not None:
            if montant_centimes <= 0:
                raise OperationPSPImpossible("Le montant à capturer doit être strictement positif.")
            formulaire["amount_to_capture"] = str(montant_centimes)

        reponse = self._appel_stripe(
            "POST",
            f"/payment_intents/{quote(pi_id, safe='')}/capture",
            identifiants,
            data=formulaire or None,
            idempotency_key=idempotency_key,
            erreur_cls=OperationPSPImpossible,
        )
        donnees = self._decoder_json_reussi(reponse, erreur_cls=OperationPSPImpossible)
        montant_capture = _extraire_entier(donnees.get("amount_received"))
        if montant_capture is None:
            montant_capture = montant_centimes or _extraire_entier(donnees.get("amount")) or 0
        return ResultatCapturePSP(
            payment_intent_id=_extraire_id(donnees.get("id")) or pi_id,
            charge_id=_extraire_id(donnees.get("latest_charge")),
            montant_capture_centimes=montant_capture,
            statut=str(donnees.get("status") or ""),
        )

    def liberer_preautorisation(
        self,
        identifiants: IdentifiantsPSP,
        payment_intent_id: str,
        *,
        idempotency_key: str | None = None,
    ) -> ResultatLiberationPSP:
        pi_id = (payment_intent_id or "").strip()
        if not pi_id:
            raise OperationPSPImpossible("Identifiant PaymentIntent Stripe manquant.")
        reponse = self._appel_stripe(
            "POST",
            f"/payment_intents/{quote(pi_id, safe='')}/cancel",
            identifiants,
            data={"cancellation_reason": "requested_by_customer"},
            idempotency_key=idempotency_key,
            erreur_cls=OperationPSPImpossible,
        )
        donnees = self._decoder_json_reussi(reponse, erreur_cls=OperationPSPImpossible)
        return ResultatLiberationPSP(
            payment_intent_id=_extraire_id(donnees.get("id")) or pi_id,
            statut=str(donnees.get("status") or ""),
        )

    def creer_remboursement(
        self,
        identifiants: IdentifiantsPSP,
        payment_intent_id: str,
        montant_centimes: int,
        *,
        motif: str | None = None,
        idempotency_key: str | None = None,
    ) -> ResultatRemboursementPSP:
        pi_id = (payment_intent_id or "").strip()
        if not pi_id:
            raise OperationPSPImpossible("Identifiant PaymentIntent Stripe manquant.")
        if montant_centimes <= 0:
            raise OperationPSPImpossible("Le montant du remboursement doit être strictement positif.")
        formulaire: dict[str, str] = {
            "payment_intent": pi_id,
            "amount": str(montant_centimes),
        }
        motif_propre = (motif or "").strip()
        if motif_propre:
            formulaire["metadata[motif]"] = motif_propre[:500]
        reponse = self._appel_stripe(
            "POST",
            "/refunds",
            identifiants,
            data=formulaire,
            idempotency_key=idempotency_key,
            erreur_cls=OperationPSPImpossible,
        )
        donnees = self._decoder_json_reussi(reponse, erreur_cls=OperationPSPImpossible)
        refund_id = _extraire_id(donnees.get("id"))
        if not refund_id:
            raise OperationPSPImpossible("Réponse Stripe incomplète lors du remboursement (identifiant manquant).")
        return ResultatRemboursementPSP(
            refund_id=refund_id,
            payment_intent_id=_extraire_id(donnees.get("payment_intent")) or pi_id,
            charge_id=_extraire_id(donnees.get("charge")),
            montant_centimes=_extraire_entier(donnees.get("amount")) or montant_centimes,
            statut=str(donnees.get("status") or ""),
        )

    def verifier_et_parser_webhook(
        self,
        payload_brut: bytes,
        headers: Mapping[str, str],
        webhook_secret: str,
        *,
        tolerance_secondes: int = 300,
        maintenant: float | None = None,
    ) -> EvenementPSPNormalise:
        secret = (webhook_secret or "").strip()
        if not secret:
            raise SignatureWebhookInvalide("Secret webhook Stripe non configuré.")
        entete = _lire_header_insensible_casse(headers, "Stripe-Signature")
        if not entete:
            raise SignatureWebhookInvalide("En-tête Stripe-Signature manquant.")
        timestamp, signatures_v1 = _parser_entete_signature_stripe(entete)
        horodatage_courant = time.time() if maintenant is None else float(maintenant)
        if abs(horodatage_courant - timestamp) > tolerance_secondes:
            raise SignatureWebhookInvalide("Signature webhook Stripe expirée.")

        charge_signee = f"{timestamp}.".encode() + payload_brut
        attendue = hmac.new(secret.encode("utf-8"), charge_signee, hashlib.sha256).hexdigest()
        if not any(hmac.compare_digest(attendue, candidate) for candidate in signatures_v1):
            raise SignatureWebhookInvalide("Signature webhook Stripe invalide.")

        try:
            evenement = json.loads(payload_brut.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as erreur:
            raise SignatureWebhookInvalide("Contenu JSON du webhook Stripe invalide.") from erreur
        if not isinstance(evenement, dict):
            raise SignatureWebhookInvalide("Contenu du webhook Stripe invalide.")

        psp_event_id = _extraire_id(evenement.get("id"))
        type_brut = str(evenement.get("type") or "").strip()
        data_bloc = evenement.get("data")
        objet = data_bloc.get("object") if isinstance(data_bloc, dict) else None
        if not psp_event_id or not type_brut or not isinstance(objet, dict):
            raise SignatureWebhookInvalide("Champs obligatoires manquants dans l’événement Stripe.")

        devise_brute = objet.get("currency")
        devise = str(devise_brute).upper() if isinstance(devise_brute, str) and devise_brute.strip() else None
        metadata = _normaliser_metadata(objet.get("metadata"))

        if type_brut == "checkout.session.completed":
            statut_paiement = str(objet.get("payment_status") or "").strip().lower()
            type_norm = (
                TypeEvenementPSP.encaissement_reussi if statut_paiement == "paid" else TypeEvenementPSP.ignore
            )
            return EvenementPSPNormalise(
                psp_event_id=psp_event_id,
                type_brut=type_brut,
                type_normalise=type_norm,
                session_id=_extraire_id(objet.get("id")),
                payment_intent_id=_extraire_id(objet.get("payment_intent")),
                montant_centimes=_extraire_entier(objet.get("amount_total")),
                devise=devise,
                metadata=metadata,
            )

        if type_brut == "payment_intent.succeeded":
            montant = _extraire_entier(objet.get("amount_received"))
            if montant is None:
                montant = _extraire_entier(objet.get("amount"))
            return EvenementPSPNormalise(
                psp_event_id=psp_event_id,
                type_brut=type_brut,
                type_normalise=TypeEvenementPSP.encaissement_reussi,
                payment_intent_id=_extraire_id(objet.get("id")),
                charge_id=_extraire_id(objet.get("latest_charge")),
                montant_centimes=montant,
                devise=devise,
                metadata=metadata,
            )

        if type_brut == "payment_intent.amount_capturable_updated":
            capturable = _extraire_entier(objet.get("amount_capturable")) or 0
            type_norm = (
                TypeEvenementPSP.preautorisation_autorisee if capturable > 0 else TypeEvenementPSP.ignore
            )
            return EvenementPSPNormalise(
                psp_event_id=psp_event_id,
                type_brut=type_brut,
                type_normalise=type_norm,
                payment_intent_id=_extraire_id(objet.get("id")),
                charge_id=_extraire_id(objet.get("latest_charge")),
                montant_centimes=capturable,
                devise=devise,
                capture_expire_le=_extraire_datetime_epoch(objet.get("capture_before")),
                metadata=metadata,
            )

        if type_brut == "payment_intent.canceled":
            return EvenementPSPNormalise(
                psp_event_id=psp_event_id,
                type_brut=type_brut,
                type_normalise=TypeEvenementPSP.preautorisation_liberee,
                payment_intent_id=_extraire_id(objet.get("id")),
                charge_id=_extraire_id(objet.get("latest_charge")),
                montant_centimes=_extraire_entier(objet.get("amount")),
                devise=devise,
                metadata=metadata,
            )

        if type_brut == "payment_intent.payment_failed":
            derniere_erreur = objet.get("last_payment_error")
            motif_echec = None
            if isinstance(derniere_erreur, dict):
                motif_echec = str(derniere_erreur.get("message") or "").strip() or None
            return EvenementPSPNormalise(
                psp_event_id=psp_event_id,
                type_brut=type_brut,
                type_normalise=TypeEvenementPSP.paiement_echoue,
                payment_intent_id=_extraire_id(objet.get("id")),
                charge_id=_extraire_id(objet.get("latest_charge")),
                montant_centimes=_extraire_entier(objet.get("amount")),
                devise=devise,
                metadata=metadata,
                motif_echec=_tronquer_message(motif_echec) if motif_echec else None,
            )

        if type_brut == "charge.refunded":
            details: list[DetailRemboursementWebhook] = []
            bloc_refunds = objet.get("refunds")
            if isinstance(bloc_refunds, dict) and isinstance(bloc_refunds.get("data"), list):
                for item in bloc_refunds["data"]:
                    if not isinstance(item, dict):
                        continue
                    rid = _extraire_id(item.get("id"))
                    montant_item = _extraire_entier(item.get("amount"))
                    if not rid or montant_item is None:
                        continue
                    meta_item = _normaliser_metadata(item.get("metadata"))
                    raison_item = str(item.get("reason")).strip() if item.get("reason") else None
                    motif_item = meta_item.get("motif") or raison_item
                    details.append(
                        DetailRemboursementWebhook(
                            refund_id=rid,
                            montant_centimes=montant_item,
                            statut=str(item.get("status") or ""),
                            motif=motif_item,
                        )
                    )
            return EvenementPSPNormalise(
                psp_event_id=psp_event_id,
                type_brut=type_brut,
                type_normalise=TypeEvenementPSP.remboursement_effectue,
                payment_intent_id=_extraire_id(objet.get("payment_intent")),
                charge_id=_extraire_id(objet.get("id")),
                montant_centimes=_extraire_entier(objet.get("amount")),
                montant_rembourse_total_centimes=_extraire_entier(objet.get("amount_refunded")),
                devise=devise,
                metadata=metadata,
                remboursements=tuple(details),
            )

        if type_brut in {"charge.dispute.created", "charge.dispute.closed"}:
            type_norm = (
                TypeEvenementPSP.litige_cree
                if type_brut == "charge.dispute.created"
                else TypeEvenementPSP.litige_ferme
            )
            raison = str(objet.get("reason") or "").strip() or None
            return EvenementPSPNormalise(
                psp_event_id=psp_event_id,
                type_brut=type_brut,
                type_normalise=type_norm,
                payment_intent_id=_extraire_id(objet.get("payment_intent")),
                charge_id=_extraire_id(objet.get("charge")),
                montant_centimes=_extraire_entier(objet.get("amount")),
                devise=devise,
                metadata=metadata,
                motif_echec=raison,
            )

        return EvenementPSPNormalise(
            psp_event_id=psp_event_id,
            type_brut=type_brut,
            type_normalise=TypeEvenementPSP.ignore,
            payment_intent_id=_extraire_id(objet.get("payment_intent")),
            charge_id=_extraire_id(objet.get("charge")),
            montant_centimes=_extraire_entier(objet.get("amount")),
            devise=devise,
            metadata=metadata,
        )


enregistrer_adaptateur(AdaptateurStripe())
