import asyncio
import re
from datetime import date, timedelta
from html import unescape

from nicegui import ui
from nicegui.testing import User
from sqlmodel import Session, select

from ma_receptionniste.auth import EmailDejaUtilise, register_user
from ma_receptionniste.consultations import fiche_sejour
from ma_receptionniste.db import get_session
from ma_receptionniste.etiquettes import ajouter_etiquette_sejour, creer_etiquette
from ma_receptionniste.evenements import creer_evenement
from ma_receptionniste.models import (
    Chambre,
    Client,
    EtatChambre,
    ImportanceEvenement,
    ModeReglement,
    Reservation,
    Sejour,
    StatutReservation,
)
from ma_receptionniste.models import User as Compte
from ma_receptionniste.saisie import (
    ajouter_consommation_produit,
    ajouter_reglement,
    ajouter_sejour,
    annuler_reservation,
    creer_chambre,
    creer_chambre_virtuelle,
    creer_client,
    creer_occupation_chambre,
    creer_produit,
    creer_reservation,
    creer_type_chambre,
    declarer_no_show,
    definir_arrivee_sejour,
    definir_produit_actif,
    enregistrer_fiche,
    enregistrer_type_chambre,
    modifier_dates_consommation,
)
from tests.conftest import url_reservation

EMAIL = "planning-symbole@hotel-panorama.fr"
MOT_DE_PASSE = "panorama-planning"


def _compte() -> int:
    with get_session() as session:
        try:
            register_user(session, EMAIL, "Réception", MOT_DE_PASSE)
        except EmailDejaUtilise:
            pass
        return session.exec(select(Compte).where(Compte.email == EMAIL)).one().id


def _sejour(nom: str, statut: StatutReservation, user_id: int, debut: date) -> None:
    reservation_id = creer_reservation(creer_client(nom))
    chambre_id = creer_chambre(f"{statut.value}-{reservation_id}", reservation_id)
    ajouter_sejour(reservation_id, chambre_id, debut, debut + timedelta(days=2))
    enregistrer_fiche(reservation_id, user_id, {"statut": statut.value})


async def _connecter(user: User, base) -> int:
    with Session(base) as session:
        user_obj = register_user(session, "delogement-ui@hotel-panorama.fr", "Réception", "panorama-delogement")
        user_id = user_obj.id
    await user.open("/login")
    user.find("Email").type("delogement-ui@hotel-panorama.fr")
    user.find("Mot de passe").type("panorama-delogement")
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)
    return user_id


def _grille(user: User):
    from ma_receptionniste.pages.composants.planning_vue import PlanningGrille

    elements = user.find(kind=PlanningGrille).elements
    assert elements, "PlanningGrille introuvable dans la page"
    return next(iter(elements))


def _sejour_grille(user: User, sejour_id: int) -> dict:
    for sejour in _grille(user).props.get("sejours", []):
        if sejour["id"] == sejour_id:
            return sejour
    raise AssertionError(f"Séjour {sejour_id} introuvable dans la grille")


def _chambre_grille(user: User, chambre_id: int) -> dict:
    for chambre in _grille(user).props.get("chambres", []):
        if chambre["id"] == chambre_id:
            return chambre
    raise AssertionError(f"Chambre {chambre_id} introuvable dans la grille")


async def _attendre_fenetre(user: User, nb_jours_min: int = 121, retries: int = 60) -> None:
    for _ in range(retries):
        try:
            if int(_grille(user).props.get("nb_jours", 0)) >= nb_jours_min:
                return
        except AssertionError:
            pass
        await asyncio.sleep(0.05)
    assert int(_grille(user).props.get("nb_jours", 0)) >= nb_jours_min


def _chambre_affichee(user: User, sejour_id: int) -> int:
    return int(_sejour_grille(user, sejour_id)["chambre_id"])


async def _attendre_chambre(user: User, sejour_id: int, chambre_id: int, retries: int = 40) -> None:
    for _ in range(retries):
        try:
            if _chambre_affichee(user, sejour_id) == chambre_id:
                return
        except AssertionError:
            pass
        await asyncio.sleep(0.05)
    assert _chambre_affichee(user, sejour_id) == chambre_id


def _sejour_en_base(sejour_id: int) -> Sejour:
    with get_session() as session:
        sejour = session.get(Sejour, sejour_id)
        assert sejour is not None
        return sejour


def _texte_infobulle(html: str) -> str:
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", html)).split())


def _a_lien_detail(user: User, reservation_id: int) -> bool:
    return any(lien.props.get("href") == url_reservation(reservation_id) for lien in user.find(ui.link).elements)


async def test_le_planning_place_le_symbole_devant_le_nom(user: User) -> None:
    user_id = _compte()
    lundi = date.today() - timedelta(days=date.today().weekday())
    _sejour("Martin Option", StatutReservation.option_devis, user_id, lundi)
    _sejour("Durand Confirme", StatutReservation.confirmee, user_id, lundi)
    _sejour("Bernard Encours", StatutReservation.en_cours, user_id, lundi)
    _sejour("Leroy Parti", StatutReservation.parti, user_id, lundi)

    await user.open("/login")
    user.find("Email").type(EMAIL)
    user.find("Mot de passe").type(MOT_DE_PASSE)
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)

    await user.open("/")
    await user.should_see("📄 Martin Option")
    await user.should_see("📁 Durand Confirme")
    await user.should_see("▶️ Bernard Encours")
    await user.should_see("👋 Leroy Parti")


async def test_le_play_suit_l_arrivee_du_sejour_pas_le_statut(user: User) -> None:
    _compte()
    lundi = date.today() - timedelta(days=date.today().weekday())
    reservation_id = creer_reservation(creer_client("GROUPE"))
    chambre_a = creer_chambre(f"play-{reservation_id}", 1)
    chambre_b = creer_chambre(f"dossier-{reservation_id}", 2)
    sejour_a = ajouter_sejour(
        reservation_id, chambre_a, lundi, lundi + timedelta(days=2), nom_client="Sejour Arrive"
    )
    ajouter_sejour(reservation_id, chambre_b, lundi, lundi + timedelta(days=2), nom_client="Sejour Attendu")
    definir_arrivee_sejour(sejour_a, True)

    await user.open("/login")
    user.find("Email").type(EMAIL)
    user.find("Mot de passe").type(MOT_DE_PASSE)
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)

    await user.open("/")
    await user.should_see("▶️ Sejour Arrive")
    await user.should_see("📁 Sejour Attendu")
    await user.should_not_see("▶️ Sejour Attendu")


async def test_la_pastille_de_reglement_change_apres_paiement(user: User, base) -> None:
    chambre = creer_chambre("101", 1)
    reservation = creer_reservation(creer_client("Martin"))
    jour = date.today()
    sejour_id = ajouter_sejour(reservation, chambre, jour, jour + timedelta(days=1), prix_nuit_centimes=8500)
    await _connecter(user, base)

    await user.should_see("📁 Martin")
    assert _grille(user).props["reglages"]["afficher_reglement"] is True
    assert _sejour_grille(user, sejour_id)["reglee"] is False
    resp_avant = await user.http_client.get(f"/_planning/infobulle/sejour/{sejour_id}")
    assert resp_avant.status_code == 200
    assert "Reste à régler" in _texte_infobulle(resp_avant.json()["html"])

    await user.open(url_reservation(reservation))
    user.find(marker="ajouter-reglement").click()
    await user.should_see("Règlement enregistré")
    assert fiche_sejour(reservation)["totaux"].solde == 0

    await user.open("/")
    await user.should_see("📁 Martin")
    assert _grille(user).props["reglages"]["afficher_reglement"] is True
    assert _sejour_grille(user, sejour_id)["reglee"] is True
    resp_apres = await user.http_client.get(f"/_planning/infobulle/sejour/{sejour_id}")
    assert resp_apres.status_code == 200
    assert "Réservation réglée" in _texte_infobulle(resp_apres.json()["html"])


async def test_pastille_change_etat_sans_reconstruire_le_planning(user: User, base) -> None:
    chambre_id = creer_chambre("101", 1)
    await _connecter(user, base)
    grille = _grille(user)
    assert _chambre_grille(user, chambre_id)["etat"] == EtatChambre.non_pret.value
    assert _chambre_grille(user, chambre_id)["etat_label"] == "Non prête"

    for etat, libelle in (
        (EtatChambre.pret, "Prête"),
        (EtatChambre.non_pret, "Non prête"),
    ):
        user.find(marker="grille-planning").trigger("basculer_etat", args={"chambre_id": chambre_id})
        for _ in range(40):
            if _chambre_grille(user, chambre_id)["etat"] == etat.value:
                break
            await asyncio.sleep(0.05)
        assert _grille(user) is grille
        assert _chambre_grille(user, chambre_id)["etat"] == etat.value
        assert _chambre_grille(user, chambre_id)["etat_label"] == libelle
        with get_session() as session:
            assert session.get(Chambre, chambre_id).etat == etat


async def test_delogement_est_off_par_defaut_et_ferme_le_detail_a_l_activation(user: User, base) -> None:
    await _connecter(user, base)
    lundi = date.today() - timedelta(days=date.today().weekday())
    c101 = creer_chambre("101", 1)
    res_id = creer_reservation(creer_client("Dupont"))
    ajouter_sejour(res_id, c101, lundi, lundi + timedelta(days=2))

    await user.open("/")
    await user.should_see("Délogement : OFF")
    await user.should_not_see("Annuler")

    await user.open(url_reservation(res_id))
    await user.should_see("Dupont")
    await user.open("/")
    await user.should_see("Délogement : OFF")
    assert _a_lien_detail(user, res_id)

    user.find("Délogement : OFF").click()
    await user.should_see("Délogement : ON")
    await user.should_see("Annuler")
    assert not _a_lien_detail(user, res_id)

    await user.open("/")
    await user.should_see("Délogement : OFF")
    assert not _a_lien_detail(user, res_id)


