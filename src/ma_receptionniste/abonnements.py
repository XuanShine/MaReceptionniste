"""Service métier d'abonnement des hôtels à la plateforme (Stancer, facturation, Channel Manager)."""

from __future__ import annotations

import asyncio
import calendar
import hashlib
import logging
import re
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from nicegui import run
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, func, select

from ma_receptionniste import (
    abonnement_pdf,
    abonnements_emails,
    chiffrement,
    compte_stancer,
    comptes_wubook,
)
from ma_receptionniste.abonnement_pdf import (
    FactureAbonnementPdf,
    LigneFactureAbonnement,
    PartieFacture,
    nom_fichier_facture,
)
from ma_receptionniste.administration import ErreurAdministration, _exiger_super_admin
from ma_receptionniste.auth import adhesion_utilisateur, current_user
from ma_receptionniste.cache_redis import verrou_distribue
from ma_receptionniste.compte_stancer import VERSION_CGV, Vendeur
from ma_receptionniste.comptes_wubook import DemandeCompteWubook, exiger_hotel_sans_wubook
from ma_receptionniste.db import get_session, get_session_globale
from ma_receptionniste.envoi_email import ErreurConfigurationEmail, url_publique_application
from ma_receptionniste.erreurs_pg import est_violation_unicite
from ma_receptionniste.facturation import PdfIndisponible
from ma_receptionniste.facturation_pdf import PdfArchive
from ma_receptionniste.models import (
    Abonnement,
    ActivationChannelManager,
    Chambre,
    ConfigurationAbonnementPlateforme,
    Hotel,
    IdentiteFacturation,
    LiaisonWubook,
    ModeEnvironnementPaiement,
    PaiementAbonnement,
    StatutAbonnement,
    StatutPaiementAbonnement,
    TypePaiementAbonnement,
    User,
    UtilisateurHotel,
)
from ma_receptionniste.reinitialisation_mdp import ErreurReinitialisation, valider_format_email
from ma_receptionniste.stancer import (
    CleStancerRefusee,
    ClientStancer,
    DoublonStancer,
    ErreurStancer,
    IntentStancer,
    RefusStancer,
    RemboursementStancer,
    StancerInjoignable,
)
from ma_receptionniste.stockage import ErreurStockage, obtenir_stockage
from ma_receptionniste.tenant import contexte_hotel, exiger_hotel_id
from ma_receptionniste.wired import EtablissementACreer, ProprietaireACreer

_LOGGER = logging.getLogger(__name__)

PRIX_CHAMBRE_HT_CENTIMES = 400
PRIX_INSTALLATION_HT_CENTIMES = 5000
TAUX_TVA_POUR_MILLE = 200
JOURS_RAPPEL_ESSAI = 3
MENSUALITES_POUR_REMBOURSEMENT = 2
FUSEAU = ZoneInfo("Europe/Paris")

DELAI_PREMIERE_PASSE_SECONDES = 60.0
INTERVALLE_BOUCLE_SECONDES = 15 * 60.0

_DELAI_ABANDON_PAGE = timedelta(days=7)
_DELAI_ACTIVATION_INTERROMPUE = timedelta(minutes=15)
_DELAI_ALERTE_PAIEMENT_EN_COURS = timedelta(hours=24)
_LONGUEUR_MAX_MESSAGE = 500

_STATUTS_STANCER_EN_ATTENTE = frozenset(
    {"authorize", "authorized", "capture", "to_capture", "capture_sent", "captured"}
)
_STATUTS_STANCER_ECHEC = frozenset({"refused", "failed", "expired", "canceled"})
_STATUTS_REMBOURSEMENT_ECHEC = frozenset({"failed", "not_honored"})

_MARQUEUR_ALERTE_24H = "[alerte-24h]"
_MARQUEUR_ALERTE_CLE = "[alerte-cle]"
_MARQUEUR_ALERTE_CARTE_ABSENTE = "[alerte-carte]"
_MARQUEUR_ALERTE_REMBOURSEMENT = "[alerte-remboursement]"

_tache_boucle: asyncio.Task[None] | None = None


class ErreurAbonnement(ErreurAdministration):
    """Erreur métier sur l'abonnement d'un hôtel."""


class AccesAbonnementRefuse(ErreurAbonnement):
    def __init__(self) -> None:
        super().__init__("Accès réservé aux administrateurs de l'hôtel.")


@dataclass(frozen=True)
class Coordonnees:
    raison_sociale: str = ""
    siren: str = ""
    numero_tva: str = ""
    adresse_facturation: str = ""
    etablissement_nom: str = ""
    adresse: str = ""
    code_postal: str = ""
    ville: str = ""
    telephone: str = ""
    site: str = ""
    email: str = ""
    prenom: str = ""
    nom: str = ""
    telephone_responsable: str = ""
    email_responsable: str = ""


@dataclass(frozen=True)
class LignePaiement:
    uuid: str
    type_paiement: TypePaiementAbonnement
    libelle: str
    date: date
    montant_ht_centimes: int
    montant_tva_centimes: int
    montant_ttc_centimes: int
    statut: StatutPaiementAbonnement
    url_paiement: str | None
    numero_facture: str | None
    numero_avoir: str | None
    rembourse_le: date | None = None


@dataclass(frozen=True)
class VueAbonnement:
    ouverte: bool
    mode: ModeEnvironnementPaiement | None
    statut: StatutAbonnement | None
    nb_chambres: int
    mensualite_ht_centimes: int
    mensualite_ttc_centimes: int
    essai_debute_le: date | None
    essai_fin_le: date | None
    prochain_debit_le: date | None
    fin_service_le: date | None
    carte_derniers_chiffres: str | None
    carte_expiration: str | None
    activation: ActivationChannelManager | None
    activation_message: str | None
    installation_demandee: bool
    installation_remboursee: bool
    paiements: tuple[LignePaiement, ...]


@dataclass(frozen=True)
class ResumeAbonnement:
    statut: StatutAbonnement
    mode: ModeEnvironnementPaiement
    activation: ActivationChannelManager
    nb_impayes: int
    installation_a_faire: bool


# --- Utilitaires dates, montants, droits et verrou ---


def _utc(moment: datetime) -> datetime:
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)


def _maintenant_utc(maintenant: datetime | None = None) -> datetime:
    return datetime.now(UTC) if maintenant is None else _utc(maintenant)


def _aujourd_hui_paris() -> date:
    return datetime.now(FUSEAU).date()


def _date_paris(moment: datetime) -> date:
    return _utc(moment).astimezone(FUSEAU).date()


def _calculer_tva(ht_centimes: int, taux_pour_mille: int = TAUX_TVA_POUR_MILLE) -> int:
    return (ht_centimes * taux_pour_mille + 500) // 1000


def _calculer_montants(ht_centimes: int, taux_pour_mille: int = TAUX_TVA_POUR_MILLE) -> tuple[int, int, int]:
    tva = _calculer_tva(ht_centimes, taux_pour_mille)
    return ht_centimes, tva, ht_centimes + tva


def _mois_suivant(reference: date, jour_echeance: int) -> date:
    annee = reference.year + (1 if reference.month == 12 else 0)
    mois = 1 if reference.month == 12 else reference.month + 1
    dernier_jour = calendar.monthrange(annee, mois)[1]
    return date(annee, mois, min(jour_echeance, dernier_jour))


def _tronquer(texte: str, limite: int = _LONGUEUR_MAX_MESSAGE) -> str:
    propre = " ".join((texte or "").splitlines()).strip()
    if len(propre) <= limite:
        return propre
    return propre[: limite - 1] + "…"


def _cle_verrou(hotel_id: int) -> str:
    return f"abonnement:{hotel_id}"


def _meme_cle(
    mode: ModeEnvironnementPaiement,
    compte: str | None,
    cle_courante: tuple[ModeEnvironnementPaiement, str],
) -> bool:
    return mode == cle_courante[0] and compte == cle_courante[1]


def _cle_utilisable() -> tuple[ModeEnvironnementPaiement, str] | None:
    cle = compte_stancer.compte_courant()
    if cle is None:
        return None
    if cle[0] == ModeEnvironnementPaiement.production and not chiffrement.est_production():
        return None
    return cle


def _exiger_admin_hotel() -> tuple[User, int]:
    user = current_user()
    if user is None or user.id is None or not user.actif:
        raise AccesAbonnementRefuse()
    hid = exiger_hotel_id()
    adhesion = adhesion_utilisateur(user.id, hid)
    if adhesion is None or not adhesion.actif or not adhesion.est_admin:
        raise AccesAbonnementRefuse()
    return user, hid


def _compter_chambres_vendables(session: Session, hotel_id: int) -> int:
    return int(
        session.exec(
            select(func.count(Chambre.id)).where(
                Chambre.hotel_id == hotel_id,
                Chambre.non_vendable.is_(False),
            )
        ).one()
    )


def _a_paiement_refuse(
    session: Session,
    cle_courante: tuple[ModeEnvironnementPaiement, str],
    *,
    exclure_id: int | None = None,
) -> bool:
    requete = select(PaiementAbonnement.id).where(
        PaiementAbonnement.statut == StatutPaiementAbonnement.refuse,
        PaiementAbonnement.mode == cle_courante[0],
        PaiementAbonnement.compte_stancer == cle_courante[1],
    )
    if exclure_id is not None:
        requete = requete.where(PaiementAbonnement.id != exclure_id)
    return session.exec(requete.limit(1)).first() is not None


def _nom_et_destinataire_hotel(hotel_id: int, coordonnees: dict[str, Any] | None) -> tuple[str, str | None]:
    coords = coordonnees or {}
    email = (coords.get("email_responsable") or coords.get("email") or "").strip()
    nom_hotel = (coords.get("etablissement_nom") or "").strip()
    with get_session_globale() as session:
        hotel = session.get(Hotel, hotel_id)
        if hotel is not None and not nom_hotel:
            nom_hotel = (hotel.nom or "").strip()
        if not email:
            admin = session.exec(
                select(User.email)
                .join(UtilisateurHotel, UtilisateurHotel.user_id == User.id)
                .where(
                    UtilisateurHotel.hotel_id == hotel_id,
                    UtilisateurHotel.est_admin.is_(True),
                    UtilisateurHotel.actif.is_(True),
                    User.actif.is_(True),
                )
                .order_by(UtilisateurHotel.cree_le.asc(), User.id.asc())
            ).first()
            email = (admin or "").strip()
    return nom_hotel or f"Hôtel #{hotel_id}", email or None


# --- Coordonnées ---


def _construire_demande_wubook(coordonnees: Coordonnees, *, fuseau: str | None = None) -> DemandeCompteWubook:
    return DemandeCompteWubook(
        etablissement=EtablissementACreer(
            nom=coordonnees.etablissement_nom,
            adresse=coordonnees.adresse,
            code_postal=coordonnees.code_postal,
            ville=coordonnees.ville,
            pays="FR",
            telephone=coordonnees.telephone,
            site=coordonnees.site,
            email_contact=coordonnees.email,
            email_reservation=coordonnees.email,
            fuseau=fuseau,
        ),
        proprietaire=ProprietaireACreer(
            prenom=coordonnees.prenom,
            nom=coordonnees.nom,
            telephone=coordonnees.telephone_responsable,
            email=coordonnees.email_responsable,
            langue="fr",
            devise="EUR",
        ),
    )


def _coordonnees_depuis_dict(donnees: dict[str, Any]) -> Coordonnees:
    champs = {cle: str(donnees.get(cle) or "") for cle in Coordonnees.__dataclass_fields__}
    return Coordonnees(**champs)


