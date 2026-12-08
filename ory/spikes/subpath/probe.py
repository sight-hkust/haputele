"""Phase 0 spike (#212): probe the Caddy in front of Kratos and Hydra.

Checks, through http://localhost:8080 (ory/spikes/subpath/Caddyfile):
  1. every path the browser doesn't need answers 404, including the
     server-to-server ones (token, JWKS, whoami, the admin APIs) and the
     recovery and settings flows;
  2. path tricks (.., encoded slashes, //, case, ;, NUL) reach nothing new;
  3. writes from another site, by Sec-Fetch-Site or Origin, are refused;
  4. login POSTs past the per-IP limit get 429 with Retry-After, and GETs
     don't count.

Start the stack with LOGIN_EVENTS=5 for check 4 (see compose.yml):

    LOGIN_EVENTS=5 POSTGRES_PORT=55432 docker compose -p haputele-spike --profile ory \\
      -f docker-compose.yml -f ory/spikes/subpath/compose.yml up -d kratos hydra caddy
    python3 ory/spikes/subpath/probe.py

Standard library only. Exits non-zero on any failure.
"""
import http.client
import json
import sys
import urllib.error
import urllib.request
from http.cookiejar import CookieJar
from typing import Any

HOST, PORT = "localhost", 8080
ORIGIN = f"http://{HOST}:{PORT}"
K, H = "/.ory/kratos/public", "/.ory/hydra"
LIMIT = 5  # LOGIN_EVENTS the stack was started with
failures = 0


def check(label, ok, detail=""):
    global failures
    failures += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {label}" + (f"  ({detail})" if detail else ""))


def raw_status(method, path, headers=None):
    """Send `path` byte for byte (urllib would normalise it)."""
    conn = http.client.HTTPConnection(HOST, PORT, timeout=10)
    conn.putrequest(method, path, skip_accept_encoding=True)
    for name, value in {"Accept": "application/json", **(headers or {})}.items():
        conn.putheader(name, value)
    conn.endheaders()
    status = conn.getresponse().status
    conn.close()
    return status


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


browser = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()), NoRedirect)


def call(method, path, body=None, headers=None) -> tuple[Any, Any, Any]:
    h = {"Accept": "application/json", **(headers or {})}
    data = json.dumps(body).encode() if body is not None else None
    if data:
        h["Content-Type"] = "application/json"
    try:
        r = browser.open(urllib.request.Request(ORIGIN + path, data=data, method=method, headers=h))
    except urllib.error.HTTPError as e:
        r = e
    raw = r.read()
    try:
        return r.status, r.headers, json.loads(raw) if raw else None
    except ValueError:
        return r.status, r.headers, raw


# 1. Not served.
unlisted = [
    f"{K}/sessions/whoami", f"{K}/sessions", f"{K}/self-service/logout/browser",
    f"{K}/self-service/logout/api", f"{K}/self-service/registration/browser",
    f"{K}/self-service/registration/api", f"{K}/self-service/login/api",
    f"{K}/self-service/settings/browser", f"{K}/self-service/settings/flows",
    f"{K}/self-service/settings", f"{K}/self-service/settings/api",
    f"{K}/self-service/recovery/browser", f"{K}/self-service/recovery/flows",
    f"{K}/self-service/recovery", f"{K}/self-service/recovery/api",
    f"{K}/self-service/verification/browser", f"{K}/health/ready", f"{K}/schemas",
    f"{K}/admin/identities", f"{H}/oauth2/token", f"{H}/.well-known/jwks.json",
    f"{H}/.well-known/openid-configuration", f"{H}/userinfo", f"{H}/oauth2/revoke",
    f"{H}/oauth2/register", f"{H}/oauth2/fallbacks/error", f"{H}/health/ready",
    f"{H}/admin/clients", f"{H}/oauth2/introspect",
]
bad = [p for p in unlisted if raw_status("GET", p) != 404]
check(f"{len(unlisted)} paths the browser doesn't need answer 404", not bad, ", ".join(bad))

# 2. Path tricks. Each must be a 404, or reach only an allowlisted endpoint
#    (Kratos then answers it, with its own 404 for a wrong-case path).
tricks = [
    f"{K}/self-service/login/browser/../../../sessions/whoami",
    f"{K}/self-service/login/%2e%2e/%2e%2e/sessions/whoami",
    f"{K}/self-service/login%2f..%2f..%2fsessions%2fwhoami",
    f"//.ory/kratos/public/sessions/whoami", f"{K}//sessions/whoami",
    f"{K}/SESSIONS/WHOAMI", f"/.ORY/kratos/public/sessions/whoami",
    f"{K}/self-service/login/browser%00", f"{K}/self-service/login/browser;x",
    f"{K}/self-service/login/flows/../../recovery/browser",
    f"{K}/self-service/recovery%2fbrowser", f"{H}/oauth2/auth/../token",
    f"{H}/oauth2/auth%2f..%2ftoken", f"{H}//oauth2/token", f"/.ory/hydra/./oauth2/token",
    f"/.ory/kratos/public/./sessions/whoami",
]
bad = [f"{p} -> {s}" for p in tricks if (s := raw_status("GET", p)) not in (400, 404)]
check(f"{len(tricks)} path tricks reach nothing outside the allowlist", not bad, "; ".join(bad))

# 3. Cross-site writes.
_, _, flow = call("GET", f"{K}/self-service/login/browser")
csrf = next(n["attributes"]["value"] for n in flow["ui"]["nodes"] if n["attributes"].get("name") == "csrf_token")
attempt = {"method": "password", "identifier": "nobody@example.org", "password": "wrong-password-x", "csrf_token": csrf}
for label, headers in (
    ("Sec-Fetch-Site: cross-site", {"Sec-Fetch-Site": "cross-site"}),
    ("Sec-Fetch-Site: same-site", {"Sec-Fetch-Site": "same-site"}),
    ("a foreign Origin", {"Origin": "https://evil.example"}),
):
    status, _, _ = call("POST", f"{K}/self-service/login?flow={flow['id']}", attempt, headers)
    check(f"a login POST with {label} is refused", status == 404, f"status {status}")
status, _, _ = call("POST", f"{K}/self-service/login?flow={flow['id']}", attempt,
                    {"Sec-Fetch-Site": "same-origin", "Origin": ORIGIN})
check("a same-origin login POST reaches Kratos", status == 400, f"status {status} (400: wrong password)")

# 4. Rate limit. The limit runs before routing, so check 3's four POSTs
#    count too. Rerun the probe a minute apart.
statuses, retry_after = [], None
for _ in range(LIMIT + 2):
    status, headers, _ = call("POST", f"{K}/self-service/login?flow={flow['id']}", attempt)
    statuses.append(status)
    retry_after = retry_after or headers.get("Retry-After")
check(f"login POSTs past {LIMIT} a minute get 429 with Retry-After",
      statuses.count(429) >= 2 and statuses[0] == 400 and bool(retry_after), f"{statuses}, Retry-After {retry_after}")
status, _, _ = call("GET", f"{K}/self-service/login/flows?id={flow['id']}")
check("GETs aren't limited", status == 200, f"status {status}")

print("\nALL CHECKS PASSED" if not failures else f"\n{failures} CHECK(S) FAILED")
sys.exit(1 if failures else 0)