async def test_delogement_glisser_deposer_puis_annuler_ne_modifie_pas_la_base(user: User, base) -> None:
    await _connecter(user, base)
    lundi = date.today() - timedelta(days=date.today().weekday())
    c101 = creer_chambre("101", 1)
    c102 = creer_chambre("102", 2)
    res_id = creer_reservation(creer_client("Martin"))
    sejour_id = ajouter_sejour(res_id, c101, lundi, lundi + timedelta(days=2))

    await user.open("/")
    await user.should_see("Délogement : OFF")
    user.find("Délogement : OFF").click()
    await user.should_see("Délogement : ON")
    assert _chambre_affichee(user, sejour_id) == c101

    assert _chambre_grille(user, c102)["sous_lignes"] == [4]

    user.find(marker="grille-planning").trigger("drop", args={"sejour_id": sejour_id, "chambre_id": c102})
    await _attendre_chambre(user, sejour_id, c102)
    assert _sejour_en_base(sejour_id).chambre_id == c101

    user.find("Annuler").click()
    await user.should_see("Délogement : OFF")
    await user.should_not_see("Annuler")
    assert _sejour_en_base(sejour_id).chambre_id == c101


async def test_delogement_valide_enregistre_en_base_sans_changer_les_dates(user: User, base) -> None:
    await _connecter(user, base)
    lundi = date.today() - timedelta(days=date.today().weekday())
    fin = lundi + timedelta(days=3)
    c101 = creer_chambre("101", 1)
    c102 = creer_chambre("102", 2)
    res_id = creer_reservation(creer_client("Bernard"))
    sejour_id = ajouter_sejour(res_id, c101, lundi, fin)

    await user.open("/")
    await user.should_see("Délogement : OFF")
    user.find("Délogement : OFF").click()
    await user.should_see("Délogement : ON")

    user.find(marker="grille-planning").trigger("drop", args={"sejour_id": sejour_id, "chambre_id": c102})
    await _attendre_chambre(user, sejour_id, c102)
    user.find("Délogement : ON").click()
    await user.should_see("Délogement : OFF")
    await user.should_not_see("Annuler")
    await user.should_see("1 séjour délogé")

    sejour = _sejour_en_base(sejour_id)
    assert sejour.chambre_id == c102
    assert (sejour.date_debut, sejour.date_fin) == (lundi, fin)
    assert fiche_sejour(res_id)["historique"][0]["description"].startswith("Délogement : chambre 101 → chambre 102")


async def test_delogement_empile_les_sejours_dans_la_chambre_cible(user: User, base) -> None:
    await _connecter(user, base)
    lundi = date.today() - timedelta(days=date.today().weekday())
    c101 = creer_chambre("101", 1)
    c102 = creer_chambre("102", 2)
    sejour_id = ajouter_sejour(creer_reservation(creer_client("Long")), c101, lundi, lundi + timedelta(days=12))
    occupant_id = ajouter_sejour(
        creer_reservation(creer_client("Tardif")),
        c102,
        lundi + timedelta(days=9),
        lundi + timedelta(days=11),
    )

    await user.open("/")
    await user.should_see("Délogement : OFF")
    user.find("Délogement : OFF").click()
    await user.should_see("Délogement : ON")

    user.find(marker="grille-planning").trigger("drop", args={"sejour_id": sejour_id, "chambre_id": c102})
    await _attendre_chambre(user, sejour_id, c102)
    assert _chambre_affichee(user, occupant_id) == c102
    assert _sejour_grille(user, sejour_id)["row"] == 4
    assert _sejour_grille(user, occupant_id)["row"] == 5
    assert _sejour_en_base(sejour_id).chambre_id == c101

    user.find("Délogement : ON").click()
    await user.should_see("Délogement : OFF")
    assert _sejour_en_base(sejour_id).chambre_id == c102
    assert _sejour_grille(user, occupant_id)["row"] == 5


async def test_planning_empile_trois_sejours_et_reutilise_la_premiere_sous_ligne(user: User, base) -> None:
    await _connecter(user, base)
    aujourd_hui = date.today()
    demain = aujourd_hui + timedelta(days=1)
    apres_demain = demain + timedelta(days=1)
    chambre = creer_chambre("101", 1)
    creer_chambre("102", 2)
    premiere = creer_reservation(creer_client("Premier"))
    seconde = creer_reservation(creer_client("Second"))
    long = ajouter_sejour(premiere, chambre, aujourd_hui - timedelta(days=90), demain)
    court = ajouter_sejour(premiere, chambre, aujourd_hui, apres_demain, nom_client="Court")
    troisieme = ajouter_sejour(seconde, chambre, aujourd_hui, apres_demain)
    suivant = ajouter_sejour(seconde, chambre, demain, apres_demain, nom_client="Suivant")
    annulee = creer_reservation(creer_client("Annulé"))
    ajouter_sejour(annulee, chambre, aujourd_hui, demain)
    annuler_reservation(annulee)

    await user.open("/")
    await user.should_see("Suivant")
    await _attendre_fenetre(user, 121)
    grille = _grille(user)
    assert all("Annulé" not in str(contenu) for contenu in grille._displayed_contents(only_visible=False))
    sejours = [_sejour_grille(user, sejour_id) for sejour_id in (long, court, troisieme, suivant)]
    assert [s["row"] for s in sejours] == [3, 4, 5, 3]
    debut_fenetre = date.fromisoformat(grille.props["debut"])
    nuits_visibles = (demain - debut_fenetre).days
    assert [(s["col"], s["span"]) for s in sejours] == [
        (2, nuits_visibles),
        (nuits_visibles + 1, 2),
        (nuits_visibles + 1, 2),
        (nuits_visibles + 2, 1),
    ]
    c101_data = next(c for c in grille.props["chambres"] if c["nom"] == "101")
    c102_data = next(c for c in grille.props["chambres"] if c["nom"] == "102")
    assert (c101_data["row_start"], c101_data["row_span"]) == (3, 3)
    assert (c102_data["row_start"], c102_data["row_span"]) == (6, 1)
    assert c101_data["sous_lignes"] == [3, 4, 5]
    assert c102_data["sous_lignes"] == [6]


async def test_delogement_echange_deux_chambres_via_chambre_libre_atomiquement(user: User, base) -> None:
    await _connecter(user, base)
    lundi = date.today() - timedelta(days=date.today().weekday())
    fin = lundi + timedelta(days=2)
    c101 = creer_chambre("101", 1)
    c102 = creer_chambre("102", 2)
    c103 = creer_chambre("103", 3)
    s1 = ajouter_sejour(creer_reservation(creer_client("Alice")), c101, lundi, fin)
    s2 = ajouter_sejour(creer_reservation(creer_client("Bob")), c102, lundi, fin)

    await user.open("/")
    await user.should_see("Délogement : OFF")
    user.find("Délogement : OFF").click()
    await user.should_see("Délogement : ON")

    user.find(marker="grille-planning").trigger("drop", args={"sejour_id": s1, "chambre_id": c103})
    await _attendre_chambre(user, s1, c103)
    user.find(marker="grille-planning").trigger("drop", args={"sejour_id": s2, "chambre_id": c101})
    await _attendre_chambre(user, s2, c101)
    user.find(marker="grille-planning").trigger("drop", args={"sejour_id": s1, "chambre_id": c102})
    await _attendre_chambre(user, s1, c102)
    assert _chambre_affichee(user, s2) == c101

    user.find("Délogement : ON").click()
    await user.should_see("Délogement : OFF")
    await user.should_see("2 séjours délogés")
    assert (_sejour_en_base(s1).chambre_id, _sejour_en_base(s2).chambre_id) == (c102, c101)


async def test_planning_marque_la_jonction_des_sejours_contigus_d_une_reservation(user: User, base) -> None:
    await _connecter(user, base)
    aujourd_hui = date.today()
    jours = [aujourd_hui + timedelta(days=offset) for offset in range(6)]
    chambre = creer_chambre("101", 1)
    reservation = creer_reservation(creer_client("Martin"))
    autre_reservation = creer_reservation(creer_client("Durand"))
    premier = ajouter_sejour(reservation, chambre, jours[0], jours[1])
    deuxieme = ajouter_sejour(reservation, chambre, jours[1], jours[2])
    troisieme = ajouter_sejour(reservation, chambre, jours[3], jours[4])
    quatrieme = ajouter_sejour(autre_reservation, chambre, jours[4], jours[5])

    await user.open("/")
    await user.should_see("Durand")

    sejours = [_sejour_grille(user, identifiant) for identifiant in (premier, deuxieme, troisieme, quatrieme)]
    assert [s["row"] for s in sejours] == [3] * 4
    assert [s["arrondi_droite"] for s in sejours] == [False, True, True, True]
    assert [s["arrondi_gauche"] for s in sejours] == [True, False, True, True]
    assert [s["joint_gauche"] for s in sejours] == [False, True, False, False]
    assert [s["joint_droite"] for s in sejours] == [True, False, False, False]


async def test_planning_fluide_affiche_long_sejour_mois_et_zoom(user: User, base) -> None:
    from ma_receptionniste.pages.theme import MOIS

    await _connecter(user, base)
    aujourd_hui = date.today()
    c101 = creer_chambre("101", 1)
    sejour_id = ajouter_sejour(
        creer_reservation(creer_client("LongSejour")),
        c101,
        aujourd_hui,
        aujourd_hui + timedelta(days=15),
    )

    await user.open("/")
    await user.should_see("LongSejour")
    await _attendre_fenetre(user, 121)
    mois_courant = f"{MOIS[aujourd_hui.month - 1].capitalize()} {aujourd_hui.year}"
    await user.should_see(mois_courant)

    grille = _grille(user)
    assert grille.props["col_px"] == 88
    debut = date.fromisoformat(grille.props["debut"])
    assert debut == aujourd_hui - timedelta(days=30)
    assert debut + timedelta(days=int(grille.props["nb_jours"]) - 1) == aujourd_hui + timedelta(days=90)
    assert debut + timedelta(days=int(grille.props["ancre_index"])) == aujourd_hui - timedelta(days=1)
    assert _sejour_grille(user, sejour_id)["span"] == 15

    zoom = next(iter(user.find(marker="zoom-planning").elements))
    zoom.set_value("compact")
    for _ in range(60):
        if _grille(user).props.get("col_px") == 48:
            break
        await asyncio.sleep(0.05)
    assert _grille(user).props["col_px"] == 48

    zoom = next(iter(user.find(marker="zoom-planning").elements))
    zoom.set_value("large")
    for _ in range(60):
        if _grille(user).props.get("col_px") == 144:
            break
        await asyncio.sleep(0.05)
    assert _grille(user).props["col_px"] == 144


