"""Operating-account management, shared by the two administrative roles.

An "operating account" is a person who is *only* an `accounts` row —
login email, derived username, display name, contact — and the Kratos
identity that holds their password (#220). Admins and healthworkers are
operating accounts; that single row is the whole person, so create /
edit / disable / delete on this surface is complete and correct.

Nobody types a password here (D28). Creating an account or resetting its
password issues a setup code (services/setup_codes.py), which the person
redeems to choose one in Kratos. The order of the app and Kratos writes,
and what happens when one fails, follows plan §3.4.

Doctors are deliberately NOT managed here. A doctor is two rows — the
`accounts` row plus a `doctors` row carrying the clinical profile,
signature, stamp, availability and approval state — and arrives through
an invite → self-fill → approve flow. These endpoints know nothing about
the second row, so a delete here would orphan it and a disable here would
write `accounts.disabled_at` while healthworker booking reads
`doctors.active`. Doctor lifecycle lives in `routers/doctors.py`. Doctors
still *appear* in the sys-admin roster, flagged `manageable=False`, so the
frontend can route the click to the real doctor editor.

The sys-admin singleton is excluded from every mutating path: disabling
or deleting the one ops account is a permanent lockout.

Who may touch what depends on the CALLER, not on a fixed list:

    sys-admin → admin, healthworker
    admin     → healthworker

That asymmetry is the security boundary. An admin who could create admin
accounts, or reset another admin's password, has promoted themselves to
sys-admin — so admin gets no reach over `admin` or `sys-admin` rows at
all, not even roster visibility. Every endpoint below derives its gate
from `manageable_roles()` so the rule is stated once rather than
re-implemented seven times (and so the eighth endpoint someone adds
inherits it).
"""
import logging
import uuid
from contextlib import nullcontext
from datetime import datetime, timezone

from fastapi import APIRouter, Body, Depends, Response, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session
from typing import Literal

from ..deps import CurrentUser, db_dep, require_role
from ..errors import conflict, forbidden, not_found, unprocessable
from ..models import (
    Account,
    AppointmentAttachment,
    CaptureSession,
    Doctor,
    DoctorAvailability,
    Institution,
    QueueEntry,
)
from ..schemas import (
    InstitutionRef,
    InstitutionSignInOut,
    InstitutionSignInResetOut,
    SetupCodeIn,
    SetupCodeOut,
)
from ..services import auth_events, institutions, setup_codes
from ..services.accounts import (
    FROM_EMAIL,
    EmailTaken,
    add_account,
    after_commit,
    commit,
    email_in_use,
    login_email_change,
    new_identity,
)
from ..services.credentials import NewEmail
from ..services.identity import IdentityError, IdentityProvider, get_identity_provider
from ..services.sessions import revoke_sessions


_logger = logging.getLogger("haputele.accounts")

router = APIRouter(prefix="/accounts", tags=["accounts"])

# The caller's role → the target roles it may create and mutate.
PERMITTED_TARGETS: dict[str, tuple[str, ...]] = {
    "sys-admin": ("admin", "healthworker"),
    "admin": ("healthworker",),
}

# Both administrative roles reach this surface; PERMITTED_TARGETS decides
# what each of them can actually do once inside.
admin_or_sysadmin = require_role("admin", "sys-admin")


def manageable_roles(user: CurrentUser) -> tuple[str, ...]:
    """Target roles this caller may create and mutate.

    Empty tuple for any role not listed — a fail-closed default, so a role
    added to the system later gets no account powers until someone opts it
    in explicitly.
    """
    return PERMITTED_TARGETS.get(user.role, ())


def _clean(value: str | None) -> str | None:
    """Trim a free-text profile field; empty/whitespace becomes NULL so the
    DB doesn't accumulate blank strings that the UI would render as empty."""
    if value is None:
        return None
    trimmed = value.strip()
    return trimmed or None


# ── roster ───────────────────────────────────────────────────────────


