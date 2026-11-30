import asyncio
import subprocess
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

from nicegui import ui
from nicegui.testing import User

from ma_receptionniste import facturation
from ma_receptionniste.auth import EmailDejaUtilise, register_user
from ma_receptionniste.consultations import fiche_sejour
from ma_receptionniste.db import get_session
from ma_receptionniste.facturation import (
    IdentiteFacturation,
    destinataire_de_sejour,
    emettre_facture,
    enregistrer_identite,
    identite_vide,
    lire_identite,
    lister_factures,
    preparer_apercu,
)
from ma_receptionniste.facturation_pdf import generer_pdf_devis
from ma_receptionniste.models import CompteurFacture, FormeJuridique, RegimeTVA, Reservation
from ma_receptionniste.saisie import (
    ajouter_sejour,
    creer_chambre,
    creer_client,
    creer_reservation,
    creer_type_chambre,
    enregistrer_fiche,
)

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
    await user.open(f"/reservations/{reservation_id}")
    await user.should_see("Facturer")


async def test_devis_telecharge_un_proforma_sans_emettre_de_facture(user: User, monkeypatch) -> None:
    telechargement = asyncio.get_running_loop().create_future()

    def capter_telechargement(src, filename, media_type):
        telechargement.set_result((src, filename, media_type))

    monkeypatch.setattr(facturation, "datetime", _HorlogeDevis)
    monkeypatch.setattr(user.download, "content", capter_telechargement)
    _identite()
    email = "devis-ui@hotel-panorama.fr"
    reservation_id = _sejour("MARTIN PROFORMA", email)
    with get_session() as session:
        compteur = session.get(CompteurFacture, 1).dernier_numero

    await _ouvrir(user, email, reservation_id)
    user.find(kind=ui.button, content="Devis").click()
    pdf, nom, mime = await asyncio.wait_for(telechargement, timeout=20)
    assert nom == "devis-0107260007.pdf"
    assert mime == "application/pdf"
    texte = subprocess.run(
        ["pdftotext", "-layout", "-", "-"], input=pdf, capture_output=True, check=True, timeout=5
    ).stdout.decode()
    assert "DEVIS PROFORMA" in texte
    assert "FACTURE" not in texte
    assert "0107260007" in texte
    assert "MARTIN PROFORMA" in texte
    assert "141,64" in texte

    reservation = fiche_sejour(reservation_id)["reservation"]
    assert reservation["numero_facture"] is None
    assert reservation["date_facture"] is None
    assert lister_factures(reservation_id) == []
    with get_session() as session:
        assert session.get(CompteurFacture, 1).dernier_numero == compteur
    user.find("Facturer").click()
    await user.should_see("Aperçu", retries=20)


async def test_menu_devis_facture_regroupe_et_rouvre_les_documents(base, user: User, monkeypatch) -> None:
    _identite()
    email = "documents-ui@hotel-panorama.fr"
    alice = _sejour("ALICE DEVIS", email)
    emile = _sejour("ÉMILE DEVIS", email)
    with monkeypatch.context() as horloge:
        horloge.setattr(facturation, "datetime", _HorlogeDevis)
        nom_alice, pdf_alice = generer_pdf_devis(alice)
        nom_emile, pdf_emile = generer_pdf_devis(emile)
    assert nom_alice == nom_emile == "devis-0107260007.pdf"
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
    for client, pdf in (("ALICE DEVIS", pdf_alice), ("ÉMILE DEVIS", pdf_emile)):
        reponse = await user.http_client.get(devis[client]["pdf"])
        assert reponse.status_code == 200
        assert reponse.content == pdf
        assert reponse.headers["content-disposition"] == f'inline; filename="{nom_alice}"'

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


async def test_apercu_puis_enregistrement(user: User) -> None:
    _identite()
    reservation_id = _sejour("MARTIN FACTURE", "facture-ui@hotel-panorama.fr")
    enregistrer_fiche(reservation_id, None, {"nom_occupant": "MARTIN OCCUPANT"})
    await _ouvrir(user, "facture-ui@hotel-panorama.fr", reservation_id)

    user.find("Facturer").click()
    await user.should_see("Aperçu", retries=20)
    await user.should_not_see("Nom de la facture")
    await user.should_not_see("Aperçu — facture non émise")
    assert _champ(user, "nom-facture").value == "MARTIN OCCUPANT"
    _champ(user, "nom-facture").set_value("Facturation Client")
    user.find(marker="retour-nom").click()
    assert fiche_sejour(reservation_id)["reservation"]["numero_facture"] is None
    assert lister_factures(reservation_id) == []

    user.find("Facturer").click()
    await user.should_see("Aperçu", retries=20)
    assert _champ(user, "nom-facture").value == "MARTIN OCCUPANT"
    _champ(user, "nom-facture").set_value("Facturation Client")
    user.find(marker="apercu-facture").click()
    await _attendre_apercu(user)
    assert fiche_sejour(reservation_id)["reservation"]["numero_facture"] is None
    assert fiche_sejour(reservation_id)["reservation"]["facturation"] in (None, "")

    user.find(marker="retour-apercu").click()
    await user.should_see("Aperçu", retries=10)
    assert _champ(user, "nom-facture").value == "Facturation Client"

    user.find(marker="apercu-facture").click()
    await _attendre_apercu(user)
    user.find(marker="enregistrer-facture").click()
    await user.should_see("L'envoi par email n'est pas configuré", retries=120)
    await user.should_see("Imprimer")
    await user.should_see("Annule et remplace")
    assert user.find(marker="pdf-facture").elements

    fiche = fiche_sejour(reservation_id)
    numero = fiche["reservation"]["numero_facture"]
    assert numero is not None
    assert fiche["reservation"]["facturation"] == "Facturation Client"
    assert len(lister_factures(reservation_id)) == 1
    await user.should_see(f"Facture n° {numero}")

    user.find("Fermer").click()
    user.find(marker="numero-facture").click()
    await user.should_see(f"Facture n° {numero}", retries=20)
    await user.should_see("Annule et remplace")
    user.find(marker="annule-remplace").click()
    await user.should_see("Aperçu", retries=20)
    assert _champ(user, "nom-facture").value == "Facturation Client"
    user.find(marker="retour-nom").click()
    assert len(lister_factures(reservation_id)) == 1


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
