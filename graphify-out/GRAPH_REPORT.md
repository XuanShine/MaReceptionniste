# Graph Report - MaReceptionniste  (2026-11-30)

## Corpus Check
- 71 files · ~79,329 words
- Verdict: corpus is large enough that graph structure adds value.
- Unclassified: 14 file(s) not represented in the graph (top: .odt 5, (none) 4, .mdc 3)

## Summary
- 1521 nodes · 5450 edges · 66 communities (58 shown, 8 thin omitted)
- Extraction: 84% EXTRACTED · 16% INFERRED · 0% AMBIGUOUS · INFERRED: 878 edges (avg confidence: 0.91)
- Token cost: 0 input · 0 output

## Graph Freshness
- Built from commit: `6a57cd88`
- Run `git rev-parse HEAD` and compare to check if the graph is stale.
- Run `graphify update .` after code changes (no API cost).

## Community Hubs (Navigation)
- Disponibilités par type
- Catalogue produits
- auth.py
- _monter_fiche
- Envoi email facture
- Consommation ponctuelle
- Calcul facture
- nuits
- Émission de facture
- etat_vide
- _rangee_consommation
- Modèle ODT facture
- Import Wubook
- fiche_sejour
- get_session
- facturation_pdf.py
- saisie.py
- layout.py
- Consultations planning
- datetime
- Migrations SQLite
- Tests migrations schéma
- _reservation
- pytest
- nicegui
- Tests UI paramètres
- fiche.py
- creer_reservation
- Identité de facturation
- pages/reservations_internet.py
- _vue
- planning.py
- Exemple facture démo
- Recherche clients
- test_fiche_ui.py
- test_reservations_internet.py
- Contraintes NiceGUI
- Contrat données facture
- test_models.py
- Config et secrets
- Évolution du schéma
- creer_chambre
- preparer_brouillon_internet
- Template LibreOffice
- Async et pages UI
- Statuts de réservation
- ma_receptionniste/reservations_internet.py
- Sejour
- modifier_consommation_ponctuelle
- Paquet ma-receptionniste
- TODO hashtag
- receptionniste
- test_facture_ui.py
- WuBook Wired — champs d'une réservation (fetch_booking / fetch_bookings)
- test_consommation_ponctuelle_ui.py
- sqlalchemy
- dessiner_pied
- test_produits_ui.py
- devis_factures.py
- _recuperer_tranche
- vider_cache_reservations_internet
- anciennes_chambres
- ErreurImportInternet
- catalogue_parametres

## God Nodes (most connected - your core abstractions)
1. `get_session()` - 111 edges
2. `_monter_fiche()` - 97 edges
3. `User` - 91 edges
4. `fiche_sejour()` - 69 edges
5. `Reservation` - 69 edges
6. `Chambre` - 65 edges
7. `TypeChambre` - 64 edges
8. `StatutReservation` - 55 edges
9. `creer_chambre()` - 49 edges
10. `creer_reservation()` - 47 edges

## Surprising Connections (you probably didn't know these)
- `WuBook Wired — champs d'une réservation (fetch_booking / fetch_bookings)` --references--> `fetch_bookings()`  [INFERRED]
  wb_champs_reservation.md → tests/test_reservations_internet.py
- `Archives des formules virtuelles` --semantically_similar_to--> `Archive de facture immuable`  [INFERRED] [semantically similar]
  README.md → templates/factures/README.md
- `test_les_statuts_affichables()` --uses--> `StatutReservation`  [INFERRED]
  tests/test_statut.py → src/ma_receptionniste/models.py
- `test_creer_client()` --uses--> `Client`  [INFERRED]
  tests/test_models.py → src/ma_receptionniste/models.py
- `test_brouillon_produit_un_echange_net_via_chambre_tampon()` --uses--> `BrouillonDelogement`  [INFERRED]
  tests/test_delogement.py → src/ma_receptionniste/sejours.py

## Import Cycles
- None detected.

