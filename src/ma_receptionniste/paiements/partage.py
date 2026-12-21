"""Modèles d'e-mails, envoi direct, confirmation automatique, brouillon .eml et QR code SVG."""

from __future__ import annotations

import base64
import html
import io
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from email import policy
from email.headerregistry import Address
from email.message import EmailMessage

import segno
from sqlalchemy.dialects.postgresql import insert
from sqlmodel import select

from ma_receptionniste.db import get_session, get_session_globale
from ma_receptionniste.email_hotel import (
    ConfigurationEmailHotelInvalide,
    ResultatEnvoiEmailHotel,
    _parser_email_strict,
    envoyer_email_hotel,
    messagerie_hotel_disponible,
)
from ma_receptionniste.facturation import format_euros, fuseau_hotel
from ma_receptionniste.models import (
    Client,
    Historique,
    Hotel,
    IdentiteFacturation,
    LienPaiement,
    ModeleEmailPaiement,
    Reservation,
    Sejour,
    StatutLienPaiement,
    TypeModeleEmailPaiement,
    TypeOperationPaiement,
)
from ma_receptionniste.paiements.base import ErreurPaiement
from ma_receptionniste.paiements.configurations import _exiger_admin_hotel
from ma_receptionniste.paiements.service import (
    _STATUTS_PAYABLES,
    _norm_dt,
    _norm_statut_lien,
    _norm_type_operation,
    _statut_effectif,
    construire_url_publique_lien,
)
from ma_receptionniste.tenant import exiger_hotel_id

_LOGGER = logging.getLogger(__name__)

VARIABLES_EMAIL_PAIEMENT: dict[str, str] = {
    "nom_client": "Nom du client ou de l’occupant de la réservation",
    "montant": "Montant du paiement ou de la caution",
    "lien_paiement": "URL publique du lien de paiement",
    "motif": "Motif du paiement",
    "date_expiration": "Date et heure limite de validité du lien",
    "dates_sejour": "Période du séjour (si renseignée)",
    "nom_hotel": "Nom de l’établissement",
    "date_paiement": "Date et heure du paiement confirmé",
}
_VARIABLE = re.compile(r"\{\{([^{}]*)\}\}")
_LONGUEUR_MAX_SUJET = 255
_STATUTS_CONFIRMES_EMAIL = frozenset(
    {
        StatutLienPaiement.paye,
        StatutLienPaiement.partiellement_rembourse,
        StatutLienPaiement.rembourse,
    }
)


class ModeleEmailPaiementInvalide(ErreurPaiement):
    """Modèle d'e-mail de paiement invalide (champ vide, variable inconnue ou sujet multiligne)."""


@dataclass(frozen=True)
class ModeleEmailPaiementContenu:
    type_modele: TypeModeleEmailPaiement
    sujet: str
    message: str
    personnalise: bool


@dataclass(frozen=True)
class ContenuEmailPaiement:
    type_modele: TypeModeleEmailPaiement
    lien_id: int
    reservation_id: int
    destinataire: str
    sujet: str
    texte: str
    contenu_html: str
    url_publique: str
    est_relance: bool


@dataclass(frozen=True)
class ResultatEnvoiLienPaiement:
    resultat_envoi: ResultatEnvoiEmailHotel
    lien_id: int
    type_modele: TypeModeleEmailPaiement
    destinataire: str
    sujet: str
    nb_envois: int


@dataclass(frozen=True)
class QrCodeLienPaiement:
    lien_id: int
    url_publique: str
    svg: str
    data_uri: str


