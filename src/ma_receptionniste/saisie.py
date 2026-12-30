import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload
from sqlmodel import Session, func, select

from ma_receptionniste.consommation_recurrente import (
    chambres_du_sejour,
    definir_dates,
    jours_du_sejour,
    jours_par_chambre,
)
from ma_receptionniste.db import get_session
from ma_receptionniste.disponibilites_wubook import (
    signaler_modification_catalogue_disponibilites,
    signaler_modification_disponibilites,
)
from ma_receptionniste.erreurs_pg import est_violation_cle_etrangere, est_violation_unicite, nom_contrainte
from ma_receptionniste.etiquettes import appliquer_etiquettes_sejour_en_session
from ma_receptionniste.facturation import (
    TAUX_TVA_DEFAUT,
    TAUX_TVA_POUR_MILLE,
    EmissionImpossible,
    aujourd_hui_hotel,
    elements_a_facturer,
    emettre_facture,
    format_euros,
    fuseau_hotel,
    libelle_taux,
    nuits,
    numero_sans_archive,
    obtenir_facture_courante,
    preparer_apercu,
    prix_nuit_depuis_montant,
    totaux,
)
from ma_receptionniste.models import (
    LIBELLES_MODES_PAR_DEFAUT,
    STATUTS_INACTIFS,
    CategorieComptable,
    CategorieProduit,
    Chambre,
    ChambreTarif,
    ChambreVirtuelle,
    Client,
    Consommation,
    DemandeRemboursement,
    EtatChambre,
    Historique,
    LienPaiement,
    ModeCalculTaxeSejour,
    ModePaiement,
    NatureHebergement,
    OccupationChambre,
    Produit,
    Reglement,
    Reservation,
    Sejour,
    SejourEtiquette,
    SejourTaxeSejour,
    SejourTaxeSejourDate,
    StatutCollecteTaxe,
    StatutReservation,
    TypeChambre,
)
from ma_receptionniste.photos_types import cles_photos, effacer_fichiers
from ma_receptionniste.sejours import (
    INCHANGE,
    SejourInvalide,
    appliquer_delogements,
    chambre_libre,
    enregistrer_sejour,
    verifier_dates_sejour,
    verifier_delogements_en_session,
)
from ma_receptionniste.taxes_sejour import synchroniser_taxes_sejour_en_session
from ma_receptionniste.tenant import exiger_hotel_id

NOM_PRODUIT_DISCOUNT = "Discount"
CHAMPS_CLIENT = ("nom", "pays", "telephone", "email", "adresse", "notes_client")
CHAMPS_HEURE = frozenset({"heure_check_in", "heure_check_out"})
STATUTS_DUPLICATION = (StatutReservation.confirmee, StatutReservation.option_devis)
_MOTIF_HEURE = re.compile(r"^(\d{1,2})(?:\s*[hH]\s*(\d{2})?|:(\d{2})(?::(\d{2}))?)$")

# Champs du haut de la fiche séjour, dans l'ordre d'affichage et du journal.
CHAMPS_FICHE: dict[str, tuple[type[Client] | type[Reservation], str]] = {
    "nom_occupant": (Reservation, "Occupant"),
    "partenaire": (Reservation, "Partenaire"),
    "numero_reservation_partenaire": (Reservation, "Numéro Partenaire"),
    "statut": (Reservation, "Statut"),
    "heure_check_in": (Reservation, "Heure check-in"),
    "heure_check_out": (Reservation, "Heure check-out"),
    "nom": (Client, "Nom"),
    "pays": (Client, "Pays de nat."),
    "telephone": (Client, "Téléphone"),
    "telephone_occupant": (Reservation, "Tel. Résa"),
    "email": (Client, "Email"),
    "email_occupant": (Reservation, "Email Résa"),
    "adresse": (Client, "Adresse"),
    "notes": (Reservation, "Notes"),
    "notes_client": (Client, "Notes Client"),
    "facturation": (Reservation, "Facturation client"),
    "notes_informatiques": (Reservation, "Notes informatiques"),
}
ATTRIBUTS_FICHE = {"notes_client": "notes"}


class FicheInvalide(ValueError):
    """Une valeur obligatoire de la fiche est vide."""


class FacturationImpossible(ValueError):
    """Une réservation annulée ne reçoit pas de facture."""


class CatalogueInvalide(ValueError):
    """Un libellé, une occupation ou un lien de chambre est refusé."""


class ProduitInvalide(ValueError):
    """Un produit ou une vente de produit est refusé."""


class ReglementInvalide(ValueError):
    """Un règlement est refusé."""


def creer_type_chambre(
    libelle: str,
    *,
    nom_raccourci: str | None = None,
    prix_defaut: float = 0,
    prix_mini: float = 0,
    channel_manager_uniquement: bool = False,
    description: str = "",
    capacite: int | None = None,
    prix_maxi: float | None = None,
    nature: NatureHebergement | str | None = None,
) -> int:
    propre = _exiger_libelle(libelle)
    raccourci = _exiger_raccourci(nom_raccourci)
    defaut, mini = _exiger_prix(prix_defaut), _exiger_prix(prix_mini)
    maxi = _exiger_prix_optionnel(prix_maxi)
    _verifier_borne_prix(mini, maxi)
    capacite_propre = _exiger_capacite(capacite)
    nature_propre = _exiger_nature(nature)
    description_propre = (description or "").strip()
    with get_session() as session:
        if _type_existe(session, propre):
            raise CatalogueInvalide("Ce type existe déjà")
        if raccourci is not None and _raccourci_existe(session, raccourci):
            raise CatalogueInvalide("Ce nom raccourci existe déjà")
        type_chambre = TypeChambre(
            libelle=propre,
            description=description_propre,
            nom_raccourci=raccourci,
            capacite=capacite_propre,
            prix_defaut=defaut,
            prix_mini=mini,
            prix_maxi=maxi,
            nature=nature_propre,
            channel_manager_uniquement=channel_manager_uniquement,
        )
        session.add(type_chambre)
        _commit_type(session)
        return type_chambre.id


def enregistrer_type_chambre(
    type_chambre_id: int,
    libelle: str,
    nom_raccourci: str | None,
    prix_defaut: float,
    prix_mini: float,
    channel_manager_uniquement: bool,
    *,
    description: str | None = None,
    capacite: Any = INCHANGE,
    prix_maxi: Any = INCHANGE,
    nature: Any = INCHANGE,
) -> bool:
    propre = _exiger_libelle(libelle)
    raccourci = _exiger_raccourci(nom_raccourci)
    defaut, mini = _exiger_prix(prix_defaut), _exiger_prix(prix_mini)
    capacite_saisie = INCHANGE if capacite is INCHANGE else _exiger_capacite(capacite)
    maxi_saisi = INCHANGE if prix_maxi is INCHANGE else _exiger_prix_optionnel(prix_maxi)
    nature_saisie = INCHANGE if nature is INCHANGE else _exiger_nature(nature)
    with get_session() as session:
        type_chambre = session.get(TypeChambre, type_chambre_id)
        if type_chambre is None:
            raise CatalogueInvalide("Ce type est introuvable")
        description_propre = type_chambre.description if description is None else description.strip()
        capacite_finale = type_chambre.capacite if capacite_saisie is INCHANGE else capacite_saisie
        maxi_final = type_chambre.prix_maxi if maxi_saisi is INCHANGE else maxi_saisi
        nature_actuelle = (
            NatureHebergement(str(type_chambre.nature)) if type_chambre.nature is not None else None
        )
        nature_finale = nature_actuelle if nature_saisie is INCHANGE else nature_saisie
        _verifier_borne_prix(mini, maxi_final)
        if (
            type_chambre.libelle == propre
            and type_chambre.description == description_propre
            and type_chambre.nom_raccourci == raccourci
            and type_chambre.capacite == capacite_finale
            and type_chambre.prix_defaut == defaut
            and type_chambre.prix_mini == mini
            and type_chambre.prix_maxi == maxi_final
            and nature_actuelle == nature_finale
            and bool(type_chambre.channel_manager_uniquement) == bool(channel_manager_uniquement)
        ):
            return False
        if type_chambre.libelle != propre and _type_existe(session, propre):
            raise CatalogueInvalide("Ce type existe déjà")
        if (
            raccourci is not None
            and raccourci != type_chambre.nom_raccourci
            and _raccourci_existe(session, raccourci, sauf_type_id=type_chambre.id)
        ):
            raise CatalogueInvalide("Ce nom raccourci existe déjà")
        type_chambre.libelle = propre
        type_chambre.description = description_propre
        type_chambre.nom_raccourci = raccourci
        type_chambre.capacite = capacite_finale
        type_chambre.prix_defaut = defaut
        type_chambre.prix_mini = mini
        type_chambre.prix_maxi = maxi_final
        type_chambre.nature = nature_finale
        type_chambre.channel_manager_uniquement = channel_manager_uniquement
        session.add(type_chambre)
        _commit_type(session)
        return True


def renommer_type_chambre(type_chambre_id: int, libelle: str) -> bool:
    propre = _exiger_libelle(libelle)
    with get_session() as session:
        type_chambre = session.get(TypeChambre, type_chambre_id)
        if type_chambre is None:
            raise CatalogueInvalide("Ce type est introuvable")
        if type_chambre.libelle == propre:
            return False
        if _type_existe(session, propre):
            raise CatalogueInvalide("Ce type existe déjà")
        type_chambre.libelle = propre
        _commit_type(session)
        return True


def supprimer_type_chambre(type_chambre_id: int) -> bool:
    cles: list[str] = []
    with get_session() as session:
        type_chambre = session.get(TypeChambre, type_chambre_id)
        if type_chambre is None:
            raise CatalogueInvalide("Ce type est introuvable")
        connu = _connu_wubook(session, type_chambre.wubook_id)
        if _chambre_cite(session, Chambre.type_chambre_id, type_chambre_id):
            raise CatalogueInvalide("Ce type est utilisé par une chambre")
        if _virtuelle_cite(session, type_chambre_id, ignorer_a_supprimer=connu):
            raise CatalogueInvalide("Ce type est utilisé par une chambre virtuelle")
        sejour = select(Sejour.id).where(Sejour.type_chambre_id == type_chambre_id).limit(1)
        if session.exec(sejour).first() is not None:
            raise CatalogueInvalide("Ce type est utilisé par un séjour")
        if connu:
            type_chambre.a_supprimer = True
            session.add(type_chambre)
            session.commit()
            return False
        cles = cles_photos(session, type_chambre_id)
        session.delete(type_chambre)
        _commit_utilise(session, "Ce type est utilisé par une chambre ou un séjour")
    if cles:
        effacer_fichiers(cles)
    return True


def annuler_suppression_type_chambre(type_chambre_id: int) -> None:
    with get_session() as session:
        type_chambre = session.get(TypeChambre, type_chambre_id)
        if type_chambre is None:
            raise CatalogueInvalide("Ce type est introuvable")
        if type_chambre.a_supprimer:
            type_chambre.a_supprimer = False
            session.add(type_chambre)
            session.commit()


def creer_chambre_virtuelle(
    type_chambre_id: int,
    nom_raccourci: str | None,
    prix_defaut: float | str | None,
    prix_mini: float | str | None,
    *,
    description: str = "",
    nom: str | None = None,
    capacite: int | None = None,
    enfants: int | None = None,
    baisse_disponibilite: int | None = None,
    prix_maxi: float | None = None,
    channel_manager_uniquement: bool | None = None,
) -> int:
    raccourci = _exiger_raccourci_obligatoire(nom_raccourci)
    defaut, mini = _exiger_prix_present(prix_defaut), _exiger_prix_present(prix_mini)
    maxi = _exiger_prix_optionnel(prix_maxi)
    _verifier_borne_prix(mini, maxi)
    nom_propre = _vide(nom)
    capacite_propre = _exiger_capacite(capacite)
    enfants_propres = _exiger_enfants(enfants)
    _verifier_enfants_capacite(enfants_propres, capacite_propre)
    baisse_propre = _exiger_baisse_disponibilite(baisse_disponibilite)
    channel_propre = None if channel_manager_uniquement is None else bool(channel_manager_uniquement)
    with get_session() as session:
        type_chambre = session.get(TypeChambre, type_chambre_id)
        if type_chambre is None:
            raise CatalogueInvalide("Ce type est introuvable")
        if type_chambre.a_supprimer:
            raise CatalogueInvalide("Ce type est marqué à supprimer")
        if _raccourci_existe(session, raccourci):
            raise CatalogueInvalide("Ce nom raccourci existe déjà")
        virtuelle = ChambreVirtuelle(
            type_chambre_id=type_chambre_id,
            description=(description or "").strip(),
            nom=nom_propre,
            nom_raccourci=raccourci,
            capacite=capacite_propre,
            enfants=enfants_propres,
            baisse_disponibilite=baisse_propre,
            prix_defaut=defaut,
            prix_mini=mini,
            prix_maxi=maxi,
            channel_manager_uniquement=channel_propre,
        )
        session.add(virtuelle)
        _commit_type(session)
        return virtuelle.id


