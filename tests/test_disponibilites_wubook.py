from datetime import date, timedelta
from types import SimpleNamespace
from xmlrpc.client import Fault

import pytest
from fetching_reservations import Modification, ReservationStatus
from fetching_reservations import Reservation as WubookReservation
from sqlmodel import Session
from wubook.updating_availability import RoomDay, RoomGrid, SparseUpdate, UpdatingAvailability

from ma_receptionniste import disponibilites_wubook as dw
from ma_receptionniste import reservations_internet as ri
from ma_receptionniste.disponibilites_wubook import (
    UploadWubookImpossible,
    environnement_instance,
    envoyer_disponibilites_wubook,
    est_instance_production,
    etat_sync_disponibilites,
    executer_sync_auto_en_attente,
    periode_envoi_complet,
    preparer_upload_disponibilites_wubook,
    reinitialiser_etat_sync_disponibilites,
    signaler_modification_disponibilites,
    sync_auto_active,
    sync_auto_due,
    upload_disponibilites_autorise,
)
from ma_receptionniste.evenements import creer_evenement, modifier_evenement, supprimer_evenement
from ma_receptionniste.models import (
    Chambre,
    ChambreVirtuelle,
    Client,
    ImportanceEvenement,
    Reservation,
    Sejour,
    StatutReservation,
    TypeChambre,
)
from ma_receptionniste.saisie import (
    ajouter_sejour,
    annuler_reservation,
    attribuer_type_chambre,
    creer_chambre,
    creer_reservation,
    declarer_no_show,
    deloger_sejours,
    enregistrer_fiche,
    modifier_sejour,
    reprendre_reservation,
    supprimer_sejour,
)
from ma_receptionniste.wubook import enregistrer_config_wubook_hotel

AUJOURD_HUI = date(2026, 12, 2)
VEILLE = AUJOURD_HUI - timedelta(days=1)


def _jours_distants(
    debut: date, fin_exclue: date, valeurs: dict[int, int | dict[date, int]]
) -> dict[int, dict[date, RoomDay]]:
    resultat: dict[int, dict[date, RoomDay]] = {}
    for rid, spec in valeurs.items():
        jours: dict[date, RoomDay] = {}
        jour = debut
        while jour < fin_exclue:
            avail = spec.get(jour, 0) if isinstance(spec, dict) else spec
            jours[jour] = RoomDay(avail=avail, no_ota=0, booked=0)
            jour += timedelta(days=1)
        resultat[rid] = jours
    return resultat


@pytest.fixture
def env_wubook(monkeypatch):
    monkeypatch.setenv("APP_ENV", "prod")
    monkeypatch.setenv("WUBOOK_SYNC_AUTO", "1")
    enregistrer_config_wubook_hotel(
        lcode="123456",
        token="token-secret-xyz",
        sync_auto=True,
        sync_delai_secondes=600,
        sync_delai_max_secondes=600,
        sync_horizon_jours=365,
    )
    ri.vider_cache_reservations_internet()
    reinitialiser_etat_sync_disponibilites()
    yield
    ri.vider_cache_reservations_internet()
    reinitialiser_etat_sync_disponibilites()


@pytest.fixture
def catalogue_wubook(base):
    with Session(base) as session:
        double = TypeChambre(wubook_id=101, libelle="Double")
        suite = TypeChambre(wubook_id=202, libelle="Suite")
        disparu = TypeChambre(wubook_id=999, libelle="Ancien type")
        local = TypeChambre(libelle="Local")
        session.add_all([double, suite, disparu, local])
        session.flush()
        ch1 = Chambre(nom="101", position=1, type_chambre_id=double.id)
        ch2 = Chambre(nom="102", position=2, type_chambre_id=double.id)
        ch3 = Chambre(nom="201", position=3, type_chambre_id=suite.id)
        ch4 = Chambre(nom="301", position=4, type_chambre_id=local.id)
        virtuelle = ChambreVirtuelle(
            wubook_id=555,
            type_chambre_id=double.id,
            nom_raccourci="1DBL",
            prix_defaut=80,
            prix_mini=50,
        )
        session.add_all([ch1, ch2, ch3, ch4, virtuelle])
        session.commit()
        return {
            "types": {"Double": double.id, "Suite": suite.id, "Ancien": disparu.id, "Local": local.id},
            "chambres": {"101": ch1.id, "102": ch2.id, "201": ch3.id, "301": ch4.id},
        }


