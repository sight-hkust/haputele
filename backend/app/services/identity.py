"""The Kratos identity behind every account (plan §3.3, §3.4, §5.2(g)).

Kratos holds each person's password; the app holds the account. Every write
that changes who can sign in goes through an `IdentityProvider`, and no
method of it takes or writes a credential (D28). A reset replaces the
identity instead (services/setup_codes.py): Kratos can't revoke a recovery
code it has issued, and deleting the identity is the only way to end them.

`OryIdentityProvider` is a thin httpx client on Kratos's admin API, plus
Hydra's for login sessions and Kratos's public API for two lookups: `whoami`
(whose session a browser holds) and the OIDC providers a login flow offers. `FakeIdentityProvider` keeps
identities in memory for the tests. Routers get one through `get_identity_provider`, a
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
from collections.abc import Iterator, Sequence
from typing import Any, Protocol
from urllib.parse import parse_qs, quote, urlsplit

import httpx

from ..config import settings


_logger = logging.getLogger("haputele.identity")

# The schema every staff identity uses (ory/kratos/identity.schema.json).
SCHEMA_ID = "staff"

# Kratos's session cookie: its default name, which kratos.yml keeps.
SESSION_COOKIE = "ory_kratos_session"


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


@dataclass(frozen=True)
class IdentityRecord:
    """What the app reads back about an identity (#222): the webhook
    re-reads the one it's told about, and the reconcile job reads them all.

    `password_created_at` and `password_updated_at` are Kratos's
    `credentials.password.created_at` and `updated_at`. Every identity has
    a password credential, a password-less one too, and the two are equal
    until the credential is first written [verified-live, #222]. Then
    `updated_at` moves whenever it's written: a password set in the
    settings flow or after a recovery, and any change of the email, which
    is its identifier. An admin `PUT` of a password recreates the
    credential instead, so both move and it reads as never written; the
    app makes none [verified-live, #222].
    """
    id: uuid.UUID
    email: str | None
    active: bool
    created_at: datetime | None
    password_updated_at: datetime | None
    password_created_at: datetime | None = None

    @property
    def password_changed_at(self) -> datetime | None:
        """When the password credential was last written, or None if it
        never was since the identity was created. The app creates every
        identity without a password (D28), so None means nobody has
        chosen one: a new account, or one a reset has just replaced."""
        if self.password_updated_at is None or self.password_updated_at == self.password_created_at:
            return None
        return self.password_updated_at


def _timestamp(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value))
    except ValueError:
        return None


# What the admin list's `include_credential` asks for. Naming any type lists
# every credential's identifiers and timestamps, but only the named type's
# `config`: naming `password` would return every `hashed_password`
# [verified-live, Kratos v26.2.0, #276]. `code` has no secret in its config
# and the password's `created_at`/`updated_at` still come back, which is all
# `_record` reads.
_CREDENTIAL_METADATA = "code"


def _record(body: dict[str, Any]) -> IdentityRecord:
    password = ((body.get("credentials") or {}).get("password")) or {}
    return IdentityRecord(
        id=uuid.UUID(str(body["id"])),
        email=(body.get("traits") or {}).get("email"),
        active=body.get("state", "active") == "active",
        created_at=_timestamp(body.get("created_at")),
        password_updated_at=_timestamp(password.get("updated_at")),
        password_created_at=_timestamp(password.get("created_at")),
    )


def _oidc_identifiers(credentials: dict[str, Any]) -> list[str]:
    """An identity's institution links from its `credentials`: the `oidc`
    credential's identifiers, none without one."""
    oidc = credentials.get("oidc") or {}
    identifiers = (oidc.get("identifiers") or []) if isinstance(oidc, dict) else None
    if not isinstance(identifiers, list) or not all(isinstance(i, str) for i in identifiers):
        raise IdentityUnavailable(f"unexpected oidc credential: {oidc!r}"[:300])
    return list(identifiers)


class IdentityProvider(Protocol):
    def get(self, identity_id: uuid.UUID) -> IdentityRecord | None:
        """The identity as Kratos has it now, or None if there's none."""
        ...

    def list_all(self) -> Iterator[IdentityRecord]:
        """Every identity, with its password's `updated_at`."""
        ...

    def find_by_email(self, email: str) -> IdentityRecord | None:
        """The identity that signs in with this email, or None. Kratos
        compares it case-insensitively [verified-live, #223]."""
        ...

    def ready(self) -> bool:
        """Kratos's admin API answers and is ready. Never raises."""
        ...

    def create(self, email: str, *, active: bool = True) -> uuid.UUID:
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

    def end_browser_session(self, cookie: str) -> bool:
        """End the one Kratos session a browser's session cookie names.

        False if the cookie names no live session. The browser can't do this
        itself: production keeps Kratos's `whoami` and logout off the public
        allowlist (plan §8.5).
        """
        ...

    def session_identity(self, cookie: str) -> uuid.UUID | None:
        """The identity whose live Kratos session a browser's session cookie
        names, as Kratos's `whoami` says; None if it names none. Raises
        `IdentityUnavailable` if Kratos doesn't answer."""
        ...

    def configured_oidc_providers(self) -> frozenset[str]:
        """The IDs of the OIDC providers Kratos offers at sign-in now (plan
        §9.1): the `provider` values of a new login flow's `oidc` nodes.
        Empty when the OIDC method is off. Raises `IdentityUnavailable` if
        Kratos doesn't answer."""
        ...

    def oidc_links(self, identity_id: uuid.UUID) -> list[str]:
        """The identity's institution links (plan §9.3): its `oidc`
        credential's identifiers, each `<provider id>:<subject>`. Empty if
        it has none, or there's no such identity. Raises
        `IdentityUnavailable` if Kratos doesn't answer."""
        ...

    def oidc_links_by_identity(
        self, identity_ids: Sequence[uuid.UUID],
    ) -> dict[uuid.UUID, list[str]]:
        """`oidc_links` for many identities at once (#273), in a few calls
        rather than one each: every one asked about is in the answer, empty
        for one that has none or doesn't exist. Raises
        `IdentityUnavailable` if Kratos doesn't answer any of them."""
        ...

    def remove_oidc_link(self, identity_id: uuid.UUID, link: str) -> None:
        """Remove one of `oidc_links`. Removing one that's already gone, or
        from an identity that's gone, succeeds."""
        ...

    def end_login_session(self, sid: str) -> None:
        """End the one Hydra login session an ID token's `sid` names, so
        Hydra asks Kratos again instead of remembering that sign-in. The
        identity's other sessions are left alone."""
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
        kratos_public_url: str | None = None,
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
        # Kratos's public API over the internal network, for `whoami` only.
        self._kratos_public = (
            httpx.Client(
                base_url=kratos_public_url.rstrip("/"), timeout=timeout,
                headers=headers, transport=transport,
            )
            if kratos_public_url
            else None
        )

    def close(self) -> None:
        self._kratos.close()
        self._hydra.close()
        if self._kratos_public is not None:
            self._kratos_public.close()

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

    def get(self, identity_id: uuid.UUID) -> IdentityRecord | None:
        response = self._call(
            self._kratos, "GET", f"/admin/identities/{identity_id}", ok=(200, 404),
        )
        if response.status_code == 404:
            return None
        try:
            return _record(self._json(response))
        except (KeyError, ValueError) as exc:
            raise IdentityUnavailable(f"unexpected identity: {exc}") from exc

    # Kratos caps a page at 1000; smaller pages keep each response modest.
    LIST_PAGE_SIZE = 250

    def list_all(self) -> Iterator[IdentityRecord]:
        # Keyset pagination: each page's Link header names the next one,
        # and the last page has none [verified-live, #222]. Credentials
        # aren't listed unless asked for (see `_CREDENTIAL_METADATA`).
        path: str | None = "/admin/identities"
        params: dict[str, Any] | None = {
            "page_size": self.LIST_PAGE_SIZE, "include_credential": _CREDENTIAL_METADATA,
        }
        seen: set[str] = set()
        while path is not None:
            response = self._call(self._kratos, "GET", path, ok=(200,), params=params)
            try:
                page = response.json()
            except ValueError as exc:
                raise IdentityUnavailable(f"not JSON: {response.text[:200]!r}") from exc
            if not isinstance(page, list):
                raise IdentityUnavailable(f"unexpected identity page: {page!r}")
            for body in page:
                try:
                    yield _record(body)
                except (KeyError, ValueError, TypeError) as exc:
                    raise IdentityUnavailable(f"unexpected identity: {exc}") from exc
            following = response.links.get("next", {}).get("url")
            if not page or not following or following in seen:
                return
            seen.add(following)
            # The link carries every query parameter itself.
            path, params = following, None

    def find_by_email(self, email: str) -> IdentityRecord | None:
        # `credentials_identifier` matches the password credential's
        # identifier, which every identity has, a password-less one too
        # [verified-live, #223]. At most one: identifiers are unique.
        response = self._call(
            self._kratos, "GET", "/admin/identities", ok=(200,),
            params={"credentials_identifier": email, "include_credential": _CREDENTIAL_METADATA},
        )
        try:
            page = response.json()
        except ValueError as exc:
            raise IdentityUnavailable(f"not JSON: {response.text[:200]!r}") from exc
        if not isinstance(page, list):
            raise IdentityUnavailable(f"unexpected identity page: {page!r}")
        if not page:
            return None
        try:
            return _record(page[0])
        except (KeyError, ValueError, TypeError) as exc:
            raise IdentityUnavailable(f"unexpected identity: {exc}") from exc

    def ready(self) -> bool:
        try:
            response = self._kratos.get("/admin/health/ready")
        except httpx.HTTPError:
            return False
        return response.status_code == 200

    def create(self, email: str, *, active: bool = True) -> uuid.UUID:
        response = self._call(
            self._kratos, "POST", "/admin/identities", ok=(201,), conflict=True,
            json={
                "schema_id": SCHEMA_ID,
                "traits": {"email": email},
                "state": "active" if active else "inactive",
            },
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
        # Hydra's login sessions: Hydra remembers Kratos-driven logins and
        # would otherwise sign the person in again without asking
        # [verified-live, #221].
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

    def _whoami(self, cookie: str) -> dict[str, Any] | None:
        """Kratos's `whoami` for a browser's session cookie: the session, or
        None if the cookie names no live one."""
        if self._kratos_public is None:
            raise IdentityUnavailable("KRATOS_PUBLIC_URL isn't set")
        if not cookie or not cookie.isascii() or not cookie.isprintable() or ";" in cookie:
            return None
        # 401: no session, or an expired or revoked one. 403: a session that
        # needs a second factor, which nothing here uses; treat it as none.
        response = self._call(
            self._kratos_public, "GET", "/sessions/whoami", ok=(200, 401, 403),
            headers={"Cookie": f"{SESSION_COOKIE}={cookie}"},
        )
        if response.status_code != 200:
            return None
        return self._json(response)

    def end_browser_session(self, cookie: str) -> bool:
        session = self._whoami(cookie)
        if session is None:
            return False
        session_id = session.get("id")
        if not isinstance(session_id, str) or not session_id:
            raise IdentityUnavailable("whoami answered without a session id")
        self._call(
            self._kratos, "DELETE", f"/admin/sessions/{quote(session_id, safe='')}",
            ok=(204, 404),
        )
        return True

    def session_identity(self, cookie: str) -> uuid.UUID | None:
        session = self._whoami(cookie)
        if session is None:
            return None
        identity = session.get("identity")
        identity_id = identity.get("id") if isinstance(identity, dict) else None
        try:
            return uuid.UUID(str(identity_id))
        except ValueError as exc:
            raise IdentityUnavailable("whoami answered without an identity id") from exc

    def configured_oidc_providers(self) -> frozenset[str]:
        # Providers are static config (kratos.yml), and only a flow shows
        # which are loaded: the login form lists each as an `oidc` node,
        # `provider=<id>` [verified-live, SSO-1a], an API flow's as well as
        # a browser's [verified-live on v26.2.0, #261]. An API flow needs
        # no browser or cookie, and lapses unused.
        if self._kratos_public is None:
            raise IdentityUnavailable("KRATOS_PUBLIC_URL isn't set")
        response = self._call(self._kratos_public, "GET", "/self-service/login/api", ok=(200,))
        nodes = (self._json(response).get("ui") or {}).get("nodes")
        if not isinstance(nodes, list):
            raise IdentityUnavailable("login flow without ui.nodes")
        providers: set[str] = set()
        for node in nodes:
            if not isinstance(node, dict) or node.get("group") != "oidc":
                continue
            attributes = node.get("attributes")
            if not isinstance(attributes, dict) or attributes.get("name") != "provider":
                continue
            value = attributes.get("value")
            if isinstance(value, str) and value:
                providers.add(value)
        return frozenset(providers)

    def oidc_links(self, identity_id: uuid.UUID) -> list[str]:
        # An identity's credentials come with their identifiers but without
        # their config unless `include_credential` asks for it; the config
        # holds the upstream tokens, which the app has no use for.
        response = self._call(
            self._kratos, "GET", f"/admin/identities/{identity_id}", ok=(200, 404),
        )
        if response.status_code == 404:
            return []
        # Every identity has a password credential, so `credentials` is
        # never missing; one without an `oidc` credential has no links.
        credentials = self._json(response).get("credentials")
        if not isinstance(credentials, dict):
            raise IdentityUnavailable(f"identity without credentials: {identity_id}")
        return _oidc_identifiers(credentials)

    # Identities per `oidc_links_by_identity` request. Kratos takes up to
    # 500 `ids` [verified-live on v26.2.0]; 100 keeps the URL near 4 kB.
    LINKS_BATCH_SIZE = 100

    def oidc_links_by_identity(
        self, identity_ids: Sequence[uuid.UUID],
    ) -> dict[uuid.UUID, list[str]]:
        # The admin list, filtered by `ids`, leaves credentials out unless
        # `include_credential` names a type. Naming one lists every type's
        # identifiers, and the config of the named type only
        # [verified-live on v26.2.0]. So it names `code`, whose config is
        # the addresses a login code goes to: `password` would bring every
        # password hash, and `oidc` the upstream tokens.
        wanted = list(dict.fromkeys(identity_ids))
        links: dict[uuid.UUID, list[str]] = {}
        for start in range(0, len(wanted), self.LINKS_BATCH_SIZE):
            batch = wanted[start:start + self.LINKS_BATCH_SIZE]
            params = [("ids", str(i)) for i in batch] + [
                ("include_credential", "code"), ("page_size", str(len(batch))),
            ]
            for body in self._identity_pages(params):
                try:
                    identity_id = uuid.UUID(str(body["id"]))
                except (KeyError, ValueError, TypeError) as exc:
                    raise IdentityUnavailable(f"identity without an id: {exc}") from exc
                credentials = body.get("credentials")
                # Every identity has a password credential: without one,
                # the credentials weren't listed, and the links can't be
                # told from none.
                if not isinstance(credentials, dict) or "password" not in credentials:
                    raise IdentityUnavailable(f"identity listed without credentials: {identity_id}")
                links[identity_id] = _oidc_identifiers(credentials)
        # One that isn't listed doesn't exist: no links, as for `oidc_links`.
        return {i: links.get(i, []) for i in wanted}

    def _identity_pages(self, params: list[tuple[str, str]]) -> Iterator[dict[str, Any]]:
        """Every identity the admin list gives for `params`, page by page,
        as `list_all` reads them."""
        path: str | None = "/admin/identities"
        query: list[tuple[str, str]] | None = params
        seen: set[str] = set()
        while path is not None:
            response = self._call(self._kratos, "GET", path, ok=(200,), params=query)
            try:
                page = response.json()
            except ValueError as exc:
                raise IdentityUnavailable(f"not JSON: {response.text[:200]!r}") from exc
            if not isinstance(page, list) or not all(isinstance(b, dict) for b in page):
                raise IdentityUnavailable(f"unexpected identity page: {page!r}"[:300])
            yield from page
            following = response.links.get("next", {}).get("url")
            if not page or not following or following in seen:
                return
            seen.add(following)
            # The link carries every query parameter itself.
            path, query = following, None

    def remove_oidc_link(self, identity_id: uuid.UUID, link: str) -> None:
        # One link per call, named by its identifier; without one Kratos
        # answers 400. 404: the identifier, or the identity, is gone
        # [verified-live on v26.2.0].
        self._call(
            self._kratos, "DELETE", f"/admin/identities/{identity_id}/credentials/oidc",
            ok=(204, 404), params={"identifier": link},
        )

    def end_login_session(self, sid: str) -> None:
        # By `sid` alone, Hydra ends that one login session; 204 whether or
        # not it existed [verified-live on v26.2.0].
        self._call(
            self._hydra, "DELETE", "/admin/oauth2/auth/sessions/login",
            ok=(204, 404), params={"sid": sid},
        )


def _now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class FakeIdentity:
    email: str
    active: bool = True
    sessions_revoked: int = 0
    codes: list[SetupCode] = field(default_factory=list)
    created_at: datetime = field(default_factory=_now)
    # As in Kratos: a password credential exists from creation, its
    # created_at and updated_at equal until it's first written, and
    # updated_at moves whenever a password is set or the email changes
    # (#222). None: the identity's own created_at.
    password_created_at: datetime | None = None
    password_updated_at: datetime | None = None
    # Institution links, `<provider id>:<subject>` (plan §9.3).
    oidc_links: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.password_created_at = self.password_created_at or self.created_at
        self.password_updated_at = self.password_updated_at or self.password_created_at


class FakeIdentityProvider:
    """In-memory identities for the tests.

    `fail` names the methods that raise `IdentityUnavailable`, to exercise
    the compensation paths; `calls` records every call in order.
    """

    def __init__(self) -> None:
        self.identities: dict[uuid.UUID, FakeIdentity] = {}
        # Kratos browser sessions: cookie value → identity.
        self.browser_sessions: dict[str, uuid.UUID] = {}
        self.fail: set[str] = set()
        self.calls: list[tuple[str, Any]] = []
        # The OIDC providers this Kratos offers at sign-in (plan §9.1).
        self.oidc_providers: set[str] = set()
        # Hydra login sessions ended by `sid`, in order.
        self.ended_login_sessions: list[str] = []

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

    def _snapshot(self, identity_id: uuid.UUID, identity: FakeIdentity) -> IdentityRecord:
        return IdentityRecord(
            id=identity_id,
            email=identity.email,
            active=identity.active,
            created_at=identity.created_at,
            password_created_at=identity.password_created_at,
            password_updated_at=identity.password_updated_at,
        )

    def get(self, identity_id: uuid.UUID) -> IdentityRecord | None:
        self._enter("get", identity_id)
        identity = self.identities.get(identity_id)
        return self._snapshot(identity_id, identity) if identity is not None else None

    def list_all(self) -> Iterator[IdentityRecord]:
        self._enter("list_all", None)
        for identity_id, identity in list(self.identities.items()):
            yield self._snapshot(identity_id, identity)

    def find_by_email(self, email: str) -> IdentityRecord | None:
        self._enter("find_by_email", email)
        for identity_id, identity in self.identities.items():
            if identity.email == email.lower():
                return self._snapshot(identity_id, identity)
        return None

    def ready(self) -> bool:
        self.calls.append(("ready", None))
        return "ready" not in self.fail

    def set_password(self, identity_id: uuid.UUID, at: datetime | None = None) -> None:
        """Test helper: the person chooses a password in Kratos."""
        identity = self._get(identity_id)
        identity.password_updated_at = at or _now()

    def create(self, email: str, *, active: bool = True) -> uuid.UUID:
        self._enter("create", email)
        if self._email_taken(email):
            raise IdentityConflict(email)
        identity_id = uuid.uuid4()
        self.identities[identity_id] = FakeIdentity(email=email, active=active)
        return identity_id

    def set_email(self, identity_id: uuid.UUID, email: str) -> None:
        self._enter("set_email", (identity_id, email))
        identity = self._get(identity_id)
        if self._email_taken(email, other_than=identity_id):
            raise IdentityConflict(email)
        identity.email = email
        # As in Kratos: the email is the password's identifier, so changing
        # it moves the password's updated_at [verified-live, #222].
        identity.password_updated_at = _now()

    def set_active(self, identity_id: uuid.UUID, active: bool) -> None:
        self._enter("set_active", (identity_id, active))
        self._get(identity_id).active = active

    def delete(self, identity_id: uuid.UUID) -> None:
        self._enter("delete", identity_id)
        self.identities.pop(identity_id, None)
        self.browser_sessions = {
            c: i for c, i in self.browser_sessions.items() if i != identity_id
        }

    def revoke_sessions(self, identity_id: uuid.UUID) -> None:
        self._enter("revoke_sessions", identity_id)
        if identity_id in self.identities:
            self.identities[identity_id].sessions_revoked += 1
        self.browser_sessions = {
            c: i for c, i in self.browser_sessions.items() if i != identity_id
        }

    def issue_setup_code(self, identity_id: uuid.UUID, expires_in: timedelta) -> SetupCode:
        self._enter("issue_setup_code", identity_id)
        code = SetupCode(
            code=f"{secrets.randbelow(10**6):06d}",
            flow_id=str(uuid.uuid4()),
            expires_at=datetime.now(timezone.utc) + expires_in,
        )
        self._get(identity_id).codes.append(code)
        return code

    def end_browser_session(self, cookie: str) -> bool:
        self._enter("end_browser_session", cookie)
        return self.browser_sessions.pop(cookie, None) is not None

    def session_identity(self, cookie: str) -> uuid.UUID | None:
        self._enter("session_identity", cookie)
        return self.browser_sessions.get(cookie)

    def configured_oidc_providers(self) -> frozenset[str]:
        self._enter("configured_oidc_providers", None)
        return frozenset(self.oidc_providers)

    def oidc_links(self, identity_id: uuid.UUID) -> list[str]:
        self._enter("oidc_links", identity_id)
        identity = self.identities.get(identity_id)
        return list(identity.oidc_links) if identity is not None else []

    def oidc_links_by_identity(
        self, identity_ids: Sequence[uuid.UUID],
    ) -> dict[uuid.UUID, list[str]]:
        self._enter("oidc_links_by_identity", list(identity_ids))
        return {
            i: list(self.identities[i].oidc_links) if i in self.identities else []
            for i in identity_ids
        }

    def remove_oidc_link(self, identity_id: uuid.UUID, link: str) -> None:
        self._enter("remove_oidc_link", (identity_id, link))
        identity = self.identities.get(identity_id)
        if identity is not None and link in identity.oidc_links:
            identity.oidc_links.remove(link)

    def end_login_session(self, sid: str) -> None:
        self._enter("end_login_session", sid)
        self.ended_login_sessions.append(sid)

    def sign_in_browser(self, identity_id: uuid.UUID) -> str:
        """Test helper: a Kratos session cookie value for this identity."""
        cookie = secrets.token_urlsafe(16)
        self.browser_sessions[cookie] = identity_id
        return cookie

    def by_email(self, email: str) -> uuid.UUID | None:
        """Test helper: the identity holding `email`, if any."""
        return next((k for k, i in self.identities.items() if i.email == email), None)


_provider: IdentityProvider | None = None


def get_identity_provider() -> IdentityProvider:
    """The process's provider: a FastAPI dependency, and the scripts' entry.

    Built on first use from KRATOS_ADMIN_URL, HYDRA_ADMIN_URL and
    KRATOS_PUBLIC_URL. Tests
    replace it (tests/conftest.py) with a `FakeIdentityProvider`.
    """
    global _provider
    if _provider is None:
        _provider = OryIdentityProvider(
            settings.KRATOS_ADMIN_URL,
            settings.HYDRA_ADMIN_URL,
            kratos_public_url=settings.KRATOS_PUBLIC_URL,
            timeout=settings.IDENTITY_TIMEOUT_SECONDS,
        )
    return _provider


def set_identity_provider(provider: IdentityProvider | None) -> None:
    """Install `provider` for the whole process (`None` rebuilds the default)."""
    global _provider
    _provider = provider
