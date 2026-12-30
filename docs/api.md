# API REST v1 — Ma Réceptionniste

**Ma Réceptionniste** expose une API REST JSON multi-tenant sous `/api/v1`, entièrement paramétrable par l’administrateur de chaque établissement.

> **Hors périmètre :** cette version fournit exclusivement une API REST entrante (aucun webhook sortant).

---

## 1. Vue d’ensemble & documentation interactive

| Ressource | Chemin | Rôle |
| --- | --- | --- |
| Base API | `/api/v1` | Préfixe de tous les endpoints REST |
| Documentation Swagger UI | `/api/v1/docs` | Explorateur interactif OpenAPI |
| Documentation ReDoc | `/api/v1/redoc` | Référence structurée lisible en ligne |
| Schéma OpenAPI 3 JSON | `/api/v1/openapi.json` | Spécification machine (génération de clients, Postman, Insomnia) |
| Administration par hôtel | `/parametres/api` | Interface réservée aux administrateurs actifs de l’établissement |

Chaque requête authentifiée s’exécute dans le contexte strict de l’établissement propriétaire de la clé API sous **PostgreSQL Row-Level Security (RLS)** : aucune clé d’un hôtel A ne peut consulter ni modifier les données d’un hôtel B (`404`).

---

## 2. Paramétrage par l’administrateur (`/parametres/api`)

L’accès à l’API est **désactivé par défaut** sur chaque nouvel établissement (`hotel.api_active = false`).

Depuis l’entrée **API** (`/parametres/api`) en bas du menu latéral, un administrateur actif de l’établissement peut :

1. **Activer ou désactiver globalement l’API de l’hôtel** : la désactivation bloque immédiatement toutes les clés de l’établissement (`403 api_desactivee`) sans les révoquer.
2. **Créer plusieurs clés API indépendantes** (p. ex. une pour le PMS, une pour la comptabilité, une pour un automate ménage), avec :
   - un **nom** et une **description** ;
   - des **scopes granulaires** (ou l’un des 5 préréglages prêts à l’emploi) ;
   - une **date d’expiration optionnelle** (`expire_le`) ;
   - l’option **Clé anonymisée** pour les bots marketing : la clé ne voit aucun nom de client (voir ci-dessous).
3. **Copier le secret généré une seule fois** : le secret complet n’est affiché qu’à la création et lors d’une régénération. Seul le hachage SHA-256 et le préfixe masqué (`mr_…_<id_public_8hex>`) sont conservés en base.
4. **Gérer le cycle de vie d’une clé** :
   - modifier son nom, sa description, ses scopes ou son expiration ;
   - **suspendre / réactiver** temporairement une clé ;
   - **régénérer** son secret (invalide immédiatement l’ancien) ;
   - **révoquer** définitivement une clé (opération irréversible).
5. **Confirmer chaque action sensible** par son mot de passe administrateur complet.
6. **Consulter le journal d’activité (`journal_api`)** : filtrable par clé et par statut HTTP (`2xx`, `4xx`, `5xx`), affichant date, méthode, chemin, statut HTTP, durée (ms), IP client et code d’erreur éventuel.

### Clés anonymisées (bots marketing)

Une clé cochée **anonymisée** (`cle_api.anonymisee`, exposé par `/moi` dans `cle.anonymisee`) reste limitée par ses scopes et, en plus, n’accède qu’aux routes qui n’exposent aucune donnée personnelle :

- `GET /reservations` : le champ `client` vaut `null`, le filtre `client_id` est refusé et `sejours` ne contient aucun nom ;
- `GET /encaissements`, `GET /dashboard/pilotage`, `GET /dashboard/petits-dejeuners` ;
- `GET /hotel`, la structure des chambres (`/chambres`, `/types-chambre`, `/chambres-virtuelles`, `/occupations`), les lectures de tarifs (`GET /tarifs/*`) et les catalogues (`/produits`, `/taxes-sejour`, `/etiquettes`, `/modes-paiement`).

Toute autre route (fiche d’une réservation, clients, dashboard d’exploitation, écritures…) répond `403 cle_anonymisee`.

### Traçabilité dans l’historique métier

Chaque action d’écriture effectuée via l’API (création/modification de réservation, séjour, consommation, règlement, annulation, facture, note, etc.) alimente automatiquement `Historique` avec `cle_api_id` et `auteur_api`, et s’affiche dans l’interface sous la forme **`API · <nom_de_la_cle>`** (sur la fiche séjour et dans l’activité récente du tableau de bord).

---

## 3. Authentification, scopes & préréglages

### Format du jeton & en-tête HTTP

Toutes les routes métier exigent un jeton Bearer :

```http
Authorization: Bearer mr_<hotel_uuid_32hex>_<id_public_8hex>_<secret>
```

- Format validé par `authentifier_jeton_api` : préfixe `mr_`, UUID de l’hôtel sur 32 caractères hexadécimaux, identifiant public de clé sur 8 caractères hexadécimaux, puis secret URL-safe (32 à 128 caractères).
- Les réponses API hors documentation incluent `Cache-Control: no-store`.

### Les 26 scopes granulaires (`ScopeApi`)

