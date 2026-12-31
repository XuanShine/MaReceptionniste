from __future__ import annotations

import re
import secrets
import unicodedata
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

from sqlalchemy import func, text
from sqlmodel import select

from ma_receptionniste.auth import (
    MIN_PASSWORD_LENGTH,
    current_user,
    hash_password,
    normalize_email,
    selectionner_hotel,
    verify_password,
)
from ma_receptionniste.db import get_session, get_session_globale, initialiser_donnees_hotel
from ma_receptionniste.envoi_email import ErreurConfigurationEmail, ErreurEnvoiEmail
from ma_receptionniste.models import (
    CategorieComptable,
    CategorieProduit,
    Chambre,
    ChambreChambreVirtuelle,
    ChambreVirtuelle,
    Client,
    CompteurFacture,
    Consommation,
    ConsommationDate,
    CouleurImportance,
    EtatChambre,
    Etiquette,
    Evenement,
    EvenementChambre,
    FormeJuridique,
    Historique,
    Hotel,
    IdentiteFacturation,
    ImportanceEvenement,
    LiaisonWubook,
    ModeleEmailFacturation,
    ModePaiement,
    ModeReglement,
    OccupationChambre,
    ParametresPlanning,
    Produit,
    RegimeTVA,
    Reglement,
    Reservation,
    Sejour,
    SejourEtiquette,
    SejourTaxeSejour,
    SejourTaxeSejourDate,
    StatutReservation,
    TaxeSejour,
    TypeChambre,
    TypeDocument,
    User,
    UtilisateurHotel,
)
from ma_receptionniste.reinitialisation_mdp import (
    ErreurReinitialisation,
    ResultatEmissionReinitialisation,
    creer_reinitialisation_utilisateur,
)
from ma_receptionniste.stockage import ErreurStockage, obtenir_stockage
from ma_receptionniste.taxes_sejour import synchroniser_taxes_sejour_en_session
from ma_receptionniste.tenant import contexte_hotel

_MOTIF_SLUG = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_MOTIF_EMAIL = re.compile(r"[^\s@]+@[^\s@]+")


class ErreurAdministration(ValueError):
    """Erreur lors d'une opération super-administrateur."""


class AccesSuperAdminRefuse(ErreurAdministration):
    def __init__(self) -> None:
        super().__init__("Accès réservé au super-administrateur.")


@dataclass(frozen=True)
class ResumeHotelAdmin:
    id: int
    uuid: str
    slug: str
    nom: str
    actif: bool
    est_template: bool
    nb_utilisateurs: int
    timezone: str
    devise: str
    taxe_sejour_centimes: int
    api_active: bool = False
    liaison_wubook: LiaisonWubook = LiaisonWubook.aucune
    code_wubook: str | None = None
    compte_wubook: str | None = None


@dataclass(frozen=True)
class EmployeCree:
    nom: str
    email: str
    mot_de_passe: str


@dataclass(frozen=True)
class ResultatCreationHotel:
    hotel: Hotel
    admin: User
    employes_crees: tuple[EmployeCree, ...] = ()


@dataclass(frozen=True)
class MembreHotelAdmin:
    user_id: int
    nom: str
    email: str
    actif: bool
    est_admin: bool


def slugifier_hotel(nom: str) -> str:
    decompose = unicodedata.normalize("NFKD", (nom or "").strip().lower())
    sans_accents = "".join(c for c in decompose if unicodedata.category(c) != "Mn")
    slug = re.sub(r"[^a-z0-9]+", "-", sans_accents).strip("-")
    return slug[:80]


def _valider_slug(slug: str) -> str:
    propre = (slug or "").strip().lower()
    if not propre or len(propre) > 80 or not _MOTIF_SLUG.fullmatch(propre):
        raise ErreurAdministration(
            "Le slug doit contenir uniquement des lettres minuscules, chiffres et tirets (80 caractères max)."
        )
    return propre


def _exiger_super_admin(*, mot_de_passe: str | None = None) -> User:
    user = current_user()
    if user is None or user.id is None or not user.actif or not user.est_super_admin:
        raise AccesSuperAdminRefuse()
    if mot_de_passe is not None:
        with get_session_globale() as session:
            db_user = session.get(User, user.id)
            if db_user is None or not db_user.actif or not db_user.est_super_admin:
                raise AccesSuperAdminRefuse()
            if not verify_password(mot_de_passe, db_user.password_hash):
                raise ErreurAdministration("Votre mot de passe est incorrect.")
    return user


def trouver_hotel_par_slug(slug: str) -> Hotel | None:
    propre = (slug or "").strip().lower()
    if not propre:
        return None
    with get_session_globale() as session:
        hotel = session.exec(select(Hotel).where(Hotel.slug == propre)).first()
        if hotel is not None:
            session.expunge(hotel)
        return hotel


def lister_hotels_admin(*, verifier_droits: bool = True) -> list[ResumeHotelAdmin]:
    if verifier_droits:
        _exiger_super_admin()
    with get_session_globale() as session:
        comptes = dict(
            session.exec(
                select(UtilisateurHotel.hotel_id, func.count(UtilisateurHotel.user_id)).group_by(
                    UtilisateurHotel.hotel_id
                )
            ).all()
        )
        hotels = session.exec(select(Hotel).order_by(Hotel.est_template.desc(), Hotel.nom.asc(), Hotel.id.asc())).all()
        return [
            ResumeHotelAdmin(
                id=hotel.id,
                uuid=hotel.uuid,
                slug=hotel.slug,
                nom=hotel.nom,
                actif=bool(hotel.actif),
                est_template=bool(hotel.est_template),
                nb_utilisateurs=int(comptes.get(hotel.id, 0)),
                timezone=hotel.timezone,
                devise=hotel.devise,
                taxe_sejour_centimes=hotel.taxe_sejour_centimes,
                api_active=bool(hotel.api_active),
                liaison_wubook=LiaisonWubook(hotel.wubook_liaison),
                code_wubook=(hotel.wubook_lcode or "").strip() or None,
                compte_wubook=(hotel.wubook_acode or "").strip() or None,
            )
            for hotel in hotels
        ]


def lister_membres_hotel_admin(hotel_id: int, *, verifier_droits: bool = True) -> list[MembreHotelAdmin]:
    if verifier_droits:
        _exiger_super_admin()
    with get_session_globale() as session:
        lignes = session.exec(
            select(User, UtilisateurHotel)
            .join(UtilisateurHotel, UtilisateurHotel.user_id == User.id)
            .where(UtilisateurHotel.hotel_id == hotel_id)
            .order_by(UtilisateurHotel.est_admin.desc(), User.nom.asc(), User.email.asc())
        ).all()
        return [
            MembreHotelAdmin(
                user_id=user.id,
                nom=user.nom,
                email=user.email,
                actif=bool(user.actif and adhesion.actif),
                est_admin=bool(adhesion.est_admin),
            )
            for user, adhesion in lignes
        ]


