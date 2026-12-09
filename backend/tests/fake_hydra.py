"""A fake Hydra for the sign-in tests (plan §5.4).

It answers the calls services/oidc.py makes, over `httpx.MockTransport`:
the public token endpoint and JWKS, and the admin API's consent and logout
requests. ID tokens are signed with an RSA key generated per test, so the
real verification code runs against them.

The browser's part is played by the test: `FakeHydra.authorize` takes the
URL GET /auth/login redirected to, as Hydra would, and returns the code
Hydra would hand the callback once Kratos signed `subject` in.
"""
from __future__ import annotations

import base64
import hashlib
import json
import secrets
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

ISSUER = "http://hydra.test/"
PUBLIC_URL = "http://hydra-public.test"
ADMIN_URL = "http://hydra-admin.test"
CLIENT_ID = "haputele-web"
CLIENT_SECRET = "test-client-secret"
# TestClient serves the app at http://testserver, with no /api prefix, so
# the callback's cookies are scoped to /auth/.
REDIRECT_URI = "http://testserver/auth/callback"
POST_LOGOUT_REDIRECT_URI = "http://testserver/login"

# Remove a claim from the next ID token: `hydra.claims["auth_time"] = DROP`.
DROP = object()


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def new_rsa_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@dataclass
class Grant:
    """What Hydra remembers between the authorize request and the code."""

    subject: str
    nonce: str
    challenge: str
    redirect_uri: str
    auth_time: int


@dataclass
class FakeHydra:
    key: rsa.RSAPrivateKey = field(default_factory=new_rsa_key)
    kid: str = "fake-hydra-key-1"
    # Set to make every call fail as if Hydra were down.
    down: bool = False
    # Overrides for the next ID tokens' claims (DROP removes one).
    claims: dict[str, Any] = field(default_factory=dict)
    # Sign the next ID tokens with this key and kid instead (an unknown key).
    signing_key: rsa.RSAPrivateKey | None = None
    signing_kid: str | None = None
    # Status and body the token endpoint answers with instead of a token.
    token_error: tuple[int, dict[str, Any]] | None = None
    grants: dict[str, Grant] = field(default_factory=dict)
    consent_requests: dict[str, dict[str, Any]] = field(default_factory=dict)
    logout_requests: dict[str, dict[str, Any]] = field(default_factory=dict)
    # Challenges Hydra already answered: GET returns 410 with redirect_to.
    handled: dict[str, str] = field(default_factory=dict)
    # (kind, challenge, body) for every accept or reject, in order.
    answers: list[tuple[str, str, Any]] = field(default_factory=list)
    requests: list[httpx.Request] = field(default_factory=list)
    # OAuth2 clients registered, as the hydra-client job leaves them.
    clients: set[str] = field(default_factory=lambda: {CLIENT_ID})

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._handle)

    # ── The browser's side ──────────────────────────────────────────────

    def authorize(self, location: str, subject: str, *, auth_time: int | None = None) -> str:
        """Play Hydra's /oauth2/auth (and the Kratos login behind it) for
        the URL the app redirected to: check it, then issue a code."""
        parts = urlsplit(location)
        assert f"{parts.scheme}://{parts.netloc}{parts.path}" == f"{ISSUER.rstrip('/')}/oauth2/auth"
        query = {k: v[0] for k, v in parse_qs(parts.query).items()}
        assert query["client_id"] == CLIENT_ID
        assert query["response_type"] == "code"
        assert query["scope"] == "openid"
        assert query["code_challenge_method"] == "S256"
        assert query["state"] and query["nonce"]
        code = secrets.token_urlsafe(24)
        self.grants[code] = Grant(
            subject=subject,
            nonce=query["nonce"],
            challenge=query["code_challenge"],
            redirect_uri=query["redirect_uri"],
            auth_time=int(time.time()) if auth_time is None else auth_time,
        )
        return code

    def id_token(self, grant: Grant) -> str:
        now = int(time.time())
        claims: dict[str, Any] = {
            "iss": ISSUER,
            "aud": [CLIENT_ID],
            "sub": grant.subject,
            "exp": now + 3600,
            "iat": now,
            "rat": now,
            "auth_time": grant.auth_time,
            "nonce": grant.nonce,
            "amr": ["password"],
            "sid": secrets.token_hex(8),
            "jti": secrets.token_hex(8),
        }
        for name, value in self.claims.items():
            if value is DROP:
                claims.pop(name, None)
            else:
                claims[name] = value
        return jwt.encode(
            claims,
            self.signing_key or self.key,
            algorithm="RS256",
            headers={"kid": self.signing_kid or self.kid},
        )

    def add_consent_request(
        self, subject: str, *, client_id: str = CLIENT_ID,
        requested_scope: list[str] | None = None, skip: bool = False,
    ) -> str:
        challenge = secrets.token_urlsafe(16)
        self.consent_requests[challenge] = {
            "challenge": challenge,
            "subject": subject,
            "skip": skip,
            "requested_scope": requested_scope or ["openid"],
            "requested_access_token_audience": [],
            "client": {"client_id": client_id, "skip_consent": True},
        }
        return challenge

    def add_logout_request(
        self, subject: str, *, client_id: str | None = CLIENT_ID, rp_initiated: bool = True,
    ) -> str:
        challenge = secrets.token_urlsafe(16)
        self.logout_requests[challenge] = {
            "challenge": challenge,
            "subject": subject,
            "sid": secrets.token_hex(8),
            "rp_initiated": rp_initiated,
            "client": {"client_id": client_id} if client_id else None,
        }
        return challenge

    # ── Hydra's side ────────────────────────────────────────────────────

    def jwks(self) -> dict[str, Any]:
        jwk = json.loads(RSAAlgorithm.to_jwk(self.key.public_key()))
        jwk.update({"kid": self.kid, "use": "sig", "alg": "RS256"})
        return {"keys": [jwk]}

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.down:
            raise httpx.ConnectError("fake Hydra is down", request=request)
        url = request.url
        base = f"{url.scheme}://{url.host}"
        path = url.path
        if base == PUBLIC_URL and path == "/.well-known/jwks.json":
            return httpx.Response(200, json=self.jwks())
        if base == PUBLIC_URL and path == "/oauth2/token" and request.method == "POST":
            return self._token(request)
        if base == ADMIN_URL and path.startswith("/admin/oauth2/auth/requests/"):
            return self._admin(request, path.removeprefix("/admin/oauth2/auth/requests/"))
        if base == ADMIN_URL and path.startswith("/admin/clients/") and request.method == "GET":
            client_id = path.removeprefix("/admin/clients/")
            if client_id in self.clients:
                return httpx.Response(200, json={"client_id": client_id})
        return httpx.Response(404, json={"error": "not_found"})

    def _token(self, request: httpx.Request) -> httpx.Response:
        if self.token_error is not None:
            status, body = self.token_error
            return httpx.Response(status, json=body)
        expected = base64.b64encode(f"{CLIENT_ID}:{CLIENT_SECRET}".encode()).decode()
        if request.headers.get("authorization") != f"Basic {expected}":
            return httpx.Response(401, json={"error": "invalid_client"})
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        grant = self.grants.pop(form.get("code", ""), None)  # single use
        if (
            grant is None
            or form.get("grant_type") != "authorization_code"
            or form.get("redirect_uri") != grant.redirect_uri
        ):
            return httpx.Response(400, json={"error": "invalid_grant"})
        verifier = form.get("code_verifier", "")
        if _b64url(hashlib.sha256(verifier.encode()).digest()) != grant.challenge:
            return httpx.Response(400, json={"error": "invalid_grant"})
        return httpx.Response(200, json={
            "access_token": secrets.token_urlsafe(24),
            "token_type": "bearer",
            "expires_in": 3599,
            "scope": "openid",
            "id_token": self.id_token(grant),
        })

    def _admin(self, request: httpx.Request, what: str) -> httpx.Response:
        kind, _, action = what.partition("/")
        params = request.url.params
        challenge = params.get(f"{kind}_challenge", "")
        store = {"consent": self.consent_requests, "logout": self.logout_requests}.get(kind)
        if store is None:
            return httpx.Response(404, json={"error": "not_found"})
        if challenge in self.handled:
            return httpx.Response(410, json={"redirect_to": self.handled[challenge]})
        if challenge not in store:
            return httpx.Response(404, json={"error": "Not Found"})
        if request.method == "GET" and not action:
            return httpx.Response(200, json=store[challenge])
        if request.method == "PUT" and action in ("accept", "reject"):
            body = json.loads(request.content) if request.content else None
            self.answers.append((f"{kind}/{action}", challenge, body))
            if kind == "logout" and action == "reject":
                return httpx.Response(204)
            redirect_to = (
                f"{PUBLIC_URL}/oauth2/auth?{kind}_verifier={secrets.token_hex(8)}"
                if kind == "consent"
                else f"{PUBLIC_URL}/oauth2/sessions/logout?logout_verifier={secrets.token_hex(8)}"
            )
            self.handled[challenge] = redirect_to
            return httpx.Response(200, json={"redirect_to": redirect_to})
        return httpx.Response(405)


