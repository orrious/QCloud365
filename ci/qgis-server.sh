#!/usr/bin/env bash
# Optional integration test. Only run from a fresh checkout without a .env.
set -euo pipefail
cd "$(dirname "$0")/.."
unset PUBLIC_URL DB_PASSWORD APP_PASSWORD COMPOSE_ENV_FILES
export COMPOSE_PROJECT_NAME="oneqgismaps-$(date +%s)-$$"
export COMPOSE_FILE=compose.yaml:compose.local-db.yaml:compose.qgis-server.yaml:compose.ci.yaml
export ONEQGIS_SCHEMAS=survey_test ONEQGIS_PROJECT_SCHEMAS=survey_test
export HOST_PORT=0
sh ci/config.sh
TEST_ADMIN_SECRET=$(sh ci/config.sh --test-secret)
export TEST_ADMIN_SECRET
trap 'docker compose down --volumes --rmi local' EXIT
docker compose up --build --wait --wait-timeout 180 -d
docker compose logs --no-color --no-log-prefix app | docker compose exec -T checks python3 tests/setup_smoke.py
docker compose exec -T checks python3 tests/wms_smoke.py
docker compose stop qgis-server
docker compose exec -T app /app/oneqgis-server --health
echo 'PASS: native server stays healthy with rendering offline'