_MODELES_PAR_DEFAUT: dict[TypeModeleEmailPaiement, tuple[str, str]] = {
    TypeModeleEmailPaiement.lien_paiement: (
        "{{ nom_hotel }} — Lien de paiement ({{ montant }})",
        "Bonjour {{ nom_client }},\n\n"
        "Veuillez trouver ci-dessous votre lien de paiement sécurisé pour : {{ motif }}.\n"
        "Montant : {{ montant }}\n"
        "Date limite : {{ date_expiration }}\n\n"
        "{{ lien_paiement }}\n\n"
        "Cordialement,\n{{ nom_hotel }}",
    ),
    TypeModeleEmailPaiement.preautorisation: (
        "{{ nom_hotel }} — Empreinte bancaire / caution ({{ montant }})",
        "Bonjour {{ nom_client }},\n\n"
        "Afin de garantir votre séjour, merci d’enregistrer une empreinte bancaire (caution) pour : {{ motif }}.\n"
        "Montant autorisé : {{ montant }} (aucun débit immédiat n’est effectué sur votre carte).\n"
        "Date limite : {{ date_expiration }}\n\n"
        "{{ lien_paiement }}\n\n"
        "Cordialement,\n{{ nom_hotel }}",
    ),
    TypeModeleEmailPaiement.relance_paiement: (
        "{{ nom_hotel }} — Rappel de paiement ({{ montant }})",
        "Bonjour {{ nom_client }},\n\n"
        "Nous nous permettons de vous relancer concernant le paiement en attente pour : {{ motif }}.\n"
        "Montant : {{ montant }}\n"
        "Date limite : {{ date_expiration }}\n\n"
        "{{ lien_paiement }}\n\n"
        "Si vous avez déjà effectué ce règlement, merci de ne pas tenir compte de ce message.\n\n"
        "Cordialement,\n{{ nom_hotel }}",
    ),
    TypeModeleEmailPaiement.confirmation_paiement: (
        "{{ nom_hotel }} — Confirmation de paiement ({{ montant }})",
        "Bonjour {{ nom_client }},\n\n"
        "Nous vous confirmons la bonne réception de votre paiement.\n"
        "Motif : {{ motif }}\n"
        "Montant réglé : {{ montant }}\n"
        "Date : {{ date_paiement }}\n\n"
        "Merci pour votre confiance.\n\n"
        "Cordialement,\n{{ nom_hotel }}",
    ),
}


def _norm_type_modele(type_modele: TypeModeleEmailPaiement | str) -> TypeModeleEmailPaiement:
    try:
        return (
            type_modele
            if isinstance(type_modele, TypeModeleEmailPaiement)
            else TypeModeleEmailPaiement(type_modele)
        )
    except ValueError as erreur:
        raise ModeleEmailPaiementInvalide(f"Type de modèle e-mail invalide : {type_modele}") from erreur


def _valider_modele(sujet: str, message: str) -> tuple[str, str]:
    sujet_propre = (sujet or "").strip()
    message_propre = (message or "").strip()
    if not sujet_propre or not message_propre:
        raise ModeleEmailPaiementInvalide("Renseignez l’objet et le message.")
    if len(sujet_propre.splitlines()) != 1:
        raise ModeleEmailPaiementInvalide("L’objet doit tenir sur une seule ligne.")
    if len(sujet_propre) > _LONGUEUR_MAX_SUJET:
        raise ModeleEmailPaiementInvalide(f"L’objet ne peut pas dépasser {_LONGUEUR_MAX_SUJET} caractères.")
    for champ in (sujet_propre, message_propre):
        for variable in _VARIABLE.finditer(champ):
            if variable[1].strip() not in VARIABLES_EMAIL_PAIEMENT:
                raise ModeleEmailPaiementInvalide(f"Variable inconnue dans le modèle : {variable[0]}")
        reste = _VARIABLE.sub("", champ)
        if "{{" in reste or "}}" in reste:
            raise ModeleEmailPaiementInvalide("Entourez chaque variable avec {{ et }}.")
    return sujet_propre, message_propre


def lire_modele_email_paiement(
    type_modele: TypeModeleEmailPaiement | str,
    *,
    hotel_id: int | None = None,
) -> ModeleEmailPaiementContenu:
    """Retourne le modèle d'e-mail de paiement configuré pour l'hôtel ou le défaut."""
    modele_type = _norm_type_modele(type_modele)
    hid = exiger_hotel_id() if hotel_id is None else int(hotel_id)
    with get_session(hid) as session:
        existant = session.get(ModeleEmailPaiement, (hid, modele_type.value))
        if existant is None:
            sujet_def, msg_def = _MODELES_PAR_DEFAUT[modele_type]
            return ModeleEmailPaiementContenu(
                type_modele=modele_type,
                sujet=sujet_def,
                message=msg_def,
                personnalise=False,
            )
        return ModeleEmailPaiementContenu(
            type_modele=modele_type,
            sujet=existant.sujet,
            message=existant.message,
            personnalise=True,
        )


