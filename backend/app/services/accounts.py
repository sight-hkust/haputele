"""Login emails and derived usernames for every account (plan §3.2, D22, D23).

Every path that creates an account goes through `add_account`, and every
email check through `email_in_use`, so the rules are stated once.

Each account has a Kratos identity holding its password (#220). There's no
transaction spanning Kratos and the database, so the helpers here fix the
order (plan §3.4): a create makes the identity first and deletes it if the
commit fails (`new_identity`); an email change writes Kratos first and puts
the old address back if the commit fails (`login_email_change`); and an
action that takes access away commits first and then tells Kratos
(`after_commit`), so a Kratos failure leaves the person more locked out,
never less.

A username is no longer chosen: it is derived from the email once, at
creation, and never changes. It stays the key of `accounts` and of the
foreign keys that reference it (plan §7.3), and it appears in URL paths and
audit trails. The email is the login identifier, and can change.
"""
from __future__ import annotations

import logging
import re
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..models import Account, Doctor
from .identity import IdentityConflict, IdentityError, IdentityProvider
from .sessions import note_own_password_write


_logger = logging.getLogger("haputele.accounts")


# Never derived: they read as roles or system names in audit trails, in
# LiveKit identities and in URL paths.
RESERVED_USERNAMES = frozenset({
    "admin", "administrator", "api", "doctor", "healthworker", "me",
    "root", "setup", "support", "sys-admin", "sysadmin", "system",
})

_NOT_ALLOWED = re.compile(r"[^a-z0-9._-]+")
# Deriving reads the taken names first, so a retry only happens when another
# request inserts the same name in between.
_MAX_ATTEMPTS = 5

# The unique indexes a duplicate login email trips: 0020's on accounts and
# 0014's on live doctors.
_EMAIL_INDEXES = frozenset({"accounts_email_key", "doctor_one_live_email_idx"})


class EmailTaken(Exception):
    """Another account, or a live doctor, already uses this email.

    Routers map it to their own error: 422 `email_taken` for operating
    accounts, 409 `email_already_used` on the doctor paths, whose copy
    predates this module."""


class EmailRequired(Exception):
    """The account has no login email, so it can't have an identity."""


def username_base(email: str) -> str:
    """The email's local part, lowercased and reduced to `[a-z0-9._-]`."""
    local = email.rpartition("@")[0].lower()
    return _NOT_ALLOWED.sub("", local).strip("._-")[:64] or "user"


def derive_username(db: Session, email: str) -> str:
    """A free username for `email`: its base, or the base with `-2`, `-3`…

    A reserved base starts at `-2`, so `admin@clinic.lk` becomes `admin-2`.
    Tombstoned accounts keep their username, so it is never reused.
    """
    base = username_base(email)
    taken = set(
        db.scalars(
            select(Account.username).where(
                or_(Account.username == base, Account.username.like(f"{base}-%"))
            )
        )
    )
    if base not in taken and base not in RESERVED_USERNAMES:
        return base
    n = 2
    while f"{base}-{n}" in taken:
        n += 1
    return f"{base}-{n}"


def email_in_use(db: Session, email: str, *, username: str | None = None) -> bool:
    """Whether another account, or a live doctor, already uses `email`.

    `username` is the account being edited, which doesn't count against
    itself. Live doctors are checked as well as `accounts.email` because
    doctors created before 0020 have no `accounts.email`; rejected doctors
    are tombstones and free their address for a reapply.
    """
    accounts = select(Account.username).where(Account.email == email)
    doctors = select(Doctor.doctor_id).where(
        func.lower(Doctor.email) == email, Doctor.rejected_at.is_(None)
    )
    if username is not None:
        accounts = accounts.where(Account.username != username)
        doctors = doctors.where(Doctor.username != username)
    return (
        db.scalar(accounts.limit(1)) is not None
        or db.scalar(doctors.limit(1)) is not None
    )


def _constraint(exc: IntegrityError) -> str | None:
    diag = getattr(exc.orig, "diag", None)
    return getattr(diag, "constraint_name", None)


