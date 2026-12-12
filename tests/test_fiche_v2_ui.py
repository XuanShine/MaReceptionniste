import asyncio
from datetime import date, datetime, timedelta
from uuid import uuid4

import pytest
from nicegui import ui
from nicegui.testing import User

from ma_receptionniste.auth import EmailDejaUtilise, register_user
from ma_receptionniste.consultations import ecran_parametres, fiche_sejour, lister_clients, uuid_reservation
from ma_receptionniste.db import get_session
from ma_receptionniste.etiquettes import creer_etiquette
from ma_receptionniste.facturation import (
    IdentiteFacturation,
    destinataire_de_sejour,
    emettre_facture,
    enregistrer_identite,
    preparer_apercu,
)
from ma_receptionniste.models import (
    Chambre,
    EtatChambre,
    FormeJuridique,
    ModeReglement,
    RegimeTVA,
    Reservation,
    StatutCollecteTaxe,
    StatutReservation,
)
from ma_receptionniste.saisie import (
    ajouter_consommation,
    ajouter_sejour,
    creer_chambre,
    creer_client,
    creer_produit,
    creer_reservation,
    creer_type_chambre,
)

EMAIL = "fiche-v2@hotel-panorama.fr"
MOT_DE_PASSE = "panorama-fiche-v2"


def _url_v2(reservation_id: int) -> str:
    reservation_uuid = uuid_reservation(reservation_id)
    assert reservation_uuid is not None
    return f"/reservations-v2/{reservation_uuid}"


def _champ(user: User, marker: str):
    return next(iter(user.find(marker=marker).elements))


async def _champ_actif(user: User, marker: str):
    async with asyncio.timeout(3):
        while not (champ := _champ(user, marker)).enabled:
            await asyncio.sleep(0.01)
    return champ


async def _attendre_dialogue(user: User, marker: str) -> ui.dialog:
    async with asyncio.timeout(3):
        while not (dialogue := _champ(user, marker)).value:
            await asyncio.sleep(0.01)
    return dialogue


def _type_single_bb() -> int:
    connus = {ligne["libelle"]: ligne["id"] for ligne in ecran_parametres()["types"]}
    if "Single BB" in connus:
        return connus["Single BB"]
    return creer_type_chambre("Single BB")


async def _ouvrir_session(user: User, email: str = EMAIL) -> None:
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


def _identite_facturation() -> None:
    enregistrer_identite(
        IdentiteFacturation(
            nom_commercial="Hôtel Panorama",
            denomination="Panorama SAS",
            forme_juridique=FormeJuridique.sas,
            capital_centimes=1_000_000,
            adresse_siege="1 quai du Port\n29200 Brest",
            adresse_facturation=None,
            siren="123456789",
            siret="12345678900012",
            immatriculation="RCS Brest",
            numero_tva="FR12123456789",
            regime_tva=RegimeTVA.assujetti,
            taux_hebergement_pour_mille=100,
            delai_paiement_jours=0,
            conditions_paiement=None,
            escompte=None,
            penalites=None,
        )
    )


def _entrees_ctrl_z(user: User) -> list[str]:
    conteneur = _champ(user, "menu-ctrl-z")
    return [
        element.text
        for element in conteneur.descendants()
        if isinstance(element, ui.label) and any(m.startswith("entree-ctrl-z-") for m in element._markers)
    ]


async def test_menu_navigation_et_etats_vides_v2(user: User) -> None:
    await _ouvrir_session(user, "nav-v2@hotel-panorama.fr")
    await user.should_see("Détails Réservation 2")
    hrefs_avant = {lien.props.get("href") for lien in user.find(ui.link).elements}
    assert not any(href and href.startswith("/reservations-v2/") for href in hrefs_avant)

    await user.open("/reservations-v2")
    await user.should_see("Aucune réservation sélectionnée.", retries=20)

    await user.open("/reservations-v2/00000000-0000-0000-0000-000000000000")
    await user.should_see("Cette réservation n'existe pas.", retries=20)

    reservation_id = creer_reservation(creer_client("NAV CLIENT"))
    chemin_v2 = _url_v2(reservation_id)
    await user.open(chemin_v2)
    await user.should_see("NAV CLIENT", retries=20)

    hrefs_apres = {lien.props.get("href") for lien in user.find(ui.link).elements}
    assert chemin_v2 in hrefs_apres

    await user.open("/reservations-v2")
    await user.should_see("NAV CLIENT", retries=20)

    user.find(marker="fiche2-vue-classique").click()
    await user.should_see("Fiche séjour", retries=20)
    await user.should_see("NAV CLIENT")


