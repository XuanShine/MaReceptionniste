"""Client HTTP pur pour l'API Runtime Dualhook v25.0 et Meta Cloud API v25.0."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import urlparse

import httpx

from ma_receptionniste.whatsapp.base import (
    TAILLE_MAX_MEDIA_OCTETS,
    URL_API_DUALHOOK_DEFAUT,
    ErreurWhatsApp,
)

_LOGGER = logging.getLogger(__name__)

_FIELDS_SANTE_NUMERO = (
    "id,display_phone_number,verified_name,quality_rating,"
    "status,name_status,is_on_biz_app,health_status"
)
_FIELDS_TEMPLATES = (
    "id,name,language,status,category,components,quality_score,rejected_reason"
)
_SUFFIXES_CDN_META = (".fbsbx.com", ".facebook.com", ".whatsapp.net")
_REGEX_VARIABLE_TEMPLATE = re.compile(r"\{\{\s*(\d+)\s*\}\}")
_MAX_PAGES_TEMPLATES = 10

_MESSAGES_RAISON_DUALHOOK: dict[str, str] = {
    "onboarding_incomplete": "L’intégration Dualhook n’est pas terminée.",
    "plan_limit_grace": "Période de grâce sur la limite de connexions Dualhook.",
    "plan_limit_exceeded": "La limite de connexions de l’abonnement Dualhook est dépassée.",
    "billing_unpaid": "L’abonnement Dualhook n’est pas à jour de paiement.",
    "subscription_canceled": "L’abonnement Dualhook est résilié.",
    "admin_hold_org": "Suspension administrative de l’organisation sur Dualhook.",
    "admin_hold_connection": "Suspension administrative de cette connexion sur Dualhook.",
    "meta_banned": "Meta a désactivé ou suspendu ce compte WhatsApp.",
    "meta_offboarded": "Ce numéro a été déconnecté de Meta Cloud API.",
    "meta_messaging_restricted": "Meta a restreint l’envoi de messages sur ce numéro.",
    "meta_token_invalid": "L’autorisation Meta a expiré ou est invalide sur Dualhook.",
    "meta_override_inactive": "Le routage webhook obligatoire est inactif sur Dualhook.",
    "partner_removed": "La connexion Dualhook a été retirée côté Meta.",
    "offboarding": "Suppression de la connexion en cours.",
    "connection_unavailable": "Connexion temporairement indisponible sur Dualhook.",
}


@dataclass(frozen=True)
class InfoNumeroWhatsApp:
    phone_number_id: str
    display_phone_number: str | None
    verified_name: str | None
    quality_rating: str | None
    status: str | None
    name_status: str | None
    is_on_biz_app: bool | None
    health_status: dict[str, Any] | None


@dataclass(frozen=True)
class MediaTelecharge:
    contenu: bytes
    mime_type: str
    sha256: str | None
    taille_octets: int


@dataclass(frozen=True)
class TemplateWhatsApp:
    id: str
    nom: str
    langue: str
    statut: str
    categorie: str | None
    corps: str
    nb_variables_corps: int
    qualite: str | None
    motif_rejet: str | None
    composants: tuple[dict[str, Any], ...]


def _extraire_corps_template(composants: list[dict[str, Any]]) -> tuple[str, int]:
    corps = ""
    for comp in composants:
        if str(comp.get("type") or "").upper() == "BODY":
            corps = str(comp.get("text") or "")
            break
    indices = {int(match.group(1)) for match in _REGEX_VARIABLE_TEMPLATE.finditer(corps)}
    nb_vars = max(indices) if indices else 0
    return corps, nb_vars


def _extraire_erreur_api(reponse: httpx.Response) -> ErreurWhatsApp:
    request_id = reponse.headers.get("X-Dualhook-Request-Id") or reponse.headers.get("x-dualhook-request-id")
    code: str | None = None
    raison: str | None = None
    message = f"Erreur API WhatsApp (HTTP {reponse.status_code})."

    try:
        donnees = reponse.json()
    except ValueError:
        donnees = None

    if isinstance(donnees, dict):
        err = donnees.get("error")
        if isinstance(err, dict):
            code_brut = err.get("code")
            if code_brut is not None:
                code = str(code_brut)
            raison_brut = err.get("reason")
            if isinstance(raison_brut, str) and raison_brut:
                raison = raison_brut
            msg_brut = err.get("message")
            if isinstance(msg_brut, str) and msg_brut.strip():
                message = msg_brut.strip()
            if code == "connection_not_routable" and raison in _MESSAGES_RAISON_DUALHOOK:
                message = f"Connexion Dualhook non routable : {_MESSAGES_RAISON_DUALHOOK[raison]}"
            elif code == "business_initiated_restricted":
                message = (
                    "Meta restreint temporairement les messages initiés par l’hôtel (modèles). "
                    "Les réponses dans une fenêtre de 24 h restent autorisées."
                )
            elif code == "asset_scope_conflict":
                message = "Conflit d’affectation du numéro ou du WABA sur Dualhook."
            else:
                error_data = err.get("error_data")
                details = error_data.get("details") if isinstance(error_data, dict) else None
                if isinstance(details, str) and details.strip():
                    message = f"{message} ({details.strip()})"

    _LOGGER.warning(
        "Erreur API WhatsApp HTTP %s code=%s raison=%s request_id=%s",
        reponse.status_code,
        code or "-",
        raison or "-",
        request_id or "-",
    )
    return ErreurWhatsApp(
        message,
        code=code,
        raison=raison,
        request_id=request_id,
        status_code=reponse.status_code,
    )


def _champ_destinataire(destinataire: str, *, est_bsuid: bool) -> dict[str, str]:
    propre = (destinataire or "").strip()
    if not propre:
        raise ErreurWhatsApp("Destinataire WhatsApp manquant.")
    if est_bsuid:
        return {"recipient_type": "individual", "recipient": propre}
    return {"to": propre}


class ClientDualhookWhatsApp:
    """Client HTTP synchrone compatible Dualhook Runtime API v25.0 et Meta Cloud API v25.0."""

    def __init__(
        self,
        *,
        phone_number_id: str,
        cle_api: str,
        base_url: str = URL_API_DUALHOOK_DEFAUT,
        mode_meta_direct: bool = False,
        transport: httpx.BaseTransport | None = None,
        timeout_lecture: float = 20.0,
    ) -> None:
        self.phone_number_id = (phone_number_id or "").strip()
        self._cle_api = (cle_api or "").strip()
        self.base_url = (base_url or URL_API_DUALHOOK_DEFAUT).strip().rstrip("/")
        self.mode_meta_direct = mode_meta_direct
        if not self.phone_number_id:
            raise ErreurWhatsApp("phone_number_id est obligatoire.")
        if not self._cle_api:
            raise ErreurWhatsApp("La clé API WhatsApp est obligatoire.")
        self._transport = transport
        self._timeout = httpx.Timeout(connect=5.0, read=timeout_lecture, write=timeout_lecture, pool=5.0)

    def _client(self) -> httpx.Client:
        return httpx.Client(
            base_url=self.base_url,
            headers={"Authorization": f"Bearer {self._cle_api}"},
            timeout=self._timeout,
            follow_redirects=False,
            transport=self._transport,
        )

    def _requete_json(
        self,
        methode: str,
        chemin: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
        files: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        try:
            with self._client() as client:
                reponse = client.request(
                    methode,
                    chemin,
                    params=params,
                    json=json_body,
                    data=data,
                    files=files,
                )
        except httpx.TimeoutException as erreur:
            raise ErreurWhatsApp("Délai dépassé lors de la communication avec l’API WhatsApp.") from erreur
        except httpx.HTTPError as erreur:
            raise ErreurWhatsApp("Impossible de joindre l’API WhatsApp.") from erreur

        if reponse.status_code >= 400:
            raise _extraire_erreur_api(reponse)
        try:
            payload = reponse.json()
        except ValueError as erreur:
            raise ErreurWhatsApp(
                "Réponse JSON invalide de l’API WhatsApp.",
                status_code=reponse.status_code,
            ) from erreur
        if not isinstance(payload, dict):
            raise ErreurWhatsApp("Structure de réponse inattendue de l’API WhatsApp.")
        return payload

    def _extraire_wamid(self, payload: dict[str, Any]) -> str:
        messages = payload.get("messages")
        if isinstance(messages, list) and messages and isinstance(messages[0], dict):
            wamid = str(messages[0].get("id") or "").strip()
            if wamid:
                return wamid
        raise ErreurWhatsApp("Aucun identifiant de message (wamid) retourné par l’API WhatsApp.")

    def lire_sante_numero(self) -> InfoNumeroWhatsApp:
        """Lit l'identité et l'état de santé du numéro avec la allowlist Dualhook v25.0."""
        donnees = self._requete_json(
            "GET",
            f"/{self.phone_number_id}",
            params={"fields": _FIELDS_SANTE_NUMERO},
        )
        health = donnees.get("health_status")
        is_biz_app = donnees.get("is_on_biz_app")
        return InfoNumeroWhatsApp(
            phone_number_id=str(donnees.get("id") or self.phone_number_id),
            display_phone_number=str(donnees["display_phone_number"]) if donnees.get("display_phone_number") else None,
            verified_name=str(donnees["verified_name"]) if donnees.get("verified_name") else None,
            quality_rating=str(donnees["quality_rating"]) if donnees.get("quality_rating") else None,
            status=str(donnees["status"]) if donnees.get("status") else None,
            name_status=str(donnees["name_status"]) if donnees.get("name_status") else None,
            is_on_biz_app=bool(is_biz_app) if isinstance(is_biz_app, bool) else None,
            health_status=health if isinstance(health, dict) else None,
        )

    def envoyer_texte(
        self,
        destinataire: str,
        texte: str,
        *,
        reply_to_wamid: str | None = None,
        est_bsuid: bool = False,
    ) -> str:
        corps_propre = (texte or "").strip()
        if not corps_propre:
            raise ErreurWhatsApp("Le message texte ne peut pas être vide.")
        payload: dict[str, Any] = {
            "messaging_product": "whatsapp",
            **_champ_destinataire(destinataire, est_bsuid=est_bsuid),
            "type": "text",
            "text": {"body": corps_propre, "preview_url": True},
        }
        if reply_to_wamid:
            payload["context"] = {"message_id": reply_to_wamid}
        return self._extraire_wamid(
            self._requete_json("POST", f"/{self.phone_number_id}/messages", json_body=payload)
        )

    def envoyer_template(
        self,
        destinataire: str,
        nom_template: str,
        langue: str,
        parametres_corps: list[str] | None = None,
        *,
        est_bsuid: bool = False,
    ) -> str:
        nom_propre = (nom_template or "").strip()
        langue_propre = (langue or "").strip()
        if not nom_propre or not langue_propre:
            raise ErreurWhatsApp("Le nom et la langue du modèle sont obligatoires.")
        template_obj: dict[str, Any] = {
            "name": nom_propre,
            "language": {"code": langue_propre},
        }
        if parametres_corps:
            template_obj["components"] = [
                {
                    "type": "body",
                    "parameters": [{"type": "text", "text": str(val)} for val in parametres_corps],
                }
            ]
        payload: dict[str, Any] = {
            "messaging_product": "whatsapp",
            **_champ_destinataire(destinataire, est_bsuid=est_bsuid),
            "type": "template",
            "template": template_obj,
        }
        return self._extraire_wamid(
            self._requete_json("POST", f"/{self.phone_number_id}/messages", json_body=payload)
        )

    def uploader_media(self, contenu: bytes, mime_type: str, nom_fichier: str) -> str:
        if not contenu:
            raise ErreurWhatsApp("Le fichier à envoyer est vide.")
        if len(contenu) > TAILLE_MAX_MEDIA_OCTETS:
            raise ErreurWhatsApp("Le fichier dépasse la taille maximale autorisée (16 Mo).")
        donnees = self._requete_json(
            "POST",
            f"/{self.phone_number_id}/media",
            data={"messaging_product": "whatsapp"},
            files={"file": (nom_fichier or "fichier", contenu, mime_type)},
        )
        media_id = str(donnees.get("id") or "").strip()
        if not media_id:
            raise ErreurWhatsApp("Aucun media_id retourné après l’upload.")
        return media_id

    def envoyer_media(
        self,
        destinataire: str,
        type_media: Literal["image", "document", "audio", "video"],
        media_id: str,
        *,
        legende: str | None = None,
        nom_fichier: str | None = None,
        est_bsuid: bool = False,
    ) -> str:
        media_obj: dict[str, Any] = {"id": (media_id or "").strip()}
        if not media_obj["id"]:
            raise ErreurWhatsApp("media_id manquant.")
        if legende and type_media in ("image", "document", "video"):
            media_obj["caption"] = legende.strip()
        if nom_fichier and type_media == "document":
            media_obj["filename"] = nom_fichier.strip()
        payload: dict[str, Any] = {
            "messaging_product": "whatsapp",
            **_champ_destinataire(destinataire, est_bsuid=est_bsuid),
            "type": type_media,
            type_media: media_obj,
        }
        return self._extraire_wamid(
            self._requete_json("POST", f"/{self.phone_number_id}/messages", json_body=payload)
        )

    def marquer_lu(self, wamid: str) -> None:
        ident = (wamid or "").strip()
        if not ident:
            return
        self._requete_json(
            "POST",
            f"/{self.phone_number_id}/messages",
            json_body={
                "messaging_product": "whatsapp",
                "status": "read",
                "message_id": ident,
            },
        )

    def _valider_url_media(self, url_brute: str) -> str:
        cible = urlparse(url_brute)
        if cible.scheme not in ("http", "https") or not cible.hostname:
            raise ErreurWhatsApp("URL de média invalide retournée par l’API WhatsApp.")
        hote = cible.hostname.lower()
        if self.mode_meta_direct:
            if cible.scheme != "https" or not any(hote.endswith(suffixe) for suffixe in _SUFFIXES_CDN_META):
                raise ErreurWhatsApp("Hôte de téléchargement média Meta non autorisé.")
            return url_brute
        base = urlparse(self.base_url)
        if cible.scheme != base.scheme or hote != (base.hostname or "").lower() or cible.port != base.port:
            raise ErreurWhatsApp("URL de média Dualhook hors origine attendue.")
        return url_brute

    def telecharger_media(
        self,
        media_id: str,
        *,
        taille_max_octets: int = TAILLE_MAX_MEDIA_OCTETS,
    ) -> MediaTelecharge:
        ident = (media_id or "").strip()
        if not ident:
            raise ErreurWhatsApp("media_id manquant.")
        meta = self._requete_json("GET", f"/{ident}")
        url_media = str(meta.get("url") or "").strip()
        mime_meta = str(meta.get("mime_type") or "application/octet-stream").split(";", 1)[0].strip().lower()
        sha256 = str(meta["sha256"]) if meta.get("sha256") else None
        taille_annoncee = meta.get("file_size")
        if isinstance(taille_annoncee, int) and taille_annoncee > taille_max_octets:
            raise ErreurWhatsApp("Le média entrant dépasse la taille maximale autorisée.")

        url_validee = self._valider_url_media(url_media) if url_media else f"{self.base_url}/{ident}/content"
        if not self.mode_meta_direct and not url_media:
            url_validee = self._valider_url_media(url_validee)

        tampon = bytearray()
        try:
            with httpx.Client(
                headers={"Authorization": f"Bearer {self._cle_api}"},
                timeout=self._timeout,
                follow_redirects=False,
                transport=self._transport,
            ) as client:
                with client.stream("GET", url_validee) as reponse:
                    if reponse.status_code >= 400:
                        reponse.read()
                        raise _extraire_erreur_api(reponse)
                    content_type = reponse.headers.get("content-type")
                    mime_final = (
                        content_type.split(";", 1)[0].strip().lower()
                        if content_type
                        else mime_meta
                    )
                    if mime_final == "application/octet-stream" and mime_meta:
                        mime_final = mime_meta
                    for morceau in reponse.iter_bytes():
                        if len(tampon) + len(morceau) > taille_max_octets:
                            raise ErreurWhatsApp("Le média entrant dépasse la taille maximale autorisée.")
                        tampon.extend(morceau)
        except ErreurWhatsApp:
            raise
        except httpx.TimeoutException as erreur:
            raise ErreurWhatsApp("Délai dépassé lors du téléchargement du média WhatsApp.") from erreur
        except httpx.HTTPError as erreur:
            raise ErreurWhatsApp("Impossible de télécharger le média WhatsApp.") from erreur

        contenu = bytes(tampon)
        return MediaTelecharge(
            contenu=contenu,
            mime_type=mime_final or "application/octet-stream",
            sha256=sha256,
            taille_octets=len(contenu),
        )

    def lister_templates_approuves(self, waba_id: str, *, limite: int = 100) -> list[TemplateWhatsApp]:
        """Liste les modèles approuvés en paginant uniquement par le curseur 'after'."""
        waba_propre = (waba_id or "").strip()
        if not waba_propre:
            raise ErreurWhatsApp("waba_id est obligatoire pour lister les modèles WhatsApp.")
        resultat: list[TemplateWhatsApp] = []
        curseurs_vus: set[str] = set()
        curseur: str | None = None

        for _ in range(_MAX_PAGES_TEMPLATES):
            params: dict[str, Any] = {
                "fields": _FIELDS_TEMPLATES,
                "status": "APPROVED",
                "limit": max(1, min(int(limite), 100)),
            }
            if curseur:
                params["after"] = curseur
            donnees = self._requete_json("GET", f"/{waba_propre}/message_templates", params=params)
            items = donnees.get("data")
            if isinstance(items, list):
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    composants_bruts = item.get("components")
                    composants = (
                        tuple(c for c in composants_bruts if isinstance(c, dict))
                        if isinstance(composants_bruts, list)
                        else ()
                    )
                    corps, nb_vars = _extraire_corps_template(list(composants))
                    qualite_obj = item.get("quality_score")
                    qualite = (
                        str(qualite_obj.get("score"))
                        if isinstance(qualite_obj, dict) and qualite_obj.get("score")
                        else None
                    )
                    resultat.append(
                        TemplateWhatsApp(
                            id=str(item.get("id") or ""),
                            nom=str(item.get("name") or ""),
                            langue=str(item.get("language") or ""),
                            statut=str(item.get("status") or ""),
                            categorie=str(item["category"]) if item.get("category") else None,
                            corps=corps,
                            nb_variables_corps=nb_vars,
                            qualite=qualite,
                            motif_rejet=str(item["rejected_reason"]) if item.get("rejected_reason") else None,
                            composants=composants,
                        )
                    )
            paging = donnees.get("paging")
            cursors = paging.get("cursors") if isinstance(paging, dict) else None
            suivant = cursors.get("after") if isinstance(cursors, dict) else None
            # Ne jamais suivre paging.next brut (interdit par Dualhook).
            has_next = isinstance(paging, dict) and bool(paging.get("next"))
            if not has_next or not isinstance(suivant, str) or not suivant or suivant in curseurs_vus:
                break
            curseurs_vus.add(suivant)
            curseur = suivant

        return resultat
