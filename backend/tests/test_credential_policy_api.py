"""API-level tests for the credential policy on the operating-account paths.

`test_credentials_service.py` covers the validators in isolation. This file
proves the rules actually reach the wire — that they are enforced by the
endpoints themselves and not merely by the browser, since the API is
directly reachable. The doctor write paths live in
`test_credential_policy_doctor_paths.py`.

Nobody types a password into the app (D28): creating an account,
resetting its password and first-run setup (#223) issue a setup code, and
the person chooses a password in Kratos, under Kratos's policy. So the
email is the only credential any path still sets:

    email    — trimmed and lowercased, then validated; the username is
               derived from it (D23), never typed

The local login, until #224 deletes it, still checks a stored password
verbatim, so accounts with one are seeded directly below. Login is
deliberately exempt from the policy: it *verifies* a credential, it never
*sets* policy. See services/credentials.py.

Coverage map:

    POST /setup/claim — email only
      test_setup_claim_rejects_malformed_email

    POST /accounts (admin | healthworker) — email only
      test_create_account_rejects_malformed_email
      test_create_account_email_policy_is_role_independent (both roles)
      test_create_account_derives_the_username_from_the_email

    POST /auth/login (until #224)
      test_login_does_not_trim_the_submitted_password
      test_login_does_not_validate_password_policy
      test_login_with_past_limit_password_is_invalid_credentials
"""
import pytest

from app.database import SessionLocal
from app.models import Account
from tests.setup_support import claim_body, sysadmin_signed_in


def _error_code(resp) -> str:
    return resp.json()["detail"]["error"]


def _csrf(client) -> dict[str, str]:
    token = client.cookies.get("csrf_token")
    assert token, "csrf_token cookie not set"
    return {"X-CSRF-Token": token}


def _init_and_login(client, seeded_setup_token):
    sysadmin_signed_in(client, seeded_setup_token)


def _seed_local_password(username: str, password: str) -> None:
    """An account with a local password, as one from before #220 has."""
    from app.security import hash_password

    db = SessionLocal()
    try:
        db.add(Account(
            username=username, email=f"{username}@clinic.example", role="admin",
            password=hash_password(password),
        ))
        db.commit()
    finally:
        db.close()


def _create_account(client, **overrides):
    body = {"email": "alice@clinic.example", "role": "admin"}
    body.update(overrides)
    return client.post("/accounts", json=body, headers=_csrf(client))


# ── email: the login identifier ───────────────────────────────────────


@pytest.mark.parametrize("email", ["alice", "al ice@clinic.example", "alice@printer.local"])
def test_create_account_rejects_malformed_email(client, seeded_setup_token, email):
    _init_and_login(client, seeded_setup_token)
    r = _create_account(client, email=email)
    assert r.status_code == 422
    assert _error_code(r) == "email_invalid"


def test_setup_claim_rejects_malformed_email(client, seeded_setup_token):
    """The very first account the system ever creates is covered too."""
    r = client.post("/setup/claim", json=claim_body(seeded_setup_token, "op s@clinic.example"))
    assert r.status_code == 422
    assert _error_code(r) == "email_invalid"


# ── POST /accounts: the email is the only credential ──────────────────


@pytest.mark.parametrize("role", ["admin", "healthworker"])
def test_create_account_email_policy_is_role_independent(client, seeded_setup_token, role):
    """One endpoint mints both operating roles off one request model, so
    the policy cannot differ between them — but only a test says so. The
    healthworker branch had no credential coverage at all before this.
    """
    _init_and_login(client, seeded_setup_token)

    bad_email = _create_account(client, email="al ice@clinic.example", role=role)
    assert bad_email.status_code == 422
    assert _error_code(bad_email) == "email_invalid"

    ok = _create_account(client, email=" Alice@Clinic.Example ", role=role)
    assert ok.status_code == 201, ok.text
    assert ok.json()["email"] == "alice@clinic.example"
    assert ok.json()["role"] == role


def test_create_account_derives_the_username_from_the_email(client, seeded_setup_token):
    """The email is lowercased (Kratos compares it that way) and the
    username derived from its local part (D23) is returned, since nobody
    typed it."""
    _init_and_login(client, seeded_setup_token)
    r = _create_account(client, email=" Bob.Smith_1@Clinic.Example ")
    assert r.status_code == 201, r.text
    assert r.json()["username"] == "bob.smith_1"
    assert r.json()["email"] == "bob.smith_1@clinic.example"

    db = SessionLocal()
    try:
        assert db.get(Account, "bob.smith_1").email == "bob.smith_1@clinic.example"
    finally:
        db.close()


# ── login performs NO transformation ──────────────────────────────────


def test_login_does_not_trim_the_submitted_password(client, initialized_system):
    """Login must send what was typed, verbatim.

    If login trimmed, the second request below would succeed — and that
    asymmetry (write untrimmed, login trimmed) is exactly what made a
    first-run account unable to authenticate at all.
    """
    _seed_local_password("ops", "pass word here")

    exact = client.post(
        "/auth/login", json={"username": "ops", "password": "pass word here"}
    )
    assert exact.status_code == 200

    padded = client.post(
        "/auth/login", json={"username": "ops", "password": " pass word here"}
    )
    assert padded.status_code == 401
    assert _error_code(padded) == "invalid_credentials"


def test_login_does_not_validate_password_policy(client, initialized_system):
    """A password that would be *rejected* at creation must still be
    *accepted for checking* at login — otherwise a rule change locks out
    every account that predates it. The response is a plain credential
    mismatch, never a policy complaint.
    """
    _seed_local_password("ops", "correct-horse-battery-staple")

    r = client.post("/auth/login", json={"username": "ops", "password": " short "})
    assert r.status_code == 401
    assert _error_code(r) == "invalid_credentials"


def test_login_with_past_limit_password_is_invalid_credentials(client, initialized_system):
    """bcrypt 5.0 raises on >72-byte input, so an unguarded login would 500
    for anyone who pastes an oversized password. verify_password's 4.x
    truncation fallback reduces it to the ordinary mismatch — same code and
    status as any wrong password, with no signal that it was unusual.
    """
    _seed_local_password("ops", "correct-horse-battery-staple")

    r = client.post("/auth/login", json={"username": "ops", "password": "p" * 100})
    assert r.status_code == 401
    assert _error_code(r) == "invalid_credentials"


# ── scope guard: non-credential fields keep their old behaviour ───────


def test_non_credential_fields_still_trim(client, seeded_setup_token):
    """fullName / contact are NOT credentials and must keep being trimmed
    by `_clean()`. Guards the boundary of the credential-policy change.
    """
    _init_and_login(client, seeded_setup_token)
    r = _create_account(client, email="dave@clinic.example", fullName="  Dave Smith  ", contact="  +94 77  ")
    assert r.status_code == 201, r.text

    roster = client.get("/accounts").json()
    dave = next(row for row in roster if row["username"] == "dave")
    assert dave["fullName"] == "Dave Smith"
    assert dave["contact"] == "+94 77"