def _ajouter_sejour_brut(base, chambre_id: int, debut: date, fin: date) -> None:
    with Session(base) as session:
        client = Client(nom="Test")
        session.add(client)
        session.flush()
        res = Reservation(client_id=client.id, statut=StatutReservation.confirmee)
        session.add(res)
        session.flush()
        session.add(Sejour(reservation_id=res.id, chambre_id=chambre_id, date_debut=debut, date_fin=fin))
        session.commit()


def test_inclut_nuit_passee_et_recadre_dates_trop_anciennes(base, catalogue_wubook, env_wubook, monkeypatch):
    _ajouter_sejour_brut(base, catalogue_wubook["chambres"]["101"], VEILLE, AUJOURD_HUI)
    appels_fetch: list[tuple[date, date, list[int] | None]] = []

    def fake_fetch(self, dfrom, dto, rooms=None):
        appels_fetch.append((dfrom, dto, list(rooms) if rooms is not None else None))
        return _jours_distants(dfrom, dto + timedelta(days=1), {101: 2, 202: 1})

    monkeypatch.setattr(UpdatingAvailability, "fetch_rooms_values", fake_fetch)

    apercu = preparer_upload_disponibilites_wubook(
        AUJOURD_HUI - timedelta(days=4),
        AUJOURD_HUI + timedelta(days=2),
        aujourd_hui=AUJOURD_HUI,
    )

    assert len(appels_fetch) == 1
    dfrom, dto, rooms_demandes = appels_fetch[0]
    assert (dfrom, dto) == (VEILLE, AUJOURD_HUI + timedelta(days=1))
    # Seuls les TypeChambre réels avec wubook_id sont demandés (jamais la chambre virtuelle 555).
    assert set(rooms_demandes or []) == {101, 202, 999}
    assert 555 not in (rooms_demandes or [])
    assert apercu.debut == VEILLE
    assert apercu.fin == AUJOURD_HUI + timedelta(days=2)
    assert apercu.jours_passes_ignores == 3
    assert apercu.nb_types_compares == 2
    assert apercu.types_sans_wubook_id == ("Local",)
    assert apercu.types_absents_wubook == ("Ancien type",)
    # Seule la veille a changé sur Double (2 -> 1), aucune chambre virtuelle incluse.
    assert [(e.wubook_id, e.jour, e.distant, e.local) for e in apercu.ecarts] == [(101, VEILLE, 2, 1)]


@pytest.mark.parametrize(
    ("debut", "fin", "motif"),
    [
        (AUJOURD_HUI, AUJOURD_HUI, "après la date de début"),
        (AUJOURD_HUI - timedelta(days=5), VEILLE, "trop ancienne"),
        (AUJOURD_HUI, date(2028, 12, 4), "au-delà"),
    ],
)
def test_periodes_invalides_refusees_sans_appel_distant(
    base, catalogue_wubook, env_wubook, monkeypatch, debut, fin, motif
):
    def interdit(self, *args, **kwargs):
        pytest.fail("Aucun appel distant attendu")

    monkeypatch.setattr(UpdatingAvailability, "fetch_rooms_values", interdit)
    with pytest.raises(UploadWubookImpossible, match=motif):
        preparer_upload_disponibilites_wubook(debut, fin, aujourd_hui=AUJOURD_HUI)


