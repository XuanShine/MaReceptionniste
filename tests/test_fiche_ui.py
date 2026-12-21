import asyncio
from datetime import UTC, date, datetime, timedelta

import pytest
from nicegui import ui
from nicegui.testing import User

from ma_receptionniste.auth import EmailDejaUtilise, register_user
from ma_receptionniste.consultations import (
    ecran_parametres,
    fiche_sejour,
    lister_clients,
    lister_produits,
    lister_reservations,
)
from ma_receptionniste.db import get_session
from ma_receptionniste.etiquettes import ajouter_etiquette_sejour, creer_etiquette
from ma_receptionniste.evenements import creer_evenement
from ma_receptionniste.models import (
    Chambre,
    EtatChambre,
    ImportanceEvenement,
    ModeReglement,
    Reservation,
    Sejour,
    StatutCollecteTaxe,
    StatutReservation,
)
from ma_receptionniste.saisie import (
    ajouter_consommation,
    ajouter_consommation_produit,
    ajouter_reglement,
    ajouter_sejour,
    annuler_reservation,
    creer_chambre,
    creer_chambre_virtuelle,
    creer_client,
    creer_produit,
    creer_reservation,
    creer_type_chambre,
    declarer_no_show,
    definir_arrivee_sejour,
    definir_etat_chambre,
    definir_produit_actif,
    enregistrer_fiche,
    modifier_chambre_consommation,
    modifier_produit,
)
from ma_receptionniste.taxes_sejour import modifier_taxe_sejour_du_sejour
from tests.conftest import url_reservation

EMAIL = "fiche@hotel-panorama.fr"
MOT_DE_PASSE = "panorama-fiche"


def _type_single_bb() -> int:
    connus = {ligne["libelle"]: ligne["id"] for ligne in ecran_parametres()["types"]}
    if "Single BB" in connus:
        return connus["Single BB"]
    return creer_type_chambre("Single BB")


def _reservation_de_la_capture() -> int:
    with get_session() as session:
        try:
            register_user(session, EMAIL, "Réception", MOT_DE_PASSE)
        except EmailDejaUtilise:
            pass
    reservation_id = creer_reservation(creer_client("LE CLOEREC", pays="France"))
    hier = date.today() - timedelta(days=1)
    chambre_id = creer_chambre(f"406-{reservation_id}", 1, type_chambre_id=_type_single_bb())
    ajouter_sejour(reservation_id, chambre_id, hier, hier + timedelta(days=2), prix_nuit_centimes=6882)
    return reservation_id


async def test_la_fiche_montre_la_ligne_les_actions_et_le_total(user: User) -> None:
    reservation_id = _reservation_de_la_capture()

    await user.open("/login")
    user.find("Email").type(EMAIL)
    user.find("Mot de passe").type(MOT_DE_PASSE)
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)

    await user.open(url_reservation(reservation_id))
    await user.should_see("LE CLOEREC")
    await user.should_see("Séjours (1)")
    await user.should_see("Facturer")
    await user.should_see("Notes Client")
    await user.should_see("Info")
    await user.should_not_see("Archives")
    # 2 nuits à 68,82 € et 2 nuits de taxe à 2,00 € pour un adulte.
    await user.should_see("141,64\u00a0€")


async def test_info_affiche_notes_informatiques_et_internes_en_lecture_seule(user: User) -> None:
    await _ouvrir_session(user, "notes-info@hotel-panorama.fr")
    reservation_id = _reservation_de_la_capture()

    await user.open(url_reservation(reservation_id))
    await user.should_see("Info")
    await user.should_not_see("Archives")
    await user.should_not_see(marker="onglet-archives")
    await user.should_not_see("Confirmer")
    await user.should_not_see("Abandon")
    onglet_info = _champ(user, "onglet-info")
    assert "alert" not in onglet_info._props

    user.find(marker="onglet-info").click()
    await user.should_see("Notes informatiques")
    await user.should_see("Notes internes")
    champ_info = _champ(user, "notes-informatiques")
    champ_internes = _champ(user, "notes-internes")
    assert champ_info._props.get("readonly") is True
    assert champ_internes._props.get("readonly") is True

    # Un blur sur notes-informatiques ne doit jamais modifier la base.
    champ_info.set_value("ref: WB-9988")
    user.find(marker="notes-informatiques").trigger("blur")
    await asyncio.sleep(0.1)
    assert fiche_sejour(reservation_id)["reservation"]["notes_informatiques"] is None

    # Quand au moins une des deux notes est renseignée, elles s'affichent avec la pastille sur Info.
    with get_session() as session:
        reservation = session.get(Reservation, reservation_id)
        reservation.notes_informatiques = "Info WuBook #42"
        reservation.notes_internes = "Note interne archivée"
        session.add(reservation)
        session.commit()

    await user.open(url_reservation(reservation_id))
    onglet_info = _champ(user, "onglet-info")
    assert onglet_info._props.get("alert") == "accent"
    user.find(marker="onglet-info").click()
    assert _champ(user, "notes-informatiques").value == "Info WuBook #42"
    assert _champ(user, "notes-internes").value == "Note interne archivée"
    assert _champ(user, "notes-informatiques")._props.get("readonly") is True
    assert _champ(user, "notes-internes")._props.get("readonly") is True


async def test_rcode_s_affiche_sur_la_fiche(user: User) -> None:
    await _ouvrir_session(user, "rcode-fiche@hotel-panorama.fr")
    reservation_id = _reservation_de_la_capture()

    await user.open(url_reservation(reservation_id))
    await user.should_see("Rcode")
    assert _champ(user, "rcode-reservation").text == "—"

    with get_session() as session:
        reservation = session.get(Reservation, reservation_id)
        reservation.rcode = 1793181697
        session.add(reservation)
        session.commit()

    await user.open(url_reservation(reservation_id))
    await user.should_see("1793181697")
    assert _champ(user, "rcode-reservation").text == "1793181697"


async def test_details_reservation_champs_reorganises(user: User) -> None:
    await _ouvrir_session(user, "reorg-fiche@hotel-panorama.fr")
    reservation_id = _reservation_de_la_capture()

    await user.open(url_reservation(reservation_id))
    onglets_contacts = _champ(user, "onglets-contacts")
    assert onglets_contacts.value == "notes"

    # Onglet Info : Partenaire -> Numéro Partenaire -> Rcode
    user.find(marker="onglet-info").click()
    assert onglets_contacts.value == "info"
    await user.should_see("Numéro Partenaire")
    await user.should_not_see("Type voiture")
    assert all(onglet._props.get("label") != "Contacts" for onglet in onglets_contacts.default_slot.children)

    # Saisie et persistance de Numéro Partenaire
    _champ(user, "numero-partenaire-reservation").set_value("BK-123456")
    user.find(marker="numero-partenaire-reservation").trigger("blur")
    for _ in range(40):
        if fiche_sejour(reservation_id)["reservation"]["numero_reservation_partenaire"] == "BK-123456":
            break
        await asyncio.sleep(0.05)
    assert fiche_sejour(reservation_id)["reservation"]["numero_reservation_partenaire"] == "BK-123456"

    partenaire = _champ(user, "partenaire-reservation")
    numero_partenaire = _champ(user, "numero-partenaire-reservation")
    rcode = _champ(user, "rcode-reservation")
    grille_info = partenaire.parent_slot.parent
    enfants_info = list(grille_info.default_slot.children)
    assert enfants_info.index(partenaire) < enfants_info.index(numero_partenaire) < enfants_info.index(rcode)

    # Carte Occupant (Réservation) avec horaires / Fiche Client dans la colonne de gauche
    carte_client = _champ(user, "carte-client-reservation")
    await user.should_not_see(marker="carte-horaires")

    occupant = _champ(user, "occupant-reservation")
    telephone_resa = _champ(user, "telephone-reservation")
    email_resa = _champ(user, "email-reservation")
    heure_in = _champ(user, "heure-check-in")
    heure_out = _champ(user, "heure-check-out")
    nom = _champ(user, "nom-client")
    pays = _champ(user, "pays-client")
    telephone = _champ(user, "telephone-client")
    email = _champ(user, "email-client")
    adresse = _champ(user, "adresse-client")
    for champ in (occupant, telephone_resa, email_resa, heure_in, heure_out, nom, pays, telephone, email, adresse):
        assert carte_client in list(champ.ancestors())
    enfants_carte = list(carte_client.default_slot.children)
    bloc_coord_resa = telephone_resa.parent_slot.parent
    bloc_horaires_resa = heure_in.parent_slot.parent
    separateur_client = next(el for el in enfants_carte if isinstance(el, ui.separator))
    assert (
        enfants_carte.index(bloc_coord_resa)
        < enfants_carte.index(bloc_horaires_resa)
        < enfants_carte.index(separateur_client)
    )
    assert heure_out.parent_slot.parent is bloc_horaires_resa

    # Onglet Notes scindé en deux colonnes : Notes Réservation (gauche) et Notes Client (droite)
    await user.should_not_see(marker="onglet-notes-client")
    user.find(marker="onglet-notes").click()
    assert onglets_contacts.value == "notes"
    grille_notes = _champ(user, "grille-notes")
    colonne_notes_client = _champ(user, "colonne-notes-client")
    colonne_notes_resa = _champ(user, "colonne-notes-reservation")
    assert list(grille_notes.default_slot.children) == [colonne_notes_resa, colonne_notes_client]
    notes_client = _champ(user, "notes-client")
    notes_resa = _champ(user, "notes-reservation")
    assert colonne_notes_client in list(notes_client.ancestors())
    assert colonne_notes_client in list(_champ(user, "info-notes-client").ancestors())
    assert _champ(user, "texte-info-notes-client").text == "Encore besoin dans 1 mois"
    assert colonne_notes_client in list(_champ(user, "texte-info-notes-client").ancestors())
    assert colonne_notes_resa in list(notes_resa.ancestors())

    telephone_resa.set_value("06 11 22 33 44")
    user.find(marker="telephone-reservation").trigger("blur")
    email_resa.set_value("resa@example.com")
    user.find(marker="email-reservation").trigger("blur")
    notes_client.set_value("Préfère étage calme")
    user.find(marker="notes-client").trigger("blur")
    for _ in range(40):
        fiche = fiche_sejour(reservation_id)
        resa = fiche["reservation"]
        if (
            resa["telephone_occupant"] == "06 11 22 33 44"
            and resa["email_occupant"] == "resa@example.com"
            and fiche["client"]["notes_client"] == "Préfère étage calme"
        ):
            break
        await asyncio.sleep(0.05)
    fiche = fiche_sejour(reservation_id)
    resa = fiche["reservation"]
    assert resa["telephone_occupant"] == "06 11 22 33 44"
    assert resa["email_occupant"] == "resa@example.com"
    assert fiche["client"]["notes_client"] == "Préfère étage calme"
    assert _champ(user, "onglet-notes")._props.get("alert") == "accent"

    # Onglets du bas : Séjours, Consommations, Règlements, Facturation avec icônes
    onglets_bas = _champ(user, "onglets-fiche")
    tabs_bas = list(onglets_bas.default_slot.children)
    assert [(tab._props["name"], tab._props["label"], tab._props.get("icon")) for tab in tabs_bas] == [
        ("reservations", "Séjours (1)", "bed"),
        ("consommations", "Consommations (0)", "room_service"),
        ("reglements", "Règlements (0)", "payments"),
        ("facturation", "Facturation", "receipt_long"),
    ]
    user.find(marker="onglet-facturation").click()
    assert onglets_bas.value == "facturation"

    # Liste des factures et notes de facturation dans l'onglet Facturation du bas
    liste_factures = _champ(user, "liste-factures-reservation")
    zone_facturation = _champ(user, "facturation-reservation")
    panneau_facturation = zone_facturation.parent_slot.parent
    assert liste_factures.parent_slot.parent.parent_slot.parent is panneau_facturation

    zone_facturation.set_value("Facturer entreprise")
    user.find(marker="facturation-reservation").trigger("blur")
    for _ in range(40):
        if fiche_sejour(reservation_id)["reservation"]["facturation"] == "Facturer entreprise":
            break
        await asyncio.sleep(0.05)
    assert fiche_sejour(reservation_id)["reservation"]["facturation"] == "Facturer entreprise"
    assert _champ(user, "onglet-facturation")._props.get("alert") == "accent"

    # Empilement smartphone : Fiche client -> Info/Notes/Échanges -> Séjours/Consommations/Règlements
    carte_fiche = carte_client.parent_slot.parent.parent_slot.parent.parent_slot.parent
    grille_haute = carte_client.parent_slot.parent.parent_slot.parent
    assert "fiche-grille-haute" in grille_haute._classes
    enfants_haute = list(grille_haute.default_slot.children)
    assert len(enfants_haute) == 2
    assert "fiche-col-client" in enfants_haute[0]._classes
    assert "fiche-col-onglets" in enfants_haute[1]._classes
    bloc_bas = onglets_bas.parent_slot.parent
    enfants_carte_fiche = list(carte_fiche.default_slot.children)
    assert enfants_carte_fiche.index(grille_haute) < enfants_carte_fiche.index(bloc_bas)


async def test_style_du_statut_selon_sa_valeur(user: User) -> None:
    await _ouvrir_session(user, "style-statut@hotel-panorama.fr")
    reservation_id = _reservation_de_la_capture()

    await user.open(url_reservation(reservation_id))
    titre = _champ(user, "titre-reservation")
    select_statut = _champ(user, "statut-reservation")
    ligne_entete = titre.parent_slot.parent
    assert ligne_entete in list(select_statut.ancestors())
    await user.should_not_see(marker="badge-statut")

    # Confirmé : rouge pour attirer l'attention du réceptionniste
    assert select_statut._props.get("bg-color") == "negative"
    assert select_statut._props.get("color") == "negative"

    # En cours : vert
    select_statut.set_value(StatutReservation.en_cours.value)
    assert select_statut._props.get("bg-color") == "positive-soft"
    assert select_statut._props.get("color") == "positive"

    # Parti / Option Devis : normal
    for statut in (StatutReservation.parti.value, StatutReservation.option_devis.value):
        select_statut.set_value(statut)
        assert "bg-color" not in select_statut._props
        assert "color" not in select_statut._props

    # Annulation -> le sélecteur laisse place au badge Annulée dans l'en-tête
    user.find("Annuler la réservation").click()
    user.find(kind=ui.button, content="Annuler la réservation").click()
    await user.should_see("Réservation annulée", retries=20)
    await user.should_not_see(marker="statut-reservation")
    badge_statut = _champ(user, "badge-statut")
    assert badge_statut.text == "Annulée"
    assert badge_statut._props.get("color") == "negative-soft"
    assert ligne_entete in list(badge_statut.ancestors())

    # Reprise -> le sélecteur Confirmé réapparaît en rouge
    user.find("Reprendre").click()
    await user.should_see("Réservation reprise", retries=20)
    await user.should_not_see(marker="badge-statut")
    select_reprise = _champ(user, "statut-reservation")
    assert select_reprise.value == StatutReservation.confirmee.value
    assert select_reprise._props.get("bg-color") == "negative"
    assert select_reprise._props.get("color") == "negative"


async def test_ajouter_une_ligne_s_inscrit_dans_le_tableau(user: User) -> None:
    reservation_id = _reservation_de_la_capture()
    type_chambre_id = _type_single_bb()
    chambre_id = creer_chambre(f"407-{reservation_id}", 2, type_chambre_id=type_chambre_id)
    type_reserve_id = creer_type_chambre("Double réservé")

    await user.open("/login")
    user.find("Email").type(EMAIL)
    user.find("Mot de passe").type(MOT_DE_PASSE)
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)

    await user.open(url_reservation(reservation_id))
    user.find("Ajouter une nouvelle ligne").click()
    await user.should_not_see("Ajouter une nouvelle ligne", retries=20)
    await user.should_see("Enregistrer")
    await user.should_not_see("Nouvelle ligne de séjour")
    bouton = _champ(user, "enregistrer-ajout-sejour")
    actions = bouton.parent_slot
    cellule = actions.parent.parent_slot.parent
    rangee = cellule.parent_slot
    assert "ligne-ouverte" in rangee.parent.classes
    assert rangee.children[-1] is cellule
    assert actions.children[-1] is bouton

    _champ(user, "chambre-ajout").set_value(chambre_id)
    type_sejour = _champ(user, "type-sejour-ajout")
    assert type_sejour.value == type_chambre_id
    type_sejour.set_value(type_reserve_id)
    user.find(marker="enregistrer-ajout-sejour").click()
    await user.should_see("Séjours (2)", retries=20)
    await user.should_see("Double réservé", retries=20)
    ligne = next(ligne for ligne in fiche_sejour(reservation_id)["lignes"] if ligne["chambre_id"] == chambre_id)
    assert ligne["type_chambre_id"] == type_reserve_id

    autre_type_id = creer_type_chambre("Suite attribuée")
    autre_chambre_id = creer_chambre(f"408-{reservation_id}", 3, type_chambre_id=autre_type_id)
    user.find(marker=f"ligne-sejour-{ligne['id']}").click()
    await user.should_see(f"Ligne de séjour · chambre 407-{reservation_id}", retries=20)
    assert _champ(user, "type-sejour-modification").value == type_reserve_id
    _champ(user, "chambre-dialogue-ligne").set_value(autre_chambre_id)
    user.find(marker="enregistrer-ligne").click()
    await user.should_see("Ligne modifiée", retries=30)
    ligne_affichee = _champ(user, f"ligne-sejour-{ligne['id']}")
    libelles = [element.text for element in ligne_affichee.descendants() if isinstance(element, ui.label)]
    assert libelles[:2] == ["Double réservé", f"408-{reservation_id}"]


