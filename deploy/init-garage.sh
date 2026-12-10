#!/usr/bin/env bash
set -euo pipefail

COMPOSE_FILE="${COMPOSE_FILE:-docker-compose.yml}"
S3_BUCKET="${S3_BUCKET:-ma-receptionniste}"
KEY_NAME="${GARAGE_KEY_NAME:-ma-receptionniste-app}"
GARAGE_ZONE="${GARAGE_ZONE:-dc1}"
GARAGE_CAPACITY="${GARAGE_CAPACITY:-20G}"

garage_cmd() {
    docker compose -f "$COMPOSE_FILE" exec -T garage /garage -c /etc/garage.toml "$@"
}

echo "[1/4] Vérification du nœud Garage..."
RAW_NODE_ID="$(garage_cmd node id -q | tr -d '\r\n')"
NODE_ID="${RAW_NODE_ID%%@*}"
if [[ -z "$NODE_ID" ]]; then
    echo "Impossible de récupérer l'identifiant du nœud Garage." >&2
    exit 1
fi

LAYOUT_OUT="$(garage_cmd layout show)"
if grep -q "Current cluster layout version: 0" <<<"$LAYOUT_OUT"; then
    echo "[2/4] Application du layout initial sur le nœud $NODE_ID..."
    garage_cmd layout assign -z "$GARAGE_ZONE" -c "$GARAGE_CAPACITY" "$NODE_ID"
    garage_cmd layout apply --version 1
else
    echo "[2/4] Layout Garage déjà configuré."
fi

echo "[3/4] Création / vérification du bucket '$S3_BUCKET'..."
if ! garage_cmd bucket info "$S3_BUCKET" >/dev/null 2>&1; then
    garage_cmd bucket create "$S3_BUCKET"
fi

echo "[4/4] Configuration de la clé S3..."
if [[ -n "${S3_ACCESS_KEY_ID:-}" && -n "${S3_SECRET_ACCESS_KEY:-}" ]]; then
    if ! garage_cmd key info "$S3_ACCESS_KEY_ID" >/dev/null 2>&1; then
        garage_cmd key import --yes -n "$KEY_NAME" "$S3_ACCESS_KEY_ID" "$S3_SECRET_ACCESS_KEY"
    fi
    KEY_ID="$S3_ACCESS_KEY_ID"
else
    if garage_cmd key info "$KEY_NAME" >/dev/null 2>&1; then
        KEY_ID="$(garage_cmd key info "$KEY_NAME" | awk '/Key ID:/ {print $3; exit}')"
        echo "Clé '$KEY_NAME' déjà existante : $KEY_ID"
    else
        KEY_OUT="$(garage_cmd key create "$KEY_NAME")"
        echo "$KEY_OUT"
        KEY_ID="$(awk '/Key ID:/ {print $3; exit}' <<<"$KEY_OUT")"
        SECRET_KEY="$(awk '/Secret key:/ {print $3; exit}' <<<"$KEY_OUT")"
        echo ""
        echo "À copier dans votre .env :"
        echo "S3_ACCESS_KEY_ID=$KEY_ID"
        echo "S3_SECRET_ACCESS_KEY=$SECRET_KEY"
    fi
fi

garage_cmd bucket allow --read --write --owner "$S3_BUCKET" --key "$KEY_ID"
echo "Garage prêt (bucket='$S3_BUCKET', key='$KEY_ID')."
