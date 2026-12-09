"""Signing in through Hydra (plan §2.2–§2.6, §5.2(h)).

The app is a confidential OIDC client of Hydra, `haputele-web`, running the
authorization-code flow with PKCE. Kratos is Hydra's login provider, so the
person types their password into Kratos's form and the app never sees it
(D28). What the app gets back is an ID token whose `sub` is the Kratos
identity ID; the callback checks it once, maps it to an account and mints the
app's own session cookie (routers/auth.py).

Three parts:
- pure helpers: `start` (state, nonce, PKCE and the authorize URL),
  `safe_next`, `app_url` and `end_session_url`;
- `OidcClient`: the token exchange and ID-token verification, over Hydra's
  public port as seen from inside the deployment (HYDRA_PUBLIC_INTERNAL_URL);
- `HydraAdmin`: the consent and logout requests on Hydra's admin API.

Both clients are thin httpx clients with an injectable transport; the tests
run them against a fake Hydra (tests/fake_hydra.py). Hydra not answering
raises `HydraUnavailable`, an `IdentityUnavailable`, so an uncaught one still
becomes 503 `identity_unavailable`. Anything else that stops a sign-in
raises `OidcError`.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import secrets
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, quote_plus, urlencode, urlsplit, urlunsplit

import httpx
import jwt
from jwt import PyJWKClient
from jwt.exceptions import PyJWKClientConnectionError, PyJWKClientError

from ..config import settings
from .identity import IdentityUnavailable


_logger = logging.getLogger("haputele.oidc")

# Hydra signs ID tokens with RS256 by default; ES256 keys are its other
# option. Never HS256 or `none`: those would let the client secret, or
# nothing, sign a token.
ID_TOKEN_ALGORITHMS = ["RS256", "ES256"]
# Seconds of clock skew allowed between Hydra and the app on `exp` and `iat`.
_LEEWAY_SECONDS = 30
_REQUIRED_CLAIMS = ["iss", "aud", "exp", "iat", "sub", "auth_time", "nonce"]
_MAX_NEXT_LENGTH = 2048


class OidcError(Exception):
    """The sign-in can't complete: an error from Hydra, a code that was
    refused, or an ID token that doesn't check out."""


class HydraUnavailable(IdentityUnavailable, OidcError):
    """Hydra didn't answer, or answered with a server error."""


class ChallengeAlreadyHandled(OidcError):
    """Hydra already answered this consent or logout challenge (410). Its
    `redirect_to` is where the browser should go instead."""

    def __init__(self, redirect_to: str) -> None:
        super().__init__(redirect_to)
        self.redirect_to = redirect_to


# ── The authorization request ───────────────────────────────────────────


@dataclass(frozen=True)
class AuthorizationStart:
    """A new sign-in: where to send the browser, and what the callback
    needs to check the answer (kept in the `oidc_tx` cookie)."""

    url: str
    state: str
    nonce: str
    verifier: str


def _issuer_base() -> str:
    return settings.OIDC_ISSUER.rstrip("/")


def _pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def start() -> AuthorizationStart:
    """A fresh state, nonce and PKCE verifier, and Hydra's authorize URL
    (browser-facing, on the issuer) carrying them."""
    state = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(32)
    # 86 characters of [A-Za-z0-9_-], within RFC 7636's 43 to 128.
    verifier = secrets.token_urlsafe(64)
    query = urlencode({
        "client_id": settings.OIDC_CLIENT_ID,
        "response_type": "code",
        "scope": "openid",
        "redirect_uri": settings.OIDC_REDIRECT_URI,
        "state": state,
        "nonce": nonce,
        "code_challenge": _pkce_challenge(verifier),
        "code_challenge_method": "S256",
    })
    return AuthorizationStart(
        url=f"{_issuer_base()}/oauth2/auth?{query}",
        state=state,
        nonce=nonce,
        verifier=verifier,
    )


