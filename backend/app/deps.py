from dataclasses import dataclass
from typing import Annotated

import jwt
from fastapi import Depends, Header, Request, Security
from fastapi.security import APIKeyCookie
from sqlalchemy.orm import Session

from .config import settings
from .database import get_db
from .errors import forbidden, unauthorized
from .models import Account
from .security import (
    CSRF_COOKIE_NAME,
    CSRF_HEADER_NAME,
    SESSION_COOKIE_NAME,
    SESSION_TOKEN_TYPE,
    csrf_tokens_match,
    decode_token,
)
from .services.oidc import app_origin


# RFC 7231 §4.2.1 — GET/HEAD/OPTIONS are idempotent and side-effect-free,
# so CSRF protection only kicks in on state-changing verbs. (TRACE is
# similarly safe but FastAPI routes don't expose it.)
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_session_cookie = APIKeyCookie(
    name=SESSION_COOKIE_NAME,
    scheme_name="SessionCookie",
    description="HttpOnly session cookie set by POST /auth/login.",
    auto_error=False,
)


@dataclass
class CurrentUser:
    username: str
    role: str  # 'admin' | 'doctor' | 'healthworker' | 'sys-admin'


def _allowed_origins() -> set[str]:
    """Origins whose pages may write to the API: the app's own (the OIDC
    callback's, where its cookies live) and any configured for CORS."""
    origins = {o.strip().rstrip("/") for o in settings.CORS_ALLOW_ORIGINS.split(",") if o.strip()}
    origins.add(app_origin())
    return origins


def _from_another_site(request: Request) -> bool:
    """Plan §2.5: a browser says where an unsafe request comes from.

    `Sec-Fetch-Site: cross-site` is refused outright. `same-site` isn't,
    because dev serves the API from another port of localhost. A present
    `Origin` must be one of `_allowed_origins`. Requests with neither
    header (curl, the tests, older browsers) rely on the token check.
    """
    if request.headers.get("sec-fetch-site") == "cross-site":
        return True
    origin = request.headers.get("origin")
    return origin is not None and origin.rstrip("/") not in _allowed_origins()


def _verify_csrf_for_unsafe(request: Request, header_value: str | None) -> None:
    """Double-submit CSRF check.

    The session JWT is HttpOnly so JS can't read it directly, but the
    browser still sends it on cross-site requests within the SameSite
    constraints. A second token — readable by the page's JS and stored in
    a sibling cookie — has to round-trip through `X-CSRF-Token`. A
    cross-origin attacker can't read the cookie, so the request fails.
    """
    if request.method in _SAFE_METHODS:
        return
    if _from_another_site(request):
        raise forbidden("csrf_failed")
    cookie_value = request.cookies.get(CSRF_COOKIE_NAME)
    if not csrf_tokens_match(cookie_value, header_value):
        raise forbidden("csrf_failed")


def db_dep(db: Session = Depends(get_db)) -> Session:
    return db


def require_csrf(
    request: Request,
    csrf_token: Annotated[str | None, Header(alias=CSRF_HEADER_NAME)] = None,
) -> None:
    """The CSRF check alone, for the one route that must work without a
    valid session: logout. A revoked session still has to be able to clear
    its cookies."""
    _verify_csrf_for_unsafe(request, csrf_token)


def current_user(
    request: Request,
    token: Annotated[str | None, Security(_session_cookie)],
    csrf_token: Annotated[str | None, Header(alias=CSRF_HEADER_NAME)] = None,
    db: Session = Depends(db_dep),
) -> CurrentUser:
    if not token:
        raise unauthorized("missing_token")
    try:
        payload = decode_token(token, typ=SESSION_TOKEN_TYPE)
    except jwt.ExpiredSignatureError:
        raise unauthorized("token_expired")
    except jwt.PyJWTError:
        raise unauthorized("invalid_token")
    sub = payload.get("sub")
    role = payload.get("role")
    sv = payload.get("sv")
    # A token without `sv` predates revocable sessions: treat it as invalid.
    # `type(...) is int`, because bool is a subclass of int and True == 1.
    if not sub or not role or type(sv) is not int:
        raise unauthorized("invalid_token")
    # One primary-key read per request ends the session as soon as the
    # account is deleted, disabled or given another role, or its
    # session_version is bumped (services/sessions.py).
    account = db.get(Account, sub)
    if (
        account is None
        or account.role != role
        or account.disabled_at is not None
        or account.session_version != sv
    ):
        raise unauthorized("session_revoked")
    _verify_csrf_for_unsafe(request, csrf_token)
    return CurrentUser(username=sub, role=role)


def require_role(*roles: str):
    def dep(user: CurrentUser = Depends(current_user)) -> CurrentUser:
        if user.role not in roles:
            raise forbidden()
        return user

    return dep

