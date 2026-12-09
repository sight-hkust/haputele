"""Upgrade and downgrade tests for migration 0022 (#222).

- `accounts.sessions_revoked_at`: existing rows stay NULL (never accounted
  for, so reconcile signs them out once), new rows default to the insert.
- `accounts.own_password_write_at`.
- `auth_events` and its indexes.
- `notification_log.status` and `claimed_at`.
"""
from tests.migrations import alembic_output, connect, run_alembic, scratch_db  # noqa: F401  (fixture)

_REV_0021 = "0021_account_identity"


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


def test_existing_accounts_stay_null_and_new_ones_get_a_time(scratch_db):
    _ok(run_alembic(scratch_db, "upgrade", _REV_0021))
    _query(scratch_db, "INSERT INTO accounts (username, role) VALUES ('old', 'healthworker')")
    _ok(run_alembic(scratch_db, "upgrade", "head"))

    _query(scratch_db, "INSERT INTO accounts (username, role) VALUES ('new', 'healthworker')")
    rows = {r[0]: r[1] for r in _query(scratch_db, "SELECT username, sessions_revoked_at FROM accounts")}
    assert rows["old"] is None
    assert rows["new"] is not None


def test_auth_events_and_notification_status_are_created(scratch_db):
    _ok(run_alembic(scratch_db, "upgrade", "head"))
    assert {
        "id", "occurred_at", "event", "username", "kratos_identity_id", "actor",
        "reason", "detail", "ip", "request_id",
    } <= _columns(scratch_db, "auth_events")
    assert {"status", "claimed_at"} <= _columns(scratch_db, "notification_log")
    assert "own_password_write_at" in _columns(scratch_db, "accounts")
    indexes = {r[0] for r in _query(
        scratch_db, "SELECT indexname FROM pg_indexes WHERE tablename = 'auth_events'",
    )}
    assert {"auth_events_username_idx", "auth_events_occurred_at_idx", "auth_events_event_idx"} <= indexes
    # No foreign keys: the trail outlives an account.
    assert _query(
        scratch_db,
        "SELECT 1 FROM information_schema.table_constraints "
        "WHERE table_name = 'auth_events' AND constraint_type = 'FOREIGN KEY'",
    ) == []


def test_downgrade_removes_it_all_and_upgrade_comes_back(scratch_db):
    _ok(run_alembic(scratch_db, "upgrade", "head"))
    _ok(run_alembic(scratch_db, "downgrade", _REV_0021))
    assert not {"sessions_revoked_at", "own_password_write_at"} & _columns(scratch_db, "accounts")
    assert not {"status", "claimed_at"} & _columns(scratch_db, "notification_log")
    assert _columns(scratch_db, "auth_events") == set()
    _ok(run_alembic(scratch_db, "upgrade", "head"))
    assert {"sessions_revoked_at", "own_password_write_at"} <= _columns(scratch_db, "accounts")