def _valider_coordonnees(coordonnees: Coordonnees, *, fuseau: str | None = None) -> Coordonnees:
    raison_sociale = (coordonnees.raison_sociale or "").strip()
    if not raison_sociale:
        raise ErreurAbonnement("La raison sociale est obligatoire.")
    if len(raison_sociale) < 3:
        raise ErreurAbonnement("La raison sociale doit contenir au moins 3 caractères.")

    siren = re.sub(r"\s+", "", (coordonnees.siren or "").strip())
    if not siren:
        raise ErreurAbonnement("Le numéro SIREN est obligatoire.")
    if not (siren.isascii() and siren.isdigit() and len(siren) == 9):
        raise ErreurAbonnement("Le numéro SIREN doit contenir exactement 9 chiffres.")

    numero_tva = (coordonnees.numero_tva or "").strip()
    adresse_facturation = (coordonnees.adresse_facturation or "").strip()

    code_postal = re.sub(r"\s+", "", (coordonnees.code_postal or "").strip())
    if not code_postal:
        raise ErreurAbonnement("Le code postal est obligatoire.")
    if not (code_postal.isascii() and code_postal.isdigit() and len(code_postal) == 5):
        raise ErreurAbonnement("Le code postal doit contenir exactement 5 chiffres.")

    try:
        email = valider_format_email((coordonnees.email or "").strip())
    except ErreurReinitialisation as erreur:
        raise ErreurAbonnement("L'e-mail de l'établissement est invalide.") from erreur

    try:
        email_responsable = valider_format_email((coordonnees.email_responsable or "").strip())
    except ErreurReinitialisation as erreur:
        raise ErreurAbonnement("L'e-mail du responsable est invalide.") from erreur

    candidate = Coordonnees(
        raison_sociale=raison_sociale,
        siren=siren,
        numero_tva=numero_tva,
        adresse_facturation=adresse_facturation,
        etablissement_nom=(coordonnees.etablissement_nom or "").strip(),
        adresse=(coordonnees.adresse or "").strip(),
        code_postal=code_postal,
        ville=(coordonnees.ville or "").strip(),
        telephone=(coordonnees.telephone or "").strip(),
        site=(coordonnees.site or "").strip(),
        email=email,
        prenom=(coordonnees.prenom or "").strip(),
        nom=(coordonnees.nom or "").strip(),
        telephone_responsable=(coordonnees.telephone_responsable or "").strip(),
        email_responsable=email_responsable,
    )
    demande = _construire_demande_wubook(candidate, fuseau=fuseau)
    try:
        demande_validee = comptes_wubook._valider_demande_compte(demande)
    except ErreurAdministration as erreur:
        # Le formulaire d'abonnement parle du « Responsable ».
        raise ErreurAbonnement(str(erreur).replace("du propriétaire", "du responsable")) from erreur

    return Coordonnees(
        raison_sociale=raison_sociale,
        siren=siren,
        numero_tva=numero_tva,
        adresse_facturation=adresse_facturation,
        etablissement_nom=demande_validee.etablissement.nom,
        adresse=demande_validee.etablissement.adresse,
        code_postal=demande_validee.etablissement.code_postal,
        ville=demande_validee.etablissement.ville,
        telephone=demande_validee.etablissement.telephone,
        site=demande_validee.etablissement.site,
        email=demande_validee.etablissement.email_contact,
        prenom=demande_validee.proprietaire.prenom,
        nom=demande_validee.proprietaire.nom,
        telephone_responsable=demande_validee.proprietaire.telephone,
        email_responsable=demande_validee.proprietaire.email,
    )


def proposer_coordonnees() -> Coordonnees:
    """Préremplit les coordonnées d'abonnement de l'hôtel courant (réservé admin)."""
    _, hotel_id = _exiger_admin_hotel()
    try:
        demande = comptes_wubook._proposer_compte_wubook(hotel_id)
    except ErreurAdministration as erreur:
        raise ErreurAbonnement(str(erreur)) from erreur

    with contexte_hotel(hotel_id), get_session(hotel_id) as session_hotel:
        abonnement = session_hotel.get(Abonnement, hotel_id)
        if abonnement is not None and abonnement.coordonnees:
            # Page de Stancer quittée sans valider : la saisie précédente est reprise.
            return _coordonnees_depuis_dict(abonnement.coordonnees)
        identite = session_hotel.get(IdentiteFacturation, hotel_id)
        denomination = (identite.denomination or "").strip() if identite is not None else ""
        siren = (identite.siren or "").strip() if identite is not None else ""
        numero_tva = (identite.numero_tva or "").strip() if identite is not None else ""
        adresse_facturation = (identite.adresse_facturation or "").strip() if identite is not None else ""

    return Coordonnees(
        raison_sociale=denomination or demande.etablissement.nom,
        siren=siren,
        numero_tva=numero_tva,
        adresse_facturation=adresse_facturation,
        etablissement_nom=demande.etablissement.nom,
        adresse=demande.etablissement.adresse,
        code_postal=demande.etablissement.code_postal,
        ville=demande.etablissement.ville,
        telephone=demande.etablissement.telephone,
        site=demande.etablissement.site,
        email=demande.etablissement.email_contact,
        prenom=demande.proprietaire.prenom,
        nom=demande.proprietaire.nom,
        telephone_responsable=demande.proprietaire.telephone,
        email_responsable=demande.proprietaire.email,
    )


# --- Factures et numérotation ---


def _attribuer_numero(session: Session, mode: ModeEnvironnementPaiement) -> str:
    config = session.exec(
        select(ConfigurationAbonnementPlateforme)
        .where(ConfigurationAbonnementPlateforme.id == 1)
        .with_for_update()
    ).first()
    if config is None:
        config = ConfigurationAbonnementPlateforme(id=1)
        session.add(config)
        session.flush()
    if mode == ModeEnvironnementPaiement.production:
        config.dernier_numero_production += 1
        numero = f"ABO-{config.dernier_numero_production:06d}"
    else:
        config.dernier_numero_test += 1
        numero = f"TEST-{config.dernier_numero_test:06d}"
    session.add(config)
    return numero


def _adresse_facturation_client(coordonnees: dict[str, Any]) -> str:
    adresse_fact = (coordonnees.get("adresse_facturation") or "").strip()
    if adresse_fact:
        return adresse_fact
    adresse = (coordonnees.get("adresse") or "").strip()
    cp = (coordonnees.get("code_postal") or "").strip()
    ville = (coordonnees.get("ville") or "").strip()
    ligne_cp = " ".join(morceau for morceau in (cp, ville) if morceau)
    return "\n".join(ligne for ligne in (adresse, ligne_cp) if ligne)


def _construire_donnees_facture(
    *,
    vendeur: Vendeur,
    coordonnees: dict[str, Any],
    paiement: PaiementAbonnement,
) -> dict[str, Any]:
    if paiement.type_paiement == TypePaiementAbonnement.installation:
        designation = "Installation et migration des données"
        detail = ""
        quantite = 1
        prix_unitaire = PRIX_INSTALLATION_HT_CENTIMES
    else:
        designation = "Abonnement Ma Réceptionniste"
        if paiement.periode_debut is not None and paiement.periode_fin is not None:
            detail = f"du {paiement.periode_debut:%d/%m/%Y} au {paiement.periode_fin:%d/%m/%Y}"
        else:
            detail = ""
        quantite = int(paiement.nb_chambres or 1)
        prix_unitaire = PRIX_CHAMBRE_HT_CENTIMES

    return {
        "vendeur": {
            "denomination": vendeur.denomination,
            "forme_juridique": vendeur.forme_juridique,
            "capital": vendeur.capital,
            "adresse": vendeur.adresse,
            "siren": vendeur.siren,
            "immatriculation": vendeur.immatriculation,
            "numero_tva": vendeur.numero_tva,
            "email": vendeur.email,
            "telephone": vendeur.telephone,
        },
        "client": {
            "denomination": (coordonnees.get("raison_sociale") or coordonnees.get("etablissement_nom") or "").strip(),
            "adresse": _adresse_facturation_client(coordonnees),
            "siren": (coordonnees.get("siren") or "").strip(),
            "numero_tva": (coordonnees.get("numero_tva") or "").strip(),
        },
        "designation": designation,
        "detail": detail,
        "quantite": quantite,
        "prix_unitaire_ht_centimes": prix_unitaire,
    }


def _partie_depuis_dict(donnees: dict[str, Any]) -> PartieFacture:
    return PartieFacture(
        denomination=str(donnees.get("denomination") or ""),
        adresse=str(donnees.get("adresse") or ""),
        siren=str(donnees.get("siren") or ""),
        numero_tva=str(donnees.get("numero_tva") or ""),
        forme_juridique=str(donnees.get("forme_juridique") or ""),
        capital=str(donnees.get("capital") or ""),
        immatriculation=str(donnees.get("immatriculation") or ""),
        email=str(donnees.get("email") or ""),
        telephone=str(donnees.get("telephone") or ""),
    )


def _construire_pdf_modele(paiement: PaiementAbonnement, *, avoir: bool) -> FactureAbonnementPdf:
    donnees = paiement.donnees_facture or {}
    vendeur = _partie_depuis_dict(donnees.get("vendeur") or {})
    client = _partie_depuis_dict(donnees.get("client") or {})
    ligne = LigneFactureAbonnement(
        designation=str(donnees.get("designation") or "Abonnement Ma Réceptionniste"),
        detail=str(donnees.get("detail") or ""),
        quantite=int(donnees.get("quantite") or 1),
        prix_unitaire_ht_centimes=int(donnees.get("prix_unitaire_ht_centimes") or paiement.montant_ht_centimes),
        montant_ht_centimes=paiement.montant_ht_centimes,
    )
    if avoir:
        assert paiement.numero_avoir is not None
        date_emission = _date_paris(paiement.rembourse_le or paiement.cree_le)
        date_origine = _date_paris(paiement.paye_le) if paiement.paye_le is not None else None
        return FactureAbonnementPdf(
            numero=paiement.numero_avoir,
            date_emission=date_emission,
            vendeur=vendeur,
            client=client,
            lignes=(ligne,),
            montant_ht_centimes=paiement.montant_ht_centimes,
            taux_tva_pour_mille=paiement.taux_tva_pour_mille,
            montant_tva_centimes=paiement.montant_tva_centimes,
            montant_ttc_centimes=paiement.montant_ttc_centimes,
            payee_le=None,
            avoir_de=paiement.numero_facture,
            date_facture_origine=date_origine,
            test=paiement.mode == ModeEnvironnementPaiement.test,
        )

    assert paiement.numero_facture is not None
    date_paiement = _date_paris(paiement.paye_le or paiement.cree_le)
    return FactureAbonnementPdf(
        numero=paiement.numero_facture,
        date_emission=date_paiement,
        vendeur=vendeur,
        client=client,
        lignes=(ligne,),
        montant_ht_centimes=paiement.montant_ht_centimes,
        taux_tva_pour_mille=paiement.taux_tva_pour_mille,
        montant_tva_centimes=paiement.montant_tva_centimes,
        montant_ttc_centimes=paiement.montant_ttc_centimes,
        payee_le=date_paiement,
        mode_paiement="Carte bancaire",
        test=paiement.mode == ModeEnvironnementPaiement.test,
    )


def _generer_facture_hotel(hotel_id: int, paiement_uuid: str, *, avoir: bool = False) -> PdfArchive:
    with get_session_globale() as session_g:
        hotel = session_g.get(Hotel, hotel_id)
        if hotel is None:
            raise PdfIndisponible("Hôtel introuvable.")
        hotel_uuid = hotel.uuid

    type_verrou = "avoir" if avoir else "facture"
    with verrou_distribue(f"pdf:abonnement:{hotel_id}:{paiement_uuid}:{type_verrou}"):
        with contexte_hotel(hotel_id), get_session(hotel_id) as session:
            paiement = session.exec(
                select(PaiementAbonnement).where(PaiementAbonnement.uuid == paiement_uuid)
            ).first()
            if paiement is None:
                raise PdfIndisponible("Facture introuvable.")
            if avoir:
                if not paiement.numero_avoir:
                    raise PdfIndisponible("Aucun avoir n'est disponible pour ce paiement.")
                chemin_connu = paiement.pdf_avoir_chemin
                empreinte_connue = paiement.pdf_avoir_empreinte
            else:
                if not paiement.numero_facture:
                    raise PdfIndisponible("Aucune facture n'est disponible pour ce paiement.")
                chemin_connu = paiement.pdf_facture_chemin
                empreinte_connue = paiement.pdf_facture_empreinte
            facture_pdf = _construire_pdf_modele(paiement, avoir=avoir)
            paiement_id = paiement.id
            assert paiement_id is not None

        nom_fichier = nom_fichier_facture(facture_pdf)
        cle = chemin_connu or f"hotels/{hotel_uuid}/abonnement/{nom_fichier}"

        try:
            stockage = obtenir_stockage()
            contenu = stockage.lire(cle)
        except ErreurStockage as erreur:
            raise PdfIndisponible("Impossible d'accéder au stockage des factures.") from erreur

        if contenu is not None:
            empreinte = hashlib.sha256(contenu).hexdigest()
            if empreinte_connue and empreinte != empreinte_connue:
                raise PdfIndisponible("Le PDF archivé a été modifié.")
            if not empreinte_connue:
                _noter_pdf_abonnement(hotel_id, paiement_id, cle, empreinte, avoir=avoir)
            return PdfArchive(nom=nom_fichier, contenu=contenu, cle=cle, empreinte=empreinte)

        if empreinte_connue:
            raise PdfIndisponible(
                f"L'archive {nom_fichier} est absente. Restaurez ce fichier avant de le régénérer."
            )

        data = abonnement_pdf.generer_pdf_facture_abonnement(facture_pdf)
        empreinte = hashlib.sha256(data).hexdigest()
        try:
            stockage.ecrire(cle, data, content_type="application/pdf")
        except ErreurStockage as erreur:
            raise PdfIndisponible("Impossible d'enregistrer le PDF de la facture.") from erreur
        _noter_pdf_abonnement(hotel_id, paiement_id, cle, empreinte, avoir=avoir)
        return PdfArchive(nom=nom_fichier, contenu=data, cle=cle, empreinte=empreinte)


def _noter_pdf_abonnement(
    hotel_id: int,
    paiement_id: int,
    cle: str,
    empreinte: str,
    *,
    avoir: bool,
) -> None:
    with contexte_hotel(hotel_id), get_session(hotel_id) as session:
        paiement = session.get(PaiementAbonnement, paiement_id)
        if paiement is None:
            raise PdfIndisponible("Facture introuvable.")
        if avoir:
            paiement.pdf_avoir_chemin = cle
            paiement.pdf_avoir_empreinte = empreinte
        else:
            paiement.pdf_facture_chemin = cle
            paiement.pdf_facture_empreinte = empreinte
        session.add(paiement)
        session.commit()