def lister_modeles_email_paiement(*, hotel_id: int | None = None) -> list[ModeleEmailPaiementContenu]:
    """Retourne les 4 modèles d'e-mails de paiement de l'hôtel."""
    hid = exiger_hotel_id() if hotel_id is None else int(hotel_id)
    with get_session(hid) as session:
        existants = {
            _norm_type_modele(m.type_modele): m
            for m in session.exec(select(ModeleEmailPaiement)).all()
        }
    resultat: list[ModeleEmailPaiementContenu] = []
    for type_m in TypeModeleEmailPaiement:
        existant = existants.get(type_m)
        if existant is None:
            sujet_def, msg_def = _MODELES_PAR_DEFAUT[type_m]
            resultat.append(
                ModeleEmailPaiementContenu(
                    type_modele=type_m,
                    sujet=sujet_def,
                    message=msg_def,
                    personnalise=False,
                )
            )
        else:
            resultat.append(
                ModeleEmailPaiementContenu(
                    type_modele=type_m,
                    sujet=existant.sujet,
                    message=existant.message,
                    personnalise=True,
                )
            )
    return resultat


def enregistrer_modele_email_paiement(
    type_modele: TypeModeleEmailPaiement | str,
    sujet: str,
    message: str,
) -> ModeleEmailPaiementContenu:
    """Enregistre la personnalisation d'un modèle d'e-mail de paiement (réservé admin)."""
    _, hid = _exiger_admin_hotel()
    modele_type = _norm_type_modele(type_modele)
    sujet_propre, message_propre = _valider_modele(sujet, message)
    table = ModeleEmailPaiement.__table__
    with get_session(hid) as session:
        session.execute(
            insert(table)
            .values(
                hotel_id=hid,
                type_modele=modele_type.value,
                sujet=sujet_propre,
                message=message_propre,
            )
            .on_conflict_do_update(
                index_elements=[table.c.hotel_id, table.c.type_modele],
                set_={"sujet": sujet_propre, "message": message_propre},
            )
        )
        session.commit()
    return ModeleEmailPaiementContenu(
        type_modele=modele_type,
        sujet=sujet_propre,
        message=message_propre,
        personnalise=True,
    )


def reinitialiser_modele_email_paiement(
    type_modele: TypeModeleEmailPaiement | str,
) -> ModeleEmailPaiementContenu:
    """Supprime la personnalisation d'un modèle pour revenir au texte par défaut (réservé admin)."""
    _, hid = _exiger_admin_hotel()
    modele_type = _norm_type_modele(type_modele)
    with get_session(hid) as session:
        existant = session.get(ModeleEmailPaiement, (hid, modele_type.value))
        if existant is not None:
            session.delete(existant)
            session.commit()
    sujet_def, msg_def = _MODELES_PAR_DEFAUT[modele_type]
    return ModeleEmailPaiementContenu(
        type_modele=modele_type,
        sujet=sujet_def,
        message=msg_def,
        personnalise=False,
    )