async def test_planning_fleches_2_jours_extension_bords_et_saut_date(user: User, base) -> None:
    await _connecter(user, base)
    aujourd_hui = date.today()
    c101 = creer_chambre("101", 1)
    ajouter_sejour(
        creer_reservation(creer_client("FuturLoin")),
        c101,
        aujourd_hui + timedelta(days=100),
        aujourd_hui + timedelta(days=102),
    )
    ajouter_sejour(
        creer_reservation(creer_client("PasseLoin")),
        c101,
        aujourd_hui - timedelta(days=40),
        aujourd_hui - timedelta(days=38),
    )
    ajouter_sejour(
        creer_reservation(creer_client("SautCible")),
        c101,
        aujourd_hui + timedelta(days=180),
        aujourd_hui + timedelta(days=182),
    )

    await user.open("/")
    await user.should_see(marker="grille-planning")
    await _attendre_fenetre(user, 121)
    await user.should_not_see("FuturLoin")
    await user.should_not_see("PasseLoin")
    await user.should_not_see("SautCible")

    grille = _grille(user)
    ancre_initiale = int(grille.props["ancre_index"])
    nb_jours_initial = int(grille.props["nb_jours"])

    user.find(marker="planning-suivant").click()
    for _ in range(20):
        if int(_grille(user).props["ancre_index"]) == ancre_initiale + 2:
            break
        await asyncio.sleep(0.05)
    assert int(_grille(user).props["ancre_index"]) == ancre_initiale + 2

    user.find(marker="planning-precedent").click()
    for _ in range(20):
        if int(_grille(user).props["ancre_index"]) == ancre_initiale:
            break
        await asyncio.sleep(0.05)
    assert int(_grille(user).props["ancre_index"]) == ancre_initiale

    user.find(marker="grille-planning").trigger(
        "planningposition",
        args={"ancre_index": nb_jours_initial - 14, "offset_px": 0, "nb_visibles": 14},
    )
    await user.should_see("FuturLoin")

    user.find(marker="grille-planning").trigger(
        "planningposition",
        args={"ancre_index": 1, "offset_px": 0, "nb_visibles": 14},
    )
    await user.should_see("PasseLoin")

    calendrier = next(iter(user.find(marker="calendrier-planning").elements))
    calendrier.set_value((aujourd_hui + timedelta(days=180)).isoformat())
    await user.should_see("SautCible")

    user.find("Aujourd'hui").click()
    await user.should_not_see("SautCible")


async def test_delogement_colore_les_chambres_et_sejours_selon_la_legende(user: User, base) -> None:
    user_id = await _connecter(user, base)
    lundi = date.today() - timedelta(days=date.today().weekday())
    suite = creer_type_chambre("Suite Panorama")
    double = creer_type_chambre("Double")
    simple = creer_type_chambre("Simple réservé")
    classique = creer_type_chambre("Classique")
    chambres = [
        creer_chambre(str(100 + i), i, type_chambre_id=type_id)
        for i, type_id in enumerate((suite, suite, double, None), start=1)
    ]
    chambre_cible = creer_chambre("105", 5, type_chambre_id=double)
    sejours = []
    for chambre, nom, type_id in zip(
        chambres, ("Dupont", "Durand", "Martin", "Bernard"), (double, simple, None, suite), strict=True
    ):
        reservation = creer_reservation(creer_client(nom))
        sejours.append(ajouter_sejour(reservation, chambre, lundi, lundi + timedelta(days=2), type_chambre_id=type_id))
        if nom == "Durand":
            enregistrer_fiche(reservation, user_id, {"statut": StatutReservation.confirmee.value})
    debut_lointain = lundi + timedelta(days=180)
    sejour_lointain = ajouter_sejour(
        creer_reservation(creer_client("Séjour lointain")),
        chambres[-1],
        debut_lointain,
        debut_lointain + timedelta(days=2),
        type_chambre_id=classique,
    )

    def fonds_des_sejours() -> dict[int, str | None]:
        return {int(sejour["id"]): sejour["fond"] for sejour in _grille(user).props.get("sejours", [])}

    def fonds_des_chambres() -> list[str | None]:
        par_nom = {chambre["nom"]: chambre["fond"] for chambre in _grille(user).props.get("chambres", [])}
        return [par_nom[str(numero)] for numero in range(101, 106)]

    await user.open("/")
    await user.should_see("Délogement : OFF")
    await _attendre_fenetre(user, 121)
    await user.should_not_see(kind=ui.button, content="Couleur Type de chambre")
    await user.should_not_see(marker="legende-types-planning")
    assert fonds_des_sejours() == dict.fromkeys(sejours)
    assert fonds_des_chambres() == [None] * 5

    user.find("Délogement : OFF").click()
    await user.should_see("Délogement : ON")
    await user.should_not_see(kind=ui.button, content="Couleur Type de chambre")
    with user.scope(marker="legende-types-planning"):
        fonds = {}
        for libelle in ("Suite Panorama", "Double", "Simple réservé"):
            etiquette = next(iter(user.find(libelle).elements))
            carre = next(element for element in etiquette.parent_slot.parent if element is not etiquette)
            fonds[libelle] = carre.style["background-color"]
        await user.should_not_see("Classique")
    assert len(set(fonds.values())) == 3
    fonds_attendus = [fonds["Suite Panorama"], fonds["Suite Panorama"], fonds["Double"], None, fonds["Double"]]
    fonds_sejours_attendus = (fonds["Double"], fonds["Simple réservé"], None, fonds["Suite Panorama"])
    couleurs_sejours = dict(zip(sejours, fonds_sejours_attendus, strict=True))
    assert fonds_des_chambres() == fonds_attendus
    assert fonds_des_sejours() == couleurs_sejours
    await user.should_see("📁 Durand")

    sejour_deloge = sejours[1]
    user.find(marker="grille-planning").trigger("drop", args={"sejour_id": sejour_deloge, "chambre_id": chambre_cible})
    await _attendre_chambre(user, sejour_deloge, chambre_cible)
    assert fonds_des_sejours() == couleurs_sejours
    assert _sejour_en_base(sejour_deloge).chambre_id == chambres[1]

    user.find("Délogement : ON").click()
    await user.should_see("1 séjour délogé")
    await user.should_see("Délogement : OFF")
    sejour_en_base = _sejour_en_base(sejour_deloge)
    assert (sejour_en_base.chambre_id, sejour_en_base.type_chambre_id) == (chambre_cible, simple)
    await user.should_not_see(marker="legende-types-planning")
    assert fonds_des_chambres() == [None] * 5
    assert fonds_des_sejours() == dict.fromkeys(sejours)

    user.find("Délogement : OFF").click()
    await user.should_see("Délogement : ON")
    calendrier = next(iter(user.find(marker="calendrier-planning").elements))
    calendrier.set_value(debut_lointain.isoformat())
    await user.should_see("Séjour lointain")
    assert fonds_des_chambres() == fonds_attendus
    with user.scope(marker="legende-types-planning"):
        await user.should_see("Classique")
        await user.should_not_see("Simple réservé")

    user.find("Annuler").click()
    await user.should_see("Délogement : OFF")
    await user.should_not_see(marker="legende-types-planning")
    assert fonds_des_sejours() == {sejour_lointain: None}
    assert fonds_des_chambres() == [None] * 5


async def test_le_planning_recharge_la_date_et_les_decalages_memorises(user: User, base, position_planning) -> None:
    await _connecter(user, base)
    jour = date.today() + timedelta(days=180)
    chambre = creer_chambre("101", 1)
    ajouter_sejour(creer_reservation(creer_client("Séjour à retrouver")), chambre, jour, jour + timedelta(days=2))
    position_planning.update(jour=jour.isoformat(), fraction=0.25, haut=217)

    await user.open("/")
    await user.should_see("Séjour à retrouver", retries=20)
    grille = _grille(user)
    debut = date.fromisoformat(grille.props["debut"])
    assert debut + timedelta(days=int(grille.props["ancre_index"])) == jour
    assert int(grille.props["ancre_offset"]) == 22
    assert int(grille.props["scroll_top"]) == 217

    position_planning["jour"] = "date invalide"
    await user.open("/")
    await user.should_see(marker="grille-planning")
    await _attendre_fenetre(user, 121)
    grille = _grille(user)
    debut = date.fromisoformat(grille.props["debut"])
    assert debut + timedelta(days=int(grille.props["ancre_index"])) == date.today() - timedelta(days=1)
    assert int(grille.props["ancre_offset"]) == 0
    assert int(grille.props["scroll_top"]) == 0


async def test_le_zoom_du_planning_est_limite_a_la_vue_en_cours(user: User, base, position_planning) -> None:
    await _connecter(user, base)
    creer_chambre("101", 1)

    await user.open("/")
    await user.should_see(marker="grille-planning")
    await _attendre_fenetre(user, 121)
    assert next(iter(user.find(marker="zoom-planning").elements)).value == "normal"
    assert _grille(user).props["col_px"] == 88

    next(iter(user.find(marker="zoom-planning").elements)).set_value("compact")
    for _ in range(20):
        if _grille(user).props["col_px"] == 48:
            break
        await asyncio.sleep(0.05)

    await user.open("/")
    await user.should_see(marker="grille-planning")
    await _attendre_fenetre(user, 121)
    assert next(iter(user.find(marker="zoom-planning").elements)).value == "normal"
    assert _grille(user).props["col_px"] == 88

    next(iter(user.find(marker="zoom-planning").elements)).set_value("large")
    for _ in range(20):
        if _grille(user).props["col_px"] == 144:
            break
        await asyncio.sleep(0.05)

    jour = date.today() + timedelta(days=10)
    position_planning.update(jour=jour.isoformat(), fraction=0.25, haut=0)
    await user.open("/")
    await user.should_see(marker="grille-planning")
    await _attendre_fenetre(user, 121)
    for _ in range(30):
        if int(_grille(user).props.get("ancre_offset", 0)) == 22:
            break
        await asyncio.sleep(0.05)
    assert next(iter(user.find(marker="zoom-planning").elements)).value == "normal"
    assert _grille(user).props["col_px"] == 88
    assert int(_grille(user).props["ancre_offset"]) == 22


