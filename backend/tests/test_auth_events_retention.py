"""`auth_events` are kept for a year (plan §8.7, #240).

`auth_events.prune` deletes rows older than AUTH_EVENTS_RETENTION_DAYS, and
the identity-reconcile loop calls it on every pass, whether or not Kratos
answers.
"""
from datetime import datetime, timedelta, timezone

import uuid

from sqlalchemy import select

from app.config import settings
from app.database import SessionLocal
from app.models import AuthEvent
from app.scripts import identity_reconcile
from app.services import auth_events

NOW = datetime(2027, 6, 1, 12, 0, tzinfo=timezone.utc)


def _add(*ages: timedelta) -> str:
    """Rows this test alone owns (conftest leaves auth_events alone, and
    other tests read their own usernames). Returns their username prefix."""
    prefix = f"retention-{uuid.uuid4().hex[:8]}-"
    with SessionLocal() as db:
        for i, age in enumerate(ages):
            row = auth_events.record(db, auth_events.SIGNED_IN, username=f"{prefix}{i}")
            row.occurred_at = NOW - age
        db.commit()
    return prefix


def _ages_left(prefix: str) -> list[timedelta]:
    with SessionLocal() as db:
        times = db.scalars(select(AuthEvent.occurred_at).where(AuthEvent.username.startswith(prefix)))
        return sorted(NOW - t for t in times)


def test_prune_deletes_only_rows_past_the_cutoff():
    prefix = _add(
        timedelta(days=1),
        timedelta(days=365) - timedelta(seconds=1),
        timedelta(days=365),
        timedelta(days=365, seconds=1),
        timedelta(days=800),
    )
    with SessionLocal() as db:
        # Rows older than any test's are only this test's.
        assert auth_events.prune(db, keep_days=365, now=NOW) == 2
        db.commit()
    assert _ages_left(prefix) == [
        timedelta(days=1),
        timedelta(days=365) - timedelta(seconds=1),
        timedelta(days=365),
    ]


def test_a_retention_of_zero_keeps_everything():
    prefix = _add(timedelta(days=5000))
    with SessionLocal() as db:
        assert auth_events.prune(db, keep_days=0, now=NOW) == 0
        db.commit()
    assert _ages_left(prefix) == [timedelta(days=5000)]
    with SessionLocal() as db:  # don't leave it for the next test's prune
        auth_events.prune(db, keep_days=1, now=NOW)
        db.commit()


def test_the_default_keeps_a_year():
    assert settings.AUTH_EVENTS_RETENTION_DAYS == 365


def test_each_reconcile_pass_prunes_even_when_kratos_is_down(monkeypatch):
    now = datetime.now(timezone.utc)
    prefix = f"retention-{uuid.uuid4().hex[:8]}-"
    with SessionLocal() as db:
        for days in (2, 400):
            row = auth_events.record(db, auth_events.SIGNED_IN, username=f"{prefix}{days}")
            row.occurred_at = now - timedelta(days=days)
        db.commit()
    # 2 is what a pass returns when Kratos doesn't answer.
    monkeypatch.setattr(identity_reconcile, "_run_and_log", lambda: 2)

    assert identity_reconcile.main([]) == 2

    with SessionLocal() as db:
        left = db.scalars(select(AuthEvent.username).where(AuthEvent.username.startswith(prefix)))
        assert set(left) == {f"{prefix}2"}


def test_a_failed_prune_doesnt_stop_the_pass(monkeypatch, caplog):
    def broken(*_, **__):
        raise RuntimeError("database went away")

    monkeypatch.setattr(identity_reconcile, "_run_and_log", lambda: 0)
    monkeypatch.setattr(auth_events, "prune", broken)

    assert identity_reconcile.main([]) == 0
    assert "auth_events prune failed" in caplog.text
