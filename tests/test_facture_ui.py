import asyncio
import socket
import subprocess
from datetime import UTC, date, datetime, timedelta
from email import policy
from email.parser import BytesParser
from io import BytesIO
from uuid import uuid4
from zipfile import ZipFile

from nicegui import ui
from nicegui.testing import User
from sqlmodel import select

from ma_receptionniste import email_hotel, facturation
from ma_receptionniste.auth import EmailDejaUtilise, register_user
from ma_receptionniste.consultations import fiche_sejour
from ma_receptionniste.db import get_session
from ma_receptionniste.facturation import (
    MESSAGE_SOLDE_NEGATIF_REGLEMENT,
    IdentiteFacturation,
    annuler_facture_par_avoir,
    destinataire_de_sejour,
    emettre_facture,
    enregistrer_identite,
    identite_vide,
    lire_identite,
    lister_factures,
    preparer_apercu,
)
from ma_receptionniste.facturation_email import enregistrer_modele_email, envoyer_document_par_email
from ma_receptionniste.facturation_pdf import (
    TYPE_MIME_ODT,
    archiver_devis,
    generer_pdf,
    generer_pdf_apercu,
    lire_pdf_devis,
)
from ma_receptionniste.models import (
    CompteurFacture,
    FormeJuridique,
    Historique,
    ModeReglement,
    RegimeTVA,
    Reservation,
    TypeDocument,
    TypeFacture,
)
from ma_receptionniste.saisie import (
    ajouter_consommation,
    ajouter_reglement,
    ajouter_sejour,
    creer_chambre,
    creer_client,
    creer_reservation,
    creer_type_chambre,
    enregistrer_fiche,
)
from tests.conftest import url_reservation

MOT_DE_PASSE = "panorama-facture"


class _HorlogeDevis(datetime):
    @classmethod
    def now(cls, tz=None):
        return datetime(2026, 6, 30, 22, 7, tzinfo=UTC).astimezone(tz)


def _champ(user: User, marker: str):
    return next(iter(user.find(marker=marker).elements))


def _identite() -> None:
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


def _sejour(nom: str, email: str) -> int:
    with get_session() as session:
        try:
            register_user(session, email, "Réception", MOT_DE_PASSE)
        except EmailDejaUtilise:
            pass
    client_id = creer_client(nom, email="client@hotel.fr", adresse="1 rue du Port, 29200 Brest")
    reservation_id = creer_reservation(client_id)
    hier = date.today() - timedelta(days=1)
    type_id = creer_type_chambre(f"Single {nom}")
    chambre_id = creer_chambre(f"12-{reservation_id}", 1, type_chambre_id=type_id)
    ajouter_sejour(reservation_id, chambre_id, hier, hier + timedelta(days=2), prix_nuit_centimes=6882)
    return reservation_id


async def _attendre_apercu(user: User) -> None:
    for _ in range(120):
        dialogues = user.find(marker="dialogue-apercu").elements
        if dialogues and next(iter(dialogues)).value and user.find(marker="pdf-facture").elements:
            return
        await asyncio.sleep(0.1)
    raise AssertionError("l'aperçu PDF ne s'est pas ouvert")


async def _ouvrir(user: User, email: str, reservation_id: int) -> None:
    await user.open("/login")
    user.find("Email").type(email)
    user.find("Mot de passe").type(MOT_DE_PASSE)
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)
    await user.open(url_reservation(reservation_id))
    await user.should_see("Facturer")


