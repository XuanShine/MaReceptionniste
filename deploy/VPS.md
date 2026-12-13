# Déploiement sur VPS OVH (`hotelbonjour.hotelgrasse.fr`)

Ce guide décrit le déploiement complet en production de **Ma Réceptionniste** sur un VPS Ubuntu/Debian neuf disposant déjà de Docker et Docker Compose.

Architecture déployée :
- **Caddy** : unique point d’entrée HTTP/HTTPS (`80`/`443`), certificat Let’s Encrypt automatique pour `APP_DOMAIN` (`hotelbonjour.hotelgrasse.fr` par défaut), en-têtes de sécurité et proxy WebSocket.
- **App (NiceGUI + Python)** : exécutée avec le rôle PostgreSQL non-privilégié `app_runtime` (`NOBYPASSRLS`) sous PostgreSQL Row-Level Security (RLS).
- **Migrate (one-shot)** : exécute `alembic upgrade head` avec `app_migrator` puis crée si besoin le super-admin et l’hôtel template (`bootstrap-env`).
- **PostgreSQL 17** : base multi-hôtels isolée par RLS.
- **Redis 7** : sessions NiceGUI partagées, verrous distribués, rate-limiting, Pub/Sub révocation et aperçus PDF temporaires.
- **Garage v2 (S3)** : stockage objet local des factures PDF, devis PDF et modèles ODT personnalisés, cloisonnés par hôtel.
- **Gotenberg 8** : conversion ODT → PDF isolée sur un réseau Docker interne (`pdf_net`, sans accès Internet ni base de données).

---

## 1. DNS OVH

Dans la zone DNS de `hotelgrasse.fr`, créez :
- un enregistrement **A** `hotelbonjour` → `<IPv4_DU_VPS>`
- (si IPv6 activée) un enregistrement **AAAA** `hotelbonjour` → `<IPv6_DU_VPS>`

Vérifiez la propagation avant de lancer Caddy :
```bash
dig +short hotelbonjour.hotelgrasse.fr A
```

---

## 2. Pare-feu et système sur le VPS

```bash
sudo apt-get update && sudo apt-get install -y ufw openssl restic
sudo ufw default deny incoming
sudo ufw default allow outgoing
sudo ufw allow 22/tcp
sudo ufw allow 80/tcp
sudo ufw allow 443/tcp
sudo ufw allow 443/udp
sudo ufw enable
```

---

## 3. Récupérer le code et configurer `.env`

```bash
sudo mkdir -p /opt/ma-receptionniste
sudo chown "$USER":"$USER" /opt/ma-receptionniste
git clone <URL_DU_DEPOT> /opt/ma-receptionniste
cd /opt/ma-receptionniste
cp .env.example .env
chmod 600 .env
```

Générez les secrets et remplacez toutes les valeurs `A_GENERER` dans `.env` :
```bash
# Secrets hexadécimaux (exécuter plusieurs fois)
openssl rand -hex 32

# Clé Fernet pour DATA_ENCRYPTION_KEY
python3 -c "import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())"
```

Vérifiez en particulier :
- `APP_DOMAIN=hotelbonjour.hotelgrasse.fr`
- `APP_ENV=prod`
- `STORAGE_SECRET`, `PIN_SECRET` (≥ 32 caractères, différents l’un de l’autre)
- `DATA_ENCRYPTION_KEY` (clé Fernet valide)
- `GARAGE_RPC_SECRET` (exactement 64 caractères hexadécimaux)
- `SUPER_ADMIN_EMAIL`, `SUPER_ADMIN_PASSWORD` (8+ caractères), `INIT_TEMPLATE_HOTEL=1`
- *(Optionnel — réinitialisation autonome de mot de passe)* `SMTP_HOST`, `SMTP_PORT` (`587` en `starttls` ou `465` en `ssl`), `SMTP_SECURITY` (`starttls` ou `ssl`, `none` interdit en `prod`/`staging`), `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM` et éventuellement `APP_PUBLIC_URL` (par défaut `https://${APP_DOMAIN}`). Sans `SMTP_HOST`, l'envoi d'e-mails est désactivé et les administrateurs peuvent générer un lien temporaire depuis l'interface ou la CLI.

