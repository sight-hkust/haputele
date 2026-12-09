"""Signing in through Hydra: GET /auth/login and GET /auth/callback (#221,
plan §2.2, §2.3, §5.2(i)), against a fake Hydra (tests/fake_hydra.py)."""
from __future__ import annotations

import time
import uuid
from datetime import datetime, timedelta, timezone

import jwt
import pytest

from tests.cookies import TEST_COOKIE_DOMAIN
from tests.fake_hydra import DROP, ISSUER, new_rsa_key, query_of, sign_in, start


HOME = "http://testserver/"


def _seed(username: str, role: str = "healthworker", **fields) -> uuid.UUID:
    """An account whose Kratos identity is a fresh UUID; returns that UUID."""
    from app.database import SessionLocal
    from app.models import Account

    identity_id = uuid.uuid4()
    db = SessionLocal()
    try:
        db.add(Account(
            username=username, role=role, email=f"{username}@example.org",
            kratos_identity_id=identity_id, **fields,
        ))
        db.commit()
    finally:
        db.close()
    return identity_id


def _seed_doctor(username: str, *, approved=True, active=True, rejected=False) -> uuid.UUID:
    from app.database import SessionLocal
    from app.models import Doctor

    identity_id = _seed(username, "doctor")
    now = datetime.now(timezone.utc)
    db = SessionLocal()
    try:
        db.add(Doctor(
            username=username, given_name="Test", family_name="Doctor",
            contact="+94 11 000 0000", email=f"{username}@example.org",
            slmc_registration_number=f"SLMC-{username}", qualifications="MBBS",
            practitioner_address="Test Address", institute_name="Test Clinic",
            rubber_stamp_key="test/stub-stamp-key.png", active=active,
            approved_at=now if approved else None, rejected_at=now if rejected else None,
        ))
        db.commit()
    finally:
        db.close()
    return identity_id


def _session_version(username: str) -> int:
    from app.database import SessionLocal
    from app.models import Account

    db = SessionLocal()
    try:
        return db.get(Account, username).session_version
    finally:
        db.close()


def _set_cookies(response) -> dict[str, str]:
    """Set-Cookie headers by cookie name."""
    return {
        header.split("=", 1)[0]: header for header in response.headers.get_list("set-cookie")
    }


def _login_error(response) -> dict[str, str]:
    assert response.status_code == 303, response.text
    location = response.headers["location"]
    assert location.startswith("http://testserver/login?"), location
    return query_of(location)


def _session_claims(client) -> dict:
    from app.config import settings

    return jwt.decode(
        client.cookies.get("session"), settings.JWT_SECRET, algorithms=[settings.JWT_ALG]
    )


# ── GET /auth/login ─────────────────────────────────────────────────────


def test_login_redirects_to_hydra_with_pkce_and_a_signed_transaction(
    client, initialized_system, fake_hydra
):
    r = start(client, "/healthworker/patients")
    location = r.headers["location"]
    assert location.startswith(f"{ISSUER}oauth2/auth?")
    query = query_of(location)
    assert query["redirect_uri"] == "http://testserver/auth/callback"
    assert query["code_challenge_method"] == "S256"
    assert len(query["code_challenge"]) == 43
    assert r.headers["cache-control"] == "no-store"

    cookie_name = f"oidc_tx_{query['state'][:16]}"
    header = _set_cookies(r)[cookie_name].lower()
    assert "httponly" in header and "samesite=lax" in header
    assert "path=/auth/" in header and "max-age=600" in header

    from app.config import settings

    tx = jwt.decode(client.cookies.get(cookie_name), settings.JWT_SECRET, algorithms=["HS256"])
    assert tx["typ"] == "oidc_tx"
    assert tx["sub"] == query["state"]
    assert tx["nonce"] == query["nonce"]
    assert tx["next"] == "/healthworker/patients"
    # The verifier never leaves the cookie; Hydra sees only its hash.
    assert tx["verifier"] not in location


def test_login_needs_no_hydra(client, initialized_system, fake_hydra):
    fake_hydra.down = True
    assert start(client).headers["location"].startswith(ISSUER)


# ── The callback: success ───────────────────────────────────────────────


