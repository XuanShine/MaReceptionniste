import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from difflib import SequenceMatcher
from typing import NamedTuple

from sqlalchemy.orm import selectinload
from sqlmodel import Session, select

from ma_receptionniste.consommation_recurrente import jours_du_sejour, quantites_par_chambre_et_jour
from ma_receptionniste.db import get_session
from ma_receptionniste.etiquettes import etiquettes_triees
from ma_receptionniste.evenements import couleurs_importance_en_session, evenements_visibles_en_session
from ma_receptionniste.facturation import (
    Totaux,
    aujourd_hui_hotel,
    montant_consommation,
    montant_sejour,
    nuits,
    taxe_du_sejour,
    totaux,
)
from ma_receptionniste.models import (
    STATUTS_INACTIFS,
    Chambre,
    ChambreChambreVirtuelle,
    ChambreVirtuelle,
    Client,
    Consommation,
    Devis,
    EtatChambre,
    Facture,
    Historique,
    OccupationChambre,
    Produit,
    Reservation,
    Sejour,
    SejourTaxeSejour,
    StatutReservation,
    TypeChambre,
    TypeDocument,
    TypeFacture,
)
from ma_receptionniste.modes_paiement import libelles_modes, modes_en_session
from ma_receptionniste.sejours import chambre_libre, periodes_se_chevauchent
from ma_receptionniste.taxes_sejour import taxes_sejour_triees

ETAT_LABEL = {
    EtatChambre.pret: "Prête",
    EtatChambre.non_pret: "Non prête",
}


class Affichage(NamedTuple):
    libelle: str
    couleur: str
    symbole: str


STATUT_SEJOUR = {
    StatutReservation.option_devis: Affichage("Option Devis", "warning", "📄"),
    StatutReservation.confirmee: Affichage("Confirmé", "positive", "📁"),
    StatutReservation.en_cours: Affichage("En cours", "primary", "▶️"),
    StatutReservation.parti: Affichage("Parti", "ardoise", "👋"),
    StatutReservation.annulee: Affichage("Annulée", "negative", ""),
    StatutReservation.no_show: Affichage("No-show", "secondary", ""),
}


def nom_planning(nom: str, statut: StatutReservation, *, arrive: bool = False) -> str:
    """Nom d'un séjour sur le planning. ▶️ suit l'arrivée du séjour, pas le statut de la réservation."""
    if statut == StatutReservation.parti or statut in STATUTS_INACTIFS:
        symbole = STATUT_SEJOUR[statut].symbole
    elif arrive:
        symbole = STATUT_SEJOUR[StatutReservation.en_cours].symbole
    elif statut == StatutReservation.en_cours:
        symbole = ""
    else:
        symbole = STATUT_SEJOUR[statut].symbole
    return f"{symbole} {nom}" if symbole else nom


@dataclass(frozen=True)
class ResumeJour:
    arrivees: int
    departs: int
    en_maison: int
    chambres_non_pretes: int


def resume_du_jour(sejours: list[dict], chambres: list[dict], jour: date) -> ResumeJour:
    return ResumeJour(
        arrivees=sum(sejour["date_debut"] == jour for sejour in sejours),
        departs=sum(sejour["date_fin"] == jour for sejour in sejours),
        en_maison=sum(sejour["date_debut"] <= jour < sejour["date_fin"] for sejour in sejours),
        chambres_non_pretes=sum(chambre["etat"] == EtatChambre.non_pret for chambre in chambres),
    )


def nuits_entre(debut_sejour: date, fin_sejour: date, debut_fenetre: date, fin_fenetre: date) -> list[date]:
    """Nuits du séjour visibles dans [debut_fenetre, fin_fenetre). Le matin du départ est exclu."""
    jour = max(debut_sejour, debut_fenetre)
    borne = min(fin_sejour, fin_fenetre)
    nuits: list[date] = []
    while jour < borne:
        nuits.append(jour)
        jour += timedelta(days=1)
    return nuits


def repartir_sous_lignes(sejours: list[dict]) -> list[list[dict]]:
    """Répartit les séjours d'une chambre en sous-lignes sans chevauchement (actifs en priorité)."""
    sous_lignes: list[list[dict]] = []
    ordonnes = sorted(sejours, key=lambda s: (bool(s.get("inactif")), s["date_debut"], s["date_fin"], s["id"]))
    for sejour in ordonnes:
        debut, fin = sejour["date_debut"], sejour["date_fin"]
        for sous_ligne in sous_lignes:
            if not any(s["date_debut"] < fin and debut < s["date_fin"] for s in sous_ligne):
                sous_ligne.append(sejour)
                break
        else:
            sous_lignes.append([sejour])
    for sous_ligne in sous_lignes:
        sous_ligne.sort(key=lambda s: (s["date_debut"], s["date_fin"], s["id"]))
    return sous_lignes or [[]]


def _etat(valeur: EtatChambre | str) -> str:
    return valeur.value if isinstance(valeur, EtatChambre) else str(valeur)


def _libelle_type(type_chambre: TypeChambre | None) -> str | None:
    if type_chambre is None or not type_chambre.libelle:
        return None
    return type_chambre.libelle.strip() or None


