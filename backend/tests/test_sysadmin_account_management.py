"""Integration tests for the sys-admin (ops super user) account-management
surface: roster, password reset, disable/enable, and guarded delete.

Companion to test_sysadmin_accounts.py, which covers account *creation*.
The ops super user is the singleton sys-admin minted by the setup wizard;
these endpoints let it manage operating accounts (admin, healthworker)
while leaving doctors (managed under /doctors) and itself read-only.

Accounts created here have no local password since #220: Kratos holds it,
and a reset hands out a setup code (D28). So the tests switch accounts
with `tests.cookies.sign_in`, and check sign-in at the Kratos identity and
the app's login gate rather than through POST /auth/login.
"""
from fastapi import HTTPException

from tests.cookies import sign_in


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


def _create_account(client, username, role):
    r = client.post(
        "/accounts",
        json={"email": f"{username}@clinic.example", "role": role},
        headers=_csrf(client),
    )
    assert r.status_code == 201, r.text


def _login_gate(username) -> str | None:
    """The error code the sign-in gate gives `username`, or None if it may
    sign in."""
    from app.database import SessionLocal
    from app.models import Account
    from app.routers.auth import post_login_gate

    db = SessionLocal()
    try:
        post_login_gate(db, db.get(Account, username))
    except HTTPException as exc:
        return exc.detail["error"]
    finally:
        db.close()
    return None


def _login_ops(client):
    """Re-establish a sys-admin session (e.g. after a logout in a test)."""
    r = client.post(
        "/auth/login",
        json={"username": "ops", "password": "correct-horse-battery-staple"},
    )
    assert r.status_code == 200, r.text


def _seed_sysadmin_and_login(client):
    """Seed the singleton sys-admin directly and log in.

    Used by tests that pull in the `seeded_doctor` fixture: that fixture
    already flips system_config to initialized, so the setup wizard would
    409 (setup_already_completed). We bypass it and just insert the ops
    account the same way the wizard would have.
    """
    from app.database import SessionLocal
    from app.models import Account
    from app.security import hash_password

    db = SessionLocal()
    try:
        if db.get(Account, "ops") is None:
            db.add(Account(
                username="ops",
                password=hash_password("correct-horse-battery-staple"),
                role="sys-admin",
            ))
            db.commit()
    finally:
        db.close()
    _login_ops(client)


# ── roster ───────────────────────────────────────────────────────────


def test_roster_lists_others_and_excludes_sysadmin(client, seeded_setup_token):
    _initialize_and_login_sysadmin(client, seeded_setup_token)
    _create_account(client, "alice", "admin")
    _create_account(client, "bob", "healthworker")

    r = client.get("/accounts")
    assert r.status_code == 200, r.text
    by_username = {row["username"]: row for row in r.json()}

    # The ops account manages itself on the System page, not here.
    assert "ops" not in by_username
    assert by_username["alice"]["role"] == "admin"
    assert by_username["alice"]["manageable"] is True
    assert by_username["alice"]["disabledAt"] is None
    assert by_username["bob"]["role"] == "healthworker"
    assert by_username["bob"]["manageable"] is True


def test_roster_shows_doctor_readonly(client, seeded_doctor):
    _seed_sysadmin_and_login(client)

    r = client.get("/accounts")
    assert r.status_code == 200, r.text
    by_username = {row["username"]: row for row in r.json()}

    doctor_row = by_username[seeded_doctor.username]
    assert doctor_row["role"] == "doctor"
    assert doctor_row["manageable"] is False
    assert doctor_row["doctorActive"] is True


def test_roster_hides_privileged_rows_from_admin(client, seeded_setup_token):
    """An admin reaches the roster, but sees healthworkers only.

    Admin and sys-admin rows are withheld entirely — not merely flagged
    unmanageable. That list is the set of accounts worth attacking, so it
    stays out of the response body rather than being filtered in the UI.
    """
    _initialize_and_login_sysadmin(client, seeded_setup_token)
    _create_account(client, "alice", "admin")
    _create_account(client, "bob", "healthworker")

    sign_in(client, "alice")

    r = client.get("/accounts")
    assert r.status_code == 200, r.text
    rows = r.json()
    assert {row["username"] for row in rows} == {"bob"}
    assert rows[0]["manageable"] is True


