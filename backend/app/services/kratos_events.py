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
from .identity import IdentityError, IdentityProvider, IdentityRecord
from .sessions import revoke_sessions


_logger = logging.getLogger("haputele.kratos_events")

EVENTS = (auth_events.PASSWORD_CHANGED, auth_events.RECOVERED)


def account_for(db: Session, identity_id: uuid.UUID) -> Account | None:
    return db.scalar(select(Account).where(Account.kratos_identity_id == identity_id))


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
    that moves the password's `updated_at`. First the identity is read
    again, and both rules are applied to it (`actor` ends the sessions or
    the setup), so the write can't hide a password change made before it.
    Raises `IdentityConflict` if another identity has the email. The
    caller commits.
    """
    identity_id = account.kratos_identity_id
    assert identity_id is not None
    before = idp.get(identity_id)
    found = (False, False)
    if before is not None:
        found = apply_password_change(db, account, before, actor=actor)
    idp.set_email(identity_id, email)
    note_own_write(idp, account)
    return EmailWrite(before, *found)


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
