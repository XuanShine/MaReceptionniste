from datetime import UTC, date, datetime, timedelta

import pytest
import sqlalchemy as sa
from faux_wubook import (
    DOUBLE_BALCON,
    DOUBLE_CLASSIQUE,
    JETON,
    LCODE,
    SINGLE_BALCON,
    SINGLE_CLASSIQUE,
    FauxWubook,
    Refus,
)
from sqlmodel import select

from ma_receptionniste.db import get_session
from ma_receptionniste.disponibilites_wubook import etat_sync_disponibilites
from ma_receptionniste.models import (
    Chambre,
    ChambreVirtuelle,
    Client,
    Hotel,
    NatureHebergement,
    Reservation,
    Sejour,
    TypeChambre,
)
from ma_receptionniste.tarifs import Origine
from ma_receptionniste.tarifs_wubook import lire_wubook
from ma_receptionniste.types_wubook import (
    DifferencesPerimees,
    NatureEcartType,
    SynchronisationImpossible,
    comparer_types,
    envoyer_types,
    lire_types_wubook,
    relier,
    telecharger_types,
    verification_types_necessaire,
)
from ma_receptionniste.wubook import enregistrer_config_wubook_hotel

_METHODES_ECRITURE = frozenset({"new_room", "new_virtual_room", "mod_room", "mod_virtual_room", "del_room"})


@pytest.fixture
def catalogue_synchronise(faux_wubook: FauxWubook, monkeypatch: pytest.MonkeyPatch) -> FauxWubook:
    """Catalogue déjà lu et téléchargé en production, sans aucune différence."""
    monkeypatch.setenv("APP_ENV", "prod")
    lire_types_wubook()
    telecharger_types(comparer_types())
    faux_wubook.appels.clear()
    return faux_wubook


def _type_par_wubook(wubook_id: int) -> TypeChambre:
    with get_session() as session:
        return session.exec(select(TypeChambre).where(TypeChambre.wubook_id == wubook_id)).one()


def _virtuelle_par_wubook(wubook_id: int) -> ChambreVirtuelle:
    with get_session() as session:
        return session.exec(select(ChambreVirtuelle).where(ChambreVirtuelle.wubook_id == wubook_id)).one()


def test_premiere_lecture_et_telechargement_complet(faux_wubook: FauxWubook) -> None:
    assert comparer_types().ecarts == ()
    assert not verification_types_necessaire()

    lire_types_wubook()
    with get_session() as session:
        assert session.exec(select(TypeChambre)).all() == []
        assert session.exec(select(ChambreVirtuelle)).all() == []

    comparaison = comparer_types()
    assert [(ecart.nature, ecart.wubook_id, ecart.virtuelle) for ecart in comparaison.ecarts] == [
        (NatureEcartType.nouveau, DOUBLE_CLASSIQUE, False),
        (NatureEcartType.nouveau, SINGLE_CLASSIQUE, True),
        (NatureEcartType.nouveau, DOUBLE_BALCON, False),
        (NatureEcartType.nouveau, SINGLE_BALCON, True),
    ]
    assert all(not ecart.envoyable and ecart.telechargeable for ecart in comparaison.ecarts)

    telecharger_types(comparaison)
    assert len(comparer_types()) == 0
    with get_session() as session:
        types = {type_.wubook_id: type_ for type_ in session.exec(select(TypeChambre)).all()}
        virtuelles = {virtuelle.wubook_id: virtuelle for virtuelle in session.exec(select(ChambreVirtuelle)).all()}
    assert set(types) == {DOUBLE_CLASSIQUE, DOUBLE_BALCON}
    assert set(virtuelles) == {SINGLE_CLASSIQUE, SINGLE_BALCON}
    assert virtuelles[SINGLE_CLASSIQUE].type_chambre_id == types[DOUBLE_CLASSIQUE].id
    assert types[DOUBLE_CLASSIQUE].capacite == 2
    assert types[DOUBLE_CLASSIQUE].nature == NatureHebergement.chambre


