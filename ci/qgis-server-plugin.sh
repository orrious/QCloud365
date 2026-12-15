#!/usr/bin/env bash
# Inside the Ubuntu integration container with a private test database cluster.
set -euo pipefail
work=$(mktemp -d)
cleanup() {
    # Ubuntu 26.04's FastCGI binary can fault on TERM even without plugins.
    # Stop only this disposable worker after its last request has finished.
    if [[ -n "${fcgi:-}" ]]; then kill -HUP "$fcgi" || true; wait "$fcgi" || true; fi
    if [[ -n "${proxy:-}" ]]; then kill "$proxy" || true; wait "$proxy" || true; fi
    rm -rf -- "$work"
}
trap cleanup EXIT
export ONEQGIS_QGIS_SERVER_URL=https://127.0.0.1:8768/oneqgis/render
export ONEQGIS_QGIS_SERVER_KEY_FILE="$work/plugin.key" ONEQGIS_QGIS_SERVER_CA_FILE=/tmp/test-tls/ca.crt
(umask 077 && openssl rand -hex 32 > "$ONEQGIS_QGIS_SERVER_KEY_FILE")
python3 -m zipfile -e dist/oneqgis_server.zip "$work/plugins"
echo '<qgis version="3.40.0"><title>Ordinary WMS</title><projectlayers/></qgis>' > "$work/ordinary.qgs"
bin=$(command -v qgis_mapserv.fcgi || find /usr -name qgis_mapserv.fcgi -print -quit)
test -x "$bin"
QT_QPA_PLATFORM=offscreen QGIS_SERVER_LOG_STDERR=1 QGIS_SERVER_LOG_LEVEL=2 \
    QGIS_PLUGINPATH="$work/plugins" QGIS_PROJECT_FILE="$work/ordinary.qgs" \
    spawn-fcgi -n -a 127.0.0.1 -p 8769 -- "$bin" &
fcgi=$!
nginx -c "$PWD/ci/qgis-server-plugin.conf" -g 'daemon off;' &
proxy=$!
ordinary() {
    curl -fsS --retry 8 --retry-connrefused --retry-delay 1 \
        'https://127.0.0.1:8768/ows?SERVICE=WMS&REQUEST=GetCapabilities&VERSION=1.3.0' > "$work/caps"
    grep -q WMS_Capabilities "$work/caps"
}
ordinary
python3 tests/qgis_server_auth.py
export PGDATABASE=oneqgis_maps_test
createdb "$PGDATABASE"
psql -X -v ON_ERROR_STOP=1 -c 'CREATE EXTENSION postgis'
ONEQGIS_SCHEMAS=survey_test ONEQGIS_PROJECT_SCHEMAS=survey_test REPLAY_DIR="$PGHOST" \
    timeout 120 python3 tests/maps_replay.py
cp "$work/caps" "$work/original"
ordinary
cmp "$work/caps" "$work/original"
dropdb "$PGDATABASE"
echo 'PASS: installed QGIS Server Plugin ZIP serves signed maps alongside unchanged ordinary WMS'

# Run OpenID and row-security checks against the same installed plugin.
export PGDATABASE=oneqgis_identity_test
createdb "$PGDATABASE"
psql -X -v ON_ERROR_STOP=1 -c "CREATE EXTENSION postgis"
ONEQGIS_TEST_BROWSER=1 timeout 150 xvfb-run -a -s '-screen 0 1080x760x24 -nolisten tcp' python3 tests/oidc_smoke.py
