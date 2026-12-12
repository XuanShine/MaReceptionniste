import asyncio
from datetime import date, timedelta

from nicegui import ui
from nicegui.testing import User

from ma_receptionniste.auth import EmailDejaUtilise, register_user
from ma_receptionniste.consultations import ecran_parametres, fiche_sejour
from ma_receptionniste.db import get_session
from ma_receptionniste.models import Reservation
from ma_receptionniste.saisie import (
    ajouter_consommation_produit,
    ajouter_sejour,
    creer_chambre,
    creer_client,
    creer_produit,
    creer_reservation,
    creer_type_chambre,
)
from tests.conftest import url_reservation

EMAIL = "recurrente-ui@hotel-panorama.fr"
MOT_DE_PASSE = "panorama-fiche"
PRODUIT = "Petit-déjeuner fiche"
ARRIVEE = date(2026, 11, 10)
DEPART = date(2026, 11, 12)


def _type_single_bb() -> int:
    connus = {ligne["libelle"]: ligne["id"] for ligne in ecran_parametres()["types"]}
    if "Single BB" in connus:
        return connus["Single BB"]
    return creer_type_chambre("Single BB")


def _poser(reservation_id: int, brut: str) -> None:
    with get_session() as session:
        reservation = session.get(Reservation, reservation_id)
        assert reservation is not None
        reservation.notes_internes = brut
        session.add(reservation)
        session.commit()


def _champ(user: User, marker: str):
    return next(iter(user.find(marker=marker).elements))


async def _ouvrir(user: User, email: str, reservation_id: int) -> None:
    with get_session() as session:
        try:
            register_user(session, email, "Réception", MOT_DE_PASSE)
        except EmailDejaUtilise:
            pass
    await user.open("/login")
    user.find("Email").type(email)
    user.find("Mot de passe").type(MOT_DE_PASSE)
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)
    await user.open(url_reservation(reservation_id))
    await user.should_see(marker="onglet-info")
    await user.should_not_see("Consommation récurrente")
    _champ(user, "onglets-fiche").set_value("consommations")


async def _attendre_historique(reservation_id: int, description: str) -> None:
    for _ in range(40):
        if description in [note["description"] for note in fiche_sejour(reservation_id)["historique"]]:
            return
        await asyncio.sleep(0.05)
    raise AssertionError([note["description"] for note in fiche_sejour(reservation_id)["historique"]])


def _sejour(debut: date = ARRIVEE, fin: date = DEPART) -> tuple[int, int, str]:
    reservation_id = creer_reservation(creer_client("LE CLOEREC", pays="France"))
    chambre = f"12-{reservation_id}"
    chambre_id = creer_chambre(chambre, 1, type_chambre_id=_type_single_bb())
    sejour_id = ajouter_sejour(reservation_id, chambre_id, debut, fin, prix_nuit_centimes=5000)
    return reservation_id, sejour_id, chambre


