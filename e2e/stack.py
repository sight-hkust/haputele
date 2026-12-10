"""Drive the running stack the way a browser and an operator would.

Everything here talks to the stack over HTTP, as `docker compose --profile
ory up` publishes it, except two operator steps that need the server: the
setup token and the emergency setup code (`compose_exec`).

`Browser` is a cookie jar plus the frontend's part in sign-in: it follows
redirects one hop at a time, answers the login page's part by calling
Kratos itself, and sends `<app>/api/...` to the api the way the Next
rewrite does (frontend/next.config.mjs), so no frontend has to run. With
docker-compose.sso.yml it also signs in at the mock institution IdP.
"""
from __future__ import annotations

import base64
import http.cookiejar
import itertools
import json
import os
import re
import secrets
import subprocess
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, urljoin, urlsplit

import httpx

APP = os.environ.get("E2E_APP_URL", "http://localhost:3000")
API = os.environ.get("E2E_API_URL", f"http://localhost:{os.environ.get('API_PORT', '8000')}")
KRATOS_PUBLIC = os.environ.get("E2E_KRATOS_PUBLIC_URL", "http://localhost:4433")
HYDRA_PUBLIC = os.environ.get("E2E_HYDRA_PUBLIC_URL", "http://localhost:4444")
KRATOS_ADMIN = f"http://localhost:{os.environ.get('KRATOS_ADMIN_PORT', '4434')}"
MAILPIT = f"http://localhost:{os.environ.get('MAILPIT_PORT', '8025')}"
# docker-compose.sso.yml's mock IdP, `navikt/mock-oauth2-server`, behind
# Kratos's `dev-clinic` provider. Always 8090: kratos.yml names it there.
MOCK_IDP = "http://localhost:8090"
SSO_PROVIDER = "dev-clinic"
REPO = Path(__file__).resolve().parent.parent
# With SSO: docker compose -f docker-compose.yml -f docker-compose.sso.yml --profile ory
COMPOSE = os.environ.get("E2E_COMPOSE", "docker compose --profile ory").split()

# Every run uses fresh addresses, so the suite can run again on the same stack.
RUN = secrets.token_hex(3)
_serial = itertools.count(1)


# Every address the suite makes is here, which marks a stack it set up.
E2E_DOMAIN = "e2e.example"


def unique(name: str) -> str:
    """`name`, made unique to this run: for what the stack keeps unique."""
    return f"{name}-{RUN}-{next(_serial)}"


def address(name: str, domain: str = E2E_DOMAIN) -> str:
    return f"{name}+{RUN}-{next(_serial)}@{domain}"


def password() -> str:
    return "e2e-" + secrets.token_urlsafe(18)


def query(url: str) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


def compose_exec(*args: str) -> str:
    """Run a command in the api container, as an operator on the server."""
    done = subprocess.run(
        [*COMPOSE, "exec", "-T", "api", *args],
        cwd=REPO, capture_output=True, text=True, timeout=120,
    )
    if done.returncode != 0:
        raise RuntimeError(f"{' '.join(args)} failed ({done.returncode}): {done.stderr.strip()}")
    return done.stdout


def setup_token() -> str:
    """The first-run setup token, as an operator reads it on the server."""
    return os.environ.get("E2E_SETUP_TOKEN") or compose_exec("cat", "/data/setup-token").strip()


def setup_state() -> str:
    """`unclaimed`, `claimed` or `ready` (plan §3.8)."""
    return httpx.get(f"{API}/setup/status", timeout=10).json()["state"]


def eventually(check: Callable[[], bool], timeout: float = 20.0) -> bool:
    """For what happens just after a response: Kratos's webhooks to the
    api (plan §5.1, D26), and Hydra ending a Kratos session."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if check():
            return True
        time.sleep(0.5)
    return check()


# ── what an operator reads on the server ─────────────────────────────

def identity_id(email: str) -> str:
    """The Kratos identity that signs in with `email`."""
    found = identities_holding(email)
    assert len(found) == 1, found
    return found[0]["id"]


def identities_holding(identifier: str) -> list[dict]:
    """Identities with a credential for `identifier`: an email, or an
    institution link, `<provider>:<subject>`. Kratos's admin API."""
    r = httpx.get(f"{KRATOS_ADMIN}/admin/identities",
                  params={"credentials_identifier": identifier}, timeout=10)
    r.raise_for_status()
    return r.json()