## Hyperedges (group relationships)
- **Modèles mentaux NiceGUI** — llms_no_virtual_dom, llms_shared_module_state, llms_ui_page, llms_slot_stack, llms_bindings, llms_python_first, llms_shared_event_loop, llms_app_storage, llms_outbox, llms_response_timeout [EXTRACTED 1.00]
- **Lecture et écriture d'un séjour** — readme_enregistrer_sejour, readme_saisie, readme_consultations, readme_facturation [INFERRED 0.75]
- **Production du PDF de facture** — templates_factures_readme_facture_hotel_odt, templates_factures_readme_rendre_modele, templates_factures_readme_contrat_donnees, templates_factures_readme_python_odt_template, readme_libreoffice, templates_factures_readme_archive_immuable [INFERRED 0.95]

## Communities (66 total, 8 thin omitted)

### Community 0 - "Disponibilités par type"
Cohesion: 0.11
Nodes (31): Historique, appliquer_delogements(), chambre_libre(), ChangementChambre, _en_changement(), enregistrer_sejour(), periodes_se_chevauchent(), _requete_occupations() (+23 more)

### Community 1 - "Catalogue produits"
Cohesion: 0.09
Nodes (48): lister_produits(), format_euros(), Consommation, Produit, _champ_prix(), _champ_tva(), _euros(), _libelle_taux() (+40 more)

### Community 2 - "auth.py"
Cohesion: 0.11
Nodes (22): authenticate(), EmailDejaUtilise, hash_password(), login_user(), normalize_email(), register_user(), safe_redirect(), verify_password() (+14 more)

### Community 3 - "_monter_fiche"
Cohesion: 0.08
Nodes (46): Totaux, _barre_saisie(), _champs(), _montant(), _monter_fiche(), abandonner(), actions(), actualiser_catalogue() (+38 more)

### Community 4 - "Envoi email facture"
Cohesion: 0.06
Nodes (31): destinataire_de_sejour(), email_du_sejour(), email_valide(), envoi_configure(), _envoyer(), envoyer_facture(), _journaliser(), _transmettre() (+23 more)

### Community 5 - "Consommation ponctuelle"
Cohesion: 0.10
Nodes (27): basculer(), _canonique(), _canonique_consommation(), _champ(), cle_chambre(), _comme_date(), _comme_nombre(), ecrire() (+19 more)

### Community 6 - "Calcul facture"
Cohesion: 0.12
Nodes (34): _ajouter_details(), ApercuFacture, ApercuPerime, _chargement_facture(), _charger(), _code(), _composer(), _controler_date() (+26 more)

### Community 7 - "nuits"
Cohesion: 0.15
Nodes (21): centimes(), montant_ligne(), taxe_sejour(), _ajuster_depart(), BrouillonLigne, _champ_date(), _dialogue_ligne(), apercu_a_jour() (+13 more)

### Community 8 - "Émission de facture"
Cohesion: 0.13
Nodes (42): contenu_apercu(), contenu_facture(), emettre_facture(), Facture, lire_facture(), lister_factures(), obtenir_facture_courante(), preparer_apercu() (+34 more)

### Community 9 - "etat_vide"
Cohesion: 0.08
Nodes (41): etat_vide(), _avec_choix(), _champ_prix(), _champ_raccourci(), _conserver(), _lien(), _options_occupations(), _options_types() (+33 more)

### Community 10 - "_rangee_consommation"
Cohesion: 0.13
Nodes (20): _champ_date_sans_icone(), _champ_euros(), _entete_date_ponctuelle(), _euros(), consommations(), enregistrer_consommation(), proposer_prix(), _prix_saisi() (+12 more)

### Community 11 - "Modèle ODT facture"
Cohesion: 0.07
Nodes (20): cellule(), champ(), construire_modele(), contenu_document(), directive_row(), ligne(), main(), p() (+12 more)

### Community 12 - "Import Wubook"
Cohesion: 0.14
Nodes (25): ChambreChambreVirtuelle, ChambreVirtuelle, ImportWubookImpossible, mettre_a_jour_types_wubook(), _refuser_affectations_ambigues(), _valider_catalogue(), affectations_virtuelles(), catalogue() (+17 more)

