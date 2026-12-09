"""Hydra's consent and logout steps, and POST /auth/logout (#221, plan §2.2
step 5, §2.4, §2.5), against a fake Hydra (tests/fake_hydra.py)."""
from __future__ import annotations

import uuid

import pytest

from tests.fake_hydra import ISSUER, PUBLIC_URL, query_of, sign_in


def _seed(username: str, role: str = "healthworker") -> uuid.UUID:
    from app.database import SessionLocal
    from app.models import Account

    identity_id = uuid.uuid4()
    db = SessionLocal()
    try:
        db.add(Account(username=username, role=role, email=f"{username}@example.org",
                       kratos_identity_id=identity_id))
        db.commit()
    finally:
        db.close()
    return identity_id


def _get(client, path, **params):
    return client.get(path, params=params, follow_redirects=False)


def _csrf(client) -> dict[str, str]:
    return {"X-CSRF-Token": client.cookies.get("csrf_token") or ""}


# ── GET /auth/consent ───────────────────────────────────────────────────


def test_consent_is_accepted_for_our_client(client, initialized_system, fake_hydra):
    identity_id = _seed("nimal.hw")
    challenge = fake_hydra.add_consent_request(
        str(identity_id), requested_scope=["openid", "offline_access", "profile"]
    )

    r = _get(client, "/auth/consent", consent_challenge=challenge)

    assert r.status_code == 302
    assert r.headers["location"].startswith(f"{PUBLIC_URL}/oauth2/auth?consent_verifier=")
    kind, answered, body = fake_hydra.answers[-1]
    assert (kind, answered) == ("consent/accept", challenge)
    # Only openid, whatever else was asked for: no refresh tokens (D9).
    assert body["grant_scope"] == ["openid"]
    assert body["remember"] is True
    assert body["session"] == {"id_token": {"preferred_username": "nimal.hw"}}


def test_consent_for_an_identity_without_an_account(client, initialized_system, fake_hydra):
    """Accepted without a username: the callback refuses it, with a reason."""
    challenge = fake_hydra.add_consent_request(str(uuid.uuid4()))
    r = _get(client, "/auth/consent", consent_challenge=challenge)
    assert r.status_code == 302
    assert fake_hydra.answers[-1][2]["session"] == {}


def test_consent_is_refused_for_another_client(client, initialized_system, fake_hydra):
    identity_id = _seed("nimal.hw")
    challenge = fake_hydra.add_consent_request(str(identity_id), client_id="partner-app")

    r = _get(client, "/auth/consent", consent_challenge=challenge)

    assert r.status_code == 302
    kind, _, body = fake_hydra.answers[-1]
    assert kind == "consent/reject"
    assert body["error"] == "consent_required"


def test_consent_already_answered_follows_hydra(client, initialized_system, fake_hydra):
    identity_id = _seed("nimal.hw")
    challenge = fake_hydra.add_consent_request(str(identity_id))
    first = _get(client, "/auth/consent", consent_challenge=challenge)

    again = _get(client, "/auth/consent", consent_challenge=challenge)

    assert again.status_code == 302
    assert again.headers["location"] == first.headers["location"]
    assert len(fake_hydra.answers) == 1


def test_consent_with_an_unknown_challenge(client, initialized_system, fake_hydra):
    r = _get(client, "/auth/consent", consent_challenge="nope")
    assert r.status_code == 303
    assert query_of(r.headers["location"]) == {"error": "sign_in_expired"}


def test_consent_without_a_challenge(client, initialized_system, fake_hydra):
    r = _get(client, "/auth/consent")
    assert query_of(r.headers["location"]) == {"error": "sign_in_failed"}


def test_consent_while_hydra_is_down(client, initialized_system, fake_hydra):
    challenge = fake_hydra.add_consent_request(str(_seed("nimal.hw")))
    fake_hydra.down = True
    r = _get(client, "/auth/consent", consent_challenge=challenge)
    assert r.status_code == 303
    assert r.headers["location"] == "http://testserver/login?error=identity_unavailable"


# ── GET /auth/logout/challenge ──────────────────────────────────────────


def test_rp_initiated_logout_from_our_client_is_accepted(client, initialized_system, fake_hydra):
    challenge = fake_hydra.add_logout_request(str(uuid.uuid4()))

    r = _get(client, "/auth/logout/challenge", logout_challenge=challenge)

    assert r.status_code == 302
    assert r.headers["location"].startswith(f"{PUBLIC_URL}/oauth2/sessions/logout?logout_verifier=")
    assert fake_hydra.answers[-1][:2] == ("logout/accept", challenge)


