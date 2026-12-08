"""Ending an account's sessions.

A session is a JWT carrying the account's `session_version` as `sv`, and
`deps.current_user` rejects any token whose `sv` no longer matches. Bumping
the column therefore ends every session minted before the bump, on the
account's next request.

Call `revoke_sessions` wherever access is withdrawn: a password set by
someone else or through a reset link, an account disabled, a doctor
rejected or deactivated. The bump lands with the caller's commit, so it
can't outlive a rolled-back change.
"""
from sqlalchemy.orm import Session

from ..models import Account


def revoke_sessions(account: Account) -> None:
    # A SQL expression, not a Python increment: two concurrent bumps both
    # land instead of racing to write the same value.
    account.session_version = Account.session_version + 1


def revoke_sessions_of(db: Session, username: str) -> None:
    """`revoke_sessions` by username. Does nothing if the account is gone,
    since a deleted account has no sessions left to end."""
    account = db.get(Account, username)
    if account is not None:
        revoke_sessions(account)
