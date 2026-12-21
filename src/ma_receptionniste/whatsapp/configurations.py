"""Administration multi-tenant de la configuration WhatsApp par hôtel."""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import urlparse

import httpx
from sqlalchemy import delete
from sqlmodel import Session, select

from ma_receptionniste.auth import adhesion_utilisateur, current_user
from ma_receptionniste.chiffrement import (
    ErreurChiffrement,
    chiffrer_secret,
    dechiffrer_secret,
    est_deploiement_serveur,
)
from ma_receptionniste.db import get_session, get_session_globale
from ma_receptionniste.email_hotel import ConfigurationEmailHotelInvalide, valider_hote_reseau
from ma_receptionniste.envoi_email import ErreurConfigurationEmail, url_publique_application
from ma_receptionniste.models import (
    ConfigurationWhatsApp,
    FournisseurWhatsApp,
    RouteWebhookWhatsApp,
    StatutConfigurationWhatsApp,
    User,
)
from ma_receptionniste.tenant import exiger_hotel_id
from ma_receptionniste.whatsapp.base import (
    URL_API_DUALHOOK_DEFAUT,
    URL_API_META_CLOUD_DEFAUT,
    AccesWhatsAppAdminRefuse,
    ConfigurationWhatsAppInvalide,
    ErreurWhatsApp,
    hash_token_webhook,
)
from ma_receptionniste.whatsapp.client_dualhook import ClientDualhookWhatsApp

PREFIXE_ROUTE_WEBHOOK_WHATSAPP = "/webhooks/wa/"
_LONGUEUR_MAX_URL_WEBHOOK_META = 200
_LONGUEUR_MAX_ERREUR = 500
_CHEMIN_LONGUEUR_ID = 64


@dataclass(frozen=True)
class ResumeConfigurationWhatsApp:
    id: int
    uuid: str
    fournisseur: FournisseurWhatsApp
    statut: StatutConfigurationWhatsApp
    coexistence_active: bool
    phone_number_id: str
    waba_id: str | None
    numero_affiche: str | None
    nom_verifie: str | None
    base_url_api: str
    cle_api_apercu: str | None
    verify_token: str
    url_webhook: str
    app_secret_configure: bool
    qualite_numero: str | None
    dernier_test_le: datetime | None
    dernier_webhook_le: datetime | None
    dernier_envoi_le: datetime | None
    derniere_erreur: str | None
    modifie_le: datetime


@dataclass(frozen=True)
class ContexteClientWhatsApp:
    config_id: int
    fournisseur: FournisseurWhatsApp
    statut: StatutConfigurationWhatsApp
    phone_number_id: str
    waba_id: str | None
    base_url_api: str
    cle_api: str
    verify_token: str
    app_secret: str | None
    coexistence_active: bool


def _tronquer_erreur(message: str) -> str:
    propre = " ".join((message or "").splitlines()).strip()
    if len(propre) <= _LONGUEUR_MAX_ERREUR:
        return propre
    return propre[: _LONGUEUR_MAX_ERREUR - 1] + "…"


def _en_utc(valeur: datetime | None) -> datetime | None:
    if valeur is None:
        return None
    if valeur.tzinfo is None:
        return valeur.replace(tzinfo=UTC)
    return valeur.astimezone(UTC)


def _norm_fournisseur(valeur: FournisseurWhatsApp | str) -> FournisseurWhatsApp:
    try:
        return valeur if isinstance(valeur, FournisseurWhatsApp) else FournisseurWhatsApp(valeur)
    except ValueError as erreur:
        raise ConfigurationWhatsAppInvalide(f"Fournisseur WhatsApp non pris en charge : {valeur}") from erreur


def _norm_statut(valeur: StatutConfigurationWhatsApp | str) -> StatutConfigurationWhatsApp:
    try:
        return valeur if isinstance(valeur, StatutConfigurationWhatsApp) else StatutConfigurationWhatsApp(valeur)
    except ValueError:
        return StatutConfigurationWhatsApp.inactif