def enregistrer_chambre_virtuelle(
    chambre_virtuelle_id: int,
    nom_raccourci: str | None,
    prix_defaut: float | str | None,
    prix_mini: float | str | None,
    *,
    description: str | None = None,
    nom: Any = INCHANGE,
    capacite: Any = INCHANGE,
    enfants: Any = INCHANGE,
    baisse_disponibilite: Any = INCHANGE,
    prix_maxi: Any = INCHANGE,
    channel_manager_uniquement: Any = INCHANGE,
) -> bool:
    raccourci = _exiger_raccourci_obligatoire(nom_raccourci)
    defaut, mini = _exiger_prix_present(prix_defaut), _exiger_prix_present(prix_mini)
    nom_saisi = INCHANGE if nom is INCHANGE else _vide(nom)
    capacite_saisie = INCHANGE if capacite is INCHANGE else _exiger_capacite(capacite)
    enfants_saisis = INCHANGE if enfants is INCHANGE else _exiger_enfants(enfants)
    baisse_saisie = INCHANGE if baisse_disponibilite is INCHANGE else _exiger_baisse_disponibilite(baisse_disponibilite)
    maxi_saisi = INCHANGE if prix_maxi is INCHANGE else _exiger_prix_optionnel(prix_maxi)
    channel_saisi = (
        INCHANGE
        if channel_manager_uniquement is INCHANGE
        else (None if channel_manager_uniquement is None else bool(channel_manager_uniquement))
    )
    with get_session() as session:
        virtuelle = session.get(ChambreVirtuelle, chambre_virtuelle_id)
        if virtuelle is None:
            raise CatalogueInvalide("Cette chambre virtuelle est introuvable")
        description_propre = virtuelle.description if description is None else description.strip()
        nom_final = virtuelle.nom if nom_saisi is INCHANGE else nom_saisi
        capacite_finale = virtuelle.capacite if capacite_saisie is INCHANGE else capacite_saisie
        enfants_finals = virtuelle.enfants if enfants_saisis is INCHANGE else enfants_saisis
        baisse_finale = virtuelle.baisse_disponibilite if baisse_saisie is INCHANGE else baisse_saisie
        maxi_final = virtuelle.prix_maxi if maxi_saisi is INCHANGE else maxi_saisi
        channel_final = virtuelle.channel_manager_uniquement if channel_saisi is INCHANGE else channel_saisi
        _verifier_borne_prix(mini, maxi_final)
        _verifier_enfants_capacite(enfants_finals, capacite_finale)
        if (
            virtuelle.nom_raccourci == raccourci
            and virtuelle.description == description_propre
            and virtuelle.nom == nom_final
            and virtuelle.capacite == capacite_finale
            and virtuelle.enfants == enfants_finals
            and virtuelle.baisse_disponibilite == baisse_finale
            and virtuelle.prix_defaut == defaut
            and virtuelle.prix_mini == mini
            and virtuelle.prix_maxi == maxi_final
            and virtuelle.channel_manager_uniquement == channel_final
        ):
            return False
        if (
            raccourci != virtuelle.nom_raccourci
            and _raccourci_existe(session, raccourci, sauf_virtuelle_id=virtuelle.id)
        ):
            raise CatalogueInvalide("Ce nom raccourci existe déjà")
        virtuelle.nom_raccourci = raccourci
        virtuelle.description = description_propre
        virtuelle.nom = nom_final
        virtuelle.capacite = capacite_finale
        virtuelle.enfants = enfants_finals
        virtuelle.baisse_disponibilite = baisse_finale
        virtuelle.prix_defaut = defaut
        virtuelle.prix_mini = mini
        virtuelle.prix_maxi = maxi_final
        virtuelle.channel_manager_uniquement = channel_final
        session.add(virtuelle)
        _commit_type(session)
        return True


def supprimer_chambre_virtuelle(chambre_virtuelle_id: int) -> bool:
    with get_session() as session:
        virtuelle = session.get(ChambreVirtuelle, chambre_virtuelle_id)
        if virtuelle is None:
            raise CatalogueInvalide("Cette chambre virtuelle est introuvable")
        if _connu_wubook(session, virtuelle.wubook_id):
            virtuelle.a_supprimer = True
            session.add(virtuelle)
            session.commit()
            return False
        session.delete(virtuelle)
        session.commit()
        return True


def annuler_suppression_chambre_virtuelle(chambre_virtuelle_id: int) -> None:
    with get_session() as session:
        virtuelle = session.get(ChambreVirtuelle, chambre_virtuelle_id)
        if virtuelle is None:
            raise CatalogueInvalide("Cette chambre virtuelle est introuvable")
        parent = session.get(TypeChambre, virtuelle.type_chambre_id)
        if parent is not None and parent.a_supprimer:
            raise CatalogueInvalide("Annulez d'abord la suppression du type")
        if virtuelle.a_supprimer:
            virtuelle.a_supprimer = False
            session.add(virtuelle)
            session.commit()


def creer_occupation_chambre(nombre_personnes: int, type_lits: str) -> int:
    personnes, lits = _exiger_occupation(nombre_personnes, type_lits)
    with get_session() as session:
        if _occupation_existe(session, personnes, lits):
            raise CatalogueInvalide("Cette occupation existe déjà")
        occupation = OccupationChambre(nombre_personnes=personnes, type_lits=lits)
        session.add(occupation)
        _commit_unique(session, "Cette occupation existe déjà")
        return occupation.id


def modifier_occupation_chambre(occupation_chambre_id: int, nombre_personnes: int, type_lits: str) -> bool:
    personnes, lits = _exiger_occupation(nombre_personnes, type_lits)
    with get_session() as session:
        occupation = session.get(OccupationChambre, occupation_chambre_id)
        if occupation is None:
            raise CatalogueInvalide("Cette occupation est introuvable")
        if occupation.nombre_personnes == personnes and occupation.type_lits == lits:
            return False
        if _occupation_existe(session, personnes, lits):
            raise CatalogueInvalide("Cette occupation existe déjà")
        occupation.nombre_personnes = personnes
        occupation.type_lits = lits
        _commit_unique(session, "Cette occupation existe déjà")
        return True


def supprimer_occupation_chambre(occupation_chambre_id: int) -> None:
    with get_session() as session:
        occupation = session.get(OccupationChambre, occupation_chambre_id)
        if occupation is None:
            raise CatalogueInvalide("Cette occupation est introuvable")
        if _chambre_cite(session, Chambre.occupation_chambre_id, occupation_chambre_id):
            raise CatalogueInvalide("Cette occupation est utilisée par une chambre")
        session.delete(occupation)
        _commit_utilise(session, "Cette occupation est utilisée par une chambre")


def _verrouiller_ordre_chambres(session: Session) -> None:
    hotel_id = session.info.get("hotel_id") or exiger_hotel_id()
    session.connection().execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:cle, 0))"),
        {"cle": f"ordre_chambres:{hotel_id}"},
    )


def creer_chambre(
    nom: str,
    position: int | None = None,
    *,
    type_chambre_id: int | None = None,
    occupation_chambre_id: int | None = None,
    etage: int = 0,
    chambres_virtuelles_ids: list[int] | None = None,
    non_vendable: bool = False,
) -> int:
    etage = _exiger_etage(etage)
    with get_session() as session:
        if position is None:
            _verrouiller_ordre_chambres(session)
            derniere_position = session.exec(select(func.max(Chambre.position))).one()
            position = 1 if derniere_position is None else derniere_position + 1
        _exiger_liens(session, type_chambre_id, occupation_chambre_id)
        virtuelles = _exiger_chambres_virtuelles(session, chambres_virtuelles_ids or [])
        chambre = Chambre(
            nom=nom.strip(),
            position=position,
            etage=etage,
            non_vendable=non_vendable,
            type_chambre_id=type_chambre_id,
            occupation_chambre_id=occupation_chambre_id,
        )
        chambre.chambres_virtuelles = virtuelles
        session.add(chambre)
        _commit_liens(session)
        chambre_id = chambre.id
    if type_chambre_id is not None:
        signaler_modification_catalogue_disponibilites()
    return chambre_id


def reordonner_chambres(ordre: list[int], ordre_affiche: tuple[int, ...]) -> bool:
    if (
        len(ordre) != len(ordre_affiche)
        or any(type(identifiant) is not int for identifiant in ordre)
        or set(ordre) != set(ordre_affiche)
    ):
        raise CatalogueInvalide("L'ordre des chambres est invalide")

    with get_session() as session:
        _verrouiller_ordre_chambres(session)
        chambres = session.exec(select(Chambre).order_by(Chambre.position, Chambre.nom)).all()
        ordre_actuel = tuple(chambre.id for chambre in chambres)
        if ordre_actuel == tuple(ordre):
            return False
        if ordre_actuel != ordre_affiche:
            raise CatalogueInvalide("La liste des chambres a changé. Recommencez le déplacement.")

        par_id = {chambre.id: chambre for chambre in chambres}
        for position, identifiant in enumerate(ordre, start=1):
            par_id[identifiant].position = position
        session.commit()
        return True


def modifier_etage_chambre(chambre_id: int, etage: int) -> bool:
    etage = _exiger_etage(etage)
    with get_session() as session:
        chambre = session.get(Chambre, chambre_id)
        if chambre is None:
            raise CatalogueInvalide("Cette chambre est introuvable")
        if chambre.etage == etage:
            return False
        chambre.etage = etage
        session.add(chambre)
        session.commit()
        return True


def definir_chambre_non_vendable(chambre_id: int, non_vendable: bool) -> bool:
    """Exclut (ou réintègre) la chambre des statistiques, des disponibilités et des envois WuBook."""
    with get_session() as session:
        chambre = session.get(Chambre, chambre_id)
        if chambre is None:
            raise CatalogueInvalide("Cette chambre est introuvable")
        if chambre.non_vendable == non_vendable:
            return False
        chambre.non_vendable = non_vendable
        session.add(chambre)
        session.commit()
    signaler_modification_catalogue_disponibilites()
    return True


def _exiger_etage(etage: int) -> int:
    if isinstance(etage, bool) or not isinstance(etage, (int, float)) or not float(etage).is_integer():
        raise CatalogueInvalide("L'étage doit être un nombre entier")
    return int(etage)


def attribuer_type_chambre(chambre_id: int, type_chambre_id: int | None) -> bool:
    with get_session() as session:
        chambre = session.get(Chambre, chambre_id)
        if chambre is None or chambre.type_chambre_id == type_chambre_id:
            return False
        if type_chambre_id is not None and session.get(TypeChambre, type_chambre_id) is None:
            raise CatalogueInvalide("Ce type est introuvable")
        chambre.type_chambre_id = type_chambre_id
        session.add(chambre)
        _commit_lien(session, "Ce type est introuvable")
    signaler_modification_catalogue_disponibilites()
    return True


def attribuer_chambres_virtuelles(chambre_id: int, chambres_virtuelles_ids: list[int]) -> bool:
    with get_session() as session:
        chambre = session.get(Chambre, chambre_id)
        if chambre is None:
            raise CatalogueInvalide("Cette chambre est introuvable")
        virtuelles = _exiger_chambres_virtuelles(session, chambres_virtuelles_ids)
        if {virtuelle.id for virtuelle in chambre.chambres_virtuelles} == {virtuelle.id for virtuelle in virtuelles}:
            return False
        chambre.chambres_virtuelles = virtuelles
        _commit_lien(session, "Une chambre virtuelle est introuvable")
        return True


def attribuer_occupation_chambre(chambre_id: int, occupation_chambre_id: int | None) -> bool:
    with get_session() as session:
        chambre = session.get(Chambre, chambre_id)
        if chambre is None or chambre.occupation_chambre_id == occupation_chambre_id:
            return False
        if occupation_chambre_id is not None and session.get(OccupationChambre, occupation_chambre_id) is None:
            raise CatalogueInvalide("Cette occupation est introuvable")
        chambre.occupation_chambre_id = occupation_chambre_id
        session.add(chambre)
        _commit_lien(session, "Cette occupation est introuvable")
        return True


def basculer_etat(chambre_id: int) -> EtatChambre | None:
    with get_session() as session:
        chambre = session.get(Chambre, chambre_id)
        if chambre is None:
            return None
        etat = EtatChambre.pret if str(chambre.etat) == EtatChambre.non_pret else EtatChambre.non_pret
        chambre.etat = etat
        session.add(chambre)
        session.commit()
        return etat