def generer_facture(paiement_uuid: str, *, avoir: bool = False) -> PdfArchive:
    """Produit ou relit l'archive PDF d'une facture ou d'un avoir d'abonnement (réservé admin)."""
    _, hotel_id = _exiger_admin_hotel()
    return _generer_facture_hotel(hotel_id, paiement_uuid, avoir=avoir)


def generer_facture_admin(hotel_id: int, paiement_uuid: str, *, avoir: bool = False) -> PdfArchive:
    """Produit ou relit l'archive PDF d'une facture ou d'un avoir pour un hôtel (réservé super-admin)."""
    _exiger_super_admin()
    return _generer_facture_hotel(hotel_id, paiement_uuid, avoir=avoir)


# --- Activation du Channel Manager ---


def _hotel_est_deja_relie(hotel: Hotel) -> bool:
    if hotel.wubook_liaison != LiaisonWubook.aucune:
        return True
    return bool((hotel.wubook_acode or "").strip() or (hotel.wubook_lcode or "").strip())


def _activer_channel_manager_sous_verrou(hotel_id: int, *, maintenant: datetime | None = None) -> None:
    ref_utc = _maintenant_utc(maintenant)
    with get_session_globale() as session_g:
        hotel = session_g.get(Hotel, hotel_id)
        if hotel is None:
            return
        hotel_nom = (hotel.nom or "").strip() or f"Hôtel #{hotel_id}"
        hotel_timezone = (hotel.timezone or "").strip() or None
        deja_relie = _hotel_est_deja_relie(hotel)

    with contexte_hotel(hotel_id), get_session(hotel_id) as session:
        abonnement = session.exec(
            select(Abonnement).where(Abonnement.hotel_id == hotel_id).with_for_update()
        ).first()
        if abonnement is None or abonnement.statut == StatutAbonnement.en_attente_carte:
            return

        if deja_relie:
            if abonnement.activation != ActivationChannelManager.active:
                abonnement.activation = ActivationChannelManager.active
                abonnement.activation_message = None
                abonnement.activation_le = ref_utc
                abonnement.modifie_le = ref_utc
                session.add(abonnement)
                session.commit()
            return

        if abonnement.activation == ActivationChannelManager.active:
            return

        if abonnement.activation == ActivationChannelManager.a_verifier:
            return

        if abonnement.activation == ActivationChannelManager.en_cours:
            debut = _utc(abonnement.activation_le) if abonnement.activation_le is not None else None
            if debut is None or (ref_utc - debut) > _DELAI_ACTIVATION_INTERROMPUE:
                abonnement.activation = ActivationChannelManager.a_verifier
                abonnement.activation_message = (
                    "La création a été interrompue : vérifiez si le compte existe avant de recommencer."
                )
                abonnement.modifie_le = ref_utc
                session.add(abonnement)
                session.commit()
                abonnements_emails.alerter_super_admins(
                    f"Activation Channel Manager interrompue — {hotel_nom}",
                    f"La création du compte Channel Manager pour « {hotel_nom} » (#{hotel_id}) a été interrompue. "
                    "Vérifiez si le compte existe avant de recommencer.",
                )
            return

        # État a_faire uniquement : ne jamais activer un abonnement résilié.
        if abonnement.statut == StatutAbonnement.resilie:
            return

        # Garde-fou mode test / hors production avant tout appel réseau.
        if abonnement.mode == ModeEnvironnementPaiement.test or not chiffrement.est_production():
            abonnement.activation = ActivationChannelManager.a_verifier
            abonnement.activation_message = "Mode test : aucun compte Channel Manager n'est créé automatiquement."
            abonnement.activation_le = ref_utc
            abonnement.modifie_le = ref_utc
            session.add(abonnement)
            session.commit()
            return

        coordonnees_dict = dict(abonnement.coordonnees or {})
        abonnement.activation = ActivationChannelManager.en_cours
        abonnement.activation_le = ref_utc
        abonnement.activation_message = None
        abonnement.modifie_le = ref_utc
        session.add(abonnement)
        session.commit()

    # Un seul essai, jamais de nouvel essai automatique (compte payant).
    try:
        demande = _construire_demande_wubook(_coordonnees_depuis_dict(coordonnees_dict), fuseau=hotel_timezone)
        comptes_wubook.creer_compte_adherent_abonnement(hotel_id, demande)
    except Exception as erreur:
        message = (
            _tronquer(str(erreur))
            if isinstance(erreur, ErreurAdministration)
            else "La création automatique du compte Channel Manager a échoué."
        )
        _LOGGER.warning("Activation Channel Manager échouée (hotel=%s) : %s", hotel_id, message)
        with contexte_hotel(hotel_id), get_session(hotel_id) as session:
            abonnement = session.exec(
                select(Abonnement).where(Abonnement.hotel_id == hotel_id).with_for_update()
            ).first()
            if abonnement is not None:
                abonnement.activation = ActivationChannelManager.a_verifier
                abonnement.activation_message = message
                abonnement.modifie_le = datetime.now(UTC)
                session.add(abonnement)
                session.commit()
        abonnements_emails.alerter_super_admins(
            f"Activation Channel Manager à vérifier — {hotel_nom}",
            f"L'activation automatique du Channel Manager pour « {hotel_nom} » (#{hotel_id}) a échoué :\n{message}",
        )
        return

    with contexte_hotel(hotel_id), get_session(hotel_id) as session:
        abonnement = session.exec(
            select(Abonnement).where(Abonnement.hotel_id == hotel_id).with_for_update()
        ).first()
        if abonnement is not None:
            abonnement.activation = ActivationChannelManager.active
            abonnement.activation_message = None
            abonnement.activation_le = datetime.now(UTC)
            abonnement.modifie_le = datetime.now(UTC)
            session.add(abonnement)
            session.commit()


def activer_channel_manager(hotel_id: int, *, maintenant: datetime | None = None) -> None:
    """Fonction interne (sans contrôle utilisateur) : active le Channel Manager d'un hôtel abonné."""
    with verrou_distribue(_cle_verrou(hotel_id), ttl_secondes=300, attente_max=10):
        _activer_channel_manager_sous_verrou(hotel_id, maintenant=maintenant)


# --- Finalisation et résolution des pages en attente ---


def _lire_info_carte(client: ClientStancer, carte_id: str) -> tuple[str | None, str | None]:
    try:
        carte = client.lire_carte(carte_id)
    except ErreurStancer:
        return None, None
    return carte.derniers_chiffres[:4], f"{carte.mois:02d}/{carte.annee}"


def _finaliser_souscription_sous_verrou(
    hotel_id: int,
    paiement_id: int,
    intent: IntentStancer,
    client: ClientStancer,
    *,
    maintenant: datetime | None = None,
) -> bool:
    ref_utc = _maintenant_utc(maintenant)
    if not intent.carte_id:
        _LOGGER.error("Intent Stancer capturé sans carte_id (hotel=%s, paiement=%s).", hotel_id, paiement_id)
        doit_alerter = False
        with contexte_hotel(hotel_id), get_session(hotel_id) as session:
            paiement = session.exec(
                select(PaiementAbonnement).where(PaiementAbonnement.id == paiement_id).with_for_update()
            ).first()
            if paiement is not None and _MARQUEUR_ALERTE_CARTE_ABSENTE not in (paiement.message or ""):
                paiement.message = _tronquer(f"{_MARQUEUR_ALERTE_CARTE_ABSENTE} Carte absente sur l'intent Stancer.")
                session.add(paiement)
                session.commit()
                doit_alerter = True
        if doit_alerter:
            nom_hotel, _ = _nom_et_destinataire_hotel(hotel_id, None)
            abonnements_emails.alerter_super_admins(
                f"Abonnement sans carte enregistrée — {nom_hotel}",
                f"Le paiement d'abonnement #{paiement_id} pour « {nom_hotel} » (#{hotel_id}) est capturé "
                "mais Stancer n'a renvoyé aucun identifiant de carte. L'essai n'a pas démarré.",
            )
        return False

    derniers_chiffres, expiration = _lire_info_carte(client, intent.carte_id)
    vendeur = compte_stancer.lire_vendeur()
    aujourd_hui = _date_paris(ref_utc)

    est_installation = False
    coordonnees_dict: dict[str, Any] = {}
    with contexte_hotel(hotel_id), get_session(hotel_id) as session:
        paiement = session.exec(
            select(PaiementAbonnement).where(PaiementAbonnement.id == paiement_id).with_for_update()
        ).first()
        if paiement is None or paiement.statut != StatutPaiementAbonnement.prepare:
            return False

        abonnement = session.exec(
            select(Abonnement).where(Abonnement.hotel_id == hotel_id).with_for_update()
        ).first()
        if abonnement is None:
            return False

        coordonnees_dict = dict(abonnement.coordonnees or {})
        paiement.statut = StatutPaiementAbonnement.paye
        paiement.paye_le = ref_utc
        paiement.intent_stancer_id = intent.id
        if paiement.type_paiement == TypePaiementAbonnement.installation and paiement.montant_ttc_centimes > 0:
            est_installation = True
            paiement.numero_facture = _attribuer_numero(session, paiement.mode)
            paiement.donnees_facture = _construire_donnees_facture(
                vendeur=vendeur,
                coordonnees=coordonnees_dict,
                paiement=paiement,
            )

        if abonnement.statut == StatutAbonnement.en_attente_carte:
            fin_essai = _mois_suivant(aujourd_hui, aujourd_hui.day)
            abonnement.carte_stancer_id = intent.carte_id
            abonnement.carte_derniers_chiffres = derniers_chiffres
            abonnement.carte_expiration = expiration
            abonnement.statut = StatutAbonnement.essai
            abonnement.essai_debute_le = aujourd_hui
            abonnement.essai_fin_le = fin_essai
            abonnement.jour_echeance = aujourd_hui.day
            abonnement.prochain_debit_le = fin_essai
            abonnement.modifie_le = ref_utc

        session.add(paiement)
        session.add(abonnement)
        session.commit()

    # Actions post-commit : aucune erreur ne doit annuler l'essai.
    try:
        _activer_channel_manager_sous_verrou(hotel_id, maintenant=ref_utc)
    except Exception:
        _LOGGER.exception("Erreur post-commit lors de l'activation Channel Manager (hotel=%s).", hotel_id)

    if est_installation:
        nom_hotel, email_resp = _nom_et_destinataire_hotel(hotel_id, coordonnees_dict)
        try:
            abonnements_emails.alerter_super_admins(
                f"Installation demandée — {nom_hotel}",
                f"L'établissement « {nom_hotel} » (#{hotel_id}) a souscrit avec l'option "
                f"installation et migration des données.\nContact : {email_resp or 'non renseigné'}.",
            )
        except Exception:
            _LOGGER.warning("Erreur lors de l'alerte installation (hotel=%s).", hotel_id, exc_info=True)

    return True


def _marquer_prepare_annule(hotel_id: int, paiement_id: int) -> None:
    with contexte_hotel(hotel_id), get_session(hotel_id) as session:
        paiement = session.exec(
            select(PaiementAbonnement).where(PaiementAbonnement.id == paiement_id).with_for_update()
        ).first()
        if paiement is not None and paiement.statut == StatutPaiementAbonnement.prepare:
            paiement.statut = StatutPaiementAbonnement.annule
            session.add(paiement)
            session.commit()


def _resoudre_ou_annuler_page_prepare_sous_verrou(
    hotel_id: int,
    paiement_id: int,
    client: ClientStancer,
    cle_courante: tuple[ModeEnvironnementPaiement, str],
    *,
    maintenant: datetime | None = None,
) -> Literal["annule", "finalise"]:
    """Résout une page prepare (carte/installation) : finalise si payée, sinon annule chez Stancer."""
    with contexte_hotel(hotel_id), get_session(hotel_id) as session:
        paiement = session.get(PaiementAbonnement, paiement_id)
        if paiement is None or paiement.statut != StatutPaiementAbonnement.prepare:
            return "annule"
        if not _meme_cle(paiement.mode, paiement.compte_stancer, cle_courante):
            return "annule"
        intent_id = paiement.intent_stancer_id

    if not intent_id:
        _marquer_prepare_annule(hotel_id, paiement_id)
        return "annule"

    try:
        intent = client.lire_intent(intent_id)
    except ErreurStancer as erreur:
        raise ErreurAbonnement("Un paiement est en cours, réessayez dans un instant.") from erreur

    if intent.statut == "captured":
        if _finaliser_souscription_sous_verrou(hotel_id, paiement_id, intent, client, maintenant=maintenant):
            return "finalise"
        raise ErreurAbonnement("Un paiement est en cours, réessayez dans un instant.")

    if intent.statut == "canceled":
        _marquer_prepare_annule(hotel_id, paiement_id)
        return "annule"

    try:
        client.annuler_intent(intent_id)
    except RefusStancer as erreur_refus:
        try:
            intent_relu = client.lire_intent(intent_id)
        except ErreurStancer as erreur_lecture:
            raise ErreurAbonnement("Un paiement est en cours, réessayez dans un instant.") from erreur_lecture
        if intent_relu.statut == "captured":
            if _finaliser_souscription_sous_verrou(hotel_id, paiement_id, intent_relu, client, maintenant=maintenant):
                return "finalise"
            raise ErreurAbonnement("Un paiement est en cours, réessayez dans un instant.") from erreur_refus
        if intent_relu.statut == "canceled":
            _marquer_prepare_annule(hotel_id, paiement_id)
            return "annule"
        raise ErreurAbonnement("Un paiement est en cours, réessayez dans un instant.") from erreur_refus
    except ErreurStancer as erreur:
        raise ErreurAbonnement("Un paiement est en cours, réessayez dans un instant.") from erreur

    _marquer_prepare_annule(hotel_id, paiement_id)
    return "annule"


