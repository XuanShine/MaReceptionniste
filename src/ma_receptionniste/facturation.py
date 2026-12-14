"""L'argent d'un séjour, en centimes entiers, et l'émission d'une facture figée.

Les prix saisis sur le séjour sont TTC. Le HT et la TVA d'une ligne en sont dérivés
une seule fois, à l'aperçu, puis copiés. `sejour_id` désigne la réservation :
la fiche séjour facture la réservation, pas une ligne de chambre.
"""

import hashlib
import json
import os
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload
from sqlmodel import Session, func, select

from ma_receptionniste.db import get_session
from ma_receptionniste.models import (
    LIBELLES_MODES_PAR_DEFAUT,
    CategorieLigne,
    Chambre,
    Consommation,
    FormeJuridique,
    Historique,
    Hotel,
    NatureReglement,
    RegimeTVA,
    Reglement,
    Reservation,
    Sejour,
    SejourTaxeSejour,
    StatutCollecteTaxe,
    StatutReservation,
    TypeDestinataire,
    TypeFacture,
)
from ma_receptionniste.models import (
    Facture as FactureTable,
)
from ma_receptionniste.models import (
    IdentiteFacturation as IdentiteTable,
)
from ma_receptionniste.models import (
    LigneFacture as LigneTable,
)
from ma_receptionniste.models import (
    ReglementFacture as ReglementTable,
)
from ma_receptionniste.models import (
    VentilationTVA as VentilationTable,
)
from ma_receptionniste.modes_paiement import libelles_modes, modes_en_session
from ma_receptionniste.taxes_sejour import montant_taxes_sejour
from ma_receptionniste.tenant import exiger_hotel_id, hotel_id_courant

# Taux français, en millièmes. 100 = 10 %.
TAUX_TVA_POUR_MILLE = (0, 21, 55, 100, 200)
TAUX_TVA_DEFAUT = 100
MESSAGE_SOLDE_NEGATIF_REGLEMENT = (
    "Montant à payer négatif. Désélectionnez le règlement. "
    'Vous pouvez imprimer la facture avec un montant à payer et écrire "Réglé" avec un coup de tampon.'
)
FORMES_AVEC_CAPITAL = frozenset(
    {FormeJuridique.eurl, FormeJuridique.sarl, FormeJuridique.sasu, FormeJuridique.sas, FormeJuridique.sa}
)
LIBELLE_FORME = {
    FormeJuridique.ei: "Entrepreneur individuel",
    FormeJuridique.eurl: "EURL",
    FormeJuridique.sarl: "SARL",
    FormeJuridique.sasu: "SASU",
    FormeJuridique.sas: "SAS",
    FormeJuridique.sa: "SA",
    FormeJuridique.sci: "SCI",
    FormeJuridique.association: "Association",
    FormeJuridique.autre: "Autre",
}
LIBELLES_REGIME_TVA = {
    RegimeTVA.assujetti: "Assujetti à la TVA",
    RegimeTVA.franchise: "Franchise en base",
    RegimeTVA.exonere: "Exonéré",
}
LIBELLE_NATURE = {
    NatureReglement.paiement: "Paiement",
    NatureReglement.remboursement: "Remboursement",
}
MENTION_40 = "indemnité forfaitaire de recouvrement de 40 €"

TAXE_SEJOUR_CENTIMES = int(os.environ.get("TAXE_SEJOUR_CENTIMES") or "200")


def _hotel_id_session(session: Session | None) -> int | None:
    if session is not None and session.info.get("hotel_id") is not None:
        return int(session.info["hotel_id"])
    return hotel_id_courant()


def fuseau_hotel(session: Session | None = None) -> ZoneInfo:
    hid = _hotel_id_session(session)
    tz_nom = None
    if hid is not None:
        if session is not None:
            tz_nom = session.exec(select(Hotel.timezone).where(Hotel.id == hid)).first()
        else:
            with get_session(hid) as s:
                tz_nom = s.exec(select(Hotel.timezone).where(Hotel.id == hid)).first()
    try:
        return ZoneInfo(tz_nom or "Europe/Paris")
    except Exception:
        return ZoneInfo("Europe/Paris")


def heure_hotel(session: Session | None = None) -> datetime:
    return datetime.now(fuseau_hotel(session))


def aujourd_hui_hotel(session: Session | None = None) -> date:
    return heure_hotel(session).date()


def taxe_sejour_hotel(session: Session | None = None) -> int:
    hid = _hotel_id_session(session)
    if hid is None:
        return TAXE_SEJOUR_CENTIMES
    if session is not None:
        valeur = session.exec(select(Hotel.taxe_sejour_centimes).where(Hotel.id == hid)).first()
    else:
        with get_session(hid) as s:
            valeur = s.exec(select(Hotel.taxe_sejour_centimes).where(Hotel.id == hid)).first()
    return TAXE_SEJOUR_CENTIMES if valeur is None else int(valeur)


def lire_taxe_sejour_hotel() -> int:
    hid = exiger_hotel_id()
    with get_session(hid) as session:
        return taxe_sejour_hotel(session)


def enregistrer_taxe_sejour_hotel(centimes_valeur: int) -> None:
    if isinstance(centimes_valeur, bool) or not isinstance(centimes_valeur, int) or centimes_valeur < 0:
        raise EmissionImpossible("La taxe de séjour doit être un entier positif ou nul.")
    hid = exiger_hotel_id()
    with get_session(hid) as session:
        hotel = session.get(Hotel, hid)
        if hotel is None:
            raise EmissionImpossible("Hôtel introuvable.")
        hotel.taxe_sejour_centimes = centimes_valeur
        session.add(hotel)
        session.commit()

_ESPACE_FINE = "\u202f"
_ESPACE_INSECABLE = "\u00a0"


@dataclass(frozen=True)
class Totaux:
    hebergement: int
    taxe_sejour: int
    consommations: int
    total: int
    regle: int
    solde: int


def nuits(debut: date, fin: date) -> int:
    """date_fin est le matin du départ : elle ne compte pas."""
    return (fin - debut).days


def montant_ligne(prix_nuit_centimes: int, nuits: int, *, montant_total_centimes: int | None = None) -> int:
    return prix_nuit_centimes * nuits if montant_total_centimes is None else montant_total_centimes


