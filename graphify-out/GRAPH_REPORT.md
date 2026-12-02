# Graph Report - t3-6b7fc03c-7f850ec8a6a0206f  (2026-12-02)

## Corpus Check
- 78 files · ~93,823 words
- Verdict: corpus is large enough that graph structure adds value.
- Unclassified: 15 file(s) not represented in the graph (top: (none) 5, .odt 5, .mdc 3)

## Summary
- 1820 nodes · 6564 edges · 74 communities (66 shown, 8 thin omitted)
- Extraction: 84% EXTRACTED · 16% INFERRED · 0% AMBIGUOUS · INFERRED: 1060 edges (avg confidence: 0.91)
- Token cost: 0 input · 0 output

## Graph Freshness
- Built from commit: `dfa33006`
- Run `git rev-parse HEAD` and compare to check if the graph is stale.
- Run `graphify update .` after code changes (no API cost).

## Community Hubs (Navigation)
- Disponibilités par type
- creer_produit
- User
- auth.py
- facture.py
- _vue
- facturation.py
- page
- Émission de facture
- fiche_sejour
- test_reservations_internet.py
- Modèle ODT facture
- Import Wubook
- nuits
- CatalogueInvalide
- facturation_odt.py
- NiceGUI – LLM Reference
- layout.py
- consultations.py
- sauver_champs_modifies
- ma_receptionniste/modes_paiement.py
- db.py
- _reservation
- facturation_pdf.py
- _rangee_consommation
- ajouter_sejour
- matrice_disponibilites
- creer_chambre
- format_euros
- Reservation
- ma_receptionniste/evenements.py
- planning.py
- Exemple facture démo
- auth_pages.py
- creer_reservation
- _dialogues
- Contraintes NiceGUI
- Contrat données facture
- _monter_fiche
- Config et secrets
- Évolution du schéma
- facturation_email.py
- ma_receptionniste/reservations_internet.py
- Template LibreOffice
- Async et pages UI
- Statuts de réservation
- conftest.py
- test_produits_ui.py
- consommation_recurrente.py
- Paquet ma-receptionniste
- TODO hashtag
- receptionniste
- test_facture_ui.py
- WuBook Wired — champs d'une réservation (fetch_booking / fetch_bookings)
- ma_receptionniste/__init__.py
- test_models.py
- anciennes_adresses_parametres
- models.py
- parametres.py
- Mental Models — The "Why" Behind NiceGUI
- Element Reference
- Styling API
- Common Patterns
- test_consommation_recurrente_ui.py
- saisie.py
- Modèle de facture hôtel
- Coding Standards
- Charts & Visualization
- Layout Elements (Context Managers)
- IdentiteFacturation
- TODO_FUTURE.md
- fiche.py

## God Nodes (most connected - your core abstractions)
1. `get_session()` - 131 edges
2. `User` - 120 edges
3. `_monter_fiche()` - 107 edges
4. `fiche_sejour()` - 88 edges
5. `Reservation` - 81 edges
6. `Chambre` - 73 edges
7. `TypeChambre` - 66 edges
8. `creer_chambre()` - 66 edges
9. `StatutReservation` - 63 edges
10. `creer_reservation()` - 61 edges

## Surprising Connections (you probably didn't know these)
- `Structure` --references--> `format_euros()`  [INFERRED]
  README.md → src/ma_receptionniste/facturation.py
- `Testing` --references--> `User`  [INFERRED]
  llms.md → src/ma_receptionniste/models.py
- `Développement` --references--> `User`  [INFERRED]
  README.md → src/ma_receptionniste/models.py
- `TODO` --references--> `StatutReservation`  [INFERRED]
  TODO.md → src/ma_receptionniste/models.py
- `WuBook Wired — champs d'une réservation (fetch_booking / fetch_bookings)` --references--> `fetch_bookings()`  [INFERRED]
  wb_champs_reservation.md → tests/test_reservations_internet.py

## Import Cycles
- None detected.

## Hyperedges (group relationships)
- **Modèles mentaux NiceGUI** — llms_no_virtual_dom, llms_shared_module_state, llms_ui_page, llms_slot_stack, llms_bindings, llms_python_first, llms_shared_event_loop, llms_app_storage, llms_outbox, llms_response_timeout [EXTRACTED 1.00]
- **Lecture et écriture d'un séjour** — readme_enregistrer_sejour, readme_saisie, readme_consultations, readme_facturation [INFERRED 0.75]
- **Production du PDF de facture** — templates_factures_readme_facture_hotel_odt, templates_factures_readme_rendre_modele, templates_factures_readme_contrat_donnees, templates_factures_readme_python_odt_template, readme_libreoffice, templates_factures_readme_archive_immuable [INFERRED 0.95]