def _verifier_hotel_eligible_souscription(hotel_id: int) -> str | None:
    with get_session_globale() as session:
        hotel = session.get(Hotel, hotel_id)
        if hotel is None:
            raise ErreurAbonnement("Cet hôtel est introuvable.")
        if not hotel.actif:
            raise ErreurAbonnement("Cet hôtel est désactivé.")
        if hotel.est_template:
            raise ErreurAbonnement("Un hôtel modèle ne peut pas souscrire d'abonnement.")
        if hotel.wubook_liaison == LiaisonWubook.cle_api:
            raise ErreurAbonnement(
                "Cet hôtel est déjà relié au Channel Manager par une clé API : il ne peut pas souscrire d'abonnement."
            )
        if hotel.wubook_liaison == LiaisonWubook.compte_adherent:
            raise ErreurAbonnement("Cet hôtel a déjà un compte adhérent Channel Manager.")
        try:
            exiger_hotel_sans_wubook(session, hotel)
        except ErreurAdministration as erreur:
            raise ErreurAbonnement(str(erreur)) from erreur
        return (hotel.timezone or "").strip() or None


# --- Souscription ---


def souscrire(coordonnees: Coordonnees, *, installation: bool, cgv_acceptees: bool) -> str:
    """Lance une souscription d'abonnement pour l'hôtel courant et retourne l'URL de paiement Stancer."""
    user, hotel_id = _exiger_admin_hotel()
    if not cgv_acceptees:
        raise ErreurAbonnement("Acceptez les conditions générales de vente.")
    if not compte_stancer.souscription_ouverte():
        raise ErreurAbonnement("La souscription n'est pas ouverte pour le moment.")
    cle_courante = compte_stancer.compte_courant()
    if cle_courante is None:
        raise ErreurAbonnement("La souscription n'est pas ouverte pour le moment.")
    if cle_courante[0] == ModeEnvironnementPaiement.production and not chiffrement.est_production():
        raise ErreurAbonnement("Une clé Stancer réelle n'est utilisable qu'en production.")

    fuseau = _verifier_hotel_eligible_souscription(hotel_id)
    coords_propres = _valider_coordonnees(coordonnees, fuseau=fuseau)
    coords_dict = asdict(coords_propres)

    try:
        url_retour = f"{url_publique_application()}/abonnement"
    except ErreurConfigurationEmail as erreur:
        raise ErreurAbonnement("L'adresse publique de l'application n'est pas configurée.") from erreur

    try:
        verrou = verrou_distribue(_cle_verrou(hotel_id), ttl_secondes=300, attente_max=10)
        with verrou:
            if not compte_stancer.souscription_ouverte():
                raise ErreurAbonnement("La souscription n'est pas ouverte pour le moment.")
            cle_courante = compte_stancer.compte_courant()
            if cle_courante is None:
                raise ErreurAbonnement("La souscription n'est pas ouverte pour le moment.")
            mode_actuel, compte_actuel = cle_courante
            _verifier_hotel_eligible_souscription(hotel_id)

            try:
                client = compte_stancer.ouvrir_client_stancer()
            except ErreurAdministration as erreur:
                raise ErreurAbonnement(str(erreur)) from erreur

            with client:
                maintenant = datetime.now(UTC)
                paiements_a_verifier: list[int] = []
                doit_reinitialiser = False

                with contexte_hotel(hotel_id), get_session(hotel_id) as session:
                    abonnement = session.get(Abonnement, hotel_id)
                    if abonnement is not None:
                        if _meme_cle(abonnement.mode, abonnement.compte_stancer, cle_courante):
                            if abonnement.statut != StatutAbonnement.en_attente_carte:
                                raise ErreurAbonnement("Cet hôtel a déjà un abonnement.")
                            paiements_a_verifier = [
                                pid
                                for pid in session.exec(
                                    select(PaiementAbonnement.id).where(
                                        PaiementAbonnement.statut == StatutPaiementAbonnement.prepare,
                                        PaiementAbonnement.type_paiement.in_(
                                            (TypePaiementAbonnement.carte, TypePaiementAbonnement.installation)
                                        ),
                                        PaiementAbonnement.mode == mode_actuel,
                                        PaiementAbonnement.compte_stancer == compte_actuel,
                                    )
                                ).all()
                                if pid is not None
                            ]
                        else:
                            doit_reinitialiser = True

                for pid in paiements_a_verifier:
                    issue = _resoudre_ou_annuler_page_prepare_sous_verrou(hotel_id, pid, client, cle_courante)
                    if issue == "finalise":
                        raise ErreurAbonnement("Votre carte est déjà enregistrée.")

                with contexte_hotel(hotel_id), get_session(hotel_id) as session:
                    abonnement = session.exec(
                        select(Abonnement).where(Abonnement.hotel_id == hotel_id).with_for_update()
                    ).first()
                    if abonnement is None:
                        abonnement = Abonnement(
                            hotel_id=hotel_id,
                            statut=StatutAbonnement.en_attente_carte,
                            mode=mode_actuel,
                            compte_stancer=compte_actuel,
                            coordonnees=coords_dict,
                            cgv_version=VERSION_CGV,
                            cgv_acceptees_le=maintenant,
                            cgv_acceptees_par_user_id=user.id,
                            activation=ActivationChannelManager.a_faire,
                            cree_le=maintenant,
                            modifie_le=maintenant,
                        )
                    elif doit_reinitialiser or not _meme_cle(abonnement.mode, abonnement.compte_stancer, cle_courante):
                        abonnement.statut = StatutAbonnement.en_attente_carte
                        abonnement.mode = mode_actuel
                        abonnement.compte_stancer = compte_actuel
                        abonnement.client_stancer_id = None
                        abonnement.carte_stancer_id = None
                        abonnement.carte_derniers_chiffres = None
                        abonnement.carte_expiration = None
                        abonnement.coordonnees = coords_dict
                        abonnement.cgv_version = VERSION_CGV
                        abonnement.cgv_acceptees_le = maintenant
                        abonnement.cgv_acceptees_par_user_id = user.id
                        abonnement.essai_debute_le = None
                        abonnement.essai_fin_le = None
                        abonnement.jour_echeance = None
                        abonnement.prochain_debit_le = None
                        abonnement.rappel_essai_envoye_le = None
                        abonnement.resilie_le = None
                        abonnement.fin_service_le = None
                        abonnement.activation = ActivationChannelManager.a_faire
                        abonnement.activation_message = None
                        abonnement.activation_le = None
                        abonnement.modifie_le = maintenant
                    else:
                        if abonnement.statut != StatutAbonnement.en_attente_carte:
                            raise ErreurAbonnement("Cet hôtel a déjà un abonnement.")
                        abonnement.coordonnees = coords_dict
                        abonnement.cgv_version = VERSION_CGV
                        abonnement.cgv_acceptees_le = maintenant
                        abonnement.cgv_acceptees_par_user_id = user.id
                        abonnement.modifie_le = maintenant
                    session.add(abonnement)
                    session.commit()
                    client_stancer_id = abonnement.client_stancer_id

                if not client_stancer_id:
                    nom_client = coords_propres.raison_sociale[:64]
                    try:
                        client_stancer_id = client.creer_client(nom_client, coords_propres.email_responsable)
                    except ErreurStancer as erreur:
                        raise ErreurAbonnement(
                            "Impossible de contacter le prestataire de paiement. Réessayez dans un instant."
                        ) from erreur
                    with contexte_hotel(hotel_id), get_session(hotel_id) as session:
                        abonnement = session.exec(
                            select(Abonnement).where(Abonnement.hotel_id == hotel_id).with_for_update()
                        ).first()
                        if abonnement is None:
                            raise ErreurAbonnement("Abonnement introuvable.")
                        abonnement.client_stancer_id = client_stancer_id
                        abonnement.modifie_le = datetime.now(UTC)
                        session.add(abonnement)
                        session.commit()

                if installation:
                    type_paiement = TypePaiementAbonnement.installation
                    ht, tva, ttc = _calculer_montants(PRIX_INSTALLATION_HT_CENTIMES, TAUX_TVA_POUR_MILLE)
                    description = "Installation et migration des données"
                else:
                    type_paiement = TypePaiementAbonnement.carte
                    ht, tva, ttc = 0, 0, 0
                    description = "Abonnement Ma Réceptionniste : carte"

                with contexte_hotel(hotel_id), get_session(hotel_id) as session:
                    paiement = PaiementAbonnement(
                        hotel_id=hotel_id,
                        type_paiement=type_paiement,
                        statut=StatutPaiementAbonnement.prepare,
                        mode=mode_actuel,
                        compte_stancer=compte_actuel,
                        montant_ht_centimes=ht,
                        taux_tva_pour_mille=TAUX_TVA_POUR_MILLE,
                        montant_tva_centimes=tva,
                        montant_ttc_centimes=ttc,
                    )
                    session.add(paiement)
                    session.commit()
                    session.refresh(paiement)
                    paiement_id = paiement.id
                    paiement_uuid = paiement.uuid
                    assert paiement_id is not None

                try:
                    intent = client.creer_page_paiement(
                        montant_centimes=ttc,
                        client_id=client_stancer_id,
                        unique_id=paiement_uuid,
                        description=description,
                        url_retour=url_retour,
                    )
                except ErreurStancer as erreur:
                    raise ErreurAbonnement(
                        "Impossible de créer la page de paiement. Réessayez dans un instant."
                    ) from erreur

                with contexte_hotel(hotel_id), get_session(hotel_id) as session:
                    paiement_db = session.get(PaiementAbonnement, paiement_id)
                    if paiement_db is not None:
                        paiement_db.intent_stancer_id = intent.id
                        paiement_db.url_paiement = intent.url
                        session.add(paiement_db)
                        session.commit()

                if not intent.url:
                    raise ErreurAbonnement("Le prestataire de paiement n'a pas renvoyé de lien de paiement.")
                return intent.url
    except TimeoutError as erreur:
        raise ErreurAbonnement("Une opération est déjà en cours.") from erreur


def _verifier_souscription_sous_verrou(
    hotel_id: int,
    cle_courante: tuple[ModeEnvironnementPaiement, str],
    *,
    maintenant: datetime | None = None,
) -> bool:
    ref_utc = _maintenant_utc(maintenant)
    mode_actuel, compte_actuel = cle_courante
    with contexte_hotel(hotel_id), get_session(hotel_id) as session:
        lignes = session.exec(
            select(PaiementAbonnement).where(
                PaiementAbonnement.statut == StatutPaiementAbonnement.prepare,
                PaiementAbonnement.type_paiement.in_(
                    (TypePaiementAbonnement.carte, TypePaiementAbonnement.installation)
                ),
                PaiementAbonnement.intent_stancer_id.is_not(None),
                PaiementAbonnement.mode == mode_actuel,
                PaiementAbonnement.compte_stancer == compte_actuel,
            )
        ).all()
        a_verifier = [
            (p.id, p.intent_stancer_id, p.cree_le) for p in lignes if p.id is not None and p.intent_stancer_id
        ]

    if not a_verifier:
        return False

    finalise = False
    with compte_stancer.ouvrir_client_stancer() as client:
        for paiement_id, intent_id, cree_le in a_verifier:
            expiree = (ref_utc - _utc(cree_le)) > _DELAI_ABANDON_PAGE
            if expiree:
                try:
                    issue = _resoudre_ou_annuler_page_prepare_sous_verrou(
                        hotel_id, paiement_id, client, cle_courante, maintenant=ref_utc
                    )
                    if issue == "finalise":
                        finalise = True
                except ErreurAbonnement:
                    _LOGGER.warning(
                        "Impossible d'annuler une page d'abonnement expirée (hotel=%s, paiement=%s).",
                        hotel_id,
                        paiement_id,
                    )
                continue

            intent = client.lire_intent(intent_id)
            if intent.statut == "captured":
                if _finaliser_souscription_sous_verrou(hotel_id, paiement_id, intent, client, maintenant=ref_utc):
                    finalise = True
            elif intent.statut == "canceled":
                _marquer_prepare_annule(hotel_id, paiement_id)
    return finalise


def verifier_souscription(hotel_id: int, *, maintenant: datetime | None = None) -> bool:
    """Fonction interne (sans contrôle utilisateur) : vérifie les pages carte/installation en attente."""
    cle_courante = _cle_utilisable()
    if cle_courante is None:
        return False
    with verrou_distribue(_cle_verrou(hotel_id), ttl_secondes=300, attente_max=10):
        return _verifier_souscription_sous_verrou(hotel_id, cle_courante, maintenant=maintenant)


# --- Débits mensuels et impayés ---