async def test_prix_total_editable_dans_le_dialogue_de_sejour(user: User) -> None:
    await _ouvrir_session(user, "prix-total-dialogue@hotel-panorama.fr")
    reservation_id = creer_reservation(creer_client("MARTIN TOTAL", pays="France"))
    chambre_id = creer_chambre(f"410-{reservation_id}", 1, type_chambre_id=_type_single_bb())
    sejour_id = ajouter_sejour(
        reservation_id,
        chambre_id,
        date(2026, 6, 10),
        date(2026, 6, 12),
        prix_nuit_centimes=6882,
    )

    await user.open(url_reservation(reservation_id))
    user.find(marker=f"ligne-sejour-{sejour_id}").click()
    await user.should_see(f"Ligne de séjour · chambre 410-{reservation_id}", retries=20)

    arrivee = _champ(user, "arrivee-ligne")
    depart = _champ(user, "depart-ligne")
    prix_nuit = _champ(user, "prix-nuit-ligne")
    prix_total = _champ(user, "prix-total-ligne")

    assert prix_nuit.value == 68.82
    assert prix_total.value == 137.64

    # Modifier le prix par nuit met à jour le prix total selon le nombre de nuits.
    prix_nuit.set_value(75)
    assert prix_total.value == 150.0

    # Modifier la date de départ met à jour le prix total en conservant le prix par nuit.
    depart.set_value("13/06/2026")
    assert prix_nuit.value == 75
    assert prix_total.value == 225.0

    # Modifier le prix total calcule et arrondit le prix par nuit ; au blur le total reflète l'arrondi.
    prix_total.set_value(200)
    assert prix_nuit.value == 66.67
    assert prix_total.value == 200
    user.find(marker="prix-total-ligne").trigger("blur")
    assert prix_total.value == 200.01
    assert prix_nuit.value == 66.67

    prix_total.set_value(100)
    assert prix_nuit.value == 33.33

    # Modifier la date d'arrivée met à jour le prix total.
    arrivee.set_value("11/06/2026")
    assert prix_nuit.value == 33.33
    assert prix_total.value == 66.66

    # Une période invalide désactive le prix total sans effacer le prix par nuit.
    depart.set_value("10/06/2026")
    assert prix_total.enabled is False
    assert prix_total.value is None
    assert prix_nuit.value == 33.33

    depart.set_value("14/06/2026")
    assert prix_total.enabled is True
    assert prix_total.value == 99.99

    prix_total.set_value(200)
    assert prix_nuit.value == 66.67
    user.find(marker="enregistrer-ligne").click()
    await user.should_see("Ligne modifiée", retries=20)
    [ligne] = fiche_sejour(reservation_id)["lignes"]
    assert (ligne["nuits"], ligne["prix_nuit_centimes"], ligne["montant"]) == (3, 6667, 20001)


async def test_prix_total_editable_a_l_ajout_d_une_ligne_de_sejour(user: User) -> None:
    await _ouvrir_session(user, "prix-total-ajout@hotel-panorama.fr")
    reservation_id = creer_reservation()
    chambre_id = creer_chambre(f"411-{reservation_id}", 1, type_chambre_id=_type_single_bb())

    await user.open(url_reservation(reservation_id))
    user.find("Ajouter une nouvelle ligne").click()
    await user.should_see(marker="chambre-ajout")

    _champ(user, "chambre-ajout").set_value(chambre_id)
    arrivee = _champ(user, "arrivee-ajout-sejour")
    depart = _champ(user, "depart-ajout-sejour")
    prix_nuit = _champ(user, "prix-nuit-ajout-sejour")
    prix_total = _champ(user, "prix-total-ajout-sejour")

    arrivee.set_value("10/06/2026")
    depart.set_value("13/06/2026")

    # Modifier le prix par nuit met à jour le prix total.
    prix_nuit.set_value(50)
    assert prix_total.value == 150.0

    # Modifier le prix total met à jour et arrondit le prix par nuit.
    prix_total.set_value(200)
    assert prix_nuit.value == 66.67
    user.find(marker="prix-total-ajout-sejour").trigger("blur")
    assert prix_total.value == 200.01

    # Modifier la date de départ met à jour le prix total.
    depart.set_value("15/06/2026")
    assert prix_nuit.value == 66.67
    assert prix_total.value == 333.35

    # Avancer l'arrivée au-delà du départ ajuste le départ à +1 nuit et met à jour le prix total.
    arrivee.set_value("16/06/2026")
    assert depart.value == "17/06/2026"
    assert prix_total.value == 66.67

    arrivee.set_value("10/06/2026")
    depart.set_value("13/06/2026")
    prix_total.set_value(100)
    assert prix_nuit.value == 33.33

    user.find(marker="enregistrer-ajout-sejour").click()
    await user.should_see("Ligne ajoutée", retries=20)
    [ligne] = fiche_sejour(reservation_id)["lignes"]
    assert (ligne["nuits"], ligne["prix_nuit_centimes"], ligne["montant"]) == (3, 3333, 9999)


async def test_enregistrer_la_ligne_en_saisie_et_auto_enregistrer_la_fiche(user: User) -> None:
    await _ouvrir_session(user, "enregistrer-ligne-et-fiche@hotel-panorama.fr")
    reservation_id = creer_reservation()
    chambre_id = creer_chambre(f"401-{reservation_id}", 1, type_chambre_id=_type_single_bb())

    await user.open(url_reservation(reservation_id))
    user.find("Ajouter une nouvelle ligne").click()
    await user.should_see(marker="chambre-ajout")
    user.find(marker="partenaire-reservation").type("Direct").trigger("blur")
    user.find(marker="enregistrer-ajout-sejour").click()
    await user.should_see("Choisissez la chambre et les dates d'arrivée et de départ")
    for _ in range(40):
        if fiche_sejour(reservation_id)["reservation"]["partenaire"] == "Direct":
            break
        await asyncio.sleep(0.05)
    assert fiche_sejour(reservation_id)["reservation"]["partenaire"] == "Direct"
    assert fiche_sejour(reservation_id)["lignes"] == []

    _champ(user, "chambre-ajout").set_value(chambre_id)
    user.find(marker="enregistrer-ajout-sejour").click()
    await user.should_see("Ligne ajoutée")
    await user.should_see("Séjours (1)")
    await user.should_not_see(marker="enregistrer-ajout-sejour")
    fiche = fiche_sejour(reservation_id)
    [ligne] = fiche["lignes"]
    assert ligne["chambre_id"] == chambre_id
    assert fiche["reservation"]["partenaire"] == "Direct"


async def _ouvrir_session(user: User, email: str) -> None:
    with get_session() as session:
        try:
            register_user(session, email, "Réception", MOT_DE_PASSE)
        except EmailDejaUtilise:
            pass
    await user.open("/login")
    user.find("Email").type(email)
    user.find("Mot de passe").type(MOT_DE_PASSE)
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)


def _champ(user: User, marker: str):
    return next(iter(user.find(marker=marker).elements))


async def _champ_actif(user: User, marker: str):
    async with asyncio.timeout(3):
        while not (champ := _champ(user, marker)).enabled:
            await asyncio.sleep(0.01)
    return champ


async def _ligne_consommation(
    reservation_id: int, *, prix_unitaire_centimes: int | None = None, jour: date | None = None
) -> dict:
    for _ in range(40):
        ligne = fiche_sejour(reservation_id)["consommations"][0]
        moment = ligne["date"]
        affiche = (moment if moment.tzinfo else moment.replace(tzinfo=UTC)).astimezone().date()
        prix_ok = prix_unitaire_centimes is None or ligne["prix_unitaire_centimes"] == prix_unitaire_centimes
        if prix_ok and (jour is None or affiche == jour):
            return ligne
        await asyncio.sleep(0.05)
    raise AssertionError(fiche_sejour(reservation_id)["consommations"][0])


async def _ligne_reglement(
    reservation_id: int,
    *,
    mode: ModeReglement | None = None,
    montant_centimes: int | None = None,
    jour: date | None = None,
) -> dict:
    for _ in range(40):
        ligne = fiche_sejour(reservation_id)["reglements"][0]
        moment = ligne["date"]
        affiche = (moment if moment.tzinfo else moment.replace(tzinfo=UTC)).astimezone().date()
        mode_ok = mode is None or ligne["mode"] == mode
        montant_ok = montant_centimes is None or ligne["montant_centimes"] == montant_centimes
        if mode_ok and montant_ok and (jour is None or affiche == jour):
            return ligne
        await asyncio.sleep(0.05)
    raise AssertionError(fiche_sejour(reservation_id)["reglements"][0])


async def test_nouvelle_reservation_sans_client_desactive_les_champs_contacts(user: User) -> None:
    await _ouvrir_session(user, "passage-menu@hotel-panorama.fr")
    user.find("Nouvelle réservation").click()
    await user.should_see("Fiche séjour", retries=30)
    await user.should_see("Aucun client")
    await user.should_see("Aucune fiche client rattachée.")
    await user.should_see(marker="client-vide")
    await user.should_see(marker="lier-client")
    for marque in ("nom-client", "pays-client", "telephone-client", "email-client", "adresse-client", "delier-client"):
        await user.should_not_see(marker=marque)
    assert _champ(user, "notes-client").enabled is False
    assert _champ(user, "telephone-reservation").enabled is True
    assert _champ(user, "email-reservation").enabled is True

    await user.open("/reservations")
    await user.should_not_see("Ajoutez un client avant de créer une réservation.")
    user.find(marker="creer-reservation").click()
    await user.should_see("Fiche séjour", retries=30)
    await user.should_see(marker="client-vide")
    await user.should_see(marker="lier-client")
    await user.should_not_see(marker="nom-client")
    assert _champ(user, "notes-client").enabled is False


async def test_delier_client_avec_confirmation(user: User) -> None:
    await _ouvrir_session(user, "delier-client@hotel-panorama.fr")
    client_id = creer_client("MOREAU DELIER", pays="France", telephone="0601020304", email="moreau@hotel.fr")
    reservation_id = creer_reservation(client_id)

    await user.open(url_reservation(reservation_id))
    assert _champ(user, "delier-client").enabled is True
    await user.should_not_see(marker="changer-client")
    assert _champ(user, "nom-client").value == "MOREAU DELIER"

    # Annulation dans la fenêtre de confirmation -> rien ne change
    user.find(marker="delier-client").click()
    await user.should_see("Délier le client ?", retries=10)
    with user.scope(kind=ui.dialog, marker="confirmation-delier-client") as dialogue:
        assert dialogue.value
        user.find(kind=ui.button, content="Retour").click()
    assert fiche_sejour(reservation_id)["client"]["id"] == client_id

    # Confirmation -> client délié, bloc client vide affiché, notes client désactivées, fiche client conservée
    user.find(marker="delier-client").click()
    await user.should_see("Délier le client ?", retries=10)
    with user.scope(kind=ui.dialog, marker="confirmation-delier-client") as dialogue:
        assert dialogue.value
        user.find(kind=ui.button, content="Délier").click()
    await user.should_see("Client délié", retries=20)

    assert fiche_sejour(reservation_id)["client"]["id"] is None
    await user.should_see(marker="client-vide")
    await user.should_see(marker="lier-client")
    await user.should_not_see(marker="nom-client")
    await user.should_not_see(marker="delier-client")
    assert _champ(user, "notes-client").value == ""
    assert _champ(user, "notes-client").enabled is False
    assert any(client["id"] == client_id for client in lister_clients())


async def test_selection_charge_les_coordonnees_et_enregistre_immediatement(user: User) -> None:
    await _ouvrir_session(user, "selection-client@hotel-panorama.fr")
    ancien = creer_client("LE CLOEREC", pays="France", telephone="0102030405")
    martin = creer_client(
        "ZÉPHYRIN",
        telephone="0611223344",
        email="zephyrin@hotel.fr",
        pays="Espagne",
        adresse="2 rue des Pins",
        notes="Calme",
    )
    reservation_id = creer_reservation(ancien)
    chambre_id = creer_chambre(f"406-{reservation_id}", 1, type_chambre_id=_type_single_bb())
    ajouter_sejour(reservation_id, chambre_id, date.today(), date.today() + timedelta(days=2))

    await user.open(url_reservation(reservation_id))
    await user.should_see("LE CLOEREC")
    await user.should_see(f"406-{reservation_id}")
    user.find(marker="partenaire-reservation").type("Expedia")
    user.find(marker="occupant-reservation").type("Bénédicte")
    user.find(marker="loupe-occupant").click()
    _champ(user, "recherche-client").set_value("zephyrin")
    await user.should_see("ZÉPHYRIN - 0611223344 - zephyrin@hotel.fr", retries=20)
    user.find(marker=f"resultat-client-{martin}").click()

    for _ in range(40):
        if fiche_sejour(reservation_id)["client"]["id"] == martin:
            break
        await asyncio.sleep(0.05)

    assert _champ(user, "nom-client").value == "ZÉPHYRIN"
    assert _champ(user, "pays-client").value == "Espagne"
    assert _champ(user, "telephone-client").value == "0611223344"
    assert _champ(user, "telephone-client").enabled is True
    assert _champ(user, "email-client").value == "zephyrin@hotel.fr"
    assert _champ(user, "adresse-client").value == "2 rue des Pins"
    assert _champ(user, "notes-client").value == "Calme"
    assert _champ(user, "partenaire-reservation").value == "Expedia"
    assert _champ(user, "occupant-reservation").value == "Bénédicte"
    await user.should_see(f"406-{reservation_id}")

    fiche = fiche_sejour(reservation_id)
    assert fiche["client"]["id"] == martin
    assert fiche["client"]["telephone"] == "0611223344"
    assert fiche["client"]["notes_client"] == "Calme"
    assert fiche["reservation"]["partenaire"] == "Expedia"
    assert fiche["reservation"]["nom_occupant"] == "Bénédicte"
    assert fiche["lignes"][0]["chambre_nom"] == f"406-{reservation_id}"
    assert next(client["telephone"] for client in lister_clients() if client["id"] == ancien) == "0102030405"


async def test_retour_planning_purge_les_modifications_sans_dialogue_d_abandon(user: User) -> None:
    await _ouvrir_session(user, "retour-planning@hotel-panorama.fr")
    ancien = creer_client("LE CLOEREC", pays="France")
    martin = creer_client("ZÉPHYRIN RETOUR", telephone="0699001122")
    reservation_id = creer_reservation(ancien)

    await user.open(url_reservation(reservation_id))
    await user.should_see("LE CLOEREC")
    user.find(marker="loupe-occupant").click()
    user.find(marker="recherche-client").type("retour")
    await user.should_see("0699001122", retries=20)
    user.find(marker=f"resultat-client-{martin}").click()
    for _ in range(40):
        if fiche_sejour(reservation_id)["client"]["id"] == martin:
            break
        await asyncio.sleep(0.05)
    assert _champ(user, "nom-client").value == "ZÉPHYRIN RETOUR"

    user.find(marker="partenaire-reservation").type("Booking.com")
    user.find(marker="retour-planning").click()
    await user.should_see("Aujourd'hui", retries=30)

    fiche = fiche_sejour(reservation_id)
    assert fiche["client"]["id"] == martin
    assert fiche["reservation"]["partenaire"] == "Booking.com"


async def test_plus_cree_et_rattache_le_client_tout_de_suite(user: User) -> None:
    await _ouvrir_session(user, "plus-client@hotel-panorama.fr")
    ancien = creer_client("LE CLOEREC", pays="France")
    reservation_id = creer_reservation(ancien)

    await user.open(url_reservation(reservation_id))
    await user.should_see("LE CLOEREC")
    user.find(marker="partenaire-reservation").type("Direct")
    user.find(marker="loupe-occupant").click()
    assert _champ(user, "creer-client").enabled is False
    user.find(marker="recherche-client").type("DURAND PLUS")
    await user.should_see("Aucun client ne correspond", retries=20)
    assert _champ(user, "creer-client").enabled is True
    user.find(marker="creer-client").click()
    await user.should_see("Client créé", retries=20)
    for _ in range(40):
        if fiche_sejour(reservation_id)["client"]["nom"] == "DURAND PLUS":
            break
        await asyncio.sleep(0.05)

    assert _champ(user, "nom-client").value == "DURAND PLUS"
    assert _champ(user, "telephone-client").enabled is True
    assert _champ(user, "telephone-client").value == ""
    assert _champ(user, "partenaire-reservation").value == "Direct"

    user.find(marker="telephone-client").type("0677889900").trigger("blur")
    for _ in range(40):
        if fiche_sejour(reservation_id)["client"]["telephone"] == "0677889900":
            break
        await asyncio.sleep(0.05)

    cree = next(client for client in lister_clients() if client["nom"] == "DURAND PLUS")
    fiche = fiche_sejour(reservation_id)
    assert fiche["client"]["id"] == cree["id"]
    assert fiche["client"]["telephone"] == "0677889900"
    assert fiche["reservation"]["partenaire"] == "Direct"


