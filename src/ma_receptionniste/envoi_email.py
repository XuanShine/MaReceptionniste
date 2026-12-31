"""Envoi d'e-mails transactionnels via SMTP et résolution de l'URL publique."""

from __future__ import annotations

import html
import logging
import os
import smtplib
import ssl
from dataclasses import dataclass
from email import policy
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import formatdate, getaddresses, make_msgid
from urllib.parse import urlencode, urlparse

from ma_receptionniste.auth import CHEMIN_CONFIRMER_INSCRIPTION, CHEMIN_REINITIALISER_MOT_DE_PASSE
from ma_receptionniste.chiffrement import est_deploiement_serveur, est_staging

_LOGGER = logging.getLogger(__name__)
_SECURITES_SMTP = frozenset({"starttls", "ssl", "none"})


class ErreurConfigurationEmail(RuntimeError):
    """Configuration SMTP ou URL publique invalide."""


class ErreurEnvoiEmail(RuntimeError):
    """Échec lors de l'envoi d'un e-mail."""


@dataclass(frozen=True)
class ConfigSMTP:
    host: str
    port: int
    security: str
    user: str
    password: str
    expediteur: str
    timeout: int


def smtp_est_configure() -> bool:
    return bool((os.environ.get("SMTP_HOST") or "").strip())


def envoi_emails_possible() -> bool:
    """Retourne Faux uniquement sur un serveur (production ou pré-production) sans SMTP configuré."""
    return not (est_deploiement_serveur() and not smtp_est_configure())


def url_publique_application() -> str:
    """Retourne l'URL de base publique de l'application sans dépendre de l'en-tête Host."""
    brut = (os.environ.get("APP_PUBLIC_URL") or "").strip().rstrip("/")
    serveur = est_deploiement_serveur()
    if brut:
        analyse = urlparse(brut)
        schemas = {"https"} if serveur else {"http", "https"}
        if analyse.scheme not in schemas or not analyse.netloc or analyse.query or analyse.fragment:
            if serveur and analyse.scheme != "https":
                raise ErreurConfigurationEmail("APP_PUBLIC_URL doit utiliser https:// en production et pré-production.")
            raise ErreurConfigurationEmail("APP_PUBLIC_URL est invalide.")
        return brut

    domaine = (os.environ.get("APP_DOMAIN") or "").strip()
    if domaine:
        if "://" in domaine or "/" in domaine or any(car.isspace() for car in domaine):
            raise ErreurConfigurationEmail("APP_DOMAIN est invalide.")
        return f"https://{domaine}"

    if serveur:
        raise ErreurConfigurationEmail("Définissez APP_PUBLIC_URL ou APP_DOMAIN en production.")

    port = (os.environ.get("PORT") or "").strip() or "8080"
    return f"http://127.0.0.1:{port}"


def construire_url_reinitialisation(jeton: str) -> str:
    base = url_publique_application()
    return f"{base}{CHEMIN_REINITIALISER_MOT_DE_PASSE}?{urlencode({'token': jeton})}"


def construire_url_inscription(jeton: str) -> str:
    base = url_publique_application()
    return f"{base}{CHEMIN_CONFIRMER_INSCRIPTION}?{urlencode({'token': jeton})}"


def _parser_adresse_email(brut: str) -> Address:
    propre = (brut or "").strip()
    if not propre or any(car in propre for car in ("\r", "\n")):
        raise ValueError("Adresse email invalide.")
    adresses = getaddresses([propre])
    if len(adresses) != 1:
        raise ValueError("Adresse email invalide.")
    nom_affiche, addr_spec = adresses[0]
    if not addr_spec:
        raise ValueError("Adresse email invalide.")
    adresse = Address(display_name=nom_affiche, addr_spec=addr_spec)
    if not adresse.username or "." not in adresse.domain:
        raise ValueError("Adresse email invalide.")
    return adresse


