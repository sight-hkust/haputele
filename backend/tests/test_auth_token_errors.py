"""A session cookie that isn't a valid session gets a clean 401 (#221, plan
§2.3, §5.4): tampered, expired, signed with another secret, missing `sv`, or
another kind of app token, such as the sign-in's `oidc_tx`."""
from datetime import datetime, timedelta, timezone

import jwt
import pytest

from tests.cookies import use_cookies


def _seed(username: str = "nimal.hw") -> int:
    from app.database import SessionLocal
    from app.models import Account

    db = SessionLocal()
    try:
        account = Account(username=username, role="healthworker", email=f"{username}@example.org")
        db.add(account)
        db.commit()
        return account.session_version
    finally:
        db.close()


def _token(claims: dict, secret: str | None = None) -> str:
    from app.config import settings

    return jwt.encode(claims, secret or settings.JWT_SECRET, algorithm="HS256")


def _me(client, token: str):
    use_cookies(client, {"session": token})
    return client.get("/auth/me")


def _later(minutes: int = 30) -> datetime:
    return datetime.now(timezone.utc) + timedelta(minutes=minutes)


def test_a_valid_session_passes(client, initialized_system):
    sv = _seed()
    r = _me(client, _token({"sub": "nimal.hw", "role": "healthworker", "sv": sv,
                            "typ": "session", "exp": _later()}))
    assert r.status_code == 200, r.text


@pytest.mark.parametrize(
    "claims,code",
    [
        ({"sv": None}, "invalid_token"),
        ({"sv": True}, "invalid_token"),
        ({"sv": "1"}, "invalid_token"),
        ({"typ": None}, "invalid_token"),
        ({"typ": "oidc_tx"}, "invalid_token"),
        ({"typ": "setup"}, "invalid_token"),
        ({"exp": None}, "invalid_token"),
        ({"role": "sys-admin"}, "session_revoked"),
        ({"sub": "someone.else"}, "session_revoked"),
    ],
    ids=["no-sv", "bool-sv", "string-sv", "no-typ", "oidc_tx-typ", "setup-typ", "no-exp",
         "other-role", "other-account"],
)
def test_bad_claims(client, initialized_system, claims, code):
    sv = _seed()
    base = {"sub": "nimal.hw", "role": "healthworker", "sv": sv, "typ": "session", "exp": _later()}
    for name, value in claims.items():
        if value is None:
            base.pop(name)
        else:
            base[name] = value
    r = _me(client, _token(base))
    assert r.status_code == 401
    assert r.json()["detail"]["error"] == code


def test_expired(client, initialized_system):
    sv = _seed()
    r = _me(client, _token({"sub": "nimal.hw", "role": "healthworker", "sv": sv,
                            "typ": "session", "exp": _later(-1)}))
    assert r.status_code == 401
    assert r.json()["detail"]["error"] == "token_expired"


def test_signed_with_another_secret(client, initialized_system):
    sv = _seed()
    r = _me(client, _token({"sub": "nimal.hw", "role": "healthworker", "sv": sv,
                            "typ": "session", "exp": _later()}, secret="another-secret"))
    assert r.status_code == 401
    assert r.json()["detail"]["error"] == "invalid_token"


def test_tampered(client, initialized_system):
    sv = _seed()
    token = _token({"sub": "nimal.hw", "role": "healthworker", "sv": sv,
                    "typ": "session", "exp": _later()})
    header, payload, signature = token.split(".")
    flipped = signature[:-2] + ("AA" if signature[-2:] != "AA" else "BB")
    assert _me(client, f"{header}.{payload}.{flipped}").status_code == 401
    assert _me(client, "not-a-jwt").status_code == 401


def test_the_sign_in_cookie_is_not_a_session(client, initialized_system, fake_hydra):
    """The `oidc_tx` cookie GET /auth/login sets is signed with the same
    secret; presented as the session it names no account and has the wrong
    type."""
    from tests.fake_hydra import query_of, start

    _seed()
    location = start(client, "/healthworker").headers["location"]
    state = query_of(location)["state"]
    tx = client.cookies.get(f"oidc_tx_{state[:16]}")
    assert tx

    r = _me(client, tx)
    assert r.status_code == 401
    assert r.json()["detail"]["error"] == "invalid_token"


def test_the_id_token_is_not_a_session(client, initialized_system, fake_hydra):
    """Hydra's ID token, from the `oidc_idt` cookie, isn't one either."""
    import uuid

    from app.database import SessionLocal
    from app.models import Account
    from tests.fake_hydra import sign_in

    identity_id = uuid.uuid4()
    db = SessionLocal()
    try:
        db.add(Account(username="nimal.hw", role="healthworker", email="nimal.hw@example.org",
                       kratos_identity_id=identity_id))
        db.commit()
    finally:
        db.close()
    sign_in(client, fake_hydra, str(identity_id))
    id_token = client.cookies.get("oidc_idt")

    r = _me(client, id_token)
    assert r.status_code == 401
    assert r.json()["detail"]["error"] == "invalid_token"