| Domaine | Scope | Accès autorisé |
| --- | --- | --- |
| Établissement & réglages | `hotel:read` | Fiche hôtel, identité de facturation, réglages planning, couleurs d’importance |
| Établissement & réglages | `hotel:write` | Mise à jour de l’identité de facturation, réglages planning et couleurs |
| Chambres & ménage | `chambres:read` | Chambres physiques, types de chambres, chambres virtuelles et occupations |
| Chambres & ménage | `chambres:write` | Création/modification de chambres, état ménage, ordre, types, virtuelles, occupations |
| Disponibilités & planning | `disponibilites:read` | Matrice de disponibilités, grille planning, résumé du jour (`/resume-jour`) |
| Tarifs | `tarifs:read` | Chambres tarifaires, plans, grille des prix et état de la synchronisation WuBook |
| Tarifs | `tarifs:write` | Modification des prix (cellules ou plages) et lecture depuis WuBook |
| Clients | `clients:read` | Liste, recherche et fiche client |
| Clients | `clients:write` | Création et modification partielle de fiches clients |
| Réservations & séjours | `reservations:read` | Liste et détail complet des réservations, file d’attente WuBook (Réservations Internet) et consolidation par date |
| Réservations & séjours | `reservations:write` | Réservations, séjours, check-in, délogement, notes, consommations, étiquettes, taxes du séjour |
| Règlements | `reglements:read` | Consultation des règlements d’une réservation |
| Règlements | `reglements:write` | Ajout, modification et suppression de règlements non facturés |
| Paiements en ligne | `paiements:read` | Prestataires actifs (sans secret), liens de paiement et QR codes SVG |
| Paiements en ligne | `paiements:write` | Liens, envois par e-mail, annulation, capture/libération et propositions de remboursement |
| Facturation & devis | `factures:read` | Éléments facturables, aperçu, lecture de factures/avoirs/devis et téléchargement PDF |
| Facturation & devis | `factures:write` | Émission de factures et d’avoirs, archivage de devis |
| Événements & blocages | `evenements:read` | Consultation et filtrage des événements et blocages du planning |
| Événements & blocages | `evenements:write` | Création, modification et suppression d’événements et blocages |
| Catalogue produits | `produits:read` | Consultation du catalogue produits |
| Catalogue produits | `produits:write` | Création, modification et activation/désactivation de produits |
| Taxes de séjour | `taxes_sejour:read` | Règles de taxes de séjour et estimation |
| Taxes de séjour | `taxes_sejour:write` | Création, modification, activation et suppression de règles de taxes de séjour |
| Étiquettes & modes de paiement | `referentiels:read` | Consultation des étiquettes et des modes de paiement |
| Étiquettes & modes de paiement | `referentiels:write` | Gestion des étiquettes et des modes de paiement |
| Tableaux de bord | `dashboard:read` | Dashboards d’exploitation et de pilotage |

> `GET /api/v1/moi` ne requiert aucun scope particulier (toute clé active sur un hôtel dont l’API est active peut s’identifier).

### Préréglages disponibles dans l’interface

| Préréglage | Scopes inclus |
| --- | --- |
| `lecture_seule` (« Lecture seule ») | Tous les scopes `*:read` (13 scopes) |
| `reception` (« Réception / Opérations ») | `hotel:read`, `chambres:read`, `chambres:write`, `disponibilites:read`, `clients:read`, `clients:write`, `reservations:read`, `reservations:write`, `reglements:read`, `reglements:write`, `paiements:read`, `paiements:write`, `factures:read`, `evenements:read`, `produits:read`, `taxes_sejour:read`, `referentiels:read` |
| `menage` (« Ménage / Gouvernante ») | `chambres:read`, `chambres:write`, `disponibilites:read`, `reservations:read` |
| `comptabilite` (« Comptabilité / Facturation ») | `hotel:read`, `clients:read`, `reservations:read`, `reglements:read`, `reglements:write`, `paiements:read`, `factures:read`, `factures:write`, `produits:read`, `taxes_sejour:read`, `referentiels:read`, `dashboard:read` |
| `complet` (« Accès complet ») | Les 26 scopes en lecture et écriture |

---

## 4. Conventions

### Montants & taux de TVA
- Tous les montants opérationnels sont exprimés en **centimes entiers** (`prix_nuit_centimes`, `montant_total_centimes`, `prix_unitaire_centimes`, `montant_centimes`, `capital_centimes`, `taxe_sejour_centimes`). Exemple : `12550` = `125,50 €`.
- **Exception catalogue structure** : sur `POST/PUT /types-chambre` et `POST/PUT /chambres-virtuelles`, `prix_defaut`, `prix_mini` et `prix_maxi` sont des **flottants en euros** (p. ex. `95.0`).
- Les taux de TVA sont exprimés en **pour-mille entiers** (`100` = 10 %, `55` = 5,5 %, `200` = 20 %).

### Dates & intervalles
- Format ISO 8601 : `YYYY-MM-DD` (dates) et ISO 8601 UTC (horodatages).
- **Intervalles semi-ouverts `[date_debut, date_fin)`** (`date_fin` exclue / date de départ) : utilisés pour les séjours, `/disponibilites`, `/planning` et `/taxes-sejour/estimation`. La fenêtre de `/disponibilites` et `/planning` est limitée à **366 jours**.
- **Bornes inclusives** : utilisées pour `date_debut` / `date_fin` des événements et `date_debut_validite` / `date_fin_validite` des taxes de séjour.

### Identifiants & énumérations
- **UUID** : identifiants des établissements, des clés API, des réservations (`reservation_uuid`), des liens de paiement (`lien_uuid`), des factures/avoirs (`facture_uuid`) et des devis (`devis_uuid`).
- **Entiers** : identifiants des chambres (`chambre_id`), types (`type_id`), chambres virtuelles (`virtuelle_id`), occupations (`occupation_id`), clients (`client_id`), séjours (`sejour_id`), consommations (`consommation_id`), règlements (`reglement_id`), lignes de taxe (`ligne_id`), produits (`produit_id`), taxes (`taxe_id`), étiquettes (`etiquette_id`) et événements (`evenement_id`).
- **Codes chaînes** : `modes-paiement` (`especes`, `carte`, `virement`, `cheque`, `ota`, ou code généré) et `couleurs-importance` (`bloquant`, `attention`, `informative`).