def _construire_html_email_paiement(
    *,
    nom_hotel: str,
    motif: str,
    montant_texte: str,
    message_texte: str,
    type_modele: TypeModeleEmailPaiement,
    type_operation: TypeOperationPaiement,
    url_publique: str,
    date_reference_libelle: str,
    date_reference_valeur: str,
) -> str:
    paragraphes = []
    for ligne in (message_texte or "").replace("\r\n", "\n").split("\n"):
        propre = ligne.strip()
        if not propre:
            continue
        paragraphes.append(
            f'<p style="margin:0 0 10px;font-size:14px;line-height:1.55;color:#1e293b;">'
            f"{html.escape(propre, quote=False)}</p>"
        )
    corps_texte_html = "".join(paragraphes)

    if type_modele == TypeModeleEmailPaiement.confirmation_paiement:
        badge_html = (
            '<div style="display:inline-block;padding:4px 10px;border-radius:999px;'
            'background:#dcfce7;color:#166534;font-size:12px;font-weight:700;margin-bottom:12px;">'
            "Paiement confirmé</div>"
        )
        bloc_action = ""
    else:
        est_caution = type_operation == TypeOperationPaiement.preautorisation
        libelle_btn = "Enregistrer ma caution" if est_caution else "Procéder au paiement sécurisé"
        badge_html = (
            '<div style="display:inline-block;padding:4px 10px;border-radius:999px;'
            'background:#dbeafe;color:#1e40af;font-size:12px;font-weight:700;margin-bottom:12px;">'
            f'{"Empreinte bancaire (caution)" if est_caution else "Paiement sécurisé"}</div>'
        )
        url_echappee = html.escape(url_publique, quote=True)
        bloc_action = (
            '<div style="margin:18px 0 12px;text-align:center;">'
            f'<a href="{url_echappee}" '
            'style="display:inline-block;padding:12px 22px;border-radius:8px;'
            'background:#1d4ed8;color:#ffffff;font-weight:700;font-size:14px;text-decoration:none;">'
            f"{html.escape(libelle_btn)}</a></div>"
            '<p style="margin:0;font-size:12px;color:#64748b;word-break:break-all;text-align:center;">'
            f'Lien direct : <a href="{url_echappee}" style="color:#1d4ed8;">'
            f"{html.escape(url_publique, quote=False)}</a></p>"
        )

    ligne_date = ""
    if date_reference_valeur:
        ligne_date = (
            '<div style="display:flex;justify-content:space-between;gap:12px;font-size:13px;margin-top:6px;">'
            f'<span style="color:#64748b;">{html.escape(date_reference_libelle)}</span>'
            f'<span style="color:#0f172a;font-weight:600;">{html.escape(date_reference_valeur)}</span>'
            "</div>"
        )

    return (
        '<!DOCTYPE html><html lang="fr"><body style="margin:0;padding:24px 12px;'
        'background:#f1f5f9;font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,Arial,sans-serif;">'
        '<div style="max-width:520px;margin:0 auto;background:#ffffff;border:1px solid #e2e8f0;'
        'border-radius:12px;padding:24px;">'
        f'<div style="font-size:18px;font-weight:700;color:#0f172a;margin-bottom:8px;">'
        f"{html.escape(nom_hotel, quote=False)}</div>"
        f"{badge_html}"
        '<div style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:8px;'
        'padding:12px 14px;margin-bottom:16px;">'
        '<div style="display:flex;justify-content:space-between;gap:12px;font-size:13px;">'
        '<span style="color:#64748b;">Motif</span>'
        f'<span style="color:#0f172a;font-weight:600;">{html.escape(motif, quote=False)}</span></div>'
        '<div style="display:flex;justify-content:space-between;gap:12px;font-size:15px;margin-top:6px;">'
        '<span style="color:#64748b;">Montant</span>'
        f'<span style="color:#0f172a;font-weight:700;">{html.escape(montant_texte, quote=False)}</span></div>'
        f"{ligne_date}"
        "</div>"
        f"{corps_texte_html}"
        f"{bloc_action}"
        "</div></body></html>"
    )


def _dates_sejour_texte(session, reservation_id: int) -> str:
    sejours = session.exec(
        select(Sejour.date_debut, Sejour.date_fin).where(Sejour.reservation_id == reservation_id)
    ).all()
    if not sejours:
        return ""
    debut = min(s[0] for s in sejours)
    fin = max(s[1] for s in sejours)
    return f"{debut:%d/%m/%Y} au {fin:%d/%m/%Y}"


def _valider_adresse_destinataire(brut: str | None) -> str:
    propre = (brut or "").strip()
    if not propre:
        raise ErreurPaiement("Aucune adresse e-mail valide n’est disponible pour ce client.")
    try:
        adresse = _parser_email_strict(propre, "L’adresse e-mail du destinataire")
    except ConfigurationEmailHotelInvalide as erreur:
        raise ErreurPaiement(str(erreur)) from erreur
    return adresse.addr_spec


