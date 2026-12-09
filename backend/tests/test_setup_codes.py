"""Setup codes: how every account gets access now (#220, plan §3.3, D25, D28).

Nobody types a password into the app. Creating an account, creating a
doctor, resetting a password and finishing doctor onboarding each issue a
setup code (a Kratos recovery code), which the person redeems on
/recovery to choose a password in Kratos. These tests use the in-memory
Kratos from conftest's `identity` fixture.

What's pinned here:
- the code is shown once, or emailed, and never emailed for admin
  accounts, placeholder addresses, or when email can't go out (D25);
- a reset signs the person out and kills the old password before the
  code is issued;
- "awaiting setup" for operating accounts, and rotation invites for
  doctors, which have no onboarding page of their own.

Failure handling (Kratos down, a commit lost) is in
test_identity_compensation.py.
"""
import hashlib
from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from app.database import SessionLocal
from app.models import Account, Doctor, DoctorInvite
from app.security import hash_password
from tests.cookies import sign_in, use_cookies


STAMP = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="


def _csrf(client) -> dict[str, str]:
    return {"X-CSRF-Token": client.cookies.get("csrf_token")}


def _seed(username: str, role: str, *, email: str | None = None, password: str | None = None) -> None:
    db = SessionLocal()
    try:
        db.add(Account(
            username=username, role=role, email=email,
            password=hash_password(password) if password else None,
        ))
        db.commit()
    finally:
        db.close()


def _account(username: str) -> Account:
    db = SessionLocal()
    try:
        account = db.get(Account, username)
        assert account is not None
        db.expunge(account)
        return account
    finally:
        db.close()


@pytest.fixture
def sysadmin(client, initialized_system):
    _seed("ops", "sys-admin", email="ops@clinic.example")
    sign_in(client, "ops")
    return client


def _create(client, email: str, role: str = "healthworker", **extra):
    return client.post(
        "/accounts", json={"email": email, "role": role, **extra}, headers=_csrf(client),
    )


# ── creating an account ──────────────────────────────────────────────


def test_creating_an_account_creates_its_identity_and_shows_a_code(sysadmin, identity):
    r = _create(sysadmin, "nurse.joy@clinic.example", fullName="Nurse Joy")
    assert r.status_code == 201, r.text
    body = r.json()
    setup = body["setup"]
    assert setup["delivery"] == "shown"
    assert setup["code"].isdigit()
    assert setup["link"].startswith("/recovery?flow=")
    assert setup["emailedTo"] is None

    account = _account(body["username"])
    # Kratos holds the password; the app has none (D28).
    assert account.password is None
    assert account.kratos_identity_id == identity.by_email("nurse.joy@clinic.example")
    fake = identity.identities[account.kratos_identity_id]
    assert fake.codes[-1].code == setup["code"]
    assert setup["link"] == fake.codes[-1].path

    # "Awaiting setup" until Kratos reports a password (#222).
    assert account.setup_code_issued_at is not None
    assert account.setup_code_expires_at == fake.codes[-1].expires_at
    row = next(a for a in sysadmin.get("/accounts").json() if a["username"] == body["username"])
    assert row["setupCodeExpiresAt"] is not None


def test_the_code_expires_in_24_hours(sysadmin):
    setup = _create(sysadmin, "a@clinic.example").json()["setup"]
    expires = datetime.fromisoformat(setup["expiresAt"])
    hours = (expires - datetime.now(timezone.utc)).total_seconds() / 3600
    assert 23.9 < hours <= 24


def test_a_password_in_the_request_is_ignored(sysadmin):
    r = _create(sysadmin, "b@clinic.example", password="correct-horse-battery-staple")
    assert r.status_code == 201
    assert _account(r.json()["username"]).password is None


def test_an_account_without_a_local_password_cannot_use_the_local_login(sysadmin):
    username = _create(sysadmin, "c@clinic.example").json()["username"]
    r = sysadmin.post("/auth/login", json={"username": username, "password": ""})
    assert r.status_code in (401, 422)
    r = sysadmin.post("/auth/login", json={"username": username, "password": "anything-at-all"})
    assert r.status_code == 401
    assert r.json()["detail"]["error"] == "invalid_credentials"


