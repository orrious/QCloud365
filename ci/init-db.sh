#!/bin/sh
set -eu
psql -v ON_ERROR_STOP=1 -U postgres -d oneqgis <<'SQL'
CREATE ROLE oneqgis_app LOGIN PASSWORD NULL;
GRANT CREATE ON DATABASE oneqgis TO oneqgis_app;
SQL
