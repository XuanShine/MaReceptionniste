from datetime import date, timedelta

from nicegui import ui
from nicegui.testing import User
from sqlmodel import Session

from ma_receptionniste.auth import logout_user, register_user
from ma_receptionniste.models import (
    Chambre,
    Client,
    Consommation,
    Devis,
    ModeReglement,
    OccupationChambre,
    Produit,
    Reglement,
    Reservation,
    Sejour,
    TypeChambre,
)
from tests.conftest import url_reservation


def _classes_nicegui_content(user: User) -> set[str]:
    classes: set[str] = set()
    for element in user.client.elements.values():
        if element.props.get("selector") == ".nicegui-content":
            classes.update(element.props.get("classes", []))
    return classes


async def _connecter(
    user: User,
    base,
    email: str,
    *,
    est_admin: bool = False,
    est_super_admin: bool = False,
    rattacher_hotel: bool = True,
) -> None:
    with Session(base) as session:
        compte = register_user(
            session,
            email,
            "Réception",
            "panorama-responsive",
            est_admin=est_admin,
            est_super_admin=est_super_admin,
            rattacher_hotel=rattacher_hotel,
        )
        session.commit()
        assert compte.id is not None
    await user.open("/login")
    user.find("Email").type(email)
    user.find("Mot de passe").type("panorama-responsive")
    user.find("Se connecter").click()
    if est_super_admin and not rattacher_hotel:
        await user.should_see("Administration de la plateforme", retries=30)
    else:
        await user.should_see("Aujourd'hui", retries=30)


def test_theme_contient_les_regles_responsive(user: User) -> None:
    from ma_receptionniste.pages.theme import CSS

    for regle in (
        ".page-responsive",
        ".page-admin-hotels",
        ".tableau-responsive",
        "@container devis-factures-table (max-width: 780px)",
        "@container reservations-table (max-width: 780px)",
        "@container clients-table (max-width: 780px)",
        "@container clients (min-width: 480px)",
        "@container disponibilites (min-width: 920px)",
        "@container apercu-wubook (max-width: 560px)",
        "@container produits (min-width: 960px)",
        "@container facturation (min-width: 960px)",
        "@container taxes-sejour (min-width: 920px)",
        "@container etiquettes (min-width: 640px)",
        "@container chambres (min-width: 1020px)",
        "@container chambres (min-width: 1120px)",
        "@container chambres (min-width: 780px)",
        ".fiche-conteneur",
        "@container fiche (min-width: 960px)",
        "@container fiche (max-width: 1059px)",
        "@container fiche (max-width: 899px)",
        "@container fiche (max-width: 679px)",
        ".recettes-conteneur",
        ".recettes-kpi-grille",
        "@container recettes (min-width: 820px)",
        "@container recettes (min-width: 860px)",
        ".analyse-conteneur",
        ".analyse-kpi-grille",
        "@container analyse (min-width: 820px)",
        "@container analyse (min-width: 860px)",
    ):
        assert regle in CSS


