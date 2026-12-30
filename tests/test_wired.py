from dataclasses import replace
from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from faux_wubook import (
    AGENCES,
    DOUBLE_BALCON,
    DOUBLE_CLASSIQUE,
    JETON,
    LCODE,
    NON_REMBOURSABLE,
    PARITE,
    SINGLE_CLASSIQUE,
    FauxWubook,
    Refus,
    servir,
)

from ma_receptionniste import wired
from ma_receptionniste.models import NatureHebergement, TypePlanTarifaire
from ma_receptionniste.wired import ChambreWired, ClientWired, ErreurWired

JOUR = date(2026, 12, 22)


@pytest.fixture
def faux():
    return FauxWubook(JOUR)


@pytest.fixture
def client(faux):
    with servir(faux) as url, ClientWired(JETON, str(LCODE), url=url) as client:
        yield client


def test_chambres_et_plans_sont_lus_dans_le_format_documente(faux, client) -> None:
    faux.ancrer(SINGLE_CLASSIQUE, DOUBLE_CLASSIQUE, -8)
    faux.chambres[DOUBLE_BALCON] |= {"min_price": 60, "max_price": 250.5}
    faux.plans[13] = {"id": 13, "name": "Ancien", "daily": 0}

    chambres = {chambre.id: chambre for chambre in client.fetch_rooms()}
    assert (chambres[DOUBLE_CLASSIQUE].parent_id, chambres[DOUBLE_CLASSIQUE].ancrage_id) == (None, None)
    virtuelle = chambres[SINGLE_CLASSIQUE]
    assert (virtuelle.nom, virtuelle.parent_id) == ("Single Classique", DOUBLE_CLASSIQUE)
    assert virtuelle.ancrage_id == DOUBLE_CLASSIQUE
    assert (chambres[DOUBLE_BALCON].prix_mini_centimes, chambres[DOUBLE_BALCON].prix_maxi_centimes) == (6000, 25050)

    plans = {plan.id: plan for plan in client.get_pricing_plans()}
    assert plans[PARITE].type_plan == plans[AGENCES].type_plan == TypePlanTarifaire.journalier
    assert plans[13].type_plan == TypePlanTarifaire.intensif
    virtuel = plans[NON_REMBOURSABLE]
    # Le parent 0 est la parité, pas une absence de parent.
    assert (virtuel.type_plan, virtuel.parent_id) == (TypePlanTarifaire.virtuel, PARITE)
    assert (virtuel.variation, virtuel.variation_pourcent) == (-1000, True)


def test_prix_aller_retour_en_centimes(faux, client) -> None:
    client.update_plan_prices(PARITE, JOUR, {DOUBLE_CLASSIQUE: [9550, 9000], DOUBLE_BALCON: [12000]})
    assert faux.appels[-1] == (
        "update_plan_prices",
        PARITE,
        "22/12/2026",
        {str(DOUBLE_CLASSIQUE): [95.5, 90.0], str(DOUBLE_BALCON): [120.0]},
    )
    prix = client.fetch_plan_prices(PARITE, JOUR, JOUR + timedelta(days=2))
    assert prix[DOUBLE_CLASSIQUE] == [9550, 9000, 8500]
    assert prix[DOUBLE_BALCON] == [12000, 10000, 10000]
    assert client.fetch_plan_prices(PARITE, JOUR, JOUR, [DOUBLE_BALCON]) == {DOUBLE_BALCON: [12000]}


def test_une_pause_evite_de_depasser_la_limite_par_seconde(faux, client, monkeypatch) -> None:
    pauses = []
    attendre = SimpleNamespace(sleep=lambda secondes: pauses.append((secondes, len(faux.appels))))
    monkeypatch.setattr(wired, "time", attendre)
    annee = [9000] * 730
    # La limite porte sur chaque chambre : en changer ne demande pas de pause.
    client.update_plan_prices(PARITE, JOUR, {DOUBLE_CLASSIQUE: annee, DOUBLE_BALCON: annee})
    client.update_plan_prices(AGENCES, JOUR, {DOUBLE_CLASSIQUE: annee})
    client.update_plan_prices(AGENCES, JOUR, {DOUBLE_BALCON: annee, SINGLE_CLASSIQUE: annee})
    assert pauses == []
    client.update_plan_prices(PARITE, JOUR, {DOUBLE_CLASSIQUE: [9000]})
    assert pauses == [(1, 3)]


