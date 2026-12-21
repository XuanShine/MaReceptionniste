"""Administration multi-tenant des configurations de prestataires de paiement (PSP)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select, update

from ma_receptionniste.auth import adhesion_utilisateur, current_user
from ma_receptionniste.chiffrement import (
    chiffrer_secret,
    dechiffrer_secret,
    est_staging,
)
from ma_receptionniste.db import get_session, get_session_globale
from ma_receptionniste.envoi_email import ErreurConfigurationEmail, url_publique_application
from ma_receptionniste.erreurs_pg import est_violation_unicite
from ma_receptionniste.models import (
    ConfigurationPaiement,
    FournisseurPaiement,
    Hotel,
    LienPaiement,
    ModeEnvironnementPaiement,
    ModePaiement,
    User,
)
from ma_receptionniste.paiements.base import (
    AccesPaiementAdminRefuse,
    ConfigurationPaiementInvalide,
    IdentifiantsPSP,
    ResultatTestConnexionPSP,
    obtenir_adaptateur,
)
from ma_receptionniste.tenant import exiger_hotel_id

_LONGUEUR_MAX_NOM = 120
_LONGUEUR_MAX_ERREUR = 500


@dataclass(frozen=True)
class ResumeConfigurationPaiement:
    id: int
    uuid: str
    fournisseur: FournisseurPaiement
    nom: str
    mode_environnement: ModeEnvironnementPaiement
    actif: bool
    par_defaut: bool
    mode_paiement_code: str
    mode_paiement_libelle: str
    cle_publique: str | None
    cle_secrete_apercu: str | None
    webhook_secret_configure: bool
    url_webhook: str | None
    options: dict[str, Any]
    cree_par_nom: str | None
    cree_le: datetime
    modifie_le: datetime
    dernier_test_le: datetime | None
    dernier_webhook_le: datetime | None
    derniere_erreur: str | None


@dataclass(frozen=True)
class ResumeConfigurationPublique:
    id: int
    uuid: str
    fournisseur: FournisseurPaiement
    nom: str
    mode_environnement: ModeEnvironnementPaiement
    par_defaut: bool
    mode_paiement_code: str


def _tronquer_erreur(message: str) -> str:
    propre = " ".join((message or "").splitlines()).strip()
    if len(propre) <= _LONGUEUR_MAX_ERREUR:
        return propre
    return propre[: _LONGUEUR_MAX_ERREUR - 1] + "…"


def _normaliser_datetime_utc(valeur: datetime | None) -> datetime | None:
    if valeur is None:
        return None
    if valeur.tzinfo is None:
        return valeur.replace(tzinfo=UTC)
    return valeur.astimezone(UTC)


def _exiger_admin_hotel() -> tuple[User, int]:
    user = current_user()
    if user is None or user.id is None or not user.actif:
        raise AccesPaiementAdminRefuse()
    hid = exiger_hotel_id()
    adhesion = adhesion_utilisateur(user.id, hid)
    if adhesion is None or not adhesion.actif or not adhesion.est_admin:
        raise AccesPaiementAdminRefuse()
    return user, hid


def _normaliser_nom(nom: str) -> tuple[str, str]:
    propre = " ".join((nom or "").split())
    if not propre:
        raise ConfigurationPaiementInvalide("Le nom de la configuration est obligatoire.")
    if len(propre) > _LONGUEUR_MAX_NOM:
        raise ConfigurationPaiementInvalide(
            f"Le nom de la configuration ne peut pas dépasser {_LONGUEUR_MAX_NOM} caractères."
        )
    return propre, propre.casefold()


def _normaliser_mode_env(mode: ModeEnvironnementPaiement | str) -> ModeEnvironnementPaiement:
    try:
        return mode if isinstance(mode, ModeEnvironnementPaiement) else ModeEnvironnementPaiement(mode)
    except ValueError as erreur:
        raise ConfigurationPaiementInvalide(f"Mode d’environnement invalide : {mode}") from erreur


def _normaliser_fournisseur(fournisseur: FournisseurPaiement | str) -> FournisseurPaiement:
    try:
        return fournisseur if isinstance(fournisseur, FournisseurPaiement) else FournisseurPaiement(fournisseur)
    except ValueError as erreur:
        raise ConfigurationPaiementInvalide(f"Fournisseur de paiement non pris en charge : {fournisseur}") from erreur


def _verifier_garde_fou_staging(mode_environnement: ModeEnvironnementPaiement) -> None:
    if est_staging() and mode_environnement == ModeEnvironnementPaiement.production:
        raise ConfigurationPaiementInvalide(
            "Le mode Production est interdit en environnement de pré-production (staging)."
        )


def _apercu_cle_secrete(cle_secrete: str) -> str:
    propre = (cle_secrete or "").strip()
    if len(propre) <= 12:
        return "…" + propre[-4:] if len(propre) >= 4 else "…"
    parties = propre.split("_", 2)
    if len(parties) == 3 and len(f"{parties[0]}_{parties[1]}_") <= 12:
        prefixe = f"{parties[0]}_{parties[1]}_"
    else:
        prefixe = propre[:8]
    return f"{prefixe}…{propre[-4:]}"


def _encoder_options(options: dict[str, Any] | None) -> str:
    if not options:
        return "{}"
    if not isinstance(options, dict):
        raise ConfigurationPaiementInvalide("Les options de configuration doivent être un dictionnaire.")
    try:
        return json.dumps(options, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError) as erreur:
        raise ConfigurationPaiementInvalide(
            "Les options de configuration ne sont pas sérialisables en JSON."
        ) from erreur


def _decoder_options(brut: str | None) -> dict[str, Any]:
    if not brut:
        return {}
    try:
        donnees = json.loads(brut)
    except ValueError:
        return {}
    return donnees if isinstance(donnees, dict) else {}


def construire_url_webhook(
    fournisseur: FournisseurPaiement | str,
    hotel_uuid: str,
    config_uuid: str,
) -> str | None:
    """Construit l'URL publique de webhook PSP pour une configuration donnée."""
    try:
        base = url_publique_application()
    except ErreurConfigurationEmail:
        return None
    fournisseur_norm = _normaliser_fournisseur(fournisseur)
    return f"{base}/webhooks/paiements/{fournisseur_norm.value}/{hotel_uuid}/{config_uuid}"


