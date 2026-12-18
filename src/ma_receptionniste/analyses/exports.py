"""Exports Excel (.xlsx) pour les 5 pages d'analyse, réutilisant la brique OOXML de recettes_exports."""

from __future__ import annotations

from ma_receptionniste.analyses.pilotage import RapportPilotage
from ma_receptionniste.analyses.previsions import RapportPrevisions
from ma_receptionniste.analyses.statistiques import RapportStatistiques
from ma_receptionniste.analyses.tresorerie import RapportTresorerie
from ma_receptionniste.analyses.veille import RapportVeille
from ma_receptionniste.recettes_exports import (
    _STYLE_BOLD,
    _STYLE_CELL_DATE,
    _STYLE_CELL_EUR,
    _STYLE_CELL_INT,
    _STYLE_CELL_RIGHT,
    _STYLE_CELL_TEXT,
    _STYLE_HEADER_L,
    _STYLE_HEADER_R,
    _STYLE_SECTION,
    _STYLE_TITLE,
    _STYLE_TOTAL_EUR,
    _STYLE_TOTAL_INT,
    _STYLE_TOTAL_TEXT,
    _FeuilleExcel,
    construire_classeur_xlsx,
)

__all__ = [
    "generer_excel_balance_agee",
    "generer_excel_pilotage",
    "generer_excel_previsions",
    "generer_excel_statistiques",
    "generer_excel_taxe_sejour",
    "generer_excel_veille",
]


def _pct(valeur: float) -> str:
    return f"{valeur:.1f} %".replace(".", ",")


def _entete(f: _FeuilleExcel, titre: str, sous_titre: str) -> None:
    f.ajouter_ligne([(titre, _STYLE_TITLE, "str")])
    f.ajouter_ligne([(sous_titre, _STYLE_BOLD, "str")])
    f.ajouter_vide()


