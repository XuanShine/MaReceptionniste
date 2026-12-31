from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from datetime import date as Jour
from enum import StrEnum
from typing import Any
from uuid import uuid4

import sqlalchemy as sa
from sqlalchemy import CheckConstraint, DateTime, ForeignKeyConstraint, Index, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import AutoString, Field, Relationship, SQLModel

SQLModel.metadata.naming_convention = {
    "pk": "pk_%(table_name)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "ix": "ix_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
}

# La base applique RESTRICT ou SET NULL. L'ORM ne réécrit pas les liens avant un DELETE.
_LA_BASE_DECIDE = {"passive_deletes": "all"}
_HOTEL_ID_SERVER_DEFAULT = text("(NULLIF(current_setting('app.current_hotel_id'::text, true), ''::text))::integer")


def champ_hotel_id(*, primary_key: bool = False) -> Any:
    """Colonne hotel_id multi-tenant avec défaut PostgreSQL issu de app.current_hotel_id."""
    kwargs: dict[str, Any] = {
        "default": None,
        "nullable": False,
        "foreign_key": "hotel.id",
        "ondelete": "RESTRICT",
        "sa_column_kwargs": {"server_default": _HOTEL_ID_SERVER_DEFAULT},
    }
    if primary_key:
        kwargs["primary_key"] = True
    else:
        kwargs["index"] = True
    return Field(**kwargs)


TABLES_GLOBALES = frozenset(
    {
        "hotel",
        "configuration_wubook_plateforme",
        "configuration_abonnement_plateforme",
        "utilisateur",
        "utilisateur_hotel",
        "reinitialisation_mot_de_passe",
        "inscription_en_attente",
        "route_lien_paiement",
        "route_webhook_whatsapp",
    }
)

TABLES_MULTI_TENANT: tuple[str, ...] = (
    "client",
    "type_chambre",
    "chambre_virtuelle",
    "chambre_chambre_virtuelle",
    "occupation_chambre",
    "chambre",
    "couleur_importance",
    "evenement",
    "evenement_chambre",
    "reservation",
    "reservation_internet_ignoree",
    "annulation_internet_traitee",
    "etiquette",
    "sejour_etiquette",
    "sejour",
    "taxe_sejour",
    "sejour_taxe_sejour",
    "sejour_taxe_sejour_date",
    "categorie_comptable",
    "produit",
    "consommation",
    "consommationdate",
    "mode_paiement",
    "reglement",
    "historique",
    "cle_api",
    "journal_api",
    "identite_facturation",
    "compteur_facture",
    "modele_email_facturation",
    "parametres_planning",
    "devis",
    "facture",
    "ligne_facture",
    "ventilation_tva",
    "reglement_facture",
    "commission_canal",
    "objectif_mensuel",
    "concurrent_hotel",
    "releve_tarif_concurrent",
    "snapshot_otb",
    "compte_email",
    "configuration_paiement",
    "lien_paiement",
    "demande_remboursement",
    "evenement_webhook_paiement",
    "notification_paiement",
    "modele_email_paiement",
    "configuration_whatsapp",
    "conversation_whatsapp",
    "message_whatsapp",
    "tache_reception",
    "realisation_tache",
    "chambre_tarif",
    "plan_tarifaire",
    "prix_journalier",
    "variation_chambre",
    "plan_restriction",
    "restriction_journaliere",
    "photo_type_chambre",
    "abonnement",
    "paiement_abonnement",
)
TABLES_MULTI_TENANT_SET = frozenset(TABLES_MULTI_TENANT)


class EtatChambre(StrEnum):
    pret = "pret"
    non_pret = "non_pret"


class StatutReservation(StrEnum):
    option_devis = "option_devis"
    confirmee = "confirmee"
    en_cours = "en_cours"
    parti = "parti"
    annulee = "annulee"
    no_show = "no_show"


STATUTS_INACTIFS: frozenset[StatutReservation] = frozenset(
    {StatutReservation.annulee, StatutReservation.no_show}
)


class ModeReglement(StrEnum):
    """Codes des modes de paiement fournis par défaut."""

    especes = "especes"
    carte = "carte"
    virement = "virement"
    cheque = "cheque"
    ota = "ota"


LIBELLES_MODES_PAR_DEFAUT = {
    ModeReglement.especes.value: "Espèces",
    ModeReglement.carte.value: "Carte bancaire",
    ModeReglement.virement.value: "Virement",
    ModeReglement.cheque.value: "Chèque",
    ModeReglement.ota.value: "OTA (prépayé)",
}


class FormeJuridique(StrEnum):
    ei = "ei"
    eurl = "eurl"
    sarl = "sarl"
    sasu = "sasu"
    sas = "sas"
    sa = "sa"
    sci = "sci"
    association = "association"
    autre = "autre"


class RegimeTVA(StrEnum):
    assujetti = "assujetti"
    franchise = "franchise"
    exonere = "exonere"


class TypeDestinataire(StrEnum):
    particulier = "particulier"
    professionnel = "professionnel"


class TypeDocument(StrEnum):
    devis = "Devis"
    facture = "Facture"
    avoir = "Avoir"


class TypeFacture(StrEnum):
    facture = "facture"
    avoir = "avoir"


class CategorieLigne(StrEnum):
    chambre = "chambre"
    consommation = "consommation"
    taxe_sejour = "taxe_sejour"


class ModeCalculTaxeSejour(StrEnum):
    par_adulte_et_nuit = "par_adulte_et_nuit"
    par_personne_et_nuit = "par_personne_et_nuit"
    forfait_sejour = "forfait_sejour"


LIBELLES_MODE_CALCUL_TAXE: dict[ModeCalculTaxeSejour, str] = {
    ModeCalculTaxeSejour.par_adulte_et_nuit: "par adulte et par nuit",
    ModeCalculTaxeSejour.par_personne_et_nuit: "par personne et par nuit",
    ModeCalculTaxeSejour.forfait_sejour: "forfait par séjour",
}


class StatutCollecteTaxe(StrEnum):
    a_collecter = "a_collecter"
    collectee_ota = "collectee_ota"
    exoneree = "exoneree"


LIBELLES_STATUT_TAXE: dict[StatutCollecteTaxe, str] = {
    StatutCollecteTaxe.a_collecter: "À collecter",
    StatutCollecteTaxe.collectee_ota: "Collectée par l'OTA",
    StatutCollecteTaxe.exoneree: "Exonérée",
}


class NatureReglement(StrEnum):
    paiement = "paiement"
    remboursement = "remboursement"


class FournisseurEmail(StrEnum):
    microsoft_oauth = "microsoft_oauth"
    smtp = "smtp"


class StatutCompteEmail(StrEnum):
    actif = "actif"
    desactive = "desactive"
    erreur_auth = "erreur_auth"


class FournisseurPaiement(StrEnum):
    stripe = "stripe"


LIBELLES_FOURNISSEUR_PAIEMENT: dict[FournisseurPaiement, str] = {
    FournisseurPaiement.stripe: "Stripe",
}


class ModeEnvironnementPaiement(StrEnum):
    test = "test"
    production = "production"


class StatutAbonnement(StrEnum):
    en_attente_carte = "en_attente_carte"
    essai = "essai"
    actif = "actif"
    impaye = "impaye"
    resilie = "resilie"


class ActivationChannelManager(StrEnum):
    a_faire = "a_faire"
    en_cours = "en_cours"
    active = "active"
    a_verifier = "a_verifier"


class TypePaiementAbonnement(StrEnum):
    carte = "carte"
    installation = "installation"
    mensualite = "mensualite"


class StatutPaiementAbonnement(StrEnum):
    prepare = "prepare"
    en_cours = "en_cours"
    paye = "paye"
    refuse = "refuse"
    annule = "annule"
    rembourse = "rembourse"


class TypeOperationPaiement(StrEnum):
    encaissement = "encaissement"
    preautorisation = "preautorisation"


class StatutLienPaiement(StrEnum):
    en_attente = "en_attente"
    en_cours = "en_cours"
    autorise = "autorise"
    paye = "paye"
    partiellement_rembourse = "partiellement_rembourse"
    rembourse = "rembourse"
    libere = "libere"
    annule = "annule"
    expire = "expire"
    echoue = "echoue"
    conteste = "conteste"


class StatutDemandeRemboursement(StrEnum):
    en_attente_validation = "en_attente_validation"
    en_cours = "en_cours"
    executee = "executee"
    refusee = "refusee"
    annulee = "annulee"
    echouee = "echouee"


class SourceRemboursement(StrEnum):
    application = "application"
    externe_psp = "externe_psp"


class StatutWebhookPaiement(StrEnum):
    recu = "recu"
    traite = "traite"
    ignore = "ignore"
    erreur = "erreur"


class TypeNotificationPaiement(StrEnum):
    paiement_recu = "paiement_recu"
    preautorisation_recue = "preautorisation_recue"
    remboursement_a_valider = "remboursement_a_valider"
    remboursement_execute = "remboursement_execute"
    remboursement_externe = "remboursement_externe"
    litige_ouvert = "litige_ouvert"
    echec_paiement = "echec_paiement"


class RoleNotificationPaiement(StrEnum):
    tous = "tous"
    admin = "admin"


class TypeModeleEmailPaiement(StrEnum):
    lien_paiement = "lien_paiement"
    preautorisation = "preautorisation"
    relance_paiement = "relance_paiement"
    confirmation_paiement = "confirmation_paiement"


class FournisseurWhatsApp(StrEnum):
    dualhook = "dualhook"
    meta_cloud = "meta_cloud"


class StatutConfigurationWhatsApp(StrEnum):
    inactif = "inactif"
    actif = "actif"
    erreur = "erreur"


class DirectionMessageWhatsApp(StrEnum):
    entrant = "entrant"
    sortant_pms = "sortant_pms"
    sortant_telephone = "sortant_telephone"


class StatutLivraisonWhatsApp(StrEnum):
    recu = "recu"
    en_attente = "en_attente"
    envoye = "envoye"
    distribue = "distribue"
    lu = "lu"
    echoue = "echoue"


class CategorieProduit(StrEnum):
    petit_dejeuner = "petit_dejeuner"
    bar_restaurant = "bar_restaurant"
    parking = "parking"
    spa = "spa"
    divers = "divers"


LIBELLES_CATEGORIE_PRODUIT: dict[CategorieProduit, str] = {
    CategorieProduit.petit_dejeuner: "Petit-déjeuner",
    CategorieProduit.bar_restaurant: "Bar & Restaurant",
    CategorieProduit.parking: "Parking",
    CategorieProduit.spa: "Spa & Bien-être",
    CategorieProduit.divers: "Divers",
}


class ImportanceEvenement(StrEnum):
    bloquant = "bloquant"
    attention = "attention"
    informative = "informative"


LIBELLES_IMPORTANCE: dict[ImportanceEvenement, str] = {
    ImportanceEvenement.bloquant: "Bloquant",
    ImportanceEvenement.attention: "Attention",
    ImportanceEvenement.informative: "Informative",
}

COULEURS_IMPORTANCE_PAR_DEFAUT: dict[str, str] = {
    ImportanceEvenement.bloquant.value: "#fecaca",
    ImportanceEvenement.attention.value: "#fde68a",
    ImportanceEvenement.informative.value: "#bfdbfe",
}

RANG_IMPORTANCE: dict[ImportanceEvenement, int] = {
    ImportanceEvenement.bloquant: 0,
    ImportanceEvenement.attention: 1,
    ImportanceEvenement.informative: 2,
}


class LiaisonWubook(StrEnum):
    aucune = "aucune"
    cle_api = "cle_api"
    compte_adherent = "compte_adherent"


