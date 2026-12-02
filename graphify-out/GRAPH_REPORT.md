# Graph Report - t3-6b7fc03c-7f850ec8a6a0206f  (2026-12-02)

## Corpus Check
- 79 files · ~95,123 words
- Verdict: corpus is large enough that graph structure adds value.
- Unclassified: 15 file(s) not represented in the graph (top: (none) 5, .odt 5, .mdc 3)

## Summary
- 1887 nodes · 6758 edges · 88 communities (73 shown, 15 thin omitted)
- Extraction: 84% EXTRACTED · 16% INFERRED · 0% AMBIGUOUS · INFERRED: 1078 edges (avg confidence: 0.91)
- Token cost: 0 input · 0 output

## Graph Freshness
- Built from commit: `2385c349`
- Run `git rev-parse HEAD` and compare to check if the graph is stale.
- Run `graphify update .` after code changes (no API cost).

## Community Hubs (Navigation)
- Disponibilités par type
- creer_produit
- User
- register_user
- facture.py
- db.py
- facturation.py
- page
- Émission de facture
- fiche_sejour
- test_reservations_internet.py
- Modèle ODT facture
- Import Wubook
- fiche.py
- saisie.py
- ma_receptionniste/reservations_internet.py
- NiceGUI – LLM Reference
- layout.py
- consultations.py
- sauver_champs_modifies
- _vue
- Chambre
- get_session
- facturation_pdf.py
- _rangee_consommation
- test_delogement.py
- matrice_disponibilites
- creer_chambre
- Reservation
- enregistrer_reservation_internet
- ma_receptionniste/evenements.py
- planning.py
- Exemple facture démo
- produits
- fiche_sejour
- _dialogues
- Contraintes NiceGUI
- Contrat données facture
- _monter_fiche
- Config et secrets
- Évolution du schéma
- test_facturation.py
- Template LibreOffice
- Async et pages UI
- Statuts de réservation
- ProduitInvalide
- auth.py
- consommation_recurrente.py
- Paquet ma-receptionniste
- TODO hashtag
- receptionniste
- rechercher_clients
- WuBook Wired — champs d'une réservation (fetch_booking / fetch_bookings)
- models.py
- auth_pages.py
- sejours.py
- parametres.py
- Mental Models — The "Why" Behind NiceGUI
- Element Reference
- _infos
- Styling API
- Common Patterns
- test_consommation_recurrente_ui.py
- ajouter_ligne
- modifier_reglement
- Modèle de facture hôtel
- Coding Standards
- Ma Réceptionniste
- Charts & Visualization
- Layout Elements (Context Managers)
- IdentiteFacturation
- TODO_FUTURE.md
- dashboard.py
- consommations
- jours_par_chambre
- test_evenements_ui.py
- ma_receptionniste/__init__.py
- remplir_entrees
- _confirmation
- reservation

## God Nodes (most connected - your core abstractions)
1. `get_session()` - 131 edges
2. `User` - 122 edges
3. `_monter_fiche()` - 107 edges
4. `fiche_sejour()` - 93 edges
5. `Reservation` - 85 edges
6. `Chambre` - 73 edges
7. `creer_chambre()` - 69 edges
8. `TypeChambre` - 65 edges
9. `creer_reservation()` - 63 edges
10. `StatutReservation` - 59 edges

## Surprising Connections (you probably didn't know these)
- `Testing` --references--> `User`  [INFERRED]
  llms.md → src/ma_receptionniste/models.py
- `Développement` --references--> `User`  [INFERRED]
  README.md → src/ma_receptionniste/models.py
- `Structure` --references--> `format_euros()`  [INFERRED]
  README.md → src/ma_receptionniste/facturation.py
- `WuBook Wired — champs d'une réservation (fetch_booking / fetch_bookings)` --references--> `fetch_bookings()`  [INFERRED]
  wb_champs_reservation.md → tests/test_reservations_internet.py
- `TODO` --references--> `StatutReservation`  [INFERRED]
  TODO.md → src/ma_receptionniste/models.py

## Import Cycles
- None detected.

