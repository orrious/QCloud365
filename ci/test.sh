#!/usr/bin/env bash
# Inside the Ubuntu container, as the unprivileged ubuntu user.
set -euo pipefail
source /etc/os-release
echo "$PRETTY_NAME"
[[ "$ID:$VERSION_ID" == ubuntu:26.04 ]]
export PATH="/usr/lib/postgresql/18/bin:$PATH" PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
unset PYTHONOPTIMIZE
work=$(mktemp -d)
export PGHOST="$work" PGDATABASE=qcloud365_test
cleanup() {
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
python3 -m unittest discover -s tests -v
initdb -D "$work/db" --auth-local=peer --auth-host=reject --locale=C.UTF-8 >/dev/null
pg_ctl -D "$work/db" -l "$work/server.log" -o "-k $work -h ''" start || { cat "$work/server.log"; exit 1; }
createdb "$PGDATABASE"
psql -X -v ON_ERROR_STOP=1 -c 'CREATE EXTENSION postgis' -c 'SELECT version(), postgis_lib_version()'
timeout 180 xvfb-run -a -s '-screen 0 1080x760x24 -nolisten tcp' python3 tests/replay.py
