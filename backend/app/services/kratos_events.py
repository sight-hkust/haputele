"""What the app does when a person changes their password in Kratos
(plan §5.2(q), D26).

Kratos tells the app through an asynchronous webhook after its
`revoke_active_sessions` hook, in the settings flow (`password_changed`)
and after a recovery (`recovered`). The webhook gets 3 attempts within
about 3 seconds and is then dropped, so the reconcile job reads every
identity every 5 minutes and applies the same rules from
`credentials.password.updated_at`.

The rules, shared by both:

- **End the account's app sessions** (`sv++`): Kratos ends its own sessions
  in the hook, but not the app's.
- **End "awaiting setup"** once the person has chosen a password after
  their setup code was issued: an operating account's
  `setup_code_issued_at`, a doctor's rotation `DoctorInvite`. Not on
  `recovered` alone: a setup code's recovery fires when the code is
  redeemed, before the password is chosen in the settings flow that follows
  [verified-live, #222], and someone who closes the tab then still can't
  sign in.

Neither trusts the webhook's payload beyond the identity ID it names: the
identity is read back from Kratos, so a replayed call can at most end the
person's sessions again.

**The app's own writes aren't a password.** The app writes no password,
but `updated_at` also moves when it changes the email, the password's
identifier [verified-live, #222]: an admin correcting the address of
someone awaiting setup would otherwise end their setup, and a restore by
the reconcile job would sign people out. `write_email` makes every such
write. It reads the identity first and applies both rules to what it finds,
so the write can't hide a real change. Then it records where the write left
`updated_at` (`accounts.own_password_write_at`), and only a newer one
counts. A password chosen in the moment between those two reads is still
taken for the app's write. That window is a few milliseconds, and the only
cost is a sign-out or the end of "awaiting setup" being missed.

Until the caller commits, Kratos shows a moved `updated_at` that the
database doesn't explain yet. So `write_email` holds the account's row
(`SELECT … FOR UPDATE`) from before its first read to that commit, and the
reconcile job, when it finds a change, takes the row too: it waits for the
commit, then decides on fresh reads of both (`lock_account`). The webhook
takes no lock, because only Kratos's own flows fire it. A commit that fails
lets the row go before the old address is put back
(`accounts.login_email_change`). If a run is already waiting for the row,
it can take it in that moment and count the write as a password. That
needs a failed commit and a run's listing to fall within the same request.

A write can also seem to fail: Kratos takes the PATCH, but the answer is
lost (a timeout). On any failure but a conflict, the identity is read
again. If it has the new address, the write is recorded as the app's own,
together with whatever the first read found, in a commit of its own,
because the caller's commit is lost with the raise. Two cases are left
unrecorded:

- the read fails as well;
- the PATCH reaches Kratos only after that read.

Then the next reconcile run takes the write for a password: it ends the
person's sessions, and any "awaiting setup", which leaves them without a
working code until an admin issues a new one. The first case logs an
ERROR naming the account.
"""
from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Account
from . import auth_events
from .doctor_invites import mark_rotation_consumed
from .identity import IdentityConflict, IdentityError, IdentityProvider, IdentityRecord
from .sessions import revoke_sessions


_logger = logging.getLogger("haputele.kratos_events")

EVENTS = (auth_events.PASSWORD_CHANGED, auth_events.RECOVERED)


def account_for(db: Session, identity_id: uuid.UUID) -> Account | None:
    return db.scalar(select(Account).where(Account.kratos_identity_id == identity_id))


def lock_account(db: Session, username: str) -> Account | None:
    """Take the account's row until the transaction ends, waiting for any
    write of the app's to its identity to commit, and read it again. None
    if it's gone. Flushes first: the read replaces the account's attributes,
    and the session doesn't autoflush."""
    db.flush()
    return db.scalar(
        select(Account)
        .where(Account.username == username)
        .with_for_update(of=Account)
        .execution_options(populate_existing=True)
    )


def _chosen_at(account: Account, identity: IdentityRecord) -> datetime | None:
    """When someone last chose the identity's password, as far as Kratos
    tells: its `updated_at`, unless that's the app's own write or older."""
    changed = identity.password_changed_at
    own = account.own_password_write_at
    if changed is None or (own is not None and changed <= own):
        return None
    return changed


def unaccounted_change(account: Account, identity: IdentityRecord) -> datetime | None:
    """A password change the account's sessions haven't been ended for
    (D26): newer than its last revocation. None if there's none."""
    changed = _chosen_at(account, identity)
    revoked = account.sessions_revoked_at
    if changed is None or (revoked is not None and changed <= revoked):
        return None
    return changed


def end_setup_if_done(
    db: Session, account: Account, identity: IdentityRecord, *, actor: str,
) -> bool:
    """End "awaiting setup" if the identity's password was set after the
    account's setup code was issued. Returns whether it ended; the caller
    commits."""
    changed = _chosen_at(account, identity)
    if changed is None:
        return False
    ended = False
    if account.setup_code_issued_at is not None and changed > account.setup_code_issued_at:
        account.setup_code_issued_at = None
        account.setup_code_expires_at = None
        ended = True
    if account.role == "doctor" and mark_rotation_consumed(
        db, username=account.username, password_set_at=changed,
    ):
        ended = True
    if ended:
        auth_events.record(db, auth_events.SETUP_CODE_USED, account=account, actor=actor)
    return ended