async def test_hero_folio_permanent_et_logistique_v2(user: User) -> None:
    await _ouvrir_session(user, "hero-folio-v2@hotel-panorama.fr")
    client_id = creer_client("LE CLOEREC", pays="France")
    reservation_id = creer_reservation(client_id)
    chambre_id = creer_chambre(f"406-{reservation_id}", 1, type_chambre_id=_type_single_bb())
    hier = date.today() - timedelta(days=1)
    sejour_id = ajouter_sejour(
        reservation_id,
        chambre_id,
        hier,
        hier + timedelta(days=2),
        adultes=2,
        enfants=1,
        prix_nuit_centimes=6882,
    )
    ajouter_consommation(reservation_id, "Petit-déjeuner", 2, 1200)
    with get_session() as session:
        resa = session.get(Reservation, reservation_id)
        resa.rcode = 1793181697
        session.add(resa)
        session.commit()

    await user.open(_url_v2(reservation_id))
    await user.should_see("LE CLOEREC", retries=20)
    # Le Hero et le Folio sont visibles immédiatement sans changer d'onglet.
    assert _champ(user, "fiche2-titre").text == "LE CLOEREC"
    sous_titre = _champ(user, "fiche2-sous-titre").text
    assert f"Réservation n° {reservation_id}" in sous_titre
    assert "2 nuits" in sous_titre
    assert "2 ad., 1 enf." in sous_titre
    assert f"Ch. 406-{reservation_id}" in sous_titre
    assert _champ(user, "rcode-reservation").text == "1793181697"

    # Folio : 2 * 68,82 € = 137,64 € hébergement + 8,00 € taxe + 24,00 € conso = 169,64 € total.
    with user.scope(marker="fiche2-folio"):
        await user.should_see("137,64\u00a0€")
        await user.should_see("8,00\u00a0€")
        await user.should_see("24,00\u00a0€")
        await user.should_see("169,64\u00a0€")
        await user.should_see("Solde dû")
        await user.should_see("Reste à régler")

    # Édition des champs Logistique & Canal au blur.
    _champ(user, "heure-check-in").set_value("14h30")
    user.find(marker="heure-check-in").trigger("blur")
    _champ(user, "heure-check-out").set_value("11:00")
    user.find(marker="heure-check-out").trigger("keydown.enter")
    _champ(user, "partenaire-reservation").set_value("Booking.com")
    user.find(marker="partenaire-reservation").trigger("blur")
    _champ(user, "numero-partenaire-reservation").set_value("BK-778899")
    user.find(marker="numero-partenaire-reservation").trigger("blur")

    for _ in range(40):
        resa = fiche_sejour(reservation_id)["reservation"]
        if (
            resa["heure_check_in"] == "14:30"
            and resa["heure_check_out"] == "11:00"
            and resa["partenaire"] == "Booking.com"
            and resa["numero_reservation_partenaire"] == "BK-778899"
        ):
            break
        await asyncio.sleep(0.05)

    resa = fiche_sejour(reservation_id)["reservation"]
    assert resa["heure_check_in"] == "14:30"
    assert resa["heure_check_out"] == "11:00"
    assert resa["partenaire"] == "Booking.com"
    assert resa["numero_reservation_partenaire"] == "BK-778899"
    assert "Booking.com" in _champ(user, "fiche2-sous-titre").text

    # Passage Confirmé -> En cours depuis le Hero coche Arrivé sur le séjour.
    _champ(user, "fiche2-statut").set_value(StatutReservation.en_cours.value)
    for _ in range(40):
        fiche = fiche_sejour(reservation_id)
        if fiche["reservation"]["statut"] == StatutReservation.en_cours and _champ(
            user, f"arrive-sejour-{sejour_id}"
        ).value:
            break
        await asyncio.sleep(0.05)
    assert fiche_sejour(reservation_id)["lignes"][0]["arrive"] is True
    assert _champ(user, f"arrive-sejour-{sejour_id}").value is True


