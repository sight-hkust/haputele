"""Converge Kratos and the app (plan §3.4, §5.2(r), D26).

    python -m app.scripts.identity_reconcile          # one run
    python -m app.scripts.identity_reconcile --loop   # every IDENTITY_RECONCILE_INTERVAL_SECONDS

There's no transaction spanning Kratos and the database. Actions that take
access away commit in the app first and then tell Kratos, logging a
failure; creates make the identity first and delete it if the commit
fails. This job converges whatever is left, every 5 minutes:

1. **A password change the app missed** (D26). Kratos's webhook gets 3
   attempts within about 3 seconds and is then dropped. When an identity's
   `credentials.password.updated_at` is newer than the account's
   `sessions_revoked_at`, the account's sessions end (`sv++`), so a lost
   webhook leaves app sessions alive for at most one interval. A credential
   never written since its identity was created (its `updated_at` equals its
   `created_at`) holds no chosen password: a new account, or one a reset has
   just replaced with a new identity (#220). Nor does one the app's own
   email write moved last (`accounts.own_password_write_at`). "Awaiting
   setup" ends here too, as in the webhook (services/kratos_events.py).
   A change found this way may be such a write still in flight, ahead of
   the commit that records it, so the run takes the account's row, which
   the write holds until then, and decides on fresh reads.
2. **Kratos's state** follows the app: an identity is active unless its
   account is disabled or its doctor is deactivated or rejected (a disable
   or enable whose Kratos write failed).
3. **Kratos's email** follows `accounts.email` (an email change whose
   rollback couldn't put Kratos's copy back). The identity is read again
   just before, so the write can't hide a password changed since the
   listing. An email change in flight isn't taken for drift: its write
   moved `updated_at`, so step 1 has waited for its commit.
4. **Identities with no account** are deleted, once older than
   IDENTITY_RECONCILE_ORPHAN_GRACE_MINUTES (a create makes the identity just
   before its commit): what's left of a delete, a rejection or a purge
   whose Kratos call failed, or of a failed create whose cleanup failed.
   Such an identity can't sign in to the app, but it keeps a person's
   email in Kratos and blocks reusing it. A run refuses to delete more than
   IDENTITY_RECONCILE_MAX_ORPHAN_DELETES, in case the app and Kratos point
   at mismatched databases.

An account whose identity is gone from Kratos is only reported, never
relinked or recreated, and an account with no identity (from before #220,
or a reset whose new identity couldn't be created) is left alone: an
admin's reset, or its retry, gives it a new one (#220). A reset deletes the identity it
replaces, so an identity ID no account holds is never "fixed" either:
events for it are ignored, and it's only deleted if Kratos still has it.

Every change is recorded in `auth_events` with the actor `reconcile`.
Runs don't overlap: each holds a Postgres advisory lock, and a run that
can't take it skips.

Dev and production run `--loop` in the `identity-reconcile` compose
service (#237). Each pass also prunes `auth_events` rows older than
AUTH_EVENTS_RETENTION_DAYS (#240). The prune runs whether or not Kratos is
up, and a failed prune doesn't stop reconciling.
"""
from __future__ import annotations

import argparse
import logging
import signal
import sys
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.config import settings
from app.database import SessionLocal, engine
from app.models import Account, Doctor
from app.observability import configure_logging
from app.services import auth_events
from app.services.identity import (
    IdentityError,
    IdentityProvider,
    IdentityRecord,
    IdentityUnavailable,
    get_identity_provider,
)
from app.services.kratos_events import account_for, apply_password_change, lock_account, write_email


_logger = logging.getLogger("haputele.identity_reconcile")

# pg_try_advisory_lock key: one reconcile at a time across processes.
LOCK_KEY = 222_005_001
ACTOR = auth_events.ACTOR_RECONCILE


@dataclass
class Report:
    identities: int = 0
    accounts: int = 0
    sessions_revoked: list[str] = field(default_factory=list)
    setups_completed: list[str] = field(default_factory=list)
    states_restored: list[str] = field(default_factory=list)
    emails_restored: list[str] = field(default_factory=list)
    orphans_deleted: list[str] = field(default_factory=list)
    orphans_waiting: int = 0
    missing_identities: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def summary(self) -> str:
        parts = [f"{self.identities} identities, {self.accounts} linked accounts"]
        for name in (
            "sessions_revoked", "setups_completed", "states_restored",
            "emails_restored", "orphans_deleted", "missing_identities",
        ):
            values = getattr(self, name)
            if values:
                parts.append(f"{name.replace('_', ' ')}: {', '.join(values)}")
        if self.orphans_waiting:
            parts.append(f"{self.orphans_waiting} new identities with no account yet")
        if self.errors:
            parts.append(f"{len(self.errors)} error(s)")
        return "; ".join(parts)