def test_lecture_remplit_champs_vides_sans_ecraser_valeurs_locales(faux_wubook: FauxWubook) -> None:
    faux_wubook.chambres[DOUBLE_CLASSIQUE] |= {"occupancy": 3, "rtype": 2, "max_price": 220.0, "price": 85.0}
    with get_session() as session:
        session.add(
            TypeChambre(
                wubook_id=DOUBLE_CLASSIQUE,
                libelle="Double Maison",
                nom_raccourci=None,
                capacite=None,
                prix_defaut=95.0,
                prix_mini=0.0,
                prix_maxi=None,
                nature=None,
            )
        )
        session.commit()

    lire_types_wubook()
    local = _type_par_wubook(DOUBLE_CLASSIQUE)
    assert local.nom_raccourci == "DC"
    assert local.capacite == 3
    assert local.prix_maxi == 220.0
    assert local.nature == NatureHebergement.appartement
    assert local.libelle == "Double Maison"
    assert local.prix_defaut == 95.0

    ecarts_double = [ecart for ecart in comparer_types().ecarts if ecart.wubook_id == DOUBLE_CLASSIQUE]
    assert {ecart.champ for ecart in ecarts_double} == {"nom", "prix_defaut_centimes"}
    # Jamais identiques jusqu'ici : on ne peut pas dire quel côté a changé.
    assert {ecart.origine for ecart in ecarts_double} == {Origine.deux}


def test_origines_ici_wubook_deux_envoi_et_telechargement(catalogue_synchronise: FauxWubook) -> None:
    with get_session() as session:
        double = session.exec(select(TypeChambre).where(TypeChambre.wubook_id == DOUBLE_CLASSIQUE)).one()
        double.prix_defaut = 99.0  # origine: ici
        double.capacite = 4  # origine: deux (aussi modifié sur WuBook)
        session.commit()

    catalogue_synchronise.chambres[DOUBLE_CLASSIQUE]["occupancy"] = 3
    catalogue_synchronise.chambres[DOUBLE_BALCON]["price"] = 115.0  # origine: wubook
    lire_types_wubook()

    ecarts = {(ecart.wubook_id, ecart.champ): ecart for ecart in comparer_types().ecarts}
    assert ecarts[DOUBLE_CLASSIQUE, "prix_defaut_centimes"].origine == Origine.ici
    assert ecarts[DOUBLE_CLASSIQUE, "capacite"].origine == Origine.deux
    assert ecarts[DOUBLE_BALCON, "prix_defaut_centimes"].origine == Origine.wubook

    # Envoie l'écart « ici » et l'écart « deux ».
    comparaison = comparer_types()
    choix_envoi = comparaison.restreindre(
        {
            ecarts[DOUBLE_CLASSIQUE, "prix_defaut_centimes"].cle,
            ecarts[DOUBLE_CLASSIQUE, "capacite"].cle,
        }
    )
    resultat = envoyer_types(choix_envoi)
    assert (resultat.nb_crees, resultat.nb_modifies, resultat.nb_supprimes, resultat.non_retenus) == (0, 1, 0, ())
    assert catalogue_synchronise.chambres[DOUBLE_CLASSIQUE]["price"] == 99.0
    assert catalogue_synchronise.chambres[DOUBLE_CLASSIQUE]["occupancy"] == 4

    # Télécharge l'écart « wubook ».
    telecharger_types(comparer_types())
    assert _type_par_wubook(DOUBLE_BALCON).prix_defaut == 115.0
    assert len(comparer_types()) == 0

    # Télécharge aussi un écart « ici » et un écart « deux ».
    with get_session() as session:
        double = session.exec(select(TypeChambre).where(TypeChambre.wubook_id == DOUBLE_CLASSIQUE)).one()
        double.libelle = "Double Local"
        double.prix_mini = 60.0
        session.commit()
    catalogue_synchronise.chambres[DOUBLE_CLASSIQUE]["min_price"] = 50.0
    lire_types_wubook()
    ecarts_2 = {ecart.champ: ecart for ecart in comparer_types().ecarts}
    assert ecarts_2["nom"].origine == Origine.ici
    assert ecarts_2["prix_mini_centimes"].origine == Origine.deux
    telecharger_types(comparer_types())
    double = _type_par_wubook(DOUBLE_CLASSIQUE)
    assert (double.libelle, double.prix_mini) == ("Double Classique", 50.0)
    assert len(comparer_types()) == 0