def generer_excel_pilotage(rapport: RapportPilotage) -> bytes:
    ind = rapport.indicateurs
    f_syn = _FeuilleExcel("Synthèse")
    _entete(f_syn, "Pilotage", f"{rapport.libelle_periode} (comparé à : {rapport.libelle_comp})")
    f_syn.ajouter_ligne([("Indicateur", _STYLE_HEADER_L, "str"), ("Valeur", _STYLE_HEADER_R, "str")])
    for lib, val, style, kind in (
        ("Taux d'occupation", _pct(ind.taux_occupation), _STYLE_CELL_RIGHT, "str"),
        ("Nuits occupées", ind.nuits_occupees, _STYLE_CELL_INT, "int"),
        ("Nuits vendables", ind.nuits_vendables, _STYLE_CELL_INT, "int"),
        ("Nuits bloquées", ind.nuits_bloquees, _STYLE_CELL_INT, "int"),
        ("ADR", ind.adr_centimes, _STYLE_CELL_EUR, "eur"),
        ("RevPAR", ind.revpar_centimes, _STYLE_CELL_EUR, "eur"),
        ("TRevPAR", ind.trevpar_centimes, _STYLE_CELL_EUR, "eur"),
        ("Net RevPAR", ind.net_revpar_centimes, _STYLE_CELL_EUR, "eur"),
        ("CA Hébergement TTC", ind.ca_hebergement_centimes, _STYLE_CELL_EUR, "eur"),
        ("CA Consommations TTC", ind.ca_consommations_centimes, _STYLE_CELL_EUR, "eur"),
        ("Taxe de séjour", ind.ca_taxe_sejour_centimes, _STYLE_CELL_EUR, "eur"),
        ("CA Total TTC", ind.ca_total_centimes, _STYLE_TOTAL_EUR, "eur"),
        ("Commissions estimées", ind.commissions_centimes, _STYLE_CELL_EUR, "eur"),
        ("CA Net hébergement", ind.ca_net_centimes, _STYLE_CELL_EUR, "eur"),
        ("ALOS (nuits)", str(ind.alos).replace(".", ","), _STYLE_CELL_RIGHT, "str"),
        ("Indice d'occupation (pers./ch.)", str(ind.indice_occupation).replace(".", ","), _STYLE_CELL_RIGHT, "str"),
        ("Manque à gagner blocages", ind.manque_a_gagner_blocage_centimes, _STYLE_CELL_EUR, "eur"),
    ):
        f_syn.ajouter_ligne([(lib, _STYLE_CELL_TEXT, "str"), (val, style, kind)])

    f_j = _FeuilleExcel("Jours de semaine")
    _entete(f_j, "Performance par jour de la semaine", rapport.libelle_periode)
    f_j.ajouter_ligne(
        [
            ("Jour", _STYLE_HEADER_L, "str"),
            ("Vendables", _STYLE_HEADER_R, "str"),
            ("Occupées", _STYLE_HEADER_R, "str"),
            ("TO", _STYLE_HEADER_R, "str"),
            ("ADR", _STYLE_HEADER_R, "str"),
            ("RevPAR", _STYLE_HEADER_R, "str"),
            ("CA Hébergement", _STYLE_HEADER_R, "str"),
        ]
    )
    for ligne in (*rapport.par_jour_semaine, *rapport.semaine_vs_weekend):
        f_j.ajouter_ligne(
            [
                (ligne.libelle, _STYLE_CELL_TEXT, "str"),
                (ligne.nuits_vendables, _STYLE_CELL_INT, "int"),
                (ligne.nuits_occupees, _STYLE_CELL_INT, "int"),
                (_pct(ligne.taux_occupation), _STYLE_CELL_RIGHT, "str"),
                (ligne.adr_centimes, _STYLE_CELL_EUR, "eur"),
                (ligne.revpar_centimes, _STYLE_CELL_EUR, "eur"),
                (ligne.ca_hebergement_centimes, _STYLE_CELL_EUR, "eur"),
            ]
        )

    f_sais = _FeuilleExcel("Saisonnalité")
    _entete(f_sais, f"Saisonnalité {rapport.annee_saisonnalite} vs {rapport.annee_saisonnalite - 1}", "12 mois")
    f_sais.ajouter_ligne(
        [
            ("Mois", _STYLE_HEADER_L, "str"),
            ("TO N", _STYLE_HEADER_R, "str"),
            ("TO N-1", _STYLE_HEADER_R, "str"),
            ("ADR N", _STYLE_HEADER_R, "str"),
            ("RevPAR N", _STYLE_HEADER_R, "str"),
            ("CA N", _STYLE_HEADER_R, "str"),
            ("CA N-1", _STYLE_HEADER_R, "str"),
            ("Budget", _STYLE_HEADER_R, "str"),
        ]
    )
    for ligne in rapport.saisonnalite_annuelle:
        f_sais.ajouter_ligne(
            [
                (ligne.libelle, _STYLE_CELL_TEXT, "str"),
                (_pct(ligne.taux_occupation), _STYLE_CELL_RIGHT, "str"),
                (_pct(ligne.taux_occupation_n1), _STYLE_CELL_RIGHT, "str"),
                (ligne.adr_centimes, _STYLE_CELL_EUR, "eur"),
                (ligne.revpar_centimes, _STYLE_CELL_EUR, "eur"),
                (ligne.ca_hebergement_centimes, _STYLE_CELL_EUR, "eur"),
                (ligne.ca_hebergement_n1_centimes, _STYLE_CELL_EUR, "eur"),
                (ligne.objectif_ca_heb_centimes, _STYLE_CELL_EUR, "eur"),
            ]
        )
    return construire_classeur_xlsx([f_syn, f_j, f_sais])