@pytest.mark.parametrize(
    ("variation", "pourcent", "dtype", "valeur"),
    [(-800, False, -2, 8.0), (1250, False, 2, 12.5), (-1000, True, -1, 10.0), (500, True, 1, 5.0)],
)
def test_variations_des_plans_virtuels(faux, client, variation, pourcent, dtype, valeur) -> None:
    identifiant = client.add_vplan("Dérivé", AGENCES, variation, pourcent)
    assert faux.appels[-1] == ("add_vplan", "Dérivé", AGENCES, dtype, valeur)
    client.mod_vplans(NON_REMBOURSABLE, variation, pourcent)
    plans = {plan.id: plan for plan in client.get_pricing_plans()}
    for plan_id in (identifiant, NON_REMBOURSABLE):
        assert (plans[plan_id].variation, plans[plan_id].variation_pourcent) == (variation, pourcent)


def test_cycle_de_vie_d_un_plan_journalier(faux, client) -> None:
    identifiant = client.add_pricing_plan("Été")
    client.update_plan_name(identifiant, "Été 2027")
    assert faux.plans[identifiant] == {"id": identifiant, "name": "Été 2027", "daily": 1}
    client.del_plan(identifiant)
    assert identifiant not in faux.plans


def test_un_refus_est_explique_sans_reveler_le_token(faux, client) -> None:
    with pytest.raises(ErreurWired, match="utilisé par un canal de vente") as refus:
        client.del_plan(PARITE)
    assert refus.value.code == -15

    def panne(methode: str) -> None:
        raise Refus(-20, f"Too many calls for {JETON}")

    faux.avant_appel = panne
    with pytest.raises(ErreurWired, match="Too many calls") as refus:
        client.fetch_rooms()
    assert JETON not in str(refus.value)


def test_identifiants_refuses(faux) -> None:
    with servir(faux) as url, ClientWired("mauvais", LCODE, url=url) as client:
        with pytest.raises(ErreurWired, match="token ou le code établissement"):
            client.fetch_rooms()


def test_serveur_injoignable() -> None:
    with ClientWired(JETON, LCODE, url="http://127.0.0.1:9/xrws/", delai=1) as client:
        with pytest.raises(ErreurWired, match="n'a pas répondu"):
            client.fetch_rooms()


@pytest.mark.parametrize(
    "reponse", ["pas une liste", [{"name": "Sans identifiant"}], [{"id": 1, "min_price": "gratuit"}], [None]]
)
def test_reponse_illisible(faux, client, reponse) -> None:
    faux._api_fetch_rooms = lambda *_: reponse if reponse != [None] else ["texte"]
    with pytest.raises(ErreurWired, match="illisible"):
        client.fetch_rooms()


def test_nombre_de_prix_inattendu(faux, client) -> None:
    faux._api_fetch_plan_prices = lambda *_: {str(DOUBLE_CLASSIQUE): [85.0]}
    with pytest.raises(ErreurWired, match="illisible"):
        client.fetch_plan_prices(PARITE, JOUR, JOUR + timedelta(days=1))


