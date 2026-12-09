"""Credential-policy coverage for the doctor write paths.

`test_credential_policy_api.py` covers the operating-account endpoints.
services/credentials.py's own docstring records that the *previous* design
reached only 3 of the 7 credential-setting paths, and the four it missed were
the doctor ones. Every unit test still passed.

Since #220 none of the doctor paths takes a password: the legacy create,
the new-doctor onboarding submit and the admin's reset all hand out a
setup code, and the doctor chooses a password in Kratos (D28). What is
left to pin here is the email, which is the doctor's login, and the
public onboarding endpoint's parsing, since it reads a raw dict on input
any caller controls:

    POST /doctors
      test_create_doctor_rejects_malformed_email
      test_create_doctor_derives_the_username_from_the_email

    POST /doctor-onboarding/{token}
      test_new_doctor_onboarding_ignores_a_submitted_username
      test_new_doctor_onboarding_rejects_non_string_fields
      test_payload_without_the_profile_is_rejected
      test_new_doctor_payload_against_a_rotation_invite_is_refused
"""
from __future__ import annotations

import base64

import pytest

from app.database import SessionLocal
from app.models import Account, Doctor


_PNG_1x1 = base64.b64encode(
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc\xf8\xff"
    b"\xff?\x00\x05\xfe\x02\xfe\x9a\x9c\xa9\x83\x00\x00\x00\x00IEND\xaeB`\x82"
).decode("ascii")

# Values that are neither missing nor strings. A hand-parsed body once let
# these reach str.strip() and 500.
_NON_STRINGS = [12345678901234, {"a": 1}, ["x"], None]


def _csrf(client) -> dict[str, str]:
    token = client.cookies.get("csrf_token")
    assert token, "csrf_token cookie missing — not logged in?"
    return {"X-CSRF-Token": token}


def _error_code(resp) -> str:
    return resp.json()["detail"]["error"]


def _doctor_payload(**overrides) -> dict:
    base = {
        "givenName": "Asha",
        "familyName": "Silva",
        "contact": "+94 11 555 0100",
        "email": "dr_policy@example.com",
        "slmcRegistrationNumber": "SLMC-123",
        "qualifications": "MBBS",
        "practitionerAddress": "1 Test St",
        "instituteName": "Test Clinic",
        "instituteContact": "+94 11 555 0101",
        "rubberStampImage": _PNG_1x1,
    }
    base.update(overrides)
    return base


def _submission(**overrides) -> dict:
    """Full new-doctor onboarding body (no email — the invite owns it)."""
    base = {
        "givenName": "Asha",
        "familyName": "Silva",
        "contact": "+94 11 555 0100",
        "slmcRegistrationNumber": "SLMC-9999",
        "qualifications": "MBBS",
        "practitionerAddress": "1 Test St",
        "instituteName": "Test Clinic",
        "instituteContact": "+94 11 555 0101",
        "rubberStampImage": _PNG_1x1,
    }
    base.update(overrides)
    return base


def _create_doctor(admin_client, **overrides):
    return admin_client.post(
        "/doctors", json=_doctor_payload(**overrides), headers=_csrf(admin_client),
    )


def _new_doctor_token(email: str, family_name: str | None = None) -> str:
    from app.services import doctor_invites

    db = SessionLocal()
    try:
        _, raw = doctor_invites.issue_new_doctor(
            db, email=email, family_name=family_name,
        )
    finally:
        db.close()
    return raw


def _stored_username(model, **filters) -> str:
    db = SessionLocal()
    try:
        return db.query(model).filter_by(**filters).one().username
    finally:
        db.close()


# ══ POST /doctors (admin creates a doctor) ═════════════════════════════


@pytest.mark.parametrize("email", ["dr policy@example.com", "dr_policy", "dr_policy@printer.local"])
def test_create_doctor_rejects_malformed_email(admin_client, email):
    r = _create_doctor(admin_client, email=email)
    assert r.status_code == 422, r.text
    assert _error_code(r) == "email_invalid"


