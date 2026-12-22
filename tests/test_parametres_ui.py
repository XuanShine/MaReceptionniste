import asyncio
from datetime import date, timedelta

import pytest
from nicegui import ui
from nicegui.testing import User
from sqlmodel import Session

from ma_receptionniste.auth import logout_user, register_user
from ma_receptionniste.consultations import charger_planning, ecran_parametres, fiche_sejour
from ma_receptionniste.models import Chambre, ChambreVirtuelle, Client, Reservation, Sejour, TypeChambre
from ma_receptionniste.modes_paiement import lister_modes_paiement
from ma_receptionniste.saisie import (
    ajouter_consommation_produit,
    ajouter_sejour,
    creer_chambre,
    creer_client,
    creer_produit,
    creer_reservation,
    enregistrer_fiche,
    reordonner_chambres,
)
from ma_receptionniste.wubook import ImportWubookImpossible
from tests.conftest import url_reservation

CHEMIN_GESTION_CHAMBRES = "/parametres/chambres"
CHEMIN_INFORMATIONS_HOTEL = "/parametres/informations-hotel"
CHEMIN_MODES_PAIEMENT = "/parametres/modes-paiement"
CHEMIN_REGLAGES_PLANNING = "/parametres/planning"
CHEMIN_RESERVATIONS_INTERNET = "/reservations-internet"
CHEMIN_TAXE_SEJOUR = "/parametres/taxe-sejour"


async def test_les_parametres_affichent_le_wubook_id(user: User, base) -> None:
    with Session(base) as session:
        register_user(session, "parametres@hotel-panorama.fr", "Réception", "panorama-parametres")
        double = TypeChambre(libelle="Double", wubook_id=12345)
        session.add(double)
        session.add(TypeChambre(libelle="Suite"))
        session.commit()
        session.refresh(double)
        type_id = double.id
        session.add(
            ChambreVirtuelle(type_chambre_id=type_id, nom_raccourci="V1", prix_defaut=80, prix_mini=50, wubook_id=67890)
        )
        session.add(ChambreVirtuelle(type_chambre_id=type_id, nom_raccourci="V2", prix_defaut=90, prix_mini=60))
        session.commit()

    types = {ligne["libelle"]: ligne for ligne in ecran_parametres()["types"]}
    assert types["Double"]["wubook_id"] == 12345
    assert types["Suite"]["wubook_id"] is None
    assert [virtuelle["wubook_id"] for virtuelle in types["Double"]["virtuelles"]] == [67890, None]

    await user.open("/login")
    user.find("Email").type("parametres@hotel-panorama.fr")
    user.find("Mot de passe").type("panorama-parametres")
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)

    await user.open("/parametres")
    await user.should_see("wubook_id")
    await user.should_see("12345")
    await user.should_see("—")
    with user.scope(marker=f"virtuelles-{type_id}"):
        await user.should_see("wubook_id")
        await user.should_see("67890")
        await user.should_see("—")


async def _ouvrir_parametres(user: User, base, chemin: str = CHEMIN_GESTION_CHAMBRES) -> None:
    with Session(base) as session:
        register_user(session, "import@hotel-panorama.fr", "Réception", "panorama-import")
    await user.open("/login")
    user.find("Email").type("import@hotel-panorama.fr")
    user.find("Mot de passe").type("panorama-import")
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)
    await user.open(chemin)


async def test_le_menu_regroupe_donnees_et_parametres(user: User, base) -> None:
    await _ouvrir_parametres(user, base)
    groupes = {groupe.text: groupe for groupe in user.find(ui.expansion).elements}
    assert groupes["Données"].value is False
    assert groupes["Paramètres"].value is False
    [lien_internet] = [
        lien for lien in user.find(ui.link).elements if lien.props.get("href") == CHEMIN_RESERVATIONS_INTERNET
    ]
    assert not any(isinstance(parent, ui.expansion) for parent in lien_internet.ancestors())
    hrefs = {lien.props.get("href") for lien in user.find(ui.link).elements}
    assert {
        "/dashboard",
        "/",
        "/devis-factures",
        "/disponibilites",
        "/reservations",
        "/clients",
        CHEMIN_RESERVATIONS_INTERNET,
        "/produits",
        CHEMIN_INFORMATIONS_HOTEL,
        CHEMIN_TAXE_SEJOUR,
        CHEMIN_MODES_PAIEMENT,
        CHEMIN_REGLAGES_PLANNING,
        CHEMIN_GESTION_CHAMBRES,
    } <= hrefs
    await user.should_see("Détails Réservation")
    await user.should_see("Données")
    await user.should_see("Informations de l'hôtel")
    await user.should_see("Modes de paiement")
    await user.should_see("Gestion des chambres")
    await user.should_not_see("Détail Réservation")


