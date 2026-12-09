"""The reconcile job (#222, plan §5.2(r), D26): app/scripts/identity_reconcile.py.

Kratos's webhook gets 3 tries within about 3 seconds and is then dropped,
and the app's writes to Kratos after a commit can fail. Every 5 minutes the
job converges what's left, against the in-memory Kratos here:

- a password changed after the account's `sessions_revoked_at` ends its
  app sessions (D26), and a password chosen after the setup code ends
  "awaiting setup";
- Kratos's state and email follow the app's;
- identities with no account are deleted once past a grace period, with a
  cap per run;
- an account whose identity is gone is only reported.
"""
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text

from app.config import settings
from app.database import SessionLocal, engine
from app.scripts import identity_reconcile as job
from app.services.identity import IdentityUnavailable
from tests.cookies import sign_in, use_cookies
from tests.kratos_support import (  # noqa: F401  (fixtures)
    add_account,
    add_doctor,
    add_rotation_invite,
    auth_trail,
    get_account,
    get_invite,
)


def _run(identity, now=None) -> job.Report:
    db = SessionLocal()
    try:
        return job.reconcile(db, identity, now=now)
    finally:
        db.close()


def _ago(**kw) -> datetime:
    return datetime.now(timezone.utc) - timedelta(**kw)


# ── password changes the webhook missed (D26) ────────────────────────


def test_a_missed_password_change_ends_the_app_sessions(identity, client, initialized_system, auth_trail):
    identity_id = add_account(identity, "nimal", sessions_revoked_at=_ago(hours=1))
    browser = sign_in(client, "nimal")
    before = get_account("nimal")
    identity.set_password(identity_id)

    report = _run(identity)

    assert report.sessions_revoked == ["nimal"]
    after = get_account("nimal")
    assert after.session_version == before.session_version + 1
    assert after.sessions_revoked_at and before.sessions_revoked_at
    assert after.sessions_revoked_at > before.sessions_revoked_at
    use_cookies(client, browser)
    assert client.get("/auth/me").status_code == 401
    [event] = [e for e in auth_trail("nimal") if e.event == "sessions_revoked"]
    assert (event.actor, event.reason) == ("reconcile", "password_changed")


def test_once_accounted_for_a_change_isnt_revoked_again(identity):
    identity_id = add_account(identity, "nimal", sessions_revoked_at=_ago(hours=1))
    identity.set_password(identity_id)
    _run(identity)
    version = get_account("nimal").session_version

    assert _run(identity).sessions_revoked == []
    assert get_account("nimal").session_version == version


def test_a_password_older_than_the_last_revocation_changes_nothing(identity):
    identity_id = add_account(identity, "nimal", sessions_revoked_at=_ago(minutes=1))
    identity.set_password(identity_id, at=_ago(days=2))
    assert _run(identity).sessions_revoked == []


def test_a_new_account_isnt_signed_out(identity):
    # The identity is created just before the account's insert, whose
    # sessions_revoked_at defaults to the insert time (clock_timestamp()).
    add_account(identity, "nimal")
    assert _run(identity).sessions_revoked == []


def test_an_account_from_before_0022_is_signed_out_once(identity):
    # sessions_revoked_at NULL: the app has never accounted for a password.
    identity_id = add_account(identity, "nimal", sessions_revoked_at=None)
    identity.set_password(identity_id, at=_ago(days=3))
    assert _run(identity).sessions_revoked == ["nimal"]
    assert _run(identity).sessions_revoked == []


def test_an_identity_whose_password_was_never_chosen_has_nothing_to_revoke(identity):
    # Kratos gives every identity a password credential; until it's first
    # written its updated_at equals its created_at [verified-live].
    add_account(identity, "nimal", sessions_revoked_at=None)
    assert _run(identity).sessions_revoked == []