async def test_la_loupe_pre_remplit_la_recherche_avec_l_occupant(user: User) -> None:
    await _ouvrir_session(user, "loupe-occupant@hotel-panorama.fr")
    connu = creer_client("ZÉPHYRIN LOUPE", telephone="0610101010")
    ancien = creer_client("LE CLOEREC")
    reservation_id = creer_reservation(ancien)

    await user.open(url_reservation(reservation_id))
    await user.should_see("LE CLOEREC")
    user.find(marker="loupe-occupant").click()
    assert not (_champ(user, "recherche-client").value or "").strip()
    assert _champ(user, "creer-client").enabled is False
    await user.should_see(f"resultat-client-{connu}", retries=20)

    user.find(marker="occupant-reservation").type("  ZÉPHYRIN LOUPE  ")
    user.find(marker="loupe-occupant").click()
    assert _champ(user, "recherche-client").value == "ZÉPHYRIN LOUPE"
    assert _champ(user, "occupant-reservation").value == "  ZÉPHYRIN LOUPE  "
    await user.should_see("0610101010", retries=20)
    await user.should_not_see(f"resultat-client-{ancien}", retries=20)
    user.find(marker="loupe-occupant").click()
    assert _champ(user, "recherche-client").value == "ZÉPHYRIN LOUPE"
    await user.should_see(f"resultat-client-{connu}", retries=20)

    # Le badge identifiant du client reste cliquable sans bouton changer-client.
    assert _champ(user, "client-sejour-id").text == f"n° {ancien}"
    await user.should_not_see(marker="changer-client")
    user.find(marker="client-sejour-id").click()
    assert _champ(user, "recherche-client").value == "ZÉPHYRIN LOUPE"


async def test_la_loupe_propose_par_nom_proche_telephone_et_email_format_tiret(user: User) -> None:
    await _ouvrir_session(user, "loupe-suggestions@hotel-panorama.fr")
    par_nom = creer_client("Jean-Pierre Martin", telephone="0600000001", email="jpm@hotel.fr")
    par_tel = creer_client("Société ACME", telephone="06 77 88 99 00", email="contact@acme.fr")
    par_email = creer_client("Marie Bernard", telephone="0600000002", email="resa.pro@hotel.fr")
    eloigne = creer_client("Jean-Pierre Moreau", telephone="0600000003", email="moreau@hotel.fr")
    reservation_id = creer_reservation()

    await user.open(url_reservation(reservation_id))
    _champ(user, "occupant-reservation").set_value("Jean-Pierre Martine")
    _champ(user, "telephone-reservation").set_value("+33 6 77 88 99 00")
    _champ(user, "email-reservation").set_value("RESA.PRO@hotel.fr")

    user.find(marker="loupe-occupant").click()
    await user.should_see("Jean-Pierre Martin - 0600000001 - jpm@hotel.fr", retries=20)
    await user.should_see("Société ACME - 06 77 88 99 00 - contact@acme.fr", retries=20)
    await user.should_see("Marie Bernard - 0600000002 - resa.pro@hotel.fr", retries=20)
    await user.should_see(marker=f"resultat-client-{par_nom}")
    await user.should_see(marker=f"resultat-client-{par_tel}")
    await user.should_see(marker=f"resultat-client-{par_email}")
    await user.should_not_see(marker=f"resultat-client-{eloigne}")


async def test_ajouter_un_produit_utilise_une_unite_et_le_prix_du_catalogue(user: User) -> None:
    await _ouvrir_session(user, "vente-produit@hotel-panorama.fr")
    cafe = creer_produit("Café vente", 250)
    the = creer_produit("Thé vente", 300)
    reservation_id = creer_reservation()

    await user.open(url_reservation(reservation_id))
    await user.should_see("Fiche séjour")
    user.find(marker="ajouter-consommation").click()
    await user.should_see("Choisissez un produit")

    select = _champ(user, "produit-consommation")
    await user.should_not_see(marker="prix-consommation")
    await user.should_not_see(marker="quantite-consommation")
    assert {cafe, the} <= set(select.options)
    select.set_value(cafe)

    sirop = creer_produit("Sirop vente", 500)
    _champ(user, "onglets-fiche").set_value("consommations")
    for _ in range(40):
        if sirop in select.options:
            break
        await asyncio.sleep(0.05)
    assert sirop in select.options
    assert select.value == cafe
    modifier_produit(cafe, "Café vente", 275)

    user.find(marker="ajouter-consommation").click()
    await user.should_see("Consommation ajoutée")
    [ligne] = fiche_sejour(reservation_id)["consommations"]
    assert (ligne["libelle"], ligne["quantite"], ligne["prix_unitaire_centimes"]) == ("Café vente", 1, 275)
    assert _champ(user, "produit-consommation").value is None


async def test_un_produit_desactive_avant_validation_est_refuse(user: User) -> None:
    await _ouvrir_session(user, "vente-retiree@hotel-panorama.fr")
    cafe = creer_produit("Café retiré", 250)
    reservation_id = creer_reservation()

    await user.open(url_reservation(reservation_id))
    await user.should_see("Fiche séjour")
    select = _champ(user, "produit-consommation")
    select.set_value(cafe)
    definir_produit_actif(cafe, False)
    user.find(marker="ajouter-consommation").click()
    await user.should_see("n'est plus en vente")

    assert fiche_sejour(reservation_id)["consommations"] == []
    assert select.value is None
    assert cafe not in select.options


async def test_une_consommation_se_modifie_dans_la_ligne(user: User, monkeypatch: pytest.MonkeyPatch) -> None:
    notifier = ui.notify
    erreurs: list[Exception] = []

    def verifier_notify(message: str, **kwargs) -> None:
        try:
            _ = ui.context.client
        except RuntimeError as erreur:
            erreurs.append(erreur)
        notifier(message, **kwargs)

    monkeypatch.setattr(ui, "notify", verifier_notify)

    await _ouvrir_session(user, "ligne-consommation@hotel-panorama.fr")
    cafe = creer_produit("Café ligne", 250)
    reservation_id = creer_reservation()

    await user.open(url_reservation(reservation_id))
    await user.should_see("Fiche séjour")
    _champ(user, "produit-consommation").set_value(cafe)
    user.find(marker="ajouter-consommation").click()
    await user.should_see("Consommation ajoutée")
    identifiant = fiche_sejour(reservation_id)["consommations"][0]["id"]

    _champ(user, f"quantite-ligne-{identifiant}").set_value(4)
    user.find(marker=f"quantite-ligne-{identifiant}").trigger("blur")
    await user.should_see("Consommation modifiée")
    assert fiche_sejour(reservation_id)["consommations"][0]["quantite"] == 4
    await user.should_see("10,00")

    prix_ligne = await _champ_actif(user, f"prix-ligne-{identifiant}")
    assert "sans-fleches" in prix_ligne._classes
    assert prix_ligne._props.get("step") == "any"
    prix_ligne.set_value(1.5)
    user.find(marker=f"prix-ligne-{identifiant}").trigger("blur")
    ligne = await _ligne_consommation(reservation_id, prix_unitaire_centimes=150)
    assert (ligne["quantite"], ligne["prix_unitaire_centimes"], ligne["montant"]) == (4, 150, 600)

    date_ligne = await _champ_actif(user, f"date-ligne-{identifiant}")
    assert not any(isinstance(element, (ui.button, ui.icon)) for element in date_ligne.descendants())
    menu_date = _champ(user, f"menu-date-ligne-{identifiant}")
    assert menu_date.value is False
    user.find(marker=f"date-ligne-{identifiant}").click()
    assert menu_date.value is True

    _champ(user, f"calendrier-ligne-{identifiant}").set_value("05/01/2026")
    assert menu_date.value is False
    ligne = await _ligne_consommation(reservation_id, jour=date(2026, 1, 5))
    moment = ligne["date"]
    jour_affiche = (moment if moment.tzinfo else moment.replace(tzinfo=UTC)).astimezone().date()
    assert jour_affiche == date(2026, 1, 5)
    assert (ligne["libelle"], ligne["quantite"], ligne["prix_unitaire_centimes"]) == ("Café ligne", 4, 150)
    assert next(produit.prix_unitaire_centimes for produit in lister_produits() if produit.id == cafe) == 250

    await _champ_actif(user, f"quantite-ligne-{identifiant}")
    user.find(marker=f"quantite-ligne-{identifiant}").clear().trigger("blur")
    await user.should_see("La quantité doit être un entier supérieur à 0")
    assert fiche_sejour(reservation_id)["consommations"][0]["quantite"] == 4
    assert erreurs == []
    assert user.notify.messages.count("Consommation modifiée") == 3


async def test_produit_et_consommation_a_prix_negatif_sur_fiche_ui(user: User) -> None:
    await _ouvrir_session(user, "produit-negatif-fiche@hotel-panorama.fr")
    remise = creer_produit("Remise séjour", -1500)
    cafe = creer_produit("Café négatif", 250)
    reservation_id = creer_reservation()

    await user.open(url_reservation(reservation_id))
    await user.should_see("Fiche séjour")

    select = _champ(user, "produit-consommation")
    select.set_value(remise)
    user.find(marker="ajouter-consommation").click()
    await user.should_see("Consommation ajoutée")

    [ligne_remise] = fiche_sejour(reservation_id)["consommations"]
    assert (ligne_remise["libelle"], ligne_remise["prix_unitaire_centimes"], ligne_remise["montant"]) == (
        "Remise séjour",
        -1500,
        -1500,
    )
    id_remise = ligne_remise["id"]
    prix_remise = await _champ_actif(user, f"prix-ligne-{id_remise}")
    assert "min" not in prix_remise._props
    prix_remise.set_value(-20.5)
    user.find(marker=f"prix-ligne-{id_remise}").trigger("blur")
    await user.should_see("Consommation modifiée", retries=20)
    ligne_remise = await _ligne_consommation(reservation_id, prix_unitaire_centimes=-2050)
    assert ligne_remise["montant"] == -2050
    await _champ_actif(user, "ajouter-consommation")

    select.set_value(cafe)
    user.find(marker="ajouter-consommation").click()
    for _ in range(40):
        id_cafe = next(
            (c["id"] for c in fiche_sejour(reservation_id)["consommations"] if c["libelle"] == "Café négatif"),
            None,
        )
        if id_cafe is not None:
            break
        await asyncio.sleep(0.05)
    else:
        raise AssertionError(fiche_sejour(reservation_id)["consommations"])

    await user.should_see(marker=f"prix-ligne-{id_cafe}", retries=20)
    prix_cafe = await _champ_actif(user, f"prix-ligne-{id_cafe}")
    assert "min" not in prix_cafe._props
    prix_cafe.set_value(-3.25)
    user.find(marker=f"prix-ligne-{id_cafe}").trigger("blur")
    for _ in range(40):
        fiche = fiche_sejour(reservation_id)
        cible = next(c for c in fiche["consommations"] if c["id"] == id_cafe)
        if cible["prix_unitaire_centimes"] == -325:
            break
        await asyncio.sleep(0.05)
    else:
        raise AssertionError(fiche_sejour(reservation_id)["consommations"])
    assert fiche_sejour(reservation_id)["totaux"].consommations == -2375


async def test_supprimer_une_consommation_actualise_la_fiche(user: User) -> None:
    await _ouvrir_session(user, "suppression-consommation@hotel-panorama.fr")
    reservation_id = creer_reservation()
    cafe = ajouter_consommation(reservation_id, "Café à retirer", 2, 250)
    the = ajouter_consommation(reservation_id, "Thé à conserver", 1, 300)

    await user.open(url_reservation(reservation_id))
    user.find("Consommations (2)").click()
    bouton = f"supprimer-consommation-{cafe}"
    user.find(marker=bouton).click()
    confirmation = "confirmation-suppression-consommation"
    with user.scope(kind=ui.dialog, marker=confirmation) as dialogue:
        assert dialogue.value
        await user.should_see("Supprimer cette consommation ?")
        user.find(kind=ui.button, content="Retour").click()
        assert not dialogue.value
    assert {ligne["id"] for ligne in fiche_sejour(reservation_id)["consommations"]} == {cafe, the}

    user.find(marker=bouton).click()
    with user.scope(kind=ui.dialog, marker=confirmation) as dialogue:
        assert dialogue.value
        user.find(kind=ui.button, content="Supprimer").click()
    await user.should_see("Consommation supprimée", retries=20)
    await user.should_see("Consommations (1)")
    await user.should_not_see(marker=f"ligne-consommation-{cafe}")
    await user.should_see(marker=f"ligne-consommation-{the}")

    fiche = fiche_sejour(reservation_id)
    assert [ligne["id"] for ligne in fiche["consommations"]] == [the]
    assert fiche["totaux"].solde == 300
    assert fiche["historique"][0]["description"] == "Consommation supprimée : 2 × Café à retirer (5,00\u00a0€)"


async def test_un_reglement_se_modifie_dans_la_ligne(user: User, monkeypatch: pytest.MonkeyPatch) -> None:
    notifier = ui.notify
    erreurs: list[Exception] = []

    def verifier_notify(message: str, **kwargs) -> None:
        try:
            _ = ui.context.client
        except RuntimeError as erreur:
            erreurs.append(erreur)
        notifier(message, **kwargs)

    monkeypatch.setattr(ui, "notify", verifier_notify)

    await _ouvrir_session(user, "ligne-reglement@hotel-panorama.fr")
    reservation_id = creer_reservation()

    await user.open(url_reservation(reservation_id))
    await user.should_see("Fiche séjour")
    _champ(user, "montant-reglement").set_value(50)
    user.find(marker="ajouter-reglement").click()
    await user.should_see("Règlement enregistré")
    identifiant = fiche_sejour(reservation_id)["reglements"][0]["id"]

    _champ(user, f"mode-reglement-{identifiant}").set_value(ModeReglement.virement.value)
    ligne = await _ligne_reglement(reservation_id, mode=ModeReglement.virement)
    assert (ligne["mode"], ligne["montant_centimes"]) == (ModeReglement.virement, 5000)

    montant_ligne = await _champ_actif(user, f"montant-reglement-{identifiant}")
    assert "sans-fleches" in montant_ligne._classes
    assert montant_ligne._props.get("step") == "any"
    montant_ligne.set_value(75.5)
    user.find(marker=f"montant-reglement-{identifiant}").trigger("blur")
    ligne = await _ligne_reglement(reservation_id, montant_centimes=7550)
    assert (ligne["mode"], ligne["montant_centimes"]) == (ModeReglement.virement, 7550)

    date_ligne = await _champ_actif(user, f"date-reglement-{identifiant}")
    assert not any(isinstance(element, (ui.button, ui.icon)) for element in date_ligne.descendants())
    menu_date = _champ(user, f"menu-date-reglement-{identifiant}")
    assert menu_date.value is False
    user.find(marker=f"date-reglement-{identifiant}").click()
    assert menu_date.value is True

    _champ(user, f"calendrier-reglement-{identifiant}").set_value("05/01/2026")
    assert menu_date.value is False
    ligne = await _ligne_reglement(reservation_id, jour=date(2026, 1, 5))
    moment = ligne["date"]
    jour_affiche = (moment if moment.tzinfo else moment.replace(tzinfo=UTC)).astimezone().date()
    assert jour_affiche == date(2026, 1, 5)
    assert (ligne["mode"], ligne["montant_centimes"]) == (ModeReglement.virement, 7550)

    await _champ_actif(user, f"montant-reglement-{identifiant}")
    user.find(marker=f"montant-reglement-{identifiant}").clear().trigger("blur")
    await user.should_see("Indiquez un montant")
    assert fiche_sejour(reservation_id)["reglements"][0]["montant_centimes"] == 7550
    assert erreurs == []
    assert user.notify.messages.count("Règlement modifié") == 3


async def test_reglement_negatif_a_la_creation_et_a_la_modification_ui(user: User) -> None:
    await _ouvrir_session(user, "reglement-negatif@hotel-panorama.fr")
    reservation_id = creer_reservation()

    await user.open(url_reservation(reservation_id))
    await user.should_see("Fiche séjour")

    champ_ajout = _champ(user, "montant-reglement")
    assert "min" not in champ_ajout._props

    champ_ajout.set_value(0)
    user.find(marker="ajouter-reglement").click()
    await user.should_see("Indiquez un montant")
    assert fiche_sejour(reservation_id)["reglements"] == []

    champ_ajout.set_value(-25.5)
    user.find(marker="montant-reglement").trigger("blur")
    assert champ_ajout.value == -25.5
    user.find(marker="ajouter-reglement").click()
    await user.should_see("Règlement enregistré")

    [reglement] = fiche_sejour(reservation_id)["reglements"]
    assert reglement["montant_centimes"] == -2550
    identifiant = reglement["id"]

    montant_ligne = _champ(user, f"montant-reglement-{identifiant}")
    assert "min" not in montant_ligne._props
    assert montant_ligne.value == -25.5

    montant_ligne.set_value(-40.25)
    user.find(marker=f"montant-reglement-{identifiant}").trigger("blur")
    ligne = await _ligne_reglement(reservation_id, montant_centimes=-4025)
    assert ligne["montant_centimes"] == -4025
    assert fiche_sejour(reservation_id)["totaux"].regle == -4025

    montant_ligne = _champ(user, f"montant-reglement-{identifiant}")
    montant_ligne.set_value(0)
    user.find(marker=f"montant-reglement-{identifiant}").trigger("blur")
    await user.should_see("Indiquez un montant")
    assert fiche_sejour(reservation_id)["reglements"][0]["montant_centimes"] == -4025