def definir_etat_chambre(chambre_id: int, etat: EtatChambre | str) -> EtatChambre | None:
    """Fixe de manière idempotente l'état de préparation d'une chambre."""
    try:
        cible = EtatChambre(str(etat))
    except ValueError as erreur:
        raise CatalogueInvalide("État de chambre invalide") from erreur
    with get_session() as session:
        chambre = session.get(Chambre, chambre_id)
        if chambre is None:
            return None
        if str(chambre.etat) != cible.value:
            chambre.etat = cible
            session.add(chambre)
            session.commit()
        return cible


def appliquer_arrivee(session: Session, sejour: Sejour, arrive: bool) -> None:
    """Enregistre l'arrivée. False vers True rend la chambre non prête ; l'inverse la rend prête."""
    arrive = bool(arrive)
    if bool(sejour.arrive) == arrive:
        return
    sejour.arrive = arrive
    session.add(sejour)
    chambre = session.get(Chambre, sejour.chambre_id)
    if chambre is None:
        return
    chambre.etat = EtatChambre.non_pret if arrive else EtatChambre.pret
    session.add(chambre)


def definir_arrivee_sejour(sejour_id: int, arrive: bool) -> None:
    with get_session() as session:
        sejour = session.get(Sejour, sejour_id)
        if sejour is None:
            return
        appliquer_arrivee(session, sejour, arrive)
        session.commit()


def creer_client(
    nom: str,
    email: str | None = None,
    telephone: str | None = None,
    adresse: str | None = None,
    notes: str | None = None,
    pays: str | None = None,
) -> int:
    nom_propre = nom.strip()
    with get_session() as session:
        client = Client(
            nom=nom_propre,
            pays=_vide(pays),
            email=_vide(email),
            telephone=_vide(telephone),
            adresse=_vide(adresse),
            notes=_vide(notes),
        )
        session.add(client)
        session.commit()
        return client.id


def modifier_client(
    client_id: int,
    *,
    nom: Any = INCHANGE,
    email: Any = INCHANGE,
    telephone: Any = INCHANGE,
    adresse: Any = INCHANGE,
    notes: Any = INCHANGE,
    pays: Any = INCHANGE,
) -> bool:
    """Met à jour les champs fournis d'une fiche client existante."""
    with get_session() as session:
        client = session.get(Client, client_id)
        if client is None:
            raise FicheInvalide("Ce client est introuvable")
        modifie = False
        if nom is not INCHANGE:
            nom_propre = _vide(nom)
            if nom_propre is None:
                raise FicheInvalide("Le nom du client est obligatoire")
            if client.nom != nom_propre:
                client.nom = nom_propre
                modifie = True
        for attr, brut in (
            ("email", email),
            ("telephone", telephone),
            ("adresse", adresse),
            ("notes", notes),
            ("pays", pays),
        ):
            if brut is INCHANGE:
                continue
            propre = _vide(brut)
            if getattr(client, attr) != propre:
                setattr(client, attr, propre)
                modifie = True
        if modifie:
            session.add(client)
            session.commit()
        return modifie


def creer_reservation(client_id: int | None = None) -> int:
    with get_session() as session:
        reservation = Reservation(client_id=client_id)
        session.add(reservation)
        session.commit()
        return reservation.id


def creer_reservation_complete(
    *,
    client_id: int | None = None,
    champs_fiche: Mapping[str, Any] | None = None,
    sejours: Sequence[Mapping[str, Any]] = (),
    user_id: int | None = None,
) -> int:
    """Crée atomiquement une réservation, ses informations de fiche et ses séjours initiaux."""
    valeurs = dict(champs_fiche or {})
    champs_resa_autorises = {
        "nom_occupant",
        "telephone_occupant",
        "email_occupant",
        "partenaire",
        "numero_reservation_partenaire",
        "statut",
        "heure_check_in",
        "heure_check_out",
        "notes",
        "notes_internes",
        "notes_informatiques",
        "facturation",
    }
    plages_modifiees: list[tuple[date, date]] = []
    with get_session() as session:
        if client_id is not None and session.get(Client, client_id) is None:
            raise FicheInvalide("Ce client est introuvable")
        reservation = Reservation(client_id=client_id)
        for cle, brut in valeurs.items():
            if cle not in champs_resa_autorises:
                continue
            if cle == "notes_internes":
                setattr(reservation, cle, _vide(brut))
            else:
                setattr(reservation, cle, _valeur_fiche(cle, brut))
        if _statut_inactif(reservation.statut):
            reservation.annulee_le = datetime.now(UTC)
        session.add(reservation)
        session.flush()
        assert reservation.id is not None

        for ligne in sejours:
            donnees_sejour = dict(ligne)
            arrive = bool(donnees_sejour.pop("arrive", False))
            donnees_sejour.setdefault("nom_client", None)
            sejour_cree = _ajouter_sejour_en_session(session, reservation.id, user_id, **donnees_sejour)
            if arrive or _statut_egal(reservation.statut, StatutReservation.en_cours):
                appliquer_arrivee(session, sejour_cree, True)
            plages_modifiees.append((sejour_cree.date_debut, sejour_cree.date_fin))

        if not sejours:
            _journaliser(session, reservation.id, user_id, "Réservation créée")

        statut_final = reservation.statut
        session.commit()
        reservation_id = reservation.id

    if not _statut_inactif(statut_final):
        for debut, fin in plages_modifiees:
            signaler_modification_disponibilites(debut, fin)
    return reservation_id


def _statut_duplication(source: Reservation, statut: StatutReservation | str | None) -> StatutReservation:
    if statut is None:
        return (
            StatutReservation.option_devis
            if _statut_egal(source.statut, StatutReservation.option_devis)
            else StatutReservation.confirmee
        )
    statut_cible = _valeur_fiche("statut", statut)
    if statut_cible not in STATUTS_DUPLICATION:
        raise FicheInvalide("Le statut de la réservation dupliquée doit être Confirmé ou Option Devis")
    assert isinstance(statut_cible, StatutReservation)
    return statut_cible


def _calculer_decalage_duplication(
    sejours_source: Sequence[Sejour],
    nouvelle_date_debut: date | None,
    nouvelle_date_fin: date | None,
) -> tuple[timedelta, tuple[date, date] | None]:
    if not sejours_source:
        return timedelta(0), None
    debut_source = min(sejour.date_debut for sejour in sejours_source)
    fin_source = max(sejour.date_fin for sejour in sejours_source)
    meme_periode = len({(sejour.date_debut, sejour.date_fin) for sejour in sejours_source}) == 1
    if nouvelle_date_debut is None and nouvelle_date_fin is not None:
        raise SejourInvalide("Indiquez la date d'arrivée")
    if nouvelle_date_debut is None:
        return timedelta(0), None
    if nouvelle_date_fin is None:
        return nouvelle_date_debut - debut_source, None
    verifier_dates_sejour(nouvelle_date_debut, nouvelle_date_fin)
    delta = nouvelle_date_debut - debut_source
    if meme_periode:
        return delta, (nouvelle_date_debut, nouvelle_date_fin)
    if nouvelle_date_fin != fin_source + delta:
        raise SejourInvalide("Pour une réservation à séjours décalés, seule la date d'arrivée peut être modifiée")
    return delta, None


def _copier_taxes_sejour(
    session: Session,
    sejour_src: Sejour,
    nouveau_sejour: Sejour,
    delta: timedelta,
) -> None:
    taxes_source = list(sejour_src.taxes_sejour)
    if any(taxe.synchronisee for taxe in taxes_source):
        synchroniser_taxes_sejour_en_session(session, nouveau_sejour, nouveau=True)
    jours_src = set(jours_du_sejour(sejour_src))
    jours_cible = set(jours_du_sejour(nouveau_sejour))
    for taxe_src in taxes_source:
        if taxe_src.synchronisee:
            continue
        dates_src = {selection.date for selection in taxe_src.dates}
        if not dates_src:
            nouvelles_dates: set[date] = set()
        elif jours_src and dates_src >= jours_src:
            nouvelles_dates = set(jours_cible)
        else:
            nouvelles_dates = {jour + delta for jour in dates_src} & jours_cible
        mode = ModeCalculTaxeSejour(str(taxe_src.mode_calcul))
        if mode is ModeCalculTaxeSejour.forfait_sejour:
            qte_nuit = 0
            qte = taxe_src.quantite
        else:
            qte_nuit = taxe_src.quantite_par_nuit
            qte = qte_nuit * len(nouvelles_dates)
        ligne = SejourTaxeSejour(
            sejour_id=nouveau_sejour.id,
            taxe_sejour_id=taxe_src.taxe_sejour_id,
            libelle=taxe_src.libelle,
            prix_unitaire_centimes=taxe_src.prix_unitaire_centimes,
            mode_calcul=mode,
            quantite_par_nuit=qte_nuit,
            quantite=qte,
            statut_collecte=StatutCollecteTaxe(str(taxe_src.statut_collecte)),
            motif_exoneration=taxe_src.motif_exoneration,
            synchronisee=False,
            facture_id=None,
            dates=[SejourTaxeSejourDate(date=jour) for jour in sorted(nouvelles_dates)],
        )
        session.add(ligne)


def _copier_consommation_dupliquee(
    session: Session,
    nouvelle_reservation_id: int,
    conso_src: Consommation,
    sejours_source: Sequence[Sejour],
    nouveaux_sejours: Sequence[Sejour],
    chambre_par_sejour_src: Mapping[int, int],
    correspondance_chambres: Mapping[int, int],
    jours_src_par_chambre: Mapping[int, set[date]],
    jours_cible_par_chambre: Mapping[int, set[date]],
    delta: timedelta,
) -> None:
    premiere_chambre_cible = nouveaux_sejours[0].chambre_id if nouveaux_sejours else None
    if not nouveaux_sejours:
        cible_chambre_id = None
    elif conso_src.chambre_id is None:
        cible_chambre_id = premiere_chambre_cible if conso_src.quantite_par_jour is not None else None
    else:
        cible_chambre_id = None
        if conso_src.quantite_par_jour is not None and conso_src.dates:
            dates_conso = {selection.date for selection in conso_src.dates}
            for sejour_src in sejours_source:
                if sejour_src.chambre_id == conso_src.chambre_id and dates_conso.intersection(
                    jours_du_sejour(sejour_src)
                ):
                    cible_chambre_id = chambre_par_sejour_src[sejour_src.id]
                    break
        if cible_chambre_id is None:
            cible_chambre_id = correspondance_chambres.get(conso_src.chambre_id, premiere_chambre_cible)

    nouvelle_conso = Consommation(
        reservation_id=nouvelle_reservation_id,
        chambre_id=cible_chambre_id,
        importee_wubook=False,
        libelle=conso_src.libelle,
        quantite=conso_src.quantite,
        quantite_par_jour=conso_src.quantite_par_jour,
        prix_unitaire_centimes=conso_src.prix_unitaire_centimes,
        taux_tva_pour_mille=conso_src.taux_tva_pour_mille,
        facture_id=None,
    )
    session.add(nouvelle_conso)
    if conso_src.quantite_par_jour is not None:
        if cible_chambre_id is None:
            definir_dates(nouvelle_conso, set())
        else:
            jours_src_ch = jours_src_par_chambre.get(conso_src.chambre_id, set()) if conso_src.chambre_id else set()
            dates_src = {selection.date for selection in conso_src.dates}
            jours_cible_ch = jours_cible_par_chambre.get(cible_chambre_id, set())
            if not dates_src:
                nouvelles_dates: set[date] = set()
            elif jours_src_ch and dates_src >= jours_src_ch:
                nouvelles_dates = set(jours_cible_ch)
            else:
                nouvelles_dates = {jour + delta for jour in dates_src} & jours_cible_ch
            definir_dates(nouvelle_conso, nouvelles_dates)