def test_lecture_complete_chambres_reelle_et_virtuelle(faux, client) -> None:
    faux.chambres[DOUBLE_BALCON] |= {
        "occupancy": 4,
        "men": 4,
        "availability": 3,
        "woodoo": 1,
        "min_price": 60.0,
        "max_price": 250.5,
        "rtype": 2,
        "boards": {"hb": {"dtype": 2, "value": 25}},
        "names": {"en": "Balcony Double", "fr": "Double Balcon"},
        "descriptions": {"fr": "Vue jardin"},
    }
    faux.chambres[SINGLE_CLASSIQUE] |= {
        "occupancy": 3,
        "men": 2,
        "children": 1,
        "dec_avail": 2,
        "woodoo": 1,
        "boards": {"bb": {"dtype": 1, "value": 10}},
        "names": {"en": "Family Single"},
        "descriptions": {"en": "With child"},
    }

    chambres = {chambre.id: chambre for chambre in client.fetch_rooms()}
    assert faux.appels[-1] == ("fetch_rooms", 1)

    reelle = chambres[DOUBLE_BALCON]
    assert reelle == ChambreWired(
        id=DOUBLE_BALCON,
        nom="Double Balcon",
        parent_id=None,
        ancrage_id=None,
        prix_mini_centimes=6000,
        prix_maxi_centimes=25050,
        nom_raccourci="DB",
        capacite=4,
        enfants=0,
        prix_defaut_centimes=10000,
        disponibilite=3,
        baisse_disponibilite=0,
        channel_manager_uniquement=True,
        nature=NatureHebergement.appartement,
        pensions={"hb": {"dtype": 2, "value": 25}},
        noms={"en": "Balcony Double", "fr": "Double Balcon"},
        descriptions={"fr": "Vue jardin"},
        champs_inconnus=(),
    )

    virtuelle = chambres[SINGLE_CLASSIQUE]
    assert virtuelle == ChambreWired(
        id=SINGLE_CLASSIQUE,
        nom="Single Classique",
        parent_id=DOUBLE_CLASSIQUE,
        ancrage_id=None,
        prix_mini_centimes=0,
        prix_maxi_centimes=0,
        nom_raccourci="SC",
        capacite=3,
        enfants=1,
        prix_defaut_centimes=7700,
        disponibilite=1,
        baisse_disponibilite=2,
        channel_manager_uniquement=True,
        nature=NatureHebergement.chambre,
        pensions={"bb": {"dtype": 1, "value": 10}},
        noms={"en": "Family Single"},
        descriptions={"en": "With child"},
        champs_inconnus=(),
    )


def test_champs_inconnus_lus_sans_echec_et_bloquant_la_modification(faux, client) -> None:
    faux.chambres[DOUBLE_CLASSIQUE] |= {"cle_future": 42, "names": "texte brut", "rtype": 12}
    faux.chambres[SINGLE_CLASSIQUE] |= {"autre_cle": "v"}

    chambres = {chambre.id: chambre for chambre in client.fetch_rooms()}
    reelle = chambres[DOUBLE_CLASSIQUE]
    assert reelle.champs_inconnus == ("cle_future", "names", "rtype")
    assert reelle.noms == {}
    assert reelle.nature is None

    appels_avant = len(faux.appels)
    with pytest.raises(ErreurWired, match=r"« Double Classique ».*cle_future, names, rtype.*effacer"):
        client.mod_room(reelle)
    with pytest.raises(ErreurWired, match=r"« Single Classique ».*autre_cle.*effacer"):
        client.mod_virtual_room(chambres[SINGLE_CLASSIQUE])
    assert len(faux.appels) == appels_avant


