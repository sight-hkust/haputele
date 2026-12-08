"""First-run setup wizard endpoints. All routes are public — no Authorization
required — because the system has no accounts to authenticate against until
initialization completes.

The SetupRequiredMiddleware guards these in the opposite direction: once
system_config.initialized_at IS NOT NULL, all /setup/* routes except
/setup/status return 409 setup_already_completed.

TODO: rate-limit POST /setup/verify-token at 5 requests/minute/IP. No
rate-limit middleware exists in this codebase today (CURRENT_INFRA.md §7).
Surface this to ops before exposing /setup to the public internet.
"""
import hashlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated, Literal

import jwt
from fastapi import APIRouter, Depends, Response, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import settings
from ..deps import db_dep
from ..errors import conflict, unauthorized, unprocessable
from ..models import SetupToken, SystemConfig
from ..security import (
    SETUP_TOKEN_TYPE,
    create_token,
    decode_token,
    generate_csrf_token,
    hash_password,
    set_session_cookies,
)
from ..services.accounts import EmailTaken, add_account, email_in_use
from ..services.credentials import NewEmail, NewPassword
from ..services.system_config import get_system_config, reload_system_config


router = APIRouter(prefix="/setup", tags=["setup"])

SETUP_TOKEN_FILE = Path("/data/setup-token")
SETUP_JWT_TTL_MIN = 15
SETUP_JWT_SUBJECT = "setup"
SETUP_JWT_ROLE = "setup"
SYSADMIN_ROLE = "sys-admin"
_setup_bearer = HTTPBearer(
    scheme_name="SetupBearer",
    description="Short-lived bearer token returned by POST /setup/verify-token.",
    auto_error=False,
)


# ── helpers ─────────────────────────────────────────────────────────

