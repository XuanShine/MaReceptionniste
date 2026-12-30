"""Photos des types de chambres : validation par signature, stockage S3/local et route protégée."""

import logging
from collections.abc import Iterable, Sequence
from pathlib import Path
from uuid import uuid4

from fastapi.responses import JSONResponse, Response
from nicegui import app
from sqlmodel import Session, func, select
from starlette.concurrency import run_in_threadpool

from ma_receptionniste.auth import lire_session
from ma_receptionniste.db import get_session
from ma_receptionniste.models import Hotel, PhotoTypeChambre, TypeChambre
from ma_receptionniste.stockage import ErreurStockage, obtenir_stockage
from ma_receptionniste.tenant import contexte_hotel, exiger_hotel_id

TAILLE_MAX_PHOTO = 10 * 1024 * 1024
_CHEMIN_PHOTO = "/types-chambre/photos/{photo_uuid}"
_LOGGER = logging.getLogger(__name__)


class PhotoInvalide(ValueError):
    """Une photo ou une opération sur les photos d'un type de chambre est refusée."""


def _detecter_format(contenu: bytes) -> tuple[str, str]:
    if not contenu:
        raise PhotoInvalide("Le fichier est vide")
    if len(contenu) > TAILLE_MAX_PHOTO:
        raise PhotoInvalide("La photo dépasse 10 Mo")
    if contenu.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", "jpg"
    if contenu.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", "png"
    if len(contenu) >= 12 and contenu[:4] == b"RIFF" and contenu[8:12] == b"WEBP":
        return "image/webp", "webp"
    raise PhotoInvalide("Format non pris en charge (JPEG, PNG ou WebP uniquement)")


def _nom_fichier_propre(nom_fichier: str, extension: str) -> str:
    nom = Path((nom_fichier or "").replace("\r", "").replace("\n", "").strip()).name
    return nom or f"photo.{extension}"


def ajouter_photo(type_chambre_id: int, nom_fichier: str, contenu: bytes) -> int:
    type_mime, extension = _detecter_format(contenu)
    nom_propre = _nom_fichier_propre(nom_fichier, extension)
    with get_session() as session:
        if session.get(TypeChambre, type_chambre_id) is None:
            raise PhotoInvalide("Ce type de chambre est introuvable")
        hotel_uuid = session.exec(select(Hotel.uuid).where(Hotel.id == exiger_hotel_id())).one()

    photo_uuid = str(uuid4())
    cle = f"hotels/{hotel_uuid}/types-chambre/{photo_uuid}.{extension}"
    obtenir_stockage().ecrire(cle, contenu, content_type=type_mime)

    try:
        with get_session() as session:
            if session.get(TypeChambre, type_chambre_id) is None:
                raise PhotoInvalide("Ce type de chambre est introuvable")
            derniere = session.exec(
                select(func.max(PhotoTypeChambre.position)).where(PhotoTypeChambre.type_chambre_id == type_chambre_id)
            ).one()
            photo = PhotoTypeChambre(
                uuid=photo_uuid,
                type_chambre_id=type_chambre_id,
                position=0 if derniere is None else derniere + 1,
                cle_stockage=cle,
                nom_fichier=nom_propre,
                type_mime=type_mime,
                taille_octets=len(contenu),
            )
            session.add(photo)
            session.commit()
            assert photo.id is not None
            return photo.id
    except Exception:
        effacer_fichiers([cle])
        raise


def lister_photos(type_chambre_id: int) -> list[dict]:
    with get_session() as session:
        photos = session.exec(
            select(PhotoTypeChambre)
            .where(PhotoTypeChambre.type_chambre_id == type_chambre_id)
            .order_by(PhotoTypeChambre.position, PhotoTypeChambre.id)
        ).all()
        return [
            {
                "id": photo.id,
                "uuid": photo.uuid,
                "nom_fichier": photo.nom_fichier,
                "type_mime": photo.type_mime,
                "taille_octets": photo.taille_octets,
            }
            for photo in photos
        ]


def ordonner_photos(type_chambre_id: int, ids: Sequence[int]) -> None:
    if len(ids) != len(set(ids)):
        raise PhotoInvalide("Les photos ont changé entre-temps")
    with get_session() as session:
        photos = session.exec(
            select(PhotoTypeChambre)
            .where(PhotoTypeChambre.type_chambre_id == type_chambre_id)
            .order_by(PhotoTypeChambre.position, PhotoTypeChambre.id)
        ).all()
        par_id = {photo.id: photo for photo in photos}
        if len(ids) != len(par_id) or set(ids) != set(par_id):
            raise PhotoInvalide("Les photos ont changé entre-temps")
        for position, photo_id in enumerate(ids):
            photo = par_id[photo_id]
            if photo.position != position:
                photo.position = position
                session.add(photo)
        session.commit()


def supprimer_photo(photo_id: int) -> None:
    with get_session() as session:
        photo = session.get(PhotoTypeChambre, photo_id)
        if photo is None:
            raise PhotoInvalide("Cette photo est introuvable")
        cle = photo.cle_stockage
        type_chambre_id = photo.type_chambre_id
        session.delete(photo)
        session.flush()
        restantes = session.exec(
            select(PhotoTypeChambre)
            .where(PhotoTypeChambre.type_chambre_id == type_chambre_id)
            .order_by(PhotoTypeChambre.position, PhotoTypeChambre.id)
        ).all()
        for position, autre in enumerate(restantes):
            if autre.position != position:
                autre.position = position
                session.add(autre)
        session.commit()
    effacer_fichiers([cle])


def lire_photo(photo_uuid: str) -> tuple[bytes, str] | None:
    with get_session() as session:
        photo = session.exec(select(PhotoTypeChambre).where(PhotoTypeChambre.uuid == photo_uuid)).first()
        if photo is None:
            return None
        cle, type_mime = photo.cle_stockage, photo.type_mime
    contenu = obtenir_stockage().lire(cle)
    if contenu is None:
        return None
    return contenu, type_mime


def cles_photos(session: Session, type_chambre_id: int) -> list[str]:
    return list(
        session.exec(
            select(PhotoTypeChambre.cle_stockage).where(PhotoTypeChambre.type_chambre_id == type_chambre_id)
        ).all()
    )


def effacer_fichiers(cles: Iterable[str]) -> None:
    stockage = obtenir_stockage()
    for cle in cles:
        try:
            stockage.supprimer(cle)
        except ErreurStockage:
            _LOGGER.warning("Impossible de supprimer la photo %s du stockage", cle, exc_info=True)


async def servir_photo_type(photo_uuid: str) -> Response:
    session = lire_session()
    if session is None or session.verrouillee or session.hotel_id is None:
        return JSONResponse({"detail": "Authentification requise."}, status_code=401)
    with contexte_hotel(session.hotel_id):
        resultat = await run_in_threadpool(lire_photo, photo_uuid)
    if resultat is None:
        return JSONResponse({"detail": "Photo introuvable."}, status_code=404)
    contenu, type_mime = resultat
    return Response(
        content=contenu,
        media_type=type_mime,
        headers={
            "Cache-Control": "private, max-age=86400",
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": "inline",
        },
    )


def enregistrer_routes_photos() -> None:
    """Enregistre de manière idempotente la route protégée des photos de types de chambres."""
    chemins_methodes = {
        (getattr(route, "path", None), tuple(sorted(getattr(route, "methods", ()) or ()))) for route in app.routes
    }
    if (_CHEMIN_PHOTO, ("GET",)) not in chemins_methodes:
        app.add_api_route(_CHEMIN_PHOTO, servir_photo_type, methods=["GET"])
