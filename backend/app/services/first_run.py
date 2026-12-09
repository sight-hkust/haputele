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
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from ..database import engine
from ..models import Account, SetupToken, SystemConfig
from . import auth_events
from .identity import IdentityProvider
from .system_config import get_system_config, reload_system_config


_logger = logging.getLogger("haputele.first_run")

SYSADMIN_ROLE = "sys-admin"
# Operator convenience: the bootstrap script writes the token here as well
# as to the log. Only its hash is in the database.
SETUP_TOKEN_FILE = Path("/data/setup-token")

# Postgres advisory lock: one change to the sys-admin's identity at a time
# (the claim, a re-issue, the emergency command), and setup completes only
# between them. A row lock wouldn't do: a reset commits part way, which
# would release it while the old identity can still sign in.
SETUP_LOCK_KEY = 223_000_001


class EmailHeld(Exception):
    """Another account's identity signs in with this email."""


class LeftoverTooNew(EmailHeld):
    """No account holds the identity with this email yet, but it's too new
    to call left over: a request may be about to commit one."""


class SignInVoided(Exception):
    """The sys-admin was reset (a re-issue, or the emergency command) while
    they were signing in: the session this sign-in minted is already void."""


@contextmanager
def setup_lock() -> Iterator[None]:
    """Hold the setup lock for the block, across its commits: on its own
    connection, at session level. Waits for a holder to finish."""
    with engine.connect() as lock:
        lock.execute(text("SELECT pg_advisory_lock(:k)"), {"k": SETUP_LOCK_KEY})
        try:
            yield
        finally:
            try:
                lock.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": SETUP_LOCK_KEY})
            except Exception:
                # Closing the connection releases the lock; don't pool it.
                lock.invalidate()
                raise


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
    db: Session,
    idp: IdentityProvider,
    email: str,
    *,
    keep: uuid.UUID | None = None,
    min_age: timedelta | None = None,
) -> None:
    """Make room in Kratos for `email`.

    Registration is off, so only the backend creates identities. One with
    this email that no account holds is left over from a claim or reset
    that failed part way: its sessions end and it's deleted, which takes
    any setup code it was given with it. Deleting rather than adopting it
    is how a reset works too (#220): Kratos can't revoke a code.

    "No account holds it" means left over only while nothing else can be
    creating identities: before setup completes, when the gate and the
    setup lock leave only the caller. After, pass `min_age` (reconcile's
    orphan grace): an account create commits after its identity, so a
    younger one may be about to be held.

    Raises `EmailHeld` if an account holds it, unless it's `keep`, and
    `LeftoverTooNew` if it's younger than `min_age`.
    """
    found = idp.find_by_email(email)
    if found is None or found.id == keep:
        return
    holder = db.scalar(select(Account.username).where(Account.kratos_identity_id == found.id))
    if holder is not None:
        raise EmailHeld(email)
    if min_age is not None and (
        found.created_at is None or datetime.now(timezone.utc) - found.created_at < min_age
    ):
        raise LeftoverTooNew(email)
    _logger.warning("deleting leftover identity %s that holds the sys-admin's email", found.id)
    idp.revoke_sessions(found.id)
    idp.delete(found.id)


def complete_on_sign_in(
    db: Session, account: Account, *, subject: str, session_version: int,
) -> bool:
    """End first-run setup if this is the sys-admin signing in while the
    system is claimed: `setup_completed_at` is set and the token consumed,
    in the caller's transaction. True if it did; call `after_completion`
    once that commits.

    It waits for the setup lock (until the transaction ends), so it runs
    before or after a re-issue, never during one. After one, the account
    has a new identity and a new `session_version`, so this sign-in,
    through the old identity with the old version (`subject`,
    `session_version`), raises `SignInVoided` and setup stays claimed.

    Also True, changing nothing, if setup is complete in the database but
    not in this process (an earlier `after_completion` failed), so the
    caller reloads it.
    """
    if account.role != SYSADMIN_ROLE or get_system_config().state == "ready":
        return False
    db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": SETUP_LOCK_KEY})
    cfg = db.get(SystemConfig, 1, populate_existing=True)
    if cfg is None or cfg.initialized_at is None:
        return False
    if cfg.setup_completed_at is not None:
        return True
    current = db.execute(
        select(Account.session_version, Account.kratos_identity_id)
        .where(Account.username == account.username)
    ).one()
    if current.session_version != session_version or str(current.kratos_identity_id) != subject:
        raise SignInVoided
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
