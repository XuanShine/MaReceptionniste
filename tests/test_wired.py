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
from ma_receptionniste.models import TypePlanTarifaire
from ma_receptionniste.wired import ClientWired, ErreurWired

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
    faux._api_fetch_rooms = lambda: reponse if reponse != [None] else ["texte"]
    with pytest.raises(ErreurWired, match="illisible"):
        client.fetch_rooms()


def test_nombre_de_prix_inattendu(faux, client) -> None:
    faux._api_fetch_plan_prices = lambda *_: {str(DOUBLE_CLASSIQUE): [85.0]}
    with pytest.raises(ErreurWired, match="illisible"):
        client.fetch_plan_prices(PARITE, JOUR, JOUR + timedelta(days=1))