class Hotel(SQLModel, table=True):
    __tablename__ = "hotel"

    id: int | None = Field(default=None, primary_key=True)
    uuid: str = Field(default_factory=lambda: str(uuid4()), max_length=36, unique=True, index=True)
    slug: str = Field(max_length=80, unique=True, index=True)
    nom: str
    actif: bool = Field(default=True, sa_column_kwargs={"server_default": sa.true()})
    api_active: bool = Field(default=False, sa_column_kwargs={"server_default": sa.false()})
    est_template: bool = Field(default=False, sa_column_kwargs={"server_default": sa.false()})
    date_reference_template: date | None = None
    timezone: str = Field(default="Europe/Paris", sa_column_kwargs={"server_default": sa.text("'Europe/Paris'")})
    devise: str = Field(default="EUR", max_length=3, sa_column_kwargs={"server_default": sa.text("'EUR'")})
    taxe_sejour_centimes: int = Field(default=200, sa_column_kwargs={"server_default": sa.text("200")})
    wubook_liaison: LiaisonWubook = Field(
        default=LiaisonWubook.aucune,
        sa_type=AutoString,
        sa_column_kwargs={"server_default": sa.text("'aucune'")},
    )
    wubook_lcode: str | None = None
    wubook_token_chiffre: str | None = None
    wubook_acode: str | None = None
    wubook_mot_de_passe_chiffre: str | None = None
    wubook_plan_tarifaire_id: int = Field(default=0, sa_column_kwargs={"server_default": sa.text("0")})
    wubook_sync_auto: bool = Field(default=False, sa_column_kwargs={"server_default": sa.false()})
    wubook_sync_delai_secondes: int = Field(default=600, sa_column_kwargs={"server_default": sa.text("600")})
    wubook_sync_delai_max_secondes: int = Field(default=600, sa_column_kwargs={"server_default": sa.text("600")})
    wubook_sync_horizon_jours: int = Field(default=365, sa_column_kwargs={"server_default": sa.text("365")})
    # Dernière lecture complète des chambres, plans tarifaires et prix sur WuBook.
    wubook_tarifs_lus_le: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    # Dernière lecture complète des plans et valeurs de restrictions sur WuBook.
    wubook_restrictions_lues_le: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    # Dernière lecture des chambres réelles et virtuelles sur WuBook.
    wubook_chambres_lues_le: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    cree_le: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_type=DateTime(timezone=True),
        sa_column_kwargs={"server_default": text("CURRENT_TIMESTAMP")},
    )

    adhesions: list["UtilisateurHotel"] = Relationship(back_populates="hotel", sa_relationship_kwargs=_LA_BASE_DECIDE)


class ConfigurationWubookPlateforme(SQLModel, table=True):
    """Table globale d'une seule ligne : clé du compte administrateur WuBook, commun à tous les hôtels (sans RLS)."""

    __tablename__ = "configuration_wubook_plateforme"
    __table_args__ = (CheckConstraint("id = 1", name="ligne_unique"),)

    id: int = Field(default=1, primary_key=True, sa_column_kwargs={"autoincrement": False})
    cle_chiffree: str
    modifie_le: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_type=DateTime(timezone=True),
        sa_column_kwargs={"server_default": text("CURRENT_TIMESTAMP")},
    )


class ConfigurationAbonnementPlateforme(SQLModel, table=True):
    """Table globale d'une seule ligne : compte Stancer et identité du vendeur de la plateforme (sans RLS)."""

    __tablename__ = "configuration_abonnement_plateforme"
    __table_args__ = (CheckConstraint("id = 1", name="ligne_unique"),)

    id: int = Field(default=1, primary_key=True, sa_column_kwargs={"autoincrement": False})
    cle_stancer_chiffree: str | None = None
    mode_stancer: ModeEnvironnementPaiement | None = Field(default=None, sa_type=AutoString)
    compte_stancer: str | None = None
    cle_modifiee_le: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    denomination: str | None = None
    forme_juridique: str | None = None
    capital: str | None = None
    adresse: str | None = None
    siren: str | None = None
    immatriculation: str | None = None
    numero_tva: str | None = None
    email: str | None = None
    telephone: str | None = None
    dernier_numero_production: int = Field(default=0, sa_column_kwargs={"server_default": sa.text("0")})
    dernier_numero_test: int = Field(default=0, sa_column_kwargs={"server_default": sa.text("0")})
    modifie_le: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_type=DateTime(timezone=True),
        sa_column_kwargs={"server_default": text("CURRENT_TIMESTAMP")},
    )


class User(SQLModel, table=True):
    __tablename__ = "utilisateur"

    id: int | None = Field(default=None, primary_key=True)
    email: str = Field(index=True, unique=True)
    nom: str
    password_hash: str
    cree_le: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_type=DateTime(timezone=True),
        sa_column_kwargs={"server_default": text("CURRENT_TIMESTAMP")},
    )
    actif: bool = Field(default=True, sa_column_kwargs={"server_default": sa.true()})
    est_super_admin: bool = Field(default=False, sa_column_kwargs={"server_default": sa.false()})
    version_session: int = Field(default=0, sa_column_kwargs={"server_default": sa.text("0")})

    adhesions: list["UtilisateurHotel"] = Relationship(back_populates="user", sa_relationship_kwargs=_LA_BASE_DECIDE)
    historiques: list["Historique"] = Relationship(back_populates="user", sa_relationship_kwargs=_LA_BASE_DECIDE)


Utilisateur = User


class ReinitialisationMotDePasse(SQLModel, table=True):
    __tablename__ = "reinitialisation_mot_de_passe"

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="utilisateur.id", ondelete="CASCADE", index=True)
    token_hash: str = Field(max_length=64, unique=True, index=True)
    cree_le: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_type=DateTime(timezone=True),
        sa_column_kwargs={"server_default": text("CURRENT_TIMESTAMP")},
    )
    expire_le: datetime = Field(sa_type=DateTime(timezone=True), index=True)
    utilise_le: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    revoque_le: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    initie_par_user_id: int | None = Field(default=None, foreign_key="utilisateur.id", ondelete="SET NULL")
    origine: str = Field(
        default="demande_utilisateur",
        max_length=32,
        sa_column_kwargs={"server_default": sa.text("'demande_utilisateur'")},
    )


class InscriptionEnAttente(SQLModel, table=True):
    __tablename__ = "inscription_en_attente"

    id: int | None = Field(default=None, primary_key=True)
    email: str = Field(max_length=254, index=True, unique=True)
    nom: str
    nom_hotel: str
    password_hash: str
    token_hash: str = Field(max_length=64, unique=True, index=True)
    cree_le: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_type=DateTime(timezone=True),
        sa_column_kwargs={"server_default": text("CURRENT_TIMESTAMP")},
    )
    expire_le: datetime = Field(sa_type=DateTime(timezone=True), index=True)


class UtilisateurHotel(SQLModel, table=True):
    __tablename__ = "utilisateur_hotel"

    user_id: int = Field(foreign_key="utilisateur.id", ondelete="CASCADE", primary_key=True)
    hotel_id: int = Field(foreign_key="hotel.id", ondelete="CASCADE", primary_key=True, index=True)
    est_admin: bool = Field(default=False, sa_column_kwargs={"server_default": sa.false()})
    actif: bool = Field(default=True, sa_column_kwargs={"server_default": sa.true()})
    code_pin_hash: str | None = None
    cree_le: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_type=DateTime(timezone=True),
        sa_column_kwargs={"server_default": text("CURRENT_TIMESTAMP")},
    )

    user: User = Relationship(back_populates="adhesions")
    hotel: Hotel = Relationship(back_populates="adhesions")


class Client(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    hotel_id: int | None = champ_hotel_id()
    nom: str = Field(index=True)
    pays: str | None = None
    telephone: str | None = None
    email: str | None = None
    adresse: str | None = None
    notes: str | None = None
    cree_le: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_type=DateTime(timezone=True),
        sa_column_kwargs={"server_default": text("CURRENT_TIMESTAMP")},
    )

    reservations: list["Reservation"] = Relationship(back_populates="client", sa_relationship_kwargs=_LA_BASE_DECIDE)


class NatureHebergement(StrEnum):
    """Nature d'un type de chambre, dans l'ordre des identifiants `rtype` du Channel Manager (1 à 9)."""

    chambre = "chambre"
    appartement = "appartement"
    lit = "lit"
    unite = "unite"
    bungalow = "bungalow"
    tente = "tente"
    villa = "villa"
    chalet = "chalet"
    camping_car = "camping_car"


class TypeChambre(SQLModel, table=True):
    __tablename__ = "type_chambre"
    __table_args__ = (
        UniqueConstraint("hotel_id", "libelle", name="uq_type_chambre_hotel_libelle"),
        Index("uq_type_chambre_hotel_nom_raccourci", "hotel_id", "nom_raccourci", unique=True),
    )

    id: int | None = Field(default=None, primary_key=True)
    hotel_id: int | None = champ_hotel_id()
    wubook_id: int | None = None
    libelle: str
    description: str = Field(default="", sa_column_kwargs={"server_default": sa.text("''")})
    disponibilite: int = Field(default=0, sa_column_kwargs={"server_default": sa.text("0")})
    nom_raccourci: str | None = Field(default=None, max_length=4)
    prix_defaut: float = Field(default=0, sa_column_kwargs={"server_default": sa.text("0")})
    prix_mini: float = Field(default=0, sa_column_kwargs={"server_default": sa.text("0")})
    channel_manager_uniquement: bool = Field(default=False, sa_column_kwargs={"server_default": sa.false()})
    # Les champs optionnels vides (ici et sur ChambreVirtuelle) signifient « jamais renseigné ici ».
    capacite: int | None = None
    prix_maxi: float | None = None
    nature: NatureHebergement | None = Field(default=None, sa_type=AutoString)
    a_supprimer: bool = Field(default=False, sa_column_kwargs={"server_default": sa.false()})
    etat_reference: dict | None = Field(default=None, sa_type=JSONB(none_as_null=True))

    chambres: list["Chambre"] = Relationship(back_populates="type_de_chambre", sa_relationship_kwargs=_LA_BASE_DECIDE)
    chambres_virtuelles: list["ChambreVirtuelle"] = Relationship(
        back_populates="type_de_chambre", sa_relationship_kwargs=_LA_BASE_DECIDE
    )


class PhotoTypeChambre(SQLModel, table=True):
    """Photo d'un type de chambre ; la première par position est la photo principale."""

    __tablename__ = "photo_type_chambre"

    id: int | None = Field(default=None, primary_key=True)
    hotel_id: int | None = champ_hotel_id()
    uuid: str = Field(default_factory=lambda: str(uuid4()), max_length=36, unique=True, index=True)
    type_chambre_id: int = Field(foreign_key="type_chambre.id", ondelete="CASCADE", index=True)
    position: int = Field(default=0, sa_column_kwargs={"server_default": sa.text("0")})
    cle_stockage: str
    nom_fichier: str
    type_mime: str
    taille_octets: int
    cree_le: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_type=DateTime(timezone=True),
        sa_column_kwargs={"server_default": text("CURRENT_TIMESTAMP")},
    )


class ChambreChambreVirtuelle(SQLModel, table=True):
    __tablename__ = "chambre_chambre_virtuelle"

    hotel_id: int | None = champ_hotel_id()
    chambre_id: int = Field(foreign_key="chambre.id", ondelete="CASCADE", primary_key=True)
    chambre_virtuelle_id: int = Field(
        foreign_key="chambre_virtuelle.id", ondelete="CASCADE", primary_key=True, index=True
    )


class ChambreVirtuelle(SQLModel, table=True):
    __tablename__ = "chambre_virtuelle"
    __table_args__ = (UniqueConstraint("hotel_id", "nom_raccourci", name="uq_chambre_virtuelle_hotel_nom_raccourci"),)

    id: int | None = Field(default=None, primary_key=True)
    hotel_id: int | None = champ_hotel_id()
    wubook_id: int | None = None
    type_chambre_id: int = Field(foreign_key="type_chambre.id", ondelete="RESTRICT", index=True)
    description: str = Field(default="", sa_column_kwargs={"server_default": sa.text("''")})
    nom_raccourci: str = Field(max_length=4)
    prix_defaut: float
    prix_mini: float
    nom: str | None = None
    capacite: int | None = None
    enfants: int | None = None
    baisse_disponibilite: int | None = None
    prix_maxi: float | None = None
    channel_manager_uniquement: bool | None = None
    a_supprimer: bool = Field(default=False, sa_column_kwargs={"server_default": sa.false()})
    etat_reference: dict | None = Field(default=None, sa_type=JSONB(none_as_null=True))

    type_de_chambre: TypeChambre = Relationship(back_populates="chambres_virtuelles")
    chambres: list["Chambre"] = Relationship(
        back_populates="chambres_virtuelles",
        link_model=ChambreChambreVirtuelle,
        sa_relationship_kwargs={"passive_deletes": True},
    )