async def test_parametres_affiche_la_taxe_et_reprend_l_ancienne_adresse(user: User) -> None:
    with get_session() as session:
        register_user(session, "parametres@hotel-panorama.fr", "Réception", MOT_DE_PASSE)

    await user.open("/login")
    user.find("Email").type("parametres@hotel-panorama.fr")
    user.find("Mot de passe").type(MOT_DE_PASSE)
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)

    await user.open("/parametres/taxe-sejour")
    await user.should_see("Taxe de séjour")
    await user.should_see("par adulte et par nuit")

    await user.open("/chambres")
    await user.should_see("Gestion des chambres")
    await user.should_see("Types de chambre")

    await user.open("/parametres")
    await user.should_see("Gestion des chambres")
    await user.should_see("Chambres")


async def test_changement_onglet_consommation_vers_reglement_enregistre_sans_recharger(user: User) -> None:
    await _ouvrir_session(user, "conso-vers-reglement@hotel-panorama.fr")
    reservation_id = _reservation_de_la_capture()
    conso_id = ajouter_consommation(reservation_id, "Petit-dej", 2, 900)

    await user.open(url_reservation(reservation_id))
    champ_nom_initial = _champ(user, "nom-client")
    onglets = _champ(user, "onglets-fiche")

    user.find("Consommations (1)").click()
    assert onglets.value == "consommations"

    # Modification de la quantité SANS blur ni Entrée, suivie du clic direct sur Règlements.
    _champ(user, f"quantite-ligne-{conso_id}").set_value(5)
    user.find("Règlements (0)").click()
    assert onglets.value == "reglements"

    for _ in range(60):
        if (
            fiche_sejour(reservation_id)["consommations"][0]["quantite"] == 5
            and _champ(user, "montant-reglement").value == 186.64
        ):
            break
        await asyncio.sleep(0.05)

    fiche = fiche_sejour(reservation_id)
    assert fiche["consommations"][0]["quantite"] == 5
    assert fiche["consommations"][0]["montant"] == 4500
    # 141,64 € (séjour + taxe) + 45,00 € (5 × 9,00 €) = 186,64 €
    assert fiche["totaux"].solde == 18664
    assert _champ(user, "montant-reglement").value == 186.64
    # Aucun rechargement brutal de la fiche : le champ du haut n'a pas été détruit/recréé.
    assert _champ(user, "nom-client") is champ_nom_initial


async def test_auto_save_des_champs_et_retablissement_sur_erreur_de_validation(user: User) -> None:
    await _ouvrir_session(user, "autosave-champs@hotel-panorama.fr")
    client_id = creer_client("DUPONT", pays="France")
    reservation_id = creer_reservation(client_id)

    await user.open(url_reservation(reservation_id))
    await user.should_see("Enregistrement automatique")

    # Nom vidé -> avertissement et rétablissement automatique de la valeur enregistrée.
    _champ(user, "nom-client").set_value("")
    user.find(marker="nom-client").trigger("blur")
    await user.should_see("Le nom du client est obligatoire", retries=20)
    assert _champ(user, "nom-client").value == "DUPONT"
    assert fiche_sejour(reservation_id)["client"]["nom"] == "DUPONT"

    # Changement immédiat du statut sans clic sur un bouton de confirmation.
    _champ(user, "statut-reservation").set_value(StatutReservation.en_cours.value)
    for _ in range(40):
        if fiche_sejour(reservation_id)["reservation"]["statut"] == StatutReservation.en_cours:
            break
        await asyncio.sleep(0.05)
    assert fiche_sejour(reservation_id)["reservation"]["statut"] == StatutReservation.en_cours

    # Saisie dans Notes (ouvert par défaut) puis bascule vers Info -> enregistre automatiquement au changement d'onglet.
    assert _champ(user, "onglets-contacts").value == "notes"
    _champ(user, "notes-reservation").set_value("Arrivée tardive 23h")
    user.find(marker="onglet-info").click()
    assert _champ(user, "onglets-contacts").value == "info"
    for _ in range(40):
        if fiche_sejour(reservation_id)["reservation"]["notes"] == "Arrivée tardive 23h":
            break
        await asyncio.sleep(0.05)
    assert fiche_sejour(reservation_id)["reservation"]["notes"] == "Arrivée tardive 23h"


def _entrees_ctrl_z(user: User) -> list[str]:
    conteneur = _champ(user, "menu-ctrl-z")
    return [
        element.text
        for element in conteneur.descendants()
        if isinstance(element, ui.label) and any(m.startswith("entree-ctrl-z-") for m in element._markers)
    ]


async def test_bouton_ctrl_z_trace_tous_les_cas_en_lecture_seule_et_vit_le_temps_de_la_page(
    user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ma_receptionniste.pages import fiche as page_fiche

    monkeypatch.setattr(page_fiche, "heure_locale", lambda moment: datetime(2026, 12, 1, 10, 5))

    with get_session() as session:
        register_user(session, "qsdf@hotel-panorama.fr", "qsdf", MOT_DE_PASSE)

    await user.open("/login")
    user.find("Email").type("qsdf@hotel-panorama.fr")
    user.find("Mot de passe").type(MOT_DE_PASSE)
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)

    type_base = _type_single_bb()
    type_suite = creer_type_chambre("Suite mer")
    produit_dej = creer_produit("Petit-dej", 900)
    reservation_id = creer_reservation()
    chambre_101 = creer_chambre(f"101-{reservation_id}", 1, type_chambre_id=type_base)
    chambre_102 = creer_chambre(f"102-{reservation_id}", 2, type_chambre_id=type_suite)
    client_a = creer_client("HOMONYME", telephone="0600000001")
    client_b = creer_client("HOMONYME", telephone="0600000002")

    await user.open(url_reservation(reservation_id))
    assert "historyUndo" in page_fiche.RACCOURCIS_FICHE

    # Les boutons Modifications et Modifications Rapides sont placés juste à côté de Planning en haut de la fiche.
    bouton_modifications = _champ(user, "bouton-modifications")
    bouton_ctrl_z = _champ(user, "bouton-ctrl-z")
    bouton_planning = _champ(user, "retour-planning")
    assert bouton_ctrl_z.text == "Modifications Rapides"
    assert bouton_modifications.parent_slot is bouton_ctrl_z.parent_slot
    assert bouton_ctrl_z.parent_slot is bouton_planning.parent_slot
    enfants_entete = list(bouton_ctrl_z.parent_slot.children)
    assert (
        enfants_entete.index(bouton_modifications)
        < enfants_entete.index(bouton_ctrl_z)
        < enfants_entete.index(bouton_planning)
    )
    await user.should_not_see(marker="compteur-ctrl-z")

    menu_ctrl_z = _champ(user, "menu-ctrl-z")
    assert menu_ctrl_z.value is False
    user.find(marker="bouton-ctrl-z").click()
    assert menu_ctrl_z.value is True
    await user.should_see("Lecture seule")
    await user.should_see("Aucune modification dans cette session.")

    # 1. Consommation : Ajout, Quantité (1 -> 5), PU TTC, Date, erreur ignorée, Suppression.
    user.find("Consommations (0)").click()
    _champ(user, "produit-consommation").set_value(produit_dej)
    user.find(marker="ajouter-consommation").click()
    await user.should_see("Consommation ajoutée")
    conso_id = fiche_sejour(reservation_id)["consommations"][0]["id"]

    _champ(user, f"quantite-ligne-{conso_id}").set_value(5)
    user.find(marker=f"quantite-ligne-{conso_id}").trigger("blur")
    await user.should_see("Consommation modifiée")
    assert _entrees_ctrl_z(user)[0] == "qsdf 10:05 - Consommation - Petit-dej - Quantité - 1 -> 5"

    # Une erreur de saisie ne doit pas polluer CTRL Z.
    nb_avant_erreur = len(_entrees_ctrl_z(user))
    user.find(marker=f"quantite-ligne-{conso_id}").clear().trigger("blur")
    await user.should_see("La quantité doit être un entier supérieur à 0")
    assert len(_entrees_ctrl_z(user)) == nb_avant_erreur
    _champ(user, f"quantite-ligne-{conso_id}").set_value(5)

    _champ(user, f"prix-ligne-{conso_id}").set_value(7.5)
    user.find(marker=f"prix-ligne-{conso_id}").trigger("blur")
    await _ligne_consommation(reservation_id, prix_unitaire_centimes=750)
    await _champ_actif(user, f"prix-ligne-{conso_id}")
    assert "qsdf 10:05 - Consommation - Petit-dej - PU TTC - 9,00\u00a0€ -> 7,50\u00a0€" in _entrees_ctrl_z(user)

    user.find(marker=f"supprimer-consommation-{conso_id}").click()
    with user.scope(kind=ui.dialog, marker="confirmation-suppression-consommation"):
        user.find(kind=ui.button, content="Supprimer").click()
    await user.should_see("Consommation supprimée", retries=20)
    assert _entrees_ctrl_z(user)[0].startswith("qsdf 10:05 - Consommation - Petit-dej - Suppression - 5 × ")

    # 2. Séjour : Ajout, Modification (Chambre, Type, Adultes), Récurrente, puis Suppression.
    user.find("Séjours (0)").click()
    user.find("Ajouter une nouvelle ligne").click()
    await user.should_see(marker="chambre-ajout")
    _champ(user, "chambre-ajout").set_value(chambre_101)
    user.find(marker="enregistrer-ajout-sejour").click()
    await user.should_see("Ligne ajoutée", retries=20)
    assert _entrees_ctrl_z(user)[0].startswith(f"qsdf 10:05 - Séjour - Ch. 101-{reservation_id} - Ajout - ")
    sejour_id = fiche_sejour(reservation_id)["lignes"][0]["id"]

    # Dates de consommation sur la chambre ajoutée.
    modifier_produit(produit_dej, "Petit-dej", 900, recurrent=True)
    user.find("Consommations (0)").click()
    _champ(user, "produit-consommation").set_value(produit_dej)
    user.find(marker="ajouter-consommation").click()
    await user.should_see("Consommations (1)")
    suivi_id = fiche_sejour(reservation_id)["consommations"][0]["id"]
    user.find(marker=f"ouvrir-suivi-{suivi_id}").click()
    jour_recurrent = fiche_sejour(reservation_id)["lignes"][0]["date_debut"]
    case_marker = f"case-suivi-{suivi_id}|101-{reservation_id}|{jour_recurrent.isoformat()}"
    await user.should_see(marker=case_marker, retries=20)
    user.find(marker=case_marker).click()
    trace = f"qsdf 10:05 - Récurrente - Petit-dej (Ch. 101-{reservation_id}) - {jour_recurrent:%d/%m} - 1 -> —"
    for _ in range(40):
        if trace in _entrees_ctrl_z(user):
            break
        await asyncio.sleep(0.05)
    assert trace in _entrees_ctrl_z(user)
    user.find(marker=f"supprimer-consommation-{suivi_id}").click()
    with user.scope(kind=ui.dialog, marker="confirmation-suppression-consommation"):
        user.find(kind=ui.button, content="Supprimer").click()
    await user.should_not_see(marker=f"ligne-consommation-{suivi_id}", retries=30)

    # Modification puis suppression du séjour.
    user.find("Séjours (1)").click()
    user.find(marker=f"ligne-sejour-{sejour_id}").click()
    await user.should_see("Ligne de séjour", retries=20)
    _champ(user, "chambre-dialogue-ligne").set_value(chambre_102)
    _champ(user, "type-sejour-modification").set_value(type_suite)
    user.find(marker="enregistrer-ligne").click()
    await user.should_see("Ligne modifiée", retries=20)
    entrees = _entrees_ctrl_z(user)
    assert (
        f"qsdf 10:05 - Séjour - Ch. 101-{reservation_id} - Chambre - 101-{reservation_id} -> 102-{reservation_id}"
        in entrees
    )
    assert f"qsdf 10:05 - Séjour - Ch. 101-{reservation_id} - Type - Single BB -> Suite mer" in entrees

    user.find(marker=f"ligne-sejour-{sejour_id}").click()
    await user.should_see(f"Ligne de séjour · chambre 102-{reservation_id}", retries=20)
    user.find("Supprimer la ligne").click()
    await user.should_see("Confirmer la suppression", retries=20)
    user.find("Confirmer la suppression").click()
    await user.should_see("Ligne supprimée", retries=20)
    assert _entrees_ctrl_z(user)[0].startswith(f"qsdf 10:05 - Séjour - Ch. 102-{reservation_id} - Suppression - ")

    # 3. Règlement : Ajout et modification Mode / Montant.
    user.find("Règlements (0)").click()
    _champ(user, "montant-reglement").set_value(40)
    user.find(marker="ajouter-reglement").click()
    await user.should_see("Règlement enregistré")
    assert "qsdf 10:05 - Règlement - Carte bancaire - Ajout - 40,00\u00a0€" in _entrees_ctrl_z(user)
    regl_id = fiche_sejour(reservation_id)["reglements"][0]["id"]
    _champ(user, f"mode-reglement-{regl_id}").set_value(ModeReglement.virement.value)
    await _ligne_reglement(reservation_id, mode=ModeReglement.virement)
    trace_mode = "qsdf 10:05 - Règlement - Carte bancaire - Mode - Carte bancaire -> Virement"
    for _ in range(40):
        if trace_mode in _entrees_ctrl_z(user):
            break
        await asyncio.sleep(0.05)
    assert trace_mode in _entrees_ctrl_z(user)

    # 4. Client (y compris homonymes), Adresse multiligne compacte, Statut, Journal, Annulation/Reprise.
    user.find(marker="loupe-occupant").click()
    user.find(marker="recherche-client").type("HOMONYME")
    await user.should_see(marker=f"resultat-client-{client_a}", retries=20)
    user.find(marker=f"resultat-client-{client_a}").click()
    for _ in range(40):
        if fiche_sejour(reservation_id)["client"]["id"] == client_a:
            break
        await asyncio.sleep(0.05)
    trace_client_a = "qsdf 10:05 - Client - Fiche - Aucun client -> HOMONYME"
    for _ in range(40):
        if trace_client_a in _entrees_ctrl_z(user):
            break
        await asyncio.sleep(0.05)
    assert trace_client_a in _entrees_ctrl_z(user)

    user.find(marker="loupe-occupant").click()
    await user.should_see(marker=f"resultat-client-{client_b}", retries=20)
    user.find(marker=f"resultat-client-{client_b}").click()
    for _ in range(40):
        if fiche_sejour(reservation_id)["client"]["id"] == client_b:
            break
        await asyncio.sleep(0.05)
    trace_client_b = f"qsdf 10:05 - Client - Fiche - HOMONYME (n° {client_a}) -> HOMONYME (n° {client_b})"
    for _ in range(40):
        if trace_client_b in _entrees_ctrl_z(user):
            break
        await asyncio.sleep(0.05)
    assert trace_client_b in _entrees_ctrl_z(user)

    _champ(user, "adresse-client").set_value("12 rue de la Plage\n29000 Quimper")
    user.find(marker="adresse-client").trigger("blur")
    trace_adresse = "qsdf 10:05 - Client - Adresse - — -> 12 rue de la Plage ↵ 29000 Quimper"
    for _ in range(40):
        if trace_adresse in _entrees_ctrl_z(user):
            break
        await asyncio.sleep(0.05)
    assert trace_adresse in _entrees_ctrl_z(user)
    assert fiche_sejour(reservation_id)["client"]["adresse"] == "12 rue de la Plage\n29000 Quimper"

    _champ(user, "statut-reservation").set_value(StatutReservation.en_cours.value)
    trace_statut = "qsdf 10:05 - Fiche - Statut - Confirmé -> En cours"
    for _ in range(40):
        if trace_statut in _entrees_ctrl_z(user):
            break
        await asyncio.sleep(0.05)
    assert trace_statut in _entrees_ctrl_z(user)
    assert fiche_sejour(reservation_id)["reservation"]["statut"] == StatutReservation.en_cours

    user.find(marker="bouton-modifications").click()
    await user.should_see("Journal des modifications", retries=20)
    dialogue_modifs = _champ(user, "dialogue-modifications")
    assert dialogue_modifs.value is True
    with user.scope(kind=ui.dialog, marker="dialogue-modifications"):
        user.find("Ajouter une note au journal").type("Clé remise")
        user.find("Ajouter la note").click()
        await user.should_see("Clé remise")
    await user.should_see("Note ajoutée au journal")
    with user.scope(kind=ui.dialog, marker="dialogue-modifications"):
        user.find("Fermer").click()
    assert dialogue_modifs.value is False
    assert int(_champ(user, "compteur-modifications").text) == len(fiche_sejour(reservation_id)["historique"])
    assert "qsdf 10:05 - Journal - Note - Ajout - Clé remise" in _entrees_ctrl_z(user)

    user.find("Annuler la réservation").click()
    user.find(kind=ui.button, content="Annuler la réservation").click()
    await user.should_see("Réservation annulée")
    assert "qsdf 10:05 - Réservation - Statut - En cours -> Annulée" in _entrees_ctrl_z(user)

    user.find("Reprendre").click()
    await user.should_see("Réservation reprise")
    assert "qsdf 10:05 - Réservation - Statut - Annulée -> Confirmé" in _entrees_ctrl_z(user)

    compteur = _champ(user, "compteur-ctrl-z")
    assert compteur.visible is True
    assert int(compteur.text) == len(_entrees_ctrl_z(user))

    # Cliquer sur CTRL Z ne revient jamais en arrière.
    etat_avant_clic = fiche_sejour(reservation_id)["reservation"]["statut"]
    user.find(marker="bouton-ctrl-z").click()
    assert fiche_sejour(reservation_id)["reservation"]["statut"] == etat_avant_clic

    # L'historique CTRL Z ne persiste pas entre deux ouvertures de la page.
    await user.open(url_reservation(reservation_id))
    await user.should_not_see(marker="compteur-ctrl-z")
    user.find(marker="bouton-ctrl-z").click()
    await user.should_see("Aucune modification dans cette session.")


