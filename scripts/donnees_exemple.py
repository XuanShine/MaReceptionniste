"""Initialise un environnement de démonstration PostgreSQL avec un modèle et un hôtel cloné.

    uv run python scripts/donnees_exemple.py

Relançable sans effet de bord si les comptes ou hôtels existent déjà.
"""

import os

from sqlmodel import select

from ma_receptionniste.administration import (
    creer_hotel_avec_admin,
    initialiser_hotel_template,
    trouver_hotel_par_slug,
)
from ma_receptionniste.auth import hash_password, normalize_email
from ma_receptionniste.db import get_session_globale
from ma_receptionniste.models import Hotel, User


def _assurer_super_admin() -> User:
    email = normalize_email(os.environ.get("SUPER_ADMIN_EMAIL") or "admin@hotelbonjour.hotelgrasse.fr")
    nom = (os.environ.get("SUPER_ADMIN_NAME") or "Super Admin").strip() or "Super Admin"
    mot_de_passe = os.environ.get("SUPER_ADMIN_PASSWORD") or "admin-demo-1234"

    with get_session_globale() as session:
        existant = session.exec(select(User).where(User.email == email)).first()
        if existant is not None:
            if not existant.est_super_admin:
                existant.est_super_admin = True
                session.add(existant)
                session.commit()
                session.refresh(existant)
            session.expunge(existant)
            return existant

        utilisateur = User(
            email=email,
            nom=nom,
            password_hash=hash_password(mot_de_passe),
            actif=True,
            est_super_admin=True,
        )
        session.add(utilisateur)
        session.commit()
        session.refresh(utilisateur)
        session.expunge(utilisateur)
        print(f"Super-admin créé : {email}")
        return utilisateur


def main() -> None:
    super_admin = _assurer_super_admin()
    template: Hotel = initialiser_hotel_template(super_admin_id=super_admin.id, copier_storage=False)
    print(f"Hôtel template prêt : {template.nom} (slug={template.slug}, uuid={template.uuid})")

    slug_demo = "hotel-panorama"
    if trouver_hotel_par_slug(slug_demo) is None:
        email_admin = normalize_email(os.environ.get("DEMO_HOTEL_ADMIN_EMAIL") or "reception@hotel-panorama.fr")
        with get_session_globale() as session:
            admin_existant = session.exec(select(User).where(User.email == email_admin)).first()
        if admin_existant is None:
            resultat = creer_hotel_avec_admin(
                nom="Hôtel Panorama",
                slug=slug_demo,
                admin_email=email_admin,
                admin_nom="Direction Panorama",
                admin_mot_de_passe=os.environ.get("DEMO_HOTEL_ADMIN_PASSWORD") or "panorama-demo",
                template_hotel_id=template.id,
                copier_catalogue=True,
                copier_reservations=True,
                copier_utilisateurs=True,
                mot_de_passe_employes="panorama-demo",
                verifier_droits=False,
                copier_storage=False,
            )
            print(
                f"Hôtel de démonstration créé : {resultat.hotel.nom} "
                f"(slug={resultat.hotel.slug}, admin={resultat.admin.email})"
            )


if __name__ == "__main__":
    main()
