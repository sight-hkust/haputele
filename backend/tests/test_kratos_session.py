"""POST /auth/kratos/sign-out: ending the Kratos session a shared computer
still holds, so `/recovery` can start (plan §8.5)."""
from __future__ import annotations

import pytest

from app.config import settings
from app.services.identity import SESSION_COOKIE

PATH = "/auth/kratos/sign-out"
SAME_ORIGIN = {"Sec-Fetch-Site": "same-origin"}


def _ended(identity) -> list[str]:
    return [arg for call, arg in identity.calls if call == "end_browser_session"]


def test_it_ends_only_the_session_this_browser_holds(client, initialized_system, identity):
    nurse_a = identity.create("a@clinic.example")
    nurse_b = identity.create("b@clinic.example")
    here = identity.sign_in_browser(nurse_a)
    a_elsewhere = identity.sign_in_browser(nurse_a)
    b_elsewhere = identity.sign_in_browser(nurse_b)

    client.cookies.set(SESSION_COOKIE, here)
    r = client.post(PATH, headers=SAME_ORIGIN)
    assert r.status_code == 204
    assert r.content == b""
    # Nurse A's other computer, and everyone else, stay signed in.
    assert set(identity.browser_sessions) == {a_elsewhere, b_elsewhere}
    assert nurse_a in identity.identities


def test_it_needs_no_app_session_or_csrf_cookie(client, initialized_system, identity):
    # The person at the computer may never have signed in to the app here.
    cookie = identity.sign_in_browser(identity.create("c@clinic.example"))
    client.cookies.set(SESSION_COOKIE, cookie)
    assert "csrf_token" not in client.cookies
    assert client.post(PATH, headers=SAME_ORIGIN).status_code == 204
    assert cookie not in identity.browser_sessions


def test_no_kratos_cookie_asks_kratos_nothing(client, initialized_system, identity):
    assert client.post(PATH, headers=SAME_ORIGIN).status_code == 204
    assert _ended(identity) == []


def test_a_stale_cookie_is_still_a_204(client, initialized_system, identity):
    client.cookies.set(SESSION_COOKIE, "revoked-long-ago")
    assert client.post(PATH, headers=SAME_ORIGIN).status_code == 204
    assert _ended(identity) == ["revoked-long-ago"]


@pytest.mark.parametrize("site", ["cross-site", "same-site"])
def test_a_request_from_another_site_is_refused(client, initialized_system, identity, site):
    cookie = identity.sign_in_browser(identity.create("d@clinic.example"))
    client.cookies.set(SESSION_COOKIE, cookie)
    r = client.post(PATH, headers={"Sec-Fetch-Site": site, "Origin": "https://evil.example"})
    assert r.status_code == 403
    assert r.json()["detail"]["error"] == "csrf_failed"
    assert cookie in identity.browser_sessions


def test_a_configured_cross_origin_frontend_is_allowed(client, initialized_system, identity, monkeypatch):
    monkeypatch.setattr(settings, "CORS_ALLOW_ORIGINS", "http://localhost:3000")
    cookie = identity.sign_in_browser(identity.create("e@clinic.example"))
    client.cookies.set(SESSION_COOKIE, cookie)
    r = client.post(PATH, headers={"Sec-Fetch-Site": "same-site", "Origin": "http://localhost:3000"})
    assert r.status_code == 204
    assert cookie not in identity.browser_sessions


def test_kratos_down_is_a_503_the_browser_can_retry(client, initialized_system, identity):
    cookie = identity.sign_in_browser(identity.create("f@clinic.example"))
    client.cookies.set(SESSION_COOKIE, cookie)
    identity.fail.add("end_browser_session")
    r = client.post(PATH, headers=SAME_ORIGIN)
    assert r.status_code == 503
    assert r.json()["detail"]["error"] == "identity_unavailable"

    identity.fail.clear()
    assert client.post(PATH, headers=SAME_ORIGIN).status_code == 204
    assert cookie not in identity.browser_sessions