def dupliquer_reservation(
    reservation_id: int,
    user_id: int | None = None,
    *,
    nouvelle_date_debut: date | None = None,
    nouvelle_date_fin: date | None = None,
    chambres_par_sejour: Mapping[int, int] | None = None,
    statut: StatutReservation | str | None = None,
    copier_sejours: bool = True,
    copier_consommations: bool = True,
    copier_notes: bool = True,
) -> int:
    """Crée une nouvelle réservation copiée depuis ``reservation_id`` avec dates/chambres/options ajustables."""
    plages_modifiees: list[tuple[date, date]] = []
    with get_session() as session:
        source = session.exec(
            select(Reservation)
            .options(
                selectinload(Reservation.sejours).selectinload(Sejour.etiquettes),
                selectinload(Reservation.sejours)
                .selectinload(Sejour.taxes_sejour)
                .selectinload(SejourTaxeSejour.dates),
                selectinload(Reservation.consommations).selectinload(Consommation.dates),
            )
            .where(Reservation.id == reservation_id)
        ).first()
        if source is None:
            raise FicheInvalide("Cette réservation est introuvable")

        statut_cible = _statut_duplication(source, statut)
        nouvelle = Reservation(
            client_id=source.client_id,
            partenaire=source.partenaire,
            nom_occupant=source.nom_occupant,
            telephone_occupant=source.telephone_occupant,
            email_occupant=source.email_occupant,
            heure_check_in=source.heure_check_in,
            heure_check_out=source.heure_check_out,
            statut=statut_cible,
            notes=source.notes if copier_notes else None,
            facturation=source.facturation if copier_notes else None,
        )
        session.add(nouvelle)
        session.flush()
        assert nouvelle.id is not None

        sejours_source = sorted(source.sejours, key=lambda s: (s.date_debut, s.id or 0))
        nouveaux_sejours: list[Sejour] = []
        chambre_par_sejour_src: dict[int, int] = {}
        correspondance_chambres: dict[int, int] = {}
        delta = timedelta(0)

        if copier_sejours:
            if chambres_par_sejour is not None:
                ids_source = {sejour.id for sejour in sejours_source}
                if any(sejour_id not in ids_source for sejour_id in chambres_par_sejour):
                    raise SejourInvalide("Séjour introuvable")
            delta, dates_fixes = _calculer_decalage_duplication(
                sejours_source, nouvelle_date_debut, nouvelle_date_fin
            )
            for sejour_src in sejours_source:
                assert sejour_src.id is not None
                if dates_fixes is not None:
                    cible_debut, cible_fin = dates_fixes
                else:
                    cible_debut, cible_fin = sejour_src.date_debut + delta, sejour_src.date_fin + delta
                cible_chambre_id = (
                    chambres_par_sejour[sejour_src.id]
                    if chambres_par_sejour is not None and sejour_src.id in chambres_par_sejour
                    else sejour_src.chambre_id
                )
                type_chambre_cible = (
                    sejour_src.type_chambre_id if cible_chambre_id == sejour_src.chambre_id else INCHANGE
                )
                anciennes_nuits = nuits(sejour_src.date_debut, sejour_src.date_fin)
                nouvelles_nuits = nuits(cible_debut, cible_fin)
                if nouvelles_nuits == anciennes_nuits:
                    prix_nuit = sejour_src.prix_nuit_centimes
                    montant_total = sejour_src.montant_total_centimes
                elif sejour_src.montant_total_centimes is not None:
                    prix_nuit = sejour_src.prix_nuit_centimes or prix_nuit_depuis_montant(
                        sejour_src.montant_total_centimes, anciennes_nuits
                    )
                    montant_total = None
                else:
                    prix_nuit = sejour_src.prix_nuit_centimes
                    montant_total = None

                nouveau_sejour = enregistrer_sejour(
                    session,
                    reservation_id=nouvelle.id,
                    chambre_id=cible_chambre_id,
                    date_debut=cible_debut,
                    date_fin=cible_fin,
                    nom_client=sejour_src.nom_client,
                    adultes=sejour_src.adultes,
                    enfants=sejour_src.enfants,
                    prix_nuit_centimes=prix_nuit,
                    montant_total_centimes=montant_total,
                    type_chambre_id=type_chambre_cible,
                )
                session.flush()
                assert nouveau_sejour.id is not None
                for etiquette in sejour_src.etiquettes:
                    session.add(SejourEtiquette(sejour_id=nouveau_sejour.id, etiquette_id=etiquette.id))
                _copier_taxes_sejour(session, sejour_src, nouveau_sejour, delta)
                nouveaux_sejours.append(nouveau_sejour)
                plages_modifiees.append((cible_debut, cible_fin))
                chambre_par_sejour_src[sejour_src.id] = cible_chambre_id
                correspondance_chambres.setdefault(sejour_src.chambre_id, cible_chambre_id)

        if copier_consommations and source.consommations:
            jours_src_par_chambre = jours_par_chambre(sejours_source)
            jours_cible_par_chambre = jours_par_chambre(nouveaux_sejours)
            for conso_src in sorted(source.consommations, key=lambda c: (c.date, c.id or 0)):
                _copier_consommation_dupliquee(
                    session,
                    nouvelle.id,
                    conso_src,
                    sejours_source,
                    nouveaux_sejours,
                    chambre_par_sejour_src,
                    correspondance_chambres,
                    jours_src_par_chambre,
                    jours_cible_par_chambre,
                    delta,
                )

        _journaliser(session, nouvelle.id, user_id, f"Réservation dupliquée depuis la réservation n° {source.id}")
        session.commit()
        nouvelle_id = nouvelle.id

    for debut, fin in plages_modifiees:
        signaler_modification_disponibilites(debut, fin)
    return nouvelle_id


def ajouter_sejour(
    reservation_id: int,
    chambre_id: int,
    date_debut: date,
    date_fin: date,
    nom_client: str | None = None,
    adultes: int = 1,
    enfants: int = 0,
    prix_nuit_centimes: int = 0,
    user_id: int | None = None,
    *,
    type_chambre_id: Any = INCHANGE,
    arrive: bool = False,
) -> int:
    with get_session() as session:
        sejour = _ajouter_sejour_en_session(
            session,
            reservation_id,
            user_id,
            chambre_id=chambre_id,
            date_debut=date_debut,
            date_fin=date_fin,
            nom_client=nom_client,
            adultes=adultes,
            enfants=enfants,
            prix_nuit_centimes=prix_nuit_centimes,
            type_chambre_id=type_chambre_id,
        )
        if arrive:
            appliquer_arrivee(session, sejour, True)
        statut = session.exec(select(Reservation.statut).where(Reservation.id == reservation_id)).first()
        session.commit()
        sejour_id = sejour.id
    if statut is None or not _statut_inactif(statut):
        signaler_modification_disponibilites(date_debut, date_fin)
    return sejour_id


def _ajouter_sejour_en_session(
    session: Session, reservation_id: int, user_id: int | None, *, nom_client: str | None, **champs: Any
) -> Sejour:
    sejour = enregistrer_sejour(session, reservation_id=reservation_id, nom_client=_vide(nom_client), **champs)
    synchroniser_taxes_sejour_en_session(session, sejour, nouveau=True)
    _journaliser(session, reservation_id, user_id, f"Séjour ajouté : {_decrire(session, sejour)}")
    _adapter_consommations_au_sejour(session, reservation_id)
    return sejour


def modifier_sejour(
    sejour_id: int,
    chambre_id: int,
    date_debut: date,
    date_fin: date,
    adultes: int,
    enfants: int,
    prix_nuit_centimes: int,
    nom_client: str | None,
    user_id: int | None = None,
    *,
    type_chambre_id: Any = INCHANGE,
    montant_total_centimes: Any = INCHANGE,
) -> None:
    with get_session() as session:
        existant = session.get(Sejour, sejour_id)
        if existant is None:
            return
        if existant.facture_id is not None:
            raise SejourInvalide("Ce séjour est déjà facturé. Annulez la facture par un avoir avant de le modifier.")
        reservation_id = existant.reservation_id
        ancien_debut = existant.date_debut
        ancienne_fin = existant.date_fin
        ancienne_chambre_id = existant.chambre_id
        anciens_adultes = existant.adultes
        anciens_enfants = existant.enfants
        statut = session.exec(select(Reservation.statut).where(Reservation.id == reservation_id)).first()
        sejour = enregistrer_sejour(
            session,
            reservation_id=reservation_id,
            chambre_id=chambre_id,
            date_debut=date_debut,
            date_fin=date_fin,
            nom_client=_vide(nom_client),
            adultes=adultes,
            enfants=enfants,
            prix_nuit_centimes=prix_nuit_centimes,
            montant_total_centimes=montant_total_centimes,
            type_chambre_id=type_chambre_id,
            sejour_id=sejour_id,
        )
        if (ancien_debut, ancienne_fin, anciens_adultes, anciens_enfants) != (
            date_debut,
            date_fin,
            adultes,
            enfants,
        ):
            synchroniser_taxes_sejour_en_session(session, sejour, nouveau=False)
        _adapter_consommations_au_sejour(session, reservation_id, {ancienne_chambre_id: chambre_id})
        _journaliser(session, reservation_id, user_id, f"Séjour modifié : {_decrire(session, sejour)}")
        session.commit()
    if (statut is None or not _statut_inactif(statut)) and (
        ancien_debut != date_debut or ancienne_fin != date_fin or ancienne_chambre_id != chambre_id
    ):
        signaler_modification_disponibilites(ancien_debut, ancienne_fin)
        signaler_modification_disponibilites(date_debut, date_fin)


def supprimer_sejour(sejour_id: int, user_id: int | None = None) -> None:
    with get_session() as session:
        sejour = session.get(Sejour, sejour_id)
        if sejour is None:
            return
        if sejour.facture_id is not None or any(taxe.facture_id is not None for taxe in sejour.taxes_sejour):
            raise SejourInvalide(
                "Ce séjour (ou sa taxe de séjour) est déjà facturé. Annulez la facture par un avoir avant."
            )
        debut = sejour.date_debut
        fin = sejour.date_fin
        statut = session.exec(select(Reservation.statut).where(Reservation.id == sejour.reservation_id)).first()
        _journaliser(session, sejour.reservation_id, user_id, f"Séjour supprimé : {_decrire(session, sejour)}")
        session.delete(sejour)
        _adapter_consommations_au_sejour(session, sejour.reservation_id)
        session.commit()
    if statut is None or not _statut_inactif(statut):
        signaler_modification_disponibilites(debut, fin)


def dupliquer_sejour(sejour_id: int, user_id: int | None = None) -> int:
    with get_session() as session:
        source = session.exec(
            select(Sejour).options(selectinload(Sejour.etiquettes)).where(Sejour.id == sejour_id)
        ).first()
        if source is None:
            raise SejourInvalide("Séjour introuvable")
        etiquettes_ids = [etiquette.id for etiquette in source.etiquettes if etiquette.id is not None]
        copie = enregistrer_sejour(
            session,
            reservation_id=source.reservation_id,
            chambre_id=source.chambre_id,
            date_debut=source.date_debut,
            date_fin=source.date_fin,
            nom_client=_vide(source.nom_client),
            adultes=source.adultes,
            enfants=source.enfants,
            prix_nuit_centimes=source.prix_nuit_centimes,
            montant_total_centimes=source.montant_total_centimes,
            type_chambre_id=source.type_chambre_id,
        )
        synchroniser_taxes_sejour_en_session(session, copie, nouveau=True)
        if etiquettes_ids:
            appliquer_etiquettes_sejour_en_session(session, copie, etiquettes_ids)
        _journaliser(session, source.reservation_id, user_id, f"Séjour dupliqué : {_decrire(session, copie)}")
        _adapter_consommations_au_sejour(session, source.reservation_id)
        statut = session.exec(select(Reservation.statut).where(Reservation.id == source.reservation_id)).first()
        debut, fin = copie.date_debut, copie.date_fin
        session.commit()
        assert copie.id is not None
        copie_id = copie.id
    if statut is None or not _statut_inactif(statut):
        signaler_modification_disponibilites(debut, fin)
    return copie_id


@dataclass(frozen=True)
class ResultatSeparationSejour:
    reservation_id: int
    reservation_uuid: str
    sejour_id: int
    consommations_transferees: int = 0


