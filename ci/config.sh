#!/bin/sh
set -euC
umask 077
docker run --rm python:3.13-slim python -c 'import secrets
for name in ("DB_PASSWORD","APP_PASSWORD","ADMIN_PASSWORD"):
    print(name+"="+secrets.token_hex(24))' >.env