*(Laissez `S3_ACCESS_KEY_ID` et `S3_SECRET_ACCESS_KEY` vides ou temporaires le temps de l’étape 4 ci-dessous, ou générez-les avec `echo "GK$(openssl rand -hex 12)"` et `openssl rand -hex 32` pour que `init-garage.sh` les importe directement.)*

---

## 4. Initialiser PostgreSQL et Garage S3

Démarrez d’abord la base et le stockage S3 :
```bash
docker compose up -d postgres redis garage gotenberg
```

Initialisez le nœud Garage, le bucket et la clé S3 :
```bash
set -a && source .env && set +a
./deploy/init-garage.sh
```
Si vous n’aviez pas pré-rempli `S3_ACCESS_KEY_ID` / `S3_SECRET_ACCESS_KEY` dans `.env`, recopiez les deux valeurs affichées par le script dans `.env`.

---

## 5. Construire et démarrer toute la pile

```bash
docker compose up -d --build
docker compose ps
```

Vérifiez les journaux :
```bash
docker compose logs -f migrate app caddy
```

Contrôle de santé :
```bash
curl -fsS https://hotelbonjour.hotelgrasse.fr/healthz
curl -fsS https://hotelbonjour.hotelgrasse.fr/readyz
```

---

## 6. Première connexion et création d’hôtels

1. Ouvrez `https://hotelbonjour.hotelgrasse.fr/login`.
2. Connectez-vous avec `SUPER_ADMIN_EMAIL` / `SUPER_ADMIN_PASSWORD`.
3. Vous arrivez sur la console **`/admin/hotels`** :
   - L’**Hôtel Modèle** (`template`) est déjà prêt avec chambres, produits, étiquettes, événements, réservations d’exemple et employés modèles ; vous pouvez l’ouvrir et l’ajuster directement depuis l’interface.
   - Cliquez sur **Créer un hôtel** pour créer un nouvel hôtelier (compte `est_admin=True` cloisonné à son établissement), en partant du template ou à vide.
   - Chaque hôtelier peut ensuite créer et gérer ses propres employés dans **Paramètres → Utilisateurs**.

### Réinitialiser un mot de passe en secours (CLI)

Si aucun serveur SMTP n’est configuré ou si le super-administrateur n’a plus accès :
```bash
# Définir un nouveau mot de passe immédiatement (invite interactive)
docker compose exec app python -m ma_receptionniste.comptes reinitialiser-mot-de-passe EMAIL

# Ou générer un lien temporaire à usage unique (60 minutes)
docker compose exec app python -m ma_receptionniste.comptes reinitialiser-mot-de-passe EMAIL --lien
```

---

## 7. Sauvegardes chiffrées hors-VPS (Restic)

1. Ajoutez dans `.env` les variables `RESTIC_REPOSITORY`, `RESTIC_PASSWORD`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` (vers un bucket S3 externe OVH / Scaleway / Backblaze).
2. Initialisez le dépôt Restic une fois :
   ```bash
   set -a && source .env && set +a
   restic init
   ./deploy/backup-restic.sh
   ```
3. Activez la sauvegarde quotidienne via `systemd` :
   ```bash
   sudo cp deploy/systemd/ma-receptionniste-backup.service /etc/systemd/system/
   sudo cp deploy/systemd/ma-receptionniste-backup.timer /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now ma-receptionniste-backup.timer
   ```

### Restauration rapide
1. Restaurez le dernier instantané Restic dans `/tmp/restore` : `restic restore latest --target /tmp/restore`.
2. Stoppez `app` et `caddy` (`docker compose stop app caddy`).
3. Restaurez PostgreSQL : `docker compose exec -T postgres pg_restore -U postgres -d ma_receptionniste --clean --if-exists < /tmp/restore/.../postgres.dump`.
4. Restaurez les volumes Garage depuis `garage.tar.gz` et redémarrez `docker compose up -d`.

## Reprendre un hôtel depuis la sauvegarde SQLite

Le script ponctuel `scripts/importer_hotel_sqlite.py` accepte le format mono-hôtel comprenant
`ma_receptionniste.db` et son dossier `factures/`. Il crée un hôtel avec un identifiant (slug)
libre dans le schéma PostgreSQL `0002`. Le compte désigné par `--admin` doit être un
super-administrateur actif sur la plateforme.

Depuis un terminal Bash sur l’ordinateur qui contient la sauvegarde, placez-vous à la racine
du dépôt contenant le script. Adaptez le chemin de la sauvegarde, la destination SSH,
le chemin de Compose sur le serveur et les trois paramètres de l’hôtel ci-dessous.
L’archive transite par SSH et est extraite dans un conteneur temporaire sous le compte de l’application.

```bash
set -o pipefail
sauvegarde="$HOME/Projects/MaReceptionniste/data/pms/data"
vps="utilisateur@serveur"

