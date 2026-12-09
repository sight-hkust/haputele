"""Kratos's webhook on the internal listener (#222, plan §5.1, §5.2(q)).

Kratos calls `POST /internal/kratos/events` after a password change in the
settings flow (`password_changed`) and after a recovery (`recovered`).
The app ends the account's sessions (`sv++`) and, once a password has been
chosen after the setup code was issued, its "awaiting setup". The request
must carry the shared secret, compared in constant time. The identity is
read back from Kratos (the fake one here), never trusted from the payload.
"""
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app.config import settings
from tests.cookies import sign_in, use_cookies
from tests.kratos_support import (  # noqa: F401  (fixtures)
    HEADERS,
    add_account,
    add_doctor,
    add_rotation_invite,
    auth_trail,
    get_account,
    get_invite,
    internal_client,
    kratos_secret,
)


def _event(client, event: str, identity_id, headers=HEADERS):
    return client.post(
        "/internal/kratos/events",
        json={"event": event, "identity_id": str(identity_id)},
        headers=headers,
    )


# ── the secret ───────────────────────────────────────────────────────


@pytest.mark.parametrize("headers", [
    {},
    {"X-Kratos-Webhook-Secret": "wrong"},
    {"X-Kratos-Webhook-Secret": ""},
    {"X-Kratos-Webhook-Secret": "test-kratos-webhook-secret-and-more"},
    {"X-Kratos-Webhook-Secret": "tést".encode()},
])
def test_a_call_without_the_secret_is_refused(internal_client, identity, headers):
    identity_id = add_account(identity, "nimal")
    before = get_account("nimal").session_version
    r = _event(internal_client, "password_changed", identity_id, headers=headers)
    assert r.status_code == 401
    assert r.json()["detail"]["error"] == "invalid_webhook_secret"
    assert get_account("nimal").session_version == before


def test_with_no_secret_configured_every_call_is_refused(internal_client, identity, monkeypatch):
    monkeypatch.setattr(settings, "KRATOS_WEBHOOK_SECRET", "")
    identity_id = add_account(identity, "nimal")
    r = _event(internal_client, "password_changed", identity_id, headers={"X-Kratos-Webhook-Secret": ""})
    assert r.status_code == 503
    assert r.json()["detail"]["error"] == "kratos_webhook_not_configured"


def test_the_secret_is_compared_in_constant_time(internal_client, identity, monkeypatch):
    import hmac

    from app.routers import internal_hooks

    seen = []
    real = hmac.compare_digest

    def spy(a, b):
        seen.append((a, b))
        return real(a, b)

    monkeypatch.setattr(internal_hooks.hmac, "compare_digest", spy)
    identity_id = add_account(identity, "nimal")
    assert _event(internal_client, "password_changed", identity_id).status_code == 200
    assert seen == [(HEADERS["X-Kratos-Webhook-Secret"].encode(), settings.KRATOS_WEBHOOK_SECRET.encode())]


# ── the public app never serves it ───────────────────────────────────


def test_the_public_api_has_no_internal_routes(client, initialized_system, kratos_secret, identity):
    identity_id = add_account(identity, "nimal")
    before = get_account("nimal").session_version
    for path in ("/internal/kratos/events", "/internal/kratos/courier"):
        r = client.post(path, json={"event": "password_changed", "identity_id": str(identity_id)},
                        headers=HEADERS)
        assert r.status_code == 404, path
    assert get_account("nimal").session_version == before
    assert not any(p.startswith("/internal") for p in client.get("/openapi.json").json()["paths"])


def test_the_public_apps_origin_check_doesnt_apply_here(internal_client, identity):
    # The public app refuses unsafe requests from another site (#221,
    # deps.py). Kratos sends no browser headers, but the internal
    # listener's only gate is the secret, whatever headers come with it.
    identity_id = add_account(identity, "nimal")
    r = _event(internal_client, "password_changed", identity_id, headers={
        **HEADERS, "Origin": "https://elsewhere.example", "Sec-Fetch-Site": "cross-site",
    })
    assert r.status_code == 200, r.text