class OccupationChambre(SQLModel, table=True):
    __tablename__ = "occupation_chambre"
    __table_args__ = (UniqueConstraint("hotel_id", "nombre_personnes", "type_lits", name="uq_occupation_hotel_lits"),)

    id: int | None = Field(default=None, primary_key=True)
    hotel_id: int | None = champ_hotel_id()
    nombre_personnes: int
    type_lits: str

    chambres: list["Chambre"] = Relationship(back_populates="occupation", sa_relationship_kwargs=_LA_BASE_DECIDE)


class EvenementChambre(SQLModel, table=True):
    __tablename__ = "evenement_chambre"

    hotel_id: int | None = champ_hotel_id()
    evenement_id: int = Field(foreign_key="evenement.id", ondelete="CASCADE", primary_key=True)
    chambre_id: int = Field(foreign_key="chambre.id", ondelete="CASCADE", primary_key=True, index=True)


class Chambre(SQLModel, table=True):
    __table_args__ = (UniqueConstraint("hotel_id", "nom", name="uq_chambre_hotel_nom"),)

    id: int | None = Field(default=None, primary_key=True)
    hotel_id: int | None = champ_hotel_id()
    nom: str
    position: int
    etage: int = Field(default=0, sa_column_kwargs={"server_default": sa.text("0")})
    etat: EtatChambre = Field(default=EtatChambre.non_pret, sa_type=AutoString)
    non_vendable: bool = Field(default=False, sa_column_kwargs={"server_default": sa.false()})
    type_chambre_id: int | None = Field(default=None, foreign_key="type_chambre.id", ondelete="RESTRICT", index=True)
    occupation_chambre_id: int | None = Field(
        default=None, foreign_key="occupation_chambre.id", ondelete="RESTRICT", index=True
    )

    type_de_chambre: TypeChambre | None = Relationship(back_populates="chambres")
    occupation: OccupationChambre | None = Relationship(back_populates="chambres")
    chambres_virtuelles: list["ChambreVirtuelle"] = Relationship(
        back_populates="chambres",
        link_model=ChambreChambreVirtuelle,
        sa_relationship_kwargs={"passive_deletes": True},
    )
    sejours: list["Sejour"] = Relationship(back_populates="chambre", sa_relationship_kwargs=_LA_BASE_DECIDE)
    evenements: list["Evenement"] = Relationship(
        back_populates="chambres",
        link_model=EvenementChambre,
        sa_relationship_kwargs={"passive_deletes": True},
    )


class CouleurImportance(SQLModel, table=True):
    __tablename__ = "couleur_importance"

    hotel_id: int | None = champ_hotel_id(primary_key=True)
    code: ImportanceEvenement = Field(primary_key=True, sa_type=AutoString)
    couleur: str
    libelle: str | None = None


class Evenement(SQLModel, table=True):
    __tablename__ = "evenement"
    __table_args__ = (
        Index("ix_evenement_hotel_date_fin_debut", "hotel_id", "date_fin", "date_debut"),
    )

    id: int | None = Field(default=None, primary_key=True)
    hotel_id: int | None = champ_hotel_id()
    date_debut: date = Field(index=True)
    date_fin: date = Field(index=True)
    importance: ImportanceEvenement = Field(sa_type=AutoString)
    note: str = Field(default="", sa_column_kwargs={"server_default": sa.text("''")})
    bloquer_reservations: bool = Field(default=False, sa_column_kwargs={"server_default": sa.false()})
    toutes_chambres: bool = Field(default=False, sa_column_kwargs={"server_default": sa.false()})
    cree_le: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_type=DateTime(timezone=True),
        sa_column_kwargs={"server_default": text("CURRENT_TIMESTAMP")},
    )

    chambres: list["Chambre"] = Relationship(
        back_populates="evenements",
        link_model=EvenementChambre,
        sa_relationship_kwargs={"passive_deletes": True},
    )


class TypeTache(StrEnum):
    ponctuelle = "ponctuelle"
    reguliere = "reguliere"


class TacheReception(SQLModel, table=True):
    """Tâche à cocher par la réception, une seule fois ou certains jours de la semaine."""

    __tablename__ = "tache_reception"

    id: int | None = Field(default=None, primary_key=True)
    hotel_id: int | None = champ_hotel_id()
    libelle: str = Field(max_length=200)
    type_tache: TypeTache = Field(sa_type=AutoString)
    # Ponctuelle : jour prévu. Régulière : premier jour où la tâche apparaît.
    date_debut: date
    # Régulière : jours concernés, de 0 (lundi) à 6 (dimanche). Ponctuelle : liste vide.
    jours_semaine: list[int] = Field(
        default_factory=list, sa_type=JSONB, nullable=False, sa_column_kwargs={"server_default": text("'[]'")}
    )
    cree_le: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_type=DateTime(timezone=True),
        sa_column_kwargs={"server_default": text("CURRENT_TIMESTAMP")},
    )


class RealisationTache(SQLModel, table=True):
    """Tâche cochée : une ligne par jour pour une régulière, une seule pour une ponctuelle."""

    __tablename__ = "realisation_tache"
    __table_args__ = (UniqueConstraint("tache_id", "jour", name="uq_realisation_tache_tache_jour"),)

    id: int | None = Field(default=None, primary_key=True)
    hotel_id: int | None = champ_hotel_id()
    tache_id: int = Field(foreign_key="tache_reception.id", ondelete="CASCADE")
    jour: date = Field(index=True)
    fait_le: datetime = Field(default_factory=lambda: datetime.now(UTC), sa_type=DateTime(timezone=True))
    user_id: int | None = Field(default=None, foreign_key="utilisateur.id", ondelete="SET NULL")


class TypePlanTarifaire(StrEnum):
    journalier = "journalier"
    virtuel = "virtuel"
    intensif = "intensif"


class ChambreTarif(SQLModel, table=True):
    """Chambre réelle ou virtuelle lue sur WuBook : colonne du tableau des prix et dernière définition connue."""

    __tablename__ = "chambre_tarif"
    __table_args__ = (UniqueConstraint("hotel_id", "wubook_id", name="uq_chambre_tarif_hotel_wubook_id"),)

    id: int | None = Field(default=None, primary_key=True)
    hotel_id: int | None = champ_hotel_id()
    wubook_id: int
    nom: str
    # Chambre virtuelle : chambre réelle dont elle partage la disponibilité.
    parent_wubook_id: int | None = None
    # Chambre dont WuBook dérive lui-même le prix : l'API ne permet pas de le modifier.
    ancrage_wubook_id: int | None = None
    prix_mini_centimes: int = Field(default=0, sa_column_kwargs={"server_default": sa.text("0")})
    prix_maxi_centimes: int = Field(default=0, sa_column_kwargs={"server_default": sa.text("0")})
    position: int = Field(default=0, sa_column_kwargs={"server_default": sa.text("0")})
    definition: dict | None = Field(default=None, sa_type=JSONB(none_as_null=True))


class PlanTarifaire(SQLModel, table=True):
    """Plan tarifaire géré ici et comparé à WuBook.

    `etat_wubook` est le nom et la variation lus sur le serveur, `etat_reference` ceux de la dernière égalité :
    leur comparaison dit de quel côté vient une différence.
    """

    __tablename__ = "plan_tarifaire"
    __table_args__ = (UniqueConstraint("hotel_id", "wubook_id", name="uq_plan_tarifaire_hotel_wubook_id"),)

    id: int | None = Field(default=None, primary_key=True)
    hotel_id: int | None = champ_hotel_id()
    # Vide tant que le plan n'existe pas sur WuBook. 0 : la parité, présente sur tous les comptes.
    wubook_id: int | None = None
    nom: str
    type_plan: TypePlanTarifaire = Field(sa_type=AutoString)
    # Plan virtuel : plan dont il dérive et variation en centièmes d'euro ou de pour cent.
    parent_id: int | None = Field(default=None, foreign_key="plan_tarifaire.id", ondelete="CASCADE", index=True)
    variation: int | None = None
    variation_pourcent: bool = Field(default=False, sa_column_kwargs={"server_default": sa.false()})
    a_supprimer: bool = Field(default=False, sa_column_kwargs={"server_default": sa.false()})
    etat_reference: dict | None = Field(default=None, sa_type=JSONB(none_as_null=True))
    etat_wubook: dict | None = Field(default=None, sa_type=JSONB(none_as_null=True))


class PrixJournalier(SQLModel, table=True):
    """Prix d'une chambre pour une nuit dans un plan journalier : ici, sur WuBook, et à la dernière égalité."""

    __tablename__ = "prix_journalier"

    plan_id: int = Field(foreign_key="plan_tarifaire.id", ondelete="CASCADE", primary_key=True)
    chambre_id: int = Field(foreign_key="chambre_tarif.id", ondelete="CASCADE", primary_key=True, index=True)
    jour: date = Field(primary_key=True)
    hotel_id: int | None = champ_hotel_id()
    prix_centimes: int
    prix_reference_centimes: int | None = None
    prix_wubook_centimes: int | None = None
    # Prix saisi à la main alors que la chambre suit une variation.
    exception: bool = Field(default=False, sa_column_kwargs={"server_default": sa.false()})


class VariationChambre(SQLModel, table=True):
    """Règle locale « cette chambre vaut une autre chambre plus ou moins une variation », pour un plan journalier."""

    __tablename__ = "variation_chambre"

    plan_id: int = Field(foreign_key="plan_tarifaire.id", ondelete="CASCADE", primary_key=True)
    chambre_id: int = Field(foreign_key="chambre_tarif.id", ondelete="CASCADE", primary_key=True, index=True)
    hotel_id: int | None = champ_hotel_id()
    reference_id: int = Field(foreign_key="chambre_tarif.id", ondelete="CASCADE", index=True)
    variation: int
    variation_pourcent: bool = Field(default=False, sa_column_kwargs={"server_default": sa.false()})


class TypePlanRestriction(StrEnum):
    journalier = "journalier"
    fixe = "fixe"


@dataclass(frozen=True, slots=True)
class Restrictions:
    """Restrictions de vente sur une nuit ou un plan fixe (0 / False = aucune restriction)."""

    sejour_mini: int = 0
    sejour_mini_arrivee: int = 0
    sejour_maxi: int = 0
    sejour_maxi_arrivee: int = 0
    ferme: bool = False
    ferme_arrivee: bool = False
    ferme_depart: bool = False

    def __bool__(self) -> bool:
        return bool(
            self.sejour_mini
            or self.sejour_mini_arrivee
            or self.sejour_maxi
            or self.sejour_maxi_arrivee
            or self.ferme
            or self.ferme_arrivee
            or self.ferme_depart
        )

    def vers_json(self) -> dict[str, int | bool]:
        resultat: dict[str, int | bool] = {}
        for champ in ("sejour_mini", "sejour_mini_arrivee", "sejour_maxi", "sejour_maxi_arrivee"):
            valeur = getattr(self, champ)
            if valeur:
                resultat[champ] = int(valeur)
        for champ in ("ferme", "ferme_arrivee", "ferme_depart"):
            if getattr(self, champ):
                resultat[champ] = True
        return resultat

    @classmethod
    def depuis_json(cls, brut: Mapping[str, Any] | None) -> "Restrictions":
        if not brut:
            return cls()
        return cls(
            sejour_mini=int(brut.get("sejour_mini") or 0),
            sejour_mini_arrivee=int(brut.get("sejour_mini_arrivee") or 0),
            sejour_maxi=int(brut.get("sejour_maxi") or 0),
            sejour_maxi_arrivee=int(brut.get("sejour_maxi_arrivee") or 0),
            ferme=bool(brut.get("ferme")),
            ferme_arrivee=bool(brut.get("ferme_arrivee")),
            ferme_depart=bool(brut.get("ferme_depart")),
        )