def valider_configuration_smtp() -> ConfigSMTP | None:
    """Valide et retourne la configuration SMTP, ou None si SMTP_HOST est vide."""
    host = (os.environ.get("SMTP_HOST") or "").strip()
    if not host:
        return None
    if any(car.isspace() for car in host):
        raise ErreurConfigurationEmail("SMTP_HOST est invalide.")

    port_brut = (os.environ.get("SMTP_PORT") or "").strip() or "587"
    try:
        port = int(port_brut)
    except ValueError as erreur:
        raise ErreurConfigurationEmail("SMTP_PORT doit être un entier entre 1 et 65535.") from erreur
    if not (1 <= port <= 65535):
        raise ErreurConfigurationEmail("SMTP_PORT doit être un entier entre 1 et 65535.")

    security = (os.environ.get("SMTP_SECURITY") or "").strip().lower() or "starttls"
    if security not in _SECURITES_SMTP:
        raise ErreurConfigurationEmail("SMTP_SECURITY doit valoir starttls, ssl ou none.")
    if est_deploiement_serveur() and security == "none":
        raise ErreurConfigurationEmail("SMTP_SECURITY=none est interdit en production et pré-production.")

    user = (os.environ.get("SMTP_USER") or "").strip()
    password = os.environ.get("SMTP_PASSWORD") or ""
    if bool(user) != bool(password):
        raise ErreurConfigurationEmail("SMTP_USER et SMTP_PASSWORD doivent être définis ensemble.")

    from_brut = (os.environ.get("SMTP_FROM") or "").strip()
    if not from_brut:
        raise ErreurConfigurationEmail("SMTP_FROM doit être défini lorsque SMTP_HOST est configuré.")
    try:
        expediteur = _parser_adresse_email(from_brut)
    except ValueError as erreur:
        raise ErreurConfigurationEmail("SMTP_FROM doit contenir une adresse email valide.") from erreur

    timeout_brut = (os.environ.get("SMTP_TIMEOUT") or "").strip() or "15"
    try:
        timeout = int(timeout_brut)
    except ValueError as erreur:
        raise ErreurConfigurationEmail("SMTP_TIMEOUT doit être un entier entre 1 et 120 secondes.") from erreur
    if not (1 <= timeout <= 120):
        raise ErreurConfigurationEmail("SMTP_TIMEOUT doit être un entier entre 1 et 120 secondes.")

    url_publique_application()

    return ConfigSMTP(
        host=host,
        port=port,
        security=security,
        user=user,
        password=password,
        expediteur=str(expediteur),
        timeout=timeout,
    )


def envoyer_email(
    destinataire: str,
    sujet: str,
    texte: str,
    contenu_html: str | None = None,
    *,
    lien_debug: str | None = None,
) -> bool:
    """Envoie un e-mail via SMTP. Retourne False en dev/test sans SMTP après journalisation."""
    try:
        adresse_dest = _parser_adresse_email(destinataire)
    except ValueError as erreur:
        raise ErreurEnvoiEmail("L'adresse email du destinataire est invalide.") from erreur

    sujet_propre = " ".join((sujet or "").splitlines()).strip()
    if est_staging() and not sujet_propre.startswith("[TEST] "):
        sujet_propre = f"[TEST] {sujet_propre}"

    config = valider_configuration_smtp()
    if config is None:
        if est_deploiement_serveur():
            raise ErreurEnvoiEmail("Le serveur SMTP n'est pas configuré.")
        _LOGGER.warning(
            "SMTP non configuré (mode dev/test) — e-mail non envoyé à %s (%s)%s",
            adresse_dest.addr_spec,
            sujet_propre,
            f" — lien : {lien_debug}" if lien_debug else "",
        )
        return False

    expediteur = _parser_adresse_email(config.expediteur)
    message = EmailMessage(policy=policy.SMTP)
    message["From"] = expediteur
    message["To"] = adresse_dest
    message["Subject"] = sujet_propre
    message["Date"] = formatdate(localtime=True)
    message["Message-ID"] = make_msgid(domain=expediteur.domain)
    message["Auto-Submitted"] = "auto-generated"
    message["X-Auto-Response-Suppress"] = "All"
    message.set_content(texte)
    if contenu_html is not None:
        message.add_alternative(contenu_html, subtype="html")

    try:
        if config.security == "ssl":
            contexte_tls = ssl.create_default_context()
            with smtplib.SMTP_SSL(
                config.host,
                config.port,
                timeout=config.timeout,
                context=contexte_tls,
            ) as client:
                client.ehlo()
                if config.user:
                    client.login(config.user, config.password)
                client.send_message(message)
        else:
            with smtplib.SMTP(config.host, config.port, timeout=config.timeout) as client:
                client.ehlo()
                if config.security == "starttls":
                    contexte_tls = ssl.create_default_context()
                    client.starttls(context=contexte_tls)
                    client.ehlo()
                if config.user:
                    client.login(config.user, config.password)
                client.send_message(message)
    except (OSError, smtplib.SMTPException) as erreur:
        raise ErreurEnvoiEmail(f"Impossible d'envoyer l'e-mail via SMTP : {erreur}") from erreur
    return True


