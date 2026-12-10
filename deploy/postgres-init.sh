#!/usr/bin/env bash
set -euo pipefail

psql -v ON_ERROR_STOP=1 \
     -v migrator_pwd="${POSTGRES_MIGRATOR_PASSWORD:?POSTGRES_MIGRATOR_PASSWORD manquant}" \
     -v runtime_pwd="${POSTGRES_RUNTIME_PASSWORD:?POSTGRES_RUNTIME_PASSWORD manquant}" \
     --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<'EOSQL'
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_migrator') THEN
        CREATE ROLE app_migrator LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE BYPASSRLS;
    ELSE
        ALTER ROLE app_migrator WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE BYPASSRLS;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_runtime') THEN
        CREATE ROLE app_runtime LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
    ELSE
        ALTER ROLE app_runtime WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
    END IF;
END
$$;

ALTER ROLE app_migrator WITH PASSWORD :'migrator_pwd';
ALTER ROLE app_runtime WITH PASSWORD :'runtime_pwd';
EOSQL

configurer_base() {
    local cible="$1"
    psql -v ON_ERROR_STOP=1 -v cible="$cible" --username "$POSTGRES_USER" --dbname "postgres" <<'EOSQL'
SELECT format('ALTER DATABASE %I OWNER TO app_migrator;', :'cible') \gexec
SELECT format('REVOKE ALL ON DATABASE %I FROM PUBLIC;', :'cible') \gexec
SELECT format('GRANT CONNECT, TEMP ON DATABASE %I TO app_runtime;', :'cible') \gexec
EOSQL

    psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$cible" <<'EOSQL'
ALTER SCHEMA public OWNER TO app_migrator;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO app_runtime;
ALTER DEFAULT PRIVILEGES FOR ROLE app_migrator IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO app_runtime;
ALTER DEFAULT PRIVILEGES FOR ROLE app_migrator IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO app_runtime;
EOSQL
}

configurer_base "$POSTGRES_DB"

if [[ -n "${POSTGRES_TEST_DB:-}" ]]; then
    psql -v ON_ERROR_STOP=1 -v test_db="$POSTGRES_TEST_DB" --username "$POSTGRES_USER" --dbname "postgres" <<'EOSQL'
SELECT format('CREATE DATABASE %I OWNER app_migrator;', :'test_db')
WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = :'test_db') \gexec
EOSQL
    configurer_base "$POSTGRES_TEST_DB"
fi
