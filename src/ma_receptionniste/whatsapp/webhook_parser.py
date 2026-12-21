"""Parseur pur des webhooks WhatsApp (Meta Cloud API et Dualhook Coexistence)."""

from __future__ import annotations

import hashlib
import hmac
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from ma_receptionniste.whatsapp.base import SignatureWebhookWhatsAppInvalide, normaliser_wa_id

_LOGGER = logging.getLogger(__name__)

CHAMPS_MESSAGE_PATH = frozenset({"messages", "smb_message_echoes", "history", "smb_app_state_sync"})
CHAMPS_GESTION_WABA = frozenset(
    {
        "account_update",
        "account_alerts",
        "account_review_update",
        "business_capability_update",
        "message_template_status_update",
        "message_template_quality_update",
        "message_template_components_update",
        "template_category_update",
        "phone_number_quality_update",
        "phone_number_name_update",
        "security",
    }
)


@dataclass(frozen=True)
class EvenementMessageEntrant:
    wamid: str
    direction: Literal["entrant", "sortant_telephone"]
    wa_id: str | None
    bsuid: str | None
    nom_profil: str | None
    type_message: str
    corps_texte: str | None
    reply_to_wamid: str | None
    media_id_meta: str | None
    media_mime: str | None
    media_nom: str | None
    horodate_whatsapp: datetime
    est_historique: bool = False
    erreur_code: str | None = None
    erreur_detail: str | None = None


@dataclass(frozen=True)
class EvenementStatut:
    wamid: str
    statut: Literal["envoye", "distribue", "lu", "echoue"]
    horodate: datetime
    erreur_code: str | None = None
    erreur_detail: str | None = None


@dataclass(frozen=True)
class EvenementEdition:
    original_wamid: str
    nouveau_texte: str | None
    horodate: datetime


@dataclass(frozen=True)
class EvenementSuppression:
    original_wamid: str
    horodate: datetime


@dataclass(frozen=True)
class EvenementGestionWaba:
    field: str
    waba_id: str | None
    detail: dict[str, Any]


@dataclass(frozen=True)
class ResultatParsingWebhook:
    messages: tuple[EvenementMessageEntrant, ...] = ()
    statuts: tuple[EvenementStatut, ...] = ()
    editions: tuple[EvenementEdition, ...] = ()
    suppressions: tuple[EvenementSuppression, ...] = ()
    evenements_gestion: tuple[EvenementGestionWaba, ...] = ()
    champs_ignores: tuple[str, ...] = ()


def verifier_signature_meta(payload_brut: bytes, en_tete_signature: str | None, app_secret: str) -> bool:
    """Vérifie X-Hub-Signature-256 (HMAC-SHA256) avec comparaison en temps constant."""
    if not app_secret or not en_tete_signature:
        return False
    brut = en_tete_signature.strip()
    if not brut.startswith("sha256="):
        return False
    signature_recue = brut.removeprefix("sha256=").strip().lower()
    signature_attendue = hmac.new(app_secret.encode("utf-8"), payload_brut, hashlib.sha256).hexdigest()
    return hmac.compare_digest(signature_recue, signature_attendue)


def _horodate_depuis_epoch(valeur: Any) -> datetime:
    if valeur is None:
        return datetime.now(UTC)
    try:
        return datetime.fromtimestamp(int(str(valeur)), tz=UTC)
    except (TypeError, ValueError, OSError):
        return datetime.now(UTC)


def _extraire_erreur_liste(erreurs: Any) -> tuple[str | None, str | None]:
    if not isinstance(erreurs, list) or not erreurs or not isinstance(erreurs[0], dict):
        return None, None
    err = erreurs[0]
    code = str(err.get("code")) if err.get("code") is not None else None
    titre = str(err.get("title") or err.get("message") or "").strip()
    details = (
        str(err["error_data"].get("details") or "").strip()
        if isinstance(err.get("error_data"), dict)
        else ""
    )
    detail = details or titre or None
    if detail and len(detail) > 500:
        detail = detail[:499] + "…"
    return code, detail