async def test_les_reglages_du_planning_sont_communs_et_appliques_a_la_grille(user: User, base) -> None:
    await _ouvrir_parametres(user, base, CHEMIN_REGLAGES_PLANNING)
    aujourd_hui = date.today()
    chambre = creer_chambre("101", 1)
    reservation = creer_reservation()
    sejour_id = ajouter_sejour(reservation, chambre, aujourd_hui, aujourd_hui + timedelta(days=1), nom_client="Martin")
    with Session(base) as session:
        reservation_db = session.get(Reservation, reservation)
        reservation_db.partenaire = "Agence Démo"
        register_user(session, "planning@hotel-panorama.fr", "Planning", "panorama-planning")
        session.commit()

    await user.should_see("Réglages Planning")
    for cle, valeur in (
        ("jours_avant", 2),
        ("jours_apres", 7),
        ("jours_precedents", 3),
        ("zoom", "compact"),
        ("hauteur", "compacte"),
        ("afficher_partenaire", False),
        ("afficher_reglement", False),
        ("surligner_week_ends", False),
    ):
        next(iter(user.find(marker=cle).elements)).set_value(valeur)
    user.find(marker="enregistrer-reglages-planning").click()
    await user.should_see("Réglages du planning enregistrés.")

    with user.client:
        logout_user()
    await user.open("/login")
    user.find("Email").type("planning@hotel-panorama.fr")
    user.find("Mot de passe").type("panorama-planning")
    user.find("Se connecter").click()
    await user.should_see("Martin", retries=30)
    [conteneur] = user.find(marker="conteneur-planning").elements
    assert conteneur.props["debut"] == (aujourd_hui - timedelta(days=2)).isoformat()
    assert conteneur.props["nb_jours"] == 10
    assert conteneur.props["ancre_index"] == 0
    assert conteneur.props["col_px"] == 48
    [grille] = user.find(marker="grille-planning").elements
    assert grille.style["--planning-hauteur-ligne"] == "34px"
    assert grille.style["--planning-fond-week-end"] == "transparent"
    assert grille.props["reglages"]["surligner_week_ends"] is False
    assert grille.props["reglages"]["afficher_partenaire"] is False
    assert grille.props["reglages"]["afficher_reglement"] is False
    await user.should_not_see("Agence Démo")
    resp_infobulle = await user.http_client.get(f"/_planning/infobulle/sejour/{sejour_id}")
    assert resp_infobulle.status_code == 200
    html_infobulle = resp_infobulle.json()["html"]
    assert "Agence Démo" in html_infobulle
    assert "Reste à régler" in html_infobulle

    await user.open(CHEMIN_REGLAGES_PLANNING)
    await user.should_see(marker="jours_avant")
    assert next(iter(user.find(marker="jours_avant").elements)).value == 2
    for cle in ("jours_avant", "jours_apres"):
        next(iter(user.find(marker=cle).elements)).set_value(0)
    user.notify.messages.clear()
    user.find(marker="enregistrer-reglages-planning").click()
    await user.should_see("Réglages du planning enregistrés.")

    await user.open("/")
    await user.should_see("Martin", retries=30)
    [conteneur] = user.find(marker="conteneur-planning").elements
    assert conteneur.props["debut"] == aujourd_hui.isoformat()
    assert conteneur.props["nb_jours"] == 1
    user.find(marker="planning-suivant").click()
    for _ in range(60):
        try:
            [conteneur] = user.find(marker="conteneur-planning").elements
            if conteneur.props["nb_jours"] > 1:
                break
        except AssertionError:
            pass
        await asyncio.sleep(0.05)
    assert conteneur.props["nb_jours"] > 1
    user.find("Aujourd'hui").click()
    for _ in range(60):
        try:
            [conteneur] = user.find(marker="conteneur-planning").elements
            if conteneur.props["nb_jours"] == 1:
                break
        except AssertionError:
            pass
        await asyncio.sleep(0.05)
    assert conteneur.props["debut"] == aujourd_hui.isoformat()
    assert conteneur.props["nb_jours"] == 1


