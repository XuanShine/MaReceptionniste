"""Package métier des analyses directionnelles (pilotage, prévisions, statistiques, trésorerie, veille)."""

from ma_receptionniste.analyses.communs import PERIODES_ANALYSE
from ma_receptionniste.analyses.pilotage import (
    RapportPilotage,
    charger_pilotage,
    enregistrer_objectif_mensuel,
    lister_objectifs_annee,
    supprimer_objectif_mensuel,
)
from ma_receptionniste.analyses.previsions import (
    RapportPrevisions,
    arreter_snapshots_otb_auto,
    capturer_snapshot_otb,
    capturer_snapshots_tous_hotels,
    charger_previsions,
    demarrer_snapshots_otb_auto,
)
from ma_receptionniste.analyses.statistiques import (
    RapportStatistiques,
    charger_statistiques,
    enregistrer_commission_canal,
    lister_commissions,
    supprimer_commission_canal,
)
from ma_receptionniste.analyses.tresorerie import RapportTresorerie, charger_tresorerie
from ma_receptionniste.analyses.veille import (
    RapportVeille,
    charger_veille_tarifaire,
    creer_concurrent,
    definir_concurrent_actif,
    enregistrer_releve_tarif,
    importer_releves_csv,
    lister_concurrents,
    modele_csv_veille,
    modifier_concurrent,
    supprimer_concurrent,
    supprimer_releve_tarif,
)

__all__ = [
    "PERIODES_ANALYSE",
    "RapportPilotage",
    "RapportPrevisions",
    "RapportStatistiques",
    "RapportTresorerie",
    "RapportVeille",
    "arreter_snapshots_otb_auto",
    "capturer_snapshot_otb",
    "capturer_snapshots_tous_hotels",
    "charger_pilotage",
    "charger_previsions",
    "charger_statistiques",
    "charger_tresorerie",
    "charger_veille_tarifaire",
    "creer_concurrent",
    "definir_concurrent_actif",
    "demarrer_snapshots_otb_auto",
    "enregistrer_commission_canal",
    "enregistrer_objectif_mensuel",
    "enregistrer_releve_tarif",
    "importer_releves_csv",
    "lister_commissions",
    "lister_concurrents",
    "lister_objectifs_annee",
    "modele_csv_veille",
    "modifier_concurrent",
    "supprimer_commission_canal",
    "supprimer_concurrent",
    "supprimer_objectif_mensuel",
    "supprimer_releve_tarif",
]
