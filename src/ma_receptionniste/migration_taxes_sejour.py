"""Initialisation du tarif par défaut et reprise unique des séjours existants."""

import os

from sqlalchemy import Engine
from sqlmodel import Session, select

from ma_receptionniste.consommation_recurrente import jours_du_sejour
from ma_receptionniste.models import (
    ModeCalculTaxeSejour,
    Sejour,
    SejourTaxeSejour,
    SejourTaxeSejourDate,
    StatutCollecteTaxe,
    TaxeSejour,
)
from ma_receptionniste.taxes_sejour import NOM_TAXE_DEFAUT, quantite_taxe_pour_sejour


def migrer_taxes_sejour(engine: Engine) -> None:
    with Session(engine) as session:
        connexion = session.connection()
        connexion.exec_driver_sql("BEGIN IMMEDIATE")
        connexion.exec_driver_sql("CREATE TABLE IF NOT EXISTS migration_donnees (nom TEXT PRIMARY KEY)")
        marque = "taxes_sejour_initiales"
        if connexion.exec_driver_sql("SELECT 1 FROM migration_donnees WHERE nom = ?", (marque,)).first():
            return

        tarif_defaut = int(os.environ.get("TAXE_SEJOUR_CENTIMES") or "200")
        taxe = session.exec(select(TaxeSejour).limit(1)).first()
        if taxe is None:
            taxe = TaxeSejour(
                nom=NOM_TAXE_DEFAUT,
                prix_unitaire_centimes=tarif_defaut,
                mode_calcul=ModeCalculTaxeSejour.par_adulte_et_nuit,
                par_defaut=True,
                actif=True,
            )
            session.add(taxe)
            session.flush()
        else:
            taxe_defaut = session.exec(
                select(TaxeSejour).where(TaxeSejour.par_defaut.is_(True), TaxeSejour.actif.is_(True)).limit(1)
            ).first()
            if taxe_defaut is not None:
                taxe = taxe_defaut

        sejours_sans_taxe = session.exec(select(Sejour).where(~Sejour.id.in_(select(SejourTaxeSejour.sejour_id)))).all()
        for sejour in sejours_sans_taxe:
            jours = jours_du_sejour(sejour)
            qte_nuit, qte = quantite_taxe_pour_sejour(
                ModeCalculTaxeSejour.par_adulte_et_nuit, sejour.adultes, sejour.enfants, len(jours)
            )
            ligne = SejourTaxeSejour(
                sejour_id=sejour.id,
                taxe_sejour_id=taxe.id,
                libelle=taxe.nom,
                prix_unitaire_centimes=tarif_defaut,
                mode_calcul=ModeCalculTaxeSejour.par_adulte_et_nuit,
                quantite_par_nuit=qte_nuit,
                quantite=qte,
                statut_collecte=StatutCollecteTaxe.a_collecter,
                synchronisee=True,
            )
            ligne.dates = [SejourTaxeSejourDate(date=jour) for jour in jours]
            session.add(ligne)

        connexion.exec_driver_sql("INSERT INTO migration_donnees VALUES (?)", (marque,))
        session.commit()