def _charger_contexte_email(
    hid: int,
    lien_id: int,
    *,
    email: str | None,
    type_modele: TypeModeleEmailPaiement | str | None,
    email_facultatif: bool = False,
) -> tuple[ContenuEmailPaiement, str, str, str, TypeOperationPaiement, str, str]:
    with get_session_globale() as session_g:
        hotel = session_g.get(Hotel, hid)
        nom_hotel_fallback = hotel.nom if hotel is not None else "Établissement"

    with get_session(hid) as session:
        lien = session.get(LienPaiement, lien_id)
        if lien is None:
            raise ErreurPaiement("Lien de paiement introuvable.")
        maintenant = datetime.now(UTC)
        statut_eff = _statut_effectif(lien, maintenant)
        type_op = _norm_type_operation(lien.type_operation)
        reservation = session.get(Reservation, lien.reservation_id)
        client = session.get(Client, reservation.client_id) if reservation and reservation.client_id else None
        identite = session.get(IdentiteFacturation, hid)
        nom_hotel = (
            identite.nom_commercial.strip()
            if identite is not None and identite.nom_commercial and identite.nom_commercial.strip()
            else nom_hotel_fallback
        )
        tz = fuseau_hotel(session)

        if type_modele is None:
            if lien.nb_envois > 0:
                modele_choisi = TypeModeleEmailPaiement.relance_paiement
            elif type_op == TypeOperationPaiement.preautorisation:
                modele_choisi = TypeModeleEmailPaiement.preautorisation
            else:
                modele_choisi = TypeModeleEmailPaiement.lien_paiement
        else:
            modele_choisi = _norm_type_modele(type_modele)

        est_confirmation = modele_choisi == TypeModeleEmailPaiement.confirmation_paiement
        if est_confirmation:
            if _norm_statut_lien(lien.statut) not in _STATUTS_CONFIRMES_EMAIL:
                raise ErreurPaiement("La confirmation ne peut être envoyée que pour un paiement confirmé.")
            montant_centimes = (
                lien.montant_encaisse_centimes
                if lien.montant_encaisse_centimes > 0
                else lien.montant_demande_centimes
            )
            candidats_email = (
                email,
                lien.dernier_destinataire_email,
                reservation.email_occupant if reservation else None,
                client.email if client else None,
            )
        else:
            if statut_eff not in _STATUTS_PAYABLES:
                raise ErreurPaiement("Seul un lien de paiement encore actif et non expiré peut être envoyé.")
            montant_centimes = lien.montant_demande_centimes
            candidats_email = (
                email,
                reservation.email_occupant if reservation else None,
                client.email if client else None,
                lien.dernier_destinataire_email,
            )

        brut_dest = next((c.strip() for c in candidats_email if c and c.strip()), None)
        if email_facultatif:
            if brut_dest:
                try:
                    destinataire = _valider_adresse_destinataire(brut_dest)
                except ErreurPaiement:
                    destinataire = brut_dest
            else:
                destinataire = ""
        else:
            destinataire = _valider_adresse_destinataire(brut_dest)

        nom_client = (
            (reservation.nom_occupant.strip() if reservation and reservation.nom_occupant else "")
            or (client.nom.strip() if client and client.nom else "")
            or "Madame, Monsieur"
        )
        url_publique = construire_url_publique_lien(lien.jeton_public)
        montant_texte = format_euros(montant_centimes)
        expire_dt = _norm_dt(lien.expire_le)
        date_exp_texte = expire_dt.astimezone(tz).strftime("%d/%m/%Y à %H:%M") if expire_dt else ""
        paye_dt = _norm_dt(lien.paye_le)
        date_paye_texte = paye_dt.astimezone(tz).strftime("%d/%m/%Y à %H:%M") if paye_dt else ""
        dates_sejour = _dates_sejour_texte(session, lien.reservation_id)
        motif = lien.motif
        reservation_id = lien.reservation_id
        est_relance = modele_choisi == TypeModeleEmailPaiement.relance_paiement or (
            not est_confirmation and lien.nb_envois > 0
        )

    modele = lire_modele_email_paiement(modele_choisi, hotel_id=hid)
    valeurs = {
        "nom_client": nom_client,
        "montant": montant_texte,
        "lien_paiement": url_publique,
        "motif": motif,
        "date_expiration": date_exp_texte,
        "dates_sejour": dates_sejour,
        "nom_hotel": nom_hotel,
        "date_paiement": date_paye_texte,
    }

    def remplacer(correspondance: re.Match[str]) -> str:
        return valeurs[correspondance[1].strip()]

    sujet = " ".join(_VARIABLE.sub(remplacer, modele.sujet).splitlines()).strip()
    texte = _VARIABLE.sub(remplacer, modele.message).strip()

    if est_confirmation:
        ref_libelle, ref_valeur = "Date", date_paye_texte
    else:
        ref_libelle, ref_valeur = "Date limite", date_exp_texte

    contenu_html = _construire_html_email_paiement(
        nom_hotel=nom_hotel,
        motif=motif,
        montant_texte=montant_texte,
        message_texte=texte,
        type_modele=modele_choisi,
        type_operation=type_op,
        url_publique=url_publique,
        date_reference_libelle=ref_libelle,
        date_reference_valeur=ref_valeur,
    )
    contenu = ContenuEmailPaiement(
        type_modele=modele_choisi,
        lien_id=lien_id,
        reservation_id=reservation_id,
        destinataire=destinataire,
        sujet=sujet,
        texte=texte,
        contenu_html=contenu_html,
        url_publique=url_publique,
        est_relance=est_relance,
    )
    return contenu, nom_hotel, motif, montant_texte, type_op, ref_libelle, ref_valeur


