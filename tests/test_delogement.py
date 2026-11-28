from datetime import date

import pytest
from sqlmodel import Session, select

from ma_receptionniste.consultations import fiche_sejour
from ma_receptionniste.db import get_session
from ma_receptionniste.models import Historique, Sejour, User
from ma_receptionniste.saisie import (
    ajouter_sejour,
    annuler_reservation,
    creer_chambre,
    creer_client,
    creer_reservation,
    deloger_sejours,
    verifier_delogements,
)
from ma_receptionniste.sejours import (
    BrouillonDelogement,
    ChambreOccupee,
    DeplacementEnAttente,
    SejourInvalide,
)

J10 = date(2026, 10, 10)
J12 = date(2026, 10, 12)
J14 = date(2026, 10, 14)
J15 = date(2026, 10, 15)
J20 = date(2026, 10, 20)
J22 = date(2026, 10, 22)


@pytest.fixture
def reception(base) -> int:
    with Session(base) as session:
        user = User(email="delogement@hotel-panorama.fr", nom="Réception", password_hash="x")
        session.add(user)
        session.commit()
        return user.id


def _nouvelle_res(nom: str) -> int:
    return creer_reservation(creer_client(nom))


def _lire_sejour(sejour_id: int) -> Sejour:
    with get_session() as session:
        sejour = session.get(Sejour, sejour_id)
        assert sejour is not None
        return sejour


def test_brouillon_enchaine_revient_a_l_origine_et_ignore_les_no_op() -> None:
    with pytest.raises(ValueError):
        DeplacementEnAttente(chambre_origine_id=101, chambre_cible_id=101)

    vide = BrouillonDelogement()
    assert vide.est_vide
    assert vide.nombre_modifications == 0
    assert vide.chambre_de(1, 101) == 101
    assert vide.deplacer(sejour_id=1, chambre_cible_id=101, chambre_origine_id=101) is vide

    un = vide.deplacer(sejour_id=1, chambre_cible_id=102, chambre_origine_id=101)
    assert not un.est_vide
    assert un.nombre_modifications == 1
    assert un.chambre_de(1, 101) == 102
    assert un.est_deplace(1)
    assert un.deplacer(sejour_id=1, chambre_cible_id=102, chambre_origine_id=101) is un

    chaine = un.deplacer(sejour_id=1, chambre_cible_id=103, chambre_origine_id=101)
    assert chaine.deplacements == {1: 103}
    assert chaine.nombre_modifications == 1

    retour = chaine.deplacer(sejour_id=1, chambre_cible_id=101, chambre_origine_id=101)
    assert retour.est_vide
    assert retour.deplacements == {}
    assert not retour.est_deplace(1)


def test_brouillon_produit_un_echange_net_via_chambre_tampon() -> None:
    brouillon = BrouillonDelogement()
    brouillon = brouillon.deplacer(sejour_id=1, chambre_cible_id=103, chambre_origine_id=101)
    brouillon = brouillon.deplacer(sejour_id=2, chambre_cible_id=101, chambre_origine_id=102)
    brouillon = brouillon.deplacer(sejour_id=1, chambre_cible_id=102, chambre_origine_id=101)

    assert brouillon.deplacements == {1: 102, 2: 101}
    assert brouillon.nombre_modifications == 2


def test_delogement_simple_ne_change_que_la_chambre_et_journalise(reception: int) -> None:
    c101 = creer_chambre("101", 1)
    c102 = creer_chambre("102", 2)
    res_id = _nouvelle_res("Dupont")
    sejour_id = ajouter_sejour(
        res_id,
        c101,
        J10,
        J12,
        nom_client="Mme Dupont",
        adultes=2,
        enfants=1,
        prix_nuit_centimes=9500,
        user_id=reception,
    )

    deplaces = deloger_sejours({sejour_id: c102}, user_id=reception)

    assert deplaces == 1
    sejour = _lire_sejour(sejour_id)
    assert sejour.chambre_id == c102
    assert (sejour.date_debut, sejour.date_fin) == (J10, J12)
    assert (sejour.adultes, sejour.enfants, sejour.prix_nuit_centimes) == (2, 1, 9500)
    assert sejour.nom_client == "Mme Dupont"
    fiche = fiche_sejour(res_id)
    assert fiche["historique"][0]["description"] == "Délogement : chambre 101 → chambre 102 du 10/10/2026 au 12/10/2026"
    assert fiche["historique"][0]["auteur"] == "Réception"


def test_echange_deux_chambres_et_cycle_trois_chambres(reception: int) -> None:
    c101 = creer_chambre("101", 1)
    c102 = creer_chambre("102", 2)
    c103 = creer_chambre("103", 3)
    s1 = ajouter_sejour(_nouvelle_res("Alice"), c101, J10, J14)
    s2 = ajouter_sejour(_nouvelle_res("Bob"), c102, J10, J14)
    s3 = ajouter_sejour(_nouvelle_res("Claire"), c103, J10, J14)

    assert deloger_sejours({s1: c102, s2: c101}, user_id=reception) == 2
    assert (_lire_sejour(s1).chambre_id, _lire_sejour(s2).chambre_id) == (c102, c101)

    assert deloger_sejours({s1: c103, s3: c101, s2: c102}, user_id=reception) == 3
    assert (_lire_sejour(s1).chambre_id, _lire_sejour(s2).chambre_id, _lire_sejour(s3).chambre_id) == (
        c103,
        c102,
        c101,
    )