def safe_next(value: str | None) -> str:
    """A path on the app to return to after sign-in, or `/`.

    "Starts with `/` and not `//`" alone isn't enough: browsers read
    `/\\evil.example` as `//evil.example`, and strip tabs and newlines
    from URLs. So anything with a backslash or a control character is
    refused, then the value must parse with no scheme and no host, and a
    path starting with a single `/`. Only the path and query are kept;
    `app_url` then puts the app's own origin in front.
    """
    if not value or len(value) > _MAX_NEXT_LENGTH:
        return "/"
    if "\\" in value or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        return "/"
    # Checked on the raw value too: urlsplit strips leading spaces, and reads
    # `///evil.example` as an empty host and the path `/evil.example`.
    if not value.startswith("/") or value.startswith("//"):
        return "/"
    try:
        parts = urlsplit(value)
    except ValueError:
        return "/"
    if parts.scheme or parts.netloc:
        return "/"
    if not parts.path.startswith("/") or parts.path.startswith("//"):
        return "/"
    return urlunsplit(("", "", parts.path, parts.query, ""))


def app_origin() -> str:
    """The app's origin: the callback's, since that's where the browser is."""
    parts = urlsplit(settings.OIDC_REDIRECT_URI)
    return f"{parts.scheme}://{parts.netloc}"


_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def warn_about_dev_redirect() -> bool:
    """Log a warning, and say so, when secure cookies (a real deployment)
    meet an OIDC_REDIRECT_URI still on localhost: sign-in would send every
    browser to localhost. Called at startup."""
    host = urlsplit(settings.OIDC_REDIRECT_URI).hostname or ""
    if not settings.COOKIE_SECURE or host not in _LOOPBACK_HOSTS:
        return False
    _logger.warning(
        "COOKIE_SECURE is on but OIDC_REDIRECT_URI is %s: set OIDC_REDIRECT_URI, "
        "OIDC_POST_LOGOUT_REDIRECT_URI and OIDC_ISSUER to the real origin, "
        "or sign-in will send browsers to localhost",
        settings.OIDC_REDIRECT_URI,
    )
    return True


def app_url(path: str) -> str:
    """An absolute URL on the app, for a path `safe_next` returned or a
    fixed one like `/login?error=…`."""
    return app_origin() + path


def end_session_url(id_token: str, state: str) -> str:
    """Hydra's RP-initiated logout (§2.4). Hydra sends the browser to the
    logout handler, which accepts; Hydra then ends the Kratos session and
    lands on the post-logout URI."""
    query = urlencode({
        "id_token_hint": id_token,
        "post_logout_redirect_uri": settings.OIDC_POST_LOGOUT_REDIRECT_URI,
        "state": state,
    })
    return f"{_issuer_base()}/oauth2/sessions/logout?{query}"


# ── Token exchange and ID-token verification ────────────────────────────


class _JWKClient(PyJWKClient):
    """PyJWKClient over our httpx client: same JWK-set cache, and the same
    refetch when a token names a key it hasn't seen (Hydra rotated).

    Only the fetch is overridden. The cache still works because PyJWT
    2.15's `get_jwk_set` stores whatever `fetch_data` returns (and refuses a
    payload that isn't a JSON object first);
    test_the_jwks_is_fetched_once_and_cached catches an upgrade that
    changes that."""

    def __init__(self, uri: str, http: httpx.Client) -> None:
        super().__init__(uri)
        self._http = http

    def fetch_data(self) -> Any:
        try:
            response = self._http.get(self.uri)
        except httpx.HTTPError as exc:
            raise PyJWKClientConnectionError(f"JWKS fetch failed: {exc}") from exc
        if response.status_code != 200:
            raise PyJWKClientConnectionError(f"JWKS fetch → {response.status_code}")
        try:
            return response.json()
        except ValueError as exc:
            raise PyJWKClientError("JWKS is not JSON") from exc