def _exiger_admin_hotel() -> tuple[User, int]:
    user = current_user()
    if user is None or user.id is None or not user.actif:
        raise AccesWhatsAppAdminRefuse()
    hid = exiger_hotel_id()
    adhesion = adhesion_utilisateur(user.id, hid)
    if adhesion is None or not adhesion.actif or not adhesion.est_admin:
        raise AccesWhatsAppAdminRefuse()
    return user, hid


def _apercu_cle_api(cle: str) -> str:
    propre = (cle or "").strip()
    if len(propre) <= 12:
        return "…" + propre[-4:] if len(propre) >= 4 else "…"
    parties = propre.split("_", 2)
    if len(parties) == 3 and len(f"{parties[0]}_{parties[1]}_") <= 12:
        prefixe = f"{parties[0]}_{parties[1]}_"
    else:
        prefixe = propre[:8]
    return f"{prefixe}…{propre[-4:]}"


def _url_api_defaut(fournisseur: FournisseurWhatsApp) -> str:
    return URL_API_META_CLOUD_DEFAUT if fournisseur == FournisseurWhatsApp.meta_cloud else URL_API_DUALHOOK_DEFAUT


def valider_base_url_api(base_url: str | None, fournisseur: FournisseurWhatsApp) -> str:
    """Valide l'URL de l'API sortante (HTTPS obligatoire en prod, anti-SSRF hors dev/test)."""
    propre = (base_url or "").strip().rstrip("/") or _url_api_defaut(fournisseur)
    analyse = urlparse(propre)
    serveur = est_deploiement_serveur()
    schemas_autorises = {"https"} if serveur else {"https", "http"}
    if analyse.scheme not in schemas_autorises or not analyse.hostname:
        if serveur and analyse.scheme != "https":
            raise ConfigurationWhatsAppInvalide("L’URL de l’API WhatsApp doit utiliser https:// en production.")
        raise ConfigurationWhatsAppInvalide("L’URL de l’API WhatsApp est invalide.")
    if analyse.query or analyse.fragment:
        raise ConfigurationWhatsAppInvalide("L’URL de l’API WhatsApp ne doit pas contenir de paramètres ni d’ancre.")
    port = analyse.port or (443 if analyse.scheme == "https" else 80)
    if serveur:
        try:
            valider_hote_reseau(analyse.hostname, port, libelle="API WhatsApp")
        except ConfigurationEmailHotelInvalide as erreur:
            raise ConfigurationWhatsAppInvalide(str(erreur)) from erreur
    if len(propre) > 255:
        raise ConfigurationWhatsAppInvalide("L’URL de l’API WhatsApp est trop longue.")
    return propre


def _valider_identifiant_meta(valeur: str | None, *, libelle: str, obligatoire: bool) -> str | None:
    propre = (valeur or "").strip()
    if not propre:
        if obligatoire:
            raise ConfigurationWhatsAppInvalide(f"Le champ {libelle} est obligatoire.")
        return None
    if len(propre) > _CHEMIN_LONGUEUR_ID or not all(car.isdigit() or car.isalpha() or car in "_-" for car in propre):
        raise ConfigurationWhatsAppInvalide(f"Le champ {libelle} est invalide.")
    return propre


def construire_url_webhook(webhook_token: str) -> str:
    """Construit l'URL publique courte (<= 200 car. pour Meta Webhook Override)."""
    try:
        base = url_publique_application().rstrip("/")
    except ErreurConfigurationEmail as erreur:
        raise ConfigurationWhatsAppInvalide(str(erreur)) from erreur
    url = f"{base}{PREFIXE_ROUTE_WEBHOOK_WHATSAPP}{webhook_token}"
    if len(url) > _LONGUEUR_MAX_URL_WEBHOOK_META:
        raise ConfigurationWhatsAppInvalide(
            f"L’URL de webhook dépasse la limite Meta de {_LONGUEUR_MAX_URL_WEBHOOK_META} caractères ({len(url)})."
        )
    return url


