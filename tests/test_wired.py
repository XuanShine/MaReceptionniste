import socketserver
import threading
import xmlrpc.client
from contextlib import contextmanager
from dataclasses import replace
from datetime import date, timedelta
from types import SimpleNamespace
from xmlrpc.server import SimpleXMLRPCRequestHandler, SimpleXMLRPCServer

import pytest
from faux_wubook import (
    AGENCES,
    BOOKING,
    DOUBLE_BALCON,
    DOUBLE_CLASSIQUE,
    JETON,
    JETON_ADMINISTRATEUR,
    LCODE,
    NON_REMBOURSABLE,
    PARITE,
    SEMAINE,
    SINGLE_CLASSIQUE,
    STANDARD,
    FauxWubook,
    Refus,
    servir,
)

from ma_receptionniste import wired
from ma_receptionniste.models import NatureHebergement, Restrictions, TypePlanRestriction, TypePlanTarifaire
from ma_receptionniste.wired import (
    PLAN_STANDARD,
    ChambreWired,
    ClientWired,
    ClientWiredAdministrateur,
    CompteCree,
    CompteWired,
    ErreurWired,
    EtablissementACreer,
    EtablissementWired,
    PlanRestrictionWired,
    ProprietaireACreer,
    ReponseIncertaine,
)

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


def test_client_administrateur_comptes_vide_et_formes_acceptees(faux) -> None:
    with servir(faux) as url, ClientWiredAdministrateur(JETON_ADMINISTRATEUR, url=url) as client_admin:
        # Compte vide : le vrai WuBook renvoie -100, traité comme aucun compte.
        assert client_admin.comptes() == []
        assert faux.appels[-1] == ("corporate_fetch_accounts",)

        faux.comptes = {
            "ACC2": {
                "email": "zoe@hotel.fr",
                "prepaid_amount": 0,
                "properties": [123456, "654321"],
                "autres": ["ignore"],
            },
            "ACC1": {
                "email": "alice@hotel.fr",
                "prepaid_amount": 10,
                "hotels": [
                    {"lcode": 111111, "name": " Hôtel Nord "},
                    {"id": "222222"},
                ],
            },
            "ACC0": {
                "email": "ALICE@hotel.fr",
                "properties": [],
            },
        }
        assert client_admin.comptes() == [
            CompteWired(code="ACC0", email="ALICE@hotel.fr", etablissements=()),
            CompteWired(
                code="ACC1",
                email="alice@hotel.fr",
                etablissements=(
                    EtablissementWired(lcode=111111, nom="Hôtel Nord"),
                    EtablissementWired(lcode=222222, nom=""),
                ),
            ),
            CompteWired(
                code="ACC2",
                email="zoe@hotel.fr",
                etablissements=(
                    EtablissementWired(lcode=123456, nom=""),
                    EtablissementWired(lcode=654321, nom=""),
                ),
            ),
        ]

        for vide in ({}, []):
            faux._api_corporate_fetch_accounts = lambda *_, v=vide: v
            assert client_admin.comptes() == []


@pytest.mark.parametrize(
    "reponse",
    [
        "pas un dictionnaire",
        ["non vide"],
        {"ACC1": "pas un dictionnaire"},
        {"ACC1": {"email": "a@b.fr"}},
        {"ACC1": {"email": "a@b.fr", "properties": "pas une liste"}},
        {"ACC1": {"email": "a@b.fr", "a": [1], "b": [2]}},
        {"ACC1": {"email": 123, "properties": []}},
        {"ACC1": {"email": "a@b.fr", "properties": [True]}},
        {"ACC1": {"email": "a@b.fr", "properties": [0]}},
        {"ACC1": {"email": "a@b.fr", "properties": [-5]}},
        {"ACC1": {"email": "a@b.fr", "properties": [12.5]}},
        {"ACC1": {"email": "a@b.fr", "properties": ["abc"]}},
        {"ACC1": {"email": "a@b.fr", "properties": [{"name": "sans identifiant"}]}},
        {"ACC1": {"email": "a@b.fr", "properties": [{"lcode": "abc"}]}},
        {"ACC1": {"email": "a@b.fr", "properties": [{"lcode": 123, "name": 99}]}},
    ],
)
def test_client_administrateur_reponses_refusees(faux, reponse) -> None:
    faux._api_corporate_fetch_accounts = lambda *_: reponse
    with servir(faux) as url, ClientWiredAdministrateur(JETON_ADMINISTRATEUR, url=url) as client_admin:
        with pytest.raises(ErreurWired, match="illisible"):
            client_admin.comptes()


