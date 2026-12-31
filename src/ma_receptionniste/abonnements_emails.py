"""E-mails liés aux abonnements plateforme (rappel de fin d'essai, impayé, alertes super-admin)."""

from __future__ import annotations

import html
import logging
from datetime import date

from sqlmodel import select

from ma_receptionniste.db import get_session_globale
from ma_receptionniste.envoi_email import _mentions_test_staging, envoyer_email
from ma_receptionniste.facturation import format_euros
from ma_receptionniste.models import User

_LOGGER = logging.getLogger(__name__)


def _html_paragraphes(texte: str) -> str:
    lignes = [html.escape(ligne) for ligne in (texte or "").splitlines()]
    return "<p>" + "<br>".join(lignes) + "</p>"


def rappel_fin_essai(
    destinataire: str,
    nom_hotel: str,
    fin_essai: date,
    nb_chambres: int,
    montant_ttc: int,
    url: str,
) -> bool:
    """Envoie un rappel avant la fin du mois d'essai. Retourne True uniquement si envoyé."""
    hotel_propre = (nom_hotel or "").strip() or "votre établissement"
    date_fr = f"{fin_essai:%d/%m/%Y}"
    montant_str = format_euros(montant_ttc)
    libelle_chambres = f"{nb_chambres} chambre" if nb_chambres <= 1 else f"{nb_chambres} chambres"
    mention_test_txt, mention_test_html = _mentions_test_staging()

    sujet = f"Fin de votre période d'essai le {date_fr} — Ma Réceptionniste"
    ligne_lien_txt = f"\nConsultez ou gérez votre abonnement ici :\n{url}\n" if url else ""
    texte = (
        f"Bonjour,\n"
        f"{mention_test_txt}\n"
        f"La période d'essai de votre abonnement Ma Réceptionniste pour « {hotel_propre} » "
        f"se termine le {date_fr}.\n\n"
        f"À cette date, votre première mensualité sera prélevée sur la carte enregistrée : "
        f"{montant_str} TTC ({libelle_chambres} vendables).\n"
        f"{ligne_lien_txt}\n"
        "Vous pouvez résilier à tout moment avant cette date depuis la page Abonnement.\n\n"
        "Cordialement,\nMa Réceptionniste"
    )

    hotel_echappe = html.escape(hotel_propre)
    montant_echappe = html.escape(montant_str)
    bloc_bouton = ""
    if url:
        url_echappee = html.escape(url, quote=True)
        bloc_bouton = (
            f'<p><a href="{url_echappee}" style="display:inline-block;padding:10px 18px;'
            'background:#1f4e5f;color:#ffffff;text-decoration:none;border-radius:6px;font-weight:600;">'
            "Gérer mon abonnement</a></p>"
        )
    contenu_html = (
        '<!DOCTYPE html><html lang="fr"><body style="font-family:sans-serif;color:#1e293b;line-height:1.5;">'
        f"{mention_test_html}"
        "<p>Bonjour,</p>"
        f"<p>La période d'essai de votre abonnement <strong>Ma Réceptionniste</strong> pour "
        f"<strong>{hotel_echappe}</strong> se termine le <strong>{date_fr}</strong>.</p>"
        f"<p>À cette date, votre première mensualité sera prélevée sur la carte enregistrée : "
        f"<strong>{montant_echappe} TTC</strong> ({html.escape(libelle_chambres)} vendables).</p>"
        f"{bloc_bouton}"
        '<p style="font-size:13px;color:#64748b;">'
        "Vous pouvez résilier à tout moment avant cette date depuis la page Abonnement.</p>"
        "<p>Cordialement,<br>Ma Réceptionniste</p></body></html>"
    )

    try:
        return bool(envoyer_email(destinataire, sujet, texte, contenu_html))
    except Exception:
        _LOGGER.warning("Échec d'envoi du rappel de fin d'essai (hotel=%s).", hotel_propre, exc_info=True)
        return False


