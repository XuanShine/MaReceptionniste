from datetime import UTC, date, datetime, timedelta

from nicegui import ui
from nicegui.testing import User
from sqlmodel import Session

from ma_receptionniste.auth import EmailDejaUtilise, register_user
from ma_receptionniste.consultations import fiche_sejour
from ma_receptionniste.db import get_session
from ma_receptionniste.evenements import creer_evenement
from ma_receptionniste.models import (
    Chambre,
    Client,
    Consommation,
    ConsommationDate,
    EtatChambre,
    ImportanceEvenement,
    ModeReglement,
    Reglement,
    Reservation,
    Sejour,
    StatutReservation,
    TypeChambre,
)

EMAIL = "dashboard@hotel-panorama.fr"
MOT_DE_PASSE = "panorama-dashboard"


def _compte() -> None:
    with get_session() as session:
        try:
            register_user(session, EMAIL, "Réception", MOT_DE_PASSE)
        except EmailDejaUtilise:
            pass


async def test_le_tableau_de_bord_porte_les_compteurs_et_le_planning_la_grille(user: User) -> None:
    _compte()
    await user.open("/login")
    user.find("Email").type(EMAIL)
    user.find("Mot de passe").type(MOT_DE_PASSE)
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)

    await user.open("/dashboard")
    await user.should_see("Arrivées")
    await user.should_see("Départs")
    await user.should_see("En cours")
    await user.should_see("Chambres non prêtes")

    await user.open("/")
    await user.should_see("Aujourd'hui")
    await user.should_not_see("Chambres non prêtes")


async def test_le_tableau_de_bord_liste_les_reservations_du_jour(user: User, base) -> None:
    with Session(base) as session:
        register_user(session, "jour@hotel-panorama.fr", "Réception", "panorama-jour")
        client = Client(nom="Fiche")
        chambre = Chambre(nom="210", position=1)
        autre = Chambre(nom="211", position=2)
        session.add_all([client, chambre, autre])
        session.flush()
        presente = Reservation(client_id=client.id, nom_occupant="COLIN Jeanne", partenaire="Téléphone")
        annulee = Reservation(client_id=client.id, nom_occupant="ABSENTE", statut=StatutReservation.annulee)
        session.add_all([presente, annulee])
        session.flush()
        aujourd_hui = date.today()
        session.add_all(
            [
                Sejour(
                    reservation_id=presente.id,
                    chambre_id=chambre.id,
                    date_debut=aujourd_hui,
                    date_fin=aujourd_hui + timedelta(days=2),
                ),
                Sejour(
                    reservation_id=annulee.id,
                    chambre_id=autre.id,
                    date_debut=aujourd_hui,
                    date_fin=aujourd_hui + timedelta(days=1),
                ),
            ]
        )
        session.commit()
        reservation_id = presente.id

    await user.open("/login")
    user.find("Email").type("jour@hotel-panorama.fr")
    user.find("Mot de passe").type("panorama-jour")
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)

    await user.open("/dashboard")
    await user.should_see("Réservations du jour", retries=20)
    await user.should_see("1 réservation")
    tableau = next(iter(user.find(ui.table).elements))
    [ligne] = tableau.rows
    assert ligne["client"] == "COLIN Jeanne"
    assert ligne["chambres"] == "210"
    assert ligne["canal"] == "Téléphone"
    assert ligne["mouvement"] == "Arrivée"
    assert ligne["id"] == reservation_id

    recherche = user.find("Rechercher une réservation")
    recherche.type("telephone")
    await user.should_see("Réservations du jour")
    assert len(tableau.rows) == 1
    recherche.clear()
    recherche.type("inconnu")
    assert tableau.rows == []
    recherche.clear()
    assert len(tableau.rows) == 1

    user.find(ui.table).trigger("rowClick", args=[None, ligne])
    await user.should_see("Fiche séjour", retries=20)
    await user.should_see("COLIN Jeanne")


