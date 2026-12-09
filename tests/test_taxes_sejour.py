"""Tests métier, migration, dashboard et facturation des taxes de séjour."""

from datetime import date, timedelta
from uuid import uuid4
from zipfile import ZipFile

import pytest
from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, SQLModel, create_engine, select

from ma_receptionniste.auth import register_user
from ma_receptionniste.consultations import fiche_sejour
from ma_receptionniste.dashboard import charger_dashboard_pilotage
from ma_receptionniste.db import create_db_and_tables
from ma_receptionniste.facturation import (
    CategorieLigne,
    DestinataireFacture,
    IdentiteFacturation,
    contenu_apercu,
    emettre_facture,
    enregistrer_identite,
    preparer_apercu,
    preparer_devis,
)
from ma_receptionniste.facturation_odt import contexte_apercu, contexte_devis, contexte_facture, rendre_odt
from ma_receptionniste.facturation_pdf import archiver_devis, generer_pdf
from ma_receptionniste.models import (
    Chambre,
    Client,
    FormeJuridique,
    ModeCalculTaxeSejour,
    RegimeTVA,
    Reservation,
    Sejour,
    SejourTaxeSejour,
    SejourTaxeSejourDate,
    StatutCollecteTaxe,
    TaxeSejour,
    TypeDestinataire,
)
from ma_receptionniste.saisie import (
    ajouter_sejour,
    creer_chambre,
    creer_client,
    creer_reservation,
    creer_type_chambre,
    deloger_sejours,
    modifier_sejour,
    supprimer_sejour,
)
from ma_receptionniste.taxes_sejour import (
    NOM_TAXE_DEFAUT,
    TaxeSejourInvalide,
    ajouter_taxe_sejour_au_sejour,
    creer_taxe_sejour,
    definir_taxe_sejour_active,
    lister_taxes_sejour,
    modifier_taxe_sejour,
    modifier_taxe_sejour_du_sejour,
    resynchroniser_taxes_sejour,
    supprimer_taxe_sejour,
    supprimer_taxe_sejour_du_sejour,
)


def _identite_test() -> None:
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


def _destinataire_test() -> DestinataireFacture:
    return DestinataireFacture(
        type=TypeDestinataire.particulier,
        nom="DUPONT",
        adresse="1 rue du Port, 29200 Brest",
        adresse_facturation=None,
        siren=None,
        numero_tva=None,
        reference_commande=None,
    )


@pytest.fixture
def base_brute() -> Engine:
    engine = create_engine("sqlite://")

    @event.listens_for(engine, "connect")
    def activer_cles(connexion, _) -> None:
        connexion.execute("PRAGMA foreign_keys=ON")

    SQLModel.metadata.create_all(engine)
    yield engine
    engine.dispose()