def _sha256(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _mint_setup_session() -> tuple[str, datetime]:
    expires = datetime.now(timezone.utc) + timedelta(minutes=SETUP_JWT_TTL_MIN)
    token = jwt.encode(
        {"sub": SETUP_JWT_SUBJECT, "role": SETUP_JWT_ROLE, "typ": SETUP_TOKEN_TYPE, "exp": expires},
        settings.JWT_SECRET,
        algorithm=settings.JWT_ALG,
    )
    return token, expires


def _require_setup_session(
    credentials: Annotated[
        HTTPAuthorizationCredentials | None,
        Security(_setup_bearer),
    ],
) -> None:
    """Bearer-token check for the setup-session JWT.

    The token comes back from POST /setup/verify-token in the response
    body and is held in the wizard's React state — never a cookie. That
    keeps the setup flow free of CSRF concerns (browsers don't auto-send
    Authorization headers, only cookies) and removes the cookie-desync
    window that bit us under page-refresh + multi-tab churn. The post-init
    /auth/* flow keeps cookie-based auth + double-submit CSRF unchanged.
    """
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise unauthorized("setup_session_invalid")
    token = credentials.credentials.strip()
    if not token:
        raise unauthorized("setup_session_invalid")
    try:
        payload = decode_token(token, typ=SETUP_TOKEN_TYPE)
    except jwt.ExpiredSignatureError:
        raise unauthorized("setup_session_invalid")
    except jwt.PyJWTError:
        raise unauthorized("setup_session_invalid")
    if payload.get("sub") != SETUP_JWT_SUBJECT or payload.get("role") != SETUP_JWT_ROLE:
        raise unauthorized("setup_session_invalid")


# ── schemas ─────────────────────────────────────────────────────────

class VerifyTokenIn(BaseModel):
    token: str = Field(min_length=1)


# The setup-session JWT is delivered in the body — the wizard stashes it
# in React state and sends it back as `Authorization: Bearer <token>` on
# /setup/initialize. No cookies are set by this endpoint.
class VerifyTokenOut(BaseModel):
    expiresAt: datetime
    setupSessionToken: str


class SysAdminIn(BaseModel):
    # The login email; the username is derived from it (D23) and returned.
    email: NewEmail
    password: NewPassword


class InstituteIdentityIn(BaseModel):
    name: str = Field(min_length=1)
    addressLines: list[str] = Field(min_length=1)
    contactPhone: str = Field(min_length=1)
    contactEmail: EmailStr


class InitializeIn(BaseModel):
    sysAdmin: SysAdminIn
    instituteIdentity: InstituteIdentityIn
    appTimezone: str = Field(min_length=1)
    exportTimezone: str = Field(min_length=1)
    masterConsentVersion: str = Field(min_length=1)


class InitializeOut(BaseModel):
    ok: bool
    username: str
    email: str
    role: Literal["sys-admin"]
    expiresAt: datetime


class SetupStatusOut(BaseModel):
    initialized: bool


# ── routes ──────────────────────────────────────────────────────────

@router.get("/status", response_model=SetupStatusOut)
def setup_status() -> SetupStatusOut:
    return SetupStatusOut(initialized=get_system_config().is_initialized)


@router.post("/verify-token", response_model=VerifyTokenOut)
def verify_token(
    body: VerifyTokenIn,
    db: Session = Depends(db_dep),
) -> VerifyTokenOut:
    # Defensive — the middleware also guards this.
    if get_system_config().is_initialized:
        raise conflict("setup_already_completed")

    row = db.scalar(
        select(SetupToken).where(SetupToken.token_hash == _sha256(body.token))
    )
    if row is None or row.consumed_at is not None:
        raise unauthorized("setup_token_invalid")

    token, expires = _mint_setup_session()
    return VerifyTokenOut(expiresAt=expires, setupSessionToken=token)


@router.post("/initialize", response_model=InitializeOut, status_code=201)
def initialize(
    body: InitializeIn,
    response: Response,
    db: Session = Depends(db_dep),
    _auth: None = Depends(_require_setup_session),
) -> InitializeOut:
    if get_system_config().is_initialized:
        raise conflict("setup_already_completed")

    # Credential rules are enforced by the NewEmail / NewPassword types on
    # SysAdminIn — Pydantic has already rejected a bad payload before we get
    # here, so there is no imperative validate call to forget.

    # Block obviously-empty institute identity fields.
    addr_lines = [s for s in body.instituteIdentity.addressLines if s.strip()]
    if not addr_lines:
        raise unprocessable("setup_address_required")
    if not body.instituteIdentity.name.strip():
        raise unprocessable("setup_institute_name_required")
    if not body.instituteIdentity.contactPhone.strip():
        raise unprocessable("setup_institute_phone_required")

    # Accounts can exist before setup only in a hand-edited DB; a pre-check
    # still yields a stable 422 instead of an IntegrityError.
    if email_in_use(db, body.sysAdmin.email):
        raise unprocessable("email_taken")
    try:
        sysadmin = add_account(
            db,
            email=body.sysAdmin.email,
            role=SYSADMIN_ROLE,
            password_hash=hash_password(body.sysAdmin.password),
        )
    except EmailTaken:
        raise unprocessable("email_taken")

    cfg = db.get(SystemConfig, 1)
    if cfg is None:
        # 0006 inserts id=1; defensive against a hand-edited DB.
        cfg = SystemConfig(id=1)
        db.add(cfg)
    now = datetime.now(timezone.utc)
    cfg.initialized_at = now
    cfg.institute_name = body.instituteIdentity.name.strip()
    cfg.institute_address_lines = addr_lines
    cfg.institute_contact_phone = body.instituteIdentity.contactPhone.strip()
    cfg.institute_contact_email = str(body.instituteIdentity.contactEmail)
    cfg.app_timezone = body.appTimezone
    cfg.export_timezone = body.exportTimezone
    cfg.master_consent_version = body.masterConsentVersion
    cfg.updated_at = now

    # Consume every unconsumed setup token (there should only be one,
    # but the bootstrap script enforces "single live token" — be safe).
    unconsumed = db.scalars(
        select(SetupToken).where(SetupToken.consumed_at.is_(None))
    ).all()
    if not unconsumed:
        # The setup-session JWT was minted from a valid token, so this is
        # unreachable in practice — defensive only.
        raise conflict("setup_token_missing")
    for t in unconsumed:
        t.consumed_at = now

    db.commit()

    # File is operator convenience; hash already consumed in DB so the
    # security boundary is closed regardless of whether the unlink works.
    try:
        SETUP_TOKEN_FILE.unlink(missing_ok=True)
    except OSError:
        pass

    reload_system_config(db)
    # Hand the wizard off into an authenticated sys-admin session by
    # minting the real session+csrf cookie pair on this response. No
    # setup cookies exist to clear — the setup flow's JWT lives in a
    # bearer header, not a cookie. Post-commit cookie write: a cookie-
    # mint failure here leaves the system initialized and the operator
    # able to recover via POST /auth/login. Cookies aren't part of the
    # DB transaction, so we don't try to roll back.
    session_token, expires_at = create_token(
        sysadmin.username, SYSADMIN_ROLE, sysadmin.session_version,
    )
    set_session_cookies(
        response,
        session_token=session_token,
        csrf_token=generate_csrf_token(),
        max_age_seconds=settings.JWT_EXPIRE_MIN * 60,
    )
    return InitializeOut(
        ok=True,
        username=sysadmin.username,
        email=body.sysAdmin.email,
        role=SYSADMIN_ROLE,
        expiresAt=expires_at,
    )