reprendre_hotel() {
  case "${1:-}" in ""|--appliquer) ;; *) return 2 ;; esac
  tar -cf - scripts/importer_hotel_sqlite.py -C "$sauvegarde" ma_receptionniste.db factures |
    ssh "$vps" "cd /opt/ma-receptionniste && docker compose run --rm -T --no-deps app sh -ec '
      umask 077
      cd \$(mktemp -d)
      tar -xf -
      python scripts/importer_hotel_sqlite.py . --slug panorama-reprise --nom \"Hôtel Panorama\" \
        --admin admin@exemple.fr ${1:-}
    '"
}

reprendre_hotel
```

La simulation relit les données converties dans PostgreSQL, contrôle les PDF locaux,
affiche les effectifs et le prochain numéro de facture, puis annule la transaction.
Pour la bascule, utilisez une sauvegarde cohérente et définitive. Si la réception travaille
encore dans l’ancien système, suspendez les saisies et la synchronisation WuBook le temps
de prendre cette copie et de changer de système. Sauvegardez la destination avant la bascule.
Dans le même terminal, exécutez ensuite :

```bash
reprendre_hotel --appliquer
```

L’import valide la transaction après relecture de chaque PDF dans Garage. En cas de coupure,
relancez avec la même copie et le même slug pour réutiliser les objets déjà transférés.
Un slug déjà créé arrête l’opération. Connectez-vous avec votre compte existant,
choisissez le nouvel hôtel puis vérifiez le planning et les archives de facturation.

Les nouveaux comptes employés reprennent leur mot de passe et leurs droits sur cet hôtel.
Lorsqu’une adresse existe déjà sur la plateforme, ses identifiants sont conservés et son accès
au nouvel hôtel reste inactif jusqu’à vérification, sauf pour le super-administrateur désigné.
Les codes PIN sont à redéfinir avec le secret de la nouvelle installation. La connexion WuBook
et la synchronisation automatique sont à configurer après la bascule.

---

## Environnement de pré-production (`staging` via Tailscale Serve)

Pour déployer une instance de test isolée sur un serveur disposant déjà de Docker et Tailscale (sans exposer de ports publics ni entrer en conflit avec un reverse-proxy existant sur `80`/`443`) :

1. Dans `.env`, activez le mode `staging` et l'override `docker-compose.staging.yml` :
   ```dotenv
   COMPOSE_PROJECT_NAME=mr_test
   COMPOSE_FILE=docker-compose.yml:docker-compose.staging.yml
   APP_DOMAIN=mon-serveur.mon-tailnet.ts.net
   APP_ENV=staging
   APP_BIND_HOST=127.0.0.1
   APP_HOST_PORT=8085
   WUBOOK_SYNC_AUTO=0
   ```
   `APP_ENV=staging` conserve **toutes** les exigences de sécurité serveur (`https_only=True`, validation des secrets, PostgreSQL, Redis, Garage S3, en-tête `X-Robots-Tag: noindex, nofollow`), affiche un bandeau **`ENVIRONNEMENT DE TEST`** et bloque toute écriture vers WuBook.
2. Démarrez la pile et initialisez Garage (`./deploy/init-garage.sh` puis `docker compose up -d --build`).
3. Publiez l'application en HTTPS privé sur le tailnet :
   ```bash
   sudo tailscale serve --bg --yes --https=443 http://127.0.0.1:8085
   ```
4. Pour mettre à jour l'instance de test :
   ```bash
   git pull && docker compose up -d --build
   ```
