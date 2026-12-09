"""Issue, consume, and re-issue doctor onboarding tokens.

Two invite shapes share this table:

  rotation: doctor_id is set and the Doctor row already exists. The row
            records a setup code (a Kratos recovery code, D28) issued so
            the doctor can choose a password on /recovery; its token_hash
            is sha256("kratos-flow:" + flow id), so no raw token matches
            it. While it's live the doctor shows "awaiting setup"; the
            Kratos webhook (#222) marks it consumed. email is also set
            (copied from the doctor row) so the same "you can't
            double-invite the same address" guard works.

  new:      doctor_id is NULL until the invite is consumed. The admin
            captured only the email (+ optional family_name greeting
            hint). On consume() we create the Account + Doctor row with
            approved_at NULL, link the invite to the new doctor_id, and
            mark consumed. The Doctor row appears in the admin's "awaiting
            approval" queue rather than being immediately usable.

Token format: `secrets.token_urlsafe(32)` → ~43 chars of URL-safe base64.
We store sha256-hex of the raw token; the raw value goes out exactly
once in the invite email and is never persisted server-side. This is the
same pattern as setup_tokens (see alembic 0006).

Liveness: a row is "live" iff `consumed_at IS NULL AND expires_at > NOW()`.
Re-issuing supersedes any earlier live invite for the same target (same
doctor_id for rotation, same email for new) by stamping consumed_at —
keeps audit trail intact while ensuring that a leaked older link can't
be used after rotation.
"""
from __future__ import annotations

import hashlib
import logging
import secrets
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import settings
from ..errors import conflict, not_found, unprocessable
from ..models import Account, Doctor, DoctorInvite
from . import setup_codes
from .accounts import EmailTaken, add_account, commit, email_in_use, new_identity
from .identity import IdentityError, IdentityProvider, SetupCode
from .storage import object_key, put_bytes


_logger = logging.getLogger("haputele.doctor_invites")


def _sniff_stamp(data: bytes) -> tuple[str, str]:
    """(mime, ext) from magic bytes — PNG/JPEG only, mirrors the helper
    in routers/doctors.py. Inline to avoid services→routers import."""
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg", "jpg"
    return "image/png", "png"


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _flow_hash(flow_id: str) -> str:
    return _hash(f"kratos-flow:{flow_id}")


def issue_rotation(
    db: Session, idp: IdentityProvider, *, doctor_id: int, replace_identity: bool = True,
    actor: str | None = None,
) -> tuple[DoctorInvite, SetupCode]:
    """A setup code for an existing doctor, recorded as a rotation invite.

    Every new code ends the doctor's earlier ones, and with them their
    password and sessions: Kratos can't revoke a code it has issued, so the
    identity is replaced (`setup_codes.reset_credentials`). A reissue is
    offered only while the doctor is awaiting setup, so normally there's no
    password to lose. Any earlier live invite for this doctor is revoked so
    only the newest shows. `actor` is the admin, for the audit trail.
    Commits.

    `replace_identity=False` is for the doctor's first code, when the
    identity was created moments ago and has issued none yet.
    """
    doctor = db.get(Doctor, doctor_id)
    if doctor is None:
        raise not_found("doctor_not_found")
    account = db.get(Account, doctor.username)
    if account is None or doctor.rejected_at is not None:
        # A rejected doctor's tombstone has no login to set up.
        raise conflict("doctor_rejected")

    if replace_identity:
        setup_codes.reset_credentials(db, idp, account, actor=actor)
    code = setup_codes.issue(db, idp, account, actor=actor)

    now = datetime.now(timezone.utc)
    _revoke_live_invites(db, doctor_id=doctor_id, email=doctor.email, now=now)
    invite = DoctorInvite(
        doctor_id=doctor_id,
        email=doctor.email,
        family_name=doctor.family_name,
        token_hash=_flow_hash(code.flow_id),
        expires_at=code.expires_at,
    )
    db.add(invite)
    db.commit()
    db.refresh(invite)
    return invite, code