async def test_le_planning_optimise_son_entete_sa_largeur_et_ses_dates(user: User, base) -> None:
    from ma_receptionniste.pages.theme import date_longue

    await _connecter(user, base)
    creer_chambre("101", 1)

    await user.open("/")
    await user.should_see(marker="conteneur-planning")
    await user.should_see(marker="afficher-menu")
    await user.should_not_see(marker="periode-planning")
    await user.should_not_see(date_longue(date.today()))

    bouton_delogement = next(iter(user.find("Délogement : OFF").elements))
    bouton_nouvelle = next(iter(user.find("Nouvelle réservation").elements))
    bouton_menu = next(iter(user.find(marker="afficher-menu").elements))
    assert bouton_nouvelle.parent_slot.parent is bouton_delogement.parent_slot.parent
    assert bouton_menu.parent_slot.parent is bouton_delogement.parent_slot.parent
    assert bouton_menu.parent_slot.children[0] is bouton_menu

    user.find(marker="afficher-menu").click()
    tiroir = next(iter(user.find(ui.left_drawer).elements))
    assert tiroir.value is False
    assert bouton_menu.props.get("icon") == "menu"

    user.find(marker="afficher-menu").click()
    assert tiroir.value is True
    assert bouton_menu.props.get("icon") == "menu_open"

    conteneur_page = next(
        element
        for element in user.client.elements.values()
        if isinstance(element, ui.column) and "px-2" in element.classes
    )
    assert "max-w-[1400px]" not in conteneur_page.classes
    assert not any(
        isinstance(element, ui.label) and element.text == "Planning"
        for element in conteneur_page.descendants()
    )

    from pathlib import Path

    import ma_receptionniste.pages.composants.planning_vue as planning_vue

    grille = _grille(user)
    assert len(grille.props["jours"]) == int(grille.props["nb_jours"])
    js_grille = (Path(planning_vue.__file__).parent / "planning_grille.js").read_text(encoding="utf-8")
    assert "top-6" in js_grille and "h-7" in js_grille


async def test_produits_recurrents_affiche_liste_unique_et_colore_chaque_case_de_sejour(user: User, base) -> None:
    user_id = await _connecter(user, base)
    jour_1 = date.today()
    jour_2 = jour_1 + timedelta(days=1)
    jour_3 = jour_1 + timedelta(days=2)
    depart = jour_1 + timedelta(days=3)
    c101 = creer_chambre("101", 1)
    c102 = creer_chambre("102", 2)

    await user.open("/")
    await user.should_see("Délogement : OFF")
    await user.should_see(marker="produits-recurrents-planning")
    bouton_delogement = next(iter(user.find("Délogement : OFF").elements))
    bouton_produits = next(iter(user.find(marker="produits-recurrents-planning").elements))
    barre = bouton_delogement.parent_slot.parent
    assert bouton_produits.parent_slot.parent is barre
    enfants = list(barre.default_slot.children)
    assert enfants.index(bouton_produits) == enfants.index(bouton_delogement) + 1
    with user.scope(marker="menu-produits-recurrents"):
        await user.should_see("Aucun produit récurrent")

    pdj = creer_produit("Petit-Déjeuner", 1000, recurrent=True)
    parking = creer_produit("Parking", 1000, recurrent=True)
    inactif = creer_produit("Demi-pension", 2500, recurrent=True)
    definir_produit_actif(inactif, False)
    creer_produit("Café", 300, recurrent=False)

    res_1 = creer_reservation(creer_client("Dupont"))
    s1 = ajouter_sejour(res_1, c101, jour_1, depart)
    ligne_pdj_1 = ajouter_consommation_produit(res_1, pdj, 2, user_id=user_id)
    ligne_pdj_2 = ajouter_consommation_produit(res_1, pdj, 1, user_id=user_id)
    modifier_dates_consommation(res_1, ligne_pdj_1, c101, user_id, jour=jour_2, coche=False)
    modifier_dates_consommation(res_1, ligne_pdj_2, c101, user_id, jour=jour_1, coche=False)
    modifier_dates_consommation(res_1, ligne_pdj_2, c101, user_id, jour=jour_2, coche=False)
    ajouter_consommation_produit(res_1, parking, 1, user_id=user_id)

    res_2 = creer_reservation(creer_client("Martin"))
    s2 = ajouter_sejour(res_2, c102, jour_1, jour_3)
    ligne_parking = ajouter_consommation_produit(res_2, parking, user_id=user_id)
    modifier_dates_consommation(res_2, ligne_parking, c102, user_id, jour=jour_1, coche=False)

    def _cliquer_option(nom: str) -> None:
        for element in user.find(marker="option-produit-recurrent").elements:
            if element.props.get("data-produit-recurrent") == nom:
                marque_unique = next(m for m in element._markers if m != "option-produit-recurrent")
                user.find(marker=marque_unique).click()
                return
        raise AssertionError(f"Option {nom!r} introuvable")

    def _case(sejour_id: int, jour: date) -> tuple[str, str]:
        grille = _grille(user)
        sejour = _sejour_grille(user, sejour_id)
        cases = {case["jour"]: case["qte"] for case in (sejour.get("nuits_cases") or ())}
        qte = cases[jour.isoformat()]
        couleur_produit = grille.props.get("couleur_produit")
        couleur = couleur_produit[0] if qte > 0 and couleur_produit else "#E2E8F0"
        return str(qte), couleur

    await user.open("/")
    await user.should_see("📁 Dupont")
    await user.should_see("📁 Martin")
    await _attendre_fenetre(user, 121)
    options = sorted(
        element.props["data-produit-recurrent"]
        for element in user.find(marker="option-produit-recurrent").elements
    )
    assert options == ["Parking", "Petit-Déjeuner"]

    _cliquer_option("Petit-Déjeuner")
    await user.should_see("Produits récurrents : Petit-Déjeuner")
    await user.should_see(marker="effacer-produit-recurrent")

    q1_j1, col_pdj = _case(s1, jour_1)
    q1_j2, col_zero = _case(s1, jour_2)
    q1_j3, col_pdj_j3 = _case(s1, jour_3)
    q2_j1, col_s2_j1 = _case(s2, jour_1)
    q2_j2, col_s2_j2 = _case(s2, jour_2)
    assert (q1_j1, q1_j2, q1_j3) == ("2", "0", "3")
    assert (q2_j1, q2_j2) == ("0", "0")
    assert col_pdj == col_pdj_j3
    assert col_pdj != col_zero
    assert col_s2_j1 == col_zero
    assert col_s2_j2 == col_zero
    resp_produit = await user.http_client.get(
        f"/_planning/infobulle/sejour/{s1}",
        params={"produit": "Petit-Déjeuner", "jour": jour_3.isoformat()},
    )
    assert resp_produit.status_code == 200
    assert "Petit-Déjeuner : 3" in _texte_infobulle(resp_produit.json()["html"])

    # Sélection unique : choisir Parking remplace Petit-Déjeuner avec une couleur distincte.
    _cliquer_option("Parking")
    await user.should_see("Produits récurrents : Parking")

    p1_j1, col_parking = _case(s1, jour_1)
    p1_j2, col_parking_2 = _case(s1, jour_2)
    p1_j3, col_parking_3 = _case(s1, jour_3)
    p2_j1, col_p2_j1 = _case(s2, jour_1)
    p2_j2, col_p2_j2 = _case(s2, jour_2)
    assert (p1_j1, p1_j2, p1_j3) == ("1", "1", "1")
    assert (p2_j1, p2_j2) == ("0", "1")
    assert col_parking == col_parking_2 == col_parking_3 == col_p2_j2
    assert col_parking != col_zero
    assert col_parking != col_pdj
    assert col_p2_j1 == col_zero

    # Le zoom conserve le produit sélectionné.
    next(iter(user.find(marker="zoom-planning").elements)).set_value("compact")
    for _ in range(20):
        if _grille(user).props.get("col_px") == 48:
            break
        await asyncio.sleep(0.05)
    await user.should_see("Produits récurrents : Parking")
    assert _case(s2, jour_2)[0] == "1"

    # Activer le mode Délogement réinitialise la vue produit récurrent.
    user.find("Délogement : OFF").click()
    await user.should_see("Délogement : ON")
    await user.should_not_see(marker="effacer-produit-recurrent")
    await user.should_see("📁 Dupont")
    user.find("Annuler").click()
    await user.should_see("Délogement : OFF")

    # Sélectionner à nouveau puis réinitialiser via « Aucun » et via le bouton effacer.
    _cliquer_option("Petit-Déjeuner")
    await user.should_see("Produits récurrents : Petit-Déjeuner")

    user.find(marker="option-produit-recurrent-aucun").click()
    await user.should_not_see(marker="effacer-produit-recurrent")
    await user.should_see("📁 Dupont")
    assert _grille(user).props["reglages"]["afficher_reglement"] is True
    assert _sejour_grille(user, s1)["nuits_cases"] is None

    _cliquer_option("Parking")
    await user.should_see("Produits récurrents : Parking")
    user.find(marker="effacer-produit-recurrent").click()
    await user.should_not_see(marker="effacer-produit-recurrent")
    await user.should_see("📁 Dupont")