def preparer_contenu_email_paiement(
    lien_id: int,
    *,
    email: str | None = None,
    type_modele: TypeModeleEmailPaiement | str | None = None,
    hotel_id: int | None = None,
    email_facultatif: bool = False,
) -> ContenuEmailPaiement:
    """Prépare l'objet, le texte brut et le HTML d'un e-mail de paiement ou de confirmation."""
    hid = exiger_hotel_id() if hotel_id is None else int(hotel_id)
    contenu, *_ = _charger_contexte_email(
        hid,
        lien_id,
        email=email,
        type_modele=type_modele,
        email_facultatif=email_facultatif,
    )
    return contenu


def _finaliser_sujet_et_message(
    contenu: ContenuEmailPaiement,
    *,
    sujet: str | None,
    message: str | None,
    nom_hotel: str,
    motif: str,
    montant_texte: str,
    type_op: TypeOperationPaiement,
    ref_libelle: str,
    ref_valeur: str,
) -> tuple[str, str, str]:
    if sujet is None:
        sujet_final = contenu.sujet
    else:
        sujet_final = " ".join(sujet.splitlines()).strip()
        if not sujet_final:
            raise ErreurPaiement("L’objet de l’e-mail est obligatoire.")
    if message is None:
        texte_final = contenu.texte
        html_final = contenu.contenu_html
    else:
        texte_final = message.strip()
        if not texte_final:
            raise ErreurPaiement("Le message de l’e-mail est obligatoire.")
        html_final = _construire_html_email_paiement(
            nom_hotel=nom_hotel,
            motif=motif,
            montant_texte=montant_texte,
            message_texte=texte_final,
            type_modele=contenu.type_modele,
            type_operation=type_op,
            url_publique=contenu.url_publique,
            date_reference_libelle=ref_libelle,
            date_reference_valeur=ref_valeur,
        )
    return sujet_final, texte_final, html_final


