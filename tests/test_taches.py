from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from datetime import date, timedelta

import pytest
from sqlmodel import select

from ma_receptionniste import db
from ma_receptionniste.auth import register_user
from ma_receptionniste.db import get_session
from ma_receptionniste.models import Hotel, RealisationTache, TypeTache
from ma_receptionniste.taches import (
    TacheInvalide,
    creer_tache,
    lister_taches,
    marquer_tache,
    modifier_tache,
    supprimer_tache,
    taches_du_jour,
)
from ma_receptionniste.tenant import contexte_hotel

LUNDI = date(2026, 12, 21)
MARDI = LUNDI + timedelta(days=1)
MERCREDI = LUNDI + timedelta(days=2)
TOUS = range(7)


def _ids(lignes: list[dict]) -> list[int]:
    return [ligne["id"] for ligne in lignes]


def _reguliere(libelle: str = "Fermer la caisse", jours=TOUS, debut: date = LUNDI) -> int:
    return creer_tache(libelle, type_tache=TypeTache.reguliere, date_debut=debut, jours_semaine=jours)


def _ponctuelle(libelle: str = "Appeler le plombier", jour: date = LUNDI) -> int:
    return creer_tache(libelle, type_tache=TypeTache.ponctuelle, date_debut=jour)


def _utilisateur() -> int:
    with get_session() as session:
        return register_user(session, "camille@hotel-panorama.fr", "Camille", "panorama-camille").id


def test_reguliere_apparait_ses_jours_et_se_coche_jour_par_jour(base) -> None:
    user_id = _utilisateur()
    quotidienne = _reguliere()
    du_mardi = _reguliere("Sortir les poubelles", jours=[1])

    assert _ids(taches_du_jour(LUNDI, aujourd_hui=MARDI)["regulieres"]) == [quotidienne]
    assert _ids(taches_du_jour(MARDI, aujourd_hui=MARDI)["regulieres"]) == [quotidienne, du_mardi]
    # Rien avant le premier jour.
    assert taches_du_jour(LUNDI - timedelta(days=1), aujourd_hui=MARDI)["nb_total"] == 0

    marquer_tache(quotidienne, MARDI, user_id, faite=True, aujourd_hui=MARDI)
    mardi = taches_du_jour(MARDI, aujourd_hui=MARDI)
    assert (mardi["nb_faites"], mardi["nb_total"]) == (1, 2)
    assert mardi["regulieres"][0]["fait_par"] == "Camille"
    assert mardi["regulieres"][0]["fait_le"].tzinfo is not None
    assert taches_du_jour(LUNDI, aujourd_hui=MARDI)["nb_faites"] == 0
    assert taches_du_jour(MERCREDI, aujourd_hui=MERCREDI)["nb_faites"] == 0

    marquer_tache(quotidienne, MARDI, user_id, faite=False, aujourd_hui=MARDI)
    assert taches_du_jour(MARDI, aujourd_hui=MARDI)["nb_faites"] == 0


def test_reguliere_ne_se_coche_pas_a_l_avance(base) -> None:
    tache = _reguliere()
    assert taches_du_jour(MARDI, aujourd_hui=LUNDI)["regulieres"][0]["cochable"] is False
    with pytest.raises(TacheInvalide, match="à l'avance"):
        marquer_tache(tache, MARDI, None, faite=True, aujourd_hui=LUNDI)


