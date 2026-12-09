"""What happens when Kratos or the database fails part-way (plan §3.4).

There's no transaction spanning Kratos and the app, so each write has an
order and a fallback:
- creates make the identity first and delete it if the commit fails;
- an email change writes Kratos first and puts the old address back if
  the commit fails;
- anything that takes access away commits first, so a Kratos failure
  afterwards leaves the person more locked out, never less, and is only
  logged (the reconcile job, #222, converges it);
- a reset that can't reach Kratos is a 503 after the sign-out committed.

The in-memory Kratos (conftest's `identity`) fails a method when its name
is in `identity.fail`. A lost commit is simulated by making the router's
`commit` raise as a lost race on the email index would.
"""
from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from app.database import SessionLocal
from app.models import Account, Doctor
from app.services.accounts import EmailTaken
from tests.cookies import sign_in, use_cookies


STAMP = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="


def _csrf(client) -> dict[str, str]:
    return {"X-CSRF-Token": client.cookies.get("csrf_token")}


def _maybe_account(username: str) -> Account | None:
    db = SessionLocal()
    try:
        account = db.get(Account, username)
        if account is not None:
            db.expunge(account)
        return account
    finally:
        db.close()


def _account(username: str) -> Account:
    account = _maybe_account(username)
    assert account is not None, f"no account {username!r}"
    return account


def _account_by_email(email: str) -> Account | None:
    db = SessionLocal()
    try:
        return db.scalar(select(Account).where(Account.email == email))
    finally:
        db.close()


@pytest.fixture
def sysadmin(client, initialized_system):
    db = SessionLocal()
    try:
        db.add(Account(username="ops", role="sys-admin", email="ops@clinic.example"))
        db.commit()
    finally:
        db.close()
    sign_in(client, "ops")
    return client


def _lose_commit(monkeypatch, module: str) -> None:
    """The router's commit fails as if another request took the email."""
    def lost(db):
        db.rollback()
        raise EmailTaken

    monkeypatch.setattr(f"{module}.commit", lost)


def _create(client, email: str, role: str = "healthworker"):
    return client.post("/accounts", json={"email": email, "role": role}, headers=_csrf(client))


def _doctor_body(email: str) -> dict:
    return {
        "givenName": "Ada", "familyName": "Perera", "contact": "+94 77 000 0000",
        "email": email, "slmcRegistrationNumber": "SLMC-1", "qualifications": "MBBS",
        "practitionerAddress": "1 Main St", "instituteName": "Clinic",
        "rubberStampImage": STAMP,
    }


# ── creates: identity first, deleted if the commit fails ─────────────


def test_kratos_down_creates_nothing(sysadmin, identity):
    identity.fail.add("create")
    r = _create(sysadmin, "a@clinic.example")
    assert r.status_code == 503
    assert r.json()["detail"]["error"] == "identity_unavailable"
    assert _account_by_email("a@clinic.example") is None


def test_an_email_kratos_already_has_is_taken(sysadmin, identity):
    # An identity the app doesn't know, say left over from a failed cleanup.
    identity.create("b@clinic.example")
    r = _create(sysadmin, "b@clinic.example")
    assert r.status_code == 422
    assert r.json()["detail"]["error"] == "email_taken"
    assert _account_by_email("b@clinic.example") is None


def test_a_lost_commit_deletes_the_new_identity(sysadmin, identity, monkeypatch):
    _lose_commit(monkeypatch, "app.routers.accounts")
    r = _create(sysadmin, "c@clinic.example")
    assert r.status_code == 422
    assert ("create", "c@clinic.example") in identity.calls
    assert identity.by_email("c@clinic.example") is None
    assert _account_by_email("c@clinic.example") is None


def test_an_account_whose_code_failed_is_still_created(sysadmin, identity):
    identity.fail.add("issue_setup_code")
    r = _create(sysadmin, "d@clinic.example")
    assert r.status_code == 201, r.text
    assert r.json()["setup"] is None
    account = _account_by_email("d@clinic.example")
    assert account is not None and account.kratos_identity_id is not None
    # Reset issues the code once Kratos is back.
    identity.fail.clear()
    r = sysadmin.post(f"/accounts/{account.username}/reset-password", headers=_csrf(sysadmin))
    assert r.status_code == 200 and r.json()["code"]


def test_a_lost_doctor_commit_deletes_the_new_identity(sysadmin, identity, monkeypatch):
    _lose_commit(monkeypatch, "app.routers.doctors")
    r = sysadmin.post("/doctors", json=_doctor_body("dr@clinic.example"), headers=_csrf(sysadmin))
    assert r.status_code == 409
    assert identity.by_email("dr@clinic.example") is None


