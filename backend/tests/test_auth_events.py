"""The app's auth audit trail, `auth_events` (#222, plan §8.7).

Every change to who can sign in is recorded with who did it (`actor`: an
admin's username, or `kratos`, `reconcile`, `cli`), why (`reason`), the
request's IP and request id. Kratos keeps its own records of sign-ins and
password changes; this is the app's half. No foreign key to accounts, so
the trail outlives a deleted account. Webhook and reconcile writes are
pinned in test_kratos_webhook.py and test_identity_reconcile.py.
"""
from datetime import datetime, timezone

import pytest

from app.database import SessionLocal
from app.models import Account, AuthEvent
from app.observability import client_ip_var, request_id_var
from app.services import auth_events
from tests.cookies import sign_in
from tests.kratos_support import add_account, add_doctor, auth_trail, get_account  # noqa: F401  (fixture)


def _csrf(client) -> dict[str, str]:
    return {"X-CSRF-Token": client.cookies.get("csrf_token")}


@pytest.fixture
def admin(client, initialized_system, identity):
    add_account(identity, "ops", role="sys-admin")
    sign_in(client, "ops")
    return client


def _events(trail, username):
    return [(e.event, e.actor, e.reason) for e in trail(username)]


def test_disabling_an_account_is_recorded_with_its_admin_and_request(admin, identity, auth_trail):
    add_account(identity, "nimal")
    r = admin.post("/accounts/nimal/disable", headers={**_csrf(admin), "X-Request-ID": "req-abc-123"})
    assert r.status_code == 200, r.text

    assert _events(auth_trail, "nimal") == [
        ("sessions_revoked", "ops", "account_disabled"),
        ("account_disabled", "ops", None),
    ]
    event = auth_trail("nimal")[-1]
    assert event.ip == "testclient"
    assert event.request_id == "req-abc-123"
    assert event.kratos_identity_id is not None


def test_enabling_an_account_is_recorded(admin, identity, auth_trail):
    add_account(identity, "nimal", disabled=True)
    assert admin.post("/accounts/nimal/enable", headers=_csrf(admin)).status_code == 200
    assert _events(auth_trail, "nimal") == [("account_enabled", "ops", None)]


def test_a_repeated_disable_isnt_recorded_twice(admin, identity, auth_trail):
    add_account(identity, "nimal")
    admin.post("/accounts/nimal/disable", headers=_csrf(admin))
    admin.post("/accounts/nimal/disable", headers=_csrf(admin))
    assert [e for e, _, _ in _events(auth_trail, "nimal")].count("account_disabled") == 1


def test_a_deleted_accounts_trail_outlives_it(admin, identity, auth_trail):
    identity_id = add_account(identity, "nimal")
    assert admin.delete("/accounts/nimal", headers=_csrf(admin)).status_code == 204
    [event] = auth_trail("nimal")
    assert (event.event, event.actor, event.kratos_identity_id) == ("account_deleted", "ops", identity_id)
    assert event.detail == {"role": "healthworker"}


def test_creating_an_account_records_its_setup_code(admin, auth_trail):
    r = admin.post("/accounts", json={"email": "new.nurse@clinic.example", "role": "healthworker"},
                   headers=_csrf(admin))
    assert r.status_code == 201, r.text
    username = r.json()["username"]
    [event] = auth_trail(username)
    assert (event.event, event.actor) == ("setup_code_issued", "ops")
    assert "expires_at" in event.detail
    # The code itself is never recorded.
    assert r.json()["setup"]["code"] not in str(event.detail)


def test_a_reset_is_recorded_with_its_admin(admin, identity, auth_trail):
    add_account(identity, "nimal")
    r = admin.post("/accounts/nimal/reset-password", json={}, headers=_csrf(admin))
    assert r.status_code == 200, r.text
    assert _events(auth_trail, "nimal") == [
        ("sessions_revoked", "ops", "password_reset"),
        ("password_reset", "ops", None),
        ("setup_code_issued", "ops", None),
    ]


def test_deactivating_and_reactivating_a_doctor_is_recorded(admin, identity, auth_trail):
    _, doctor_id = add_doctor(identity, "dr_perera")
    r = admin.patch(f"/doctors/{doctor_id}", json={"active": False}, headers=_csrf(admin))
    assert r.status_code == 200, r.text
    r = admin.patch(f"/doctors/{doctor_id}", json={"active": True}, headers=_csrf(admin))
    assert r.status_code == 200, r.text
    assert _events(auth_trail, "dr_perera") == [
        ("sessions_revoked", "ops", "doctor_deactivated"),
        ("doctor_deactivated", "ops", None),
        ("doctor_reactivated", "ops", None),
    ]