def _noter_alerte_paiement_une_fois(
    hotel_id: int,
    paiement_id: int,
    *,
    marqueur: str,
    note: str,
    sujet: str,
    texte: str,
) -> None:
    doit_alerter = False
    with contexte_hotel(hotel_id), get_session(hotel_id) as session:
        paiement = session.exec(
            select(PaiementAbonnement).where(PaiementAbonnement.id == paiement_id).with_for_update()
        ).first()
        if paiement is not None and marqueur not in (paiement.message or ""):
            existant = (paiement.message or "").strip()
            paiement.message = _tronquer(f"{existant} {marqueur} {note}".strip())
            session.add(paiement)
            session.commit()
            doit_alerter = True
    if doit_alerter:
        abonnements_emails.alerter_super_admins(sujet, texte)


def _transitionner_paiement_paye(
    hotel_id: int,
    paiement_id: int,
    intent_id: str,
    cle_courante: tuple[ModeEnvironnementPaiement, str],
    *,
    statuts_autorises: tuple[StatutPaiementAbonnement, ...],
    ref_utc: datetime,
    nouvelle_carte: tuple[str, str | None, str | None] | None = None,
) -> bool:
    vendeur = compte_stancer.lire_vendeur()
    with contexte_hotel(hotel_id), get_session(hotel_id) as session:
        paiement = session.exec(
            select(PaiementAbonnement).where(PaiementAbonnement.id == paiement_id).with_for_update()
        ).first()
        if paiement is None or paiement.statut not in statuts_autorises:
            return False

        abonnement = session.exec(
            select(Abonnement).where(Abonnement.hotel_id == hotel_id).with_for_update()
        ).first()
        coordonnees_dict = dict(abonnement.coordonnees or {}) if abonnement is not None else {}

        paiement.statut = StatutPaiementAbonnement.paye
        paiement.paye_le = ref_utc
        paiement.intent_stancer_id = intent_id
        if paiement.montant_ttc_centimes > 0 and not paiement.numero_facture:
            paiement.numero_facture = _attribuer_numero(session, paiement.mode)
            paiement.donnees_facture = _construire_donnees_facture(
                vendeur=vendeur,
                coordonnees=coordonnees_dict,
                paiement=paiement,
            )

        if abonnement is not None and _meme_cle(abonnement.mode, abonnement.compte_stancer, cle_courante):
            if nouvelle_carte is not None:
                carte_id, derniers_chiffres, expiration = nouvelle_carte
                abonnement.carte_stancer_id = carte_id
                abonnement.carte_derniers_chiffres = derniers_chiffres
                abonnement.carte_expiration = expiration
            if abonnement.statut != StatutAbonnement.resilie:
                if not _a_paiement_refuse(session, cle_courante, exclure_id=paiement.id):
                    abonnement.statut = StatutAbonnement.actif
            abonnement.modifie_le = ref_utc
            session.add(abonnement)

        session.add(paiement)
        session.commit()
        return True


def _transitionner_paiement_refuse(
    hotel_id: int,
    paiement_id: int,
    cle_courante: tuple[ModeEnvironnementPaiement, str],
    *,
    ref_utc: datetime,
    intent_id: str | None = None,
    url_paiement: str | None = None,
    code_reponse: str | None = None,
    message: str | None = None,
) -> bool:
    coordonnees_dict: dict[str, Any] = {}
    montant_ttc = 0
    url_finale: str | None = None

    with contexte_hotel(hotel_id), get_session(hotel_id) as session:
        paiement = session.exec(
            select(PaiementAbonnement).where(PaiementAbonnement.id == paiement_id).with_for_update()
        ).first()
        if paiement is None or paiement.statut != StatutPaiementAbonnement.en_cours:
            return False

        abonnement = session.exec(
            select(Abonnement).where(Abonnement.hotel_id == hotel_id).with_for_update()
        ).first()
        if abonnement is not None:
            coordonnees_dict = dict(abonnement.coordonnees or {})

        paiement.statut = StatutPaiementAbonnement.refuse
        if intent_id:
            paiement.intent_stancer_id = intent_id
        if url_paiement:
            paiement.url_paiement = url_paiement
        if code_reponse:
            paiement.code_reponse = code_reponse
        if message:
            paiement.message = _tronquer(message)

        montant_ttc = paiement.montant_ttc_centimes
        url_finale = paiement.url_paiement

        if (
            abonnement is not None
            and _meme_cle(abonnement.mode, abonnement.compte_stancer, cle_courante)
            and abonnement.statut != StatutAbonnement.resilie
        ):
            abonnement.statut = StatutAbonnement.impaye
            abonnement.modifie_le = ref_utc
            session.add(abonnement)

        session.add(paiement)
        session.commit()

    # E-mail hôtel + alerte super-admin UNE seule fois (garanti par la transition en_cours -> refuse).
    nom_hotel, destinataire = _nom_et_destinataire_hotel(hotel_id, coordonnees_dict)
    if destinataire:
        abonnements_emails.paiement_refuse(destinataire, nom_hotel, montant_ttc, url_finale)
    detail_code = f" (code réponse : {code_reponse})" if code_reponse else ""
    abonnements_emails.alerter_super_admins(
        f"Paiement d'abonnement refusé — {nom_hotel}",
        f"Le prélèvement d'abonnement #{paiement_id} pour « {nom_hotel} » (#{hotel_id}) a été refusé{detail_code}. "
        "Aucune coupure automatique n'a été appliquée.",
    )
    return True


def _verifier_alerte_24h(hotel_id: int, paiement_id: int, cree_le: datetime, ref_utc: datetime) -> None:
    if (ref_utc - _utc(cree_le)) <= _DELAI_ALERTE_PAIEMENT_EN_COURS:
        return
    nom_hotel, _ = _nom_et_destinataire_hotel(hotel_id, None)
    _noter_alerte_paiement_une_fois(
        hotel_id,
        paiement_id,
        marqueur=_MARQUEUR_ALERTE_24H,
        note="Paiement en cours depuis plus de 24 h.",
        sujet=f"Paiement d'abonnement en cours depuis plus de 24 h — {nom_hotel}",
        texte=(
            f"Le paiement d'abonnement #{paiement_id} pour « {nom_hotel} » (#{hotel_id}) "
            "reste en cours depuis plus de 24 heures. Vérifiez son état sur Stancer."
        ),
    )


def _regler_paiement_sous_verrou(
    hotel_id: int,
    paiement_id: int,
    cle_courante: tuple[ModeEnvironnementPaiement, str],
    *,
    maintenant: datetime | None = None,
) -> None:
    ref_utc = _maintenant_utc(maintenant)
    with contexte_hotel(hotel_id), get_session(hotel_id) as session:
        paiement = session.get(PaiementAbonnement, paiement_id)
        if paiement is None or paiement.statut != StatutPaiementAbonnement.en_cours:
            return
        if not _meme_cle(paiement.mode, paiement.compte_stancer, cle_courante):
            return
        abonnement = session.get(Abonnement, hotel_id)
        if abonnement is None:
            return
        paiement_uuid = paiement.uuid
        montant_ttc = paiement.montant_ttc_centimes
        intent_id = paiement.intent_stancer_id
        cree_le = paiement.cree_le
        periode_debut = paiement.periode_debut
        periode_fin = paiement.periode_fin
        client_stancer_id = abonnement.client_stancer_id
        carte_stancer_id = abonnement.carte_stancer_id

    if periode_debut is not None and periode_fin is not None:
        description = f"Abonnement Ma Réceptionniste ({periode_debut:%d/%m/%Y} - {periode_fin:%d/%m/%Y})"
    else:
        description = "Abonnement Ma Réceptionniste"

    # En cas de refus, le client paie sur la page Stancer : elle doit le ramener à l'application.
    try:
        url_retour_debit: str | None = f"{url_publique_application()}/abonnement"
    except ErreurConfigurationEmail:
        url_retour_debit = None

    with compte_stancer.ouvrir_client_stancer() as client:
        intent: IntentStancer | None = None

        if not intent_id:
            if not client_stancer_id or not carte_stancer_id:
                _verifier_alerte_24h(hotel_id, paiement_id, cree_le, ref_utc)
                return
            try:
                intent = client.debiter_carte(
                    montant_centimes=montant_ttc,
                    client_id=client_stancer_id,
                    carte_id=carte_stancer_id,
                    unique_id=paiement_uuid,
                    description=description,
                    url_retour=url_retour_debit,
                )
            except DoublonStancer as doublon:
                intent_id = doublon.intent_id
                with contexte_hotel(hotel_id), get_session(hotel_id) as session:
                    p = session.get(PaiementAbonnement, paiement_id)
                    if p is not None and not p.intent_stancer_id:
                        p.intent_stancer_id = intent_id
                        session.add(p)
                        session.commit()
                try:
                    intent = client.lire_intent(intent_id)
                except CleStancerRefusee:
                    nom_hotel, _ = _nom_et_destinataire_hotel(hotel_id, None)
                    _noter_alerte_paiement_une_fois(
                        hotel_id,
                        paiement_id,
                        marqueur=_MARQUEUR_ALERTE_CLE,
                        note="Clé Stancer refusée.",
                        sujet=f"Clé Stancer refusée — {nom_hotel}",
                        texte=f"La clé Stancer a été refusée lors de la vérification du paiement #{paiement_id}.",
                    )
                    return
                except ErreurStancer:
                    _verifier_alerte_24h(hotel_id, paiement_id, cree_le, ref_utc)
                    return
            except StancerInjoignable:
                _verifier_alerte_24h(hotel_id, paiement_id, cree_le, ref_utc)
                return
            except CleStancerRefusee:
                nom_hotel, _ = _nom_et_destinataire_hotel(hotel_id, None)
                _noter_alerte_paiement_une_fois(
                    hotel_id,
                    paiement_id,
                    marqueur=_MARQUEUR_ALERTE_CLE,
                    note="Clé Stancer refusée.",
                    sujet=f"Clé Stancer refusée — {nom_hotel}",
                    texte=f"La clé Stancer a été refusée lors du prélèvement #{paiement_id} pour « {nom_hotel} ».",
                )
                return
            except RefusStancer as erreur_refus:
                try:
                    url_retour = f"{url_publique_application()}/abonnement"
                    intent_page = client.creer_page_paiement(
                        montant_centimes=montant_ttc,
                        client_id=client_stancer_id,
                        unique_id=paiement_uuid,
                        description=description,
                        url_retour=url_retour,
                    )
                except DoublonStancer as doublon:
                    with contexte_hotel(hotel_id), get_session(hotel_id) as session:
                        p = session.get(PaiementAbonnement, paiement_id)
                        if p is not None and not p.intent_stancer_id:
                            p.intent_stancer_id = doublon.intent_id
                            session.add(p)
                            session.commit()
                    try:
                        intent_page = client.lire_intent(doublon.intent_id)
                    except CleStancerRefusee:
                        nom_hotel, _ = _nom_et_destinataire_hotel(hotel_id, None)
                        _noter_alerte_paiement_une_fois(
                            hotel_id,
                            paiement_id,
                            marqueur=_MARQUEUR_ALERTE_CLE,
                            note="Clé Stancer refusée.",
                            sujet=f"Clé Stancer refusée — {nom_hotel}",
                            texte=f"La clé Stancer a été refusée lors de la vérification du paiement #{paiement_id}.",
                        )
                        return
                    except ErreurStancer:
                        _verifier_alerte_24h(hotel_id, paiement_id, cree_le, ref_utc)
                        return
                    if intent_page.statut == "captured":
                        _transitionner_paiement_paye(
                            hotel_id,
                            paiement_id,
                            intent_page.id,
                            cle_courante,
                            statuts_autorises=(StatutPaiementAbonnement.en_cours,),
                            ref_utc=ref_utc,
                        )
                        return
                except CleStancerRefusee:
                    nom_hotel, _ = _nom_et_destinataire_hotel(hotel_id, None)
                    _noter_alerte_paiement_une_fois(
                        hotel_id,
                        paiement_id,
                        marqueur=_MARQUEUR_ALERTE_CLE,
                        note="Clé Stancer refusée.",
                        sujet=f"Clé Stancer refusée — {nom_hotel}",
                        texte=f"La clé Stancer a été refusée lors de la création de page pour #{paiement_id}.",
                    )
                    return
                except (ErreurStancer, ErreurConfigurationEmail):
                    _LOGGER.warning(
                        "Impossible de créer la page de régularisation après refus (hotel=%s, paiement=%s).",
                        hotel_id,
                        paiement_id,
                    )
                    _verifier_alerte_24h(hotel_id, paiement_id, cree_le, ref_utc)
                    return

                _transitionner_paiement_refuse(
                    hotel_id,
                    paiement_id,
                    cle_courante,
                    ref_utc=ref_utc,
                    intent_id=intent_page.id,
                    url_paiement=intent_page.url,
                    message=str(erreur_refus),
                )
                return

            # Enregistre l'intent immédiatement après création ou résolution du doublon.
            with contexte_hotel(hotel_id), get_session(hotel_id) as session:
                p = session.get(PaiementAbonnement, paiement_id)
                if p is not None:
                    p.intent_stancer_id = intent.id
                    if intent.url:
                        p.url_paiement = intent.url
                    session.add(p)
                    session.commit()
        else:
            try:
                intent = client.lire_intent(intent_id)
            except CleStancerRefusee:
                nom_hotel, _ = _nom_et_destinataire_hotel(hotel_id, None)
                _noter_alerte_paiement_une_fois(
                    hotel_id,
                    paiement_id,
                    marqueur=_MARQUEUR_ALERTE_CLE,
                    note="Clé Stancer refusée.",
                    sujet=f"Clé Stancer refusée — {nom_hotel}",
                    texte=f"La clé Stancer a été refusée lors de la vérification du paiement #{paiement_id}.",
                )
                return
            except ErreurStancer:
                _verifier_alerte_24h(hotel_id, paiement_id, cree_le, ref_utc)
                return

            if intent.url:
                with contexte_hotel(hotel_id), get_session(hotel_id) as session:
                    p = session.get(PaiementAbonnement, paiement_id)
                    if p is not None and p.url_paiement != intent.url:
                        p.url_paiement = intent.url
                        session.add(p)
                        session.commit()

        assert intent is not None
        if intent.statut == "captured":
            _transitionner_paiement_paye(
                hotel_id,
                paiement_id,
                intent.id,
                cle_courante,
                statuts_autorises=(StatutPaiementAbonnement.en_cours,),
                ref_utc=ref_utc,
            )
            return

        if intent.statut in ("canceled", "unpaid"):
            _transitionner_paiement_refuse(
                hotel_id,
                paiement_id,
                cle_courante,
                ref_utc=ref_utc,
                intent_id=intent.id,
                url_paiement=intent.url,
            )
            return

        try:
            paiements_stancer = client.lire_paiements(intent.id)
        except CleStancerRefusee:
            nom_hotel, _ = _nom_et_destinataire_hotel(hotel_id, None)
            _noter_alerte_paiement_une_fois(
                hotel_id,
                paiement_id,
                marqueur=_MARQUEUR_ALERTE_CLE,
                note="Clé Stancer refusée.",
                sujet=f"Clé Stancer refusée — {nom_hotel}",
                texte=f"La clé Stancer a été refusée lors de la lecture des paiements de #{paiement_id}.",
            )
            return
        except ErreurStancer:
            _verifier_alerte_24h(hotel_id, paiement_id, cree_le, ref_utc)
            return

        a_en_attente = any(p.statut in _STATUTS_STANCER_EN_ATTENTE for p in paiements_stancer)
        echecs = [p for p in paiements_stancer if p.statut in _STATUTS_STANCER_ECHEC]
        if echecs and not a_en_attente:
            code_reponse = next(
                (p.code_reponse for p in sorted(echecs, key=lambda item: item.id) if p.code_reponse),
                None,
            )
            _transitionner_paiement_refuse(
                hotel_id,
                paiement_id,
                cle_courante,
                ref_utc=ref_utc,
                intent_id=intent.id,
                url_paiement=intent.url,
                code_reponse=code_reponse,
            )
            return

        _verifier_alerte_24h(hotel_id, paiement_id, cree_le, ref_utc)


