"""Phase 0 follow-up spike (#212): recovery and setup codes, all in Kratos.

The design (plan §3.3, §3.7, D28): Kratos owns recovery, password changes
and its password policy. Admins never set passwords: they issue a one-time
setup code (a Kratos admin recovery code), which the user redeems on
Kratos's recovery page before choosing a password in the settings flow.
Brute force is bounded at Caddy (ory/spikes/subpath/probe.py checks the
limits).

Runs through Caddy, the way a browser would, against the sub-path spike:

    export POSTGRES_PORT=55432
    docker compose -p haputele-spike --profile ory -f docker-compose.yml \\
      -f ory/spikes/subpath/compose.yml up -d --wait kratos hydra caddy mailpit
    python3 ory/spikes/recovery/run.py

It makes about 9 recovery POSTs, under Caddy's default limit of 10 a minute
per IP, so run it at most once a minute. Standard library only; every run
uses fresh identities. Exits non-zero on any failure.
"""
import json
import os
import re
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from http.cookiejar import CookieJar
from typing import Any

EDGE = "http://localhost:8080/.ory/kratos/public"  # through Caddy
KRATOS = "http://localhost:4433"  # direct, only for whoami, which isn't proxied
ADMIN = f"http://localhost:{os.environ.get('KRATOS_ADMIN_PORT', '4434')}"
MAILPIT = f"http://localhost:{os.environ.get('MAILPIT_PORT', '8025')}"
RUN = secrets.token_hex(3)
failures = 0


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def browser():
    return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()), NoRedirect)


PLAIN = urllib.request.build_opener(NoRedirect)