async def test_pages_donnees_et_tableaux_responsive(user: User, base) -> None:
    aujourd_hui = date.today()
    with Session(base) as session:
        type_ch = TypeChambre(libelle="Double")
        session.add(type_ch)
        session.flush()
        chambre = Chambre(nom="101", position=1, type_chambre_id=type_ch.id)
        client = Client(nom="Martin Responsive", email="martin@example.com", telephone="0601020304")
        session.add_all([chambre, client])
        session.flush()
        reservation = Reservation(client_id=client.id, nom_occupant="Martin Responsive", partenaire="Direct")
        session.add(reservation)
        session.flush()
        session.add(
            Sejour(
                reservation_id=reservation.id,
                chambre_id=chambre.id,
                date_debut=aujourd_hui,
                date_fin=aujourd_hui + timedelta(days=2),
                prix_nuit_centimes=9000,
            )
        )
        session.add(
            Devis(
                reservation_id=reservation.id,
                numero="D-2026-01",
                date_emission=aujourd_hui,
                destinataire_nom="Martin Responsive",
                total_a_payer_centimes=18000,
                pdf_chemin="devis/D-2026-01.pdf",
                pdf_empreinte="0" * 64,
            )
        )
        session.add(
            Consommation(
                reservation_id=reservation.id,
                chambre_id=chambre.id,
                libelle="Eau minérale",
                quantite=1,
                prix_unitaire_centimes=300,
            )
        )
        session.add(
            Reglement(
                reservation_id=reservation.id,
                mode=ModeReglement.carte.value,
                montant_centimes=5000,
            )
        )
        session.commit()
        reservation_id = reservation.id

    await _connecter(user, base, "donnees-resp@hotel-panorama.fr")

    # 1. /devis-factures
    await user.open("/devis-factures")
    await user.should_see("Devis/Facture", retries=20)
    assert "page-responsive" in _classes_nicegui_content(user)
    tableau_df = next(iter(user.find(marker="documents-facturation").elements))
    assert tableau_df.rows[0]["destinataire"] == "Martin Responsive"
    assert tableau_df.props.get("wrap-cells") is True
    assert "tableau-responsive" in tableau_df._classes
    assert "tableau-devis-factures" in tableau_df._classes
    assert "max-w-full" in tableau_df._classes
    assert {"header", "body"}.issubset(tableau_df.slots)
    assert "table-resp-desktop" in (tableau_df.slots["header"].template or "")
    assert "table-resp-mobile" in (tableau_df.slots["header"].template or "")
    assert "consulter" in (tableau_df.slots["body"].template or "")

    # 2. /reservations
    await user.open("/reservations")
    await user.should_see("1 réservation", retries=20)
    assert "page-responsive" in _classes_nicegui_content(user)
    tableau_res = next(iter(user.find(ui.table).elements))
    assert tableau_res.rows[0]["client"] == "Martin Responsive"
    assert tableau_res.props.get("wrap-cells") is True
    assert "tableau-responsive" in tableau_res._classes
    assert "tableau-reservations" in tableau_res._classes
    assert "max-w-full" in tableau_res._classes
    assert {"header", "body"}.issubset(tableau_res.slots)
    assert "table-resp-desktop" in (tableau_res.slots["body"].template or "")
    assert "table-resp-mobile" in (tableau_res.slots["body"].template or "")
    assert "rowClick" in (tableau_res.slots["body"].template or "")

    # 3. /clients
    await user.open("/clients")
    await user.should_see("1 client", retries=20)
    assert "page-responsive" in _classes_nicegui_content(user)
    assert any("clients-conteneur" in el._classes for el in user.find(ui.column).elements)
    assert any("clients-form-grille" in el._classes for el in user.find(ui.element).elements)
    tableau_cli = next(iter(user.find(ui.table).elements))
    assert tableau_cli.rows[0]["nom"] == "Martin Responsive"
    assert tableau_cli.props.get("wrap-cells") is True
    assert "tableau-responsive" in tableau_cli._classes
    assert "tableau-clients" in tableau_cli._classes
    assert "table-resp-desktop" in (tableau_cli.slots["body"].template or "")
    assert "table-resp-mobile" in (tableau_cli.slots["body"].template or "")

    # 4. /disponibilites
    await user.open("/disponibilites")
    await user.should_see("365 nuits", retries=30)
    assert "page-responsive" in _classes_nicegui_content(user)
    assert any("disponibilites-conteneur" in el._classes for el in user.find(ui.column).elements)
    tableau_dispo = next(iter(user.find(marker="tableau-disponibilites").elements))
    assert "tableau-disponibilites" in tableau_dispo._classes
    assert "max-w-full" in tableau_dispo._classes

    # 5. Exclusion explicite : Planning (/) ; Détails Réservation (/reservations/{uuid}) est désormais responsive
    await user.open("/")
    await user.should_see("Aujourd'hui", retries=20)
    assert "page-responsive" not in _classes_nicegui_content(user)

    await user.open(url_reservation(reservation_id))
    await user.should_see("Fiche séjour", retries=20)
    assert "page-responsive" in _classes_nicegui_content(user)
    elements_fiche = list(user.find(ui.element).elements)
    for classe in (
        "fiche-conteneur",
        "fiche-grille-haute",
        "fiche-col-client",
        "fiche-col-onglets",
        "fiche-table-sejours",
        "fiche-table-consommations",
        "fiche-table-reglements",
        "fiche-totaux",
        "fiche-barre-saisie",
    ):
        assert any(classe in el._classes for el in elements_fiche), f"{classe} absent de Détails Réservation"

    for classe_ligne, attendus in (
        ("fiche-sejour-ligne", {"Arrivé", "Type", "Chambre", "Début", "Fin", "Montant", "Taxe de séjour"}),
        ("fiche-conso-ligne", {"Date", "Chambre", "PU TTC", "Montant"}),
        ("fiche-regl-ligne", {"Date", "Mode", "Montant"}),
    ):
        rangee = next(el for el in elements_fiche if classe_ligne in el._classes)
        labels = {cellule.props.get("data-label") for cellule in rangee.default_slot.children}
        assert attendus.issubset(labels), f"data-label manquants pour {classe_ligne}: {attendus - labels}"


