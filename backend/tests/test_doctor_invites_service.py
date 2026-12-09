"""Tests for app/services/doctor_invites.py — the invite lifecycle.

Covers:
  - issue_rotation() records a setup code as a rotation invite: the row's
    token_hash is sha256("kratos-flow:" + flow id) and it expires with the
    code.
  - issue_rotation() called twice revokes the prior live invite.
  - issue_rotation() refuses an unknown doctor.
  - lookup_live() returns a new-doctor invite only while its token is
    live, and never a rotation invite.
  - build_invite_link() refuses when FRONTEND_BASE_URL is empty.

A rotation invite is completed in Kratos, where the doctor redeems the
setup code (D28), and marked consumed by the Kratos webhook (#222), so
there's no app-side consume to test here.
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone

import pytest

from app.database import SessionLocal
from app.models import Account, DoctorInvite
from app.services import doctor_invites as invites


@pytest.fixture
def doctor_id(seeded_doctor):
    """The seeded doctor, with the login email every account has had since
    0020; issuing a setup code needs one to create its identity."""
    db = SessionLocal()
    try:
        db.get(Account, seeded_doctor.username).email = seeded_doctor.email
        db.commit()
    finally:
        db.close()
    return seeded_doctor.doctor_id


def test_issue_rotation_records_the_setup_code(doctor_id, identity):
    db = SessionLocal()
    try:
        row, code = invites.issue_rotation(db, identity, doctor_id=doctor_id)
        # The row holds no token anyone could present: only a hash of the
        # Kratos flow the code belongs to.
        expected = hashlib.sha256(f"kratos-flow:{code.flow_id}".encode()).hexdigest()
        assert row.token_hash == expected
        assert row.token_hash != code.code
        assert len(row.token_hash) == 64
        assert row.doctor_id == doctor_id
        assert row.email == "dr_test@example.com"
        # Expires with the code, in the future.
        assert row.expires_at == code.expires_at
        assert row.expires_at > datetime.now(timezone.utc)
        assert row.consumed_at is None
    finally:
        db.close()


def test_issue_rotation_revokes_prior_live_invite(doctor_id, identity):
    db = SessionLocal()
    try:
        first, _ = invites.issue_rotation(db, identity, doctor_id=doctor_id)
        second, _ = invites.issue_rotation(db, identity, doctor_id=doctor_id)
        db.refresh(first)
        # The old invite is closed; only the newest shows "awaiting setup".
        assert first.consumed_at is not None
        assert second.consumed_at is None
        live = (
            db.query(DoctorInvite)
            .filter_by(doctor_id=doctor_id, consumed_at=None)
            .all()
        )
        assert [row.id for row in live] == [second.id]
    finally:
        db.close()


def test_issue_rotation_raises_when_doctor_missing(initialized_system, identity):
    db = SessionLocal()
    try:
        with pytest.raises(Exception) as exc:
            invites.issue_rotation(db, identity, doctor_id=9999)
        assert "doctor_not_found" in str(exc.value.detail)
    finally:
        db.close()


def test_lookup_live_rejects_unknown_token(initialized_system):
    db = SessionLocal()
    try:
        with pytest.raises(Exception) as exc:
            invites.lookup_live(db, raw_token="totally-fake-token")
        assert "invite_not_found" in str(exc.value.detail)
    finally:
        db.close()


def test_lookup_live_rejects_expired(initialized_system):
    """Manually backdate an invite past its expires_at."""
    db = SessionLocal()
    try:
        row, raw = invites.issue_new_doctor(db, email="late@example.com", family_name=None)
        assert invites.lookup_live(db, raw_token=raw).id == row.id
        row.expires_at = datetime.now(timezone.utc) - timedelta(hours=1)
        db.commit()
        with pytest.raises(Exception) as exc:
            invites.lookup_live(db, raw_token=raw)
        assert "invite_not_found" in str(exc.value.detail)
    finally:
        db.close()


def test_lookup_live_never_returns_a_rotation_invite(doctor_id, identity):
    """The hash preimage of a rotation invite is "kratos-flow:<flow id>".
    It must not work as an onboarding token: the code is redeemed in
    Kratos, not on the onboarding page."""
    db = SessionLocal()
    try:
        _, code = invites.issue_rotation(db, identity, doctor_id=doctor_id)
        with pytest.raises(Exception) as exc:
            invites.lookup_live(db, raw_token=f"kratos-flow:{code.flow_id}")
        assert "invite_not_found" in str(exc.value.detail)
    finally:
        db.close()


def test_build_invite_link_requires_frontend_base_url(monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "FRONTEND_BASE_URL", "")
    with pytest.raises(Exception) as exc:
        invites.build_invite_link("some-token")
    assert "frontend_base_url_not_configured" in str(exc.value.detail)


def test_build_invite_link_constructs_expected_url(monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "FRONTEND_BASE_URL", "https://app.test")
    url = invites.build_invite_link("abc-123_xyz")
    assert url == "https://app.test/doctor-onboarding/abc-123_xyz"