def generer_excel_previsions(rapport: RapportPrevisions) -> bytes:
    f_fc = _FeuilleExcel("Forecast 12 mois")
    _entete(
        f_fc,
        "Prévisions & Forecast 12 mois",
        f"Au {rapport.aujourd_hui:%d/%m/%Y} · Horizon {rapport.horizon_jours} jours",
    )
    f_fc.ajouter_ligne(
        [
            ("Mois", _STYLE_HEADER_L, "str"),
            ("Vendables", _STYLE_HEADER_R, "str"),
            ("OTB Nuits", _STYLE_HEADER_R, "str"),
            ("OTB TO", _STYLE_HEADER_R, "str"),
            ("OTB ADR", _STYLE_HEADER_R, "str"),
            ("OTB CA", _STYLE_HEADER_R, "str"),
            ("Options Nuits", _STYLE_HEADER_R, "str"),
            ("STLY TO", _STYLE_HEADER_R, "str"),
            ("Final N-1 CA", _STYLE_HEADER_R, "str"),
            ("Projection CA", _STYLE_HEADER_R, "str"),
            ("Budget CA", _STYLE_HEADER_R, "str"),
        ]
    )
    for ligne in rapport.forecast_12_mois:
        f_fc.ajouter_ligne(
            [
                (ligne.libelle, _STYLE_CELL_TEXT, "str"),
                (ligne.nuits_vendables, _STYLE_CELL_INT, "int"),
                (ligne.nuits_confirmees, _STYLE_CELL_INT, "int"),
                (_pct(ligne.taux_occupation_otb), _STYLE_CELL_RIGHT, "str"),
                (ligne.adr_otb_centimes, _STYLE_CELL_EUR, "eur"),
                (ligne.ca_otb_centimes, _STYLE_CELL_EUR, "eur"),
                (ligne.nuits_options, _STYLE_CELL_INT, "int"),
                (_pct(ligne.stly_taux_occupation), _STYLE_CELL_RIGHT, "str"),
                (ligne.final_n1_ca_centimes, _STYLE_CELL_EUR, "eur"),
                (ligne.projection_ca_centimes, _STYLE_CELL_EUR, "eur"),
                (ligne.budget_ca_centimes, _STYLE_CELL_EUR, "eur"),
            ]
        )

    f_t = _FeuilleExcel("Calendrier tension")
    _entete(f_t, "Calendrier de tension", f"Horizon {rapport.horizon_jours} jours")
    f_t.ajouter_ligne(
        [
            ("Date", _STYLE_HEADER_L, "str"),
            ("Vendues", _STYLE_HEADER_R, "str"),
            ("Vendables", _STYLE_HEADER_R, "str"),
            ("Reste", _STYLE_HEADER_R, "str"),
            ("TO", _STYLE_HEADER_R, "str"),
            ("ADR OTB", _STYLE_HEADER_R, "str"),
            ("Options", _STYLE_HEADER_R, "str"),
            ("Pick-up 7j", _STYLE_HEADER_R, "str"),
            ("Événements", _STYLE_HEADER_L, "str"),
        ]
    )
    for j in rapport.tension:
        f_t.ajouter_ligne(
            [
                (f"{j.jour:%d/%m/%Y}", _STYLE_CELL_DATE, "str"),
                (j.nuits_vendues, _STYLE_CELL_INT, "int"),
                (j.nuits_vendables, _STYLE_CELL_INT, "int"),
                (j.reste_a_vendre, _STYLE_CELL_INT, "int"),
                (_pct(j.taux_occupation), _STYLE_CELL_RIGHT, "str"),
                (j.adr_otb_centimes, _STYLE_CELL_EUR, "eur"),
                (j.nuits_options, _STYLE_CELL_INT, "int"),
                (j.pickup_7j_nuits, _STYLE_CELL_INT, "int"),
                (" · ".join(e.note for e in j.evenements if e.note), _STYLE_CELL_TEXT, "str"),
            ]
        )

    f_p = _FeuilleExcel("Pick-up")
    _entete(f_p, f"Pick-up ({rapport.pickup.fenetre_jours} jours)", f"Au {rapport.aujourd_hui:%d/%m/%Y}")
    f_p.ajouter_ligne(
        [
            ("Canal", _STYLE_HEADER_L, "str"),
            ("Nouvelles", _STYLE_HEADER_R, "str"),
            ("Nuits +", _STYLE_HEADER_R, "str"),
            ("CA +", _STYLE_HEADER_R, "str"),
            ("Annulations", _STYLE_HEADER_R, "str"),
            ("Nuits net", _STYLE_HEADER_R, "str"),
            ("CA net", _STYLE_HEADER_R, "str"),
        ]
    )
    for c in rapport.pickup.par_canal:
        f_p.ajouter_ligne(
            [
                (c.canal, _STYLE_CELL_TEXT, "str"),
                (c.reservations_nouvelles, _STYLE_CELL_INT, "int"),
                (c.nuits_gagnees, _STYLE_CELL_INT, "int"),
                (c.ca_gagne_centimes, _STYLE_CELL_EUR, "eur"),
                (c.annulations, _STYLE_CELL_INT, "int"),
                (c.nuits_net, _STYLE_CELL_INT, "int"),
                (c.ca_net_centimes, _STYLE_CELL_EUR, "eur"),
            ]
        )
    return construire_classeur_xlsx([f_fc, f_t, f_p])