def test_a_lost_onboarding_commit_deletes_the_new_identity(client, sysadmin, identity, monkeypatch):
    from app.services import doctor_invites

    db = SessionLocal()
    try:
        _, raw = doctor_invites.issue_new_doctor(db, email="new.dr@clinic.example")
    finally:
        db.close()
    _lose_commit(monkeypatch, "app.services.doctor_invites")
    body = _doctor_body("ignored@x.example")
    del body["email"]
    r = client.post(f"/doctor-onboarding/{raw}", json=body)
    assert r.status_code == 409
    assert identity.by_email("new.dr@clinic.example") is None
    # The invite wasn't consumed, so the doctor can try again.
    monkeypatch.undo()
    assert client.get(f"/doctor-onboarding/{raw}").status_code == 200


# ── email change: Kratos first, restored if the commit fails ─────────


def test_an_email_change_updates_kratos(sysadmin, identity):
    username = _create(sysadmin, "e@clinic.example").json()["username"]
    r = sysadmin.patch(f"/accounts/{username}", json={"email": "e2@clinic.example"}, headers=_csrf(sysadmin))
    assert r.status_code == 200, r.text
    identity_id = _account(username).kratos_identity_id
    assert identity.identities[identity_id].email == "e2@clinic.example"


def test_an_email_kratos_holds_elsewhere_is_refused(sysadmin, identity):
    username = _create(sysadmin, "f@clinic.example").json()["username"]
    identity.create("orphan@clinic.example")
    r = sysadmin.patch(f"/accounts/{username}", json={"email": "orphan@clinic.example"}, headers=_csrf(sysadmin))
    assert r.status_code == 422
    assert r.json()["detail"]["error"] == "email_taken"
    assert _account(username).email == "f@clinic.example"


def test_a_lost_email_commit_puts_kratos_back(sysadmin, identity, monkeypatch):
    username = _create(sysadmin, "g@clinic.example").json()["username"]
    identity_id = _account(username).kratos_identity_id
    _lose_commit(monkeypatch, "app.routers.accounts")
    r = sysadmin.patch(
        f"/accounts/{username}", json={"email": "g2@clinic.example", "fullName": "G"},
        headers=_csrf(sysadmin),
    )
    assert r.status_code == 422
    assert identity.identities[identity_id].email == "g@clinic.example"
    account = _account(username)
    assert account.email == "g@clinic.example" and account.full_name is None


def test_kratos_down_leaves_the_email_alone(sysadmin, identity):
    username = _create(sysadmin, "h@clinic.example").json()["username"]
    identity.fail.add("set_email")
    r = sysadmin.patch(f"/accounts/{username}", json={"email": "h2@clinic.example"}, headers=_csrf(sysadmin))
    assert r.status_code == 503
    assert _account(username).email == "h@clinic.example"


def test_a_doctor_email_change_updates_kratos(sysadmin, identity):
    doctor = sysadmin.post("/doctors", json=_doctor_body("i@clinic.example"), headers=_csrf(sysadmin)).json()
    identity.create("taken@clinic.example")
    r = sysadmin.patch(f"/doctors/{doctor['id']}", json={"email": "taken@clinic.example"}, headers=_csrf(sysadmin))
    assert r.status_code == 409
    assert r.json()["detail"]["error"] == "email_already_used"
    r = sysadmin.patch(f"/doctors/{doctor['id']}", json={"email": "i2@clinic.example"}, headers=_csrf(sysadmin))
    assert r.status_code == 200, r.text
    assert r.json()["email"] == "i2@clinic.example"
    identity_id = _account(doctor["username"]).kratos_identity_id
    assert identity.identities[identity_id].email == "i2@clinic.example"


# ── revocations: the app commits first, Kratos failures are logged ───


def test_disable_and_enable_follow_in_kratos(sysadmin, identity):
    username = _create(sysadmin, "j@clinic.example").json()["username"]
    identity_id = _account(username).kratos_identity_id
    assert sysadmin.post(f"/accounts/{username}/disable", headers=_csrf(sysadmin)).status_code == 200
    assert identity.identities[identity_id].active is False
    assert sysadmin.post(f"/accounts/{username}/enable", headers=_csrf(sysadmin)).status_code == 200
    assert identity.identities[identity_id].active is True