def reinitialiser_mot_de_passe_par_super_admin(
    user_id: int,
    *,
    envoyer_email: bool,
    mot_de_passe_super_admin: str,
) -> ResultatEmissionReinitialisation:
    super_admin = _exiger_super_admin(mot_de_passe=mot_de_passe_super_admin)
    with get_session_globale() as session:
        cible = session.get(User, user_id)
        if cible is None or not cible.actif:
            raise ErreurAdministration("Ce compte est introuvable ou inactif.")
    try:
        return creer_reinitialisation_utilisateur(
            user_id,
            initie_par_user_id=super_admin.id,
            origine="super_admin",
            envoyer_email=envoyer_email,
        )
    except (ErreurReinitialisation, ErreurEnvoiEmail, ErreurConfigurationEmail) as erreur:
        raise ErreurAdministration(str(erreur)) from erreur


def definir_hotel_actif(
    hotel_id: int,
    actif: bool,
    *,
    mot_de_passe_super_admin: str | None = None,
    verifier_droits: bool = True,
) -> None:
    if verifier_droits:
        _exiger_super_admin(mot_de_passe=mot_de_passe_super_admin)
    with get_session_globale() as session:
        hotel = session.get(Hotel, hotel_id)
        if hotel is None:
            raise ErreurAdministration("Cet hôtel est introuvable.")
        hotel.actif = actif
        session.add(hotel)
        session.commit()


def definir_hotel_template(
    hotel_id: int,
    est_template: bool,
    *,
    mot_de_passe_super_admin: str | None = None,
    verifier_droits: bool = True,
) -> None:
    if verifier_droits:
        _exiger_super_admin(mot_de_passe=mot_de_passe_super_admin)
    with get_session_globale() as session:
        hotel = session.get(Hotel, hotel_id)
        if hotel is None:
            raise ErreurAdministration("Cet hôtel est introuvable.")
        hotel.est_template = est_template
        if est_template and hotel.date_reference_template is None:
            hotel.date_reference_template = date.today()
        session.add(hotel)
        session.commit()


def definir_liaison_wubook(
    hotel_id: int,
    liaison: LiaisonWubook | str,
    *,
    mot_de_passe_super_admin: str | None = None,
    verifier_droits: bool = True,
) -> None:
    if verifier_droits:
        _exiger_super_admin(mot_de_passe=mot_de_passe_super_admin)
    try:
        cible = liaison if isinstance(liaison, LiaisonWubook) else LiaisonWubook(liaison)
    except ValueError as erreur:
        raise ErreurAdministration("Liaison Channel Manager invalide.") from erreur
    with get_session_globale() as session:
        hotel = session.get(Hotel, hotel_id)
        if hotel is None:
            raise ErreurAdministration("Cet hôtel est introuvable.")
        a_compte_adherent = bool((hotel.wubook_acode or "").strip())
        if cible == LiaisonWubook.compte_adherent and not a_compte_adherent:
            raise ErreurAdministration("Cet hôtel n'a pas de compte adhérent Channel Manager.")
        if cible == LiaisonWubook.cle_api and a_compte_adherent:
            raise ErreurAdministration(
                "Cet hôtel a un compte adhérent Channel Manager : il ne peut pas passer en clé API."
            )
        hotel.wubook_liaison = cible
        session.add(hotel)
        session.commit()


def ouvrir_hotel_template_super_admin(
    hotel_id: int, *, verifier_droits: bool = True, selectionner_session: bool = True
) -> Hotel:
    user = _exiger_super_admin() if verifier_droits else current_user()
    if user is None or user.id is None:
        raise AccesSuperAdminRefuse()
    with get_session_globale() as session:
        hotel = session.get(Hotel, hotel_id)
        if hotel is None or not hotel.actif:
            raise ErreurAdministration("Cet hôtel est introuvable ou inactif.")
        if not hotel.est_template:
            raise ErreurAdministration("Seuls les hôtels modèles (template) peuvent être ouverts directement.")
        adhesion = session.get(UtilisateurHotel, (user.id, hotel.id))
        if adhesion is None:
            session.add(UtilisateurHotel(user_id=user.id, hotel_id=hotel.id, est_admin=True, actif=True))
        else:
            adhesion.actif = True
            adhesion.est_admin = True
            session.add(adhesion)
        session.commit()
        session.refresh(hotel)
        session.expunge(hotel)
    if selectionner_session:
        selectionner_hotel(hotel)
    return hotel


def _valider_identite_utilisateur(email: str, nom: str) -> tuple[str, str]:
    email_propre = normalize_email(email)
    nom_propre = (nom or "").strip()
    if not nom_propre:
        raise ErreurAdministration("Le nom de l'utilisateur est obligatoire.")
    if not _MOTIF_EMAIL.fullmatch(email_propre):
        raise ErreurAdministration("L'adresse email est invalide.")
    return email_propre, nom_propre


def _valider_infos_utilisateur(email: str, nom: str, mot_de_passe: str) -> tuple[str, str]:
    email_propre, nom_propre = _valider_identite_utilisateur(email, nom)
    if len(mot_de_passe) < MIN_PASSWORD_LENGTH:
        raise ErreurAdministration(f"Le mot de passe doit contenir au moins {MIN_PASSWORD_LENGTH} caractères.")
    return email_propre, nom_propre


def _copier_champs(objet: object) -> dict:
    return {col.name: getattr(objet, col.name) for col in objet.__table__.columns}


