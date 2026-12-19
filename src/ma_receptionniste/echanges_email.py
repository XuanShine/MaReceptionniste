"""Recherche, agrégation et lecture sécurisée des échanges e-mail (IMAP et Microsoft Graph)."""

from __future__ import annotations

import base64
import hashlib
import html
import imaplib
import json
import logging
import quopri
import re
import ssl
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from email import message_from_bytes, policy
from email.utils import getaddresses, parsedate_to_datetime
from enum import StrEnum
from html.parser import HTMLParser
from typing import Any
from urllib.parse import quote

import httpx

from ma_receptionniste import cache_redis
from ma_receptionniste.chiffrement import ErreurChiffrement, dechiffrer_secret
from ma_receptionniste.db import get_session
from ma_receptionniste.email_hotel import (
    URL_GRAPH_MESSAGES,
    AuthentificationEmailHotelExpiree,
    ConfigurationEmailHotelInvalide,
    ConnexionEmailHotelImpossible,
    _etat_lecture_compte,
    _fermer_imap_silencieux,
    _parser_email_strict,
    _rafraichir_token_microsoft,
    citer_dossier_imap,
    compte_a_scope_lecture_microsoft,
    ouvrir_client_imap,
    parser_ligne_list_imap,
    trouver_dossier_sent_imap,
)
from ma_receptionniste.models import CompteEmail, FournisseurEmail, StatutCompteEmail
from ma_receptionniste.tenant import exiger_hotel_id

_LOGGER = logging.getLogger(__name__)

_TTL_CACHE_ECHANGES_SECONDES = 90
_TIMEOUT_HTTP_SECONDES = 15.0
_TAILLE_MAX_EMAIL_OCTETS = 5 * 1024 * 1024
NB_ECHANGES_INITIAL = 10
PAS_CHARGEMENT_ECHANGES = 10
NB_ECHANGES_MAX = 50
_MAX_RESULTATS_DEFAUT = NB_ECHANGES_INITIAL
_TAILLE_MAX_APERCU_IMAP_OCTETS = 16384
_HEADER_FIELDS_IMAP = "MESSAGE-ID DATE FROM TO CC REPLY-TO SUBJECT"

_BALISES_HTML_IGNOREES = frozenset(
    {"script", "style", "iframe", "object", "embed", "head", "noscript", "svg", "template"}
)
_BALISES_HTML_BLOCS = frozenset({"br", "p", "div", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "hr"})
_BALISES_HTML_AUTORISEES = frozenset(
    {
        "p",
        "br",
        "div",
        "span",
        "b",
        "strong",
        "i",
        "em",
        "u",
        "s",
        "ul",
        "ol",
        "li",
        "blockquote",
        "pre",
        "code",
        "hr",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "table",
        "thead",
        "tbody",
        "tr",
        "th",
        "td",
        "a",
    }
)
_BALISES_HTML_VIDES = frozenset({"br", "hr"})

_REGEX_UID = re.compile(rb"\bUID\s+(\d+)", re.IGNORECASE)
_REGEX_FLAGS = re.compile(rb"\bFLAGS\s*\(([^)]*)\)", re.IGNORECASE)
_REGEX_INTERNALDATE = re.compile(rb'\bINTERNALDATE\s+"([^"]+)"', re.IGNORECASE)
_REGEX_SIZE = re.compile(rb"\bRFC822\.SIZE\s+(\d+)", re.IGNORECASE)
_REGEX_BODYSTRUCTURE_DEBUT = re.compile(rb"\bBODYSTRUCTURE\s*\(", re.IGNORECASE)
_REGEX_PIECE_JOINTE_BS = re.compile(rb'"(?:attachment|filename)"', re.IGNORECASE)


def _extraire_bodystructure(meta: bytes) -> bytes | None:
    match = _REGEX_BODYSTRUCTURE_DEBUT.search(meta)
    if match is None:
        return None
    debut = match.end()
    profondeur = 1
    en_chaine = False
    echappe = False
    i = debut
    longueur = len(meta)
    while i < longueur:
        octet = meta[i]
        if en_chaine:
            if echappe:
                echappe = False
            elif octet == 92:  # '\\'
                echappe = True
            elif octet == 34:  # '"'
                en_chaine = False
        else:
            if octet == 34:
                en_chaine = True
            elif octet == 40:  # '('
                profondeur += 1
            elif octet == 41:  # ')'
                profondeur -= 1
                if profondeur == 0:
                    return meta[debut:i]
        i += 1
    return meta[debut:]
_REGEX_SEPARATEUR_TRANSFERT = re.compile(
    r"^-{2,}\s*(Original Message|Message d['’]origine|Forwarded message|Message transféré)\s*-{2,}\s*$",
    re.IGNORECASE,
)
_REGEX_SOULIGNEMENT = re.compile(r"^_{5,}\s*$")
_REGEX_A_ECRIT = re.compile(r"^Le\s+.+a écrit\s*:\s*$", re.IGNORECASE)
_REGEX_WROTE = re.compile(r"^On\s+.+wrote:\s*$", re.IGNORECASE)
_REGEX_INTRO_DEUX_LIGNES = re.compile(r"^(Le|On)\s+.+", re.IGNORECASE)
_REGEX_SUITE_A_ECRIT = re.compile(r"(a écrit\s*:|wrote:)\s*$", re.IGNORECASE)
_REGEX_ENTETE_FROM = re.compile(r"^(From|De)\s*:\s*.+$", re.IGNORECASE)
_REGEX_ENTETE_SUITE = re.compile(r"^(Sent|Date|Envoyé|À|To|Subject|Objet)\s*:", re.IGNORECASE)
_REGEX_SIGNATURE = re.compile(r"^--\s*$")
_REGEX_SEPARATEURS_ADRESSES = re.compile(r"[,;]+")


def nettoyer_texte_discussion(
    texte: str,
    *,
    max_lignes: int = 5,
    max_caracteres: int = 380,
) -> tuple[str, bool]:
    """Retire les citations et signatures d'un e-mail puis tronque l'extrait pour la vue discussion."""
    brut = (texte or "").replace("\r\n", "\n").replace("\r", "\n")
    if not brut.strip():
        return "", False

    def _compacter(lignes_in: Sequence[str]) -> list[str]:
        sortie: list[str] = []
        for ligne_raw in lignes_in:
            ligne = ligne_raw.strip()
            if not ligne:
                if sortie and sortie[-1] != "":
                    sortie.append("")
                continue
            sortie.append(ligne)
        while sortie and sortie[0] == "":
            sortie.pop(0)
        while sortie and sortie[-1] == "":
            sortie.pop()
        return sortie

    lignes = brut.split("\n")
    gardees: list[str] = []
    i = 0
    total = len(lignes)
    a_coupe_citation = False

    while i < total:
        ligne = lignes[i]
        propre = ligne.strip()

        if propre.startswith(">"):
            a_coupe_citation = True
            i += 1
            continue
        if _REGEX_SEPARATEUR_TRANSFERT.match(propre) or _REGEX_SOULIGNEMENT.match(propre):
            a_coupe_citation = True
            break
        if _REGEX_A_ECRIT.match(propre) or _REGEX_WROTE.match(propre):
            a_coupe_citation = True
            break
        if (
            _REGEX_INTRO_DEUX_LIGNES.match(propre)
            and i + 1 < total
            and _REGEX_SUITE_A_ECRIT.search(lignes[i + 1].strip())
        ):
            a_coupe_citation = True
            break
        if _REGEX_ENTETE_FROM.match(propre):
            suivantes = lignes[i + 1 : i + 4]
            if any(_REGEX_ENTETE_SUITE.match(s.strip()) for s in suivantes):
                a_coupe_citation = True
                break
        if _REGEX_SIGNATURE.match(ligne) and any(item.strip() for item in gardees):
            break

        gardees.append(ligne)
        i += 1

    compactes = _compacter(gardees)
    if not compactes:
        sans_chevrons = [re.sub(r"^\s*>+\s?", "", item) for item in lignes]
        compactes = _compacter(sans_chevrons)
        if not compactes:
            return "", False

    est_tronque = False
    if a_coupe_citation:
        # La citation masquée n'empêche pas la bulle d'être considérée tronquée seulement si on coupe l'extrait utile
        pass
    if len(compactes) > max_lignes:
        compactes = compactes[:max_lignes]
        est_tronque = True

    resultat = "\n".join(compactes).strip()
    if len(resultat) > max_caracteres:
        coupe = resultat[:max_caracteres].rstrip()
        dernier_espace = max(coupe.rfind(" "), coupe.rfind("\n"))
        if dernier_espace > max_caracteres // 2:
            coupe = coupe[:dernier_espace].rstrip()
        resultat = coupe
        est_tronque = True

    if est_tronque and not resultat.endswith("…"):
        resultat = f"{resultat}…"

    return resultat, est_tronque