def test_ecritures_chambres_ordre_arguments_et_conservation_des_donnees(faux, client) -> None:
    reelle_id = client.new_room(
        ChambreWired(
            id=0,
            nom="Suite Jardin",
            nom_raccourci="SJ",
            capacite=4,
            prix_defaut_centimes=18050,
            disponibilite=2,
            prix_mini_centimes=12000,
            prix_maxi_centimes=35000,
            channel_manager_uniquement=True,
            nature=NatureHebergement.villa,
            pensions={"hb": {"dtype": 2, "value": 30}},
            noms={"en": "Garden Suite"},
            descriptions={"en": "Private terrace"},
        )
    )
    assert faux.appels[-1] == (
        "new_room",
        1,
        "Suite Jardin",
        4,
        180.5,
        2,
        "SJ",
        "nb",
        {"en": "Garden Suite"},
        {"en": "Private terrace"},
        {"hb": {"dtype": 2, "value": 30}},
        7,
        120.0,
        350.0,
    )

    virtuelle_id = client.new_virtual_room(
        ChambreWired(
            id=0,
            nom="Suite Famille",
            parent_id=reelle_id,
            nom_raccourci="SF",
            capacite=3,
            enfants=1,
            prix_defaut_centimes=16000,
            baisse_disponibilite=1,
            prix_mini_centimes=10000,
            prix_maxi_centimes=30000,
            channel_manager_uniquement=False,
            pensions={"bb": {"dtype": 2, "value": 15}},
            noms={"en": "Family Suite"},
            descriptions={"en": "Two adults and one child"},
        )
    )
    assert faux.appels[-1] == (
        "new_virtual_room",
        reelle_id,
        0,
        "Suite Famille",
        3,
        1,
        160.0,
        "SF",
        "nb",
        {"en": "Family Suite"},
        {"en": "Two adults and one child"},
        {"bb": {"dtype": 2, "value": 15}},
        1,
        100.0,
        300.0,
    )

    chambres = {chambre.id: chambre for chambre in client.fetch_rooms()}
    assert chambres[reelle_id].nature == NatureHebergement.villa
    assert chambres[virtuelle_id].parent_id == reelle_id
    assert chambres[virtuelle_id].enfants == 1

    client.mod_room(replace(chambres[reelle_id], nom="Suite Parc", prix_defaut_centimes=19500))
    assert faux.appels[-1] == (
        "mod_room",
        reelle_id,
        "Suite Parc",
        4,
        195.0,
        2,
        "SJ",
        "nb",
        {"en": "Garden Suite"},
        {"en": "Private terrace"},
        {"hb": {"dtype": 2, "value": 30}},
        120.0,
        350.0,
        7,
        1,
    )

    client.mod_virtual_room(replace(chambres[virtuelle_id], nom="Suite Famille+", baisse_disponibilite=2))
    assert faux.appels[-1] == (
        "mod_virtual_room",
        virtuelle_id,
        "Suite Famille+",
        3,
        1,
        160.0,
        "SF",
        "nb",
        {"en": "Family Suite"},
        {"en": "Two adults and one child"},
        {"bb": {"dtype": 2, "value": 15}},
        2,
        100.0,
        300.0,
        0,
    )

    relues = {chambre.id: chambre for chambre in client.fetch_rooms()}
    assert relues[reelle_id].noms == {"en": "Garden Suite"}
    assert relues[reelle_id].descriptions == {"en": "Private terrace"}
    assert relues[reelle_id].pensions == {"hb": {"dtype": 2, "value": 30}}
    assert relues[virtuelle_id].noms == {"en": "Family Suite"}
    assert relues[virtuelle_id].descriptions == {"en": "Two adults and one child"}
    assert relues[virtuelle_id].pensions == {"bb": {"dtype": 2, "value": 15}}

    client.del_room(virtuelle_id)
    client.del_room(reelle_id)
    assert reelle_id not in faux.chambres
    assert virtuelle_id not in faux.chambres


def test_explications_refus_chambres(faux, client) -> None:
    with pytest.raises(ErreurWired, match="déjà utilisé par une autre chambre") as doublon:
        client.new_room(ChambreWired(id=0, nom="Doublon", nom_raccourci="DC", capacite=2, prix_defaut_centimes=9000))
    assert doublon.value.code == -11

    with pytest.raises(ErreurWired, match="offre spéciale, un canal de vente, un prix ancré ou un forfait") as utilisee:
        client.del_room(DOUBLE_CLASSIQUE)
    assert utilisee.value.code == -12


def test_fetch_opportunities_filtre_supplements_et_rejette_format_illisible(faux, client) -> None:
    faux.supplements = [
        {"oid": 42, "name": " Petit-déjeuner ", "extra": 1, "active": 0},
        {"oid": 12, "name": "Remise", "extra": 0, "active": 1},
        {"oid": 24, "name": "Parking", "extra": 1, "active": 1},
    ]
    assert client.fetch_opportunities() == [(42, "Petit-déjeuner"), (24, "Parking")]

    for reponse in (
        "pas une liste",
        [{"oid": 1, "name": "Ok", "extra": 2}],
        [{"oid": 0, "name": "Ok", "extra": 1}],
        [{"oid": 1, "name": "   ", "extra": 1}],
    ):
        faux._api_fetch_opportunities = lambda *_, r=reponse: r
        with pytest.raises(ErreurWired, match="illisible"):
            client.fetch_opportunities()