def _lire_instantane_template(template_hotel_id: int, *, copier_storage: bool) -> dict:
    with get_session_globale() as session:
        template = session.get(Hotel, template_hotel_id)
        if template is None:
            raise ErreurAdministration("Hôtel template introuvable.")
        template_uuid = template.uuid
        ref_date = template.date_reference_template or date.today()
        adhesions = session.exec(
            select(User, UtilisateurHotel)
            .join(UtilisateurHotel, UtilisateurHotel.user_id == User.id)
            .where(
                UtilisateurHotel.hotel_id == template_hotel_id,
                UtilisateurHotel.actif.is_(True),
                User.actif.is_(True),
            )
            .order_by(User.id)
        ).all()
        employes = [
            {"id": u.id, "nom": u.nom, "email": u.email}
            for u, adh in adhesions
            if not adh.est_admin and not u.est_super_admin
        ]

    with contexte_hotel(template_hotel_id), get_session(template_hotel_id) as session:
        identite = session.get(IdentiteFacturation, template_hotel_id)
        planning = session.get(ParametresPlanning, template_hotel_id)
        modes = session.exec(select(ModePaiement)).all()
        couleurs = session.exec(select(CouleurImportance)).all()
        modeles_email = session.exec(select(ModeleEmailFacturation)).all()
        occupations = session.exec(select(OccupationChambre)).all()
        types_chambre = session.exec(select(TypeChambre)).all()
        virtuelles = session.exec(select(ChambreVirtuelle)).all()
        chambres = session.exec(select(Chambre).order_by(Chambre.position, Chambre.id)).all()
        liens_virtuels = session.exec(select(ChambreChambreVirtuelle)).all()
        categories_comptables = session.exec(select(CategorieComptable)).all()
        produits = session.exec(select(Produit)).all()
        taxes_sejour = session.exec(select(TaxeSejour)).all()
        etiquettes = session.exec(select(Etiquette)).all()
        evenements = session.exec(select(Evenement)).all()
        liens_evenements = session.exec(select(EvenementChambre)).all()
        clients = session.exec(select(Client)).all()
        reservations = session.exec(select(Reservation)).all()
        sejours = session.exec(select(Sejour)).all()
        liens_etiquettes = session.exec(select(SejourEtiquette)).all()
        sejour_taxes_sejour = session.exec(select(SejourTaxeSejour)).all()
        sejour_taxe_sejour_dates = session.exec(select(SejourTaxeSejourDate)).all()
        consommations = session.exec(select(Consommation)).all()
        conso_dates = session.exec(select(ConsommationDate)).all()
        reglements = session.exec(select(Reglement)).all()
        historiques = session.exec(select(Historique)).all()

        snapshot = {
            "template_uuid": template_uuid,
            "ref_date": ref_date,
            "employes": employes,
            "identite": _copier_champs(identite) if identite is not None else None,
            "planning": _copier_champs(planning) if planning is not None else None,
            "modes": [_copier_champs(m) for m in modes],
            "couleurs": [_copier_champs(c) for c in couleurs],
            "modeles_email": [_copier_champs(me) for me in modeles_email],
            "occupations": [_copier_champs(o) for o in occupations],
            "types_chambre": [_copier_champs(t) for t in types_chambre],
            "virtuelles": [_copier_champs(v) for v in virtuelles],
            "chambres": [_copier_champs(c) for c in chambres],
            "liens_virtuels": [_copier_champs(lv) for lv in liens_virtuels],
            "categories_comptables": [_copier_champs(c) for c in categories_comptables],
            "produits": [_copier_champs(p) for p in produits],
            "taxes_sejour": [_copier_champs(t) for t in taxes_sejour],
            "etiquettes": [_copier_champs(e) for e in etiquettes],
            "evenements": [_copier_champs(ev) for ev in evenements],
            "liens_evenements": [_copier_champs(le) for le in liens_evenements],
            "clients": [_copier_champs(cl) for cl in clients],
            "reservations": [_copier_champs(r) for r in reservations],
            "sejours": [_copier_champs(s) for s in sejours],
            "liens_etiquettes": [_copier_champs(let) for let in liens_etiquettes],
            "sejour_taxes_sejour": [_copier_champs(st) for st in sejour_taxes_sejour],
            "sejour_taxe_sejour_dates": [_copier_champs(std) for std in sejour_taxe_sejour_dates],
            "consommations": [_copier_champs(co) for co in consommations],
            "conso_dates": [_copier_champs(cd) for cd in conso_dates],
            "reglements": [_copier_champs(reg) for reg in reglements],
            "historiques": [_copier_champs(h) for h in historiques],
            "modeles_odt": {},
        }

    if copier_storage:
        try:
            stockage = obtenir_stockage()
            for doc in TypeDocument:
                nom_fichier = f"{doc.name}_hotel.odt"
                contenu = stockage.lire(f"hotels/{template_uuid}/modeles/{nom_fichier}")
                if contenu is not None:
                    snapshot["modeles_odt"][nom_fichier] = contenu
        except ErreurStockage:
            pass
    return snapshot


def _activer_rls_dans_session(session, hotel_id: int) -> None:
    session.execute(text("SELECT set_config('app.current_hotel_id', :hid, true)"), {"hid": str(hotel_id)})
    session.info["global_session"] = False
    session.info["hotel_id"] = hotel_id