def test_create_doctor_derives_the_username_from_the_email(admin_client):
    """Both rows carry the username derived from the email (D23), and the
    app stores no password for the doctor: Kratos holds it (D28)."""
    r = _create_doctor(admin_client, email="Dr_Alice@Example.com")
    assert r.status_code == 201, r.text
    assert r.json()["email"] == "dr_alice@example.com"

    assert _stored_username(Account, username="dr_alice") == "dr_alice"
    assert _stored_username(Doctor, username="dr_alice") == "dr_alice"
    db = SessionLocal()
    try:
        account = db.get(Account, "dr_alice")
        assert account.email == "dr_alice@example.com"
        assert account.password is None
    finally:
        db.close()


# ══ POST /doctor-onboarding/{token} (new doctor) ═══════════════════════


@pytest.fixture
def new_doctor_token(initialized_system):
    return _new_doctor_token("newdoc@example.com", "Silva")


def test_new_doctor_onboarding_ignores_a_submitted_username(client, new_doctor_token):
    """The username is derived from the invite's email (D23); a client
    can't choose one."""
    r = client.post(
        f"/doctor-onboarding/{new_doctor_token}", json=_submission(username="chosen"),
    )
    assert r.status_code == 200, r.text
    db = SessionLocal()
    try:
        assert db.get(Account, "chosen") is None
        assert db.get(Account, "newdoc").email == "newdoc@example.com"
    finally:
        db.close()


@pytest.mark.parametrize("bad", _NON_STRINGS)
def test_new_doctor_onboarding_rejects_non_string_fields(client, new_doctor_token, bad):
    """Regression guard for a 500 on a PUBLIC, unauthenticated endpoint.

    The body arrives as a raw dict (doctor_onboarding._parse_body), so it is
    the typed model that turns a JSON number/object/array/null into an
    ordinary 422 rather than a str.strip() on a non-string.
    """
    r = client.post(
        f"/doctor-onboarding/{new_doctor_token}", json=_submission(givenName=bad),
    )
    assert r.status_code == 422, f"got {r.status_code}: {r.text}"
    assert _error_code(r) == "validation_failed"


def test_payload_without_the_profile_is_rejected(client, new_doctor_token):
    """A body with no profile (here, the old password-only one) must 422 on
    the missing profile fields, NOT quietly succeed."""
    r = client.post(
        f"/doctor-onboarding/{new_doctor_token}", json={"password": "correct horse battery"},
    )
    assert r.status_code == 422, r.text
    assert _error_code(r) == "validation_failed"

    fields = {tuple(e["loc"])[-1] for e in r.json()["detail"]["errors"]}
    assert "givenName" in fields
    assert "rubberStampImage" in fields


# ══ Rotation invites have no onboarding page ═══════════════════════════
#
# An existing doctor's setup code is recorded as a rotation invite whose
# token_hash is sha256("kratos-flow:" + flow id); the code is redeemed on
# /recovery, in Kratos. That preimage must not work as an onboarding token.


def test_new_doctor_payload_against_a_rotation_invite_is_refused(admin_client, identity):
    r = _create_doctor(admin_client, email="dr_rotate@example.com")
    assert r.status_code == 201, r.text
    doctor_id = r.json()["id"]

    from app.services.doctor_invites import issue_rotation

    db = SessionLocal()
    try:
        _, code = issue_rotation(db, identity, doctor_id=doctor_id)
    finally:
        db.close()

    r = admin_client.post(
        f"/doctor-onboarding/kratos-flow:{code.flow_id}",
        json=_submission(username="hijacked"),
    )
    assert r.status_code == 404, r.text
    assert _error_code(r) == "invite_not_found"

    db = SessionLocal()
    try:
        # Nothing was created: no second Doctor, no "hijacked" account.
        assert db.query(Doctor).filter_by(username="hijacked").count() == 0
        assert db.get(Account, "hijacked") is None
        assert db.query(Doctor).count() == 1
    finally:
        db.close()