## Hyperedges (group relationships)
- **Modèles mentaux NiceGUI** — llms_no_virtual_dom, llms_shared_module_state, llms_ui_page, llms_slot_stack, llms_bindings, llms_python_first, llms_shared_event_loop, llms_app_storage, llms_outbox, llms_response_timeout [EXTRACTED 1.00]
- **Lecture et écriture d'un séjour** — readme_enregistrer_sejour, readme_saisie, readme_consultations, readme_facturation [INFERRED 0.75]
- **Production du PDF de facture** — templates_factures_readme_facture_hotel_odt, templates_factures_readme_rendre_modele, templates_factures_readme_contrat_donnees, templates_factures_readme_python_odt_template, readme_libreoffice, templates_factures_readme_archive_immuable [INFERRED 0.95]

## Communities (88 total, 15 thin omitted)

### Community 0 - "Disponibilités par type"
Cohesion: 0.17
Nodes (22): enregistrer_sejour(), colonnes_indexees(), dossier(), session(), test_autre_chambre_peut_chevaucher(), test_chevauchements_acceptes_sur_la_meme_chambre(), test_dates_de_sejour_invalides(), test_effacer_l_utilisateur_conserve_la_note() (+14 more)

### Community 1 - "creer_produit"
Cohesion: 0.16
Nodes (19): lister_produits(), Produit, _commit_produit(), creer_produit(), definir_produit_actif(), _exiger_nom_produit(), _exiger_taux_tva(), modifier_produit() (+11 more)

### Community 2 - "User"
Cohesion: 0.13
Nodes (29): User, _ouvrir(), test_aucun_type(), test_changer_la_periode(), test_date_manquante(), test_periode_invalide_conserve_le_tableau(), test_periode_par_defaut_et_types_en_colonnes(), catalogue_parametres() (+21 more)

### Community 3 - "register_user"
Cohesion: 0.14
Nodes (15): register_user(), _compte(), test_le_tableau_de_bord_porte_les_compteurs_et_le_planning_la_grille(), test_parametres_affiche_la_taxe_et_reprend_l_ancienne_adresse(), _labels_visibles(), _ouvrir(), test_afficher_cacher_et_reduire_le_menu(), _tiroir() (+7 more)

### Community 4 - "facture.py"
Cohesion: 0.06
Nodes (44): DocumentFacturation, lister_documents_facturation(), BrouillonIndisponible, email_du_sejour(), enregistrer_modele_email(), lire_modele_email(), ModeleEmail, ModeleEmailInvalide (+36 more)

### Community 5 - "db.py"
Cohesion: 0.11
Nodes (22): _a_colonne(), _activer_cles_etrangeres(), _ajouter_champs_type_chambre(), _appliquer(), _archiver_anciennes_cellules_virtuelles(), CatalogueIllisible, ColonneNonAjoutable, _creer_tables_catalogue() (+14 more)

### Community 6 - "facturation.py"
Cohesion: 0.12
Nodes (35): ApercuFacture, ApercuPerime, _chargement_facture(), _charger(), _code(), _composer(), _controler_date(), _controler_remplacement() (+27 more)

### Community 7 - "page"
Cohesion: 0.15
Nodes (14): lister_clients(), clients(), _afficher(), ajouter(), _charger_disponibilites(), disponibilites(), afficher(), nouvelle_reservation() (+6 more)

### Community 8 - "Émission de facture"
Cohesion: 0.14
Nodes (43): contenu_apercu(), contenu_facture(), emettre_facture(), Facture, lire_facture(), lister_factures(), obtenir_facture_courante(), preparer_apercu() (+35 more)

### Community 9 - "fiche_sejour"
Cohesion: 0.16
Nodes (30): fiche_sejour(), StatutReservation, annuler_reservation(), enregistrer_fiche(), FicheInvalide, reprendre_reservation(), _client(), descriptions() (+22 more)

### Community 10 - "test_reservations_internet.py"
Cohesion: 0.10
Nodes (34): fiche_ajout_internet(), _ligne_tableau(), reservations_internet(), actualiser_liste(), changer_ignoree(), contenu(), gerer_action(), telecharger() (+26 more)

### Community 11 - "Modèle ODT facture"
Cohesion: 0.06
Nodes (20): cellule(), champ(), construire_modele(), contenu_document(), directive_row(), ligne(), main(), p() (+12 more)

