from datetime import date, timedelta

import pytest
from nicegui import ui
from nicegui.testing import User
from sqlmodel import Session
from wubook.updating_availability import RoomDay, SparseUpdate, UpdatingAvailability

from ma_receptionniste.auth import register_user
from ma_receptionniste.disponibilites_wubook import (
    etat_sync_disponibilites,
    signaler_modification_disponibilites,
)
from ma_receptionniste.facturation import aujourd_hui_hotel
from ma_receptionniste.models import Chambre, Client, Reservation, Sejour, TypeChambre
from ma_receptionniste.wubook import enregistrer_config_wubook_hotel


@pytest.fixture
def catalogue_disponibilites(base) -> tuple[int, int]:
    with Session(base) as session:
        double = TypeChambre(libelle="Double", wubook_id=101)
        suite = TypeChambre(libelle="Suite", wubook_id=202)
        client = Client(nom="Occupant")
        session.add_all([double, suite, client])
        session.flush()
        chambre = Chambre(nom="101", position=1, type_chambre_id=double.id)
        session.add_all(
            [
                chambre,
                Chambre(nom="102", position=2, type_chambre_id=double.id),
                Chambre(nom="301", position=3),
            ]
        )
        reservation = Reservation(client_id=client.id)
        session.add(reservation)
        session.flush()
        session.add(
            Sejour(
                reservation_id=reservation.id,
                chambre_id=chambre.id,
                date_debut=date.today(),
                date_fin=date.today() + timedelta(days=1),
            )
        )
        session.commit()
        return double.id, suite.id


async def _ouvrir(user: User, base) -> None:
    with Session(base) as session:
        register_user(session, "disponibilites@hotel-panorama.fr", "Réception", "panorama-disponibilites")
    await user.open("/login")
    user.find("Email").type("disponibilites@hotel-panorama.fr")
    user.find("Mot de passe").type("panorama-disponibilites")
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)
    assert any(lien.props.get("href") == "/disponibilites" for lien in user.find(ui.link).elements)
    await user.open("/disponibilites")
    await user.should_see("365 nuits", retries=30)


async def test_periode_par_defaut_et_types_en_colonnes(user: User, base, catalogue_disponibilites) -> None:
    double_id, suite_id = catalogue_disponibilites
    await _ouvrir(user, base)
    debut = next(iter(user.find(marker="disponibilites-debut").elements))
    fin = next(iter(user.find(marker="disponibilites-fin").elements))
    assert debut.value == date.today().isoformat()
    assert fin.value == (date.today() + timedelta(days=365)).isoformat()
    tableau = next(iter(user.find(marker="tableau-disponibilites").elements))
    assert [colonne["label"] for colonne in tableau.columns] == ["Date", "Double", "Suite"]
    assert len(tableau.rows) == 365
    assert tableau.rows[0] == {
        "id": date.today().isoformat(),
        "date": date.today().strftime("%d/%m/%Y"),
        f"type_{double_id}": 1,
        f"type_{suite_id}": 0,
    }
    assert tableau.rows[1][f"type_{double_id}"] == 2
    assert tableau.rows[-1]["id"] == (date.today() + timedelta(days=364)).isoformat()


async def test_changer_la_periode(user: User, base, catalogue_disponibilites) -> None:
    await _ouvrir(user, base)
    debut = date.today() + timedelta(days=1)
    fin = debut + timedelta(days=2)
    user.find(marker="disponibilites-debut").clear().type(debut.isoformat())
    user.find(marker="disponibilites-fin").clear().type(fin.isoformat())
    user.find("Afficher").click()
    await user.should_see("2 nuits")
    tableau = next(iter(user.find(marker="tableau-disponibilites").elements))
    assert [ligne["id"] for ligne in tableau.rows] == [
        debut.isoformat(),
        (debut + timedelta(days=1)).isoformat(),
    ]


@pytest.mark.parametrize("decalage", [0, -1])
async def test_periode_invalide_conserve_le_tableau(user: User, base, catalogue_disponibilites, decalage) -> None:
    await _ouvrir(user, base)
    tableau = next(iter(user.find(marker="tableau-disponibilites").elements))
    avant = list(tableau.rows)
    user.find(marker="disponibilites-fin").clear().type((date.today() + timedelta(days=decalage)).isoformat())
    user.find("Afficher").click()
    await user.should_see("La date de fin doit être après la date de début")
    assert tableau.rows == avant