## Communities (74 total, 8 thin omitted)

### Community 0 - "Disponibilités par type"
Cohesion: 0.16
Nodes (23): Historique, enregistrer_sejour(), colonnes_indexees(), dossier(), session(), test_autre_chambre_peut_chevaucher(), test_chevauchements_acceptes_sur_la_meme_chambre(), test_dates_de_sejour_invalides() (+15 more)

### Community 1 - "creer_produit"
Cohesion: 0.08
Nodes (46): lister_produits(), centimes(), Produit, badge(), _champ_prix(), _champ_tva(), _euros(), _libelle_taux() (+38 more)

### Community 2 - "User"
Cohesion: 0.11
Nodes (36): register_user(), User, _ouvrir(), test_aucun_type(), test_changer_la_periode(), test_date_manquante(), test_periode_invalide_conserve_le_tableau(), test_periode_par_defaut_et_types_en_colonnes() (+28 more)

### Community 3 - "auth.py"
Cohesion: 0.16
Nodes (9): authenticate(), hash_password(), login_user(), normalize_email(), verify_password(), session(), test_hash_password(), test_register_email_deja_utilise() (+1 more)

### Community 4 - "facture.py"
Cohesion: 0.09
Nodes (23): DocumentFacturation, lister_documents_facturation(), email_du_sejour(), lire_devis(), Devis, TypeDocument, _actions_document(), afficher_devis() (+15 more)

### Community 5 - "_vue"
Cohesion: 0.19
Nodes (17): appliquer_taxe_et_reglements(), calculer_totaux(), _contenu(), contenu_facture(), ht_depuis_ttc(), ligne_ttc(), LigneFacture, _lignes_sejour() (+9 more)

### Community 6 - "facturation.py"
Cohesion: 0.10
Nodes (38): _ajouter_details(), ApercuFacture, ApercuPerime, _chargement_facture(), _charger(), _code(), _composer(), contenu_apercu() (+30 more)

### Community 7 - "page"
Cohesion: 0.22
Nodes (12): lister_clients(), clients(), _afficher(), ajouter(), etat_vide(), nouvelle_reservation(), ouvrir_nouvelle_reservation(), page() (+4 more)

### Community 8 - "Émission de facture"
Cohesion: 0.18
Nodes (36): emettre_facture(), Facture, lire_facture(), lister_factures(), obtenir_facture_courante(), preparer_apercu(), ModeReglement, ajouter_reglement() (+28 more)

### Community 9 - "fiche_sejour"
Cohesion: 0.14
Nodes (36): _avec_tout(), fiche_sejour(), lister_reservations(), StatutReservation, annuler_reservation(), _comparable(), enregistrer_fiche(), FicheInvalide (+28 more)

### Community 10 - "test_reservations_internet.py"
Cohesion: 0.12
Nodes (18): _ClientWubook, _premiere_ligne(), _recuperer_plage(), _recuperer_tranche(), _resumer_erreur_wubook(), telecharger_reservations_wubook(), nettoyer_cache(), _payload_wubook() (+10 more)

### Community 11 - "Modèle ODT facture"
Cohesion: 0.10
Nodes (16): cellule(), champ(), construire_modele(), contenu_document(), directive_row(), ligne(), main(), p() (+8 more)

### Community 12 - "Import Wubook"
Cohesion: 0.10
Nodes (28): ChambreChambreVirtuelle, ChambreVirtuelle, TypeChambre, ImportWubookImpossible, mettre_a_jour_types_wubook(), _refuser_affectations_ambigues(), _valider_catalogue(), test_suppression_en_cascade_des_liaisons() (+20 more)

### Community 13 - "nuits"
Cohesion: 0.13
Nodes (24): montant_ligne(), montant_sejour(), nuits(), taxe_du_sejour(), taxe_sejour(), _ajuster_depart(), BrouillonLigne, _dialogue_ligne() (+16 more)