def test_client_administrateur_erreurs_et_jeton_masque(faux) -> None:
    jeton_faux = "jeton-secret-invalide-987"
    with servir(faux) as url:
        with ClientWiredAdministrateur(jeton_faux, url=url) as mauvais:
            assert jeton_faux not in repr(mauvais)
            with pytest.raises(
                ErreurWired, match="la clé du compte administrateur est refusée"
            ) as refus:
                mauvais.comptes()
            assert refus.value.code == -1
            assert jeton_faux not in str(refus.value)

        def refus_droits(_methode: str) -> None:
            raise Refus(-22, f"Denied for {JETON_ADMINISTRATEUR}")

        faux.avant_appel = refus_droits
        with ClientWiredAdministrateur(JETON_ADMINISTRATEUR, url=url) as client_admin:
            with pytest.raises(ErreurWired, match="n'a pas le droit de faire cette opération") as refus:
                client_admin.comptes()
            assert refus.value.code == -22
            assert JETON_ADMINISTRATEUR not in str(refus.value)

        def erreur_avec_jeton(_methode: str) -> None:
            raise Refus(-20, f"Too many calls for {JETON_ADMINISTRATEUR}")

        faux.avant_appel = erreur_avec_jeton
        with ClientWiredAdministrateur(JETON_ADMINISTRATEUR, url=url) as client_admin:
            with pytest.raises(ErreurWired, match="Too many calls") as refus:
                client_admin.comptes()
            assert JETON_ADMINISTRATEUR not in str(refus.value)


def _etablissement_test(*, fuseau: str | None = "Europe/Paris") -> EtablissementACreer:
    return EtablissementACreer(
        nom="Hôtel du Soleil",
        adresse="12 rue des Lilas",
        code_postal="06130",
        ville="Grasse",
        pays="FR",
        telephone="+33 4 93 00 00 00",
        site="https://hotel-soleil.fr",
        email_contact="contact@hotel-soleil.fr",
        email_reservation="resa@hotel-soleil.fr",
        fuseau=fuseau,
    )


def _proprietaire_test() -> ProprietaireACreer:
    return ProprietaireACreer(
        prenom="Claire",
        nom="Martin",
        telephone="+33 6 11 22 33 44",
        email="claire.martin@hotel-soleil.fr",
        langue="fr",
        devise="EUR",
    )


def test_client_administrateur_creer_compte_et_usage_jeton_admin(faux) -> None:
    with servir(faux) as url, ClientWiredAdministrateur(JETON_ADMINISTRATEUR, url=url) as client_admin:
        cree = client_admin.creer_compte(_etablissement_test(), _proprietaire_test())
        assert isinstance(cree, CompteCree)
        assert cree.lcode > 0
        assert cree.acode
        assert cree.mot_de_passe
        assert cree.mot_de_passe not in repr(cree)

        methode, lodg, woodoo_only, account = faux.appels[-1]
        assert methode == "corporate_new_account_and_property"
        assert woodoo_only == 0
        assert lodg == {
            "name": "Hôtel du Soleil",
            "address": "12 rue des Lilas",
            "url": "https://hotel-soleil.fr",
            "zip": "06130",
            "city": "Grasse",
            "phone": "+33 4 93 00 00 00",
            "contact_email": "contact@hotel-soleil.fr",
            "booking_email": "resa@hotel-soleil.fr",
            "country": "FR",
            "timezone": "Europe/Paris",
        }
        assert account == {
            "first_name": "Claire",
            "last_name": "Martin",
            "phone": "+33 6 11 22 33 44",
            "lang": "fr",
            "email": "claire.martin@hotel-soleil.fr",
            "currency": "EUR",
        }

        # Sans fuseau : la clé timezone est absente.
        cree_sans_fuseau = client_admin.creer_compte(_etablissement_test(fuseau=None), _proprietaire_test())
        assert "timezone" not in faux.appels[-1][1]
        assert cree_sans_fuseau.lcode != cree.lcode

        # Le jeton administrateur fonctionne sur les méthodes ordinaires pour un établissement créé.
        with ClientWired(JETON_ADMINISTRATEUR, cree.lcode, url=url) as client_hotel:
            chambres = client_hotel.fetch_rooms()
            assert len(chambres) == 4

        # Un lcode inconnu est refusé même avec le jeton administrateur.
        with ClientWired(JETON_ADMINISTRATEUR, 999_999, url=url) as client_inconnu:
            with pytest.raises(ErreurWired) as refus:
                client_inconnu.fetch_rooms()
            assert refus.value.code == -1