async def test_separation_occupant_et_fiche_client_v2(user: User) -> None:
    await _ouvrir_session(user, "clients-v2@hotel-panorama.fr")
    connu = creer_client(
        "ZÉPHYRIN",
        telephone="0611223344",
        email="zephyrin@hotel.fr",
        pays="Espagne",
        adresse="2 rue des Pins",
        notes="Client calme",
    )
    reservation_id = creer_reservation()

    await user.open(_url_v2(reservation_id))
    await user.should_see(marker="fiche2-client-vide", retries=20)
    await user.should_see("Aucune fiche client rattachée.")
    assert _champ(user, "notes-client").enabled is False
    await user.should_see("Rattachez un client pour enregistrer des notes client.")

    # Les champs de l'occupant sont indépendants et actifs même sans fiche client.
    _champ(user, "occupant-reservation").set_value("Zéphyrin")
    user.find(marker="occupant-reservation").trigger("blur")
    _champ(user, "telephone-reservation").set_value("0699887766")
    user.find(marker="telephone-reservation").trigger("blur")
    _champ(user, "email-reservation").set_value("occupant@hotel.fr")
    user.find(marker="email-reservation").trigger("blur")

    for _ in range(40):
        resa = fiche_sejour(reservation_id)["reservation"]
        if (
            resa["nom_occupant"] == "Zéphyrin"
            and resa["telephone_occupant"] == "0699887766"
            and resa["email_occupant"] == "occupant@hotel.fr"
        ):
            break
        await asyncio.sleep(0.05)

    # Rattachement d'un client existant via le bouton dédié.
    user.find(marker="fiche2-lier-client").click()
    await user.should_see(marker=f"resultat-client-{connu}", retries=20)
    user.find(marker=f"resultat-client-{connu}").click()

    for _ in range(40):
        if fiche_sejour(reservation_id)["client"]["id"] == connu:
            break
        await asyncio.sleep(0.05)

    await user.should_not_see(marker="fiche2-client-vide")
    await user.should_see(marker="fiche2-client-id")
    assert _champ(user, "nom-client").value == "ZÉPHYRIN"
    assert _champ(user, "pays-client").value == "Espagne"
    assert _champ(user, "telephone-client").value == "0611223344"
    assert _champ(user, "email-client").value == "zephyrin@hotel.fr"
    assert _champ(user, "adresse-client").value == "2 rue des Pins"
    assert _champ(user, "notes-client").enabled is True
    assert _champ(user, "notes-client").value == "Client calme"
    await user.should_see(marker="fiche2-banniere-notes")

    # Validation : nom client obligatoire -> rétablissement.
    _champ(user, "nom-client").set_value("")
    user.find(marker="nom-client").trigger("blur")
    await user.should_see("Le nom du client est obligatoire", retries=20)
    assert _champ(user, "nom-client").value == "ZÉPHYRIN"

    # Création d'un nouveau client via Changer de client.
    user.find(marker="fiche2-changer-client").click()
    _champ(user, "recherche-client").set_value("DURAND V2")
    await user.should_see("Aucun client ne correspond", retries=20)
    user.find(marker="creer-client").click()
    await user.should_see("Client créé", retries=20)
    for _ in range(40):
        if fiche_sejour(reservation_id)["client"]["nom"] == "DURAND V2":
            break
        await asyncio.sleep(0.05)
    cree_id = fiche_sejour(reservation_id)["client"]["id"]
    assert _champ(user, "nom-client").value == "DURAND V2"

    # Déliaison avec confirmation (annuler puis confirmer).
    user.find(marker="delier-client").click()
    with user.scope(kind=ui.dialog, marker="confirmation-delier-client"):
        user.find(kind=ui.button, content="Retour").click()
    assert fiche_sejour(reservation_id)["client"]["id"] == cree_id

    user.find(marker="delier-client").click()
    with user.scope(kind=ui.dialog, marker="confirmation-delier-client"):
        user.find(kind=ui.button, content="Délier").click()
    await user.should_see("Client délié", retries=20)
    await user.should_see(marker="fiche2-client-vide", retries=20)
    assert _champ(user, "notes-client").enabled is False
    assert fiche_sejour(reservation_id)["client"]["id"] is None
    assert any(client["id"] == cree_id for client in lister_clients())