def test_the_internal_listener_serves_nothing_else(internal_client):
    assert internal_client.get("/openapi.json").status_code == 404
    assert internal_client.get("/docs").status_code == 404
    assert internal_client.post("/auth/login", json={}).status_code == 404
    assert internal_client.get("/accounts").status_code == 404
    assert internal_client.get("/health").status_code == 200


# ── what an event does ───────────────────────────────────────────────


@pytest.mark.parametrize("event", ["password_changed", "recovered"])
def test_an_event_ends_the_accounts_app_sessions(
    internal_client, client, identity, auth_trail, event,
):
    identity_id = add_account(identity, "nimal")
    old = sign_in(client, "nimal")
    assert client.get("/auth/me").status_code == 200

    r = _event(internal_client, event, identity_id)
    assert r.status_code == 200, r.text
    assert r.json() == {"outcome": "applied"}

    use_cookies(client, old)
    assert client.get("/auth/me").status_code == 401
    after = get_account("nimal")
    assert after.sessions_revoked_at is not None

    trail = [(e.event, e.actor, e.reason) for e in auth_trail("nimal")]
    assert ("sessions_revoked", "kratos", event) in trail
    assert (event, "kratos", None) in trail
    assert all(e.kratos_identity_id == identity_id for e in auth_trail("nimal"))


def test_a_replayed_event_only_signs_out_again(internal_client, client, identity):
    identity_id = add_account(identity, "nimal")
    _event(internal_client, "password_changed", identity_id)
    first = get_account("nimal")
    fresh = sign_in(client, "nimal")

    assert _event(internal_client, "password_changed", identity_id).status_code == 200
    second = get_account("nimal")
    assert second.session_version == first.session_version + 1
    # Nothing else moved.
    assert (second.email, second.disabled_at, second.kratos_identity_id) == (
        first.email, first.disabled_at, first.kratos_identity_id)
    use_cookies(client, fresh)
    assert client.get("/auth/me").status_code == 401


def test_an_event_for_an_identity_kratos_doesnt_have_is_ignored(internal_client, identity):
    add_account(identity, "nimal")
    before = get_account("nimal").session_version
    r = _event(internal_client, "password_changed", uuid.uuid4())
    assert r.status_code == 200
    assert r.json() == {"outcome": "unknown_identity"}
    assert get_account("nimal").session_version == before


def test_the_payload_isnt_trusted_the_identity_is_read_back(internal_client, identity):
    identity_id = add_account(identity, "nimal")
    _event(internal_client, "password_changed", identity_id)
    assert ("get", identity_id) in identity.calls


def test_an_identity_with_no_account_is_ignored(internal_client, identity):
    orphan = identity.create("left.over@clinic.example")
    r = _event(internal_client, "recovered", orphan)
    assert r.status_code == 200
    assert r.json() == {"outcome": "no_account"}


def test_kratos_unavailable_is_a_503_so_kratos_retries(internal_client, identity):
    identity_id = add_account(identity, "nimal")
    before = get_account("nimal").session_version
    identity.fail.add("get")
    r = _event(internal_client, "password_changed", identity_id)
    assert r.status_code == 503
    assert r.json()["detail"]["error"] == "identity_unavailable"
    assert get_account("nimal").session_version == before


@pytest.mark.parametrize("body", [
    {"event": "password_changed"},
    {"event": "logged_in", "identity_id": str(uuid.uuid4())},
    {"event": "recovered", "identity_id": "not-a-uuid"},
])
def test_a_malformed_event_is_a_422(internal_client, body):
    r = internal_client.post("/internal/kratos/events", json=body, headers=HEADERS)
    assert r.status_code == 422
    assert "input" not in str(r.json())


# ── "awaiting setup" ─────────────────────────────────────────────────