def test_envoi_signale_ce_que_wubook_na_pas_garde(catalogue_synchronise: FauxWubook, monkeypatch) -> None:
    with get_session() as session:
        double = session.exec(select(TypeChambre).where(TypeChambre.wubook_id == DOUBLE_CLASSIQUE)).one()
        double.capacite = 4
        session.commit()
    monkeypatch.setattr(catalogue_synchronise, "_api_mod_room", lambda *arguments: DOUBLE_CLASSIQUE)
    assert envoyer_types(comparer_types()).non_retenus == ("Double Classique · Personnes",)


def test_envoi_partiel_conserve_donnees_wubook_et_regroupe_en_un_appel(catalogue_synchronise: FauxWubook) -> None:
    catalogue_synchronise.chambres[DOUBLE_CLASSIQUE] |= {
        "availability": 5,
        "boards": {"hb": {"dtype": 2, "value": 25}},
        "names": {"en": "Classic Double"},
        "descriptions": {"en": "Garden view"},
    }
    lire_types_wubook()
    with get_session() as session:
        double = session.exec(select(TypeChambre).where(TypeChambre.wubook_id == DOUBLE_CLASSIQUE)).one()
        double.libelle = "Double Rénovée"
        double.prix_defaut = 92.0
        double.capacite = 3
        session.commit()

    comparaison = comparer_types()
    par_champ = {ecart.champ: ecart for ecart in comparaison.ecarts}
    catalogue_synchronise.appels.clear()

    # Envoie seulement le nom et le prix : la capacité reste celle de WuBook, en un seul appel mod_room.
    resultat = envoyer_types(comparaison.restreindre({par_champ["nom"].cle, par_champ["prix_defaut_centimes"].cle}))
    assert (resultat.nb_modifies, resultat.non_retenus) == (1, ())
    assert catalogue_synchronise.methodes_appelees().count("mod_room") == 1
    chambre_wb = catalogue_synchronise.chambres[DOUBLE_CLASSIQUE]
    assert chambre_wb["name"] == "Double Rénovée"
    assert chambre_wb["price"] == 92.0
    assert chambre_wb["occupancy"] == 2
    assert chambre_wb["availability"] == 5
    assert chambre_wb["boards"] == {"hb": {"dtype": 2, "value": 25}}
    assert chambre_wb["names"] == {"en": "Classic Double"}
    assert chambre_wb["descriptions"] == {"en": "Garden view"}
    assert [ecart.champ for ecart in comparer_types().ecarts] == ["capacite"]


def test_creation_type_et_virtuelle_dans_le_meme_envoi(catalogue_synchronise: FauxWubook) -> None:
    with get_session() as session:
        suite = TypeChambre(
            libelle="Suite Terrasse",
            nom_raccourci="ST",
            capacite=4,
            prix_defaut=180.0,
            prix_mini=120.0,
        )
        session.add(suite)
        session.flush()
        virtuelle = ChambreVirtuelle(
            type_chambre_id=suite.id,
            nom="Suite 2 personnes",
            nom_raccourci="S2",
            capacite=2,
            enfants=0,
            prix_defaut=150.0,
            prix_mini=100.0,
        )
        session.add(virtuelle)
        session.commit()
        suite_id, virtuelle_id = suite.id, virtuelle.id

    resultat = envoyer_types(comparer_types())
    assert (resultat.nb_crees, resultat.nb_modifies, resultat.nb_supprimes, resultat.non_retenus) == (2, 0, 0, ())
    assert len(comparer_types()) == 0

    with get_session() as session:
        suite_db = session.get_one(TypeChambre, suite_id)
        virtuelle_db = session.get_one(ChambreVirtuelle, virtuelle_id)
    assert suite_db.wubook_id is not None
    assert virtuelle_db.wubook_id is not None
    wb_suite = catalogue_synchronise.chambres[suite_db.wubook_id]
    wb_virtuelle = catalogue_synchronise.chambres[virtuelle_db.wubook_id]
    assert (wb_suite["availability"], wb_suite["board"]) == (0, "nb")
    assert (wb_virtuelle["subroom"], wb_virtuelle["board"]) == (suite_db.wubook_id, "nb")