def envoyer_lien_paiement_par_email(
    lien_id: int,
    *,
    email: str | None = None,
    sujet: str | None = None,
    message: str | None = None,
    cc: Sequence[str] = (),
    type_modele: TypeModeleEmailPaiement | str | None = None,
    user_id: int | None = None,
    hotel_id: int | None = None,
) -> ResultatEnvoiLienPaiement:
    """Envoie ou relance un lien de paiement par e-mail via le compte e-mail de l'hôtel."""
    if type_modele is not None and _norm_type_modele(type_modele) == TypeModeleEmailPaiement.confirmation_paiement:
        raise ErreurPaiement("Utilisez envoyer_confirmation_paiement_par_email pour envoyer une confirmation.")
    hid = exiger_hotel_id() if hotel_id is None else int(hotel_id)
    contenu, nom_hotel, motif, montant_texte, type_op, ref_libelle, ref_valeur = _charger_contexte_email(
        hid, lien_id, email=email, type_modele=type_modele
    )
    sujet_final, texte_final, html_final = _finaliser_sujet_et_message(
        contenu,
        sujet=sujet,
        message=message,
        nom_hotel=nom_hotel,
        motif=motif,
        montant_texte=montant_texte,
        type_op=type_op,
        ref_libelle=ref_libelle,
        ref_valeur=ref_valeur,
    )
    resultat = envoyer_email_hotel(
        contenu.destinataire,
        sujet_final,
        texte_final,
        html_final,
        cc=cc,
        hotel_id=hid,
    )

    maintenant = datetime.now(UTC)
    with get_session(hid) as session:
        lien = session.exec(select(LienPaiement).where(LienPaiement.id == lien_id).with_for_update()).first()
        if lien is None:
            raise ErreurPaiement("Lien de paiement introuvable.")
        est_relance = lien.nb_envois > 0 or contenu.type_modele == TypeModeleEmailPaiement.relance_paiement
        lien.nb_envois = int(lien.nb_envois) + 1
        lien.dernier_envoi_le = maintenant
        lien.dernier_destinataire_email = contenu.destinataire
        session.add(lien)

        action = "Relance de lien de paiement envoyée" if est_relance else "Lien de paiement envoyé"
        description = f"{action} par e-mail à {contenu.destinataire} — {lien.motif}"
        if resultat.redirige_staging:
            description += f" (redirigé vers {', '.join(resultat.destinataires_effectifs)} en test)"
        session.add(
            Historique(
                reservation_id=lien.reservation_id,
                user_id=user_id,
                description=description,
                date=maintenant,
            )
        )
        session.commit()
        nb_envois = lien.nb_envois

    return ResultatEnvoiLienPaiement(
        resultat_envoi=resultat,
        lien_id=lien_id,
        type_modele=contenu.type_modele,
        destinataire=contenu.destinataire,
        sujet=sujet_final,
        nb_envois=nb_envois,
    )


def envoyer_confirmation_paiement_par_email(
    lien_id: int,
    *,
    email: str | None = None,
    sujet: str | None = None,
    message: str | None = None,
    cc: Sequence[str] = (),
    user_id: int | None = None,
    hotel_id: int | None = None,
) -> ResultatEnvoiLienPaiement:
    """Envoie manuellement ou automatiquement l'e-mail de confirmation de paiement sans incrémenter nb_envois."""
    hid = exiger_hotel_id() if hotel_id is None else int(hotel_id)
    contenu, nom_hotel, motif, montant_texte, type_op, ref_libelle, ref_valeur = _charger_contexte_email(
        hid,
        lien_id,
        email=email,
        type_modele=TypeModeleEmailPaiement.confirmation_paiement,
    )
    sujet_final, texte_final, html_final = _finaliser_sujet_et_message(
        contenu,
        sujet=sujet,
        message=message,
        nom_hotel=nom_hotel,
        motif=motif,
        montant_texte=montant_texte,
        type_op=type_op,
        ref_libelle=ref_libelle,
        ref_valeur=ref_valeur,
    )
    resultat = envoyer_email_hotel(
        contenu.destinataire,
        sujet_final,
        texte_final,
        html_final,
        cc=cc,
        hotel_id=hid,
    )

    maintenant = datetime.now(UTC)
    with get_session(hid) as session:
        lien = session.get(LienPaiement, lien_id)
        if lien is None:
            raise ErreurPaiement("Lien de paiement introuvable.")
        description = f"Confirmation de paiement envoyée par e-mail à {contenu.destinataire} — {lien.motif}"
        if resultat.redirige_staging:
            description += f" (redirigé vers {', '.join(resultat.destinataires_effectifs)} en test)"
        session.add(
            Historique(
                reservation_id=lien.reservation_id,
                user_id=user_id,
                description=description,
                date=maintenant,
            )
        )
        session.commit()
        nb_envois = int(lien.nb_envois)

    return ResultatEnvoiLienPaiement(
        resultat_envoi=resultat,
        lien_id=lien_id,
        type_modele=TypeModeleEmailPaiement.confirmation_paiement,
        destinataire=contenu.destinataire,
        sujet=sujet_final,
        nb_envois=nb_envois,
    )


