"""Tests des photos des types de chambres : formats, ordre, suppression, nettoyage et route HTTP."""

import pytest
from faux_wubook import DOUBLE_CLASSIQUE, SINGLE_CLASSIQUE, FauxWubook
from nicegui.testing import User
from sqlmodel import Session, select

from ma_receptionniste import db, photos_types
from ma_receptionniste.auth import logout_user, register_user
from ma_receptionniste.db import get_session, get_session_globale
from ma_receptionniste.models import Hotel, PhotoTypeChambre, TypeChambre
from ma_receptionniste.photos_types import (
    TAILLE_MAX_PHOTO,
    PhotoInvalide,
    ajouter_photo,
    lire_photo,
    lister_photos,
    ordonner_photos,
    servir_photo_type,
    supprimer_photo,
)
from ma_receptionniste.saisie import creer_type_chambre, supprimer_chambre_virtuelle, supprimer_type_chambre
from ma_receptionniste.stockage import obtenir_stockage
from ma_receptionniste.tenant import contexte_hotel
from ma_receptionniste.types_wubook import comparer_types, envoyer_types, lire_types_wubook, telecharger_types

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 16
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
WEBP = b"RIFF\x18\x00\x00\x00WEBP" + b"\x00" * 12


def _photo_db(photo_id: int) -> PhotoTypeChambre:
    with get_session() as session:
        photo = session.get(PhotoTypeChambre, photo_id)
        assert photo is not None
        return photo


def test_ajout_trois_formats_et_refus(base) -> None:
    type_id = creer_type_chambre("Double")

    id_jpg = ajouter_photo(type_id, "chambre.bin", JPEG)
    id_png = ajouter_photo(type_id, "salle_bain.dat", PNG)
    id_webp = ajouter_photo(type_id, "balcon.tmp", WEBP)

    p_jpg, p_png, p_webp = _photo_db(id_jpg), _photo_db(id_png), _photo_db(id_webp)
    assert (p_jpg.type_mime, p_jpg.position) == ("image/jpeg", 0)
    assert p_jpg.cle_stockage.endswith(".jpg")
    assert (p_png.type_mime, p_png.position) == ("image/png", 1)
    assert p_png.cle_stockage.endswith(".png")
    assert (p_webp.type_mime, p_webp.position) == ("image/webp", 2)
    assert p_webp.cle_stockage.endswith(".webp")

    assert lire_photo(p_jpg.uuid) == (JPEG, "image/jpeg")
    assert lire_photo(p_png.uuid) == (PNG, "image/png")
    assert lire_photo(p_webp.uuid) == (WEBP, "image/webp")

    # Refus : texte renommé en .jpg, vide, trop gros, type introuvable.
    with pytest.raises(PhotoInvalide, match="Format non pris en charge"):
        ajouter_photo(type_id, "fausse.jpg", b"ceci n'est pas une image")
    with pytest.raises(PhotoInvalide, match="vide"):
        ajouter_photo(type_id, "vide.jpg", b"")
    with pytest.raises(PhotoInvalide, match="10 Mo"):
        ajouter_photo(type_id, "grosse.jpg", JPEG + b"\x00" * TAILLE_MAX_PHOTO)
    with pytest.raises(PhotoInvalide, match="introuvable"):
        ajouter_photo(999999, "inconnue.jpg", JPEG)


def test_ordre_et_suppression_photos(base) -> None:
    type_id = creer_type_chambre("Suite")
    p1 = ajouter_photo(type_id, "a.jpg", JPEG)
    p2 = ajouter_photo(type_id, "b.png", PNG)
    p3 = ajouter_photo(type_id, "c.webp", WEBP)

    ordonner_photos(type_id, [p3, p1, p2])
    assert [photo["id"] for photo in lister_photos(type_id)] == [p3, p1, p2]

    with pytest.raises(PhotoInvalide, match="Les photos ont changé entre-temps"):
        ordonner_photos(type_id, [p3, p1])
    with pytest.raises(PhotoInvalide, match="Les photos ont changé entre-temps"):
        ordonner_photos(type_id, [p3, p1, 999999])

    cle_p1 = _photo_db(p1).cle_stockage
    assert obtenir_stockage().existe(cle_p1)
    supprimer_photo(p1)
    assert not obtenir_stockage().existe(cle_p1)

    with get_session() as session:
        restantes = session.exec(
            select(PhotoTypeChambre)
            .where(PhotoTypeChambre.type_chambre_id == type_id)
            .order_by(PhotoTypeChambre.position)
        ).all()
    assert [(photo.id, photo.position) for photo in restantes] == [(p3, 0), (p2, 1)]