async def test_remplacer_les_modeles_odt_depuis_les_parametres(base, user: User) -> None:
    def modifier_modele(odt: bytes, ancien: bytes, nouveau: bytes) -> bytes:
        sortie = BytesIO()
        with ZipFile(BytesIO(odt)) as source, ZipFile(sortie, "w") as archive:
            for entree in source.infolist():
                donnees = source.read(entree)
                if entree.filename == "content.xml":
                    assert ancien in donnees
                    donnees = donnees.replace(ancien, nouveau)
                archive.writestr(entree, donnees)
        return sortie.getvalue()

    def texte_pdf(pdf: bytes) -> str:
        return subprocess.run(
            ["pdftotext", "-layout", "-", "-"], input=pdf, capture_output=True, check=True, timeout=5
        ).stdout.decode()

    async def uploader(document: TypeDocument, contenu: bytes) -> None:
        depot = _champ(user, f"deposer-modele-odt-{document.name}")
        reponse = await user.http_client.post(
            depot.props["url"], files={"fichier": ("modele.odt", contenu, TYPE_MIME_ODT)}
        )
        assert reponse.status_code == 200

    async def telecharger(document: TypeDocument, *, origine: bool = False) -> bytes:
        bouton = "telecharger-modele-origine" if origine else "telecharger-modele-odt"
        user.find(marker=f"{bouton}-{document.name}").click()
        fichier = await user.download.next(timeout=5)
        assert fichier.headers["content-type"] == TYPE_MIME_ODT
        return fichier.content

    _identite()
    email = "modeles-ui@hotel-panorama.fr"
    reservation_id = _sejour("MODÈLE PERSONNALISÉ", email)
    enregistrer_fiche(reservation_id, None, {"nom_occupant": "MODÈLE PERSONNALISÉ"})
    ancien_devis = archiver_devis(reservation_id)

    await _ouvrir(user, email, reservation_id)
    await user.open("/devis-factures")
    await user.should_see("Modèles de document")
    await user.open("/parametres/facturation")
    facture, devis = TypeDocument.facture, TypeDocument.devis
    origine_facture = await telecharger(facture)
    origine_devis = await telecharger(devis)

    modele_facture = modifier_modele(origine_facture, b"FACTURE", b"F-CLIENT")
    await uploader(facture, modele_facture)
    await user.should_see("Modèle de facture enregistré.", retries=120)
    modele_devis = modifier_modele(origine_devis, b"DEVIS PROFORMA", b"DEVIS CLIENT")
    await uploader(devis, modele_devis)
    await user.should_see("Modèle de devis enregistré.", retries=120)

    await user.open("/parametres/facturation")
    assert await telecharger(facture) == modele_facture
    assert await telecharger(devis) == modele_devis
    assert await telecharger(facture, origine=True) == origine_facture

    invalide = modifier_modele(modele_facture, b"{{ client.nom }}", b"{{ client.champ_inconnu }}")
    await uploader(facture, invalide)
    await user.should_see("Des champs automatiques ont été modifiés.", retries=120)
    assert await telecharger(facture) == modele_facture

    apercu = preparer_apercu(reservation_id, destinataire_de_sejour(reservation_id))
    assert "F-CLIENT" in texte_pdf(generer_pdf_apercu(apercu))
    facture_emise = emettre_facture(apercu, uuid4())
    facture_archivage = generer_pdf(facture_emise.id).contenu
    assert "F-CLIENT" in texte_pdf(facture_archivage)
    assert "DEVIS CLIENT" in texte_pdf(lire_pdf_devis(archiver_devis(reservation_id)))
    archive = await user.http_client.get(f"/devis/{ancien_devis.uuid}.pdf")
    assert archive.content == lire_pdf_devis(ancien_devis)
    assert "DEVIS PROFORMA" in texte_pdf(archive.content)

    await uploader(facture, origine_facture)
    await user.should_not_see(marker="telecharger-modele-origine-facture", retries=120)
    assert await telecharger(facture) == origine_facture
    assert generer_pdf(facture_emise.id).contenu == facture_archivage


async def test_devis_telecharge_un_proforma_sans_emettre_de_facture(base, user: User, monkeypatch) -> None:
    monkeypatch.setattr(facturation, "datetime", _HorlogeDevis)
    _identite()
    email = "devis-ui@hotel-panorama.fr"
    reservation_id = _sejour("MARTIN PROFORMA", email)
    with get_session() as session:
        compteur = session.get(CompteurFacture, 1).dernier_numero

    await _ouvrir(user, email, reservation_id)
    user.find(kind=ui.button, content="Devis").click()
    await user.should_see("Devis n° 0107260007", retries=120)
    assert _champ(user, "email-devis").value == "client@hotel.fr"
    await user.should_see(marker="imprimer-devis")
    user.find(marker="telecharger-devis").click()
    telechargement = await user.download.next(timeout=5)
    pdf = telechargement.content
    nom = "devis-0107260007.pdf"
    assert telechargement.headers["content-type"] == "application/pdf"
    assert telechargement.headers["content-disposition"] == f'inline; filename="{nom}"'
    texte = subprocess.run(
        ["pdftotext", "-layout", "-", "-"], input=pdf, capture_output=True, check=True, timeout=5
    ).stdout.decode()
    assert "DEVIS PROFORMA" in texte
    assert "FACTURE" not in texte
    assert "0107260007" in texte
    assert "MARTIN PROFORMA" in texte
    assert "141,64" in texte

    _champ(user, "email-devis").set_value("devis+test@hotel.fr")
    user.find(marker="envoyer-devis").click()
    brouillon = BytesParser(policy=policy.default).parsebytes((await user.download.next(timeout=5)).content)
    assert brouillon["X-Unsent"] == "1"
    assert brouillon["To"] == "devis+test@hotel.fr"
    assert brouillon["Subject"] == "Votre devis n° 0107260007"
    assert "Bonjour MARTIN PROFORMA" in brouillon.get_body().get_content()
    [piece_jointe] = brouillon.iter_attachments()
    assert piece_jointe.get_filename() == nom
    assert piece_jointe.get_payload(decode=True) == pdf

    reservation = fiche_sejour(reservation_id)["reservation"]
    assert reservation["numero_facture"] is None
    assert reservation["date_facture"] is None
    assert lister_factures(reservation_id) == []
    with get_session() as session:
        assert session.get(CompteurFacture, 1).dernier_numero == compteur
    user.find("Fermer", kind=ui.button).click()
    user.find("Facturer").click()
    await user.should_see("Aperçu", retries=20)


