"""First-run setup end to end (plan §3.8, D29).

    unclaimed ──POST /setup/claim──▶ claimed ──sys-admin's first sign-in──▶ ready

The setup token names the sys-admin; it never signs anyone in. The claim
returns a setup code, the sys-admin chooses a password with it in Kratos
(faked here: the identity just exists), and signs in through Hydra
(tests/fake_hydra.py). The callback completes setup.

`test_setup_claim.py` has the edge cases: the gate in each state,
readiness, retries, re-issues and the emergency command.

Error responses carry an additional `requestId` field, so assertions use
key lookups rather than full-dict equality.
"""
from tests.fake_hydra import sign_in
from tests.setup_support import claim, claim_body, identity_of


def _error_code(resp) -> str:
    return resp.json()["detail"]["error"]


def _csrf(client) -> dict[str, str]:
    """Echo the current CSRF cookie as the matching header."""
    token = client.cookies.get("csrf_token")
    assert token, "csrf_token cookie not set"
    return {"X-CSRF-Token": token}


# ── unclaimed ──────────────────────────────────────────────────────

def test_health_open_when_uninitialized(client):
    r = client.get("/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    # Liveness probe — no DB/S3 dependency, so uptime and identity fields
    # must be present even before setup.
    assert isinstance(body["uptime"], (int, float)) and body["uptime"] >= 0
    assert isinstance(body["version"], str)
    assert isinstance(body["build_date"], str)
    assert isinstance(body["hostname"], str) and body["hostname"]
    assert isinstance(body["commit"], str)


def test_status_open_when_uninitialized(client, fake_hydra):
    r = client.get("/setup/status")
    assert r.status_code == 200
    assert r.json() == {
        "state": "unclaimed", "initialized": False,
        "kratosReady": True, "oidcClientReady": True,
    }


def test_protected_route_blocked_when_uninitialized(client):
    # /patients requires HW auth, but the gate fires before the auth dep.
    r = client.get("/patients")
    assert r.status_code == 409
    assert _error_code(r) == "setup_required"


def test_openapi_open_when_uninitialized(client):
    r = client.get("/openapi.json")
    assert r.status_code == 200
    assert r.json()["info"]["title"] == "HapuTele API"


# ── the whole flow ─────────────────────────────────────────────────

def test_full_setup_flow(client, seeded_setup_token, fake_hydra, identity):
    # The token is checked on its own first, and sets nothing.
    r = client.post("/setup/verify-token", json={"token": seeded_setup_token})
    assert r.status_code == 200, r.text
    assert r.json() == {"state": "unclaimed"}
    assert not client.cookies, "verifying the token sets no cookies"

    # The claim names the sys-admin and shows a setup code, once.
    r = client.post("/setup/claim", json=claim_body(seeded_setup_token))
    assert r.status_code == 201, r.text
    out = r.json()
    assert (out["username"], out["email"]) == ("ops", "ops@clinic.example")
    setup = out["setup"]
    assert setup["delivery"] == "shown"
    assert setup["code"] and setup["link"].startswith("/recovery?flow=")
    assert not client.cookies, "the claim signs nobody in"

    # A password-less identity in Kratos, held by the account.
    identity_id = identity_of("ops")
    assert identity.identities[identity_id].email == "ops@clinic.example"
    assert identity.identities[identity_id].codes, "a setup code was issued"

    # Claimed: /auth opens so the sys-admin can sign in; the rest waits.
    r = client.get("/setup/status")
    assert r.json()["state"] == "claimed"
    assert r.json()["initialized"] is True
    assert client.get("/sysadmin/me").json()["detail"]["error"] == "setup_required"
    assert client.get("/auth/me").status_code == 401

    # The sys-admin chooses a password in Kratos with the code, then signs
    # in through Hydra. The callback completes setup.
    identity.set_password(identity_id)
    r = sign_in(client, fake_hydra, str(identity_id), next_path="/sysadmin")
    assert r.status_code == 303, r.text
    assert r.headers["location"].endswith("/sysadmin")
    assert client.cookies.get("session")

    r = client.get("/setup/status")
    assert r.json() == {
        "state": "ready", "initialized": True, "kratosReady": None, "oidcClientReady": None,
    }

    r = client.get("/sysadmin/me")
    assert r.status_code == 200, r.text
    assert r.json() == {
        "username": "ops",
        "email": "ops@clinic.example",
        "role": "sys-admin",
        "fullName": None,
        "contact": None,
    }
    cfg = client.get("/sysadmin/system-config").json()
    assert cfg["instituteName"] == "HapuTele Demo Clinic"
    assert cfg["appTimezone"] == "Asia/Colombo"
    assert cfg["masterConsentVersion"] == "v1"
    assert cfg["initializedAt"] is not None

    assert client.get("/auth/me").json() == {"username": "ops", "role": "sys-admin"}

    # The token is spent: setup is over.
    r = client.post("/setup/verify-token", json={"token": seeded_setup_token})
    assert r.status_code == 409
    assert _error_code(r) == "setup_already_completed"

    # The session works like any other: logout takes the CSRF header.
    r = client.post("/auth/logout")
    assert r.status_code == 403
    assert _error_code(r) == "csrf_failed"
    r = client.post("/auth/logout", headers=_csrf(client))
    assert r.status_code == 200
    assert client.get("/auth/me").status_code == 401


def test_a_second_claim_is_refused(client, seeded_setup_token):
    claim(client, seeded_setup_token)
    r = client.post("/setup/claim", json=claim_body(seeded_setup_token, "other@clinic.example"))
    assert r.status_code == 409
    assert _error_code(r) == "setup_already_claimed"


def test_verify_token_with_invalid_token_returns_401(client, seeded_setup_token):
    r = client.post("/setup/verify-token", json={"token": "wrong-token"})
    assert r.status_code == 401
    assert _error_code(r) == "setup_token_invalid"


def test_claim_with_invalid_token_returns_401(client, seeded_setup_token, identity):
    r = client.post("/setup/claim", json=claim_body("wrong-token"))
    assert r.status_code == 401
    assert _error_code(r) == "setup_token_invalid"
    assert not identity.identities, "nothing reaches Kratos without the token"


def test_claim_takes_no_password(client, seeded_setup_token):
    """D28: the sys-admin chooses a password in Kratos, never here."""
    body = claim_body(seeded_setup_token)
    body["sysAdmin"]["password"] = "correct-horse-battery-staple"
    r = client.post("/setup/claim", json=body)
    assert r.status_code == 201, r.text

    from app.database import SessionLocal
    from app.models import Account

    db = SessionLocal()
    try:
        assert db.get(Account, "ops").password is None
    finally:
        db.close()
