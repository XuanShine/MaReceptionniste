"""Modèles d'email, préparation de brouillons .eml et envoi direct des documents PDF."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from email import policy
from email.errors import HeaderParseError
from email.headerregistry import Address
from email.message import EmailMessage

from sqlalchemy.dialects.postgresql import insert

from ma_receptionniste.db import get_session
from ma_receptionniste.email_hotel import (
    PieceJointeEmail,
    ResultatEnvoiEmailHotel,
    envoyer_email_hotel,
)
from ma_receptionniste.facturation import format_euros, lire_facture, lire_identite
from ma_receptionniste.facturation_pdf import generer_pdf, lire_devis, lire_pdf_devis
from ma_receptionniste.models import Historique, ModeleEmailFacturation, TypeDocument
from ma_receptionniste.tenant import exiger_hotel_id

VARIABLES_EMAIL = {
    "nom_client": "Nom du destinataire indiqué sur le document",
    "numero_document": "Numéro de la facture ou du devis",
    "date_document": "Date d’émission",
    "total_a_payer": "Montant total à payer",
    "nom_hotel": "Nom de l’hôtel dans les paramètres",
}
_VARIABLE = re.compile(r"\{\{([^{}]*)\}\}")


class ModeleEmailInvalide(ValueError):
    pass


class BrouillonIndisponible(ValueError):
    pass


@dataclass(frozen=True)
class ModeleEmail:
    sujet: str
    message: str


@dataclass(frozen=True)
class ContenuEmailDocument:
    type_document: TypeDocument
    document_id: int
    reservation_id: int
    numero: str
    destinataire: str
    sujet: str
    message: str
    nom_pdf: str
    pdf: bytes


@dataclass(frozen=True)
class ResultatEnvoiDocument:
    resultat_envoi: ResultatEnvoiEmailHotel
    type_document: TypeDocument
    numero: str
    nom_pdf: str
    destinataire: str


_MODELES_PAR_DEFAUT = {
    TypeDocument.facture: ModeleEmail(
        "Votre facture n° {{ numero_document }}",
        "Bonjour {{ nom_client }},\n\n"
        "Veuillez trouver votre facture en pièce jointe.\n\n"
        "Cordialement,\n{{ nom_hotel }}",
    ),
    TypeDocument.avoir: ModeleEmail(
        "Votre facture d’avoir n° {{ numero_document }}",
        "Bonjour {{ nom_client }},\n\n"
        "Veuillez trouver votre facture d’avoir en pièce jointe.\n\n"
        "Cordialement,\n{{ nom_hotel }}",
    ),
    TypeDocument.devis: ModeleEmail(
        "Votre devis n° {{ numero_document }}",
        "Bonjour {{ nom_client }},\n\n"
        "Vous trouverez en pièce jointe le devis pour votre séjour.\n\n"
        "Cordialement,\n{{ nom_hotel }}",
    ),
}

_LIBELLES_HISTORIQUE: dict[TypeDocument, tuple[str, str]] = {
    TypeDocument.facture: ("Facture", "envoyée"),
    TypeDocument.avoir: ("Avoir", "envoyé"),
    TypeDocument.devis: ("Devis", "envoyé"),
}


def lire_modele_email(type_document: TypeDocument) -> ModeleEmail:
    hotel_id = exiger_hotel_id()
    with get_session(hotel_id) as session:
        modele = session.get(ModeleEmailFacturation, (hotel_id, type_document))
        if modele is None:
            return _MODELES_PAR_DEFAUT[type_document]
        return ModeleEmail(modele.sujet, modele.message)


def enregistrer_modele_email(type_document: TypeDocument, sujet: str, message: str) -> None:
    sujet = sujet.strip()
    message = message.strip()
    if not sujet or not message:
        raise ModeleEmailInvalide("Renseignez l’objet et le message.")
    if len(sujet.splitlines()) != 1:
        raise ModeleEmailInvalide("L’objet doit tenir sur une seule ligne.")
    for champ in (sujet, message):
        for variable in _VARIABLE.finditer(champ):
            if variable[1].strip() not in VARIABLES_EMAIL:
                raise ModeleEmailInvalide(f"Variable inconnue dans le modèle : {variable[0]}")
        texte = _VARIABLE.sub("", champ)
        if "{{" in texte or "}}" in texte:
            raise ModeleEmailInvalide("Entourez chaque variable avec {{ et }}.")

    hotel_id = exiger_hotel_id()
    valeurs = {"sujet": sujet, "message": message}
    table = ModeleEmailFacturation.__table__
    with get_session(hotel_id) as session:
        session.execute(
            insert(table)
            .values(hotel_id=hotel_id, type_document=type_document, **valeurs)
            .on_conflict_do_update(index_elements=[table.c.hotel_id, table.c.type_document], set_=valeurs)
        )
        session.commit()


def _valider_destinataire(email: str) -> Address:
    try:
        destinataire = Address(addr_spec=email.strip())
        if not destinataire.username or "." not in destinataire.domain:
            raise ValueError
    except (HeaderParseError, ValueError) as erreur:
        raise BrouillonIndisponible("L’adresse email n’est pas valide.") from erreur
    return destinataire


def preparer_contenu_email_document(
    type_document: TypeDocument,
    document_id: int,
    email: str,
) -> ContenuEmailDocument:
    destinataire = _valider_destinataire(email)

    if type_document in (TypeDocument.facture, TypeDocument.avoir):
        facture = lire_facture(document_id)
        if facture is None:
            raise BrouillonIndisponible("Facture introuvable.")
        archive = generer_pdf(document_id)
        nom_pdf, pdf = archive.nom, archive.contenu
        reservation_id = facture.sejour_id
        nom_client = facture.destinataire.nom
        numero = str(facture.numero)
        date_emission = facture.date_emission
        total_centimes = facture.totaux.total_a_payer_centimes
    else:
        devis = lire_devis(document_id)
        if devis is None:
            raise BrouillonIndisponible("Devis introuvable.")
        nom_pdf, pdf = devis.nom_pdf, lire_pdf_devis(devis)
        reservation_id = devis.reservation_id
        nom_client = devis.destinataire_nom
        numero = devis.numero
        date_emission = devis.date_emission
        total_centimes = devis.total_a_payer_centimes

    modele = lire_modele_email(type_document)
    valeurs = {
        "nom_client": nom_client,
        "numero_document": numero,
        "date_document": date_emission.strftime("%d/%m/%Y"),
        "total_a_payer": format_euros(total_centimes),
        "nom_hotel": lire_identite().nom,
    }

    def remplacer(variable: re.Match[str]) -> str:
        return valeurs[variable[1].strip()]

    sujet = " ".join(_VARIABLE.sub(remplacer, modele.sujet).splitlines())
    message = _VARIABLE.sub(remplacer, modele.message)
    return ContenuEmailDocument(
        type_document=type_document,
        document_id=document_id,
        reservation_id=reservation_id,
        numero=numero,
        destinataire=destinataire.addr_spec,
        sujet=sujet,
        message=message,
        nom_pdf=nom_pdf,
        pdf=pdf,
    )


def preparer_brouillon(type_document: TypeDocument, document_id: int, email: str) -> tuple[str, bytes]:
    contenu = preparer_contenu_email_document(type_document, document_id, email)
    message = EmailMessage(policy=policy.SMTP)
    message["X-Unsent"] = "1"
    message["To"] = Address(addr_spec=contenu.destinataire)
    message["Subject"] = contenu.sujet
    message.set_content(contenu.message)
    message.add_attachment(contenu.pdf, maintype="application", subtype="pdf", filename=contenu.nom_pdf)
    return f"{type_document.name}-{contenu.numero}.eml", message.as_bytes()


def envoyer_document_par_email(
    type_document: TypeDocument,
    document_id: int,
    email: str,
    *,
    sujet: str | None = None,
    message: str | None = None,
    cc: Sequence[str] = (),
    user_id: int | None = None,
) -> ResultatEnvoiDocument:
    """Envoie une facture, un avoir ou un devis par e-mail via le compte connecté et trace l'action."""
    contenu = preparer_contenu_email_document(type_document, document_id, email)

    if sujet is None:
        sujet_final = contenu.sujet
    else:
        sujet_final = " ".join(sujet.splitlines()).strip()
        if not sujet_final:
            raise BrouillonIndisponible("L’objet de l’e-mail est obligatoire.")

    if message is None:
        message_final = contenu.message
    else:
        message_final = message.strip()
        if not message_final:
            raise BrouillonIndisponible("Le message de l’e-mail est obligatoire.")

    hotel_id = exiger_hotel_id()
    resultat = envoyer_email_hotel(
        contenu.destinataire,
        sujet_final,
        message_final,
        cc=cc,
        pieces_jointes=[PieceJointeEmail(nom=contenu.nom_pdf, contenu=contenu.pdf, type_mime="application/pdf")],
        hotel_id=hotel_id,
    )

    libelle, participe = _LIBELLES_HISTORIQUE[type_document]
    description = f"{libelle} n° {contenu.numero} {participe} par e-mail à {contenu.destinataire}"
    if resultat.redirige_staging:
        description += f" (redirigé vers {', '.join(resultat.destinataires_effectifs)} en test)"

    with get_session(hotel_id) as session:
        session.add(
            Historique(
                reservation_id=contenu.reservation_id,
                user_id=user_id,
                description=description,
                date=datetime.now(UTC),
            )
        )
        session.commit()

    return ResultatEnvoiDocument(
        resultat_envoi=resultat,
        type_document=type_document,
        numero=contenu.numero,
        nom_pdf=contenu.nom_pdf,
        destinataire=contenu.destinataire,
    )
