"""Integration tests for POST /accounts with a sys-admin caller.

The setup wizard creates exactly one sys-admin. Operating accounts
(admins, healthworkers) are created post-init through this endpoint,
either from wizard stage 3 or from the future dev-dashboard.

The endpoint also serves `admin` callers, who may create healthworkers
only — see test_account_role_matrix.py for the full caller × target grid.
"""


def _error_code(resp) -> str:
    return resp.json()["detail"]["error"]


def _csrf(client) -> dict[str, str]:
    token = client.cookies.get("csrf_token")
    assert token, "csrf_token cookie not set"
    return {"X-CSRF-Token": token}


def _init_body() -> dict:
    return {
        "sysAdmin": {"email": "ops@clinic.example", "password": "correct-horse-battery-staple"},
        "instituteIdentity": {
            "name": "HapuTele Demo Clinic",
            "addressLines": ["12 Test Lane", "Colombo 03"],
            "contactPhone": "+94 11 555 0100",
            "contactEmail": "ops@example.com",
        },
        "appTimezone": "Asia/Colombo",
        "exportTimezone": "Asia/Colombo",
        "masterConsentVersion": "v1",
    }


def _initialize_and_login_sysadmin(client, seeded_setup_token):
    """Drive the wizard to a logged-in sys-admin session.

    The setup-session JWT is delivered in the verify-token response body
    and sent back on /setup/initialize as `Authorization: Bearer …`.
    /setup/initialize itself mints the real session cookie pair, so any
    cookie-authenticated calls that follow ride on those cookies.
    """
    r = client.post("/setup/verify-token", json={"token": seeded_setup_token})
    assert r.status_code == 200
    setup_token = r.json()["setupSessionToken"]
    r = client.post(
        "/setup/initialize",
        json=_init_body(),
        headers={"Authorization": f"Bearer {setup_token}"},
    )
    assert r.status_code == 201
    assert client.cookies.get("session")


def test_create_admin_account(client, seeded_setup_token):
    _initialize_and_login_sysadmin(client, seeded_setup_token)

    r = client.post(
        "/accounts",
        json={"email": "alice@clinic.example", "password": "correct-horse-battery-staple", "role": "admin"},
        headers=_csrf(client),
    )
    assert r.status_code == 201, r.text
    assert r.json() == {"username": "alice", "email": "alice@clinic.example", "role": "admin"}


def test_create_healthworker_account(client, seeded_setup_token):
    _initialize_and_login_sysadmin(client, seeded_setup_token)

    r = client.post(
        "/accounts",
        json={"email": "bob@clinic.example", "password": "correct-horse-battery-staple", "role": "healthworker"},
        headers=_csrf(client),
    )
    assert r.status_code == 201, r.text
    assert r.json() == {"username": "bob", "email": "bob@clinic.example", "role": "healthworker"}


def test_multiple_admins_and_healthworkers_allowed(client, seeded_setup_token):
    """Migration 0007 dropped the per-role singleton indexes for admin and
    healthworker. The wizard's stage 3 lets the operator add several of
    each, so this test guards against the index being reintroduced.
    """
    _initialize_and_login_sysadmin(client, seeded_setup_token)

    for name in ("alice", "bob"):
        r = client.post(
            "/accounts",
            json={"email": f"{name}@clinic.example", "password": "correct-horse-battery-staple", "role": "admin"},
            headers=_csrf(client),
        )
        assert r.status_code == 201, f"second admin failed: {r.text}"

    for name in ("carol", "dave"):
        r = client.post(
            "/accounts",
            json={"email": f"{name}@clinic.example", "password": "correct-horse-battery-staple", "role": "healthworker"},
            headers=_csrf(client),
        )
        assert r.status_code == 201, f"second healthworker failed: {r.text}"


def test_rejects_disallowed_role(client, seeded_setup_token):
    """Only admin and healthworker can be created via this endpoint.
    Doctors require a profile (use POST /doctors). Sys-admin is singleton.
    """
    _initialize_and_login_sysadmin(client, seeded_setup_token)

    for bad_role in ("doctor", "sys-admin", "patient", ""):
        r = client.post(
            "/accounts",
            json={"email": "alice@clinic.example", "password": "correct-horse-battery-staple", "role": bad_role},
            headers=_csrf(client),
        )
        assert r.status_code == 422, f"role={bad_role!r}: {r.text}"


def test_rejects_short_password(client, seeded_setup_token):
    _initialize_and_login_sysadmin(client, seeded_setup_token)

    r = client.post(
        "/accounts",
        json={"email": "alice@clinic.example", "password": "short", "role": "admin"},
        headers=_csrf(client),
    )
    assert r.status_code == 422
    assert _error_code(r) == "setup_password_too_short"