def install(monkeypatch) -> FakeHydra:
    """Point the app's settings and OIDC clients at a new FakeHydra."""
    from app.config import settings
    from app.services import oidc

    monkeypatch.setattr(settings, "OIDC_ISSUER", ISSUER)
    monkeypatch.setattr(settings, "HYDRA_PUBLIC_INTERNAL_URL", PUBLIC_URL)
    monkeypatch.setattr(settings, "HYDRA_ADMIN_URL", ADMIN_URL)
    monkeypatch.setattr(settings, "OIDC_CLIENT_ID", CLIENT_ID)
    monkeypatch.setattr(settings, "OIDC_CLIENT_SECRET", CLIENT_SECRET)
    monkeypatch.setattr(settings, "OIDC_REDIRECT_URI", REDIRECT_URI)
    monkeypatch.setattr(settings, "OIDC_POST_LOGOUT_REDIRECT_URI", POST_LOGOUT_REDIRECT_URI)
    hydra = FakeHydra()
    oidc.set_oidc_client(oidc.OidcClient(PUBLIC_URL, transport=hydra.transport))
    oidc.set_hydra_admin(oidc.HydraAdmin(ADMIN_URL, transport=hydra.transport))
    return hydra


def uninstall() -> None:
    from app.services import oidc

    oidc.set_oidc_client(None)
    oidc.set_hydra_admin(None)


# ── Driving a sign-in ───────────────────────────────────────────────────


def query_of(url: str) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


def start(client, next_path: str | None = None) -> httpx.Response:
    params = {"next": next_path} if next_path is not None else None
    response = client.get("/auth/login", params=params, follow_redirects=False)
    assert response.status_code == 302, response.text
    return response


def sign_in(
    client, hydra: FakeHydra, subject: str, *, next_path: str | None = None,
    auth_time: int | None = None,
) -> httpx.Response:
    """GET /auth/login, then Hydra's code for `subject`, then the callback.
    Returns the callback's response (a redirect)."""
    location = start(client, next_path).headers["location"]
    code = hydra.authorize(location, subject, auth_time=auth_time)
    return client.get(
        "/auth/callback",
        params={"code": code, "state": query_of(location)["state"]},
        follow_redirects=False,
    )