def _extraire_contenu_message(msg: dict[str, Any]) -> tuple[str, str | None, str | None, str | None, str | None]:
    """Retourne (type_message, corps_texte, media_id, media_mime, media_nom)."""
    type_msg = str(msg.get("type") or "unsupported").strip().lower()
    if type_msg == "text":
        texte = msg.get("text")
        corps = str(texte.get("body") or "") if isinstance(texte, dict) else ""
        return "text", corps, None, None, None
    if type_msg in ("image", "video", "audio", "document", "sticker"):
        bloc = msg.get(type_msg)
        if isinstance(bloc, dict):
            media_id = str(bloc.get("id") or "").strip() or None
            mime = str(bloc.get("mime_type") or "").split(";", 1)[0].strip().lower() or None
            nom = str(bloc.get("filename") or "").strip() or None
            legende = str(bloc.get("caption") or "").strip() or None
            if type_msg == "sticker":
                return "image", legende or "[Sticker]", media_id, mime, nom
            return type_msg, legende, media_id, mime, nom
        return type_msg, None, None, None, None
    if type_msg == "reaction":
        reaction = msg.get("reaction")
        emoji = str(reaction.get("emoji") or "") if isinstance(reaction, dict) else ""
        return "reaction", emoji or None, None, None, None
    if type_msg == "location":
        loc = msg.get("location")
        if isinstance(loc, dict):
            nom = str(loc.get("name") or loc.get("address") or "").strip()
            lat = loc.get("latitude")
            lon = loc.get("longitude")
            coordonnees = f"{lat}, {lon}" if lat is not None and lon is not None else ""
            corps = f"Position : {nom} ({coordonnees})" if nom and coordonnees else f"Position : {nom or coordonnees}"
            return "text", corps.strip(), None, None, None
        return "unsupported", "[Position]", None, None, None
    if type_msg == "interactive":
        inter = msg.get("interactive")
        if isinstance(inter, dict):
            for cle in ("button_reply", "list_reply"):
                sous = inter.get(cle)
                if isinstance(sous, dict) and sous.get("title"):
                    return "text", str(sous["title"]), None, None, None
        return "unsupported", "[Réponse interactive]", None, None, None
    if type_msg == "button":
        btn = msg.get("button")
        if isinstance(btn, dict) and btn.get("text"):
            return "text", str(btn["text"]), None, None, None
        return "unsupported", "[Bouton]", None, None, None
    if type_msg == "contacts":
        return "text", "[Contact partagé]", None, None, None
    return "unsupported", None, None, None, None


def _indexer_contacts(contacts: Any) -> dict[str, dict[str, str | None]]:
    index: dict[str, dict[str, str | None]] = {}
    if not isinstance(contacts, list):
        return index
    for item in contacts:
        if not isinstance(item, dict):
            continue
        wa_id = normaliser_wa_id(item.get("wa_id")) if item.get("wa_id") else None
        user_id = str(item.get("user_id") or "").strip() or None
        profil = item.get("profile") if isinstance(item.get("profile"), dict) else {}
        nom = str(profil.get("name") or profil.get("username") or "").strip() or None
        info = {"wa_id": wa_id, "bsuid": user_id, "nom": nom}
        if wa_id:
            index[wa_id] = info
        if user_id:
            index[user_id] = info
    return index