def paiement_refuse(
    destinataire: str,
    nom_hotel: str,
    montant_ttc: int,
    url_paiement: str | None,
) -> bool:
    """Informe l'hôtel d'un paiement refusé avec le lien de régularisation. Ne lève jamais d'erreur."""
    hotel_propre = (nom_hotel or "").strip() or "votre établissement"
    montant_str = format_euros(montant_ttc)
    mention_test_txt, mention_test_html = _mentions_test_staging()

    sujet = f"Paiement de votre abonnement refusé ({montant_str}) — Ma Réceptionniste"
    if url_paiement:
        bloc_action_txt = (
            "Vous pouvez régulariser ce paiement et enregistrer une nouvelle carte avec ce lien sécurisé :\n"
            f"{url_paiement}\n"
        )
        url_echappee = html.escape(url_paiement, quote=True)
        bloc_action_html = (
            "<p>Vous pouvez régulariser ce paiement et enregistrer une nouvelle carte "
            "avec le bouton ci-dessous :</p>"
            f'<p><a href="{url_echappee}" style="display:inline-block;padding:10px 18px;'
            'background:#1f4e5f;color:#ffffff;text-decoration:none;border-radius:6px;font-weight:600;">'
            "Régler l'échéance</a></p>"
        )
    else:
        bloc_action_txt = "Connectez-vous à votre espace Ma Réceptionniste pour régulariser votre abonnement.\n"
        bloc_action_html = (
            "<p>Connectez-vous à votre espace <strong>Ma Réceptionniste</strong> pour régulariser votre abonnement.</p>"
        )

    texte = (
        f"Bonjour,\n"
        f"{mention_test_txt}\n"
        f"Le prélèvement de {montant_str} TTC pour l'abonnement Ma Réceptionniste de « {hotel_propre} » "
        "a été refusé par votre banque.\n\n"
        f"{bloc_action_txt}\n"
        "Votre service reste actif le temps de la régularisation.\n\n"
        "Cordialement,\nMa Réceptionniste"
    )
    hotel_echappe = html.escape(hotel_propre)
    montant_echappe = html.escape(montant_str)
    contenu_html = (
        '<!DOCTYPE html><html lang="fr"><body style="font-family:sans-serif;color:#1e293b;line-height:1.5;">'
        f"{mention_test_html}"
        "<p>Bonjour,</p>"
        f"<p>Le prélèvement de <strong>{montant_echappe} TTC</strong> pour l'abonnement "
        f"<strong>Ma Réceptionniste</strong> de <strong>{hotel_echappe}</strong> a été refusé par votre banque.</p>"
        f"{bloc_action_html}"
        '<p style="font-size:13px;color:#64748b;">Votre service reste actif le temps de la régularisation.</p>'
        "<p>Cordialement,<br>Ma Réceptionniste</p></body></html>"
    )

    try:
        return bool(envoyer_email(destinataire, sujet, texte, contenu_html))
    except Exception:
        _LOGGER.warning("Échec d'envoi de l'e-mail de paiement refusé (hotel=%s).", hotel_propre, exc_info=True)
        return False


def alerter_super_admins(sujet: str, texte: str) -> int:
    """Envoie une alerte à chaque super-administrateur actif. Ne lève jamais d'erreur."""
    try:
        with get_session_globale() as session:
            destinataires = [
                email.strip()
                for email in session.exec(
                    select(User.email).where(User.est_super_admin.is_(True), User.actif.is_(True))
                ).all()
                if email and email.strip()
            ]
    except Exception:
        _LOGGER.warning("Impossible de lire les super-administrateurs pour l'alerte (%s).", sujet, exc_info=True)
        return 0

    if not destinataires:
        return 0

    mention_test_txt, mention_test_html = _mentions_test_staging()
    texte_complet = f"{mention_test_txt}{texte}\n\n— Ma Réceptionniste"
    contenu_html = (
        '<!DOCTYPE html><html lang="fr"><body style="font-family:sans-serif;color:#1e293b;line-height:1.5;">'
        f"{mention_test_html}"
        f"{_html_paragraphes(texte)}"
        '<p style="font-size:12px;color:#64748b;">— Ma Réceptionniste</p></body></html>'
    )

    envoyes = 0
    for destinataire in destinataires:
        try:
            if envoyer_email(destinataire, sujet, texte_complet, contenu_html):
                envoyes += 1
        except Exception:
            _LOGGER.warning("Échec d'envoi d'alerte super-admin (%s).", sujet, exc_info=True)
    return envoyes
