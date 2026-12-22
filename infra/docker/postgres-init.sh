#!/bin/bash
# Creates the least-privilege roles and the atlas database on first start.
#   atlas_admin  superuser, bootstrap only, never used by the app or migrations
#   atlas_owner  owns the schema, runs migrations, no superuser
#   atlas_app    runtime role, no superuser, NOBYPASSRLS so row-level security always applies
set -euo pipefail

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres \
  -v owner_pw="$ATLAS_OWNER_PASSWORD" -v app_pw="$ATLAS_APP_PASSWORD" <<'SQL'
CREATE ROLE atlas_owner LOGIN PASSWORD :'owner_pw' NOSUPERUSER NOCREATEROLE NOBYPASSRLS;
CREATE ROLE atlas_app   LOGIN PASSWORD :'app_pw'   NOSUPERUSER NOCREATEROLE NOBYPASSRLS;
CREATE DATABASE atlas OWNER atlas_owner;
SQL

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname atlas <<'SQL'
REVOKE ALL ON DATABASE atlas FROM PUBLIC;
GRANT CONNECT ON DATABASE atlas TO atlas_app;
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT ALL ON SCHEMA public TO atlas_owner;
GRANT USAGE ON SCHEMA public TO atlas_app;
SQL