def _dechiffrer_optionnel(jeton: str | None) -> str | None:
    if not jeton:
        return None
    try:
        return dechiffrer_secret(jeton) or None
    except ErreurChiffrement as erreur:
        raise ConfigurationWhatsAppInvalide("Impossible de déchiffrer un secret WhatsApp enregistré.") from erreur


def _construire_resume(config: ConfigurationWhatsApp) -> ResumeConfigurationWhatsApp:
    webhook_token = _dechiffrer_optionnel(config.webhook_token_chiffre) or ""
    verify_token = _dechiffrer_optionnel(config.verify_token_chiffre) or ""
    try:
        url_webhook = construire_url_webhook(webhook_token) if webhook_token else ""
    except ConfigurationWhatsAppInvalide:
        url_webhook = f"{PREFIXE_ROUTE_WEBHOOK_WHATSAPP}{webhook_token}" if webhook_token else ""
    return ResumeConfigurationWhatsApp(
        id=config.id or 0,
        uuid=config.uuid,
        fournisseur=_norm_fournisseur(config.fournisseur),
        statut=_norm_statut(config.statut),
        coexistence_active=bool(config.coexistence_active),
        phone_number_id=config.phone_number_id,
        waba_id=config.waba_id,
        numero_affiche=config.numero_affiche,
        nom_verifie=config.nom_verifie,
        base_url_api=config.base_url_api,
        cle_api_apercu=config.cle_api_apercu,
        verify_token=verify_token,
        url_webhook=url_webhook,
        app_secret_configure=bool(config.app_secret_chiffre),
        qualite_numero=config.qualite_numero,
        dernier_test_le=_en_utc(config.dernier_test_le),
        dernier_webhook_le=_en_utc(config.dernier_webhook_le),
        dernier_envoi_le=_en_utc(config.dernier_envoi_le),
        derniere_erreur=config.derniere_erreur,
        modifie_le=_en_utc(config.modifie_le) or datetime.now(UTC),
    )


def _synchroniser_route_globale(
    *,
    hotel_id: int,
    config_id: int,
    nouveau_token_hash: str,
    ancien_token_hash: str | None = None,
) -> None:
    with get_session_globale() as session_globale:
        if ancien_token_hash and ancien_token_hash != nouveau_token_hash:
            session_globale.execute(
                delete(RouteWebhookWhatsApp).where(
                    RouteWebhookWhatsApp.token_hash == ancien_token_hash,
                    RouteWebhookWhatsApp.hotel_id == hotel_id,
                )
            )
        existante = session_globale.get(RouteWebhookWhatsApp, nouveau_token_hash)
        if existante is None:
            session_globale.add(
                RouteWebhookWhatsApp(
                    token_hash=nouveau_token_hash,
                    hotel_id=hotel_id,
                    configuration_whatsapp_id=config_id,
                )
            )
        elif existante.hotel_id == hotel_id:
            existante.configuration_whatsapp_id = config_id
        else:
            raise ConfigurationWhatsAppInvalide("Conflit interne de jeton webhook WhatsApp.")
        session_globale.commit()


def _supprimer_routes_globales(hotel_id: int, config_id: int) -> None:
    with get_session_globale() as session_globale:
        session_globale.execute(
            delete(RouteWebhookWhatsApp).where(
                RouteWebhookWhatsApp.hotel_id == hotel_id,
                RouteWebhookWhatsApp.configuration_whatsapp_id == config_id,
            )
        )
        session_globale.commit()


def resoudre_route_webhook(token: str) -> tuple[int, int] | None:
    """Résout (hotel_id, configuration_whatsapp_id) depuis un jeton d'URL webhook."""
    propre = (token or "").strip()
    if len(propre) < 16 or len(propre) > 128:
        return None
    empreinte = hash_token_webhook(propre)
    with get_session_globale() as session_globale:
        route = session_globale.get(RouteWebhookWhatsApp, empreinte)
        if route is None:
            return None
        return route.hotel_id, route.configuration_whatsapp_id


