import hmac
import secrets
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import bcrypt
import jwt
from fastapi import Response

from .config import settings


SESSION_COOKIE_NAME = "session"
# The CSRF cookie is intentionally NOT HttpOnly — the frontend reads it
# via document.cookie and echoes it back in `X-CSRF-Token`. Safe because
# same-origin policy keeps cross-origin JS from reading it.
# The setup flow does NOT use a cookie at all: its JWT travels in the
# verify-token response body and rides back as `Authorization: Bearer`
# on /setup/initialize. See routers/setup.py for the lifecycle.
CSRF_COOKIE_NAME = "csrf_token"
CSRF_HEADER_NAME = "X-CSRF-Token"


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


# bcrypt's own input limit. 5.0 turns input past 72 UTF-8 bytes into a
# ValueError; 4.x silently hashed only the first 72 bytes. New passwords are
# capped at the same figure in services/credentials.py, but this constant is
# the 4.x-compatibility figure and stays 72 even if that policy ever loosens.
_BCRYPT_MAX_PASSWORD_BYTES = 72


def verify_password(password: str, hashed: str) -> bool:
    encoded = password.encode("utf-8")
    try:
        return bcrypt.checkpw(encoded, hashed.encode("utf-8"))
    except ValueError:
        # bcrypt 5.0 lands here for passwords over 72 UTF-8 bytes. Accounts
        # created before the upgrade can only hold a hash of the truncated
        # form (4.x never stored anything longer), so a long input retries
        # against exactly the bytes 4.x would have hashed — delete this
        # fallback and every pre-upgrade >72-byte password locks its owner
        # out for good. Inputs within 72 bytes keep the old behaviour:
        # ValueError there means a malformed stored hash, not a long one.
        if len(encoded) > _BCRYPT_MAX_PASSWORD_BYTES:
            try:
                truncated = encoded[:_BCRYPT_MAX_PASSWORD_BYTES]
                return bcrypt.checkpw(truncated, hashed.encode("utf-8"))
            except (ValueError, TypeError):
                return False
        return False
    except TypeError:
        return False


# Every token this app signs with JWT_SECRET names its purpose in `typ`, and
# each decoder demands its own, so one kind of token can't stand in for
# another: a setup JWT is never a session, and a session never a setup JWT.
SESSION_TOKEN_TYPE = "session"
SETUP_TOKEN_TYPE = "setup"
# The sign-in in progress between GET /auth/login and the callback (§2.2).
OIDC_TX_TOKEN_TYPE = "oidc_tx"


def create_token(
    subject: str,
    role: str,
    session_version: int,
    *,
    expires_at: datetime | None = None,
) -> tuple[str, datetime]:
    """Mint a session JWT. `session_version` is the account's current
    `accounts.session_version`; `current_user` rejects the token once the
    column moves on.

    The token lasts JWT_EXPIRE_MIN, or until `expires_at` if that's sooner:
    the callback passes the Kratos sign-in's auth_time plus the Kratos
    session lifespan, so an app session never outlives it (D9)."""
    expires = datetime.now(timezone.utc) + timedelta(minutes=settings.JWT_EXPIRE_MIN)
    if expires_at is not None and expires_at < expires:
        expires = expires_at
    payload = {
        "sub": subject,
        "role": role,
        "sv": session_version,
        "typ": SESSION_TOKEN_TYPE,
        "exp": expires,
    }
    token = jwt.encode(payload, settings.JWT_SECRET, algorithm=settings.JWT_ALG)
    return token, expires


def decode_token(token: str, *, typ: str) -> dict:
    """Verify signature and expiry, and that the token is of type `typ`.
    Raises a `jwt.PyJWTError` subclass otherwise.

    `exp`, `sub` and `typ` are required: PyJWT checks `exp` only when it is
    present, so a token without one would otherwise never expire."""
    payload = jwt.decode(
        token,
        settings.JWT_SECRET,
        algorithms=[settings.JWT_ALG],
        options={"require": ["exp", "sub", "typ"]},
    )
    if payload.get("typ") != typ:
        raise jwt.InvalidTokenError(f"expected a {typ} token")
    return payload


def generate_csrf_token() -> str:
    return secrets.token_urlsafe(32)


def csrf_tokens_match(cookie_value: str | None, header_value: str | None) -> bool:
    if not cookie_value or not header_value:
        return False
    return hmac.compare_digest(cookie_value, header_value)


