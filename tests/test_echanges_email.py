from __future__ import annotations

import imaplib
import re
import socket
from datetime import UTC, datetime, timedelta
from email import message_from_bytes, policy
from email.message import EmailMessage

import httpx
import pytest

from ma_receptionniste import cache_redis, db, echanges_email, email_hotel
from ma_receptionniste.administration import creer_hotel_avec_admin
from ma_receptionniste.auth import register_user
from ma_receptionniste.chiffrement import chiffrer_secret
from ma_receptionniste.echanges_email import (
    NB_ECHANGES_INITIAL,
    DirectionEmail,
    EtatEchangesEmail,
    SourceAdresseEmail,
    lire_detail_echange_email,
    lister_echanges_reservation,
    nettoyer_texte_discussion,
    resoudre_adresses_echanges,
)
from ma_receptionniste.email_hotel import (
    SCOPES_MICROSOFT_OAUTH,
    URL_GRAPH_MESSAGES,
    URL_GRAPH_SEND_MAIL,
    ConfigurationEmailHotelInvalide,
    decoder_utf7_imap,
    envoyer_email_hotel,
    etat_messagerie_hotel,
    valider_hote_imap_reseau,
)
from ma_receptionniste.models import CompteEmail, FournisseurEmail, StatutCompteEmail, User
from ma_receptionniste.tenant import contexte_hotel

_MDP = "EchangesSecret2026!"


def _dns_public(host: str, port: int, *args, **kwargs):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]


def _creer_admin(hotel_id: int, suffixe: str) -> User:
    with db.get_session(hotel_id) as session:
        admin = register_user(
            session,
            f"admin-{suffixe}@hotel-panorama.fr",
            f"Admin {suffixe}",
            _MDP,
            hotel_id=hotel_id,
            est_admin=True,
        )
        session.refresh(admin)
        session.expunge(admin)
        return admin


def _construire_email(
    *,
    expediteur: str,
    destinataire: str,
    objet: str,
    date_rfc: str,
    message_id: str,
    corps_texte: str | None = None,
    corps_html: str | None = None,
    cc: str | None = None,
    piece_jointe: tuple[str, bytes] | None = None,
) -> bytes:
    msg = EmailMessage()
    msg["From"] = expediteur
    msg["To"] = destinataire
    if cc:
        msg["Cc"] = cc
    msg["Subject"] = objet
    msg["Date"] = date_rfc
    msg["Message-ID"] = message_id
    if corps_texte is not None and corps_html is not None:
        msg.set_content(corps_texte)
        msg.add_alternative(corps_html, subtype="html")
    elif corps_html is not None:
        msg.set_content(corps_html, subtype="html")
    else:
        msg.set_content(corps_texte or "")
    if piece_jointe is not None:
        nom_pj, contenu_pj = piece_jointe
        msg.add_attachment(contenu_pj, maintype="application", subtype="pdf", filename=nom_pj)
    return msg.as_bytes()


class _FauxSMTP:
    def __init__(self, messages: list[object]) -> None:
        self._messages = messages

    def __enter__(self) -> _FauxSMTP:
        return self

    def __exit__(self, *args) -> None:
        return None

    def ehlo(self) -> None:
        return None

    def starttls(self, *, context=None) -> None:
        return None

    def login(self, user: str, password: str) -> None:
        return None

    def send_message(self, message) -> None:
        self._messages.append(message)


