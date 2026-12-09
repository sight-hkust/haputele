"""`auth_events` are kept for a year (plan §8.7, #240).

`auth_events.prune` deletes rows older than AUTH_EVENTS_RETENTION_DAYS, and
the identity-reconcile loop calls it on every pass, whether or not Kratos
answers.
"""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import delete, select

from app.config import settings
from app.database import SessionLocal
from app.models import AuthEvent
from app.scripts import identity_reconcile
from app.services import auth_events

NOW = datetime(2027, 6, 1, 12, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _empty_trail():
    """conftest leaves auth_events alone (other tests read only their own
    usernames); these count every row."""
    with SessionLocal() as db:
        db.execute(delete(AuthEvent))
        db.commit()


def _add(*ages: timedelta) -> None:
    with SessionLocal() as db:
        for i, age in enumerate(ages):
            row = auth_events.record(db, auth_events.SIGNED_IN, username=f"user{i}")
            row.occurred_at = NOW - age
        db.commit()


def _ages_left() -> list[timedelta]:
    with SessionLocal() as db:
        return sorted(NOW - t for t in db.scalars(select(AuthEvent.occurred_at)))


def test_prune_deletes_only_rows_past_the_cutoff():
    _add(
        timedelta(days=1),
        timedelta(days=365) - timedelta(seconds=1),
        timedelta(days=365),
        timedelta(days=365, seconds=1),
        timedelta(days=800),
    )
    with SessionLocal() as db:
        assert auth_events.prune(db, keep_days=365, now=NOW) == 2
        db.commit()
    assert _ages_left() == [
        timedelta(days=1),
        timedelta(days=365) - timedelta(seconds=1),
        timedelta(days=365),
    ]


def test_a_retention_of_zero_keeps_everything():
    _add(timedelta(days=5000))
    with SessionLocal() as db:
        assert auth_events.prune(db, keep_days=0, now=NOW) == 0
        db.commit()
    assert _ages_left() == [timedelta(days=5000)]


def test_the_default_keeps_a_year():
    assert settings.AUTH_EVENTS_RETENTION_DAYS == 365


def test_each_reconcile_pass_prunes_even_when_kratos_is_down(monkeypatch):
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        for days in (2, 400):
            row = auth_events.record(db, auth_events.SIGNED_IN, username=f"aged{days}")
            row.occurred_at = now - timedelta(days=days)
        db.commit()
    # 2 is what a pass returns when Kratos doesn't answer.
    monkeypatch.setattr(identity_reconcile, "_run_and_log", lambda: 2)

    assert identity_reconcile.main([]) == 2

    with SessionLocal() as db:
        assert set(db.scalars(select(AuthEvent.username))) == {"aged2"}


def test_a_failed_prune_doesnt_stop_the_pass(monkeypatch, caplog):
    def broken(*_, **__):
        raise RuntimeError("database went away")

    monkeypatch.setattr(identity_reconcile, "_run_and_log", lambda: 0)
    monkeypatch.setattr(auth_events, "prune", broken)

    assert identity_reconcile.main([]) == 0
    assert "auth_events prune failed" in caplog.text