class PlanRestriction(SQLModel, table=True):
    """Plan de restrictions géré ici et comparé à WuBook."""

    __tablename__ = "plan_restriction"
    __table_args__ = (UniqueConstraint("hotel_id", "wubook_id", name="uq_plan_restriction_hotel_wubook_id"),)

    id: int | None = Field(default=None, primary_key=True)
    hotel_id: int | None = champ_hotel_id()
    # Vide tant que le plan n'existe pas sur WuBook. 0 : les restrictions standard.
    wubook_id: int | None = None
    nom: str
    type_plan: TypePlanRestriction = Field(sa_type=AutoString)
    # Plan fixe : règles JSONB ({} ou plus). Plan journalier : NULL.
    regles: dict | None = Field(default=None, sa_type=JSONB(none_as_null=True))
    a_supprimer: bool = Field(default=False, sa_column_kwargs={"server_default": sa.false()})
    etat_reference: dict | None = Field(default=None, sa_type=JSONB(none_as_null=True))
    etat_wubook: dict | None = Field(default=None, sa_type=JSONB(none_as_null=True))


class RestrictionJournaliere(SQLModel, table=True):
    """Restrictions d'une chambre pour une nuit dans un plan journalier : ici, sur WuBook, et à la dernière égalité."""

    __tablename__ = "restriction_journaliere"

    plan_id: int = Field(foreign_key="plan_restriction.id", ondelete="CASCADE", primary_key=True)
    chambre_id: int = Field(foreign_key="chambre_tarif.id", ondelete="CASCADE", primary_key=True, index=True)
    jour: date = Field(primary_key=True)
    hotel_id: int | None = champ_hotel_id()
    valeurs: dict = Field(
        default_factory=dict,
        sa_type=JSONB,
        nullable=False,
        sa_column_kwargs={"server_default": text("'{}'::jsonb")},
    )
    valeurs_reference: dict | None = Field(default=None, sa_type=JSONB(none_as_null=True))
    valeurs_wubook: dict | None = Field(default=None, sa_type=JSONB(none_as_null=True))


class Reservation(SQLModel, table=True):
    __table_args__ = (Index("uq_reservation_hotel_rcode", "hotel_id", "rcode", unique=True),)

    id: int | None = Field(default=None, primary_key=True)
    hotel_id: int | None = champ_hotel_id()
    uuid: str = Field(default_factory=lambda: str(uuid4()), max_length=36, unique=True, index=True)
    client_id: int | None = Field(default=None, foreign_key="client.id", index=True)
    rcode: int | None = None
    statut: StatutReservation = Field(default=StatutReservation.confirmee, sa_type=AutoString)
    date_creation: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_type=DateTime(timezone=True),
        sa_column_kwargs={"server_default": text("CURRENT_TIMESTAMP")},
    )
    partenaire: str | None = None
    numero_reservation_partenaire: str | None = None
    nom_occupant: str | None = None
    telephone_occupant: str | None = None
    email_occupant: str | None = None
    heure_check_in: str | None = None
    heure_check_out: str | None = None
    date_facture: date | None = None
    numero_facture: int | None = None
    notes: str | None = None
    notes_internes: str | None = None
    notes_informatiques: str | None = None
    notes_facturation: str | None = None
    facturation: str | None = None
    annulee_le: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    motif_annulation: str | None = None

    client: Client | None = Relationship(back_populates="reservations")
    sejours: list["Sejour"] = Relationship(back_populates="reservation", sa_relationship_kwargs=_LA_BASE_DECIDE)
    consommations: list["Consommation"] = Relationship(
        back_populates="reservation", sa_relationship_kwargs=_LA_BASE_DECIDE
    )
    reglements: list["Reglement"] = Relationship(back_populates="reservation", sa_relationship_kwargs=_LA_BASE_DECIDE)
    historiques: list["Historique"] = Relationship(back_populates="reservation", sa_relationship_kwargs=_LA_BASE_DECIDE)
    factures: list["Facture"] = Relationship(back_populates="reservation", sa_relationship_kwargs=_LA_BASE_DECIDE)


class ReservationInternetIgnoree(SQLModel, table=True):
    __tablename__ = "reservation_internet_ignoree"

    hotel_id: int | None = champ_hotel_id(primary_key=True)
    rcode: int = Field(primary_key=True)
    statut: str = Field(primary_key=True)


class AnnulationInternetTraitee(SQLModel, table=True):
    __tablename__ = "annulation_internet_traitee"

    hotel_id: int | None = champ_hotel_id(primary_key=True)
    rcode: int = Field(primary_key=True)
    confirmee: bool = Field(default=False, sa_column_kwargs={"server_default": sa.false()})