def test_disable_holds_when_kratos_is_down_and_a_retry_catches_up(client, sysadmin, identity, caplog):
    username = _create(sysadmin, "k@clinic.example").json()["username"]
    identity_id = _account(username).kratos_identity_id
    ops = dict(client.cookies)
    their_session = sign_in(client, username)
    use_cookies(client, ops)

    identity.fail.add("set_active")
    r = client.post(f"/accounts/{username}/disable", headers=_csrf(client))
    assert r.status_code == 200
    assert r.json()["disabledAt"] is not None
    assert "identity write failed after commit" in caplog.text
    use_cookies(client, their_session)
    assert client.get("/auth/me").status_code == 401

    identity.fail.clear()
    use_cookies(client, ops)
    assert client.post(f"/accounts/{username}/disable", headers=_csrf(client)).status_code == 200
    assert identity.identities[identity_id].active is False


def test_delete_removes_the_identity_and_survives_kratos_failing(sysadmin, identity):
    first = _create(sysadmin, "l@clinic.example").json()["username"]
    first_id = _account(first).kratos_identity_id
    assert sysadmin.delete(f"/accounts/{first}", headers=_csrf(sysadmin)).status_code == 204
    assert first_id not in identity.identities

    second = _create(sysadmin, "m@clinic.example").json()["username"]
    identity.fail.add("delete")
    assert sysadmin.delete(f"/accounts/{second}", headers=_csrf(sysadmin)).status_code == 204
    assert _maybe_account(second) is None


def test_a_reset_kratos_cannot_start_is_a_503_after_the_sign_out(client, sysadmin, identity):
    username = _create(sysadmin, "n@clinic.example").json()["username"]
    old_id = _account(username).kratos_identity_id
    ops = dict(client.cookies)
    their_session = sign_in(client, username)
    use_cookies(client, ops)

    identity.fail.add("delete")
    r = client.post(f"/accounts/{username}/reset-password", headers=_csrf(client))
    assert r.status_code == 503
    assert r.json()["detail"]["error"] == "identity_unavailable"
    use_cookies(client, their_session)
    assert client.get("/auth/me").status_code == 401
    # Nothing was deleted, so the account still points at a real identity.
    assert _account(username).kratos_identity_id == old_id
    assert old_id in identity.identities

    identity.fail.clear()
    use_cookies(client, ops)
    assert client.post(f"/accounts/{username}/reset-password", headers=_csrf(client)).status_code == 200
    assert old_id not in identity.identities


def test_a_reset_that_deletes_but_cannot_create_leaves_no_dangling_id(client, sysadmin, identity):
    username = _create(sysadmin, "n2@clinic.example").json()["username"]
    old_id = _account(username).kratos_identity_id

    identity.fail.add("create")
    r = sysadmin.post(f"/accounts/{username}/reset-password", headers=_csrf(sysadmin))
    assert r.status_code == 503
    # The old identity is gone and the account doesn't still name it.
    assert old_id not in identity.identities
    assert _account(username).kratos_identity_id is None

    # The admin's retry creates the replacement and issues the code.
    identity.fail.clear()
    r = sysadmin.post(f"/accounts/{username}/reset-password", headers=_csrf(sysadmin))
    assert r.status_code == 200, r.text
    new_id = _account(username).kratos_identity_id
    assert new_id is not None and identity.identities[new_id].email == "n2@clinic.example"


def test_a_reset_keeps_a_disabled_account_unable_to_sign_in(sysadmin, identity):
    username = _create(sysadmin, "n3@clinic.example").json()["username"]
    assert sysadmin.post(f"/accounts/{username}/disable", headers=_csrf(sysadmin)).status_code == 200

    r = sysadmin.post(f"/accounts/{username}/reset-password", headers=_csrf(sysadmin))
    assert r.status_code == 200, r.text
    new_id = _account(username).kratos_identity_id
    assert identity.identities[new_id].active is False

    assert sysadmin.post(f"/accounts/{username}/enable", headers=_csrf(sysadmin)).status_code == 200
    assert identity.identities[new_id].active is True


# ── doctors' revocations ─────────────────────────────────────────────


def _pending_doctor(identity) -> tuple[int, str]:
    """A self-onboarded doctor awaiting approval, with an identity."""
    db = SessionLocal()
    try:
        identity_id = identity.create("pending@clinic.example")
        db.add(Account(
            username="pending", role="doctor", email="pending@clinic.example",
            kratos_identity_id=identity_id,
        ))
        db.add(Doctor(
            username="pending", given_name="P", family_name="D", contact="1",
            email="pending@clinic.example", slmc_registration_number="S",
            qualifications="Q", practitioner_address="A", institute_name="I",
            rubber_stamp_key="k", active=True, created_at=datetime.now(timezone.utc),
        ))
        db.commit()
        return db.scalar(select(Doctor.doctor_id).where(Doctor.username == "pending")), str(identity_id)
    finally:
        db.close()


