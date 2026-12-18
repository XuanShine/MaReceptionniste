from __future__ import annotations

from datetime import date
from io import BytesIO
from xml.etree import ElementTree
from zipfile import ZipFile

from nicegui import ui
from nicegui.testing import User
from sqlmodel import Session, select

from ma_receptionniste.auth import register_user
from ma_receptionniste.facturation import format_euros
from ma_receptionniste.models import (
    Chambre,
    Consommation,
    IdentiteFacturation,
    ModeReglement,
    RegimeTVA,
    Reglement,
    Reservation,
    Sejour,
    SejourTaxeSejour,
    StatutCollecteTaxe,
    StatutReservation,
)
from ma_receptionniste.recettes import decaler_mois, periode_mois_precedent
from ma_receptionniste.taxes_sejour import creer_taxe_sejour
from tests.conftest import url_reservation

EMAIL = "recettes-ui@hotel-panorama.fr"
MOT_DE_PASSE = "panorama-recettes"


async def _connecter(user: User, base, *, email: str = EMAIL, est_admin: bool = True) -> None:
    with Session(base) as session:
        register_user(session, email, "Réception", MOT_DE_PASSE, est_admin=est_admin)
        identite = session.exec(select(IdentiteFacturation)).one()
        identite.nom_commercial = "Hôtel Panorama"
        identite.denomination = "Hôtel Panorama SAS"
        identite.adresse_siege = "12 rue des Alpes, 06000 Nice"
        identite.siren = "123456789"
        identite.siret = "12345678900012"
        identite.regime_tva = RegimeTVA.assujetti
        identite.taux_hebergement_pour_mille = 100
        session.add(identite)
        session.commit()
    await user.open("/login")
    user.find("Email").type(email)
    user.find("Mot de passe").type(MOT_DE_PASSE)
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)