def test_an_identity_created_after_the_last_revocation_isnt_a_password_change(identity):
    # A reset ends the sessions, then replaces the identity (#220): the new
    # identity is younger than sessions_revoked_at, but nobody chose its
    # password.
    identity_id = add_account(identity, "nimal", sessions_revoked_at=_ago(minutes=5))
    assert identity.identities[identity_id].created_at > get_account("nimal").sessions_revoked_at
    assert _run(identity).sessions_revoked == []


def test_an_account_without_an_identity_is_left_alone(identity):
    db = SessionLocal()
    db.execute(text("INSERT INTO accounts (username, role) VALUES ('legacy', 'healthworker')"))
    db.commit()
    db.close()
    report = _run(identity)
    assert report.accounts == 0
    assert report.sessions_revoked == []


# ── "awaiting setup" ─────────────────────────────────────────────────


def test_a_password_chosen_after_the_code_ends_awaiting_setup(identity, auth_trail):
    identity_id = add_account(identity, "nimal", setup_code_issued_at=_ago(minutes=30))
    identity.set_password(identity_id)

    report = _run(identity)

    assert report.setups_completed == ["nimal"]
    assert get_account("nimal").setup_code_issued_at is None
    assert [e.actor for e in auth_trail("nimal") if e.event == "setup_code_used"] == ["reconcile"]


def test_no_password_since_the_code_keeps_awaiting_setup(identity):
    issued = _ago(minutes=1)
    identity_id = add_account(identity, "nimal", setup_code_issued_at=issued)
    identity.identities[identity_id].password_updated_at = _ago(minutes=2)

    assert _run(identity).setups_completed == []
    assert get_account("nimal").setup_code_issued_at == issued


def test_a_doctor_who_chose_a_password_has_their_invite_used_up(identity):
    identity_id, doctor_id = add_doctor(identity, "dr_perera")
    invite = add_rotation_invite(doctor_id, created_at=_ago(minutes=30))
    chosen = _ago(minutes=5)
    identity.set_password(identity_id, at=chosen)

    report = _run(identity)

    assert report.setups_completed == ["dr_perera"]
    assert get_invite(invite).consumed_at == chosen


# ── Kratos's state follows the app ───────────────────────────────────


def test_a_disabled_account_whose_kratos_write_failed_is_deactivated(identity, auth_trail):
    identity_id = add_account(identity, "nimal", disabled=True)
    assert identity.identities[identity_id].active

    report = _run(identity)

    assert report.states_restored == ["nimal"]
    assert identity.identities[identity_id].active is False
    assert identity.identities[identity_id].sessions_revoked == 1
    [event] = [e for e in auth_trail("nimal") if e.event == "identity_state_restored"]
    assert event.detail == {"active": False}
    assert _run(identity).states_restored == []


def test_an_enabled_account_whose_kratos_write_failed_is_reactivated(identity):
    identity_id = add_account(identity, "nimal")
    identity.identities[identity_id].active = False

    assert _run(identity).states_restored == ["nimal"]
    assert identity.identities[identity_id].active is True
    assert identity.identities[identity_id].sessions_revoked == 0


@pytest.mark.parametrize("active,expected", [(False, False), (True, True)])
def test_a_doctors_identity_follows_their_active_flag(identity, active, expected):
    identity_id, _ = add_doctor(identity, "dr_perera", active=active)
    _run(identity)
    assert identity.identities[identity_id].active is expected


def test_a_pending_doctor_stays_active(identity):
    identity_id, doctor_id = add_doctor(identity, "dr_perera")
    db = SessionLocal()
    db.execute(text("UPDATE doctor SET approved_at = NULL WHERE doctor_id = :d"), {"d": doctor_id})
    db.commit()
    db.close()
    _run(identity)
    assert identity.identities[identity_id].active is True


