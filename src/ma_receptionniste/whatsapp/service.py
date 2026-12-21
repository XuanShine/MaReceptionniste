"""Moteur métier WhatsApp (webhooks idempotents, Coexistence, médias S3 et envois)."""

from __future__ import annotations

import hmac
import json
import logging
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import PurePosixPath
from typing import Any, Literal
from uuid import uuid4

import httpx
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from ma_receptionniste.cache_redis import (
    consommer_quota_fenetre,
    ecrire_json,
    lire_json,
    publier_evenement_whatsapp,
    supprimer_cle,
)
from ma_receptionniste.chiffrement import est_production
from ma_receptionniste.db import get_session
from ma_receptionniste.facturation import format_euros
from ma_receptionniste.facturation_pdf import generer_pdf, lire_devis, lire_pdf_devis
from ma_receptionniste.models import (
    STATUTS_INACTIFS,
    Client,
    ConfigurationWhatsApp,
    ConversationWhatsApp,
    Devis,
    DirectionMessageWhatsApp,
    Facture,
    MessageWhatsApp,
    Reservation,
    Sejour,
    StatutConfigurationWhatsApp,
    StatutLienPaiement,
    StatutLivraisonWhatsApp,
    TypeFacture,
    User,
    UtilisateurHotel,
)
from ma_receptionniste.paiements import lire_lien_paiement
from ma_receptionniste.stockage import ErreurStockage, obtenir_stockage
from ma_receptionniste.tenant import contexte_hotel, exiger_hotel_id
from ma_receptionniste.whatsapp.base import (
    EXTENSIONS_PAR_MIME,
    MIMES_MEDIA_ENVOI_AUTORISES,
    TAILLE_MAX_MEDIA_OCTETS,
    ConfigurationWhatsAppInvalide,
    EnvoiWhatsAppBloqueHorsProd,
    ErreurWhatsApp,
    Fenetre24hExpiree,
    QuotaWhatsAppDepasse,
    SignatureWebhookWhatsAppInvalide,
    expiration_fenetre_24h,
    fenetre_24h_ouverte,
    normaliser_wa_id,
)
from ma_receptionniste.whatsapp.client_dualhook import TemplateWhatsApp
from ma_receptionniste.whatsapp.configurations import (
    charger_contexte_client_whatsapp,
    creer_client_depuis_contexte,
    resoudre_route_webhook,
)
from ma_receptionniste.whatsapp.webhook_parser import (
    EvenementMessageEntrant,
    parser_webhook_whatsapp,
    verifier_signature_meta,
)

_LOGGER = logging.getLogger(__name__)
_LONGUEUR_MAX_APERCU = 280
_TTL_CACHE_TEMPLATES_SECONDES = 300
_DEFAUT_RATE_LIMIT_ENVOI_PAR_MINUTE = 60

_RANG_STATUT_LIVRAISON: dict[StatutLivraisonWhatsApp, int] = {
    StatutLivraisonWhatsApp.recu: 0,
    StatutLivraisonWhatsApp.en_attente: 0,
    StatutLivraisonWhatsApp.envoye: 1,
    StatutLivraisonWhatsApp.distribue: 2,
    StatutLivraisonWhatsApp.lu: 3,
    StatutLivraisonWhatsApp.echoue: 2,
}

_STATUTS_LIEN_PAYABLES = frozenset(
    {
        StatutLienPaiement.en_attente,
        StatutLienPaiement.en_cours,
        StatutLienPaiement.echoue,
    }
)


@dataclass(frozen=True)
class ResumeConversationWhatsApp:
    id: int
    wa_id: str | None
    bsuid: str | None
    cle_contact: str
    nom_profil_whatsapp: str | None
    client_id: int | None
    client_nom: str | None
    reservation_id: int | None
    reservation_uuid: str | None
    reservation_libelle: str | None
    dernier_message_le: datetime | None
    dernier_message_client_le: datetime | None
    dernier_apercu: str | None
    nb_non_lus: int
    archivee: bool
    fenetre_ouverte: bool
    fenetre_expire_le: datetime | None


@dataclass(frozen=True)
class ResumeMessageWhatsApp:
    id: int
    conversation_id: int
    wamid: str
    direction: DirectionMessageWhatsApp
    type_message: str
    corps_texte: str | None
    template_nom: str | None
    reply_to_wamid: str | None
    media_id_meta: str | None
    media_disponible: bool
    media_mime: str | None
    media_nom: str | None
    media_taille: int | None
    statut_livraison: StatutLivraisonWhatsApp
    erreur_code: str | None
    erreur_detail: str | None
    modifie: bool
    supprime: bool
    horodate_whatsapp: datetime
    envoye_par_user_id: int | None
    auteur: str | None = None


@dataclass(frozen=True)
class DocumentReservationWhatsApp:
    type_doc: Literal["facture", "devis"]
    id: int
    libelle: str
    date_emission: date
    total_centimes: int


def _en_utc(valeur: datetime | None) -> datetime | None:
    if valeur is None:
        return None
    if valeur.tzinfo is None:
        return valeur.replace(tzinfo=UTC)
    return valeur.astimezone(UTC)


def _norm_direction(valeur: DirectionMessageWhatsApp | str) -> DirectionMessageWhatsApp:
    return valeur if isinstance(valeur, DirectionMessageWhatsApp) else DirectionMessageWhatsApp(valeur)


def _norm_statut_livraison(valeur: StatutLivraisonWhatsApp | str) -> StatutLivraisonWhatsApp:
    return valeur if isinstance(valeur, StatutLivraisonWhatsApp) else StatutLivraisonWhatsApp(valeur)


def _tronquer_apercu(texte: str | None, type_message: str = "text", media_nom: str | None = None) -> str:
    propre = " ".join((texte or "").splitlines()).strip()
    if not propre:
        if type_message == "image":
            propre = "[Image]"
        elif type_message == "document":
            propre = f"[Document] {media_nom}" if media_nom else "[Document]"
        elif type_message == "audio":
            propre = "[Message vocal]"
        elif type_message == "video":
            propre = "[Vidéo]"
        elif type_message == "template":
            propre = "[Modèle WhatsApp]"
        elif type_message == "reaction":
            propre = "[Réaction]"
        else:
            propre = "[Message]"
    if len(propre) <= _LONGUEUR_MAX_APERCU:
        return propre
    return propre[: _LONGUEUR_MAX_APERCU - 1] + "…"


def _verifier_envoi_autorise() -> None:
    if est_production():
        return
    if (os.environ.get("WHATSAPP_AUTORISER_ENVOI_HORS_PROD") or "").strip() == "1":
        return
    raise EnvoiWhatsAppBloqueHorsProd()