async def _connecter_dashboard(user: User, base, email: str, *, est_admin: bool = False) -> None:
    with Session(base) as session:
        u = register_user(session, email, "Réception", "panorama-test")
        if est_admin:
            u.est_admin = True
            session.add(u)
            session.commit()
    await user.open("/login")
    user.find("Email").type(email)
    user.find("Mot de passe").type("panorama-test")
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)


async def test_dashboard_navigation_dates_et_onglets_mouvements(user: User, base) -> None:
    aujourd_hui = date.today()
    hier = aujourd_hui - timedelta(days=1)
    demain = aujourd_hui + timedelta(days=1)

    with Session(base) as session:
        ch1 = Chambre(nom="101", position=1, etat=EtatChambre.pret)
        ch2 = Chambre(nom="102", position=2, etat=EtatChambre.pret)
        session.add_all([ch1, ch2])
        session.flush()
        r_hier = Reservation(nom_occupant="Client Hier", heure_check_in="14:00")
        r_dep = Reservation(nom_occupant="Client Départ", statut=StatutReservation.en_cours, heure_check_out="10:30")
        r_maison = Reservation(nom_occupant="Client Recouche", statut=StatutReservation.en_cours)
        r_demain = Reservation(nom_occupant="Client Demain", heure_check_in="16:00")
        session.add_all([r_hier, r_dep, r_maison, r_demain])
        session.flush()
        session.add_all(
            [
                Sejour(reservation_id=r_hier.id, chambre_id=ch1.id, date_debut=hier, date_fin=aujourd_hui),
                Sejour(reservation_id=r_dep.id, chambre_id=ch2.id, date_debut=hier, date_fin=aujourd_hui),
                Sejour(reservation_id=r_maison.id, chambre_id=ch1.id, date_debut=hier, date_fin=demain),
                Sejour(
                    reservation_id=r_demain.id,
                    chambre_id=ch2.id,
                    date_debut=demain,
                    date_fin=demain + timedelta(days=2),
                ),
            ]
        )
        session.commit()

    await _connecter_dashboard(user, base, "nav@hotel-panorama.fr")
    await user.open("/dashboard")
    await user.should_see("Réservations du jour", retries=20)

    # Sous-onglets Départs / En maison / Toutes
    user.find(marker="tab-departs").click()
    await user.should_see("Client Départ", retries=10)
    await user.should_not_see("Client Demain")

    user.find(marker="tab-en-maison").click()
    await user.should_see("Client Recouche", retries=10)

    user.find(marker="tab-toutes").click()
    await user.should_see("Client Départ", retries=10)
    await user.should_see("Client Recouche")

    # Demain via bouton rapide
    user.find(marker="jour-demain").click()
    user.find(marker="tab-arrivees").click()
    await user.should_see("Client Demain", retries=10)

    # Hier via calendrier
    calendrier = next(iter(user.find(marker="calendrier-jour").elements))
    calendrier.set_value(hier.isoformat())
    await user.should_see("Client Hier", retries=10)


