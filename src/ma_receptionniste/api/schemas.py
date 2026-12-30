"""Schémas Pydantic v2 de l'API REST v1."""

from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ma_receptionniste.models import (
    CategorieProduit,
    EtatChambre,
    FormeJuridique,
    HauteurPlanning,
    ImportanceEvenement,
    ModeCalculTaxeSejour,
    NatureHebergement,
    RegimeTVA,
    StatutCollecteTaxe,
    StatutReservation,
    TypeDestinataire,
    TypeModeleEmailPaiement,
    TypeOperationPaiement,
    TypePlanTarifaire,
    ZoomPlanning,
)
from ma_receptionniste.reservations_internet import (
    StatutFileReservationInternet,
    StatutRapprochementWubook,
    StatutReservationInternet,
)
from ma_receptionniste.tarifs import PRIX_MAXI_CENTIMES, PRIX_MINI_CENTIMES, Origine, StatutPlan
from ma_receptionniste.tarifs_wubook import StatutSyncAutoTarif


class SchemaBase(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ErreurApiOut(BaseModel):
    """Format standard d'erreur JSON retourné par l'API REST v1."""

    detail: str
    code: str
    erreurs: list[dict[str, Any]] | None = None


# --- Système & Établissement ---


class HotelResumeOut(BaseModel):
    uuid: str
    slug: str
    nom: str
    timezone: str
    devise: str


class CleResumeOut(BaseModel):
    uuid: str
    nom: str
    prefixe: str
    scopes: list[str]
    expire_le: datetime | None
    anonymisee: bool = False


class MoiOut(BaseModel):
    hotel: HotelResumeOut
    cle: CleResumeOut


class HotelDetailOut(BaseModel):
    uuid: str
    slug: str
    nom: str
    actif: bool
    api_active: bool
    timezone: str
    devise: str
    taxe_sejour_centimes: int


class IdentiteFacturationSchema(SchemaBase):
    nom_commercial: str | None = None
    denomination: str | None = None
    forme_juridique: FormeJuridique | None = None
    capital_centimes: int | None = None
    adresse_siege: str | None = None
    adresse_facturation: str | None = None
    siren: str | None = None
    siret: str | None = None
    immatriculation: str | None = None
    numero_tva: str | None = None
    regime_tva: RegimeTVA | None = None
    taux_hebergement_pour_mille: int = 100
    delai_paiement_jours: int = 0
    conditions_paiement: str | None = None
    escompte: str | None = None
    penalites: str | None = None
    informations_supplementaires: str | None = None


class ReglagesPlanningSchema(SchemaBase):
    jours_avant: int = Field(default=30, ge=0, le=365)
    jours_apres: int = Field(default=90, ge=0, le=365)
    jours_precedents: int = Field(default=1, ge=0, le=365)
    zoom: ZoomPlanning = ZoomPlanning.normal
    hauteur: HauteurPlanning = HauteurPlanning.normale
    afficher_partenaire: bool = True
    afficher_reglement: bool = True
    surligner_week_ends: bool = True
    infobulles_actives: bool = True
    infobulle_delai_ms: int = Field(default=400, ge=0, le=2000)
    infobulle_chambre_en_tete: bool = True
    infobulle_occupation: bool = True
    infobulle_chambre_groupe: bool = True
    infobulle_horaires: bool = True
    infobulle_partenaire: bool = True
    infobulle_reglement: bool = True
    infobulle_etiquettes: bool = True
    infobulle_consommations: bool = True
    infobulle_notes: bool = True
    infobulle_notes_internes: bool = True
    infobulle_evenements: bool = True
    infobulle_coordonnees: bool = False
    infobulle_notes_client_facturation: bool = False


class CouleurImportanceOut(BaseModel):
    code: ImportanceEvenement
    libelle: str
    couleur: str
    couleur_defaut: str


class CouleurImportanceIn(SchemaBase):
    couleur: str
    libelle: str | None = None


# --- Chambres & Catalogues ---


class ChambreCreationIn(SchemaBase):
    nom: str
    position: int | None = None
    type_chambre_id: int | None = None
    occupation_chambre_id: int | None = None
    etage: int = 0
    chambres_virtuelles_ids: list[int] = Field(default_factory=list)
    non_vendable: bool = False


class ChambrePatchIn(SchemaBase):
    etage: int | None = None
    type_chambre_id: int | None = None
    occupation_chambre_id: int | None = None
    chambres_virtuelles_ids: list[int] | None = None
    non_vendable: bool | None = None
    etat: EtatChambre | None = None


class EtatChambreIn(SchemaBase):
    etat: EtatChambre


class OrdreChambresIn(SchemaBase):
    ordre: list[int]


class TypeChambreIn(SchemaBase):
    libelle: str
    nom_raccourci: str | None = None
    prix_defaut: float = 0
    prix_mini: float = 0
    channel_manager_uniquement: bool = False
    description: str = ""
    capacite: int | None = Field(default=None, description="Nombre maximal de personnes, enfants compris.")
    prix_maxi: float | None = Field(default=None, description="Prix maximum en euros (0 pour aucun).")
    nature: NatureHebergement | None = Field(default=None, description="Nature de l'hébergement.")


class ChambreVirtuelleIn(SchemaBase):
    type_chambre_id: int
    nom_raccourci: str
    prix_defaut: float
    prix_mini: float
    description: str = ""
    nom: str | None = Field(default=None, description="Nom complet de la chambre virtuelle.")
    capacite: int | None = Field(default=None, description="Nombre maximal de personnes, enfants compris.")
    enfants: int | None = Field(default=None, description="Nombre maximal d'enfants inclus dans la capacité.")
    baisse_disponibilite: int | None = Field(
        default=None,
        description="Chambres retirées de la disponibilité du type parent.",
    )
    prix_maxi: float | None = Field(default=None, description="Prix maximum en euros (0 pour aucun).")
    channel_manager_uniquement: bool | None = Field(
        default=None,
        description="Réservée au Channel Manager (invisible sur le moteur de réservation).",
    )


class ChambreVirtuelleMajIn(SchemaBase):
    nom_raccourci: str
    prix_defaut: float
    prix_mini: float
    description: str = ""
    nom: str | None = Field(default=None, description="Nom complet de la chambre virtuelle.")
    capacite: int | None = Field(default=None, description="Nombre maximal de personnes, enfants compris.")
    enfants: int | None = Field(default=None, description="Nombre maximal d'enfants inclus dans la capacité.")
    baisse_disponibilite: int | None = Field(
        default=None,
        description="Chambres retirées de la disponibilité du type parent.",
    )
    prix_maxi: float | None = Field(default=None, description="Prix maximum en euros (0 pour aucun).")
    channel_manager_uniquement: bool | None = Field(
        default=None,
        description="Réservée au Channel Manager (invisible sur le moteur de réservation).",
    )


class ResultatLectureTypesWubookOut(BaseModel):
    nb_types: int
    nb_chambres_virtuelles: int
    lue_le: datetime | None
    nb_ecarts: int


class OccupationChambreIn(SchemaBase):
    nombre_personnes: int = Field(ge=1)
    type_lits: str


# --- Clients ---


class ClientCreationIn(SchemaBase):
    nom: str
    email: str | None = None
    telephone: str | None = None
    adresse: str | None = None
    notes: str | None = None
    pays: str | None = None


class ClientPatchIn(SchemaBase):
    nom: str | None = None
    email: str | None = None
    telephone: str | None = None
    adresse: str | None = None
    notes: str | None = None
    pays: str | None = None


# --- Événements ---


class EvenementIn(SchemaBase):
    date_debut: date
    date_fin: date
    importance: ImportanceEvenement
    note: str = ""
    bloquer_reservations: bool = False
    chambres_ids: list[int] = Field(default_factory=list)
    toutes_chambres: bool = False


# --- Produits, Taxes de séjour, Étiquettes, Modes de paiement ---


class ProduitIn(SchemaBase):
    nom: str
    prix_unitaire_centimes: int
    taux_tva_pour_mille: int = 100
    recurrent: bool = False
    wubook_addon_id: int | None = None
    wubook_quantite_par_jour: bool = False
    categorie: CategorieProduit | None = None
    categorie_comptable_id: int | None = None


class ActifIn(SchemaBase):
    actif: bool


class TaxeSejourIn(SchemaBase):
    nom: str
    prix_unitaire_centimes: int = Field(ge=0)
    mode_calcul: ModeCalculTaxeSejour = ModeCalculTaxeSejour.par_adulte_et_nuit
    date_debut_validite: date | None = None
    date_fin_validite: date | None = None
    par_defaut: bool = False
    actif: bool = True
    wubook_addon_id: int | None = None


class TaxeSejourMajIn(SchemaBase):
    nom: str
    prix_unitaire_centimes: int = Field(ge=0)
    mode_calcul: ModeCalculTaxeSejour = ModeCalculTaxeSejour.par_adulte_et_nuit
    date_debut_validite: date | None = None
    date_fin_validite: date | None = None
    par_defaut: bool | None = None
    wubook_addon_id: int | None = None


class EtiquetteIn(SchemaBase):
    nom: str
    couleur: str


class ModePaiementCreationIn(SchemaBase):
    libelle: str
    ota: bool = False


class ModePaiementMajIn(SchemaBase):
    libelle: str
    ota: bool | None = None


# --- Réservations, Séjours, Consommations, Règlements ---


class SejourCreationIn(SchemaBase):
    chambre_id: int
    date_debut: date
    date_fin: date
    nom_client: str | None = None
    adultes: int = Field(default=1, ge=0)
    enfants: int = Field(default=0, ge=0)
    prix_nuit_centimes: int = Field(default=0, ge=0)
    type_chambre_id: int | None = None
    arrive: bool = False


class SejourPatchIn(SchemaBase):
    chambre_id: int | None = None
    date_debut: date | None = None
    date_fin: date | None = None
    adultes: int | None = Field(default=None, ge=0)
    enfants: int | None = Field(default=None, ge=0)
    prix_nuit_centimes: int | None = Field(default=None, ge=0)
    montant_total_centimes: int | None = Field(default=None, ge=0)
    nom_client: str | None = None
    type_chambre_id: int | None = None


class ArriveeIn(SchemaBase):
    arrive: bool


class DelogementIn(SchemaBase):
    deplacements: dict[int, int]
    verifier_seulement: bool = False


class ReservationCreationIn(SchemaBase):
    client_id: int | None = None
    statut: StatutReservation | None = None
    partenaire: str | None = None
    numero_reservation_partenaire: str | None = None
    nom_occupant: str | None = None
    telephone_occupant: str | None = None
    email_occupant: str | None = None
    heure_check_in: str | None = None
    heure_check_out: str | None = None
    notes: str | None = None
    notes_informatiques: str | None = None
    facturation: str | None = None
    sejours: list[SejourCreationIn] = Field(default_factory=list)


class ReservationPatchIn(SchemaBase):
    client_id: int | None = None
    statut: StatutReservation | None = None
    partenaire: str | None = None
    numero_reservation_partenaire: str | None = None
    nom_occupant: str | None = None
    telephone_occupant: str | None = None
    email_occupant: str | None = None
    heure_check_in: str | None = None
    heure_check_out: str | None = None
    notes: str | None = None
    notes_informatiques: str | None = None
    facturation: str | None = None
    # Champs client modifiables directement lorsque la réservation est liée à un client
    nom: str | None = None
    pays: str | None = None
    telephone: str | None = None
    email: str | None = None
    adresse: str | None = None
    notes_client: str | None = None


class AnnulationIn(SchemaBase):
    motif: str | None = None


class NoteReservationIn(SchemaBase):
    description: str


class TaxeSejourSejourCreationIn(SchemaBase):
    taxe_sejour_id: int
    statut_collecte: StatutCollecteTaxe = StatutCollecteTaxe.a_collecter
    motif_exoneration: str | None = None
    prix_unitaire_centimes: int | None = Field(default=None, ge=0)
    quantite_par_nuit: int | None = Field(default=None, ge=0)
    quantite: int | None = Field(default=None, ge=0)
    dates: list[date] | None = None


class TaxeSejourSejourPatchIn(SchemaBase):
    prix_unitaire_centimes: int | None = Field(default=None, ge=0)
    quantite_par_nuit: int | None = Field(default=None, ge=0)
    quantite: int | None = Field(default=None, ge=0)
    dates: list[date] | None = None
    statut_collecte: StatutCollecteTaxe | None = None
    motif_exoneration: str | None = None
    libelle: str | None = None


class ConsommationCreationIn(SchemaBase):
    produit_id: int | None = None
    libelle: str | None = None
    quantite: int = Field(default=1, ge=1)
    prix_unitaire_centimes: int | None = None


class ConsommationPatchIn(SchemaBase):
    quantite: int = Field(ge=1)
    prix_unitaire_centimes: int | None = None
    jour: date | None = None
    quantite_par_jour: int | None = Field(default=None, ge=1)


class ConsommationDateIn(SchemaBase):
    chambre_id: int
    jour: date
    coche: bool = True


class ConsommationChambreIn(SchemaBase):
    chambre_id: int


class ReglementCreationIn(SchemaBase):
    mode: str
    montant_centimes: int


class ReglementPatchIn(SchemaBase):
    mode: str
    montant_centimes: int
    jour: date


# --- Paiements en ligne ---


class LienPaiementCreationIn(SchemaBase):
    montant_centimes: int = Field(gt=0)
    motif: str
    type_operation: TypeOperationPaiement = TypeOperationPaiement.encaissement
    configuration_paiement_id: int | None = None
    expire_le: datetime | None = None
    duree_validite_heures: int = Field(default=72, ge=1, le=365 * 24)
    description_client: str | None = None


class LienPaiementEnvoiEmailIn(SchemaBase):
    email: str | None = None
    sujet: str | None = None
    message: str | None = None
    cc: list[str] = Field(default_factory=list)
    type_modele: TypeModeleEmailPaiement | None = None


class PreautorisationCaptureIn(SchemaBase):
    montant_centimes: int | None = Field(default=None, gt=0)


class RemboursementPropositionIn(SchemaBase):
    montant_centimes: int = Field(gt=0)
    motif: str


# --- Facturation & Devis ---


class DestinataireFactureIn(SchemaBase):
    type: TypeDestinataire = TypeDestinataire.particulier
    nom: str
    adresse: str
    adresse_facturation: str | None = None
    siren: str | None = None
    numero_tva: str | None = None
    reference_commande: str | None = None
    email: str | None = None


class SelectionFactureIn(SchemaBase):
    sejour_ids: list[int] = Field(default_factory=list)
    taxe_sejour_ids: list[int] = Field(default_factory=list)
    consommation_ids: list[int] = Field(default_factory=list)
    reglement_ids: list[int] = Field(default_factory=list)


class ApercuFactureIn(SchemaBase):
    destinataire: DestinataireFactureIn | None = None
    selection: SelectionFactureIn | None = None
    remplace_facture_uuid: str | None = None


class EmissionFactureIn(SchemaBase):
    destinataire: DestinataireFactureIn | None = None
    selection: SelectionFactureIn | None = None
    remplace_facture_uuid: str | None = None
    cle_idempotence: str | None = None


class EmissionAvoirIn(SchemaBase):
    cle_idempotence: str | None = None


PeriodePilotage = Literal[
    "personnalisee",
    "mois_en_cours",
    "mois_precedent",
    "7_derniers_jours",
    "30_derniers_jours",
    "30_prochains_jours",
    "annee_en_cours",
]


# --- Réservations Internet (File d'attente WuBook) ---


class FiltreStatutFileInternet(StrEnum):
    en_attente = "en_attente"
    ignoree = "ignoree"
    traitee = "traitee"
    tous = "tous"


class TarifNuitWubookOut(BaseModel):
    jour: date
    prix_centimes: int
    code_pension: str | None = None


class ChambreDemandeeWubookOut(BaseModel):
    wubook_room_id: int
    type_chambre_id: int | None
    type_chambre: str | None
    chambre_virtuelle_id: int | None
    chambre_virtuelle: str | None
    libelle: str
    date_debut: date
    date_fin: date
    nuits: int
    adultes: int
    enfants: int
    nom_occupant: str | None
    montant_hebergement_centimes: int
    taxe_sejour_estimee_centimes: int


class ChambreDemandeeDetailWubookOut(ChambreDemandeeWubookOut):
    tarifs_par_nuit: list[TarifNuitWubookOut]


class ConsommationWubookOut(BaseModel):
    libelle: str
    quantite: int
    prix_unitaire_centimes: int
    montant_centimes: int
    taux_tva_pour_mille: int
    petit_dejeuner_inclus: bool


class ReservationInternetResumeOut(BaseModel):
    rcode: int
    remplace_rcode: int | None
    numero_reservation_partenaire: str | None
    categorie: StatutReservationInternet
    categorie_libelle: str
    statut_file: StatutFileReservationInternet
    ignoree: bool
    statut_wubook: str
    date_debut: date
    date_fin: date
    nuits: int
    heure_arrivee: str | None
    partenaire: str | None
    id_channel: int
    nom_occupant: str | None
    adultes: int
    enfants: int
    personnes: int
    chambres_resume: str
    nb_chambres: int
    chambres: list[ChambreDemandeeWubookOut]
    montant_hebergement_centimes: int
    montant_consommations_centimes: int
    taxe_sejour_centimes: int
    montant_wubook_centimes: int
    montant_total_centimes: int
    devise: str | None
    date_reception: datetime | None
    telecharge_le: datetime | None
    date_traitement: datetime | None
    date_annulation: datetime | None
    deja_integree: bool
    statut_rapprochement: StatutRapprochementWubook
    reservation_id: int | None
    reservation_uuid: str | None
    reservation_statut: StatutReservation | None
    reservation_rcode: int | None


class ReservationInternetDetailOut(ReservationInternetResumeOut):
    chambres: list[ChambreDemandeeDetailWubookOut]
    email_occupant: str | None
    telephone_occupant: str | None
    pays: str | None
    codes_remplaces: list[int]
    consommations: list[ConsommationWubookOut]


class PageReservationsInternetOut(BaseModel):
    items: list[ReservationInternetResumeOut]
    total: int
    limit: int
    offset: int
    telecharge_le: datetime | None
    cache_present: bool


class ConsolidationTypeChambreJourOut(BaseModel):
    wubook_room_id: int | None
    type_chambre_id: int | None
    libelle: str
    chambres_nouvelles: int
    chambres_modifications: int
    chambres_annulations_sur_pms: int


class ConsolidationJourWubookOut(BaseModel):
    jour: date
    nb_dossiers_actifs: int
    nb_nouvelles: int
    nb_modifications: int
    nb_modifications_sur_pms: int
    nb_annulations: int
    nb_annulations_sur_pms: int
    chambres_nouvelles: int
    chambres_modifications: int
    chambres_annulations_sur_pms: int
    delta_chambres_estime: int
    montant_hebergement_nouvelles_centimes: int
    rcodes: list[int]
    par_type_chambre: list[ConsolidationTypeChambreJourOut]


class CompteursConsolidationWubookOut(BaseModel):
    total_file_active: int
    en_attente_nouvelles: int
    en_attente_modifications: int
    en_attente_annulations: int
    ignorees: int
    deja_integrees: int
    doublons_rcode_exclus: int


class ConsolidationWubookOut(BaseModel):
    date_debut: date
    date_fin: date
    telecharge_le: datetime | None
    cache_present: bool
    compteurs: CompteursConsolidationWubookOut
    rcodes_actifs: list[int]
    rcodes_nouvelles_hors_pms: list[int]
    rcodes_modifications_sur_pms: list[int]
    rcodes_annulations_sur_pms: list[int]
    par_date: list[ConsolidationJourWubookOut]


# --- Tarifs ---


class ChambreTarifOut(BaseModel):
    id: int
    wubook_id: int
    nom: str
    parent_wubook_id: int | None
    est_virtuelle: bool
    ancrage_wubook_id: int | None
    modifiable: bool
    prix_mini_centimes: int
    prix_maxi_centimes: int
    position: int


class PlanTarifaireOut(BaseModel):
    id: int
    wubook_id: int | None
    nom: str
    type_plan: TypePlanTarifaire
    modifiable: bool
    parent_id: int | None
    parent_nom: str | None
    variation_valeur: int | None
    variation_pourcent: bool
    variation_libelle: str | None
    statut: StatutPlan


class PlansTarifairesOut(BaseModel):
    periode_debut: date
    periode_fin: date
    wubook_tarifs_lus_le: datetime | None
    plans: list[PlanTarifaireOut]


class ColonneTarifOut(BaseModel):
    chambre_id: int
    wubook_id: int
    nom: str
    chambre_reelle: str | None
    suit: str | None
    variation_valeur: int | None
    variation_pourcent: bool
    ancree: bool
    modifiable: bool


class CelluleTarifOut(BaseModel):
    chambre_id: int
    wubook_id: int
    prix_centimes: int
    prix_wubook_centimes: int | None
    ecart_centimes: int | None
    origine_ecart: Origine | None
    exception: bool
    estimation: bool
    hors_limites: bool


class JourTarifsOut(BaseModel):
    jour: date
    prix: list[CelluleTarifOut]


class GrilleTarifsOut(BaseModel):
    plan: PlanTarifaireOut
    du: date
    au: date
    periode_debut: date
    periode_fin: date
    wubook_tarifs_lus_le: datetime | None
    chambres: list[ColonneTarifOut]
    jours: list[JourTarifsOut]


class ModificationPrixCelluleIn(SchemaBase):
    chambre_id: int
    jour: date
    prix_centimes: int | None = Field(default=None, ge=PRIX_MINI_CENTIMES, le=PRIX_MAXI_CENTIMES)
    saisie: str | None = None

    @model_validator(mode="after")
    def _verifier_valeur(self) -> ModificationPrixCelluleIn:
        if (self.prix_centimes is not None) == (self.saisie is not None):
            raise ValueError("Précisez exactement un des deux champs : `prix_centimes` ou `saisie`.")
        return self


class MajPrixCellulesIn(SchemaBase):
    modifications: list[ModificationPrixCelluleIn] = Field(min_length=1, max_length=15_000)
    arrondir: bool = False


class MajPrixPlageIn(SchemaBase):
    chambre_ids: list[int] = Field(min_length=1)
    du: date
    au: date
    prix_centimes: int | None = Field(default=None, ge=PRIX_MINI_CENTIMES, le=PRIX_MAXI_CENTIMES)
    saisie: str | None = None
    jours_semaine: list[int] | None = None
    arrondir: bool = False

    @model_validator(mode="after")
    def _verifier_plage(self) -> MajPrixPlageIn:
        if (self.prix_centimes is not None) == (self.saisie is not None):
            raise ValueError("Précisez exactement un des deux champs : `prix_centimes` ou `saisie`.")
        if self.jours_semaine is not None:
            if not self.jours_semaine:
                raise ValueError("`jours_semaine` ne peut pas être vide.")
            if any(jour < 0 or jour > 6 for jour in self.jours_semaine):
                raise ValueError("Chaque valeur de `jours_semaine` doit être comprise entre 0 (lundi) et 6 (dimanche).")
        return self


class ResultatMajPrixOut(BaseModel):
    plan_id: int
    nb_prix_modifies: int
    nb_cellules_planifiees: int
    wubook_envoye: bool
    wubook_planifie: bool
    wubook_statut: StatutSyncAutoTarif
    prochain_envoi_le: datetime | None


class ResultatEnvoiAutoTarifsOut(BaseModel):
    nb_plans: int
    nb_prix: int
    nb_non_retenus: int
    envoye_le: datetime


class EtatSyncTarifsOut(BaseModel):
    environnement: str
    upload_autorise: bool
    auto_active: bool
    wubook_tarifs_lus_le: datetime | None
    nb_ecarts_plans: int
    nb_ecarts_prix: int
    nb_cellules_en_attente: int
    plans_en_attente: list[int]
    prochain_envoi_le: datetime | None
    dernier_envoi_le: datetime | None
    dernier_resultat: ResultatEnvoiAutoTarifsOut | None
    derniere_erreur: str | None


class ResultatLectureTarifsWubookOut(BaseModel):
    nb_chambres_reelles: int
    nb_chambres_virtuelles: int
    nb_plans: int
    nb_prix: int
    lue_le: datetime | None
    nb_ecarts_plans: int
    nb_ecarts_prix: int
