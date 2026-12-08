"""Login emails and derived usernames for every account (plan §3.2, D22, D23).

Every path that creates an account goes through `add_account`, and every
email check through `email_in_use`, so the rules are stated once. Phase 2b
(#220) adds the Kratos identity writes here.

A username is no longer chosen: it is derived from the email once, at
creation, and never changes. It stays the key of `accounts` and of the
foreign keys that reference it (plan §7.3), and it appears in URL paths and
audit trails. The email is the login identifier, and can change.
"""
from __future__ import annotations

import re

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..models import Account, Doctor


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
    password_hash: str,
    full_name: str | None = None,
    contact: str | None = None,
) -> Account:
    """Insert an account with a username derived from `email`, and flush it.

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
