#!/bin/bash
set -euo pipefail
dir=$1
shift
test -f "$dir/benchmark.yaml"
install -m 0644 load.py "$dir/load.py"
cd "$dir"
docker compose logs --no-log-prefix --no-color app |
  docker compose run --rm --no-deps -T -v "$PWD/tls/server.crt:/tmp/ca.crt:ro" \
    -v "$PWD/load.py:/tmp/load.py:ro" driver python3 -u /tmp/load.py "$@"