def generer_excel_statistiques(rapport: RapportStatistiques) -> bytes:
    f_c = _FeuilleExcel("Canaux")
    _entete(f_c, "Statistiques par canal", rapport.libelle_periode)
    f_c.ajouter_ligne(
        [
            ("Canal", _STYLE_HEADER_L, "str"),
            ("Résas", _STYLE_HEADER_R, "str"),
            ("Nuits", _STYLE_HEADER_R, "str"),
            ("CA Brut", _STYLE_HEADER_R, "str"),
            ("Comm. %", _STYLE_HEADER_R, "str"),
            ("Commission", _STYLE_HEADER_R, "str"),
            ("CA Net", _STYLE_HEADER_R, "str"),
            ("ADR Brut", _STYLE_HEADER_R, "str"),
            ("ADR Net", _STYLE_HEADER_R, "str"),
            ("Lead time (j)", _STYLE_HEADER_R, "str"),
            ("Annul. %", _STYLE_HEADER_R, "str"),
        ]
    )
    for item in rapport.par_canal:
        f_c.ajouter_ligne(
            [
                (item.canal, _STYLE_CELL_TEXT, "str"),
                (item.reservations, _STYLE_CELL_INT, "int"),
                (item.nuits, _STYLE_CELL_INT, "int"),
                (item.ca_brut_centimes, _STYLE_CELL_EUR, "eur"),
                (_pct(item.taux_commission_pour_mille / 10), _STYLE_CELL_RIGHT, "str"),
                (item.commission_centimes, _STYLE_CELL_EUR, "eur"),
                (item.ca_net_centimes, _STYLE_CELL_EUR, "eur"),
                (item.adr_brut_centimes, _STYLE_CELL_EUR, "eur"),
                (item.adr_net_centimes, _STYLE_CELL_EUR, "eur"),
                (str(item.lead_time_moyen_jours).replace(".", ","), _STYLE_CELL_RIGHT, "str"),
                (_pct(item.taux_annulation_pct), _STYLE_CELL_RIGHT, "str"),
            ]
        )

    f_t = _FeuilleExcel("Types de chambres")
    _entete(f_t, "Performance par type de chambre", rapport.libelle_periode)
    f_t.ajouter_ligne(
        [
            ("Type", _STYLE_HEADER_L, "str"),
            ("Chambres", _STYLE_HEADER_R, "str"),
            ("Vendues", _STYLE_HEADER_R, "str"),
            ("Vendables", _STYLE_HEADER_R, "str"),
            ("TO", _STYLE_HEADER_R, "str"),
            ("CA", _STYLE_HEADER_R, "str"),
            ("ADR", _STYLE_HEADER_R, "str"),
            ("RevPAR", _STYLE_HEADER_R, "str"),
            ("Écarts type", _STYLE_HEADER_R, "str"),
        ]
    )
    for item in rapport.par_type_chambre:
        f_t.ajouter_ligne(
            [
                (item.type_chambre, _STYLE_CELL_TEXT, "str"),
                (item.nb_chambres, _STYLE_CELL_INT, "int"),
                (item.nuits_vendues, _STYLE_CELL_INT, "int"),
                (item.nuits_vendables, _STYLE_CELL_INT, "int"),
                (_pct(item.taux_occupation), _STYLE_CELL_RIGHT, "str"),
                (item.ca_centimes, _STYLE_CELL_EUR, "eur"),
                (item.adr_centimes, _STYLE_CELL_EUR, "eur"),
                (item.revpar_centimes, _STYLE_CELL_EUR, "eur"),
                (item.ecarts_type, _STYLE_CELL_INT, "int"),
            ]
        )

    f_p = _FeuilleExcel("Produits")
    _entete(f_p, "Produits & Extras", rapport.libelle_periode)
    f_p.ajouter_ligne(
        [
            ("Produit", _STYLE_HEADER_L, "str"),
            ("Catégorie", _STYLE_HEADER_L, "str"),
            ("Quantité", _STYLE_HEADER_R, "str"),
            ("Résas", _STYLE_HEADER_R, "str"),
            ("CA TTC", _STYLE_HEADER_R, "str"),
            ("Part %", _STYLE_HEADER_R, "str"),
        ]
    )
    for item in rapport.par_produit:
        f_p.ajouter_ligne(
            [
                (item.libelle, _STYLE_CELL_TEXT, "str"),
                (item.categorie_libelle, _STYLE_CELL_TEXT, "str"),
                (item.quantite, _STYLE_CELL_INT, "int"),
                (item.nb_reservations, _STYLE_CELL_INT, "int"),
                (item.ca_ttc_centimes, _STYLE_CELL_EUR, "eur"),
                (_pct(item.part_extras_pct), _STYLE_CELL_RIGHT, "str"),
            ]
        )

    f_cl = _FeuilleExcel("Clientèle & Timing")
    _entete(f_cl, "Clientèle & Anticipation", rapport.libelle_periode)
    f_cl.ajouter_ligne([("Distribution Lead Time", _STYLE_SECTION, "str")])
    f_cl.ajouter_ligne(
        [
            ("Tranche", _STYLE_HEADER_L, "str"),
            ("Résas", _STYLE_HEADER_R, "str"),
            ("Part %", _STYLE_HEADER_R, "str"),
            ("CA", _STYLE_HEADER_R, "str"),
        ]
    )
    for item in rapport.distribution_lead_time:
        f_cl.ajouter_ligne(
            [
                (item.libelle, _STYLE_CELL_TEXT, "str"),
                (item.reservations, _STYLE_CELL_INT, "int"),
                (_pct(item.part_pct), _STYLE_CELL_RIGHT, "str"),
                (item.ca_centimes, _STYLE_CELL_EUR, "eur"),
            ]
        )
    f_cl.ajouter_vide()
    f_cl.ajouter_ligne([("Top clients", _STYLE_SECTION, "str")])
    f_cl.ajouter_ligne(
        [
            ("Client", _STYLE_HEADER_L, "str"),
            ("Pays", _STYLE_HEADER_L, "str"),
            ("Séjours", _STYLE_HEADER_R, "str"),
            ("Nuits", _STYLE_HEADER_R, "str"),
            ("CA Total", _STYLE_HEADER_R, "str"),
        ]
    )
    for c in rapport.clientele.top_clients:
        f_cl.ajouter_ligne(
            [
                (c.nom, _STYLE_CELL_TEXT, "str"),
                (c.pays, _STYLE_CELL_TEXT, "str"),
                (c.sejours, _STYLE_CELL_INT, "int"),
                (c.nuits, _STYLE_CELL_INT, "int"),
                (c.ca_total_centimes, _STYLE_CELL_EUR, "eur"),
            ]
        )
    return construire_classeur_xlsx([f_c, f_t, f_p, f_cl])


