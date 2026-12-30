"""Écritures de la fiche séjour, appelées comme le font les pages, et ce que la fiche relit ensuite."""

from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session

from ma_receptionniste import saisie as module_saisie
from ma_receptionniste.consultations import (
    chambres_occupees,
    charger_planning,
    conflits_sejours,
    ecran_parametres,
    fiche_sejour,
    libelle_client,
    lister_chambres,
    lister_reservations,
    normaliser_nom,
    rechercher_clients,
)
from ma_receptionniste.db import get_session
from ma_receptionniste.etiquettes import ajouter_etiquette_sejour, creer_etiquette
from ma_receptionniste.evenements import creer_evenement
from ma_receptionniste.facturation import (
    IdentiteFacturation,
    destinataire_de_sejour,
    email_du_sejour,
    enregistrer_identite,
)
from ma_receptionniste.models import (
    Chambre,
    ChambreTarif,
    ChambreVirtuelle,
    EtatChambre,
    FormeJuridique,
    ImportanceEvenement,
    ModeCalculTaxeSejour,
    ModeReglement,
    NatureHebergement,
    RegimeTVA,
    Reservation,
    Sejour,
    StatutCollecteTaxe,
    StatutReservation,
    TypeChambre,
    User,
)
from ma_receptionniste.photos_types import ajouter_photo
from ma_receptionniste.saisie import (
    CatalogueInvalide,
    FicheInvalide,
    ReglementInvalide,
    ResultatSeparationSejour,
    ajouter_consommation,
    ajouter_consommation_produit,
    ajouter_reglement,
    ajouter_sejour,
    annuler_reservation,
    annuler_suppression_chambre_virtuelle,
    annuler_suppression_type_chambre,
    attribuer_chambres_virtuelles,
    attribuer_type_chambre,
    conflits_reprise,
    creer_chambre,
    creer_chambre_virtuelle,
    creer_client,
    creer_occupation_chambre,
    creer_produit,
    creer_reservation,
    creer_type_chambre,
    declarer_no_show,
    definir_arrivee_sejour,
    dupliquer_reservation,
    dupliquer_sejour,
    enregistrer_chambre_virtuelle,
    enregistrer_fiche,
    enregistrer_type_chambre,
    facturer,
    modifier_chambre_consommation,
    modifier_dates_consommation,
    modifier_etage_chambre,
    modifier_occupation_chambre,
    modifier_reglement,
    modifier_sejour,
    renommer_type_chambre,
    reprendre_reservation,
    separer_sejour,
    supprimer_chambre_virtuelle,
    supprimer_occupation_chambre,
    supprimer_reglement,
    supprimer_sejour,
    supprimer_type_chambre,
)
from ma_receptionniste.sejours import SejourInvalide, enregistrer_sejour
from ma_receptionniste.stockage import obtenir_stockage
from ma_receptionniste.taxes_sejour import (
    ajouter_taxe_sejour_au_sejour,
    creer_taxe_sejour,
    lister_taxes_sejour,
    modifier_taxe_sejour,
    modifier_taxe_sejour_du_sejour,
)

ARRIVEE = date(2026, 10, 18)
DEPART = date(2026, 10, 20)


@pytest.fixture
def reception(base) -> int:
    with Session(base) as session:
        user = User(email="reception@hotel-panorama.fr", nom="Réception", password_hash="x")
        session.add(user)
        session.commit()
        return user.id


def nouvelle_reservation() -> int:
    return creer_reservation(creer_client("LE CLOEREC"))


def descriptions(reservation_id: int) -> list[str]:
    return [note["description"] for note in fiche_sejour(reservation_id)["historique"]]


def test_reservation_sans_client_consultable_et_modifiable(base) -> None:
    with Session(base) as session:
        reservation = Reservation()
        session.add(reservation)
        session.commit()
        reservation_id = reservation.id

    chambre = creer_chambre("101", 1)
    ajouter_sejour(reservation_id, chambre, ARRIVEE, DEPART)
    enregistrer_fiche(reservation_id, None, {"nom_occupant": "Martin"})

    assert fiche_sejour(reservation_id)["client"]["id"] is None
    assert lister_reservations()[0]["client"] == "Martin"
    assert charger_planning(ARRIVEE, DEPART)["sejours"][0]["nom"] == "Martin"
    assert destinataire_de_sejour(reservation_id).nom == "Martin"
    assert email_du_sejour(reservation_id) == ""

    client_id = creer_client("MARTIN")
    enregistrer_fiche(reservation_id, None, {}, client_id)
    assert fiche_sejour(reservation_id)["client"]["id"] == client_id


def test_affectations_virtuelles_multiples_partagees_et_independantes_du_type(base) -> None:
    double = creer_type_chambre("Double")
    suite = creer_type_chambre("Suite")
    v1 = creer_chambre_virtuelle(double, "V1", 80, 50)
    v2 = creer_chambre_virtuelle(suite, "V2", 90, 60)
    chambre1 = creer_chambre("101", 1, type_chambre_id=double, chambres_virtuelles_ids=[v1, v2, v1])
    chambre2 = creer_chambre("102", 2, chambres_virtuelles_ids=[v1])
    chambre3 = creer_chambre("103", 3)

    chambres = {ligne["id"]: ligne for ligne in ecran_parametres()["chambres"]}
    assert set(chambres[chambre1]["chambres_virtuelles_ids"]) == {v1, v2}
    assert chambres[chambre2]["chambres_virtuelles_ids"] == [v1]
    assert chambres[chambre3]["chambres_virtuelles_ids"] == []
    assert not attribuer_chambres_virtuelles(chambre1, [v2, v1])
    assert attribuer_type_chambre(chambre1, suite)
    assert attribuer_chambres_virtuelles(chambre2, [])
    chambres = {ligne["id"]: ligne for ligne in ecran_parametres()["chambres"]}
    assert set(chambres[chambre1]["chambres_virtuelles_ids"]) == {v1, v2}
    assert chambres[chambre2]["chambres_virtuelles_ids"] == []


def test_affectation_virtuelle_invalide_ne_modifie_rien(base) -> None:
    type_id = creer_type_chambre("Double")
    virtuelle = creer_chambre_virtuelle(type_id, "V1", 80, 50)
    chambre = creer_chambre("101", 1, chambres_virtuelles_ids=[virtuelle])

    with pytest.raises(CatalogueInvalide, match="virtuelle est introuvable"):
        attribuer_chambres_virtuelles(chambre, [virtuelle, 99999])
    with pytest.raises(CatalogueInvalide, match="virtuelle est introuvable"):
        creer_chambre("102", 2, chambres_virtuelles_ids=[99999])
    with pytest.raises(CatalogueInvalide, match="chambre est introuvable"):
        attribuer_chambres_virtuelles(99999, [])
    chambres = ecran_parametres()["chambres"]
    assert len(chambres) == 1
    assert chambres[0]["chambres_virtuelles_ids"] == [virtuelle]


def test_echec_de_creation_chambre_ne_cree_pas_de_liens(base) -> None:
    type_id = creer_type_chambre("Double")
    v1 = creer_chambre_virtuelle(type_id, "V1", 80, 50)
    v2 = creer_chambre_virtuelle(type_id, "V2", 90, 60)
    creer_chambre("101", 1, chambres_virtuelles_ids=[v1])
    with pytest.raises(IntegrityError):
        creer_chambre("101", 2, chambres_virtuelles_ids=[v2])
    chambres = ecran_parametres()["chambres"]
    assert len(chambres) == 1
    assert chambres[0]["chambres_virtuelles_ids"] == [v1]


def test_enregistrer_fiche_ecrit_et_journalise_les_champs_changes(reception: int) -> None:
    reservation_id = nouvelle_reservation()

    modifies = enregistrer_fiche(
        reservation_id,
        reception,
        {
            "nom": "LE CLOEREC",
            "pays": "France",
            "partenaire": "  Booking.com ",
            "numero_reservation_partenaire": " 5052128670 ",
            "notes": "arrivé : 19h20",
        },
    )

    assert modifies == ["Partenaire", "Numéro Partenaire", "Pays de nat.", "Notes"]
    fiche = fiche_sejour(reservation_id)
    assert fiche["client"]["pays"] == "France"
    assert fiche["reservation"]["partenaire"] == "Booking.com"
    assert fiche["reservation"]["numero_reservation_partenaire"] == "5052128670"
    assert fiche["reservation"]["notes"] == "arrivé : 19h20"
    assert [(note["description"], note["auteur"]) for note in fiche["historique"]] == [
        ("Fiche modifiée : Partenaire, Numéro Partenaire, Pays de nat., Notes", "Réception")
    ]


def test_enregistrer_fiche_sans_changement_ne_journalise_rien(reception: int) -> None:
    reservation_id = nouvelle_reservation()
    enregistrer_fiche(reservation_id, reception, {"partenaire": "Expedia"})

    assert enregistrer_fiche(reservation_id, reception, {"partenaire": "Expedia "}) == []
    assert descriptions(reservation_id) == ["Fiche modifiée : Partenaire"]


def test_notes_client_partagees_et_independantes_des_notes_reservation(reception: int) -> None:
    client_id = creer_client("LE CLOEREC", notes="Note client initiale")
    premiere = creer_reservation(client_id)
    seconde = creer_reservation(client_id)

    assert fiche_sejour(premiere)["client"]["notes_client"] == "Note client initiale"
    assert enregistrer_fiche(premiere, reception, {"notes": "Séjour", "notes_client": "Préférence"}) == [
        "Notes",
        "Notes Client",
    ]
    assert fiche_sejour(premiere)["reservation"]["notes"] == "Séjour"
    assert fiche_sejour(seconde)["reservation"]["notes"] is None
    assert fiche_sejour(seconde)["client"]["notes_client"] == "Préférence"
    assert enregistrer_fiche(premiere, reception, {"notes_client": " Préférence "}) == []
    assert descriptions(premiere) == ["Fiche modifiée : Notes, Notes Client"]


def test_enregistrer_fiche_enregistre_notes_informatiques(reception: int) -> None:
    reservation_id = nouvelle_reservation()

    assert fiche_sejour(reservation_id)["reservation"]["notes_informatiques"] is None
    assert enregistrer_fiche(reservation_id, reception, {"notes_informatiques": "sync wubook #42"}) == [
        "Notes informatiques"
    ]
    assert fiche_sejour(reservation_id)["reservation"]["notes_informatiques"] == "sync wubook #42"
    assert descriptions(reservation_id) == ["Fiche modifiée : Notes informatiques"]


def test_enregistrer_fiche_normalise_et_valide_les_heures(reception: int) -> None:
    reservation_id = nouvelle_reservation()

    modifies = enregistrer_fiche(
        reservation_id,
        reception,
        {"heure_check_in": " 9h30 ", "heure_check_out": "14h"},
    )
    assert modifies == ["Heure check-in", "Heure check-out"]
    fiche = fiche_sejour(reservation_id)
    assert fiche["reservation"]["heure_check_in"] == "09:30"
    assert fiche["reservation"]["heure_check_out"] == "14:00"
    assert descriptions(reservation_id) == ["Fiche modifiée : Heure check-in, Heure check-out"]

    assert enregistrer_fiche(
        reservation_id,
        reception,
        {"heure_check_in": "9:30", "heure_check_out": "14:00:00"},
    ) == []

    assert enregistrer_fiche(reservation_id, reception, {"heure_check_in": "8H05"}) == ["Heure check-in"]
    assert fiche_sejour(reservation_id)["reservation"]["heure_check_in"] == "08:05"

    assert enregistrer_fiche(reservation_id, reception, {"heure_check_in": "  ", "heure_check_out": ""}) == [
        "Heure check-in",
        "Heure check-out",
    ]
    fiche_vide = fiche_sejour(reservation_id)
    assert fiche_vide["reservation"]["heure_check_in"] is None
    assert fiche_vide["reservation"]["heure_check_out"] is None

    for valeur_invalide in ("25:00", "12:60", "midi", "15:3", 1530):
        with pytest.raises(FicheInvalide, match="Format d’heure invalide"):
            enregistrer_fiche(reservation_id, reception, {"heure_check_in": valeur_invalide})
    assert fiche_sejour(reservation_id)["reservation"]["heure_check_in"] is None


