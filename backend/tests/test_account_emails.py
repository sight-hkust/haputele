"""Login emails and derived usernames on every account (#219, plan §3.2).

The email is the login identifier: lowercased, unique across operating
accounts and live doctors, editable, and never cleared. The username is
derived from it once (D23) and stays the key. A live doctor's
`accounts.email` and `doctor.email` change together (D22); a rejected
doctor's account is a tombstone that frees the address.
"""
from __future__ import annotations

import base64

import pytest

from app.database import SessionLocal
from app.models import Account, Doctor
from app.security import hash_password
from app.services.accounts import derive_username, username_base


_PNG_1x1 = base64.b64encode(
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc\xf8\xff"
    b"\xff?\x00\x05\xfe\x02\xfe\x9a\x9c\xa9\x83\x00\x00\x00\x00IEND\xaeB`\x82"
).decode("ascii")

_PASSWORD = "correct-horse-battery-staple"


def _csrf(client) -> dict[str, str]:
    return {"X-CSRF-Token": client.cookies.get("csrf_token")}


def _error(resp) -> str:
    return resp.json()["detail"]["error"]


@pytest.fixture
def sysadmin(client, initialized_system, login_as):
    """The client, signed in as a sys-admin with a login email."""
    db = SessionLocal()
    try:
        db.add(Account(
            username="ops", email="ops@clinic.example",
            password=hash_password(_PASSWORD), role="sys-admin",
        ))
        db.commit()
    finally:
        db.close()
    login_as("ops")
    return client


def _create_account(client, email: str, role: str = "healthworker"):
    return client.post(
        "/accounts",
        json={"email": email, "password": _PASSWORD, "role": role},
        headers=_csrf(client),
    )


def _doctor_payload(email: str) -> dict:
    return {
        "password": "Doctor-Password-1234",
        "givenName": "Asha",
        "familyName": "Silva",
        "contact": "+94 11 555 0100",
        "email": email,
        "slmcRegistrationNumber": "SLMC-1",
        "qualifications": "MBBS",
        "practitionerAddress": "1 Test St",
        "instituteName": "Test Clinic",
        "rubberStampImage": _PNG_1x1,
    }


def _account(username: str) -> Account:
    db = SessionLocal()
    try:
        account = db.get(Account, username)
        db.expunge(account)
        return account
    finally:
        db.close()


# ── derived usernames (D23) ──────────────────────────────────────────


@pytest.mark.parametrize("email, base", [
    ("Nimal.Perera@clinic.example", "nimal.perera"),
    ("nimal+clinic@clinic.example", "nimalclinic"),
    ("-.nimal_hw.-@haputele.local", "nimal_hw"),
    ("+++@clinic.example", "user"),
])
def test_username_base_keeps_only_safe_characters(email, base):
    assert username_base(email) == base


def test_derive_username_skips_reserved_and_taken_names(initialized_system):
    db = SessionLocal()
    try:
        assert derive_username(db, "root@clinic.example") == "root-2"
        db.add(Account(username="nimal", password="x", role="healthworker"))
        db.add(Account(username="nimal-2", password="x", role="healthworker"))
        db.flush()
        assert derive_username(db, "nimal@other.example") == "nimal-3"
        db.rollback()
    finally:
        db.close()


def test_add_account_retries_when_it_loses_the_race_for_a_username(initialized_system, monkeypatch):
    """Another request inserted the derived name between the read and the
    insert: the savepoint rolls back and the next name is tried, without
    losing the caller's transaction."""
    from app.services import accounts

    names = iter(["nimal", "nimal-2"])
    monkeypatch.setattr(accounts, "derive_username", lambda db, email: next(names))
    db = SessionLocal()
    try:
        db.add(Account(username="nimal", password="x", role="healthworker"))
        db.flush()
        account = accounts.add_account(
            db, email="nimal@other.example", role="healthworker", password_hash="x",
        )
        assert account.username == "nimal-2"
        assert db.get(Account, "nimal") is not None  # the outer insert survived
        db.rollback()
    finally:
        db.close()


# ── operating accounts ───────────────────────────────────────────────


def test_roster_carries_the_login_email(sysadmin):
    assert _create_account(sysadmin, "Nimal@Clinic.Example").status_code == 201
    rows = {r["username"]: r for r in sysadmin.get("/accounts").json()}
    assert rows["nimal"]["email"] == "nimal@clinic.example"


def test_admin_changes_an_accounts_login_email(sysadmin):
    assert _create_account(sysadmin, "nimal@clinic.example").status_code == 201
    r = sysadmin.patch(
        "/accounts/nimal", json={"email": "Nimal.P@Clinic.Example"}, headers=_csrf(sysadmin),
    )
    assert r.status_code == 200, r.text
    assert r.json()["email"] == "nimal.p@clinic.example"
    # The username is the key and doesn't follow the email.
    assert r.json()["username"] == "nimal"


def test_login_email_cannot_be_cleared(sysadmin):
    assert _create_account(sysadmin, "nimal@clinic.example").status_code == 201
    r = sysadmin.patch("/accounts/nimal", json={"email": None}, headers=_csrf(sysadmin))
    assert r.status_code == 422
    assert _error(r) == "email_required"