def test_client_administrateur_creer_compte_refus_et_reponses_incertaines(faux) -> None:
    with servir(faux) as url:
        # Refus WuBook (code non nul) -> ErreurWired normale, pas ReponseIncertaine.
        with ClientWiredAdministrateur("mauvais-jeton-secret", url=url) as mauvais:
            with pytest.raises(ErreurWired, match="la clé du compte administrateur est refusée") as refus:
                mauvais.creer_compte(_etablissement_test(), _proprietaire_test())
            assert not isinstance(refus.value, ReponseIncertaine)
            assert refus.value.code == -1
            assert "mauvais-jeton-secret" not in str(refus.value)
        assert faux.comptes == {}

        # Réponse sans mot de passe ou illisible -> ReponseIncertaine, mot de passe absent du message.
        mdp_secret = "MotDePasseConfidentiel99!"
        for mauvaise_reponse in (
            "pas un dict",
            {"lcode": 700001, "acode": "AC1"},
            {"lcode": 700001, "acode": "AC1", "password": "   "},
            {"lcode": 0, "acode": "AC1", "password": mdp_secret},
            {"lcode": 700001, "acode": "", "password": mdp_secret},
            {"lcode": "abc", "acode": "AC1", "password": mdp_secret},
        ):
            faux._api_corporate_new_account_and_property = lambda *_, r=mauvaise_reponse: r
            with ClientWiredAdministrateur(JETON_ADMINISTRATEUR, url=url) as client_admin:
                with pytest.raises(ReponseIncertaine, match="illisible") as err:
                    client_admin.creer_compte(_etablissement_test(), _proprietaire_test())
                assert mdp_secret not in str(err.value)
                assert JETON_ADMINISTRATEUR not in str(err.value)

    # Serveur injoignable -> ReponseIncertaine.
    with ClientWiredAdministrateur(JETON_ADMINISTRATEUR, url="http://127.0.0.1:9/xrws/") as hors_ligne:
        with pytest.raises(ReponseIncertaine, match="n'a pas répondu") as err:
            hors_ligne.creer_compte(_etablissement_test(), _proprietaire_test())
        assert JETON_ADMINISTRATEUR not in str(err.value)


def test_faux_wubook_valide_arguments_creation(faux) -> None:
    lodg_ok = {
        "name": "Hôtel",
        "address": "1 rue A",
        "url": "https://a.fr",
        "zip": "75001",
        "city": "Paris",
        "phone": "0102030405",
        "contact_email": "a@a.fr",
        "booking_email": "b@a.fr",
        "country": "FR",
    }
    account_ok = {
        "first_name": "Jean",
        "last_name": "Dupont",
        "phone": "0600000000",
        "lang": "fr",
        "email": "jean@a.fr",
        "currency": "EUR",
    }
    with pytest.raises(Refus) as err:
        faux._api_corporate_new_account_and_property(lodg_ok, 1, account_ok)
    assert err.value.code == -13

    with pytest.raises(Refus):
        faux._api_corporate_new_account_and_property({**lodg_ok, "inconnu": "x"}, 0, account_ok)

    sans_nom = dict(lodg_ok)
    del sans_nom["name"]
    with pytest.raises(Refus):
        faux._api_corporate_new_account_and_property(sans_nom, 0, account_ok)

    with pytest.raises(Refus):
        faux._api_corporate_new_account_and_property(lodg_ok, 0, {**account_ok, "extra": "x"})

    sans_devise = dict(account_ok)
    del sans_devise["currency"]
    with pytest.raises(Refus):
        faux._api_corporate_new_account_and_property(lodg_ok, 0, sans_devise)


class _ServeurHttp11(socketserver.ThreadingMixIn, SimpleXMLRPCServer):
    daemon_threads = True


