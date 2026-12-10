"""Modèles d'email et préparation de brouillons avec le PDF archivé."""

import re
from dataclasses import dataclass
from email import policy
from email.errors import HeaderParseError
from email.headerregistry import Address
from email.message import EmailMessage

from sqlalchemy.dialects.postgresql import insert

from ma_receptionniste.db import get_session
from ma_receptionniste.facturation import format_euros, lire_facture, lire_identite
from ma_receptionniste.facturation_pdf import generer_pdf, lire_devis, lire_pdf_devis
from ma_receptionniste.models import ModeleEmailFacturation, TypeDocument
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


def preparer_brouillon(type_document: TypeDocument, document_id: int, email: str) -> tuple[str, bytes]:
    try:
        destinataire = Address(addr_spec=email.strip())
        if not destinataire.username or "." not in destinataire.domain:
            raise ValueError
    except (HeaderParseError, ValueError) as erreur:
        raise BrouillonIndisponible("L’adresse email n’est pas valide.") from erreur

    if type_document in (TypeDocument.facture, TypeDocument.avoir):
        facture = lire_facture(document_id)
        if facture is None:
            raise BrouillonIndisponible("Facture introuvable.")
        archive = generer_pdf(document_id)
        nom_pdf, pdf = archive.nom, archive.contenu
        nom_client = facture.destinataire.nom
        numero = str(facture.numero)
        date_emission = facture.date_emission
        total_centimes = facture.totaux.total_a_payer_centimes
    else:
        devis = lire_devis(document_id)
        if devis is None:
            raise BrouillonIndisponible("Devis introuvable.")
        nom_pdf, pdf = devis.nom_pdf, lire_pdf_devis(devis)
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

    message = EmailMessage(policy=policy.SMTP)
    message["X-Unsent"] = "1"
    message["To"] = destinataire
    message["Subject"] = " ".join(_VARIABLE.sub(remplacer, modele.sujet).splitlines())
    message.set_content(_VARIABLE.sub(remplacer, modele.message))
    message.add_attachment(pdf, maintype="application", subtype="pdf", filename=nom_pdf)
    return f"{type_document.name}-{numero}.eml", message.as_bytes()
