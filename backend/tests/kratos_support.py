"""Shared helpers for the Kratos events, courier and reconcile tests (#222).

Import the fixtures by name into a test module, as tests/migrations.py's
`scratch_db` is:

    from tests.kratos_support import auth_trail, internal_client, kratos_secret  # noqa: F401
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select, text

from app.database import SessionLocal
from app.models import Account, AuthEvent, Doctor, DoctorInvite


SECRET = "test-kratos-webhook-secret"
HEADERS = {"X-Kratos-Webhook-Secret": SECRET}


@pytest.fixture
def kratos_secret(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "KRATOS_WEBHOOK_SECRET", SECRET)
    return SECRET


@pytest.fixture
def internal_client(initialized_system, kratos_secret):
    """A TestClient on the internal listener's app (app.internal)."""
    from fastapi.testclient import TestClient

    from app.internal import create_internal_app

    with TestClient(create_internal_app()) as c:
        yield c


@pytest.fixture
def auth_trail():
    """Empties auth_events (conftest doesn't) and returns a reader."""
    db = SessionLocal()
    try:
        db.execute(text("DELETE FROM auth_events"))
        db.commit()
    finally:
        db.close()

    def read(username: str | None = None) -> list[AuthEvent]:
        db = SessionLocal()
        try:
            stmt = select(AuthEvent).order_by(AuthEvent.id)
            if username is not None:
                stmt = stmt.where(AuthEvent.username == username)
            rows = list(db.scalars(stmt).all())
            for row in rows:
                db.expunge(row)
            return rows
        finally:
            db.close()

    return read


CREATION = "creation"


def add_account(
    identity,
    username: str,
    *,
    role: str = "healthworker",
    email: str | None = None,
    sessions_revoked_at: datetime | None | str = CREATION,
    setup_code_issued_at: datetime | None = None,
    disabled: bool = False,
) -> uuid.UUID:
    """An account and its identity in the fake Kratos. Returns the identity id.

    `sessions_revoked_at` defaults to the column's own default (the insert);
    None makes it NULL, as on a row from before 0022."""
    email = email or f"{username}@clinic.example"
    identity_id = identity.create(email)
    db = SessionLocal()
    try:
        account = Account(
            username=username, role=role, email=email, kratos_identity_id=identity_id,
            setup_code_issued_at=setup_code_issued_at,
            setup_code_expires_at=(
                setup_code_issued_at + timedelta(hours=24) if setup_code_issued_at else None
            ),
            disabled_at=datetime.now(timezone.utc) if disabled else None,
        )
        if isinstance(sessions_revoked_at, datetime):
            account.sessions_revoked_at = sessions_revoked_at
        db.add(account)
        db.commit()
        if sessions_revoked_at is None:
            # The ORM leaves an explicit None out of the INSERT, so the
            # column default would apply.
            db.execute(
                text("UPDATE accounts SET sessions_revoked_at = NULL WHERE username = :u"),
                {"u": username},
            )
            db.commit()
    finally:
        db.close()
    return identity_id


def add_doctor(identity, username: str, *, active: bool = True, **kw) -> tuple[uuid.UUID, int]:
    identity_id = add_account(identity, username, role="doctor", **kw)
    db = SessionLocal()
    try:
        doctor = Doctor(
            username=username,
            given_name="Test", family_name="Doctor",
            contact="+94 11 000 0000",
            email=f"{username}@clinic.example",
            slmc_registration_number="SLMC-1",
            qualifications="MBBS",
            practitioner_address="Colombo",
            institute_name="Clinic",
            rubber_stamp_key="test/stamp.png",
            active=active,
            approved_at=datetime.now(timezone.utc),
        )
        db.add(doctor)
        db.commit()
        return identity_id, doctor.doctor_id
    finally:
        db.close()


def add_rotation_invite(doctor_id: int, *, created_at: datetime, hours: int = 24) -> int:
    import hashlib

    db = SessionLocal()
    try:
        invite = DoctorInvite(
            doctor_id=doctor_id,
            email="x@clinic.example",
            token_hash=hashlib.sha256(f"kratos-flow:{uuid.uuid4()}".encode()).hexdigest(),
            created_at=created_at,
            expires_at=created_at + timedelta(hours=hours),
        )
        db.add(invite)
        db.commit()
        return invite.id
    finally:
        db.close()


def get_account(username: str) -> Account:
    db = SessionLocal()
    try:
        account = db.get(Account, username)
        assert account is not None
        db.expunge(account)
        return account
    finally:
        db.close()


def get_invite(invite_id: int) -> DoctorInvite:
    db = SessionLocal()
    try:
        invite = db.get(DoctorInvite, invite_id)
        assert invite is not None
        db.expunge(invite)
        return invite
    finally:
        db.close()