async def test_dashboard_actions_rapides_menage_et_checkout(user: User, base) -> None:
    aujourd_hui = date.today()
    with Session(base) as session:
        ch1 = Chambre(nom="201", position=1, etage=2, etat=EtatChambre.non_pret)
        ch2 = Chambre(nom="202", position=2, etage=2, etat=EtatChambre.pret)
        ch3 = Chambre(nom="203", position=3, etage=2, etat=EtatChambre.pret)
        session.add_all([ch1, ch2, ch3])
        session.flush()
        r_arr = Reservation(nom_occupant="Arrivée Non Prête")
        r_dep_solde = Reservation(nom_occupant="Départ Soldé", statut=StatutReservation.en_cours)
        r_dep_impaye = Reservation(nom_occupant="Départ Impayé", statut=StatutReservation.en_cours)
        session.add_all([r_arr, r_dep_solde, r_dep_impaye])
        session.flush()
        session.add_all(
            [
                Sejour(
                    reservation_id=r_arr.id,
                    chambre_id=ch1.id,
                    date_debut=aujourd_hui,
                    date_fin=aujourd_hui + timedelta(days=2),
                ),
                Sejour(
                    reservation_id=r_dep_solde.id,
                    chambre_id=ch2.id,
                    date_debut=aujourd_hui - timedelta(days=1),
                    date_fin=aujourd_hui,
                    prix_nuit_centimes=5000,
                ),
                Sejour(
                    reservation_id=r_dep_impaye.id,
                    chambre_id=ch3.id,
                    date_debut=aujourd_hui - timedelta(days=1),
                    date_fin=aujourd_hui,
                    prix_nuit_centimes=6000,
                ),
            ]
        )
        session.flush()
        session.add(Reglement(reservation_id=r_dep_solde.id, mode=ModeReglement.carte, montant_centimes=5200))
        session.commit()
        ch1_id, r_dep_solde_id, r_dep_impaye_id = ch1.id, r_dep_solde.id, r_dep_impaye.id

    await _connecter_dashboard(user, base, "actions@hotel-panorama.fr")
    await user.open("/dashboard")
    await user.should_see("Arrivées sur chambre non prête", retries=20)

    # Bascule ménage en 1 clic sur ch1
    user.find(marker=f"menage-chambre-{ch1_id}").click()
    await user.should_see("Chambre passée en « Prête »", retries=20)
    with Session(base) as session:
        assert session.get(Chambre, ch1_id).etat == EtatChambre.pret
    await user.should_not_see("Arrivées sur chambre non prête")

    # Aller sur l'onglet Départs
    user.find(marker="tab-departs").click()
    await user.should_see("2 réservations", retries=20)
    await user.should_see("Départ Soldé", retries=10)
    tableau = next(iter(user.find(ui.table).elements))
    par_id = {row["id"]: row for row in tableau.rows}

    # Check-out immédiat sur départ soldé
    user.find(ui.table).trigger("checkout", args=par_id[r_dep_solde_id])
    await user.should_see("Départ enregistré", retries=20)
    await user.should_see("1 parti", retries=20)
    fiche_solde = fiche_sejour(r_dep_solde_id)
    assert fiche_solde["reservation"]["statut"] == StatutReservation.parti
    assert any("Statut" in h["description"] for h in fiche_solde["historique"])

    # Check-out avec confirmation sur départ impayé
    tableau = next(iter(user.find(ui.table).elements))
    par_id = {row["id"]: row for row in tableau.rows}
    user.find(ui.table).trigger("checkout", args=par_id[r_dep_impaye_id])
    await user.should_see("Départ avec solde impayé", retries=20)
    with user.scope(kind=ui.dialog, marker="dialogue-confirmation-checkout") as dialogue:
        assert dialogue.value
        user.find(marker="confirmer-checkout").click()
    await user.should_see("2 partis", retries=20)
    assert fiche_sejour(r_dep_impaye_id)["reservation"]["statut"] == StatutReservation.parti


async def test_dashboard_prestations_alertes_evenements_wubook_et_caisse(user: User, base) -> None:
    aujourd_hui = date.today()
    demain = aujourd_hui + timedelta(days=1)
    with Session(base) as session:
        ch1 = Chambre(nom="301", position=1, etat=EtatChambre.pret)
        session.add(ch1)
        session.flush()
        res = Reservation(nom_occupant="Client Services", statut=StatutReservation.en_cours)
        session.add(res)
        session.flush()
        session.add(
            Sejour(
                reservation_id=res.id,
                chambre_id=ch1.id,
                date_debut=aujourd_hui,
                date_fin=aujourd_hui + timedelta(days=2),
            )
        )
        conso = Consommation(
            reservation_id=res.id,
            chambre_id=ch1.id,
            libelle="Petit-Déjeuner",
            quantite=4,
            quantite_par_jour=2,
            prix_unitaire_centimes=1200,
        )
        conso.dates = [ConsommationDate(date=aujourd_hui), ConsommationDate(date=demain)]
        session.add(conso)
        session.add(
            Reglement(
                reservation_id=res.id,
                mode=ModeReglement.especes,
                montant_centimes=3500,
                date=datetime.now(UTC),
            )
        )
        session.commit()
    creer_evenement(
        date_debut=aujourd_hui,
        date_fin=demain,
        importance=ImportanceEvenement.attention,
        note="Groupe car",
        toutes_chambres=True,
    )

    await _connecter_dashboard(user, base, "blocs@hotel-panorama.fr")
    await user.open("/dashboard")
    await user.should_see("Prestations & Services", retries=20)
    await user.should_see("Petit-Déjeuner")
    await user.should_see("Groupe car")
    await user.should_see("WuBook & Réservations Internet")
    await user.should_see("Caisse & Encaissements du jour")
    await user.should_see("35,00\u00a0€")