def regler_paiement(hotel_id: int, paiement_id: int, *, maintenant: datetime | None = None) -> None:
    """Fonction interne (sans contrôle utilisateur) : règle ou vérifie un paiement mensualité en_cours."""
    cle_courante = _cle_utilisable()
    if cle_courante is None:
        return
    with verrou_distribue(_cle_verrou(hotel_id), ttl_secondes=300, attente_max=10):
        _regler_paiement_sous_verrou(hotel_id, paiement_id, cle_courante, maintenant=maintenant)


def _traiter_echeance_sous_verrou(
    hotel_id: int,
    cle_courante: tuple[ModeEnvironnementPaiement, str],
    *,
    aujourd_hui: date | None = None,
    maintenant: datetime | None = None,
) -> int | None:
    with get_session_globale() as session_g:
        hotel = session_g.get(Hotel, hotel_id)
        if hotel is None or not hotel.actif or hotel.est_template:
            return None

    jour_ref = _aujourd_hui_paris() if aujourd_hui is None else aujourd_hui
    ref_utc = _maintenant_utc(maintenant)
    mode_actuel, compte_actuel = cle_courante
    paiement_cree_id: int | None = None

    with contexte_hotel(hotel_id), get_session(hotel_id) as session:
        abonnement = session.exec(
            select(Abonnement).where(Abonnement.hotel_id == hotel_id).with_for_update()
        ).first()
        if abonnement is None:
            return None
        if not _meme_cle(abonnement.mode, abonnement.compte_stancer, cle_courante):
            return None
        if abonnement.statut not in (StatutAbonnement.essai, StatutAbonnement.actif, StatutAbonnement.impaye):
            return None
        if abonnement.prochain_debit_le is None or abonnement.prochain_debit_le > jour_ref:
            return None
        if not abonnement.carte_stancer_id:
            return None

        jour_ancre = abonnement.jour_echeance or abonnement.prochain_debit_le.day
        periode_debut = abonnement.prochain_debit_le
        echeance_suivante = _mois_suivant(periode_debut, jour_ancre)
        while echeance_suivante <= jour_ref:
            periode_debut = echeance_suivante
            echeance_suivante = _mois_suivant(periode_debut, jour_ancre)
        periode_fin = echeance_suivante - timedelta(days=1)

        nb_chambres = _compter_chambres_vendables(session, hotel_id)
        if nb_chambres == 0:
            abonnement.prochain_debit_le = echeance_suivante
            if not _a_paiement_refuse(session, cle_courante):
                abonnement.statut = StatutAbonnement.actif
            abonnement.modifie_le = ref_utc
            session.add(abonnement)
            session.commit()
            return None

        deja_cree = session.exec(
            select(PaiementAbonnement.id).where(
                PaiementAbonnement.type_paiement == TypePaiementAbonnement.mensualite,
                PaiementAbonnement.periode_debut == periode_debut,
            )
        ).first()
        if deja_cree is not None:
            abonnement.prochain_debit_le = echeance_suivante
            abonnement.modifie_le = ref_utc
            session.add(abonnement)
            session.commit()
            return None

        ht, tva, ttc = _calculer_montants(nb_chambres * PRIX_CHAMBRE_HT_CENTIMES, TAUX_TVA_POUR_MILLE)
        paiement = PaiementAbonnement(
            hotel_id=hotel_id,
            type_paiement=TypePaiementAbonnement.mensualite,
            statut=StatutPaiementAbonnement.en_cours,
            mode=mode_actuel,
            compte_stancer=compte_actuel,
            periode_debut=periode_debut,
            periode_fin=periode_fin,
            nb_chambres=nb_chambres,
            montant_ht_centimes=ht,
            taux_tva_pour_mille=TAUX_TVA_POUR_MILLE,
            montant_tva_centimes=tva,
            montant_ttc_centimes=ttc,
            cree_le=ref_utc,
        )
        abonnement.prochain_debit_le = echeance_suivante
        abonnement.modifie_le = ref_utc
        session.add(paiement)
        session.add(abonnement)
        try:
            session.commit()
        except IntegrityError as erreur:
            session.rollback()
            if est_violation_unicite(erreur):
                return None
            raise
        session.refresh(paiement)
        paiement_cree_id = paiement.id

    if paiement_cree_id is not None:
        _regler_paiement_sous_verrou(hotel_id, paiement_cree_id, cle_courante, maintenant=ref_utc)
    return paiement_cree_id


def traiter_echeance(
    hotel_id: int,
    aujourd_hui: date | None = None,
    *,
    maintenant: datetime | None = None,
) -> int | None:
    """Fonction interne (sans contrôle utilisateur) : crée et règle la mensualité due pour un hôtel."""
    cle_courante = _cle_utilisable()
    if cle_courante is None:
        return None
    with verrou_distribue(_cle_verrou(hotel_id), ttl_secondes=300, attente_max=10):
        return _traiter_echeance_sous_verrou(
            hotel_id,
            cle_courante,
            aujourd_hui=aujourd_hui,
            maintenant=maintenant,
        )


def _verifier_impayes_sous_verrou(
    hotel_id: int,
    cle_courante: tuple[ModeEnvironnementPaiement, str],
    *,
    maintenant: datetime | None = None,
) -> int:
    ref_utc = _maintenant_utc(maintenant)
    mode_actuel, compte_actuel = cle_courante
    with contexte_hotel(hotel_id), get_session(hotel_id) as session:
        lignes = session.exec(
            select(PaiementAbonnement).where(
                PaiementAbonnement.statut == StatutPaiementAbonnement.refuse,
                PaiementAbonnement.intent_stancer_id.is_not(None),
                PaiementAbonnement.mode == mode_actuel,
                PaiementAbonnement.compte_stancer == compte_actuel,
            )
        ).all()
        impayes = [(p.id, p.intent_stancer_id) for p in lignes if p.id is not None and p.intent_stancer_id]

    if not impayes:
        return 0

    regles = 0
    with compte_stancer.ouvrir_client_stancer() as client:
        for paiement_id, intent_id in impayes:
            intent = client.lire_intent(intent_id)
            if intent.statut != "captured":
                continue
            nouvelle_carte: tuple[str, str | None, str | None] | None = None
            if intent.carte_id:
                derniers, exp = _lire_info_carte(client, intent.carte_id)
                nouvelle_carte = (intent.carte_id, derniers, exp)
            if _transitionner_paiement_paye(
                hotel_id,
                paiement_id,
                intent.id,
                cle_courante,
                statuts_autorises=(StatutPaiementAbonnement.refuse,),
                ref_utc=ref_utc,
                nouvelle_carte=nouvelle_carte,
            ):
                regles += 1
    return regles


def verifier_impayes(hotel_id: int, *, maintenant: datetime | None = None) -> int:
    """Fonction interne (sans contrôle utilisateur) : vérifie si des paiements refusés ont été régularisés."""
    cle_courante = _cle_utilisable()
    if cle_courante is None:
        return 0
    with verrou_distribue(_cle_verrou(hotel_id), ttl_secondes=300, attente_max=10):
        return _verifier_impayes_sous_verrou(hotel_id, cle_courante, maintenant=maintenant)


# --- Remboursement de l'installation ---


def _traiter_remboursement_installation_sous_verrou(
    hotel_id: int,
    cle_courante: tuple[ModeEnvironnementPaiement, str],
    *,
    maintenant: datetime | None = None,
) -> bool:
    ref_utc = _maintenant_utc(maintenant)
    mode_actuel, compte_actuel = cle_courante

    with contexte_hotel(hotel_id), get_session(hotel_id) as session:
        installation = session.exec(
            select(PaiementAbonnement)
            .where(
                PaiementAbonnement.type_paiement == TypePaiementAbonnement.installation,
                PaiementAbonnement.statut == StatutPaiementAbonnement.paye,
                PaiementAbonnement.mode == mode_actuel,
                PaiementAbonnement.compte_stancer == compte_actuel,
                PaiementAbonnement.intent_stancer_id.is_not(None),
                PaiementAbonnement.montant_ttc_centimes > 0,
            )
            .with_for_update()
        ).first()
        if installation is None or installation.id is None or not installation.intent_stancer_id:
            return False

        nb_mensualites = int(
            session.exec(
                select(func.count(PaiementAbonnement.id)).where(
                    PaiementAbonnement.type_paiement == TypePaiementAbonnement.mensualite,
                    PaiementAbonnement.statut == StatutPaiementAbonnement.paye,
                    PaiementAbonnement.mode == mode_actuel,
                    PaiementAbonnement.compte_stancer == compte_actuel,
                )
            ).one()
        )
        if nb_mensualites < MENSUALITES_POUR_REMBOURSEMENT:
            return False

        deja_demande = installation.remboursement_demande_le is not None
        if not deja_demande:
            installation.remboursement_demande_le = ref_utc
            session.add(installation)
            session.commit()

        paiement_id = installation.id
        intent_id = installation.intent_stancer_id
        montant_ttc = installation.montant_ttc_centimes

    remboursement_valide: RemboursementStancer | None = None
    with compte_stancer.ouvrir_client_stancer() as client:
        if deja_demande:
            try:
                existants = client.lire_remboursements(intent_id)
            except CleStancerRefusee:
                nom_hotel, _ = _nom_et_destinataire_hotel(hotel_id, None)
                _noter_alerte_paiement_une_fois(
                    hotel_id,
                    paiement_id,
                    marqueur=_MARQUEUR_ALERTE_CLE,
                    note="Clé Stancer refusée.",
                    sujet=f"Clé Stancer refusée — {nom_hotel}",
                    texte=f"La clé Stancer a été refusée lors de la vérification du remboursement #{paiement_id}.",
                )
                return False
            except ErreurStancer:
                return False

            remboursement_valide = next(
                (r for r in existants if r.statut not in _STATUTS_REMBOURSEMENT_ECHEC),
                None,
            )
            if remboursement_valide is None and existants:
                nom_hotel, _ = _nom_et_destinataire_hotel(hotel_id, None)
                statuts = ", ".join(sorted({r.statut for r in existants}))
                _noter_alerte_paiement_une_fois(
                    hotel_id,
                    paiement_id,
                    marqueur=_MARQUEUR_ALERTE_REMBOURSEMENT,
                    note=f"Remboursement en échec ({statuts}).",
                    sujet=f"Remboursement d'installation en échec — {nom_hotel}",
                    texte=(
                        f"Le remboursement des frais d'installation (#{paiement_id}) pour « {nom_hotel} » "
                        f"(#{hotel_id}) est en échec sur Stancer ({statuts}). "
                        "Aucune nouvelle tentative automatique."
                    ),
                )
                return False

        if remboursement_valide is None:
            try:
                remboursement_cree = client.rembourser(intent_id, montant_ttc)
            except RefusStancer as erreur_refus:
                try:
                    existants = client.lire_remboursements(intent_id)
                    remboursement_valide = next(
                        (r for r in existants if r.statut not in _STATUTS_REMBOURSEMENT_ECHEC),
                        None,
                    )
                except ErreurStancer:
                    remboursement_valide = None
                if remboursement_valide is None:
                    nom_hotel, _ = _nom_et_destinataire_hotel(hotel_id, None)
                    _noter_alerte_paiement_une_fois(
                        hotel_id,
                        paiement_id,
                        marqueur=_MARQUEUR_ALERTE_REMBOURSEMENT,
                        note=str(erreur_refus),
                        sujet=f"Remboursement d'installation refusé — {nom_hotel}",
                        texte=(
                            f"Le remboursement des frais d'installation (#{paiement_id}) pour « {nom_hotel} » "
                            f"(#{hotel_id}) a été refusé par Stancer : {erreur_refus}"
                        ),
                    )
                    return False
            except CleStancerRefusee:
                nom_hotel, _ = _nom_et_destinataire_hotel(hotel_id, None)
                _noter_alerte_paiement_une_fois(
                    hotel_id,
                    paiement_id,
                    marqueur=_MARQUEUR_ALERTE_CLE,
                    note="Clé Stancer refusée.",
                    sujet=f"Clé Stancer refusée — {nom_hotel}",
                    texte=f"La clé Stancer a été refusée lors du remboursement #{paiement_id}.",
                )
                return False
            except ErreurStancer:
                return False
            else:
                if remboursement_cree.statut in _STATUTS_REMBOURSEMENT_ECHEC:
                    nom_hotel, _ = _nom_et_destinataire_hotel(hotel_id, None)
                    _noter_alerte_paiement_une_fois(
                        hotel_id,
                        paiement_id,
                        marqueur=_MARQUEUR_ALERTE_REMBOURSEMENT,
                        note=f"Remboursement en échec ({remboursement_cree.statut}).",
                        sujet=f"Remboursement d'installation en échec — {nom_hotel}",
                        texte=(
                            f"Le remboursement des frais d'installation (#{paiement_id}) pour « {nom_hotel} » "
                            f"(#{hotel_id}) a échoué sur Stancer ({remboursement_cree.statut}). "
                            "Aucune nouvelle tentative automatique."
                        ),
                    )
                    return False
                remboursement_valide = remboursement_cree

    with contexte_hotel(hotel_id), get_session(hotel_id) as session:
        paiement = session.exec(
            select(PaiementAbonnement).where(PaiementAbonnement.id == paiement_id).with_for_update()
        ).first()
        if (
            paiement is None
            or paiement.statut != StatutPaiementAbonnement.paye
            or paiement.rembourse_le is not None
        ):
            return False
        paiement.statut = StatutPaiementAbonnement.rembourse
        paiement.rembourse_le = ref_utc
        paiement.remboursement_stancer_id = remboursement_valide.id
        paiement.numero_avoir = _attribuer_numero(session, paiement.mode)
        session.add(paiement)
        session.commit()
        return True