@pytest.mark.parametrize("role,disabled,doctor_state", [
    ("healthworker", False, None),
    ("healthworker", True, None),
    ("doctor", False, "active"),
    ("doctor", False, "deactivated"),
    ("doctor", False, "pending"),
    ("doctor", False, "rejected"),
    ("doctor", True, "active"),
])
def test_reconcile_wants_the_state_a_reset_gives_a_new_identity(identity, role, disabled, doctor_state):
    from app.models import Account, Doctor
    from app.services.setup_codes import _may_sign_in

    if role == "doctor":
        add_doctor(identity, "subject", disabled=disabled)
        updates = {
            "active": "active = true", "deactivated": "active = false",
            "pending": "approved_at = NULL",
            "rejected": "rejected_at = now(), active = false",
        }[doctor_state]
        db = SessionLocal()
        db.execute(text(f"UPDATE doctor SET {updates} WHERE username = 'subject'"))
        db.commit()
        db.close()
    else:
        add_account(identity, "subject", role=role, disabled=disabled)
    db = SessionLocal()
    try:
        account = db.get(Account, "subject")
        assert account is not None
        doctor = db.query(Doctor).filter(Doctor.username == "subject").one_or_none()
        assert job.wants_active(account, doctor) == _may_sign_in(db, account)
    finally:
        db.close()


# ── Kratos's email follows the app ───────────────────────────────────


def test_kratos_email_drift_is_put_back(identity, auth_trail):
    identity_id = add_account(identity, "nimal", email="nimal@clinic.example")
    identity.identities[identity_id].email = "stale@clinic.example"

    report = _run(identity)

    assert report.emails_restored == ["nimal"]
    assert identity.identities[identity_id].email == "nimal@clinic.example"
    [event] = [e for e in auth_trail("nimal") if e.event == "identity_email_restored"]
    assert event.detail == {"from": "stale@clinic.example", "to": "nimal@clinic.example"}


def test_restoring_the_email_isnt_taken_for_a_password_change_next_run(identity):
    # Writing the email moves the password's updated_at in Kratos
    # [verified-live]. A drift written behind the app's back is signed out
    # once, as any unexplained change is; the restore itself isn't.
    identity_id = add_account(identity, "nimal", email="nimal@clinic.example")
    identity.set_email(identity_id, "stale@clinic.example")

    first = _run(identity)
    assert first.emails_restored == ["nimal"]
    assert first.sessions_revoked == ["nimal"]
    second = _run(identity)
    assert second.sessions_revoked == [] and second.emails_restored == []


# ── email changes the app makes ──────────────────────────────────────


@pytest.fixture
def admin(client, initialized_system, identity):
    add_account(identity, "ops", role="sys-admin")
    sign_in(client, "ops")
    return client


def _change_email(admin, username, email):
    r = admin.patch(f"/accounts/{username}", json={"email": email},
                    headers={"X-CSRF-Token": admin.cookies.get("csrf_token")})
    assert r.status_code == 200, r.text


def test_an_email_change_doesnt_sign_the_person_out(admin, identity):
    identity_id = add_account(identity, "nimal", email="nimal@clinic.example")
    identity.set_password(identity_id, at=_ago(days=1))
    version = get_account("nimal").session_version

    _change_email(admin, "nimal", "nimal.new@clinic.example")

    assert identity.identities[identity_id].email == "nimal.new@clinic.example"
    assert _run(identity).sessions_revoked == []
    assert get_account("nimal").session_version == version


def test_an_email_change_doesnt_hide_a_missed_password_change(admin, identity):
    # The person changed their password and the webhook was lost; then an
    # admin changed their email before reconcile ran.
    # The change reads the identity first and ends the sessions itself.
    identity_id = add_account(identity, "nimal", sessions_revoked_at=_ago(hours=1))
    identity.set_password(identity_id, at=_ago(minutes=2))
    version = get_account("nimal").session_version

    _change_email(admin, "nimal", "nimal.new@clinic.example")

    assert get_account("nimal").session_version == version + 1
    assert _run(identity).sessions_revoked == []
    assert get_account("nimal").session_version == version + 1


