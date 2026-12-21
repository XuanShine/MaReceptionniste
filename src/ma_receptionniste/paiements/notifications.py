"""Notifications temps réel des paiements clients et synthèse pour le tableau de bord."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, update
from sqlmodel import Session, select

from ma_receptionniste.auth import adhesion_utilisateur, current_user
from ma_receptionniste.cache_redis import publier_evenement_paiement
from ma_receptionniste.db import get_session
from ma_receptionniste.models import (
    Client,
    ConfigurationPaiement,
    LienPaiement,
    NotificationPaiement,
    Reservation,
    RoleNotificationPaiement,
    StatutLienPaiement,
    TypeNotificationPaiement,
)
from ma_receptionniste.paiements.service import (
    _STATUTS_PAYABLES,
    ResumeDemandeRemboursement,
    _norm_dt,
    _norm_statut_lien,
    _statut_effectif,
    enregistrer_ecoute_notification_paiement,
    lister_demandes_remboursement_en_attente,
)
from ma_receptionniste.tenant import exiger_hotel_id

_STATUTS_PAYABLES_VALEURS = tuple(s.value for s in _STATUTS_PAYABLES)
_STATUTS_PAYES_VALEURS = (
    StatutLienPaiement.paye.value,
    StatutLienPaiement.partiellement_rembourse.value,
    StatutLienPaiement.rembourse.value,
)
_DELAI_ALERTE_CAUTION_HEURES = 48


@dataclass(frozen=True)
class ResumeNotificationPaiement:
    id: int
    uuid: str
    type_notification: TypeNotificationPaiement
    destinataire_role: RoleNotificationPaiement
    reservation_id: int | None
    reservation_uuid: str | None
    client_nom: str | None
    lien_paiement_id: int | None
    demande_remboursement_id: int | None
    titre: str
    message: str
    montant_centimes: int | None
    cree_le: datetime
    lue_le: datetime | None
    est_lue: bool


@dataclass(frozen=True)
class ResumeDemandeRemboursementDashboard:
    demande: ResumeDemandeRemboursement
    reservation_uuid: str | None
    client_nom: str | None
    lien_motif: str | None


@dataclass(frozen=True)
class ResumeCautionDashboard:
    lien_id: int
    reservation_id: int
    reservation_uuid: str | None
    client_nom: str | None
    motif: str
    montant_centimes: int
    capture_expire_le: datetime | None
    expire_bientot: bool


@dataclass(frozen=True)
class ResumePaiementRecentDashboard:
    lien_id: int
    reservation_id: int
    reservation_uuid: str | None
    client_nom: str | None
    motif: str
    montant_centimes: int
    paye_le: datetime | None
    statut: StatutLienPaiement


@dataclass(frozen=True)
class SynthesePaiementsDashboard:
    a_configuration_active: bool
    nb_liens_en_attente: int
    montant_liens_en_attente_centimes: int
    nb_litiges_ouverts: int
    litiges_ouverts: tuple[ResumePaiementRecentDashboard, ...]
    cautions_a_capturer: tuple[ResumeCautionDashboard, ...]
    derniers_paiements: tuple[ResumePaiementRecentDashboard, ...]
    demandes_remboursement_en_attente: tuple[ResumeDemandeRemboursementDashboard, ...]
    est_visible: bool


def _norm_type_notif(valeur: TypeNotificationPaiement | str) -> TypeNotificationPaiement:
    return valeur if isinstance(valeur, TypeNotificationPaiement) else TypeNotificationPaiement(str(valeur))


def _norm_role_notif(valeur: RoleNotificationPaiement | str) -> RoleNotificationPaiement:
    return valeur if isinstance(valeur, RoleNotificationPaiement) else RoleNotificationPaiement(str(valeur))


def _resoudre_est_admin(est_admin: bool | None, hotel_id: int) -> bool:
    if est_admin is not None:
        return bool(est_admin)
    try:
        user = current_user()
    except RuntimeError:
        return False
    if user is None or user.id is None or not user.actif:
        return False
    adhesion = adhesion_utilisateur(user.id, hotel_id)
    return bool(adhesion is not None and adhesion.actif and adhesion.est_admin)


def _resoudre_user_id(user_id: int | None) -> int | None:
    if user_id is not None:
        return int(user_id)
    try:
        user = current_user()
    except RuntimeError:
        return None
    return int(user.id) if user is not None and user.id is not None else None


def _charger_infos_reservations(
    session: Session,
    reservation_ids: set[int],
) -> dict[int, tuple[str | None, str | None]]:
    if not reservation_ids:
        return {}
    lignes = session.exec(
        select(Reservation.id, Reservation.uuid, Reservation.nom_occupant, Client.nom)
        .outerjoin(Client, Client.id == Reservation.client_id)
        .where(Reservation.id.in_(reservation_ids))
    ).all()
    infos: dict[int, tuple[str | None, str | None]] = {}
    for res_id, res_uuid, nom_occ, nom_cli in lignes:
        if res_id is None:
            continue
        nom = (nom_occ or "").strip() or (nom_cli or "").strip() or None
        infos[int(res_id)] = (res_uuid, nom)
    return infos


def lister_notifications_paiement(
    *,
    non_lues_seulement: bool = False,
    limite: int = 30,
    est_admin: bool | None = None,
    hotel_id: int | None = None,
) -> list[ResumeNotificationPaiement]:
    """Liste les notifications de paiement visibles par le rôle courant sous RLS."""
    hid = exiger_hotel_id() if hotel_id is None else int(hotel_id)
    admin = _resoudre_est_admin(est_admin, hid)
    limite_bornee = max(1, min(int(limite), 100))

    with get_session(hid) as session:
        requete = select(NotificationPaiement)
        if not admin:
            requete = requete.where(
                NotificationPaiement.destinataire_role == RoleNotificationPaiement.tous.value
            )
        if non_lues_seulement:
            requete = requete.where(NotificationPaiement.lue_le.is_(None))
        notifs = list(
            session.exec(
                requete.order_by(NotificationPaiement.cree_le.desc(), NotificationPaiement.id.desc()).limit(
                    limite_bornee
                )
            ).all()
        )
        res_ids = {int(n.reservation_id) for n in notifs if n.reservation_id is not None}
        infos_res = _charger_infos_reservations(session, res_ids)

    resultat: list[ResumeNotificationPaiement] = []
    for n in notifs:
        if n.id is None:
            continue
        res_uuid, client_nom = (
            infos_res.get(n.reservation_id, (None, None)) if n.reservation_id is not None else (None, None)
        )
        lue_le = _norm_dt(n.lue_le)
        resultat.append(
            ResumeNotificationPaiement(
                id=n.id,
                uuid=n.uuid,
                type_notification=_norm_type_notif(n.type_notification),
                destinataire_role=_norm_role_notif(n.destinataire_role),
                reservation_id=n.reservation_id,
                reservation_uuid=res_uuid,
                client_nom=client_nom,
                lien_paiement_id=n.lien_paiement_id,
                demande_remboursement_id=n.demande_remboursement_id,
                titre=n.titre,
                message=n.message,
                montant_centimes=n.montant_centimes,
                cree_le=_norm_dt(n.cree_le) or datetime.now(UTC),
                lue_le=lue_le,
                est_lue=lue_le is not None,
            )
        )
    return resultat


def compter_notifications_non_lues(
    *,
    est_admin: bool | None = None,
    hotel_id: int | None = None,
) -> int:
    """Compte les notifications de paiement non lues visibles par le rôle courant."""
    hid = exiger_hotel_id() if hotel_id is None else int(hotel_id)
    admin = _resoudre_est_admin(est_admin, hid)

    with get_session(hid) as session:
        requete = select(func.count(NotificationPaiement.id)).where(NotificationPaiement.lue_le.is_(None))
        if not admin:
            requete = requete.where(
                NotificationPaiement.destinataire_role == RoleNotificationPaiement.tous.value
            )
        total = session.exec(requete).one()
        return int(total or 0)


def marquer_notification_lue(
    notification_id: int,
    *,
    user_id: int | None = None,
    est_admin: bool | None = None,
    hotel_id: int | None = None,
) -> bool:
    """Marque une notification comme lue si le rôle courant est autorisé à la consulter."""
    hid = exiger_hotel_id() if hotel_id is None else int(hotel_id)
    admin = _resoudre_est_admin(est_admin, hid)
    uid = _resoudre_user_id(user_id)

    with get_session(hid) as session:
        notif = session.get(NotificationPaiement, notification_id)
        if notif is None:
            return False
        if _norm_role_notif(notif.destinataire_role) == RoleNotificationPaiement.admin and not admin:
            return False
        if notif.lue_le is None:
            notif.lue_le = datetime.now(UTC)
            notif.lue_par_user_id = uid
            session.add(notif)
            session.commit()
        return True


def marquer_toutes_notifications_lues(
    *,
    user_id: int | None = None,
    est_admin: bool | None = None,
    hotel_id: int | None = None,
) -> int:
    """Marque comme lues toutes les notifications visibles par le rôle courant."""
    hid = exiger_hotel_id() if hotel_id is None else int(hotel_id)
    admin = _resoudre_est_admin(est_admin, hid)
    uid = _resoudre_user_id(user_id)
    maintenant = datetime.now(UTC)

    with get_session(hid) as session:
        requete = (
            update(NotificationPaiement)
            .where(NotificationPaiement.lue_le.is_(None))
            .values(lue_le=maintenant, lue_par_user_id=uid)
        )
        if not admin:
            requete = requete.where(
                NotificationPaiement.destinataire_role == RoleNotificationPaiement.tous.value
            )
        resultat = session.execute(requete)
        session.commit()
        return int(resultat.rowcount or 0)


def charger_synthese_paiements_dashboard(
    *,
    est_admin: bool | None = None,
    hotel_id: int | None = None,
    limite_recents: int = 5,
) -> SynthesePaiementsDashboard:
    """Agrège les indicateurs paiements en ligne et la file de remboursements pour /dashboard."""
    hid = exiger_hotel_id() if hotel_id is None else int(hotel_id)
    admin = _resoudre_est_admin(est_admin, hid)
    maintenant = datetime.now(UTC)
    seuil_caution = maintenant + timedelta(hours=_DELAI_ALERTE_CAUTION_HEURES)
    limite = max(1, min(int(limite_recents), 20))

    demandes_attente = lister_demandes_remboursement_en_attente(hotel_id=hid) if admin else []

    with get_session(hid) as session:
        a_config = (
            session.exec(
                select(ConfigurationPaiement.id).where(ConfigurationPaiement.actif.is_(True)).limit(1)
            ).first()
            is not None
        )
        liens_actifs = list(
            session.exec(
                select(LienPaiement).where(
                    LienPaiement.statut.in_(
                        (
                            *_STATUTS_PAYABLES_VALEURS,
                            StatutLienPaiement.autorise.value,
                            StatutLienPaiement.conteste.value,
                        )
                    )
                )
            ).all()
        )
        liens_recents = list(
            session.exec(
                select(LienPaiement)
                .where(
                    LienPaiement.statut.in_(_STATUTS_PAYES_VALEURS),
                    LienPaiement.paye_le.is_not(None),
                )
                .order_by(LienPaiement.paye_le.desc(), LienPaiement.id.desc())
                .limit(limite)
            ).all()
        )

        lien_ids_demandes = {d.lien_paiement_id for d in demandes_attente}
        motifs_liens: dict[int, str] = {}
        if lien_ids_demandes:
            motifs_liens = {
                int(lid): motif
                for lid, motif in session.exec(
                    select(LienPaiement.id, LienPaiement.motif).where(LienPaiement.id.in_(lien_ids_demandes))
                ).all()
                if lid is not None
            }

        res_ids: set[int] = set()
        for l_obj in liens_actifs:
            res_ids.add(l_obj.reservation_id)
        for l_obj in liens_recents:
            res_ids.add(l_obj.reservation_id)
        for d in demandes_attente:
            res_ids.add(d.reservation_id)
        infos_res = _charger_infos_reservations(session, res_ids)

    nb_en_attente = 0
    montant_en_attente = 0
    cautions_raw: list[LienPaiement] = []
    litiges_raw: list[LienPaiement] = []

    for lien in liens_actifs:
        statut_eff = _statut_effectif(lien, maintenant)
        if statut_eff in _STATUTS_PAYABLES:
            nb_en_attente += 1
            montant_en_attente += int(lien.montant_demande_centimes)
        elif statut_eff == StatutLienPaiement.autorise:
            cautions_raw.append(lien)
        elif statut_eff == StatutLienPaiement.conteste:
            litiges_raw.append(lien)

    cautions_raw.sort(
        key=lambda l_obj: (
            _norm_dt(l_obj.psp_capture_expire_le) is None,
            _norm_dt(l_obj.psp_capture_expire_le) or datetime.max.replace(tzinfo=UTC),
            l_obj.id or 0,
        )
    )
    litiges_raw.sort(
        key=lambda l_obj: _norm_dt(l_obj.paye_le) or _norm_dt(l_obj.cree_le) or datetime.min.replace(tzinfo=UTC),
        reverse=True,
    )

    cautions: list[ResumeCautionDashboard] = []
    for lien in cautions_raw:
        if lien.id is None:
            continue
        exp = _norm_dt(lien.psp_capture_expire_le)
        res_uuid, client_nom = infos_res.get(lien.reservation_id, (None, None))
        cautions.append(
            ResumeCautionDashboard(
                lien_id=lien.id,
                reservation_id=lien.reservation_id,
                reservation_uuid=res_uuid,
                client_nom=client_nom,
                motif=lien.motif,
                montant_centimes=int(lien.montant_demande_centimes),
                capture_expire_le=exp,
                expire_bientot=bool(exp is not None and exp <= seuil_caution),
            )
        )

    def _vers_resume_recent(lien: LienPaiement) -> ResumePaiementRecentDashboard:
        res_uuid, client_nom = infos_res.get(lien.reservation_id, (None, None))
        montant = int(lien.montant_encaisse_centimes or lien.montant_demande_centimes)
        return ResumePaiementRecentDashboard(
            lien_id=lien.id or 0,
            reservation_id=lien.reservation_id,
            reservation_uuid=res_uuid,
            client_nom=client_nom,
            motif=lien.motif,
            montant_centimes=montant,
            paye_le=_norm_dt(lien.paye_le),
            statut=_norm_statut_lien(lien.statut),
        )

    litiges = tuple(_vers_resume_recent(l_obj) for l_obj in litiges_raw if l_obj.id is not None)
    recents = tuple(_vers_resume_recent(l_obj) for l_obj in liens_recents if l_obj.id is not None)
    demandes_dash = tuple(
        ResumeDemandeRemboursementDashboard(
            demande=d,
            reservation_uuid=infos_res.get(d.reservation_id, (None, None))[0],
            client_nom=infos_res.get(d.reservation_id, (None, None))[1],
            lien_motif=motifs_liens.get(d.lien_paiement_id),
        )
        for d in demandes_attente
    )

    est_visible = bool(
        a_config
        or nb_en_attente
        or litiges
        or cautions
        or recents
        or demandes_dash
    )
    return SynthesePaiementsDashboard(
        a_configuration_active=a_config,
        nb_liens_en_attente=nb_en_attente,
        montant_liens_en_attente_centimes=montant_en_attente,
        nb_litiges_ouverts=len(litiges),
        litiges_ouverts=litiges,
        cautions_a_capturer=tuple(cautions),
        derniers_paiements=recents,
        demandes_remboursement_en_attente=demandes_dash,
        est_visible=est_visible,
    )


def _diffuser_notification_creee(hotel_id: int, notif: NotificationPaiement) -> None:
    type_notif = _norm_type_notif(notif.type_notification)
    role_notif = _norm_role_notif(notif.destinataire_role)
    cree_le = _norm_dt(notif.cree_le) or datetime.now(UTC)
    payload: dict[str, Any] = {
        "id": notif.id,
        "uuid": notif.uuid,
        "type_notification": type_notif.value,
        "destinataire_role": role_notif.value,
        "reservation_id": notif.reservation_id,
        "lien_paiement_id": notif.lien_paiement_id,
        "demande_remboursement_id": notif.demande_remboursement_id,
        "titre": notif.titre,
        "message": notif.message,
        "montant_centimes": notif.montant_centimes,
        "cree_le": cree_le.isoformat(),
    }
    publier_evenement_paiement(hotel_id, payload)


enregistrer_ecoute_notification_paiement(_diffuser_notification_creee)