def _mentions_test_staging() -> tuple[str, str]:
    if not est_staging():
        return "", ""
    return (
        "\n[ENVIRONNEMENT DE TEST — Message généré depuis une instance de pré-production]\n",
        '<p style="padding:8px 12px;background:#fef3c7;color:#92400e;border-radius:6px;font-size:13px;">'
        "<strong>Environnement de test</strong> — Message généré depuis une instance de pré-production."
        "</p>",
    )


def envoyer_email_reinitialisation(destinataire: str, nom: str, lien: str, duree_minutes: int) -> bool:
    nom_propre = (nom or "").strip() or "Utilisateur"
    mention_test_txt, mention_test_html = _mentions_test_staging()

    sujet = "Réinitialisation de votre mot de passe — Ma Réceptionniste"
    texte = (
        f"Bonjour {nom_propre},\n"
        f"{mention_test_txt}\n"
        "Une demande de réinitialisation de votre mot de passe sur Ma Réceptionniste a été enregistrée.\n\n"
        f"Utilisez le lien ci-dessous (valable {duree_minutes} minutes, à usage unique) :\n"
        f"{lien}\n\n"
        "Si vous n'êtes pas à l'origine de cette demande, ignorez ce message : "
        "votre mot de passe actuel reste inchangé.\n\n"
        "Cordialement,\nMa Réceptionniste"
    )
    nom_echappe = html.escape(nom_propre)
    lien_echappe = html.escape(lien, quote=True)
    contenu_html = (
        '<!DOCTYPE html><html lang="fr"><body style="font-family:sans-serif;color:#1e293b;line-height:1.5;">'
        f"{mention_test_html}"
        f"<p>Bonjour {nom_echappe},</p>"
        "<p>Une demande de réinitialisation de votre mot de passe sur "
        "<strong>Ma Réceptionniste</strong> a été enregistrée.</p>"
        f'<p><a href="{lien_echappe}" style="display:inline-block;padding:10px 18px;'
        'background:#1f4e5f;color:#ffffff;text-decoration:none;border-radius:6px;font-weight:600;">'
        "Définir un nouveau mot de passe</a></p>"
        f'<p style="font-size:13px;color:#475569;">Ce lien est valable {duree_minutes} minutes '
        "et ne peut être utilisé qu'une seule fois. "
        "Si le bouton ne fonctionne pas, copiez cette adresse dans votre navigateur :<br>"
        f'<span style="word-break:break-all;">{lien_echappe}</span></p>'
        '<p style="font-size:13px;color:#64748b;">'
        "Si vous n'êtes pas à l'origine de cette demande, ignorez simplement ce message.</p>"
        "<p>Cordialement,<br>Ma Réceptionniste</p></body></html>"
    )
    return envoyer_email(destinataire, sujet, texte, contenu_html, lien_debug=lien)


def envoyer_email_confirmation_changement(destinataire: str, nom: str) -> bool:
    nom_propre = (nom or "").strip() or "Utilisateur"
    sujet = "Votre mot de passe a été modifié — Ma Réceptionniste"
    texte = (
        f"Bonjour {nom_propre},\n\n"
        "Le mot de passe de votre compte Ma Réceptionniste vient d'être modifié.\n"
        "Toutes vos sessions ouvertes ont été déconnectées par sécurité.\n\n"
        "Si vous n'êtes pas à l'origine de cette modification, contactez immédiatement un administrateur.\n\n"
        "Cordialement,\nMa Réceptionniste"
    )
    nom_echappe = html.escape(nom_propre)
    contenu_html = (
        '<!DOCTYPE html><html lang="fr"><body style="font-family:sans-serif;color:#1e293b;line-height:1.5;">'
        f"<p>Bonjour {nom_echappe},</p>"
        "<p>Le mot de passe de votre compte <strong>Ma Réceptionniste</strong> vient d'être modifié.</p>"
        "<p>Toutes vos sessions ouvertes ont été déconnectées par sécurité.</p>"
        '<p style="color:#991b1b;">'
        "Si vous n'êtes pas à l'origine de cette modification, contactez immédiatement un administrateur.</p>"
        "<p>Cordialement,<br>Ma Réceptionniste</p></body></html>"
    )
    return envoyer_email(destinataire, sujet, texte, contenu_html)