def add_account(
    db: Session,
    *,
    email: str,
    role: str,
    kratos_identity_id: uuid.UUID | None = None,
    password_hash: str | None = None,
    full_name: str | None = None,
    contact: str | None = None,
) -> Account:
    """Insert an account with a username derived from `email`, and flush it.

    New accounts pass the identity from `new_identity` and no password
    hash; only the first-run setup still sets a local password (until
    #223).

    Each attempt runs in a savepoint, so losing a race for the username
    retries with the next suffix instead of failing the request, and the
    caller's transaction survives. Raises `EmailTaken` if another account
    holds `email`. The caller commits.
    """
    for _ in range(_MAX_ATTEMPTS):
        account = Account(
            username=derive_username(db, email),
            email=email,
            role=role,
            password=password_hash,
            kratos_identity_id=kratos_identity_id,
            full_name=full_name,
            contact=contact,
        )
        try:
            with db.begin_nested():
                db.add(account)
        except IntegrityError as exc:
            if _constraint(exc) in _EMAIL_INDEXES:
                raise EmailTaken from exc
            if _constraint(exc) == "accounts_pkey":
                continue
            raise
        return account
    raise RuntimeError(f"no free username for {email!r} after {_MAX_ATTEMPTS} attempts")


def change_email(db: Session, account: Account, email: str) -> None:
    """Change an account's login email, and a live doctor's copy with it (D22).

    Raises `EmailTaken`. The caller commits, through `commit`.
    """
    if email == account.email:
        return
    if email_in_use(db, email, username=account.username):
        raise EmailTaken
    account.email = email
    if account.role == "doctor":
        doctor = db.scalar(select(Doctor).where(Doctor.username == account.username))
        if doctor is not None and doctor.rejected_at is None:
            doctor.email = email


def commit(db: Session) -> None:
    """Commit, turning a race lost on an email index into `EmailTaken`."""
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if _constraint(exc) in _EMAIL_INDEXES:
            raise EmailTaken from exc
        raise


@contextmanager
def new_identity(
    idp: IdentityProvider, email: str, *, active: bool = True,
) -> Iterator[uuid.UUID]:
    """Create a password-less identity for `email`, for the block to commit.

    If the block raises, the identity is deleted again, so a failed create
    leaves nothing behind in Kratos. Raises `EmailTaken` if Kratos already
    has an identity with this email, and `IdentityUnavailable` if it can't
    be reached.
    """
    try:
        identity_id = idp.create(email, active=active)
    except IdentityConflict as exc:
        raise EmailTaken from exc
    try:
        yield identity_id
    except BaseException:
        try:
            idp.delete(identity_id)
        except IdentityError:
            _logger.exception(
                "orphan identity %s for %r: the create failed and so did its cleanup",
                identity_id, email,
            )
        raise


def ensure_identity(
    db: Session, idp: IdentityProvider, account: Account, *, active: bool = True,
) -> uuid.UUID:
    """The account's identity, created and committed first if it has none.

    Accounts created before #220 have no identity, and a reset leaves the
    account without one until it creates the replacement. Issuing a setup
    code is how they get one. `active` is the state a new identity starts in.
    """
    if account.kratos_identity_id is not None:
        return account.kratos_identity_id
    if not account.email:
        raise EmailRequired
    with new_identity(idp, account.email, active=active) as identity_id:
        account.kratos_identity_id = identity_id
        commit(db)
    return identity_id


@contextmanager
def login_email_change(
    db: Session, idp: IdentityProvider, account: Account, email: str,
) -> Iterator[None]:
    """Change the login email in Kratos and in the app; the block commits.

    Kratos first, so a taken address fails before anything changes here.
    If the block raises, the identity gets its old address back. Raises
    `EmailTaken`.
    """
    if email == account.email:
        yield
        return
    old = account.email
    change_email(db, account, email)
    identity_id = account.kratos_identity_id
    if identity_id is not None:
        # The email is the password's identifier, so the change moves
        # credentials.password.updated_at [verified-live, #222]: read it
        # first, so the reconcile job (#222) can tell this from a password
        # change (sessions.note_own_password_write).
        before = idp.get(identity_id)
        try:
            idp.set_email(identity_id, email)
        except IdentityConflict as exc:
            raise EmailTaken from exc
        note_own_password_write(account, before.password_changed_at if before else None)
    try:
        yield
    except BaseException:
        if identity_id is not None and old is not None:
            try:
                idp.set_email(identity_id, old)
            except IdentityError:
                _logger.exception(
                    "identity %s kept %r although the app rolled back to %r",
                    identity_id, email, old,
                )
        raise


def after_commit(what: str, action: Callable[[], None]) -> bool:
    """Run a Kratos write that follows a committed revocation; log a failure.

    The app has already taken the access away, so a failure here leaves
    the person more locked out, never less, and the reconcile job (#222)
    converges Kratos later. Returns whether it worked.
    """
    try:
        action()
    except IdentityError:
        _logger.exception("identity write failed after commit: %s", what)
        return False
    return True