@pytest.mark.parametrize(
    "request_kwargs",
    [{"rp_initiated": False, "client_id": None}, {"client_id": "partner-app"}],
    ids=["not-rp-initiated", "another-client"],
)
def test_other_logouts_are_refused(client, initialized_system, fake_hydra, request_kwargs):
    challenge = fake_hydra.add_logout_request(str(uuid.uuid4()), **request_kwargs)

    r = _get(client, "/auth/logout/challenge", logout_challenge=challenge)

    assert r.status_code == 303
    assert r.headers["location"] == "http://testserver/login"
    assert fake_hydra.answers[-1][:2] == ("logout/reject", challenge)


def test_logout_challenge_already_answered(client, initialized_system, fake_hydra):
    challenge = fake_hydra.add_logout_request(str(uuid.uuid4()))
    first = _get(client, "/auth/logout/challenge", logout_challenge=challenge)
    again = _get(client, "/auth/logout/challenge", logout_challenge=challenge)
    assert again.headers["location"] == first.headers["location"]


def test_logout_challenge_while_hydra_is_down(client, initialized_system, fake_hydra):
    challenge = fake_hydra.add_logout_request(str(uuid.uuid4()))
    fake_hydra.down = True
    r = _get(client, "/auth/logout/challenge", logout_challenge=challenge)
    assert r.headers["location"] == "http://testserver/login?error=identity_unavailable"


def test_logout_challenge_unknown(client, initialized_system, fake_hydra):
    r = _get(client, "/auth/logout/challenge", logout_challenge="nope")
    assert r.headers["location"] == "http://testserver/login"


@pytest.mark.parametrize("step", ["consent-without-challenge", "consent-hydra-down",
                                  "consent-unknown", "logout-hydra-down"])
def test_a_link_to_a_hydra_step_does_not_sign_anyone_out(
    client, initialized_system, fake_hydra, login_as, step
):
    """These are GETs any site can link to: whatever they answer, they
    leave the app's cookies alone."""
    identity_id = str(_seed("nimal.hw"))
    login_as("nimal.hw")
    if step == "consent-without-challenge":
        r = _get(client, "/auth/consent")
    elif step == "consent-unknown":
        r = _get(client, "/auth/consent", consent_challenge="nope")
    elif step == "consent-hydra-down":
        challenge = fake_hydra.add_consent_request(identity_id)
        fake_hydra.down = True
        r = _get(client, "/auth/consent", consent_challenge=challenge)
    else:
        challenge = fake_hydra.add_logout_request(identity_id)
        fake_hydra.down = True
        r = _get(client, "/auth/logout/challenge", logout_challenge=challenge)
    assert r.status_code == 303
    assert not r.headers.get_list("set-cookie")
    fake_hydra.down = False
    assert client.get("/auth/me").status_code == 200


# ── POST /auth/logout ───────────────────────────────────────────────────


def test_logout_returns_hydras_logout_url_with_the_id_token(client, initialized_system, fake_hydra):
    identity_id = _seed("nimal.hw")
    sign_in(client, fake_hydra, str(identity_id))
    id_token = client.cookies.get("oidc_idt")
    assert id_token

    r = client.post("/auth/logout", headers=_csrf(client))

    assert r.status_code == 200, r.text
    redirect_to = r.json()["redirectTo"]
    assert redirect_to.startswith(f"{ISSUER}oauth2/sessions/logout?")
    query = query_of(redirect_to)
    assert query["id_token_hint"] == id_token
    assert query["post_logout_redirect_uri"] == "http://testserver/login"
    assert query["state"]
    # Every app cookie is gone, the ID token included.
    for name in ("session", "csrf_token", "oidc_idt"):
        assert client.cookies.get(name) is None, name
    assert client.get("/auth/me").status_code == 401


def test_logout_without_an_id_token(client, initialized_system, fake_hydra, login_as):
    """A session from before Hydra (or a lost cookie): nothing to name the
    Kratos session with, so the frontend ends it itself."""
    _seed("nimal.hw")
    login_as("nimal.hw")
    r = client.post("/auth/logout", headers=_csrf(client))
    assert r.status_code == 200
    assert r.json() == {"redirectTo": None}
    assert client.cookies.get("session") is None


