from __future__ import annotations

from nicegui import ui
from nicegui.testing import User
from sqlmodel import Session

from ma_receptionniste.api_cles import ScopeApi
from ma_receptionniste.auth import logout_user, register_user

_MDP = "AdminUiApi2026!"


async def _connecter(user: User, base, email: str, nom: str, *, est_admin: bool) -> None:
    with Session(base) as session:
        register_user(session, email, nom, _MDP, est_admin=est_admin)
        session.commit()
    await user.open("/login")
    user.find("Email").type(email)
    user.find("Mot de passe").type(_MDP)
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)


def _champ_par_marque(user: User, marque: str):
    return next(iter(user.find(marker=marque).elements))


async def test_acces_api_admin_interdit_aux_non_admins(user: User, base) -> None:
    await _connecter(user, base, "employe.ui@hotel-panorama.fr", "Employé", est_admin=False)
    rep = await user.http_client.get("/parametres/api")
    assert rep.status_code == 403


async def test_parcours_complet_administration_api_et_journal(user: User, base) -> None:
    await _connecter(user, base, "admin.ui@hotel-panorama.fr", "Admin UI", est_admin=True)
    await user.open("/parametres/api")
    await user.should_see("API REST de l’établissement", retries=20)
    await user.should_see("API désactivée")
    await user.should_see("Aucune clé API créée pour cet établissement.")

    # 1. Activation de l'API (échec mauvais mot de passe, puis succès)
    user.find(marker="basculer-api-hotel").click()
    await user.should_see("Votre mot de passe complet", retries=15)
    user.find("Votre mot de passe complet").type("faux-mot-de-passe")
    user.find(marker="confirmer-bascule-api-hotel").click()
    await user.should_see("Votre mot de passe est incorrect.", retries=15)

    user.find("Votre mot de passe complet").type(_MDP)
    user.find(marker="confirmer-bascule-api-hotel").click()
    await user.should_see("API activée pour cet établissement.", retries=15)
    await user.should_see("API active")

    # 2. Création d'une clé avec préréglage + case à cocher supplémentaire
    user.find(marker="creer-cle-api").click()
    await user.should_see("Créer une clé API", retries=15)
    _champ_par_marque(user, "nom-cle-api").set_value("PMS Test")
    _champ_par_marque(user, "description-cle-api").set_value("Intégration caisse")
    user.find(marker="preset-reception").click()
    assert _champ_par_marque(user, f"scope-{ScopeApi.reservations_write.value}").value is True
    assert _champ_par_marque(user, f"scope-{ScopeApi.factures_write.value}").value is False
    _champ_par_marque(user, f"scope-{ScopeApi.factures_write.value}").set_value(True)
    user.find("Votre mot de passe complet").type(_MDP)
    user.find(marker="confirmer-cle-api").click()

    await user.should_see("Clé API générée", retries=15)
    secret_1 = _champ_par_marque(user, "secret-cle-api-genere").value
    assert isinstance(secret_1, str) and secret_1.startswith("mr_")
    user.find(marker="fermer-secret-cle-api").click()
    await user.should_not_see("Clé API générée")
    await user.should_see("PMS Test")
    await user.should_see("Intégration caisse")
    # Le secret complet n'est plus présent dans la page après fermeture.
    for el in user.client.elements.values():
        if isinstance(el, ui.label):
            assert secret_1 not in el.text

    # Récupérer l'ID de la clé depuis son marqueur
    cle_row = next(
        el
        for el in user.client.elements.values()
        if "cle-api-" in (el._markers or []) or any(m.startswith("cle-api-") for m in el._markers)
    )
    marque_cle = next(m for m in cle_row._markers if m.startswith("cle-api-"))
    cle_id = int(marque_cle.removeprefix("cle-api-"))

    # 3. Appels API réels et consultation/filtrage du journal
    headers = {"Authorization": f"Bearer {secret_1}"}
    assert (await user.http_client.get("/api/v1/moi", headers=headers)).status_code == 200
    assert (
        await user.http_client.put(
            "/api/v1/hotel/couleurs-importance/bloquant",
            headers=headers,
            json={"couleur": "#123456"},
        )
    ).status_code == 403

    user.find(marker="actualiser-journal-api").click()
    await user.should_see("/api/v1/moi", retries=15)
    await user.should_see("/api/v1/hotel/couleurs-importance/bloquant")
    await user.should_see("scope_insuffisant")

    _champ_par_marque(user, "filtre-journal-methode").set_value("PUT")
    await user.should_see("/api/v1/hotel/couleurs-importance/bloquant", retries=15)
    await user.should_not_see("/api/v1/moi")
    _champ_par_marque(user, "filtre-journal-methode").set_value("toutes")
    await user.should_see("/api/v1/moi", retries=15)

    # 4. Modification des scopes (ajout hotel:write)
    user.find(marker=f"modifier-cle-{cle_id}").click()
    await user.should_see("Modifier la clé « PMS Test »", retries=15)
    _champ_par_marque(user, "nom-cle-api").set_value("PMS Modifié")
    _champ_par_marque(user, f"scope-{ScopeApi.hotel_write.value}").set_value(True)
    user.find("Votre mot de passe complet").type(_MDP)
    user.find(marker="confirmer-cle-api").click()
    await user.should_see("Clé API mise à jour.", retries=15)
    await user.should_see("PMS Modifié")
    assert (
        await user.http_client.put(
            "/api/v1/hotel/couleurs-importance/bloquant",
            headers=headers,
            json={"couleur": "#123456"},
        )
    ).status_code == 200

    # 5. Suspension puis réactivation
    user.find(marker=f"basculer-cle-{cle_id}").click()
    await user.should_see("Suspendre « PMS Modifié »", retries=15)
    user.find("Votre mot de passe complet").type(_MDP)
    user.find(marker="confirmer-etat-cle-api").click()
    await user.should_see("Suspendue", retries=15)
    assert (await user.http_client.get("/api/v1/moi", headers=headers)).status_code == 401

    user.find(marker=f"basculer-cle-{cle_id}").click()
    await user.should_see("Réactiver « PMS Modifié »", retries=15)
    user.find("Votre mot de passe complet").type(_MDP)
    user.find(marker="confirmer-etat-cle-api").click()
    await user.should_see("Clé API réactivée.", retries=15)
    assert (await user.http_client.get("/api/v1/moi", headers=headers)).status_code == 200

    # 6. Régénération
    user.find(marker=f"regenerer-cle-{cle_id}").click()
    await user.should_see("Régénérer « PMS Modifié »", retries=15)
    user.find("Votre mot de passe complet").type(_MDP)
    user.find(marker="confirmer-regenerer-cle-api").click()
    await user.should_see("Clé API générée", retries=15)
    secret_2 = _champ_par_marque(user, "secret-cle-api-genere").value
    assert secret_2 != secret_1
    user.find(marker="fermer-secret-cle-api").click()
    assert (await user.http_client.get("/api/v1/moi", headers=headers)).status_code == 401
    assert (
        await user.http_client.get("/api/v1/moi", headers={"Authorization": f"Bearer {secret_2}"})
    ).status_code == 200

    # 7. Révocation définitive
    user.find(marker=f"revoquer-cle-{cle_id}").click()
    await user.should_see("Révoquer « PMS Modifié »", retries=15)
    user.find("Votre mot de passe complet").type(_MDP)
    user.find(marker="confirmer-revoquer-cle-api").click()
    await user.should_see("Révoquée", retries=15)
    await user.should_not_see(marker=f"modifier-cle-{cle_id}")
    assert (
        await user.http_client.get("/api/v1/moi", headers={"Authorization": f"Bearer {secret_2}"})
    ).status_code == 401

    # Déconnexion propre
    with user.client:
        logout_user()