def lire_configuration_whatsapp_admin() -> ResumeConfigurationWhatsApp | None:
    """Retourne le résumé admin de la configuration WhatsApp de l'hôtel courant."""
    _, hid = _exiger_admin_hotel()
    with get_session(hid) as session:
        config = session.exec(select(ConfigurationWhatsApp)).first()
        if config is None:
            return None
        return _construire_resume(config)


def charger_contexte_client_whatsapp(
    session: Session,
    *,
    exiger_actif: bool = False,
) -> ContexteClientWhatsApp:
    """Charge et déchiffre la configuration WhatsApp dans la session RLS courante."""
    config = session.exec(select(ConfigurationWhatsApp)).first()
    if config is None or config.id is None:
        raise ConfigurationWhatsAppInvalide("Aucune connexion WhatsApp n’est configurée pour cet établissement.")
    statut = _norm_statut(config.statut)
    if exiger_actif and statut != StatutConfigurationWhatsApp.actif:
        raise ConfigurationWhatsAppInvalide("La connexion WhatsApp de cet établissement n’est pas active.")
    cle_api = _dechiffrer_optionnel(config.cle_api_chiffree)
    if not cle_api:
        raise ConfigurationWhatsAppInvalide("La clé API WhatsApp est manquante.")
    verify_token = _dechiffrer_optionnel(config.verify_token_chiffre) or ""
    app_secret = _dechiffrer_optionnel(config.app_secret_chiffre)
    return ContexteClientWhatsApp(
        config_id=config.id,
        fournisseur=_norm_fournisseur(config.fournisseur),
        statut=statut,
        phone_number_id=config.phone_number_id,
        waba_id=config.waba_id,
        base_url_api=config.base_url_api,
        cle_api=cle_api,
        verify_token=verify_token,
        app_secret=app_secret,
        coexistence_active=bool(config.coexistence_active),
    )


def creer_client_depuis_contexte(
    ctx: ContexteClientWhatsApp,
    *,
    transport: httpx.BaseTransport | None = None,
) -> ClientDualhookWhatsApp:
    return ClientDualhookWhatsApp(
        phone_number_id=ctx.phone_number_id,
        cle_api=ctx.cle_api,
        base_url=ctx.base_url_api,
        mode_meta_direct=ctx.fournisseur == FournisseurWhatsApp.meta_cloud,
        transport=transport,
    )


