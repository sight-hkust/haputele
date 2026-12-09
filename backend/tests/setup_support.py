"""First-run setup for tests (plan §3.8): claim with the setup token, then
the sys-admin's first sign-in, which completes setup.

`test_setup_flow.py` and `test_setup_claim.py` drive the first sign-in
through the real callback (tests/fake_hydra.py). Tests that only need a
signed-in sys-admin use `sysadmin_signed_in`, which completes setup the way
the callback does and mints the session directly (tests/cookies.py).
"""
SYSADMIN_EMAIL = "ops@clinic.example"


def claim_body(token: str, email: str = SYSADMIN_EMAIL, **overrides) -> dict:
    body = {
        "token": token,
        "sysAdmin": {"email": email},
        "instituteIdentity": {
            "name": "HapuTele Demo Clinic",
            "addressLines": ["12 Test Lane", "Colombo 03"],
            "contactPhone": "+94 11 555 0100",
            "contactEmail": "ops@example.com",
        },
        "appTimezone": "Asia/Colombo",
        "exportTimezone": "Asia/Colombo",
        "masterConsentVersion": "v1",
    }
    body.update(overrides)
    return body


def claim(client, token: str, email: str = SYSADMIN_EMAIL) -> dict:
    r = client.post("/setup/claim", json=claim_body(token, email))
    assert r.status_code == 201, r.text
    return r.json()


def complete_setup(username: str) -> None:
    """What the callback does on the sys-admin's first sign-in."""
    from app.database import SessionLocal
    from app.models import Account
    from app.services import first_run

    db = SessionLocal()
    try:
        account = db.get(Account, username)
        assert account is not None
        assert first_run.complete_on_sign_in(
            db, account,
            subject=str(account.kratos_identity_id), session_version=account.session_version,
        )
        db.commit()
        first_run.after_completion(db)
    finally:
        db.close()


def sysadmin_signed_in(client, token: str, email: str = SYSADMIN_EMAIL) -> str:
    """Claim, complete setup and sign `client` in as the sys-admin. Returns
    the sys-admin's username."""
    from tests.cookies import sign_in

    username = claim(client, token, email)["username"]
    complete_setup(username)
    sign_in(client, username)
    return username


def identity_of(username: str):
    from app.database import SessionLocal
    from app.models import Account

    db = SessionLocal()
    try:
        account = db.get(Account, username)
        assert account is not None
        return account.kratos_identity_id
    finally:
        db.close()