class Facture(SQLModel, table=True):
    __tablename__ = "facture"
    __table_args__ = (
        UniqueConstraint("hotel_id", "numero", name="uq_facture_hotel_numero"),
        UniqueConstraint("hotel_id", "cle_idempotence", name="uq_facture_hotel_cle_idempotence"),
        Index(
            "uq_facture_hotel_remplace",
            "hotel_id",
            "remplace_id",
            unique=True,
            postgresql_where=text("remplace_id IS NOT NULL"),
        ),
        Index(
            "uq_facture_hotel_annule_facture",
            "hotel_id",
            "annule_facture_id",
            unique=True,
            postgresql_where=text("annule_facture_id IS NOT NULL"),
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    hotel_id: int | None = champ_hotel_id()
    uuid: str = Field(default_factory=lambda: str(uuid4()), max_length=36, unique=True, index=True)
    reservation_id: int = Field(foreign_key="reservation.id", ondelete="RESTRICT", index=True)
    numero: int
    cle_idempotence: str
    courante: bool = Field(default=True, sa_column_kwargs={"server_default": sa.true()})
    type_facture: TypeFacture = Field(
        default=TypeFacture.facture,
        sa_type=AutoString,
        sa_column_kwargs={"server_default": sa.text("'facture'")},
    )
    remplace_id: int | None = Field(default=None, foreign_key="facture.id", ondelete="RESTRICT")
    annule_facture_id: int | None = Field(default=None, foreign_key="facture.id", ondelete="RESTRICT")
    annule_facture_numero: int | None = None
    annule_facture_date: date | None = None
    date_emission: date
    date_prestation: date | None = None
    date_echeance: date
    nom_facture: str
    destinataire_type: TypeDestinataire = Field(sa_type=AutoString)
    destinataire_nom: str
    destinataire_adresse: str
    destinataire_email: str | None = None
    destinataire_adresse_facturation: str | None = None
    destinataire_siren: str | None = None
    destinataire_tva: str | None = None
    reference_commande: str | None = None
    sejour_reference: str | None = None
    sejour_periode: str | None = None
    hotel_nom_commercial: str | None = None
    hotel_denomination: str | None = None
    hotel_forme_juridique: FormeJuridique | None = Field(default=None, sa_type=AutoString)
    hotel_capital_centimes: int | None = None
    hotel_adresse_siege: str | None = None
    hotel_adresse_facturation: str | None = None
    hotel_siren: str | None = None
    hotel_siret: str | None = None
    hotel_immatriculation: str | None = None
    hotel_numero_tva: str | None = None
    hotel_regime_tva: RegimeTVA | None = Field(default=None, sa_type=AutoString)
    hotel_taux_hebergement_pour_mille: int
    hotel_delai_paiement_jours: int
    hotel_conditions_paiement: str | None = None
    hotel_escompte: str | None = None
    hotel_penalites: str | None = None
    hotel_informations_supplementaires: str | None = None
    taxe_sejour_centimes: int
    total_ht_centimes: int
    total_tva_centimes: int
    total_prestations_ttc_centimes: int
    total_a_payer_centimes: int
    montant_regle_centimes: int
    solde_centimes: int
    remplace_numero: int | None = None
    remplace_date: date | None = None
    pdf_chemin: str | None = None
    pdf_empreinte: str | None = None

    reservation: Reservation = Relationship(back_populates="factures")
    lignes: list["LigneFacture"] = Relationship(back_populates="facture", sa_relationship_kwargs=_LA_BASE_DECIDE)
    ventilations: list["VentilationTVA"] = Relationship(
        back_populates="facture", sa_relationship_kwargs=_LA_BASE_DECIDE
    )
    reglements_figes: list["ReglementFacture"] = Relationship(
        back_populates="facture", sa_relationship_kwargs=_LA_BASE_DECIDE
    )
    sejours: list["Sejour"] = Relationship(back_populates="facture", sa_relationship_kwargs=_LA_BASE_DECIDE)
    taxes_sejour: list["SejourTaxeSejour"] = Relationship(
        back_populates="facture", sa_relationship_kwargs=_LA_BASE_DECIDE
    )
    consommations: list["Consommation"] = Relationship(back_populates="facture", sa_relationship_kwargs=_LA_BASE_DECIDE)
    reglements: list["Reglement"] = Relationship(back_populates="facture", sa_relationship_kwargs=_LA_BASE_DECIDE)


class SejourEtiquette(SQLModel, table=True):
    __tablename__ = "sejour_etiquette"

    hotel_id: int | None = champ_hotel_id()
    sejour_id: int = Field(foreign_key="sejour.id", ondelete="CASCADE", primary_key=True)
    etiquette_id: int = Field(foreign_key="etiquette.id", ondelete="CASCADE", primary_key=True, index=True)


class Etiquette(SQLModel, table=True):
    __tablename__ = "etiquette"
    __table_args__ = (UniqueConstraint("hotel_id", "nom", name="uq_etiquette_hotel_nom"),)

    id: int | None = Field(default=None, primary_key=True)
    hotel_id: int | None = champ_hotel_id()
    nom: str
    couleur: str

    sejours: list["Sejour"] = Relationship(
        back_populates="etiquettes",
        link_model=SejourEtiquette,
        sa_relationship_kwargs={"passive_deletes": True},
    )


class Sejour(SQLModel, table=True):
    __table_args__ = (
        Index("ix_sejour_hotel_dates", "hotel_id", "date_debut", "date_fin"),
        Index("ix_sejour_hotel_date_fin_debut", "hotel_id", "date_fin", "date_debut"),
        Index("ix_sejour_hotel_chambre_dates", "hotel_id", "chambre_id", "date_debut", "date_fin"),
    )

    id: int | None = Field(default=None, primary_key=True)
    hotel_id: int | None = champ_hotel_id()
    reservation_id: int = Field(foreign_key="reservation.id", index=True)
    chambre_id: int = Field(foreign_key="chambre.id", index=True)
    type_chambre_id: int | None = Field(default=None, foreign_key="type_chambre.id", ondelete="RESTRICT", index=True)
    date_debut: date
    date_fin: date
    nom_client: str | None = None
    adultes: int = Field(default=1, sa_column_kwargs={"server_default": sa.text("1")})
    enfants: int = Field(default=0, sa_column_kwargs={"server_default": sa.text("0")})
    prix_nuit_centimes: int = Field(default=0, sa_column_kwargs={"server_default": sa.text("0")})
    montant_total_centimes: int | None = None
    arrive: bool = Field(default=False, sa_column_kwargs={"server_default": sa.false()})
    facture_id: int | None = Field(default=None, foreign_key="facture.id", ondelete="RESTRICT", index=True)

    reservation: Reservation = Relationship(back_populates="sejours")
    chambre: Chambre = Relationship(back_populates="sejours")
    type_de_chambre: TypeChambre | None = Relationship()
    facture: Facture | None = Relationship(back_populates="sejours")
    etiquettes: list["Etiquette"] = Relationship(
        back_populates="sejours",
        link_model=SejourEtiquette,
        sa_relationship_kwargs={"passive_deletes": True},
    )
    taxes_sejour: list["SejourTaxeSejour"] = Relationship(
        back_populates="sejour", sa_relationship_kwargs=_LA_BASE_DECIDE
    )


class TaxeSejour(SQLModel, table=True):
    """Catalogue des tarifs de taxe de séjour."""

    __tablename__ = "taxe_sejour"
    __table_args__ = (
        UniqueConstraint("hotel_id", "nom", name="uq_taxe_sejour_hotel_nom"),
        Index("uq_taxe_sejour_hotel_wubook_addon_id", "hotel_id", "wubook_addon_id", unique=True),
    )

    id: int | None = Field(default=None, primary_key=True)
    hotel_id: int | None = champ_hotel_id()
    nom: str
    prix_unitaire_centimes: int = Field(default=0, sa_column_kwargs={"server_default": sa.text("0")})
    mode_calcul: ModeCalculTaxeSejour = Field(
        default=ModeCalculTaxeSejour.par_adulte_et_nuit,
        sa_type=AutoString,
        sa_column_kwargs={"server_default": sa.text("'par_adulte_et_nuit'")},
    )
    date_debut_validite: date | None = None
    date_fin_validite: date | None = None
    par_defaut: bool = Field(default=False, sa_column_kwargs={"server_default": sa.false()})
    actif: bool = Field(default=True, sa_column_kwargs={"server_default": sa.true()})
    wubook_addon_id: int | None = None

    lignes_sejour: list["SejourTaxeSejour"] = Relationship(
        back_populates="taxe_sejour", sa_relationship_kwargs=_LA_BASE_DECIDE
    )


class SejourTaxeSejourDate(SQLModel, table=True):
    __tablename__ = "sejour_taxe_sejour_date"

    hotel_id: int | None = champ_hotel_id()
    sejour_taxe_sejour_id: int = Field(foreign_key="sejour_taxe_sejour.id", ondelete="CASCADE", primary_key=True)
    date: Jour = Field(primary_key=True)


class SejourTaxeSejour(SQLModel, table=True):
    """Ligne de taxe de séjour rattachée à un séjour."""

    __tablename__ = "sejour_taxe_sejour"

    id: int | None = Field(default=None, primary_key=True)
    hotel_id: int | None = champ_hotel_id()
    sejour_id: int = Field(foreign_key="sejour.id", ondelete="CASCADE", index=True)
    taxe_sejour_id: int | None = Field(default=None, foreign_key="taxe_sejour.id", ondelete="SET NULL", index=True)
    libelle: str
    prix_unitaire_centimes: int = Field(default=0, sa_column_kwargs={"server_default": sa.text("0")})
    mode_calcul: ModeCalculTaxeSejour = Field(
        default=ModeCalculTaxeSejour.par_adulte_et_nuit,
        sa_type=AutoString,
        sa_column_kwargs={"server_default": sa.text("'par_adulte_et_nuit'")},
    )
    quantite_par_nuit: int = Field(default=0, sa_column_kwargs={"server_default": sa.text("0")})
    quantite: int = Field(default=0, sa_column_kwargs={"server_default": sa.text("0")})
    statut_collecte: StatutCollecteTaxe = Field(
        default=StatutCollecteTaxe.a_collecter,
        sa_type=AutoString,
        sa_column_kwargs={"server_default": sa.text("'a_collecter'")},
    )
    motif_exoneration: str | None = None
    synchronisee: bool = Field(default=True, sa_column_kwargs={"server_default": sa.true()})
    facture_id: int | None = Field(default=None, foreign_key="facture.id", ondelete="RESTRICT", index=True)

    sejour: Sejour = Relationship(back_populates="taxes_sejour")
    taxe_sejour: TaxeSejour | None = Relationship(back_populates="lignes_sejour")
    facture: Facture | None = Relationship(back_populates="taxes_sejour")
    dates: list[SejourTaxeSejourDate] = Relationship(
        cascade_delete=True, sa_relationship_kwargs={"order_by": "SejourTaxeSejourDate.date"}
    )


class CategorieComptable(SQLModel, table=True):
    """Regroupe des produits dans les recettes. Ils partagent tous le taux de TVA de la catégorie."""

    __tablename__ = "categorie_comptable"
    __table_args__ = (
        UniqueConstraint("hotel_id", "nom", name="uq_categorie_comptable_hotel_nom"),
        # Cible de la clé étrangère de Produit, qui porte aussi sur le taux.
        UniqueConstraint("hotel_id", "id", "taux_tva_pour_mille", name="uq_categorie_comptable_hotel_id_taux"),
    )

    id: int | None = Field(default=None, primary_key=True)
    hotel_id: int | None = champ_hotel_id()
    nom: str
    taux_tva_pour_mille: int


class Produit(SQLModel, table=True):
    __table_args__ = (
        # La base garantit l'égalité des taux : changer celui de la catégorie change celui de ses produits.
        ForeignKeyConstraint(
            ["hotel_id", "categorie_comptable_id", "taux_tva_pour_mille"],
            ["categorie_comptable.hotel_id", "categorie_comptable.id", "categorie_comptable.taux_tva_pour_mille"],
            name="fk_produit_categorie_comptable_taux",
            onupdate="CASCADE",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("hotel_id", "nom", name="uq_produit_hotel_nom"),
        Index("uq_produit_hotel_wubook_addon_id", "hotel_id", "wubook_addon_id", unique=True),
    )

    # Pas de lien vers Consommation : une vente copie le nom et le prix acceptés.
    id: int | None = Field(default=None, primary_key=True)
    hotel_id: int | None = champ_hotel_id()
    nom: str
    prix_unitaire_centimes: int = Field(sa_column_kwargs={"server_default": sa.text("0")})
    # Millièmes : 200 = 20 %, 100 = 10 %, 55 = 5,5 %, 21 = 2,1 %, 0 = exonéré.
    taux_tva_pour_mille: int = Field(default=100, sa_column_kwargs={"server_default": sa.text("100")})
    actif: bool = Field(default=True, sa_column_kwargs={"server_default": sa.true()})
    # Petit-déjeuner et autres produits suivis par jour de séjour.
    recurrent: bool = Field(default=False, sa_column_kwargs={"server_default": sa.false()})
    wubook_addon_id: int | None = None
    wubook_quantite_par_jour: bool = Field(default=False, sa_column_kwargs={"server_default": sa.false()})
    # Catégorie des statistiques et des métriques, sans rapport avec la catégorie comptable.
    categorie: CategorieProduit | None = Field(default=None, sa_type=AutoString)
    categorie_comptable_id: int | None = Field(default=None, index=True)


class ConsommationDate(SQLModel, table=True):
    hotel_id: int | None = champ_hotel_id()
    consommation_id: int = Field(foreign_key="consommation.id", ondelete="CASCADE", primary_key=True)
    date: Jour = Field(primary_key=True)


class Consommation(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    hotel_id: int | None = champ_hotel_id()
    reservation_id: int = Field(foreign_key="reservation.id", index=True)
    chambre_id: int | None = Field(default=None, foreign_key="chambre.id", ondelete="SET NULL")
    # NULL pour les lignes historiques dont l'origine n'a jamais été enregistrée.
    importee_wubook: bool | None = False
    libelle: str
    quantite: int = 1
    quantite_par_jour: int | None = None
    prix_unitaire_centimes: int = Field(sa_column_kwargs={"server_default": sa.text("0")})
    # Copié à la vente : un changement de taux du produit ne réécrit pas une consommation déjà notée.
    taux_tva_pour_mille: int = Field(default=100, sa_column_kwargs={"server_default": sa.text("100")})
    date: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_type=DateTime(timezone=True),
        sa_column_kwargs={"server_default": text("CURRENT_TIMESTAMP")},
    )
    facture_id: int | None = Field(default=None, foreign_key="facture.id", ondelete="RESTRICT", index=True)

    reservation: Reservation = Relationship(back_populates="consommations")
    facture: Facture | None = Relationship(back_populates="consommations")
    dates: list[ConsommationDate] = Relationship(
        cascade_delete=True, sa_relationship_kwargs={"order_by": "ConsommationDate.date"}
    )


class ModePaiement(SQLModel, table=True):
    __tablename__ = "mode_paiement"
    __table_args__ = (UniqueConstraint("hotel_id", "cle_libelle", name="uq_mode_paiement_hotel_cle_libelle"),)

    hotel_id: int | None = champ_hotel_id(primary_key=True)
    code: str = Field(primary_key=True)
    libelle: str
    cle_libelle: str
    actif: bool = Field(default=True, sa_column_kwargs={"server_default": sa.true()})
    ota: bool = Field(default=False, sa_column_kwargs={"server_default": sa.false()})


class Reglement(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    hotel_id: int | None = champ_hotel_id()
    reservation_id: int = Field(foreign_key="reservation.id", index=True)
    mode: str
    montant_centimes: int = Field(sa_column_kwargs={"server_default": sa.text("0")})
    date: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_type=DateTime(timezone=True),
        sa_column_kwargs={"server_default": text("CURRENT_TIMESTAMP")},
    )
    facture_id: int | None = Field(default=None, foreign_key="facture.id", ondelete="RESTRICT", index=True)

    reservation: Reservation = Relationship(back_populates="reglements")
    facture: Facture | None = Relationship(back_populates="reglements")


class CleApi(SQLModel, table=True):
    __tablename__ = "cle_api"
    __table_args__ = (UniqueConstraint("hotel_id", "hash_cle", name="uq_cle_api_hotel_hash_cle"),)

    id: int | None = Field(default=None, primary_key=True)
    hotel_id: int | None = champ_hotel_id()
    uuid: str = Field(default_factory=lambda: str(uuid4()), max_length=36, unique=True, index=True)
    nom: str = Field(max_length=120)
    description: str | None = Field(default=None, max_length=500)
    prefixe: str = Field(max_length=32)
    hash_cle: str = Field(max_length=64)
    scopes_json: str = Field(default="[]", sa_column_kwargs={"server_default": sa.text("'[]'")})
    active: bool = Field(default=True, sa_column_kwargs={"server_default": sa.true()})
    cree_par_user_id: int | None = Field(default=None, foreign_key="utilisateur.id", ondelete="SET NULL")
    cree_le: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_type=DateTime(timezone=True),
        sa_column_kwargs={"server_default": text("CURRENT_TIMESTAMP")},
    )
    expire_le: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    revoquee_le: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    revoquee_par_user_id: int | None = Field(default=None, foreign_key="utilisateur.id", ondelete="SET NULL")
    derniere_utilisation_le: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    derniere_ip: str | None = Field(default=None, max_length=64)
    # Clé sans données personnelles : noms masqués et routes nominatives refusées (bots marketing).
    anonymisee: bool = Field(default=False, sa_column_kwargs={"server_default": sa.false()})


class JournalApi(SQLModel, table=True):
    __tablename__ = "journal_api"
    __table_args__ = (Index("ix_journal_api_hotel_cree_le", "hotel_id", "cree_le"),)

    id: int | None = Field(default=None, primary_key=True)
    hotel_id: int | None = champ_hotel_id()
    cle_api_id: int | None = Field(default=None, foreign_key="cle_api.id", ondelete="SET NULL", index=True)
    cle_api_nom: str = Field(max_length=120)
    cle_api_prefixe: str | None = Field(default=None, max_length=32)
    methode: str = Field(max_length=10)
    chemin: str = Field(max_length=255)
    statut_http: int
    duree_ms: int
    ip_client: str | None = Field(default=None, max_length=64)
    code_erreur: str | None = Field(default=None, max_length=64)
    cree_le: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_type=DateTime(timezone=True),
        sa_column_kwargs={"server_default": text("CURRENT_TIMESTAMP")},
        index=True,
    )


class Historique(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    hotel_id: int | None = champ_hotel_id()
    reservation_id: int | None = Field(default=None, foreign_key="reservation.id", ondelete="SET NULL", index=True)
    user_id: int | None = Field(default=None, foreign_key="utilisateur.id", ondelete="SET NULL")
    cle_api_id: int | None = Field(default=None, foreign_key="cle_api.id", ondelete="SET NULL", index=True)
    auteur_api: str | None = Field(default=None, max_length=120)
    description: str
    date: datetime = Field(sa_type=DateTime(timezone=True))

    reservation: Reservation | None = Relationship(back_populates="historiques")
    user: User | None = Relationship(back_populates="historiques")


class IdentiteFacturation(SQLModel, table=True):
    """Une seule ligne par hôtel (PK hotel_id). Une facture émise en copie les champs."""

    __tablename__ = "identite_facturation"

    hotel_id: int | None = champ_hotel_id(primary_key=True)
    nom_commercial: str | None = None
    denomination: str | None = None
    forme_juridique: FormeJuridique | None = Field(default=None, sa_type=AutoString)
    capital_centimes: int | None = None
    adresse_siege: str | None = None
    adresse_facturation: str | None = None
    siren: str | None = None
    siret: str | None = None
    immatriculation: str | None = None
    numero_tva: str | None = None
    regime_tva: RegimeTVA | None = Field(default=None, sa_type=AutoString)
    taux_hebergement_pour_mille: int = Field(default=100, sa_column_kwargs={"server_default": sa.text("100")})
    delai_paiement_jours: int = Field(default=0, sa_column_kwargs={"server_default": sa.text("0")})
    conditions_paiement: str | None = None
    escompte: str | None = None
    penalites: str | None = None
    informations_supplementaires: str | None = None


class CompteurFacture(SQLModel, table=True):
    __tablename__ = "compteur_facture"

    hotel_id: int | None = champ_hotel_id(primary_key=True)
    dernier_numero: int = Field(default=0, sa_column_kwargs={"server_default": sa.text("0")})


class ModeleEmailFacturation(SQLModel, table=True):
    __tablename__ = "modele_email_facturation"

    hotel_id: int | None = champ_hotel_id(primary_key=True)
    type_document: TypeDocument = Field(primary_key=True, sa_type=AutoString)
    sujet: str
    message: str


JOURS_CHARGEMENT_PLANNING_MAX = 365


class ZoomPlanning(StrEnum):
    large = "large"
    normal = "normal"
    compact = "compact"


class HauteurPlanning(StrEnum):
    compacte = "compacte"
    normale = "normale"
    large = "large"


class ReglagesPlanning(SQLModel):
    jours_avant: int = Field(default=30, ge=0, le=JOURS_CHARGEMENT_PLANNING_MAX)
    jours_apres: int = Field(default=90, ge=0, le=JOURS_CHARGEMENT_PLANNING_MAX)
    jours_precedents: int = Field(default=1, ge=0, le=JOURS_CHARGEMENT_PLANNING_MAX)
    zoom: ZoomPlanning = Field(default=ZoomPlanning.normal, sa_type=AutoString)
    hauteur: HauteurPlanning = Field(default=HauteurPlanning.normale, sa_type=AutoString)
    afficher_partenaire: bool = Field(default=True, sa_column_kwargs={"server_default": sa.true()})
    afficher_reglement: bool = Field(default=True, sa_column_kwargs={"server_default": sa.true()})
    surligner_week_ends: bool = Field(default=True, sa_column_kwargs={"server_default": sa.true()})
    infobulles_actives: bool = Field(default=True, sa_column_kwargs={"server_default": sa.true()})
    infobulle_delai_ms: int = Field(default=400, ge=0, le=2000, sa_column_kwargs={"server_default": sa.text("400")})
    infobulle_chambre_en_tete: bool = Field(default=True, sa_column_kwargs={"server_default": sa.true()})
    infobulle_occupation: bool = Field(default=True, sa_column_kwargs={"server_default": sa.true()})
    infobulle_chambre_groupe: bool = Field(default=True, sa_column_kwargs={"server_default": sa.true()})
    infobulle_horaires: bool = Field(default=True, sa_column_kwargs={"server_default": sa.true()})
    infobulle_partenaire: bool = Field(default=True, sa_column_kwargs={"server_default": sa.true()})
    infobulle_reglement: bool = Field(default=True, sa_column_kwargs={"server_default": sa.true()})
    infobulle_etiquettes: bool = Field(default=True, sa_column_kwargs={"server_default": sa.true()})
    infobulle_consommations: bool = Field(default=True, sa_column_kwargs={"server_default": sa.true()})
    infobulle_notes: bool = Field(default=True, sa_column_kwargs={"server_default": sa.true()})
    infobulle_notes_internes: bool = Field(default=True, sa_column_kwargs={"server_default": sa.true()})
    infobulle_evenements: bool = Field(default=True, sa_column_kwargs={"server_default": sa.true()})
    infobulle_coordonnees: bool = Field(default=False, sa_column_kwargs={"server_default": sa.false()})
    infobulle_notes_client_facturation: bool = Field(default=False, sa_column_kwargs={"server_default": sa.false()})


class ParametresPlanning(ReglagesPlanning, table=True):
    """Réglages de l'établissement enregistrés par hotel_id."""

    __tablename__ = "parametres_planning"

    hotel_id: int | None = champ_hotel_id(primary_key=True)


class Devis(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    hotel_id: int | None = champ_hotel_id()
    uuid: str = Field(default_factory=lambda: str(uuid4()), max_length=36, unique=True, index=True)
    reservation_id: int = Field(foreign_key="reservation.id", ondelete="RESTRICT", index=True)
    numero: str
    date_emission: date
    destinataire_nom: str
    total_a_payer_centimes: int
    pdf_chemin: str
    pdf_empreinte: str

    @property
    def nom_pdf(self) -> str:
        return f"devis-{self.numero}.pdf"


class LigneFacture(SQLModel, table=True):
    __tablename__ = "ligne_facture"
    __table_args__ = (UniqueConstraint("facture_id", "ordre", name="uq_ligne_facture_facture_ordre"),)

    id: int | None = Field(default=None, primary_key=True)
    hotel_id: int | None = champ_hotel_id()
    facture_id: int = Field(foreign_key="facture.id", ondelete="RESTRICT", index=True)
    sejour_id: int | None = Field(default=None, foreign_key="sejour.id", ondelete="SET NULL", index=True)
    sejour_taxe_sejour_id: int | None = Field(
        default=None, foreign_key="sejour_taxe_sejour.id", ondelete="SET NULL", index=True
    )
    consommation_id: int | None = Field(default=None, foreign_key="consommation.id", ondelete="SET NULL", index=True)
    ordre: int
    categorie: CategorieLigne = Field(sa_type=AutoString)
    libelle: str
    periode_debut: date | None = None
    periode_fin: date | None = None
    quantite: int
    prix_unitaire_ht_centimes: int
    prix_unitaire_ttc_centimes: int
    remise_centimes: int = Field(default=0, sa_column_kwargs={"server_default": sa.text("0")})
    taux_tva_pour_mille: int
    montant_ht_centimes: int
    montant_tva_centimes: int
    montant_ttc_centimes: int

    facture: Facture = Relationship(back_populates="lignes")


class VentilationTVA(SQLModel, table=True):
    __tablename__ = "ventilation_tva"
    __table_args__ = (UniqueConstraint("facture_id", "taux_tva_pour_mille", name="uq_ventilation_tva_facture_taux"),)

    id: int | None = Field(default=None, primary_key=True)
    hotel_id: int | None = champ_hotel_id()
    facture_id: int = Field(foreign_key="facture.id", ondelete="RESTRICT", index=True)
    taux_tva_pour_mille: int
    base_ht_centimes: int
    montant_tva_centimes: int

    facture: Facture = Relationship(back_populates="ventilations")


class ReglementFacture(SQLModel, table=True):
    __tablename__ = "reglement_facture"

    id: int | None = Field(default=None, primary_key=True)
    hotel_id: int | None = champ_hotel_id()
    facture_id: int = Field(foreign_key="facture.id", ondelete="RESTRICT", index=True)
    reglement_id: int | None = Field(default=None, foreign_key="reglement.id", ondelete="SET NULL", index=True)
    date_reglement: date
    mode: str
    libelle_mode: str | None = None
    montant_centimes: int
    nature: NatureReglement = Field(sa_type=AutoString)

    facture: Facture = Relationship(back_populates="reglements_figes")


class CommissionCanal(SQLModel, table=True):
    __tablename__ = "commission_canal"
    __table_args__ = (UniqueConstraint("hotel_id", "cle_partenaire", name="uq_commission_canal_hotel_cle"),)

    id: int | None = Field(default=None, primary_key=True)
    hotel_id: int | None = champ_hotel_id()
    partenaire: str = Field(max_length=120)
    cle_partenaire: str = Field(max_length=120)
    taux_pour_mille: int = Field(default=0, sa_column_kwargs={"server_default": sa.text("0")})


class ObjectifMensuel(SQLModel, table=True):
    __tablename__ = "objectif_mensuel"
    __table_args__ = (UniqueConstraint("hotel_id", "annee", "mois", name="uq_objectif_mensuel_hotel_annee_mois"),)

    id: int | None = Field(default=None, primary_key=True)
    hotel_id: int | None = champ_hotel_id()
    annee: int
    mois: int
    ca_hebergement_centimes: int = Field(default=0, sa_column_kwargs={"server_default": sa.text("0")})
    ca_total_centimes: int = Field(default=0, sa_column_kwargs={"server_default": sa.text("0")})
    taux_occupation_cible_dixiemes: int = Field(default=0, sa_column_kwargs={"server_default": sa.text("0")})
    adr_cible_centimes: int = Field(default=0, sa_column_kwargs={"server_default": sa.text("0")})


class ConcurrentHotel(SQLModel, table=True):
    __tablename__ = "concurrent_hotel"
    __table_args__ = (UniqueConstraint("hotel_id", "cle_nom", name="uq_concurrent_hotel_hotel_cle_nom"),)

    id: int | None = Field(default=None, primary_key=True)
    hotel_id: int | None = champ_hotel_id()
    nom: str = Field(max_length=120)
    cle_nom: str = Field(max_length=120)
    etoiles: int | None = None
    distance_km_dixiemes: int | None = None
    url_reference: str | None = Field(default=None, max_length=500)
    actif: bool = Field(default=True, sa_column_kwargs={"server_default": sa.true()})

    releves: list["ReleveTarifConcurrent"] = Relationship(
        back_populates="concurrent", sa_relationship_kwargs=_LA_BASE_DECIDE
    )


class ReleveTarifConcurrent(SQLModel, table=True):
    __tablename__ = "releve_tarif_concurrent"
    __table_args__ = (
        UniqueConstraint(
            "hotel_id",
            "concurrent_id",
            "date_sejour",
            "date_releve",
            "type_chambre",
            "remboursable",
            name="uq_releve_tarif_concurrent_cle",
        ),
        Index("ix_releve_tarif_hotel_date_sejour", "hotel_id", "date_sejour", "date_releve"),
    )

    id: int | None = Field(default=None, primary_key=True)
    hotel_id: int | None = champ_hotel_id()
    concurrent_id: int = Field(foreign_key="concurrent_hotel.id", ondelete="CASCADE", index=True)
    date_sejour: date = Field(index=True)
    date_releve: date = Field(index=True)
    type_chambre: str = Field(
        default="Standard",
        max_length=120,
        sa_column_kwargs={"server_default": sa.text("'Standard'")},
    )
    prix_centimes: int | None = None
    complet: bool = Field(default=False, sa_column_kwargs={"server_default": sa.false()})
    remboursable: bool = Field(default=True, sa_column_kwargs={"server_default": sa.true()})
    source: str = Field(
        default="Manuel",
        max_length=60,
        sa_column_kwargs={"server_default": sa.text("'Manuel'")},
    )

    concurrent: ConcurrentHotel = Relationship(back_populates="releves")


class SnapshotOtb(SQLModel, table=True):
    __tablename__ = "snapshot_otb"
    __table_args__ = (
        UniqueConstraint("hotel_id", "date_snapshot", "date_sejour", name="uq_snapshot_otb_hotel_dates"),
        Index("ix_snapshot_otb_hotel_snapshot_sejour", "hotel_id", "date_snapshot", "date_sejour"),
    )

    id: int | None = Field(default=None, primary_key=True)
    hotel_id: int | None = champ_hotel_id()
    date_snapshot: date = Field(index=True)
    date_sejour: date = Field(index=True)
    nuits_vendables: int = Field(default=0, sa_column_kwargs={"server_default": sa.text("0")})
    nuits_confirmees: int = Field(default=0, sa_column_kwargs={"server_default": sa.text("0")})
    nuits_options: int = Field(default=0, sa_column_kwargs={"server_default": sa.text("0")})
    ca_hebergement_centimes: int = Field(default=0, sa_column_kwargs={"server_default": sa.text("0")})
    ca_options_centimes: int = Field(default=0, sa_column_kwargs={"server_default": sa.text("0")})


class CompteEmail(SQLModel, table=True):
    """Compte e-mail métier unique rattaché à un établissement."""

    __tablename__ = "compte_email"

    hotel_id: int | None = champ_hotel_id(primary_key=True)
    fournisseur: FournisseurEmail = Field(sa_type=AutoString)
    preset_smtp: str | None = Field(default=None, max_length=32)
    statut: StatutCompteEmail = Field(
        default=StatutCompteEmail.actif,
        sa_type=AutoString,
        sa_column_kwargs={"server_default": sa.text("'actif'")},
    )
    adresse_email: str = Field(max_length=254)
    nom_expediteur: str | None = Field(default=None, max_length=150)
    adresse_reponse: str | None = Field(default=None, max_length=254)
    smtp_host: str | None = Field(default=None, max_length=255)
    smtp_port: int | None = None
    smtp_security: str | None = Field(default=None, max_length=16)
    smtp_user: str | None = Field(default=None, max_length=254)
    smtp_password_chiffre: str | None = None
    imap_host: str | None = Field(default=None, max_length=255)
    imap_port: int | None = None
    imap_security: str | None = Field(default=None, max_length=16)
    imap_user: str | None = Field(default=None, max_length=254)
    imap_password_chiffre: str | None = None
    oauth_subject: str | None = Field(default=None, max_length=255)
    oauth_scopes: str | None = None
    oauth_access_token_chiffre: str | None = None
    oauth_refresh_token_chiffre: str | None = None
    oauth_expire_le: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    connecte_par_user_id: int | None = Field(default=None, foreign_key="utilisateur.id", ondelete="SET NULL")
    connecte_le: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_type=DateTime(timezone=True),
        sa_column_kwargs={"server_default": text("CURRENT_TIMESTAMP")},
    )
    modifie_le: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_type=DateTime(timezone=True),
        sa_column_kwargs={"server_default": text("CURRENT_TIMESTAMP")},
    )
    dernier_test_le: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    dernier_envoi_le: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    derniere_erreur: str | None = Field(default=None, max_length=500)


class RouteLienPaiement(SQLModel, table=True):
    """Table globale minimale de routage public jeton_hash -> hotel_id (sans donnée sensible)."""

    __tablename__ = "route_lien_paiement"

    jeton_hash: str = Field(primary_key=True, max_length=64)
    hotel_id: int = Field(foreign_key="hotel.id", ondelete="CASCADE", index=True)
    cree_le: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_type=DateTime(timezone=True),
        sa_column_kwargs={"server_default": text("CURRENT_TIMESTAMP")},
    )