class _FauxIMAP:
    def __init__(
        self,
        *,
        dossiers: list[bytes],
        messages_par_dossier: dict[str, dict[int, tuple[bytes, bytes, bytes]]],
        instances: list[_FauxIMAP],
        erreur_login: bool = False,
        erreur_append: bool = False,
    ) -> None:
        self._dossiers = dossiers
        self._messages_par_dossier = messages_par_dossier
        self._erreur_login = erreur_login
        self._erreur_append = erreur_append
        self.dossier_courant: str | None = None
        self.selects: list[tuple[str, bool]] = []
        self.fetch_cmds: list[str] = []
        self.appends: list[tuple[str, str, bytes]] = []
        self.logged_out = False
        instances.append(self)

    def starttls(self, *, ssl_context=None) -> None:
        return None

    def login(self, user: str, password: str) -> tuple[str, list[bytes]]:
        if self._erreur_login:
            raise imaplib.IMAP4.error("AUTHENTICATIONFAILED Invalid credentials")
        return "OK", [b"Logged in"]

    def noop(self) -> tuple[str, list[bytes]]:
        return "OK", [b"NOOP ok"]

    def list(self, reference: str = '""', pattern: str = "*") -> tuple[str, list[bytes]]:
        return "OK", list(self._dossiers)

    def select(self, mailbox: str = "INBOX", readonly: bool = False) -> tuple[str, list[bytes]]:
        nom = mailbox.strip('"').replace('\\"', '"').replace("\\\\", "\\")
        self.dossier_courant = nom
        self.selects.append((nom, readonly))
        return ("OK", [b"1"]) if nom in self._messages_par_dossier else ("NO", [b"Missing"])

    def uid(self, command: str, *args) -> tuple[str, list]:
        cmd = command.upper()
        dossier = self._messages_par_dossier.get(self.dossier_courant or "", {})
        if cmd == "SEARCH":
            # args = (charset, ...criteres)
            criteres = [str(a) for a in args[1:]]
            # Prend le dernier argument comme terme de recherche substring.
            terme = criteres[-1].strip('"').lower()
            champ = criteres[-2].upper()
            exclure_draft = "NOT" in criteres and "DRAFT" in criteres
            trouves: list[str] = []
            for uid_num, (flags, _internal, raw) in dossier.items():
                if exclure_draft and b"\\draft" in flags.lower():
                    continue
                texte_raw = raw.decode("utf-8", errors="ignore")
                valeur_champ = ""
                for ligne in texte_raw.splitlines():
                    if ligne.lower().startswith(f"{champ.lower()}:"):
                        valeur_champ = ligne.split(":", 1)[1].lower()
                        break
                if terme in valeur_champ:
                    trouves.append(str(uid_num))
            return "OK", [" ".join(trouves).encode("ascii")]

        if cmd == "FETCH":
            uids_str = str(args[0])
            spec = str(args[1])
            self.fetch_cmds.append(spec)
            reponses: list = []
            for tok in uids_str.split(","):
                if not tok.isdigit():
                    continue
                uid_num = int(tok)
                if uid_num not in dossier:
                    continue
                flags, internaldate, raw = dossier[uid_num]
                if "RFC822.SIZE" in spec.upper():
                    reponses.append(f"{uid_num} (UID {uid_num} RFC822.SIZE {len(raw)})".encode("ascii"))
                    continue
                a_pj = b"Content-Disposition: attachment" in raw
                msg_parse = message_from_bytes(raw, policy=policy.default)
                if msg_parse.is_multipart():
                    parties_map: dict[str, bytes] = {}
                    sous_bs: list[bytes] = []
                    for idx_p, part in enumerate(msg_parse.get_payload(), start=1):
                        sec = str(idx_p)
                        mt = (part.get_content_maintype() or "text").lower()
                        st = (part.get_content_subtype() or "plain").lower()
                        cs = part.get_content_charset() or "utf-8"
                        enc = (part.get("Content-Transfer-Encoding") or "7bit").lower()
                        payload_brut = part.get_payload(decode=False)
                        if isinstance(payload_brut, str):
                            parties_map[sec] = payload_brut.encode("utf-8", errors="replace")
                        else:
                            parties_map[sec] = part.get_payload(decode=True) or b""
                        disp = (part.get_content_disposition() or "").lower()
                        if disp == "attachment":
                            nom_f = part.get_filename() or "piece-jointe"
                            sous_bs.append(
                                f'("{mt}" "{st}" ("name" "{nom_f}") NIL NIL "{enc}" '
                                f'{len(parties_map[sec])} NIL ("attachment" ("filename" "{nom_f}")))'.encode("latin-1")
                            )
                        else:
                            sous_bs.append(
                                f'("{mt}" "{st}" ("charset" "{cs}") NIL NIL "{enc}" '
                                f'{len(parties_map[sec])} 1)'.encode("latin-1")
                            )
                    bs = b"(" + b" ".join(sous_bs) + b' "mixed")'
                else:
                    mt = (msg_parse.get_content_maintype() or "text").lower()
                    st = (msg_parse.get_content_subtype() or "plain").lower()
                    cs = msg_parse.get_content_charset() or "utf-8"
                    enc = (msg_parse.get("Content-Transfer-Encoding") or "7bit").lower()
                    payload_brut = msg_parse.get_payload(decode=False)
                    octets_p = (
                        payload_brut.encode("utf-8", errors="replace")
                        if isinstance(payload_brut, str)
                        else (msg_parse.get_payload(decode=True) or b"")
                    )
                    parties_map = {"1": octets_p}
                    bs = f'("{mt}" "{st}" ("charset" "{cs}") NIL NIL "{enc}" {len(octets_p)} 1)'.encode("latin-1")

                match_partiel = re.search(r"BODY\.PEEK\[(\d+(?:\.\d+)*)\](?:<0\.(\d+)>)?", spec, re.IGNORECASE)
                if match_partiel is not None:
                    section = match_partiel.group(1)
                    limite = int(match_partiel.group(2)) if match_partiel.group(2) else None
                    corps_part = parties_map.get(section, b"")
                    if limite is not None:
                        corps_part = corps_part[:limite]
                    meta = f"{uid_num} (UID {uid_num} BODY[{section}]<0> {{{len(corps_part)}}})".encode("ascii")
                    reponses.append((meta, corps_part))
                    reponses.append(b")")
                    continue

                if a_pj and b'"attachment"' not in bs:
                    bs = (
                        b'((("text" "plain" NIL NIL NIL "7bit" 10 1) '
                        b'("application" "pdf" ("name" "doc.pdf") NIL NIL "base64" 20 NIL '
                        b'("attachment" ("filename" "doc.pdf")))) "mixed")'
                    )
                entetes = raw.split(b"\r\n\r\n", 1)[0]
                if "\r\n\r\n" not in raw.decode("latin-1"):
                    entetes = raw.split(b"\n\n", 1)[0]
                corps = raw if "BODY.PEEK[]" in spec.upper() else entetes
                meta = (
                    f'{uid_num} (UID {uid_num} FLAGS ({flags.decode("ascii")}) '
                    f'INTERNALDATE "{internaldate.decode("ascii")}" BODYSTRUCTURE '
                ).encode("ascii") + bs + b" BODY[HEADER] {" + str(len(corps)).encode("ascii") + b"}"
                reponses.append((meta, corps))
                reponses.append(b")")
            return "OK", reponses
        return "NO", []

    def append(self, mailbox: str, flags: str, date_time, message: bytes) -> tuple[str, list[bytes]]:
        if self._erreur_append:
            raise OSError("IMAP append timeout")
        self.appends.append((mailbox, flags, message))
        return "OK", [b"APPEND completed"]

    def logout(self) -> tuple[str, list[bytes]]:
        self.logged_out = True
        return "BYE", [b"Bye"]