def test_callback_mints_the_session_for_the_tokens_subject(client, initialized_system, fake_hydra):
    identity_id = _seed("nimal.hw")

    r = sign_in(client, fake_hydra, str(identity_id), next_path="/healthworker/patients")

    assert r.status_code == 303, r.text
    assert r.headers["location"] == "http://testserver/healthworker/patients"
    cookies = _set_cookies(r)
    assert {"session", "csrf_token", "oidc_idt"} <= set(cookies)
    assert "path=/auth/" in cookies["oidc_idt"].lower()
    assert "httponly" in cookies["oidc_idt"].lower()
    # The sign-in's transaction cookie is spent.
    tx_cookie = next(name for name in cookies if name.startswith("oidc_tx_"))
    assert "max-age=0" in cookies[tx_cookie].lower()

    claims = _session_claims(client)
    assert claims["sub"] == "nimal.hw"
    assert claims["typ"] == "session"
    assert claims["sv"] == _session_version("nimal.hw")
    me = client.get("/auth/me")
    assert me.status_code == 200, me.text
    assert me.json() == {"username": "nimal.hw", "role": "healthworker"}


def test_callback_defaults_to_the_app_root(client, initialized_system, fake_hydra):
    identity_id = _seed("nimal.hw")
    r = sign_in(client, fake_hydra, str(identity_id))
    assert r.headers["location"] == HOME


def test_session_lasts_jwt_expire_min_after_a_fresh_sign_in(client, initialized_system, fake_hydra):
    from app.config import settings

    identity_id = _seed("nimal.hw")
    before = time.time()
    sign_in(client, fake_hydra, str(identity_id))
    exp = _session_claims(client)["exp"]
    assert before + settings.JWT_EXPIRE_MIN * 60 - 5 <= exp <= time.time() + settings.JWT_EXPIRE_MIN * 60


def test_session_expiry_is_capped_by_auth_time(client, initialized_system, fake_hydra):
    """A silent re-sign-in on a 7-hour-old Kratos session gets the hour
    that session has left, not a fresh 8 hours (D9)."""
    from app.config import settings

    identity_id = _seed("nimal.hw")
    auth_time = int(time.time()) - 7 * 3600
    r = sign_in(client, fake_hydra, str(identity_id), auth_time=auth_time)

    assert r.status_code == 303 and r.headers["location"] == HOME
    assert _session_claims(client)["exp"] == auth_time + settings.KRATOS_SESSION_LIFESPAN_MIN * 60
    max_age = int(_set_cookies(r)["session"].lower().split("max-age=")[1].split(";")[0])
    assert 3500 <= max_age <= 3600


def test_a_kratos_session_about_to_end_signs_in_again_instead(
    client, initialized_system, fake_hydra, identity
):
    identity_id = _seed("nimal.hw")
    auth_time = int(time.time()) - 8 * 3600 + 30
    r = sign_in(client, fake_hydra, str(identity_id), auth_time=auth_time)

    assert _login_error(r)["error"] == "sign_in_expired"
    assert client.cookies.get("session") is None
    # Ending the Kratos session makes the next attempt a fresh sign-in.
    assert ("revoke_sessions", identity_id) in identity.calls


def test_callback_replaces_another_accounts_session(client, initialized_system, fake_hydra, login_as):
    """A shared clinic computer: whoever Kratos signed in gets the session,
    not whoever's app cookie was there before."""
    _seed("ward.nurse")
    identity_id = _seed("nimal.hw")
    login_as("ward.nurse")

    sign_in(client, fake_hydra, str(identity_id))

    assert client.get("/auth/me").json()["username"] == "nimal.hw"


def test_two_tabs_can_sign_in_at_once(client, initialized_system, fake_hydra):
    identity_id = _seed("nimal.hw")
    first = start(client, "/healthworker/queue").headers["location"]
    second = start(client, "/healthworker/patients").headers["location"]

    for location, landing in ((second, "/healthworker/patients"), (first, "/healthworker/queue")):
        code = fake_hydra.authorize(location, str(identity_id))
        r = client.get(
            "/auth/callback", params={"code": code, "state": query_of(location)["state"]},
            follow_redirects=False,
        )
        assert r.headers["location"] == f"http://testserver{landing}"


# ── The callback: the transaction ───────────────────────────────────────


def _callback(client, **params):
    return client.get("/auth/callback", params=params, follow_redirects=False)