def generer_excel_balance_agee(rapport: RapportTresorerie) -> bytes:
    f_syn = _FeuilleExcel("Synthèse balance âgée")
    _entete(f_syn, "Balance âgée des créances", f"Au {rapport.aujourd_hui:%d/%m/%Y}")
    f_syn.ajouter_ligne(
        [
            ("Tranche", _STYLE_HEADER_L, "str"),
            ("Dossiers", _STYLE_HEADER_R, "str"),
            ("Montant", _STYLE_HEADER_R, "str"),
        ]
    )
    for tr in rapport.tranches_balance:
        f_syn.ajouter_ligne(
            [
                (tr.libelle, _STYLE_CELL_TEXT, "str"),
                (tr.nb_dossiers, _STYLE_CELL_INT, "int"),
                (tr.montant_centimes, _STYLE_CELL_EUR, "eur"),
            ]
        )
    f_syn.ajouter_ligne(
        [
            ("Total", _STYLE_TOTAL_TEXT, "str"),
            (len(rapport.creances), _STYLE_TOTAL_INT, "int"),
            (rapport.total_balance_agee_centimes, _STYLE_TOTAL_EUR, "eur"),
        ]
    )

    f_det = _FeuilleExcel("Détail créances")
    _entete(f_det, "Détail des créances", f"Au {rapport.aujourd_hui:%d/%m/%Y}")
    f_det.ajouter_ligne(
        [
            ("N° résa", _STYLE_HEADER_R, "str"),
            ("Client", _STYLE_HEADER_L, "str"),
            ("Type", _STYLE_HEADER_L, "str"),
            ("Échéance", _STYLE_HEADER_L, "str"),
            ("Retard (j)", _STYLE_HEADER_R, "str"),
            ("Tranche", _STYLE_HEADER_L, "str"),
            ("Montant dû", _STYLE_HEADER_R, "str"),
            ("Réglé", _STYLE_HEADER_R, "str"),
            ("Solde", _STYLE_HEADER_R, "str"),
        ]
    )
    for c in rapport.creances:
        f_det.ajouter_ligne(
            [
                (c.reservation_id, _STYLE_CELL_INT, "int"),
                (c.client, _STYLE_CELL_TEXT, "str"),
                (c.destinataire_type, _STYLE_CELL_TEXT, "str"),
                (f"{c.date_echeance:%d/%m/%Y}", _STYLE_CELL_DATE, "str"),
                (c.jours_retard, _STYLE_CELL_INT, "int"),
                (c.tranche_libelle, _STYLE_CELL_TEXT, "str"),
                (c.montant_du_centimes, _STYLE_CELL_EUR, "eur"),
                (c.montant_regle_centimes, _STYLE_CELL_EUR, "eur"),
                (c.solde_centimes, _STYLE_CELL_EUR, "eur"),
            ]
        )
    return construire_classeur_xlsx([f_syn, f_det])