Principales valeurs d’énumérations :
- `EtatChambre` : `pret`, `non_pret`
- `NatureHebergement` : `chambre`, `appartement`, `lit`, `unite`, `bungalow`, `tente`, `villa`, `chalet`, `camping_car`
- `StatutReservation` : `option_devis`, `confirmee`, `en_cours`, `parti`, `annulee`, `no_show`
- `StatutReservationInternet` : `nouvelle`, `modification`, `annulation`
- `StatutFileReservationInternet` : `en_attente`, `ignoree`, `traitee`
- `StatutRapprochementWubook` : `absente_pms`, `integree`, `modification_sur_dossier_pms`, `a_annuler_dans_pms`, `annulation_signalee_pms`, `annulation_ignoree_pms`, `annulee_dans_pms`
- `ImportanceEvenement` : `bloquant`, `attention`, `informative`
- `ModeCalculTaxeSejour` : `par_adulte_et_nuit`, `par_personne_et_nuit`, `forfait_sejour`
- `StatutCollecteTaxe` : `a_collecter`, `collectee_ota`, `exoneree`
- `FormeJuridique` : `ei`, `eurl`, `sarl`, `sasu`, `sas`, `sa`, `sci`, `association`, `autre`
- `RegimeTVA` : `assujetti`, `franchise`, `exonere`
- `TypeDestinataire` : `particulier`, `professionnel`
- `TypeDocument` : `Devis`, `Facture`, `Avoir`
- `PeriodePilotage` : `mois_en_cours`, `mois_precedent`, `7_derniers_jours`, `30_derniers_jours`, `30_prochains_jours`, `annee_en_cours`

### Pagination
Les endpoints de liste paginés acceptent `limit` (`1` à `200`, défaut `50`) et `offset` (`>= 0`, défaut `0`) et renvoient :

```json
{
  "items": [],
  "total": 0,
  "limit": 50,
  "offset": 0
}
```

### Limitation de débit & protection brute-force
- **Quota par clé** : `API_RATE_LIMIT_PAR_MINUTE` requêtes par minute (défaut `120`), calculé par fenêtre glissante/Redis avec fallback mémoire.
- Chaque clé autorise par défaut **2 appels simultanés** sur l’ensemble des routes. Le serveur refuse les appels supplémentaires avec HTTP 429. Attendez le délai indiqué par `Retry-After` avant de réessayer. Réglez la limite avec `API_MAX_REQUETES_SIMULTANEES` (minimum 1). Redis partage les places entre les instances. Sans Redis, la limite s’applique par processus. Une place est libérée en fin de requête et expire dans Redis après 10 minutes.
- **En-têtes retournés** : `X-RateLimit-Limit`, `X-RateLimit-Remaining`, `X-RateLimit-Reset` (epoch UNIX en secondes). En cas de dépassement (`429`), l’en-tête `Retry-After` précise le délai d’attente en secondes.
- **Anti-brute-force IP** : après **20 échecs d’authentification** sur une même IP, les appels suivants sont rejetés avec `429 trop_de_tentatives` pendant **5 minutes** (`Retry-After: 300`).

### Validation stricte & idempotence
- Tous les schémas d’entrée héritent de `ConfigDict(extra="forbid")` : tout champ inconnu renvoie `422 validation_invalide`.
- Les endpoints `POST /api/v1/reservations/{reservation_uuid}/factures` et `POST /api/v1/factures/{facture_uuid}/avoir` requièrent un **UUID v4** passé dans l’en-tête HTTP `Idempotency-Key` (ou dans le champ JSON `cle_idempotence` ; s’ils sont tous deux fournis, ils doivent être identiques).
  - Un rejeu exact avec la même clé sur la même réservation/facture renvoie la facture ou l’avoir déjà créé (`201`).
  - La réutilisation de la même clé pour un autre document renvoie `409 cle_idempotence_conflit`.

---

## 5. Format des erreurs & codes

Toutes les erreurs applicatives renvoient un JSON structuré :

```json
{
  "detail": "Message explicite en français.",
  "code": "identifiant_machine"
}
```

En cas d’erreur de validation Pydantic/FastAPI (`422`), le champ additionnel `"erreurs"` liste les champs en échec.