def charger_identifiants_psp(config: ConfigurationPaiement) -> IdentifiantsPSP:
    """Déchiffre les secrets d'une configuration PSP pour appel adaptateur."""
    cle_secrete = dechiffrer_secret(config.cle_secrete_chiffree)
    webhook_secret = dechiffrer_secret(config.webhook_secret_chiffre) if config.webhook_secret_chiffre else None
    return IdentifiantsPSP(
        fournisseur=_normaliser_fournisseur(config.fournisseur),
        mode_environnement=_normaliser_mode_env(config.mode_environnement),
        cle_secrete=cle_secrete,
        cle_publique=config.cle_publique,
        webhook_secret=webhook_secret or None,
        options=_decoder_options(config.options_json),
    )


def _exiger_mode_paiement_actif(session: Session, hotel_id: int, code: str) -> ModePaiement:
    propre = (code or "").strip()
    if not propre:
        raise ConfigurationPaiementInvalide("Le mode de paiement associé est obligatoire.")
    mode = session.get(ModePaiement, (hotel_id, propre))
    if mode is None:
        raise ConfigurationPaiementInvalide("Le mode de paiement associé est introuvable.")
    if not mode.actif:
        raise ConfigurationPaiementInvalide("Le mode de paiement associé est désactivé.")
    return mode