@pytest.mark.parametrize("cote", ["sejour", "taxe"])
@pytest.mark.parametrize("mode", ["sql", "orm"])
def test_cascades_et_contraintes_taxes_sejour(base_brute: Engine, cote: str, mode: str) -> None:
    with Session(base_brute) as session:
        c = Client(nom="Dupont")
        ch = Chambre(nom="101", position=1)
        session.add_all([c, ch])
        session.flush()
        res = Reservation(client_id=c.id)
        session.add(res)
        session.flush()
        sejour = Sejour(
            reservation_id=res.id,
            chambre_id=ch.id,
            date_debut=date(2026, 7, 1),
            date_fin=date(2026, 7, 3),
        )
        t1 = TaxeSejour(nom="Taxe A", prix_unitaire_centimes=200, wubook_addon_id=10)
        t2 = TaxeSejour(nom="Taxe B", prix_unitaire_centimes=300, wubook_addon_id=None)
        t3 = TaxeSejour(nom="Taxe C", prix_unitaire_centimes=400, wubook_addon_id=None)
        session.add_all([sejour, t1, t2, t3])
        session.commit()

        # Doublon nom ou wubook_addon_id interdit
        session.add(TaxeSejour(nom="Taxe A", prix_unitaire_centimes=100))
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()

        session.add(TaxeSejour(nom="Taxe D", prix_unitaire_centimes=100, wubook_addon_id=10))
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()

        sejour = session.exec(select(Sejour)).one()
        t1 = session.exec(select(TaxeSejour).where(TaxeSejour.nom == "Taxe A")).one()
        ligne = SejourTaxeSejour(
            sejour_id=sejour.id,
            taxe_sejour_id=t1.id,
            libelle="Taxe A",
            prix_unitaire_centimes=200,
            quantite_par_nuit=1,
            quantite=2,
            dates=[
                SejourTaxeSejourDate(date=date(2026, 7, 1)),
                SejourTaxeSejourDate(date=date(2026, 7, 2)),
            ],
        )
        session.add(ligne)
        session.commit()
        sejour_id, taxe_id = sejour.id, t1.id

    if mode == "sql":
        with base_brute.begin() as connexion:
            if cote == "sejour":
                connexion.exec_driver_sql("DELETE FROM sejour WHERE id = ?", (sejour_id,))
            else:
                connexion.exec_driver_sql("DELETE FROM taxe_sejour WHERE id = ?", (taxe_id,))
    else:
        with Session(base_brute) as session:
            cible = session.get(Sejour, sejour_id) if cote == "sejour" else session.get(TaxeSejour, taxe_id)
            session.delete(cible)
            session.commit()

    with Session(base_brute) as session:
        lignes = session.exec(select(SejourTaxeSejour)).all()
        dates = session.exec(select(SejourTaxeSejourDate)).all()
        if cote == "sejour":
            assert lignes == []
            assert dates == []
        else:
            assert len(lignes) == 1
            assert lignes[0].taxe_sejour_id is None
            assert lignes[0].libelle == "Taxe A"
            assert len(dates) == 2


def test_crud_catalogue_validite_et_chevauchement(base) -> None:
    taxes = lister_taxes_sejour()
    assert len(taxes) == 1
    defaut_id = taxes[0]["id"]
    assert taxes[0]["nom"] == NOM_TAXE_DEFAUT
    assert taxes[0]["par_defaut"] is True

    # Validations basiques
    with pytest.raises(TaxeSejourInvalide, match="nom"):
        creer_taxe_sejour("   ", 200)
    with pytest.raises(TaxeSejourInvalide, match="existe déjà"):
        creer_taxe_sejour("taxe de séjour", 200)
    with pytest.raises(TaxeSejourInvalide, match="négatif"):
        creer_taxe_sejour("Autre", -10)
    with pytest.raises(TaxeSejourInvalide, match="date de fin"):
        creer_taxe_sejour(
            "Borne invalide", 200, date_debut_validite=date(2027, 1, 10), date_fin_validite=date(2027, 1, 5)
        )
    with pytest.raises(TaxeSejourInvalide, match="désactivée"):
        creer_taxe_sejour("Inactive défaut", 200, par_defaut=True, actif=False)

    # Chevauchement refusé entre taxes par défaut actives
    with pytest.raises(TaxeSejourInvalide, match="chevauche"):
        creer_taxe_sejour("Taxe 2027", 300, date_debut_validite=date(2027, 1, 1), par_defaut=True)

    # On borne la taxe initiale à 2026-12-31, puis on ajoute 2027 à partir de 2027-01-01
    assert modifier_taxe_sejour(
        defaut_id,
        "Taxe 2026",
        200,
        date_fin_validite=date(2026, 12, 31),
        par_defaut=True,
    )
    assert not modifier_taxe_sejour(
        defaut_id,
        "Taxe 2026",
        200,
        date_fin_validite=date(2026, 12, 31),
        par_defaut=True,
    )

    t2027_id = creer_taxe_sejour(
        "Taxe 2027",
        300,
        date_debut_validite=date(2027, 1, 1),
        par_defaut=True,
        wubook_addon_id="99",
    )
    with pytest.raises(TaxeSejourInvalide, match="WuBook"):
        creer_taxe_sejour("Taxe doublon wubook", 100, wubook_addon_id=99)

    # Chevauchement même sur 1 jour (2026-12-31) refusé
    with pytest.raises(TaxeSejourInvalide, match="chevauche"):
        creer_taxe_sejour(
            "Taxe cheval",
            250,
            date_debut_validite=date(2026, 12, 31),
            date_fin_validite=date(2027, 1, 5),
            par_defaut=True,
        )

    # Désactiver retire par_defaut
    assert definir_taxe_sejour_active(t2027_id, False)
    assert not definir_taxe_sejour_active(t2027_id, False)
    t2027 = next(t for t in lister_taxes_sejour() if t["id"] == t2027_id)
    assert (t2027["actif"], t2027["par_defaut"]) == (False, False)
    assert [t["id"] for t in lister_taxes_sejour(actives_seulement=True)] == [defaut_id]

    with pytest.raises(TaxeSejourInvalide, match="Réactivez"):
        modifier_taxe_sejour(t2027_id, "Taxe 2027", 300, par_defaut=True)

    supprimer_taxe_sejour(t2027_id)
    assert [t["id"] for t in lister_taxes_sejour()] == [defaut_id]