def _chambre_dict(chambre: Chambre) -> dict:
    etat = _etat(chambre.etat)
    type_chambre = chambre.type_de_chambre
    occupation = chambre.occupation
    return {
        "id": chambre.id,
        "nom": chambre.nom,
        "position": chambre.position,
        "etage": chambre.etage,
        "etat": etat,
        "etat_label": ETAT_LABEL.get(EtatChambre(etat), etat),
        "type_chambre": _libelle_type(type_chambre),
        "type_chambre_id": chambre.type_chambre_id,
        "type_description": (type_chambre.description or "").strip() if type_chambre else "",
        "type_prix_defaut": type_chambre.prix_defaut if type_chambre else None,
        "occupation_chambre_id": chambre.occupation_chambre_id,
        "occupation_personnes": occupation.nombre_personnes if occupation else None,
        "occupation_lits": (occupation.type_lits or "").strip() if occupation else None,
        "chambres_virtuelles": sorted(
            (
                v.nom_raccourci.strip()
                for v in chambre.chambres_virtuelles
                if v.nom_raccourci and v.nom_raccourci.strip()
            ),
            key=str.casefold,
        ),
    }


def _requete_chambres():
    return (
        select(Chambre)
        .options(
            selectinload(Chambre.type_de_chambre),
            selectinload(Chambre.occupation),
            selectinload(Chambre.chambres_virtuelles),
        )
        .order_by(Chambre.position, Chambre.nom)
    )


def _lire_chambres(session: Session) -> list[dict]:
    return [_chambre_dict(chambre) for chambre in session.exec(_requete_chambres())]


def _numeros_factures_actives(reservation: Reservation) -> list[int]:
    if reservation.factures:
        annulees_ids = {f.annule_facture_id for f in reservation.factures if f.annule_facture_id is not None}
        return sorted(
            f.numero
            for f in reservation.factures
            if f.courante and TypeFacture(str(f.type_facture)) is TypeFacture.facture and f.id not in annulees_ids
        )
    if reservation.numero_facture is not None:
        return [reservation.numero_facture]
    return []


def _resume_produits_recurrents_sejour(
    produits_chambre: dict[str, dict[date, int]],
    jours_sejour: list[date],
) -> list[dict]:
    resume: list[dict] = []
    nb_nuits_sejour = len(jours_sejour)
    for nom in sorted(produits_chambre, key=str.casefold):
        jours_produit = produits_chambre[nom]
        qtes = [qte for jour in jours_sejour if (qte := jours_produit.get(jour, 0)) > 0]
        if not qtes:
            continue
        uniques = set(qtes)
        resume.append(
            {
                "libelle": nom,
                "quantite_par_jour": next(iter(uniques)) if len(uniques) == 1 else None,
                "nb_jours": len(qtes),
                "nb_nuits_sejour": nb_nuits_sejour,
                "total": sum(qtes),
            }
        )
    return resume