def oidc_links(identity: str) -> list[str]:
    """The institution accounts linked to an identity, `<provider>:<subject>`,
    as the api reads them (no `include_credential`, plan §9.4)."""
    r = httpx.get(f"{KRATOS_ADMIN}/admin/identities/{identity}", timeout=10)
    r.raise_for_status()
    return ((r.json().get("credentials") or {}).get("oidc") or {}).get("identifiers") or []


@dataclass
class Audit:
    """An account's rows in the app's audit trail (`auth_events`, plan
    §8.7), oldest first, and the institution links it accepted as its own
    (`accounts.sso_links`, §9.3)."""
    events: list[dict]
    sso_links: list[str]

    def of(self, event: str) -> list[dict]:
        return [e for e in self.events if e["event"] == event]


_AUDIT = """
import json, sys
from sqlalchemy import select
from app.database import SessionLocal
from app.models import Account, AuthEvent
with SessionLocal() as db:
    rows = db.scalars(select(AuthEvent).where(AuthEvent.username == sys.argv[1])
                      .order_by(AuthEvent.id)).all()
    print(json.dumps({
        "events": [{"event": r.event, "actor": r.actor, "reason": r.reason, "detail": r.detail}
                   for r in rows],
        "sso_links": list(db.get(Account, sys.argv[1]).sso_links),
    }))
"""


def audit(username: str) -> Audit:
    """The app has no API for its audit trail: read it on the server."""
    return Audit(**json.loads(compose_exec("python", "-c", _AUDIT, username)))


class _LocalhostIsSecure(http.cookiejar.DefaultCookiePolicy):
    """Browsers treat `http://localhost` as a secure context, so they keep
    and send `Secure` cookies there; the api sets its cookies `Secure`."""

    def return_ok_secure(self, cookie, request) -> bool:
        if urlsplit(request.get_full_url()).hostname in ("localhost", "127.0.0.1"):
            return True
        return super().return_ok_secure(cookie, request)


class _BrowserTransport(httpx.BaseTransport):
    """What a browser and the Next rewrite add to each request.

    - Cookies as a browser sends them. httpx copies the jar under the
      default policy when it builds a request, which drops `Secure` cookies
      on `http://localhost`, so the header is set here from the real jar.
    - `<app>/api/:path*` goes to `<api>/:path*`, like
      frontend/next.config.mjs. The jar still sees the app's URL, so cookies
      scoped to `/api/auth/` behave as they do in a browser.
    """

    def __init__(self, jar: http.cookiejar.CookieJar) -> None:
        self._jar = jar
        self._inner = httpx.HTTPTransport()

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        probe = urllib.request.Request(url)
        self._jar.add_cookie_header(probe)
        if probe.has_header("Cookie"):
            request.headers["cookie"] = probe.get_header("Cookie")
        else:
            request.headers.pop("cookie", None)
        if url.startswith(f"{APP}/api/"):
            request = httpx.Request(
                request.method,
                API + url[len(APP) + len("/api"):],
                headers=request.headers,
                content=request.read(),
                # The client's timeouts travel here.
                extensions=request.extensions,
            )
            request.headers["host"] = urlsplit(API).netloc
        return self._inner.handle_request(request)

    def close(self) -> None:
        self._inner.close()


@dataclass
class SignIn:
    """Where a sign-in ended: the app URL it landed on, or the Kratos error."""
    url: str = ""
    # False when Hydra and Kratos remembered the sign-in and showed no form.
    password_asked: bool = True
    kratos_status: int | None = None
    kratos_error: dict | None = None
    # The institution's sign-in page it went through, for an SSO sign-in.
    idp: str = ""

    @property
    def error(self) -> str | None:
        """The app's `/login?error=` code, if it ended there."""
        if urlsplit(self.url).path == "/login":
            return query(self.url).get("error")
        return None