| HTTP | Code (`code`) | Signification |
| --- | --- | --- |
| `400` | `periode_invalide` | `date_fin <= date_debut` |
| `400` | `periode_trop_longue` | Fenêtre > `366` jours sur `/disponibilites` ou `/planning` |
| `400` | `cle_idempotence_requise` | `Idempotency-Key` et `cle_idempotence` tous deux absents |
| `400` | `cle_idempotence_incoherente` | `Idempotency-Key` et `cle_idempotence` différents |
| `400` | `cle_idempotence_invalide` | La clé d’idempotence n’est pas un UUID valide |
| `400` / `404` / `409` | `sejour_invalide` / `conflit_sejour` | Date incohérente, chambre indisponible/bloquée, séjour introuvable |
| `400` / `404` / `409` | `fiche_invalide`, `catalogue_invalide`, `produit_invalide`, `reglement_invalide`, `evenement_invalide`, `etiquette_invalide`, `taxe_sejour_invalide`, `mode_paiement_invalide` | Règle métier non satisfaite sur le domaine correspondant |
| `400` / `404` / `409` | `tarif_invalide` | Règle tarifaire non satisfaite (plan virtuel/intensif, chambre ancrée, doublon, prix hors limites ou ressource introuvable) |
| `409` | `differences_perimees` | Les écarts tarifaires avec WuBook ont changé entre la lecture et l’action demandée |
| `400` / `409` / `502` | `synchronisation_tarifs_impossible` | Échange WuBook tarifs refusé, désactivé, déjà en cours ou impossible |
| `400` / `404` / `409` | `paiement_invalide`, `configuration_paiement_invalide`, `email_invalide` | Règle métier de paiement en ligne ou d’envoi d’e-mail non satisfaite |
| `401` | `authentification_requise` | En-tête `Authorization: Bearer ...` absent ou mal formé (`WWW-Authenticate: Bearer`) |
| `401` | `cle_api_invalide` | Clé inconnue, suspendue, expirée ou révoquée (`WWW-Authenticate: Bearer`) |
| `403` | `api_desactivee` | L’API est désactivée pour l’établissement |
| `403` | `scope_insuffisant` | Le scope requis n’est pas accordé à cette clé |
| `403` | `cle_anonymisee` | Route nominative refusée à une clé anonymisée |
| `403` | `acces_refuse` | Opération réservée à l’administrateur actif de l’établissement |
| `404` | `introuvable` | Ressource absente ou appartenant à un autre hôtel / une autre réservation |
| `409` | `cle_idempotence_conflit` | Clé d’idempotence déjà utilisée pour un autre document |
| `409` | `apercu_perime` | L’état du séjour a changé entre l’aperçu et l’émission |
| `409` | `remplacement_interdit` | La facture ciblée ne peut plus être remplacée |
| `404` / `409` | `facturation_impossible` | Aucun élément facturable, facture déjà annulée, date incohérente, etc. |
| `422` | `validation_invalide` | Schéma JSON ou type de paramètre invalide (inclut `"erreurs"`) |
| `422` | `mentions_manquantes` | Identité de facturation de l’hôtel incomplète |
| `429` | `limite_requetes_atteinte` | Quota par minute dépassé sur la clé API (voir `Retry-After`) |
| `429` | `trop_de_requetes_simultanees` | La clé utilise déjà toutes ses places (voir `Retry-After`) |
| `429` | `trop_de_tentatives` | IP temporairement bloquée après 20 échecs d’authentification (5 min) |
| `500` | `erreur_interne` | Erreur interne inattendue |
| `404` / `409` / `502` | `operation_psp_impossible`, `connexion_psp_impossible`, `envoi_email_impossible` | Erreur de communication ou refus du prestataire de paiement / serveur e-mail |
| `503` | `messagerie_indisponible` | Aucun compte e-mail actif (ou destinataire staging absent) pour envoyer le lien |
| `503` | `pdf_indisponible` | Service de conversion PDF (LibreOffice / Gotenberg) indisponible |

---

## 6. Scénario `curl` de bout en bout

```bash
export BASE="http://127.0.0.1:8080/api/v1"
export TOKEN="mr_0123456789abcdef0123456789abcdef_a1b2c3d4_secret"
export AUTH="Authorization: Bearer ${TOKEN}"

# 1. Vérifier l'identité de l'hôtel et de la clé
curl -sS -H "$AUTH" "$BASE/moi"

# 2. Consulter les disponibilités
curl -sS -H "$AUTH" "$BASE/disponibilites?date_debut=2026-12-20&date_fin=2026-12-22"

# 3. Créer un client
CLIENT_ID=$(curl -sS -X POST -H "$AUTH" -H "Content-Type: application/json" \
  -d '{"nom":"DUPONT Claire","email":"claire@example.com","adresse":"12 rue du Port\n29200 Brest"}' \
  "$BASE/clients" | jq -r '.id')

# 4. Créer atomiquement une réservation avec un séjour
RESA_UUID=$(curl -sS -X POST -H "$AUTH" -H "Content-Type: application/json" \
  -d "{\"client_id\":$CLIENT_ID,\"partenaire\":\"Direct\",\"nom_occupant\":\"Claire Dupont\",\"sejours\":[{\"chambre_id\":1,\"date_debut\":\"2026-12-20\",\"date_fin\":\"2026-12-22\",\"adultes\":2,\"prix_nuit_centimes\":9500}]}" \
  "$BASE/reservations" | jq -r '.uuid')

# 5. Enregistrer un règlement de 100,00 € par carte
curl -sS -X POST -H "$AUTH" -H "Content-Type: application/json" \
  -d '{"mode":"carte","montant_centimes":10000}' \
  "$BASE/reservations/$RESA_UUID/reglements"

# 6. Aperçu puis émission idempotente de la facture + téléchargement PDF
curl -sS -X POST -H "$AUTH" "$BASE/reservations/$RESA_UUID/factures/apercu"

IDEM=$(uuidgen)
FAC_UUID=$(curl -sS -X POST -H "$AUTH" -H "Idempotency-Key: $IDEM" \
  "$BASE/reservations/$RESA_UUID/factures" | jq -r '.uuid')

curl -sS -H "$AUTH" "$BASE/factures/$FAC_UUID/pdf" -o "facture-$FAC_UUID.pdf"

# 7. Annuler la facture par un avoir (avec sa propre clé d'idempotence)
curl -sS -X POST -H "$AUTH" -H "Idempotency-Key: $(uuidgen)" \
  "$BASE/factures/$FAC_UUID/avoir"
```

---

## 7. Référence complète des endpoints (122 opérations)

### Système & Hôtel

| Méthode | Chemin | Scope requis | Description |
| --- | --- | --- | --- |
| `GET` | `/api/v1/moi` | Clé active | Identité de l’hôtel et métadonnées de la clé utilisée |
| `GET` | `/api/v1/hotel` | `hotel:read` | Fiche établissement (`uuid`, `slug`, `nom`, `timezone`, `devise`, `taxe_sejour_centimes`) |
| `GET` | `/api/v1/hotel/identite-facturation` | `hotel:read` | Identité juridique et mentions légales de facturation |
| `PUT` | `/api/v1/hotel/identite-facturation` | `hotel:write` | Met à jour l’identité juridique et mentions légales de facturation |
| `GET` | `/api/v1/hotel/reglages-planning` | `hotel:read` | Réglages d’affichage du planning |
| `PUT` | `/api/v1/hotel/reglages-planning` | `hotel:write` | Enregistre les réglages d’affichage du planning |
| `GET` | `/api/v1/hotel/couleurs-importance` | `hotel:read` | Couleurs et libellés des niveaux d’importance des événements |
| `PUT` | `/api/v1/hotel/couleurs-importance/{code}` | `hotel:write` | Met à jour la couleur (et libellé optionnel) pour `bloquant`, `attention` ou `informative` |