def traiter_remboursement_installation(hotel_id: int, *, maintenant: datetime | None = None) -> bool:
    """Fonction interne (sans contrôle utilisateur) : rembourse l'installation après 2 mensualités payées."""
    cle_courante = _cle_utilisable()
    if cle_courante is None:
        return False
    with verrou_distribue(_cle_verrou(hotel_id), ttl_secondes=300, attente_max=10):
        return _traiter_remboursement_installation_sous_verrou(hotel_id, cle_courante, maintenant=maintenant)


# --- Rappel de fin d'essai ---


def _envoyer_rappel_essai_sous_verrou(
    hotel_id: int,
    cle_courante: tuple[ModeEnvironnementPaiement, str],
    *,
    aujourd_hui: date | None = None,
) -> bool:
    jour_ref = _aujourd_hui_paris() if aujourd_hui is None else aujourd_hui
    with contexte_hotel(hotel_id), get_session(hotel_id) as session:
        abonnement = session.get(Abonnement, hotel_id)
        if abonnement is None or abonnement.statut != StatutAbonnement.essai:
            return False
        if not _meme_cle(abonnement.mode, abonnement.compte_stancer, cle_courante):
            return False
        if abonnement.rappel_essai_envoye_le is not None or abonnement.essai_fin_le is None:
            return False
        jours_restants = (abonnement.essai_fin_le - jour_ref).days
        if jours_restants < 0 or jours_restants > JOURS_RAPPEL_ESSAI:
            return False
        fin_essai = abonnement.essai_fin_le
        nb_chambres = _compter_chambres_vendables(session, hotel_id)
        coordonnees_dict = dict(abonnement.coordonnees or {})

    nom_hotel, destinataire = _nom_et_destinataire_hotel(hotel_id, coordonnees_dict)
    if not destinataire:
        return False

    _, _, montant_ttc = _calculer_montants(nb_chambres * PRIX_CHAMBRE_HT_CENTIMES, TAUX_TVA_POUR_MILLE)
    try:
        url = f"{url_publique_application()}/abonnement"
    except ErreurConfigurationEmail:
        url = ""

    envoye = abonnements_emails.rappel_fin_essai(destinataire, nom_hotel, fin_essai, nb_chambres, montant_ttc, url)
    if not envoye:
        return False

    with contexte_hotel(hotel_id), get_session(hotel_id) as session:
        abonnement = session.exec(
            select(Abonnement).where(Abonnement.hotel_id == hotel_id).with_for_update()
        ).first()
        if abonnement is not None and abonnement.rappel_essai_envoye_le is None:
            maintenant = datetime.now(UTC)
            abonnement.rappel_essai_envoye_le = maintenant
            abonnement.modifie_le = maintenant
            session.add(abonnement)
            session.commit()
    return True


def envoyer_rappel_essai(hotel_id: int, aujourd_hui: date | None = None) -> bool:
    """Fonction interne (sans contrôle utilisateur) : envoie le rappel de fin d'essai si dû."""
    cle_courante = _cle_utilisable()
    if cle_courante is None:
        return False
    with verrou_distribue(_cle_verrou(hotel_id), ttl_secondes=300, attente_max=10):
        return _envoyer_rappel_essai_sous_verrou(hotel_id, cle_courante, aujourd_hui=aujourd_hui)


# --- Résiliation et reprise ---


def resilier() -> None:
    """Résilie l'abonnement de l'hôtel courant (réservé admin)."""
    _, hotel_id = _exiger_admin_hotel()
    try:
        with verrou_distribue(_cle_verrou(hotel_id), ttl_secondes=300, attente_max=10):
            with contexte_hotel(hotel_id), get_session(hotel_id) as session:
                abonnement = session.get(Abonnement, hotel_id)
                if abonnement is None:
                    raise ErreurAbonnement("Cet hôtel n'a pas d'abonnement.")
                if abonnement.statut == StatutAbonnement.resilie:
                    raise ErreurAbonnement("Cet abonnement est déjà résilié.")
                statut_initial = abonnement.statut
                mode_abo = abonnement.mode
                compte_abo = abonnement.compte_stancer
                coordonnees_dict = dict(abonnement.coordonnees or {})
                paiements_prepares = (
                    [
                        (p.id, p.intent_stancer_id)
                        for p in session.exec(
                            select(PaiementAbonnement).where(
                                PaiementAbonnement.statut == StatutPaiementAbonnement.prepare,
                                PaiementAbonnement.type_paiement.in_(
                                    (TypePaiementAbonnement.carte, TypePaiementAbonnement.installation)
                                ),
                                PaiementAbonnement.mode == mode_abo,
                                PaiementAbonnement.compte_stancer == compte_abo,
                            )
                        ).all()
                        if p.id is not None
                    ]
                    if statut_initial == StatutAbonnement.en_attente_carte
                    else []
                )

            if statut_initial == StatutAbonnement.en_attente_carte:
                cle_courante = _cle_utilisable()
                meme_cle_active = cle_courante is not None and _meme_cle(mode_abo, compte_abo, cle_courante)
                if paiements_prepares:
                    if meme_cle_active:
                        assert cle_courante is not None
                        with compte_stancer.ouvrir_client_stancer() as client:
                            for pid, _ in paiements_prepares:
                                issue = _resoudre_ou_annuler_page_prepare_sous_verrou(
                                    hotel_id, pid, client, cle_courante
                                )
                                if issue == "finalise":
                                    raise ErreurAbonnement("Votre carte est déjà enregistrée.")
                    else:
                        for pid, _ in paiements_prepares:
                            _marquer_prepare_annule(hotel_id, pid)

                with contexte_hotel(hotel_id), get_session(hotel_id) as session:
                    abonnement = session.exec(
                        select(Abonnement).where(Abonnement.hotel_id == hotel_id).with_for_update()
                    ).first()
                    if abonnement is not None and abonnement.statut == StatutAbonnement.en_attente_carte:
                        session.delete(abonnement)
                        session.commit()
                return

            with contexte_hotel(hotel_id), get_session(hotel_id) as session:
                abonnement = session.exec(
                    select(Abonnement).where(Abonnement.hotel_id == hotel_id).with_for_update()
                ).first()
                if abonnement is None or abonnement.statut == StatutAbonnement.resilie:
                    raise ErreurAbonnement("Cet abonnement est déjà résilié.")
                maintenant = datetime.now(UTC)
                abonnement.statut = StatutAbonnement.resilie
                abonnement.resilie_le = maintenant
                abonnement.fin_service_le = abonnement.prochain_debit_le
                abonnement.prochain_debit_le = None
                abonnement.modifie_le = maintenant
                fin_service = abonnement.fin_service_le
                session.add(abonnement)
                session.commit()

            nom_hotel, _ = _nom_et_destinataire_hotel(hotel_id, coordonnees_dict)
            fin_txt = f" Fin de période : {fin_service:%d/%m/%Y}." if fin_service is not None else ""
            abonnements_emails.alerter_super_admins(
                f"Abonnement résilié — {nom_hotel}",
                f"L'établissement « {nom_hotel} » (#{hotel_id}) a résilié son abonnement.{fin_txt}\n"
                "Attention : la liaison Channel Manager n'est pas coupée automatiquement.",
            )
    except TimeoutError as erreur:
        raise ErreurAbonnement("Une opération est déjà en cours.") from erreur


def reprendre(*, cgv_acceptees: bool) -> None:
    """Reprend un abonnement résilié pour l'hôtel courant (réservé admin)."""
    user, hotel_id = _exiger_admin_hotel()
    if not cgv_acceptees:
        raise ErreurAbonnement("Acceptez les conditions générales de vente.")
    if not compte_stancer.souscription_ouverte():
        raise ErreurAbonnement("La souscription n'est pas ouverte pour le moment.")
    cle_courante = _cle_utilisable()
    if cle_courante is None:
        raise ErreurAbonnement("La souscription n'est pas ouverte pour le moment.")

    with get_session_globale() as session_g:
        hotel = session_g.get(Hotel, hotel_id)
        if hotel is None or not hotel.actif:
            raise ErreurAbonnement("Cet hôtel est désactivé.")
        if hotel.est_template:
            raise ErreurAbonnement("Un hôtel modèle ne peut pas reprendre d'abonnement.")

    try:
        with verrou_distribue(_cle_verrou(hotel_id), ttl_secondes=300, attente_max=10):
            jour_ref = _aujourd_hui_paris()
            maintenant = datetime.now(UTC)
            doit_debiter = False

            with contexte_hotel(hotel_id), get_session(hotel_id) as session:
                abonnement = session.exec(
                    select(Abonnement).where(Abonnement.hotel_id == hotel_id).with_for_update()
                ).first()
                if abonnement is None or abonnement.statut != StatutAbonnement.resilie:
                    raise ErreurAbonnement("Seul un abonnement résilié peut être repris.")
                if (
                    not _meme_cle(abonnement.mode, abonnement.compte_stancer, cle_courante)
                    or not abonnement.carte_stancer_id
                ):
                    raise ErreurAbonnement(
                        "Cette carte ne peut plus être réutilisée ; souscrivez un nouvel abonnement."
                    )

                a_refus = _a_paiement_refuse(session, cle_courante)
                abonnement.cgv_version = VERSION_CGV
                abonnement.cgv_acceptees_le = maintenant
                abonnement.cgv_acceptees_par_user_id = user.id
                abonnement.resilie_le = None

                if abonnement.fin_service_le is not None and jour_ref < abonnement.fin_service_le:
                    abonnement.prochain_debit_le = abonnement.fin_service_le
                    abonnement.fin_service_le = None
                    if abonnement.essai_fin_le is not None and jour_ref < abonnement.essai_fin_le:
                        abonnement.statut = StatutAbonnement.essai
                    elif a_refus:
                        abonnement.statut = StatutAbonnement.impaye
                    else:
                        abonnement.statut = StatutAbonnement.actif
                else:
                    abonnement.jour_echeance = jour_ref.day
                    abonnement.prochain_debit_le = jour_ref
                    abonnement.fin_service_le = None
                    abonnement.statut = StatutAbonnement.impaye if a_refus else StatutAbonnement.actif
                    doit_debiter = True

                abonnement.modifie_le = maintenant
                session.add(abonnement)
                session.commit()

            if doit_debiter:
                _traiter_echeance_sous_verrou(hotel_id, cle_courante, aujourd_hui=jour_ref, maintenant=maintenant)
    except TimeoutError as erreur:
        raise ErreurAbonnement("Une opération est déjà en cours.") from erreur


