#!/bin/sh
# Isolated bundled PostGIS only. The CA private key lives only in tmpfs.
set -eu
umask 077
if [ -f /server/ready ] || [ -f /client/ready ]; then
    test -f /server/ready && test -f /client/ready || exit 1
    cmp /client/ca.crt /server/ca.crt
    openssl verify -CAfile /server/ca.crt /client/client.crt /server/server.crt
    exit 0
fi
cd /tmp
openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -days 3650 \
    -subj '/CN=oneQGIS bundled database CA' -addext 'basicConstraints=critical,CA:TRUE' \
    -addext 'keyUsage=critical,keyCertSign,cRLSign' -keyout ca.key -out ca.crt
issue_certificate() {
    name=$1
    openssl req -new -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -subj "/CN=$2" \
        -keyout "/$name/$name.key" -out "$name.csr"
    printf '%s\n' 'basicConstraints=critical,CA:FALSE' "extendedKeyUsage=${name}Auth" > extensions
    if [ "$name" = server ]; then echo 'subjectAltName=DNS:db' >> extensions; fi
    openssl x509 -req -in "$name.csr" -CA ca.crt -CAkey ca.key -CAcreateserial -days 365 \
        -extfile extensions -out "/$name/$name.crt"
    cp ca.crt "/$name/ca.crt"
    chown "$3:$3" "/$name/"*.crt "/$name/$name.key"
}
issue_certificate server db 999
issue_certificate client oneqgis_app 10001
touch /server/ready /client/ready