def test_deja_a_jour_ne_fait_aucun_appel_ecriture(base, catalogue_wubook, env_wubook, monkeypatch):
    monkeypatch.setattr(
        UpdatingAvailability,
        "fetch_rooms_values",
        lambda self, dfrom, dto, rooms=None: _jours_distants(dfrom, dto + timedelta(days=1), {101: 2, 202: 1}),
    )

    def interdit(self, *args, **kwargs):
        pytest.fail("Aucun appel d'écriture attendu quand tout est à jour")

    monkeypatch.setattr(UpdatingAvailability, "update_avail", interdit)
    monkeypatch.setattr(UpdatingAvailability, "update_sparse_avail", interdit)

    apercu = preparer_upload_disponibilites_wubook(VEILLE, AUJOURD_HUI + timedelta(days=3), aujourd_hui=AUJOURD_HUI)
    assert apercu.nb_ecarts == 0
    resultat = envoyer_disponibilites_wubook(apercu)
    assert resultat.methode == "aucune"
    assert resultat.nb_appels == 0
    assert resultat.nb_nuits_modifiees == 0


def test_petit_delta_utilise_sparse_sans_toucher_no_ota(base, catalogue_wubook, env_wubook, monkeypatch):
    _ajouter_sejour_brut(base, catalogue_wubook["chambres"]["101"], VEILLE, AUJOURD_HUI + timedelta(days=1))
    monkeypatch.setattr(
        UpdatingAvailability,
        "fetch_rooms_values",
        lambda self, dfrom, dto, rooms=None: _jours_distants(dfrom, dto + timedelta(days=1), {101: 2, 202: 1}),
    )
    envoyes: list[SparseUpdate] = []
    monkeypatch.setattr(UpdatingAvailability, "update_sparse_avail", lambda self, update: envoyes.append(update))
    monkeypatch.setattr(
        UpdatingAvailability,
        "update_avail",
        lambda self, grid: pytest.fail("update_sparse_avail attendu pour un petit delta"),
    )

    apercu = preparer_upload_disponibilites_wubook(VEILLE, AUJOURD_HUI + timedelta(days=10), aujourd_hui=AUJOURD_HUI)
    resultat = envoyer_disponibilites_wubook(apercu)

    assert resultat.methode == "sparse"
    assert resultat.nb_appels == 1
    assert resultat.nb_nuits_modifiees == 2
    assert resultat.nb_types_modifies == 1
    assert len(envoyes) == 1
    assert list(envoyes[0].rooms) == [101]
    assert [(jour.date, jour.avail, jour.no_ota) for jour in envoyes[0].rooms[101]] == [
        (VEILLE, 1, None),
        (AUJOURD_HUI, 1, None),
    ]
    etat = etat_sync_disponibilites()
    assert etat.dernier_envoi_le == resultat.envoye_le
    assert etat.dernier_resultat == resultat


def test_gros_delta_utilise_grille_decoupee_et_omet_chambres_inchangees(
    base, catalogue_wubook, env_wubook, monkeypatch
):
    # Double (101) a 2 chambres locales vs 0 sur WuBook pendant 10 jours ; Suite (202) déjà synchro (1 == 1).
    monkeypatch.setattr(dw, "SEUIL_SPARSE_CELLULES", 3)
    monkeypatch.setattr(dw, "MAX_CELLULES_PAR_APPEL", 4)
    monkeypatch.setattr(
        UpdatingAvailability,
        "fetch_rooms_values",
        lambda self, dfrom, dto, rooms=None: _jours_distants(dfrom, dto + timedelta(days=1), {101: 0, 202: 1}),
    )
    grilles: list[RoomGrid] = []
    monkeypatch.setattr(UpdatingAvailability, "update_avail", lambda self, grid: grilles.append(grid))
    monkeypatch.setattr(
        UpdatingAvailability,
        "update_sparse_avail",
        lambda self, update: pytest.fail("update_avail attendu pour un gros delta dense"),
    )

    apercu = preparer_upload_disponibilites_wubook(VEILLE, VEILLE + timedelta(days=10), aujourd_hui=AUJOURD_HUI)
    resultat = envoyer_disponibilites_wubook(apercu)

    assert resultat.methode == "grille"
    # 10 jours / 4 jours par tranche => 3 appels (4 + 4 + 2).
    assert resultat.nb_appels == 3
    assert resultat.nb_nuits_modifiees == 10
    assert [len(g.rooms[101]) for g in grilles] == [4, 4, 2]
    # Suite (202) sans écart est omise ; no_ota toujours None.
    assert all(list(g.rooms) == [101] for g in grilles)
    assert all(p.avail == 2 and p.no_ota is None for g in grilles for p in g.rooms[101])


