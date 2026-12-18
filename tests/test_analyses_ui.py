from __future__ import annotations

from datetime import date

from nicegui import ui
from nicegui.testing import User
from sqlmodel import Session

from ma_receptionniste.auth import register_user

_MDP = "AnalyseUi2026!"


async def _connecter(user: User, base, email: str, *, est_admin: bool) -> None:
    with Session(base) as session:
        register_user(session, email, "Utilisateur Analyse", _MDP, est_admin=est_admin)
        session.commit()
    await user.open("/login")
    user.find("Email").type(email)
    user.find("Mot de passe").type(_MDP)
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)


async def test_pages_analyse_interdites_aux_non_admins(user: User, base) -> None:
    await _connecter(user, base, "emp-analyse@hotel-panorama.fr", est_admin=False)
    for chemin in (
        "/analyse/pilotage",
        "/analyse/pilotage/export.xlsx",
        "/analyse/previsions",
        "/analyse/previsions/export.xlsx",
        "/analyse/statistiques",
        "/analyse/statistiques/export.xlsx",
        "/analyse/tresorerie",
        "/analyse/tresorerie/balance-agee.xlsx",
        "/analyse/tresorerie/taxe-sejour.xlsx",
        "/analyse/veille-tarifaire",
        "/analyse/veille-tarifaire/export.xlsx",
        "/analyse/veille-tarifaire/modele.csv",
    ):
        rep = await user.http_client.get(chemin)
        assert rep.status_code == 403, f"Attendu 403 sur {chemin}, reçu {rep.status_code}"


async def test_parcours_admin_complet_pages_analyse(user: User, base) -> None:
    await _connecter(user, base, "admin-analyse@hotel-panorama.fr", est_admin=True)

    # 1. Pilotage + création objectif + ECharts confiné
    await user.open("/analyse/pilotage")
    await user.should_see("Taux d'occupation", retries=20)
    await user.should_see("Semaine vs Week-end & Jours")
    echart_p = next(iter(user.find(ui.echart).elements))
    assert echart_p.options["tooltip"].get("confine") is True
    assert echart_p.options["xAxis"]["axisLabel"].get("hideOverlap") is True
    user.find(marker="btn-gerer-objectifs").click()
    await user.should_see("Objectifs / Budgets mensuels", retries=10)
    next(iter(user.find(marker="obj-ca-heb").elements)).set_value(15000)
    user.find(marker="btn-enregistrer-objectif").click()
    await user.should_see("Objectif enregistré", retries=15)

    # 2. Prévisions & snapshot OTB
    await user.open("/analyse/previsions")
    await user.should_see("OTB & Forecast 12 mois", retries=20)
    user.find(marker="btn-capturer-snapshot-otb").click()
    await user.should_see("Snapshot OTB enregistré", retries=15)

    # 3. Statistiques + commission canal
    await user.open("/analyse/statistiques")
    await user.should_see("Captation petit-déjeuner", retries=20)
    user.find(marker="btn-gerer-commissions").click()
    await user.should_see("Commissions par canal (%)", retries=10)
    next(iter(user.find(marker="comm-canal").elements)).set_value("Booking.com")
    next(iter(user.find(marker="comm-taux").elements)).set_value(15)
    user.find(marker="btn-enregistrer-commission").click()
    await user.should_see("Commission enregistrée", retries=15)

    # 4. Trésorerie & Audit
    await user.open("/analyse/tresorerie")
    await user.should_see("Encaissements & Acomptes", retries=20)
    await user.should_see("Balance âgée")
    await user.should_see("Contrôle & Audit")

    # 5. Veille tarifaire + compset + import CSV
    await user.open("/analyse/veille-tarifaire")
    await user.should_see("Veille tarifaire", retries=20)
    user.find(marker="btn-gerer-compset").click()
    next(iter(user.find(marker="compset-nom").elements)).set_value("Hôtel Plage")
    user.find(marker="btn-ajouter-concurrent").click()
    await user.should_see("Concurrent ajouté", retries=15)

    user.find(marker="btn-ouvrir-import-csv").click()
    auj = date.today().isoformat()
    csv_txt = f"concurrent;date_sejour;prix;complet\nHôtel Plage;{auj};140;non\n"
    next(iter(user.find(marker="textarea-csv-veille").elements)).set_value(csv_txt)
    user.find(marker="btn-importer-csv-veille").click()
    await user.should_see("1 relevé(s) importé(s)", retries=15)

    # 6. Routes d'export HTTP
    for chemin in (
        "/analyse/pilotage/export.xlsx",
        "/analyse/previsions/export.xlsx",
        "/analyse/statistiques/export.xlsx",
        "/analyse/tresorerie/balance-agee.xlsx",
        "/analyse/tresorerie/taxe-sejour.xlsx",
        "/analyse/veille-tarifaire/export.xlsx",
    ):
        rep = await user.http_client.get(chemin)
        assert rep.status_code == 200, f"Échec export {chemin}: {rep.status_code}"
        assert "spreadsheetml" in rep.headers["content-type"]

    rep_csv = await user.http_client.get("/analyse/veille-tarifaire/modele.csv")
    assert rep_csv.status_code == 200
    assert "text/csv" in rep_csv.headers["content-type"]
