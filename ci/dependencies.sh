#!/usr/bin/env bash
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
# Some mirror errors (including 502s) outlast apt's own short retries. Keep
# the container and its verified archives for a bounded second/third attempt.
install_test_packages() {
  local delay
  for delay in 0 10 30; do
    sleep "$delay"
    if apt-get -o Acquire::Retries=3 "$@"; then return 0; fi
  done
  return 1
}
install_test_packages update
install_test_packages install -y --no-install-recommends \
  g++ libsqlite3-dev libzip-dev libpugixml-dev libcurl4-openssl-dev libwslay-dev libpq-dev libboost-dev libssl-dev nlohmann-json3-dev python3-qgis python3-cryptography python3-bcrypt python3-psycopg2 python3-wsproto python3-pyqt5.qtwebsockets postgresql postgresql-18-postgis-3 \
  xvfb xauth fonts-dejavu-core libxkbcommon-x11-0 libxcb-cursor0 \
  libpulse0 libgl1-mesa-dri libnss3 libasound2t64 libfuse2t64 libegl1 libopengl0 ca-certificates curl openssl nginx spawn-fcgi qgis-server-wms python3-pyqt5.qtwebengine
