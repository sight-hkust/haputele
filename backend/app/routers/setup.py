"""First-run setup (plan §3.8, D29). The routes are public: the setup token
in each request body is the only credential, and it names the sys-admin.
Nobody is signed in here; the sys-admin signs in through Kratos.

    unclaimed ──POST /setup/claim──▶ claimed ──sys-admin's first sign-in──▶ ready

- `GET /setup/status`: the state, and until setup is complete, whether
  Kratos and the OIDC client are ready. Open in every state.
- `POST /setup/verify-token`: checks the token, so the wizard fails fast.
- `POST /setup/claim`: the institute settings and the sys-admin's email.
  Creates the password-less identity, the account, and a setup code that's
  shown once, never emailed (D25).
- `POST /setup/reissue`: while claimed, a new code, optionally for a
  corrected email. The token lasts until the sys-admin first signs in, so
  a lost code or a typo needs no shell access.

SetupRequiredMiddleware opens these until setup is complete; after that
every route here but `/setup/status` answers 409 setup_already_completed.
`services/first_run.py` holds the shared rules; the callback completes
setup (routers/auth.py).

TODO: rate-limit the token checks at 5 requests/minute/IP. No rate-limit
middleware exists in this codebase today (CURRENT_INFRA.md §7). Surface
this to ops before exposing /setup to the public internet.
"""
import logging
import time
from datetime import datetime, timezone
from threading import Lock
from typing import Literal, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy.orm import Session

from ..config import settings
from ..deps import db_dep
from ..errors import conflict, unauthorized, unprocessable
from ..models import Account, SystemConfig
from ..schemas import SetupCodeOut
from ..services import auth_events, first_run, setup_codes
from ..services.accounts import EmailTaken, add_account, change_email, commit, email_in_use, new_identity
from ..services.credentials import NewEmail
from ..services.identity import IdentityError, IdentityProvider, get_identity_provider
from ..services.oidc import HydraAdmin, get_hydra_admin
from ..services.system_config import get_system_config, reload_system_config


_logger = logging.getLogger("haputele.setup")

router = APIRouter(prefix="/setup", tags=["setup"])

ACTOR = auth_events.ACTOR_SETUP_TOKEN


# ── schemas ─────────────────────────────────────────────────────────

class SetupStatusOut(BaseModel):
    state: Literal["unclaimed", "claimed", "ready"]
    # Claimed or ready: the institute settings and the sys-admin exist.
    initialized: bool
    # Until setup is complete: whether Kratos's admin API answers and the
    # OIDC client is registered. The wizard won't claim until both are, so
    # a claim can't fail half way on a stack that's still starting. None
    # once setup is complete.
    kratosReady: Optional[bool] = None
    oidcClientReady: Optional[bool] = None


class VerifyTokenIn(BaseModel):
    token: str = Field(min_length=1)


class VerifyTokenOut(BaseModel):
    state: Literal["unclaimed", "claimed"]


class SysAdminIn(BaseModel):
    # The login email; the username is derived from it (D23). No password:
    # the sys-admin chooses one in Kratos with the setup code (D28).
    email: NewEmail


class InstituteIdentityIn(BaseModel):
    name: str = Field(min_length=1)
    addressLines: list[str] = Field(min_length=1)
    contactPhone: str = Field(min_length=1)
    contactEmail: EmailStr


class ClaimIn(BaseModel):
    token: str = Field(min_length=1)
    sysAdmin: SysAdminIn
    instituteIdentity: InstituteIdentityIn
    appTimezone: str = Field(min_length=1)
    exportTimezone: str = Field(min_length=1)
    masterConsentVersion: str = Field(min_length=1)


class ReissueIn(BaseModel):
    token: str = Field(min_length=1)
    # A corrected login email for the sys-admin; omit to keep it.
    email: Optional[NewEmail] = None


class SysAdminSetupOut(BaseModel):
    username: str
    email: str
    # Shown once, never emailed (D25). Null only if the claim committed but
    # Kratos couldn't issue a code: `POST /setup/reissue` issues one.
    setup: Optional[SetupCodeOut] = None


# ── routes ──────────────────────────────────────────────────────────

@router.get("/status", response_model=SetupStatusOut)
def setup_status(
    idp: IdentityProvider = Depends(get_identity_provider),
    hydra: HydraAdmin = Depends(get_hydra_admin),
) -> SetupStatusOut:
    cfg = get_system_config()
    out = SetupStatusOut(state=cfg.state, initialized=cfg.is_initialized)
    if cfg.state != "ready":
        out.kratosReady, out.oidcClientReady = _services_ready(idp, hydra)
    return out