def mark_rotation_consumed(db: Session, *, username: str, password_set_at: datetime) -> int:
    """The doctor chose a password at `password_set_at`: every rotation
    invite issued before it and still live then is used up, so the doctor
    no longer shows "awaiting setup". Called by the Kratos webhook and the
    reconcile job (services/kratos_events.py), which read the moment from
    Kratos. Returns how many invites it marked; the caller commits.
    """
    doctor_id = db.scalar(select(Doctor.doctor_id).where(Doctor.username == username))
    if doctor_id is None:
        return 0
    rows = db.scalars(
        select(DoctorInvite).where(
            DoctorInvite.doctor_id == doctor_id,
            DoctorInvite.consumed_at.is_(None),
            DoctorInvite.created_at < password_set_at,
            DoctorInvite.expires_at > password_set_at,
        )
    ).all()
    for row in rows:
        row.consumed_at = password_set_at
    return len(rows)


def issue_new_doctor(
    db: Session, *, email: str, family_name: str | None = None,
) -> tuple[DoctorInvite, str]:
    """New mode: mint an invite for a doctor who doesn't have a row yet.

    Refuses (409 `email_already_used`) if the email is already another
    account's login email or linked to a *live* (non-rejected) Doctor row,
    OR has another live unconsumed new-doctor invite. The second check is the cheap way to prevent two
    admins from inviting the same address twice in parallel; we revoke
    prior live invites for the same email on the happy path below.

    Rejected doctors are tombstones — they keep the row for audit but no
    longer claim the email, so a rejected doctor can be re-invited and
    reapply with the same address. The compare is case-insensitive so the
    legacy mixed-case create path can't slip a duplicate past us.
    """
    normalised = email.strip().lower()

    # Already an account's login email, or a live doctor's. Rejected rows
    # don't count.
    if email_in_use(db, normalised):
        raise conflict("email_already_used")

    now = datetime.now(timezone.utc)
    # Revoke any still-live invites for this email (whether rotation or
    # new) before issuing fresh. Operators sometimes click "resend" twice
    # quickly; the old link should stop working.
    _revoke_live_invites(db, doctor_id=None, email=normalised, now=now)

    raw = secrets.token_urlsafe(32)
    ttl = timedelta(hours=settings.DOCTOR_INVITE_TTL_HOURS)
    invite = DoctorInvite(
        doctor_id=None,
        email=normalised,
        family_name=family_name.strip() if family_name else None,
        token_hash=_hash(raw),
        expires_at=now + ttl,
    )
    db.add(invite)
    db.commit()
    db.refresh(invite)
    return invite, raw


def _revoke_live_invites(
    db: Session, *, doctor_id: int | None, email: str, now: datetime,
) -> None:
    """Mark every still-live invite that matches this target as consumed.

    Matches by doctor_id when provided AND by email — keeps either side
    of the (rotation, new) dichotomy from leaking links across the
    boundary if an operator switches modes for the same address.
    """
    stmt = select(DoctorInvite).where(
        DoctorInvite.consumed_at.is_(None),
        DoctorInvite.expires_at > now,
    )
    if doctor_id is not None:
        stmt = stmt.where(
            (DoctorInvite.doctor_id == doctor_id) | (DoctorInvite.email == email)
        )
    else:
        stmt = stmt.where(DoctorInvite.email == email)
    for row in db.scalars(stmt).all():
        row.consumed_at = now


def list_open(db: Session) -> list[DoctorInvite]:
    """Open email-only invites: doctor-less and unconsumed, newest first.

    These are the `issue_new_doctor` invites whose doctor hasn't completed
    onboarding yet. Includes expired-but-unconsumed rows so the admin can
    still see and resend a lapsed invite (the caller tags each row's
    live/expired status). Once consumed — a Doctor row is created and the
    invite linked to it — the row drops out, and the doctor instead shows
    in the regular doctor list as awaiting_approval.
    """
    return list(
        db.scalars(
            select(DoctorInvite)
            .where(
                DoctorInvite.doctor_id.is_(None),
                DoctorInvite.consumed_at.is_(None),
            )
            .order_by(DoctorInvite.created_at.desc(), DoctorInvite.id.desc())
        ).all()
    )