async def test_menu_devis_facture_regroupe_et_rouvre_les_documents(base, user: User, monkeypatch) -> None:
    _identite()
    email = "documents-ui@hotel-panorama.fr"
    alice = _sejour("ALICE DEVIS", email)
    emile = _sejour("ÉMILE DEVIS", email)
    with monkeypatch.context() as horloge:
        horloge.setattr(facturation, "datetime", _HorlogeDevis)
        devis_alice = archiver_devis(alice)
        devis_emile = archiver_devis(emile)
    assert devis_alice.nom_pdf == devis_emile.nom_pdf == "devis-0107260007.pdf"
    enregistrer_modele_email(
        TypeDocument.devis,
        "Proposition pour {{ nom_client }}",
        "{{ nom_hotel }} vous propose un séjour à {{ total_a_payer }}.",
    )
    enregistrer_fiche(alice, None, {"nom_occupant": "NOUVEAU NOM"})
    destinataire = destinataire_de_sejour(alice)
    facture = emettre_facture(preparer_apercu(alice, destinataire), uuid4())
    remplacement = emettre_facture(preparer_apercu(alice, destinataire, remplace_id=facture.id), uuid4())
    ancien = _sejour("ANCIEN CLIENT", email)
    with get_session() as session:
        reservation = session.get(Reservation, ancien)
        reservation.numero_facture = 42
        reservation.date_facture = date(2025, 1, 1)
        session.commit()

    await _ouvrir(user, email, alice)
    await user.should_see("Devis/Facture")
    assert any(lien.props.get("href") == "/devis-factures" for lien in user.find(ui.link).elements)
    await user.open("/devis-factures")
    tableau = _champ(user, "documents-facturation")
    devis = {ligne["destinataire"]: ligne for ligne in tableau.rows if ligne["type"] == "Devis"}
    assert len(tableau.rows) == 5
    assert devis["ALICE DEVIS"]["pdf"] != devis["ÉMILE DEVIS"]["pdf"]
    for client, archive in (("ALICE DEVIS", devis_alice), ("ÉMILE DEVIS", devis_emile)):
        reponse = await user.http_client.get(devis[client]["pdf"])
        assert reponse.status_code == 200
        assert reponse.content == lire_pdf_devis(archive)
        assert reponse.headers["content-disposition"] == f'inline; filename="{archive.nom_pdf}"'

    consulter = next(e for e in tableau._event_listeners.values() if e.type == "consulter")
    tableau._handle_event({"listener_id": consulter.id, "args": devis["ALICE DEVIS"]["id"]})
    await user.should_see(marker="envoyer-devis", retries=20)
    user.find(marker="envoyer-devis").click()
    brouillon = BytesParser(policy=policy.default).parsebytes((await user.download.next(timeout=5)).content)
    assert brouillon["Subject"] == "Proposition pour ALICE DEVIS"
    assert "Panorama SAS vous propose un séjour à 141,64" in brouillon.get_body().get_content()
    assert next(brouillon.iter_attachments()).get_payload(decode=True) == lire_pdf_devis(devis_alice)
    user.find("Fermer", kind=ui.button).click()

    filtre = next(iter(user.find(kind=ui.select, content="Type de document").elements))
    filtre.set_value("Facture")
    assert [ligne["numero"] for ligne in tableau.rows] == [str(remplacement.numero), str(facture.numero), "42"]
    assert [ligne["remplacee"] for ligne in tableau.rows] == [False, True, False]
    assert tableau.rows[-1]["pdf"] is None
    assert tableau.rows[-1]["reservation"] == ancien
    for ligne in tableau.rows[:2]:
        reponse = await user.http_client.get(ligne["pdf"])
        assert reponse.status_code == 200
        assert reponse.content.startswith(b"%PDF")

    user.http_client.cookies.clear()
    assert (await user.http_client.get(devis["ALICE DEVIS"]["pdf"])).is_redirect


