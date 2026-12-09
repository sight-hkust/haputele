"""API-level tests for the doctor-onboarding flow.

Two surfaces to verify:

  (1) Admin side — POST /doctors gives the new doctor a setup code, shown
      to the admin or emailed (`emailSetupCode`); POST /doctors/{id}/invites
      issues a fresh one, emailed by default.
  (2) Doctor side — GET /doctor-onboarding/{token} returns peek info for a
      new-doctor invite; POST /doctor-onboarding/{token} takes the profile.
      An existing doctor's setup code is redeemed in Kratos (/recovery),
      so a rotation invite has no page here.

`captured_emails` intercepts outbound mail so we can assert on the
template + context the routers chose, without hitting Resend.
"""
from __future__ import annotations

import base64

from app.database import SessionLocal
from app.models import Doctor, DoctorInvite


# Minimal valid PNG (1×1 px) for the rubber-stamp field.
_PNG_1x1 = base64.b64encode(
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc\xf8\xff"
    b"\xff?\x00\x05\xfe\x02\xfe\x9a\x9c\xa9\x83\x00\x00\x00\x00IEND\xaeB`\x82"
).decode("ascii")


def _csrf(client) -> dict[str, str]:
    token = client.cookies.get("csrf_token")
    assert token, "csrf_token cookie missing — not logged in?"
    return {"X-CSRF-Token": token}


def _doctor_payload(**overrides) -> dict:
    base = {
        "givenName": "Asha",
        "familyName": "Silva",
        "contact": "+94 11 555 0100",
        "email": "asha.silva@example.com",
        "slmcRegistrationNumber": "SLMC-123",
        "qualifications": "MBBS",
        "practitionerAddress": "1 Test St",
        "instituteName": "Test Clinic",
        "instituteContact": "+94 11 555 0101",
        "rubberStampImage": _PNG_1x1,
    }
    base.update(overrides)
    return base


def _submission() -> dict:
    """Full new-doctor onboarding body (no email — the invite owns it)."""
    return {
        "givenName": "Asha",
        "familyName": "Silva",
        "contact": "+94 11 555 0100",
        "slmcRegistrationNumber": "SLMC-9999",
        "qualifications": "MBBS",
        "practitionerAddress": "1 Test St",
        "instituteName": "Test Clinic",
        "rubberStampImage": _PNG_1x1,
    }


def _invite_rows(username: str) -> list[DoctorInvite]:
    db = SessionLocal()
    try:
        doctor = db.query(Doctor).filter_by(username=username).one()
        return (
            db.query(DoctorInvite)
            .filter_by(doctor_id=doctor.doctor_id)
            .order_by(DoctorInvite.created_at)
            .all()
        )
    finally:
        db.close()


# ── Admin: create_doctor hands out a setup code ────────────────────

def test_create_doctor_can_email_the_setup_code(
    admin_client, email_env, captured_emails,
):
    r = admin_client.post(
        "/doctors", json=_doctor_payload(emailSetupCode=True), headers=_csrf(admin_client),
    )
    assert r.status_code == 201, r.text
    setup = r.json()["setup"]
    assert setup["delivery"] == "emailed"
    assert setup["emailedTo"] == "asha.silva@example.com"
    # Emailed, so the admin never sees it.
    assert setup["code"] is None and setup["link"] is None

    # Exactly one templated email — the setup code.
    invite_calls = [c for c in captured_emails if c[0] == "send_templated"]
    assert len(invite_calls) == 1
    _, kwargs = invite_calls[0]
    assert kwargs["template"] == "doctor_invite"
    assert kwargs["to"] == "asha.silva@example.com"
    assert kwargs["context"]["mode"] == "rotation"
    assert kwargs["context"]["code"]
    assert "/recovery?flow=" in kwargs["context"]["link"]
    assert kwargs["context"]["family_name"] == "Silva"

    # A live invite row records that the doctor is awaiting setup.
    rows = _invite_rows("asha.silva")
    assert len(rows) == 1
    assert rows[0].consumed_at is None


def test_create_doctor_shows_the_setup_code_by_default(
    admin_client, email_env, captured_emails,
):
    r = admin_client.post(
        "/doctors", json=_doctor_payload(), headers=_csrf(admin_client),
    )
    assert r.status_code == 201, r.text
    setup = r.json()["setup"]
    assert setup["delivery"] == "shown"
    assert setup["code"] and setup["link"].startswith("/recovery?flow=")
    # No email; the invite row is recorded all the same.
    invite_calls = [c for c in captured_emails if c[0] == "send_templated"]
    assert invite_calls == []
    rows = _invite_rows("asha.silva")
    assert len(rows) == 1
    assert rows[0].consumed_at is None