def tenter_envoi_confirmation_paiement_auto(hotel_id: int, lien_id: int) -> ResultatEnvoiLienPaiement | None:
    """Envoi best-effort de l'e-mail de confirmation après encaissement confirmé (ne lève jamais)."""
    try:
        if not messagerie_hotel_disponible(hotel_id):
            return None
        return envoyer_confirmation_paiement_par_email(lien_id, hotel_id=hotel_id)
    except Exception:
        _LOGGER.warning(
            "Envoi automatique de confirmation de paiement ignoré (hotel_id=%s, lien_id=%s)",
            hotel_id,
            lien_id,
            exc_info=True,
        )
        return None


def preparer_brouillon_email_paiement(
    lien_id: int,
    *,
    email: str | None = None,
    sujet: str | None = None,
    message: str | None = None,
    type_modele: TypeModeleEmailPaiement | str | None = None,
    hotel_id: int | None = None,
) -> tuple[str, bytes]:
    """Construit un brouillon .eml (X-Unsent: 1) texte + HTML prêt à ouvrir dans un client mail."""
    hid = exiger_hotel_id() if hotel_id is None else int(hotel_id)
    contenu, nom_hotel, motif, montant_texte, type_op, ref_libelle, ref_valeur = _charger_contexte_email(
        hid, lien_id, email=email, type_modele=type_modele
    )
    sujet_final, texte_final, html_final = _finaliser_sujet_et_message(
        contenu,
        sujet=sujet,
        message=message,
        nom_hotel=nom_hotel,
        motif=motif,
        montant_texte=montant_texte,
        type_op=type_op,
        ref_libelle=ref_libelle,
        ref_valeur=ref_valeur,
    )
    with get_session(hid) as session:
        lien = session.get(LienPaiement, lien_id)
        suffixe = lien.uuid[:8] if lien is not None else str(lien_id)

    msg = EmailMessage(policy=policy.SMTP)
    msg["X-Unsent"] = "1"
    msg["To"] = Address(addr_spec=contenu.destinataire)
    msg["Subject"] = sujet_final
    msg.set_content(texte_final, subtype="plain", charset="utf-8")
    msg.add_alternative(html_final, subtype="html", charset="utf-8")

    prefixe = (
        "confirmation-paiement"
        if contenu.type_modele == TypeModeleEmailPaiement.confirmation_paiement
        else "lien-paiement"
    )
    return f"{prefixe}-{suffixe}.eml", msg.as_bytes()


def generer_qrcode_url_svg(url: str, *, scale: int = 5, border: int = 2) -> str:
    """Génère un QR code SVG vectoriel net pour une URL donnée."""
    propre = (url or "").strip()
    if not propre:
        raise ErreurPaiement("L’URL pour le QR code est obligatoire.")
    qr = segno.make(propre, error="m")
    tampon = io.BytesIO()
    qr.save(tampon, kind="svg", xmldecl=False, scale=scale, border=border, dark="#0f172a", light="#ffffff")
    return tampon.getvalue().decode("utf-8").strip()


def generer_qrcode_lien_svg(
    lien_id: int,
    *,
    scale: int = 5,
    hotel_id: int | None = None,
) -> QrCodeLienPaiement:
    """Génère le QR code SVG et sa data URI base64 pour un lien de paiement de l'hôtel courant."""
    hid = exiger_hotel_id() if hotel_id is None else int(hotel_id)
    with get_session(hid) as session:
        lien = session.get(LienPaiement, lien_id)
        if lien is None:
            raise ErreurPaiement("Lien de paiement introuvable.")
        url_publique = construire_url_publique_lien(lien.jeton_public)
    svg = generer_qrcode_url_svg(url_publique, scale=scale)
    data_uri = "data:image/svg+xml;base64," + base64.b64encode(svg.encode("utf-8")).decode("ascii")
    return QrCodeLienPaiement(
        lien_id=lien_id,
        url_publique=url_publique,
        svg=svg,
        data_uri=data_uri,
    )
