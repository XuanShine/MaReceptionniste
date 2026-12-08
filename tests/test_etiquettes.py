from datetime import date, timedelta

import pytest
from sqlmodel import Session, select

from ma_receptionniste.auth import register_user
from ma_receptionniste.consultations import charger_planning, fiche_sejour
from ma_receptionniste.etiquettes import (
    EtiquetteInvalide,
    ajouter_etiquette_sejour,
    creer_etiquette,
    lister_etiquettes,
    modifier_etiquette,
    retirer_etiquette_sejour,
    supprimer_etiquette,
)
from ma_receptionniste.models import Etiquette, Sejour, SejourEtiquette
from ma_receptionniste.saisie import ajouter_sejour, creer_chambre, creer_client, creer_reservation


def test_crud_etiquettes_validation_et_unicite(base) -> None:
    assert lister_etiquettes() == []

    with pytest.raises(EtiquetteInvalide, match="nom"):
        creer_etiquette("   ", "#3b82f6")
    with pytest.raises(EtiquetteInvalide, match="#RRGGBB"):
        creer_etiquette("VIP", "rouge")
    with pytest.raises(EtiquetteInvalide, match="#RRGGBB"):
        creer_etiquette("VIP", "#12345")

    id_ete = creer_etiquette("  Été   2026 ", "#AABBCC")
    id_vip = creer_etiquette("VIP", "#F59E0B")

    with pytest.raises(EtiquetteInvalide, match="existe déjà"):
        creer_etiquette("été 2026", "#111111")
    with pytest.raises(EtiquetteInvalide, match="existe déjà"):
        creer_etiquette("vip", "#222222")

    etiquettes = lister_etiquettes()
    assert etiquettes == [
        {"id": id_vip, "nom": "VIP", "couleur": "#f59e0b", "nb_sejours": 0},
        {"id": id_ete, "nom": "Été 2026", "couleur": "#aabbcc", "nb_sejours": 0},
    ]

    assert modifier_etiquette(id_vip, "VIP", "#f59e0b") is False
    assert modifier_etiquette(id_vip, "vip", "#1D4ED8") is True
    with pytest.raises(EtiquetteInvalide, match="existe déjà"):
        modifier_etiquette(id_vip, "été 2026", "#1d4ed8")
    with pytest.raises(EtiquetteInvalide, match="introuvable"):
        modifier_etiquette(999999, "Inconnue", "#1d4ed8")

    modifier_etiquette(id_vip, "Accueil VIP", "#1D4ED8")
    assert [item["nom"] for item in lister_etiquettes()] == ["Accueil VIP", "Été 2026"]

    supprimer_etiquette(id_ete)
    assert [item["id"] for item in lister_etiquettes()] == [id_vip]
    with pytest.raises(EtiquetteInvalide, match="introuvable"):
        supprimer_etiquette(id_ete)


def test_association_etiquettes_sejour_fiche_planning_et_cascade(base) -> None:
    with Session(base) as session:
        user = register_user(session, "etiquettes@hotel-panorama.fr", "Réception", "panorama-1234")
        user_id = user.id

    chambre_1 = creer_chambre("101", 1)
    chambre_2 = creer_chambre("102", 2)
    res_1 = creer_reservation(creer_client("Dupont"))
    res_2 = creer_reservation(creer_client("Martin"))
    jour = date.today()
    sejour_1 = ajouter_sejour(res_1, chambre_1, jour, jour + timedelta(days=2))
    sejour_2 = ajouter_sejour(res_2, chambre_2, jour, jour + timedelta(days=2))

    tag_z = creer_etiquette("Z-Tardif", "#1d4ed8")
    tag_a = creer_etiquette("A-VIP", "#f59e0b")

    with pytest.raises(EtiquetteInvalide, match="séjour"):
        ajouter_etiquette_sejour(999999, tag_a, user_id)
    with pytest.raises(EtiquetteInvalide, match="étiquette"):
        ajouter_etiquette_sejour(sejour_1, 999999, user_id)

    assert ajouter_etiquette_sejour(sejour_1, tag_z, user_id) is True
    assert ajouter_etiquette_sejour(sejour_1, tag_z, user_id) is False
    assert ajouter_etiquette_sejour(sejour_1, tag_a, user_id) is True
    assert ajouter_etiquette_sejour(sejour_2, tag_a, user_id) is True

    compteurs = {item["id"]: item["nb_sejours"] for item in lister_etiquettes()}
    assert compteurs == {tag_a: 2, tag_z: 1}

    fiche = fiche_sejour(res_1)
    assert fiche["lignes"][0]["etiquettes"] == [
        {"id": tag_a, "nom": "A-VIP", "couleur": "#f59e0b"},
        {"id": tag_z, "nom": "Z-Tardif", "couleur": "#1d4ed8"},
    ]
    assert [entree["description"] for entree in fiche["historique"][:2]] == [
        "Étiquette « A-VIP » ajoutée au séjour (chambre 101)",
        "Étiquette « Z-Tardif » ajoutée au séjour (chambre 101)",
    ]

    planning = charger_planning(jour, jour + timedelta(days=3))
    par_sejour = {s["id"]: s["etiquettes"] for s in planning["sejours"]}
    assert par_sejour[sejour_1] == [
        {"id": tag_a, "nom": "A-VIP", "couleur": "#f59e0b"},
        {"id": tag_z, "nom": "Z-Tardif", "couleur": "#1d4ed8"},
    ]
    assert par_sejour[sejour_2] == [{"id": tag_a, "nom": "A-VIP", "couleur": "#f59e0b"}]

    assert retirer_etiquette_sejour(sejour_1, tag_z, user_id) is True
    assert retirer_etiquette_sejour(sejour_1, tag_z, user_id) is False
    fiche_apres_retrait = fiche_sejour(res_1)
    assert fiche_apres_retrait["lignes"][0]["etiquettes"] == [
        {"id": tag_a, "nom": "A-VIP", "couleur": "#f59e0b"},
    ]
    assert (
        fiche_apres_retrait["historique"][0]["description"]
        == "Étiquette « Z-Tardif » retirée du séjour (chambre 101)"
    )

    supprimer_etiquette(tag_a)
    with Session(base) as session:
        assert session.get(Etiquette, tag_a) is None
        assert session.get(Sejour, sejour_1) is not None
        assert session.get(Sejour, sejour_2) is not None
        assert session.exec(select(SejourEtiquette)).all() == []
    assert fiche_sejour(res_1)["lignes"][0]["etiquettes"] == []