async def test_entete_du_jour_est_mise_en_evidence_en_degrade_rouge_gris(user: User, base) -> None:
    from pathlib import Path

    import ma_receptionniste.pages.composants.planning_vue as planning_vue
    from ma_receptionniste.pages.planning import _CSS_PLANNING

    await _connecter(user, base)
    creer_chambre("101", 1)

    await user.open("/")
    await user.should_see(marker="grille-planning")
    await _attendre_fenetre(user, 121)
    grille = _grille(user)
    debut = date.fromisoformat(grille.props["debut"])
    index_aujourdhui = (date.today() - debut).days

    jours = grille.props["jours"]
    assert len(jours) == int(grille.props["nb_jours"])
    assert jours[index_aujourdhui]["auj"] is True
    assert all(jour["auj"] is False for i, jour in enumerate(jours) if i != index_aujourdhui)

    js_grille = (Path(planning_vue.__file__).parent / "planning_grille.js").read_text(encoding="utf-8")
    assert "entete-jour-aujourdhui" in js_grille
    assert "text-white" in js_grille and "text-ardoise" in js_grille
    assert ".entete-jour-aujourdhui" in _CSS_PLANNING
    assert "linear-gradient(" in _CSS_PLANNING


async def test_infobulle_sejour_mini_carte_structuree_et_masquage_options_par_defaut(user: User, base) -> None:
    user_id = await _connecter(user, base)
    jour = date.today()
    fin = jour + timedelta(days=2)

    type_double = creer_type_chambre("Double")
    type_suite = creer_type_chambre("Suite")
    c101 = creer_chambre("101", 1, type_chambre_id=type_double)
    c102 = creer_chambre("102", 2, type_chambre_id=type_suite)

    client_id = creer_client("Dupont Titulaire")
    with Session(base) as session:
        client = session.get(Client, client_id)
        client.telephone = "0611223344"
        client.email = "dupont@example.com"
        client.pays = "France"
        client.notes = "Note confidentielle client"
        session.commit()

    res_id = creer_reservation(client_id)
    s1 = ajouter_sejour(
        res_id,
        c101,
        jour,
        fin,
        adultes=2,
        enfants=1,
        prix_nuit_centimes=9000,
        type_chambre_id=type_suite,
    )
    s2 = ajouter_sejour(res_id, c102, jour, jour + timedelta(days=1), prix_nuit_centimes=12000)
    definir_arrivee_sejour(s1, True)
    enregistrer_fiche(
        res_id,
        user_id,
        {
            "statut": StatutReservation.confirmee.value,
            "nom_occupant": "Dupont Occupant",
            "partenaire": "Booking.com",
            "numero_reservation_partenaire": "BK-9988",
            "heure_check_in": "16:30",
            "heure_check_out": "11:00",
            "notes": "Lit bébé demandé",
            "facturation": "Société Facture",
        },
    )
    with Session(base) as session:
        reservation = session.get(Reservation, res_id)
        reservation.notes_internes = "Prévenir la gouvernante"
        reservation.numero_facture = 77
        session.commit()

    pdj = creer_produit("Petit-Déjeuner", 1000, recurrent=True)
    cafe = creer_produit("Café", 300, recurrent=False)
    ajouter_consommation_produit(res_id, pdj, 2, user_id=user_id)
    ajouter_consommation_produit(res_id, cafe, 2, user_id=user_id)
    ajouter_reglement(res_id, ModeReglement.carte.value, 10000, user_id=user_id)

    tag_vip = creer_etiquette("VIP", "#f59e0b")
    ajouter_etiquette_sejour(s1, tag_vip)
    creer_evenement(
        date_debut=jour,
        date_fin=jour,
        importance=ImportanceEvenement.attention,
        note="Travaux façade",
        bloquer_reservations=False,
        chambres_ids=[c101],
    )

    await user.open("/")
    await user.should_see("▶️ Dupont Occupant", retries=20)

    resp_s1 = await user.http_client.get(f"/_planning/infobulle/sejour/{s1}")
    assert resp_s1.status_code == 200
    texte_s1 = _texte_infobulle(resp_s1.json()["html"])
    for attendu in (
        "▶️ Dupont Occupant",
        "Confirmé",
        "Arrivé",
        "2 nuits",
        "Ch. 101 (Double)",
        "Type réservé : Suite",
        "Groupe · 2 chambres (101, 102)",
        "2 adultes, 1 enfant",
        "Check-in 16:30 · Check-out 11:00",
        "Booking.com · Réf. BK-9988",
        "Reste à régler",
        "Total",
        "Réglé",
        "Chambre : 90,00",
        "Produits : Petit-Déjeuner (2/j)",
        "Extras : Café ×2",
        "VIP",
        "Notes : Lit bébé demandé",
        "Notes internes : Prévenir la gouvernante",
        "Travaux façade",
    ):
        assert attendu in texte_s1
    for masque in (
        "0611223344",
        "dupont@example.com",
        "Note confidentielle client",
        "Société Facture",
        "Facture n° 77",
    ):
        assert masque not in texte_s1

    resp_s2 = await user.http_client.get(f"/_planning/infobulle/sejour/{s2}")
    assert resp_s2.status_code == 200
    assert "Attendu" in _texte_infobulle(resp_s2.json()["html"])


async def test_infobulle_sejour_forfait_affiche_prix_approximatif_par_nuit(user: User, base) -> None:
    await _connecter(user, base)
    jour = date.today()
    c101 = creer_chambre("101", 1)
    res_id = creer_reservation(creer_client("Forfait Client"))
    sejour_id = ajouter_sejour(res_id, c101, jour, jour + timedelta(days=3), prix_nuit_centimes=0)
    with Session(base) as session:
        sejour = session.get(Sejour, sejour_id)
        assert sejour is not None
        sejour.montant_total_centimes = 25000
        session.commit()

    await user.open("/")
    await user.should_see("📁 Forfait Client", retries=20)

    resp = await user.http_client.get(f"/_planning/infobulle/sejour/{sejour_id}")
    assert resp.status_code == 200
    texte = _texte_infobulle(resp.json()["html"])
    assert "Séjour : 250,00 € (forfait) · ≈ 83,33 €/nuit" in texte


async def test_infobulle_vue_produits_recurrents_affiche_bandeau_et_details_sejour(user: User, base) -> None:
    user_id = await _connecter(user, base)
    jour = date.today()
    fin = jour + timedelta(days=2)
    c101 = creer_chambre("101", 1)
    res_id = creer_reservation(creer_client("Martin"))
    s1 = ajouter_sejour(res_id, c101, jour, fin, adultes=2, enfants=1)
    enregistrer_fiche(res_id, user_id, {"notes": "Sans gluten pour 1 personne"})
    pdj = creer_produit("Petit-Déjeuner", 1000, recurrent=True)
    ajouter_consommation_produit(res_id, pdj, 2, user_id=user_id)

    await user.open("/")
    await user.should_see("📁 Martin", retries=20)
    for element in user.find(marker="option-produit-recurrent").elements:
        if element.props.get("data-produit-recurrent") == "Petit-Déjeuner":
            marque_unique = next(m for m in element._markers if m != "option-produit-recurrent")
            user.find(marker=marque_unique).click()
            break
    await user.should_see("Produits récurrents : Petit-Déjeuner")

    resp = await user.http_client.get(
        f"/_planning/infobulle/sejour/{s1}",
        params={"produit": "Petit-Déjeuner", "jour": jour.isoformat()},
    )
    assert resp.status_code == 200
    texte = _texte_infobulle(resp.json()["html"])
    assert "Petit-Déjeuner : 2" in texte
    assert "📁 Martin" in texte
    assert "2 adultes, 1 enfant" in texte
    assert "Notes : Sans gluten pour 1 personne" in texte


async def test_infobulle_chambre_affiche_details_et_suit_le_basculement_d_etat(user: User, base) -> None:
    await _connecter(user, base)
    type_double = creer_type_chambre("Double", prix_defaut=110.0)
    enregistrer_type_chambre(type_double, "Double", None, 110.0, 80.0, False, description="Balcon côté cour")
    occ_id = creer_occupation_chambre(2, "1 lit double")
    virt_id = creer_chambre_virtuelle(type_double, "DBL", 110.0, 80.0)
    chambre_id = creer_chambre(
        "201",
        1,
        type_chambre_id=type_double,
        occupation_chambre_id=occ_id,
        etage=2,
        chambres_virtuelles_ids=[virt_id],
    )

    await user.open("/")
    await user.should_see(marker="grille-planning", retries=20)
    grille = _grille(user)
    assert grille.props["reglages"]["infobulle_chambre_en_tete"] is True

    resp_ch = await user.http_client.get(f"/_planning/infobulle/chambre/{chambre_id}")
    assert resp_ch.status_code == 200
    texte_ch = _texte_infobulle(resp_ch.json()["html"])
    for attendu in (
        "Chambre 201",
        "Non prête",
        "Étage 2 · Double",
        "Balcon côté cour",
        "Tarif par défaut : 110,00",
        "Capacité : 2 pers. · 1 lit double",
        "Chambres virtuelles : DBL",
    ):
        assert attendu in texte_ch

    user.find(marker="grille-planning").trigger("basculer_etat", args={"chambre_id": chambre_id})
    for _ in range(40):
        if _chambre_grille(user, chambre_id)["etat"] == EtatChambre.pret.value:
            break
        await asyncio.sleep(0.05)
    assert _chambre_grille(user, chambre_id)["etat_label"] == "Prête"
    resp_ch_apres = await user.http_client.get(f"/_planning/infobulle/chambre/{chambre_id}")
    assert resp_ch_apres.status_code == 200
    texte_ch_apres = _texte_infobulle(resp_ch_apres.json()["html"])
    assert "Prête" in texte_ch_apres
    assert "Non prête" not in texte_ch_apres
    assert _grille(user) is grille