class Browser:
    """One browser: a cookie jar that never follows redirects by itself."""

    def __init__(self) -> None:
        jar = http.cookiejar.CookieJar(policy=_LocalhostIsSecure())
        self.http = httpx.Client(
            cookies=jar, transport=_BrowserTransport(jar), follow_redirects=False, timeout=30,
        )

    def close(self) -> None:
        self.http.close()

    # ── the app's API, through the app's origin ──────────────────────

    def cookie(self, name: str, path: str | None = None) -> str | None:
        for c in self.http.cookies.jar:
            if c.name == name and (path is None or c.path == path):
                return c.value
        return None

    def api(self, method: str, path: str, **kwargs) -> httpx.Response:
        headers = dict(kwargs.pop("headers", None) or {})
        csrf = self.cookie("csrf_token")
        if csrf and method.upper() not in ("GET", "HEAD"):
            headers["X-CSRF-Token"] = csrf
        return self.http.request(method, f"{APP}/api{path}", headers=headers, **kwargs)

    def me(self) -> httpx.Response:
        return self.api("GET", "/auth/me")

    # ── navigation ───────────────────────────────────────────────────

    def follow(self, url: str, until: Callable[[str], bool], hops: int = 12) -> str:
        """GET `url` and its redirects until `until(url)` holds; return that URL."""
        for _ in range(hops):
            if until(url):
                return url
            r = self.http.get(url)
            if r.status_code not in (301, 302, 303, 307, 308):
                raise AssertionError(f"GET {url} answered {r.status_code}, not a redirect: {r.text[:300]}")
            url = urljoin(url, r.headers["location"])
        raise AssertionError(f"too many redirects, ended at {url}")

    def kratos(self, method: str, path: str, **kwargs) -> httpx.Response:
        """A call the frontend's pages make to Kratos's public API."""
        headers = {"Accept": "application/json", **kwargs.pop("headers", {})}
        return self.http.request(method, f"{KRATOS_PUBLIC}{path}", headers=headers, **kwargs)

    def kratos_session_alive(self) -> bool:
        """Whether this browser's Kratos session still works. `whoami` is
        public in dev only; production's Caddy doesn't serve it (§8.5)."""
        r = self.kratos("GET", "/sessions/whoami")
        assert r.status_code in (200, 401, 403), r.text
        return r.status_code == 200

    # ── signing in and out (plan §2.2, §2.4) ─────────────────────────

    def _login_flow(self, next_path: str) -> dict | SignIn:
        """`/login` → `/api/auth/login` → Hydra → Kratos's login flow for
        the challenge, or where the sign-in ended if no form was shown."""
        r = self.api("GET", "/auth/login", params={"next": next_path})
        assert r.status_code in (302, 303, 307), r.text
        url = self.follow(urljoin(APP, r.headers["location"]), until=_leaves(HYDRA_PUBLIC))
        challenge = query(url)["login_challenge"]
        # The login page navigates to Kratos's flow for the challenge
        # (frontend/src/app/login/page.tsx), and Kratos answers with a
        # redirect: back to the page with a flow, or straight on to Hydra
        # when Hydra remembered the login and Kratos's session accepts it.
        r = self.http.get(f"{KRATOS_PUBLIC}/self-service/login/browser",
                          params={"login_challenge": challenge})
        assert r.status_code in (302, 303), r.text
        target = urljoin(KRATOS_PUBLIC, r.headers["location"])
        if not target.startswith(f"{APP}/login?"):
            return SignIn(url=self.follow(target, until=_in_app), password_asked=False)
        r = self.kratos("GET", "/self-service/login/flows", params={"id": query(target)["flow"]})
        assert r.status_code == 200, r.text
        return r.json()

    def sign_in(self, email: str, secret: str, next_path: str = "/") -> SignIn:
        """`/login` → `/api/auth/login` → Hydra → the Kratos form → consent →
        callback, and where it ended."""
        flow = self._login_flow(next_path)
        if isinstance(flow, SignIn):
            return flow
        r = self.kratos("POST", "/self-service/login", params={"flow": flow["id"]}, json={
            "method": "password", "identifier": email, "password": secret,
            "csrf_token": csrf_of(flow),
        })
        body = r.json()
        target = body.get("redirect_browser_to")
        if not target:
            return SignIn(kratos_status=r.status_code, kratos_error=body)
        return SignIn(url=self.follow(target, until=_in_app))

    def sign_out(self) -> str:
        """The topbar's "Sign out": POST /api/auth/logout, then Hydra's
        logout round trip. Returns where it ended."""
        r = self.api("POST", "/auth/logout")
        assert r.status_code == 200, r.text
        target = r.json().get("redirectTo")
        if target is None:
            return ""
        return self.follow(target, until=_in_app)

    # ── an institution's sign-in, the mock IdP (plan §9.3) ───────────

    def sso_sign_in(self, subject: str, *, email: str, login_hint: str | None = None,
                    next_path: str = "/") -> SignIn:
        """"Continue with <institution>": the login form posted with
        `method=oidc` and the provider (components/ory/institution-sign-in.tsx),
        the institution's sign-in page as `subject`, then Kratos, Hydra,
        consent and the callback. An unlinked one ends back on `/login` with
        Kratos's flow, not in the app."""
        flow = self._login_flow(next_path)
        assert not isinstance(flow, SignIn), f"no sign-in form was shown: {flow}"
        body: dict = {"method": "oidc", "provider": SSO_PROVIDER, "csrf_token": csrf_of(flow)}
        if login_hint:
            body["upstream_parameters"] = {"login_hint": login_hint}
        r = self.kratos("POST", "/self-service/login", params={"flow": flow["id"]}, json=body)
        assert r.status_code == 422, r.text
        authorize = r.json()["redirect_browser_to"]
        back = self.idp_sign_in(authorize, subject, email)
        return SignIn(url=self.follow(back, until=_in_app), idp=authorize)

    def login_messages(self, url: str) -> list[tuple[int, str]]:
        """The messages on the login flow `/login?flow=` shows."""
        r = self.kratos("GET", "/self-service/login/flows", params={"id": query(url)["flow"]})
        assert r.status_code == 200, r.text
        return [(m["id"], m["text"]) for m in r.json()["ui"].get("messages") or []]

    def idp_sign_in(self, authorize: str, subject: str, email: str) -> str:
        """The mock IdP's sign-in page: any username becomes the subject,
        with any claims. Returns where it sends the browser back to, Kratos's
        callback."""
        assert authorize.startswith(f"{MOCK_IDP}/{SSO_PROVIDER}/authorize?"), authorize
        r = self.http.get(authorize)
        assert r.status_code == 200 and 'name="username"' in r.text, r.text[:300]
        r = self.http.post(authorize, data={
            "username": subject, "claims": json.dumps({"email": email}),
        })
        assert r.status_code in (302, 303), r.text[:300]
        return urljoin(authorize, r.headers["location"])

    def kratos_sign_in(self, email: str, secret: str, return_to: str | None = None) -> None:
        """Kratos's own login with a password, without Hydra or the app: a
        Kratos session, privileged for a few minutes, and no app session.
        "Link your account" starts one (§9.3); so can anyone with the
        password."""
        r = self.kratos("GET", "/self-service/login/browser",
                        params={"return_to": return_to} if return_to else None)
        assert r.status_code == 200, r.text
        flow = r.json()
        r = self.kratos("POST", "/self-service/login", params={"flow": flow["id"]}, json={
            "method": "password", "identifier": email, "password": secret,
            "csrf_token": csrf_of(flow),
        })
        assert r.status_code == 200, r.text

    def _settings_flow(self) -> dict:
        r = self.kratos("GET", "/self-service/settings/browser")
        assert r.status_code == 200, r.text
        return r.json()

    def link(self, subject: str, *, email: str) -> dict:
        """Account security's "Link <institution>": the settings flow posted
        with `method=oidc` and `link`, the institution's sign-in page, and
        back. Needs a privileged Kratos session. Returns the flow it came
        back to."""
        flow = self._settings_flow()
        # No csrf_token: the page's SDK sends none for `oidc`, and Kratos
        # goes by the session cookie (plan §9.4).
        r = self.kratos("POST", "/self-service/settings", params={"flow": flow["id"]},
                        json={"method": "oidc", "link": SSO_PROVIDER})
        assert r.status_code == 422, r.text
        back = self.follow(self.idp_sign_in(r.json()["redirect_browser_to"], subject, email),
                           until=_in_app)
        assert back.startswith(f"{APP}/settings?flow="), back
        r = self.kratos("GET", "/self-service/settings/flows", params={"id": query(back)["flow"]})
        assert r.status_code == 200, r.text
        return r.json()

    def unlink(self) -> dict:
        """"Unlink <institution>", or the same through Kratos directly, where
        the page doesn't offer it. Returns Kratos's answer."""
        flow = self._settings_flow()
        r = self.kratos("POST", "/self-service/settings", params={"flow": flow["id"]},
                        json={"method": "oidc", "unlink": SSO_PROVIDER})
        assert r.status_code == 200, r.text
        return r.json()

    def id_token(self) -> dict:
        """The claims of the ID token the app keeps for sign-out (`oidc_idt`)."""
        token = self.cookie("oidc_idt")
        assert token, "no ID token: not signed in to the app"
        payload = token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))

    # ── setup codes and recovery (plan §3.3, D28) ────────────────────

    def redeem_setup_code(self, link: str, code: str, new_password: str) -> None:
        """`/recovery?flow=` with the code, then the settings flow's new
        password. Setup-code flows carry no CSRF node."""
        flow_id = query(link)["flow"]
        r = self.kratos("GET", "/self-service/recovery/flows", params={"id": flow_id})
        assert r.status_code == 200, r.text
        r = self.kratos("POST", "/self-service/recovery", params={"flow": flow_id},
                        json={"method": "code", "code": code})
        self._choose_password(r, new_password)

    def recover(self, email: str, new_password: str, mail: "Mailpit") -> None:
        """Forgot password: ask for a code, read it from the mail, choose a
        new password."""
        r = self.kratos("GET", "/self-service/recovery/browser")
        assert r.status_code == 200, r.text
        flow = r.json()
        since = time.time()
        r = self.kratos("POST", "/self-service/recovery", params={"flow": flow["id"]},
                        json={"method": "code", "email": email, "csrf_token": csrf_of(flow)})
        assert r.status_code == 200, r.text
        flow = r.json()
        code = mail.code_for(email, since=since)
        r = self.kratos("POST", "/self-service/recovery", params={"flow": flow["id"]},
                        json={"method": "code", "code": code, "csrf_token": csrf_of(flow)})
        self._choose_password(r, new_password)

    def _choose_password(self, recovery: httpx.Response, new_password: str) -> None:
        target = recovery.json().get("redirect_browser_to") or ""
        assert target.startswith(f"{APP}/settings?flow="), recovery.text
        flow_id = query(target)["flow"]
        r = self.kratos("GET", "/self-service/settings/flows", params={"id": flow_id})
        assert r.status_code == 200, r.text
        flow = r.json()
        r = self.kratos("POST", "/self-service/settings", params={"flow": flow_id}, json={
            "method": "password", "password": new_password, "csrf_token": csrf_of(flow),
        })
        assert r.status_code == 200 and r.json().get("state") == "success", r.text


