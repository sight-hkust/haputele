"""API-level tests for the credential policy on the operating-account paths.

`test_credentials_service.py` covers the validators in isolation. This file
proves the rules actually reach the wire — that they are enforced by the
endpoints themselves and not merely by the browser, since the API is
directly reachable. The doctor write paths live in
`test_credential_policy_doctor_paths.py`.

Since #220 nobody types a password into the app except the first-run
sys-admin (until #223): creating an account and resetting its password
issue a setup code, and the person chooses a password in Kratos, under
Kratos's policy (D28). So the email is the only credential every path
still sets, and the password rules below are checked on the one path that
still takes a password, `/setup/initialize`.

The two rules differ deliberately:

    email    — trimmed and lowercased, then validated; the username is
               derived from it (D23), never typed
    password — no leading/trailing whitespace; internal whitespace allowed

And login is deliberately exempt from both: it *verifies* a credential, it
never *sets* policy. See services/credentials.py.

The password path is checked for four things:

    A1  edge whitespace refused, with a specific code
    A2  an internal-whitespace passphrase accepted AND usable at login,
        while its trimmed variant is refused
    A3  weak/short reported with the same codes and the same minimum
        everywhere
    A4  the stored value byte-identical to what was submitted

Coverage map:

    /setup/initialize
      email  test_setup_initialize_rejects_malformed_email
      A1     test_setup_initialize_rejects_edge_whitespace_password
      A2     test_setup_initialize_stores_credentials_verbatim
      A3     test_setup_initialize_rejects_short_password (min == 10)
             test_setup_initialize_rejects_weak_password
             test_setup_initialize_rejects_password_past_bcrypt_byte_limit
      A4     test_setup_initialize_stores_credentials_verbatim

    POST /accounts (admin | healthworker) — email only
      test_create_account_rejects_malformed_email
      test_create_account_email_policy_is_role_independent (both roles)
      test_create_account_derives_the_username_from_the_email
"""
import pytest

from app.database import SessionLocal
from app.models import Account
from app.services.credentials import MAX_PASSWORD_LEN

# A passphrase: internal whitespace, no edges. Must survive every path.
_PASSPHRASE = "correct horse battery"


def _error_code(resp) -> str:
    return resp.json()["detail"]["error"]


def _csrf(client) -> dict[str, str]:
    token = client.cookies.get("csrf_token")
    assert token, "csrf_token cookie not set"
    return {"X-CSRF-Token": token}


def _init_body(email="ops@clinic.example", password="correct-horse-battery-staple") -> dict:
    return {
        "sysAdmin": {"email": email, "password": password},
        "instituteIdentity": {
            "name": "HapuTele Demo Clinic",
            "addressLines": ["12 Test Lane"],
            "contactPhone": "+94 11 555 0100",
            "contactEmail": "ops@example.com",
        },
        "appTimezone": "Asia/Colombo",
        "exportTimezone": "Asia/Colombo",
        "masterConsentVersion": "v1",
    }


def _init_and_login(client, seeded_setup_token):
    r = client.post("/setup/verify-token", json={"token": seeded_setup_token})
    assert r.status_code == 200
    setup_token = r.json()["setupSessionToken"]
    r = client.post(
        "/setup/initialize",
        json=_init_body(),
        headers={"Authorization": f"Bearer {setup_token}"},
    )
    assert r.status_code == 201, r.text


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


def test_setup_initialize_rejects_malformed_email(client, seeded_setup_token):
    """The very first account the system ever creates is covered too."""
    r = client.post("/setup/verify-token", json={"token": seeded_setup_token})
    setup_token = r.json()["setupSessionToken"]
    r = client.post(
        "/setup/initialize",
        json=_init_body(email="op s@clinic.example"),
        headers={"Authorization": f"Bearer {setup_token}"},
    )
    assert r.status_code == 422
    assert _error_code(r) == "email_invalid"


# ── POST /setup/initialize: the one path that still takes a password ──


def _initialize(client, seeded_setup_token, **overrides):
    r = client.post("/setup/verify-token", json={"token": seeded_setup_token})
    setup_token = r.json()["setupSessionToken"]
    return client.post(
        "/setup/initialize",
        json=_init_body(**overrides),
        headers={"Authorization": f"Bearer {setup_token}"},
    )


def test_setup_initialize_rejects_edge_whitespace_password(client, seeded_setup_token):
    r = _initialize(client, seeded_setup_token, password="correct-horse-battery ")
    assert r.status_code == 422, r.text
    assert _error_code(r) == "password_whitespace"