def _sejours_visibles(
    session: Session,
    debut: date,
    fin: date,
    *,
    avec_reglement: bool = False,
    avec_consommations: bool = False,
    avec_details: bool = False,
    inclure_inactifs: bool = False,
) -> list[dict]:
    requete = (
        select(Sejour, Reservation, Client)
        .join(Reservation, Reservation.id == Sejour.reservation_id)
        .outerjoin(Client, Client.id == Reservation.client_id)
        .options(selectinload(Sejour.etiquettes))
        .where(Sejour.date_debut < fin)
        .where(Sejour.date_fin > debut)
        .order_by(Sejour.date_debut)
    )
    if not inclure_inactifs:
        requete = requete.where(Reservation.statut.notin_(STATUTS_INACTIFS))
    if avec_reglement or avec_consommations or avec_details:
        requete = requete.options(
            selectinload(Reservation.sejours).selectinload(Sejour.taxes_sejour).selectinload(SejourTaxeSejour.dates),
            selectinload(Reservation.consommations).selectinload(Consommation.dates),
            selectinload(Reservation.reglements),
        )
    if avec_details:
        requete = requete.options(
            selectinload(Sejour.chambre).selectinload(Chambre.type_de_chambre),
            selectinload(Sejour.type_de_chambre),
            selectinload(Reservation.sejours).selectinload(Sejour.chambre),
            selectinload(Reservation.factures).load_only(
                Facture.id,
                Facture.reservation_id,
                Facture.numero,
                Facture.courante,
                Facture.type_facture,
                Facture.annule_facture_id,
            ),
        )
    totaux_reservations: dict[int, Totaux] = {}
    quantites_reservations: dict[int, dict[int, dict[str, dict[date, int]]]] = {}
    chambres_reservations: dict[int, list[str]] = {}
    factures_reservations: dict[int, list[int]] = {}
    sejours = []
    for sejour, reservation, client in session.exec(requete):
        nuits_visibles = nuits_entre(sejour.date_debut, sejour.date_fin, debut, fin)
        statut_res = StatutReservation(str(reservation.statut))
        visible = {
            "id": sejour.id,
            "chambre_id": sejour.chambre_id,
            "type_chambre_id": sejour.type_chambre_id,
            "reservation_id": sejour.reservation_id,
            "reservation_uuid": reservation.uuid,
            "date_debut": sejour.date_debut,
            "date_fin": sejour.date_fin,
            "nom": reservation.nom_occupant or sejour.nom_client or (client.nom if client else ""),
            "partenaire": reservation.partenaire,
            "statut": statut_res,
            "inactif": statut_res in STATUTS_INACTIFS,
            "arrive": bool(sejour.arrive),
            "etiquettes": etiquettes_triees(sejour.etiquettes),
            "nuits": nuits_visibles,
        }
        reservation_id = sejour.reservation_id
        if avec_reglement or avec_details:
            if reservation_id not in totaux_reservations:
                totaux_reservations[reservation_id] = totaux(
                    reservation.sejours, reservation.consommations, reservation.reglements
                )
            tot = totaux_reservations[reservation_id]
            if avec_reglement:
                visible["reservation_reglee"] = tot.solde <= 0
        if avec_consommations or avec_details:
            if reservation_id not in quantites_reservations:
                quantites_reservations[reservation_id] = quantites_par_chambre_et_jour(reservation.consommations)
            produits_chambre = quantites_reservations[reservation_id].get(sejour.chambre_id, {})
            if avec_consommations:
                recurrents_sejour: dict[str, dict[date, int]] = {}
                for produit_nom, jours_produit in produits_chambre.items():
                    par_jour = {jour: qte for jour in nuits_visibles if (qte := jours_produit.get(jour, 0)) > 0}
                    if par_jour:
                        recurrents_sejour[produit_nom] = par_jour
                visible["produits_recurrents"] = recurrents_sejour
        if avec_details:
            if reservation_id not in chambres_reservations:
                chambres_reservations[reservation_id] = list(
                    dict.fromkeys(
                        s.chambre.nom for s in sorted(reservation.sejours, key=lambda s: (s.date_debut, s.id or 0))
                    )
                )
                factures_reservations[reservation_id] = _numeros_factures_actives(reservation)
            consommations_ponctuelles = [
                {
                    "libelle": c.libelle,
                    "quantite": c.quantite,
                    "montant_centimes": montant_consommation(c),
                }
                for c in sorted(reservation.consommations, key=lambda c: (c.date, c.id or 0))
                if c.quantite_par_jour is None and c.quantite != 0 and c.chambre_id in (None, sejour.chambre_id)
            ]
            telephone = (
                (reservation.telephone_occupant or "").strip()
                or (client.telephone.strip() if client and client.telephone else "")
                or None
            )
            email = (
                (reservation.email_occupant or "").strip()
                or (client.email.strip() if client and client.email else "")
                or None
            )
            visible.update(
                {
                    "nb_nuits": nuits(sejour.date_debut, sejour.date_fin),
                    "adultes": sejour.adultes,
                    "enfants": sejour.enfants,
                    "chambre_nom": sejour.chambre.nom,
                    "chambre_type": _libelle_type(sejour.chambre.type_de_chambre),
                    "type_chambre": _libelle_type(sejour.type_de_chambre),
                    "chambres_reservation": chambres_reservations[reservation_id],
                    "nb_sejours_reservation": len(reservation.sejours),
                    "heure_check_in": (reservation.heure_check_in or "").strip() or None,
                    "heure_check_out": (reservation.heure_check_out or "").strip() or None,
                    "numero_reservation_partenaire": (reservation.numero_reservation_partenaire or "").strip() or None,
                    "rcode": reservation.rcode,
                    "prix_nuit_centimes": sejour.prix_nuit_centimes,
                    "montant_total_sejour_centimes": sejour.montant_total_centimes,
                    "montant_sejour_centimes": montant_sejour(sejour),
                    "total_centimes": tot.total,
                    "regle_centimes": tot.regle,
                    "solde_centimes": tot.solde,
                    "hebergement_centimes": tot.hebergement,
                    "taxe_sejour_centimes": tot.taxe_sejour,
                    "consommations_centimes": tot.consommations,
                    "resume_produits_recurrents": _resume_produits_recurrents_sejour(
                        produits_chambre, jours_du_sejour(sejour)
                    ),
                    "consommations_ponctuelles": consommations_ponctuelles,
                    "client_nom": (client.nom or "").strip() if client else "",
                    "telephone": telephone,
                    "email": email,
                    "pays": ((client.pays if client else None) or "").strip() or None,
                    "notes": (reservation.notes or "").strip() or None,
                    "notes_internes": (reservation.notes_internes or "").strip() or None,
                    "notes_client": ((client.notes if client else None) or "").strip() or None,
                    "facturation": (reservation.facturation or "").strip() or None,
                    "numeros_factures": factures_reservations[reservation_id],
                    "annulee_le": reservation.annulee_le,
                    "motif_annulation": reservation.motif_annulation,
                }
            )
        sejours.append(visible)
    return sejours


def planning(
    session: Session,
    debut: date,
    fin: date,
    aujourd_hui: date | None = None,
    *,
    avec_resume: bool = True,
    inclure_inactifs: bool = False,
) -> dict:
    chambres = _lire_chambres(session)
    couleurs = couleurs_importance_en_session(session)
    produits_recurrents = sorted(
        session.exec(select(Produit.nom).where(Produit.recurrent.is_(True), Produit.actif.is_(True))).all(),
        key=str.casefold,
    )
    # La fenêtre [veille, lendemain) attrape aussi les départs du jour, dont date_fin vaut aujourd'hui.
    resume = None
    if avec_resume:
        aujourd_hui = aujourd_hui or aujourd_hui_hotel(session)
        du_jour = _sejours_visibles(session, aujourd_hui - timedelta(days=1), aujourd_hui + timedelta(days=1))
        resume = resume_du_jour(du_jour, chambres, aujourd_hui)
    return {
        "chambres": chambres,
        "sejours": _sejours_visibles(
            session,
            debut,
            fin,
            avec_reglement=True,
            avec_consommations=True,
            avec_details=True,
            inclure_inactifs=inclure_inactifs,
        ),
        "evenements": evenements_visibles_en_session(session, debut, fin, couleurs=couleurs),
        "couleurs_importance": {imp.value: couleur for imp, couleur in couleurs.items()},
        "produits_recurrents": produits_recurrents,
        "resume": resume,
    }


