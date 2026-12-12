"""Upgrade and downgrade tests for migration 0026 (#262).

`accounts.sso_links`: existing accounts have accepted no link, new ones
start with none, and the downgrade drops the column without touching the
accounts.
"""
from tests.migrations import alembic_output, connect, run_alembic, scratch_db  # noqa: F401  (fixture)

_REV_0025 = "0025_institutions"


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


def _columns(url, table):
    return {r[0] for r in _query(
        url, "SELECT column_name FROM information_schema.columns WHERE table_name = %s", (table,),
    )}


def test_existing_accounts_have_accepted_no_link(scratch_db):
    _ok(run_alembic(scratch_db, "upgrade", _REV_0025))
    _query(scratch_db, "INSERT INTO accounts (username, role) VALUES ('nimal', 'healthworker')")
    _ok(run_alembic(scratch_db, "upgrade", "head"))

    assert _query(scratch_db, "SELECT username, sso_links FROM accounts") == [("nimal", [])]


def test_a_new_account_starts_with_none_and_can_hold_some(scratch_db):
    _ok(run_alembic(scratch_db, "upgrade", "head"))
    _query(scratch_db, "INSERT INTO accounts (username, role) VALUES ('nimal', 'healthworker')")
    _query(scratch_db, "UPDATE accounts SET sso_links = ARRAY['dev-clinic:sub-1']")
    assert _query(scratch_db, "SELECT sso_links FROM accounts") == [(["dev-clinic:sub-1"],)]


def test_downgrade_drops_it_and_upgrade_brings_it_back_empty(scratch_db):
    _ok(run_alembic(scratch_db, "upgrade", "head"))
    _query(
        scratch_db,
        "INSERT INTO accounts (username, role, sso_links) "
        "VALUES ('nimal', 'healthworker', ARRAY['dev-clinic:sub-1'])",
    )

    _ok(run_alembic(scratch_db, "downgrade", _REV_0025))
    assert "sso_links" not in _columns(scratch_db, "accounts")
    assert _query(scratch_db, "SELECT username FROM accounts") == [("nimal",)]

    _ok(run_alembic(scratch_db, "upgrade", "head"))
    assert _query(scratch_db, "SELECT sso_links FROM accounts") == [([],)]