### Community 12 - "Import Wubook"
Cohesion: 0.10
Nodes (29): ChambreChambreVirtuelle, ChambreVirtuelle, ImportWubookImpossible, mettre_a_jour_types_wubook(), _refuser_affectations_ambigues(), _valider_catalogue(), base_relations(), test_liaison_unique_et_cles_etrangeres_actives() (+21 more)

### Community 13 - "fiche.py"
Cohesion: 0.09
Nodes (38): options_types_chambre(), montant_ligne(), nuits(), prix_nuit_depuis_montant(), taxe_sejour(), _ajuster_depart(), _barre_saisie(), BrouillonLigne (+30 more)

### Community 14 - "saisie.py"
Cohesion: 0.11
Nodes (54): ecran_parametres(), OccupationChambre, attribuer_chambres_virtuelles(), attribuer_occupation_chambre(), attribuer_type_chambre(), CatalogueInvalide, _chambre_cite(), _client_passage() (+46 more)

### Community 15 - "ma_receptionniste/reservations_internet.py"
Cohesion: 0.08
Nodes (22): _assainir_fount(), _assainir_jour_wubook(), _assainir_payload_wubook(), _assainir_vcc(), _ClientWubook, _code_pension(), _construire_consommations(), _construire_lignes_sejours() (+14 more)

### Community 16 - "NiceGUI – LLM Reference"
Cohesion: 0.07
Nodes (26): Anti-Patterns to Avoid, Architecture, Background Tasks (Async), Binding System, Blocking Code (`run.io_bound` / `run.cpu_bound`), Core Principles for AI Assistants, Data Display, Display Elements (+18 more)

### Community 17 - "layout.py"
Cohesion: 0.21
Nodes (20): logout_user(), _ajuster_affichage_menu(), _basculer_affichage_menu(), _basculer_reduction_menu(), _commande_affichage_menu(), _definir_etat_menu(), _etat_menu(), _infobulle() (+12 more)

### Community 18 - "consultations.py"
Cohesion: 0.08
Nodes (35): Affichage, _avec_tout(), _bornes(), _chambre_dict(), charger_planning(), _client_dict(), _etat(), _libelle_type() (+27 more)

### Community 19 - "sauver_champs_modifies"
Cohesion: 0.12
Nodes (36): _champs(), _libelle_statut(), _monter_fiche(), abandonner(), actions(), actualiser_catalogue(), actualiser_entete(), actualiser_produits() (+28 more)

### Community 20 - "_vue"
Cohesion: 0.15
Nodes (23): appliquer_taxe_et_reglements(), calculer_totaux(), _contenu(), ht_depuis_ttc(), _jour(), ligne_ttc(), LigneFacture, _lignes_sejour() (+15 more)

### Community 21 - "Chambre"
Cohesion: 0.16
Nodes (33): Évolution du schéma, ajouter_colonnes_manquantes(), create_db_and_tables(), Chambre, TypeChambre, catalogue(), catalogue_disponibilites(), ancienne_base() (+25 more)

### Community 22 - "get_session"
Cohesion: 0.31
Nodes (10): _adresse_si_absente(), _chambre(), _existe(), _historique(), _id_type(), main(), _reception(), _reservation() (+2 more)

### Community 23 - "facturation_pdf.py"
Cohesion: 0.14
Nodes (22): Devis, libelle_taux(), chemin_modele(), _complements(), _contexte(), contexte_apercu(), contexte_devis(), contexte_facture() (+14 more)

### Community 24 - "_rangee_consommation"
Cohesion: 0.15
Nodes (21): _champ_date_sans_icone(), enregistrer(), _entier_positif(), _prix_saisi(), _rangee_consommation(), actualiser_ligne(), afficher_montant(), choisir_chambre() (+13 more)

### Community 25 - "test_delogement.py"
Cohesion: 0.31
Nodes (17): ajouter_sejour(), deloger_sejours(), verifier_delogements(), _lire_sejour(), _nouvelle_res(), reception(), test_brouillon_produit_un_echange_net_via_chambre_tampon(), test_chambre_introuvable_annule_tout_le_lot_atomiquement() (+9 more)

