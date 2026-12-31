"""Réglages du compte Stancer et de l'identité du vendeur de la plateforme."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import sqlalchemy as sa
from sqlmodel import select

from ma_receptionniste.administration import ErreurAdministration, _exiger_super_admin
from ma_receptionniste.chiffrement import ErreurChiffrement, chiffrer_secret, dechiffrer_secret
from ma_receptionniste.db import get_session, get_session_globale
from ma_receptionniste.envoi_email import envoi_emails_possible
from ma_receptionniste.models import (
    Abonnement,
    ConfigurationAbonnementPlateforme,
    Hotel,
    ModeEnvironnementPaiement,
    PaiementAbonnement,
    StatutAbonnement,
    StatutPaiementAbonnement,
)
from ma_receptionniste.reinitialisation_mdp import ErreurReinitialisation, valider_format_email
from ma_receptionniste.stancer import ClientStancer, ErreurStancer, IdentiteStancer, mode_de_cle
from ma_receptionniste.tenant import contexte_hotel

VERSION_CGV = "30 décembre 2026"

_CHEMIN_CGV = Path(__file__).resolve().parent / "assets" / "cgv_abonnement.md"
_STATUTS_ABONNEMENT_EN_COURS = frozenset(
    {StatutAbonnement.essai, StatutAbonnement.actif, StatutAbonnement.impaye}
)
_CARACTERES_MD = re.compile(r"([\\`*_{}\[\]()#!|~])")


@dataclass(frozen=True)
class Vendeur:
    denomination: str = ""
    forme_juridique: str = ""
    capital: str = ""
    adresse: str = ""
    siren: str = ""
    immatriculation: str = ""
    numero_tva: str = ""
    email: str = ""
    telephone: str = ""

    @property
    def complet(self) -> bool:
        return all(
            bool(valeur.strip())
            for valeur in (self.denomination, self.adresse, self.siren, self.numero_tva, self.email)
        )


@dataclass(frozen=True)
class EtatCompteStancer:
    enregistree: bool
    mode: ModeEnvironnementPaiement | None
    modifie_le: datetime | None
    vendeur: Vendeur
    emails_possibles: bool = True

    @property
    def souscription_ouverte(self) -> bool:
        return self.enregistree and self.vendeur.complet and self.emails_possibles


def _vendeur_depuis_config(config: ConfigurationAbonnementPlateforme | None) -> Vendeur:
    if config is None:
        return Vendeur()
    return Vendeur(
        denomination=(config.denomination or "").strip(),
        forme_juridique=(config.forme_juridique or "").strip(),
        capital=(config.capital or "").strip(),
        adresse=(config.adresse or "").strip(),
        siren=(config.siren or "").strip(),
        immatriculation=(config.immatriculation or "").strip(),
        numero_tva=(config.numero_tva or "").strip(),
        email=(config.email or "").strip(),
        telephone=(config.telephone or "").strip(),
    )


def _etat_depuis_config(config: ConfigurationAbonnementPlateforme | None) -> EtatCompteStancer:
    enregistree = bool(config is not None and (config.cle_stancer_chiffree or "").strip())
    return EtatCompteStancer(
        enregistree=enregistree,
        mode=config.mode_stancer if enregistree and config is not None else None,
        modifie_le=config.cle_modifiee_le if enregistree and config is not None else None,
        vendeur=_vendeur_depuis_config(config),
        emails_possibles=envoi_emails_possible(),
    )


def _lire_config() -> ConfigurationAbonnementPlateforme | None:
    with get_session_globale() as session:
        config = session.get(ConfigurationAbonnementPlateforme, 1)
        if config is not None:
            session.expunge(config)
        return config


def _verifier_absence_abonnements_incompatibles(
    *,
    nouveau_mode: ModeEnvironnementPaiement,
    nouveau_compte: str,
    ancien_mode: ModeEnvironnementPaiement | None,
    ancien_compte: str | None,
) -> None:
    mode_change = ancien_mode is not None and ancien_mode != nouveau_mode
    compte_change = ancien_compte is not None and ancien_compte != nouveau_compte
    if ancien_mode is not None and not mode_change and not compte_change:
        return

    with get_session_globale() as session:
        hotel_ids = [hid for hid in session.exec(select(Hotel.id)).all() if hid is not None]

    for hid in hotel_ids:
        with contexte_hotel(hid), get_session(hid) as session_hotel:
            abonnement = session_hotel.get(Abonnement, hid)
            if abonnement is not None and abonnement.statut in _STATUTS_ABONNEMENT_EN_COURS:
                if (
                    compte_change
                    or mode_change
                    or abonnement.mode != nouveau_mode
                    or (abonnement.compte_stancer is not None and abonnement.compte_stancer != nouveau_compte)
                ):
                    raise ErreurAdministration(
                        "Des abonnements en cours utilisent la clé actuelle : "
                        "cette clé ne permettrait plus de les débiter."
                    )

            paiements_en_attente = session_hotel.exec(
                select(PaiementAbonnement).where(
                    sa.or_(
                        PaiementAbonnement.statut == StatutPaiementAbonnement.en_cours,
                        sa.and_(
                            PaiementAbonnement.remboursement_demande_le.is_not(None),
                            PaiementAbonnement.rembourse_le.is_(None),
                        ),
                    )
                )
            ).all()
            for paiement in paiements_en_attente:
                if ancien_mode is not None:
                    est_du_compte_actuel = paiement.mode == ancien_mode and (
                        paiement.compte_stancer is None or paiement.compte_stancer == ancien_compte
                    )
                    incompatible = est_du_compte_actuel and (mode_change or compte_change)
                else:
                    incompatible = paiement.mode != nouveau_mode or (
                        paiement.compte_stancer is not None and paiement.compte_stancer != nouveau_compte
                    )
                if incompatible:
                    raise ErreurAdministration(
                        "Des paiements ou remboursements en cours utilisent la clé actuelle : "
                        "attendez qu'ils soient terminés avant de changer de clé."
                    )


def etat_compte_stancer() -> EtatCompteStancer:
    _exiger_super_admin()
    return _etat_depuis_config(_lire_config())


def enregistrer_cle_stancer(cle: str, *, mot_de_passe_super_admin: str) -> EtatCompteStancer:
    _exiger_super_admin(mot_de_passe=mot_de_passe_super_admin)
    cle_propre = (cle or "").strip()
    if not cle_propre:
        raise ErreurAdministration("Saisissez la clé secrète Stancer.")

    try:
        mode_attendu = mode_de_cle(cle_propre)
        with ClientStancer(cle_propre) as client:
            identite = client.ping()
    except ErreurStancer as erreur:
        raise ErreurAdministration(str(erreur)) from erreur

    if identite.mode != mode_attendu:
        raise ErreurAdministration("Le mode renvoyé par Stancer ne correspond pas au préfixe de la clé.")

    ancienne = _lire_config()
    a_ancienne_cle = bool(ancienne is not None and (ancienne.cle_stancer_chiffree or "").strip())
    _verifier_absence_abonnements_incompatibles(
        nouveau_mode=identite.mode,
        nouveau_compte=identite.compte,
        ancien_mode=ancienne.mode_stancer if a_ancienne_cle and ancienne is not None else None,
        ancien_compte=ancienne.compte_stancer if a_ancienne_cle and ancienne is not None else None,
    )

    cle_chiffree = chiffrer_secret(cle_propre)
    maintenant = datetime.now(UTC)
    with get_session_globale() as session:
        config = session.get(ConfigurationAbonnementPlateforme, 1)
        if config is None:
            config = ConfigurationAbonnementPlateforme(
                id=1,
                cle_stancer_chiffree=cle_chiffree,
                mode_stancer=identite.mode,
                compte_stancer=identite.compte,
                cle_modifiee_le=maintenant,
                modifie_le=maintenant,
            )
        else:
            config.cle_stancer_chiffree = cle_chiffree
            config.mode_stancer = identite.mode
            config.compte_stancer = identite.compte
            config.cle_modifiee_le = maintenant
            config.modifie_le = maintenant
        session.add(config)
        session.commit()
        session.refresh(config)
        return _etat_depuis_config(config)


def tester_cle_stancer() -> IdentiteStancer:
    _exiger_super_admin()
    try:
        with ouvrir_client_stancer() as client:
            return client.ping()
    except ErreurStancer as erreur:
        raise ErreurAdministration(str(erreur)) from erreur


def _normaliser_siren(brut: str) -> str:
    propre = re.sub(r"\s+", "", brut)
    if not propre:
        return ""
    if not (propre.isascii() and propre.isdigit() and len(propre) == 9):
        raise ErreurAdministration("Le numéro SIREN doit contenir exactement 9 chiffres.")
    return propre


def enregistrer_vendeur(vendeur: Vendeur, *, mot_de_passe_super_admin: str) -> EtatCompteStancer:
    _exiger_super_admin(mot_de_passe=mot_de_passe_super_admin)

    denomination = (vendeur.denomination or "").strip()
    forme_juridique = (vendeur.forme_juridique or "").strip()
    capital = (vendeur.capital or "").strip()
    adresse = (vendeur.adresse or "").strip()
    siren = _normaliser_siren((vendeur.siren or "").strip())
    immatriculation = (vendeur.immatriculation or "").strip()
    numero_tva = (vendeur.numero_tva or "").strip()
    email_brut = (vendeur.email or "").strip()
    telephone = (vendeur.telephone or "").strip()

    email = ""
    if email_brut:
        try:
            email = valider_format_email(email_brut)
        except ErreurReinitialisation as erreur:
            raise ErreurAdministration("L'adresse e-mail du vendeur est invalide.") from erreur

    if not denomination:
        raise ErreurAdministration("La dénomination du vendeur est obligatoire.")
    if not adresse:
        raise ErreurAdministration("L'adresse du vendeur est obligatoire.")
    if not siren:
        raise ErreurAdministration("Le numéro SIREN du vendeur est obligatoire.")
    if not numero_tva:
        raise ErreurAdministration("Le numéro de TVA du vendeur est obligatoire.")
    if not email:
        raise ErreurAdministration("L'adresse e-mail du vendeur est obligatoire.")

    maintenant = datetime.now(UTC)
    with get_session_globale() as session:
        config = session.get(ConfigurationAbonnementPlateforme, 1)
        if config is None:
            config = ConfigurationAbonnementPlateforme(id=1)
        config.denomination = denomination
        config.forme_juridique = forme_juridique or None
        config.capital = capital or None
        config.adresse = adresse
        config.siren = siren
        config.immatriculation = immatriculation or None
        config.numero_tva = numero_tva
        config.email = email
        config.telephone = telephone or None
        config.modifie_le = maintenant
        session.add(config)
        session.commit()
        session.refresh(config)
        return _etat_depuis_config(config)


def lire_vendeur() -> Vendeur:
    return _vendeur_depuis_config(_lire_config())


def souscription_ouverte() -> bool:
    return _etat_depuis_config(_lire_config()).souscription_ouverte


def mode_courant() -> ModeEnvironnementPaiement | None:
    return _etat_depuis_config(_lire_config()).mode


def compte_courant() -> tuple[ModeEnvironnementPaiement, str] | None:
    config = _lire_config()
    if config is None or not (config.cle_stancer_chiffree or "").strip():
        return None
    compte = (config.compte_stancer or "").strip()
    if config.mode_stancer is None or not compte:
        return None
    return config.mode_stancer, compte


def ouvrir_client_stancer() -> ClientStancer:
    config = _lire_config()
    if config is None or not (config.cle_stancer_chiffree or "").strip():
        raise ErreurAdministration("Aucune clé Stancer n'est enregistrée.")
    try:
        cle = dechiffrer_secret(config.cle_stancer_chiffree)
    except ErreurChiffrement as erreur:
        raise ErreurAdministration("La clé Stancer enregistrée est illisible.") from erreur
    if not cle:
        raise ErreurAdministration("Aucune clé Stancer n'est enregistrée.")
    try:
        return ClientStancer(cle)
    except ErreurStancer as erreur:
        raise ErreurAdministration(str(erreur)) from erreur


def _echapper_markdown(valeur: str) -> str:
    propre = valeur.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    propre = _CARACTERES_MD.sub(r"\\\1", propre)
    if propre.startswith(("-", "+")):
        propre = "\\" + propre
    return propre


def _formater_identite_markdown(vendeur: Vendeur) -> str:
    lignes: list[str] = []
    if vendeur.denomination:
        lignes.append(f"**{_echapper_markdown(vendeur.denomination)}**")
    if vendeur.forme_juridique and vendeur.capital:
        lignes.append(
            f"{_echapper_markdown(vendeur.forme_juridique)} au capital de {_echapper_markdown(vendeur.capital)}"
        )
    elif vendeur.forme_juridique:
        lignes.append(_echapper_markdown(vendeur.forme_juridique))
    elif vendeur.capital:
        lignes.append(f"Capital : {_echapper_markdown(vendeur.capital)}")
    if vendeur.adresse:
        morceaux = [_echapper_markdown(ligne.strip()) for ligne in vendeur.adresse.splitlines() if ligne.strip()]
        if morceaux:
            lignes.append(f"Adresse : {', '.join(morceaux)}")
    if vendeur.siren:
        lignes.append(f"SIREN : {_echapper_markdown(vendeur.siren)}")
    if vendeur.immatriculation:
        lignes.append(f"Immatriculation : {_echapper_markdown(vendeur.immatriculation)}")
    if vendeur.numero_tva:
        lignes.append(f"N° TVA : {_echapper_markdown(vendeur.numero_tva)}")
    if vendeur.email:
        lignes.append(f"E-mail : {_echapper_markdown(vendeur.email)}")
    if vendeur.telephone:
        lignes.append(f"Téléphone : {_echapper_markdown(vendeur.telephone)}")
    return "  \n".join(lignes)


def texte_cgv() -> str:
    contenu = _CHEMIN_CGV.read_text(encoding="utf-8")
    identite = _formater_identite_markdown(lire_vendeur())
    return contenu.replace("{version}", VERSION_CGV).replace("{identite}", identite)