def _parser_sexp_imap(brut: bytes) -> list[Any]:
    """Parseur minimal de S-expression RFC 3501 pour analyser IMAP BODYSTRUCTURE."""
    tokens: list[bytes | str] = []
    i = 0
    longueur = len(brut)
    while i < longueur:
        octet = brut[i]
        if octet in (32, 9, 13, 10):
            i += 1
            continue
        if octet in (40, 41):
            tokens.append(chr(octet))
            i += 1
            continue
        if octet == 34:  # '"'
            i += 1
            tampon = bytearray()
            while i < longueur:
                c = brut[i]
                if c == 92 and i + 1 < longueur:
                    tampon.append(brut[i + 1])
                    i += 2
                    continue
                if c == 34:
                    i += 1
                    break
                tampon.append(c)
                i += 1
            tokens.append(tampon.decode("latin-1", errors="replace"))
            continue
        debut = i
        while i < longueur and brut[i] not in (32, 9, 13, 10, 40, 41):
            i += 1
        atom = brut[debut:i].decode("latin-1", errors="replace")
        tokens.append(atom)

    pile: list[list[Any]] = [[]]
    for tok in tokens:
        if tok == "(":
            nouvelle: list[Any] = []
            pile[-1].append(nouvelle)
            pile.append(nouvelle)
        elif tok == ")":
            if len(pile) > 1:
                pile.pop()
        else:
            valeur = None if (isinstance(tok, str) and tok.upper() == "NIL") else tok
            pile[-1].append(valeur)
    return pile[0]


def _est_disposition_attachment(noeud: list[Any]) -> bool:
    for item in noeud[7:]:
        if isinstance(item, list) and item and isinstance(item[0], str) and item[0].lower() == "attachment":
            return True
    return False


def _extraire_charset_params(params: Any) -> str:
    if isinstance(params, list):
        for i in range(0, len(params) - 1, 2):
            cle = params[i]
            val = params[i + 1]
            if isinstance(cle, str) and cle.lower() == "charset" and isinstance(val, str) and val.strip():
                return val.strip()
    return "utf-8"


def _collecter_parties_texte_imap(noeud: list[Any], prefixe: str) -> list[tuple[str, str, str, str]]:
    if not noeud:
        return []
    if isinstance(noeud[0], list):
        trouves: list[tuple[str, str, str, str]] = []
        for idx, enfant in enumerate(noeud, start=1):
            if not isinstance(enfant, list):
                break
            sous_section = f"{prefixe}.{idx}" if prefixe else str(idx)
            trouves.extend(_collecter_parties_texte_imap(enfant, sous_section))
        return trouves
    maintype = noeud[0].lower() if isinstance(noeud[0], str) else ""
    subtype = noeud[1].lower() if len(noeud) > 1 and isinstance(noeud[1], str) else ""
    if maintype != "text" or subtype not in ("plain", "html"):
        return []
    if _est_disposition_attachment(noeud):
        return []
    params = noeud[2] if len(noeud) > 2 else None
    encoding = noeud[5].lower() if len(noeud) > 5 and isinstance(noeud[5], str) else "7bit"
    charset = _extraire_charset_params(params)
    return [(prefixe or "1", subtype, encoding, charset)]


def _trouver_partie_texte_imap(bs: bytes) -> tuple[str, str, str, str] | None:
    """Identifie la meilleure partie texte (text/plain prioritaire, sinon text/html) dans BODYSTRUCTURE."""
    racine = _parser_sexp_imap(b"(" + bs + b")")
    if not racine or not isinstance(racine[0], list):
        return None
    parties = _collecter_parties_texte_imap(racine[0], "")
    for partie in parties:
        if partie[1] == "plain":
            return partie
    return parties[0] if parties else None


def _decoder_corps_imap_brut(brut: bytes, encoding: str, charset: str) -> str:
    enc = (encoding or "7bit").lower()
    donnees = brut
    if enc == "quoted-printable":
        try:
            donnees = quopri.decodestring(brut)
        except Exception:
            donnees = brut
    elif enc == "base64":
        try:
            donnees = base64.b64decode(re.sub(rb"\s+", b"", brut), validate=False)
        except Exception:
            donnees = brut
    try:
        return donnees.decode(charset or "utf-8", errors="replace")
    except LookupError:
        return donnees.decode("utf-8", errors="replace")


class EtatEchangesEmail(StrEnum):
    ok = "ok"
    non_connecte = "non_connecte"
    desactive = "desactive"
    erreur_auth = "erreur_auth"
    lecture_non_configuree = "lecture_non_configuree"
    scope_lecture_manquant = "scope_lecture_manquant"
    aucune_adresse = "aucune_adresse"
    adresse_hotel_uniquement = "adresse_hotel_uniquement"
    erreur_lecture = "erreur_lecture"


class DirectionEmail(StrEnum):
    recu = "recu"
    envoye = "envoye"


class SourceAdresseEmail(StrEnum):
    reservation = "reservation"
    client = "client"
    les_deux = "les_deux"


class ErreurEchangeEmail(ValueError):
    """Erreur métier lors de la lecture détaillée d'un e-mail."""


@dataclass(frozen=True)
class AdresseRecherchee:
    email: str
    source: SourceAdresseEmail


@dataclass(frozen=True)
class ResumeEchangeEmail:
    identifiant: str
    message_id: str | None
    date: datetime
    direction: DirectionEmail
    expediteur_nom: str
    expediteur_email: str
    destinataires: tuple[str, ...]
    cc: tuple[str, ...]
    objet: str
    apercu: str
    a_pieces_jointes: bool
    non_lu: bool
    sources: tuple[SourceAdresseEmail, ...]
    apercu_tronque: bool = False


@dataclass(frozen=True)
class PieceJointeResume:
    nom: str
    type_mime: str
    taille_octets: int | None


@dataclass(frozen=True)
class DetailEchangeEmail:
    identifiant: str
    date: datetime
    direction: DirectionEmail
    expediteur_nom: str
    expediteur_email: str
    destinataires: tuple[str, ...]
    cc: tuple[str, ...]
    objet: str
    texte: str
    html_sanitise: str | None
    pieces_jointes: tuple[PieceJointeResume, ...]


@dataclass(frozen=True)
class ResultatEchangesEmail:
    etat: EtatEchangesEmail
    emails: tuple[ResumeEchangeEmail, ...]
    adresses_recherchees: tuple[AdresseRecherchee, ...]
    tronque: bool = False
    message: str | None = None
    depuis_cache: bool = False