def test_logout_works_for_a_revoked_session(client, initialized_system, fake_hydra):
    from app.database import SessionLocal
    from app.services.sessions import revoke_sessions_of

    identity_id = _seed("nimal.hw")
    sign_in(client, fake_hydra, str(identity_id))
    db = SessionLocal()
    try:
        revoke_sessions_of(db, "nimal.hw")
        db.commit()
    finally:
        db.close()
    assert client.get("/auth/me").status_code == 401

    r = client.post("/auth/logout", headers=_csrf(client))
    assert r.status_code == 200
    assert r.json()["redirectTo"]


def test_logout_needs_the_csrf_header(client, initialized_system, fake_hydra):
    sign_in(client, fake_hydra, str(_seed("nimal.hw")))
    r = client.post("/auth/logout")
    assert r.status_code == 403
    assert r.json()["detail"]["error"] == "csrf_failed"
    assert client.cookies.get("session")


# ── §2.5: where an unsafe request comes from ────────────────────────────


@pytest.mark.parametrize(
    "headers,status",
    [
        # No Origin: Sec-Fetch-Site decides.
        ({"Sec-Fetch-Site": "cross-site"}, 403),
        # Dev serves the API from another port of localhost.
        ({"Sec-Fetch-Site": "same-site"}, 200),
        ({}, 200),
        # An Origin decides, whatever Sec-Fetch-Site says.
        ({"Origin": "https://evil.example"}, 403),
        ({"Origin": "null"}, 403),
        ({"Sec-Fetch-Site": "same-origin", "Origin": "https://evil.example"}, 403),
        ({"Sec-Fetch-Site": "same-origin", "Origin": "http://testserver"}, 200),
    ],
    ids=[
        "cross-site", "same-site", "no-headers",
        "foreign-origin", "null-origin", "foreign-origin-claiming-same-origin", "same-origin",
    ],
)
def test_unsafe_requests_from_another_site_are_refused(
    client, initialized_system, fake_hydra, headers, status
):
    sign_in(client, fake_hydra, str(_seed("nimal.hw")))
    r = client.post("/auth/logout", headers={**_csrf(client), **headers})
    assert r.status_code == status, r.text
    if status == 403:
        assert r.json()["detail"]["error"] == "csrf_failed"


def test_cors_origins_may_write_from_another_site(
    client, initialized_system, fake_hydra, monkeypatch
):
    """A frontend listed for CORS is cross-site by design: its Origin is
    what counts."""
    from app.config import settings

    monkeypatch.setattr(settings, "CORS_ALLOW_ORIGINS", "https://frontend.example")
    sign_in(client, fake_hydra, str(_seed("nimal.hw")))
    r = client.post("/auth/logout", headers={
        **_csrf(client), "Origin": "https://frontend.example", "Sec-Fetch-Site": "cross-site",
    })
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("base_url", ["https://clinic.example", "https://clinic.example/"])
def test_the_frontend_base_urls_origin_may_write(
    client, initialized_system, fake_hydra, monkeypatch, base_url
):
    """Prod sets FRONTEND_BASE_URL to the real origin and serves the API
    under /api on it, with no CORS origins and OIDC_REDIRECT_URI possibly
    still at its default."""
    from app.config import settings

    monkeypatch.setattr(settings, "FRONTEND_BASE_URL", base_url)
    sign_in(client, fake_hydra, str(_seed("nimal.hw")))
    r = client.post("/auth/logout", headers={
        **_csrf(client), "Origin": "https://clinic.example", "Sec-Fetch-Site": "same-origin",
    })
    assert r.status_code == 200, r.text


@pytest.mark.parametrize(
    "secure,redirect_uri,warns",
    [
        (True, "http://localhost:3000/api/auth/callback", True),
        (True, "http://127.0.0.1:3000/api/auth/callback", True),
        (True, "https://clinic.example/api/auth/callback", False),
        (False, "http://localhost:3000/api/auth/callback", False),
    ],
)
def test_startup_warns_about_a_localhost_callback_behind_secure_cookies(
    monkeypatch, caplog, secure, redirect_uri, warns
):
    from app.config import settings
    from app.services import oidc

    monkeypatch.setattr(settings, "COOKIE_SECURE", secure)
    monkeypatch.setattr(settings, "OIDC_REDIRECT_URI", redirect_uri)
    with caplog.at_level("WARNING", logger="haputele.oidc"):
        assert oidc.warn_about_dev_redirect() is warns
    assert ("OIDC_REDIRECT_URI" in caplog.text) is warns
