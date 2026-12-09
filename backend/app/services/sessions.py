"""Ending an account's sessions.

A session is a JWT carrying the account's `session_version` as `sv`, and
`deps.current_user` rejects any token whose `sv` no longer matches. Bumping
the column therefore ends every session minted before the bump, on the
account's next request.

Call `revoke_sessions` wherever access is withdrawn: a password set by
someone else or through a reset link, an account disabled, a doctor
rejected or deactivated, and Kratos reporting a password change or a
recovery. The bump lands with the caller's commit, so it can't outlive a
rolled-back change, and so does its `auth_events` row (reason and actor,
plan §8.7).

Each bump also stamps `sessions_revoked_at`. The reconcile job compares it
with Kratos's `credentials.password.updated_at` and bumps again if a
password changed later without the webhook reaching the app (D26).
"""
from datetime import datetime, timezone

from sqlalchemy.orm import Session, object_session

from ..models import Account
from . import auth_events


def revoke_sessions(
    account: Account, *, reason: str | None = None, actor: str | None = None,
) -> None:
    """End every session of `account` from its next request on.

    `reason` says why, in a word (`account_disabled`, `password_changed`…);
    `actor` is who did it: a username, or `kratos`, `reconcile` or `cli`.
    """
    # A SQL expression, not a Python increment: two concurrent bumps both
    # land instead of racing to write the same value.
    account.session_version = Account.session_version + 1
    account.sessions_revoked_at = datetime.now(timezone.utc)
    db = object_session(account)
    if db is not None:
        auth_events.record(
            db, auth_events.SESSIONS_REVOKED, account=account, actor=actor, reason=reason,
        )


def revoke_sessions_of(
    db: Session, username: str, *, reason: str | None = None, actor: str | None = None,
) -> None:
    """`revoke_sessions` by username. Does nothing if the account is gone,
    since a deleted account has no sessions left to end."""
    account = db.get(Account, username)
    if account is not None:
        revoke_sessions(account, reason=reason, actor=actor)


def note_own_password_write(account: Account, unaccounted_since: datetime | None = None) -> None:
    """The app itself just made Kratos move the identity's
    `credentials.password.updated_at`: an email change, since the email is
    the password's identifier [verified-live, #222]. (The app writes no
    password: a reset replaces the identity, #220.) Mark the move accounted
    for, so the reconcile job doesn't take it for the person changing their
    password and end their sessions.

    `unaccounted_since` is the identity's `password_changed_at` from before
    the write. If that was already newer than `sessions_revoked_at`, a real
    change is still unaccounted for (its webhook was lost): leave the stamp
    alone, and reconcile ends the sessions as it should (D26). Lands with
    the caller's commit.
    """
    revoked = account.sessions_revoked_at
    if unaccounted_since is not None and (revoked is None or unaccounted_since > revoked):
        return
    account.sessions_revoked_at = datetime.now(timezone.utc)