# ── reset password ─────────────────────────────────────────────────────


def test_reset_password_unknown_account_404(client, seeded_setup_token):
    _initialize_and_login_sysadmin(client, seeded_setup_token)

    r = client.post("/accounts/ghost/reset-password", headers=_csrf(client))
    assert r.status_code == 404
    assert _error_code(r) == "account_not_found"


def test_cannot_reset_doctor_password(client, seeded_doctor):
    """Doctors are managed under /doctors, not here."""
    _seed_sysadmin_and_login(client)

    r = client.post(
        f"/accounts/{seeded_doctor.username}/reset-password",
        headers=_csrf(client),
    )
    assert r.status_code == 403
    assert _error_code(r) == "cannot_manage_role"


def test_sysadmin_cannot_reset_own_password_here(client, seeded_setup_token):
    """The ops account changes its own password in Kratos's settings flow,
    like everyone else (plan §3.3). A reset here would sign it out and
    overwrite the password of the one account no one else can reset, so
    it's refused like disable/delete — and nothing changes."""
    _initialize_and_login_sysadmin(client, seeded_setup_token)

    r = client.post("/accounts/ops/reset-password", headers=_csrf(client))
    assert r.status_code == 403
    assert _error_code(r) == "cannot_manage_role"

    # Still signed in, and the password still works.
    assert client.get("/auth/me").status_code == 200
    r = client.post("/auth/logout", headers=_csrf(client))
    assert r.status_code == 204
    _login_ops(client)


def test_sysadmin_can_edit_own_profile(client, seeded_setup_token):
    _initialize_and_login_sysadmin(client, seeded_setup_token)

    r = client.patch(
        "/accounts/ops",
        json={"fullName": "Ops Lead", "contact": "+94 11 000 1111"},
        headers=_csrf(client),
    )
    assert r.status_code == 200, r.text
    assert r.json()["fullName"] == "Ops Lead"

    # The ops account isn't on the /accounts roster; its profile is read
    # back from /sysadmin/me (which powers the System page).
    r = client.get("/sysadmin/me")
    assert r.status_code == 200, r.text
    assert r.json()["fullName"] == "Ops Lead"
    assert r.json()["contact"] == "+94 11 000 1111"


def test_me_returns_profile_fields(client, seeded_setup_token):
    _initialize_and_login_sysadmin(client, seeded_setup_token)
    r = client.get("/sysadmin/me")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["username"] == "ops"
    assert body["role"] == "sys-admin"
    # Unset until the ops account fills them in.
    assert body["fullName"] is None
    assert body["contact"] is None


def test_sysadmin_cannot_disable_self(client, seeded_setup_token):
    """Lockout protection: reset/disable/enable/delete never apply to the
    ops account, even though it can edit its own profile and login email."""
    _initialize_and_login_sysadmin(client, seeded_setup_token)

    r = client.post("/accounts/ops/disable", headers=_csrf(client))
    assert r.status_code == 403
    assert _error_code(r) == "cannot_manage_role"

    r = client.delete("/accounts/ops", headers=_csrf(client))
    assert r.status_code == 403
    assert _error_code(r) == "cannot_manage_role"


# ── disable / enable ───────────────────────────────────────────────────


