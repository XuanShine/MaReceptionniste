"""Écritures de la fiche séjour, appelées comme le font les pages, et ce que la fiche relit ensuite."""

from datetime import UTC, date, datetime

import pytest
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session

from ma_receptionniste.consultations import (
    charger_planning,
    ecran_parametres,
    fiche_sejour,
    libelle_client,
    lister_clients,
    lister_reservations,
    normaliser_nom,
    rechercher_clients,
)
from ma_receptionniste.db import get_session
from ma_receptionniste.facturation import (
    IdentiteFacturation,
    destinataire_de_sejour,
    email_du_sejour,
    enregistrer_identite,
)
from ma_receptionniste.models import (
    Chambre,
    EtatChambre,
    FormeJuridique,
    ModeReglement,
    RegimeTVA,
    Reservation,
    StatutReservation,
    User,
)
from ma_receptionniste.saisie import (
    CatalogueInvalide,
    FacturationImpossible,
    FicheInvalide,
    ReglementInvalide,
    ajouter_consommation,
    ajouter_reglement,
    ajouter_sejour,
    annuler_reservation,
    attribuer_chambres_virtuelles,
    attribuer_type_chambre,
    creer_chambre,
    creer_chambre_virtuelle,
    creer_client,
    creer_occupation_chambre,
    creer_reservation,
    creer_type_chambre,
    definir_arrivee_sejour,
    enregistrer_chambre_virtuelle,
    enregistrer_fiche,
    enregistrer_type_chambre,
    facturer,
    modifier_etage_chambre,
    modifier_occupation_chambre,
    modifier_reglement,
    modifier_sejour,
    renommer_type_chambre,
    reprendre_reservation,
    supprimer_chambre_virtuelle,
    supprimer_occupation_chambre,
    supprimer_reglement,
    supprimer_sejour,
    supprimer_type_chambre,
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


def test_facturer_refuse_une_reservation_annulee(reception: int) -> None:
    reservation_id = nouvelle_reservation()
    annuler_reservation(reservation_id, reception)

    with pytest.raises(FacturationImpossible):
        facturer(reservation_id, reception)
    assert fiche_sejour(reservation_id)["reservation"]["numero_facture"] is None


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
    assert descriptions(reservation_id) == ["Réservation annulée"]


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
        "prix_defaut": 0.0,
        "prix_mini": 0.0,
        "channel_manager_uniquement": False,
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
    raccourci: str, virtuelle_id: int, prix_defaut: float = 0.0, prix_mini: float = 0.0, description: str = ""
) -> dict:
    return {
        "id": virtuelle_id,
        "wubook_id": None,
        "description": description,
        "nom_raccourci": raccourci,
        "prix_defaut": prix_defaut,
        "prix_mini": prix_mini,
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
    assert creer_chambre_virtuelle(autre_id, "2B", 12, 0) > 0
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
    assert types["Suite"]["virtuelles"][0]["nom_raccourci"] == "2B"

    supprimer_chambre_virtuelle(premiere)
    supprimer_chambre_virtuelle(seconde)
    with pytest.raises(CatalogueInvalide, match="Cette chambre virtuelle est introuvable"):
        supprimer_chambre_virtuelle(premiere)
    assert ecran_parametres()["types"][0]["virtuelles"] == []
    supprimer_type_chambre(type_id)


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
