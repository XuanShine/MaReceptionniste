import asyncio
from datetime import date, timedelta

from nicegui import ui
from nicegui.testing import User
from sqlmodel import Session, select

from ma_receptionniste.auth import EmailDejaUtilise, register_user
from ma_receptionniste.consultations import fiche_sejour
from ma_receptionniste.db import get_session
from ma_receptionniste.models import Sejour, StatutReservation
from ma_receptionniste.models import User as Compte
from ma_receptionniste.saisie import (
    ajouter_sejour,
    creer_chambre,
    creer_client,
    creer_reservation,
    enregistrer_fiche,
)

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


def _chambre_affichee(user: User, sejour_id: int) -> int:
    assert user.client is not None
    for element in user.client.elements.values():
        if element.props.get("data-sejour-id") == str(sejour_id):
            parent = element.parent_slot.parent
            return int(parent.props["data-chambre-id"])
    raise AssertionError(f"Séjour {sejour_id} introuvable dans la grille")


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


def _a_lien_detail(user: User, reservation_id: int) -> bool:
    return any(lien.props.get("href") == f"/reservations/{reservation_id}" for lien in user.find(ui.link).elements)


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


async def test_delogement_est_off_par_defaut_et_ferme_le_detail_a_l_activation(user: User, base) -> None:
    await _connecter(user, base)
    lundi = date.today() - timedelta(days=date.today().weekday())
    c101 = creer_chambre("101", 1)
    res_id = creer_reservation(creer_client("Dupont"))
    ajouter_sejour(res_id, c101, lundi, lundi + timedelta(days=2))

    await user.open("/")
    await user.should_see("Délogement : OFF")
    await user.should_not_see("Annuler")

    await user.open(f"/reservations/{res_id}")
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
    user.find("Délogement : OFF").click()
    await user.should_see("Délogement : ON")
    assert _chambre_affichee(user, sejour_id) == c101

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


async def test_delogement_refuse_une_chambre_occupee_meme_hors_semaine_visible(user: User, base) -> None:
    await _connecter(user, base)
    lundi = date.today() - timedelta(days=date.today().weekday())
    c101 = creer_chambre("101", 1)
    c102 = creer_chambre("102", 2)
    sejour_id = ajouter_sejour(creer_reservation(creer_client("Long")), c101, lundi, lundi + timedelta(days=12))
    ajouter_sejour(
        creer_reservation(creer_client("Tardif")),
        c102,
        lundi + timedelta(days=9),
        lundi + timedelta(days=11),
    )

    await user.open("/")
    user.find("Délogement : OFF").click()
    await user.should_see("Délogement : ON")

    user.find(marker="grille-planning").trigger("drop", args={"sejour_id": sejour_id, "chambre_id": c102})
    await user.should_see("La chambre 102 est déjà occupée sur cette période")
    assert _chambre_affichee(user, sejour_id) == c101
    assert _sejour_en_base(sejour_id).chambre_id == c101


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