async def test_gerer_les_modes_de_paiement_depuis_les_parametres(user: User, base) -> None:
    await _ouvrir_parametres(user, base, CHEMIN_MODES_PAIEMENT)
    await user.should_see("Carte bancaire")
    user.find("Ajouter un mode de paiement", kind=ui.button).click()
    user.find("Libellé", kind=ui.input).type("carte bancaire")
    user.find(marker="enregistrer-mode-paiement").click()
    await user.should_see("Ce mode de paiement existe déjà")
    user.find("Libellé", kind=ui.input).clear().type("Chèques vacances")
    user.find(marker="enregistrer-mode-paiement").click()
    await user.should_see("Mode de paiement ajouté")
    code = next(mode.code for mode in lister_modes_paiement() if mode.libelle == "Chèques vacances")

    reservation_id = creer_reservation()
    chemin = url_reservation(reservation_id)
    await user.open(chemin)
    mode = next(iter(user.find(marker="mode-reglement").elements))
    assert mode.options[code] == "Chèques vacances"
    mode.set_value(code)
    next(iter(user.find(marker="montant-reglement").elements)).set_value(30)
    user.find(marker="ajouter-reglement").click()
    await user.should_see("Règlement enregistré")
    [reglement] = fiche_sejour(reservation_id)["reglements"]
    assert reglement["mode"] == code
    reglement_id = reglement["id"]

    await user.open(CHEMIN_MODES_PAIEMENT)
    with user.scope(marker=f"mode-paiement-{code}"):
        user.find("Modifier").click()
    ota = next(iter(user.find(marker="champ-mode-paiement-ota").elements))
    assert ota.value is False
    ota.set_value(True)
    user.find("Libellé", kind=ui.input).clear().type("Chèques vacances ANCV")
    user.find(marker="enregistrer-mode-paiement").click()
    await user.should_see("Mode de paiement modifié")
    assert next(mode for mode in lister_modes_paiement() if mode.code == code).ota is True
    with user.scope(marker=f"mode-paiement-{code}"):
        user.find("Désactiver").click()
    await user.should_see("Mode de paiement désactivé")

    await user.open(chemin)
    mode = next(iter(user.find(marker="mode-reglement").elements))
    assert code not in mode.options
    mode_historique = next(iter(user.find(marker=f"mode-reglement-{reglement_id}").elements))
    assert mode_historique.value == code
    assert mode_historique.options[code] == "Chèques vacances ANCV"
    montant = f"montant-reglement-{reglement_id}"
    next(iter(user.find(marker=montant).elements)).set_value(35)
    user.find(marker=montant).trigger("blur")
    await user.should_see("Règlement modifié")
    assert fiche_sejour(reservation_id)["reglements"][0]["montant_centimes"] == 3500

    await user.open(CHEMIN_MODES_PAIEMENT)
    with user.scope(marker=f"mode-paiement-{code}"):
        await user.should_see("OTA")
        user.find("Modifier").click()
    ota = next(iter(user.find(marker="champ-mode-paiement-ota").elements))
    assert ota.value is True
    ota.set_value(False)
    user.notify.messages.clear()
    user.find(marker="enregistrer-mode-paiement").click()
    await user.should_see("Mode de paiement modifié")
    assert next(mode for mode in lister_modes_paiement() if mode.code == code).ota is False
    with user.scope(marker=f"mode-paiement-{code}"):
        await user.should_not_see("OTA")
        user.find("Réactiver").click()
    await user.should_see("Mode de paiement réactivé")
    await user.open(chemin)
    assert next(iter(user.find(marker="mode-reglement").elements)).options[code] == "Chèques vacances ANCV"


