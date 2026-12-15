#!/usr/bin/env bash
# The same entry point for a developer machine and GitHub Actions.
set -euo pipefail
cd "$(dirname "$0")/.."
work=$(mktemp -d)
container=
dex=
cleanup() {
  if [[ -n "$dex" ]]; then docker rm -f "$dex" >/dev/null; fi
  if [[ -n "$container" ]]; then docker rm -f "$container" >/dev/null; fi
  rm -rf -- "$work"
}
trap cleanup EXIT
image=ubuntu:26.04@sha256:a8417def3fc37c2d8cf513fe69ef871d415a45a27847779fae461c5047710edd
app=${QFIELD_APPIMAGE:-$work/QField.AppImage}
if [[ -z "${QFIELD_APPIMAGE:-}" ]]; then
  curl -fLsS --retry 3 https://github.com/opengisch/QField/releases/download/v4.4.1/qfield-v4.4.1-linux-x64.AppImage -o "$app"
fi
container=$(docker run -d --tmpfs /tmp:exec,size=1536m --tmpfs /var/cache/apt/archives:size=1024m --tmpfs /var/lib/apt/lists:size=512m --platform linux/amd64 "$image" sleep 1800)
docker exec "$container" mkdir /project
tar --exclude='__pycache__' -cf - ci native deploy dist tests seed qgis qfield layers integrations web extensions/qgis-server schema.sql |
  docker cp - "$container:/project"
docker exec -i "$container" sh -c 'cat > /tmp/QField.AppImage' < "$app"
docker exec "$container" chown -R ubuntu:ubuntu /project /tmp/QField.AppImage
# Run the independently released Dex binary and its own web UI on loopback.
dex=$(docker create ghcr.io/dexidp/dex@sha256:0881d3c9359b436d585b2061736ce271c100331e073be9178ef405ce5bf09557)
docker cp "$dex:/usr/local/bin/dex" - | docker exec -i "$container" tar -C /tmp -xf -
docker cp "$dex:/srv/dex/web" - | docker exec -i "$container" tar -C /tmp -xf -
docker exec -w /project "$container" bash ci/dependencies.sh
docker exec -w /project "$container" bash ci/test-cert.sh
docker exec -u ubuntu -w /project "$container" bash ci/test.sh
