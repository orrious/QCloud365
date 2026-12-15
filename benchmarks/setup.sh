#!/bin/bash
set -euo pipefail
umask 022
repo=$(realpath "${1:-..}")
dir=$(mktemp -d)
echo "$dir"
git -C "$repo" archive HEAD | tar xf - -C "$dir"
git -C "$repo" rev-parse HEAD > "$dir/commit"
cp benchmark.yaml benchmark.conf "$dir/"
cd "$dir"
sh ci/config.sh
cat >> .env <<ENV
COMPOSE_PROJECT_NAME=oneqgis-bench-$(date +%s)-$$
COMPOSE_FILE=compose.yaml:compose.local-db.yaml:benchmark.yaml
PUBLIC_URL=https://proxy
HOST_PORT=0
ONEQGIS_SCHEMAS=bench
ENV
mkdir tls
docker run --rm --entrypoint sh postgis/postgis:17-3.5 -ec 'cd /tmp; openssl req -x509 -nodes -days 1 -newkey rsa:2048 -subj /CN=proxy -addext subjectAltName=DNS:proxy -keyout server.key -out server.crt 2>/dev/null; tar cf - server.key server.crt' | tar xf - -C tls
docker compose up --build --wait --wait-timeout 180 -d