def separer_sejour(
    sejour_id: int,
    user_id: int | None = None,
    *,
    copier_client: bool = True,
    copier_statut: bool = True,
    copier_occupant: bool = True,
    copier_partenaire: bool = True,
    copier_notes: bool = True,
    copier_facturation: bool = True,
    transferer_consommations: bool = False,
) -> ResultatSeparationSejour:
    with get_session() as session:
        sejour = session.exec(
            select(Sejour).options(selectinload(Sejour.taxes_sejour)).where(Sejour.id == sejour_id)
        ).first()
        if sejour is None:
            raise SejourInvalide("Séjour introuvable")
        source_reservation = session.exec(
            select(Reservation).where(Reservation.id == sejour.reservation_id).with_for_update()
        ).first()
        if source_reservation is None:
            raise SejourInvalide("Réservation introuvable")
        if sejour.facture_id is not None or any(taxe.facture_id is not None for taxe in sejour.taxes_sejour):
            raise SejourInvalide(
                "Ce séjour (ou sa taxe de séjour) est déjà facturé. "
                "Annulez la facture par un avoir avant de le séparer."
            )
        sejours_source = list(
            session.exec(
                select(Sejour)
                .where(Sejour.reservation_id == source_reservation.id)
                .order_by(Sejour.date_debut, Sejour.id)
            ).all()
        )
        if len(sejours_source) <= 1:
            raise SejourInvalide("Impossible de séparer l'unique séjour de la réservation")

        source_reservation_id = source_reservation.id
        assert source_reservation_id is not None
        chambres_source = {item.chambre_id for item in sejours_source}
        premiere_chambre_source = sejours_source[0].chambre_id
        statut_source = StatutReservation(str(source_reservation.statut))
        nouveau_statut = statut_source if copier_statut else StatutReservation.confirmee
        nouveau_inactif = nouveau_statut in STATUTS_INACTIFS

        nouvelle = Reservation(
            client_id=source_reservation.client_id if copier_client else None,
            rcode=None,
            statut=nouveau_statut,
            annulee_le=source_reservation.annulee_le if nouveau_inactif else None,
            motif_annulation=source_reservation.motif_annulation if nouveau_inactif else None,
            partenaire=source_reservation.partenaire if copier_partenaire else None,
            numero_reservation_partenaire=(
                source_reservation.numero_reservation_partenaire if copier_partenaire else None
            ),
            nom_occupant=source_reservation.nom_occupant if copier_occupant else None,
            telephone_occupant=source_reservation.telephone_occupant if copier_occupant else None,
            email_occupant=source_reservation.email_occupant if copier_occupant else None,
            heure_check_in=source_reservation.heure_check_in if copier_occupant else None,
            heure_check_out=source_reservation.heure_check_out if copier_occupant else None,
            notes=source_reservation.notes if copier_notes else None,
            notes_internes=source_reservation.notes_internes if copier_notes else None,
            notes_informatiques=source_reservation.notes_informatiques if copier_notes else None,
            facturation=source_reservation.facturation if copier_facturation else None,
            notes_facturation=source_reservation.notes_facturation if copier_facturation else None,
        )
        session.add(nouvelle)
        session.flush()
        assert nouvelle.id is not None

        description_sejour = _decrire(session, sejour)
        sejour.reservation_id = nouvelle.id
        session.add(sejour)

        consommations_transferees = 0
        if transferer_consommations:
            consommations = session.exec(
                select(Consommation)
                .where(Consommation.reservation_id == source_reservation_id, Consommation.facture_id.is_(None))
                .with_for_update()
            ).all()
            for conso in consommations:
                chambre_effective = (
                    conso.chambre_id if conso.chambre_id in chambres_source else premiere_chambre_source
                )
                if chambre_effective != sejour.chambre_id:
                    continue
                conso.reservation_id = nouvelle.id
                conso.chambre_id = sejour.chambre_id
                session.add(conso)
                consommations_transferees += 1

        _adapter_consommations_au_sejour(session, source_reservation_id)
        if consommations_transferees:
            _adapter_consommations_au_sejour(session, nouvelle.id)

        suffixe_conso = (
            f" ({consommations_transferees} consommation{'s' if consommations_transferees > 1 else ''} "
            f"transférée{'s' if consommations_transferees > 1 else ''})"
            if consommations_transferees
            else ""
        )
        _journaliser(
            session,
            source_reservation_id,
            user_id,
            f"Séjour séparé vers la réservation n° {nouvelle.id} : {description_sejour}{suffixe_conso}",
        )
        _journaliser(
            session,
            nouvelle.id,
            user_id,
            f"Séjour séparé depuis la réservation n° {source_reservation_id} : {description_sejour}{suffixe_conso}",
        )

        debut, fin = sejour.date_debut, sejour.date_fin
        changement_inactivite = _statut_inactif(statut_source) != _statut_inactif(nouveau_statut)
        nouvelle_id = nouvelle.id
        nouvelle_uuid = nouvelle.uuid
        assert sejour.id is not None
        sejour_deplace_id = sejour.id
        session.commit()

    if changement_inactivite:
        signaler_modification_disponibilites(debut, fin)
    return ResultatSeparationSejour(
        reservation_id=nouvelle_id,
        reservation_uuid=nouvelle_uuid,
        sejour_id=sejour_deplace_id,
        consommations_transferees=consommations_transferees,
    )


def verifier_delogements(deplacements: Mapping[int, int]) -> None:
    if not deplacements:
        return
    with get_session() as session:
        verifier_delogements_en_session(session, deplacements)


def deloger_sejours(deplacements: Mapping[int, int], user_id: int | None = None) -> int:
    if not deplacements:
        return 0
    with get_session() as session:
        changements = appliquer_delogements(session, deplacements)
        if not changements:
            return 0
        transferts: dict[int, dict[int, int]] = {}
        for changement in changements:
            chambres = transferts.setdefault(changement.reservation_id, {})
            chambres.setdefault(changement.ancienne_chambre_id, deplacements[changement.sejour_id])
            _journaliser(
                session,
                changement.reservation_id,
                user_id,
                (
                    f"Délogement : chambre {changement.ancienne_chambre_nom}"
                    f" → chambre {changement.nouvelle_chambre_nom}"
                    f" du {changement.date_debut:%d/%m/%Y} au {changement.date_fin:%d/%m/%Y}"
                ),
            )
        for reservation_id, chambres in transferts.items():
            _adapter_consommations_au_sejour(session, reservation_id, chambres)
        session.commit()
    for changement in changements:
        if changement.est_actif and changement.ancienne_type_chambre_id != changement.nouvelle_type_chambre_id:
            signaler_modification_disponibilites(changement.date_debut, changement.date_fin)
    return len(changements)


def _adapter_consommations_au_sejour(
    session: Session, reservation_id: int, deplacements: Mapping[int, int] | None = None
) -> None:
    session.flush()
    lignes = session.exec(select(Consommation).where(Consommation.reservation_id == reservation_id)).all()
    if not lignes:
        return
    sejours = session.exec(
        select(Sejour).where(Sejour.reservation_id == reservation_id).order_by(Sejour.date_debut, Sejour.id)
    )
    disponibles = jours_par_chambre(sejours)
    premiere = next(iter(disponibles), None)
    for ligne in lignes:
        if ligne.facture_id is not None:
            continue
        sans_chambre = ligne.chambre_id is None
        if ligne.chambre_id not in disponibles:
            ligne.chambre_id = (deplacements or {}).get(ligne.chambre_id, premiere)
        if ligne.quantite_par_jour is not None:
            jours = disponibles.get(ligne.chambre_id, set())
            if not sans_chambre:
                jours = jours.intersection(selection.date for selection in ligne.dates)
            definir_dates(ligne, jours)


def modifier_dates_consommation(
    reservation_id: int, consommation_id: int, chambre_id: int, user_id: int | None, *, jour: date, coche: bool = True
) -> bool:
    with get_session() as session:
        ligne = session.exec(
            select(Consommation).where(Consommation.id == consommation_id).with_for_update()
        ).first()
        if ligne is None or ligne.reservation_id != reservation_id or ligne.quantite_par_jour is None:
            raise ProduitInvalide("Cette consommation récurrente est introuvable")
        if ligne.facture_id is not None:
            raise ProduitInvalide(
                "Cette consommation est déjà facturée. Annulez la facture par un avoir avant de la modifier."
            )
        if ligne.chambre_id != chambre_id:
            raise ProduitInvalide("La chambre de cette consommation a changé.")
        sejours = ligne.reservation.sejours
        if jour not in jours_par_chambre(sejours).get(chambre_id, set()):
            raise ProduitInvalide("Cette date ne fait plus partie du séjour de la chambre.")
        jours = {selection.date for selection in ligne.dates}
        if (jour in jours) == coche:
            return False
        if coche:
            jours.add(jour)
        else:
            jours.remove(jour)
        definir_dates(ligne, jours)
        nom = chambres_du_sejour(sejours)[chambre_id]
        valeur = ligne.quantite_par_jour if coche else "retiré"
        description = f"{ligne.libelle} · Chambre {nom} · {jour:%d/%m} : {valeur}"
        _journaliser(session, reservation_id, user_id, description)
        session.commit()
        return True


def modifier_chambre_consommation(
    reservation_id: int,
    consommation_id: int,
    chambre_id: int,
    user_id: int | None = None,
) -> None:
    with get_session() as session:
        ligne = session.exec(
            select(Consommation).where(Consommation.id == consommation_id).with_for_update()
        ).first()
        if ligne is None or ligne.reservation_id != reservation_id:
            raise ProduitInvalide("Cette consommation est introuvable")
        if ligne.facture_id is not None:
            raise ProduitInvalide(
                "Cette consommation est déjà facturée. Annulez la facture par un avoir avant de la modifier."
            )
        reservation = ligne.reservation
        chambres = chambres_du_sejour(reservation.sejours)
        if chambre_id not in chambres:
            raise ProduitInvalide("Cette chambre ne fait plus partie de la réservation.")
        if ligne.chambre_id == chambre_id:
            return
        if ligne.quantite_par_jour is not None:
            disponibles = jours_par_chambre(reservation.sejours)[chambre_id]
            definir_dates(ligne, disponibles.intersection(selection.date for selection in ligne.dates))
        ligne.chambre_id = chambre_id
        _journaliser(session, reservation_id, user_id, f"{ligne.libelle} · Chambre {chambres[chambre_id]}")
        session.commit()


def ajouter_consommation(
    reservation_id: int, libelle: str, quantite: int, prix_unitaire_centimes: int, user_id: int | None = None
) -> int:
    with get_session() as session:
        consommation = Consommation(
            reservation_id=reservation_id,
            libelle=libelle.strip(),
            quantite=quantite,
            prix_unitaire_centimes=prix_unitaire_centimes,
            taux_tva_pour_mille=TAUX_TVA_DEFAUT,
        )
        session.add(consommation)
        montant = format_euros(quantite * prix_unitaire_centimes)
        _journaliser(
            session, reservation_id, user_id, f"Consommation ajoutée : {quantite} × {consommation.libelle} ({montant})"
        )
        session.commit()
        return consommation.id


def _exiger_categorie_produit(categorie: CategorieProduit | str | None) -> CategorieProduit | None:
    if categorie is None or categorie == "":
        return None
    if isinstance(categorie, CategorieProduit):
        return categorie
    try:
        return CategorieProduit(str(categorie).strip())
    except ValueError as erreur:
        raise ProduitInvalide("Catégorie de produit invalide") from erreur


def _verifier_categorie_comptable(session: Session, categorie_id: int | None, taux: int) -> int | None:
    if categorie_id is None:
        return None
    categorie = session.get(CategorieComptable, categorie_id)
    if categorie is None:
        raise ProduitInvalide("Cette catégorie comptable est introuvable")
    if categorie.taux_tva_pour_mille != taux:
        raise ProduitInvalide(
            f"Le taux de TVA doit être celui de la catégorie « {categorie.nom} » "
            f"({libelle_taux(categorie.taux_tva_pour_mille)})"
        )
    return categorie_id


def creer_produit(
    nom: str,
    prix_unitaire_centimes: int,
    *,
    taux_tva_pour_mille: int = TAUX_TVA_DEFAUT,
    recurrent: bool = False,
    wubook_addon_id: int | str | None = None,
    wubook_quantite_par_jour: bool = False,
    categorie: CategorieProduit | str | None = None,
    categorie_comptable_id: int | None = None,
) -> int:
    propre = _exiger_nom_produit(nom)
    prix = _exiger_centimes(prix_unitaire_centimes)
    taux = _exiger_taux_tva(taux_tva_pour_mille)
    addon_id = _exiger_id_supplement_wubook(wubook_addon_id)
    cat = _exiger_categorie_produit(categorie)
    with get_session() as session:
        if _produit_nom_pris(session, propre):
            raise ProduitInvalide("Ce produit existe déjà")
        cat_comptable = _verifier_categorie_comptable(session, categorie_comptable_id, taux)
        produit = Produit(
            nom=propre,
            prix_unitaire_centimes=prix,
            taux_tva_pour_mille=taux,
            actif=True,
            recurrent=bool(recurrent),
            wubook_addon_id=addon_id,
            wubook_quantite_par_jour=wubook_quantite_par_jour,
            categorie=cat,
            categorie_comptable_id=cat_comptable,
        )
        session.add(produit)
        _commit_produit(session)
        return produit.id


def modifier_produit(
    produit_id: int,
    nom: str,
    prix_unitaire_centimes: int,
    *,
    taux_tva_pour_mille: int = TAUX_TVA_DEFAUT,
    recurrent: bool | None = None,
    wubook_addon_id: Any = INCHANGE,
    wubook_quantite_par_jour: bool | None = None,
    categorie: Any = INCHANGE,
    categorie_comptable_id: Any = INCHANGE,
) -> bool:
    propre = _exiger_nom_produit(nom)
    prix = _exiger_centimes(prix_unitaire_centimes)
    taux = _exiger_taux_tva(taux_tva_pour_mille)
    with get_session() as session:
        produit = session.get(Produit, produit_id)
        if produit is None:
            raise ProduitInvalide("Ce produit est introuvable")
        # None laisse le drapeau tel quel : un ancien appel qui ne connaît pas « récurrent » ne l'efface pas.
        voulu = bool(produit.recurrent) if recurrent is None else bool(recurrent)
        addon_id = (
            produit.wubook_addon_id if wubook_addon_id is INCHANGE else _exiger_id_supplement_wubook(wubook_addon_id)
        )
        par_jour = produit.wubook_quantite_par_jour if wubook_quantite_par_jour is None else wubook_quantite_par_jour
        cat = produit.categorie if categorie is INCHANGE else _exiger_categorie_produit(categorie)
        cat_comptable = _verifier_categorie_comptable(
            session,
            produit.categorie_comptable_id if categorie_comptable_id is INCHANGE else categorie_comptable_id,
            taux,
        )
        if (
            produit.nom == propre
            and produit.prix_unitaire_centimes == prix
            and produit.taux_tva_pour_mille == taux
            and bool(produit.recurrent) == voulu
            and produit.wubook_addon_id == addon_id
            and produit.wubook_quantite_par_jour == par_jour
            and produit.categorie == cat
            and produit.categorie_comptable_id == cat_comptable
        ):
            return False
        if produit.nom != propre and _produit_nom_pris(session, propre, sauf=produit_id):
            raise ProduitInvalide("Ce produit existe déjà")
        produit.nom = propre
        produit.prix_unitaire_centimes = prix
        produit.taux_tva_pour_mille = taux
        produit.recurrent = voulu
        produit.wubook_addon_id = addon_id
        produit.wubook_quantite_par_jour = par_jour
        produit.categorie = cat
        produit.categorie_comptable_id = cat_comptable
        session.add(produit)
        _commit_produit(session)
        return True