def test_a_reset_doesnt_leave_reconcile_a_password_to_revoke_again(admin, identity):
    # The reset's own password overwrite moves Kratos's updated_at
    # [verified-live]; the reset accounts for it.
    add_account(identity, "nimal")
    r = admin.post("/accounts/nimal/reset-password", json={},
                   headers={"X-CSRF-Token": admin.cookies.get("csrf_token")})
    assert r.status_code == 200, r.text
    assert _run(identity).sessions_revoked == []


# ── the app's own email writes don't end "awaiting setup" ────────────
# Kratos moves the password's updated_at on any email change
# [verified-live]: an admin correcting the address of someone who hasn't
# chosen a password yet mustn't look like them choosing one.


def _csrf(client) -> dict[str, str]:
    return {"X-CSRF-Token": client.cookies.get("csrf_token")}


def test_correcting_the_email_of_someone_awaiting_setup_doesnt_end_it(admin, identity, auth_trail):
    issued = _ago(minutes=30)
    identity_id = add_account(identity, "nimal", setup_code_issued_at=issued)

    _change_email(admin, "nimal", "nimal.new@clinic.example")

    report = _run(identity)
    assert report.setups_completed == [] and report.sessions_revoked == []
    assert get_account("nimal").setup_code_issued_at == issued
    assert "setup_code_used" not in [e.event for e in auth_trail("nimal")]
    # Choosing a password afterwards still ends it.
    identity.set_password(identity_id)
    assert _run(identity).setups_completed == ["nimal"]


def test_correcting_a_doctors_email_doesnt_use_up_their_rotation_invite(admin, identity):
    identity_id, doctor_id = add_doctor(identity, "dr_perera")
    invite = add_rotation_invite(doctor_id, created_at=_ago(minutes=30))

    r = admin.patch(f"/doctors/{doctor_id}", json={"email": "perera.new@clinic.example"},
                    headers=_csrf(admin))
    assert r.status_code == 200, r.text

    assert _run(identity).setups_completed == []
    assert get_invite(invite).consumed_at is None
    listed = admin.get("/doctors").json()
    assert next(d["onboardingStatus"] for d in listed if d["id"] == doctor_id) == "awaiting_setup"
    identity.set_password(identity_id)
    assert _run(identity).setups_completed == ["dr_perera"]
    assert get_invite(invite).consumed_at is not None


def test_a_password_chosen_before_an_email_correction_still_ends_setup(admin, identity):
    # The webhook was lost, and the admin corrected the email before
    # reconcile ran: the app's write mustn't hide the password.
    identity_id = add_account(identity, "nimal", setup_code_issued_at=_ago(minutes=30))
    identity.set_password(identity_id, at=_ago(minutes=2))

    _change_email(admin, "nimal", "nimal.new@clinic.example")
    _run(identity)

    assert get_account("nimal").setup_code_issued_at is None


def test_a_failed_email_change_isnt_taken_for_a_password(admin, identity, monkeypatch):
    # The commit fails after Kratos took the new address, so the app puts
    # the old one back: two writes of its own, neither a password.
    from app.services.accounts import EmailTaken

    issued = _ago(minutes=30)
    identity_id = add_account(identity, "nimal", setup_code_issued_at=issued)
    version = get_account("nimal").session_version

    def lost(db):
        db.rollback()
        raise EmailTaken

    monkeypatch.setattr("app.routers.accounts.commit", lost)
    r = admin.patch("/accounts/nimal", json={"email": "nimal.new@clinic.example"}, headers=_csrf(admin))
    assert r.status_code == 422
    assert identity.identities[identity_id].email == "nimal@clinic.example"

    report = _run(identity)
    assert report.setups_completed == [] and report.sessions_revoked == []
    after = get_account("nimal")
    assert after.setup_code_issued_at == issued
    assert after.session_version == version
    assert after.email == "nimal@clinic.example"


