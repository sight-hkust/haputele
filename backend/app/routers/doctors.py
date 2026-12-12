import base64
import logging
from contextlib import nullcontext

from fastapi import APIRouter, Body, Depends, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from datetime import datetime, timezone

from ..config import settings
from ..deps import CurrentUser, db_dep, require_role
from ..errors import conflict, not_found, unprocessable
from ..models import Account, Doctor, DoctorInvite
from ..schemas import (
    DoctorCreate,
    DoctorCreatedOut,
    DoctorDetailOut,
    DoctorInviteCreate,
    DoctorInviteCreateOut,
    DoctorInviteOut,
    DoctorOut,
    DoctorRejectIn,
    DoctorSelfUpdate,
    DoctorSummaryOut,
    DoctorUpdate,
    InstitutionSignInOut,
    InstitutionSignInResetOut,
    ReissueSetupCodeIn,
    SetupCodeIn,
    SetupCodeOut,
)
from ..services import auth_events, institutions
from ..services import doctor_invites as invites
from ..services import setup_codes
from ..services.accounts import (
    EmailTaken,
    add_account,
    after_commit,
    commit,
    email_in_use,
    login_email_change,
    new_identity,
)
from ..services.email import is_configured as email_configured, send_templated
from ..services.identity import IdentityError, IdentityProvider, get_identity_provider
from ..services.sessions import revoke_sessions_of
from ..services.signature import decode_rubber_stamp, decode_signature
from ..services.storage import delete_object, get_bytes, object_key, put_bytes


def _doctors_with_live_invite(db: Session, doctor_ids: list[int]) -> set[int]:
    """Single query: which of these doctor_ids have a live unconsumed invite?

    A "live" invite is `consumed_at IS NULL AND expires_at > NOW()`. Used by
    list_doctors to compute onboardingStatus without N+1, and by the detail
    endpoint as a degenerate single-element case.
    """
    if not doctor_ids:
        return set()
    rows = db.scalars(
        select(DoctorInvite.doctor_id)
        .where(
            DoctorInvite.doctor_id.in_(doctor_ids),
            DoctorInvite.consumed_at.is_(None),
            DoctorInvite.expires_at > datetime.now(timezone.utc),
        )
        .distinct()
    ).all()
    return set(rows)


def _onboarding_status(doctor: Doctor, *, has_live_invite: bool) -> str:
    """Resolve the 4-way status from Doctor row state + invite liveness.

    Priority (top wins): rejected > awaiting_approval (row exists but
    unapproved) > awaiting_setup (live invite) > active. Approval outranks
    setup: an unapproved doctor whose password was reset still needs an
    admin's decision, and Approve/Reject show only for awaiting_approval.

    Note: a doctor in the new-doctor flow has `approved_at IS NULL` AND
    has consumed their invite by the time we look. A doctor in the
    rotation flow has `approved_at` populated (backfilled by 0010 for
    pre-existing rows, or set by the legacy POST /doctors path which
    auto-approves).
    """
    if doctor.rejected_at is not None:
        return "rejected"
    if doctor.approved_at is None:
        return "awaiting_approval"
    if has_live_invite:
        return "awaiting_setup"
    return "active"


def _attach_status(out: DoctorOut, doctor: Doctor, *, has_live_invite: bool) -> DoctorOut:
    out.onboardingStatus = _onboarding_status(doctor, has_live_invite=has_live_invite)
    return out


_logger = logging.getLogger("haputele.doctors")


router = APIRouter(prefix="/doctors", tags=["doctors"])

REQUIRED_PRESCRIPTION_FIELDS = (
    "slmcRegistrationNumber",
    "qualifications",
    "practitionerAddress",
    # instituteContact is intentionally absent — the institute phone is
    # optional (§1.7 prescriptions are valid without it).
    "rubberStampImage",
)


def _sniff_stamp(data: bytes) -> tuple[str, str]:
    """(mime, ext) from magic bytes — PNG/JPEG only, matching the uploader's
    accept list. Anything else is treated as PNG (browsers infer from the
    actual bytes regardless of the hint)."""
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg", "jpg"
    return "image/png", "png"


def _encode_stamp(data: bytes | None) -> str | None:
    """Bytes → `data:image/<mime>;base64,...` for re-display on the edit page."""
    if not data:
        return None
    mime, _ = _sniff_stamp(data)
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