async def test_import_demande_confirmation_et_rafraichit_la_page(user: User, base, monkeypatch) -> None:
    appels = []

    def importer():
        appels.append(True)
        with Session(base) as session:
            session.add(TypeChambre(libelle="Type importé", wubook_id=54321))
            session.commit()
        return 1, 0

    monkeypatch.setattr("ma_receptionniste.pages.parametres.mettre_a_jour_types_wubook", importer)
    await _ouvrir_parametres(user, base)
    await user.should_not_see("Nom raccourci")
    await user.should_not_see("Prix par défaut")
    await user.should_see("Aucun type. Importez")
    user.find("Mettre à jour les types de chambres de WuBook").click()
    await user.should_see("Remplacer le catalogue local ?")
    assert appels == []
    user.find("Annuler").click()
    assert appels == []
    user.find("Mettre à jour les types de chambres de WuBook").click()
    user.find("Remplacer et importer").click()
    await user.should_see("1 type de chambres et 0 chambres virtuelles importés")
    await user.should_see("Type importé")
    await user.should_see("54321")
    assert appels == [True]


async def test_echec_import_affiche_une_erreur_et_permet_de_reessayer(user: User, base, monkeypatch) -> None:
    appels = []

    def echouer():
        appels.append(True)
        raise ImportWubookImpossible(f"Wubook indisponible (essai {len(appels)}), catalogue conservé")

    monkeypatch.setattr("ma_receptionniste.pages.parametres.mettre_a_jour_types_wubook", echouer)
    await _ouvrir_parametres(user, base)
    user.find("Mettre à jour les types de chambres de WuBook").click()
    user.find("Remplacer et importer").click()
    await user.should_see("Wubook indisponible (essai 1), catalogue conservé")
    user.find("Remplacer et importer").click()
    await user.should_see("Wubook indisponible (essai 2), catalogue conservé")
    await user.should_see("Remplacer le catalogue local ?")
    assert len(appels) == 2


@pytest.fixture
def catalogue_parametres(base) -> tuple[int, int, int]:
    with Session(base) as session:
        type_chambre = TypeChambre(libelle="Double", description="Vue jardin")
        session.add(type_chambre)
        session.flush()
        virtuelle = ChambreVirtuelle(
            type_chambre_id=type_chambre.id,
            nom_raccourci="V1",
            description="Avec déjeuner",
            prix_defaut=80,
            prix_mini=50,
        )
        chambre = Chambre(nom="101", position=1, etage=1, type_chambre_id=type_chambre.id)
        session.add_all([virtuelle, chambre])
        session.commit()
        return type_chambre.id, virtuelle.id, chambre.id


@pytest.mark.parametrize("texte,evenement", [("Vue mer", "blur"), ("", "keydown.enter")])
async def test_description_type_modifiable(user: User, base, catalogue_parametres, texte, evenement) -> None:
    type_id, _, _ = catalogue_parametres
    await _ouvrir_parametres(user, base)
    await user.should_see("Vue jardin")
    user.find(marker=f"description-type-{type_id}").clear().type(texte).trigger(evenement)
    await user.should_see("Type enregistré")
    assert ecran_parametres()["types"][0]["description"] == texte
    await user.open("/parametres")
    champ = user.find(marker=f"description-type-{type_id}")
    assert next(iter(champ.elements)).value == texte


@pytest.mark.parametrize("texte,evenement", [("Sans déjeuner", "keydown.enter"), ("", "blur")])
async def test_description_virtuelle_modifiable(user: User, base, catalogue_parametres, texte, evenement) -> None:
    type_id, virtuelle_id, _ = catalogue_parametres
    await _ouvrir_parametres(user, base)
    with user.scope(marker=f"virtuelles-{type_id}"):
        await user.should_see("Avec déjeuner")
        user.find(marker=f"description-virtuelle-{virtuelle_id}").clear().type(texte).trigger(evenement)
    await user.should_see("Chambre virtuelle enregistrée")
    assert ecran_parametres()["types"][0]["virtuelles"][0]["description"] == texte
    await user.open("/parametres")
    champ = user.find(marker=f"description-virtuelle-{virtuelle_id}")
    assert next(iter(champ.elements)).value == texte