async def test_montant_sejour_est_a_cote_du_prix_ttc_par_nuit(user: User) -> None:
    from ma_receptionniste.pages import fiche as page_fiche

    await _ouvrir_session(user, "ordre-montant-sejour@hotel-panorama.fr")
    reservation_id = creer_reservation(creer_client("COLONNES", pays="France"))
    chambre_id = creer_chambre(f"412-{reservation_id}", 1, type_chambre_id=_type_single_bb())
    sejour_id = ajouter_sejour(
        reservation_id,
        chambre_id,
        date(2026, 7, 1),
        date(2026, 7, 3),
        adultes=2,
        enfants=1,
        prix_nuit_centimes=6882,
    )

    titres = [titre for titre, _, _ in page_fiche.COLONNES_LIGNES]
    assert titres.index("Arrivé") == titres.index("Type") - 1
    assert titres.index("Montant") == titres.index("Prix TTC/nuit") + 1
    assert page_fiche.GROUPES_LIGNES == ((None, 3), ("Période / Prix", 5), ("Occupation / Taxe", 3), (None, 1))

    await user.open(url_reservation(reservation_id))
    ligne_affichee = _champ(user, f"ligne-sejour-{sejour_id}")
    libelles = [element.text for element in ligne_affichee.descendants() if isinstance(element, ui.label)]
    # Type, Chambre, Nb nuits, Début, Fin, Prix TTC/nuit, Montant, Adultes, Enfants, Taxe de séjour
    assert libelles == [
        "Single BB",
        f"412-{reservation_id}",
        "2",
        "01/07/2026",
        "03/07/2026",
        "68,82\u00a0€",
        "137,64\u00a0€",
        "2",
        "1",
        "8,00\u00a0€",
    ]

    case = _champ(user, f"arrive-sejour-{sejour_id}")
    assert case.value is False
    assert any(listener.type == "click.stop" for listener in case.parent_slot.parent._event_listeners.values())

    # La ligne de brouillon suit le même ordre : Prix TTC/nuit puis Montant.
    user.find("Ajouter une nouvelle ligne").click()
    await user.should_see(marker="prix-nuit-ajout-sejour")
    prix_nuit = _champ(user, "prix-nuit-ajout-sejour")
    prix_total = _champ(user, "prix-total-ajout-sejour")
    td_prix = prix_nuit.parent_slot.parent
    td_montant = prix_total.parent_slot.parent
    cellules = list(td_prix.parent_slot.children)
    assert cellules.index(td_montant) == cellules.index(td_prix) + 1


def _poser_etat(chambre_id: int, etat: EtatChambre) -> None:
    with get_session() as session:
        chambre = session.get(Chambre, chambre_id)
        chambre.etat = etat
        session.add(chambre)
        session.commit()


async def test_case_arrive_et_passage_en_cours(user: User) -> None:
    await _ouvrir_session(user, "arrive-sejour@hotel-panorama.fr")
    reservation_id = creer_reservation(creer_client("ARRIVEE", pays="France"))
    chambre_a = creer_chambre(f"501-{reservation_id}", 1, type_chambre_id=_type_single_bb())
    chambre_b = creer_chambre(f"502-{reservation_id}", 2, type_chambre_id=_type_single_bb())
    sejour_a = ajouter_sejour(reservation_id, chambre_a, date(2026, 9, 1), date(2026, 9, 3))
    sejour_b = ajouter_sejour(reservation_id, chambre_b, date(2026, 9, 3), date(2026, 9, 4))
    definir_arrivee_sejour(sejour_b, True)
    _poser_etat(chambre_a, EtatChambre.pret)
    _poser_etat(chambre_b, EtatChambre.pret)

    await user.open(url_reservation(reservation_id))
    await user.should_see("Arrivé")
    case_a = _champ(user, f"arrive-sejour-{sejour_a}")
    case_b = _champ(user, f"arrive-sejour-{sejour_b}")
    assert case_a.value is False
    assert case_b.value is True

    case_a.set_value(True)
    for _ in range(40):
        if fiche_sejour(reservation_id)["lignes"][0]["arrive"]:
            break
        await asyncio.sleep(0.05)
    assert fiche_sejour(reservation_id)["lignes"][0]["arrive"] is True
    with get_session() as session:
        assert session.get(Chambre, chambre_a).etat == EtatChambre.non_pret
        assert session.get(Chambre, chambre_b).etat == EtatChambre.pret
    await user.should_not_see("Ligne de séjour")

    case_a.set_value(False)
    for _ in range(40):
        if not fiche_sejour(reservation_id)["lignes"][0]["arrive"]:
            break
        await asyncio.sleep(0.05)
    assert fiche_sejour(reservation_id)["lignes"][0]["arrive"] is False
    with get_session() as session:
        assert session.get(Chambre, chambre_a).etat == EtatChambre.pret

    _champ(user, "statut-reservation").set_value(StatutReservation.en_cours.value)
    for _ in range(40):
        arrives = [ligne["arrive"] for ligne in fiche_sejour(reservation_id)["lignes"]]
        cases = (
            _champ(user, f"arrive-sejour-{sejour_a}").value is True
            and _champ(user, f"arrive-sejour-{sejour_b}").value is True
        )
        if arrives == [True, True] and cases:
            break
        await asyncio.sleep(0.05)
    assert [ligne["arrive"] for ligne in fiche_sejour(reservation_id)["lignes"]] == [True, True]
    with get_session() as session:
        assert session.get(Chambre, chambre_a).etat == EtatChambre.non_pret
        assert session.get(Chambre, chambre_b).etat == EtatChambre.pret
    assert _champ(user, f"arrive-sejour-{sejour_a}").value is True
    assert _champ(user, f"arrive-sejour-{sejour_b}").value is True


async def test_supprimer_un_sejour_depuis_le_tableau_actualise_la_fiche(user: User) -> None:
    await _ouvrir_session(user, "suppression-sejour@hotel-panorama.fr")
    reservation_id = creer_reservation(creer_client("SUPPR SEJOUR", pays="France"))
    chambre_1 = creer_chambre(f"413-{reservation_id}", 1, type_chambre_id=_type_single_bb())
    chambre_2 = creer_chambre(f"414-{reservation_id}", 2, type_chambre_id=_type_single_bb())
    sejour_1 = ajouter_sejour(
        reservation_id,
        chambre_1,
        date(2026, 8, 1),
        date(2026, 8, 3),
        prix_nuit_centimes=5000,
    )
    sejour_2 = ajouter_sejour(
        reservation_id,
        chambre_2,
        date(2026, 8, 1),
        date(2026, 8, 2),
        prix_nuit_centimes=8000,
    )

    await user.open(url_reservation(reservation_id))
    await user.should_see("Séjours (2)")
    bouton = f"supprimer-sejour-{sejour_1}"
    td_action = _champ(user, bouton).parent_slot.parent
    assert any(listener.type == "click.stop" for listener in td_action._event_listeners.values())

    user.find(marker=bouton).click()
    confirmation = "confirmation-suppression-sejour"
    with user.scope(kind=ui.dialog, marker=confirmation) as dialogue:
        assert dialogue.value
        await user.should_see("Supprimer ce séjour ?")
        user.find(kind=ui.button, content="Retour").click()
        assert not dialogue.value
    assert {ligne["id"] for ligne in fiche_sejour(reservation_id)["lignes"]} == {sejour_1, sejour_2}

    user.find(marker=bouton).click()
    with user.scope(kind=ui.dialog, marker=confirmation) as dialogue:
        assert dialogue.value
        user.find(kind=ui.button, content="Supprimer").click()
    await user.should_see("Séjour supprimé", retries=20)
    await user.should_see("Séjours (1)")
    await user.should_not_see(marker=f"ligne-sejour-{sejour_1}")
    await user.should_see(marker=f"ligne-sejour-{sejour_2}")

    fiche = fiche_sejour(reservation_id)
    assert [ligne["id"] for ligne in fiche["lignes"]] == [sejour_2]
    # 1 nuit à 80,00 € + 2,00 € taxe = 82,00 €
    assert fiche["totaux"].solde == 8200
    assert fiche["historique"][0]["description"] == (
        f"Séjour supprimé : chambre 413-{reservation_id} du 01/08/2026 au 03/08/2026"
    )
    assert any(f"Séjour - Ch. 413-{reservation_id} - Suppression - " in texte for texte in _entrees_ctrl_z(user))


async def test_supprimer_un_reglement_actualise_la_fiche(user: User) -> None:
    await _ouvrir_session(user, "suppression-reglement@hotel-panorama.fr")
    reservation_id = creer_reservation(creer_client("SUPPR REGL", pays="France"))
    chambre_id = creer_chambre(f"415-{reservation_id}", 1, type_chambre_id=_type_single_bb())
    ajouter_sejour(reservation_id, chambre_id, date(2026, 9, 1), date(2026, 9, 3), prix_nuit_centimes=5000)
    regl_1 = ajouter_reglement(reservation_id, ModeReglement.carte, 4000)
    regl_2 = ajouter_reglement(reservation_id, ModeReglement.virement, 3000)

    await user.open(url_reservation(reservation_id))
    user.find("Règlements (2)").click()
    bouton = f"supprimer-reglement-{regl_1}"
    user.find(marker=bouton).click()
    confirmation = "confirmation-suppression-reglement"
    with user.scope(kind=ui.dialog, marker=confirmation) as dialogue:
        assert dialogue.value
        await user.should_see("Supprimer ce règlement ?")
        user.find(kind=ui.button, content="Retour").click()
        assert not dialogue.value
    assert {ligne["id"] for ligne in fiche_sejour(reservation_id)["reglements"]} == {regl_1, regl_2}

    user.find(marker=bouton).click()
    with user.scope(kind=ui.dialog, marker=confirmation) as dialogue:
        assert dialogue.value
        user.find(kind=ui.button, content="Supprimer").click()
    await user.should_see("Règlement supprimé", retries=20)
    await user.should_see("Règlements (1)")
    await user.should_not_see(marker=f"ligne-reglement-{regl_1}")
    await user.should_see(marker=f"ligne-reglement-{regl_2}")

    fiche = fiche_sejour(reservation_id)
    assert [ligne["id"] for ligne in fiche["reglements"]] == [regl_2]
    # 104,00 € total - 30,00 € réglé = 74,00 € solde
    assert fiche["totaux"].regle == 3000
    assert fiche["totaux"].solde == 7400
    assert _champ(user, "montant-reglement").value == 74.0
    assert fiche["historique"][0]["description"].startswith("Règlement supprimé : Carte bancaire (40,00\u00a0€) le ")
    assert any("Règlement - Carte bancaire - Suppression - 40,00\u00a0€" in texte for texte in _entrees_ctrl_z(user))


async def test_heures_check_in_et_check_out_sur_la_fiche(user: User) -> None:
    await _ouvrir_session(user, "heures-fiche@hotel-panorama.fr")
    reservation_id = _reservation_de_la_capture()

    await user.open(url_reservation(reservation_id))
    await user.should_see("Heure check-in")
    await user.should_see("Heure check-out")
    champ_in = _champ(user, "heure-check-in")
    champ_out = _champ(user, "heure-check-out")
    assert champ_in.picker._props.get("format24h") is True
    assert champ_out.picker._props.get("format24h") is True
    assert champ_in.value == ""
    assert champ_out.value == ""

    champ_in.set_value("9h30")
    user.find(marker="heure-check-in").trigger("blur")
    for _ in range(40):
        if (
            fiche_sejour(reservation_id)["reservation"]["heure_check_in"] == "09:30"
            and champ_in.value == "09:30"
        ):
            break
        await asyncio.sleep(0.05)
    assert fiche_sejour(reservation_id)["reservation"]["heure_check_in"] == "09:30"
    assert champ_in.value == "09:30"

    champ_out.set_value("11:00")
    user.find(marker="heure-check-out").trigger("keydown.enter")
    for _ in range(40):
        if fiche_sejour(reservation_id)["reservation"]["heure_check_out"] == "11:00":
            break
        await asyncio.sleep(0.05)
    assert fiche_sejour(reservation_id)["reservation"]["heure_check_out"] == "11:00"

    champ_out.picker.set_value("10:15")
    champ_out.menu.close()
    user.find(marker="menu-heure-check-out").trigger("hide")
    for _ in range(40):
        if fiche_sejour(reservation_id)["reservation"]["heure_check_out"] == "10:15":
            break
        await asyncio.sleep(0.05)
    assert fiche_sejour(reservation_id)["reservation"]["heure_check_out"] == "10:15"

    champ_in.set_value("25:99")
    user.find(marker="heure-check-in").trigger("blur")
    await user.should_see("Format d’heure invalide (HH:MM)", retries=20)
    assert champ_in.value == "09:30"
    assert fiche_sejour(reservation_id)["reservation"]["heure_check_in"] == "09:30"

    champ_out.set_value("")
    user.find(marker="heure-check-out").trigger("blur")
    for _ in range(40):
        if fiche_sejour(reservation_id)["reservation"]["heure_check_out"] is None:
            break
        await asyncio.sleep(0.05)
    assert fiche_sejour(reservation_id)["reservation"]["heure_check_out"] is None


async def test_onglets_contacts_ordre_et_onglet_echanges_vide(user: User) -> None:
    await _ouvrir_session(user, "onglets-contacts-ordre@hotel-panorama.fr")
    reservation_id = creer_reservation()

    await user.open(url_reservation(reservation_id))
    onglets_contacts = _champ(user, "onglets-contacts")
    assert onglets_contacts.value == "notes"
    tabs = list(onglets_contacts.default_slot.children)
    assert [(tab._props["name"], tab._props["label"]) for tab in tabs] == [
        ("info", "Info"),
        ("notes", "Notes"),
        ("echanges", "Échanges"),
        ("whatsapp", "WhatsApp"),
        ("reservations_client", "Anciennes Réservations"),
    ]

    user.find(marker="onglet-echanges").click()
    assert onglets_contacts.value == "echanges"
    assert _champ(user, "echanges-vide").text == "Aucun échange pour l'instant."

    user.find(marker="onglet-reservations-client").click()
    assert onglets_contacts.value == "reservations_client"
    assert _champ(user, "reservations-client-vide").text == "Aucun client associé à cette réservation."


async def test_onglet_reservations_client_liste_trie_navigue_et_se_met_a_jour(user: User) -> None:
    await _ouvrir_session(user, "reservations-client@hotel-panorama.fr")
    type_id = _type_single_bb()
    client_a = creer_client("DUPONT MULTI")
    client_b = creer_client("MARTIN AUTRE")
    chambre_101 = creer_chambre("RC-101", 1, type_chambre_id=type_id)
    chambre_102 = creer_chambre("RC-102", 2, type_chambre_id=type_id)
    chambre_103 = creer_chambre("RC-103", 3, type_chambre_id=type_id)

    resa_sans_sejour = creer_reservation(client_a)
    resa_future = creer_reservation(client_a)
    ajouter_sejour(resa_future, chambre_102, date(2027, 8, 10), date(2027, 8, 12), prix_nuit_centimes=8000)
    enregistrer_fiche(resa_future, None, {"partenaire": "Booking.com"})
    resa_passee_annulee = creer_reservation(client_a)
    ajouter_sejour(resa_passee_annulee, chambre_101, date(2026, 5, 1), date(2026, 5, 2), prix_nuit_centimes=5000)
    annuler_reservation(resa_passee_annulee)

    resa_b = creer_reservation(client_b)
    ajouter_sejour(resa_b, chambre_103, date(2027, 9, 1), date(2027, 9, 3), prix_nuit_centimes=9000)

    await user.open(url_reservation(resa_future))
    assert _champ(user, "onglet-reservations-client")._props["label"] == "Anciennes Réservations (3)"
    user.find(marker="onglet-reservations-client").click()

    tableau = _champ(user, "liste-reservations-client")
    tbody = next(el for el in tableau.default_slot.children if el.tag == "tbody")
    lignes_markers = [
        next(m for m in tr._markers if m.startswith("reservation-client-"))
        for tr in tbody.default_slot.children
    ]
    assert lignes_markers == [
        f"reservation-client-{resa_sans_sejour}",
        f"reservation-client-{resa_future}",
        f"reservation-client-{resa_passee_annulee}",
    ]
    await user.should_not_see(marker=f"reservation-client-{resa_b}")

    ligne_courante = _champ(user, f"reservation-client-{resa_future}")
    assert "bg-primary-pale" in ligne_courante._classes
    with user.scope(marker=f"reservation-client-{resa_future}"):
        await user.should_see("Actuelle")
        await user.should_see("Booking.com")
        await user.should_see("164,00\u00a0€")
    with user.scope(marker=f"reservation-client-{resa_passee_annulee}"):
        await user.should_see("Annulée")

    assert _champ(user, f"voir-reservation-client-{resa_future}").enabled is False
    assert _champ(user, f"voir-reservation-client-{resa_sans_sejour}").enabled is True
    assert _champ(user, f"voir-reservation-client-{resa_passee_annulee}").enabled is True

    # Cliquer sur le bouton Voir d'une autre réservation ouvre sa fiche.
    user.find(marker=f"voir-reservation-client-{resa_sans_sejour}").click()
    await user.should_see(f"Réservation n° {resa_sans_sejour}", retries=20)
    with user.scope(marker=f"reservation-client-{resa_sans_sejour}"):
        await user.should_see("Actuelle")
    assert _champ(user, f"voir-reservation-client-{resa_sans_sejour}").enabled is False

    # Changer le client met à jour dynamiquement l'onglet et la liste.
    user.find(marker="loupe-occupant").click()
    user.find(marker="recherche-client").type("MARTIN AUTRE")
    await user.should_see(marker=f"resultat-client-{client_b}", retries=20)
    user.find(marker=f"resultat-client-{client_b}").click()
    for _ in range(40):
        if _champ(user, "onglet-reservations-client")._props["label"] == "Anciennes Réservations (2)":
            break
        await asyncio.sleep(0.05)
    assert _champ(user, "onglet-reservations-client")._props["label"] == "Anciennes Réservations (2)"
    await user.should_see(marker=f"reservation-client-{resa_b}")
    await user.should_see(marker=f"reservation-client-{resa_sans_sejour}")
    await user.should_not_see(marker=f"reservation-client-{resa_future}")

    # Délier le client vide la liste et retire le compteur.
    user.find(marker="delier-client").click()
    await user.should_see("Délier le client ?", retries=10)
    with user.scope(kind=ui.dialog, marker="confirmation-delier-client"):
        user.find(kind=ui.button, content="Délier").click()
    await user.should_see("Client délié", retries=20)
    assert _champ(user, "onglet-reservations-client")._props["label"] == "Anciennes Réservations"
    assert _champ(user, "reservations-client-vide").text == "Aucun client associé à cette réservation."