def definir_produit_actif(produit_id: int, actif: bool) -> bool:
    with get_session() as session:
        produit = session.get(Produit, produit_id)
        if produit is None:
            raise ProduitInvalide("Ce produit est introuvable")
        if bool(produit.actif) == bool(actif):
            return False
        produit.actif = bool(actif)
        session.add(produit)
        session.commit()
        return True


def ajouter_consommation_produit(
    reservation_id: int,
    produit_id: int,
    quantite: int = 1,
    prix_unitaire_centimes: int | None = None,
    user_id: int | None = None,
) -> int:
    quantite = _exiger_quantite(quantite)
    prix = _exiger_centimes(prix_unitaire_centimes) if prix_unitaire_centimes is not None else None
    with get_session() as session:
        reservation = session.exec(
            select(Reservation).where(Reservation.id == reservation_id).with_for_update()
        ).first()
        if reservation is None:
            raise ProduitInvalide("Cette réservation est introuvable")
        produit = session.get(Produit, produit_id)
        if produit is None:
            raise ProduitInvalide("Ce produit est introuvable")
        if prix is None:
            prix = _exiger_centimes(produit.prix_unitaire_centimes)
        if not produit.actif:
            raise ProduitInvalide("Ce produit n'est plus en vente")
        consommation = Consommation(
            reservation_id=reservation_id,
            chambre_id=next(iter(chambres_du_sejour(reservation.sejours)), None),
            libelle=produit.nom,
            quantite=quantite,
            quantite_par_jour=quantite if produit.recurrent else None,
            prix_unitaire_centimes=prix,
            taux_tva_pour_mille=produit.taux_tva_pour_mille,
        )
        session.add(consommation)
        try:
            if produit.recurrent:
                definir_dates(consommation, jours_par_chambre(reservation.sejours).get(consommation.chambre_id, set()))
            montant = format_euros(consommation.quantite * prix)
            _journaliser(
                session,
                reservation_id,
                user_id,
                f"Consommation ajoutée : {consommation.quantite} × {consommation.libelle} ({montant})",
            )
            session.commit()
        except IntegrityError as erreur:
            session.rollback()
            if est_violation_cle_etrangere(erreur):
                raise ProduitInvalide("Cette réservation est introuvable") from erreur
            raise
        return consommation.id


def modifier_consommation(
    consommation_id: int,
    quantite: int,
    prix_unitaire_centimes: int | None,
    jour: date | None,
    user_id: int | None = None,
    *,
    quantite_par_jour: int | None = None,
) -> bool:
    """Met à jour la ligne vendue et le suivi de ses quantités par jour."""
    if quantite_par_jour is not None:
        quantite_par_jour = _exiger_quantite(quantite_par_jour)
    prix = _exiger_centimes(prix_unitaire_centimes) if prix_unitaire_centimes is not None else None
    jour = _exiger_jour(jour) if jour is not None else None
    with get_session() as session:
        consommation = session.exec(
            select(Consommation).where(Consommation.id == consommation_id).with_for_update()
        ).first()
        if consommation is None:
            raise ProduitInvalide("Cette consommation est introuvable")
        if consommation.facture_id is not None:
            raise ProduitInvalide(
                "Cette consommation est déjà facturée. Annulez la facture par un avoir avant de la modifier."
            )
        tz = fuseau_hotel(session)
        ancien_jour = _en_local(consommation.date, tz).date()
        if jour is None:
            jour = ancien_jour
        if prix is None:
            prix = _exiger_centimes(consommation.prix_unitaire_centimes)
        if quantite_par_jour is not None or consommation.quantite_par_jour is not None:
            quantite = consommation.quantite
        else:
            quantite = _exiger_quantite(quantite)
        modifier_quantite_par_jour = (
            quantite_par_jour is not None and consommation.quantite_par_jour != quantite_par_jour
        )
        if (
            not modifier_quantite_par_jour
            and consommation.quantite == quantite
            and consommation.prix_unitaire_centimes == prix
            and ancien_jour == jour
        ):
            return False
        consommation.quantite = quantite
        if modifier_quantite_par_jour:
            if consommation.quantite_par_jour is None:
                raise ProduitInvalide("Ce produit n'est pas récurrent")
            consommation.quantite_par_jour = quantite_par_jour
            consommation.quantite = quantite_par_jour * len(consommation.dates)
        consommation.prix_unitaire_centimes = prix
        if jour != ancien_jour:
            consommation.date = _poser_jour(consommation.date, jour, tz)
        session.add(consommation)
        montant = format_euros(consommation.quantite * prix)
        _journaliser(
            session,
            consommation.reservation_id,
            user_id,
            f"Consommation modifiée : {consommation.quantite} × {consommation.libelle} ({montant}) le {jour:%d/%m/%Y}",
        )
        session.commit()
        return True


def supprimer_consommation(
    reservation_id: int, consommation_id: int, date_consommation: datetime, user_id: int | None = None
) -> None:
    with get_session() as session:
        consommation = session.exec(
            select(Consommation).where(Consommation.id == consommation_id).with_for_update()
        ).first()
        if (
            consommation is None
            or consommation.reservation_id != reservation_id
            or not _memes_instants(consommation.date, date_consommation)
        ):
            raise ProduitInvalide("Cette consommation a changé. Vérifiez la ligne avant de réessayer.")
        if consommation.facture_id is not None:
            raise ProduitInvalide(
                "Cette consommation est déjà facturée. Annulez la facture par un avoir avant de la supprimer."
            )
        montant = format_euros(consommation.quantite * consommation.prix_unitaire_centimes)
        _journaliser(
            session,
            reservation_id,
            user_id,
            f"Consommation supprimée : {consommation.quantite} × {consommation.libelle} ({montant})",
        )
        session.delete(consommation)
        session.commit()


def ajouter_reglement(reservation_id: int, mode: str, montant_centimes: int, user_id: int | None = None) -> int:
    montant = _exiger_montant_reglement(montant_centimes)
    with get_session() as session:
        libelle = _libelle_reglement(session, mode)
        reglement = Reglement(reservation_id=reservation_id, mode=mode, montant_centimes=montant)
        session.add(reglement)
        _journaliser(
            session,
            reservation_id,
            user_id,
            f"Règlement {libelle} : {format_euros(montant)}",
        )
        session.commit()
        return reglement.id


def _verifier_reglement_non_en_ligne(session: Session, reglement_id: int) -> None:
    if (
        session.exec(select(LienPaiement.id).where(LienPaiement.reglement_id == reglement_id).limit(1)).first()
        is not None
    ):
        raise ReglementInvalide(
            "Ce règlement est issu d’un paiement en ligne. Passez par une demande de remboursement pour le corriger."
        )
    if (
        session.exec(
            select(DemandeRemboursement.id).where(DemandeRemboursement.reglement_id == reglement_id).limit(1)
        ).first()
        is not None
    ):
        raise ReglementInvalide(
            "Ce règlement correspond à un remboursement en ligne et ne peut pas être modifié ou supprimé manuellement."
        )


def modifier_reglement(
    reglement_id: int,
    mode: str,
    montant_centimes: int,
    jour: date,
    user_id: int | None = None,
) -> bool:
    """Met à jour un règlement existant (date, mode, montant) et journalise le changement."""
    montant = _exiger_montant_reglement(montant_centimes)
    jour = _exiger_jour_reglement(jour)
    with get_session() as session:
        reglement = session.get(Reglement, reglement_id)
        if reglement is None:
            raise ReglementInvalide("Ce règlement est introuvable")
        if reglement.facture_id is not None:
            raise ReglementInvalide(
                "Ce règlement est déjà facturé. Annulez la facture par un avoir avant de le modifier."
            )
        assert reglement.id is not None
        _verifier_reglement_non_en_ligne(session, reglement.id)
        meme_mode = reglement.mode == mode
        tz = fuseau_hotel(session)
        if meme_mode and reglement.montant_centimes == montant and _en_local(reglement.date, tz).date() == jour:
            return False
        libelle = _libelle_reglement(session, mode, conserver=meme_mode)
        reglement.mode = mode
        reglement.montant_centimes = montant
        reglement.date = _poser_jour(reglement.date, jour, tz)
        session.add(reglement)
        _journaliser(
            session,
            reglement.reservation_id,
            user_id,
            f"Règlement modifié : {libelle} ({format_euros(montant)}) le {jour:%d/%m/%Y}",
        )
        session.commit()
        return True


def supprimer_reglement(
    reservation_id: int, reglement_id: int, date_reglement: datetime, user_id: int | None = None
) -> None:
    with get_session() as session:
        reglement = session.exec(
            select(Reglement).where(Reglement.id == reglement_id).with_for_update()
        ).first()
        if (
            reglement is None
            or reglement.reservation_id != reservation_id
            or not _memes_instants(reglement.date, date_reglement)
        ):
            raise ReglementInvalide("Ce règlement a changé. Vérifiez la ligne avant de réessayer.")
        if reglement.facture_id is not None:
            raise ReglementInvalide(
                "Ce règlement est déjà facturé. Annulez la facture par un avoir avant de le supprimer."
            )
        assert reglement.id is not None
        _verifier_reglement_non_en_ligne(session, reglement.id)
        libelle = _libelle_reglement(session, reglement.mode, conserver=True)
        jour = _en_local(reglement.date, fuseau_hotel(session)).date()
        _journaliser(
            session,
            reservation_id,
            user_id,
            f"Règlement supprimé : {libelle} ({format_euros(reglement.montant_centimes)}) le {jour:%d/%m/%Y}",
        )
        session.delete(reglement)
        session.commit()


def _confirmer_annulation_wubook_en_session(session: Session, reservation: Reservation) -> None:
    if reservation.rcode is None:
        return
    from ma_receptionniste.reservations_internet import confirmer_annulation_wubook_en_session

    confirmer_annulation_wubook_en_session(session, reservation)


def _passer_statut_inactif(
    reservation_id: int,
    user_id: int | None,
    *,
    cible: StatutReservation,
    libelle_journal: str,
    motif: str | None = None,
) -> None:
    with get_session() as session:
        reservation = session.get(Reservation, reservation_id)
        if reservation is None or reservation.statut == cible:
            return
        etait_actif = not _statut_inactif(reservation.statut)
        motif_propre = _vide(motif)
        plages = (
            list(
                session.exec(select(Sejour.date_debut, Sejour.date_fin).where(Sejour.reservation_id == reservation_id))
            )
            if etait_actif
            else []
        )
        reservation.statut = cible
        reservation.annulee_le = datetime.now(UTC)
        reservation.motif_annulation = motif_propre
        session.add(reservation)
        _confirmer_annulation_wubook_en_session(session, reservation)
        description = f"{libelle_journal} ({motif_propre})" if motif_propre else libelle_journal
        _journaliser(session, reservation_id, user_id, description)
        session.commit()
    for debut, fin in plages:
        signaler_modification_disponibilites(debut, fin)


def annuler_reservation(reservation_id: int, user_id: int | None = None, *, motif: str | None = None) -> None:
    _passer_statut_inactif(
        reservation_id,
        user_id,
        cible=StatutReservation.annulee,
        libelle_journal="Réservation annulée",
        motif=motif,
    )


def declarer_no_show(reservation_id: int, user_id: int | None = None, *, motif: str | None = None) -> None:
    _passer_statut_inactif(
        reservation_id,
        user_id,
        cible=StatutReservation.no_show,
        libelle_journal="No-show déclaré",
        motif=motif,
    )


