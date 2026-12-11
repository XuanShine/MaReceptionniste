#!/usr/bin/env bash
set -euo pipefail

# Sauvegarde chiffrée Restic : dump PostgreSQL + stockage S3 Garage + configuration .env
# À exécuter sur le VPS hôte depuis le répertoire du dépôt (ou via systemd timer).

REPO_DIR="${APP_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
cd "$REPO_DIR"

if [[ -f ".env" ]]; then
    set -a
    # shellcheck disable=SC1091
    source ".env"
    set +a
fi

: "${RESTIC_REPOSITORY:?Définissez RESTIC_REPOSITORY}"
: "${RESTIC_PASSWORD:?Définissez RESTIC_PASSWORD}"

TMP_DIR="$(mktemp -d /tmp/mr-backup-XXXXXX)"
trap 'rm -rf "$TMP_DIR"' EXIT

echo "[1/4] Dump PostgreSQL..."
docker compose exec -T postgres pg_dump \
    -U "${POSTGRES_USER:-postgres}" \
    -d "${POSTGRES_DB:-ma_receptionniste}" \
    -Fc > "$TMP_DIR/postgres.dump"

echo "[2/4] Archive volumes Garage..."
PROJECT_NAME="$(docker compose config --format json | python3 -c 'import json,sys; print(json.load(sys.stdin)["name"])')"
docker run --rm \
    -v "${PROJECT_NAME}_garage_meta:/meta:ro" \
    -v "${PROJECT_NAME}_garage_data:/data:ro" \
    -v "$TMP_DIR:/out" \
    alpine:3.21 \
    tar -czf /out/garage.tar.gz -C / meta data

if [[ -f ".env" ]]; then
    cp ".env" "$TMP_DIR/dotenv.bak"
    chmod 600 "$TMP_DIR/dotenv.bak"
fi

echo "[3/4] Envoi vers Restic..."
restic backup "$TMP_DIR" --tag ma-receptionniste

echo "[4/4] Application de la politique de rétention..."
restic forget --prune --keep-daily 14 --keep-weekly 8 --keep-monthly 12 --tag ma-receptionniste

echo "Sauvegarde terminée avec succès."