def test_doublon_wubook_id_refuse(base, catalogue_wubook, env_wubook, monkeypatch):
    with Session(base) as session:
        session.add(TypeChambre(wubook_id=101, libelle="Doublon"))
        session.commit()
    monkeypatch.setattr(
        UpdatingAvailability,
        "fetch_rooms_values",
        lambda self, *args, **kwargs: pytest.fail("Aucun appel distant si doublon local"),
    )
    with pytest.raises(UploadWubookImpossible, match="même identifiant Channel Manager"):
        preparer_upload_disponibilites_wubook(VEILLE, AUJOURD_HUI + timedelta(days=2), aujourd_hui=AUJOURD_HUI)


@pytest.mark.parametrize("champ", ["token", "lcode"])
def test_configuration_manquante_sans_appel(base, catalogue_wubook, env_wubook, monkeypatch, champ):
    if champ == "token":
        enregistrer_config_wubook_hotel(lcode="123456", effacer_token=True)
    else:
        enregistrer_config_wubook_hotel(lcode=None, token="token-secret-xyz")
    monkeypatch.setattr(
        UpdatingAvailability,
        "fetch_rooms_values",
        lambda self, *args, **kwargs: pytest.fail("Aucun appel distant sans configuration"),
    )
    with pytest.raises(UploadWubookImpossible, match="Renseignez le code établissement"):
        preparer_upload_disponibilites_wubook(VEILLE, AUJOURD_HUI + timedelta(days=2), aujourd_hui=AUJOURD_HUI)


def test_erreur_distant_masque_le_token(base, catalogue_wubook, env_wubook, monkeypatch):
    def echouer(self, dfrom, dto, rooms=None):
        raise Fault(1, "refus pour token-secret-xyz")

    monkeypatch.setattr(UpdatingAvailability, "fetch_rooms_values", echouer)
    with pytest.raises(UploadWubookImpossible) as exc_info:
        preparer_upload_disponibilites_wubook(VEILLE, AUJOURD_HUI + timedelta(days=2), aujourd_hui=AUJOURD_HUI)
    assert "token-secret-xyz" not in str(exc_info.value)
    assert "***" in str(exc_info.value)


def test_sync_auto_groupe_les_modifications_sur_dix_minutes(env_wubook, monkeypatch):
    monkeypatch.setenv("WUBOOK_SYNC_AUTO", "1")
    enregistrer_config_wubook_hotel(
        lcode="123456",
        token="token-secret-xyz",
        sync_auto=True,
        sync_delai_secondes=600,
        sync_delai_max_secondes=600,
    )
    base_ts = 1_700_000_000.0
    secondes = 0
    monkeypatch.setattr(dw, "time", SimpleNamespace(time=lambda: base_ts + secondes))

    signaler_modification_disponibilites(VEILLE, AUJOURD_HUI, aujourd_hui=AUJOURD_HUI)
    secondes = 599
    assert sync_auto_due() is False
    signaler_modification_disponibilites(AUJOURD_HUI, AUJOURD_HUI + timedelta(days=1), aujourd_hui=AUJOURD_HUI)
    assert sync_auto_due() is False
    secondes = 600
    assert sync_auto_due() is True