async def test_apercu_puis_enregistrement(base, user: User) -> None:
    _identite()
    reservation_id = _sejour("MARTIN FACTURE", "facture-ui@hotel-panorama.fr")
    enregistrer_fiche(reservation_id, None, {"nom_occupant": "MARTIN OCCUPANT"})
    await _ouvrir(user, "facture-ui@hotel-panorama.fr", reservation_id)
    await user.open("/parametres/facturation")
    assert "{{ nom_client }}" in _champ(user, "message-email-facture").value
    assert "{{ nom_client }}" in _champ(user, "message-email-devis").value
    _champ(user, "sujet-email-facture").set_value("Votre facture {{ autre_variable }}")
    user.find(marker="enregistrer-modele-email-facture").click()
    await user.should_see("Variable inconnue dans le modèle")
    _champ(user, "sujet-email-facture").set_value("Facture {{ numero_document }} pour {{ nom_client }}")
    _champ(user, "message-email-facture").set_value("Bonjour {{ nom_client }},\n\nÉmis le {{ date_document }}.")
    user.find(marker="enregistrer-modele-email-facture").click()
    await user.should_see("Modèle d’email enregistré pour la facture")
    _champ(user, "sujet-email-devis").set_value("Votre offre {{ numero_document }}")
    user.find(marker="enregistrer-modele-email-devis").click()
    await user.should_see("Modèle d’email enregistré pour le devis")
    await user.open("/parametres/facturation")
    assert _champ(user, "sujet-email-devis").value == "Votre offre {{ numero_document }}"
    assert _champ(user, "sujet-email-facture").value == "Facture {{ numero_document }} pour {{ nom_client }}"
    await user.open(url_reservation(reservation_id))

    user.find("Facturer").click()
    await user.should_see("Aperçu", retries=20)
    await user.should_not_see("Nom de la facture")
    await user.should_not_see("Aperçu — facture non émise")
    assert _champ(user, "nom-facture").value == "MARTIN FACTURE\n1 rue du Port, 29200 Brest"
    assert _champ(user, "email-facture-saisie").value == "client@hotel.fr"
    _champ(user, "nom-facture").set_value("Facturation Client")
    _champ(user, "email-facture-saisie").set_value("compta@hotel.fr")
    user.find(marker="retour-nom").click()
    assert fiche_sejour(reservation_id)["reservation"]["numero_facture"] is None
    assert lister_factures(reservation_id) == []

    user.find("Facturer").click()
    await user.should_see("Aperçu", retries=20)
    assert _champ(user, "nom-facture").value == "MARTIN FACTURE\n1 rue du Port, 29200 Brest"
    _champ(user, "nom-facture").set_value("Facturation Client")
    _champ(user, "email-facture-saisie").set_value("compta@hotel.fr")
    user.find(marker="apercu-facture").click()
    await _attendre_apercu(user)
    assert fiche_sejour(reservation_id)["reservation"]["numero_facture"] is None
    assert fiche_sejour(reservation_id)["reservation"]["facturation"] in (None, "")

    user.find(marker="retour-apercu").click()
    await user.should_see("Aperçu", retries=10)
    assert _champ(user, "nom-facture").value == "Facturation Client"
    assert _champ(user, "email-facture-saisie").value == "compta@hotel.fr"

    user.find(marker="apercu-facture").click()
    await _attendre_apercu(user)
    user.find(marker="enregistrer-facture").click()
    await user.should_see(marker="envoyer-facture", retries=120)
    await user.should_see("Imprimer")
    await user.should_see("Annuler (avoir)")
    await user.should_not_see("Annule et remplace")
    assert user.find(marker="pdf-facture").elements

    fiche = fiche_sejour(reservation_id)
    numero = fiche["reservation"]["numero_facture"]
    assert numero is not None
    assert fiche["reservation"]["facturation"] is None
    [facture] = lister_factures(reservation_id)
    await user.should_see(f"Facture n° {numero}")
    assert _champ(user, "email-facture").value == "compta@hotel.fr"
    user.find(marker="envoyer-facture").click()
    brouillon = BytesParser(policy=policy.default).parsebytes((await user.download.next(timeout=5)).content)
    assert brouillon["X-Unsent"] == "1"
    assert brouillon["To"] == "compta@hotel.fr"
    assert brouillon["Subject"] == f"Facture {numero} pour Facturation Client"
    assert brouillon.get_body().get_content().strip() == (
        f"Bonjour Facturation Client,\r\n\r\nÉmis le {facture.date_emission:%d/%m/%Y}."
    )
    [piece_jointe] = brouillon.iter_attachments()
    assert piece_jointe.get_filename() == f"facture-{numero}.pdf"
    assert piece_jointe.get_content_type() == "application/pdf"
    reponse = await user.http_client.get(f"/factures/{facture.uuid}.pdf")
    assert reponse.status_code == 200
    assert piece_jointe.get_payload(decode=True) == reponse.content

    user.find("Fermer").click()
    await user.should_see(marker=f"voir-facture-{facture.id}", retries=20)
    await user.should_see(marker=f"annuler-facture-{facture.id}")
    user.find(marker=f"voir-facture-{facture.id}").click()
    await user.should_see(f"Facture n° {numero}", retries=20)
    await user.should_see(marker="annuler-facture-avoir")
    user.find("Fermer").click()