async def test_sejours_modale_etiquettes_taxes_et_suppression_v2(user: User) -> None:
    await _ouvrir_session(user, "sejours-v2@hotel-panorama.fr")
    type_base = _type_single_bb()
    type_suite = creer_type_chambre("Suite V2")
    chambre_1 = creer_chambre("101-V2", 1, type_chambre_id=type_base)
    chambre_2 = creer_chambre("102-V2", 2, type_chambre_id=type_suite)
    tag_vip = creer_etiquette("VIP", "#f59e0b")
    reservation_id = creer_reservation(creer_client("FAMILLE MOREAU"))

    await user.open(_url_v2(reservation_id))
    await user.should_see("Aucune chambre sur cette réservation.", retries=20)

    # Ajout d'un séjour via la modale dédiée.
    user.find(marker="fiche2-ajouter-sejour").click()
    await _attendre_dialogue(user, "fiche2-dialogue-ajout-sejour")
    _champ(user, "fiche2-chambre-ajout-sejour").set_value(chambre_1)
    assert _champ(user, "fiche2-type-ajout-sejour").value == type_base
    _champ(user, "fiche2-arrivee-ajout-sejour").set_value("10/06/2026")
    _champ(user, "fiche2-depart-ajout-sejour").set_value("12/06/2026")
    _champ(user, "fiche2-prix-total-ajout-sejour").set_value(160)
    assert _champ(user, "fiche2-prix-nuit-ajout-sejour").value == 80.0
    user.find(marker="fiche2-valider-ajout-sejour").click()
    await user.should_see("Séjour ajouté", retries=20)
    await user.should_see("Séjours (1)", retries=20)

    sejour_1 = fiche_sejour(reservation_id)["lignes"][0]["id"]
    await user.should_see(marker=f"ligne-sejour-{sejour_1}")
    # 160,00 € hébergement + 4,00 € taxe = 164,00 €
    with user.scope(marker="fiche2-folio"):
        await user.should_see("164,00\u00a0€")

    # Bascule Arrivé sur la carte séjour.
    _champ(user, f"arrive-sejour-{sejour_1}").set_value(True)
    for _ in range(40):
        if fiche_sejour(reservation_id)["lignes"][0]["arrive"]:
            break
        await asyncio.sleep(0.05)
    with get_session() as session:
        assert session.get(Chambre, chambre_1).etat == EtatChambre.non_pret

    # Modification via clic sur la carte séjour.
    user.find(marker=f"ligne-sejour-{sejour_1}").click()
    await user.should_see("Ligne de séjour · chambre 101-V2", retries=20)
    _champ(user, "chambre-dialogue-ligne").set_value(chambre_2)
    _champ(user, "type-sejour-modification").set_value(type_suite)
    user.find(marker="enregistrer-ligne").click()
    await user.should_see("Ligne modifiée", retries=20)
    await user.should_see("Ch. 102-V2")
    await user.should_see("Suite V2")

    # Étiquette : visible sur la carte séjour ET dans le Hero.
    user.find(marker=f"etiquettes-sejour-{sejour_1}").click()
    await _attendre_dialogue(user, "dialogue-etiquettes-sejour")
    with user.scope(kind=ui.dialog, marker="dialogue-etiquettes-sejour"):
        user.find(marker=f"ajouter-etiquette-sejour-{tag_vip}").click()
        await user.should_see(marker=f"retirer-etiquette-sejour-{tag_vip}")
        user.find("Fermer").click()
    await user.should_see(marker=f"fiche2-etiquette-sejour-{sejour_1}-{tag_vip}", retries=20)
    await user.should_see(marker=f"etiquette-entete-{tag_vip}", retries=20)

    # Taxes de séjour : ouverture via la puce TS et passage en exonérée, puis recalcul.
    user.find(marker=f"fiche2-puce-taxe-{sejour_1}").click()
    await user.should_see("Taxes de séjour · chambre 102-V2", retries=20)
    tid = fiche_sejour(reservation_id)["lignes"][0]["taxes_sejour"][0]["id"]
    _champ(user, f"statut-taxe-fiche-{tid}").set_value(StatutCollecteTaxe.exoneree.value)
    _champ(user, f"motif-taxe-fiche-{tid}").set_value("Exonéré test")
    user.find(marker=f"enregistrer-taxe-fiche-{tid}").click()
    await user.should_see("Taxe de séjour enregistrée", retries=20)
    user.find("Fermer").click()
    with user.scope(marker="fiche2-folio"):
        await user.should_see("160,00\u00a0€")

    user.find(marker=f"taxes-sejour-{sejour_1}").click()
    await _attendre_dialogue(user, "dialogue-taxes-sejour")
    user.find(marker="resynchroniser-taxes-sejour").click()
    await user.should_see("Taxe de séjour recalculée", retries=20)
    user.find("Fermer").click()
    with user.scope(marker="fiche2-folio"):
        await user.should_see("164,00\u00a0€")

    # Ajout d'un deuxième séjour puis suppression du premier.
    user.find(marker="fiche2-ajouter-sejour").click()
    await _attendre_dialogue(user, "fiche2-dialogue-ajout-sejour")
    _champ(user, "fiche2-chambre-ajout-sejour").set_value(chambre_1)
    _champ(user, "fiche2-prix-nuit-ajout-sejour").set_value(50)
    user.find(marker="fiche2-valider-ajout-sejour").click()
    await user.should_see("Séjours (2)", retries=20)

    user.find(marker=f"supprimer-sejour-{sejour_1}").click()
    with user.scope(kind=ui.dialog, marker="confirmation-suppression-sejour"):
        user.find(kind=ui.button, content="Supprimer").click()
    await user.should_see("Séjour supprimé", retries=20)
    await user.should_see("Séjours (1)")
    await user.should_not_see(marker=f"ligne-sejour-{sejour_1}")