def _leaves(prefix: str) -> Callable[[str], bool]:
    return lambda url: not url.startswith(prefix)


def _in_app(url: str) -> bool:
    """Back on the app's pages: not Hydra, Kratos or the api's handlers."""
    return url.startswith(APP) and not url.startswith(f"{APP}/api/")


def csrf_of(flow: dict) -> str:
    for node in flow["ui"]["nodes"]:
        if node["attributes"].get("name") == "csrf_token":
            return node["attributes"]["value"]
    return ""


class Mailpit:
    """The inbox every mail goes to in dev and CI."""

    def __init__(self) -> None:
        self.http = httpx.Client(base_url=MAILPIT, timeout=10)

    def close(self) -> None:
        self.http.close()

    def messages_to(self, address: str, since: float = 0) -> list[dict]:
        r = self.http.get("/api/v1/search", params={"query": f'to:"{address}"'})
        r.raise_for_status()
        found = r.json()["messages"] or []
        return [m for m in found if _epoch(m["Created"]) >= since - 1]

    def wait_for(self, address: str, since: float = 0, timeout: float = 60) -> dict:
        deadline = time.time() + timeout
        while time.time() < deadline:
            found = self.messages_to(address, since)
            if found:
                r = self.http.get(f"/api/v1/message/{found[0]['ID']}")
                r.raise_for_status()
                return r.json()
            time.sleep(1)
        raise AssertionError(f"no mail to {address} within {timeout}s")

    def code_for(self, address: str, since: float = 0) -> str:
        message = self.wait_for(address, since)
        match = re.search(r"\b(\d{6})\b", message["Text"])
        assert match, message["Text"]
        return match.group(1)