@pytest.mark.parametrize("modification", [Modification(), Modification(replaces=888000)], ids=["nouvelle", "modifiee"])
def test_sync_auto_collecte_les_modifications_et_protege_contre_surreservation_ota(
    base, catalogue_wubook, env_wubook, monkeypatch, modification
):
    monkeypatch.setenv("WUBOOK_SYNC_AUTO", "1")
    enregistrer_config_wubook_hotel(
        lcode="123456",
        token="token-secret-xyz",
        sync_auto=True,
        sync_delai_secondes=300,
        sync_delai_max_secondes=300,
    )

    # Simule une réservation Internet en attente le jour J+1 sur Double (non encore importée en local).
    aujourd_hui = date.today()
    j1 = aujourd_hui + timedelta(days=1)
    j2 = aujourd_hui + timedelta(days=2)
    res_ota = WubookReservation(
        code=888001,
        status=ReservationStatus.CONFIRMED,
        arrival=j1,
        departure=j2,
        amount=100.0,
        id_channel=2,
        customer_name="Alice",
        customer_surname="OTA",
        room_ids=(101,),
        modification=modification,
    )
    ri.ecrire_cache_reservations_internet({888001: res_ota})

    # Ajoute un séjour local sur Suite le jour j1 (baisse 1 -> 0).
    # Double a 2 en local vs 1 sur WuBook : la hausse doit être bloquée par l'OTA en attente.
    res_id = creer_reservation()
    ajouter_sejour(res_id, catalogue_wubook["chambres"]["201"], j1, j2)
    assert etat_sync_disponibilites().nb_jours_en_attente >= 1
    assert sync_auto_due() is False  # debounce 300 s pas encore écoulé

    monkeypatch.setattr(
        UpdatingAvailability,
        "fetch_rooms_values",
        lambda self, dfrom, dto, rooms=None: _jours_distants(dfrom, dto + timedelta(days=1), {101: 1, 202: 1}),
    )
    envoyes: list[SparseUpdate] = []
    monkeypatch.setattr(UpdatingAvailability, "update_sparse_avail", lambda self, update: envoyes.append(update))

    # Forcer l'exécution auto : Suite baisse (1 -> 0) est envoyée, Double hausse (1 -> 2) est bloquée !
    resultats = executer_sync_auto_en_attente(forcer=True, aujourd_hui=aujourd_hui)
    assert len(resultats) == 1
    assert resultats[0].nb_nuits_modifiees == 1
    assert resultats[0].nb_hausses_reportees_ota == 1
    assert list(envoyes[0].rooms) == [202]
    assert envoyes[0].rooms[202][0].avail == 0
    etat = etat_sync_disponibilites()
    assert etat.nb_jours_en_attente == 0
    assert j1 in etat.dates_reportees_ota