### Chambres & Structure

| Méthode | Chemin | Scope requis | Description |
| --- | --- | --- | --- |
| `GET` | `/api/v1/chambres` | `chambres:read` | Liste paginée des chambres (filtres `etage`, `type_chambre_id`, `etat`, `limit`, `offset`) |
| `POST` | `/api/v1/chambres` | `chambres:write` | Crée une chambre physique |
| `GET` | `/api/v1/chambres/{chambre_id}` | `chambres:read` | Détail d’une chambre physique |
| `PATCH` | `/api/v1/chambres/{chambre_id}` | `chambres:write` | Modifie partiellement étage, type, occupation, virtuelles, `non_vendable` (exclut la chambre des statistiques, des disponibilités et des envois WuBook) ou état ménage |
| `PATCH` | `/api/v1/chambres/{chambre_id}/etat` | `chambres:write` | Change l’état ménage (`pret` / `non_pret`) |
| `PUT` | `/api/v1/chambres/ordre` | `chambres:write` | Réordonne toutes les chambres physiques (`ordre: [id, ...]`) |
| `GET` | `/api/v1/types-chambre` | `chambres:read` | Liste les types de chambres (options, `a_supprimer`, `photos`) et leurs chambres virtuelles |
| `POST` | `/api/v1/types-chambre` | `chambres:write` | Crée un type de chambre (`prix_defaut`, `prix_mini`, `prix_maxi` en euros) |
| `GET` | `/api/v1/types-chambre/photos/{photo_uuid}` | `chambres:read` | Télécharge le contenu binaire d’une photo d’un type de chambre (`image/jpeg`, `image/png` ou `image/webp`) |
| `POST` | `/api/v1/types-chambre/wubook/lire` | `chambres:write` | Relit les types et les chambres virtuelles sur WuBook sans écraser les valeurs locales |
| `PUT` | `/api/v1/types-chambre/{type_id}` | `chambres:write` | Met à jour un type de chambre |
| `DELETE` | `/api/v1/types-chambre/{type_id}` | `chambres:write` | Supprime un type de chambre (`204`) ; marqué « à supprimer » si connu de WuBook |
| `GET` | `/api/v1/chambres-virtuelles` | `chambres:read` | Liste les chambres virtuelles (options et état `a_supprimer`) |
| `POST` | `/api/v1/chambres-virtuelles` | `chambres:write` | Crée une chambre virtuelle rattachée à un type |
| `PUT` | `/api/v1/chambres-virtuelles/{virtuelle_id}` | `chambres:write` | Met à jour une chambre virtuelle |
| `DELETE` | `/api/v1/chambres-virtuelles/{virtuelle_id}` | `chambres:write` | Supprime une chambre virtuelle (`204`) ; marquée « à supprimer » si connue de WuBook |
| `GET` | `/api/v1/occupations` | `chambres:read` | Liste les occupations (capacité et type de lits) |
| `POST` | `/api/v1/occupations` | `chambres:write` | Crée une occupation (`nombre_personnes >= 1`, `type_lits`) |
| `PUT` | `/api/v1/occupations/{occupation_id}` | `chambres:write` | Met à jour une occupation |
| `DELETE` | `/api/v1/occupations/{occupation_id}` | `chambres:write` | Supprime une occupation (`204`) |

Les types de chambres acceptent les champs facultatifs `capacite` (nombre maximal de personnes, enfants compris), `prix_maxi` (`prix_mini` et `prix_maxi` à `0` signifient aucun) et `nature` (`chambre`, `appartement`, `lit`, `unite`, `bungalow`, `tente`, `villa`, `chalet`, `camping_car`). Les chambres virtuelles acceptent les champs facultatifs `nom`, `capacite`, `enfants`, `baisse_disponibilite` (chambres retirées de la disponibilité du type), `prix_maxi` et `channel_manager_uniquement`. Lors d’un `PUT`, un nouveau champ absent de la requête garde sa valeur actuelle. Aucune de ces routes n’envoie de données vers WuBook : l’envoi, le choix des différences, l’annulation d’une suppression et l’ajout de photos restent réservés à l’écran.

### Disponibilités & Planning

| Méthode | Chemin | Scope requis | Description |
| --- | --- | --- | --- |
| `GET` | `/api/v1/disponibilites` | `disponibilites:read` | Matrice par chambre et par type sur `[date_debut, date_fin)` (max 366 jours) |
| `GET` | `/api/v1/planning` | `disponibilites:read` | Grille complète du planning (chambres, séjours, événements, couleurs) |
| `GET` | `/api/v1/resume-jour` | `disponibilites:read` | Compteurs du jour (`arrivees`, `departs`, `en_maison`, `chambres_non_pretes`) |

### Tarifs