def generer_excel_taxe_sejour(rapport: RapportTresorerie) -> bytes:
    f = _FeuilleExcel("Déclaration taxe de séjour")
    _entete(f, "Déclaration taxe de séjour", rapport.libelle_periode)
    f.ajouter_ligne(
        [
            ("Collecteur", _STYLE_HEADER_L, "str"),
            ("Tarif", _STYLE_HEADER_L, "str"),
            ("Tarif unitaire", _STYLE_HEADER_R, "str"),
            ("Séjours", _STYLE_HEADER_R, "str"),
            ("Nuitées taxées", _STYLE_HEADER_R, "str"),
            ("Adultes", _STYLE_HEADER_R, "str"),
            ("Enfants", _STYLE_HEADER_R, "str"),
            ("Montant", _STYLE_HEADER_R, "str"),
        ]
    )
    total = 0
    for ligne in rapport.declaration_taxe_sejour:
        total += ligne.montant_centimes
        f.ajouter_ligne(
            [
                (ligne.collecteur, _STYLE_CELL_TEXT, "str"),
                (ligne.libelle, _STYLE_CELL_TEXT, "str"),
                (ligne.prix_unitaire_centimes, _STYLE_CELL_EUR, "eur"),
                (ligne.nb_sejours, _STYLE_CELL_INT, "int"),
                (ligne.nuitees_taxees, _STYLE_CELL_INT, "int"),
                (ligne.adultes, _STYLE_CELL_INT, "int"),
                (ligne.enfants, _STYLE_CELL_INT, "int"),
                (ligne.montant_centimes, _STYLE_CELL_EUR, "eur"),
            ]
        )
    f.ajouter_ligne(
        [
            ("Total", _STYLE_TOTAL_TEXT, "str"),
            (None, _STYLE_TOTAL_TEXT, "str"),
            (None, _STYLE_TOTAL_TEXT, "str"),
            (None, _STYLE_TOTAL_TEXT, "str"),
            (None, _STYLE_TOTAL_TEXT, "str"),
            (None, _STYLE_TOTAL_TEXT, "str"),
            (None, _STYLE_TOTAL_TEXT, "str"),
            (total, _STYLE_TOTAL_EUR, "eur"),
        ]
    )
    return construire_classeur_xlsx([f])