class AccountRow(BaseModel):
    username: str
    # The login email. None only for rows created before it was required
    # (Alembic 0020).
    email: str | None = None
    role: Literal["sys-admin", "admin", "healthworker", "doctor"]
    # Ops-managed profile (operating accounts only); None for doctors.
    fullName: str | None = None
    contact: str | None = None
    # Account-level soft-disable stamp. Always None for doctors (their
    # lifecycle is the `active` flag below, not this column).
    disabledAt: datetime | None
    # When the setup code given to this operating account expires, while
    # the account hasn't chosen a password: "awaiting setup" until then,
    # "setup expired" after. None once set up, and for doctors (whose
    # setup shows in the doctor surface).
    setupCodeExpiresAt: datetime | None = None
    # True only for rows THIS caller may mutate. The frontend uses it to
    # decide which rows show action buttons.
    manageable: bool
    # Populated only for doctor rows, mirroring `doctor.active`, so the
    # roster shows an accurate status for accounts whose lifecycle lives
    # in the /doctors surface rather than accounts.disabled_at.
    doctorActive: bool | None = None
    # Populated only for doctor rows — lets the frontend open the doctor's
    # full editor (GET /doctors/{id}) from the roster.
    doctorId: int | None = None
    # The institution the account belongs to (#261), if any.
    institution: InstitutionRef | None = None


def _visible_roles(user: CurrentUser) -> tuple[str, ...]:
    """Roles this caller may SEE in the roster.

    Sys-admin additionally sees doctors read-only, because its roster is
    the whole-platform view and the row is the entry point to the doctor
    editor. Admin sees healthworkers only — it already has a dedicated
    doctor surface at /doctors, and must not see admin or sys-admin rows.
    """
    roles = manageable_roles(user)
    if user.role == "sys-admin":
        return roles + ("doctor",)
    return roles


@router.get("", response_model=list[AccountRow])
def list_accounts(
    db: Session = Depends(db_dep),
    user: CurrentUser = Depends(admin_or_sysadmin),
) -> list[AccountRow]:
    """Roster of the accounts this caller may see. The sys-admin's own row
    is never listed — it manages itself from the System page."""
    visible = _visible_roles(user)
    if not visible:
        return []
    # One extra query for the doctor active/id, keyed by username, so the
    # roster build stays O(1) in round-trips regardless of account count.
    doctor_by_username = (
        {
            username: (active, doctor_id)
            for username, active, doctor_id in db.execute(
                select(Doctor.username, Doctor.active, Doctor.doctor_id)
            ).all()
        }
        if "doctor" in visible
        else {}
    )
    accounts = db.scalars(
        select(Account)
        .where(Account.role.in_(visible))
        .order_by(Account.role, Account.username)
    ).all()
    allowed = manageable_roles(user)
    institution_by_id = institutions.refs(db)
    rows: list[AccountRow] = []
    for a in accounts:
        doc = doctor_by_username.get(a.username) if a.role == "doctor" else None
        rows.append(
            AccountRow(
                username=a.username,
                email=a.email,
                role=a.role,
                fullName=a.full_name,
                contact=a.contact,
                disabledAt=a.disabled_at,
                setupCodeExpiresAt=_setup_pending(a),
                manageable=a.role in allowed,
                doctorActive=doc[0] if doc else None,
                doctorId=doc[1] if doc else None,
                institution=institution_by_id.get(a.institution_id) if a.institution_id else None,
            )
        )
    return rows


# ── creation ─────────────────────────────────────────────────────────


class AccountCreateIn(SetupCodeIn):
    # The login email. The username is derived from it (D23) and returned.
    # The person chooses a password with the setup code in the response,
    # or the one emailed when `emailSetupCode` is set (D25).
    email: NewEmail
    # Pydantic rejects a role outside the literal with a 422 before the
    # handler runs; the handler then decides whether THIS caller may create
    # that role (403). The two are different failures: "no such role" vs
    # "not yours to create".
    role: Literal["admin", "healthworker"]
    # Optional ops-managed profile captured at create time.
    fullName: str | None = None
    contact: str | None = None
    # The account's institution (#261). Omitted: the one whose email
    # domains include the email's, if any. null: none.
    institutionId: uuid.UUID | None = None


class AccountOut(BaseModel):
    username: str
    email: str
    role: Literal["admin", "healthworker"]
    # None if the account was created but Kratos couldn't issue the code:
    # reset the password to issue one.
    setup: SetupCodeOut | None = None
    institution: InstitutionRef | None = None