def test_sync_auto_declencheurs_sejours_evenements_et_catalogue(base, catalogue_wubook, env_wubook, monkeypatch):
    monkeypatch.setenv("WUBOOK_SYNC_AUTO", "1")
    j1 = date.today() + timedelta(days=2)
    j2 = j1 + timedelta(days=2)
    j3 = j2 + timedelta(days=1)

    res_id = creer_reservation()
    sejour_id = ajouter_sejour(res_id, catalogue_wubook["chambres"]["101"], j1, j2)
    assert etat_sync_disponibilites().nb_jours_en_attente == 2

    # Modifier uniquement le prix ne doit pas remettre en file.
    reinitialiser_etat_sync_disponibilites()
    modifier_sejour(sejour_id, catalogue_wubook["chambres"]["101"], j1, j2, 2, 0, 9900, None)
    assert etat_sync_disponibilites().nb_jours_en_attente == 0

    # Modifier les dates met en file ancienne + nouvelle plage.
    modifier_sejour(sejour_id, catalogue_wubook["chambres"]["101"], j1, j3, 2, 0, 9900, None)
    assert etat_sync_disponibilites().nb_jours_en_attente == 3

    # Délogement intra-type (101 -> 102, même type Double) ne déclenche pas ; inter-types (102 -> 201) déclenche.
    reinitialiser_etat_sync_disponibilites()
    deloger_sejours({sejour_id: catalogue_wubook["chambres"]["102"]})
    assert etat_sync_disponibilites().nb_jours_en_attente == 0
    deloger_sejours({sejour_id: catalogue_wubook["chambres"]["201"]})
    assert etat_sync_disponibilites().nb_jours_en_attente == 3

    # Annulation / reprise / changement statut via fiche.
    reinitialiser_etat_sync_disponibilites()
    annuler_reservation(res_id)
    assert etat_sync_disponibilites().nb_jours_en_attente == 3
    reinitialiser_etat_sync_disponibilites()
    reprendre_reservation(res_id, None)
    assert etat_sync_disponibilites().nb_jours_en_attente == 3
    reinitialiser_etat_sync_disponibilites()
    enregistrer_fiche(res_id, None, {"statut": StatutReservation.annulee.value})
    assert etat_sync_disponibilites().nb_jours_en_attente == 3
    enregistrer_fiche(res_id, None, {"statut": StatutReservation.confirmee.value})
    reinitialiser_etat_sync_disponibilites()
    supprimer_sejour(sejour_id)
    assert etat_sync_disponibilites().nb_jours_en_attente == 3

    # Événements non bloquants vs bloquants.
    reinitialiser_etat_sync_disponibilites()
    ev_id = creer_evenement(
        date_debut=j1,
        date_fin=j1,
        importance=ImportanceEvenement.informative,
        note="Info",
        bloquer_reservations=False,
        toutes_chambres=True,
    )
    assert etat_sync_disponibilites().nb_jours_en_attente == 0
    modifier_evenement(
        ev_id,
        date_debut=j1,
        date_fin=j1,
        importance=ImportanceEvenement.bloquant,
        note="Travaux",
        bloquer_reservations=True,
        toutes_chambres=True,
    )
    assert etat_sync_disponibilites().nb_jours_en_attente == 1
    reinitialiser_etat_sync_disponibilites()
    supprimer_evenement(ev_id)
    assert etat_sync_disponibilites().nb_jours_en_attente == 1

    # Changement de catalogue (ajout chambre avec type, changement de type).
    reinitialiser_etat_sync_disponibilites()
    nouvelle_id = creer_chambre("105", 10, type_chambre_id=catalogue_wubook["types"]["Double"])
    assert etat_sync_disponibilites().nb_jours_en_attente > 300
    reinitialiser_etat_sync_disponibilites()
    attribuer_type_chambre(nouvelle_id, catalogue_wubook["types"]["Suite"])
    assert etat_sync_disponibilites().nb_jours_en_attente > 300


def test_sync_auto_retry_sur_echec_et_dedup_apres_envoi_manuel(base, catalogue_wubook, env_wubook, monkeypatch):
    monkeypatch.setenv("WUBOOK_SYNC_AUTO", "1")
    j1 = AUJOURD_HUI + timedelta(days=1)
    j2 = j1 + timedelta(days=2)
    signaler_modification_disponibilites(j1, j2, aujourd_hui=AUJOURD_HUI)
    assert etat_sync_disponibilites().nb_jours_en_attente == 2

    # Échec réseau -> remet les dates en attente et mémorise l'erreur.
    def echouer(self, dfrom, dto, rooms=None):
        raise ConnectionError("WuBook hors ligne")

    monkeypatch.setattr(UpdatingAvailability, "fetch_rooms_values", echouer)
    assert executer_sync_auto_en_attente(forcer=True, aujourd_hui=AUJOURD_HUI) == []
    etat = etat_sync_disponibilites()
    assert etat.nb_jours_en_attente == 2
    assert etat.derniere_erreur is not None and "WuBook hors ligne" in etat.derniere_erreur

    # Un envoi manuel réussi sur la plage retire les dates de la file auto et efface l'erreur.
    monkeypatch.setattr(
        UpdatingAvailability,
        "fetch_rooms_values",
        lambda self, dfrom, dto, rooms=None: _jours_distants(dfrom, dto + timedelta(days=1), {101: 2, 202: 1}),
    )
    apercu = preparer_upload_disponibilites_wubook(VEILLE, j2, aujourd_hui=AUJOURD_HUI)
    envoyer_disponibilites_wubook(apercu)
    etat_apres = etat_sync_disponibilites()
    assert etat_apres.nb_jours_en_attente == 0
    assert etat_apres.derniere_erreur is None