def _rate_limit_envoi_par_minute() -> int:
    brut = (os.environ.get("WHATSAPP_RATE_LIMIT_PAR_MINUTE") or "").strip()
    try:
        valeur = int(brut)
    except ValueError:
        return _DEFAUT_RATE_LIMIT_ENVOI_PAR_MINUTE
    return valeur if valeur > 0 else _DEFAUT_RATE_LIMIT_ENVOI_PAR_MINUTE


def _consommer_quota_envoi(hotel_id: int) -> None:
    autorise, _, _ = consommer_quota_fenetre(
        f"whatsapp_envoi:{hotel_id}",
        limite=_rate_limit_envoi_par_minute(),
        fenetre_secondes=60,
    )
    if not autorise:
        raise QuotaWhatsAppDepasse()


def _extension_pour_media(mime_type: str | None, nom_fichier: str | None) -> str:
    if nom_fichier:
        suffixe = PurePosixPath(nom_fichier).suffix.lower()
        if suffixe and len(suffixe) <= 10 and suffixe[1:].isalnum():
            return suffixe
    mime_propre = (mime_type or "").split(";", 1)[0].strip().lower()
    return EXTENSIONS_PAR_MIME.get(mime_propre, ".bin")


def _type_media_pour_mime(mime_type: str) -> Literal["image", "document"]:
    return "image" if mime_type.startswith("image/") else "document"


def _resumer_message(msg: MessageWhatsApp, auteur: str | None = None) -> ResumeMessageWhatsApp:
    return ResumeMessageWhatsApp(
        id=msg.id or 0,
        conversation_id=msg.conversation_id,
        wamid=msg.wamid,
        direction=_norm_direction(msg.direction),
        type_message=msg.type_message,
        corps_texte=msg.corps_texte,
        template_nom=msg.template_nom,
        reply_to_wamid=msg.reply_to_wamid,
        media_id_meta=msg.media_id_meta,
        media_disponible=bool(msg.media_cle_s3),
        media_mime=msg.media_mime,
        media_nom=msg.media_nom,
        media_taille=msg.media_taille,
        statut_livraison=_norm_statut_livraison(msg.statut_livraison),
        erreur_code=msg.erreur_code,
        erreur_detail=msg.erreur_detail,
        modifie=bool(msg.modifie),
        supprime=bool(msg.supprime),
        horodate_whatsapp=_en_utc(msg.horodate_whatsapp) or datetime.now(UTC),
        envoye_par_user_id=msg.envoye_par_user_id,
        auteur=auteur,
    )


def _selectionner_reservation_principale(
    session: Session,
    *,
    client_id: int | None,
    wa_id: str | None,
) -> int | None:
    """Choisit la réservation active ou prochaine correspondant à un client ou numéro."""
    candidats_ids: set[int] = set()
    if client_id is not None:
        ids_client = session.exec(
            select(Reservation.id).where(
                Reservation.client_id == client_id,
                Reservation.statut.notin_(list(STATUTS_INACTIFS)),
            )
        ).all()
        candidats_ids.update(rid for rid in ids_client if rid is not None)

    if wa_id and not candidats_ids:
        resas_tel = session.exec(
            select(Reservation.id, Reservation.telephone_occupant).where(
                Reservation.telephone_occupant.is_not(None),
                Reservation.statut.notin_(list(STATUTS_INACTIFS)),
            )
        ).all()
        for rid, tel in resas_tel:
            if rid is not None and normaliser_wa_id(tel) == wa_id:
                candidats_ids.add(rid)

    if not candidats_ids:
        return None

    aujourd_hui = date.today()
    sejours = session.exec(
        select(Sejour.reservation_id, Sejour.date_debut, Sejour.date_fin).where(
            Sejour.reservation_id.in_(list(candidats_ids))
        )
    ).all()
    par_resa: dict[int, tuple[date, date]] = {}
    for rid, d1, d2 in sejours:
        if rid not in par_resa:
            par_resa[rid] = (d1, d2)
        else:
            min_d, max_d = par_resa[rid]
            par_resa[rid] = (min(min_d, d1), max(max_d, d2))

    def _cle_tri(rid: int) -> tuple[int, int, int]:
        periode = par_resa.get(rid)
        if periode is None:
            return (3, 99999, -rid)
        d1, d2 = periode
        if d1 <= aujourd_hui < d2:
            return (0, 0, -rid)
        if d1 >= aujourd_hui:
            return (1, (d1 - aujourd_hui).days, -rid)
        return (2, (aujourd_hui - d2).days, -rid)

    return min(candidats_ids, key=_cle_tri)


def _rapprocher_client_et_reservation(session: Session, wa_id: str | None) -> tuple[int | None, int | None]:
    if not wa_id:
        return None, None
    client_id: int | None = None
    clients = session.exec(select(Client.id, Client.telephone).where(Client.telephone.is_not(None))).all()
    for cid, tel in clients:
        if cid is not None and normaliser_wa_id(tel) == wa_id:
            client_id = cid
            break
    resa_id = _selectionner_reservation_principale(session, client_id=client_id, wa_id=wa_id)
    if client_id is None and resa_id is not None:
        resa = session.get(Reservation, resa_id)
        if resa is not None:
            client_id = resa.client_id
    return client_id, resa_id


def _libelle_reservations(session: Session, reservation_ids: set[int]) -> dict[int, tuple[str, str]]:
    if not reservation_ids:
        return {}
    resas = session.exec(select(Reservation).where(Reservation.id.in_(list(reservation_ids)))).all()
    sejours = session.exec(
        select(Sejour.reservation_id, Sejour.date_debut, Sejour.date_fin).where(
            Sejour.reservation_id.in_(list(reservation_ids))
        )
    ).all()
    periodes: dict[int, tuple[date, date]] = {}
    for rid, d1, d2 in sejours:
        if rid not in periodes:
            periodes[rid] = (d1, d2)
        else:
            p1, p2 = periodes[rid]
            periodes[rid] = (min(p1, d1), max(p2, d2))

    resultat: dict[int, tuple[str, str]] = {}
    for resa in resas:
        if resa.id is None:
            continue
        nom = (resa.nom_occupant or "").strip() or (f"Résa #{resa.rcode}" if resa.rcode else f"Résa #{resa.id}")
        periode = periodes.get(resa.id)
        if periode is not None:
            libelle = f"{nom} ({periode[0].strftime('%d/%m')} → {periode[1].strftime('%d/%m')})"
        else:
            libelle = nom
        resultat[resa.id] = (resa.uuid, libelle)
    return resultat