async def test_reduire_colonne_chambre_laisse_seulement_le_numero_et_memorise_l_etat(user: User, base) -> None:
    from pathlib import Path

    import ma_receptionniste.pages.composants.planning_vue as planning_vue
    from ma_receptionniste.pages.planning import _CSS_PLANNING
    from ma_receptionniste.pages.theme import MOIS

    await _connecter(user, base)
    aujourd_hui = date.today()
    type_double = creer_type_chambre("Double")
    c101 = creer_chambre("101", 1, type_chambre_id=type_double)
    creer_chambre("102", 2)
    ajouter_sejour(
        creer_reservation(creer_client("Dupont")),
        c101,
        aujourd_hui,
        aujourd_hui + timedelta(days=2),
    )

    await user.open("/")
    await user.should_see("📁 Dupont", retries=20)
    await _attendre_fenetre(user, 121)

    grille = _grille(user)
    assert grille.props["largeur_chambre"] == 208
    assert grille.props["colonne_reduite"] is False
    assert grille.style["--planning-largeur-chambre"] == "208px"

    await user.should_see("Chambre")
    await user.should_see("101")
    await user.should_see("102")
    await user.should_see("Double")
    mois_courant = f"{MOIS[aujourd_hui.month - 1].capitalize()} {aujourd_hui.year}"
    await user.should_see(mois_courant)

    vue_dir = Path(planning_vue.__file__).parent
    js_grille = (vue_dir / "planning_grille.js").read_text(encoding="utf-8")
    js_sejour = (vue_dir / "planning_sejour.js").read_text(encoding="utf-8")
    assert ".planning-sticky-apres-chambre" in _CSS_PLANNING
    assert "var(--planning-largeur-chambre" in _CSS_PLANNING
    assert "planning-sticky-apres-chambre" in js_grille
    assert "planning-sticky-apres-chambre" in js_sejour
    assert "gridTemplateColumns" in js_grille and "largeur_chambre" in js_grille

    user.find(marker="grille-planning").trigger("basculer_colonne", args={"reduite": True})
    for _ in range(40):
        if _grille(user).props.get("colonne_reduite") is True:
            break
        await asyncio.sleep(0.05)

    assert _grille(user) is grille
    assert grille.props["largeur_chambre"] == 48
    assert grille.props["colonne_reduite"] is True
    assert grille.style["--planning-largeur-chambre"] == "48px"

    await user.should_not_see("Chambre")
    await user.should_not_see("Double")
    await user.should_see("101")
    await user.should_see("102")

    resp_ch_101 = await user.http_client.get(f"/_planning/infobulle/chambre/{c101}")
    assert resp_ch_101.status_code == 200
    texte_ch_101 = _texte_infobulle(resp_ch_101.json()["html"])
    assert "Chambre 101" in texte_ch_101
    assert "Double" in texte_ch_101

    next(iter(user.find(marker="zoom-planning").elements)).set_value("compact")
    for _ in range(30):
        if _grille(user).props.get("col_px") == 48:
            break
        await asyncio.sleep(0.05)
    assert _grille(user).props["col_px"] == 48
    assert _grille(user).props["largeur_chambre"] == 48
    assert _grille(user).props["colonne_reduite"] is True
    assert _grille(user).style["--planning-largeur-chambre"] == "48px"
    await user.should_not_see("Chambre")
    await user.should_not_see("Double")

    await user.open("/clients")
    await user.open("/")
    await user.should_see(marker="grille-planning", retries=20)
    await _attendre_fenetre(user, 121)
    grille_reouverte = _grille(user)
    assert grille_reouverte.props["largeur_chambre"] == 48
    assert grille_reouverte.props["colonne_reduite"] is True
    assert grille_reouverte.style["--planning-largeur-chambre"] == "48px"
    await user.should_not_see("Chambre")
    await user.should_not_see("Double")
    await user.should_see("101")
    await user.should_see("102")

    user.find(marker="grille-planning").trigger("basculer_colonne", args={"reduite": False})
    for _ in range(40):
        if _grille(user).props.get("colonne_reduite") is False:
            break
        await asyncio.sleep(0.05)

    assert _grille(user) is grille_reouverte
    assert grille_reouverte.props["largeur_chambre"] == 208
    assert grille_reouverte.props["colonne_reduite"] is False
    assert grille_reouverte.style["--planning-largeur-chambre"] == "208px"
    await user.should_see("Chambre")
    await user.should_see("Double")
    await user.should_see("101")
    await user.should_see("102")


async def test_mode_fantome_affiche_et_permet_le_delogement_des_annulees_et_no_show(user: User, base) -> None:
    user_id = await _connecter(user, base)
    lundi = date.today() - timedelta(days=date.today().weekday())
    fin = lundi + timedelta(days=3)
    c101 = creer_chambre("101", 1)
    c102 = creer_chambre("102", 2)

    r_actif = creer_reservation(creer_client("Client Actif"))
    s_actif = ajouter_sejour(r_actif, c101, lundi, fin, user_id=user_id)

    r_annul = creer_reservation(creer_client("Client Annule"))
    s_annul = ajouter_sejour(r_annul, c101, lundi, fin, user_id=user_id)
    annuler_reservation(r_annul, user_id, motif="Annulation test")

    r_ns = creer_reservation(creer_client("Client NoShow"))
    s_ns = ajouter_sejour(r_ns, c102, lundi, fin, user_id=user_id)
    declarer_no_show(r_ns, user_id, motif="Absent")

    await user.open("/")
    await user.should_see("Client Actif", retries=20)
    await _attendre_fenetre(user, 121)
    await user.should_not_see("Client Annule")
    await user.should_not_see("Client NoShow")

    # Activation du mode fantôme via le toggle
    user.find(marker="toggle-annulees-planning").click()
    await user.should_see("Client Annule", retries=20)
    await user.should_see("Client NoShow", retries=20)
    # Le séjour actif reste au-dessus du fantôme en chevauchement
    assert _sejour_grille(user, s_actif)["row"] < _sejour_grille(user, s_annul)["row"]
    fantomes = [s for s in _grille(user).props.get("sejours", []) if s.get("inactif")]
    assert {s["id"] for s in fantomes} == {s_annul, s_ns}
    assert all(s.get("statut") in ("annulee", "no_show") for s in fantomes)

    # Le délogement d'un séjour fantôme est autorisé et persiste en base
    user.find("Délogement : OFF").click()
    await user.should_see("Délogement : ON")
    assert _chambre_affichee(user, s_actif) == c101
    assert _chambre_affichee(user, s_annul) == c101
    assert _chambre_affichee(user, s_ns) == c102
    user.find(marker="grille-planning").trigger("drop", args={"sejour_id": s_annul, "chambre_id": c102})
    await _attendre_chambre(user, s_annul, c102)
    user.find("Délogement : ON").click()
    await user.should_see("Délogement : OFF")
    await user.should_see("1 séjour délogé", retries=20)
    assert _sejour_en_base(s_annul).chambre_id == c102

    # Désactivation du toggle -> les fantômes redisparaissent
    user.find(marker="toggle-annulees-planning").click()
    await user.should_not_see("Client Annule", retries=20)
    await user.should_not_see("Client NoShow")


async def test_grille_planning_sans_q_tooltip_ni_rebuild_au_zoom_ou_aujourd_hui(user: User, base) -> None:
    from ma_receptionniste.pages.composants.planning_vue import PlanningGrille

    await _connecter(user, base)
    aujourd_hui = date.today()
    c101 = creer_chambre("101", 1)
    c102 = creer_chambre("102", 2)
    for idx, ch in enumerate((c101, c102), start=1):
        ajouter_sejour(
            creer_reservation(creer_client(f"Client {idx}")),
            ch,
            aujourd_hui,
            aujourd_hui + timedelta(days=3),
        )

    resp_html = await user.http_client.get("/")
    assert resp_html.status_code == 200
    html = resp_html.text
    for dep in ("planning_entete_chambre", "planning_sejour", "planning_infobulle"):
        assert f'"{dep}"' in html
    urls_vue = sorted(
        set(
            re.findall(
                r'"(/_nicegui/[^"]+/planning_(?:grille|entete_chambre|sejour|infobulle)\.js)"',
                html,
            )
        )
    )
    assert len(urls_vue) == 4
    for url_js in urls_vue:
        resp_js = await user.http_client.get(url_js)
        assert resp_js.status_code == 200
        assert "export default" in resp_js.text

    await user.open("/")
    await user.should_see(marker="grille-planning", retries=20)
    await _attendre_fenetre(user, 121)
    grille = _grille(user)

    # Un seul élément PlanningGrille et zéro ui.tooltip dans la grille.
    grilles = [el for el in user.client.elements.values() if isinstance(el, PlanningGrille)]
    assert grilles == [grille]
    tooltips_grille = [
        el
        for el in user.client.elements.values()
        if isinstance(el, ui.tooltip) and el in grille.descendants()
    ]
    assert len(tooltips_grille) == 0

    # Le zoom sur la fenêtre courante met à jour la grille en place sans la reconstruire.
    next(iter(user.find(marker="zoom-planning").elements)).set_value("compact")
    for _ in range(20):
        if _grille(user).props.get("col_px") == 48:
            break
        await asyncio.sleep(0.05)
    assert _grille(user) is grille
    assert grille.props["col_px"] == 48
    assert grille.style["--planning-largeur-jour"] == "48px"

    # Réduire la colonne chambre après zoom conserve le col_px actif (48px).
    user.find(marker="grille-planning").trigger("basculer_colonne", args={"reduite": True})
    for _ in range(20):
        if _grille(user).props.get("colonne_reduite") is True:
            break
        await asyncio.sleep(0.05)
    assert _grille(user) is grille
    assert grille.props["largeur_chambre"] == 48
    assert grille.style["--planning-largeur-chambre"] == "48px"
    assert grille.style["--planning-largeur-jour"] == "48px"

    # Cliquer sur « Aujourd'hui » dans la fenêtre initiale ne reconstruit pas la grille.
    user.find(marker="planning-suivant").click()
    await asyncio.sleep(0.05)
    user.find("Aujourd'hui").click()
    await asyncio.sleep(0.05)
    assert _grille(user) is grille