def test_sejour_multi_periodes_et_prorata_dashboard(base) -> None:
    defaut_id = lister_taxes_sejour()[0]["id"]
    modifier_taxe_sejour(defaut_id, "Taxe 2026", 200, date_fin_validite=date(2026, 12, 31), par_defaut=True)
    creer_taxe_sejour("Taxe 2027", 300, date_debut_validite=date(2027, 1, 1), par_defaut=True)

    ch_id = creer_chambre("101", 1)
    res_id = creer_reservation(creer_client("Martin"))
    sejour_id = ajouter_sejour(
        res_id,
        ch_id,
        date(2026, 12, 30),
        date(2027, 1, 2),
        adultes=2,
        enfants=1,
        prix_nuit_centimes=10000,
    )

    fiche = fiche_sejour(res_id)
    taxes = fiche["lignes"][0]["taxes_sejour"]
    assert len(taxes) == 2
    assert [(t["libelle"], t["dates"], t["quantite_par_nuit"], t["quantite"], t["montant"]) for t in taxes] == [
        ("Taxe 2026", [date(2026, 12, 30), date(2026, 12, 31)], 2, 4, 800),
        ("Taxe 2027", [date(2027, 1, 1)], 2, 2, 600),
    ]
    assert fiche["totaux"].taxe_sejour == 1400

    # Dashboard : prorata exact décembre (800) et janvier (600)
    dec = charger_dashboard_pilotage("mois_en_cours", aujourd_hui=date(2026, 12, 15))
    jan = charger_dashboard_pilotage("mois_en_cours", aujourd_hui=date(2027, 1, 15))
    assert dec["indicateurs"]["ca_taxe_sejour_centimes"] == 800
    assert jan["indicateurs"]["ca_taxe_sejour_centimes"] == 600

    # Prolongation jusqu'au 3 janvier -> 2 nuits sur 2027
    modifier_sejour(sejour_id, ch_id, date(2026, 12, 30), date(2027, 1, 3), 2, 1, 10000, None)
    taxes_apres = fiche_sejour(res_id)["lignes"][0]["taxes_sejour"]
    assert [(t["dates"], t["montant"]) for t in taxes_apres] == [
        ([date(2026, 12, 30), date(2026, 12, 31)], 800),
        ([date(2027, 1, 1), date(2027, 1, 2)], 1200),
    ]

    # Raccourcissement au 1er janvier -> le segment 2027 disparaît
    modifier_sejour(sejour_id, ch_id, date(2026, 12, 30), date(2027, 1, 1), 2, 1, 10000, None)
    taxes_courtes = fiche_sejour(res_id)["lignes"][0]["taxes_sejour"]
    assert len(taxes_courtes) == 1
    assert taxes_courtes[0]["libelle"] == "Taxe 2026"
    assert taxes_courtes[0]["montant"] == 800


