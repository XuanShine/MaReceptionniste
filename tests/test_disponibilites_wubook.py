from datetime import date, timedelta
from xmlrpc.client import Fault

import pytest
from fetching_reservations import DatedBatch, Modification, ReservationStatus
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
    deloger_sejours,
    enregistrer_fiche,
    modifier_sejour,
    reprendre_reservation,
    supprimer_sejour,
)
from ma_receptionniste.wubook import ImportWubookImpossible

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
    monkeypatch.setenv("WUBOOK_TOKEN", "token-secret-xyz")
    monkeypatch.setenv("WUBOOK_LCODE", "123456")
    # Évite tout appel réseau lors du rafraîchissement des réservations dans les tests unitaires.
    monkeypatch.setattr(ri, "rafraichir_reservations_wubook_incremental", lambda **kwargs: 0)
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
    with pytest.raises(UploadWubookImpossible, match="même identifiant WuBook"):
        preparer_upload_disponibilites_wubook(VEILLE, AUJOURD_HUI + timedelta(days=2), aujourd_hui=AUJOURD_HUI)


@pytest.mark.parametrize("variable", ["WUBOOK_TOKEN", "WUBOOK_LCODE"])
def test_configuration_manquante_sans_appel(base, catalogue_wubook, env_wubook, monkeypatch, variable):
    monkeypatch.delenv(variable)
    monkeypatch.setattr(
        UpdatingAvailability,
        "fetch_rooms_values",
        lambda self, *args, **kwargs: pytest.fail("Aucun appel distant sans configuration"),
    )
    with pytest.raises(UploadWubookImpossible, match="Configurez"):
        preparer_upload_disponibilites_wubook(VEILLE, AUJOURD_HUI + timedelta(days=2), aujourd_hui=AUJOURD_HUI)


def test_erreur_distant_masque_le_token(base, catalogue_wubook, env_wubook, monkeypatch):
    def echouer(self, dfrom, dto, rooms=None):
        raise Fault(1, "refus pour token-secret-xyz")

    monkeypatch.setattr(UpdatingAvailability, "fetch_rooms_values", echouer)
    with pytest.raises(UploadWubookImpossible) as exc_info:
        preparer_upload_disponibilites_wubook(VEILLE, AUJOURD_HUI + timedelta(days=2), aujourd_hui=AUJOURD_HUI)
    assert "token-secret-xyz" not in str(exc_info.value)
    assert "***" in str(exc_info.value)