def _exiger_config(session: Session, config_id: int) -> ConfigurationPaiement:
    config = session.get(ConfigurationPaiement, config_id)
    if config is None:
        raise ConfigurationPaiementInvalide("Configuration de paiement introuvable.")
    return config


def _reinitialiser_defaut(session: Session, hotel_id: int, *, exclure_id: int | None = None) -> None:
    requete = (
        update(ConfigurationPaiement)
        .where(
            ConfigurationPaiement.hotel_id == hotel_id,
            ConfigurationPaiement.par_defaut.is_(True),
        )
        .values(par_defaut=False)
    )
    if exclure_id is not None:
        requete = requete.where(ConfigurationPaiement.id != exclure_id)
    session.execute(requete)
    session.flush()


def _promouvoir_autre_defaut(session: Session, hotel_id: int, *, exclure_id: int | None = None) -> None:
    requete = select(ConfigurationPaiement).where(
        ConfigurationPaiement.hotel_id == hotel_id,
        ConfigurationPaiement.actif.is_(True),
    )
    if exclure_id is not None:
        requete = requete.where(ConfigurationPaiement.id != exclure_id)
    candidate = session.exec(requete.order_by(ConfigurationPaiement.id.asc())).first()
    if candidate is not None:
        candidate.par_defaut = True
        session.add(candidate)


def _construire_resumes(
    session: Session,
    hotel_id: int,
    configs: list[ConfigurationPaiement],
) -> list[ResumeConfigurationPaiement]:
    if not configs:
        return []
    modes = {
        mode.code: mode.libelle
        for mode in session.exec(select(ModePaiement).where(ModePaiement.hotel_id == hotel_id)).all()
    }
    user_ids = {cfg.cree_par_user_id for cfg in configs if cfg.cree_par_user_id is not None}
    with get_session_globale() as session_g:
        hotel = session_g.get(Hotel, hotel_id)
        hotel_uuid = hotel.uuid if hotel is not None else ""
        noms_users: dict[int, str] = {}
        if user_ids:
            noms_users = {
                int(uid): nom
                for uid, nom in session_g.exec(select(User.id, User.nom).where(User.id.in_(user_ids))).all()
                if uid is not None
            }

    resumes: list[ResumeConfigurationPaiement] = []
    for cfg in configs:
        assert cfg.id is not None
        fournisseur_norm = _normaliser_fournisseur(cfg.fournisseur)
        mode_env_norm = _normaliser_mode_env(cfg.mode_environnement)
        url_webhook = construire_url_webhook(fournisseur_norm, hotel_uuid, cfg.uuid) if hotel_uuid else None
        resumes.append(
            ResumeConfigurationPaiement(
                id=cfg.id,
                uuid=cfg.uuid,
                fournisseur=fournisseur_norm,
                nom=cfg.nom,
                mode_environnement=mode_env_norm,
                actif=cfg.actif,
                par_defaut=cfg.par_defaut,
                mode_paiement_code=cfg.mode_paiement_code,
                mode_paiement_libelle=modes.get(cfg.mode_paiement_code, cfg.mode_paiement_code),
                cle_publique=cfg.cle_publique,
                cle_secrete_apercu=cfg.cle_secrete_apercu,
                webhook_secret_configure=bool((cfg.webhook_secret_chiffre or "").strip()),
                url_webhook=url_webhook,
                options=_decoder_options(cfg.options_json),
                cree_par_nom=noms_users.get(cfg.cree_par_user_id) if cfg.cree_par_user_id is not None else None,
                cree_le=_normaliser_datetime_utc(cfg.cree_le) or datetime.now(UTC),
                modifie_le=_normaliser_datetime_utc(cfg.modifie_le) or datetime.now(UTC),
                dernier_test_le=_normaliser_datetime_utc(cfg.dernier_test_le),
                dernier_webhook_le=_normaliser_datetime_utc(cfg.dernier_webhook_le),
                derniere_erreur=cfg.derniere_erreur,
            )
        )
    return resumes