def _epoch(stamp: str) -> float:
    from datetime import datetime

    return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()


def wait_until_ready(timeout: float = 180) -> None:
    """Wait for the api, for Kratos and Hydra as the api sees them, and for
    their public APIs. Once setup is done the api stops reporting on Kratos
    and Hydra, so a stack whose Kratos or Hydra just restarted is ready only
    when they answer themselves."""
    deadline = time.time() + timeout
    last = ""
    while time.time() < deadline:
        try:
            r = httpx.get(f"{API}/setup/status", timeout=5)
            body = r.json()
            # Anything but the status object (a proxy's page, say) is "not yet".
            if r.status_code == 200 and isinstance(body, dict) and (
                body.get("state") == "ready"
                or (body.get("kratosReady") and body.get("oidcClientReady"))
            ):
                for service in (KRATOS_PUBLIC, HYDRA_PUBLIC):
                    r = httpx.get(f"{service}/health/ready", timeout=5)
                    if r.status_code != 200:
                        last = f"{service}/health/ready answered {r.status_code}: {r.text}"
                        break
                else:
                    return
            else:
                last = r.text
        except (httpx.HTTPError, ValueError) as exc:
            last = repr(exc)
        time.sleep(2)
    raise RuntimeError(f"the stack isn't ready after {timeout}s: {last}")