def _lands_then_fails(identity, monkeypatch, *, unreadable_after: bool = False):
    """Kratos takes the PATCH, but its answer is lost (a timeout): the call
    fails although the write is done. Returns the real `set_email`."""
    real = identity.set_email

    def set_email(identity_id, email):
        real(identity_id, email)
        if unreadable_after:
            identity.fail.add("get")
        raise IdentityUnavailable("read timed out (fake)")

    monkeypatch.setattr(identity, "set_email", set_email)
    return real


def test_an_email_write_kratos_took_though_the_call_failed_isnt_a_password(admin, identity, monkeypatch):
    issued = _ago(minutes=30)
    identity_id = add_account(identity, "nimal", setup_code_issued_at=issued)
    version = get_account("nimal").session_version
    real = _lands_then_fails(identity, monkeypatch)

    r = admin.patch("/accounts/nimal", json={"email": "nimal.new@clinic.example"}, headers=_csrf(admin))

    assert r.status_code == 503
    assert identity.identities[identity_id].email == "nimal.new@clinic.example"
    monkeypatch.setattr(identity, "set_email", real)
    report = _run(identity)
    # The app kept its old address, which Kratos gets back; neither write
    # is a password.
    assert report.emails_restored == ["nimal"]
    assert report.sessions_revoked == [] and report.setups_completed == []
    after = get_account("nimal")
    assert (after.email, after.session_version, after.setup_code_issued_at) == (
        "nimal@clinic.example", version, issued)
    assert _run(identity).sessions_revoked == []


def test_a_failed_looking_email_write_doesnt_hide_a_password_found_before_it(admin, identity, monkeypatch):
    # The webhook was lost; the email change finds the password on its
    # first read, and that survives the failure.
    identity_id = add_account(identity, "nimal", sessions_revoked_at=_ago(hours=1))
    identity.set_password(identity_id, at=_ago(minutes=2))
    version = get_account("nimal").session_version
    real = _lands_then_fails(identity, monkeypatch)

    r = admin.patch("/accounts/nimal", json={"email": "nimal.new@clinic.example"}, headers=_csrf(admin))

    assert r.status_code == 503
    assert get_account("nimal").session_version == version + 1
    monkeypatch.setattr(identity, "set_email", real)
    assert _run(identity).sessions_revoked == []
    assert get_account("nimal").session_version == version + 1


def test_a_failed_looking_email_write_that_cant_be_read_back_is_logged(admin, identity, monkeypatch, caplog):
    # The one case left: nothing records the write, so the next run will
    # take it for a password. An operator is told which account.
    add_account(identity, "nimal")
    _lands_then_fails(identity, monkeypatch, unreadable_after=True)

    with caplog.at_level("ERROR", logger="haputele.kratos_events"):
        r = admin.patch("/accounts/nimal", json={"email": "nimal.new@clinic.example"}, headers=_csrf(admin))

    assert r.status_code == 503
    [record] = [r for r in caplog.records if r.name == "haputele.kratos_events" and r.levelname == "ERROR"]
    assert "nimal" in record.getMessage() and "password" in record.getMessage()


# ── a write in flight, seen by a run in between ──────────────────────
# The app's email write moves Kratos's updated_at before the commit that
# records it as the app's own. A run listing in between must wait for that
# commit: the write holds the account's row until then.


