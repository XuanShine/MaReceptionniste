from datetime import date, timedelta

from nicegui import ui
from nicegui.testing import User
from sqlmodel import Session

from ma_receptionniste.auth import EmailDejaUtilise, register_user
from ma_receptionniste.db import get_session
from ma_receptionniste.models import Chambre, Client, Reservation, Sejour, StatutReservation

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