### Community 13 - "fiche_sejour"
Cohesion: 0.19
Nodes (28): fiche_sejour(), StatutReservation, annuler_reservation(), enregistrer_fiche(), FicheInvalide, _client(), descriptions(), nouvelle_reservation() (+20 more)

### Community 14 - "get_session"
Cohesion: 0.13
Nodes (30): _chambre(), _id_type(), get_session(), OccupationChambre, _bandeau(), _fait(), attribuer_chambres_virtuelles(), attribuer_occupation_chambre() (+22 more)

### Community 15 - "facturation_pdf.py"
Cohesion: 0.08
Nodes (40): Devis, libelle_taux(), chemin_modele(), _complements(), _contexte(), contexte_apercu(), contexte_devis(), contexte_facture() (+32 more)

### Community 16 - "saisie.py"
Cohesion: 0.11
Nodes (25): enregistrer_reservation_internet(), ajouter_note(), _client_passage(), _comparable(), _coordonnees_modifiees(), _creer_reservation(), _decrire(), _en_local() (+17 more)

### Community 17 - "layout.py"
Cohesion: 0.12
Nodes (23): logout_user(), _avec_tout(), charger_resume(), lister_clients(), lister_reservations(), ResumeJour, clients(), _afficher() (+15 more)

### Community 18 - "Consultations planning"
Cohesion: 0.13
Nodes (19): Affichage, _bornes(), _chambre_dict(), charger_planning(), _client_dict(), _etat(), _libelle_type(), _lire_chambres() (+11 more)

### Community 19 - "datetime"
Cohesion: 0.14
Nodes (19): disponibilites_par_type(), matrice_disponibilites(), _charger_disponibilites(), disponibilites(), afficher(), actualiser_disponibilites(), ajouter_sejour(), test_agregation_par_type_pure_et_sans_acces_base() (+11 more)

### Community 20 - "Migrations SQLite"
Cohesion: 0.13
Nodes (22): _a_colonne(), _activer_cles_etrangeres(), _ajouter_champs_type_chambre(), _appliquer(), _archiver_anciennes_cellules_virtuelles(), CatalogueIllisible, ColonneNonAjoutable, _creer_tables_catalogue() (+14 more)

### Community 21 - "Tests migrations schéma"
Cohesion: 0.17
Nodes (32): ajouter_colonnes_manquantes(), create_db_and_tables(), Chambre, TypeChambre, _type_et_chambres_wubook(), catalogue(), catalogue_disponibilites(), ancienne_base() (+24 more)

### Community 22 - "_reservation"
Cohesion: 0.22
Nodes (11): _adresse_si_absente(), _existe(), _historique(), main(), _reception(), _reservation(), Client, _payload() (+3 more)

### Community 23 - "pytest"
Cohesion: 0.16
Nodes (27): ecran_parametres(), _commit_type(), creer_chambre_virtuelle(), creer_type_chambre(), enregistrer_chambre_virtuelle(), enregistrer_type_chambre(), _exiger_libelle(), _exiger_prix() (+19 more)

### Community 24 - "nicegui"
Cohesion: 0.22
Nodes (4): AuthMiddleware, current_user(), main(), appliquer_theme()

### Community 25 - "Tests UI paramètres"
Cohesion: 0.18
Nodes (22): User, _ouvrir(), test_aucun_type(), test_changer_la_periode(), test_date_manquante(), test_periode_invalide_conserve_le_tableau(), test_periode_par_defaut_et_types_en_colonnes(), _ouvrir_parametres() (+14 more)

### Community 26 - "fiche.py"
Cohesion: 0.09
Nodes (34): lister_chambres(), options_chambres(), options_types_chambre(), _alerte_ponctuelle(), _catalogue_chambres(), _cellule_saisie(), _confirmation(), _entete() (+26 more)