@contextmanager
def _serveur_http11(gestionnaire):
    serveur = _ServeurHttp11(("127.0.0.1", 0), gestionnaire, logRequests=False)
    serveur.handle_error = lambda *_args: None
    fil = threading.Thread(target=serveur.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    fil.start()
    try:
        yield f"http://127.0.0.1:{serveur.server_address[1]}/xrws/"
    finally:
        serveur.shutdown()
        fil.join()
        serveur.server_close()


def _repondre_xmlrpc(requete: SimpleXMLRPCRequestHandler, resultat) -> None:
    corps = xmlrpc.client.dumps((resultat,), methodresponse=True).encode()
    requete.send_response(200)
    requete.send_header("Content-Type", "text/xml")
    requete.send_header("Content-Length", str(len(corps)))
    requete.end_headers()
    requete.wfile.write(corps)


def test_creer_compte_coupure_sans_reponse_ne_relance_jamais() -> None:
    creations: list[int] = []

    class GestionnaireCoupure(SimpleXMLRPCRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self) -> None:
            corps = self.rfile.read(int(self.headers["Content-Length"]))
            if b"corporate_new_account_and_property" in corps:
                creations.append(1)
                self.close_connection = True
                self.connection.close()
                return
            _repondre_xmlrpc(self, [-100, "Invalid Input"])

        def log_message(self, *_args) -> None:
            pass

    with (
        _serveur_http11(GestionnaireCoupure) as url,
        ClientWiredAdministrateur(JETON_ADMINISTRATEUR, url=url) as client_admin,
    ):
        assert client_admin.comptes() == []
        with pytest.raises(ReponseIncertaine, match="n'a pas répondu"):
            client_admin.creer_compte(_etablissement_test(), _proprietaire_test())
    assert len(creations) == 1


def test_creer_compte_apres_fermeture_connexion_lecture_aboutit_une_fois() -> None:
    creations: list[int] = []

    class GestionnaireFermetureApresLecture(SimpleXMLRPCRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self) -> None:
            corps = self.rfile.read(int(self.headers["Content-Length"]))
            if b"corporate_new_account_and_property" in corps:
                creations.append(1)
                _repondre_xmlrpc(self, [0, {"lcode": 701001, "acode": "AC701", "password": "secret"}])
                return
            _repondre_xmlrpc(self, [-100, "Invalid Input"])
            # Le serveur ferme la connexion après la lecture des comptes (sans en-tête Connection: close).
            self.close_connection = True

        def log_message(self, *_args) -> None:
            pass

    with (
        _serveur_http11(GestionnaireFermetureApresLecture) as url,
        ClientWiredAdministrateur(JETON_ADMINISTRATEUR, url=url) as client_admin,
    ):
        assert client_admin.comptes() == []
        cree = client_admin.creer_compte(_etablissement_test(), _proprietaire_test())
    assert cree == CompteCree(lcode=701001, acode="AC701", mot_de_passe="secret")
    assert len(creations) == 1


def test_fetch_rooms_format_reel_traductions_et_renvoi_mod_room(faux, client) -> None:
    reponse_reelle = [
        {
            "id": DOUBLE_CLASSIQUE,
            "name": "Double Classique",
            "shortname": "DC",
            "occupancy": 2,
            "men": 2,
            "children": 0,
            "subroom": 0,
            "anchorate": 0,
            "price": 85.0,
            "availability": 1,
            "board": "nb",
            "boards": "",
            "woodoo": 0,
            "dec_avail": 0,
            "min_price": 0,
            "max_price": 0,
            "rtype": 1,
            "rtype_name": "Room",
            "name_en": "Double Trial EN",
            "name_fr": "Double Essai FR",
            "descr_en": "Quiet room",
            "descr_fr": "Chambre calme",
        },
        {
            "id": DOUBLE_BALCON,
            "name": "Double Balcon",
            "shortname": "DB",
            "occupancy": 2,
            "men": 2,
            "children": 0,
            "subroom": 0,
            "anchorate": 0,
            "price": 100.0,
            "availability": 1,
            "board": "nb",
            "boards": "",
            "woodoo": 0,
            "dec_avail": 0,
            "min_price": 0,
            "max_price": 0,
            "rtype": 1,
            "rtype_name": "Room",
            "name_en": 42,
            "descr_fr": ["pas du texte"],
            "name_": "langue vide",
            "descr_": "langue vide",
            "names": {"en": "Ancien format"},
            "descriptions": {"fr": "Ancien format"},
        },
    ]
    original_fetch = faux._api_fetch_rooms
    faux._api_fetch_rooms = lambda *_args: reponse_reelle
    chambres = {chambre.id: chambre for chambre in client.fetch_rooms()}
    faux._api_fetch_rooms = original_fetch

    traduite = chambres[DOUBLE_CLASSIQUE]
    assert traduite.pensions == {}
    assert traduite.noms == {"en": "Double Trial EN", "fr": "Double Essai FR"}
    assert traduite.descriptions == {"en": "Quiet room", "fr": "Chambre calme"}
    assert traduite.champs_inconnus == ()

    invalide = chambres[DOUBLE_BALCON]
    assert invalide.noms == {}
    assert invalide.descriptions == {}
    assert invalide.champs_inconnus == ("descr_", "descr_fr", "descriptions", "name_", "name_en", "names")
    with pytest.raises(ErreurWired, match="effacer"):
        client.mod_room(invalide)

    # mod_room renvoie toutes les traductions lues, et faux_wubook les ressort en format réel.
    client.mod_room(replace(traduite, prix_defaut_centimes=9900))
    assert faux.appels[-1][8] == {"en": "Double Trial EN", "fr": "Double Essai FR"}
    assert faux.appels[-1][9] == {"en": "Quiet room", "fr": "Chambre calme"}

    brut_avec = {c["id"]: c for c in faux._api_fetch_rooms(1)}[DOUBLE_CLASSIQUE]
    assert brut_avec["boards"] == ""
    assert brut_avec["name_en"] == "Double Trial EN"
    assert brut_avec["name_fr"] == "Double Essai FR"
    assert brut_avec["descr_en"] == "Quiet room"
    assert brut_avec["descr_fr"] == "Chambre calme"
    assert "names" not in brut_avec and "descriptions" not in brut_avec

    brut_sans = {c["id"]: c for c in faux._api_fetch_rooms(0)}[DOUBLE_CLASSIQUE]
    assert not any(cle.startswith(("name_", "descr_")) or cle in ("names", "descriptions") for cle in brut_sans)


# Restrictions


def test_rplan_cycle_de_vie_et_regles(faux, client) -> None:
    plans = {plan.id: plan for plan in client.rplan_rplans()}
    assert PLAN_STANDARD not in plans
    assert plans[SEMAINE] == PlanRestrictionWired(
        id=SEMAINE,
        nom="Semaine",
        type_plan=TypePlanRestriction.fixe,
        regles=Restrictions(sejour_mini=7),
    )
    assert plans[BOOKING] == PlanRestrictionWired(
        id=BOOKING,
        nom="Booking",
        type_plan=TypePlanRestriction.journalier,
        regles=None,
    )

    fixe_id = client.rplan_add_rplan("Séjour long", fixe=True)
    assert faux.appels[-1] == ("rplan_add_rplan", "Séjour long", 1)
    journalier_id = client.rplan_add_rplan("Haute saison", fixe=False)
    assert faux.appels[-1] == ("rplan_add_rplan", "Haute saison", 0)

    client.rplan_rename_rplan(fixe_id, "Séjour 3 nuits")
    assert faux.appels[-1] == ("rplan_rename_rplan", fixe_id, "Séjour 3 nuits")

    client.rplan_update_rplan_rules(
        fixe_id,
        Restrictions(sejour_mini=3, sejour_maxi=14, sejour_maxi_arrivee=5, ferme_arrivee=True),
    )
    assert faux.appels[-1] == (
        "rplan_update_rplan_rules",
        fixe_id,
        {
            "min_stay": 3,
            "min_stay_arrival": 0,
            "max_stay": 14,
            "max_stay_arrival": 5,
            "closed": 0,
            "closed_arrival": 1,
            "closed_departure": 0,
        },
    )
    relus = {plan.id: plan for plan in client.rplan_rplans()}
    assert relus[fixe_id].nom == "Séjour 3 nuits"
    # Le serveur oublie max_stay_arrival dans un plan fixe.
    assert relus[fixe_id].regles == Restrictions(sejour_mini=3, sejour_maxi=14, ferme_arrivee=True)

    # Un plan sans nom reçoit « Plan <id> ».
    faux.plans_restrictions[journalier_id]["name"] = "   "
    assert {p.id: p.nom for p in client.rplan_rplans()}[journalier_id] == f"Plan {journalier_id}"

    client.rplan_del_rplan(fixe_id)
    assert faux.appels[-1] == ("rplan_del_rplan", fixe_id)
    assert fixe_id not in faux.plans_restrictions


def test_restrictions_aller_retour_standard_et_journalier_et_complement(faux, client) -> None:
    r1 = Restrictions(sejour_mini=2, sejour_mini_arrivee=3, sejour_maxi=7, sejour_maxi_arrivee=5, ferme_depart=True)
    r2 = Restrictions(ferme=True, ferme_arrivee=True)
    # Chambres de longueurs différentes + None -> complétées avec {}.
    client.rplan_update_rplan_values(STANDARD, JOUR, {DOUBLE_CLASSIQUE: [r1], DOUBLE_BALCON: [None, r2]})
    assert faux.appels[-1] == (
        "rplan_update_rplan_values",
        STANDARD,
        "22/12/2026",
        {
            str(DOUBLE_CLASSIQUE): [
                {
                    "min_stay": 2,
                    "min_stay_arrival": 3,
                    "max_stay": 7,
                    "max_stay_arrival": 5,
                    "closed": 0,
                    "closed_arrival": 0,
                    "closed_departure": 1,
                },
                {},
            ],
            str(DOUBLE_BALCON): [
                {},
                {
                    "min_stay": 0,
                    "min_stay_arrival": 0,
                    "max_stay": 0,
                    "max_stay_arrival": 0,
                    "closed": 1,
                    "closed_arrival": 1,
                    "closed_departure": 0,
                },
            ],
        },
    )

    # Lecture du plan standard (closed_departure en texte "0"/"1" et clés supplémentaires ignorées).
    lus_standard = client.fetch_rooms_values(JOUR, JOUR + timedelta(days=1), [DOUBLE_CLASSIQUE, DOUBLE_BALCON])
    assert faux.appels[-1] == ("fetch_rooms_values", "22/12/2026", "23/12/2026", [DOUBLE_CLASSIQUE, DOUBLE_BALCON])
    assert lus_standard == {
        DOUBLE_CLASSIQUE: [r1, Restrictions()],
        DOUBLE_BALCON: [Restrictions(), r2],
    }

    # Lecture et écriture d'un plan journalier (un seul plan par appel).
    client.rplan_update_rplan_values(BOOKING, JOUR, {DOUBLE_CLASSIQUE: [r2]})
    lus_booking = client.rplan_get_rplan_values(BOOKING, JOUR, JOUR + timedelta(days=1))
    assert faux.appels[-1] == ("rplan_get_rplan_values", "22/12/2026", "23/12/2026", [BOOKING])
    assert lus_booking[DOUBLE_CLASSIQUE] == [r2, Restrictions()]
    assert lus_booking[DOUBLE_BALCON] == [Restrictions(), Restrictions()]


def test_restrictions_textes_0_1_et_reponses_mal_formees(faux, client) -> None:
    faux._api_fetch_rooms_values = lambda *_: {
        str(DOUBLE_CLASSIQUE): [{"min_stay": "2", "closed": "1", "closed_arrival": "0", "closed_departure": "1"}]
    }
    assert client.fetch_rooms_values(JOUR, JOUR, [DOUBLE_CLASSIQUE]) == {
        DOUBLE_CLASSIQUE: [Restrictions(sejour_mini=2, ferme=True, ferme_depart=True)]
    }

    for mauvaise in ("pas un dict", {str(DOUBLE_CLASSIQUE): "pas une liste"}, {str(DOUBLE_CLASSIQUE): []}):
        faux._api_fetch_rooms_values = lambda *_, r=mauvaise: r
        with pytest.raises(ErreurWired, match="illisible"):
            client.fetch_rooms_values(JOUR, JOUR, [DOUBLE_CLASSIQUE])

    for mauvaise in (
        "pas une liste",
        ["pas un dict"],
        [{"name": "Sans id"}],
        [{"id": 1, "name": "Fixe", "rules": "pas un dict"}],
        [{"id": 1, "name": "Fixe", "rules": {"min_stay": "deux"}}],
    ):
        faux._api_rplan_rplans = lambda *_, r=mauvaise: r
        with pytest.raises(ErreurWired, match="illisible"):
            client.rplan_rplans()

    for mauvaise in (
        "pas un dict",
        {},
        {str(BOOKING): "pas un dict"},
        {str(BOOKING): {str(DOUBLE_CLASSIQUE): []}},
        {str(BOOKING): {str(DOUBLE_CLASSIQUE): ["pas un dict"]}},
        {str(BOOKING): {str(DOUBLE_CLASSIQUE): [{"closed": "oui"}]}},
    ):
        faux._api_rplan_get_rplan_values = lambda *_, r=mauvaise: r
        with pytest.raises(ErreurWired, match="illisible"):
            client.rplan_get_rplan_values(BOOKING, JOUR, JOUR)
