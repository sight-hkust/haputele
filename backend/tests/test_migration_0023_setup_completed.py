"""Upgrade and downgrade tests for migration 0023 (#223).

`system_config.setup_completed_at`: a system the old wizard initialized
counts as complete, since that wizard signed the sys-admin in itself; an
uninitialized one stays unclaimed.
"""
from tests.migrations import alembic_output, connect, run_alembic, scratch_db  # noqa: F401  (fixture)

_REV_0022 = "0022_kratos_events"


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


def _row(url):
    return _query(url, "SELECT initialized_at, setup_completed_at FROM system_config WHERE id = 1")[0]


def test_an_initialized_system_counts_as_complete(scratch_db):
    _ok(run_alembic(scratch_db, "upgrade", _REV_0022))
    # system_config_initialized_complete: an initialized row has every field.
    _query(scratch_db, (
        "UPDATE system_config SET initialized_at = '2026-01-02T03:04:05Z', "
        "institute_name = 'X', institute_address_lines = '[\"a\"]'::jsonb, "
        "institute_contact_phone = 'p', institute_contact_email = 'e@x.com', "
        "app_timezone = 'UTC', export_timezone = 'UTC', master_consent_version = 'v1' "
        "WHERE id = 1"
    ))
    _ok(run_alembic(scratch_db, "upgrade", "head"))
    initialized_at, completed_at = _row(scratch_db)
    assert completed_at == initialized_at


def test_an_uninitialized_system_stays_unclaimed(scratch_db):
    _ok(run_alembic(scratch_db, "upgrade", "head"))
    assert _row(scratch_db) == (None, None)


def test_downgrade_drops_the_column(scratch_db):
    _ok(run_alembic(scratch_db, "upgrade", "head"))
    _ok(run_alembic(scratch_db, "downgrade", _REV_0022))
    columns = {r[0] for r in _query(
        scratch_db,
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'system_config'",
    )}
    assert "setup_completed_at" not in columns
    assert "initialized_at" in columns