class _ConvertisseurHtmlTexte(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._morceaux: list[str] = []
        self._profondeur_ignoree = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        balise = tag.lower()
        if balise in _BALISES_HTML_IGNOREES:
            self._profondeur_ignoree += 1
            return
        if self._profondeur_ignoree == 0 and balise in _BALISES_HTML_BLOCS:
            self._morceaux.append("\n")

    def handle_endtag(self, tag: str) -> None:
        balise = tag.lower()
        if balise in _BALISES_HTML_IGNOREES:
            if self._profondeur_ignoree > 0:
                self._profondeur_ignoree -= 1
            return
        if self._profondeur_ignoree == 0 and balise in _BALISES_HTML_BLOCS:
            self._morceaux.append("\n")

    def handle_data(self, data: str) -> None:
        if self._profondeur_ignoree == 0:
            self._morceaux.append(data)

    def texte(self) -> str:
        brut = "".join(self._morceaux).replace("\r\n", "\n").replace("\r", "\n")
        lignes = [" ".join(ligne.split()) for ligne in brut.split("\n")]
        compactes: list[str] = []
        for ligne in lignes:
            if not ligne:
                if compactes and compactes[-1] != "":
                    compactes.append("")
                continue
            compactes.append(ligne)
        return "\n".join(compactes).strip()


class _AssainisseurHtmlEmail(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._morceaux: list[str] = []
        self._pile_ignorees: list[str] = []
        self._pile_ouvertes: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        balise = tag.lower()
        if self._pile_ignorees:
            if balise in _BALISES_HTML_IGNOREES:
                self._pile_ignorees.append(balise)
            return
        if balise in _BALISES_HTML_IGNOREES:
            self._pile_ignorees.append(balise)
            return
        if balise not in _BALISES_HTML_AUTORISEES:
            return
        if balise in _BALISES_HTML_VIDES:
            self._morceaux.append(f"<{balise}>")
            return
        if balise == "a":
            href_valide = ""
            for nom, valeur in attrs:
                if nom.lower() == "href" and valeur:
                    candidat = valeur.strip()
                    cand_min = candidat.lower()
                    if cand_min.startswith(("https://", "http://", "mailto:")):
                        href_valide = candidat
                        break
            if href_valide:
                href_echappe = html.escape(href_valide, quote=True)
                self._morceaux.append(f'<a href="{href_echappe}" target="_blank" rel="noopener noreferrer">')
            else:
                self._morceaux.append("<a>")
        else:
            self._morceaux.append(f"<{balise}>")
        self._pile_ouvertes.append(balise)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        balise = tag.lower()
        if not self._pile_ignorees and balise in _BALISES_HTML_VIDES:
            self._morceaux.append(f"<{balise}>")

    def handle_endtag(self, tag: str) -> None:
        balise = tag.lower()
        if self._pile_ignorees:
            if balise in self._pile_ignorees:
                while self._pile_ignorees:
                    sommet = self._pile_ignorees.pop()
                    if sommet == balise:
                        break
            return
        if balise in _BALISES_HTML_AUTORISEES and balise not in _BALISES_HTML_VIDES and balise in self._pile_ouvertes:
            while self._pile_ouvertes:
                sommet = self._pile_ouvertes.pop()
                self._morceaux.append(f"</{sommet}>")
                if sommet == balise:
                    break

    def handle_data(self, data: str) -> None:
        if not self._pile_ignorees:
            self._morceaux.append(html.escape(data, quote=False))

    def html_propre(self) -> str:
        while self._pile_ouvertes:
            self._morceaux.append(f"</{self._pile_ouvertes.pop()}>")
        return "".join(self._morceaux).strip()


def _html_vers_texte(contenu_html: str) -> str:
    parser = _ConvertisseurHtmlTexte()
    parser.feed(contenu_html or "")
    parser.close()
    return parser.texte()


def _sanitiser_html_email(contenu_html: str) -> str:
    parser = _AssainisseurHtmlEmail()
    parser.feed(contenu_html or "")
    parser.close()
    return parser.html_propre()


def _normaliser_datetime_utc(valeur: datetime | None) -> datetime:
    if valeur is None:
        return datetime(1970, 1, 1, tzinfo=UTC)
    if valeur.tzinfo is None:
        return valeur.replace(tzinfo=UTC)
    return valeur.astimezone(UTC)


def _normaliser_message_id(message_id: str | None) -> str | None:
    if not message_id:
        return None
    propre = message_id.strip().strip("<>").strip().lower()
    return propre or None


def _extraire_adresses_valides(champ: str | None) -> list[str]:
    if not champ or not champ.strip():
        return []
    resultat: list[str] = []
    for morceau in _REGEX_SEPARATEURS_ADRESSES.split(champ):
        candidat = morceau.strip()
        if not candidat:
            continue
        paires = getaddresses([candidat])
        if not paires:
            continue
        for _, addr_spec in paires:
            if not addr_spec or not addr_spec.strip():
                continue
            try:
                adresse = _parser_email_strict(addr_spec.strip())
            except ConfigurationEmailHotelInvalide:
                continue
            resultat.append(adresse.addr_spec.lower())
    return resultat


def resoudre_adresses_echanges(
    email_reservation: str | None,
    email_client: str | None,
    email_hotel: str | None = None,
) -> tuple[tuple[AdresseRecherchee, ...], bool]:
    """Valide, déduplique et qualifie les adresses cibles en excluant l'adresse de l'établissement."""
    hotel_min = (email_hotel or "").strip().lower()
    sources_par_email: dict[str, set[SourceAdresseEmail]] = {}
    ordre: list[str] = []
    hotel_rencontree = False

    for source, brut in (
        (SourceAdresseEmail.reservation, email_reservation),
        (SourceAdresseEmail.client, email_client),
    ):
        for email_min in _extraire_adresses_valides(brut):
            if hotel_min and email_min == hotel_min:
                hotel_rencontree = True
                continue
            if email_min not in sources_par_email:
                sources_par_email[email_min] = set()
                ordre.append(email_min)
            sources_par_email[email_min].add(source)

    adresses: list[AdresseRecherchee] = []
    for email_min in ordre:
        srcs = sources_par_email[email_min]
        if len(srcs) > 1:
            source_finale = SourceAdresseEmail.les_deux
        else:
            source_finale = next(iter(srcs))
        adresses.append(AdresseRecherchee(email=email_min, source=source_finale))

    return tuple(adresses), (hotel_rencontree and not adresses)


def _sources_correspondantes(
    participants: set[str],
    cibles: Sequence[AdresseRecherchee],
) -> tuple[SourceAdresseEmail, ...]:
    trouvees: set[SourceAdresseEmail] = set()
    for cible in cibles:
        if cible.email in participants:
            if cible.source == SourceAdresseEmail.les_deux:
                trouvees.add(SourceAdresseEmail.reservation)
                trouvees.add(SourceAdresseEmail.client)
            else:
                trouvees.add(cible.source)
    if SourceAdresseEmail.reservation in trouvees and SourceAdresseEmail.client in trouvees:
        return (SourceAdresseEmail.reservation, SourceAdresseEmail.client)
    return tuple(sorted(trouvees, key=lambda s: s.value))


def _adresses_hotel(compte: CompteEmail) -> set[str]:
    ensemble = {compte.adresse_email.strip().lower()}
    if (compte.adresse_reponse or "").strip():
        ensemble.add(compte.adresse_reponse.strip().lower())
    return ensemble


def _parser_entete_adresses(valeur: Any) -> list[tuple[str, str]]:
    if not valeur:
        return []
    texte = str(valeur)
    resultat: list[tuple[str, str]] = []
    for nom, addr_spec in getaddresses([texte]):
        propre = (addr_spec or "").strip().lower()
        if propre:
            resultat.append(((nom or "").strip(), propre))
    return resultat


def _parser_date_graph(valeur: str | None) -> datetime:
    if not valeur:
        return datetime(1970, 1, 1, tzinfo=UTC)
    texte = valeur.strip()
    if texte.endswith("Z"):
        texte = texte[:-1] + "+00:00"
    try:
        return _normaliser_datetime_utc(datetime.fromisoformat(texte))
    except ValueError:
        return datetime(1970, 1, 1, tzinfo=UTC)


def _extraire_adresse_graph(bloc: dict[str, Any] | None) -> tuple[str, str]:
    if not isinstance(bloc, dict):
        return "", ""
    ea = bloc.get("emailAddress")
    if not isinstance(ea, dict):
        return "", ""
    return str(ea.get("name") or "").strip(), str(ea.get("address") or "").strip().lower()


def _extraire_liste_graph(blocs: Any) -> list[tuple[str, str]]:
    if not isinstance(blocs, list):
        return []
    resultat: list[tuple[str, str]] = []
    for item in blocs:
        nom, addr = _extraire_adresse_graph(item)
        if addr:
            resultat.append((nom, addr))
    return resultat


def _verifier_id_graph(msg_id: str) -> str:
    propre = (msg_id or "").strip()
    if not propre or "/" in propre or "\\" in propre or ".." in propre or any(ord(c) < 32 for c in propre):
        raise ErreurEchangeEmail("Identifiant de message Microsoft Graph invalide.")
    return propre


def _lister_echanges_graph(
    compte: CompteEmail,
    hotel_id: int,
    adresses: tuple[AdresseRecherchee, ...],
    *,
    max_par_adresse: int = _MAX_RESULTATS_DEFAUT,
) -> ResultatEchangesEmail:
    if not compte_a_scope_lecture_microsoft(compte):
        return ResultatEchangesEmail(
            etat=EtatEchangesEmail.scope_lecture_manquant,
            emails=(),
            adresses_recherchees=adresses,
            message=(
                "La lecture des e-mails n’est pas encore autorisée sur ce compte Microsoft. "
                "Reconnectez-le dans Paramètres > Compte e-mail."
            ),
        )

    hotels_emails = _adresses_hotel(compte)
    collectes: list[ResumeEchangeEmail] = []
    tronque = False

    for cible in adresses:
        requete_search = f'"from:{cible.email} OR to:{cible.email} OR cc:{cible.email}"'
        params = {
            "$search": requete_search,
            "$select": (
                "id,internetMessageId,subject,receivedDateTime,sentDateTime,"
                "from,toRecipients,ccRecipients,replyTo,bodyPreview,body,hasAttachments,isRead,isDraft"
            ),
            "$top": str(max_par_adresse),
        }
        reponse: httpx.Response | None = None
        for tentative in range(2):
            try:
                jeton = _rafraichir_token_microsoft(hotel_id, forcer=tentative > 0)
                reponse = httpx.get(
                    URL_GRAPH_MESSAGES,
                    params=params,
                    headers={
                        "Authorization": f"Bearer {jeton}",
                        "ConsistencyLevel": "eventual",
                        "Prefer": 'outlook.body-content-type="text"',
                    },
                    timeout=_TIMEOUT_HTTP_SECONDES,
                )
            except (
                AuthentificationEmailHotelExpiree,
                ConnexionEmailHotelImpossible,
                ConfigurationEmailHotelInvalide,
            ) as exc:
                return ResultatEchangesEmail(
                    etat=EtatEchangesEmail.erreur_lecture,
                    emails=(),
                    adresses_recherchees=adresses,
                    message=str(exc),
                )
            except httpx.HTTPError as exc:
                return ResultatEchangesEmail(
                    etat=EtatEchangesEmail.erreur_lecture,
                    emails=(),
                    adresses_recherchees=adresses,
                    message=f"Impossible de joindre Microsoft Graph : {exc}",
                )
            if reponse.status_code == 401 and tentative == 0:
                continue
            break

        assert reponse is not None
        if reponse.status_code == 403:
            return ResultatEchangesEmail(
                etat=EtatEchangesEmail.scope_lecture_manquant,
                emails=(),
                adresses_recherchees=adresses,
                message=(
                    "Permission de lecture refusée par Microsoft (Mail.Read). "
                    "Reconnectez le compte dans Paramètres > Compte e-mail."
                ),
            )
        if reponse.status_code != 200:
            return ResultatEchangesEmail(
                etat=EtatEchangesEmail.erreur_lecture,
                emails=(),
                adresses_recherchees=adresses,
                message=f"Impossible de lire les messages Microsoft Graph (HTTP {reponse.status_code}).",
            )

        try:
            donnees = reponse.json()
        except ValueError:
            return ResultatEchangesEmail(
                etat=EtatEchangesEmail.erreur_lecture,
                emails=(),
                adresses_recherchees=adresses,
                message="Réponse Microsoft Graph illisible.",
            )

        items = donnees.get("value") if isinstance(donnees, dict) else None
        if not isinstance(items, list):
            continue
        if len(items) >= max_par_adresse or (isinstance(donnees, dict) and donnees.get("@odata.nextLink")):
            tronque = True

        for msg in items:
            if not isinstance(msg, dict) or msg.get("isDraft") is True:
                continue
            msg_id = str(msg.get("id") or "").strip()
            if not msg_id:
                continue
            exp_nom, exp_email = _extraire_adresse_graph(msg.get("from"))
            dest_liste = _extraire_liste_graph(msg.get("toRecipients"))
            cc_liste = _extraire_liste_graph(msg.get("ccRecipients"))
            reply_liste = _extraire_liste_graph(msg.get("replyTo"))
            participants = {
                addr
                for addr in [
                    exp_email,
                    *(a for _, a in dest_liste),
                    *(a for _, a in cc_liste),
                    *(a for _, a in reply_liste),
                ]
                if addr
            }
            sources = _sources_correspondantes(participants, adresses)
            if not sources:
                continue
            direction = DirectionEmail.envoye if exp_email in hotels_emails else DirectionEmail.recu
            date_brut = (
                msg.get("sentDateTime") if direction == DirectionEmail.envoye else msg.get("receivedDateTime")
            ) or msg.get("receivedDateTime") or msg.get("sentDateTime")
            corps_graph = msg.get("body") if isinstance(msg.get("body"), dict) else None
            if corps_graph and corps_graph.get("content") is not None:
                contenu_brut = str(corps_graph.get("content") or "")
                if str(corps_graph.get("contentType") or "text").lower() == "html":
                    contenu_brut = _html_vers_texte(contenu_brut)
            else:
                contenu_brut = str(msg.get("bodyPreview") or "")
            apercu, apercu_tronque = nettoyer_texte_discussion(contenu_brut)
            collectes.append(
                ResumeEchangeEmail(
                    identifiant=f"graph:{msg_id}",
                    message_id=_normaliser_message_id(msg.get("internetMessageId")),
                    date=_parser_date_graph(str(date_brut or "")),
                    direction=direction,
                    expediteur_nom=exp_nom,
                    expediteur_email=exp_email,
                    destinataires=tuple(addr for _, addr in dest_liste),
                    cc=tuple(addr for _, addr in cc_liste),
                    objet=str(msg.get("subject") or "").strip() or "(Sans objet)",
                    apercu=apercu,
                    apercu_tronque=apercu_tronque,
                    a_pieces_jointes=bool(msg.get("hasAttachments")),
                    non_lu=not bool(msg.get("isRead", True)),
                    sources=sources,
                )
            )

    return ResultatEchangesEmail(
        etat=EtatEchangesEmail.ok,
        emails=tuple(collectes),
        adresses_recherchees=adresses,
        tronque=tronque,
    )


def _lire_detail_graph(compte: CompteEmail, hotel_id: int, msg_id: str) -> DetailEchangeEmail:
    if not compte_a_scope_lecture_microsoft(compte):
        raise ErreurEchangeEmail("Permission Mail.Read requise pour lire ce message.")
    propre_id = _verifier_id_graph(msg_id)
    id_encode = quote(propre_id, safe="")
    url_msg = f"{URL_GRAPH_MESSAGES}/{id_encode}"
    params = {"$select": "id,subject,receivedDateTime,sentDateTime,from,toRecipients,ccRecipients,body,hasAttachments"}

    reponse: httpx.Response | None = None
    for tentative in range(2):
        try:
            jeton = _rafraichir_token_microsoft(hotel_id, forcer=tentative > 0)
            reponse = httpx.get(
                url_msg,
                params=params,
                headers={"Authorization": f"Bearer {jeton}"},
                timeout=_TIMEOUT_HTTP_SECONDES,
            )
        except (
            AuthentificationEmailHotelExpiree,
            ConnexionEmailHotelImpossible,
            ConfigurationEmailHotelInvalide,
        ) as exc:
            raise ErreurEchangeEmail(str(exc)) from exc
        except httpx.HTTPError as exc:
            raise ErreurEchangeEmail(f"Impossible de charger le message Microsoft Graph : {exc}") from exc
        if reponse.status_code == 401 and tentative == 0:
            continue
        break

    assert reponse is not None
    if reponse.status_code != 200:
        raise ErreurEchangeEmail(f"Impossible de lire le message (HTTP {reponse.status_code}).")

    try:
        msg = reponse.json()
    except ValueError as exc:
        raise ErreurEchangeEmail("Réponse Microsoft Graph illisible.") from exc

    exp_nom, exp_email = _extraire_adresse_graph(msg.get("from"))
    dest_liste = _extraire_liste_graph(msg.get("toRecipients"))
    cc_liste = _extraire_liste_graph(msg.get("ccRecipients"))
    direction = DirectionEmail.envoye if exp_email in _adresses_hotel(compte) else DirectionEmail.recu
    date_brut = (
        msg.get("sentDateTime") if direction == DirectionEmail.envoye else msg.get("receivedDateTime")
    ) or msg.get("receivedDateTime") or msg.get("sentDateTime")

    corps = msg.get("body") if isinstance(msg.get("body"), dict) else {}
    type_corps = str(corps.get("contentType") or "text").lower()
    contenu_corps = str(corps.get("content") or "")
    if type_corps == "html":
        texte = _html_vers_texte(contenu_corps)
        html_sanitise = _sanitiser_html_email(contenu_corps) or None
    else:
        texte = contenu_corps.strip()
        html_sanitise = None

    pieces_jointes: list[PieceJointeResume] = []
    if msg.get("hasAttachments"):
        try:
            rep_pj = httpx.get(
                f"{url_msg}/attachments",
                params={"$select": "id,name,contentType,size,isInline"},
                headers={"Authorization": f"Bearer {jeton}"},
                timeout=_TIMEOUT_HTTP_SECONDES,
            )
            if rep_pj.status_code == 200:
                donnees_pj = rep_pj.json()
                for pj in donnees_pj.get("value", []) if isinstance(donnees_pj, dict) else []:
                    if not isinstance(pj, dict) or pj.get("isInline") is True:
                        continue
                    taille = pj.get("size")
                    pieces_jointes.append(
                        PieceJointeResume(
                            nom=str(pj.get("name") or "piece-jointe"),
                            type_mime=str(pj.get("contentType") or "application/octet-stream"),
                            taille_octets=int(taille) if isinstance(taille, int) else None,
                        )
                    )
        except (httpx.HTTPError, ValueError) as exc:
            _LOGGER.warning("Impossible de lister les pièces jointes Graph (%s) : %s", propre_id, exc)

    return DetailEchangeEmail(
        identifiant=f"graph:{propre_id}",
        date=_parser_date_graph(str(date_brut or "")),
        direction=direction,
        expediteur_nom=exp_nom,
        expediteur_email=exp_email,
        destinataires=tuple(addr for _, addr in dest_liste),
        cc=tuple(addr for _, addr in cc_liste),
        objet=str(msg.get("subject") or "").strip() or "(Sans objet)",
        texte=texte,
        html_sanitise=html_sanitise,
        pieces_jointes=tuple(pieces_jointes),
    )


def _dossiers_recherche_imap(client: imaplib.IMAP4) -> list[tuple[str, bool, bool]]:
    """Retourne les dossiers à interroger : (nom_wire, est_sent, est_all)."""
    statut, lignes = client.list('""', "*")
    if statut != "OK" or not lignes:
        return [("INBOX", False, False)]

    entrees: list[tuple[frozenset[str], str]] = []
    for ligne in lignes:
        if not ligne:
            continue
        parse = parser_ligne_list_imap(ligne)
        if parse is None:
            continue
        flags, _, nom_brut = parse
        if "\\noselect" in flags:
            continue
        entrees.append((flags, nom_brut))

    for flags, nom_brut in entrees:
        if "\\all" in flags:
            return [(nom_brut, False, True)]

    dossiers: list[tuple[str, bool, bool]] = []
    vus: set[str] = set()

    def ajouter(nom: str, est_sent: bool) -> None:
        if nom not in vus:
            vus.add(nom)
            dossiers.append((nom, est_sent, False))

    for flags, nom_brut in entrees:
        if nom_brut.upper() == "INBOX" and "\\trash" not in flags and "\\junk" not in flags:
            ajouter(nom_brut, False)
            break
    else:
        ajouter("INBOX", False)

    sent_detecte = trouver_dossier_sent_imap(client)
    if sent_detecte:
        ajouter(sent_detecte, True)

    for flags, nom_brut in entrees:
        if "\\drafts" in flags or "\\trash" in flags or "\\junk" in flags:
            continue
        if "\\archive" in flags:
            ajouter(nom_brut, False)

    return dossiers


def _decomposer_fetch_imap(donnees: Sequence[Any]) -> list[tuple[bytes, bytes]]:
    """Regroupe les fragments d'une réponse IMAP FETCH en couples (metadonnees, corps)."""
    resultat: list[tuple[bytes, bytes]] = []
    i = 0
    total = len(donnees)
    while i < total:
        item = donnees[i]
        if isinstance(item, tuple) and len(item) >= 2:
            meta = item[0] if isinstance(item[0], bytes) else str(item[0]).encode("latin-1", errors="ignore")
            corps = item[1] if isinstance(item[1], bytes) else str(item[1]).encode("latin-1", errors="ignore")
            if i + 1 < total and isinstance(donnees[i + 1], bytes) and donnees[i + 1] != b")":
                meta = meta + b" " + donnees[i + 1]
                i += 1
            resultat.append((meta, corps))
        i += 1
    return resultat


def _parser_internaldate_imap(meta: bytes) -> datetime:
    match = _REGEX_INTERNALDATE.search(meta)
    if match is None:
        return datetime(1970, 1, 1, tzinfo=UTC)
    texte = match.group(1).decode("ascii", errors="ignore")
    tt = imaplib.Internaldate2tuple(f'INTERNALDATE "{texte}"'.encode("ascii"))
    if tt is None:
        return datetime(1970, 1, 1, tzinfo=UTC)
    return datetime.fromtimestamp(time.mktime(tt), tz=UTC)


def _parser_date_email_imap(entete_date: Any, meta: bytes) -> datetime:
    if entete_date:
        try:
            dt = parsedate_to_datetime(str(entete_date))
            return _normaliser_datetime_utc(dt)
        except (TypeError, ValueError, IndexError):
            pass
    return _parser_internaldate_imap(meta)


def _resoudre_identifiants_imap(compte: CompteEmail) -> tuple[str, int, str, str, str]:
    host = (compte.imap_host or "").strip()
    port = int(compte.imap_port or 0)
    securite = (compte.imap_security or "").strip().lower()
    if not host or not (1 <= port <= 65535) or securite not in {"ssl", "starttls"}:
        raise ConfigurationEmailHotelInvalide("La configuration IMAP de l’établissement est incomplète.")
    user = (compte.imap_user or "").strip() or (compte.smtp_user or "").strip() or compte.adresse_email
    secret_chiffre = compte.imap_password_chiffre or compte.smtp_password_chiffre or ""
    if not secret_chiffre:
        raise ConfigurationEmailHotelInvalide("Mot de passe IMAP manquant.")
    password = dechiffrer_secret(secret_chiffre)
    if not password:
        raise ConfigurationEmailHotelInvalide("Mot de passe IMAP manquant.")
    return host, port, securite, user, password


def _uid_search_imap(
    client: imaplib.IMAP4,
    champ: str,
    adresse: str,
    *,
    exclure_draft: bool,
) -> list[int]:
    criteres = ("NOT", "DRAFT", champ, f'"{adresse}"') if exclure_draft else (champ, f'"{adresse}"')
    try:
        statut, reponse = client.uid("SEARCH", None, *criteres)
    except imaplib.IMAP4.error:
        if exclure_draft:
            statut, reponse = client.uid("SEARCH", None, champ, f'"{adresse}"')
        else:
            return []
    if statut != "OK" and exclure_draft:
        try:
            statut, reponse = client.uid("SEARCH", None, champ, f'"{adresse}"')
        except imaplib.IMAP4.error:
            return []
    if statut != "OK" or not reponse or not reponse[0]:
        return []
    brut = reponse[0].decode("ascii", errors="ignore") if isinstance(reponse[0], bytes) else str(reponse[0])
    return [int(tok) for tok in brut.split() if tok.isdigit()]


def _decoder_dossier_b64(dossier_b64: str) -> str:
    try:
        nom = base64.urlsafe_b64decode(dossier_b64.encode("ascii")).decode("utf-8")
    except (ValueError, UnicodeDecodeError) as exc:
        raise ErreurEchangeEmail("Identifiant de dossier IMAP invalide.") from exc
    if not nom or any(ord(car) < 32 for car in nom):
        raise ErreurEchangeEmail("Identifiant de dossier IMAP invalide.")
    return nom


def _encoder_dossier_b64(dossier: str) -> str:
    return base64.urlsafe_b64encode(dossier.encode("utf-8")).decode("ascii")


def _lister_echanges_imap(
    compte: CompteEmail,
    adresses: tuple[AdresseRecherchee, ...],
    *,
    max_par_dossier: int = _MAX_RESULTATS_DEFAUT,
) -> ResultatEchangesEmail:
    try:
        host, port, securite, user, password = _resoudre_identifiants_imap(compte)
    except (ConfigurationEmailHotelInvalide, ErreurChiffrement) as exc:
        return ResultatEchangesEmail(
            etat=EtatEchangesEmail.erreur_lecture,
            emails=(),
            adresses_recherchees=adresses,
            message=str(exc),
        )

    client: imaplib.IMAP4 | None = None
    hotels_emails = _adresses_hotel(compte)
    collectes: list[ResumeEchangeEmail] = []
    tronque = False

    try:
        client = ouvrir_client_imap(
            host=host,
            port=port,
            security=securite,
            user=user,
            password=password,
            preset_smtp=compte.preset_smtp,
        )
        dossiers = _dossiers_recherche_imap(client)
        fetch_spec = f"(FLAGS INTERNALDATE BODYSTRUCTURE BODY.PEEK[HEADER.FIELDS ({_HEADER_FIELDS_IMAP})])"

        for dossier, est_sent, est_all in dossiers:
            statut_sel, _ = client.select(citer_dossier_imap(dossier), readonly=True)
            if statut_sel != "OK":
                continue

            uids_set: set[int] = set()
            for cible in adresses:
                for champ in ("FROM", "TO", "CC"):
                    uids_set.update(_uid_search_imap(client, champ, cible.email, exclure_draft=est_all))

            if not uids_set:
                continue

            uids_tries = sorted(uids_set, reverse=True)
            if len(uids_tries) > max_par_dossier:
                tronque = True
                uids_tries = uids_tries[:max_par_dossier]

            statut_fetch, donnees_fetch = client.uid(
                "FETCH",
                ",".join(str(uid) for uid in uids_tries),
                fetch_spec,
            )
            if statut_fetch != "OK" or not donnees_fetch:
                continue

            dossier_b64 = _encoder_dossier_b64(dossier)
            for meta, brut_entetes in _decomposer_fetch_imap(donnees_fetch):
                match_uid = _REGEX_UID.search(meta)
                if match_uid is None:
                    continue
                uid_str = match_uid.group(1).decode("ascii")
                match_flags = _REGEX_FLAGS.search(meta)
                flags_dossier = {
                    f.decode("latin-1", errors="ignore").lower()
                    for f in (match_flags.group(1).split() if match_flags else [])
                }
                if "\\draft" in flags_dossier:
                    continue
                non_lu = "\\seen" not in flags_dossier
                bs = _extraire_bodystructure(meta)
                a_pj = bool(bs and _REGEX_PIECE_JOINTE_BS.search(bs))

                msg = message_from_bytes(brut_entetes, policy=policy.default)
                exp_liste = _parser_entete_adresses(msg.get("From"))
                dest_liste = _parser_entete_adresses(msg.get("To"))
                cc_liste = _parser_entete_adresses(msg.get("Cc"))
                reply_liste = _parser_entete_adresses(msg.get("Reply-To"))

                participants = {
                    addr
                    for addr in (
                        *(a for _, a in exp_liste),
                        *(a for _, a in dest_liste),
                        *(a for _, a in cc_liste),
                        *(a for _, a in reply_liste),
                    )
                    if addr
                }
                sources = _sources_correspondantes(participants, adresses)
                if not sources:
                    continue

                exp_nom, exp_email = exp_liste[0] if exp_liste else ("", "")
                direction = (
                    DirectionEmail.envoye
                    if (est_sent or exp_email in hotels_emails)
                    else DirectionEmail.recu
                )
                objet = " ".join(str(msg.get("Subject") or "").splitlines()).strip() or "(Sans objet)"
                apercu = ""
                apercu_tronque = False
                partie_texte = _trouver_partie_texte_imap(bs) if bs else None
                if partie_texte is not None:
                    section, subtype, encoding, charset = partie_texte
                    brut_texte = b""
                    try:
                        statut_txt, donnees_txt = client.uid(
                            "FETCH",
                            uid_str,
                            f"(BODY.PEEK[{section}]<0.{_TAILLE_MAX_APERCU_IMAP_OCTETS}>)",
                        )
                        if statut_txt != "OK" or not donnees_txt:
                            statut_txt, donnees_txt = client.uid("FETCH", uid_str, f"(BODY.PEEK[{section}])")
                        if statut_txt == "OK" and donnees_txt:
                            fragments_txt = _decomposer_fetch_imap(donnees_txt)
                            if fragments_txt:
                                brut_texte = fragments_txt[0][1]
                    except (imaplib.IMAP4.error, OSError, ssl.SSLError):
                        brut_texte = b""
                    if brut_texte:
                        texte_decode = _decoder_corps_imap_brut(brut_texte, encoding, charset)
                        if subtype == "html":
                            texte_decode = _html_vers_texte(texte_decode)
                        apercu, apercu_tronque = nettoyer_texte_discussion(texte_decode)

                collectes.append(
                    ResumeEchangeEmail(
                        identifiant=f"imap:{dossier_b64}:{uid_str}",
                        message_id=_normaliser_message_id(str(msg.get("Message-ID") or "")),
                        date=_parser_date_email_imap(msg.get("Date"), meta),
                        direction=direction,
                        expediteur_nom=exp_nom,
                        expediteur_email=exp_email,
                        destinataires=tuple(addr for _, addr in dest_liste),
                        cc=tuple(addr for _, addr in cc_liste),
                        objet=objet,
                        apercu=apercu,
                        apercu_tronque=apercu_tronque,
                        a_pieces_jointes=a_pj,
                        non_lu=non_lu,
                        sources=sources,
                    )
                )
    except (
        ConnexionEmailHotelImpossible,
        ConfigurationEmailHotelInvalide,
        imaplib.IMAP4.error,
        OSError,
        ssl.SSLError,
    ) as exc:
        return ResultatEchangesEmail(
            etat=EtatEchangesEmail.erreur_lecture,
            emails=(),
            adresses_recherchees=adresses,
            message=str(exc),
        )
    finally:
        _fermer_imap_silencieux(client)

    return ResultatEchangesEmail(
        etat=EtatEchangesEmail.ok,
        emails=tuple(collectes),
        adresses_recherchees=adresses,
        tronque=tronque,
    )


def _decoder_partie_texte(part) -> str:
    charge = part.get_payload(decode=True)
    if charge is None:
        brut = part.get_payload()
        return brut if isinstance(brut, str) else ""
    charset = part.get_content_charset() or "utf-8"
    try:
        return charge.decode(charset, errors="replace")
    except LookupError:
        return charge.decode("utf-8", errors="replace")


def _lire_detail_imap(compte: CompteEmail, dossier_b64: str, uid: str) -> DetailEchangeEmail:
    if not uid.isdigit():
        raise ErreurEchangeEmail("Identifiant UID IMAP invalide.")
    dossier = _decoder_dossier_b64(dossier_b64)
    try:
        host, port, securite, user, password = _resoudre_identifiants_imap(compte)
    except (ConfigurationEmailHotelInvalide, ErreurChiffrement) as exc:
        raise ErreurEchangeEmail(str(exc)) from exc

    client: imaplib.IMAP4 | None = None
    try:
        client = ouvrir_client_imap(
            host=host,
            port=port,
            security=securite,
            user=user,
            password=password,
            preset_smtp=compte.preset_smtp,
        )
        statut_sel, _ = client.select(citer_dossier_imap(dossier), readonly=True)
        if statut_sel != "OK":
            raise ErreurEchangeEmail("Le dossier IMAP contenant ce message est inaccessible.")

        depasse_taille = False
        statut_sz, donnees_sz = client.uid("FETCH", uid, "(RFC822.SIZE)")
        if statut_sz == "OK" and donnees_sz:
            for item in donnees_sz:
                ligne = item[0] if isinstance(item, tuple) else item
                if isinstance(ligne, bytes):
                    match_sz = _REGEX_SIZE.search(ligne)
                    if match_sz and int(match_sz.group(1)) > _TAILLE_MAX_EMAIL_OCTETS:
                        depasse_taille = True
                        break

        commande = "(FLAGS INTERNALDATE BODY.PEEK[HEADER])" if depasse_taille else "(FLAGS INTERNALDATE BODY.PEEK[])"
        statut_fetch, donnees_fetch = client.uid("FETCH", uid, commande)
        if statut_fetch != "OK" or not donnees_fetch:
            raise ErreurEchangeEmail("Message introuvable sur le serveur IMAP.")

        fragments = _decomposer_fetch_imap(donnees_fetch)
        if not fragments:
            raise ErreurEchangeEmail("Message introuvable sur le serveur IMAP.")
        meta, brut = fragments[0]
    except (
        ConnexionEmailHotelImpossible,
        ConfigurationEmailHotelInvalide,
        imaplib.IMAP4.error,
        OSError,
        ssl.SSLError,
    ) as exc:
        raise ErreurEchangeEmail(str(exc)) from exc
    finally:
        _fermer_imap_silencieux(client)

    msg = message_from_bytes(brut, policy=policy.default)
    exp_liste = _parser_entete_adresses(msg.get("From"))
    dest_liste = _parser_entete_adresses(msg.get("To"))
    cc_liste = _parser_entete_adresses(msg.get("Cc"))
    exp_nom, exp_email = exp_liste[0] if exp_liste else ("", "")
    direction = DirectionEmail.envoye if exp_email in _adresses_hotel(compte) else DirectionEmail.recu
    objet = " ".join(str(msg.get("Subject") or "").splitlines()).strip() or "(Sans objet)"

    textes: list[str] = []
    htmls: list[str] = []
    pieces_jointes: list[PieceJointeResume] = []

    if depasse_taille:
        texte = "Ce message dépasse la limite de taille d’affichage (5 Mo). Consultez-le depuis votre messagerie."
        html_sanitise = None
    else:
        parties = list(msg.walk()) if msg.is_multipart() else [msg]
        for part in parties:
            if part.is_multipart():
                continue
            disposition = (part.get_content_disposition() or "").lower()
            nom_fichier = part.get_filename()
            type_mime = part.get_content_type() or "application/octet-stream"
            if disposition == "attachment" or (nom_fichier and type_mime not in ("text/plain", "text/html")):
                charge_pj = part.get_payload(decode=True)
                pieces_jointes.append(
                    PieceJointeResume(
                        nom=nom_fichier or "piece-jointe",
                        type_mime=type_mime,
                        taille_octets=len(charge_pj) if isinstance(charge_pj, bytes) else None,
                    )
                )
                continue
            if type_mime == "text/plain":
                contenu = _decoder_partie_texte(part).strip()
                if contenu:
                    textes.append(contenu)
            elif type_mime == "text/html":
                contenu = _decoder_partie_texte(part).strip()
                if contenu:
                    htmls.append(contenu)

        html_brut = "\n".join(htmls)
        texte = "\n\n".join(textes).strip() if textes else (_html_vers_texte(html_brut) if html_brut else "")
        html_sanitise = _sanitiser_html_email(html_brut) or None if html_brut else None

    return DetailEchangeEmail(
        identifiant=f"imap:{dossier_b64}:{uid}",
        date=_parser_date_email_imap(msg.get("Date"), meta),
        direction=direction,
        expediteur_nom=exp_nom,
        expediteur_email=exp_email,
        destinataires=tuple(addr for _, addr in dest_liste),
        cc=tuple(addr for _, addr in cc_liste),
        objet=objet,
        texte=texte,
        html_sanitise=html_sanitise,
        pieces_jointes=tuple(pieces_jointes),
    )


def _fusionner_resumes(existant: ResumeEchangeEmail, nouveau: ResumeEchangeEmail) -> ResumeEchangeEmail:
    sources_set = set(existant.sources) | set(nouveau.sources)
    if SourceAdresseEmail.reservation in sources_set and SourceAdresseEmail.client in sources_set:
        sources_fusionnees = (SourceAdresseEmail.reservation, SourceAdresseEmail.client)
    else:
        sources_fusionnees = tuple(sorted(sources_set, key=lambda s: s.value))
    direction = (
        DirectionEmail.envoye
        if DirectionEmail.envoye in (existant.direction, nouveau.direction)
        else existant.direction
    )
    objet = existant.objet if existant.objet != "(Sans objet)" else nouveau.objet
    if existant.apercu:
        apercu, apercu_tronque = existant.apercu, existant.apercu_tronque
    else:
        apercu, apercu_tronque = nouveau.apercu, nouveau.apercu_tronque
    return ResumeEchangeEmail(
        identifiant=existant.identifiant,
        message_id=existant.message_id or nouveau.message_id,
        date=max(existant.date, nouveau.date),
        direction=direction,
        expediteur_nom=existant.expediteur_nom or nouveau.expediteur_nom,
        expediteur_email=existant.expediteur_email or nouveau.expediteur_email,
        destinataires=existant.destinataires or nouveau.destinataires,
        cc=existant.cc or nouveau.cc,
        objet=objet,
        apercu=apercu,
        apercu_tronque=apercu_tronque,
        a_pieces_jointes=existant.a_pieces_jointes or nouveau.a_pieces_jointes,
        non_lu=existant.non_lu and nouveau.non_lu,
        sources=sources_fusionnees,
    )


def _dedupliquer_et_trier(
    items: Sequence[ResumeEchangeEmail],
    *,
    max_resultats: int,
) -> tuple[tuple[ResumeEchangeEmail, ...], bool]:
    par_cle: dict[str, ResumeEchangeEmail] = {}
    for item in items:
        cle = f"mid:{item.message_id}" if item.message_id else f"id:{item.identifiant}"
        if cle in par_cle:
            par_cle[cle] = _fusionner_resumes(par_cle[cle], item)
        else:
            par_cle[cle] = item
    tries = sorted(par_cle.values(), key=lambda e: (e.date, e.identifiant), reverse=True)
    tronque = len(tries) > max_resultats
    return tuple(tries[:max_resultats]), tronque


def _serialiser_resultat(res: ResultatEchangesEmail) -> dict[str, Any]:
    return {
        "etat": res.etat.value,
        "tronque": res.tronque,
        "message": res.message,
        "adresses_recherchees": [{"email": a.email, "source": a.source.value} for a in res.adresses_recherchees],
        "emails": [
            {
                "identifiant": e.identifiant,
                "message_id": e.message_id,
                "date": e.date.isoformat(),
                "direction": e.direction.value,
                "expediteur_nom": e.expediteur_nom,
                "expediteur_email": e.expediteur_email,
                "destinataires": list(e.destinataires),
                "cc": list(e.cc),
                "objet": e.objet,
                "apercu": e.apercu,
                "apercu_tronque": e.apercu_tronque,
                "a_pieces_jointes": e.a_pieces_jointes,
                "non_lu": e.non_lu,
                "sources": [s.value for s in e.sources],
            }
            for e in res.emails
        ],
    }


def _deserialiser_resultat(brut: dict[str, Any]) -> ResultatEchangesEmail:
    return ResultatEchangesEmail(
        etat=EtatEchangesEmail(brut["etat"]),
        tronque=bool(brut.get("tronque", False)),
        message=brut.get("message"),
        depuis_cache=True,
        adresses_recherchees=tuple(
            AdresseRecherchee(email=a["email"], source=SourceAdresseEmail(a["source"]))
            for a in brut.get("adresses_recherchees", [])
        ),
        emails=tuple(
            ResumeEchangeEmail(
                identifiant=e["identifiant"],
                message_id=e.get("message_id"),
                date=_normaliser_datetime_utc(datetime.fromisoformat(e["date"])),
                direction=DirectionEmail(e["direction"]),
                expediteur_nom=e.get("expediteur_nom", ""),
                expediteur_email=e.get("expediteur_email", ""),
                destinataires=tuple(e.get("destinataires", [])),
                cc=tuple(e.get("cc", [])),
                objet=e.get("objet", "(Sans objet)"),
                apercu=e.get("apercu", ""),
                apercu_tronque=bool(e.get("apercu_tronque", False)),
                a_pieces_jointes=bool(e.get("a_pieces_jointes", False)),
                non_lu=bool(e.get("non_lu", False)),
                sources=tuple(SourceAdresseEmail(s) for s in e.get("sources", [])),
            )
            for e in brut.get("emails", [])
        ),
    )


def invalider_cache_echanges_hotel(hotel_id: int | None = None) -> None:
    hid = exiger_hotel_id() if hotel_id is None else int(hotel_id)
    cache_redis.incrementer_version_echanges_email(hid)


def lister_echanges_reservation(
    email_reservation: str | None,
    email_client: str | None,
    *,
    hotel_id: int | None = None,
    forcer_rafraichissement: bool = False,
    max_resultats: int = _MAX_RESULTATS_DEFAUT,
) -> ResultatEchangesEmail:
    """Liste les e-mails échangés avec les adresses de réservation et client, triés du plus récent au plus ancien."""
    hid = exiger_hotel_id() if hotel_id is None else int(hotel_id)
    with get_session(hid) as session:
        compte = session.get(CompteEmail, hid)
        if compte is None:
            return ResultatEchangesEmail(
                etat=EtatEchangesEmail.non_connecte,
                emails=(),
                adresses_recherchees=(),
                message="Aucun compte e-mail n’est connecté pour cet établissement.",
            )
        session.expunge(compte)

    lecture_ok, raison = _etat_lecture_compte(compte)
    if not lecture_ok:
        if compte.statut == StatutCompteEmail.desactive:
            return ResultatEchangesEmail(
                etat=EtatEchangesEmail.desactive,
                emails=(),
                adresses_recherchees=(),
                message="Le compte e-mail de l’établissement est actuellement désactivé.",
            )
        if compte.statut == StatutCompteEmail.erreur_auth:
            return ResultatEchangesEmail(
                etat=EtatEchangesEmail.erreur_auth,
                emails=(),
                adresses_recherchees=(),
                message="Le compte e-mail nécessite une reconnexion pour afficher les échanges.",
            )
        if raison == "scope_lecture_manquant":
            return ResultatEchangesEmail(
                etat=EtatEchangesEmail.scope_lecture_manquant,
                emails=(),
                adresses_recherchees=(),
                message=(
                    "La lecture des e-mails n’est pas encore autorisée sur ce compte Microsoft. "
                    "Reconnectez-le dans Paramètres > Compte e-mail."
                ),
            )
        return ResultatEchangesEmail(
            etat=EtatEchangesEmail.lecture_non_configuree,
            emails=(),
            adresses_recherchees=(),
            message=(
                "La réception IMAP n’est pas configurée sur ce compte e-mail (envoi seul). "
                "Activez IMAP dans Paramètres > Compte e-mail."
            ),
        )

    adresses, hotel_uniquement = resoudre_adresses_echanges(
        email_reservation,
        email_client,
        email_hotel=compte.adresse_email,
    )
    if hotel_uniquement:
        return ResultatEchangesEmail(
            etat=EtatEchangesEmail.adresse_hotel_uniquement,
            emails=(),
            adresses_recherchees=(),
            message=(
                "L’adresse renseignée est celle de l’établissement : "
                "saisissez l’adresse du client pour afficher les échanges."
            ),
        )
    if not adresses:
        return ResultatEchangesEmail(
            etat=EtatEchangesEmail.aucune_adresse,
            emails=(),
            adresses_recherchees=(),
            message="Renseignez un email sur la réservation ou la fiche client pour afficher les échanges.",
        )

    version = cache_redis.version_echanges_email(hid)
    modifie_iso = _normaliser_datetime_utc(compte.modifie_le).isoformat()
    empreinte_source = json.dumps(
        {
            "modifie": modifie_iso,
            "max": max_resultats,
            "adresses": sorted((a.email, a.source.value) for a in adresses),
        },
        separators=(",", ":"),
    ).encode("utf-8")
    cle_hash = hashlib.sha256(empreinte_source).hexdigest()[:24]
    cle_cache = f"email:echanges:{hid}:v{version}:{cle_hash}"

    if not forcer_rafraichissement:
        try:
            en_cache = cache_redis.lire_json(cle_cache)
            if isinstance(en_cache, dict):
                return _deserialiser_resultat(en_cache)
        except Exception:
            _LOGGER.warning("Lecture du cache des échanges e-mail échouée (hotel_id=%s)", hid, exc_info=True)

    if compte.fournisseur == FournisseurEmail.microsoft_oauth:
        brut = _lister_echanges_graph(compte, hid, adresses, max_par_adresse=max_resultats)
    elif compte.fournisseur == FournisseurEmail.smtp:
        brut = _lister_echanges_imap(compte, adresses, max_par_dossier=max_resultats)
    else:
        return ResultatEchangesEmail(
            etat=EtatEchangesEmail.lecture_non_configuree,
            emails=(),
            adresses_recherchees=adresses,
            message="Fournisseur de messagerie non pris en charge pour la lecture.",
        )

    if brut.etat != EtatEchangesEmail.ok:
        return brut

    emails_tries, tronque_fusion = _dedupliquer_et_trier(brut.emails, max_resultats=max_resultats)
    final = ResultatEchangesEmail(
        etat=EtatEchangesEmail.ok,
        emails=emails_tries,
        adresses_recherchees=adresses,
        tronque=brut.tronque or tronque_fusion,
        depuis_cache=False,
    )
    try:
        cache_redis.ecrire_json(cle_cache, _serialiser_resultat(final), ttl_secondes=_TTL_CACHE_ECHANGES_SECONDES)
    except Exception:
        _LOGGER.warning("Écriture du cache des échanges e-mail échouée (hotel_id=%s)", hid, exc_info=True)
    return final


def lire_detail_echange_email(identifiant: str, *, hotel_id: int | None = None) -> DetailEchangeEmail:
    """Charge à la demande le corps complet et les pièces jointes d'un échange e-mail."""
    hid = exiger_hotel_id() if hotel_id is None else int(hotel_id)
    propre = (identifiant or "").strip()
    if not propre:
        raise ErreurEchangeEmail("Identifiant d’e-mail manquant.")

    with get_session(hid) as session:
        compte = session.get(CompteEmail, hid)
        if compte is None:
            raise ErreurEchangeEmail("Aucun compte e-mail n’est connecté.")
        session.expunge(compte)

    if compte.statut != StatutCompteEmail.actif:
        raise ErreurEchangeEmail("Le compte e-mail n’est pas actif.")

    if propre.startswith("graph:"):
        if compte.fournisseur != FournisseurEmail.microsoft_oauth:
            raise ErreurEchangeEmail("Cet identifiant ne correspond pas au fournisseur connecté.")
        return _lire_detail_graph(compte, hid, propre[len("graph:") :])

    if propre.startswith("imap:"):
        if compte.fournisseur != FournisseurEmail.smtp:
            raise ErreurEchangeEmail("Cet identifiant ne correspond pas au fournisseur connecté.")
        morceaux = propre.split(":", 2)
        if len(morceaux) != 3:
            raise ErreurEchangeEmail("Identifiant IMAP invalide.")
        return _lire_detail_imap(compte, morceaux[1], morceaux[2])

    raise ErreurEchangeEmail("Identifiant d’e-mail non reconnu.")
