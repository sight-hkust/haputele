"""Sign-in through Hydra and Kratos against the real stack (plan §5.4).

Each test is a browser (a cookie jar) and an operator; nothing is faked.
See docs/E2E.md for how to run it.
"""
from __future__ import annotations

import time
from urllib.parse import urlsplit

import httpx
import pytest

from people import create_account, signed_in
from stack import APP, API, HYDRA_PUBLIC, KRATOS_ADMIN, address, password


def _eventually(check, timeout: float = 20.0) -> bool:
    """Kratos tells the api about password changes by webhook, which is
    asynchronous (plan §5.1, D26)."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if check():
            return True
        time.sleep(0.5)
    return check()


def test_first_run_setup(first_run):
    """The setup token names the sys-admin, who signs in through Kratos;
    that first sign-in completes setup and retires the token (§3.8, D29)."""
    if not first_run.fresh:
        pytest.skip("the stack was claimed before this test, by an earlier run or the setup "
                    "wizard in browser/; start from `docker compose down -v`")
    assert first_run.states == ["unclaimed", "claimed", "ready"]
    claim = first_run.claim
    assert claim["email"] == first_run.sysadmin.email
    # Shown once, never emailed (D25).
    assert claim["setup"]["delivery"] == "shown"
    assert claim["setup"]["link"].startswith("/recovery?flow=")
    assert first_run.landed == f"{APP}/"
    assert first_run.token_after == 409


def test_sign_in_through_hydra(sysadmin, browsers):
    b = browsers()
    landed = b.sign_in(sysadmin.email.upper(), sysadmin.password, next_path="/sysadmin")
    assert landed.url == f"{APP}/sysadmin"
    me = b.me()
    assert me.status_code == 200
    assert me.json() == {"username": sysadmin.username, "role": "sys-admin"}
    # The session at `/`, the ID token only where logout needs it, and no
    # sign-in left half done.
    jar = {(c.name, c.path): c for c in b.http.cookies.jar}
    assert ("session", "/") in jar and ("csrf_token", "/") in jar
    assert ("oidc_idt", "/api/auth/") in jar
    assert jar[("session", "/")].has_nonstandard_attr("HttpOnly")
    assert not [name for name, _ in jar if name.startswith("oidc_tx")]


def test_a_second_sign_in_is_remembered(healthworker, browsers):
    """Signing in again on the same browser, without signing out, needs no
    password: Hydra remembers the login and Kratos's session accepts it."""
    b = signed_in(browsers, healthworker)
    again = b.sign_in(healthworker.email, "not-the-password", next_path="/queue")
    assert not again.password_asked
    assert again.url == f"{APP}/queue"
    assert b.me().status_code == 200


def test_wrong_password_stays_in_kratos(sysadmin, browsers):
    b = browsers()
    landed = b.sign_in(sysadmin.email, "not-the-password")
    assert landed.kratos_status == 400
    assert b.me().status_code == 401


def test_an_identity_with_no_account_is_refused(browsers):
    """Kratos signs them in; the app's callback finds no account (§3.4)."""
    email, secret = address("stray"), password()
    r = httpx.post(f"{KRATOS_ADMIN}/admin/identities", json={
        "schema_id": "staff", "traits": {"email": email},
        "credentials": {"password": {"config": {"password": secret}}},
    })
    assert r.status_code == 201, r.text
    try:
        b = browsers()
        landed = b.sign_in(email, secret)
        assert landed.error == "account_not_found"
        assert b.me().status_code == 401
    finally:
        httpx.delete(f"{KRATOS_ADMIN}/admin/identities/{r.json()['id']}")


def test_accounts_get_setup_codes_shown_or_emailed(admin, browsers, mail):
    """The sys-admin creates an admin, whose code is shown (D25); the admin
    creates a health worker, whose code is emailed. Each chooses a password
    with it and signs in."""
    b = signed_in(browsers, admin)
    assert b.me().json() == {"username": admin.username, "role": "admin"}
    worker = create_account(b, "healthworker", mail, by_email=True)
    w = signed_in(browsers, worker)
    assert w.me().json() == {"username": worker.username, "role": "healthworker"}
    # The escalation gate: an admin can't make an admin.
    r = b.api("POST", "/accounts", json={"email": address("nope"), "role": "admin"})
    assert r.status_code == 403
    assert r.json()["detail"]["error"] == "cannot_manage_role"


def test_recovery_by_email_ends_other_sessions(healthworker, browsers, mail):
    """Forgot password: the code comes by mail, delivered by the api for
    Kratos (§3.5). The new password ends sessions held elsewhere, in Kratos
    and in the app (§2.3)."""
    elsewhere = signed_in(browsers, healthworker)
    assert elsewhere.me().status_code == 200
    assert elsewhere.kratos_session_alive()
    new = password()
    browsers().recover(healthworker.email, new, mail)
    assert _eventually(lambda: elsewhere.me().status_code == 401)
    assert _eventually(lambda: not elsewhere.kratos_session_alive())
    assert browsers().sign_in(healthworker.email, healthworker.password).kratos_status == 400
    again = browsers()
    assert again.sign_in(healthworker.email, new).error is None
    assert again.me().status_code == 200


def test_disabling_an_account_ends_its_session(admin, healthworker, browsers):
    worker = signed_in(browsers, healthworker)
    manager = signed_in(browsers, admin)
    assert worker.kratos_session_alive()
    r = manager.api("POST", f"/accounts/{healthworker.username}/disable")
    assert r.status_code == 200, r.text
    # The next request, not the next sign-in; in the app and in Kratos.
    me = worker.me()
    assert me.status_code == 401
    assert me.json()["detail"]["error"] == "session_revoked"
    assert not worker.kratos_session_alive()
    refused = browsers().sign_in(healthworker.email, healthworker.password)
    assert refused.kratos_status == 401 or refused.error == "account_disabled", refused
    r = manager.api("POST", f"/accounts/{healthworker.username}/enable")
    assert r.status_code == 200, r.text
    restored = signed_in(browsers, healthworker)
    me = restored.me()
    assert me.status_code == 200, me.text
    assert me.json() == {"username": healthworker.username, "role": "healthworker"}


def test_sign_out_ends_the_kratos_session(healthworker, browsers):
    """Sign-out goes through Hydra, which ends the Kratos session too, so
    the next sign-in on this browser asks for the password again (§2.4)."""
    b = signed_in(browsers, healthworker)
    assert b.kratos_session_alive()
    ended = b.sign_out()
    assert ended.startswith(f"{APP}/login")
    assert b.me().status_code == 401
    assert b.cookie("oidc_idt") is None and b.cookie("session") is None
    # Hydra ends the Kratos session just after its logout redirects, not
    # before: right after the redirects it was often still alive, and gone
    # within 0.2 s.
    assert _eventually(lambda: not b.kratos_session_alive(), timeout=5)
    # A remembered login would skip the form; the password is asked again.
    assert b.sign_in(healthworker.email, "not-the-password").kratos_status == 400


def test_sign_in_never_reaches_the_api_internal_listener():
    """The internal listener (Kratos's webhook and courier) isn't published
    (§2.7)."""
    api = urlsplit(API)
    with pytest.raises(httpx.ConnectError):
        httpx.get(f"{api.scheme}://{api.hostname}:8001/health", timeout=3)


def test_hydra_public_serves_no_admin_api():
    r = httpx.get(f"{HYDRA_PUBLIC}/admin/clients", timeout=5)
    assert r.status_code == 404