def test_disable_blocks_login_enable_restores(client, seeded_setup_token, identity):
    _initialize_and_login_sysadmin(client, seeded_setup_token)
    _create_account(client, "alice", "admin")
    alice = identity.identities[identity.by_email("alice@clinic.example")]

    r = client.post("/accounts/alice/disable", headers=_csrf(client))
    assert r.status_code == 200, r.text
    assert r.json()["disabledAt"] is not None

    # Kratos won't sign an inactive identity in, and the app's gate says why.
    assert alice.active is False
    assert _login_gate("alice") == "account_disabled"

    # Re-enable as the sys-admin, then alice can sign in again.
    r = client.post("/accounts/alice/enable", headers=_csrf(client))
    assert r.status_code == 200, r.text
    assert r.json()["disabledAt"] is None

    assert alice.active is True
    assert _login_gate("alice") is None


def test_disable_is_idempotent(client, seeded_setup_token):
    _initialize_and_login_sysadmin(client, seeded_setup_token)
    _create_account(client, "alice", "admin")

    r1 = client.post("/accounts/alice/disable", headers=_csrf(client))
    assert r1.status_code == 200
    first_stamp = r1.json()["disabledAt"]
    r2 = client.post("/accounts/alice/disable", headers=_csrf(client))
    assert r2.status_code == 200
    # Re-disabling doesn't move the original timestamp.
    assert r2.json()["disabledAt"] == first_stamp


def test_cannot_disable_doctor(client, seeded_doctor):
    _seed_sysadmin_and_login(client)

    r = client.post(
        f"/accounts/{seeded_doctor.username}/disable",
        headers=_csrf(client),
    )
    assert r.status_code == 403
    assert _error_code(r) == "cannot_manage_role"


# ── delete (guarded) ───────────────────────────────────────────────────


def test_delete_unreferenced_account(client, seeded_setup_token):
    _initialize_and_login_sysadmin(client, seeded_setup_token)
    _create_account(client, "alice", "admin")

    r = client.delete("/accounts/alice", headers=_csrf(client))
    assert r.status_code == 204, r.text

    r = client.get("/accounts")
    assert "alice" not in {row["username"] for row in r.json()}


def test_delete_refuses_referenced_account(client, seeded_setup_token):
    """An account that created a queue entry is FK-pinned; delete must
    refuse with account_in_use and steer the operator to disable."""
    _initialize_and_login_sysadmin(client, seeded_setup_token)
    _create_account(client, "alice", "healthworker")

    # Seed a queue entry whose created_by is alice — the RESTRICT FK that
    # blocks a hard delete.
    from app.database import SessionLocal
    from sqlalchemy import text

    db = SessionLocal()
    try:
        patient_id = db.execute(text(
            "INSERT INTO patients (given_name, family_name, gender) "
            "VALUES ('Pat', 'Ient', 'other') RETURNING patient_id"
        )).scalar()
        db.execute(text(
            "INSERT INTO queue_entries (patient_id, source, status, priority, created_by) "
            "VALUES (:pid, 'walk_in', 'pending', 'routine', 'alice')"
        ), {"pid": patient_id})
        db.commit()
    finally:
        db.close()

    r = client.delete("/accounts/alice", headers=_csrf(client))
    assert r.status_code == 409
    assert _error_code(r) == "account_in_use"

    # Still listed — the refusal didn't partially delete anything.
    r = client.get("/accounts")
    assert "alice" in {row["username"] for row in r.json()}


def test_cannot_delete_doctor(client, seeded_doctor):
    _seed_sysadmin_and_login(client)

    r = client.delete(
        f"/accounts/{seeded_doctor.username}",
        headers=_csrf(client),
    )
    assert r.status_code == 403
    assert _error_code(r) == "cannot_manage_role"


# ── profile fields (full name / contact) ────────────────────────────────


def test_create_with_profile_fields(client, seeded_setup_token):
    _initialize_and_login_sysadmin(client, seeded_setup_token)
    r = client.post(
        "/accounts",
        json={
            "email": "alice@clinic.example",
            "role": "admin",
            "fullName": "Alice Adams",
            "contact": "+94 11 222 3333",
        },
        headers=_csrf(client),
    )
    assert r.status_code == 201, r.text

    r = client.get("/accounts")
    alice = {row["username"]: row for row in r.json()}["alice"]
    assert alice["fullName"] == "Alice Adams"
    assert alice["contact"] == "+94 11 222 3333"