async def test_le_suivi_depuis_les_consommations_deplace_la_ligne_dans_la_chambre_choisie(user: User) -> None:
    reservation_id, _, premiere = _sejour()
    seconde = f"13-{reservation_id}"
    depart_seconde = DEPART + timedelta(days=1)
    seconde_id = creer_chambre(seconde, 1, type_chambre_id=_type_single_bb())
    ajouter_sejour(reservation_id, seconde_id, DEPART, depart_seconde, prix_nuit_centimes=5000)
    premiere_id = fiche_sejour(reservation_id)["lignes"][0]["chambre_id"]
    libelle = "Petit-déjeuner suivi en ligne"
    produit = creer_produit(libelle, 900, recurrent=True)
    consommation = ajouter_consommation_produit(reservation_id, produit, 6, 900)
    cafe = ajouter_consommation_produit(reservation_id, creer_produit("Café sans suivi en ligne", 200), 1, 200)
    _poser(reservation_id, "Arrivée tardive")

    await _ouvrir(user, EMAIL, reservation_id)
    user.find(marker="onglet-info").click()
    await user.should_see("Notes internes")
    await user.should_see(marker="notes-internes")
    notes_internes = _champ(user, "notes-internes")
    assert notes_internes.props["readonly"]
    assert notes_internes.value == fiche_sejour(reservation_id)["reservation"]["notes_internes"]
    assert notes_internes.value == "Arrivée tardive"
    _champ(user, "onglets-fiche").set_value("consommations")
    ouvrir = f"ouvrir-suivi-{consommation}"
    chambre = f"chambre-consommation-{consommation}"
    chambre_cafe = f"chambre-consommation-{cafe}"
    await user.should_see(marker=ouvrir)
    await user.should_see(marker=chambre)
    await user.should_see(marker=chambre_cafe)
    assert _champ(user, chambre).value == premiere_id
    assert _champ(user, chambre_cafe).value == premiere_id
    with user.scope(kind=ui.element, marker=f"ligne-consommation-{consommation}"):
        await user.should_see(marker=chambre)
    _champ(user, chambre_cafe).set_value(seconde_id)
    await _attendre_historique(reservation_id, f"Café sans suivi en ligne · Chambre {seconde}")
    assert next(c["chambre_id"] for c in fiche_sejour(reservation_id)["consommations"] if c["id"] == cafe) == seconde_id
    await user.should_not_see(marker=f"ouvrir-suivi-{cafe}")
    assert not _champ(user, f"quantite-par-jour-ligne-{cafe}").enabled
    assert _champ(user, f"quantite-ligne-{cafe}").enabled
    user.find(marker=ouvrir).click()
    await user.should_see(marker=f"case-suivi-{consommation}|{premiere}|{ARRIVEE.isoformat()}")
    assert notes_internes.value == fiche_sejour(reservation_id)["reservation"]["notes_internes"]
    jours = [ARRIVEE, ARRIVEE + timedelta(days=1)]
    assert next(c["dates"] for c in fiche_sejour(reservation_id)["consommations"] if c["id"] == consommation) == jours
    await user.should_not_see(marker=f"date-suivi-{consommation}|{DEPART.isoformat()}")
    cases = [f"case-suivi-{consommation}|{premiere}|{jour.isoformat()}" for jour in jours]
    for case in cases:
        await user.should_see(marker=case)
        assert _champ(user, case).value is True
    for jour, case in zip(jours, cases, strict=True):
        user.find(marker=case).click()
        await _attendre_historique(reservation_id, f"{libelle} · Chambre {premiere} · {jour:%d/%m} : retiré")

    _champ(user, chambre).set_value(seconde_id)
    await _attendre_historique(reservation_id, f"{libelle} · Chambre {seconde}")
    case_seconde = f"case-suivi-{consommation}|{seconde}|{DEPART.isoformat()}"
    await user.should_see(marker=case_seconde, retries=20)
    assert _champ(user, case_seconde).value is False
    await user.should_not_see(marker=f"date-suivi-{consommation}|{depart_seconde.isoformat()}")
    fiche = fiche_sejour(reservation_id)
    assert notes_internes.value == fiche["reservation"]["notes_internes"] == "Arrivée tardive"
    assert next(ligne["quantite"] for ligne in fiche["consommations"] if ligne["id"] == consommation) == 0
    assert {ligne["chambre_id"] for ligne in fiche["consommations"]} == {seconde_id}

    await user.open(url_reservation(reservation_id))
    _champ(user, "onglets-fiche").set_value("consommations")
    assert _champ(user, chambre).value == seconde_id
    assert _champ(user, chambre_cafe).value == seconde_id
    user.find(marker=ouvrir).click()
    await user.should_see(marker=case_seconde, retries=20)
    _champ(user, chambre).set_value(premiere_id)
    await user.should_see(marker=cases[0], retries=20)
    assert _champ(user, chambre).value == premiere_id
    assert all(_champ(user, case).value is False for case in cases)
    quantite = f"quantite-par-jour-ligne-{consommation}"
    _champ(user, quantite).set_value(4)
    user.find(marker=cases[0]).click()
    await _attendre_historique(reservation_id, f"{libelle} · Chambre {premiere} · {ARRIVEE:%d/%m} : 4")
    assert next(c["dates"] for c in fiche_sejour(reservation_id)["consommations"] if c["id"] == consommation) == [
        ARRIVEE
    ]
    await user.should_see("36,00")
    assert _champ(user, f"quantite-ligne-{consommation}").value == 4