def test_modes_de_calcul_taxes_sejour(base) -> None:
    defaut_id = lister_taxes_sejour()[0]["id"]
    ch_id = creer_chambre("101", 1)
    debut, fin = date(2026, 11, 29), date(2026, 12, 2)  # 2 nuits nov, 1 nuit déc

    # 1. par_adulte_et_nuit
    r1 = creer_reservation(creer_client("A"))
    ajouter_sejour(r1, ch_id, debut, fin, adultes=2, enfants=2, prix_nuit_centimes=8000)
    assert fiche_sejour(r1)["totaux"].taxe_sejour == 1200

    # 2. par_personne_et_nuit
    modifier_taxe_sejour(defaut_id, "Taxe personne", 150, mode_calcul=ModeCalculTaxeSejour.par_personne_et_nuit)
    r2 = creer_reservation(creer_client("B"))
    ajouter_sejour(r2, ch_id, debut, fin, adultes=2, enfants=2, prix_nuit_centimes=8000)
    l2 = fiche_sejour(r2)["lignes"][0]["taxes_sejour"][0]
    assert (l2["quantite_par_nuit"], l2["quantite"], l2["montant"]) == (4, 12, 1800)

    # 3. forfait_sejour (proratisé sur le dashboard)
    modifier_taxe_sejour(defaut_id, "Taxe forfait", 300, mode_calcul=ModeCalculTaxeSejour.forfait_sejour)
    r3 = creer_reservation(creer_client("C"))
    ajouter_sejour(r3, ch_id, debut, fin, adultes=2, enfants=2, prix_nuit_centimes=8000)
    l3 = fiche_sejour(r3)["lignes"][0]["taxes_sejour"][0]
    assert (l3["quantite_par_nuit"], l3["quantite"], l3["montant"]) == (0, 1, 300)

    # Décembre 2026 : r1 (2 ad * 1 nuit * 200 = 400) + r2 (4 pers * 1 nuit * 150 = 600) + r3 (300 * 1/3 = 100)
    dec = charger_dashboard_pilotage("mois_en_cours", aujourd_hui=date(2026, 12, 10))
    assert dec["indicateurs"]["ca_taxe_sejour_centimes"] == 400 + 600 + 100