@pytest.mark.parametrize("etage,evenement", [(-1, "blur"), (0, "keydown.enter")])
async def test_etage_chambre_modifiable(user: User, base, catalogue_parametres, etage, evenement) -> None:
    _, _, chambre_id = catalogue_parametres
    await _ouvrir_parametres(user, base)
    user.find(marker=f"etage-chambre-{chambre_id}").clear().type(str(etage)).trigger(evenement)
    await user.should_see("Étage enregistré")
    assert ecran_parametres()["chambres"][0]["etage"] == etage
    await user.open("/parametres")
    champ = user.find(marker=f"etage-chambre-{chambre_id}")
    assert next(iter(champ.elements)).value == etage


async def test_chambre_non_vendable_modifiable(user: User, base, catalogue_parametres) -> None:
    _, _, chambre_id = catalogue_parametres
    await _ouvrir_parametres(user, base)
    user.find(marker=f"non-vendable-chambre-{chambre_id}").click()
    await user.should_see("Chambre non vendable")
    assert ecran_parametres()["chambres"][0]["non_vendable"] is True


async def test_creation_chambre_avec_etage(user: User, base) -> None:
    creer_chambre("301", 20)
    await _ouvrir_parametres(user, base)
    with user.scope(marker="ajout-chambre"):
        user.find("Nom ou numéro *").type("202")
        user.find(marker="etage-nouvelle-chambre").clear().type("2")
        user.find("Ajouter").click()
    await user.should_see("Chambre ajoutée")
    ancienne, nouvelle = ecran_parametres()["chambres"]
    assert ancienne["nom"] == "301"
    assert (nouvelle["nom"], nouvelle["etage"], nouvelle["position"]) == ("202", 2, 21)


async def test_deplacer_chambre_renumerote_et_met_a_jour_le_planning(user: User, base) -> None:
    a = creer_chambre("101", 0)
    b = creer_chambre("102", 20)
    c = creer_chambre("103", 20)
    await _ouvrir_parametres(user, base)

    user.find(marker="ordre-chambres").trigger("drop", args={"ordre": [c, a, b]})
    await user.should_see("Ordre des chambres enregistré")
    await user.open(CHEMIN_GESTION_CHAMBRES)

    liste = next(iter(user.find(marker="ordre-chambres").elements))
    lignes = liste.default_slot.children
    assert [ligne.props["data-chambre-ordre"] for ligne in lignes] == [str(c), str(a), str(b)]
    jour = date.today()
    chambres = charger_planning(jour, jour)["chambres"]
    assert [(chambre["id"], chambre["position"]) for chambre in chambres] == [(c, 1), (a, 2), (b, 3)]


async def test_depot_depuis_une_liste_perimee_recharge_l_ordre(user: User, base) -> None:
    a, b, c = [creer_chambre(nom) for nom in ("101", "102", "103")]
    await _ouvrir_parametres(user, base)
    reordonner_chambres([b, a, c], (a, b, c))

    user.find(marker="ordre-chambres").trigger("drop", args={"ordre": [c, a, b]})
    await user.should_see("La liste des chambres a changé. Recommencez le déplacement.")

    liste = next(iter(user.find(marker="ordre-chambres").elements))
    lignes = liste.default_slot.children
    assert [ligne.props["data-chambre-ordre"] for ligne in lignes] == [str(b), str(a), str(c)]


