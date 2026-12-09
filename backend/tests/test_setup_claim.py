"""The setup claim's edges (plan §3.8, D29): the gate in each state, the
readiness check, a retried claim, re-issues and email corrections, the
token lasting until the sys-admin's first sign-in and no longer, and the
emergency command. `test_setup_flow.py` walks the happy path.
"""
import pytest
from sqlalchemy import text

from app.database import SessionLocal
from app.models import Account, SetupToken
from app.services import auth_events
from tests.fake_hydra import sign_in
from tests.kratos_support import auth_trail, kratos_secret  # noqa: F401
from tests.setup_support import (
    SYSADMIN_EMAIL,
    claim,
    claim_body,
    complete_setup,
    identity_of,
    sysadmin_signed_in,
)


def _error_code(resp) -> str:
    return resp.json()["detail"]["error"]


def _account(username: str = "ops") -> Account:
    db = SessionLocal()
    try:
        account = db.get(Account, username)
        assert account is not None
        db.expunge(account)
        return account
    finally:
        db.close()


def _live_tokens() -> int:
    db = SessionLocal()
    try:
        return db.query(SetupToken).filter(SetupToken.consumed_at.is_(None)).count()
    finally:
        db.close()


# ── the gate ─────────────────────────────────────────────────────────


def test_a_malformed_request_does_not_echo_the_token(client, seeded_setup_token):
    """A 422 repeats the offending input so a client can highlight it, but
    not a secret's: it would land in devtools and proxy logs."""
    body = claim_body(seeded_setup_token)
    body["token"] = [seeded_setup_token]
    r = client.post("/setup/claim", json=body)
    assert r.status_code == 422
    assert seeded_setup_token not in r.text
    assert "<redacted>" in r.text


def test_a_missing_field_does_not_echo_the_token(client, seeded_setup_token):
    """A missing field's `input` is the object that lacks it: the whole
    body, setup token included."""
    body = claim_body(seeded_setup_token)
    del body["sysAdmin"]
    r = client.post("/setup/claim", json=body)
    assert r.status_code == 422
    assert seeded_setup_token not in r.text
    assert "HapuTele Demo Clinic" in r.text  # the rest is still echoed


def test_unclaimed_opens_only_setup(client):
    assert client.get("/setup/status").status_code == 200
    for path in ("/auth/login", "/auth/me", "/sysadmin/me", "/patients"):
        r = client.get(path, follow_redirects=False)
        assert r.status_code == 409, path
        assert _error_code(r) == "setup_required"


def test_claimed_opens_auth_and_setup_only(client, seeded_setup_token, fake_hydra):
    claim(client, seeded_setup_token)
    # /auth/* is open, so the sys-admin can sign in.
    assert client.get("/auth/login", follow_redirects=False).status_code == 302
    assert client.get("/auth/me").status_code == 401
    # /setup/* still answers: the token still works.
    r = client.post("/setup/verify-token", json={"token": seeded_setup_token})
    assert r.status_code == 200
    assert r.json() == {"state": "claimed"}
    # Everything else waits for the first sign-in.
    for path in ("/sysadmin/me", "/accounts", "/patients"):
        r = client.get(path)
        assert r.status_code == 409, path
        assert _error_code(r) == "setup_required"


def test_ready_closes_setup_but_status(client, seeded_setup_token):
    sysadmin_signed_in(client, seeded_setup_token)
    assert client.get("/setup/status").json()["state"] == "ready"
    assert client.get("/sysadmin/me").status_code == 200
    for path, body in (
        ("/setup/verify-token", {"token": seeded_setup_token}),
        ("/setup/claim", claim_body(seeded_setup_token)),
        ("/setup/reissue", {"token": seeded_setup_token}),
    ):
        r = client.post(path, json=body)
        assert r.status_code == 409, path
        assert _error_code(r) == "setup_already_completed"


def test_kratos_hooks_work_while_claimed(client, seeded_setup_token, kratos_secret, identity):  # noqa: F811
    """The internal listener has no gate: a password chosen with the setup
    code is recorded before setup completes."""
    from fastapi.testclient import TestClient

    from app.internal import create_internal_app
    from tests.kratos_support import HEADERS

    claim(client, seeded_setup_token)
    identity_id = identity_of("ops")
    identity.set_password(identity_id)
    with TestClient(create_internal_app()) as internal:
        r = internal.post(
            "/internal/kratos/events",
            json={"event": "recovered", "identity_id": str(identity_id)},
            headers=HEADERS,
        )
    assert r.status_code == 200, r.text
    assert r.json()["outcome"] == "applied"


