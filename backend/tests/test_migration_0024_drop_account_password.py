"""Upgrade and downgrade tests for migration 0024 (#224).

`accounts.password`, the local login's bcrypt hash, goes with the local
login. Rolling back adds the column back nullable and empty: NULL is "no
local password", which the local login of 0021–0023 refuses.
"""
from tests.migrations import alembic_output, connect, run_alembic, scratch_db  # noqa: F401  (fixture)

_REV_0023 = "0023_setup_completed"
_REV_0020 = "0020_account_email"


def _ok(proc):
    assert proc.returncode == 0, alembic_output(proc)


def _query(url, sql, params=()):
    conn = connect(url)
    try:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchall() if cur.description else []
    finally:
        conn.close()


def _columns(url):
    return {r[0]: r[1] for r in _query(
        url,
        "SELECT column_name, is_nullable FROM information_schema.columns "
        "WHERE table_name = 'accounts'",
    )}


def test_upgrade_drops_the_hash_and_keeps_the_account(scratch_db):
    _ok(run_alembic(scratch_db, "upgrade", _REV_0023))
    _query(scratch_db, (
        "INSERT INTO accounts (username, role, password, email) "
        "VALUES ('nimal', 'healthworker', '$2b$12$abcdefghijklmnopqrstuv', 'nimal@clinic.example')"
    ))
    _ok(run_alembic(scratch_db, "upgrade", "head"))
    assert "password" not in _columns(scratch_db)
    assert _query(scratch_db, "SELECT username, email FROM accounts") == [
        ("nimal", "nimal@clinic.example"),
    ]


def test_downgrade_adds_it_back_empty(scratch_db):
    _ok(run_alembic(scratch_db, "upgrade", "head"))
    _query(scratch_db, "INSERT INTO accounts (username, role) VALUES ('nimal', 'healthworker')")
    _ok(run_alembic(scratch_db, "downgrade", _REV_0023))
    assert _columns(scratch_db)["password"] == "YES"
    assert _query(scratch_db, "SELECT password FROM accounts") == [(None,)]


def test_downgrade_reaches_before_kratos(scratch_db):
    """0021's own downgrade gives a password-less account an unusable hash
    and makes the column NOT NULL again; it runs after this one's."""
    _ok(run_alembic(scratch_db, "upgrade", "head"))
    _query(scratch_db, (
        "INSERT INTO accounts (username, role, email) "
        "VALUES ('nimal', 'healthworker', 'nimal@clinic.example')"
    ))
    _ok(run_alembic(scratch_db, "downgrade", _REV_0020))
    assert _columns(scratch_db)["password"] == "NO"
    assert _query(scratch_db, "SELECT password FROM accounts") == [("!",)]