async def test_date_manquante(user: User, base) -> None:
    await _ouvrir(user, base)
    user.find(marker="disponibilites-debut").clear()
    user.find("Afficher").click()
    await user.should_see("Renseignez deux dates valides")


async def test_aucun_type(user: User, base) -> None:
    await _ouvrir(user, base)
    await user.should_see("Aucun type de chambre configuré.")
    await user.should_not_see(marker="tableau-disponibilites")


def _valeurs_distantes(dfrom: date, dto: date, par_room: dict[int, int]) -> dict[int, dict[date, RoomDay]]:
    res: dict[int, dict[date, RoomDay]] = {}
    for rid, avail in par_room.items():
        jours: dict[date, RoomDay] = {}
        jour = dfrom
        while jour <= dto:
            jours[jour] = RoomDay(avail=avail, no_ota=0, booked=0)
            jour += timedelta(days=1)
        res[rid] = jours
    return res


async def test_upload_wubook_apercu_annulation_puis_confirmation(
    user: User, base, catalogue_disponibilites, monkeypatch
) -> None:
    monkeypatch.setenv("APP_ENV", "prod")
    enregistrer_config_wubook_hotel(lcode="999999", token="token-ui")
    appels_fetch: list[tuple[date, date]] = []
    appels_sparse: list[SparseUpdate] = []

    def fake_fetch(self, dfrom, dto, rooms=None):
        appels_fetch.append((dfrom, dto))
        # Double a 1 dispo aujourd'hui (2 les autres jours) vs 2 sur WuBook ; Suite 0 partout.
        return _valeurs_distantes(dfrom, dto, {101: 2, 202: 0})

    monkeypatch.setattr(UpdatingAvailability, "fetch_rooms_values", fake_fetch)
    monkeypatch.setattr(UpdatingAvailability, "update_sparse_avail", lambda self, upd: appels_sparse.append(upd))

    await _ouvrir(user, base)
    debut = date.today()
    fin = debut + timedelta(days=2)
    user.find(marker="disponibilites-debut").clear().type(debut.isoformat())
    user.find(marker="disponibilites-fin").clear().type(fin.isoformat())

    # Clic Envoyer -> inclut la nuit précédente (veille) et ouvre le dialogue d'aperçu.
    user.find(marker="envoyer-wubook").click()
    await user.should_see("Envoyer les disponibilités sur le Channel Manager ?", retries=30)
    await user.should_see("1 nuit à mettre à jour", retries=30)
    assert appels_fetch[-1] == (debut - timedelta(days=1), fin - timedelta(days=1))

    # Annulation : aucun envoi.
    user.find("Annuler").click()
    assert appels_sparse == []

    # Réouverture + confirmation : envoi effectif + mise à jour de l'état en mémoire.
    user.find(marker="envoyer-wubook").click()
    await user.should_see("Confirmer l'envoi", retries=30)
    user.find(marker="confirmer-upload-wubook").click()
    await user.should_see("1 nuit envoyée sur le Channel Manager (1 type)", retries=30)
    assert len(appels_sparse) == 1
    assert etat_sync_disponibilites().dernier_envoi_le is not None
    await user.should_see("Dernier envoi Channel Manager :", retries=30)


async def test_upload_wubook_deja_a_jour_et_sync_auto_maintenant(
    user: User, base, catalogue_disponibilites, monkeypatch
) -> None:
    monkeypatch.setenv("APP_ENV", "prod")
    enregistrer_config_wubook_hotel(
        lcode="999999",
        token="token-ui",
        sync_auto=True,
        sync_delai_secondes=300,
        sync_delai_max_secondes=300,
    )
    monkeypatch.setenv("WUBOOK_SYNC_AUTO", "1")
    demain = date.today() + timedelta(days=1)
    signaler_modification_disponibilites(demain, demain + timedelta(days=1))

    monkeypatch.setattr(
        UpdatingAvailability,
        "fetch_rooms_values",
        lambda self, dfrom, dto, rooms=None: _valeurs_distantes(dfrom, dto, {101: 2, 202: 0}),
    )

    await _ouvrir(user, base)
    await user.should_see("Synchro auto : 1 jour en attente", retries=30)
    user.find(marker="wubook-sync-maintenant").click()
    await user.should_see("le Channel Manager était déjà à jour", retries=30)
    assert etat_sync_disponibilites().nb_jours_en_attente == 0

    # Période déjà à jour : pas de dialogue.
    user.find(marker="disponibilites-debut").clear().type(demain.isoformat())
    user.find(marker="disponibilites-fin").clear().type((demain + timedelta(days=2)).isoformat())
    user.find(marker="envoyer-wubook").click()
    await user.should_see("Les disponibilités Channel Manager sont déjà à jour sur cette période", retries=30)