def conflits_reprise(reservation_id: int) -> list[dict]:
    """Retourne les séjours dont la chambre est occupée ou bloquée sur leur période."""
    with get_session() as session:
        sejours = session.exec(
            select(Sejour, Chambre)
            .join(Chambre, Chambre.id == Sejour.chambre_id)
            .where(Sejour.reservation_id == reservation_id)
            .order_by(Sejour.date_debut, Sejour.id)
        ).all()
        conflits: list[dict] = []
        for sejour, chambre in sejours:
            if not chambre_libre(
                session,
                sejour.chambre_id,
                sejour.date_debut,
                sejour.date_fin,
                reservation_exclue_id=reservation_id,
            ):
                conflits.append(
                    {
                        "sejour_id": sejour.id,
                        "chambre_id": sejour.chambre_id,
                        "chambre_nom": chambre.nom,
                        "date_debut": sejour.date_debut,
                        "date_fin": sejour.date_fin,
                    }
                )
        return conflits


def reprendre_reservation(reservation_id: int, user_id: int | None) -> None:
    with get_session() as session:
        reservation = session.get(Reservation, reservation_id)
        if reservation is None or not _statut_inactif(reservation.statut):
            return
        plages = list(
            session.exec(select(Sejour.date_debut, Sejour.date_fin).where(Sejour.reservation_id == reservation_id))
        )
        reservation.statut = StatutReservation.confirmee
        reservation.annulee_le = None
        reservation.motif_annulation = None
        session.add(reservation)
        _journaliser(session, reservation_id, user_id, "Réservation reprise")
        session.commit()
    for debut, fin in plages:
        signaler_modification_disponibilites(debut, fin)


def ajouter_note(reservation_id: int, user_id: int | None, description: str) -> None:
    with get_session() as session:
        _journaliser(session, reservation_id, user_id, description.strip())
        session.commit()


def champs_modifies(avant: dict, apres: dict) -> list[str]:
    """Clés de CHAMPS_FICHE présentes dans apres dont la valeur normalisée diffère de avant."""
    return [
        cle
        for cle in CHAMPS_FICHE
        if cle in apres and _comparable_champ(cle, apres[cle]) != _comparable_champ(cle, avant.get(cle))
    ]


def enregistrer_fiche(
    reservation_id: int,
    user_id: int | None,
    valeurs: dict,
    client_id: int | None = None,
    *,
    nouveau_sejour: dict | None = None,
) -> list[str]:
    with get_session() as session:
        reservation = session.get(Reservation, reservation_id)
        if reservation is None:
            if nouveau_sejour is not None:
                raise FicheInvalide("Réservation introuvable")
            return []
        cible = reservation.client
        changement = client_id is not None and client_id != reservation.client_id
        if changement:
            cible = session.get(Client, client_id)
            if cible is None:
                raise FicheInvalide("Ce client est introuvable")
            changement = True
        # Les valeurs affichées sont celles du client choisi : les écrire sur l'ancien mélangerait deux personnes.
        if cible is not None and "nom" in valeurs:
            nom = _vide(valeurs["nom"])
            if nom is None:
                raise FicheInvalide("Le nom du client est obligatoire")
        ancien_statut = reservation.statut
        cibles = {Client: cible, Reservation: reservation}
        avant = {
            cle: getattr(cibles[modele], ATTRIBUTS_FICHE.get(cle, cle)) if cibles[modele] is not None else None
            for cle, (modele, _) in CHAMPS_FICHE.items()
        }
        modifies = champs_modifies(avant, valeurs)
        if cible is None and any(cle in CHAMPS_CLIENT for cle in modifies):
            raise FicheInvalide("Sélectionnez un client pour modifier ses coordonnées")
        if changement:
            reservation.client = cible
            session.add(reservation)
        for cle in modifies:
            modele, _ = CHAMPS_FICHE[cle]
            setattr(cibles[modele], ATTRIBUTS_FICHE.get(cle, cle), _valeur_fiche(cle, valeurs[cle]))
            session.add(cibles[modele])
        libelles = (["Client"] if changement else []) + [CHAMPS_FICHE[cle][1] for cle in modifies]
        if libelles:
            _journaliser(session, reservation_id, user_id, f"Fiche modifiée : {', '.join(libelles)}")
        plages_modifiees: list[tuple[date, date]] = []
        if nouveau_sejour is not None:
            sejour_cree = _ajouter_sejour_en_session(session, reservation_id, user_id, **nouveau_sejour)
            libelles.append("Séjour")
            if not _statut_inactif(reservation.statut):
                plages_modifiees.append((sejour_cree.date_debut, sejour_cree.date_fin))
        ancien_inactif = _statut_inactif(ancien_statut)
        nouveau_inactif = _statut_inactif(reservation.statut)
        if nouveau_inactif and not ancien_inactif:
            reservation.annulee_le = datetime.now(UTC)
            _confirmer_annulation_wubook_en_session(session, reservation)
        elif not nouveau_inactif and ancien_inactif:
            reservation.annulee_le = None
            reservation.motif_annulation = None
        if ancien_inactif != nouveau_inactif:
            plages_modifiees.extend(
                session.exec(select(Sejour.date_debut, Sejour.date_fin).where(Sejour.reservation_id == reservation_id))
            )
        if _statut_egal(ancien_statut, StatutReservation.confirmee) and _statut_egal(
            reservation.statut, StatutReservation.en_cours
        ):
            for sejour in session.exec(select(Sejour).where(Sejour.reservation_id == reservation_id)):
                appliquer_arrivee(session, sejour, True)
        if libelles:
            session.commit()
    for debut, fin in plages_modifiees:
        signaler_modification_disponibilites(debut, fin)
    return libelles


DELAI_CHECKOUT_J2_JOURS = 2
FENETRE_DEPARTS_PASSES_JOURS = 30
STATUTS_CHECKOUT_J2 = (StatutReservation.confirmee, StatutReservation.en_cours)


def est_eligible_checkout_j2_solde(
    statut: StatutReservation | str,
    fin_max: date,
    solde_centimes: int,
    aujourd_hui: date,
) -> bool:
    statut_enum = statut if isinstance(statut, StatutReservation) else StatutReservation(str(statut))
    limite_basse = aujourd_hui - timedelta(days=FENETRE_DEPARTS_PASSES_JOURS)
    limite_haute = aujourd_hui - timedelta(days=DELAI_CHECKOUT_J2_JOURS)
    return statut_enum in STATUTS_CHECKOUT_J2 and limite_basse <= fin_max <= limite_haute and solde_centimes == 0


def cloturer_sejours_j2_soldes(
    user_id: int | None = None,
    *,
    aujourd_hui: date | None = None,
    reservation_ids: Sequence[int] | None = None,
) -> list[int]:
    """Clôture en « Parti » les réservations terminées au plus tard à J-2 et exactement soldées."""
    clotures: list[int] = []
    with get_session() as session:
        ref = aujourd_hui or aujourd_hui_hotel(session)
        limite_basse = ref - timedelta(days=FENETRE_DEPARTS_PASSES_JOURS)
        limite_haute = ref - timedelta(days=DELAI_CHECKOUT_J2_JOURS)
        if reservation_ids is not None:
            ids_cibles = list(dict.fromkeys(reservation_ids))
            if not ids_cibles:
                return []
        else:
            ids_cibles = list(
                session.exec(
                    select(Sejour.reservation_id)
                    .join(Reservation, Reservation.id == Sejour.reservation_id)
                    .where(Reservation.statut.in_(STATUTS_CHECKOUT_J2))
                    .where(Sejour.date_fin >= limite_basse)
                    .where(Sejour.date_fin <= limite_haute)
                    .distinct()
                ).all()
            )
            if not ids_cibles:
                return []

        reservations = session.exec(
            select(Reservation)
            .where(Reservation.id.in_(ids_cibles))
            .where(Reservation.statut.in_(STATUTS_CHECKOUT_J2))
            .options(
                selectinload(Reservation.sejours).selectinload(Sejour.taxes_sejour),
                selectinload(Reservation.consommations),
                selectinload(Reservation.reglements),
            )
            .order_by(Reservation.id)
        ).all()

        for reservation in reservations:
            if not reservation.sejours or reservation.id is None:
                continue
            fin_max = max(sejour.date_fin for sejour in reservation.sejours)
            tot = totaux(reservation.sejours, reservation.consommations, reservation.reglements)
            if est_eligible_checkout_j2_solde(reservation.statut, fin_max, tot.solde, ref):
                reservation.statut = StatutReservation.parti
                session.add(reservation)
                _journaliser(session, reservation.id, user_id, "Check-out groupé (J-2 soldé) : Statut → Parti")
                clotures.append(reservation.id)

        if clotures:
            session.commit()
    return clotures


def delier_client(reservation_id: int, user_id: int | None) -> bool:
    with get_session() as session:
        reservation = session.get(Reservation, reservation_id)
        if reservation is None or reservation.client_id is None:
            return False
        reservation.client_id = None
        session.add(reservation)
        _journaliser(session, reservation_id, user_id, "Fiche modifiée : Client délié")
        session.commit()
        return True


def facturer(reservation_id: int, user_id: int | None) -> int:
    with get_session() as session:
        reservation = session.get(Reservation, reservation_id)
        if reservation is None:
            raise FacturationImpossible("Réservation introuvable")
    heritage = numero_sans_archive(reservation_id)
    if heritage is not None:
        return heritage.numero
    try:
        elements = elements_a_facturer(reservation_id)
        if not elements.a_elements_facturables:
            courante = obtenir_facture_courante(reservation_id)
            if courante is not None:
                return courante.numero
            raise FacturationImpossible("Aucun élément à facturer pour cette réservation.")
        apercu = preparer_apercu(reservation_id, elements.destinataire)
        return emettre_facture(apercu, uuid4(), user_id=user_id).numero
    except EmissionImpossible as erreur:
        courante = obtenir_facture_courante(reservation_id)
        if courante is not None:
            return courante.numero
        raise FacturationImpossible(str(erreur)) from erreur


def _journaliser(session: Session, reservation_id: int, user_id: int | None, description: str) -> None:
    session.add(
        Historique(reservation_id=reservation_id, user_id=user_id, description=description, date=datetime.now(UTC))
    )


def _decrire(session: Session, sejour: Sejour) -> str:
    chambre = session.get(Chambre, sejour.chambre_id)
    return f"chambre {chambre.nom} du {sejour.date_debut:%d/%m/%Y} au {sejour.date_fin:%d/%m/%Y}"


def normaliser_heure(valeur: object) -> str | None:
    if valeur is None:
        return None
    if isinstance(valeur, time):
        return f"{valeur.hour:02d}:{valeur.minute:02d}"
    if not isinstance(valeur, str):
        raise FicheInvalide("Format d’heure invalide (HH:MM)")
    texte = valeur.strip()
    if not texte:
        return None
    correspondance = _MOTIF_HEURE.match(texte)
    if correspondance is None:
        raise FicheInvalide("Format d’heure invalide (HH:MM)")
    heures = int(correspondance.group(1))
    minutes = int(correspondance.group(2) or correspondance.group(3) or "0")
    secondes = int(correspondance.group(4) or "0")
    if not (0 <= heures <= 23 and 0 <= minutes <= 59 and 0 <= secondes <= 59):
        raise FicheInvalide("Format d’heure invalide (HH:MM)")
    return f"{heures:02d}:{minutes:02d}"


def _comparable_champ(cle: str, valeur: object) -> object:
    if cle in CHAMPS_HEURE:
        try:
            return normaliser_heure(valeur)
        except FicheInvalide:
            return _vide(valeur) if isinstance(valeur, str) else valeur
    return _comparable(valeur)


def _comparable(valeur: object) -> object:
    if isinstance(valeur, StatutReservation):
        return valeur.value
    return valeur if isinstance(valeur, bool) else _vide(valeur)


def _statut_egal(valeur: object, attendu: StatutReservation) -> bool:
    return valeur == attendu or valeur == attendu.value


def _statut_inactif(valeur: object) -> bool:
    if isinstance(valeur, StatutReservation):
        return valeur in STATUTS_INACTIFS
    return str(valeur) in {statut.value for statut in STATUTS_INACTIFS}


def _valeur_fiche(cle: str, valeur: object) -> object:
    if cle in CHAMPS_HEURE:
        return normaliser_heure(valeur)
    normalise = _comparable(valeur)
    if cle == "statut":
        if normalise not in {statut.value for statut in StatutReservation}:
            raise FicheInvalide("Statut inconnu")
        return StatutReservation(str(normalise))
    return normalise


def _vide(valeur: str | None) -> str | None:
    if valeur is None:
        return None
    texte = valeur.strip()
    return texte or None


def _exiger_nom_produit(nom: str | None) -> str:
    propre = _vide(nom)
    if propre is None:
        raise ProduitInvalide("Le nom est obligatoire")
    return propre