@router.post("", response_model=DoctorCreatedOut, status_code=status.HTTP_201_CREATED)
def create_doctor(
    payload: DoctorCreate,
    db: Session = Depends(db_dep),
    user: CurrentUser = Depends(require_role("admin", "sys-admin")),
    idp: IdentityProvider = Depends(get_identity_provider),
) -> DoctorCreatedOut:
    """Legacy admin-fills-everything path. The doctor and their identity
    are created, and the doctor gets a setup code to choose a password:
    shown to the admin, or emailed with `emailSetupCode` (plan §3.3).

    Doctor is auto-approved on this path — the admin typed every field
    themselves so there's nothing to review. For the "doctor fills
    everything" path use POST /doctors/invites instead.
    """
    missing = [f for f in REQUIRED_PRESCRIPTION_FIELDS if not getattr(payload, f, None)]
    if missing:
        raise unprocessable("missing_prescription_fields", missing=missing)

    # NewEmail has already trimmed and lowercased it, so the uniqueness
    # checks and the unique indexes all see one form.
    email = payload.email
    # Block reuse of a login email (another account's, or a *live*
    # doctor's) up front with a friendly 409 rather than letting a unique
    # index surface a raw IntegrityError.
    if email_in_use(db, email):
        raise conflict("email_already_used")

    stamp = decode_rubber_stamp(payload.rubberStampImage)
    mime, ext = _sniff_stamp(stamp)
    stamp_key = object_key("doctors/stamps", ext)
    put_bytes(stamp_key, stamp, mime)

    # Optional saved e-signature — validated + uploaded up front; only the
    # key lands on the row. Absent for doctors who'll keep signing manually.
    signature_key: str | None = None
    if payload.defaultSignatureImage:
        sig = decode_signature(payload.defaultSignatureImage)
        signature_key = object_key("doctors/signatures", "png")
        put_bytes(signature_key, sig, "image/png")

    now = datetime.now(timezone.utc)
    try:
        # Kratos first; the identity is deleted again if the commit fails.
        with new_identity(idp, email) as identity_id:
            account = add_account(
                db, email=email, role="doctor", kratos_identity_id=identity_id,
            )
            doctor = Doctor(
                username=account.username,
                given_name=payload.givenName,
                family_name=payload.familyName,
                contact=payload.contact,
                email=email,
                slmc_registration_number=payload.slmcRegistrationNumber,
                qualifications=payload.qualifications,
                practitioner_address=payload.practitionerAddress,
                institute_name=payload.instituteName,
                institute_contact=payload.instituteContact or None,
                rubber_stamp_key=stamp_key,
                default_signature_key=signature_key,
                active=True,
                created_at=now,
                # Legacy path is auto-approved — admin typed every field,
                # there's nothing to review. Record who did it for the
                # audit trail.
                approved_at=now,
                approved_by=user.username,
            )
            db.add(doctor)
            commit(db)
    except EmailTaken:
        raise conflict("email_already_used")
    db.refresh(doctor)

    try:
        # The identity was created above and has issued no code: nothing to
        # replace (and nothing to make creation depend on Hydra for).
        setup = _issue_rotation(
            db, idp, doctor, payload.emailSetupCode, reset=False, replace_identity=False,
            actor=user.username,
        )
    except IdentityError:
        _logger.exception("doctor %s created without a setup code", doctor.doctor_id)
        setup = None
    db.refresh(doctor)
    out = DoctorCreatedOut.model_validate(doctor)
    out.setup = setup
    has_live = doctor.doctor_id in _doctors_with_live_invite(db, [doctor.doctor_id])
    _attach_status(out, doctor, has_live_invite=has_live)
    return out


@router.post("/{doctor_id}/invites", response_model=SetupCodeOut)
def reissue_invite(
    doctor_id: int,
    payload: ReissueSetupCodeIn = Body(default_factory=ReissueSetupCodeIn),
    db: Session = Depends(db_dep),
    user: CurrentUser = Depends(require_role("admin", "sys-admin")),
    idp: IdentityProvider = Depends(get_identity_provider),
) -> SetupCodeOut:
    """Issue a fresh setup code for an existing doctor, emailed by default.

    Used when the original code expired, was lost, or the doctor's email
    address has been corrected. Every earlier code stops working, and so
    does any password and session: the identity is replaced (§3.3). Any
    prior live invite for the same doctor is revoked.
    """
    doctor = db.get(Doctor, doctor_id)
    if doctor is None:
        raise not_found("doctor_not_found")
    return _issue_rotation(
        db, idp, doctor, payload.emailSetupCode, reset=False, actor=user.username,
    )


@router.post("/{doctor_id}/reset-password", response_model=SetupCodeOut)
def reset_doctor_password(
    doctor_id: int,
    payload: SetupCodeIn = Body(default_factory=SetupCodeIn),
    db: Session = Depends(db_dep),
    user: CurrentUser = Depends(require_role("admin", "sys-admin")),
    idp: IdentityProvider = Depends(get_identity_provider),
) -> SetupCodeOut:
    """Reset a doctor's password (plan §3.3): their sessions end and the
    password stops working at once, and they get a setup code, shown or
    emailed. Kratos failing part-way is a 503; the doctor is already
    signed out, and retrying is safe."""
    doctor = db.get(Doctor, doctor_id)
    if doctor is None:
        raise not_found("doctor_not_found")
    return _issue_rotation(
        db, idp, doctor, payload.emailSetupCode, reset=True, actor=user.username,
    )


@router.post("/{doctor_id}/reset-institution-sign-in", response_model=InstitutionSignInResetOut)
def reset_doctor_institution_sign_in(
    doctor_id: int,
    db: Session = Depends(db_dep),
    user: CurrentUser = Depends(require_role("admin", "sys-admin")),
    idp: IdentityProvider = Depends(get_identity_provider),
) -> InstitutionSignInResetOut:
    """A doctor's "Reset institution sign-in", as for an operating account
    (`POST /accounts/{username}/reset-institution-sign-in`)."""
    account = _doctor_account(db, doctor_id)
    removed = institutions.reset_sign_in(db, idp, account, actor=user.username)
    return InstitutionSignInResetOut(removedProviders=removed)


@router.get("/{doctor_id}/institution-sign-in", response_model=InstitutionSignInOut,
            dependencies=[Depends(require_role("admin", "sys-admin"))])