def test_ponctuelle_reportee_jusqu_a_ce_qu_elle_soit_faite(base) -> None:
    tache = _ponctuelle(jour=LUNDI)
    [du_jour] = taches_du_jour(LUNDI, aujourd_hui=LUNDI)["ponctuelles"]
    assert (du_jour["id"], du_jour["en_retard"]) == (tache, False)
    # Le report ne concerne que le jour courant, pas les jours à venir.
    assert taches_du_jour(MARDI, aujourd_hui=LUNDI)["ponctuelles"] == []

    [en_retard] = taches_du_jour(MERCREDI, aujourd_hui=MERCREDI)["ponctuelles"]
    assert (en_retard["id"], en_retard["en_retard"]) == (tache, True)

    marquer_tache(tache, MERCREDI, None, faite=True, aujourd_hui=MERCREDI)
    [faite] = taches_du_jour(MERCREDI, aujourd_hui=MERCREDI)["ponctuelles"]
    assert (faite["faite"], faite["en_retard"]) == (True, False)
    jeudi = MERCREDI + timedelta(days=1)
    assert taches_du_jour(jeudi, aujourd_hui=jeudi)["ponctuelles"] == []
    assert lister_taches() == []

    # Décochée depuis un autre jour affiché, elle redevient à faire.
    marquer_tache(tache, LUNDI, None, faite=False, aujourd_hui=jeudi)
    assert _ids(taches_du_jour(jeudi, aujourd_hui=jeudi)["ponctuelles"]) == [tache]


def test_cocher_deux_fois_ne_cree_qu_une_realisation(base) -> None:
    taches = [_reguliere(), _ponctuelle()]

    def cocher(tache: int) -> None:
        marquer_tache(tache, LUNDI, None, faite=True, aujourd_hui=LUNDI)

    with ThreadPoolExecutor(4) as pool:
        for futur in [pool.submit(copy_context().run, cocher, tache) for tache in taches * 4]:
            futur.result()
    with get_session() as session:
        assert sorted(r.tache_id for r in session.exec(select(RealisationTache))) == taches


def test_modification_et_suppression(base) -> None:
    tache = _reguliere(jours=[0])
    marquer_tache(tache, LUNDI, None, faite=True, aujourd_hui=MARDI)
    modifier_tache(tache, libelle="  Compter   la caisse ", date_debut=LUNDI, jours_semaine=[2, 1, 1])
    [lue] = lister_taches()
    assert (lue["libelle"], lue["jours_semaine"]) == ("Compter la caisse", [1, 2])
    # Le lundi déjà coché reste visible, les lundis suivants ne sont plus concernés.
    assert taches_du_jour(LUNDI, aujourd_hui=MARDI)["nb_faites"] == 1
    lundi_suivant = LUNDI + timedelta(days=7)
    assert taches_du_jour(lundi_suivant, aujourd_hui=lundi_suivant)["nb_total"] == 0

    supprimer_tache(tache)
    assert lister_taches() == []
    assert taches_du_jour(LUNDI, aujourd_hui=MARDI)["nb_total"] == 0
    for action in (
        lambda: supprimer_tache(tache),
        lambda: marquer_tache(tache, LUNDI, None, faite=True),
        lambda: modifier_tache(tache, libelle="x", date_debut=LUNDI),
    ):
        with pytest.raises(TacheInvalide, match="n'existe plus"):
            action()


@pytest.mark.parametrize(
    ("champs", "message"),
    [
        ({"libelle": "  "}, "Renseignez la tâche"),
        ({"libelle": "x" * 201}, "200 caractères"),
        ({"date_debut": None}, "date valide"),
        ({"jours_semaine": []}, "au moins un jour"),
        ({"jours_semaine": [7]}, "invalide"),
        ({"type_tache": "mensuelle"}, "type de tâche"),
    ],
)
def test_saisies_refusees(base, champs: dict, message: str) -> None:
    valides = {"libelle": "Tâche", "type_tache": "reguliere", "date_debut": LUNDI, "jours_semaine": [0]}
    with pytest.raises(TacheInvalide, match=message):
        creer_tache(**(valides | champs))
    assert lister_taches() == []


def test_taches_isolees_par_hotel(base) -> None:
    tache = _ponctuelle()
    with db.get_session_globale() as session:
        autre = Hotel(slug="autre", nom="Autre", actif=True)
        session.add(autre)
        session.commit()
        autre_id = autre.id
    with contexte_hotel(autre_id):
        assert lister_taches() == []
        assert taches_du_jour(LUNDI, aujourd_hui=LUNDI)["nb_total"] == 0
        with pytest.raises(TacheInvalide, match="n'existe plus"):
            marquer_tache(tache, LUNDI, None, faite=True)
