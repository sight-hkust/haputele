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
"""
from __future__ import annotations

import logging
import uuid
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Account
from . import auth_events
from .doctor_invites import mark_rotation_consumed
from .identity import IdentityProvider, IdentityRecord
from .sessions import revoke_sessions


_logger = logging.getLogger("haputele.kratos_events")

EVENTS = (auth_events.PASSWORD_CHANGED, auth_events.RECOVERED)


def account_for(db: Session, identity_id: uuid.UUID) -> Account | None:
    return db.scalar(select(Account).where(Account.kratos_identity_id == identity_id))


def end_setup_if_done(
    db: Session, account: Account, identity: IdentityRecord, *, actor: str,
) -> bool:
    """End "awaiting setup" if the identity's password was set after the
    account's setup code was issued. Returns whether it ended; the caller
    commits."""
    changed = identity.password_changed_at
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
