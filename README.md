# Ma Réceptionniste

Application web construite avec [NiceGUI](https://nicegui.io) et [SQLModel](https://sqlmodel.tiangolo.com).

## Prérequis pour une installation locale

- [uv](https://docs.astral.sh/uv/)
- LibreOffice, pour convertir le modèle de facture en PDF

## Installation

```bash
uv sync
```

## Démarrer avec Docker Compose

L'image inclut LibreOffice Writer et les polices utilisées pour les factures.
Depuis la racine du projet sur le serveur de l'hôtel, préparez le dossier de données avec `mkdir -p data`.
Le conteneur utilise l'UID et le GID `1000`. Donnez à cet utilisateur accès au dossier et à son contenu
en lecture et en écriture.

Pour reprendre une installation, arrêtez l'ancienne instance. Sauvegardez ensemble `ma_receptionniste.db`
et `data/factures/`. Si `data/ma_receptionniste.db` est absent, copiez-y la base sauvegardée.
Si vous changez de serveur, copiez aussi le dossier `data/factures/`.

Ajoutez ces variables au fichier `.env` existant ou définissez-les dans votre environnement.

- `APP_BIND_IP` indique l'adresse IPv4 du serveur sur le réseau de l'hôtel.
- `STORAGE_SECRET` signe les cookies de session. Générez une valeur avec `openssl rand -hex 32` et conservez-la entre les démarrages.
- `APP_ENV=prod` sur le serveur de production pour autoriser l'upload des disponibilités et des tarifs vers WuBook (par défaut `test`, qui bloque toute écriture sur WuBook).

```bash
docker compose up -d --build
```

Ouvrez `http://<adresse-du-serveur>:8080` depuis un poste du réseau de l'hôtel.
Pour changer le port publié, définissez `APP_PORT`. La base SQLite, les PDF archivés et les sessions
persistent dans `data/`. Pour utiliser un autre dossier, définissez `APP_DATA_DIR`.

## Configurer les utilisateurs

Sur une installation existante, donnez le rôle administrateur à un compte actif. Avec Docker Compose,
remplacez `EMAIL` par l'adresse de ce compte.

```bash
docker compose exec receptionniste python -m ma_receptionniste.comptes promouvoir EMAIL
```

Sur une base vide, créez le premier administrateur avec `python -m ma_receptionniste.comptes creer EMAIL "Nom"`
dans le conteneur. La commande demande le mot de passe. Pour une installation locale, lancez les mêmes commandes avec
`uv run` et le même `DATABASE_URL` que l'application.

Connectez-vous avec l'e-mail et le mot de passe, puis ouvrez **Paramètres → Utilisateurs** pour gérer les comptes
et leurs codes à quatre chiffres. La configuration des codes utilise `PIN_SECRET`. Conservez cette valeur pour
que les codes continuent de fonctionner après un redémarrage. Après un remplacement de cette valeur, redéfinissez les codes.

Pour réinitialiser un mot de passe en ligne de commande (secours) :

```bash
uv run python -m ma_receptionniste.comptes reinitialiser-mot-de-passe EMAIL          # invite mot de passe
uv run python -m ma_receptionniste.comptes reinitialiser-mot-de-passe EMAIL --lien   # lien temporaire 60 min
uv run python -m ma_receptionniste.comptes reinitialiser-mot-de-passe EMAIL --envoyer-email
```

## Développement

```bash
uv run python main.py      # serveur avec rechargement auto sur http://127.0.0.1:8080
uv run pytest              # tests
uv run ruff check --fix .  # lint
uv run ruff format .       # formatage
```

Sans rechargement auto : `uv run ma-receptionniste`.

Le test d'interface (`tests/test_fiche_ui.py`) utilise la fixture `User` de NiceGUI, sans navigateur. `pyproject.toml` charge le plugin (`-p nicegui.testing.user_plugin`) et désigne `main.py` comme fichier principal.

## Versions et changelog

La version de l'application est définie dans `pyproject.toml` et s'affiche dans le menu, sous le nom de l'hôtel.
Celle de l'API REST, visible dans sa documentation, évolue séparément.

Chaque changement visible ajoute une ligne à la section « Non publié » de [`CHANGELOG.md`](CHANGELOG.md),
sous `### Ajouté`, `### Modifié`, `### Corrigé` ou `### Supprimé`. Pour publier une version :

```bash
uv run python scripts/publier_version.py patch   # corrections : 1.0.0 → 1.0.1
uv run python scripts/publier_version.py minor   # nouveautés : 1.0.0 → 1.1.0
uv run python scripts/publier_version.py major   # rupture ou étape majeure : 1.0.0 → 2.0.0
```

Le script met à jour `pyproject.toml`, `uv.lock` et le changelog, puis affiche les commandes Git
pour le commit et le tag `vX.Y.Z`.

## Données de démonstration

Pour remplir une base de démonstration autour de la semaine courante, lancez :

```bash
DATABASE_URL=sqlite:////tmp/demo.db uv run python scripts/donnees_exemple.py
DATABASE_URL=sqlite:////tmp/demo.db uv run ma-receptionniste
```

Le script crée le compte `reception@hotel-panorama.fr` (mot de passe `panorama`), 13 chambres et 16 réservations sur Booking.com, Expedia, Direct et Téléphone. Il est relançable : chaque étape vérifie ce qui existe déjà et n'ajoute que ce qui manque.

## Configuration

Variables d'environnement :

| Variable       | Défaut                            |
| -------------- | --------------------------------- |
| `DATABASE_URL` | `sqlite:///ma_receptionniste.db`  |
| `STORAGE_SECRET` | valeur de dev, **à définir en production** (signe les cookies de session) |
| `SQL_ECHO`     | `0` (mettre `1` pour logger le SQL) |
| `HOST`         | `127.0.0.1`                       |
| `PORT`         | `8080`                            |
| `TAXE_SEJOUR_CENTIMES` | `200` : taxe de séjour par adulte et par nuit, en centimes. Les enfants en sont exonérés. |
| `APP_ENV` | `test` par défaut : seul `prod` (ou `production`) autorise l'envoi des disponibilités et des tarifs sur WuBook |
| `WUBOOK_SYNC_AUTO` | `1` (actif en `APP_ENV=prod` dès que `WUBOOK_TOKEN` et `WUBOOK_LCODE` sont définis ; mettre `0` pour désactiver l'envoi automatique et la vérification horaire des réservations Internet) |
| `WUBOOK_SYNC_DELAI_SECONDES` | `600` : délai d'attente après la dernière modification |
| `WUBOOK_SYNC_DELAI_MAX_SECONDES` | `600` : délai maximal entre la première modification et l'envoi automatique |
| `WUBOOK_SYNC_HORIZON_JOURS` | `365` : horizon resynchronisé lors d'une modification de catalogue de chambres |
| `APP_PUBLIC_URL` | Optionnel : URL publique utilisée dans les liens d'e-mail (sinon `https://${APP_DOMAIN}` ou `http://127.0.0.1:${PORT}`) |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_SECURITY`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM`, `SMTP_TIMEOUT` | Optionnel : configuration SMTP pour la réinitialisation de mot de passe, l'inscription publique et l'abonnement (en production, l'inscription publique sur `/inscription` et l'abonnement sur `/abonnement` exigent SMTP ; en dev/test sans `SMTP_HOST`, le lien est journalisé) |
| `API_RATE_LIMIT_PAR_MINUTE` | `120` : quota maximal de requêtes par minute et par clé API |
| `API_MAX_REQUETES_SIMULTANEES` | `2` appels simultanés par clé API, toutes routes confondues |
| `API_JOURNAL_RETENTION_JOURS` | `90` : durée de rétention des appels dans `journal_api` en jours (`0` pour désactiver la purge) |

## Structure

```
main.py                       point d'entrée de dev (reload)
docs/
  api.md                      guide et référence complète de l'API REST v1
scripts/
  donnees_exemple.py          base de démonstration, relançable
src/ma_receptionniste/
  __init__.py                 main() : thème, pages, montage API, démarrage NiceGUI
  abonnements.py              service d'abonnement (Stancer, facturation PDF, activation Channel Manager, boucle)
  abonnements_emails.py       e-mails d'abonnement (rappel fin d'essai, impayé, alertes super-admin)
  abonnement_pdf.py           génération PDF des factures et avoirs d'abonnement
  compte_stancer.py           réglages du compte Stancer et identité du vendeur
  stancer.py                  client HTTP Stancer v2
  auth.py                     hash des mots de passe, inscription, login, middleware
  inscription.py              inscription publique d'un hôtel avec confirmation par e-mail
  api_cles.py                 clés API multi-tenant, 22 scopes granulaires et journal d'activité
  api/                        sous-application FastAPI /api/v1 (schémas, dépendances, erreurs, 10 routeurs)
  db.py                       engine, RLS, sessions multi-tenant, hooks Historique API
  models.py                   modèles SQLModel
  sejours.py                  saisie, occupation des chambres et délogement des séjours
  facturation.py              nuits, montants, taxe de séjour, totaux, format_euros
  consultations.py            lectures prêtes à afficher : planning, listes, fiche_sejour, statut affiché
  saisie.py                   écritures journalisées : fiche, occupant, lignes, facture
  tarifs.py                   prix par jour, plans tarifaires et variations entre chambres
  tarifs_wubook.py            lecture, comparaison, envoi et téléchargement des tarifs WuBook
  restrictions.py             restrictions de vente par jour et plans de restrictions
  restrictions_wubook.py      lecture, comparaison, envoi et téléchargement des restrictions WuBook
  types_wubook.py             lecture, comparaison, envoi et téléchargement des types de chambres WuBook
  photos_types.py             photos des types de chambres
  wired.py                    client de l'API officielle de WuBook (XML-RPC), pour les types, les tarifs et les restrictions
  pages/                      paquet des pages NiceGUI
    theme.py                  palette, police, props par défaut, formats de date
    layout.py                 page(actif, titre) : menu latéral et barre de titre
    abonnement.py             /abonnement et routes PDF des factures/avoirs d'abonnement
    auth_pages.py             /login, /mot-de-passe-oublie et /reinitialiser-mot-de-passe
    inscription.py            /inscription et /inscription/confirmer
    api_admin.py              /parametres/api (gestion des clés API et journal)
    planning.py               /  (grille de la semaine)
    reservations.py           /reservations
    fiche.py                  /reservations/{id} (fiche séjour)
    clients.py                /clients
    tarifs.py                 /tarifs (prix par jour, un onglet par plan tarifaire)
    plans_tarifaires.py       /parametres/plans-tarifaires (gestion des plans tarifaires)
    restrictions.py           /parametres/restrictions (plans et calendrier de restrictions)
    chambres.py               /chambres
tests/
```

Toutes les pages sauf `/login`, `/inscription`, `/inscription/confirmer`, `/mot-de-passe-oublie`, `/reinitialiser-mot-de-passe`, `/cgv` et `/session/verrouillee` exigent d'être connecté (voir `PUBLIC_ROUTES` dans `auth.py`).

Les montants sont stockés en centimes entiers et affichés par `format_euros` (`13764` donne `137,64 €`).

## Liaison WuBook des hôtels

Le super-administrateur choisit pour chaque établissement sa liaison avec WuBook dans la console
`/admin/hotels` (bouton **Channel Manager**) :

- **Aucune liaison** (défaut pour tout nouvel hôtel, même cloné d'un modèle relié) : la configuration et les fonctions
  WuBook sont masquées (informations de l'hôtel, gestion des chambres, disponibilités, tarifs, produits, nouvelle
  réservation, dashboard), aucune tâche automatique ne tourne, et **Réservations Internet** affiche une page
  « Prendre abonnement ».
- **Clé API** : l'administrateur de l'hôtel saisit son code établissement (`LCODE`) et sa clé API dans
  **Paramètres → Informations de l'hôtel**.
- **Compte adhérent** : le super-administrateur crée un compte WuBook sous le compte administrateur de la plateforme
  ou relie un compte qui existe déjà sous ce compte administrateur. L'hôtel utilise ensuite WuBook avec la clé
  administrateur et son code établissement sans voir ni l'une ni l'autre ; seuls ses réglages de synchronisation et
  son plan tarifaire restent modifiables dans **Paramètres → Informations de l'hôtel**. Le mot de passe renvoyé à la
  création est chiffré en base et consultable uniquement par le super-administrateur après saisie de son mot de passe.
  Un hôtel déjà relié par une clé API ne peut pas passer en compte adhérent (même en repassant par **Aucune liaison**),
  et un hôtel qui a un compte adhérent ne peut pas passer en clé API.

> **Attention :** créer un compte adhérent appelle réellement WuBook et crée un vrai compte, qui compte dans les 10 du
> forfait, même depuis un serveur de test ou de pré-production si la clé administrateur y est renseignée.

Revenir à **Aucune liaison** conserve le code établissement, la clé API ou le compte adhérent, ainsi que toutes les
données déjà enregistrées (réservations, types, tarifs). Un hôtel qui possède un compte adhérent peut y revenir par la
suite.

Dans la même console `/admin/hotels`, la carte **Compte administrateur Channel Manager** permet au super-administrateur
d'enregistrer (chiffrée en base, jamais réaffichée), remplacer et tester la clé API du compte administrateur
WuBook commun à la plateforme, sans qu'elle soit visible par les hôtels.

## Abonnement des hôtels (Stancer)

Le super-administrateur enregistre la clé secrète Stancer et les informations légales du vendeur dans la carte
**Compte Stancer** de `/admin/hotels`. Les conditions générales de vente complétées avec cette identité sont publiées
sur `/cgv`.

- **Clé `stest_…` / `sprod_…`** : une clé `stest_` active le mode test (aucun débit réel) ; une clé `sprod_` active le
  mode réel. La clé est vérifiée par un appel `/ping` avant d'être enregistrée chiffrée en base.
- **Garde-fou hors production** : une clé `sprod_` est systématiquement refusée tant que `APP_ENV` n'est pas en
  production (`prod` ou `production`).
- **Cycle d'abonnement** : après enregistrement de la carte (avec ou sans option d'installation), l'établissement bénéficie
  d'un mois d'essai avec rappel par e-mail 3 jours avant la fin, puis d'un prélèvement mensuel au prorata du nombre de
  chambres vendables (4,00 € HT / chambre, TVA 20 %). Une boucle périodique (démarrage après 60 s puis toutes les 15 min)
  finalise les souscriptions, active le compte Channel Manager en production uniquement, règle les échéances, vérifie les
  impayés et rembourse automatiquement les frais d'installation après 2 mensualités payées. Les factures et avoirs PDF
  sont générés à la demande et archivés dans le stockage avec vérification d'empreinte SHA-256.
- **Page `/abonnement`** : visible dans le menu latéral pour les administrateurs d'un hôtel sans liaison Channel Manager
  (ou déjà abonné), jamais pour un employé, un hôtel relié par clé API sans abonnement ni un hôtel modèle. Elle affiche
  l'offre et l'estimation selon les chambres vendables, le formulaire prérempli (société, hôtel, responsable), l'option
  d'installation et l'acceptation des CGV, puis redirige vers la page sécurisée de Stancer (rien n'est débité pendant
  l'essai, hors option d'installation). Une fois abonné, la page affiche l'état, le badge **Mode test** lorsqu'une clé
  `stest_` est active, le suivi de l'activation Channel Manager, le bandeau de régularisation en cas de paiement refusé,
  l'historique des paiements avec liens vers les factures et avoirs PDF, ainsi que la résiliation et la reprise. Le
  super-administrateur suit l'état de chaque hôtel par badges dans `/admin/hotels` et consulte le détail (message
  technique d'activation inclus) dans un dialogue en lecture seule.

## Types de chambres synchronisés avec WuBook

**Paramètres → Gestion des chambres** gère les types de chambres et leurs chambres virtuelles, avec une fiche par type
(capacité, nature, prix, photos…). Elle appelle directement l'[API officielle de WuBook](https://tdocs.wubook.net/index.html),
sans le paquet Python `wubook`.

1. **Télécharger depuis le Channel Manager** lit les types sans écraser une valeur d'ici. Seules les valeurs jamais renseignées ici
   sont complétées.
2. Les types se créent et se modifient dans leur fiche. Rien ne part vers WuBook à ce moment-là. Supprimer un type connu
   de WuBook le marque seulement « à supprimer ».
3. **Synchroniser**, grisé tant que tout est identique, liste les différences selon l'endroit où elles sont nées et
   demande s'il faut envoyer ou télécharger. L'envoi relit WuBook avant et après. Une suppression demande confirmation.

- **Lecture automatique** : à l'ouverture de la page, si la dernière lecture a plus de 30 minutes. Aucun envoi n'est
  automatique.
- **Envoi réservé à la production** : comme pour les disponibilités, il faut `APP_ENV=prod`.
- **Jamais modifiés sur WuBook** : les pensions, les traductions et la disponibilité par défaut des types existants.
  Un type créé d'ici part sans pension et avec 0 chambre disponible, jusqu'à l'envoi des disponibilités.
- **Restent ici** : la description et les photos.

## Upload des disponibilités vers WuBook

L'envoi vers WuBook est **désactivé par défaut** sur les instances de test/développement : définissez
`APP_ENV=prod` dans le fichier `.env` de l'instance de production pour l'activer (manuel et automatique).

Depuis **Données → Disponibilités**, le bouton **Envoyer sur le Channel Manager** compare les disponibilités locales
avec WuBook (`UpdatingAvailability.fetch_rooms_values`), affiche un aperçu des écarts (avec alerte si des
réservations Internet sont encore en attente), puis n'envoie que le delta (`update_sparse_avail` pour les
écarts isolés, `update_avail` par tranches sous 15 000 room-days sinon).

- **Une nuit passée incluse** : les envois couvrent jusqu'à `aujourd'hui - 1 jour` (arrivées tardives / audit de nuit)
  et au maximum l'horizon de 2 ans de WuBook.
- **Envoi complet** : compare toutes les nuits sur l'horizon configuré (y compris la veille), sans tenir compte des
  dates affichées à l'écran, puis montre l'aperçu avant d'envoyer les écarts. Utile après une interruption de la
  liaison, car les changements faits pendant la coupure ne partent pas tout seuls.
- **Types réels uniquement** : seules les disponibilités des `TypeChambre` liés par `wubook_id` sont envoyées
  (les chambres virtuelles héritent de leur parent dans WuBook) et le champ `no_ota` n'est jamais modifié.
- **Synchronisation automatique différée** : chaque modification de séjour, statut annulé/repris, délogement
  entre types, événement bloquant ou affectation de chambre place les dates touchées dans une file en mémoire,
  traitée par lots 10 minutes après la première modification avec les réglages par défaut. En mode automatique, les hausses
  de disponibilité sont retenues sur les nuits couvertes par une réservation Internet en attente afin d'éviter
  les surréservations.

## Tarifs synchronisés avec WuBook

La page **Données → Tarifs** gère les prix par jour et par chambre, avec un onglet par plan tarifaire. La page
**Paramètres → Plans tarifaires** rassemble aussi la gestion des plans tarifaires seuls (création, renommage,
variation, suppression et synchronisation des plans sans les prix). Elles appellent directement
l'[API officielle de WuBook](https://tdocs.wubook.net/index.html), sans le paquet Python `wubook`.

1. **Télécharger depuis le Channel Manager** lit les chambres réelles et virtuelles, les plans tarifaires et les prix, d'aujourd'hui
   à l'horizon de synchronisation de l'hôtel. Une lecture n'écrase jamais une valeur modifiée ici.
2. Les prix, les plans et les variations se modifient dans la page. Rien ne part vers WuBook à ce moment-là.
3. **Synchroniser**, grisé tant que tout est identique, liste les différences selon l'endroit où elles sont nées (ici,
   sur WuBook ou des deux côtés) et demande s'il faut envoyer ou télécharger. L'envoi relit d'abord WuBook : si les
   différences ne sont plus celles affichées, rien ne part. Il relit ensuite les prix pour vérifier qu'ils ont été gardés.

- **Plan virtuel** : il n'a pas de prix propre et applique une variation (`-10 %`, `+12`) à un autre plan. Son onglet
  affiche les prix calculés et leur écart avec le plan d'origine.
- **Variation entre chambres** : dans un plan journalier, une chambre peut suivre le prix d'une autre. Cette règle
  n'existe qu'ici, WuBook reçoit les prix obtenus. Un prix saisi à la main fait exception ; vider la case y met fin.
- **Envoi réservé à la production** : comme pour les disponibilités, il faut `APP_ENV=prod`. Le téléchargement est
  possible partout.
- **Limites de l'API** : le plan d'origine d'un plan virtuel ne se change pas, WuBook calcule lui-même le prix des
  chambres ancrées à une autre (`anchorate`), et les anciens plans « intensifs » sont en lecture seule.
- **Chambres distinctes du planning** : cette page garde sa propre copie des chambres WuBook, partagée avec la page des
  types de chambres. La mettre à jour complète les valeurs vides des types, sans en écraser aucune ni toucher aux séjours.

## Restrictions synchronisées avec WuBook

La page **Paramètres → Restrictions** gère les restrictions de vente (séjour minimum et maximum, séjour minimum et
maximum à l'arrivée, fermeture à la vente, interdiction d'arrivée et de départ), avec un onglet par plan de
restrictions. Elle appelle directement l'[API officielle de WuBook](https://tdocs.wubook.net/index.html), sans le
paquet Python `wubook`.

- **Plan standard** : restrictions par défaut (`wubook_id = 0`), gérées au jour le jour par chambre ; il ne se renomme
  pas et ne se supprime pas.
- **Plans au jour le jour** : affichent un calendrier (une ligne par jour, une colonne par chambre). Cliquer sur une
  case ou appuyer sur Entrée ouvre la saisie pré-remplie ; **Modifier plusieurs jours** permet d'appliquer uniquement
  les champs renseignés en laissant les autres sur « Ne pas changer ».
- **Plans fixes** : appliquent les mêmes règles tous les jours et pour toutes les chambres, sans calendrier.

1. **Télécharger depuis le Channel Manager** lit les chambres, les plans de restrictions et leurs valeurs sur l'horizon
   de synchronisation de l'hôtel, sans écraser une valeur modifiée ici.
2. Les plans et les restrictions se modifient localement : rien ne part vers WuBook à ce moment-là.
3. **Synchroniser**, grisé tant que tout est identique, liste les différences par origine (ici, sur WuBook ou des deux
   côtés) et demande s'il faut envoyer ou télécharger. L'envoi relit WuBook avant d'écrire (si les différences ne sont
   plus à jour, rien ne part), puis relit les valeurs envoyées pour signaler celles que le serveur n'a pas gardées.

- **Lecture automatique** : à l'ouverture de la page, si la dernière lecture a plus de 30 minutes et que l'hôtel est
  relié. Aucun envoi n'est automatique.
- **Envoi réservé à la production** : comme pour les disponibilités et les tarifs, il faut `APP_ENV=prod`. Le
  téléchargement est possible partout.
- **Limites** :
  - WuBook ignore le séjour maximum à l'arrivée d'un plan fixe ; le champ n'est donc proposé que si le plan en porte
    déjà un.
  - Le type d'un plan de restrictions (au jour le jour ou fixe) ne se change pas après sa création.
  - Les restrictions ne s'appliquent qu'aux ventes du Channel Manager, pas aux réservations saisies dans l'application.
  - La lecture du plan standard passe par `fetch_rooms_values` et partage son quota (240 appels par 12 h) avec les
    disponibilités.

## Évolution du schéma

Au démarrage, `create_db_and_tables` crée les tables absentes avec `SQLModel.metadata.create_all`. Il appelle ensuite `ajouter_colonnes_manquantes`, qui ajoute par `ALTER TABLE … ADD COLUMN` les colonnes du modèle absentes d'une table existante. Une nouvelle colonne doit donc être nullable ou avoir un `server_default`. Sinon le démarrage s'arrête sur `ColonneNonAjoutable` avant toute modification. Les renommages, les suppressions et les changements de type de colonne ne sont pas gérés. Ils demanderont Alembic.

Exception explicitement prise en charge : les anciennes tables `cellule_virtuelle` et `option_virtuelle`
sont copiées dans `archive_cellule_virtuelle` et `archive_option_virtuelle`, puis retirées dans la même
transaction. Les archives conservent toutes les lignes et formules, sans clés étrangères qui bloqueraient
le remplacement des types de chambres. L'archive des cellules conserve aussi le `wubook_id` et le libellé
du type au moment de la migration. Ces formules ne sont pas converties en prix ni en chambres virtuelles actives.
La migration est idempotente ; un conflit de nom d'archive annule la transaction sans écraser de données.

## API REST v1

Une API REST JSON multi-tenant est montée sous `/api/v1` :
- Documentation interactive : `/api/v1/docs` (Swagger UI), `/api/v1/redoc` (ReDoc) et `/api/v1/openapi.json` (schéma OpenAPI).
- Guide complet & référence des 100 opérations : [docs/api.md](docs/api.md).

- **Activation par établissement** : désactivée par défaut. Chaque administrateur d'hôtel peut l'activer/désactiver depuis l'entrée **API** (`/parametres/api`) en bas du menu latéral.
- **Clés API & permissions granulaires** : chaque administrateur peut créer plusieurs clés (avec préréglages ou scopes par domaine en lecture/écriture, date d'expiration, suspension, régénération et révocation) et consulter le journal d'activité des appels.
- **Authentification** : en-tête HTTP `Authorization: Bearer <cle_api>`. Chaque action d'écriture effectuée via une clé est tracée dans l'historique des réservations (`API · <nom_cle>`).
- **Variables optionnelles** :
  - `API_RATE_LIMIT_PAR_MINUTE` (défaut `120`) : limite de requêtes par minute et par clé API.
  - `API_MAX_REQUETES_SIMULTANEES` limite les appels en cours par clé à `2` par défaut.
  - `API_JOURNAL_RETENTION_JOURS` (défaut `90`) : rétention des appels dans le journal API.
