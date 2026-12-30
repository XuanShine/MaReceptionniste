"""Tests d'interface de la gestion des types de chambres, chambres virtuelles, photos et synchro WuBook."""

import asyncio
from datetime import timedelta

import pytest
import sqlalchemy as sa
from faux_wubook import DOUBLE_BALCON, DOUBLE_CLASSIQUE, SINGLE_BALCON, SINGLE_CLASSIQUE, FauxWubook
from nicegui.testing import User

from ma_receptionniste.auth import register_user
from ma_receptionniste.consultations import ecran_parametres
from ma_receptionniste.db import get_session
from ma_receptionniste.models import Hotel, NatureHebergement, TypeChambre
from ma_receptionniste.saisie import creer_type_chambre
from ma_receptionniste.types_wubook import comparer_types, lire_types_wubook, telecharger_types

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 16
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
CHEMIN = "/parametres/chambres"


def _el(user: User, marque: str):
    [trouve] = user.find(marker=marque).elements
    return trouve


async def _ouvrir(user: User) -> None:
    with get_session() as session:
        register_user(session, "types@hotel-panorama.fr", "Camille", "panorama-types")
    await user.open("/login")
    user.find("Email").type("types@hotel-panorama.fr")
    user.find("Mot de passe").type("panorama-types")
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)
    await user.open(CHEMIN)
    await user.should_see("Types de chambre", retries=30)