def count_open(db: Session) -> int:
    """Count of open invites — drives the admin queue's 'Invited' badge."""
    return db.scalar(
        select(func.count())
        .select_from(DoctorInvite)
        .where(
            DoctorInvite.doctor_id.is_(None),
            DoctorInvite.consumed_at.is_(None),
        )
    ) or 0


def _get_open_invite(db: Session, *, invite_id: int) -> DoctorInvite:
    """Load an open (doctor-less, unconsumed) invite by id, or 404.

    A consumed or doctor-linked row isn't an "open invite" — the doctor
    either onboarded or the invite was already revoked — so it's not
    actionable here and we 404 rather than letting a stale id through.
    """
    invite = db.get(DoctorInvite, invite_id)
    if invite is None or invite.doctor_id is not None or invite.consumed_at is not None:
        raise not_found("invite_not_found")
    return invite


def revoke_open(db: Session, *, invite_id: int) -> None:
    """Revoke an open invite by stamping consumed_at — the same supersede
    convention `_revoke_live_invites` uses. The link stops working
    (`lookup_live` rejects consumed tokens) and the row leaves `list_open`,
    while staying on the table for audit. 404 if it isn't an open invite.
    """
    invite = _get_open_invite(db, invite_id=invite_id)
    invite.consumed_at = datetime.now(timezone.utc)
    db.commit()


def resend_new_doctor(db: Session, *, invite_id: int) -> tuple[DoctorInvite, str]:
    """Re-issue a fresh new-doctor invite from an existing open invite.

    Revokes the source row first, then mints a new token via
    `issue_new_doctor`. The explicit revoke matters for an *expired*
    source: `issue_new_doctor` only supersedes *live* invites, so without
    it the expired row would linger and `list_open` would show a duplicate.

    Raises 409 `email_already_used` (from `issue_new_doctor`) if the
    address has become a live doctor since the invite was sent — the
    request then rolls back, leaving the source invite untouched.
    """
    invite = _get_open_invite(db, invite_id=invite_id)
    email = invite.email
    family_name = invite.family_name
    invite.consumed_at = datetime.now(timezone.utc)
    db.flush()
    return issue_new_doctor(db, email=email, family_name=family_name)


def lookup_live(db: Session, *, raw_token: str) -> DoctorInvite:
    """Resolve a raw token to its live new-doctor invite.

    Raises 404 `invite_not_found` for any of: unknown token, already
    consumed, expired, or a rotation invite. We deliberately don't
    distinguish between those in the user-facing error so an attacker
    can't probe for the consumption state of arbitrary tokens. Rotation
    invites have no onboarding page: their setup code is redeemed on
    /recovery, and "kratos-flow:<flow id>" must not work as a token.
    """
    row = db.scalar(
        select(DoctorInvite).where(DoctorInvite.token_hash == _hash(raw_token))
    )
    now = datetime.now(timezone.utc)
    if (
        row is None
        or row.doctor_id is not None
        or row.consumed_at is not None
        or row.expires_at <= now
    ):
        raise not_found("invite_not_found")
    return row