async def test_planning_chargement_deux_temps_etend_fenetre_sans_saut(user: User, base, position_planning) -> None:
    await _connecter(user, base)
    aujourd_hui = date.today()
    c101 = creer_chambre("101", 1)
    ajouter_sejour(
        creer_reservation(creer_client("ProcheJ1")),
        c101,
        aujourd_hui + timedelta(days=1),
        aujourd_hui + timedelta(days=3),
    )
    ajouter_sejour(
        creer_reservation(creer_client("LointainJ60")),
        c101,
        aujourd_hui + timedelta(days=60),
        aujourd_hui + timedelta(days=62),
    )
    ajouter_sejour(
        creer_reservation(creer_client("SautReload")),
        c101,
        aujourd_hui + timedelta(days=180),
        aujourd_hui + timedelta(days=182),
    )

    # Temps 1 : la réponse HTTP initiale contient uniquement la fenêtre rapide (35 jours).
    resp_html = await user.http_client.get("/")
    assert resp_html.status_code == 200
    m_jours = re.search(r'"nb_jours"\s*:\s*(\d+)', resp_html.text)
    assert m_jours is not None and int(m_jours.group(1)) == 35
    assert "ProcheJ1" in resp_html.text
    assert "LointainJ60" not in resp_html.text

    # Ouverture interactive : le temps 2 étend la même grille à 121 jours sans changer ancre_seq.
    await user.open("/")
    await user.should_see("ProcheJ1", retries=20)
    grille = _grille(user)
    await _attendre_fenetre(user, 121)
    assert _grille(user) is grille
    assert int(grille.props["nb_jours"]) == 121
    assert int(grille.props["ancre_seq"]) == 0
    debut_complet = date.fromisoformat(grille.props["debut"])
    assert debut_complet == aujourd_hui - timedelta(days=30)
    assert debut_complet + timedelta(days=int(grille.props["ancre_index"])) == aujourd_hui - timedelta(days=1)
    await user.should_see("LointainJ60")

    # Reload avec position mémorisée hors temps 1 (+180j) : bascule directe sans écrasement par le temps 2.
    cible_reload = aujourd_hui + timedelta(days=180)
    position_planning.update(jour=cible_reload.isoformat(), fraction=0.5, haut=120)
    await user.open("/")
    await user.should_see("SautReload", retries=20)
    await asyncio.sleep(0.1)
    grille_reload = _grille(user)
    assert int(grille_reload.props["nb_jours"]) == 52
    debut_reload = date.fromisoformat(grille_reload.props["debut"])
    assert debut_reload + timedelta(days=int(grille_reload.props["ancre_index"])) == cible_reload
    assert int(grille_reload.props["ancre_offset"]) == 44
    assert int(grille_reload.props["scroll_top"]) == 120


async def test_clic_sejour_emet_navigation(user: User, base) -> None:
    await _connecter(user, base)
    aujourd_hui = date.today()
    c101 = creer_chambre("101", 1)
    res_id = creer_reservation(creer_client("Client Navigation"))
    sejour_id = ajouter_sejour(res_id, c101, aujourd_hui, aujourd_hui + timedelta(days=2))

    await user.open("/")
    await user.should_see("Client Navigation", retries=20)
    res_uuid = _sejour_grille(user, sejour_id)["reservation_uuid"]
    user.find(marker="grille-planning").trigger("ouvrir_reservation", args={"reservation_uuid": res_uuid})
    await user.should_see(f"Réservation n° {res_id}", retries=20)


async def test_endpoints_infobulle_auth_rls_et_delogement(user: User, base) -> None:
    from ma_receptionniste import auth
    from ma_receptionniste.models import Hotel, UtilisateurHotel
    from ma_receptionniste.tenant import contexte_hotel

    user_id = await _connecter(user, base)
    jour = date.today()
    c101 = creer_chambre("101", 1)
    c102 = creer_chambre("102", 2)
    s1 = ajouter_sejour(creer_reservation(creer_client("Hôtel A")), c101, jour, jour + timedelta(days=2))
    pdj = creer_produit("Petit-Déjeuner", 1000, recurrent=True)
    ajouter_consommation_produit(
        _sejour_en_base(s1).reservation_id,
        pdj,
        2,
        user_id=user_id,
    )

    # Création d'un second hôtel isolé par RLS.
    with Session(base) as session:
        session.info["global_session"] = True
        hotel_b = Hotel(slug="hotel-b-test", nom="Hôtel B", actif=True)
        session.add(hotel_b)
        session.commit()
        hotel_b_id = hotel_b.id
    from ma_receptionniste.db import get_session, initialiser_donnees_hotel

    with contexte_hotel(hotel_b_id):
        with get_session(hotel_b_id) as session:
            initialiser_donnees_hotel(session, hotel_b_id)
            session.commit()
        c_b = creer_chambre("B01", 1)
        s_b = ajouter_sejour(creer_reservation(creer_client("Hôtel B")), c_b, jour, jour + timedelta(days=2))

    # Accès au séjour/chambre de l'hôtel B refusé (404 sous RLS) depuis la session hôtel A.
    assert (await user.http_client.get(f"/_planning/infobulle/sejour/{s_b}")).status_code == 404
    assert (await user.http_client.get(f"/_planning/infobulle/chambre/{c_b}")).status_code == 404
    # Tentative de spoofing d'une chambre d'un autre hôtel via ?chambre_id= refusée (404).
    assert (
        await user.http_client.get(f"/_planning/infobulle/sejour/{s1}", params={"chambre_id": c_b, "deloge": "1"})
    ).status_code == 404

    # Brouillon de délogement valide vers c102.
    resp_deloge = await user.http_client.get(
        f"/_planning/infobulle/sejour/{s1}",
        params={"chambre_id": c102, "deloge": "1"},
    )
    assert resp_deloge.status_code == 200
    texte_deloge = _texte_infobulle(resp_deloge.json()["html"])
    assert "Ch. 102" in texte_deloge
    assert "Délogement en cours" in texte_deloge

    # Date hors séjour en mode produit récurrent -> 404.
    assert (
        await user.http_client.get(
            f"/_planning/infobulle/sejour/{s1}",
            params={"produit": "Petit-Déjeuner", "jour": (jour + timedelta(days=5)).isoformat()},
        )
    ).status_code == 404

    # Session verrouillée -> redirection vers /session/verrouillee.
    with user.client:
        auth.app.storage.user["echeance_session"] = 0.0
    resp_verr = await user.http_client.get(f"/_planning/infobulle/sejour/{s1}")
    assert resp_verr.status_code == 307
    assert resp_verr.headers["location"].startswith("/session/verrouillee?")

    # Utilisateur non authentifié -> redirection vers /login.
    with user.client:
        auth.logout_user()
    resp_anon = await user.http_client.get(f"/_planning/infobulle/sejour/{s1}")
    assert resp_anon.status_code == 307
    assert resp_anon.headers["location"].startswith("/login?")
    assert UtilisateurHotel.__tablename__ == "utilisateur_hotel"


async def test_chargement_planning_deduplique_auth_et_menu(user: User, base) -> None:
    from sqlalchemy import event

    await _connecter(user, base)
    creer_chambre("101", 1)

    requetes: list[str] = []

    def tracer(conn, cursor, statement, parameters, context, executemany):
        del conn, cursor, parameters, context, executemany
        requetes.append(statement)

    event.listen(base, "before_cursor_execute", tracer)
    try:
        await user.open("/")
        await user.should_see(marker="conteneur-planning", retries=20)
    finally:
        event.remove(base, "before_cursor_execute", tracer)

    selects_utilisateur = [q for q in requetes if "FROM utilisateur" in q and "utilisateur_hotel" not in q]
    selects_reglages = [q for q in requetes if "FROM parametres_planning" in q]
    assert len(selects_utilisateur) <= 1
    assert len(selects_reglages) <= 1


async def test_planning_centre_sur_jours_precedents_en_deux_temps_et_css_statique(user: User, base) -> None:
    from ma_receptionniste.models import ReglagesPlanning
    from ma_receptionniste.pages.planning import _CSS_PLANNING
    from ma_receptionniste.reglages_planning import enregistrer_reglages_planning

    await _connecter(user, base)
    aujourd_hui = date.today()
    creer_chambre("101", 1)
    enregistrer_reglages_planning(ReglagesPlanning(jours_avant=30, jours_apres=90, jours_precedents=4))

    assert ".planning-carte" in _CSS_PLANNING
    assert '[data-planning-scroll="1"]' in _CSS_PLANNING
    assert "overflow-x: auto;" in _CSS_PLANNING
    assert ".planning-grille-interne" in _CSS_PLANNING
    assert "display: grid;" in _CSS_PLANNING

    # Temps 1 : la réponse HTTP initiale ancre déjà la fenêtre rapide sur aujourd'hui - 4 jours.
    resp_html = await user.http_client.get("/")
    assert resp_html.status_code == 200
    assert "planning-carte" in resp_html.text
    m_debut = re.search(r'"debut"\s*:\s*"(\d{4}-\d{2}-\d{2})"', resp_html.text)
    m_jours = re.search(r'"nb_jours"\s*:\s*(\d+)', resp_html.text)
    m_ancre = re.search(r'"ancre_index"\s*:\s*(\d+)', resp_html.text)
    assert m_debut is not None and m_jours is not None and m_ancre is not None
    assert int(m_jours.group(1)) == 35
    assert date.fromisoformat(m_debut.group(1)) + timedelta(days=int(m_ancre.group(1))) == aujourd_hui - timedelta(
        days=4
    )

    # Temps 2 : la fenêtre étendue à 121 jours conserve ancre_seq=0 et ancre sur aujourd'hui - 4 jours.
    await user.open("/")
    await user.should_see(marker="grille-planning", retries=20)
    await _attendre_fenetre(user, 121)
    grille = _grille(user)
    debut_complet = date.fromisoformat(grille.props["debut"])
    assert debut_complet == aujourd_hui - timedelta(days=30)
    assert int(grille.props["nb_jours"]) == 121
    assert int(grille.props["ancre_seq"]) == 0
    assert debut_complet + timedelta(days=int(grille.props["ancre_index"])) == aujourd_hui - timedelta(days=4)