def _in_background(fn):
    result: dict = {}

    def run():
        try:
            result["value"] = fn()
        except BaseException as exc:  # noqa: BLE001  (re-raised by the test)
            result["error"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, result


def _waits_for_a_lock(thread, timeout: float = 10.0) -> bool:
    """Whether some other session of this database comes to wait for a
    lock before `thread` ends. An autocommit connection: pg_stat_activity
    is a snapshot per transaction."""
    deadline = time.monotonic() + timeout
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as watcher:
        while time.monotonic() < deadline and thread.is_alive():
            if watcher.scalar(text(
                "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                "AND wait_event_type = 'Lock' AND pid <> pg_backend_pid()"
            )):
                return True
            time.sleep(0.02)
    return False


def _change_email_in_flight(identity, username, email, during):
    """`login_email_change` as a request makes it, with `during` run after
    the Kratos write and before the commit."""
    from app.models import Account
    from app.services.accounts import commit, login_email_change

    writer = SessionLocal()
    try:
        account = writer.get(Account, username)
        assert account is not None
        with login_email_change(writer, identity, account, email):
            during()
            commit(writer)
    finally:
        writer.close()


def _result(thread, result):
    thread.join(10)
    assert not thread.is_alive()
    if "error" in result:
        raise result["error"]
    return result["value"]


def test_a_run_waits_for_an_email_change_in_flight(identity, auth_trail):
    issued = _ago(minutes=30)
    identity_id = add_account(identity, "nimal", setup_code_issued_at=issued)
    version = get_account("nimal").session_version
    started = {}

    def run_meanwhile():
        started["run"] = _in_background(lambda: _run(identity))
        assert _waits_for_a_lock(started["run"][0]), "the run didn't wait for the commit"

    _change_email_in_flight(identity, "nimal", "nimal.new@clinic.example", run_meanwhile)

    report = _result(*started["run"])
    assert report.sessions_revoked == [] and report.setups_completed == []
    assert report.emails_restored == []
    after = get_account("nimal")
    assert (after.email, after.session_version, after.setup_code_issued_at) == (
        "nimal.new@clinic.example", version, issued)
    assert identity.identities[identity_id].email == "nimal.new@clinic.example"
    assert "setup_code_used" not in [e.event for e in auth_trail("nimal")]


def test_a_run_that_waited_finds_the_change_already_applied(identity):
    # The webhook was lost, and an admin's email change found the password
    # first: the run decides on what that change committed, so the
    # sessions end once.
    identity_id = add_account(identity, "nimal", sessions_revoked_at=_ago(hours=1))
    identity.set_password(identity_id, at=_ago(minutes=2))
    version = get_account("nimal").session_version
    started = {}

    def run_meanwhile():
        started["run"] = _in_background(lambda: _run(identity))
        assert _waits_for_a_lock(started["run"][0]), "the run didn't wait for the commit"

    _change_email_in_flight(identity, "nimal", "nimal.new@clinic.example", run_meanwhile)

    assert _result(*started["run"]).sessions_revoked == []
    assert get_account("nimal").session_version == version + 1


def test_restoring_the_email_of_someone_awaiting_setup_doesnt_end_it(identity):
    issued = _ago(minutes=30)
    identity_id = add_account(identity, "nimal", email="nimal@clinic.example", setup_code_issued_at=issued)
    # Drift without a password write (Kratos kept an address the app rolled back).
    identity.identities[identity_id].email = "stale@clinic.example"

    assert _run(identity).emails_restored == ["nimal"]
    report = _run(identity)
    assert report.setups_completed == [] and report.sessions_revoked == []
    assert get_account("nimal").setup_code_issued_at == issued


def test_a_password_change_after_the_listing_isnt_hidden_by_the_email_restore(identity, monkeypatch):
    # The run lists every identity first and works from that snapshot. A
    # password changed after the listing (its webhook lost) must still end
    # the sessions, although the restore moves updated_at past it.
    identity_id = add_account(identity, "nimal", email="nimal@clinic.example",
                              sessions_revoked_at=_ago(hours=1))
    identity.identities[identity_id].email = "stale@clinic.example"
    version = get_account("nimal").session_version
    listing = identity.list_all

    def list_then_change():
        records = list(listing())
        identity.set_password(identity_id)
        return iter(records)

    monkeypatch.setattr(identity, "list_all", list_then_change)
    first = _run(identity)
    monkeypatch.setattr(identity, "list_all", listing)
    second = _run(identity)

    assert first.emails_restored == ["nimal"]
    assert "nimal" in first.sessions_revoked + second.sessions_revoked
    assert get_account("nimal").session_version == version + 1


# ── identities with no account ───────────────────────────────────────


def test_an_old_identity_with_no_account_is_deleted(identity, auth_trail):
    orphan = identity.create("left.over@clinic.example")
    identity.identities[orphan].created_at = _ago(hours=3)

    report = _run(identity)

    assert report.orphans_deleted == [str(orphan)]
    assert orphan not in identity.identities
    assert ("revoke_sessions", orphan) in identity.calls
    [event] = auth_trail()
    assert (event.event, event.kratos_identity_id, event.reason) == ("identity_deleted", orphan, "no_account")


def test_an_orphan_already_gone_is_skipped_without_a_record(identity, auth_trail):
    # Listed, then deleted by something else (a reset deletes the identity
    # it replaces) before this run got to it.
    orphan = identity.create("replaced@clinic.example")
    identity.identities[orphan].created_at = _ago(hours=3)
    real_list_all = identity.list_all

    def list_then_delete():
        records = list(real_list_all())
        del identity.identities[orphan]
        yield from records

    identity.list_all = list_then_delete
    report = _run(identity)
    assert report.orphans_deleted == [] and report.errors == []
    assert ("delete", orphan) not in identity.calls
    assert auth_trail() == []


def test_a_new_identity_with_no_account_yet_is_left_for_now(identity):
    # A create makes the identity just before its commit.
    orphan = identity.create("being.created@clinic.example")
    report = _run(identity)
    assert report.orphans_deleted == []
    assert report.orphans_waiting == 1
    assert orphan in identity.identities


def test_too_many_orphans_and_none_are_deleted(identity, monkeypatch):
    monkeypatch.setattr(settings, "IDENTITY_RECONCILE_MAX_ORPHAN_DELETES", 2)
    orphans = [identity.create(f"o{i}@clinic.example") for i in range(3)]
    for o in orphans:
        identity.identities[o].created_at = _ago(days=1)

    report = _run(identity)

    assert report.orphans_deleted == []
    assert all(o in identity.identities for o in orphans)
    assert report.errors and "refusing" in report.errors[0]


def test_an_account_whose_identity_is_gone_is_only_reported(identity):
    identity_id = add_account(identity, "nimal")
    del identity.identities[identity_id]

    report = _run(identity)

    assert report.missing_identities == ["nimal"]
    assert ("get", identity_id) in identity.calls
    assert get_account("nimal").kratos_identity_id == identity_id


# ── failures ─────────────────────────────────────────────────────────


def test_one_accounts_failure_doesnt_stop_the_others(identity):
    stuck = add_account(identity, "aaa", disabled=True)
    drifted = add_account(identity, "bbb", email="bbb@clinic.example")
    identity.identities[drifted].email = "old@clinic.example"
    identity.fail.add("set_active")

    report = _run(identity)

    assert len(report.errors) == 1 and report.errors[0].startswith("aaa:")
    assert report.emails_restored == ["bbb"]
    assert identity.identities[stuck].active is True


def test_kratos_unreachable_fails_the_run(identity):
    identity.fail.add("list_all")
    with pytest.raises(IdentityUnavailable):
        _run(identity)


def test_main_exits_non_zero_when_kratos_is_down(identity):
    identity.fail.add("list_all")
    assert job.main([]) == 2


def test_main_exits_zero_on_a_clean_run(identity):
    add_account(identity, "nimal")
    assert job.main([]) == 0


def test_runs_dont_overlap(identity):
    with engine.connect() as other:
        other.execute(text("SELECT pg_advisory_lock(:k)"), {"k": job.LOCK_KEY})
        try:
            assert job.run_once(identity) is None
            assert identity.calls == []
        finally:
            other.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": job.LOCK_KEY})
    assert job.run_once(identity) is not None