def test_setup_initialize_rejects_short_password(client, seeded_setup_token):
    r = _initialize(client, seeded_setup_token, password="short")
    assert r.status_code == 422, r.text
    body = r.json()["detail"]
    assert body["error"] == "setup_password_too_short"
    assert body.get("min") == 10


def test_setup_initialize_rejects_weak_password(client, seeded_setup_token):
    """Weak runs before length, so a known-bad base reports as weak even
    when it would also pass the minimum."""
    r = _initialize(client, seeded_setup_token, password="Administrator")
    assert r.status_code == 422, r.text
    assert _error_code(r) == "setup_password_weak"


def test_setup_initialize_stores_credentials_verbatim(client, seeded_setup_token):
    """The sys-admin is the one account that cannot be recreated if it is
    unreachable — there is no other operator to reset it."""
    r = _initialize(client, seeded_setup_token, email="ops@clinic.example", password=_PASSPHRASE)
    assert r.status_code == 201, r.text

    db = SessionLocal()
    try:
        assert db.get(Account, "ops") is not None  # byte-identical key lookup
    finally:
        db.close()

    client.post("/auth/logout", headers=_csrf(client))
    assert client.post(
        "/auth/login", json={"username": "ops", "password": _PASSPHRASE},
    ).status_code == 200

    client.post("/auth/logout", headers=_csrf(client))
    squashed = client.post(
        "/auth/login",
        json={"username": "ops", "password": _PASSPHRASE.replace(" ", "")},
    )
    assert squashed.status_code == 401


def test_setup_initialize_422_does_not_echo_the_submitted_password(client, seeded_setup_token):
    """Pydantic reports the rejected value under `input`. For a credential
    that puts the secret in the response body, and from there into devtools,
    proxy logs and error sinks. See _redact_secret_inputs in main.py; the
    nested loc ("body", "sysAdmin", "password") is the case it has to find.
    """
    r = _initialize(client, seeded_setup_token, password=99999999999999)
    assert r.status_code == 422
    assert _error_code(r) == "validation_failed"
    assert "99999999999999" not in r.text
    assert "<redacted>" in r.text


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


# ── bcrypt 5.0: passwords past 72 UTF-8 bytes ─────────────────────────


def test_setup_initialize_rejects_password_past_bcrypt_byte_limit(client, seeded_setup_token):
    """bcrypt 5.0's hashpw raises past 72 UTF-8 bytes (4.x silently
    truncated), so an unguarded value here would be a 500. The policy gate
    must answer 422 before the hasher ever sees the value. The setup wizard
    is the last write path that hashes a password; test_credentials_service.py
    pins the validator.
    """
    r = _initialize(client, seeded_setup_token, password="p" * (MAX_PASSWORD_LEN + 28))
    assert r.status_code == 422, r.text
    body = r.json()["detail"]
    assert body["error"] == "password_too_long"
    assert body.get("max") == MAX_PASSWORD_LEN


# ── login performs NO transformation ──────────────────────────────────


def test_login_does_not_trim_the_submitted_password(client, seeded_setup_token):
    """Login must send what was typed, verbatim.

    If login trimmed, the second request below would succeed — and that
    asymmetry (write untrimmed, login trimmed) is exactly what made a
    first-run account unable to authenticate at all.
    """
    r = _initialize(client, seeded_setup_token, password="pass word here")
    assert r.status_code == 201, r.text
    client.post("/auth/logout", headers=_csrf(client))

    exact = client.post(
        "/auth/login", json={"username": "ops", "password": "pass word here"}
    )
    assert exact.status_code == 200

    padded = client.post(
        "/auth/login", json={"username": "ops", "password": " pass word here"}
    )
    assert padded.status_code == 401
    assert _error_code(padded) == "invalid_credentials"


def test_login_does_not_validate_password_policy(client, seeded_setup_token):
    """A password that would be *rejected* at creation must still be
    *accepted for checking* at login — otherwise a rule change locks out
    every account that predates it. The response is a plain credential
    mismatch, never a policy complaint.
    """
    _init_and_login(client, seeded_setup_token)
    client.post("/auth/logout", headers=_csrf(client))

    r = client.post("/auth/login", json={"username": "ops", "password": " short "})
    assert r.status_code == 401
    assert _error_code(r) == "invalid_credentials"


def test_login_with_past_limit_password_is_invalid_credentials(client, seeded_setup_token):
    """bcrypt 5.0 raises on >72-byte input, so an unguarded login would 500
    for anyone who pastes an oversized password. verify_password's 4.x
    truncation fallback reduces it to the ordinary mismatch — same code and
    status as any wrong password, with no signal that it was unusual.
    """
    _init_and_login(client, seeded_setup_token)
    client.post("/auth/logout", headers=_csrf(client))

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
