from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from io import BytesIO
from xml.etree import ElementTree
from zipfile import ZipFile

from sqlmodel import Session

from ma_receptionniste.administration import creer_hotel_avec_admin
from ma_receptionniste.analyses.exports import generer_excel_previsions
from ma_receptionniste.analyses.previsions import (
    capturer_snapshot_otb,
    charger_previsions,
)
from ma_receptionniste.models import (
    Chambre,
    Evenement,
    ImportanceEvenement,
    Reservation,
    Sejour,
    StatutReservation,
    TypeChambre,
)
from ma_receptionniste.tenant import contexte_hotel


def test_previsions_otb_stly_snapshot_tension_et_pickup(base) -> None:
    auj = date(2026, 12, 18)
    with Session(base) as session:
        tc = TypeChambre(libelle="Double", prix_defaut=100.0)
        session.add(tc)
        session.flush()
        ch1 = Chambre(nom="201", position=1, type_chambre_id=tc.id)
        ch2 = Chambre(nom="202", position=2, type_chambre_id=tc.id)
        session.add_all([ch1, ch2])
        session.flush()

        session.add(
            Evenement(
                date_debut=auj + timedelta(days=2),
                date_fin=auj + timedelta(days=2),
                importance=ImportanceEvenement.attention,
                note="Salon Pro",
                toutes_chambres=True,
            )
        )

        # Confirmée récente (pick-up)
        r_conf = Reservation(
            nom_occupant="Conf Future",
            partenaire="Direct",
            statut=StatutReservation.confirmee,
            date_creation=datetime(2026, 12, 17, 10, 0, tzinfo=UTC),
        )
        # Option
        r_opt = Reservation(
            nom_occupant="Option Future",
            partenaire="Direct",
            statut=StatutReservation.option_devis,
            date_creation=datetime(2026, 12, 17, 12, 0, tzinfo=UTC),
        )
        # Annulée récemment
        r_ann = Reservation(
            nom_occupant="Annulée Récente",
            partenaire="Booking.com",
            statut=StatutReservation.annulee,
            date_creation=datetime(2026, 12, 1, 10, 0, tzinfo=UTC),
            annulee_le=datetime(2026, 12, 17, 14, 0, tzinfo=UTC),
        )
        # Réservation N-1 créée avant le 18/12/2025 pour STLY reconstruit
        r_n1 = Reservation(
            nom_occupant="Client N-1",
            partenaire="Direct",
            statut=StatutReservation.parti,
            date_creation=datetime(2025, 12, 10, 10, 0, tzinfo=UTC),
        )
        session.add_all([r_conf, r_opt, r_ann, r_n1])
        session.flush()
        session.add_all(
            [
                Sejour(
                    reservation_id=r_conf.id,
                    chambre_id=ch1.id,
                    date_debut=auj + timedelta(days=2),
                    date_fin=auj + timedelta(days=4),
                    prix_nuit_centimes=12000,
                ),
                Sejour(
                    reservation_id=r_opt.id,
                    chambre_id=ch2.id,
                    date_debut=auj + timedelta(days=2),
                    date_fin=auj + timedelta(days=3),
                    prix_nuit_centimes=11000,
                ),
                Sejour(
                    reservation_id=r_ann.id,
                    chambre_id=ch2.id,
                    date_debut=auj + timedelta(days=5),
                    date_fin=auj + timedelta(days=6),
                    prix_nuit_centimes=10000,
                ),
                Sejour(
                    reservation_id=r_n1.id,
                    chambre_id=ch1.id,
                    date_debut=date(2025, 12, 20),
                    date_fin=date(2025, 12, 22),
                    prix_nuit_centimes=9000,
                ),
            ]
        )
        session.commit()

    # 1. Avant snapshot N-1 : STLY reconstruit depuis date_creation
    r_avant = charger_previsions(horizon_jours=30, fenetre_pickup_jours=7, aujourd_hui=auj)
    assert r_avant.synthese.nuits_confirmees == 2
    assert r_avant.synthese.nuits_options == 1
    assert r_avant.synthese.ca_hebergement_centimes == 24000
    assert r_avant.synthese.stly_depuis_snapshot is False
    assert r_avant.synthese.stly_nuits == 2
    assert len(r_avant.forecast_12_mois) == 12
    assert r_avant.pickup.nouvelles_reservations == 1
    assert r_avant.pickup.annulations == 1
    assert r_avant.pickup.nuits_net == 1

    jour_ev = next(j for j in r_avant.tension if j.jour == auj + timedelta(days=2))
    assert any(e.note == "Salon Pro" for e in jour_ev.evenements)
    assert jour_ev.nuits_vendues == 1
    assert jour_ev.nuits_options == 1
    assert jour_ev.ecart_prix_defaut_pct == 20.0

    # 2. Capture snapshot idempotente à auj et à as_of N-1
    nb1 = capturer_snapshot_otb(date_snapshot=auj, horizon_jours=30)
    nb2 = capturer_snapshot_otb(date_snapshot=auj, horizon_jours=30)
    assert nb1 == nb2 == 30
    capturer_snapshot_otb(date_snapshot=date(2025, 12, 18), horizon_jours=30)

    r_apres = charger_previsions(horizon_jours=30, fenetre_pickup_jours=7, aujourd_hui=auj)
    assert r_apres.dernier_snapshot == auj
    assert r_apres.synthese.stly_depuis_snapshot is True

    xlsx = generer_excel_previsions(r_apres)
    with ZipFile(BytesIO(xlsx)) as arch:
        wb = ElementTree.fromstring(arch.read("xl/workbook.xml"))
        ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
        assert [s.attrib["name"] for s in wb.iter(f"{ns}sheet")] == [
            "Forecast 12 mois",
            "Calendrier tension",
            "Pick-up",
        ]

    # Isolation multi-tenant
    autre = creer_hotel_avec_admin(
        nom="Hôtel Prévisions Bis",
        slug="hotel-bis-previsions",
        admin_email="bis-prev@example.com",
        admin_nom="Admin Bis",
        admin_mot_de_passe="SecretPrevisions2026!",
        verifier_droits=False,
    )
    with contexte_hotel(autre.hotel.id):
        r_b = charger_previsions(horizon_jours=30, aujourd_hui=auj)
        assert r_b.nb_jours_snapshots == 0
        assert r_b.synthese.nuits_confirmees == 0