async def test_creation_virtuelle_avec_description(user: User, base, catalogue_parametres) -> None:
    type_id, _, _ = catalogue_parametres
    await _ouvrir_parametres(user, base)
    with user.scope(marker=f"ajout-virtuelle-{type_id}"):
        user.find(marker="raccourci").type("V2")
        user.find(marker="prix").type("80")
        user.find(marker="prix-mini").type("50")
        user.find(marker=f"description-nouvelle-virtuelle-{type_id}").type("Avec dîner")
        user.find("Ajouter une chambre virtuelle").click()
    await user.should_see("Chambre virtuelle ajoutée")
    virtuelles = ecran_parametres()["types"][0]["virtuelles"]
    assert next(ligne for ligne in virtuelles if ligne["nom_raccourci"] == "V2")["description"] == "Avec dîner"


async def test_creation_chambre_avec_plusieurs_virtuelles(user: User, base, catalogue_parametres) -> None:
    _, virtuelle_id, _ = catalogue_parametres
    with Session(base) as session:
        autre_type = TypeChambre(libelle="Suite")
        session.add(autre_type)
        session.flush()
        virtuelle = ChambreVirtuelle(type_chambre_id=autre_type.id, nom_raccourci="V2", prix_defaut=90, prix_mini=60)
        session.add(virtuelle)
        session.commit()
        autre_id = virtuelle.id

    await _ouvrir_parametres(user, base)
    with user.scope(marker="ajout-chambre"):
        user.find("Nom ou numéro *").type("202")
        select = next(iter(user.find(marker="virtuelles-nouvelle-chambre").elements))
        assert set(select.options) == {virtuelle_id, autre_id}
        select.set_value([virtuelle_id, autre_id])
        user.find("Ajouter").click()
    await user.should_see("Chambre ajoutée")
    chambre = next(ligne for ligne in ecran_parametres()["chambres"] if ligne["nom"] == "202")
    assert set(chambre["chambres_virtuelles_ids"]) == {virtuelle_id, autre_id}
    await user.open("/parametres")
    select = next(iter(user.find(marker=f"virtuelles-chambre-{chambre['id']}").elements))
    assert set(select.value) == {virtuelle_id, autre_id}


async def test_modifier_et_vider_les_virtuelles_d_une_chambre(user: User, base, catalogue_parametres) -> None:
    _, virtuelle_id, chambre_id = catalogue_parametres
    await _ouvrir_parametres(user, base)
    select = next(iter(user.find(marker=f"virtuelles-chambre-{chambre_id}").elements))
    assert select.value == []
    select.set_value([virtuelle_id])
    await user.should_see("Chambres virtuelles enregistrées")
    assert ecran_parametres()["chambres"][0]["chambres_virtuelles_ids"] == [virtuelle_id]

    await user.open("/parametres")
    select = next(iter(user.find(marker=f"virtuelles-chambre-{chambre_id}").elements))
    assert select.value == [virtuelle_id]
    select.set_value([])
    async with asyncio.timeout(2):
        while ecran_parametres()["chambres"][0]["chambres_virtuelles_ids"]:
            await asyncio.sleep(0.02)
    assert ecran_parametres()["chambres"][0]["chambres_virtuelles_ids"] == []


async def test_disponibilite_du_jour_calculee_et_non_modifiable(user: User, base, catalogue_parametres) -> None:
    type_id, _, chambre_id = catalogue_parametres
    with Session(base) as session:
        type_ = session.get(TypeChambre, type_id)
        type_.disponibilite = 99
        session.add(type_)
        client = Client(nom="Occupant")
        session.add(client)
        session.flush()
        reservation = Reservation(client_id=client.id)
        session.add(reservation)
        session.flush()
        session.add(
            Sejour(
                reservation_id=reservation.id,
                chambre_id=chambre_id,
                date_debut=date.today(),
                date_fin=date.today() + timedelta(days=1),
            )
        )
        session.commit()

    await _ouvrir_parametres(user, base)

    await user.should_see("Disponibles aujourd’hui")
    label = next(iter(user.find(marker=f"disponibilite-type-{type_id}").elements))
    assert isinstance(label, ui.label)
    assert label.text == "0"
    with Session(base) as session:
        assert session.get(TypeChambre, type_id).disponibilite == 99


