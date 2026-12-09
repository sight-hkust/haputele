"""The Kratos identity behind every account (plan §3.3, §3.4, §5.2(g)).

Kratos holds each person's password; the app holds the account. Every write
that changes who can sign in goes through an `IdentityProvider`, and no
method of it takes a person's password (D28). The only credential the app
ever writes is the random one `invalidate_password` sets and discards, so
that a reset leaves no password a former holder still knows.

`OryIdentityProvider` is a thin httpx client on Kratos's admin API, plus
Hydra's for login sessions. `FakeIdentityProvider` keeps identities in
memory for the tests. Routers get one through `get_identity_provider`, a
FastAPI dependency; scripts call it directly.

Failures surface as two exceptions: `IdentityConflict` when another identity
already has the email (routers answer as for any taken email), and
`IdentityUnavailable` for everything else, which main.py turns into 503
`identity_unavailable`. Services/accounts.py decides what order the app and
Kratos writes happen in (§3.4).
"""
from __future__ import annotations

import logging
import secrets
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Protocol
from urllib.parse import parse_qs, quote, urlsplit

import httpx

from ..config import settings


_logger = logging.getLogger("haputele.identity")

# The schema every staff identity uses (ory/kratos/identity.schema.json).
SCHEMA_ID = "staff"


class IdentityError(Exception):
    """Base class: Kratos refused or couldn't complete an identity write."""


class IdentityConflict(IdentityError):
    """Another identity already has this email."""


class IdentityUnavailable(IdentityError):
    """Kratos or Hydra didn't answer, or answered with an error."""


@dataclass(frozen=True)
class SetupCode:
    """A Kratos admin recovery code (D28) and the flow it belongs to.

    The code only works in its own flow, so it travels with the flow's
    page, `/recovery?flow=<flow_id>` on the frontend.
    """
    code: str
    flow_id: str
    expires_at: datetime

    @property
    def path(self) -> str:
        """The frontend page that takes the code, relative to its origin."""
        return f"/recovery?flow={quote(self.flow_id)}"


class IdentityProvider(Protocol):
    def create(self, email: str) -> uuid.UUID:
        """A new identity with this email and no password."""
        ...

    def set_email(self, identity_id: uuid.UUID, email: str) -> None: ...

    def set_active(self, identity_id: uuid.UUID, active: bool) -> None:
        """An inactive identity can't sign in or redeem a setup code."""
        ...

    def delete(self, identity_id: uuid.UUID) -> None:
        """Delete the identity. Deleting one that's already gone succeeds."""
        ...

    def revoke_sessions(self, identity_id: uuid.UUID) -> None:
        """End the identity's Kratos sessions and Hydra login sessions."""
        ...

    def issue_setup_code(self, identity_id: uuid.UUID, expires_in: timedelta) -> SetupCode: ...

    def invalidate_password(self, identity_id: uuid.UUID) -> None:
        """Replace the password with random bytes nobody sees."""
        ...


def _go_duration(value: timedelta) -> str:
    return f"{max(int(value.total_seconds()), 1)}s"


def _flow_id(recovery_link: str) -> str:
    flows = parse_qs(urlsplit(recovery_link).query).get("flow")
    if not flows:
        raise IdentityUnavailable(f"recovery link without a flow: {recovery_link!r}")
    return flows[0]