### Community 26 - "matrice_disponibilites"
Cohesion: 0.17
Nodes (17): disponibilites_par_type(), matrice_disponibilites(), actualiser_disponibilites(), ajouter_sejour(), test_agregation_par_type_pure_et_sans_acces_base(), test_agregation_regroupe_par_identifiant_et_non_libelle(), test_base_vide(), test_chevauchements_restent_binaires() (+9 more)

### Community 27 - "creer_chambre"
Cohesion: 0.15
Nodes (30): creer_chambre(), creer_client(), test_la_reprise_des_anciennes_dates_ne_les_compte_qu_une_fois(), test_le_changement_de_chambre_retrouve_les_dates_de_chaque_chambre(), test_le_yaml_suit_la_chambre_et_la_suppression_d_un_produit_non_recurrent(), test_le_compteur_reprend_le_maximum_apres_suppression_de_la_ligne(), test_prefill_nom(), _a_lien_detail() (+22 more)

### Community 28 - "Reservation"
Cohesion: 0.12
Nodes (24): definir_dates(), quantites_par_chambre_et_jour(), _autres_notes(), _jour(), migrer_consommations(), _migrer_reservation(), ajouter_ligne(), dates_valides() (+16 more)

### Community 29 - "enregistrer_reservation_internet"
Cohesion: 0.23
Nodes (14): supprimer(), enregistrer_reservation_internet(), _adapter_consommations_au_sejour(), _ajouter_sejour_en_session(), _comparable(), _coordonnees_modifiees(), _decrire(), _est_passage() (+6 more)

### Community 30 - "ma_receptionniste/evenements.py"
Cohesion: 0.06
Nodes (61): lister_chambres(), options_chambres(), couleurs_importance_en_session(), creer_evenement(), _evenement_dict(), EvenementInvalide, evenements_visibles_en_session(), _exiger_chambres() (+53 more)

### Community 31 - "planning.py"
Cohesion: 0.07
Nodes (45): nom_planning(), repartir_sous_lignes(), EtatChambre, formater_periode_incluse(), fermer_reservation(), _bloc(), _bloc_produit_recurrent(), _couleurs_produits_recurrents() (+37 more)

### Community 32 - "Exemple facture démo"
Cohesion: 0.19
Nodes (14): Aperçu de facture, Bandeau document non comptable, Blocs client et séjour, Palette violet olive lavande, Tableaux chambres et consommations, Conditions de règlement de l'exemple, Facture de démonstration, Hôtel Panorama (+6 more)

### Community 33 - "produits"
Cohesion: 0.13
Nodes (19): centimes(), _champ_prix(), _champ_tva(), _euros(), _libelle_taux(), _prix_saisi(), produits(), ajouter() (+11 more)

### Community 34 - "fiche_sejour"
Cohesion: 0.19
Nodes (31): creer_reservation(), _champ(), _entrees_ctrl_z(), _ligne_consommation(), _ligne_reglement(), _ouvrir_session(), _reservation_de_la_capture(), test_ajouter_un_produit_utilise_une_unite_et_le_prix_du_catalogue() (+23 more)

### Community 35 - "_dialogues"
Cohesion: 0.13
Nodes (10): _dialogue_sans_archive(), _dialogues(), _destinataire(), enregistrer(), vers_apercu(), _fermer_saisie(), ouvrir_dialogue_facturation(), ouvrir_facturation() (+2 more)

### Community 36 - "Contraintes NiceGUI"
Cohesion: 0.18
Nodes (8): NiceGUI, Fixture Screen, Fixture User, Layout, Démarrage, Pages, Test d'interface fiche, Thème

### Community 37 - "Contrat données facture"
Cohesion: 0.22
Nodes (11): Facturation, format_euros, Saisie journalisée, Taxe de séjour, Récapitulatif lavande, Solde de la facture de démonstration, Contrat de données de facture, Lignes de prestations (+3 more)

### Community 38 - "_monter_fiche"
Cohesion: 0.14
Nodes (31): format_euros(), Totaux, EntreeCtrlZ, _montant(), actualiser_solde_reglement(), ajouter_un_reglement(), ajouter_une_consommation(), compter() (+23 more)