def test_suppression_virtuelle_puis_type_annulation_et_refus_si_utilise(catalogue_synchronise: FauxWubook) -> None:
    with get_session() as session:
        balcon = session.exec(select(TypeChambre).where(TypeChambre.wubook_id == DOUBLE_BALCON)).one()
        balcon.a_supprimer = True
        session.add(Chambre(nom="201", position=1, type_chambre_id=balcon.id))
        session.commit()

    # Refus si une chambre physique utilise le type, sans aucun appel d'écriture.
    catalogue_synchronise.appels.clear()
    with pytest.raises(SynchronisationImpossible, match="utilisé par une chambre"):
        envoyer_types(comparer_types())
    assert not (set(catalogue_synchronise.methodes_appelees()) & _METHODES_ECRITURE)

    # Annulation de la suppression par téléchargement.
    telecharger_types(comparer_types())
    assert _type_par_wubook(DOUBLE_BALCON).a_supprimer is False
    assert len(comparer_types()) == 0

    # Suppression conjointe virtuelle + type quand rien ne les utilise.
    with get_session() as session:
        double = session.exec(select(TypeChambre).where(TypeChambre.wubook_id == DOUBLE_CLASSIQUE)).one()
        single = session.exec(select(ChambreVirtuelle).where(ChambreVirtuelle.wubook_id == SINGLE_CLASSIQUE)).one()
        double.a_supprimer = True
        single.a_supprimer = True
        session.commit()

    catalogue_synchronise.appels.clear()
    resultat = envoyer_types(comparer_types())
    assert resultat.nb_supprimes == 2
    suppressions = [appel[1] for appel in catalogue_synchronise.appels if appel[0] == "del_room"]
    assert suppressions == [SINGLE_CLASSIQUE, DOUBLE_CLASSIQUE]
    assert DOUBLE_CLASSIQUE not in catalogue_synchronise.chambres
    assert SINGLE_CLASSIQUE not in catalogue_synchronise.chambres
    assert len(comparer_types()) == 0


def test_disparition_recreation_et_refus_suppression_si_sejour(catalogue_synchronise: FauxWubook) -> None:
    with get_session() as session:
        balcon = session.exec(select(TypeChambre).where(TypeChambre.wubook_id == DOUBLE_BALCON)).one()
        client = Client(nom="Client Test")
        session.add(client)
        session.flush()
        reservation = Reservation(client_id=client.id)
        session.add(reservation)
        session.flush()
        chambre = Chambre(nom="202", position=1, type_chambre_id=balcon.id)
        session.add(chambre)
        session.flush()
        session.add(
            Sejour(
                reservation_id=reservation.id,
                chambre_id=chambre.id,
                type_chambre_id=balcon.id,
                date_debut=date(2026, 12, 20),
                date_fin=date(2026, 12, 21),
            )
        )
        session.flush()
        # Détache la chambre pour que seul le séjour bloque la suppression.
        chambre.type_chambre_id = None
        session.commit()

    del catalogue_synchronise.chambres[SINGLE_BALCON]
    del catalogue_synchronise.chambres[DOUBLE_BALCON]
    lire_types_wubook()

    comparaison = comparer_types()
    assert {ecart.nature for ecart in comparaison.ecarts} == {NatureEcartType.disparition}
    with pytest.raises(SynchronisationImpossible, match="utilisé par un séjour"):
        telecharger_types(comparaison)

    # Recréation sur WuBook via envoyer_types.
    resultat = envoyer_types(comparaison)
    assert resultat.nb_crees == 2
    assert len(comparer_types()) == 0