async def test_consommations_reglements_factures_notes_journal_et_annulation_v2(
    user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ma_receptionniste.pages import fiche_v2 as page_fiche_v2

    monkeypatch.setattr(page_fiche_v2, "heure_locale", lambda moment: datetime(2026, 12, 1, 10, 5))
    _identite_facturation()
    await _ouvrir_session(user, "complet-v2@hotel-panorama.fr")

    cafe = creer_produit("Café V2", 250)
    dej = creer_produit("Petit-dej V2", 1000, recurrent=True)
    client_id = creer_client("DUPONT V2", email="dupont@hotel.fr", adresse="1 rue Verte\n29200 Brest")
    reservation_id = creer_reservation(client_id)
    chambre_id = creer_chambre("301-V2", 1, type_chambre_id=_type_single_bb())
    debut = date(2026, 9, 1)
    ajouter_sejour(reservation_id, chambre_id, debut, debut + timedelta(days=2), prix_nuit_centimes=5000)

    # Émettre une facture initiale sur l'hébergement (104,00 €) pour vérifier l'onglet Factures et le bloc Folio.
    dest = destinataire_de_sejour(reservation_id)
    apercu = preparer_apercu(reservation_id, dest)
    facture_emise = emettre_facture(apercu, uuid4())

    await user.open(_url_v2(reservation_id))
    await user.should_see("DUPONT V2", retries=20)
    await user.should_see("Factures (1)")
    with user.scope(marker="fiche2-folio"):
        await user.should_see(f"Facture n° {facture_emise.numero}")
        await user.should_see("104,00\u00a0€")

    # 1. Consommations : produit unitaire, modification au changement d'onglet, produit récurrent, suppression.
    user.find("Consommations (0)").click()
    _champ(user, "produit-consommation").set_value(cafe)
    user.find(marker="ajouter-consommation").click()
    await user.should_see("Consommation ajoutée", retries=20)
    conso_id = fiche_sejour(reservation_id)["consommations"][0]["id"]

    # Modification quantité sans blur -> purge au clic sur Encaisser.
    _champ(user, f"quantite-ligne-{conso_id}").set_value(4)
    user.find(marker="fiche2-encaisser").click()
    assert _champ(user, "fiche2-onglets-workspace").value == "reglements"
    for _ in range(40):
        fiche = fiche_sejour(reservation_id)
        if fiche["consommations"][0]["quantite"] == 4 and _champ(user, "montant-reglement").value == 114.0:
            break
        await asyncio.sleep(0.05)
    # 104,00 € + 4 * 2,50 € = 114,00 €
    with user.scope(marker="fiche2-folio"):
        await user.should_see("114,00\u00a0€")

    # Produit récurrent + décochage d'une date + suppression.
    user.find("Consommations (1)").click()
    _champ(user, "produit-consommation").set_value(dej)
    user.find(marker="ajouter-consommation").click()
    await user.should_see("Consommations (2)", retries=20)
    dej_id = next(c["id"] for c in fiche_sejour(reservation_id)["consommations"] if c["libelle"] == "Petit-dej V2")
    user.find(marker=f"ouvrir-suivi-{dej_id}").click()
    case_marker = f"case-suivi-{dej_id}|301-V2|{debut.isoformat()}"
    await user.should_see(marker=case_marker, retries=20)
    user.find(marker=case_marker).click()
    for _ in range(40):
        ligne_dej = next(c for c in fiche_sejour(reservation_id)["consommations"] if c["id"] == dej_id)
        if ligne_dej["quantite"] == 1:
            break
        await asyncio.sleep(0.05)
    user.find(marker=f"supprimer-consommation-{dej_id}").click()
    with user.scope(kind=ui.dialog, marker="confirmation-suppression-consommation"):
        user.find(kind=ui.button, content="Supprimer").click()
    await user.should_see("Consommations (1)", retries=20)

    # 2. Règlements : Solder, encaissement total, puis vérification Folio "Soldé".
    user.find("Règlements (0)").click()
    _champ(user, "montant-reglement").set_value(10)
    user.find(marker="fiche2-solder-montant").click()
    assert _champ(user, "montant-reglement").value == 114.0
    _champ(user, "mode-reglement").set_value(ModeReglement.virement.value)
    user.find(marker="ajouter-reglement").click()
    await user.should_see("Règlement enregistré", retries=20)
    await user.should_see("Règlements (1)")
    with user.scope(marker="fiche2-folio"):
        await user.should_see("Soldé")
        await user.should_see("100\u00a0% réglé")
    await user.should_not_see(marker="fiche2-encaisser")

    # 3. Notes & Facturation : bandeau aperçu + rappel dans Factures.
    _champ(user, "notes-reservation").set_value("Arrivée tardive 23h30")
    user.find(marker="notes-reservation").trigger("blur")
    await user.should_see(marker="fiche2-banniere-notes", retries=20)
    with user.scope(marker="fiche2-banniere-notes"):
        await user.should_see("Arrivée tardive 23h30")

    _champ(user, "fiche2-onglets-notes").set_value("facturation")
    _champ(user, "facturation-reservation").set_value("Facturer société Panorama")
    user.find(marker="facturation-reservation").trigger("blur")
    for _ in range(40):
        if fiche_sejour(reservation_id)["reservation"]["facturation"] == "Facturer société Panorama":
            break
        await asyncio.sleep(0.05)

    user.find("Factures (1)").click()
    await user.should_see("Facturer société Panorama", retries=20)
    await user.should_see("DUPONT V2")

    # 4. Journal & CTRL Z.
    user.find("Journal (").click()
    _champ(user, "fiche2-note-journal").set_value("Clé remise au client")
    user.find(marker="fiche2-ajouter-note-journal").click()
    await user.should_see("Note ajoutée au journal", retries=20)
    await user.should_see("Clé remise au client")
    assert any("Journal - Note - Ajout - Clé remise au client" in txt for txt in _entrees_ctrl_z(user))

    # 5. Annulation et reprise depuis le bandeau Hero.
    user.find(marker="fiche2-annuler-reservation").click()
    with user.scope(kind=ui.dialog, marker="fiche2-confirmation-annulation"):
        user.find(kind=ui.button, content="Annuler la réservation").click()
    await user.should_see("Réservation annulée", retries=20)
    await user.should_see(marker="fiche2-banniere-annulee", retries=20)
    await user.should_see(marker="fiche2-statut-badge")
    assert _champ(user, "fiche2-facturer").enabled is False

    user.find(marker="fiche2-reprendre-banniere").click()
    await user.should_see("Réservation reprise", retries=20)
    await user.should_not_see(marker="fiche2-banniere-annulee")
    await user.should_see(marker="fiche2-statut")
    assert _champ(user, "fiche2-facturer").enabled is True