def wants_active(account: Account, doctor: Doctor | None) -> bool:
    """Whether the app lets this account sign in, as Kratos should: the
    same rule a reset's new identity starts with (setup_codes._may_sign_in).
    Inactive while the account is disabled or its doctor deactivated (a
    rejection deactivates too). A pending doctor stays active: they choose
    a password before approval, and the callback refuses the session (D5).
    """
    if account.disabled_at is not None:
        return False
    return doctor is None or doctor.active


def _converge(
    db: Session,
    idp: IdentityProvider,
    account: Account,
    doctor: Doctor | None,
    identity: IdentityRecord,
    report: Report,
) -> None:
    username = account.username

    # 1. A password change the app hasn't accounted for (D26), and the end
    # of "awaiting setup". Found on the listing and an account read before
    # it, it may be an email write of the app's still in flight: decided
    # again once that has committed.
    found = apply_password_change(db, account, identity, actor=ACTOR)
    if any(found):
        db.rollback()
        fresh = _relock(db, idp, username, identity.id)
        if fresh is None:
            return
        account, identity = fresh
        found = apply_password_change(db, account, identity, actor=ACTOR)
    revoked, setup_done = found
    if revoked:
        report.sessions_revoked.append(username)
    if setup_done:
        report.setups_completed.append(username)
    db.commit()

    # 2. Kratos's state follows the app.
    active = wants_active(account, doctor)
    if identity.active != active:
        idp.set_active(identity.id, active)
        if not active:
            # Inactive ends Kratos's sessions; Hydra's go separately.
            idp.revoke_sessions(identity.id)
        auth_events.record(
            db, auth_events.IDENTITY_STATE_RESTORED, account=account, actor=ACTOR,
            detail={"active": active},
        )
        db.commit()
        report.states_restored.append(username)

    # 3. Kratos's email follows the app's. The write moves the password's
    # updated_at (the email is its identifier), so it's recorded as the
    # app's own. Step 1 worked from the listing, which may be minutes old:
    # write_email reads the identity again first, so a password changed
    # since (its webhook lost) still ends the sessions. Drift from an email
    # change in flight isn't seen here: its write moved updated_at, so step
    # 1 waited for its commit and read both again.
    if account.email and identity.email != account.email:
        written = write_email(db, idp, account, account.email, actor=ACTOR)
        if written.sessions_ended:
            report.sessions_revoked.append(username)
        if written.setup_ended:
            report.setups_completed.append(username)
        auth_events.record(
            db, auth_events.IDENTITY_EMAIL_RESTORED, account=account, actor=ACTOR,
            detail={"from": identity.email, "to": account.email},
        )
        db.commit()
        report.emails_restored.append(username)


def _relock(
    db: Session, idp: IdentityProvider, username: str, identity_id: uuid.UUID,
) -> tuple[Account, IdentityRecord] | None:
    """Wait for any write of the app's to the account's identity to commit
    (it holds the account's row until then), then read both again, the
    row staying locked. None, with the lock let go, if the account is gone
    or now links another identity, or the identity is gone."""
    account = lock_account(db, username)
    linked = account is not None and account.kratos_identity_id == identity_id
    identity = idp.get(identity_id) if linked else None
    if account is None or identity is None:
        db.rollback()
        return None
    return account, identity


def _delete_orphans(
    db: Session,
    idp: IdentityProvider,
    orphans: list[IdentityRecord],
    now: datetime,
    report: Report,
) -> None:
    grace = timedelta(minutes=settings.IDENTITY_RECONCILE_ORPHAN_GRACE_MINUTES)
    due = [o for o in orphans if o.created_at is not None and now - o.created_at >= grace]
    report.orphans_waiting = len(orphans) - len(due)
    cap = settings.IDENTITY_RECONCILE_MAX_ORPHAN_DELETES
    if len(due) > cap:
        message = (
            f"refusing to delete {len(due)} identities with no account (more than {cap}): "
            "check that the app and Kratos use the databases they should"
        )
        _logger.error(message)
        report.errors.append(message)
        return
    for orphan in due:
        try:
            # An account may have linked it since the listing, or something
            # else deleted it (a reset deletes the identity it replaces):
            # then there's nothing to do and nothing to record.
            if account_for(db, orphan.id) is not None or idp.get(orphan.id) is None:
                continue
            idp.delete(orphan.id)
            idp.revoke_sessions(orphan.id)
        except IdentityError as exc:
            report.errors.append(f"identity {orphan.id}: {exc}")
            continue
        auth_events.record(
            db, auth_events.IDENTITY_DELETED, identity_id=orphan.id, actor=ACTOR,
            reason="no_account", detail={"email": orphan.email},
        )
        db.commit()
        report.orphans_deleted.append(str(orphan.id))