def _construire_resumes_conversations(
    session: Session,
    conversations: Sequence[ConversationWhatsApp],
) -> list[ResumeConversationWhatsApp]:
    if not conversations:
        return []
    client_ids = {c.client_id for c in conversations if c.client_id is not None}
    resa_ids = {c.reservation_id for c in conversations if c.reservation_id is not None}

    clients_noms: dict[int, str] = {}
    if client_ids:
        for cid, nom in session.exec(select(Client.id, Client.nom).where(Client.id.in_(list(client_ids)))).all():
            if cid is not None:
                clients_noms[cid] = nom

    infos_resas = _libelle_reservations(session, resa_ids)
    maintenant = datetime.now(UTC)

    resumes: list[ResumeConversationWhatsApp] = []
    for conv in conversations:
        resa_uuid, resa_libelle = (
            infos_resas.get(conv.reservation_id, (None, None)) if conv.reservation_id else (None, None)
        )
        dernier_client = _en_utc(conv.dernier_message_client_le)
        resumes.append(
            ResumeConversationWhatsApp(
                id=conv.id or 0,
                wa_id=conv.wa_id,
                bsuid=conv.bsuid,
                cle_contact=conv.cle_contact,
                nom_profil_whatsapp=conv.nom_profil_whatsapp,
                client_id=conv.client_id,
                client_nom=clients_noms.get(conv.client_id) if conv.client_id else None,
                reservation_id=conv.reservation_id,
                reservation_uuid=resa_uuid,
                reservation_libelle=resa_libelle,
                dernier_message_le=_en_utc(conv.dernier_message_le),
                dernier_message_client_le=dernier_client,
                dernier_apercu=conv.dernier_apercu,
                nb_non_lus=int(conv.nb_non_lus or 0),
                archivee=bool(conv.archivee),
                fenetre_ouverte=fenetre_24h_ouverte(dernier_client, maintenant=maintenant),
                fenetre_expire_le=expiration_fenetre_24h(dernier_client),
            )
        )
    return resumes


def verifier_challenge_webhook(
    token: str,
    mode: str | None,
    verify_token: str | None,
    challenge: str | None,
) -> str:
    """Valide le handshake GET Meta/Dualhook et retourne hub.challenge."""
    route = resoudre_route_webhook(token)
    if route is None:
        raise ConfigurationWhatsAppInvalide("Route webhook inconnue.")
    hotel_id, config_id = route
    with contexte_hotel(hotel_id):
        with get_session(hotel_id) as session:
            ctx = charger_contexte_client_whatsapp(session, exiger_actif=False)
            if ctx.config_id != config_id:
                raise ConfigurationWhatsAppInvalide("Configuration webhook incohérente.")
    if mode != "subscribe" or not verify_token or not ctx.verify_token:
        raise SignatureWebhookWhatsAppInvalide("Challenge webhook refusé.")
    if not hmac.compare_digest(verify_token, ctx.verify_token):
        raise SignatureWebhookWhatsAppInvalide("verify_token invalide.")
    return str(challenge or "")


def _appliquer_message_entrant(
    session: Session,
    *,
    hotel_id: int,
    evt: EvenementMessageEntrant,
    maintenant: datetime,
) -> tuple[int | None, tuple[int, int, str] | None]:
    existant = session.exec(select(MessageWhatsApp.id).where(MessageWhatsApp.wamid == evt.wamid)).first()
    if existant is not None:
        return None, None

    cle_contact = evt.wa_id or evt.bsuid
    if not cle_contact:
        return None, None

    conv = session.exec(
        select(ConversationWhatsApp).where(ConversationWhatsApp.cle_contact == cle_contact)
    ).first()
    if conv is None:
        client_id, resa_id = _rapprocher_client_et_reservation(session, evt.wa_id)
        conv = ConversationWhatsApp(
            hotel_id=hotel_id,
            wa_id=evt.wa_id,
            bsuid=evt.bsuid,
            cle_contact=cle_contact,
            nom_profil_whatsapp=evt.nom_profil,
            client_id=client_id,
            reservation_id=resa_id,
            cree_le=maintenant,
            modifie_le=maintenant,
        )
        session.add(conv)
        session.flush()
    else:
        if evt.wa_id and not conv.wa_id:
            conv.wa_id = evt.wa_id
        if evt.bsuid and not conv.bsuid:
            conv.bsuid = evt.bsuid
        if evt.nom_profil and evt.direction == "entrant":
            conv.nom_profil_whatsapp = evt.nom_profil
        if conv.client_id is None and conv.wa_id:
            cid, rid = _rapprocher_client_et_reservation(session, conv.wa_id)
            if cid is not None:
                conv.client_id = cid
            if conv.reservation_id is None and rid is not None:
                conv.reservation_id = rid

    assert conv.id is not None
    direction = (
        DirectionMessageWhatsApp.sortant_telephone
        if evt.direction == "sortant_telephone"
        else DirectionMessageWhatsApp.entrant
    )
    statut_initial = (
        StatutLivraisonWhatsApp.envoye
        if direction == DirectionMessageWhatsApp.sortant_telephone
        else StatutLivraisonWhatsApp.recu
    )
    message = MessageWhatsApp(
        hotel_id=hotel_id,
        conversation_id=conv.id,
        wamid=evt.wamid,
        direction=direction,
        type_message=evt.type_message,
        corps_texte=evt.corps_texte,
        reply_to_wamid=evt.reply_to_wamid,
        media_id_meta=evt.media_id_meta,
        media_mime=evt.media_mime,
        media_nom=evt.media_nom,
        statut_livraison=statut_initial,
        erreur_code=evt.erreur_code,
        erreur_detail=evt.erreur_detail,
        horodate_whatsapp=_en_utc(evt.horodate_whatsapp) or maintenant,
        cree_le=maintenant,
    )
    try:
        with session.begin_nested():
            session.add(message)
            session.flush()
    except IntegrityError:
        return None, None

    horodate_msg = _en_utc(evt.horodate_whatsapp) or maintenant
    dernier_actuel = _en_utc(conv.dernier_message_le)
    if dernier_actuel is None or horodate_msg >= dernier_actuel:
        conv.dernier_message_le = horodate_msg
        conv.dernier_apercu = _tronquer_apercu(evt.corps_texte, evt.type_message, evt.media_nom)

    if direction == DirectionMessageWhatsApp.entrant and not evt.est_historique:
        dernier_client = _en_utc(conv.dernier_message_client_le)
        if dernier_client is None or horodate_msg >= dernier_client:
            conv.dernier_message_client_le = horodate_msg
        conv.nb_non_lus = int(conv.nb_non_lus or 0) + 1
        conv.archivee = False

    conv.modifie_le = maintenant
    session.add(conv)

    media_job: tuple[int, int, str] | None = None
    if evt.media_id_meta and message.id is not None:
        media_job = (hotel_id, message.id, evt.media_id_meta)
    return conv.id, media_job