def test_relier_type_puis_virtuelle_et_refus_sans_parent_relie(faux_wubook: FauxWubook) -> None:
    lire_types_wubook()
    with get_session() as session:
        local = TypeChambre(libelle="Double", nom_raccourci="DBL", prix_defaut=85.0, prix_mini=0.0)
        session.add(local)
        session.flush()
        virtuelle = ChambreVirtuelle(
            type_chambre_id=local.id,
            nom_raccourci="SGL",
            prix_defaut=77.0,
            prix_mini=0.0,
        )
        session.add(virtuelle)
        session.commit()
        local_id, virtuelle_id = local.id, virtuelle.id

    faux_wubook.appels.clear()
    with pytest.raises(SynchronisationImpossible, match="Reliez d'abord le type « Double »."):
        relier(True, virtuelle_id, SINGLE_CLASSIQUE)

    relier(False, local_id, DOUBLE_CLASSIQUE)
    relier(True, virtuelle_id, SINGLE_CLASSIQUE)
    assert faux_wubook.appels == []

    assert _type_par_wubook(DOUBLE_CLASSIQUE).capacite == 2
    assert _virtuelle_par_wubook(SINGLE_CLASSIQUE).nom == "Single Classique"


def test_verifications_avant_envoi_sans_ecriture(catalogue_synchronise: FauxWubook) -> None:
    # 1. Capacité absente.
    with get_session() as session:
        suite = TypeChambre(libelle="Suite", nom_raccourci="ST", capacite=None, prix_defaut=150.0)
        session.add(suite)
        session.commit()
        suite_id = suite.id
    catalogue_synchronise.appels.clear()
    with pytest.raises(SynchronisationImpossible, match="« Suite » : renseignez la capacité."):
        envoyer_types(comparer_types())
    assert not (set(catalogue_synchronise.methodes_appelees()) & _METHODES_ECRITURE)

    # 2. Nom raccourci en double entre un réel et une virtuelle.
    with get_session() as session:
        suite_db = session.get_one(TypeChambre, suite_id)
        suite_db.capacite = 2
        suite_db.nom_raccourci = "SC"  # déjà utilisé par Single Classique (virtuelle)
        session.commit()
    catalogue_synchronise.appels.clear()
    with pytest.raises(SynchronisationImpossible, match="Single Classique.*Suite|Suite.*Single Classique"):
        envoyer_types(comparer_types())
    assert not (set(catalogue_synchronise.methodes_appelees()) & _METHODES_ECRITURE)

    # 3. Prix minimum supérieur au maximum.
    with get_session() as session:
        suite_db = session.get_one(TypeChambre, suite_id)
        suite_db.nom_raccourci = "ST"
        suite_db.prix_mini = 200.0
        suite_db.prix_maxi = 100.0
        session.commit()
    catalogue_synchronise.appels.clear()
    with pytest.raises(SynchronisationImpossible, match="prix minimum dépasse le prix maximum"):
        envoyer_types(comparer_types())
    assert not (set(catalogue_synchronise.methodes_appelees()) & _METHODES_ECRITURE)


def test_differences_perimees_avant_envoi_rien_envoye(catalogue_synchronise: FauxWubook) -> None:
    with get_session() as session:
        double = session.exec(select(TypeChambre).where(TypeChambre.wubook_id == DOUBLE_CLASSIQUE)).one()
        double.prix_defaut = 95.0
        session.commit()

    choix_vu = comparer_types()
    catalogue_synchronise.chambres[DOUBLE_CLASSIQUE]["price"] = 90.0
    catalogue_synchronise.appels.clear()

    with pytest.raises(DifferencesPerimees):
        envoyer_types(choix_vu)
    assert not (set(catalogue_synchronise.methodes_appelees()) & _METHODES_ECRITURE)


def test_panne_entre_deux_creations_laisse_la_premiere_liee(catalogue_synchronise: FauxWubook) -> None:
    with get_session() as session:
        a = TypeChambre(libelle="Alpha", nom_raccourci="ALP", capacite=2, prix_defaut=110.0)
        b = TypeChambre(libelle="Beta", nom_raccourci="BET", capacite=2, prix_defaut=120.0)
        session.add_all([a, b])
        session.commit()
        a_id, b_id = a.id, b.id

    creations = 0

    def couper_au_deuxieme(methode: str) -> None:
        nonlocal creations
        if methode == "new_room":
            creations += 1
            if creations == 2:
                raise Refus(-20, "Internal Error")

    catalogue_synchronise.avant_appel = couper_au_deuxieme
    with pytest.raises(SynchronisationImpossible, match="Internal Error"):
        envoyer_types(comparer_types())

    with get_session() as session:
        a_db = session.get_one(TypeChambre, a_id)
        b_db = session.get_one(TypeChambre, b_id)
    assert a_db.wubook_id is not None
    assert b_db.wubook_id is None
    restants = comparer_types().ecarts
    assert [(ecart.nature, ecart.objet_id) for ecart in restants] == [(NatureEcartType.creation, b_id)]