def test_suppression_type_efface_les_fichiers_localement_et_via_wubook(
    faux_wubook: FauxWubook, monkeypatch: pytest.MonkeyPatch
) -> None:
    stockage_local = obtenir_stockage()
    monkeypatch.setattr(photos_types, "obtenir_stockage", lambda: stockage_local)
    monkeypatch.setenv("APP_ENV", "prod")

    # 1. Suppression immédiate locale.
    local_id = creer_type_chambre("Locale")
    p_local = ajouter_photo(local_id, "local.jpg", JPEG)
    cle_local = _photo_db(p_local).cle_stockage
    assert stockage_local.existe(cle_local)
    assert supprimer_type_chambre(local_id) is True
    assert not stockage_local.existe(cle_local)

    # 2. Suppression synchronisée sur WuBook (envoi).
    lire_types_wubook()
    telecharger_types(comparer_types())
    with get_session() as session:
        double = session.exec(select(TypeChambre).where(TypeChambre.wubook_id == DOUBLE_CLASSIQUE)).one()
        double_id = double.id
        virtuelle_id = double.chambres_virtuelles[0].id
    p_wb = ajouter_photo(double_id, "wb.png", PNG)
    cle_wb = _photo_db(p_wb).cle_stockage
    assert stockage_local.existe(cle_wb)

    assert supprimer_chambre_virtuelle(virtuelle_id) is False
    assert supprimer_type_chambre(double_id) is False
    # Encore présent tant que non envoyé à WuBook.
    assert stockage_local.existe(cle_wb)

    resultat = envoyer_types(comparer_types())
    assert resultat.nb_supprimes == 2
    assert not stockage_local.existe(cle_wb)
    assert SINGLE_CLASSIQUE not in faux_wubook.chambres
    assert DOUBLE_CLASSIQUE not in faux_wubook.chambres


async def test_route_photo_authentification_cloisonnement_et_entetes(
    user: User, base, monkeypatch: pytest.MonkeyPatch
) -> None:
    type_id = creer_type_chambre("Double")
    photo_id = ajouter_photo(type_id, "facade.webp", WEBP)
    photo_uuid = _photo_db(photo_id).uuid

    # Sans session : 401.
    with monkeypatch.context() as mp:
        mp.setattr(photos_types, "lire_session", lambda: None)
        reponse_401 = await servir_photo_type(photo_uuid)
        assert reponse_401.status_code == 401

    # Connecté sur le bon hôtel : 200, contenu et en-têtes attendus.
    with Session(base) as session:
        register_user(session, "photos@hotel-panorama.fr", "Réception", "panorama-photos")
    await user.open("/login")
    user.find("Email").type("photos@hotel-panorama.fr")
    user.find("Mot de passe").type("panorama-photos")
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)

    resp = await user.http_client.get(f"/types-chambre/photos/{photo_uuid}")
    assert resp.status_code == 200
    assert resp.content == WEBP
    assert resp.headers["content-type"].startswith("image/webp")
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["content-disposition"] == "inline"
    assert resp.headers["cache-control"] == "private, max-age=86400"

    resp_inconnu = await user.http_client.get("/types-chambre/photos/inexistant")
    assert resp_inconnu.status_code == 404

    # Autre hôtel : 404 (cloisonnement multi-tenant).
    with get_session_globale() as session:
        autre_hotel = Hotel(slug="hotel-voisin", nom="Hôtel Voisin", actif=True)
        session.add(autre_hotel)
        session.commit()
        autre_hotel_id = autre_hotel.id
    with contexte_hotel(autre_hotel_id):
        with get_session(autre_hotel_id) as session:
            db.initialiser_donnees_hotel(session, autre_hotel_id)
            register_user(session, "admin@hotel-voisin.fr", "Admin Voisin", "voisin-photos", hotel_id=autre_hotel_id)
            session.commit()

    with user.client:
        logout_user()
    await user.open("/login")
    user.find("Email").type("admin@hotel-voisin.fr")
    user.find("Mot de passe").type("voisin-photos")
    user.find("Se connecter").click()
    await user.should_see("Aujourd'hui", retries=30)

    resp_autre = await user.http_client.get(f"/types-chambre/photos/{photo_uuid}")
    assert resp_autre.status_code == 404