def prix_nuit_depuis_montant(montant_centimes: int, nuits: int) -> int:
    """Calcule le prix par nuit en centimes (arrondi half-up) à partir du montant total."""
    if nuits <= 0:
        raise ValueError("Le nombre de nuits doit être strictement positif")
    return int((Decimal(montant_centimes) / Decimal(nuits)).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def taxe_sejour(adultes: int, nuits: int, tarif_centimes: int | None = None) -> int:
    """Les mineurs sont exonérés : seuls les adultes paient, par nuit."""
    if tarif_centimes is None:
        tarif = taxe_sejour_hotel() if hotel_id_courant() is not None else TAXE_SEJOUR_CENTIMES
    else:
        tarif = tarif_centimes
    return adultes * nuits * tarif


def montant_sejour(sejour: Sejour) -> int:
    return montant_ligne(
        sejour.prix_nuit_centimes,
        nuits(sejour.date_debut, sejour.date_fin),
        montant_total_centimes=sejour.montant_total_centimes,
    )


def taxe_du_sejour(sejour: Sejour, tarif_centimes: int | None = None) -> int:
    if sejour.id is None and not sejour.taxes_sejour:
        return taxe_sejour(sejour.adultes, nuits(sejour.date_debut, sejour.date_fin), tarif_centimes=tarif_centimes)
    return montant_taxes_sejour(sejour.taxes_sejour)


def montant_consommation(consommation: Consommation) -> int:
    return consommation.quantite * consommation.prix_unitaire_centimes


def totaux(
    lignes: Iterable[Sejour],
    consommations: Iterable[Consommation],
    reglements: Iterable[Reglement],
    *,
    tarif_taxe_centimes: int | None = None,
) -> Totaux:
    lignes = list(lignes)
    hebergement = sum(montant_sejour(ligne) for ligne in lignes)
    taxe = sum(taxe_du_sejour(ligne, tarif_centimes=tarif_taxe_centimes) for ligne in lignes)
    extras = sum(montant_consommation(consommation) for consommation in consommations)
    total = hebergement + taxe + extras
    regle = sum(reglement.montant_centimes for reglement in reglements)
    return Totaux(
        hebergement=hebergement,
        taxe_sejour=taxe,
        consommations=extras,
        total=total,
        regle=regle,
        solde=total - regle,
    )


def format_euros(centimes: int) -> str:
    signe = "-" if centimes < 0 else ""
    euros, reste = divmod(abs(centimes), 100)
    milliers = f"{euros:,}".replace(",", _ESPACE_FINE)
    return f"{signe}{milliers},{reste:02d}{_ESPACE_INSECABLE}€"


def centimes(euros: float | int | str) -> int:
    """Convertit une saisie en euros (champ numérique) sans passer par l'arrondi binaire d'un float."""
    return int((Decimal(str(euros)) * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def libelle_taux(taux_pour_mille: int) -> str:
    entier, dixieme = divmod(taux_pour_mille, 10)
    texte = f"{entier},{dixieme}" if dixieme else str(entier)
    return f"{texte}{_ESPACE_FINE}%"


class EmissionImpossible(ValueError):
    """L'aperçu ou l'émission est refusé."""


class MentionsManquantes(EmissionImpossible):
    def __init__(self, mentions: Sequence[str]) -> None:
        self.mentions = tuple(mentions)
        super().__init__("Mention obligatoire manquante : " + ", ".join(self.mentions))


class ApercuPerime(EmissionImpossible):
    def __init__(self) -> None:
        super().__init__("Les données ont changé depuis l'aperçu. Affichez un nouvel aperçu avant d'enregistrer.")


class RemplacementInterdit(EmissionImpossible):
    """Un avoir serait nécessaire. Ce parcours n'existe pas."""


class PdfIndisponible(EmissionImpossible):
    def __init__(self, message: str = "La facture est enregistrée, mais le PDF n'a pas pu être produit.") -> None:
        super().__init__(message)


@dataclass(frozen=True)
class IdentiteFacturation:
    nom_commercial: str | None
    denomination: str | None
    forme_juridique: FormeJuridique | None
    capital_centimes: int | None
    adresse_siege: str | None
    adresse_facturation: str | None
    siren: str | None
    siret: str | None
    immatriculation: str | None
    numero_tva: str | None
    regime_tva: RegimeTVA | None
    taux_hebergement_pour_mille: int
    delai_paiement_jours: int
    conditions_paiement: str | None
    escompte: str | None
    penalites: str | None
    # None identifie une fiche antérieure au champ libre. Une chaîne vide est un choix enregistré.
    informations_supplementaires: str | None = None

    @property
    def nom(self) -> str:
        if self.informations_supplementaires is None:
            return self.denomination or self.nom_commercial or ""
        return self.denomination or ""

    @property
    def adresse(self) -> str:
        if self.informations_supplementaires is None:
            return self.adresse_siege or self.adresse_facturation or ""
        return self.adresse_siege or ""

    @property
    def complements(self) -> str:
        if self.informations_supplementaires is not None:
            return self.informations_supplementaires
        lignes: list[str] = []
        if self.nom_commercial and self.nom_commercial != self.nom:
            lignes.append(self.nom_commercial)
        if self.forme_juridique is not None:
            forme = LIBELLE_FORME[self.forme_juridique]
            if self.forme_juridique in FORMES_AVEC_CAPITAL and self.capital_centimes is not None:
                forme = f"{forme} au capital de {format_euros(self.capital_centimes)}"
            lignes.append(forme)
        if self.adresse_facturation and self.adresse_facturation != self.adresse:
            lignes.append(f"Adresse de facturation : {self.adresse_facturation}")
        if self.siren:
            lignes.append(f"SIREN {self.siren}")
        if self.immatriculation:
            lignes.append(self.immatriculation)
        if self.regime_tva is RegimeTVA.assujetti and self.numero_tva:
            lignes.append(f"N° TVA {self.numero_tva}")
        return "\n".join(lignes)


@dataclass(frozen=True)
class DestinataireFacture:
    type: TypeDestinataire
    nom: str
    adresse: str
    adresse_facturation: str | None
    siren: str | None
    numero_tva: str | None
    reference_commande: str | None
    email: str | None = None


@dataclass(frozen=True)
class LigneFacture:
    categorie: CategorieLigne
    libelle: str
    periode_debut: date | None
    periode_fin: date | None
    quantite: int
    prix_unitaire_ht_centimes: int
    prix_unitaire_ttc_centimes: int
    remise_centimes: int
    taux_tva_pour_mille: int
    montant_ht_centimes: int
    montant_tva_centimes: int
    montant_ttc_centimes: int
    sejour_id: int | None = None
    sejour_taxe_sejour_id: int | None = None
    consommation_id: int | None = None


@dataclass(frozen=True)
class VentilationTVA:
    taux_tva_pour_mille: int
    base_ht_centimes: int
    montant_tva_centimes: int


@dataclass(frozen=True)
class ReglementConstate:
    date: date
    mode: str
    montant_centimes: int
    nature: NatureReglement
    libelle_mode: str | None = None
    reglement_id: int | None = None

    @property
    def libelle(self) -> str:
        return self.libelle_mode or LIBELLES_MODES_PAR_DEFAUT.get(self.mode, self.mode)


@dataclass(frozen=True)
class SelectionFacture:
    sejour_ids: tuple[int, ...] = ()
    taxe_sejour_ids: tuple[int, ...] = ()
    consommation_ids: tuple[int, ...] = ()
    reglement_ids: tuple[int, ...] = ()


@dataclass(frozen=True)
class ElementsAFacturer:
    sejour_id: int
    sejours: tuple[dict, ...]
    consommations: tuple[dict, ...]
    taxes_sejour: tuple[dict, ...]
    reglements: tuple[dict, ...]
    destinataire_texte_defaut: str
    email_defaut: str
    destinataire: DestinataireFacture

    @property
    def a_elements_facturables(self) -> bool:
        return bool(self.sejours or self.consommations or self.taxes_sejour)


@dataclass(frozen=True)
class TotauxFacture:
    ventilations: tuple[VentilationTVA, ...]
    total_ht_centimes: int
    total_tva_centimes: int
    total_prestations_ttc_centimes: int
    taxe_sejour_centimes: int
    total_a_payer_centimes: int
    montant_regle_centimes: int
    solde_centimes: int


@dataclass(frozen=True)
class ApercuFacture:
    sejour_id: int
    destinataire: DestinataireFacture
    identite: IdentiteFacturation
    lignes: tuple[LigneFacture, ...]
    reglements: tuple[ReglementConstate, ...]
    totaux: TotauxFacture
    date_prestation: date | None
    remplace_id: int | None
    remplace_numero: int | None
    remplace_date: date | None
    empreinte: str
    selection: SelectionFacture = field(default_factory=SelectionFacture)
    sejour_reference: str = ""
    sejour_periode: str = ""


@dataclass(frozen=True)
class Devis:
    numero: str
    date_emission: date
    destinataire: DestinataireFacture
    identite: IdentiteFacturation
    lignes: tuple[LigneFacture, ...]
    reglements: tuple[ReglementConstate, ...]
    totaux: TotauxFacture
    date_prestation: date | None


@dataclass(frozen=True)
class Facture:
    id: int
    uuid: str
    sejour_id: int
    numero: int
    date_emission: date
    date_prestation: date | None
    date_echeance: date
    courante: bool
    destinataire: DestinataireFacture
    identite: IdentiteFacturation
    lignes: tuple[LigneFacture, ...]
    reglements: tuple[ReglementConstate, ...]
    totaux: TotauxFacture
    remplace_id: int | None
    remplace_numero: int | None
    remplace_date: date | None
    pdf_empreinte: str | None
    pdf_chemin: str | None = None
    type_facture: TypeFacture = TypeFacture.facture
    annule_facture_id: int | None = None
    annule_facture_numero: int | None = None
    annule_facture_date: date | None = None
    est_annulee: bool = False
    sejour_reference: str | None = None
    sejour_periode: str | None = None


@dataclass(frozen=True)
class NumeroSansArchive:
    sejour_id: int
    numero: int
    date_facture: date | None


def identite_vide() -> IdentiteFacturation:
    return IdentiteFacturation(
        nom_commercial=None,
        denomination=None,
        forme_juridique=None,
        capital_centimes=None,
        adresse_siege=None,
        adresse_facturation=None,
        siren=None,
        siret=None,
        immatriculation=None,
        numero_tva=None,
        regime_tva=None,
        taux_hebergement_pour_mille=TAUX_TVA_DEFAUT,
        delai_paiement_jours=0,
        conditions_paiement=None,
        escompte=None,
        penalites=None,
    )


def ht_depuis_ttc(ttc_centimes: int, taux_pour_mille: int) -> int:
    """Le prix commercial est TTC. Le HT est arrondi au centime, half-up."""
    if taux_pour_mille == 0:
        return ttc_centimes
    ht = Decimal(ttc_centimes) * Decimal(1000) / Decimal(1000 + taux_pour_mille)
    return int(ht.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def ligne_ttc(
    categorie: CategorieLigne,
    libelle: str,
    quantite: int,
    prix_unitaire_ttc_centimes: int,
    taux_tva_pour_mille: int,
    *,
    periode_debut: date | None = None,
    periode_fin: date | None = None,
    remise_centimes: int = 0,
    autoriser_negatif: bool = False,
    sejour_id: int | None = None,
    sejour_taxe_sejour_id: int | None = None,
    consommation_id: int | None = None,
) -> LigneFacture:
    if isinstance(quantite, bool) or not isinstance(quantite, int) or quantite <= 0:
        raise EmissionImpossible("La quantité doit être un entier supérieur à 0")
    if isinstance(prix_unitaire_ttc_centimes, bool) or not isinstance(prix_unitaire_ttc_centimes, int):
        raise EmissionImpossible("Le prix doit être un entier de centimes")
    if remise_centimes < 0 or (not autoriser_negatif and prix_unitaire_ttc_centimes < 0):
        raise EmissionImpossible("Un montant de facture ne peut pas être négatif")
    if taux_tva_pour_mille not in TAUX_TVA_POUR_MILLE:
        raise EmissionImpossible("Le taux de TVA n'est pas reconnu")
    montant_ttc = quantite * prix_unitaire_ttc_centimes - remise_centimes
    if not autoriser_negatif and montant_ttc < 0:
        raise EmissionImpossible("La remise dépasse le montant de la ligne")
    montant_ht = ht_depuis_ttc(montant_ttc, taux_tva_pour_mille)
    return LigneFacture(
        categorie=categorie,
        libelle=libelle,
        periode_debut=periode_debut,
        periode_fin=periode_fin,
        quantite=quantite,
        prix_unitaire_ht_centimes=ht_depuis_ttc(prix_unitaire_ttc_centimes, taux_tva_pour_mille),
        prix_unitaire_ttc_centimes=prix_unitaire_ttc_centimes,
        remise_centimes=remise_centimes,
        taux_tva_pour_mille=taux_tva_pour_mille,
        montant_ht_centimes=montant_ht,
        montant_tva_centimes=montant_ttc - montant_ht,
        montant_ttc_centimes=montant_ttc,
        sejour_id=sejour_id,
        sejour_taxe_sejour_id=sejour_taxe_sejour_id,
        consommation_id=consommation_id,
    )


def calculer_totaux(lignes: Sequence[LigneFacture]) -> TotauxFacture:
    prestations_lignes = [ligne for ligne in lignes if ligne.categorie is not CategorieLigne.taxe_sejour]
    taxe_lignes = [ligne for ligne in lignes if ligne.categorie is CategorieLigne.taxe_sejour]
    bases: dict[int, list[int]] = {}
    for ligne in prestations_lignes:
        base, tva = bases.setdefault(ligne.taux_tva_pour_mille, [0, 0])
        bases[ligne.taux_tva_pour_mille] = [base + ligne.montant_ht_centimes, tva + ligne.montant_tva_centimes]
    ventilations = tuple(VentilationTVA(taux, montants[0], montants[1]) for taux, montants in sorted(bases.items()))
    total_ht = sum(ventilation.base_ht_centimes for ventilation in ventilations)
    total_tva = sum(ventilation.montant_tva_centimes for ventilation in ventilations)
    prestations = sum(ligne.montant_ttc_centimes for ligne in prestations_lignes)
    taxe = sum(ligne.montant_ttc_centimes for ligne in taxe_lignes)
    a_payer = prestations + taxe
    return TotauxFacture(
        ventilations=ventilations,
        total_ht_centimes=total_ht,
        total_tva_centimes=total_tva,
        total_prestations_ttc_centimes=prestations,
        taxe_sejour_centimes=taxe,
        total_a_payer_centimes=a_payer,
        montant_regle_centimes=0,
        solde_centimes=a_payer,
    )


def appliquer_taxe_et_reglements(
    totaux_lignes: TotauxFacture, taxe_sejour_centimes: int, reglements: Sequence[ReglementConstate]
) -> TotauxFacture:
    """La taxe de séjour reste hors base de TVA. Elle s'ajoute après les prestations."""
    regle = sum(reglement.montant_centimes for reglement in reglements)
    a_payer = totaux_lignes.total_prestations_ttc_centimes + taxe_sejour_centimes
    return replace(
        totaux_lignes,
        taxe_sejour_centimes=taxe_sejour_centimes,
        total_a_payer_centimes=a_payer,
        montant_regle_centimes=regle,
        solde_centimes=a_payer - regle,
    )


def normaliser_identite(identite: IdentiteFacturation) -> IdentiteFacturation:
    return replace(
        identite,
        nom_commercial=_vide(identite.nom_commercial),
        denomination=_vide(identite.denomination),
        adresse_siege=_vide(identite.adresse_siege),
        adresse_facturation=_vide(identite.adresse_facturation),
        siren=_code(identite.siren),
        siret=_code(identite.siret),
        immatriculation=_vide(identite.immatriculation),
        numero_tva=_tva(identite.numero_tva),
        conditions_paiement=_vide(identite.conditions_paiement),
        escompte=_vide(identite.escompte),
        penalites=_vide(identite.penalites),
        informations_supplementaires=(
            None if identite.informations_supplementaires is None else identite.informations_supplementaires.strip()
        ),
    )


def normaliser_destinataire(destinataire: DestinataireFacture) -> DestinataireFacture:
    return replace(
        destinataire,
        nom=_vide(destinataire.nom) or "",
        adresse=_vide(destinataire.adresse) or "",
        adresse_facturation=_vide(destinataire.adresse_facturation),
        siren=_code(destinataire.siren),
        numero_tva=_tva(destinataire.numero_tva),
        reference_commande=_vide(destinataire.reference_commande),
        email=_vide(destinataire.email),
    )


def valider_identite_facturation(identite: IdentiteFacturation) -> None:
    propre = normaliser_identite(identite)
    _verifier_format_identite(propre)
    mentions: list[str] = []
    if not propre.nom:
        mentions.append("nom de l'hôtel")
    if not propre.adresse:
        mentions.append("adresse de l'hôtel")
    if not propre.siret and not (propre.informations_supplementaires is None and propre.siren):
        mentions.append("SIRET")
    if propre.regime_tva is None:
        mentions.append("régime de TVA")
    if mentions:
        raise MentionsManquantes(mentions)


def lire_identite() -> IdentiteFacturation:
    with get_session() as session:
        return _identite_de_session(session)


def enregistrer_identite(identite: IdentiteFacturation) -> None:
    propre = normaliser_identite(identite)
    _verifier_format_identite(propre)
    hotel_id = exiger_hotel_id()
    with get_session(hotel_id) as session:
        ligne = session.get(IdentiteTable, hotel_id)
        if ligne is None:
            ligne = IdentiteTable(hotel_id=hotel_id)
        _copier_identite(ligne, propre)
        session.add(ligne)
        session.commit()


def email_du_sejour(sejour_id: int) -> str:
    with get_session() as session:
        reservation = session.get(Reservation, sejour_id)
        if reservation is None:
            return ""
        return _email_reservation(reservation)


def destinataire_de_sejour(sejour_id: int) -> DestinataireFacture:
    with get_session() as session:
        reservation = session.get(Reservation, sejour_id)
        if reservation is None:
            raise EmissionImpossible("Réservation introuvable")
        return _destinataire_reservation(reservation)


def destinataire_depuis_saisie(
    texte: str,
    email: str = "",
    base: DestinataireFacture | None = None,
) -> DestinataireFacture:
    lignes = (texte or "").splitlines()
    while lignes and not lignes[0].strip():
        lignes.pop(0)
    while lignes and not lignes[-1].strip():
        lignes.pop()
    nom = lignes[0].strip() if lignes else ""
    adresse = "\n".join(ligne.rstrip() for ligne in lignes[1:]).strip()
    modele = base or DestinataireFacture(
        type=TypeDestinataire.particulier,
        nom="",
        adresse="",
        adresse_facturation=None,
        siren=None,
        numero_tva=None,
        reference_commande=None,
    )
    return replace(modele, nom=nom, adresse=adresse, email=_vide(email))


def _email_reservation(reservation: Reservation) -> str:
    if reservation.client is not None:
        return (reservation.client.email or "").strip() or (reservation.email_occupant or "").strip()
    return (reservation.email_occupant or "").strip()


def _premier_nom_sejour(reservation: Reservation) -> str:
    for sejour in sorted(reservation.sejours, key=lambda item: (item.date_debut, item.id or 0)):
        nom = (sejour.nom_client or "").strip()
        if nom:
            return nom
    return ""


def _destinataire_reservation(reservation: Reservation, *, nom_par_defaut: str = "") -> DestinataireFacture:
    if reservation.client is not None:
        nom = (reservation.client.nom or "").strip() or nom_par_defaut.strip()
        adresse = (reservation.client.adresse or "").strip()
    else:
        nom = (reservation.nom_occupant or "").strip() or _premier_nom_sejour(reservation) or nom_par_defaut.strip()
        adresse = ""
    return DestinataireFacture(
        type=TypeDestinataire.particulier,
        nom=nom,
        adresse=adresse,
        adresse_facturation=None,
        siren=None,
        numero_tva=None,
        reference_commande=None,
        email=_vide(_email_reservation(reservation)),
    )


def _texte_destinataire_defaut(destinataire: DestinataireFacture) -> str:
    if destinataire.nom and destinataire.adresse:
        return f"{destinataire.nom}\n{destinataire.adresse}"
    return destinataire.nom or destinataire.adresse


def elements_a_facturer(sejour_id: int) -> ElementsAFacturer:
    with get_session() as session:
        reservation = _charger(session, sejour_id)
        if reservation is None:
            raise EmissionImpossible("Réservation introuvable")
        if reservation.statut == StatutReservation.annulee:
            raise EmissionImpossible("Une réservation annulée ne peut pas être facturée")
        if _est_legacy_sans_archive(session, reservation):
            raise EmissionImpossible("Une facture est déjà émise pour ce séjour")
        sejours_tries = sorted(reservation.sejours, key=lambda item: (item.date_debut, item.id or 0))
        sejours_dispos = tuple(
            {
                "id": sejour.id,
                "libelle": _libelle_ligne_sejour(sejour),
                "chambre_nom": sejour.chambre.nom,
                "date_debut": sejour.date_debut,
                "date_fin": sejour.date_fin,
                "nuits": nuits(sejour.date_debut, sejour.date_fin),
                "montant_centimes": montant_sejour(sejour),
            }
            for sejour in sejours_tries
            if sejour.id is not None and sejour.facture_id is None and nuits(sejour.date_debut, sejour.date_fin) > 0
        )
        consommations_dispos = tuple(
            {
                "id": consommation.id,
                "libelle": consommation.libelle,
                "quantite": consommation.quantite,
                "prix_unitaire_centimes": consommation.prix_unitaire_centimes,
                "taux_tva_pour_mille": consommation.taux_tva_pour_mille,
                "montant_centimes": montant_consommation(consommation),
                "date": _jour(consommation.date),
            }
            for consommation in sorted(reservation.consommations, key=lambda item: (item.date, item.id or 0))
            if consommation.id is not None
            and consommation.facture_id is None
            and not (consommation.quantite == 0 and consommation.quantite_par_jour is not None)
        )
        taxes_dispos = tuple(
            _dict_taxe_a_facturer(sejour, taxe)
            for sejour in sejours_tries
            for taxe in _taxes_triees(sejour)
            if taxe.id is not None
            and taxe.facture_id is None
            and not (
                StatutCollecteTaxe(str(taxe.statut_collecte)) is StatutCollecteTaxe.a_collecter and taxe.quantite <= 0
            )
        )
        libelles = libelles_modes(modes_en_session(session))
        reglements_dispos = tuple(
            {
                "id": reglement.id,
                "date": _jour(reglement.date),
                "mode": reglement.mode,
                "libelle_mode": libelles.get(reglement.mode, reglement.mode),
                "montant_centimes": reglement.montant_centimes,
            }
            for reglement in sorted(reservation.reglements, key=lambda item: (item.date, item.id or 0))
            if reglement.id is not None and reglement.facture_id is None
        )
        destinataire = _destinataire_reservation(reservation)
    return ElementsAFacturer(
        sejour_id=sejour_id,
        sejours=sejours_dispos,
        consommations=consommations_dispos,
        taxes_sejour=taxes_dispos,
        reglements=reglements_dispos,
        destinataire_texte_defaut=_texte_destinataire_defaut(destinataire),
        email_defaut=destinataire.email or "",
        destinataire=destinataire,
    )


def preparer_apercu(
    sejour_id: int,
    destinataire: DestinataireFacture,
    *,
    selection: SelectionFacture | None = None,
    remplace_id: int | None = None,
) -> ApercuFacture:
    with get_session() as session:
        reservation = _charger(session, sejour_id)
        if reservation is None:
            raise EmissionImpossible("Réservation introuvable")
        return _composer(session, reservation, destinataire, remplace_id, selection=selection)


def preparer_devis(sejour_id: int) -> Devis:
    with get_session() as session:
        reservation = _charger(session, sejour_id)
        if reservation is None:
            raise EmissionImpossible("Réservation introuvable")
        if reservation.statut == StatutReservation.annulee:
            raise EmissionImpossible("Une réservation annulée ne peut pas faire l'objet d'un devis")
        identite = _identite_de_session(session)
        valider_identite_facturation(identite)
        destinataire = _destinataire_reservation(
            reservation, nom_par_defaut=reservation.client.nom if reservation.client else ""
        )
        lignes, reglements, totaux, prestation = _prestations_de_sejour(
            session, reservation, identite.taux_hebergement_pour_mille
        )
        emission = heure_hotel(session)
    return Devis(
        numero=f"{emission:%d%m%y%H%M}",
        date_emission=emission.date(),
        destinataire=destinataire,
        identite=identite,
        lignes=lignes,
        reglements=reglements,
        totaux=totaux,
        date_prestation=prestation,
    )


def emettre_facture(apercu: ApercuFacture, cle_idempotence: UUID, *, user_id: int | None = None) -> Facture:
    if not isinstance(cle_idempotence, UUID):
        raise EmissionImpossible("La clé d'idempotence n'est pas un UUID")
    valider_identite_facturation(apercu.identite)
    try:
        facture_id = _inserer(apercu, cle_idempotence, user_id)
    except IntegrityError:
        facture_id = _facture_deja_posee(apercu.sejour_id, cle_idempotence, apercu.remplace_id)
    return _finaliser_pdf_facture(facture_id)


def annuler_facture_par_avoir(
    facture_id: int,
    cle_idempotence: UUID,
    *,
    user_id: int | None = None,
) -> Facture:
    if not isinstance(cle_idempotence, UUID):
        raise EmissionImpossible("La clé d'idempotence n'est pas un UUID")
    try:
        avoir_id = _inserer_avoir(facture_id, cle_idempotence, user_id)
    except IntegrityError as erreur:
        avoir_id = _avoir_deja_pose(facture_id, cle_idempotence, erreur)
    return _finaliser_pdf_facture(avoir_id)


def _finaliser_pdf_facture(facture_id: int) -> Facture:
    try:
        from ma_receptionniste.facturation_pdf import generer_pdf

        generer_pdf(facture_id)
    except PdfIndisponible:
        raise
    except Exception as erreur:
        raise PdfIndisponible() from erreur
    facture = lire_facture(facture_id)
    if facture is None:
        raise EmissionImpossible("La facture enregistrée est introuvable")
    return facture


def obtenir_facture_courante(sejour_id: int) -> Facture | None:
    with get_session() as session:
        ligne = _courante(session, sejour_id)
        if ligne is None:
            return None
        annulee = (
            session.exec(select(FactureTable.id).where(FactureTable.annule_facture_id == ligne.id)).first() is not None
        )
        return _vue(ligne, annulee=annulee)


def lister_factures(sejour_id: int) -> list[Facture]:
    with get_session() as session:
        lignes = session.exec(
            select(FactureTable)
            .where(FactureTable.reservation_id == sejour_id)
            .options(*_chargement_facture())
            .order_by(FactureTable.numero)
        ).all()
        annulees_ids = {ligne.annule_facture_id for ligne in lignes if ligne.annule_facture_id is not None}
        return [_vue(ligne, annulee=ligne.id in annulees_ids) for ligne in lignes]


def lire_facture(facture_id: int) -> Facture | None:
    with get_session() as session:
        ligne = session.exec(
            select(FactureTable).where(FactureTable.id == facture_id).options(*_chargement_facture())
        ).first()
        if ligne is None:
            return None
        annulee = (
            session.exec(select(FactureTable.id).where(FactureTable.annule_facture_id == ligne.id)).first() is not None
        )
        return _vue(ligne, annulee=annulee)


def lire_facture_par_uuid(facture_uuid: str) -> Facture | None:
    with get_session() as session:
        ligne = session.exec(
            select(FactureTable).where(FactureTable.uuid == facture_uuid).options(*_chargement_facture())
        ).first()
        return None if ligne is None else _vue(ligne)


def lire_facture_par_cle_idempotence(cle_idempotence: UUID) -> Facture | None:
    """Retourne la facture ou l'avoir déjà émis pour cette clé d'idempotence dans l'hôtel courant."""
    with get_session() as session:
        ligne = session.exec(
            select(FactureTable)
            .where(FactureTable.cle_idempotence == str(cle_idempotence))
            .options(*_chargement_facture())
        ).first()
        if ligne is None:
            return None
        annulee = (
            session.exec(select(FactureTable.id).where(FactureTable.annule_facture_id == ligne.id)).first()
            is not None
        )
        return _vue(ligne, annulee=annulee)


def numero_sans_archive(sejour_id: int) -> NumeroSansArchive | None:
    with get_session() as session:
        if _courante(session, sejour_id) is not None:
            return None
        reservation = session.get(Reservation, sejour_id)
        if reservation is None or reservation.numero_facture is None:
            return None
        if session.exec(select(FactureTable.id).where(FactureTable.reservation_id == sejour_id)).first():
            return None
        return NumeroSansArchive(sejour_id, reservation.numero_facture, reservation.date_facture)


def contenu_apercu(apercu: ApercuFacture) -> tuple[str, ...]:
    return _contenu(
        apercu.identite,
        apercu.destinataire,
        apercu.lignes,
        apercu.reglements,
        apercu.totaux,
        apercu.date_prestation,
        apercu.remplace_numero,
        apercu.remplace_date,
        numero=None,
        emission=None,
        echeance=None,
    )


def contenu_facture(facture: Facture) -> tuple[str, ...]:
    return _contenu(
        facture.identite,
        facture.destinataire,
        facture.lignes,
        facture.reglements,
        facture.totaux,
        facture.date_prestation,
        facture.remplace_numero,
        facture.remplace_date,
        numero=facture.numero,
        emission=facture.date_emission,
        echeance=facture.date_echeance,
        type_facture=facture.type_facture,
        annule_numero=facture.annule_facture_numero,
        annule_date=facture.annule_facture_date,
    )


def _contenu(
    identite: IdentiteFacturation,
    destinataire: DestinataireFacture,
    lignes: Sequence[LigneFacture],
    reglements: Sequence[ReglementConstate],
    totaux_facture: TotauxFacture,
    prestation: date | None,
    remplace_numero: int | None,
    remplace_date: date | None,
    *,
    numero: int | None,
    emission: date | None,
    echeance: date | None,
    type_facture: TypeFacture = TypeFacture.facture,
    annule_numero: int | None = None,
    annule_date: date | None = None,
) -> tuple[str, ...]:
    texte: list[str] = []
    if numero is None:
        texte.append("Aperçu — facture non émise")
        texte.append("Numéro : non attribué")
        texte.append("Date d'émission : non attribuée")
    elif type_facture is TypeFacture.avoir:
        texte.append(f"Facture d'avoir n° {numero}")
        texte.append(f"Date d'émission : {emission:%d/%m/%Y}")
    else:
        texte.append(f"Facture n° {numero}")
        texte.append(f"Date d'émission : {emission:%d/%m/%Y}")
    if annule_numero is not None and annule_date is not None:
        texte.append(f"Annule la facture n° {annule_numero} du {annule_date:%d/%m/%Y}")
    elif annule_numero is not None:
        texte.append(f"Annule la facture n° {annule_numero}")
    elif remplace_numero is not None and remplace_date is not None:
        texte.append(f"Annule et remplace la facture n° {remplace_numero} du {remplace_date:%d/%m/%Y}")
    elif remplace_numero is not None:
        texte.append(f"Annule et remplace la facture n° {remplace_numero}")
    if prestation is not None:
        texte.append(f"Date de prestation : {prestation:%d/%m/%Y}")
    texte.extend(_lignes_hotel(identite))
    texte.append(destinataire.nom)
    texte.append(destinataire.adresse)
    if destinataire.adresse_facturation:
        texte.append(f"Adresse de facturation : {destinataire.adresse_facturation}")
    if destinataire.type is TypeDestinataire.professionnel:
        if destinataire.siren:
            texte.append(f"SIREN client {destinataire.siren}")
        if destinataire.numero_tva:
            texte.append(f"TVA client {destinataire.numero_tva}")
        if destinataire.reference_commande:
            texte.append(f"Bon de commande {destinataire.reference_commande}")
    chambres = [ligne for ligne in lignes if ligne.categorie is CategorieLigne.chambre]
    extras = [ligne for ligne in lignes if ligne.categorie is CategorieLigne.consommation]
    taxes = [ligne for ligne in lignes if ligne.categorie is CategorieLigne.taxe_sejour]
    if chambres:
        texte.append("1. Chambres")
        texte.extend(_texte_ligne(ligne) for ligne in chambres)
    if extras:
        texte.append("2. Consommations")
        texte.extend(_texte_ligne(ligne) for ligne in extras)
    if taxes:
        texte.append("3. Taxe de séjour (hors base TVA)")
        texte.extend(_texte_ligne_taxe(ligne) for ligne in taxes)
    texte.append("4. Règlements")
    texte.append("Acomptes déjà facturés : aucun.")
    if reglements:
        texte.extend(
            f"{reglement.date:%d/%m/%Y} — {reglement.libelle} — "
            f"{LIBELLE_NATURE[reglement.nature]} — {format_euros(reglement.montant_centimes)}"
            for reglement in reglements
        )
    else:
        texte.append("Aucun règlement.")
    for ventilation in totaux_facture.ventilations:
        texte.append(
            f"Base HT {libelle_taux(ventilation.taux_tva_pour_mille)} : "
            f"{format_euros(ventilation.base_ht_centimes)}, TVA {format_euros(ventilation.montant_tva_centimes)}"
        )
    texte.append(f"Total HT : {format_euros(totaux_facture.total_ht_centimes)}")
    texte.append(f"Total TVA : {format_euros(totaux_facture.total_tva_centimes)}")
    texte.append(f"Total TTC des prestations : {format_euros(totaux_facture.total_prestations_ttc_centimes)}")
    if totaux_facture.taxe_sejour_centimes:
        texte.append(f"Taxe de séjour (hors base TVA) : {format_euros(totaux_facture.taxe_sejour_centimes)}")
    texte.append(f"Total à payer : {format_euros(totaux_facture.total_a_payer_centimes)}")
    texte.append(f"Montant réglé : {format_euros(totaux_facture.montant_regle_centimes)}")
    texte.append(f"Solde : {format_euros(totaux_facture.solde_centimes)}")
    if emission is None:
        if identite.delai_paiement_jours == 0:
            texte.append("Échéance : à réception.")
        else:
            texte.append(f"Échéance : {identite.delai_paiement_jours} jours après l'émission.")
    elif identite.delai_paiement_jours == 0:
        texte.append("Échéance : à réception.")
    else:
        texte.append(f"Échéance : {echeance:%d/%m/%Y} ({identite.delai_paiement_jours} jours).")
    texte.append(f"Escompte : {identite.escompte}." if identite.escompte else "Escompte : néant.")
    if identite.conditions_paiement:
        texte.append(identite.conditions_paiement)
    if destinataire.type is TypeDestinataire.professionnel:
        if identite.penalites:
            texte.append(identite.penalites)
        if MENTION_40 not in (identite.penalites or ""):
            texte.append(f"En cas de retard de paiement : pénalités au taux légal et {MENTION_40}.")
    return tuple(texte)


def _texte_ligne(ligne: LigneFacture) -> str:
    texte = (
        f"{ligne.libelle} : quantité {ligne.quantite}, "
        f"prix unitaire {format_euros(ligne.prix_unitaire_ht_centimes)} HT, "
        f"TVA {libelle_taux(ligne.taux_tva_pour_mille)}, "
        f"{format_euros(ligne.montant_ht_centimes)} HT, {format_euros(ligne.montant_ttc_centimes)} TTC"
    )
    if ligne.remise_centimes:
        texte += f", remise {format_euros(ligne.remise_centimes)}"
    if ligne.categorie is CategorieLigne.chambre and ligne.periode_debut and ligne.periode_fin:
        texte += f", du {ligne.periode_debut:%d/%m/%Y} au {ligne.periode_fin:%d/%m/%Y}"
    return texte


def _texte_ligne_taxe(ligne: LigneFacture) -> str:
    texte = (
        f"{ligne.libelle} : quantité {ligne.quantite}, "
        f"tarif unitaire {format_euros(ligne.prix_unitaire_ttc_centimes)}, "
        f"{format_euros(ligne.montant_ttc_centimes)}"
    )
    if ligne.periode_debut and ligne.periode_fin:
        texte += f", du {ligne.periode_debut:%d/%m/%Y} au {ligne.periode_fin:%d/%m/%Y}"
    return texte


def _lignes_hotel(identite: IdentiteFacturation) -> list[str]:
    lignes = [valeur for valeur in (identite.nom, identite.adresse) if valeur]
    if identite.siret:
        lignes.append(f"SIRET {identite.siret}")
    if identite.regime_tva is not None:
        lignes.append(f"Régime de TVA : {LIBELLES_REGIME_TVA[identite.regime_tva]}")
    lignes.extend(identite.complements.splitlines())
    if identite.regime_tva is RegimeTVA.franchise:
        lignes.append("TVA non applicable, article 293 B du CGI")
    elif identite.regime_tva is RegimeTVA.exonere:
        lignes.append("Exonération de TVA")
    return lignes


def _verifier_format_identite(identite: IdentiteFacturation) -> None:
    if identite.siret and not _siret_valide(identite.siret):
        raise EmissionImpossible("Le SIRET doit comporter 14 chiffres")
    if identite.informations_supplementaires is None:
        if identite.siren and not _siren_valide(identite.siren):
            raise EmissionImpossible("Le SIREN doit comporter 9 chiffres")
        if identite.siren and identite.siret and not identite.siret.startswith(identite.siren):
            raise EmissionImpossible("Le SIRET ne correspond pas au SIREN")
        if identite.numero_tva and not _tva_valide(identite.numero_tva):
            raise EmissionImpossible("Le numéro de TVA n'est pas reconnu")
    if identite.taux_hebergement_pour_mille not in TAUX_TVA_POUR_MILLE:
        raise EmissionImpossible("Le taux de TVA de l'hébergement n'est pas reconnu")
    if isinstance(identite.delai_paiement_jours, bool) or identite.delai_paiement_jours < 0:
        raise EmissionImpossible("Le délai de paiement ne peut pas être négatif")
    if identite.capital_centimes is not None and identite.capital_centimes < 0:
        raise EmissionImpossible("Le capital ne peut pas être négatif")


def _est_legacy_sans_archive(session: Session, reservation: Reservation) -> bool:
    if reservation.numero_facture is None:
        return False
    return session.exec(select(FactureTable.id).where(FactureTable.reservation_id == reservation.id)).first() is None


def _libelle_sejour_sans_forfait(sejour: Sejour) -> str:
    type_nom = sejour.chambre.type_de_chambre.libelle if sejour.chambre.type_de_chambre else None
    libelle = f"Chambre {sejour.chambre.nom}"
    if type_nom and type_nom != sejour.chambre.nom:
        libelle = f"{libelle} — {type_nom}"
    return libelle


def _libelle_ligne_sejour(sejour: Sejour) -> str:
    libelle = _libelle_sejour_sans_forfait(sejour)
    if sejour.montant_total_centimes is not None:
        libelle += " — forfait séjour"
    return libelle


def _taxes_triees(sejour: Sejour) -> list[SejourTaxeSejour]:
    return sorted(
        sejour.taxes_sejour,
        key=lambda item: (min((selection.date for selection in item.dates), default=date.max), item.id or 0),
    )


def _details_taxe_sejour(sejour: Sejour, taxe: SejourTaxeSejour) -> tuple[str, StatutCollecteTaxe, date, date]:
    statut = StatutCollecteTaxe(str(taxe.statut_collecte))
    libelle = f"{taxe.libelle} — Chambre {sejour.chambre.nom}"
    if statut is StatutCollecteTaxe.collectee_ota:
        libelle += " (collectée par l'OTA)"
    elif statut is StatutCollecteTaxe.exoneree:
        libelle += f" (exonérée — {taxe.motif_exoneration})" if taxe.motif_exoneration else " (exonérée)"
    dates = sorted(selection.date for selection in taxe.dates)
    periode_debut = dates[0] if dates else sejour.date_debut
    periode_fin = (dates[-1] + timedelta(days=1)) if dates else sejour.date_fin
    return libelle, statut, periode_debut, periode_fin


def _dict_taxe_a_facturer(sejour: Sejour, taxe: SejourTaxeSejour) -> dict:
    libelle, statut, periode_debut, periode_fin = _details_taxe_sejour(sejour, taxe)
    quantite = taxe.quantite if taxe.quantite > 0 else 1
    prix_unitaire = taxe.prix_unitaire_centimes if statut is StatutCollecteTaxe.a_collecter else 0
    return {
        "id": taxe.id,
        "sejour_id": sejour.id,
        "libelle": libelle,
        "chambre_nom": sejour.chambre.nom,
        "statut_collecte": statut,
        "quantite": quantite,
        "prix_unitaire_centimes": prix_unitaire,
        "montant_centimes": quantite * prix_unitaire if statut is StatutCollecteTaxe.a_collecter else 0,
        "periode_debut": periode_debut,
        "periode_fin": periode_fin,
    }


def _info_sejour_pour_contexte(
    sejours_selectionnes: Sequence[Sejour],
    tous_sejours: Sequence[Sejour],
    prestation: date | None,
) -> tuple[str, str]:
    selection_valide = [s for s in sejours_selectionnes if nuits(s.date_debut, s.date_fin) > 0]
    tous_valides = [s for s in tous_sejours if nuits(s.date_debut, s.date_fin) > 0]
    cibles = sorted(selection_valide or tous_valides, key=lambda item: (item.date_debut, item.id or 0))
    if selection_valide:
        reference = " · ".join(_libelle_ligne_sejour(sejour) for sejour in cibles)
    else:
        reference = " · ".join(_libelle_sejour_sans_forfait(sejour) for sejour in cibles)
    if cibles:
        debut = min(sejour.date_debut for sejour in cibles)
        fin = max(sejour.date_fin for sejour in cibles)
        compte = nuits(debut, fin)
        mot = "nuit" if compte == 1 else "nuits"
        periode = f"Du {debut:%d/%m/%Y} au {fin:%d/%m/%Y} · {compte} {mot}"
    elif prestation is not None:
        periode = f"{prestation:%d/%m/%Y}"
    else:
        periode = ""
    return reference, periode


def _composer(
    session,
    reservation: Reservation,
    destinataire: DestinataireFacture,
    remplace_id: int | None,
    *,
    selection: SelectionFacture | None = None,
) -> ApercuFacture:
    if reservation.statut == StatutReservation.annulee:
        raise EmissionImpossible("Une réservation annulée ne peut pas être facturée")
    if _est_legacy_sans_archive(session, reservation):
        raise EmissionImpossible("Une facture est déjà émise pour ce séjour")
    identite = _identite_de_session(session)
    valider_identite_facturation(identite)
    destinataire = normaliser_destinataire(destinataire)
    remplace_numero = None
    remplace_date = None
    if remplace_id is not None:
        _controler_remplacement(session, reservation, remplace_id)
        ancienne = session.get(FactureTable, remplace_id)
        remplace_numero = ancienne.numero
        remplace_date = ancienne.date_emission

    autorises = {None} if remplace_id is None else {None, remplace_id}
    sejours_tries = sorted(reservation.sejours, key=lambda item: (item.date_debut, item.id or 0))
    eligibles_sejours = {
        sejour.id: sejour
        for sejour in sejours_tries
        if sejour.id is not None and sejour.facture_id in autorises and nuits(sejour.date_debut, sejour.date_fin) > 0
    }
    consos_triees = sorted(reservation.consommations, key=lambda item: (item.date, item.id or 0))
    eligibles_consos = {
        conso.id: conso
        for conso in consos_triees
        if conso.id is not None
        and conso.facture_id in autorises
        and not (conso.quantite == 0 and conso.quantite_par_jour is not None)
    }
    eligibles_taxes = {
        taxe.id: (sejour, taxe)
        for sejour in sejours_tries
        for taxe in _taxes_triees(sejour)
        if taxe.id is not None
        and taxe.facture_id in autorises
        and not (StatutCollecteTaxe(str(taxe.statut_collecte)) is StatutCollecteTaxe.a_collecter and taxe.quantite <= 0)
    }
    reglements_tries = sorted(reservation.reglements, key=lambda item: (item.date, item.id or 0))
    eligibles_reglements = {
        reglement.id: reglement
        for reglement in reglements_tries
        if reglement.id is not None and reglement.facture_id in autorises
    }

    if selection is None:
        sejours_choisis = list(eligibles_sejours.values())
        consos_choisies = list(eligibles_consos.values())
        taxes_choisies = list(eligibles_taxes.values())
        reglements_choisis = list(eligibles_reglements.values())
    else:
        sejours_choisis = _resoudre_selection(selection.sejour_ids, eligibles_sejours)
        consos_choisies = _resoudre_selection(selection.consommation_ids, eligibles_consos)
        taxes_choisies = _resoudre_selection(selection.taxe_sejour_ids, eligibles_taxes)
        reglements_choisis = _resoudre_selection(selection.reglement_ids, eligibles_reglements)

    if not (sejours_choisis or consos_choisies or taxes_choisies):
        raise EmissionImpossible("Sélectionnez au moins un séjour, une consommation ou une taxe de séjour à facturer.")

    selection_canonique = SelectionFacture(
        sejour_ids=tuple(sejour.id for sejour in sejours_choisis if sejour.id is not None),
        taxe_sejour_ids=tuple(taxe.id for _, taxe in taxes_choisies if taxe.id is not None),
        consommation_ids=tuple(conso.id for conso in consos_choisies if conso.id is not None),
        reglement_ids=tuple(reglement.id for reglement in reglements_choisis if reglement.id is not None),
    )

    lignes = tuple(
        _lignes_sejour(
            reservation,
            identite.taux_hebergement_pour_mille,
            sejours=sejours_choisis,
            consommations=consos_choisies,
            taxes=taxes_choisies,
        )
    )
    reglements = tuple(_reglements_sejour(session, reservation, reglements=reglements_choisis))
    totaux_lignes = calculer_totaux(lignes)
    if totaux_lignes.total_prestations_ttc_centimes < 0:
        raise EmissionImpossible("Un montant de facture ne peut pas être négatif")
    totaux_facture = appliquer_taxe_et_reglements(totaux_lignes, totaux_lignes.taxe_sejour_centimes, reglements)
    if reglements and totaux_facture.solde_centimes < 0:
        raise EmissionImpossible(MESSAGE_SOLDE_NEGATIF_REGLEMENT)

    prestation = min((sejour.date_debut for sejour in sejours_choisis), default=None)
    if prestation is None:
        prestation = min((ligne.periode_debut for ligne in lignes if ligne.periode_debut is not None), default=None)
    if prestation is None:
        prestation = min((sejour.date_debut for sejour in reservation.sejours), default=None)
    sejour_reference, sejour_periode = _info_sejour_pour_contexte(sejours_choisis, reservation.sejours, prestation)

    apercu = ApercuFacture(
        sejour_id=reservation.id,
        destinataire=destinataire,
        identite=identite,
        lignes=lignes,
        reglements=reglements,
        totaux=totaux_facture,
        date_prestation=prestation,
        remplace_id=remplace_id,
        remplace_numero=remplace_numero,
        remplace_date=remplace_date,
        empreinte="",
        selection=selection_canonique,
        sejour_reference=sejour_reference,
        sejour_periode=sejour_periode,
    )
    return replace(apercu, empreinte=_empreinte(apercu))


def _resoudre_selection(ids: Sequence[int], eligibles: dict[int, object]) -> list:
    choisis_ids = set(ids)
    if len(choisis_ids) != len(ids) or not choisis_ids.issubset(eligibles):
        raise EmissionImpossible("Un élément sélectionné est déjà facturé ou introuvable.")
    return [valeur for item_id, valeur in eligibles.items() if item_id in choisis_ids]


def _prestations_de_sejour(
    session: Session, reservation: Reservation, taux_hebergement: int
) -> tuple[tuple[LigneFacture, ...], tuple[ReglementConstate, ...], TotauxFacture, date | None]:
    lignes = tuple(_lignes_sejour(reservation, taux_hebergement))
    reglements = tuple(_reglements_sejour(session, reservation))
    totaux_lignes = calculer_totaux(lignes)
    if totaux_lignes.total_prestations_ttc_centimes < 0:
        raise EmissionImpossible("Un montant de facture ne peut pas être négatif")
    totaux = appliquer_taxe_et_reglements(totaux_lignes, totaux_lignes.taxe_sejour_centimes, reglements)
    prestation = min((sejour.date_debut for sejour in reservation.sejours), default=None)
    return lignes, reglements, totaux, prestation


def _liberer_elements_facture(session: Session, facture_id: int) -> None:
    for modele in (Sejour, SejourTaxeSejour, Consommation, Reglement):
        session.execute(
            update(modele)
            .where(modele.facture_id == facture_id)
            .values(facture_id=None)
            .execution_options(synchronize_session="fetch")
        )


def _lier_elements_facture(session: Session, facture_id: int, selection: SelectionFacture) -> None:
    for modele, ids in (
        (Sejour, selection.sejour_ids),
        (SejourTaxeSejour, selection.taxe_sejour_ids),
        (Consommation, selection.consommation_ids),
        (Reglement, selection.reglement_ids),
    ):
        if ids:
            session.execute(
                update(modele)
                .where(modele.id.in_(ids))
                .values(facture_id=facture_id)
                .execution_options(synchronize_session="fetch")
            )


def _inserer(apercu: ApercuFacture, cle: UUID, user_id: int | None) -> int:
    with get_session() as session:
        _verrouiller_compteur(session)
        existante = session.exec(select(FactureTable).where(FactureTable.cle_idempotence == str(cle))).first()
        if existante is not None:
            session.commit()
            return existante.id
        reservation = _charger(session, apercu.sejour_id)
        if reservation is None:
            raise EmissionImpossible("Réservation introuvable")
        frais = _composer(
            session,
            reservation,
            apercu.destinataire,
            apercu.remplace_id,
            selection=apercu.selection,
        )
        if frais.empreinte != apercu.empreinte:
            raise ApercuPerime()
        emission = aujourd_hui_hotel(session)
        _controler_date(session, emission)
        numero = _numero_suivant(session)
        echeance = emission + timedelta(days=frais.identite.delai_paiement_jours)
        if frais.remplace_id is not None:
            ancienne = session.get(FactureTable, frais.remplace_id)
            if ancienne is not None:
                ancienne.courante = False
                session.add(ancienne)
                _liberer_elements_facture(session, ancienne.id)
                session.flush()
        ligne = _table_depuis_apercu(frais, numero, cle, emission, echeance)
        session.add(ligne)
        session.flush()
        _ajouter_details(session, ligne.id, frais)
        _lier_elements_facture(session, ligne.id, frais.selection)
        reservation.numero_facture = numero
        reservation.date_facture = emission
        session.add(reservation)
        description = f"Facture n° {numero} émise"
        if frais.remplace_numero is not None:
            description += f" en remplacement de la facture n° {frais.remplace_numero}"
        session.add(
            Historique(
                reservation_id=reservation.id,
                user_id=user_id,
                description=description,
                date=datetime.now(UTC),
            )
        )
        session.commit()
        return ligne.id


def _inserer_avoir(facture_id: int, cle: UUID, user_id: int | None) -> int:
    with get_session() as session:
        _verrouiller_compteur(session)
        existante = session.exec(select(FactureTable).where(FactureTable.cle_idempotence == str(cle))).first()
        if existante is not None:
            session.commit()
            return existante.id
        origine = session.exec(
            select(FactureTable).where(FactureTable.id == facture_id).options(*_chargement_facture())
        ).first()
        if origine is None:
            raise EmissionImpossible("Facture introuvable")
        if TypeFacture(str(origine.type_facture)) is not TypeFacture.facture:
            raise EmissionImpossible("Une facture d'avoir ne peut pas être annulée.")
        deja_annulee = session.exec(select(FactureTable.id).where(FactureTable.annule_facture_id == origine.id)).first()
        if deja_annulee is not None:
            raise EmissionImpossible("Cette facture est déjà annulée par un avoir.")
        if not origine.courante:
            raise EmissionImpossible("Cette facture n'est plus active.")
        emission = aujourd_hui_hotel(session)
        _controler_date(session, emission)
        numero = _numero_suivant(session)
        avoir = FactureTable(
            reservation_id=origine.reservation_id,
            numero=numero,
            cle_idempotence=str(cle),
            courante=True,
            type_facture=TypeFacture.avoir,
            annule_facture_id=origine.id,
            annule_facture_numero=origine.numero,
            annule_facture_date=origine.date_emission,
            date_emission=emission,
            date_prestation=origine.date_prestation,
            date_echeance=emission,
            nom_facture=origine.nom_facture,
            destinataire_type=origine.destinataire_type,
            destinataire_nom=origine.destinataire_nom,
            destinataire_adresse=origine.destinataire_adresse,
            destinataire_email=origine.destinataire_email,
            destinataire_adresse_facturation=origine.destinataire_adresse_facturation,
            destinataire_siren=origine.destinataire_siren,
            destinataire_tva=origine.destinataire_tva,
            reference_commande=origine.reference_commande,
            sejour_reference=origine.sejour_reference,
            sejour_periode=origine.sejour_periode,
            hotel_nom_commercial=origine.hotel_nom_commercial,
            hotel_denomination=origine.hotel_denomination,
            hotel_forme_juridique=origine.hotel_forme_juridique,
            hotel_capital_centimes=origine.hotel_capital_centimes,
            hotel_adresse_siege=origine.hotel_adresse_siege,
            hotel_adresse_facturation=origine.hotel_adresse_facturation,
            hotel_siren=origine.hotel_siren,
            hotel_siret=origine.hotel_siret,
            hotel_immatriculation=origine.hotel_immatriculation,
            hotel_numero_tva=origine.hotel_numero_tva,
            hotel_regime_tva=origine.hotel_regime_tva,
            hotel_taux_hebergement_pour_mille=origine.hotel_taux_hebergement_pour_mille,
            hotel_delai_paiement_jours=origine.hotel_delai_paiement_jours,
            hotel_conditions_paiement=origine.hotel_conditions_paiement,
            hotel_escompte=origine.hotel_escompte,
            hotel_penalites=origine.hotel_penalites,
            hotel_informations_supplementaires=origine.hotel_informations_supplementaires,
            taxe_sejour_centimes=-origine.taxe_sejour_centimes,
            total_ht_centimes=-origine.total_ht_centimes,
            total_tva_centimes=-origine.total_tva_centimes,
            total_prestations_ttc_centimes=-origine.total_prestations_ttc_centimes,
            total_a_payer_centimes=-origine.total_a_payer_centimes,
            montant_regle_centimes=0,
            solde_centimes=-origine.total_a_payer_centimes,
        )
        session.add(avoir)
        session.flush()
        for item in sorted(origine.lignes, key=lambda ligne: ligne.ordre):
            session.add(
                LigneTable(
                    facture_id=avoir.id,
                    sejour_id=item.sejour_id,
                    sejour_taxe_sejour_id=item.sejour_taxe_sejour_id,
                    consommation_id=item.consommation_id,
                    ordre=item.ordre,
                    categorie=item.categorie,
                    libelle=item.libelle,
                    periode_debut=item.periode_debut,
                    periode_fin=item.periode_fin,
                    quantite=item.quantite,
                    prix_unitaire_ht_centimes=-item.prix_unitaire_ht_centimes,
                    prix_unitaire_ttc_centimes=-item.prix_unitaire_ttc_centimes,
                    remise_centimes=-item.remise_centimes,
                    taux_tva_pour_mille=item.taux_tva_pour_mille,
                    montant_ht_centimes=-item.montant_ht_centimes,
                    montant_tva_centimes=-item.montant_tva_centimes,
                    montant_ttc_centimes=-item.montant_ttc_centimes,
                )
            )
        for ventilation in sorted(origine.ventilations, key=lambda item: item.taux_tva_pour_mille):
            session.add(
                VentilationTable(
                    facture_id=avoir.id,
                    taux_tva_pour_mille=ventilation.taux_tva_pour_mille,
                    base_ht_centimes=-ventilation.base_ht_centimes,
                    montant_tva_centimes=-ventilation.montant_tva_centimes,
                )
            )
        origine.courante = False
        session.add(origine)
        _liberer_elements_facture(session, origine.id)
        reservation = session.get(Reservation, origine.reservation_id)
        if reservation is not None:
            reservation.numero_facture = numero
            reservation.date_facture = emission
            session.add(reservation)
        session.add(
            Historique(
                reservation_id=origine.reservation_id,
                user_id=user_id,
                description=f"Avoir n° {numero} émis en annulation de la facture n° {origine.numero}",
                date=datetime.now(UTC),
            )
        )
        session.commit()
        return avoir.id


def _avoir_deja_pose(facture_id: int, cle: UUID, erreur: IntegrityError) -> int:
    with get_session() as session:
        existante = session.exec(select(FactureTable).where(FactureTable.cle_idempotence == str(cle))).first()
        if existante is not None:
            return existante.id
        if (
            session.exec(select(FactureTable.id).where(FactureTable.annule_facture_id == facture_id)).first()
            is not None
        ):
            raise EmissionImpossible("Cette facture est déjà annulée par un avoir.") from erreur
    raise EmissionImpossible("Le numéro d'avoir n'a pas pu être attribué") from erreur


def _facture_deja_posee(sejour_id: int, cle: UUID, remplace_id: int | None) -> int:
    with get_session() as session:
        existante = session.exec(select(FactureTable).where(FactureTable.cle_idempotence == str(cle))).first()
        if existante is not None:
            return existante.id
        if remplace_id is not None:
            remplacement = session.exec(
                select(FactureTable).where(
                    FactureTable.reservation_id == sejour_id,
                    FactureTable.remplace_id == remplace_id,
                )
            ).first()
            if remplacement is not None:
                return remplacement.id
    raise EmissionImpossible("Un élément sélectionné est déjà facturé ou le numéro n'a pas pu être attribué")


def _controler_remplacement(session, reservation: Reservation, remplace_id: int) -> None:
    ancienne = session.get(FactureTable, remplace_id)
    if ancienne is None or ancienne.reservation_id != reservation.id:
        raise RemplacementInterdit("La facture à remplacer est introuvable")
    if TypeFacture(str(ancienne.type_facture)) is not TypeFacture.facture:
        raise RemplacementInterdit("Une facture d'avoir ne peut pas être remplacée")
    if not ancienne.courante:
        raise RemplacementInterdit("Une facture plus récente existe déjà")
    live = sum(
        reglement.montant_centimes
        for reglement in reservation.reglements
        if reglement.facture_id in (None, remplace_id)
    )
    if live == 0 and ancienne.montant_regle_centimes == 0:
        return
    if live >= ancienne.total_a_payer_centimes or ancienne.montant_regle_centimes >= ancienne.total_a_payer_centimes:
        raise RemplacementInterdit(
            "Cette facture est déjà réglée. Un avoir serait nécessaire, et ce parcours n'est pas disponible."
        )
    raise RemplacementInterdit(
        "Cette facture est partiellement réglée. Un avoir serait nécessaire, et ce parcours n'est pas disponible."
    )


def _controler_date(session, jour: date) -> None:
    derniere_facture = session.exec(select(func.max(FactureTable.date_emission))).one()
    derniere_legacy = session.exec(select(func.max(Reservation.date_facture))).one()
    dates = [valeur for valeur in (derniere_facture, derniere_legacy) if valeur is not None]
    if dates and jour < max(dates):
        raise EmissionImpossible(f"La date d'émission {jour:%d/%m/%Y} serait antérieure à une facture déjà numérotée.")


def _verrouiller_compteur(session) -> None:
    hotel_id = session.info.get("hotel_id") or exiger_hotel_id()
    connexion = session.connection()
    connexion.execute(
        text(
            "INSERT INTO compteur_facture (hotel_id, dernier_numero) "
            "VALUES (:hid, 0) ON CONFLICT (hotel_id) DO NOTHING"
        ),
        {"hid": hotel_id},
    )
    connexion.execute(
        text("SELECT dernier_numero FROM compteur_facture WHERE hotel_id = :hid FOR UPDATE"),
        {"hid": hotel_id},
    )


def _numero_suivant(session) -> int:
    hotel_id = session.info.get("hotel_id") or exiger_hotel_id()
    resultat = session.connection().execute(
        text(
            """
            UPDATE compteur_facture
            SET dernier_numero = (
                GREATEST(
                    dernier_numero,
                    COALESCE((SELECT MAX(numero) FROM facture WHERE hotel_id = :hid), 0),
                    COALESCE((SELECT MAX(numero_facture) FROM reservation WHERE hotel_id = :hid), 0)
                ) + 1
            )
            WHERE hotel_id = :hid
            RETURNING dernier_numero
            """
        ),
        {"hid": hotel_id},
    )
    return int(resultat.scalar_one())


def _lignes_sejour(
    reservation: Reservation,
    taux_hebergement: int,
    *,
    sejours: Sequence[Sejour] | None = None,
    consommations: Sequence[Consommation] | None = None,
    taxes: Sequence[tuple[Sejour, SejourTaxeSejour]] | None = None,
) -> list[LigneFacture]:
    lignes: list[LigneFacture] = []
    sejours_source = (
        sorted(reservation.sejours, key=lambda item: (item.date_debut, item.id or 0)) if sejours is None else sejours
    )
    for sejour in sejours_source:
        quantite = nuits(sejour.date_debut, sejour.date_fin)
        if quantite <= 0:
            continue
        libelle = _libelle_ligne_sejour(sejour)
        prix_unitaire = sejour.prix_nuit_centimes
        if sejour.montant_total_centimes is not None:
            quantite = 1
            prix_unitaire = sejour.montant_total_centimes
        lignes.append(
            ligne_ttc(
                CategorieLigne.chambre,
                libelle,
                quantite,
                prix_unitaire,
                taux_hebergement,
                periode_debut=sejour.date_debut,
                periode_fin=sejour.date_fin,
                sejour_id=sejour.id,
            )
        )
    consos_source = (
        sorted(reservation.consommations, key=lambda item: (item.date, item.id or 0))
        if consommations is None
        else consommations
    )
    for consommation in consos_source:
        if consommation.quantite == 0 and consommation.quantite_par_jour is not None:
            continue
        lignes.append(
            ligne_ttc(
                CategorieLigne.consommation,
                consommation.libelle,
                consommation.quantite,
                consommation.prix_unitaire_centimes,
                consommation.taux_tva_pour_mille,
                periode_debut=_jour(consommation.date),
                autoriser_negatif=consommation.prix_unitaire_centimes < 0,
                consommation_id=consommation.id,
            )
        )
    if taxes is None:
        taxes_source = [
            (sejour, taxe)
            for sejour in sorted(reservation.sejours, key=lambda item: (item.date_debut, item.id or 0))
            for taxe in _taxes_triees(sejour)
        ]
    else:
        taxes_source = list(taxes)
    for sejour, taxe in taxes_source:
        libelle, statut, periode_debut, periode_fin = _details_taxe_sejour(sejour, taxe)
        if statut is StatutCollecteTaxe.a_collecter and taxe.quantite <= 0:
            continue
        lignes.append(
            ligne_ttc(
                CategorieLigne.taxe_sejour,
                libelle,
                taxe.quantite if taxe.quantite > 0 else 1,
                taxe.prix_unitaire_centimes if statut is StatutCollecteTaxe.a_collecter else 0,
                0,
                periode_debut=periode_debut,
                periode_fin=periode_fin,
                sejour_taxe_sejour_id=taxe.id,
            )
        )
    return lignes


def _reglements_sejour(
    session: Session, reservation: Reservation, *, reglements: Sequence[Reglement] | None = None
) -> list[ReglementConstate]:
    source = (
        sorted(reservation.reglements, key=lambda item: (item.date, item.id or 0)) if reglements is None else reglements
    )
    if not source:
        return []
    libelles = libelles_modes(modes_en_session(session))
    constates = []
    for reglement in source:
        nature = NatureReglement.remboursement if reglement.montant_centimes < 0 else NatureReglement.paiement
        constates.append(
            ReglementConstate(
                date=_jour(reglement.date),
                mode=reglement.mode,
                montant_centimes=reglement.montant_centimes,
                nature=nature,
                libelle_mode=libelles.get(reglement.mode, reglement.mode),
                reglement_id=reglement.id,
            )
        )
    return constates


def _table_depuis_apercu(apercu: ApercuFacture, numero: int, cle: UUID, emission: date, echeance: date) -> FactureTable:
    identite = apercu.identite
    destinataire = apercu.destinataire
    totaux_facture = apercu.totaux
    return FactureTable(
        reservation_id=apercu.sejour_id,
        numero=numero,
        cle_idempotence=str(cle),
        courante=True,
        type_facture=TypeFacture.facture,
        remplace_id=apercu.remplace_id,
        date_emission=emission,
        date_prestation=apercu.date_prestation,
        date_echeance=echeance,
        nom_facture=destinataire.nom,
        destinataire_type=destinataire.type,
        destinataire_nom=destinataire.nom,
        destinataire_adresse=destinataire.adresse,
        destinataire_email=destinataire.email,
        destinataire_adresse_facturation=destinataire.adresse_facturation,
        destinataire_siren=destinataire.siren,
        destinataire_tva=destinataire.numero_tva,
        reference_commande=destinataire.reference_commande,
        sejour_reference=apercu.sejour_reference,
        sejour_periode=apercu.sejour_periode,
        hotel_nom_commercial=identite.nom_commercial,
        hotel_denomination=identite.denomination,
        hotel_forme_juridique=identite.forme_juridique,
        hotel_capital_centimes=identite.capital_centimes,
        hotel_adresse_siege=identite.adresse_siege,
        hotel_adresse_facturation=identite.adresse_facturation,
        hotel_siren=identite.siren,
        hotel_siret=identite.siret,
        hotel_immatriculation=identite.immatriculation,
        hotel_numero_tva=identite.numero_tva,
        hotel_regime_tva=identite.regime_tva,
        hotel_taux_hebergement_pour_mille=identite.taux_hebergement_pour_mille,
        hotel_delai_paiement_jours=identite.delai_paiement_jours,
        hotel_conditions_paiement=identite.conditions_paiement,
        hotel_escompte=identite.escompte,
        hotel_penalites=identite.penalites,
        hotel_informations_supplementaires=identite.informations_supplementaires,
        taxe_sejour_centimes=totaux_facture.taxe_sejour_centimes,
        total_ht_centimes=totaux_facture.total_ht_centimes,
        total_tva_centimes=totaux_facture.total_tva_centimes,
        total_prestations_ttc_centimes=totaux_facture.total_prestations_ttc_centimes,
        total_a_payer_centimes=totaux_facture.total_a_payer_centimes,
        montant_regle_centimes=totaux_facture.montant_regle_centimes,
        solde_centimes=totaux_facture.solde_centimes,
        remplace_numero=apercu.remplace_numero,
        remplace_date=apercu.remplace_date,
    )


def _ajouter_details(session, facture_id: int, apercu: ApercuFacture) -> None:
    for ordre, ligne in enumerate(apercu.lignes):
        session.add(
            LigneTable(
                facture_id=facture_id,
                sejour_id=ligne.sejour_id,
                sejour_taxe_sejour_id=ligne.sejour_taxe_sejour_id,
                consommation_id=ligne.consommation_id,
                ordre=ordre,
                categorie=ligne.categorie,
                libelle=ligne.libelle,
                periode_debut=ligne.periode_debut,
                periode_fin=ligne.periode_fin,
                quantite=ligne.quantite,
                prix_unitaire_ht_centimes=ligne.prix_unitaire_ht_centimes,
                prix_unitaire_ttc_centimes=ligne.prix_unitaire_ttc_centimes,
                remise_centimes=ligne.remise_centimes,
                taux_tva_pour_mille=ligne.taux_tva_pour_mille,
                montant_ht_centimes=ligne.montant_ht_centimes,
                montant_tva_centimes=ligne.montant_tva_centimes,
                montant_ttc_centimes=ligne.montant_ttc_centimes,
            )
        )
    for ventilation in apercu.totaux.ventilations:
        session.add(
            VentilationTable(
                facture_id=facture_id,
                taux_tva_pour_mille=ventilation.taux_tva_pour_mille,
                base_ht_centimes=ventilation.base_ht_centimes,
                montant_tva_centimes=ventilation.montant_tva_centimes,
            )
        )
    for reglement in apercu.reglements:
        session.add(
            ReglementTable(
                facture_id=facture_id,
                reglement_id=reglement.reglement_id,
                date_reglement=reglement.date,
                mode=reglement.mode,
                libelle_mode=reglement.libelle,
                montant_centimes=reglement.montant_centimes,
                nature=reglement.nature,
            )
        )


def _vue(ligne: FactureTable, *, annulee: bool = False) -> Facture:
    identite = IdentiteFacturation(
        nom_commercial=ligne.hotel_nom_commercial,
        denomination=ligne.hotel_denomination,
        forme_juridique=(
            None if ligne.hotel_forme_juridique is None else FormeJuridique(str(ligne.hotel_forme_juridique))
        ),
        capital_centimes=ligne.hotel_capital_centimes,
        adresse_siege=ligne.hotel_adresse_siege,
        adresse_facturation=ligne.hotel_adresse_facturation,
        siren=ligne.hotel_siren,
        siret=ligne.hotel_siret,
        immatriculation=ligne.hotel_immatriculation,
        numero_tva=ligne.hotel_numero_tva,
        regime_tva=None if ligne.hotel_regime_tva is None else RegimeTVA(str(ligne.hotel_regime_tva)),
        taux_hebergement_pour_mille=ligne.hotel_taux_hebergement_pour_mille,
        delai_paiement_jours=ligne.hotel_delai_paiement_jours,
        conditions_paiement=ligne.hotel_conditions_paiement,
        escompte=ligne.hotel_escompte,
        penalites=ligne.hotel_penalites,
        informations_supplementaires=ligne.hotel_informations_supplementaires,
    )
    destinataire = DestinataireFacture(
        type=TypeDestinataire(str(ligne.destinataire_type)),
        nom=ligne.destinataire_nom,
        adresse=ligne.destinataire_adresse,
        adresse_facturation=ligne.destinataire_adresse_facturation,
        siren=ligne.destinataire_siren,
        numero_tva=ligne.destinataire_tva,
        reference_commande=ligne.reference_commande,
        email=ligne.destinataire_email,
    )
    lignes = tuple(
        LigneFacture(
            categorie=CategorieLigne(str(item.categorie)),
            libelle=item.libelle,
            periode_debut=item.periode_debut,
            periode_fin=item.periode_fin,
            quantite=item.quantite,
            prix_unitaire_ht_centimes=item.prix_unitaire_ht_centimes,
            prix_unitaire_ttc_centimes=item.prix_unitaire_ttc_centimes,
            remise_centimes=item.remise_centimes,
            taux_tva_pour_mille=item.taux_tva_pour_mille,
            montant_ht_centimes=item.montant_ht_centimes,
            montant_tva_centimes=item.montant_tva_centimes,
            montant_ttc_centimes=item.montant_ttc_centimes,
            sejour_id=item.sejour_id,
            sejour_taxe_sejour_id=item.sejour_taxe_sejour_id,
            consommation_id=item.consommation_id,
        )
        for item in sorted(ligne.lignes, key=lambda item: item.ordre)
    )
    reglements = tuple(
        ReglementConstate(
            date=item.date_reglement,
            mode=item.mode,
            libelle_mode=item.libelle_mode,
            montant_centimes=item.montant_centimes,
            nature=NatureReglement(str(item.nature)),
            reglement_id=item.reglement_id,
        )
        for item in sorted(ligne.reglements_figes, key=lambda item: (item.date_reglement, item.id or 0))
    )
    ventilations = tuple(
        VentilationTVA(item.taux_tva_pour_mille, item.base_ht_centimes, item.montant_tva_centimes)
        for item in sorted(ligne.ventilations, key=lambda item: item.taux_tva_pour_mille)
    )
    return Facture(
        id=ligne.id,
        uuid=ligne.uuid,
        sejour_id=ligne.reservation_id,
        numero=ligne.numero,
        date_emission=ligne.date_emission,
        date_prestation=ligne.date_prestation,
        date_echeance=ligne.date_echeance,
        courante=bool(ligne.courante),
        destinataire=destinataire,
        identite=identite,
        lignes=lignes,
        reglements=reglements,
        totaux=TotauxFacture(
            ventilations=ventilations,
            total_ht_centimes=ligne.total_ht_centimes,
            total_tva_centimes=ligne.total_tva_centimes,
            total_prestations_ttc_centimes=ligne.total_prestations_ttc_centimes,
            taxe_sejour_centimes=ligne.taxe_sejour_centimes,
            total_a_payer_centimes=ligne.total_a_payer_centimes,
            montant_regle_centimes=ligne.montant_regle_centimes,
            solde_centimes=ligne.solde_centimes,
        ),
        remplace_id=ligne.remplace_id,
        remplace_numero=ligne.remplace_numero,
        remplace_date=ligne.remplace_date,
        pdf_empreinte=ligne.pdf_empreinte,
        pdf_chemin=ligne.pdf_chemin,
        type_facture=TypeFacture(str(ligne.type_facture)),
        annule_facture_id=ligne.annule_facture_id,
        annule_facture_numero=ligne.annule_facture_numero,
        annule_facture_date=ligne.annule_facture_date,
        est_annulee=annulee,
        sejour_reference=ligne.sejour_reference,
        sejour_periode=ligne.sejour_periode,
    )


def _identite_de_session(session) -> IdentiteFacturation:
    hotel_id = session.info.get("hotel_id") or exiger_hotel_id()
    ligne = session.get(IdentiteTable, hotel_id)
    if ligne is None:
        return identite_vide()
    return IdentiteFacturation(
        nom_commercial=ligne.nom_commercial,
        denomination=ligne.denomination,
        forme_juridique=None if ligne.forme_juridique is None else FormeJuridique(str(ligne.forme_juridique)),
        capital_centimes=ligne.capital_centimes,
        adresse_siege=ligne.adresse_siege,
        adresse_facturation=ligne.adresse_facturation,
        siren=ligne.siren,
        siret=ligne.siret,
        immatriculation=ligne.immatriculation,
        numero_tva=ligne.numero_tva,
        regime_tva=None if ligne.regime_tva is None else RegimeTVA(str(ligne.regime_tva)),
        taux_hebergement_pour_mille=ligne.taux_hebergement_pour_mille,
        delai_paiement_jours=ligne.delai_paiement_jours,
        conditions_paiement=ligne.conditions_paiement,
        escompte=ligne.escompte,
        penalites=ligne.penalites,
        informations_supplementaires=ligne.informations_supplementaires,
    )


def _copier_identite(ligne: IdentiteTable, identite: IdentiteFacturation) -> None:
    ligne.nom_commercial = identite.nom_commercial
    ligne.denomination = identite.denomination
    ligne.forme_juridique = identite.forme_juridique
    ligne.capital_centimes = identite.capital_centimes
    ligne.adresse_siege = identite.adresse_siege
    ligne.adresse_facturation = identite.adresse_facturation
    ligne.siren = identite.siren
    ligne.siret = identite.siret
    ligne.immatriculation = identite.immatriculation
    ligne.numero_tva = identite.numero_tva
    ligne.regime_tva = identite.regime_tva
    ligne.taux_hebergement_pour_mille = identite.taux_hebergement_pour_mille
    ligne.delai_paiement_jours = identite.delai_paiement_jours
    ligne.conditions_paiement = identite.conditions_paiement
    ligne.escompte = identite.escompte
    ligne.penalites = identite.penalites
    ligne.informations_supplementaires = identite.informations_supplementaires


def _charger(session, sejour_id: int) -> Reservation | None:
    return session.exec(
        select(Reservation)
        .where(Reservation.id == sejour_id)
        .options(
            selectinload(Reservation.client),
            selectinload(Reservation.sejours).selectinload(Sejour.chambre).selectinload(Chambre.type_de_chambre),
            selectinload(Reservation.sejours).selectinload(Sejour.taxes_sejour).selectinload(SejourTaxeSejour.dates),
            selectinload(Reservation.consommations),
            selectinload(Reservation.reglements),
        )
    ).first()


def _chargement_facture():
    return (
        selectinload(FactureTable.lignes),
        selectinload(FactureTable.ventilations),
        selectinload(FactureTable.reglements_figes),
    )


def _courante(session, sejour_id: int) -> FactureTable | None:
    return session.exec(
        select(FactureTable)
        .where(
            FactureTable.reservation_id == sejour_id,
            FactureTable.courante.is_(True),
            FactureTable.type_facture == TypeFacture.facture,
        )
        .options(*_chargement_facture())
        .order_by(FactureTable.numero.desc())
    ).first()


def _empreinte(apercu: ApercuFacture) -> str:
    brut = asdict(apercu)
    brut.pop("empreinte")
    payload = json.dumps(_primitif(brut), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


def _primitif(valeur):
    if isinstance(valeur, dict):
        return {cle: _primitif(item) for cle, item in valeur.items()}
    if isinstance(valeur, list | tuple):
        return [_primitif(item) for item in valeur]
    if isinstance(valeur, date):
        return valeur.isoformat()
    if isinstance(
        valeur,
        FormeJuridique | RegimeTVA | TypeDestinataire | CategorieLigne | NatureReglement | TypeFacture,
    ):
        return valeur.value
    return valeur


def _jour(moment: datetime) -> date:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(fuseau_hotel()).date()


def _vide(valeur: str | None) -> str | None:
    if valeur is None:
        return None
    texte = valeur.strip()
    return texte or None


def _code(valeur: str | None) -> str | None:
    texte = _vide(valeur)
    if texte is None:
        return None
    return texte.replace(" ", "")


def _tva(valeur: str | None) -> str | None:
    texte = _code(valeur)
    return None if texte is None else texte.upper()


def _siren_valide(valeur: str) -> bool:
    return len(valeur) == 9 and valeur.isdigit()


def _siret_valide(valeur: str) -> bool:
    return len(valeur) == 14 and valeur.isdigit()


def _tva_valide(valeur: str) -> bool:
    return len(valeur) == 13 and valeur.startswith("FR") and valeur[2:].isalnum()