| Méthode | Chemin | Scope requis | Description |
| --- | --- | --- | --- |
| `GET` | `/api/v1/tarifs/chambres` | `tarifs:read` | Liste les chambres réelles et virtuelles utilisées dans la grille des tarifs |
| `GET` | `/api/v1/tarifs/plans` | `tarifs:read` | Liste les plans tarifaires, la période gérée et la date de dernière lecture WuBook |
| `GET` | `/api/v1/tarifs/plans/{plan_id}/prix` | `tarifs:read` | Grille des prix par jour et par chambre (`du`, `au`, `chambre_ids`, max 366 jours inclusifs) |
| `PUT` | `/api/v1/tarifs/plans/{plan_id}/prix` | `tarifs:write` | Met à jour des prix cellule par cellule et planifie l’envoi asynchrone vers WuBook |
| `PATCH` | `/api/v1/tarifs/plans/{plan_id}/prix/plage` | `tarifs:write` | Applique un prix ou une variation sur une plage de dates et planifie l’envoi asynchrone vers WuBook |
| `GET` | `/api/v1/tarifs/sync-wubook` | `tarifs:read` | État de la file asynchrone et compteurs d’écarts tarifs avec WuBook |
| `POST` | `/api/v1/tarifs/wubook/lire` | `tarifs:write` | Relit les chambres, plans et prix depuis WuBook sans écraser les modifications locales |

### Clients

| Méthode | Chemin | Scope requis | Description |
| --- | --- | --- | --- |
| `GET` | `/api/v1/clients` | `clients:read` | Liste/recherche paginée (`q`, `telephone`, `email`, `limit`, `offset`) |
| `POST` | `/api/v1/clients` | `clients:write` | Crée une fiche client (`nom` requis) |
| `GET` | `/api/v1/clients/{client_id}` | `clients:read` | Détail client (+ `reservations` si `inclure_reservations=true`) |
| `PATCH` | `/api/v1/clients/{client_id}` | `clients:write` | Mise à jour partielle d’une fiche client |

### Événements

| Méthode | Chemin | Scope requis | Description |
| --- | --- | --- | --- |
| `GET` | `/api/v1/evenements` | `evenements:read` | Liste paginée (filtres `date_debut`, `date_fin`, `importance`, `bloquer_reservations`) |
| `POST` | `/api/v1/evenements` | `evenements:write` | Crée un événement ou blocage (`date_debut`, `date_fin` inclusives) |
| `PUT` | `/api/v1/evenements/{evenement_id}` | `evenements:write` | Met à jour un événement |
| `DELETE` | `/api/v1/evenements/{evenement_id}` | `evenements:write` | Supprime un événement (`204`) |

### Catalogues & Référentiels

| Méthode | Chemin | Scope requis | Description |
| --- | --- | --- | --- |
| `GET` | `/api/v1/produits` | `produits:read` | Liste les produits (paramètre optionnel `actifs_seulement`) |
| `POST` | `/api/v1/produits` | `produits:write` | Crée un produit (centimes, TVA en pour-mille, `recurrent`) |
| `PUT` | `/api/v1/produits/{produit_id}` | `produits:write` | Met à jour un produit |
| `PATCH` | `/api/v1/produits/{produit_id}/actif` | `produits:write` | Active ou désactive un produit |
| `GET` | `/api/v1/categories-comptables` | `produits:read` | Liste les catégories comptables ; `taux_tva_pour_mille` d'un produit doit être celui de sa `categorie_comptable_id` |
| `GET` | `/api/v1/taxes-sejour` | `taxes_sejour:read` | Liste les règles de taxes de séjour (`actives_seulement`) |
| `GET` | `/api/v1/taxes-sejour/estimation` | `taxes_sejour:read` | Estime la taxe de séjour sur `[date_debut, date_fin)` pour `adultes` et `enfants` |
| `POST` | `/api/v1/taxes-sejour` | `taxes_sejour:write` | Crée une règle de taxe de séjour |
| `PUT` | `/api/v1/taxes-sejour/{taxe_id}` | `taxes_sejour:write` | Met à jour une règle de taxe de séjour |
| `PATCH` | `/api/v1/taxes-sejour/{taxe_id}/actif` | `taxes_sejour:write` | Active ou désactive une règle de taxe de séjour |
| `DELETE` | `/api/v1/taxes-sejour/{taxe_id}` | `taxes_sejour:write` | Supprime une règle de taxe de séjour (`204`) |
| `GET` | `/api/v1/etiquettes` | `referentiels:read` | Liste les étiquettes de séjour |
| `POST` | `/api/v1/etiquettes` | `referentiels:write` | Crée une étiquette (`nom`, `couleur`) |
| `PUT` | `/api/v1/etiquettes/{etiquette_id}` | `referentiels:write` | Met à jour une étiquette |
| `DELETE` | `/api/v1/etiquettes/{etiquette_id}` | `referentiels:write` | Supprime une étiquette (`204`) |
| `GET` | `/api/v1/modes-paiement` | `referentiels:read` | Liste les modes de paiement |
| `POST` | `/api/v1/modes-paiement` | `referentiels:write` | Crée un mode de paiement personnalisé |
| `PUT` | `/api/v1/modes-paiement/{code}` | `referentiels:write` | Met à jour un mode de paiement |
| `PATCH` | `/api/v1/modes-paiement/{code}/actif` | `referentiels:write` | Active ou désactive un mode de paiement |

### Dashboard

| Méthode | Chemin | Scope requis | Description |
| --- | --- | --- | --- |
| `GET` | `/api/v1/dashboard/exploitation` | `dashboard:read` | Indicateurs (`indicateurs`), mouvements, alertes, ménage, caisse (`caisse`) et activité (`activite`) pour `jour` |
| `GET` | `/api/v1/dashboard/pilotage` | `dashboard:read` | Statistiques de pilotage sur `periode` (`mois_en_cours`, etc.) ou sur une période libre `du`–`au` incluse (≤ 366 jours), avec détail jour par jour (`serie[].jour`, `nuits_vendables`, `nuits_occupees`) |
| `GET` | `/api/v1/dashboard/petits-dejeuners` | `dashboard:read` | Petits-déjeuners servis par jour sur `du`–`au` inclus et coût de revient (`cout_unitaire_centimes`, défaut `550`) |

### Réservations, Séjours & Consommations

