#!/usr/bin/env bash
# Run only from an isolated checkout. config.sh refuses to replace an existing .env.
set -euo pipefail
cd "$(dirname "$0")/.."
unset PUBLIC_URL DB_PASSWORD APP_PASSWORD ADMIN_PASSWORD COMPOSE_ENV_FILES
export COMPOSE_PROJECT_NAME="oneqgisci-$(date +%s)-$$-$RANDOM"
export COMPOSE_FILE=compose.yaml:compose.plugins.yaml:compose.ci.yaml HOST_PORT=0
export ONEQGIS_SCHEMAS=survey_test ONEQGIS_PROJECT_SCHEMAS=survey_test
export ONEQGIS_PROJECT_EDITORS=office,integration
sh ci/config.sh
cleanup() {
    if (( $? != 0 )); then docker compose ps -a || true; fi
    docker compose down --volumes --rmi local
}
trap cleanup EXIT
docker compose up --build --wait --wait-timeout 180 -d
run_test() {
    echo "Running $*"
    docker compose exec -T checks python3 "$@"
}
run_test tests/admin_smoke.py
docker compose exec -T app sh -c '! command -v python3 && test "$(readlink /proc/1/exe)" = /app/oneqgis-server'
docker compose exec -T geojson sh -c '! command -v python3 && test "$(readlink /proc/1/exe)" = /worker'
run_test -m unittest discover -s tests -p "test_outbox.py" -v
for suite in plugin sync layer project socket; do
    run_test "tests/${suite}_smoke.py"
done
docker compose logs --no-color --no-log-prefix app | docker compose exec -T checks python3 tests/audit_smoke.py
curl -fsS --noproxy 127.0.0.1 -H "Host: 127.0.0.1:8765" "http://$(docker compose port app 8765)/ready"