def get_doctor_institution_sign_in(
    doctor_id: int,
    db: Session = Depends(db_dep),
    idp: IdentityProvider = Depends(get_identity_provider),
) -> InstitutionSignInOut:
    """Whether a doctor has linked their institution account (#273), as
    for an operating account (`GET /accounts/{username}/institution-sign-in`),
    for whoever may reset it."""
    account = _doctor_account(db, doctor_id)
    return InstitutionSignInOut(state=institutions.sign_in_state(db, idp, account))


def _doctor_account(db: Session, doctor_id: int) -> Account:
    """A doctor's account; 404 `doctor_not_found` if there's no such doctor."""
    doctor = db.get(Doctor, doctor_id)
    account = db.get(Account, doctor.username) if doctor is not None else None
    if account is None:
        raise not_found("doctor_not_found")
    return account


def _issue_rotation(
    db: Session,
    idp: IdentityProvider,
    doctor: Doctor,
    want_email: bool,
    *,
    reset: bool,
    replace_identity: bool = True,
    actor: str | None = None,
) -> SetupCodeOut:
    invite, code = invites.issue_rotation(
        db, idp, doctor_id=doctor.doctor_id, replace_identity=replace_identity, actor=actor,
    )
    out = setup_codes.deliver(
        db,
        code,
        role="doctor",
        to=doctor.email,
        want_email=want_email,
        template="doctor_invite",
        subject="Your password was reset" if reset else "Choose your password",
        context={"mode": "rotation", "family_name": doctor.family_name, "reset": reset},
        tags={"kind": "doctor.invite", "doctor_id": str(doctor.doctor_id)},
    )
    _logger.info(
        "doctor setup code %s: doctor_id=%s invite_id=%s reset=%s",
        out.delivery, doctor.doctor_id, invite.id, reset,
    )
    return out


@router.post("/invites", response_model=DoctorInviteCreateOut, status_code=status.HTTP_201_CREATED,
             dependencies=[Depends(require_role("admin", "sys-admin"))])
def invite_new_doctor(
    payload: DoctorInviteCreate, db: Session = Depends(db_dep),
) -> dict:
    """Email-only invite: admin types just the doctor's email, the
    doctor fills out their full profile via the onboarding link.

    The Doctor row is NOT created here — it springs into existence when
    the doctor consumes the invite. The admin then sees it in their
    "awaiting approval" queue and approves or rejects.

    Refuses (409 `email_already_used`) if the address is already in use
    by an existing doctor or has a separate live invite.
    """
    if not email_configured():
        raise unprocessable("email_not_configured")
    invite, raw_token = invites.issue_new_doctor(
        db, email=payload.email, family_name=payload.familyName,
    )
    _send_new_doctor_invite(db, invite, raw_token)
    return {"inviteId": invite.id, "email": invite.email}


def _send_new_doctor_invite(db: Session, invite: DoctorInvite, raw_token: str) -> None:
    """Dispatch a new-doctor (full-profile) invite email. Best-effort: a
    Resend failure is logged but doesn't raise — the invite row already
    exists and can be re-sent."""
    link = invites.build_invite_link(raw_token)
    try:
        msg_id = send_templated(
            db,
            to=invite.email,
            subject="You're invited to HapuTele",
            template="doctor_invite",
            context={
                "mode": "new",
                # Hint only — may be None. The template falls back to
                # "Hi there," when absent.
                "family_name": invite.family_name,
                "link": link,
                "expires_hours": int(
                    (invite.expires_at - invite.created_at).total_seconds() // 3600
                ),
            },
            tags={"kind": "doctor.invite.new", "invite_id": str(invite.id)},
        )
        _logger.info(
            "new-doctor invite sent: email=%s invite_id=%s msg_id=%s",
            invite.email, invite.id, msg_id,
        )
    except Exception:
        _logger.exception(
            "new-doctor invite email failed (invite row %s still issued): email=%s",
            invite.id, invite.email,
        )


def _invite_out(invite: DoctorInvite, *, now: datetime) -> DoctorInviteOut:
    """Serialise an open invite, tagging live vs expired from expires_at."""
    out = DoctorInviteOut.model_validate(invite)
    out.status = "invited" if invite.expires_at > now else "invite_expired"
    return out


# These literal "/invites" routes MUST be declared before the
# "/{doctor_id}" routes below, or FastAPI would match "invites" as a
# (failing) int path param.
@router.get("/invites", response_model=list[DoctorInviteOut],
            dependencies=[Depends(require_role("admin", "sys-admin"))])
def list_open_invites(db: Session = Depends(db_dep)) -> list[DoctorInviteOut]:
    """Open email-only invites whose doctor hasn't onboarded yet.

    Surfaced in the admin queue's "Invited" tab so an invited doctor is
    visible — and resendable / revocable — in the window between "Send
    invite" and the doctor completing the onboarding form. Includes
    expired-but-unconsumed invites (tagged `invite_expired`) so a lapsed
    invite can be resent instead of silently vanishing.
    """
    now = datetime.now(timezone.utc)
    return [_invite_out(inv, now=now) for inv in invites.list_open(db)]


@router.post("/invites/{invite_id}/resend", response_model=DoctorInviteOut,
             dependencies=[Depends(require_role("admin", "sys-admin"))])