async def test_facturation_selective_multi_factures_et_avoir_ui(user: User) -> None:
    _identite()
    email = "multi-ui@hotel-panorama.fr"
    reservation_id = _sejour("MULTI UI", email)
    ajouter_consommation(reservation_id, "Petit-déjeuner", 2, 1200)
    ajouter_reglement(reservation_id, ModeReglement.carte, 5000)

    initiale = fiche_sejour(reservation_id)
    sejour_id = initiale["lignes"][0]["id"]
    taxe_id = initiale["lignes"][0]["taxes_sejour"][0]["id"]
    conso_id = initiale["consommations"][0]["id"]
    reglement_id = initiale["reglements"][0]["id"]

    await _ouvrir(user, email, reservation_id)

    # 1. Facture partielle : séjour + règlement (en séparant consommation et taxe de séjour)
    user.find("Facturer").click()
    await user.should_see(marker="dialogue-selection-facturation", retries=20)
    assert _champ(user, f"sel-sejour-{sejour_id}").value is True
    assert _champ(user, f"sel-conso-{conso_id}").value is True
    assert _champ(user, f"sel-taxe-{taxe_id}").value is True
    assert _champ(user, f"sel-reglement-{reglement_id}").value is True

    _champ(user, f"sel-conso-{conso_id}").set_value(False)
    _champ(user, f"sel-taxe-{taxe_id}").set_value(False)
    user.find(marker="apercu-facture").click()
    await _attendre_apercu(user)
    user.find(marker="enregistrer-facture").click()
    await user.should_see(marker="envoyer-facture", retries=120)
    user.find("Fermer").click()

    [f1] = lister_factures(reservation_id)
    assert f1.totaux.taxe_sejour_centimes == 0
    assert f1.totaux.total_a_payer_centimes == 13764
    assert f1.totaux.montant_regle_centimes == 5000
    await user.should_see(f"n° {f1.numero}", retries=20)
    assert _champ(user, f"voir-facture-{f1.id}").enabled
    assert _champ(user, f"annuler-facture-{f1.id}").enabled

    # 2. Seconde facture : uniquement la consommation et la taxe de séjour restantes
    user.find("Facturer").click()
    await user.should_see(marker="dialogue-selection-facturation", retries=20)
    await user.should_not_see(marker=f"sel-sejour-{sejour_id}")
    await user.should_not_see(marker=f"sel-reglement-{reglement_id}")
    assert _champ(user, f"sel-conso-{conso_id}").value is True
    assert _champ(user, f"sel-taxe-{taxe_id}").value is True
    user.find(marker="apercu-facture").click()
    await _attendre_apercu(user)
    user.find(marker="enregistrer-facture").click()
    await user.should_see(marker="envoyer-facture", retries=120)
    user.find("Fermer").click()

    [f1, f2] = lister_factures(reservation_id)
    assert f2.totaux.total_a_payer_centimes == 2800

    # 3. Tout est facturé -> message d'information
    user.find("Facturer").click()
    await user.should_see("Tous les éléments de la réservation sont déjà facturés", retries=20)

    # 4. Annulation de la première facture via un avoir depuis la liste de la fiche
    user.find(marker=f"annuler-facture-{f1.id}").click()
    await user.should_see(marker="confirmer-annuler-facture", retries=20)
    user.find(marker="confirmer-annuler-facture").click()
    await user.should_see(marker="envoyer-avoir", retries=120)
    await user.should_see("Avoir n° ")
    user.find("Fermer").click()

    factures = lister_factures(reservation_id)
    assert len(factures) == 3
    avoir = next(item for item in factures if item.type_facture is TypeFacture.avoir)
    await user.should_see(marker=f"ligne-facture-{avoir.id}", retries=20)

    ligne_f1 = _champ(user, f"ligne-facture-{f1.id}")
    ligne_avoir = _champ(user, f"ligne-facture-{avoir.id}")
    ligne_f2 = _champ(user, f"ligne-facture-{f2.id}")
    assert "bg-slate-100" in ligne_f1._classes
    assert "text-slate-400" in ligne_f1._classes
    assert "bg-slate-100" in ligne_avoir._classes
    assert "text-slate-400" in ligne_avoir._classes
    assert "bg-slate-100" not in ligne_f2._classes

    assert not _champ(user, f"annuler-facture-{f1.id}").enabled
    assert not _champ(user, f"annuler-facture-{avoir.id}").enabled
    assert _champ(user, f"voir-facture-{f1.id}").enabled
    assert _champ(user, f"voir-facture-{avoir.id}").enabled
    assert _champ(user, f"annuler-facture-{f2.id}").enabled

    # 5. Liste globale /devis-factures : filtre Avoir et badge Annulée
    await user.open("/devis-factures")
    tableau = _champ(user, "documents-facturation")
    filtre = next(iter(user.find(kind=ui.select, content="Type de document").elements))
    filtre.set_value(TypeDocument.avoir.value)
    assert [ligne["numero"] for ligne in tableau.rows] == [str(avoir.numero)]
    filtre.set_value(TypeDocument.facture.value)
    par_numero = {ligne["numero"]: ligne for ligne in tableau.rows}
    assert par_numero[str(f1.numero)]["annulee"] is True
    assert par_numero[str(f2.numero)]["annulee"] is False


