"""First-run setup (plan §3.8, D29): the setup token names the sys-admin,
and Kratos signs them in like everyone else.

    unclaimed ──claim(token, settings, email)──▶ claimed ──first sign-in──▶ ready

- **unclaimed:** only `/setup/*` is open. The claim creates the sys-admin's
  password-less identity and account, saves the institute settings, and
  shows a setup code (never emailed, D25).
- **claimed:** `/auth/*` opens too, so the sys-admin can choose a password
  and sign in. The token still works, so a lost code or a mistyped email
  is fixed with `/setup/reissue`, not shell access.
- **ready:** the callback, signing the sys-admin in for the first time,
  sets `setup_completed_at` and consumes the token.

The app never signs anyone in here (D14 settled by D29), and never handles
a password (D28).
"""
from __future__ import annotations

import hashlib
import logging
import uuid
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Account, SetupToken, SystemConfig
from . import auth_events
from .identity import IdentityProvider
from .system_config import reload_system_config


_logger = logging.getLogger("haputele.first_run")

SYSADMIN_ROLE = "sys-admin"
# Operator convenience: the bootstrap script writes the token here as well
# as to the log. Only its hash is in the database.
SETUP_TOKEN_FILE = Path("/data/setup-token")


class EmailHeld(Exception):
    """Another account's identity signs in with this email."""


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def token_is_live(db: Session, token: str) -> bool:
    """The token matches one the bootstrap script issued and nobody has
    consumed. A token lasts until the sys-admin's first sign-in."""
    if not token:
        return False
    row = db.scalar(
        select(SetupToken).where(
            SetupToken.token_hash == token_hash(token), SetupToken.consumed_at.is_(None),
        )
    )
    return row is not None


def sysadmins(db: Session) -> list[Account]:
    return list(db.scalars(
        select(Account).where(Account.role == SYSADMIN_ROLE).order_by(Account.username)
    ))


def clear_leftover_identity(
    db: Session, idp: IdentityProvider, email: str, *, keep: uuid.UUID | None = None,
) -> None:
    """Make room in Kratos for `email`.

    Registration is off, so only the backend creates identities. One with
    this email that no account holds is left over from a claim that failed
    part way: its sessions end and it's deleted, which takes any setup code
    it was given with it. Deleting rather than adopting it is how a reset
    works too (#220): Kratos can't revoke a code.

    Raises `EmailHeld` if an account holds it, unless it's `keep`.
    """
    found = idp.find_by_email(email)
    if found is None or found.id == keep:
        return
    holder = db.scalar(select(Account.username).where(Account.kratos_identity_id == found.id))
    if holder is not None:
        raise EmailHeld(email)
    _logger.warning("deleting leftover identity %s that holds the sys-admin's email", found.id)
    idp.revoke_sessions(found.id)
    idp.delete(found.id)


def complete_on_sign_in(db: Session, account: Account, session_version: int) -> bool:
    """End first-run setup if this is the sys-admin signing in while the
    system is claimed: `setup_completed_at` is set and the token consumed,
    in the caller's transaction. True if it did; call `after_completion`
    once that commits.

    `session_version` is the one the new session was minted with. A
    re-issue that ran meanwhile (`POST /setup/reissue`) holds the row lock
    until it has ended the sys-admin's sessions; if it has, this sign-in
    is already void and setup stays claimed.
    """
    if account.role != SYSADMIN_ROLE:
        return False
    cfg = db.get(SystemConfig, 1, with_for_update=True, populate_existing=True)
    if cfg is None or cfg.initialized_at is None or cfg.setup_completed_at is not None:
        return False
    current = db.scalar(select(Account.session_version).where(Account.username == account.username))
    if current != session_version:
        _logger.warning("sys-admin %s was reset during their sign-in; setup stays claimed", account.username)
        return False
    now = datetime.now(timezone.utc)
    cfg.setup_completed_at = now
    cfg.updated_at = now
    for token in db.scalars(select(SetupToken).where(SetupToken.consumed_at.is_(None))):
        token.consumed_at = now
    auth_events.record(db, auth_events.SETUP_COMPLETED, account=account, actor=account.username)
    return True


def after_completion(db: Session) -> None:
    """After setup completes: open the gate in this process and remove the
    token file. The token's hash is already consumed, so the file is only
    tidiness."""
    reload_system_config(db)
    try:
        SETUP_TOKEN_FILE.unlink(missing_ok=True)
    except OSError:
        _logger.warning("couldn't remove %s", SETUP_TOKEN_FILE, exc_info=True)