class ConfigurationPaiement(SQLModel, table=True):
    """Configuration d'un prestataire de paiement (PSP) rattachée à un hôtel."""

    __tablename__ = "configuration_paiement"
    __table_args__ = (
        UniqueConstraint("hotel_id", "cle_nom", name="uq_configuration_paiement_hotel_cle_nom"),
        Index(
            "uq_configuration_paiement_hotel_par_defaut",
            "hotel_id",
            unique=True,
            postgresql_where=text("par_defaut IS TRUE"),
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    hotel_id: int | None = champ_hotel_id()
    uuid: str = Field(default_factory=lambda: str(uuid4()), max_length=36, unique=True, index=True)
    fournisseur: FournisseurPaiement = Field(sa_type=AutoString)
    nom: str = Field(max_length=120)
    cle_nom: str = Field(max_length=120)
    mode_environnement: ModeEnvironnementPaiement = Field(
        default=ModeEnvironnementPaiement.test,
        sa_type=AutoString,
        sa_column_kwargs={"server_default": sa.text("'test'")},
    )
    actif: bool = Field(default=True, sa_column_kwargs={"server_default": sa.true()})
    par_defaut: bool = Field(default=False, sa_column_kwargs={"server_default": sa.false()})
    mode_paiement_code: str = Field(max_length=64)
    cle_publique: str | None = Field(default=None, max_length=255)
    cle_secrete_chiffree: str
    cle_secrete_apercu: str | None = Field(default=None, max_length=32)
    webhook_secret_chiffre: str | None = None
    options_json: str = Field(default="{}", sa_column_kwargs={"server_default": sa.text("'{}'")})
    cree_par_user_id: int | None = Field(default=None, foreign_key="utilisateur.id", ondelete="SET NULL")
    cree_le: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_type=DateTime(timezone=True),
        sa_column_kwargs={"server_default": text("CURRENT_TIMESTAMP")},
    )
    modifie_le: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_type=DateTime(timezone=True),
        sa_column_kwargs={"server_default": text("CURRENT_TIMESTAMP")},
    )
    dernier_test_le: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    dernier_webhook_le: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    derniere_erreur: str | None = Field(default=None, max_length=500)


