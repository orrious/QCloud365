#!/usr/bin/env bash
# Run only from an isolated checkout. config.sh refuses to replace an existing .env.
set -euo pipefail
cd "$(dirname "$0")/.."
unset PUBLIC_URL DB_PASSWORD COMPOSE_ENV_FILES
export COMPOSE_PROJECT_NAME="oneqgisci-$(date +%s)-$$-$RANDOM"
export COMPOSE_FILE=compose.yaml:compose.local-db.yaml:compose.plugins.yaml:compose.ci.yaml HOST_PORT=0
export ONEQGIS_SCHEMAS=survey_test ONEQGIS_PROJECT_SCHEMAS=survey_test
export ONEQGIS_PROJECT_EDITORS=office,integration
# The plugin overlay must never add another QGIS Server service.
[[ $(docker compose -f compose.yaml config --services) == app ]]
[[ $(ONEQGIS_QGIS_SERVER_URL=https://maps.example.org/oneqgis/render \
    docker compose -f compose.yaml -f compose.qgis-plugin.yaml config --services) == app ]]
echo 'PASS: QGIS Server Plugin only configures the existing app service'
sh ci/config.sh
TEST_ADMIN_SECRET=$(sh ci/config.sh --test-secret)
export TEST_ADMIN_SECRET
mapfile -t settings < .env
[[ $(stat -c %a .env) == 600 && ${#settings[@]} == 1 ]]
[[ ${settings[0]} =~ ^DB_PASSWORD=[0-9a-f]{48}$ ]]
[[ ${settings[0]#*=} != "$TEST_ADMIN_SECRET" && $TEST_ADMIN_SECRET =~ ^[0-9a-f]{48}$ ]]
if sh ci/config.sh >/dev/null 2>&1; then
    echo 'Configuration replaced an existing .env' >&2
    exit 1
fi
printf '%s\n' "${settings[@]}" | cmp -s - .env
unset settings
echo 'PASS: native configuration and overwrite protection'
cleanup() {
    if (( $? != 0 )); then docker compose ps -a || true; fi
    docker compose down --volumes --rmi local
}
trap cleanup EXIT
docker compose up --build --wait --wait-timeout 180 -d
# Compare both resolvers with the actual PostGIS address on the isolated CI network.
db_ip=$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$(docker compose ps -q db)")
[[ -n "$db_ip" ]]
docker compose exec -T app getent ahostsv4 db | awk '{print $1}' | grep -Fx "$db_ip" >/dev/null
docker compose exec -T app dig +short db A | grep -Fx "$db_ip" >/dev/null
docker compose exec -T app ip route get "$db_ip"
docker compose exec -T app ping -c 1 -W 3 db
docker compose exec -T app pg_isready -h db -p 5432 -d oneqgis -U oneqgis_app -t 5
echo 'PASS: app resolver, DNS, routing, unprivileged ping and PostgreSQL readiness'
docker compose exec -T -u postgres db psql -X -v ON_ERROR_STOP=1 -d oneqgis <ci/check-db-mtls.sql
echo 'PASS: passwordless service role and active client certificates'
run_test() {
    echo "Running $*"
    docker compose exec -T checks python3 "$@"
}
docker compose logs --no-color --no-log-prefix app | docker compose exec -T checks python3 tests/setup_smoke.py
# The audit test reads both startups from the same container's Docker log.
app_id=$(docker compose ps -q app)
docker compose stop checks app
docker compose up --no-build --no-recreate --wait --wait-timeout 90 -d
if [[ -z "$app_id" || $(docker compose ps -q app) != "$app_id" ]]; then
    echo 'App container was replaced during the restart test' >&2
    exit 1
fi
run_test tests/empty_smoke.py
run_test tests/load_fixture.py
run_test tests/admin_smoke.py
docker compose exec -T app sh -c '! command -v python && ! command -v python3 && test ! -e /app/seed/points.gpkg && test ! -e /app/tests && test "$(readlink /proc/1/exe)" = /app/oneqgis-server'
docker compose exec -T geojson sh -c '! command -v python && ! command -v python3 && test "$(readlink /proc/1/exe)" = /worker'
echo 'PASS: native server and worker without Python'
run_test -m unittest discover -s tests -p "test_outbox.py" -v
for suite in plugin sync layer project catalog socket; do
    run_test "tests/${suite}_smoke.py"
done
run_test tests/sources_smoke.py prepare
docker compose exec -T -u postgres db psql -X -v ON_ERROR_STOP=1 -d oneqgis <<'SQL'
CREATE TABLE public.qgis_projects (name varchar PRIMARY KEY, metadata jsonb, content bytea);
INSERT INTO public.qgis_projects SELECT 'Survey',metadata,content FROM survey_test.qgis_projects WHERE name='Source fixture';
GRANT SELECT ON public.qgis_projects TO oneqgis_app;
CREATE TABLE public.sites (id integer PRIMARY KEY, shape geometry(Point,4326));
INSERT INTO public.sites VALUES (1, ST_SetSRID(ST_Point(1,2),4326));
CREATE TABLE public.unselected (id integer PRIMARY KEY, shape geometry(Point,4326));
CREATE TABLE public.restricted (id integer PRIMARY KEY, shape geometry(Point,4326));
GRANT SELECT, TRIGGER ON public.sites,public.unselected TO oneqgis_app;
GRANT SELECT ON public.restricted TO oneqgis_app;
SQL
run_test tests/sources_smoke.py
for source in Fellsmere Appenine; do
    docker compose exec -T -u postgres db createdb "$source"
    docker compose exec -T -u postgres db psql -X -v ON_ERROR_STOP=1 -d "$source" <<'SQL'
CREATE EXTENSION postgis;
CREATE SCHEMA oneqgis AUTHORIZATION oneqgis_app;
CREATE TABLE public.roads (id int PRIMARY KEY, name text, shape geometry(Point,4326));
INSERT INTO public.roads VALUES (1,current_database(),ST_SetSRID(ST_Point(1,2),4326));
GRANT SELECT,UPDATE,TRIGGER ON public.roads TO oneqgis_app;
CREATE TABLE public.qgis_projects (name text PRIMARY KEY, metadata jsonb, content bytea);
GRANT SELECT,INSERT ON public.qgis_projects TO oneqgis_app;
SQL
done
run_test tests/multidb_smoke.py
docker compose stop checks app
docker compose up --no-build --no-recreate --wait --wait-timeout 90 -d
run_test tests/sources_smoke.py restart
run_test tests/multidb_smoke.py restart
docker compose logs --no-color --no-log-prefix app | docker compose exec -T checks python3 tests/audit_smoke.py
curl -fsS --noproxy 127.0.0.1 -H "Host: 127.0.0.1:8765" "http://$(docker compose port app 8765)/ready"
