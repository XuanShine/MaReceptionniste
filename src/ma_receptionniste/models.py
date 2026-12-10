from datetime import UTC, date, datetime
from datetime import date as Jour
from enum import StrEnum

from sqlalchemy import Index, UniqueConstraint
from sqlmodel import AutoString, Field, Relationship, SQLModel

# La base applique RESTRICT ou SET NULL. L'ORM ne réécrit pas les liens avant un DELETE.
_LA_BASE_DECIDE = {"passive_deletes": "all"}


class EtatChambre(StrEnum):
    pret = "pret"
    non_pret = "non_pret"


class StatutReservation(StrEnum):
    option_devis = "option_devis"
    confirmee = "confirmee"
    en_cours = "en_cours"
    parti = "parti"
    annulee = "annulee"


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


class User(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    email: str = Field(index=True, unique=True)
    nom: str
    password_hash: str
    cree_le: datetime = Field(default_factory=lambda: datetime.now(UTC))
    actif: bool = Field(default=True, sa_column_kwargs={"server_default": "1"})
    est_admin: bool = Field(default=False, sa_column_kwargs={"server_default": "0"})
    code_pin_hash: str | None = None

    historiques: list["Historique"] = Relationship(back_populates="user", sa_relationship_kwargs=_LA_BASE_DECIDE)


class TentativesReleve(SQLModel, table=True):
    __tablename__ = "tentatives_releve"

    cle: str = Field(primary_key=True)
    echecs: int = 0
    expire_le: float = Field(index=True)


class Client(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    nom: str = Field(index=True)
    pays: str | None = None
    telephone: str | None = None
    email: str | None = None
    adresse: str | None = None
    notes: str | None = None
    cree_le: datetime = Field(default_factory=lambda: datetime.now(UTC))

    reservations: list["Reservation"] = Relationship(back_populates="client", sa_relationship_kwargs=_LA_BASE_DECIDE)


class TypeChambre(SQLModel, table=True):
    __tablename__ = "type_chambre"

    id: int | None = Field(default=None, primary_key=True)
    wubook_id: int | None = None
    libelle: str = Field(unique=True)
    description: str = Field(default="", sa_column_kwargs={"server_default": ""})
    disponibilite: int = Field(default=0, sa_column_kwargs={"server_default": "0"})
    # L'unicité est un index, pas une contrainte de colonne : SQLite refuse UNIQUE dans un ALTER.
    nom_raccourci: str | None = Field(default=None, max_length=4)
    prix_defaut: float = Field(default=0, sa_column_kwargs={"server_default": "0"})
    prix_mini: float = Field(default=0, sa_column_kwargs={"server_default": "0"})
    channel_manager_uniquement: bool = Field(default=False, sa_column_kwargs={"server_default": "0"})

    chambres: list["Chambre"] = Relationship(back_populates="type_de_chambre", sa_relationship_kwargs=_LA_BASE_DECIDE)
    chambres_virtuelles: list["ChambreVirtuelle"] = Relationship(
        back_populates="type_de_chambre", sa_relationship_kwargs=_LA_BASE_DECIDE
    )


class ChambreChambreVirtuelle(SQLModel, table=True):
    __tablename__ = "chambre_chambre_virtuelle"

    chambre_id: int = Field(foreign_key="chambre.id", ondelete="CASCADE", primary_key=True)
    chambre_virtuelle_id: int = Field(
        foreign_key="chambre_virtuelle.id", ondelete="CASCADE", primary_key=True, index=True
    )


class ChambreVirtuelle(SQLModel, table=True):
    __tablename__ = "chambre_virtuelle"

    id: int | None = Field(default=None, primary_key=True)
    wubook_id: int | None = None
    type_chambre_id: int = Field(foreign_key="type_chambre.id", ondelete="RESTRICT", index=True)
    description: str = Field(default="", sa_column_kwargs={"server_default": ""})
    # Propre aux chambres virtuelles : pas le même espace d'unicité que TypeChambre.nom_raccourci.
    nom_raccourci: str = Field(max_length=4, unique=True)
    prix_defaut: float
    prix_mini: float

    type_de_chambre: TypeChambre = Relationship(back_populates="chambres_virtuelles")
    chambres: list["Chambre"] = Relationship(
        back_populates="chambres_virtuelles",
        link_model=ChambreChambreVirtuelle,
        sa_relationship_kwargs={"passive_deletes": True},
    )


class OccupationChambre(SQLModel, table=True):
    __tablename__ = "occupation_chambre"
    __table_args__ = (UniqueConstraint("nombre_personnes", "type_lits"),)

    id: int | None = Field(default=None, primary_key=True)
    nombre_personnes: int
    type_lits: str

    chambres: list["Chambre"] = Relationship(back_populates="occupation", sa_relationship_kwargs=_LA_BASE_DECIDE)


class EvenementChambre(SQLModel, table=True):
    __tablename__ = "evenement_chambre"

    evenement_id: int = Field(foreign_key="evenement.id", ondelete="CASCADE", primary_key=True)
    chambre_id: int = Field(foreign_key="chambre.id", ondelete="CASCADE", primary_key=True, index=True)


class Chambre(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    nom: str = Field(unique=True)
    position: int
    etage: int = Field(default=0, sa_column_kwargs={"server_default": "0"})
    etat: EtatChambre = Field(default=EtatChambre.non_pret, sa_type=AutoString)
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

    code: ImportanceEvenement = Field(primary_key=True, sa_type=AutoString)
    couleur: str
    libelle: str | None = None


class Evenement(SQLModel, table=True):
    __tablename__ = "evenement"

    id: int | None = Field(default=None, primary_key=True)
    date_debut: date = Field(index=True)
    date_fin: date = Field(index=True)
    importance: ImportanceEvenement = Field(sa_type=AutoString)
    note: str = Field(default="", sa_column_kwargs={"server_default": ""})
    bloquer_reservations: bool = Field(default=False, sa_column_kwargs={"server_default": "0"})
    toutes_chambres: bool = Field(default=False, sa_column_kwargs={"server_default": "0"})
    cree_le: datetime = Field(default_factory=lambda: datetime.now(UTC))

    chambres: list["Chambre"] = Relationship(
        back_populates="evenements",
        link_model=EvenementChambre,
        sa_relationship_kwargs={"passive_deletes": True},
    )


class Reservation(SQLModel, table=True):
    # L'unicité est un index, pas une contrainte de colonne : SQLite refuse UNIQUE dans un ALTER.
    __table_args__ = (Index("uq_reservation_rcode", "rcode", unique=True),)

    id: int | None = Field(default=None, primary_key=True)
    client_id: int | None = Field(default=None, foreign_key="client.id", index=True)
    rcode: int | None = None
    statut: StatutReservation = Field(default=StatutReservation.confirmee, sa_type=AutoString)
    date_creation: datetime = Field(default_factory=lambda: datetime.now(UTC))
    partenaire: str | None = None
    numero_reservation_partenaire: str | None = None
    # Une colonne NOT NULL ajoutée après coup a besoin d'un DEFAULT en base pour les lignes existantes.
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

    rcode: int = Field(primary_key=True)
    statut: str = Field(primary_key=True)


class AnnulationInternetTraitee(SQLModel, table=True):
    __tablename__ = "annulation_internet_traitee"

    rcode: int = Field(primary_key=True)


class Facture(SQLModel, table=True):
    __tablename__ = "facture"

    id: int | None = Field(default=None, primary_key=True)
    reservation_id: int = Field(foreign_key="reservation.id", ondelete="RESTRICT", index=True)
    numero: int = Field(unique=True)
    cle_idempotence: str = Field(unique=True)
    courante: bool = Field(default=True, sa_column_kwargs={"server_default": "1"})
    type_facture: TypeFacture = Field(
        default=TypeFacture.facture, sa_type=AutoString, sa_column_kwargs={"server_default": "facture"}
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

    sejour_id: int = Field(foreign_key="sejour.id", ondelete="CASCADE", primary_key=True)
    etiquette_id: int = Field(foreign_key="etiquette.id", ondelete="CASCADE", primary_key=True, index=True)


class Etiquette(SQLModel, table=True):
    __tablename__ = "etiquette"

    id: int | None = Field(default=None, primary_key=True)
    nom: str = Field(unique=True)
    couleur: str

    sejours: list["Sejour"] = Relationship(
        back_populates="etiquettes",
        link_model=SejourEtiquette,
        sa_relationship_kwargs={"passive_deletes": True},
    )


class Sejour(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    reservation_id: int = Field(foreign_key="reservation.id", index=True)
    chambre_id: int = Field(foreign_key="chambre.id", index=True)
    type_chambre_id: int | None = Field(default=None, foreign_key="type_chambre.id", ondelete="RESTRICT", index=True)
    date_debut: date = Field(index=True)
    date_fin: date = Field(index=True)
    nom_client: str | None = None
    adultes: int = Field(default=1, sa_column_kwargs={"server_default": "1"})
    enfants: int = Field(default=0, sa_column_kwargs={"server_default": "0"})
    prix_nuit_centimes: int = Field(default=0, sa_column_kwargs={"server_default": "0"})
    montant_total_centimes: int | None = None
    arrive: bool = Field(default=False, sa_column_kwargs={"server_default": "0"})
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
    __table_args__ = (Index("uq_taxe_sejour_wubook_addon_id", "wubook_addon_id", unique=True),)

    id: int | None = Field(default=None, primary_key=True)
    nom: str = Field(unique=True)
    prix_unitaire_centimes: int = Field(default=0, sa_column_kwargs={"server_default": "0"})
    mode_calcul: ModeCalculTaxeSejour = Field(
        default=ModeCalculTaxeSejour.par_adulte_et_nuit,
        sa_type=AutoString,
        sa_column_kwargs={"server_default": "par_adulte_et_nuit"},
    )
    date_debut_validite: date | None = None
    date_fin_validite: date | None = None
    par_defaut: bool = Field(default=False, sa_column_kwargs={"server_default": "0"})
    actif: bool = Field(default=True, sa_column_kwargs={"server_default": "1"})
    wubook_addon_id: int | None = None

    lignes_sejour: list["SejourTaxeSejour"] = Relationship(
        back_populates="taxe_sejour", sa_relationship_kwargs=_LA_BASE_DECIDE
    )


class SejourTaxeSejourDate(SQLModel, table=True):
    __tablename__ = "sejour_taxe_sejour_date"

    sejour_taxe_sejour_id: int = Field(foreign_key="sejour_taxe_sejour.id", ondelete="CASCADE", primary_key=True)
    date: Jour = Field(primary_key=True)


class SejourTaxeSejour(SQLModel, table=True):
    """Ligne de taxe de séjour rattachée à un séjour."""

    __tablename__ = "sejour_taxe_sejour"

    id: int | None = Field(default=None, primary_key=True)
    sejour_id: int = Field(foreign_key="sejour.id", ondelete="CASCADE", index=True)
    taxe_sejour_id: int | None = Field(default=None, foreign_key="taxe_sejour.id", ondelete="SET NULL", index=True)
    libelle: str
    prix_unitaire_centimes: int = Field(default=0, sa_column_kwargs={"server_default": "0"})
    mode_calcul: ModeCalculTaxeSejour = Field(
        default=ModeCalculTaxeSejour.par_adulte_et_nuit,
        sa_type=AutoString,
        sa_column_kwargs={"server_default": "par_adulte_et_nuit"},
    )
    quantite_par_nuit: int = Field(default=0, sa_column_kwargs={"server_default": "0"})
    quantite: int = Field(default=0, sa_column_kwargs={"server_default": "0"})
    statut_collecte: StatutCollecteTaxe = Field(
        default=StatutCollecteTaxe.a_collecter,
        sa_type=AutoString,
        sa_column_kwargs={"server_default": "a_collecter"},
    )
    motif_exoneration: str | None = None
    synchronisee: bool = Field(default=True, sa_column_kwargs={"server_default": "1"})
    facture_id: int | None = Field(default=None, foreign_key="facture.id", ondelete="RESTRICT", index=True)

    sejour: Sejour = Relationship(back_populates="taxes_sejour")
    taxe_sejour: TaxeSejour | None = Relationship(back_populates="lignes_sejour")
    facture: Facture | None = Relationship(back_populates="taxes_sejour")
    dates: list[SejourTaxeSejourDate] = Relationship(
        cascade_delete=True, sa_relationship_kwargs={"order_by": "SejourTaxeSejourDate.date"}
    )


class Produit(SQLModel, table=True):
    __table_args__ = (Index("uq_produit_wubook_addon_id", "wubook_addon_id", unique=True),)

    # Pas de lien vers Consommation : une vente copie le nom et le prix acceptés.
    id: int | None = Field(default=None, primary_key=True)
    nom: str = Field(unique=True)
    prix_unitaire_centimes: int = Field(sa_column_kwargs={"server_default": "0"})
    # Millièmes : 200 = 20 %, 100 = 10 %, 55 = 5,5 %, 21 = 2,1 %, 0 = exonéré.
    taux_tva_pour_mille: int = Field(default=100, sa_column_kwargs={"server_default": "100"})
    actif: bool = Field(default=True, sa_column_kwargs={"server_default": "1"})
    # Petit-déjeuner et autres produits suivis par jour de séjour.
    recurrent: bool = Field(default=False, sa_column_kwargs={"server_default": "0"})
    wubook_addon_id: int | None = None
    wubook_quantite_par_jour: bool = Field(default=False, sa_column_kwargs={"server_default": "0"})


class ConsommationDate(SQLModel, table=True):
    consommation_id: int = Field(foreign_key="consommation.id", ondelete="CASCADE", primary_key=True)
    date: Jour = Field(primary_key=True)


class Consommation(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    reservation_id: int = Field(foreign_key="reservation.id", index=True)
    chambre_id: int | None = Field(default=None, foreign_key="chambre.id", ondelete="SET NULL")
    # NULL pour les lignes historiques dont l'origine n'a jamais été enregistrée.
    importee_wubook: bool | None = False
    libelle: str
    quantite: int = 1
    quantite_par_jour: int | None = None
    # NOT NULL sur une table déjà créée : SQLite n'ajoute la colonne que s'il a un DEFAULT constant.
    prix_unitaire_centimes: int = Field(sa_column_kwargs={"server_default": "0"})
    # Copié à la vente : un changement de taux du produit ne réécrit pas une consommation déjà notée.
    taux_tva_pour_mille: int = Field(default=100, sa_column_kwargs={"server_default": "100"})
    date: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column_kwargs={"server_default": "1970-01-01 00:00:00"},
    )
    facture_id: int | None = Field(default=None, foreign_key="facture.id", ondelete="RESTRICT", index=True)

    reservation: Reservation = Relationship(back_populates="consommations")
    facture: Facture | None = Relationship(back_populates="consommations")
    dates: list[ConsommationDate] = Relationship(
        cascade_delete=True, sa_relationship_kwargs={"order_by": "ConsommationDate.date"}
    )


class ModePaiement(SQLModel, table=True):
    __tablename__ = "mode_paiement"

    code: str = Field(primary_key=True)
    libelle: str
    cle_libelle: str = Field(unique=True)
    actif: bool = True
    ota: bool = Field(default=False, sa_column_kwargs={"server_default": "0"})


class Reglement(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    reservation_id: int = Field(foreign_key="reservation.id", index=True)
    mode: str
    montant_centimes: int = Field(sa_column_kwargs={"server_default": "0"})
    date: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column_kwargs={"server_default": "1970-01-01 00:00:00"},
    )
    facture_id: int | None = Field(default=None, foreign_key="facture.id", ondelete="RESTRICT", index=True)

    reservation: Reservation = Relationship(back_populates="reglements")
    facture: Facture | None = Relationship(back_populates="reglements")


class Historique(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    reservation_id: int | None = Field(default=None, foreign_key="reservation.id", ondelete="SET NULL", index=True)
    user_id: int | None = Field(default=None, foreign_key="user.id", ondelete="SET NULL")
    description: str
    date: datetime

    reservation: Reservation | None = Relationship(back_populates="historiques")
    user: User | None = Relationship(back_populates="historiques")


class IdentiteFacturation(SQLModel, table=True):
    """Une seule ligne, id 1. Une facture émise en copie les champs : cette ligne ne les réécrit pas."""

    __tablename__ = "identite_facturation"

    id: int | None = Field(default=None, primary_key=True)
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
    taux_hebergement_pour_mille: int = Field(default=100, sa_column_kwargs={"server_default": "100"})
    delai_paiement_jours: int = Field(default=0, sa_column_kwargs={"server_default": "0"})
    conditions_paiement: str | None = None
    escompte: str | None = None
    penalites: str | None = None
    informations_supplementaires: str | None = None


class CompteurFacture(SQLModel, table=True):
    __tablename__ = "compteur_facture"

    id: int | None = Field(default=None, primary_key=True)
    dernier_numero: int = Field(default=0, sa_column_kwargs={"server_default": "0"})


class ModeleEmailFacturation(SQLModel, table=True):
    __tablename__ = "modele_email_facturation"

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
    afficher_partenaire: bool = True
    afficher_reglement: bool = True
    surligner_week_ends: bool = True
    infobulles_actives: bool = Field(default=True, sa_column_kwargs={"server_default": "1"})
    infobulle_delai_ms: int = Field(default=400, ge=0, le=2000, sa_column_kwargs={"server_default": "400"})
    infobulle_chambre_en_tete: bool = Field(default=True, sa_column_kwargs={"server_default": "1"})
    infobulle_occupation: bool = Field(default=True, sa_column_kwargs={"server_default": "1"})
    infobulle_chambre_groupe: bool = Field(default=True, sa_column_kwargs={"server_default": "1"})
    infobulle_horaires: bool = Field(default=True, sa_column_kwargs={"server_default": "1"})
    infobulle_partenaire: bool = Field(default=True, sa_column_kwargs={"server_default": "1"})
    infobulle_reglement: bool = Field(default=True, sa_column_kwargs={"server_default": "1"})
    infobulle_etiquettes: bool = Field(default=True, sa_column_kwargs={"server_default": "1"})
    infobulle_consommations: bool = Field(default=True, sa_column_kwargs={"server_default": "1"})
    infobulle_notes: bool = Field(default=True, sa_column_kwargs={"server_default": "1"})
    infobulle_notes_internes: bool = Field(default=True, sa_column_kwargs={"server_default": "1"})
    infobulle_evenements: bool = Field(default=True, sa_column_kwargs={"server_default": "1"})
    infobulle_coordonnees: bool = Field(default=False, sa_column_kwargs={"server_default": "0"})
    infobulle_notes_client_facturation: bool = Field(default=False, sa_column_kwargs={"server_default": "0"})


class ParametresPlanning(ReglagesPlanning, table=True):
    """Réglages de l'établissement enregistrés dans la ligne d'identifiant 1."""

    __tablename__ = "parametres_planning"

    id: int = Field(primary_key=True)


class Devis(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    reservation_id: int = Field(foreign_key="reservation.id", ondelete="RESTRICT", index=True)
    numero: str
    date_emission: date
    destinataire_nom: str
    total_a_payer_centimes: int
    pdf: bytes

    @property
    def nom_pdf(self) -> str:
        return f"devis-{self.numero}.pdf"


class LigneFacture(SQLModel, table=True):
    __tablename__ = "ligne_facture"
    __table_args__ = (UniqueConstraint("facture_id", "ordre"),)

    id: int | None = Field(default=None, primary_key=True)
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
    remise_centimes: int = Field(default=0, sa_column_kwargs={"server_default": "0"})
    taux_tva_pour_mille: int
    montant_ht_centimes: int
    montant_tva_centimes: int
    montant_ttc_centimes: int

    facture: Facture = Relationship(back_populates="lignes")


class VentilationTVA(SQLModel, table=True):
    __tablename__ = "ventilation_tva"
    __table_args__ = (UniqueConstraint("facture_id", "taux_tva_pour_mille"),)

    id: int | None = Field(default=None, primary_key=True)
    facture_id: int = Field(foreign_key="facture.id", ondelete="RESTRICT", index=True)
    taux_tva_pour_mille: int
    base_ht_centimes: int
    montant_tva_centimes: int

    facture: Facture = Relationship(back_populates="ventilations")


class ReglementFacture(SQLModel, table=True):
    __tablename__ = "reglement_facture"

    id: int | None = Field(default=None, primary_key=True)
    facture_id: int = Field(foreign_key="facture.id", ondelete="RESTRICT", index=True)
    reglement_id: int | None = Field(default=None, foreign_key="reglement.id", ondelete="SET NULL", index=True)
    date_reglement: date
    mode: str
    libelle_mode: str | None = None
    montant_centimes: int
    nature: NatureReglement = Field(sa_type=AutoString)

    facture: Facture = Relationship(back_populates="reglements_figes")