def _cloner_donnees_template(
    session,
    *,
    hotel: Hotel,
    admin_id: int,
    snapshot: dict,
    copier_catalogue: bool,
    copier_reservations: bool,
    user_map: dict[int, int],
) -> None:
    _activer_rls_dans_session(session, hotel.id)
    delta = date.today() - snapshot["ref_date"]

    session.add(CompteurFacture(hotel_id=hotel.id, dernier_numero=0))

    if snapshot["planning"] is not None:
        donnees_plan = dict(snapshot["planning"])
        donnees_plan["hotel_id"] = hotel.id
        session.add(ParametresPlanning(**donnees_plan))
    else:
        session.add(ParametresPlanning(hotel_id=hotel.id))

    if snapshot["identite"] is not None:
        donnees_id = dict(snapshot["identite"])
        donnees_id["hotel_id"] = hotel.id
        donnees_id["nom_commercial"] = hotel.nom
        donnees_id["denomination"] = hotel.nom
        donnees_id["siren"] = None
        donnees_id["siret"] = None
        donnees_id["immatriculation"] = None
        donnees_id["numero_tva"] = None
        session.add(IdentiteFacturation(**donnees_id))
    else:
        session.add(IdentiteFacturation(hotel_id=hotel.id, nom_commercial=hotel.nom, denomination=hotel.nom))

    for item in snapshot["modes"]:
        d = dict(item)
        d["hotel_id"] = hotel.id
        session.add(ModePaiement(**d))
    for item in snapshot["couleurs"]:
        d = dict(item)
        d["hotel_id"] = hotel.id
        session.add(CouleurImportance(**d))
    for item in snapshot["modeles_email"]:
        d = dict(item)
        d["hotel_id"] = hotel.id
        session.add(ModeleEmailFacturation(**d))

    if not copier_catalogue:
        session.flush()
        initialiser_donnees_hotel(session, hotel.id)
        return
    if not snapshot["modes"] or not snapshot["couleurs"] or not snapshot["taxes_sejour"]:
        session.flush()
        initialiser_donnees_hotel(session, hotel.id)

    occ_map: dict[int, int] = {}
    for item in snapshot["occupations"]:
        obj = OccupationChambre(
            hotel_id=hotel.id,
            nombre_personnes=item["nombre_personnes"],
            type_lits=item["type_lits"],
        )
        session.add(obj)
        session.flush()
        occ_map[item["id"]] = obj.id

    type_map: dict[int, int] = {}
    for item in snapshot["types_chambre"]:
        obj = TypeChambre(
            hotel_id=hotel.id,
            wubook_id=None,
            libelle=item["libelle"],
            description=item["description"],
            disponibilite=item["disponibilite"],
            nom_raccourci=item["nom_raccourci"],
            prix_defaut=item["prix_defaut"],
            prix_mini=item["prix_mini"],
            channel_manager_uniquement=item["channel_manager_uniquement"],
            capacite=item["capacite"],
            prix_maxi=item["prix_maxi"],
            nature=item["nature"],
        )
        session.add(obj)
        session.flush()
        type_map[item["id"]] = obj.id

    virt_map: dict[int, int] = {}
    for item in snapshot["virtuelles"]:
        obj = ChambreVirtuelle(
            hotel_id=hotel.id,
            wubook_id=None,
            type_chambre_id=type_map[item["type_chambre_id"]],
            description=item["description"],
            nom_raccourci=item["nom_raccourci"],
            prix_defaut=item["prix_defaut"],
            prix_mini=item["prix_mini"],
            nom=item["nom"],
            capacite=item["capacite"],
            enfants=item["enfants"],
            baisse_disponibilite=item["baisse_disponibilite"],
            prix_maxi=item["prix_maxi"],
            channel_manager_uniquement=item["channel_manager_uniquement"],
        )
        session.add(obj)
        session.flush()
        virt_map[item["id"]] = obj.id

    chambre_map: dict[int, int] = {}
    for item in snapshot["chambres"]:
        obj = Chambre(
            hotel_id=hotel.id,
            nom=item["nom"],
            position=item["position"],
            etage=item["etage"],
            etat=item["etat"],
            non_vendable=item["non_vendable"],
            type_chambre_id=type_map.get(item["type_chambre_id"]) if item["type_chambre_id"] else None,
            occupation_chambre_id=occ_map.get(item["occupation_chambre_id"]) if item["occupation_chambre_id"] else None,
        )
        session.add(obj)
        session.flush()
        chambre_map[item["id"]] = obj.id

    for item in snapshot["liens_virtuels"]:
        session.add(
            ChambreChambreVirtuelle(
                hotel_id=hotel.id,
                chambre_id=chambre_map[item["chambre_id"]],
                chambre_virtuelle_id=virt_map[item["chambre_virtuelle_id"]],
            )
        )

    categorie_map: dict[int, int] = {}
    for item in snapshot["categories_comptables"]:
        obj = CategorieComptable(
            hotel_id=hotel.id, nom=item["nom"], taux_tva_pour_mille=item["taux_tva_pour_mille"]
        )
        session.add(obj)
        session.flush()
        categorie_map[item["id"]] = obj.id

    for item in snapshot["produits"]:
        session.add(
            Produit(
                hotel_id=hotel.id,
                nom=item["nom"],
                prix_unitaire_centimes=item["prix_unitaire_centimes"],
                taux_tva_pour_mille=item["taux_tva_pour_mille"],
                actif=item["actif"],
                recurrent=item["recurrent"],
                wubook_addon_id=None,
                wubook_quantite_par_jour=item["wubook_quantite_par_jour"],
                categorie=item.get("categorie"),
                categorie_comptable_id=categorie_map.get(item["categorie_comptable_id"]),
            )
        )

    taxe_map: dict[int, int] = {}
    if snapshot["taxes_sejour"]:
        for item in snapshot["taxes_sejour"]:
            existant_taxe = session.exec(
                select(TaxeSejour).where(TaxeSejour.hotel_id == hotel.id, TaxeSejour.nom == item["nom"])
            ).first()
            if existant_taxe is not None:
                taxe_map[item["id"]] = existant_taxe.id
                continue
            obj = TaxeSejour(
                hotel_id=hotel.id,
                nom=item["nom"],
                prix_unitaire_centimes=item["prix_unitaire_centimes"],
                mode_calcul=item["mode_calcul"],
                date_debut_validite=item["date_debut_validite"] + delta if item["date_debut_validite"] else None,
                date_fin_validite=item["date_fin_validite"] + delta if item["date_fin_validite"] else None,
                par_defaut=item["par_defaut"],
                actif=item["actif"],
                wubook_addon_id=None,
            )
            session.add(obj)
            session.flush()
            taxe_map[item["id"]] = obj.id

    etiq_map: dict[int, int] = {}
    for item in snapshot["etiquettes"]:
        obj = Etiquette(hotel_id=hotel.id, nom=item["nom"], couleur=item["couleur"])
        session.add(obj)
        session.flush()
        etiq_map[item["id"]] = obj.id

    ev_map: dict[int, int] = {}
    for item in snapshot["evenements"]:
        obj = Evenement(
            hotel_id=hotel.id,
            date_debut=item["date_debut"] + delta,
            date_fin=item["date_fin"] + delta,
            importance=item["importance"],
            note=item["note"],
            bloquer_reservations=item["bloquer_reservations"],
            toutes_chambres=item["toutes_chambres"],
        )
        session.add(obj)
        session.flush()
        ev_map[item["id"]] = obj.id

    for item in snapshot["liens_evenements"]:
        session.add(
            EvenementChambre(
                hotel_id=hotel.id,
                evenement_id=ev_map[item["evenement_id"]],
                chambre_id=chambre_map[item["chambre_id"]],
            )
        )

    if not copier_reservations:
        return

    client_map: dict[int, int] = {}
    for item in snapshot["clients"]:
        obj = Client(
            hotel_id=hotel.id,
            nom=item["nom"],
            pays=item["pays"],
            telephone=item["telephone"],
            email=item["email"],
            adresse=item["adresse"],
            notes=item["notes"],
        )
        session.add(obj)
        session.flush()
        client_map[item["id"]] = obj.id

    resa_map: dict[int, int] = {}
    for item in snapshot["reservations"]:
        obj = Reservation(
            hotel_id=hotel.id,
            uuid=str(uuid4()),
            client_id=client_map.get(item["client_id"]) if item["client_id"] else None,
            rcode=None,
            statut=item["statut"],
            partenaire=item["partenaire"],
            numero_reservation_partenaire=item["numero_reservation_partenaire"],
            nom_occupant=item["nom_occupant"],
            telephone_occupant=item["telephone_occupant"],
            email_occupant=item["email_occupant"],
            heure_check_in=item.get("heure_check_in"),
            heure_check_out=item.get("heure_check_out"),
            date_facture=None,
            numero_facture=None,
            notes=item["notes"],
            notes_internes=item["notes_internes"],
            notes_informatiques=item["notes_informatiques"],
            notes_facturation=item["notes_facturation"],
            facturation=item["facturation"],
            annulee_le=(item["annulee_le"] + delta) if item.get("annulee_le") else None,
            motif_annulation=item.get("motif_annulation"),
        )
        session.add(obj)
        session.flush()
        resa_map[item["id"]] = obj.id

    sejour_map: dict[int, int] = {}
    for item in snapshot["sejours"]:
        obj = Sejour(
            hotel_id=hotel.id,
            reservation_id=resa_map[item["reservation_id"]],
            chambre_id=chambre_map[item["chambre_id"]],
            type_chambre_id=type_map.get(item["type_chambre_id"]) if item["type_chambre_id"] else None,
            date_debut=item["date_debut"] + delta,
            date_fin=item["date_fin"] + delta,
            nom_client=item["nom_client"],
            adultes=item["adultes"],
            enfants=item["enfants"],
            prix_nuit_centimes=item["prix_nuit_centimes"],
            montant_total_centimes=item["montant_total_centimes"],
            arrive=item["arrive"],
        )
        session.add(obj)
        session.flush()
        sejour_map[item["id"]] = obj.id

    for item in snapshot["liens_etiquettes"]:
        session.add(
            SejourEtiquette(
                hotel_id=hotel.id,
                sejour_id=sejour_map[item["sejour_id"]],
                etiquette_id=etiq_map[item["etiquette_id"]],
            )
        )

    staxe_map: dict[int, int] = {}
    for item in snapshot["sejour_taxes_sejour"]:
        obj = SejourTaxeSejour(
            hotel_id=hotel.id,
            sejour_id=sejour_map[item["sejour_id"]],
            taxe_sejour_id=taxe_map.get(item["taxe_sejour_id"]) if item["taxe_sejour_id"] else None,
            libelle=item["libelle"],
            prix_unitaire_centimes=item["prix_unitaire_centimes"],
            mode_calcul=item["mode_calcul"],
            quantite_par_nuit=item["quantite_par_nuit"],
            quantite=item["quantite"],
            statut_collecte=item["statut_collecte"],
            motif_exoneration=item["motif_exoneration"],
            synchronisee=item["synchronisee"],
            facture_id=None,
        )
        session.add(obj)
        session.flush()
        staxe_map[item["id"]] = obj.id

    for item in snapshot["sejour_taxe_sejour_dates"]:
        session.add(
            SejourTaxeSejourDate(
                hotel_id=hotel.id,
                sejour_taxe_sejour_id=staxe_map[item["sejour_taxe_sejour_id"]],
                date=item["date"] + delta,
            )
        )

    conso_map: dict[int, int] = {}
    for item in snapshot["consommations"]:
        obj = Consommation(
            hotel_id=hotel.id,
            reservation_id=resa_map[item["reservation_id"]],
            chambre_id=chambre_map.get(item["chambre_id"]) if item["chambre_id"] else None,
            importee_wubook=False,
            libelle=item["libelle"],
            quantite=item["quantite"],
            quantite_par_jour=item["quantite_par_jour"],
            prix_unitaire_centimes=item["prix_unitaire_centimes"],
            taux_tva_pour_mille=item["taux_tva_pour_mille"],
            date=item["date"],
        )
        session.add(obj)
        session.flush()
        conso_map[item["id"]] = obj.id

    for item in snapshot["conso_dates"]:
        session.add(
            ConsommationDate(
                hotel_id=hotel.id,
                consommation_id=conso_map[item["consommation_id"]],
                date=item["date"] + delta,
            )
        )

    for item in snapshot["reglements"]:
        session.add(
            Reglement(
                hotel_id=hotel.id,
                reservation_id=resa_map[item["reservation_id"]],
                mode=item["mode"],
                montant_centimes=item["montant_centimes"],
                date=item["date"],
            )
        )

    for item in snapshot["historiques"]:
        session.add(
            Historique(
                hotel_id=hotel.id,
                reservation_id=resa_map.get(item["reservation_id"]) if item["reservation_id"] else None,
                user_id=user_map.get(item["user_id"], admin_id) if item["user_id"] is not None else None,
                cle_api_id=None,
                auteur_api=item.get("auteur_api"),
                description=item["description"],
                date=item["date"],
            )
        )