### Community 39 - "Config et secrets"
Cohesion: 0.18
Nodes (10): app.storage, storage_secret, Authentification, DATABASE_URL, Données de démonstration, HOST et PORT, Ma Réceptionniste, PUBLIC_ROUTES (+2 more)

### Community 40 - "Évolution du schéma"
Cohesion: 0.22
Nodes (8): ajouter_colonnes_manquantes, Alembic, anchorate, ColonneNonAjoutable, create_db_and_tables, Import des types de chambres Wubook, SQLModel, subroom

### Community 41 - "test_facturation.py"
Cohesion: 0.24
Nodes (9): sejour(), test_centimes_depuis_une_saisie_en_euros(), test_format_euros(), test_montant_ligne(), test_nuits_exclut_le_matin_du_depart(), test_prix_nuit_depuis_montant(), test_prix_nuit_depuis_montant_refuse_nuits_non_positives(), test_taxe_par_adulte_et_par_nuit() (+1 more)

### Community 43 - "Template LibreOffice"
Cohesion: 0.25
Nodes (6): LibreOffice, facture_hotel.odt, ODTTemplate, python-odt-template, rendre_modele, Édition du template facture_odt

### Community 44 - "Async et pages UI"
Cohesion: 0.33
Nodes (3): background_tasks.create, run.cpu_bound, run.io_bound

### Community 45 - "Statuts de réservation"
Cohesion: 0.50
Nodes (5): Consultations, enregistrer_sejour, Reservation, Statut de groupe par chambre, StatutReservation

### Community 46 - "ProduitInvalide"
Cohesion: 0.19
Nodes (15): chambres_du_sejour(), ajouter_consommation_produit(), _exiger_centimes(), _exiger_centimes_entiers(), _exiger_jour(), _exiger_quantite(), initialiser_consommations_recurrentes(), modifier_chambre_consommation() (+7 more)

### Community 47 - "auth.py"
Cohesion: 0.16
Nodes (9): authenticate(), hash_password(), login_user(), normalize_email(), verify_password(), session(), test_hash_password(), test_register_email_deja_utilise() (+1 more)

### Community 48 - "consommation_recurrente.py"
Cohesion: 0.20
Nodes (12): _canonique(), _canonique_consommation(), _canonique_suivi(), _comme_date(), _comme_nombre(), ecrire(), lire(), _nettoyer() (+4 more)

### Community 52 - "receptionniste"
Cohesion: 0.14
Nodes (13): create_host_path, build, environment, init, ports, restart, volumes, services (+5 more)

### Community 53 - "rechercher_clients"
Cohesion: 0.18
Nodes (13): _detail_client(), libelle_client(), normaliser_nom(), _proximite(), rechercher_clients(), _dialogue_clients(), afficher(), autoriser() (+5 more)

### Community 54 - "WuBook Wired — champs d'une réservation (fetch_booking / fetch_bookings)"
Cohesion: 0.17
Nodes (11): fetch_bookings(), 1. Identifiants & statut, 2. Dates, 3. Canal & origine, 4. Client, 5. Chambres & prix, 5b. Détails Booking.com (booked_rooms[].ancillary et roomdays[].ancillary), 5c. Détails Expedia (+3 more)

### Community 55 - "models.py"
Cohesion: 0.19
Nodes (9): _ajouter_details(), CompteurFacture, EvenementChambre, LigneFacture, ReglementFacture, ReservationInternetIgnoree, VentilationTVA, test_creer_client() (+1 more)

### Community 57 - "auth_pages.py"
Cohesion: 0.21
Nodes (11): EmailDejaUtilise, safe_redirect(), _carte(), _connecter(), _inscrire(), login(), connexion(), _ouvrir() (+3 more)

### Community 58 - "sejours.py"
Cohesion: 0.38
Nodes (8): Sejour, appliquer_delogements(), chambre_libre(), ChangementChambre, _en_changement(), periodes_se_chevauchent(), _resoudre_delogements(), verifier_delogements_en_session()