def set_session_cookies(
    response: Response,
    *,
    session_token: str,
    csrf_token: str,
    max_age_seconds: int,
) -> None:
    """Write the session JWT (HttpOnly) and CSRF token (readable) pair.

    Both cookies use the same lifetime so they expire together — a half-
    expired pair would fail every CSRF check until the user logs in again.
    """
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=session_token,
        max_age=max_age_seconds,
        httponly=True,
        secure=settings.COOKIE_SECURE,
        samesite=settings.COOKIE_SAMESITE,
        domain=settings.COOKIE_DOMAIN or None,
        path="/",
    )
    response.set_cookie(
        key=CSRF_COOKIE_NAME,
        value=csrf_token,
        max_age=max_age_seconds,
        httponly=False,
        secure=settings.COOKIE_SECURE,
        samesite=settings.COOKIE_SAMESITE,
        domain=settings.COOKIE_DOMAIN or None,
        path="/",
    )


def clear_session_cookies(response: Response) -> None:
    # `delete_cookie` issues a Set-Cookie with Max-Age=0; the domain/path
    # must match the original `set_cookie` call exactly or browsers ignore
    # the deletion silently.
    for name in (SESSION_COOKIE_NAME, CSRF_COOKIE_NAME):
        response.delete_cookie(
            key=name,
            path="/",
            domain=settings.COOKIE_DOMAIN or None,
        )
    response.delete_cookie(
        key=OIDC_IDT_COOKIE_NAME,
        path=oidc_cookie_path(),
        domain=settings.COOKIE_DOMAIN or None,
    )


# ── Signing in through Hydra (plan §2.2–§2.4) ───────────────────────────
#
# Two more cookies, both HttpOnly and scoped to the callback's directory
# (/api/auth/ in dev and prod), so no other page or request carries them:
#
#   oidc_tx_<state prefix>  The sign-in in progress: state, nonce, PKCE
#                           verifier and `next`, as a signed `oidc_tx` JWT.
#                           One per sign-in, so two tabs can sign in at once.
#                           10 minutes; the callback deletes it.
#   oidc_idt                The raw ID token, sent to Hydra at logout as
#                           `id_token_hint`, which is what lets Hydra end the
#                           Kratos session too. Lives as long as the session.

OIDC_TX_COOKIE_PREFIX = "oidc_tx_"
OIDC_IDT_COOKIE_NAME = "oidc_idt"
OIDC_TX_TTL_SECONDS = 600
# Enough of `state` to tell concurrent sign-ins apart. The callback still
# compares the whole `state` with the one inside the signed cookie.
_STATE_PREFIX_LEN = 16


def oidc_cookie_path() -> str:
    """The directory of the callback URL: `/api/auth/` for
    `http://localhost:3000/api/auth/callback`. POST /auth/logout sits in
    the same directory, so it receives `oidc_idt`."""
    path = urlsplit(settings.OIDC_REDIRECT_URI).path or "/"
    return path.rsplit("/", 1)[0] + "/"


def oidc_tx_cookie_name(state: str) -> str:
    return OIDC_TX_COOKIE_PREFIX + state[:_STATE_PREFIX_LEN]


def create_oidc_tx_token(*, state: str, nonce: str, verifier: str, next_path: str) -> str:
    """Sign the sign-in in progress. `sub` is the state, so the token can't
    pass for a session: it names no account and has the wrong `typ`."""
    payload = {
        "sub": state,
        "typ": OIDC_TX_TOKEN_TYPE,
        "nonce": nonce,
        "verifier": verifier,
        "next": next_path,
        "exp": datetime.now(timezone.utc) + timedelta(seconds=OIDC_TX_TTL_SECONDS),
    }
    return jwt.encode(payload, settings.JWT_SECRET, algorithm=settings.JWT_ALG)


def set_oidc_tx_cookie(response: Response, state: str, token: str) -> None:
    # Always Lax, whatever COOKIE_SAMESITE says: the callback is a top-level
    # navigation from Hydra, which may be on another site; Lax still sends
    # the cookie then, Strict wouldn't.
    response.set_cookie(
        key=oidc_tx_cookie_name(state),
        value=token,
        max_age=OIDC_TX_TTL_SECONDS,
        httponly=True,
        secure=settings.COOKIE_SECURE,
        samesite="lax",
        domain=settings.COOKIE_DOMAIN or None,
        path=oidc_cookie_path(),
    )


def clear_oidc_tx_cookie(response: Response, state: str) -> None:
    response.delete_cookie(
        key=oidc_tx_cookie_name(state),
        path=oidc_cookie_path(),
        domain=settings.COOKIE_DOMAIN or None,
    )


def set_oidc_idt_cookie(response: Response, id_token: str, max_age_seconds: int) -> None:
    response.set_cookie(
        key=OIDC_IDT_COOKIE_NAME,
        value=id_token,
        max_age=max_age_seconds,
        httponly=True,
        secure=settings.COOKIE_SECURE,
        samesite=settings.COOKIE_SAMESITE,
        domain=settings.COOKIE_DOMAIN or None,
        path=oidc_cookie_path(),
    )


