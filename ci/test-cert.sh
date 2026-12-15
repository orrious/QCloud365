#!/usr/bin/env bash
# Run as root only in the disposable Ubuntu test container.
set -euo pipefail
mkdir -p /tmp/test-tls
cd /tmp/test-tls
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=oneQGIS-Test-CA \
  -addext 'basicConstraints=critical,CA:TRUE' -addext 'keyUsage=critical,keyCertSign,cRLSign' \
  -keyout ca.key -out ca.crt 2>/dev/null
openssl req -new -newkey rsa:2048 -nodes -subj /CN=localhost -keyout server.key -out server.csr 2>/dev/null
cat >extensions <<'EXT'
basicConstraints=critical,CA:FALSE
subjectAltName=IP:127.0.0.1,DNS:localhost
keyUsage=critical,digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
EXT
openssl x509 -req -in server.csr -CA ca.crt -CAkey ca.key -CAcreateserial -days 1 \
  -extfile extensions -out server.crt
chown ubuntu:ubuntu server.key
cp ca.crt /usr/local/share/ca-certificates/oneqgis-test.crt
update-ca-certificates
# Distinct identities exercise both the valid and wrong common name cases.
for role in wizard_app wrong_identity; do
  openssl req -new -newkey rsa:2048 -nodes -subj "/CN=$role" \
    -keyout "$role.key" -out "$role.csr" 2>/dev/null
  printf '%s\n' 'basicConstraints=critical,CA:FALSE' 'extendedKeyUsage=clientAuth' >client-extensions
  openssl x509 -req -in "$role.csr" -CA ca.crt -CAkey ca.key -CAcreateserial -days 1 \
    -extfile client-extensions -out "$role.crt"
  chmod 600 "$role.key"
  chown ubuntu:ubuntu "$role.key"
done