### Community 14 - "CatalogueInvalide"
Cohesion: 0.09
Nodes (56): ecran_parametres(), OccupationChambre, _carte_taxe(), _fait(), _faits_etablissement(), informations_hotel(), taxe_de_sejour(), attribuer_chambres_virtuelles() (+48 more)

### Community 15 - "facturation_odt.py"
Cohesion: 0.19
Nodes (18): libelle_taux(), _complements(), _contexte(), contexte_apercu(), contexte_devis(), contexte_facture(), ContexteFactureODT, _echeance() (+10 more)

### Community 16 - "NiceGUI – LLM Reference"
Cohesion: 0.07
Nodes (26): Anti-Patterns to Avoid, Architecture, Background Tasks (Async), Binding System, Blocking Code (`run.io_bound` / `run.cpu_bound`), Core Principles for AI Assistants, Data Display, Display Elements (+18 more)

### Community 17 - "layout.py"
Cohesion: 0.16
Nodes (27): logout_user(), _ajuster_affichage_menu(), _basculer_affichage_menu(), _basculer_reduction_menu(), _commande_affichage_menu(), _definir_etat_menu(), _entree_menu(), _entrees_donnees() (+19 more)

### Community 18 - "consultations.py"
Cohesion: 0.05
Nodes (57): Affichage, _bornes(), _chambre_dict(), charger_planning(), charger_resume(), _client_dict(), _detail_client(), _etat() (+49 more)

### Community 19 - "sauver_champs_modifies"
Cohesion: 0.23
Nodes (16): _champs(), actualiser_entete(), appliquer_changement_statut_global(), appliquer_client(), apres_facturation(), compter(), noter(), passage_selectionne() (+8 more)

### Community 20 - "ma_receptionniste/modes_paiement.py"
Cohesion: 0.19
Nodes (17): ModePaiement, definir_mode_paiement_actif(), enregistrer_mode_paiement(), _exiger_mode(), libelles_modes(), lister_modes_paiement(), ModePaiementInvalide, modes_en_session() (+9 more)

### Community 21 - "db.py"
Cohesion: 0.06
Nodes (60): Configuration, Données de démonstration, Démarrer avec Docker Compose, Développement, Import des types de chambres Wubook, Installation, Ma Réceptionniste, Prérequis pour une installation locale (+52 more)

### Community 22 - "_reservation"
Cohesion: 0.16
Nodes (15): _adresse_si_absente(), _chambre(), _existe(), _historique(), _id_type(), main(), _reception(), _reservation() (+7 more)

### Community 23 - "facturation_pdf.py"
Cohesion: 0.11
Nodes (19): chemin_modele(), convertir_pdf(), rendre_odt(), archiver_devis(), dossier_factures(), generer_pdf(), generer_pdf_apercu(), _noter_pdf() (+11 more)

### Community 24 - "_rangee_consommation"
Cohesion: 0.15
Nodes (23): _champ_date_sans_icone(), enregistrer(), _entier_positif(), _euros(), appliquer(), _prix_saisi(), _rangee_consommation(), actualiser_ligne() (+15 more)

### Community 25 - "ajouter_sejour"
Cohesion: 0.17
Nodes (23): ajouter_sejour(), deloger_sejours(), verifier_delogements(), _poser(), reception(), test_la_reprise_des_anciennes_dates_ne_les_compte_qu_une_fois(), test_le_changement_de_chambre_retrouve_les_dates_de_chaque_chambre(), test_le_yaml_suit_la_chambre_et_la_suppression_d_un_produit_non_recurrent() (+15 more)

### Community 26 - "matrice_disponibilites"
Cohesion: 0.12
Nodes (21): disponibilites_par_type(), matrice_disponibilites(), _charger_disponibilites(), disponibilites(), afficher(), actualiser_disponibilites(), ajouter_sejour(), catalogue() (+13 more)

### Community 27 - "creer_chambre"
Cohesion: 0.20
Nodes (25): creer_chambre(), creer_client(), test_le_compteur_reprend_le_maximum_apres_suppression_de_la_ligne(), test_prefill_nom(), _a_lien_detail(), _attendre_chambre(), _cellule_sejour(), _chambre_affichee() (+17 more)

### Community 28 - "format_euros"
Cohesion: 0.17
Nodes (22): format_euros(), EntreeCtrlZ, _montant(), actualiser_solde_reglement(), ajouter_un_reglement(), enregistrer_consommation(), enregistrer_reglement(), modifier_ligne_existante() (+14 more)