| Méthode | Chemin | Scope requis | Description |
| --- | --- | --- | --- |
| `GET` | `/api/v1/reservations` | `reservations:read` | Liste paginée (`statut`, `client_id`, `rcode`, `partenaire`, `date_debut`, `date_fin`, `jour`, date de réservation `reservee_du`–`reservee_au` incluse, `limit`, `offset`) ; chaque ligne donne `rcode`, `date_creation`, `date_reservation`, `annulee_le`, `encaisse_centimes`, `hebergement_centimes`, `remises_centimes`, `hebergement_net_centimes`, `taxe_sejour_centimes`, `consommations_centimes` et `sejours` (tous les séjours, avec `chambre`, `date_debut`, `date_fin`, `montant_centimes` avant remises) |
| `POST` | `/api/v1/reservations` | `reservations:write` | Création atomique d’une réservation et de ses séjours initiaux |
| `GET` | `/api/v1/reservations/{reservation_uuid}` | `reservations:read` | Fiche séjour complète (réservation, client, lignes, consommations, règlements, totaux, historique) |
| `PATCH` | `/api/v1/reservations/{reservation_uuid}` | `reservations:write` | Modification partielle de la fiche réservation (et champs client liés si rattaché) |
| `DELETE` | `/api/v1/reservations/{reservation_uuid}/client` | `reservations:write` | Délie le client rattaché à la réservation |
| `POST` | `/api/v1/reservations/{reservation_uuid}/annuler` | `reservations:write` | Annule la réservation (`statut = annulee`, `motif` optionnel) |
| `POST` | `/api/v1/reservations/{reservation_uuid}/no-show` | `reservations:write` | Déclare la réservation en no-show (`statut = no_show`, `motif` optionnel) |
| `POST` | `/api/v1/reservations/{reservation_uuid}/reprendre` | `reservations:write` | Réactive une réservation annulée ou en no-show |
| `POST` | `/api/v1/reservations/{reservation_uuid}/notes` | `reservations:write` | Ajoute une note dans l’historique |
| `POST` | `/api/v1/reservations/{reservation_uuid}/sejours` | `reservations:write` | Ajoute un séjour à la réservation |
| `PATCH` | `/api/v1/reservations/{reservation_uuid}/sejours/{sejour_id}` | `reservations:write` | Modifie un séjour existant |
| `DELETE` | `/api/v1/reservations/{reservation_uuid}/sejours/{sejour_id}` | `reservations:write` | Supprime un séjour non facturé (`204`) |
| `PATCH` | `/api/v1/reservations/{reservation_uuid}/sejours/{sejour_id}/arrivee` | `reservations:write` | Enregistre (`arrive=true`, chambre → `non_pret`) ou annule le check-in |
| `POST` | `/api/v1/sejours/deloger` | `reservations:write` | Déloge un ou plusieurs séjours (`deplacements`, `verifier_seulement`) |
| `PUT` | `/api/v1/reservations/{reservation_uuid}/sejours/{sejour_id}/etiquettes/{etiquette_id}` | `reservations:write` | Associe une étiquette au séjour |
| `DELETE` | `/api/v1/reservations/{reservation_uuid}/sejours/{sejour_id}/etiquettes/{etiquette_id}` | `reservations:write` | Retire une étiquette du séjour (`204`) |
| `POST` | `/api/v1/reservations/{reservation_uuid}/sejours/{sejour_id}/taxes-sejour` | `reservations:write` | Ajoute une ligne de taxe de séjour sur le séjour |
| `PATCH` | `/api/v1/reservations/{reservation_uuid}/sejours/{sejour_id}/taxes-sejour/{ligne_id}` | `reservations:write` | Modifie une ligne de taxe de séjour non facturée |
| `DELETE` | `/api/v1/reservations/{reservation_uuid}/sejours/{sejour_id}/taxes-sejour/{ligne_id}` | `reservations:write` | Supprime une ligne de taxe de séjour non facturée (`204`) |
| `POST` | `/api/v1/reservations/{reservation_uuid}/sejours/{sejour_id}/taxes-sejour/resynchroniser` | `reservations:write` | Recalcule les taxes de séjour par défaut du séjour |
| `POST` | `/api/v1/reservations/{reservation_uuid}/consommations` | `reservations:write` | Ajoute une consommation (catalogue via `produit_id` ou libre) |
| `PATCH` | `/api/v1/reservations/{reservation_uuid}/consommations/{consommation_id}` | `reservations:write` | Modifie quantité, prix ou date d’une consommation non facturée |
| `DELETE` | `/api/v1/reservations/{reservation_uuid}/consommations/{consommation_id}` | `reservations:write` | Supprime une consommation non facturée (`204`) |
| `PATCH` | `/api/v1/reservations/{reservation_uuid}/consommations/{consommation_id}/dates` | `reservations:write` | Coche/décoche une nuit sur une consommation récurrente |
| `PATCH` | `/api/v1/reservations/{reservation_uuid}/consommations/{consommation_id}/chambre` | `reservations:write` | Réaffecte une consommation récurrente à une autre chambre |

### Réservations Internet (WuBook)

| Méthode | Chemin | Scope requis | Description |
| --- | --- | --- | --- |
| `GET` | `/api/v1/reservations-internet` | `reservations:read` | Liste paginée de la file WuBook (`rcode`, `categorie`, `statut_file`, `partenaire`, `date_debut`, `date_fin`, `deja_integree`, `inclure_passees`, `limit`, `offset`) avec `telecharge_le` et `cache_present` |
| `GET` | `/api/v1/reservations-internet/consolidation` | `reservations:read` | Consolidation et ventilation par date sur `[date_debut, date_fin)` (max 366 jours, `jours_avec_activite_seulement`) dédoublonnée par `rcode` avec la BDD PMS |
| `GET` | `/api/v1/reservations-internet/{rcode}` | `reservations:read` | Détail complet d’un dossier WuBook de la file (chambres, tarifs par nuit, occupants, consommations/extras, montants en centimes, horodatages UTC, rapprochement PMS ; aucune donnée CB/VCC/token) |