def test_unknown_state_is_refused(client, initialized_system, fake_hydra):
    identity_id = _seed("nimal.hw")
    location = start(client).headers["location"]
    code = fake_hydra.authorize(location, str(identity_id))

    r = _callback(client, code=code, state=query_of(location)["state"] + "x")

    assert _login_error(r)["error"] == "sign_in_expired"
    assert client.cookies.get("session") is None
    assert not [req for req in fake_hydra.requests if req.url.path == "/oauth2/token"]


def test_a_state_sharing_the_cookie_prefix_is_still_refused(client, initialized_system, fake_hydra):
    """The cookie is found by a prefix of `state`; the whole state must match."""
    identity_id = _seed("nimal.hw")
    location = start(client).headers["location"]
    state = query_of(location)["state"]
    code = fake_hydra.authorize(location, str(identity_id))

    r = _callback(client, code=code, state=state[:16] + "A" * (len(state) - 16))

    assert _login_error(r)["error"] == "sign_in_expired"


def test_missing_transaction_cookie_is_refused(client, initialized_system, fake_hydra):
    """Started in another browser, or more than 10 minutes ago."""
    identity_id = _seed("nimal.hw")
    location = start(client).headers["location"]
    code = fake_hydra.authorize(location, str(identity_id))
    client.cookies.clear()

    r = _callback(client, code=code, state=query_of(location)["state"])
    assert _login_error(r)["error"] == "sign_in_expired"


def test_forged_transaction_cookie_is_refused(client, initialized_system, fake_hydra):
    identity_id = _seed("nimal.hw")
    location = start(client).headers["location"]
    state = query_of(location)["state"]
    code = fake_hydra.authorize(location, str(identity_id))
    forged = jwt.encode(
        {"sub": state, "typ": "oidc_tx", "nonce": "n", "verifier": "v", "next": "/",
         "exp": datetime.now(timezone.utc) + timedelta(minutes=5)},
        "not-the-app-secret", algorithm="HS256",
    )
    client.cookies.set(f"oidc_tx_{state[:16]}", forged, domain=TEST_COOKIE_DOMAIN, path="/auth/")

    r = _callback(client, code=code, state=state)
    assert _login_error(r)["error"] == "sign_in_expired"


def test_a_callback_can_be_used_once(client, initialized_system, fake_hydra):
    identity_id = _seed("nimal.hw")
    location = start(client).headers["location"]
    params = {"code": fake_hydra.authorize(location, str(identity_id)),
              "state": query_of(location)["state"]}
    assert _callback(client, **params).headers["location"] == HOME

    assert _login_error(_callback(client, **params))["error"] == "sign_in_expired"


def test_hydra_error_returns_to_login(client, initialized_system, fake_hydra, login_as):
    _seed("nimal.hw")
    login_as("nimal.hw")
    location = start(client, "/healthworker/queue").headers["location"]

    r = _callback(client, error="access_denied", error_description="The resource owner denied",
                  state=query_of(location)["state"])

    assert _login_error(r) == {"error": "sign_in_failed", "next": "/healthworker/queue"}
    # A failed sign-in leaves the browser signed out of the app.
    assert client.cookies.get("session") is None


@pytest.mark.parametrize(
    "params",
    [{"error": "x"}, {"error": "x", "state": "made-up"}, {"code": "c", "state": "made-up"}, {}],
    ids=["error", "error-unknown-state", "code-unknown-state", "nothing"],
)
def test_a_link_to_the_callback_does_not_sign_anyone_out(
    client, initialized_system, fake_hydra, login_as, params
):
    """Any site can link to the callback. Without a sign-in in progress
    for its state, it refuses without touching the app's cookies."""
    _seed("nimal.hw")
    login_as("nimal.hw")
    r = _callback(client, **params)
    assert _login_error(r)["error"] in {"sign_in_failed", "sign_in_expired"}
    assert not any(
        name in ("session", "csrf_token", "oidc_idt") for name in _set_cookies(r)
    ), r.headers.get_list("set-cookie")
    assert client.get("/auth/me").status_code == 200


def test_hydra_down_during_the_exchange(client, initialized_system, fake_hydra):
    identity_id = _seed("nimal.hw")
    location = start(client).headers["location"]
    code = fake_hydra.authorize(location, str(identity_id))
    fake_hydra.down = True

    r = _callback(client, code=code, state=query_of(location)["state"])
    assert _login_error(r)["error"] == "identity_unavailable"