### Community 59 - "parametres.py"
Cohesion: 0.07
Nodes (52): fiche(), etat_vide(), anciennes_adresses_parametres(), _avec_choix(), _carte_modele_email(), enregistrer(), _carte_taxe(), _champ_prix() (+44 more)

### Community 60 - "Mental Models — The "Why" Behind NiceGUI"
Cohesion: 0.18
Nodes (11): 10. Why `response_timeout` matters for `@ui.page`, 1. There is no virtual DOM — understand what "rebuilding" costs, 2. Module-level state is shared across ALL users, 3. `@ui.page` creates a new Python scope per visitor — but only once per page load, 4. The slot stack — why context managers place elements automatically, 5. The binding system is push-and-pull, 6. Why Python-first is a hard rule, not just style, 7. Async in NiceGUI: the event loop is shared (+3 more)

### Community 61 - "Element Reference"
Cohesion: 0.22
Nodes (9): Advanced / Specialized, Data & Charts, Element Reference, Global Functions, Input, Layout & Structure, Navigation, Overlay & Feedback (+1 more)

### Community 62 - "_infos"
Cohesion: 0.16
Nodes (9): _cellule_saisie(), _etiquette_colonne(), _infos(), _quand_statut_change(), _lecture(), _libelle(), _onglets_contacts(), _pastille() (+1 more)

### Community 63 - "Styling API"
Cohesion: 0.29
Nodes (7): `.classes(add, *, remove, toggle, replace)`, Color values, Custom colors, `.props(add, *, remove)`, `.style(add, *, remove, replace)`, Styling API, `ui.query(selector)`

### Community 64 - "Common Patterns"
Cohesion: 0.33
Nodes (6): Async data loading, Bind label to slider value, Card grid layout, Common Patterns, Dynamic list, Reactive form with validation

### Community 65 - "test_consommation_recurrente_ui.py"
Cohesion: 0.40
Nodes (12): _attendre_historique(), _champ(), _ouvrir(), _poser(), _sejour(), test_la_colonne_du_jour_est_surlignee(), test_le_suivi_depuis_les_consommations_conserve_les_dates_par_chambre(), test_le_suivi_depuis_les_consommations_deplace_la_ligne_dans_la_chambre_choisie() (+4 more)

### Community 66 - "ajouter_ligne"
Cohesion: 0.47
Nodes (6): _lien_ajout(), ajouter_ligne(), annuler_brouillon(), dessiner_persiste(), dessiner_pied(), fermer_brouillon()

### Community 67 - "modifier_reglement"
Cohesion: 0.12
Nodes (12): Reglement, ajouter_reglement(), _en_local(), _exiger_jour_reglement(), _exiger_montant_reglement(), FacturationImpossible, _libelle_reglement(), modifier_reglement() (+4 more)

### Community 68 - "Modèle de facture hôtel"
Cohesion: 0.40
Nodes (4): Contrat de données, Modifier le modèle, Modèle de facture hôtel, Utilisation autonome

### Community 69 - "Coding Standards"
Cohesion: 0.50
Nodes (4): Async Rules, Coding Standards, Fluent Interface Formatting, Python Style

### Community 70 - "Ma Réceptionniste"
Cohesion: 0.20
Nodes (9): Configuration, Données de démonstration, Démarrer avec Docker Compose, Développement, Import des types de chambres Wubook, Installation, Ma Réceptionniste, Prérequis pour une installation locale (+1 more)

### Community 73 - "IdentiteFacturation"
Cohesion: 0.14
Nodes (22): _assurer_identite(), _copier_identite(), enregistrer_identite(), IdentiteFacturation, _lignes_hotel(), lire_identite(), IdentiteFacturation, RegimeTVA (+14 more)

### Community 75 - "dashboard.py"
Cohesion: 0.36
Nodes (9): charger_resume(), ResumeJour, dashboard(), _donnees(), _indicateurs(), _ligne_tableau(), _normaliser_recherche(), _reservations() (+1 more)

### Community 76 - "consommations"
Cohesion: 0.21
Nodes (12): consommations(), demander_suppression_consommation(), enregistrer_chambre(), historique(), reglements(), _rangee_vide(), _remplir_persiste(), _tableau() (+4 more)