class LienPaiement(SQLModel, table=True):
    """Lien ou opération de paiement en ligne rattaché à une réservation."""

    __tablename__ = "lien_paiement"
    __table_args__ = (
        Index("ix_lien_paiement_hotel_reservation", "hotel_id", "reservation_id"),
        Index("ix_lien_paiement_hotel_statut", "hotel_id", "statut"),
        Index("ix_lien_paiement_hotel_psp_pi", "hotel_id", "psp_payment_intent_id"),
        Index("ix_lien_paiement_hotel_psp_session", "hotel_id", "psp_session_id"),
    )

    id: int | None = Field(default=None, primary_key=True)
    hotel_id: int | None = champ_hotel_id()
    uuid: str = Field(default_factory=lambda: str(uuid4()), max_length=36, unique=True, index=True)
    reservation_id: int = Field(foreign_key="reservation.id", ondelete="RESTRICT", index=True)
    configuration_paiement_id: int = Field(
        foreign_key="configuration_paiement.id", ondelete="RESTRICT", index=True
    )
    jeton_public: str = Field(max_length=64, unique=True, index=True)
    fournisseur: FournisseurPaiement = Field(sa_type=AutoString)
    type_operation: TypeOperationPaiement = Field(
        default=TypeOperationPaiement.encaissement,
        sa_type=AutoString,
        sa_column_kwargs={"server_default": sa.text("'encaissement'")},
    )
    statut: StatutLienPaiement = Field(
        default=StatutLienPaiement.en_attente,
        sa_type=AutoString,
        sa_column_kwargs={"server_default": sa.text("'en_attente'")},
    )
    montant_demande_centimes: int
    montant_encaisse_centimes: int = Field(default=0, sa_column_kwargs={"server_default": sa.text("0")})
    montant_rembourse_centimes: int = Field(default=0, sa_column_kwargs={"server_default": sa.text("0")})
    devise: str = Field(default="EUR", max_length=3, sa_column_kwargs={"server_default": sa.text("'EUR'")})
    motif: str = Field(max_length=255)
    description_client: str | None = Field(default=None, max_length=1000)
    expire_le: datetime = Field(sa_type=DateTime(timezone=True), index=True)
    psp_session_id: str | None = Field(default=None, max_length=255)
    psp_payment_intent_id: str | None = Field(default=None, max_length=255)
    psp_charge_id: str | None = Field(default=None, max_length=255)
    psp_capture_expire_le: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    reglement_id: int | None = Field(default=None, foreign_key="reglement.id", ondelete="SET NULL", index=True)
    cree_par_user_id: int | None = Field(default=None, foreign_key="utilisateur.id", ondelete="SET NULL")
    cree_le: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_type=DateTime(timezone=True),
        sa_column_kwargs={"server_default": text("CURRENT_TIMESTAMP")},
    )
    ouvert_le: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    dernier_envoi_le: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    nb_envois: int = Field(default=0, sa_column_kwargs={"server_default": sa.text("0")})
    dernier_destinataire_email: str | None = Field(default=None, max_length=254)
    autorise_le: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    paye_le: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    annule_le: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    derniere_erreur: str | None = Field(default=None, max_length=500)


class DemandeRemboursement(SQLModel, table=True):
    """Demande de remboursement (maker-checker) ou remboursement externe synchronisé."""

    __tablename__ = "demande_remboursement"
    __table_args__ = (
        Index("ix_demande_remboursement_hotel_statut", "hotel_id", "statut"),
        Index(
            "uq_demande_remboursement_hotel_psp_refund_id",
            "hotel_id",
            "psp_refund_id",
            unique=True,
            postgresql_where=text("psp_refund_id IS NOT NULL"),
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    hotel_id: int | None = champ_hotel_id()
    uuid: str = Field(default_factory=lambda: str(uuid4()), max_length=36, unique=True, index=True)
    lien_paiement_id: int = Field(foreign_key="lien_paiement.id", ondelete="RESTRICT", index=True)
    reservation_id: int = Field(foreign_key="reservation.id", ondelete="RESTRICT", index=True)
    montant_centimes: int
    motif: str = Field(max_length=500)
    source: SourceRemboursement = Field(
        default=SourceRemboursement.application,
        sa_type=AutoString,
        sa_column_kwargs={"server_default": sa.text("'application'")},
    )
    statut: StatutDemandeRemboursement = Field(
        default=StatutDemandeRemboursement.en_attente_validation,
        sa_type=AutoString,
        sa_column_kwargs={"server_default": sa.text("'en_attente_validation'")},
    )
    propose_par_user_id: int | None = Field(default=None, foreign_key="utilisateur.id", ondelete="SET NULL")
    propose_le: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_type=DateTime(timezone=True),
        sa_column_kwargs={"server_default": text("CURRENT_TIMESTAMP")},
    )
    valide_par_user_id: int | None = Field(default=None, foreign_key="utilisateur.id", ondelete="SET NULL")
    valide_le: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    commentaire_validation: str | None = Field(default=None, max_length=500)
    psp_refund_id: str | None = Field(default=None, max_length=255)
    reglement_id: int | None = Field(default=None, foreign_key="reglement.id", ondelete="SET NULL", index=True)
    derniere_erreur: str | None = Field(default=None, max_length=500)


class EvenementWebhookPaiement(SQLModel, table=True):
    """Journal d'audit et verrou d'idempotence des webhooks PSP."""

    __tablename__ = "evenement_webhook_paiement"
    __table_args__ = (
        UniqueConstraint(
            "hotel_id",
            "fournisseur",
            "psp_event_id",
            name="uq_webhook_paiement_hotel_fournisseur_event",
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    hotel_id: int | None = champ_hotel_id()
    configuration_paiement_id: int | None = Field(
        default=None, foreign_key="configuration_paiement.id", ondelete="SET NULL", index=True
    )
    fournisseur: FournisseurPaiement = Field(sa_type=AutoString)
    psp_event_id: str = Field(max_length=255)
    type_evenement: str = Field(max_length=120)
    statut_traitement: StatutWebhookPaiement = Field(
        default=StatutWebhookPaiement.recu,
        sa_type=AutoString,
        sa_column_kwargs={"server_default": sa.text("'recu'")},
    )
    lien_paiement_id: int | None = Field(
        default=None, foreign_key="lien_paiement.id", ondelete="SET NULL", index=True
    )
    resume: str | None = Field(default=None, max_length=500)
    recu_le: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_type=DateTime(timezone=True),
        sa_column_kwargs={"server_default": text("CURRENT_TIMESTAMP")},
        index=True,
    )
    traite_le: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    erreur: str | None = Field(default=None, max_length=500)


class NotificationPaiement(SQLModel, table=True):
    """Alerte de paiement en ligne destinée à la réception ou aux administrateurs."""

    __tablename__ = "notification_paiement"
    __table_args__ = (
        Index("ix_notification_paiement_hotel_cree_le", "hotel_id", "cree_le"),
        Index("ix_notification_paiement_hotel_lue_le", "hotel_id", "lue_le"),
    )

    id: int | None = Field(default=None, primary_key=True)
    hotel_id: int | None = champ_hotel_id()
    uuid: str = Field(default_factory=lambda: str(uuid4()), max_length=36, unique=True, index=True)
    type_notification: TypeNotificationPaiement = Field(sa_type=AutoString)
    destinataire_role: RoleNotificationPaiement = Field(
        default=RoleNotificationPaiement.tous,
        sa_type=AutoString,
        sa_column_kwargs={"server_default": sa.text("'tous'")},
    )
    reservation_id: int | None = Field(default=None, foreign_key="reservation.id", ondelete="SET NULL", index=True)
    lien_paiement_id: int | None = Field(
        default=None, foreign_key="lien_paiement.id", ondelete="SET NULL", index=True
    )
    demande_remboursement_id: int | None = Field(
        default=None, foreign_key="demande_remboursement.id", ondelete="SET NULL", index=True
    )
    titre: str = Field(max_length=160)
    message: str = Field(max_length=500)
    montant_centimes: int | None = None
    cree_le: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_type=DateTime(timezone=True),
        sa_column_kwargs={"server_default": text("CURRENT_TIMESTAMP")},
    )
    lue_le: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    lue_par_user_id: int | None = Field(default=None, foreign_key="utilisateur.id", ondelete="SET NULL")


class ModeleEmailPaiement(SQLModel, table=True):
    """Modèle d'e-mail personnalisable par hôtel pour les liens de paiement."""

    __tablename__ = "modele_email_paiement"

    hotel_id: int | None = champ_hotel_id(primary_key=True)
    type_modele: TypeModeleEmailPaiement = Field(primary_key=True, sa_type=AutoString)
    sujet: str = Field(max_length=255)
    message: str


class RouteWebhookWhatsApp(SQLModel, table=True):
    """Table globale minimale de routage des webhooks WhatsApp entrants vers leur hôtel (sans RLS)."""

    __tablename__ = "route_webhook_whatsapp"

    token_hash: str = Field(primary_key=True, max_length=64)
    hotel_id: int = Field(foreign_key="hotel.id", ondelete="CASCADE", index=True)
    configuration_whatsapp_id: int = Field(index=True)
    cree_le: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_type=DateTime(timezone=True),
        sa_column_kwargs={"server_default": text("CURRENT_TIMESTAMP")},
    )