def test_choosing_a_password_ends_awaiting_setup(internal_client, identity, auth_trail):
    issued = datetime.now(timezone.utc) - timedelta(minutes=5)
    identity_id = add_account(identity, "nimal", setup_code_issued_at=issued)
    identity.set_password(identity_id)

    _event(internal_client, "password_changed", identity_id)

    after = get_account("nimal")
    assert after.setup_code_issued_at is None
    assert after.setup_code_expires_at is None
    assert "setup_code_used" in [e.event for e in auth_trail("nimal")]


def test_redeeming_a_code_without_choosing_a_password_keeps_awaiting_setup(
    internal_client, identity,
):
    # Kratos's `recovered` fires as the code is redeemed, before the
    # password is chosen: the credential hasn't been written since the
    # identity was created (updated_at == created_at) [verified-live].
    issued = datetime.now(timezone.utc)
    identity_id = add_account(identity, "nimal", setup_code_issued_at=issued)
    record = identity.get(identity_id)
    assert record is not None and record.password_changed_at is None

    _event(internal_client, "recovered", identity_id)

    assert get_account("nimal").setup_code_issued_at == issued


def test_a_password_older_than_the_code_keeps_awaiting_setup(internal_client, identity):
    # A reissued code: the person still has the old password.
    issued = datetime.now(timezone.utc)
    identity_id = add_account(identity, "nimal", setup_code_issued_at=issued)
    identity.set_password(identity_id, at=issued - timedelta(days=3))

    _event(internal_client, "password_changed", identity_id)

    assert get_account("nimal").setup_code_issued_at == issued


def test_redeeming_a_code_after_an_email_correction_keeps_awaiting_setup(
    internal_client, client, identity, auth_trail,
):
    # The admin's email correction moved the password's updated_at
    # [verified-live]; redeeming the code then isn't choosing a password.
    issued = datetime.now(timezone.utc) - timedelta(minutes=5)
    identity_id = add_account(identity, "nimal", setup_code_issued_at=issued)
    add_account(identity, "ops", role="sys-admin")
    sign_in(client, "ops")
    r = client.patch("/accounts/nimal", json={"email": "nimal.new@clinic.example"},
                     headers={"X-CSRF-Token": client.cookies.get("csrf_token")})
    assert r.status_code == 200, r.text

    _event(internal_client, "recovered", identity_id)

    assert get_account("nimal").setup_code_issued_at == issued
    assert "setup_code_used" not in [e.event for e in auth_trail("nimal")]


def test_a_doctor_choosing_a_password_uses_up_their_rotation_invite(internal_client, identity):
    now = datetime.now(timezone.utc)
    identity_id, doctor_id = add_doctor(identity, "dr_perera")
    live = add_rotation_invite(doctor_id, created_at=now - timedelta(minutes=10))
    later = add_rotation_invite(doctor_id, created_at=now + timedelta(minutes=10))
    lapsed = add_rotation_invite(doctor_id, created_at=now - timedelta(days=2), hours=24)
    identity.set_password(identity_id, at=now)

    _event(internal_client, "password_changed", identity_id)

    assert get_invite(live).consumed_at == now
    # Issued after the password was chosen: still live.
    assert get_invite(later).consumed_at is None
    # Already expired when the password was chosen: left as it was.
    assert get_invite(lapsed).consumed_at is None


def test_awaiting_setup_ends_in_the_doctor_list(internal_client, identity, client):
    now = datetime.now(timezone.utc)
    identity_id, doctor_id = add_doctor(identity, "dr_perera")
    add_rotation_invite(doctor_id, created_at=now - timedelta(minutes=1))
    add_account(identity, "ops", role="sys-admin")
    sign_in(client, "ops")

    def status():
        listed = client.get("/doctors").json()
        return next(d["onboardingStatus"] for d in listed if d["id"] == doctor_id)

    assert status() == "awaiting_setup"
    identity.set_password(identity_id)
    _event(internal_client, "password_changed", identity_id)
    assert status() == "active"