def test_a_code_is_emailed_when_asked(sysadmin, email_env, captured_emails):
    r = _create(sysadmin, "hw@clinic.example", emailSetupCode=True, fullName="Hema")
    assert r.status_code == 201, r.text
    setup = r.json()["setup"]
    # Emailed codes aren't in the response: the admin never sees them.
    assert setup == {
        "delivery": "emailed", "code": None, "link": None,
        "emailedTo": "hw@clinic.example", "expiresAt": setup["expiresAt"],
    }
    [(_, mail)] = captured_emails
    assert mail["to"] == "hw@clinic.example"
    assert mail["template"] == "setup_code"
    ctx = mail["context"]
    assert ctx["code"].isdigit()
    assert ctx["link"].startswith("http://testserver/recovery?flow=")
    assert ctx["name"] == "Hema"
    assert ctx["reset"] is False


@pytest.mark.parametrize("role,email", [
    # D25: admin accounts get their codes in person.
    ("admin", "boss@clinic.example"),
    # A placeholder address receives no mail (§3.2).
    ("healthworker", "nomail@haputele.local"),
])
def test_some_codes_are_never_emailed(sysadmin, email_env, captured_emails, role, email):
    r = _create(sysadmin, email, role=role, emailSetupCode=True)
    assert r.status_code == 201, r.text
    assert r.json()["setup"]["delivery"] == "shown"
    assert r.json()["setup"]["code"]
    assert captured_emails == []


def test_a_code_is_shown_when_email_is_not_configured(sysadmin):
    r = _create(sysadmin, "d@clinic.example", emailSetupCode=True)
    assert r.status_code == 201
    assert r.json()["setup"]["delivery"] == "shown"