### Community 29 - "Reservation"
Cohesion: 0.39
Nodes (7): destinataire_de_sejour(), _destinataire_reservation(), DestinataireFacture, Reservation, facturer(), test_un_numero_deja_pose_n_est_pas_reutilise(), TODO

### Community 30 - "ma_receptionniste/evenements.py"
Cohesion: 0.08
Nodes (49): lister_chambres(), options_chambres(), options_types_chambre(), couleurs_importance_en_session(), creer_evenement(), _evenement_dict(), EvenementInvalide, evenements_visibles_en_session() (+41 more)

### Community 31 - "planning.py"
Cohesion: 0.08
Nodes (40): nom_planning(), repartir_sous_lignes(), formater_periode_incluse(), _bloc(), _couleurs_types(), _entete_jour(), _fenetre_autour(), _fond() (+32 more)

### Community 32 - "Exemple facture démo"
Cohesion: 0.19
Nodes (14): Aperçu de facture, Bandeau document non comptable, Blocs client et séjour, Palette violet olive lavande, Tableaux chambres et consommations, Conditions de règlement de l'exemple, Facture de démonstration, Hôtel Panorama (+6 more)

### Community 33 - "auth_pages.py"
Cohesion: 0.21
Nodes (11): EmailDejaUtilise, safe_redirect(), _carte(), _connecter(), _inscrire(), login(), connexion(), _ouvrir() (+3 more)

### Community 34 - "creer_reservation"
Cohesion: 0.19
Nodes (31): creer_reservation(), _champ(), _entrees_ctrl_z(), _ligne_consommation(), _ligne_reglement(), _ouvrir_session(), _reservation_de_la_capture(), test_ajouter_un_produit_utilise_une_unite_et_le_prix_du_catalogue() (+23 more)

### Community 35 - "_dialogues"
Cohesion: 0.28
Nodes (6): _dialogues(), _destinataire(), enregistrer(), vers_apercu(), _fermer_saisie(), _retour()

### Community 36 - "Contraintes NiceGUI"
Cohesion: 0.18
Nodes (8): NiceGUI, Fixture Screen, Fixture User, Layout, Démarrage, Pages, Test d'interface fiche, Thème

### Community 37 - "Contrat données facture"
Cohesion: 0.22
Nodes (11): Facturation, format_euros, Saisie journalisée, Taxe de séjour, Récapitulatif lavande, Solde de la facture de démonstration, Contrat de données de facture, Lignes de prestations (+3 more)

### Community 38 - "_monter_fiche"
Cohesion: 0.11
Nodes (38): chambres_du_sejour(), Totaux, bouton_devis(), _libelle_statut(), _lien_ajout(), _monter_fiche(), abandonner(), actions() (+30 more)

### Community 39 - "Config et secrets"
Cohesion: 0.18
Nodes (10): app.storage, storage_secret, Authentification, DATABASE_URL, Données de démonstration, HOST et PORT, Ma Réceptionniste, PUBLIC_ROUTES (+2 more)

### Community 40 - "Évolution du schéma"
Cohesion: 0.22
Nodes (8): ajouter_colonnes_manquantes, Alembic, anchorate, ColonneNonAjoutable, create_db_and_tables, Import des types de chambres Wubook, SQLModel, subroom

### Community 41 - "facturation_email.py"
Cohesion: 0.14
Nodes (11): BrouillonIndisponible, enregistrer_modele_email(), lire_modele_email(), ModeleEmail, ModeleEmailInvalide, preparer_brouillon(), ModeleEmailFacturation, creer_brouillon() (+3 more)

### Community 42 - "ma_receptionniste/reservations_internet.py"
Cohesion: 0.10
Nodes (40): ReservationInternetIgnoree, reservations_internet(), actualiser_liste(), changer_ignoree(), contenu(), gerer_action(), telecharger(), _texte_en_attente() (+32 more)

### Community 43 - "Template LibreOffice"
Cohesion: 0.25
Nodes (6): LibreOffice, facture_hotel.odt, ODTTemplate, python-odt-template, rendre_modele, Édition du template facture_odt

### Community 44 - "Async et pages UI"
Cohesion: 0.33
Nodes (3): background_tasks.create, run.cpu_bound, run.io_bound