@pytest.mark.parametrize("valeur_env", [None, "", "test", "dev", "staging"])
def test_instance_test_bloque_envoi_et_sync_auto(base, catalogue_wubook, env_wubook, monkeypatch, valeur_env):
    if valeur_env is None:
        monkeypatch.delenv("APP_ENV", raising=False)
    else:
        monkeypatch.setenv("APP_ENV", valeur_env)
    monkeypatch.setenv("WUBOOK_SYNC_AUTO", "1")

    assert est_instance_production() is False
    assert upload_disponibilites_autorise() is False
    assert sync_auto_active() is False
    assert environnement_instance() == (valeur_env or "test")

    # Les modifications ne sont même pas empilées hors prod.
    signaler_modification_disponibilites(AUJOURD_HUI, AUJOURD_HUI + timedelta(days=2), aujourd_hui=AUJOURD_HUI)
    assert etat_sync_disponibilites().nb_jours_en_attente == 0

    # La préparation reste en lecture seule, mais l'envoi refuse toute écriture.
    monkeypatch.setattr(
        UpdatingAvailability,
        "fetch_rooms_values",
        lambda self, dfrom, dto, rooms=None: _jours_distants(dfrom, dto + timedelta(days=1), {101: 0, 202: 1}),
    )
    monkeypatch.setattr(
        UpdatingAvailability,
        "update_avail",
        lambda self, grid: pytest.fail("Aucune écriture autorisée hors production"),
    )
    monkeypatch.setattr(
        UpdatingAvailability,
        "update_sparse_avail",
        lambda self, update: pytest.fail("Aucune écriture autorisée hors production"),
    )

    apercu = preparer_upload_disponibilites_wubook(VEILLE, AUJOURD_HUI + timedelta(days=2), aujourd_hui=AUJOURD_HUI)
    assert apercu.nb_ecarts > 0
    with pytest.raises(UploadWubookImpossible, match="hors production"):
        envoyer_disponibilites_wubook(apercu)


@pytest.mark.parametrize("valeur_env", ["prod", "PROD", "production", " Production "])
def test_instance_prod_autorise_envoi_et_sync_auto(env_wubook, monkeypatch, valeur_env):
    monkeypatch.setenv("APP_ENV", valeur_env)
    monkeypatch.setenv("WUBOOK_SYNC_AUTO", "1")
    assert est_instance_production() is True
    assert upload_disponibilites_autorise() is True
    assert sync_auto_active() is True


def test_periode_envoi_complet(env_wubook):
    enregistrer_config_wubook_hotel(lcode="123456", token="token-secret-xyz", sync_horizon_jours=40)
    assert periode_envoi_complet(aujourd_hui=AUJOURD_HUI) == (VEILLE, AUJOURD_HUI + timedelta(days=40))


def test_sync_auto_no_show_reprise_et_delogement_inactif(base, catalogue_wubook, env_wubook, monkeypatch):
    monkeypatch.setenv("WUBOOK_SYNC_AUTO", "1")
    j1 = date.today() + timedelta(days=2)
    j2 = j1 + timedelta(days=2)

    res_id = creer_reservation()
    sejour_id = ajouter_sejour(res_id, catalogue_wubook["chambres"]["101"], j1, j2)

    reinitialiser_etat_sync_disponibilites()
    declarer_no_show(res_id)
    assert etat_sync_disponibilites().nb_jours_en_attente == 2

    # Déloger un séjour no-show (même inter-types 101 -> 201) ne doit pas déclencher de sync WuBook
    reinitialiser_etat_sync_disponibilites()
    deloger_sejours({sejour_id: catalogue_wubook["chambres"]["201"]})
    assert etat_sync_disponibilites().nb_jours_en_attente == 0

    reprendre_reservation(res_id, None)
    assert etat_sync_disponibilites().nb_jours_en_attente == 2
