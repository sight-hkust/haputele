"""Upgrade and downgrade tests for migration 0024 (#224).

`accounts.password`, the local login's bcrypt hash, goes with the local
login, and the upgrade names the accounts that lose their only sign-in.
Rolling back adds the column back holding '!', which no password matches.
"""
from tests.migrations import alembic_output, connect, run_alembic, scratch_db  # noqa: F401  (fixture)

_REV_0023 = "0023_setup_completed"
_REV_0020 = "0020_account_email"
_REV_0016 = "0016_doctor_esignature"
_HASH = "$2b$12$abcdefghijklmnopqrstuv"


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
        "VALUES ('nimal', 'healthworker', %s, 'nimal@clinic.example')"
    ), (_HASH,))
    proc = run_alembic(scratch_db, "upgrade", "head")
    _ok(proc)
    assert "password" not in _columns(scratch_db)
    assert _query(scratch_db, "SELECT username, email FROM accounts") == [
        ("nimal", "nimal@clinic.example"),
    ]


def test_the_upgrade_names_accounts_that_lose_their_only_sign_in(scratch_db):
    """Before #220: a local hash and no Kratos identity. Hard cutover, so
    they're not migrated, but the operator is told to reset them."""
    _ok(run_alembic(scratch_db, "upgrade", _REV_0023))
    _query(scratch_db, (
        "INSERT INTO accounts (username, role, password) VALUES "
        "('legacy_hw', 'healthworker', %s), "
        "('new_hw', 'healthworker', NULL), "
        "('unusable', 'healthworker', '!')"
    ), (_HASH,))
    _query(scratch_db, (
        "INSERT INTO accounts (username, role, password, kratos_identity_id) "
        "VALUES ('migrated', 'admin', %s, gen_random_uuid())"
    ), (_HASH,))
    proc = run_alembic(scratch_db, "upgrade", "head")
    _ok(proc)
    out = alembic_output(proc)
    assert "NEED A PASSWORD RESET" in out
    assert "'legacy_hw' (healthworker)" in out
    for kept_out in ("new_hw", "unusable", "migrated"):
        assert kept_out not in out


def test_a_clean_upgrade_warns_about_nothing(scratch_db):
    proc = run_alembic(scratch_db, "upgrade", "head")
    _ok(proc)
    assert "NEED A PASSWORD RESET" not in alembic_output(proc)


def test_downgrade_adds_it_back_unusable(scratch_db):
    _ok(run_alembic(scratch_db, "upgrade", "head"))
    _query(scratch_db, "INSERT INTO accounts (username, role) VALUES ('nimal', 'healthworker')")
    _ok(run_alembic(scratch_db, "downgrade", _REV_0023))
    assert _columns(scratch_db)["password"] == "YES"
    assert _query(scratch_db, "SELECT password FROM accounts") == [("!",)]
    # No default left behind: a row inserted at 0023 has no password.
    _query(scratch_db, "INSERT INTO accounts (username, role) VALUES ('sena', 'healthworker')")
    assert _query(scratch_db, "SELECT password FROM accounts WHERE username = 'sena'") == [(None,)]


def test_downgrade_past_kratos_keeps_usernames_0017_grandfathered(scratch_db):
    """0017 leaves its whitespace CHECK NOT VALID when old usernames break
    it, and an UPDATE of such a row trips it. The downgrade must not
    update them, nor leave 0021's downgrade anything to update."""
    _ok(run_alembic(scratch_db, "upgrade", _REV_0016))
    _query(scratch_db, (
        "INSERT INTO accounts (username, role, password) VALUES (' alice', 'healthworker', %s)"
    ), (_HASH,))
    _ok(run_alembic(scratch_db, "upgrade", "head"))
    _ok(run_alembic(scratch_db, "downgrade", _REV_0020))
    assert _query(scratch_db, "SELECT username, password FROM accounts") == [(" alice", "!")]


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
