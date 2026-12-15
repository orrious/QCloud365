#!/bin/sh
set -euC
umask 077
if [ "$#" -eq 0 ]; then
    if [ -e .env ] || [ -L .env ]; then
        echo 'Refusing to replace .env' >&2
        exit 1
    fi
elif [ "$#" -ne 1 ] || [ "$1" != --test-secret ]; then
    echo 'Usage: sh ci/config.sh [--test-secret]' >&2
    exit 2
fi
image=$(docker build --quiet --target config "$(dirname "$0")/..")
generate_oneqgis_secrets() {
    docker run --rm --log-driver none --network none --read-only --cap-drop ALL "$image" "$@"
}
if [ "$#" -eq 1 ]; then
    generate_oneqgis_secrets --test-secret
else
    # Do not leave an empty .env behind if the build or generator fails.
    config=$(generate_oneqgis_secrets)
    printf '%s\n' "$config" >.env
fi