def test_enregistrer_fiche_refuse_un_nom_vide(base) -> None:
    reservation_id = nouvelle_reservation()

    with pytest.raises(FicheInvalide):
        enregistrer_fiche(reservation_id, None, {"nom": "  "})
    assert fiche_sejour(reservation_id)["client"]["nom"] == "LE CLOEREC"


def _client(reservation_id: int) -> dict:
    return fiche_sejour(reservation_id)["client"]


def test_creer_reservation_sans_client_reste_sans_client(base) -> None:
    premiere = creer_reservation()
    seconde = creer_reservation()

    assert _client(premiere)["id"] is None
    assert _client(premiere)["nom"] == ""
    assert _client(seconde)["id"] is None
    assert premiere != seconde
    assert _client(premiere)["telephone"] is None


def test_reservation_sans_client_refuse_modification_coordonnees_client(reception: int) -> None:
    reservation_id = creer_reservation()

    with pytest.raises(FicheInvalide, match="Sélectionnez un client"):
        enregistrer_fiche(reservation_id, reception, {"nom": "MARTIN", "telephone": "0600000000"})
    assert _client(reservation_id)["id"] is None
    assert _client(reservation_id)["telephone"] is None

    assert enregistrer_fiche(reservation_id, reception, {"partenaire": "Direct"}) == ["Partenaire"]
    assert fiche_sejour(reservation_id)["reservation"]["partenaire"] == "Direct"


def test_reassocier_journalise_et_ecrit_sur_le_nouveau_client(reception: int) -> None:
    ancien = creer_client("LE CLOEREC", telephone="01", notes="Fidèle", pays="France")
    nouveau = creer_client("MARTIN", telephone="02", notes="Calme", pays="Espagne")
    reservation_id = creer_reservation(ancien)

    assert enregistrer_fiche(reservation_id, reception, {}, client_id=nouveau) == ["Client"]
    assert descriptions(reservation_id) == ["Fiche modifiée : Client"]
    assert _client(reservation_id)["id"] == nouveau
    assert _client(creer_reservation(ancien))["telephone"] == "01"
    assert _client(creer_reservation(ancien))["notes_client"] == "Fidèle"

    assert enregistrer_fiche(
        reservation_id,
        reception,
        {"nom": "MARTIN", "telephone": "0999", "notes_client": "Calme", "pays": "Espagne"},
        client_id=nouveau,
    ) == ["Téléphone"]
    assert _client(reservation_id)["telephone"] == "0999"
    assert _client(creer_reservation(ancien))["telephone"] == "01"

    with pytest.raises(FicheInvalide, match="introuvable"):
        enregistrer_fiche(reservation_id, reception, {"notes": "secrète"}, client_id=999999)
    assert fiche_sejour(reservation_id)["reservation"]["notes"] is None
    assert _client(reservation_id)["id"] == nouveau


def test_recherche_clients_ignore_casse_et_accents_et_classe_les_proches(base) -> None:
    eleonore = creer_client("Éléonore")
    martin = creer_client("MARTIN", telephone="01", email="martin@hotel.fr")
    homonyme = creer_client("MARTIN", telephone="02")
    martine = creer_client("Martine Dupont", email="martine@hotel.fr")
    jean_pierre = creer_client("Jean-Pierre Martin", telephone="06 11 22 33 44", email="jp@hotel.fr")
    moreau = creer_client("Jean-Pierre Moreau")
    dupond = creer_client("Dupond")
    clerc = creer_client("LE CLERC")
    zorro = creer_client("ZORRO")

    assert [client["id"] for client in rechercher_clients("  éléonore ")] == [eleonore]
    assert [client["id"] for client in rechercher_clients("ELEONORE")] == [eleonore]
    assert [client["nom"] for client in rechercher_clients("martin")] == [
        "MARTIN",
        "MARTIN",
        "Jean-Pierre Martin",
        "Martine Dupont",
    ]
    assert [client["id"] for client in rechercher_clients("martin") if client["nom"] == "MARTIN"] == sorted(
        (martin, homonyme)
    )
    libelles = [libelle_client(client) for client in rechercher_clients("MARTIN") if client["nom"] == "MARTIN"]
    assert libelles == ["MARTIN - 01 - martin@hotel.fr", "MARTIN - 02"]
    assert libelle_client(rechercher_clients("éléonore")[0]) == "Éléonore"
    assert libelle_client(rechercher_clients("Martine Dupont")[0]) == "Martine Dupont - martine@hotel.fr"

    # Proximité >= 95 % proposée ; en dessous de 95 % exclue.
    assert [client["id"] for client in rechercher_clients("Jean-Pierre Martine")] == [jean_pierre]
    assert [client["id"] for client in rechercher_clients("MARTIN Jean-Pierre")] == [jean_pierre]
    assert [client["id"] for client in rechercher_clients("dupont")] == [martine]
    assert moreau not in [client["id"] for client in rechercher_clients("Jean-Pierre Martine")]
    assert [client["id"] for client in rechercher_clients("leclerc")] == [clerc]

    # Correspondance par téléphone ou email de la réservation (même si le nom diffère).
    assert [
        client["id"] for client in rechercher_clients("Inconnu", telephone="+33 6 11 22 33 44")
    ] == [jean_pierre]
    assert [
        client["id"] for client in rechercher_clients("Inconnu", email="MARTINE@HOTEL.FR")
    ] == [martine]

    vide = rechercher_clients("   ")
    assert {client["id"] for client in vide} == {
        eleonore,
        martin,
        homonyme,
        martine,
        jean_pierre,
        moreau,
        dupond,
        clerc,
        zorro,
    }
    assert vide == sorted(vide, key=lambda client: (normaliser_nom(client["nom"]), client["id"]))

    # Recherche vide avec tél/email remonte les correspondances en tête.
    vide_tel = rechercher_clients("", telephone="0611223344")
    assert vide_tel[0]["id"] == jean_pierre