### Community 45 - "Statuts de réservation"
Cohesion: 0.50
Nodes (5): Consultations, enregistrer_sejour, Reservation, Statut de groupe par chambre, StatutReservation

### Community 46 - "conftest.py"
Cohesion: 0.18
Nodes (4): base(), position_planning(), user(), importer()

### Community 47 - "test_produits_ui.py"
Cohesion: 0.67
Nodes (5): _champ(), _ouvrir(), test_creer_rechercher_modifier_et_desactiver_un_produit(), test_la_case_recurrent_est_enregistree(), test_le_menu_ouvre_la_page_produits()

### Community 48 - "consommation_recurrente.py"
Cohesion: 0.11
Nodes (26): _canonique(), _canonique_consommation(), _canonique_suivi(), _champ(), cle_chambre(), _comme_date(), _comme_nombre(), ecrire() (+18 more)

### Community 52 - "receptionniste"
Cohesion: 0.14
Nodes (13): create_host_path, build, environment, init, ports, restart, volumes, services (+5 more)

### Community 53 - "test_facture_ui.py"
Cohesion: 0.30
Nodes (11): _attendre_apercu(), _champ(), _HorlogeDevis, _identite(), _ouvrir(), _sejour(), test_apercu_bloque_sans_mentions(), test_apercu_puis_enregistrement() (+3 more)

### Community 54 - "WuBook Wired — champs d'une réservation (fetch_booking / fetch_bookings)"
Cohesion: 0.17
Nodes (11): fetch_bookings(), 1. Identifiants & statut, 2. Dates, 3. Canal & origine, 4. Client, 5. Chambres & prix, 5b. Détails Booking.com (booked_rooms[].ancillary et roomdays[].ancillary), 5c. Détails Expedia (+3 more)

### Community 55 - "ma_receptionniste/__init__.py"
Cohesion: 0.22
Nodes (4): AuthMiddleware, current_user(), main(), appliquer_theme()

### Community 56 - "test_models.py"
Cohesion: 0.20
Nodes (5): base_relations(), test_creer_client(), test_liaison_unique_et_cles_etrangeres_actives(), test_relations_chambres_virtuelles_dans_les_deux_sens(), test_reservation_rcode_nullable_et_unique()

### Community 58 - "models.py"
Cohesion: 0.11
Nodes (22): Chambre, CompteurFacture, EvenementChambre, Sejour, appliquer_delogements(), chambre_libre(), ChangementChambre, _en_changement() (+14 more)

### Community 59 - "parametres.py"
Cohesion: 0.08
Nodes (41): _avec_choix(), _champ_prix(), _champ_raccourci(), _conserver(), _lien(), _options_occupations(), _options_types(), _options_virtuelles() (+33 more)

### Community 60 - "Mental Models — The "Why" Behind NiceGUI"
Cohesion: 0.18
Nodes (11): 10. Why `response_timeout` matters for `@ui.page`, 1. There is no virtual DOM — understand what "rebuilding" costs, 2. Module-level state is shared across ALL users, 3. `@ui.page` creates a new Python scope per visitor — but only once per page load, 4. The slot stack — why context managers place elements automatically, 5. The binding system is push-and-pull, 6. Why Python-first is a hard rule, not just style, 7. Async in NiceGUI: the event loop is shared (+3 more)

### Community 61 - "Element Reference"
Cohesion: 0.22
Nodes (9): Advanced / Specialized, Data & Charts, Element Reference, Global Functions, Input, Layout & Structure, Navigation, Overlay & Feedback (+1 more)

### Community 63 - "Styling API"
Cohesion: 0.29
Nodes (7): `.classes(add, *, remove, toggle, replace)`, Color values, Custom colors, `.props(add, *, remove)`, `.style(add, *, remove, replace)`, Styling API, `ui.query(selector)`

### Community 64 - "Common Patterns"
Cohesion: 0.33
Nodes (6): Async data loading, Bind label to slider value, Card grid layout, Common Patterns, Dynamic list, Reactive form with validation

### Community 65 - "test_consommation_recurrente_ui.py"
Cohesion: 0.44
Nodes (10): _attendre_historique(), _champ(), _ouvrir(), _poser(), _sejour(), test_la_colonne_du_jour_est_surlignee(), test_le_suivi_depuis_les_consommations_conserve_les_dates_par_chambre(), test_les_lignes_se_cumulent_et_le_total_suit_la_quantite_et_la_suppression() (+2 more)