@router.post("/verify-token", response_model=VerifyTokenOut)
def verify_token(body: VerifyTokenIn, db: Session = Depends(db_dep)) -> VerifyTokenOut:
    """Check the token before the wizard's long form. Sets nothing: the
    wizard keeps the token in memory and sends it with each call."""
    _require_token(db, body.token)
    state = get_system_config().state
    if state == "ready":  # the gate answers first; a stale process might not
        raise conflict("setup_already_completed")
    return VerifyTokenOut(state=state)


@router.post("/claim", response_model=SysAdminSetupOut, status_code=201)
def claim(
    body: ClaimIn,
    db: Session = Depends(db_dep),
    idp: IdentityProvider = Depends(get_identity_provider),
) -> SysAdminSetupOut:
    """Name the sys-admin and save the institute settings (§3.8).

    The identity first, then one transaction for the account and the
    settings, deleting the identity if that fails (§3.4); then a setup
    code. A retried claim finds the identity a failed one left and
    replaces it. The token stays valid until the sys-admin first signs in.

    It holds the setup lock (`first_run.setup_lock`) throughout, so claims
    run one at a time: a second one waits, then finds the system claimed.
    Otherwise it could take the first one's new identity, not yet held by
    an account, for a leftover and delete it.
    """
    if get_system_config().state != "unclaimed":
        raise conflict("setup_already_claimed")
    _require_token(db, body.token)
    institute = body.instituteIdentity
    address_lines = [line.strip() for line in institute.addressLines if line.strip()]
    if not address_lines:
        raise unprocessable("setup_address_required")
    if not institute.name.strip():
        raise unprocessable("setup_institute_name_required")
    if not institute.contactPhone.strip():
        raise unprocessable("setup_institute_phone_required")
    for zone in (body.appTimezone, body.exportTimezone):
        _require_timezone(zone)
    with first_run.setup_lock():
        return _claim(db, idp, body, address_lines)


def _claim(
    db: Session, idp: IdentityProvider, body: ClaimIn, address_lines: list[str],
) -> SysAdminSetupOut:
    institute = body.instituteIdentity
    cfg = db.get(SystemConfig, 1, with_for_update=True, populate_existing=True)
    if cfg is None:
        # 0006 inserts id=1; defensive against a hand-edited database.
        cfg = SystemConfig(id=1)
        db.add(cfg)
    elif cfg.initialized_at is not None:
        raise conflict("setup_already_claimed")
    email = body.sysAdmin.email
    # Accounts exist before setup only in a hand-edited database.
    if email_in_use(db, email):
        raise unprocessable("setup_email_taken")
    _make_room(db, idp, email)
    try:
        with new_identity(idp, email) as identity_id:
            account = add_account(
                db, email=email, role=first_run.SYSADMIN_ROLE, kratos_identity_id=identity_id,
            )
            now = datetime.now(timezone.utc)
            cfg.initialized_at = now
            cfg.institute_name = institute.name.strip()
            cfg.institute_address_lines = address_lines
            cfg.institute_contact_phone = institute.contactPhone.strip()
            cfg.institute_contact_email = str(institute.contactEmail)
            cfg.app_timezone = body.appTimezone
            cfg.export_timezone = body.exportTimezone
            cfg.master_consent_version = body.masterConsentVersion
            cfg.updated_at = now
            auth_events.record(db, auth_events.SETUP_CLAIMED, account=account, actor=ACTOR)
            commit(db)
    except EmailTaken:
        raise unprocessable("setup_email_taken")
    reload_system_config(db)
    _logger.info("setup claimed: sys-admin %s", account.username)
    return SysAdminSetupOut(
        username=account.username, email=email, setup=_issue_or_none(db, idp, account),
    )


@router.post("/reissue", response_model=SysAdminSetupOut)
def reissue(
    body: ReissueIn,
    db: Session = Depends(db_dep),
    idp: IdentityProvider = Depends(get_identity_provider),
) -> SysAdminSetupOut:
    """A new setup code for the sys-admin while the system is claimed,
    optionally for a corrected email. Earlier codes stop working, and so
    does any password chosen with them: the identity is replaced, as in a
    reset (§3.3).

    It holds the setup lock throughout and checks the state and token
    again under it, so it runs before or after the sys-admin's first
    sign-in completes setup, never during it, and one at a time. A
    sign-in through the identity it replaced doesn't complete setup
    (`first_run.complete_on_sign_in`).

    If Kratos fails part way, the request fails and a retry converges: it
    first clears an identity under the sys-admin's email that no account
    holds, such as one a timed-out create left.
    """
    if get_system_config().state != "claimed":
        raise conflict("setup_not_claimed")
    _require_token(db, body.token)
    with first_run.setup_lock():
        return _reissue(db, idp, body)