async def test_les_lignes_se_cumulent_et_le_total_suit_la_quantite_et_la_suppression(user: User) -> None:
    reservation_id, _, chambre = _sejour()
    produit = creer_produit(PRODUIT, 900, recurrent=True)
    premiere = ajouter_consommation_produit(reservation_id, produit, 2, 900)
    veille_du_depart = DEPART - timedelta(days=1)
    jours = [ARRIVEE, veille_du_depart]

    def quantites():
        cumul = {}
        for ligne in fiche_sejour(reservation_id)["consommations"]:
            for jour in ligne["dates"]:
                cumul[jour] = cumul.get(jour, 0) + ligne["quantite_par_jour"]
        return cumul

    await _ouvrir(user, EMAIL, reservation_id)
    user.find(marker="onglet-info").click()
    await user.should_see("Notes internes")
    await user.should_see(marker="notes-internes")
    notes = _champ(user, "notes-internes")
    await user.should_see("Qté par jour")
    await user.should_see("Qté Totale")
    _champ(user, "produit-consommation").set_value(produit)
    user.find(marker="ajouter-consommation").click()
    await user.should_see("Consommations (2)")
    seconde = next(ligne["id"] for ligne in fiche_sejour(reservation_id)["consommations"] if ligne["id"] != premiere)
    quotidienne = _champ(user, f"quantite-par-jour-ligne-{seconde}")
    totale = _champ(user, f"quantite-ligne-{seconde}")
    assert quotidienne.value == 1
    assert totale.value == 2
    assert totale.props["readonly"]
    assert quantites() == dict.fromkeys(jours, 3)
    quotidienne.set_value(4)
    await user.should_see("72,00")
    assert totale.value == 8
    for ligne in (premiere, seconde):
        user.find(marker=f"ouvrir-suivi-{ligne}").click()
        await user.should_see(marker=f"case-suivi-{ligne}|{chambre}|{veille_du_depart.isoformat()}")
    assert quantites() == dict.fromkeys(jours, 6)

    user.find(marker=f"case-suivi-{seconde}|{chambre}|{veille_du_depart.isoformat()}").click()
    await _attendre_historique(reservation_id, f"{PRODUIT} · Chambre {chambre} · {veille_du_depart:%d/%m} : retiré")
    for _ in range(40):
        if quantites()[veille_du_depart] == 2:
            break
        await asyncio.sleep(0.05)
    assert quantites()[veille_du_depart] == 2
    assert _champ(user, f"case-suivi-{premiere}|{chambre}|{veille_du_depart.isoformat()}").value is True
    for _ in range(40):
        if totale.value == 4:
            break
        await asyncio.sleep(0.05)
    assert totale.value == 4

    quotidienne.set_value(None)
    quotidienne.set_value(3)
    quotidienne.set_value(5)
    attendues = dict.fromkeys(jours, 7)
    attendues[veille_du_depart] = 2
    for _ in range(40):
        if totale.value == 5:
            break
        await asyncio.sleep(0.05)
    assert totale.value == 5
    assert quotidienne.enabled
    assert quantites() == attendues

    for ligne in (premiere, seconde):
        user.find(marker=f"supprimer-consommation-{ligne}").click()
        with user.scope(kind=ui.dialog, marker="confirmation-suppression-consommation"):
            user.find(kind=ui.button, content="Supprimer").click()
        await user.should_not_see(marker=f"ligne-consommation-{ligne}")
        if ligne == premiere:
            assert quantites() == dict.fromkeys(jours[:-1], 5)
    assert notes.value == ""
    assert fiche_sejour(reservation_id)["reservation"]["notes_internes"] is None


async def test_la_colonne_du_jour_est_surlignee(user: User) -> None:
    aujourd_hui = date.today()
    veille = aujourd_hui - timedelta(days=1)
    reservation_id, _, chambre = _sejour(veille, aujourd_hui + timedelta(days=1))
    produit = creer_produit("Buffet du jour", 900, recurrent=True)
    ligne = ajouter_consommation_produit(reservation_id, produit, 1, 900)

    await _ouvrir(user, "recurrente-jour@hotel-panorama.fr", reservation_id)
    user.find(marker=f"ouvrir-suivi-{ligne}").click()
    entete = f"date-suivi-{ligne}|{aujourd_hui.isoformat()}"
    await user.should_see(marker=entete)
    assert "bg-primary-pale" in _champ(user, entete).classes
    assert "bg-primary-pale" not in _champ(user, f"date-suivi-{ligne}|{veille.isoformat()}").classes
    case = _champ(user, f"case-suivi-{ligne}|{chambre}|{aujourd_hui.isoformat()}")
    cellule = next(parent for parent in case.ancestors() if parent.tag == "td")
    assert "bg-primary-pale" in cellule.classes


async def test_une_note_illisible_reste_visible_sans_ecraser_son_contenu(user: User) -> None:
    reservation_id, _, chambre = _sejour()
    produit = creer_produit("Produit note illisible", 900, recurrent=True)
    ligne = ajouter_consommation_produit(reservation_id, produit, 2, 900)
    _poser(reservation_id, "[")
    avant = fiche_sejour(reservation_id)["historique"]

    await _ouvrir(user, "recurrente-illisible@hotel-panorama.fr", reservation_id)
    user.find(marker=f"ouvrir-suivi-{ligne}").click()
    await user.should_see(marker=f"case-suivi-{ligne}|{chambre}|{ARRIVEE.isoformat()}")
    user.find(marker="onglet-info").click()
    await user.should_see("Notes internes")
    await user.should_see(marker="notes-internes")
    assert _champ(user, "notes-internes").value == "["
    assert _champ(user, "notes-internes").props["readonly"]

    fiche = fiche_sejour(reservation_id)
    assert fiche["reservation"]["notes_internes"] == "["
    assert fiche["historique"] == avant