def test_planning_grille_js_reapplique_ancre_apres_layout_et_deux_temps() -> None:
    import json
    import shutil
    import subprocess
    from pathlib import Path

    import pytest

    if shutil.which("node") is None:
        pytest.skip("node absent de l'environnement")

    js_path = (
        Path(__file__).resolve().parents[1]
        / "src"
        / "ma_receptionniste"
        / "pages"
        / "composants"
        / "planning_vue"
        / "planning_grille.js"
    )
    script = f"""
import assert from "node:assert/strict";
import fs from "node:fs";

const stubUrl = "data:text/javascript,export%20default%20%7B%7D%3B";
const source = fs.readFileSync({json.dumps(str(js_path))}, "utf8")
  .replace('"planning_entete_chambre"', JSON.stringify(stubUrl))
  .replace('"planning_infobulle"', JSON.stringify(stubUrl))
  .replace('"planning_sejour"', JSON.stringify(stubUrl));

const listeners = new Map();
const observers = [];
let nextRafId = 1;
const rafQueue = new Map();
let styleCourant = {{ overflowX: "visible" }};

globalThis.window = {{
  addEventListener(name, fn) {{ listeners.set(name, fn); }},
  removeEventListener(name) {{ listeners.delete(name); }},
  getComputedStyle() {{ return styleCourant; }},
}};
globalThis.performance = {{ getEntriesByType() {{ return [{{ type: "navigate" }}]; }} }};
globalThis.sessionStorage = {{ getItem() {{ return null; }}, setItem() {{}}, removeItem() {{}} }};
globalThis.requestAnimationFrame = (fn) => {{
  const id = nextRafId++;
  rafQueue.set(id, fn);
  return id;
}};
globalThis.cancelAnimationFrame = (id) => {{ rafQueue.delete(id); }};
globalThis.ResizeObserver = class {{
  constructor(cb) {{ this.cb = cb; this.observed = new Set(); observers.push(this); }}
  observe(el) {{ this.observed.add(el); }}
  disconnect() {{ this.observed.clear(); }}
  trigger() {{ if (this.observed.size > 0) this.cb(); }}
}};

const {{ default: comp }} = await import(
  "data:text/javascript;base64," + Buffer.from(source, "utf8").toString("base64")
);

function flushRaf() {{
  const pending = [...rafQueue.entries()];
  rafQueue.clear();
  for (const [, fn] of pending) fn();
}}

async function tick() {{
  await Promise.resolve();
  await Promise.resolve();
}}

function makeScrollEl(initial = {{}}) {{
  let _left = 0;
  let _top = 0;
  return {{
    isConnected: true,
    dataset: {{}},
    clientWidth: initial.clientWidth ?? 1200,
    scrollWidth: initial.scrollWidth ?? 1200,
    clientHeight: initial.clientHeight ?? 600,
    scrollHeight: initial.scrollHeight ?? 1200,
    get scrollLeft() {{ return _left; }},
    set scrollLeft(val) {{
      if (styleCourant.overflowX === "visible") {{
        _left = 0;
        return;
      }}
      const maxX = Math.max(0, this.scrollWidth - this.clientWidth);
      _left = Math.max(0, Math.min(maxX, val));
    }},
    get scrollTop() {{ return _top; }},
    set scrollTop(val) {{
      const maxY = Math.max(0, this.scrollHeight - this.clientHeight);
      _top = Math.max(0, Math.min(maxY, val));
    }},
  }};
}}

function mountComponent(props, scrollEl) {{
  const vm = {{
    ...props,
    ...comp.data.call(props),
    $refs: {{ scrollEl, gridEl: {{}}, infobulle: {{ fermer() {{}}, invaliderChambre() {{}} }} }},
    $emit() {{}},
    $nextTick(fn) {{ return Promise.resolve().then(fn); }},
  }};
  for (const [k, fn] of Object.entries(comp.methods)) {{
    vm[k] = fn.bind(vm);
  }}
  comp.mounted.call(vm);
  return vm;
}}

async function updateProps(vm, patch) {{
  const prev = {{}};
  for (const k of Object.keys(patch)) {{
    prev[k] = vm[k];
    vm[k] = patch[k];
  }}
  for (const k of Object.keys(patch)) {{
    if (comp.watch[k]) comp.watch[k].call(vm, patch[k], prev[k]);
  }}
  await tick();
}}

// 1. CSS différé (overflowX="visible") puis Temps 2 avant disponibilité du layout -> ancre 29 * 88 = 2552
styleCourant = {{ overflowX: "visible" }};
const el1 = makeScrollEl({{ clientWidth: 1200, scrollWidth: 1200 }});
const vm1 = mountComponent({{
  debut: "2026-12-08",
  debut_weekday: 1,
  nb_jours: 35,
  aujourdhui: "2026-12-16",
  jours: [],
  groupes_mois: [],
  chambres: [],
  sejours: [],
  col_px: 88,
  largeur_chambre: 208,
  colonne_reduite: false,
  ancre_index: 7,
  ancre_offset: 0,
  scroll_top: 0,
  ancre_seq: 0,
  reglages: {{ surligner_week_ends: true, infobulles_actives: true, infobulle_delai_ms: 400 }},
}}, el1);
assert.equal(el1.scrollLeft, 0);
assert.equal(vm1.ancreEnAttente?.jour, "2026-12-15");

await updateProps(vm1, {{ debut: "2026-11-16", nb_jours: 121, ancre_index: 29 }});
assert.equal(el1.scrollLeft, 0);

styleCourant = {{ overflowX: "auto" }};
el1.scrollWidth = 208 + 121 * 88;
for (const obs of observers) obs.trigger();
assert.equal(el1.scrollLeft, 29 * 88);
assert.equal(vm1.ancreEnAttente, null);
comp.beforeUnmount.call(vm1);
observers.length = 0;
rafQueue.clear();

// 2. Écran ultrawide sur Temps 1 (scrollWidth <= clientWidth), puis Temps 2 élargit la grille -> 29 * 48
styleCourant = {{ overflowX: "auto" }};
const el2 = makeScrollEl({{ clientWidth: 2560, scrollWidth: 2320 }});
const vm2 = mountComponent({{
  debut: "2026-12-08",
  debut_weekday: 1,
  nb_jours: 35,
  aujourdhui: "2026-12-16",
  jours: [],
  groupes_mois: [],
  chambres: [],
  sejours: [],
  col_px: 48,
  largeur_chambre: 208,
  colonne_reduite: false,
  ancre_index: 7,
  ancre_offset: 0,
  scroll_top: 0,
  ancre_seq: 0,
  reglages: {{ surligner_week_ends: true, infobulles_actives: true, infobulle_delai_ms: 400 }},
}}, el2);
assert.equal(el2.scrollLeft, 0);
assert.equal(vm2.ancreEnAttente?.jour, "2026-12-15");

el2.scrollWidth = 6016;
await updateProps(vm2, {{ debut: "2026-11-16", nb_jours: 121, ancre_index: 29 }});
assert.equal(el2.scrollLeft, 29 * 48);
assert.equal(vm2.ancreEnAttente, null);
comp.beforeUnmount.call(vm2);
observers.length = 0;
rafQueue.clear();

// 3. Chargement normal + scroll utilisateur manuel, puis Temps 2 étend debut -> position utilisateur préservée
styleCourant = {{ overflowX: "auto" }};
const el3 = makeScrollEl({{ clientWidth: 1200, scrollWidth: 3288 }});
const vm3 = mountComponent({{
  debut: "2026-12-08",
  debut_weekday: 1,
  nb_jours: 35,
  aujourdhui: "2026-12-16",
  jours: [],
  groupes_mois: [],
  chambres: [],
  sejours: [],
  col_px: 88,
  largeur_chambre: 208,
  colonne_reduite: false,
  ancre_index: 7,
  ancre_offset: 0,
  scroll_top: 0,
  ancre_seq: 0,
  reglages: {{ surligner_week_ends: true, infobulles_actives: true, infobulle_delai_ms: 400 }},
}}, el3);
assert.equal(el3.scrollLeft, 7 * 88);
assert.equal(vm3.ancreEnAttente, null);

el3.dataset.ignoreScrollUntil = "0";
vm3.onWheel({{ deltaX: 384, deltaY: 0, ctrlKey: false, shiftKey: false, preventDefault() {{}} }});
el3.scrollLeft = 1000;
vm3.onScroll();
el3.scrollWidth = 10856;
await updateProps(vm3, {{ debut: "2026-11-16", nb_jours: 121, ancre_index: 29 }});
assert.equal(el3.scrollLeft, 1000 + 22 * 88);
comp.beforeUnmount.call(vm3);
observers.length = 0;
rafQueue.clear();

// 4. Mise à jour ancre_seq pendant que le CSS est différé -> réappliquée via ResizeObserver
styleCourant = {{ overflowX: "auto" }};
const el4 = makeScrollEl({{ clientWidth: 1200, scrollWidth: 10856, clientHeight: 600, scrollHeight: 1200 }});
const vm4 = mountComponent({{
  debut: "2026-11-16",
  debut_weekday: 0,
  nb_jours: 121,
  aujourdhui: "2026-12-16",
  jours: [],
  groupes_mois: [],
  chambres: [],
  sejours: [],
  col_px: 88,
  largeur_chambre: 208,
  colonne_reduite: false,
  ancre_index: 29,
  ancre_offset: 0,
  scroll_top: 0,
  ancre_seq: 0,
  reglages: {{ surligner_week_ends: true, infobulles_actives: true, infobulle_delai_ms: 400 }},
}}, el4);
assert.equal(el4.scrollLeft, 29 * 88);

styleCourant = {{ overflowX: "visible" }};
el4.scrollWidth = 1200;
await updateProps(vm4, {{ ancre_index: 50, ancre_offset: 12, scroll_top: 90, ancre_seq: 1 }});
assert.equal(el4.scrollLeft, 0);
assert.ok(vm4.ancreEnAttente !== null);

styleCourant = {{ overflowX: "auto" }};
el4.scrollWidth = 10856;
for (const obs of observers) obs.trigger();
flushRaf();
assert.equal(el4.scrollLeft, 50 * 88 + 12);
assert.equal(el4.scrollTop, 90);
assert.equal(vm4.ancreEnAttente, null);
comp.beforeUnmount.call(vm4);
"""
    resultat = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        check=False,
    )
    assert resultat.returncode == 0, f"Échec script Node:\\nSTDOUT:\\n{resultat.stdout}\\nSTDERR:\\n{resultat.stderr}"