def test_synchro_copie_tarif_delogement_et_personnalisation(base) -> None:
    defaut_id = lister_taxes_sejour()[0]["id"]
    ch1 = creer_chambre("101", 1)
    ch2 = creer_chambre("102", 2)
    res_id = creer_reservation(creer_client("Leroy"))
    debut, fin = date(2026, 8, 10), date(2026, 8, 13)
    sejour_id = ajouter_sejour(res_id, ch1, debut, fin, adultes=1, enfants=0, prix_nuit_centimes=9000)

    # Modifier le catalogue ne réécrit pas le tarif copié sur le séjour (même après modif d'adultes)
    modifier_taxe_sejour(defaut_id, NOM_TAXE_DEFAUT, 350)
    assert fiche_sejour(res_id)["totaux"].taxe_sejour == 600

    modifier_sejour(sejour_id, ch1, debut, fin, 2, 0, 9000, None)
    assert fiche_sejour(res_id)["totaux"].taxe_sejour == 1200

    # Délogement : la taxe suit le séjour sur la chambre 102
    deloger_sejours({sejour_id: ch2})
    assert fiche_sejour(res_id)["lignes"][0]["chambre_id"] == ch2
    assert fiche_sejour(res_id)["totaux"].taxe_sejour == 1200

    # Personnalisation manuelle (exonération motivée) : reste préservée lors d'une modification du séjour
    tid = fiche_sejour(res_id)["lignes"][0]["taxes_sejour"][0]["id"]
    assert modifier_taxe_sejour_du_sejour(
        tid,
        statut_collecte=StatutCollecteTaxe.exoneree,
        motif_exoneration="Saisonnier",
    )
    modifier_sejour(sejour_id, ch2, debut, fin + timedelta(days=1), 3, 0, 9000, None)
    taxes = fiche_sejour(res_id)["lignes"][0]["taxes_sejour"]
    assert len(taxes) == 1
    assert taxes[0]["synchronisee"] is False
    assert taxes[0]["statut_collecte"] is StatutCollecteTaxe.exoneree
    assert taxes[0]["motif_exoneration"] == "Saisonnier"
    assert taxes[0]["dates"] == [debut, debut + timedelta(days=1), debut + timedelta(days=2)]
    assert fiche_sejour(res_id)["totaux"].taxe_sejour == 0

    # Si le séjour est raccourci, les nuits hors séjour sont retirées
    modifier_sejour(sejour_id, ch2, debut, debut + timedelta(days=2), 3, 0, 9000, None)
    taxes_reduites = fiche_sejour(res_id)["lignes"][0]["taxes_sejour"]
    assert taxes_reduites[0]["dates"] == [debut, debut + timedelta(days=1)]

    # Resynchronisation forcée -> repart sur le tarif catalogue courant (350) sur les 2 nuits restantes
    resynchroniser_taxes_sejour(sejour_id)
    taxes_reset = fiche_sejour(res_id)["lignes"][0]["taxes_sejour"]
    assert len(taxes_reset) == 1
    assert taxes_reset[0]["synchronisee"] is True
    assert taxes_reset[0]["prix_unitaire_centimes"] == 350
    assert fiche_sejour(res_id)["totaux"].taxe_sejour == 3 * 2 * 350

    supprimer_sejour(sejour_id)
    with Session(base) as session:
        assert session.exec(select(SejourTaxeSejour)).all() == []


def test_ota_exoneration_facture_odt_et_pdf(base, tmp_path) -> None:
    with Session(base) as session:
        user = register_user(session, "facture-taxe@hotel.fr", "Réception", "panorama-1234")
        user_id = user.id

    _identite_test()
    sup_id = creer_taxe_sejour("Taxe additionnelle", 150, mode_calcul=ModeCalculTaxeSejour.forfait_sejour)
    t_id = creer_type_chambre("Double")
    ch1 = creer_chambre("101", 1, type_chambre_id=t_id)
    ch2 = creer_chambre("102", 2, type_chambre_id=t_id)
    res_id = creer_reservation(creer_client("Durand", adresse="1 rue du Port"))
    s1 = ajouter_sejour(
        res_id, ch1, date(2026, 9, 10), date(2026, 9, 12), adultes=2, prix_nuit_centimes=10000, user_id=user_id
    )
    s2 = ajouter_sejour(
        res_id, ch2, date(2026, 9, 10), date(2026, 9, 12), adultes=1, prix_nuit_centimes=8000, user_id=user_id
    )

    # Stay 1 : taxe par défaut (800) + forfait additionnel (150)
    ajouter_taxe_sejour_au_sejour(s1, sup_id, user_id=user_id)
    # Stay 2 : collectée par l'OTA (0 € dû au client)
    tid_s2 = fiche_sejour(res_id)["lignes"][1]["taxes_sejour"][0]["id"]
    modifier_taxe_sejour_du_sejour(tid_s2, statut_collecte=StatutCollecteTaxe.collectee_ota, user_id=user_id)

    # Ajouter puis supprimer une ligne supplémentaire pour vérifier supprimer_taxe_sejour_du_sejour
    tid_temp = ajouter_taxe_sejour_au_sejour(
        s2, sup_id, statut_collecte=StatutCollecteTaxe.exoneree, motif_exoneration="Test"
    )
    supprimer_taxe_sejour_du_sejour(tid_temp)

    fiche = fiche_sejour(res_id)
    assert fiche["totaux"].hebergement == 36000
    assert fiche["totaux"].taxe_sejour == 950
    assert fiche["totaux"].total == 36950

    sept = charger_dashboard_pilotage("mois_en_cours", aujourd_hui=date(2026, 9, 15))
    assert sept["indicateurs"]["ca_taxe_sejour_centimes"] == 950

    apercu = preparer_apercu(res_id, _destinataire_test())
    assert apercu.totaux.total_prestations_ttc_centimes == 36000
    assert apercu.totaux.taxe_sejour_centimes == 950
    assert apercu.totaux.total_a_payer_centimes == 36950
    assert sum(v.base_ht_centimes + v.montant_tva_centimes for v in apercu.totaux.ventilations) == 36000
    lignes_taxe = [ligne for ligne in apercu.lignes if ligne.categorie is CategorieLigne.taxe_sejour]
    assert len(lignes_taxe) == 3
    assert all(ligne.taux_tva_pour_mille == 0 for ligne in lignes_taxe)
    assert any("collectée par l'OTA" in ligne.libelle and ligne.montant_ttc_centimes == 0 for ligne in lignes_taxe)

    texte_apercu = "\n".join(contenu_apercu(apercu))
    assert "adulte" not in texte_apercu.lower()
    assert "3. Taxe de séjour (hors base TVA)" in texte_apercu
    assert "Taxe additionnelle — Chambre 101" in texte_apercu
    assert "collectée par l'OTA" in texte_apercu

    ctx_apercu = contexte_apercu(apercu)
    assert len(ctx_apercu["taxes_sejour"]) == 3
    odt = rendre_odt(ctx_apercu, tmp_path / "apercu.odt")
    with ZipFile(odt) as archive:
        xml = archive.read("content.xml").decode()
        assert "Taxe additionnelle" in xml
        assert "collectée par l'OTA" in xml

    facture = emettre_facture(apercu, uuid4(), user_id=user_id)
    assert len([ligne for ligne in facture.lignes if ligne.categorie is CategorieLigne.taxe_sejour]) == 3
    assert contexte_facture(facture)["taxes_sejour"] == ctx_apercu["taxes_sejour"]
    assert generer_pdf(facture.id).is_file()

    devis = preparer_devis(res_id)
    assert len(contexte_devis(devis)["taxes_sejour"]) == 3
    assert archiver_devis(res_id).total_a_payer_centimes == 36950