def charger_planning(debut: date, fin: date, *, inclure_inactifs: bool = False) -> dict:
    with get_session() as session:
        return planning(session, debut, fin, avec_resume=False, inclure_inactifs=inclure_inactifs)


def charger_resume() -> ResumeJour:
    with get_session() as session:
        aujourd_hui = aujourd_hui_hotel(session)
        return planning(session, aujourd_hui, aujourd_hui)["resume"]


def lister_chambres() -> list[dict]:
    with get_session() as session:
        return _lire_chambres(session)


def ecran_parametres() -> dict:
    with get_session() as session:
        types = session.exec(select(TypeChambre).order_by(TypeChambre.libelle)).all()
        virtuelles = session.exec(
            select(ChambreVirtuelle).order_by(ChambreVirtuelle.nom_raccourci, ChambreVirtuelle.id)
        ).all()
        occupations = session.exec(
            select(OccupationChambre).order_by(OccupationChambre.nombre_personnes, OccupationChambre.type_lits)
        ).all()
        chambres = _lire_chambres(session)
        liens_par_chambre: dict[int, list[int]] = {}
        requete_liens = select(ChambreChambreVirtuelle).order_by(ChambreChambreVirtuelle.chambre_virtuelle_id)
        for lien in session.exec(requete_liens):
            liens_par_chambre.setdefault(lien.chambre_id, []).append(lien.chambre_virtuelle_id)
        for chambre in chambres:
            chambre["chambres_virtuelles_ids"] = liens_par_chambre.get(chambre["id"], [])
        virtuelles_par_type: dict[int, list[dict]] = {}
        for virtuelle in virtuelles:
            virtuelles_par_type.setdefault(virtuelle.type_chambre_id, []).append(
                {
                    "id": virtuelle.id,
                    "wubook_id": virtuelle.wubook_id,
                    "description": virtuelle.description,
                    "nom_raccourci": virtuelle.nom_raccourci.strip(),
                    "prix_defaut": virtuelle.prix_defaut,
                    "prix_mini": virtuelle.prix_mini,
                }
            )
    return {
        "types": [
            {
                "id": type_chambre.id,
                "wubook_id": type_chambre.wubook_id,
                "libelle": type_chambre.libelle.strip(),
                "description": type_chambre.description,
                "nom_raccourci": (type_chambre.nom_raccourci or "").strip() or None,
                "prix_defaut": type_chambre.prix_defaut,
                "prix_mini": type_chambre.prix_mini,
                "channel_manager_uniquement": bool(type_chambre.channel_manager_uniquement),
                "virtuelles": virtuelles_par_type.get(type_chambre.id, []),
            }
            for type_chambre in types
            if type_chambre.libelle and type_chambre.libelle.strip()
        ],
        "occupations": [
            {
                "id": occupation.id,
                "nombre_personnes": occupation.nombre_personnes,
                "type_lits": occupation.type_lits,
            }
            for occupation in occupations
        ],
        "virtuelles": [
            {
                "id": virtuelle.id,
                "nom_raccourci": virtuelle.nom_raccourci.strip(),
                "type_chambre_id": virtuelle.type_chambre_id,
            }
            for virtuelle in virtuelles
        ],
        "chambres": chambres,
        "position": max((chambre["position"] for chambre in chambres), default=0) + 1,
    }


def _client_dict(client: Client) -> dict:
    return {
        "id": client.id,
        "nom": client.nom,
        "pays": client.pays,
        "email": client.email,
        "telephone": client.telephone,
        "adresse": client.adresse,
        "notes": client.notes,
    }


def lister_clients() -> list[dict]:
    with get_session() as session:
        clients = session.exec(select(Client).order_by(Client.cree_le.desc())).all()
        return [_client_dict(client) for client in clients]


def lister_produits(*, actifs_seulement: bool = False) -> list[Produit]:
    """Exemplaires détachés : la session est déjà fermée quand la page les lit."""
    with get_session() as session:
        requete = select(
            Produit.id,
            Produit.nom,
            Produit.prix_unitaire_centimes,
            Produit.taux_tva_pour_mille,
            Produit.actif,
            Produit.recurrent,
            Produit.wubook_addon_id,
            Produit.wubook_quantite_par_jour,
        )
        if actifs_seulement:
            requete = requete.where(Produit.actif.is_(True))
        lignes = list(session.exec(requete).all())
    copies = [
        Produit(
            id=identifiant,
            nom=nom,
            prix_unitaire_centimes=prix,
            taux_tva_pour_mille=taux,
            actif=bool(actif),
            recurrent=bool(recurrent),
            wubook_addon_id=addon_id,
            wubook_quantite_par_jour=par_jour,
        )
        for identifiant, nom, prix, taux, actif, recurrent, addon_id, par_jour in lignes
    ]
    copies.sort(key=lambda produit: (produit.nom.casefold(), produit.id or 0))
    return copies