async def test_copier_coordonnees_resa_vers_fiche_client(user: User) -> None:
    await _ouvrir_session(user, "copie-coord@hotel-panorama.fr")

    # Sans client lié : bouton absent.
    reservation_sans_client = creer_reservation()
    await user.open(url_reservation(reservation_sans_client))
    await user.should_see("Aucune fiche client rattachée.")
    await user.should_not_see(marker="copier-coordonnees-client")

    # Avec client lié ayant déjà des coordonnées : bouton placé au milieu entre FICHE CLIENT n° et Délier.
    client_id = creer_client("DURAND COPIE", telephone="01 00 00 00 00", email="ancien@hotel.fr")
    reservation_id = creer_reservation(client_id)
    await user.open(url_reservation(reservation_id))

    bouton_copier = _champ(user, "copier-coordonnees-client")
    entete_client = bouton_copier.parent_slot.parent
    enfants_entete = [el for el in entete_client.default_slot.children if not isinstance(el, ui.tooltip)]
    bloc_titre_client = _champ(user, "client-sejour-id").parent_slot.parent
    bloc_delier = _champ(user, "delier-client").parent_slot.parent
    assert enfants_entete == [bloc_titre_client, bouton_copier, bloc_delier]

    # Tél. résa et Email résa vides : rien n'est écrasé.
    user.find(marker="copier-coordonnees-client").click()
    await user.should_see("Aucun téléphone ni email de réservation à copier", retries=20)
    assert _champ(user, "telephone-client").value == "01 00 00 00 00"
    assert _champ(user, "email-client").value == "ancien@hotel.fr"

    # Saisie uniquement de Tél. résa sans blur : seul le téléphone client est mis à jour et persisté.
    _champ(user, "telephone-reservation").set_value("06 22 33 44 55")
    user.find(marker="copier-coordonnees-client").click()
    await user.should_see("Coordonnées copiées dans la fiche client", retries=20)
    for _ in range(40):
        if fiche_sejour(reservation_id)["client"]["telephone"] == "06 22 33 44 55":
            break
        await asyncio.sleep(0.05)
    assert _champ(user, "telephone-client").value == "06 22 33 44 55"
    assert _champ(user, "email-client").value == "ancien@hotel.fr"
    assert fiche_sejour(reservation_id)["client"]["telephone"] == "06 22 33 44 55"
    assert fiche_sejour(reservation_id)["client"]["email"] == "ancien@hotel.fr"

    # Saisie d'Email résa : l'email client est mis à jour et persisté, le téléphone reste inchangé.
    _champ(user, "email-reservation").set_value("nouveau@example.com")
    user.find(marker="copier-coordonnees-client").click()
    for _ in range(40):
        if fiche_sejour(reservation_id)["client"]["email"] == "nouveau@example.com":
            break
        await asyncio.sleep(0.05)
    assert _champ(user, "telephone-client").value == "06 22 33 44 55"
    assert _champ(user, "email-client").value == "nouveau@example.com"
    assert fiche_sejour(reservation_id)["client"]["telephone"] == "06 22 33 44 55"
    assert fiche_sejour(reservation_id)["client"]["email"] == "nouveau@example.com"

    # Délier le client : le bouton disparaît.
    user.find(marker="delier-client").click()
    await user.should_see("Délier le client ?", retries=10)
    with user.scope(kind=ui.dialog, marker="confirmation-delier-client"):
        user.find(kind=ui.button, content="Délier").click()
    await user.should_see("Client délié", retries=20)
    await user.should_not_see(marker="copier-coordonnees-client")


async def test_bouton_aide_parcours_checkin_affiche_et_cache_les_pastilles(user: User) -> None:
    await _ouvrir_session(user, "aide-checkin@hotel-panorama.fr")
    reservation_id = _reservation_de_la_capture()
    marqueurs_etapes = (
        ("etape-checkin-1", "1", "1. Changer le statut"),
        ("etape-checkin-2", "2", "2. Vérifier l'occupant"),
        ("etape-checkin-3", "3", "3. Vérifier les notes"),
        ("etape-checkin-4", "4", "4. Vérifier le séjour"),
        ("etape-checkin-5", "5", "5. Vérifier les consommations"),
        ("etape-checkin-6", "6", "6. Vérifier les règlements"),
        ("etape-checkin-7-onglet", "7", "7. Faire la facturation (optionnel)"),
        ("etape-checkin-7-bouton", "7", "7. Faire la facturation (optionnel)"),
    )

    def _info_aide(bouton: ui.element) -> list[str]:
        return [
            el.text
            for el in bouton.parent_slot.children
            if isinstance(el, ui.tooltip) and el._props.get("target") == f"#{bouton.html_id}"
        ]

    async def _verifier_pastilles_actives() -> None:
        for marqueur, numero, infobulle in marqueurs_etapes:
            await user.should_see(marker=marqueur)
            pastille = _champ(user, marqueur)
            assert pastille.text == numero
            tooltips = [el for el in pastille.descendants() if isinstance(el, ui.tooltip)]
            assert [tip.text for tip in tooltips] == [infobulle]

        assert _champ(user, "etape-checkin-1").parent_slot is _champ(user, "statut-reservation").parent_slot
        assert _champ(user, "etape-checkin-2").parent_slot is _champ(user, "occupant-reservation").parent_slot
        assert _champ(user, "etape-checkin-3") in _champ(user, "onglet-notes").default_slot.children
        assert _champ(user, "etape-checkin-4") in _champ(user, "onglet-reservations").default_slot.children
        assert _champ(user, "etape-checkin-5") in _champ(user, "onglet-consommations").default_slot.children
        assert _champ(user, "etape-checkin-6") in _champ(user, "onglet-reglements").default_slot.children

        pastille_7_onglet = _champ(user, "etape-checkin-7-onglet")
        pastille_7_bouton = _champ(user, "etape-checkin-7-bouton")
        assert pastille_7_onglet in _champ(user, "onglet-facturation").default_slot.children
        assert pastille_7_bouton in _champ(user, "bouton-facturer").default_slot.children
        assert pastille_7_onglet._props.get("color") == "secondary-soft"
        assert pastille_7_onglet._props.get("text-color") == "secondary"
        assert pastille_7_bouton._props.get("color") == "secondary-soft"
        assert pastille_7_bouton._props.get("text-color") == "secondary"

    await user.open(url_reservation(reservation_id))
    await user.should_see("Séjours (1)")

    # À l'ouverture : l'aide est activée par défaut et toutes les pastilles sont visibles.
    bouton_aide = _champ(user, "bouton-aide-checkin")
    bouton_modifications = _champ(user, "bouton-modifications")
    assert bouton_aide.parent_slot is bouton_modifications.parent_slot
    assert bouton_aide._props.get("aria-pressed") == "true"
    assert bouton_aide._props.get("color") == "secondary"
    assert "outline" not in bouton_aide._props
    assert _info_aide(bouton_aide) == ["Masquer le parcours check-in"]
    await _verifier_pastilles_actives()

    # L'état actif survit aux rafraîchissements @ui.refreshable (statut_entete et actions).
    user.find("Annuler la réservation").click()
    await user.should_see("Annuler la réservation ?", retries=10)
    user.find(kind=ui.button, content="Annuler la réservation").click()
    await user.should_see("Réservation annulée", retries=20)
    await user.should_see(marker="etape-checkin-1")
    assert _champ(user, "etape-checkin-1").parent_slot is _champ(user, "badge-statut").parent_slot
    await user.should_see(marker="etape-checkin-2")
    await user.should_see(marker="etape-checkin-7-bouton")

    user.find("Reprendre").click()
    await user.should_see("Réservation reprise", retries=20)
    await user.should_see(marker="etape-checkin-1")
    assert _champ(user, "etape-checkin-1").parent_slot is _champ(user, "statut-reservation").parent_slot
    await user.should_see(marker="etape-checkin-2")
    await user.should_see(marker="etape-checkin-7-bouton")

    # Premier clic : masque toutes les pastilles, y compris celles recréées.
    user.find(marker="bouton-aide-checkin").click()
    assert bouton_aide._props.get("aria-pressed") == "false"
    assert bouton_aide._props.get("outline") is True
    assert bouton_aide._props.get("color") == "ardoise"
    assert _info_aide(bouton_aide) == ["Afficher le parcours check-in"]
    for marqueur, _, _ in marqueurs_etapes:
        await user.should_not_see(marker=marqueur)

    # Second clic : réaffiche toutes les pastilles et réactive le bouton.
    user.find(marker="bouton-aide-checkin").click()
    assert bouton_aide._props.get("aria-pressed") == "true"
    assert bouton_aide._props.get("color") == "secondary"
    assert "outline" not in bouton_aide._props
    assert _info_aide(bouton_aide) == ["Masquer le parcours check-in"]
    await _verifier_pastilles_actives()

    # Réouverture de la fiche après avoir désactivé l'aide : redevient active par défaut.
    user.find(marker="bouton-aide-checkin").click()
    await user.should_not_see(marker="etape-checkin-1")
    await user.open(url_reservation(reservation_id))
    await user.should_see("Séjours (1)")
    bouton_aide_rouvert = _champ(user, "bouton-aide-checkin")
    assert bouton_aide_rouvert._props.get("aria-pressed") == "true"
    assert bouton_aide_rouvert._props.get("color") == "secondary"
    assert "outline" not in bouton_aide_rouvert._props
    assert _info_aide(bouton_aide_rouvert) == ["Masquer le parcours check-in"]
    await _verifier_pastilles_actives()


async def test_dupliquer_reservation_depuis_fiche_ui(user: User) -> None:
    await _ouvrir_session(user, "dupliquer-ui@hotel-panorama.fr")
    client_id = creer_client("MOREAU DUPLICATA", pays="France")
    ch1 = creer_chambre("501", 1, type_chambre_id=_type_single_bb())
    creer_chambre("502", 2, type_chambre_id=_type_single_bb())
    pdj_id = creer_produit("Petit-déjeuner", 1400, recurrent=True)
    eau_id = creer_produit("Bouteille d'eau", 350)

    reservation_id = creer_reservation(client_id)
    enregistrer_fiche(
        reservation_id,
        None,
        {
            "nom_occupant": "Lucie Moreau",
            "partenaire": "Direct",
            "notes": "Notes initiales",
            "facturation": "Facturation Moreau",
        },
    )
    ajouter_sejour(
        reservation_id,
        ch1,
        date(2026, 8, 10),
        date(2026, 8, 12),
        adultes=2,
        prix_nuit_centimes=9500,
    )
    ajouter_consommation_produit(reservation_id, pdj_id, 2)
    ajouter_consommation_produit(reservation_id, eau_id, 1)
    ajouter_reglement(reservation_id, ModeReglement.carte, 5000)

    await user.open(url_reservation(reservation_id))
    await user.should_see("Séjours (1)", retries=20)

    # Le bouton Dupliquer est placé dans la barre d'actions en bas à côté de Reprendre.
    bouton_dupliquer = _champ(user, "bouton-dupliquer")
    bouton_reprendre = next(iter(user.find(kind=ui.button, content="Reprendre").elements))
    assert bouton_dupliquer.parent_slot is bouton_reprendre.parent_slot
    boutons_pied = [el for el in bouton_dupliquer.parent_slot.children if isinstance(el, ui.button)]
    assert boutons_pied.index(bouton_dupliquer) == boutons_pied.index(bouton_reprendre) + 1
    assert bouton_dupliquer.enabled is True

    # Reste actif même lorsque la réservation est annulée.
    user.find("Annuler la réservation").click()
    await user.should_see("Annuler la réservation ?", retries=10)
    user.find(kind=ui.button, content="Annuler la réservation").click()
    await user.should_see("Réservation annulée", retries=20)
    assert _champ(user, "bouton-dupliquer").enabled is True
    assert next(iter(user.find(kind=ui.button, content="Reprendre").elements)).enabled is True

    user.find("Reprendre").click()
    await user.should_see("Réservation reprise", retries=20)

    # Les modifications non encore enregistrées (sans blur) sont purgées avant l'ouverture.
    _champ(user, "notes-reservation").set_value("Notes modifiées avant duplication")

    user.find(marker="bouton-dupliquer").click()
    await user.should_see("Dupliquer la réservation", retries=20)
    with user.scope(kind=ui.dialog, marker="dialogue-duplication") as dialogue:
        assert dialogue.value is True
        assert _champ(user, "copier-sejours-duplication").value is True
        assert _champ(user, "copier-consommations-duplication").value is True
        assert _champ(user, "copier-notes-duplication").value is True

        # Sur les dates d'origine, un chevauchement est signalé (non bloquant).
        await user.should_see(marker="alerte-conflit-duplication", retries=20)
        await user.should_see("Chambre 501", retries=10)

        # Décaler l'arrivée ajuste automatiquement le départ (2 nuits) et libère la disponibilité.
        _champ(user, "arrivee-duplication").set_value("01/12/2026")
        assert _champ(user, "depart-duplication").value == "03/12/2026"
        await user.should_see(marker="disponibilite-ok-duplication", retries=20)
        await user.should_not_see(marker="alerte-conflit-duplication")

        user.find(marker="confirmer-duplication").click()

    await user.should_see("Réservation dupliquée", retries=20)
    toutes = lister_reservations()
    copies = [item for item in toutes if item["id"] != reservation_id]
    assert len(copies) == 1
    copie_id = copies[0]["id"]
    await user.should_see(f"Réservation n° {copie_id}", retries=20)
    await user.should_see("Séjours (1)")
    await user.should_see("Consommations (2)")
    await user.should_see("Règlements (0)")
    assert _champ(user, "notes-reservation").value == "Notes modifiées avant duplication"
    assert _champ(user, "compteur-modifications").text == "1"

    copie = fiche_sejour(copie_id)
    assert copie["reservation"]["notes"] == "Notes modifiées avant duplication"
    assert copie["reservation"]["facturation"] == "Facturation Moreau"
    assert copie["reglements"] == []
    assert len(copie["consommations"]) == 2
    assert copie["lignes"][0]["date_debut"] == date(2026, 12, 1)
    assert copie["lignes"][0]["date_fin"] == date(2026, 12, 3)

    originale = fiche_sejour(reservation_id)
    assert len(originale["reglements"]) == 1
    assert originale["reservation"]["notes"] == "Notes modifiées avant duplication"