def _appliquer_statut_monotone(
    session: Session,
    *,
    wamid: str,
    nouveau_statut: StatutLivraisonWhatsApp,
    erreur_code: str | None,
    erreur_detail: str | None,
) -> int | None:
    message = session.exec(select(MessageWhatsApp).where(MessageWhatsApp.wamid == wamid)).first()
    if message is None:
        return None
    actuel = _norm_statut_livraison(message.statut_livraison)
    if nouveau_statut == StatutLivraisonWhatsApp.echoue:
        if actuel == StatutLivraisonWhatsApp.lu:
            return None
        message.statut_livraison = StatutLivraisonWhatsApp.echoue
        message.erreur_code = erreur_code
        message.erreur_detail = erreur_detail
    else:
        if actuel == StatutLivraisonWhatsApp.echoue:
            return None
        if _RANG_STATUT_LIVRAISON[nouveau_statut] <= _RANG_STATUT_LIVRAISON[actuel]:
            return None
        message.statut_livraison = nouveau_statut
    session.add(message)
    return message.conversation_id


def traiter_webhook_whatsapp(
    token: str,
    payload_brut: bytes,
    headers: Mapping[str, str],
) -> tuple[dict[str, Any], list[tuple[int, int, str]]]:
    """Valide, persiste et rend idempotent un webhook WhatsApp sous RLS."""
    route = resoudre_route_webhook(token)
    if route is None:
        raise ConfigurationWhatsAppInvalide("Route webhook inconnue.")
    hotel_id, config_id = route
    maintenant = datetime.now(UTC)

    conversations_modifiees: set[int] = set()
    medias_a_telecharger: list[tuple[int, int, str]] = []
    invalider_templates = False

    with contexte_hotel(hotel_id):
        with get_session(hotel_id) as session:
            ctx = charger_contexte_client_whatsapp(session, exiger_actif=False)
            if ctx.config_id != config_id:
                raise ConfigurationWhatsAppInvalide("Configuration webhook incohérente.")

            if ctx.app_secret:
                headers_lower = {str(k).lower(): str(v) for k, v in headers.items()}
                sig = headers_lower.get("x-hub-signature-256")
                if not verifier_signature_meta(payload_brut, sig, ctx.app_secret):
                    raise SignatureWebhookWhatsAppInvalide(
                        "Signature X-Hub-Signature-256 invalide.",
                        status_code=401,
                    )

            try:
                payload = json.loads(payload_brut.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as erreur:
                raise ErreurWhatsApp("Corps JSON webhook invalide.") from erreur

            resultat = parser_webhook_whatsapp(
                payload,
                expected_waba_id=ctx.waba_id,
                expected_phone_number_id=ctx.phone_number_id,
            )

            config = session.get(ConfigurationWhatsApp, ctx.config_id)
            if config is not None:
                config.dernier_webhook_le = maintenant
                session.add(config)

            for evt_msg in resultat.messages:
                conv_id, media_job = _appliquer_message_entrant(
                    session,
                    hotel_id=hotel_id,
                    evt=evt_msg,
                    maintenant=maintenant,
                )
                if conv_id is not None:
                    conversations_modifiees.add(conv_id)
                if media_job is not None:
                    medias_a_telecharger.append(media_job)

            for evt_edit in resultat.editions:
                msg = session.exec(
                    select(MessageWhatsApp).where(MessageWhatsApp.wamid == evt_edit.original_wamid)
                ).first()
                if msg is not None:
                    msg.corps_texte = evt_edit.nouveau_texte
                    msg.modifie = True
                    session.add(msg)
                    conversations_modifiees.add(msg.conversation_id)

            for evt_sup in resultat.suppressions:
                msg = session.exec(
                    select(MessageWhatsApp).where(MessageWhatsApp.wamid == evt_sup.original_wamid)
                ).first()
                if msg is not None:
                    msg.supprime = True
                    msg.corps_texte = None
                    session.add(msg)
                    conversations_modifiees.add(msg.conversation_id)

            for evt_statut in resultat.statuts:
                conv_id = _appliquer_statut_monotone(
                    session,
                    wamid=evt_statut.wamid,
                    nouveau_statut=_norm_statut_livraison(evt_statut.statut),
                    erreur_code=evt_statut.erreur_code,
                    erreur_detail=evt_statut.erreur_detail,
                )
                if conv_id is not None:
                    conversations_modifiees.add(conv_id)

            for evt_gestion in resultat.evenements_gestion:
                if evt_gestion.field in (
                    "message_template_status_update",
                    "message_template_components_update",
                ):
                    invalider_templates = True
                _LOGGER.info(
                    "Événement de gestion WhatsApp reçu (hotel=%s field=%s)",
                    hotel_id,
                    evt_gestion.field,
                )

            session.commit()

    if invalider_templates:
        supprimer_cle(f"whatsapp:templates:{hotel_id}")

    for conv_id in conversations_modifiees:
        publier_evenement_whatsapp(hotel_id, conv_id, "message")

    return (
        {
            "ok": True,
            "messages_traites": len(resultat.messages),
            "statuts_traites": len(resultat.statuts),
            "editions_traitees": len(resultat.editions),
            "suppressions_traitees": len(resultat.suppressions),
            "gestion_recue": len(resultat.evenements_gestion),
        },
        medias_a_telecharger,
    )


def telecharger_et_stocker_media_message(
    hotel_id: int,
    message_id: int,
    media_id: str,
    *,
    transport: httpx.BaseTransport | None = None,
) -> bool:
    """Télécharge un média entrant depuis Dualhook/Meta et l'archive dans Garage S3."""
    with contexte_hotel(hotel_id):
        with get_session(hotel_id) as session:
            msg = session.get(MessageWhatsApp, message_id)
            if msg is None or msg.media_cle_s3:
                return False
            ctx = charger_contexte_client_whatsapp(session, exiger_actif=False)
            nom_origine = msg.media_nom
            conv_id = msg.conversation_id

        client = creer_client_depuis_contexte(ctx, transport=transport)
        try:
            media = client.telecharger_media(media_id, taille_max_octets=TAILLE_MAX_MEDIA_OCTETS)
        except ErreurWhatsApp:
            _LOGGER.warning("Échec téléchargement média WhatsApp (hotel=%s message=%s)", hotel_id, message_id)
            return False

        ext = _extension_pour_media(media.mime_type, nom_origine)
        cle_s3 = f"hotels/{hotel_id}/whatsapp/{message_id}/{uuid4().hex[:12]}{ext}"
        try:
            obtenir_stockage().ecrire(cle_s3, media.contenu, content_type=media.mime_type)
        except ErreurStockage:
            _LOGGER.warning("Échec archivage S3 média WhatsApp (hotel=%s message=%s)", hotel_id, message_id)
            return False

        with get_session(hotel_id) as session:
            msg = session.get(MessageWhatsApp, message_id)
            if msg is None:
                return False
            msg.media_cle_s3 = cle_s3
            msg.media_mime = media.mime_type[:120]
            msg.media_taille = media.taille_octets
            if not msg.media_nom:
                msg.media_nom = f"media-{message_id}{ext}"
            session.add(msg)
            session.commit()

    publier_evenement_whatsapp(hotel_id, conv_id, "media")
    return True


def _resoudre_ou_creer_conversation(
    session: Session,
    *,
    hotel_id: int,
    cible: int | str,
    client_id: int | None = None,
    reservation_id: int | None = None,
) -> ConversationWhatsApp:
    if client_id is None and reservation_id is not None:
        resa = session.get(Reservation, reservation_id)
        if resa is not None:
            client_id = resa.client_id
    if isinstance(cible, int):
        conv = session.get(ConversationWhatsApp, cible)
        if conv is None:
            raise ErreurWhatsApp("Conversation WhatsApp introuvable.")
        if client_id is not None and conv.client_id is None:
            conv.client_id = client_id
        if reservation_id is not None and conv.reservation_id is None:
            conv.reservation_id = reservation_id
        return conv

    wa_id = normaliser_wa_id(cible)
    if not wa_id:
        raise ErreurWhatsApp("Numéro WhatsApp invalide.")
    conv = session.exec(select(ConversationWhatsApp).where(ConversationWhatsApp.cle_contact == wa_id)).first()
    if conv is None:
        auto_client_id, auto_resa_id = _rapprocher_client_et_reservation(session, wa_id)
        conv = ConversationWhatsApp(
            hotel_id=hotel_id,
            wa_id=wa_id,
            cle_contact=wa_id,
            client_id=client_id if client_id is not None else auto_client_id,
            reservation_id=reservation_id if reservation_id is not None else auto_resa_id,
        )
        session.add(conv)
        session.flush()
    else:
        if client_id is not None and conv.client_id is None:
            conv.client_id = client_id
        if reservation_id is not None and conv.reservation_id is None:
            conv.reservation_id = reservation_id
    return conv


def _destinataire_conversation(conv: ConversationWhatsApp) -> tuple[str, bool]:
    if conv.wa_id:
        return conv.wa_id, False
    if conv.bsuid:
        return conv.bsuid, True
    raise ErreurWhatsApp("Aucun identifiant destinataire disponible pour cette conversation.")


def envoyer_message_texte(
    cible: int | str,
    texte: str,
    *,
    user_id: int | None,
    reply_to_wamid: str | None = None,
    reservation_id: int | None = None,
    client_id: int | None = None,
    transport: httpx.BaseTransport | None = None,
) -> ResumeMessageWhatsApp:
    _verifier_envoi_autorise()
    corps = (texte or "").strip()
    if not corps:
        raise ErreurWhatsApp("Le message ne peut pas être vide.")
    hotel_id = exiger_hotel_id()
    _consommer_quota_envoi(hotel_id)
    maintenant = datetime.now(UTC)

    with get_session(hotel_id) as session:
        ctx = charger_contexte_client_whatsapp(session, exiger_actif=True)
        conv = _resoudre_ou_creer_conversation(
            session,
            hotel_id=hotel_id,
            cible=cible,
            client_id=client_id,
            reservation_id=reservation_id,
        )
        if not fenetre_24h_ouverte(conv.dernier_message_client_le, maintenant=maintenant):
            raise Fenetre24hExpiree()
        destinataire, est_bsuid = _destinataire_conversation(conv)
        client = creer_client_depuis_contexte(ctx, transport=transport)
        wamid = client.envoyer_texte(
            destinataire,
            corps,
            reply_to_wamid=reply_to_wamid,
            est_bsuid=est_bsuid,
        )
        assert conv.id is not None
        msg = MessageWhatsApp(
            hotel_id=hotel_id,
            conversation_id=conv.id,
            wamid=wamid,
            direction=DirectionMessageWhatsApp.sortant_pms,
            type_message="text",
            corps_texte=corps,
            reply_to_wamid=reply_to_wamid,
            statut_livraison=StatutLivraisonWhatsApp.envoye,
            horodate_whatsapp=maintenant,
            envoye_par_user_id=user_id,
            cree_le=maintenant,
        )
        session.add(msg)
        conv.dernier_message_le = maintenant
        conv.dernier_apercu = _tronquer_apercu(corps, "text")
        conv.modifie_le = maintenant
        session.add(conv)
        config = session.get(ConfigurationWhatsApp, ctx.config_id)
        if config is not None:
            config.dernier_envoi_le = maintenant
            session.add(config)
        session.commit()
        session.refresh(msg)
        resume = _resumer_message(msg)
        conv_id = conv.id

    publier_evenement_whatsapp(hotel_id, conv_id, "envoi")
    return resume


def envoyer_message_template(
    cible: int | str,
    nom_template: str,
    langue: str,
    parametres_corps: list[str] | None = None,
    *,
    apercu_texte: str | None = None,
    user_id: int | None,
    reservation_id: int | None = None,
    client_id: int | None = None,
    transport: httpx.BaseTransport | None = None,
) -> ResumeMessageWhatsApp:
    _verifier_envoi_autorise()
    hotel_id = exiger_hotel_id()
    _consommer_quota_envoi(hotel_id)
    maintenant = datetime.now(UTC)

    with get_session(hotel_id) as session:
        ctx = charger_contexte_client_whatsapp(session, exiger_actif=True)
        conv = _resoudre_ou_creer_conversation(
            session,
            hotel_id=hotel_id,
            cible=cible,
            client_id=client_id,
            reservation_id=reservation_id,
        )
        destinataire, est_bsuid = _destinataire_conversation(conv)
        client = creer_client_depuis_contexte(ctx, transport=transport)
        wamid = client.envoyer_template(
            destinataire,
            nom_template,
            langue,
            parametres_corps,
            est_bsuid=est_bsuid,
        )
        corps_affiche = (apercu_texte or "").strip() or f"Modèle : {nom_template} ({langue})"
        assert conv.id is not None
        msg = MessageWhatsApp(
            hotel_id=hotel_id,
            conversation_id=conv.id,
            wamid=wamid,
            direction=DirectionMessageWhatsApp.sortant_pms,
            type_message="template",
            corps_texte=corps_affiche,
            template_nom=nom_template[:150],
            statut_livraison=StatutLivraisonWhatsApp.envoye,
            horodate_whatsapp=maintenant,
            envoye_par_user_id=user_id,
            cree_le=maintenant,
        )
        session.add(msg)
        conv.dernier_message_le = maintenant
        conv.dernier_apercu = _tronquer_apercu(corps_affiche, "template")
        conv.modifie_le = maintenant
        session.add(conv)
        config = session.get(ConfigurationWhatsApp, ctx.config_id)
        if config is not None:
            config.dernier_envoi_le = maintenant
            session.add(config)
        session.commit()
        session.refresh(msg)
        resume = _resumer_message(msg)
        conv_id = conv.id

    publier_evenement_whatsapp(hotel_id, conv_id, "envoi")
    return resume


def envoyer_piece_jointe(
    cible: int | str,
    contenu: bytes,
    mime_type: str,
    nom_fichier: str,
    *,
    legende: str | None = None,
    user_id: int | None,
    reservation_id: int | None = None,
    client_id: int | None = None,
    transport: httpx.BaseTransport | None = None,
) -> ResumeMessageWhatsApp:
    _verifier_envoi_autorise()
    mime_propre = (mime_type or "").split(";", 1)[0].strip().lower()
    if mime_propre not in MIMES_MEDIA_ENVOI_AUTORISES:
        raise ErreurWhatsApp("Type de fichier non pris en charge (PDF, JPEG, PNG ou WebP uniquement).")
    if not contenu:
        raise ErreurWhatsApp("La pièce jointe est vide.")
    if len(contenu) > TAILLE_MAX_MEDIA_OCTETS:
        raise ErreurWhatsApp("La pièce jointe dépasse la limite de 16 Mo.")

    hotel_id = exiger_hotel_id()
    _consommer_quota_envoi(hotel_id)
    maintenant = datetime.now(UTC)
    nom_propre = (nom_fichier or f"document{_extension_pour_media(mime_propre, None)}").strip()[:255]
    type_media = _type_media_pour_mime(mime_propre)

    with get_session(hotel_id) as session:
        ctx = charger_contexte_client_whatsapp(session, exiger_actif=True)
        conv = _resoudre_ou_creer_conversation(
            session,
            hotel_id=hotel_id,
            cible=cible,
            client_id=client_id,
            reservation_id=reservation_id,
        )
        if not fenetre_24h_ouverte(conv.dernier_message_client_le, maintenant=maintenant):
            raise Fenetre24hExpiree()
        destinataire, est_bsuid = _destinataire_conversation(conv)
        client = creer_client_depuis_contexte(ctx, transport=transport)
        media_id = client.uploader_media(contenu, mime_propre, nom_propre)
        wamid = client.envoyer_media(
            destinataire,
            type_media,
            media_id,
            legende=legende,
            nom_fichier=nom_propre if type_media == "document" else None,
            est_bsuid=est_bsuid,
        )
        assert conv.id is not None
        msg = MessageWhatsApp(
            hotel_id=hotel_id,
            conversation_id=conv.id,
            wamid=wamid,
            direction=DirectionMessageWhatsApp.sortant_pms,
            type_message=type_media,
            corps_texte=(legende or "").strip() or None,
            media_id_meta=media_id,
            media_mime=mime_propre,
            media_nom=nom_propre,
            media_taille=len(contenu),
            statut_livraison=StatutLivraisonWhatsApp.envoye,
            horodate_whatsapp=maintenant,
            envoye_par_user_id=user_id,
            cree_le=maintenant,
        )
        session.add(msg)
        session.flush()
        ext = _extension_pour_media(mime_propre, nom_propre)
        cle_s3 = f"hotels/{hotel_id}/whatsapp/{msg.id}/{uuid4().hex[:12]}{ext}"
        try:
            obtenir_stockage().ecrire(cle_s3, contenu, content_type=mime_propre)
            msg.media_cle_s3 = cle_s3
        except ErreurStockage:
            _LOGGER.warning("Archivage S3 échoué pour pièce jointe sortante (hotel=%s message=%s)", hotel_id, msg.id)

        conv.dernier_message_le = maintenant
        conv.dernier_apercu = _tronquer_apercu(legende, type_media, nom_propre)
        conv.modifie_le = maintenant
        session.add(conv)
        config = session.get(ConfigurationWhatsApp, ctx.config_id)
        if config is not None:
            config.dernier_envoi_le = maintenant
            session.add(config)
        session.commit()
        session.refresh(msg)
        resume = _resumer_message(msg)
        conv_id = conv.id

    publier_evenement_whatsapp(hotel_id, conv_id, "envoi")
    return resume


def envoyer_lien_paiement_whatsapp(
    reservation_id: int,
    lien_id: int,
    cible: int | str,
    *,
    texte_personnalise: str | None = None,
    user_id: int | None,
    transport: httpx.BaseTransport | None = None,
) -> ResumeMessageWhatsApp:
    lien = lire_lien_paiement(lien_id)
    if lien is None or lien.reservation_id != reservation_id:
        raise ErreurWhatsApp("Lien de paiement introuvable pour cette réservation.")
    if lien.statut not in _STATUTS_LIEN_PAYABLES:
        raise ErreurWhatsApp("Ce lien de paiement n’est plus payable.")
    montant = format_euros(lien.montant_demande_centimes)
    base = (texte_personnalise or "").strip()
    if base:
        texte = f"{base}\n{lien.url_publique}" if lien.url_publique not in base else base
    else:
        texte = (
            f"Bonjour, voici votre lien de paiement sécurisé de {montant} "
            f"({lien.motif}) :\n{lien.url_publique}"
        )
    return envoyer_message_texte(
        cible,
        texte,
        user_id=user_id,
        reservation_id=reservation_id,
        transport=transport,
    )


def envoyer_document_reservation_whatsapp(
    reservation_id: int,
    type_doc: Literal["facture", "devis"],
    doc_id: int,
    cible: int | str,
    *,
    legende: str | None = None,
    user_id: int | None,
    transport: httpx.BaseTransport | None = None,
) -> ResumeMessageWhatsApp:
    if type_doc == "facture":
        with get_session(exiger_hotel_id()) as session:
            facture = session.get(Facture, doc_id)
            if facture is None or facture.reservation_id != reservation_id:
                raise ErreurWhatsApp("Facture introuvable pour cette réservation.")
            facture_type = facture.type_facture
            facture_numero = facture.numero
        archive = generer_pdf(doc_id)
        contenu = archive.contenu
        nom_fichier = archive.nom
        legende_defaut = f"{'Avoir' if facture_type == TypeFacture.avoir else 'Facture'} n°{facture_numero}"
    else:
        devis = lire_devis(doc_id)
        if devis is None or devis.reservation_id != reservation_id:
            raise ErreurWhatsApp("Devis introuvable pour cette réservation.")
        contenu = lire_pdf_devis(devis)
        nom_fichier = devis.nom_pdf
        legende_defaut = f"Devis {devis.numero}"

    return envoyer_piece_jointe(
        cible,
        contenu,
        "application/pdf",
        nom_fichier,
        legende=(legende or "").strip() or legende_defaut,
        user_id=user_id,
        reservation_id=reservation_id,
        transport=transport,
    )


def lister_documents_reservation_pour_whatsapp(reservation_id: int) -> list[DocumentReservationWhatsApp]:
    hid = exiger_hotel_id()
    docs: list[DocumentReservationWhatsApp] = []
    with get_session(hid) as session:
        factures = session.exec(
            select(Facture)
            .where(Facture.reservation_id == reservation_id)
            .order_by(Facture.date_emission.desc(), Facture.numero.desc())
        ).all()
        for f in factures:
            if f.id is None:
                continue
            prefixe = "Avoir" if f.type_facture == TypeFacture.avoir else "Facture"
            docs.append(
                DocumentReservationWhatsApp(
                    type_doc="facture",
                    id=f.id,
                    libelle=f"{prefixe} n°{f.numero}",
                    date_emission=f.date_emission,
                    total_centimes=f.total_a_payer_centimes,
                )
            )
        devis_liste = session.exec(
            select(Devis)
            .where(Devis.reservation_id == reservation_id)
            .order_by(Devis.date_emission.desc(), Devis.id.desc())
        ).all()
        for d in devis_liste:
            if d.id is None:
                continue
            docs.append(
                DocumentReservationWhatsApp(
                    type_doc="devis",
                    id=d.id,
                    libelle=f"Devis {d.numero}",
                    date_emission=d.date_emission,
                    total_centimes=d.total_a_payer_centimes,
                )
            )
    return docs


def lister_conversations(
    *,
    filtre: Literal["toutes", "non_lues", "non_rattachees"] = "toutes",
    recherche: str = "",
    limit: int = 100,
) -> list[ResumeConversationWhatsApp]:
    hid = exiger_hotel_id()
    with get_session(hid) as session:
        stmt = select(ConversationWhatsApp)
        if filtre == "non_lues":
            stmt = stmt.where(ConversationWhatsApp.nb_non_lus > 0)
        elif filtre == "non_rattachees":
            stmt = stmt.where(ConversationWhatsApp.reservation_id.is_(None))
        stmt = stmt.order_by(
            ConversationWhatsApp.dernier_message_le.desc().nullslast(),
            ConversationWhatsApp.id.desc(),
        ).limit(max(1, min(int(limit), 250)))
        conversations = session.exec(stmt).all()
        resumes = _construire_resumes_conversations(session, conversations)

    terme = (recherche or "").strip().casefold()
    if not terme:
        return resumes
    chiffres = normaliser_wa_id(terme) or terme
    return [
        c
        for c in resumes
        if terme in (c.nom_profil_whatsapp or "").casefold()
        or terme in (c.client_nom or "").casefold()
        or terme in (c.reservation_libelle or "").casefold()
        or terme in (c.dernier_apercu or "").casefold()
        or terme in (c.wa_id or "")
        or chiffres in (c.wa_id or "")
    ]


def conversation_pour_numero(numero: str) -> int | None:
    wa_id = normaliser_wa_id(numero)
    if not wa_id:
        raise ErreurWhatsApp("Numéro WhatsApp invalide.")
    with get_session(exiger_hotel_id()) as session:
        return session.exec(select(ConversationWhatsApp.id).where(ConversationWhatsApp.wa_id == wa_id)).first()


def lire_conversation(conversation_id: int) -> ResumeConversationWhatsApp | None:
    hid = exiger_hotel_id()
    with get_session(hid) as session:
        conv = session.get(ConversationWhatsApp, conversation_id)
        if conv is None:
            return None
        return _construire_resumes_conversations(session, [conv])[0]


def lire_messages_conversation(
    conversation_id: int,
    *,
    limit: int = 80,
    avant_id: int | None = None,
) -> list[ResumeMessageWhatsApp]:
    hid = exiger_hotel_id()
    with get_session(hid) as session:
        stmt = select(MessageWhatsApp).where(MessageWhatsApp.conversation_id == conversation_id)
        if avant_id is not None:
            stmt = stmt.where(MessageWhatsApp.id < avant_id)
        stmt = stmt.order_by(MessageWhatsApp.horodate_whatsapp.desc(), MessageWhatsApp.id.desc()).limit(
            max(1, min(int(limit), 200))
        )
        lignes = list(session.exec(stmt).all())
        lignes.reverse()
        ids = {m.envoye_par_user_id for m in lignes if m.envoye_par_user_id is not None}
        auteurs = {}
        if ids:
            auteurs = dict(
                session.exec(
                    select(User.id, User.nom)
                    .join(UtilisateurHotel, UtilisateurHotel.user_id == User.id)
                    .where(UtilisateurHotel.hotel_id == hid, User.id.in_(ids))
                ).all()
            )
        return [_resumer_message(m, auteurs.get(m.envoye_par_user_id)) for m in lignes]


def marquer_conversation_lue(
    conversation_id: int,
    *,
    notifier_meta: bool = False,
    transport: httpx.BaseTransport | None = None,
) -> None:
    hid = exiger_hotel_id()
    dernier_wamid: str | None = None
    with get_session(hid) as session:
        conv = session.get(ConversationWhatsApp, conversation_id)
        if conv is None:
            return
        if conv.nb_non_lus:
            conv.nb_non_lus = 0
            conv.modifie_le = datetime.now(UTC)
            session.add(conv)
            if notifier_meta:
                dernier_wamid = session.exec(
                    select(MessageWhatsApp.wamid)
                    .where(
                        MessageWhatsApp.conversation_id == conversation_id,
                        MessageWhatsApp.direction == DirectionMessageWhatsApp.entrant,
                    )
                    .order_by(MessageWhatsApp.horodate_whatsapp.desc(), MessageWhatsApp.id.desc())
                    .limit(1)
                ).first()
            session.commit()
    if notifier_meta and dernier_wamid:
        try:
            with get_session(hid) as session:
                ctx = charger_contexte_client_whatsapp(session, exiger_actif=True)
            creer_client_depuis_contexte(ctx, transport=transport).marquer_lu(dernier_wamid)
        except ErreurWhatsApp:
            _LOGGER.warning("Impossible de notifier le statut lu à Meta (conv=%s)", conversation_id)
    publier_evenement_whatsapp(hid, conversation_id, "lu")


def compter_non_lus_hotel() -> int:
    hid = exiger_hotel_id()
    with get_session(hid) as session:
        total = session.exec(select(func.coalesce(func.sum(ConversationWhatsApp.nb_non_lus), 0))).one()
        return int(total or 0)


def rattacher_conversation(
    conversation_id: int,
    *,
    client_id: int | None = None,
    reservation_id: int | None = None,
) -> ResumeConversationWhatsApp:
    hid = exiger_hotel_id()
    with get_session(hid) as session:
        conv = session.get(ConversationWhatsApp, conversation_id)
        if conv is None:
            raise ErreurWhatsApp("Conversation introuvable.")
        if client_id is not None:
            client = session.get(Client, client_id)
            if client is None:
                raise ErreurWhatsApp("Client introuvable.")
        if reservation_id is not None:
            resa = session.get(Reservation, reservation_id)
            if resa is None:
                raise ErreurWhatsApp("Réservation introuvable.")
            if client_id is None and resa.client_id is not None:
                client_id = resa.client_id
        conv.client_id = client_id
        conv.reservation_id = reservation_id
        conv.modifie_le = datetime.now(UTC)
        session.add(conv)
        session.commit()
        session.refresh(conv)
        resume = _construire_resumes_conversations(session, [conv])[0]
    publier_evenement_whatsapp(hid, conversation_id, "liaison")
    return resume


def rechercher_clients_pour_liaison(terme: str = "", *, limit: int = 20) -> list[tuple[int, str]]:
    hid = exiger_hotel_id()
    q = (terme or "").strip().casefold()
    with get_session(hid) as session:
        clients = session.exec(select(Client).order_by(Client.nom.asc()).limit(200)).all()
    resultat: list[tuple[int, str]] = []
    for c in clients:
        if c.id is None:
            continue
        libelle = f"{c.nom} ({c.telephone})" if c.telephone else c.nom
        if q and q not in libelle.casefold():
            continue
        resultat.append((c.id, libelle))
        if len(resultat) >= limit:
            break
    return resultat


def rechercher_reservations_pour_liaison(terme: str = "", *, limit: int = 20) -> list[tuple[int, str]]:
    hid = exiger_hotel_id()
    q = (terme or "").strip().casefold()
    with get_session(hid) as session:
        resas = session.exec(
            select(Reservation)
            .where(Reservation.statut.notin_(list(STATUTS_INACTIFS)))
            .order_by(Reservation.id.desc())
            .limit(120)
        ).all()
        ids = {r.id for r in resas if r.id is not None}
        infos = _libelle_reservations(session, ids)
    resultat: list[tuple[int, str]] = []
    for r in resas:
        if r.id is None or r.id not in infos:
            continue
        _, libelle = infos[r.id]
        if q and q not in libelle.casefold() and q not in str(r.rcode or ""):
            continue
        resultat.append((r.id, libelle))
        if len(resultat) >= limit:
            break
    return resultat


def trouver_conversation_pour_reservation(
    reservation_id: int,
    telephones_candidats: Sequence[str | None] = (),
) -> ResumeConversationWhatsApp | None:
    hid = exiger_hotel_id()
    wa_ids = [w for tel in telephones_candidats if (w := normaliser_wa_id(tel))]
    with get_session(hid) as session:
        conv = session.exec(
            select(ConversationWhatsApp)
            .where(ConversationWhatsApp.reservation_id == reservation_id)
            .order_by(ConversationWhatsApp.dernier_message_le.desc().nullslast())
            .limit(1)
        ).first()
        if conv is None and wa_ids:
            conv = session.exec(
                select(ConversationWhatsApp)
                .where(ConversationWhatsApp.wa_id.in_(wa_ids))
                .order_by(ConversationWhatsApp.dernier_message_le.desc().nullslast())
                .limit(1)
            ).first()
        if conv is None:
            return None
        return _construire_resumes_conversations(session, [conv])[0]


def lister_templates_hotel(
    *,
    forcer_rafraichissement: bool = False,
    transport: httpx.BaseTransport | None = None,
) -> list[TemplateWhatsApp]:
    hid = exiger_hotel_id()
    cle_cache = f"whatsapp:templates:{hid}"
    if not forcer_rafraichissement and transport is None:
        cache = lire_json(cle_cache)
        if isinstance(cache, list):
            return [
                TemplateWhatsApp(
                    id=str(item.get("id") or ""),
                    nom=str(item.get("nom") or ""),
                    langue=str(item.get("langue") or ""),
                    statut=str(item.get("statut") or "APPROVED"),
                    categorie=item.get("categorie"),
                    corps=str(item.get("corps") or ""),
                    nb_variables_corps=int(item.get("nb_variables_corps") or 0),
                    qualite=item.get("qualite"),
                    motif_rejet=item.get("motif_rejet"),
                    composants=(),
                )
                for item in cache
                if isinstance(item, dict)
            ]

    with get_session(hid) as session:
        ctx = charger_contexte_client_whatsapp(session, exiger_actif=False)
        if ctx.statut != StatutConfigurationWhatsApp.actif:
            raise ConfigurationWhatsAppInvalide("La connexion WhatsApp n’est pas active.")
        if not ctx.waba_id:
            raise ConfigurationWhatsAppInvalide("Renseignez le WABA ID pour charger les modèles approuvés.")
        client = creer_client_depuis_contexte(ctx, transport=transport)
        templates = client.lister_templates_approuves(ctx.waba_id)

    if transport is None:
        ecrire_json(
            cle_cache,
            [
                {
                    "id": t.id,
                    "nom": t.nom,
                    "langue": t.langue,
                    "statut": t.statut,
                    "categorie": t.categorie,
                    "corps": t.corps,
                    "nb_variables_corps": t.nb_variables_corps,
                    "qualite": t.qualite,
                    "motif_rejet": t.motif_rejet,
                }
                for t in templates
            ],
            ttl_secondes=_TTL_CACHE_TEMPLATES_SECONDES,
        )
    return templates


def lire_media_message(message_id: int) -> tuple[bytes, str, str]:
    """Lit les octets d'un média archivé dans S3 en vérifiant le RLS de l'hôtel courant."""
    hid = exiger_hotel_id()
    with get_session(hid) as session:
        msg = session.get(MessageWhatsApp, message_id)
        if msg is None or not msg.media_cle_s3:
            raise ErreurWhatsApp("Média WhatsApp introuvable.")
        cle = msg.media_cle_s3
        mime = msg.media_mime or "application/octet-stream"
        nom = msg.media_nom or f"media-{message_id}"
    try:
        contenu = obtenir_stockage().lire(cle)
    except ErreurStockage as erreur:
        raise ErreurWhatsApp("Impossible de lire le média WhatsApp depuis le stockage.") from erreur
    if contenu is None:
        raise ErreurWhatsApp("Fichier média absent du stockage.")
    return contenu, mime, nom
