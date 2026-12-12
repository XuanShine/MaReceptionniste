from datetime import date, timedelta

from nicegui import ui
from nicegui.testing import User

from ma_receptionniste.auth import EmailDejaUtilise, register_user
from ma_receptionniste.db import get_session
from ma_receptionniste.evenements import creer_evenement, lister_couleurs_importance, lister_evenements
from ma_receptionniste.models import COULEURS_IMPORTANCE_PAR_DEFAUT, ImportanceEvenement
from ma_receptionniste.saisie import ajouter_sejour, creer_chambre, creer_client, creer_reservation

EMAIL = "evenements-ui@hotel-panorama.fr"
MOT_DE_PASSE = "panorama-evenements"


def _champ(user: User, marker: str):
    return next(iter(user.find(marker=marker).elements))


async def _ouvrir(user: User) -> None:
    with get_session() as session:
        try:
            register_user(session, EMAIL, "Réception", MOT_DE_PASSE)
        except EmailDejaUtilise:
            pass
    await user.open("/login")
    user.find("Email").type(EMAIL)
    user.find("Mot de passe").type(MOT_DE_PASSE)
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)


async def test_page_evenements_creation_edition_suppression_et_couleurs(user: User, base) -> None:
    c101 = creer_chambre("101", 1)
    c102 = creer_chambre("102", 2)
    aujourd_hui = date.today()
    demain = aujourd_hui + timedelta(days=1)

    await _ouvrir(user)
    assert any(lien.props.get("href") == "/evenements" for lien in user.find(ui.link).elements)

    await user.open("/evenements")
    await user.should_see("Nouvel événement", retries=20)
    await user.should_see("Gestion de l'importance")

    # Sans chambre sélectionnée -> avertissement.
    user.find(marker="creer-evenement").click()
    await user.should_see("Sélectionnez au moins une chambre")

    # Sélectionner Informative décoche automatiquement « Bloquer les réservations ».
    _champ(user, "evenement-importance").set_value(ImportanceEvenement.informative.value)
    assert _champ(user, "evenement-bloquer").value is False

    # Création d'un événement Bloquant sur chambre 101 du jour à demain inclus.
    _champ(user, "evenement-importance").set_value(ImportanceEvenement.bloquant.value)
    assert _champ(user, "evenement-bloquer").value is True
    _champ(user, "evenement-debut").set_value(aujourd_hui.isoformat())
    _champ(user, "evenement-fin").set_value(demain.isoformat())
    _champ(user, "evenement-chambres").set_value([c101])
    _champ(user, "evenement-note").set_value("Travaux salle d'eau")
    user.find(marker="creer-evenement").click()
    await user.should_see("Événement ajouté")

    evenements = lister_evenements()
    assert len(evenements) == 1
    ev_id = evenements[0]["id"]
    await user.should_see("Travaux salle d'eau")
    await user.should_see("Bloquée")

    # Modification vers « Toutes les chambres » + Attention + non bloqué.
    user.find(marker=f"modifier-evenement-{ev_id}").click()
    assert _champ(user, "note-edition").value == "Travaux salle d'eau"
    _champ(user, "importance-edition").set_value(ImportanceEvenement.attention.value)
    assert _champ(user, "bloquer-edition").value is False
    _champ(user, "toutes-chambres-edition").set_value(True)
    _champ(user, "note-edition").set_value("Ascenseur en révision")
    user.find(marker="enregistrer-evenement").click()
    await user.should_see("Événement modifié")
    await user.should_see("Toutes les chambres")
    await user.should_see("Ascenseur en révision")

    # Renommage du niveau existant et personnalisation de sa couleur.
    _champ(user, "nom-importance-attention").set_value("Vigilance")
    _champ(user, "couleur-importance-attention").set_value("#f59e0b")
    user.find(marker="enregistrer-couleur-attention").click()
    await user.should_see("Importance « Vigilance » enregistrée")
    assert _champ(user, "evenement-importance").options["attention"] == "Vigilance"
    assert _champ(user, "importance-edition").options["attention"] == "Vigilance"
    assert lister_evenements()[0]["importance_label"] == "Vigilance"
    couleurs = {c["code"]: c["couleur"] for c in lister_couleurs_importance()}
    assert couleurs[ImportanceEvenement.attention] == "#f59e0b"

    user.find(marker="defaut-couleur-attention").click()
    await user.should_see("Couleur par défaut rétablie")
    couleurs = {c["code"]: c["couleur"] for c in lister_couleurs_importance()}
    assert couleurs[ImportanceEvenement.attention] == COULEURS_IMPORTANCE_PAR_DEFAUT["attention"]
    assert _champ(user, "nom-importance-attention").value == "Vigilance"

    # Filtre de recherche et suppression.
    _champ(user, "recherche-evenement").set_value("introuvable")
    await user.should_see("Aucun événement ne correspond à la recherche.")
    _champ(user, "recherche-evenement").set_value("vigilance")
    await user.should_see(marker=f"ligne-evenement-{ev_id}")

    user.find(marker=f"supprimer-evenement-{ev_id}").click()
    await user.should_see("Événement supprimé")
    assert lister_evenements() == []
    assert c102 is not None