def _identite() -> IdentiteFacturation:
    return IdentiteFacturation(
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


def test_facturer_numerote_a_la_suite_une_seule_fois(reception: int) -> None:
    enregistrer_identite(_identite())
    premiere = creer_reservation(creer_client("LE CLOEREC", adresse="1 rue du Port, 29200 Brest"))
    seconde = creer_reservation(creer_client("MARTIN", adresse="2 rue du Port, 29200 Brest"))
    ajouter_consommation(premiere, "Café", 1, 300, reception)
    ajouter_consommation(seconde, "Thé", 1, 300, reception)
    with get_session() as session:
        for reservation_id, nom in ((premiere, "LE CLOEREC"), (seconde, "MARTIN")):
            reservation = session.get(Reservation, reservation_id)
            reservation.facturation = nom
            session.add(reservation)
        session.commit()

    assert facturer(premiere, reception) == 1
    assert facturer(seconde, reception) == 2
    assert facturer(premiere, reception) == 1

    fiche = fiche_sejour(premiere)
    assert fiche["reservation"]["numero_facture"] == 1
    assert fiche["reservation"]["date_facture"] == date.today()
    assert [desc for desc in descriptions(premiere) if desc.startswith("Facture")] == ["Facture n° 1 émise"]


def test_facturer_autorise_une_reservation_annulee_ou_no_show(reception: int) -> None:
    enregistrer_identite(_identite())
    ch1 = creer_chambre("409", 409)
    ch2 = creer_chambre("410", 410)
    res_annulee = creer_reservation(creer_client("LE CLOEREC", adresse="1 rue du Port, 29200 Brest"))
    res_noshow = creer_reservation(creer_client("MARTIN", adresse="2 rue du Port, 29200 Brest"))
    with get_session() as session:
        for reservation_id, nom in ((res_annulee, "LE CLOEREC"), (res_noshow, "MARTIN")):
            reservation = session.get(Reservation, reservation_id)
            reservation.facturation = nom
            session.add(reservation)
        session.commit()

    ajouter_sejour(res_annulee, ch1, ARRIVEE, DEPART, prix_nuit_centimes=8000, user_id=reception)
    annuler_reservation(res_annulee, reception, motif="Annulation client")
    assert facturer(res_annulee, reception) == 1
    assert fiche_sejour(res_annulee)["reservation"]["numero_facture"] == 1

    ajouter_sejour(res_noshow, ch2, ARRIVEE, DEPART, prix_nuit_centimes=9000, user_id=reception)
    declarer_no_show(res_noshow, reception, motif="Client non présenté")
    assert facturer(res_noshow, reception) == 2
    assert fiche_sejour(res_noshow)["reservation"]["numero_facture"] == 2


def test_la_fiche_compte_et_totalise_comme_la_capture(reception: int) -> None:
    reservation_id = nouvelle_reservation()
    type_id = creer_type_chambre("Single BB")
    chambre_id = creer_chambre("406", 406, type_chambre_id=type_id)
    ajouter_sejour(reservation_id, chambre_id, ARRIVEE, DEPART, prix_nuit_centimes=6882, user_id=reception)
    ajouter_consommation(reservation_id, "Petit-déjeuner", 1, 1400, reception)
    ajouter_reglement(reservation_id, ModeReglement.ota, 13764, reception)

    fiche = fiche_sejour(reservation_id)

    assert fiche["statut_sejour"] == StatutReservation.confirmee
    assert (fiche["debut"], fiche["fin"]) == (ARRIVEE, DEPART)
    [ligne] = fiche["lignes"]
    assert (ligne["type_chambre"], ligne["chambre_nom"], ligne["nuits"]) == ("Single BB", "406", 2)
    assert (ligne["adultes"], ligne["enfants"], ligne["taxe"], ligne["montant"]) == (1, 0, 400, 13764)
    assert fiche["compteurs"] == {
        "reservations": 1,
        "consommations": 1,
        "reglements": 1,
        "modifications": 3,
    }
    assert fiche["totaux"].total == 13764 + 400 + 1400
    assert fiche["totaux"].solde == 1800
    assert descriptions(reservation_id) == [
        "Règlement OTA (prépayé) : 137,64\u00a0€",
        "Consommation ajoutée : 1 × Petit-déjeuner (14,00\u00a0€)",
        "Séjour ajouté : chambre 406 du 18/10/2026 au 20/10/2026",
    ]
    [ligne_liste] = lister_reservations()
    assert (ligne_liste["chambres"], ligne_liste["nuits"], ligne_liste["total"]) == ("406", 2, 15564)
    assert ligne_liste["statut"] == StatutReservation.confirmee


def test_modifier_puis_supprimer_une_ligne(reception: int) -> None:
    reservation_id = nouvelle_reservation()
    chambre_id = creer_chambre("406", 406)
    autre_id = creer_chambre("407", 407)
    sejour_id = ajouter_sejour(reservation_id, chambre_id, ARRIVEE, DEPART, user_id=reception)
    ajouter_sejour(nouvelle_reservation(), autre_id, ARRIVEE, DEPART)

    modifier_sejour(sejour_id, autre_id, ARRIVEE, date(2026, 10, 21), 2, 1, 6882, "M. Martin", reception)
    [ligne] = fiche_sejour(reservation_id)["lignes"]
    assert ligne["chambre_id"] == autre_id
    assert (ligne["nuits"], ligne["adultes"], ligne["enfants"]) == (3, 2, 1)
    assert ligne["nom_client"] == "M. Martin"
    assert ligne["montant"] == 20646  # 3 × 68,82 €
    assert ligne["taxe"] == 1200  # l'enfant est exonéré

    supprimer_sejour(sejour_id, reception)
    fiche = fiche_sejour(reservation_id)
    assert fiche["lignes"] == []
    assert descriptions(reservation_id)[:2] == [
        "Séjour supprimé : chambre 407 du 18/10/2026 au 21/10/2026",
        "Séjour modifié : chambre 407 du 18/10/2026 au 21/10/2026",
    ]


def test_annuler_journalise_une_seule_fois(reception: int) -> None:
    reservation_id = nouvelle_reservation()

    annuler_reservation(reservation_id, reception)
    annuler_reservation(reservation_id, reception)

    fiche = fiche_sejour(reservation_id)
    assert fiche["statut_sejour"] == StatutReservation.annulee
    assert fiche["reservation"]["annulee_le"] is not None
    assert fiche["reservation"]["motif_annulation"] is None
    assert descriptions(reservation_id) == ["Réservation annulée"]


def test_annuler_et_no_show_avec_motif_reprise_et_conflits(reception: int) -> None:
    ch1 = creer_chambre("420", 420)
    ch2 = creer_chambre("421", 421)
    res_a = nouvelle_reservation()
    ajouter_sejour(res_a, ch1, ARRIVEE, DEPART, user_id=reception)
    annuler_reservation(res_a, reception, motif="  Demande téléphone  ")
    fiche_a = fiche_sejour(res_a)
    assert fiche_a["reservation"]["statut"] == StatutReservation.annulee
    assert fiche_a["reservation"]["motif_annulation"] == "Demande téléphone"
    assert fiche_a["reservation"]["annulee_le"] is not None
    assert descriptions(res_a)[0] == "Réservation annulée (Demande téléphone)"

    res_ns = nouvelle_reservation()
    ajouter_sejour(res_ns, ch2, ARRIVEE, DEPART, user_id=reception)
    declarer_no_show(res_ns, reception, motif="Absent à 23h")
    declarer_no_show(res_ns, reception, motif="Ignoré")
    fiche_ns = fiche_sejour(res_ns)
    assert fiche_ns["statut_sejour"] == StatutReservation.no_show
    assert fiche_ns["reservation"]["motif_annulation"] == "Absent à 23h"
    assert fiche_ns["reservation"]["annulee_le"] is not None
    assert descriptions(res_ns)[0] == "No-show déclaré (Absent à 23h)"
    assert conflits_reprise(res_ns) == []

    # Une autre réservation occupe désormais ch2 -> conflit détecté avant reprise
    autre = nouvelle_reservation()
    ajouter_sejour(autre, ch2, ARRIVEE, DEPART, user_id=reception)
    conflits = conflits_reprise(res_ns)
    assert len(conflits) == 1
    assert conflits[0]["chambre_nom"] == "421"

    # Reprise depuis no_show réinitialise annulee_le et motif_annulation
    reprendre_reservation(res_ns, reception)
    reprendre_reservation(res_ns, reception)
    fiche_reprise = fiche_sejour(res_ns)
    assert fiche_reprise["statut_sejour"] == StatutReservation.confirmee
    assert fiche_reprise["reservation"]["annulee_le"] is None
    assert fiche_reprise["reservation"]["motif_annulation"] is None
    assert descriptions(res_ns).count("Réservation reprise") == 1


def _etat_chambre(chambre_id: int) -> str:
    with get_session() as session:
        return str(session.get(Chambre, chambre_id).etat)


def _poser_etat(chambre_id: int, etat: EtatChambre) -> None:
    with get_session() as session:
        chambre = session.get(Chambre, chambre_id)
        chambre.etat = etat
        session.add(chambre)
        session.commit()


def test_arrivee_du_sejour_change_l_etat_de_la_chambre(reception: int) -> None:
    reservation_id = nouvelle_reservation()
    chambre_id = creer_chambre("411", 411)
    sejour_id = ajouter_sejour(reservation_id, chambre_id, ARRIVEE, DEPART, user_id=reception)
    _poser_etat(chambre_id, EtatChambre.pret)

    definir_arrivee_sejour(sejour_id, True)

    assert fiche_sejour(reservation_id)["lignes"][0]["arrive"] is True
    assert _etat_chambre(chambre_id) == EtatChambre.non_pret

    _poser_etat(chambre_id, EtatChambre.non_pret)
    definir_arrivee_sejour(sejour_id, True)
    assert _etat_chambre(chambre_id) == EtatChambre.non_pret

    definir_arrivee_sejour(sejour_id, False)

    assert fiche_sejour(reservation_id)["lignes"][0]["arrive"] is False
    assert _etat_chambre(chambre_id) == EtatChambre.pret


def test_confirme_vers_en_cours_marque_tous_les_sejours_arrives(reception: int) -> None:
    reservation_id = nouvelle_reservation()
    deja_la = creer_chambre("412", 412)
    a_venir = creer_chambre("413", 413)
    sejour_present = ajouter_sejour(reservation_id, deja_la, ARRIVEE, DEPART, user_id=reception)
    ajouter_sejour(reservation_id, a_venir, DEPART, date(2026, 10, 22), user_id=reception)
    definir_arrivee_sejour(sejour_present, True)
    _poser_etat(deja_la, EtatChambre.pret)
    _poser_etat(a_venir, EtatChambre.pret)

    enregistrer_fiche(reservation_id, reception, {"statut": "parti"})
    assert [ligne["arrive"] for ligne in fiche_sejour(reservation_id)["lignes"]] == [True, False]
    assert _etat_chambre(a_venir) == EtatChambre.pret

    enregistrer_fiche(reservation_id, reception, {"statut": StatutReservation.en_cours.value})
    assert [ligne["arrive"] for ligne in fiche_sejour(reservation_id)["lignes"]] == [True, False]
    assert _etat_chambre(a_venir) == EtatChambre.pret

    enregistrer_fiche(reservation_id, reception, {"statut": StatutReservation.confirmee.value})
    enregistrer_fiche(reservation_id, reception, {"statut": StatutReservation.en_cours.value})

    assert [ligne["arrive"] for ligne in fiche_sejour(reservation_id)["lignes"]] == [True, True]
    assert _etat_chambre(deja_la) == EtatChambre.pret
    assert _etat_chambre(a_venir) == EtatChambre.non_pret


def test_le_statut_choisi_se_relit(reception: int) -> None:
    reservation_id = nouvelle_reservation()

    libelles = enregistrer_fiche(reservation_id, reception, {"statut": "parti"})

    assert libelles == ["Statut"]
    assert fiche_sejour(reservation_id)["statut_sejour"] == StatutReservation.parti
    assert lister_reservations()[0]["statut"] == StatutReservation.parti


def test_un_statut_inconnu_est_refuse(reception: int) -> None:
    reservation_id = nouvelle_reservation()

    with pytest.raises(FicheInvalide):
        enregistrer_fiche(reservation_id, reception, {"statut": "a_venir"})

    assert fiche_sejour(reservation_id)["statut_sejour"] == StatutReservation.confirmee


def test_l_occupant_se_relit(reception: int) -> None:
    reservation_id = nouvelle_reservation()

    libelles = enregistrer_fiche(reservation_id, reception, {"nom_occupant": "LE CLOEREC Benedicte"})

    fiche = fiche_sejour(reservation_id)
    assert libelles == ["Occupant"]
    assert fiche["reservation"]["nom_occupant"] == "LE CLOEREC Benedicte"
    assert lister_reservations()[0]["client"] == "LE CLOEREC Benedicte"


def test_reprendre_accepte_une_chambre_occupee(reception: int) -> None:
    reservation_id = nouvelle_reservation()
    chambre_id = creer_chambre("406", 406)
    ajouter_sejour(reservation_id, chambre_id, ARRIVEE, DEPART, user_id=reception)
    annuler_reservation(reservation_id, reception)
    autre = nouvelle_reservation()
    ajouter_sejour(autre, chambre_id, ARRIVEE, DEPART, user_id=reception)

    reprendre_reservation(reservation_id, reception)
    reprendre_reservation(reservation_id, reception)

    assert fiche_sejour(reservation_id)["statut_sejour"] == StatutReservation.confirmee
    assert fiche_sejour(autre)["statut_sejour"] == StatutReservation.confirmee
    assert descriptions(reservation_id).count("Réservation reprise") == 1


def test_renommer_un_type_change_le_libelle_relu_par_la_fiche(reception: int) -> None:
    reservation_id = nouvelle_reservation()
    type_id = creer_type_chambre("Single BB")
    chambre_id = creer_chambre("406", 406, type_chambre_id=type_id)
    ajouter_sejour(reservation_id, chambre_id, ARRIVEE, DEPART, user_id=reception)

    assert fiche_sejour(reservation_id)["lignes"][0]["type_chambre"] == "Single BB"
    assert renommer_type_chambre(type_id, " Suite ") is True
    assert fiche_sejour(reservation_id)["lignes"][0]["type_chambre"] == "Suite"
    assert renommer_type_chambre(type_id, "Suite") is False
    assert fiche_sejour(reservation_id)["lignes"][0]["type_chambre"] == "Suite"


def test_une_occupation_modifiee_reste_partagee(base) -> None:
    occupation_id = creer_occupation_chambre(2, "Twin")
    creer_chambre("406", 406, occupation_chambre_id=occupation_id)
    creer_chambre("407", 407, occupation_chambre_id=occupation_id)

    assert modifier_occupation_chambre(occupation_id, 3, " Triple ") is True
    assert modifier_occupation_chambre(occupation_id, 3, "Triple") is False

    ecran = ecran_parametres()
    assert ecran["occupations"] == [{"id": occupation_id, "nombre_personnes": 3, "type_lits": "Triple"}]
    liens = {chambre["nom"]: chambre["occupation_chambre_id"] for chambre in ecran["chambres"]}
    assert liens == {"406": occupation_id, "407": occupation_id}


def test_supprimer_un_catalogue_utilise_est_refuse(base) -> None:
    type_id = creer_type_chambre("Double")
    occupation_id = creer_occupation_chambre(2, "Twin")
    creer_chambre("101", 1, type_chambre_id=type_id, occupation_chambre_id=occupation_id)

    with pytest.raises(CatalogueInvalide, match="Ce type est utilisé par une chambre"):
        supprimer_type_chambre(type_id)
    with pytest.raises(CatalogueInvalide, match="Cette occupation est utilisée par une chambre"):
        supprimer_occupation_chambre(occupation_id)

    ecran = ecran_parametres()
    assert ecran["types"] == [_type("Double", type_id)]
    assert ecran["chambres"][0]["type_chambre_id"] == type_id
    assert ecran["chambres"][0]["occupation_chambre_id"] == occupation_id


def _type(libelle: str, type_id: int, **champs) -> dict:
    return {
        "id": type_id,
        "wubook_id": None,
        "libelle": libelle,
        "description": "",
        "nom_raccourci": None,
        "capacite": None,
        "prix_defaut": 0.0,
        "prix_mini": 0.0,
        "prix_maxi": None,
        "nature": None,
        "channel_manager_uniquement": False,
        "a_supprimer": False,
        "enfants": 0,
        "ancrage": None,
        "photos": [],
        "virtuelles": [],
        **champs,
    }


def test_le_type_enregistre_raccourci_prix_et_channel(base) -> None:
    type_id = creer_type_chambre(
        "Double",
        nom_raccourci=" 2b ",
        prix_defaut=85,
        prix_mini=50,
        channel_manager_uniquement=True,
    )
    assert ecran_parametres()["types"] == [
        _type("Double", type_id, nom_raccourci="2b", prix_defaut=85.0, prix_mini=50.0, channel_manager_uniquement=True)
    ]

    assert enregistrer_type_chambre(type_id, "Double", "2b", 85, 50, True) is False
    assert enregistrer_type_chambre(type_id, "Double", "", 90.5, 0, False) is True
    assert ecran_parametres()["types"] == [_type("Double", type_id, prix_defaut=90.5)]

    with pytest.raises(CatalogueInvalide, match="Le nom raccourci tient sur 4 caractères"):
        creer_type_chambre("Suite", nom_raccourci="SUITE")
    with pytest.raises(CatalogueInvalide, match="Le prix ne peut pas être négatif"):
        creer_type_chambre("Suite", prix_mini=-1)
    creer_type_chambre("Suite", nom_raccourci="STE")
    with pytest.raises(CatalogueInvalide, match="Ce nom raccourci existe déjà"):
        enregistrer_type_chambre(type_id, "Double", "STE", 90.5, 0, False)


def _virtuelle(
    raccourci: str, virtuelle_id: int, prix_defaut: float = 0.0, prix_mini: float = 0.0, description: str = "", **champs
) -> dict:
    return {
        "id": virtuelle_id,
        "wubook_id": None,
        "nom": None,
        "description": description,
        "nom_raccourci": raccourci,
        "capacite": None,
        "enfants": None,
        "baisse_disponibilite": None,
        "prix_defaut": prix_defaut,
        "prix_mini": prix_mini,
        "prix_maxi": None,
        "channel_manager_uniquement": None,
        "a_supprimer": False,
        "ancrage": None,
        **champs,
    }


def test_chambre_virtuelle_du_catalogue(base) -> None:
    type_id = creer_type_chambre("Double", nom_raccourci="2B")
    autre_id = creer_type_chambre("Suite")

    with pytest.raises(CatalogueInvalide, match="Ce type est introuvable"):
        creer_chambre_virtuelle(0, "V1", 10, 5)
    with pytest.raises(CatalogueInvalide, match="Le nom raccourci est obligatoire"):
        creer_chambre_virtuelle(type_id, "  ", 10, 5)
    with pytest.raises(CatalogueInvalide, match="Le nom raccourci tient sur 4 caractères"):
        creer_chambre_virtuelle(type_id, "SUITE", 10, 5)
    with pytest.raises(CatalogueInvalide, match="Le prix est obligatoire"):
        creer_chambre_virtuelle(type_id, "V1", None, 5)
    with pytest.raises(CatalogueInvalide, match="Le prix est obligatoire"):
        creer_chambre_virtuelle(type_id, "V1", 10, "")
    with pytest.raises(CatalogueInvalide, match="Le prix ne peut pas être négatif"):
        creer_chambre_virtuelle(type_id, "V1", -1, 0)

    premiere = creer_chambre_virtuelle(type_id, " b ", 0, 40)
    seconde = creer_chambre_virtuelle(type_id, "a", 85.5, 50)
    with pytest.raises(CatalogueInvalide, match="Ce nom raccourci existe déjà"):
        creer_chambre_virtuelle(autre_id, "2B", 12, 0)
    assert creer_chambre_virtuelle(autre_id, "2C", 12, 0) > 0
    with pytest.raises(CatalogueInvalide, match="Ce nom raccourci existe déjà"):
        creer_chambre_virtuelle(autre_id, "a", 1, 1)
    with pytest.raises(CatalogueInvalide, match="Ce type est utilisé par une chambre virtuelle"):
        supprimer_type_chambre(type_id)

    assert enregistrer_chambre_virtuelle(premiere, "b", 0, 40) is False
    assert enregistrer_chambre_virtuelle(premiere, "c", 12.5, 0) is True
    with pytest.raises(CatalogueInvalide, match="Ce nom raccourci existe déjà"):
        enregistrer_chambre_virtuelle(premiere, "a", 12.5, 0)
    with pytest.raises(CatalogueInvalide, match="Cette chambre virtuelle est introuvable"):
        enregistrer_chambre_virtuelle(0, "z", 1, 1)

    types = {ligne["libelle"]: ligne for ligne in ecran_parametres()["types"]}
    assert types["Double"]["virtuelles"] == [
        _virtuelle("a", seconde, 85.5, 50.0),
        _virtuelle("c", premiere, 12.5, 0.0),
    ]
    assert types["Suite"]["virtuelles"][0]["nom_raccourci"] == "2C"

    assert supprimer_chambre_virtuelle(premiere) is True
    assert supprimer_chambre_virtuelle(seconde) is True
    with pytest.raises(CatalogueInvalide, match="Cette chambre virtuelle est introuvable"):
        supprimer_chambre_virtuelle(premiere)
    assert ecran_parametres()["types"][0]["virtuelles"] == []
    assert supprimer_type_chambre(type_id) is True


def test_les_descriptions_se_modifient_et_peuvent_etre_effacees(base) -> None:
    type_id = creer_type_chambre("Double")
    virtuelle_id = creer_chambre_virtuelle(type_id, "V1", 80, 50, description=" Avec petit déjeuner ")
    assert enregistrer_type_chambre(type_id, "Double", "", 80, 50, False, description=" Avec balcon ") is True
    assert enregistrer_type_chambre(type_id, "Double", "", 80, 50, False, description="Avec balcon") is False
    assert enregistrer_type_chambre(type_id, "Double", "", 90, 50, False) is True
    assert enregistrer_chambre_virtuelle(virtuelle_id, "V1", 80, 50, description="Avec petit déjeuner") is False
    assert enregistrer_chambre_virtuelle(virtuelle_id, "V1", 90, 50) is True
    type_chambre = ecran_parametres()["types"][0]
    assert type_chambre["description"] == "Avec balcon"
    assert type_chambre["virtuelles"][0]["description"] == "Avec petit déjeuner"
    assert enregistrer_chambre_virtuelle(virtuelle_id, "V1", 90, 50, description=" Vue mer ") is True
    assert ecran_parametres()["types"][0]["virtuelles"][0]["description"] == "Vue mer"
    assert enregistrer_type_chambre(type_id, "Double", "", 90, 50, False, description="") is True
    assert enregistrer_chambre_virtuelle(virtuelle_id, "V1", 90, 50, description="") is True
    type_chambre = ecran_parametres()["types"][0]
    assert type_chambre["description"] == type_chambre["virtuelles"][0]["description"] == ""


def test_l_etage_se_modifie_sans_changer_les_affectations(base) -> None:
    type_id = creer_type_chambre("Double")
    occupation_id = creer_occupation_chambre(2, "Twin")
    chambre_id = creer_chambre("101", 1, type_chambre_id=type_id, occupation_chambre_id=occupation_id, etage=2)
    assert ecran_parametres()["chambres"][0]["etage"] == 2
    assert modifier_etage_chambre(chambre_id, 2) is False
    assert modifier_etage_chambre(chambre_id, -1) is True
    chambre = ecran_parametres()["chambres"][0]
    assert chambre["etage"] == -1
    assert (chambre["type_chambre_id"], chambre["occupation_chambre_id"]) == (type_id, occupation_id)
    assert modifier_etage_chambre(chambre_id, 0) is True
    with pytest.raises(CatalogueInvalide, match="Cette chambre est introuvable"):
        modifier_etage_chambre(0, 1)


@pytest.mark.parametrize("etage", [None, "", "2", 1.5, True, float("nan"), float("inf")])
def test_un_etage_non_entier_est_refuse(base, etage) -> None:
    chambre_id = creer_chambre("101", 1, etage=2)
    with pytest.raises(CatalogueInvalide, match="L'étage doit être un nombre entier"):
        modifier_etage_chambre(chambre_id, etage)
    with pytest.raises(CatalogueInvalide, match="L'étage doit être un nombre entier"):
        creer_chambre("102", 2, etage=etage)
    assert [chambre["etage"] for chambre in ecran_parametres()["chambres"]] == [2]


def test_le_catalogue_refuse_le_vide_et_le_doublon(base) -> None:
    with pytest.raises(CatalogueInvalide, match="Le libellé est obligatoire"):
        creer_type_chambre("  ")
    type_id = creer_type_chambre("Double")
    with pytest.raises(CatalogueInvalide, match="Ce type existe déjà"):
        creer_type_chambre("Double")
    autre_id = creer_type_chambre("double")
    assert autre_id != type_id

    with pytest.raises(CatalogueInvalide, match="Le nombre de personnes doit être au moins 1"):
        creer_occupation_chambre(0, "Twin")
    with pytest.raises(CatalogueInvalide, match="Le type de lits est obligatoire"):
        creer_occupation_chambre(2, "  ")
    creer_occupation_chambre(2, "Twin")
    with pytest.raises(CatalogueInvalide, match="Cette occupation existe déjà"):
        creer_occupation_chambre(2, " Twin ")


def test_creer_chambre_prend_les_identifiants_en_mot_cle(base) -> None:
    type_id = creer_type_chambre("Single BB")
    occupation_id = creer_occupation_chambre(1, "Single")

    with pytest.raises(TypeError):
        creer_chambre("406", 406, type_id)

    chambre_id = creer_chambre("406", 406, type_chambre_id=type_id, occupation_chambre_id=occupation_id)
    chambre = ecran_parametres()["chambres"][0]
    assert chambre["id"] == chambre_id
    assert chambre["type_chambre"] == "Single BB"
    assert chambre["type_chambre_id"] == type_id
    assert chambre["occupation_chambre_id"] == occupation_id
    assert attribuer_type_chambre(chambre_id, type_id) is False
    assert attribuer_type_chambre(chambre_id, None) is True
    assert ecran_parametres()["chambres"][0]["type_chambre"] is None
    assert ecran_parametres()["position"] == 407


def test_modifier_un_reglement_met_a_jour_date_mode_montant_et_journalise(reception: int) -> None:
    reservation_id = nouvelle_reservation()
    chambre_id = creer_chambre("406", 406)
    ajouter_sejour(reservation_id, chambre_id, ARRIVEE, DEPART, prix_nuit_centimes=5000, user_id=reception)
    reglement_id = ajouter_reglement(reservation_id, ModeReglement.carte, 4000, reception)

    avant = fiche_sejour(reservation_id)["reglements"][0]["date"]
    avant_local = (avant if avant.tzinfo else avant.replace(tzinfo=UTC)).astimezone()

    with pytest.raises(ReglementInvalide):
        modifier_reglement(999, ModeReglement.carte, 4000, avant_local.date(), reception)
    with pytest.raises(ReglementInvalide):
        modifier_reglement(reglement_id, "bitcoin", 4000, avant_local.date(), reception)
    with pytest.raises(ReglementInvalide):
        modifier_reglement(reglement_id, ModeReglement.carte, 0, avant_local.date(), reception)
    with pytest.raises(ReglementInvalide):
        modifier_reglement(reglement_id, ModeReglement.carte, True, avant_local.date(), reception)  # type: ignore[arg-type]
    with pytest.raises(ReglementInvalide):
        modifier_reglement(reglement_id, ModeReglement.carte, 4000, datetime(2026, 6, 15, 8, 45), reception)  # type: ignore[arg-type]

    assert modifier_reglement(reglement_id, ModeReglement.carte, 4000, avant_local.date(), reception) is False
    assert modifier_reglement(reglement_id, ModeReglement.virement, 6550, date(2026, 1, 20), reception) is True

    fiche = fiche_sejour(reservation_id)
    modifie = fiche["reglements"][0]
    apres = modifie["date"]
    apres_local = (apres if apres.tzinfo else apres.replace(tzinfo=UTC)).astimezone()
    assert modifie["mode"] == ModeReglement.virement
    assert modifie["montant_centimes"] == 6550
    assert apres_local.date() == date(2026, 1, 20)
    assert (apres_local.hour, apres_local.minute, apres_local.second) == (
        avant_local.hour,
        avant_local.minute,
        avant_local.second,
    )
    assert fiche["totaux"].regle == 6550
    assert fiche["totaux"].solde == 10400 - 6550
    assert fiche["historique"][0]["description"] == "Règlement modifié : Virement (65,50\u00a0€) le 20/01/2026"


def test_reglement_negatif_a_la_creation_et_a_la_modification(reception: int) -> None:
    reservation_id = nouvelle_reservation()
    chambre_id = creer_chambre("407", 407)
    ajouter_sejour(reservation_id, chambre_id, ARRIVEE, DEPART, prix_nuit_centimes=5000, user_id=reception)

    with pytest.raises(ReglementInvalide):
        ajouter_reglement(reservation_id, ModeReglement.carte, 0, reception)
    with pytest.raises(ReglementInvalide):
        ajouter_reglement(reservation_id, ModeReglement.carte, True, reception)  # type: ignore[arg-type]

    reglement_id = ajouter_reglement(reservation_id, ModeReglement.carte, -2550, reception)
    fiche = fiche_sejour(reservation_id)
    assert fiche["reglements"][0]["montant_centimes"] == -2550
    assert fiche["totaux"].regle == -2550
    assert fiche["totaux"].solde == 10400 + 2550
    assert fiche["historique"][0]["description"] == "Règlement Carte bancaire : -25,50\u00a0€"

    assert modifier_reglement(reglement_id, ModeReglement.virement, -1000, date(2026, 1, 21), reception) is True
    fiche = fiche_sejour(reservation_id)
    assert fiche["reglements"][0]["montant_centimes"] == -1000
    assert fiche["totaux"].regle == -1000
    assert fiche["totaux"].solde == 10400 + 1000
    assert fiche["historique"][0]["description"] == "Règlement modifié : Virement (-10,00\u00a0€) le 21/01/2026"


def test_supprimer_un_reglement_recalcule_le_solde_et_journalise(reception: int) -> None:
    from ma_receptionniste.modes_paiement import definir_mode_paiement_actif

    reservation_id = nouvelle_reservation()
    autre_reservation_id = nouvelle_reservation()
    chambre_id = creer_chambre("408", 408)
    ajouter_sejour(reservation_id, chambre_id, ARRIVEE, DEPART, prix_nuit_centimes=5000, user_id=reception)
    premier_id = ajouter_reglement(reservation_id, ModeReglement.carte, 4000, reception)
    second_id = ajouter_reglement(reservation_id, ModeReglement.especes, 2500, reception)

    fiche_avant = fiche_sejour(reservation_id)
    premier = next(item for item in fiche_avant["reglements"] if item["id"] == premier_id)
    second = next(item for item in fiche_avant["reglements"] if item["id"] == second_id)
    date_premier = premier["date"]
    jour_premier = (date_premier if date_premier.tzinfo else date_premier.replace(tzinfo=UTC)).astimezone().date()

    # Refus si la réservation ou la date ne correspondent plus.
    with pytest.raises(ReglementInvalide):
        supprimer_reglement(autre_reservation_id, premier_id, premier["date"], reception)
    with pytest.raises(ReglementInvalide):
        supprimer_reglement(reservation_id, premier_id, datetime(2025, 1, 1, tzinfo=UTC), reception)

    supprimer_reglement(reservation_id, premier_id, premier["date"], reception)
    with pytest.raises(ReglementInvalide):
        supprimer_reglement(reservation_id, premier_id, premier["date"], reception)

    fiche = fiche_sejour(reservation_id)
    assert [item["id"] for item in fiche["reglements"]] == [second_id]
    assert fiche["totaux"].regle == 2500
    assert fiche["totaux"].solde == 10400 - 2500
    assert fiche["historique"][0]["description"] == (
        f"Règlement supprimé : Carte bancaire (40,00\u00a0€) le {jour_premier:%d/%m/%Y}"
    )

    # Un règlement dont le mode a été désactivé reste supprimable avec son libellé.
    definir_mode_paiement_actif(ModeReglement.especes, False)
    jour_second = (second["date"] if second["date"].tzinfo else second["date"].replace(tzinfo=UTC)).astimezone().date()
    supprimer_reglement(reservation_id, second_id, second["date"], reception)
    fiche = fiche_sejour(reservation_id)
    assert fiche["reglements"] == []
    assert fiche["totaux"].regle == 0
    assert fiche["totaux"].solde == 10400
    assert fiche["historique"][0]["description"] == (
        f"Règlement supprimé : Espèces (25,00\u00a0€) le {jour_second:%d/%m/%Y}"
    )


def test_dupliquer_reservation_complete_copie_attendue_et_exclusions(
    reception: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ma_receptionniste import saisie as module_saisie

    enregistrer_identite(_identite())
    client_id = creer_client(
        "DUPONT",
        pays="France",
        telephone="0102030405",
        email="dupont@example.com",
        adresse="10 rue de Paris",
        notes="Note client persistée",
    )
    type_id = creer_type_chambre("Double")
    chambre1 = creer_chambre("201", 1, type_chambre_id=type_id)
    chambre2 = creer_chambre("202", 2, type_chambre_id=type_id)
    etiquette_id = creer_etiquette("Lit bébé", "#2563eb")
    pdj_id = creer_produit("Petit-déjeuner", 1400, recurrent=True)
    cafe_id = creer_produit("Café", 300)
    discount_id = creer_produit("Discount", 0)

    source_id = creer_reservation(client_id)
    enregistrer_fiche(
        source_id,
        reception,
        {
            "nom_occupant": "Jean Dupont",
            "telephone_occupant": "0607080910",
            "email_occupant": "resa@example.com",
            "partenaire": "Booking.com",
            "numero_reservation_partenaire": "BK-999",
            "heure_check_in": "15:30",
            "heure_check_out": "11:00",
            "notes": "Chambre calme",
            "facturation": "Société Dupont SAS",
            "notes_informatiques": "Raw WuBook payload",
        },
    )
    with get_session() as session:
        src = session.get(Reservation, source_id)
        assert src is not None
        src.rcode = 987654
        src.notes_internes = "Note interne confidentielle"
        src.notes_facturation = "Note facturation héritée"
        session.add(src)
        session.commit()

    sejour1 = ajouter_sejour(
        source_id,
        chambre1,
        ARRIVEE,
        DEPART,
        nom_client="Occupant 1",
        adultes=2,
        enfants=1,
        prix_nuit_centimes=9000,
        user_id=reception,
    )
    sejour2 = ajouter_sejour(
        source_id,
        chambre2,
        ARRIVEE,
        DEPART,
        adultes=1,
        prix_nuit_centimes=8000,
        user_id=reception,
    )
    ajouter_etiquette_sejour(sejour1, etiquette_id, reception)
    definir_arrivee_sejour(sejour1, True)
    with get_session() as session:
        ch2 = session.get(Chambre, chambre2)
        assert ch2 is not None
        ch2.etat = EtatChambre.pret
        session.add(ch2)
        session.commit()

    fiche_avant_taxe = fiche_sejour(source_id)
    ligne_sejour2 = next(ligne for ligne in fiche_avant_taxe["lignes"] if ligne["id"] == sejour2)
    taxe_sejour2_id = ligne_sejour2["taxes_sejour"][0]["id"]
    modifier_taxe_sejour_du_sejour(
        taxe_sejour2_id,
        statut_collecte=StatutCollecteTaxe.exoneree,
        motif_exoneration="Exonération test",
        user_id=reception,
    )

    ajouter_consommation_produit(source_id, pdj_id, 2, user_id=reception)
    ajouter_consommation_produit(source_id, cafe_id, 3, user_id=reception)
    ajouter_consommation_produit(source_id, discount_id, 1, prix_unitaire_centimes=-500, user_id=reception)
    ajouter_reglement(source_id, ModeReglement.carte, 10000, reception)
    facturer(source_id, reception)
    enregistrer_fiche(source_id, reception, {"statut": StatutReservation.parti})

    plages_signalees: list[tuple[date, date]] = []
    monkeypatch.setattr(
        module_saisie,
        "signaler_modification_disponibilites",
        lambda debut, fin: plages_signalees.append((debut, fin)),
    )

    copie_id = dupliquer_reservation(source_id, reception)
    assert copie_id != source_id

    copie = fiche_sejour(copie_id)
    source_apres = fiche_sejour(source_id)
    assert copie["uuid"] != source_apres["uuid"]
    assert copie["reservation"]["statut"] == StatutReservation.confirmee
    assert copie["client"]["id"] == client_id
    assert copie["reservation"]["nom_occupant"] == "Jean Dupont"
    assert copie["reservation"]["telephone_occupant"] == "0607080910"
    assert copie["reservation"]["email_occupant"] == "resa@example.com"
    assert copie["reservation"]["partenaire"] == "Booking.com"
    assert copie["reservation"]["heure_check_in"] == "15:30"
    assert copie["reservation"]["heure_check_out"] == "11:00"
    assert copie["reservation"]["notes"] == "Chambre calme"
    assert copie["reservation"]["facturation"] == "Société Dupont SAS"

    assert copie["reservation"]["rcode"] is None
    assert copie["reservation"]["numero_reservation_partenaire"] is None
    assert copie["reservation"]["notes_informatiques"] is None
    assert copie["reservation"]["notes_internes"] is None
    assert copie["reservation"]["date_facture"] is None
    assert copie["reservation"]["numero_facture"] is None
    assert copie["factures"] == []
    assert copie["reglements"] == []

    assert len(copie["lignes"]) == 2
    copie_s1, copie_s2 = copie["lignes"]
    assert copie_s1["chambre_id"] == chambre1
    assert copie_s1["arrive"] is False
    assert copie_s1["facture_id"] is None
    assert [e["id"] for e in copie_s1["etiquettes"]] == [etiquette_id]
    assert copie_s1["taxes_sejour"][0]["synchronisee"] is True
    assert copie_s1["taxes_sejour"][0]["statut_collecte"] == StatutCollecteTaxe.a_collecter

    assert copie_s2["chambre_id"] == chambre2
    assert copie_s2["arrive"] is False
    assert copie_s2["facture_id"] is None
    assert len(copie_s2["taxes_sejour"]) == 1
    assert copie_s2["taxes_sejour"][0]["synchronisee"] is False
    assert copie_s2["taxes_sejour"][0]["statut_collecte"] == StatutCollecteTaxe.exoneree
    assert copie_s2["taxes_sejour"][0]["motif_exoneration"] == "Exonération test"
    assert copie_s2["taxes_sejour"][0]["facture_id"] is None

    with get_session() as session:
        resa_db = session.get(Reservation, copie_id)
        assert resa_db is not None
        assert resa_db.notes_facturation is None
        ch1_db = session.get(Chambre, chambre1)
        ch2_db = session.get(Chambre, chambre2)
        assert ch1_db is not None and ch1_db.etat == EtatChambre.non_pret
        assert ch2_db is not None and ch2_db.etat == EtatChambre.pret
        consos_db = [c for c in resa_db.consommations]
        assert len(consos_db) == 3
        assert all(c.facture_id is None and c.importee_wubook is False for c in consos_db)

    assert [c["libelle"] for c in copie["consommations"]] == ["Petit-déjeuner", "Café", "Discount"]
    assert copie["consommations"][0]["quantite"] == 4
    assert copie["consommations"][0]["dates"] == [ARRIVEE, date(2026, 10, 19)]
    assert copie["consommations"][1]["quantite"] == 3
    assert copie["consommations"][2]["prix_unitaire_centimes"] == -500

    assert len(copie["historique"]) == 1
    assert copie["historique"][0]["description"] == f"Réservation dupliquée depuis la réservation n° {source_id}"
    assert source_apres["reservation"]["statut"] == StatutReservation.parti
    assert source_apres["reservation"]["rcode"] == 987654
    assert len(source_apres["factures"]) == 1
    assert len(source_apres["reglements"]) == 1
    assert source_apres["lignes"][0]["arrive"] is True
    assert plages_signalees == [(ARRIVEE, DEPART), (ARRIVEE, DEPART)]


def test_dupliquer_reservation_decalage_dates_duree_et_chambre(reception: int) -> None:
    type1 = creer_type_chambre("Standard")
    type2 = creer_type_chambre("Supérieure")
    ch1 = creer_chambre("301", 1, type_chambre_id=type1)
    ch2 = creer_chambre("302", 2, type_chambre_id=type2)
    taxe_base = lister_taxes_sejour()[0]
    modifier_taxe_sejour(
        taxe_base["id"],
        taxe_base["nom"],
        taxe_base["prix_unitaire_centimes"],
        date_fin_validite=date(2026, 10, 31),
    )
    creer_taxe_sejour(
        "Taxe novembre",
        350,
        date_debut_validite=date(2026, 11, 1),
        date_fin_validite=date(2026, 11, 30),
        par_defaut=True,
    )
    pdj_id = creer_produit("Petit-déjeuner", 1200, recurrent=True)
    parking_id = creer_produit("Parking", 1000, recurrent=True)

    source_id = nouvelle_reservation()
    sejour_id = ajouter_sejour(
        source_id, ch1, ARRIVEE, DEPART, adultes=2, prix_nuit_centimes=8000, user_id=reception
    )
    ajouter_consommation_produit(source_id, pdj_id, 1, user_id=reception)
    parking_conso_id = ajouter_consommation_produit(source_id, parking_id, 1, user_id=reception)
    # Parking coché uniquement la 2e nuit (2026-10-19).
    modifier_dates_consommation(source_id, parking_conso_id, ch1, reception, jour=ARRIVEE, coche=False)

    # 1) Décalage vers novembre + extension à 4 nuits + changement de chambre vers ch2.
    copie_longue_id = dupliquer_reservation(
        source_id,
        reception,
        nouvelle_date_debut=date(2026, 11, 10),
        nouvelle_date_fin=date(2026, 11, 14),
        chambres_par_sejour={sejour_id: ch2},
    )
    copie_longue = fiche_sejour(copie_longue_id)
    ligne_longue = copie_longue["lignes"][0]
    assert ligne_longue["chambre_id"] == ch2
    assert ligne_longue["type_chambre_id"] == type2
    assert ligne_longue["date_debut"] == date(2026, 11, 10)
    assert ligne_longue["date_fin"] == date(2026, 11, 14)
    assert ligne_longue["taxes_sejour"][0]["prix_unitaire_centimes"] == 350
    assert ligne_longue["taxe"] == 2 * 4 * 350

    pdj_copie, parking_copie = copie_longue["consommations"]
    assert pdj_copie["chambre_id"] == ch2
    assert pdj_copie["dates"] == [
        date(2026, 11, 10),
        date(2026, 11, 11),
        date(2026, 11, 12),
        date(2026, 11, 13),
    ]
    assert parking_copie["chambre_id"] == ch2
    assert parking_copie["dates"] == [date(2026, 11, 11)]

    # 2) Raccourcissement à 1 nuit : la sélection partielle hors bornes est ramenée à 0.
    copie_courte_id = dupliquer_reservation(
        source_id,
        reception,
        nouvelle_date_debut=date(2026, 11, 10),
        nouvelle_date_fin=date(2026, 11, 11),
    )
    copie_courte = fiche_sejour(copie_courte_id)
    assert copie_courte["consommations"][0]["dates"] == [date(2026, 11, 10)]
    assert copie_courte["consommations"][1]["dates"] == []
    assert copie_courte["consommations"][1]["quantite"] == 0

    # 3) Montant forfaitaire (montant_total_centimes) : conservé à durée égale, converti si la durée change.
    source_forfait_id = nouvelle_reservation()
    sejour_forfait_id = ajouter_sejour(source_forfait_id, ch1, ARRIVEE, DEPART, user_id=reception)
    with get_session() as session:
        sej = session.get(Sejour, sejour_forfait_id)
        assert sej is not None
        sej.prix_nuit_centimes = 0
        sej.montant_total_centimes = 20000
        session.add(sej)
        session.commit()

    meme_duree = fiche_sejour(
        dupliquer_reservation(
            source_forfait_id,
            reception,
            nouvelle_date_debut=date(2026, 12, 1),
            nouvelle_date_fin=date(2026, 12, 3),
        )
    )
    assert meme_duree["lignes"][0]["montant_total_centimes"] == 20000
    assert meme_duree["lignes"][0]["montant"] == 20000

    duree_changee = fiche_sejour(
        dupliquer_reservation(
            source_forfait_id,
            reception,
            nouvelle_date_debut=date(2026, 12, 5),
            nouvelle_date_fin=date(2026, 12, 9),
        )
    )
    assert duree_changee["lignes"][0]["montant_total_centimes"] is None
    assert duree_changee["lignes"][0]["prix_nuit_centimes"] == 10000
    assert duree_changee["lignes"][0]["montant"] == 40000


def test_dupliquer_reservation_sejours_decales_options_et_conflits(reception: int) -> None:
    ch1 = creer_chambre("401", 1)
    ch2 = creer_chambre("402", 2)
    pdj_id = creer_produit("Petit-déjeuner", 1400, recurrent=True)

    source_id = nouvelle_reservation()
    ajouter_sejour(source_id, ch1, date(2026, 10, 18), date(2026, 10, 20), user_id=reception)
    ajouter_sejour(source_id, ch2, date(2026, 10, 21), date(2026, 10, 24), user_id=reception)
    ajouter_consommation_produit(source_id, pdj_id, 1, user_id=reception)
    enregistrer_fiche(
        source_id,
        reception,
        {"notes": "Note séjour", "facturation": "Note facturation", "statut": StatutReservation.option_devis},
    )

    # Source Option Devis -> copie Option Devis par défaut + décalage relatif des séjours décalés.
    copie_decalee = fiche_sejour(
        dupliquer_reservation(source_id, reception, nouvelle_date_debut=date(2026, 11, 1))
    )
    assert copie_decalee["reservation"]["statut"] == StatutReservation.option_devis
    assert [(ligne["date_debut"], ligne["date_fin"]) for ligne in copie_decalee["lignes"]] == [
        (date(2026, 11, 1), date(2026, 11, 3)),
        (date(2026, 11, 4), date(2026, 11, 7)),
    ]
    with pytest.raises(SejourInvalide, match="séjours décalés"):
        dupliquer_reservation(
            source_id,
            reception,
            nouvelle_date_debut=date(2026, 11, 1),
            nouvelle_date_fin=date(2026, 11, 10),
        )

    # Options copier_sejours=False, copier_consommations=True, copier_notes=False :
    # la récurrente reste à rattacher automatiquement au premier séjour ajouté ensuite.
    sans_sejours_id = dupliquer_reservation(
        source_id,
        reception,
        statut=StatutReservation.confirmee,
        copier_sejours=False,
        copier_consommations=True,
        copier_notes=False,
    )
    sans_sejours = fiche_sejour(sans_sejours_id)
    assert sans_sejours["reservation"]["statut"] == StatutReservation.confirmee
    assert sans_sejours["reservation"]["notes"] is None
    assert sans_sejours["reservation"]["facturation"] is None
    assert sans_sejours["lignes"] == []
    assert sans_sejours["consommations"][0]["chambre_id"] is None
    assert sans_sejours["consommations"][0]["quantite"] == 0

    ajouter_sejour(sans_sejours_id, ch2, date(2026, 12, 10), date(2026, 12, 13), user_id=reception)
    apres_ajout = fiche_sejour(sans_sejours_id)
    assert apres_ajout["consommations"][0]["chambre_id"] == ch2
    assert apres_ajout["consommations"][0]["quantite"] == 3
    assert apres_ajout["consommations"][0]["dates"] == [
        date(2026, 12, 10),
        date(2026, 12, 11),
        date(2026, 12, 12),
    ]

    # copier_consommations=False n'importe aucune consommation.
    sans_conso = fiche_sejour(dupliquer_reservation(source_id, reception, copier_consommations=False))
    assert sans_conso["consommations"] == []

    # Validations d'erreurs.
    with pytest.raises(FicheInvalide, match="introuvable"):
        dupliquer_reservation(999999, reception)
    for statut_interdit in (StatutReservation.annulee, StatutReservation.en_cours, StatutReservation.parti):
        with pytest.raises(FicheInvalide, match="Confirmé ou Option Devis"):
            dupliquer_reservation(source_id, reception, statut=statut_interdit)
    with pytest.raises(SejourInvalide, match="départ doit être après"):
        dupliquer_reservation(
            source_id,
            reception,
            nouvelle_date_debut=date(2026, 11, 5),
            nouvelle_date_fin=date(2026, 11, 5),
        )
    with pytest.raises(SejourInvalide, match="Séjour introuvable"):
        dupliquer_reservation(source_id, reception, chambres_par_sejour={999999: ch1})
    with pytest.raises(SejourInvalide, match="Chambre introuvable"):
        dupliquer_reservation(
            source_id,
            reception,
            chambres_par_sejour={fiche_sejour(source_id)["lignes"][0]["id"]: 999999},
        )

    # conflits_sejours : occupation en base, réservation annulée ignorée, chevauchement interne, chambre libre.
    annulee_id = nouvelle_reservation()
    ajouter_sejour(annulee_id, ch1, date(2026, 12, 20), date(2026, 12, 22), user_id=reception)
    annuler_reservation(annulee_id, reception)

    conflits = conflits_sejours(
        [
            (ch1, date(2026, 10, 18), date(2026, 10, 20)),
            (ch1, date(2026, 12, 20), date(2026, 12, 22)),
            (ch2, date(2026, 12, 1), date(2026, 12, 4)),
            (ch2, date(2026, 12, 3), date(2026, 12, 5)),
        ]
    )
    assert conflits == [
        {
            "chambre_id": ch1,
            "chambre_nom": "401",
            "date_debut": date(2026, 10, 18),
            "date_fin": date(2026, 10, 20),
        },
        {
            "chambre_id": ch2,
            "chambre_nom": "402",
            "date_debut": date(2026, 12, 3),
            "date_fin": date(2026, 12, 5),
        },
    ]
    assert conflits_sejours([(ch1, date(2027, 1, 10), date(2027, 1, 12))]) == []


def test_dupliquer_sejour_copie_champs_etiquettes_et_recalcule_taxes_par_defaut(
    reception: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    enregistrer_identite(_identite())
    type_chambre = creer_type_chambre("Double")
    type_reserve = creer_type_chambre("Suite")
    chambre_id = creer_chambre("501", 501, type_chambre_id=type_chambre)
    reservation_id = creer_reservation(creer_client("DUPONT", adresse="1 rue du Port, 29200 Brest"))
    enregistrer_fiche(reservation_id, reception, {"facturation": "DUPONT"})

    sejour_id = ajouter_sejour(
        reservation_id,
        chambre_id,
        ARRIVEE,
        DEPART,
        nom_client="Invité Spécial",
        adultes=2,
        enfants=1,
        prix_nuit_centimes=8500,
        user_id=reception,
        type_chambre_id=type_reserve,
        arrive=True,
    )
    with get_session() as session:
        chambre = session.get(Chambre, chambre_id)
        chambre.etat = EtatChambre.pret
        session.add(chambre)
        session.commit()

    tag_vip = creer_etiquette("VIP", "#f59e0b")
    tag_calme = creer_etiquette("Calme", "#10b981")
    ajouter_etiquette_sejour(sejour_id, tag_vip, reception)
    ajouter_etiquette_sejour(sejour_id, tag_calme, reception)

    taxe_defaut_id = fiche_sejour(reservation_id)["lignes"][0]["taxes_sejour"][0]["id"]
    modifier_taxe_sejour_du_sejour(
        taxe_defaut_id,
        statut_collecte=StatutCollecteTaxe.exoneree,
        motif_exoneration="Déplacement pro",
        user_id=reception,
    )
    taxe_sup_id = creer_taxe_sejour("Taxe additionnelle", 150, mode_calcul=ModeCalculTaxeSejour.forfait_sejour)
    ajouter_taxe_sejour_au_sejour(sejour_id, taxe_sup_id, user_id=reception)

    facturer(reservation_id, reception)

    appels_dispo: list[tuple[date, date]] = []
    monkeypatch.setattr(
        module_saisie,
        "signaler_modification_disponibilites",
        lambda debut, fin: appels_dispo.append((debut, fin)),
    )

    copie_id = dupliquer_sejour(sejour_id, reception)
    assert copie_id != sejour_id
    assert appels_dispo == [(ARRIVEE, DEPART)]

    with get_session() as session:
        chambre_apres = session.get(Chambre, chambre_id)
        assert chambre_apres is not None
        assert chambre_apres.etat == EtatChambre.pret
        source = session.get(Sejour, sejour_id)
        copie = session.get(Sejour, copie_id)
        assert source is not None and copie is not None
        assert source.facture_id is not None
        assert source.arrive is True
        assert copie.reservation_id == reservation_id
        assert copie.chambre_id == chambre_id
        assert copie.type_chambre_id == type_reserve
        assert copie.date_debut == ARRIVEE
        assert copie.date_fin == DEPART
        assert copie.nom_client == "Invité Spécial"
        assert copie.adultes == 2
        assert copie.enfants == 1
        assert copie.prix_nuit_centimes == 8500
        assert copie.montant_total_centimes is None
        assert copie.arrive is False
        assert copie.facture_id is None

    fiche = fiche_sejour(reservation_id)
    assert len(fiche["lignes"]) == 2
    ligne_copie = next(item for item in fiche["lignes"] if item["id"] == copie_id)
    assert {item["id"] for item in ligne_copie["etiquettes"]} == {tag_vip, tag_calme}
    assert len(ligne_copie["taxes_sejour"]) == 1
    taxe_copie = ligne_copie["taxes_sejour"][0]
    assert taxe_copie["synchronisee"] is True
    assert taxe_copie["statut_collecte"] is StatutCollecteTaxe.a_collecter
    assert taxe_copie["facture_id"] is None
    assert taxe_copie["montant"] == 800
    assert fiche["historique"][0]["description"] == (
        f"Séjour dupliqué : chambre 501 du {ARRIVEE:%d/%m/%Y} au {DEPART:%d/%m/%Y}"
    )

    annuler_reservation(reservation_id, reception)
    appels_dispo.clear()
    copie_annulee_id = dupliquer_sejour(copie_id, reception)
    assert copie_annulee_id not in {sejour_id, copie_id}
    assert appels_dispo == []


def test_dupliquer_sejour_conserve_montant_total_et_type_nul_et_refuse_inconnu(reception: int) -> None:
    type_chambre = creer_type_chambre("Standard")
    chambre_id = creer_chambre("502", 502, type_chambre_id=type_chambre)
    reservation_id = nouvelle_reservation()

    with get_session() as session:
        sejour = enregistrer_sejour(
            session,
            reservation_id=reservation_id,
            chambre_id=chambre_id,
            date_debut=ARRIVEE,
            date_fin=DEPART,
            prix_nuit_centimes=0,
            montant_total_centimes=12345,
            type_chambre_id=None,
        )
        session.commit()
        assert sejour.id is not None
        sejour_id = sejour.id

    copie_id = dupliquer_sejour(sejour_id, reception)
    with get_session() as session:
        copie = session.get(Sejour, copie_id)
        assert copie is not None
        assert copie.type_chambre_id is None
        assert copie.prix_nuit_centimes == 0
        assert copie.montant_total_centimes == 12345

    ligne_copie = next(item for item in fiche_sejour(reservation_id)["lignes"] if item["id"] == copie_id)
    assert ligne_copie["type_chambre_id"] is None
    assert ligne_copie["montant"] == 12345

    with pytest.raises(SejourInvalide, match="Séjour introuvable"):
        dupliquer_sejour(999999, reception)


def test_separer_sejour_deplace_sejour_etiquettes_taxes_et_options_de_copie(
    reception: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    client_id = creer_client("SEPARATION")
    type_std = creer_type_chambre("Standard")
    type_suite = creer_type_chambre("Suite")
    chambre_1 = creer_chambre("510", 510, type_chambre_id=type_std)
    chambre_2 = creer_chambre("511", 511, type_chambre_id=type_std)
    reservation_id = creer_reservation(client_id)

    enregistrer_fiche(
        reservation_id,
        reception,
        {
            "statut": StatutReservation.en_cours.value,
            "nom_occupant": "Occupant Principal",
            "telephone_occupant": "0612345678",
            "email_occupant": "occ@example.com",
            "heure_check_in": "15:00",
            "heure_check_out": "11:00",
            "partenaire": "Booking.com",
            "numero_reservation_partenaire": "BK-123",
            "notes": "Note séjour",
            "facturation": "Société ABC",
        },
    )
    with get_session() as session:
        res = session.get(Reservation, reservation_id)
        assert res is not None
        res.rcode = 9876
        res.notes_internes = "Note interne"
        res.notes_informatiques = "Note info"
        res.notes_facturation = "Ref commande 42"
        session.add(res)
        session.commit()

    fin_2 = DEPART + timedelta(days=1)
    sejour_1 = ajouter_sejour(reservation_id, chambre_1, ARRIVEE, DEPART, prix_nuit_centimes=6000, user_id=reception)
    sejour_2 = ajouter_sejour(
        reservation_id,
        chambre_2,
        ARRIVEE,
        fin_2,
        nom_client="Invité 2",
        adultes=2,
        enfants=1,
        prix_nuit_centimes=9000,
        user_id=reception,
        type_chambre_id=type_suite,
        arrive=True,
    )
    with get_session() as session:
        chambre = session.get(Chambre, chambre_2)
        assert chambre is not None
        chambre.etat = EtatChambre.pret
        session.add(chambre)
        session.commit()

    tag_vip = creer_etiquette("VIP", "#f59e0b")
    tag_calme = creer_etiquette("Calme", "#10b981")
    ajouter_etiquette_sejour(sejour_2, tag_vip, reception)
    ajouter_etiquette_sejour(sejour_2, tag_calme, reception)

    ligne_s2 = next(item for item in fiche_sejour(reservation_id)["lignes"] if item["id"] == sejour_2)
    modifier_taxe_sejour_du_sejour(
        ligne_s2["taxes_sejour"][0]["id"],
        statut_collecte=StatutCollecteTaxe.exoneree,
        motif_exoneration="Exonération test",
        user_id=reception,
    )
    ajouter_reglement(reservation_id, ModeReglement.carte, 5000, reception)

    prod_cafe = creer_produit("Café", 300)
    prod_eau = creer_produit("Eau", 400)
    prod_pdj = creer_produit("Petit-déjeuner", 1200, recurrent=True)
    cafe_510 = ajouter_consommation_produit(reservation_id, prod_cafe, user_id=reception)
    eau_511 = ajouter_consommation_produit(reservation_id, prod_eau, user_id=reception)
    modifier_chambre_consommation(reservation_id, eau_511, chambre_2, reception)
    pdj_511 = ajouter_consommation_produit(reservation_id, prod_pdj, 2, user_id=reception)
    modifier_chambre_consommation(reservation_id, pdj_511, chambre_2, reception)
    modifier_dates_consommation(reservation_id, pdj_511, chambre_2, reception, jour=DEPART, coche=True)

    appels_dispo: list[tuple[date, date]] = []
    monkeypatch.setattr(
        module_saisie,
        "signaler_modification_disponibilites",
        lambda debut, fin: appels_dispo.append((debut, fin)),
    )

    resultat = separer_sejour(
        sejour_2,
        reception,
        copier_notes=False,
        copier_facturation=False,
        transferer_consommations=True,
    )
    assert isinstance(resultat, ResultatSeparationSejour)
    assert resultat.reservation_id != reservation_id
    assert resultat.sejour_id == sejour_2
    assert resultat.consommations_transferees == 2
    assert appels_dispo == []

    with get_session() as session:
        source = session.get(Reservation, reservation_id)
        nouvelle = session.get(Reservation, resultat.reservation_id)
        chambre_apres = session.get(Chambre, chambre_2)
        assert source is not None and nouvelle is not None and chambre_apres is not None
        assert source.rcode == 9876
        assert nouvelle.uuid == resultat.reservation_uuid
        assert nouvelle.rcode is None
        assert nouvelle.client_id == client_id
        assert nouvelle.statut == StatutReservation.en_cours
        assert nouvelle.nom_occupant == "Occupant Principal"
        assert nouvelle.telephone_occupant == "0612345678"
        assert nouvelle.email_occupant == "occ@example.com"
        assert nouvelle.heure_check_in == "15:00"
        assert nouvelle.heure_check_out == "11:00"
        assert nouvelle.partenaire == "Booking.com"
        assert nouvelle.numero_reservation_partenaire == "BK-123"
        assert nouvelle.notes is None
        assert nouvelle.notes_internes is None
        assert nouvelle.notes_informatiques is None
        assert nouvelle.facturation is None
        assert nouvelle.notes_facturation is None
        assert chambre_apres.etat == EtatChambre.pret

    fiche_source = fiche_sejour(reservation_id)
    assert [item["id"] for item in fiche_source["lignes"]] == [sejour_1]
    assert [item["id"] for item in fiche_source["consommations"]] == [cafe_510]
    assert len(fiche_source["reglements"]) == 1
    assert fiche_source["historique"][0]["description"] == (
        f"Séjour séparé vers la réservation n° {resultat.reservation_id} : "
        f"chambre 511 du {ARRIVEE:%d/%m/%Y} au {fin_2:%d/%m/%Y} (2 consommations transférées)"
    )

    fiche_nouvelle = fiche_sejour(resultat.reservation_id)
    assert [item["id"] for item in fiche_nouvelle["lignes"]] == [sejour_2]
    ligne_nouvelle = fiche_nouvelle["lignes"][0]
    assert ligne_nouvelle["type_chambre_id"] == type_suite
    assert ligne_nouvelle["nom_client"] == "Invité 2"
    assert ligne_nouvelle["arrive"] is True
    assert {item["id"] for item in ligne_nouvelle["etiquettes"]} == {tag_vip, tag_calme}
    assert ligne_nouvelle["taxes_sejour"][0]["statut_collecte"] is StatutCollecteTaxe.exoneree
    assert ligne_nouvelle["taxes_sejour"][0]["motif_exoneration"] == "Exonération test"
    assert {item["id"] for item in fiche_nouvelle["consommations"]} == {eau_511, pdj_511}
    conso_pdj = next(item for item in fiche_nouvelle["consommations"] if item["id"] == pdj_511)
    assert conso_pdj["dates"] == [ARRIVEE, ARRIVEE + timedelta(days=1), DEPART]
    assert fiche_nouvelle["reglements"] == []
    assert fiche_nouvelle["historique"][0]["description"] == (
        f"Séjour séparé depuis la réservation n° {reservation_id} : "
        f"chambre 511 du {ARRIVEE:%d/%m/%Y} au {fin_2:%d/%m/%Y} (2 consommations transférées)"
    )


def test_separer_sejour_refuse_unique_facture_inconnu_et_signale_si_changement_annulation(
    reception: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    enregistrer_identite(_identite())
    with pytest.raises(SejourInvalide, match="Séjour introuvable"):
        separer_sejour(999999, reception)

    chambre_1 = creer_chambre("512", 512)
    chambre_2 = creer_chambre("513", 513)
    reservation_id = creer_reservation(creer_client("SEP CONTROLES", adresse="1 rue du Port, 29200 Brest"))
    enregistrer_fiche(reservation_id, reception, {"facturation": "SEP CONTROLES"})

    sejour_1 = ajouter_sejour(reservation_id, chambre_1, ARRIVEE, DEPART, prix_nuit_centimes=5000, user_id=reception)
    with pytest.raises(SejourInvalide, match="unique séjour"):
        separer_sejour(sejour_1, reception)

    conso_facturee = ajouter_consommation(reservation_id, "Thé", 1, 300, reception)
    facturer(reservation_id, reception)

    sejour_1_bis = ajouter_sejour(
        reservation_id,
        chambre_1,
        DEPART,
        DEPART + timedelta(days=2),
        prix_nuit_centimes=5500,
        user_id=reception,
    )
    with pytest.raises(SejourInvalide, match="déjà facturé"):
        separer_sejour(sejour_1, reception)

    # Une consommation déjà facturée n'est jamais transférée même si transferer_consommations=True.
    res_conso_fact = separer_sejour(sejour_1_bis, reception, transferer_consommations=True)
    assert res_conso_fact.consommations_transferees == 0
    assert [c["id"] for c in fiche_sejour(reservation_id)["consommations"]] == [conso_facturee]

    # Sans transfert demandé, une consommation non facturée reste sur l'origine et passe sur la chambre restante.
    res_sans_transfert = creer_reservation(creer_client("SANS TRANSFERT"))
    s_orig = ajouter_sejour(res_sans_transfert, chambre_1, ARRIVEE, DEPART, prix_nuit_centimes=5000, user_id=reception)
    s_autre = ajouter_sejour(res_sans_transfert, chambre_2, ARRIVEE, DEPART, prix_nuit_centimes=6000, user_id=reception)
    prod = creer_produit("Jus", 450)
    conso_jus = ajouter_consommation_produit(res_sans_transfert, prod, user_id=reception)
    modifier_chambre_consommation(res_sans_transfert, conso_jus, chambre_2, reception)

    res_sep_sans = separer_sejour(s_autre, reception, transferer_consommations=False)
    assert res_sep_sans.consommations_transferees == 0
    assert [c["id"] for c in fiche_sejour(res_sans_transfert)["consommations"]] == [conso_jus]
    assert fiche_sejour(res_sans_transfert)["consommations"][0]["chambre_id"] == chambre_1
    assert fiche_sejour(res_sep_sans.reservation_id)["consommations"] == []

    # Séparer depuis une réservation annulée en remettant le statut à Confirmée signale le planning.
    s_annulee_2 = ajouter_sejour(
        res_sans_transfert, chambre_2, ARRIVEE, DEPART, prix_nuit_centimes=6000, user_id=reception
    )
    assert s_orig != s_annulee_2
    annuler_reservation(res_sans_transfert, reception)
    appels_dispo: list[tuple[date, date]] = []
    monkeypatch.setattr(
        module_saisie,
        "signaler_modification_disponibilites",
        lambda debut, fin: appels_dispo.append((debut, fin)),
    )
    res_reprise = separer_sejour(s_annulee_2, reception, copier_statut=False)
    assert fiche_sejour(res_reprise.reservation_id)["reservation"]["statut"] == StatutReservation.confirmee
    assert appels_dispo == [(ARRIVEE, DEPART)]


def test_chambres_occupees_et_types_virtuels(reception: int) -> None:
    type_double = creer_type_chambre("Double")
    type_suite = creer_type_chambre("Suite")
    type_twin = creer_type_chambre("Twin")
    v_double_a = creer_chambre_virtuelle(type_double, "VD1", 90, 60)
    v_double_b = creer_chambre_virtuelle(type_double, "VD2", 95, 65)
    v_twin = creer_chambre_virtuelle(type_twin, "VT1", 85, 55)

    ch_editee = creer_chambre("601", 1, type_chambre_id=type_double)
    ch_virtuelle = creer_chambre(
        "602",
        2,
        type_chambre_id=type_suite,
        chambres_virtuelles_ids=[v_twin, v_double_b, v_double_a],
    )
    ch_autre_resa = creer_chambre("603", 3, type_chambre_id=type_suite)
    ch_annulee = creer_chambre("604", 4, type_chambre_id=type_double)
    ch_no_show = creer_chambre("605", 5, type_chambre_id=type_double)
    ch_bloquee = creer_chambre("606", 6, type_chambre_id=type_double)
    ch_info = creer_chambre("607", 7, type_chambre_id=type_double)
    ch_adjacente = creer_chambre("608", 8, type_chambre_id=type_double)

    chambres_par_id = {ch["id"]: ch for ch in lister_chambres()}
    assert chambres_par_id[ch_editee]["types_virtuels_ids"] == []
    assert chambres_par_id[ch_virtuelle]["types_virtuels_ids"] == sorted([type_double, type_twin])

    debut, fin = date(2026, 11, 10), date(2026, 11, 13)
    resa_1 = creer_reservation(creer_client("OCC RESA 1"))
    sejour_edite = ajouter_sejour(resa_1, ch_editee, debut, fin, user_id=reception)
    ajouter_sejour(resa_1, ch_virtuelle, debut + timedelta(days=1), fin, user_id=reception)

    resa_2 = creer_reservation(creer_client("OCC RESA 2"))
    ajouter_sejour(resa_2, ch_autre_resa, debut + timedelta(days=2), fin + timedelta(days=1), user_id=reception)
    ajouter_sejour(resa_2, ch_adjacente, fin, fin + timedelta(days=2), user_id=reception)

    resa_annulee = creer_reservation(creer_client("OCC ANNULEE"))
    ajouter_sejour(resa_annulee, ch_annulee, debut, fin, user_id=reception)
    annuler_reservation(resa_annulee, reception)

    resa_no_show = creer_reservation(creer_client("OCC NO SHOW"))
    ajouter_sejour(resa_no_show, ch_no_show, debut, fin, user_id=reception)
    declarer_no_show(resa_no_show, reception)

    creer_evenement(
        date_debut=debut + timedelta(days=2),
        date_fin=debut + timedelta(days=2),
        importance=ImportanceEvenement.bloquant,
        bloquer_reservations=True,
        chambres_ids=[ch_bloquee],
    )
    creer_evenement(
        date_debut=debut,
        date_fin=fin,
        importance=ImportanceEvenement.informative,
        bloquer_reservations=False,
        chambres_ids=[ch_info],
    )

    assert chambres_occupees(fin, debut) == set()
    assert chambres_occupees(debut, debut) == set()
    assert chambres_occupees(debut, fin) == {ch_editee, ch_virtuelle, ch_autre_resa, ch_bloquee}
    assert chambres_occupees(debut, fin, sejour_exclu_id=sejour_edite) == {ch_virtuelle, ch_autre_resa, ch_bloquee}
    assert chambres_occupees(debut, fin, reservation_exclue_id=resa_1) == {ch_autre_resa, ch_bloquee}

    # Un événement bloquant sur toutes les chambres marque l'ensemble du parc.
    creer_evenement(
        date_debut=date(2026, 12, 1),
        date_fin=date(2026, 12, 2),
        importance=ImportanceEvenement.bloquant,
        bloquer_reservations=True,
        toutes_chambres=True,
    )
    assert chambres_occupees(date(2026, 12, 2), date(2026, 12, 4)) == set(chambres_par_id)
    assert chambres_occupees(date(2026, 12, 3), date(2026, 12, 4)) == set()


def test_nouveaux_champs_controles_et_inchange_sur_types_et_virtuelles(base) -> None:
    type_id = creer_type_chambre(
        "Familiale",
        nom_raccourci="FAM",
        prix_defaut=140,
        prix_mini=80,
        prix_maxi=250,
        capacite=4,
        nature=NatureHebergement.appartement,
        description="  Grand séjour  ",
    )
    type_lu = ecran_parametres()["types"][0]
    assert (
        type_lu["capacite"],
        type_lu["prix_maxi"],
        type_lu["nature"],
        type_lu["description"],
    ) == (4, 250.0, NatureHebergement.appartement, "Grand séjour")

    # INCHANGE préserve les valeurs optionnelles, None les efface.
    assert enregistrer_type_chambre(type_id, "Familiale", "FAM", 140, 80, False) is False
    assert enregistrer_type_chambre(type_id, "Familiale", "FAM", 150, 80, False) is True
    type_lu = ecran_parametres()["types"][0]
    assert (type_lu["capacite"], type_lu["prix_maxi"], type_lu["nature"]) == (
        4,
        250.0,
        NatureHebergement.appartement,
    )
    assert enregistrer_type_chambre(
        type_id, "Familiale", "FAM", 150, 80, False, capacite=None, prix_maxi=None, nature=None
    ) is True
    type_lu = ecran_parametres()["types"][0]
    assert (type_lu["capacite"], type_lu["prix_maxi"], type_lu["nature"]) == (None, None, None)

    # Contrôles type réel.
    with pytest.raises(CatalogueInvalide, match="capacité"):
        creer_type_chambre("T1", capacite=0)
    with pytest.raises(CatalogueInvalide, match="capacité"):
        creer_type_chambre("T1", capacite=2.5)
    with pytest.raises(CatalogueInvalide, match="prix ne peut pas être négatif"):
        creer_type_chambre("T1", prix_maxi=-10)
    with pytest.raises(CatalogueInvalide, match="Le prix minimum dépasse le prix maximum"):
        creer_type_chambre("T1", prix_mini=100, prix_maxi=80)
    # prix_maxi = 0 signifie aucun maximum.
    assert creer_type_chambre("T0", prix_mini=100, prix_maxi=0) > 0
    with pytest.raises(CatalogueInvalide, match="nature"):
        creer_type_chambre("T1", nature="igloo")

    # Chambre virtuelle : nouveaux champs, INCHANGE et contrôles.
    virtuelle_id = creer_chambre_virtuelle(
        type_id,
        "F2",
        110,
        70,
        nom=" Familiale 2 pers ",
        capacite=3,
        enfants=1,
        baisse_disponibilite=2,
        prix_maxi=200,
        channel_manager_uniquement=True,
    )
    virtuelle_lue = next(t for t in ecran_parametres()["types"] if t["id"] == type_id)["virtuelles"][0]
    assert (
        virtuelle_lue["nom"],
        virtuelle_lue["capacite"],
        virtuelle_lue["enfants"],
        virtuelle_lue["baisse_disponibilite"],
        virtuelle_lue["prix_maxi"],
        virtuelle_lue["channel_manager_uniquement"],
    ) == ("Familiale 2 pers", 3, 1, 2, 200.0, True)

    assert enregistrer_chambre_virtuelle(virtuelle_id, "F2", 110, 70) is False
    assert enregistrer_chambre_virtuelle(virtuelle_id, "F2", 115, 70) is True
    virtuelle_lue = next(t for t in ecran_parametres()["types"] if t["id"] == type_id)["virtuelles"][0]
    assert (virtuelle_lue["nom"], virtuelle_lue["capacite"], virtuelle_lue["enfants"]) == ("Familiale 2 pers", 3, 1)

    with pytest.raises(CatalogueInvalide, match="enfants"):
        creer_chambre_virtuelle(type_id, "F3", 100, 60, enfants=-1)
    with pytest.raises(CatalogueInvalide, match="inférieur à la capacité"):
        creer_chambre_virtuelle(type_id, "F3", 100, 60, capacite=2, enfants=2)
    with pytest.raises(CatalogueInvalide, match="baisse"):
        creer_chambre_virtuelle(type_id, "F3", 100, 60, baisse_disponibilite=-1)
    with pytest.raises(CatalogueInvalide, match="Le prix minimum dépasse le prix maximum"):
        creer_chambre_virtuelle(type_id, "F3", 100, 90, prix_maxi=80)

    # Unicité du nom raccourci dans les deux sens entre types et virtuelles.
    with pytest.raises(CatalogueInvalide, match="Ce nom raccourci existe déjà"):
        creer_type_chambre("Autre", nom_raccourci="F2")
    autre_type = creer_type_chambre("Autre", nom_raccourci="AUT")
    with pytest.raises(CatalogueInvalide, match="Ce nom raccourci existe déjà"):
        enregistrer_type_chambre(autre_type, "Autre", "F2", 0, 0, False)
    with pytest.raises(CatalogueInvalide, match="Ce nom raccourci existe déjà"):
        enregistrer_chambre_virtuelle(virtuelle_id, "AUT", 115, 70)


def test_suppression_deux_temps_annulation_et_nettoyage_photos(base) -> None:
    # Type non connu de WuBook : suppression immédiate et effacement de ses photos.
    local_id = creer_type_chambre("Local")
    photo_id = ajouter_photo(local_id, "vue.png", b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)
    assert photo_id > 0
    cle_photo = ecran_parametres()["types"][0]["photos"][0]["uuid"]
    with get_session() as session:
        from ma_receptionniste.models import PhotoTypeChambre

        cle_stockage = session.get(PhotoTypeChambre, photo_id).cle_stockage
    assert obtenir_stockage().existe(cle_stockage)
    assert cle_photo

    assert supprimer_type_chambre(local_id) is True
    assert not obtenir_stockage().existe(cle_stockage)
    assert ecran_parametres()["types"] == []

    # Type et virtuelle connus de WuBook : marqués a_supprimer=True.
    type_id = creer_type_chambre("Double", nom_raccourci="DC", prix_defaut=85)
    virtuelle_id = creer_chambre_virtuelle(type_id, "SC", 75, 50)
    with get_session() as session:
        type_db = session.get(TypeChambre, type_id)
        type_db.wubook_id = 1001
        virtuelle_db = session.get(ChambreVirtuelle, virtuelle_id)
        virtuelle_db.wubook_id = 1003
        session.add_all(
            [
                type_db,
                virtuelle_db,
                ChambreTarif(wubook_id=1001, nom="Double"),
                ChambreTarif(wubook_id=1003, nom="Single", parent_wubook_id=1001),
            ]
        )
        session.commit()

    # Tant que la virtuelle n'est pas marquée à supprimer, le type ne peut pas être marqué.
    with pytest.raises(CatalogueInvalide, match="Ce type est utilisé par une chambre virtuelle"):
        supprimer_type_chambre(type_id)

    assert supprimer_chambre_virtuelle(virtuelle_id) is False
    assert ecran_parametres()["types"][0]["virtuelles"][0]["a_supprimer"] is True

    # Maintenant la virtuelle est marquée à supprimer : le type peut être marqué à son tour.
    assert supprimer_type_chambre(type_id) is False
    assert ecran_parametres()["types"][0]["a_supprimer"] is True

    # Refus de créer une virtuelle sous un type à supprimer.
    with pytest.raises(CatalogueInvalide, match="marqué à supprimer"):
        creer_chambre_virtuelle(type_id, "S2", 70, 50)

    # Refus d'annuler la suppression de la virtuelle tant que le type est à supprimer.
    with pytest.raises(CatalogueInvalide, match="Annulez d'abord la suppression du type"):
        annuler_suppression_chambre_virtuelle(virtuelle_id)

    annuler_suppression_type_chambre(type_id)
    assert ecran_parametres()["types"][0]["a_supprimer"] is False
    annuler_suppression_chambre_virtuelle(virtuelle_id)
    assert ecran_parametres()["types"][0]["virtuelles"][0]["a_supprimer"] is False
