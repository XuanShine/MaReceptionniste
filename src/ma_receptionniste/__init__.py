import logging
import os
from contextlib import suppress

from fastapi.responses import JSONResponse
from nicegui import app, ui

from ma_receptionniste.abonnements import (
    arreter_boucle_abonnements,
    demarrer_boucle_abonnements,
)
from ma_receptionniste.analyses.previsions import arreter_snapshots_otb_auto, demarrer_snapshots_otb_auto
from ma_receptionniste.api import enregistrer_routes_api
from ma_receptionniste.auth import AuthMiddleware
from ma_receptionniste.cache_redis import arreter_ecoute_redis, demarrer_ecoute_redis, sante_redis
from ma_receptionniste.chiffrement import est_deploiement_serveur, valider_cle_chiffrement
from ma_receptionniste.db import sante_db
from ma_receptionniste.disponibilites_wubook import (
    arreter_sync_auto_disponibilites,
    demarrer_sync_auto_disponibilites,
)
from ma_receptionniste.email_hotel import (
    ConfigurationEmailHotelInvalide,
    valider_configuration_microsoft_oauth,
)
from ma_receptionniste.envoi_email import ErreurConfigurationEmail, valider_configuration_smtp
from ma_receptionniste.facturation_odt import sante_gotenberg
from ma_receptionniste.page_erreur import enregistrer_page_introuvable
from ma_receptionniste.paiements import enregistrer_routes_paiements_publiques
from ma_receptionniste.photos_types import enregistrer_routes_photos
from ma_receptionniste.stockage import obtenir_stockage
from ma_receptionniste.tarifs_wubook import (
    arreter_sync_auto_tarifs,
    demarrer_sync_auto_tarifs,
)
from ma_receptionniste.verification_reservations_internet import (
    arreter_verification_reservations_internet,
    demarrer_verification_reservations_internet,
)
from ma_receptionniste.whatsapp import enregistrer_routes_whatsapp

_LOGGER = logging.getLogger(__name__)

_SECRETS_DEFAUT = frozenset(
    {
        "",
        "dev-secret-a-changer-en-production",
        "dev-pin-secret-a-changer-en-production",
        "changeme",
        "secret",
    }
)


def valider_configuration_production() -> None:
    """Refuse de démarrer en production si un secret ou service critique manque."""
    if not est_deploiement_serveur():
        return

    erreurs: list[str] = []
    for nom in ("STORAGE_SECRET", "PIN_SECRET"):
        valeur = (os.environ.get(nom) or "").strip()
        if valeur in _SECRETS_DEFAUT or len(valeur) < 32:
            erreurs.append(f"{nom} doit être défini (au moins 32 caractères, hors valeur par défaut)")
    storage_secret = (os.environ.get("STORAGE_SECRET") or "").strip()
    pin_secret = (os.environ.get("PIN_SECRET") or "").strip()
    if storage_secret and storage_secret == pin_secret:
        erreurs.append("STORAGE_SECRET et PIN_SECRET doivent être différents")

    try:
        valider_cle_chiffrement()
    except RuntimeError as erreur:
        erreurs.append(str(erreur))

    db_url = (os.environ.get("DATABASE_URL") or "").strip()
    if not db_url.startswith(("postgresql://", "postgresql+psycopg://")):
        erreurs.append("DATABASE_URL doit pointer vers PostgreSQL (postgresql:// ou postgresql+psycopg://)")

    if not (os.environ.get("REDIS_URL") or "").strip():
        erreurs.append("REDIS_URL doit être défini")

    for nom in ("S3_ENDPOINT_URL", "S3_BUCKET", "S3_ACCESS_KEY_ID", "S3_SECRET_ACCESS_KEY"):
        if not (os.environ.get(nom) or "").strip():
            erreurs.append(f"{nom} doit être défini")

    try:
        config_smtp = valider_configuration_smtp()
    except ErreurConfigurationEmail as erreur:
        erreurs.append(str(erreur))
    else:
        if config_smtp is None:
            _LOGGER.warning(
                "SMTP_HOST non configuré : l'envoi d'e-mails de réinitialisation de mot de passe est désactivé."
            )

    try:
        valider_configuration_microsoft_oauth()
    except ConfigurationEmailHotelInvalide as erreur:
        erreurs.append(str(erreur))

    if erreurs:
        raise RuntimeError("Configuration de production invalide : " + " ; ".join(erreurs))


def _sante_stockage() -> bool:
    try:
        return obtenir_stockage().sante()
    except Exception:
        return False