def _exiger_id_supplement_wubook(valeur: int | str | None) -> int | None:
    if isinstance(valeur, str):
        texte = _vide(valeur)
        if texte is None:
            return None
        if texte.isascii() and texte.isdecimal():
            chiffres = texte.lstrip("0")
            if len(chiffres) <= 19:
                valeur = int(chiffres or "0")
    if valeur is None:
        return None
    if isinstance(valeur, bool) or not isinstance(valeur, int) or not 1 <= valeur <= 2**63 - 1:
        raise ProduitInvalide("L’identifiant du supplément Channel Manager doit être un entier positif")
    return valeur


def _exiger_centimes(prix: int) -> int:
    if isinstance(prix, bool) or not isinstance(prix, int):
        raise ProduitInvalide("Le prix doit être un entier de centimes")
    return prix


def _exiger_taux_tva(taux: int) -> int:
    if isinstance(taux, bool) or not isinstance(taux, int) or taux not in TAUX_TVA_POUR_MILLE:
        raise ProduitInvalide("Le taux de TVA n'est pas reconnu")
    return taux


def _exiger_quantite(quantite: int) -> int:
    if isinstance(quantite, bool) or not isinstance(quantite, int) or quantite <= 0:
        raise ProduitInvalide("La quantité doit être un entier supérieur à 0")
    return quantite


def _exiger_jour(jour: date) -> date:
    if type(jour) is not date:
        raise ProduitInvalide("La date n'est pas reconnue")
    return jour


def _libelle_reglement(session: Session, code: str, *, conserver: bool = False) -> str:
    if not isinstance(code, str) or not code:
        raise ReglementInvalide("Ce mode de règlement n'est pas reconnu")
    hotel_id = session.info.get("hotel_id") or exiger_hotel_id()
    mode = session.get(ModePaiement, (hotel_id, code))
    if mode is None:
        if conserver:
            return LIBELLES_MODES_PAR_DEFAUT.get(code, code)
        raise ReglementInvalide("Ce mode de règlement n'est pas reconnu")
    if not mode.actif and not conserver:
        raise ReglementInvalide("Ce mode de paiement est désactivé")
    return mode.libelle


def _exiger_montant_reglement(montant: int) -> int:
    if isinstance(montant, bool) or not isinstance(montant, int):
        raise ReglementInvalide("Le montant doit être un entier de centimes")
    if montant == 0:
        raise ReglementInvalide("Le montant ne peut pas être nul")
    return montant


def _exiger_jour_reglement(jour: date) -> date:
    if type(jour) is not date:
        raise ReglementInvalide("La date n'est pas reconnue")
    return jour


def _memes_instants(a: datetime, b: datetime) -> bool:
    return (a if a.tzinfo else a.replace(tzinfo=UTC)) == (b if b.tzinfo else b.replace(tzinfo=UTC))


def _en_local(moment: datetime, tz=None) -> datetime:
    """Normalise un horodatage UTC/aware vers le fuseau de l'hôtel."""
    cible = tz or fuseau_hotel()
    return (moment if moment.tzinfo else moment.replace(tzinfo=UTC)).astimezone(cible)


def _poser_jour(moment: datetime, jour: date, tz=None) -> datetime:
    """Change le jour affiché et conserve l'heure locale, y compris au changement d'heure."""
    cible = tz or fuseau_hotel()
    local = _en_local(moment, cible)
    voulu = datetime(jour.year, jour.month, jour.day, local.hour, local.minute, local.second, local.microsecond)
    candidat = voulu.replace(tzinfo=UTC)
    for _ in range(3):
        affiche = _en_local(candidat, cible).replace(tzinfo=None)
        decalage = voulu - affiche
        if decalage == timedelta(0):
            return candidat
        candidat += decalage
    return candidat


def _produit_nom_pris(session: Session, nom: str, sauf: int | None = None) -> bool:
    requete = select(Produit.id).where(Produit.nom == nom)
    if sauf is not None:
        requete = requete.where(Produit.id != sauf)
    return session.exec(requete).first() is not None


def _commit_produit(session: Session) -> None:
    try:
        session.commit()
    except IntegrityError as erreur:
        session.rollback()
        if est_violation_unicite(erreur):
            contrainte = nom_contrainte(erreur)
            if "wubook_addon_id" in contrainte or "wubook_addon_id" in str(erreur.orig):
                raise ProduitInvalide(
                    "Cet identifiant de supplément Channel Manager est déjà lié à un produit"
                ) from erreur
            raise ProduitInvalide("Ce produit existe déjà") from erreur
        if est_violation_cle_etrangere(erreur):
            raise ProduitInvalide("La catégorie comptable vient de changer. Rechargez la page.") from erreur
        raise


def _exiger_libelle(libelle: str | None) -> str:
    propre = _vide(libelle)
    if propre is None:
        raise CatalogueInvalide("Le libellé est obligatoire")
    return propre


def _exiger_raccourci(nom_raccourci: str | None) -> str | None:
    propre = _vide(nom_raccourci)
    if propre is not None and len(propre) > 4:
        raise CatalogueInvalide("Le nom raccourci tient sur 4 caractères")
    return propre


def _exiger_raccourci_obligatoire(nom_raccourci: str | None) -> str:
    propre = _exiger_raccourci(nom_raccourci)
    if propre is None:
        raise CatalogueInvalide("Le nom raccourci est obligatoire")
    return propre


def _exiger_prix(prix: float) -> float:
    if isinstance(prix, bool):
        raise CatalogueInvalide("Le prix ne peut pas être négatif")
    try:
        valeur = round(float(prix), 2)
    except (TypeError, ValueError) as erreur:
        raise CatalogueInvalide("Le prix ne peut pas être négatif") from erreur
    if not math.isfinite(valeur) or valeur < 0:
        raise CatalogueInvalide("Le prix ne peut pas être négatif")
    return valeur


def _exiger_prix_optionnel(prix: float | str | None) -> float | None:
    if prix is None or (isinstance(prix, str) and not prix.strip()):
        return None
    return _exiger_prix(prix)


def _verifier_borne_prix(mini: float, maxi: float | None) -> None:
    if maxi is not None and maxi > 0 and mini > maxi:
        raise CatalogueInvalide("Le prix minimum dépasse le prix maximum")


def _exiger_entier_optionnel(valeur: Any, minimum: int, message: str) -> int | None:
    if valeur is None or (isinstance(valeur, str) and not valeur.strip()):
        return None
    if isinstance(valeur, bool) or not isinstance(valeur, (int, float)):
        raise CatalogueInvalide(message)
    flottant = float(valeur)
    if not math.isfinite(flottant) or not flottant.is_integer() or int(flottant) < minimum:
        raise CatalogueInvalide(message)
    return int(flottant)


def _exiger_capacite(valeur: Any) -> int | None:
    return _exiger_entier_optionnel(valeur, 1, "La capacité doit être un entier d'au moins 1")


def _exiger_enfants(valeur: Any) -> int | None:
    return _exiger_entier_optionnel(valeur, 0, "Le nombre d'enfants doit être un entier positif ou nul")


def _verifier_enfants_capacite(enfants: int | None, capacite: int | None) -> None:
    if enfants is not None and capacite is not None and enfants >= capacite:
        raise CatalogueInvalide("Le nombre d'enfants doit être inférieur à la capacité")


def _exiger_baisse_disponibilite(valeur: Any) -> int | None:
    return _exiger_entier_optionnel(valeur, 0, "La baisse de disponibilité doit être un entier positif ou nul")


def _exiger_nature(valeur: Any) -> NatureHebergement | None:
    if valeur is None or (isinstance(valeur, str) and not valeur.strip()):
        return None
    if isinstance(valeur, NatureHebergement):
        return valeur
    if isinstance(valeur, str):
        try:
            return NatureHebergement(valeur.strip())
        except ValueError as erreur:
            raise CatalogueInvalide("Cette nature d'hébergement n'est pas reconnue") from erreur
    raise CatalogueInvalide("Cette nature d'hébergement n'est pas reconnue")


def _exiger_prix_present(prix: float | str | None) -> float:
    if prix is None or (isinstance(prix, str) and not prix.strip()):
        raise CatalogueInvalide("Le prix est obligatoire")
    return _exiger_prix(prix)


def _exiger_personnes(nombre_personnes: int) -> int:
    if nombre_personnes < 1:
        raise CatalogueInvalide("Le nombre de personnes doit être au moins 1")
    return nombre_personnes


def _exiger_lits(type_lits: str | None) -> str:
    propre = _vide(type_lits)
    if propre is None:
        raise CatalogueInvalide("Le type de lits est obligatoire")
    return propre


def _exiger_occupation(nombre_personnes: int, type_lits: str | None) -> tuple[int, str]:
    return _exiger_personnes(nombre_personnes), _exiger_lits(type_lits)


def _exiger_liens(session: Session, type_chambre_id: int | None, occupation_chambre_id: int | None) -> None:
    if type_chambre_id is not None and session.get(TypeChambre, type_chambre_id) is None:
        raise CatalogueInvalide("Ce type est introuvable")
    if occupation_chambre_id is not None and session.get(OccupationChambre, occupation_chambre_id) is None:
        raise CatalogueInvalide("Cette occupation est introuvable")


def _exiger_chambres_virtuelles(session: Session, identifiants: list[int]) -> list[ChambreVirtuelle]:
    ids = set(identifiants)
    if not ids:
        return []
    virtuelles = list(session.exec(select(ChambreVirtuelle).where(ChambreVirtuelle.id.in_(ids))))
    if len(virtuelles) != len(ids):
        raise CatalogueInvalide("Une chambre virtuelle est introuvable")
    return virtuelles


def _type_existe(session: Session, libelle: str) -> bool:
    return session.exec(select(TypeChambre.id).where(TypeChambre.libelle == libelle)).first() is not None


def _raccourci_existe(
    session: Session,
    nom_raccourci: str,
    *,
    sauf_type_id: int | None = None,
    sauf_virtuelle_id: int | None = None,
) -> bool:
    requete_type = select(TypeChambre.id).where(TypeChambre.nom_raccourci == nom_raccourci)
    if sauf_type_id is not None:
        requete_type = requete_type.where(TypeChambre.id != sauf_type_id)
    if session.exec(requete_type.limit(1)).first() is not None:
        return True
    requete_virtuelle = select(ChambreVirtuelle.id).where(ChambreVirtuelle.nom_raccourci == nom_raccourci)
    if sauf_virtuelle_id is not None:
        requete_virtuelle = requete_virtuelle.where(ChambreVirtuelle.id != sauf_virtuelle_id)
    return session.exec(requete_virtuelle.limit(1)).first() is not None


def _connu_wubook(session: Session, wubook_id: int | None) -> bool:
    if wubook_id is None:
        return False
    return (
        session.exec(select(ChambreTarif.id).where(ChambreTarif.wubook_id == wubook_id).limit(1)).first() is not None
    )


def _virtuelle_cite(session: Session, type_chambre_id: int, *, ignorer_a_supprimer: bool = False) -> bool:
    requete = select(ChambreVirtuelle.id).where(ChambreVirtuelle.type_chambre_id == type_chambre_id)
    if ignorer_a_supprimer:
        requete = requete.where(ChambreVirtuelle.a_supprimer.is_(False))
    return session.exec(requete.limit(1)).first() is not None


def _occupation_existe(session: Session, personnes: int, lits: str) -> bool:
    return (
        session.exec(
            select(OccupationChambre.id).where(
                OccupationChambre.nombre_personnes == personnes,
                OccupationChambre.type_lits == lits,
            )
        ).first()
        is not None
    )


def _chambre_cite(session: Session, colonne, valeur: int) -> bool:
    return session.exec(select(Chambre.id).where(colonne == valeur)).first() is not None


def _commit_type(session: Session) -> None:
    try:
        session.commit()
    except IntegrityError as erreur:
        if not est_violation_unicite(erreur):
            raise
        contrainte = nom_contrainte(erreur)
        if "nom_raccourci" in contrainte or "nom_raccourci" in str(erreur.orig):
            raise CatalogueInvalide("Ce nom raccourci existe déjà") from erreur
        raise CatalogueInvalide("Ce type existe déjà") from erreur


def _commit_unique(session: Session, message: str) -> None:
    try:
        session.commit()
    except IntegrityError as erreur:
        if est_violation_unicite(erreur):
            raise CatalogueInvalide(message) from erreur
        raise


def _commit_utilise(session: Session, message: str) -> None:
    try:
        session.commit()
    except IntegrityError as erreur:
        if est_violation_cle_etrangere(erreur):
            raise CatalogueInvalide(message) from erreur
        raise


def _commit_lien(session: Session, message: str) -> None:
    try:
        session.commit()
    except IntegrityError as erreur:
        if est_violation_cle_etrangere(erreur):
            raise CatalogueInvalide(message) from erreur
        raise


def _commit_liens(session: Session) -> None:
    try:
        session.commit()
    except IntegrityError as erreur:
        if est_violation_cle_etrangere(erreur):
            raise CatalogueInvalide("Ce type, cette occupation ou cette chambre virtuelle est introuvable") from erreur
        raise