def enregistrer_configuration_whatsapp(
    *,
    fournisseur: FournisseurWhatsApp | str = FournisseurWhatsApp.dualhook,
    phone_number_id: str,
    waba_id: str | None = None,
    base_url_api: str | None = None,
    cle_api: str | None = None,
    verify_token: str | None = None,
    app_secret: str | None = None,
    effacer_app_secret: bool = False,
    coexistence_active: bool = True,
) -> ResumeConfigurationWhatsApp:
    """Crée ou met à jour la configuration WhatsApp de l'hôtel courant."""
    user, hid = _exiger_admin_hotel()
    fournisseur_norm = _norm_fournisseur(fournisseur)
    phone_norm = _valider_identifiant_meta(phone_number_id, libelle="Phone Number ID", obligatoire=True)
    assert phone_norm is not None
    waba_norm = _valider_identifiant_meta(waba_id, libelle="WABA ID", obligatoire=False)
    url_api_norm = valider_base_url_api(base_url_api, fournisseur_norm)

    cle_api_propre = (cle_api or "").strip()
    verify_propre = (verify_token or "").strip()
    app_secret_propre = (app_secret or "").strip()
    maintenant = datetime.now(UTC)

    with get_session(hid) as session:
        config = session.exec(select(ConfigurationWhatsApp)).first()
        nouveau_webhook_token: str | None = None
        if config is None:
            if not cle_api_propre:
                raise ConfigurationWhatsAppInvalide("La clé API WhatsApp est obligatoire.")
            verify_final = verify_propre or secrets.token_urlsafe(24)
            nouveau_webhook_token = secrets.token_urlsafe(24)
            construire_url_webhook(nouveau_webhook_token)
            config = ConfigurationWhatsApp(
                hotel_id=hid,
                fournisseur=fournisseur_norm,
                statut=StatutConfigurationWhatsApp.inactif,
                coexistence_active=bool(coexistence_active),
                phone_number_id=phone_norm,
                waba_id=waba_norm,
                base_url_api=url_api_norm,
                cle_api_chiffree=chiffrer_secret(cle_api_propre),
                cle_api_apercu=_apercu_cle_api(cle_api_propre),
                verify_token_chiffre=chiffrer_secret(verify_final),
                webhook_token_chiffre=chiffrer_secret(nouveau_webhook_token),
                app_secret_chiffre=chiffrer_secret(app_secret_propre) if app_secret_propre else None,
                connecte_par_user_id=user.id,
                cree_le=maintenant,
                modifie_le=maintenant,
            )
            session.add(config)
            session.flush()
            config_id = config.id
            session.commit()
            session.refresh(config)
        else:
            config.fournisseur = fournisseur_norm
            config.coexistence_active = bool(coexistence_active)
            config.phone_number_id = phone_norm
            config.waba_id = waba_norm
            config.base_url_api = url_api_norm
            if cle_api_propre:
                config.cle_api_chiffree = chiffrer_secret(cle_api_propre)
                config.cle_api_apercu = _apercu_cle_api(cle_api_propre)
            if verify_propre:
                config.verify_token_chiffre = chiffrer_secret(verify_propre)
            if effacer_app_secret:
                config.app_secret_chiffre = None
            elif app_secret_propre:
                config.app_secret_chiffre = chiffrer_secret(app_secret_propre)
            config.connecte_par_user_id = user.id
            config.modifie_le = maintenant
            config.derniere_erreur = None
            session.add(config)
            config_id = config.id
            webhook_token_existant = _dechiffrer_optionnel(config.webhook_token_chiffre) or ""
            session.commit()
            session.refresh(config)
            if webhook_token_existant:
                nouveau_webhook_token = webhook_token_existant

        assert config_id is not None
        if nouveau_webhook_token:
            _synchroniser_route_globale(
                hotel_id=hid,
                config_id=config_id,
                nouveau_token_hash=hash_token_webhook(nouveau_webhook_token),
            )
        return _construire_resume(config)


def regenerer_token_webhook_whatsapp() -> ResumeConfigurationWhatsApp:
    """Fait tourner l'URL secrète de webhook de l'hôtel courant."""
    _, hid = _exiger_admin_hotel()
    nouveau_token = secrets.token_urlsafe(24)
    construire_url_webhook(nouveau_token)

    with get_session(hid) as session:
        config = session.exec(select(ConfigurationWhatsApp)).first()
        if config is None or config.id is None:
            raise ConfigurationWhatsAppInvalide("Aucune configuration WhatsApp à mettre à jour.")
        ancien_token = _dechiffrer_optionnel(config.webhook_token_chiffre)
        ancien_hash = hash_token_webhook(ancien_token) if ancien_token else None
        config.webhook_token_chiffre = chiffrer_secret(nouveau_token)
        config.modifie_le = datetime.now(UTC)
        session.add(config)
        config_id = config.id
        session.commit()
        session.refresh(config)

    _synchroniser_route_globale(
        hotel_id=hid,
        config_id=config_id,
        nouveau_token_hash=hash_token_webhook(nouveau_token),
        ancien_token_hash=ancien_hash,
    )
    return _construire_resume(config)