def _configurer_compte_smtp_imap(
    hotel_id: int,
    *,
    preset_smtp: str = "ovh",
    adresse_email: str = "contact@hotel-panorama.fr",
    imap_host: str | None = "ssl0.ovh.net",
    imap_port: int | None = 993,
    imap_security: str | None = "ssl",
    imap_user: str | None = None,
    imap_password: str | None = None,
) -> None:
    with db.get_session(hotel_id) as session:
        compte = CompteEmail(
            hotel_id=hotel_id,
            fournisseur=FournisseurEmail.smtp,
            preset_smtp=preset_smtp,
            statut=StatutCompteEmail.actif,
            adresse_email=adresse_email,
            smtp_host="ssl0.ovh.net",
            smtp_port=465,
            smtp_security="ssl",
            smtp_user=adresse_email,
            smtp_password_chiffre=chiffrer_secret("smtp-pass"),
            imap_host=imap_host,
            imap_port=imap_port,
            imap_security=imap_security,
            imap_user=imap_user,
            imap_password_chiffre=chiffrer_secret(imap_password) if imap_password else None,
        )
        session.add(compte)
        session.commit()


def test_resoudre_adresses_echanges_et_exclusion_hotel() -> None:
    adresses, hotel_seul = resoudre_adresses_echanges(
        "  Client@Example.com , invalide ; ",
        "client@example.com",
        email_hotel="contact@hotel.fr",
    )
    assert hotel_seul is False
    assert [(a.email, a.source) for a in adresses] == [("client@example.com", SourceAdresseEmail.les_deux)]

    adresses2, hotel_seul2 = resoudre_adresses_echanges(
        "resa@example.com",
        "Client2@Example.com",
        email_hotel="contact@hotel.fr",
    )
    assert hotel_seul2 is False
    assert [(a.email, a.source) for a in adresses2] == [
        ("resa@example.com", SourceAdresseEmail.reservation),
        ("client2@example.com", SourceAdresseEmail.client),
    ]

    adresses3, hotel_seul3 = resoudre_adresses_echanges(
        "CONTACT@hotel.fr",
        "pas-un-email",
        email_hotel="contact@hotel.fr",
    )
    assert adresses3 == ()
    assert hotel_seul3 is True


def test_decoder_utf7_imap_et_anti_ssrf() -> None:
    assert decoder_utf7_imap("&AMk-l&AOk-ments envoy&AOk-s") == "Éléments envoyés"
    assert decoder_utf7_imap("A&-T") == "A&T"
    with pytest.raises(ConfigurationEmailHotelInvalide):
        valider_hote_imap_reseau("127.0.0.1", 993)
    with pytest.raises(ConfigurationEmailHotelInvalide):
        valider_hote_imap_reseau("postgres.internal", 993)


