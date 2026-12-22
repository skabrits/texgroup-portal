#!/bin/sh
set -eu
# An isolated acceptance database uses just the standard image role.
if [ -z "${PORTAL_DB_USER:-}" ]; then exit 0; fi
# initdb invokes this only when provisioning an empty volume.
PORTAL_DB_PASSWORD=$(cat "$PORTAL_DB_PASSWORD_FILE")
export PORTAL_DB_PASSWORD
psql -X -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<'SQL'
\getenv app_user PORTAL_DB_USER
\getenv app_password PORTAL_DB_PASSWORD
\getenv app_database POSTGRES_DB
SET log_statement = 'none';
SET log_min_error_statement = 'panic';
SET log_min_duration_statement = -1;
CREATE ROLE :"app_user" LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION PASSWORD :'app_password';
ALTER DATABASE :"app_database" OWNER TO :"app_user";
REVOKE ALL ON DATABASE :"app_database" FROM PUBLIC;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
SQL
unset PORTAL_DB_PASSWORD