def _parser_liste_messages(
    liste: Any,
    contacts_idx: dict[str, dict[str, str | None]],
    *,
    direction: Literal["entrant", "sortant_telephone"],
    est_historique: bool = False,
) -> tuple[list[EvenementMessageEntrant], list[EvenementEdition], list[EvenementSuppression]]:
    messages: list[EvenementMessageEntrant] = []
    editions: list[EvenementEdition] = []
    suppressions: list[EvenementSuppression] = []
    if not isinstance(liste, list):
        return messages, editions, suppressions

    for msg in liste:
        if not isinstance(msg, dict):
            continue
        type_brut = str(msg.get("type") or "").strip().lower()
        horodate = _horodate_depuis_epoch(msg.get("timestamp"))

        if type_brut == "revoke":
            bloc_rev = msg.get("revoke")
            orig = str(bloc_rev.get("original_message_id") or "").strip() if isinstance(bloc_rev, dict) else ""
            if orig:
                suppressions.append(EvenementSuppression(original_wamid=orig, horodate=horodate))
            continue

        if type_brut == "edit":
            bloc_edit = msg.get("edit")
            if isinstance(bloc_edit, dict):
                orig = str(bloc_edit.get("original_message_id") or "").strip()
                inner = bloc_edit.get("message")
                if orig and isinstance(inner, dict):
                    _, nouveau_texte, _, _, _ = _extraire_contenu_message(inner)
                    editions.append(
                        EvenementEdition(original_wamid=orig, nouveau_texte=nouveau_texte, horodate=horodate)
                    )
            continue

        wamid = str(msg.get("id") or "").strip()
        if not wamid:
            continue

        if direction == "sortant_telephone":
            wa_id = normaliser_wa_id(msg.get("to")) if msg.get("to") else None
            bsuid = str(msg.get("to_user_id") or msg.get("to_parent_user_id") or "").strip() or None
        else:
            wa_id = normaliser_wa_id(msg.get("from")) if msg.get("from") else None
            bsuid = str(msg.get("from_user_id") or msg.get("from_parent_user_id") or "").strip() or None

        info_contact = contacts_idx.get(wa_id or "") or contacts_idx.get(bsuid or "")
        if info_contact is None and len(contacts_idx) == 1 and direction == "sortant_telephone":
            info_contact = next(iter(contacts_idx.values()))
        nom_profil = None
        if info_contact is not None:
            wa_id = wa_id or info_contact["wa_id"]
            bsuid = bsuid or info_contact["bsuid"]
            nom_profil = info_contact["nom"]

        type_msg, corps, media_id, media_mime, media_nom = _extraire_contenu_message(msg)
        contexte = msg.get("context") if isinstance(msg.get("context"), dict) else {}
        reply_to = str(contexte.get("id") or "").strip() or None
        err_code, err_detail = _extraire_erreur_liste(msg.get("errors"))

        messages.append(
            EvenementMessageEntrant(
                wamid=wamid,
                direction=direction,
                wa_id=wa_id,
                bsuid=bsuid,
                nom_profil=nom_profil,
                type_message=type_msg,
                corps_texte=corps,
                reply_to_wamid=reply_to,
                media_id_meta=media_id,
                media_mime=media_mime,
                media_nom=media_nom,
                horodate_whatsapp=horodate,
                est_historique=est_historique,
                erreur_code=err_code,
                erreur_detail=err_detail,
            )
        )
    return messages, editions, suppressions


def _parser_statuts(statuts_bruts: Any) -> list[EvenementStatut]:
    correspondance: dict[str, Literal["envoye", "distribue", "lu", "echoue"]] = {
        "sent": "envoye",
        "delivered": "distribue",
        "read": "lu",
        "failed": "echoue",
    }
    resultat: list[EvenementStatut] = []
    if not isinstance(statuts_bruts, list):
        return resultat
    for item in statuts_bruts:
        if not isinstance(item, dict):
            continue
        wamid = str(item.get("id") or "").strip()
        statut = correspondance.get(str(item.get("status") or "").strip().lower())
        if not wamid or statut is None:
            continue
        err_code, err_detail = _extraire_erreur_liste(item.get("errors"))
        resultat.append(
            EvenementStatut(
                wamid=wamid,
                statut=statut,
                horodate=_horodate_depuis_epoch(item.get("timestamp")),
                erreur_code=err_code,
                erreur_detail=err_detail,
            )
        )
    return resultat