@router.post("", response_model=AccountOut, status_code=status.HTTP_201_CREATED)
def create_account(
    payload: AccountCreateIn,
    db: Session = Depends(db_dep),
    user: CurrentUser = Depends(admin_or_sysadmin),
    idp: IdentityProvider = Depends(get_identity_provider),
) -> AccountOut:
    """Create an operating account and its identity, and issue the setup
    code the person uses to choose a password (plan §3.3, §3.4)."""
    # The escalation gate: an admin creating an `admin` stops here.
    if payload.role not in manageable_roles(user):
        raise forbidden("cannot_manage_role")
    # Fast-path duplicate check; the unique index is authoritative against
    # races, and add_account / commit turn it into the same 422.
    if email_in_use(db, payload.email):
        raise unprocessable("email_taken")
    # Checked before Kratos is written, so an unknown one leaves nothing.
    institution_id = (
        _institution_id(institutions.for_account(db, payload.institutionId))
        if "institutionId" in payload.model_fields_set
        else FROM_EMAIL
    )
    try:
        # Kratos first; the identity is deleted again if the commit fails.
        with new_identity(idp, payload.email) as identity_id:
            account = add_account(
                db,
                email=payload.email,
                role=payload.role,
                kratos_identity_id=identity_id,
                full_name=_clean(payload.fullName),
                contact=_clean(payload.contact),
                institution_id=institution_id,
            )
            commit(db)
    except EmailTaken:
        raise unprocessable("email_taken")
    return AccountOut(
        username=account.username,
        email=payload.email,
        role=payload.role,
        setup=_issue_setup_code(
            db, idp, account, payload, reset=False, created=True, actor=user.username,
        ),
        institution=institutions.ref(db, account.institution_id),
    )


def _institution_id(institution: Institution | None) -> uuid.UUID | None:
    return institution.id if institution is not None else None


def _issue_setup_code(
    db: Session,
    idp: IdentityProvider,
    account: Account,
    payload: SetupCodeIn,
    *,
    reset: bool,
    created: bool = False,
    actor: str | None = None,
) -> SetupCodeOut | None:
    """Issue and hand over a setup code. On a create, a Kratos failure
    leaves the account without a code (None) rather than failing a request
    whose account already exists; elsewhere it's a 503."""
    try:
        code = setup_codes.issue(db, idp, account, actor=actor)
    except IdentityError:
        if not created:
            raise
        _logger.exception("account %s created without a setup code", account.username)
        return None
    return setup_codes.deliver(
        db,
        code,
        role=account.role,
        to=account.email,
        want_email=payload.emailSetupCode,
        template="setup_code",
        subject="Your password was reset" if reset else "Choose your password",
        context={"name": account.full_name, "reset": reset},
        tags={"kind": "account.setup_code", "username": account.username},
    )


def _setup_pending(account: Account) -> datetime | None:
    return account.setup_code_expires_at if account.role != "doctor" else None


# ── management (profile / password / disable / delete) ───────────────


def _manageable_account(db: Session, username: str, user: CurrentUser) -> Account:
    """Fetch an account and assert THIS caller may mutate it.

    404 `account_not_found` if it doesn't exist; 403 `cannot_manage_role`
    for anything outside the caller's permitted targets — doctors (use
    /doctors), the sys-admin singleton, and, for an admin caller, other
    admins. Centralised so every mutating endpoint enforces the same gate.
    """
    account = db.get(Account, username)
    if account is None:
        raise not_found("account_not_found")
    if account.role not in manageable_roles(user):
        raise forbidden("cannot_manage_role")
    return account


def _self_editable_account(db: Session, username: str, user: CurrentUser) -> Account:
    """Like `_manageable_account`, but also lets the signed-in sys-admin edit
    their OWN row (profile and login email). The sys-admin is excluded from
    the roster and from `manageable_roles`, so without this it couldn't.
    Its own password changes in Kratos's settings flow, like everyone's.

    Deliberately sys-admin only: admin self-service isn't part of this
    surface today, and widening it here would be an unrelated change.
    Reset / disable / enable / delete keep the stricter
    `_manageable_account` gate so the ops account can never lock itself out.
    """
    account = db.get(Account, username)
    if account is None:
        raise not_found("account_not_found")
    if account.role in manageable_roles(user):
        return account
    if user.role == "sys-admin" and account.username == user.username:
        return account
    raise forbidden("cannot_manage_role")


def _row(db: Session, account: Account, user: CurrentUser) -> AccountRow:
    return AccountRow(
        username=account.username,
        email=account.email,
        role=account.role,
        fullName=account.full_name,
        contact=account.contact,
        disabledAt=account.disabled_at,
        setupCodeExpiresAt=_setup_pending(account),
        manageable=account.role in manageable_roles(user),
        institution=institutions.ref(db, account.institution_id),
    )