async def test_page_recettes_sections_navigation_details_et_exports(user: User, base) -> None:
    taxe_id = creer_taxe_sejour("Taxe séjour", 200, par_defaut=False)
    aujourd_hui = date.today()
    deb_prev, fin_prev = periode_mois_precedent(aujourd_hui)
    deb_courant = date(aujourd_hui.year, aujourd_hui.month, 1)

    with Session(base) as session:
        ch = Chambre(nom="101", position=1)
        session.add(ch)
        session.flush()

        # Mois précédent : En cours (220 € hébergement + 24 € conso + 4 € taxe = 248 € dû, 100 € payé -> 148 € reste)
        r_prev = Reservation(nom_occupant="Client Mois Précédent", statut=StatutReservation.en_cours)
        # Mois en cours : Parti (330 € payé intégralement)
        r_courant = Reservation(nom_occupant="Client Mois Courant", statut=StatutReservation.parti)
        session.add_all([r_prev, r_courant])
        session.flush()

        s_prev = Sejour(
            reservation_id=r_prev.id,
            chambre_id=ch.id,
            date_debut=deb_prev,
            date_fin=date.fromordinal(deb_prev.toordinal() + 2),
            adultes=1,
            prix_nuit_centimes=11000,
        )
        s_courant = Sejour(
            reservation_id=r_courant.id,
            chambre_id=ch.id,
            date_debut=deb_courant,
            date_fin=date.fromordinal(deb_courant.toordinal() + 3),
            adultes=1,
            prix_nuit_centimes=11000,
        )
        session.add_all([s_prev, s_courant])
        session.flush()
        session.add_all(
            [
                SejourTaxeSejour(
                    sejour_id=s_prev.id,
                    taxe_sejour_id=taxe_id,
                    libelle="Taxe séjour",
                    prix_unitaire_centimes=200,
                    quantite_par_nuit=1,
                    quantite=2,
                    statut_collecte=StatutCollecteTaxe.a_collecter,
                ),
                Consommation(
                    reservation_id=r_prev.id,
                    libelle="Bar",
                    quantite=2,
                    prix_unitaire_centimes=1200,
                    taux_tva_pour_mille=200,
                ),
                Reglement(reservation_id=r_prev.id, mode=ModeReglement.carte.value, montant_centimes=10000),
                Reglement(reservation_id=r_courant.id, mode=ModeReglement.virement.value, montant_centimes=33000),
            ]
        )
        session.commit()
        r_prev_id = r_prev.id
        r_prev_uuid = url_reservation(r_prev_id)

    await _connecter(user, base)

    # Lien dans le menu du bas sous « Comptabilité »
    menu_bas = next(iter(user.find(marker="menu-bas").elements))
    groupe_compta = next(
        el
        for el in menu_bas.descendants()
        if isinstance(el, ui.expansion) and el.props.get("label") == "Comptabilité"
    )
    hrefs_compta = {el.props.get("href") for el in groupe_compta.descendants() if isinstance(el, ui.link)}
    assert "/recettes" in hrefs_compta

    await user.open("/recettes")
    await user.should_see("Détail des recettes", retries=20)
    await user.should_see("Ventilation de la TVA")
    await user.should_see("Taxe de séjour")
    await user.should_see("Règlements par mode de paiement")
    await user.should_see("Restes à encaisser")
    await user.should_see("Rapport généré le")
    await user.should_not_see("Soldes actualisés")
    await user.should_not_see("Nombre")

    ligne_carte = next(iter(user.find(marker="recettes-mode-carte").elements))
    cellules_carte = list(ligne_carte.default_slot.children)
    assert [c.default_slot.children[0].text for c in cellules_carte] == [
        "Carte bancaire",
        format_euros(10000),
    ]
    ligne_tot_regl = next(iter(user.find(marker="recettes-reglements-total").elements))
    cellules_tot_regl = list(ligne_tot_regl.default_slot.children)
    assert [c.default_slot.children[0].text for c in cellules_tot_regl] == [
        "Total réglé",
        format_euros(10000),
    ]

    # Période par défaut = mois précédent
    lib_periode = next(iter(user.find(marker="recettes-libelle-periode").elements)).text
    assert str(deb_prev.year) in lib_periode

    # Cumul annuel uniquement sur la ligne total (vide sur les 4 lignes statut)
    ligne_en_cours = next(iter(user.find(marker="recettes-reste-statut-en_cours").elements))
    cellules_en_cours = list(ligne_en_cours.default_slot.children)
    assert len(cellules_en_cours) == 3
    assert cellules_en_cours[2].default_slot.children[0].text == ""

    # Impayés des années antérieures masqués quand = 0
    await user.should_not_see(marker="recettes-impayes-anterieurs")

    # Clic sur prestation Hébergement -> dialogue détail avec lien vers la réservation
    user.find(marker="recettes-prestation-0").click()
    await user.should_see("Détail — Hébergement", retries=10)
    await user.should_see("Client Mois Précédent")
    liens_detail = {lien.props.get("href") for lien in user.find(ui.link).elements}
    assert r_prev_uuid in liens_detail
    user.find(marker="fermer-detail-recettes").click()

    # Clic sur TVA 20 %, Taxe Établissement, Mode Carte, Reste En cours, Cumul annuel
    for marque, titre_attendu in (
        ("recettes-tva-200", "Détail — TVA"),
        ("recettes-taxe-etablissement", "Détail — Taxe de séjour (Établissement)"),
        ("recettes-mode-carte", "Détail — Carte bancaire"),
        ("recettes-reste-statut-en_cours", "Restes à encaisser — En cours"),
        ("recettes-reste-cumul-annuel", "Cumul annuel restant à encaisser"),
    ):
        user.find(marker=marque).click()
        await user.should_see(titre_attendu, retries=10)
        await user.should_see("Client Mois Précédent")
        user.find(marker="fermer-detail-recettes").click()

    # Ajouter un impayé d'une année antérieure puis navigation mois suivant (mois courant) et retour
    annee_ant = deb_prev.year - 1
    with Session(base) as session:
        ch = session.exec(select(Chambre)).first()
        assert ch is not None
        r_ant = Reservation(nom_occupant="Client Année Antérieure", statut=StatutReservation.parti)
        session.add(r_ant)
        session.flush()
        session.add(
            Sejour(
                reservation_id=r_ant.id,
                chambre_id=ch.id,
                date_debut=date(annee_ant, 6, 10),
                date_fin=date(annee_ant, 6, 12),
                montant_total_centimes=35000,
            )
        )
        session.commit()

    # Navigation mois suivant via flèche ▶ puis raccourci Mois précédent
    user.find(marker="recettes-mois-suivant").click()
    deb_suiv, _ = decaler_mois(deb_prev, 1)
    assert deb_suiv == deb_courant
    await user.should_see("Virement", retries=15)
    await user.should_see(marker="recettes-impayes-anterieurs")

    # Clic sur Impayés des années antérieures
    user.find(marker="recettes-impayes-anterieurs").click()
    await user.should_see("Client Année Antérieure", retries=10)
    user.find(marker="fermer-detail-recettes").click()

    # Raccourci Année en cours + dates personnalisées invalides
    user.find(marker="recettes-raccourci-annee-courante").click()
    await user.should_see(f"Année {aujourd_hui.year}", retries=15)

    champ_debut = next(iter(user.find(marker="recettes-date-debut").elements))
    champ_fin = next(iter(user.find(marker="recettes-date-fin").elements))
    champ_debut.set_value(f"{aujourd_hui.year}-12-15")
    champ_fin.set_value(f"{aujourd_hui.year}-12-01")
    user.find(marker="recettes-appliquer-dates").click()
    await user.should_see("La date de début doit être antérieure ou égale à la date de fin.", retries=10)

    champ_debut.set_value(deb_prev.isoformat())
    champ_fin.set_value(fin_prev.isoformat())
    user.find(marker="recettes-appliquer-dates").click()
    await user.should_see("Hébergement", retries=10)

    # Boutons d'export UI (ne doivent lever aucune erreur)
    user.find(marker="recettes-export-excel").click()
    user.find(marker="recettes-export-pdf").click()

    # Routes HTTP d'export Excel et PDF
    rep_xlsx = await user.http_client.get(
        f"/recettes/export.xlsx?debut={deb_prev.isoformat()}&fin={fin_prev.isoformat()}"
    )
    assert rep_xlsx.status_code == 200
    assert "spreadsheetml" in rep_xlsx.headers["content-type"]
    with ZipFile(BytesIO(rep_xlsx.content)) as archive:
        wb = ElementTree.fromstring(archive.read("xl/workbook.xml"))
        ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
        assert [s.attrib["name"] for s in wb.iter(f"{ns}sheet")] == [
            "Synthèse",
            "Réservations",
            "Prestations",
            "Règlements",
            "Restes à encaisser",
        ]

    rep_pdf = await user.http_client.get(
        f"/recettes/export.pdf?debut={deb_prev.isoformat()}&fin={fin_prev.isoformat()}"
    )
    assert rep_pdf.status_code == 200
    assert rep_pdf.headers["content-type"] == "application/pdf"
    assert rep_pdf.content.startswith(b"%PDF")

    rep_invalide = await user.http_client.get("/recettes/export.xlsx?debut=2026-12-10&fin=2026-12-01")
    assert rep_invalide.status_code == 400

    # Non authentifié -> redirection /login
    user.http_client.cookies.clear()
    rep_anon = await user.http_client.get("/recettes/export.xlsx", follow_redirects=False)
    assert rep_anon.is_redirect
    assert "/login" in rep_anon.headers["location"]


async def test_acces_recettes_interdit_aux_non_admins(user: User, base) -> None:
    await _connecter(user, base, email="employe-recettes@hotel-panorama.fr", est_admin=False)
    await user.should_not_see("Comptabilité")
    hrefs = {lien.props.get("href") for lien in user.find(ui.link).elements}
    assert "/recettes" not in hrefs

    for chemin in ("/recettes", "/recettes/export.xlsx", "/recettes/export.pdf"):
        rep = await user.http_client.get(chemin)
        assert rep.status_code == 403
