"""Tests for the `onboardingStatus` field on DoctorOut.

  - List endpoint returns "awaiting_setup" for a doctor with a live
    invite, "active" otherwise.
  - Detail endpoint mirrors the list endpoint.
  - Every create-doctor returns "awaiting_setup": the doctor gets a setup
    code, recorded as a live rotation invite, and chooses a password with
    it in Kratos (D28).
  - Completing setup flips status → "active".
  - Re-issue brings it back to "awaiting_setup".

Setup completes in Kratos, and the Kratos webhook (#222) marks the invite
consumed. Until that lands, `_finish_setup` stands in for it.
"""
from __future__ import annotations

import base64
from datetime import datetime, timezone

from app.database import SessionLocal
from app.models import DoctorInvite


# 1×1 PNG, used to satisfy the rubber-stamp field on create.
_PNG_1x1 = base64.b64encode(
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc\xf8\xff"
    b"\xff?\x00\x05\xfe\x02\xfe\x9a\x9c\xa9\x83\x00\x00\x00\x00IEND\xaeB`\x82"
).decode("ascii")


def _csrf(client) -> dict[str, str]:
    token = client.cookies.get("csrf_token")
    assert token
    return {"X-CSRF-Token": token}


def _doctor_payload(**overrides) -> dict:
    base = {
        "givenName": "Asha",
        "familyName": "Silva",
        "contact": "+94 11 555 0100",
        "email": "asha.silva@example.com",
        "slmcRegistrationNumber": "SLMC-1",
        "qualifications": "MBBS",
        "practitionerAddress": "1 Test St",
        "instituteName": "Test Clinic",
        "instituteContact": "+94 11 555 0101",
        "rubberStampImage": _PNG_1x1,
    }
    base.update(overrides)
    return base


def _create(admin_client, **overrides) -> int:
    r = admin_client.post(
        "/doctors", json=_doctor_payload(**overrides), headers=_csrf(admin_client),
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _finish_setup(doctor_id: int) -> None:
    """The doctor redeemed their setup code and chose a password: what the
    Kratos webhook (#222) records, by consuming the live invite."""
    db = SessionLocal()
    try:
        rows = (
            db.query(DoctorInvite)
            .filter_by(doctor_id=doctor_id, consumed_at=None)
            .all()
        )
        assert rows, "no live invite to complete"
        for row in rows:
            row.consumed_at = datetime.now(timezone.utc)
        db.commit()
    finally:
        db.close()


def test_create_returns_awaiting_setup(
    admin_client, email_env, captured_emails,
):
    r = admin_client.post(
        "/doctors", json=_doctor_payload(), headers=_csrf(admin_client),
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["onboardingStatus"] == "awaiting_setup"


def test_list_endpoint_reports_status_per_doctor(
    admin_client, email_env, captured_emails,
):
    # Doctor 1 — still awaiting setup
    _create(admin_client, email="dr_a@example.com")
    # Doctor 2 — has set a password
    _finish_setup(_create(admin_client, email="dr_b@example.com"))

    r = admin_client.get("/doctors")
    assert r.status_code == 200
    by_username = {d["username"]: d for d in r.json()}
    assert by_username["dr_a"]["onboardingStatus"] == "awaiting_setup"
    assert by_username["dr_b"]["onboardingStatus"] == "active"


def test_finishing_setup_flips_status_to_active(
    admin_client, email_env, captured_emails,
):
    doctor_id = _create(admin_client)
    _finish_setup(doctor_id)

    # GET /doctors/{id} now reports active
    r = admin_client.get(f"/doctors/{doctor_id}")
    assert r.status_code == 200
    assert r.json()["onboardingStatus"] == "active"


def test_reissue_invite_brings_status_back_to_awaiting_setup(
    admin_client, email_env, captured_emails,
):
    # Create + finish setup
    doctor_id = _create(admin_client)
    _finish_setup(doctor_id)

    # Admin re-issues
    r = admin_client.post(
        f"/doctors/{doctor_id}/invites", headers=_csrf(admin_client),
    )
    assert r.status_code == 200, r.text

    # Detail endpoint now shows awaiting_setup again
    r = admin_client.get(f"/doctors/{doctor_id}")
    assert r.status_code == 200
    assert r.json()["onboardingStatus"] == "awaiting_setup"


def test_status_uses_single_query_for_list(
    admin_client, email_env, captured_emails,
):
    """Sanity check that the helper produces correct results for N>1
    doctors without each one querying separately. We can't easily count
    DB queries from the test without instrumenting SQLAlchemy events, so
    instead we assert that every doctor's state is reported correctly in
    one list call — exercising the batched IN-clause path."""
    # Three doctors: two awaiting, one active.
    for username in ("dr_w1", "dr_w2", "dr_w3"):
        doctor_id = _create(admin_client, email=f"{username}@example.com")
        if username == "dr_w3":
            _finish_setup(doctor_id)

    r = admin_client.get("/doctors")
    assert r.status_code == 200
    by_username = {d["username"]: d for d in r.json()}
    assert by_username["dr_w1"]["onboardingStatus"] == "awaiting_setup"
    assert by_username["dr_w2"]["onboardingStatus"] == "awaiting_setup"
    assert by_username["dr_w3"]["onboardingStatus"] == "active"