def generer_excel_veille(rapport: RapportVeille) -> bytes:
    actifs = [c for c in rapport.concurrents if c.actif and c.id is not None]
    f = _FeuilleExcel("Veille tarifaire")
    _entete(f, "Veille tarifaire & Compset", f"Au {rapport.aujourd_hui:%d/%m/%Y} · Horizon {rapport.horizon_jours} j")
    entetes = [
        ("Date", _STYLE_HEADER_L, "str"),
        ("Notre tarif", _STYLE_HEADER_R, "str"),
        ("TO %", _STYLE_HEADER_R, "str"),
        ("Médiane compset", _STYLE_HEADER_R, "str"),
        ("Écart %", _STYLE_HEADER_R, "str"),
        ("Rang", _STYLE_HEADER_R, "str"),
        ("Signal", _STYLE_HEADER_L, "str"),
    ]
    for c in actifs:
        entetes.append((c.nom, _STYLE_HEADER_R, "str"))
    f.ajouter_ligne(entetes)

    for ligne in rapport.lignes:
        row: list[tuple[object, int, str]] = [
            (f"{ligne.jour:%d/%m/%Y}", _STYLE_CELL_DATE, "str"),
            (ligne.notre_tarif_centimes, _STYLE_CELL_EUR, "eur"),
            (_pct(ligne.taux_occupation), _STYLE_CELL_RIGHT, "str"),
            (ligne.mediane_compset_centimes, _STYLE_CELL_EUR, "eur"),
            (_pct(ligne.ecart_mediane_pct) if ligne.ecart_mediane_pct is not None else "—", _STYLE_CELL_RIGHT, "str"),
            (ligne.rang_tarifaire, _STYLE_CELL_RIGHT, "str"),
            (ligne.signal, _STYLE_CELL_TEXT, "str"),
        ]
        for c in actifs:
            tarif = ligne.tarifs_concurrents.get(c.id)
            if tarif is None:
                row.append(("—", _STYLE_CELL_RIGHT, "str"))
            elif tarif.complet:
                row.append(("Complet", _STYLE_CELL_RIGHT, "str"))
            else:
                row.append((tarif.prix_centimes, _STYLE_CELL_EUR, "eur"))
        f.ajouter_ligne(row)
    return construire_classeur_xlsx([f])
