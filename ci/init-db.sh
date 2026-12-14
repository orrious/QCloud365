#!/bin/sh
set -eu
psql -v ON_ERROR_STOP=1 -U postgres -d oneqgis <<'SQL'
\getenv pw APP_PASSWORD
CREATE ROLE oneqgis_app LOGIN PASSWORD :'pw';
GRANT CREATE ON DATABASE oneqgis TO oneqgis_app;
SQL