def lister_configurations_paiement_admin() -> list[ResumeConfigurationPaiement]:
    """Liste toutes les configurations PSP de l'hôtel courant (réservé admin)."""
    _, hid = _exiger_admin_hotel()
    with get_session(hid) as session:
        configs = list(
            session.exec(
                select(ConfigurationPaiement).order_by(
                    ConfigurationPaiement.par_defaut.desc(),
                    ConfigurationPaiement.actif.desc(),
                    ConfigurationPaiement.nom.asc(),
                    ConfigurationPaiement.id.asc(),
                )
            ).all()
        )
        return _construire_resumes(session, hid, configs)


def lire_configuration_paiement_admin(config_id: int) -> ResumeConfigurationPaiement | None:
    """Lit une configuration PSP de l'hôtel courant (réservé admin)."""
    _, hid = _exiger_admin_hotel()
    with get_session(hid) as session:
        config = session.get(ConfigurationPaiement, config_id)
        if config is None:
            return None
        return _construire_resumes(session, hid, [config])[0]


def lister_configurations_actives(hotel_id: int | None = None) -> list[ResumeConfigurationPublique]:
    """Liste les configurations PSP actives (sans aucun secret) pour la réception ou l'API."""
    hid = exiger_hotel_id() if hotel_id is None else int(hotel_id)
    with get_session(hid) as session:
        configs = list(
            session.exec(
                select(ConfigurationPaiement)
                .where(ConfigurationPaiement.actif.is_(True))
                .order_by(
                    ConfigurationPaiement.par_defaut.desc(),
                    ConfigurationPaiement.nom.asc(),
                    ConfigurationPaiement.id.asc(),
                )
            ).all()
        )
        return [
            ResumeConfigurationPublique(
                id=cfg.id,
                uuid=cfg.uuid,
                fournisseur=_normaliser_fournisseur(cfg.fournisseur),
                nom=cfg.nom,
                mode_environnement=_normaliser_mode_env(cfg.mode_environnement),
                par_defaut=cfg.par_defaut,
                mode_paiement_code=cfg.mode_paiement_code,
            )
            for cfg in configs
            if cfg.id is not None
        ]


