"""Every migration runs as the app's own role, not a superuser (#238).

Production's api connects as `haputele_app`, a role that owns the app
database but isn't a superuser (deployment/ansible/files/init-databases.sh),
and its entrypoint runs `alembic upgrade head` as that role. Dev and CI
connect as the postgres image's superuser, so a migration that needs one
(an untrusted extension, ALTER SYSTEM, another role's object) would pass
here and crash-loop the api in production. This walks every migration on a
fresh database as such a role.
"""
import os
import uuid

import pytest
from psycopg2 import sql
from sqlalchemy.engine import make_url

from tests.migrations import alembic_output, connect, run_alembic


@pytest.fixture
def app_role_db():
    """A fresh database owned by a fresh login role without superuser,
    created by the test connection's superuser; both dropped afterwards."""
    base = make_url(os.environ["DATABASE_URL"])
    suffix = uuid.uuid4().hex[:8]
    role, password, name = f"haputele_app_{suffix}", uuid.uuid4().hex, f"haputele_mig_{suffix}"
    admin = connect(base.set(database="postgres").render_as_string(hide_password=False))
    try:
        with admin.cursor() as cur:
            cur.execute(
                sql.SQL("CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD {}").format(
                    sql.Identifier(role), sql.Literal(password)
                )
            )
            cur.execute(
                sql.SQL("CREATE DATABASE {} OWNER {}").format(sql.Identifier(name), sql.Identifier(role))
            )
        yield base.set(username=role, password=password, database=name).render_as_string(
            hide_password=False
        ), role
    finally:
        with admin.cursor() as cur:
            cur.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))
            cur.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role)))
        admin.close()


def test_every_migration_runs_without_a_superuser(app_role_db):
    url, role = app_role_db
    proc = run_alembic(url, "upgrade", "head")
    assert proc.returncode == 0, alembic_output(proc)

    conn = connect(url)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")
            assert cur.fetchone() == (False,)
            cur.execute(
                "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'public' AND pg_get_userbyid(c.relowner) <> %s",
                (role,),
            )
            assert cur.fetchone() == (0,), "every table, index and sequence is the app role's"
    finally:
        conn.close()
