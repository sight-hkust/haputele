#!/bin/sh
# Production database roles (#237, plan §8.2). Run by the playbook as the
# one-shot `db-init` service (docker-compose.prod.yml) before the Ory
# migrations, never by a plain `up`. Idempotent: it creates what's missing
# and sets the rest again, passwords included, so a rotated secret takes
# effect on the next run.
#
# Kratos and Hydra each get a login role that owns its own database and is
# not a superuser, and no other ordinary role may connect to their
# databases. A superuser still can, and the app connects as one until it
# gets its own role (#238); only then can't it read Kratos's password
# hashes. Connects as the superuser
# (PG* from the environment); the passwords come from the environment too,
# read with \getenv so they never appear in a command line.
set -eu

psql -X -q -v ON_ERROR_STOP=1 <<'SQL'
\getenv kratos_password KRATOS_DB_PASSWORD
\getenv hydra_password HYDRA_DB_PASSWORD

SELECT 'CREATE ROLE kratos' WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'kratos') \gexec
ALTER ROLE kratos LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD :'kratos_password';
SELECT 'CREATE DATABASE kratos OWNER kratos' WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'kratos') \gexec
ALTER DATABASE kratos OWNER TO kratos;
REVOKE ALL ON DATABASE kratos FROM PUBLIC;

SELECT 'CREATE ROLE hydra' WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'hydra') \gexec
ALTER ROLE hydra LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD :'hydra_password';
SELECT 'CREATE DATABASE hydra OWNER hydra' WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'hydra') \gexec
ALTER DATABASE hydra OWNER TO hydra;
REVOKE ALL ON DATABASE hydra FROM PUBLIC;
SQL
echo "db-init: kratos and hydra roles and databases are in place"