def creer_configuration_paiement(
    *,
    fournisseur: FournisseurPaiement | str,
    nom: str,
    mode_environnement: ModeEnvironnementPaiement | str,
    mode_paiement_code: str,
    cle_secrete: str,
    cle_publique: str | None = None,
    webhook_secret: str | None = None,
    actif: bool = True,
    par_defaut: bool = False,
    options: dict[str, Any] | None = None,
    tester_connexion: bool = True,
) -> ResumeConfigurationPaiement:
    """Crée une nouvelle configuration PSP chiffrée pour l'hôtel courant."""
    user, hid = _exiger_admin_hotel()
    fournisseur_norm = _normaliser_fournisseur(fournisseur)
    adaptateur = obtenir_adaptateur(fournisseur_norm)
    nom_propre, cle_nom = _normaliser_nom(nom)
    mode_env = _normaliser_mode_env(mode_environnement)
    _verifier_garde_fou_staging(mode_env)

    if par_defaut and not actif:
        raise ConfigurationPaiementInvalide("Une configuration inactive ne peut pas être définie par défaut.")

    secrete_propre = (cle_secrete or "").strip()
    publique_propre = (cle_publique or "").strip() or None
    webhook_propre = (webhook_secret or "").strip() or None
    adaptateur.valider_cles(
        mode_env,
        secrete_propre,
        cle_publique=publique_propre,
        webhook_secret=webhook_propre,
    )
    options_json = _encoder_options(options)
    options_dict = _decoder_options(options_json)

    with get_session(hid) as session:
        _exiger_mode_paiement_actif(session, hid, mode_paiement_code)
        doublon = session.exec(
            select(ConfigurationPaiement).where(
                ConfigurationPaiement.hotel_id == hid,
                ConfigurationPaiement.cle_nom == cle_nom,
            )
        ).first()
        if doublon is not None:
            raise ConfigurationPaiementInvalide("Une configuration porte déjà ce nom.")

    dernier_test_le: datetime | None = None
    if tester_connexion:
        identifiants = IdentifiantsPSP(
            fournisseur=fournisseur_norm,
            mode_environnement=mode_env,
            cle_secrete=secrete_propre,
            cle_publique=publique_propre,
            webhook_secret=webhook_propre,
            options=options_dict,
        )
        adaptateur.tester_connexion(identifiants)
        dernier_test_le = datetime.now(UTC)

    maintenant = datetime.now(UTC)
    with get_session(hid) as session:
        _exiger_mode_paiement_actif(session, hid, mode_paiement_code)
        a_defaut_existant = (
            session.exec(
                select(ConfigurationPaiement.id).where(
                    ConfigurationPaiement.hotel_id == hid,
                    ConfigurationPaiement.par_defaut.is_(True),
                )
            ).first()
            is not None
        )
        doit_etre_defaut = bool(actif and (par_defaut or not a_defaut_existant))
        if doit_etre_defaut and a_defaut_existant:
            _reinitialiser_defaut(session, hid)

        config = ConfigurationPaiement(
            hotel_id=hid,
            fournisseur=fournisseur_norm,
            nom=nom_propre,
            cle_nom=cle_nom,
            mode_environnement=mode_env,
            actif=actif,
            par_defaut=doit_etre_defaut,
            mode_paiement_code=mode_paiement_code.strip(),
            cle_publique=publique_propre,
            cle_secrete_chiffree=chiffrer_secret(secrete_propre),
            cle_secrete_apercu=_apercu_cle_secrete(secrete_propre),
            webhook_secret_chiffre=chiffrer_secret(webhook_propre) if webhook_propre else None,
            options_json=options_json,
            cree_par_user_id=user.id,
            cree_le=maintenant,
            modifie_le=maintenant,
            dernier_test_le=dernier_test_le,
            derniere_erreur=None,
        )
        session.add(config)
        try:
            session.commit()
        except IntegrityError as erreur:
            session.rollback()
            if est_violation_unicite(erreur):
                raise ConfigurationPaiementInvalide("Une configuration porte déjà ce nom.") from erreur
            raise
        session.refresh(config)
        return _construire_resumes(session, hid, [config])[0]