# ── readiness ────────────────────────────────────────────────────────


def test_status_reports_kratos_down(client, identity, fake_hydra):
    identity.fail.add("ready")
    body = client.get("/setup/status").json()
    assert (body["kratosReady"], body["oidcClientReady"]) == (False, True)


def test_status_reports_the_oidc_client_missing(client, fake_hydra):
    fake_hydra.clients.clear()
    body = client.get("/setup/status").json()
    assert (body["kratosReady"], body["oidcClientReady"]) == (True, False)


def test_status_reports_hydra_down(client, fake_hydra):
    fake_hydra.down = True
    body = client.get("/setup/status").json()
    assert body["oidcClientReady"] is False


def test_status_caches_readiness(client, identity, fake_hydra):
    """Public, and asked on every page load before setup completes: Kratos
    and Hydra are asked at most once every few seconds."""
    from app.routers.setup import clear_readiness_cache

    for _ in range(3):
        assert client.get("/setup/status").json()["kratosReady"] is True
    assert identity.calls.count(("ready", None)) == 1
    clear_readiness_cache()
    client.get("/setup/status")
    assert identity.calls.count(("ready", None)) == 2


def test_status_skips_the_checks_once_ready(client, seeded_setup_token, identity, fake_hydra):
    sysadmin_signed_in(client, seeded_setup_token)
    identity.calls.clear()
    fake_hydra.requests.clear()
    body = client.get("/setup/status").json()
    assert body["kratosReady"] is None and body["oidcClientReady"] is None
    assert ("ready", None) not in identity.calls
    assert not fake_hydra.requests


# ── the claim ────────────────────────────────────────────────────────


def test_claim_validates_before_touching_kratos(client, seeded_setup_token, identity):
    body = claim_body(seeded_setup_token)
    body["instituteIdentity"]["addressLines"] = ["  "]
    r = client.post("/setup/claim", json=body)
    assert r.status_code == 422
    assert _error_code(r) == "setup_address_required"

    r = client.post("/setup/claim", json=claim_body(seeded_setup_token, appTimezone="Mars/Base"))
    assert r.status_code == 422
    assert _error_code(r) == "setup_timezone_invalid"
    assert not identity.identities
    assert client.get("/setup/status").json()["state"] == "unclaimed"


def test_a_retried_claim_replaces_a_leftover_identity(client, seeded_setup_token, identity):
    """Registration is off, so an identity with the sys-admin's email and
    no account is left from a claim that failed part way. It might hold a
    password or a code someone has, so it's ended and deleted."""
    leftover = identity.create(SYSADMIN_EMAIL)
    claim(client, seeded_setup_token)
    assert leftover not in identity.identities
    assert ("revoke_sessions", leftover) in identity.calls
    assert identity_of("ops") != leftover
    assert identity.identities[identity_of("ops")].email == SYSADMIN_EMAIL


def test_a_claim_kratos_refuses_leaves_the_system_unclaimed(client, seeded_setup_token, identity):
    identity.fail.add("create")
    r = client.post("/setup/claim", json=claim_body(seeded_setup_token))
    assert r.status_code == 503
    assert _error_code(r) == "identity_unavailable"
    assert client.get("/setup/status").json()["state"] == "unclaimed"
    identity.fail.clear()
    claim(client, seeded_setup_token)


def test_a_claim_whose_commit_fails_deletes_its_identity(
    client, seeded_setup_token, identity, monkeypatch,
):
    from app.routers import setup as setup_router

    def boom(db):
        raise RuntimeError("database went away")

    monkeypatch.setattr(setup_router, "commit", boom)
    with pytest.raises(RuntimeError):
        client.post("/setup/claim", json=claim_body(seeded_setup_token))
    assert not identity.identities, "the identity was deleted again"
    assert [c[0] for c in identity.calls].count("delete") == 1