async def test_upload_wubook_desactive_sur_instance_test(
    user: User, base, catalogue_disponibilites, monkeypatch
) -> None:
    monkeypatch.setenv("APP_ENV", "test")
    enregistrer_config_wubook_hotel(lcode="999999", token="token-ui")
    monkeypatch.setattr(
        UpdatingAvailability,
        "fetch_rooms_values",
        lambda self, *args, **kwargs: pytest.fail("Aucun appel WuBook attendu en mode test"),
    )

    await _ouvrir(user, base)
    await user.should_see("envoi Channel Manager désactivé", retries=30)
    bouton_wubook = next(iter(user.find(marker="envoyer-wubook").elements))
    bouton_complet = next(iter(user.find(marker="envoi-complet-wubook").elements))
    assert bouton_wubook.enabled is False
    assert bouton_complet.enabled is False


async def test_envoi_complet_ignore_les_dates_ecran_affiche_aide_et_confirme(
    user: User, base, catalogue_disponibilites, monkeypatch
) -> None:
    monkeypatch.setenv("APP_ENV", "prod")
    enregistrer_config_wubook_hotel(lcode="999999", token="token-ui", sync_auto=False, sync_horizon_jours=40)
    appels_fetch: list[tuple[date, date]] = []
    appels_sparse: list[SparseUpdate] = []

    def fake_fetch(self, dfrom, dto, rooms=None):
        appels_fetch.append((dfrom, dto))
        return _valeurs_distantes(dfrom, dto, {101: 2, 202: 0})

    monkeypatch.setattr(UpdatingAvailability, "fetch_rooms_values", fake_fetch)
    monkeypatch.setattr(UpdatingAvailability, "update_sparse_avail", lambda self, upd: appels_sparse.append(upd))

    await _ouvrir(user, base)
    bouton_complet = next(iter(user.find(marker="envoi-complet-wubook").elements))
    bulles = [el.text for el in bouton_complet.descendants() if isinstance(el, ui.tooltip)]
    assert any("À utiliser quand la liaison a été coupée puis rétablie" in texte for texte in bulles)

    debut = date.today() + timedelta(days=5)
    user.find(marker="disponibilites-debut").clear().type(debut.isoformat())
    user.find(marker="disponibilites-fin").clear().type((debut + timedelta(days=2)).isoformat())

    user.find(marker="envoi-complet-wubook").click()
    await user.should_see("1 nuit à mettre à jour", retries=30)
    dialogue = next(iter(user.find(marker="dialogue-upload-wubook").elements))
    assert dialogue.value is True
    ref = aujourd_hui_hotel()
    assert appels_fetch[-1] == (ref - timedelta(days=1), ref + timedelta(days=39))
    assert appels_sparse == []

    user.find(marker="confirmer-upload-wubook").click()
    await user.should_see("1 nuit envoyée sur le Channel Manager (1 type)", retries=30)
    assert len(appels_sparse) == 1


async def test_envoi_complet_deja_a_jour(
    user: User, base, catalogue_disponibilites, monkeypatch
) -> None:
    monkeypatch.setenv("APP_ENV", "prod")
    enregistrer_config_wubook_hotel(lcode="999999", token="token-ui", sync_auto=False, sync_horizon_jours=40)
    appels_ecriture: list[object] = []

    def fake_fetch(self, dfrom, dto, rooms=None):
        valeurs = _valeurs_distantes(dfrom, dto, {101: 2, 202: 0})
        if dfrom <= date.today() <= dto:
            valeurs[101][date.today()] = RoomDay(avail=1, no_ota=0, booked=0)
        return valeurs

    monkeypatch.setattr(UpdatingAvailability, "fetch_rooms_values", fake_fetch)
    monkeypatch.setattr(UpdatingAvailability, "update_sparse_avail", lambda self, upd: appels_ecriture.append(upd))
    monkeypatch.setattr(UpdatingAvailability, "update_avail", lambda self, grid: appels_ecriture.append(grid))

    await _ouvrir(user, base)
    user.find(marker="envoi-complet-wubook").click()
    await user.should_see("Toutes les disponibilités sont déjà à jour sur le Channel Manager.", retries=30)
    assert appels_ecriture == []