def test_nettoyer_texte_discussion_citations_signatures_et_troncature() -> None:
    extrait_fr, tronque_fr = nettoyer_texte_discussion(
        "Bonjour,\nNous arrivons vers 18h.\n\n"
        "Le 17 déc. 2026 à 10:00, Hôtel Panorama <contact@hotel.fr> a écrit :\n"
        "> Bonjour, à quelle heure arrivez-vous ?\n"
    )
    assert extrait_fr == "Bonjour,\nNous arrivons vers 18h."
    assert tronque_fr is False

    extrait_en, _ = nettoyer_texte_discussion(
        "Thank you!\nOn Thu, Dec 17, 2026 at 10:00 AM Hotel wrote:\n> See you soon\n"
    )
    assert extrait_en == "Thank you!"

    extrait_outlook, _ = nettoyer_texte_discussion(
        "Parfait, merci.\n"
        "De : Client <client@example.com>\n"
        "Envoyé : jeudi 17 décembre 2026 09:00\n"
        "Objet : Réservation\n"
        "Ancien message."
    )
    assert extrait_outlook == "Parfait, merci."

    extrait_transfert, _ = nettoyer_texte_discussion(
        "Voici l'info.\n-----Original Message-----\nTexte ancien"
    )
    assert extrait_transfert == "Voici l'info."

    extrait_sig, _ = nettoyer_texte_discussion("Merci d'avance.\n-- \nJean Dupont\n06 00 00 00 00")
    assert extrait_sig == "Merci d'avance."

    extrait_lignes, tronque_lignes = nettoyer_texte_discussion(
        "L1\nL2\nL3\nL4\nL5\nL6\nL7", max_lignes=5, max_caracteres=380
    )
    assert tronque_lignes is True
    assert extrait_lignes.endswith("…")
    assert "L6" not in extrait_lignes

    extrait_chars, tronque_chars = nettoyer_texte_discussion("mot " * 120, max_lignes=10, max_caracteres=60)
    assert tronque_chars is True
    assert extrait_chars.endswith("…")
    assert len(extrait_chars) <= 61

    extrait_repli, _ = nettoyer_texte_discussion("> Message transféré uniquement\n> Seconde ligne")
    assert "Message transféré uniquement" in extrait_repli
    assert not extrait_repli.startswith(">")