### Règlements

| Méthode | Chemin | Scope requis | Description |
| --- | --- | --- | --- |
| `GET` | `/api/v1/encaissements` | `reglements:read` | Tous les encaissements de `du` à `au` inclus (≤ 366 jours, filtre `mode`, paginé) : date, montant, moyen de paiement, réservation, avec `total_centimes` et `par_mode` sur la période |
| `GET` | `/api/v1/reservations/{reservation_uuid}/reglements` | `reglements:read` | Liste les règlements d’une réservation |
| `POST` | `/api/v1/reservations/{reservation_uuid}/reglements` | `reglements:write` | Ajoute un règlement (`mode`, `montant_centimes`) |
| `PATCH` | `/api/v1/reservations/{reservation_uuid}/reglements/{reglement_id}` | `reglements:write` | Modifie un règlement non facturé |
| `DELETE` | `/api/v1/reservations/{reservation_uuid}/reglements/{reglement_id}` | `reglements:write` | Supprime un règlement non facturé (`204`) |

### Paiements en ligne

| Méthode | Chemin | Scope requis | Description |
| --- | --- | --- | --- |
| `GET` | `/api/v1/paiements/configurations` | `paiements:read` | Liste les prestataires de paiement actifs (sans clé secrète ni secret de webhook) |
| `GET` | `/api/v1/reservations/{reservation_uuid}/paiements/liens` | `paiements:read` | Liste les liens de paiement et cautions d’une réservation |
| `POST` | `/api/v1/reservations/{reservation_uuid}/paiements/liens` | `paiements:write` | Crée un lien de paiement ou une pré-autorisation (montant en centimes) |
| `GET` | `/api/v1/paiements/liens/{lien_uuid}` | `paiements:read` | Détail d’un lien de paiement et de ses demandes de remboursement |
| `POST` | `/api/v1/paiements/liens/{lien_uuid}/annuler` | `paiements:write` | Annule un lien de paiement encore payable |
| `POST` | `/api/v1/paiements/liens/{lien_uuid}/envoyer-email` | `paiements:write` | Envoie/relance le lien ou une confirmation (`type_modele=confirmation_paiement`) par e-mail |
| `GET` | `/api/v1/paiements/liens/{lien_uuid}/qrcode` | `paiements:read` | Télécharge le QR code SVG (`image/svg+xml`, paramètre `scale` 1 à 20) |
| `POST` | `/api/v1/paiements/liens/{lien_uuid}/capturer` | `paiements:write` | Capture tout ou partie d’une pré-autorisation autorisée |
| `POST` | `/api/v1/paiements/liens/{lien_uuid}/liberer` | `paiements:write` | Libère une pré-autorisation autorisée sans créer de règlement |
| `POST` | `/api/v1/paiements/liens/{lien_uuid}/remboursements` | `paiements:write` | Propose un remboursement soumis à validation administrateur (`en_attente_validation`) |

### Facturation & Devis

| Méthode | Chemin | Scope requis | Description |
| --- | --- | --- | --- |
| `GET` | `/api/v1/documents-facturation` | `factures:read` | Liste paginée (`type_document`, `date_debut`, `date_fin`, `limit`, `offset`) |
| `GET` | `/api/v1/reservations/{reservation_uuid}/elements-facturables` | `factures:read` | Éléments restant à facturer sur la réservation |
| `GET` | `/api/v1/reservations/{reservation_uuid}/factures` | `factures:read` | Factures et avoirs liés à la réservation |
| `POST` | `/api/v1/reservations/{reservation_uuid}/factures/apercu` | `factures:read` | Calcule un aperçu sans émettre ni numéroter |
| `POST` | `/api/v1/reservations/{reservation_uuid}/factures` | `factures:write` | Émet une facture (`Idempotency-Key` UUID requis) |
| `GET` | `/api/v1/factures/{facture_uuid}` | `factures:read` | Détail complet d’une facture ou d’un avoir |
| `GET` | `/api/v1/factures/{facture_uuid}/pdf` | `factures:read` | Télécharge le PDF (`application/pdf`) de la facture ou de l’avoir |
| `POST` | `/api/v1/factures/{facture_uuid}/avoir` | `factures:write` | Émet un avoir d’annulation totale (`Idempotency-Key` UUID requis) |
| `POST` | `/api/v1/reservations/{reservation_uuid}/devis` | `factures:write` | Génère et archive un devis et son PDF |
| `GET` | `/api/v1/devis/{devis_uuid}` | `factures:read` | Métadonnées d’un devis archivé |
| `GET` | `/api/v1/devis/{devis_uuid}/pdf` | `factures:read` | Télécharge le PDF (`application/pdf`) d’un devis |

---

## 8. Variables d’environnement

| Variable | Défaut | Description |
| --- | --- | --- |
| `API_RATE_LIMIT_PAR_MINUTE` | `120` | Nombre maximal de requêtes par minute et par clé API |
| `API_JOURNAL_RETENTION_JOURS` | `90` | Durée de conservation des entrées de `journal_api` en jours (`0` désactive la purge automatique) |
| `WUBOOK_TARIFS_SYNC_DELAI_SECONDES` | `15` | Délai de regroupement (debounce) avant l’envoi asynchrone des tarifs modifiés via l’API vers WuBook |
| `WUBOOK_TARIFS_SYNC_DELAI_MAX_SECONDES` | `60` | Délai maximal avant l’envoi asynchrone d’un lot continu de modifications tarifaires API vers WuBook |