### Community 27 - "creer_reservation"
Cohesion: 0.21
Nodes (23): creer_client(), creer_reservation(), test_l_historique_decrit_chaque_changement(), test_le_compteur_reprend_le_maximum_apres_suppression_de_la_ligne(), test_prefill_nom(), _a_lien_detail(), _attendre_chambre(), _chambre_affichee() (+15 more)

### Community 28 - "Identité de facturation"
Cohesion: 0.20
Nodes (16): _assurer_identite(), _copier_identite(), enregistrer_identite(), _identite_de_session(), identite_vide(), IdentiteFacturation, _lignes_hotel(), lire_identite() (+8 more)

### Community 29 - "pages/reservations_internet.py"
Cohesion: 0.26
Nodes (9): _ligne_tableau(), reservations_internet(), contenu(), telecharger(), _texte_telechargement(), classer_reservation_wubook(), lister_reservations_internet(), StatutReservationInternet (+1 more)

### Community 30 - "_vue"
Cohesion: 0.18
Nodes (21): appliquer_taxe_et_reglements(), calculer_totaux(), _contenu(), _destinataire_reservation(), DestinataireFacture, ht_depuis_ttc(), _jour(), ligne_ttc() (+13 more)

### Community 31 - "planning.py"
Cohesion: 0.09
Nodes (35): nom_planning(), segments(), _bloc(), _couleurs_types(), _entete_jour(), _fenetre_autour(), _fond(), _grille() (+27 more)

### Community 32 - "Exemple facture démo"
Cohesion: 0.19
Nodes (14): Aperçu de facture, Bandeau document non comptable, Blocs client et séjour, Palette violet olive lavande, Tableaux chambres et consommations, Conditions de règlement de l'exemple, Facture de démonstration, Hôtel Panorama (+6 more)

### Community 33 - "Recherche clients"
Cohesion: 0.22
Nodes (13): _detail_client(), libelle_client(), normaliser_nom(), _proximite(), rechercher_clients(), _dialogue_clients(), afficher(), autoriser() (+5 more)

### Community 34 - "test_fiche_ui.py"
Cohesion: 0.21
Nodes (21): _champ(), _ligne_consommation(), _ligne_reglement(), _ouvrir_session(), _reservation_de_la_capture(), test_abandon_garde_le_client_initial(), test_ajouter_une_ligne_s_inscrit_dans_le_tableau(), test_la_fiche_montre_la_ligne_les_actions_et_le_total() (+13 more)

### Community 35 - "test_reservations_internet.py"
Cohesion: 0.22
Nodes (12): obtenir_reservation_internet(), telecharger_reservations_wubook(), _payload_wubook(), _resa_wubook(), test_chambre_virtuelle_resout_chambres_liees(), test_client_wubook_assainit_fount_timestamps_vcc_et_modifications_multiples(), test_enregistrer_reservation_internet_et_facturation_discount(), test_erreurs_wubook_conservent_le_cache_precedent() (+4 more)

### Community 36 - "Contraintes NiceGUI"
Cohesion: 0.18
Nodes (8): NiceGUI, Fixture Screen, Fixture User, Layout, Démarrage, Pages, Test d'interface fiche, Thème

### Community 37 - "Contrat données facture"
Cohesion: 0.22
Nodes (11): Facturation, format_euros, Saisie journalisée, Taxe de séjour, Récapitulatif lavande, Solde de la facture de démonstration, Contrat de données de facture, Lignes de prestations (+3 more)

### Community 38 - "test_models.py"
Cohesion: 0.19
Nodes (6): base_relations(), test_creer_client(), test_liaison_unique_et_cles_etrangeres_actives(), test_relations_chambres_virtuelles_dans_les_deux_sens(), test_reservation_rcode_nullable_et_unique(), test_suppression_en_cascade_des_liaisons()

### Community 39 - "Config et secrets"
Cohesion: 0.18
Nodes (10): app.storage, storage_secret, Authentification, DATABASE_URL, Données de démonstration, HOST et PORT, Ma Réceptionniste, PUBLIC_ROUTES (+2 more)