# --- Boucle périodique ---


def _traiter_hotel_sous_verrou(
    hotel_id: int,
    cle_courante: tuple[ModeEnvironnementPaiement, str],
    *,
    aujourd_hui: date | None = None,
    maintenant: datetime | None = None,
) -> None:
    mode_actuel, compte_actuel = cle_courante

    # 1. Souscription
    try:
        _verifier_souscription_sous_verrou(hotel_id, cle_courante, maintenant=maintenant)
    except Exception:
        _LOGGER.exception("Erreur lors de la vérification de souscription (hotel=%s).", hotel_id)

    # 2. Activation Channel Manager
    try:
        _activer_channel_manager_sous_verrou(hotel_id, maintenant=maintenant)
    except Exception:
        _LOGGER.exception("Erreur lors de l'activation Channel Manager (hotel=%s).", hotel_id)

    # 3. Rappel de fin d'essai
    try:
        _envoyer_rappel_essai_sous_verrou(hotel_id, cle_courante, aujourd_hui=aujourd_hui)
    except Exception:
        _LOGGER.exception("Erreur lors du rappel de fin d'essai (hotel=%s).", hotel_id)

    # 4. Mensualités en_cours
    try:
        with get_session(hotel_id) as session:
            paiements_en_cours = [
                pid
                for pid in session.exec(
                    select(PaiementAbonnement.id).where(
                        PaiementAbonnement.type_paiement == TypePaiementAbonnement.mensualite,
                        PaiementAbonnement.statut == StatutPaiementAbonnement.en_cours,
                        PaiementAbonnement.mode == mode_actuel,
                        PaiementAbonnement.compte_stancer == compte_actuel,
                    )
                ).all()
                if pid is not None
            ]
    except Exception:
        _LOGGER.exception("Erreur lors de la lecture des paiements en cours (hotel=%s).", hotel_id)
        paiements_en_cours = []

    for pid in paiements_en_cours:
        try:
            _regler_paiement_sous_verrou(hotel_id, pid, cle_courante, maintenant=maintenant)
        except Exception:
            _LOGGER.exception("Erreur lors du règlement du paiement %s (hotel=%s).", pid, hotel_id)

    # 5. Échéance
    try:
        _traiter_echeance_sous_verrou(hotel_id, cle_courante, aujourd_hui=aujourd_hui, maintenant=maintenant)
    except Exception:
        _LOGGER.exception("Erreur lors du traitement de l'échéance (hotel=%s).", hotel_id)

    # 6. Impayés
    try:
        _verifier_impayes_sous_verrou(hotel_id, cle_courante, maintenant=maintenant)
    except Exception:
        _LOGGER.exception("Erreur lors de la vérification des impayés (hotel=%s).", hotel_id)

    # 7. Remboursement d'installation
    try:
        _traiter_remboursement_installation_sous_verrou(hotel_id, cle_courante, maintenant=maintenant)
    except Exception:
        _LOGGER.exception("Erreur lors du remboursement d'installation (hotel=%s).", hotel_id)


def _traiter_tous_hotels(*, aujourd_hui: date | None = None, maintenant: datetime | None = None) -> None:
    cle_courante = _cle_utilisable()
    if cle_courante is None:
        return

    with get_session_globale() as session:
        hotel_ids = [
            hid
            for hid in session.exec(
                select(Hotel.id)
                .where(Hotel.actif.is_(True), Hotel.est_template.is_(False))
                .order_by(Hotel.id.asc())
            ).all()
            if hid is not None
        ]

    for hid in hotel_ids:
        with contexte_hotel(hid):
            try:
                with verrou_distribue(_cle_verrou(hid), ttl_secondes=300, attente_max=0):
                    _traiter_hotel_sous_verrou(hid, cle_courante, aujourd_hui=aujourd_hui, maintenant=maintenant)
            except TimeoutError:
                continue
            except Exception:
                _LOGGER.exception("Erreur inattendue dans la boucle d'abonnements (hotel=%s).", hid)


async def _boucle_abonnements() -> None:
    await asyncio.sleep(DELAI_PREMIERE_PASSE_SECONDES)
    while True:
        try:
            await run.io_bound(_traiter_tous_hotels)
        except asyncio.CancelledError:
            raise
        except Exception:
            _LOGGER.exception("Erreur inattendue dans la boucle d'abonnements.")
        await asyncio.sleep(INTERVALLE_BOUCLE_SECONDES)


def demarrer_boucle_abonnements() -> None:
    global _tache_boucle
    if _tache_boucle is not None and not _tache_boucle.done():
        return
    _tache_boucle = asyncio.create_task(_boucle_abonnements(), name="abonnements-plateforme")


def arreter_boucle_abonnements() -> None:
    global _tache_boucle
    if _tache_boucle is not None and not _tache_boucle.done():
        _tache_boucle.cancel()
    _tache_boucle = None


# --- Vues pour l'interface ---


def _libelle_paiement(paiement: PaiementAbonnement) -> str:
    if paiement.type_paiement == TypePaiementAbonnement.installation:
        return "Installation et migration des données"
    if paiement.periode_debut is not None and paiement.periode_fin is not None:
        return f"Abonnement du {paiement.periode_debut:%d/%m/%Y} au {paiement.periode_fin:%d/%m/%Y}"
    return "Abonnement Ma Réceptionniste"


def _lire_vue_abonnement(hotel_id: int) -> VueAbonnement:
    ouverte = compte_stancer.souscription_ouverte()
    mode_plateforme = compte_stancer.mode_courant()

    with contexte_hotel(hotel_id), get_session(hotel_id) as session:
        abonnement = session.get(Abonnement, hotel_id)
        nb_chambres = _compter_chambres_vendables(session, hotel_id)
        tous_paiements = session.exec(
            select(PaiementAbonnement).order_by(PaiementAbonnement.cree_le.desc(), PaiementAbonnement.id.desc())
        ).all()

    ht, _, ttc = _calculer_montants(nb_chambres * PRIX_CHAMBRE_HT_CENTIMES, TAUX_TVA_POUR_MILLE)

    lignes: list[LignePaiement] = []
    for p in tous_paiements:
        if p.type_paiement == TypePaiementAbonnement.carte or p.statut == StatutPaiementAbonnement.annule:
            continue
        lignes.append(
            LignePaiement(
                uuid=p.uuid,
                type_paiement=p.type_paiement,
                libelle=_libelle_paiement(p),
                date=_date_paris(p.paye_le or p.cree_le),
                montant_ht_centimes=p.montant_ht_centimes,
                montant_tva_centimes=p.montant_tva_centimes,
                montant_ttc_centimes=p.montant_ttc_centimes,
                statut=p.statut,
                url_paiement=p.url_paiement if p.statut == StatutPaiementAbonnement.refuse else None,
                numero_facture=p.numero_facture,
                numero_avoir=p.numero_avoir,
                rembourse_le=_date_paris(p.rembourse_le) if p.rembourse_le is not None else None,
            )
        )

    cle_courante = compte_stancer.compte_courant()
    ancien_autre_cle = (
        abonnement is not None
        and abonnement.statut in (StatutAbonnement.en_attente_carte, StatutAbonnement.resilie)
        and cle_courante is not None
        and not _meme_cle(abonnement.mode, abonnement.compte_stancer, cle_courante)
    )
    if abonnement is None or ancien_autre_cle:
        return VueAbonnement(
            ouverte=ouverte,
            mode=mode_plateforme,
            statut=None,
            nb_chambres=nb_chambres,
            mensualite_ht_centimes=ht,
            mensualite_ttc_centimes=ttc,
            essai_debute_le=None,
            essai_fin_le=None,
            prochain_debit_le=None,
            fin_service_le=None,
            carte_derniers_chiffres=None,
            carte_expiration=None,
            activation=None,
            activation_message=None,
            installation_demandee=False,
            installation_remboursee=False,
            paiements=tuple(lignes),
        )

    installations_abo = [
        p
        for p in tous_paiements
        if p.type_paiement == TypePaiementAbonnement.installation
        and p.mode == abonnement.mode
        and p.compte_stancer == abonnement.compte_stancer
    ]
    statuts_install = (
        (StatutPaiementAbonnement.prepare, StatutPaiementAbonnement.paye, StatutPaiementAbonnement.rembourse)
        if abonnement.statut == StatutAbonnement.en_attente_carte
        else (StatutPaiementAbonnement.paye, StatutPaiementAbonnement.rembourse)
    )
    installation_demandee = any(p.statut in statuts_install for p in installations_abo)
    installation_remboursee = any(p.statut == StatutPaiementAbonnement.rembourse for p in installations_abo)

    return VueAbonnement(
        ouverte=ouverte,
        mode=abonnement.mode,
        statut=abonnement.statut,
        nb_chambres=nb_chambres,
        mensualite_ht_centimes=ht,
        mensualite_ttc_centimes=ttc,
        essai_debute_le=abonnement.essai_debute_le,
        essai_fin_le=abonnement.essai_fin_le,
        prochain_debit_le=abonnement.prochain_debit_le,
        fin_service_le=abonnement.fin_service_le,
        carte_derniers_chiffres=abonnement.carte_derniers_chiffres,
        carte_expiration=abonnement.carte_expiration,
        activation=abonnement.activation,
        activation_message=abonnement.activation_message,
        installation_demandee=installation_demandee,
        installation_remboursee=installation_remboursee,
        paiements=tuple(lignes),
    )


def lire_abonnement() -> VueAbonnement:
    """Lit la vue d'abonnement de l'hôtel courant sans appel réseau (réservé admin)."""
    _, hotel_id = _exiger_admin_hotel()
    return _lire_vue_abonnement(hotel_id)


def actualiser_abonnement() -> VueAbonnement:
    """Vérifie la souscription et les impayés auprès de Stancer puis lit la vue (réservé admin)."""
    _, hotel_id = _exiger_admin_hotel()
    try:
        verifier_souscription(hotel_id)
    except (ErreurStancer, ErreurAdministration, TimeoutError):
        _LOGGER.warning("Actualisation souscription échouée (hotel=%s).", hotel_id, exc_info=True)
    try:
        verifier_impayes(hotel_id)
    except (ErreurStancer, ErreurAdministration, TimeoutError):
        _LOGGER.warning("Actualisation impayés échouée (hotel=%s).", hotel_id, exc_info=True)
    return _lire_vue_abonnement(hotel_id)


def a_un_abonnement(hotel_id: int) -> bool:
    """Vérifie légèrement si un hôtel possède une ligne d'abonnement (pour le menu, sans contrôle)."""
    with contexte_hotel(hotel_id), get_session(hotel_id) as session:
        return session.exec(select(Abonnement.hotel_id).where(Abonnement.hotel_id == hotel_id)).first() is not None


def resumer_abonnements() -> dict[int, ResumeAbonnement]:
    """Résume l'état d'abonnement de tous les hôtels abonnés (réservé super-admin)."""
    _exiger_super_admin()
    with get_session_globale() as session_g:
        hotel_ids = [hid for hid in session_g.exec(select(Hotel.id)).all() if hid is not None]

    resumes: dict[int, ResumeAbonnement] = {}
    for hid in hotel_ids:
        with contexte_hotel(hid), get_session(hid) as session:
            abonnement = session.get(Abonnement, hid)
            if abonnement is None:
                continue
            nb_impayes = int(
                session.exec(
                    select(func.count(PaiementAbonnement.id)).where(
                        PaiementAbonnement.statut == StatutPaiementAbonnement.refuse,
                        PaiementAbonnement.mode == abonnement.mode,
                        PaiementAbonnement.compte_stancer == abonnement.compte_stancer,
                    )
                ).one()
            )
            installation_a_faire = (
                session.exec(
                    select(PaiementAbonnement.id)
                    .where(
                        PaiementAbonnement.type_paiement == TypePaiementAbonnement.installation,
                        PaiementAbonnement.statut == StatutPaiementAbonnement.paye,
                        PaiementAbonnement.mode == abonnement.mode,
                        PaiementAbonnement.compte_stancer == abonnement.compte_stancer,
                    )
                    .limit(1)
                ).first()
                is not None
            )
            resumes[hid] = ResumeAbonnement(
                statut=abonnement.statut,
                mode=abonnement.mode,
                activation=abonnement.activation,
                nb_impayes=nb_impayes,
                installation_a_faire=installation_a_faire,
            )
    return resumes


def lire_abonnement_admin(hotel_id: int) -> VueAbonnement:
    """Lit la vue d'abonnement d'un hôtel quelconque (réservé super-admin)."""
    _exiger_super_admin()
    with get_session_globale() as session_g:
        if session_g.get(Hotel, hotel_id) is None:
            raise ErreurAbonnement("Cet hôtel est introuvable.")
    return _lire_vue_abonnement(hotel_id)