def test_create_doctor_without_email_configured_shows_the_code(
    admin_client, monkeypatch,
):
    """If RESEND_API_KEY is empty the code can't be emailed. The create
    still succeeds and the code is shown instead, so it's never lost.
    """
    from app.config import settings
    monkeypatch.setattr(settings, "RESEND_API_KEY", "")
    monkeypatch.setattr(settings, "RESEND_FROM", "")
    r = admin_client.post(
        "/doctors", json=_doctor_payload(emailSetupCode=True), headers=_csrf(admin_client),
    )
    assert r.status_code == 201, r.text
    assert r.json()["setup"]["delivery"] == "shown"
    assert r.json()["onboardingStatus"] == "awaiting_setup"


# ── Admin: reissue_invite endpoint ─────────────────────────────────

def test_reissue_invite_revokes_prior(
    admin_client, email_env, captured_emails,
):
    # Create, emailing the first code.
    r = admin_client.post(
        "/doctors", json=_doctor_payload(emailSetupCode=True), headers=_csrf(admin_client),
    )
    assert r.status_code == 201
    doctor_id = r.json()["id"]

    # Re-issue: emailed by default.
    r = admin_client.post(
        f"/doctors/{doctor_id}/invites", headers=_csrf(admin_client),
    )
    assert r.status_code == 200, r.text
    assert r.json()["delivery"] == "emailed"

    # Two templated calls now; only the latest invite row is unconsumed.
    invite_calls = [c for c in captured_emails if c[0] == "send_templated"]
    assert len(invite_calls) == 2
    rows = _invite_rows("asha.silva")
    assert len(rows) == 2
    assert rows[0].consumed_at is not None  # superseded
    assert rows[1].consumed_at is None      # current


def test_reissue_invite_404_for_unknown_doctor(admin_client, email_env):
    r = admin_client.post("/doctors/9999/invites", headers=_csrf(admin_client))
    assert r.status_code == 404


# ── Doctor: onboarding GET + POST ──────────────────────────────────

def test_onboarding_has_no_page_for_a_rotation_invite(admin_client, identity):
    """An existing doctor's setup code is recorded as a rotation invite,
    hashed from its Kratos flow. Neither the flow id nor that preimage is
    an onboarding token."""
    from app.services import doctor_invites

    r = admin_client.post(
        "/doctors", json=_doctor_payload(), headers=_csrf(admin_client),
    )
    assert r.status_code == 201, r.text
    db = SessionLocal()
    try:
        _, code = doctor_invites.issue_rotation(db, identity, doctor_id=r.json()["id"])
    finally:
        db.close()

    for token in (code.flow_id, f"kratos-flow:{code.flow_id}"):
        r = admin_client.get(f"/doctor-onboarding/{token}")
        assert r.status_code == 404, r.text
        assert r.json()["detail"]["error"] == "invite_not_found"


def test_onboarding_peek_404_for_unknown_token(client, initialized_system):
    r = client.get("/doctor-onboarding/totally-fake-token")
    assert r.status_code == 404
    assert r.json()["detail"]["error"] == "invite_not_found"


def test_onboarding_complete_is_single_use(client, initialized_system):
    from app.services import doctor_invites
    db = SessionLocal()
    try:
        _, raw = doctor_invites.issue_new_doctor(
            db, email="asha.silva@example.com", family_name=None,
        )
    finally:
        db.close()

    r1 = client.post(f"/doctor-onboarding/{raw}", json=_submission())
    assert r1.status_code == 200, r1.text
    assert r1.json()["setup"]["delivery"] == "shown"

    r2 = client.post(f"/doctor-onboarding/{raw}", json=_submission())
    assert r2.status_code == 404
    assert r2.json()["detail"]["error"] == "invite_not_found"


# ── Doctor: onboarding routes are public (no session needed) ───────

def test_onboarding_does_not_require_session(client, seeded_doctor):
    """The doctor isn't logged in yet — these endpoints accept anonymous
    requests guarded only by the token. Verify no `current_user`
    dependency is wired in by checking 404 vs 401 on a stale token.
    """
    # Stale → 404, not 401. (401 would mean an auth dep ran first.)
    r = client.get("/doctor-onboarding/stale-token")
    assert r.status_code == 404


def test_onboarding_blocked_pre_init(client):
    """Before /setup/initialize, the gate 409s anything non-setup."""
    r = client.get("/doctor-onboarding/any-token")
    assert r.status_code == 409
    assert r.json()["detail"]["error"] == "setup_required"