async def test_planning_colore_les_cases_par_importance_et_affiche_l_infobulle(user: User, base) -> None:
    c101 = creer_chambre("101", 1)
    c102 = creer_chambre("102", 2)
    aujourd_hui = date.today()
    demain = aujourd_hui + timedelta(days=1)

    await _ouvrir(user)
    await user.open("/evenements")
    _champ(user, "nom-importance-bloquant").set_value("Fermeture")
    _champ(user, "couleur-importance-bloquant").set_value("#ef4444")
    user.find(marker="enregistrer-couleur-bloquant").click()
    await user.should_see("Importance « Fermeture » enregistrée")

    # Sur 101 : un événement Informative et un événement Bloquant le même jour -> Bloquant prioritaire.
    creer_evenement(
        date_debut=aujourd_hui,
        date_fin=demain,
        importance=ImportanceEvenement.informative,
        note="Marché de Noël",
        bloquer_reservations=False,
        toutes_chambres=True,
    )
    creer_evenement(
        date_debut=aujourd_hui,
        date_fin=aujourd_hui,
        importance=ImportanceEvenement.bloquant,
        note="Réparation serrure",
        bloquer_reservations=True,
        chambres_ids=[c101],
    )
    # Séjour coexistant sur 102 pour vérifier l'infobulle combinée.
    res_id = creer_reservation(creer_client("Client Présent"))
    ajouter_sejour(res_id, c102, aujourd_hui, demain)

    await user.open("/")
    await user.should_see(marker=f"case-evenement-{c101}")
    cases_101 = list(user.find(marker=f"case-evenement-{c101}").elements)
    # Aujourd'hui : Bloquant (#ef4444) + bloqué ; demain : Informative (#bfdbfe) non bloqué.
    assert len(cases_101) == 2
    case_bloquee = next(c for c in cases_101 if c.props.get("data-evenement-bloque") == "1")
    case_info = next(c for c in cases_101 if c.props.get("data-evenement-bloque") == "0")
    assert "background-color: #ef4444;" in (case_bloquee._style or str(case_bloquee.style)) or (
        case_bloquee._style.get("background-color") == "#ef4444"
    )
    assert "case-evenement-bloquee" in case_bloquee.classes
    assert "case-evenement-bloquee" not in case_info.classes

    # Les infobulles contiennent les détails de blocage et les notes.
    await user.should_see(kind=ui.tooltip, content="Réparation serrure")
    await user.should_see(kind=ui.tooltip, content="Fermeture")
    await user.should_see(kind=ui.tooltip, content="Réservations bloquées")
    await user.should_see(kind=ui.tooltip, content="Marché de Noël")


async def test_page_evenements_structure_responsive(user: User, base) -> None:
    from ma_receptionniste.pages.theme import CSS

    for regle in (".page-evenements", "@container evenements", ".evenements-ligne", ".evenements-ligne-importance"):
        assert regle in CSS

    c101 = creer_chambre("101", 1)
    aujourd_hui = date.today()
    ev_id = creer_evenement(
        date_debut=aujourd_hui,
        date_fin=aujourd_hui + timedelta(days=1),
        importance=ImportanceEvenement.bloquant,
        note="Réfection façade",
        bloquer_reservations=True,
        chambres_ids=[c101],
    )

    await _ouvrir(user)
    await user.open("/evenements")
    await user.should_see(marker=f"ligne-evenement-{ev_id}", retries=20)

    ligne = next(iter(user.find(marker=f"ligne-evenement-{ev_id}").elements))
    assert "min-w-[65rem]" not in ligne._classes
    assert "evenements-ligne" in ligne._classes

    cellules = (
        (f"periode-evenement-{ev_id}", "ev-cell-periode"),
        (f"chambres-evenement-{ev_id}", "ev-cell-chambres"),
        (f"importance-evenement-{ev_id}", "ev-cell-importance"),
        (f"occupation-evenement-{ev_id}", "ev-cell-occupation"),
        (f"note-evenement-{ev_id}", "ev-cell-note"),
    )
    for marker_cell, classe_attendue in cellules:
        el = next(iter(user.find(marker=marker_cell).elements))
        assert classe_attendue in el._classes
    assert any("ev-cell-actions" in el._classes for el in ligne)

    ligne_importance = next(iter(user.find(marker="ligne-importance-bloquant").elements))
    assert "evenements-ligne-importance" in ligne_importance._classes