### Community 77 - "jours_par_chambre"
Cohesion: 0.17
Nodes (15): _champ(), cle_chambre(), jours_du_sejour(), jours_par_chambre(), SuiviConsommations, _jours_chambre(), _suivi_consommation(), afficher() (+7 more)

### Community 78 - "test_evenements_ui.py"
Cohesion: 0.80
Nodes (4): _champ(), _ouvrir(), test_page_evenements_creation_edition_suppression_et_couleurs(), test_planning_colore_les_cases_par_importance_et_affiche_l_infobulle()

### Community 79 - "ma_receptionniste/__init__.py"
Cohesion: 0.24
Nodes (4): AuthMiddleware, current_user(), main(), appliquer_theme()

### Community 80 - "remplir_entrees"
Cohesion: 0.39
Nodes (7): _entree_menu(), _entrees_donnees(), _entrees_parametres(), _entrees_principales(), _groupe(), remplir_entrees(), _separateur_menu()

## Ambiguous Edges - Review These
- `Bandeau document non comptable` → `Démonstration non émise`  [AMBIGUOUS]
  templates/factures/README.md · relation: conceptually_related_to

## Knowledge Gaps
- **11 isolated node(s):** `ma-receptionniste`, `Conditions de règlement de l'exemple`, `Fixture Screen`, `Layout`, `Règlements et acomptes` (+6 more)
  These have ≤1 connection - possible missing edges or undocumented components. (Counts symbols only; 383 node(s) total have ≤1 connection when file, concept and rationale nodes are included.)
- **15 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `User` connect `User` to `Disponibilités par type`, `creer_produit`, `register_user`, `Émission de facture`, `fiche_sejour`, `NiceGUI – LLM Reference`, `consultations.py`, `get_session`, `test_delogement.py`, `creer_chambre`, `fiche_sejour`, `auth.py`, `models.py`, `test_consommation_recurrente_ui.py`, `Ma Réceptionniste`, `IdentiteFacturation`, `test_evenements_ui.py`, `ma_receptionniste/__init__.py`, `reservation`?**
  _High betweenness centrality (0.105) - this node is a cross-community bridge._
- **Are the 15 inferred relationships involving `User` (e.g. with `Testing` and `Développement`) actually correct?**
  _`User` has 15 INFERRED edges - model-reasoned connections that need verification._
- **What connects `ma-receptionniste`, `Conditions de règlement de l'exemple`, `Fixture Screen` to the rest of the system?**
  _11 weakly-connected nodes found - possible documentation gaps or missing edges._
- **Should `User` be split into smaller, more focused modules?**
  _Cohesion score 0.13174603174603175 - nodes in this community are weakly interconnected._
- **Why does `get_session()` connect `get_session` to `creer_produit`, `User`, `register_user`, `facture.py`, `db.py`, `facturation.py`, `page`, `Émission de facture`, `fiche_sejour`, `test_reservations_internet.py`, `Import Wubook`, `fiche.py`, `saisie.py`, `ma_receptionniste/reservations_internet.py`, `consultations.py`, `test_delogement.py`, `matrice_disponibilites`, `creer_chambre`, `Reservation`, `enregistrer_reservation_internet`, `ma_receptionniste/evenements.py`, `fiche_sejour`, `ProduitInvalide`, `auth.py`, `consommation_recurrente.py`, `models.py`, `auth_pages.py`, `parametres.py`, `test_consommation_recurrente_ui.py`, `modifier_reglement`, `IdentiteFacturation`, `dashboard.py`, `test_evenements_ui.py`, `ma_receptionniste/__init__.py`?**
  _High betweenness centrality (0.063) - this node is a cross-community bridge._
- **Are the 22 inferred relationships involving `_monter_fiche()` (e.g. with `NoteIllisible` and `lister_produits()`) actually correct?**
  _`_monter_fiche()` has 22 INFERRED edges - model-reasoned connections that need verification._

### Low-confidence Hints
_AMBIGUOUS edges — the extractor was unsure. Verify before acting on these._

- **What is the exact relationship between `Bandeau document non comptable` and `Démonstration non émise`?**
  _Edge tagged AMBIGUOUS (relation: conceptually_related_to) - confidence is low._