def test_sync_auto_deduit_reservations_wubook_reelles_virtuelles_modifs_et_annulations(
    base, catalogue_wubook, env_wubook, monkeypatch
):
    monkeypatch.setenv("WUBOOK_SYNC_AUTO", "1")
    monkeypatch.setenv("WUBOOK_SYNC_DEBOUNCE_SECONDES", "30")

    j1 = AUJOURD_HUI + timedelta(days=1)
    j2 = AUJOURD_HUI + timedelta(days=2)
    j3 = AUJOURD_HUI + timedelta(days=3)
    j4 = AUJOURD_HUI + timedelta(days=4)

    # 1) Nouvelle réservation Internet sur la chambre VIRTUELLE 555 (parent Double 101) sur j1..j2 -> -1 sur 101.
    res_virtuelle = WubookReservation(
        code=888001,
        status=ReservationStatus.CONFIRMED,
        arrival=j1,
        departure=j2,
        amount=100.0,
        id_channel=2,
        customer_name="Alice",
        customer_surname="Virtuelle",
        room_ids=(555,),
        modification=Modification(),
    )

    # 2) Réservation locale (rcode=777001 sur 101, j2..j3), puis modifiée sur WuBook en j2..j4 (rcode=777002).
    with Session(base) as session:
        client = Client(nom="Modif")
        session.add(client)
        session.flush()
        res_locale = Reservation(client_id=client.id, rcode=777001, statut=StatutReservation.confirmee)
        res_annulee_locale = Reservation(client_id=client.id, rcode=777003, statut=StatutReservation.confirmee)
        session.add_all([res_locale, res_annulee_locale])
        session.flush()
        session.add_all(
            [
                Sejour(
                    reservation_id=res_locale.id,
                    chambre_id=catalogue_wubook["chambres"]["101"],
                    date_debut=j2,
                    date_fin=j3,
                ),
                # 3) Réservation locale sur Suite 201 (j1..j2) annulée sur WuBook (rcode=777003) -> libérée (+1).
                Sejour(
                    reservation_id=res_annulee_locale.id,
                    chambre_id=catalogue_wubook["chambres"]["201"],
                    date_debut=j1,
                    date_fin=j2,
                ),
            ]
        )
        session.commit()

    res_modif = WubookReservation(
        code=777002,
        status=ReservationStatus.CONFIRMED,
        arrival=j2,
        departure=j4,
        amount=180.0,
        id_channel=2,
        customer_name="Bob",
        customer_surname="Modif",
        room_ids=(101,),
        modification=Modification(replaces=777001),
    )
    res_annul = WubookReservation(
        code=777003,
        status=ReservationStatus.CANCELLED,
        arrival=j1,
        departure=j2,
        amount=120.0,
        id_channel=2,
        customer_name="Claire",
        customer_surname="Annulee",
        room_ids=(202,),
        modification=Modification(),
    )

    with ri._VERROU_CACHE:
        ri._cache_reservations[888001] = res_virtuelle
        ri._cache_reservations[777002] = res_modif
        ri._cache_reservations[777003] = res_annul
        ri._telecharge_le = ri.datetime.now(ri.UTC)

    # Attendu après déduction :
    # - Double (101, 2 chambres) : j1 = 2-1 = 1 ; j2 = 1+1-1 = 1 ; j3 = 2-1 = 1
    # - Suite (202, 1 chambre)   : j1 = 0+1 = 1 ; j2 = 1 ; j3 = 1
    # WuBook a 2 partout sur Double et 0 sur Suite -> seuls les écarts réels sont calculés.
    monkeypatch.setattr(
        UpdatingAvailability,
        "fetch_rooms_values",
        lambda self, dfrom, dto, rooms=None: _jours_distants(dfrom, dto + timedelta(days=1), {101: 2, 202: 0}),
    )
    envoyes: list[SparseUpdate] = []
    monkeypatch.setattr(UpdatingAvailability, "update_sparse_avail", lambda self, update: envoyes.append(update))

    apercu = preparer_upload_disponibilites_wubook(j1, j4, aujourd_hui=AUJOURD_HUI)
    assert apercu.reservations_internet_en_attente == 3
    assert apercu.nb_nuits_ajustees_ota == 3  # 101 j1 (-1), 101 j3 (-1), 202 j1 (+1) ; 101 j2 net=0
    resultat = envoyer_disponibilites_wubook(apercu)
    assert resultat.nb_nuits_modifiees == 6
    assert {jour.date: jour.avail for jour in envoyes[0].rooms[101]} == {j1: 1, j2: 1, j3: 1}
    assert {jour.date: jour.avail for jour in envoyes[0].rooms[202]} == {j1: 1, j2: 1, j3: 1}