### Community 40 - "Évolution du schéma"
Cohesion: 0.22
Nodes (8): ajouter_colonnes_manquantes, Alembic, anchorate, ColonneNonAjoutable, create_db_and_tables, Import des types de chambres Wubook, SQLModel, subroom

### Community 41 - "creer_chambre"
Cohesion: 0.31
Nodes (19): ajouter_sejour(), creer_chambre(), deloger_sejours(), verifier_delogements(), ChambreOccupee, _lire_sejour(), _nouvelle_res(), reception() (+11 more)

### Community 42 - "preparer_brouillon_internet"
Cohesion: 0.22
Nodes (12): _construire_consommations(), _construire_lignes_sejours(), _construire_notes(), _construire_notes_informatiques(), _nom_canal(), _nom_client_wubook(), _noms_chambres_wubook(), _occupation_chambre() (+4 more)

### Community 43 - "Template LibreOffice"
Cohesion: 0.25
Nodes (6): LibreOffice, facture_hotel.odt, ODTTemplate, python-odt-template, rendre_modele, Édition du template facture_odt

### Community 44 - "Async et pages UI"
Cohesion: 0.33
Nodes (3): background_tasks.create, run.cpu_bound, run.io_bound

### Community 45 - "Statuts de réservation"
Cohesion: 0.50
Nodes (5): Consultations, enregistrer_sejour, Reservation, Statut de groupe par chambre, StatutReservation

### Community 46 - "ma_receptionniste/reservations_internet.py"
Cohesion: 0.15
Nodes (6): _assainir_fount(), _assainir_payload_wubook(), _assainir_vcc(), _normaliser_date_vcc(), _premiere_ligne(), _resumer_erreur_wubook()

### Community 47 - "Sejour"
Cohesion: 0.17
Nodes (15): montant_consommation(), montant_sejour(), nuits(), taxe_du_sejour(), totaux(), Reglement, Sejour, sejour() (+7 more)

### Community 48 - "modifier_consommation_ponctuelle"
Cohesion: 0.19
Nodes (15): jours_du_sejour(), _entete_ponctuel(), _entier_positif(), _colonnes_ponctuelles(), executer_ponctuelle(), _notes_paire(), _paire_ponctuelle(), changer_case() (+7 more)

### Community 52 - "receptionniste"
Cohesion: 0.14
Nodes (13): create_host_path, build, environment, init, ports, restart, volumes, services (+5 more)

### Community 53 - "test_facture_ui.py"
Cohesion: 0.30
Nodes (11): _attendre_apercu(), _champ(), _HorlogeDevis, _identite(), _ouvrir(), _sejour(), test_apercu_bloque_sans_mentions(), test_apercu_puis_enregistrement() (+3 more)

### Community 54 - "WuBook Wired — champs d'une réservation (fetch_booking / fetch_bookings)"
Cohesion: 0.17
Nodes (11): fetch_bookings(), 1. Identifiants & statut, 2. Dates, 3. Canal & origine, 4. Client, 5. Chambres & prix, 5b. Détails Booking.com (booked_rooms[].ancillary et roomdays[].ancillary), 5c. Détails Expedia (+3 more)

### Community 55 - "test_consommation_ponctuelle_ui.py"
Cohesion: 0.40
Nodes (10): _alerte(), _attendre_historique(), _champ(), _ouvrir(), _poser(), _sejour(), test_l_onglet_coche_la_note_et_le_point_rouge_suit_les_dates(), test_la_colonne_du_jour_est_surlignee() (+2 more)

### Community 57 - "dessiner_pied"
Cohesion: 0.32
Nodes (8): _boutons_brouillon(), _lien_ajout(), ajouter_ligne(), annuler_brouillon(), dessiner_persiste(), dessiner_pied(), fermer_brouillon(), modifier_ligne()