class OryIdentityProvider:
    """The Kratos admin API (and Hydra's, for login sessions), over httpx.

    The admin APIs are unauthenticated and only reachable from inside the
    deployment (§2.7). Calls aren't retried: a failure is reported to the
    admin, who can retry, and the reconcile job (#222) converges the rest.
    """

    def __init__(
        self,
        kratos_admin_url: str,
        hydra_admin_url: str,
        *,
        timeout: float = 5.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        headers = {"Accept": "application/json"}
        self._kratos = httpx.Client(
            base_url=kratos_admin_url.rstrip("/"), timeout=timeout,
            headers=headers, transport=transport,
        )
        self._hydra = httpx.Client(
            base_url=hydra_admin_url.rstrip("/"), timeout=timeout,
            headers=headers, transport=transport,
        )

    def close(self) -> None:
        self._kratos.close()
        self._hydra.close()

    def _call(
        self,
        client: httpx.Client,
        method: str,
        path: str,
        *,
        ok: tuple[int, ...],
        conflict: bool = False,
        **kwargs: Any,
    ) -> httpx.Response:
        try:
            response = client.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            _logger.warning("identity call failed: %s %s: %s", method, path, exc)
            raise IdentityUnavailable(f"{method} {path}: {exc}") from exc
        if response.status_code in ok:
            return response
        if conflict and response.status_code == 409:
            raise IdentityConflict(path)
        _logger.warning(
            "identity call refused: %s %s → %s %s",
            method, path, response.status_code, response.text[:500],
        )
        raise IdentityUnavailable(f"{method} {path} → {response.status_code}")

    @staticmethod
    def _json(response: httpx.Response) -> dict[str, Any]:
        try:
            body = response.json()
        except ValueError as exc:
            raise IdentityUnavailable(f"not JSON: {response.text[:200]!r}") from exc
        if not isinstance(body, dict):
            raise IdentityUnavailable(f"unexpected body: {body!r}")
        return body

    def create(self, email: str) -> uuid.UUID:
        response = self._call(
            self._kratos, "POST", "/admin/identities", ok=(201,), conflict=True,
            json={"schema_id": SCHEMA_ID, "traits": {"email": email}, "state": "active"},
        )
        try:
            return uuid.UUID(str(self._json(response)["id"]))
        except (KeyError, ValueError) as exc:
            raise IdentityUnavailable(f"created identity without an id: {exc}") from exc

    def _patch(self, identity_id: uuid.UUID, path: str, value: str, *, conflict: bool = False) -> None:
        self._call(
            self._kratos, "PATCH", f"/admin/identities/{identity_id}", ok=(200,),
            conflict=conflict, json=[{"op": "replace", "path": path, "value": value}],
        )

    def set_email(self, identity_id: uuid.UUID, email: str) -> None:
        self._patch(identity_id, "/traits/email", email, conflict=True)

    def set_active(self, identity_id: uuid.UUID, active: bool) -> None:
        self._patch(identity_id, "/state", "active" if active else "inactive")

    def delete(self, identity_id: uuid.UUID) -> None:
        self._call(self._kratos, "DELETE", f"/admin/identities/{identity_id}", ok=(204, 404))

    def revoke_sessions(self, identity_id: uuid.UUID) -> None:
        self._call(
            self._kratos, "DELETE", f"/admin/identities/{identity_id}/sessions",
            ok=(204, 404),
        )
        # Hydra's login sessions ("remember me" at the authorization step).
        # The app doesn't persist them today; this keeps a revocation
        # complete if that ever changes.
        self._call(
            self._hydra, "DELETE", "/admin/oauth2/auth/sessions/login",
            ok=(204, 404), params={"subject": str(identity_id)},
        )

    def issue_setup_code(self, identity_id: uuid.UUID, expires_in: timedelta) -> SetupCode:
        response = self._call(
            self._kratos, "POST", "/admin/recovery/code", ok=(200, 201),
            json={"identity_id": str(identity_id), "expires_in": _go_duration(expires_in)},
        )
        body = self._json(response)
        try:
            return SetupCode(
                code=str(body["recovery_code"]),
                flow_id=_flow_id(str(body["recovery_link"])),
                expires_at=datetime.fromisoformat(str(body["expires_at"])),
            )
        except (KeyError, ValueError) as exc:
            raise IdentityUnavailable(f"unexpected recovery code response: {exc}") from exc

    def invalidate_password(self, identity_id: uuid.UUID) -> None:
        # Kratos won't delete an identity's only password, so overwrite it.
        # PUT replaces the whole identity: send back what it had.
        current = self._json(
            self._call(self._kratos, "GET", f"/admin/identities/{identity_id}", ok=(200,))
        )
        body: dict[str, Any] = {
            "schema_id": current.get("schema_id", SCHEMA_ID),
            "traits": current.get("traits") or {},
            "state": current.get("state", "active"),
            "credentials": {"password": {"config": {"password": secrets.token_urlsafe(32)}}},
        }
        for key in ("metadata_public", "metadata_admin"):
            if current.get(key) is not None:
                body[key] = current[key]
        self._call(self._kratos, "PUT", f"/admin/identities/{identity_id}", ok=(200,), json=body)


@dataclass
class FakeIdentity:
    email: str
    active: bool = True
    has_password: bool = False
    sessions_revoked: int = 0
    codes: list[SetupCode] = field(default_factory=list)


class FakeIdentityProvider:
    """In-memory identities for the tests.

    `fail` names the methods that raise `IdentityUnavailable`, to exercise
    the compensation paths; `calls` records every call in order.
    """

    def __init__(self) -> None:
        self.identities: dict[uuid.UUID, FakeIdentity] = {}
        self.fail: set[str] = set()
        self.calls: list[tuple[str, Any]] = []

    def _enter(self, method: str, arg: Any) -> None:
        self.calls.append((method, arg))
        if method in self.fail:
            raise IdentityUnavailable(f"{method} (fake)")

    def _get(self, identity_id: uuid.UUID) -> FakeIdentity:
        try:
            return self.identities[identity_id]
        except KeyError:
            raise IdentityUnavailable(f"no identity {identity_id} (fake)") from None

    def _email_taken(self, email: str, *, other_than: uuid.UUID | None = None) -> bool:
        return any(
            i.email == email for k, i in self.identities.items() if k != other_than
        )

    def create(self, email: str) -> uuid.UUID:
        self._enter("create", email)
        if self._email_taken(email):
            raise IdentityConflict(email)
        identity_id = uuid.uuid4()
        self.identities[identity_id] = FakeIdentity(email=email)
        return identity_id

    def set_email(self, identity_id: uuid.UUID, email: str) -> None:
        self._enter("set_email", (identity_id, email))
        identity = self._get(identity_id)
        if self._email_taken(email, other_than=identity_id):
            raise IdentityConflict(email)
        identity.email = email

    def set_active(self, identity_id: uuid.UUID, active: bool) -> None:
        self._enter("set_active", (identity_id, active))
        self._get(identity_id).active = active

    def delete(self, identity_id: uuid.UUID) -> None:
        self._enter("delete", identity_id)
        self.identities.pop(identity_id, None)

    def revoke_sessions(self, identity_id: uuid.UUID) -> None:
        self._enter("revoke_sessions", identity_id)
        if identity_id in self.identities:
            self.identities[identity_id].sessions_revoked += 1

    def issue_setup_code(self, identity_id: uuid.UUID, expires_in: timedelta) -> SetupCode:
        self._enter("issue_setup_code", identity_id)
        code = SetupCode(
            code=f"{secrets.randbelow(10**6):06d}",
            flow_id=str(uuid.uuid4()),
            expires_at=datetime.now(timezone.utc) + expires_in,
        )
        self._get(identity_id).codes.append(code)
        return code

    def invalidate_password(self, identity_id: uuid.UUID) -> None:
        self._enter("invalidate_password", identity_id)
        self._get(identity_id).has_password = True

    def by_email(self, email: str) -> uuid.UUID | None:
        """Test helper: the identity holding `email`, if any."""
        return next((k for k, i in self.identities.items() if i.email == email), None)


_provider: IdentityProvider | None = None


def get_identity_provider() -> IdentityProvider:
    """The process's provider: a FastAPI dependency, and the scripts' entry.

    Built on first use from KRATOS_ADMIN_URL and HYDRA_ADMIN_URL. Tests
    replace it (tests/conftest.py) with a `FakeIdentityProvider`.
    """
    global _provider
    if _provider is None:
        _provider = OryIdentityProvider(
            settings.KRATOS_ADMIN_URL,
            settings.HYDRA_ADMIN_URL,
            timeout=settings.IDENTITY_TIMEOUT_SECONDS,
        )
    return _provider


def set_identity_provider(provider: IdentityProvider | None) -> None:
    """Install `provider` for the whole process (`None` rebuilds the default)."""
    global _provider
    _provider = provider