class ConfigurationWhatsApp(SQLModel, table=True):
    """Configuration WhatsApp (Dualhook Coexistence ou Meta Cloud API) rattachée à un hôtel."""

    __tablename__ = "configuration_whatsapp"
    __table_args__ = (UniqueConstraint("hotel_id", name="uq_configuration_whatsapp_hotel"),)

    id: int | None = Field(default=None, primary_key=True)
    hotel_id: int | None = champ_hotel_id()
    uuid: str = Field(default_factory=lambda: str(uuid4()), max_length=36, unique=True, index=True)
    fournisseur: FournisseurWhatsApp = Field(
        default=FournisseurWhatsApp.dualhook,
        sa_type=AutoString,
        sa_column_kwargs={"server_default": sa.text("'dualhook'")},
    )
    statut: StatutConfigurationWhatsApp = Field(
        default=StatutConfigurationWhatsApp.inactif,
        sa_type=AutoString,
        sa_column_kwargs={"server_default": sa.text("'inactif'")},
    )
    reponses_rapides: dict[str, str] = Field(
        default_factory=dict, sa_type=JSONB, sa_column_kwargs={"server_default": sa.text("'{}'")}
    )
    coexistence_active: bool = Field(default=True, sa_column_kwargs={"server_default": sa.true()})
    phone_number_id: str = Field(max_length=64)
    waba_id: str | None = Field(default=None, max_length=64)
    numero_affiche: str | None = Field(default=None, max_length=32)
    nom_verifie: str | None = Field(default=None, max_length=150)
    base_url_api: str = Field(
        default="https://api.dualhook.com/v25.0",
        max_length=255,
        sa_column_kwargs={"server_default": sa.text("'https://api.dualhook.com/v25.0'")},
    )
    cle_api_chiffree: str
    cle_api_apercu: str | None = Field(default=None, max_length=32)
    verify_token_chiffre: str
    webhook_token_chiffre: str
    app_secret_chiffre: str | None = None
    connecte_par_user_id: int | None = Field(default=None, foreign_key="utilisateur.id", ondelete="SET NULL")
    cree_le: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_type=DateTime(timezone=True),
        sa_column_kwargs={"server_default": text("CURRENT_TIMESTAMP")},
    )
    modifie_le: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_type=DateTime(timezone=True),
        sa_column_kwargs={"server_default": text("CURRENT_TIMESTAMP")},
    )
    dernier_test_le: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    dernier_webhook_le: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    dernier_envoi_le: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    qualite_numero: str | None = Field(default=None, max_length=32)
    derniere_erreur: str | None = Field(default=None, max_length=500)


class ConversationWhatsApp(SQLModel, table=True):
    """Fil de conversation WhatsApp avec un contact client dans un hôtel."""

    __tablename__ = "conversation_whatsapp"
    __table_args__ = (
        UniqueConstraint("hotel_id", "cle_contact", name="uq_conversation_whatsapp_hotel_contact"),
        Index("ix_conversation_whatsapp_hotel_dernier", "hotel_id", "dernier_message_le"),
        Index("ix_conversation_whatsapp_hotel_wa_id", "hotel_id", "wa_id"),
    )

    id: int | None = Field(default=None, primary_key=True)
    hotel_id: int | None = champ_hotel_id()
    wa_id: str | None = Field(default=None, max_length=32)
    bsuid: str | None = Field(default=None, max_length=128)
    cle_contact: str = Field(max_length=128)
    nom_profil_whatsapp: str | None = Field(default=None, max_length=150)
    client_id: int | None = Field(default=None, foreign_key="client.id", ondelete="SET NULL", index=True)
    reservation_id: int | None = Field(default=None, foreign_key="reservation.id", ondelete="SET NULL", index=True)
    dernier_message_le: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    dernier_message_client_le: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    dernier_apercu: str | None = Field(default=None, max_length=300)
    nb_non_lus: int = Field(default=0, sa_column_kwargs={"server_default": sa.text("0")})
    archivee: bool = Field(default=False, sa_column_kwargs={"server_default": sa.false()})
    cree_le: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_type=DateTime(timezone=True),
        sa_column_kwargs={"server_default": text("CURRENT_TIMESTAMP")},
    )
    modifie_le: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_type=DateTime(timezone=True),
        sa_column_kwargs={"server_default": text("CURRENT_TIMESTAMP")},
    )


class MessageWhatsApp(SQLModel, table=True):
    """Message WhatsApp immuable et idempotent rattaché à une conversation."""

    __tablename__ = "message_whatsapp"
    __table_args__ = (
        UniqueConstraint("hotel_id", "wamid", name="uq_message_whatsapp_hotel_wamid"),
        Index("ix_message_whatsapp_hotel_conv_horodate", "hotel_id", "conversation_id", "horodate_whatsapp"),
    )

    id: int | None = Field(default=None, primary_key=True)
    hotel_id: int | None = champ_hotel_id()
    conversation_id: int = Field(foreign_key="conversation_whatsapp.id", ondelete="CASCADE", index=True)
    wamid: str = Field(max_length=255)
    direction: DirectionMessageWhatsApp = Field(sa_type=AutoString)
    type_message: str = Field(max_length=32)
    corps_texte: str | None = None
    template_nom: str | None = Field(default=None, max_length=150)
    reply_to_wamid: str | None = Field(default=None, max_length=255)
    media_id_meta: str | None = Field(default=None, max_length=128)
    media_cle_s3: str | None = Field(default=None, max_length=500)
    media_mime: str | None = Field(default=None, max_length=120)
    media_nom: str | None = Field(default=None, max_length=255)
    media_taille: int | None = None
    statut_livraison: StatutLivraisonWhatsApp = Field(
        default=StatutLivraisonWhatsApp.recu,
        sa_type=AutoString,
        sa_column_kwargs={"server_default": sa.text("'recu'")},
    )
    erreur_code: str | None = Field(default=None, max_length=64)
    erreur_detail: str | None = Field(default=None, max_length=500)
    modifie: bool = Field(default=False, sa_column_kwargs={"server_default": sa.false()})
    supprime: bool = Field(default=False, sa_column_kwargs={"server_default": sa.false()})
    horodate_whatsapp: datetime = Field(sa_type=DateTime(timezone=True), index=True)
    envoye_par_user_id: int | None = Field(default=None, foreign_key="utilisateur.id", ondelete="SET NULL")
    cree_le: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_type=DateTime(timezone=True),
        sa_column_kwargs={"server_default": text("CURRENT_TIMESTAMP")},
    )


class Abonnement(SQLModel, table=True):
    """Abonnement de l'hôtel à la plateforme, payé par carte via Stancer."""

    __tablename__ = "abonnement"

    hotel_id: int | None = champ_hotel_id(primary_key=True)
    statut: StatutAbonnement = Field(sa_type=AutoString)
    mode: ModeEnvironnementPaiement = Field(sa_type=AutoString)
    compte_stancer: str | None = None
    client_stancer_id: str | None = None
    carte_stancer_id: str | None = None
    carte_derniers_chiffres: str | None = Field(default=None, max_length=4)
    carte_expiration: str | None = None
    coordonnees: dict[str, Any] = Field(
        default_factory=dict,
        sa_type=JSONB,
        nullable=False,
        sa_column_kwargs={"server_default": text("'{}'")},
    )
    cgv_version: str
    cgv_acceptees_le: datetime = Field(sa_type=DateTime(timezone=True))
    cgv_acceptees_par_user_id: int | None = Field(default=None, foreign_key="utilisateur.id", ondelete="SET NULL")
    essai_debute_le: date | None = None
    essai_fin_le: date | None = None
    jour_echeance: int | None = None
    prochain_debit_le: date | None = None
    rappel_essai_envoye_le: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    resilie_le: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    fin_service_le: date | None = None
    activation: ActivationChannelManager = Field(
        default=ActivationChannelManager.a_faire,
        sa_type=AutoString,
        sa_column_kwargs={"server_default": sa.text("'a_faire'")},
    )
    activation_message: str | None = None
    activation_le: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    cree_le: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_type=DateTime(timezone=True),
        sa_column_kwargs={"server_default": text("CURRENT_TIMESTAMP")},
    )
    modifie_le: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_type=DateTime(timezone=True),
        sa_column_kwargs={"server_default": text("CURRENT_TIMESTAMP")},
    )


class PaiementAbonnement(SQLModel, table=True):
    """Paiement, facture ou avoir lié à l'abonnement d'un hôtel."""

    __tablename__ = "paiement_abonnement"
    __table_args__ = (
        Index(
            "uq_paiement_abonnement_mensualite",
            "hotel_id",
            "periode_debut",
            unique=True,
            postgresql_where=text("type_paiement = 'mensualite'"),
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    hotel_id: int | None = champ_hotel_id()
    uuid: str = Field(default_factory=lambda: str(uuid4()), max_length=36, unique=True, index=True)
    type_paiement: TypePaiementAbonnement = Field(sa_type=AutoString)
    statut: StatutPaiementAbonnement = Field(sa_type=AutoString)
    mode: ModeEnvironnementPaiement = Field(sa_type=AutoString)
    compte_stancer: str | None = None
    periode_debut: date | None = None
    periode_fin: date | None = None
    nb_chambres: int | None = None
    montant_ht_centimes: int
    taux_tva_pour_mille: int
    montant_tva_centimes: int
    montant_ttc_centimes: int
    intent_stancer_id: str | None = Field(default=None, unique=True)
    url_paiement: str | None = None
    code_reponse: str | None = None
    message: str | None = None
    cree_le: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_type=DateTime(timezone=True),
        sa_column_kwargs={"server_default": text("CURRENT_TIMESTAMP")},
    )
    paye_le: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    remboursement_demande_le: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    remboursement_stancer_id: str | None = None
    rembourse_le: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    numero_facture: str | None = Field(default=None, unique=True)
    numero_avoir: str | None = Field(default=None, unique=True)
    donnees_facture: dict[str, Any] | None = Field(default=None, sa_type=JSONB(none_as_null=True))
    pdf_facture_chemin: str | None = None
    pdf_facture_empreinte: str | None = None
    pdf_avoir_chemin: str | None = None
    pdf_avoir_empreinte: str | None = None