def test_migration_taxes_sejour_idempotente(monkeypatch) -> None:
    monkeypatch.setenv("TAXE_SEJOUR_CENTIMES", "250")
    engine = create_engine("sqlite://")

    @event.listens_for(engine, "connect")
    def activer_cles(connexion, _) -> None:
        connexion.execute("PRAGMA foreign_keys=ON")

    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        c = Client(nom="Ancien")
        ch = Chambre(nom="201", position=1)
        session.add_all([c, ch])
        session.flush()
        res = Reservation(client_id=c.id)
        session.add(res)
        session.flush()
        session.add_all(
            [
                Sejour(
                    reservation_id=res.id,
                    chambre_id=ch.id,
                    date_debut=date(2026, 6, 1),
                    date_fin=date(2026, 6, 3),
                    adultes=2,
                    enfants=1,
                ),
                Sejour(
                    reservation_id=res.id,
                    chambre_id=ch.id,
                    date_debut=date(2026, 6, 5),
                    date_fin=date(2026, 6, 6),
                    adultes=1,
                    enfants=0,
                ),
            ]
        )
        session.commit()

    create_db_and_tables(engine)
    create_db_and_tables(engine)

    with Session(engine) as session:
        taxes = session.exec(select(TaxeSejour)).all()
        assert len(taxes) == 1
        assert (taxes[0].nom, taxes[0].prix_unitaire_centimes, taxes[0].par_defaut) == (NOM_TAXE_DEFAUT, 250, True)
        lignes = session.exec(select(SejourTaxeSejour).order_by(SejourTaxeSejour.sejour_id)).all()
        assert [(ligne.prix_unitaire_centimes, ligne.quantite, len(ligne.dates)) for ligne in lignes] == [
            (250, 4, 2),
            (250, 1, 1),
        ]
    engine.dispose()
