"""Upgrade and downgrade tests for migration 0019 (accounts.session_version).

Existing rows must get random starting values, not one shared value. A
downgrade drops the column; if the next upgrade gave every row the same
value again, a token minted before a password reset could match once more
and come back to life until it expired.
"""
from tests.migrations import alembic_output, connect, run_alembic, scratch_db  # noqa: F401  (fixture)

_REV_0018 = "0018_profile_betel_areca"
_NOT_A_HASH = "x-not-a-real-hash"
_USERNAMES = [f"user{i}" for i in range(8)]


def _seed(url: str, *, password_column: bool = True) -> None:
    """`password_column`: whether the schema still has `accounts.password`
    (0024 drops it)."""
    conn = connect(url)
    try:
        with conn.cursor() as cur:
            for username in _USERNAMES:
                if password_column:
                    cur.execute(
                        "INSERT INTO accounts (username, password, role) VALUES (%s, %s, %s)",
                        (username, _NOT_A_HASH, "healthworker"),
                    )
                else:
                    cur.execute(
                        "INSERT INTO accounts (username, role) VALUES (%s, %s)",
                        (username, "healthworker"),
                    )
    finally:
        conn.close()


def _session_versions(url: str) -> dict[str, int] | None:
    """None when the column is absent."""
    conn = connect(url)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT 1 FROM information_schema.columns "
                "WHERE table_name = 'accounts' AND column_name = 'session_version'"
            )
            if cur.fetchone() is None:
                return None
            cur.execute("SELECT username, session_version FROM accounts")
            return dict(cur.fetchall())
    finally:
        conn.close()


def _at_0018_with_rows(url: str) -> None:
    proc = run_alembic(url, "upgrade", _REV_0018)
    assert proc.returncode == 0, alembic_output(proc)
    _seed(url)


def _upgrade(url: str) -> None:
    proc = run_alembic(url, "upgrade", "head")
    assert proc.returncode == 0, alembic_output(proc)


def test_existing_rows_get_distinct_random_session_versions(scratch_db):
    _at_0018_with_rows(scratch_db)
    _upgrade(scratch_db)

    versions = _session_versions(scratch_db)
    assert sorted(versions) == _USERNAMES
    assert all(0 <= v < 2**30 for v in versions.values())
    # Eight draws from 2**30 values: a repeat means they weren't random.
    assert len(set(versions.values())) == len(_USERNAMES)


def test_a_downgrade_and_upgrade_does_not_restore_old_session_versions(scratch_db):
    _at_0018_with_rows(scratch_db)
    _upgrade(scratch_db)
    before = _session_versions(scratch_db)

    proc = run_alembic(scratch_db, "downgrade", _REV_0018)
    assert proc.returncode == 0, alembic_output(proc)
    assert _session_versions(scratch_db) is None

    _upgrade(scratch_db)
    after = _session_versions(scratch_db)
    assert sorted(after) == _USERNAMES
    assert all(after[name] != before[name] for name in _USERNAMES)


def test_rows_inserted_without_the_orm_get_random_values_too(scratch_db):
    _upgrade(scratch_db)
    _seed(scratch_db, password_column=False)
    versions = _session_versions(scratch_db)
    assert len(set(versions.values())) == len(_USERNAMES)


def test_upgrade_succeeds_with_usernames_grandfathered_by_0017(scratch_db):
    # 0017 leaves its whitespace constraint NOT VALID when old usernames
    # break it. A statement in 0019 that touched those rows through an
    # UPDATE would trip the constraint and stop the API from starting.
    proc = run_alembic(scratch_db, "upgrade", "0016_doctor_esignature")
    assert proc.returncode == 0, alembic_output(proc)
    conn = connect(scratch_db)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO accounts (username, password, role) VALUES (%s, %s, %s)",
                (" alice", _NOT_A_HASH, "healthworker"),
            )
    finally:
        conn.close()

    _upgrade(scratch_db)
    assert " alice" in _session_versions(scratch_db)
