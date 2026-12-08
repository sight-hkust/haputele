"""Revocable sessions (#211, plan docs/ory-auth-migration.md §2.3).

The session JWT carries the account's `session_version` as `sv` and a
`typ` claim. `current_user` reads the account on every request, so bumping
`session_version` (or disabling, deleting or changing the role of the
account) ends every session minted before it, immediately.
"""
from datetime import datetime, timedelta, timezone

import jwt
import pytest

from tests.cookies import use_cookies

STRONG = "correct-horse-battery-staple"
OTHER = "another-long-passphrase-42"


def _code(resp) -> str:
    return resp.json()["detail"]["error"]


def _csrf(client) -> dict[str, str]:
    return {"X-CSRF-Token": client.cookies.get("csrf_token")}


def _seed_account(username: str, role: str, password: str = STRONG) -> None:
    from app.database import SessionLocal
    from app.models import Account
    from app.security import hash_password

    db = SessionLocal()
    try:
        db.add(Account(username=username, password=hash_password(password), role=role))
        db.commit()
    finally:
        db.close()


def _seed_doctor(username: str, *, approved: bool = True, active: bool = True,
                 rejected: bool = False, password: str = STRONG) -> int:
    from app.database import SessionLocal
    from app.models import Account, Doctor
    from app.security import hash_password

    now = datetime.now(timezone.utc)
    db = SessionLocal()
    try:
        db.add(Account(username=username, password=hash_password(password), role="doctor"))
        doctor = Doctor(
            username=username,
            given_name="Test", family_name="Doctor",
            contact="+94 11 000 0000",
            email=f"{username}@example.com",
            slmc_registration_number=f"SLMC-{username}",
            qualifications="MBBS",
            practitioner_address="Test Address",
            institute_name="Test Clinic",
            rubber_stamp_key="test/stub-stamp-key.png",
            active=active,
            approved_at=now if approved else None,
            rejected_at=now if rejected else None,
        )
        db.add(doctor)
        db.commit()
        return doctor.doctor_id
    finally:
        db.close()


def _session_version(username: str) -> int:
    from app.database import SessionLocal
    from app.models import Account

    db = SessionLocal()
    try:
        return db.get(Account, username).session_version
    finally:
        db.close()


def _set_account(username: str, **fields) -> None:
    from app.database import SessionLocal
    from app.models import Account

    db = SessionLocal()
    try:
        account = db.get(Account, username)
        for name, value in fields.items():
            setattr(account, name, value)
        db.commit()
    finally:
        db.close()


def _delete_account(username: str) -> None:
    from app.database import SessionLocal
    from app.models import Account

    db = SessionLocal()
    try:
        db.delete(db.get(Account, username))
        db.commit()
    finally:
        db.close()


def _jwt(payload: dict, secret: str | None = None) -> str:
    from app.config import settings

    return jwt.encode(payload, secret or settings.JWT_SECRET, algorithm=settings.JWT_ALG)


def _in(minutes: int) -> datetime:
    return datetime.now(timezone.utc) + timedelta(minutes=minutes)


def _me(client, cookies: dict[str, str]):
    use_cookies(client, cookies)
    return client.get("/auth/me")


# ── the token itself ────────────────────────────────────────────────