@pytest.mark.usefixtures("notify_realiste")
async def test_creer_modifier_marquer_supprimer_annuler_et_ajouter_virtuelle(
    user: User, faux_wubook: FauxWubook, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("APP_ENV", "prod")
    await _ouvrir(user)

    # Création d'un type par la fiche.
    user.find(marker="ajouter-type").click()
    await user.should_see(marker="fiche-type", retries=30)
    await user.should_see("Enregistrez le type pour ajouter ses photos.")
    assert _el(user, "fiche-capacite").value == 2
    assert _el(user, "fiche-nature").value == NatureHebergement.chambre.value
    user.find(marker="fiche-nom").type("Suite Terrasse")
    user.find(marker="fiche-raccourci").type("ST")
    _el(user, "fiche-capacite").set_value(4)
    _el(user, "fiche-nature").set_value(NatureHebergement.appartement.value)
    _el(user, "fiche-prix").set_value(180)
    _el(user, "fiche-prix-mini").set_value(120)
    _el(user, "fiche-prix-maxi").set_value(300)
    user.find(marker="fiche-description").type("Grande terrasse")
    user.find(marker="fiche-enregistrer").click()
    await user.should_see("Type ajouté", retries=30)
    await user.should_not_see(marker="fiche-type", retries=30)

    [type_cree] = ecran_parametres()["types"]
    type_id = type_cree["id"]
    assert (type_cree["libelle"], type_cree["nom_raccourci"], type_cree["capacite"], type_cree["prix_maxi"]) == (
        "Suite Terrasse",
        "ST",
        4,
        300.0,
    )

    # Modification par la fiche.
    await user.should_see(marker=f"ligne-type-{type_id}", retries=30)
    user.find(marker=f"ligne-type-{type_id}").click()
    await user.should_see(marker="fiche-type", retries=30)
    _el(user, "fiche-nom").set_value("Suite Panoramique")
    user.find(marker="fiche-enregistrer").click()
    await user.should_see("Type enregistré", retries=30)
    await user.should_not_see(marker="fiche-type", retries=30)
    await user.should_see("Suite Panoramique", retries=30)
    assert ecran_parametres()["types"][0]["libelle"] == "Suite Panoramique"

    # Ajout d'une chambre virtuelle via le bouton discret de la ligne.
    await user.should_see(marker=f"ajouter-virtuelle-{type_id}", retries=30)
    user.find(marker=f"ajouter-virtuelle-{type_id}").click()
    await user.should_see("Type : Suite Panoramique", retries=30)
    user.find(marker="fiche-nom").type("Suite 2 pers")
    user.find(marker="fiche-raccourci").type("S2")
    _el(user, "fiche-capacite").set_value(2)
    _el(user, "fiche-enfants").set_value(1)
    _el(user, "fiche-prix").set_value(140)
    _el(user, "fiche-prix-mini").set_value(90)
    _el(user, "fiche-baisse").set_value(1)
    user.find(marker="fiche-enregistrer").click()
    await user.should_see("Chambre virtuelle ajoutée", retries=30)
    await user.should_not_see(marker="fiche-type", retries=30)
    await user.should_see("Suite 2 pers", retries=30)
    [virtuelle] = ecran_parametres()["types"][0]["virtuelles"]
    assert (virtuelle["nom"], virtuelle["nom_raccourci"], virtuelle["enfants"], virtuelle["baisse_disponibilite"]) == (
        "Suite 2 pers",
        "S2",
        1,
        1,
    )

    # Télécharger les chambres WuBook pour disposer d'un type connu de WuBook, puis marquer à supprimer et annuler.
    lire_types_wubook()
    telecharger_types(comparer_types().restreindre({f"wubook:{DOUBLE_BALCON}:nouveau"}))
    await user.open(CHEMIN)
    balcon = next(t for t in ecran_parametres()["types"] if t["wubook_id"] == DOUBLE_BALCON)

    await user.should_see(marker=f"ligne-type-{balcon['id']}", retries=30)
    user.find(marker=f"ligne-type-{balcon['id']}").click()
    await user.should_see(f"Identifiant Channel Manager : {DOUBLE_BALCON}", retries=30)
    user.find(marker="fiche-supprimer").click()
    await user.should_see(
        "Marqué à supprimer : la suppression sera faite sur le Channel Manager à la prochaine synchronisation",
        retries=30,
    )
    await user.should_not_see(marker="fiche-type", retries=30)
    await user.should_see("À supprimer", retries=30)

    await user.should_see(marker=f"ligne-type-{balcon['id']}", retries=30)
    user.find(marker=f"ligne-type-{balcon['id']}").click()
    await user.should_see("Sera supprimé ici et sur le Channel Manager à la prochaine synchronisation", retries=30)
    assert not _el(user, "fiche-nom").enabled
    user.find(marker="fiche-annuler-suppression").click()
    await user.should_see("Suppression annulée", retries=30)
    await user.should_not_see(marker="fiche-type", retries=30)
    assert next(t for t in ecran_parametres()["types"] if t["id"] == balcon["id"])["a_supprimer"] is False


@pytest.mark.usefixtures("notify_realiste")
async def test_double_clic_sur_une_ligne_n_ouvre_qu_une_fiche(user: User, base) -> None:
    type_id = creer_type_chambre("Double")
    await _ouvrir(user)
    await user.should_see(marker=f"ligne-type-{type_id}", retries=30)

    user.find(marker=f"ligne-type-{type_id}").click()
    user.find(marker=f"ligne-type-{type_id}").click()
    await user.should_see(marker="fiche-type", retries=30)
    await asyncio.sleep(0.1)
    assert len(user.find(marker="fiche-type").elements) == 1

    user.find(marker="fiche-annuler").click()
    await user.should_not_see(marker="fiche-type", retries=30)

    user.find(marker=f"ligne-type-{type_id}").click()
    await user.should_see(marker="fiche-type", retries=30)
    assert len(user.find(marker="fiche-type").elements) == 1


@pytest.mark.usefixtures("notify_realiste")
async def test_erreur_de_saisie_garde_la_fiche_ouverte(user: User, base) -> None:
    await _ouvrir(user)
    user.find(marker="ajouter-type").click()
    await user.should_see(marker="fiche-type", retries=30)
    user.find(marker="fiche-nom").type("Chambre Test")
    _el(user, "fiche-prix-mini").set_value(120)
    _el(user, "fiche-prix-maxi").set_value(80)
    user.find(marker="fiche-enregistrer").click()
    await user.should_see("Le prix minimum dépasse le prix maximum", retries=30)
    await user.should_see(marker="fiche-type", retries=30)
    assert _el(user, "fiche-nom").value == "Chambre Test"
    assert ecran_parametres()["types"] == []


@pytest.mark.usefixtures("notify_realiste")
async def test_telecharger_comparer_echanger_et_confirmer_suppression(
    user: User, faux_wubook: FauxWubook, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("APP_ENV", "prod")
    await _ouvrir(user)

    # Lecture depuis WuBook.
    user.find(marker="lire-types-wubook").click()
    await user.should_see("4 différences avec le Channel Manager", retries=50)
    await user.should_see("Synchroniser (4)", retries=30)

    # Télécharge tout le catalogue initial depuis le dialogue.
    user.find(marker="synchroniser-types").click()
    await user.should_see(marker="dialogue-synchro-types", retries=30)
    user.find(marker="types-telecharger-wubook").click()
    await user.should_see("Valeurs du Channel Manager reprises", retries=50)
    await user.should_not_see(marker="dialogue-synchro-types", retries=30)
    await user.should_see("Identique au Channel Manager", retries=30)

    # Crée une différence côté WuBook (prix Double Balcon) et une côté ici (nom Double Classique).
    faux_wubook.chambres[DOUBLE_BALCON]["price"] = 115.0
    double_cls = next(t for t in ecran_parametres()["types"] if t["wubook_id"] == DOUBLE_CLASSIQUE)
    await user.should_see(marker=f"ligne-type-{double_cls['id']}", retries=30)
    user.find(marker=f"ligne-type-{double_cls['id']}").click()
    await user.should_see(marker="fiche-type", retries=30)
    _el(user, "fiche-nom").set_value("Double Classique Rénovée")
    user.find(marker="fiche-enregistrer").click()
    await user.should_see("Type enregistré", retries=30)
    await user.should_not_see(marker="fiche-type", retries=30)

    user.find(marker="lire-types-wubook").click()
    await user.should_see("Synchroniser (2)", retries=50)

    user.find(marker="synchroniser-types").click()
    await user.should_see("Modifié ici (1)", retries=30)
    await user.should_see("Modifié sur le Channel Manager (1)", retries=30)
    # Télécharge la modification WuBook, puis envoie la modification locale.
    user.notify.messages.clear()
    user.find(marker="types-telecharger-wubook").click()
    await user.should_see("Valeurs du Channel Manager reprises", retries=50)
    await user.should_not_see("Modifié sur le Channel Manager (1)", retries=30)
    user.find(marker="types-envoyer-ici").click()
    await user.should_see("Changements envoyés au Channel Manager et vérifiés", retries=50)
    await user.should_not_see(marker="dialogue-synchro-types", retries=30)

    assert faux_wubook.chambres[DOUBLE_CLASSIQUE]["name"] == "Double Classique Rénovée"
    balcon = next(t for t in ecran_parametres()["types"] if t["wubook_id"] == DOUBLE_BALCON)
    assert balcon["prix_defaut"] == 115.0

    # Marquer une virtuelle à supprimer : l'envoi demande confirmation avant d'appeler del_room.
    single_cls = next(v for v in double_cls["virtuelles"] if v["wubook_id"] == SINGLE_CLASSIQUE)
    await user.should_see(marker=f"ligne-virtuelle-{single_cls['id']}", retries=30)
    user.find(marker=f"ligne-virtuelle-{single_cls['id']}").click()
    await user.should_see(marker="fiche-type", retries=30)
    user.find(marker="fiche-supprimer").click()
    await user.should_see("Marqué à supprimer", retries=30)
    await user.should_not_see(marker="fiche-type", retries=30)
    await user.should_see("Synchroniser (1)", retries=30)

    faux_wubook.appels.clear()
    user.find(marker="synchroniser-types").click()
    await user.should_see(marker="dialogue-synchro-types", retries=30)
    user.find(marker="types-envoyer-ici").click()
    await user.should_see("Supprimer sur le Channel Manager ?", retries=30)
    await user.should_see("Cette suppression est définitive, ici et sur le Channel Manager.")
    assert "del_room" not in faux_wubook.methodes_appelees()

    # Annuler la confirmation : rien n'est parti.
    user.find("Annuler").click()
    await user.should_not_see("Supprimer sur le Channel Manager ?", retries=30)
    assert SINGLE_CLASSIQUE in faux_wubook.chambres

    # Confirmer : supprimé sur WuBook et ici.
    user.notify.messages.clear()
    user.find(marker="types-envoyer-ici").click()
    await user.should_see(marker="types-confirmer-suppression", retries=30)
    user.find(marker="types-confirmer-suppression").click()
    await user.should_see("Changements envoyés au Channel Manager et vérifiés", retries=50)
    await user.should_not_see(marker="dialogue-synchro-types", retries=30)
    assert SINGLE_CLASSIQUE not in faux_wubook.chambres
    assert comparer_types().ecarts == ()


@pytest.mark.usefixtures("notify_realiste")
async def test_hors_production_envoi_interdit_et_telechargement_possible(user: User, faux_wubook: FauxWubook) -> None:
    lire_types_wubook()
    telecharger_types(comparer_types())
    with get_session() as session:
        double = session.exec(sa.select(TypeChambre).where(TypeChambre.wubook_id == DOUBLE_CLASSIQUE)).scalar_one()
        double.libelle = "Double Local"
        session.add(double)
        session.commit()

    await _ouvrir(user)
    await user.should_see("Synchroniser (1)", retries=30)
    user.find(marker="synchroniser-types").click()
    await user.should_see(marker="types-synchro-envoi-interdit", retries=30)
    assert not _el(user, "types-envoyer-ici").enabled
    assert _el(user, "types-telecharger-ici").enabled

    user.find(marker="types-telecharger-ici").click()
    await user.should_see("Valeurs du Channel Manager reprises", retries=50)
    await user.should_not_see(marker="dialogue-synchro-types", retries=30)
    double_relu = next(t for t in ecran_parametres()["types"] if t["wubook_id"] == DOUBLE_CLASSIQUE)
    assert double_relu["libelle"] == "Double Classique"


@pytest.mark.usefixtures("notify_realiste")
async def test_telecharger_disparition_demande_confirmation(user: User, faux_wubook: FauxWubook) -> None:
    lire_types_wubook()
    telecharger_types(comparer_types())
    del faux_wubook.chambres[SINGLE_BALCON]
    del faux_wubook.chambres[DOUBLE_BALCON]
    lire_types_wubook()

    await _ouvrir(user)
    await user.should_see("Synchroniser (2)", retries=30)
    user.find(marker="synchroniser-types").click()
    await user.should_see(marker="dialogue-synchro-types", retries=30)

    user.find(marker="types-telecharger-wubook").click()
    await user.should_see("Supprimer d'ici ?", retries=30)
    await user.should_see("Cette suppression est définitive.")

    # Annuler : le type reste présent ici.
    user.find("Annuler").click()
    await user.should_not_see("Supprimer d'ici ?", retries=30)
    assert any(t["wubook_id"] == DOUBLE_BALCON for t in ecran_parametres()["types"])

    # Confirmer : supprimé d'ici.
    user.find(marker="types-telecharger-wubook").click()
    await user.should_see(marker="types-confirmer-suppression", retries=30)
    user.find(marker="types-confirmer-suppression").click()
    await user.should_see("Valeurs du Channel Manager reprises", retries=50)
    await user.should_not_see(marker="dialogue-synchro-types", retries=30)
    assert not any(t["wubook_id"] == DOUBLE_BALCON for t in ecran_parametres()["types"])


@pytest.mark.usefixtures("notify_realiste")
async def test_relier_un_type_a_wubook(user: User, faux_wubook: FauxWubook) -> None:
    type_id = creer_type_chambre("Double Maison", nom_raccourci="DM", prix_defaut=85)
    lire_types_wubook()
    await _ouvrir(user)

    await user.should_see(marker=f"ligne-type-{type_id}", retries=30)
    user.find(marker=f"ligne-type-{type_id}").click()
    await user.should_see("Pour un type déjà créé sur le Channel Manager.", retries=30)
    _el(user, "fiche-relier-cible").set_value(DOUBLE_CLASSIQUE)
    user.find(marker="fiche-relier").click()
    await user.should_see("Relié au Channel Manager", retries=30)
    await user.should_not_see(marker="fiche-type", retries=30)

    with get_session() as session:
        assert session.get(TypeChambre, type_id).wubook_id == DOUBLE_CLASSIQUE


@pytest.mark.usefixtures("notify_realiste")
async def test_verification_automatique_apres_30_minutes(user: User, faux_wubook: FauxWubook) -> None:
    lire_types_wubook()
    telecharger_types(comparer_types())
    faux_wubook.chambres[DOUBLE_CLASSIQUE]["price"] = 99.0
    with get_session() as session:
        session.execute(sa.update(Hotel).values(wubook_chambres_lues_le=sa.func.now() - timedelta(minutes=45)))
        session.commit()

    await _ouvrir(user)
    await user.should_see("1 différence avec le Channel Manager", retries=60)
    await user.should_see("Synchroniser (1)", retries=30)


@pytest.mark.usefixtures("notify_realiste")
async def test_photos_ajoutees_et_reordonnees_sans_perdre_la_saisie(user: User, base) -> None:
    type_id = creer_type_chambre("Double")
    await _ouvrir(user)

    await user.should_see(marker=f"ligne-type-{type_id}", retries=30)
    user.find(marker=f"ligne-type-{type_id}").click()
    await user.should_see(marker="photo-depot", retries=30)
    _el(user, "fiche-description").set_value("Texte en cours")

    depot = _el(user, "photo-depot")
    r1 = await user.http_client.post(depot.props["url"], files={"fichier": ("une.jpg", JPEG, "image/jpeg")})
    assert r1.status_code == 200
    await user.should_see("Photo ajoutée", retries=30)
    user.notify.messages.clear()
    r2 = await user.http_client.post(depot.props["url"], files={"fichier": ("deux.png", PNG, "image/png")})
    assert r2.status_code == 200
    await user.should_see("Photo ajoutée", retries=30)

    photos = ecran_parametres()["types"][0]["photos"]
    assert [p["nom_fichier"] for p in photos] == ["une.jpg", "deux.png"]
    # La fiche est restée ouverte et la saisie en cours n'est pas perdue.
    assert _el(user, "fiche-description").value == "Texte en cours"

    # Place la deuxième photo en premier.
    photo2_id = photos[1]["id"]
    await user.should_see(marker=f"photo-reculer-{photo2_id}", retries=30)
    user.find(marker=f"photo-reculer-{photo2_id}").click()
    for _ in range(50):
        ordre = [p["nom_fichier"] for p in ecran_parametres()["types"][0]["photos"]]
        if ordre == ["deux.png", "une.jpg"]:
            break
        await asyncio.sleep(0.05)
    assert [p["nom_fichier"] for p in ecran_parametres()["types"][0]["photos"]] == ["deux.png", "une.jpg"]
    assert _el(user, "fiche-description").value == "Texte en cours"