### Community 67 - "saisie.py"
Cohesion: 0.11
Nodes (28): SuiviConsommations, get_session(), Consommation, ajouter_consommation(), ajouter_note(), _ajouter_sejour_en_session(), _charger_suivi(), _client_passage() (+20 more)

### Community 68 - "Modèle de facture hôtel"
Cohesion: 0.40
Nodes (4): Contrat de données, Modifier le modèle, Modèle de facture hôtel, Utilisation autonome

### Community 69 - "Coding Standards"
Cohesion: 0.50
Nodes (4): Async Rules, Coding Standards, Fluent Interface Formatting, Python Style

### Community 73 - "IdentiteFacturation"
Cohesion: 0.19
Nodes (21): _assurer_identite(), _copier_identite(), enregistrer_identite(), _identite_de_session(), identite_vide(), IdentiteFacturation, _lignes_hotel(), lire_identite() (+13 more)

### Community 76 - "fiche.py"
Cohesion: 0.08
Nodes (34): _barre_saisie(), _cellule_saisie(), _champ_date(), _champ_euros(), _confirmation(), _entete(), _entete_date_recurrente(), EnteteFiche (+26 more)

## Ambiguous Edges - Review These
- `Bandeau document non comptable` → `Démonstration non émise`  [AMBIGUOUS]
  templates/factures/README.md · relation: conceptually_related_to

## Knowledge Gaps
- **11 isolated node(s):** `ma-receptionniste`, `Conditions de règlement de l'exemple`, `Fixture Screen`, `Layout`, `Règlements et acomptes` (+6 more)
  These have ≤1 connection - possible missing edges or undocumented components. (Counts symbols only; 344 node(s) total have ≤1 connection when file, concept and rationale nodes are included.)
- **8 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `User` connect `User` to `Disponibilités par type`, `test_consommation_recurrente_ui.py`, `creer_reservation`, `auth.py`, `creer_produit`, `Émission de facture`, `fiche_sejour`, `test_produits_ui.py`, `NiceGUI – LLM Reference`, `db.py`, `_reservation`, `ma_receptionniste/__init__.py`, `test_facture_ui.py`, `ajouter_sejour`, `models.py`, `creer_chambre`?**
  _High betweenness centrality (0.091) - this node is a cross-community bridge._
- **Are the 15 inferred relationships involving `User` (e.g. with `Testing` and `Développement`) actually correct?**
  _`User` has 15 INFERRED edges - model-reasoned connections that need verification._
- **What connects `ma-receptionniste`, `Conditions de règlement de l'exemple`, `Fixture Screen` to the rest of the system?**
  _11 weakly-connected nodes found - possible documentation gaps or missing edges._
- **Should `creer_produit` be split into smaller, more focused modules?**
  _Cohesion score 0.08416130917592052 - nodes in this community are weakly interconnected._
- **Why does `get_session()` connect `saisie.py` to `creer_produit`, `User`, `auth.py`, `facture.py`, `facturation.py`, `page`, `Émission de facture`, `fiche_sejour`, `Import Wubook`, `CatalogueInvalide`, `consultations.py`, `ma_receptionniste/modes_paiement.py`, `db.py`, `_reservation`, `facturation_pdf.py`, `ajouter_sejour`, `matrice_disponibilites`, `creer_chambre`, `Reservation`, `ma_receptionniste/evenements.py`, `auth_pages.py`, `creer_reservation`, `_monter_fiche`, `facturation_email.py`, `ma_receptionniste/reservations_internet.py`, `test_produits_ui.py`, `consommation_recurrente.py`, `test_facture_ui.py`, `ma_receptionniste/__init__.py`, `models.py`, `parametres.py`, `test_consommation_recurrente_ui.py`, `IdentiteFacturation`?**
  _High betweenness centrality (0.089) - this node is a cross-community bridge._
- **Are the 22 inferred relationships involving `_monter_fiche()` (e.g. with `NoteIllisible` and `lister_produits()`) actually correct?**
  _`_monter_fiche()` has 22 INFERRED edges - model-reasoned connections that need verification._

### Low-confidence Hints
_AMBIGUOUS edges — the extractor was unsure. Verify before acting on these._

- **What is the exact relationship between `Bandeau document non comptable` and `Démonstration non émise`?**
  _Edge tagged AMBIGUOUS (relation: conceptually_related_to) - confidence is low._