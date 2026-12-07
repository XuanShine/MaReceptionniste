import asyncio

from nicegui import ui
from nicegui.testing import User
from sqlmodel import Session

from ma_receptionniste import auth


async def test_verrouille_pages_et_telechargements_puis_reprend(user: User, base, monkeypatch) -> None:
    maintenant = 1000.0
    monkeypatch.setattr(auth, "time", lambda: maintenant)
    with Session(base) as session:
        auth.register_user(session, "alice@example.com", "Alice", "mot-de-passe-alice")

    await user.open("/dashboard")
    user.find("Email").type("alice@example.com")
    user.find("Mot de passe").type("mot-de-passe-alice")
    user.find("Se connecter").click()
    await user.should_see("Nouvelle réservation", retries=10)

    maintenant += 1799.0
    reponse = await user.http_client.get("/parametres/facturation/modeles/facture.odt")
    assert reponse.status_code == 200

    maintenant += 1.0
    reponse = await user.http_client.get("/parametres/facturation/modeles/facture.odt")
    assert reponse.status_code == 307
    assert reponse.headers["location"].startswith("/session/verrouillee?")
    reponse = await user.http_client.get("/dashboard?source=releve")
    assert reponse.status_code == 307
    assert reponse.headers["location"] == "/session/verrouillee?redirect_to=%2Fdashboard%3Fsource%3Dreleve"

    await user.should_see("Session verrouillée", retries=20)
    user.find(kind=ui.button, content="Alice").click()
    user.find("Mot de passe").type("mot-de-passe-alice")
    user.find("Reprendre la session").click()
    await user.should_not_see("Session verrouillée", retries=20)
    assert (await user.http_client.get("/dashboard")).status_code == 200


async def test_inscription_publique_indisponible(user: User, base) -> None:
    await user.open("/register")

    await user.should_see("Se connecter")
    await user.should_not_see("Créer un compte")


async def test_une_connexion_en_cours_ne_retablit_pas_une_session_fermee(user: User, base, monkeypatch) -> None:
    from ma_receptionniste.pages import auth_pages

    with Session(base) as session:
        auth.register_user(session, "alice@example.com", "Alice", "mot-de-passe-alice")
        bob = auth.register_user(session, "bob@example.com", "Bob", "mot-de-passe-bob")

    verification_terminee = asyncio.Event()
    io_bound = auth_pages.run.io_bound

    async def verifier_pendant_une_deconnexion(fonction, *args):
        resultat = await io_bound(fonction, *args)
        if fonction is auth_pages._connecter:
            auth.login_user(bob)
            auth.logout_user()
            verification_terminee.set()
        return resultat

    monkeypatch.setattr(auth_pages.run, "io_bound", verifier_pendant_une_deconnexion)
    await user.open("/login")
    user.find("Email").type("alice@example.com")
    user.find("Mot de passe").type("mot-de-passe-alice")
    user.find("Se connecter").click()
    await asyncio.wait_for(verification_terminee.wait(), timeout=3)

    reponse = await user.http_client.get("/dashboard")
    assert reponse.status_code == 307
    assert reponse.headers["location"].startswith("/login?")