async def test_disponibilites_actualisees_apres_creation_et_reaffectation(
    user: User, base, catalogue_parametres
) -> None:
    type_id, _, _ = catalogue_parametres
    with Session(base) as session:
        suite = TypeChambre(libelle="Suite")
        session.add(suite)
        session.commit()
        suite_id = suite.id
    await _ouvrir_parametres(user, base)
    assert next(iter(user.find(marker=f"disponibilite-type-{type_id}").elements)).text == "1"
    assert next(iter(user.find(marker=f"disponibilite-type-{suite_id}").elements)).text == "0"

    with user.scope(marker="ajout-chambre"):
        user.find("Nom ou numéro *").type("202")
        select = next(element for element in user.find(ui.select).elements if element.label == "Type")
        select.set_value(type_id)
        user.find("Ajouter").click()
    await user.should_see("Chambre ajoutée")
    assert next(iter(user.find(marker=f"disponibilite-type-{type_id}").elements)).text == "2"

    chambre_id = next(ligne["id"] for ligne in ecran_parametres()["chambres"] if ligne["nom"] == "202")
    next(iter(user.find(marker=f"type-chambre-{chambre_id}").elements)).set_value(suite_id)
    await user.should_see("Type enregistré")
    assert next(iter(user.find(marker=f"disponibilite-type-{type_id}").elements)).text == "1"
    assert next(iter(user.find(marker=f"disponibilite-type-{suite_id}").elements)).text == "1"


async def test_timer_actualise_les_labels_sans_effacer_la_saisie(
    user: User, base, catalogue_parametres, monkeypatch
) -> None:
    type_id, _, chambre_id = catalogue_parametres
    await _ouvrir_parametres(user, base)
    label = next(iter(user.find(marker=f"disponibilite-type-{type_id}").elements))
    champ = next(iter(user.find(marker=f"description-type-{type_id}").elements))
    champ.set_value("Saisie en cours")
    timer = next(iter(user.find(marker="actualisation-disponibilites").elements))
    assert timer.interval == 30

    aujourd_hui = date.today()
    with Session(base) as session:
        client = Client(nom="Réservation externe")
        session.add(client)
        session.flush()
        reservation = Reservation(client_id=client.id)
        session.add(reservation)
        session.flush()
        session.add(
            Sejour(
                reservation_id=reservation.id,
                chambre_id=chambre_id,
                date_debut=aujourd_hui,
                date_fin=aujourd_hui + timedelta(days=1),
            )
        )
        session.commit()

    await timer.callback()
    assert label.text == "0"
    assert next(iter(user.find(marker=f"description-type-{type_id}").elements)) is champ
    assert champ.value == "Saisie en cours"

    monkeypatch.setattr("ma_receptionniste.pages.parametres.aujourd_hui_hotel", lambda: aujourd_hui + timedelta(days=1))
    await timer.callback()
    assert label.text == "1"
    assert champ.value == "Saisie en cours"