def test_patch_updates_profile_fields(client, seeded_setup_token):
    _initialize_and_login_sysadmin(client, seeded_setup_token)
    _create_account(client, "alice", "admin")

    r = client.patch(
        "/accounts/alice",
        json={"fullName": "Alice A. Adams", "contact": "+94 77 000 0000"},
        headers=_csrf(client),
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["fullName"] == "Alice A. Adams"
    assert body["contact"] == "+94 77 000 0000"


def test_patch_is_partial_and_can_clear(client, seeded_setup_token):
    """Omitted fields are untouched; an explicit empty string clears to null."""
    _initialize_and_login_sysadmin(client, seeded_setup_token)
    _create_account(client, "alice", "admin")
    client.patch(
        "/accounts/alice",
        json={"fullName": "Alice Adams", "contact": "+94 77 000 0000"},
        headers=_csrf(client),
    )

    # Patch only contact — fullName must survive untouched.
    r = client.patch(
        "/accounts/alice",
        json={"contact": "+94 77 999 9999"},
        headers=_csrf(client),
    )
    assert r.status_code == 200
    assert r.json()["fullName"] == "Alice Adams"
    assert r.json()["contact"] == "+94 77 999 9999"

    # Explicit empty string clears the field to null.
    r = client.patch(
        "/accounts/alice",
        json={"fullName": "   "},
        headers=_csrf(client),
    )
    assert r.status_code == 200
    assert r.json()["fullName"] is None


def test_cannot_patch_doctor(client, seeded_doctor):
    _seed_sysadmin_and_login(client)
    r = client.patch(
        f"/accounts/{seeded_doctor.username}",
        json={"fullName": "Hax"},
        headers=_csrf(client),
    )
    assert r.status_code == 403
    assert _error_code(r) == "cannot_manage_role"


def test_roster_exposes_doctor_id(client, seeded_doctor):
    _seed_sysadmin_and_login(client)
    r = client.get("/accounts")
    doc = {row["username"]: row for row in r.json()}[seeded_doctor.username]
    assert doc["doctorId"] == seeded_doctor.doctor_id


# ── sys-admin can fully manage doctors (widened /doctors auth) ───────────


def test_sysadmin_can_patch_doctor(client, seeded_doctor):
    """The /doctors PATCH was admin-only; it now also accepts sys-admin so
    the ops account can edit a doctor's profile from its drawer."""
    _seed_sysadmin_and_login(client)
    r = client.patch(
        f"/doctors/{seeded_doctor.doctor_id}",
        json={"contact": "+94 11 555 0000"},
        headers=_csrf(client),
    )
    assert r.status_code == 200, r.text
    assert r.json()["contact"] == "+94 11 555 0000"


def test_sysadmin_can_view_doctor_detail(client, seeded_doctor):
    _seed_sysadmin_and_login(client)
    # The detail endpoint streams the rubber stamp from object storage; the
    # seeded doctor's key points at nothing, so put a stub object there
    # first (otherwise the handler 404s on the missing blob, not on auth).
    from app.services.storage import put_bytes

    put_bytes(seeded_doctor.rubber_stamp_key, b"\x89PNG\r\n\x1a\n", "image/png")
    r = client.get(f"/doctors/{seeded_doctor.doctor_id}")
    assert r.status_code == 200, r.text
    assert r.json()["username"] == seeded_doctor.username


def test_sysadmin_can_deactivate_doctor(client, seeded_doctor):
    _seed_sysadmin_and_login(client)
    r = client.delete(f"/doctors/{seeded_doctor.doctor_id}", headers=_csrf(client))
    assert r.status_code == 204, r.text
    # Reflected in the roster's read-only doctor row.
    r = client.get("/accounts")
    doc = {row["username"]: row for row in r.json()}[seeded_doctor.username]
    assert doc["doctorActive"] is False