def test_login_email_must_be_unique(sysadmin):
    assert _create_account(sysadmin, "nimal@clinic.example").status_code == 201
    assert _create_account(sysadmin, "kamala@clinic.example").status_code == 201
    r = sysadmin.patch(
        "/accounts/kamala", json={"email": "NIMAL@clinic.example"}, headers=_csrf(sysadmin),
    )
    assert r.status_code == 422
    assert _error(r) == "email_taken"
    assert _account("kamala").email == "kamala@clinic.example"


def test_sysadmin_changes_their_own_login_email(sysadmin):
    r = sysadmin.patch(
        "/accounts/ops", json={"email": "it@clinic.example"}, headers=_csrf(sysadmin),
    )
    assert r.status_code == 200, r.text
    assert sysadmin.get("/sysadmin/me").json()["email"] == "it@clinic.example"


def test_placeholder_address_for_staff_with_no_mailbox(sysadmin):
    r = _create_account(sysadmin, "Nimal.HW@haputele.local")
    assert r.status_code == 201, r.text
    assert r.json() == {
        "username": "nimal.hw", "email": "nimal.hw@haputele.local", "role": "healthworker",
    }


def test_a_doctor_created_before_0020_still_holds_their_email(sysadmin, seeded_doctor):
    """seeded_doctor's account has no `accounts.email`, like every doctor
    created before the column existed; `doctor.email` still counts."""
    r = _create_account(sysadmin, seeded_doctor.email.upper())
    assert r.status_code == 422
    assert _error(r) == "email_taken"


# ── doctors ──────────────────────────────────────────────────────────


def test_doctor_email_changes_with_the_login_email(admin_client):
    r = admin_client.post("/doctors", json=_doctor_payload("asha@clinic.example"), headers=_csrf(admin_client))
    assert r.status_code == 201, r.text
    doctor_id = r.json()["id"]
    assert _account("asha").email == "asha@clinic.example"

    r = admin_client.patch(
        f"/doctors/{doctor_id}", json={"email": "Asha.Silva@Clinic.Example"}, headers=_csrf(admin_client),
    )
    assert r.status_code == 200, r.text
    assert r.json()["email"] == "asha.silva@clinic.example"
    assert _account("asha").email == "asha.silva@clinic.example"


def test_doctor_email_cannot_take_an_operating_accounts_email(admin_client):
    r = admin_client.post(
        "/accounts",
        json={"email": "nimal@clinic.example", "password": _PASSWORD, "role": "healthworker"},
        headers=_csrf(admin_client),
    )
    assert r.status_code == 201, r.text
    r = admin_client.post("/doctors", json=_doctor_payload("asha@clinic.example"), headers=_csrf(admin_client))
    doctor_id = r.json()["id"]

    r = admin_client.patch(
        f"/doctors/{doctor_id}", json={"email": "nimal@clinic.example"}, headers=_csrf(admin_client),
    )
    assert r.status_code == 409
    assert _error(r) == "email_already_used"
    # And the other way round, at create and invite time.
    r = admin_client.post("/doctors", json=_doctor_payload("nimal@clinic.example"), headers=_csrf(admin_client))
    assert r.status_code == 409
    assert _error(r) == "email_already_used"


def test_invite_refuses_an_operating_accounts_email(admin_client, email_env, captured_emails):
    r = admin_client.post(
        "/accounts",
        json={"email": "nimal@clinic.example", "password": _PASSWORD, "role": "healthworker"},
        headers=_csrf(admin_client),
    )
    assert r.status_code == 201, r.text
    r = admin_client.post("/doctors/invites", json={"email": "nimal@clinic.example"}, headers=_csrf(admin_client))
    assert r.status_code == 409
    assert _error(r) == "email_already_used"


def test_reject_frees_the_login_email_and_keeps_the_audit_copy(admin_client):
    r = admin_client.post("/doctors", json=_doctor_payload("asha@clinic.example"), headers=_csrf(admin_client))
    doctor_id = r.json()["id"]
    # Legacy create auto-approves; a rejection needs an unapproved doctor.
    db = SessionLocal()
    try:
        db.get(Doctor, doctor_id).approved_at = None
        db.commit()
    finally:
        db.close()

    r = admin_client.post(f"/doctors/{doctor_id}/reject", json={"reason": "x"}, headers=_csrf(admin_client))
    assert r.status_code == 200, r.text
    assert _account("asha").email is None
    assert r.json()["email"] == "asha@clinic.example"
    # The address is free again: a new account can use it.
    r = admin_client.post(
        "/accounts",
        json={"email": "asha@clinic.example", "password": _PASSWORD, "role": "healthworker"},
        headers=_csrf(admin_client),
    )
    assert r.status_code == 201, r.text
    assert r.json()["username"] == "asha-2"


def test_an_invite_cannot_go_to_a_placeholder_address(admin_client, email_env, captured_emails):
    payload = _doctor_payload("asha@haputele.local")
    del payload["password"]
    r = admin_client.post("/doctors", json=payload, headers=_csrf(admin_client))
    assert r.status_code == 422
    assert _error(r) == "placeholder_email_needs_password"
    assert [c for c in captured_emails if c[0] == "send_templated"] == []


# ── mail ─────────────────────────────────────────────────────────────


def test_placeholder_addresses_are_always_suppressed(initialized_system):
    from app.services.email import _filter_suppressed

    db = SessionLocal()
    try:
        sendable, suppressed = _filter_suppressed(
            db, ["Nimal.HW@haputele.local", "asha@clinic.example"],
        )
    finally:
        db.close()
    assert sendable == ["asha@clinic.example"]
    assert suppressed == ["nimal.hw@haputele.local"]