async def test_parametres_infobulles_planning_personnalisent_et_desactivent_les_infobulles(user: User, base) -> None:
    await _ouvrir_parametres(user, base, CHEMIN_REGLAGES_PLANNING)
    chambre = creer_chambre("101", 1)
    client_id = creer_client("Durand")
    with Session(base) as session:
        client = session.get(Client, client_id)
        client.telephone = "0612345678"
        client.email = "durand@example.com"
        client.pays = "Belgique"
        client.notes = "Note client visible si active"
        session.commit()

    reservation = creer_reservation(client_id)
    jour = date.today()
    sejour_id = ajouter_sejour(reservation, chambre, jour, jour + timedelta(days=2))
    enregistrer_fiche(
        reservation,
        1,
        {
            "partenaire": "Expedia",
            "numero_reservation_partenaire": "EXP-42",
            "notes": "Arrivée tardive",
            "facturation": "Facturer l'entreprise",
        },
    )
    with Session(base) as session:
        res_db = session.get(Reservation, reservation)
        res_db.notes_internes = "Note interne cachée ensuite"
        res_db.numero_facture = 42
        session.commit()

    pdj = creer_produit("Petit-Déjeuner", 1000, recurrent=True)
    ajouter_consommation_produit(reservation, pdj, 1, user_id=1)

    sous_interrupteurs = (
        "infobulle_occupation",
        "infobulle_chambre_groupe",
        "infobulle_horaires",
        "infobulle_partenaire",
        "infobulle_reglement",
        "infobulle_etiquettes",
        "infobulle_consommations",
        "infobulle_notes",
        "infobulle_notes_internes",
        "infobulle_evenements",
        "infobulle_coordonnees",
        "infobulle_notes_client_facturation",
    )

    await user.should_see("Infobulles du planning")
    assert all(next(iter(user.find(marker=cle).elements)).enabled for cle in sous_interrupteurs)

    for cle, valeur in (
        ("infobulle_delai_ms", 700),
        ("infobulle_coordonnees", True),
        ("infobulle_notes_client_facturation", True),
        ("infobulle_partenaire", False),
        ("infobulle_notes_internes", False),
        ("infobulle_chambre_en_tete", False),
    ):
        next(iter(user.find(marker=cle).elements)).set_value(valeur)

    user.find(marker="enregistrer-reglages-planning").click()
    await user.should_see("Réglages du planning enregistrés.")

    await user.open("/")
    await user.should_see("📁 Durand", retries=20)
    await user.should_not_see(marker="infobulle-chambre")
    await user.should_see("Expedia")

    conteneur = next(iter(user.find(marker="conteneur-planning").elements))
    assert conteneur.props["reglages"]["infobulles_actives"] is True
    assert conteneur.props["reglages"]["infobulle_delai_ms"] == 700
    assert conteneur.props["reglages"]["infobulle_chambre_en_tete"] is False

    resp_chambre = await user.http_client.get(f"/_planning/infobulle/chambre/{chambre}")
    assert resp_chambre.status_code == 200
    assert resp_chambre.json()["html"] == ""

    resp_sejour = await user.http_client.get(f"/_planning/infobulle/sejour/{sejour_id}")
    assert resp_sejour.status_code == 200
    html_sejour = resp_sejour.json()["html"]
    assert "0612345678" in html_sejour
    assert "durand@example.com" in html_sejour
    assert "Belgique" in html_sejour
    assert "Notes client : Note client visible si active" in html_sejour
    assert "Facturation : Facturer l'entreprise" in html_sejour
    assert "Facture n° 42" in html_sejour
    assert "Notes : Arrivée tardive" in html_sejour
    assert "EXP-42" not in html_sejour
    assert "Note interne cachée ensuite" not in html_sejour

    await user.open(CHEMIN_REGLAGES_PLANNING)
    await user.should_see("Infobulles du planning")
    next(iter(user.find(marker="infobulles_actives").elements)).set_value(False)
    await asyncio.sleep(0.2)
    assert all(not next(iter(user.find(marker=cle).elements)).enabled for cle in sous_interrupteurs)

    user.notify.messages.clear()
    user.find(marker="enregistrer-reglages-planning").click()
    await user.should_see("Réglages du planning enregistrés.")

    await user.open("/")
    await user.should_see("📁 Durand", retries=20)
    conteneur_desactive = next(iter(user.find(marker="conteneur-planning").elements))
    assert conteneur_desactive.props["reglages"]["infobulles_actives"] is False
    resp_desactive = await user.http_client.get(f"/_planning/infobulle/sejour/{sejour_id}")
    assert resp_desactive.status_code == 200
    assert resp_desactive.json()["html"] == ""

    for element in user.find(marker="option-produit-recurrent").elements:
        if element.props.get("data-produit-recurrent") == "Petit-Déjeuner":
            marque_unique = next(m for m in element._markers if m != "option-produit-recurrent")
            user.find(marker=marque_unique).click()
            break
    await user.should_see("Produits récurrents : Petit-Déjeuner")
    resp_produit_desactive = await user.http_client.get(
        f"/_planning/infobulle/sejour/{sejour_id}",
        params={"produit": "Petit-Déjeuner", "jour": jour.isoformat()},
    )
    assert resp_produit_desactive.status_code == 200
    assert resp_produit_desactive.json()["html"] == ""