def tester_configuration_whatsapp(
    *,
    transport: httpx.BaseTransport | None = None,
) -> ResumeConfigurationWhatsApp:
    """Appelle Dualhook/Meta pour valider la clé et mettre à jour l'état du numéro."""
    _, hid = _exiger_admin_hotel()
    maintenant = datetime.now(UTC)

    with get_session(hid) as session:
        ctx = charger_contexte_client_whatsapp(session, exiger_actif=False)
        config = session.get(ConfigurationWhatsApp, ctx.config_id)
        assert config is not None

        client = creer_client_depuis_contexte(ctx, transport=transport)
        try:
            info = client.lire_sante_numero()
        except ErreurWhatsApp as erreur:
            config.statut = StatutConfigurationWhatsApp.erreur
            config.dernier_test_le = maintenant
            config.derniere_erreur = _tronquer_erreur(str(erreur))
            config.modifie_le = maintenant
            session.add(config)
            session.commit()
            raise

        config.numero_affiche = (info.display_phone_number or config.numero_affiche or None)
        if config.numero_affiche:
            config.numero_affiche = config.numero_affiche[:32]
        config.nom_verifie = (info.verified_name or config.nom_verifie or None)
        if config.nom_verifie:
            config.nom_verifie = config.nom_verifie[:150]
        config.qualite_numero = (info.quality_rating or config.qualite_numero or None)
        if config.qualite_numero:
            config.qualite_numero = config.qualite_numero[:32]
        if info.is_on_biz_app is not None:
            config.coexistence_active = info.is_on_biz_app
        config.statut = StatutConfigurationWhatsApp.actif
        config.dernier_test_le = maintenant
        config.derniere_erreur = None
        config.modifie_le = maintenant
        session.add(config)
        session.commit()
        session.refresh(config)
        return _construire_resume(config)


def definir_statut_configuration_whatsapp(actif: bool) -> ResumeConfigurationWhatsApp:
    """Active ou désactive la connexion WhatsApp de l'hôtel courant."""
    _, hid = _exiger_admin_hotel()
    with get_session(hid) as session:
        config = session.exec(select(ConfigurationWhatsApp)).first()
        if config is None:
            raise ConfigurationWhatsAppInvalide("Aucune configuration WhatsApp enregistrée.")
        config.statut = StatutConfigurationWhatsApp.actif if actif else StatutConfigurationWhatsApp.inactif
        config.modifie_le = datetime.now(UTC)
        session.add(config)
        session.commit()
        session.refresh(config)
        return _construire_resume(config)


def supprimer_configuration_whatsapp() -> None:
    """Supprime la configuration WhatsApp et révoque sa route webhook globale."""
    _, hid = _exiger_admin_hotel()
    with get_session(hid) as session:
        config = session.exec(select(ConfigurationWhatsApp)).first()
        if config is None or config.id is None:
            return
        config_id = config.id
        session.delete(config)
        session.commit()
    _supprimer_routes_globales(hid, config_id)


def etat_resume_whatsapp_hotel() -> tuple[bool, bool, str | None]:
    """Retourne (est_configure, est_actif, numero_affiche) pour les écrans de réception."""
    hid = exiger_hotel_id()
    with get_session(hid) as session:
        config = session.exec(select(ConfigurationWhatsApp)).first()
        if config is None:
            return False, False, None
        return (
            True,
            _norm_statut(config.statut) == StatutConfigurationWhatsApp.actif,
            config.numero_affiche,
        )


def lire_reponses_rapides() -> dict[str, str]:
    with get_session(exiger_hotel_id()) as session:
        return session.exec(select(ConfigurationWhatsApp.reponses_rapides)).first() or {}


def enregistrer_reponses_rapides(reponses: dict[str, str]) -> None:
    _, hid = _exiger_admin_hotel()
    propres = {titre.strip(): texte.strip() for titre, texte in reponses.items()}
    if len(propres) != len(reponses) or any(
        not titre or not texte or len(titre) > 80 or len(texte) > 4096 for titre, texte in propres.items()
    ):
        raise ErreurWhatsApp("Titre unique requis (80 caractères) et texte obligatoire (4 096 caractères).")
    with get_session(hid) as session:
        config = session.exec(select(ConfigurationWhatsApp)).first()
        if config is None:
            raise ErreurWhatsApp("Configurez WhatsApp avant de créer des réponses rapides.")
        config.reponses_rapides = propres
        session.commit()