def reconcile(db: Session, idp: IdentityProvider, *, now: datetime | None = None) -> Report:
    """One pass. Raises `IdentityUnavailable` if Kratos can't list its
    identities; a failure for one account is reported and the pass goes on."""
    now = now or datetime.now(timezone.utc)
    report = Report()
    identities: dict[uuid.UUID, IdentityRecord] = {r.id: r for r in idp.list_all()}
    report.identities = len(identities)

    accounts = db.scalars(
        select(Account).where(Account.kratos_identity_id.is_not(None)).order_by(Account.username)
    ).all()
    report.accounts = len(accounts)
    doctors = {
        d.username: d
        for d in db.scalars(
            select(Doctor).where(Doctor.username.in_([a.username for a in accounts if a.role == "doctor"]))
        ).all()
    }
    linked = {a.kratos_identity_id for a in accounts}

    for account in accounts:
        username = account.username
        linked_id = account.kratos_identity_id
        assert linked_id is not None  # the query's filter
        identity = identities.get(linked_id)
        try:
            if identity is None:
                # Created after the listing, or gone: ask for it alone.
                identity = idp.get(linked_id)
            if identity is None:
                _logger.warning(
                    "account %s links identity %s, which Kratos doesn't have",
                    username, account.kratos_identity_id,
                )
                report.missing_identities.append(username)
                continue
            _converge(db, idp, account, doctors.get(username), identity, report)
        except IdentityError as exc:
            db.rollback()
            _logger.warning("reconcile %s: %s", username, exc)
            report.errors.append(f"{username}: {exc}")

    orphans = [r for i, r in identities.items() if i not in linked]
    _delete_orphans(db, idp, orphans, now, report)
    return report


def run_once(idp: IdentityProvider | None = None) -> Report | None:
    """One pass under the advisory lock; None if another pass holds it."""
    idp = idp or get_identity_provider()
    with engine.connect() as lock:
        if not lock.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": LOCK_KEY}).scalar():
            _logger.info("another reconcile is running; skipped")
            return None
        try:
            db = SessionLocal()
            try:
                return reconcile(db, idp)
            finally:
                db.close()
        finally:
            lock.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": LOCK_KEY})


def _run_and_log() -> int:
    try:
        report = run_once()
    except IdentityUnavailable as exc:
        _logger.warning("reconcile skipped: Kratos unavailable: %s", exc)
        return 2
    except Exception:
        _logger.exception("reconcile failed")
        return 1
    if report is None:
        return 0
    log = _logger.warning if report.errors else _logger.info
    log("reconcile: %s", report.summary())
    for error in report.errors:
        _logger.warning("reconcile error: %s", error)
    return 1 if report.errors else 0


def _prune_and_log() -> None:
    """Drop `auth_events` past their retention (plan §8.7, #240)."""
    try:
        with SessionLocal() as db:
            pruned = auth_events.prune(db, keep_days=settings.AUTH_EVENTS_RETENTION_DAYS)
            db.commit()
    except Exception:
        _logger.exception("auth_events prune failed")
        return
    if pruned:
        _logger.info(
            "auth_events: pruned %s older than %s days", pruned, settings.AUTH_EVENTS_RETENTION_DAYS
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Converge Kratos and the app (D26).")
    parser.add_argument("--loop", action="store_true", help="run every --interval seconds until stopped")
    parser.add_argument(
        "--interval", type=int, default=settings.IDENTITY_RECONCILE_INTERVAL_SECONDS,
        help="seconds between runs with --loop",
    )
    args = parser.parse_args(argv)
    configure_logging()
    if not args.loop:
        status = _run_and_log()
        _prune_and_log()
        return status

    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    _logger.info("reconciling every %ss", args.interval)
    while not stop.is_set():
        _run_and_log()
        _prune_and_log()
        stop.wait(args.interval)
    return 0


if __name__ == "__main__":
    sys.exit(main())