def test_a_claim_without_a_code_can_reissue(client, seeded_setup_token, identity):
    """Kratos failing after the commit leaves the claim standing; the
    wizard offers a re-issue."""
    identity.fail.add("issue_setup_code")
    out = claim(client, seeded_setup_token)
    assert out["setup"] is None
    assert client.get("/setup/status").json()["state"] == "claimed"
    identity.fail.clear()
    r = client.post("/setup/reissue", json={"token": seeded_setup_token})
    assert r.status_code == 200, r.text
    assert r.json()["setup"]["code"]


def test_the_claim_is_audited(client, seeded_setup_token, auth_trail):  # noqa: F811
    claim(client, seeded_setup_token)
    events = [(e.event, e.actor) for e in auth_trail("ops")]
    assert (auth_events.SETUP_CLAIMED, auth_events.ACTOR_SETUP_TOKEN) in events
    assert (auth_events.SETUP_CODE_ISSUED, auth_events.ACTOR_SETUP_TOKEN) in events


# ── re-issue ─────────────────────────────────────────────────────────


def test_reissue_replaces_the_identity(client, seeded_setup_token, identity, fake_hydra):
    """Earlier codes stop working, and so does a password chosen with one:
    the identity is replaced, as in a reset (§3.3)."""
    claim(client, seeded_setup_token)
    first = identity_of("ops")
    identity.set_password(first)

    r = client.post("/setup/reissue", json={"token": seeded_setup_token})
    assert r.status_code == 200, r.text
    out = r.json()
    assert (out["username"], out["email"]) == ("ops", SYSADMIN_EMAIL)
    assert out["setup"]["code"]

    second = identity_of("ops")
    assert second != first
    assert first not in identity.identities
    assert ("revoke_sessions", first) in identity.calls
    # The old identity can't sign in any more.
    r = sign_in(client, fake_hydra, str(first))
    assert "session" not in client.cookies
    assert client.get("/setup/status").json()["state"] == "claimed"


def test_reissue_corrects_the_email(client, seeded_setup_token, identity):
    claim(client, seeded_setup_token, email="opz@clinic.example")
    r = client.post(
        "/setup/reissue", json={"token": seeded_setup_token, "email": " Ops@Clinic.Example "},
    )
    assert r.status_code == 200, r.text
    assert r.json()["email"] == SYSADMIN_EMAIL
    # The username was derived at the claim and stays.
    assert r.json()["username"] == "opz"
    assert _account("opz").email == SYSADMIN_EMAIL
    assert identity.identities[identity_of("opz")].email == SYSADMIN_EMAIL
    assert not any(i.email == "opz@clinic.example" for i in identity.identities.values())


def test_reissue_clears_a_leftover_with_the_corrected_email(client, seeded_setup_token, identity):
    claim(client, seeded_setup_token, email="opz@clinic.example")
    leftover = identity.create(SYSADMIN_EMAIL)
    r = client.post("/setup/reissue", json={"token": seeded_setup_token, "email": SYSADMIN_EMAIL})
    assert r.status_code == 200, r.text
    assert leftover not in identity.identities


def test_reissue_after_setup_completes_is_refused_even_if_the_cache_lags(
    client, seeded_setup_token, identity,
):
    """The first sign-in can commit while a re-issue is under way. The
    re-issue checks again under the system_config lock, so it can't reset
    the sys-admin once setup is complete."""
    claim(client, seeded_setup_token)
    before = identity_of("ops")
    db = SessionLocal()
    try:
        # What the callback commits, without this process's cache seeing it.
        db.execute(text("UPDATE system_config SET setup_completed_at = NOW() WHERE id = 1"))
        db.commit()
    finally:
        db.close()
    r = client.post("/setup/reissue", json={"token": seeded_setup_token})
    assert r.status_code == 409
    assert _error_code(r) == "setup_already_completed"
    assert identity_of("ops") == before


def test_a_sign_in_a_reissue_voided_does_not_complete_setup(client, seeded_setup_token):
    """A sign-in through the identity a re-issue replaced, or minted with
    the session_version it bumped, is void: setup stays claimed."""
    from app.services import first_run

    claim(client, seeded_setup_token)
    before = _account()
    old_subject, minted = str(before.kratos_identity_id), before.session_version
    r = client.post("/setup/reissue", json={"token": seeded_setup_token})
    assert r.status_code == 200, r.text
    after = _account()
    db = SessionLocal()
    try:
        account = db.get(Account, "ops")
        for subject, version in [
            (old_subject, minted),
            (old_subject, after.session_version),  # read after the reset's first commit
            (str(after.kratos_identity_id), minted),
        ]:
            with pytest.raises(first_run.SignInVoided):
                first_run.complete_on_sign_in(
                    db, account, subject=subject, session_version=version,
                )
            db.rollback()
    finally:
        db.close()
    assert client.get("/setup/status").json()["state"] == "claimed"
    assert _live_tokens() == 1


