"""Upgrade and downgrade tests for migration 0025 (#261).

- `institutions`, with the constraints a row can check alone: a name unique
  ignoring case, a unique url-safe slug, lowercased email domains, and
  "SSO required" only with a provider.
- `accounts.institution_id`: existing accounts have none, and an
  institution that accounts belong to can't be deleted (RESTRICT).
"""
import psycopg2
import pytest

from tests.migrations import alembic_output, connect, run_alembic, scratch_db  # noqa: F401  (fixture)

_REV_0024 = "0024_drop_account_password"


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


def _institution(url, name="Clinic A", slug="clinic-a", **fields):
    columns = ["name", "slug", *fields]
    return _query(
        url,
        f"INSERT INTO institutions ({', '.join(columns)}) "
        f"VALUES ({', '.join(['%s'] * len(columns))}) RETURNING id",
        (name, slug, *fields.values()),
    )[0][0]


def test_existing_accounts_have_no_institution(scratch_db):
    _ok(run_alembic(scratch_db, "upgrade", _REV_0024))
    _query(scratch_db, "INSERT INTO accounts (username, role) VALUES ('nimal', 'healthworker')")
    _ok(run_alembic(scratch_db, "upgrade", "head"))

    assert {
        "id", "name", "slug", "email_domains", "kratos_provider_ids", "sso_required",
        "created_at", "updated_at",
    } <= _columns(scratch_db, "institutions")
    assert _query(scratch_db, "SELECT username, institution_id FROM accounts") == [("nimal", None)]


def test_a_new_institution_gets_its_defaults(scratch_db):
    _ok(run_alembic(scratch_db, "upgrade", "head"))
    institution_id = _institution(scratch_db)
    assert _query(
        scratch_db,
        "SELECT email_domains, kratos_provider_ids, sso_required, created_at IS NOT NULL, "
        "updated_at IS NOT NULL FROM institutions WHERE id = %s",
        (institution_id,),
    ) == [([], [], False, True, True)]


@pytest.mark.parametrize("fields, constraint", [
    ({"name": "CLINIC a", "slug": "other"}, "institutions_name_key"),
    ({"name": "Other", "slug": "clinic-a"}, "institutions_slug_key"),
    ({"name": "Other", "slug": "Not a slug"}, "institutions_slug_format"),
    ({"name": "  ", "slug": "blank"}, "institutions_name_not_blank"),
    ({"name": "Other", "slug": "other", "email_domains": ["Clinic.LK"]},
     "institutions_email_domains_lowercase"),
    ({"name": "Other", "slug": "other", "sso_required": True},
     "institutions_sso_needs_a_provider"),
])
def test_the_rows_constraints(scratch_db, fields, constraint):
    _ok(run_alembic(scratch_db, "upgrade", "head"))
    _institution(scratch_db, "Clinic A", "clinic-a")
    with pytest.raises(psycopg2.IntegrityError) as caught:
        _institution(scratch_db, **fields)
    assert caught.value.diag.constraint_name == constraint


def test_sso_required_with_a_provider_is_fine(scratch_db):
    _ok(run_alembic(scratch_db, "upgrade", "head"))
    _institution(scratch_db, sso_required=True, kratos_provider_ids=["clinic-a"])


def test_an_institution_with_accounts_cant_be_deleted(scratch_db):
    _ok(run_alembic(scratch_db, "upgrade", "head"))
    institution_id = _institution(scratch_db)
    _query(
        scratch_db,
        "INSERT INTO accounts (username, role, institution_id) VALUES ('nimal', 'healthworker', %s)",
        (institution_id,),
    )
    with pytest.raises(psycopg2.IntegrityError) as caught:
        _query(scratch_db, "DELETE FROM institutions WHERE id = %s", (institution_id,))
    assert caught.value.diag.constraint_name == "accounts_institution_id_fkey"

    _query(scratch_db, "UPDATE accounts SET institution_id = NULL")
    _query(scratch_db, "DELETE FROM institutions WHERE id = %s", (institution_id,))
    assert _query(scratch_db, "SELECT username FROM accounts") == [("nimal",)]


def test_downgrade_removes_it_all_and_upgrade_comes_back(scratch_db):
    _ok(run_alembic(scratch_db, "upgrade", "head"))
    institution_id = _institution(scratch_db)
    _query(
        scratch_db,
        "INSERT INTO accounts (username, role, institution_id) VALUES ('nimal', 'healthworker', %s)",
        (institution_id,),
    )

    _ok(run_alembic(scratch_db, "downgrade", _REV_0024))
    assert "institution_id" not in _columns(scratch_db, "accounts")
    assert _columns(scratch_db, "institutions") == set()
    assert _query(scratch_db, "SELECT username FROM accounts") == [("nimal",)]

    _ok(run_alembic(scratch_db, "upgrade", "head"))
    assert "institution_id" in _columns(scratch_db, "accounts")
    assert _query(scratch_db, "SELECT institution_id FROM accounts") == [(None,)]