def lire_client(client_id: int) -> dict | None:
    with get_session() as session:
        client = session.get(Client, client_id)
        return _client_dict(client) if client is not None else None


SEUIL_PROXIMITE_NOM = 0.95


def normaliser_nom(nom: str | None) -> str:
    """Minuscules, sans accents ni espaces superflus, pour comparer les noms saisis."""
    decompose = unicodedata.normalize("NFD", (nom or "").casefold())
    sans_accent = "".join(caractere for caractere in decompose if unicodedata.category(caractere) != "Mn")
    return " ".join(sans_accent.split())


def _normaliser_telephone(telephone: str | None) -> str:
    brut = (telephone or "").strip()
    if not brut:
        return ""
    chiffres = re.sub(r"\D", "", brut)
    if not chiffres:
        return ""
    if brut.startswith("00"):
        chiffres = chiffres[2:]
    if len(chiffres) == 12 and chiffres.startswith("330"):
        return chiffres[2:]
    if len(chiffres) == 11 and chiffres.startswith("33"):
        return "0" + chiffres[2:]
    return chiffres


def _normaliser_email(email: str | None) -> str:
    return (email or "").strip().casefold()


def _mots_alnum(texte: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", texte)


def libelle_client(client: dict) -> str:
    morceaux = [texte for cle in ("nom", "telephone", "email") if (texte := (client.get(cle) or "").strip())]
    return " - ".join(morceaux)


def _proximite(requete: str, nom: str) -> float:
    scores = [SequenceMatcher(None, requete, nom).ratio()]
    mots_requete = _mots_alnum(requete)
    mots_nom = _mots_alnum(nom)
    compact_requete = "".join(mots_requete)
    compact_nom = "".join(mots_nom)
    if compact_requete and compact_nom:
        scores.append(SequenceMatcher(None, compact_requete, compact_nom).ratio())
    if mots_requete and mots_nom:
        scores.append(SequenceMatcher(None, " ".join(sorted(mots_requete)), " ".join(sorted(mots_nom))).ratio())
    return max(scores)


def _correspond_contact(client: dict, tel_cible: str, email_cible: str) -> bool:
    if tel_cible and _normaliser_telephone(client.get("telephone")) == tel_cible:
        return True
    if email_cible and _normaliser_email(client.get("email")) == email_cible:
        return True
    return False


def rechercher_clients(
    texte: str,
    *,
    telephone: str | None = None,
    email: str | None = None,
) -> list[dict]:
    """Exact, contact (tél/email), contenant, puis noms proches (>= 95 %). Recherche vide -> tout le répertoire."""
    clients = lister_clients()
    requete = normaliser_nom(texte)
    tel_cible = _normaliser_telephone(telephone)
    email_cible = _normaliser_email(email)
    if not requete:
        correspondances = [client for client in clients if _correspond_contact(client, tel_cible, email_cible)]
        ids_correspondances = {client["id"] for client in correspondances}
        autres = [client for client in clients if client["id"] not in ids_correspondances]
        correspondances.sort(key=lambda client: (normaliser_nom(client["nom"]), client["id"]))
        autres.sort(key=lambda client: (normaliser_nom(client["nom"]), client["id"]))
        return correspondances + autres
    exacts: list[dict] = []
    contacts: list[dict] = []
    contenus: list[dict] = []
    proches: list[tuple[float, dict]] = []
    compact_requete = "".join(_mots_alnum(requete))
    tel_requete = _normaliser_telephone(texte)
    email_requete = _normaliser_email(texte) if "@" in texte else ""
    for client in clients:
        nom = normaliser_nom(client["nom"])
        if nom == requete:
            exacts.append(client)
            continue
        if _correspond_contact(client, tel_cible, email_cible):
            contacts.append(client)
            continue
        if (
            tel_requete and len(tel_requete) >= 4 and _normaliser_telephone(client.get("telephone")) == tel_requete
        ) or (email_requete and _normaliser_email(client.get("email")) == email_requete):
            contacts.append(client)
            continue
        compact_nom = "".join(_mots_alnum(nom))
        if requete in nom or (compact_requete and compact_requete in compact_nom):
            contenus.append(client)
            continue
        score = _proximite(requete, nom)
        if score >= SEUIL_PROXIMITE_NOM:
            proches.append((score, client))
    exacts.sort(key=lambda client: client["id"])
    contacts.sort(key=lambda client: (normaliser_nom(client["nom"]), client["id"]))
    contenus.sort(key=lambda client: (normaliser_nom(client["nom"]), client["id"]))
    proches.sort(key=lambda item: (-item[0], normaliser_nom(item[1]["nom"]), item[1]["id"]))
    return exacts + contacts + contenus + [client for _, client in proches]


def options_chambres(chambres: list[dict] | None = None) -> dict[int, str]:
    return {
        chambre["id"]: " · ".join(filter(None, (chambre["nom"], chambre["type_chambre"])))
        for chambre in (lister_chambres() if chambres is None else chambres)
    }


def options_types_chambre() -> dict[int, str]:
    with get_session() as session:
        return dict(session.exec(select(TypeChambre.id, TypeChambre.libelle).order_by(TypeChambre.libelle)).all())


def _avec_tout(requete):
    return requete.options(
        selectinload(Reservation.client),
        selectinload(Reservation.sejours).selectinload(Sejour.chambre),
        selectinload(Reservation.sejours).selectinload(Sejour.type_de_chambre),
        selectinload(Reservation.sejours).selectinload(Sejour.etiquettes),
        selectinload(Reservation.sejours).selectinload(Sejour.taxes_sejour).selectinload(SejourTaxeSejour.dates),
        selectinload(Reservation.consommations),
        selectinload(Reservation.reglements),
    )


def _bornes(sejours: list[Sejour]) -> tuple[date | None, date | None]:
    if not sejours:
        return None, None
    return min(sejour.date_debut for sejour in sejours), max(sejour.date_fin for sejour in sejours)


def _sejours_tries(reservation: Reservation) -> list[Sejour]:
    return sorted(reservation.sejours, key=lambda sejour: (sejour.date_debut, sejour.id))


def _mouvement(sejours: list[Sejour], jour: date) -> str:
    """Arrivée, nuit en cours, ou départ. Une arrivée du jour n'est pas aussi « En cours »."""
    morceaux = []
    if any(sejour.date_debut == jour for sejour in sejours):
        morceaux.append("Arrivée")
    if any(sejour.date_debut < jour < sejour.date_fin for sejour in sejours):
        morceaux.append("En cours")
    if any(sejour.date_fin == jour for sejour in sejours):
        morceaux.append("Départ")
    return " · ".join(morceaux)


def _rang_mouvement(mouvement: str) -> int:
    if "Arrivée" in mouvement:
        return 0
    if "En cours" in mouvement:
        return 1
    return 2


def _ligne_liste(reservation: Reservation, *, jour: date | None = None) -> dict:
    sejours = _sejours_tries(reservation)
    affiches = sejours
    if jour is not None:
        affiches = sorted(
            (sejour for sejour in sejours if sejour.date_debut <= jour <= sejour.date_fin),
            key=lambda sejour: (sejour.chambre.nom, sejour.id),
        )
    debut, fin = _bornes(sejours)
    noms = [sejour.chambre.nom for sejour in affiches]
    if jour is not None:
        noms = list(dict.fromkeys(noms))
    ligne = {
        "id": reservation.id,
        "uuid": reservation.uuid,
        "client": reservation.nom_occupant or (reservation.client.nom if reservation.client else ""),
        "partenaire": reservation.partenaire,
        "chambres": ", ".join(noms),
        "date_debut": debut,
        "date_fin": fin,
        "nuits": nuits(debut, fin) if debut and fin else 0,
        "statut": StatutReservation(str(reservation.statut)),
        "total": totaux(sejours, reservation.consommations, reservation.reglements).total,
    }
    if jour is not None:
        ligne["mouvement"] = _mouvement(affiches, jour)
    return ligne


def lister_reservations() -> list[dict]:
    with get_session() as session:
        reservations = session.exec(_avec_tout(select(Reservation)).order_by(Reservation.date_creation.desc())).all()
        return [_ligne_liste(reservation) for reservation in reservations]


def _reservations_du_client(session: Session, client_id: int | None) -> list[dict]:
    if client_id is None:
        return []
    reservations = session.exec(
        _avec_tout(select(Reservation))
        .where(Reservation.client_id == client_id)
        .order_by(Reservation.date_creation.desc(), Reservation.id.desc())
    ).all()
    lignes = [_ligne_liste(reservation) for reservation in reservations]
    lignes.sort(key=lambda ligne: (ligne["date_debut"] or date.max, ligne["id"]), reverse=True)
    return lignes


def lister_reservations_client(client_id: int | None) -> list[dict]:
    with get_session() as session:
        return _reservations_du_client(session, client_id)


def lister_reservations_du_jour(jour: date | None = None) -> list[dict]:
    """Réservations actives dont un séjour touche ce jour : arrivée, nuitée ou départ."""
    with get_session() as session:
        jour = jour or aujourd_hui_hotel(session)
        identifiants = session.exec(
            select(Reservation.id)
            .join(Sejour, Sejour.reservation_id == Reservation.id)
            .where(Reservation.statut.notin_(STATUTS_INACTIFS))
            .where(Sejour.date_debut <= jour)
            .where(Sejour.date_fin >= jour)
            .distinct()
        ).all()
        if not identifiants:
            return []
        reservations = session.exec(_avec_tout(select(Reservation)).where(Reservation.id.in_(identifiants))).all()
        lignes = [_ligne_liste(reservation, jour=jour) for reservation in reservations]
    lignes.sort(key=lambda ligne: (_rang_mouvement(ligne["mouvement"]), ligne["client"].casefold()))
    return lignes


@dataclass(frozen=True)
class DocumentFacturation:
    type: TypeDocument
    id: int | None
    reservation_id: int
    numero: str
    date_emission: date | None
    destinataire: str
    total_centimes: int | None
    remplacee: bool = False
    annulee: bool = False
    uuid: str | None = None
    reservation_uuid: str | None = None


def lister_documents_facturation() -> list[DocumentFacturation]:
    with get_session() as session:
        devis = session.exec(
            select(
                Devis.id,
                Devis.uuid,
                Devis.reservation_id,
                Reservation.uuid,
                Devis.numero,
                Devis.date_emission,
                Devis.destinataire_nom,
                Devis.total_a_payer_centimes,
            ).join(Reservation, Reservation.id == Devis.reservation_id)
        )
        documents = [
            DocumentFacturation(
                TypeDocument.devis,
                identifiant,
                reservation_id,
                numero,
                emission,
                destinataire,
                total,
                uuid=doc_uuid,
                reservation_uuid=resa_uuid,
            )
            for identifiant, doc_uuid, reservation_id, resa_uuid, numero, emission, destinataire, total in devis
        ]
        lignes_factures = session.exec(
            select(
                Facture.id,
                Facture.uuid,
                Facture.reservation_id,
                Reservation.uuid,
                Facture.numero,
                Facture.date_emission,
                Facture.destinataire_nom,
                Facture.total_a_payer_centimes,
                Facture.courante,
                Facture.type_facture,
                Facture.annule_facture_id,
            ).join(Reservation, Reservation.id == Facture.reservation_id)
        ).all()
        annulees_ids = {annule_id for *_, annule_id in lignes_factures if annule_id is not None}
        for (
            identifiant,
            doc_uuid,
            reservation,
            resa_uuid,
            numero,
            emission,
            nom,
            total,
            courante,
            type_facture,
            _annule_id,
        ) in lignes_factures:
            type_doc = (
                TypeDocument.avoir if TypeFacture(str(type_facture)) is TypeFacture.avoir else TypeDocument.facture
            )
            est_annulee = identifiant in annulees_ids
            documents.append(
                DocumentFacturation(
                    type_doc,
                    identifiant,
                    reservation,
                    str(numero),
                    emission,
                    nom,
                    total,
                    remplacee=(not courante) and (not est_annulee) and (type_doc is TypeDocument.facture),
                    annulee=est_annulee,
                    uuid=doc_uuid,
                    reservation_uuid=resa_uuid,
                )
            )
        anciens = session.exec(
            select(
                Reservation.id,
                Reservation.uuid,
                Reservation.numero_facture,
                Reservation.date_facture,
                Reservation.facturation,
                Reservation.nom_occupant,
                Client.nom,
            )
            .outerjoin(Client, Client.id == Reservation.client_id)
            .where(
                Reservation.numero_facture.is_not(None),
                ~select(Facture.id).where(Facture.reservation_id == Reservation.id).exists(),
            )
        )
        documents.extend(
            DocumentFacturation(
                TypeDocument.facture,
                None,
                reservation,
                str(numero),
                emission,
                facturation or occupant or client or "",
                None,
                reservation_uuid=resa_uuid,
            )
            for reservation, resa_uuid, numero, emission, facturation, occupant, client in anciens
        )
    return sorted(documents, key=lambda doc: (doc.date_emission or date.min, doc.id or 0), reverse=True)


def id_reservation_par_uuid(reservation_uuid: str) -> int | None:
    with get_session() as session:
        return session.exec(select(Reservation.id).where(Reservation.uuid == reservation_uuid)).first()


def uuid_reservation(reservation_id: int) -> str | None:
    with get_session() as session:
        return session.exec(select(Reservation.uuid).where(Reservation.id == reservation_id)).first()


def fiche_sejour_par_uuid(reservation_uuid: str) -> dict | None:
    identifiant = id_reservation_par_uuid(reservation_uuid)
    return None if identifiant is None else fiche_sejour(identifiant)


def fiche_sejour(reservation_id: int) -> dict | None:
    with get_session() as session:
        reservation = session.exec(
            _avec_tout(select(Reservation))
            .options(
                selectinload(Reservation.historiques).selectinload(Historique.user),
                selectinload(Reservation.consommations).selectinload(Consommation.dates),
                selectinload(Reservation.factures),
            )
            .where(Reservation.id == reservation_id)
        ).first()
        if reservation is None:
            return None
        client = reservation.client
        sejours = sorted(reservation.sejours, key=lambda sejour: (sejour.date_debut, sejour.id))
        chambres = {sejour.chambre_id for sejour in sejours}
        premiere_chambre = sejours[0].chambre_id if sejours else None
        consommations = sorted(reservation.consommations, key=lambda consommation: consommation.date)
        reglements = sorted(reservation.reglements, key=lambda reglement: reglement.date)
        factures = sorted(reservation.factures, key=lambda facture: (facture.numero, facture.id or 0))
        annulees_ids = {facture.annule_facture_id for facture in factures if facture.annule_facture_id is not None}
        modes = modes_en_session(session)
        libelles = libelles_modes(modes)
        historique = sorted(reservation.historiques, key=lambda note: (note.date, note.id), reverse=True)
        debut, fin = _bornes(sejours)
        from ma_receptionniste.reservations_internet import annulation_wubook_a_confirmer

        wubook_annul_a_confirmer = annulation_wubook_a_confirmer(session, reservation)
        return {
            "id": reservation.id,
            "uuid": reservation.uuid,
            "client": {
                "id": client.id if client else None,
                "nom": client.nom if client else "",
                "nom_complet": client.nom if client else "",
                "pays": client.pays if client else None,
                "telephone": client.telephone if client else None,
                "email": client.email if client else None,
                "adresse": client.adresse if client else None,
                "notes_client": client.notes if client else None,
            },
            "reservation": {
                "uuid": reservation.uuid,
                "rcode": reservation.rcode,
                "statut": StatutReservation(str(reservation.statut)),
                "partenaire": reservation.partenaire,
                "numero_reservation_partenaire": reservation.numero_reservation_partenaire,
                "nom_occupant": reservation.nom_occupant,
                "telephone_occupant": reservation.telephone_occupant,
                "email_occupant": reservation.email_occupant,
                "heure_check_in": reservation.heure_check_in,
                "heure_check_out": reservation.heure_check_out,
                "date_facture": reservation.date_facture,
                "numero_facture": reservation.numero_facture,
                "notes": reservation.notes,
                "notes_internes": reservation.notes_internes,
                "notes_informatiques": reservation.notes_informatiques,
                "facturation": reservation.facturation,
                "annulee_le": reservation.annulee_le,
                "motif_annulation": reservation.motif_annulation,
            },
            "annulation_wubook_a_confirmer": wubook_annul_a_confirmer,
            "debut": debut,
            "fin": fin,
            "statut_sejour": StatutReservation(str(reservation.statut)),
            "lignes": [
                {
                    "id": sejour.id,
                    "chambre_id": sejour.chambre_id,
                    "chambre_nom": sejour.chambre.nom,
                    "type_chambre_id": sejour.type_chambre_id,
                    "type_chambre": _libelle_type(sejour.type_de_chambre),
                    "date_debut": sejour.date_debut,
                    "date_fin": sejour.date_fin,
                    "nuits": nuits(sejour.date_debut, sejour.date_fin),
                    "prix_nuit_centimes": sejour.prix_nuit_centimes,
                    "montant_total_centimes": sejour.montant_total_centimes,
                    "adultes": sejour.adultes,
                    "enfants": sejour.enfants,
                    "nom_client": sejour.nom_client,
                    "arrive": bool(sejour.arrive),
                    "etiquettes": etiquettes_triees(sejour.etiquettes),
                    "taxes_sejour": taxes_sejour_triees(sejour.taxes_sejour),
                    "taxe": taxe_du_sejour(sejour),
                    "montant": montant_sejour(sejour),
                    "facture_id": sejour.facture_id,
                }
                for sejour in sejours
            ],
            "consommations": [
                {
                    "id": consommation.id,
                    "chambre_id": consommation.chambre_id if consommation.chambre_id in chambres else premiere_chambre,
                    "date": consommation.date,
                    "libelle": consommation.libelle,
                    "quantite": consommation.quantite,
                    "quantite_par_jour": consommation.quantite_par_jour,
                    "dates": sorted(selection.date for selection in consommation.dates),
                    "prix_unitaire_centimes": consommation.prix_unitaire_centimes,
                    "montant": montant_consommation(consommation),
                    "facture_id": consommation.facture_id,
                }
                for consommation in consommations
            ],
            "modes_reglement": {mode.code: mode.libelle for mode in modes if mode.actif},
            "reglements": [
                {
                    "id": reglement.id,
                    "date": reglement.date,
                    "mode": reglement.mode,
                    "libelle_mode": libelles.get(reglement.mode, reglement.mode),
                    "montant_centimes": reglement.montant_centimes,
                    "facture_id": reglement.facture_id,
                }
                for reglement in reglements
            ],
            "factures": [
                {
                    "id": facture.id,
                    "uuid": facture.uuid,
                    "numero": facture.numero,
                    "type_facture": TypeFacture(str(facture.type_facture)),
                    "date_emission": facture.date_emission,
                    "total_a_payer_centimes": facture.total_a_payer_centimes,
                    "destinataire_nom": facture.destinataire_nom,
                    "destinataire_email": facture.destinataire_email,
                    "courante": bool(facture.courante),
                    "est_annulee": facture.id in annulees_ids,
                    "annule_facture_numero": facture.annule_facture_numero,
                    "annule_facture_date": facture.annule_facture_date,
                }
                for facture in factures
            ],
            "historique": [
                {
                    "id": note.id,
                    "date": note.date,
                    "auteur": (
                        note.user.nom
                        if note.user
                        else (f"API · {note.auteur_api}" if note.auteur_api else None)
                    ),
                    "description": note.description,
                }
                for note in historique
            ],
            "compteurs": {
                "reservations": len(sejours),
                "consommations": len(consommations),
                "reglements": len(reglements),
                "modifications": len(historique),
            },
            "reservations_client": _reservations_du_client(session, client.id if client else None),
            "totaux": totaux(sejours, consommations, reglements),
        }


def conflits_sejours(periodes: Sequence[tuple[int, date, date]]) -> list[dict]:
    """Retourne les périodes en conflit avec une occupation existante, un blocage ou entre elles."""
    valides = [(chambre_id, debut, fin) for chambre_id, debut, fin in periodes if fin > debut]
    if not valides:
        return []
    chambre_ids = {chambre_id for chambre_id, _, _ in valides}
    conflits: list[dict] = []
    vues_par_chambre: dict[int, list[tuple[date, date]]] = {}
    with get_session() as session:
        noms = dict(session.exec(select(Chambre.id, Chambre.nom).where(Chambre.id.in_(chambre_ids))).all())
        for chambre_id, debut, fin in valides:
            vues = vues_par_chambre.setdefault(chambre_id, [])
            chevauche_interne = any(periodes_se_chevauchent(debut, fin, d, f) for d, f in vues)
            if chevauche_interne or not chambre_libre(session, chambre_id, debut, fin):
                conflits.append(
                    {
                        "chambre_id": chambre_id,
                        "chambre_nom": noms.get(chambre_id, str(chambre_id)),
                        "date_debut": debut,
                        "date_fin": fin,
                    }
                )
            vues.append((debut, fin))
    return conflits
