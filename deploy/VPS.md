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