def consume_new_doctor(
    db: Session,
    idp: IdentityProvider,
    *,
    raw_token: str,
    profile: dict,
    rubber_stamp: bytes,
    default_signature: bytes | None = None,
) -> tuple[Doctor, SetupCode | None]:
    """New mode: create Account + Doctor from the doctor's submission.

    Returns the doctor and a setup code for the submitting browser, which
    continues to /recovery to choose a password (plan §3.3). The code is
    None if Kratos couldn't issue it after the doctor was created; an admin
    can send a setup link later.

    `profile` carries the §1.7 fields (givenName, familyName, contact,
    slmcRegistrationNumber, qualifications, practitionerAddress,
    instituteName, instituteContact). The new Doctor row gets approved_at
    = NULL so it shows up in the admin's awaiting-approval queue. The
    invite's email becomes the login email, and the username is derived
    from it (D23).

    Raises 409 email_already_used if the email became another account's
    login, or a live doctor's, after the invite was issued.

    The rows go in one DB commit so a crash between steps can't leave an
    Account with no Doctor row. The identity is created just before it,
    and deleted again if the commit fails (§3.4).
    """
    invite = lookup_live(db, raw_token=raw_token)

    if email_in_use(db, invite.email):
        raise conflict("email_already_used")

    # Upload the rubber stamp bytes to S3 first; only the object key
    # lands on the Doctor row. We commit-then-rollback isn't possible
    # for the S3 side, but we put before insert so a DB failure leaves
    # an orphan key (harmless) rather than a Doctor row pointing at a
    # missing object.
    mime, ext = _sniff_stamp(rubber_stamp)
    stamp_key = object_key("doctors/stamps", ext)
    put_bytes(stamp_key, rubber_stamp, mime)

    # Optional saved e-signature — uploaded before the insert, same as the
    # stamp, so a DB failure leaves a harmless orphan key rather than a row
    # pointing at a missing object.
    signature_key: str | None = None
    if default_signature is not None:
        signature_key = object_key("doctors/signatures", "png")
        put_bytes(signature_key, default_signature, "image/png")

    # If this email was rejected before, link the fresh submission back to
    # the most recent rejected attempt so the audit trail across re-tries
    # is navigable. invite.email is already normalised lower-case.
    predecessor = db.scalar(
        select(Doctor)
        .where(
            func.lower(Doctor.email) == invite.email,
            Doctor.rejected_at.is_not(None),
        )
        .order_by(Doctor.doctor_id.desc())
    )

    try:
        with new_identity(idp, invite.email) as identity_id:
            account = add_account(
                db, email=invite.email, role="doctor", kratos_identity_id=identity_id,
            )
            doctor = _new_doctor_row(account, invite, profile, stamp_key, signature_key, predecessor)
            db.add(doctor)
            db.flush()  # populate doctor.doctor_id so we can link the invite
            invite.doctor_id = doctor.doctor_id
            invite.consumed_at = datetime.now(timezone.utc)
            commit(db)
    except EmailTaken:
        raise conflict("email_already_used")
    db.refresh(doctor)
    try:
        code = setup_codes.issue(db, idp, account)
    except IdentityError:
        _logger.exception(
            "no setup code for new doctor %s; an admin can send one", doctor.doctor_id,
        )
        code = None
    return doctor, code


def _new_doctor_row(
    account: Account,
    invite: DoctorInvite,
    profile: dict,
    stamp_key: str,
    signature_key: str | None,
    predecessor: Doctor | None,
) -> Doctor:
    return Doctor(
        username=account.username,
        given_name=profile["givenName"],
        family_name=profile["familyName"],
        contact=profile["contact"],
        email=invite.email,
        slmc_registration_number=profile["slmcRegistrationNumber"],
        qualifications=profile["qualifications"],
        practitioner_address=profile["practitionerAddress"],
        institute_name=profile["instituteName"],
        institute_contact=profile.get("instituteContact") or None,
        rubber_stamp_key=stamp_key,
        default_signature_key=signature_key,
        active=True,
        approved_at=None,  # awaits admin approval before login is allowed
        created_at=datetime.now(timezone.utc),
        previous_doctor_id=predecessor.doctor_id if predecessor else None,
    )


def build_invite_link(raw_token: str) -> str:
    """Absolute URL the doctor clicks. Relies on FRONTEND_BASE_URL."""
    if not settings.FRONTEND_BASE_URL:
        raise unprocessable("frontend_base_url_not_configured")
    return f"{settings.FRONTEND_BASE_URL}/doctor-onboarding/{quote(raw_token)}"