def test_refresh_incremental_et_cycle_periodique_5_minutes(base, catalogue_wubook, monkeypatch):
    monkeypatch.setenv("APP_ENV", "prod")
    monkeypatch.setenv("WUBOOK_TOKEN", "token-secret-xyz")
    monkeypatch.setenv("WUBOOK_LCODE", "123456")
    monkeypatch.setenv("WUBOOK_SYNC_AUTO", "1")
    monkeypatch.setenv("WUBOOK_SYNC_INTERVALLE_SECONDES", "300")
    monkeypatch.setenv("WUBOOK_SYNC_HORIZON_JOURS", "5")
    ri.vider_cache_reservations_internet()
    reinitialiser_etat_sync_disponibilites()

    appels_bookings: list[tuple[str, date, date]] = []
    appels_deleted: list[tuple[date, date]] = []
    appels_fetch_avail: list[tuple[date, date]] = []
    envoyes: list[SparseUpdate] = []

    j1 = AUJOURD_HUI + timedelta(days=1)
    j2 = AUJOURD_HUI + timedelta(days=2)
    nouvelle_ota = WubookReservation(
        code=991001,
        status=ReservationStatus.CONFIRMED,
        arrival=j1,
        departure=j2,
        amount=90.0,
        id_channel=2,
        customer_name="Paul",
        customer_surname="Booking",
        room_ids=(101,),
        modification=Modification(),
    )

    def fake_fetch_bookings(self, dfrom, dto, *, axis="created"):
        appels_bookings.append((axis, dfrom, dto))
        if axis == "created":
            return DatedBatch(reservations=(nouvelle_ota,))
        return DatedBatch(reservations=())

    def fake_fetch_deleted(self, dfrom, dto):
        appels_deleted.append((dfrom, dto))
        return DatedBatch(reservations=())

    def fake_fetch_values(self, dfrom, dto, rooms=None):
        appels_fetch_avail.append((dfrom, dto))
        return _jours_distants(dfrom, dto + timedelta(days=1), {101: 2, 202: 1})

    monkeypatch.setattr(ri._ClientWubook, "fetch_bookings", fake_fetch_bookings)
    monkeypatch.setattr(ri._ClientWubook, "fetch_deleted_bookings", fake_fetch_deleted)
    monkeypatch.setattr(UpdatingAvailability, "fetch_rooms_values", fake_fetch_values)
    monkeypatch.setattr(UpdatingAvailability, "update_sparse_avail", lambda self, upd: envoyes.append(upd))

    # 1er cycle périodique (cache vide) -> téléchargement complet (axis="arrival"), puis fetch_rooms_values.
    dw._prochain_periodique_monotone = 0.0
    dw._prochain_periodique_utc = ri.datetime.now(ri.UTC)
    assert sync_auto_due() is True
    res1 = executer_sync_auto_en_attente(aujourd_hui=AUJOURD_HUI)
    assert len(res1) == 1
    assert appels_bookings[-1][0] == "arrival"
    assert appels_fetch_avail[-1] == (VEILLE, AUJOURD_HUI + timedelta(days=4))
    assert envoyes == []  # déjà à jour

    # 2e cycle périodique 5 min plus tard -> incrémental (1 fetch_bookings created + 1 fetch_deleted_bookings),
    # découvre nouvelle_ota sur j1 -> déduit -1 sur 101 et pousse 1 sur WuBook !
    appels_bookings.clear()
    dw._prochain_periodique_monotone = 0.0
    res2 = executer_sync_auto_en_attente(aujourd_hui=AUJOURD_HUI)
    assert len(res2) == 1
    assert appels_bookings == [("created", VEILLE, AUJOURD_HUI)]
    assert appels_deleted == [(VEILLE, AUJOURD_HUI)]
    assert len(envoyes) == 1
    assert [(j.date, j.avail) for j in envoyes[0].rooms[101]] == [(j1, 1)]

    # Modification DB juste après -> utilise le cache distant frais sans rappeler fetch_rooms_values !
    nb_fetch_avant = len(appels_fetch_avail)
    signaler_modification_disponibilites(j1, j2, aujourd_hui=AUJOURD_HUI)
    dw._prochain_debounce_monotone = 0.0
    res3 = executer_sync_auto_en_attente(aujourd_hui=AUJOURD_HUI)
    assert len(res3) == 1
    assert len(appels_fetch_avail) == nb_fetch_avant
    ri.vider_cache_reservations_internet()
    reinitialiser_etat_sync_disponibilites()


def test_echec_telechargement_reservations_bloque_upload(base, catalogue_wubook, env_wubook, monkeypatch):
    def echouer(**kwargs):
        raise ImportWubookImpossible("Impossible de télécharger les réservations Wubook")

    monkeypatch.setattr(ri, "rafraichir_reservations_wubook_incremental", echouer)
    monkeypatch.setattr(
        UpdatingAvailability,
        "fetch_rooms_values",
        lambda self, *args, **kwargs: pytest.fail("Ne doit pas lire/pousser si le download réservations échoue"),
    )
    with pytest.raises(UploadWubookImpossible, match="télécharger les réservations"):
        preparer_upload_disponibilites_wubook(VEILLE, AUJOURD_HUI + timedelta(days=2), aujourd_hui=AUJOURD_HUI)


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