class OidcClient:
    """The relying party's back-channel calls to Hydra's public API."""

    def __init__(
        self,
        public_internal_url: str,
        *,
        timeout: float = 5.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._http = httpx.Client(
            base_url=public_internal_url.rstrip("/"),
            timeout=timeout,
            headers={"Accept": "application/json"},
            transport=transport,
        )
        self._jwks = _JWKClient(
            f"{public_internal_url.rstrip('/')}/.well-known/jwks.json", self._http
        )

    def close(self) -> None:
        self._http.close()

    def exchange_code(self, code: str, verifier: str) -> str:
        """Trade the authorization code for the ID token, authenticating
        with `client_secret_basic` and proving the PKCE verifier."""
        # RFC 6749 §2.3.1: both halves are form-encoded before base64.
        credentials = (
            f"{quote_plus(settings.OIDC_CLIENT_ID, safe='')}:"
            f"{quote_plus(settings.OIDC_CLIENT_SECRET, safe='')}"
        )
        basic = base64.b64encode(credentials.encode("utf-8")).decode("ascii")
        try:
            response = self._http.post(
                "/oauth2/token",
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": settings.OIDC_REDIRECT_URI,
                    "code_verifier": verifier,
                },
                headers={"Authorization": f"Basic {basic}"},
            )
        except httpx.HTTPError as exc:
            raise HydraUnavailable(f"token exchange: {exc}") from exc
        if response.status_code >= 500:
            raise HydraUnavailable(f"token exchange → {response.status_code}")
        try:
            body = response.json()
        except ValueError:
            body = {}
        if response.status_code != 200:
            # invalid_grant (a used or expired code, a wrong verifier) or
            # invalid_client (a wrong secret: ensure_oidc_client.py fixes it).
            raise OidcError(
                f"token exchange refused: {response.status_code} "
                f"{body.get('error') if isinstance(body, dict) else body!r}"
            )
        id_token = body.get("id_token") if isinstance(body, dict) else None
        if not isinstance(id_token, str) or not id_token:
            raise OidcError("token response without an id_token")
        return id_token

    def verify_id_token(self, id_token: str, nonce: str) -> dict[str, Any]:
        """The ID token's claims, once its signature (Hydra's JWKS), issuer,
        audience, expiry and nonce all check out. `auth_time` is required:
        the callback caps the app session with it."""
        try:
            key = self._jwks.get_signing_key_from_jwt(id_token)
        except PyJWKClientConnectionError as exc:
            raise HydraUnavailable(str(exc)) from exc
        except (PyJWKClientError, jwt.PyJWTError) as exc:
            raise OidcError(f"ID token key: {exc}") from exc
        try:
            claims = jwt.decode(
                id_token,
                key.key,
                algorithms=ID_TOKEN_ALGORITHMS,
                audience=settings.OIDC_CLIENT_ID,
                issuer=settings.OIDC_ISSUER,
                leeway=_LEEWAY_SECONDS,
                options={"require": _REQUIRED_CLAIMS},
            )
        except jwt.PyJWTError as exc:
            raise OidcError(f"ID token rejected: {exc}") from exc
        token_nonce = claims.get("nonce")
        if not isinstance(token_nonce, str) or not hmac.compare_digest(
            token_nonce.encode("utf-8"), nonce.encode("utf-8")
        ):
            raise OidcError("ID token nonce doesn't match")
        auth_time = claims.get("auth_time")
        if isinstance(auth_time, bool) or not isinstance(auth_time, (int, float)):
            raise OidcError("ID token auth_time isn't a number")
        if not isinstance(claims.get("sub"), str) or not claims["sub"]:
            raise OidcError("ID token without a subject")
        return claims


# ── Hydra's admin API: consent and logout ───────────────────────────────