def test_envoi_interdit_hors_production(faux_wubook: FauxWubook) -> None:
    lire_types_wubook()
    with get_session() as session:
        session.add(TypeChambre(libelle="Suite", nom_raccourci="ST", capacite=2, prix_defaut=150.0))
        session.commit()

    faux_wubook.appels.clear()
    with pytest.raises(SynchronisationImpossible, match="APP_ENV=prod"):
        envoyer_types(comparer_types())
    assert faux_wubook.appels == []


def test_lecture_des_tarifs_met_a_jour_verification_types(faux_wubook: FauxWubook) -> None:
    lire_types_wubook()
    with get_session() as session:
        session.execute(sa.update(Hotel).values(wubook_chambres_lues_le=datetime.now(UTC) - timedelta(minutes=45)))
        session.commit()
    assert verification_types_necessaire() is True

    lire_wubook()
    assert verification_types_necessaire() is False


def test_aucune_disponibilite_planifiee_avec_sync_auto_active(
    faux_wubook: FauxWubook, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("APP_ENV", "prod")
    monkeypatch.setenv("WUBOOK_SYNC_AUTO", "1")
    enregistrer_config_wubook_hotel(lcode=str(LCODE), token=JETON, sync_auto=True, sync_horizon_jours=10)
    assert etat_sync_disponibilites().auto_active is True

    lire_types_wubook()

    # Lien manuel.
    with get_session() as session:
        local = TypeChambre(libelle="Double Local", nom_raccourci="DL", capacite=2, prix_defaut=85.0)
        session.add(local)
        session.commit()
        local_id = local.id
    relier(False, local_id, DOUBLE_CLASSIQUE)
    assert etat_sync_disponibilites().nb_jours_en_attente == 0

    # Téléchargement.
    comparaison = comparer_types()
    telecharger_types(
        comparaison.restreindre({e.cle for e in comparaison.ecarts if e.nature == NatureEcartType.nouveau})
    )
    assert etat_sync_disponibilites().nb_jours_en_attente == 0

    # Envoi (modification + création).
    with get_session() as session:
        session.add(TypeChambre(libelle="Suite", nom_raccourci="ST", capacite=2, prix_defaut=150.0))
        session.commit()
    envoyer_types(comparer_types())
    assert etat_sync_disponibilites().nb_jours_en_attente == 0
    assert etat_sync_disponibilites().prochain_envoi_le is None


def test_type_traduit_modifie_prix_defaut_conserve_traductions_wubook(catalogue_synchronise: FauxWubook) -> None:
    catalogue_synchronise.chambres[DOUBLE_CLASSIQUE] |= {
        "names": {"en": "Double Trial EN", "fr": "Double Essai FR"},
        "descriptions": {"en": "Quiet room", "fr": "Chambre calme"},
    }
    brut = {c["id"]: c for c in catalogue_synchronise._api_fetch_rooms(1)}[DOUBLE_CLASSIQUE]
    assert brut["name_en"] == "Double Trial EN"
    assert brut["descr_fr"] == "Chambre calme"
    assert "names" not in brut and "descriptions" not in brut

    lire_types_wubook()
    with get_session() as session:
        double = session.exec(select(TypeChambre).where(TypeChambre.wubook_id == DOUBLE_CLASSIQUE)).one()
        double.prix_defaut = 112.0
        session.add(double)
        session.commit()

    resultat = envoyer_types(comparer_types())
    assert (resultat.nb_modifies, resultat.non_retenus) == (1, ())
    chambre_wb = catalogue_synchronise.chambres[DOUBLE_CLASSIQUE]
    assert chambre_wb["price"] == 112.0
    assert chambre_wb["names"] == {"en": "Double Trial EN", "fr": "Double Essai FR"}
    assert chambre_wb["descriptions"] == {"en": "Quiet room", "fr": "Chambre calme"}