async def test_dupliquer_reservation_options_et_sejours_decales_ui(user: User) -> None:
    await _ouvrir_session(user, "dupliquer-options-ui@hotel-panorama.fr")
    ch1 = creer_chambre("601", 1, type_chambre_id=_type_single_bb())
    ch2 = creer_chambre("602", 2, type_chambre_id=_type_single_bb())
    ch3 = creer_chambre("603", 3, type_chambre_id=_type_single_bb())
    eau_id = creer_produit("Eau minérale", 300)

    reservation_id = creer_reservation(creer_client("BERNARD DECALE"))
    sejour1 = ajouter_sejour(reservation_id, ch1, date(2026, 9, 1), date(2026, 9, 3), prix_nuit_centimes=8000)
    sejour2 = ajouter_sejour(reservation_id, ch2, date(2026, 9, 5), date(2026, 9, 8), prix_nuit_centimes=8500)
    ajouter_consommation_produit(reservation_id, eau_id, 2)
    enregistrer_fiche(
        reservation_id,
        None,
        {"notes": "À ne pas copier", "facturation": "Facturation à exclure"},
    )

    await user.open(url_reservation(reservation_id))
    await user.should_see("Séjours (2)", retries=20)
    user.find(marker="bouton-dupliquer").click()
    await user.should_see("Dupliquer la réservation", retries=20)

    with user.scope(kind=ui.dialog, marker="dialogue-duplication"):
        depart = _champ(user, "depart-duplication")
        assert depart.enabled is False
        _champ(user, "statut-duplication").set_value(StatutReservation.option_devis.value)
        _champ(user, "copier-consommations-duplication").set_value(False)
        _champ(user, "copier-notes-duplication").set_value(False)
        _champ(user, "arrivee-duplication").set_value("10/10/2026")
        assert depart.value == "17/10/2026"
        _champ(user, f"chambre-duplication-{sejour1}").set_value(ch3)
        await user.should_see(marker="disponibilite-ok-duplication", retries=20)
        user.find(marker="confirmer-duplication").click()

    await user.should_see("Réservation dupliquée", retries=20)
    copies = [item for item in lister_reservations() if item["id"] != reservation_id]
    assert len(copies) == 1
    copie_id = copies[0]["id"]
    await user.should_see(f"Réservation n° {copie_id}", retries=20)

    copie = fiche_sejour(copie_id)
    assert copie["reservation"]["statut"] == StatutReservation.option_devis
    assert copie["reservation"]["notes"] is None
    assert copie["reservation"]["facturation"] is None
    assert copie["consommations"] == []
    assert [(ligne["chambre_id"], ligne["date_debut"], ligne["date_fin"]) for ligne in copie["lignes"]] == [
        (ch3, date(2026, 10, 10), date(2026, 10, 12)),
        (ch2, date(2026, 10, 14), date(2026, 10, 17)),
    ]
    assert sejour2 != copie["lignes"][1]["id"]


async def test_dupliquer_un_sejour_depuis_le_tableau_actualise_la_fiche(user: User) -> None:
    await _ouvrir_session(user, "duplication-sejour@hotel-panorama.fr")
    reservation_id = creer_reservation(creer_client("DUP SEJOUR", pays="France"))
    type_defaut = _type_single_bb()
    type_suite = creer_type_chambre(f"Suite-{reservation_id}")
    chambre_1 = creer_chambre(f"416-{reservation_id}", 1, type_chambre_id=type_defaut)
    chambre_2 = creer_chambre(f"417-{reservation_id}", 2, type_chambre_id=type_defaut)
    sejour_id = ajouter_sejour(
        reservation_id,
        chambre_1,
        date(2026, 8, 1),
        date(2026, 8, 3),
        nom_client="Invité A",
        adultes=2,
        enfants=1,
        prix_nuit_centimes=8500,
        type_chambre_id=type_suite,
        arrive=True,
    )
    tag_vip = creer_etiquette(f"VIP-{reservation_id}", "#f59e0b")
    ajouter_etiquette_sejour(sejour_id, tag_vip)
    taxe_id = fiche_sejour(reservation_id)["lignes"][0]["taxes_sejour"][0]["id"]
    modifier_taxe_sejour_du_sejour(
        taxe_id,
        statut_collecte=StatutCollecteTaxe.exoneree,
        motif_exoneration="Exonération test",
    )

    await user.open(url_reservation(reservation_id))
    await user.should_see("Séjours (1)")
    bouton = f"dupliquer-sejour-{sejour_id}"
    td_action = _champ(user, bouton).parent_slot.parent
    assert any(listener.type == "click.stop" for listener in td_action._event_listeners.values())

    user.find(marker=bouton).click()
    await user.should_see("Séjour dupliqué", retries=20)
    await user.should_see("Séjours (2)")
    await user.should_not_see("Ligne de séjour")

    fiche = fiche_sejour(reservation_id)
    assert len(fiche["lignes"]) == 2
    copie = next(ligne for ligne in fiche["lignes"] if ligne["id"] != sejour_id)
    assert copie["chambre_id"] == chambre_1
    assert copie["type_chambre_id"] == type_suite
    assert copie["date_debut"] == date(2026, 8, 1)
    assert copie["date_fin"] == date(2026, 8, 3)
    assert copie["prix_nuit_centimes"] == 8500
    assert copie["adultes"] == 2
    assert copie["enfants"] == 1
    assert copie["nom_client"] == "Invité A"
    assert [item["id"] for item in copie["etiquettes"]] == [tag_vip]
    assert copie["arrive"] is False
    assert copie["facture_id"] is None
    assert copie["taxe"] == 800
    assert copie["taxes_sejour"][0]["statut_collecte"] is StatutCollecteTaxe.a_collecter

    # Séjour d'origine : 170,00 € (taxe exonérée) ; copie : 170,00 € + 8,00 € taxe = 348,00 €.
    assert fiche["totaux"].total == 34800
    assert fiche["totaux"].solde == 34800
    assert _champ(user, "montant-reglement").value == 348.0
    assert fiche["historique"][0]["description"] == (
        f"Séjour dupliqué : chambre 416-{reservation_id} du 01/08/2026 au 03/08/2026"
    )
    assert any(f"Séjour - Ch. 416-{reservation_id} - Duplication - " in texte for texte in _entrees_ctrl_z(user))

    await user.should_see(marker=f"ligne-sejour-{copie['id']}")
    user.find(marker=f"ligne-sejour-{copie['id']}").click()
    await user.should_see(f"Ligne de séjour · chambre 416-{reservation_id}", retries=20)
    _champ(user, "chambre-dialogue-ligne").set_value(chambre_2)
    user.find(marker="enregistrer-ligne").click()
    await user.should_see("Ligne modifiée", retries=20)
    fiche_apres = fiche_sejour(reservation_id)
    assert {ligne["chambre_id"] for ligne in fiche_apres["lignes"]} == {chambre_1, chambre_2}


async def test_separer_un_sejour_avec_confirmation_options_et_boutons_rester_ou_ouvrir(user: User) -> None:
    await _ouvrir_session(user, "separation-sejour@hotel-panorama.fr")
    client_id = creer_client("SEP SEJOUR", pays="France")
    reservation_id = creer_reservation(client_id)
    type_defaut = _type_single_bb()
    chambre_1 = creer_chambre(f"420-{reservation_id}", 1, type_chambre_id=type_defaut)
    chambre_2 = creer_chambre(f"421-{reservation_id}", 2, type_chambre_id=type_defaut)
    chambre_3 = creer_chambre(f"422-{reservation_id}", 3, type_chambre_id=type_defaut)
    sejour_1 = ajouter_sejour(reservation_id, chambre_1, date(2026, 8, 1), date(2026, 8, 3), prix_nuit_centimes=6000)
    sejour_2 = ajouter_sejour(reservation_id, chambre_2, date(2026, 8, 1), date(2026, 8, 3), prix_nuit_centimes=8000)
    sejour_3 = ajouter_sejour(reservation_id, chambre_3, date(2026, 8, 1), date(2026, 8, 3), prix_nuit_centimes=9000)
    enregistrer_fiche(
        reservation_id,
        None,
        {
            "statut": StatutReservation.en_cours.value,
            "nom_occupant": "Occupant Sep",
            "partenaire": "Direct",
            "notes": "Note importante",
            "facturation": "Facturation Sep",
        },
    )
    tag_vip = creer_etiquette(f"VIP-SEP-{reservation_id}", "#f59e0b")
    ajouter_etiquette_sejour(sejour_2, tag_vip)
    ligne_s2 = next(ligne for ligne in fiche_sejour(reservation_id)["lignes"] if ligne["id"] == sejour_2)
    modifier_taxe_sejour_du_sejour(
        ligne_s2["taxes_sejour"][0]["id"],
        statut_collecte=StatutCollecteTaxe.exoneree,
        motif_exoneration="Exonération sep",
    )
    prod_id = creer_produit(f"Boisson-{reservation_id}", 500)
    conso_id = ajouter_consommation_produit(reservation_id, prod_id)
    modifier_chambre_consommation(reservation_id, conso_id, chambre_2)

    await user.open(url_reservation(reservation_id))
    await user.should_see("Séjours (3)")
    bouton_s2 = f"separer-sejour-{sejour_2}"
    assert _champ(user, bouton_s2).enabled is True
    td_action = _champ(user, bouton_s2).parent_slot.parent
    assert any(listener.type == "click.stop" for listener in td_action._event_listeners.values())

    user.find(marker=bouton_s2).click()
    await user.should_see("Séparer le séjour dans une nouvelle réservation ?", retries=20)
    await user.should_not_see("Ligne de séjour")
    with user.scope(kind=ui.dialog, marker="dialogue-separation-sejour") as dialogue:
        assert dialogue.value
        await user.should_see(marker="separer-transferer-consommations")
        assert _champ(user, "separer-transferer-consommations").value is True
        user.find(marker="annuler-separation-sejour").click()
        assert not dialogue.value
    await user.should_see("Séjours (3)")

    # Réouverture : décocher les notes puis « Séparer » (rester sur la réservation d'origine).
    user.find(marker=bouton_s2).click()
    await user.should_see("Séparer le séjour dans une nouvelle réservation ?", retries=20)
    with user.scope(kind=ui.dialog, marker="dialogue-separation-sejour"):
        _champ(user, "separer-copier-notes").set_value(False)
        user.find(marker="confirmer-separation-sejour").click()

    await user.should_see("Séjour séparé dans la réservation n°", retries=20)
    await user.should_see("Séjours (2)", retries=20)

    fiche_source = fiche_sejour(reservation_id)
    assert {ligne["id"] for ligne in fiche_source["lignes"]} == {sejour_1, sejour_3}
    assert fiche_source["consommations"] == []
    assert any(
        f"Séjour - Ch. 421-{reservation_id} - Séparation - -> Réservation n° " in texte
        for texte in _entrees_ctrl_z(user)
    )

    with get_session() as session:
        sejour_2_obj = session.get(Sejour, sejour_2)
        assert sejour_2_obj is not None
        nouvelle_res_2_id = sejour_2_obj.reservation_id
    assert nouvelle_res_2_id != reservation_id
    fiche_nouvelle_2 = fiche_sejour(nouvelle_res_2_id)
    assert fiche_nouvelle_2["client"]["id"] == client_id
    assert fiche_nouvelle_2["reservation"]["statut"] == StatutReservation.en_cours
    assert fiche_nouvelle_2["reservation"]["nom_occupant"] == "Occupant Sep"
    assert fiche_nouvelle_2["reservation"]["partenaire"] == "Direct"
    assert fiche_nouvelle_2["reservation"]["notes"] is None
    assert fiche_nouvelle_2["reservation"]["facturation"] == "Facturation Sep"
    assert [item["id"] for item in fiche_nouvelle_2["lignes"][0]["etiquettes"]] == [tag_vip]
    assert fiche_nouvelle_2["lignes"][0]["taxes_sejour"][0]["statut_collecte"] is StatutCollecteTaxe.exoneree
    assert [item["id"] for item in fiche_nouvelle_2["consommations"]] == [conso_id]

    # Séparer le 3e séjour (sans consommation sur sa chambre) sans client ni statut, et ouvrir la nouvelle fiche.
    user.find(marker=f"separer-sejour-{sejour_3}").click()
    await user.should_see("Séparer le séjour dans une nouvelle réservation ?", retries=20)
    with user.scope(kind=ui.dialog, marker="dialogue-separation-sejour"):
        await user.should_not_see(marker="separer-transferer-consommations")
        _champ(user, "separer-copier-client").set_value(False)
        _champ(user, "separer-copier-statut").set_value(False)
        user.find(marker="confirmer-separation-et-ouvrir").click()

    await user.should_see("Aucune fiche client rattachée.", retries=20)
    await user.should_see("Séjours (1)", retries=20)
    assert _champ(user, "statut-reservation").value == StatutReservation.confirmee.value
    assert _champ(user, f"separer-sejour-{sejour_3}").enabled is False

    await user.open(url_reservation(reservation_id))
    await user.should_see("Séjours (1)", retries=20)
    assert _champ(user, f"separer-sejour-{sejour_1}").enabled is False


async def test_annulation_motif_no_show_facturation_normale_et_reprise_conflit(user: User) -> None:
    await _ouvrir_session(user, "noshow-ui@hotel-panorama.fr")
    aujourd_hui = date.today()
    demain = aujourd_hui + timedelta(days=1)
    ch1 = creer_chambre("801", 801)
    ch2 = creer_chambre("802", 802)

    # 1. Arrivée future : bouton No-show présent mais désactivé
    res_future = creer_reservation(creer_client("Client Futur"))
    ajouter_sejour(res_future, ch1, demain, demain + timedelta(days=2), prix_nuit_centimes=8000)
    await user.open(url_reservation(res_future))
    await user.should_see(marker="bouton-no-show", retries=20)
    assert _champ(user, "bouton-no-show").enabled is False

    # 2. Arrivée du jour avec règlement : annulation avec motif sans alerte règlement, facturation normale & non
    # verrouillée
    res_id = creer_reservation(creer_client("Client Jour"))
    enregistrer_fiche(res_id, None, {"partenaire": "Booking.com"})
    ajouter_sejour(res_id, ch1, aujourd_hui, demain + timedelta(days=1), prix_nuit_centimes=9000)
    ajouter_reglement(res_id, ModeReglement.carte.value, 9000)

    await user.open(url_reservation(res_id))
    assert _champ(user, "bouton-no-show").enabled is True

    # Changement vers En cours -> No-show désactivé puis réactivé en repassant à Confirmé
    _champ(user, "statut-reservation").set_value(StatutReservation.en_cours.value)
    for _ in range(40):
        if not _champ(user, "bouton-no-show").enabled:
            break
        await asyncio.sleep(0.05)
    assert _champ(user, "bouton-no-show").enabled is False
    _champ(user, "statut-reservation").set_value(StatutReservation.confirmee.value)
    for _ in range(40):
        if _champ(user, "bouton-no-show").enabled:
            break
        await asyncio.sleep(0.05)
    assert _champ(user, "bouton-no-show").enabled is True

    # Annulation avec motif optionnel (aucun avertissement facture/règlement)
    user.find("Annuler la réservation").click()
    await user.should_see("Annuler la réservation ?", retries=10)
    await user.should_not_see("avoir")
    await user.should_not_see("rembourser")
    _champ(user, "motif-annulation").set_value("Client malade")
    with user.scope(kind=ui.dialog, marker="confirmation-annulation"):
        user.find(kind=ui.button, content="Annuler la réservation").click()
    await user.should_see("Réservation annulée", retries=20)
    await user.should_see(marker="bandeau-statut-inactif")
    await user.should_see("Motif : Client malade")
    assert _champ(user, "bouton-facturer").enabled is True
    assert _champ(user, "occupant-reservation").enabled is True
    assert _champ(user, "ajouter-reglement").enabled is True

    # Occupation de ch1 par une autre résa -> la reprise ouvre la modale de conflit
    autre = creer_reservation(creer_client("Remplacant"))
    ajouter_sejour(autre, ch1, aujourd_hui, demain + timedelta(days=1), prix_nuit_centimes=9000)
    user.find("Reprendre").click()
    await user.should_see("Conflit de disponibilité", retries=20)
    await user.should_see("Chambre 801", retries=20)
    user.find(marker="confirmer-reprise-conflit").click()
    await user.should_see("Réservation reprise", retries=20)

    # Passage en No-show (modale simple sans frais, bandeau sans rappel OTA)
    user.find(marker="bouton-no-show").click()
    await user.should_see("Déclarer un no-show ?", retries=10)
    await user.should_not_see("frais")
    _champ(user, "motif-no-show").set_value("Absent 22h")
    user.find(marker="confirmer-no-show").click()
    await user.should_see("No-show déclaré", retries=20)
    badge = _champ(user, "badge-statut")
    assert badge.text == "No-show"
    assert badge._props.get("color") == "secondary-soft"
    await user.should_see("Motif : Absent 22h")
    await user.should_not_see("extranet")
    await user.should_not_see("WuBook n’envoie")
    assert _champ(user, "bouton-facturer").enabled is True
    assert _champ(user, "occupant-reservation").enabled is True

    # Liste /reservations : filtre par statut
    res_autre_ns = creer_reservation(creer_client("Autre NoShow"))
    ajouter_sejour(res_autre_ns, ch2, aujourd_hui, demain)
    declarer_no_show(res_autre_ns)
    await user.open("/reservations")
    await user.should_see(marker="filtre-statut-reservations", retries=20)
    tableau = next(iter(user.find(ui.table).elements))
    assert len(tableau.rows) == 4
    _champ(user, "filtre-statut-reservations").set_value("no_show")
    await user.should_see("2 réservations", retries=10)
    assert len(tableau.rows) == 2
    _champ(user, "filtre-statut-reservations").set_value("actives")
    await user.should_see("2 réservations", retries=10)