class AccountUpdateIn(BaseModel):
    # Optional and only applied when present (PATCH semantics): an omitted
    # field is left untouched; an explicit "" clears a profile field to NULL.
    fullName: str | None = None
    contact: str | None = None
    # The login email: changing it changes how the user signs in, so the
    # admin must tell them. It can't be cleared. Changing it doesn't
    # change the institution.
    email: NewEmail | None = None
    # The account's institution (#261); null for none. The sys-admin's own
    # account can't have one (422 `institution_not_for_sysadmin`). A change
    # unlinks its institution sign-in (#262; Kratos down: 503, nothing
    # changed), and moving it into an institution that requires its own
    # sign-in signs it out.
    institutionId: uuid.UUID | None = None


@router.patch("/{username}", response_model=AccountRow)
def update_account(
    username: str,
    payload: AccountUpdateIn,
    db: Session = Depends(db_dep),
    user: CurrentUser = Depends(admin_or_sysadmin),
    idp: IdentityProvider = Depends(get_identity_provider),
) -> AccountRow:
    """Edit an operating account's login email and ops-managed profile
    (display name, contact); the sys-admin may also edit its own row.
    Username (the PK) and role are immutable here; the password is reset
    via reset-password and status via disable/enable."""
    account = _self_editable_account(db, username, user)
    fields = payload.model_dump(exclude_unset=True)
    if "email" in fields and payload.email is None:
        raise unprocessable("email_required")
    # Looked up before Kratos is written, so an unknown one, or one for the
    # sys-admin's own account, changes nothing.
    institution = (
        institutions.for_account(db, payload.institutionId) if "institutionId" in fields else None
    )
    if institution is not None:
        institutions.check_may_belong(account)
    # Kratos's copy of the email changes first, and changes back if the
    # commit fails (plan §3.4).
    email_change = (
        login_email_change(db, idp, account, payload.email)
        if payload.email is not None
        else nullcontext()
    )
    try:
        with email_change:
            if "fullName" in fields:
                account.full_name = _clean(payload.fullName)
            if "contact" in fields:
                account.contact = _clean(payload.contact)
            if "institutionId" in fields:
                institutions.set_account_institution(
                    db, idp, account, institution, actor=user.username,
                )
            commit(db)
    except EmailTaken:
        raise unprocessable("email_taken")
    db.refresh(account)
    return _row(db, account, user)


@router.post("/{username}/reset-password", response_model=SetupCodeOut)
def reset_password(
    username: str,
    payload: SetupCodeIn = Body(default_factory=SetupCodeIn),
    db: Session = Depends(db_dep),
    user: CurrentUser = Depends(admin_or_sysadmin),
    idp: IdentityProvider = Depends(get_identity_provider),
) -> SetupCodeOut:
    """Reset an operating account's password (plan §3.3): its sessions end
    and its password stops working at once, and it gets a setup code to
    choose a new one. The code is shown, to hand over in person, or emailed
    (never for admin accounts, D25).

    Kratos failing part-way is a 503 `identity_unavailable`: the person is
    already signed out, and retrying is safe."""
    account = _manageable_account(db, username, user)
    setup_codes.reset_credentials(db, idp, account, actor=user.username)
    setup = _issue_setup_code(db, idp, account, payload, reset=True, actor=user.username)
    assert setup is not None  # only a create returns None
    return setup


@router.post("/{username}/disable", response_model=AccountRow)
def disable_account(
    username: str,
    db: Session = Depends(db_dep),
    user: CurrentUser = Depends(admin_or_sysadmin),
    idp: IdentityProvider = Depends(get_identity_provider),
) -> AccountRow:
    """Soft-disable an operating account — blocks sign-in while preserving
    every record it created. Idempotent: disabling an already-disabled
    account leaves the original stamp untouched.

    The app commits first, ending the account's sessions; then the
    identity goes inactive, which ends its Kratos sessions. If Kratos
    fails the app still blocks the account, and the reconcile job (#222)
    catches Kratos up."""
    account = _manageable_account(db, username, user)
    if account.disabled_at is None:
        account.disabled_at = datetime.now(timezone.utc)
        revoke_sessions(account, reason=auth_events.ACCOUNT_DISABLED, actor=user.username)
        auth_events.record(db, auth_events.ACCOUNT_DISABLED, account=account, actor=user.username)
        db.commit()
        db.refresh(account)
    _set_identity_active(idp, account, False)
    return _row(db, account, user)