@pytest.mark.parametrize("again", ["patch", "delete"])
def test_deactivating_an_inactive_doctor_again_changes_and_records_nothing(
    admin, identity, auth_trail, again,
):
    _, doctor_id = add_doctor(identity, "dr_perera")
    r = admin.patch(f"/doctors/{doctor_id}", json={"active": False}, headers=_csrf(admin))
    assert r.status_code == 200, r.text
    version = get_account("dr_perera").session_version

    if again == "patch":
        r = admin.patch(f"/doctors/{doctor_id}", json={"active": False}, headers=_csrf(admin))
        assert r.status_code == 200, r.text
    else:
        r = admin.delete(f"/doctors/{doctor_id}", headers=_csrf(admin))
        assert r.status_code == 204, r.text

    assert get_account("dr_perera").session_version == version
    assert _events(auth_trail, "dr_perera") == [
        ("sessions_revoked", "ops", "doctor_deactivated"),
        ("doctor_deactivated", "ops", None),
    ]


def test_deleting_an_active_doctor_is_recorded(admin, identity, auth_trail):
    _, doctor_id = add_doctor(identity, "dr_perera")
    version = get_account("dr_perera").session_version
    r = admin.delete(f"/doctors/{doctor_id}", headers=_csrf(admin))
    assert r.status_code == 204, r.text
    assert get_account("dr_perera").session_version == version + 1
    assert _events(auth_trail, "dr_perera") == [
        ("sessions_revoked", "ops", "doctor_deactivated"),
        ("doctor_deactivated", "ops", None),
    ]


def test_rejecting_a_doctor_records_the_identity_whose_sessions_ended(admin, identity, auth_trail):
    from app.models import Doctor

    identity_id, doctor_id = add_doctor(identity, "dr_perera")
    db = SessionLocal()
    try:
        pending = db.get(Doctor, doctor_id)
        assert pending is not None
        pending.approved_at = None
        db.commit()
    finally:
        db.close()

    r = admin.post(f"/doctors/{doctor_id}/reject", json={"reason": "blurry stamp"}, headers=_csrf(admin))

    assert r.status_code == 200, r.text
    assert [(e.event, e.actor, e.reason, e.kratos_identity_id) for e in auth_trail("dr_perera")] == [
        ("sessions_revoked", "ops", "doctor_rejected", identity_id),
        ("doctor_rejected", "ops", None, identity_id),
    ]


def test_reissuing_a_doctors_code_records_the_admin(admin, identity, auth_trail):
    _, doctor_id = add_doctor(identity, "dr_perera")
    r = admin.post(f"/doctors/{doctor_id}/invites", json={"emailSetupCode": False}, headers=_csrf(admin))
    assert r.status_code == 200, r.text
    assert ("setup_code_issued", "ops", None) in _events(auth_trail, "dr_perera")


def test_a_browser_ending_its_kratos_session_is_recorded_without_whose(
    client, initialized_system, identity, auth_trail,
):
    from app.services.identity import SESSION_COOKIE

    cookie = identity.sign_in_browser(identity.create("shared.pc@clinic.example"))
    client.cookies.set(SESSION_COOKIE, cookie)
    r = client.post("/auth/kratos/sign-out", headers={"Sec-Fetch-Site": "same-origin"})
    assert r.status_code == 204
    [event] = auth_trail()
    assert (event.event, event.actor, event.username, event.kratos_identity_id) == (
        "kratos_session_ended", "browser", None, None)
    assert event.ip == "testclient" and event.request_id


def test_no_kratos_session_to_end_records_nothing(client, initialized_system, identity, auth_trail):
    from app.services.identity import SESSION_COOKIE

    client.cookies.set(SESSION_COOKIE, "not-a-live-session")
    assert client.post("/auth/kratos/sign-out", headers={"Sec-Fetch-Site": "same-origin"}).status_code == 204
    assert auth_trail() == []


# ── signing in and out (#221's routes) ───────────────────────────────


def test_signing_in_through_hydra_is_recorded_with_its_amr(
    client, initialized_system, fake_hydra, identity, auth_trail,
):
    from tests.fake_hydra import sign_in as hydra_sign_in

    identity_id = add_account(identity, "nimal")
    r = hydra_sign_in(client, fake_hydra, str(identity_id))
    assert r.status_code == 303, r.text

    [event] = auth_trail("nimal")
    assert (event.event, event.actor, event.kratos_identity_id) == ("signed_in", "nimal", identity_id)
    assert event.detail == {"amr": ["password"]}
    assert event.ip == "testclient" and event.request_id


def test_a_refusal_at_the_gate_is_recorded_with_the_code_shown(
    client, initialized_system, fake_hydra, identity, auth_trail,
):
    from tests.fake_hydra import sign_in as hydra_sign_in

    identity_id = add_account(identity, "nimal", disabled=True)
    hydra_sign_in(client, fake_hydra, str(identity_id))

    [event] = auth_trail("nimal")
    assert (event.event, event.reason, event.kratos_identity_id) == (
        "sign_in_refused", "account_disabled", identity_id)