async def test_dialogue_sejour_enrichit_les_options_de_chambre(user: User) -> None:
    await _ouvrir_session(user, "dialogue-chambres@hotel-panorama.fr")
    type_double = creer_type_chambre("Double Statut")
    type_suite = creer_type_chambre("Suite Statut")
    virtuelle_double = creer_chambre_virtuelle(type_double, "VDS", 95, 65)

    ch_sejour = creer_chambre("901", 1, type_chambre_id=type_double)
    ch_virtuelle = creer_chambre("902", 2, type_chambre_id=type_suite, chambres_virtuelles_ids=[virtuelle_double])
    ch_autre_resa = creer_chambre("903", 3, type_chambre_id=type_suite)
    ch_meme_resa = creer_chambre("904", 4, type_chambre_id=type_double)
    ch_annulee = creer_chambre("905", 5, type_chambre_id=type_double)
    ch_bloquee = creer_chambre("906", 6, type_chambre_id=type_double)
    ch_plus_tard = creer_chambre("907", 7, type_chambre_id=type_double)

    definir_etat_chambre(ch_sejour, EtatChambre.pret)
    definir_etat_chambre(ch_virtuelle, EtatChambre.non_pret)
    definir_etat_chambre(ch_autre_resa, EtatChambre.pret)
    definir_etat_chambre(ch_meme_resa, EtatChambre.pret)
    definir_etat_chambre(ch_annulee, EtatChambre.pret)
    definir_etat_chambre(ch_bloquee, EtatChambre.non_pret)
    definir_etat_chambre(ch_plus_tard, EtatChambre.pret)

    debut, fin = date(2026, 11, 10), date(2026, 11, 12)
    reservation_id = creer_reservation(creer_client("STATUT DIALOGUE"))
    sejour_id = ajouter_sejour(
        reservation_id, ch_sejour, debut, fin, type_chambre_id=type_double, prix_nuit_centimes=9000
    )
    ajouter_sejour(reservation_id, ch_meme_resa, debut, fin, type_chambre_id=type_double, prix_nuit_centimes=9000)

    autre_resa = creer_reservation(creer_client("AUTRE OCCUPANT"))
    ajouter_sejour(autre_resa, ch_autre_resa, debut, debut + timedelta(days=1), prix_nuit_centimes=11000)
    ajouter_sejour(autre_resa, ch_plus_tard, fin, fin + timedelta(days=2), prix_nuit_centimes=9500)

    resa_annulee = creer_reservation(creer_client("RESA ANNULEE"))
    ajouter_sejour(resa_annulee, ch_annulee, debut, fin, prix_nuit_centimes=9000)
    annuler_reservation(resa_annulee)

    creer_evenement(
        date_debut=debut + timedelta(days=1),
        date_fin=debut + timedelta(days=1),
        importance=ImportanceEvenement.bloquant,
        bloquer_reservations=True,
        chambres_ids=[ch_bloquee],
    )

    def _options_par_id(select_chambre: ui.select) -> dict[int, dict]:
        return {select_chambre._values[item["value"]]: item for item in select_chambre._props["options"]}

    await user.open(url_reservation(reservation_id))
    user.find(marker=f"ligne-sejour-{sejour_id}").click()
    await user.should_see("Ligne de séjour · chambre 901", retries=20)

    select_chambre = _champ(user, "chambre-dialogue-ligne")
    assert isinstance(select_chambre, ui.select)
    assert select_chambre._props.get("dense") is True
    assert select_chambre._props.get("outlined") is True
    assert select_chambre._props.get("options-dense") is True
    template_option = select_chambre.slots["option"].template or ""
    assert 'name="close"' in template_option
    assert 'color="negative"' in template_option
    assert "bg-positive" in template_option
    assert "bg-warning" in template_option
    assert "text-positive" in template_option

    opts = _options_par_id(select_chambre)
    assert (opts[ch_sejour]["etat"], opts[ch_sejour]["etat_label"]) == ("pret", "Prête")
    assert opts[ch_sejour]["occupee"] is False
    assert opts[ch_sejour]["type_compatible"] is True

    assert (opts[ch_virtuelle]["etat"], opts[ch_virtuelle]["etat_label"]) == ("non_pret", "Non prête")
    assert opts[ch_virtuelle]["occupee"] is False
    assert opts[ch_virtuelle]["type_compatible"] is True

    assert opts[ch_autre_resa]["occupee"] is True
    assert opts[ch_autre_resa]["type_compatible"] is False
    assert opts[ch_meme_resa]["occupee"] is True
    assert opts[ch_meme_resa]["type_compatible"] is True
    assert opts[ch_annulee]["occupee"] is False
    assert opts[ch_bloquee]["occupee"] is True
    assert opts[ch_bloquee]["etat"] == "non_pret"
    assert opts[ch_plus_tard]["occupee"] is False

    # Prolonger le départ pour chevaucher ch_plus_tard met à jour occupee en direct.
    _champ(user, "depart-ligne").set_value("14/11/2026")
    for _ in range(40):
        if _options_par_id(select_chambre)[ch_plus_tard]["occupee"] is True:
            break
        await asyncio.sleep(0.05)
    assert _options_par_id(select_chambre)[ch_plus_tard]["occupee"] is True

    _champ(user, "depart-ligne").set_value("12/11/2026")
    for _ in range(40):
        if _options_par_id(select_chambre)[ch_plus_tard]["occupee"] is False:
            break
        await asyncio.sleep(0.05)
    assert _options_par_id(select_chambre)[ch_plus_tard]["occupee"] is False

    # Changer le type de chambre met immédiatement à jour la compatibilité.
    type_select = _champ(user, "type-sejour-modification")
    type_select.set_value(type_suite)
    opts = _options_par_id(select_chambre)
    assert opts[ch_sejour]["type_compatible"] is False
    assert opts[ch_virtuelle]["type_compatible"] is True
    assert opts[ch_autre_resa]["type_compatible"] is True

    type_select.set_value(None)
    assert all(item["type_compatible"] is False for item in _options_par_id(select_chambre).values())

    # Remettre le type puis sélectionner une chambre conserve toutes les métadonnées.
    type_select.set_value(type_double)
    select_chambre.set_value(ch_virtuelle)
    opts = _options_par_id(select_chambre)
    assert opts[ch_virtuelle]["etat"] == "non_pret"
    assert opts[ch_virtuelle]["type_compatible"] is True
    assert opts[ch_autre_resa]["occupee"] is True
    assert opts[ch_meme_resa]["occupee"] is True


async def test_onglet_echanges_paresseux_tri_filtre_detail_et_rafraichissement(
    user: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ma_receptionniste.echanges_email import (
        AdresseRecherchee,
        DetailEchangeEmail,
        DirectionEmail,
        EtatEchangesEmail,
        PieceJointeResume,
        ResultatEchangesEmail,
        ResumeEchangeEmail,
        SourceAdresseEmail,
    )
    from ma_receptionniste.pages.composants import echanges as echanges_ui

    appels_liste: list[tuple[str | None, str | None, bool, int]] = []
    appels_detail: list[str] = []

    msg_ancien = ResumeEchangeEmail(
        identifiant="imap:SU5CT1g=:1",
        message_id="m1@example.com",
        date=datetime(2026, 12, 16, 9, 0, tzinfo=UTC),
        direction=DirectionEmail.recu,
        expediteur_nom="Jean Dupont",
        expediteur_email="resa@example.com",
        destinataires=("contact@hotel-panorama.fr",),
        cc=(),
        objet="Demande d'arrivée tardive",
        apercu="Nous arriverons vers 22h.",
        apercu_tronque=False,
        a_pieces_jointes=False,
        non_lu=True,
        sources=(SourceAdresseEmail.reservation,),
    )
    msg_recent = ResumeEchangeEmail(
        identifiant="imap:SU5CT1g=:2",
        message_id="m2@example.com",
        date=datetime(2026, 12, 17, 15, 30, tzinfo=UTC),
        direction=DirectionEmail.envoye,
        expediteur_nom="Hôtel Panorama",
        expediteur_email="contact@hotel-panorama.fr",
        destinataires=("client@example.com",),
        cc=(),
        objet="Confirmation facture",
        apercu="Veuillez trouver votre facture…",
        apercu_tronque=True,
        a_pieces_jointes=True,
        non_lu=False,
        sources=(SourceAdresseEmail.client,),
    )

    def faux_lister(email_resa, email_client, *, hotel_id=None, forcer_rafraichissement=False, max_resultats=10):
        appels_liste.append((email_resa, email_client, forcer_rafraichissement, max_resultats))
        emails = []
        adresses = []
        if email_resa == "resa@example.com":
            adresses.append(AdresseRecherchee("resa@example.com", SourceAdresseEmail.reservation))
            emails.append(msg_ancien)
        if email_client == "client@example.com":
            adresses.append(AdresseRecherchee("client@example.com", SourceAdresseEmail.client))
            emails.append(msg_recent)
        if email_resa == "nouveau@example.com":
            adresses.append(AdresseRecherchee("nouveau@example.com", SourceAdresseEmail.reservation))
        emails.sort(key=lambda e: e.date, reverse=True)
        tronque = max_resultats <= 10 and email_resa == "resa@example.com" and email_client == "client@example.com"
        return ResultatEchangesEmail(
            etat=EtatEchangesEmail.ok,
            emails=tuple(emails),
            adresses_recherchees=tuple(adresses),
            tronque=tronque,
        )

    def faux_detail(identifiant: str, *, hotel_id=None) -> DetailEchangeEmail:
        appels_detail.append(identifiant)
        return DetailEchangeEmail(
            identifiant=identifiant,
            date=msg_recent.date,
            direction=DirectionEmail.envoye,
            expediteur_nom="Hôtel Panorama",
            expediteur_email="contact@hotel-panorama.fr",
            destinataires=("client@example.com",),
            cc=("direction@hotel-panorama.fr",),
            objet="Confirmation facture",
            texte="Bonjour, voici la facture.",
            html_sanitise="<p>Bonjour, voici la <b>facture</b>.</p>",
            pieces_jointes=(PieceJointeResume("facture-1.pdf", "application/pdf", 2048),),
        )

    monkeypatch.setattr(echanges_ui, "lister_echanges_reservation", faux_lister)
    monkeypatch.setattr(echanges_ui, "lire_detail_echange_email", faux_detail)

    await _ouvrir_session(user, "echanges-ui@hotel-panorama.fr")
    client_id = creer_client("DUPONT ECHANGES", email="client@example.com")
    reservation_id = creer_reservation(client_id)
    enregistrer_fiche(reservation_id, None, {"email_occupant": "resa@example.com"})

    await user.open(url_reservation(reservation_id))
    # Préchargement asynchrone dès l'ouverture : la fiche reste sur Notes mais l'onglet Échanges se met à jour seul.
    for _ in range(40):
        if _champ(user, "onglet-echanges")._props.get("label") == "Échanges (2+)":
            break
        await asyncio.sleep(0.05)
    assert _champ(user, "onglets-contacts").value == "notes"
    assert appels_liste == [("resa@example.com", "client@example.com", False, 10)]
    assert _champ(user, "onglet-echanges")._props.get("alert") == "accent"
    assert _champ(user, "onglet-echanges")._props["label"] == "Échanges (2+)"

    # Cliquer sur l'onglet n'émet aucun appel supplémentaire (déjà préchargé).
    user.find(marker="onglet-echanges").click()
    await user.should_see("Confirmation facture", retries=20)
    await user.should_see("Demande d'arrivée tardive")
    await user.should_see("Nous arriverons vers 22h.")
    await user.should_see("Veuillez trouver votre facture…")
    await user.should_see(marker="echange-voir-plus-1")
    assert len(appels_liste) == 1

    # Ordre naturel WhatsApp/SMS : plus ancien en haut (gauche), plus récent en bas (droite) + séparateurs de date.
    bulle_0 = _champ(user, "echange-item-0")
    bulle_1 = _champ(user, "echange-item-1")
    assert "justify-start" in bulle_0.parent_slot.parent._classes
    assert "justify-end" in bulle_1.parent_slot.parent._classes
    assert any(getattr(e, "text", "") == "Demande d'arrivée tardive" for e in bulle_0.descendants())
    assert any(getattr(e, "text", "") == "Confirmation facture" for e in bulle_1.descendants())
    assert len(list(user.find(marker="echange-separateur-date").elements)) == 2

    # Bouton "Charger les échanges plus anciens" passe la limite de 10 à 20.
    user.find(marker="echanges-charger-plus").click()
    for _ in range(40):
        if len(appels_liste) >= 2:
            break
        await asyncio.sleep(0.05)
    assert appels_liste[-1] == ("resa@example.com", "client@example.com", False, 20)
    await user.should_not_see(marker="echanges-charger-plus", retries=15)
    assert _champ(user, "onglet-echanges")._props["label"] == "Échanges (2)"

    # Filtre par source : Email résa uniquement.
    _champ(user, "echanges-filtre-source").set_value("reservation")
    await user.should_not_see("Confirmation facture", retries=15)
    assert len(list(user.find(marker="echange-separateur-date").elements)) == 1

    # Retour sur Tous puis ouverture de la modale de détail + bascule HTML sandboxée.
    _champ(user, "echanges-filtre-source").set_value("tous")
    await user.should_see("Confirmation facture", retries=15)
    user.find(marker="echange-item-1").click()
    await user.should_see(marker="dialogue-detail-echange", retries=20)
    await user.should_see("Bonjour, voici la facture.", retries=20)
    await user.should_see("facture-1.pdf (2,0 Ko)")
    assert appels_detail == ["imap:SU5CT1g=:2"]

    user.find(marker="detail-echange-bascule-html").click()
    await user.should_see("Afficher le texte brut", retries=15)
    iframe = _champ(user, "detail-echange-iframe-html")
    assert iframe._props["sandbox"] == ""
    assert iframe._props["referrerpolicy"] == "no-referrer"
    assert "<b>facture</b>" in iframe._props["srcdoc"]
    user.find("Fermer").click()

    # Actualisation forcée.
    user.find(marker="echanges-actualiser").click()
    for _ in range(40):
        if any(a[2] is True for a in appels_liste):
            break
        await asyncio.sleep(0.05)
    assert appels_liste[-1] == ("resa@example.com", "client@example.com", True, 20)
    await user.should_see("Confirmation facture", retries=15)

    # Édition de email-reservation avec Échanges ouvert -> rafraîchissement auto (limite réinitialisée).
    _champ(user, "email-reservation").set_value("nouveau@example.com")
    user.find(marker="email-reservation").trigger("blur")
    for _ in range(40):
        if any(a[0] == "nouveau@example.com" for a in appels_liste):
            break
        await asyncio.sleep(0.05)
    assert appels_liste[-1] == ("nouveau@example.com", "client@example.com", False, 10)
    for _ in range(40):
        if _champ(user, "onglet-echanges")._props["label"] == "Échanges (1)":
            break
        await asyncio.sleep(0.05)
    assert _champ(user, "onglet-echanges")._props["label"] == "Échanges (1)"
    assert _champ(user, "onglet-echanges")._props.get("alert") == "accent"

    # Déliaison du client -> rafraîchissement auto sans email client, pastille retirée quand 0 échange.
    user.find(marker="delier-client").click()
    await user.should_see("Délier le client ?", retries=15)
    with user.scope(kind=ui.dialog, marker="confirmation-delier-client"):
        user.find(kind=ui.button, content="Délier").click()
    for _ in range(40):
        if appels_liste[-1][:2] == ("nouveau@example.com", None):
            break
        await asyncio.sleep(0.05)
    assert appels_liste[-1][:2] == ("nouveau@example.com", None)
    await user.should_see("Aucun e-mail trouvé pour ces adresses.", retries=15)
    assert _champ(user, "onglet-echanges")._props["label"] == "Échanges"
    assert not _champ(user, "onglet-echanges")._props.get("alert")


async def test_onglet_echanges_etats_sans_adresse_non_configure_et_erreur_reessayer(
    user: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ma_receptionniste.echanges_email import EtatEchangesEmail, ResultatEchangesEmail
    from ma_receptionniste.pages.composants import echanges as echanges_ui

    scenarios = iter(
        [
            ResultatEchangesEmail(
                etat=EtatEchangesEmail.aucune_adresse,
                emails=(),
                adresses_recherchees=(),
                message="Renseignez un email sur la réservation ou la fiche client pour afficher les échanges.",
            ),
            ResultatEchangesEmail(
                etat=EtatEchangesEmail.lecture_non_configuree,
                emails=(),
                adresses_recherchees=(),
                message="La réception IMAP n’est pas configurée sur ce compte e-mail (envoi seul).",
            ),
            ResultatEchangesEmail(
                etat=EtatEchangesEmail.erreur_lecture,
                emails=(),
                adresses_recherchees=(),
                message="Serveur IMAP temporairement indisponible.",
            ),
            ResultatEchangesEmail(
                etat=EtatEchangesEmail.ok,
                emails=(),
                adresses_recherchees=(),
            ),
        ]
    )

    monkeypatch.setattr(echanges_ui, "lister_echanges_reservation", lambda *a, **kw: next(scenarios))

    await _ouvrir_session(user, "echanges-etats@hotel-panorama.fr")
    reservation_id = creer_reservation()
    await user.open(url_reservation(reservation_id))

    user.find(marker="onglet-echanges").click()
    await user.should_see(
        "Renseignez un email sur la réservation ou la fiche client pour afficher les échanges.", retries=20
    )
    assert not _champ(user, "onglet-echanges")._props.get("alert")

    # Réouvre la même réservation pour vérifier l'état lecture_non_configuree.
    await user.open(url_reservation(reservation_id))
    user.find(marker="onglet-echanges").click()
    await user.should_see("La réception IMAP n’est pas configurée sur ce compte e-mail (envoi seul).", retries=20)
    assert not _champ(user, "onglet-echanges")._props.get("alert")

    # Réouvre pour vérifier l'état erreur_lecture + bouton Réessayer.
    await user.open(url_reservation(reservation_id))
    user.find(marker="onglet-echanges").click()
    await user.should_see("Serveur IMAP temporairement indisponible.", retries=20)
    assert not _champ(user, "onglet-echanges")._props.get("alert")
    user.find(marker="echanges-reessayer").click()
    await user.should_see("Aucun e-mail trouvé pour ces adresses.", retries=20)
    assert not _champ(user, "onglet-echanges")._props.get("alert")