def test_password_login_mints_sv_and_typ(client, healthworker_account):
    from app.config import settings

    username, password = healthworker_account
    r = client.post("/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text

    claims = jwt.decode(client.cookies.get("session"), settings.JWT_SECRET,
                        algorithms=[settings.JWT_ALG])
    assert claims["typ"] == "session"
    assert claims["sv"] == _session_version(username)
    assert client.get("/auth/me").status_code == 200


def test_login_as_signs_in_without_a_password(client, healthworker_account, login_as):
    username, _ = healthworker_account
    login_as(username)
    r = client.get("/auth/me")
    assert r.status_code == 200
    assert r.json() == {"username": username, "role": "healthworker"}


@pytest.mark.parametrize("sv", [None, True, "0", 1.0])
def test_a_session_token_needs_an_integer_sv(client, healthworker_account, sv):
    # A well-formed session token in every other respect, so the `sv` check
    # is what rejects it. True and 1.0 compare equal to 1 in Python, so
    # each could pass `session_version != sv` against a real value.
    username, _ = healthworker_account
    _set_account(username, session_version=1)
    payload = {"sub": username, "role": "healthworker", "typ": "session", "exp": _in(30)}
    if sv is not None:
        payload["sv"] = sv
    r = _me(client, {"session": _jwt(payload)})
    assert r.status_code == 401
    assert _code(r) == "invalid_token"


def test_a_token_without_exp_is_invalid(client, healthworker_account):
    username, _ = healthworker_account
    token = _jwt({"sub": username, "role": "healthworker", "typ": "session",
                  "sv": _session_version(username)})
    r = _me(client, {"session": token})
    assert r.status_code == 401
    assert _code(r) == "invalid_token"


def test_expired_cookie_is_401_not_500(client, healthworker_account):
    username, _ = healthworker_account
    token = _jwt({"sub": username, "role": "healthworker", "typ": "session",
                  "sv": _session_version(username), "exp": _in(-1)})
    r = _me(client, {"session": token})
    assert r.status_code == 401
    assert _code(r) == "token_expired"


def test_tampered_cookie_is_401_not_500(client, healthworker_account):
    username, _ = healthworker_account
    token = _jwt({"sub": username, "role": "healthworker", "typ": "session",
                  "sv": _session_version(username), "exp": _in(30)},
                 secret="not-the-server-secret-at-all-0123456789")
    r = _me(client, {"session": token})
    assert r.status_code == 401
    assert _code(r) == "invalid_token"


def test_a_token_of_another_type_is_not_a_session(client, healthworker_account):
    username, _ = healthworker_account
    token = _jwt({"sub": username, "role": "healthworker", "typ": "setup",
                  "sv": _session_version(username), "exp": _in(30)})
    r = _me(client, {"session": token})
    assert r.status_code == 401
    assert _code(r) == "invalid_token"


def test_a_session_token_is_not_a_setup_token(client, seeded_setup_token):
    from app.routers.setup import SETUP_JWT_ROLE, SETUP_JWT_SUBJECT

    token = _jwt({"sub": SETUP_JWT_SUBJECT, "role": SETUP_JWT_ROLE,
                  "typ": "session", "sv": 0, "exp": _in(30)})
    r = client.post("/setup/initialize", json={},
                    headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 401
    assert _code(r) == "setup_session_invalid"


# ── what ends a session ─────────────────────────────────────────────


def test_a_role_change_ends_the_session(client, healthworker_account, login_as):
    username, _ = healthworker_account
    hw = login_as(username)
    _set_account(username, role="admin")
    r = _me(client, hw)
    assert r.status_code == 401
    assert _code(r) == "session_revoked"


def test_a_deleted_account_has_no_session(client, healthworker_account, login_as):
    username, _ = healthworker_account
    hw = login_as(username)
    _delete_account(username)
    r = _me(client, hw)
    assert r.status_code == 401
    assert _code(r) == "session_revoked"


def test_a_recreated_username_does_not_inherit_old_sessions(
    client, healthworker_account, login_as,
):
    username, _ = healthworker_account
    hw = login_as(username)
    _delete_account(username)
    _seed_account(username, "healthworker")
    r = _me(client, hw)
    assert r.status_code == 401
    assert _code(r) == "session_revoked"


def test_disable_ends_sessions_and_enable_does_not_restore_them(
    client, initialized_system, login_as,
):
    _seed_account("ops", "sys-admin")
    _seed_account("nimal", "healthworker")
    hw = login_as("nimal")
    ops = login_as("ops")

    assert client.post("/accounts/nimal/disable", headers=_csrf(client)).status_code == 200
    r = _me(client, hw)
    assert r.status_code == 401
    assert _code(r) == "session_revoked"

    use_cookies(client, ops)
    assert client.post("/accounts/nimal/enable", headers=_csrf(client)).status_code == 200
    assert _me(client, hw).status_code == 401

    client.cookies.clear()
    r = client.post("/auth/login", json={"username": "nimal", "password": STRONG})
    assert r.status_code == 200, r.text


def test_disabling_an_already_disabled_account_changes_nothing(
    client, initialized_system, login_as,
):
    _seed_account("ops", "sys-admin")
    _seed_account("nimal", "healthworker")
    login_as("ops")
    assert client.post("/accounts/nimal/disable", headers=_csrf(client)).status_code == 200
    before = _session_version("nimal")
    assert client.post("/accounts/nimal/disable", headers=_csrf(client)).status_code == 200
    assert _session_version("nimal") == before


def test_an_admin_password_reset_ends_the_users_sessions(
    client, initialized_system, login_as,
):
    _seed_account("ops", "sys-admin")
    _seed_account("nimal", "healthworker")
    hw = login_as("nimal")
    login_as("ops")

    r = client.post("/accounts/nimal/reset-password", json={"password": OTHER},
                    headers=_csrf(client))
    assert r.status_code == 204, r.text
    r = _me(client, hw)
    assert r.status_code == 401
    assert _code(r) == "session_revoked"


def test_the_sysadmin_changing_their_password_stays_signed_in_here_only(
    client, initialized_system, login_as,
):
    _seed_account("ops", "sys-admin")
    other_browser = login_as("ops")
    this_browser = login_as("ops")

    r = client.post("/accounts/ops/reset-password", json={"password": OTHER},
                    headers=_csrf(client))
    assert r.status_code == 204, r.text
    # The response re-mints this browser's cookies with the new version.
    assert client.cookies.get("session") != this_browser["session"]
    assert client.get("/auth/me").status_code == 200

    r = _me(client, other_browser)
    assert r.status_code == 401
    assert _code(r) == "session_revoked"


def test_an_admin_setting_a_doctors_password_ends_their_sessions(
    client, initialized_system, login_as,
):
    _seed_account("adm", "admin")
    doctor_id = _seed_doctor("dr_perera")
    doc = login_as("dr_perera")
    login_as("adm")

    r = client.patch(f"/doctors/{doctor_id}", json={"password": OTHER},
                     headers=_csrf(client))
    assert r.status_code == 200, r.text
    r = _me(client, doc)
    assert r.status_code == 401
    assert _code(r) == "session_revoked"


def test_editing_a_doctors_profile_keeps_their_sessions(
    client, initialized_system, login_as,
):
    _seed_account("adm", "admin")
    doctor_id = _seed_doctor("dr_perera")
    doc = login_as("dr_perera")
    login_as("adm")

    r = client.patch(f"/doctors/{doctor_id}", json={"contact": "+94 77 000 0000"},
                     headers=_csrf(client))
    assert r.status_code == 200, r.text
    assert _me(client, doc).status_code == 200


@pytest.mark.parametrize("how", ["delete", "patch"])
def test_deactivating_a_doctor_ends_their_sessions(
    client, initialized_system, login_as, how,
):
    _seed_account("adm", "admin")
    doctor_id = _seed_doctor("dr_perera")
    doc = login_as("dr_perera")
    login_as("adm")

    if how == "delete":
        r = client.delete(f"/doctors/{doctor_id}", headers=_csrf(client))
        assert r.status_code == 204, r.text
    else:
        r = client.patch(f"/doctors/{doctor_id}", json={"active": False},
                         headers=_csrf(client))
        assert r.status_code == 200, r.text
    r = _me(client, doc)
    assert r.status_code == 401
    assert _code(r) == "session_revoked"


def test_deactivating_and_setting_a_password_at_once_ends_their_sessions(
    client, initialized_system, login_as,
):
    _seed_account("adm", "admin")
    doctor_id = _seed_doctor("dr_perera")
    doc = login_as("dr_perera")
    login_as("adm")

    r = client.patch(f"/doctors/{doctor_id}", json={"active": False, "password": OTHER},
                     headers=_csrf(client))
    assert r.status_code == 200, r.text
    r = _me(client, doc)
    assert r.status_code == 401
    assert _code(r) == "session_revoked"


def test_a_reactivated_doctor_can_sign_in_again(client, initialized_system, login_as):
    _seed_account("adm", "admin")
    doctor_id = _seed_doctor("dr_perera")
    login_as("adm")
    for active in (False, True):
        r = client.patch(f"/doctors/{doctor_id}", json={"active": active},
                         headers=_csrf(client))
        assert r.status_code == 200, r.text

    client.cookies.clear()
    r = client.post("/auth/login", json={"username": "dr_perera", "password": STRONG})
    assert r.status_code == 200, r.text
    assert client.get("/auth/me").status_code == 200


def test_rejecting_a_doctor_ends_their_sessions(client, initialized_system, login_as):
    _seed_account("adm", "admin")
    doctor_id = _seed_doctor("dr_perera", approved=False)
    # A pending doctor can't sign in, so mint the session directly: this
    # pins the bump itself, not the login gate.
    doc = login_as("dr_perera")
    login_as("adm")

    r = client.post(f"/doctors/{doctor_id}/reject", json={"reason": "incomplete"},
                    headers=_csrf(client))
    assert r.status_code == 200, r.text
    r = _me(client, doc)
    assert r.status_code == 401
    assert _code(r) == "session_revoked"


def test_purging_a_rejected_doctor_ends_their_sessions(
    client, initialized_system, login_as,
):
    _seed_account("adm", "admin")
    doctor_id = _seed_doctor("dr_perera", approved=False, active=False, rejected=True)
    doc = login_as("dr_perera")
    login_as("adm")

    r = client.delete(f"/doctors/{doctor_id}/purge", headers=_csrf(client))
    assert r.status_code == 204, r.text
    r = _me(client, doc)
    assert r.status_code == 401
    assert _code(r) == "session_revoked"


def test_a_password_set_through_a_rotation_invite_ends_old_sessions(
    client, initialized_system, login_as,
):
    from app.database import SessionLocal
    from app.services.doctor_invites import issue_rotation

    doctor_id = _seed_doctor("dr_perera")
    doc = login_as("dr_perera")
    db = SessionLocal()
    try:
        _, raw = issue_rotation(db, doctor_id=doctor_id)
    finally:
        db.close()

    client.cookies.clear()
    r = client.post(f"/doctor-onboarding/{raw}", json={"password": OTHER})
    assert r.status_code == 204, r.text
    r = _me(client, doc)
    assert r.status_code == 401
    assert _code(r) == "session_revoked"


# ── logout ──────────────────────────────────────────────────────────


def test_a_revoked_session_cannot_make_changes(client, initialized_system, login_as):
    # The check runs for unsafe requests too, not only on /auth/me, and
    # the request has no effect.
    _seed_account("adm", "admin")
    _seed_account("nimal", "healthworker")
    login_as("adm")
    _set_account("adm", session_version=_session_version("adm") + 1)

    r = client.post("/accounts/nimal/disable", headers=_csrf(client))
    assert r.status_code == 401
    assert _code(r) == "session_revoked"
    r = client.post("/auth/login", json={"username": "nimal", "password": STRONG})
    assert r.status_code == 200, r.text


def test_logout_works_for_a_revoked_session(client, healthworker_account, login_as):
    username, _ = healthworker_account
    login_as(username)
    _set_account(username, disabled_at=datetime.now(timezone.utc))

    r = client.post("/auth/logout", headers=_csrf(client))
    assert r.status_code == 204, r.text
    assert client.cookies.get("session") is None


def test_logout_still_needs_the_csrf_header(client, healthworker_account, login_as):
    username, _ = healthworker_account
    login_as(username)
    r = client.post("/auth/logout")
    assert r.status_code == 403
    assert _code(r) == "csrf_failed"


# ── login gate ──────────────────────────────────────────────────────


def test_a_deactivated_doctor_cannot_sign_in(client, initialized_system):
    _seed_doctor("dr_perera", active=False)
    r = client.post("/auth/login", json={"username": "dr_perera", "password": STRONG})
    assert r.status_code == 403
    assert _code(r) == "account_disabled"


def test_a_doctor_deactivated_before_approval_sees_disabled(client, initialized_system):
    # Not "pending approval": no approval email is coming any more.
    _seed_doctor("dr_perera", approved=False, active=False)
    r = client.post("/auth/login", json={"username": "dr_perera", "password": STRONG})
    assert r.status_code == 403
    assert _code(r) == "account_disabled"


def test_a_rejected_doctor_still_sees_the_rejection(client, initialized_system):
    _seed_doctor("dr_perera", approved=False, active=False, rejected=True)
    r = client.post("/auth/login", json={"username": "dr_perera", "password": STRONG})
    assert r.status_code == 403
    assert _code(r) == "account_rejected"


# ── account delete ──────────────────────────────────────────────────


def test_deleting_an_account_that_opened_a_capture_session_is_refused(
    client, initialized_system, login_as,
):
    from app.database import SessionLocal
    from app.models import CaptureSession

    _seed_account("ops", "sys-admin")
    _seed_account("nimal", "healthworker")
    db = SessionLocal()
    try:
        db.add(CaptureSession(token_hash="0" * 64, purpose="rubber_stamp",
                              created_by="nimal", expires_at=_in(10)))
        db.commit()
    finally:
        db.close()

    login_as("ops")
    r = client.delete("/accounts/nimal", headers=_csrf(client))
    assert r.status_code == 409
    assert _code(r) == "account_in_use"