async def test_selection_solde_negatif_avec_reglement_bloque_apercu(user: User) -> None:
    _identite()
    email = "solde-negatif-ui@hotel-panorama.fr"
    reservation_id = _sejour("SOLDE NEGATIF", email)
    ajouter_consommation(reservation_id, "Dîner", 1, 2000)
    ajouter_reglement(reservation_id, ModeReglement.carte, 16164)

    initiale = fiche_sejour(reservation_id)
    conso_id = initiale["consommations"][0]["id"]
    reglement_id = initiale["reglements"][0]["id"]

    await _ouvrir(user, email, reservation_id)
    user.find("Facturer").click()
    await user.should_see(marker="dialogue-selection-facturation", retries=20)

    await user.should_not_see(marker="alerte-solde-negatif-facture")
    assert _champ(user, "apercu-facture").enabled

    _champ(user, f"sel-conso-{conso_id}").set_value(False)
    await user.should_see(marker="alerte-solde-negatif-facture")
    await user.should_see(MESSAGE_SOLDE_NEGATIF_REGLEMENT)
    assert not _champ(user, "apercu-facture").enabled

    _champ(user, f"sel-reglement-{reglement_id}").set_value(False)
    await user.should_not_see(marker="alerte-solde-negatif-facture")
    assert _champ(user, "apercu-facture").enabled

    user.find(marker="apercu-facture").click()
    await _attendre_apercu(user)
    user.find(marker="enregistrer-facture").click()
    await user.should_see(marker="envoyer-facture", retries=120)

    [facture] = lister_factures(reservation_id)
    assert facture.totaux.montant_regle_centimes == 0
    assert facture.totaux.solde_centimes == facture.totaux.total_a_payer_centimes


async def test_apercu_bloque_sans_mentions(user: User) -> None:
    enregistrer_identite(identite_vide())
    reservation_id = _sejour("SANS MENTION", "facture-mentions@hotel-panorama.fr")
    await _ouvrir(user, "facture-mentions@hotel-panorama.fr", reservation_id)
    user.find("Facturer").click()
    await user.should_see("Aperçu", retries=20)
    user.find(marker="apercu-facture").click()
    await user.should_see("nom de l'hôtel", retries=20)
    assert fiche_sejour(reservation_id)["reservation"]["numero_facture"] is None
    assert lister_factures(reservation_id) == []


