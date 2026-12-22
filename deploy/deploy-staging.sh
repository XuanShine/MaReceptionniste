#!/usr/bin/env bash
set -euo pipefail

REMOTE="${STAGING_SSH:-nguyen@10.0.0.245}"
REMOTE_DIR="${STAGING_DIR:-/srv/ma-receptionniste-test}"
STAGING_URL="${STAGING_URL:-https://receptiondesktop.taildecb09.ts.net}"

if [[ ! -f docker-compose.staging.yml ]]; then
  echo "Erreur : cette branche ne contient pas docker-compose.staging.yml." >&2
  exit 1
fi

if ! git diff --quiet || ! git diff --cached --quiet; then
  echo "Erreur : modifications non commitées dans ce worktree. Commitez d'abord avant de déployer." >&2
  git status --short
  exit 1
fi

COMMIT="$(git rev-parse --short HEAD)"
VERSION="$(sed -n 's/^version = "\(.*\)"$/\1/p' pyproject.toml)"
BRANCH="$(git rev-parse --abbrev-ref HEAD)"
BUNDLE="$(mktemp /tmp/mr-deploy-XXXXXX.bundle)"
trap 'rm -f "$BUNDLE"' EXIT

echo "==> [1/3] Envoi de la version ${VERSION}, ${BRANCH} (${COMMIT}), vers ${REMOTE}:${REMOTE_DIR}..."
git bundle create "$BUNDLE" HEAD
scp -q "$BUNDLE" "${REMOTE}:/tmp/mr-deploy.bundle"

echo "==> [2/3] Build Docker, migrations Alembic et redémarrage..."
ssh -o BatchMode=yes "$REMOTE" "
  set -euo pipefail
  cd '$REMOTE_DIR'
  git fetch /tmp/mr-deploy.bundle HEAD:refs/heads/_deploy_sync
  git checkout -B staging-current refs/heads/_deploy_sync
  git branch -D _deploy_sync
  rm -f /tmp/mr-deploy.bundle
  docker compose up -d --wait postgres redis garage gotenberg
  docker compose build app
  docker compose run --rm migrate
  docker compose up -d --wait --no-deps app
  docker image prune -f >/dev/null
"

echo "==> [3/3] Vérification /readyz..."
ssh -o BatchMode=yes "$REMOTE" "curl -fsS http://127.0.0.1:8085/readyz && echo"
echo "Déployé (v${VERSION}, ${BRANCH} @ ${COMMIT}) -> ${STAGING_URL}"