def test_a_code_is_shown_when_sending_fails(sysadmin, email_env, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("resend down")

    monkeypatch.setattr("app.services.setup_codes.send_templated", boom)
    r = _create(sysadmin, "e@clinic.example", emailSetupCode=True)
    assert r.status_code == 201
    setup = r.json()["setup"]
    assert setup["delivery"] == "shown" and setup["code"]


def test_a_suppressed_address_gets_the_code_shown(sysadmin, email_env, monkeypatch):
    monkeypatch.setattr("app.services.setup_codes.send_templated", lambda *a, **k: None)
    r = _create(sysadmin, "f@clinic.example", emailSetupCode=True)
    assert r.json()["setup"]["delivery"] == "shown"


# ── resetting a password ─────────────────────────────────────────────


def test_a_reset_signs_out_replaces_the_identity_then_issues_a_code(client, sysadmin, identity):
    username = _create(sysadmin, "g@clinic.example").json()["username"]
    old_id = _account(username).kratos_identity_id
    old_codes = list(identity.identities[old_id].codes)
    ops = dict(client.cookies)
    their_session = sign_in(client, username)
    assert client.get("/auth/me").status_code == 200

    use_cookies(client, ops)
    identity.calls.clear()
    r = client.post(f"/accounts/{username}/reset-password", headers=_csrf(client))
    assert r.status_code == 200, r.text
    setup = r.json()
    assert setup["delivery"] == "shown" and setup["code"]

    # Kratos can't revoke a code, so the identity goes, and its codes with it.
    new_id = _account(username).kratos_identity_id
    assert new_id is not None and new_id != old_id
    assert old_id not in identity.identities
    assert old_codes and identity.identities[new_id].codes[0].code == setup["code"]
    assert identity.identities[new_id].email == "g@clinic.example"
    assert identity.identities[new_id].active
    assert identity.calls == [
        ("revoke_sessions", old_id), ("delete", old_id),
        ("create", "g@clinic.example"), ("issue_setup_code", new_id),
    ]

    use_cookies(client, their_session)
    assert client.get("/auth/me").status_code == 401


def test_a_reset_can_email_a_healthworker(sysadmin, email_env, captured_emails):
    username = _create(sysadmin, "h@clinic.example").json()["username"]
    r = sysadmin.post(
        f"/accounts/{username}/reset-password", json={"emailSetupCode": True},
        headers=_csrf(sysadmin),
    )
    assert r.json()["delivery"] == "emailed"
    assert captured_emails[-1][1]["context"]["reset"] is True
    assert captured_emails[-1][1]["subject"] == "Your password was reset"


def test_resetting_an_account_from_before_kratos_gives_it_an_identity(client, sysadmin, identity):
    """Accounts created before #220 have a local password and no identity.
    A reset creates the identity and ends the local password too."""
    _seed("old_hw", "healthworker", email="old@clinic.example", password="Old-Password-1234")
    r = client.post("/accounts/old_hw/reset-password", headers=_csrf(client))
    assert r.status_code == 200, r.text
    account = _account("old_hw")
    assert account.kratos_identity_id == identity.by_email("old@clinic.example")
    assert account.password is None
    r = client.post("/auth/login", json={"username": "old_hw", "password": "Old-Password-1234"})
    assert r.status_code == 401


def test_an_account_without_an_email_cannot_be_reset(client, sysadmin, identity):
    _seed("no_email", "healthworker", password="Old-Password-1234")
    before = _account("no_email")
    ops = dict(client.cookies)
    their_session = sign_in(client, "no_email")
    use_cookies(client, ops)

    r = client.post("/accounts/no_email/reset-password", headers=_csrf(client))
    assert r.status_code == 422
    assert r.json()["detail"]["error"] == "email_required"
    # Refused before anything changed: not signed out, password intact.
    after = _account("no_email")
    assert after.password == before.password
    assert after.session_version == before.session_version
    assert identity.calls == []
    use_cookies(client, their_session)
    assert client.get("/auth/me").status_code == 200


def test_the_sysadmin_changes_their_own_password_in_kratos_not_here(sysadmin):
    r = sysadmin.post("/accounts/ops/reset-password", headers=_csrf(sysadmin))
    assert r.status_code == 403
    assert r.json()["detail"]["error"] == "cannot_manage_role"


def test_an_admin_cannot_reset_another_admin(client, sysadmin):
    username = _create(sysadmin, "other.admin@clinic.example", role="admin").json()["username"]
    _seed("adm", "admin", email="adm@clinic.example")
    sign_in(client, "adm")
    r = client.post(f"/accounts/{username}/reset-password", headers=_csrf(client))
    assert r.status_code == 403


# ── doctors ──────────────────────────────────────────────────────────


def _doctor_body(email: str, **extra) -> dict:
    return {
        "givenName": "Ada", "familyName": "Perera", "contact": "+94 77 000 0000",
        "email": email, "slmcRegistrationNumber": "SLMC-1", "qualifications": "MBBS",
        "practitionerAddress": "1 Main St", "instituteName": "Clinic",
        "rubberStampImage": STAMP, **extra,
    }


def _invites(doctor_id: int) -> list[DoctorInvite]:
    db = SessionLocal()
    try:
        return list(db.scalars(
            select(DoctorInvite).where(DoctorInvite.doctor_id == doctor_id).order_by(DoctorInvite.id)
        ))
    finally:
        db.close()


def test_a_legacy_doctor_create_shows_a_code_and_awaits_setup(sysadmin, identity):
    r = sysadmin.post("/doctors", json=_doctor_body("ada@clinic.example"), headers=_csrf(sysadmin))
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["onboardingStatus"] == "awaiting_setup"
    setup = body["setup"]
    assert setup["delivery"] == "shown" and setup["code"]

    account = _account(body["username"])
    assert account.password is None
    assert account.kratos_identity_id == identity.by_email("ada@clinic.example")
    # Doctors track setup with their rotation invite, not the account columns.
    assert account.setup_code_issued_at is None
    [invite] = _invites(body["id"])
    flow_id = setup["link"].split("flow=")[1]
    assert invite.token_hash == hashlib.sha256(f"kratos-flow:{flow_id}".encode()).hexdigest()
    assert invite.consumed_at is None


def test_creating_a_doctor_issues_a_code_for_the_identity_it_just_made(sysadmin, identity):
    r = sysadmin.post("/doctors", json=_doctor_body("al@clinic.example"), headers=_csrf(sysadmin))
    assert r.status_code == 201, r.text
    # Nothing to replace yet: no revoke or delete, so creating a doctor
    # doesn't depend on Hydra either.
    assert [c for c, _ in identity.calls] == ["create", "issue_setup_code"]


def test_a_legacy_doctor_create_can_email_the_code(sysadmin, email_env, captured_emails):
    r = sysadmin.post(
        "/doctors", json=_doctor_body("ben@clinic.example", emailSetupCode=True),
        headers=_csrf(sysadmin),
    )
    assert r.json()["setup"]["delivery"] == "emailed"
    [(_, mail)] = captured_emails
    assert mail["template"] == "doctor_invite"
    assert mail["context"]["mode"] == "rotation"
    assert mail["context"]["link"].startswith("http://testserver/recovery?flow=")


def test_a_placeholder_doctor_gets_the_code_shown(sysadmin, email_env, captured_emails):
    r = sysadmin.post(
        "/doctors", json=_doctor_body("drnomail@haputele.local", emailSetupCode=True),
        headers=_csrf(sysadmin),
    )
    assert r.status_code == 201, r.text
    assert r.json()["setup"]["delivery"] == "shown"
    assert captured_emails == []


def test_reissuing_ends_the_earlier_codes_and_supersedes_the_old_invite(sysadmin, identity, email_env, captured_emails):
    doctor = sysadmin.post("/doctors", json=_doctor_body("cy@clinic.example"), headers=_csrf(sysadmin)).json()
    old_id = _account(doctor["username"]).kratos_identity_id
    identity.calls.clear()
    r = sysadmin.post(f"/doctors/{doctor['id']}/invites", headers=_csrf(sysadmin))
    assert r.status_code == 200, r.text
    # Emailed by default, and not worded as a reset.
    assert r.json()["delivery"] == "emailed"
    assert captured_emails[-1][1]["subject"] == "Choose your password"
    # The first code went with the old identity: a mistyped address that
    # received it can't use it.
    assert old_id not in identity.identities
    assert [c for c, _ in identity.calls] == [
        "revoke_sessions", "delete", "create", "issue_setup_code",
    ]
    first, second = _invites(doctor["id"])
    assert first.consumed_at is not None and second.consumed_at is None


def test_a_reissue_with_an_empty_body_is_still_emailed(sysadmin, email_env, captured_emails):
    doctor = sysadmin.post("/doctors", json=_doctor_body("cz@clinic.example"), headers=_csrf(sysadmin)).json()
    r = sysadmin.post(f"/doctors/{doctor['id']}/invites", json={}, headers=_csrf(sysadmin))
    assert r.status_code == 200, r.text
    assert r.json()["delivery"] == "emailed"
    r = sysadmin.post(
        f"/doctors/{doctor['id']}/invites", json={"emailSetupCode": False}, headers=_csrf(sysadmin),
    )
    assert r.json()["delivery"] == "shown"


def test_resetting_a_doctor_signs_them_out_and_kills_the_password(client, sysadmin, identity):
    doctor = sysadmin.post("/doctors", json=_doctor_body("di@clinic.example"), headers=_csrf(sysadmin)).json()
    ops = dict(client.cookies)
    their_session = sign_in(client, doctor["username"])
    use_cookies(client, ops)
    identity.calls.clear()

    r = client.post(f"/doctors/{doctor['id']}/reset-password", headers=_csrf(client))
    assert r.status_code == 200, r.text
    assert r.json()["delivery"] == "shown"
    assert [c for c, _ in identity.calls] == [
        "revoke_sessions", "delete", "create", "issue_setup_code",
    ]
    use_cookies(client, their_session)
    assert client.get("/auth/me").status_code == 401


def test_a_rejected_doctor_has_no_login_to_set_up(sysadmin, identity):
    db = SessionLocal()
    try:
        _seed("dr_rej", "doctor")
        now = datetime.now(timezone.utc)
        db.add(Doctor(
            username="dr_rej", given_name="R", family_name="J", contact="1",
            email="rej@clinic.example", slmc_registration_number="S", qualifications="Q",
            practitioner_address="A", institute_name="I", rubber_stamp_key="k",
            active=False, created_at=now, rejected_at=now,
        ))
        db.commit()
        doctor_id = db.scalar(select(Doctor.doctor_id).where(Doctor.username == "dr_rej"))
    finally:
        db.close()
    r = sysadmin.post(f"/doctors/{doctor_id}/invites", headers=_csrf(sysadmin))
    assert r.status_code == 409
    assert r.json()["detail"]["error"] == "doctor_rejected"


# ── onboarding ───────────────────────────────────────────────────────


def _invite_new_doctor(client, email: str) -> str:
    from app.services import doctor_invites

    db = SessionLocal()
    try:
        _, raw = doctor_invites.issue_new_doctor(db, email=email)
        return raw
    finally:
        db.close()


def _onboarding_body() -> dict:
    body = _doctor_body("ignored@clinic.example")
    del body["email"]
    return body


def test_onboarding_returns_a_code_to_the_browser(client, sysadmin, identity):
    raw = _invite_new_doctor(client, "eve@clinic.example")
    peek = client.get(f"/doctor-onboarding/{raw}")
    assert peek.json() == {"mode": "new", "email": "eve@clinic.example", "familyName": None}

    r = client.post(f"/doctor-onboarding/{raw}", json=_onboarding_body())
    assert r.status_code == 200, r.text
    setup = r.json()["setup"]
    assert setup["delivery"] == "shown" and setup["code"]
    assert setup["link"].startswith("/recovery?flow=")

    db = SessionLocal()
    try:
        doctor = db.scalar(select(Doctor).where(Doctor.email == "eve@clinic.example"))
        account = db.get(Account, doctor.username)
        assert account.kratos_identity_id == identity.by_email("eve@clinic.example")
        assert account.password is None
        doctor_id = doctor.doctor_id
    finally:
        db.close()
    # Still in the approval queue: the code doesn't make it "awaiting setup".
    r = sysadmin.get(f"/doctors/{doctor_id}")
    assert r.json()["onboardingStatus"] == "awaiting_approval"


def test_resetting_an_unapproved_doctor_keeps_them_in_the_approval_queue(client, sysadmin):
    raw = _invite_new_doctor(client, "fay@clinic.example")
    client.post(f"/doctor-onboarding/{raw}", json=_onboarding_body())
    db = SessionLocal()
    try:
        doctor_id = db.scalar(select(Doctor.doctor_id).where(Doctor.email == "fay@clinic.example"))
    finally:
        db.close()

    r = sysadmin.post(f"/doctors/{doctor_id}/reset-password", headers=_csrf(sysadmin))
    assert r.status_code == 200, r.text
    # The reset records a live rotation invite, but approval comes first:
    # Approve/Reject show only for awaiting_approval.
    assert len([i for i in _invites(doctor_id) if i.consumed_at is None]) == 1
    assert sysadmin.get(f"/doctors/{doctor_id}").json()["onboardingStatus"] == "awaiting_approval"
    pending = sysadmin.get("/doctors", params={"status": "awaiting_approval"}).json()
    assert doctor_id in [d["id"] for d in pending]


def test_a_rotation_invite_has_no_onboarding_page(client, sysadmin):
    doctor = sysadmin.post("/doctors", json=_doctor_body("fay@clinic.example"), headers=_csrf(sysadmin)).json()
    flow_id = doctor["setup"]["link"].split("flow=")[1]
    # The invite row's hash is of this string; it must not work as a token.
    token = f"kratos-flow:{flow_id}"
    assert client.get(f"/doctor-onboarding/{token}").status_code == 404
    r = client.post(f"/doctor-onboarding/{token}", json=_onboarding_body())
    assert r.status_code == 404
    assert r.json()["detail"]["error"] == "invite_not_found"


# ── email templates ──────────────────────────────────────────────────


@pytest.mark.parametrize("reset", [False, True])
def test_the_setup_code_template_carries_the_code_and_link(reset):
    from app.services.email import render

    html, text = render(
        "setup_code", name="Hema", code="482913",
        link="https://app.example/recovery?flow=f1", expires_hours=24, reset=reset,
    )
    for part in (html, text):
        assert "482913" in part
        assert "https://app.example/recovery?flow=f1" in part
        assert "24 hours" in part
        assert ("no longer works" in part) is reset


def test_the_rotation_invite_carries_the_code():
    from app.services.email import render

    html, text = render(
        "doctor_invite", mode="rotation", family_name="Perera", code="111222",
        link="https://app.example/recovery?flow=f2", expires_hours=24, reset=False,
    )
    for part in (html, text):
        assert "111222" in part and "/recovery?flow=f2" in part
        assert "doctor-onboarding" not in part


def test_the_approval_email_names_the_login_email():
    from app.services.email import render

    html, text = render(
        "doctor_approved", family_name="Perera", email="ada@clinic.example",
        login_link="https://app.example/login",
    )
    for part in (html, text):
        assert "ada@clinic.example" in part
        assert "username" not in part