def test_conflit_annule_tout_le_lot_atomiquement(reception: int) -> None:
    c101 = creer_chambre("101", 1)
    c102 = creer_chambre("102", 2)
    c103 = creer_chambre("103", 3)
    s1 = ajouter_sejour(_nouvelle_res("Alice"), c101, J10, J12)
    s2 = ajouter_sejour(_nouvelle_res("Bob"), c102, J10, J12)
    ajouter_sejour(_nouvelle_res("Occupant"), c103, J10, J12)

    with get_session() as session:
        historique_avant = len(session.exec(select(Historique)).all())

    with pytest.raises(ChambreOccupee):
        deloger_sejours({s1: c102, s2: c103}, user_id=reception)

    assert _lire_sejour(s1).chambre_id == c101
    assert _lire_sejour(s2).chambre_id == c102
    with get_session() as session:
        assert len(session.exec(select(Historique)).all()) == historique_avant


def test_conflit_hors_semaine_visible_est_refuse(reception: int) -> None:
    c101 = creer_chambre("101", 1)
    c102 = creer_chambre("102", 2)
    long_sejour = ajouter_sejour(_nouvelle_res("Long"), c101, J10, J22)
    ajouter_sejour(_nouvelle_res("Tardif"), c102, J20, J22)

    with pytest.raises(ChambreOccupee):
        verifier_delogements({long_sejour: c102})
    with pytest.raises(ChambreOccupee):
        deloger_sejours({long_sejour: c102}, user_id=reception)

    assert _lire_sejour(long_sejour).chambre_id == c101


def test_conflit_entre_deux_entrants_vers_la_meme_chambre(reception: int) -> None:
    c101 = creer_chambre("101", 1)
    c102 = creer_chambre("102", 2)
    c103 = creer_chambre("103", 3)
    s1 = ajouter_sejour(_nouvelle_res("Alice"), c101, J10, J14)
    s2 = ajouter_sejour(_nouvelle_res("Bob"), c102, J12, J15)

    with pytest.raises(ChambreOccupee):
        verifier_delogements({s1: c103, s2: c103})
    with pytest.raises(ChambreOccupee):
        deloger_sejours({s1: c103, s2: c103}, user_id=reception)


def test_sejours_adjacents_ne_se_chevauchent_pas(reception: int) -> None:
    c101 = creer_chambre("101", 1)
    c102 = creer_chambre("102", 2)
    ajouter_sejour(_nouvelle_res("Matin"), c102, J10, J12)
    suivant = ajouter_sejour(_nouvelle_res("Apres"), c101, J12, J14)

    verifier_delogements({suivant: c102})
    assert deloger_sejours({suivant: c102}, user_id=reception) == 1
    assert _lire_sejour(suivant).chambre_id == c102


def test_reservation_annulee_ne_bloque_pas_mais_ne_peut_pas_etre_delogee(reception: int) -> None:
    c101 = creer_chambre("101", 1)
    c102 = creer_chambre("102", 2)
    res_annulee = _nouvelle_res("Annule")
    sejour_annule = ajouter_sejour(res_annulee, c102, J10, J12)
    annuler_reservation(res_annulee, reception)
    actif = ajouter_sejour(_nouvelle_res("Actif"), c101, J10, J12)

    with pytest.raises(SejourInvalide):
        verifier_delogements({sejour_annule: c101})
    with pytest.raises(SejourInvalide):
        deloger_sejours({sejour_annule: c101}, user_id=reception)

    assert deloger_sejours({actif: c102}, user_id=reception) == 1
    assert _lire_sejour(actif).chambre_id == c102


def test_sejour_ou_chambre_introuvable_est_refuse(reception: int) -> None:
    c101 = creer_chambre("101", 1)
    sejour_id = ajouter_sejour(_nouvelle_res("Alice"), c101, J10, J12)

    with pytest.raises(SejourInvalide):
        verifier_delogements({999999: c101})
    with pytest.raises(SejourInvalide):
        verifier_delogements({sejour_id: 999999})
    with pytest.raises(SejourInvalide):
        deloger_sejours({sejour_id: 999999}, user_id=reception)


def test_delogement_est_idempotent_sans_doublonner_le_journal(reception: int) -> None:
    c101 = creer_chambre("101", 1)
    c102 = creer_chambre("102", 2)
    res_id = _nouvelle_res("Alice")
    sejour_id = ajouter_sejour(res_id, c101, J10, J12, user_id=reception)

    assert deloger_sejours({sejour_id: c102}, user_id=reception) == 1
    historique_apres_premier = fiche_sejour(res_id)["historique"]

    assert deloger_sejours({sejour_id: c102}, user_id=reception) == 0
    assert fiche_sejour(res_id)["historique"] == historique_apres_premier


def test_retour_a_l_origine_est_refuse_si_un_autre_sejour_occupe_la_chambre_liberee(base) -> None:
    c101 = creer_chambre("101", 1)
    c102 = creer_chambre("102", 2)
    c103 = creer_chambre("103", 3)
    s_a = ajouter_sejour(_nouvelle_res("Alice"), c101, J10, J12)
    s_b = ajouter_sejour(_nouvelle_res("Bob"), c102, J10, J12)

    brouillon = BrouillonDelogement()
    brouillon = brouillon.deplacer(sejour_id=s_a, chambre_cible_id=c103, chambre_origine_id=c101)
    brouillon = brouillon.deplacer(sejour_id=s_b, chambre_cible_id=c101, chambre_origine_id=c102)
    verifier_delogements(brouillon.deplacements)

    retour_conflit = brouillon.deplacer(sejour_id=s_a, chambre_cible_id=c101, chambre_origine_id=c101)
    with pytest.raises(ChambreOccupee):
        verifier_delogements(retour_conflit.deplacements)
