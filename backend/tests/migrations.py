"""Scratch databases for migration tests.

`conftest._bootstrap_test_db` runs `alembic upgrade head` once, against a
database it just created, so it can't produce the states a migration has to
survive on a real deployment. A migration test instead provisions its own
scratch database, walks it to the revision before the one under test, seeds
rows, and runs alembic in a subprocess with `DATABASE_URL` pointed at the
scratch. `haputele_test` is never touched: every other test depends on its
schema.
"""
import os
import subprocess
import sys
import uuid
from pathlib import Path

import psycopg2
import pytest
from psycopg2 import sql

BACKEND_DIR = Path(__file__).resolve().parent.parent


def plain_url(url: str) -> str:
    """Strip the SQLAlchemy driver suffix so psycopg2 can parse the URL."""
    return url.replace("postgresql+psycopg2", "postgresql")


def connect(url: str):
    conn = psycopg2.connect(plain_url(url))
    conn.autocommit = True
    return conn


def run_alembic(url: str, *args: str) -> subprocess.CompletedProcess:
    """Run alembic against `url` in a subprocess.

    Deliberately no `check=True`: the exit code is often what's under test.
    `entrypoint.sh` runs `alembic upgrade head` under `set -e`, so a failing
    migration is an API crash loop.
    """
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=BACKEND_DIR,
        env={**os.environ, "DATABASE_URL": url},
        capture_output=True,
        text=True,
    )


def alembic_output(proc: subprocess.CompletedProcess) -> str:
    """Alembic logs to stderr; alembic's own output goes to stdout."""
    return f"{proc.stdout}\n{proc.stderr}"


@pytest.fixture
def scratch_db():
    """A throwaway database, dropped however the test ends.

    No Postgres-reachability guard: `_bootstrap_test_db` in conftest.py is
    session-scoped autouse and already skips the whole session when the
    server is down.
    """
    base = os.environ["DATABASE_URL"]
    name = f"haputele_mig_{uuid.uuid4().hex[:8]}"
    admin_url = base.rsplit("/", 1)[0] + "/postgres"
    scratch_url = base.rsplit("/", 1)[0] + "/" + name

    conn = connect(admin_url)
    try:
        with conn.cursor() as cur:
            cur.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    finally:
        conn.close()

    try:
        yield scratch_url
    finally:
        conn = connect(admin_url)
        try:
            with conn.cursor() as cur:
                # FORCE (PG13+) so a leaked connection can't leave the
                # database behind for the next run to collide with.
                cur.execute(
                    sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(
                        sql.Identifier(name)
                    )
                )
        finally:
            conn.close()