def parser_webhook_whatsapp(
    payload: dict[str, Any],
    *,
    expected_waba_id: str | None,
    expected_phone_number_id: str,
) -> ResultatParsingWebhook:
    """Parse un webhook WhatsApp en classant changes[].field avant tout contrôle de phone_number_id."""
    if not isinstance(payload, dict) or payload.get("object") != "whatsapp_business_account":
        raise SignatureWebhookWhatsAppInvalide("Enveloppe webhook WhatsApp invalide.")

    entries = payload.get("entry")
    if not isinstance(entries, list):
        raise SignatureWebhookWhatsAppInvalide("Champ entry manquant dans le webhook WhatsApp.")

    waba_attendu = (expected_waba_id or "").strip() or None
    phone_attendu = (expected_phone_number_id or "").strip()

    messages: list[EvenementMessageEntrant] = []
    statuts: list[EvenementStatut] = []
    editions: list[EvenementEdition] = []
    suppressions: list[EvenementSuppression] = []
    gestion: list[EvenementGestionWaba] = []
    ignores: list[str] = []

    for entry in entries:
        if not isinstance(entry, dict):
            continue
        waba_recu = str(entry.get("id") or "").strip() or None
        if waba_attendu and waba_recu != waba_attendu:
            raise SignatureWebhookWhatsAppInvalide("WABA ID incohérent dans le webhook WhatsApp.")

        changes = entry.get("changes")
        if not isinstance(changes, list):
            continue

        for change in changes:
            if not isinstance(change, dict):
                continue
            field = str(change.get("field") or "").strip()
            value = change.get("value")
            if not isinstance(value, dict):
                value = {}

            if field in CHAMPS_GESTION_WABA:
                gestion.append(EvenementGestionWaba(field=field, waba_id=waba_recu, detail=value))
                continue

            if field not in CHAMPS_MESSAGE_PATH:
                _LOGGER.info("Champ webhook WhatsApp non géré ignoré : %s", field or "(vide)")
                ignores.append(field)
                continue

            metadata = value.get("metadata")
            phone_recu = (
                str(metadata.get("phone_number_id") or "").strip()
                if isinstance(metadata, dict)
                else ""
            )
            if not phone_recu or phone_recu != phone_attendu:
                raise SignatureWebhookWhatsAppInvalide("phone_number_id incohérent dans le webhook WhatsApp.")

            contacts_idx = _indexer_contacts(value.get("contacts"))

            if field == "messages":
                msgs, eds, sups = _parser_liste_messages(
                    value.get("messages"),
                    contacts_idx,
                    direction="entrant",
                )
                messages.extend(msgs)
                editions.extend(eds)
                suppressions.extend(sups)
                statuts.extend(_parser_statuts(value.get("statuses")))
            elif field == "smb_message_echoes":
                msgs, eds, sups = _parser_liste_messages(
                    value.get("message_echoes"),
                    contacts_idx,
                    direction="sortant_telephone",
                )
                messages.extend(msgs)
                editions.extend(eds)
                suppressions.extend(sups)
            elif field == "history":
                blocs = value.get("history")
                if isinstance(blocs, list):
                    for bloc in blocs:
                        if not isinstance(bloc, dict):
                            continue
                        threads = bloc.get("threads")
                        if not isinstance(threads, list):
                            continue
                        for thread in threads:
                            if not isinstance(thread, dict):
                                continue
                            msgs, eds, sups = _parser_liste_messages(
                                thread.get("messages"),
                                contacts_idx,
                                direction="entrant",
                                est_historique=True,
                            )
                            messages.extend(msgs)
                            editions.extend(eds)
                            suppressions.extend(sups)
            elif field == "smb_app_state_sync":
                ignores.append(field)

    return ResultatParsingWebhook(
        messages=tuple(messages),
        statuts=tuple(statuts),
        editions=tuple(editions),
        suppressions=tuple(suppressions),
        evenements_gestion=tuple(gestion),
        champs_ignores=tuple(ignores),
    )