def test_the_first_sign_in_waits_for_a_reissue_in_progress(client, seeded_setup_token):
    """Completing setup takes the setup lock a re-issue holds throughout,
    on another connection, so it runs after the re-issue, never during."""
    import threading

    from app.services import first_run

    claim(client, seeded_setup_token)
    account = _account()
    outcome: list[object] = []

    def sign_in():
        db = SessionLocal()
        try:
            acct = db.get(Account, "ops")
            try:
                outcome.append(first_run.complete_on_sign_in(
                    db, acct,
                    subject=str(account.kratos_identity_id),
                    session_version=account.session_version,
                ))
                db.commit()
            except first_run.SignInVoided as exc:
                db.rollback()
                outcome.append(exc)
        finally:
            db.close()

    with first_run.setup_lock():
        waiting = threading.Thread(target=sign_in)
        waiting.start()
        waiting.join(0.5)
        assert waiting.is_alive(), "completing setup didn't wait for the setup lock"
        # What a re-issue commits before releasing the lock.
        db = SessionLocal()
        try:
            db.execute(
                text("UPDATE accounts SET session_version = session_version + 1 WHERE username = 'ops'")
            )
            db.commit()
        finally:
            db.close()
    waiting.join(10)
    assert not waiting.is_alive()
    assert len(outcome) == 1 and isinstance(outcome[0], first_run.SignInVoided)
    assert client.get("/setup/status").json()["state"] == "claimed"


def test_a_reissue_that_timed_out_in_kratos_converges(
    client, seeded_setup_token, identity, monkeypatch,
):
    """Kratos created the replacement identity, but the reply never came:
    no account holds it. The next re-issue deletes it and goes on."""
    from app.services.identity import IdentityUnavailable

    claim(client, seeded_setup_token)
    real_create = identity.create

    def created_then_timed_out(email, *, active=True):
        real_create(email, active=active)
        raise IdentityUnavailable("timed out")

    monkeypatch.setattr(identity, "create", created_then_timed_out)
    r = client.post("/setup/reissue", json={"token": seeded_setup_token})
    assert r.status_code == 503, r.text
    assert _account().kratos_identity_id is None
    assert len(identity.identities) == 1  # the orphan
    monkeypatch.setattr(identity, "create", real_create)

    r = client.post("/setup/reissue", json={"token": seeded_setup_token})
    assert r.status_code == 200, r.text
    assert len(identity.identities) == 1
    assert identity_of("ops") is not None


def test_reissue_answers_busy_on_a_kratos_conflict(client, seeded_setup_token, identity, monkeypatch):
    """Kratos has the email under an identity made outside setup since the
    leftover check: 409 rather than 500. (Re-issues themselves take turns.)"""
    from app.services.identity import IdentityConflict

    claim(client, seeded_setup_token)

    def taken(email, *, active=True):
        raise IdentityConflict(email)

    monkeypatch.setattr(identity, "create", taken)
    r = client.post("/setup/reissue", json={"token": seeded_setup_token})
    assert r.status_code == 409
    assert _error_code(r) == "setup_busy"


def test_reissue_needs_the_token(client, seeded_setup_token, identity):
    claim(client, seeded_setup_token)
    before = identity_of("ops")
    r = client.post("/setup/reissue", json={"token": "wrong-token"})
    assert r.status_code == 401
    assert _error_code(r) == "setup_token_invalid"
    assert identity_of("ops") == before


def test_reissue_needs_a_claim(client, seeded_setup_token):
    r = client.post("/setup/reissue", json={"token": seeded_setup_token})
    assert r.status_code == 409
    assert _error_code(r) == "setup_not_claimed"


def test_reissue_validates_the_email(client, seeded_setup_token):
    claim(client, seeded_setup_token)
    r = client.post("/setup/reissue", json={"token": seeded_setup_token, "email": "not an email"})
    assert r.status_code == 422
    assert _error_code(r) == "email_invalid"