def enregistrer_routes_sante() -> None:
    """Enregistre les sondes /healthz et /readyz de manière idempotente."""
    chemins = {getattr(route, "path", None) for route in app.routes}
    if "/healthz" not in chemins:

        @app.get("/healthz")
        def healthz() -> JSONResponse:
            return JSONResponse({"status": "ok"}, status_code=200)

    if "/readyz" not in chemins:

        @app.get("/readyz")
        def readyz() -> JSONResponse:
            services = {
                "postgres": sante_db(),
                "redis": sante_redis(),
                "s3": _sante_stockage(),
                "gotenberg": sante_gotenberg(),
            }
            ok = all(services.values())
            return JSONResponse(
                {"status": "ok" if ok else "degraded", "services": services},
                status_code=200 if ok else 503,
            )


enregistrer_routes_sante()
enregistrer_routes_api()
enregistrer_routes_paiements_publiques()
enregistrer_routes_whatsapp()
enregistrer_routes_photos()


def main(reload: bool = False) -> None:
    valider_configuration_production()
    redis_url = (os.environ.get("REDIS_URL") or "").strip()
    if redis_url:
        os.environ.setdefault("NICEGUI_REDIS_URL", redis_url)

    # Importer les pages enregistre leurs routes. Le faire ici, et non à l'import du paquet,
    # laisse la simulation de test de NiceGUI les réenregistrer après avoir vidé le routeur.
    from ma_receptionniste import pages  # noqa: F401
    from ma_receptionniste.pages.abonnement import enregistrer_routes_pdf_abonnement
    from ma_receptionniste.pages.analyses_communs import enregistrer_routes_analyses
    from ma_receptionniste.pages.composants.facture import enregistrer_routes_pdf
    from ma_receptionniste.pages.composants.logo import FAVICON_SVG
    from ma_receptionniste.pages.composants.releve import enregistrer_controle_evenements
    from ma_receptionniste.pages.email_admin import enregistrer_routes_email
    from ma_receptionniste.pages.parametres import enregistrer_routes_modeles
    from ma_receptionniste.pages.planning import _CSS_PLANNING, enregistrer_routes_planning
    from ma_receptionniste.pages.recettes import enregistrer_routes_recettes
    from ma_receptionniste.pages.theme import appliquer_theme

    appliquer_theme()
    ui.add_css(_CSS_PLANNING, shared=True)
    enregistrer_routes_sante()
    enregistrer_routes_pdf()
    enregistrer_routes_pdf_abonnement()
    enregistrer_routes_modeles()
    enregistrer_routes_email()
    enregistrer_routes_planning()
    enregistrer_routes_recettes()
    enregistrer_routes_analyses()
    enregistrer_routes_api()
    enregistrer_routes_paiements_publiques()
    enregistrer_routes_whatsapp()
    enregistrer_routes_photos()

    with suppress(Exception):
        app.on_startup(demarrer_ecoute_redis)
        app.on_shutdown(arreter_ecoute_redis)
    app.on_startup(demarrer_sync_auto_disponibilites)
    app.on_shutdown(arreter_sync_auto_disponibilites)
    app.on_startup(demarrer_sync_auto_tarifs)
    app.on_shutdown(arreter_sync_auto_tarifs)
    app.on_startup(demarrer_verification_reservations_internet)
    app.on_shutdown(arreter_verification_reservations_internet)
    app.on_startup(demarrer_snapshots_otb_auto)
    app.on_shutdown(arreter_snapshots_otb_auto)
    app.on_startup(demarrer_boucle_abonnements)
    app.on_shutdown(arreter_boucle_abonnements)
    app.add_middleware(AuthMiddleware)
    enregistrer_page_introuvable()
    enregistrer_controle_evenements()

    serveur = est_deploiement_serveur()
    ui_kwargs = {
        "title": "Ma Réceptionniste",
        "favicon": FAVICON_SVG,
        "language": "fr",
        "host": os.environ.get("HOST", "0.0.0.0"),
        "port": int(os.environ.get("PORT", "8080")),
        "storage_secret": os.environ.get("STORAGE_SECRET", "dev-secret-a-changer-en-production"),
        "session_middleware_kwargs": {
            "https_only": serveur,
            "same_site": "lax",
            "max_age": 14 * 86400,
        },
        "proxy_headers": True,
        "forwarded_allow_ips": os.environ.get("FORWARDED_ALLOW_IPS", "*"),
        "reload": reload,
        "show": False,
    }
    if serveur:
        ui_kwargs["gzip_middleware_factory"] = None
    ui.run(**ui_kwargs)