async def test_parametres_enregistrent_l_identite_incomplete(user: User) -> None:
    _identite()
    email = "identite-ui@hotel-panorama.fr"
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
    await user.open("/parametres/informations-hotel")
    await user.should_see("Informations de facturation de l'hôtel", retries=20)
    await user.should_not_see("Dénomination sociale")
    await user.should_not_see("TVA hébergement")
    assert _champ(user, "nom-hotel").value == "Panorama SAS"
    assert "RCS Brest" in _champ(user, "informations-supplementaires-hotel").value
    _champ(user, "nom-hotel").set_value("Panorama Brest")
    _champ(user, "adresse-hotel").set_value("")
    _champ(user, "siret-hotel").set_value("98765432100012")
    _champ(user, "regime-tva").set_value(RegimeTVA.franchise.value)
    _champ(user, "informations-supplementaires-hotel").set_value("")
    user.find(marker="enregistrer-identite").click()
    await user.should_see("Informations de facturation enregistrées", retries=20)
    for _ in range(40):
        if lire_identite().nom == "Panorama Brest":
            break
        await asyncio.sleep(0.05)
    identite = lire_identite()
    assert identite.nom == "Panorama Brest"
    assert identite.adresse == ""
    assert identite.siret == "98765432100012"
    assert identite.regime_tva is RegimeTVA.franchise
    assert identite.informations_supplementaires == ""
    await user.open("/parametres/informations-hotel")
    await user.should_see("Informations de facturation de l'hôtel", retries=20)
    assert _champ(user, "nom-hotel").value == "Panorama Brest"
    assert _champ(user, "informations-supplementaires-hotel").value == ""


class _FauxSMTPSend:
    def __init__(self, messages: list[object]) -> None:
        self.messages = messages

    def __enter__(self):
        return self

    def __exit__(self, *args) -> None:
        return None

    def ehlo(self) -> None:
        return None

    def starttls(self, *, context=None) -> None:
        return None

    def login(self, user: str, password: str) -> None:
        return None

    def send_message(self, message) -> None:
        self.messages.append(message)


def _brancher_smtp_et_compte(monkeypatch, hotel_defaut_id: int, email_admin: str) -> list[object]:
    messages: list[object] = []
    monkeypatch.setattr(
        email_hotel.socket,
        "getaddrinfo",
        lambda host, port, *args, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))],
    )
    monkeypatch.setattr(email_hotel.smtplib, "SMTP_SSL", lambda *a, **kw: _FauxSMTPSend(messages))
    monkeypatch.setattr(email_hotel.smtplib, "SMTP", lambda *a, **kw: _FauxSMTPSend(messages))
    with get_session() as session:
        admin = register_user(
            session, email_admin, "Admin Email", MOT_DE_PASSE, hotel_id=hotel_defaut_id, est_admin=True
        )
        session.refresh(admin)
        session.expunge(admin)
    with monkeypatch.context() as mp:
        mp.setattr(email_hotel, "current_user", lambda: admin)
        email_hotel.tester_et_enregistrer_compte_smtp(
            adresse_email="facturation@hotel-panorama.fr",
            mot_de_passe="abcd efgh ijkl mnop",
            preset_smtp="gmail",
            nom_expediteur="Hôtel Panorama",
        )
    return messages