# ── the token lasts until the first sign-in ──────────────────────────


def test_the_first_sign_in_completes_setup(
    client, seeded_setup_token, identity, fake_hydra, auth_trail,  # noqa: F811
):
    claim(client, seeded_setup_token)
    assert _live_tokens() == 1, "the claim doesn't spend the token"

    r = sign_in(client, fake_hydra, str(identity_of("ops")))
    assert r.status_code == 303, r.text
    assert _live_tokens() == 0
    assert client.get("/setup/status").json()["state"] == "ready"
    events = [(e.event, e.actor) for e in auth_trail("ops")]
    assert (auth_events.SETUP_COMPLETED, "ops") in events

    # A later sign-in changes nothing.
    client.cookies.clear()
    assert sign_in(client, fake_hydra, str(identity_of("ops"))).status_code == 303
    assert [e.event for e in auth_trail("ops")].count(auth_events.SETUP_COMPLETED) == 1


def test_bootstrap_keeps_the_token_until_setup_completes(
    client, seeded_setup_token, tmp_path, monkeypatch, capsys,
):
    from app.scripts import bootstrap_setup_token as bootstrap
    from app.services import first_run

    token_file = tmp_path / "setup-token"
    monkeypatch.setattr(bootstrap, "SETUP_TOKEN_FILE", token_file)
    monkeypatch.setattr(first_run, "SETUP_TOKEN_FILE", token_file)
    token_file.write_text(seeded_setup_token)

    claim(client, seeded_setup_token)
    assert bootstrap.main() == 0
    # Claimed: the same token is kept and shown again.
    assert token_file.read_text() == seeded_setup_token
    assert seeded_setup_token in capsys.readouterr().out
    assert _live_tokens() == 1

    complete_setup("ops")
    assert not token_file.exists(), "completing setup removes the file"
    assert bootstrap.main() == 0
    assert not token_file.exists()
    assert _live_tokens() == 0


# ── the emergency command ────────────────────────────────────────────


def test_emergency_command_refuses_before_a_claim(client, identity, capsys):
    from app.scripts import sysadmin_setup_code

    assert sysadmin_setup_code.run(None, idp=identity) == 2
    assert "setup wizard" in capsys.readouterr().err
    assert not identity.identities


def test_emergency_command_resets_the_sysadmin(
    client, seeded_setup_token, identity, auth_trail, capsys,  # noqa: F811
):
    from app.scripts import sysadmin_setup_code

    sysadmin_signed_in(client, seeded_setup_token)
    before = identity_of("ops")
    session_version = _account().session_version

    assert sysadmin_setup_code.run(None, idp=identity) == 0
    out = capsys.readouterr().out
    after = identity_of("ops")
    assert after != before and before not in identity.identities
    assert identity.identities[after].codes[-1].code in out
    assert "/recovery?flow=" in out
    assert _account().session_version > session_version
    events = [(e.event, e.actor) for e in auth_trail("ops")]
    assert (auth_events.PASSWORD_RESET, auth_events.ACTOR_CLI) in events
    assert (auth_events.SETUP_CODE_ISSUED, auth_events.ACTOR_CLI) in events
    # Ending the old session: the client's cookie no longer works.
    assert client.get("/auth/me").status_code == 401


def test_emergency_command_changes_the_email(client, seeded_setup_token, identity, capsys):
    from app.scripts import sysadmin_setup_code

    sysadmin_signed_in(client, seeded_setup_token)
    assert sysadmin_setup_code.run("it@clinic.example", idp=identity) == 0
    assert _account().email == "it@clinic.example"
    assert identity.identities[identity_of("ops")].email == "it@clinic.example"
    assert "it@clinic.example" in capsys.readouterr().out


def test_emergency_command_refuses_an_email_in_use(client, seeded_setup_token, identity, capsys):
    from app.scripts import sysadmin_setup_code

    sysadmin_signed_in(client, seeded_setup_token)
    r = client.post(
        "/accounts", json={"email": "alice@clinic.example", "role": "admin"},
        headers={"X-CSRF-Token": client.cookies.get("csrf_token")},
    )
    assert r.status_code == 201, r.text
    before = identity_of("ops")
    assert sysadmin_setup_code.run("alice@clinic.example", idp=identity) == 2
    assert identity_of("ops") == before
    assert _account().email == SYSADMIN_EMAIL