def modifier_configuration_paiement(
    config_id: int,
    *,
    nom: str | None = None,
    mode_environnement: ModeEnvironnementPaiement | str | None = None,
    mode_paiement_code: str | None = None,
    cle_secrete: str | None = None,
    cle_publique: str | None = None,
    webhook_secret: str | None = None,
    effacer_webhook_secret: bool = False,
    options: dict[str, Any] | None = None,
    tester_connexion: bool = True,
) -> ResumeConfigurationPaiement:
    """Met à jour une configuration PSP existante en conservant les secrets omis."""
    _, hid = _exiger_admin_hotel()
    with get_session(hid) as session:
        config = _exiger_config(session, config_id)
        fournisseur = _normaliser_fournisseur(config.fournisseur)
        adaptateur = obtenir_adaptateur(fournisseur)
        mode_env_actuel = _normaliser_mode_env(config.mode_environnement)

        nouveau_nom = config.nom
        nouvelle_cle_nom = config.cle_nom
        if nom is not None:
            nouveau_nom, nouvelle_cle_nom = _normaliser_nom(nom)
            if nouvelle_cle_nom != config.cle_nom:
                doublon = session.exec(
                    select(ConfigurationPaiement.id).where(
                        ConfigurationPaiement.hotel_id == hid,
                        ConfigurationPaiement.cle_nom == nouvelle_cle_nom,
                        ConfigurationPaiement.id != config.id,
                    )
                ).first()
                if doublon is not None:
                    raise ConfigurationPaiementInvalide("Une configuration porte déjà ce nom.")

        nouveau_mode_env = (
            mode_env_actuel if mode_environnement is None else _normaliser_mode_env(mode_environnement)
        )
        _verifier_garde_fou_staging(nouveau_mode_env)

        nouveau_mode_code = config.mode_paiement_code if mode_paiement_code is None else mode_paiement_code.strip()
        if mode_paiement_code is not None:
            _exiger_mode_paiement_actif(session, hid, nouveau_mode_code)

        mode_change = nouveau_mode_env != mode_env_actuel
        nouvelle_cle_secrete_fournie = bool(cle_secrete and cle_secrete.strip())
        cle_secrete_effective = (
            cle_secrete.strip() if nouvelle_cle_secrete_fournie else dechiffrer_secret(config.cle_secrete_chiffree)
        )

        cle_publique_changee = cle_publique is not None
        cle_publique_effective = (cle_publique.strip() or None) if cle_publique is not None else config.cle_publique

        nouveau_webhook_fourni = bool(webhook_secret and webhook_secret.strip())
        if effacer_webhook_secret:
            webhook_effectif: str | None = None
        elif nouveau_webhook_fourni:
            webhook_effectif = webhook_secret.strip()
        else:
            webhook_effectif = (
                dechiffrer_secret(config.webhook_secret_chiffre) if config.webhook_secret_chiffre else None
            )

        doit_revalider_cles = (
            mode_change
            or nouvelle_cle_secrete_fournie
            or cle_publique_changee
            or nouveau_webhook_fourni
            or effacer_webhook_secret
        )
        if doit_revalider_cles:
            adaptateur.valider_cles(
                nouveau_mode_env,
                cle_secrete_effective,
                cle_publique=cle_publique_effective,
                webhook_secret=webhook_effectif,
            )

        nouvel_options_json = config.options_json if options is None else _encoder_options(options)
        options_dict = _decoder_options(nouvel_options_json)

        doit_tester = tester_connexion and (mode_change or nouvelle_cle_secrete_fournie or cle_publique_changee)
        identifiants_test = IdentifiantsPSP(
            fournisseur=fournisseur,
            mode_environnement=nouveau_mode_env,
            cle_secrete=cle_secrete_effective,
            cle_publique=cle_publique_effective,
            webhook_secret=webhook_effectif,
            options=options_dict,
        )

    dernier_test_le: datetime | None = None
    if doit_tester:
        adaptateur.tester_connexion(identifiants_test)
        dernier_test_le = datetime.now(UTC)

    maintenant = datetime.now(UTC)
    with get_session(hid) as session:
        config = _exiger_config(session, config_id)
        if mode_paiement_code is not None:
            _exiger_mode_paiement_actif(session, hid, nouveau_mode_code)
        config.nom = nouveau_nom
        config.cle_nom = nouvelle_cle_nom
        config.mode_environnement = nouveau_mode_env
        config.mode_paiement_code = nouveau_mode_code
        config.cle_publique = cle_publique_effective
        if nouvelle_cle_secrete_fournie:
            config.cle_secrete_chiffree = chiffrer_secret(cle_secrete_effective)
            config.cle_secrete_apercu = _apercu_cle_secrete(cle_secrete_effective)
        if effacer_webhook_secret:
            config.webhook_secret_chiffre = None
        elif nouveau_webhook_fourni and webhook_effectif is not None:
            config.webhook_secret_chiffre = chiffrer_secret(webhook_effectif)
        config.options_json = nouvel_options_json
        config.modifie_le = maintenant
        if dernier_test_le is not None:
            config.dernier_test_le = dernier_test_le
            config.derniere_erreur = None
        session.add(config)
        try:
            session.commit()
        except IntegrityError as erreur:
            session.rollback()
            if est_violation_unicite(erreur):
                raise ConfigurationPaiementInvalide("Une configuration porte déjà ce nom.") from erreur
            raise
        session.refresh(config)
        return _construire_resumes(session, hid, [config])[0]