def call(opener, method, url, body=None) -> tuple[Any, Any, Any]:
    h = {"Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    try:
        r = opener.open(urllib.request.Request(url, data=data, method=method, headers=h))
    except urllib.error.HTTPError as e:
        r = e
    raw = r.read()
    try:
        payload = json.loads(raw) if raw else None
    except ValueError:
        payload = raw.decode(errors="replace")
    return r.status, r.headers, payload


def check(label, ok, detail=""):
    global failures
    failures += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {label}" + (f"  ({detail})" if detail else ""))


def csrf_of(flow):
    return next(n["attributes"]["value"] for n in flow["ui"]["nodes"]
                if n["attributes"].get("name") == "csrf_token")


def message_ids(payload):
    ui = (payload or {}).get("ui") or {} if isinstance(payload, dict) else {}
    ids = [m["id"] for m in ui.get("messages") or []]
    for node in ui.get("nodes") or []:
        ids += [m["id"] for m in node.get("messages") or []]
    return ids


def identity(email, password=None):
    body: dict[str, Any] = {"schema_id": "staff", "traits": {"email": email}}
    if password:
        body["credentials"] = {"password": {"config": {"password": password}}}
    status, _, created = call(PLAIN, "POST", f"{ADMIN}/admin/identities", body)
    assert status == 201, (status, created)
    return created["id"]


def setup_code(identity_id, expires_in="24h"):
    """What the app's "issue a setup code" action does (plan §5.2(g))."""
    status, _, issued = call(PLAIN, "POST", f"{ADMIN}/admin/recovery/code",
                             {"identity_id": identity_id, "expires_in": expires_in})
    assert status == 201, (status, issued)
    flow = urllib.parse.parse_qs(urllib.parse.urlparse(issued["recovery_link"]).query)["flow"][0]
    return flow, issued["recovery_code"]


def mails_to(address):
    _, _, inbox = call(PLAIN, "GET", f"{MAILPIT}/api/v1/messages?limit=500")
    return [m for m in inbox["messages"]
            if any(t["Address"].lower() == address.lower() for t in m["To"])]


def code_in(message):
    _, _, full = call(PLAIN, "GET", f"{MAILPIT}/api/v1/message/{message['ID']}")
    found = re.search(r"\b(\d{6})\b", full["Text"])
    assert found, full["Text"][:200]
    return found.group(1)


def whoami(opener):
    status, _, body = call(opener, "GET", f"{KRATOS}/sessions/whoami")
    email = body.get("identity", {}).get("traits", {}).get("email") if isinstance(body, dict) else None
    return status, email


def login(email, password):
    b = browser()
    _, _, flow = call(b, "GET", f"{EDGE}/self-service/login/browser")
    status, _, _ = call(b, "POST", f"{EDGE}/self-service/login?flow={flow['id']}", {
        "method": "password", "identifier": email, "password": password, "csrf_token": csrf_of(flow)})
    return b if status == 200 else None


def submit_code(b, flow_id, code, token=None):
    """Post a code to a recovery flow; returns (status, settings flow id or None)."""
    body = {"method": "code", "code": code}
    if token:
        body["csrf_token"] = token
    status, _, done = call(b, "POST", f"{EDGE}/self-service/recovery?flow={flow_id}", body)
    target = (done or {}).get("redirect_browser_to") or "" if isinstance(done, dict) else ""
    settings = urllib.parse.parse_qs(urllib.parse.urlparse(target).query).get("flow", [None])[0]
    return status, settings


def set_password(b, settings_id, password):
    _, _, flow = call(b, "GET", f"{EDGE}/self-service/settings/flows?id={settings_id}")
    status, _, saved = call(b, "POST", f"{EDGE}/self-service/settings?flow={settings_id}", {
        "method": "password", "password": password, "csrf_token": csrf_of(flow)})
    return status, saved


def updated_at(identity_id):
    _, _, full = call(PLAIN, "GET", f"{ADMIN}/admin/identities/{identity_id}")
    return ((full.get("credentials") or {}).get("password") or {}).get("updated_at")


# 1. Self-service recovery, started publicly, for a real mailbox.
email, old = f"nurse+{RUN}@example.org", f"Old-{secrets.token_hex(6)}"
uid = identity(email, old)
other_device = login(email, old)


def start_recovery(address):
    """What the recovery page does: start a flow, submit the address."""
    b = browser()
    _, _, flow = call(b, "GET", f"{EDGE}/self-service/recovery/browser")
    token = csrf_of(flow)
    status, _, _ = call(b, "POST", f"{EDGE}/self-service/recovery?flow={flow['id']}",
                        {"method": "code", "email": address, "csrf_token": token})
    return b, flow["id"], token, status


b, flow_id, token, status = start_recovery(email.upper())
check("a recovery started through Caddy accepts the email (any case)", status == 200, f"status {status}")
_, _, _, unknown_status = start_recovery(f"nobody+{RUN}@example.org")
check("an unknown address gets the same answer", unknown_status == status, f"status {unknown_status}")
time.sleep(4)  # the courier polls its queue
mail = mails_to(email)
check("Kratos mails the code to the owner's mailbox", len(mail) == 1, f"{len(mail)} mail(s)")
check("an unknown address gets no mail", not mails_to(f"nobody+{RUN}@example.org"))
_, settings_id = submit_code(b, flow_id, code_in(mail[-1]), token)
check("the right code leads to the settings flow", bool(settings_id))
before = updated_at(uid)
new = f"New-{secrets.token_hex(6)}"
status, saved = set_password(b, settings_id, new) if settings_id else (None, None)
check("the user chooses a new password in Kratos", status == 200 and saved.get("state") == "success",
      f"status {status}")
check("recovery signed out the user's other device", whoami(other_device)[0] == 401)
check("the new password works, the old one doesn't", bool(login(email, new)) and not login(email, old))
check("credentials.password.updated_at moved (the reconcile job's signal)", updated_at(uid) != before,
      f"{before} -> {updated_at(uid)}")

# 2. A setup code, handed over in person, for staff with a placeholder
#    address. No mail goes anywhere.
placeholder = f"nimal.hw+{RUN}@haputele.local"
pid = identity(placeholder)
flow_id, code = setup_code(pid)
b = browser()
call(b, "GET", f"{EDGE}/self-service/recovery/flows?id={flow_id}")
_, settings_id = submit_code(b, flow_id, code)
check("a setup code opens the settings flow", bool(settings_id))
status, saved = set_password(b, settings_id, "password123")
check("Kratos's policy refuses a breached password", status == 400 and 4000034 in message_ids(saved),
      f"{message_ids(saved)}")
status, saved = set_password(b, settings_id, placeholder)
check("Kratos's policy refuses one too similar to the email", status == 400 and 4000031 in message_ids(saved),
      f"{message_ids(saved)}")
chosen = f"Chosen-{secrets.token_hex(6)}"
status, saved = set_password(b, settings_id, chosen)
check("the user chooses an acceptable password", status == 200 and saved.get("state") == "success")
check("they sign in with it through Caddy", bool(login(placeholder, chosen)))
check("nothing was mailed to the placeholder address", not mails_to(placeholder))

# 3. Setup codes can't be turned on someone else. A live setup-code flow,
#    given a csrf_token from any login flow (the token is per cookie), will
#    accept another address and mail that owner a code. That only makes it an
#    ordinary recovery, which anyone may start: the code goes to the owner's
#    mailbox, and the attacker's own code stops working in it.
victim, victim_password = f"victim+{RUN}@example.org", f"Victim-{secrets.token_hex(6)}"
identity(victim, victim_password)
victim_session = login(victim, victim_password)
flow_id, code = setup_code(identity(f"attacker+{RUN}@example.org"))
b = browser()
_, _, login_flow = call(b, "GET", f"{EDGE}/self-service/login/browser")
token = csrf_of(login_flow)
status, _, _ = call(b, "POST", f"{EDGE}/self-service/recovery?flow={flow_id}",
                    {"method": "code", "email": victim, "csrf_token": token})
time.sleep(4)
check("a live setup-code flow can be pointed at another address; the code goes to that mailbox",
      status == 200 and len(mails_to(victim)) == 1, f"email submit -> {status}")
status, settings_id = submit_code(b, flow_id, code, token)
check("the attacker's own code then signs no one in", not settings_id and whoami(b)[0] == 401,
      f"status {status}")
check("and the victim stays signed in", whoami(victim_session)[0] == 200)
flow_id, code = setup_code(identity(f"attacker2+{RUN}@example.org"), "1s")
time.sleep(2.5)
b = browser()
status, headers, _ = call(b, "GET", f"{EDGE}/self-service/recovery?flow={flow_id}")
fresh = urllib.parse.parse_qs(urllib.parse.urlparse(headers.get("Location") or "").query).get("id", [None])[0]
# Not a hole any more: anyone may start a recovery, and its code goes only
# to the owner's mailbox (check 1). The limits at Caddy bound guessing.
check("an expired setup code's flow comes back as an ordinary public recovery flow",
      status == 303 and bool(fresh), f"status {status}")
status, _ = submit_code(b, flow_id, code)
check("the expired setup code itself no longer works", status != 422, f"status {status}")

# 4. An admin reset when the old password may be known. Kratos keeps a last
#    password, and a disabled identity can't redeem a code, so the app ends
#    the sessions and overwrites the password with random bytes nobody sees,
#    then issues a setup code.
email, old = f"leaked+{RUN}@example.org", f"Leaked-{secrets.token_hex(6)}"
lid = identity(email, old)
victim_session = login(email, old)
status, _, body = call(PLAIN, "DELETE", f"{ADMIN}/admin/identities/{lid}/credentials/password")
check("Kratos won't delete an identity's only password", status == 400, f"status {status}")
call(PLAIN, "PATCH", f"{ADMIN}/admin/identities/{lid}", [{"op": "replace", "path": "/state", "value": "inactive"}])
flow_id, code = setup_code(lid)
b = browser()
call(b, "GET", f"{EDGE}/self-service/recovery/flows?id={flow_id}")
status, _ = submit_code(b, flow_id, code)
check("a disabled identity can't redeem a setup code", status == 401, f"status {status}")
call(PLAIN, "PATCH", f"{ADMIN}/admin/identities/{lid}", [{"op": "replace", "path": "/state", "value": "active"}])
status, _, _ = call(PLAIN, "DELETE", f"{ADMIN}/admin/identities/{lid}/sessions")
check("the reset ends every session", status == 204 and whoami(victim_session)[0] == 401)
_, _, full = call(PLAIN, "GET", f"{ADMIN}/admin/identities/{lid}")
status, _, _ = call(PLAIN, "PUT", f"{ADMIN}/admin/identities/{lid}", {
    "schema_id": full["schema_id"], "traits": full["traits"], "state": "active",
    "credentials": {"password": {"config": {"password": secrets.token_urlsafe(32)}}}})
check("the old password is overwritten and no longer works", status == 200 and not login(email, old))
flow_id, code = setup_code(lid)
b = browser()
call(b, "GET", f"{EDGE}/self-service/recovery/flows?id={flow_id}")
_, settings_id = submit_code(b, flow_id, code)
chosen = f"Chosen-{secrets.token_hex(6)}"
status, _ = set_password(b, settings_id, chosen) if settings_id else (None, None)
check("the user then sets a new password with a setup code", status == 200 and bool(login(email, chosen)))

print("\nALL CHECKS PASSED" if not failures else f"\n{failures} CHECK(S) FAILED")
sys.exit(1 if failures else 0)