def test_emergency_command_says_what_a_kratos_failure_left(
    client, seeded_setup_token, identity, capsys,
):
    from app.scripts import sysadmin_setup_code

    sysadmin_signed_in(client, seeded_setup_token)
    identity.fail.add("issue_setup_code")
    assert sysadmin_setup_code.run(None, idp=identity) == 1
    err = capsys.readouterr().err
    assert "No setup code was issued" in err
    assert "Run the command again" in err
    identity.fail.clear()
    assert sysadmin_setup_code.run(None, idp=identity) == 0


def test_emergency_command_asks_for_an_email_if_there_is_none(
    client, seeded_setup_token, identity, capsys,
):
    """A sys-admin from before 0020 can have no login email; the new
    identity needs one."""
    from app.scripts import sysadmin_setup_code

    sysadmin_signed_in(client, seeded_setup_token)
    db = SessionLocal()
    try:
        db.execute(text("UPDATE accounts SET email = NULL WHERE username = 'ops'"))
        db.commit()
    finally:
        db.close()
    before = identity_of("ops")
    assert sysadmin_setup_code.run(None, idp=identity) == 2
    assert "--email" in capsys.readouterr().err
    assert identity_of("ops") == before
    assert sysadmin_setup_code.run("it@clinic.example", idp=identity) == 0


def test_emergency_command_leaves_a_new_identity_alone_once_ready(
    client, seeded_setup_token, identity, capsys,
):
    """Once setup is complete, accounts are created without the setup
    lock: an identity with the email and no account may be one a create
    is about to commit. Only one older than the orphan grace is removed."""
    from datetime import timedelta

    from app.scripts import sysadmin_setup_code

    sysadmin_signed_in(client, seeded_setup_token)
    pending = identity.create("it@clinic.example")
    before = identity_of("ops")
    assert sysadmin_setup_code.run("it@clinic.example", idp=identity) == 2
    assert "no account holds yet" in capsys.readouterr().err
    assert pending in identity.identities
    assert identity_of("ops") == before
    assert _account().email == SYSADMIN_EMAIL

    identity.identities[pending].created_at -= timedelta(hours=2)
    assert sysadmin_setup_code.run("it@clinic.example", idp=identity) == 0
    assert pending not in identity.identities
    assert _account().email == "it@clinic.example"


def test_a_later_sign_in_opens_the_gate_if_the_reload_failed(client, seeded_setup_token):
    """Setup completed in the database, but the reload after it failed, so
    this process still gates: the sys-admin's next sign-in reloads."""
    from app.services import first_run
    from app.services.system_config import get_system_config

    claim(client, seeded_setup_token)
    db = SessionLocal()
    try:
        db.execute(text("UPDATE system_config SET setup_completed_at = NOW() WHERE id = 1"))
        db.commit()
        assert get_system_config().state == "claimed"
        account = db.get(Account, "ops")
        assert first_run.complete_on_sign_in(
            db, account,
            subject=str(account.kratos_identity_id), session_version=account.session_version,
        )
        db.commit()
        first_run.after_completion(db)
    finally:
        db.close()
    assert get_system_config().state == "ready"


def test_reissue_reports_an_email_another_account_took(
    client, seeded_setup_token, monkeypatch,
):
    """The corrected email lost a race on the app's own index: 422
    setup_email_taken, not Kratos's setup_busy."""
    from app.routers import setup as setup_router
    from app.services.accounts import EmailTaken

    claim(client, seeded_setup_token)

    def raced(db, idp, account, *, actor):
        other = SessionLocal()
        try:
            other.execute(text(
                "INSERT INTO accounts (username, role, email) "
                "VALUES ('rival', 'admin', 'it@clinic.example')"
            ))
            other.commit()
        finally:
            other.close()
        raise EmailTaken

    monkeypatch.setattr(setup_router.setup_codes, "reset_credentials", raced)
    r = client.post(
        "/setup/reissue", json={"token": seeded_setup_token, "email": "it@clinic.example"},
    )
    assert r.status_code == 422
    assert _error_code(r) == "setup_email_taken"


def test_emergency_command_validates_the_email(capsys):
    from app.scripts import sysadmin_setup_code

    with pytest.raises(SystemExit):
        sysadmin_setup_code.main(["--email", "not an email"])
    assert "email_invalid" in capsys.readouterr().err