async def test_dashboard_onglet_pilotage_accessible_et_filtrable(user: User, base) -> None:
    aujourd_hui = date.today()
    with Session(base) as session:
        t_double = TypeChambre(libelle="Double")
        session.add(t_double)
        session.flush()
        ch1 = Chambre(nom="401", position=1, type_chambre_id=t_double.id)
        session.add(ch1)
        session.flush()
        res = Reservation(nom_occupant="Client Stats", partenaire="Booking.com")
        session.add(res)
        session.flush()
        session.add(
            Sejour(
                reservation_id=res.id,
                chambre_id=ch1.id,
                type_chambre_id=t_double.id,
                date_debut=aujourd_hui,
                date_fin=aujourd_hui + timedelta(days=2),
                prix_nuit_centimes=12000,
            )
        )
        session.commit()

    # Non-admin (est_admin=False) doit pouvoir consulter l'onglet Pilotage / Stats
    await _connecter_dashboard(user, base, "nonadmin@hotel-panorama.fr", est_admin=False)
    await user.open("/dashboard")
    user.find(marker="onglet-pilotage").click()

    await user.should_see("Taux d'occupation", retries=20)
    await user.should_see("Prix moyen (ADR)")
    await user.should_see("RevPAR")
    await user.should_see("CA Total TTC")
    await user.should_see("Répartition par canal")
    await user.should_see("Booking.com")
    await user.should_see("Performance par type de chambre")
    await user.should_see(kind=ui.echart)

    select_periode = next(iter(user.find(marker="select-periode-pilotage").elements))
    select_periode.set_value("7_derniers_jours")
    await user.should_see("7 derniers jours", retries=10)