def test_envoyer_document_par_email_facture_avoir_devis_et_historique(base, hotel_defaut_id: int, monkeypatch) -> None:
    _identite()
    messages = _brancher_smtp_et_compte(monkeypatch, hotel_defaut_id, "admin-doc@hotel-panorama.fr")
    reservation_id = _sejour("CLIENT ENVOI", "client-envoi@example.com")
    destinataire = destinataire_de_sejour(reservation_id)
    facture = emettre_facture(preparer_apercu(reservation_id, destinataire), uuid4())
    generer_pdf(facture.id)
    avoir = annuler_facture_par_avoir(facture.id, uuid4())
    generer_pdf(avoir.id)
    devis = archiver_devis(reservation_id)

    res_fac = envoyer_document_par_email(
        TypeDocument.facture,
        facture.id,
        "client-envoi@example.com",
        sujet="Facture personnalisée",
        message="Merci pour votre séjour.",
    )
    assert res_fac.destinataire == "client-envoi@example.com"
    assert messages[-1]["Subject"] == "Facture personnalisée"
    assert any(p.get_filename() == f"facture-{facture.numero}.pdf" for p in messages[-1].walk())

    envoyer_document_par_email(TypeDocument.avoir, avoir.id, "client-envoi@example.com")
    assert any(p.get_filename() == f"avoir-{avoir.numero}.pdf" for p in messages[-1].walk())

    monkeypatch.setattr(email_hotel, "est_staging", lambda: True)
    res_devis = envoyer_document_par_email(TypeDocument.devis, devis.id, "client-envoi@example.com")
    assert res_devis.resultat_envoi.redirige_staging is True
    assert messages[-1]["To"] == "admin-doc@hotel-panorama.fr"
    assert any(p.get_filename() == devis.nom_pdf for p in messages[-1].walk())

    with get_session() as session:
        descriptions = [
            h.description
            for h in session.exec(select(Historique).where(Historique.reservation_id == reservation_id)).all()
        ]
    assert any(f"Facture n° {facture.numero} envoyée par e-mail à client-envoi@example.com" in d for d in descriptions)
    assert any(f"Avoir n° {avoir.numero} envoyé par e-mail à client-envoi@example.com" in d for d in descriptions)
    assert any(
        f"Devis n° {devis.numero} envoyé par e-mail à client-envoi@example.com" in d and "redirigé" in d
        for d in descriptions
    )


async def test_envoi_direct_ui_facture_et_devis_avec_compte_connecte(
    base,
    hotel_defaut_id: int,
    user: User,
    monkeypatch,
) -> None:
    _identite()
    messages = _brancher_smtp_et_compte(monkeypatch, hotel_defaut_id, "admin-ui-doc@hotel-panorama.fr")
    email = "employe-ui-doc@hotel-panorama.fr"
    reservation_id = _sejour("CLIENT DIRECT UI", email)
    destinataire = destinataire_de_sejour(reservation_id)
    facture = emettre_facture(preparer_apercu(reservation_id, destinataire), uuid4())
    generer_pdf(facture.id)
    devis = archiver_devis(reservation_id)

    await _ouvrir(user, email, reservation_id)

    # 1. Facture : le bouton "Envoyer par email" ouvre le dialogue d'envoi direct (pas de .eml).
    user.find(marker=f"voir-facture-{facture.id}").click()
    await user.should_see(marker="envoyer-facture", retries=30)
    await user.should_see("Envoi direct via facturation@hotel-panorama.fr")
    await user.should_see(marker="brouillon-facture")

    user.find(marker="envoyer-facture").click()
    await user.should_see(marker="dialogue-envoi-email-facture", retries=20)
    assert _champ(user, "envoi-destinataire-facture").value == "client@hotel.fr"
    _champ(user, "envoi-sujet-facture").set_value(f"Envoi direct facture {facture.numero}")
    user.find(marker="confirmer-envoi-facture").click()
    await user.should_see(f"Facture n° {facture.numero} envoyé par e-mail à client@hotel.fr.", retries=20)
    assert len(messages) == 1
    assert messages[0]["Subject"] == f"Envoi direct facture {facture.numero}"
    assert any(p.get_filename() == f"facture-{facture.numero}.pdf" for p in messages[0].walk())

    # Le bouton secondaire "Brouillon .eml" reste fonctionnel.
    user.find(marker="brouillon-facture").click()
    brouillon = BytesParser(policy=policy.default).parsebytes((await user.download.next(timeout=5)).content)
    assert brouillon["X-Unsent"] == "1"
    user.find("Fermer").click()

    # 2. Devis depuis /devis-factures : envoi direct opérationnel aussi.
    await user.open("/devis-factures")
    tableau = _champ(user, "documents-facturation")
    ligne_devis = next(ligne for ligne in tableau.rows if ligne["type"] == "Devis")
    consulter = next(e for e in tableau._event_listeners.values() if e.type == "consulter")
    tableau._handle_event({"listener_id": consulter.id, "args": ligne_devis["id"]})
    await user.should_see(marker="envoyer-devis", retries=20)
    user.find(marker="envoyer-devis").click()
    await user.should_see(marker="dialogue-envoi-email-devis", retries=20)
    user.find(marker="confirmer-envoi-devis").click()
    await user.should_see(f"Devis n° {devis.numero} envoyé par e-mail à client@hotel.fr.", retries=20)
    assert len(messages) == 2
    assert any(p.get_filename() == devis.nom_pdf for p in messages[1].walk())