class HydraAdmin:
    """Consent and logout requests (§2.2 step 5, §2.4). The admin API is
    unauthenticated and only reachable from inside the deployment (§2.7)."""

    def __init__(
        self,
        admin_url: str,
        *,
        timeout: float = 5.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._http = httpx.Client(
            base_url=admin_url.rstrip("/"),
            timeout=timeout,
            headers={"Accept": "application/json"},
            transport=transport,
        )

    def close(self) -> None:
        self._http.close()

    def _call(
        self, method: str, path: str, *, params: dict[str, str], ok: tuple[int, ...],
        json: Any = None,
    ) -> httpx.Response:
        try:
            response = self._http.request(method, path, params=params, json=json)
        except httpx.HTTPError as exc:
            raise HydraUnavailable(f"{method} {path}: {exc}") from exc
        if response.status_code in ok:
            return response
        if response.status_code == 410:
            redirect_to = _json(response).get("redirect_to")
            if isinstance(redirect_to, str) and redirect_to:
                raise ChallengeAlreadyHandled(redirect_to)
        if response.status_code >= 500:
            raise HydraUnavailable(f"{method} {path} → {response.status_code}")
        _logger.warning(
            "hydra refused: %s %s → %s %s",
            method, path, response.status_code, response.text[:300],
        )
        raise OidcError(f"{method} {path} → {response.status_code}")

    def _redirect_to(self, response: httpx.Response) -> str:
        redirect_to = _json(response).get("redirect_to")
        if not isinstance(redirect_to, str) or not redirect_to:
            raise OidcError("Hydra answered without redirect_to")
        return redirect_to

    def client_registered(self, client_id: str) -> bool:
        """The OIDC client exists in Hydra (the `hydra-client` job has run).
        False on any failure: first-run setup only waits on it (§3.8)."""
        try:
            response = self._http.get(f"/admin/clients/{quote(client_id, safe='')}")
        except httpx.HTTPError:
            return False
        return response.status_code == 200

    def consent_request(self, challenge: str) -> dict[str, Any]:
        return _json(self._call(
            "GET", "/admin/oauth2/auth/requests/consent",
            params={"consent_challenge": challenge}, ok=(200,),
        ))

    def accept_consent(self, challenge: str, body: dict[str, Any]) -> str:
        return self._redirect_to(self._call(
            "PUT", "/admin/oauth2/auth/requests/consent/accept",
            params={"consent_challenge": challenge}, ok=(200,), json=body,
        ))

    def reject_consent(self, challenge: str, body: dict[str, Any]) -> str:
        return self._redirect_to(self._call(
            "PUT", "/admin/oauth2/auth/requests/consent/reject",
            params={"consent_challenge": challenge}, ok=(200,), json=body,
        ))

    def logout_request(self, challenge: str) -> dict[str, Any]:
        return _json(self._call(
            "GET", "/admin/oauth2/auth/requests/logout",
            params={"logout_challenge": challenge}, ok=(200,),
        ))

    def accept_logout(self, challenge: str) -> str:
        return self._redirect_to(self._call(
            "PUT", "/admin/oauth2/auth/requests/logout/accept",
            params={"logout_challenge": challenge}, ok=(200,),
        ))

    def reject_logout(self, challenge: str) -> None:
        self._call(
            "PUT", "/admin/oauth2/auth/requests/logout/reject",
            params={"logout_challenge": challenge}, ok=(200, 204),
        )


def _json(response: httpx.Response) -> dict[str, Any]:
    try:
        body = response.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


# ── Process-wide instances ──────────────────────────────────────────────

_oidc_client: OidcClient | None = None
_hydra_admin: HydraAdmin | None = None


def get_oidc_client() -> OidcClient:
    """The process's OIDC client: a FastAPI dependency. Tests replace it
    with one on a fake Hydra (tests/fake_hydra.py)."""
    global _oidc_client
    if _oidc_client is None:
        _oidc_client = OidcClient(
            settings.HYDRA_PUBLIC_INTERNAL_URL, timeout=settings.IDENTITY_TIMEOUT_SECONDS
        )
    return _oidc_client


def set_oidc_client(client: OidcClient | None) -> None:
    global _oidc_client
    _oidc_client = client


def get_hydra_admin() -> HydraAdmin:
    """The process's Hydra admin client: a FastAPI dependency."""
    global _hydra_admin
    if _hydra_admin is None:
        _hydra_admin = HydraAdmin(
            settings.HYDRA_ADMIN_URL, timeout=settings.IDENTITY_TIMEOUT_SECONDS
        )
    return _hydra_admin


def set_hydra_admin(admin: HydraAdmin | None) -> None:
    global _hydra_admin
    _hydra_admin = admin
