#!/bin/bash
set -euo pipefail
dir=$1
shift
test -f "$dir/benchmark.yaml"
cd "$dir"
docker compose run --rm --no-deps -T -v "$PWD/tls/server.crt:/tmp/ca.crt:ro" driver python3 -u - "$@" < "$OLDPWD/load.py"