def test_refused_code_exchange(client, initialized_system, fake_hydra):
    identity_id = _seed("nimal.hw")
    fake_hydra.token_error = (400, {"error": "invalid_grant"})
    r = sign_in(client, fake_hydra, str(identity_id))
    assert _login_error(r)["error"] == "sign_in_failed"


def test_wrong_client_secret(client, initialized_system, fake_hydra, monkeypatch):
    from app.config import settings

    identity_id = _seed("nimal.hw")
    monkeypatch.setattr(settings, "OIDC_CLIENT_SECRET", "stale-secret")
    r = sign_in(client, fake_hydra, str(identity_id))
    assert _login_error(r)["error"] == "sign_in_failed"


# ── The callback: the ID token ──────────────────────────────────────────


@pytest.mark.parametrize(
    "claims",
    [
        {"nonce": "another-sign-ins-nonce"},
        {"nonce": DROP},
        {"iss": "http://evil.example/"},
        {"iss": ISSUER.rstrip("/")},  # exact match only
        {"aud": ["another-client"]},
        {"exp": int(time.time()) - 120},
        {"iat": int(time.time()) + 3600},
        {"auth_time": DROP},
        {"auth_time": "yesterday"},
        {"sub": DROP},
    ],
    ids=["nonce", "no-nonce", "iss", "iss-without-slash", "aud", "expired", "future-iat",
         "no-auth_time", "auth_time-not-a-number", "no-sub"],
)
def test_id_token_checks(client, initialized_system, fake_hydra, claims):
    identity_id = _seed("nimal.hw")
    fake_hydra.claims = claims
    r = sign_in(client, fake_hydra, str(identity_id))
    assert _login_error(r)["error"] == "sign_in_failed"
    assert client.cookies.get("session") is None


def test_id_token_signed_by_an_unknown_key(client, initialized_system, fake_hydra):
    identity_id = _seed("nimal.hw")
    fake_hydra.signing_key = new_rsa_key()
    fake_hydra.signing_kid = "not-in-the-jwks"
    r = sign_in(client, fake_hydra, str(identity_id))
    assert _login_error(r)["error"] == "sign_in_failed"


def test_id_token_with_a_known_kid_but_another_key(client, initialized_system, fake_hydra):
    identity_id = _seed("nimal.hw")
    fake_hydra.signing_key = new_rsa_key()
    r = sign_in(client, fake_hydra, str(identity_id))
    assert _login_error(r)["error"] == "sign_in_failed"


def _jwks_fetches(fake_hydra) -> int:
    return sum(r.url.path == "/.well-known/jwks.json" for r in fake_hydra.requests)


def test_the_jwks_is_fetched_once_and_cached(client, initialized_system, fake_hydra):
    identity_id = _seed("nimal.hw")
    assert sign_in(client, fake_hydra, str(identity_id)).headers["location"] == HOME
    client.cookies.clear()
    assert sign_in(client, fake_hydra, str(identity_id)).headers["location"] == HOME
    assert _jwks_fetches(fake_hydra) == 1


def test_a_jwks_that_is_not_an_object_is_neither_used_nor_cached():
    import httpx
    from jwt.exceptions import PyJWKClientError

    from app.services.oidc import _JWKClient

    replies = [httpx.Response(200, json=["not", "a", "set"])]
    http = httpx.Client(transport=httpx.MockTransport(lambda request: replies[0]))
    jwks = _JWKClient("http://hydra.test/.well-known/jwks.json", http)
    with pytest.raises(PyJWKClientError):
        jwks.get_signing_key("any")
    assert jwks.jwk_set_cache is not None and jwks.jwk_set_cache.get() is None


def test_hydra_rotating_its_key_is_picked_up(client, initialized_system, fake_hydra):
    """An unknown kid refetches the JWKS once (PyJWKClient)."""
    identity_id = _seed("nimal.hw")
    assert sign_in(client, fake_hydra, str(identity_id)).headers["location"] == HOME

    fake_hydra.key = new_rsa_key()
    fake_hydra.kid = "fake-hydra-key-2"
    client.cookies.clear()
    assert sign_in(client, fake_hydra, str(identity_id)).headers["location"] == HOME


