#!/bin/sh
# Production database roles (#237, #238, plan §8.2). Run by the playbook as
# the one-shot `db-init` service (docker-compose.prod.yml) before the Ory
# migrations and before `up`, never by a plain `up`. Idempotent: it creates
# what's missing and sets the rest again, passwords included, so a rotated
# secret takes effect on the next run.
#
# The app, Kratos and Hydra each get a login role that isn't a superuser and
# owns its own database, and no other ordinary role may connect to that
# database. So the app's role can't read Kratos's password hashes, and
# Kratos's and Hydra's roles can't read the app's data. The superuser
# (POSTGRES_USER) is left to maintenance.
#
# Connects as the superuser to the app database (PG* from the environment).
# The roles' names and passwords come from the environment too, read with
# \getenv so they never appear in a command line.
set -eu

psql -X -q -v ON_ERROR_STOP=1 <<'SQL'
-- The first run takes each app table's lock to change its owner while the
-- running api still uses it. Waiting for a long transaction would stall
-- the deploy and queue every query behind it, so give up instead: the
-- playbook fails, nothing has changed hands (the transfer below is one
-- transaction), and a rerun tries again. Later runs change nothing and
-- take no table locks.
SET lock_timeout = '30s';

\getenv app_user APP_DB_USER
\getenv app_password APP_DB_PASSWORD
\getenv kratos_password KRATOS_DB_PASSWORD
\getenv hydra_password HYDRA_DB_PASSWORD

-- The app (#238). It owned nothing before: the superuser created the
-- database and, through the app's Alembic migrations, everything in it. So
-- the database, its schema and every object in it change hands, on a fresh
-- volume (where there's nothing yet) as on an existing one.
SELECT format('CREATE ROLE %I', :'app_user') WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = :'app_user') \gexec
ALTER ROLE :"app_user" LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD :'app_password';
SELECT format('ALTER DATABASE %I OWNER TO %I', current_database(), :'app_user') \gexec
SELECT format('REVOKE ALL ON DATABASE %I FROM PUBLIC', current_database()) \gexec
ALTER SCHEMA public OWNER TO :"app_user";

-- psql variables don't reach inside a DO block; a setting does.
SELECT set_config('haputele.app_user', :'app_user', false) \g /dev/null
DO $$
DECLARE
  app text := current_setting('haputele.app_user');
  r record;
BEGIN
  -- Tables, views and the like. A table takes its indexes, and the
  -- sequences its columns own, with it.
  FOR r IN
    SELECT c.oid::regclass AS name,
           CASE c.relkind WHEN 'v' THEN 'VIEW' WHEN 'm' THEN 'MATERIALIZED VIEW'
                          WHEN 'f' THEN 'FOREIGN TABLE' ELSE 'TABLE' END AS kind
    FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
      AND pg_get_userbyid(c.relowner) <> app
      AND NOT EXISTS (SELECT FROM pg_depend d WHERE d.classid = 'pg_class'::regclass
                      AND d.objid = c.oid AND d.deptype = 'e')
  LOOP
    EXECUTE format('ALTER %s %s OWNER TO %I', r.kind, r.name, app);
  END LOOP;

  -- Sequences no column owns.
  FOR r IN
    SELECT c.oid::regclass AS name
    FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = 'public' AND c.relkind = 'S'
      AND pg_get_userbyid(c.relowner) <> app
      AND NOT EXISTS (SELECT FROM pg_depend d WHERE d.classid = 'pg_class'::regclass
                      AND d.objid = c.oid AND d.deptype IN ('a', 'i', 'e'))
  LOOP
    EXECUTE format('ALTER SEQUENCE %s OWNER TO %I', r.name, app);
  END LOOP;

  -- Types of their own: enums, domains, ranges and standalone composites
  -- (a table's row type goes with the table).
  FOR r IN
    SELECT t.oid::regtype AS name,
           CASE t.typtype WHEN 'd' THEN 'DOMAIN' ELSE 'TYPE' END AS kind
    FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace
    LEFT JOIN pg_class c ON c.oid = t.typrelid
    WHERE n.nspname = 'public'
      AND (t.typtype IN ('e', 'd', 'r') OR (t.typtype = 'c' AND c.relkind = 'c'))
      AND pg_get_userbyid(t.typowner) <> app
      AND NOT EXISTS (SELECT FROM pg_depend d WHERE d.classid = 'pg_type'::regclass
                      AND d.objid = t.oid AND d.deptype = 'e')
  LOOP
    EXECUTE format('ALTER %s %s OWNER TO %I', r.kind, r.name, app);
  END LOOP;

  -- Functions and procedures (the consultation lock's trigger function),
  -- but not an extension's: pg_trgm's stay with the extension.
  FOR r IN
    SELECT p.oid::regprocedure AS name
    FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
    WHERE n.nspname = 'public'
      AND pg_get_userbyid(p.proowner) <> app
      AND NOT EXISTS (SELECT FROM pg_depend d WHERE d.classid = 'pg_proc'::regclass
                      AND d.objid = p.oid AND d.deptype = 'e')
  LOOP
    EXECUTE format('ALTER ROUTINE %s OWNER TO %I', r.name, app);
  END LOOP;
END
$$;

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
echo "db-init: the app, kratos and hydra roles and databases are in place"