def test_an_identity_with_no_account_is_recorded_by_its_id(
    client, initialized_system, fake_hydra, identity, auth_trail,
):
    import uuid

    from tests.fake_hydra import sign_in as hydra_sign_in

    orphan = uuid.uuid4()
    hydra_sign_in(client, fake_hydra, str(orphan))

    [event] = auth_trail()
    assert (event.event, event.username, event.kratos_identity_id, event.reason) == (
        "sign_in_refused", None, orphan, "account_not_found")


def test_a_callback_without_a_verified_sign_in_records_nothing(
    client, initialized_system, fake_hydra, identity, auth_trail,
):
    # Any site can send a browser to the callback: only the log sees these.
    from tests.fake_hydra import query_of, start

    identity_id = add_account(identity, "nimal")
    location = start(client).headers["location"]
    code = fake_hydra.authorize(location, str(identity_id))
    r = client.get("/auth/callback", params={"code": code, "state": query_of(location)["state"] + "x"},
                   follow_redirects=False)
    assert r.status_code == 303
    assert auth_trail() == []


def test_signing_out_is_recorded_for_the_sessions_owner(client, initialized_system, identity, auth_trail):
    add_account(identity, "nimal")
    sign_in(client, "nimal")
    r = client.post("/auth/logout", headers=_csrf(client))
    assert r.status_code == 200, r.text
    [event] = auth_trail("nimal")
    assert (event.event, event.actor) == ("signed_out", "nimal")


def _commits_fail(monkeypatch):
    """From here on, the database takes no commit."""
    from sqlalchemy.exc import OperationalError
    from sqlalchemy.orm import Session

    def commit(self):
        raise OperationalError("COMMIT", {}, Exception("the server closed the connection (fake)"))

    monkeypatch.setattr(Session, "commit", commit)


def test_signing_out_doesnt_wait_on_the_audit_trail(client, initialized_system, identity, auth_trail, monkeypatch):
    add_account(identity, "nimal")
    sign_in(client, "nimal")
    _commits_fail(monkeypatch)

    r = client.post("/auth/logout", headers=_csrf(client))

    assert r.status_code == 200, r.text
    assert "redirectTo" in r.json()
    assert client.cookies.get("session") is None
    assert auth_trail("nimal") == []


def test_a_refusal_doesnt_wait_on_the_audit_trail(
    client, initialized_system, fake_hydra, identity, auth_trail, monkeypatch,
):
    from tests.fake_hydra import sign_in as hydra_sign_in

    identity_id = add_account(identity, "nimal", disabled=True)
    _commits_fail(monkeypatch)

    r = hydra_sign_in(client, fake_hydra, str(identity_id))

    assert r.status_code == 303, r.text
    assert "error=account_disabled" in r.headers["location"]
    # Kratos's sessions still end, so the next try asks for a password.
    assert ("revoke_sessions", identity_id) in identity.calls
    assert auth_trail("nimal") == []


def test_signing_out_without_a_session_records_nothing(client, initialized_system, identity, auth_trail):
    add_account(identity, "nimal")
    sign_in(client, "nimal")
    client.cookies.delete("session")
    assert client.post("/auth/logout", headers=_csrf(client)).status_code == 200
    assert auth_trail() == []


def test_the_local_sign_in_is_recorded_until_224(client, initialized_system, auth_trail):
    from app.security import hash_password

    db = SessionLocal()
    try:
        db.add(Account(username="legacy", role="healthworker", password=hash_password("pw-legacy-1")))
        db.add(Account(username="gone", role="healthworker", password=hash_password("pw-gone-1"),
                       disabled_at=datetime.now(timezone.utc)))
        db.commit()
    finally:
        db.close()

    assert client.post("/auth/login", json={"username": "legacy", "password": "pw-legacy-1"}).status_code == 200
    assert client.post("/auth/login", json={"username": "gone", "password": "pw-gone-1"}).status_code == 403

    assert [(e.event, e.reason, e.detail) for e in auth_trail("legacy")] == [
        ("signed_in", None, {"method": "local"})]
    assert [(e.event, e.reason, e.detail) for e in auth_trail("gone")] == [
        ("sign_in_refused", "account_disabled", {"method": "local"})]


def test_outside_a_request_there_is_no_ip_or_request_id(identity, auth_trail):
    assert request_id_var.get() is None and client_ip_var.get() is None
    db = SessionLocal()
    try:
        auth_events.record(db, auth_events.SIGNED_OUT, username="nimal", actor=auth_events.ACTOR_CLI)
        db.commit()
    finally:
        db.close()
    [event] = auth_trail("nimal")
    assert (event.ip, event.request_id, event.detail) == (None, None, {})


def test_the_model_matches_the_migration():
    assert AuthEvent.__table__.c.detail.server_default is not None
    assert not AuthEvent.__table__.foreign_keys
