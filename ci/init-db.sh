#!/bin/sh
set -eu
psql -v ON_ERROR_STOP=1 -U postgres -d qcloud365 <<'SQL'
\getenv pw APP_PASSWORD
CREATE ROLE qcloud365_app LOGIN PASSWORD :'pw';
GRANT CREATE ON DATABASE qcloud365 TO qcloud365_app;
SQL