def _reissue(db: Session, idp: IdentityProvider, body: ReissueIn) -> SysAdminSetupOut:
    cfg = db.get(SystemConfig, 1, populate_existing=True)
    if cfg is None or cfg.initialized_at is None:
        raise conflict("setup_not_claimed")
    if cfg.setup_completed_at is not None:
        raise conflict("setup_already_completed")
    _require_token(db, body.token)
    candidates = first_run.sysadmins(db)
    if len(candidates) != 1:
        # A claimed system has exactly the one the claim created.
        _logger.error("claimed system with %d sys-admin accounts", len(candidates))
        raise conflict("setup_sysadmin_missing")
    account = candidates[0]
    email = body.email or account.email
    if email is None:
        raise unprocessable("setup_email_required")
    if email != account.email and email_in_use(db, email, username=account.username):
        raise unprocessable("setup_email_taken")
    _make_room(db, idp, email, keep=account.kratos_identity_id)
    if email != account.email:
        # The app's copy, committed with the reset's first commit; the
        # identity is replaced next, with this email.
        change_email(db, account, email)
    try:
        setup_codes.reset_credentials(db, idp, account, actor=ACTOR)
    except EmailTaken:
        # The app's email index (another account committed the email), or
        # Kratos: an identity made since _make_room, not by a setup
        # request (they wait for the lock).
        if email_in_use(db, email, username=account.username):
            raise unprocessable("setup_email_taken")
        raise conflict("setup_busy")
    code = setup_codes.issue(db, idp, account, actor=ACTOR)
    _logger.info("setup code re-issued for sys-admin %s", account.username)
    return SysAdminSetupOut(
        username=account.username, email=account.email or "", setup=setup_codes.shown(code),
    )


# ── helpers ─────────────────────────────────────────────────────────

# Readiness is cached briefly. /setup/status is public, and every page load
# before setup completes asks for it (the auth bootstrap, /, /login and the
# wizard's poll), so uncached, a Kratos or Hydra that hangs would hold a
# worker for each request. One request checks at a time; the others answer
# with the last result.
READINESS_TTL_SECONDS = 3.0
_readiness_lock = Lock()
_readiness: tuple[float, bool, bool] | None = None


def _services_ready(idp: IdentityProvider, hydra: HydraAdmin) -> tuple[bool, bool]:
    global _readiness
    cached = _readiness
    if cached is not None and time.monotonic() - cached[0] < READINESS_TTL_SECONDS:
        return cached[1], cached[2]
    if not _readiness_lock.acquire(blocking=cached is None):
        assert cached is not None
        return cached[1], cached[2]
    try:
        cached = _readiness
        if cached is not None and time.monotonic() - cached[0] < READINESS_TTL_SECONDS:
            return cached[1], cached[2]  # checked while this request waited
        kratos = idp.ready()
        oidc_client = hydra.client_registered(settings.OIDC_CLIENT_ID)
        _readiness = (time.monotonic(), kratos, oidc_client)
        return kratos, oidc_client
    finally:
        _readiness_lock.release()


def clear_readiness_cache() -> None:
    """For tests."""
    global _readiness
    _readiness = None


def _require_token(db: Session, token: str) -> None:
    if not first_run.token_is_live(db, token.strip()):
        raise unauthorized("setup_token_invalid")


def _require_timezone(zone: str) -> None:
    try:
        ZoneInfo(zone)
    except (ZoneInfoNotFoundError, ValueError):
        raise unprocessable("setup_timezone_invalid", timezone=zone)


def _make_room(
    db: Session, idp: IdentityProvider, email: str, *, keep=None,
) -> None:
    try:
        first_run.clear_leftover_identity(db, idp, email, keep=keep)
    except first_run.EmailHeld:
        raise unprocessable("setup_email_taken")


def _issue_or_none(db: Session, idp: IdentityProvider, account: Account) -> Optional[SetupCodeOut]:
    """The sys-admin's first code. A Kratos failure here leaves the claim
    standing; the wizard offers `/setup/reissue`."""
    try:
        return setup_codes.shown(setup_codes.issue(db, idp, account, actor=ACTOR))
    except IdentityError:
        _logger.exception("setup claimed, but the sys-admin's setup code couldn't be issued")
        return None