def resend_open_invite(invite_id: int, db: Session = Depends(db_dep)) -> DoctorInviteOut:
    """Re-issue and re-send an open invite's onboarding link. The previous
    link stops working immediately.

    404 `invite_not_found` if it isn't an open invite (already consumed,
    doctor-linked, or unknown). 409 `email_already_used` if the address has
    since become a live doctor — they completed onboarding between page
    load and resend, so refresh to find them in the approval queue.
    """
    if not email_configured():
        raise unprocessable("email_not_configured")
    invite, raw_token = invites.resend_new_doctor(db, invite_id=invite_id)
    _send_new_doctor_invite(db, invite, raw_token)
    _logger.info(
        "open invite resent: source_id=%s new_invite_id=%s email=%s",
        invite_id, invite.id, invite.email,
    )
    return _invite_out(invite, now=datetime.now(timezone.utc))


@router.delete("/invites/{invite_id}", status_code=status.HTTP_204_NO_CONTENT,
               dependencies=[Depends(require_role("admin", "sys-admin"))])
def revoke_open_invite(invite_id: int, db: Session = Depends(db_dep)) -> Response:
    """Revoke an open invite — kills the link and removes it from the
    queue. 404 `invite_not_found` if it isn't an open invite."""
    invites.revoke_open(db, invite_id=invite_id)
    _logger.info("open invite revoked: invite_id=%s", invite_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{doctor_id}/approve", response_model=DoctorOut)
def approve_doctor(
    doctor_id: int,
    db: Session = Depends(db_dep),
    user: CurrentUser = Depends(require_role("admin", "sys-admin")),
) -> DoctorOut:
    """Approve a self-onboarded doctor. Idempotent — re-calling after
    approval is a no-op that still returns the current state.

    A rejected row is a tombstone and can't be approved (409
    `doctor_rejected`); to give a rejected doctor another chance, invite
    them to reapply (POST /{id}/reinvite-reapply), which produces a fresh
    submission rather than resurrecting the rejected one."""
    doctor = db.get(Doctor, doctor_id)
    if doctor is None:
        raise not_found("doctor_not_found")
    if doctor.rejected_at is not None:
        raise conflict("doctor_rejected")
    # Only send the notification email on the actual NULL→approved
    # transition. Repeat approval calls are no-ops at the DB level AND
    # at the email level, so a fat-fingered double-click doesn't ping
    # the doctor twice.
    just_approved = doctor.approved_at is None
    if just_approved:
        doctor.approved_at = datetime.now(timezone.utc)
        doctor.approved_by = user.username
        db.commit()
        db.refresh(doctor)
        _send_approval_notification(db, doctor)
    _logger.info("doctor approved: id=%s username=%s", doctor_id, doctor.username)
    out = DoctorOut.model_validate(doctor)
    has_live = doctor.doctor_id in _doctors_with_live_invite(db, [doctor.doctor_id])
    return _attach_status(out, doctor, has_live_invite=has_live)


def _send_approval_notification(db: Session, doctor: Doctor) -> None:
    """Dispatch the "your account is ready" email. Best-effort: a Resend
    failure here is logged but does NOT roll back the approval. The
    admin sees the doctor as approved either way; the doctor either gets
    the email or (worst case) finds out the next time they try to log in.

    Skipped silently if the email service isn't configured — the admin
    is still in the loop and can tell the doctor by other means.
    """
    if not email_configured():
        _logger.info(
            "approval email skipped (email_not_configured): doctor_id=%s",
            doctor.doctor_id,
        )
        return
    login_link = f"{settings.FRONTEND_BASE_URL or ''}/login"
    try:
        msg_id = send_templated(
            db,
            to=doctor.email,
            subject="Your HapuTele account is approved",
            template="doctor_approved",
            context={
                "family_name": doctor.family_name,
                # They sign in with their email; the username is internal.
                "email": doctor.email,
                "login_link": login_link,
            },
            tags={"kind": "doctor.approved", "doctor_id": str(doctor.doctor_id)},
            # Same approval can't be triggered twice (NULL→ts is the
            # state change we guard on), but pass an idempotency key
            # anyway for symmetry with the invite path. If approval is
            # ever moved to an at-least-once delivery (job queue), the
            # key remains the right uniqueness token at Resend.
            idempotency_key=f"doctor.approved:doctor-{doctor.doctor_id}",
        )
        _logger.info(
            "doctor approval email sent: doctor_id=%s msg_id=%s",
            doctor.doctor_id, msg_id,
        )
    except Exception:
        _logger.exception(
            "doctor approval email failed (doctor still approved): doctor_id=%s",
            doctor.doctor_id,
        )


@router.post("/{doctor_id}/reject", response_model=DoctorOut)
def reject_doctor(
    doctor_id: int,
    payload: DoctorRejectIn,
    db: Session = Depends(db_dep),
    user: CurrentUser = Depends(require_role("admin", "sys-admin")),
    idp: IdentityProvider = Depends(get_identity_provider),
) -> DoctorOut:
    """Reject a self-onboarded doctor. Stamps rejected_at +
    rejected_reason and deactivates so they can't log in.

    Refuses (409 `doctor_already_approved`) if the doctor is already
    approved — admin should deactivate via the normal DELETE path instead
    so the audit trail stays clean ("rejected" specifically means the
    onboarding submission was bad).
    """
    doctor = db.get(Doctor, doctor_id)
    if doctor is None:
        raise not_found("doctor_not_found")
    if doctor.approved_at is not None:
        raise conflict("doctor_already_approved")
    doctor.rejected_at = datetime.now(timezone.utc)
    doctor.rejected_by = user.username
    doctor.rejected_reason = (payload.reason or "").strip() or None
    doctor.active = False
    # The account row becomes a tombstone and frees the login email for a
    # reapply; `doctor.email` keeps the audit copy (plan §3.2). Its
    # identity is deleted after the commit, which frees the email in
    # Kratos too (§3.4).
    account = db.get(Account, doctor.username)
    identity_id = account.kratos_identity_id if account is not None else None
    # Ended while the account still names its identity, so the record of
    # it does too.
    revoke_sessions_of(
        db, doctor.username, reason=auth_events.DOCTOR_REJECTED, actor=user.username,
    )
    if account is not None:
        account.email = None
        account.kratos_identity_id = None
        # A tombstone belongs to no institution, so it never keeps one from
        # being deleted (#261). A reapply starts from the email's domain.
        # With no identity left to ask, nothing calls Kratos: the identity's
        # links go with it, below, and the accepted ones are forgotten here.
        institutions.set_account_institution(db, idp, account, None, actor=user.username)
        account.sso_links = []
    auth_events.record(
        db, auth_events.DOCTOR_REJECTED, username=doctor.username, identity_id=identity_id,
        actor=user.username, detail={"doctor_id": doctor_id},
    )
    db.commit()
    if identity_id is not None:
        _forget_identity(idp, identity_id, f"rejected doctor {doctor_id}")
    db.refresh(doctor)
    _logger.info(
        "doctor rejected: id=%s username=%s reason=%r",
        doctor_id, doctor.username, doctor.rejected_reason,
    )
    out = DoctorOut.model_validate(doctor)
    has_live = doctor.doctor_id in _doctors_with_live_invite(db, [doctor.doctor_id])
    return _attach_status(out, doctor, has_live_invite=has_live)


def _forget_identity(idp: IdentityProvider, identity_id, what: str) -> None:
    """Delete an identity the app has already let go of, then end its
    Hydra login sessions (deleting the identity ends Kratos's)."""
    after_commit(f"delete the identity of {what}", lambda: idp.delete(identity_id))
    after_commit(f"revoke the sessions of {what}", lambda: idp.revoke_sessions(identity_id))


@router.post("/{doctor_id}/reinvite-reapply", response_model=DoctorInviteCreateOut, status_code=status.HTTP_201_CREATED,
             dependencies=[Depends(require_role("admin", "sys-admin"))])
def reinvite_reapply(doctor_id: int, db: Session = Depends(db_dep)) -> dict:
    """Invite a previously-rejected doctor to reapply with a fresh
    submission.

    Issues a *new-doctor* invite (full profile form) to the rejected
    doctor's email. The rejected row stays as an immutable audit record;
    consuming the invite creates a brand-new Doctor row that links back to
    it via previous_doctor_id. This replaces the old "clear rejected_at on
    the same row" hack so the history of attempts is preserved.

    Refuses (409 `doctor_not_rejected`) for any doctor that isn't in the
    rejected state — reapplication only makes sense from a rejection.
    """
    if not email_configured():
        raise unprocessable("email_not_configured")
    doctor = db.get(Doctor, doctor_id)
    if doctor is None:
        raise not_found("doctor_not_found")
    if doctor.rejected_at is None:
        raise conflict("doctor_not_rejected")
    # issue_new_doctor re-checks that no *live* doctor holds this email —
    # the rejected row we're reapplying from doesn't count, so this passes.
    invite, raw_token = invites.issue_new_doctor(
        db, email=doctor.email, family_name=doctor.family_name,
    )
    _send_new_doctor_invite(db, invite, raw_token)
    _logger.info(
        "reapply invite sent for rejected doctor: id=%s email=%s invite_id=%s",
        doctor_id, doctor.email, invite.id,
    )
    return {"inviteId": invite.id, "email": invite.email}


_ONBOARDING_STATUSES = frozenset(
    {"awaiting_approval", "awaiting_setup", "active", "rejected"}
)


@router.get("", response_model=list[DoctorOut])
def list_doctors(
    active: bool | None = None,
    status: str | None = None,
    db: Session = Depends(db_dep),
    user=Depends(require_role("admin", "doctor", "healthworker", "sys-admin")),
):
    """List doctors, newest submission first.

    `status` filters by the computed onboarding status (admin-only buckets
    awaiting_approval / awaiting_setup / rejected are meaningless for the
    other roles, which only ever see approved doctors). Because
    awaiting_setup depends on invite liveness — not a column — the status
    filter is applied after the per-row computation rather than in SQL.
    """
    if status is not None and status not in _ONBOARDING_STATUSES:
        raise unprocessable("invalid_status", allowed=sorted(_ONBOARDING_STATUSES))

    stmt = select(Doctor)
    if active is not None:
        stmt = stmt.where(Doctor.active.is_(active))
    # Healthworkers (booking flow) and doctors (browsing colleagues) only
    # ever see approved, non-rejected doctors. Admins and the ops sys-admin
    # see everyone, including awaiting_approval and rejected entries, so
    # they can act on them.
    if user.role not in ("admin", "sys-admin"):
        stmt = stmt.where(
            Doctor.approved_at.is_not(None),
            Doctor.rejected_at.is_(None),
        )
    # Newest submission first so the approval queue surfaces fresh
    # submissions at the top; doctor_id as a stable tiebreaker.
    rows = db.scalars(
        stmt.order_by(Doctor.created_at.desc(), Doctor.doctor_id.desc())
    ).all()
    # Two queries total: the doctor list, then a single batched lookup of
    # "which of these have a live invite". O(1) regardless of doctor count.
    awaiting_ids = _doctors_with_live_invite(db, [r.doctor_id for r in rows])
    out = [
        _attach_status(
            DoctorOut.model_validate(r), r, has_live_invite=r.doctor_id in awaiting_ids,
        )
        for r in rows
    ]
    # A doctor with a live setup invite (awaiting_setup) hasn't set a password
    # and can't log in yet, so they're not bookable/usable. Hide them from the
    # booking/colleague views; admins still see them to act on.
    if user.role not in ("admin", "sys-admin"):
        out = [d for d in out if d.onboardingStatus != "awaiting_setup"]
    if status is not None:
        out = [d for d in out if d.onboardingStatus == status]
    return out


@router.get("/summary", response_model=DoctorSummaryOut,
            dependencies=[Depends(require_role("admin", "sys-admin"))])
def doctor_summary(db: Session = Depends(db_dep)) -> DoctorSummaryOut:
    """Per-status counts for the admin queue's tab badges.

    Same two-query shape as the list endpoint: all rows + the batched
    live-invite lookup. Doctor counts are modest (one clinic's roster),
    so materialising rows to compute status in Python is cheaper than the
    SQL gymnastics the invite-liveness join would need.
    """
    rows = db.scalars(select(Doctor)).all()
    awaiting_ids = _doctors_with_live_invite(db, [r.doctor_id for r in rows])
    summary = DoctorSummaryOut(total=len(rows))
    for r in rows:
        st = _onboarding_status(r, has_live_invite=r.doctor_id in awaiting_ids)
        if st == "awaiting_approval":
            summary.awaitingApproval += 1
        elif st == "awaiting_setup":
            summary.awaitingSetup += 1
        elif st == "rejected":
            summary.rejected += 1
        else:
            summary.active += 1
    # Open email-only invites live in doctor_invites (no Doctor row yet), so
    # they're counted separately from the row-derived buckets above.
    summary.invited = invites.count_open(db)
    return summary


# ── Doctor self-service ───────────────────────────────────────────────
# These literal "/me" routes MUST be declared before the "/{doctor_id}"
# routes below, or FastAPI would match "me" as a (failing) int path param.

def _current_doctor(db: Session, user: CurrentUser) -> Doctor:
    doctor = db.scalar(select(Doctor).where(Doctor.username == user.username))
    if doctor is None:
        raise not_found("doctor_not_found")
    return doctor


def _self_out(db: Session, doctor: Doctor) -> DoctorOut:
    out = DoctorOut.model_validate(doctor)
    has_live = doctor.doctor_id in _doctors_with_live_invite(db, [doctor.doctor_id])
    return _attach_status(out, doctor, has_live_invite=has_live)


@router.get("/me", response_model=DoctorOut)
def get_me(
    db: Session = Depends(db_dep),
    user: CurrentUser = Depends(require_role("doctor")),
) -> DoctorOut:
    """The calling doctor's own profile, resolved from their session."""
    return _self_out(db, _current_doctor(db, user))


# Self-editable practice-profile text fields → ORM columns. Identity and
# credential fields (name, email, SLMC) are deliberately absent: a doctor
# can't change those themselves — that stays on the admin PATCH /{id}.
_SELF_TEXT_FIELDS = {
    "contact": "contact",
    "qualifications": "qualifications",
    "practitionerAddress": "practitioner_address",
    "instituteName": "institute_name",
    "instituteContact": "institute_contact",
}


@router.patch("/me", response_model=DoctorOut)
def update_me(
    payload: DoctorSelfUpdate,
    db: Session = Depends(db_dep),
    user: CurrentUser = Depends(require_role("doctor")),
) -> DoctorOut:
    """Partial self-update of the calling doctor's practice profile.

    Only fields explicitly present in the payload are applied. Images
    (rubber stamp, e-signature) are validated, uploaded to S3 and swapped;
    the superseded object is deleted only after the row commits.
    """
    doctor = _current_doctor(db, user)
    sent = payload.model_fields_set

    for field, col in _SELF_TEXT_FIELDS.items():
        if field in sent:
            value = getattr(payload, field)
            # An empty institute phone clears to NULL rather than storing "".
            if field == "instituteContact" and not (value or "").strip():
                value = None
            setattr(doctor, col, value)

    superseded: list[str] = []

    if "rubberStampImage" in sent and payload.rubberStampImage:
        stamp = decode_rubber_stamp(payload.rubberStampImage)
        mime, ext = _sniff_stamp(stamp)
        key = object_key("doctors/stamps", ext)
        put_bytes(key, stamp, mime)
        if doctor.rubber_stamp_key:
            superseded.append(doctor.rubber_stamp_key)
        doctor.rubber_stamp_key = key

    # clearDefaultSignature wins over a supplied image, so a payload that
    # sets both is unambiguous (clear).
    if payload.clearDefaultSignature:
        if doctor.default_signature_key:
            superseded.append(doctor.default_signature_key)
        doctor.default_signature_key = None
    elif "defaultSignatureImage" in sent and payload.defaultSignatureImage:
        sig = decode_signature(payload.defaultSignatureImage)
        key = object_key("doctors/signatures", "png")
        put_bytes(key, sig, "image/png")
        if doctor.default_signature_key:
            superseded.append(doctor.default_signature_key)
        doctor.default_signature_key = key

    db.commit()
    db.refresh(doctor)
    # Delete superseded objects only after the new keys are committed — a
    # failed commit rolls back to the old keys, so they must stay alive.
    for key in superseded:
        delete_object(key)
    return _self_out(db, doctor)


@router.get(
    "/me/signature",
    response_class=Response,
    responses={
        200: {
            "content": {
                "image/png": {"schema": {"type": "string", "format": "binary"}},
            },
        },
    },
)
def get_my_signature(
    db: Session = Depends(db_dep),
    user: CurrentUser = Depends(require_role("doctor")),
) -> Response:
    """Stream the calling doctor's saved e-signature PNG (404 if none)."""
    doctor = _current_doctor(db, user)
    if not doctor.default_signature_key:
        raise not_found("no_signature")
    return Response(content=get_bytes(doctor.default_signature_key), media_type="image/png")


@router.get(
    "/me/stamp",
    response_class=Response,
    responses={
        200: {
            "content": {
                "image/png": {"schema": {"type": "string", "format": "binary"}},
                "image/jpeg": {"schema": {"type": "string", "format": "binary"}},
            },
        },
    },
)
def get_my_stamp(
    db: Session = Depends(db_dep),
    user: CurrentUser = Depends(require_role("doctor")),
) -> Response:
    """Stream the calling doctor's rubber stamp image. Served as a stream
    (not inlined into /doctors/me) so the profile page can show the existing
    stamp without bloating every /me call the doctor pages make."""
    doctor = _current_doctor(db, user)
    if not doctor.rubber_stamp_key:
        raise not_found("no_stamp")
    data = get_bytes(doctor.rubber_stamp_key)
    mime, _ = _sniff_stamp(data)
    return Response(content=data, media_type=mime)


@router.get("/{doctor_id}", response_model=DoctorDetailOut,
            dependencies=[Depends(require_role("admin", "doctor", "healthworker", "sys-admin"))])
def get_doctor(doctor_id: int, db: Session = Depends(db_dep)) -> DoctorDetailOut:
    doctor = db.get(Doctor, doctor_id)
    if not doctor:
        raise not_found("doctor_not_found")
    out = DoctorDetailOut.model_validate(doctor)
    out.rubberStampImage = _encode_stamp(get_bytes(doctor.rubber_stamp_key))
    account = db.get(Account, doctor.username)
    out.institution = institutions.ref(db, account.institution_id if account else None)
    has_live = doctor.doctor_id in _doctors_with_live_invite(db, [doctor.doctor_id])
    return _attach_status(out, doctor, has_live_invite=has_live)


@router.patch("/{doctor_id}", response_model=DoctorOut)
def update_doctor(
    doctor_id: int,
    payload: DoctorUpdate,
    db: Session = Depends(db_dep),
    user: CurrentUser = Depends(require_role("admin", "sys-admin")),
    idp: IdentityProvider = Depends(get_identity_provider),
) -> DoctorOut:
    doctor = db.get(Doctor, doctor_id)
    if not doctor:
        raise not_found("doctor_not_found")
    account = db.get(Account, doctor.username)
    data = payload.model_dump(exclude_unset=True)

    # The doctor's institution (#261), looked up before anything is
    # uploaded or written to Kratos, so a refusal leaves nothing behind.
    institution_change = "institutionId" in data
    institution = institutions.for_account(db, data.pop("institutionId", None))
    if institution is not None and (doctor.rejected_at is not None or account is None):
        # A tombstone holds no login: it belongs to no institution.
        raise conflict("doctor_rejected")

    field_map = {
        "givenName": "given_name",
        "familyName": "family_name",
        "contact": "contact",
        "slmcRegistrationNumber": "slmc_registration_number",
        "qualifications": "qualifications",
        "practitionerAddress": "practitioner_address",
        "instituteName": "institute_name",
        "instituteContact": "institute_contact",
        "active": "active",
    }

    superseded: list[str] = []
    if "rubberStampImage" in data and data["rubberStampImage"] is not None:
        stamp = decode_rubber_stamp(data.pop("rubberStampImage"))
        mime, ext = _sniff_stamp(stamp)
        new_key = object_key("doctors/stamps", ext)
        put_bytes(new_key, stamp, mime)
        if doctor.rubber_stamp_key:
            superseded.append(doctor.rubber_stamp_key)
        doctor.rubber_stamp_key = new_key
    else:
        data.pop("rubberStampImage", None)

    email_change = nullcontext()
    if "email" in data:
        email = data.pop("email")
        if email is None:
            raise unprocessable("email_required")
        if doctor.rejected_at is not None or account is None:
            # A tombstone's email is only the audit copy; it holds no login.
            doctor.email = email
        else:
            # A live doctor's login email changes with the profile copy
            # (D22), Kratos's first (plan §3.4); entered below, around the
            # commit, so a failed commit puts Kratos's copy back.
            email_change = login_email_change(db, idp, account, email)

    # Deactivating ends the doctor's sessions with the commit; the identity
    # goes inactive after it (D4). Only a change is recorded: saving an
    # inactive doctor as inactive again ends nothing new.
    active_change = data.get("active")
    if active_change is False and doctor.active:
        revoke_sessions_of(
            db, doctor.username, reason=auth_events.DOCTOR_DEACTIVATED, actor=user.username,
        )
        auth_events.record(
            db, auth_events.DOCTOR_DEACTIVATED, username=doctor.username,
            actor=user.username, detail={"doctor_id": doctor_id},
        )
    elif active_change is True and not doctor.active:
        auth_events.record(
            db, auth_events.DOCTOR_REACTIVATED, username=doctor.username,
            actor=user.username, detail={"doctor_id": doctor_id},
        )

    # clearDefaultSignature wins over a supplied image, same as update_me.
    clear_sig = data.pop("clearDefaultSignature", False)
    new_sig_image = data.pop("defaultSignatureImage", None)
    if clear_sig:
        if doctor.default_signature_key:
            superseded.append(doctor.default_signature_key)
        doctor.default_signature_key = None
    elif new_sig_image:
        sig = decode_signature(new_sig_image)
        sig_key = object_key("doctors/signatures", "png")
        put_bytes(sig_key, sig, "image/png")
        if doctor.default_signature_key:
            superseded.append(doctor.default_signature_key)
        doctor.default_signature_key = sig_key

    try:
        with email_change:
            for k, v in data.items():
                col = field_map.get(k)
                if col is not None:
                    setattr(doctor, col, v)
            if institution_change and account is not None:
                institutions.set_account_institution(
                    db, idp, account, institution, actor=user.username,
                )
            commit(db)
    except EmailTaken:
        raise conflict("email_already_used")
    db.refresh(doctor)
    if active_change is not None and account is not None:
        _set_doctor_identity_active(idp, account, bool(active_change))
    # Drop superseded objects only after the new keys are committed — a failed
    # commit rolls back to old keys, so we must not delete them pre-commit.
    for key in superseded:
        delete_object(key)
    out = DoctorOut.model_validate(doctor)
    has_live = doctor.doctor_id in _doctors_with_live_invite(db, [doctor.doctor_id])
    return _attach_status(out, doctor, has_live_invite=has_live)


@router.delete("/{doctor_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_doctor(
    doctor_id: int,
    db: Session = Depends(db_dep),
    user: CurrentUser = Depends(require_role("admin", "sys-admin")),
    idp: IdentityProvider = Depends(get_identity_provider),
):
    # Soft delete — preserve FK references on past appointments/consultations.
    # The app commits first, then the identity goes inactive (D4, §3.4).
    doctor = db.get(Doctor, doctor_id)
    if not doctor:
        raise not_found("doctor_not_found")
    if doctor.active:
        # Deleting an inactive doctor again ends nothing new. Kratos's state
        # is still set below, in case an earlier write of it failed.
        doctor.active = False
        revoke_sessions_of(
            db, doctor.username, reason=auth_events.DOCTOR_DEACTIVATED, actor=user.username,
        )
        auth_events.record(
            db, auth_events.DOCTOR_DEACTIVATED, username=doctor.username,
            actor=user.username, detail={"doctor_id": doctor_id},
        )
        db.commit()
    account = db.get(Account, doctor.username)
    if account is not None:
        _set_doctor_identity_active(idp, account, False)
    return None


def _set_doctor_identity_active(idp: IdentityProvider, account: Account, active: bool) -> None:
    identity_id = account.kratos_identity_id
    if identity_id is None:
        return
    after_commit(
        f"set {account.username} {'active' if active else 'inactive'}",
        lambda: idp.set_active(identity_id, active),
    )
    if not active:
        # Inactive ends Kratos's sessions; Hydra's go separately.
        after_commit(
            f"revoke the sessions of {account.username}",
            lambda: idp.revoke_sessions(identity_id),
        )


@router.delete("/{doctor_id}/purge", status_code=status.HTTP_204_NO_CONTENT)
def purge_doctor(
    doctor_id: int,
    db: Session = Depends(db_dep),
    user: CurrentUser = Depends(require_role("admin", "sys-admin")),
    idp: IdentityProvider = Depends(get_identity_provider),
):
    """Hard-delete a *rejected* doctor record — the right-to-erasure path.

    Removes the Doctor row (cascading its invites), the backing Account,
    and the rubber-stamp object in S3. Restricted to rejected doctors
    (409 `doctor_not_rejected` otherwise) so it can never be used to wipe
    an active doctor with real clinical history; deactivation (soft
    delete) remains the path for those. Any later reapplication row that
    pointed here via previous_doctor_id is detached (FK ON DELETE SET NULL)
    rather than blocked.
    """
    doctor = db.get(Doctor, doctor_id)
    if not doctor:
        raise not_found("doctor_not_found")
    if doctor.rejected_at is None:
        raise conflict("doctor_not_rejected")

    stamp_key = doctor.rubber_stamp_key
    username = doctor.username
    # Deleting the account cascades to the doctor (doctor.username FK is
    # ON DELETE CASCADE), which in turn cascades to doctor_invites — one
    # ORM delete, no double-delete warning. Fall back to deleting the
    # doctor directly in the (shouldn't-happen) case the account is gone.
    account = db.get(Account, username)
    # Rejecting already deleted the identity; one is only left here if
    # the doctor predates that.
    identity_id = account.kratos_identity_id if account is not None else None
    auth_events.record(
        db, auth_events.DOCTOR_PURGED, username=username, identity_id=identity_id,
        actor=user.username, detail={"doctor_id": doctor_id},
    )
    if account is not None:
        db.delete(account)
    else:
        db.delete(doctor)
    db.commit()
    if identity_id is not None:
        _forget_identity(idp, identity_id, f"purged doctor {doctor_id}")
    # Best-effort object cleanup once the row is gone. A storage failure
    # here leaves an orphan object (harmless) but mustn't fail the purge.
    if stamp_key:
        try:
            delete_object(stamp_key)
        except Exception:
            _logger.exception("stamp object delete failed during purge: key=%s", stamp_key)
    _logger.info("doctor purged: id=%s username=%s", doctor_id, username)
    return None