def apply_password_change(
    db: Session, account: Account, identity: IdentityRecord, *, actor: str,
) -> tuple[bool, bool]:
    """Apply both rules to the identity as read: end the account's
    sessions for a password change not yet accounted for, and end
    "awaiting setup" if a password was chosen since the code. Returns
    (sessions ended, setup ended); the caller commits."""
    revoked = unaccounted_change(account, identity) is not None
    if revoked:
        revoke_sessions(account, reason=auth_events.PASSWORD_CHANGED, actor=actor)
    return revoked, end_setup_if_done(db, account, identity, actor=actor)


def note_own_write(idp: IdentityProvider, account: Account) -> None:
    """Record where the app's write to the identity just made left its
    password's `updated_at`, so that isn't taken for a password. Kratos
    answers a PATCH with the identity as it was before the write
    [verified-live, #222], so it's read back. If it can't be, the app's
    clock is used: the write is already done by then. Lands with the
    caller's commit."""
    identity_id = account.kratos_identity_id
    after: IdentityRecord | None = None
    if identity_id is not None:
        try:
            after = idp.get(identity_id)
        except IdentityError:
            _logger.warning("couldn't read identity %s back after writing it", identity_id)
    written = after.password_updated_at if after is not None else None
    account.own_password_write_at = written or datetime.now(timezone.utc)


@dataclass(frozen=True)
class EmailWrite:
    before: IdentityRecord | None
    """The identity as read just before the write."""
    sessions_ended: bool = False
    setup_ended: bool = False


def write_email(
    db: Session, idp: IdentityProvider, account: Account, email: str, *, actor: str,
) -> EmailWrite:
    """Set the account's identity's email in Kratos: the app's only write
    that moves the password's `updated_at`. The account's row is locked
    (and read again) until the caller's commit. Then the identity is read
    again, and both rules are applied to it (`actor` ends the sessions or
    the setup), so the write can't hide a password change made before it.
    Raises `IdentityConflict` if another identity has the email. The
    caller commits.
    """
    identity_id = account.kratos_identity_id
    assert identity_id is not None
    lock_account(db, account.username)
    before = idp.get(identity_id)
    found = (False, False)
    if before is not None:
        found = apply_password_change(db, account, before, actor=actor)
    try:
        idp.set_email(identity_id, email)
    except IdentityConflict:
        raise
    except IdentityError:
        _note_write_that_failed(db, idp, account, email, before, actor=actor)
        raise
    note_own_write(idp, account)
    return EmailWrite(before, *found)


def _note_write_that_failed(
    db: Session, idp: IdentityProvider, account: Account, email: str,
    before: IdentityRecord | None, *, actor: str,
) -> None:
    """`set_email` failed, but Kratos may have taken the write anyway. If the
    identity now has `email`, record the write as the app's own, together
    with what `before` showed, in a commit of its own: the caller's is lost
    with the raise. Otherwise leave it, logging if it can't be told."""
    username = account.username
    identity_id = account.kratos_identity_id
    assert identity_id is not None
    try:
        after = idp.get(identity_id)
    except IdentityError:
        _logger.error(
            "email write to identity %s of %s failed and it can't be read back: if Kratos "
            "took it, the next reconcile run takes it for a password, ending %s's sessions "
            "and any setup they're awaiting",
            identity_id, username, username,
        )
        return
    if after is None or after.email != email:
        return
    db.rollback()
    try:
        locked = lock_account(db, username)
        if locked is None:
            return
        if before is not None:
            apply_password_change(db, locked, before, actor=actor)
        locked.own_password_write_at = after.password_updated_at or datetime.now(timezone.utc)
        db.commit()
    except Exception:
        db.rollback()
        _logger.exception(
            "couldn't record the email write to identity %s of %s as the app's own",
            identity_id, username,
        )


Outcome = Literal["applied", "unknown_identity", "no_account"]


def handle(db: Session, idp: IdentityProvider, event: str, identity_id: uuid.UUID) -> Outcome:
    """Apply a Kratos webhook. Returns what happened, for the response and
    the log: `applied`, `unknown_identity` or `no_account`. Raises
    `IdentityUnavailable` if Kratos can't be asked, so Kratos retries.
    Commits.
    """
    identity = idp.get(identity_id)
    if identity is None:
        _logger.info("kratos %s for unknown identity %s: ignored", event, identity_id)
        return "unknown_identity"
    account = account_for(db, identity_id)
    if account is None:
        # A deleted or rejected account's identity, or one created moments
        # ago whose account isn't committed yet: nothing to sign out.
        _logger.info("kratos %s for identity %s with no account: ignored", event, identity_id)
        return "no_account"
    username = account.username
    revoke_sessions(account, reason=event, actor=auth_events.ACTOR_KRATOS)
    auth_events.record(db, event, account=account, actor=auth_events.ACTOR_KRATOS)
    setup_done = end_setup_if_done(db, account, identity, actor=auth_events.ACTOR_KRATOS)
    db.commit()
    _logger.info(
        "kratos %s: ended the sessions of %s%s",
        event, username, "; setup complete" if setup_done else "",
    )
    return "applied"