def test_rejects_weak_password(client, seeded_setup_token):
    _initialize_and_login_sysadmin(client, seeded_setup_token)

    r = client.post(
        "/accounts",
        json={"email": "alice@clinic.example", "password": "password1", "role": "admin"},
        headers=_csrf(client),
    )
    assert r.status_code == 422
    assert _error_code(r) == "setup_password_weak"


def test_rejects_duplicate_email(client, seeded_setup_token):
    _initialize_and_login_sysadmin(client, seeded_setup_token)

    r = client.post(
        "/accounts",
        json={"email": "alice@clinic.example", "password": "correct-horse-battery-staple", "role": "admin"},
        headers=_csrf(client),
    )
    assert r.status_code == 201

    r = client.post(
        "/accounts",
        json={"email": "alice@clinic.example", "password": "correct-horse-battery-staple", "role": "healthworker"},
        headers=_csrf(client),
    )
    assert r.status_code == 422
    assert _error_code(r) == "email_taken"


def test_derives_a_free_username_when_the_base_is_taken(client, seeded_setup_token):
    """Two people called alice at different domains: the second becomes
    alice-2, and a reserved base like `admin` is never derived (D23)."""
    _initialize_and_login_sysadmin(client, seeded_setup_token)
    usernames = []
    for email in ("alice@clinic.example", "Alice@other.example", "admin@clinic.example"):
        r = client.post(
            "/accounts",
            json={"email": email, "password": "correct-horse-battery-staple", "role": "healthworker"},
            headers=_csrf(client),
        )
        assert r.status_code == 201, r.text
        usernames.append(r.json()["username"])
    assert usernames == ["alice", "alice-2", "admin-2"]


def test_admin_cannot_create_another_admin(client, seeded_setup_token):
    """An `admin` may create healthworkers but never another admin.

    This is the escalation gate: an admin who could mint admin accounts
    could hand itself a second identity, and one who could then reset that
    account's password has effectively become sys-admin. The wider matrix
    lives in test_account_role_matrix.py; this keeps the single most
    important case next to the creation tests.
    """
    _initialize_and_login_sysadmin(client, seeded_setup_token)

    # Create an admin via the endpoint, then log in as them and try again.
    r = client.post(
        "/accounts",
        json={"email": "alice@clinic.example", "password": "correct-horse-battery-staple", "role": "admin"},
        headers=_csrf(client),
    )
    assert r.status_code == 201

    r = client.post("/auth/logout", headers=_csrf(client))
    assert r.status_code == 204

    r = client.post(
        "/auth/login",
        json={"username": "alice", "password": "correct-horse-battery-staple"},
    )
    assert r.status_code == 200
    assert r.json()["role"] == "admin"

    r = client.post(
        "/accounts",
        json={"email": "carol@clinic.example", "password": "correct-horse-battery-staple", "role": "admin"},
        headers=_csrf(client),
    )
    assert r.status_code == 403
    assert _error_code(r) == "cannot_manage_role"

    # …but the healthworker it IS allowed to create goes through.
    r = client.post(
        "/accounts",
        json={"email": "carol@clinic.example", "password": "correct-horse-battery-staple", "role": "healthworker"},
        headers=_csrf(client),
    )
    assert r.status_code == 201, r.text


def test_requires_authentication(client):
    """No cookie at all → 401."""
    # We need to be initialized for the setup-gate to let us through to /sysadmin.
    # Without going through the full wizard, manually flip the row.
    from app.database import SessionLocal
    from sqlalchemy import text

    db = SessionLocal()
    try:
        db.execute(text(
            "UPDATE system_config SET initialized_at = NOW(), "
            "  institute_name = 'X', institute_address_lines = '[\"a\"]'::jsonb, "
            "  institute_contact_phone = 'p', institute_contact_email = 'e@x.com', "
            "  app_timezone = 'UTC', export_timezone = 'UTC', "
            "  master_consent_version = 'v1' "
            "WHERE id = 1"
        ))
        db.commit()
    finally:
        db.close()

    # Re-import so the lifespan hook picks up the new system_config row.
    import importlib
    import app.main as app_main
    importlib.reload(app_main)
    from fastapi.testclient import TestClient

    with TestClient(app_main.app) as fresh_client:
        r = fresh_client.post(
            "/accounts",
            json={"email": "alice@clinic.example", "password": "correct-horse-battery-staple", "role": "admin"},
        )
        assert r.status_code == 401