def envoyer_email_inscription(destinataire: str, nom: str, nom_hotel: str, lien: str, duree_heures: int) -> bool:
    nom_propre = (nom or "").strip() or "Utilisateur"
    hotel_propre = (nom_hotel or "").strip()
    mention_test_txt, mention_test_html = _mentions_test_staging()

    sujet = "Confirmez votre inscription — Ma Réceptionniste"
    texte = (
        f"Bonjour {nom_propre},\n"
        f"{mention_test_txt}\n"
        f"Une demande d'inscription sur Ma Réceptionniste pour l'établissement "
        f"« {hotel_propre} » a été enregistrée.\n\n"
        f"Utilisez le lien ci-dessous (valable {duree_heures} heures) pour confirmer votre inscription :\n"
        f"{lien}\n\n"
        "Si vous n'êtes pas à l'origine de cette demande, ignorez ce message : aucun compte ne sera créé.\n\n"
        "Cordialement,\nMa Réceptionniste"
    )
    nom_echappe = html.escape(nom_propre)
    hotel_echappe = html.escape(hotel_propre)
    lien_echappe = html.escape(lien, quote=True)
    contenu_html = (
        '<!DOCTYPE html><html lang="fr"><body style="font-family:sans-serif;color:#1e293b;line-height:1.5;">'
        f"{mention_test_html}"
        f"<p>Bonjour {nom_echappe},</p>"
        "<p>Une demande d'inscription sur <strong>Ma Réceptionniste</strong> pour l'établissement "
        f"<strong>{hotel_echappe}</strong> a été enregistrée.</p>"
        f'<p><a href="{lien_echappe}" style="display:inline-block;padding:10px 18px;'
        'background:#1f4e5f;color:#ffffff;text-decoration:none;border-radius:6px;font-weight:600;">'
        "Confirmer mon inscription</a></p>"
        f'<p style="font-size:13px;color:#475569;">Ce lien est valable {duree_heures} heures. '
        "Si le bouton ne fonctionne pas, copiez cette adresse dans votre navigateur :<br>"
        f'<span style="word-break:break-all;">{lien_echappe}</span></p>'
        '<p style="font-size:13px;color:#64748b;">'
        "Si vous n'êtes pas à l'origine de cette demande, ignorez ce message : aucun compte ne sera créé.</p>"
        "<p>Cordialement,<br>Ma Réceptionniste</p></body></html>"
    )
    return envoyer_email(destinataire, sujet, texte, contenu_html, lien_debug=lien)


def envoyer_email_compte_existant(
    destinataire: str, nom: str, lien_connexion: str, lien_mot_de_passe_oublie: str
) -> bool:
    nom_propre = (nom or "").strip() or "Utilisateur"
    mention_test_txt, mention_test_html = _mentions_test_staging()

    sujet = "Vous avez déjà un compte — Ma Réceptionniste"
    texte = (
        f"Bonjour {nom_propre},\n"
        f"{mention_test_txt}\n"
        "Une demande d'inscription sur Ma Réceptionniste a été enregistrée avec cette adresse e-mail, "
        "mais un compte existe déjà.\n\n"
        f"Vous pouvez vous connecter ici :\n{lien_connexion}\n\n"
        f"Si vous avez oublié votre mot de passe, réinitialisez-le ici :\n{lien_mot_de_passe_oublie}\n\n"
        "Si vous n'êtes pas à l'origine de cette demande, ignorez simplement ce message.\n\n"
        "Cordialement,\nMa Réceptionniste"
    )
    nom_echappe = html.escape(nom_propre)
    connexion_echappe = html.escape(lien_connexion, quote=True)
    mdp_echappe = html.escape(lien_mot_de_passe_oublie, quote=True)
    contenu_html = (
        '<!DOCTYPE html><html lang="fr"><body style="font-family:sans-serif;color:#1e293b;line-height:1.5;">'
        f"{mention_test_html}"
        f"<p>Bonjour {nom_echappe},</p>"
        "<p>Une demande d'inscription sur <strong>Ma Réceptionniste</strong> a été enregistrée "
        "avec cette adresse e-mail, mais un compte existe déjà.</p>"
        f'<p><a href="{connexion_echappe}" style="display:inline-block;padding:10px 18px;'
        'background:#1f4e5f;color:#ffffff;text-decoration:none;border-radius:6px;font-weight:600;">'
        "Se connecter</a></p>"
        f'<p style="font-size:13px;color:#475569;">Mot de passe oublié ? '
        f'<a href="{mdp_echappe}">Réinitialiser mon mot de passe</a></p>'
        '<p style="font-size:13px;color:#64748b;">'
        "Si vous n'êtes pas à l'origine de cette demande, ignorez simplement ce message.</p>"
        "<p>Cordialement,<br>Ma Réceptionniste</p></body></html>"
    )
    return envoyer_email(destinataire, sujet, texte, contenu_html)