def test_a_doctor_awaiting_approval_can_still_set_up_after_a_reset(sysadmin, identity):
    doctor_id, old_id = _pending_doctor(identity)
    r = sysadmin.post(f"/doctors/{doctor_id}/reset-password", headers=_csrf(sysadmin))
    assert r.status_code == 200, r.text
    new_id = _account("pending").kratos_identity_id
    assert str(new_id) != old_id
    # Pending isn't deactivated: they must be able to redeem the code.
    assert identity.identities[new_id].active is True


def test_a_reset_keeps_a_deactivated_doctor_unable_to_sign_in(sysadmin, identity):
    doctor = sysadmin.post("/doctors", json=_doctor_body("gone@clinic.example"), headers=_csrf(sysadmin)).json()
    assert sysadmin.delete(f"/doctors/{doctor['id']}", headers=_csrf(sysadmin)).status_code == 204

    r = sysadmin.post(f"/doctors/{doctor['id']}/reset-password", headers=_csrf(sysadmin))
    assert r.status_code == 200, r.text
    new_id = _account(doctor["username"]).kratos_identity_id
    assert identity.identities[new_id].active is False


def test_rejecting_deletes_the_identity_and_frees_the_email(sysadmin, identity):
    doctor_id, _ = _pending_doctor(identity)
    r = sysadmin.post(f"/doctors/{doctor_id}/reject", json={"reason": "no"}, headers=_csrf(sysadmin))
    assert r.status_code == 200, r.text
    account = _account("pending")
    assert account.email is None and account.kratos_identity_id is None
    assert identity.by_email("pending@clinic.example") is None
    # The address can be invited again, in the app and in Kratos.
    assert identity.create("pending@clinic.example")


def test_rejecting_holds_when_kratos_is_down(sysadmin, identity):
    doctor_id, _ = _pending_doctor(identity)
    identity.fail.update({"delete", "revoke_sessions"})
    r = sysadmin.post(f"/doctors/{doctor_id}/reject", json={}, headers=_csrf(sysadmin))
    assert r.status_code == 200
    assert r.json()["onboardingStatus"] == "rejected"
    assert _account("pending").kratos_identity_id is None


def test_deactivating_a_doctor_makes_the_identity_inactive(sysadmin, identity):
    doctor = sysadmin.post("/doctors", json=_doctor_body("o@clinic.example"), headers=_csrf(sysadmin)).json()
    identity_id = _account(doctor["username"]).kratos_identity_id
    identity.calls.clear()
    assert sysadmin.delete(f"/doctors/{doctor['id']}", headers=_csrf(sysadmin)).status_code == 204
    assert identity.identities[identity_id].active is False
    assert [c for c, _ in identity.calls] == ["set_active", "revoke_sessions"]

    r = sysadmin.patch(f"/doctors/{doctor['id']}", json={"active": True}, headers=_csrf(sysadmin))
    assert r.status_code == 200
    assert identity.identities[identity_id].active is True
    r = sysadmin.patch(f"/doctors/{doctor['id']}", json={"active": False}, headers=_csrf(sysadmin))
    assert identity.identities[identity_id].active is False


def test_deactivating_holds_when_kratos_is_down(sysadmin, identity):
    doctor = sysadmin.post("/doctors", json=_doctor_body("p@clinic.example"), headers=_csrf(sysadmin)).json()
    identity.fail.add("set_active")
    assert sysadmin.delete(f"/doctors/{doctor['id']}", headers=_csrf(sysadmin)).status_code == 204
    db = SessionLocal()
    try:
        assert db.get(Doctor, doctor["id"]).active is False
    finally:
        db.close()


def test_purging_a_rejected_doctor_needs_no_kratos(sysadmin, identity):
    doctor_id, _ = _pending_doctor(identity)
    sysadmin.post(f"/doctors/{doctor_id}/reject", json={}, headers=_csrf(sysadmin))
    identity.calls.clear()
    identity.fail.update({"delete", "revoke_sessions"})
    assert sysadmin.delete(f"/doctors/{doctor_id}/purge", headers=_csrf(sysadmin)).status_code == 204
    # The identity went with the rejection; there's nothing left to call.
    assert identity.calls == []
    assert _maybe_account("pending") is None