def test_imap_inbox_sent_utf7_readonly_filtrage_exact_dedup_et_detail(
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configurer_compte_smtp_imap(hotel_defaut_id)
    msg_recu_resa = _construire_email(
        expediteur='"Jean Dupont" <resa@example.com>',
        destinataire="contact@hotel-panorama.fr",
        objet="=?UTF-8?Q?Question_arriv=C3=A9e?=",
        date_rfc="Thu, 17 Dec 2026 10:00:00 +0100",
        message_id="<msg-1@example.com>",
        corps_texte=(
            "Bonjour, arrivée prévue vers 18h.\n\n"
            "Le 16 déc. 2026 à 09:00, Hôtel Panorama a écrit :\n"
            "> À quelle heure arrivez-vous ?"
        ),
    )
    msg_faux_positif = _construire_email(
        expediteur="faux-resa@example.com",
        destinataire="contact@hotel-panorama.fr",
        objet="Ne doit pas apparaître",
        date_rfc="Fri, 18 Dec 2026 09:00:00 +0100",
        message_id="<msg-fp@example.com>",
        corps_texte="Sous-chaîne piégeuse.",
    )
    msg_envoye_client = _construire_email(
        expediteur="contact@hotel-panorama.fr",
        destinataire="client@example.com",
        cc="resa@example.com",
        objet="Votre facture",
        date_rfc="Fri, 18 Dec 2026 14:30:00 +0100",
        message_id="<msg-2@hotel.fr>",
        corps_html=(
            "<html><body><p>Bonjour <b>Marie</b></p>"
            '<script>alert(1)</script><img src="https://evil.test/px.png">'
            '<a href="javascript:alert(2)">Mauvais</a>'
            '<a href="https://hotel-panorama.fr">Bon lien</a>'
            '<p onclick="evil()">Merci</p></body></html>'
        ),
        piece_jointe=("facture-12.pdf", b"%PDF-1.4\n%test"),
    )

    instances: list[_FauxIMAP] = []
    dossiers = [
        b'(\\HasNoChildren) "/" "INBOX"',
        b'(\\HasNoChildren) "/" "&AMk-l&AOk-ments envoy&AOk-s"',
    ]
    messages = {
        "INBOX": {
            1: (b"", b"17-Dec-2026 09:00:00 +0000", msg_recu_resa),
            2: (b"\\Seen", b"18-Dec-2026 08:00:00 +0000", msg_faux_positif),
            # Doublon volontaire du message envoyé avec le même Message-ID
            3: (b"\\Seen", b"18-Dec-2026 13:30:00 +0000", msg_envoye_client),
        },
        "&AMk-l&AOk-ments envoy&AOk-s": {
            10: (b"\\Seen", b"18-Dec-2026 13:30:00 +0000", msg_envoye_client),
        },
    }

    monkeypatch.setattr(email_hotel.socket, "getaddrinfo", _dns_public)
    monkeypatch.setattr(
        email_hotel.imaplib,
        "IMAP4_SSL",
        lambda *a, **kw: _FauxIMAP(dossiers=dossiers, messages_par_dossier=messages, instances=instances),
    )

    with contexte_hotel(hotel_defaut_id):
        res = lister_echanges_reservation("resa@example.com", "client@example.com")
        assert res.etat == EtatEchangesEmail.ok
        assert res.depuis_cache is False
        assert len(res.emails) == 2

        # Trié du plus récent au plus ancien.
        premier, second = res.emails
        assert premier.message_id == "msg-2@hotel.fr"
        assert premier.direction == DirectionEmail.envoye
        assert premier.a_pieces_jointes is True
        assert premier.sources == (SourceAdresseEmail.reservation, SourceAdresseEmail.client)
        assert "Bonjour Marie" in premier.apercu
        assert "alert(1)" not in premier.apercu
        assert second.message_id == "msg-1@example.com"
        assert second.direction == DirectionEmail.recu
        assert second.objet == "Question arrivée"
        assert second.non_lu is True
        assert second.sources == (SourceAdresseEmail.reservation,)
        assert second.apercu == "Bonjour, arrivée prévue vers 18h."

        # Lecture strictement en readonly + BODY.PEEK, sans BODY.PEEK[] complet ni téléchargement PDF au listage.
        assert instances[0].selects == [("INBOX", True), ("&AMk-l&AOk-ments envoy&AOk-s", True)]
        assert all("BODY.PEEK[" in cmd for cmd in instances[0].fetch_cmds)
        assert all("BODY.PEEK[]" not in cmd.upper() for cmd in instances[0].fetch_cmds)
        assert any("<0.16384>" in cmd for cmd in instances[0].fetch_cmds)
        assert instances[0].logged_out is True

        # Deuxième appel servi depuis le cache.
        res_cache = lister_echanges_reservation("resa@example.com", "client@example.com")
        assert res_cache.depuis_cache is True
        assert len(instances) == 1

        # Lecture détaillée + assainissement HTML anti-XSS + pièces jointes.
        detail = lire_detail_echange_email(premier.identifiant)
        assert "Bonjour Marie" in detail.texte
        assert "alert(1)" not in detail.texte
        assert detail.html_sanitise is not None
        assert "<script" not in detail.html_sanitise.lower()
        assert "<img" not in detail.html_sanitise.lower()
        assert "onclick" not in detail.html_sanitise.lower()
        assert "javascript:" not in detail.html_sanitise.lower()
        assert 'href="https://hotel-panorama.fr"' in detail.html_sanitise
        assert [pj.nom for pj in detail.pieces_jointes] == ["facture-12.pdf"]


def test_imap_all_mail_exclut_draft_et_erreur_ne_casse_pas_statut(
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configurer_compte_smtp_imap(hotel_defaut_id, preset_smtp="gmail", imap_host="imap.gmail.com")
    msg_ok = _construire_email(
        expediteur="client@example.com",
        destinataire="contact@hotel-panorama.fr",
        objet="OK",
        date_rfc="Fri, 18 Dec 2026 11:00:00 +0100",
        message_id="<ok@example.com>",
        corps_texte="OK",
    )
    msg_draft = _construire_email(
        expediteur="contact@hotel-panorama.fr",
        destinataire="client@example.com",
        objet="Brouillon",
        date_rfc="Fri, 18 Dec 2026 12:00:00 +0100",
        message_id="<draft@example.com>",
        corps_texte="Draft",
    )
    instances: list[_FauxIMAP] = []
    dossiers = [b'(\\All \\HasNoChildren) "/" "[Gmail]/All Mail"']
    messages = {
        "[Gmail]/All Mail": {
            1: (b"\\Seen", b"18-Dec-2026 10:00:00 +0000", msg_ok),
            2: (b"\\Draft", b"18-Dec-2026 11:00:00 +0000", msg_draft),
        }
    }
    monkeypatch.setattr(email_hotel.socket, "getaddrinfo", _dns_public)
    monkeypatch.setattr(
        email_hotel.imaplib,
        "IMAP4_SSL",
        lambda *a, **kw: _FauxIMAP(dossiers=dossiers, messages_par_dossier=messages, instances=instances),
    )

    with contexte_hotel(hotel_defaut_id):
        res = lister_echanges_reservation("client@example.com", None)
        assert res.etat == EtatEchangesEmail.ok
        assert [e.objet for e in res.emails] == ["OK"]
        assert instances[0].selects == [("[Gmail]/All Mail", True)]

    # Erreur d'authentification IMAP : etat erreur_lecture, mais CompteEmail reste actif.
    monkeypatch.setattr(
        email_hotel.imaplib,
        "IMAP4_SSL",
        lambda *a, **kw: _FauxIMAP(
            dossiers=dossiers, messages_par_dossier=messages, instances=[], erreur_login=True
        ),
    )
    with contexte_hotel(hotel_defaut_id):
        res_err = lister_echanges_reservation("client@example.com", None, forcer_rafraichissement=True)
        assert res_err.etat == EtatEchangesEmail.erreur_lecture
        assert etat_messagerie_hotel().statut == StatutCompteEmail.actif


    # Vérifie aussi la limite par défaut à 10 échanges et tronque=True quand > 10 messages.
    dossiers_12 = [b'(\\HasNoChildren) "/" "INBOX"']
    messages_12 = {
        "INBOX": {
            idx: (
                b"\\Seen",
                f"{10 + idx:02d}-Dec-2026 10:00:00 +0000".encode("ascii"),
                _construire_email(
                    expediteur="client@example.com",
                    destinataire="contact@hotel-panorama.fr",
                    objet=f"Message {idx}",
                    date_rfc=f"Fri, {10 + (idx % 18):02d} Dec 2026 {idx % 24:02d}:00:00 +0100",
                    message_id=f"<m-{idx}@example.com>",
                    corps_texte=f"Contenu {idx}",
                ),
            )
            for idx in range(1, 13)
        }
    }
    monkeypatch.setattr(
        email_hotel.imaplib,
        "IMAP4_SSL",
        lambda *a, **kw: _FauxIMAP(dossiers=dossiers_12, messages_par_dossier=messages_12, instances=[]),
    )
    with contexte_hotel(hotel_defaut_id):
        res_10 = lister_echanges_reservation("client@example.com", None, forcer_rafraichissement=True)
        assert NB_ECHANGES_INITIAL == 10
        assert res_10.etat == EtatEchangesEmail.ok
        assert len(res_10.emails) == 10
        assert res_10.tronque is True


def test_imap_append_sent_ovh_gmail_et_erreur_non_bloquante(
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    messages_smtp: list[object] = []
    instances_imap: list[_FauxIMAP] = []
    dossiers = [
        b'(\\HasNoChildren) "/" "INBOX"',
        b'(\\HasNoChildren \\Sent) "/" "Sent"',
    ]

    monkeypatch.setattr(email_hotel.socket, "getaddrinfo", _dns_public)
    monkeypatch.setattr(email_hotel.smtplib, "SMTP_SSL", lambda *a, **kw: _FauxSMTP(messages_smtp))
    monkeypatch.setattr(email_hotel.smtplib, "SMTP", lambda *a, **kw: _FauxSMTP(messages_smtp))
    monkeypatch.setattr(
        email_hotel.imaplib,
        "IMAP4_SSL",
        lambda *a, **kw: _FauxIMAP(
            dossiers=dossiers, messages_par_dossier={"INBOX": {}, "Sent": {}}, instances=instances_imap
        ),
    )

    # 1. OVH avec IMAP -> APPEND dans "Sent" avec (\Seen) + invalidation du cache échanges.
    _configurer_compte_smtp_imap(hotel_defaut_id, preset_smtp="ovh", imap_host="ssl0.ovh.net")
    with contexte_hotel(hotel_defaut_id):
        version_avant = cache_redis.version_echanges_email(hotel_defaut_id)
        envoyer_email_hotel("client@example.com", "Confirmation OVH", "Bonjour")
        assert len(messages_smtp) == 1
        assert len(instances_imap) == 1
        assert len(instances_imap[0].appends) == 1
        mailbox, flags, raw = instances_imap[0].appends[0]
        assert mailbox == '"Sent"'
        assert flags == r"(\Seen)"
        assert b"Confirmation OVH" in raw
        assert cache_redis.version_echanges_email(hotel_defaut_id) > version_avant

    # 2. Gmail -> aucun IMAP APPEND (Gmail archive déjà automatiquement).
    with db.get_session(hotel_defaut_id) as session:
        compte = session.get(CompteEmail, hotel_defaut_id)
        assert compte is not None
        compte.preset_smtp = "gmail"
        compte.imap_host = "imap.gmail.com"
        session.add(compte)
        session.commit()

    instances_imap.clear()
    with contexte_hotel(hotel_defaut_id):
        envoyer_email_hotel("client@example.com", "Confirmation Gmail", "Bonjour")
        assert len(instances_imap) == 0

    # 3. OVH avec IMAP APPEND en échec -> l'envoi SMTP réussit quand même et le compte reste actif.
    with db.get_session(hotel_defaut_id) as session:
        compte = session.get(CompteEmail, hotel_defaut_id)
        assert compte is not None
        compte.preset_smtp = "ovh"
        compte.imap_host = "ssl0.ovh.net"
        session.add(compte)
        session.commit()

    monkeypatch.setattr(
        email_hotel.imaplib,
        "IMAP4_SSL",
        lambda *a, **kw: _FauxIMAP(
            dossiers=dossiers,
            messages_par_dossier={"INBOX": {}, "Sent": {}},
            instances=instances_imap,
            erreur_append=True,
        ),
    )
    with contexte_hotel(hotel_defaut_id):
        envoyer_email_hotel("client@example.com", "Confirmation Résiliente", "Bonjour")
        assert etat_messagerie_hotel().statut == StatutCompteEmail.actif


def test_microsoft_graph_scope_retrocompat_lecture_et_403(
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MICROSOFT_OAUTH_CLIENT_ID", "ms-client")
    monkeypatch.setenv("MICROSOFT_OAUTH_CLIENT_SECRET", "ms-secret")
    monkeypatch.setenv("APP_PUBLIC_URL", "https://app.example.com")

    ancien_scope = "offline_access https://graph.microsoft.com/User.Read https://graph.microsoft.com/Mail.Send"
    with db.get_session(hotel_defaut_id) as session:
        session.add(
            CompteEmail(
                hotel_id=hotel_defaut_id,
                fournisseur=FournisseurEmail.microsoft_oauth,
                statut=StatutCompteEmail.actif,
                adresse_email="accueil@hotel-m365.fr",
                oauth_scopes=ancien_scope,
                oauth_access_token_chiffre=chiffrer_secret("old-access"),
                oauth_refresh_token_chiffre=chiffrer_secret("old-refresh"),
                oauth_expire_le=datetime.now(UTC) - timedelta(minutes=5),
            )
        )
        session.commit()

    scopes_refresh: list[str] = []

    def faux_post(url, data=None, json=None, headers=None, timeout=None):
        if "/oauth2/v2.0/token" in url:
            scopes_refresh.append(data["scope"])
            return httpx.Response(200, json={"access_token": "new-access", "expires_in": 3600})
        if url == URL_GRAPH_SEND_MAIL:
            return httpx.Response(202)
        raise AssertionError(url)

    monkeypatch.setattr(email_hotel.httpx, "post", faux_post)

    # Ancien compte sans Mail.Read : lecture signale scope_lecture_manquant mais refresh/envoi marchent toujours.
    with contexte_hotel(hotel_defaut_id):
        res_manquant = lister_echanges_reservation("client@example.com", None)
        assert res_manquant.etat == EtatEchangesEmail.scope_lecture_manquant
        envoyer_email_hotel("client@example.com", "Envoi ancien token", "OK")
        assert scopes_refresh == [ancien_scope]

    # Compte avec Mail.Read : $search, exclusion brouillon, retry 401, détail + pièces jointes.
    with db.get_session(hotel_defaut_id) as session:
        compte = session.get(CompteEmail, hotel_defaut_id)
        assert compte is not None
        compte.oauth_scopes = SCOPES_MICROSOFT_OAUTH
        compte.oauth_expire_le = datetime.now(UTC) + timedelta(hours=1)
        session.add(compte)
        session.commit()

    compteur = {"401": 1, "403": False}

    def faux_get(url, params=None, headers=None, timeout=None):
        if compteur["403"]:
            return httpx.Response(403)
        if url == URL_GRAPH_MESSAGES:
            if compteur["401"] > 0:
                compteur["401"] -= 1
                return httpx.Response(401)
            return httpx.Response(
                200,
                json={
                    "value": [
                        {
                            "id": "m-draft",
                            "internetMessageId": "<draft@m365>",
                            "subject": "Draft",
                            "isDraft": True,
                            "from": {"emailAddress": {"name": "Hôtel", "address": "accueil@hotel-m365.fr"}},
                            "toRecipients": [{"emailAddress": {"address": "client@example.com"}}],
                            "receivedDateTime": "2026-12-18T12:00:00Z",
                        },
                        {
                            "id": "m-ok",
                            "internetMessageId": "<ok@m365>",
                            "subject": "Confirmation M365",
                            "bodyPreview": "Tout est confirmé",
                            "body": {
                                "contentType": "text",
                                "content": "Tout est confirmé !\n\nOn Thu, Dec 17, 2026 wrote:\n> Ancien texte",
                            },
                            "isDraft": False,
                            "isRead": False,
                            "hasAttachments": True,
                            "from": {"emailAddress": {"name": "Client", "address": "client@example.com"}},
                            "toRecipients": [{"emailAddress": {"address": "accueil@hotel-m365.fr"}}],
                            "receivedDateTime": "2026-12-18T10:00:00Z",
                        },
                    ]
                },
            )
        if url == f"{URL_GRAPH_MESSAGES}/m-ok":
            return httpx.Response(
                200,
                json={
                    "id": "m-ok",
                    "subject": "Confirmation M365",
                    "receivedDateTime": "2026-12-18T10:00:00Z",
                    "from": {"emailAddress": {"name": "Client", "address": "client@example.com"}},
                    "toRecipients": [{"emailAddress": {"address": "accueil@hotel-m365.fr"}}],
                    "hasAttachments": True,
                    "body": {"contentType": "html", "content": "<p>Texte <b>M365</b></p>"},
                },
            )
        if url == f"{URL_GRAPH_MESSAGES}/m-ok/attachments":
            return httpx.Response(
                200,
                json={
                    "value": [
                        {"id": "a1", "name": "billet.pdf", "contentType": "application/pdf", "size": 2048},
                        {"id": "a2", "name": "logo.png", "contentType": "image/png", "size": 512, "isInline": True},
                    ]
                },
            )
        raise AssertionError(url)

    monkeypatch.setattr(echanges_email.httpx, "get", faux_get)

    with contexte_hotel(hotel_defaut_id):
        res = lister_echanges_reservation("client@example.com", None)
        assert res.etat == EtatEchangesEmail.ok
        assert [e.objet for e in res.emails] == ["Confirmation M365"]
        assert res.emails[0].apercu == "Tout est confirmé !"
        assert compteur["401"] == 0

        detail = lire_detail_echange_email(res.emails[0].identifiant)
        assert detail.texte == "Texte M365"
        assert [pj.nom for pj in detail.pieces_jointes] == ["billet.pdf"]

        compteur["403"] = True
        res_403 = lister_echanges_reservation("client@example.com", None, forcer_rafraichissement=True)
        assert res_403.etat == EtatEchangesEmail.scope_lecture_manquant
        assert etat_messagerie_hotel().statut == StatutCompteEmail.actif


def test_isolation_cache_echanges_entre_hotels_et_config_imap_separee(
    hotel_defaut_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    creation_b = creer_hotel_avec_admin(
        nom="Hôtel B Echanges",
        slug="hotel-b-echanges",
        admin_email="admin@hotel-b-echanges.fr",
        admin_nom="Admin B",
        admin_mot_de_passe=_MDP,
        verifier_droits=False,
    )
    hotel_b = creation_b.hotel.id
    assert hotel_b is not None

    admin_a = _creer_admin(hotel_defaut_id, "iso-ech")
    monkeypatch.setattr(email_hotel.socket, "getaddrinfo", _dns_public)
    monkeypatch.setattr(email_hotel.smtplib, "SMTP_SSL", lambda *a, **kw: _FauxSMTP([]))
    monkeypatch.setattr(email_hotel.smtplib, "SMTP", lambda *a, **kw: _FauxSMTP([]))
    monkeypatch.setattr(
        email_hotel.imaplib,
        "IMAP4_SSL",
        lambda *a, **kw: _FauxIMAP(
            dossiers=[b'(\\HasNoChildren) "/" "INBOX"'],
            messages_par_dossier={
                "INBOX": {
                    1: (
                        b"\\Seen",
                        b"18-Dec-2026 10:00:00 +0000",
                        _construire_email(
                            expediteur="client@example.com",
                            destinataire="resa@hotel-a.fr",
                            objet="Secret A",
                            date_rfc="Fri, 18 Dec 2026 11:00:00 +0100",
                            message_id="<secret-a@example.com>",
                            corps_texte="Confidentiel A",
                        ),
                    )
                }
            },
            instances=[],
        ),
    )

    monkeypatch.setattr(email_hotel, "current_user", lambda: admin_a)
    with contexte_hotel(hotel_defaut_id):
        resume = email_hotel.tester_et_enregistrer_compte_smtp(
            adresse_email="resa@hotel-a.fr",
            mot_de_passe="cle-smtp-brevo",
            smtp_user="login-brevo",
            preset_smtp="brevo",
            activer_imap=True,
            imap_host="imap.ovh.net",
            imap_port=993,
            imap_security="ssl",
            imap_user="boite@hotel-a.fr",
            imap_mot_de_passe="secret-imap-separe",
            tester_imap=True,
        )
        assert resume.imap_password_configure is True
        assert resume.lecture_disponible is True
        with db.get_session(hotel_defaut_id) as session:
            brut = session.get(CompteEmail, hotel_defaut_id)
            assert brut is not None and brut.imap_password_chiffre is not None
            assert "secret-imap-separe" not in brut.imap_password_chiffre

        res_a = lister_echanges_reservation("client@example.com", None)
        assert [e.objet for e in res_a.emails] == ["Secret A"]

    # Hôtel B n'a aucun compte e-mail : ne doit jamais voir le cache de A.
    with contexte_hotel(hotel_b):
        res_b = lister_echanges_reservation("client@example.com", None)
        assert res_b.etat == EtatEchangesEmail.non_connecte
        assert res_b.emails == ()