def creer_hotel_avec_admin(
    *,
    nom: str,
    slug: str,
    admin_email: str,
    admin_nom: str,
    admin_mot_de_passe: str | None = None,
    admin_password_hash: str | None = None,
    timezone: str = "Europe/Paris",
    devise: str = "EUR",
    taxe_sejour_centimes: int = 200,
    template_hotel_id: int | None = None,
    copier_catalogue: bool = True,
    copier_reservations: bool = True,
    copier_utilisateurs: bool = True,
    mot_de_passe_employes: str | None = None,
    est_template: bool = False,
    mot_de_passe_super_admin: str | None = None,
    verifier_droits: bool = True,
    copier_storage: bool = True,
) -> ResultatCreationHotel:
    super_admin_id: int | None = None
    if verifier_droits:
        super_admin = _exiger_super_admin(mot_de_passe=mot_de_passe_super_admin)
        super_admin_id = super_admin.id

    nom_propre = (nom or "").strip()
    if not nom_propre:
        raise ErreurAdministration("Le nom de l'hôtel est obligatoire.")
    slug_propre = _valider_slug(slug)
    if (admin_mot_de_passe is None) == (admin_password_hash is None):
        raise ErreurAdministration("Fournissez exactement un des paramètres admin_mot_de_passe ou admin_password_hash.")
    if admin_mot_de_passe is not None:
        email_propre, admin_nom_propre = _valider_infos_utilisateur(admin_email, admin_nom, admin_mot_de_passe)
    else:
        assert admin_password_hash is not None
        if not admin_password_hash.strip():
            raise ErreurAdministration("Le hash du mot de passe administrateur est invalide.")
        email_propre, admin_nom_propre = _valider_identite_utilisateur(admin_email, admin_nom)
    if taxe_sejour_centimes < 0:
        raise ErreurAdministration("La taxe de séjour ne peut pas être négative.")
    if mot_de_passe_employes is not None and len(mot_de_passe_employes) < MIN_PASSWORD_LENGTH:
        raise ErreurAdministration(
            f"Le mot de passe des employés copiés doit contenir au moins {MIN_PASSWORD_LENGTH} caractères."
        )

    snapshot = (
        _lire_instantane_template(template_hotel_id, copier_storage=copier_storage)
        if template_hotel_id is not None
        else None
    )

    employes_crees: list[EmployeCree] = []
    with get_session_globale() as session:
        if session.exec(select(Hotel.id).where(Hotel.slug == slug_propre)).first() is not None:
            raise ErreurAdministration(f"Un hôtel existe déjà avec le slug « {slug_propre} ».")
        if session.exec(select(User.id).where(User.email == email_propre)).first() is not None:
            raise ErreurAdministration(f"Un compte existe déjà avec l'email « {email_propre} ».")

        hotel = Hotel(
            slug=slug_propre,
            nom=nom_propre,
            actif=True,
            est_template=est_template,
            date_reference_template=date.today() if est_template else None,
            timezone=(timezone or "Europe/Paris").strip() or "Europe/Paris",
            devise=(devise or "EUR").strip().upper()[:3] or "EUR",
            taxe_sejour_centimes=taxe_sejour_centimes,
        )
        session.add(hotel)
        session.flush()

        password_hash_admin = (
            hash_password(admin_mot_de_passe) if admin_mot_de_passe is not None else admin_password_hash
        )
        assert password_hash_admin is not None
        admin = User(
            email=email_propre,
            nom=admin_nom_propre,
            password_hash=password_hash_admin,
            actif=True,
            est_super_admin=False,
        )
        session.add(admin)
        session.flush()

        session.add(UtilisateurHotel(user_id=admin.id, hotel_id=hotel.id, est_admin=True, actif=True))
        if est_template and super_admin_id is not None and super_admin_id != admin.id:
            session.add(UtilisateurHotel(user_id=super_admin_id, hotel_id=hotel.id, est_admin=True, actif=True))

        user_map: dict[int, int] = {}
        if snapshot is not None:
            if copier_utilisateurs:
                for idx, emp in enumerate(snapshot["employes"], 1):
                    local = emp["email"].split("@", 1)[0]
                    candidat = normalize_email(f"{local}@{slug_propre}.exemple.local")
                    if candidat == email_propre or session.exec(select(User.id).where(User.email == candidat)).first():
                        candidat = normalize_email(f"{local}-{idx}@{slug_propre}.exemple.local")
                    mdp = mot_de_passe_employes or secrets.token_urlsafe(10)
                    u_emp = User(email=candidat, nom=emp["nom"], password_hash=hash_password(mdp), actif=True)
                    session.add(u_emp)
                    session.flush()
                    session.add(UtilisateurHotel(user_id=u_emp.id, hotel_id=hotel.id, est_admin=False, actif=True))
                    user_map[emp["id"]] = u_emp.id
                    employes_crees.append(EmployeCree(nom=emp["nom"], email=candidat, mot_de_passe=mdp))

            _cloner_donnees_template(
                session,
                hotel=hotel,
                admin_id=admin.id,
                snapshot=snapshot,
                copier_catalogue=copier_catalogue,
                copier_reservations=copier_reservations,
                user_map=user_map,
            )
        else:
            _activer_rls_dans_session(session, hotel.id)
            initialiser_donnees_hotel(session, hotel.id)
            session.flush()
            identite = session.get(IdentiteFacturation, hotel.id)
            if identite is not None:
                identite.nom_commercial = hotel.nom
                identite.denomination = hotel.nom
                session.add(identite)

        session.commit()
        session.refresh(hotel)
        session.refresh(admin)
        session.expunge(hotel)
        session.expunge(admin)

    if snapshot is not None and copier_catalogue and copier_storage and snapshot["modeles_odt"]:
        try:
            stockage = obtenir_stockage()
            for nom_fichier, contenu in snapshot["modeles_odt"].items():
                stockage.ecrire(
                    f"hotels/{hotel.uuid}/modeles/{nom_fichier}",
                    contenu,
                    content_type="application/vnd.oasis.opendocument.text",
                )
        except ErreurStockage:
            pass

    return ResultatCreationHotel(hotel=hotel, admin=admin, employes_crees=tuple(employes_crees))