### Community 58 - "test_produits_ui.py"
Cohesion: 0.33
Nodes (7): _compte(), test_le_tableau_de_bord_porte_les_compteurs_et_le_planning_la_grille(), _champ(), _ouvrir(), test_creer_rechercher_modifier_et_desactiver_un_produit(), test_la_case_ponctuel_est_enregistree(), test_le_menu_ouvre_la_page_produits()

### Community 59 - "devis_factures.py"
Cohesion: 0.57
Nodes (5): DocumentFacturation, lister_documents_facturation(), TypeDocument, devis_factures(), _ligne()

### Community 60 - "_recuperer_tranche"
Cohesion: 0.47
Nodes (3): _ClientWubook, _recuperer_plage(), _recuperer_tranche()

### Community 61 - "vider_cache_reservations_internet"
Cohesion: 0.40
Nodes (3): vider_cache_reservations_internet(), nettoyer_cache(), nettoyer_cache()

## Ambiguous Edges - Review These
- `Bandeau document non comptable` → `Démonstration non émise`  [AMBIGUOUS]
  templates/factures/README.md · relation: conceptually_related_to

## Knowledge Gaps
- **11 isolated node(s):** `ma-receptionniste`, `Conditions de règlement de l'exemple`, `Fixture Screen`, `Layout`, `Règlements et acomptes` (+6 more)
  These have ≤1 connection - possible missing edges or undocumented components. (Counts symbols only; 260 node(s) total have ≤1 connection when file, concept and rationale nodes are included.)
- **8 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `_monter_fiche()` connect `_monter_fiche` to `Catalogue produits`, `Recherche clients`, `Envoi email facture`, `Consommation ponctuelle`, `nuits`, `Émission de facture`, `creer_chambre`, `_rangee_consommation`, `fiche_sejour`, `Sejour`, `modifier_consommation_ponctuelle`, `layout.py`, `saisie.py`, `dessiner_pied`, `fiche.py`, `ErreurImportInternet`?**
  _High betweenness centrality (0.073) - this node is a cross-community bridge._
- **Are the 18 inferred relationships involving `_monter_fiche()` (e.g. with `NoteIllisible` and `lister_produits()`) actually correct?**
  _`_monter_fiche()` has 18 INFERRED edges - model-reasoned connections that need verification._
- **What connects `ma-receptionniste`, `Conditions de règlement de l'exemple`, `Fixture Screen` to the rest of the system?**
  _11 weakly-connected nodes found - possible documentation gaps or missing edges._
- **Should `Disponibilités par type` be split into smaller, more focused modules?**
  _Cohesion score 0.11416490486257928 - nodes in this community are weakly interconnected._
- **Why does `get_session()` connect `get_session` to `Catalogue produits`, `auth.py`, `Envoi email facture`, `Consommation ponctuelle`, `Calcul facture`, `nuits`, `Émission de facture`, `Import Wubook`, `fiche_sejour`, `facturation_pdf.py`, `saisie.py`, `layout.py`, `Consultations planning`, `datetime`, `Migrations SQLite`, `_reservation`, `pytest`, `nicegui`, `fiche.py`, `creer_reservation`, `Identité de facturation`, `pages/reservations_internet.py`, `test_fiche_ui.py`, `creer_chambre`, `preparer_brouillon_internet`, `ma_receptionniste/reservations_internet.py`, `modifier_consommation_ponctuelle`, `test_facture_ui.py`, `test_consommation_ponctuelle_ui.py`, `test_produits_ui.py`, `devis_factures.py`?**
  _High betweenness centrality (0.050) - this node is a cross-community bridge._
- **Are the 13 inferred relationships involving `User` (e.g. with `_reception()` and `authenticate()`) actually correct?**
  _`User` has 13 INFERRED edges - model-reasoned connections that need verification._

### Low-confidence Hints
_AMBIGUOUS edges — the extractor was unsure. Verify before acting on these._

- **What is the exact relationship between `Bandeau document non comptable` and `Démonstration non émise`?**
  _Edge tagged AMBIGUOUS (relation: conceptually_related_to) - confidence is low._