def test_hs256_token_signed_with_the_client_secret_is_refused(
    client, initialized_system, fake_hydra, monkeypatch
):
    """Algorithm confusion: only RS256/ES256 are accepted."""
    from app.services import oidc
    from tests import fake_hydra as fake

    identity_id = _seed("nimal.hw")
    location = start(client).headers["location"]
    nonce = query_of(location)["nonce"]
    now = int(time.time())
    forged = jwt.encode(
        {"iss": ISSUER, "aud": [fake.CLIENT_ID], "sub": str(identity_id), "exp": now + 60,
         "iat": now, "auth_time": now, "nonce": nonce},
        fake.CLIENT_SECRET, algorithm="HS256", headers={"kid": fake_hydra.kid},
    )
    monkeypatch.setattr(oidc.OidcClient, "exchange_code", lambda self, code, verifier: forged)
    r = _callback(client, code="anything", state=query_of(location)["state"])
    assert _login_error(r)["error"] == "sign_in_failed"


# ── The callback: the account and the gate ──────────────────────────────


def test_identity_without_an_account(client, initialized_system, fake_hydra, identity):
    orphan = uuid.uuid4()
    r = sign_in(client, fake_hydra, str(orphan))
    assert _login_error(r)["error"] == "account_not_found"
    assert ("revoke_sessions", orphan) in identity.calls


def test_identity_replaced_by_a_reset_is_refused(
    client, initialized_system, fake_hydra, identity, login_as
):
    """A reset deletes the identity and links the account to a new one. A
    sign-in for the old identity (Hydra remembering it, say) must not reach
    the account through anything but `kratos_identity_id`, which no longer
    names it; the old identity's sessions are ended so the next try asks for
    a password."""
    from app.database import SessionLocal
    from app.models import Account

    old = _seed("nimal.hw")
    db = SessionLocal()
    try:
        db.get(Account, "nimal.hw").kratos_identity_id = uuid.uuid4()
        db.commit()
    finally:
        db.close()

    login_as("nimal.hw")
    r = sign_in(client, fake_hydra, str(old))
    assert _login_error(r)["error"] == "account_not_found"
    assert ("revoke_sessions", old) in identity.calls
    assert client.cookies.get("session") is None
    assert client.cookies.get("oidc_idt") is None


def test_disabled_account_is_refused_and_its_kratos_session_ended(
    client, initialized_system, fake_hydra, identity
):
    identity_id = _seed("nimal.hw", disabled_at=datetime.now(timezone.utc))
    r = sign_in(client, fake_hydra, str(identity_id), next_path="/healthworker/patients")
    assert _login_error(r) == {"error": "account_disabled", "next": "/healthworker/patients"}
    assert ("revoke_sessions", identity_id) in identity.calls
    assert client.cookies.get("session") is None


@pytest.mark.parametrize(
    "doctor,code",
    [
        ({"approved": False}, "account_pending_approval"),
        ({"rejected": True, "active": False}, "account_rejected"),
        ({"active": False}, "account_disabled"),
    ],
)
def test_doctor_gate(client, initialized_system, fake_hydra, identity, doctor, code):
    identity_id = _seed_doctor("dr.test", **doctor)
    r = sign_in(client, fake_hydra, str(identity_id))
    assert _login_error(r)["error"] == code
    assert ("revoke_sessions", identity_id) in identity.calls


def test_approved_doctor_signs_in(client, initialized_system, fake_hydra):
    identity_id = _seed_doctor("dr.test")
    r = sign_in(client, fake_hydra, str(identity_id), next_path="/doctor")
    assert r.headers["location"] == "http://testserver/doctor"
    assert client.get("/auth/me").json() == {"username": "dr.test", "role": "doctor"}


def test_revocation_failure_still_refuses(client, initialized_system, fake_hydra, identity):
    identity_id = _seed("nimal.hw", disabled_at=datetime.now(timezone.utc))
    identity.fail.add("revoke_sessions")
    r = sign_in(client, fake_hydra, str(identity_id))
    assert _login_error(r)["error"] == "account_disabled"


# ── `next` ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "next_path,landing",
    [
        ("//evil.example/x", "/"),
        ("/\\evil.example", "/"),
        ("https://evil.example/", "/"),
        ("/healthworker/appointments?bookFromQueue=1", "/healthworker/appointments?bookFromQueue=1"),
    ],
)
def test_next_never_leaves_the_app(client, initialized_system, fake_hydra, next_path, landing):
    identity_id = _seed("nimal.hw")
    r = sign_in(client, fake_hydra, str(identity_id), next_path=next_path)
    assert r.headers["location"] == f"http://testserver{landing}"