@router.post("/{username}/enable", response_model=AccountRow)
def enable_account(
    username: str,
    db: Session = Depends(db_dep),
    user: CurrentUser = Depends(admin_or_sysadmin),
    idp: IdentityProvider = Depends(get_identity_provider),
) -> AccountRow:
    """Re-enable a disabled operating account. Idempotent."""
    account = _manageable_account(db, username, user)
    if account.disabled_at is not None:
        account.disabled_at = None
        auth_events.record(db, auth_events.ACCOUNT_ENABLED, account=account, actor=user.username)
        db.commit()
        db.refresh(account)
    _set_identity_active(idp, account, True)
    return _row(db, account, user)


def _set_identity_active(idp: IdentityProvider, account: Account, active: bool) -> None:
    """After the commit; repeated on every call, so retrying a disable or
    enable also retries a Kratos write that failed the first time."""
    identity_id = account.kratos_identity_id
    if identity_id is not None:
        after_commit(
            f"set {account.username} {'active' if active else 'inactive'}",
            lambda: idp.set_active(identity_id, active),
        )


@router.post("/{username}/reset-institution-sign-in", response_model=InstitutionSignInResetOut)
def reset_institution_sign_in(
    username: str,
    db: Session = Depends(db_dep),
    user: CurrentUser = Depends(admin_or_sysadmin),
    idp: IdentityProvider = Depends(get_identity_provider),
) -> InstitutionSignInResetOut:
    """Unlink an operating account's institution sign-in (plan §9.3): the
    institution accounts linked to its identity are removed, the app
    forgets the one it accepted, so the next one it links and signs in
    with is accepted afresh, and every session ends (one may have come
    through a link that wasn't theirs). Its password is untouched.
    Kratos not answering is a 503 `identity_unavailable`, with the person
    already signed out of the app; retrying is safe."""
    account = _manageable_account(db, username, user)
    removed = institutions.reset_sign_in(db, idp, account, actor=user.username)
    return InstitutionSignInResetOut(removedProviders=removed)


@router.get("/{username}/institution-sign-in", response_model=InstitutionSignInOut)
def get_institution_sign_in(
    username: str,
    db: Session = Depends(db_dep),
    user: CurrentUser = Depends(admin_or_sysadmin),
    idp: IdentityProvider = Depends(get_identity_provider),
) -> InstitutionSignInOut:
    """Whether an operating account has linked its institution account
    (#273), for whoever manages it: one Kratos call, `unknown` if Kratos
    doesn't answer. Asked for apart from the roster, which would need a
    call per account."""
    account = _manageable_account(db, username, user)
    return InstitutionSignInOut(state=institutions.sign_in_state(db, idp, account))


def _account_is_referenced(db: Session, username: str) -> bool:
    """Whether any record pins this account via a RESTRICT foreign key.

    `accounts.username` is referenced by `doctor_availability.created_by`,
    `appointment_attachments.uploaded_by`, `queue_entries.created_by` and
    `capture_sessions.created_by`, none of which cascade — so a hard delete
    fails at the DB if any exist. We pre-check rather than let the
    IntegrityError surface as a 500.
    """
    for col in (
        DoctorAvailability.created_by,
        AppointmentAttachment.uploaded_by,
        QueueEntry.created_by,
        CaptureSession.created_by,
    ):
        if db.scalar(select(col).where(col == username).limit(1)) is not None:
            return True
    return False


@router.delete("/{username}", status_code=status.HTTP_204_NO_CONTENT)
def delete_account(
    username: str,
    db: Session = Depends(db_dep),
    user: CurrentUser = Depends(admin_or_sysadmin),
    idp: IdentityProvider = Depends(get_identity_provider),
) -> Response:
    """Hard-delete an operating account and then its identity. Refuses
    (409 `account_in_use`) if the account is FK-referenced by data it
    created — disable it instead. If the identity delete fails, the
    orphan maps to no account, so it can't sign in; reconcile removes it."""
    account = _manageable_account(db, username, user)
    if _account_is_referenced(db, username):
        raise conflict("account_in_use")
    identity_id = account.kratos_identity_id
    auth_events.record(
        db, auth_events.ACCOUNT_DELETED, account=account, actor=user.username,
        detail={"role": account.role},
    )
    db.delete(account)
    db.commit()
    if identity_id is not None:
        after_commit(f"delete the identity of {username}", lambda: idp.delete(identity_id))
    return Response(status_code=status.HTTP_204_NO_CONTENT)