async def test_dashboard_menage_recharge_localement_sans_reconstruire_la_vue(user: User, base) -> None:
    aujourd_hui = date.today()
    with Session(base) as session:
        ch1 = Chambre(nom="201", position=1, etage=2, etat=EtatChambre.non_pret)
        ch2 = Chambre(nom="202", position=2, etage=2, etat=EtatChambre.pret)
        ch3 = Chambre(nom="101", position=3, etage=1, etat=EtatChambre.non_pret)
        session.add_all([ch1, ch2, ch3])
        session.flush()
        r_arr = Reservation(nom_occupant="Client 201")
        session.add(r_arr)
        session.flush()
        session.add(
            Sejour(
                reservation_id=r_arr.id,
                chambre_id=ch1.id,
                date_debut=aujourd_hui,
                date_fin=aujourd_hui + timedelta(days=2),
            )
        )
        session.commit()
        ch1_id, ch2_id, ch3_id = ch1.id, ch2.id, ch3.id

    await _connecter_dashboard(user, base, "local-menage@hotel-panorama.fr")
    await user.open("/dashboard")
    await user.should_see("Suivi ménage", retries=20)
    await user.should_see("Arrivées sur chambre non prête", retries=10)

    carte_menage_id = next(iter(user.find(marker="carte-menage").elements)).id
    carte_res_id = next(iter(user.find(marker="carte-reservations").elements)).id
    tuile_ch1_id = next(iter(user.find(marker=f"menage-chambre-{ch1_id}").elements)).id
    tableau_id = next(iter(user.find(ui.table).elements)).id
    kpi_non_pretes_id = next(iter(user.find(marker="kpi-non-pretes").elements)).id

    # Clic 1 (filtre "toutes") : passage en Prête sans reconstruire les éléments
    user.find(marker=f"menage-chambre-{ch1_id}").click()
    await user.should_see("Prêtes : 2/3", retries=20)
    await user.should_see("2/2 prêtes", retries=10)

    assert next(iter(user.find(marker="carte-menage").elements)).id == carte_menage_id
    assert next(iter(user.find(marker="carte-reservations").elements)).id == carte_res_id
    tuile_ch1 = next(iter(user.find(marker=f"menage-chambre-{ch1_id}").elements))
    assert tuile_ch1.id == tuile_ch1_id
    assert "border-emerald-200" in tuile_ch1.classes
    tableau = next(iter(user.find(ui.table).elements))
    assert tableau.id == tableau_id
    assert tableau.rows[0]["chambres_details"][0]["prete"] is True
    assert next(iter(user.find(marker="kpi-non-pretes").elements)).id == kpi_non_pretes_id
    await user.should_not_see("Arrivées sur chambre non prête")
    with Session(base) as session:
        assert session.get(Chambre, ch1_id).etat == EtatChambre.pret

    # Clic 2 : retour en Non prête en conservant toujours les mêmes éléments DOM
    user.find(marker=f"menage-chambre-{ch1_id}").click()
    await user.should_see("Prêtes : 1/3", retries=20)
    await user.should_see("Arrivées sur chambre non prête", retries=10)

    tuile_ch1 = next(iter(user.find(marker=f"menage-chambre-{ch1_id}").elements))
    assert tuile_ch1.id == tuile_ch1_id
    assert "border-amber-200" in tuile_ch1.classes
    assert tableau.rows[0]["chambres_details"][0]["prete"] is False
    with Session(base) as session:
        assert session.get(Chambre, ch1_id).etat == EtatChambre.non_pret

    # Filtre "non_pretes" : seules ch1 et ch3 sont affichées, puis ch1 disparaît localement au clic
    user.find(marker="filtre-menage-non-pretes").click()
    await user.should_not_see(marker=f"menage-chambre-{ch2_id}", retries=10)
    await user.should_see(marker=f"menage-chambre-{ch1_id}", retries=10)
    await user.should_see(marker=f"menage-chambre-{ch3_id}", retries=10)

    user.find(marker=f"menage-chambre-{ch1_id}").click()
    await user.should_see("Prêtes : 2/3", retries=20)
    assert next(iter(user.find(marker="carte-menage").elements)).id == carte_menage_id
    assert next(iter(user.find(marker="carte-reservations").elements)).id == carte_res_id
    assert next(iter(user.find(ui.table).elements)).id == tableau_id
    await user.should_not_see(marker=f"menage-chambre-{ch1_id}")
    await user.should_see(marker=f"menage-chambre-{ch3_id}")