def initialiser_hotel_template(
    super_admin_id: int | None = None,
    *,
    slug: str = "template",
    nom: str = "Hôtel Modèle",
    mot_de_passe_employes: str = "modele-reception",
    copier_storage: bool = True,
) -> Hotel:
    del copier_storage
    slug_propre = _valider_slug(slug)
    aujourd_hui = date.today()

    with get_session_globale() as session:
        existant = session.exec(select(Hotel).where(Hotel.est_template.is_(True))).first()
        if existant is None:
            existant = session.exec(select(Hotel).where(Hotel.slug == slug_propre)).first()
            if existant is not None:
                raise ErreurAdministration(f"Un hôtel non-template porte déjà le slug « {slug_propre} ».")
        if existant is not None:
            if super_admin_id is not None:
                adh = session.get(UtilisateurHotel, (super_admin_id, existant.id))
                if adh is None:
                    session.add(
                        UtilisateurHotel(user_id=super_admin_id, hotel_id=existant.id, est_admin=True, actif=True)
                    )
                elif not adh.actif or not adh.est_admin:
                    adh.actif = True
                    adh.est_admin = True
                    session.add(adh)
                session.commit()
            session.refresh(existant)
            session.expunge(existant)
            return existant

        hotel = Hotel(
            slug=slug_propre,
            nom=nom,
            actif=True,
            est_template=True,
            date_reference_template=aujourd_hui,
            timezone="Europe/Paris",
            devise="EUR",
            taxe_sejour_centimes=200,
        )
        session.add(hotel)
        session.flush()

        if super_admin_id is not None:
            session.add(UtilisateurHotel(user_id=super_admin_id, hotel_id=hotel.id, est_admin=True, actif=True))

        employes_ids: list[int] = []
        for prefixe, emp_nom in (("accueil.matin", "Accueil Matin"), ("accueil.soir", "Accueil Soir")):
            email_emp = normalize_email(f"{prefixe}@{slug_propre}.exemple.local")
            utilisateur = session.exec(select(User).where(User.email == email_emp)).first()
            if utilisateur is None:
                utilisateur = User(
                    email=email_emp,
                    nom=emp_nom,
                    password_hash=hash_password(mot_de_passe_employes),
                    actif=True,
                )
                session.add(utilisateur)
                session.flush()
            session.add(UtilisateurHotel(user_id=utilisateur.id, hotel_id=hotel.id, est_admin=False, actif=True))
            employes_ids.append(utilisateur.id)

        auteur_id = employes_ids[0] if employes_ids else super_admin_id

        _activer_rls_dans_session(session, hotel.id)
        initialiser_donnees_hotel(session, hotel.id)
        session.flush()

        identite = session.get(IdentiteFacturation, hotel.id)
        if identite is not None:
            identite.nom_commercial = nom
            identite.denomination = f"{nom} SAS"
            identite.forme_juridique = FormeJuridique.sas
            identite.capital_centimes = 1_000_000
            identite.adresse_siege = "1 quai du Port\n06130 Grasse"
            identite.siren = "123456789"
            identite.siret = "12345678900012"
            identite.immatriculation = "RCS Grasse"
            identite.numero_tva = "FR12123456789"
            identite.regime_tva = RegimeTVA.assujetti
            identite.taux_hebergement_pour_mille = 100
            identite.delai_paiement_jours = 0
            session.add(identite)

        occupations_def = {
            "SGL": OccupationChambre(hotel_id=hotel.id, nombre_personnes=1, type_lits="1 lit simple"),
            "DBL": OccupationChambre(hotel_id=hotel.id, nombre_personnes=2, type_lits="1 lit double"),
            "TWN": OccupationChambre(hotel_id=hotel.id, nombre_personnes=2, type_lits="2 lits simples"),
            "TRP": OccupationChambre(hotel_id=hotel.id, nombre_personnes=3, type_lits="1 double + 1 simple"),
            "FAM": OccupationChambre(hotel_id=hotel.id, nombre_personnes=4, type_lits="1 double + 2 simples"),
        }
        for occ in occupations_def.values():
            session.add(occ)
        session.flush()

        types_def = {
            "Single BB": TypeChambre(
                hotel_id=hotel.id, libelle="Single BB", nom_raccourci="SGL", prix_defaut=75.0, prix_mini=55.0
            ),
            "Double": TypeChambre(
                hotel_id=hotel.id, libelle="Double", nom_raccourci="DBL", prix_defaut=95.0, prix_mini=70.0
            ),
            "Twin": TypeChambre(
                hotel_id=hotel.id, libelle="Twin", nom_raccourci="TWN", prix_defaut=95.0, prix_mini=70.0
            ),
            "Triple": TypeChambre(
                hotel_id=hotel.id, libelle="Triple", nom_raccourci="TRP", prix_defaut=125.0, prix_mini=95.0
            ),
            "Familiale": TypeChambre(
                hotel_id=hotel.id, libelle="Familiale", nom_raccourci="FAM", prix_defaut=155.0, prix_mini=115.0
            ),
            "Suite": TypeChambre(
                hotel_id=hotel.id, libelle="Suite", nom_raccourci="STE", prix_defaut=210.0, prix_mini=160.0
            ),
        }
        for tc in types_def.values():
            session.add(tc)
        session.flush()

        chambres_config = {
            "101": ("Single BB", "SGL", True, 1),
            "102": ("Double", "DBL", True, 1),
            "103": ("Twin", "TWN", False, 1),
            "104": ("Double", "DBL", True, 1),
            "105": ("Triple", "TRP", True, 1),
            "106": ("Familiale", "FAM", False, 1),
            "201": ("Double", "DBL", True, 2),
            "202": ("Double", "DBL", True, 2),
            "203": ("Twin", "TWN", True, 2),
            "204": ("Suite", "DBL", False, 2),
            "205": ("Single BB", "SGL", True, 2),
            "206": ("Double", "DBL", True, 2),
            "406": ("Single BB", "SGL", True, 4),
        }
        chambres_obj: dict[str, Chambre] = {}
        for pos, (nom_ch, (type_nom, occ_code, prete, etage)) in enumerate(chambres_config.items(), 1):
            ch = Chambre(
                hotel_id=hotel.id,
                nom=nom_ch,
                position=pos,
                etage=etage,
                etat=EtatChambre.pret if prete else EtatChambre.non_pret,
                type_chambre_id=types_def[type_nom].id,
                occupation_chambre_id=occupations_def[occ_code].id,
            )
            session.add(ch)
            chambres_obj[nom_ch] = ch
        session.flush()

        produits_def = [
            Produit(
                hotel_id=hotel.id,
                nom="Petit-déjeuner",
                prix_unitaire_centimes=1400,
                taux_tva_pour_mille=100,
                recurrent=True,
                categorie=CategorieProduit.petit_dejeuner,
            ),
            Produit(
                hotel_id=hotel.id,
                nom="Parking",
                prix_unitaire_centimes=1000,
                taux_tva_pour_mille=200,
                recurrent=True,
                categorie=CategorieProduit.parking,
            ),
            Produit(
                hotel_id=hotel.id,
                nom="Animal",
                prix_unitaire_centimes=1200,
                taux_tva_pour_mille=100,
                recurrent=True,
                categorie=CategorieProduit.divers,
            ),
            Produit(
                hotel_id=hotel.id,
                nom="Bar : verre de rosé",
                prix_unitaire_centimes=650,
                taux_tva_pour_mille=200,
                recurrent=False,
                categorie=CategorieProduit.bar_restaurant,
            ),
            Produit(
                hotel_id=hotel.id,
                nom="Lit bébé",
                prix_unitaire_centimes=1500,
                taux_tva_pour_mille=100,
                recurrent=False,
                categorie=CategorieProduit.divers,
            ),
            Produit(
                hotel_id=hotel.id,
                nom="Boisson fraîche",
                prix_unitaire_centimes=450,
                taux_tva_pour_mille=55,
                recurrent=False,
                categorie=CategorieProduit.bar_restaurant,
            ),
        ]
        for prod in produits_def:
            session.add(prod)

        etiquettes_def = {
            "VIP": Etiquette(hotel_id=hotel.id, nom="VIP", couleur="#8b5cf6"),
            "Arrivée tardive": Etiquette(hotel_id=hotel.id, nom="Arrivée tardive", couleur="#f59e0b"),
            "Lit bébé": Etiquette(hotel_id=hotel.id, nom="Lit bébé", couleur="#10b981"),
            "À vérifier": Etiquette(hotel_id=hotel.id, nom="À vérifier", couleur="#ef4444"),
        }
        for etiq in etiquettes_def.values():
            session.add(etiq)
        session.flush()

        ev1 = Evenement(
            hotel_id=hotel.id,
            date_debut=aujourd_hui,
            date_fin=aujourd_hui + timedelta(days=2),
            importance=ImportanceEvenement.informative,
            note="Salon parfumerie en ville",
            toutes_chambres=True,
            bloquer_reservations=False,
        )
        ev2 = Evenement(
            hotel_id=hotel.id,
            date_debut=aujourd_hui + timedelta(days=4),
            date_fin=aujourd_hui + timedelta(days=4),
            importance=ImportanceEvenement.attention,
            note="Contrôle plomberie 10h-12h",
            toutes_chambres=False,
            bloquer_reservations=False,
        )
        session.add(ev1)
        session.add(ev2)
        session.flush()
        session.add(EvenementChambre(hotel_id=hotel.id, evenement_id=ev2.id, chambre_id=chambres_obj["103"].id))

        reservations_exemple = [
            {
                "client": ("LE CLOEREC", "France", "+33 6 12 34 56 78", "b.lecloerec@exemple.fr"),
                "partenaire": "Booking.com",
                "statut": StatutReservation.en_cours,
                "notes": "Arrivée 19h20 depuis la gare.",
                "sejours": [("406", -1, 2, 6882, 1, 0, True, [])],
                "consos": [("Petit-déjeuner", 1, 1400, True)],
                "reglements": [(ModeReglement.ota.value, 13764)],
            },
            {
                "client": ("MARTIN", "France", "+33 6 22 10 45 98", "paul.martin@exemple.fr"),
                "partenaire": "Direct",
                "statut": StatutReservation.en_cours,
                "sejours": [("101", -2, 3, 7500, 1, 0, True, [])],
                "consos": [("Bar : verre de rosé", 2, 650, False)],
                "reglements": [(ModeReglement.carte.value, 10000)],
            },
            {
                "client": ("ROSSI", "Italie", "+39 333 456 7890", "giulia.rossi@exemple.it"),
                "partenaire": "Booking.com",
                "statut": StatutReservation.confirmee,
                "notes": "Arrivée tardive vers 22h.",
                "sejours": [("102", 0, 2, 9500, 2, 0, False, ["Arrivée tardive"])],
                "reglements": [(ModeReglement.ota.value, 19000)],
            },
            {
                "client": ("SCHMIDT", "Allemagne", "+49 171 2345678", "j.schmidt@exemple.de"),
                "partenaire": "Expedia",
                "statut": StatutReservation.parti,
                "sejours": [("103", -3, 3, 9000, 2, 0, True, [])],
                "consos": [("Petit-déjeuner", 2, 1400, True)],
                "reglements": [(ModeReglement.carte.value, 36600)],
            },
            {
                "client": ("DUBOIS", "France", "+33 4 93 36 12 45", None),
                "partenaire": "Téléphone",
                "statut": StatutReservation.confirmee,
                "notes": "Habituée, préfère côté jardin.",
                "sejours": [("104", 1, 4, 9500, 2, 0, False, ["VIP"])],
            },
            {
                "client": ("SMITH", "Royaume-Uni", "+44 7700 900123", "oliver.smith@exemple.uk"),
                "partenaire": "Booking.com",
                "statut": StatutReservation.en_cours,
                "notes": "Lit bébé demandé.",
                "sejours": [("105", -1, 5, 12500, 2, 1, True, ["Lit bébé"])],
                "consos": [("Petit-déjeuner", 2, 1400, True)],
            },
            {
                "client": ("GARCÍA", "Espagne", "+34 612 345 678", "lucia.garcia@exemple.es"),
                "partenaire": "Expedia",
                "statut": StatutReservation.confirmee,
                "sejours": [("106", 2, 3, 15500, 2, 2, False, [])],
            },
            {
                "client": ("BERNARD", "France", "+33 6 45 78 12 03", "hugo.bernard@exemple.fr"),
                "partenaire": "Direct",
                "statut": StatutReservation.confirmee,
                "sejours": [("201", 0, 1, 9500, 1, 0, False, [])],
            },
            {
                "client": ("PETIT", "France", "+33 6 98 76 54 32", "camille.petit@exemple.fr"),
                "partenaire": "Site web",
                "statut": StatutReservation.parti,
                "sejours": [("202", -4, 2, 9500, 2, 0, True, [])],
                "reglements": [(ModeReglement.especes.value, 19800)],
            },
            {
                "client": ("MOREAU", "France", "+33 7 81 22 33 44", "lea.moreau@exemple.fr"),
                "partenaire": "Booking.com",
                "statut": StatutReservation.confirmee,
                "sejours": [("202", 3, 2, 9500, 2, 0, False, [])],
            },
            {
                "client": ("NGUYEN", "Viêt Nam", "+84 90 123 45 67", "minh.nguyen@exemple.com"),
                "partenaire": "Expedia",
                "statut": StatutReservation.en_cours,
                "facturation": "VIETCOM TRAVEL",
                "sejours": [("203", -1, 3, 9000, 2, 0, True, [])],
            },
            {
                "client": ("LAURENT", "Suisse", "+41 79 123 45 67", "s.laurent@exemple.ch"),
                "partenaire": "Téléphone",
                "statut": StatutReservation.option_devis,
                "sejours": [("204", 4, 3, 21000, 2, 0, False, ["VIP"])],
            },
            {
                "client": ("FONTAINE", "Belgique", "+32 470 12 34 56", "marc.fontaine@exemple.be"),
                "partenaire": "Direct",
                "statut": StatutReservation.confirmee,
                "notes": "Famille, deux chambres proches.",
                "sejours": [
                    ("205", 0, 3, 6882, 1, 0, False, []),
                    ("206", 0, 3, 9500, 2, 1, False, []),
                ],
            },
            {
                "client": ("KOWALSKA", "Pologne", "+48 501 234 567", "anna.kowalska@exemple.pl"),
                "partenaire": "Booking.com",
                "statut": StatutReservation.confirmee,
                "sejours": [("201", 2, 2, 9500, 2, 0, False, [])],
            },
            {
                "client": ("BLANC", "France", "+33 6 55 44 33 22", "julie.blanc@exemple.fr"),
                "partenaire": "Expedia",
                "statut": StatutReservation.annulee,
                "sejours": [("103", 1, 2, 9000, 2, 0, False, [])],
            },
        ]

        maintenant = datetime.now(UTC)
        for item in reservations_exemple:
            cl_nom, cl_pays, cl_tel, cl_email = item["client"]
            client = Client(
                hotel_id=hotel.id,
                nom=cl_nom,
                pays=cl_pays,
                telephone=cl_tel,
                email=cl_email,
                adresse="1 quai du Port, 06130 Grasse",
            )
            session.add(client)
            session.flush()
            resa = Reservation(
                hotel_id=hotel.id,
                client_id=client.id,
                statut=item["statut"],
                partenaire=item.get("partenaire"),
                notes=item.get("notes"),
                facturation=item.get("facturation"),
            )
            session.add(resa)
            session.flush()
            premier_sejour_info = None
            for ch_nom, decalage, nb_nuits, prix, adultes, enfants, arrive, tags in item["sejours"]:
                ch = chambres_obj[ch_nom]
                debut = aujourd_hui + timedelta(days=decalage)
                fin = debut + timedelta(days=nb_nuits)
                sej = Sejour(
                    hotel_id=hotel.id,
                    reservation_id=resa.id,
                    chambre_id=ch.id,
                    type_chambre_id=ch.type_chambre_id,
                    date_debut=debut,
                    date_fin=fin,
                    adultes=adultes,
                    enfants=enfants,
                    prix_nuit_centimes=prix,
                    arrive=arrive,
                )
                session.add(sej)
                session.flush()
                synchroniser_taxes_sejour_en_session(session, sej, nouveau=True)
                if premier_sejour_info is None:
                    premier_sejour_info = (ch.id, debut, nb_nuits)
                for tag_nom in tags:
                    session.add(
                        SejourEtiquette(
                            hotel_id=hotel.id,
                            sejour_id=sej.id,
                            etiquette_id=etiquettes_def[tag_nom].id,
                        )
                    )
            for lib, qte, prix_u, rec in item.get("consos", []):
                if rec and premier_sejour_info is not None:
                    ch_id, debut_s, nb_n = premier_sejour_info
                    conso = Consommation(
                        hotel_id=hotel.id,
                        reservation_id=resa.id,
                        chambre_id=ch_id,
                        libelle=lib,
                        quantite=qte * nb_n,
                        quantite_par_jour=qte,
                        prix_unitaire_centimes=prix_u,
                        taux_tva_pour_mille=100,
                    )
                    session.add(conso)
                    session.flush()
                    for offset in range(nb_n):
                        session.add(
                            ConsommationDate(
                                hotel_id=hotel.id,
                                consommation_id=conso.id,
                                date=debut_s + timedelta(days=offset),
                            )
                        )
                else:
                    session.add(
                        Consommation(
                            hotel_id=hotel.id,
                            reservation_id=resa.id,
                            libelle=lib,
                            quantite=qte,
                            prix_unitaire_centimes=prix_u,
                            taux_tva_pour_mille=200,
                        )
                    )
            for mode_code, montant in item.get("reglements", []):
                session.add(
                    Reglement(
                        hotel_id=hotel.id,
                        reservation_id=resa.id,
                        mode=mode_code,
                        montant_centimes=montant,
                    )
                )
            session.add(
                Historique(
                    hotel_id=hotel.id,
                    reservation_id=resa.id,
                    user_id=auteur_id,
                    description="Réservation créée (modèle)",
                    date=maintenant,
                )
            )

        session.commit()
        session.refresh(hotel)
        session.expunge(hotel)
        return hotel
