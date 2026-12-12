"""Probe the Caddy in front of Kratos and Hydra (Phase 0 spike #212; #239).

Checks, through ORIGIN:
  1. every path the browser doesn't need answers 404, including the
     server-to-server ones (token, JWKS, whoami, the admin APIs) and the
     API flows;
  2. path tricks (.., encoded slashes, //, case, ;, NUL) reach nothing new;
  3. writes from another site, by Sec-Fetch-Site or Origin, are refused;
  4. those refused writes don't count towards the limits; login POSTs past
     the per-client limit get 429 with Retry-After, and GETs don't count;
  5. recovery POSTs are limited per client and across all clients. POSTs
     refused by one client's own limit take no slot in the global cap, so
     a second client address (SECOND_CLIENT) still gets the rest of it, and
     is then cut off by the cap while under its own limit.

The reference is production's Caddyfile (deployment/ansible/templates/
Caddyfile.j2). Render it with low limits, then point the probe at it: an
https ORIGIN uses SSL_CERT_FILE's CA, and SECOND_CLIENT is a container on
another address that reaches it at SECOND_ORIGIN. Run it at most once a
minute:

    ORIGIN=https://haputele.internal LOGIN_EVENTS=5 RECOVERY_EVENTS=3 \\
      RECOVERY_GLOBAL_EVENTS=5 SECOND_CLIENT=rh-tool \\
      SECOND_ORIGIN=https://haputele.internal python3 probe.py

Phase 0's spike (ory/spikes/subpath/Caddyfile, the defaults here) counts
refused writes and lets one client's refused POSTs fill the global cap, so
it fails checks 4 and 5; #239's review found both.

Standard library only. Exits non-zero on any failure.
"""
import http.client
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from http.cookiejar import CookieJar
from typing import Any

ORIGIN = os.environ.get("ORIGIN", "http://localhost:8080")
_origin = urllib.parse.urlsplit(ORIGIN)
HTTPS, HOST = _origin.scheme == "https", _origin.hostname
PORT = _origin.port or (443 if HTTPS else 80)
K, H = "/.ory/kratos/public", "/.ory/hydra"
# The limits Caddy was started with.
LIMIT = int(os.environ.get("LOGIN_EVENTS", "5"))
RECOVERY_LIMIT = int(os.environ.get("RECOVERY_EVENTS", "3"))
RECOVERY_GLOBAL = int(os.environ.get("RECOVERY_GLOBAL_EVENTS", "5"))
# Check 5 cuts the second client off by the global cap before its own limit.
assert RECOVERY_LIMIT < RECOVERY_GLOBAL < 2 * RECOVERY_LIMIT, "need RECOVERY_EVENTS < RECOVERY_GLOBAL_EVENTS < 2 × RECOVERY_EVENTS"
# A container on another client address, and the origin as it reaches it:
# by default Caddy's own container, on its plain-HTTP listener. An https
# ORIGIN (production's Caddyfile) serves only its own site name, so the
# second client reaches the same origin.
SECOND_CLIENT = os.environ.get(
    "SECOND_CLIENT", f"{os.environ.get('COMPOSE_PROJECT_NAME', 'haputele-spike')}-caddy-1"
)
SECOND_ORIGIN = os.environ.get(
    "SECOND_ORIGIN", ORIGIN if ORIGIN.startswith("https://") else f"http://127.0.0.1:{PORT}"
)
failures = 0


def check(label, ok, detail=""):
    global failures
    failures += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {label}" + (f"  ({detail})" if detail else ""))


def raw_status(method, path, headers=None):
    """Send `path` byte for byte (urllib would normalise it)."""
    conn = (http.client.HTTPSConnection if HTTPS else http.client.HTTPConnection)(HOST, PORT, timeout=10)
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
    f"{K}/self-service/settings/api", f"{K}/self-service/recovery/api",
    f"{K}/self-service/verification/browser", f"{K}/self-service/verification/api",
    f"{K}/self-service/fed-cm/parameters", f"{K}/health/ready", f"{K}/schemas",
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
    f"{K}/self-service/login/flows/../../registration/browser",
    f"{K}/self-service/registration%2fbrowser", f"{K}/self-service/recovery%2fapi",
    f"{H}/oauth2/auth/../token",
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

# 4. Rate limit. Of check 3's four POSTs only the same-origin one counts.
#    Rerun the probe a minute apart.
statuses, retry_after = [], None
for _ in range(LIMIT + 2):
    status, headers, _ = call("POST", f"{K}/self-service/login?flow={flow['id']}", attempt)
    statuses.append(status)
    retry_after = retry_after or headers.get("Retry-After")
check("the refused cross-site POSTs didn't count", statuses[: LIMIT - 1] == [400] * (LIMIT - 1), f"{statuses}")
check(f"login POSTs past {LIMIT} a minute get 429 with Retry-After",
      statuses[LIMIT - 1 :] == [429] * 3 and bool(retry_after), f"{statuses}, Retry-After {retry_after}")
status, _, _ = call("GET", f"{K}/self-service/login/flows?id={flow['id']}")
check("GETs aren't limited", status == 200, f"status {status}")

# 5. Recovery limits. A recovery POST sends a mail or checks a code, so it
#    is limited per IP and across all IPs (the key is a fixed string).
_, _, rflow = call("GET", f"{K}/self-service/recovery/browser")
rtoken = next(n["attributes"]["value"] for n in rflow["ui"]["nodes"] if n["attributes"].get("name") == "csrf_token")
rpath = f"{K}/self-service/recovery?flow={rflow['id']}"
status, _, _ = call("POST", rpath, {"method": "code", "email": "nobody@example.org", "csrf_token": rtoken},
                    {"Sec-Fetch-Site": "cross-site"})
check("a cross-site recovery POST is refused", status == 404, f"status {status}")


def from_second_client():
    """A recovery POST from SECOND_CLIENT's container: another client address."""
    out = subprocess.run(["docker", "exec", SECOND_CLIENT, "wget", "-S", "-q", "-O", "/dev/null",
                          "--no-check-certificate",
                          "--header", "Content-Type: application/json", "--header", "Accept: application/json",
                          "--post-data", json.dumps({"method": "code", "email": "nobody@example.org"}),
                          f"{SECOND_ORIGIN}{rpath}"], capture_output=True, text=True)
    found = re.findall(r"HTTP/1\.1 (\d{3})", out.stderr)
    return int(found[-1]) if found else None


# The refused cross-site POST didn't count. The host uses its whole limit,
# then goes past it twice; those two refusals take no global slot.
host = [call("POST", rpath, {"method": "code", "email": "nobody@example.org", "csrf_token": rtoken})[0]
        for _ in range(RECOVERY_LIMIT + 2)]
check(f"the host gets 429 past its own limit of {RECOVERY_LIMIT}",
      429 not in host[:RECOVERY_LIMIT] and host[RECOVERY_LIMIT:] == [429, 429], f"{host}")
free = RECOVERY_GLOBAL - RECOVERY_LIMIT
other = [from_second_client() for _ in range(free + 1)]
check(f"a second address gets the {free} global slots left, then the global cap of {RECOVERY_GLOBAL} "
      f"cuts it off before its own limit", 429 not in other[:free] and other[free] == 429, f"{other}")

print("\nALL CHECKS PASSED" if not failures else f"\n{failures} CHECK(S) FAILED")
sys.exit(1 if failures else 0)