def definir_configuration_active(config_id: int, actif: bool) -> ResumeConfigurationPaiement:
    """Active ou désactive une configuration PSP en maintenant un défaut cohérent."""
    _, hid = _exiger_admin_hotel()
    with get_session(hid) as session:
        config = _exiger_config(session, config_id)
        etait_defaut = config.par_defaut
        config.actif = bool(actif)
        config.modifie_le = datetime.now(UTC)
        if not actif and etait_defaut:
            config.par_defaut = False
            session.add(config)
            session.flush()
            _promouvoir_autre_defaut(session, hid, exclure_id=config.id)
        elif actif:
            a_defaut = (
                session.exec(
                    select(ConfigurationPaiement.id).where(
                        ConfigurationPaiement.hotel_id == hid,
                        ConfigurationPaiement.par_defaut.is_(True),
                    )
                ).first()
                is not None
            )
            if not a_defaut:
                config.par_defaut = True
            session.add(config)
        else:
            session.add(config)
        session.commit()
        session.refresh(config)
        return _construire_resumes(session, hid, [config])[0]


def definir_configuration_par_defaut(config_id: int) -> ResumeConfigurationPaiement:
    """Définit une configuration PSP active comme configuration par défaut de l'hôtel."""
    _, hid = _exiger_admin_hotel()
    with get_session(hid) as session:
        config = _exiger_config(session, config_id)
        if not config.actif:
            raise ConfigurationPaiementInvalide("Une configuration inactive ne peut pas être définie par défaut.")
        if not config.par_defaut:
            _reinitialiser_defaut(session, hid, exclure_id=config.id)
            config.par_defaut = True
            config.modifie_le = datetime.now(UTC)
            session.add(config)
            session.commit()
            session.refresh(config)
        return _construire_resumes(session, hid, [config])[0]


def tester_configuration_paiement(config_id: int) -> ResultatTestConnexionPSP:
    """Teste la connexion d'une configuration PSP enregistrée et met à jour son état."""
    _, hid = _exiger_admin_hotel()
    with get_session(hid) as session:
        config = _exiger_config(session, config_id)
        fournisseur = config.fournisseur
        identifiants = charger_identifiants_psp(config)
    adaptateur = obtenir_adaptateur(fournisseur)
    maintenant = datetime.now(UTC)
    try:
        resultat = adaptateur.tester_connexion(identifiants)
    except Exception as erreur:
        with get_session(hid) as session:
            config = session.get(ConfigurationPaiement, config_id)
            if config is not None:
                config.dernier_test_le = maintenant
                config.derniere_erreur = _tronquer_erreur(str(erreur))
                session.add(config)
                session.commit()
        raise
    with get_session(hid) as session:
        config = session.get(ConfigurationPaiement, config_id)
        if config is not None:
            config.dernier_test_le = maintenant
            config.derniere_erreur = None
            session.add(config)
            session.commit()
    return resultat


def supprimer_configuration_paiement(config_id: int) -> None:
    """Supprime une configuration PSP inutilisée et promeut un nouveau défaut si besoin."""
    _, hid = _exiger_admin_hotel()
    with get_session(hid) as session:
        config = _exiger_config(session, config_id)
        utilisee = (
            session.exec(
                select(LienPaiement.id).where(LienPaiement.configuration_paiement_id == config_id).limit(1)
            ).first()
            is not None
        )
        if utilisee:
            raise ConfigurationPaiementInvalide(
                "Cette configuration est déjà utilisée par des liens de paiement. Désactivez-la plutôt."
            )
        etait_defaut = config.par_defaut
        session.delete(config)
        session.flush()
        if etait_defaut:
            _promouvoir_autre_defaut(session, hid)
        session.commit()