async def test_produits_parametres_utilisateurs_auth_et_admin_responsive(user: User, base) -> None:
    with Session(base) as session:
        type_ch = TypeChambre(libelle="Suite", description="Grande suite")
        occ = OccupationChambre(nombre_personnes=2, type_lits="1 lit double")
        session.add_all([type_ch, occ])
        session.flush()
        chambre = Chambre(nom="201", position=1, type_chambre_id=type_ch.id, occupation_chambre_id=occ.id)
        produit = Produit(nom="Petit-déjeuner", prix_unitaire_centimes=1200)
        session.add_all([chambre, produit])
        session.commit()
        chambre_id = chambre.id
        produit_id = produit.id

    # Page /login : centrage flexible pleine hauteur (sans absolute-center)
    await user.open("/login")
    await user.should_see("Connexion", retries=20)
    assert not any("absolute-center" in el._classes for el in user.find(ui.column).elements)
    assert any("min-h-[100dvh]" in el._classes for el in user.find(ui.column).elements)

    await _connecter(user, base, "admin-resp@hotel-panorama.fr", est_admin=True)

    # /produits
    await user.open("/produits")
    await user.should_see("Petit-déjeuner", retries=20)
    assert "page-responsive" in _classes_nicegui_content(user)
    assert any("produits-conteneur" in el._classes for el in user.find(ui.column).elements)
    ligne_prod = next(iter(user.find(marker=f"ligne-produit-{produit_id}").elements))
    assert "produits-ligne" in ligne_prod._classes
    assert all("overflow-x-auto" not in el._classes for el in user.find(ui.card).elements)

    # Toutes les 9 pages de paramètres
    for chemin in (
        "/parametres/informations-hotel",
        "/parametres/taxe-sejour",
        "/parametres/planning",
        "/parametres/facturation",
        "/parametres/modes-paiement",
        "/parametres/etiquettes",
        "/parametres/plans-tarifaires",
        "/parametres/restrictions",
        "/parametres/chambres",
    ):
        await user.open(chemin)
        assert "page-responsive" in _classes_nicegui_content(user), f"page-responsive absent sur {chemin}"

    # Détails spécifiques sur /parametres/chambres
    await user.should_see("Gestion des chambres", retries=20)
    assert any("chambres-conteneur" in el._classes for el in user.find(ui.column).elements)
    assert any("chambres-type-ligne" in el._classes for el in user.find(ui.element).elements)
    assert any("chambres-occupation-ligne" in el._classes for el in user.find(ui.element).elements)
    liste_chambres = next(iter(user.find(marker="ordre-chambres").elements))
    assert [el.props["data-chambre-ordre"] for el in liste_chambres.default_slot.children] == [str(chambre_id)]
    assert "chambres-liste-ligne" in liste_chambres.default_slot.children[0]._classes
    for el in user.find(ui.element).elements:
        assert "min-w-[94rem]" not in el._classes
        assert "min-w-[75rem]" not in el._classes

    # /parametres/facturation
    await user.open("/parametres/facturation")
    await user.should_see("Modèles de document LibreOffice", retries=20)
    assert any("facturation-conteneur" in el._classes for el in user.find(ui.column).elements)
    assert any("facturation-grille-cartes" in el._classes for el in user.find(ui.element).elements)

    # /parametres/taxe-sejour
    await user.open("/parametres/taxe-sejour")
    await user.should_see("Taxes de séjour configurées", retries=20)
    assert any("taxes-sejour-conteneur" in el._classes for el in user.find(ui.column).elements)

    # /parametres/etiquettes
    await user.open("/parametres/etiquettes")
    await user.should_see("Étiquettes configurées", retries=20)
    assert any("etiquettes-conteneur" in el._classes for el in user.find(ui.column).elements)

    # /parametres/utilisateurs et /parametres/email
    await user.open("/parametres/utilisateurs")
    await user.should_see("Créer un compte", retries=20)
    assert "page-responsive" in _classes_nicegui_content(user)

    await user.open("/parametres/email")
    await user.should_see("Compte d’envoi de l’établissement", retries=20)
    assert "page-responsive" in _classes_nicegui_content(user)

    await user.open("/parametres/paiements")
    await user.should_see("Prestataires de paiement", retries=20)
    assert "page-responsive" in _classes_nicegui_content(user)

    # /admin/hotels (nouvel utilisateur super-admin après déconnexion)
    with user.client:
        releve = user.client.storage.get("releve")
        if releve is not None:
            releve.deconnecter()
        else:
            logout_user()
    await _connecter(user, base, "super-resp@hotelbonjour.fr", est_super_admin=True, rattacher_hotel=False)
    assert "page-admin-hotels" in _classes_nicegui_content(user)
