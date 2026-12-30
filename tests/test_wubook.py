import pytest
from faux_wubook import AGENCES, NON_REMBOURSABLE, PARITE, FauxWubook, Refus

from ma_receptionniste.wubook import (
    ImportWubookImpossible,
    enregistrer_config_wubook_hotel,
    lister_plans_tarifaires_wubook,
    lister_supplements_wubook,
)


def test_lister_plans_tarifaires_trie_avec_parite_en_tete(faux_wubook: FauxWubook) -> None:
    faux_wubook.plans = {
        200: {"id": 200, "name": "Non Remboursable", "daily": 0},
        100: {"id": 100, "name": "Barème Été", "daily": 1},
    }
    assert lister_plans_tarifaires_wubook() == [
        (0, "Parité Channel Manager (défaut)"),
        (100, "Barème Été"),
        (200, "Non Remboursable"),
    ]

    faux_wubook.plans = {
        PARITE: {"id": PARITE, "name": "Standard", "daily": 1},
        AGENCES: {"id": AGENCES, "name": "agences", "daily": 1},
        NON_REMBOURSABLE: {"id": NON_REMBOURSABLE, "name": "Non remboursable", "daily": 0},
    }
    assert lister_plans_tarifaires_wubook() == [
        (0, "Standard (parité)"),
        (AGENCES, "agences"),
        (NON_REMBOURSABLE, "Non remboursable"),
    ]


def test_lister_plans_tarifaires_refus_wubook_et_identifiants_manquants(faux_wubook: FauxWubook) -> None:
    def refuser(methode: str) -> None:
        raise Refus(-1, "Authentication Failed")

    faux_wubook.avant_appel = refuser
    with pytest.raises(ImportWubookImpossible, match="plans tarifaires"):
        lister_plans_tarifaires_wubook()

    enregistrer_config_wubook_hotel(lcode="123456", effacer_token=True)
    faux_wubook.appels.clear()
    with pytest.raises(ImportWubookImpossible, match="Renseignez le code établissement"):
        lister_plans_tarifaires_wubook()
    assert faux_wubook.appels == []


def test_lister_supplements_filtre_et_trie(faux_wubook: FauxWubook) -> None:
    faux_wubook.supplements = [
        {"oid": 42, "name": "Petit-déjeuner", "extra": 1, "active": 0},
        {"oid": 12, "name": "Remise fidélité", "extra": 0, "active": 1},
        {"oid": 24, "name": "parking", "extra": 1, "active": 1},
        {"oid": 5, "name": "Parking", "extra": 1, "active": 1},
    ]
    assert lister_supplements_wubook() == [
        (5, "Parking"),
        (24, "parking"),
        (42, "Petit-déjeuner"),
    ]


def test_lister_supplements_erreurs_et_identifiants_manquants(faux_wubook: FauxWubook) -> None:
    faux_wubook.supplements = [{"oid": 1, "name": "Invalide", "extra": 2}]
    with pytest.raises(ImportWubookImpossible, match="liste des suppléments"):
        lister_supplements_wubook()

    faux_wubook.supplements = []

    def refuser(methode: str) -> None:
        raise Refus(-10, "Invalid lcode")

    faux_wubook.avant_appel = refuser
    with pytest.raises(ImportWubookImpossible, match="suppléments Channel Manager"):
        lister_supplements_wubook()

    enregistrer_config_wubook_hotel(lcode=None, token="token-test")
    faux_wubook.appels.clear()
    with pytest.raises(ImportWubookImpossible, match="Renseignez le code établissement"):
        lister_supplements_wubook()
    assert faux_wubook.appels == []
