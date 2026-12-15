#!/usr/bin/env bash
# Inside the Ubuntu container, as the unprivileged ubuntu user.
set -euo pipefail
source /etc/os-release
echo "$PRETTY_NAME"
[[ "$ID:$VERSION_ID" == ubuntu:26.04 ]]
export PATH="/usr/lib/postgresql/18/bin:$PATH" PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
unset PYTHONOPTIMIZE
work=$(mktemp -d)
export PGHOST="$work" PGDATABASE=oneqgis_test
cleanup() {
  if [[ -n "${renderer_pid:-}" ]]; then kill "$renderer_pid" || true; fi
  if [[ -n "${proxy_pid:-}" ]]; then kill "$proxy_pid" || true; fi
  if [[ -e "$work/db/postmaster.pid" ]]; then
    pg_ctl -D "$work/db" -m fast stop
  fi
  rm -rf -- "$work"
}
trap cleanup EXIT
echo 'f865f0b4f29e3d73c97e27f0bed5da1c1ccece3eb5cce320f8eaa5f119a630a6  /tmp/QField.AppImage' | sha256sum -c -
chmod +x /tmp/QField.AppImage
(cd "$work" && /tmp/QField.AppImage --appimage-extract >/dev/null)
export QFIELD="$work/squashfs-root/AppRun"
echo "Verified QField 4.4.1 Linux x64"
python3 -c 'from qgis.core import Qgis; print("QGIS",Qgis.QGIS_VERSION)'
REPLAY=1 bash native/app/build.sh
python3 tests/check_packages.py
python3 -m unittest discover -s tests -v
initdb -D "$work/db" --auth-local=peer --auth-host=reject --locale=C.UTF-8 >/dev/null
sed -i '1i hostssl all wizard_admin,wizard_password 127.0.0.1/32 scram-sha-256' "$work/db/pg_hba.conf"
sed -i '1i hostssl all wizard_app 127.0.0.1/32 cert' "$work/db/pg_hba.conf"
sed -i '1i hostssl all wizard_trust 127.0.0.1/32 trust' "$work/db/pg_hba.conf"
pg_ctl -D "$work/db" -l "$work/server.log" -o "-k $work -h 127.0.0.1 -c ssl=on -c ssl_ca_file=/tmp/test-tls/ca.crt -c ssl_cert_file=/tmp/test-tls/server.crt -c ssl_key_file=/tmp/test-tls/server.key" start || { cat "$work/server.log"; exit 1; }
run_replay() {
createdb "$PGDATABASE"
psql -X -v ON_ERROR_STOP=1 -c 'CREATE EXTENSION postgis' -c 'SELECT version(), postgis_lib_version()'
timeout 300 xvfb-run -a -s '-screen 0 1080x760x24 -nolisten tcp' python3 tests/replay.py
}

export PUBLIC_URL=https://127.0.0.1:8765
export TLS_CERT=/tmp/test-tls/server.crt TLS_KEY=/tmp/test-tls/server.key
PGDATABASE=postgres REPLAY_DIR="$work" timeout 60 python3 tests/database_setup.py
bash ci/existing-server.sh
export ONEQGIS_RENDERER_URL=http://127.0.0.1:8767
QT_QPA_PLATFORM=offscreen QGIS_SERVER_LOG_LEVEL=2 gunicorn --chdir extensions/qgis-server \
  --bind=127.0.0.1:8767 --workers=2 --no-control-socket --worker-class=sync gateway:application &
renderer_pid=$!
curl -fsS --retry 15 --retry-connrefused --retry-delay 1 "$ONEQGIS_RENDERER_URL/ready"
export PGDATABASE=oneqgis_maps_test
createdb "$PGDATABASE"
psql -X -v ON_ERROR_STOP=1 -c "CREATE EXTENSION postgis"
ONEQGIS_SCHEMAS=survey_test ONEQGIS_PROJECT_SCHEMAS=survey_test REPLAY_DIR="$work" \
  timeout 120 python3 tests/maps_replay.py

export PGDATABASE=oneqgis_identity_test
createdb "$PGDATABASE"
psql -X -v ON_ERROR_STOP=1 -c "CREATE EXTENSION postgis"
ONEQGIS_TEST_BROWSER=1 timeout 150 xvfb-run -a -s '-screen 0 1080x760x24 -nolisten tcp' python3 tests/oidc_smoke.py
kill "$renderer_pid"
unset renderer_pid ONEQGIS_RENDERER_URL
timeout 90 python3 tests/dex_smoke.py
export PGDATABASE=oneqgis_test
echo "Testing direct HTTPS"
run_replay

unset TLS_CERT TLS_KEY
export PGDATABASE=oneqgis_proxy_test
sed 's/127.0.0.1:8765/127.0.0.1:8766/' deploy/nginx.conf >/tmp/test-location.conf
nginx -c "$PWD/ci/proxy.conf" -g 'daemon off;' &
proxy_pid=$!
echo "Testing Nginx TLS termination"
run_replay
