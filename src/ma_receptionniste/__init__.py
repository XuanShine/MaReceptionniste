import os

from nicegui import app, ui

from ma_receptionniste.auth import AuthMiddleware
from ma_receptionniste.db import create_db_and_tables
from ma_receptionniste.disponibilites_wubook import (
    arreter_sync_auto_disponibilites,
    demarrer_sync_auto_disponibilites,
)


def main(reload: bool = False) -> None:
    # Importer les pages enregistre leurs routes. Le faire ici, et non à l'import du paquet,
    # laisse la simulation de test de NiceGUI les réenregistrer après avoir vidé le routeur.
    from ma_receptionniste import pages  # noqa: F401
    from ma_receptionniste.pages.composants.releve import enregistrer_controle_evenements
    from ma_receptionniste.pages.theme import appliquer_theme

    appliquer_theme()
    app.on_startup(create_db_and_tables)
    app.on_startup(demarrer_sync_auto_disponibilites)
    app.on_shutdown(arreter_sync_auto_disponibilites)
    app.add_middleware(AuthMiddleware)
    enregistrer_controle_evenements()
    ui.run(
        title="Ma Réceptionniste",
        language="fr",
        host=os.environ.get("HOST", "0.0.0.0"),
        port=int(os.environ.get("PORT", "8080")),
        storage_secret=os.environ.get("STORAGE_SECRET", "dev-secret-a-changer-en-production"),
        reload=reload,
        show=False,
    )
