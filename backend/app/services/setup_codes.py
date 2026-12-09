"""Setup codes: how a person gets access (plan §3.3, D25, D28).

A setup code is a Kratos admin recovery code. The person enters it on the
frontend's `/recovery?flow=…` page and then chooses a password in Kratos;
the backend never sees the password. Every path that used to take a
password from an admin issues one of these instead.

The code is either shown to the admin once, to hand over in person, or
emailed. It's never emailed for admin accounts (D25) or to a placeholder
address (§3.2), and when sending isn't possible or fails it's shown, so
it's never lost. The app keeps no copy.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import settings
from ..models import Account, Doctor
from ..schemas import SetupCodeOut
from . import auth_events
from .accounts import EmailRequired, commit, ensure_identity
from .credentials import is_placeholder_email
from .email import is_configured as email_configured, send_templated
from .identity import IdentityProvider, SetupCode
from .sessions import revoke_sessions


_logger = logging.getLogger("haputele.setup_codes")

# Accounts whose codes are handed over in person, never emailed (D25).
IN_PERSON_ROLES = frozenset({"admin", "sys-admin"})


def ttl() -> timedelta:
    return timedelta(hours=settings.SETUP_CODE_TTL_HOURS)


def issue(
    db: Session, idp: IdentityProvider, account: Account, *, actor: str | None = None,
) -> SetupCode:
    """A setup code for `account`, which then shows "awaiting setup".

    Creates the account's identity first if it has none. Doctors track
    "awaiting setup" with their `DoctorInvite` rows instead
    (services/doctor_invites.issue_rotation). It ends when the person
    chooses a password, as the Kratos webhook or the reconcile job reports
    (services/kratos_events.py). `actor` is who asked for the code, for the
    audit trail. Commits.
    """
    identity_id = ensure_identity(db, idp, account)
    code = idp.issue_setup_code(identity_id, ttl())
    if account.role != "doctor":
        account.setup_code_issued_at = datetime.now(timezone.utc)
        account.setup_code_expires_at = code.expires_at
    auth_events.record(
        db, auth_events.SETUP_CODE_ISSUED, account=account, actor=actor,
        detail={"expires_at": code.expires_at.isoformat()},
    )
    commit(db)
    return code


def reset_credentials(
    db: Session, idp: IdentityProvider, account: Account, *, actor: str | None = None,
) -> None:
    """End everything that lets this person in, before a new setup code (§3.3).

    Kratos can't revoke a recovery code it has issued, and an earlier code
    still works after a later one has been used [verified-live]. So the
    identity is replaced: its sessions end, it is deleted, which takes its
    password and every outstanding code with it, and a new password-less
    identity with the same email takes its place.

    The app's sessions end first, with the commit, so a Kratos failure part
    way leaves the person signed out. The account then holds no identity
    until the replacement is committed; the caller's retry creates it. The
    replacement starts inactive if the account is disabled or its doctor
    deactivated, as the old identity was. Follow with `issue`. `actor` is
    who asked, for the audit trail (§8.7).

    Raises `EmailRequired` before changing anything if the account has no
    login email (a row from before 0020): the replacement needs one.
    """
    if not account.email:
        raise EmailRequired
    revoke_sessions(account, reason=auth_events.PASSWORD_RESET, actor=actor)
    auth_events.record(db, auth_events.PASSWORD_RESET, account=account, actor=actor)
    # An account from before #220 may still have a local password, which
    # the local login (until #224) would go on accepting.
    account.password = None
    commit(db)
    old = account.kratos_identity_id
    if old is not None:
        idp.revoke_sessions(old)  # Kratos's, and Hydra's login sessions
        idp.delete(old)
        account.kratos_identity_id = None
        commit(db)
    ensure_identity(db, idp, account, active=_may_sign_in(db, account))


def _may_sign_in(db: Session, account: Account) -> bool:
    """The state the account's identity should be in: inactive while the
    account is disabled or its doctor deactivated. A doctor awaiting
    approval stays active, so they can choose a password (§3.3)."""
    if account.disabled_at is not None:
        return False
    doctor = db.scalar(select(Doctor).where(Doctor.username == account.username))
    return doctor is None or doctor.active


def can_email(role: str, address: str | None) -> bool:
    """Whether a code for this account may go out by email at all."""
    return (
        bool(address)
        and role not in IN_PERSON_ROLES
        and not is_placeholder_email(address or "")
        and email_configured()
        and bool(settings.FRONTEND_BASE_URL)
    )


def link(code: SetupCode) -> str:
    """The absolute link for an email. Needs FRONTEND_BASE_URL."""
    return f"{settings.FRONTEND_BASE_URL}{code.path}"


def shown(code: SetupCode) -> SetupCodeOut:
    return SetupCodeOut(
        delivery="shown", code=code.code, link=code.path, expiresAt=code.expires_at,
    )


def expires_hours(code: SetupCode) -> int:
    remaining = code.expires_at - datetime.now(timezone.utc)
    return max(1, round(remaining.total_seconds() / 3600))


def deliver(
    db: Session,
    code: SetupCode,
    *,
    role: str,
    to: str | None,
    want_email: bool,
    template: str,
    subject: str,
    context: dict,
    tags: dict[str, str],
) -> SetupCodeOut:
    """Email the code if asked and allowed, otherwise show it.

    `template` gets `code`, `link` and `expires_hours` on top of `context`.
    A failed or suppressed send falls back to showing the code.
    """
    if not (want_email and to and can_email(role, to)):
        return shown(code)
    try:
        msg_id = send_templated(
            db,
            to=to,
            subject=subject,
            template=template,
            context={
                **context,
                "code": code.code,
                "link": link(code),
                "expires_hours": expires_hours(code),
            },
            tags=tags,
        )
    except Exception:
        _logger.exception("setup code email failed; showing the code instead: %s", tags)
        return shown(code)
    if msg_id is None:
        # Every recipient was suppressed: nothing went out.
        return shown(code)
    return SetupCodeOut(delivery="emailed", emailedTo=to, expiresAt=code.expires_at)