async def test_dashboard_structure_responsive(user: User, base) -> None:
    from ma_receptionniste.pages.theme import CSS

    for regle in ("@container dashboard", "@container dashboard-table (max-width: 780px)", ".page-dashboard"):
        assert regle in CSS

    aujourd_hui = date.today()
    demain = aujourd_hui + timedelta(days=1)
    hier = aujourd_hui - timedelta(days=1)
    with Session(base) as session:
        ch1 = Chambre(nom="501", position=1, etat=EtatChambre.pret)
        ch2 = Chambre(nom="502", position=2, etat=EtatChambre.pret)
        ch3 = Chambre(nom="503", position=3, etat=EtatChambre.pret)
        session.add_all([ch1, ch2, ch3])
        session.flush()
        r_arr = Reservation(nom_occupant="Client Arrivée Responsive", heure_check_in="14:00")
        r_dep = Reservation(
            nom_occupant="Client Départ Responsive",
            statut=StatutReservation.en_cours,
            heure_check_out="11:00",
        )
        r_dep2 = Reservation(
            nom_occupant="Client Départ Deux",
            statut=StatutReservation.en_cours,
            heure_check_out="10:30",
        )
        session.add_all([r_arr, r_dep, r_dep2])
        session.flush()
        session.add_all(
            [
                Sejour(reservation_id=r_arr.id, chambre_id=ch1.id, date_debut=aujourd_hui, date_fin=demain),
                Sejour(reservation_id=r_dep.id, chambre_id=ch2.id, date_debut=hier, date_fin=aujourd_hui),
                Sejour(reservation_id=r_dep2.id, chambre_id=ch3.id, date_debut=hier, date_fin=aujourd_hui),
            ]
        )
        session.commit()

    await _connecter_dashboard(user, base, "responsive@hotel-panorama.fr")
    await user.open("/dashboard")
    await user.should_see("Réservations du jour", retries=20)

    tableau = next(iter(user.find(ui.table).elements))
    assert tableau.props.get("wrap-cells") is True
    assert "tableau-dashboard" in tableau._classes
    assert "max-w-full" in tableau._classes
    assert {"header", "body"}.issubset(tableau.slots)
    entete_arr = tableau.slots["header"].template or ""
    corps_arr = tableau.slots["body"].template or ""
    for extrait in ("dashboard-table-desktop", "dashboard-table-mobile", "rowClick"):
        assert extrait in corps_arr
    assert "dashboard-table-desktop" in entete_arr
    assert "dashboard-table-mobile" in entete_arr

    user.find(marker="tab-departs").click()
    await user.should_see(marker="compteur-reservations-jour", content="2 réservations", retries=20)
    tableau_departs = next(iter(user.find(ui.table).elements))
    entete_dep = tableau_departs.slots["header"].template or ""
    corps_dep = tableau_departs.slots["body"].template or ""
    assert 'rowspan="3"' in entete_dep
    assert "@click.stop=\"$parent.$emit('checkout', props.row)\"" in corps_dep
    assert "rowClick" in corps_dep

    user.find(marker="onglet-pilotage").click()
    await user.should_see(kind=ui.echart, retries=20)
    echart = next(iter(user.find(ui.echart).elements))
    options = echart.options
    assert options["tooltip"].get("confine") is True
    assert options["xAxis"]["axisLabel"].get("hideOverlap") is True


async def test_dashboard_raccourci_no_show_alerte_et_compteur_pilotage(user: User, base) -> None:
    aujourd_hui = date.today()
    hier = aujourd_hui - timedelta(days=1)
    with Session(base) as session:
        ch1 = Chambre(nom="701", position=1, etat=EtatChambre.pret)
        session.add(ch1)
        session.flush()
        res_oubliee = Reservation(nom_occupant="Client Oublie", statut=StatutReservation.confirmee)
        session.add(res_oubliee)
        session.flush()
        session.add(
            Sejour(
                reservation_id=res_oubliee.id,
                chambre_id=ch1.id,
                date_debut=hier,
                date_fin=aujourd_hui + timedelta(days=1),
                arrive=False,
            )
        )
        session.commit()
        res_id = res_oubliee.id

    await _connecter_dashboard(user, base, "noshow-dash@hotel-panorama.fr")
    await user.open("/dashboard")
    await user.should_see("Arrivées passées non cochées", retries=20)
    await user.should_see(marker=f"alerte-no-show-{res_id}")

    user.find(marker=f"alerte-no-show-{res_id}").click()
    await user.should_see(marker="dialogue-confirmation-no-show", retries=10)
    user.find(marker="confirmer-no-show-dashboard").click()
    await user.should_see("No-show déclaré", retries=20)
    await user.should_not_see(marker=f"alerte-no-show-{res_id}")
    assert fiche_sejour(res_id)["reservation"]["statut"] == StatutReservation.no_show

    user.find(marker="onglet-pilotage").click()
    await user.should_see("No-show (7 derniers jours)", retries=20)
    badge = next(iter(user.find(marker="badge-no-shows-7j").elements))
    assert badge.text == "1"
